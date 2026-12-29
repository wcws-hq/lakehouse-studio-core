# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Activation links: how a recipient gets its credential file.

Creating or rotating a recipient makes a bearer token that nobody sees. The server keeps the token sealed (AES-256-GCM) under a key made from the secret of an
activation link, and keeps only a hash of that secret. The provider hands the link to the recipient; opening it once returns the profile (`.share`) JSON and wipes the
sealed copy. A database copy alone can therefore neither open a pending credential nor rebuild a link. Databricks works the same way: the recipient downloads the credential
file from the activation URL once (`GET /api/2.1/unity-catalog/public/data_sharing_activation/{activation_url}`, public, no authentication).

The route lives under `/api/sharing/delta/`, which the session layer treats as public (PUBLIC_PREFIXES in app/auth/middleware.py), so it proves nothing but the secret itself.
It answers in the protocol's JSON error shape. A secret that is not on file is 404; one that was used, replaced or has expired is 410 (the caller holds a real secret, so telling
the cases apart leaks nothing). The secret is never logged and never written to an audit row.
"""
import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from app.ops import limits
from app.sharing.errors import INTERNAL, SharingError, not_found
from app.sharing.server import PREFIX, endpoint_for
from app.stores import sharing as store
from app.stores.settings import record_audit

log = logging.getLogger(__name__)

SECRET_PREFIX = "lhsa_"
DEFAULT_LINK_DAYS = 7
MAX_LINK_DAYS = 30
OPEN_LIMIT = "20/10 minute"  # per client address, counted for every request that reaches the route
_SHAPE = re.compile(r"^" + SECRET_PREFIX + r"[A-Za-z0-9_-]{43}$")
_AAD = b"lakehouse-delta-sharing-activation"
GONE = 410
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}

router = APIRouter(prefix=f"{PREFIX}/activation", tags=["delta-sharing"])


def new_secret() -> str:
    return SECRET_PREFIX + secrets.token_urlsafe(32)


def secret_hash(secret: str) -> str:
    """What the store keeps to find a link. The key that seals the token is made from the same secret under another label, so the hash does not open anything."""
    return hashlib.sha256(b"delta-sharing-activation-id:" + secret.encode()).hexdigest()


def _key(secret: str) -> bytes:
    return hashlib.sha256(b"delta-sharing-activation-key:" + secret.encode()).digest()


def seal(secret: str, token: str) -> str:
    nonce = os.urandom(12)
    return base64.urlsafe_b64encode(nonce + AESGCM(_key(secret)).encrypt(nonce, token.encode(), _AAD)).decode()


def unseal(secret: str, sealed: str) -> str | None:
    """The token, or None when the sealed copy is gone (wiped after use or expiry) or does not belong to this secret."""
    if not sealed:
        return None
    try:
        raw = base64.urlsafe_b64decode(sealed.encode())
        return AESGCM(_key(secret)).decrypt(raw[:12], raw[12:], _AAD).decode()
    except (InvalidTag, ValueError):
        return None


def link_for(base_url: str, secret: str) -> str:
    """The activation URL for a request's base URL (behind the proxy that carries the /__env/<slug> prefix, like the endpoint of a profile)."""
    return f"{endpoint_for(base_url)}/activation/{secret}"


def sweep_expired() -> None:
    """Note every link that ran out unused (once each), in the audit trail. Expiry itself is checked at use; this only makes it visible to the owner."""
    for row in store.expire_stale():
        record_audit("system", "sharing.activation.expire", "recipient", row["recipient_id"], row["name"], {"activation_expires_at": row["expires_at"]})


def _profile(request: Request, token: str, expires_at: str | None) -> dict[str, Any]:
    profile: dict[str, Any] = {"shareCredentialsVersion": 1, "endpoint": endpoint_for(str(request.base_url)), "bearerToken": token}
    if expires_at:
        profile["expirationTime"] = store.iso_z(expires_at)
    return profile


def _refuse(found: dict[str, Any], ip: str | None) -> SharingError:
    """Why a known link cannot be used. Writes the audit row for an expiry and, once per link, for a replay of a used one (someone other than the recipient may hold it)."""
    a, recipient = found["activation"], found["recipient"]
    if a["used_at"]:
        if store.note_replay(a["id"]):
            record_audit("recipient:" + recipient["name"], "sharing.activation.replay", "recipient", recipient["id"], recipient["name"], {"ip": ip}, outcome="denied")
        return SharingError(GONE, "ACTIVATION_USED", "This activation link was already used. The credential file can be downloaded once. Ask the provider for a new link.")
    if a["superseded_at"] or found["token"]["revoked_at"]:
        return SharingError(GONE, "ACTIVATION_REPLACED", "This activation link is no longer valid. Ask the provider for a new link.")
    if store.expired(a["expires_at"]):
        sweep_expired()
        return SharingError(GONE, "ACTIVATION_EXPIRED", "This activation link has expired. Ask the provider for a new link.")
    return SharingError(GONE, "ACTIVATION_EXPIRED", "The credential behind this link has expired. Ask the provider for a new link.")


def _open(request: Request, secret: str, ip: str | None) -> Response:
    found = store.find_activation(secret_hash(secret))
    if found is None or not hmac.compare_digest(found["activation"]["secret_hash"].encode(), secret_hash(secret).encode()):
        raise not_found("This activation link is not valid.")
    a, token_row = found["activation"], found["token"]
    if a["used_at"] or a["superseded_at"] or token_row["revoked_at"] or store.expired(a["expires_at"]) or store.expired(token_row["expires_at"]):
        raise _refuse(found, ip)
    token = unseal(secret, a["sealed"])
    if token is None:
        log.error("activation %s: the sealed credential cannot be opened", a["id"])
        raise SharingError(500, INTERNAL, "The credential for this link cannot be read. Ask the provider for a new link.")
    if not store.claim_activation(a["id"]):  # another request opened it first: exactly one caller gets the file
        raise _refuse(store.find_activation(secret_hash(secret)) or found, ip)
    recipient = found["recipient"]
    record_audit("recipient:" + recipient["name"], "sharing.activation.download", "recipient", recipient["id"], recipient["name"], {"ip": ip, "token_expires_at": token_row["expires_at"]})
    filename = re.sub(r"[^A-Za-z0-9._-]+", "-", recipient["name"]).strip("-") or "recipient"
    return JSONResponse(_profile(request, token, token_row["expires_at"]), headers={**NO_STORE, "Content-Disposition": f'attachment; filename="{filename}.share"'})


@router.get("/{secret}")
async def open_link(secret: str, request: Request):
    """The profile file of a recipient, once. Public: the secret in the path is the whole proof."""
    ip = request.client.host if request.client else None
    retry = limits.hit("sharing_activation", OPEN_LIMIT, ip or "?")
    if retry is not None:
        return JSONResponse({"errorCode": "RESOURCE_EXHAUSTED", "message": f"Too many attempts. Try again in {retry} seconds."}, status_code=429,
                            headers={**NO_STORE, "Retry-After": str(retry)})
    try:
        if not _SHAPE.match(secret):
            raise not_found("This activation link is not valid.")
        response = await run_in_threadpool(_open, request, secret, ip)
    except SharingError as e:
        response = e.response()
        response.headers.update(NO_STORE)
    except Exception:  # noqa: BLE001 - a public route answers a JSON error, never a stack trace
        log.exception("activation request failed")
        response = SharingError(500, INTERNAL, "The activation could not be completed.").response()
        response.headers.update(NO_STORE)
    return response
