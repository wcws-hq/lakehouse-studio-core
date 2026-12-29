# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Encryption at rest for AI content: the public API every store calls (see `envelope.py`, `keyring.py`, `authz.py`, `blind.py`).

    seal(value, subject=, label=)          -> "ai1.<v>.<token>"   AES-256-GCM, per-subject key from the workspace data key; "" stays ""
    open(token, subject=, label=, ...)     -> plaintext           authorization checked (`authz`); legacy plaintext passes through; raises Locked / Erased
    is_sealed / token_version / current_version
    user_subject(user_id) / WORKSPACE_SUBJECT
    blind_tokens(text) / blind_query_terms(q)                     searchable index without plaintext
    sealing_enabled() / seal_query_history()                      workspace settings `ai_protection.enabled` / `ai_protection.seal_query_history`
    Target / register_target                                      each store registers its sealed columns for migration, re-sealing and the verifier

Importing this package imports no store; the settings store is read lazily.
"""
import time

from app.aiprotect import authz  # noqa: F401 - `aiprotect.authz.system(...)` for callers
from app.aiprotect.authz import WORKSPACE_SUBJECT
from app.aiprotect.blind import blind_query_terms, blind_tokens
from app.aiprotect.envelope import SEALED_PREFIX, is_sealed, open, seal, token_version, user_subject  # noqa: A004
from app.aiprotect.errors import AiProtectError, Corrupt, Erased, KeyringError, Locked
from app.aiprotect.migrate import Target, register_target

ENABLED_SETTING = "ai_protection.enabled"
SEAL_QUERY_HISTORY_SETTING = "ai_protection.seal_query_history"
SETTING_TTL_SECONDS = 1.0  # a hot path (every chat save) must not read the settings database each time
_settings: tuple[float, bool, bool] | None = None


def current_version() -> int:
    """The data key version that seals new content."""
    from app.aiprotect import keyring
    return keyring.current_version()


def _read_settings() -> tuple[bool, bool]:
    global _settings
    now = time.monotonic()
    if _settings is None or now - _settings[0] >= SETTING_TTL_SECONDS:
        from app.stores import settings as store
        values = store.get_settings()
        _settings = (now, bool(values[ENABLED_SETTING]), bool(values[SEAL_QUERY_HISTORY_SETTING]))
    return _settings[1], _settings[2]


def forget_settings() -> None:
    """Called after the settings changed so the next read sees them at once."""
    global _settings
    _settings = None


def sealing_enabled() -> bool:
    return _read_settings()[0]


def seal_query_history() -> bool:
    enabled, history = _read_settings()
    return enabled and history


__all__ = ["AiProtectError", "Corrupt", "Erased", "KeyringError", "Locked", "SEALED_PREFIX", "Target", "WORKSPACE_SUBJECT", "blind_query_terms", "blind_tokens",
           "current_version", "forget_settings", "is_sealed", "open", "register_target", "seal", "seal_query_history", "sealing_enabled", "token_version", "user_subject"]
