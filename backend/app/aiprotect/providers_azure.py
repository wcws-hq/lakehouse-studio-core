# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Azure Key Vault key provider (`azure-keyvault`) over the Key Vault REST API 7.4 (no azure-keyvault-keys SDK; tokens from azure-identity).

config: vault_url (https://<vault>.vault.azure.net or a Managed HSM URL), key_name, key_version? (pin a version; default = the key's current version),
algorithm? (`RSA-OAEP-256` default, `RSA-OAEP`, `A256KW` and `A256GCM` for Managed HSM AES keys), tenant_id? + client_id? + client_secret? (service principal;
else DefaultAzureCredential: environment, workload identity, managed identity, developer sign-in), authority? (Entra authority host, sovereign clouds).

Context binding, the exact limit: `wrapkey`/`unwrapkey` with RSA keys (and A256KW) take no authenticated data, so the service cannot bind the encryption
context. The wrapped bytes are therefore `data key || sha256(canonical context JSON)`; on unwrap the digest is compared in constant time and a different
context fails. Anyone who can call the Key Vault key can still unwrap a copied blob (the digest is not secret): what the digest prevents is this application
accepting a wrapped key moved to another workspace or purpose. `A256GCM` (Managed HSM only) uses the service's real `aad` and needs no digest.

The blob is a JSON envelope `{"alg", "v", "iv"?, "tag"?}` (base64url) so a later change of the configured algorithm never breaks older wraps.
`key_ref` is the key version id (`kid`), e.g. https://v.vault.azure.net/keys/name/<version>; unwrap uses the name and version in the ref with the configured
vault_url (the host inside a stored ref is never contacted).
"""
import json
import re
from typing import Any

from app.aiprotect import providers_common as common
from app.aiprotect.provider import KeyProviderError, Wrapped, register

KIND = "azure-keyvault"
API_VERSION = "7.4"
SCOPE = "https://vault.azure.net/.default"
ALG_RSA_OAEP_256 = "RSA-OAEP-256"
ALGORITHMS = (ALG_RSA_OAEP_256, "RSA-OAEP", "A256KW", "A256GCM")
_NAME = re.compile(r"^[0-9A-Za-z-]{1,127}$")
_VERSION = re.compile(r"^[0-9a-fA-F]{1,64}$")
_KID = re.compile(r"^https?://[^/]+/keys/([0-9A-Za-z-]{1,127})/([0-9a-fA-F]{1,64})/?$")


class AzureKeyVaultProvider:
    id = KIND
    label = "Azure Key Vault"

    def __init__(self, config: dict[str, Any], *, credential: Any = None, transport: Any = None) -> None:
        self._vault = common.checked_endpoint(common.require_str(config, "vault_url", kind=KIND), kind=KIND, name="vault_url")
        self._name = common.require_str(config, "key_name", kind=KIND)
        if not _NAME.match(self._name):
            raise KeyProviderError(f"{KIND}: 'key_name' may contain letters, digits and dashes only")
        self._version = common.require_str(config, "key_version", kind=KIND, required=False)
        if self._version and not _VERSION.match(self._version):
            raise KeyProviderError(f"{KIND}: 'key_version' must be a hexadecimal version id")
        self._alg = common.require_str(config, "algorithm", kind=KIND, required=False) or ALG_RSA_OAEP_256
        if self._alg not in ALGORITHMS:
            raise KeyProviderError(f"{KIND}: 'algorithm' must be one of {', '.join(ALGORITHMS)}")
        tenant, client_id, secret = (common.require_str(config, n, kind=KIND, required=False) for n in ("tenant_id", "client_id", "client_secret"))
        if any((tenant, client_id, secret)) and not all((tenant, client_id, secret)):
            raise KeyProviderError(f"{KIND}: tenant_id, client_id and client_secret must be given together (or none, to use the default credential chain)")
        authority = common.require_str(config, "authority", kind=KIND, required=False)
        self._scrub = common.Scrubber(secret)
        self._credential = credential or self._build_credential(tenant, client_id, secret, authority)
        self._http = common.http_client(transport)

    def _build_credential(self, tenant: str, client_id: str, secret: str, authority: str) -> Any:
        from azure.identity import ClientSecretCredential, DefaultAzureCredential

        extra = {"authority": authority} if authority else {}
        try:
            if tenant:
                return ClientSecretCredential(tenant, client_id, secret, **extra)
            return DefaultAzureCredential(**extra)
        except Exception as e:  # azure-identity raises ValueError for malformed ids
            raise KeyProviderError(self._scrub(f"{KIND}: invalid credentials configuration: {type(e).__name__}")) from None

    def _headers(self) -> dict[str, str]:
        try:
            token = self._credential.get_token(SCOPE).token
        except Exception as e:  # azure.core.exceptions.ClientAuthenticationError, CredentialUnavailableError, transport errors
            raise KeyProviderError(self._scrub(f"Azure sign-in failed: {type(e).__name__}")) from None
        self._scrub.add(token)
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _call(self, what: str, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"params": {"api-version": API_VERSION}, "headers": self._headers()}
        if body is not None:
            kwargs["json"] = body
        return common.request(self._http, self._scrub, f"Azure Key Vault {what}", method, f"{self._vault}{path}", **kwargs)

    def _current_kid(self) -> str:
        path = f"/keys/{self._name}" + (f"/{self._version}" if self._version else "")
        kid = (self._call("get key", "GET", path).get("key") or {}).get("kid")
        if not isinstance(kid, str) or not _KID.match(kid):
            raise KeyProviderError("Azure Key Vault returned a key without a usable version id")
        return kid

    @staticmethod
    def _name_version(kid: str) -> tuple[str, str]:
        m = _KID.match(kid or "")
        if not m:
            raise KeyProviderError("The wrapped key has no valid Azure Key Vault key version reference")
        return m.group(1), m.group(2)

    def wrap(self, key: bytes, *, context: dict[str, str]) -> Wrapped:
        common.check_key_bytes(key)
        kid = self._current_kid()
        name, version = self._name_version(kid)
        if self._alg == "A256GCM":
            out = self._call("encrypt", "POST", f"/keys/{name}/{version}/encrypt",
                             {"alg": self._alg, "value": common.b64u(bytes(key)), "aad": common.b64u(common.canonical_context(context))})
            envelope = {"alg": self._alg, "v": out.get("value"), "iv": out.get("iv"), "tag": out.get("authenticationTag")}
            if not all(isinstance(envelope[k], str) for k in ("v", "iv", "tag")):
                raise KeyProviderError("Azure Key Vault encrypt returned an incomplete result")
        else:
            out = self._call("wrap key", "POST", f"/keys/{name}/{version}/wrapkey", {"alg": self._alg, "value": common.b64u(common.bind_context(key, context))})
            envelope = {"alg": self._alg, "v": out.get("value")}
            if not isinstance(envelope["v"], str):
                raise KeyProviderError("Azure Key Vault wrapkey returned an incomplete result")
        return Wrapped(KIND, out.get("kid") if isinstance(out.get("kid"), str) and _KID.match(out["kid"]) else kid, json.dumps(envelope, separators=(",", ":")).encode())

    def unwrap(self, wrapped: Wrapped, *, context: dict[str, str]) -> bytes:
        try:
            env = json.loads(wrapped.blob)
            alg, value = env["alg"], env["v"]
            if alg not in ALGORITHMS or not isinstance(value, str):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise KeyProviderError("The wrapped key is not an Azure Key Vault blob") from None
        name, version = self._name_version(wrapped.key_ref)
        if alg == "A256GCM":
            if not isinstance(env.get("iv"), str) or not isinstance(env.get("tag"), str):
                raise KeyProviderError("The wrapped key is not an Azure Key Vault blob")
            out = self._call("decrypt", "POST", f"/keys/{name}/{version}/decrypt",
                             {"alg": alg, "value": value, "iv": env["iv"], "tag": env["tag"], "aad": common.b64u(common.canonical_context(context))})
            return common.unb64u(self._value(out))
        out = self._call("unwrap key", "POST", f"/keys/{name}/{version}/unwrapkey", {"alg": alg, "value": value})
        return common.unbind_context(common.unb64u(self._value(out)), context)

    @staticmethod
    def _value(out: dict[str, Any]) -> str:
        value = out.get("value")
        if not isinstance(value, str):
            raise KeyProviderError("Azure Key Vault returned no value")
        return value

    def current_ref(self) -> str:
        return self._current_kid()

    def rotate(self) -> str:
        """Key Vault key rotation (`POST /keys/{name}/rotate`): creates a new key version; returns its `kid`."""
        kid = (self._call("rotate key", "POST", f"/keys/{self._name}/rotate").get("key") or {}).get("kid")
        if not isinstance(kid, str) or not _KID.match(kid):
            raise KeyProviderError("Azure Key Vault rotation returned no key version id")
        return kid

    def health(self) -> dict[str, Any]:
        return common.health_round_trip(self)


register(KIND, AzureKeyVaultProvider)

LABEL = AzureKeyVaultProvider.label
FIELDS: list[dict[str, Any]] = [
    {"key": "vault_url", "label": "Vault URL", "secret": False, "required": True, "help": "For example https://my-vault.vault.azure.net."},
    {"key": "key_name", "label": "Key name", "secret": False, "required": True, "help": "An RSA key with wrapKey and unwrapKey operations (Managed HSM: AES keys for A256KW or A256GCM)."},
    {"key": "key_version", "label": "Key version", "secret": False, "required": False, "help": "Pin a version; empty uses the current version and follows rotation."},
    {"key": "algorithm", "label": "Algorithm", "secret": False, "required": False, "help": "RSA-OAEP-256 (default), RSA-OAEP, A256KW or A256GCM."},
    {"key": "tenant_id", "label": "Tenant ID", "secret": False, "required": False, "help": "Service principal sign-in; leave tenant, client and secret empty to use the server's managed identity or environment."},
    {"key": "client_id", "label": "Client ID", "secret": False, "required": False, "help": "Service principal application id."},
    {"key": "client_secret", "label": "Client secret", "secret": True, "required": False, "help": "Write-only."},
    {"key": "authority", "label": "Authority host", "secret": False, "required": False, "help": "Only for sovereign clouds, for example login.chinacloudapi.cn."},
]
