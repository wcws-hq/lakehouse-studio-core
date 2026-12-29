# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQL fragments the delete-by-age functions of the AI stores share (retention purge, `app/ai/governance/purge.py`). Everything is parameterized."""
from typing import Collection


def placeholders(n: int) -> str:
    return ",".join("?" * n)


def scope_clause(column: str, only: Collection[str] | None, skip: Collection[str]) -> tuple[str, list[str]]:
    """`(" and column in (?,..) and column not in (?,..)", args)`: rows whose scope key is one of `only` (None = any) and none of `skip`.
    `column` is a literal from the calling store, never user input."""
    sql, args = "", []
    if only is not None:
        sql += f" and {column} in ({placeholders(len(only))})"
        args += list(only)
    if skip:
        sql += f" and {column} not in ({placeholders(len(skip))})"
        args += list(skip)
    return sql, args
