# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Invitation routes: administrators create, list, resend and revoke (`admin.manage`); the invited person looks up and accepts through the
one-time link (public, proven by the token). Mounted by `routers/auth.py`."""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.account import assignments, policies
from app.auth import branding, common, discovery, invites, mailer, passwords, store
from app.pagination_routes import paged
from app.routers.settings import admin, audit
from app.stores import settings as settings_store

router = APIRouter()

GONE = "This invitation is no longer valid. Ask the person who invited you for a new one."


def _names(ids: list[str], rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    by_id = {r["id"]: r["name"] for r in rows}
    return [{"id": i, "name": by_id.get(i, "(deleted)")} for i in ids]


def _view(i: dict[str, Any], roles: list[dict[str, Any]], groups: list[dict[str, Any]]) -> dict[str, Any]:
    return {"id": i["id"], "email": i["email"], "status": i["status"], "roles": _names(i["role_ids"], roles), "groups": _names(i["group_ids"], groups),
            "workspaces": i["workspaces"], "created_at": i["created_at"], "created_by": i["created_by_name"], "expires_at": i["expires_at"],
            "last_sent_at": i["last_sent_at"], "email_sent": i["email_sent"], "send_error": i["send_error"], "accepted_at": i["accepted_at"]}


@router.get("/invites", **paged("items"))
def list_invites(status: str | None = None, _p: dict[str, Any] = Depends(admin)):
    if status not in (None, "pending", "accepted", "expired", "revoked"):
        raise HTTPException(status_code=400, detail="status must be pending, accepted, expired or revoked")
    roles, groups = settings_store.list_roles(), settings_store.list_groups()
    return {"items": [_view(i, roles, groups) for i in store.list_invites(status)], "mail_configured": mailer.configured()}


class InviteBody(BaseModel):
    emails: list[str] = Field(min_length=1, max_length=invites.MAX_EMAILS)
    role_ids: list[str] = Field(default_factory=list, max_length=50)
    group_ids: list[str] = Field(default_factory=list, max_length=50)
    workspaces: list[str] = Field(default_factory=list, max_length=50)
    expires_days: int | None = Field(None, ge=1, le=30)
    note: str = Field("", max_length=500)


class BulkBody(BaseModel):
    csv: str = Field(max_length=200_000)
    role_ids: list[str] = Field(default_factory=list, max_length=50)
    group_ids: list[str] = Field(default_factory=list, max_length=50)
    workspaces: list[str] = Field(default_factory=list, max_length=50)
    expires_days: int | None = Field(None, ge=1, le=30)


def _grants(p: dict[str, Any], role_ids: list[str], group_ids: list[str], workspaces: list[str]) -> tuple[list[str], list[str], list[str]]:
    try:
        grants = invites.check_grants(role_ids, group_ids, workspaces)
        invites.vet(p, *grants)
    except invites.InviteError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except settings_store.StoreError as e:  # the creator may not hand this out (403), or it needs a second administrator (409)
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    return grants


def _issue(p: dict[str, Any], rows: list[dict[str, Any]], note: str, expires_days: int | None) -> dict[str, Any]:
    """`rows`: {email, role_ids, group_ids, workspaces, error}. Creates what is valid, sends the emails, and answers one result per row."""
    try:
        expires_at = invites.expiry_for(expires_days)
    except invites.InviteError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    results: list[dict[str, Any]] = []
    made: list[tuple[dict[str, Any], str, int]] = []
    seen: set[str] = set()
    for r in rows:
        out: dict[str, Any] = {"email": r["email"], "ok": False, "error": None, "invite_id": None, "link": None, "email_sent": False, "email_error": None}
        results.append(out)
        try:
            if r.get("error"):
                raise invites.InviteError(r["error"])
            email = invites.clean_email(r["email"])
            out["email"] = email
            if email in seen:
                raise invites.InviteError("This address appears twice")
            seen.add(email)
            roles, groups, workspaces = _grants(p, r["role_ids"], r["group_ids"], r["workspaces"])
            invite, token = invites.create(email, roles, groups, workspaces, note, p, expires_at)
        except invites.InviteError as e:
            out["error"] = str(e)
            continue
        except HTTPException as e:
            out["error"] = str(e.detail)
            continue
        out.update(ok=True, invite_id=invite["id"], link=invites.invite_url(token))
        made.append((invite, token, len(results) - 1))
        audit(p, "invite.create", "invite", invite["id"], email, {"roles": roles, "groups": groups, "workspaces": workspaces, "expires_at": expires_at})
    sent = invites.deliver_all([(i, t) for i, t, _ in made])
    for (_, _, idx), (ok, error) in zip(made, sent):
        results[idx].update(email_sent=ok, email_error=error)
        if ok:
            results[idx]["link"] = None  # the person has it by email; the administrator does not need the secret link
    return {"items": results, "mail_configured": mailer.configured()}


@router.post("/invites")
def create_invites(body: InviteBody, p: dict[str, Any] = Depends(admin)):
    roles, groups, workspaces = _grants(p, body.role_ids, body.group_ids, body.workspaces)
    return _issue(p, [{"email": e, "role_ids": roles, "group_ids": groups, "workspaces": workspaces} for e in body.emails], body.note, body.expires_days)


@router.post("/invites/bulk")
def create_invites_bulk(body: BulkBody, p: dict[str, Any] = Depends(admin)):
    roles, groups, workspaces = _grants(p, body.role_ids, body.group_ids, body.workspaces)
    role_names = {r["name"].lower(): r["id"] for r in settings_store.list_roles()}
    group_names = {g["name"].lower(): g["id"] for g in settings_store.list_groups()}
    try:
        rows = invites.parse_csv(body.csv, role_names, group_names)
    except invites.InviteError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not rows:
        raise HTTPException(status_code=400, detail="The file has no rows")
    merged = [{**r, "role_ids": list(dict.fromkeys([*roles, *r["role_ids"]])), "group_ids": list(dict.fromkeys([*groups, *r["group_ids"]])),
               "workspaces": list(dict.fromkeys([*workspaces, *r["workspaces"]]))} for r in rows]
    return _issue(p, merged, "", body.expires_days)


@router.post("/invites/{invite_id}/resend")
def resend_invite(invite_id: str, p: dict[str, Any] = Depends(admin)):
    """A new link and a new expiry; the earlier link stops working."""
    invite = store.get_invite(invite_id)
    if invite is None:
        raise HTTPException(status_code=404, detail="Invitation not found")
    if invite["status"] not in ("pending", "expired"):
        raise HTTPException(status_code=409, detail=f"This invitation is {invite['status']} and cannot be sent again")
    token, digest = invites.new_token()
    expires_at = invites.expiry_for(None)
    if not store.rotate_invite(invite_id, digest, expires_at):  # an expired invitation is revived here, a revoked or accepted one is not
        raise HTTPException(status_code=409, detail="This invitation cannot be sent again")
    fresh = store.get_invite(invite_id) or invite
    sent, error = invites.deliver(fresh, token)
    audit(p, "invite.resend", "invite", invite_id, invite["email"], {"expires_at": expires_at, "emailed": sent})
    return {"link": None if sent else invites.invite_url(token), "email_sent": sent, "email_error": error}


@router.delete("/invites/{invite_id}")
def revoke_invite(invite_id: str, p: dict[str, Any] = Depends(admin)):
    invite = store.get_invite(invite_id)
    if invite is None:
        raise HTTPException(status_code=404, detail="Invitation not found")
    if not store.revoke_invite(invite_id):
        raise HTTPException(status_code=409, detail=f"This invitation is {invite['status']} and cannot be revoked")
    audit(p, "invite.revoke", "invite", invite_id, invite["email"])
    return {"ok": True}


# ---------------------------------------------------------------- the invited person (public, proven by the link)

def _lookup(token: str, request: Request) -> dict[str, Any]:
    ip = common.client_ip(request)
    common.throttle(f"invite|{ip}", 20, "Too many attempts. Try again in {wait} seconds.")
    invite = store.invite_by_token(invites.hash_token(token)) if 10 <= len(token) <= 200 else None
    if invite is None or invite["status"] != "pending":
        store.record_failure(f"invite|{ip}")
        raise HTTPException(status_code=404, detail=GONE)
    return invite


@router.get("/invites/{token}")
def invite_details(token: str, request: Request):
    """Public. What the invitation page shows before anything is typed. A wrong, used, revoked or expired link all answer the same 404."""
    invite = _lookup(token, request)
    roles = {r["id"]: r["name"] for r in settings_store.list_roles()}
    return {"email": invite["email"], "org_name": branding.public_view()["org_name"], "invited_by": invite["created_by_name"], "expires_at": invite["expires_at"],
            "roles": [roles[r] for r in invite["role_ids"] if r in roles], "sso": discovery.connection_for(invite["email"]),
            "password_allowed": policies.login_methods()["password"]}


class AcceptBody(BaseModel):
    password: str = Field(max_length=1000)
    display_name: str | None = Field(None, max_length=100)


@router.post("/invites/{token}/accept")
def accept_invite(token: str, body: AcceptBody, request: Request, response: Response):
    common.same_site_ok(request)
    common.enabled_or_400()
    invite = _lookup(token, request)
    email = invite["email"]
    if not policies.login_methods()["password"]:
        raise HTTPException(status_code=403, detail="Password sign-in is turned off. Use single sign-on to accept this invitation.")
    if any(p["username"].lower() == email for p in settings_store.list_principals("user")):
        raise HTTPException(status_code=409, detail="This address already has an account. Sign in instead.")
    try:
        invites.recheck(invite)  # the creator may no longer be allowed to hand out what it grants
    except invites.InviteError as e:
        store.revoke_invite(invite["id"])
        settings_store.record_audit(email, "invite.accept", "invite", invite["id"], email, {"refused": str(e)}, "denied")
        raise HTTPException(status_code=404, detail=GONE) from e
    problem = passwords.check_policy(body.password, email, display_name=(body.display_name or ""))
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    name = (body.display_name or "").strip() or email.split("@")[0]
    try:
        roles = {r["id"] for r in settings_store.list_roles()}
        groups = {g["id"] for g in settings_store.list_groups()}
        user = settings_store.create_principal("user", email, name[:settings_store.TEXT_MAX], [r for r in invite["role_ids"] if r in roles], [g for g in invite["group_ids"] if g in groups])
    except settings_store.StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    if not store.accept_invite(invite["id"], user["id"]):
        settings_store.delete_principal(user["id"], "user")  # somebody used the link a moment earlier
        raise HTTPException(status_code=404, detail=GONE)
    store.set_password(user["id"], passwords.hash_password(body.password), history=policies.password_policy()["history"])
    names = [r["name"] for r in settings_store.list_roles() if r["id"] in invite["role_ids"]]
    for slug in invite["workspaces"]:
        if names:
            try:
                assignments.assign(slug, user["id"], names, invite["created_by_name"])
            except Exception:  # noqa: BLE001 - a workspace deleted since the invitation was sent must not block the account
                continue
    user = settings_store.get_principal(user["id"])
    common.start_session(request, response, user, "password")
    audit(user, "invite.accept", "user", user["id"], email, {"invite_id": invite["id"], "invited_by": invite["created_by_name"]})
    return common.view(user)
