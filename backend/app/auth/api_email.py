# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Changing your own sign-in email from Profile. With an email server the new address gets a confirmation link (the change happens when it is opened
while signed in to the account, so whoever asks must control the new mailbox); without one the change needs your password. Accounts that have a password are
asked for it either way, so a stolen browser session cannot move an account to another mailbox. Browser sessions only. Mounted by `routers/auth.py`."""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth import common, invites, mailer, passwords, store
from app.auth.api_sessions import session_user
from app.auth.middleware import session_id_from
from app.routers.settings import audit
from app.stores import settings as settings_store

router = APIRouter()

CONFIRM_MINUTES = 60
GONE = "This link is no longer valid. Ask for a new confirmation email from your profile."


class ChangeBody(BaseModel):
    email: str = Field(max_length=320)
    current_password: str | None = Field(None, max_length=1000)


def _apply(p: dict[str, Any], email: str, request: Request, via: str) -> dict[str, Any]:
    try:
        user, old, unrewritten = common.rename_user(p["id"], email)
    except settings_store.StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    store.revoke_principal_sessions(p["id"], keep=session_id_from(common.headers(request)))  # other browsers sign in again with the new email
    store.revoke_trusted_devices(p["id"])
    audit(user, "auth.email.change", "user", p["id"], user["username"], {"from": old, "to": user["username"], "via": via, **({"unrewritten": unrewritten} if unrewritten else {})})
    previous = mailer.audience({"username": old})
    if previous:
        mailer.send_later(previous, *mailer.email_changed_notice(user["username"], common.when()))
    return common.view(user)


@router.post("/email/change")
def change_email(body: ChangeBody, request: Request, p: dict[str, Any] = Depends(session_user)):
    """Ask to sign in with a different email. `{"status": "confirmation_sent"}` when an email server exists (open the link in the message to finish), else
    `{"status": "changed", "user": ...}` at once. Other sessions and trusted devices end when the change is made."""
    key = f"pw|{p['id']}"  # shared with the other password confirmations: a stolen session cannot be used to guess the password
    common.throttle(key, store.THROTTLE_MAX, "Too many failed attempts. Try again in {wait} seconds.")
    try:
        email = settings_store.normalize_email(body.email)
    except settings_store.StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    if email == p["username"].lower():
        raise HTTPException(status_code=400, detail="That is already your email")
    stored = store.get_hash(p["id"])
    mail = mailer.configured()
    if stored is None and not mail:
        raise HTTPException(status_code=400, detail="This account has no password to confirm the change with, and no email server is set up. Ask an administrator.")
    if stored is not None and not passwords.verify_password(body.current_password or "", stored):
        store.record_failure(key)
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    store.clear_failures(key)
    if settings_store.username_in_use(email, except_id=p["id"]):
        raise HTTPException(status_code=409, detail=f"{email} is already used by another account")
    if not mail:
        return {"status": "changed", "user": _apply(p, email, request, "password")}
    token, digest = invites.new_token()
    store.create_email_change(p["id"], digest, email, CONFIRM_MINUTES * 60)
    sent, error = mailer.send(email, *mailer.email_change_message(mailer.link(f"/confirm-email/{token}"), CONFIRM_MINUTES))
    if not sent:
        raise HTTPException(status_code=502, detail=f"The confirmation email could not be sent: {error}")
    audit(p, "auth.email.request", "user", p["id"], p["username"], {"to": email})
    return {"status": "confirmation_sent", "email": email}


class ConfirmBody(BaseModel):
    token: str = Field(max_length=200)


@router.post("/email/confirm")
def confirm_email(body: ConfirmBody, request: Request, p: dict[str, Any] = Depends(session_user)):
    """Finish a change started by `/email/change`: the link from the confirmation email, opened while signed in to the same account. Works once."""
    common.throttle(f"emailchg|{p['id']}", 10)
    email = store.consume_email_change(invites.hash_token(body.token), p["id"])
    if email is None:
        store.record_failure(f"emailchg|{p['id']}")
        raise HTTPException(status_code=410, detail=GONE)
    return _apply(p, email, request, "confirmation email")
