# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which Vyx space, agent or gateway endpoint a model call is made for, so the governance policy can be overridden there.

Routers and runners wrap their work in `ai_scope(...)`; the single enforcement point (`guard.py`) and the policy resolver (`effective.py`) read it with
`current_scope()`. The scope lives in a ContextVar: worker threads started by FastAPI and asyncio tasks inherit it.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator


@dataclass(frozen=True)
class AiScope:
    space: str | None = None  # Vyx space id
    agent: str | None = None  # agent name
    endpoint: str | None = None  # gateway endpoint alias


_scope: ContextVar[AiScope] = ContextVar("ai_governance_scope", default=AiScope())


def current_scope() -> AiScope:
    return _scope.get()


@contextmanager
def ai_scope(*, space: str | None = None, agent: str | None = None, endpoint: str | None = None) -> Iterator[AiScope]:
    """Merge the given fields into the current scope for the duration of the block."""
    cur = _scope.get()
    new = AiScope(space or cur.space, agent or cur.agent, endpoint or cur.endpoint)
    token = _scope.set(new)
    try:
        yield new
    finally:
        _scope.reset(token)
