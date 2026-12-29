# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Diagnostics settings: the typed model, defaults, and a process-local cache.

One JSON document per environment (`kv` table of the diagnostics store); the forwarder DSN is sealed separately and never part of it. The request path never
reads the database: `get()` returns the cached document, which the writer thread refreshes every few seconds, so a change made in another process applies
within `CACHE_SECONDS`.
"""
import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CACHE_SECONDS = 3.0
NOTICE = "Activity and errors are logged to help support and security. No passwords or data contents are recorded."
ALWAYS_SKIPPED = ("/api/diagnostics/client-events", "/api/diagnostics/live", "/api/health")  # never logged as activity, whatever the noise rules say


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Client(_M):
    enabled: bool = True
    anonymous: bool = True
    console_error: bool = True
    console_warn: bool = False
    api_5xx: bool = True
    api_4xx: bool = True
    api_4xx_ignore: list[int] = Field(default_factory=lambda: [401, 403, 404, 409, 429], max_length=30)
    network: bool = True
    csp: bool = True
    longtask: bool = True
    longtask_ms: int = Field(200, ge=50, le=60000)
    slow_api: bool = True
    slow_api_ms: int = Field(3000, ge=200, le=120000)
    webgl: bool = True
    pageviews: bool = True
    breadcrumbs: bool = True

    @field_validator("api_4xx_ignore")
    @classmethod
    def _codes(cls, v: list[int]) -> list[int]:
        if any(c < 400 or c > 499 for c in v):
            raise ValueError("each status code must be from 400 to 499")
        return sorted(set(v))


class NoiseRule(_M):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "*"] = "GET"
    route: str = Field(max_length=200, pattern=r"^/[^\s]*$")
    mode: Literal["skip", "sample"] = "skip"
    rate: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _rate(self) -> "NoiseRule":
        if self.mode == "sample" and self.rate is None:
            raise ValueError("a sampling rule needs a rate from 0 to 1")
        return self


def _default_rules() -> list[NoiseRule]:
    return [NoiseRule(method="GET", route="/api/notifications/stream", mode="skip"),
            NoiseRule(method="GET", route="/api/notifications/unread-count", mode="sample", rate=0.05),
            NoiseRule(method="GET", route="/api/auth/status", mode="sample", rate=0.1)]


class Activity(_M):
    enabled: bool = True
    store_raw_ip: bool = False
    noise_rules: list[NoiseRule] = Field(default_factory=_default_rules, max_length=50)
    validation_spike_per_minute: int = Field(30, ge=1, le=100000)


class Privacy(_M):
    allow_user_opt_out: bool = False
    query_keys_allowed: list[str] = Field(default_factory=lambda: ["tab", "page", "sort", "view"], max_length=20)

    @field_validator("query_keys_allowed")
    @classmethod
    def _keys(cls, v: list[str]) -> list[str]:
        for k in v:
            if not k or len(k) > 40 or not all(c.isalnum() or c in "_-." for c in k):
                raise ValueError("query keys are letters, digits, dot, dash and underscore, at most 40 characters")
        return sorted(set(v))


class Retention(_M):
    activity_days: int = Field(30, ge=1, le=365)
    errors_days: int = Field(90, ge=1, le=730)
    ux_trail_days: int = Field(14, ge=1, le=90)
    reports_days: int = Field(180, ge=1, le=730)
    max_storage_mb: int = Field(512, ge=16, le=102400)


class Forwarder(_M):
    enabled: bool = False
    dsn_set: bool = False
    dsn_hint: str | None = None
    dsn: str | None = Field(default=None, max_length=600)
    min_level: Literal["error", "warning"] = "error"


class ErrorSpike(_M):
    enabled: bool = True
    per_minute: int = Field(20, ge=1, le=100000)
    window_minutes: int = Field(5, ge=1, le=60)


class BackgroundStreak(_M):
    enabled: bool = True
    count: int = Field(3, ge=2, le=100)


class Alerts(_M):
    new_issue: bool = True
    regression: bool = True
    error_spike: ErrorSpike = Field(default_factory=ErrorSpike)
    background_streak: BackgroundStreak = Field(default_factory=BackgroundStreak)
    sidecar_crash: bool = True
    cooldown_minutes: int = Field(60, ge=1, le=10080)
    digest_minutes: int = Field(0, ge=0, le=1440)
    recipients: list[str] = Field(default_factory=list, max_length=50)


class Settings(_M):
    enabled: bool = True
    client: Client = Field(default_factory=Client)
    activity: Activity = Field(default_factory=Activity)
    privacy: Privacy = Field(default_factory=Privacy)
    retention: Retention = Field(default_factory=Retention)
    forwarder: Forwarder = Field(default_factory=Forwarder)
    alerts: Alerts = Field(default_factory=Alerts)


# Read-only members of the document that a PUT may send back unchanged and the server ignores.
READ_ONLY = ("stats", "ux_trail")
STORED_EXCLUDE = {"forwarder": {"dsn", "dsn_set", "dsn_hint"}}


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in patch.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


class _Cache:
    value: Settings = Settings()
    loaded_at: float = 0.0
    version: int = 0
    noise: dict[tuple[str, str], tuple[str, float]] = {}
    ux: dict[str, int] = {}


_cache = _Cache()


def get() -> Settings:
    """The current settings document (cached; never touches the database)."""
    return _cache.value


def version() -> int:
    return _cache.version


def noise_rule(method: str, route: str) -> tuple[str, float] | None:
    """(mode, rate) for a request, or None. Exact method and route template; a `*` method matches any."""
    return _cache.noise.get((method, route)) or _cache.noise.get(("*", route))


def install(value: Settings, version: int, ux: dict[str, int] | None = None) -> None:
    rules = {(r.method, r.route): (r.mode, 0.0 if r.mode == "skip" else float(r.rate or 0.0)) for r in value.activity.noise_rules}
    _cache.value, _cache.noise, _cache.version, _cache.loaded_at = value, rules, version, time.monotonic()
    _cache.ux = ux or {}


def ux_active(user_id: str) -> bool:
    """Is the full UX trail switched on for this person right now (an expiry in epoch milliseconds)?"""
    until = _cache.ux.get(user_id)
    return until is not None and until > time.time() * 1000


def stale() -> bool:
    return time.monotonic() - _cache.loaded_at > CACHE_SECONDS
