# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sign in with a passkey alone (no typed username): the browser's autofill list ("conditional UI") or the "Use a passkey" button. The passkey proves
possession and, because user verification is required, the person too, so it replaces both the password and the second factor. Mounted by `routers/auth.py`."""
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.account import policies
from app.auth import common, mfa, store
from app.stores import settings as settings_store

router = APIRouter()


def _allowed(request: Request) -> None:
    common.same_site_ok(request)
    common.enabled_or_400()
    if not policies.login_methods()["passkey"]:
        raise HTTPException(status_code=403, detail="Passkey sign-in is turned off for this account")
    common.throttle(f"ip|{common.client_ip(request)}", 60, "Too many failed sign-in attempts. Try again in {wait} seconds.")


@router.post("/passkey/signin/options")
def signin_options(request: Request):
    _allowed(request)
    try:
        return mfa.passkey_signin_options(request.headers["origin"])
    except mfa.MfaError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


class SigninBody(BaseModel):
    token: str = Field(max_length=2000)
    credential: dict[str, Any]


@router.post("/passkey/signin")
def signin(body: SigninBody, request: Request, response: Response):
    _allowed(request)
    ip_key = f"ip|{common.client_ip(request)}"
    try:
        pid = mfa.verify_passkey_signin(body.token, body.credential, request.headers["origin"])
        user = settings_store.get_principal(pid, "user")
        if not user["active"]:
            raise mfa.MfaError("This passkey is not recognised")
    except (mfa.MfaError, settings_store.StoreError) as e:
        store.record_failure(ip_key)
        settings_store.record_audit("passkey", "auth.login", "user", outcome="failed", details={"method": "passkey", "reason": "bad passkey"})
        raise HTTPException(status_code=401, detail=str(e) if isinstance(e, mfa.MfaError) else "This passkey is not recognised") from e
    common.start_session(request, response, user, "passkey")
    settings_store.record_audit(user["username"], "auth.login", "user", user["id"], user["username"], {"method": "passkey"}, actor_id=user["id"])
    return common.view(user)
