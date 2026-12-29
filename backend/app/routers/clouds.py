# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Connections registry: cloud accounts (AWS, Google Cloud, Azure, DigitalOcean, Hetzner, Linode, Vultr) and SSH hosts."""
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app import secrets_manager
from app.auth import config_view
from app.cloud import hosts, providers
from app.cloud.providers.base import ProviderError, Validation
from app.cloud.vault import redact
from app.governance import compute_policy
from app.pagination_routes import bounded, paged
from app.routers import instances
from app.routers.settings import audit, current_principal, require
from app.stores import cloud as store
from app.stores.settings import StoreError

log = logging.getLogger("lakehouse.cloud")
router = APIRouter(prefix="/api/clouds", tags=["clouds"])
manage = require("engines.manage")


def _present(conn: dict[str, Any]) -> dict[str, Any]:
    info = providers.info(conn["provider"])
    return {**{k: v for k, v in conn.items() if not k.startswith("host_")}, "label": info.label, "service": info.service, "kind": info.kind,
            "location_label": info.location_label}


PUBLIC_CONFIG = ("region", "zone", "location")  # where a connection works: what the instance pages group by; everything else in its settings (endpoints, hosts, accounts, projects) is for managers


def _shown(p: dict[str, Any], conn: dict[str, Any]) -> dict[str, Any]:
    """A connection as the caller may see it: its settings, the hints of its stored secrets, the identity it signs in as and the status detail are for people who manage
    engines. Everybody else gets the name, provider, status, region and whether each secret is set."""
    out = _present(conn)
    if config_view.holds(p, "engines.manage"):
        return out
    return config_view.redact(out, blank={"config": {k: v for k, v in out["config"].items() if k in PUBLIC_CONFIG}, "identity": None,
                                          "secrets": {k: {"set": s["set"]} for k, s in out["secrets"].items()}}, text=("status_detail",))


def _fail(e: Exception, *secret_maps: dict[str, Any]) -> HTTPException:
    if isinstance(e, StoreError):
        return HTTPException(status_code=e.status, detail=str(e))
    if isinstance(e, ProviderError):
        return HTTPException(status_code=422 if e.code == "invalid" else 400, detail=redact(str(e), *secret_maps))
    raise e


def _check_references(config: dict[str, Any], secrets: dict[str, Any], p: dict[str, Any]) -> None:
    """Secret references are accepted in secret fields only, and only for secrets the person saving the form may use."""
    if secrets_manager.contains(config):
        raise HTTPException(status_code=422, detail="Secret references ({{secrets/...}}) are accepted in secret fields only")
    try:
        secrets_manager.check_usable(secrets, p)
    except secrets_manager.ResolutionError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


def _run_validation(provider_id: str, values: dict[str, Any], principal: dict[str, Any]) -> Validation:
    """Real read-only API call with the submitted credentials; secret references in them resolve for `principal` first. Never raises: failures
    come back as ok=False."""
    try:
        values = secrets_manager.resolve(values, principal, "cloud connection form")
    except secrets_manager.ResolutionError as e:
        return Validation(False, None, str(e), code="secret")
    secrets = {k: v for k, v in values.items() if k in providers.secret_keys(provider_id) and isinstance(v, str)}
    try:
        return providers.build_from_values(provider_id, values).validate()
    except ProviderError as e:
        return Validation(False, None, redact(str(e), secrets), code=e.code)
    except Exception as e:  # noqa: BLE001 - SDK and transport errors the provider did not translate
        log.error("validation of %s credentials failed: %s", provider_id, type(e).__name__)
        return Validation(False, None, redact(f"{type(e).__name__}: {e}", secrets), code="api")


def _status(v: Validation) -> str:
    return "valid" if v.ok and v.verified else "invalid" if not v.ok else "unverified"


class ValidateIn(BaseModel):
    provider: str
    values: dict[str, Any]
    connection_id: str | None = None  # blank secrets fall back to this saved connection's


def _merged(provider_id: str, values: dict[str, Any], connection_id: str | None) -> dict[str, Any]:
    """Submitted values with blank secrets filled from the saved connection."""
    merged = dict(values)
    if connection_id:
        saved = store.get_connection(connection_id)
        if saved["provider"] != provider_id:
            raise ProviderError("provider cannot change on an existing connection", "invalid")
        stored = {**saved["config"], **store.secret_values(connection_id)}
        for k, v in stored.items():
            if merged.get(k) in (None, ""):
                merged[k] = v
    return merged


@router.get("/providers", **bounded("fixed registry of the cloud providers this build knows, defined in code"))
def list_providers(p: dict[str, Any] = Depends(current_principal)):
    return {"providers": [i.dict() for i in providers.infos()]}


@router.post("/validate")
def validate_unsaved(body: ValidateIn, p: dict[str, Any] = Depends(manage)):
    try:
        values = _merged(body.provider, body.values, body.connection_id)
        config, secrets = providers.split_values(body.provider, values)
        _check_references(config, secrets, p)
        providers.check_required(body.provider, config, secrets)
    except (ProviderError, StoreError) as e:
        raise _fail(e) from e
    v = _run_validation(body.provider, values, p)
    return {"ok": v.ok, "verified": v.verified, "identity": v.identity, "detail": v.detail, "warnings": v.warnings, "code": v.code}


@router.get("", **paged("connections"))
def list_connections(provider: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    rows = sorted(store.list_connections(provider), key=lambda c: (c["name"].encode().lower(), c["name"]))  # the store sorts by name without case; the name is unique, so this order is total
    return {"connections": [_shown(p, c) for c in rows]}


@router.get("/{connection_id}")
def get_connection(connection_id: str, p: dict[str, Any] = Depends(current_principal)):
    try:
        return _shown(p, store.get_connection(connection_id))
    except StoreError as e:
        raise _fail(e) from e


class ConnectionIn(BaseModel):
    name: str
    provider: str
    values: dict[str, Any]
    verify: bool = True  # prove the credentials with a real API call before saving


class ConnectionPatch(BaseModel):
    name: str | None = None
    values: dict[str, Any] = {}
    verify: bool = True


@router.post("")
def create_connection(body: ConnectionIn, p: dict[str, Any] = Depends(manage)):
    compute_policy.enforce("cloud.connect", {"name": body.name, "provider": body.provider})
    try:
        config, secrets = providers.split_values(body.provider, body.values)
        _check_references(config, secrets, p)
        providers.check_required(body.provider, config, secrets)
        store.check_name(body.name)
        status, identity, detail = "unverified", None, "Credentials have not been checked."
        if body.verify:
            v = _run_validation(body.provider, body.values, p)
            if not v.ok:
                audit(p, "connection.create", "connection", None, body.name, {"provider": body.provider, "error": v.detail}, outcome="failed")
                raise HTTPException(status_code=400, detail=v.detail)
            status, identity, detail = _status(v), v.identity, v.detail
        conn = store.create_connection(body.name, body.provider, config, secrets, p["username"], status, identity, detail)
    except (ProviderError, StoreError) as e:
        raise _fail(e, body.values) from e
    audit(p, "connection.create", "connection", conn["id"], conn["name"], {"provider": conn["provider"], "status": conn["status"]})
    return _present(conn)


@router.put("/{connection_id}")
def update_connection(connection_id: str, body: ConnectionPatch, p: dict[str, Any] = Depends(manage)):
    try:
        conn = store.get_connection(connection_id)
        pid = conn["provider"]
        stored_config, stored_secrets = conn["config"], store.secret_values(connection_id, stored=True)  # stored form: a reference stays a reference
        config, secrets = providers.split_values(pid, body.values)
        _check_references(config, secrets, p)
        new_config = {**stored_config, **config}
        new_secrets = {**stored_secrets, **secrets}
        for f in providers.info(pid).fields:  # a cleared (blank) plain field means "remove", blank secrets mean "keep"
            if not f.secret and f.key in body.values and body.values[f.key] in (None, ""):
                new_config.pop(f.key, None)
        providers.check_required(pid, new_config, new_secrets)
        v: Validation | None = _run_validation(pid, {**new_config, **new_secrets}, p) if body.verify else None
        if v and not v.ok:
            audit(p, "connection.update", "connection", connection_id, conn["name"], {"error": v.detail}, outcome="failed")
            raise HTTPException(status_code=400, detail=v.detail)
        updated = store.update_connection(connection_id, body.name, new_config, new_secrets)
        if v:
            updated = store.set_validation(connection_id, _status(v), v.identity, v.detail)
        elif new_secrets != stored_secrets or new_config != stored_config:
            updated = store.set_validation(connection_id, "unverified", None, "Settings changed; credentials have not been checked.")
        if pid == "custom":
            _host_changed(conn, updated, new_config, p)
    except (ProviderError, StoreError) as e:
        raise _fail(e, body.values) from e
    instances.forget_connection(connection_id)
    audit(p, "connection.update", "connection", connection_id, updated["name"],
          {"fields": sorted(body.values), "secrets_changed": sorted(k for k in body.values if k in providers.secret_keys(pid) and body.values[k])})
    return _present(updated)


def _host_changed(before: dict[str, Any], after: dict[str, Any], new_config: dict[str, Any], p: dict[str, Any]) -> None:
    """A host that moved to another address is a different machine: its pinned keys no longer apply."""
    moved = [k for k in ("host", "port", "bastion_host", "bastion_port") if before["config"].get(k) != new_config.get(k)]
    hosts.changed(after["id"], reset_keys=bool(moved), renamed=before["name"] != after["name"])
    if moved:
        audit(p, "host.unpin", "connection", after["id"], after["name"], {"reason": "address changed", "fields": moved})


@router.post("/{connection_id}/validate")
def validate_saved(connection_id: str, p: dict[str, Any] = Depends(manage)):
    try:
        conn = store.get_connection(connection_id)
        v = _run_validation(conn["provider"], {**conn["config"], **store.secret_values(connection_id)}, p)
        updated = store.set_validation(connection_id, _status(v), v.identity if v.ok else conn["identity"], v.detail)
    except StoreError as e:
        raise _fail(e) from e
    audit(p, "connection.validate", "connection", connection_id, conn["name"], {"ok": v.ok}, outcome="success" if v.ok else "failed")
    return {**_present(updated), "warnings": v.warnings, "code": v.code}


@router.delete("/{connection_id}")
def delete_connection(connection_id: str, p: dict[str, Any] = Depends(manage)):
    try:
        conn = store.get_connection(connection_id)
        if conn["provider"] == "custom":
            hosts.remove(connection_id, p, reason="connection deleted")
        else:
            store.delete_connection(connection_id)
            instances.forget_connection(connection_id)
    except StoreError as e:
        raise _fail(e) from e
    audit(p, "connection.delete", "connection", connection_id, conn["name"], {"provider": conn["provider"]})
    return {"ok": True}
