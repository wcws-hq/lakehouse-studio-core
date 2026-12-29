# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Restore a managed PostgreSQL instance from its pgBackRest repository: to a point in time, to a backup, or to the end of the archived WAL.

Two modes, both run as a job in a background thread that records its steps (the page polls `get_job`):

    new_instance   the default. A new clone `postgres-<slug>` (own slot, port, directory and admin password) is created from the repository. The source is
                   never touched. The clone replays WAL from the source's repository to the target, is promoted, cut off from that repository (its own
                   `backrest` settings block is empty, so it never archives into it and its restore command is removed), gets a new admin password and is
                   left running. Any failure removes the half-built clone, so nothing is left behind.
    in_place       replaces the data of the instance itself. The typed instance id must match, a safety backup (`pre-restore` in the history) is taken first
                   and a failed safety backup stops everything before anything changes. Then the instance is stopped, restored with `--delta`, started and
                   replayed to the target. PostgreSQL's roles are those of the backup, so the logins and the Data API are synced back to what this application
                   holds (`credentials.resync`, `dataapi.resync`). Backups and restores of that instance are blocked while it runs. When the files were replaced and
                   the target then cannot be reached, the safety backup is restored and the instance started again: it is never left stopped by a failed recovery.

A time target must lie before the last commit in the archived WAL (`backrest.restore_window`): PostgreSQL stops recovery at the first commit after the target, so
WAL that ends first cannot reach a later time. Anything newer is restored with the target type `latest`.

Subscriptions (logical replication into the instance) never survive a restore as they were: the restored catalog lists them as enabled with the original's slot, and a copy
must not consume it. The apply workers are held before the restored server starts, every subscription is disabled and cut loose from its slot (`subscriptions.py`), and
the server restarts once to lift the hold. Replication slots themselves are not part of a backup.

The same request key answers the first job again, so a repeated request never makes a second clone.
"""
import json
import logging
import os
import shutil
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from typing import Any

import psycopg
from psycopg import sql

from app import diagnostics, workers
from app.engines import EngineError
from app.lakebase import autostart, backrest, confd, credentials, dataapi, instances, pooler, replication, rotation, store, subscriptions, walconf
from app.lakebase import sql as lbsql
from app.lakebase.errors import Conflict, LakebaseError, NotFound
from app.notify import service as notify
from app.stores import compute
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")
_start_lock = threading.Lock()  # a job is looked up by its request key, the instance or the operation lock taken and the row inserted as one step

TARGET_TYPES = ("time", "backup", "latest")
MODES = ("new_instance", "in_place")
RECOVERY_TIMEOUT_SECONDS = 3600
TIMELINE_REFUSAL = "[058]"  # pgBackRest error 058: the chosen backup is not on the history of the target timeline (it is on another timeline, or it was made after the target timeline forked)
RECOVERY_POLL_SECONDS = 1.0
SERVER_LOG_TAIL = 600
JOBS_MAX_PAGE = 100
# What a restore leaves in postgresql.auto.conf: removed once recovery has ended, so a restart never tries to recover again.
RECOVERY_SETTINGS = ("restore_command", "recovery_target", "recovery_target_time", "recovery_target_name", "recovery_target_xid", "recovery_target_lsn",
                     "recovery_target_inclusive", "recovery_target_timeline", "recovery_target_action")
CLONE_STEPS = (("restore", "Copying the backup"), ("prepare", "Making the copy independent"), ("recover", "Replaying WAL to the target"),
               ("secure", "Setting a new admin password"), ("ready", "Checking the new instance"))
IN_PLACE_STEPS = (("backup", "Taking a safety backup"), ("stop", "Stopping the instance"), ("restore", "Restoring the files"),
                  ("recover", "Starting and replaying WAL to the target"), ("sync", "Re-applying logins and the Data API"), ("ready", "Checking the instance"))

SCHEMA = """
create table if not exists restore_jobs (
  id text primary key, instance text not null, request_key text, mode text not null, status text not null, target_type text not null, target text,
  clone_id text, steps text not null, error text, actor text not null, started_at text not null, finished_at text);
create unique index if not exists restore_jobs_key on restore_jobs (instance, request_key) where request_key is not null;
create index if not exists restore_jobs_instance on restore_jobs (instance, started_at desc);
"""


def db() -> Any:
    return store.connect(SCHEMA)


# ------------------------------------------------------------------------------------------------------------------------------- target

def parse_time(text: str) -> datetime:
    """A UTC moment from `2026-10-16T12:55:40`, `... 12:55:40.5Z` or with an offset. A time without an offset is UTC."""
    try:
        parsed = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError as e:
        raise LakebaseError("The time is not valid. Use a date and time like 2026-10-16 12:55:40 (UTC).", code="invalid_target") from e
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _at(moment: str) -> str:
    return datetime.fromisoformat(moment).strftime("%Y-%m-%d %H:%M:%S UTC")


def resolve_target(inst: instances.Instance, target_type: str, value: str | None) -> tuple[list[str], str]:
    """(pgBackRest restore arguments, a short description) for the target, refusing what the repository cannot restore."""
    if target_type not in TARGET_TYPES:
        raise LakebaseError(f"The target type must be one of {', '.join(TARGET_TYPES)}.", code="invalid_target")
    listing = backrest.info(inst)
    window = backrest.restore_window(inst, listing)
    if not window["backups"]:
        raise Conflict("There is no finished backup to restore from yet. Run a backup first.", code="no_backup")
    if target_type == "latest":
        return [], "the end of the archived WAL"
    if target_type == "backup":
        if not value or not backrest.LABEL.match(value) or value not in window["backups"]:
            raise LakebaseError("Choose one of the backups in the list.", code="invalid_target")
        return ["--type=immediate", f"--set={value}", "--target-action=promote"], f"backup {value}"
    if not value:
        raise LakebaseError("Pick a date and time (UTC) to restore to.", code="invalid_target")
    moment = parse_time(value)
    earliest, latest = backrest.parse_iso(window["earliest"]), backrest.parse_iso(window["latest"])
    assert earliest is not None
    if latest is None:
        raise LakebaseError(f"{window['latest_note']} Pick a backup, or restore to the latest archived data.", code="target_too_late")
    if latest <= earliest:
        raise LakebaseError(f"The last change in the archived WAL is from {_at(window['latest'])}, before the oldest backup finished ({_at(window['earliest'])}). "
                            "There is no time to restore to yet: restore a backup, or the latest archived data.", code="target_too_late")
    if moment <= earliest:
        raise LakebaseError(f"The oldest backup finished at {_at(window['earliest'])}. Pick a time after that, or restore that backup itself.", code="target_too_early")
    if moment > latest:
        raise LakebaseError(f"The newest time a restore can reach is {_at(window['latest'])}, just before the last change in the archived WAL; PostgreSQL stops at the first "
                            "change after the target and the WAL has none. Pick an earlier time, or restore the latest archived data, which includes that change.",
                            code="target_too_late")
    stamp = moment.strftime("%Y-%m-%d %H:%M:%S.") + f"{moment.microsecond // 1000:03d}+00"
    return ["--type=time", f"--target={stamp}", "--target-action=promote"], f"{_at(moment.isoformat())}"


# ------------------------------------------------------------------------------------------------------------------------------- jobs

def _job(row: Any) -> dict[str, Any]:
    out = dict(row)
    out["steps"] = json.loads(out["steps"])
    out.pop("request_key", None)
    return out


def get_job(inst: instances.Instance, job_id: str) -> dict[str, Any]:
    with closing(db()) as c:
        row = c.execute("select * from restore_jobs where id = ? and instance = ?", (job_id, inst.id)).fetchone()
    if not row:
        raise NotFound("No such restore.")
    return _job(row)


def list_jobs(inst: instances.Instance, *, limit: int, offset: int, after: tuple[str, list[Any]] | None = None) -> dict[str, Any]:
    """`after` is a keyset resume clause from `pagination.sql_after(["started_at", "rowid"], pager)` (empty on a first page): it narrows the page query only, `total`
    still counts every job. Passing it (even empty) makes each item carry its `rid` (the row id the next token is built from); the caller removes it."""
    limit = max(1, min(limit, JOBS_MAX_PAGE))
    where, params = ("instance = ? and " + after[0], [inst.id, *after[1]]) if after and after[0] else ("instance = ?", [inst.id])
    with closing(db()) as c:
        total = c.execute("select count(*) from restore_jobs where instance = ?", (inst.id,)).fetchone()[0]
        rows = c.execute(f"select rowid as rid, * from restore_jobs where {where} order by started_at desc, rowid desc limit ? offset ?",  # noqa: S608 - `where` is built from constants above
                         [*params, limit, max(0, offset)]).fetchall()
    items = [_job(r) for r in rows]
    if after is None:
        for item in items:
            del item["rid"]
    return {"items": items, "total": total, "limit": limit, "offset": max(0, offset)}


def _job_for_key(inst: instances.Instance, request_key: str) -> dict[str, Any] | None:
    with closing(db()) as c:
        row = c.execute("select * from restore_jobs where instance = ? and request_key = ?", (inst.id, request_key)).fetchone()
    return _job(row) if row else None


def restoring(instance_id: str) -> bool:
    """True while a restore to a new instance is still building this clone: its files are half written, so it must not be started, stopped or deleted."""
    with closing(db()) as c:
        return c.execute("select 1 from restore_jobs where clone_id = ? and status = 'running'", (instance_id,)).fetchone() is not None


def interrupted(instance_id: str) -> bool:
    """True while a job that replaces this instance's files (in place) or builds it (a clone) is recorded as running: at start-up that is a restore the previous process
    did not finish, and the instance must not be started from half-written files."""
    with closing(db()) as c:
        return c.execute("select 1 from restore_jobs where (instance = ? and mode = 'in_place' or clone_id = ?) and status = 'running'", (instance_id, instance_id)).fetchone() is not None


def _set_step(job_id: str, key: str, state: str, detail: str | None = None, label: str | None = None) -> None:
    """Update one step of the job; a `label` adds the step when the job does not list it (the rollback step exists only when a rollback happens)."""
    with closing(db()) as c, c:
        steps = json.loads(c.execute("select steps from restore_jobs where id = ?", (job_id,)).fetchone()["steps"])
        if label and not any(step["key"] == key for step in steps):
            steps.append({"key": key, "label": label, "status": "pending", "detail": None})
        for step in steps:
            if step["key"] == key:
                step.update(status=state, detail=detail)
        c.execute("update restore_jobs set steps = ? where id = ?", (json.dumps(steps), job_id))


def _finish(job_id: str, status: str, error: str | None = None, clone_id: str | None = None) -> None:
    with closing(db()) as c, c:
        if status == "failed":  # the step that was running is the one that failed
            steps = json.loads(c.execute("select steps from restore_jobs where id = ?", (job_id,)).fetchone()["steps"])
            c.execute("update restore_jobs set steps = ? where id = ?", (json.dumps([{**s, "status": "failed"} if s["status"] == "running" else s for s in steps]), job_id))
        c.execute("update restore_jobs set status = ?, error = ?, finished_at = ?, clone_id = coalesce(?, clone_id) where id = ?", (status, error, store.now(), clone_id, job_id))


def _insert_job(inst: instances.Instance, *, request_key: str | None, mode: str, target_type: str, target: str, clone_id: str | None, actor: str) -> dict[str, Any]:
    job_id = uuid.uuid4().hex
    plan = CLONE_STEPS if mode == "new_instance" else IN_PLACE_STEPS
    steps = [{"key": k, "label": label, "status": "pending", "detail": None} for k, label in plan]
    with closing(db()) as c, c:
        c.execute("insert into restore_jobs (id, instance, request_key, mode, status, target_type, target, clone_id, steps, actor, started_at) values (?,?,?,?,?,?,?,?,?,?,?)",
                  (job_id, inst.id, request_key, mode, "running", target_type, target, clone_id, json.dumps(steps), actor, store.now()))
    return get_job(inst, job_id)


# ------------------------------------------------------------------------------------------------------------------------------- request

def request_restore(source: instances.Instance, *, mode: str, target_type: str, target: str | None, name: str | None, confirm: str | None,
                    request_key: str | None, actor: str) -> tuple[dict[str, Any], bool]:
    """Validate and start a restore. Returns (job, created); the same `request_key` returns the first job (created False) without starting anything."""
    if mode not in MODES:
        raise LakebaseError(f"The mode must be one of {', '.join(MODES)}.", code="invalid_mode")
    if request_key:
        existing = _job_for_key(source, request_key)
        if existing:
            return existing, False
    backrest.guard(source)
    if not backrest.stanza_ready(source):
        raise Conflict("Backups are not set up yet. Enable WAL archiving and take a backup first.", code="archiving_not_enabled")
    args, description = resolve_target(source, target_type, target)
    with _start_lock:
        # Checked again under the lock: a request with the same key that got here first is still creating its clone or taking the operation lock, and
        # the second one must answer its job, not a name or lock conflict.
        if request_key and (existing := _job_for_key(source, request_key)):
            return existing, False
        if mode == "in_place":
            return _start_in_place(source, args, description, target_type, target, confirm, request_key, actor), True
        return _start_clone(source, args, description, target_type, target, name, request_key, actor)


def _start_clone(source: instances.Instance, args: list[str], description: str, target_type: str, target: str | None, name: str | None,
                 request_key: str | None, actor: str) -> tuple[dict[str, Any], bool]:
    if not name:
        raise LakebaseError("Give the new instance a name.", code="name_required")
    clone = instances.create_clone(name, source.id, f"{target_type}: {description}", actor)
    try:
        job = _insert_job(source, request_key=request_key, mode="new_instance", target_type=target_type, target=description, clone_id=clone.id, actor=actor)
    except BaseException:
        _discard_clone(clone)
        raise
    threading.Thread(target=_clone_thread, args=(job["id"], source, clone, args, actor), name=f"lakebase-restore-{clone.id}", daemon=True).start()
    return job, True


def _start_in_place(source: instances.Instance, args: list[str], description: str, target_type: str, target: str | None, confirm: str | None,
                    request_key: str | None, actor: str) -> dict[str, Any]:
    if confirm != source.id:
        raise LakebaseError(f"Type the instance name ({source.id}) to confirm that its current data is replaced.", code="confirmation_required")
    lbsql.require_running(source)
    fd = backrest.acquire(source, "a restore")
    try:
        job = _insert_job(source, request_key=request_key, mode="in_place", target_type=target_type, target=description, clone_id=None, actor=actor)
        threading.Thread(target=_in_place_thread, args=(job["id"], source, args, actor, fd), name=f"lakebase-restore-{source.id}", daemon=True).start()
    except BaseException:
        backrest.release(fd)
        raise
    return job


# ------------------------------------------------------------------------------------------------------------------------------- running

def _explain(message: str) -> str:
    """A plain sentence for the failures a restore can end in."""
    if "recovery ended before configured recovery target was reached" in message:
        return "The archived WAL ends before the chosen time, so the instance could not reach it. Pick an earlier time, or restore the latest archived data."
    return message


class Unchanged(LakebaseError):
    """pgBackRest refused the restore before it wrote anything, so the files of the instance are as they were."""


def _earlier_backups(inst: instances.Instance, args: list[str]) -> list[str]:
    """The good backups that finished before a time target, newest first. Nothing for the other kinds of target."""
    stamp = next((a.partition("=")[2] for a in args if a.startswith("--target=")), "")
    if "--type=time" not in args or not stamp:
        return []
    moment = parse_time(stamp)
    known = [b for b in backrest.info(inst)["backups"] if not b["error"] and b["finished_at"] and (backrest.parse_iso(b["finished_at"]) or moment) <= moment]
    return [b["label"] for b in sorted(known, key=lambda b: b["finished_at"], reverse=True)]


def _restore_files(inst: instances.Instance, args: list[str], *, cluster: list[str]) -> None:
    """`pgbackrest restore` with `args`. For a time target pgBackRest takes the newest backup that finished before it, and refuses when that backup belongs to a
    timeline the instance no longer follows (an earlier restore in place moved it to a new one). The older backups are then tried in turn, newest first, until one
    lies on the history the server follows now. When none does, `Unchanged` is raised: that refusal comes before pgBackRest writes any file."""
    def attempt(extra: list[str]) -> None:
        backrest.run(inst, ["restore", *cluster, *args, *extra], timeout=backrest.RESTORE_TIMEOUT, database=False)

    try:
        return attempt([])
    except LakebaseError as e:
        if TIMELINE_REFUSAL not in e.message:
            raise
    for label in _earlier_backups(inst, args):
        try:
            return attempt([f"--set={label}"])
        except LakebaseError as e:
            if TIMELINE_REFUSAL not in e.message:
                raise
    raise Unchanged("No backup from before that time belongs to the history this instance follows now, because an earlier restore moved it onto a new timeline. "
                    "Choose a backup from the list, or a time after the last restore.", status=409, code="target_unreachable")


def _server_log(inst: instances.Instance) -> str:
    try:
        return inst.engine.log_file.read_text()[-SERVER_LOG_TAIL:]
    except OSError:
        return ""


def _wait_recovered(inst: instances.Instance) -> None:
    """Block until the instance has left recovery (promoted). Fails when the server stops or recovery takes longer than RECOVERY_TIMEOUT_SECONDS."""
    deadline = time.monotonic() + RECOVERY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if inst.engine.health()["status"] != "ready":
            raise LakebaseError(_explain(f"The server stopped while replaying WAL: {_server_log(inst).strip()}"), status=409, code="recovery_failed")
        with lbsql.connect(inst, "postgres") as conn:
            if not conn.execute("select pg_is_in_recovery() as recovering").fetchone()["recovering"]:
                return
        time.sleep(RECOVERY_POLL_SECONDS)
    raise LakebaseError("Replaying WAL took longer than an hour and was stopped.", status=409, code="recovery_timeout")


def _clear_recovery_settings(inst: instances.Instance) -> None:
    with lbsql.connect(inst, "postgres") as conn:
        for key in RECOVERY_SETTINGS:
            conn.execute(sql.SQL("alter system reset {}").format(sql.Identifier(key)))
        conn.execute("select pg_reload_conf()")


def _start(inst: instances.Instance) -> None:
    try:
        inst.engine.start()
    except Exception as e:  # noqa: BLE001 - the engine raises EngineError, subprocess raises OSError
        raise LakebaseError(_explain(str(e)), status=409, code="start_failed") from e


def _audit(actor: str, source: instances.Instance, action: str, details: dict[str, Any], outcome: str) -> None:
    settings_store.record_audit(actor, action, "lakebase", source.id, source.label, details, outcome)


def _discard_clone(clone: instances.Instance) -> None:
    """Remove a clone that never finished restoring: stop it, forget it, delete its files. Every step is best effort so one failure does not leave the rest."""
    try:
        clone.engine.stop()
    except Exception:  # noqa: BLE001
        log.exception("Managed PostgreSQL restore: could not stop %s while discarding it", clone.id)
    root = clone.engine.root
    try:
        instances.run_drop(clone)
    finally:
        compute.delete_engine_config(clone.id)
        try:
            instances.drop_clone(clone.id)
        except LakebaseError:
            pass
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(instances.work_dir(clone.id), ignore_errors=True)
        store.forget_instance(clone.id)


def _clone_thread(job_id: str, source: instances.Instance, clone: instances.Instance, args: list[str], actor: str) -> None:
    label = _job_label(job_id, source)
    try:
        _run_clone(job_id, source, clone, args)
    except Exception as e:  # noqa: BLE001 - whatever failed, the job ends failed and the half-built clone is removed
        message = e.message if isinstance(e, LakebaseError) else str(e) or "The restore failed."
        diagnostics.capture("background", "Managed PostgreSQL restore into a new instance failed", source="restore.run", group=f"instance:{source.id}", context={"instance": source.id, "job_id": job_id})
        log.warning("Managed PostgreSQL restore of %s into %s failed: %s", source.id, clone.id, message)
        _discard_clone(clone)
        _finish(job_id, "failed", message)
        _audit(actor, source, "lakebase.backup.restore", {"clone": clone.id, "target": label, "error": message}, "failed")
        _emit(source, actor, False, f"Restore of {source.label} failed", message)
    else:
        _finish(job_id, "succeeded", clone_id=clone.id)
        diagnostics.succeeded("restore.run", f"instance:{source.id}")
        _audit(actor, source, "lakebase.backup.restore", {"clone": clone.id, "target": label}, "success")
        _emit(source, actor, True, f"{clone.id} is ready", f"{source.label} was restored to {label} as the new instance {clone.id}.")
    finally:
        backrest.end_recovery_env(clone.id)


def _job_label(job_id: str, source: instances.Instance) -> str:
    return get_job(source, job_id)["target"]


def _emit(source: instances.Instance, actor: str, ok: bool, title: str, body: str) -> None:
    notify.emit("lakebase.restore.finished", {"owner": None if actor == "system" else actor, "kind": "success" if ok else "failure", "title": title, "body": body,
                                              "url": "/compute/postgres/backups", "instance": source.id})


def _run_clone(job_id: str, source: instances.Instance, clone: instances.Instance, args: list[str]) -> None:
    cluster = clone.cluster_dir
    _set_step(job_id, "restore", "running")
    backrest.recovery_env(source, clone.id)  # the clone's restore command reads WAL from the source's repository: it needs that repository's secrets
    _restore_files(source, args, cluster=[f"--pg1-path={os.path.realpath(cluster)}", f"--cmd={backrest.binary()}"])
    _set_step(job_id, "restore", "done")

    _set_step(job_id, "prepare", "running")
    confd.write_section(cluster, backrest.SECTION, {})  # never archive into the source's repository
    confd.write_section(cluster, walconf.SECTION, {})  # the source's publishing settings are not the clone's: it starts with the server defaults
    if subscriptions.may_have(source):
        subscriptions.hold(clone)  # no apply worker may run before the subscriptions are cut loose from their slots (secure step)
    fresh = clone.engine._cfg()  # a new random admin password and this clone's own port
    origin = lbsql.admin_config(source)
    carried = {**fresh, "user": origin["user"], "database": origin["database"], "statement_timeout_ms": origin["statement_timeout_ms"]}
    earlier = {"password_history": origin["password_history"]} if origin.get("password_history") else {}  # a target before one of the source's password changes restores an earlier password
    compute.save_engine_config(clone.id, {**carried, "password": origin["password"], **earlier})  # until the role is changed below the restored data still has the old one
    _set_step(job_id, "prepare", "done")

    _set_step(job_id, "recover", "running")
    _start(clone)
    _wait_recovered(clone)
    _set_step(job_id, "recover", "done")

    _set_step(job_id, "secure", "running")
    with lbsql.connect(clone, "postgres") as conn:
        conn.execute(sql.SQL("alter role {} password {}").format(sql.Identifier(origin["user"]), sql.Literal(fresh["password"])))
    compute.save_engine_config(clone.id, carried | {"password": fresh["password"]})
    try:
        clone.engine.ensure_sandbox(force=True)  # the restored data holds the source's sandbox role and password: the clone's own replace them
    except EngineError as e:
        raise LakebaseError(f"The new instance could not prepare the role its SQL statements run as: {e}", status=409, code="sandbox_failed") from e
    rotation.mark_current(clone, "created from a backup with new passwords")
    _clear_recovery_settings(clone)
    replication.lock_role(clone)  # the restored replication login has the source's password
    subscriptions.detach_all(clone)  # a copy must never consume the slot of the original
    subscriptions.release(clone)
    _set_step(job_id, "secure", "done")

    _set_step(job_id, "ready", "running")
    with lbsql.connect(clone) as conn:
        row = conn.execute("select pg_is_in_recovery() as recovering, current_setting('archive_mode') as archive_mode").fetchone()
    if row["recovering"] or row["archive_mode"] != "off":
        raise LakebaseError("The new instance did not finish recovery cleanly.", status=409, code="recovery_failed")
    _set_step(job_id, "ready", "done")


def _in_place_thread(job_id: str, inst: instances.Instance, args: list[str], actor: str, fd: int) -> None:
    label = _job_label(job_id, inst)
    try:
        _run_in_place(job_id, inst, args, actor)
    except Exception as e:  # noqa: BLE001
        message = e.message if isinstance(e, LakebaseError) else str(e) or "The restore failed."
        diagnostics.capture("background", "Managed PostgreSQL in-place restore failed", source="restore.run", group=f"instance:{inst.id}", context={"instance": inst.id, "job_id": job_id})
        log.warning("Managed PostgreSQL in-place restore of %s failed: %s", inst.id, message)
        _finish(job_id, "failed", message)
        _audit(actor, inst, "lakebase.backup.restore_in_place", {"target": label, "error": message}, "failed")
        _emit(inst, actor, False, f"Restore of {inst.label} failed", message)
    else:
        _finish(job_id, "succeeded")
        diagnostics.succeeded("restore.run", f"instance:{inst.id}")
        _audit(actor, inst, "lakebase.backup.restore_in_place", {"target": label}, "success")
        _emit(inst, actor, True, f"{inst.label} was restored", f"{inst.label} now holds its data as of {label}.")
    finally:
        backrest.release(fd)


def _sync_access(inst: instances.Instance) -> None:
    """PostgreSQL's roles went back to the backup's: bring the Connect logins and the Data API back to what this application holds, then let a running pooler
    follow. Safe to repeat, so a restore that is run again after a failure here ends in the same state."""
    try:
        inst.engine.forget_sandbox()  # the roles are the backup's: the role statements run as is prepared again
        inst.engine.ensure_sandbox(force=True)
    except EngineError as e:
        raise LakebaseError(f"The data is restored, but the role its SQL statements run as could not be prepared: {e} Running the restore again repeats this step.",
                            status=409, code="sync_failed") from e
    try:
        outcome = credentials.resync(inst)
        dataapi.resync(inst)
    except LakebaseError as e:
        raise LakebaseError(f"The data is restored, but the logins and the Data API could not be brought back in step: {e.message} Running the restore again repeats this step.",
                            status=409, code="sync_failed") from e
    try:
        pooler.sync(inst)
    except (LakebaseError, psycopg.Error) as e:
        log.warning("Managed PostgreSQL: the pooler of %s did not follow the restore (%s); the maintenance pass repeats it", inst.id, e)
    if outcome["pending"]:
        log.warning("Managed PostgreSQL restore of %s: %d credential(s) need a new password (rotate them)", inst.id, outcome["pending"])


def _roll_back(job_id: str, inst: instances.Instance, label: str, step: str, error: Exception) -> LakebaseError:
    """The files of `inst` were replaced and the restore then failed (`error`, at `step`): put the data of the safety backup `label` back and start the instance, so
    a failed restore never leaves it stopped. Returns the error to end the job with, which says whether the instance is running again."""
    reason = error.message if isinstance(error, LakebaseError) else str(error) or "The restore failed."
    _set_step(job_id, step, "failed")
    _set_step(job_id, "rollback", "running", None, "Putting the previous data back")
    try:
        try:
            inst.engine.stop()  # a server that stopped by itself is already down; one still running would stop pgBackRest from writing the files
        except EngineError as e:
            log.warning("Managed PostgreSQL restore of %s: stopping the server before the rollback failed: %s", inst.id, e)
        backrest.run(inst, ["restore", "--delta", f"--cmd={backrest.binary()}", "--type=immediate", f"--set={label}", "--target-action=promote"],
                     timeout=backrest.RESTORE_TIMEOUT, database=False)
        backrest.write_conf(inst, backrest.settings(inst))
        backrest.sync_server_settings(inst)
        confd.write_section(inst.cluster_dir, subscriptions.HOLD_SECTION, {})  # the hold of a failed restore is lifted with the files of the safety backup, not left to chance
        _start(inst)
        _wait_recovered(inst)
        _clear_recovery_settings(inst)
        _sync_access(inst)
    except Exception as e:  # noqa: BLE001 - whatever stops the rollback, the person is told the instance is not running on its previous data
        diagnostics.capture("background", "Managed PostgreSQL restore rollback failed", source="restore.rollback", group=f"instance:{inst.id}", context={"instance": inst.id, "job_id": job_id})
        log.warning("Managed PostgreSQL in-place restore of %s: the rollback to %s failed: %s", inst.id, label, e)
        return LakebaseError(f"Restore failed and the previous data could not be put back: {e.message if isinstance(e, LakebaseError) else e}. The instance may be stopped. "
                             f"The safety backup {label} holds the data from just before. What failed first: {reason}", status=409, code="rollback_failed")
    _set_step(job_id, "rollback", "done", label)
    return LakebaseError(f"Restore failed, instance restored to its previous state. It is running again with the data of the safety backup {label}. {reason}",
                         status=409, code="restore_rolled_back")


def _run_in_place(job_id: str, inst: instances.Instance, args: list[str], actor: str) -> None:
    _set_step(job_id, "backup", "running")
    row = backrest.insert_run(inst, "incr", "pre-restore", actor, None)
    result = backrest.execute_backup(inst, row["id"], "incr", actor)
    if result["status"] != "ok":
        raise LakebaseError(f"The safety backup failed, so nothing was changed: {result['error']}", status=409, code="pre_restore_failed")
    safety = result["label"]
    _set_step(job_id, "backup", "done", safety)

    held = subscriptions.may_have(inst)
    _set_step(job_id, "stop", "running")
    inst.engine.stop()
    _set_step(job_id, "stop", "done")

    _set_step(job_id, "restore", "running")
    try:
        _restore_files(inst, args, cluster=["--delta", f"--cmd={backrest.binary()}"])
    except Unchanged as e:
        _start(inst)  # pgBackRest wrote nothing: the instance goes on with the data it had
        raise LakebaseError(f"{e.message} Nothing was changed and the instance is running again. The safety backup {safety} was kept.", status=409, code=e.code) from e
    except Exception as e:  # noqa: BLE001 - pgBackRest may have written part of the files: the safety backup goes back
        raise _roll_back(job_id, inst, safety, "restore", e) from e
    step = "restore"
    try:
        backrest.write_conf(inst, backrest.settings(inst))
        backrest.sync_server_settings(inst)  # the restored lakebase.conf is from the backup: put the current archive settings back
        _set_step(job_id, "restore", "done")

        step = "recover"
        _set_step(job_id, step, "running")
        if held:
            subscriptions.hold(inst)  # no apply worker may start before the subscriptions are detached
        _start(inst)
        _wait_recovered(inst)
        _clear_recovery_settings(inst)
        subscriptions.detach_all(inst)  # data from an earlier time must not go on reading slots that the live data advanced: every subscription is cut loose from its slot
        subscriptions.release(inst)
        _set_step(job_id, "recover", "done")
    except Exception as e:  # noqa: BLE001 - the files are replaced and the target was not reached: the safety backup goes back
        raise _roll_back(job_id, inst, safety, step, e) from e

    _set_step(job_id, "sync", "running")
    _sync_access(inst)
    _set_step(job_id, "sync", "done")

    _set_step(job_id, "ready", "running")
    backrest.check(inst, actor)
    _set_step(job_id, "ready", "done")


# ------------------------------------------------------------------------------------------------------------------------------- start-up

def recover_interrupted() -> None:
    """At start-up: a job left `running` by a process that died is failed, and a clone it was building is discarded."""
    if not workers.is_primary():
        return
    with closing(db()) as c:
        rows = c.execute("select id, instance, clone_id from restore_jobs where status = 'running'").fetchall()
    for row in rows:
        if row["clone_id"]:
            try:
                _discard_clone(instances.get(row["clone_id"]))
            except LakebaseError:
                pass
        else:
            try:
                autostart.mark_stopped(instances.get(row["instance"]))  # its files may be half replaced: it is not started with the application
            except LakebaseError:
                pass
        _finish(row["id"], "failed", "The application stopped while this restore was running." + (" The unfinished copy was removed." if row["clone_id"]
                                                                                                  else " The instance was not started again: check it, then run the restore again."))


def drop_instance(inst: instances.Instance) -> None:
    """A clone is being deleted: forget the jobs of its own history and its saved engine settings."""
    with closing(db()) as c, c:
        c.execute("delete from restore_jobs where instance = ?", (inst.id,))
    compute.delete_engine_config(inst.id)


instances.on_startup(recover_interrupted)
instances.on_drop(drop_instance)

