# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read-only enforcement at the engine connection, below the SQL text checks.

`sqlguard.write_kind` classifies statements by their first keyword, which a SELECT calling a side-effecting function (nextval, setval,
dblink_exec, user-defined writers) passes. Engines therefore also ask `active()` and open their connection read-only:
DuckDB runs the statement in `BEGIN TRANSACTION READ ONLY`, PostgreSQL connections set `default_transaction_read_only`.

`active()` is true in a read-only environment (Settings > Environments), while a request made with an API token that lacks the `sql.write` scope is running,
and inside `enforced()`, which callers that must never write (the hosted-app SQL hook) wrap around their statements.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from app.auth import scopes
from app.env import runtime as env_runtime

_forced: ContextVar[bool] = ContextVar("engine_read_only", default=False)


@contextmanager
def enforced() -> Iterator[None]:
    token = _forced.set(True)
    try:
        yield
    finally:
        _forced.reset(token)


def active() -> bool:
    if _forced.get() or not scopes.sql_write_allowed():
        return True
    env = env_runtime.current()
    return bool(env and env["read_only"])
