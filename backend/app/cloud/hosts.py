# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SSH hosts as the rest of Lakehouse sees them: the Host JSON, capabilities, probes, host key pinning and removal.

A host is a connection with provider "custom". Its live state comes from the SSH pool and the last stored probe;
presenting a host never opens a network connection (only `test`, `scan` and `pin` do).
"""
import logging
import time
from datetime import datetime, timezone
from typing import Any

from app.cloud import ssh
from app.engines import engine_names
from app.engines import remote_postgres
from app.stores import cloud as store
from app.stores.settings import Conflict, Invalid

log = logging.getLogger("lakehouse.hosts")

ROLES = ("target", "bastion")
_ONLINE_FRESH_SECONDS = 900  # a successful probe older than this no longer proves the host is up
_STATE_BY_CODE = {"key_unpinned": "key_unpinned", "key_changed": "key_changed", "auth_failed": "auth_failed", "key_invalid": "auth_failed"}


def _age_seconds(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds()
    except ValueError:
        return None


def _key_view(pin: dict[str, Any] | None) -> dict[str, Any] | None:
    if not pin:
        return None
    return {"key_type": pin["key_type"], "fingerprint": pin["fingerprint"], "pinned_at": pin["pinned_at"], "pinned_by": pin["pinned_by"], "mode": pin["mode"]}


def _bastion(config: dict[str, Any]) -> dict[str, Any] | None:
    if not config.get("bastion_host"):
        return None
    return {"host": config["bastion_host"], "port": int(config.get("bastion_port") or 22), "user": config.get("bastion_username") or ""}


def _state(conn: dict[str, Any]) -> tuple[str, str | None, int | None]:
    """(state, detail, latency_ms) from stored pins, the SSH pool and the last probe. No network."""
    cid, config = conn["id"], conn["config"]
    tofu = config.get("trust_on_first_use") is True
    if not tofu:
        if store.get_host_key(cid, "target") is None:
            return "key_unpinned", "The host key is not pinned yet. Scan it, verify the fingerprint and pin it.", None
        if config.get("bastion_host") and store.get_host_key(cid, "bastion") is None:
            return "key_unpinned", "The bastion host key is not pinned yet. Scan it, verify the fingerprint and pin it.", None
    stored, detail, latency = conn.get("host_state"), conn.get("host_state_detail"), conn.get("host_latency_ms")
    if ssh.pooled(cid) is not None and stored not in ("key_changed",):
        return "online", "SSH session is open", latency
    age = _age_seconds(conn.get("host_checked_at"))
    if stored in (None, "", "unknown"):
        return "unknown", detail or "Not tested yet. Run Test connection.", None
    if stored == "online":
        if age is not None and age <= _ONLINE_FRESH_SECONDS:
            return "online", detail, latency
        return "unknown", f"Last successful test was at {conn.get('host_checked_at')}. Run Test connection to check again.", None
    if stored in ("key_unpinned",):  # the pin exists now (checked above) so this record is stale
        return "unknown", "Host key pinned. Run Test connection.", None
    return stored, detail, None


def _worker_components(cid: str) -> dict[str, Any]:
    return (store.get_worker(cid) or {}).get("components") or {}


def _capabilities(conn: dict[str, Any], state: str, state_detail: str | None) -> dict[str, Any]:
    comps = _worker_components(conn["id"])
    duck = comps.get("duckdb") or {}
    ready = state in ("online", "unknown")
    return {
        "shell": True,
        "dbt": bool(duck.get("installed") and (duck.get("dbt_path") or duck.get("dbt_version"))),
        "duckdb": bool(duck.get("installed")),
        "postgres": bool((comps.get("postgres") or {}).get("installed")),
        "spark": bool((comps.get("spark") or {}).get("installed")),
        "ready": ready,
        "reason": None if ready else (state_detail or state.replace("_", " ")),
    }


def capabilities(connection_id: str) -> dict[str, Any]:
    conn = store.get_connection(connection_id)
    state, detail, _ = _state(conn)
    return _capabilities(conn, state, detail)


def _engine(conn: dict[str, Any]) -> tuple[str | None, str | None]:
    """(engine name, status derived from its tunnel). The status never probes PostgreSQL: ready means the engine's
    tunnel is open over a live SSH session, stopped means no tunnel is open, unreachable means the tunnel outlived its session."""
    name = remote_postgres.engine_name(conn["name"])
    if name not in engine_names():
        return None, None
    if not any(t.purpose == "engine" for t in ssh.tunnels(conn["id"])):
        return name, "stopped"
    return name, "ready" if ssh.pooled(conn["id"]) is not None else "unreachable"


def present(connection_id: str) -> dict[str, Any]:
    conn = store.get_connection(connection_id)
    if conn["provider"] != "custom":
        raise Invalid(f"connection '{conn['name']}' is a cloud account, not an SSH host")
    cfg = conn["config"]
    state, detail, latency = _state(conn)
    engine, engine_status = _engine(conn)
    return {
        "id": conn["id"],
        "name": conn["name"],
        "address": cfg.get("host", ""),
        "port": int(cfg.get("port") or 22),
        "user": cfg.get("username", ""),
        "auth_method": cfg.get("auth_method") or "key",
        "bastion": _bastion(cfg),
        "host_key": _key_view(store.get_host_key(connection_id, "target")),
        "bastion_host_key": _key_view(store.get_host_key(connection_id, "bastion")),
        "trust_on_first_use": cfg.get("trust_on_first_use") is True,
        "state": state,
        "state_detail": detail,
        "latency_ms": latency,
        "checked_at": conn.get("host_checked_at"),
        "status": conn["status"],
        "source": conn["source"],
        "worker": store.get_worker(connection_id),
        "engine": engine,
        "engine_status": engine_status,
        "capabilities": _capabilities(conn, state, detail),
        "created_at": conn["created_at"],
    }


def list_hosts() -> list[dict[str, Any]]:
    return [present(c["id"]) for c in store.list_connections("custom")]


# ---------------------------------------------------------------- host keys

def _scan_entry(role: str, info: ssh.HostKeyInfo, pin: dict[str, Any] | None) -> dict[str, Any]:
    return {"role": role, "type": info.type, "fingerprint": info.fingerprint, "pinned": _key_view(pin),
            "matches": None if pin is None else pin["fingerprint"] == info.fingerprint}


def scan_unsaved(host: str, port: int, bastion: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Key(s) a not-yet-saved host presents. Reaching a target through a bastion needs the bastion's credentials,
    so with a bastion only the bastion's key can be scanned before the host is saved."""
    host = (host or "").strip()
    if not host or any(c.isspace() for c in host) or "://" in host:
        raise Invalid("Host must be a DNS name or an IP address")
    if not 1 <= port <= 65535:
        raise Invalid("Port must be between 1 and 65535")
    if bastion and (bastion.get("host") or "").strip():
        b = ssh.Endpoint(bastion["host"].strip(), int(bastion.get("port") or 22), bastion.get("user") or "")
        return [_scan_entry("bastion", ssh.scan_host_key(b), None)]
    return [_scan_entry("target", ssh.scan_host_key(ssh.Endpoint(host, port, "")), None)]


def scan(connection_id: str) -> list[dict[str, Any]]:
    """Fresh scan of a saved host (and its bastion). The target behind a bastion is only scanned through a pinned,
    matching bastion key, because that needs a login on the bastion."""
    target = ssh.target_for(connection_id)
    if target.bastion is None:
        return [_scan_entry("target", ssh.scan_host_key(target.endpoint), store.get_host_key(connection_id, "target"))]
    bpin = store.get_host_key(connection_id, "bastion")
    entries = [_scan_entry("bastion", ssh.scan_host_key(target.bastion), bpin)]
    if bpin is not None and entries[0]["matches"]:
        seen = ssh.scan_host_key(target.endpoint, target.bastion, bastion_pin=ssh.HostKeyInfo(bpin["key_type"], bpin["fingerprint"], bpin["public_key"]))
        entries.append(_scan_entry("target", seen, store.get_host_key(connection_id, "target")))
    return entries


def pin(connection_id: str, role: str, fingerprint: str, replace: bool, actor: str) -> tuple[str, dict[str, Any]]:
    """Pin the key the server presents right now, but only if it is the fingerprint the user verified.
    Returns (audit action, audit details)."""
    if role not in ROLES:
        raise Invalid("role must be target or bastion")
    target = ssh.target_for(connection_id)
    if role == "bastion" and target.bastion is None:
        raise Invalid("This host has no bastion")
    if role == "bastion":
        seen = ssh.scan_host_key(target.bastion)  # type: ignore[arg-type]
    elif target.bastion is None:
        seen = ssh.scan_host_key(target.endpoint)
    else:
        bpin = store.get_host_key(connection_id, "bastion")
        if bpin is None:
            raise Conflict("Pin the bastion host key first: the host is reached through it")
        seen = ssh.scan_host_key(target.endpoint, target.bastion, bastion_pin=ssh.HostKeyInfo(bpin["key_type"], bpin["fingerprint"], bpin["public_key"]))
    if seen.fingerprint != fingerprint:
        raise Conflict(f"The {role} presented {seen.fingerprint}, not {fingerprint}. Nothing was pinned: the key changed since you scanned it, or you are being intercepted.")
    current = store.get_host_key(connection_id, role)
    if current is not None and current["fingerprint"] == fingerprint:
        return "host.pin", {"role": role, "fingerprint": fingerprint, "mode": current["mode"], "unchanged": True}
    if current is not None and not replace:
        raise Conflict(f"A different {role} key is already pinned ({current['fingerprint']}). Replace it only if the machine was rebuilt: pass replace=true.")
    store.pin_host_key(connection_id, role, seen.type, seen.fingerprint, seen.openssh, "manual", actor)
    ssh.drop_sessions(connection_id)  # sessions authenticated against the old pin must not outlive it
    store.set_host_state(connection_id, "unknown", "Host key pinned. Run Test connection.", None)
    if current is None:
        return "host.pin", {"role": role, "fingerprint": fingerprint, "type": seen.type, "mode": "manual"}
    return "host.repin", {"role": role, "old_fingerprint": current["fingerprint"], "fingerprint": fingerprint, "type": seen.type, "mode": "manual"}


def unpin(connection_id: str, role: str) -> dict[str, Any]:
    """Remove a pin; returns the audit details. Open sessions are closed: they would otherwise outlive their trust."""
    if role not in ROLES:
        raise Invalid("role must be target or bastion")
    store.get_connection(connection_id)
    current = store.get_host_key(connection_id, role)
    if current is None:
        raise Conflict(f"No {role} key is pinned")
    store.unpin_host_key(connection_id, role)
    ssh.close_all(connection_id)
    store.set_host_state(connection_id, "unknown", None, None)
    return {"role": role, "fingerprint": current["fingerprint"]}


# ---------------------------------------------------------------- probe

def test(connection_id: str) -> dict[str, Any]:
    """Real connect plus `uname -sm; id -un` on a fresh, unpooled session. Stores the host state and the connection status."""
    conn = store.get_connection(connection_id)
    target = ssh.target_for(connection_id)
    t0 = time.monotonic()
    try:
        sess = ssh.connect(target)
    except ssh.SSHError as e:
        state = _STATE_BY_CODE.get(e.code, "offline")
        if e.code == "key_changed":
            ssh.drop_sessions(connection_id)  # whatever the pool holds was verified against a key the host no longer presents
        store.set_host_state(connection_id, state, str(e), None)
        store.set_validation(connection_id, "invalid", conn["identity"], str(e))
        return {"ok": False, "code": e.code, "detail": str(e), "latency_ms": None, "uname": None, "user": None}
    latency = round((time.monotonic() - t0) * 1000)
    try:
        res = sess.run("uname -sm; id -un", timeout=20)
    except ssh.SSHError as e:
        store.set_host_state(connection_id, "offline", str(e), None)
        store.set_validation(connection_id, "invalid", conn["identity"], str(e))
        return {"ok": False, "code": e.code, "detail": str(e), "latency_ms": latency, "uname": None, "user": None}
    finally:
        sess.close()
    lines = [ln for ln in res.output.splitlines() if ln.strip()]
    if res.code != 0 or len(lines) < 2:
        detail = f"Connected, but the probe command exited with {res.code}: {res.output.strip()[:300] or 'no output'}"
        store.set_host_state(connection_id, "offline", detail, latency)
        store.set_validation(connection_id, "invalid", conn["identity"], detail)
        return {"ok": False, "code": "channel", "detail": detail, "latency_ms": latency, "uname": None, "user": None}
    uname, user = lines[0].strip(), lines[-1].strip()
    store.set_host_state(connection_id, "online", f"Connected as {user}", latency)
    store.set_validation(connection_id, "valid", f"{user}@{target.endpoint.host}", f"Connected in {latency} ms: {uname}")
    return {"ok": True, "code": None, "detail": f"Connected as {user} in {latency} ms", "latency_ms": latency, "uname": uname, "user": user}


# ---------------------------------------------------------------- lifecycle

def remove(connection_id: str, principal: dict[str, Any] | None, reason: str | None = None) -> None:
    """Delete a host with everything attached to it (engine, tunnels, sessions, pins, worker state). Callers audit."""
    remote_postgres.unregister(connection_id)
    ssh.close_all(connection_id)
    store.delete_connection(connection_id)
    log.info("host %s removed by %s (%s)", connection_id, (principal or {}).get("username", "system"), reason or "no reason given")


def changed(connection_id: str, reset_keys: bool, renamed: bool) -> None:
    """A host's settings changed: drop its sessions and tunnels (they were built from the old settings). When the address
    moved the pins no longer describe the machine, so they and the worker health record are cleared. The engine is re-registered
    in every case because its name and tunnel depend on the host's name and address."""
    ssh.close_all(connection_id)
    if reset_keys:
        for role in ROLES:
            store.unpin_host_key(connection_id, role)
        store.set_host_state(connection_id, "unknown", "The address changed. Pin the new host key and run Test connection.", None)
        worker = store.get_worker(connection_id)
        if worker is not None:
            worker["last_verified"] = None
            store.save_worker(connection_id, worker)
    remote_postgres.refresh(connection_id)
