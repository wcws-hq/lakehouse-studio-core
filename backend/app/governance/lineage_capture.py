# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Lineage capture: what a statement that wrote a table read, recorded as events when it ran (`system.access.table_lineage`, `system.access.column_lineage`).

Where it hooks
    `GovernedEngine.execute` (`governance/engine_hook.py`) calls `after_statement` once the engine has run a statement, so everything that reaches the governed engine is captured
    at that one place: the SQL editor and warehouses, notebook %sql cells and `sql()` in Python cells, job SQL tasks and notebook tasks, alerts, apps, prep, CTAS, INSERT ... SELECT,
    MERGE and CREATE VIEW. Writers that do not run a statement through it call the explicit entry points below: ingestion (`record_writes`, from `ingest/runner.py`) and a dbt
    run (`record_dbt`, from `routers/dbt.py`, because dbt is a child process with its own connection).

What it records
    The statement's text is parsed (sqlglot) and read once; only names are kept: for CREATE TABLE ... AS, CREATE VIEW ... AS, INSERT ... SELECT (and VALUES, as a write with no source)
    and MERGE, one table row per source table (`direct_access` false for the tables a view reads), and column rows where the parse can say which source columns feed a target
    column. A table is only named when the engine knows it (`information_schema`), so a CTE, a file function or a temporary table never becomes a row. Reads that write nothing are not
    recorded. Neither the SQL text nor a literal is ever stored (`stores/lineage_events.py`).

Entity
    `entity(...)` names what is running the statement: a job run, a notebook, a pipeline, a saved query. The outermost one wins for `entity_type`, `entity_id` and
    `entity_run_id`, and every layer adds to `entity_metadata` (a job that runs a notebook names both). No entity is a statement from the SQL editor or an API client.

Never in the way
    A failure in here, or running out of time (`BUDGET_S`), never fails or delays the statement beyond that bound: the error is logged with the statement id and counted in
    `failures`, and the statement's result goes back as it was. Statements longer than `MAX_SQL_CHARS` are not parsed.
"""
import logging
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.lineage import lineage as sqlglot_lineage
from sqlglot.optimizer.qualify import qualify

from app.governance import rewrite
from app.governance.context import Identity
from app.stores import lineage_events as store
from app.stores.lineage_events import ColumnEdge, Edge, Event, Ref

log = logging.getLogger("uvicorn.error")

BUDGET_S = 2.0  # wall clock one capture may spend before it stops
MAX_SQL_CHARS = 200_000  # a longer statement is not parsed
COLUMN_SQL_CHARS = 20_000  # column lineage is traced for a statement up to this long
MAX_SOURCES = 100  # tables one write may name as its sources
MAX_COLUMN_EDGES = 5_000  # column rows one statement may add
LOOKUP_BATCH = 100
failures = 0  # captures that raised; each one is logged with its statement id

_WRITING = re.compile(r"\b(create|insert|merge|replace)\b", re.I)
_SKIP_CATALOGS = ("system", "temp")
_SKIP_SCHEMAS = ("information_schema", "pg_catalog")
Triple = tuple[str, str, str]


# ------------------------------------------------------------------------------------------------------------------------------------- entity

@dataclass(frozen=True)
class _Entity:
    type: str | None
    id: str | None
    run_id: str | None
    metadata: dict[str, str]


_entity: ContextVar[_Entity | None] = ContextVar("lineage_entity", default=None)


@contextmanager
def entity(type_: str | None, id_: str | None = None, run_id: str | None = None, **metadata: Any) -> Iterator[None]:
    """Statements run inside the block belong to this entity (`NOTEBOOK`, `JOB`, `PIPELINE`, `DBSQL_QUERY`, ...). `metadata` keys are those of Databricks' `entity_metadata`
    (`job_id`, `job_run_id`, `notebook_id`, `sql_query_id`, `alert_id`, `dlt_pipeline_id`, `dlt_update_id`, ...). Inside another entity block the outer type, id and run id stay."""
    if type_ is not None and type_ not in store.ENTITY_TYPES:
        raise ValueError(f"unknown lineage entity type: {type_}")
    if (unknown := set(metadata) - set(store.METADATA_KEYS)):
        raise ValueError(f"unknown lineage entity metadata: {sorted(unknown)}")
    outer = _entity.get()
    values = {k: str(v)[:200] for k, v in metadata.items() if v is not None}
    if outer is not None and outer.type is not None:
        mine = _Entity(outer.type, outer.id, outer.run_id, {**values, **outer.metadata})
    else:
        mine = _Entity(type_, None if id_ is None else str(id_)[:200], None if run_id is None else str(run_id)[:200], {**values, **(outer.metadata if outer else {})})
    token = _entity.set(mine)
    try:
        yield
    finally:
        _entity.reset(token)


def _event(created_by: str | None, statement_id: str | None) -> Event:
    current = _entity.get()
    if current is None:
        return Event(created_by=created_by, statement_id=statement_id)
    return Event(created_by=created_by, statement_id=statement_id, entity_type=current.type, entity_id=current.id, entity_run_id=current.run_id, metadata=dict(current.metadata))


def _guarded(what: str, statement_id: str | None, run: Callable[[], None]) -> None:
    """Lineage is a record of the statement, never a condition of it: a failure is logged and counted here and goes no further."""
    global failures
    try:
        run()
    except Exception:  # noqa: BLE001 - nothing that goes wrong while recording lineage may reach the person whose statement already ran
        failures += 1
        log.warning("lineage capture failed (%s, statement %s)", what, statement_id or "-", exc_info=True)


# --------------------------------------------------------------------------------------------------------------------- what the engine knows

def _lit(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _supported(engine_name: str) -> bool:
    """Engines whose `information_schema` the capture can ask which relations exist. The rest (Spark, chDB, Unity Catalog OSS, serverless pools) are not captured."""
    return engine_name == "duckdb" or engine_name.startswith("postgres")


class _Catalog:
    """The relations and columns the engine has, looked up in batches and remembered for one capture."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.found: dict[Triple, Ref | None] = {}
        self._columns: dict[Ref, list[str]] = {}
        self._delta: set[Triple] | None = None

    def _delta_tables(self) -> set[Triple]:
        """Registered Delta tables are DuckDB views over the Delta log, but tables to everyone who reads the catalog."""
        if self._delta is None:
            from app.stores import lake as lake_registry

            self._delta = {(r["catalog"].lower(), r["schema"].lower(), r["name"].lower()) for r in lake_registry.all_tables()} if self.inner.name == "duckdb" else set()
        return self._delta

    def look_up(self, triples: Iterable[Triple]) -> None:
        todo = sorted({t for t in triples if t not in self.found and t[0] not in _SKIP_CATALOGS and t[1] not in _SKIP_SCHEMAS})
        for i in range(0, len(todo), LOOKUP_BATCH):
            chunk = todo[i:i + LOOKUP_BATCH]
            wanted = ", ".join("(" + ", ".join(_lit(p) for p in t) + ")" for t in chunk)
            rows = self.inner.execute("select table_catalog, table_schema, table_name, table_type from information_schema.tables "
                                      f"where (lower(table_catalog), lower(table_schema), lower(table_name)) in ({wanted})", LOOKUP_BATCH * 4).rows
            for catalog, schema, name, kind in rows:
                triple = (str(catalog).lower(), str(schema).lower(), str(name).lower())
                upper = str(kind).upper()
                if "TEMP" in upper:
                    continue
                as_view = "VIEW" in upper and triple not in self._delta_tables()
                self.found[triple] = Ref(str(catalog), str(schema), str(name), "VIEW" if as_view else "TABLE")
            for t in chunk:
                self.found.setdefault(t, None)

    def columns(self, ref: Ref) -> list[str]:
        if ref not in self._columns:
            rows = self.inner.execute("select column_name from information_schema.columns where lower(table_catalog) = " + _lit(ref.catalog.lower()) +
                                      " and lower(table_schema) = " + _lit(ref.schema.lower()) + " and lower(table_name) = " + _lit(ref.name.lower()) +
                                      " order by ordinal_position", 10_000).rows
            self._columns[ref] = [str(r[0]) for r in rows]
        return self._columns[ref]


def _candidates(t: exp.Table, res: rewrite.Resolver) -> list[Triple]:
    """The (catalog, schema, name) lower-cased names a reference may stand for (a name may hold a dot, so they travel as tuples, never as dotted text). With the search path
    unknown only a fully qualified reference can be placed."""
    found = res.triples(t)
    if found is None:
        return [(t.catalog.lower(), t.db.lower(), t.name.lower())] if t.catalog and t.db else []
    return [(c, s, n) for c, s, n in found]


def _resolve(t: exp.Table, res: rewrite.Resolver, catalog: _Catalog) -> Ref | None:
    for triple in _candidates(t, res):
        if (ref := catalog.found.get(triple)) is not None:
            return ref
    return None


def _source_tables(query: exp.Expression) -> list[exp.Table]:
    """The tables a query reads: not a WITH name, not a table function."""
    ctes = {c.alias_or_name.lower() for c in query.find_all(exp.CTE)}
    return [t for t in query.find_all(exp.Table) if isinstance(t.this, exp.Identifier) and t.name and not (not t.db and not t.catalog and t.name.lower() in ctes)]


# ------------------------------------------------------------------------------------------------------------------------- the statements

@dataclass
class _Write:
    target: exp.Table
    query: exp.Expression | None  # the SELECT that feeds the target; the USING of a MERGE; None for VALUES
    columns: list[str] | None = None  # the column list the statement names
    by_name: bool = False
    create: bool = False
    merge: list[tuple[str, exp.Expression]] | None = None  # MERGE: (target column, expression over the using alias)
    merge_star: bool = False  # MERGE ... UPDATE SET * / INSERT *


def _names(schema: exp.Expression | None) -> list[str] | None:
    if isinstance(schema, exp.Schema):
        return [e.name for e in schema.expressions if isinstance(e, (exp.Identifier, exp.ColumnDef)) and e.name]
    return None


def _target_of(this: exp.Expression | None) -> exp.Table | None:
    inner = this.this if isinstance(this, exp.Schema) else this
    return inner if isinstance(inner, exp.Table) and isinstance(inner.this, exp.Identifier) else None


def _temporary(stmt: exp.Create) -> bool:
    props = stmt.args.get("properties")
    return bool(props and any(isinstance(p, exp.TemporaryProperty) for p in props.expressions))


def _merge_pairs(stmt: exp.Merge) -> tuple[list[tuple[str, exp.Expression]], bool]:
    pairs: list[tuple[str, exp.Expression]] = []
    star = False
    for when in stmt.args["whens"].expressions if stmt.args.get("whens") else []:
        then = when.args.get("then")
        if isinstance(then, exp.Update):
            for e in then.expressions:
                if isinstance(e, exp.EQ) and isinstance(e.this, exp.Column):
                    pairs.append((e.this.name, e.expression))
                elif isinstance(e, exp.Star):
                    star = True
        elif isinstance(then, exp.Insert):
            if isinstance(then.this, exp.Star):
                star = True
            elif isinstance(then.this, exp.Tuple) and isinstance(then.expression, exp.Tuple):
                pairs += [(c.name, v) for c, v in zip(then.this.expressions, then.expression.expressions) if isinstance(c, exp.Column)]
    return pairs, star


def _write_of(stmt: exp.Expression) -> _Write | None:
    if isinstance(stmt, exp.Create):
        target, query = _target_of(stmt.this), stmt.args.get("expression")
        if str(stmt.args.get("kind") or "").upper() not in ("TABLE", "VIEW") or target is None or _temporary(stmt) or not isinstance(query, exp.Query):
            return None
        return _Write(target, query, _names(stmt.this), create=True)
    if isinstance(stmt, exp.Insert):
        target, query = _target_of(stmt.this), stmt.args.get("expression")
        return None if target is None else _Write(target, query if isinstance(query, exp.Query) else None, _names(stmt.this), bool(stmt.args.get("by_name")))
    if isinstance(stmt, exp.Merge):
        target, using = _target_of(stmt.this), stmt.args.get("using")
        if target is None or using is None:
            return None
        pairs, star = _merge_pairs(stmt)
        return _Write(target, using, merge=pairs, merge_star=star)
    return None


# ------------------------------------------------------------------------------------------------------------------------------ tracing

def _expand_views(direct: list[Ref], inner: Any, dialect: str, catalog: _Catalog, defaults: rewrite.Defaults) -> list[Ref]:
    """The tables and views the views in `direct` read, to the depth the rewrite expands views to (their `direct_access` is false)."""
    seen = {r.full_name.lower() for r in direct}
    found: list[Ref] = []
    frontier = [r for r in direct if r.type == "VIEW"]
    for _ in range(rewrite.MAX_VIEW_DEPTH):
        if not frontier or len(found) >= MAX_SOURCES:
            break
        nxt: list[Ref] = []
        for view in frontier:
            body = rewrite.view_sql(inner, dialect, view.full_name.lower())
            try:
                parsed = sqlglot.parse_one(body, read=dialect) if body else None
            except SqlglotError:
                continue
            query = rewrite._query_root(parsed) if parsed is not None else None
            if query is None:
                continue
            res = rewrite.Resolver(dialect, defaults, view.catalog.lower(), [view.schema.lower()])
            tables = _source_tables(query)
            catalog.look_up(t for tab in tables for t in _candidates(tab, res))
            for tab in tables:
                if (ref := _resolve(tab, res, catalog)) is not None and ref.full_name.lower() not in seen:
                    seen.add(ref.full_name.lower())
                    found.append(ref)
                    if ref.type == "VIEW":
                        nxt.append(ref)
        frontier = nxt
    return found


def _qualified(query: exp.Expression, refs: dict[int, Ref]) -> exp.Expression:
    """A copy of `query` whose resolved tables carry their full names, so a column is traced to the table and not to a name that means another one elsewhere."""
    copy = query.copy()
    for original, duplicate in zip(query.find_all(exp.Table), copy.find_all(exp.Table)):
        if (ref := refs.get(id(original))) is not None:
            duplicate.set("catalog", exp.to_identifier(ref.catalog))
            duplicate.set("db", exp.to_identifier(ref.schema))
            duplicate.set("this", exp.to_identifier(ref.name))
    return copy


def _pairs(write: _Write, target: Ref, outputs: list[str], catalog: _Catalog) -> list[tuple[str, str]]:
    """(target column, output name of the query) for a statement that is not a MERGE, by position (by name for INSERT ... BY NAME)."""
    have = catalog.columns(target)
    if write.by_name:
        wanted = {c.lower(): c for c in have}
        return [(wanted[o.lower()], o) for o in outputs if o.lower() in wanted]
    if write.columns:
        return list(zip(write.columns, outputs))
    if write.create:
        return list(zip(have if len(have) == len(outputs) else outputs, outputs))
    return list(zip(have, outputs))


def _column_edges(write: _Write, target: Ref, direct: list[Ref], refs: dict[int, Ref], catalog: _Catalog, dialect: str) -> list[ColumnEdge]:
    """Which source columns feed which target columns, from the statement's own SELECT; empty where the parse cannot say."""
    if write.query is None or len(write.query.sql()) > COLUMN_SQL_CHARS or not direct or len(direct) > MAX_SOURCES:
        return []
    schema: dict[str, dict[str, dict[str, dict[str, str]]]] = {}
    for ref in direct:
        schema.setdefault(ref.catalog, {}).setdefault(ref.schema, {})[ref.name] = {c: "varchar" for c in catalog.columns(ref)}
    query = _qualified(write.query, refs)
    by_triple = {(r.catalog.lower(), r.schema.lower(), r.name.lower()): r for r in direct}
    pairs: list[tuple[str, str]]
    if write.merge is not None:
        projections = {t: e for t, e in write.merge}
        if write.merge_star:
            using = query.args.get("this") if isinstance(query, exp.Subquery) else query
            outputs = qualify(using.copy(), schema=schema, dialect=dialect, validate_qualify_columns=False).named_selects if isinstance(using, exp.Query) else \
                catalog.columns(next(iter(by_triple.values())))
            alias = query.alias_or_name
            for c in catalog.columns(target):
                if c.lower() in {o.lower() for o in outputs} and c not in projections:
                    projections[c] = exp.column(next(o for o in outputs if o.lower() == c.lower()), table=alias)
        if not projections:
            return []
        select = exp.select(*[exp.alias_(e.copy(), t) for t, e in projections.items()]).from_(query)
        nodes = sqlglot_lineage(None, select, schema=schema, dialect=dialect)
        pairs = [(t, normalized) for t in projections for normalized in nodes if normalized.lower() == t.lower()]
    else:
        nodes = sqlglot_lineage(None, query, schema=schema, dialect=dialect)
        pairs = _pairs(write, target, list(nodes), catalog)
    out: dict[tuple[Ref, str, str], ColumnEdge] = {}
    for tcol, output in pairs:
        for leaf in nodes[output].walk():
            if leaf.downstream or not isinstance(leaf.source, exp.Table):
                continue
            src = by_triple.get((leaf.source.catalog.lower(), leaf.source.db.lower(), leaf.source.name.lower()))
            if src is None:
                continue
            wanted = leaf.name.rsplit(".", 1)[-1]
            scol = next((c for c in catalog.columns(src) if c.lower() == wanted.lower()), None)
            if scol is not None:
                out.setdefault((src, scol, tcol), ColumnEdge(src, scol, target, tcol))
            if len(out) >= MAX_COLUMN_EDGES:
                return list(out.values())
    return list(out.values())


def _trace(write: _Write, res: rewrite.Resolver, catalog: _Catalog, event: Event, inner: Any, dialect: str, defaults: rewrite.Defaults, deadline: float) -> None:
    tables = _source_tables(write.query) if write.query is not None else []
    catalog.look_up([*_candidates(write.target, res), *(c for t in tables for c in _candidates(t, res))])
    target = _resolve(write.target, res, catalog)
    if target is None:
        return  # a temporary table, a table the engine does not have, a system table
    refs = {id(t): r for t in tables if (r := _resolve(t, res, catalog)) is not None}
    direct = list({r.full_name.lower(): r for r in refs.values()}.values())[:MAX_SOURCES]
    event.edges += [Edge(r, target) for r in direct] or [Edge(None, target)]
    event.edges += [Edge(r, target, False) for r in _expand_views(direct, inner, dialect, catalog, defaults)]
    if time.monotonic() > deadline:
        log.warning("lineage capture ran out of time before the column lineage of %s: its table lineage is kept", target.full_name)
        return
    try:
        event.columns += _column_edges(write, target, direct, refs, catalog, dialect)
    except Exception:  # noqa: BLE001 - sqlglot raises many kinds of errors for SQL it cannot trace (a function it does not know, a name it cannot place): the table lineage stands
        log.info("no column lineage for %s: the statement could not be traced", target.full_name, exc_info=True)


def _capture(sql: str, inner: Any, ident: Identity, statement_id: str | None) -> None:
    if not _supported(inner.name) or len(sql) > MAX_SQL_CHARS or not _WRITING.search(sql):
        return
    dialect = rewrite.dialect_for(inner.name)
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except SqlglotError:
        return
    planned = [(s, _write_of(s)) for s in statements]
    if not any(w is not None for _, w in planned):
        return
    deadline = time.monotonic() + BUDGET_S
    defaults = rewrite._defaults(inner, dialect)
    res = rewrite.Resolver(dialect, defaults, defaults.catalog, list(defaults.schemas))
    catalog = _Catalog(inner)
    event = _event(None if ident.anonymous else ident.username, statement_id)
    for stmt, write in planned:  # in order, so a USE changes how the names after it resolve
        rewrite._apply_context(stmt, res)
        if write is None:
            continue
        if time.monotonic() > deadline:
            log.warning("lineage capture ran out of time: the rest of the statements are not recorded (statement %s)", statement_id or "-")
            break
        _trace(write, res, catalog, event, inner, dialect, defaults, deadline)
    store.record(event)


def after_statement(sql: str, inner: Any, ident: Identity, statement_id: str | None = None) -> None:
    """Records the lineage of `sql`, which the raw engine `inner` has just run for `ident` (the text the engine read). Returns nothing and raises nothing."""
    _guarded("statement", statement_id, lambda: _capture(sql, inner, ident, statement_id))


# ----------------------------------------------------------------------------------------------------------- writers outside the governed engine

def record_writes(targets: Iterable[Ref], created_by: str | None) -> None:
    """A writer that runs no statement (ingestion) names the tables it wrote: one write-only row each, in the entity the caller is running in."""
    def run() -> None:
        event = _event(created_by, None)
        event.edges = [Edge(None, t) for t in targets]
        store.record(event)

    _guarded("writes", None, run)


def record_dbt(results: list[dict[str, Any]], created_by: str | None, inner: Any) -> None:
    """The models and snapshots a dbt run built (`results` are the run's nodes), from the model code and the dependencies in the manifest. Called after the run has released the
    warehouse, because it asks the engine which relations exist."""
    def run() -> None:
        from app import dbtmeta, lineagegraph

        if not _supported(inner.name):
            return
        graph = dbtmeta.load_graph()
        dialect = rewrite.dialect_for(inner.name)
        catalog = _Catalog(inner)
        defaults = rewrite._defaults(inner, dialect)
        event = _event(created_by, None)
        for r in results:
            uid = r.get("unique_id", "")
            node = graph.nodes.get(uid)
            if not node or r.get("status") != "success" or node["type"] not in ("model", "snapshot") or not node["fqn"] or node["materialized"] == "ephemeral":
                continue
            catalog_name, schema_name, name = node["fqn"].split(".", 2)
            res = rewrite.Resolver(dialect, defaults, catalog_name.lower(), [schema_name.lower()])
            target = exp.Table(this=exp.to_identifier(name), db=exp.to_identifier(schema_name), catalog=exp.to_identifier(catalog_name))
            code = graph.compiled_code(uid) or lineagegraph.render_dbt(graph, uid)
            try:
                parsed = sqlglot.parse_one(code, read=dialect) if code else None
            except SqlglotError:
                parsed = None
            query = rewrite._query_root(parsed) if parsed is not None else None
            if query is None:  # the code could not be read (Jinja that needs dbt): the dependencies in the manifest are the sources, and no column is traced
                deps = [graph.nodes[e["source"]]["fqn"] for e in graph.edges if e["target"] == uid and graph.nodes[e["source"]]["fqn"]]
                query = sqlglot.parse_one("select 1 from " + ", ".join(deps), read=dialect) if deps else None
            _trace(_Write(target, query, create=True), res, catalog, event, inner, dialect, defaults, time.monotonic() + BUDGET_S)
        store.record(event)

    _guarded("dbt", None, run)
