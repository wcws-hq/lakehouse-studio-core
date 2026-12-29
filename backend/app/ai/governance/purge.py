# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Retention purge: deletes AI content older than the days the effective governance policy keeps it.

What is purged, by the policy's retention rule:
  chat_days   Vyx editor chats, Vyx space conversations (with their messages), Playground conversations
  run_days    agent runs with their steps, agent conversations, evaluation runs with their results
  trace_days  MLflow traces of Vyx (`vyx/...`) and of agents (`agents/...`)
The sealed prompt and answer the guard stores at audit level `full_sealed` follow chat_days (calls made for a space or no space) and run_days (calls made by an
agent); only those two columns are emptied, the decision row stays as metadata.
A value of 0 keeps that kind for ever. Age is the last change of a conversation or chat, the start of a run, the time of a trace.

Which policy applies: a Vyx space or an agent with an override uses that policy's days for its own content; everything else (editor chats, Playground,
spaces and agents without an override, traces outside any space) uses the workspace policy. `legal_hold` on a policy purges nothing in its scope, and a hold
on the workspace policy purges nothing at all; what a hold keeps is counted as `skipped_by_hold`. Crypto-sealed rows are deleted like any other row (the
row goes, the key stays).

A run deletes in batches of BATCH_ROWS per store and policy group, so a second run right after finds nothing more. One run at a time: the lock file (flock,
so it holds across processes) and the `running` row of `purge_runs` make a second start return the run already in progress. History lives in the
`purge_runs` table of governance.sqlite. A daily scheduler thread (`start_scheduler`, started from the application's lifespan) runs the job; the first run
after a start waits a random START_DELAY_MAX_S, later runs INTERVAL_S plus up to JITTER_S.
"""
import fcntl
import json
import logging
import os
import random
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Collection

from app import workers
from app.ai.governance import db, effective
from app.ai.governance.scope import AiScope
from app.paths import data_dir

log = logging.getLogger(__name__)

BATCH_ROWS = 500
INTERVAL_S = 24 * 3600
JITTER_S = 30 * 60
START_DELAY_MAX_S = 10 * 60
TICK_S = 60.0
STALE_RUN_S = 6 * 3600  # a `running` row older than this whose lock is free belongs to a process that died
HISTORY_KEPT = 500
LOCK_NAME = "purge.lock"
SCHEDULER_THREAD = "ai-retention-purge"
NEXT_RUN_KEY = "next_run_at"
ACTOR_SYSTEM = "system"
CONFIRM_WORD = "purge"
NOTIFY_EVENT = "ai.retention.purge"
AUDIT_ACTION = "ai.retention.purge"
TRIGGERS = ("scheduled", "manual")
OVERRIDE_SOURCES = ("endpoint", "agent", "space")  # `Effective.source` values of a policy that is not the workspace's
LOOKUP_WAIT_S = 1.0
LOOKUP_POLL_S = 0.02
MAX_ERROR_CHARS = 300

_SCHEMA = """
create table if not exists purge_runs (
  id text primary key, ts text not null, finished_at text, dry_run integer not null,
  trigger text not null check (trigger in ('scheduled', 'manual')), status text not null check (status in ('running', 'done', 'failed')),
  actor text not null, deleted text not null default '{}', skipped_by_hold text not null default '{}', by_policy text not null default '{}',
  errors text not null default '{}', duration_ms integer, error text);
create index if not exists purge_runs_ts on purge_runs (ts desc);
create table if not exists purge_state (key text primary key, value text not null);
"""

Count = Callable[[str, "Collection[str] | None", "Collection[str]"], int]
Delete = Callable[[str, int, "Collection[str] | None", "Collection[str]"], int]


@dataclass(frozen=True)
class Store:
    """One place AI content lives. `scope` is 'space' or 'agent' when the rows belong to one of those (so an override applies), None for workspace-only.
    `count(cutoff, only, skip)` and `delete(cutoff, limit, only, skip)` select rows older than the ISO time `cutoff` whose scope key is in `only` (None = any)
    and not in `skip`."""
    name: str
    label: str
    days: str  # field of RetentionRules
    scope: str | None
    count: Count
    delete: Delete
    keys: Callable[[], dict[str, str]] = lambda: {}  # scope key -> display name, for stores with a scope


class PurgeBusy(Exception):
    """A purge is starting in another process and its row is not visible yet."""


# ---------- the stores ----------

def _space_keys() -> dict[str, str]:
    from app.stores import vyx
    return {s["id"]: s["name"] for s in vyx.list_spaces()}


def _agent_keys() -> dict[str, str]:
    from app.stores import agents
    return {a["name"]: a["name"] for a in agents.list_agents()}


def _in_scope(key: str | None, only: Collection[str] | None, skip: Collection[str]) -> bool:
    if key is None:  # a trace that belongs to no space or agent is workspace content
        return only is None
    return (only is None or key in only) and key not in skip


def _trace_cutoff_ms(cutoff: str) -> int:
    return int(datetime.fromisoformat(cutoff).timestamp() * 1000)


def _trace_matches(prefix: str, key_of: Callable[[str, dict[str, str]], str | None], cutoff: str, only: Collection[str] | None, skip: Collection[str]):
    from app.agents import tracing
    for exp_id, exp_name, trace_id, tags in tracing.expired_traces(prefix, _trace_cutoff_ms(cutoff)):
        if _in_scope(key_of(exp_name, tags), only, skip):
            yield exp_id, trace_id


def _trace_count(prefix: str, key_of: Callable[[str, dict[str, str]], str | None]) -> Count:
    return lambda cutoff, only, skip: sum(1 for _ in _trace_matches(prefix, key_of, cutoff, only, skip))


def _trace_delete(prefix: str, key_of: Callable[[str, dict[str, str]], str | None]) -> Delete:
    def delete(cutoff: str, limit: int, only: Collection[str] | None, skip: Collection[str]) -> int:
        from app.agents import tracing
        picked: dict[str, list[str]] = {}
        n = 0
        for exp_id, trace_id in _trace_matches(prefix, key_of, cutoff, only, skip):
            picked.setdefault(exp_id, []).append(trace_id)
            n += 1
            if n >= limit:
                break
        return sum(tracing.delete_traces(exp_id, ids) for exp_id, ids in picked.items())
    return delete


def _agent_of_experiment(name: str, _tags: dict[str, str]) -> str | None:
    return name.split("/", 1)[1]


def _space_of_trace(_name: str, tags: dict[str, str]) -> str | None:
    return tags.get("space_id")


# What the guard keeps at audit level `full_sealed` (see decisions.py): the sealed prompt and answer of a call. The decision row itself (model, template, counts,
# reason codes) is metadata and stays; only the two sealed columns are emptied. Calls an agent made are keyed by the agent, all others by the space.
_DECISION_AGENT = "coalesce(json_extract(scope, '$.agent'), '')"
_DECISION_SPACE = "coalesce(json_extract(scope, '$.space'), '')"
_DECISION_HAS_CONTENT = "(sealed_prompt is not null or sealed_response is not null)"


def _decision_where(by_agent: bool, only: Collection[str] | None, skip: Collection[str]) -> tuple[str, list[str]]:
    from app.stores import retention
    scope, args = retention.scope_clause(_DECISION_AGENT if by_agent else _DECISION_SPACE, only, skip)
    return f"ts < ? and {_DECISION_HAS_CONTENT} and {_DECISION_AGENT} {'!=' if by_agent else '='} ''{scope}", args


def _decision_count(by_agent: bool) -> Count:
    def count(cutoff: str, only: Collection[str] | None, skip: Collection[str]) -> int:
        from app.ai.governance import decisions
        where, args = _decision_where(by_agent, only, skip)
        with db.connect(decisions.SCHEMA) as c:
            return c.execute(f"select count(*) from decisions where {where}", [cutoff, *args]).fetchone()[0]
    return count


def _decision_scrub(by_agent: bool) -> Delete:
    def scrub(cutoff: str, limit: int, only: Collection[str] | None, skip: Collection[str]) -> int:
        from app.ai.governance import decisions
        where, args = _decision_where(by_agent, only, skip)
        with db.connect(decisions.SCHEMA) as c:
            return c.execute(f"update decisions set sealed_prompt = null, sealed_response = null where id in (select id from decisions where {where} order by ts limit ?)",
                             [cutoff, *args, limit]).rowcount
    return scrub


def stores() -> list[Store]:
    from app.stores import agents, ai, vyx, vyx_chats
    return [
        Store("vyx_editor_chats", "Vyx editor chats", "chat_days", None, lambda c, o, s: vyx_chats.count_expired(c), lambda c, n, o, s: vyx_chats.delete_expired(c, n)),
        Store("vyx_conversations", "Vyx space conversations", "chat_days", "space", vyx.count_expired_conversations,
              lambda c, n, o, s: vyx.delete_expired_conversations(c, n, o, s), _space_keys),
        Store("playground_conversations", "Playground conversations", "chat_days", None, lambda c, o, s: ai.count_expired_conversations(c),
              lambda c, n, o, s: ai.delete_expired_conversations(c, n)),
        Store("agent_runs", "Agent runs and steps", "run_days", "agent", agents.count_expired_runs, lambda c, n, o, s: agents.delete_expired_runs(c, n, o, s), _agent_keys),
        Store("agent_conversations", "Agent conversations", "run_days", "agent", agents.count_expired_conversations,
              lambda c, n, o, s: agents.delete_expired_conversations(c, n, o, s), _agent_keys),
        Store("eval_runs", "Evaluation runs", "run_days", "agent", agents.count_expired_eval_runs, lambda c, n, o, s: agents.delete_expired_eval_runs(c, n, o, s), _agent_keys),
        Store("guard_prompts", "Sealed audit prompts of the guard", "chat_days", "space", _decision_count(False), _decision_scrub(False), _space_keys),
        Store("guard_prompts_agents", "Sealed audit prompts of agent calls", "run_days", "agent", _decision_count(True), _decision_scrub(True), _agent_keys),
        Store("mlflow_agent_traces", "MLflow agent traces", "trace_days", "agent", _trace_count("agents", _agent_of_experiment),
              _trace_delete("agents", _agent_of_experiment), _agent_keys),
        Store("mlflow_vyx_traces", "MLflow Vyx traces", "trace_days", "space", _trace_count("vyx", _space_of_trace),
              _trace_delete("vyx", _space_of_trace), _space_keys),
    ]


# ---------- policy groups ----------

@dataclass
class Group:
    """Rows of one store that one policy governs."""
    policy: effective.Effective
    name: str  # 'workspace' or 'space Sales'
    only: set[str] | None
    skip: set[str]


def _scope_for(kind: str, key: str) -> AiScope:
    return AiScope(space=key) if kind == "space" else AiScope(agent=key)


def groups_for(store: Store, workspace: effective.Effective) -> list[Group]:
    """Overridden spaces or agents first (each its own policy), then everything else under the workspace policy."""
    out: list[Group] = []
    overridden: set[str] = set()
    if store.scope:
        for key, display in store.keys().items():
            pol = effective.resolve(_scope_for(store.scope, key))
            if pol.source in OVERRIDE_SOURCES:
                overridden.add(key)
                out.append(Group(pol, f"{store.scope} {display}", {key}, set()))
    out.append(Group(workspace, "workspace", None, overridden))
    return out


def _policy_key(g: Group) -> str:
    return f"{g.policy.template_name} v{g.policy.version} ({g.name})"


def _add(into: dict[str, Any], *path: str, n: int) -> None:
    node = into
    for p in path[:-1]:
        node = node.setdefault(p, {})
    node[path[-1]] = node.get(path[-1], 0) + n


def _cutoff(days: int, now: datetime) -> str:
    return (now - timedelta(days=days)).isoformat(timespec="milliseconds")


def execute(dry_run: bool, now: datetime | None = None) -> dict[str, Any]:
    """Do the purge now, without the lock or the history row: {deleted, skipped_by_hold, by_policy, errors}. In a dry run `deleted` holds what a real run would
    delete. A store that fails is named in `errors`; the others still run."""
    now = now or datetime.now(timezone.utc)
    workspace = effective.resolve(AiScope())
    out: dict[str, Any] = {"deleted": {}, "skipped_by_hold": {}, "by_policy": {}, "errors": {}}
    for store in stores():
        try:
            for g in groups_for(store, workspace):
                days = getattr(g.policy.body.retention, store.days)
                if not days:
                    continue
                cutoff = _cutoff(days, now)
                held = workspace.body.retention.legal_hold or g.policy.body.retention.legal_hold
                if held or dry_run:
                    n = store.count(cutoff, g.only, g.skip)
                    if held:
                        if n:
                            _add(out["skipped_by_hold"], store.name, n=n)
                        continue
                else:
                    n = 0
                    while True:
                        gone = store.delete(cutoff, BATCH_ROWS, g.only, g.skip)
                        n += gone
                        if gone < BATCH_ROWS:
                            break
                if n:
                    _add(out["deleted"], store.name, n=n)
                _add(out["by_policy"], _policy_key(g), store.name, n=n)
        except Exception as e:  # noqa: BLE001 - one unreachable store (MLflow down) must not stop the others
            log.exception("retention purge: %s failed", store.name)
            out["errors"][store.name] = str(e)[:MAX_ERROR_CHARS]
    return out


# ---------- history ----------

def _view(r: Any) -> dict[str, Any]:
    d = dict(r)
    for k in ("deleted", "skipped_by_hold", "by_policy", "errors"):
        d[k] = json.loads(d[k])
    d["dry_run"] = bool(d["dry_run"])
    d["deleted_total"] = sum(d["deleted"].values())
    d["skipped_total"] = sum(d["skipped_by_hold"].values())
    return d


def list_runs(limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
    with db.connect(_SCHEMA) as c:
        total = c.execute("select count(*) from purge_runs").fetchone()[0]
        rows = c.execute("select * from purge_runs order by ts desc, rowid desc limit ? offset ?", (limit, offset)).fetchall()
    return [_view(r) for r in rows], total


def list_runs_after(limit: int, after: tuple[str, list[Any]] | None) -> tuple[list[dict[str, Any]], int]:
    """Newest first like `list_runs`, resumed by a keyset clause over `(ts, rowid)` (from app.pagination.sql_after). Each row carries its `rowid` as `rid` for the token."""
    where = f"where {after[0]}" if after is not None and after[0] else ""
    with db.connect(_SCHEMA) as c:
        total = c.execute("select count(*) from purge_runs").fetchone()[0]
        rows = c.execute(f"select rowid as rid, * from purge_runs {where} order by ts desc, rowid desc limit ?", [*(after[1] if after is not None and after[0] else []), limit]).fetchall()
    return [{**_view(r), "rid": r["rid"]} for r in rows], total


def get_run(run_id: str) -> dict[str, Any] | None:
    with db.connect(_SCHEMA) as c:
        r = c.execute("select * from purge_runs where id = ?", (run_id,)).fetchone()
    return _view(r) if r else None


def running_run() -> dict[str, Any] | None:
    with db.connect(_SCHEMA) as c:
        r = c.execute("select * from purge_runs where status = 'running' order by ts desc limit 1").fetchone()
    return _view(r) if r else None


def last_real_run() -> dict[str, Any] | None:
    """The newest finished run that deleted (not a dry run)."""
    with db.connect(_SCHEMA) as c:
        r = c.execute("select * from purge_runs where dry_run = 0 and status != 'running' order by ts desc, rowid desc limit 1").fetchone()
    return _view(r) if r else None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _insert(dry_run: bool, trigger: str, actor: str) -> dict[str, Any]:
    run_id = uuid.uuid4().hex[:12]
    with db.connect(_SCHEMA) as c:
        c.execute("update purge_runs set status = 'failed', error = 'The process stopped during this run', finished_at = ? where status = 'running'", (_now_iso(),))
        c.execute("insert into purge_runs (id, ts, dry_run, trigger, status, actor) values (?,?,?,?, 'running', ?)", (run_id, _now_iso(), int(dry_run), trigger, actor))
        c.execute("delete from purge_runs where id in (select id from purge_runs order by ts desc, rowid desc limit -1 offset ?)", (HISTORY_KEPT,))
    return get_run(run_id) or {}


def _finish(run_id: str, status: str, result: dict[str, Any], started: float, error: str | None) -> dict[str, Any]:
    with db.connect(_SCHEMA) as c:
        c.execute("update purge_runs set status = ?, finished_at = ?, deleted = ?, skipped_by_hold = ?, by_policy = ?, errors = ?, duration_ms = ?, error = ? where id = ?",
                  (status, _now_iso(), json.dumps(result["deleted"]), json.dumps(result["skipped_by_hold"]), json.dumps(result["by_policy"]), json.dumps(result["errors"]),
                   round((time.monotonic() - started) * 1000), error, run_id))
    return get_run(run_id) or {}


# ---------- one run at a time ----------

_start_lock = threading.Lock()


def _try_lock() -> int | None:
    fd = os.open(data_dir("ai") / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BlockingIOError:
        os.close(fd)
        return None


def _unlock(fd: int) -> None:
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)


def _in_progress() -> dict[str, Any]:
    """The running row another caller (or process) wrote right after taking the lock."""
    deadline = time.monotonic() + LOOKUP_WAIT_S
    while True:
        run = running_run()
        if run is not None:
            return run
        if time.monotonic() >= deadline:
            raise PurgeBusy("A purge is starting in another process; try again in a moment")
        time.sleep(LOOKUP_POLL_S)


def _announce(run: dict[str, Any], actor: dict[str, Any] | None) -> None:
    """The audit row and the notification of a finished run: counts only, never content."""
    from app import notify
    from app.stores import settings as settings_store

    counts = {"dry_run": run["dry_run"], "trigger": run["trigger"], "deleted": run["deleted"], "skipped_by_hold": run["skipped_by_hold"], "errors": sorted(run["errors"])}
    outcome = "success" if run["status"] == "done" and not run["errors"] else "failure"
    try:
        settings_store.record_audit(run["actor"], AUDIT_ACTION, "ai_retention", run["id"], None, counts, outcome, actor_id=(actor or {}).get("id"))
    except Exception:  # noqa: BLE001 - history is written; an audit failure must not undo a purge
        log.exception("could not audit retention run %s", run["id"])
    if run["dry_run"] or not (run["deleted_total"] or run["errors"] or run["trigger"] == "manual"):
        return
    body = f"Deleted {run['deleted_total']} item{'' if run['deleted_total'] == 1 else 's'}" + (f", kept {run['skipped_total']} under legal hold" if run["skipped_total"] else "")
    notify.emit(NOTIFY_EVENT, {"title": "AI retention purge " + ("finished" if outcome == "success" else "had errors"), "body": body, "url": "/settings/ai-governance",
                               "owner": (actor or {}).get("username"), "kind": "success" if outcome == "success" else "warning", "run_id": run["id"]})


def _work(run: dict[str, Any], fd: int, actor: dict[str, Any] | None) -> dict[str, Any]:
    started = time.monotonic()
    try:
        try:
            result = execute(run["dry_run"])
            error = "; ".join(f"{k}: {v}" for k, v in sorted(result["errors"].items())) or None
            done = _finish(run["id"], "done", result, started, error)
        except Exception as e:  # noqa: BLE001 - a run must end with a recorded outcome
            log.exception("retention purge failed")
            done = _finish(run["id"], "failed", {"deleted": {}, "skipped_by_hold": {}, "by_policy": {}, "errors": {}}, started, str(e)[:MAX_ERROR_CHARS])
        _announce(done, actor)
        return done
    finally:
        _unlock(fd)


def run_purge(dry_run: bool = False, *, trigger: str = "manual", actor: dict[str, Any] | None = None, background: bool = False) -> dict[str, Any]:
    """Run the purge, or return the run already in progress (`joined` true) instead of starting another. Foreground: returns the finished run. Background (the
    REST endpoint): returns the new `running` row at once and finishes on a thread. `actor` is the principal who asked (None for the scheduler)."""
    if trigger not in TRIGGERS:
        raise ValueError(f"trigger is one of {', '.join(TRIGGERS)}")
    with _start_lock:
        fd = _try_lock()
        if fd is None:
            return {**_in_progress(), "joined": True}
        try:
            run = _insert(dry_run, trigger, (actor or {}).get("username") or ACTOR_SYSTEM)
        except BaseException:
            _unlock(fd)
            raise
        if background:
            threading.Thread(target=_work, args=(run, fd, actor), name="ai-retention-run", daemon=True).start()
            return {**run, "joined": False}
    return {**_work(run, fd, actor), "joined": False}


# ---------- what the policies keep ----------

def _retention_row(kind: str, key: str, name: str, pol: effective.Effective) -> dict[str, Any]:
    r = pol.body.retention
    return {"kind": kind, "id": key, "name": name, "template_id": pol.template_id, "template_name": pol.template_name, "template_version": pol.version,
            "source": pol.source, "chat_days": r.chat_days, "run_days": r.run_days, "trace_days": r.trace_days, "legal_hold": r.legal_hold}


def retention_rows() -> list[dict[str, Any]]:
    """The workspace's retention rule, then one row for every Vyx space and agent that has an override of its own."""
    rows = [_retention_row("workspace", "*", "Workspace", effective.resolve(AiScope()))]
    for kind in ("space", "agent"):
        keys = _space_keys() if kind == "space" else _agent_keys()
        for key, name in sorted(keys.items(), key=lambda kv: kv[1].lower()):
            pol = effective.resolve(_scope_for(kind, key))
            if pol.source in OVERRIDE_SOURCES:
                rows.append(_retention_row(kind, key, name, pol))
    return rows


def overview() -> dict[str, Any]:
    """What `GET /retention` answers: the retention in force per scope, legal hold, the schedule and the last and current runs."""
    rows = retention_rows()
    return {"scopes": rows, "legal_hold": any(r["legal_hold"] for r in rows), "workspace_hold": rows[0]["legal_hold"],
            "stores": [{"name": s.name, "label": s.label, "days": s.days} for s in stores()], "interval_hours": INTERVAL_S // 3600,
            "batch_rows": BATCH_ROWS, "last_run": last_real_run(), "running": running_run(), "next_run_at": next_run_at()}


# ---------- schedule ----------

def _state(key: str) -> str | None:
    with db.connect(_SCHEMA) as c:
        r = c.execute("select value from purge_state where key = ?", (key,)).fetchone()
    return r["value"] if r else None


def _set_state(key: str, value: str) -> None:
    with db.connect(_SCHEMA) as c:
        c.execute("insert into purge_state (key, value) values (?, ?) on conflict(key) do update set value = excluded.value", (key, value))


def next_run_at() -> str | None:
    """When the scheduler runs next (ISO time), or None before it has planned one."""
    return _state(NEXT_RUN_KEY)


def _plan(after: datetime, base_s: float, jitter_s: float) -> str:
    when = (after + timedelta(seconds=base_s + random.uniform(0, jitter_s))).isoformat(timespec="seconds")
    _set_state(NEXT_RUN_KEY, when)
    return when


def tick(now: datetime | None = None) -> dict[str, Any] | None:
    """One scheduler step: plan the first run after a start, or run the job when it is due. The next slot is stored before the run, so a failing run waits
    for the next day instead of retrying every minute."""
    now = now or datetime.now(timezone.utc)
    due = next_run_at()
    if due is None:
        _plan(now, 0, START_DELAY_MAX_S)
        return None
    if now < datetime.fromisoformat(due):
        return None
    _plan(now, INTERVAL_S, JITTER_S)
    return run_purge(False, trigger="scheduled")


_scheduler: threading.Thread | None = None
_scheduler_lock = threading.Lock()


def _loop() -> None:
    while True:
        try:
            tick()
        except Exception:  # noqa: BLE001 - the scheduler must outlive any single failure
            log.exception("retention scheduler")
        time.sleep(TICK_S)


def start_scheduler() -> None:
    """Start the daemon thread that runs the daily purge (idempotent). Called from the application's lifespan hook."""
    global _scheduler
    if not workers.is_primary():
        return
    with _scheduler_lock:
        if _scheduler is not None and _scheduler.is_alive():
            return
        _scheduler = threading.Thread(target=_loop, name=SCHEDULER_THREAD, daemon=True)
        _scheduler.start()
