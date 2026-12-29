# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The key provider interface: whatever holds the install master key and wraps (encrypts) the workspace data keys.

Envelope encryption (see `keyring.py`): content is sealed with an AES-256-GCM key derived from a per-workspace data key; the data key is stored wrapped by
the provider. Rotating the master key re-wraps the (few) data keys and never rewrites content. A provider only ever sees data keys (32 random bytes plus an
encryption context naming the workspace and the key's purpose), never content.

`context` is bound to the wrapped key as authenticated data: AWS KMS EncryptionContext, GCP additionalAuthenticatedData, Azure Key Vault AES-GCM `aad`, Vault
Transit `context`. A key wrapped with one context does not unwrap with another, so a wrapped key copied to another workspace is useless there.
"""
from dataclasses import dataclass
from typing import Any, Callable, Protocol


class KeyProviderError(Exception):
    """The provider could not wrap or unwrap a key (unreachable, access denied, key disabled or destroyed). The message is safe to show to an administrator
    and never contains credentials or key material."""


@dataclass(frozen=True)
class Wrapped:
    provider: str  # provider id that wrapped it
    key_ref: str  # which master key or version wrapped it: local version number, KMS key version or ARN, transit key version
    blob: bytes  # provider specific ciphertext


class KeyProvider(Protocol):
    id: str  # `local`, `aws-kms`, `azure-keyvault`, `gcp-kms`, `vault-transit`
    label: str

    def wrap(self, key: bytes, *, context: dict[str, str]) -> Wrapped: ...

    def unwrap(self, wrapped: Wrapped, *, context: dict[str, str]) -> bytes: ...

    def current_ref(self) -> str:
        """The `key_ref` a wrap made now would carry."""

    def rotate(self) -> str:
        """Start using a new master key version for later wraps and return its `key_ref`. Old versions stay usable for unwrap until every wrapped key has been
        re-wrapped (`keyring.rotate_master`). Providers whose service rotates by itself (KMS automatic rotation) create a new version where the service allows it."""

    def health(self) -> dict[str, Any]:
        """{ok: bool, detail: str, latency_ms: int} after a real wrap and unwrap round trip of random bytes."""


# kind -> factory(config) -> provider. Each provider module registers itself on import; `keyring` imports them lazily by kind.
FACTORIES: dict[str, Callable[[dict[str, Any]], KeyProvider]] = {}


def register(kind: str, factory: Callable[[dict[str, Any]], KeyProvider]) -> None:
    FACTORIES[kind] = factory
