# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Platform health: what the operations page shows, what the metrics collector reads, and the rules that raise alerts.

Data sources, all local to the environment instance:
    request ring    `record_http` (called by tracing.RequestContextMiddleware): 10 second buckets for the last hour, with a small latency histogram each
    sidecars        probed in the background every 15 s by the sampler thread (never on a request): MLflow, LiteLLM, Feast, Unity Catalog, PostgreSQL, Spark
    schedulers      the named daemon threads the app starts; alive means the thread exists
    queues          job runs, notification pool, outbound webhook queue, running statements
    disk, SQLite    `shutil.disk_usage` of the data root volume, sizes of the stores, a cached size of the data root
    slow queries    the slowest statements of the last 24 hours from query history
Health rules (`kv` key `health_rules`) are evaluated by the sampler every 10 s and raise `platform.health` through `app.notify.emit`.
"""
import logging
import math
import os
import resource
import shutil
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app import diagnostics, workers
from app.ops import metrics
from app.paths import DEFAULT_DATA_ROOT, data_root, env_slug

log = logging.getLogger("uvicorn.error")
BUCKET_SECONDS = 10
HISTORY_POINTS = 360  # one hour
SIDECAR_REFRESH = 15.0
STORAGE_REFRESH = 300.0
JOB_ERROR_SCAN = 200  # failed runs read before the person's job access filters them: enough that a page of other people's failures does not hide the person's own
STARTED = time.time()
_BOUNDS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 120.0)
_EXCLUDED_PREFIXES = ("/api/health", "/api/metrics", "/api/ops/", "/api/notifications/stream")
_NOT_STATE = {"control", "envs", "logs"}  # top-level folders of the home directory that are not an environment's own state (same list as env/clone.py)
_lock = threading.Lock()


# ---------------------------------------------------------------- request ring

class _Hist:
    __slots__ = ("counts", "n")

    def __init__(self) -> None:
        self.counts = [0] * (len(_BOUNDS) + 1)
        self.n = 0

    def add(self, seconds: float) -> None:
        i = 0
        while i < len(_BOUNDS) and seconds > _BOUNDS[i]:
            i += 1
        self.counts[i] += 1
        self.n += 1

    def merge(self, other: "_Hist") -> None:
        for i, c in enumerate(other.counts):
            self.counts[i] += c
        self.n += other.n

    def quantile(self, q: float) -> float | None:
        """Upper bound of the bucket holding the q-quantile, in seconds (linear inside the bucket). None when empty."""
        if not self.n:
            return None
        target, seen = q * self.n, 0
        for i, c in enumerate(self.counts):
            if seen + c >= target and c:
                lo = _BOUNDS[i - 1] if i else 0.0
                hi = _BOUNDS[i] if i < len(_BOUNDS) else _BOUNDS[-1] * 2
                return lo + (hi - lo) * ((target - seen) / c)
            seen += c
        return _BOUNDS[-1]


class _Bucket:
    __slots__ = ("start", "n", "errors", "latency", "lock_wait")

    def __init__(self, start: int) -> None:
        self.start, self.n, self.errors = start, 0, 0
        self.latency, self.lock_wait = _Hist(), _Hist()


_buckets: deque[_Bucket] = deque(maxlen=HISTORY_POINTS + 2)
_errors: deque[dict[str, Any]] = deque(maxlen=100)


def _bucket(now: float) -> _Bucket:
    start = int(now // BUCKET_SECONDS) * BUCKET_SECONDS
    if not _buckets or _buckets[-1].start != start:
        _buckets.append(_Bucket(start))
    return _buckets[-1]


def record_http(method: str, path: str, status: int, seconds: float, trace_id: str | None, request_id: str | None) -> None:
    if path.startswith(_EXCLUDED_PREFIXES):
        return
    with _lock:
        b = _bucket(time.time())
        b.n += 1
        b.latency.add(seconds)
        if status >= 500:
            b.errors += 1
            _errors.append({"ts": _iso(), "kind": "http", "message": f"{method} {path} answered {status}", "status": status, "trace_id": trace_id, "request_id": request_id})


def record_lock_wait(seconds: float) -> None:
    with _lock:
        _bucket(time.time()).lock_wait.add(seconds)


def _window(seconds: int) -> tuple[int, int, _Hist, _Hist]:
    cut = time.time() - seconds
    n = errors = 0
    lat, wait = _Hist(), _Hist()
    with _lock:
        for b in _buckets:
            if b.start >= cut:
                n += b.n
                errors += b.errors
                lat.merge(b.latency)
                wait.merge(b.lock_wait)
    return n, errors, lat, wait


def _ms(v: float | None) -> float | None:
    return None if v is None else round(v * 1000, 1)


def series() -> list[dict[str, Any]]:
    """One point per closed bucket of the last hour."""
    out = []
    with _lock:
        closed = [b for b in _buckets if b.start + BUCKET_SECONDS <= time.time()]
    for b in closed:
        out.append({"t": b.start, "rps": round(b.n / BUCKET_SECONDS, 3), "error_rate": round(b.errors / b.n, 4) if b.n else 0.0,
                    "p50_ms": _ms(b.latency.quantile(0.5)), "p95_ms": _ms(b.latency.quantile(0.95)), "lock_wait_p95_ms": _ms(b.lock_wait.quantile(0.95)),
                    "requests": b.n})
    return out


def requests_summary(seconds: int = 300) -> dict[str, Any]:
    n, errors, lat, _ = _window(seconds)
    return {"window_seconds": seconds, "total": n, "errors": errors, "error_rate": round(errors / n, 4) if n else 0.0, "rps": round(n / seconds, 3),
            "p50_ms": _ms(lat.quantile(0.5)), "p95_ms": _ms(lat.quantile(0.95))}


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- sidecars

_SIDECAR_STATE = {"ready": "running", "stopped": "stopped", "unreachable": "error", "unavailable": "unavailable"}
_sidecars: dict[str, Any] = {"at": 0.0, "items": []}


def _probe(sid: str, label: str, fn: Any) -> dict[str, Any]:
    try:
        state, detail, port = fn()
    except Exception as e:  # noqa: BLE001 - a sidecar whose status call throws is reported, not fatal
        state, detail, port = "error", str(e)[:200], None
    return {"id": sid, "label": label, "state": state, "detail": detail, "port": port}


def _engine_probe(name: str):
    def run() -> tuple[str, str, int | None]:
        from app.engines.admin import admin_for

        h = admin_for(name).health()
        return _SIDECAR_STATE.get(h["status"], "error"), h["detail"] or "", None
    return run


def _mlflow() -> tuple[str, str, int | None]:
    from app.ml import tracking

    s = tracking.status()
    return ("running" if s["running"] else "stopped"), str(s["url"]), int(s["port"])  # type: ignore[arg-type]


def _litellm() -> tuple[str, str, int | None]:
    from app.ai.gateway import gateway

    s = gateway.status()
    return ("running" if s["state"] == "running" else ("error" if s["state"] == "error" else "stopped")), (s["error"] or s["base_url"]), s["port"]


def _feast() -> tuple[str, str, int | None]:
    from app.ml import feast_repo

    s = feast_repo.server_status()
    return ("running" if s["running"] else "stopped"), str(s["url"]), int(s["port"])


def _uc() -> tuple[str, str, int | None]:
    from app.lake import uc_server

    s = uc_server.status()
    state = {"running": "running", "stopped": "stopped", "not_installed": "unavailable", "installing": "starting"}.get(s["state"], "error")
    return state, s.get("detail") or "", None


def _spark() -> tuple[str, str, int | None]:
    from app.engines import spark_engine

    if spark_engine._session is None:  # noqa: SLF001 - probing must never start the JVM
        from app.engines.spark_engine import _prerequisite_error  # noqa: PLC0415

        err = _prerequisite_error()
        return ("unavailable", err, None) if err else ("stopped", "Starts on the first query", None)
    return _engine_probe("spark")()


_last_state: dict[str, str] = {}
_REPORTS_BY_PROBE = {"uc": "unity-catalog", "postgres": "postgres", "spark": "spark"}  # MLflow, Feast and serving report their own exits (ml.procs), LiteLLM too (ai.gateway)


def _record_transitions(items: list[dict[str, Any]]) -> None:
    """A managed service that was running and now errors is a crash, recorded once per transition and not on every probe."""
    for s in items:
        before = _last_state.get(s["id"])
        _last_state[s["id"]] = s["state"]
        name = _REPORTS_BY_PROBE.get(s["id"])
        if name is None:
            continue
        if s["state"] == "error" and before == "running":
            diagnostics.capture("background", f"{s['label']} stopped responding", source=f"sidecar:{name}", group=f"sidecar:{name}", context={"port": s["port"]})
        elif s["state"] == "running" and before != "running":
            diagnostics.succeeded(f"sidecar:{name}", f"sidecar:{name}")


def refresh_sidecars() -> list[dict[str, Any]]:
    from app.ml import procs

    procs.report_crashes()
    items = [_probe("mlflow", "MLflow", _mlflow), _probe("litellm", "AI gateway (LiteLLM)", _litellm), _probe("feast", "Feast", _feast),
             _probe("uc", "Unity Catalog", _uc), _probe("postgres", "PostgreSQL", _engine_probe("postgres")), _probe("spark", "Spark", _spark)]
    _sidecars.update(at=time.time(), items=items)
    _record_transitions(items)
    return items


def sidecars() -> list[dict[str, Any]]:
    if not _sidecars["items"]:
        refresh_sidecars()
    return _sidecars["items"]


# ---------------------------------------------------------------- schedulers, queues, storage

SCHEDULER_THREADS = {
    "job-scheduler": "Job scheduler", "alert-scheduler": "Alert scheduler", "ingest-scheduler": "Ingestion scheduler",
    "quality-scheduler": "Data quality scheduler", "serverless-monitor": "Serverless monitor", "apps-monitor": "Hosted apps monitor",
    "warehouse-maintenance": "Warehouse maintenance", "serving-idle": "Serving idle stop", "kernel-memory-watchdog": "Kernel memory watchdog",
    "ops-sampler": "Operations sampler", "ops-webhooks": "Webhook delivery", "ops-backups": "Backup scheduler", "ops-audit-forward": "Audit forwarding",
    "lakebase-backups": "Managed PostgreSQL backup scheduler", "ops-diagnostics": "Diagnostics alerts and retention", "diagnostics-writer": "Diagnostics writer",
}


def schedulers() -> list[dict[str, Any]]:
    alive = {t.name for t in threading.enumerate() if t.is_alive()}
    required = _expected_threads()
    return [{"id": k, "label": v, "alive": k in alive, "required": k in required} for k, v in SCHEDULER_THREADS.items()]


def _ro(path: Path) -> Any:
    import sqlite3
    from urllib.parse import quote

    if not path.is_file():
        return None
    c = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=3)
    c.row_factory = sqlite3.Row
    return c


def _rows(path: Path, sql: str, args: tuple[Any, ...] = ()) -> list[Any]:
    from contextlib import closing
    import sqlite3

    c = _ro(path)
    if c is None:
        return []
    try:
        with closing(c):
            return c.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []


def queues() -> dict[str, Any]:
    from app.stores import jobs

    runs = {r["status"]: r["n"] for r in _rows(jobs.DB_PATH, "select status, count(*) n from job_runs where status in ('pending','running') group by status")}
    out: dict[str, Any] = {"jobs_queued": runs.get("pending", 0), "jobs_running": runs.get("running", 0),
                           "queries_running": int(sum(sample.value for fam in metrics.QUERIES_RUNNING.collect() for sample in fam.samples)),
                           "notifications_queued": 0, "webhook_pending": 0, "webhook_retrying": 0, "webhook_dead": 0}
    try:
        from app.notify import service

        out["notifications_queued"] = service._pool._work_queue.qsize()  # noqa: SLF001 - the pool has no public depth
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.ops import webhooks

        stats = webhooks.queue_stats()
        out.update(webhook_pending=stats.get("pending", 0), webhook_retrying=stats.get("retrying", 0), webhook_dead=stats.get("dead", 0))
    except ImportError:
        pass
    except Exception:  # noqa: BLE001
        log.exception("webhook queue stats failed")
    return out


def warehouses() -> list[dict[str, Any]]:
    from app.stores import compute

    return [{"state": r["state"], "count": r["n"]} for r in _rows(compute.DB_PATH, "select state, count(*) n from warehouses group by state")]


_storage: dict[str, Any] = {"at": 0.0, "bytes": 0}


def data_root_bytes(max_age: float = STORAGE_REFRESH) -> int:
    """Size of the environment's data root, walked at most every `max_age` seconds (the walk can take a while on a large lake)."""
    with _lock:
        if time.time() - _storage["at"] < max_age and _storage["at"]:
            return _storage["bytes"]
    total = 0
    root = data_root()
    for dirpath, dirs, files in os.walk(root):
        if Path(dirpath) == root:
            dirs[:] = [d for d in dirs if not (root == DEFAULT_DATA_ROOT and d in _NOT_STATE)]  # the original workspace's root also holds the control plane, other environments and logs
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                continue
    with _lock:
        _storage.update(at=time.time(), bytes=total)
    return total


def disk() -> dict[str, Any]:
    from app.paths import duckdb_file
    from app.stores import ops as ops_store

    root = data_root()
    usage = shutil.disk_usage(root)
    sizes = sorted(ops_store.file_sizes().items(), key=lambda kv: kv[1], reverse=True)
    wh = duckdb_file()
    return {"path": str(root), "total_bytes": usage.total, "free_bytes": usage.free, "free_percent": round(usage.free * 100 / usage.total, 2) if usage.total else None,
            "data_root_bytes": _storage["bytes"] or None, "warehouse_bytes": wh.stat().st_size if wh.is_file() else 0,
            "sqlite": [{"name": n, "bytes": b} for n, b in sizes[:12]], "sqlite_total_bytes": sum(b for _, b in sizes)}


def slow_queries(limit: int = 10, hours: int = 24) -> list[dict[str, Any]]:
    from app.stores import history

    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="milliseconds")
    rows = _rows(history.DB_PATH, "select id, case when subject is null then statement else '(encrypted)' end statement, duration_ms, user, started_at, engine, status, source "
                                  "from history where started_at >= ? order by duration_ms desc limit ?",
                 (since, limit))
    return [{"id": r["id"], "statement": " ".join(r["statement"].split())[:240], "duration_ms": r["duration_ms"], "user": r["user"], "started_at": r["started_at"],
             "engine": r["engine"], "status": r["status"], "source": r["source"]} for r in rows]


def recent_errors(p: dict[str, Any], limit: int = 20) -> list[dict[str, Any]]:
    """Recent HTTP, query and job-run failures. A failed run is named only to a person who may see its job (CAN_VIEW): the job's name and the error text are the job's own."""
    from app.auth import rbac
    from app.stores import history, jobs

    with _lock:
        items = list(_errors)
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="milliseconds")
    for r in _rows(history.DB_PATH, "select id, case when subject is null then error end error, user, started_at, engine from history where status='FAILED' and started_at >= ? order by id desc limit ?", (since, limit)):
        items.append({"ts": r["started_at"], "kind": "query", "message": f"{r['engine']}: {' '.join((r['error'] or 'failed').split())[:200]}", "user": r["user"]})
    cut_ms = int((time.time() - 86400) * 1000)
    failed = _rows(jobs.DB_PATH, "select r.job_id, r.job_name, r.error, coalesce(r.end_time, r.created_at) t from job_runs r join jobs j on j.id = r.job_id "
                                 "where r.status='failed' and coalesce(r.end_time, r.created_at) >= ? order by r.id desc limit ?", (cut_ms, JOB_ERROR_SCAN))
    shown = rbac.visible(p["id"], "job", sorted({str(r["job_id"]) for r in failed}))
    for r in [r for r in failed if str(r["job_id"]) in shown][:limit]:
        items.append({"ts": _iso(r["t"] / 1000), "kind": "job", "message": f"Run of {r['job_name']} failed: {' '.join((r['error'] or '').split())[:200]}"})
    items.sort(key=lambda i: i["ts"], reverse=True)
    return items[:limit]


def gateway_today() -> dict[str, Any]:
    from app.stores import ai

    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rows = _rows(ai.DB_PATH, "select count(*) requests, coalesce(sum(total_tokens),0) tokens, coalesce(sum(cost),0) spend, coalesce(sum(status != 'success'),0) errors "
                             "from spend_logs where substr(ts,1,10) = ?", (day,))
    r = rows[0] if rows else None
    return {"requests": r["requests"] if r else 0, "tokens": r["tokens"] if r else 0, "spend": round(r["spend"], 6) if r else 0.0, "errors": r["errors"] if r else 0}


def process() -> dict[str, Any]:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    rss = ru.ru_maxrss / (1024 * 1024 if os.uname().sysname == "Darwin" else 1024)
    return {"pid": os.getpid(), "threads": threading.active_count(), "peak_rss_mb": round(rss, 1), "cpu_seconds": round(ru.ru_utime + ru.ru_stime, 1)}


def lakebase_health() -> dict[str, Any] | None:
    """Backup and WAL archiving health of every managed PostgreSQL instance that has archiving set up (`app/lakebase/backrest.py::health`)."""
    try:
        from app.lakebase import backrest
    except ImportError:
        return None
    try:
        return backrest.health()
    except Exception:  # noqa: BLE001
        log.exception("lakebase backup health failed")
        return None


def backup_health() -> dict[str, Any] | None:
    try:
        from app.ops import backups
    except ImportError:
        return None
    try:
        return backups.health()
    except Exception:  # noqa: BLE001
        log.exception("backup health failed")
        return None


def quota_summary() -> dict[str, Any] | None:
    try:
        from app.ops import quotas
    except ImportError:
        return None
    try:
        return quotas.usage_summary()
    except Exception:  # noqa: BLE001
        log.exception("quota summary failed")
        return None


def snapshot(p: dict[str, Any]) -> dict[str, Any]:
    """Everything the operations page shows `p`, in one document (see README for the shape). Failed job runs are listed only for jobs `p` may see."""
    from app.ops import auditchain

    queue = queues()
    rules = list_rules()
    state = _rule_state
    return {
        "generated_at": _iso(), "environment": env_slug(), "uptime_seconds": int(time.time() - STARTED), "process": process(),
        "requests": requests_summary(), "series": {"interval_seconds": BUCKET_SECONDS, "points": series()},
        "sidecars": sidecars(), "schedulers": schedulers(), "queues": queue, "warehouses": warehouses(), "disk": disk(),
        "duckdb": duckdb_lock(), "slow_queries": slow_queries(), "recent_errors": recent_errors(p), "gateway": gateway_today(),
        "backup": backup_health(), "lakebase": lakebase_health(), "quotas": quota_summary(), "audit_chain": auditchain.status(),
        "alerts": {"rules": len([r for r in rules if r["enabled"]]), "firing": [{"rule": rid, "name": s["name"], "value": s["value"], "since": _iso(s["since"])}
                                                                              for rid, s in state.items() if s["firing"]]},
    }


def duckdb_lock() -> dict[str, Any]:
    _, _, _, wait = _window(300)
    return {"lock_wait_p50_ms": _ms(wait.quantile(0.5)), "lock_wait_p95_ms": _ms(wait.quantile(0.95)), "waits_5m": wait.n,
            "timeouts_total": int(metrics.LOCK_TIMEOUTS._value.get())}  # noqa: SLF001


# ---------------------------------------------------------------- rules

RULE_METRICS: dict[str, dict[str, str]] = {
    "error_rate": {"label": "HTTP 5xx rate, last 5 minutes", "unit": "ratio (0 to 1)"},
    "p95_ms": {"label": "Request latency p95, last 5 minutes", "unit": "ms"},
    "queue_depth": {"label": "Queued and running job runs plus running statements", "unit": "count"},
    "lock_wait_p95_ms": {"label": "DuckDB lock wait p95, last 5 minutes", "unit": "ms"},
    "disk_free_percent": {"label": "Free space on the data volume", "unit": "percent"},
    "sidecars_down": {"label": "Managed services in the error state", "unit": "count"},
    "schedulers_dead": {"label": "Scheduler threads that are not running", "unit": "count"},
    "backup_age_hours": {"label": "Hours since the last successful backup", "unit": "hours"},
    "lakebase_backup_age_hours": {"label": "Hours since the last successful Managed PostgreSQL backup (the oldest of the instances that are backed up)", "unit": "hours"},
    "lakebase_backups_failing": {"label": "Managed PostgreSQL instances whose backups or WAL archiving are failing or overdue", "unit": "count"},
    "webhook_dead_letters": {"label": "Webhook deliveries in the dead-letter queue", "unit": "count"},
    "audit_chain_broken": {"label": "Audit chain verification failed (1) or passed (0)", "unit": "flag"},
}
RULE_OPERATORS = (">", ">=", "<", "<=")
MAX_RULES = 100
DEFAULT_RULES: list[dict[str, Any]] = [
    {"id": "high-error-rate", "name": "High error rate", "metric": "error_rate", "operator": ">", "threshold": 0.05, "for_seconds": 120},
    {"id": "slow-requests", "name": "Slow requests", "metric": "p95_ms", "operator": ">", "threshold": 5000, "for_seconds": 180},
    {"id": "disk-low", "name": "Disk almost full", "metric": "disk_free_percent", "operator": "<", "threshold": 10, "for_seconds": 60},
    {"id": "service-down", "name": "Managed service in error", "metric": "sidecars_down", "operator": ">", "threshold": 0, "for_seconds": 60},
    {"id": "scheduler-dead", "name": "Scheduler not running", "metric": "schedulers_dead", "operator": ">", "threshold": 0, "for_seconds": 30},
    {"id": "backup-stale", "name": "Backup is stale", "metric": "backup_age_hours", "operator": ">", "threshold": 48, "for_seconds": 0},
    {"id": "lakebase-backup-stale", "name": "Managed PostgreSQL backup is stale", "metric": "lakebase_backup_age_hours", "operator": ">", "threshold": 48, "for_seconds": 0},
    {"id": "lakebase-backup-failing", "name": "Managed PostgreSQL backup or WAL archiving failing", "metric": "lakebase_backups_failing", "operator": ">", "threshold": 0, "for_seconds": 0},
    {"id": "webhook-dead", "name": "Webhook dead letters", "metric": "webhook_dead_letters", "operator": ">", "threshold": 0, "for_seconds": 0},
    {"id": "audit-broken", "name": "Audit chain broken", "metric": "audit_chain_broken", "operator": ">", "threshold": 0, "for_seconds": 0},
]
_rule_state: dict[str, dict[str, Any]] = {}


def list_rules() -> list[dict[str, Any]]:
    """Saved rules, or the (disabled) templates until the admin saves their own."""
    from app.stores import ops as store

    saved = store.kv_get("health_rules")
    if saved is None:
        return [{**r, "enabled": False, "repeat_minutes": 60, "owner": None} for r in DEFAULT_RULES]
    return saved


def validate_rules(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(rules) > MAX_RULES:
        raise ValueError(f"At most {MAX_RULES} rules can be saved")
    clean, seen = [], set()
    for r in rules:
        rid = str(r.get("id") or uuid.uuid4().hex[:8])
        if rid in seen:
            raise ValueError(f"duplicate rule id {rid}")
        seen.add(rid)
        name = str(r.get("name") or "").strip()
        if not name or len(name) > 80:
            raise ValueError("Every rule needs a name of up to 80 characters")
        if r.get("metric") not in RULE_METRICS:
            raise ValueError(f"Unknown metric {r.get('metric')!r}")
        if r.get("operator") not in RULE_OPERATORS:
            raise ValueError(f"Operator must be one of {', '.join(RULE_OPERATORS)}")
        try:
            threshold = float(r["threshold"])
            for_seconds = int(r.get("for_seconds", 0))
            repeat = int(r.get("repeat_minutes", 60))
        except (KeyError, TypeError, ValueError):
            raise ValueError("Threshold, duration and repeat interval must be numbers") from None
        if not math.isfinite(threshold):  # NaN is accepted by the JSON body, stored as `NaN` and then breaks every response that lists the rules
            raise ValueError("The threshold must be a finite number")
        if not 0 <= for_seconds <= 86400 or not 0 <= repeat <= 10080:
            raise ValueError("Duration must be 0 to 86400 seconds and repeat 0 to 10080 minutes")
        owner = (r.get("owner") or None)
        clean.append({"id": rid, "name": name, "metric": r["metric"], "operator": r["operator"], "threshold": threshold, "for_seconds": for_seconds,
                      "enabled": bool(r.get("enabled")), "repeat_minutes": repeat, "owner": owner})
    return clean


def save_rules(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from app.stores import ops as store

    clean = validate_rules(rules)
    store.kv_set("health_rules", clean)
    for rid in list(_rule_state):
        if rid not in {r["id"] for r in clean}:
            _rule_state.pop(rid, None)
    return clean


def metric_values() -> dict[str, float | None]:
    n, errors, lat, wait = _window(300)
    q = queues()
    backup = backup_health() or {}
    lakebase = lakebase_health() or {}
    chain = None
    try:
        from app.ops import auditchain

        chain = auditchain.status()
    except Exception:  # noqa: BLE001
        pass
    d = shutil.disk_usage(data_root())
    age = backup.get("age_hours")
    return {
        "error_rate": (errors / n) if n else 0.0, "p95_ms": _ms(lat.quantile(0.95)) or 0.0,
        "queue_depth": float(q["jobs_queued"] + q["jobs_running"] + q["queries_running"]), "lock_wait_p95_ms": _ms(wait.quantile(0.95)) or 0.0,
        "disk_free_percent": d.free * 100 / d.total if d.total else None, "sidecars_down": float(sum(1 for s in sidecars() if s["state"] == "error")),
        "schedulers_dead": float(sum(1 for s in schedulers() if not s["alive"] and s["required"])),
        "backup_age_hours": float(age) if isinstance(age, (int, float)) else None, "webhook_dead_letters": float(q["webhook_dead"]),
        "lakebase_backup_age_hours": float(lakebase["age_hours"]) if isinstance(lakebase.get("age_hours"), (int, float)) else None,
        "lakebase_backups_failing": float(lakebase.get("failing") or 0),
        "audit_chain_broken": 1.0 if chain and chain.get("ok") is False else 0.0,
    }


def _expected_threads() -> set[str]:
    """Threads that must exist in a healthy instance: the ones the app starts unconditionally. The others start on first use and show as idle until then."""
    return {"job-scheduler", "alert-scheduler", "ingest-scheduler", "serverless-monitor", "apps-monitor", "warehouse-maintenance", "serving-idle", "ops-sampler", "ops-audit-forward", "ops-diagnostics", "diagnostics-writer"}


def _compare(value: float, op: str, threshold: float) -> bool:
    return {">": value > threshold, ">=": value >= threshold, "<": value < threshold, "<=": value <= threshold}[op]


def evaluate_rules(now: float | None = None) -> None:
    """One evaluation pass: moves each enabled rule between ok and firing and raises `platform.health` on firing, on resolving and while it keeps firing."""
    from app import notify

    now = now or time.time()
    values = metric_values()
    for rule in list_rules():
        st = _rule_state.setdefault(rule["id"], {"firing": False, "since": None, "pending_since": None, "last_notified": 0.0, "value": None, "name": rule["name"]})
        st["name"] = rule["name"]
        value = values.get(rule["metric"])
        st["value"] = None if value is None else round(value, 4)
        hit = rule["enabled"] and value is not None and _compare(value, rule["operator"], rule["threshold"])
        if hit:
            st["pending_since"] = st["pending_since"] or now
            if now - st["pending_since"] >= rule["for_seconds"]:
                again = rule["repeat_minutes"] and now - st["last_notified"] >= rule["repeat_minutes"] * 60
                if not st["firing"] or again:
                    st.update(firing=True, since=st["since"] or now, last_notified=now)
                    notify.emit("platform.health", {"title": f"{rule['name']}: firing", "body": f"{RULE_METRICS[rule['metric']]['label']} is {st['value']} (limit {rule['operator']} {rule['threshold']}).",
                                                    "url": "/ops", "owner": rule.get("owner"), "kind": "warning", "rule": rule["id"], "metric": rule["metric"], "value": st["value"], "state": "firing"})
        else:
            st["pending_since"] = None
            if st["firing"]:
                st.update(firing=False, since=None, last_notified=0.0)
                if rule["enabled"]:
                    notify.emit("platform.health", {"title": f"{rule['name']}: resolved", "body": f"{RULE_METRICS[rule['metric']]['label']} is back to {st['value']}.", "url": "/ops",
                                                    "owner": rule.get("owner"), "kind": "success", "rule": rule["id"], "metric": rule["metric"], "value": st["value"], "state": "resolved"})
    for rid in list(_rule_state):
        if _rule_state[rid]["firing"] and not any(r["id"] == rid and r["enabled"] for r in list_rules()):
            _rule_state.pop(rid)


def rule_state() -> dict[str, Any]:
    return {"metrics": RULE_METRICS, "operators": list(RULE_OPERATORS), "state": [{"rule": rid, **{k: v for k, v in s.items() if k != "pending_since"}} for rid, s in _rule_state.items()],
            "values": {k: (None if v is None else round(v, 4)) for k, v in metric_values().items()}}


# ---------------------------------------------------------------- sampler

_started = False


def _loop() -> None:
    last_side = last_rules = 0.0
    while True:
        time.sleep(1)
        now = time.time()
        try:
            with _lock:
                _bucket(now)
            if now - last_side >= SIDECAR_REFRESH:
                last_side = now
                refresh_sidecars()
                data_root_bytes()
            if now - last_rules >= BUCKET_SECONDS:
                last_rules = now
                evaluate_rules(now)
        except Exception:  # noqa: BLE001 - the sampler must outlive one bad probe
            log.exception("operations sampler pass failed")


def start() -> None:
    """Start the background sampler (idempotent). Called from the app's lifespan."""
    global _started
    if _started or not workers.is_primary():
        return
    _started = True
    threading.Thread(target=_loop, name="ops-sampler", daemon=True).start()
