# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Serverless compute orchestration: pools, clusters, runs, cost guard and the lifecycle monitor.

run_on_pool() is the one entry point for work: a job task, a SQL warehouse query or a manual run asks a pool to execute a
task. The pool then
  1. checks the cost guard,
  2. reuses a warm cluster that is free, restarts a stopped one, or cold starts a new one (up to max_workers; else queues),
  3. builds the task bundle, runs it on the cluster and streams the output into the run log,
  4. collects results and output files, and releases the cluster so its idle clock starts.
The monitor thread observes what the backends do on their own (idle autostop, scale to zero) and records it as events.
"""
import fcntl
import logging
import re
import secrets
import shutil
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app import diagnostics, notify, workers
from app.cloud.providers import info as provider_info
from app.ops import quotas
from app.paths import data_dir
from app.serverless import bundle as bundles
from app.serverless import host, local, skypilot
from app.serverless.base import BACKEND_OF, CLOUD_KINDS, DEFAULTS, NO_SKY_CLOUD, Backend, BackendError, Cancelled, LogFn, cfg
from app.stores import cloud as cloud_store
from app.stores import serverless as store
from app.stores.settings import Conflict, Invalid, NotFound, record_audit

log = logging.getLogger("lakehouse.serverless")

BACKENDS: dict[str, Backend] = {"local": local.BACKEND, "skypilot": skypilot.BACKEND, "host": host.BACKEND}
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
RESOURCE_RE = re.compile(r"^\d+(\.\d+)?\+?$")
ACCEL_RE = re.compile(r"^[A-Za-z0-9_-]+(:\d+)?$")
PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-\[\],]*([<>=!~]=?[A-Za-z0-9.*]+(,[<>=!~]=?[A-Za-z0-9.*]+)*)?$")
REGION_RE = re.compile(r"^[a-z0-9][a-z0-9-]*(/[a-z0-9-]+)?$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,199}$")
QUEUE_TIMEOUT = 30 * 60
RECONCILE_SECONDS = {"local": 3.0, "host": 20.0, "skypilot": 60.0}


class GuardRefused(Exception):
    """The pool's daily spend limit blocks this launch or run."""


class Cancel:
    """A cancel flag that is set when any of its parents is set, or by set(). Backends only call is_set()."""

    def __init__(self, *parents: Any):
        self.parents = [p for p in parents if p is not None]
        self._own = threading.Event()

    def set(self) -> None:
        self._own.set()

    def is_set(self) -> bool:
        return self._own.is_set() or any(p.is_set() for p in self.parents)

    def wait(self, timeout: float | None = None) -> bool:
        end = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            if end is not None and time.monotonic() >= end:
                return False
            time.sleep(0.1)
        return True


# ---------------------------------------------------------------- shared state

_cv = threading.Condition(threading.RLock())  # wakes runs of this process that wait for a worker; cluster holds live in the store
_cancels: dict[int, Cancel] = {}  # run id -> its cancel flag
_waiting: dict[str, int] = {}  # pool id -> runs queued for a worker


def backend_for(pool: dict[str, Any]) -> Backend:
    return BACKENDS[BACKEND_OF[pool["kind"]]]


def _event(pool_id: str, cluster_id: str | None, kind: str, message: str, details: dict[str, Any] | None = None) -> None:
    store.add_event(pool_id, cluster_id, kind, message, details)


# ---------------------------------------------------------------- pool validation and presentation

def _number(raw: Any, field_name: str, low: float, high: float | None = None, integer: bool = False) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError) as e:
        raise Invalid(f"{field_name} must be a number") from e
    if value < low or (high is not None and value > high):
        raise Invalid(f"{field_name} must be between {low:g} and {high:g}" if high is not None else f"{field_name} must be at least {low:g}")
    if integer and value != int(value):
        raise Invalid(f"{field_name} must be a whole number")
    return int(value) if integer else value


def normalize_pool(name: str, kind: str, connection_id: str | None, raw: dict[str, Any]) -> tuple[str, str | None, dict[str, Any]]:
    """Validate a pool definition and return (name, connection id, config with defaults applied). Raises Invalid."""
    name = (name or "").strip()
    if not NAME_RE.match(name):
        raise Invalid("name must be 1-63 characters: letters, digits, '.', '_' or '-', starting with a letter or digit")
    unknown = sorted(set(raw) - set(DEFAULTS))
    if unknown:
        raise Invalid(f"unknown setting(s): {', '.join(unknown)}")
    c: dict[str, Any] = {**DEFAULTS, **{k: v for k, v in raw.items()}}
    if kind == "local":
        connection_id = None
    elif kind in CLOUD_KINDS or kind == "host":
        if not connection_id:
            raise Invalid("choose a connection for this pool")
        try:
            conn = cloud_store.get_connection(connection_id)
        except NotFound as e:
            raise Invalid("that connection does not exist") from e
        want = "custom" if kind == "host" else kind
        if conn["provider"] != want:
            raise Invalid(f"a {kind} pool needs a {'SSH host' if kind == 'host' else provider_info(kind).label} connection, not '{conn['name']}' ({conn['provider']})")
    else:
        raise Invalid(f"unknown pool type: {kind}")

    c["idle_action"] = c["idle_action"] if c["idle_action"] in ("stop", "down") else _bad("idle_action must be stop or down")
    c["spot"] = bool(c["spot"])
    if kind == "local":
        c["idle_minutes"] = _number(c["idle_minutes"], "idle_minutes", 0.1, 1440)
    else:
        c["idle_minutes"] = _number(c["idle_minutes"], "idle_minutes", 1, 1440, integer=True)
    c["max_workers"] = 1 if kind == "host" else _number(c["max_workers"], "max_workers", 1, 8, integer=True)
    c["disk_gb"] = _number(c["disk_gb"], "disk_gb", 10, 4000, integer=True)
    for key in ("max_daily_spend", "hourly_cost"):
        c[key] = None if c[key] in (None, "") else _number(c[key], key, 0)
    if kind != "local":
        c["hourly_cost"] = None
    for key, rx in (("cpus", RESOURCE_RE), ("memory", RESOURCE_RE)):
        c[key] = None if c[key] in (None, "") else str(c[key])
        if c[key] and not rx.match(c[key]):
            raise Invalid(f"{key} must look like 4 or 4+")
    for key, rx, hint in (("accelerators", ACCEL_RE, "like T4:1"), ("instance_type", TOKEN_RE, "a provider instance type"),
                          ("image", TOKEN_RE, "an image id"), ("region", REGION_RE, "like us-east-1")):
        c[key] = None if c[key] in (None, "") else str(c[key]).strip()
        if c[key] and not rx.match(c[key]):
            raise Invalid(f"{key} must be {hint}")
    c["python"] = None if c["python"] in (None, "") else str(c["python"])
    if c["python"] and not re.match(r"^\d+\.\d+$", c["python"]):
        raise Invalid("python must look like 3.12")
    pkgs = [str(p).strip() for p in (c["packages"] or []) if str(p).strip()]
    for p in pkgs:
        if not PACKAGE_RE.match(p):
            raise Invalid(f"'{p}' is not a valid pip requirement")
    c["packages"] = pkgs
    c["setup"] = str(c["setup"] or "")[:4000]
    if kind == "digitalocean" and c["spot"]:
        raise Invalid("DigitalOcean has no spot instances")
    if c["spot"]:
        c["idle_action"] = "down"  # spot instances cannot be stopped, only deleted
    if kind in ("local", "host") and (c["accelerators"] or c["instance_type"] or c["image"]):
        raise Invalid("accelerators, instance type and image apply to cloud pools only")
    return name, connection_id, c


def _bad(message: str) -> Any:
    raise Invalid(message)


def supported_clouds() -> dict[str, Any]:
    """What pool types can be created and why the others cannot (shown by the UI)."""
    sky = skypilot.sky_binary()
    return {
        "skypilot": {"installed": sky is not None, "version": skypilot.version() if sky else None},
        "kinds": [
            {"kind": "local", "label": "Local worker", "needs_connection": False, "note": "A worker process on this machine. No cloud account needed."},
            *[{"kind": k, "label": provider_info(k).label, "needs_connection": True, "provider": k,
               "note": "Launched with SkyPilot from the stored connection." + (" Requires `skypilot[do]`, which is not installed in this SkyPilot." if k == "digitalocean" else "")}
              for k in CLOUD_KINDS],
            {"kind": "host", "label": "SSH host", "needs_connection": True, "provider": "custom", "note": "An existing Lakehouse worker host, driven over SSH."},
        ],
        "unsupported": [{"provider": p, "label": label, "reason": f"SkyPilot has no {label} cloud. Launch an instance under Instances and use it as an SSH host pool."}
                        for p, label in NO_SKY_CLOUD.items()],
    }


def present_pool(pool: dict[str, Any], detail: bool = False) -> dict[str, Any]:
    c = cfg(pool)
    clusters = store.list_clusters(pool["id"], include_down=False)
    conn_name = None
    if pool["connection_id"]:
        try:
            conn_name = cloud_store.get_connection(pool["connection_id"])["name"]
        except NotFound:
            conn_name = None
    limit = c["max_daily_spend"]
    spent = store.spend_today(pool["id"])
    out = {
        "id": pool["id"], "name": pool["name"], "kind": pool["kind"], "connection_id": pool["connection_id"], "connection_name": conn_name,
        "connection_missing": bool(pool["connection_id"]) and conn_name is None,
        "config": c, "created_by": pool["created_by"], "created_at": pool["created_at"], "updated_at": pool["updated_at"],
        "clusters": len(clusters), "up": sum(1 for x in clusters if x["state"] == "UP"),
        "state": _pool_state(clusters), "queued": _waiting.get(pool["id"], 0),
        "spent_today": round(spent, 4), "daily_limit": limit, "guard_blocking": limit is not None and spent >= limit,
        "engine": f"serverless:{pool['name']}",
    }
    if detail:
        out["active_runs"] = len(store.active_runs(pool_id=pool["id"]))
    return out


def _pool_state(clusters: list[dict[str, Any]]) -> str:
    states = {c["state"] for c in clusters}
    if "UP" in states:
        return "UP"
    if "INIT" in states:
        return "INIT"
    return "SCALED_TO_ZERO"


def present_cluster(cluster: dict[str, Any]) -> dict[str, Any]:
    active = store.active_runs(cluster_id=cluster["id"])
    return {**cluster, "busy": cluster["busy"], "active_runs": len(active), "spent": round(store.cluster_spend(cluster["id"]), 4)}


# ---------------------------------------------------------------- cost guard

def budget(pool: dict[str, Any]) -> dict[str, Any]:
    c = cfg(pool)
    limit = c["max_daily_spend"]
    spent = store.spend_today(pool["id"])
    return {"limit": limit, "spent_today": round(spent, 4), "remaining": None if limit is None else round(max(limit - spent, 0), 4)}


def check_budget(pool: dict[str, Any], starting: bool, hourly: float | None = None) -> None:
    """Raise GuardRefused when the daily limit is spent, or when starting one more cluster for its idle time would pass it."""
    if starting:
        try:
            quotas.check_serverless()  # the workspace-wide daily serverless spend quota (app/ops/quotas.py), on top of the pool's own limit
        except quotas.QuotaExceeded as e:
            raise GuardRefused(str(e)) from e
    c = cfg(pool)
    limit = c["max_daily_spend"]
    if limit is None:
        return
    spent = store.spend_today(pool["id"])
    if spent >= limit:
        raise GuardRefused(f"The daily spend limit of ${limit:.2f} for pool {pool['name']} is reached (${spent:.2f} spent today, UTC). Raise the limit or wait until tomorrow.")
    if starting:
        rate = hourly if hourly is not None else backend_for(pool).estimate(pool)["hourly_cost"]
        floor = rate * float(c["idle_minutes"]) / 60
        if spent + floor > limit:
            raise GuardRefused(f"Starting a worker for pool {pool['name']} would cost about ${floor:.2f} before it can idle out at ${rate:.2f}/hour, "
                               f"which passes the daily limit of ${limit:.2f} (${spent:.2f} spent today, UTC).")


# ---------------------------------------------------------------- cluster lifecycle

def _close_billing(cluster: dict[str, Any]) -> None:
    store.close_segments(cluster["id"])


def _provision(pool: dict[str, Any], cluster: dict[str, Any], run_log: LogFn, cancel: Any, cold: bool) -> dict[str, Any]:
    """Bring a cluster to UP (blocking). The caller holds the cluster as busy. Failure leaves it FAILED with the reason."""
    backend = backend_for(pool)
    started = time.monotonic()
    verb = "cold_start" if cold else "restart"
    _event(pool["id"], cluster["id"], f"cluster.{verb}", f"{'Cold start' if cold else 'Restarting stopped cluster'} {cluster['name']}",
           {"hourly_cost": cluster["hourly_cost"], "instance": cluster["instance"]})
    store.set_cluster(cluster["id"], state="INIT", detail=None)
    store.open_segment(cluster["id"], pool["id"], cluster["hourly_cost"])
    try:
        updates = backend.provision(pool, cluster, run_log, cancel)
    except Cancelled:
        store.set_cluster(cluster["id"], state="STOPPED" if not cold else "FAILED", detail="Cancelled during start")
        _close_billing(cluster)
        _event(pool["id"], cluster["id"], "cluster.failed", f"Start of {cluster['name']} was cancelled")
        raise
    except Exception as e:  # noqa: BLE001 - recorded on the cluster and re-raised for the run
        diagnostics.capture("background", e, source="serverless.worker", group=f"pool:{pool['id']}",
                            context={"pool_id": pool["id"], "cluster_id": cluster["id"], "stage": "provision", "cold": cold})
        store.set_cluster(cluster["id"], state="FAILED", detail=str(e)[:500])
        _close_billing(cluster)
        _event(pool["id"], cluster["id"], "cluster.failed", f"{cluster['name']} failed to start: {str(e)[:300]}")
        raise
    meta = updates.pop("meta_update", None)
    seconds = round(time.monotonic() - started, 1)
    out = store.set_cluster(cluster["id"], meta_update=meta, state="UP", detail=None, started_at=store.now_iso(), last_activity_at=store.now_iso(), **updates)
    _event(pool["id"], cluster["id"], "cluster.ready", f"{cluster['name']} is up after {seconds}s", {"seconds": seconds, "cold": cold})
    diagnostics.succeeded("serverless.worker", f"pool:{pool['id']}")
    return out


def _live_count(pool_id: str) -> int:
    return sum(1 for c in store.list_clusters(pool_id) if c["state"] in ("UP", "INIT"))


def _new_cluster_name(pool: dict[str, Any]) -> str:
    """Unique and short: SkyPilot limits cluster names to 35 characters on Google Cloud."""
    return f"lh-{pool['id'][3:]}-{secrets.token_hex(2)}"


def _acquire(pool: dict[str, Any], run_id: int, run_log: LogFn, cancel: Any) -> tuple[dict[str, Any], bool]:
    """A cluster of this pool held for one run, plus whether it was a cold start. Blocks while the pool is at max_workers."""
    c = cfg(pool)
    waited_since = time.monotonic()
    announced = False
    while True:
        if cancel.is_set():
            raise Cancelled()
        action: tuple[str, dict[str, Any]] | None = None
        with _cv:
            clusters = [x for x in store.list_clusters(pool["id"]) if not x["busy"]]
            backend = backend_for(pool)
            if backend.kind in ("local", "host"):
                for x in clusters:
                    if x["state"] == "UP" and backend.refresh(pool, x)[0] != "UP":
                        _reconcile(pool, x)
                clusters = [x for x in store.list_clusters(pool["id"]) if not x["busy"]]
            warm = next((x for x in clusters if x["state"] == "UP" and store.try_hold(x["id"], f"run:{run_id}")), None)
            stopped = next((x for x in clusters if x["state"] == "STOPPED"), None)
            if warm:
                action = ("warm", warm)
            elif _live_count(pool["id"]) < c["max_workers"]:
                if stopped:
                    check_budget(pool, starting=True, hourly=stopped["hourly_cost"])
                    if store.try_hold(stopped["id"], "provisioning"):
                        action = ("restart", stopped)
                else:
                    est = backend.estimate(pool)
                    check_budget(pool, starting=True, hourly=est["hourly_cost"])
                    action = ("cold", store.create_cluster(pool["id"], _new_cluster_name(pool), "INIT", est["hourly_cost"], {}, est["instance"], hold="provisioning"))
            else:
                if not announced:
                    run_log(f"All {c['max_workers']} worker(s) of pool {pool['name']} are busy; this run is queued")
                    announced = True
                    _waiting[pool["id"]] = _waiting.get(pool["id"], 0) + 1
                if time.monotonic() - waited_since > QUEUE_TIMEOUT:
                    raise BackendError(f"No worker of pool {pool['name']} became free within {QUEUE_TIMEOUT // 60} minutes")
                _cv.wait(1.0)
        if action is None:
            continue
        if announced:
            with _cv:
                _waiting[pool["id"]] = max(0, _waiting.get(pool["id"], 1) - 1)
        kind, cluster = action
        if kind == "warm":
            check_budget(pool, starting=False)
            _event(pool["id"], cluster["id"], "cluster.warm_reuse", f"Run {run_id} reuses warm cluster {cluster['name']}")
            run_log(f"Reusing warm cluster {cluster['name']}")
            return cluster, False
        try:
            if kind == "cold":
                run_log(f"Cold start: no warm cluster in pool {pool['name']}; starting {cluster['name']} ({cluster['instance']})")
            else:
                run_log(f"Restarting stopped cluster {cluster['name']}")
            started = _provision(pool, cluster, run_log, cancel, cold=kind == "cold")
        except BaseException:
            _release(cluster["id"])
            raise
        store.set_hold(cluster["id"], f"run:{run_id}")
        return started, kind == "cold"


def _release(cluster_id: str) -> None:
    store.release_cluster(cluster_id)
    with _cv:
        _cv.notify_all()


def _reconcile(pool: dict[str, Any], cluster: dict[str, Any]) -> None:
    """Sync one cluster's stored state with what its backend reports, recording scale-to-zero and surprises as events."""
    backend = backend_for(pool)
    state, detail = backend.refresh(pool, cluster)
    if state == cluster["state"]:
        if detail and detail != cluster["detail"]:
            store.set_cluster(cluster["id"], detail=detail)
        return
    if cluster["state"] == "INIT" and state == "UP":
        store.set_cluster(cluster["id"], state="UP", detail=None)
        return
    idle_minutes = cfg(pool)["idle_minutes"]
    last = store.get_cluster(cluster["id"])["last_activity_at"]
    idle_for = (store.now_dt() - datetime.fromisoformat(last)).total_seconds() / 60 if last else None
    was_idle = idle_for is not None and idle_for >= idle_minutes * 0.9
    if state == "UP":  # came back up outside our control
        store.set_cluster(cluster["id"], state="UP", detail=detail)
        store.open_segment(cluster["id"], pool["id"], cluster["hourly_cost"])
        return
    if not was_idle:
        diagnostics.capture("background", f"Serverless worker is {state.lower()} but was not stopped by scale to zero", source="serverless.worker", group=f"pool:{pool['id']}",
                            context={"pool_id": pool["id"], "cluster_id": cluster["id"], "state": state})
    _close_billing(cluster)
    if state == "DOWN":
        if backend.kind == "local":
            backend.down(pool, cluster, lambda _l: None)  # the worker left its directory behind when it scaled down
        store.set_cluster(cluster["id"], state="DOWN", stopped_at=store.now_iso(), detail=detail)
        _event(pool["id"], cluster["id"], "cluster.idle_down" if was_idle else "cluster.down",
               f"{cluster['name']} scaled to zero after {idle_for:.1f} minutes idle and was removed" if was_idle else f"{cluster['name']} is down: {detail or 'removed'}",
               {"idle_minutes": round(idle_for, 2) if idle_for is not None else None})
    else:
        store.set_cluster(cluster["id"], state="STOPPED", stopped_at=store.now_iso(), detail=detail)
        _event(pool["id"], cluster["id"], "cluster.idle_stop" if was_idle else "cluster.stopped",
               f"{cluster['name']} auto stopped after {idle_for:.1f} minutes idle (scale to zero, disk kept)" if was_idle else f"{cluster['name']} stopped: {detail or 'no worker running'}",
               {"idle_minutes": round(idle_for, 2) if idle_for is not None else None})


# ---------------------------------------------------------------- running work

class RunLog:
    """Buffers a run's log lines and flushes them to SQLite so the UI can poll a growing log."""

    def __init__(self, run_id: int, sink: LogFn | None):
        self.run_id, self.sink, self.buf, self.last, self.pending = run_id, sink, [], 0.0, False
        self.lock = threading.Lock()

    def __call__(self, text: str) -> None:
        with self.lock:
            self.buf.append(text)
            if time.time() - self.last > 0.3:
                self._flush()
            elif not self.pending:
                self.pending = True  # nothing else may arrive for a while: make sure this line still shows up promptly
                timer = threading.Timer(0.35, self.flush)
                timer.daemon = True
                timer.start()
        if self.sink:
            self.sink(text)

    def local(self, text: str) -> None:
        """A line for this run's own log only, not for the caller's sink (a job task formats SQL results itself)."""
        with self.lock:
            self.buf.append(text)

    def flush(self) -> None:
        with self.lock:
            self._flush()

    def _flush(self) -> None:
        self.pending = False
        if self.buf:
            store.append_log(self.run_id, "\n".join(self.buf) + "\n")
            self.buf = []
        self.last = time.time()


@dataclass
class RunResult:
    run_id: int
    ok: bool
    exit_code: int | None
    error: str | None
    cluster_id: str | None = None
    cold_start: bool = False
    sql_result: dict[str, Any] | None = None
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    cancelled: bool = False
    refused: bool = False


def run_on_pool(pool_id: str, kind: str, config: dict[str, Any], parameters: dict[str, str] | None = None, *, actor: str = "system",
                sink: LogFn | None = None, cancel: Any = None, job_run_id: int | None = None, task_key: str | None = None,
                label: str | None = None, row_limit: int = 1000, run_id: int | None = None) -> RunResult:
    """Execute one task (kind: dbt, sql, shell, python) on a pool, cold starting a worker if none is warm. Blocks until done.

    `run_id` is an already created run row (see create_run); without it a row is created here."""
    pool = store.get_pool(pool_id)
    run_id = run_id or store.create_run(pool_id, kind, label or kind, actor, job_run_id, task_key)
    own = Cancel(cancel)
    _cancels[run_id] = own
    out = RunLog(run_id, sink)
    cluster: dict[str, Any] | None = None
    cold = False
    parser = bundles.StreamParser(run_id, out)
    try:
        out(f"Pool {pool['name']} ({pool['kind']}), run #{run_id}: {kind} task")
        try:
            cluster, cold = _acquire(pool, run_id, out, own)
        except GuardRefused as e:
            _event(pool_id, None, "guard.refused", str(e), {"run": run_id})
            out(f"Refused by the cost guard: {e}")
            store.update_run(run_id, status="refused", ended_at=store.now_iso(), error=str(e))
            return RunResult(run_id, False, None, f"Refused by the cost guard: {e}", refused=True)
        store.update_run(run_id, cluster_id=cluster["id"], status="running", cold_start=int(cold), started_at=store.now_iso())
        store.touch_cluster(cluster["id"])
        _event(pool_id, cluster["id"], "run.started", f"Run {run_id} ({kind}) started on {cluster['name']}", {"run": run_id, "cold_start": cold, "job_run": job_run_id, "task": task_key})
        backend = backend_for(pool)
        shipped = backend.kind in ("skypilot", "host")
        path = bundles.prepare(run_id, kind, config, parameters or {}, row_limit, with_runner=shipped)
        try:
            code = backend.execute(pool, cluster, run_id, path, parser.feed, own)
        finally:
            bundles.discard(run_id)
        cancelled = own.is_set() or code == 130
        if parser.sql_result and "error" not in parser.sql_result:
            for line in _table_lines(parser.sql_result):
                out.local(line)
        error = None if code == 0 else ("Cancelled" if cancelled else _failure_text(kind, code, parser))
        ok = code == 0 and not cancelled
        store.update_run(run_id, status="success" if ok else "cancelled" if cancelled else "failed", ended_at=store.now_iso(), error=error, artifacts=parser.artifacts)
        if ok:
            diagnostics.succeeded("serverless.worker", f"pool:{pool_id}")
        _event(pool_id, cluster["id"], "run.finished", f"Run {run_id} {'succeeded' if ok else 'cancelled' if cancelled else 'failed'}", {"run": run_id, "exit_code": code})
        return RunResult(run_id, ok, code, error, cluster["id"], cold, parser.sql_result, parser.artifacts, cancelled)
    except Cancelled:
        out("Cancelled")
        store.update_run(run_id, status="cancelled", ended_at=store.now_iso(), error="Cancelled", artifacts=parser.artifacts)
        return RunResult(run_id, False, 130, "Cancelled", cluster["id"] if cluster else None, cold, cancelled=True)
    except Exception as e:  # noqa: BLE001 - provisioning and transport failures are the run's error
        if cluster is not None:  # a failure while acquiring the worker was recorded where it started
            diagnostics.capture("background", e, source="serverless.worker", group=f"pool:{pool_id}", context={"pool_id": pool_id, "run_id": run_id, "cluster_id": cluster["id"]})
        text = str(e) or type(e).__name__
        if not isinstance(e, BackendError):
            log.exception("serverless run %s crashed", run_id)
        out(f"Error: {text}")
        store.update_run(run_id, status="failed", ended_at=store.now_iso(), error=text[:1000], artifacts=parser.artifacts)
        return RunResult(run_id, False, None, text, cluster["id"] if cluster else None, cold)
    finally:
        out.flush()
        _cancels.pop(run_id, None)
        if cluster is not None:
            store.touch_cluster(cluster["id"])
            _release(cluster["id"])


def _table_lines(result: dict[str, Any], limit: int = 50) -> list[str]:
    cols, rows = result["columns"], result["rows"]
    if not cols:
        return ["Statement executed"]
    cells = [[str(v) for v in r] for r in rows[:limit]]
    widths = [max(len(str(c)), *(len(r[i]) for r in cells)) if cells else len(str(c)) for i, c in enumerate(cols)]
    fmt = lambda row: "  ".join(str(v).ljust(w) for v, w in zip(row, widths)).rstrip()  # noqa: E731 - one-line formatter
    more = f" (showing {limit})" if len(rows) > limit else ""
    return [f"{len(rows)}{'+' if result['truncated'] else ''} rows returned{more}", fmt(cols), fmt(["-" * w for w in widths]), *[fmt(r) for r in cells]]


def _failure_text(kind: str, code: int, parser: bundles.StreamParser) -> str:
    if kind == "sql" and parser.sql_result and "error" in parser.sql_result:
        return str(parser.sql_result["error"]).splitlines()[0]
    return {"dbt": "dbt exited with code {}", "sql": "The SQL task exited with code {}", "shell": "The command exited with code {}", "python": "The Python script exited with code {}"}[kind].format(code)


def cancel_run(run_id: int) -> bool:
    cancel = _cancels.get(run_id)
    if cancel is None:
        return False
    cancel.set()
    return True


# ---------------------------------------------------------------- manual lifecycle (API)

def start_pool(pool_id: str, actor: str) -> dict[str, Any]:
    """Warm the pool: bring one cluster up now (restart a stopped one or cold start). Returns the cluster in INIT; it finishes in the background."""
    pool = store.get_pool(pool_id)
    with _cv:
        clusters = [x for x in store.list_clusters(pool_id) if not x["busy"]]
        if any(x["state"] in ("UP", "INIT") for x in store.list_clusters(pool_id)):
            raise Conflict("this pool already has a running or starting cluster")
        backend = backend_for(pool)
        stopped = next((x for x in clusters if x["state"] == "STOPPED"), None)
        try:
            est = backend.estimate(pool)
            check_budget(pool, starting=True, hourly=est["hourly_cost"])
        except GuardRefused as e:
            _event(pool_id, None, "guard.refused", str(e), {"manual": True})
            raise Conflict(str(e)) from e
        except BackendError as e:
            raise Conflict(str(e)) from e
        if stopped:
            cluster, cold = stopped, False
            if not store.try_hold(cluster["id"], "provisioning"):
                raise Conflict("this pool's stopped cluster is in use")
        else:
            cluster = store.create_cluster(pool_id, _new_cluster_name(pool), "INIT", est["hourly_cost"], {}, est["instance"], hold="provisioning")
            cold = True
    record_audit(actor, "serverless.pool_start", "serverless_pool", pool_id, pool["name"], {"cluster": cluster["id"], "cold": cold})

    def work() -> None:
        try:
            _provision(pool, cluster, lambda s: log.info("[%s] %s", cluster["name"], s), Cancel(), cold)
            notify.emit("serverless.started", {"title": f"Worker {cluster['name']} started", "body": f"Pool {pool['name']} is ready for runs.", "kind": "success",
                                               "url": f"/compute/serverless/{pool_id}", "owner": actor})
        except Exception as e:  # noqa: BLE001 - already recorded on the cluster and as an event
            log.warning("manual start of %s failed: %s", cluster["name"], e)
            notify.emit("serverless.started", {"title": f"Worker {cluster['name']} failed to start", "body": str(e)[:400], "kind": "failure",
                                               "url": f"/compute/serverless/{pool_id}", "owner": actor})
        finally:
            _release(cluster["id"])

    threading.Thread(target=work, daemon=True, name=f"serverless-start-{cluster['id']}").start()
    return store.get_cluster(cluster["id"])


def stop_cluster(cluster_id: str, how: str, actor: str, force: bool = False) -> dict[str, Any]:
    """Manual stop (disk kept) or down (deleted). Refuses while runs are active unless force, which cancels them first."""
    cluster = store.get_cluster(cluster_id)
    pool = store.get_pool(cluster["pool_id"])
    if cluster["state"] in ("DOWN",):
        raise Conflict("this cluster is already down")
    if how == "stop" and cluster["state"] == "STOPPED":
        return cluster
    if cluster["busy"] == "provisioning":
        raise Conflict("this cluster is still starting; wait for it to come up")
    active = store.active_runs(cluster_id=cluster_id)
    if active and not force:
        raise Conflict(f"{len(active)} run(s) are using this cluster; cancel them or choose force")
    for r in active:
        cancel_run(r["id"])
    deadline = time.monotonic() + 60
    while (store.active_runs(cluster_id=cluster_id) or str(store.get_cluster(cluster_id)["busy"] or "").startswith("run:")) and time.monotonic() < deadline:
        time.sleep(0.2)
    if not store.try_hold(cluster_id, "stopping"):
        raise Conflict("this cluster is busy")
    backend = backend_for(pool)
    lines: list[str] = []
    try:
        if how == "down":
            backend.down(pool, cluster, lines.append)
        else:
            backend.stop(pool, cluster, lines.append)
    except BackendError as e:
        store.set_cluster(cluster_id, detail=str(e)[:500])
        _event(pool["id"], cluster_id, "cluster.failed", f"{how} of {cluster['name']} failed: {str(e)[:300]}")
        raise Conflict(str(e)) from e
    finally:
        _release(cluster_id)
    _close_billing(cluster)
    new_state = "DOWN" if how == "down" else "STOPPED"
    out = store.set_cluster(cluster_id, state=new_state, stopped_at=store.now_iso(), detail=None)
    _event(pool["id"], cluster_id, f"cluster.{how}", f"{cluster['name']} {'deleted' if how == 'down' else 'stopped'} by {actor}", {"forced": force})
    record_audit(actor, f"serverless.cluster_{how}", "serverless_cluster", cluster_id, cluster["name"], {"pool": pool["name"], "forced": force})
    return out


def delete_pool(pool_id: str, actor: str) -> None:
    pool = store.get_pool(pool_id)
    if store.active_runs(pool_id=pool_id):
        raise Conflict("this pool has runs in progress; cancel them first")
    for c in store.list_clusters(pool_id):
        stop_cluster(c["id"], "down", actor, force=True)
    store.delete_pool(pool_id)
    record_audit(actor, "serverless.pool_delete", "serverless_pool", pool_id, pool["name"])


# ---------------------------------------------------------------- monitor

_last_reconcile: dict[str, float] = {}
_monitor_started = False


def _guard_sweep(pool: dict[str, Any], clusters: list[dict[str, Any]]) -> None:
    """Spend limit reached: stop idle clusters of the pool now. Clusters running a task are stopped once it ends."""
    limit = cfg(pool)["max_daily_spend"]
    if limit is None or store.spend_today(pool["id"]) < limit:
        return
    for c in clusters:
        if c["state"] == "UP" and not c["busy"] and not store.active_runs(cluster_id=c["id"]):
            _event(pool["id"], c["id"], "guard.stopped", f"Daily limit of ${limit:.2f} reached; stopping {c['name']}")
            try:
                stop_cluster(c["id"], cfg(pool)["idle_action"], "cost guard")
            except (Conflict, BackendError) as e:
                log.warning("cost guard could not stop %s: %s", c["name"], e)


def monitor_once() -> None:
    now = time.monotonic()
    pools = {p["id"]: p for p in store.list_pools()}
    live = [c for c in store.list_clusters() if c["pool_id"] in pools]
    for c in live:
        pool = pools[c["pool_id"]]
        if c["busy"] or c["state"] in ("DOWN", "FAILED"):
            continue
        every = RECONCILE_SECONDS[backend_for(pool).kind]
        if now - _last_reconcile.get(c["id"], 0) < every:
            continue
        _last_reconcile[c["id"]] = now
        try:
            _reconcile(pool, c)
        except Exception as e:  # noqa: BLE001 - a flaky backend must not stop the monitor
            diagnostics.capture("background", e, source="scheduler:serverless-monitor", context={"cluster_id": c["id"], "stage": "reconcile"})
            log.warning("reconcile of %s failed: %s", c["name"], e)
    for pool in pools.values():
        _guard_sweep(pool, [c for c in live if c["pool_id"] == pool["id"]])
    skypilot.stop_idle_servers()


def _loop() -> None:
    """One monitor per database: the process holding the file lock observes every cluster, so API processes sharing the store
    (a dev reload overlapping its predecessor, several workers) never record the same scale-to-zero twice."""
    with open(data_dir("serverless") / "monitor.lock", "w") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(3)
        last_prune = 0.0
        while True:
            try:
                store.interrupt_stale_runs()
                monitor_once()
                if time.monotonic() - last_prune > 600:
                    last_prune = time.monotonic()
                    _tidy()
            except Exception as e:  # noqa: BLE001
                diagnostics.capture("background", e, source="scheduler:serverless-monitor")
                log.exception("serverless monitor pass failed")
            time.sleep(2)


def _tidy() -> None:
    """Drop old run records with their output files, and bundles left behind by runs that died."""
    for run_id in store.prune_runs():
        shutil.rmtree(bundles.artifact_dir(run_id), ignore_errors=True)
    live = {str(r["id"]) for r in store.active_runs()}
    for path in bundles.bundles_dir().iterdir():
        if path.name not in live and time.time() - path.stat().st_mtime > 3600:
            shutil.rmtree(path, ignore_errors=True)


def start_monitor() -> None:
    if not workers.is_primary():
        return
    global _monitor_started
    if not _monitor_started:
        _monitor_started = True
        threading.Thread(target=_loop, daemon=True, name="serverless-monitor").start()
