# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Password lifecycle routes that need no session: the strength check, "forgot password" and the reset link. Plus the two administrator actions
around them (hand over a reset link, require a new password at the next sign-in). Mounted by `routers/auth.py`.

Reset tokens are random, kept only as SHA-256 hashes, single use, valid for 30 minutes, and only the newest link of a person works. "Forgot
password" answers the same way, and does the same work, whether or not the address has an account."""
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.account import policies
from app.auth import common, invites, mailer, passwords, rbac_admin, store
from app.routers.settings import admin, audit
from app.stores import settings as settings_store

router = APIRouter()

RESET_MINUTES = 30
GONE = "This link is no longer valid. Request a new password reset email."


def _find_user(username: str) -> dict[str, Any] | None:
    name = username.strip().lower()
    return next((p for p in settings_store.list_principals("user") if p["username"].lower() == name), None)


class CheckBody(BaseModel):
    password: str = Field(max_length=1000)
    email: str | None = Field(None, max_length=320)


@router.post("/password/check")
def check_password(body: CheckBody, request: Request):
    """Public. Strength of a password and the account's rules it would break, for the meter on the reset, invitation and setup pages. The password is
    judged in memory and never stored or logged. `ok` False means the server would refuse it."""
    ip = common.client_ip(request)
    common.throttle(f"pwcheck|{ip}", 600)
    store.record_failure(f"pwcheck|{ip}")
    report = passwords.all_problems(body.password, body.email or "", check_breach=True)
    return {"score": report["score"], "label": report["label"], "ok": not report["problems"], "problems": report["problems"], "suggestions": report["suggestions"],
            "min_length": report["min_length"], "breached": report["breached"]}


class ForgotBody(BaseModel):
    email: str = Field(max_length=320)


@router.post("/password/forgot")
def forgot_password(body: ForgotBody, request: Request):
    """Public. Always {"ok": true}. When the address belongs to an active account with a password and an email server exists, a reset link goes out."""
    common.same_site_ok(request)
    common.enabled_or_400()
    ip = common.client_ip(request)
    common.throttle(f"forgot-ip|{ip}", 10, "Too many reset requests. Try again in {wait} seconds.")
    store.record_failure(f"forgot-ip|{ip}")
    email = body.email.strip().lower()
    key = f"forgot|{email}"
    limited = store.throttled(key, 3) > 0  # a fourth request for one address in ten minutes is dropped without saying so
    store.record_failure(key)
    user = _find_user(email)
    mail_ok = mailer.configured()
    eligible = bool(user and user["active"] and store.get_hash(user["id"]) is not None and mail_ok and not limited)
    token, digest = invites.new_token()
    # The same writes happen for every address, so the time taken does not tell an existing account from an unknown one.
    store.create_reset_token(user["id"] if eligible and user else "-", digest, RESET_MINUTES * 60 if eligible else 0, ip)
    if eligible and user:
        mailer.send_later(user["username"], *mailer.reset_message(mailer.link(f"/reset-password/{token}"), RESET_MINUTES))
    settings_store.record_audit(email[:200] or "unknown", "auth.password.forgot", "user", user["id"] if user else None, outcome="success" if eligible else "ignored",
                                details={"emailed": eligible, "mail_server": mail_ok})
    return {"ok": True}


class TokenBody(BaseModel):
    token: str = Field(max_length=200)


def _token_user(token: str, request: Request, *, use: bool) -> dict[str, Any]:
    ip = common.client_ip(request)
    common.throttle(f"reset|{ip}", 20)
    digest = invites.hash_token(token)
    pid = store.consume_reset_token(digest) if use else store.peek_reset_token(digest)
    try:
        user = settings_store.get_principal(pid, "user") if pid else None
    except settings_store.StoreError:
        user = None
    if user is None or not user["active"]:
        store.record_failure(f"reset|{ip}")
        raise HTTPException(status_code=410, detail=GONE)
    return user


@router.post("/password/reset/check")
def reset_check(body: TokenBody, request: Request):
    user = _token_user(body.token, request, use=False)
    return {"valid": True, "email_hint": common.mask_email(user["username"])}


class ResetBody(BaseModel):
    token: str = Field(max_length=200)
    password: str = Field(max_length=1000)


@router.post("/password/reset")
def reset_password(body: ResetBody, request: Request):
    """Public, proven by the emailed token. The token is used up only once the new password passes the policy, so a weak first try can be corrected.
    Every session and trusted device of the person ends; the second factor, if any, is still asked at the next sign-in."""
    common.same_site_ok(request)
    common.enabled_or_400()
    user = _token_user(body.token, request, use=False)
    problem = passwords.check_policy(body.password, user["username"], display_name=user["display_name"], principal_id=user["id"])
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    if store.consume_reset_token(invites.hash_token(body.token)) != user["id"]:
        raise HTTPException(status_code=410, detail=GONE)
    store.set_password(user["id"], passwords.hash_password(body.password), history=policies.password_policy()["history"])
    store.revoke_principal_sessions(user["id"])
    store.revoke_trusted_devices(user["id"])
    store.clear_failures(f"user|{user['username'].lower()}")
    settings_store.record_audit(user["username"], "auth.password.reset", "user", user["id"], user["username"], {"via": "emailed link"}, actor_id=user["id"])
    address = mailer.audience(user)
    if address:
        mailer.send_later(address, *mailer.password_changed_message(common.when()))
    return {"ok": True}


# ---------------------------------------------------------------- administrators

@router.post("/users/{pid}/reset-link")
def create_reset_link(pid: str, p: dict[str, Any] = Depends(admin)):
    """Admin: a reset link to hand over yourself (for an account whose owner cannot receive email). Same rules as the emailed one, and the same standing as for
    setting the password: the link signs in as that person."""
    try:
        target = settings_store.get_principal(pid, "user")
        if pid != p["id"]:
            rbac_admin.guard_target(p, pid, "create a reset link for")
    except settings_store.StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    if store.get_hash(pid) is None:
        raise HTTPException(status_code=409, detail="This account has no local password (it signs in through single sign-on)")
    token, digest = invites.new_token()
    store.create_reset_token(pid, digest, RESET_MINUTES * 60, None)
    audit(p, "auth.password.reset_link", "user", pid, target["username"])
    return {"link": mailer.link(f"/reset-password/{token}"), "expires_at": int(time.time()) + RESET_MINUTES * 60}


class RequiredBody(BaseModel):
    required: bool


@router.post("/users/{pid}/password-change-required")
def password_change_required(pid: str, body: RequiredBody, p: dict[str, Any] = Depends(admin)):
    """Admin: make the person choose a new password at their next sign-in (or take the requirement away)."""
    try:
        target = settings_store.get_principal(pid, "user")
        if pid != p["id"]:
            rbac_admin.guard_target(p, pid, "change the password rules of")
    except settings_store.StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    if not store.set_must_change(pid, body.required):
        raise HTTPException(status_code=409, detail="This account has no local password")
    audit(p, "auth.password.require_change", "user", pid, target["username"], {"required": body.required})
    return {"ok": True}
