# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bearer tokens and signed file URLs.

Tokens are random and shown once; the store keeps only their SHA-256. A file URL is `<base64url claim>.<hmac>`: the claim names the
token that was used to list the file, the shared table, the file path inside the table and the expiry. The HMAC key is derived from the
install secret, the environment slug and a purpose label, so a signature made for one environment or purpose is worthless anywhere else.
"""
import base64
import hashlib
import hmac
import json
import secrets
import time
from functools import lru_cache
from typing import Any

from app.env.signing import install_secret
from app.paths import env_slug

TOKEN_PREFIX = "lhs_"
FILE_URL_TTL_SECONDS = 15 * 60
_PURPOSE = "delta-sharing-file-url"


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


@lru_cache(maxsize=1)
def _key() -> bytes:
    return hmac.new(install_secret().encode(), f"{_PURPOSE}:{env_slug() or ''}".encode(), hashlib.sha256).digest()


def _mac(body: bytes) -> str:
    return hmac.new(_key(), body, hashlib.sha256).hexdigest()


def sign_file(claim: dict[str, Any], ttl: int = FILE_URL_TTL_SECONDS) -> tuple[str, int]:
    """(signed value, expiry in unix milliseconds). `claim` is {token, table, path}."""
    expires = int(time.time()) + ttl
    body = base64.urlsafe_b64encode(json.dumps({**claim, "exp": expires}, separators=(",", ":")).encode()).rstrip(b"=")
    return f"{body.decode()}.{_mac(body)}", expires * 1000


def verify_file(value: str) -> dict[str, Any] | None:
    """The claim when the signature is valid and unexpired, else None."""
    body, _, mac = value.partition(".")
    # Bytes, not str: compare_digest raises TypeError on non-ASCII str, which would turn a hostile URL into a 500.
    if not body or not hmac.compare_digest(mac.encode("utf-8", "replace"), _mac(body.encode("utf-8", "replace")).encode()):
        return None
    try:
        claim = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except ValueError:
        return None
    return claim if isinstance(claim, dict) and int(claim.get("exp", 0)) >= time.time() else None
