# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Moves the Parquet files dlt staged into a table on the target engine.

DuckDB reads Parquet natively, so the warehouse is loaded with one transaction of plain SQL through the Engine API (which
takes the shared warehouse lock, so loads queue behind dbt runs instead of failing).
PostgreSQL and Spark have no Parquet reader reachable through that API, so rows are read with an in-memory DuckDB, written
to a scratch table in the target schema with batched INSERTs, and then swapped or merged in with SQL.

Modes: create (fails if the table exists), append (adds columns the data has and the table lacks), replace, merge by key.

A database pipeline loads one table, or one key range of a table, at a time with `commit`: every write is one all-or-nothing step, and carries a commit id that is recorded
in the target schema's `_ingest_commits` table in that same step, so a write that is repeated (a retry, a resumed run) is recognised by `committed` and never applied twice.
What each engine gives: DuckDB and PostgreSQL run the write and its marker in one transaction (DuckDB: BEGIN/COMMIT; PostgreSQL: one multi-statement request, which the server
runs as one transaction). Spark has no transaction across statements: replace is one atomic CREATE OR REPLACE TABLE, merge is one MERGE, and an append writes its rows and then
its marker, so a crash in the instant between the two can repeat one append of one chunk. A table rebuilt from key ranges is written to a hidden `_ingest_build_*` table and
swapped in by `finish_build`, so readers never see it half-finished.

Who may load is decided by `require_access` before anything is written, with the answers a SQL statement would get from the table access guard (CREATE TABLE, CREATE SCHEMA,
MODIFY, MANAGE for added columns) for the current principal: the caller of a manual run, the identity stored with the pipeline for a scheduled one. The statements then run on
the engine itself (`_Direct`), because the governed engine refuses to read staged files by path to anyone table access limits.
"""
import hashlib
import math
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pyarrow.parquet as pq
from sqlglot import exp

from app.engines import EngineError, get_engine
from app.env import runtime as env_runtime
from app.governance import rewrite, write_access
from app.governance.context import current_identity
from app.governance.rewrite import DataPolicyDenied
from app.ingest.errors import PARTIAL_NOTE, Conflict, IngestError, PartialLoad
from app.ingest.files import NESTED
from app.ingest.models import normalize_name
from app.ops import hooks, quotas
from app.stores import catalog as catalog_store

DIALECTS = {"duckdb": "duckdb", "postgres": "postgres", "spark": "spark"}
INSERT_BATCH = 500
_TEMPORAL = ("TIMESTAMP", "DATE", "TIME")
MARKERS = "_ingest_commits"


@dataclass
class StagedTable:
    name: str
    files: list[Path]
    parent: str | None = None
    keys: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Commit:
    """Makes one write of a database run safe to repeat. `id` is recorded with the write; `build` is set when the write is one key range of a table that is being rebuilt:
    the rows go to that hidden table and `finish_build` swaps it in."""
    id: str
    build: str | None = None


def build_name(table: str) -> str:
    """The hidden table a split table is rebuilt in (at most 63 characters, the PostgreSQL limit)."""
    name = f"_ingest_build_{table}"
    return name if len(name) <= 63 else name[:54] + "_" + hashlib.sha1(table.encode()).hexdigest()[:8]


@dataclass
class TableResult:
    name: str
    rows: int
    action: str  # created, appended, replaced, merged, staged (a key range written to the hidden build table)
    columns: list[dict[str, str]]
    added_columns: list[dict[str, str]]
    dropped_columns: list[str] = field(default_factory=list)


def _q(dialect: str, *parts: str) -> str:
    return ".".join(exp.to_identifier(p, quoted=True).sql(dialect=dialect) for p in parts)


def _lit(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _row_count(files: list[Path]) -> int:
    return sum(pq.ParquetFile(f).metadata.num_rows for f in files)


def _parquet_rel(files: list[Path], extra: str = "") -> str:
    return f"read_parquet([{', '.join(_lit(str(f)) for f in files)}], union_by_name=true{extra})"


def _describe(files: list[Path]) -> list[tuple[str, str]]:
    con = duckdb.connect()
    try:
        return [(r[0], r[1]) for r in con.execute(f"DESCRIBE SELECT * FROM {_parquet_rel(files)}").fetchall()]
    finally:
        con.close()


def _target_type(duck_type: str, dialect: str) -> str:
    if NESTED.search(duck_type) or duck_type == "JSON":
        return "TEXT" if dialect == "postgres" else "STRING"
    if duck_type in ("HUGEINT", "UHUGEINT", "UBIGINT"):
        return "DECIMAL(38,0)"
    try:
        return exp.DataType.build(duck_type, dialect="duckdb").sql(dialect=dialect)
    except Exception:  # noqa: BLE001 - sqlglot raises ParseError or ValueError for types it cannot map; text always loads
        return "TEXT" if dialect == "postgres" else "STRING"


def _column_diff(before: list[dict[str, str]] | None, after: list[dict[str, str]]) -> tuple[list[dict[str, str]], list[str]]:
    """Columns a replaced table gained and lost. A brand new table reports no changes here: its creation is the change."""
    if before is None:
        return [], []
    old = {c["name"] for c in before}
    new = {c["name"] for c in after}
    return [c for c in after if c["name"] not in old], sorted(old - new)


def _existing(eng, schema: str, table: str) -> list[dict[str, str]] | None:
    if table not in {t["name"] for t in eng.tables(schema)}:
        return None
    return eng.columns(schema, table)


def _check_keys(keys: list[str], src_cols: list[str], target_cols: list[str] | None, table: str) -> list[str]:
    if not keys:
        raise IngestError(f"Merge into '{table}' needs key columns. Set the key columns for this table.")
    out = [normalize_name(k) for k in keys]
    missing = [k for k in out if k not in src_cols]
    if missing:
        raise IngestError(f"Merge key {', '.join(missing)} is not a column of the data for '{table}'. Columns: {', '.join(src_cols)}")
    if target_cols is not None:
        gone = [k for k in out if k not in target_cols]
        if gone:
            raise IngestError(f"Merge key {', '.join(gone)} is not a column of the existing table '{table}'")
    return out


def _ensure_schema(eng, dialect: str, schema: str) -> None:
    eng.execute(f"CREATE SCHEMA IF NOT EXISTS {_q(dialect, schema)}")


# ---------- DuckDB (native Parquet) ----------

def _dedupe_select(dialect: str, files: list[Path], names: list[str], keys: list[str]) -> str:
    """Rows of the staged files with one row per key, the last one in file order winning."""
    key_list = ", ".join(_q(dialect, k) for k in keys)
    ranked = _parquet_rel(files, ", filename=true, file_row_number=true")
    cols = ", ".join(_q(dialect, n) for n in names)
    return (f"SELECT {cols} FROM (SELECT *, row_number() OVER (PARTITION BY {key_list} "
            f"ORDER BY filename DESC, file_row_number DESC) AS _ingest_rn FROM {ranked}) WHERE _ingest_rn = 1")


def _merge_keys(st: StagedTable, mode: str, names: list[str], existing: list[dict[str, str]] | None) -> list[str]:
    """Key columns for a merge of a top-level table. Nested tables follow their parent and have none."""
    if mode != "merge" or st.parent is not None:
        return []
    return _check_keys(st.keys, names, [c["name"] for c in existing] if existing is not None else None, st.name)


def _marker_ddl(dialect: str, schema: str) -> list[str]:
    """Creates the commit marker table if it is missing. Its key is what refuses a second write of the same commit id: a PRIMARY KEY on PostgreSQL, a unique index on DuckDB
    (whose engine does not take column constraints in a CREATE TABLE); Spark has no key to enforce, and relies on `committed` alone."""
    q = _q(dialect, schema, MARKERS)
    if dialect == "spark":
        return [f"CREATE TABLE IF NOT EXISTS {q} (commit_id STRING, table_name STRING, row_count BIGINT) USING DELTA"]
    if dialect == "postgres":
        return [f"CREATE TABLE IF NOT EXISTS {q} (commit_id TEXT PRIMARY KEY, table_name TEXT, row_count BIGINT)"]
    return [f"CREATE TABLE IF NOT EXISTS {q} AS SELECT CAST(NULL AS VARCHAR) AS commit_id, CAST(NULL AS VARCHAR) AS table_name, CAST(NULL AS BIGINT) AS row_count WHERE false",
            f"CREATE UNIQUE INDEX IF NOT EXISTS {_q(dialect, MARKERS + '_key')} ON {q} (commit_id)"]


def _marker_insert(dialect: str, schema: str, commit_id: str, table: str, rows: int) -> str:
    return f"INSERT INTO {_q(dialect, schema, MARKERS)} (commit_id, table_name, row_count) VALUES ({_lit(commit_id)}, {_lit(table)}, {rows})"


def _plan_duckdb(eng, schema: str, st: StagedTable, mode: str, cols: list[tuple[str, str]], how: Commit | None = None) -> tuple[list[str], TableResult]:
    """The statements that load one staged table, and its result. The caller runs the statements of every table in one transaction."""
    d = "duckdb"
    names = [c[0] for c in cols]
    into = how.build if how and how.build else st.name
    if into != st.name:
        mode = "append"  # key ranges of a rebuilt table accumulate in the build table; the swap decides what the target becomes
    qt = _q(d, schema, into)
    col_list = ", ".join(_q(d, n) for n in names)
    existing = _existing(eng, schema, into)
    if existing is not None and mode == "create":
        raise Conflict(f"Table {schema}.{st.name} already exists. Choose append, replace or merge, or pick another table name.")
    keys = _merge_keys(st, mode, names, existing)
    select = _dedupe_select(d, st.files, names, keys) if keys else f"SELECT {col_list} FROM {_parquet_rel(st.files)}"
    stmts = [f"CREATE SCHEMA IF NOT EXISTS {_q(d, schema)}"]
    if how:
        stmts += _marker_ddl(d, schema)
    added: list[dict[str, str]] = []
    dropped: list[str] = []
    if existing is None or mode == "replace":
        action = "created" if existing is None else "replaced"
        stmts.append(f"CREATE OR REPLACE TABLE {qt} AS {select}")
        final_cols = [{"name": n, "type": t} for n, t in cols]
        added, dropped = _column_diff(existing, final_cols)
    else:
        have = {c["name"] for c in existing}
        added = [{"name": n, "type": t} for n, t in cols if n not in have]
        stmts += [f"ALTER TABLE {qt} ADD COLUMN {_q(d, c['name'])} {c['type']}" for c in added]
        action = "appended"
        if keys:
            key_list = ", ".join(_q(d, k) for k in keys)
            stmts.append(f"DELETE FROM {qt} WHERE ({key_list}) IN (SELECT {key_list} FROM {_parquet_rel(st.files)})")
            action = "merged"
        elif mode == "merge":  # nested table: drop rows whose parent row was replaced by the merge
            stmts.append(f"DELETE FROM {qt} WHERE _dlt_parent_id NOT IN (SELECT _dlt_id FROM {_q(d, schema, st.parent or '')})")
            action = "merged"
        stmts.append(f"INSERT INTO {qt} ({col_list}) {select}")
        final_cols = existing + added
    rows = _row_count(st.files)
    if how:
        stmts.append(_marker_insert(d, schema, how.id, st.name, rows))
    return stmts, TableResult(st.name, rows, "staged" if into != st.name else action, final_cols, added, dropped)


# ---------- PostgreSQL and Spark (INSERT through the Engine API) ----------

def _render(v: Any, dialect: str, target_type: str) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, Decimal)):
        return str(v)
    if isinstance(v, float):
        return "NULL" if not math.isfinite(v) else repr(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        h = bytes(v).hex()
        return f"X'{h}'" if dialect == "spark" else f"'\\x{h}'"
    if isinstance(v, (datetime, date, dtime)):
        v = v.isoformat(sep=" ") if isinstance(v, datetime) else v.isoformat()
    s = str(v)
    s = s.replace("\\", "\\\\").replace("'", "\\'") if dialect == "spark" else s.replace("'", "''")
    lit = f"'{s}'"
    return f"CAST({lit} AS {target_type})" if any(target_type.upper().startswith(t) for t in _TEMPORAL) else lit


def _fill_scratch(eng, dialect: str, schema: str, scratch: str, st: StagedTable, cols: list[tuple[str, str]], keys: list[str]) -> None:
    qs = _q(dialect, schema, scratch)
    ttypes = [_target_type(t, dialect) for _, t in cols]
    eng.execute(f"DROP TABLE IF EXISTS {qs}")
    eng.execute(f"CREATE TABLE {qs} ({', '.join(f'{_q(dialect, n)} {tt}' for (n, _), tt in zip(cols, ttypes))})")
    selects = []
    for n, t in cols:
        q = _q("duckdb", n)
        if NESTED.search(t):
            selects.append(f"to_json({q})::VARCHAR AS {q}")
        elif any(t.startswith(x) for x in _TEMPORAL):
            selects.append(f"CAST({q} AS VARCHAR) AS {q}")
        else:
            selects.append(q)
    con = duckdb.connect()
    try:
        names = [n for n, _ in cols]
        source = f"({_dedupe_select('duckdb', st.files, names, keys)})" if keys else _parquet_rel(st.files)
        cur = con.execute(f"SELECT {', '.join(selects)} FROM {source}")
        head = f"INSERT INTO {qs} ({', '.join(_q(dialect, n) for n, _ in cols)}) VALUES "
        while True:
            batch = cur.fetchmany(INSERT_BATCH)
            if not batch:
                break
            values = ", ".join("(" + ", ".join(_render(v, dialect, tt) for v, tt in zip(row, ttypes)) + ")" for row in batch)
            eng.execute(head + values)
    finally:
        con.close()


def _spark_merge(schema: str, st: StagedTable, qt: str, qscratch: str, keys: list[str], names: list[str]) -> list[str]:
    """Delta cannot DELETE with a subquery, so a merge is one MERGE INTO. Nested tables drop rows whose parent row is gone first."""
    q = lambda n: _q("spark", n)  # noqa: E731
    if keys:
        on = " AND ".join(f"t.{q(k)} = s.{q(k)}" for k in keys)
        sets = ", ".join(f"t.{q(n)} = s.{q(n)}" for n in names if n not in keys)
        matched = f"WHEN MATCHED THEN UPDATE SET {sets} " if sets else ""
        return [f"MERGE INTO {qt} AS t USING {qscratch} AS s ON {on} {matched}"
                f"WHEN NOT MATCHED THEN INSERT ({', '.join(q(n) for n in names)}) VALUES ({', '.join('s.' + q(n) for n in names)})"]
    parent = _q("spark", schema, st.parent or "")
    return [f"MERGE INTO {qt} AS t USING {parent} AS p ON t._dlt_parent_id = p._dlt_id WHEN NOT MATCHED BY SOURCE THEN DELETE",
            f"INSERT INTO {qt} ({', '.join(q(n) for n in names)}) SELECT {', '.join(q(n) for n in names)} FROM {qscratch}"]


def _load_generic(eng, dialect: str, schema: str, st: StagedTable, mode: str, cols: list[tuple[str, str]], how: Commit | None = None) -> TableResult:
    """Loads one staged table. The rows go to a scratch table first; what changes the target is then a list of statements. PostgreSQL runs them as one request, which the
    server runs as one transaction (a failure changes nothing); Spark runs them one by one (see the module doc for what that means)."""
    names = [c[0] for c in cols]
    into = how.build if how and how.build else st.name
    if into != st.name:
        mode = "append"
    qt = _q(dialect, schema, into)
    scratch = f"_ingest_tmp_{st.name}"[:63]
    qscratch = _q(dialect, schema, scratch)
    existing = _existing(eng, schema, into)
    if existing is not None and mode == "create":
        raise Conflict(f"Table {schema}.{st.name} already exists. Choose append, replace or merge, or pick another table name.")
    keys = _merge_keys(st, mode, names, existing)
    _ensure_schema(eng, dialect, schema)
    if how:
        for ddl in _marker_ddl(dialect, schema):
            eng.execute(ddl)
    rows = _row_count(st.files)
    steps: list[str] = []
    applied = 0
    try:
        _fill_scratch(eng, dialect, schema, scratch, st, cols, keys)
        added: list[dict[str, str]] = []
        dropped: list[str] = []
        col_list = ", ".join(_q(dialect, n) for n in names)
        if existing is None or mode == "replace":
            action = "created" if existing is None else "replaced"
            if dialect == "spark":
                steps.append(f"CREATE OR REPLACE TABLE {qt} USING DELTA AS SELECT {col_list} FROM {qscratch}")  # one atomic Delta commit: the old table is readable until it lands
            else:
                if existing is not None:
                    steps.append(f"DROP TABLE {qt}")
                steps.append(f"ALTER TABLE {qscratch} RENAME TO {_q(dialect, into)}")
            final_cols = [{"name": n, "type": _target_type(t, dialect)} for n, t in cols]
            added, dropped = _column_diff(existing, final_cols)
        else:
            have = {c["name"] for c in existing}
            added = [{"name": n, "type": _target_type(t, dialect)} for n, t in cols if n not in have]
            for c in added:
                steps.append(f"ALTER TABLE {qt} ADD COLUMNS ({_q(dialect, c['name'])} {c['type']})" if dialect == "spark" else f"ALTER TABLE {qt} ADD COLUMN {_q(dialect, c['name'])} {c['type']}")
            action = "appended"
            if dialect == "spark" and mode == "merge":
                steps += _spark_merge(schema, st, qt, qscratch, keys, names)
                action = "merged"
            else:
                if keys:
                    key_list = ", ".join(_q(dialect, k) for k in keys)
                    steps.append(f"DELETE FROM {qt} WHERE ({key_list}) IN (SELECT {key_list} FROM {qscratch})")
                    action = "merged"
                elif mode == "merge":
                    steps.append(f"DELETE FROM {qt} WHERE _dlt_parent_id NOT IN (SELECT _dlt_id FROM {_q(dialect, schema, st.parent or '')})")
                    action = "merged"
                steps.append(f"INSERT INTO {qt} ({col_list}) SELECT {col_list} FROM {qscratch}")
            final_cols = existing + added
        if how:
            steps.append(_marker_insert(dialect, schema, how.id, st.name, rows))
        if dialect == "postgres":
            eng.execute(";\n".join(steps))
            applied = len(steps)
        else:
            for step in steps:
                eng.execute(step)
                applied += 1
    except EngineError as e:
        if applied and dialect != "postgres":  # Spark changed the target with some statements and failed on a later one
            raise PartialLoad(f"{e}") from e
        raise
    finally:
        try:
            eng.execute(f"DROP TABLE IF EXISTS {qscratch}")
        except EngineError:
            pass
    return TableResult(st.name, rows, "staged" if into != st.name else action, final_cols, added, dropped)


def catalog_of(eng, schema: str) -> str | None:
    """Catalog that holds `schema` on an engine, as the Catalog page names it. Uses only the Engine API, so every engine answers."""
    try:
        for s in eng.schemas():
            if s["schema"] == schema and s["catalog"] not in ("system", "temp"):
                return s["catalog"]
    except EngineError:
        pass  # the label is cosmetic; a load that succeeded must not fail because the catalog could not be named
    return None


def _locate(eng, engine_name: str, schema: str) -> tuple[str, bool]:
    """(catalog a table of `schema` lands in, whether the schema exists there). The engine's default catalog wins when it holds the schema, as it does for an unqualified name."""
    default = "spark_catalog" if engine_name == "spark" else str(eng.execute("select current_database()", 1).rows[0][0]).lower()
    held = [s["catalog"].lower() for s in eng.schemas() if s["schema"].lower() == schema.lower() and s["catalog"] not in ("system", "temp")]
    if default in held or not held:
        return default, bool(held)
    return held[0], True


def require_access(engine_name: str, schema: str, tables: dict[str, list[str] | None], mode: str) -> tuple[str, bool]:
    """Refuses, before anything is written, a load the person it runs as (the current principal) may not make, with the answer the same statement would get on the SQL path:
    CREATE TABLE on the schema for a table that is new (CREATE SCHEMA on the catalog when the schema is new too), MODIFY on a table that is appended to, merged into or
    replaced, MANAGE when an append adds columns. `tables` maps each table the load writes to the columns it brings (None while they are not known, as when a pipeline is
    saved). A table a row filter or column mask applies to cannot be merged into or replaced, as on the SQL path. Returns the catalog and whether the schema exists."""
    if engine_name not in DIALECTS:
        raise IngestError(f"Engine '{engine_name}' cannot be a target. Supported targets: {', '.join(DIALECTS)}.")
    try:
        eng = get_engine(engine_name).inner  # unfiltered: what exists decides what the load does, whether or not the person may see it
        catalog, schema_exists = _locate(eng, engine_name, schema)
        state = {name: (_existing(eng, schema, name) if schema_exists else None) for name in tables}
    except EngineError as e:
        raise IngestError(f"Could not read the target: {e}") from e
    ident = current_identity()
    for name, brings in tables.items():
        existing = state[name]
        if existing is not None and mode == "create":
            raise Conflict(f"Table {schema}.{name} already exists. Choose another name, or overwrite or append to it.")
        if existing is None or mode == "replace":
            write_access.create_table(catalog, schema, name, replace=existing is not None, schema_exists=schema_exists, table_exists=existing is not None, engine=engine_name)
        else:
            write_access.modify_table(catalog, schema, name, engine=engine_name)
            if brings is not None and set(brings) - {c["name"] for c in existing}:
                write_access.manage_table(catalog, schema, name, engine=engine_name)  # an append that widens the table is an ALTER
        fqn = f"{catalog}.{schema}.{name}".lower()
        if existing is not None and mode in ("replace", "merge") and rewrite.is_restricted(fqn, ident):
            raise DataPolicyDenied(f"Blocked by data policy: {mode} into {fqn} is not available while a row filter or column mask applies to you. Append to it or query it with SQL instead.")
    return catalog, schema_exists


class _Direct:
    """The target engine itself, for the statements of a load. The staged files are read by path, which the governed engine refuses to anyone table access limits, so who may
    load is decided by `require_access` before the first statement; what the governed engine adds around a statement (read-only environments and tokens, the storage quota,
    metering) is kept here."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def execute(self, statement: str, row_limit: int = 1000) -> Any:
        blocked = env_runtime.sql_block_reason(statement)
        if blocked:
            raise EngineError(blocked)
        quotas.check_write_statement(statement)
        with hooks.engine_call(self.inner.name):
            return self.inner.execute(statement, row_limit)


def _record_owners(eng, engine_name: str, catalog: str, schema: str, schema_was_new: bool, results: list[TableResult]) -> None:
    """The person the load ran as owns the schema and the tables it created, so table access lets them use their own; an existing owner is kept."""
    ident = current_identity()
    if ident.anonymous or not ident.principal_id:
        return
    if schema_was_new:
        try:
            made = _locate(eng, engine_name, schema)[1]
        except EngineError:
            made = bool(results)  # the engine cannot say now; a table that loaded proves the schema exists
        if made:
            catalog_store.set_owner_if_new(f"{catalog}.{schema}".lower(), ident.username)
    for r in results:
        if r.action == "created":
            catalog_store.set_owner_if_new(f"{catalog}.{schema}.{r.name}".lower(), ident.username)


def load(engine_name: str, schema: str, tables: list[StagedTable], mode: str) -> list[TableResult]:
    """Load staged tables (parents before children) and return one result each. Raises IngestError with a message to show, and DataPolicyDenied when the person the load
    runs as lacks a privilege it needs, before any table is written."""
    cols = {st.name: _describe(st.files) for st in tables}
    catalog, schema_exists = require_access(engine_name, schema, {name: [c for c, _ in cs] for name, cs in cols.items()}, mode)
    eng = _Direct(get_engine(engine_name).inner)
    dialect = DIALECTS[engine_name]
    results: list[TableResult] = []
    try:
        if engine_name == "duckdb":
            # One transaction for every table: a failure loads nothing, so a repeated run never finds a parent loaded without its child tables.
            plans = [_plan_duckdb(eng, schema, st, mode, cols[st.name]) for st in tables]
            if plans:
                eng.execute("BEGIN;\n" + ";\n".join(s for stmts, _ in plans for s in stmts) + ";\nCOMMIT")
            results = [r for _, r in plans]
            return results
        for st in tables:
            results.append(_load_generic(eng, dialect, schema, st, mode, cols[st.name]))
    except PartialLoad as e:
        raise PartialLoad(f"{engine_name}: {e}. {PARTIAL_NOTE}") from e
    except EngineError as e:
        if results:
            raise PartialLoad(f"{engine_name}: {e}. Already loaded in this run: {', '.join(r.name for r in results)}. {PARTIAL_NOTE}") from e
        raise IngestError(f"{engine_name}: {str(e).split(chr(10))[0]}") from e  # the engine's later lines quote the statement and the staging path
    finally:
        _record_owners(eng, engine_name, catalog, schema, not schema_exists, results)
    return results


# ---------- one write at a time (database pipelines) ----------

def _engine_error(engine_name: str, e: EngineError) -> IngestError:
    return IngestError(f"{engine_name}: {str(e).split(chr(10))[0]}")  # the engine's later lines quote the statement and the staging path


def commit(engine_name: str, schema: str, st: StagedTable, mode: str, how: Commit) -> TableResult:
    """Writes one staged table, or one key range of a table (`how.build`), to the target in one all-or-nothing step, with the privilege checks `load` makes for `mode`
    (a rebuild needs what a replace needs). Raises IngestError, and DataPolicyDenied when the person the write runs as lacks a privilege it needs. The caller asks
    `committed` first; a repeated commit id is refused by the marker table's key on DuckDB and PostgreSQL."""
    cols = _describe(st.files)
    catalog, schema_exists = require_access(engine_name, schema, {st.name: [c for c, _ in cols]}, "replace" if how.build else mode)
    eng = _Direct(get_engine(engine_name).inner)
    result: TableResult | None = None
    try:
        if engine_name == "duckdb":
            stmts, result = _plan_duckdb(eng, schema, st, mode, cols, how)
            eng.execute("BEGIN;\n" + ";\n".join(stmts) + ";\nCOMMIT")
        else:
            result = _load_generic(eng, DIALECTS[engine_name], schema, st, mode, cols, how)
    except PartialLoad as e:
        raise PartialLoad(f"{engine_name}: {e}. {PARTIAL_NOTE}") from e
    except EngineError as e:
        raise _engine_error(engine_name, e) from e
    finally:
        _record_owners(eng, engine_name, catalog, schema, not schema_exists, [result] if result else [])
    return result


def finish_build(engine_name: str, schema: str, table: str, build: str, commit_id: str, rows: int) -> TableResult | None:
    """Swaps the hidden table a split table was rebuilt in into place of the target, in one all-or-nothing step (Spark: one atomic CREATE OR REPLACE TABLE, then the hidden
    table is dropped). None when no rows were ever written to the build table (an empty source) or it was already swapped in: the target is left as it is."""
    eng = _Direct(get_engine(engine_name).inner)
    dialect = DIALECTS[engine_name]
    try:
        if _existing(eng, schema, build) is None:
            return None
        before = _existing(eng, schema, table)
        qt, qb = _q(dialect, schema, table), _q(dialect, schema, build)
        if dialect == "spark":
            steps = [f"CREATE OR REPLACE TABLE {qt} USING DELTA AS SELECT * FROM {qb}", f"DROP TABLE {qb}"]
        else:
            steps = [f"DROP TABLE IF EXISTS {qt}", f"ALTER TABLE {qb} RENAME TO {_q(dialect, table)}"]
        steps.append(_marker_insert(dialect, schema, commit_id, table, rows))
        if engine_name == "duckdb":
            eng.execute("BEGIN;\n" + ";\n".join(steps) + ";\nCOMMIT")
        elif dialect == "postgres":
            eng.execute(";\n".join(steps))
        else:
            for step in steps:
                eng.execute(step)
        after = eng.columns(schema, table)
        catalog = _locate(eng.inner, engine_name, schema)[0]
    except EngineError as e:
        raise _engine_error(engine_name, e) from e
    added, dropped = _column_diff(before, after)
    result = TableResult(table, rows, "created" if before is None else "replaced", after, added, dropped)
    _record_owners(eng, engine_name, catalog, schema, False, [result])
    return result


def committed(engine_name: str, schema: str, ids: list[str]) -> dict[str, int]:
    """Which of these commit ids the target already holds, with the rows each wrote."""
    if not ids:
        return {}
    try:
        eng = get_engine(engine_name).inner
        if MARKERS not in {t["name"] for t in eng.tables(schema)}:
            return {}
        q = _q(DIALECTS[engine_name], schema, MARKERS)
        found: dict[str, int] = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            for r in eng.execute(f"SELECT commit_id, row_count FROM {q} WHERE commit_id IN ({', '.join(_lit(x) for x in part)})", len(part) + 1).rows:
                found[str(r[0])] = int(r[1])
        return found
    except EngineError as e:
        raise IngestError(f"Could not read the target: {e}") from e


def table_exists(engine_name: str, schema: str, table: str) -> bool:
    try:
        return table in {t["name"] for t in get_engine(engine_name).inner.tables(schema)}
    except EngineError as e:
        raise IngestError(f"Could not read the target: {e}") from e


def drop_table(engine_name: str, schema: str, table: str) -> None:
    try:
        _Direct(get_engine(engine_name).inner).execute(f"DROP TABLE IF EXISTS {_q(DIALECTS[engine_name], schema, table)}")
    except EngineError as e:
        raise _engine_error(engine_name, e) from e


def forget_commits(engine_name: str, schema: str, pipeline_id: int, keep_generation: int | None) -> None:
    """Deletes the commit markers of a pipeline: those of older passes (`keep_generation` is the current pass), or all of them when it is None."""
    try:
        eng = get_engine(engine_name).inner
        if MARKERS not in {t["name"] for t in eng.tables(schema)}:
            return
        keep = f" AND commit_id NOT LIKE {_lit(f'p{pipeline_id}:g{keep_generation}:%')}" if keep_generation is not None else ""
        _Direct(eng).execute(f"DELETE FROM {_q(DIALECTS[engine_name], schema, MARKERS)} WHERE commit_id LIKE {_lit(f'p{pipeline_id}:g%')}{keep}")
    except EngineError as e:
        raise _engine_error(engine_name, e) from e
