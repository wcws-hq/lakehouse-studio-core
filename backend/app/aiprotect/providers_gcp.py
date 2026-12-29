# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Google Cloud KMS key provider (`gcp-kms`) over the Cloud KMS v1 REST API (google-auth for tokens, httpx for calls; no google-cloud-kms SDK).

config: key_name (`projects/P/locations/L/keyRings/R/cryptoKeys/K`, a symmetric ENCRYPT_DECRYPT key), service_account_json? (the key file's JSON, text or object;
else application default credentials: environment, workload identity, GCE/GKE metadata server), endpoint? (default https://cloudkms.googleapis.com; a regional or
Private Service Connect endpoint, or a test double).

wrap = `POST {endpoint}/v1/{key_name}:encrypt` with `plaintext` and `additionalAuthenticatedData` (the canonical JSON of the context, base64); unwrap =
`:decrypt` (the service picks the key version from the ciphertext). `key_ref` = the CryptoKeyVersion resource name returned by encrypt. `rotate()` creates a new
CryptoKeyVersion, waits (bounded) until it is ENABLED and makes it the primary with `:updatePrimary`; older versions keep decrypting.
"""
import json
import re
import time
from typing import Any

from app import netsafe
from app.aiprotect import providers_common as common
from app.aiprotect.provider import KeyProviderError, Wrapped, register

KIND = "gcp-kms"
DEFAULT_ENDPOINT = "https://cloudkms.googleapis.com"
SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
_KEY_NAME = re.compile(r"^projects/[^/\s]+/locations/[^/\s]+/keyRings/[^/\s]+/cryptoKeys/[^/\s]+$")
ENABLE_POLL_ATTEMPTS = 10  # a new version of a software key is ENABLED at once; HSM keys need a few seconds to generate
ENABLE_POLL_SECONDS = 1.0
_SA_FIELDS = ("client_email", "private_key", "token_uri")


class GcpKmsProvider:
    id = KIND
    label = "Google Cloud KMS"

    def __init__(self, config: dict[str, Any], *, credentials: Any = None, transport: Any = None) -> None:
        self._key = common.require_str(config, "key_name", kind=KIND)
        if not _KEY_NAME.match(self._key):
            raise KeyProviderError(f"{KIND}: 'key_name' must look like projects/P/locations/L/keyRings/R/cryptoKeys/K")
        self._endpoint = common.checked_endpoint(common.require_str(config, "endpoint", kind=KIND, required=False) or DEFAULT_ENDPOINT, kind=KIND, name="endpoint")
        info = self._service_account(config.get("service_account_json"))
        self._scrub = common.Scrubber(*[str(info[f]) for f in ("private_key", "private_key_id") if info and info.get(f)])
        self._auth_request: Any = None
        self._credentials = credentials or self._build_credentials(info)
        self._http = common.http_client(transport)

    @staticmethod
    def _service_account(raw: Any) -> dict[str, Any] | None:
        if raw in (None, ""):
            return None
        try:
            info = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (ValueError, TypeError):
            raise KeyProviderError(f"{KIND}: 'service_account_json' is not valid JSON") from None
        missing = [f for f in _SA_FIELDS if not isinstance(info.get(f), str) or not info[f]]
        if info.get("type") != "service_account" or missing:
            raise KeyProviderError(f"{KIND}: 'service_account_json' must be a service account key file (missing: {', '.join(missing) or 'type'})")
        return info

    def _build_credentials(self, info: dict[str, Any] | None) -> Any:
        import google.auth
        import google.auth.transport.requests
        from google.auth import exceptions as gexc
        from google.oauth2 import service_account

        try:
            if info:
                common.checked_endpoint(info["token_uri"], kind=KIND, name="service_account_json.token_uri")
                self._auth_request = google.auth.transport.requests.Request(netsafe.requests_session(timeout=(common.CONNECT_TIMEOUT_SECONDS, common.IO_TIMEOUT_SECONDS)))
                return service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
            self._auth_request = google.auth.transport.requests.Request()
            return google.auth.default(scopes=SCOPES)[0]
        except (gexc.GoogleAuthError, ValueError) as e:
            raise KeyProviderError(self._scrub(f"{KIND}: credentials are not usable: {type(e).__name__}")) from None

    def _headers(self) -> dict[str, str]:
        from google.auth import exceptions as gexc

        try:
            if not self._credentials.valid:
                self._credentials.refresh(self._auth_request)
            token = self._credentials.token
        except (gexc.GoogleAuthError, OSError) as e:
            raise KeyProviderError(self._scrub(f"Google sign-in failed: {type(e).__name__}")) from None
        self._scrub.add(token)
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _call(self, what: str, path: str, body: dict[str, Any] | None = None, *, method: str = "POST") -> dict[str, Any]:
        kwargs: dict[str, Any] = {"headers": self._headers()}
        if body is not None:
            kwargs["json"] = body
        return common.request(self._http, self._scrub, f"Cloud KMS {what}", method, f"{self._endpoint}/v1/{path}", **kwargs)

    @staticmethod
    def _aad(context: dict[str, str]) -> str:
        return common.b64(common.canonical_context(context))

    def wrap(self, key: bytes, *, context: dict[str, str]) -> Wrapped:
        common.check_key_bytes(key)
        out = self._call("encrypt", f"{self._key}:encrypt", {"plaintext": common.b64(bytes(key)), "additionalAuthenticatedData": self._aad(context)})
        ciphertext, name = out.get("ciphertext"), out.get("name")
        if not isinstance(ciphertext, str) or not isinstance(name, str):
            raise KeyProviderError("Cloud KMS encrypt returned an incomplete result")
        return Wrapped(KIND, name, common.unb64(ciphertext))

    def unwrap(self, wrapped: Wrapped, *, context: dict[str, str]) -> bytes:
        out = self._call("decrypt", f"{self._key}:decrypt", {"ciphertext": common.b64(wrapped.blob), "additionalAuthenticatedData": self._aad(context)})
        plaintext = out.get("plaintext")
        if not isinstance(plaintext, str):
            raise KeyProviderError("Cloud KMS decrypt returned no plaintext")
        return common.unb64(plaintext)

    def current_ref(self) -> str:
        primary = (self._call("get key", self._key, method="GET").get("primary") or {}).get("name")
        if not isinstance(primary, str):
            raise KeyProviderError("The Cloud KMS key has no primary version (use a symmetric ENCRYPT_DECRYPT key)")
        return primary

    def rotate(self) -> str:
        version = self._call("create key version", f"{self._key}/cryptoKeyVersions", {}).get("name")
        if not isinstance(version, str) or not version.startswith(f"{self._key}/cryptoKeyVersions/"):
            raise KeyProviderError("Cloud KMS returned no new key version")
        for attempt in range(ENABLE_POLL_ATTEMPTS):
            state = self._call("get key version", version, method="GET").get("state")
            if state == "ENABLED":
                break
            if state != "PENDING_GENERATION":
                raise KeyProviderError(f"The new Cloud KMS key version is {state or 'in an unknown state'}")
            if attempt + 1 < ENABLE_POLL_ATTEMPTS:
                time.sleep(ENABLE_POLL_SECONDS)
        else:
            raise KeyProviderError("The new Cloud KMS key version is still being generated; retry the rotation shortly")
        self._call("make primary", f"{self._key}:updatePrimary", {"cryptoKeyVersionId": version.rsplit("/", 1)[1]})
        return version

    def health(self) -> dict[str, Any]:
        return common.health_round_trip(self)


register(KIND, GcpKmsProvider)

LABEL = GcpKmsProvider.label
FIELDS: list[dict[str, Any]] = [
    {"key": "key_name", "label": "Key resource name", "secret": False, "required": True, "help": "projects/P/locations/L/keyRings/R/cryptoKeys/K, a symmetric encrypt/decrypt key."},
    {"key": "service_account_json", "label": "Service account key (JSON)", "secret": True, "required": False, "help": "Write-only. Leave empty to use the server's application default credentials."},
    {"key": "endpoint", "label": "Endpoint", "secret": False, "required": False, "help": "Only for a regional or Private Service Connect endpoint; default https://cloudkms.googleapis.com."},
]
