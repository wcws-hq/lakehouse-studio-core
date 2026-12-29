# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL engines on Lakehouse worker hosts: one engine "postgres:<host name>" per host with a postgres worker.

The cluster listens on 127.0.0.1 of the host only. Queries go through an SSH port forward (ssh.open_tunnel,
purpose "engine") and psycopg, with the password the bootstrap stored in the cloud store. Nothing here touches the
network at import time; the tunnel and the SSH session are (re)opened on demand, so an SSH reconnect is transparent.
Result shaping, catalog queries and row_limit truncation are inherited from the local PostgresEngine.
"""
import logging
import secrets
import threading
import time
from typing import Any

import psycopg

from app.cloud import ssh, vault
from app.engines import EngineError, _registry, pg_sandbox, register
from app.engines.admin import Health
from app.engines.postgres_engine import PostgresEngine
from app.stores import cloud as store
from app.stores.settings import NotFound

log = logging.getLogger("uvicorn.error")

_lock = threading.RLock()
_by_host: dict[str, "RemotePostgresEngine"] = {}


def engine_name(connection_name: str) -> str:
    return f"postgres:{connection_name}"


class _Fault(EngineError):
    """A connection failure with a stage: ssh_unreachable, host_key, ssh_auth, pg_down, pg_auth or pg_error."""

    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage = stage


class RemotePostgresEngine(PostgresEngine):
    kind = "postgres"
    can_lifecycle = True  # type: ignore[assignment]  # the base class exposes this as a property
    fields: list[dict[str, Any]] = []  # type: ignore[assignment]

    def __init__(self, connection_id: str, host_name: str):
        self.connection_id = connection_id
        self.host_name = host_name
        self.name = engine_name(host_name)
        self.label = f"PostgreSQL on {host_name}"
        self.description = "PostgreSQL running on a Lakehouse worker host, reached through an SSH tunnel."
        self._stopped = False

    # ----- settings from the worker record -----

    def _settings(self) -> dict[str, Any]:
        worker = store.get_worker(self.connection_id) or {}
        pg = (worker.get("components") or {}).get("postgres")
        if not pg or not pg.get("installed"):
            raise _Fault("pg_error", f"Host {self.host_name} has no PostgreSQL worker. Bootstrap the postgres component on the host page first.")
        password = store.worker_secrets(self.connection_id).get("postgres_password")
        if not password:
            raise _Fault("pg_auth", f"No PostgreSQL password is stored for host {self.host_name}. Re-run the postgres bootstrap to set one.")
        return {"port": int(pg["port"]), "database": pg.get("database") or "lakehouse", "user": pg.get("user") or "lakehouse", "password": password}

    def _admin_settings(self) -> dict[str, Any]:
        return self._settings()

    def _sandbox_login(self, admin: dict[str, Any]) -> tuple[str, str]:
        """The login user SQL runs with on the host: a role of its own, with a password generated here and kept sealed in the host's secrets."""
        password = store.worker_secrets(self.connection_id).get("postgres_sql_password")
        if not password:
            password = secrets.token_urlsafe(24)
            self._save_secrets({**store.worker_secrets(self.connection_id), "postgres_sql_password": password})
        return pg_sandbox.SANDBOX_USER, password

    def _redact(self, text: str) -> str:
        maps = [store.worker_secrets(self.connection_id)]
        try:
            maps.append(store.secret_values(self.connection_id))
        except NotFound:
            pass
        return vault.redact(text, *maps)

    def _ssh_fault(self, e: ssh.SSHError) -> _Fault:
        text = self._redact(str(e))
        if e.code in ("key_unpinned", "key_changed"):
            return _Fault("host_key", f"Host key problem for {self.host_name}: {text}")
        if e.code in ("auth_failed", "key_invalid"):
            return _Fault("ssh_auth", f"SSH authentication to {self.host_name} failed: {text}")
        return _Fault("ssh_unreachable", f"SSH to {self.host_name} is unreachable ({e.code}): {text}")

    def _save_secrets(self, secrets_now: dict[str, Any]) -> None:
        store.save_worker(self.connection_id, store.get_worker(self.connection_id) or {}, secrets_now)

    def pending_admin_password(self) -> str | None:
        return store.worker_secrets(self.connection_id).get("postgres_password_next") or None

    def stage_admin_password(self, new: str) -> None:
        self._save_secrets({**store.worker_secrets(self.connection_id), "postgres_password_next": new})

    def commit_admin_password(self, new: str) -> None:
        held = {k: v for k, v in store.worker_secrets(self.connection_id).items() if k != "postgres_password_next"}
        self._save_secrets({**held, "postgres_password": new})

    # ----- connection -----

    def _connect(self, cfg: dict[str, Any] | None = None, timeout: int = 10, read_only: bool = False, isolated: bool = False) -> psycopg.Connection:  # type: ignore[override]
        cfg = cfg or self._settings()
        last: psycopg.OperationalError | None = None
        for attempt in range(2):
            try:
                tunnel = ssh.open_tunnel(self.connection_id, "127.0.0.1", cfg["port"], purpose="engine")
            except ssh.SSHError as e:
                raise self._ssh_fault(e) from e
            try:
                return psycopg.connect(host="127.0.0.1", port=tunnel.local_port, dbname=cfg["database"], user=cfg["user"],
                                       password=cfg["password"], connect_timeout=timeout, autocommit=True,
                                       options=pg_sandbox.session_options(cfg.get("statement_timeout_ms"), read_only) if isolated else self.session_options(cfg, read_only))
            except psycopg.OperationalError as e:
                text = self._redact(str(e).strip())
                if e.sqlstate in ("28P01", "28000") or "authentication failed" in text:
                    raise _Fault("pg_auth", f"PostgreSQL on {self.host_name} rejected the stored password for role {cfg['user']}: {text}. "
                                            "Re-run the postgres bootstrap on the host to reset it.") from e
                if e.sqlstate:
                    raise _Fault("pg_error", f"PostgreSQL on {self.host_name}: {text}") from e
                last = e
                if attempt == 0:
                    time.sleep(0.5)
        assert last is not None
        raise self._no_listener(cfg, self._redact(str(last).strip())) from last

    def _no_listener(self, cfg: dict[str, Any], detail: str) -> _Fault:
        """The tunnel is up but PostgreSQL did not answer: ask the host whether anything listens on the port."""
        try:
            probe = ssh.session(self.connection_id).run(f"bash -c '(exec 3<>/dev/tcp/127.0.0.1/{cfg['port']}) 2>/dev/null && echo up || echo down'", timeout=15)
        except ssh.SSHError as e:
            return self._ssh_fault(e)
        if probe.output.strip().endswith("down"):
            return _Fault("pg_down", f"PostgreSQL is not listening on 127.0.0.1:{cfg['port']} on {self.host_name}. "
                                     "Start it on the host or re-run the postgres bootstrap.")
        return _Fault("pg_error", f"PostgreSQL on {self.host_name} accepted the SSH forward but the connection failed: {detail}")

    def _ensure(self) -> None:
        self._stopped = False

    # ----- admin surface -----

    def get_config(self) -> dict[str, Any]:
        try:
            s = self._settings()
            port, database, user = s["port"], s["database"], s["user"]
        except _Fault:
            port = database = user = None
        tunnel = next((t for t in ssh.tunnels(self.connection_id) if t.purpose == "engine"), None)
        return {"managed_by": "host", "host": self.host_name, "remote_port": port, "database": database, "user": user,
                "tunnel_local_port": tunnel.local_port if tunnel else None}

    def configure(self, patch: dict[str, Any]) -> None:
        raise EngineError(f"This engine is managed by host {self.host_name}. Change its PostgreSQL settings by running the postgres bootstrap on the host page.")

    def health(self, cfg: dict[str, Any] | None = None) -> Health:
        if self._stopped:
            return {"status": "stopped", "detail": "The SSH tunnel is closed. Start the engine to reconnect.", "version": None, "latency_ms": None}
        t0 = time.perf_counter()
        try:
            with self._connect(timeout=5) as conn:
                version = conn.execute("select version()").fetchone()[0]  # type: ignore[index]
        except _Fault as f:
            return {"status": "unreachable", "detail": str(f), "version": None, "latency_ms": None}
        except psycopg.Error as e:
            return {"status": "unreachable", "detail": f"PostgreSQL on {self.host_name}: {self._redact(str(e).strip())}", "version": None, "latency_ms": None}
        cfg = self._settings()
        return {"status": "ready", "detail": f"Connected to {self.host_name} through an SSH tunnel (127.0.0.1:{cfg['port']}/{cfg['database']} on the host)",
                "version": " ".join(version.split()[:2]), "latency_ms": round((time.perf_counter() - t0) * 1000)}

    def test(self, patch: dict[str, Any]) -> Health:
        return self.health()

    def is_ready(self) -> bool:
        return self.health()["status"] == "ready"

    def start(self) -> None:
        cfg = self._settings()
        try:
            ssh.open_tunnel(self.connection_id, "127.0.0.1", cfg["port"], purpose="engine")
        except ssh.SSHError as e:
            raise self._ssh_fault(e) from e
        self._stopped = False

    def stop(self) -> None:
        _close_engine_tunnels(self.connection_id)
        self._stopped = True

    def dbt_profile(self) -> str:
        try:
            cfg = self._settings()
        except _Fault as f:
            return f"# {f}\n"
        tunnel = next((t for t in ssh.tunnels(self.connection_id) if t.purpose == "engine"), None)
        port = tunnel.local_port if tunnel else cfg["port"]
        where = "through the open Lakehouse tunnel" if tunnel else "as seen on the host itself; start the engine to get the local tunnel port"
        return (f"lakehouse:\n  outputs:\n    postgres:\n      type: postgres\n      # host and port {where}\n      host: 127.0.0.1\n"
                f"      port: {port}\n      user: {cfg['user']}\n      password: \"{{{{ env_var('LAKEHOUSE_PG_PASSWORD') }}}}\"\n"
                f"      dbname: {cfg['database']}\n      schema: analytics\n      threads: 4\n")


def _close_engine_tunnels(connection_id: str, keep_port: int | None = None) -> None:
    for t in ssh.tunnels(connection_id):
        if t.purpose == "engine" and t.remote_port != keep_port:
            ssh.close_tunnel(connection_id, t.id)


def unregister(connection_id: str) -> None:
    """Drop the host's engine and close its tunnel."""
    with _lock:
        old = _by_host.pop(connection_id, None)
        if old is not None:
            _registry.pop(old.name, None)
    _close_engine_tunnels(connection_id)


def refresh(connection_id: str) -> None:
    """Register (or replace) the engine iff the host has an installed postgres worker; otherwise unregister it."""
    with _lock:
        try:
            conn = store.get_connection(connection_id)
        except NotFound:
            unregister(connection_id)
            return
        worker = store.get_worker(connection_id) or {}
        pg = (worker.get("components") or {}).get("postgres")
        if not pg or not pg.get("installed"):
            unregister(connection_id)
            return
        old = _by_host.get(connection_id)
        if old is not None and old.name != engine_name(conn["name"]):
            _registry.pop(old.name, None)
        engine = RemotePostgresEngine(connection_id, conn["name"])
        _by_host[connection_id] = engine
        register(engine.name, engine)
    _close_engine_tunnels(connection_id, keep_port=int(pg["port"]))


def _register_existing() -> None:
    """Register an engine for every host that already has a postgres worker. Reads the local store only."""
    try:
        ids = store.hosts_with_workers()
    except Exception:  # noqa: BLE001 - an unreadable store must not stop the API from starting
        log.exception("remote postgres engines were not registered: the cloud store is unreadable")
        return
    for cid in ids:
        try:
            refresh(cid)
        except Exception:  # noqa: BLE001 - e.g. the vault key changed; the other hosts still register
            log.exception("remote postgres engine for host %s was not registered", cid)


_register_existing()
