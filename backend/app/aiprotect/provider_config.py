# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which key provider this install uses, and its configuration (`<control dir>/aiprotect/provider.json`, install-wide: every environment shares it).

    {"active": {kind, config, secrets}, "pending": {kind, config, secrets} | null}

`config` holds the non-secret fields; `secrets` is one `app.git.vault.Vault('aiprotect')` token holding the secret fields (the vault key sits next to the file in
the same owner-only directory). `pending` exists only while a provider switch re-wraps the keyrings: unwrap tries the provider that wrapped a key first and the
other one second, so a crash halfway leaves every key readable and rerunning the switch finishes it (`rotation.switch_provider`). A missing file means `local`.

Provider modules are imported lazily by kind, so an absent or broken KMS module never prevents startup; only choosing that kind fails.
"""
import fcntl
import importlib
import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.aiprotect import provider as provider_api
from app.aiprotect.errors import KeyringError
from app.aiprotect.provider import KeyProvider, KeyProviderError, Wrapped
from app.aiprotect.providers_local import FILE_MODE, protect_dir, write_private
from app.git.vault import Vault

DEFAULT_KIND = "local"
KIND_MODULES: dict[str, str] = {
    "local": "providers_local",
    "aws-kms": "providers_aws",
    "azure-keyvault": "providers_azure",
    "gcp-kms": "providers_gcp",
    "vault-transit": "providers_vault",
}
LOCK_TIMEOUT_SECONDS = 30.0
LOCK_POLL_SECONDS = 0.05
_FILE = "provider.json"
_LOCK_FILE = "keys.lock"

_cache_lock = threading.Lock()
_cache: tuple[tuple[str, int], "ProviderSet"] | None = None
_op_lock = threading.RLock()


class ProviderSet:
    """The provider instances built from provider.json."""

    def __init__(self, doc: dict[str, Any], active: KeyProvider, pending: KeyProvider | None) -> None:
        self.doc, self.active, self.pending = doc, active, pending

    def ordered_for(self, provider_id: str) -> list[KeyProvider]:
        both = [p for p in (self.active, self.pending) if p is not None]
        return sorted(both, key=lambda p: p.id != provider_id)


def _vault() -> Vault:
    return Vault("aiprotect", folder=protect_dir())


def _module(kind: str) -> Any:
    name = KIND_MODULES.get(kind)
    if name is None:
        raise KeyringError(f"Unknown key provider '{kind}'", status=400, code="unknown_provider")
    try:
        return importlib.import_module(f"app.aiprotect.{name}")
    except ImportError as e:
        raise KeyringError(f"The {kind} key provider is not available in this install", status=503, code="provider_unavailable") from e


def kinds() -> list[dict[str, Any]]:
    """Every selectable kind with its label and form fields: [{kind, label, available, fields: [{key, label, secret, required, help}]}]."""
    out = []
    for kind in KIND_MODULES:
        try:
            mod = _module(kind)
            out.append({"kind": kind, "label": getattr(mod, "LABEL", kind), "available": True, "fields": list(getattr(mod, "FIELDS", []))})
        except KeyringError:
            out.append({"kind": kind, "label": kind, "available": False, "fields": []})
    return out


def field_names(kind: str) -> dict[str, bool]:
    """{field key: is secret} of a provider kind."""
    return {f["key"]: bool(f.get("secret")) for f in getattr(_module(kind), "FIELDS", [])}


def build(kind: str, config: dict[str, Any], secrets: dict[str, Any]) -> KeyProvider:
    """A provider instance from a flat configuration. Unknown fields are refused; the factory validates the values."""
    _module(kind)
    known = field_names(kind)
    unknown = sorted((set(config) | set(secrets)) - set(known))
    if unknown:
        raise KeyringError(f"Unknown {kind} setting: {', '.join(unknown)}", status=400, code="invalid_provider_config")
    factory = provider_api.FACTORIES.get(kind)
    if factory is None:
        raise KeyringError(f"The {kind} key provider did not register itself", status=503, code="provider_unavailable")
    try:
        return factory({**config, **secrets})
    except KeyProviderError as e:
        raise KeyringError(str(e), status=400, code="invalid_provider_config") from e


def _default_doc() -> dict[str, Any]:
    return {"active": {"kind": DEFAULT_KIND, "config": {}, "secrets": ""}, "pending": None}


def _read_doc() -> dict[str, Any]:
    path = protect_dir() / _FILE
    if not path.exists():
        return _default_doc()
    try:
        doc = json.loads(path.read_text())
        doc["active"]["kind"]  # noqa: B018 - shape check
        return doc
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise KeyringError("The key provider configuration is damaged", status=503, code="provider_config_damaged") from e


def _instance(entry: dict[str, Any]) -> KeyProvider:
    return build(entry["kind"], entry.get("config", {}), _vault().decrypt(entry.get("secrets", "")))


def current() -> ProviderSet:
    """The provider set of the file as it is now (rebuilt when another process or this one changed it)."""
    global _cache
    path = protect_dir() / _FILE
    stamp = (str(path), path.stat().st_mtime_ns if path.exists() else 0)
    with _cache_lock:
        if _cache is not None and _cache[0] == stamp:
            return _cache[1]
        doc = _read_doc()
        built = ProviderSet(doc, _instance(doc["active"]), _instance(doc["pending"]) if doc.get("pending") else None)
        _cache = (stamp, built)
        return built


def active_provider() -> KeyProvider:
    return current().active


def save(active: dict[str, Any], pending: dict[str, Any] | None) -> None:
    """Persist the document atomically (mode 600) and drop the cached instances."""
    global _cache
    write_private(protect_dir() / _FILE, json.dumps({"active": active, "pending": pending}).encode())
    with _cache_lock:
        _cache = None


def entry(kind: str, config: dict[str, Any], secrets: dict[str, Any]) -> dict[str, Any]:
    return {"kind": kind, "config": config, "secrets": _vault().encrypt(secrets)}


def secrets_of(e: dict[str, Any]) -> dict[str, Any]:
    return _vault().decrypt(e.get("secrets", ""))


def unwrap(wrapped: Wrapped, context: dict[str, str]) -> bytes:
    last: KeyProviderError | None = None
    for p in current().ordered_for(wrapped.provider):
        try:
            return p.unwrap(wrapped, context=context)
        except KeyProviderError as e:
            last = e
    raise KeyringError(str(last), status=503, code="key_provider_error")


def wrap(key: bytes, context: dict[str, str], provider: KeyProvider | None = None) -> Wrapped:
    try:
        return (provider or active_provider()).wrap(key, context=context)
    except KeyProviderError as e:
        raise KeyringError(str(e), status=503, code="key_provider_error") from e


def public_view() -> dict[str, Any]:
    """The configuration as the API shows it: non-secret fields as stored, secret fields as {set: true} only."""
    doc = current().doc
    act = doc["active"]
    names = field_names(act["kind"])
    secret_values = secrets_of(act)
    return {"kind": act["kind"], "config": act.get("config", {}),
            "secrets": {k: {"set": True} for k in names if names[k] and secret_values.get(k)}, "switching": bool(doc.get("pending"))}


@contextmanager
def exclusive() -> Iterator[None]:
    """Serialises key operations that rewrite wrapped keys (master rotation, provider switch, data key rotation) across threads and processes. Waits at most
    LOCK_TIMEOUT_SECONDS, then answers 409 instead of hanging."""
    if not _op_lock.acquire(timeout=LOCK_TIMEOUT_SECONDS):
        raise KeyringError("Another key operation is running; try again in a moment", status=409, code="key_operation_busy")
    try:
        with open(protect_dir() / _LOCK_FILE, "a+") as lock:
            Path(lock.name).chmod(FILE_MODE)
            deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise KeyringError("Another key operation is running; try again in a moment", status=409, code="key_operation_busy") from None
                    time.sleep(LOCK_POLL_SECONDS)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
    finally:
        _op_lock.release()

