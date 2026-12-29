# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`/api/access-requests`: the public request-access form of the Forewarden site. No sign-in, no cookie. Served by the control-plane proxy next to `/api/auth/*`
(the instances mount it too, but never receive it from the proxy) and listed in `PUBLIC_PATHS` of the auth middleware.

    GET  /form   {open, token, min_seconds, message}: the signed, timed form token (null while the form is closed)
    (both answer 404 like an unknown route when LAKEHOUSE_PUBLIC_SITE=off, see app.auth.config.public_site_enabled)
    POST ""      one request: 202 with the same body for every well-formed submission (see app.access_requests.service), 400 invalid or token, 403 closed or origin, 413,
                 429 rate_limited (per address, per email, per token, and the daily cap)

Order of the checks matters: Origin, then the body size, then closed, then the per-address limit, and only then the content. The same answer and a padded response time
hide whether an address is already a user. Administrators work the queue through `app/account/api_access_requests.py`.
"""
import asyncio
import json
import random
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from app.access_requests import service, store
from app.account import policies
from app.auth import common, config
from app.auth.middleware import origin_ok
from app.ops import limits

router = APIRouter(prefix="/api/access-requests", tags=["access-requests"])

NO_STORE = {"Cache-Control": "no-store"}
FLOOR_SECONDS = 0.25  # an accepted-looking submission is answered no sooner than this (plus jitter): a new request does a little more work than a refused one
JITTER_SECONDS = 0.04
IP_LIMIT = "10/10 minute"
EMAIL_LIMIT = "3/1 hour"
TOKEN_LIMIT = "6/2 hour"


def _reply(body: dict[str, Any], status: int = 200, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={**NO_STORE, **(headers or {})})


def _limited(retry: int) -> JSONResponse:
    return _reply({"detail": "Too many requests. Try again later.", "code": "rate_limited"}, 429, {"Retry-After": str(retry)})


def _token_error(detail: str) -> JSONResponse:
    return _reply({"detail": detail, "code": "token"}, 400)


def _require_public_site() -> None:
    """With LAKEHOUSE_PUBLIC_SITE=off the form does not exist: the same 404 an unknown route gives, checked before anything else."""
    if not config.public_site_enabled():
        raise HTTPException(404, "Not Found")


@router.get("/form")
def form():
    _require_public_site()
    return _reply(service.form())


async def _read_body(request: Request) -> bytes | None:
    """The body, or None when it is larger than the cap (declared or streamed: a missing or lying Content-Length does not help)."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > service.MAX_BODY_BYTES:
        return None
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > service.MAX_BODY_BYTES:
            return None
    return bytes(raw)


@router.post("")
async def submit(request: Request):
    _require_public_site()
    started = time.monotonic()
    if request.headers.get("origin") and not origin_ok(common.headers(request), request.scope):  # no Origin (curl, the SDK) is fine; a browser page elsewhere is not
        return _reply({"detail": "Cross-site request blocked.", "code": "origin"}, 403)
    raw = await _read_body(request)
    if raw is None:
        return _reply({"detail": "The request is too large.", "code": "too_large"}, 413)
    if not (await run_in_threadpool(policies.access_requests))["enabled"]:
        return _reply({"detail": service.CLOSED_MESSAGE, "code": "closed"}, 403)
    retry = limits.hit("access_form_ip", IP_LIMIT, common.client_ip(request))
    if retry is not None:
        return _limited(retry)
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return _reply({"detail": "Send the form as a JSON object.", "code": "invalid"}, 400)

    honeypot = data.get("website") not in (None, "")  # a field people never see: filling it is a bot, which is answered like everybody else and goes nowhere
    candidate = None
    if not honeypot:
        try:
            nonce = service.check_token(data.get("token"))
        except service.BadToken as e:
            return _token_error(str(e))
        if limits.hit("access_form_token", TOKEN_LIMIT, nonce) is not None:
            return _token_error("Reload the form and try again.")
        try:
            candidate = service.validate(data)
        except service.Invalid as e:
            return _reply({"detail": str(e), "code": "invalid", "fields": e.fields}, 400)
        retry = limits.hit("access_form_email", EMAIL_LIMIT, service.email_key(candidate.email))
        if retry is not None:
            return _limited(retry)
    try:
        await run_in_threadpool(service.submit, candidate, honeypot=honeypot)
    except store.DailyCapReached:
        return _limited(max(1, 86400 - int(time.time()) % 86400))  # the cap counts per UTC day
    await asyncio.sleep(max(0.0, FLOOR_SECONDS + random.uniform(0, JITTER_SECONDS) - (time.monotonic() - started)))
    return _reply({"ok": True, "message": service.THANKS}, 202)
