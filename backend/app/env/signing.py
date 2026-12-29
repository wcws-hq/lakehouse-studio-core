# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The trust link between the control-plane proxy and the environment instances.

The proxy authenticates the browser (session cookie, API token, kernel credential) and forwards the result in the
`X-Lakehouse-Proxy` header: a JSON claim signed with HMAC-SHA256 under a per-install secret (control/install_secret, mode 600).
Instances serve nothing without a valid, unexpired claim made for their own slug, so a direct hit on an instance port is refused.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from functools import lru_cache
from typing import Any

from app.paths import control_dir

HEADER = "x-lakehouse-proxy"
TTL_SECONDS = 30


@lru_cache(maxsize=1)
def install_secret() -> str:
    path = control_dir() / "install_secret"
    if not path.exists():
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass  # another process created it first; read what it wrote below
        else:
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_urlsafe(48))
    return path.read_text().strip()


def _mac(body: bytes) -> str:
    return hmac.new(install_secret().encode(), body, hashlib.sha256).hexdigest()


def sign(claim: dict[str, Any], ttl: int = TTL_SECONDS) -> str:
    """`claim` is {env, principal (id or None), via, service (bool), token (id of the API token used, or None), edge (bool: made for a request from outside, `client` is its real caller), host, scheme, client}; expiry is added."""
    body = base64.urlsafe_b64encode(json.dumps({**claim, "exp": int(time.time()) + ttl}, separators=(",", ":")).encode())
    return f"{body.decode()}.{_mac(body)}"


def verify(value: str | None, slug: str) -> dict[str, Any] | None:
    """The claim when the signature is valid, unexpired and made for `slug`; otherwise None."""
    if not value or "." not in value:
        return None
    body, _, mac = value.partition(".")
    if not hmac.compare_digest(mac.encode("utf-8", "replace"), _mac(body.encode("utf-8", "replace")).encode()):  # bytes: a non-ASCII header must be refused, not crash
        return None
    try:
        claim = json.loads(base64.urlsafe_b64decode(body.encode()))
    except ValueError:
        return None
    if claim.get("env") != slug or int(claim.get("exp", 0)) < time.time():
        return None
    return claim
