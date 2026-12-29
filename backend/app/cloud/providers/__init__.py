# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Provider registry. Each module named in MODULES exposes `PROVIDER`, a Provider subclass with a ProviderInfo."""
import importlib
from typing import Any

from app.cloud.providers.base import Provider, ProviderError, ProviderInfo
from app.stores import cloud as store

MODULES: dict[str, str] = {
    "aws": "app.cloud.providers.aws",
    "gcp": "app.cloud.providers.gcp",
    "azure": "app.cloud.providers.azure",
    "digitalocean": "app.cloud.providers.digitalocean",
    "hetzner": "app.cloud.providers.hetzner",
    "linode": "app.cloud.providers.linode",
    "vultr": "app.cloud.providers.vultr",
    "custom": "app.cloud.providers.custom",
}


def provider_class(provider_id: str) -> type[Provider]:
    if provider_id not in MODULES:
        raise ProviderError(f"unknown provider: {provider_id}", "invalid")
    return importlib.import_module(MODULES[provider_id]).PROVIDER


def infos() -> list[ProviderInfo]:
    return [provider_class(pid).info for pid in MODULES]


def info(provider_id: str) -> ProviderInfo:
    return provider_class(provider_id).info


def secret_keys(provider_id: str) -> set[str]:
    return {f.key for f in info(provider_id).fields if f.secret}


def split_values(provider_id: str, values: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split submitted form values into (config, secrets) by the provider's field spec. Unknown keys are rejected."""
    spec = {f.key: f for f in info(provider_id).fields}
    unknown = sorted(set(values) - set(spec))
    if unknown:
        raise ProviderError(f"unknown field(s) for {provider_id}: {', '.join(unknown)}", "invalid")
    config = {k: v for k, v in values.items() if not spec[k].secret and v not in (None, "")}
    secrets = {k: v for k, v in values.items() if spec[k].secret and v not in (None, "")}
    return config, secrets


def check_required(provider_id: str, config: dict[str, Any], secrets: dict[str, Any]) -> None:
    merged = {**config, **secrets}
    for f in info(provider_id).fields:
        if f.when and merged.get(f.when["key"], _default(provider_id, f.when["key"])) != f.when["equals"]:
            continue
        if f.required and merged.get(f.key) in (None, ""):
            raise ProviderError(f"{f.label} is required", "invalid")


def _default(provider_id: str, key: str) -> Any:
    return next((f.default for f in info(provider_id).fields if f.key == key), None)


def with_defaults(provider_id: str, values: dict[str, Any]) -> dict[str, Any]:
    out = {f.key: f.default for f in info(provider_id).fields if f.default is not None}
    out.update(values)
    return out


def build(connection_id: str) -> Provider:
    conn = store.get_connection(connection_id)
    values = with_defaults(conn["provider"], {**conn["config"], **store.secret_values(connection_id)})
    return provider_class(conn["provider"])(values)


def build_from_values(provider_id: str, values: dict[str, Any]) -> Provider:
    return provider_class(provider_id)(with_defaults(provider_id, values))
