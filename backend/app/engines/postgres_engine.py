# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL engine (psycopg 3).

Default configuration is a managed local cluster created with initdb under backend/data/postgres, listening on
127.0.0.1 only, with scram authentication and a generated password stored in the compute store. Setting
managed=false points the engine at any external server instead; the app then never starts or stops anything.
Managed PostgreSQL features (extensions, pgBackRest, PostgREST, PgBouncer) write their server settings through `app/lakebase/confd.py`,
an include file the cluster's postgresql.conf reads, never by editing postgresql.conf itself.
"""
import glob
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

import psycopg
import yaml
from psycopg import sql

from app import diagnostics, netsafe, workers
from app.engines import EngineError, QueryResult, pg_sandbox, pg_schemas, readonly, register
from app.engines._util import json_safe
from app.engines.admin import Health
from app.engines.scram import scram_verifier
from app.lakebase import confd
from app.paths import data_dir, port
from app.stores import compute


DATA_ROOT = data_dir("postgres")
ADMIN_PASSWORD_HISTORY = 5  # earlier passwords of the platform role kept (sealed) to recover from a restore in place; see `_heal_admin_login`
BASE_PORT = 54329  # the default managed-cluster port; an environment adds its port offset and an instance its slot (see _cfg)

FIELDS = [
    {"key": "managed", "label": "Managed local cluster", "type": "bool",
     "help": "Create and run a PostgreSQL cluster under backend/data/postgres. Turn off to use an external server."},
    {"key": "host", "label": "Host", "type": "string"},
    {"key": "port", "label": "Port", "type": "int"},
    {"key": "database", "label": "Database", "type": "string"},
    {"key": "user", "label": "User", "type": "string"},
    {"key": "password", "label": "Password", "type": "password", "help": "Leave blank to keep the stored password."},
    {"key": "statement_timeout_ms", "label": "Statement timeout (ms)", "type": "int", "help": "0 disables the timeout."},
]

_start_lock = threading.Lock()
_sandbox_lock = threading.Lock()
_sandbox_ready: dict[str, tuple] = {}  # engine name -> what the sandbox role was last prepared for; a changed password, port or user prepares it again
_ready_hooks: list[Callable[["PostgresEngine"], None]] = []  # called, on their own thread, each time a managed cluster of this process has been started


def on_ready(hook: Callable[["PostgresEngine"], None]) -> None:
    if hook not in _ready_hooks:
        _ready_hooks.append(hook)


def _bin(name: str, major: int | None = None) -> str | None:
    """A PostgreSQL binary. With `major` (the version of an existing cluster) the install of that major version wins, so a cluster is never started with
    the binaries of another one; otherwise the first on PATH, then the usual install locations."""
    patterns = ["/opt/homebrew/opt/postgresql@*/bin", "/usr/local/opt/postgresql@*/bin", "/usr/lib/postgresql/*/bin",
                "/Applications/Postgres.app/Contents/Versions/*/bin"]
    if major is not None:
        for pat in patterns:
            for d in sorted(glob.glob(pat), reverse=True):
                if os.path.basename(d.removesuffix("/bin")).split("@")[-1] == str(major) or d.endswith(f"/{major}/bin"):
                    p = os.path.join(d, name)
                    if os.access(p, os.X_OK):
                        return p
    found = shutil.which(name)
    if found:
        return found
    for pat in patterns:
        for d in sorted(glob.glob(pat), reverse=True):
            p = os.path.join(d, name)
            if os.access(p, os.X_OK):
                return p
    return None


def bin_path(name: str, major: int | None = None) -> str | None:
    """Public form of `_bin` for the Managed PostgreSQL modules (pgBackRest, extensions) that must run the same binaries as the cluster."""
    return _bin(name, major)


def _default_config(slot: int = 0) -> dict[str, Any]:
    return {"managed": True, "host": "127.0.0.1", "port": port("postgres", BASE_PORT + slot), "database": "lakehouse", "user": "lakehouse",
            "password": secrets.token_urlsafe(24), "statement_timeout_ms": 600_000, "sql_user": pg_sandbox.SANDBOX_USER, "sql_password": secrets.token_urlsafe(24)}


class PostgresEngine:
    """One managed local cluster (or an external server). `name`, `root` and `slot` make several instances possible in one environment: the primary
    "postgres" (slot 0, `data/postgres`) and clones restored from a backup (`postgres-<slug>`, own slot and directory, see `app/lakebase/instances.py`)."""
    name = "postgres"
    kind = "postgres"
    label = "PostgreSQL"
    description = "Transactional relational database accessed through psycopg."
    fields = FIELDS

    def __init__(self, name: str = "postgres", root: Path | None = None, slot: int = 0, label: str = "PostgreSQL"):
        self.name = name
        self.label = label
        self.root = root or DATA_ROOT
        self.slot = slot
        self.cluster_dir = self.root / "cluster"
        self.log_file = self.root / "server.log"
        self.base_port = BASE_PORT + slot
        self.created_here = False  # set when this process initialised the cluster: a version with the sandbox role made it, so no password of it was ever readable by user SQL

    @property
    def can_lifecycle(self) -> bool:
        return bool(self._cfg()["managed"])

    # ----- config -----

    def _cfg(self) -> dict[str, Any]:
        cfg = compute.get_engine_config(self.name)
        if cfg is None:
            cfg = _default_config(self.slot)
            compute.save_engine_config(self.name, cfg)
        elif cfg["managed"] and not (cfg.get("sql_user") and cfg.get("sql_password")):
            cfg = {**cfg, "sql_user": pg_sandbox.SANDBOX_USER, "sql_password": secrets.token_urlsafe(24)}  # a cluster from before the sandbox role: give it one
            compute.save_engine_config(self.name, cfg)
        if cfg["managed"] and cfg["port"] == self.base_port:
            cfg = {**cfg, "port": port("postgres", self.base_port)}  # a cluster still on the default port follows this environment's offset
        return cfg

    def get_config(self) -> dict[str, Any]:
        cfg = dict(self._cfg())
        cfg["has_password"] = bool(cfg.pop("password", ""))
        for secret in compute.SECRET_KEYS:
            cfg.pop(secret, None)
        return cfg

    def _validated(self, patch: dict[str, Any]) -> dict[str, Any]:
        cfg = {**self._cfg(), **{k: v for k, v in patch.items() if k in {f["key"] for f in FIELDS}}}
        if patch.get("password") in (None, ""):
            cfg["password"] = self._cfg()["password"]
        for k in ("host", "database", "user"):
            if not isinstance(cfg[k], str) or not cfg[k].strip():
                raise EngineError(f"{k} cannot be empty")
            cfg[k] = cfg[k].strip()
        for k, lo, hi in (("port", 1, 65535), ("statement_timeout_ms", 0, 3_600_000)):
            if isinstance(cfg[k], bool) or not isinstance(cfg[k], int) or not lo <= cfg[k] <= hi:
                raise EngineError(f"{k} must be a whole number between {lo} and {hi}")
        if not isinstance(cfg["managed"], bool):
            raise EngineError("managed must be true or false")
        if cfg["managed"] and cfg["host"] not in ("127.0.0.1", "localhost"):
            raise EngineError("a managed cluster listens on the local machine only; use host 127.0.0.1")
        if not cfg["managed"]:
            try:
                netsafe.check_host(cfg["host"], cfg["port"], allow_private=True)  # LAN servers are fine; metadata and link-local addresses never
            except netsafe.Unresolvable:
                pass  # the connection test reports a name that does not resolve
            except netsafe.UnsafeTarget as e:
                raise EngineError(str(e)) from e
        return cfg

    def configure(self, patch: dict[str, Any]) -> None:
        cfg = self._validated(patch)
        compute.save_engine_config(self.name, cfg)

    # ----- connection -----

    @staticmethod
    def session_options(cfg: dict[str, Any], read_only: bool) -> str | None:
        """Server options for one connection: the statement timeout and, in read-only mode, `default_transaction_read_only`, so
        PostgreSQL itself refuses writes (a SELECT calling nextval() or dblink_exec() included)."""
        opts = []
        if cfg.get("statement_timeout_ms"):
            opts.append(f"-c statement_timeout={int(cfg['statement_timeout_ms'])}")
        if read_only:
            opts.append("-c default_transaction_read_only=on")
        return " ".join(opts) or None

    def _connect(self, cfg: dict[str, Any] | None = None, timeout: int = 5, read_only: bool = False, isolated: bool = False) -> psycopg.Connection:
        """A connection of the cluster's own role (platform work only). `isolated` connects with the options of a user-SQL session instead (see `pg_sandbox`)."""
        cfg = cfg or self._cfg()
        hostaddr = None
        if not cfg["managed"]:  # an external server: connect to the address that passed netsafe, never to the name again
            try:
                hostaddr = netsafe.resolve(cfg["host"], cfg["port"], allow_private=True)[0]
            except netsafe.UnsafeTarget as e:
                raise psycopg.OperationalError(str(e)) from e
        options = pg_sandbox.session_options(cfg.get("statement_timeout_ms"), read_only) if isolated else self.session_options(cfg, read_only)
        try:
            return psycopg.connect(host=cfg["host"], hostaddr=hostaddr, port=cfg["port"], dbname=cfg["database"], user=cfg["user"],
                                   password=cfg["password"], connect_timeout=timeout, autocommit=True, options=options)
        except psycopg.OperationalError as e:
            healed = None if isolated or not pg_sandbox.is_auth_failure(e) else self._heal_admin_login(cfg, timeout, options)
            if healed is None:
                raise
            return healed

    def _ensure(self) -> None:
        cfg = self._cfg()
        if cfg["managed"] and not self.is_ready():
            self.start()

    # ----- the role user SQL runs as -----

    def _admin_settings(self) -> dict[str, Any]:
        """Host, port, database and the platform role's login (contains its password: never return it)."""
        return self._cfg()

    def _sandbox_login(self, admin: dict[str, Any]) -> tuple[str, str] | None:
        """(role, password) user SQL logs in with; None for an external server, where the role the administrator configured is the one that runs it."""
        return (admin["sql_user"], admin["sql_password"]) if admin["managed"] else None

    def ensure_sandbox(self, force: bool = False) -> dict[str, int] | None:
        """Bring the user-SQL role (`pg_sandbox`) to its defined state on the cluster. A no-op while it was prepared for the current settings in this process,
        unless `force`. Returns what `pg_sandbox.provision` did, None when nothing was needed."""
        admin = self._admin_settings()
        login = self._sandbox_login(admin)
        if login is None:
            return None
        key = (admin["port"], admin["database"], admin["user"], login[0], hashlib.sha256(login[1].encode()).hexdigest())
        with _sandbox_lock:
            if not force and _sandbox_ready.get(self.name) == key:
                return None
            try:
                with self._connect(admin, timeout=10) as conn:
                    done = pg_sandbox.provision(conn, admin_user=admin["user"], user=login[0], password=login[1], database=admin["database"])
            except psycopg.Error as e:
                raise EngineError(f"could not prepare the database role {login[0]} that runs SQL statements: {str(e).strip()}") from e
            _sandbox_ready[self.name] = key
            return done

    def forget_sandbox(self) -> None:
        """The cluster's roles may have gone back in time (a restore in place): prepare the sandbox role again on its next use."""
        with _sandbox_lock:
            _sandbox_ready.pop(self.name, None)

    # ----- replacing the platform role's password (app/lakebase/rotation.py) -----
    # Two steps so a crash between changing the role and saving the password never locks the application out: the new password is saved as pending first, the role
    # is changed, then the pending password becomes the password. A run that stopped half way finds the pending one and finishes.

    def _stored_settings(self) -> dict[str, Any]:
        return compute.get_engine_config(self.name) or self._cfg()

    def pending_admin_password(self) -> str | None:
        return self._stored_settings().get("password_next") or None

    def stage_admin_password(self, new: str) -> None:
        compute.save_engine_config(self.name, {**self._stored_settings(), "password_next": new})

    def commit_admin_password(self, new: str) -> None:
        stored = self._stored_settings()
        earlier = [p for p in [stored.get("password"), *self._earlier_passwords(stored)] if p and p != new][:ADMIN_PASSWORD_HISTORY]
        compute.save_engine_config(self.name, {**{k: v for k, v in stored.items() if k != "password_next"}, "password": new, "password_history": json.dumps(earlier)})

    @staticmethod
    def _earlier_passwords(stored: dict[str, Any]) -> list[str]:
        try:
            return [p for p in json.loads(stored.get("password_history") or "[]") if isinstance(p, str)]
        except ValueError:
            return []

    def _heal_admin_login(self, cfg: dict[str, Any], timeout: int, options: str | None) -> psycopg.Connection | None:
        """The platform role refused `cfg`'s password. That happens while a rotation is between changing the role and saving the new password (log in with the
        pending one), right after one saved a new password that `cfg` was read before (log in with the saved one), and after a restore in place brought back the
        role's password from a backup (log in with an earlier one this application held and set the saved one again; see rotation.py). None when no candidate
        works or `cfg` is not one of this engine's own passwords (a connection test of settings someone is typing must fail as it should)."""
        stored = self._stored_settings()
        current, pending, earlier = stored.get("password"), stored.get("password_next"), self._earlier_passwords(stored)
        if not cfg["managed"] or cfg["password"] not in (current, pending, *earlier):
            return None
        attempts = [(p, False) for p in (current, pending) if p and p != cfg["password"]]
        if not pending:
            attempts += [(old, True) for old in earlier if old != cfg["password"]]
        for password, reset in attempts:
            try:
                conn = psycopg.connect(host=cfg["host"], port=cfg["port"], dbname=cfg["database"], user=cfg["user"], password=password, connect_timeout=timeout,
                                       autocommit=True, options=options)
            except psycopg.OperationalError:
                continue
            if reset:
                if conn.execute("select pg_is_in_recovery()").fetchone()[0]:
                    return conn  # a server still replaying WAL refuses writes: the first connection after it was promoted sets the saved password again
                conn.execute("set log_min_error_statement = 'panic'")
                conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(cfg["user"]), sql.Literal(scram_verifier(current or ""))))
            return conn
        return None

    def _user_connection(self, read_only: bool, database: str | None = None) -> psycopg.Connection:
        """A connection that runs a person's statement: the sandbox role, logged in directly (to `database`, the engine's own by default). A login the server
        refuses (the stored password is wrong, the role is gone) prepares the role again once and retries."""
        admin = {**self._admin_settings(), **({"database": database} if database else {})}
        login = self._sandbox_login(admin)
        if login is None:
            return self._connect(admin, read_only=read_only)
        for attempt in (0, 1):
            self.ensure_sandbox(force=attempt == 1)
            try:
                return self._connect({**admin, "user": login[0], "password": login[1]}, read_only=read_only, isolated=True)
            except (psycopg.OperationalError, EngineError) as e:
                if attempt == 0 and pg_sandbox.is_auth_failure(e):
                    continue
                raise
        raise AssertionError("unreachable")

    # ----- Engine protocol -----

    def execute(self, statement: str, row_limit: int = 1000) -> QueryResult:
        self._ensure()
        limit_ms = self._admin_settings().get("statement_timeout_ms")
        guard: pg_sandbox.Deadline | None = None
        try:
            with self._user_connection(readonly.active()) as conn, pg_sandbox.deadline(conn, limit_ms) as guard, conn.cursor() as cur:
                cur.execute(statement)  # type: ignore[arg-type]
                while cur.nextset():  # multi-statement input: report the last statement's result
                    pass
                if cur.description is None:
                    return QueryResult([], [], False)
                cols = [d.name for d in cur.description]
                rows = cur.fetchmany(row_limit + 1)
        except psycopg.Error as e:
            if guard is not None and guard.fired:
                raise EngineError("The statement ran past this engine's time limit and was cancelled.") from e
            raise EngineError(str(e).strip()) from e
        return QueryResult(cols, [[json_safe(v) for v in r] for r in rows[:row_limit]], len(rows) > row_limit)

    def _query(self, sql: str, params: tuple) -> list[tuple]:
        self._ensure()
        try:
            with self._connect() as conn, conn.cursor() as cur:
                cur.execute(sql, params)  # type: ignore[arg-type]
                return cur.fetchall()
        except psycopg.Error as e:
            raise EngineError(str(e).strip()) from e

    def schemas(self) -> list[dict[str, str]]:
        rows = self._query(  # the platform's own schemas (Data API helpers, the extension guard) are not data
            "select current_database(), schema_name from information_schema.schemata "
            "where schema_name <> all(%s) and schema_name !~ '^pg_' order by 2", (list(pg_sandbox.RESERVED_SCHEMAS),))
        return [{"catalog": r[0], "schema": r[1]} for r in rows]

    def tables(self, schema: str) -> list[dict[str, str]]:
        rows = self._query(
            "select table_name, table_type from information_schema.tables where table_schema = %s "
            "union all select matviewname, 'MATERIALIZED VIEW' from pg_matviews where schemaname = %s order by 1", (schema, schema))
        return [{"name": r[0], "type": r[1]} for r in rows]

    def columns(self, schema: str, table: str) -> list[dict[str, str]]:
        rows = self._query(
            "select a.attname, format_type(a.atttypid, a.atttypmod) from pg_attribute a "
            "join pg_class c on c.oid = a.attrelid join pg_namespace n on n.oid = c.relnamespace "
            "where n.nspname = %s and c.relname = %s and a.attnum > 0 and not a.attisdropped order by a.attnum", (schema, table))
        return [{"name": r[0], "type": r[1]} for r in rows]

    # ----- admin -----

    def health(self, cfg: dict[str, Any] | None = None) -> Health:
        cfg = cfg or self._cfg()
        if cfg["managed"] and not (self.binary("initdb") and self.binary("pg_ctl")):
            return {"status": "unavailable", "latency_ms": None, "version": None,
                    "detail": "PostgreSQL server binaries (initdb, pg_ctl) were not found. Install PostgreSQL, for example brew install postgresql@17."}
        t0 = time.perf_counter()
        try:
            with self._connect(cfg, timeout=2) as conn:
                version = conn.execute("select version()").fetchone()[0]  # type: ignore[index]
        except psycopg.Error as e:
            if cfg["managed"]:
                initialised = (self.cluster_dir / "PG_VERSION").exists()
                return {"status": "stopped", "latency_ms": None, "version": None,
                        "detail": "Local cluster is stopped." if initialised else "Local cluster has not been created yet. Start it to initialise it."}
            return {"status": "unreachable", "detail": str(e).strip(), "version": None, "latency_ms": None}
        short = " ".join(version.split()[:2])
        where = f"{cfg['host']}:{cfg['port']}/{cfg['database']}"
        return {"status": "ready", "detail": f"Connected to {where}", "version": short, "latency_ms": round((time.perf_counter() - t0) * 1000)}

    def test(self, patch: dict[str, Any]) -> Health:
        return self.health(self._validated(patch))

    def is_ready(self) -> bool:
        return self.health()["status"] == "ready"

    def server_major(self) -> int | None:
        """Major version of the cluster on disk (PG_VERSION), None before it is created."""
        try:
            return int((self.cluster_dir / "PG_VERSION").read_text().strip().split(".")[0])
        except (OSError, ValueError):
            return None

    def binary(self, name: str) -> str | None:
        return _bin(name, self.server_major())

    def _pg_ctl(self, *args: str, timeout: int = 90) -> subprocess.CompletedProcess:
        ctl = self.binary("pg_ctl")
        return subprocess.run([ctl, "-D", str(self.cluster_dir), *args], capture_output=True, text=True, timeout=timeout,  # type: ignore[list-item]
                              env={**os.environ, **confd.postmaster_env(self.name)})

    def _initialise(self, cfg: dict[str, Any]) -> None:
        initdb = self.binary("initdb")
        self.cluster_dir.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", delete=False) as pw:
            pw.write(cfg["password"])
        try:
            r = subprocess.run([initdb, "-D", str(self.cluster_dir), "--username", cfg["user"], "--pwfile", pw.name,
                                "--auth", "scram-sha-256", "--encoding", "UTF8", "--no-locale"],
                               capture_output=True, text=True, timeout=120)
        finally:
            os.unlink(pw.name)
        if r.returncode != 0:
            raise EngineError(f"initdb failed: {(r.stderr or r.stdout).strip()}")

    def start(self) -> None:
        workers.require_primary("a PostgreSQL server")
        cfg = self._cfg()
        if not cfg["managed"]:
            raise EngineError("this engine points at an external server; start it where it runs")
        if not (self.binary("initdb") and self.binary("pg_ctl")):
            raise EngineError("PostgreSQL server binaries (initdb, pg_ctl) were not found. Install PostgreSQL, for example brew install postgresql@17.")
        with _start_lock:
            if self.health(cfg)["status"] == "ready":
                return
            self._start_locked(cfg)

    def _start_locked(self, cfg: dict[str, Any]) -> None:
        created = not (self.cluster_dir / "PG_VERSION").exists()
        if created:
            self._initialise(cfg)
        confd.ensure_include(self.cluster_dir)
        opts = f"-p {cfg['port']} -c listen_addresses=127.0.0.1 -c unix_socket_directories="
        logged = self.log_file.stat().st_size if self.log_file.exists() else 0
        r = self._pg_ctl("-o", opts, "-l", str(self.log_file), "-w", "-t", "60", "start")
        if r.returncode != 0:
            diagnostics.capture("background", "PostgreSQL failed to start", source="sidecar:postgres", group="sidecar:postgres", context={"exit_code": r.returncode, "stage": "start"})
            log = self.log_file.read_bytes()[logged:].decode(errors="replace")[-600:] if self.log_file.exists() else ""  # what this attempt wrote, not older lines
            fatal = re.findall(r"(?:FATAL|PANIC):\s+(.+)", log)
            raise EngineError(f"pg_ctl start failed: {fatal[-1].strip()}" if fatal else f"pg_ctl start failed: {(r.stderr or r.stdout).strip()} {log}".strip())
        self._ensure_database(cfg)
        diagnostics.succeeded("sidecar:postgres", "sidecar:postgres")
        self.created_here = self.created_here or created
        for hook in _ready_hooks:
            threading.Thread(target=hook, args=(self,), name="pg-ready-hook", daemon=True).start()  # off this thread: a hook may take seconds and must not hold the start lock

    def restart(self) -> None:
        """Stop and start the cluster (settings such as shared_preload_libraries and archive_mode only apply after one). Serialised with `start`."""
        cfg = self._cfg()
        if not cfg["managed"]:
            raise EngineError("this engine points at an external server; restart it where it runs")
        with _start_lock:
            if (self.cluster_dir / "PG_VERSION").exists() and self.health(cfg)["status"] == "ready":
                r = self._pg_ctl("-m", "fast", "-w", "stop")
                if r.returncode != 0:
                    raise EngineError(f"pg_ctl stop failed: {(r.stderr or r.stdout).strip()}")
            self._start_locked(cfg)

    def reload(self) -> None:
        """Re-read the configuration files without a restart (settings that do not need one)."""
        r = self._pg_ctl("reload")
        if r.returncode != 0:
            raise EngineError(f"pg_ctl reload failed: {(r.stderr or r.stdout).strip()}")

    def _ensure_database(self, cfg: dict[str, Any]) -> None:
        try:
            with self._connect({**cfg, "database": "postgres"}) as conn:
                exists = conn.execute("select 1 from pg_database where datname = %s", (cfg["database"],)).fetchone()
                if not exists:
                    conn.execute(sql.SQL("create database {}").format(sql.Identifier(cfg["database"])))
        except psycopg.Error as e:
            raise EngineError(f"could not create database {cfg['database']}: {e}") from e
        self._lock_down_public(cfg)

    def _lock_down_public(self, cfg: dict[str, Any]) -> None:
        """Withdraw PUBLIC's default access to the `public` schema (see `pg_schemas`) in template1, so every database made from now on starts closed, and in the
        databases the platform itself uses. Repeating it changes nothing. A failure does not stop the cluster: it is reported, and the next start tries again."""
        for database in ("template1", "postgres", cfg["database"]):
            try:
                with self._connect({**cfg, "database": database}) as conn:
                    pg_schemas.lock_down_public(conn)
            except psycopg.Error as e:
                diagnostics.capture("background", f"Could not close the public schema of {database}", source="sidecar:postgres", group="sidecar:postgres",
                                    context={"database": database, "error": str(e)[:300]})

    def stop(self) -> None:
        cfg = self._cfg()
        if not cfg["managed"]:
            raise EngineError("this engine points at an external server; stop it where it runs")
        if not (self.cluster_dir / "PG_VERSION").exists():
            return
        r = self._pg_ctl("-m", "fast", "-w", "stop")
        if r.returncode != 0 and self.health(cfg)["status"] == "ready":
            raise EngineError(f"pg_ctl stop failed: {(r.stderr or r.stdout).strip()}")

    def dbt_profile(self) -> str:
        c = self._cfg()
        login = self._sandbox_login(c)  # dbt runs a project's own SQL: it connects as the role user SQL runs as, never as the cluster's superuser
        profile = {"lakehouse": {"outputs": {"postgres": {
            "type": "postgres", "host": c["host"], "port": c["port"], "user": login[0] if login else c["user"],
            "password": "{{ env_var('POSTGRES_PASSWORD') }}", "dbname": c["database"], "schema": "analytics", "threads": 4}}}}
        return yaml.safe_dump(profile, sort_keys=False)


register("postgres", PostgresEngine())
