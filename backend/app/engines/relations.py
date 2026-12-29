# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tables a statement carries with it: rows the platform computed for the person running it, handed to the engine next to the SQL text.

The governed engine (`app/governance/engine_hook.py`) rewrites a reference to a system table (`system.access.audit`, see `app/governance/system_tables.py`)
into a reference to a one-statement relation and binds the rows here while the inner engine runs the statement. The DuckDB engine registers each bound table
on the connection it opened for the statement (`DuckDBEngine._guarded`), so the rows exist for that statement only, on that connection only, and nothing is
stored in the warehouse. An engine that cannot register them is never handed such a statement (`system_tables.substitute` refuses it with a clear message).
"""
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator, Mapping

_bound: ContextVar[Mapping[str, Any]] = ContextVar("statement_relations", default={})


def current() -> Mapping[str, Any]:
    """{relation name: pyarrow.Table} bound for the statement now running; empty when the statement carries none."""
    return _bound.get()


@contextmanager
def bound(relations: Mapping[str, Any]) -> Iterator[None]:
    """Make `relations` ({name: pyarrow.Table}) visible to the engine for the statements run inside the block."""
    token = _bound.set(dict(relations))
    try:
        yield
    finally:
        _bound.reset(token)
