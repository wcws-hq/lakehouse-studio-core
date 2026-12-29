# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Quotas and cost limits: who may use how much of the workspace per UTC day.

Kinds (`KINDS`) have no limit until one is set. A `workspace` limit applies to the sum over everyone, a `user` default to each person, and a per-user
override (keyed by principal id) replaces that default for one person; an override of null means unlimited for that person. Workspace-wide kinds
(serverless spend, storage) accept only a workspace limit. Administrators are not exempt from workspace limits.

State, all per environment in `<data root>/ops/ops.sqlite` (`app/stores/ops.py`):
    kv `quotas`      the limits (workspace, user_default, overrides)
    usage_daily      the ledger: (day, scope, principal_id, metric, amount), incremented on every use, pruned after 120 days
    quota_notices    one row per (day, person, quota) that has been notified, so a refusal storm sends one notification
Running statements are counted in memory (`statement`). Storage is a cached walk of the data root, refreshed in the background at most every 5 minutes.

Refusals raise `QuotaExceeded`, an `EngineError` (so the SQL editor, jobs, alerts, kernels, apps and dashboards show its plain message) that
`handler` turns into HTTP 429 `{detail, code: "quota_exceeded", quota, limit, used, scope, resets_at}` where a route lets it through.
"""
import logging
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from app.engines.base import EngineError
from app.paths import data_root, duckdb_file
from app.stores import ops as store
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")

CONFIG_KEY = "quotas"
RETENTION_DAYS = 120
STORAGE_REFRESH_SECONDS = 300
CONFIG_TTL_SECONDS = 2.0
AUDIT_THROTTLE_SECONDS = 60.0
ANONYMOUS = "anonymous"
WORKSPACE, USER = "workspace", "user"

SCHEMA = """
create table if not exists usage_daily (
    day text not null, scope text not null, principal_id text not null default '', metric text not null, amount real not null default 0,
    primary key (day, scope, principal_id, metric));
create index if not exists usage_daily_metric on usage_daily (metric, day);
create table if not exists quota_notices (day text not null, principal_id text not null, quota text not null, primary key (day, principal_id, quota));
"""

# kind: label, unit (for the UI), period ("day" resets at 00:00 UTC, "now" is a live level), scopes that accept a limit, ledger metric (None: not in the ledger)
KINDS: dict[str, dict[str, Any]] = {
    "max_concurrent_queries": {"label": "Concurrent queries", "unit": "count", "period": "now", "scopes": [WORKSPACE, USER], "metric": None,
                               "description": "Governed statements running at the same moment (SQL editor, jobs, alerts, dashboards, notebooks, apps)."},
    "sql_seconds_per_day": {"label": "SQL run time per day", "unit": "seconds", "period": "day", "scopes": [WORKSPACE, USER], "metric": "sql_seconds",
                            "description": "Sum of the wall-clock time of governed statements."},
    "export_rows_per_day": {"label": "Exported rows per day", "unit": "rows", "period": "day", "scopes": [WORKSPACE, USER], "metric": "export_rows",
                            "description": "Rows written to downloads, from query exports and from the results grid."},
    "ai_tokens_per_day": {"label": "AI tokens per day", "unit": "tokens", "period": "day", "scopes": [WORKSPACE, USER], "metric": "ai_tokens",
                          "description": "Tokens used by requests made through the AI gateway: Playground, Vyx, agents, summaries and embeddings, and calls made with a virtual key (counted for the key's user)."},
    "docintel_pages_per_day": {"label": "Document pages per day", "unit": "count", "period": "day", "scopes": [WORKSPACE, USER], "metric": "docintel_pages",
                               "description": "Pages of documents parsed by Document Intelligence (a parse answered from the cache costs nothing)."},
    "docintel_tokens_per_day": {"label": "Document Intelligence tokens per day", "unit": "tokens", "period": "day", "scopes": [WORKSPACE, USER], "metric": "docintel_tokens",
                                "description": "Tokens used by Document Intelligence model calls (extraction, classification, decisions, embeddings). Also counted in AI tokens per day."},
    "lakebase_requests_per_day": {"label": "Managed PostgreSQL Data API requests per day", "unit": "count", "period": "day", "scopes": [WORKSPACE, USER], "metric": "lakebase_requests",
                                  "description": "Requests that went through the Managed PostgreSQL Data API proxy (/api/lakebase/<instance>/rest). Refused requests are not counted."},
    "ai_spend_per_day": {"label": "AI spend per day", "unit": "usd", "period": "day", "scopes": [WORKSPACE, USER], "metric": None,
                         "description": "Cost recorded in the AI request log, for all traffic through the gateway, virtual keys included. A person's own spend is the cost of the calls recorded with their name: calls made by them in the app and with a virtual key that belongs to them. Older log rows do not name anyone, so they count only toward the workspace."},
    "serverless_spend_per_day": {"label": "Serverless spend per day", "unit": "usd", "period": "day", "scopes": [WORKSPACE], "metric": None,
                                 "description": "Estimated cost of serverless worker uptime today (hourly price times uptime); a worker that is already up keeps running."},
    "storage_bytes": {"label": "Storage", "unit": "bytes", "period": "total", "scopes": [WORKSPACE], "metric": None,
                      "description": "Size of this environment's data root plus its warehouse file, measured at most every 5 minutes."},
}
_INTEGER_UNITS = ("count", "seconds", "rows", "tokens", "bytes")
_MAX_LIMIT = 1e15
_METRICS = ("sql_seconds", "queries", "export_rows", "ai_tokens", "docintel_pages", "docintel_tokens", "lakebase_requests", "refused")

_lock = threading.Lock()
_running: dict[str, int] = {}
_running_total = 0
_cfg_cache: tuple[float, dict[str, Any]] | None = None
_pruned_day: str | None = None
_audited: dict[tuple[str, str], float] = {}
_storage: dict[str, Any] = {"bytes": None, "duckdb_bytes": None, "measured_at": None, "monotonic": 0.0, "refreshing": False}


class QuotaExceeded(EngineError):
    """A limit refuses this request. `str(e)` is the plain message shown to the person."""

    def __init__(self, kind: str, scope: str, limit: float, used: float, message: str, resets_at: str | None) -> None:
        super().__init__(message)
        self.kind, self.scope, self.limit, self.used, self.resets_at = kind, scope, limit, used, resets_at

    def body(self) -> dict[str, Any]:
        return {"detail": str(self), "code": "quota_exceeded", "quota": self.kind, "limit": self.limit, "used": self.used, "scope": self.scope, "resets_at": self.resets_at}


async def handler(_request: Any, exc: QuotaExceeded) -> Any:
    """Exception handler for the app: HTTP 429 with the structured body."""
    from fastapi.responses import JSONResponse
    return JSONResponse(exc.body(), status_code=429)


# ---------------------------------------------------------------- time and people

def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def resets_at() -> str:
    now = datetime.now(timezone.utc)
    return (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).isoformat(timespec="seconds")


def _principal() -> tuple[str, str]:
    """(principal id, username) of whoever the governance context says is running this; the anonymous caller has no id."""
    from app.governance.context import current_principal
    try:
        p = current_principal()
    except settings_store.StoreError:
        return ANONYMOUS, ANONYMOUS
    return p.get("id") or ANONYMOUS, p.get("username") or ANONYMOUS


# ---------------------------------------------------------------- limits

def _empty() -> dict[str, Any]:
    return {"workspace": {}, "user_default": {}, "overrides": {}}


def config() -> dict[str, Any]:
    """The stored limits (cached for a couple of seconds): {workspace: {kind: n}, user_default: {kind: n}, overrides: {principal_id: {username, limits, updated_at, updated_by}}}."""
    global _cfg_cache
    cached = _cfg_cache
    if cached and time.monotonic() - cached[0] < CONFIG_TTL_SECONDS:
        return cached[1]
    stored = store.kv_get(CONFIG_KEY) or {}
    cfg = {**_empty(), **{k: v for k, v in stored.items() if k in ("workspace", "user_default", "overrides")}}
    _cfg_cache = (time.monotonic(), cfg)
    return cfg


def _save(cfg: dict[str, Any]) -> None:
    global _cfg_cache
    store.kv_set(CONFIG_KEY, cfg)
    _cfg_cache = None


def limits_for(kind: str, pid: str, cfg: dict[str, Any] | None = None) -> list[tuple[str, float]]:
    """The limits that apply to this person for `kind`, workspace first: [(scope, limit)]. An override replaces the user default, including with null (unlimited)."""
    cfg = cfg or config()
    out: list[tuple[str, float]] = []
    ws = cfg["workspace"].get(kind)
    if ws is not None:
        out.append((WORKSPACE, ws))
    if USER in KINDS[kind]["scopes"]:
        override = cfg["overrides"].get(pid)
        value = override["limits"].get(kind) if override and kind in override["limits"] else cfg["user_default"].get(kind)
        if value is not None:
            out.append((USER, value))
    return out


def user_limit_source(kind: str, pid: str, cfg: dict[str, Any] | None = None) -> str:
    """Where this person's own limit for `kind` comes from: override, default or none."""
    cfg = cfg or config()
    override = cfg["overrides"].get(pid)
    if override and kind in override["limits"]:
        return "override"
    return "default" if cfg["user_default"].get(kind) is not None else "none"


def _any_limit(kind: str, cfg: dict[str, Any]) -> bool:
    return cfg["workspace"].get(kind) is not None or cfg["user_default"].get(kind) is not None or any(
        o["limits"].get(kind) is not None for o in cfg["overrides"].values())


def validate_limits(values: dict[str, Any], scope: str) -> dict[str, float | int | None]:
    """Checks `{kind: number | null}` for `scope` and returns it normalised. Raises settings_store.Invalid with a plain message."""
    if not isinstance(values, dict):
        raise settings_store.Invalid("Limits must be an object of quota names and numbers")
    out: dict[str, float | int | None] = {}
    for kind, raw in values.items():
        spec = KINDS.get(kind)
        if spec is None:
            raise settings_store.Invalid(f"Unknown quota {kind!r}")
        if scope not in spec["scopes"]:
            raise settings_store.Invalid(f"{spec['label']} has no per-person limit; it is set for the whole workspace only")
        if raw is None:
            out[kind] = None
            continue
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw != raw:
            raise settings_store.Invalid(f"{spec['label']} must be a number or empty")
        if raw <= 0:
            raise settings_store.Invalid(f"{spec['label']} must be greater than zero (leave it empty for no limit)")
        if raw > _MAX_LIMIT:
            raise settings_store.Invalid(f"{spec['label']} is too large")
        if spec["unit"] in _INTEGER_UNITS:
            if raw != int(raw):
                raise settings_store.Invalid(f"{spec['label']} must be a whole number")
            out[kind] = int(raw)
        else:
            out[kind] = round(float(raw), 2)
            if out[kind] <= 0:
                raise settings_store.Invalid(f"{spec['label']} must be at least 0.01")
    return out


def set_defaults(workspace: dict[str, Any] | None, user_default: dict[str, Any] | None, actor: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Replaces the workspace and/or per-user default limits (a map that is None is left alone). Returns (before, after) of the two maps."""
    cfg = {**_empty(), **(store.kv_get(CONFIG_KEY) or {})}
    before = {"workspace": dict(cfg["workspace"]), "user_default": dict(cfg["user_default"])}
    if workspace is not None:
        cfg["workspace"] = {k: v for k, v in validate_limits(workspace, WORKSPACE).items() if v is not None}
    if user_default is not None:
        cfg["user_default"] = {k: v for k, v in validate_limits(user_default, USER).items() if v is not None}
    _save(cfg)
    return before, {"workspace": dict(cfg["workspace"]), "user_default": dict(cfg["user_default"])}


def set_override(pid: str, username: str, limits: dict[str, Any], actor: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Per-person limits that replace the default for the kinds named (null: unlimited for this person). Returns (before, after) of that person's limits."""
    cfg = {**_empty(), **(store.kv_get(CONFIG_KEY) or {})}
    before = cfg["overrides"].get(pid)
    clean = validate_limits(limits, USER)
    if not clean:
        raise settings_store.Invalid("Choose at least one limit for this person")
    cfg["overrides"][pid] = {"username": username, "limits": clean, "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "updated_by": actor}
    _save(cfg)
    return (before["limits"] if before else None), clean


def remove_override(pid: str) -> dict[str, Any] | None:
    cfg = {**_empty(), **(store.kv_get(CONFIG_KEY) or {})}
    before = cfg["overrides"].pop(pid, None)
    if before is not None:
        _save(cfg)
    return before["limits"] if before else None


# ---------------------------------------------------------------- the ledger

def _prune(c: Any, day: str) -> None:
    global _pruned_day
    if _pruned_day == day:
        return
    cutoff = (datetime.fromisoformat(day) - timedelta(days=RETENTION_DAYS)).date().isoformat()
    c.execute("delete from usage_daily where day < ?", (cutoff,))
    c.execute("delete from quota_notices where day < ?", (cutoff,))
    _pruned_day = day


def record(amounts: dict[str, float], pid: str | None = None) -> None:
    """Adds `amounts` ({metric: n}) to today's workspace row and to the person's row (the current principal unless `pid` is given)."""
    pid = pid or _principal()[0]
    day = today()
    rows = [(day, scope, "" if scope == WORKSPACE else pid, metric, float(n)) for metric, n in amounts.items() if n for scope in (WORKSPACE, USER)]
    if not rows:
        return
    with closing(store.connect(SCHEMA)) as c, c:
        c.executemany("insert into usage_daily (day, scope, principal_id, metric, amount) values (?,?,?,?,?) "
                      "on conflict(day, scope, principal_id, metric) do update set amount = amount + excluded.amount", rows)
        _prune(c, day)


def _ledger(metric: str, scope: str, pid: str, day: str | None = None) -> float:
    with closing(store.connect(SCHEMA)) as c:
        row = c.execute("select amount from usage_daily where day=? and scope=? and principal_id=? and metric=?",
                        (day or today(), scope, "" if scope == WORKSPACE else pid, metric)).fetchone()
    return float(row["amount"]) if row else 0.0


# ---------------------------------------------------------------- workspace-wide measurements

def _ai_today() -> dict[str, float]:
    from app.stores import ai
    return ai.daily_totals(1).get(today(), {"cost": 0.0, "tokens": 0})


def _serverless_today() -> float:
    from app.stores import serverless
    return serverless.spend_all_today()


def _measure() -> None:
    from app.ops import health
    try:
        root = data_root().resolve()
        total = health.data_root_bytes(max_age=STORAGE_REFRESH_SECONDS)
        warehouse = duckdb_file()
        files = [warehouse, warehouse.with_name(warehouse.name + ".wal")]
        duck = 0
        for f in files:
            try:
                duck += f.stat().st_size
            except OSError:
                continue
        inside = warehouse.resolve().is_relative_to(root)
        _storage.update(bytes=total + (0 if inside else duck), duckdb_bytes=duck,
                        measured_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), monotonic=time.monotonic())
        with closing(store.connect(SCHEMA)) as c, c:  # one point per day (the latest measurement) for the usage chart
            c.execute("insert into usage_daily (day, scope, principal_id, metric, amount) values (?, 'workspace', '', 'storage_bytes', ?) "
                      "on conflict(day, scope, principal_id, metric) do update set amount = excluded.amount", (today(), _storage["bytes"]))
    except Exception:  # noqa: BLE001 - a failed walk must never break a request; the old figure stays
        log.exception("storage measurement failed")
    finally:
        _storage["refreshing"] = False


def storage(wait: bool = False) -> dict[str, Any]:
    """{bytes, duckdb_bytes, measured_at}: the cached figure (None until the first walk finishes). The walk runs in the background when the figure is
    older than 5 minutes; `wait=True` runs the first walk in the caller."""
    with _lock:
        stale = _storage["measured_at"] is None or time.monotonic() - _storage["monotonic"] > STORAGE_REFRESH_SECONDS
        start = stale and not _storage["refreshing"]
        if start:
            _storage["refreshing"] = True
    if start:
        if wait and _storage["measured_at"] is None:
            _measure()
        else:
            threading.Thread(target=_measure, daemon=True, name="quota-storage").start()
    return {k: _storage[k] for k in ("bytes", "duckdb_bytes", "measured_at")}


def usage_of(kind: str, scope: str, pid: str) -> float | None:
    """Current use of `kind` by `scope` (the person `pid`, or everyone). None when it cannot be measured yet."""
    if kind == "max_concurrent_queries":
        with _lock:
            return float(_running_total if scope == WORKSPACE else _running.get(pid, 0))
    if kind == "ai_spend_per_day":
        if scope == USER:
            from app.stores import ai
            return float(ai.principal_spend(pid, today()))
        return float(_ai_today()["cost"])
    if kind == "serverless_spend_per_day":
        return _serverless_today()
    if kind == "storage_bytes":
        b = storage()["bytes"]
        return None if b is None else float(b)
    return _ledger(KINDS[kind]["metric"], scope, pid)


# ---------------------------------------------------------------- refusals

def _fmt(kind: str, n: float) -> str:
    unit = KINDS[kind]["unit"]
    if unit == "seconds":
        s = round(n)
        h, rem = divmod(s, 3600)
        m, sec = divmod(rem, 60)
        return f"{h} h {m} min" if h else (f"{m} min {sec} s" if m else f"{sec} s")
    if unit == "usd":
        return f"${n:,.2f}"
    if unit == "bytes":
        v = float(n)
        for name in ("bytes", "KB", "MB", "GB", "TB"):
            if v < 1024 or name == "TB":
                return f"{round(v)} {name}" if name == "bytes" else f"{v:,.1f} {name}"
            v /= 1024
    return f"{round(n):,}"


def _until_reset() -> str:
    left = datetime.fromisoformat(resets_at()) - datetime.now(timezone.utc)
    minutes = max(1, round(left.total_seconds() / 60))
    h, m = divmod(minutes, 60)
    return f"in {h} h {m} min" if h else f"in {m} min"


def _message(kind: str, scope: str, limit: float, used: float) -> str:
    who = "Your" if scope == USER else "The workspace"
    lim, now = _fmt(kind, limit), _fmt(kind, used)
    reset = f" It resets at 00:00 UTC ({_until_reset()})."
    if kind == "max_concurrent_queries":
        return f"{who} limit of {lim} {'query' if limit == 1 else 'queries'} at a time is reached ({now} running). Wait for one to finish and run it again."
    if kind == "sql_seconds_per_day":
        return f"{who} limit of {lim} of SQL run time per day is used up ({now} so far today, UTC).{reset}"
    if kind == "export_rows_per_day":
        return f"{who} limit of {lim} exported rows per day is reached ({now} so far today, UTC).{reset}"
    if kind == "ai_tokens_per_day":
        return f"{who} limit of {lim} AI tokens per day is reached ({now} so far today, UTC).{reset}"
    if kind == "docintel_pages_per_day":
        return f"{who} limit of {lim} document pages per day is reached ({now} so far today, UTC); a document already parsed is answered from the cache at no cost.{reset}"
    if kind == "docintel_tokens_per_day":
        return f"{who} limit of {lim} Document Intelligence tokens per day is reached ({now} so far today, UTC).{reset}"
    if kind == "lakebase_requests_per_day":
        return f"{who} limit of {lim} Managed PostgreSQL Data API requests per day is reached ({now} so far today, UTC).{reset}"
    if kind == "ai_spend_per_day":
        return f"{who} limit of {lim} of AI spend per day is reached ({now} so far today, UTC).{reset}"
    if kind == "serverless_spend_per_day":
        return f"{who} limit of {lim} of serverless compute spend per day is reached ({now} so far today, UTC).{reset}"
    return f"The workspace storage limit of {lim} is reached ({now} used). Delete data you no longer need or ask an administrator to raise the limit."


def _refuse(kind: str, scope: str, limit: float, used: float, pid: str, username: str) -> QuotaExceeded:
    exc = QuotaExceeded(kind, scope, limit, round(used, 4), _message(kind, scope, limit, used), resets_at() if KINDS[kind]["period"] == "day" else None)
    try:
        record({"refused": 1}, pid)
        _announce(exc, pid, username)
    except Exception:  # noqa: BLE001 - bookkeeping must not change the refusal
        log.exception("recording a quota refusal failed")
    return exc


def _announce(exc: QuotaExceeded, pid: str, username: str) -> None:
    """Audit row (at most one a minute per person and quota) and notification (one a day per person and quota)."""
    now = time.monotonic()
    with _lock:
        due = now - _audited.get((pid, exc.kind), -AUDIT_THROTTLE_SECONDS) >= AUDIT_THROTTLE_SECONDS
        if due:
            _audited[(pid, exc.kind)] = now
    if due:
        settings_store.record_audit(username, "quota.exceeded", "quota", exc.kind, KINDS[exc.kind]["label"],
                                    {"scope": exc.scope, "limit": exc.limit, "used": exc.used}, outcome="denied", actor_id=None if pid == ANONYMOUS else pid)
    if pid == ANONYMOUS:
        return
    with closing(store.connect(SCHEMA)) as c, c:
        fresh = c.execute("insert or ignore into quota_notices (day, principal_id, quota) values (?,?,?)", (today(), pid, exc.kind)).rowcount
    if fresh:
        from app import notify
        notify.emit("quota.exceeded", {"title": f"{KINDS[exc.kind]['label']} limit reached", "body": str(exc), "kind": "warning", "url": "/settings/quotas", "owner": username})


# ---------------------------------------------------------------- checks

def check(kind: str, need: float = 0, who: tuple[str, str] | None = None) -> None:
    """Raises QuotaExceeded when the person (or the workspace) is at a limit for `kind`: `who` is (principal id, username), the current person unless given (the
    LiteLLM proxy has no request context and names the owner of a virtual key). With `need` the use plus `need` must still fit; without it
    the use must be below the limit. A measurement that is not available yet never refuses."""
    cfg = config()
    pid, username = who or _principal()
    for scope, limit in limits_for(kind, pid, cfg):
        used = usage_of(kind, scope, pid)
        if used is None:
            continue
        if (used + need > limit) if need else (used >= limit):
            raise _refuse(kind, scope, limit, used, pid, username)


def remaining(kind: str) -> float | None:
    """How much of a daily `kind` the current person may still use (the tighter of workspace and personal limits), or None when unlimited."""
    pid = _principal()[0]
    room = [max(0.0, limit - (usage_of(kind, scope, pid) or 0.0)) for scope, limit in limits_for(kind, pid)]
    return min(room) if room else None


def caller_id() -> str | None:
    """Principal id of the person this request belongs to; None for the anonymous caller (credential-less service hooks)."""
    pid = _principal()[0]
    return None if pid == ANONYMOUS else pid


def check_ai(who: tuple[str, str] | None = None) -> None:
    """Before a call through the AI gateway: the daily token and spend limits must have room. `who` names the person for a call made outside a request (see `check`)."""
    check("ai_tokens_per_day", who=who)
    check("ai_spend_per_day", who=who)


def record_ai_usage(usage: dict[str, Any] | None, pid: str | None = None) -> None:
    """Adds a call's tokens to today's AI token ledger, for the current person unless `pid` is given. Spend needs no entry: it is read from the request log."""
    tokens = (usage or {}).get("total_tokens")
    if not tokens:
        tokens = ((usage or {}).get("prompt_tokens") or 0) + ((usage or {}).get("completion_tokens") or 0)
    record({"ai_tokens": tokens}, pid)


def check_serverless() -> None:
    check("serverless_spend_per_day")


def check_docintel_pages(pages: int) -> None:
    """Before a document of `pages` pages is parsed: the daily page limit must still have room for all of them."""
    check("docintel_pages_per_day", need=pages)


def check_docintel_tokens() -> None:
    check("docintel_tokens_per_day")


def record_docintel(pages: int = 0, tokens: int = 0) -> None:
    record({"docintel_pages": pages, "docintel_tokens": tokens})


def check_lakebase_request() -> None:
    """Before one request through the Managed PostgreSQL Data API proxy."""
    check("lakebase_requests_per_day")


def record_lakebase_request() -> None:
    record({"lakebase_requests": 1})


def check_storage(extra_bytes: int = 0) -> None:
    """Before data is added through an upload or an ingestion run (`extra_bytes` is what the request declares, when known)."""
    if config()["workspace"].get("storage_bytes") is not None:
        check("storage_bytes", need=extra_bytes)


_FREES_SPACE = {"drop", "truncate", "delete", "detach", "vacuum", "checkpoint"}


def check_write_statement(statement: str) -> None:
    """Before a statement that may write runs (called by the governed engine); reads and workspaces without a storage limit cost nothing here.
    Statements whose first write is a DROP, TRUNCATE, DELETE or VACUUM still run at the limit, so space can be freed with SQL."""
    if config()["workspace"].get("storage_bytes") is None:
        return
    from app.env import sqlguard
    kind = sqlguard.write_kind(statement)
    if kind is not None and kind not in _FREES_SPACE:
        check("storage_bytes")


@contextmanager
def statement(engine: str) -> Iterator[None]:
    """Around one governed statement (entered by `app.ops.hooks.engine_call`): refuses at a concurrency or run-time limit, counts the statement as
    running, and on exit adds its wall time and one query to the ledger."""
    global _running_total
    cfg = config()
    pid, username = _principal()
    if _any_limit("sql_seconds_per_day", cfg):
        check("sql_seconds_per_day")
    refusal: tuple[str, float, float] | None = None
    with _lock:
        for scope, limit in limits_for("max_concurrent_queries", pid, cfg):
            running = _running_total if scope == WORKSPACE else _running.get(pid, 0)
            if running >= limit:
                refusal = (scope, limit, running)
                break
        if refusal is None:
            _running[pid] = _running.get(pid, 0) + 1
            _running_total += 1
    if refusal is not None:
        raise _refuse("max_concurrent_queries", *refusal, pid, username)
    t0 = time.monotonic()
    try:
        yield
    finally:
        elapsed = time.monotonic() - t0
        with _lock:
            _running_total -= 1
            _running[pid] = _running.get(pid, 1) - 1
            if _running[pid] <= 0:
                _running.pop(pid, None)
        try:
            record({"sql_seconds": elapsed, "queries": 1}, pid)
        except Exception:  # noqa: BLE001
            log.exception("recording statement usage failed")


# ---------------------------------------------------------------- reading usage

def _name(pid: str) -> str:
    if pid == ANONYMOUS:
        return ANONYMOUS
    try:
        return settings_store.get_principal(pid)["username"]
    except settings_store.StoreError:
        return pid


def _rows(sql: str, args: tuple[Any, ...] = ()) -> list[Any]:
    with closing(store.connect(SCHEMA)) as c:
        return c.execute(sql, args).fetchall()


def days_list(days: int) -> list[str]:
    end = datetime.now(timezone.utc).date()
    return [(end - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]


def series(days: int) -> list[dict[str, Any]]:
    """One row per UTC day, oldest first: ledger metrics of the whole workspace plus AI and serverless spend."""
    listing = days_list(days)
    by_day: dict[str, dict[str, float]] = {d: {} for d in listing}
    for r in _rows("select day, metric, amount from usage_daily where scope='workspace' and day >= ?", (listing[0],)):
        by_day[r["day"]][r["metric"]] = r["amount"]
    from app.stores import ai, serverless
    ai_days, sl_days = ai.daily_totals(days), serverless.spend_by_day(days)
    out = []
    for d in listing:
        m = by_day[d]
        out.append({"day": d, "sql_seconds": round(m.get("sql_seconds", 0.0), 2), "queries": int(m.get("queries", 0)), "export_rows": int(m.get("export_rows", 0)),
                    "ai_tokens": int(m.get("ai_tokens", 0)), "refused": int(m.get("refused", 0)),
                    "ai_spend": round(ai_days.get(d, {}).get("cost", 0.0), 6), "serverless_spend": round(sl_days.get(d, 0.0), 4),
                    "storage_bytes": int(m["storage_bytes"]) if "storage_bytes" in m else None})
    return out


def top_users(limit: int = 5) -> dict[str, list[dict[str, Any]]]:
    """Today's biggest users per ledger metric."""
    out: dict[str, list[dict[str, Any]]] = {}
    for metric in _METRICS:
        rows = _rows("select principal_id, amount from usage_daily where day=? and scope='user' and metric=? order by amount desc limit ?", (today(), metric, limit))
        out[metric] = [{"principal_id": r["principal_id"], "username": _name(r["principal_id"]), "amount": round(r["amount"], 2)} for r in rows]
    return out


def usage_summary() -> dict[str, Any]:
    """Today's workspace-wide totals and limits: {day, workspace: {kind: {used, limit, utilisation}}, ...}. `used` is 0 while a measurement is not available
    yet (storage before its first walk). Read by the health snapshot and the metrics."""
    cfg = config()
    pid = _principal()[0]
    kinds: dict[str, Any] = {}
    for kind in KINDS:
        used = usage_of(kind, WORKSPACE, pid) or 0.0
        limit = cfg["workspace"].get(kind)
        kinds[kind] = {"used": round(used, 4), "limit": limit, "utilisation": None if limit is None else round(used / limit, 4)}
    return {"day": today(), "workspace": kinds, "resets_at": resets_at(), "refused_today": int(_ledger("refused", WORKSPACE, "")), "storage": storage(),
            "limits_set": sum(1 for v in cfg["workspace"].values() if v is not None) + sum(1 for v in cfg["user_default"].values() if v is not None) + len(cfg["overrides"])}


def my_usage(pid: str, username: str) -> dict[str, Any]:
    """What one person is allowed and has used, with the workspace's figures, so a refusal can be understood."""
    cfg = config()
    out = []
    for kind, spec in KINDS.items():
        user_limit = None
        if USER in spec["scopes"]:
            user_limit = next((lim for scope, lim in limits_for(kind, pid, cfg) if scope == USER), None)
        out.append({"kind": kind, "label": spec["label"], "unit": spec["unit"], "period": spec["period"], "description": spec["description"],
                    "user": {"limit": user_limit, "used": usage_of(kind, USER, pid) if USER in spec["scopes"] else None, "source": user_limit_source(kind, pid, cfg) if USER in spec["scopes"] else "none"},
                    "workspace": {"limit": cfg["workspace"].get(kind), "used": usage_of(kind, WORKSPACE, pid)}})
    return {"username": username, "day": today(), "resets_at": resets_at(), "kinds": out}
