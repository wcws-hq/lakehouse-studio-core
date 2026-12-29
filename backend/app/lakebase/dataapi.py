# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Data API of an instance: one PostgREST process per managed instance, its settings, its database roles and the grants that expose tables.

What runs. PostgREST listens on `inst.ports.rest` (127.0.0.1 only). It connects as the role `lbapi_authenticator` (LOGIN, NOINHERIT, no rights of its own) and
switches to the role named in the `role` claim of each request's JWT. The only caller is the workspace proxy (`restproxy.py`), which signs a 60 second HS256
token per request. Two secrets exist: the JWT secret and the authenticator's password. Both live in the vault (`store.secret_*`) and reach the process through
its environment (`PGRST_JWT_SECRET`, `PGRST_DB_URI`); the config file written under `work_dir(inst, "postgrest")` holds no secret.

Roles (all start with `lbapi_`, so they never collide with the application's own roles; none is a superuser, none can create roles or bypass row-level security):

    lbapi_authenticator   LOGIN NOINHERIT; member of every mapped role below (that membership is what lets PostgREST switch to them)
    lbapi_anon            NOLOGIN, no privileges. Used for requests without a token only when "allow anonymous" is on (default off)
    lbapi_<slug>          one per workspace role (mode `role`, the default); `slug` is the lower-cased role name with other characters turned into `_`
    lbapi_u_<12 hex>      one per person (mode `user`); a member of the `lbapi_<slug>` roles of that person's workspace roles

Which Postgres role a request runs as (`map_principal`, decided in this order):
    1. Workspace roles of the person that apply in this workspace (groups included).
    2. They are ranked by how many permissions the role holds (most first), ties by name. The first is the person's primary role.
    3. Mode `role`: the request runs as `lbapi_<slug of the primary role>`. Mode `user`: as the person's own role, which inherits the privileges of all their
       workspace roles' Postgres roles.
    A person with no workspace role is refused. An administrator is just the `lbapi_admin` role: nobody maps to the admin role of the instance.
Two workspace role names that produce the same slug, a name equal to a reserved word (`anon`, `authenticator`) or one that starts with `u_` get a short hash
appended so the Postgres role is unique.

Grants. `set_object_grants` makes the privileges of one table, view or function exactly the list given (USAGE on its schema and on the sequences its columns
use are added and removed with it). What the interface set is recorded in the store (`dataapi_objects`); the objects list always reads the live catalogue
and flags a difference.

Process supervision. The pid, the hash of the configuration it started with and its start time are in `postgrest.pid`. At start a process found there is adopted when it is
ours and was started with the same configuration, otherwise killed. A supervisor thread restarts a crashed process with growing waits (2 s doubling to 60 s)
while the Data API is enabled and the instance is running, and the log file is rotated at start and truncated in place when it grows past its limit.
"""
import hashlib
import json
import logging
import os
import re
import secrets
import signal
import subprocess
import tempfile
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import psycopg
from psycopg import sql

from app import diagnostics, workers
from app.auth import rbac
from app.lakebase import instances, rls, store, tools
from app.lakebase import sql as lbsql
from app.lakebase.errors import Conflict, LakebaseError, NotFound, Unavailable
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")

PREFIX = "lbapi_"
AUTHENTICATOR = f"{PREFIX}authenticator"
ANON = f"{PREFIX}anon"
USER_PREFIX = f"{PREFIX}u_"
HELPER_SCHEMA = rls.HELPER_SCHEMA
EMPTY_SCHEMA = f"{HELPER_SCHEMA}_none"  # PostgREST must serve at least one schema; with none exposed it serves this empty one
RESERVED_SLUGS = frozenset({"anon", "authenticator"})
MAX_ROLE_NAME = 63
SLUG_MAX = 40
HASH_LENGTH = 6
USER_HASH_LENGTH = 12

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
SYSTEM_SCHEMA = re.compile(r"^(pg_|information_schema$|lakebase_api|lakebase_guard$|lakebase_tokenizer$)")
MAX_EXPOSED_SCHEMAS = 20
MAX_ROWS_DEFAULT = 1000
MAX_ROWS_LIMIT = 100_000
ROLE_MAPPING_MODES = ("role", "user")
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE")
FUNCTION_PRIVILEGES = ("EXECUTE",)
SEQUENCE_PRIVILEGES = ("USAGE", "SELECT")
KINDS = ("table", "view", "function")
OBJECT_PAGE_MAX = 200
MAX_GRANT_ROLES = 100

SETTINGS_KEY = "dataapi"
SECRET_JWT = "dataapi.jwt_secret"
SECRET_PASSWORD = "dataapi.authenticator_password"
SECRET_BYTES = 48  # token_urlsafe(48) is 64 characters from 48 random bytes
DEFAULTS: dict[str, Any] = {"enabled": False, "database": None, "exposed_schemas": [], "role_mapping": "role", "max_rows": MAX_ROWS_DEFAULT, "allow_anon": False,
                            "secret_version": 1, "secret_rotated_at": None}

DB_POOL_SIZE = 10
DB_POOL_ACQUIRE_SECONDS = 10
LOG_LEVEL = "warn"
READY_TIMEOUT_SECONDS = 25.0
READY_POLL_SECONDS = 0.2
PROBE_TIMEOUT_SECONDS = 2.0
STOP_TIMEOUT_SECONDS = 10.0
PS_TIMEOUT_SECONDS = 5
SUPERVISE_INTERVAL_SECONDS = 3.0
BACKOFF_START_SECONDS = 2.0
BACKOFF_MAX_SECONDS = 60.0
STABLE_SECONDS = 30.0
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_TAIL_MAX_LINES = 500
LOG_TAIL_MAX_BYTES = 256 * 1024
UP_CACHE_SECONDS = 1.0
ENSURE_TTL_SECONDS = 10.0
ENV_PASSTHROUGH = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TZ")

SCHEMA = """
create table if not exists dataapi_objects (
    instance text not null, database text not null, schema_name text not null, object_name text not null, kind text not null,
    enabled integer not null, grants text not null, updated_at text not null, updated_by text not null,
    primary key (instance, database, schema_name, object_name, kind));
"""


# ----------------------------------------------------------------------------------------------------------------------------- settings

def settings(inst: instances.Instance) -> dict[str, Any]:
    return {**DEFAULTS, **(store.kv_get(inst.id, SETTINGS_KEY) or {})}


def _save(inst: instances.Instance, value: dict[str, Any]) -> None:
    store.kv_set(inst.id, SETTINGS_KEY, value)


def served_database(inst: instances.Instance, cfg: dict[str, Any] | None = None) -> str:
    """The database PostgREST serves (one per instance): the setting, else the instance's own database."""
    return (cfg or settings(inst))["database"] or lbsql.admin_config(inst)["database"]


def _secret(inst: instances.Instance, name: str) -> str:
    """The vault secret `name`, created (random, 48 bytes) when missing."""
    value = store.secret_get(inst.id, name)
    if value is None:
        store.secret_set(inst.id, name, secrets.token_urlsafe(SECRET_BYTES))
        value = store.secret_get(inst.id, name)
    assert value is not None
    return value


def jwt_secret(inst: instances.Instance) -> str:
    return _secret(inst, SECRET_JWT)


def jwt_audience(inst: instances.Instance) -> str:
    return f"lakebase-data-api:{inst.id}"


def _validate_patch(patch: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "exposed_schemas" in patch:
        names = patch["exposed_schemas"]
        if not isinstance(names, list) or len(names) > MAX_EXPOSED_SCHEMAS or len(set(names)) != len(names):
            raise LakebaseError(f"Choose at most {MAX_EXPOSED_SCHEMAS} different schemas.", code="invalid_schemas")
        for n in names:
            if not isinstance(n, str) or not IDENT.match(n) or SYSTEM_SCHEMA.match(n):
                raise LakebaseError(f"{n!r} cannot be exposed. System schemas and the schemas of the Data API itself are never served.", code="invalid_schemas")
        out["exposed_schemas"] = sorted(names)
    if "role_mapping" in patch:
        if patch["role_mapping"] not in ROLE_MAPPING_MODES:
            raise LakebaseError("The role mapping must be role or user.", code="invalid_mapping")
        out["role_mapping"] = patch["role_mapping"]
    if "max_rows" in patch:
        v = patch["max_rows"]
        if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= MAX_ROWS_LIMIT:
            raise LakebaseError(f"Maximum rows per response must be a whole number from 1 to {MAX_ROWS_LIMIT:,}.", code="invalid_max_rows")
        out["max_rows"] = v
    if "allow_anon" in patch:
        if not isinstance(patch["allow_anon"], bool):
            raise LakebaseError("Allow anonymous must be true or false.", code="invalid_anon")
        out["allow_anon"] = patch["allow_anon"]
    if "database" in patch:
        db = patch["database"]
        if db is not None and (not isinstance(db, str) or not db or len(db) > MAX_ROLE_NAME or "\x00" in db):
            raise LakebaseError("Choose one database of this instance.", code="invalid_database")
        out["database"] = db
    return out


def _check_schemas_exist(inst: instances.Instance, database: str, names: list[str]) -> None:
    if not names:
        return
    with lbsql.connect(inst, database) as conn:
        found = {r["nspname"] for r in conn.execute("select nspname from pg_namespace where nspname = any(%s)", (names,))}
    missing = [n for n in names if n not in found]
    if missing:
        raise NotFound(f"The schema {missing[0]} does not exist in the database {database}.", code="schema_not_found")


def _check_database_exists(inst: instances.Instance, database: str) -> None:
    with lbsql.connect(inst) as conn:
        if not conn.execute("select 1 from pg_database where datname=%s and not datistemplate", (database,)).fetchone():
            raise NotFound(f"The database {database} does not exist on this instance.", code="database_not_found")


# ---------------------------------------------------------------------------------------------------------------------- role mapping

def _hash(text: str, length: int) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:length]


def workspace_role_names() -> list[str]:
    return [r["name"] for r in settings_store.list_roles()]


def role_map(names: list[str] | None = None) -> dict[str, str]:
    """{workspace role name: Postgres role name} for every workspace role."""
    names = names if names is not None else workspace_role_names()
    slugs = {n: re.sub(r"[^a-z0-9]+", "_", n.lower()).strip("_")[:SLUG_MAX] or "role" for n in names}
    taken: dict[str, int] = {}
    for s in slugs.values():
        taken[s] = taken.get(s, 0) + 1
    out: dict[str, str] = {}
    for n, s in slugs.items():
        unique = taken[s] == 1 and s not in RESERVED_SLUGS and not s.startswith("u_")
        out[n] = f"{PREFIX}{s}" if unique else f"{PREFIX}{s}_{_hash(n, HASH_LENGTH)}"
    return out


def user_role_name(principal_id: str) -> str:
    return f"{USER_PREFIX}{_hash(principal_id, USER_HASH_LENGTH)}"


@dataclass(frozen=True)
class Mapped:
    pg_role: str  # the role the request runs as
    workspace_role: str  # the person's primary workspace role
    roles: tuple[str, ...]  # all their workspace roles, primary first
    role_roles: tuple[str, ...]  # the Postgres roles of `roles`, same order


def rank_roles(names: list[str]) -> list[str]:
    """Workspace role names, most privileged first: by number of permissions held, then by name."""
    held = {r["name"]: len(r["permissions"]) for r in settings_store.list_roles()}
    return sorted(set(names), key=lambda n: (-held.get(n, 0), n))


def map_principal(inst: instances.Instance, principal: dict[str, Any]) -> Mapped:
    mapping = role_map()
    names = rank_roles([r["name"] for r in rbac.roles_of(principal["id"]) if r["name"] in mapping])
    if not names:
        raise LakebaseError("Your account has no workspace role, so it has no access through the Data API. Ask an administrator for a role.", status=403, code="no_role")
    role_roles = tuple(mapping[n] for n in names)
    pg = role_roles[0] if settings(inst)["role_mapping"] == "role" else user_role_name(principal["id"])
    return Mapped(pg, names[0], tuple(names), role_roles)


# --------------------------------------------------------------------------------------------------------------------- database roles

def _role_row(conn: psycopg.Connection, name: str) -> dict[str, Any] | None:
    return conn.execute("select rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, rolreplication, rolcanlogin from pg_roles where rolname=%s", (name,)).fetchone()


def _ensure_role(conn: psycopg.Connection, name: str) -> None:
    """Create the NOLOGIN role `name` when missing; refuse a role that already exists with elevated rights (someone else's role with our prefix)."""
    row = _role_row(conn, name)
    if row is None:
        try:
            conn.execute(sql.SQL("create role {} nologin nosuperuser nocreatedb nocreaterole noreplication nobypassrls").format(sql.Identifier(name)))
            return
        except psycopg.errors.DuplicateObject:
            row = _role_row(conn, name)
    assert row is not None
    if row["rolsuper"] or row["rolcreaterole"] or row["rolcreatedb"] or row["rolbypassrls"] or row["rolreplication"]:
        raise Conflict(f"The database role {name} already exists with elevated rights, so the Data API will not use it. Drop or rename it.", code="role_conflict")


def _members(conn: psycopg.Connection, member: str) -> set[str]:
    return {r["rolname"] for r in conn.execute(
        "select r.rolname from pg_auth_members m join pg_roles r on r.oid=m.roleid join pg_roles g on g.oid=m.member where g.rolname=%s", (member,))}


def _grant_missing(conn: psycopg.Connection, roles: Any, member: str) -> None:
    """Grant `member` membership in every role of `roles` it is not yet a member of."""
    have = _members(conn, member)
    for role in sorted(set(roles) - have):
        conn.execute(sql.SQL("grant {} to {}").format(sql.Identifier(role), sql.Identifier(member)))


def _set_authenticator(conn: psycopg.Connection, inst: instances.Instance, login: bool) -> None:
    """Create or update the authenticator: LOGIN (or NOLOGIN while the Data API is disabled), NOINHERIT, password from the vault. The statement text carries the
    password, so the server is told not to log a failing statement for this session."""
    conn.execute("set log_min_error_statement = 'panic'")
    password = _secret(inst, SECRET_PASSWORD)
    verb = "alter" if _role_row(conn, AUTHENTICATOR) else "create"
    conn.execute(sql.SQL("{} role {} {} noinherit nosuperuser nocreatedb nocreaterole noreplication nobypassrls password {}").format(
        sql.SQL(verb), sql.Identifier(AUTHENTICATOR), sql.SQL("login" if login else "nologin"), sql.Literal(password)))


def provision(inst: instances.Instance, database: str, *, login: bool = True) -> None:
    """Idempotently create the authenticator, the anonymous role, one role per workspace role, the helper schema and the empty placeholder schema in `database`."""
    names = role_map()
    with lbsql.connect(inst, database) as conn:
        _set_authenticator(conn, inst, login)
        for role in (ANON, *names.values()):
            _ensure_role(conn, role)
        _grant_missing(conn, (ANON, *names.values()), AUTHENTICATOR)
        rls.install_helpers(conn)
        conn.execute(sql.SQL("create schema if not exists {}").format(sql.Identifier(EMPTY_SCHEMA)))
    _ensured.clear()


_ensured: dict[tuple[str, str, tuple[str, ...]], float] = {}
_ensure_lock = threading.Lock()


def ensure_mapped(inst: instances.Instance, mapped: Mapped) -> None:
    """Make sure the Postgres role of this request exists and can be switched to (cached for a few seconds). In mode `user` the person's role also holds
    exactly the memberships of their workspace roles."""
    key = (inst.id, mapped.pg_role, mapped.role_roles)
    with _ensure_lock:
        if time.monotonic() - _ensured.get(key, -ENSURE_TTL_SECONDS) < ENSURE_TTL_SECONDS:
            return
    with lbsql.connect(inst, served_database(inst)) as conn:
        for role in mapped.role_roles:
            _ensure_role(conn, role)
        _grant_missing(conn, mapped.role_roles, AUTHENTICATOR)
        if mapped.pg_role.startswith(USER_PREFIX):
            _ensure_role(conn, mapped.pg_role)
            _grant_missing(conn, [mapped.pg_role], AUTHENTICATOR)
            have = {r for r in _members(conn, mapped.pg_role) if r.startswith(PREFIX)}
            for role in have - set(mapped.role_roles):
                conn.execute(sql.SQL("revoke {} from {}").format(sql.Identifier(role), sql.Identifier(mapped.pg_role)))
            _grant_missing(conn, mapped.role_roles, mapped.pg_role)
    with _ensure_lock:
        _ensured[key] = time.monotonic()


def grantable_roles(inst: instances.Instance) -> list[dict[str, str]]:
    """The roles an object can be granted to: one per workspace role, plus `anon` while anonymous access is on."""
    out = [{"name": n, "pg_role": pg} for n, pg in sorted(role_map().items())]
    if settings(inst)["allow_anon"]:
        out.append({"name": "anonymous", "pg_role": ANON})
    return out


# ------------------------------------------------------------------------------------------------------------------------------ files

def _dir(inst: instances.Instance) -> Path:
    return instances.work_dir(inst, "postgrest")


def config_path(inst: instances.Instance) -> Path:
    return _dir(inst) / "postgrest.conf"


def pid_path(inst: instances.Instance) -> Path:
    return _dir(inst) / "postgrest.pid"


def log_path(inst: instances.Instance) -> Path:
    return _dir(inst) / "postgrest.log"


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def render_config(inst: instances.Instance, cfg: dict[str, Any]) -> str:
    """The PostgREST config file. No secrets: the JWT secret and the database URI (with the authenticator's password) come through the environment."""
    schemas = cfg["exposed_schemas"] or [EMPTY_SCHEMA]
    lines = [f'db-schemas = "{",".join(schemas)}"', f"db-max-rows = {cfg['max_rows']}", f"db-pool = {DB_POOL_SIZE}", f"db-pool-acquisition-timeout = {DB_POOL_ACQUIRE_SECONDS}",
             'server-host = "127.0.0.1"', f"server-port = {inst.ports.rest}", f'jwt-aud = "{jwt_audience(inst)}"', f'log-level = "{LOG_LEVEL}"']
    if cfg["allow_anon"]:
        lines.append(f'db-anon-role = "{ANON}"')
    return "\n".join(lines) + "\n"


def _fingerprint(inst: instances.Instance, cfg: dict[str, Any], text: str) -> str:
    """What a running process was started with: the file, the secret version and the database port (secrets change the version, never appear here)."""
    return _hash(f"{text}|{cfg['secret_version']}|{inst.ports.postgres}|{served_database(inst, cfg)}", 32)


def _environment(inst: instances.Instance, cfg: dict[str, Any]) -> dict[str, str]:
    env = {k: os.environ[k] for k in ENV_PASSTHROUGH if k in os.environ}
    uri = f"postgres://{AUTHENTICATOR}:{quote(_secret(inst, SECRET_PASSWORD), safe='')}@127.0.0.1:{inst.ports.postgres}/{quote(served_database(inst, cfg), safe='')}"
    env.update(PGRST_DB_URI=uri, PGRST_JWT_SECRET=jwt_secret(inst))
    return env


def _rotate_log(inst: instances.Instance) -> None:
    path = log_path(inst)
    if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
        os.replace(path, path.with_suffix(".log.1"))


def tail_log(inst: instances.Instance, lines: int) -> list[str]:
    """The last `lines` (at most LOG_TAIL_MAX_LINES) lines of the process log."""
    path = log_path(inst)
    if not path.exists():
        return []
    with path.open("rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - LOG_TAIL_MAX_BYTES))
        data = f.read()
    return data.decode("utf-8", "replace").splitlines()[-min(lines, LOG_TAIL_MAX_LINES):]


# ----------------------------------------------------------------------------------------------------------------------------- process

@dataclass
class _Proc:
    pid: int
    popen: subprocess.Popen | None
    started: float
    fingerprint: str


@dataclass
class _Watch:
    failures: int = 0
    next_attempt: float = 0.0
    last_error: str | None = None


_procs: dict[str, _Proc] = {}
_watch: dict[str, _Watch] = {}
_locks: dict[str, threading.RLock] = {}
_registry_lock = threading.Lock()
_up: dict[str, tuple[float, bool]] = {}
_stopping = threading.Event()
_supervisor: threading.Thread | None = None


def _lock(inst_id: str) -> threading.RLock:
    with _registry_lock:
        return _locks.setdefault(inst_id, threading.RLock())


def instance_up(inst: instances.Instance) -> bool:
    """Whether the PostgreSQL server of the instance accepts connections (cached for a second: the proxy asks on every request)."""
    at, value = _up.get(inst.id, (0.0, False))
    if time.monotonic() - at < UP_CACHE_SECONDS:
        return value
    value = inst.engine.health()["status"] == "ready"
    _up[inst.id] = (time.monotonic(), value)
    return value


def _command_of(pid: int) -> str:
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=PS_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip()


def _is_ours(inst: instances.Instance, pid: int) -> bool:
    cmd = _command_of(pid)
    return "postgrest" in cmd and str(config_path(inst)) in cmd


def _alive(p: _Proc) -> bool:
    if p.popen is not None:
        return p.popen.poll() is None
    try:
        os.kill(p.pid, 0)
    except OSError:
        return False
    return True


def probe(inst: instances.Instance) -> bool:
    """PostgREST answers HTTP. It listens only after it connected to the database and loaded its schema cache, so any answer means it is ready."""
    try:
        r = httpx.get(f"http://127.0.0.1:{inst.ports.rest}/", timeout=PROBE_TIMEOUT_SECONDS)
    except httpx.HTTPError:
        return False
    return r.headers.get("server", "").startswith("postgrest")


def _terminate(pid: int, popen: subprocess.Popen | None) -> None:
    """SIGTERM, wait, SIGKILL."""
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if popen is not None:
            if popen.poll() is not None:
                return
        else:
            try:
                os.kill(pid, 0)
            except OSError:
                return
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        return
    if popen is not None:
        popen.wait(timeout=STOP_TIMEOUT_SECONDS)


def _stop_locked(inst: instances.Instance) -> bool:
    """Stop the process we know of, or a stale one named in the pid file. True when something was stopped."""
    stopped = False
    proc = _procs.pop(inst.id, None)
    if proc is not None and _alive(proc):
        _terminate(proc.pid, proc.popen)
        stopped = True
    elif proc is not None and proc.popen is not None:
        proc.popen.wait()
    pf = pid_path(inst)
    if pf.exists():
        try:
            pid = int(json.loads(pf.read_text())["pid"])
        except (OSError, ValueError, KeyError):
            pid = 0
        if pid and (proc is None or pid != proc.pid) and _is_ours(inst, pid):
            _terminate(pid, None)
            stopped = True
        pf.unlink(missing_ok=True)
    return stopped


def _adopt(inst: instances.Instance, fingerprint: str) -> bool:
    """Take over a process of an earlier run of the application when it is ours, answers and was started with the same configuration."""
    pf = pid_path(inst)
    if not pf.exists():
        return False
    try:
        rec = json.loads(pf.read_text())
        pid = int(rec["pid"])
    except (OSError, ValueError, KeyError):
        pf.unlink(missing_ok=True)
        return False
    if not _is_ours(inst, pid):
        pf.unlink(missing_ok=True)
        return False
    if rec.get("fingerprint") == fingerprint and probe(inst):
        _procs[inst.id] = _Proc(pid, None, float(rec.get("started", time.time())), fingerprint)
        return True
    _terminate(pid, None)
    pf.unlink(missing_ok=True)
    return False


def _require_tool() -> str:
    path = tools.find("postgrest")
    if not path:
        raise Unavailable(tools.missing_message("postgrest"), code="missing_binary")
    return path


def _start_locked(inst: instances.Instance) -> bool:
    """Provision, write the config and start (or adopt) the process. True when a new process was started. Raises Unavailable with the reason."""
    workers.require_primary("PostgREST")
    binary = _require_tool()
    lbsql.require_running(inst)
    cfg = settings(inst)
    database = served_database(inst, cfg)
    provision(inst, database)
    text = render_config(inst, cfg)
    _atomic_write(config_path(inst), text)
    fp = _fingerprint(inst, cfg, text)
    existing = _procs.get(inst.id)
    if existing is not None and _alive(existing) and existing.fingerprint == fp and probe(inst):
        return False
    if existing is not None:
        _stop_locked(inst)
    if _adopt(inst, fp):
        return False
    _rotate_log(inst)
    with log_path(inst).open("ab") as out:
        popen = subprocess.Popen([binary, str(config_path(inst))], env=_environment(inst, cfg), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                 start_new_session=True)
    started = time.time()
    _procs[inst.id] = _Proc(popen.pid, popen, started, fp)
    _atomic_write(pid_path(inst), json.dumps({"pid": popen.pid, "fingerprint": fp, "started": started}))
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if popen.poll() is not None:
            _procs.pop(inst.id, None)
            pid_path(inst).unlink(missing_ok=True)
            raise Unavailable("PostgREST stopped right after it started. " + _log_hint(inst), code="start_failed")
        if probe(inst):
            _watch.pop(inst.id, None)
            return True
        time.sleep(READY_POLL_SECONDS)
    _stop_locked(inst)
    raise Unavailable(f"PostgREST did not answer within {int(READY_TIMEOUT_SECONDS)} seconds. " + _log_hint(inst), code="start_timeout")


def _log_hint(inst: instances.Instance) -> str:
    last = [line for line in tail_log(inst, 5) if line.strip()]
    return ("Last log lines: " + " | ".join(last)) if last else "The log is empty."


def reload_schema(inst: instances.Instance) -> bool:
    """Ask the running process to re-read the database's tables and privileges (SIGUSR1). False when it is not running."""
    proc = _procs.get(inst.id)
    if proc is None or not _alive(proc):
        return False
    try:
        os.kill(proc.pid, signal.SIGUSR1)
    except OSError:
        return False
    return True


def enable(inst: instances.Instance) -> dict[str, Any]:
    """Turn the Data API on: provision roles and helpers, start PostgREST and remember that it is enabled. Calling it again changes nothing."""
    instances.require_managed(inst, "The Data API")
    with _lock(inst.id):
        was = settings(inst)["enabled"]
        started = _start_locked(inst)
        cfg = settings(inst)
        if not cfg["enabled"]:
            _save(inst, {**cfg, "enabled": True})
        ensure_supervisor()
        return {"changed": started or not was}


def disable(inst: instances.Instance) -> dict[str, Any]:
    """Stop PostgREST, forget that it is enabled and block the authenticator from logging in. Calling it again changes nothing."""
    instances.require_managed(inst, "The Data API")
    with _lock(inst.id):
        cfg = settings(inst)
        was = cfg["enabled"]
        if was:
            _save(inst, {**cfg, "enabled": False})
        stopped = _stop_locked(inst)
        if instance_up(inst):
            try:
                with lbsql.connect(inst, served_database(inst, cfg)) as conn:
                    if _role_row(conn, AUTHENTICATOR):
                        conn.execute(sql.SQL("alter role {} nologin").format(sql.Identifier(AUTHENTICATOR)))
            except LakebaseError:
                log.exception("Managed PostgreSQL Data API: could not block the authenticator of %s", inst.id)
        return {"changed": was or stopped}


def restart(inst: instances.Instance) -> dict[str, Any]:
    instances.require_managed(inst, "The Data API")
    with _lock(inst.id):
        if not settings(inst)["enabled"]:
            raise Conflict("The Data API is not enabled. Enable it first.", code="not_enabled")
        _stop_locked(inst)
        _start_locked(inst)
        return {"restarted": True}


def resync(inst: instances.Instance) -> dict[str, Any]:
    """Make PostgreSQL agree with the Data API settings after it went back in time (a restore in place brings the roles, helpers and grants of the backup).
    Enabled: the process is stopped (its connections died with the server), roles, helpers and the authenticator's vault password are provisioned again, the
    object grants recorded on the Objects tab are re-applied to the objects that still exist, and the process starts again (the supervisor retries when it
    cannot). Disabled: the authenticator is blocked again. Safe to repeat."""
    instances.require_managed(inst, "The Data API")
    with _lock(inst.id):
        cfg = settings(inst)
        database = served_database(inst, cfg)
        if not cfg["enabled"]:
            with lbsql.connect(inst, database) as conn:
                if _role_row(conn, AUTHENTICATOR):
                    conn.execute(sql.SQL("alter role {} nologin").format(sql.Identifier(AUTHENTICATOR)))
            return {"enabled": False, "objects": 0}
        _stop_locked(inst)
        provision(inst, database)
        with closing(store.connect(SCHEMA)) as c:
            recorded = c.execute("select database, schema_name, object_name, kind, enabled, grants from dataapi_objects where instance=?", (inst.id,)).fetchall()
        applied = 0
        for r in recorded:
            name, signature = r["object_name"], ""
            if r["kind"] == "function":
                name, _, signature = r["object_name"][:-1].partition("(")
            try:
                set_object_grants(inst, r["database"], r["schema_name"], r["kind"], name, signature, bool(r["enabled"]), json.loads(r["grants"]), True, "system")
                applied += 1
            except NotFound:
                continue  # the object is not in the restored data
            except LakebaseError as e:
                log.warning("Managed PostgreSQL Data API: grants of %s.%s on %s were not re-applied after a restore: %s", r["schema_name"], r["object_name"], inst.id, e.message)
        try:
            _start_locked(inst)
        except LakebaseError as e:
            log.warning("Managed PostgreSQL Data API: %s did not start after a restore, the supervisor retries: %s", inst.id, e.message)
        return {"enabled": True, "objects": applied}


def apply_settings(inst: instances.Instance, patch: dict[str, Any]) -> dict[str, Any]:
    """Validate and store changed settings; the running process restarts when its configuration changed. No change, no restart."""
    instances.require_managed(inst, "The Data API")
    clean = _validate_patch(patch)
    with _lock(inst.id):
        cfg = settings(inst)
        merged = {**cfg, **clean}
        changed = {k: v for k, v in clean.items() if cfg[k] != v}
        if not changed:
            return {"changed": False, "restarted": False}
        database = served_database(inst, merged)
        if "database" in changed and merged["database"]:
            _check_database_exists(inst, merged["database"])
        if "exposed_schemas" in changed or "database" in changed:
            _check_schemas_exist(inst, database, merged["exposed_schemas"])
        _save(inst, merged)
        restarted = False
        needs_restart = merged["enabled"] and (render_config(inst, cfg) != render_config(inst, merged) or served_database(inst, cfg) != database)
        if needs_restart:
            try:
                _stop_locked(inst)
                _start_locked(inst)
            except LakebaseError:
                _save(inst, cfg)  # the new settings do not start: keep the old ones, and bring the process back with them
                _start_locked(inst)
                raise
            restarted = True
        return {"changed": True, "restarted": restarted, "fields": sorted(changed)}


def rotate_secrets(inst: instances.Instance, from_version: int) -> dict[str, Any]:
    """Replace the JWT secret and the authenticator's password and restart. Retry-safe: the caller names the version it saw; when the current one is newer the
    rotation already happened and nothing changes. Tokens signed with the old secret stop working at once."""
    instances.require_managed(inst, "The Data API")
    with _lock(inst.id):
        cfg = settings(inst)
        if cfg["secret_version"] != from_version:
            return {"rotated": False, "secret_version": cfg["secret_version"]}
        store.secret_set(inst.id, SECRET_JWT, secrets.token_urlsafe(SECRET_BYTES))
        store.secret_set(inst.id, SECRET_PASSWORD, secrets.token_urlsafe(SECRET_BYTES))
        merged = {**cfg, "secret_version": cfg["secret_version"] + 1, "secret_rotated_at": store.now()}
        _save(inst, merged)
        if merged["enabled"]:
            _stop_locked(inst)
            _start_locked(inst)  # provision() sets the new password on the role before the process connects with it
        return {"rotated": True, "secret_version": merged["secret_version"]}


# --------------------------------------------------------------------------------------------------------------------------- status

def tool_status() -> dict[str, Any]:
    return tools.status("postgrest")


def runtime(inst: instances.Instance) -> dict[str, Any]:
    """{state, detail, pid, started_at, restarts, last_error}: what the process is doing now."""
    cfg = settings(inst)
    watch = _watch.get(inst.id, _Watch())
    proc = _procs.get(inst.id)
    alive = proc is not None and _alive(proc)
    base = {"pid": proc.pid if alive and proc else None, "started_at": proc.started if alive and proc else None, "restarts": watch.failures, "last_error": watch.last_error}
    if not tools.find("postgrest"):
        return {**base, "state": "missing_binary", "detail": tools.missing_message("postgrest")}
    if not cfg["enabled"]:
        return {**base, "state": "disabled", "detail": "The Data API is off for this instance."}
    if alive:
        if probe(inst):
            return {**base, "state": "running", "detail": f"PostgREST is running on 127.0.0.1:{inst.ports.rest}."}
        return {**base, "state": "starting", "detail": "PostgREST is starting or cannot reach the database."}
    if not instance_up(inst):
        return {**base, "state": "waiting_database", "detail": "The instance is stopped. The Data API starts again when it is running."}
    if watch.last_error:
        return {**base, "state": "error", "detail": f"PostgREST is not running: {watch.last_error}"}
    return {**base, "state": "stopped", "detail": "PostgREST is not running. It will be started in a moment."}


def accepting(inst: instances.Instance) -> tuple[bool, str]:
    """(True, "") when the proxy may forward, else (False, the plain reason) for a 503."""
    cfg = settings(inst)
    if not cfg["enabled"]:
        return False, "The Data API is turned off for this instance. An administrator can enable it on the Data API tab."
    proc = _procs.get(inst.id)
    if proc is None or not _alive(proc):
        return False, "The Data API process is not running right now. It restarts on its own; try again in a few seconds."
    if not instance_up(inst):
        return False, f"{inst.label} is stopped. Start it to use the Data API."
    return True, ""


def status(inst: instances.Instance) -> dict[str, Any]:
    cfg = settings(inst)
    rt = runtime(inst)
    return {"instance": inst.id, "enabled": cfg["enabled"], **rt, "tool": tool_status(), "port": inst.ports.rest, "database": served_database(inst, cfg),
            "settings": {"exposed_schemas": cfg["exposed_schemas"], "role_mapping": cfg["role_mapping"], "max_rows": cfg["max_rows"], "allow_anon": cfg["allow_anon"]},
            "secret_version": cfg["secret_version"], "secret_rotated_at": cfg["secret_rotated_at"], "authenticator": AUTHENTICATOR, "audience": jwt_audience(inst),
            "base_path": f"/api/lakebase/{quote(inst.id, safe='')}/rest"}


# ---------------------------------------------------------------------------------------------------------------------------- objects

def _check_object_schema(schema: str) -> None:
    if not IDENT.match(schema) or SYSTEM_SCHEMA.match(schema):
        raise LakebaseError("System schemas and the schemas of the Data API itself cannot be exposed.", code="invalid_schema")


_OBJECTS = """
with objs as (
    select c.oid, case when c.relkind in ('v', 'm') then 'view' else 'table' end as kind, c.relname as name, '' as args, c.relrowsecurity as rls,
           c.relforcerowsecurity as rls_forced, (select count(*) from pg_policy p where p.polrelid = c.oid) as policies,
           coalesce(c.reloptions::text ~ 'security_invoker=(true|on|1)', false) as security_invoker, c.relkind::text as relkind,
           pg_get_userbyid(c.relowner) as owner
      from pg_class c where c.relnamespace = %(ns)s::regnamespace and c.relkind in ('r', 'p', 'v', 'm', 'f')
    union all
    select p.oid, 'function', p.proname, pg_get_function_identity_arguments(p.oid), false, false, 0, false, 'f', pg_get_userbyid(p.proowner)
      from pg_proc p where p.pronamespace = %(ns)s::regnamespace and p.prokind = 'f' and p.prorettype <> 'trigger'::regtype
       and not exists (select 1 from pg_depend d where d.objid = p.oid and d.deptype = 'e')
)
select * from (select *, count(*) over () as total from objs
                 where (%(kind)s::text is null or kind = %(kind)s) and (%(q)s::text is null or name ilike %(q)s)) o
 where (%(after_kind)s::text is null or (kind, name, args) > (%(after_kind)s::text, %(after_name)s::name, %(after_args)s::text))
 order by kind, name, args limit %(limit)s offset %(offset)s
"""

_ACL = """
select o.oid::text as oid, coalesce(r.rolname, 'PUBLIC') as grantee, a.privilege_type as privilege
  from unnest(%(oids)s::oid[]) as o(oid)
  join lateral (
      select coalesce(c.relacl, acldefault('r', c.relowner)) as acl from pg_class c where c.oid = o.oid
      union all
      select coalesce(p.proacl, acldefault('f', p.proowner)) from pg_proc p where p.oid = o.oid) x on true
  cross join lateral aclexplode(x.acl) a
  left join pg_roles r on r.oid = a.grantee
 where a.grantee = 0 or r.rolname like 'lbapi\\_%%'
"""


def _recorded(inst: instances.Instance, database: str, schema: str) -> dict[tuple[str, str], dict[str, Any]]:
    with closing(store.connect(SCHEMA)) as c:
        rows = c.execute("select object_name, kind, enabled, grants from dataapi_objects where instance=? and database=? and schema_name=?", (inst.id, database, schema)).fetchall()
    return {(r["kind"], r["object_name"]): {"enabled": bool(r["enabled"]), "grants": json.loads(r["grants"])} for r in rows}


def _object_key(kind: str, name: str, args: str) -> str:
    return f"{name}({args})" if kind == "function" else name


def list_objects(inst: instances.Instance, database: str, schema: str, kind: str | None, q: str | None, limit: int, offset: int, after: list[Any] | None = None) -> dict[str, Any]:
    """One page of the tables, views and functions of `schema` with their live exposure and row-level security state. `after` is the [kind, name, signature] of the
    last object of the previous page (the order the list is in, unique within a schema): the page then starts strictly after it, and `total` still counts every match."""
    _check_object_schema(schema)
    cfg = settings(inst)
    like = f"%{q.replace(chr(92), chr(92) * 2).replace('%', chr(92) + '%').replace('_', chr(92) + '_')}%" if q else None
    with lbsql.connect(inst, database) as conn:
        if not conn.execute("select 1 from pg_namespace where nspname=%s", (schema,)).fetchone():
            raise NotFound(f"The schema {schema} does not exist in the database {database}.", code="schema_not_found")
        resume = after or [None, None, None]
        rows = conn.execute(_OBJECTS, {"ns": sql.Identifier(schema).as_string(conn), "kind": kind, "q": like, "limit": limit, "offset": offset,
                                       "after_kind": resume[0], "after_name": resume[1], "after_args": resume[2]}).fetchall()
        acl: dict[str, dict[str, set[str]]] = {}
        if rows:
            for a in conn.execute(_ACL, {"oids": [r["oid"] for r in rows]}):
                acl.setdefault(a["oid"], {}).setdefault(a["grantee"], set()).add(a["privilege"])
    recorded = _recorded(inst, database, schema)
    items = []
    for r in rows:
        key = _object_key(r["kind"], r["name"], r["args"])
        by_role = {g: sorted(p) for g, p in acl.get(str(r["oid"]), {}).items() if g != "PUBLIC"}
        public = sorted(acl.get(str(r["oid"]), {}).get("PUBLIC", set()) & set(FUNCTION_PRIVILEGES if r["kind"] == "function" else TABLE_PRIVILEGES))
        granted = bool(by_role) or bool(public)
        rec = recorded.get((r["kind"], key))
        warnings = []
        if r["kind"] == "table" and granted and not r["rls"]:
            warnings.append("Row-level security is off: every role with access sees every row and can change them.")
        if r["kind"] == "view" and granted and not r["security_invoker"]:
            warnings.append("This view runs with its owner's rights, so row-level security of the tables under it does not apply to callers.")
        if public:
            warnings.append("PostgreSQL grants this to every role (PUBLIC), including the Data API roles. Turning it off here needs you to confirm revoking from PUBLIC.")
        items.append({"schema": schema, "name": r["name"], "signature": r["args"], "kind": r["kind"], "grants": by_role, "public": public, "granted": granted,
                      "schema_exposed": schema in cfg["exposed_schemas"], "rls": r["rls"], "rls_forced": r["rls_forced"], "policies": r["policies"], "warnings": warnings,
                      "recorded": rec is not None, "drift": rec is not None and (rec["grants"] != {g: p for g, p in by_role.items()} if rec["enabled"] else granted)})
    return {"database": database, "schema": schema, "items": items, "total": rows[0]["total"] if rows else 0, "limit": limit, "offset": offset}


def _pg_roles_of(inst: instances.Instance, wanted: list[str]) -> set[str]:
    allowed = {g["pg_role"] for g in grantable_roles(inst)}
    unknown = [r for r in wanted if r not in allowed]
    if unknown:
        raise LakebaseError(f"{unknown[0]} is not a role the Data API can grant to. Use the roles listed on this page.", code="unknown_role")
    return allowed


def _resolve(conn: psycopg.Connection, schema: str, kind: str, name: str, signature: str) -> tuple[int, str]:
    """(oid, SQL text of the object's name, quoted) of an existing table, view or function; NotFound otherwise."""
    if kind == "function":
        row = conn.execute("select to_regprocedure(%s)::oid as oid, to_regprocedure(%s)::text as text",
                           (f"{sql.Identifier(schema).as_string(conn)}.{sql.Identifier(name).as_string(conn)}({signature})",) * 2).fetchone()
        if not row or row["oid"] is None:
            raise NotFound(f"The function {schema}.{name}({signature}) does not exist.", code="object_not_found")
        return row["oid"], row["text"]
    row = conn.execute("select c.oid, c.relkind from pg_class c where c.relnamespace = %s::regnamespace and c.relname = %s and c.relkind in ('r','p','v','m','f')",
                       (sql.Identifier(schema).as_string(conn), name)).fetchone()
    if not row:
        raise NotFound(f"The {kind} {schema}.{name} does not exist.", code="object_not_found")
    if (row["relkind"] in ("v", "m")) != (kind == "view"):
        raise LakebaseError(f"{schema}.{name} is not a {kind}.", code="wrong_kind")
    return row["oid"], f"{sql.Identifier(schema).as_string(conn)}.{sql.Identifier(name).as_string(conn)}"


def _sequences(conn: psycopg.Connection, table_oid: int) -> list[str]:
    """Quoted names of the sequences the table's columns own (serial and identity columns): inserting needs USAGE on them."""
    return [r["seq"] for r in conn.execute(
        "select d.objid::regclass::text as seq from pg_depend d join pg_class s on s.oid = d.objid and s.relkind = 'S' "
        "where d.refobjid = %s and d.classid = 'pg_class'::regclass and d.deptype in ('a', 'i')", (table_oid,))]


def _privilege_list(names: list[str] | tuple[str, ...]) -> sql.SQL:
    return sql.SQL(", ").join(sql.SQL(n) for n in names)  # only constants of this module reach here


def _schema_usage(conn: psycopg.Connection, schema: str, role: str) -> None:
    """Keep USAGE on `schema` for `role` exactly while it holds a privilege on something in it."""
    ns = sql.Identifier(schema).as_string(conn)
    holds = conn.execute(
        "select exists (select 1 from pg_class c cross join lateral aclexplode(c.relacl) a where c.relnamespace = %(ns)s::regnamespace and a.grantee = %(role)s::regrole) "
        "or exists (select 1 from pg_proc p cross join lateral aclexplode(p.proacl) a where p.pronamespace = %(ns)s::regnamespace and a.grantee = %(role)s::regrole) as holds",
        {"ns": ns, "role": sql.Identifier(role).as_string(conn)}).fetchone()
    verb = "grant usage on schema {} to {}" if holds and holds["holds"] else "revoke usage on schema {} from {}"
    conn.execute(sql.SQL(verb).format(sql.Identifier(schema), sql.Identifier(role)))


def set_object_grants(inst: instances.Instance, database: str, schema: str, kind: str, name: str, signature: str, enabled: bool,
                      grants: dict[str, list[str]], revoke_public: bool, actor: str) -> dict[str, Any]:
    """Make the privileges of the object exactly `grants` ({pg role: privileges}); with `enabled` False, none. One transaction; calling it again changes nothing."""
    _check_object_schema(schema)
    if kind not in KINDS:
        raise LakebaseError("The object kind must be table, view or function.", code="invalid_kind")
    allowed = _pg_roles_of(inst, list(grants))
    vocabulary = FUNCTION_PRIVILEGES if kind == "function" else TABLE_PRIVILEGES
    if enabled:
        if not grants or not all(grants.values()):
            raise LakebaseError("Choose at least one role and at least one privilege for each.", code="no_grants")
        for privileges in grants.values():
            bad = [p for p in privileges if p not in vocabulary]
            if bad:
                raise LakebaseError(f"{bad[0]} is not a privilege of a {kind}. Use {', '.join(vocabulary)}.", code="invalid_privilege")
    else:
        grants = {}
    grants = {role: sorted(set(privileges)) for role, privileges in grants.items()}
    with lbsql.connect(inst, database) as conn:
        oid, target = _resolve(conn, schema, kind, name, signature)
        what = "function" if kind == "function" else "table"
        acl = ("select coalesce(proacl, acldefault('f', proowner)) from pg_proc where oid = %(o)s" if kind == "function"
               else "select coalesce(relacl, acldefault('r', relowner)) from pg_class where oid = %(o)s")
        public = conn.execute(f"select exists (select 1 from aclexplode(({acl})) a where a.grantee = 0 and a.privilege_type = any(%(p)s)) as public",
                              {"o": oid, "p": list(vocabulary)}).fetchone()["public"]
        if not enabled and public and not revoke_public:
            raise Conflict(f"PostgreSQL grants {schema}.{name} to every role (PUBLIC), so the Data API roles keep access after this. Confirm that PUBLIC may lose it too, "
                           "or leave it on.", code="public_access")
        with conn.transaction():
            if not enabled and public:
                conn.execute(sql.SQL("revoke {} on {} {} from public").format(_privilege_list(vocabulary), sql.SQL(what), sql.SQL(target)))
            sequences = _sequences(conn, oid) if kind == "table" else []
            for role in sorted(allowed):
                want = [p for p in vocabulary if p in grants.get(role, [])]
                drop = [p for p in vocabulary if p not in want]
                role_sql = sql.Identifier(role)
                if want:
                    conn.execute(sql.SQL("grant {} on {} {} to {}").format(_privilege_list(want), sql.SQL(what), sql.SQL(target), role_sql))
                if drop:
                    conn.execute(sql.SQL("revoke {} on {} {} from {}").format(_privilege_list(drop), sql.SQL(what), sql.SQL(target), role_sql))
                for seq in sequences:
                    verb = "grant {} on sequence {} to {}" if "INSERT" in want else "revoke {} on sequence {} from {}"
                    conn.execute(sql.SQL(verb).format(_privilege_list(SEQUENCE_PRIVILEGES), sql.SQL(seq), role_sql))
                _schema_usage(conn, schema, role)
    key = _object_key(kind, name, signature)
    with closing(store.connect(SCHEMA)) as c, c:
        c.execute("insert into dataapi_objects (instance, database, schema_name, object_name, kind, enabled, grants, updated_at, updated_by) values (?,?,?,?,?,?,?,?,?) "
                  "on conflict(instance, database, schema_name, object_name, kind) do update set enabled=excluded.enabled, grants=excluded.grants, updated_at=excluded.updated_at, "
                  "updated_by=excluded.updated_by", (inst.id, database, schema, key, kind, int(enabled), json.dumps(grants, sort_keys=True), store.now(), actor))
    reload_schema(inst)
    return {"schema": schema, "name": name, "kind": kind, "enabled": enabled, "grants": grants}


# ------------------------------------------------------------------------------------------------------------------------- supervision

def _tick() -> None:
    for inst in instances.list_all():
        if not inst.managed or _stopping.is_set():
            continue
        cfg = settings(inst)
        if not cfg["enabled"]:
            continue
        lock = _lock(inst.id)
        if not lock.acquire(blocking=False):
            continue
        try:
            _supervise(inst, cfg)
        finally:
            lock.release()


def _supervise(inst: instances.Instance, cfg: dict[str, Any]) -> None:
    watch = _watch.setdefault(inst.id, _Watch())
    proc = _procs.get(inst.id)
    if proc is not None and _alive(proc):
        if proc.popen is None and not _is_ours(inst, proc.pid):
            _procs.pop(inst.id, None)
        else:
            if time.time() - proc.started > STABLE_SECONDS:
                watch.failures, watch.last_error = 0, None
            _trim_log(inst)
            return
    if proc is not None:
        diagnostics.capture("background", "PostgREST exited unexpectedly", source="sidecar:postgrest", group="sidecar:postgrest",
                            context={"instance": inst.id, "exit_code": proc.popen.poll() if proc.popen is not None else None, "restarts": watch.failures})
        _stop_locked(inst)
    if time.monotonic() < watch.next_attempt or not instance_up(inst):
        return
    try:
        _start_locked(inst)
        diagnostics.succeeded("sidecar:postgrest", "sidecar:postgrest")
    except LakebaseError as e:
        watch.failures += 1
        diagnostics.capture("background", "PostgREST did not start", source="sidecar:postgrest", group="sidecar:postgrest", context={"instance": inst.id, "restarts": watch.failures})
        watch.last_error = e.message
        watch.next_attempt = time.monotonic() + min(BACKOFF_MAX_SECONDS, BACKOFF_START_SECONDS * 2 ** (watch.failures - 1))
        log.warning("Managed PostgreSQL Data API: %s did not start (attempt %d): %s", inst.id, watch.failures, e.message)
    except Exception as e:  # noqa: BLE001 - the supervisor must survive any failure of one instance
        diagnostics.capture("background", e, source="sidecar:postgrest", group="sidecar:postgrest", context={"instance": inst.id, "stage": "start"})
        watch.failures += 1
        watch.last_error = str(e)
        watch.next_attempt = time.monotonic() + min(BACKOFF_MAX_SECONDS, BACKOFF_START_SECONDS * 2 ** (watch.failures - 1))
        log.exception("Managed PostgreSQL Data API: %s did not start", inst.id)


def _trim_log(inst: instances.Instance) -> None:
    path = log_path(inst)
    try:
        if path.stat().st_size > LOG_MAX_BYTES:
            os.truncate(path, 0)  # the process writes in append mode, so it continues at the new end
    except OSError:
        return


def _run() -> None:
    while not _stopping.wait(SUPERVISE_INTERVAL_SECONDS):
        try:
            _tick()
        except Exception as e:  # noqa: BLE001
            diagnostics.capture("background", e, source="scheduler:lakebase-dataapi-supervisor")
            log.exception("Managed PostgreSQL Data API supervisor")


def ensure_supervisor() -> None:
    workers.require_primary("the Data API supervisor")
    global _supervisor
    with _registry_lock:
        if _supervisor is not None and _supervisor.is_alive():
            return
        _stopping.clear()
        _supervisor = threading.Thread(target=_run, name="lakebase-dataapi-supervisor", daemon=True)
        _supervisor.start()


def _on_startup() -> None:
    """Start the supervisor when any managed instance has the Data API enabled; it starts or adopts each process as soon as the instance accepts connections."""
    if not workers.is_primary():
        return
    if any(settings(i)["enabled"] for i in instances.list_all() if i.managed):
        ensure_supervisor()
        threading.Thread(target=_tick, name="lakebase-dataapi-restore", daemon=True).start()


def _on_shutdown() -> None:
    global _supervisor
    _stopping.set()
    thread, _supervisor = _supervisor, None
    if thread is not None:
        thread.join(timeout=SUPERVISE_INTERVAL_SECONDS + 1)
    for inst in instances.list_all():
        if inst.id in _procs:
            with _lock(inst.id):
                _stop_locked(inst)


def _on_drop(inst: instances.Instance) -> None:
    """A clone is being deleted: stop its process and forget its Data API settings, objects and secrets (the directory goes with the clone)."""
    with _lock(inst.id):
        _stop_locked(inst)
    _watch.pop(inst.id, None)
    with closing(store.connect(SCHEMA)) as c, c:
        c.execute("delete from dataapi_objects where instance=?", (inst.id,))
    store.kv_delete(inst.id, SETTINGS_KEY)
    store.secret_delete(inst.id, SECRET_JWT)
    store.secret_delete(inst.id, SECRET_PASSWORD)


instances.on_startup(_on_startup)
instances.on_shutdown(_on_shutdown)
instances.on_drop(_on_drop)
