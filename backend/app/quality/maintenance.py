# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Delta maintenance: one policy per Delta table for scheduled OPTIMIZE, VACUUM and checkpoints, and the runs that carry them out.

Schedules run on the shared data trust scheduler (`scheduler.register("maintenance", tick)`): the tick finds due operations, moves the next run time
forward first and submits the work as the policy owner. Every operation goes through `app.lake.delta` (delta-rs) inside `delta.using(engine)` and
`delta.acting_as(user)`, so commits are attributed and nothing here deletes a file itself. A run records counts and byte totals only, never file
names or values.

Safety rules:
* VACUUM retention can never be below 168 hours (the Delta default); there is no way to skip delta-rs' own retention check from here.
* Dry run first: a VACUUM that deletes needs a successful dry run of the same table (same Delta table id) with the same retention, finished
  after the policy was created or its retention last changed and within the last `dry_run_days` days. A scheduled run without that evidence is
  itself a dry run and deletes nothing; a manual real run without it is refused. `dry_run_first` can be switched off per policy.
* One run per table at a time (in-process lock); a run that finds the table busy is recorded as skipped.
"""
import logging
import math
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pyarrow as pa

from app import diagnostics, workers
from app.engines import EngineError
from app.governance import write_access
from app.governance.rewrite import DataPolicyDenied
from app.lake import delta
from app.quality import common, scheduler
from app.quality.common import QualityError
from app.stores import lake as lake_registry
from app.stores import maintenance as store
from app.stores.settings import record_audit

log = logging.getLogger("uvicorn.error")

OPERATIONS = ("optimize", "vacuum", "checkpoint")
LABEL = {"optimize": "OPTIMIZE", "vacuum": "VACUUM", "checkpoint": "Checkpoint"}
ENGINES = ("duckdb", "uc")
DAY_MS = 86_400_000

MIN_RETENTION_HOURS = 168
MAX_RETENTION_HOURS = 24 * 365 * 10
DRY_RUN_DAYS = 7
MAX_DRY_RUN_DAYS = 90
MAX_Z_ORDER = 8
SMALL_FILE_BYTES = 32 * 1024 * 1024  # a table whose files average less than this, across at least SMALL_FILE_MIN_FILES files, should be compacted
SMALL_FILE_MIN_FILES = 4

LIMITS = {"min_retention_hours": MIN_RETENTION_HOURS, "default_dry_run_days": DRY_RUN_DAYS, "max_dry_run_days": MAX_DRY_RUN_DAYS,
          "small_file_bytes": SMALL_FILE_BYTES, "small_file_min_files": SMALL_FILE_MIN_FILES, "max_z_order": MAX_Z_ORDER}


def defaults() -> dict[str, Any]:
    """The settings a table has before a policy exists (nothing scheduled); manual runs use them too."""
    return {
        "optimize": {"enabled": False, "cron": "", "timezone": "UTC", "z_order": []},
        "vacuum": {"enabled": False, "cron": "", "timezone": "UTC", "retention_hours": MIN_RETENTION_HOURS, "dry_run_first": True, "dry_run_days": DRY_RUN_DAYS},
        "checkpoint": {"enabled": False, "cron": "", "timezone": "UTC"},
        "notify_on_failure": True,
        "notify_on_success": False,
    }


def _engine(name: str | None) -> str:
    engine = (name or "").strip() or "duckdb"
    if engine not in ENGINES:
        raise QualityError(f"Delta maintenance works on the engines {', '.join(ENGINES)}, not '{engine}'")
    return engine


# ---------------------------------------------------------------- validation

def _schedule(raw: Any, what: str) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    enabled = bool(raw.get("enabled"))
    cron = " ".join(str(raw.get("cron") or "").split())
    zone = str(raw.get("timezone") or "UTC").strip() or "UTC"
    if enabled and not cron:
        raise QualityError(f"{what}: enter a cron expression to turn the schedule on")
    try:
        if cron:
            scheduler.validate(cron, zone, firing=enabled)
        else:
            ZoneInfo(zone)
    except ValueError as e:
        raise QualityError(f"{what}: {e}") from e
    except ZoneInfoNotFoundError as e:
        raise QualityError(f"{what}: unknown time zone '{zone}'") from e
    return {"enabled": enabled, "cron": cron, "timezone": zone}


def _int(raw: dict[str, Any], key: str, default: int, what: str) -> int:
    value = raw.get(key)
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError) as e:
        raise QualityError(f"{what} must be a whole number") from e


def _check_dry_run_window(cron: str, zone: str, days: int) -> None:
    """A dry run counts for `days` days; a schedule that fires less often than that could never unlock a real run."""
    at, last, widest = common.now_ms(), None, 0
    for _ in range(8):
        at = scheduler.next_fire(cron, zone, at) or 0
        if not at:
            return
        if last is not None:
            widest = max(widest, at - last)
        last = at
    needed = math.ceil((widest + 3_600_000) / DAY_MS)
    if widest and needed > days:
        raise QualityError(f"VACUUM schedule: it runs up to {widest / DAY_MS:.1f} days apart but a dry run only counts for {days} days, so a real run could never "
                           f"unlock. Raise 'dry run valid for' to at least {needed} days (at most {MAX_DRY_RUN_DAYS}) or run it more often.")


def normalize(raw: dict[str, Any], columns: list[str], partitions: list[str]) -> dict[str, Any]:
    """The policy settings in canonical form, or QualityError saying what is wrong."""
    out = defaults()

    opt_raw = raw.get("optimize") if isinstance(raw.get("optimize"), dict) else {}
    opt = {**_schedule(opt_raw, "OPTIMIZE schedule"), "z_order": []}
    for name in opt_raw.get("z_order") or []:
        name = str(name).strip()
        if name and name not in opt["z_order"]:
            opt["z_order"].append(name)
    if len(opt["z_order"]) > MAX_Z_ORDER:
        raise QualityError(f"Z-order by at most {MAX_Z_ORDER} columns")
    missing = [n for n in opt["z_order"] if n not in columns]
    if missing:
        raise QualityError(f"Z-order column(s) not in the table: {', '.join(missing)}")
    parted = [n for n in opt["z_order"] if n in partitions]
    if parted:
        raise QualityError(f"A partition column cannot be Z-ordered: {', '.join(parted)}")

    vac_raw = raw.get("vacuum") if isinstance(raw.get("vacuum"), dict) else {}
    vac = _schedule(vac_raw, "VACUUM schedule")
    retention = _int(vac_raw, "retention_hours", MIN_RETENTION_HOURS, "VACUUM retention")
    if retention < MIN_RETENTION_HOURS:
        raise QualityError(f"VACUUM retention must be at least {MIN_RETENTION_HOURS} hours (7 days, the Delta default): a shorter window can delete files "
                           "that running queries and time travel still need")
    if retention > MAX_RETENTION_HOURS:
        raise QualityError(f"VACUUM retention can be at most {MAX_RETENTION_HOURS} hours")
    days = _int(vac_raw, "dry_run_days", DRY_RUN_DAYS, "Dry run window")
    if not 1 <= days <= MAX_DRY_RUN_DAYS:
        raise QualityError(f"The dry run window is between 1 and {MAX_DRY_RUN_DAYS} days")
    dry_first = bool(vac_raw.get("dry_run_first", True))
    if vac["enabled"] and dry_first:
        _check_dry_run_window(vac["cron"], vac["timezone"], days)
    vac.update(retention_hours=retention, dry_run_first=dry_first, dry_run_days=days)

    out.update(optimize=opt, vacuum=vac, checkpoint=_schedule(raw.get("checkpoint"), "Checkpoint schedule"),
               notify_on_failure=bool(raw.get("notify_on_failure", True)), notify_on_success=bool(raw.get("notify_on_success", False)))
    return out


# ---------------------------------------------------------------- table state

def file_stats(dt: Any) -> dict[str, int]:
    adds = pa.table(dt.get_add_actions(flatten=True))
    sizes = adds.column("size_bytes").to_pylist() if adds.num_rows else []
    total = int(sum(sizes))
    return {"num_files": len(sizes), "size_bytes": total, "avg_file_size": round(total / len(sizes)) if sizes else 0}


def _describe(fqn: str, e: Exception) -> str:
    if isinstance(e, LookupError):
        return f"{fqn} is not a Delta table (it was dropped, renamed or is no longer a Delta table)"
    text = str(e).strip() or type(e).__name__
    if not isinstance(e, (QualityError, EngineError)):
        text = f"{type(e).__name__}: {text}"
    return text[:500]


def table_state(fqn: str, engine: str) -> dict[str, Any]:
    """Metadata and file counts of the table; `delta` is false (with the reason in `error`) when it cannot be opened as a Delta table."""
    try:
        c, s, t = common.split_fqn(fqn)
        with delta.using(engine):
            dt = delta.open_table(c, s, t, "read")
        stats = file_stats(dt)
        return {"delta": True, "error": None, **stats, "version": dt.version(), "table_id": dt.metadata().id,
                "recommend_optimize": stats["num_files"] >= SMALL_FILE_MIN_FILES and stats["avg_file_size"] < SMALL_FILE_BYTES,
                "partition_columns": list(dt.metadata().partition_columns), "columns": [f.name for f in dt.schema().fields]}
    except Exception as e:  # noqa: BLE001 - one unreadable table must not hide the others
        return {"delta": False, "error": _describe(fqn, e), "num_files": None, "size_bytes": None, "avg_file_size": None, "version": None, "table_id": None,
                "recommend_optimize": False, "partition_columns": [], "columns": []}


def vacuum_state(fqn: str, vac: dict[str, Any], epoch: int, table_id: str | None) -> dict[str, Any]:
    """Whether a VACUUM that deletes is unlocked: the dry-run-first rule applied to the table as it is now."""
    required = bool(vac["dry_run_first"])
    window = int(vac["dry_run_days"]) * DAY_MS
    hit = store.qualifying_dry_run(fqn, int(vac["retention_hours"]), table_id, max(epoch, common.now_ms() - window)) if required else None
    unlocked = not required or hit is not None
    return {"required": required, "unlocked": unlocked, "dry_run_at": hit["finished_at"] if hit else None,
            "expires_at": hit["finished_at"] + window if hit else None, "next_scheduled": "delete" if unlocked else "dry_run"}


# ---------------------------------------------------------------- runs

_busy: set[str] = set()
_busy_guard = threading.Lock()


def _claim(fqn: str) -> bool:
    with _busy_guard:
        if fqn in _busy:
            return False
        _busy.add(fqn)
        return True


def _release(fqn: str) -> None:
    with _busy_guard:
        _busy.discard(fqn)


def is_running(fqn: str) -> bool:
    with _busy_guard:
        return fqn in _busy


def _optimize(c: str, s: str, t: str, cfg: dict[str, Any]) -> dict[str, Any]:
    before = file_stats(delta.open_table(c, s, t, "write"))
    m = delta.optimize(c, s, t, list(cfg["z_order"]) or None)
    dt = delta.open_table(c, s, t, "write")
    after = file_stats(dt)
    return {"files_added": int(m.get("numFilesAdded") or 0), "files_removed": int(m.get("numFilesRemoved") or 0),
            "partitions_optimized": int(m.get("partitionsOptimized") or 0), "files_before": before["num_files"], "files_after": after["num_files"],
            "bytes_before": before["size_bytes"], "bytes_after": after["size_bytes"], "bytes_saved": before["size_bytes"] - after["size_bytes"],
            "z_order": list(cfg["z_order"]), "version": dt.version()}


def _checkpoint(c: str, s: str, t: str) -> dict[str, Any]:
    dt = delta.open_table(c, s, t, "write")
    try:
        dt.create_checkpoint()
    except Exception as e:  # noqa: BLE001 - delta-rs raises plain exceptions
        raise EngineError(f"checkpoint failed: {e}") from e
    return {"version": dt.version()}


def _present_sizes(root: Path, files: list[str]) -> dict[str, int]:
    """Size on disk of each listed file that still exists. delta-rs lists every expired tombstone, including files an earlier VACUUM already
    deleted; those are not counted, so a repeated VACUUM reports nothing to delete."""
    sizes: dict[str, int] = {}
    for name in files:
        for candidate in (root / name, root / unquote(name)):
            try:
                sizes[name] = candidate.stat().st_size
                break
            except OSError:
                continue
    return sizes


def _vacuum(fqn: str, c: str, s: str, t: str, vac: dict[str, Any], epoch: int, dry_run: bool, trigger: str) -> tuple[bool, dict[str, Any], str]:
    """(ran as a dry run, metrics, table id). Deletion is delta-rs' VACUUM; file sizes are read from disk before it runs."""
    dt = delta.open_table(c, s, t, "write")
    table_id = dt.metadata().id
    retention = int(vac["retention_hours"])
    if retention < MIN_RETENTION_HOURS:
        raise QualityError(f"VACUUM retention must be at least {MIN_RETENTION_HOURS} hours")
    downgraded = False
    if not dry_run and not vacuum_state(fqn, vac, epoch, table_id)["unlocked"]:
        if trigger != "schedule":
            raise QualityError(_locked_message(retention, int(vac["dry_run_days"])), 409)
        dry_run, downgraded = True, True  # the dry-run-first rule: this scheduled run only measures, the next one may delete
    root = Path(delta.table_row(c, s, t, "none")["path"])
    sizes = _present_sizes(root, delta.vacuum(c, s, t, retention, True)["files"])  # always list first: the sizes must be read before anything is deleted
    if not dry_run:
        deleted = set(delta.vacuum(c, s, t, retention, False)["files"])
        sizes = {f: n for f, n in sizes.items() if f in deleted}
    return dry_run, {"files": len(sizes), "bytes": sum(sizes.values()), "retention_hours": retention, "downgraded": downgraded}, table_id


def _locked_message(retention: int, days: int) -> str:
    return (f"A VACUUM that deletes needs a successful dry run of this table with {retention} hours retention, finished in the last {days} days and after "
            "the policy was created or its retention last changed. Run a dry run first.")


def _guard_manual_vacuum(fqn: str, c: str, s: str, t: str, engine: str, vac: dict[str, Any], epoch: int) -> None:
    """Refuse a manual real VACUUM without a qualifying dry run before anything is recorded. A table that cannot be opened is left to the run itself,
    which fails and records why."""
    try:
        with delta.using(engine):
            table_id = delta.open_table(c, s, t, "write").metadata().id
    except Exception:  # noqa: BLE001
        return
    if not vacuum_state(fqn, vac, epoch, table_id)["unlocked"]:
        raise QualityError(_locked_message(int(vac["retention_hours"]), int(vac["dry_run_days"])), 409)


def execute(fqn: str, operation: str, *, trigger: str, actor: str, actor_id: str | None = None, dry_run: bool = False, engine: str | None = None) -> dict[str, Any]:
    """Run one operation now and record it. Returns the run (status success, failed or skipped); only a request that cannot be run at all raises:
    an unknown table without a policy (404), a dry run of anything but VACUUM, or a real manual VACUUM that the dry-run-first rule refuses (409)."""
    if operation not in OPERATIONS:
        raise QualityError(f"unknown operation '{operation}'; use one of {', '.join(OPERATIONS)}")
    if dry_run and operation != "vacuum":
        raise QualityError("Only VACUUM has a dry run")
    c, s, t = common.split_fqn(fqn)
    pol = store.get_policy(fqn)
    eng = pol["engine"] if pol else _engine(engine)
    cfg = pol or defaults()
    epoch = pol["vacuum_epoch"] if pol else 0
    if pol is None and not delta.is_delta(c, s, t, eng):
        raise LookupError(f"{fqn} is not a Delta table")
    if operation == "vacuum" and not dry_run and trigger == "manual" and cfg["vacuum"]["dry_run_first"]:
        _guard_manual_vacuum(fqn, c, s, t, eng, cfg["vacuum"], epoch)

    denied: DataPolicyDenied | None = None
    try:
        write_access.modify_table(c, s, t)  # OPTIMIZE, VACUUM and checkpoints rewrite the table's files and log: MODIFY for whoever asks, or for the policy owner on a schedule
    except DataPolicyDenied as e:
        if trigger != "schedule":
            raise
        denied = e  # a schedule whose owner lost the privilege fails clearly in the run history, and touches nothing

    retention = int(cfg["vacuum"]["retention_hours"]) if operation == "vacuum" else None
    if not _claim(fqn):
        return store.add_skipped(fqn, eng, operation, trigger, dry_run, actor, common.now_ms(), "Skipped: another maintenance run on this table is still running")
    run_id = store.start_run(fqn, eng, operation, trigger, dry_run, actor, common.now_ms(), retention)
    status, error, metrics, table_id, ran_dry = "success", None, {}, None, dry_run
    try:
        try:
            if denied is not None:
                raise denied
            with delta.using(eng), delta.acting_as(actor):
                if operation == "optimize":
                    metrics = _optimize(c, s, t, cfg["optimize"])
                elif operation == "checkpoint":
                    metrics = _checkpoint(c, s, t)
                else:
                    ran_dry, metrics, table_id = _vacuum(fqn, c, s, t, cfg["vacuum"], epoch, dry_run, trigger)
        except Exception as e:  # noqa: BLE001 - a failing run is a result, it must not stop the scheduler or the request
            status, error = "failed", _describe(fqn, e)
            if trigger == "schedule":  # a manual run reports to the person who asked
                diagnostics.capture("background", e, source="maintenance.run", group=f"table:{fqn}:{operation}", context={"run_id": run_id, "operation": operation, "trigger": trigger})
        run = store.finish_run(run_id, status, common.now_ms(), error=error, metrics=metrics, dry_run=ran_dry if operation == "vacuum" else None, table_id=table_id)
        if status == "success" and trigger == "schedule":
            diagnostics.succeeded("maintenance.run", f"table:{fqn}:{operation}")
    finally:
        _release(fqn)
    _audit(run, actor, actor_id)
    _notify(run, pol)
    return run


def _audit(run: dict[str, Any], actor: str, actor_id: str | None) -> None:
    """Real VACUUMs are always audited, manual OPTIMIZE and checkpoint runs too; scheduled ones every minute would only be noise."""
    op = run["operation"]
    if not ((op == "vacuum" and not run["dry_run"]) or run["trigger"] == "manual"):
        return
    m = run["metrics"]
    details: dict[str, Any] = {"run": run["id"], "trigger": run["trigger"], "dry_run": run["dry_run"]}
    if op == "vacuum":
        details.update(files=m.get("files"), bytes=m.get("bytes"), retention_hours=run["retention_hours"])
    elif op == "optimize":
        details.update(files_added=m.get("files_added"), files_removed=m.get("files_removed"), bytes_saved=m.get("bytes_saved"))
    else:
        details.update(version=m.get("version"))
    record_audit(actor, f"maintenance.{op}", "table", run["fqn"], run["fqn"], details, "success" if run["status"] == "success" else "failure", actor_id=actor_id)


def _notify(run: dict[str, Any], pol: dict[str, Any] | None) -> None:
    """A failure is announced once per streak: a failing schedule does not repeat the same alert every run."""
    if pol is None:
        return
    fqn, label = run["fqn"], LABEL[run["operation"]]
    url = f"/quality/maintenance?table={quote(fqn)}"
    if run["status"] == "failed" and pol["notify_on_failure"]:
        prev = store.previous_finished(fqn, run["operation"], run["id"])
        if prev and prev["status"] == "failed" and prev["error"] == run["error"]:
            return
        common.notify("maintenance.finished", f"{label} failed: {fqn}", f"{label} of {fqn} failed: {run['error']}", url, pol["owner"], kind="failure")
    elif run["status"] == "success" and run["trigger"] == "schedule" and pol["notify_on_success"]:
        m = run["metrics"]
        if run["operation"] == "optimize":
            summary = f"{m.get('files_removed', 0)} files compacted into {m.get('files_added', 0)}"
        elif run["operation"] == "vacuum":
            summary = f"{'dry run: ' if run['dry_run'] else ''}{m.get('files', 0)} files, {m.get('bytes', 0)} bytes"
        else:
            summary = f"checkpoint at version {m.get('version')}"
        common.notify("maintenance.finished", f"{label} finished: {fqn}", f"{label} of {fqn} finished: {summary}", url, pol["owner"], kind="success")


# ---------------------------------------------------------------- scheduler

def run_scheduled(fqn: str, operations: list[str]) -> None:
    pol = store.get_policy(fqn)
    if pol is None:
        return
    for op in operations:  # one task per table, so operations due together run one after the other instead of finding each other busy
        try:
            execute(fqn, op, trigger="schedule", actor=pol["owner"])
        except Exception:  # noqa: BLE001 - one operation failing to start must not stop the others
            log.exception("scheduled %s of %s could not start", op, fqn)


def _record_gone(pol: dict[str, Any], operations: list[str], message: str) -> None:
    """Each due operation of a policy whose owner no longer exists is recorded as a failed run with that message; the table was not touched."""
    for op in operations:
        now = common.now_ms()
        run_id = store.start_run(pol["fqn"], pol["engine"], op, "schedule", False, pol["owner"], now)
        store.finish_run(run_id, "failed", now, error=message[:500])


def tick(now: int) -> None:
    for pol in store.due(now):
        ops = []
        for op in OPERATIONS:
            due_at, cfg = pol["next"][op], pol[op]
            if due_at is None or due_at > now:
                continue
            store.set_next(pol["fqn"], op, scheduler.next_fire(cfg["cron"], cfg["timezone"], now) if cfg["enabled"] else None)
            if cfg["enabled"] and not scheduler.is_stale(due_at, now):
                ops.append(op)
        if ops:
            scheduler.submit(pol["owner"], run_scheduled, pol["fqn"], ops, gone=lambda message, p=pol, o=ops: _record_gone(p, o, message))


def start() -> None:
    """Close runs a previous process left open and start the shared scheduler with this area's tick (idempotent)."""
    if not workers.is_primary():
        return
    store.close_interrupted(common.now_ms())
    scheduler.register("maintenance", tick)
    scheduler.start()


# ---------------------------------------------------------------- policies

def save_policy(fqn: str, raw: dict[str, Any], *, username: str) -> dict[str, Any]:
    c, s, t = common.split_fqn(fqn)
    existing = store.get_policy(fqn)
    eng = _engine(raw.get("engine") or (existing["engine"] if existing else None))
    with delta.using(eng):
        dt = delta.open_table(c, s, t, "write")  # the table must be a Delta table now, and writable by the caller
    new = normalize(raw, [f.name for f in dt.schema().fields], list(dt.metadata().partition_columns))
    if existing and (existing["engine"], existing["optimize"], existing["vacuum"], existing["checkpoint"], existing["notify_on_failure"], existing["notify_on_success"]) == (
            eng, new["optimize"], new["vacuum"], new["checkpoint"], new["notify_on_failure"], new["notify_on_success"]):
        return existing  # the same settings again: nothing is rewritten, so the schedule keeps its next run times
    now = common.now_ms()
    # A new policy, or a changed retention, starts the dry-run-first rule over: only a dry run made after this moment can unlock deletes.
    epoch = existing["vacuum_epoch"] if existing and existing["vacuum"]["retention_hours"] == new["vacuum"]["retention_hours"] else now
    next_at = {op: scheduler.next_fire(new[op]["cron"], new[op]["timezone"], now) if new[op]["enabled"] else None for op in OPERATIONS}
    return store.put_policy(fqn, engine=eng, owner=existing["owner"] if existing else username, optimize=new["optimize"], vacuum=new["vacuum"],
                            checkpoint=new["checkpoint"], notify_on_failure=new["notify_on_failure"], notify_on_success=new["notify_on_success"],
                            vacuum_epoch=epoch, next_at=next_at, now=now, actor=username)


def policy_view(fqn: str, engine: str | None) -> dict[str, Any]:
    """The policy (or the defaults a table without one uses), the table's state and the dry-run-first status, for the editor."""
    pol = store.get_policy(fqn)
    eng = pol["engine"] if pol else _engine(engine)
    state = table_state(fqn, eng)
    if pol is None and not state["delta"]:
        raise LookupError(state["error"])
    cfg = pol or defaults()
    return {"fqn": fqn, "engine": eng, "policy": pol, "defaults": defaults(), "table": state, "limits": LIMITS, "running": is_running(fqn),
            "vacuum": vacuum_state(fqn, cfg["vacuum"], pol["vacuum_epoch"] if pol else 0, state["table_id"])}


def fleet(visible: Callable[[str], bool]) -> dict[str, Any]:
    """Every Delta table of the workspace lake and every table that has a policy, that `visible` lets the caller see, with state, policy summary and last runs."""
    policies = {p["fqn"]: p for p in store.all_policies()}
    refs = {f"{r['catalog']}.{r['schema']}.{r['name']}": "duckdb" for r in lake_registry.all_tables()}
    refs.update({fqn: p["engine"] for fqn, p in policies.items()})
    latest, dry = store.latest_runs(), store.latest_dry_runs()
    rows = []
    for fqn, eng in sorted((f, e) for f, e in refs.items() if visible(f)):
        pol = policies.get(fqn)
        state = table_state(fqn, eng)
        state.pop("columns")
        cfg = pol or defaults()
        rows.append({"fqn": fqn, "engine": eng, **state, "policy": pol, "running": is_running(fqn), "last_dry_run": dry.get(fqn),
                     "vacuum": vacuum_state(fqn, cfg["vacuum"], pol["vacuum_epoch"] if pol else 0, state["table_id"]),
                     "last": {op: latest.get((fqn, op)) for op in OPERATIONS}})
    return {"limits": LIMITS, "tables": rows}
