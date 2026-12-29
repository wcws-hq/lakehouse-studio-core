# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Engine wrapper that enforces data policies on every statement.

`app.engines.get_engine()` returns engines wrapped by `governed()`, so the SQL editor, SQL warehouses, notebooks, dashboard
datasets, Vyx, apps, jobs, alerts, the catalog sample and the playground tools all pass through `execute()` below. Code
that needs the raw engine (metadata probes inside the rewrite itself) holds the inner object directly.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Iterator

from app.docintel.sqlfuncs import prepare as sql_functions
from app.docintel.sqlfuncs import secretgate
from app.engines import dbsql, relations
from app.engines import statement as stmt
from app.engines.base import EngineError, QueryResult
from app.env import runtime as env_runtime
from app.governance import codeguard, drop_cleanup, fileguard, grants_sql, lineage_capture, rewrite, table_access
from app.governance.context import Identity, current_identity
from app.ops import hooks
from app.stores import settings as settings_store

_ANONYMOUS = Identity(None, "anonymous", anonymous=True)
_native_text: ContextVar[bool] = ContextVar("governed_native_text", default=False)


@contextmanager
def _inside_engine() -> Iterator[None]:
    """While the engine runs a statement this wrapper translated, any statement it asks this wrapper to run is part of that text."""
    token = _native_text.set(True)
    try:
        yield
    finally:
        _native_text.reset(token)


class GovernedEngine:
    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def _plan(self, statement: str) -> rewrite.Plan:
        blocked = env_runtime.sql_block_reason(statement)  # read-only environments run no DDL or DML, from any caller
        if blocked:
            raise EngineError(blocked)
        from app.ops import quotas  # local: the ops package imports the stores this module is imported by

        quotas.check_write_statement(statement)  # a storage quota refuses statements that may add data; reads cost nothing here
        return plan_statement(self.inner, statement)

    def governed_plan(self, statement: str) -> rewrite.Plan:
        """The checks and rewrite `execute` applies, for callers that run a different text on `inner` (EXPLAIN of the rewritten query)."""
        planned = self._plan(self._native(statement))
        secretgate.inspect(planned.sql, self.inner)  # the same refusals as `execute`, so a statement that cannot run is refused before it is explained or saved
        return planned

    def _native(self, statement: str) -> str:
        """The statement as the engine reads it: an engine that runs Databricks SQL through a translation (DuckDB, see app/engines/dbsql.py) gets the translated text, so
        policies and grants are decided on exactly what runs. Text the engine itself runs on (the Delta statements it hands back to this engine) is already translated:
        translating it again would change it."""
        if _native_text.get() or not getattr(self.inner, "reads_databricks_sql", False):
            return statement
        ident = _identity()
        return dbsql.translate(statement, dbsql.Context(ident.username, ident.is_member))

    # -- what the engine lists: only what the person may see (the same CAN_VIEW the catalog explorer applies) --

    def _guard(self) -> table_access.Guard | None:
        return table_access.Guard.for_identity(_identity(), self.inner.name)

    def schemas(self) -> list[dict[str, str]]:
        rows = self.inner.schemas()
        guard = self._guard()
        return rows if guard is None else [r for r in rows if guard.can_view("schema", f"{r['catalog']}.{r['schema']}")]

    def tables(self, schema: str) -> list[dict[str, str]]:
        rows = self.inner.tables(schema)
        guard = self._guard()
        if guard is None:
            return rows
        catalogs = {s["catalog"] for s in self.inner.schemas() if s["schema"] == schema}
        return [t for t in rows if any(guard.can_view("table", f"{c}.{schema}.{t['name']}") for c in catalogs)]

    def columns(self, schema: str, table: str) -> list[dict[str, str]]:
        guard = self._guard()
        if guard is not None and not any(guard.can_view("table", f"{s['catalog']}.{schema}.{table}") for s in self.inner.schemas() if s["schema"] == schema):
            return []
        return self.inner.columns(schema, table)

    def execute(self, statement: str, row_limit: int = 1000) -> QueryResult:
        nested = _native_text.get()
        handled = grants_sql.statement(statement, self.inner.name)  # GRANT, REVOKE, SHOW GRANTS and ALTER ... OWNER TO act on the catalog's grants, not on the engine
        if handled is not None:
            return handled
        with hooks.engine_call(self.inner.name), _statement() as st:  # span, duration metric and quota accounting (app/ops/hooks.py)
            statement = self._native(sql_functions.for_engine(statement, self.inner))  # document functions on an engine that cannot host them: constants computed, columns refused
            planned = self._plan(statement)
            checked = secretgate.inspect(planned.sql, self.inner)  # secret(): literal arguments, no stored secrets (app/docintel/sqlfuncs/secretgate.py)
            dropped = drop_cleanup.before(self.inner, statement)
            with _masking(st), _inside_engine(), secretgate.running(checked.writes), relations.bound(planned.relations):
                result = self.inner.execute(checked.sql, row_limit)
            _mask_result(result, st)
            result.governed = bool(planned.effects)
            drop_cleanup.after(self.inner, dropped, _identity())
            rewrite.record_creations(statement, self.inner, self.inner.name, _identity())
            if not nested:  # a statement the engine handed back to this wrapper is part of the text the outer call captures
                lineage_capture.after_statement(statement, self.inner, _identity(), st.statement_id)  # never raises: lineage is a record of the statement, not a condition of it
            return result

    def execute_batches(self, statement: str, max_rows: int, on_batch: Callable[[list[str], list[list[Any]]], None],
                        batch_size: int = 5000) -> tuple[list[str], int, bool]:
        """`execute` for exports: the same checks and rewrite, but rows reach `on_batch(columns, rows)` in batches of `batch_size`
        (at most `max_rows` in total) instead of one list. Returns (columns, rows delivered, more rows existed). An engine that cannot
        stream runs the statement with `max_rows` and slices the result."""
        with hooks.engine_call(self.inner.name, "execute_batches"), _statement() as st:
            planned = self._plan(self._native(sql_functions.for_engine(statement, self.inner)))
            checked = secretgate.inspect(planned.sql, self.inner)

            def deliver(columns: list[str], rows: list[list[Any]]) -> None:
                on_batch(_mask_names(columns, st), _mask_rows(rows, st))

            streaming = getattr(self.inner, "execute_batches", None)
            with _masking(st), _inside_engine(), secretgate.running(checked.writes), relations.bound(planned.relations):
                if streaming is not None:
                    columns, count, truncated = streaming(checked.sql, max_rows, deliver, batch_size)
                    return _mask_names(columns, st), count, truncated
                result = self.inner.execute(checked.sql, max_rows)
            _mask_result(result, st)
            for i in range(0, len(result.rows), batch_size):
                on_batch(result.columns, result.rows[i:i + batch_size])
            return result.columns, len(result.rows), result.truncated


@contextmanager
def _statement() -> Iterator[stmt.Statement]:
    """The statement this call belongs to: the one `run_and_log` opened, or a private one, so what `secret()` resolved has a redactor to land in."""
    current = stmt.current()
    if current is not None:
        yield current
        return
    with stmt.begin() as opened:
        yield opened


@contextmanager
def _masking(st: stmt.Statement) -> Iterator[None]:
    """An error from the engine never carries a secret `secret()` resolved: its text is masked and the chain that holds the raw message (DuckDB's own error) is cut."""
    try:
        yield
    except Exception as e:
        if st.redactor:
            e.args = tuple(st.redactor.mask(a) if isinstance(a, str) else a for a in e.args)
            e.__cause__ = e.__context__ = None
        raise


def _mask_names(columns: list[str], st: stmt.Statement) -> list[str]:
    return [st.redactor.mask(c) for c in columns] if st.redactor else columns


def _mask_rows(rows: list[list[Any]], st: stmt.Statement) -> list[list[Any]]:
    return st.redactor.mask_obj(rows, strict=True) if st.redactor else rows


def _mask_result(result: QueryResult, st: stmt.Statement) -> None:
    """A result shows `[REDACTED]` wherever a secret `secret()` resolved appears in a cell, a column name or a nested value (exact match: a value that was transformed is not found)."""
    result.columns, result.rows = _mask_names(result.columns, st), _mask_rows(result.rows, st)


def _identity() -> Identity:
    try:
        return current_identity()
    except settings_store.StoreError:
        return _ANONYMOUS  # no resolvable principal: the most restrictive view


def plan_statement(inner: Any, statement: str) -> rewrite.Plan:
    """What every statement of a person passes before an engine runs it: refused when it reaches the platform's own state files (settings, identity, audit, the warehouse:
    `fileguard`, for anyone) or runs code on the server without `code.execute` (`codeguard`), then rewritten for the caller (table access, row filters and column masks,
    system tables). A refusal is audited. Code that runs the planned
    text itself (Delta reads and writes, `lake/delta.py`) calls this too, and binds `Plan.relations` while it runs it (`app/engines/relations.py`)."""
    ident = _identity()
    try:
        fileguard.check(statement, inner.name)
        codeguard.check(statement, inner.name, ident)
        return rewrite.plan(statement, inner, inner.name, ident)
    except rewrite.DataPolicyDenied as e:
        _audit_denied(ident, inner.name, statement, str(e))
        raise


def _audit_denied(ident: Identity, engine: str, statement: str, reason: str) -> None:
    try:
        settings_store.record_audit(ident.username, "data_policy.denied", "engine", engine, engine,
                                    {"reason": reason, "statement": statement[:500]}, outcome="denied", actor_id=ident.principal_id)
    except settings_store.StoreError:
        pass


def governed(engine: Any) -> Any:
    return engine if isinstance(engine, GovernedEngine) else GovernedEngine(engine)

