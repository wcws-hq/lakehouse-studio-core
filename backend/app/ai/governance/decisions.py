# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What the guard decided for each AI call: the `decisions` table (in `governance.sqlite`) and the questions the activity dashboard asks of it.

`record()` is called from the call path (the guard transport, the proxy hooks) and never blocks on disk and never raises: records go to a bounded
in-memory queue that one worker thread writes in batches. When the queue is full the oldest record is dropped and `status()["dropped"]` counts it, so a
stuck disk shows up on the dashboard instead of slowing model calls.

What is stored. Metadata only (ids, times, model, class, template, counts, tokens, latency, reason codes), never prompt text. With audit level
`full_sealed` the prompt and the answer are stored too, sealed for their owner (`aiprotect.seal`, subject `user:<id>`): administrators see
`content_locked`, only the owner or a legal access grant can read them. If sealing fails the content is dropped and the metadata row is kept.
Audit level `none` writes no row for a plain allowed call; any other outcome (warned, blocked, redacted, refused model, leaked secret) is always
recorded because it is a security event. Blocked, redacted, refused and leak decisions also write an audit log row (`ai.guard.<decision>`).
"""
import json
import logging
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from app.ai.governance import db, review

log = logging.getLogger("uvicorn.error")

DECISIONS = ("allowed", "warned", "redacted", "blocked", "refused_model", "leak_flagged")
AUDITED = ("blocked", "redacted", "refused_model", "leak_flagged")
AUDIT_EVENTS = (*AUDITED, "error")  # `error`: the guard itself failed and let a call through under an open policy
QUEUE_MAX = 5000
BATCH_MAX = 200
DRAIN_TIMEOUT_S = 5.0
PROMPT_LABEL = "ai_decisions.prompt"
RESPONSE_LABEL = "ai_decisions.response"
SUMMARY_SCAN_CAP = 50_000
MAX_DAYS = 366
PAGE_DEFAULT = 50
PAGE_MAX = 200
NOTIFY_WINDOW_S = 600.0  # at most one notification per template and event in this window, with the count of calls it stands for
NOTIFY_GRACE_S = 1.0  # the summary timer fires this long after the window ends, so the window has certainly expired when it looks
TOP_N = 20

SCHEMA = """
create table if not exists decisions (
  id text primary key, ts text not null, user_id text, username text, source text, purpose text, call text not null default 'chat',
  model text, model_class text, template_id text, template_name text, template_version integer, policy_source text,
  scope text not null default '{}', decision text not null, reasons text not null default '[]', entity_counts text not null default '{}',
  latency_ms integer, preflight_ms real, tokens_in integer, tokens_out integer, prompt_hash text, sealed_prompt text, sealed_response text);
create index if not exists decisions_ts on decisions (ts);
create index if not exists decisions_decision on decisions (decision, ts);
create index if not exists decisions_template on decisions (template_id, ts);
create index if not exists decisions_model on decisions (model, ts);
create table if not exists notify_windows (
  event text not null, template text not null, window_start real not null, suppressed integer not null default 0, primary key (event, template));
""" + review.SCHEMA

_COLUMNS = ("id", "ts", "user_id", "username", "source", "purpose", "call", "model", "model_class", "template_id", "template_name", "template_version",
            "policy_source", "scope", "decision", "reasons", "entity_counts", "latency_ms", "preflight_ms", "tokens_in", "tokens_out", "prompt_hash")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class Decision:
    """One call's outcome. `payload` ({prompt, response}) is kept only until the worker has sealed it, and only when `audit_level` is `full_sealed`."""
    decision: str
    user_id: str | None = None
    username: str | None = None
    source: str | None = None
    purpose: str | None = None
    call: str = "chat"
    model: str | None = None
    model_class: str | None = None
    template_id: str | None = None
    template_name: str | None = None
    template_version: int | None = None
    policy_source: str | None = None
    scope: dict[str, Any] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    entity_counts: dict[str, int] = field(default_factory=dict)
    latency_ms: int | None = None
    preflight_ms: float | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    prompt_hash: str | None = None
    audit_level: str = "metadata"
    review: bool = False  # the policy queues blocked and flagged calls for review
    events: list[str] = field(default_factory=list)  # decisions that also write an audit row and may notify (a redacted call that leaked is both)
    payload: dict[str, Any] | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    ts: str = field(default_factory=now_iso)

    def should_store(self) -> bool:
        return not (self.decision == "allowed" and self.audit_level == "none")


# ---------------------------------------------------------------- queue and worker

_cv = threading.Condition()
_queue: deque[Decision] = deque()
_state = {"dropped": 0, "written": 0, "failed": 0, "busy": False, "thread": None}


def status() -> dict[str, Any]:
    with _cv:
        return {"queue_depth": len(_queue), "queue_max": QUEUE_MAX, "dropped": _state["dropped"], "written": _state["written"], "failed": _state["failed"]}


def record(d: Decision) -> None:
    """Queue `d` for writing. Never blocks on the database, never raises."""
    try:
        if not d.should_store():
            return
        with _cv:
            if len(_queue) >= QUEUE_MAX:
                _queue.popleft()
                _state["dropped"] += 1
            _queue.append(d)
            if _state["thread"] is None or not _state["thread"].is_alive():
                _state["thread"] = threading.Thread(target=_work, name="ai-decisions", daemon=True)
                _state["thread"].start()
            _cv.notify()
    except Exception:  # noqa: BLE001 - recording must never break the call it describes
        log.exception("ai decision could not be queued")


def drain(timeout: float = DRAIN_TIMEOUT_S) -> bool:
    """Wait until everything queued so far is written (tests, shutdown). True when the queue is empty and idle."""
    deadline = time.monotonic() + timeout
    with _cv:
        while _queue or _state["busy"]:
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            _cv.wait(min(left, 0.05))
    return True


def _work() -> None:
    while True:
        with _cv:
            while not _queue:
                _state["busy"] = False
                _cv.notify_all()
                if not _cv.wait(30):
                    if not _queue:
                        _state["thread"] = None
                        return
            batch = [_queue.popleft() for _ in range(min(BATCH_MAX, len(_queue)))]
            _state["busy"] = True
        try:
            _write(batch)
            with _cv:
                _state["written"] += len(batch)
        except Exception:  # noqa: BLE001 - logged without content; the batch is counted as failed
            log.exception("ai decision batch of %d could not be written", len(batch))
            with _cv:
                _state["failed"] += len(batch)
        for d in batch:
            try:
                _announce(d)
            except Exception:  # noqa: BLE001
                log.exception("ai decision announcement failed")


def _seal(d: Decision) -> tuple[str | None, str | None]:
    if d.audit_level != "full_sealed" or not d.payload:
        return None, None
    try:
        from app import aiprotect

        subject = aiprotect.user_subject(d.user_id) if d.user_id else aiprotect.WORKSPACE_SUBJECT
        out = []
        for key, label in (("prompt", PROMPT_LABEL), ("response", RESPONSE_LABEL)):
            value = d.payload.get(key)
            token = aiprotect.seal(value, subject=subject, label=label) if value else None
            if token is not None and not aiprotect.is_sealed(token):
                return None, None  # sealing is switched off or did nothing: never store the content in clear
            out.append(token)
        return out[0], out[1]
    except Exception:  # noqa: BLE001 - the content is dropped, the metadata row is kept
        log.warning("ai decision %s: content could not be sealed and was not stored", d.id)
        return None, None


def _write(batch: list[Decision]) -> None:
    rows = []
    for d in batch:
        sp, sr = _seal(d)
        d.payload = None
        rows.append((d.id, d.ts, d.user_id, d.username, d.source, d.purpose, d.call, d.model, d.model_class, d.template_id, d.template_name,
                     d.template_version, d.policy_source, json.dumps(d.scope), d.decision, json.dumps(d.reasons), json.dumps(d.entity_counts),
                     d.latency_ms, d.preflight_ms, d.tokens_in, d.tokens_out, d.prompt_hash, sp, sr))
    with db.connect(SCHEMA) as c:
        c.executemany(f"insert or ignore into decisions ({','.join(_COLUMNS)}, sealed_prompt, sealed_response) values ({','.join('?' * (len(_COLUMNS) + 2))})", rows)
        for d in batch:
            if d.review and d.decision in ("blocked", "warned", "redacted", "leak_flagged", "refused_model"):
                review.create_item(c, decision_id=d.id, user=d.user_id or "", username=d.username or "", template=d.template_name or "",
                                   decision=d.decision, reasons=d.reasons, prompt_hash=d.prompt_hash)


# ---------------------------------------------------------------- audit and notifications

_NOTIFY_EVENT = {"blocked": "ai.guard.blocked", "refused_model": "ai.guard.blocked", "leak_flagged": "ai.guard.leak_flagged"}
_NOTIFY_TEXT = {
    "ai.guard.blocked": ("AI calls were blocked by policy", "{n} AI call{s} {were} blocked or refused by the {template} policy{window}. Open AI governance activity to see why."),
    "ai.guard.leak_flagged": ("A secret or card number appeared in an AI answer", "{n} AI answer{s} under the {template} policy held a secret or card number{window}. Open AI governance activity to see the models involved."),
}


def _audit(d: Decision, event: str) -> None:
    from app.stores import settings as settings_store

    details = {"template": d.template_name, "template_version": d.template_version, "model": d.model, "model_class": d.model_class, "source": d.source,
               "purpose": d.purpose, "call": d.call, "reasons": d.reasons, "entities": d.entity_counts, "entity_total": sum(d.entity_counts.values()),
               "decision_id": d.id}
    settings_store.record_audit(d.username or "unknown", f"ai.guard.{event}", "ai_call", d.id, d.model, details,
                                outcome="denied" if event in ("blocked", "refused_model") else "failure" if event == "error" else "success", actor_id=d.user_id)


def _announce(d: Decision) -> None:
    events = d.events or ([d.decision] if d.decision in AUDITED else [])
    for event in events:
        if event not in AUDIT_EVENTS:
            continue
        try:
            _audit(d, event)
        except Exception:  # noqa: BLE001 - the decision row is already written
            log.exception("ai.guard audit row failed")
        if event in _NOTIFY_EVENT:
            _notify(_NOTIFY_EVENT[event], d.template_name or "current")


def claim_notice(event: str, template: str, *, now: float | None = None) -> tuple[bool, int]:
    """Count one `event` of `template` against its notification window, in `governance.sqlite` so the API and the LiteLLM proxy (both record decisions)
    share it. Returns (send now, events counted while the last window was open and never reported). The first event after a window ended sends and opens
    the next window; events inside it only add to the count."""
    t = time.time() if now is None else now
    with db.connect(SCHEMA) as c:
        c.execute("begin immediate")
        row = c.execute("select window_start, suppressed from notify_windows where event = ? and template = ?", (event, template)).fetchone()
        if row is not None and t - row["window_start"] < NOTIFY_WINDOW_S:
            c.execute("update notify_windows set suppressed = suppressed + 1 where event = ? and template = ?", (event, template))
            return False, 0
        carried = row["suppressed"] if row else 0
        c.execute("insert into notify_windows (event, template, window_start, suppressed) values (?,?,?,0) "
                  "on conflict (event, template) do update set window_start = excluded.window_start, suppressed = 0", (event, template, t))
        return True, carried


def claim_summary(event: str, template: str, *, now: float | None = None) -> int:
    """At the end of a window: the number of events it counted and nobody reported (0 when none, or when a newer window is already open). A non-zero
    answer opens the next window, so a sustained burst reports once per window; the claim is atomic, so only one process sends it."""
    t = time.time() if now is None else now
    with db.connect(SCHEMA) as c:
        c.execute("begin immediate")
        row = c.execute("select window_start, suppressed from notify_windows where event = ? and template = ?", (event, template)).fetchone()
        if row is None or t - row["window_start"] < NOTIFY_WINDOW_S:
            return 0
        if row["suppressed"] == 0:
            c.execute("delete from notify_windows where event = ? and template = ?", (event, template))
            return 0
        c.execute("update notify_windows set window_start = ?, suppressed = 0 where event = ? and template = ?", (t, event, template))
        return row["suppressed"]


def _notify(event: str, template: str) -> None:
    """The first event of a template goes out at once. Later ones inside the window only count; one summary with the count goes out when it ends."""
    send, carried = claim_notice(event, template)
    if not send:
        return
    _emit(event, template, 1 + carried, carried > 0)
    _start_window(event, template)


def _start_window(event: str, template: str) -> None:
    timer = threading.Timer(NOTIFY_WINDOW_S + NOTIFY_GRACE_S, _window_end, args=(event, template))
    timer.daemon = True
    timer.start()


def _window_end(event: str, template: str) -> None:
    n = claim_summary(event, template)
    if n:
        _emit(event, template, n, True)
        _start_window(event, template)


def _emit(event: str, template: str, n: int, summary: bool) -> None:
    try:
        from app import notify

        title, body = _NOTIFY_TEXT[event]
        window = f" in the last {int(NOTIFY_WINDOW_S // 60)} minutes" if summary else ""
        notify.emit(event, {"title": title, "kind": "warning", "url": "/ai-governance/activity",
                            "body": body.format(n=n, s="" if n == 1 else "s", were="was" if n == 1 else "were", template=template, window=window)})
    except Exception:  # noqa: BLE001
        log.exception("ai.guard notification failed")


# ---------------------------------------------------------------- queries

def _since(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=max(1, min(days, MAX_DAYS)))).isoformat(timespec="milliseconds")


def _loads(raw: str | None, default: Any) -> Any:
    try:
        return json.loads(raw) if raw else default
    except ValueError:
        return default


def _public(r: Any) -> dict[str, Any]:
    out = {k: r[k] for k in _COLUMNS}
    out["scope"] = _loads(r["scope"], {})
    out["reasons"] = _loads(r["reasons"], [])
    out["entity_counts"] = _loads(r["entity_counts"], {})
    out["has_content"] = bool(r["sealed_prompt"] or r["sealed_response"])
    return out


def summary(days: int) -> dict[str, Any]:
    """Counts and timings for the dashboard over the last `days` days. Metadata only."""
    since = _since(days)
    with db.connect(SCHEMA) as c:
        def grouped(col: str, extra: str = "") -> list[dict[str, Any]]:
            return [{"key": r[0], "calls": r[1], "tokens_in": r[2] or 0, "tokens_out": r[3] or 0} for r in c.execute(
                f"select {col}, count(*), sum(tokens_in), sum(tokens_out) from decisions where ts >= ? {extra} group by {col} order by count(*) desc limit {TOP_N}", (since,))]
        totals = c.execute("select count(*), coalesce(sum(tokens_in),0), coalesce(sum(tokens_out),0), avg(preflight_ms) from decisions where ts >= ?", (since,)).fetchone()
        by_decision = {r[0]: r[1] for r in c.execute("select decision, count(*) from decisions where ts >= ? group by decision", (since,))}
        n_pre = c.execute("select count(*) from decisions where ts >= ? and preflight_ms is not null", (since,)).fetchone()[0]
        p95 = c.execute("select preflight_ms from decisions where ts >= ? and preflight_ms is not null order by preflight_ms limit 1 offset ?",
                        (since, max(0, int(n_pre * 0.95) - 1 if n_pre else 0))).fetchone() if n_pre else None
        reasons: dict[str, int] = {}
        entities: dict[str, int] = {}
        scanned = 0
        for r in c.execute("select reasons, entity_counts from decisions where ts >= ? and (reasons != '[]' or entity_counts != '{}') limit ?", (since, SUMMARY_SCAN_CAP)):
            scanned += 1
            for reason in _loads(r["reasons"], []):
                reasons[reason] = reasons.get(reason, 0) + 1
            for entity, n in _loads(r["entity_counts"], {}).items():
                entities[entity] = entities.get(entity, 0) + int(n)
        by_model, by_template, by_source = grouped("model"), grouped("template_name"), grouped("source")
        review_open = c.execute("select count(*) from review_items where status in ('open', 'escalated')").fetchone()[0]

    def top(m: dict[str, int]) -> list[dict[str, Any]]:
        return [{"key": k, "count": v} for k, v in sorted(m.items(), key=lambda kv: -kv[1])[:TOP_N]]

    return {"days": days, "since": since, "calls": totals[0], "tokens_in": totals[1], "tokens_out": totals[2],
            "preflight_ms": {"avg": round(totals[3], 3) if totals[3] is not None else None, "p95": round(p95[0], 3) if p95 else None},
            "by_decision": {k: by_decision.get(k, 0) for k in DECISIONS}, "by_model": by_model, "by_template": by_template,
            "by_source": by_source, "blocked_reasons": top(reasons), "entities": top(entities), "truncated": scanned >= SUMMARY_SCAN_CAP,
            "review_open": review_open}


def series(days: int, bucket: str) -> list[dict[str, Any]]:
    """One point per `bucket` (hour or day) over the last `days` days, oldest first, empty buckets included."""
    width = 13 if bucket == "hour" else 10
    since = _since(days)
    with db.connect(SCHEMA) as c:
        rows = c.execute(f"select substr(ts, 1, {width}) t, decision, count(*), coalesce(sum(coalesce(tokens_in,0)+coalesce(tokens_out,0)),0) from decisions "
                         "where ts >= ? group by t, decision", (since,)).fetchall()
    points: dict[str, dict[str, Any]] = {}
    step = timedelta(hours=1) if bucket == "hour" else timedelta(days=1)
    cursor = datetime.fromisoformat(since).astimezone(timezone.utc)
    cursor = cursor.replace(minute=0, second=0, microsecond=0, **({} if bucket == "hour" else {"hour": 0}))
    end = datetime.now(timezone.utc)
    while cursor <= end:
        key = cursor.isoformat(timespec="hours" if bucket == "hour" else "seconds")[:width]
        points[key] = {"t": key + (":00:00Z" if bucket == "hour" else "T00:00:00Z"), "calls": 0, "tokens": 0, **{d: 0 for d in DECISIONS}}
        cursor += step
    for r in rows:
        p = points.get(r[0])
        if p is not None:
            p[r[1]] += r[2]
            p["calls"] += r[2]
            p["tokens"] += r[3]
    return list(points.values())


def listing(*, decision: str | None = None, model: str | None = None, template: str | None = None, user: str | None = None, source: str | None = None,
            purpose: str | None = None, since: str | None = None, until: str | None = None, limit: int = PAGE_DEFAULT, cursor: str | None = None) -> dict[str, Any]:
    """Newest first, metadata only. `cursor` is the `next_cursor` of the previous page."""
    limit = max(1, min(limit, PAGE_MAX))
    where, args = [], []
    for col, value in (("decision", decision), ("model", model), ("template_id", template), ("source", source), ("purpose", purpose)):
        if value:
            where.append(f"{col} = ?")
            args.append(value)
    if user:
        where.append("(user_id = ? or username = ?)")
        args += [user, user]
    if since:
        where.append("ts >= ?")
        args.append(since)
    if until:
        where.append("ts <= ?")
        args.append(until)
    if cursor:
        ts, _, rid = cursor.partition("|")
        where.append("(ts < ? or (ts = ? and id < ?))")
        args += [ts, ts, rid]
    sql = "select * from decisions" + (" where " + " and ".join(where) if where else "") + " order by ts desc, id desc limit ?"
    with db.connect(SCHEMA) as c:
        rows = c.execute(sql, (*args, limit + 1)).fetchall()
    page = rows[:limit]
    return {"items": [_public(r) for r in page], "next_cursor": f"{page[-1]['ts']}|{page[-1]['id']}" if len(rows) > limit else None}


def get(decision_id: str) -> dict[str, Any] | None:
    """One decision with its metadata. The sealed content is opened only if the current principal may (owner, or a legal access grant); otherwise
    `content` is None and `content_locked` is true."""
    with db.connect(SCHEMA) as c:
        r = c.execute("select * from decisions where id = ?", (decision_id,)).fetchone()
    if r is None:
        return None
    out = _public(r)
    out["content"], out["content_locked"] = None, False
    if r["sealed_prompt"] or r["sealed_response"]:
        from app import aiprotect

        subject = aiprotect.user_subject(r["user_id"]) if r["user_id"] else aiprotect.WORKSPACE_SUBJECT
        try:
            out["content"] = {"prompt": aiprotect.open(r["sealed_prompt"], subject=subject, label=PROMPT_LABEL, as_json=True) if r["sealed_prompt"] else None,
                              "response": aiprotect.open(r["sealed_response"], subject=subject, label=RESPONSE_LABEL) if r["sealed_response"] else None}
        except aiprotect.Locked:
            out["content_locked"] = True
        except aiprotect.Erased:
            out["content_erased"] = True
    return out
