# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Remote hosts: host keys, connection tests, worker bootstrap, tunnels and engine registration for SSH hosts."""
from contextlib import contextmanager
from typing import Any, Iterator, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import config_view
from app.cloud import bootstrap, hosts, ssh
from app.engines import remote_postgres
from app.governance import compute_policy
from app.pagination_routes import bounded, paged
from app.routers.settings import audit, current_principal, require
from app.stores import cloud as store
from app.stores.settings import Conflict, StoreError

router = APIRouter(prefix="/api/remote", tags=["remote"])
manage = require("engines.manage")


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    except ssh.SSHError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


def _host(connection_id: str) -> dict[str, Any]:
    """The connection row of an SSH host; 404 for unknown ids, 400 for cloud accounts."""
    conn = store.get_connection(connection_id)
    hosts.present(connection_id)  # rejects connections that are not SSH hosts
    return conn


def _pins(connection_id: str) -> dict[str, str]:
    return {r: pin["fingerprint"] for r in hosts.ROLES if (pin := store.get_host_key(connection_id, r))}


def _public_worker(worker: dict[str, Any] | None) -> dict[str, Any] | None:
    """The worker record without where its components live and which port, database and user they use; the verification checks keep their result and a scrubbed detail."""
    if worker is None:
        return None
    components = {name: {k: v for k, v in c.items() if k in ("installed", "version", "engine")} for name, c in (worker.get("components") or {}).items()}
    verified = worker.get("last_verified")
    if verified:
        verified = {**verified, "checks": [{**c, "detail": config_view.scrub(c.get("detail") or "")} for c in verified.get("checks") or []]}
    return {**worker, "components": components, "last_verified": verified}


def shown(p: dict[str, Any], host: dict[str, Any]) -> dict[str, Any]:
    """A host as the caller may see it: where it is (address, port, user, bastion) and how this server signs in to it are for people who manage engines."""
    if config_view.holds(p, "engines.manage"):
        return host
    return config_view.redact(host, drop=("address", "port", "user", "auth_method", "trust_on_first_use"), blank={"bastion": None, "worker": _public_worker(host["worker"])}, text=("state_detail",))


# ---------------------------------------------------------------- hosts and host keys

class BastionIn(BaseModel):
    host: str
    port: int = 22
    user: str = ""


class ScanIn(BaseModel):
    host: str
    port: int = 22
    bastion: BastionIn | None = None


class PinIn(BaseModel):
    role: Literal["target", "bastion"] = "target"
    fingerprint: str
    replace: bool = False


@router.get("/hosts", **paged("hosts", ident=("id",)))
def list_hosts(p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        return {"hosts": [shown(p, h) for h in hosts.list_hosts()]}


@router.post("/hosts/scan")
def scan_unsaved(body: ScanIn, p: dict[str, Any] = Depends(manage)):
    with _errors():
        return {"keys": hosts.scan_unsaved(body.host, body.port, body.bastion.model_dump() if body.bastion else None)}


@router.get("/hosts/{connection_id}")
def get_host(connection_id: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        return shown(p, hosts.present(connection_id))


@router.post("/hosts/{connection_id}/hostkey/scan")
def scan_host(connection_id: str, p: dict[str, Any] = Depends(manage)):
    with _errors():
        _host(connection_id)
        return {"keys": hosts.scan(connection_id)}


@router.post("/hosts/{connection_id}/hostkey/pin")
def pin_host_key(connection_id: str, body: PinIn, p: dict[str, Any] = Depends(manage)):
    with _errors():
        conn = _host(connection_id)
        try:
            action, details = hosts.pin(connection_id, body.role, body.fingerprint, body.replace, p["username"])
        except (StoreError, ssh.SSHError) as e:
            audit(p, "host.pin", "connection", connection_id, conn["name"], {"role": body.role, "fingerprint": body.fingerprint, "error": str(e)}, outcome="failed")
            raise
        audit(p, action, "connection", connection_id, conn["name"], details)
        return hosts.present(connection_id)


@router.delete("/hosts/{connection_id}/hostkey")
def unpin_host_key(connection_id: str, role: Literal["target", "bastion"] = "target", p: dict[str, Any] = Depends(manage)):
    with _errors():
        conn = _host(connection_id)
        details = hosts.unpin(connection_id, role)
        audit(p, "host.unpin", "connection", connection_id, conn["name"], details)
        return hosts.present(connection_id)


@router.post("/hosts/{connection_id}/test")
def test_host(connection_id: str, p: dict[str, Any] = Depends(manage)):
    with _errors():
        conn = _host(connection_id)
        before = _pins(connection_id)
        result = hosts.test(connection_id)
        for role, fp in _pins(connection_id).items():  # trust-on-first-use pinned a key during this connect
            if before.get(role) != fp:
                audit(p, "host.pin", "connection", connection_id, conn["name"],
                      {"role": role, "fingerprint": fp, "mode": "tofu", "trigger": "test connection with trust on first use"})
        audit(p, "host.test", "connection", connection_id, conn["name"],
              {"ok": result["ok"], "code": result["code"], "latency_ms": result["latency_ms"], **({} if result["ok"] else {"detail": result["detail"][:300]})},
              outcome="success" if result["ok"] else "failed")
        return result


# ---------------------------------------------------------------- bootstrap and verification

class BootstrapIn(BaseModel):
    components: list[str]
    postgres_port: int | None = None
    spark_mode: Literal["local", "standalone"] | None = None


def _run_of(connection_id: str, run_id: int, offset: int = 0) -> dict[str, Any]:
    poll = store.get_run(run_id, offset)
    if poll["run"]["connection_id"] != connection_id:
        raise HTTPException(status_code=404, detail="bootstrap run not found")
    return poll


@router.post("/hosts/{connection_id}/bootstrap")
def start_bootstrap(connection_id: str, body: BootstrapIn, p: dict[str, Any] = Depends(manage)):
    with _errors():
        conn = _host(connection_id)
        compute_policy.enforce("engine.configure", compute_policy.host_attrs(conn, components=body.components), resource_id=connection_id)
        options = {k: v for k, v in (("postgres_port", body.postgres_port), ("spark_mode", body.spark_mode)) if v is not None}
        return {"run_id": bootstrap.start(connection_id, body.components, options, p["username"])}


@router.get("/hosts/{connection_id}/bootstrap", **bounded("store.list_runs returns the newest 20 bootstrap runs of the host (limit=20 default, never raised by this route)"))
def list_bootstraps(connection_id: str, p: dict[str, Any] = Depends(manage)):
    with _errors():
        _host(connection_id)
        return {"runs": store.list_runs(connection_id)}


@router.get("/hosts/{connection_id}/bootstrap/{run_id}")
def poll_bootstrap(connection_id: str, run_id: int, offset: int = 0, p: dict[str, Any] = Depends(manage)):
    with _errors():
        _host(connection_id)
        return _run_of(connection_id, run_id, max(0, offset))


@router.post("/hosts/{connection_id}/bootstrap/{run_id}/cancel")
def cancel_bootstrap(connection_id: str, run_id: int, p: dict[str, Any] = Depends(manage)):
    with _errors():
        _host(connection_id)
        _run_of(connection_id, run_id)
        bootstrap.cancel(run_id)
        return {"ok": True}


@router.post("/hosts/{connection_id}/verify")
def verify_host(connection_id: str, p: dict[str, Any] = Depends(manage)):
    with _errors():
        conn = _host(connection_id)
        try:
            result = bootstrap.verify(connection_id, p["username"])
        except StoreError as e:
            audit(p, "host.verify", "connection", connection_id, conn["name"], {"error": str(e)}, outcome="failed")
            raise
        audit(p, "host.verify", "connection", connection_id, conn["name"], {"ok": result["ok"], "failed": [c["name"] for c in result["checks"] if not c["ok"]]},
              outcome="success" if result["ok"] else "failed")
        return result


@router.get("/hosts/{connection_id}/dbt-profiles", **bounded("at most 2 generated profiles (duckdb, postgres_on_host)"))
def dbt_profiles(connection_id: str, p: dict[str, Any] = Depends(manage)):
    with _errors():
        _host(connection_id)
        return {"profiles": bootstrap.dbt_profiles(connection_id)}


# ---------------------------------------------------------------- tunnels

class TunnelIn(BaseModel):
    remote_host: str = Field(min_length=1)
    remote_port: int = Field(ge=1, le=65535)


def _tunnel(t: ssh.Tunnel) -> dict[str, Any]:
    return {"id": t.id, "local_host": "127.0.0.1", "local_port": t.local_port, "remote_host": t.remote_host, "remote_port": t.remote_port,
            "opened_at": t.opened_at, "purpose": t.purpose, "connections": t.connections}


@router.get("/hosts/{connection_id}/tunnels", **paged("tunnels", ident=("id",)))
def list_tunnels(connection_id: str, p: dict[str, Any] = Depends(manage)):
    with _errors():
        _host(connection_id)
        return {"tunnels": [_tunnel(t) for t in sorted(ssh.tunnels(connection_id), key=lambda t: (t.opened_at, t.id))]}


@router.post("/hosts/{connection_id}/tunnels")
def open_tunnel(connection_id: str, body: TunnelIn, p: dict[str, Any] = Depends(manage)):
    with _errors():
        _host(connection_id)
        return _tunnel(ssh.open_tunnel(connection_id, body.remote_host.strip(), body.remote_port, "manual"))


@router.delete("/hosts/{connection_id}/tunnels/{tunnel_id}")
def close_tunnel(connection_id: str, tunnel_id: str, p: dict[str, Any] = Depends(manage)):
    with _errors():
        _host(connection_id)
        ssh.close_tunnel(connection_id, tunnel_id)
        return {"ok": True}


# ---------------------------------------------------------------- engine

@router.post("/hosts/{connection_id}/engine")
def register_engine(connection_id: str, p: dict[str, Any] = Depends(manage)):
    with _errors():
        conn = _host(connection_id)
        compute_policy.enforce("engine.configure", compute_policy.host_attrs(conn, engine="postgres", components=["postgres"]), resource_id=connection_id)
        if not hosts.capabilities(connection_id)["postgres"]:
            raise Conflict(f"Host {conn['name']} has no PostgreSQL worker. Bootstrap the postgres component first.")
        remote_postgres.refresh(connection_id)
        audit(p, "host.engine.register", "connection", connection_id, conn["name"], {"engine": remote_postgres.engine_name(conn["name"])})
        return hosts.present(connection_id)


@router.delete("/hosts/{connection_id}/engine")
def unregister_engine(connection_id: str, p: dict[str, Any] = Depends(manage)):
    with _errors():
        conn = _host(connection_id)
        remote_postgres.unregister(connection_id)
        audit(p, "host.engine.unregister", "connection", connection_id, conn["name"], {"engine": remote_postgres.engine_name(conn["name"])})
        return hosts.present(connection_id)


# ---------------------------------------------------------------- job targets

@router.get("/targets", **paged("targets", ident=("id",)))
def targets(p: dict[str, Any] = Depends(current_principal)):
    """Hosts a job can run on: those with a dbt, DuckDB or PostgreSQL worker, or a reachable shell."""
    with _errors():
        out = []
        for h in hosts.list_hosts():
            c = h["capabilities"]
            if c["dbt"] or c["duckdb"] or c["postgres"] or (c["shell"] and c["ready"]):
                out.append({"id": h["id"], "name": h["name"], "capabilities": c})
        return {"targets": out}
