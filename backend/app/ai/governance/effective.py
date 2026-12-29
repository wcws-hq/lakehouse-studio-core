# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which governance policy applies to one AI call.

The most specific assignment wins: the gateway endpoint, then the agent, then the Vyx space, then the workspace assignment. With none of them the built-in
`Internal (default)` template applies. An assignment follows the latest version of its template unless it is pinned to one.

`resolve` runs on every model call, so its answer is cached for CACHE_TTL_S and dropped at once when a template or assignment changes in this process (other
processes catch up within the TTL). When the store cannot be read the answer is the built-in `Regulated` policy built in memory (source `failsafe`): a
broken store must never make the policy more open. The returned `Effective` is shared, treat it as read-only.
"""
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

from app.ai.governance import plain, templates
from app.ai.governance.model import PolicyBody, dump
from app.ai.governance.scope import AiScope, current_scope

CACHE_TTL_S = 2.0
CACHE_MAX = 512
FAILSAFE_LOG_INTERVAL_S = 60.0
SOURCES = ("endpoint", "agent", "space", "workspace")  # most specific first
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Effective:
    body: PolicyBody
    template_id: str
    template_name: str
    version: int
    source: str  # endpoint | agent | space | workspace | default (nothing assigned) | failsafe (store unreadable)


_lock = threading.Lock()
_cache: dict[tuple[str | None, str | None, str | None], tuple[float, int, Effective]] = {}
_failsafe_logged: float | None = None
_failsafe_suppressed = 0


def invalidate() -> None:
    """Forget every cached answer."""
    templates.changed()
    with _lock:
        _cache.clear()


def _scope_ids(scope: AiScope) -> dict[str, str | None]:
    return {"endpoint": scope.endpoint, "agent": scope.agent, "space": scope.space, "workspace": templates.WORKSPACE_SCOPE_ID}


def _compute(scope: AiScope) -> tuple[Effective, list[dict[str, Any]]]:
    ids = _scope_ids(scope)
    considered = [kind for kind in SOURCES if ids[kind]]
    rows, default = templates.resolve_rows([(kind, ids[kind] or "") for kind in considered])
    assigned = dict(zip(considered, rows))
    winner = next((kind for kind in considered if assigned[kind] is not None), None)
    chain = []
    for kind in SOURCES:
        row = assigned.get(kind)
        chain.append({"scope_kind": kind, "scope_id": ids[kind], "considered": kind in assigned, "assigned": row is not None, "winner": kind == winner,
                      "template_id": row["template_id"] if row else None, "template_name": row["template_name"] if row else None,
                      "version": row["version"] if row else None, "pinned_version": row["pinned_version"] if row else None})
    chosen = assigned[winner] if winner else default
    chain.append({"scope_kind": "default", "scope_id": None, "considered": winner is None, "assigned": winner is None, "winner": winner is None,
                  "template_id": default["template_id"], "template_name": default["template_name"], "version": default["version"], "pinned_version": None})
    return Effective(PolicyBody.model_validate(chosen["body"]), chosen["template_id"], chosen["template_name"], chosen["version"], winner or "default"), chain


def _failsafe() -> Effective:
    return Effective(PolicyBody.model_validate(templates.builtin_bodies()[templates.REGULATED_ID]), templates.REGULATED_ID,
                     templates.BUILTIN_NAMES[templates.REGULATED_ID], 0, "failsafe")


def _log_failsafe() -> None:
    """Log the unreadable store with its exception at most once per `FAILSAFE_LOG_INTERVAL_S`; the calls in between only count, and the next log says how many."""
    global _failsafe_logged, _failsafe_suppressed
    now = time.monotonic()
    with _lock:
        if _failsafe_logged is not None and now - _failsafe_logged < FAILSAFE_LOG_INTERVAL_S:
            _failsafe_suppressed += 1
            return
        skipped, _failsafe_suppressed, _failsafe_logged = _failsafe_suppressed, 0, now
    log.exception("AI governance policy store unreadable: applying the built-in Regulated policy%s",
                  f" ({skipped} more calls since the last report)" if skipped else "")


def resolve(scope: AiScope | None = None) -> Effective:
    """The policy that applies to a call made for `scope` (default: the scope of the current request or run)."""
    scope = scope or current_scope()
    key = (scope.space, scope.agent, scope.endpoint)
    generation, now = templates.generation(), time.monotonic()
    with _lock:
        hit = _cache.get(key)
    if hit is not None and hit[0] > now and hit[1] == generation:
        return hit[2]
    try:
        value = _compute(scope)[0]
    except Exception:  # noqa: BLE001 - whatever is wrong with the store, the answer must be the strict policy and never an exception or an open one
        _log_failsafe()
        return _failsafe()
    with _lock:
        if len(_cache) >= CACHE_MAX:
            _cache.clear()
        _cache[key] = (now + CACHE_TTL_S, generation, value)
    return value


def describe(scope: AiScope) -> dict[str, Any]:
    """The answer for `scope` for people: where it comes from, the policy in plain sentences and the chain of scopes that were looked at."""
    effective, chain = _compute(scope)
    pinned = next((c["pinned_version"] for c in chain if c["winner"]), None)
    return {"source": effective.source, "template_id": effective.template_id, "template_name": effective.template_name, "version": effective.version,
            "pinned_version": pinned, "summary": plain.summarize(effective.body), "body": dump(effective.body), "chain": chain}
