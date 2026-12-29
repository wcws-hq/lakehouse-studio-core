# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Running the Unity Catalog OSS server of a shared metastore (control plane side).

Every metastore owns a directory `control/metastores/<id>/` (H2 metadata database, managed and external table storage, server.log,
server.pid) and a loopback port from 8300 to 8399, stored in the registry. The server is started detached by the same code a workspace
uses for its own sidecar (`app/lake/uc_server.py`), so any process (the proxy, a workspace instance) can tell whether it runs from the pid
file plus an HTTP probe, and a workspace attached to the metastore can start it on first use. Starts happen in a background thread because
the first start may have to download the server (about a minute); a failure is remembered and shown as the `error` state.
"""
import shutil
import socket
import threading
from typing import Any

from app import workers
from app.engines.base import EngineError
from app.lake import uc_client, uc_server
from app.stores import metastores as store

_guard = threading.Lock()
_starting: dict[str, threading.Thread] = {}
_errors: dict[str, str] = {}


def target(row: dict[str, Any]) -> uc_server.Target:
    return uc_server.metastore_target(row)


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("", port))  # free on every address, so nothing else can already be listening on the port
        except OSError:
            return False
    return True


def pick_port(taken: set[int]) -> int:
    """A free even port of the range. UC listens on its port and on the next one (its URL transcoder), so a metastore reserves the pair."""
    reserved = taken | {p + 1 for p in taken}
    for port in range(store.PORT_LOW, store.PORT_HIGH - 1, 2):
        if port not in reserved and port + 1 not in reserved and _port_free(port) and _port_free(port + 1):
            return port
    raise store.Conflict(f"no free port pair left for another metastore server ({store.PORT_LOW} to {store.PORT_HIGH - 1})")


def state(row: dict[str, Any]) -> dict[str, Any]:
    """`uc_server.status` of the metastore's server with the registry's view of it: running, stopped, starting, installing, not_installed or error."""
    st = dict(uc_server.status(target(row)))
    thread = _starting.get(row["id"])
    if st["state"] != "running":
        if thread is not None and thread.is_alive():
            st["state"], st["detail"] = ("installing" if st["state"] == "installing" else "starting"), "Starting the server"
        elif row["id"] in _errors:
            st["state"], st["detail"] = "error", _errors[row["id"]]
    return st


def start_background(row: dict[str, Any]) -> None:
    """Start the server without waiting; a no-op while a start is in progress or the server already runs."""
    workers.require_primary("the Unity Catalog server")
    metastore_id = row["id"]
    t = target(row)

    def run() -> None:
        try:
            uc_server.start(t)
            _errors.pop(metastore_id, None)
        except (EngineError, OSError) as e:
            _errors[metastore_id] = str(e)

    with _guard:
        thread = _starting.get(metastore_id)
        if thread is not None and thread.is_alive():
            return
        _errors.pop(metastore_id, None)
        thread = threading.Thread(target=run, name=f"metastore-{metastore_id}", daemon=True)
        _starting[metastore_id] = thread
        thread.start()


def stop(row: dict[str, Any]) -> None:
    uc_server.stop(target(row))


def remove_files(row: dict[str, Any]) -> None:
    shutil.rmtree(uc_server.metastore_dir(row["id"]), ignore_errors=True)
    _errors.pop(row["id"], None)
    _starting.pop(row["id"], None)


def catalog_count(row: dict[str, Any]) -> int | None:
    try:
        return len(uc_client.listing("catalogs", "catalogs", api=target(row).api))
    except EngineError:
        return None


def catalogs(row: dict[str, Any]) -> list[dict[str, Any]]:
    """The catalogs the running server holds, each with its schema names; [] when the server is not reachable."""
    t = target(row)
    if not uc_server.reachable(t):
        return []
    owners = store.owners(row["id"])
    out = []
    try:
        for c in uc_client.listing("catalogs", "catalogs", api=t.api):
            schemas = [s["name"] for s in uc_client.listing("schemas", "schemas", {"catalog_name": c["name"]}, api=t.api)]
            out.append({"name": c["name"], "comment": c.get("comment"), "owner": owners.get(c["name"]), "created_at": c.get("created_at"), "schemas": schemas})
    except EngineError:
        return out
    return out


def log_tail(row: dict[str, Any], lines: int = 60) -> list[str]:
    return uc_server.log_tail(target(row), lines)
