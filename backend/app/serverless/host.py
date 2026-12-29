# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SSH host backend: a serverless pool over one SSH host from Cloud connections, through the existing SSH layer.

SkyPilot's SSH node pools deploy a Kubernetes (k3s) cluster onto the hosts with sudo, which cannot be verified here and
would change the machines, so hosts are driven with app.cloud.ssh instead. The host must be a Lakehouse worker (DuckDB and
dbt bootstrapped from its host page). The same runner as every other backend executes the task bundle on it.

A host is not created or destroyed by us and costs nothing to us: "start" opens the SSH session, "stop" closes it and its
tunnels, "down" forgets the cluster entry. Idle auto stop closes the session after the pool's idle time.
"""
import shlex
import threading
from pathlib import Path
from typing import Any

from app.cloud import bootstrap, hosts, ssh, vault
from app.serverless.base import Backend, BackendError, LogFn
from app.stores import cloud as cloud_store
from app.stores.settings import NotFound


def _conn(pool: dict[str, Any]) -> dict[str, Any]:
    try:
        conn = cloud_store.get_connection(pool["connection_id"])
    except (NotFound, TypeError) as e:
        raise BackendError("The SSH host this pool uses no longer exists") from e
    if conn["provider"] != "custom":
        raise BackendError(f"'{conn['name']}' is a cloud account, not an SSH host")
    return conn


def _failure(conn: dict[str, Any], e: Exception) -> BackendError:
    text = vault.redact(str(e), cloud_store.secret_values(conn["id"]), cloud_store.worker_secrets(conn["id"]))
    return BackendError(f"SSH to host {conn['name']} failed ({getattr(e, 'code', 'error')}): {text}" if isinstance(e, ssh.SSHError) else text)


class HostBackend(Backend):
    kind = "host"

    def estimate(self, pool: dict[str, Any]) -> dict[str, Any]:
        conn = _conn(pool)
        return {"hourly_cost": 0.0, "instance": f"SSH host {conn['name']} ({conn['config'].get('host', '?')})", "note": "Your own machine: no cloud cost is counted."}

    def provision(self, pool: dict[str, Any], cluster: dict[str, Any], on_line: LogFn, cancel: threading.Event) -> dict[str, Any]:
        conn = _conn(pool)
        caps = hosts.capabilities(conn["id"])
        if not caps["duckdb"] or not caps["dbt"]:
            raise BackendError(f"Host {conn['name']} has no DuckDB and dbt worker. Set it up from the host page first.")
        try:
            ssh.session(conn["id"])
            on_line(f"SSH session to {conn['name']} is open")
        except ssh.SSHError as e:
            raise _failure(conn, e) from e
        return {"instance": f"ssh:{conn['config'].get('host', '?')}", "meta_update": {"host": conn["id"]}}

    def refresh(self, pool: dict[str, Any], cluster: dict[str, Any]) -> tuple[str, str | None]:
        if not pool["connection_id"]:
            return "DOWN", "no host"
        try:
            _conn(pool)
        except BackendError as e:
            return "DOWN", str(e)
        return ("UP", None) if ssh.pooled(pool["connection_id"]) is not None else ("STOPPED", "no open SSH session")

    def execute(self, pool: dict[str, Any], cluster: dict[str, Any], run_id: int, bundle: Any, on_line: LogFn, cancel: threading.Event) -> int:
        conn = _conn(pool)
        comps = (cloud_store.get_worker(conn["id"]) or {}).get("components") or {}
        duck = comps.get("duckdb") or {}
        if not duck.get("installed"):
            raise BackendError(f"Host {conn['name']} has no DuckDB worker. Set it up from the host page first.")
        secrets = (cloud_store.secret_values(conn["id"]), cloud_store.worker_secrets(conn["id"]))
        safe = lambda text: on_line(vault.redact(text, *secrets))  # noqa: E731 - one-line log wrapper
        try:
            sess = ssh.session(conn["id"])
            remote = f"{bootstrap.remote_home(sess)}/.lakehouse/serverless/run-{run_id}"
            safe(f"Uploading the task bundle to {remote}")
            sess.sync_dir(Path(bundle), remote, on_line=None)
            command = (f"cd {shlex.quote(remote)} && env LAKEHOUSE_WORKER_DB={shlex.quote(duck['database'])} PYTHONUNBUFFERED=1 "
                       f"{shlex.quote(duck['path'])} lh_runner .")
            try:
                result = sess.exec(command, on_line=safe, cancel=cancel)
            finally:
                sess.run(f"rm -rf {shlex.quote(remote)}")
            return result.code
        except ssh.SSHError as e:
            raise _failure(conn, e) from e

    def stop(self, pool: dict[str, Any], cluster: dict[str, Any], on_line: LogFn) -> None:
        ssh.close_all(pool["connection_id"])
        on_line("SSH session and tunnels closed")

    def down(self, pool: dict[str, Any], cluster: dict[str, Any], on_line: LogFn) -> None:
        self.stop(pool, cluster, on_line)


BACKEND = HostBackend()
