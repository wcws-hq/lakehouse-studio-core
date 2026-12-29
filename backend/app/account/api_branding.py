# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Account console: the sign-in logo and the account mail server (the one that sends invitations, reset links and sign-in notices).

The texts and colors of the branding are ordinary account settings (`api_settings.py`); this module holds what does not fit a JSON value. The logo is
decoded and re-encoded by `app.auth.branding`, never served as uploaded. The mail server uses the notification service's Apprise `mailto(s)` URL and
vault, in the control directory, so it works for the sign-in pages whichever environment is running.
"""
import re
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from app.account.deps import account_admin
from app.auth import branding
from app.notify import service
from app.stores import account as store

router = APIRouter()

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$")


@router.put("/branding/logo")
async def upload_logo(request: Request, file: UploadFile = File(...), p: dict[str, Any] = Depends(account_admin)):
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > branding.MAX_UPLOAD_BYTES + 64 * 1024:
        raise HTTPException(status_code=413, detail="The logo must be at most 1 MiB")
    data = await file.read(branding.MAX_UPLOAD_BYTES + 1)
    try:
        view = branding.save_logo(data)
    except branding.LogoError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    store.audit(p["username"], "account.branding.logo", "account", None, {"bytes": view["bytes"]})
    return view


@router.delete("/branding/logo")
def delete_logo(p: dict[str, Any] = Depends(account_admin)):
    branding.remove_logo()
    store.audit(p["username"], "account.branding.logo_remove", "account", None, {})
    return branding.logo_view()


@router.get("/mail-server")
def get_mail_server(_p: dict[str, Any] = Depends(account_admin)):
    return service.mail_server_status()


class MailServerBody(BaseModel):
    url: str = Field(min_length=8, max_length=2000)


@router.put("/mail-server")
def put_mail_server(body: MailServerBody, p: dict[str, Any] = Depends(account_admin)):
    try:
        out = service.set_mail_server(body.url)
    except ValueError as e:
        raise store.Invalid(str(e)) from e
    store.audit(p["username"], "account.mail_server.set", "account", None, {"masked": out["masked"]})
    return out


@router.delete("/mail-server")
def delete_mail_server(p: dict[str, Any] = Depends(account_admin)):
    out = service.set_mail_server(None)
    store.audit(p["username"], "account.mail_server.remove", "account", None, {})
    return out


class TestBody(BaseModel):
    to: str = Field(max_length=254)


@router.post("/mail-server/test")
def test_mail_server(body: TestBody, p: dict[str, Any] = Depends(account_admin)):
    """Send one message to `to` through the saved mail server and report what the server said."""
    address = body.to.strip()
    if not _EMAIL.match(address):
        raise store.Invalid("Enter a valid email address")
    name = branding.product_name()
    ok, error = service.send_email(address, f"{name} test email", f"This is a test message from {name}. Your account email server works.", "info")
    store.audit(p["username"], "account.mail_server.test", "account", None, {"to": address}, outcome="success" if ok else "failed")
    return {"ok": ok, "error": None if ok else error}
