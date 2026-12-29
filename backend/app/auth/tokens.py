# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Short-lived signed credentials handed to notebook kernels so sql() acts as the user who ran the cell."""
import hashlib
import hmac

from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.auth import config, scopes
from app.paths import env_slug

_SALT = "lakehouse-kernel"
SLACK_SECONDS = 120


def _ser() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.secret(), salt=_SALT)


def mint_kernel_credential(principal_id: str) -> str:
    """Bound to the environment that minted it: a credential from a dev notebook is useless against prod. When the cell was started with an API
    token, the credential carries that token's id, so the kernel's calls keep the token's scopes and stop when the token is revoked."""
    grant = scopes.active()
    token_id = grant.token_id if grant is not None and grant.principal_id == principal_id else None
    return _ser().dumps({"p": principal_id, "e": env_slug(), "t": token_id})


def verify_kernel_credential(token: str, max_age: float, env: str | None = None) -> tuple[str, str | None] | None:
    """(principal id, id of the API token the cell was started with or None). `env` is the environment the request is for; it defaults to the one this process serves."""
    try:
        data = _ser().loads(token, max_age=int(max_age))
        return (data["p"], data.get("t")) if data.get("e") == (env or env_slug()) else None
    except (BadSignature, KeyError, TypeError, AttributeError):
        return None


def app_token(app_id: str, env: str | None = None) -> str:
    """What a hosted app proves with when it calls POST /api/apps/sql: derived from the signing key, the environment and the app id,
    handed to the app process as LAKEHOUSE_APP_TOKEN. Knowing an app's id (it appears in URLs) is not enough to run SQL as the platform,
    and a token from one environment is useless against another. `env` defaults to the environment this process serves."""
    return hmac.new(config.secret().encode(), f"app|{env or env_slug()}|{app_id}".encode(), hashlib.sha256).hexdigest()


def verify_app_token(app_id: str, token: str, env: str | None = None) -> bool:
    return bool(app_id) and hmac.compare_digest(app_token(app_id, env).encode(), token.encode("utf-8", "replace"))
