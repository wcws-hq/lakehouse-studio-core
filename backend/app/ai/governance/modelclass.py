# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Is a gateway model local or external? A governance policy allows or refuses a model by this class.

The connection's `locality` setting (AI Gateway provider form, advanced option) decides. A connection that never set it falls back to the default of its
provider kind (`providers.default_locality`: Ollama, LM Studio, vLLM and other self-hosted OpenAI-compatible servers are local, hosted clouds external).
Anything that cannot be resolved, an unknown alias, a deleted connection or an unknown provider kind, is external: the class errs on the strict side.
"""
import threading
import time
from typing import Literal

from app.ai import providers
from app.stores import ai as store

CACHE_TTL_S = 2.0  # a changed `locality` setting reaches the guard within this time; guard.py asks for the class on every call
CACHE_MAX = 1024

_lock = threading.Lock()
_cache: dict[str, tuple[float, str]] = {}


def invalidate() -> None:
    with _lock:
        _cache.clear()


def _lookup(alias: str) -> Literal["local", "external"]:
    model = store.get_model_by_alias(alias)
    provider = store.get_provider(model["provider_id"]) if model else None
    if provider is None:
        return providers.EXTERNAL  # type: ignore[return-value]
    configured = provider["config"].get("locality")
    if configured in (providers.LOCAL, providers.EXTERNAL):
        return configured
    return providers.default_locality(provider["kind"])  # type: ignore[return-value]


def classify(alias: str) -> Literal["local", "external"]:
    """`local` or `external` for the model served under gateway alias `alias`."""
    now = time.monotonic()
    with _lock:
        hit = _cache.get(alias)
    if hit is not None and hit[0] > now:
        return hit[1]  # type: ignore[return-value]
    result = _lookup(alias)
    with _lock:
        if len(_cache) >= CACHE_MAX:
            _cache.clear()
        _cache[alias] = (now + CACHE_TTL_S, result)
    return result
