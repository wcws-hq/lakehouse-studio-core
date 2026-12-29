# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""How a dbt run calls the document functions.

dbt is a separate process with its own DuckDB connection, scrubbed of the server's secrets (app/subprocess_env.py), so it cannot run Document Intelligence itself: the model
route, the quotas, the caches and the caller's permissions all live here. The dbt plugin (`dbt_plugin.py`) registers the same SQL functions in dbt's connection and forwards each
vector of rows to `POST /api/sql/function-callback` with a credential minted for this run.

The credential is a random 256-bit token handed to the dbt process in its environment and valid until the run ends (and at most a day). It names the person the run acts as, and the token
scopes the run started with, so a dbt run started by a limited API token calls the functions with that token's limits. The endpoint accepts it from this machine only. The registry holds
the SHA-256 of the token, never the token. For `secret(scope, key)` the grant also carries the run's `Redactor` (the run's logs are masked with it, so the value a model fetched never
reaches the dbt log) and the secrets the run has resolved, so a model that calls a secret over many rows looks it up, audits it and counts it once per run.
"""
import hashlib
import os
import secrets
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator

from app.docintel.sqlfuncs import wire

MAX_AGE = 24 * 3600.0


@dataclass(frozen=True)
class Grant:
    principal_id: str
    scope_grant: Any  # the token grant (`app.auth.scopes.Grant`) the run started with, or None for a session
    expires: float
    label: str
    redactor: Any  # the run's `secrets_manager.Redactor`
    resolved: dict[tuple[str, str], str] = field(default_factory=dict)  # (scope, key) -> value, for `secret()`


_lock = threading.Lock()
_grants: dict[str, Grant] = {}


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def api_url() -> str:
    """Where a child process reaches this API (the same address kernels use)."""
    return (os.environ.get("LAKEHOUSE_API_URL") or "http://127.0.0.1:8000").rstrip("/")


@contextmanager
def open_grant(principal: dict[str, Any] | None, label: str, redactor: Any) -> Iterator[dict[str, str]]:
    """Environment variables for a child process that runs SQL as `principal`; the credential stops working when the body ends. Yields nothing to add when there is no
    signed-in person to act as (the functions then say so). `redactor` is the run's: the values `secret()` returns are added to it."""
    from app.auth import scopes

    if not principal or not principal.get("id") or principal.get("anonymous"):
        yield {}
        return
    token = secrets.token_urlsafe(32)
    key = _digest(token)
    now = time.time()
    with _lock:
        for k in [k for k, g in _grants.items() if g.expires < now]:
            del _grants[k]
        _grants[key] = Grant(principal["id"], scopes.active(), now + MAX_AGE, label, redactor)
    try:
        yield {wire.ENV_URL: f"{api_url()}/api/sql/function-callback", wire.ENV_TOKEN: token}
    finally:
        with _lock:
            _grants.pop(key, None)


def verify(token: str | None) -> Grant | None:
    if not token:
        return None
    with _lock:
        grant = _grants.get(_digest(token))
    return grant if grant is not None and grant.expires >= time.time() else None
