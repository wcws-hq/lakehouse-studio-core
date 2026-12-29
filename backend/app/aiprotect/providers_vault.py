# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""HashiCorp Vault / OpenBao Transit key provider (`vault-transit`) over the Transit REST API (httpx).

config: addr (https://vault.example:8200), key_name (a Transit key of an AES-GCM type), mount? (default `transit`), token? (else role_id + secret_id for AppRole
login), approle_mount? (default `approle`), namespace? (Vault Enterprise / HCP `X-Vault-Namespace`).

Context binding: if the key was created with `derived=true`, the context is sent as the Transit `context` parameter (it takes part in key derivation, so a
different context cannot decrypt). A key that is not derived ignores `context`, so for such keys the provider binds the context exactly like the Azure provider
does: the wrapped bytes are `data key || sha256(canonical context JSON)` and the digest is verified in constant time on unwrap. The mode is read from
`GET {mount}/keys/{key}` (`derived`), which cannot change after the key is created. Create the key with derived=true to have Vault authenticate the context.

`key_ref` is `v<N>` taken from the ciphertext prefix `vault:vN:`. `rotate()` = `POST {mount}/keys/{key}/rotate`; older versions keep decrypting while
`min_decryption_version` allows it. The blob is the Vault ciphertext string (UTF-8). `rewrap` exists in Transit but the interface needs only wrap and unwrap.
"""
import re
import time
from typing import Any

from app.aiprotect import providers_common as common
from app.aiprotect.provider import KeyProviderError, Wrapped, register

KIND = "vault-transit"
DEFAULT_MOUNT = "transit"
DEFAULT_APPROLE_MOUNT = "approle"
LOGIN_EXPIRY_MARGIN = 0.8  # use a login token for 80% of its lease, then log in again
_MOUNT = re.compile(r"^(?!(?:.*/)?\.{1,2}(?:/|$))[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*$")  # no `.` or `..` path segments
_NAME = re.compile(r"^(?!\.{1,2}$)[A-Za-z0-9_.-]{1,128}$")
_CIPHERTEXT = re.compile(r"^vault:v(\d+):")
HTTP_UNAUTHORIZED = (401, 403)


class VaultTransitProvider:
    id = KIND
    label = "HashiCorp Vault / OpenBao Transit"

    def __init__(self, config: dict[str, Any], *, transport: Any = None) -> None:
        self._addr = common.checked_endpoint(common.require_str(config, "addr", kind=KIND), kind=KIND, name="addr")
        self._key = common.require_str(config, "key_name", kind=KIND)
        if not _NAME.match(self._key):
            raise KeyProviderError(f"{KIND}: 'key_name' may contain letters, digits, dots, dashes and underscores only")
        self._mount = (common.require_str(config, "mount", kind=KIND, required=False) or DEFAULT_MOUNT).strip("/")
        self._approle_mount = (common.require_str(config, "approle_mount", kind=KIND, required=False) or DEFAULT_APPROLE_MOUNT).strip("/")
        if not _MOUNT.match(self._mount) or not _MOUNT.match(self._approle_mount):
            raise KeyProviderError(f"{KIND}: a mount path may contain letters, digits, dots, dashes, underscores and slashes only")
        self._namespace = common.require_str(config, "namespace", kind=KIND, required=False)
        token = common.require_str(config, "token", kind=KIND, required=False)
        self._role_id = common.require_str(config, "role_id", kind=KIND, required=False)
        self._secret_id = common.require_str(config, "secret_id", kind=KIND, required=False)
        if token and (self._role_id or self._secret_id):
            raise KeyProviderError(f"{KIND}: give either a token or role_id and secret_id, not both")
        if not token and not (self._role_id and self._secret_id):
            raise KeyProviderError(f"{KIND}: a token, or role_id and secret_id (AppRole), is required")
        self._token = token
        self._token_expires: float | None = None
        self._scrub = common.Scrubber(token, self._secret_id, self._role_id)
        self._http = common.http_client(transport)
        self._derived: bool | None = None

    def _headers(self) -> dict[str, str]:
        headers = {"X-Vault-Token": self._token, "Content-Type": "application/json"}
        if self._namespace:
            headers["X-Vault-Namespace"] = self._namespace
        return headers

    def _login(self) -> None:
        headers = {"Content-Type": "application/json", **({"X-Vault-Namespace": self._namespace} if self._namespace else {})}
        response = common.send(self._http, self._scrub, "Vault AppRole login", "POST", f"{self._addr}/v1/auth/{self._approle_mount}/login",
                               headers=headers, json={"role_id": self._role_id, "secret_id": self._secret_id})
        auth = common.json_body(response, self._scrub, "Vault AppRole login").get("auth") or {}
        token = auth.get("client_token")
        if not isinstance(token, str) or not token:
            raise KeyProviderError("Vault AppRole login returned no token")
        self._token = token
        self._scrub.add(token)
        lease = auth.get("lease_duration")
        self._token_expires = time.monotonic() + lease * LOGIN_EXPIRY_MARGIN if isinstance(lease, (int, float)) and lease > 0 else None

    def _call(self, what: str, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._role_id and (not self._token or (self._token_expires is not None and time.monotonic() >= self._token_expires)):
            self._login()
        for attempt in (1, 2):
            kwargs: dict[str, Any] = {"headers": self._headers()}
            if body is not None:
                kwargs["json"] = body
            response = common.send(self._http, self._scrub, f"Vault {what}", method, f"{self._addr}/v1/{path}", **kwargs)
            if response.status_code in HTTP_UNAUTHORIZED and self._role_id and attempt == 1:
                self._login()  # the login token was revoked or expired early: log in once more
                continue
            if response.status_code == 204:
                return {}
            return common.json_body(response, self._scrub, f"Vault {what}")
        raise AssertionError("unreachable")  # the loop always returns or raises on its second pass

    def _is_derived(self) -> bool:
        if self._derived is None:
            data = self._call("read key", "GET", f"{self._mount}/keys/{self._key}").get("data") or {}
            self._derived = bool(data.get("derived"))
        return self._derived

    @staticmethod
    def _ref(ciphertext: str) -> str:
        m = _CIPHERTEXT.match(ciphertext)
        if not m:
            raise KeyProviderError("Vault returned a ciphertext in an unexpected format")
        return f"v{m.group(1)}"

    def wrap(self, key: bytes, *, context: dict[str, str]) -> Wrapped:
        common.check_key_bytes(key)
        if self._is_derived():
            body = {"plaintext": common.b64(bytes(key)), "context": common.b64(common.canonical_context(context))}
        else:
            body = {"plaintext": common.b64(common.bind_context(key, context))}
        ciphertext = (self._call("encrypt", "POST", f"{self._mount}/encrypt/{self._key}", body).get("data") or {}).get("ciphertext")
        if not isinstance(ciphertext, str):
            raise KeyProviderError("Vault encrypt returned no ciphertext")
        return Wrapped(KIND, self._ref(ciphertext), ciphertext.encode("ascii", "replace"))

    def unwrap(self, wrapped: Wrapped, *, context: dict[str, str]) -> bytes:
        ciphertext = wrapped.blob.decode("ascii", "replace")
        self._ref(ciphertext)
        derived = self._is_derived()
        body = {"ciphertext": ciphertext, **({"context": common.b64(common.canonical_context(context))} if derived else {})}
        plaintext = (self._call("decrypt", "POST", f"{self._mount}/decrypt/{self._key}", body).get("data") or {}).get("plaintext")
        if not isinstance(plaintext, str):
            raise KeyProviderError("Vault decrypt returned no plaintext")
        raw = common.unb64(plaintext)
        return raw if derived else common.unbind_context(raw, context)

    def _latest_version(self) -> str:
        latest = (self._call("read key", "GET", f"{self._mount}/keys/{self._key}").get("data") or {}).get("latest_version")
        if not isinstance(latest, int) or latest < 1:
            raise KeyProviderError("Vault returned no latest key version")
        return f"v{latest}"

    def current_ref(self) -> str:
        return self._latest_version()

    def rotate(self) -> str:
        self._call("rotate key", "POST", f"{self._mount}/keys/{self._key}/rotate")
        return self._latest_version()

    def health(self) -> dict[str, Any]:
        return common.health_round_trip(self)


register(KIND, VaultTransitProvider)

LABEL = VaultTransitProvider.label
FIELDS: list[dict[str, Any]] = [
    {"key": "addr", "label": "Server address", "secret": False, "required": True, "help": "For example https://vault.example.com:8200. Plain http is accepted for loopback only."},
    {"key": "key_name", "label": "Transit key name", "secret": False, "required": True, "help": "Create it with derived=true so Vault authenticates the encryption context."},
    {"key": "mount", "label": "Transit mount", "secret": False, "required": False, "help": "Default transit."},
    {"key": "token", "label": "Token", "secret": True, "required": False, "help": "Write-only. Use this or AppRole."},
    {"key": "role_id", "label": "AppRole role ID", "secret": True, "required": False, "help": "Write-only."},
    {"key": "secret_id", "label": "AppRole secret ID", "secret": True, "required": False, "help": "Write-only."},
    {"key": "approle_mount", "label": "AppRole mount", "secret": False, "required": False, "help": "Default approle."},
    {"key": "namespace", "label": "Namespace", "secret": False, "required": False, "help": "Vault Enterprise or HCP namespace; empty for none."},
]
