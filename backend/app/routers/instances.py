# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Instances across every connected cloud: regions, machine types, images, launch, power actions, cost estimates."""
import ipaddress
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Literal, TypeVar

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import config_view
from app.cloud import hosts, keys, providers, ssh
from app.cloud.providers.base import Instance, LaunchSpec, Provider, ProviderError
from app.cloud.vault import redact
from app.governance import compute_policy
from app.pagination_routes import bounded, paged
from app.routers.settings import audit, current_principal, require
from app.stores import cloud as store
from app.stores.settings import StoreError

log = logging.getLogger("lakehouse.cloud")
router = APIRouter(prefix="/api/instances", tags=["instances"])
manage = require("engines.manage")

HOURS_PER_MONTH = 730
T = TypeVar("T")
_cache: dict[tuple, tuple[float, Any]] = {}
_cache_lock = threading.Lock()
CACHE_SECONDS = 300
_STATUS = {"auth": 400, "permission": 403, "not_found": 404, "invalid": 422, "quota": 429, "network": 502, "unsupported": 400, "api": 400}


def _cloud(connection_id: str) -> tuple[dict[str, Any], Provider]:
    try:
        conn = store.get_connection(connection_id)
    except StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    if conn["provider"] == "custom":
        raise HTTPException(status_code=400, detail=f"'{conn['name']}' is an SSH host, not a cloud account; it has no instances to list")
    return conn, providers.build(connection_id)


def _call(connection_id: str, fn: Callable[[], T]) -> T:
    """Run provider code and turn failures into HTTP errors with the provider's own message."""
    try:
        return fn()
    except ProviderError as e:
        raise HTTPException(status_code=_STATUS.get(e.code, 400), detail=redact(str(e), store.secret_values(connection_id))) from e
    except StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    except Exception as e:  # noqa: BLE001 - SDK and transport errors the provider did not translate
        log.error("provider call failed for %s: %s", connection_id, type(e).__name__)
        raise HTTPException(status_code=502, detail=redact(f"{type(e).__name__}: {e}", store.secret_values(connection_id))) from e


def _cached(key: tuple, fn: Callable[[], T]) -> T:
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    value = fn()
    with _cache_lock:
        _cache[key] = (now, value)
    return value


def forget_connection(connection_id: str) -> None:
    with _cache_lock:
        for k in [k for k in _cache if k[1] == connection_id]:
            del _cache[k]


# ---------------------------------------------------------------- catalogs

@router.get("/regions", **bounded("a cloud provider region catalogue, cached per connection; not user data"))
def regions(connection: str, p: dict[str, Any] = Depends(current_principal)):
    conn, prov = _cloud(connection)
    items = _call(connection, lambda: _cached(("regions", connection), prov.regions))
    return {"label": prov.info.location_label, "regions": [vars(r) for r in items]}


@router.get("/types", **bounded("a cloud provider machine type catalogue for one region, cached; not user data"))
def machine_types(connection: str, region: str, p: dict[str, Any] = Depends(current_principal)):
    conn, prov = _cloud(connection)
    items = _call(connection, lambda: _cached(("types", connection, region), lambda: prov.machine_types(region)))
    return {"types": [vars(t) for t in items]}


@router.get("/images", **bounded("a cloud provider image catalogue for one region, cached; not user data"))
def images(connection: str, region: str, p: dict[str, Any] = Depends(current_principal)):
    conn, prov = _cloud(connection)
    items = _call(connection, lambda: _cached(("images", connection, region), lambda: prov.images(region)))
    return {"images": [vars(i) for i in items], "ssh_user": prov.ssh_user(next((i.id for i in items if i.default), None))}


@router.get("/estimate")
def estimate(connection: str, region: str, type: str, p: dict[str, Any] = Depends(current_principal)):
    conn, prov = _cloud(connection)
    listed = _call(connection, lambda: _cached(("types", connection, region), lambda: prov.machine_types(region)))
    currency = next((t.currency for t in listed if t.id == type), "USD")
    hourly = _call(connection, lambda: prov.price_hourly(region, type))
    if hourly is None:
        return {"hourly": None, "daily": None, "monthly": None, "currency": currency,
                "note": f"{prov.info.label} does not publish a price for this machine type through its API. Storage, traffic and IP charges are never included."}
    return {"hourly": hourly, "daily": round(hourly * 24, 4), "monthly": round(hourly * HOURS_PER_MONTH, 2), "currency": currency,
            "note": f"Instance only, {HOURS_PER_MONTH} hours per month, on-demand price. Storage, traffic and IP charges are not included."}


@router.get("/my-ip")
def my_ip(p: dict[str, Any] = Depends(manage)):
    """Public address of the machine running this API, to prefill the firewall source range of a launch. Needs `engines.manage`, like the launch itself: the address is the server's, not every signed-in person's."""
    try:
        r = httpx.get("https://checkip.amazonaws.com", timeout=5)
        r.raise_for_status()
        ip = r.text.strip()
        ipaddress.ip_address(ip)
    except (httpx.HTTPError, ValueError) as e:
        raise HTTPException(status_code=502, detail=f"could not detect this machine's public address: {e}") from e
    return {"ip": ip}


# ---------------------------------------------------------------- listing

def _present(conn: dict[str, Any], inst: Instance, links: dict[str, str]) -> dict[str, Any]:
    return {**inst.dict(), "connection_id": conn["id"], "connection_name": conn["name"], "provider": conn["provider"],
            "host_id": links.get(inst.id)}


def _sync_hosts(conn: dict[str, Any], instances: list[Instance]) -> dict[str, str]:
    """Hosts we registered at launch follow the instance: fill in or update the address the cloud reports now."""
    links: dict[str, str] = {}
    by_instance = {h["source"]["instance_id"]: h for h in store.list_connections("custom")
                   if h["source"] and h["source"].get("connection_id") == conn["id"]}
    for inst in instances:
        host = by_instance.get(inst.id)
        if not host:
            continue
        links[inst.id] = host["id"]
        if inst.public_ip and host["config"].get("host") != inst.public_ip and inst.state == "running":
            store.set_config_value(host["id"], "host", inst.public_ip)
    return links


@router.get("", **paged("instances", ident=("connection_id", "id")))
def list_instances(connection: str = "all", region: str | None = None, state: str | None = None, managed: bool = False,
                   q: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    conns = [c for c in store.list_connections() if c["provider"] != "custom" and (connection == "all" or c["id"] == connection)]
    if connection != "all" and not conns:
        raise HTTPException(status_code=404, detail="connection not found")
    out: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    def one(conn: dict[str, Any]) -> tuple[dict[str, Any], list[Instance] | str]:
        try:
            prov = providers.build(conn["id"])
            return conn, prov.list_instances(region or None, managed_only=managed)
        except ProviderError as e:
            return conn, redact(str(e), store.secret_values(conn["id"]))
        except Exception as e:  # noqa: BLE001
            log.error("listing instances failed for %s: %s", conn["id"], type(e).__name__)
            return conn, redact(f"{type(e).__name__}: {e}", store.secret_values(conn["id"]))

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(conns)))) as pool:
        results = list(pool.map(one, conns))
    needle = (q or "").lower()
    sees_addresses = config_view.holds(p, "engines.manage")  # addresses are for people who manage engines (config_view): a search must not probe them either
    for conn, res in results:
        if isinstance(res, str):
            errors.append({"connection_id": conn["id"], "connection_name": conn["name"], "message": res if sees_addresses else config_view.scrub(res)})
            continue
        links = _sync_hosts(conn, res)
        for inst in res:
            if state and inst.state != state:
                continue
            if managed and not inst.managed:
                continue
            if needle and needle not in f"{inst.name} {inst.id} {(inst.public_ip or '') if sees_addresses else ''} {inst.machine_type}".lower():
                continue
            out.append(config_view.for_caller(p, "engines.manage", _present(conn, inst, links), blank={"public_ip": None, "private_ip": None}))
    out.sort(key=lambda i: (i["connection_name"].lower(), i["name"].lower(), i["connection_id"], i["id"]))
    return {"instances": out, "errors": errors}


# ---------------------------------------------------------------- launch and actions

class LaunchIn(BaseModel):
    connection_id: str
    name: str
    region: str
    machine_type: str
    image: str | None = None
    disk_gb: int = Field(default=30, ge=8, le=4000)
    allowed_cidr: str
    extra_ports: list[int] = []
    ssh_private_key: str | None = Field(default=None, description="Existing private key to use; a new ed25519 key is generated when absent")
    ssh_passphrase: str | None = None
    register_host: bool = True


def _check_launch(body: LaunchIn) -> str:
    try:
        store.check_name(body.name)
    except StoreError as e:
        raise HTTPException(status_code=422, detail=f"instance name: {e}") from e
    try:
        net = ipaddress.ip_network(body.allowed_cidr.strip(), strict=False)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"allowed source range is not a valid address or CIDR: {e}") from e
    if net.version != 4:
        raise HTTPException(status_code=422, detail="allowed source range must be an IPv4 address or CIDR")
    for port in body.extra_ports:
        if not 1 <= port <= 65535:
            raise HTTPException(status_code=422, detail=f"port {port} is outside 1-65535")
    return str(net)


def _register_host(conn: dict[str, Any], inst: Instance, user: str, private_key: str, passphrase: str | None, p: dict[str, Any]) -> str:
    base = re.sub(r"[^A-Za-z0-9_.-]", "-", inst.name)[:56] or "host"
    name, n = base, 1
    while store.find_by_name(name):
        n += 1
        name = f"{base}-{n}"
    config = {"host": inst.public_ip or "", "port": 22, "username": user, "auth_method": "key", "trust_on_first_use": True}
    secrets = {"private_key": private_key, **({"passphrase": passphrase} if passphrase else {})}
    source = {"connection_id": conn["id"], "connection_name": conn["name"], "provider": conn["provider"], "region": inst.region, "instance_id": inst.id}
    host = store.create_connection(name, "custom", config, secrets, p["username"], status="unverified", source=source,
                                   detail="Registered at launch. The host key is pinned on first connection.")
    return host["id"]


@router.post("/launch")
def launch(body: LaunchIn, p: dict[str, Any] = Depends(manage)):
    conn, prov = _cloud(body.connection_id)
    cidr = _check_launch(body)
    compute_policy.enforce(
        "instance.launch",
        {"name": body.name, "provider": conn["provider"], "region": body.region, "instance_type": body.machine_type, "disk_gb": body.disk_gb},
        lazy={"est_cost_per_hour": lambda: _call(body.connection_id, lambda: prov.price_hourly(body.region, body.machine_type)) or 0})
    if body.ssh_private_key:
        try:
            private, public = body.ssh_private_key.strip() + "\n", keys.public_line(body.ssh_private_key, body.ssh_passphrase)
        except keys.InvalidKey as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    else:
        private, public = keys.generate_keypair()
    spec = LaunchSpec(name=body.name, region=body.region, machine_type=body.machine_type, image=body.image or None,
                      disk_gb=body.disk_gb, ssh_public_key=public, allowed_cidr=cidr,
                      extra_ports=sorted({x for x in body.extra_ports if x != 22}))
    details = {"connection": conn["name"], "provider": conn["provider"], "region": body.region, "machine_type": body.machine_type,
               "image": body.image, "disk_gb": body.disk_gb, "allowed_cidr": cidr, "extra_ports": spec.extra_ports}
    try:
        inst = _call(body.connection_id, lambda: prov.launch(spec))
    except HTTPException as e:
        audit(p, "instance.launch", "instance", None, body.name, {**details, "error": e.detail}, outcome="failed")
        raise
    forget_connection(body.connection_id)
    host_id = _register_host(conn, inst, inst.ssh_user or prov.ssh_user(body.image), private, body.ssh_passphrase, p) if body.register_host else None
    audit(p, "instance.launch", "instance", inst.id, inst.name, {**details, "host_id": host_id})
    return {"instance": _present(conn, inst, {inst.id: host_id} if host_id else {}), "host_id": host_id}


class ActionIn(BaseModel):
    connection_id: str
    region: str
    instance_id: str
    action: Literal["start", "stop", "reboot", "terminate"]
    confirm: bool = False


@router.post("/action")
def action(body: ActionIn, p: dict[str, Any] = Depends(manage)):
    conn, prov = _cloud(body.connection_id)
    if body.action == "terminate" and not body.confirm:
        raise HTTPException(status_code=409, detail="terminating an instance deletes it and its disk; resend with confirm=true")
    current = _call(body.connection_id, lambda: prov.get_instance(body.region, body.instance_id))
    details = {"connection": conn["name"], "region": body.region, "previous_state": current.state}
    try:
        _call(body.connection_id, lambda: getattr(prov, body.action)(body.region, body.instance_id))
    except HTTPException as e:
        audit(p, f"instance.{body.action}", "instance", body.instance_id, current.name, {**details, "error": e.detail}, outcome="failed")
        raise
    linked = store.hosts_for_instance(body.connection_id, body.instance_id)
    if body.action == "terminate":
        for h in linked:
            hosts.remove(h["id"], p, reason="instance terminated")
        details["removed_hosts"] = [h["name"] for h in linked]
    elif body.action in ("stop", "reboot"):
        for h in linked:
            ssh.close_all(h["id"])
    audit(p, f"instance.{body.action}", "instance", body.instance_id, current.name, details)
    forget_connection(body.connection_id)
    try:
        fresh = _call(body.connection_id, lambda: prov.get_instance(body.region, body.instance_id))
    except HTTPException:
        fresh = current
        fresh.state = "terminating" if body.action == "terminate" else fresh.state
    links = {} if body.action == "terminate" else _sync_hosts(conn, [fresh])
    return _present(conn, fresh, links)
