# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Secrets manager API (/api/secrets): metadata, versions, rollback, access, the audited admin reveal and the notebook kernel's `secrets.get`.

Responses carry metadata only. The one route that returns a clear value to a person is `POST /{id}/reveal` (administrators, audited, rate limited);
the one that returns it to code is `POST /use`, which accepts only the credential of a running notebook kernel. See docs/secrets.md.
"""
from contextlib import contextmanager
from typing import Any, Iterator, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.auth import config as auth_config
from app.auth import rbac
from app.pagination_routes import paged
from app.routers.settings import audit, current_principal, require
from app import secrets_manager
from app.secrets_manager import access
from app.secrets_manager.ratelimit import SlidingWindow
from app.stores import ml as ml_store
from app.stores import secrets as store

router = APIRouter(prefix="/api/secrets", tags=["secrets"])

REVEAL_LIMIT = 5  # reveals per administrator per window
REVEAL_WINDOW_SECONDS = 60
_reveals = SlidingWindow(REVEAL_LIMIT, REVEAL_WINDOW_SECONDS)
NO_STORE = {"Cache-Control": "no-store"}
HIDDEN = "\u2022\u2022\u2022\u2022"


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except store.SecretsError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e


def _hint(hint: str, p: dict[str, Any]) -> str:
    """The masked marker of a value. The last characters of a long value are shown only to the people who can reveal it (administrators): everyone else with CAN_READ sees bullets."""
    return hint if access.is_admin(p) else HIDDEN


def _view(s: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    """The secret as the API shows it: names, versions and use, never a value."""
    mine = s["scope"] == "user" and s["owner_id"] == p.get("id")
    return {
        "id": s["id"], "scope": s["scope"], "key": s["key"], "reference": s["reference"], "description": s["description"], "hint": _hint(s["hint"], p),
        "current_version": s["current_version"], "version_count": s["version_count"],
        "created_at": s["created_at"], "created_by": s["created_by"], "updated_at": s["updated_at"], "updated_by": s["updated_by"],
        "last_used_at": s["last_used_at"], "last_used_by": s["last_used_by"], "last_used_context": s["last_used_context"],
        "mine": mine, "can_use": access.holds(p, s, access.USE), "can_manage": access.holds(p, s, access.MANAGE),
        "access_entries": 0 if s["scope"] == "user" else len(rbac.share_entries(access.KIND, s["id"])),
    }


class SecretCreate(BaseModel):
    scope: Literal["workspace", "env", "user"]
    key: str
    value: str
    description: str = Field("", max_length=1000)


class SecretUpdate(BaseModel):
    value: str | None = None
    description: str | None = Field(None, max_length=1000)
    comment: str = Field("", max_length=store.MAX_COMMENT)


class RollbackIn(BaseModel):
    version: int = Field(ge=1)
    comment: str = Field("", max_length=store.MAX_COMMENT)


class RevealIn(BaseModel):
    note: str = Field(min_length=3, max_length=500)
    version: int | None = Field(None, ge=1)


class UseIn(BaseModel):
    ref: str = Field(max_length=300)
    context: str = Field("", max_length=200)


@router.get("", **paged("items"))
def list_secrets(scope: Literal["workspace", "env", "user"] | None = None, usable: bool = False, q: str | None = None,
                 p: dict[str, Any] = Depends(require("secrets.read"))):
    """The secrets the caller may read. `usable=true` narrows to the ones they may reference from a run (the reference picker)."""
    with _errors():
        rows = store.list_secrets(scope)
    needle = (q or "").strip().lower()
    out = []
    for s in rows:
        if usable and s["scope"] == "user" and s["owner_id"] != p.get("id"):
            continue  # a user secret resolves only for its owner, whoever is looking
        if not access.holds(p, s, access.USE if usable else access.READ):
            continue
        if needle and needle not in f"{s['key']} {s['description']}".lower():
            continue
        out.append(_view(s, p))
    return {"items": out}


@router.post("", status_code=201)
def create_secret(body: SecretCreate, p: dict[str, Any] = Depends(require("secrets.manage"))):
    if body.scope == "workspace" and not access.is_admin(p):
        raise HTTPException(status_code=403, detail="Only administrators create workspace secrets, which every environment can reach")
    with _errors():
        s = store.create(body.scope, body.key, body.value, body.description, p["username"], p["id"], p["id"] if body.scope == "user" else None)
    if s["scope"] != "user":  # closed by default: the creator (and administrators) until the access list says otherwise
        ml_store.replace_acl(access.KIND, s["id"], [{"principal_kind": "user", "principal_id": p["id"], "level": access.MANAGE}])
    audit(p, "secret.create", "secret", s["id"], f"{s['scope']}/{s['key']}", {"scope": s["scope"], "version": 1})
    return _view(s, p)


@router.post("/use")
def use_secret(body: UseIn, request: Request, p: dict[str, Any] = Depends(current_principal)):
    """`secrets.get("env/name")` inside a notebook cell. Needs the running kernel's own credential, so a session or token cannot fetch values
    this way; the identity is the person whose cell is running, who needs CAN_USE on the secret."""
    if auth_config.enabled() and getattr(request.state, "auth_via", None) != "kernel":
        raise HTTPException(status_code=403, detail="Secrets are handed only to a running notebook or job kernel")
    try:
        scope, key = secrets_manager.parse(body.ref)
        value = secrets_manager.use(scope, key, p, body.context.strip() or "notebook")
    except secrets_manager.ResolutionError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    return JSONResponse({"value": value}, headers=NO_STORE)


@router.get("/{secret_id}")
def get_secret(secret_id: str, p: dict[str, Any] = Depends(require("secrets.read"))):
    return _view(access.require(p, secret_id, access.READ), p)


@router.patch("/{secret_id}")
def update_secret(secret_id: str, body: SecretUpdate, p: dict[str, Any] = Depends(require("secrets.manage"))):
    """A new `value` becomes a new version (the old ones stay). Changing only the description writes no version."""
    s = access.require(p, secret_id, access.MANAGE)
    if body.value is None and body.description is None:
        raise HTTPException(status_code=422, detail="Send a new value or a new description")
    with _errors():
        if body.description is not None and body.description.strip() != s["description"]:
            s = store.update_description(secret_id, body.description, p["username"])
        if body.value is not None:
            s = store.add_version(secret_id, body.value, p["username"], body.comment)
            audit(p, "secret.update", "secret", secret_id, f"{s['scope']}/{s['key']}", {"version": s["current_version"], "comment": body.comment.strip()})
    return _view(s, p)


@router.delete("/{secret_id}")
def delete_secret(secret_id: str, p: dict[str, Any] = Depends(require("secrets.manage"))):
    s = access.require(p, secret_id, access.MANAGE)
    with _errors():
        store.delete(secret_id)
    ml_store.delete_acl(access.KIND, secret_id)
    audit(p, "secret.delete", "secret", secret_id, f"{s['scope']}/{s['key']}", {"scope": s["scope"], "versions": s["version_count"]})
    return {"deleted": secret_id}


@router.get("/{secret_id}/versions", **paged("items", ident=("version",)))
def list_versions(secret_id: str, p: dict[str, Any] = Depends(require("secrets.read"))):
    access.require(p, secret_id, access.READ)
    with _errors():
        return {"items": [{**v, "hint": _hint(v["hint"], p)} for v in store.versions(secret_id)]}


@router.post("/{secret_id}/rollback")
def rollback_secret(secret_id: str, body: RollbackIn, p: dict[str, Any] = Depends(require("secrets.manage"))):
    """Makes an older value current by writing a new version that carries it; history is kept."""
    access.require(p, secret_id, access.MANAGE)
    with _errors():
        s = store.rollback(secret_id, body.version, p["username"], body.comment)
    audit(p, "secret.rollback", "secret", secret_id, f"{s['scope']}/{s['key']}", {"restored_version": body.version, "version": s["current_version"]})
    return _view(s, p)


@router.post("/{secret_id}/reveal")
def reveal_secret(secret_id: str, body: RevealIn, p: dict[str, Any] = Depends(current_principal)):
    """The clear value, to an administrator who gives a reason. Audited (the note and version, never the value) and limited to
    REVEAL_LIMIT reveals per administrator per minute. Nobody else gets a value from this API."""
    if not access.is_admin(p):
        audit(p, "secret.reveal", "secret", secret_id, None, {"reason": "not an administrator"}, "denied")
        raise HTTPException(status_code=403, detail="Only administrators can reveal a secret value")
    wait = _reveals.hit(p["id"])
    if wait:
        audit(p, "secret.reveal", "secret", secret_id, None, {"reason": "rate limited"}, "denied")
        raise HTTPException(status_code=429, detail=f"At most {REVEAL_LIMIT} reveals per minute. Try again in {wait} seconds.", headers={"Retry-After": str(wait)})
    with _errors():
        s = store.get(secret_id)
        value, version = store.read_value(secret_id, body.version)
    audit(p, "secret.reveal", "secret", secret_id, f"{s['scope']}/{s['key']}", {"note": body.note.strip(), "version": version})
    return JSONResponse({"value": value, "version": version}, headers=NO_STORE)
