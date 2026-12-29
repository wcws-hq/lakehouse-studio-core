# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Replacing the secrets of an instance that user SQL could have read, once.

Before user SQL ran as its own role (`app/engines/pg_sandbox.py`), a person with `sql.execute` ran as the cluster's superuser and could read `pg_authid`: the
SCRAM verifier of every role with a password, the platform role's included. `rotate_exposed_secrets` makes those verifiers worthless and is safe to repeat; the
generation marker in the Managed PostgreSQL store (`secret_rotation`) makes the automatic run happen once per instance.

What it does, in this order, and where each secret lives afterwards:

1. The sandbox role is prepared (`PostgresEngine.ensure_sandbox`), so user SQL stops using the superuser before anything else changes.
2. The platform role gets a new password. The engine's settings (`compute.sqlite`, sealed) hold it: first as a pending password, then the role is changed, then it
   becomes the password, so a crash in between never locks the application out and a repeat finishes the job. pgBackRest reads the user and password from those
   settings at every call (its configuration file holds the user name only), PgBouncer and PostgREST never held it.
3. The Data API authenticator gets a new password and JWT secret (`dataapi.rotate_secrets`, vault) and PostgREST restarts with them; while the Data API is off the
   role has no password at all.
4. Every issued Connect login is locked and becomes `pending` (`credentials.expire_all`): no login, no password, sessions ended. Its owner rotates it to get a new
   password. Logins issued before this change reached whole schemas; the new ones follow their owner's table grants.
5. PgBouncer's `userlist.txt` and `hba.conf` are rewritten from what PostgreSQL holds now (no credential is active) and clients are disconnected.
6. Any other role that still holds a password is reported by name; with `lock_unmanaged` its password is removed and its sessions end (its owner then needs a new one).

A remote worker server only gets steps 1, 2 and 6: the application runs no PgBouncer, PostgREST or credentials there.
"""
import fcntl
import logging
import secrets
import threading
from contextlib import contextmanager
from typing import Any, Iterator

import psycopg
from psycopg import sql

from app import diagnostics, workers
from app.engines import EngineError, pg_sandbox, postgres_engine
from app.engines.scram import scram_verifier
from app.lakebase import credentials, dataapi, instances, pooler, store
from app.lakebase import sql as lbsql
from app.lakebase.errors import LakebaseError, Unavailable

log = logging.getLogger("uvicorn.error")

GENERATION = 1
STATE_KEY = "secret_rotation"
LOCK_FILE = "secret-rotation.lock"
PASSWORD_BYTES = 32
_busy: set[str] = set()
_busy_lock = threading.Lock()


def state(inst: instances.Instance) -> dict[str, Any]:
    """{generation, rotated_at, summary} of the last completed rotation, or {} when none ran."""
    return store.kv_get(inst.id, STATE_KEY, {})


def is_current(inst: instances.Instance) -> bool:
    return state(inst).get("generation") == GENERATION


def mark_current(inst: instances.Instance, note: str) -> None:
    """Record that this instance holds no secret from before the sandbox role (a clone made after it, whose passwords are new)."""
    store.kv_set(inst.id, STATE_KEY, {"generation": GENERATION, "rotated_at": store.now(), "summary": {"note": note}})


@contextmanager
def _exclusive(inst: instances.Instance) -> Iterator[None]:
    """One rotation at a time per instance, across threads and processes (the application and the command line)."""
    with open(instances.work_dir(inst) / LOCK_FILE, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _prepare_sandbox(inst: instances.Instance) -> dict[str, int] | None:
    try:
        return inst.engine.ensure_sandbox(force=True)
    except EngineError as e:
        raise Unavailable(str(e), code="sandbox_failed") from e


def _alter_admin(inst: instances.Instance, admin: dict[str, Any], new: str) -> str:
    """Give the platform role `new`. "resumed" when the role already held it (an earlier run stopped before saving), else "rotated"."""
    engine = inst.engine
    try:
        with engine._connect(admin, timeout=10) as conn:
            conn.execute("set log_min_error_statement = 'panic'")  # the statement carries the verifier
            conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(admin["user"]), sql.Literal(scram_verifier(new))))
    except (psycopg.OperationalError, EngineError) as e:
        if not pg_sandbox.is_auth_failure(e):
            raise
        with engine._connect({**admin, "password": new}, timeout=10) as conn:  # an earlier run changed the role and stopped before saving: the pending password works
            conn.execute("select 1")
        return "resumed"
    return "rotated"


def _rotate_admin(inst: instances.Instance) -> str:
    engine = inst.engine
    new = engine.pending_admin_password() or secrets.token_urlsafe(PASSWORD_BYTES)
    engine.stage_admin_password(new)
    try:
        outcome = _alter_admin(inst, engine._admin_settings(), new)
    except (psycopg.Error, EngineError) as e:
        raise Unavailable(f"The password of the platform role could not be replaced: {str(e).strip()}", code="rotation_failed") from e
    engine.commit_admin_password(new)
    return outcome


def _roles_with_password(inst: instances.Instance) -> list[str]:
    return [r["rolname"] for r in lbsql.query(inst, "select rolname from pg_authid where rolpassword is not null order by 1")]


def _rotate_authenticator(inst: instances.Instance) -> str:
    """The Data API's login role and JWT secret. "absent" when the Data API was never set up on this instance."""
    if not lbsql.query(inst, "select 1 from pg_roles where rolname = %s", (dataapi.AUTHENTICATOR,)):
        return "absent"
    cfg = dataapi.settings(inst)
    restarted = False
    try:
        dataapi.rotate_secrets(inst, cfg["secret_version"])
        restarted = cfg["enabled"]
    except LakebaseError as e:
        log.warning("Managed PostgreSQL: the Data API of %s did not restart with its new secrets: %s", inst.id, e.message)
    if not restarted:  # off (or not restartable now): PostgREST's own provisioning sets the vault password again on its next start
        lbsql.execute(inst, sql.SQL("ALTER ROLE {} NOLOGIN PASSWORD NULL").format(sql.Identifier(dataapi.AUTHENTICATOR)).as_string())
    return "rotated" if restarted else "rotated_stopped"


def _sync_pooler(inst: instances.Instance) -> str:
    if not pooler.is_running(inst):
        return "not_running"
    try:
        pooler.sync(inst)
    except (LakebaseError, psycopg.Error) as e:
        log.warning("Managed PostgreSQL: the pooler of %s did not follow the rotation (%s); its maintenance pass repeats it", inst.id, e)
        return "pending_maintenance"
    return "synced"


def _unmanaged(inst: instances.Instance) -> list[str]:
    admin = lbsql.admin_config(inst)["user"]
    sandbox = inst.engine._sandbox_login(inst.engine._admin_settings())
    known = {admin, dataapi.AUTHENTICATOR, *([sandbox[0]] if sandbox else [])}
    return [r for r in _roles_with_password(inst) if r not in known]


def _lock_roles(inst: instances.Instance, roles: list[str]) -> None:
    for role in roles:
        lbsql.execute(inst, sql.SQL("ALTER ROLE {} PASSWORD NULL").format(sql.Identifier(role)).as_string())
        credentials.terminate_sessions(inst, role)


def rotate_exposed_secrets(inst: instances.Instance, *, force: bool = False, lock_unmanaged: bool = False) -> dict[str, Any]:
    """Run the rotation described in the module text for `inst`. Without `force` an instance that already had this generation's rotation is left alone
    (`rotated: false`); with `lock_unmanaged` that call still removes the password of every role the application does not manage, and nothing else. Safe to
    repeat after a failure: every step is repeatable and the marker is written last. Raises LakebaseError with the reason."""
    with _exclusive(inst):
        done = state(inst)
        if done.get("generation") == GENERATION and not force:
            summary = done.get("summary", {})
            if lock_unmanaged:
                lbsql.require_running(inst)
                roles = _unmanaged(inst)
                _lock_roles(inst, roles)
                summary = {**summary, "unmanaged_roles": roles, "unmanaged_locked": bool(roles)}
                store.kv_set(inst.id, STATE_KEY, {**done, "summary": summary})
            return {"rotated": False, "rotated_at": done.get("rotated_at"), **summary}
        lbsql.require_running(inst)
        with_password = _roles_with_password(inst)
        out: dict[str, Any] = {"sandbox": _prepare_sandbox(inst), "roles_with_password_before": with_password}
        out["admin_password"] = _rotate_admin(inst)
        if inst.managed:
            out["data_api"] = _rotate_authenticator(inst)
            out["credentials_locked"] = credentials.expire_all(inst)
            out["pooler"] = _sync_pooler(inst)
        out["unmanaged_roles"] = _unmanaged(inst)
        out["unmanaged_locked"] = bool(lock_unmanaged and out["unmanaged_roles"])
        if out["unmanaged_locked"]:
            _lock_roles(inst, out["unmanaged_roles"])
        store.kv_set(inst.id, STATE_KEY, {"generation": GENERATION, "rotated_at": store.now(), "summary": out})
        return {"rotated": True, **out}


def ensure_current(inst: instances.Instance) -> dict[str, Any] | None:
    """The automatic run: rotate when this instance has not had this generation's rotation yet, else only make sure the sandbox role is prepared. None when
    nothing was rotated."""
    if is_current(inst):
        inst.engine.ensure_sandbox()
        return None
    return rotate_exposed_secrets(inst)


def _guarded(inst: instances.Instance) -> None:
    with _busy_lock:
        if inst.id in _busy:
            return
        _busy.add(inst.id)
    try:
        ensure_current(inst)
    except (LakebaseError, EngineError, psycopg.Error) as e:
        diagnostics.capture("background", e, source="lakebase.rotation", group=f"instance:{inst.id}", context={"instance": inst.id})
        log.warning("Managed PostgreSQL: secrets of %s were not rotated: %s", inst.id, getattr(e, "message", e))
    finally:
        with _busy_lock:
            _busy.discard(inst.id)


def _after_start(engine: postgres_engine.PostgresEngine) -> None:
    """A managed cluster of this process came up: rotate its exposed secrets unless a restore is still building it. A cluster this process created holds none."""
    from app.lakebase import restore  # local: the restore module imports this one

    try:
        inst = instances.get(engine.name)
    except LakebaseError:
        return
    if inst.kind == "remote" or not inst.managed or (inst.kind == "clone" and restore.restoring(inst.id)):
        return
    if engine.created_here and not is_current(inst):
        mark_current(inst, "created by a version that runs SQL as its own role")
    _guarded(inst)


def _on_startup() -> None:
    """Application start: every managed instance that is running now gets its rotation (and the sandbox role) without delaying the start."""
    if not workers.is_primary():
        return
    for inst in instances.list_all():
        if inst.kind == "remote" or not inst.managed or inst.engine.health()["status"] != "ready":
            continue
        threading.Thread(target=_guarded, args=(inst,), name=f"lakebase-rotation-{inst.id}", daemon=True).start()


postgres_engine.on_ready(_after_start)
instances.on_startup(_on_startup)
