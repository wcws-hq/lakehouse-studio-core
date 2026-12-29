# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What the OAuth endpoints under `/oidc/` share: RFC 6749 error bodies, bounded form parsing, the audit row and the failure counters. Used by `oauth_endpoint.py` (the
dispatcher and the client credentials grant) and `oauth_u2m.py` (the authorization code flow)."""
import logging
from typing import Any
from urllib.parse import parse_qsl

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.auth import store as auth_store
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")

MAX_BODY_BYTES = 8192
MAX_FIELDS = 20
LOCK_PAIR, LOCK_IP, LOCK_CLIENT = 8, 20, 30  # failures in the throttle window (app/auth/store.py: ten minutes)
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def error(status: int, code: str, description: str, headers: dict[str, str] | None = None) -> Response:
    return JSONResponse({"error": code, "error_description": description}, status_code=status, headers={**NO_STORE, **(headers or {})})


def locked(wait: int) -> Response:
    return error(429, "temporarily_unavailable", f"Too many failed attempts. Try again in {wait} seconds.", {"Retry-After": str(wait)})


async def body(request: Request) -> bytes | None:
    """The request body, or None when it is larger than `MAX_BODY_BYTES` (declared, or streamed: a lying or missing Content-Length does not help)."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return None
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY_BYTES:
            return None
    return bytes(raw)


def form(raw: bytes) -> dict[str, str] | None:
    """The form fields; None for a body that is not a valid urlencoded form or repeats a field (RFC 6749: a parameter must not be sent more than once)."""
    try:
        pairs = parse_qsl(raw.decode("ascii"), keep_blank_values=True, strict_parsing=bool(raw), max_num_fields=MAX_FIELDS, encoding="utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError):
        return None
    out: dict[str, str] = {}
    for key, value in pairs:
        if key in out:
            return None
        out[key] = value
    return out


def audit(actor: str, actor_id: str | None, action: str, target_type: str, target_id: str, client_id: str, outcome: str, ip: str, user_agent: str | None,
          details: dict[str, Any]) -> None:
    """One audit row for an OAuth event, with the caller's address and browser. A full disk must not turn a refusal into a 500 or a working client away."""
    origin = settings_store.bind_origin(ip, user_agent)
    try:
        settings_store.record_audit(actor, action, target_type, target_id, None, {"client_id": client_id[:80], **details}, outcome, actor_id=actor_id)
    except Exception:  # noqa: BLE001
        log.exception("could not write the OAuth audit row %s", action)
    finally:
        settings_store.unbind_origin(origin)


def username(pid: str | None) -> str:
    if pid is None:
        return "unknown"
    try:
        return settings_store.get_principal(pid)["username"]
    except settings_store.StoreError:
        return pid


def lock_wait(client_id: str, ip: str, *, client_wide: bool = True) -> int:
    """Seconds this caller must wait, or 0. The client-wide counter locks only an address that has already failed against the client id (so a stranger cannot lock a working
    client out); a public client has no secret to guess and keeps no client-wide counter."""
    key = client_id.lower()[:64]
    pair = auth_store.throttled(f"oauth:pair:{key}|{ip}", LOCK_PAIR)
    by_ip = auth_store.throttled(f"oauth:ip:{ip}", LOCK_IP)
    failed_here = auth_store.throttled(f"oauth:pair:{key}|{ip}", 1)
    client = auth_store.throttled(f"oauth:client:{key}", LOCK_CLIENT) if client_wide and failed_here else 0
    return max(pair, by_ip, client)


def count_failure(client_id: str, ip: str, *, client_wide: bool = True) -> tuple[str | None, str | None]:
    """Count a failure against the address, the client id and the pair. Returns what became locked by it: (pair or client lockout, address lockout), each a label or None."""
    key = client_id.lower()[:64]
    keys = (f"oauth:ip:{ip}", f"oauth:client:{key}", f"oauth:pair:{key}|{ip}") if client_wide else (f"oauth:ip:{ip}", f"oauth:pair:{key}|{ip}")
    pair_key, ip_key = keys[-1], keys[0]
    was = (auth_store.throttled(pair_key, LOCK_PAIR) > 0, auth_store.throttled(ip_key, LOCK_IP) > 0)
    for k in keys:
        auth_store.record_failure(k)
    now = (auth_store.throttled(pair_key, LOCK_PAIR) > 0, auth_store.throttled(ip_key, LOCK_IP) > 0)
    return ("client and address" if now[0] and not was[0] else None, "address" if now[1] and not was[1] else None)
