# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from dataclasses import dataclass
from typing import Any, Protocol


class EngineError(Exception):
    """Raised for user-visible engine failures (bad SQL, unknown engine, connection errors)."""


# Engines whose string literals treat a backslash as an escape character. DuckDB itself does not, but a statement for the governed DuckDB engine is read as Databricks SQL first
# (`engines/dbsql.py`, backslash escapes in strings) and only then handed to DuckDB, so text built into such a statement is escaped the Databricks way; Postgres does not.
BACKSLASH_ESCAPE_ENGINES = {"spark", "chdb", "duckdb"}


def quote_string(text: str, engine: str | None) -> str:
    """`text` as a SQL string literal in the engine's dialect: quotes doubled, and backslashes too where the engine treats them as escapes."""
    text = text.replace("\\", "\\\\") if engine in BACKSLASH_ESCAPE_ENGINES else text
    return "'" + text.replace("'", "''") + "'"


def quote_ident(text: str, engine: str | None) -> str:
    """`text` as a quoted SQL identifier in the engine's dialect: Spark uses backticks (doubled inside), chDB treats a backslash as an escape inside
    quotes (so the backslash and the quote are both escaped), every other engine doubles the double quote."""
    if engine == "spark":
        return "`" + text.replace("`", "``") + "`"
    if engine == "chdb":
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return '"' + text.replace('"', '""') + '"'


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool
    governed: bool = False  # set by the governance wrapper when a row filter or column mask applied to the caller


class Engine(Protocol):
    name: str

    def execute(self, statement: str, row_limit: int = 1000) -> QueryResult: ...
    def schemas(self) -> list[dict[str, str]]: ...  # [{"catalog","schema"}]
    def tables(self, schema: str) -> list[dict[str, str]]: ...  # [{"name","type"}]
    def columns(self, schema: str, table: str) -> list[dict[str, str]]: ...  # [{"name","type"}]
