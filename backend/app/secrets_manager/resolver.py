# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Run-time resolution of `{{secrets/<scope>/<key>}}` references.

Scope tokens: `workspace` (shared by every environment), `env` (this environment) and `user` (the person the run acts as). Stored configs keep
the reference text; a consumer calls `resolve` on the value it is about to use, at the moment it uses it, with the identity the run acts as.
Every resolved secret is checked (CAN_USE for the identity), stamps the secret's last use and writes a `secret.use` audit row that carries the
name, version and context (never the value). A failure raises `ResolutionError` with a message that is safe to show in a log.

Resolved values are added to the caller's `Redactor`, which the caller applies to the logs and output of the run.
"""
import json
import re
import threading
import time
from typing import Any

from app.secrets_manager import access
from app.secrets_manager.redaction import PROCESS, Redactor
from app.stores import secrets as store
from app.stores import settings as settings_store

REF = re.compile(r"\{\{\s*secrets/(workspace|env|user)/([A-Za-z0-9][A-Za-z0-9_.\-]{0,127})\s*\}\}")
_ANONYMOUS = "anonymous"


class ResolutionError(Exception):
    """A reference could not be resolved. The message names the secret and the identity, never a value."""
    status = 403


def parse(ref: str) -> tuple[str, str]:
    """('env', 'db_password') from `env/db_password` or `{{secrets/env/db_password}}`."""
    text = ref.strip()
    m = REF.fullmatch(text) or re.fullmatch(r"(workspace|env|user)/([A-Za-z0-9][A-Za-z0-9_.\-]{0,127})", text)
    if not m:
        raise ResolutionError(f"'{ref[:80]}' is not a secret reference. Use <scope>/<name> with scope workspace, env or user, for example env/db_password")
    return m.group(1), m.group(2)


def references(obj: Any) -> list[tuple[str, str]]:
    """Every distinct (scope, key) referenced by a string, or by any string inside a dict or list."""
    found: dict[tuple[str, str], None] = {}

    def walk(x: Any) -> None:
        if isinstance(x, str):
            for m in REF.finditer(x):
                found[(m.group(1), m.group(2))] = None
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                walk(v)

    walk(obj)
    return list(found)


def contains(obj: Any) -> bool:
    return bool(references(obj))


def _audit(principal: dict[str, Any], s: dict[str, Any] | None, scope: str, key: str, context: str, outcome: str, version: int | None = None) -> None:
    details: dict[str, Any] = {"ref": f"{scope}/{key}", "context": context}
    if version is not None:
        details["version"] = version
    settings_store.record_audit(principal.get("username") or _ANONYMOUS, "secret.use", "secret", s["id"] if s else None, f"{scope}/{key}", details, outcome,
                                actor_id=principal.get("id"))


def use(scope: str, key: str, principal: dict[str, Any], context: str) -> str:
    """The clear value of one secret for a run that acts as `principal`. Audited; raises ResolutionError when missing or not permitted."""
    pid = principal.get("id")
    s = store.find(scope, key, pid if scope == "user" else None) if pid else None
    if s is None or not access.holds(principal, s, access.USE):
        _audit(principal, s if pid else None, scope, key, context, "denied")
        who = principal.get("username") or _ANONYMOUS
        raise ResolutionError(f"Secret '{scope}/{key}' was not found, or {who} is not allowed to use it")
    value, version = store.read_value(s["id"])
    PROCESS.add(value)
    store.record_use(s["id"], principal.get("username") or _ANONYMOUS, context)
    _audit(principal, s, scope, key, context, "success", version)
    return value


def resolve(obj: Any, principal: dict[str, Any], context: str, redactor: Redactor | None = None) -> Any:
    """`obj` (a string, or dicts and lists of them) with every reference replaced by its value. Each distinct secret is fetched, checked and
    audited once per call. Values go into `redactor` so the run's logs and output can be masked."""
    if not contains(obj):
        return obj
    values: dict[tuple[str, str], str] = {}

    def fetch(m: re.Match[str]) -> str:
        pair = (m.group(1), m.group(2))
        if pair not in values:
            values[pair] = use(pair[0], pair[1], principal, context)
            if redactor is not None:
                redactor.add(values[pair])
        return values[pair]

    def walk(x: Any) -> Any:
        if isinstance(x, str):
            return REF.sub(fetch, x)
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items()}
        if isinstance(x, list):
            return [walk(v) for v in x]
        if isinstance(x, tuple):
            return tuple(walk(v) for v in x)
        return x

    return walk(obj)


def check_usable(obj: Any, principal: dict[str, Any]) -> None:
    """Raises ResolutionError when `principal` may not use a secret that `obj` references (or it does not exist). Reads no value and writes no
    audit row: a form calls it at save time so a mistake shows there and not at the next run."""
    pid = principal.get("id")
    for scope, key in references(obj):
        s = store.find(scope, key, pid if scope == "user" else None) if pid else None
        if s is None or not access.holds(principal, s, access.USE):
            raise ResolutionError(f"Secret '{scope}/{key}' was not found, or {principal.get('username') or _ANONYMOUS} is not allowed to use it")


# A stored connection (Git credential, cloud connection) is used by background code many times a minute; each use would otherwise write an audit row.
# Resolved values are kept in this process for SERVICE_TTL seconds, so a rotated secret reaches such a connection within a minute.
SERVICE_TTL = 60.0
_service_cache: dict[tuple[str, str], tuple[float, Any]] = {}
_service_lock = threading.Lock()
_MAX_CACHED = 256


def resolve_for_owner(obj: Any, owner: str | None, context: str) -> Any:
    """`obj` with its secret references replaced, acting as `owner`, the person who saved the connection that holds them. A connection delegates the
    secret: whoever may use the connection (its sharing rules decide) reaches the secret through it, and the owner needs CAN_USE on the secret."""
    if not contains(obj):
        return obj
    key = (owner or "", json.dumps(obj, sort_keys=True, default=str))
    now = time.monotonic()
    with _service_lock:
        hit = _service_cache.get(key)
        if hit and now - hit[0] < SERVICE_TTL:
            return hit[1]
    principal = settings_store.principal_by_username(owner) if owner else None
    if principal is None:
        raise ResolutionError(f"{context} refers to secrets, but its owner ({owner or 'unknown'}) is not an active account")
    resolved = resolve(obj, principal, context)
    with _service_lock:
        if len(_service_cache) >= _MAX_CACHED:
            _service_cache.clear()
        _service_cache[key] = (now, resolved)
    return resolved
