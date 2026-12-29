# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The table-valued AI functions on the DuckDB engine: `vector_search(...)` and `ai_forecast(...)`.

DuckDB cannot be given a Python table function, and a table function cannot be handed a relation. So a statement that calls one is rewritten, on the connection that is about to
run it, *after* governance planned it (table access, row filters and column masks are already part of the text) and before DuckDB sees it:

* `vector_search(index => 'name', query_text => q, ...)` becomes a subquery over the scalar UDF `__vector_search`, which returns the hits as JSON text, typed by the columns of the
  index (`retrieval.vector_search_table`). Arguments that are columns work, so `LATERAL (SELECT * FROM vector_search(...))` searches once per row.
* `ai_forecast((SELECT ...), horizon => ..., time_col => ..., value_col => ...)` runs the subquery on this connection (CTEs it reads are carried along), forecasts it in Python
  (`forecast.expand`), registers the result as a one-statement relation and reads from that.

`TABLE(name)` and `TABLE(SELECT ...)`, the Databricks way to pass a relation, were already turned into the subquery by the translation of Databricks SQL (engines/dbsql.py), before
governance looked at the text. A relation given any other way is refused here, because only a subquery is a place governance has checked.

Each handler gets an `Invocation` (the call, its arguments, the connection) and returns the expression that takes the call's place. It raises `FunctionError` for a wrong argument;
the statement then fails with that message (an `EngineError`).
"""
import re
from typing import Any, Callable

import duckdb
import pyarrow as pa
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.engines.base import EngineError
from app.engines.statement import FunctionError

NAMES = ("ai_forecast", "vector_search")
_MENTION = re.compile(r"\b(?:" + "|".join(NAMES) + r")\s*\(", re.I)
_EXPLAIN = re.compile(r"^(\s*explain\s+(?:analy[sz]e\s+|\([^)]*\)\s*)?)(.*)$", re.I | re.S)


class Invocation:
    """One call of a table function in a statement."""

    def __init__(self, conn: duckdb.DuckDBPyConnection, node: exp.Table, serial: int) -> None:
        self.conn = conn
        self.node = node
        self.serial = serial
        call = node.this
        assert isinstance(call, exp.Anonymous)
        self.name = call.name.lower()
        self.positional: list[exp.Expression] = []
        self.named: dict[str, exp.Expression] = {}
        for arg in call.expressions:
            if isinstance(arg, (exp.Kwarg, exp.PropertyEQ)):
                key = str(arg.this.name).lower()
                if key in self.named:
                    raise FunctionError(f"{self.name}: the argument '{key}' is given twice")
                self.named[key] = arg.expression
            else:
                self.positional.append(arg)

    @property
    def statement_id(self) -> str:
        from app.docintel.sqlfuncs.duckdb_udfs import VARIABLE

        return f"getvariable('{VARIABLE}')"

    def reject_unknown(self, allowed: set[str]) -> None:
        unknown = sorted(set(self.named) - allowed)
        if unknown:
            raise FunctionError(f"{self.name} has no argument named {', '.join(repr(u) for u in unknown)}. The arguments are: {', '.join(sorted(allowed))}")

    def is_constant(self, name: str) -> bool:
        """Whether the argument `name` was given and does not depend on a column or a subquery."""
        expr = self.named.get(name)
        return expr is not None and (self._quoted_word(expr) is not None or not (expr.find(exp.Column) or expr.find(exp.Subquery)))

    @staticmethod
    def _quoted_word(expr: exp.Expression) -> str | None:
        """Databricks reads "abc" as a string, DuckDB as a column name: a quoted name with no table is the text it spells."""
        if isinstance(expr, exp.Column) and not expr.table and isinstance(expr.this, exp.Identifier) and expr.this.args.get("quoted"):
            return str(expr.this.name)
        return None

    def constant(self, name: str, default: Any = None) -> Any:
        """The value of the argument `name`, computed by DuckDB, which must not depend on a column or a subquery; `default` when it was not given."""
        expr = self.named.get(name)
        if expr is None:
            return default
        word = self._quoted_word(expr)
        if word is not None:
            return word
        if expr.find(exp.Column) or expr.find(exp.Subquery):
            raise FunctionError(f"The argument '{name}' of {self.name} must be a constant (a literal or an expression of literals), not a column or a query")
        try:
            row = self.conn.execute("SELECT " + expr.sql("duckdb")).fetchone()
        except duckdb.Error as e:
            raise FunctionError(f"The argument '{name}' of {self.name} could not be computed: {str(e).splitlines()[0]}") from e
        return None if row is None else row[0]

    def value_sql(self, name: str) -> str | None:
        """The SQL text of the argument `name` as DuckDB will evaluate it per row (a column or any expression); None when not given. A quoted name with no table is its text."""
        expr = self.named.get(name)
        if expr is None:
            return None
        word = self._quoted_word(expr)
        return exp.Literal.string(word).sql("duckdb") if word is not None else expr.sql("duckdb")

    # -- a relation read on this connection

    def observed_query(self) -> str:
        """The SQL of the relation given as the first argument: the subquery, with the CTEs it can see (those defined before the one it sits in, and the ones of the enclosing
        queries), since the subquery runs on its own. Raises FunctionError when the first argument is not a subquery."""
        first = self.positional[0] if self.positional else None
        if not isinstance(first, exp.Subquery):
            raise FunctionError(f"{self.name} needs the table to read as its first argument: {self.name}(TABLE(my_table), ...) or {self.name}((SELECT ...), ...)")
        body = first.this.sql("duckdb")
        ctes = _visible_ctes(self.node)
        if not ctes:
            return body
        recursive = "RECURSIVE " if any(r for _, r in ctes) else ""
        return f"WITH {recursive}{', '.join(c.sql('duckdb') for c, _ in ctes)} {body}"

    def read(self, sql: str, max_rows: int, what: str = "The table") -> pa.Table:
        """The rows of `sql` as an Arrow table, at most `max_rows`; a larger input is refused (it is never cut, which would change the answer)."""
        reader = execute(self.conn, sql).to_arrow_reader(65_536)
        batches: list[pa.RecordBatch] = []
        rows = 0
        for batch in reader:
            rows += batch.num_rows
            if rows > max_rows:
                raise FunctionError(f"{what} has more than {max_rows:,} rows, the most {self.name} reads. Aggregate it first (for example to one row per day) or filter it")
            batches.append(batch)
        return pa.Table.from_batches(batches, schema=reader.schema)

    def register(self, table: pa.Table) -> exp.Table:
        """The table that takes the place of the call: `table` as a relation of this connection (it lives as long as the statement's connection), with the call's alias."""
        name = f"__lh_{self.name}_{self.serial}"
        self.conn.register(name, table)
        replacement = exp.Table(this=exp.to_identifier(name))
        alias = self.node.args.get("alias")
        if alias is not None:
            replacement.set("alias", alias.copy())
        return replacement

    def subquery(self, select: exp.Expression) -> exp.Subquery:
        """`select` in the place of the call, with the call's alias."""
        sub = exp.Subquery(this=select)
        alias = self.node.args.get("alias")
        if alias is not None:
            sub.set("alias", alias.copy())
        return sub


def _visible_ctes(node: exp.Expression) -> list[tuple[exp.CTE, bool]]:
    """The CTEs a query written at `node` can read, outermost first, as (CTE, whether its WITH is recursive); a name defined twice keeps the innermost definition."""
    groups: list[list[tuple[exp.CTE, bool]]] = []
    child, parent = node, node.parent
    while parent is not None:
        if isinstance(parent, exp.With):
            earlier = list(parent.expressions)
            idx = earlier.index(child) if child in earlier else len(earlier)
            groups.append([(c, bool(parent.args.get("recursive"))) for c in earlier[:idx]])
        else:
            w = parent.args.get("with_") or parent.args.get("with")
            if isinstance(w, exp.With) and child is not w:
                groups.append([(c, bool(w.args.get("recursive"))) for c in w.expressions])
        child, parent = parent, parent.parent
    seen: set[str] = set()
    out: list[list[tuple[exp.CTE, bool]]] = []
    for group in groups:  # innermost first
        kept = [(c, r) for c, r in group if c.alias_or_name.lower() not in seen]
        seen.update(c.alias_or_name.lower() for c, _ in kept)
        out.append(kept)
    return [item for group in reversed(out) for item in group]


def _handler(name: str) -> Callable[[Invocation], exp.Expression]:
    if name == "ai_forecast":
        from app.docintel.sqlfuncs import forecast

        return forecast.expand
    from app.docintel.sqlfuncs import retrieval

    return retrieval.vector_search_table


def _is_call(t: exp.Table) -> bool:
    return isinstance(t.this, exp.Anonymous) and t.this.name.lower() in NAMES


def expand(conn: duckdb.DuckDBPyConnection, text: str) -> str:
    """`text` (one statement) with every table function call replaced; the text itself when it has none or cannot be read (DuckDB then reports its own error)."""
    explain = _EXPLAIN.match(text)
    head, body = (explain.group(1), explain.group(2)) if explain else ("", text)
    try:
        tree = sqlglot.parse_one(body, read="duckdb")
    except SqlglotError:
        return text
    if tree is None:
        return text
    calls = [t for t in tree.find_all(exp.Table) if _is_call(t)]
    if not calls:
        return text
    for serial, node in enumerate(reversed(calls)):  # the deepest first: a call inside the table another call reads is already a relation when that one runs
        inv = Invocation(conn, node, serial)
        try:
            replacement = _handler(inv.name)(inv)
        except FunctionError as e:
            raise EngineError(str(e)) from e
        node.replace(replacement)
    return head + tree.sql("duckdb")


def execute(conn: duckdb.DuckDBPyConnection, sql: str) -> duckdb.DuckDBPyConnection:
    """`conn.execute(sql)` for a script that may call a table function: each statement is expanded right before it runs (a statement may read what the one before it made)."""
    if not _MENTION.search(sql):
        return conn.execute(sql)
    from app.engines import dbsql

    try:
        parts = dbsql.split(sql, native=True)
    except SqlglotError:
        parts = [sql]
    cur = None
    for part in parts:
        cur = conn.execute(expand(conn, part))
    return cur if cur is not None else conn.execute(sql)
