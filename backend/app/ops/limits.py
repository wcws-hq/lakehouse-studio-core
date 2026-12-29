# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""General API rate limiting with slowapi (storage and strategy) and `limits` (parsed items).

Every request is put in one route class and counted against its own limit per principal (the signed-in user, service principal or API token owner;
callers without a principal, such as sign-in attempts, are counted per client address):

    auth    sign-in, recovery, SSO and every other state-changing call under /api/auth/, and the public request-access form  strict      default 20 per minute
    heavy   result downloads, AI (Playground, Vyx, agents, evaluations, gateway tests) POSTs     expensive   default 30 per minute
    write   every other POST, PUT, PATCH and DELETE                                              moderate    default 300 per minute
    read    GET and HEAD                                                                         generous    default 1500 per minute

Not counted: anything outside /api/, the health check, the Server-Sent Events streams, the hosted-app proxy, the Git webhook receiver and the Delta
Sharing endpoints (they have their own protection, see SECURITY.md), WebSockets, and requests that carry a signed claim made for a service or by the
control plane itself. A refused request gets 429 with `Retry-After`, `X-RateLimit-Limit` and `X-RateLimit-Class` and a JSON body with
`code: "rate_limited"`. The first refusal in a window is counted in the `lakehouse_rate_limited_total` metric; a principal that is refused five times
in a minute gets an `ratelimit.exceeded` audit row (at most one per five minutes per principal and class).

Limits are per process: every environment instance counts the read, write and heavy classes for itself, and the control-plane proxy counts the sign-in
class for the whole installation. `enabled`, `write`, `read` and `heavy` are the `kv` key `rate_limits` of the environment (edited on the Quotas page); the
sign-in limit is one value for the installation, kept in the control directory (`kv` key `rate_limit_auth`, only account admins change it).
The counters live in memory (`memory://`, moving window), so a restart resets them.
"""
import math
import threading
import time
from collections import deque
from typing import Any

from limits import parse
from slowapi import Limiter
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from app.auth import scopes
from app.ops import metrics

CLASSES = ("auth", "write", "read", "heavy")
DEFAULTS: dict[str, Any] = {"enabled": True, "auth": 20, "write": 300, "read": 1500, "heavy": 30}
MAX_PER_MINUTE = 1_000_000
LABELS = {"auth": "Sign-in and account changes", "write": "Changes (POST, PUT, PATCH, DELETE)", "read": "Reads (GET)", "heavy": "Downloads and AI requests"}
EXEMPT_PREFIXES = ("/api/health", "/api/notifications/stream", "/api/webhooks/git/", "/api/sharing/delta/")
HEAVY_PREFIXES = ("/api/export/", "/api/playground", "/api/vyx", "/api/agents", "/api/evals", "/api/gateway/test", "/api/ai/")
_AUTH_READ_HINTS = ("login", "recover", "oidc", "saml", "sso")
LIGHT_AUTH_PATHS = ("/api/auth/password/check",)  # a POST that only judges a password while it is typed; it has its own per-address counter
PUBLIC_FORM_PREFIX = "/api/access-requests"  # the public request-access form: anonymous, so it is counted in the strict sign-in class per client address (and has the buckets of `hit` besides)
_SAFE = {"GET", "HEAD"}
VIOLATIONS_TO_AUDIT = 5
_limiter = Limiter(key_func=lambda: "", strategy="moving-window", storage_uri="memory://")
_items: dict[tuple[str, int], Any] = {}
_specs: dict[str, Any] = {}
_cache: dict[str, Any] = {"at": 0.0, "value": dict(DEFAULTS)}
_lock = threading.Lock()
_counts: dict[tuple[str, str], list[float]] = {}
_audited: dict[tuple[str, str], float] = {}
recent: deque[dict[str, Any]] = deque(maxlen=50)


def config() -> dict[str, Any]:
    """The effective limits (cached for 5 seconds so several processes pick a change up without a restart)."""
    from app.stores import ops as store

    if time.monotonic() - _cache["at"] > 5.0:
        saved = store.kv_get("rate_limits", {}) or {}
        value = {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS and k != "auth"}}
        value["auth"] = store.kv_get("rate_limit_auth", DEFAULTS["auth"], control=True)
        _cache.update(at=time.monotonic(), value=value)
    return _cache["value"]


def validate(values: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, v in values.items():
        if key not in DEFAULTS:
            raise ValueError(f"unknown rate limit setting: {key}")
        if key == "enabled":
            if not isinstance(v, bool):
                raise ValueError("enabled must be true or false")
        elif isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= MAX_PER_MINUTE:
            raise ValueError(f"{LABELS[key]} must be a whole number of requests per minute between 1 and {MAX_PER_MINUTE:,}")
        out[key] = v
    return out


def save(values: dict[str, Any]) -> dict[str, Any]:
    from app.stores import ops as store

    clean = validate(values)
    if "auth" in clean:
        store.kv_set("rate_limit_auth", clean.pop("auth"), control=True)
    saved = {**(store.kv_get("rate_limits", {}) or {}), **clean}
    store.kv_set("rate_limits", saved)
    _cache["at"] = 0.0
    return config()


def classify(method: str, path: str) -> str | None:
    """The route class of a request, or None when it is not counted."""
    if not path.startswith("/api/") or path.startswith(EXEMPT_PREFIXES) or (path.startswith("/api/apps/") and "/proxy" in path):
        return None
    if path == PUBLIC_FORM_PREFIX or path.startswith(PUBLIC_FORM_PREFIX + "/"):
        return "auth"
    if path in LIGHT_AUTH_PATHS:
        return "read"
    if path.startswith("/api/auth/") and (method not in _SAFE or any(h in path for h in _AUTH_READ_HINTS)):
        return "auth"
    if method in _SAFE:
        return "read"
    return "heavy" if path.startswith(HEAVY_PREFIXES) and method == "POST" else "write"


def _item(cls: str, per_minute: int) -> Any:
    key = (cls, per_minute)
    if key not in _items:
        _items[key] = parse(f"{per_minute}/minute")
    return _items[key]


def _identity(scope: dict[str, Any]) -> tuple[str, str]:
    """(counter key, display name): the principal when known, else the client address."""
    state = scope.get("state") or {}
    p = state.get("principal")
    if p:
        return f"p:{p['id']}", p.get("username") or p["id"]
    client = scope.get("client")
    host = client[0] if client else "unknown"
    return f"ip:{host}", f"ip:{host}"


def _claim_exempt(scope: dict[str, Any]) -> bool:
    claim = (scope.get("state") or {}).get("proxy")
    return bool(claim and (claim.get("service") or claim.get("via") == "control-plane"))


def check(scope: dict[str, Any]) -> tuple[str, int, int] | None:
    """Count one request. None when allowed, else (class, limit per minute, retry_after seconds)."""
    cfg = config()
    if not cfg["enabled"] or scope["type"] != "http":
        return None
    cls = classify(scope.get("method", "GET"), scope["path"])
    if cls is None or _claim_exempt(scope):
        return None
    limit = cfg[cls]
    key, _ = _identity(scope)
    token = ((scope.get("state") or {}).get("principal") or {}).get("token")
    if token and token["rate_class"] != "standard":  # a token with a stricter class is counted on its own, at a fraction of the workspace limit
        limit = max(1, int(limit * scopes.RATE_BY_ID[token["rate_class"]].multiplier))
        key = f"t:{token['id']}"
    item = _item(cls, limit)
    if _limiter.limiter.hit(item, key, cls):
        return None
    reset, _remaining = _limiter.limiter.get_window_stats(item, key, cls)
    return cls, limit, max(1, math.ceil(reset - time.time()))


def reset() -> None:
    _limiter.reset()
    _counts.clear()


def hit(bucket: str, spec: str, key: str) -> int | None:
    """Count one event of `key` in the named `bucket` against `spec` (`"10/10 minute"`), for an endpoint with a limit of its own (the public request-access form: per address,
    per email, per form token). Always on, whatever the Quotas page says: it protects an anonymous endpoint. None when allowed, else the seconds to wait. The counters are the
    ones `check` uses, so `reset` clears them and a refusal is counted in `lakehouse_rate_limited_total` under the bucket name."""
    item = _item_for(spec)
    if _limiter.limiter.hit(item, key, bucket):
        return None
    reset_at, _remaining = _limiter.limiter.get_window_stats(item, key, bucket)
    metrics.RATE_LIMITED.labels(bucket).inc()
    return max(1, math.ceil(reset_at - time.time()))


def _item_for(spec: str) -> Any:
    if spec not in _specs:
        _specs[spec] = parse(spec)
    return _specs[spec]


def _note(scope: dict[str, Any], cls: str, limit: int) -> tuple[str, str, bool]:
    """Remember a refusal; returns (key, name, audit now?) with `audit now` true when the principal crossed the threshold."""
    key, name = _identity(scope)
    now = time.time()
    with _lock:
        hits = [t for t in _counts.get((key, cls), []) if now - t < 60] + [now]
        _counts[(key, cls)] = hits
        recent.appendleft({"ts": now, "who": name, "class": cls, "path": scope["path"], "limit": limit})
        due = len(hits) >= VIOLATIONS_TO_AUDIT and now - _audited.get((key, cls), 0.0) > 300
        if due:
            _audited[(key, cls)] = now
    return key, name, due


def _audit(scope: dict[str, Any], name: str, cls: str, limit: int) -> None:
    from app.stores import settings

    p = (scope.get("state") or {}).get("principal")
    settings.record_audit(name, "ratelimit.exceeded", "route_class", cls, cls, {"limit_per_minute": limit, "path": scope["path"], "refused_in_a_minute": VIOLATIONS_TO_AUDIT},
                          outcome="denied", actor_id=p["id"] if p else None)


class RateLimitMiddleware:
    """Pure ASGI, so streaming responses are untouched. Add it before `AuthMiddleware` so it sits inside it and sees the resolved principal."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        denied = check(scope) if scope["type"] == "http" else None
        if denied is None:
            return await self.app(scope, receive, send)
        cls, limit, retry = denied
        metrics.RATE_LIMITED.labels(cls).inc()
        _key, name, audit_now = _note(scope, cls, limit)
        if audit_now:
            await run_in_threadpool(_audit, scope, name, cls, limit)
        body = {"detail": f"Too many requests. Try again in {retry} second{'s' if retry != 1 else ''}.", "code": "rate_limited", "class": cls, "limit_per_minute": limit,
                "retry_after": retry}
        await JSONResponse(body, status_code=429, headers={"Retry-After": str(retry), "X-RateLimit-Limit": str(limit), "X-RateLimit-Class": cls})(scope, receive, send)
