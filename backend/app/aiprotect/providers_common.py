# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared plumbing of the remote key providers (`providers_aws`, `providers_azure`, `providers_gcp`, `providers_vault`): config validation, the HTTP client
(pinned and judged by app.netsafe, explicit timeouts, no redirects), credential scrubbing, encryption context handling and the health round trip."""
import base64
import hashlib
import hmac
import json
import os
import re
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from app import netsafe
from app.aiprotect.provider import KeyProvider, KeyProviderError, Wrapped

CONNECT_TIMEOUT_SECONDS = 5.0
IO_TIMEOUT_SECONDS = 15.0
POOL_TIMEOUT_SECONDS = 5.0
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
MAX_KEY_BYTES = 64  # data keys are 32 bytes; RSA-OAEP-256 with a 2048-bit key carries at most 190 bytes including the 32 byte context digest
HEALTH_PROBE_BYTES = 32
DIGEST_BYTES = hashlib.sha256().digest_size
MAX_ERROR_TEXT = 300
REDACTED = "[redacted]"
# Bearer tokens, JWTs and Vault tokens that a server echoes back in an error body.
_TOKEN_PATTERNS = (re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+"), re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"),
                   re.compile(r"\b(?:hv[sbr]\.|s\.)[A-Za-z0-9_-]{16,}"))


class Scrubber:
    """Removes the configured secret values and anything shaped like a bearer token from text that may reach an administrator."""

    def __init__(self, *secrets: str | None) -> None:
        self._secrets = sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True)

    def add(self, secret: str | None) -> None:
        if secret and len(secret) >= 4 and secret not in self._secrets:
            self._secrets = sorted([*self._secrets, secret], key=len, reverse=True)

    def __call__(self, text: object) -> str:
        out = str(text)
        for s in self._secrets:
            out = out.replace(s, REDACTED)
        for pattern in _TOKEN_PATTERNS:
            out = pattern.sub(REDACTED, out)
        return out[:MAX_ERROR_TEXT]


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def unb64(text: str) -> bytes:
    try:
        return base64.b64decode(text, validate=True)
    except (ValueError, TypeError):
        raise KeyProviderError("The key service returned malformed base64") from None


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError):
        raise KeyProviderError("The key service returned malformed base64url") from None


def canonical_context(context: dict[str, str]) -> bytes:
    """The bytes bound as authenticated data: canonical JSON (sorted keys, no whitespace), identical for equal contexts."""
    return json.dumps(context, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def check_key_bytes(key: bytes) -> None:
    if not isinstance(key, (bytes, bytearray)) or not 0 < len(key) <= MAX_KEY_BYTES:
        raise KeyProviderError(f"A data key must be 1 to {MAX_KEY_BYTES} bytes")


def bind_context(key: bytes, context: dict[str, str]) -> bytes:
    """`key || sha256(canonical context)`: for services that cannot authenticate a context themselves, the digest travels inside the wrapped bytes."""
    return bytes(key) + hashlib.sha256(canonical_context(context)).digest()


def unbind_context(data: bytes, context: dict[str, str]) -> bytes:
    """Inverse of `bind_context`; the digest is compared in constant time and a different context fails."""
    if len(data) <= DIGEST_BYTES:
        raise KeyProviderError("The unwrapped key is malformed")
    key, digest = data[:-DIGEST_BYTES], data[-DIGEST_BYTES:]
    if not hmac.compare_digest(digest, hashlib.sha256(canonical_context(context)).digest()):
        raise KeyProviderError("The key does not belong to this context (wrong workspace or purpose)")
    return key


def require_str(config: dict[str, Any], name: str, *, kind: str, required: bool = True) -> str:
    value = config.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise KeyProviderError(f"{kind}: '{name}' is required")
        return ""
    if not isinstance(value, str):
        raise KeyProviderError(f"{kind}: '{name}' must be text")
    return value.strip()


def validate_url(url: str, *, kind: str, name: str) -> str:
    """A user supplied endpoint: http(s), no embedded credentials, and a host app.netsafe accepts (loopback or private hosts only when listed in
    LAKEHOUSE_FETCH_ALLOW_HOSTS). The requests themselves go through `http_client`, which pins the judged address."""
    try:
        netsafe.check_url(url)
    except netsafe.Unresolvable:
        raise KeyProviderError(f"{kind}: the host in '{name}' does not resolve") from None
    except netsafe.UnsafeTarget as e:
        raise KeyProviderError(f"{kind}: '{name}' is not allowed: {e}") from None
    return url.rstrip("/")


def http_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """The client for provider REST calls: pinned/judged connections, explicit timeouts, redirects never followed, no proxy or netrc from the environment."""
    return httpx.Client(transport=transport or netsafe.PinnedTransport(), trust_env=False, follow_redirects=False,
                        timeout=httpx.Timeout(connect=CONNECT_TIMEOUT_SECONDS, read=IO_TIMEOUT_SECONDS, write=IO_TIMEOUT_SECONDS, pool=POOL_TIMEOUT_SECONDS))


def json_body(response: httpx.Response, scrub: Scrubber, what: str) -> dict[str, Any]:
    """The JSON object of a successful response; any other status becomes a KeyProviderError carrying the service's own (scrubbed) error code."""
    if response.status_code >= 400:
        detail = ""
        try:
            body = response.json()
            err = body.get("error") if isinstance(body, dict) else None
            if isinstance(err, dict):
                detail = f"{err.get('code', '')} {err.get('status', '')} {err.get('message', '')}".replace("  ", " ").strip()
            elif isinstance(body, dict) and isinstance(body.get("errors"), list):
                detail = "; ".join(str(e) for e in body["errors"])
            elif isinstance(err, str):
                detail = err
        except ValueError:
            pass
        raise KeyProviderError(scrub(f"{what} failed with HTTP {response.status_code}" + (f": {detail}" if detail else "")))
    try:
        body = response.json()
    except ValueError:
        raise KeyProviderError(f"{what} returned a body that is not JSON") from None
    if not isinstance(body, dict):
        raise KeyProviderError(f"{what} returned an unexpected body")
    return body


def send(client: httpx.Client, scrub: Scrubber, what: str, method: str, url: str, **kwargs: Any) -> httpx.Response:
    """One REST call; transport failures (timeout, refused, TLS, blocked address) surface as KeyProviderError without the URL query or any credential."""
    try:
        return client.request(method, url, **kwargs)
    except httpx.TimeoutException:
        raise KeyProviderError(f"{what} timed out") from None
    except (httpx.TransportError, netsafe.UnsafeTarget) as e:
        raise KeyProviderError(scrub(f"{what} could not reach the key service: {type(e).__name__}")) from None


def request(client: httpx.Client, scrub: Scrubber, what: str, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
    return json_body(send(client, scrub, what, method, url, **kwargs), scrub, what)


def health_round_trip(provider: KeyProvider) -> dict[str, Any]:
    """Wrap and unwrap 32 random bytes under a probe context; {ok, detail, latency_ms}."""
    probe = os.urandom(HEALTH_PROBE_BYTES)
    context = {"purpose": "health-check"}
    started = time.monotonic()
    try:
        wrapped: Wrapped = provider.wrap(probe, context=context)
        ok = hmac.compare_digest(provider.unwrap(wrapped, context=context), probe)
        detail = f"wrapped and unwrapped with {wrapped.key_ref}" if ok else "the unwrapped key differs from the one wrapped"
    except KeyProviderError as e:
        ok, detail = False, str(e)
    return {"ok": ok, "detail": detail, "latency_ms": int((time.monotonic() - started) * 1000)}


def checked_endpoint(url: str, *, kind: str, name: str) -> str:
    """`validate_url` plus: credentials only travel over https, except to a loopback host (a local OpenBao dev server, a test double)."""
    parts = urlsplit(url.strip())
    if parts.scheme.lower() != "https" and (parts.hostname or "").lower() not in LOOPBACK_HOSTS:
        raise KeyProviderError(f"{kind}: '{name}' must use https")
    return validate_url(url, kind=kind, name=name)
