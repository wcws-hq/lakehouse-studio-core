# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What the sign-in routes share: the Origin check, starting a session (cookie, sign-in history, new-device notice), trusted-device cookies and
the user view the web app receives."""
import logging
import secrets
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, Request, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.account import access, policies
from app.auth import config, mailer, rbac, store, useragent
from app.auth.middleware import make_session_cookie, origin_ok
from app.stores import renames
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")

TRUST_COOKIE = "lh_td"
TRUST_PATH = "/api/auth/"


def headers(request: Request) -> dict[str, str]:
    return {k.lower(): v for k, v in request.headers.items()}


def secure(request: Request) -> bool:
    return config.cookie_secure(request.url.scheme)


def client_ip(request: Request) -> str:
    """The caller's address for every per-address control (throttles, setup, recovery, invitations, passkeys). `app.clientip` resolved it once at the edge of the
    control-plane proxy (a trusted proxy's header, else the TCP peer), so this only reads it."""
    return request.client.host if request.client else "?"


def same_site_ok(request: Request) -> None:
    """Login, setup and logout change state without a session yet, so they get the Origin check too."""
    if config.enabled() and not origin_ok(headers(request), request.scope):
        raise HTTPException(status_code=403, detail="Cross-site request blocked: the Origin header is missing or not allowed")


def enabled_or_400() -> None:
    if not config.enabled():
        raise HTTPException(status_code=400, detail="Authentication is disabled (LAKEHOUSE_AUTH=disabled)")


def throttle(key: str, limit: int, message: str = "Too many attempts. Try again in {wait} seconds.") -> None:
    """429 with Retry-After while `key` is over `limit` counted events in the throttle window."""
    wait = store.throttled(key, limit)
    if wait:
        raise HTTPException(status_code=429, detail=message.format(wait=wait), headers={"Retry-After": str(wait)})


def view(p: dict[str, Any]) -> dict[str, Any]:
    perms = rbac.effective_permissions(p["id"])
    return {"id": p["id"], "username": p["username"], "display_name": p["display_name"] or p["username"],
            "roles": [r["name"] for r in p["roles"]], "groups": [g["name"] for g in p["groups"]], "permissions": perms,
            "has_password": store.get_hash(p["id"]) is not None, "mfa_enabled": store.mfa_enabled(p["id"]),
            "mfa_enrollment_required": access.mfa_enrollment_required(p["id"]), "password_change_required": store.must_change_password(p["id"]),
            "is_account_admin": access.is_account_admin(p)}


def mask_email(address: str) -> str:
    local, _, domain = address.partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"


def when() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def start_session(request: Request, response: Response, principal: dict[str, Any], method: str) -> str:
    """Create the session and its cookie, write the sign-in history and, for a browser this account has not signed in from before, a notice (in the
    web app and, when an email server exists, by email)."""
    ua = request.headers.get("user-agent")
    ip = client_ip(request)
    sid, _ = store.create_session(principal["id"], method, ua, ip)
    response.set_cookie(config.SESSION_COOKIE, make_session_cookie(sid), max_age=policies.session_absolute_seconds(), httponly=True,
                        samesite="lax", secure=secure(request), path="/")
    label = useragent.summarize(ua)["label"]
    try:
        store.remember_address(principal["id"], ip)
        if store.record_login(principal["id"], label, ip, method, "success"):
            store.add_notice(principal["id"], "new_signin", f"New sign-in from {label}. If this was not you, change your password and sign out other sessions.")
            address = mailer.audience(principal)
            if address:
                mailer.send_later(address, *mailer.new_signin_message(label, when()))
    except Exception:  # noqa: BLE001 - history and notices are a courtesy; they must never stop a valid sign-in
        log.exception("could not record the sign-in of %s", principal["id"])
    return sid


def record_failed_login(principal: dict[str, Any], request: Request, method: str) -> None:
    """Failed attempts against a real account appear in that person's own recent sign-in list."""
    try:
        store.record_login(principal["id"], useragent.summarize(request.headers.get("user-agent"))["label"], client_ip(request), method, "failed")
    except Exception:  # noqa: BLE001
        log.exception("could not record a failed sign-in of %s", principal["id"])


# ---------------------------------------------------------------- trusted devices

def _trust_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.secret(), salt="lakehouse-trusted-device")


def trusted_device_id(request: Request, principal_id: str) -> str | None:
    """The id of this browser's trusted-device record for this person when it is still valid, else None. The cookie is signed, bound to the
    person and checked against the stored secret, so it cannot be moved to another account and ends the moment the device is revoked."""
    raw = request.cookies.get(TRUST_COOKIE)
    seconds = policies.trusted_device_seconds()
    if not raw or seconds <= 0:
        return None
    try:
        data = _trust_serializer().loads(raw, max_age=90 * 24 * 3600)
        device_id, pid, secret = str(data["d"]), str(data["p"]), str(data["s"])
    except (BadSignature, KeyError, TypeError):
        return None
    if pid != principal_id or not store.use_trusted_device(principal_id, device_id, secret):
        return None
    return device_id


def current_trusted_device(request: Request, principal_id: str) -> str | None:
    """Like `trusted_device_id` but only reads (the sessions page highlights this browser's record without counting a use)."""
    raw = request.cookies.get(TRUST_COOKIE)
    if not raw:
        return None
    try:
        data = _trust_serializer().loads(raw, max_age=90 * 24 * 3600)
    except (BadSignature, TypeError):
        return None
    return str(data.get("d")) if data.get("p") == principal_id else None


def trust_this_device(request: Request, response: Response, principal: dict[str, Any]) -> None:
    seconds = policies.trusted_device_seconds()
    if seconds <= 0:
        return
    secret = secrets.token_urlsafe(32)
    device_id = store.add_trusted_device(principal["id"], secret, useragent.summarize(request.headers.get("user-agent"))["label"], client_ip(request), seconds)
    response.set_cookie(TRUST_COOKIE, _trust_serializer().dumps({"d": device_id, "p": principal["id"], "s": secret}), max_age=seconds, httponly=True,
                        samesite="lax", secure=secure(request), path=TRUST_PATH)


# ---------------------------------------------------------------- changing a person's email

def rename_user(pid: str, email: str, display_name: str | None = None) -> tuple[dict[str, Any], str, list[str]]:
    """Give a person a new sign-in email: the identity database in one transaction, then the name strings kept in the control directory and every environment's
    stores (`stores/renames.py`). Returns the person afterwards, the old email, and the files that could not be rewritten (empty normally; repeating the same
    change finishes them). The email is normalized and checked here, so every caller gets the same rules."""
    new = settings_store.normalize_email(email)
    old = settings_store.rename_principal(pid, new, display_name)
    failed: list[str] = []
    if old.lower() != new:
        _, failed = renames.propagate(old, new)
    return settings_store.get_principal(pid), old, failed


def now() -> int:
    return int(time.time())
