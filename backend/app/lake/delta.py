# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Delta Lake tables on the local lake, written with delta-rs and read through DuckDB's delta extension.

Each table is a Delta directory (data_dir("lake", "delta") for managed tables), registered in `stores.lake` and published
in DuckDB as `create view <catalog>.<schema>.<name> as select * from delta_scan('<path>')`. Writers run delta-rs;
DuckDB only reads, always inside `duckdb_lock()` (the warehouse lock) so dbt runs and Delta writes do not collide.
"""
import json
import logging
import os
import re
import shutil
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator

import deltalake
import pyarrow as pa
from deltalake import CommitProperties, DeltaTable, Field, write_deltalake

from app.engines import get_engine
from app.engines.base import EngineError, QueryResult
from app.lake.sqlrewrite import parse_timestamp, rewrite_time_travel, version_at
from app.paths import data_dir
from app.stores import lake as registry

log = logging.getLogger(__name__)
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_ROWS = 1000
_actor: ContextVar[str | None] = ContextVar("lake_actor", default=None)
_backend: ContextVar[str] = ContextVar("lake_backend", default="duckdb")


@contextmanager
def acting_as(user: str | None) -> Iterator[None]:
    """Record `user` as userName in the commits written inside this block (shown in the table history)."""
    token = _actor.set(user)
    try:
        yield
    finally:
        _actor.reset(token)


def _commit() -> CommitProperties | None:
    user = _actor.get()
    return CommitProperties(custom_metadata={"userName": user}) if user else None


# ---------- small helpers ----------

def _q(*parts: str) -> str:
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


def _lit(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def managed_root() -> Path:
    return data_dir("lake", "delta")


def _safe(part: str) -> str:
    if not part or part in (".", "..") or "/" in part or "\\" in part:
        raise EngineError(f"'{part}' cannot be used in a storage path")
    return part


def managed_path(catalog: str, schema: str, name: str) -> Path:
    return managed_root() / _safe(catalog) / _safe(schema) / _safe(name)


def _sql(sql: str, limit: int = 100000) -> QueryResult:
    """The lake's own bookkeeping (existence checks, loading the extension, publishing, renaming and dropping the views): run on the engine itself, as the system. The caller's
    privilege for what these statements serve is decided before them (`table_row`, `create_table`, `convert`), and the governed engine would refuse INSTALL and view DDL to
    anyone table access limits."""
    engine = get_engine("duckdb")
    return getattr(engine, "inner", engine).execute(sql, limit)


def _governed(sql: str) -> Any:
    """The query as the signed-in user may run it, as a `rewrite.Plan`: refused when it reaches the platform's own state files, and data policies (row filters, masks) and table
    access applied like the SQL editor does."""
    from app.governance import engine_hook

    engine = get_engine("duckdb")
    return engine_hook.plan_statement(getattr(engine, "inner", engine), sql)


def jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (bool, str)):
        return v
    if isinstance(v, int):
        return v if abs(v) < 2**53 else str(v)
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else str(v)
    if isinstance(v, (datetime, date, time)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "0x" + bytes(v).hex()
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [jsonable(x) for x in v]
    return str(v)


def _iso(ms: int | None) -> str | None:
    return None if ms is None else datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds")


def _one_statement(sql: str) -> str:
    """The source query of a Delta write: one SELECT (or set operation), never a statement that changes something else."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import SqlglotError

    text = sql.strip().rstrip(";").strip()
    if not text:
        raise EngineError("the query is empty")
    try:
        parsed = [s for s in sqlglot.parse(text, read="duckdb") if s is not None]
    except SqlglotError:
        return text  # the engine reports its own syntax error
    if len(parsed) != 1 or not isinstance(parsed[0], (exp.Query, exp.Values)):
        raise EngineError("the source must be a single SELECT query")
    return text


@contextmanager
def duck_reader(sql: str, trusted: bool = False) -> Iterator[pa.RecordBatchReader]:
    """Stream a DuckDB query as Arrow batches while holding the warehouse lock; time travel in the query is resolved. The query is checked and rewritten for the person (table
    grants, row filters, column masks) unless it is the platform's own text that reads nothing a policy covers (`trusted`: a file the person just uploaded)."""
    import duckdb

    from app.engines import relations
    from app.engines.duckdb_engine import DuckDBEngine, duckdb_lock, run_statement
    from app.governance import fileguard

    if _backend.get() == "uc":
        if not trusted:
            fileguard.check(sql, "duckdb")  # Unity Catalog's reader runs the text in DuckDB as well
        with _uc().arrow_reader(_one_statement(sql)) as reader:
            yield reader
        return
    planned = None if trusted else _governed(_one_statement(sql))
    statement = rewrite_time_travel(_one_statement(sql) if planned is None else planned.sql)
    try:
        with duckdb_lock(what="a Delta write"):
            con = DuckDBEngine._connect()
            try:
                with relations.bound({**relations.current(), **({} if planned is None else planned.relations)}), DuckDBEngine._guarded(con):  # the statement's time limit, cancellation, the document functions (a source may call ai_extract) and the rows of any system table it reads
                    yield run_statement(con, statement).to_arrow_reader()
            finally:
                con.close()
    except duckdb.Error as e:
        raise EngineError(str(e)) from e


def ensure_extension() -> None:
    """DuckDB's delta extension is downloaded once; make that happen before the first view is created."""
    _sql("install delta")
    _sql("load delta")


@contextmanager
def using(engine: str | None) -> Iterator[None]:
    """Resolve table names against another engine's catalog (Unity Catalog) instead of the DuckDB registry."""
    token = _backend.set(engine or "duckdb")
    try:
        yield
    finally:
        _backend.reset(token)


def _uc():
    from app.engines import uc_engine
    return uc_engine


def _authorize(access: str, catalog: str, schema: str, name: str) -> None:
    """Table access for a Delta table of the lake, for whoever acts now (the request's person, or the identity a job runs as): "write" needs MODIFY and "manage" needs
    MANAGE, the answer a SQL statement would get (`DataPolicyDenied`, which the API turns into 403). "read" and "none" are not decided here: the routers answer who may read
    (BROWSE for metadata, SELECT for contents) and the engine applies row filters and masks to the rows it returns. Administrators and a workspace with no table access
    rules are not limited."""
    from app.governance import write_access

    if access == "write":
        write_access.modify_table(catalog, schema, name)
    elif access == "manage":
        write_access.manage_table(catalog, schema, name)


def table_row(catalog: str, schema: str, name: str, access: str = "read") -> dict:
    """{"path", "source", "created_at"} of a Delta table, or LookupError. For a Unity Catalog table in a workspace attached to a shared metastore
    the caller must hold the privilege `access` names: "read", "write" (change the data), "manage" (change or drop the table) or "none" (metadata only)."""
    if _backend.get() == "uc":
        if access != "none":
            from app.lake import uc_access
            uc_access.table(access, catalog, schema, name)
        return _uc().delta_row(catalog, schema, name)
    _authorize(access, catalog, schema, name)
    row = registry.get(catalog, schema, name)
    if row is None:
        raise LookupError(f"{catalog}.{schema}.{name} is not a Delta table")
    return row


def is_delta(catalog: str, schema: str, name: str, engine: str = "duckdb") -> bool:
    if engine == "uc":
        return _uc().is_local_delta(catalog, schema, name)
    return registry.get(catalog, schema, name) is not None


def location(catalog: str, schema: str, name: str, engine: str = "duckdb") -> str | None:
    with using(engine):
        try:
            return table_row(catalog, schema, name, "none")["path"]
        except LookupError:
            return None


def size_bytes(catalog: str, schema: str, name: str, engine: str = "duckdb") -> int | None:
    """Bytes of the data files in the current version, or None when the table is not a local Delta table."""
    path = location(catalog, schema, name, engine)
    if path is None:
        return None
    try:
        return int(sum(pa.table(DeltaTable(path).get_add_actions(flatten=True)).column("size_bytes").to_pylist()))
    except Exception:  # noqa: BLE001 - size is informational; an unreadable log is reported by the other endpoints
        return None


def open_table(catalog: str, schema: str, name: str, access: str = "read") -> DeltaTable:
    row = table_row(catalog, schema, name, access)
    try:
        return DeltaTable(row["path"])
    except Exception as e:  # noqa: BLE001 - delta-rs raises plain exceptions for a missing or damaged log
        raise EngineError(f"cannot open the Delta table at {row['path']}: {e}") from e


def _valid_name(name: str, what: str) -> str:
    name = name.strip()
    if not _NAME.match(name):
        raise EngineError(f"{what} names use letters, digits and underscores and cannot start with a digit")
    return name


def _check_new(catalog: str, schema: str, name: str) -> None:
    _valid_name(name, "table")
    if not _sql(f"select 1 from information_schema.schemata where catalog_name = {_lit(catalog)} and schema_name = {_lit(schema)}", 1).rows:
        raise LookupError(f"schema {catalog}.{schema} does not exist")
    if _sql(f"select 1 from information_schema.tables where table_catalog = {_lit(catalog)} and table_schema = {_lit(schema)} and table_name = {_lit(name)}", 1).rows:
        raise FileExistsError(f"{catalog}.{schema}.{name} already exists")


def publish(catalog: str, schema: str, name: str, path: str) -> None:
    ensure_extension()
    _sql(f"create or replace view {_q(catalog, schema, name)} as select * from delta_scan({_lit(path)})")


def republish(catalog: str, schema: str, name: str) -> None:
    """Rebuild the view over the table's files after a change of columns (ADD, RENAME, DROP, RESTORE, schema evolution): DuckDB keeps the column list of a view as it was
    when the view was made, and information_schema, the catalog and data policies read that list."""
    publish(catalog, schema, name, table_row(catalog, schema, name, "none")["path"])


def _stage(conf: dict[str, str] | None, cdf: bool) -> dict[str, str] | None:
    cfg = dict(conf or {})
    if cdf:
        cfg["delta.enableChangeDataFeed"] = "true"
    return cfg or None


# ---------- create ----------

def create_from_query(catalog: str, schema: str, name: str, query: str, *, partition_by: list[str] | None = None,
                      description: str | None = None, cdf: bool = False, properties: dict[str, str] | None = None,
                      source: str = "query", replace: bool = False, trusted: bool = False, not_null: list[str] | None = None) -> dict:
    """CREATE TABLE ... USING DELTA AS <query>. With `replace` an existing Delta table of that name is overwritten as a new version. CREATE TABLE is checked either way; `trusted`
    skips the read check of the query, for a query the platform wrote itself over an uploaded file."""
    _valid_name(name, "table")
    from app.governance import write_access
    write_access.create_table(catalog, schema, name, replace=replace, table_exists=registry.get(catalog, schema, name) is not None)
    existing = registry.get(catalog, schema, name)
    if existing and not _sql(f"select 1 from information_schema.tables where table_catalog = {_lit(catalog)} and table_schema = {_lit(schema)} and table_name = {_lit(name)}", 1).rows:
        registry.remove(catalog, schema, name)  # the view went away behind the registry's back, for example with DROP SCHEMA ... CASCADE
        existing = None
    if existing and replace:
        out = write(catalog, schema, name, query, mode="overwrite", evolve_schema=True)
        return {"fqn": f"{catalog}.{schema}.{name}", "path": existing["path"], "version": out["version"]}
    _check_new(catalog, schema, name)
    path = managed_path(catalog, schema, name)
    if path.exists():
        shutil.rmtree(path)
    try:
        with duck_reader(query, trusted) as reader:
            write_deltalake(str(path), _not_null(reader, not_null), partition_by=partition_by or None, mode="error", name=name,
                            description=description, configuration=_stage(properties, cdf), commit_properties=_commit())
        publish(catalog, schema, name, str(path))
    except EngineError:
        shutil.rmtree(path, ignore_errors=True)
        raise
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(path, ignore_errors=True)
        raise EngineError(f"could not create the Delta table: {e}") from e
    registry.add(catalog, schema, name, str(path), source)
    _record_creator(f"{catalog}.{schema}.{name}")
    return {"fqn": f"{catalog}.{schema}.{name}", "path": str(path), "version": DeltaTable(str(path)).version()}


def _not_null(reader: pa.RecordBatchReader, columns: list[str] | None) -> pa.RecordBatchReader:
    """The stream with the named columns declared NOT NULL (the table then refuses a null in them); the rows are untouched."""
    if not columns:
        return reader
    wanted = {c.lower() for c in columns}
    missing = wanted - {f.name.lower() for f in reader.schema}
    if missing:
        raise EngineError(f"NOT NULL names a column the table does not have: {', '.join(sorted(missing))}")
    schema = pa.schema([f.with_nullable(False) if f.name.lower() in wanted else f for f in reader.schema])
    return pa.RecordBatchReader.from_batches(schema, (pa.RecordBatch.from_arrays(b.columns, schema=schema) for b in reader))


def _record_creator(fqn: str) -> None:
    """The person who made a table owns it (their own MODIFY and MANAGE follow from that); an owner already recorded is kept."""
    from app.governance.context import current_principal
    from app.stores import catalog as catalog_store

    catalog_store.set_owner_if_new(fqn.lower(), current_principal()["username"])


def create_empty(catalog: str, schema: str, name: str, columns: list[tuple[str, str]], *, partition_by: list[str] | None = None,
                 description: str | None = None, cdf: bool = False, not_null: list[str] | None = None, properties: dict[str, str] | None = None) -> dict:
    """An empty Delta table with the given DuckDB column types; `not_null` names the columns that refuse a null."""
    if not columns:
        raise EngineError("at least one column is required")
    names = [_valid_name(n, "column") for n, _ in columns]
    if len(set(names)) != len(names):
        raise EngineError("column names must be unique")
    select = ", ".join(f"cast(null as {t}) as {_q(n)}" for n, t in columns)
    return create_from_query(catalog, schema, name, f"select {select} where false", partition_by=partition_by,
                             description=description, cdf=cdf, source="columns", not_null=not_null, properties=properties)


_READERS = {".csv": "read_csv", ".tsv": "read_csv", ".parquet": "read_parquet", ".json": "read_json_auto", ".jsonl": "read_json_auto", ".ndjson": "read_json_auto"}


def create_from_file(catalog: str, schema: str, name: str, file: Path, original_name: str, **kw: Any) -> dict:
    ext = Path(original_name).suffix.lower()
    if ext not in _READERS:
        raise EngineError(f"upload a {', '.join(sorted(_READERS))} file; got '{ext or original_name}'")
    fn = _READERS[ext]
    arg = f"{_lit(str(file))}, auto_detect = true" if fn == "read_csv" else _lit(str(file))
    return create_from_query(catalog, schema, name, f"select * from {fn}({arg})", source="upload", trusted=True, **kw)


# ---------- writes ----------

def _conform(reader: pa.RecordBatchReader, dt: DeltaTable, evolve: bool, positional_names: list[str] | None = None) -> pa.RecordBatchReader:
    """Match a source to the table: columns by name (or by position for INSERT), missing ones as null, types cast."""
    target = pa.schema(dt.schema().to_arrow())
    src = reader.schema
    if positional_names is not None:
        if len(positional_names) != len(src):
            raise EngineError(f"the source has {len(src)} columns but {len(positional_names)} were expected")
        src = pa.schema([f.with_name(n) for f, n in zip(src, positional_names)])
    names = {f.name.lower(): f.name for f in target}
    extra = [f.name for f in src if f.name.lower() not in names]
    if extra and not evolve:
        raise EngineError(f"the source has columns the table does not: {', '.join(extra)}. Turn on schema evolution to add them.")
    out_fields = [pa.field(f.name, f.type) for f in target] + [f for f in src if f.name.lower() not in names]
    out_schema = pa.schema(out_fields)
    index = {f.name.lower(): i for i, f in enumerate(src)}

    def batches() -> Iterator[pa.RecordBatch]:
        for b in reader:
            cols = []
            for f in out_schema:
                i = index.get(f.name.lower())
                if i is None:
                    cols.append(pa.nulls(b.num_rows, f.type))
                else:
                    col = b.column(i)
                    cols.append(col if col.type == f.type else col.cast(f.type))
            yield pa.RecordBatch.from_arrays(cols, schema=out_schema)

    return pa.RecordBatchReader.from_batches(out_schema, batches())


def write(catalog: str, schema: str, name: str, query: str, *, mode: str = "append", evolve_schema: bool = False,
          positional_names: list[str] | None = None) -> dict:
    """Append the query result to a Delta table, or overwrite its contents (still a new version, so it can be restored)."""
    path = table_row(catalog, schema, name, "write")["path"]  # the privilege is checked before the source query is opened
    with duck_reader(query) as reader:
        out = write_reader(path, reader, mode=mode, evolve_schema=evolve_schema, positional_names=positional_names)
    if evolve_schema or mode == "overwrite":
        republish(catalog, schema, name)
    return out


def write_reader(path: str, reader: pa.RecordBatchReader, *, mode: str = "append", evolve_schema: bool = False,
                 positional_names: list[str] | None = None) -> dict:
    """Append a stream to the Delta table at `path`, or overwrite its contents."""
    if mode not in ("append", "overwrite"):
        raise EngineError("mode must be append or overwrite")
    try:
        dt = DeltaTable(path)
        before = dt.version()
        write_deltalake(dt, _conform(reader, dt, evolve_schema, positional_names), mode=mode,
                        schema_mode="merge" if evolve_schema else None, commit_properties=_commit())
        after = DeltaTable(path)
    except EngineError:
        raise
    except Exception as e:  # noqa: BLE001
        raise EngineError(_constraint_message(e) or f"write failed: {e}") from e
    last = after.history(1)[0]
    return {"version": after.version(), "previous_version": before, "metrics": last.get("operationMetrics") or {}}


def merge(catalog: str, schema: str, name: str, *, source_query: str, predicate: str,
          when_matched: dict | list[dict] | None = None, when_not_matched: dict | list[dict] | None = None,
          when_not_matched_by_source: dict | list[dict] | None = None, evolve_schema: bool = False,
          source_alias: str = "s", target_alias: str = "t") -> dict:
    """MERGE INTO target t USING (source_query) s ON predicate. A clause is {"action", "set", "condition"}; each kind takes one clause or a list, applied in order (the first
    whose condition holds wins, as in Databricks).

    when_matched.action: update_all | update | delete. when_not_matched.action: insert_all | insert (set = column -> expression).
    when_not_matched_by_source.action: delete | update. Expressions may use the aliases of the target and the source (t and s unless given).
    """
    matched, not_matched, by_source = (c if isinstance(c, list) else [c] if c else [] for c in (when_matched, when_not_matched, when_not_matched_by_source))
    if not predicate.strip():
        raise EngineError("the merge needs a join condition, for example t.id = s.id")
    if not (matched or not_matched or by_source):
        raise EngineError("add at least one WHEN clause")
    dt = open_table(catalog, schema, name, "write")
    before = dt.version()
    try:
        with duck_reader(source_query) as reader:
            source_columns = {f.name.lower() for f in reader.schema}
            source = _conform(reader, dt, evolve_schema).read_all()
        _check_merge_columns(dt, source_columns, evolve_schema, matched, not_matched, by_source, target_alias)
        m = dt.merge(source, predicate.strip(), source_alias=source_alias, target_alias=target_alias, merge_schema=evolve_schema, commit_properties=_commit())
        for wm in matched:
            cond = (wm.get("condition") or "").strip() or None
            if wm.get("action") == "update_all":
                m = m.when_matched_update_all(predicate=cond)
            elif wm.get("action") == "update":
                m = m.when_matched_update(_assignments(wm), predicate=cond)
            elif wm.get("action") == "delete":
                m = m.when_matched_delete(predicate=cond)
            else:
                raise EngineError("when matched: choose update all, update or delete")
        for wn in not_matched:
            cond = (wn.get("condition") or "").strip() or None
            if wn.get("action") == "insert_all":
                m = m.when_not_matched_insert_all(predicate=cond)
            elif wn.get("action") == "insert":
                m = m.when_not_matched_insert(_assignments(wn), predicate=cond)
            else:
                raise EngineError("when not matched: choose insert all or insert")
        for wb in by_source:
            cond = (wb.get("condition") or "").strip() or None
            if wb.get("action") == "delete":
                m = m.when_not_matched_by_source_delete(predicate=cond)
            elif wb.get("action") == "update":
                m = m.when_not_matched_by_source_update(_assignments(wb), predicate=cond)
            else:
                raise EngineError("when not matched by source: choose delete or update")
        metrics = m.execute()
    except EngineError:
        raise
    except Exception as e:  # noqa: BLE001
        raise EngineError(_merge_message(e)) from e
    if evolve_schema:
        republish(catalog, schema, name)
    return {"version": DeltaTable(table_row(catalog, schema, name, "none")["path"]).version(), "previous_version": before, "metrics": metrics}


def _merge_message(e: Exception) -> str:
    """Databricks' wording for the two merge failures people hit most: several source rows for one target row, and a constraint."""
    text = str(e)
    if "multiple source rows" in text:
        return ("Cannot perform MERGE as multiple source rows matched and attempted to modify the same target row in the Delta table in conflicting ways "
                "(DELTA_MULTIPLE_SOURCE_ROW_MATCHING_TARGET_ROW_IN_MERGE). Deduplicate the source on the join keys, for example with a GROUP BY or ROW_NUMBER, and run it again.")
    return _constraint_message(e) or f"merge failed: {e}"


def _constraint_message(e: Exception, rows_preview: bool = True) -> str | None:
    """The text of a NOT NULL or CHECK violation raised by a write, or None when the error is something else. The preview of invalid rows is what the person's own write
    carried; `rows_preview` is off when the rows are the table's own (ADD CONSTRAINT), which the person may not be allowed to read."""
    text = str(e)
    if "failed validation check" not in text:
        return None
    count = re.search(r"(\d+) rows? failed validation check", text)
    rows = text.split("Preview of invalid data:", 1)[1].strip() if rows_preview and "Preview of invalid data:" in text else ""
    return (f"A NOT NULL or CHECK constraint of the table is violated by {count.group(1) if count else 'some'} row(s) (DELTA_VIOLATE_CONSTRAINT_WITH_VALUES). "
            "The change was not made." + (f"\n{rows}" if rows else ""))


def _check_merge_columns(dt: DeltaTable, source_columns: set[str], evolve: bool, matched: list[dict], not_matched: list[dict], by_source: list[dict], target_alias: str) -> None:
    """Databricks refuses a SET or INSERT that names a column the target lacks (UNRESOLVED_COLUMN), and `UPDATE SET *` / `INSERT *` when the source misses a target column
    (DELTA_MERGE_UNRESOLVED_EXPRESSION); only schema evolution lets a source column that the target lacks through. Without this delta-rs would set a null or ignore the clause."""
    target = {f.name.lower() for f in dt.schema().fields}
    prefix = target_alias.lower() + "."
    for clause in (*matched, *not_matched, *by_source):
        for key in (clause.get("set") or {}):
            column = str(key).strip().lower()
            column = column[len(prefix):] if column.startswith(prefix) else column
            if column and column not in target and not (evolve and column in source_columns):
                raise EngineError(f"cannot resolve column {key} in the target table (UNRESOLVED_COLUMN); its columns are {', '.join(sorted(f.name for f in dt.schema().fields))}")
        if clause.get("action") in ("update_all", "insert_all") and not evolve and target - source_columns:
            raise EngineError(f"the source has no column {', '.join(sorted(target - source_columns))} that UPDATE SET * / INSERT * needs (DELTA_MERGE_UNRESOLVED_EXPRESSION). "
                              "Select every target column in the source, or list the columns to set.")


def _assignments(clause: dict) -> dict[str, str]:
    values = {k: str(v).strip() for k, v in (clause.get("set") or {}).items() if str(k).strip() and str(v).strip()}
    if not values:
        raise EngineError("choose at least one column to set, for example status = s.status")
    return values


def delete_where(catalog: str, schema: str, name: str, predicate: str | None) -> dict:
    dt = open_table(catalog, schema, name, "write")
    try:
        return dt.delete(predicate or None, commit_properties=_commit())
    except Exception as e:  # noqa: BLE001
        raise EngineError(_constraint_message(e) or f"delete failed: {e}") from e


def update_where(catalog: str, schema: str, name: str, updates: dict[str, str], predicate: str | None) -> dict:
    if not updates:
        raise EngineError("nothing to update")
    dt = open_table(catalog, schema, name, "write")
    try:
        return dt.update(updates=updates, predicate=predicate or None, commit_properties=_commit())
    except Exception as e:  # noqa: BLE001
        raise EngineError(_constraint_message(e) or f"update failed: {e}") from e


# ---------- maintenance ----------

def optimize(catalog: str, schema: str, name: str, z_order: list[str] | None = None, partition_filters: list[tuple[str, str, Any]] | None = None) -> dict:
    """OPTIMIZE: compact small files, or Z-order by `z_order`; `partition_filters` limit it to matching partitions (OPTIMIZE ... WHERE)."""
    dt = open_table(catalog, schema, name, "write")
    try:
        if z_order:
            return dt.optimize.z_order(z_order, partition_filters=partition_filters, commit_properties=_commit())
        return dt.optimize.compact(partition_filters=partition_filters, commit_properties=_commit())
    except Exception as e:  # noqa: BLE001
        raise EngineError(f"optimize failed: {e}") from e


_INTERVAL = re.compile(r"^\s*(?:interval\s+)?(\d+)\s*(week|day|hour|minute|second)s?\s*$", re.I)
_UNIT_HOURS = {"week": 168.0, "day": 24.0, "hour": 1.0, "minute": 1 / 60, "second": 1 / 3600}


def table_retention_hours(dt: DeltaTable) -> int:
    """The hours VACUUM keeps files for: the table's delta.deletedFileRetentionDuration (such as "interval 30 days"), else the Databricks default of 7 days."""
    raw = (dt.metadata().configuration or {}).get("delta.deletedFileRetentionDuration")
    m = _INTERVAL.match(raw) if raw else None
    return max(0, int(int(m.group(1)) * _UNIT_HOURS[m.group(2).lower()])) if m else 168


def vacuum(catalog: str, schema: str, name: str, retention_hours: int | None, dry_run: bool, enforce: bool = True) -> dict:
    """VACUUM; `retention_hours` None uses the table's own retention. A retention under the table's own is refused while `enforce` holds (the Databricks safety check)."""
    dt = open_table(catalog, schema, name, "write")
    try:
        files = dt.vacuum(retention_hours=retention_hours, dry_run=dry_run, enforce_retention_duration=enforce)
    except Exception as e:  # noqa: BLE001
        raise EngineError(_vacuum_message(e, retention_hours)) from e
    return {"dry_run": dry_run, "files": files, "count": len(files),
            "retention_hours": table_retention_hours(dt) if retention_hours is None else retention_hours}


def _vacuum_message(e: Exception, hours: int | None) -> str:
    text = str(e)
    if "Invalid retention period" in text:
        return (f"Are you sure you would like to vacuum files with such a low retention period ({hours} hours)? If you have writers that are currently writing to this table, "
                f"there is a risk that you may corrupt the state of your Delta table. {text.split('Generic error: ')[-1]}")
    return f"vacuum failed: {text}"


def resolve_target(dt: DeltaTable, version: int | None, timestamp: str | None) -> int | None:
    if version is not None:
        if version < 0 or version > dt.version():
            raise EngineError(f"version {version} does not exist; this table has versions 0 to {dt.version()}")
        return version
    if timestamp:
        return version_at(dt.history(), parse_timestamp(timestamp))
    return None


def restore(catalog: str, schema: str, name: str, version: int | None, timestamp: str | None) -> dict:
    """RESTORE to a version or timestamp, as a new commit. Restoring to the version the table is at changes nothing and commits nothing."""
    dt = open_table(catalog, schema, name, "write")
    target = resolve_target(dt, version, timestamp)
    if target is None:
        raise EngineError("choose a version or a timestamp to restore")
    if target == dt.version():
        return {"restored_to": target, "version": target, "metrics": {"numRemovedFile": 0, "numRestoredFile": 0, "removedFilesSize": 0, "restoredFilesSize": 0}}

    def sizes(table: DeltaTable) -> dict[str, int]:
        actions = pa.table(table.get_add_actions(flatten=True)).to_pydict()
        return dict(zip(actions["path"], actions["size_bytes"]))

    now, then = sizes(dt), sizes(DeltaTable(dt.table_uri, version=target))
    try:
        metrics = dt.restore(target, commit_properties=_commit())
    except Exception as e:  # noqa: BLE001 - e.g. data files already vacuumed
        raise EngineError(f"restore to version {target} failed: {e}") from e
    metrics = {**metrics, "removedFilesSize": sum(s for p, s in now.items() if p not in then), "restoredFilesSize": sum(s for p, s in then.items() if p not in now)}
    republish(catalog, schema, name)
    return {"restored_to": target, "version": DeltaTable(table_row(catalog, schema, name, "none")["path"]).version(), "metrics": metrics}


# Databricks SQL type names and the names delta-rs writes into the log.
_TYPE_ALIASES = {"int": "integer", "bigint": "long", "smallint": "short", "tinyint": "byte", "varchar": "string", "char": "string", "text": "string", "real": "float",
                 "dec": "decimal", "numeric": "decimal", "datetime": "timestamp", "bool": "boolean"}
_TYPE = re.compile(r"^(?P<base>[a-z_]+)\s*(?:\((?P<args>[0-9 ,]+)\))?$")


def delta_type(type_name: str) -> str:
    """A Databricks or Delta type name (int, bigint, string, varchar(20), decimal(10,2), timestamp ...) as the name the Delta log uses."""
    text = " ".join(type_name.strip().lower().split())
    m = _TYPE.match(text)
    if not m:
        raise EngineError(f"'{type_name}' is not a column type this table can add; use string, bigint, int, double, boolean, date, timestamp, binary or decimal(p,s)")
    base = _TYPE_ALIASES.get(m.group("base"), m.group("base"))
    if base in ("string",):
        return "string"
    if base == "decimal":
        args = [a.strip() for a in (m.group("args") or "10,0").split(",")]
        return f"decimal({args[0]},{args[1] if len(args) > 1 else 0})"
    if m.group("args") or base not in ("long", "integer", "short", "byte", "float", "double", "boolean", "binary", "date", "timestamp", "timestamp_ntz"):
        raise EngineError(f"'{type_name}' is not a column type this table can add; use string, bigint, int, double, boolean, date, timestamp, binary or decimal(p,s)")
    return base


def add_columns(catalog: str, schema: str, name: str, columns: list[tuple[str, str]], if_not_exists: bool = False) -> dict:
    """ALTER TABLE ADD COLUMNS: nullable columns, in one commit. A column that exists is an error unless `if_not_exists`, which skips it."""
    dt = open_table(catalog, schema, name, "manage")
    have = {f.name.lower() for f in dt.schema().fields}
    fields = []
    for column, type_name in columns:
        column = _valid_name(column, "column")
        if column.lower() in have:
            if if_not_exists:
                continue
            raise EngineError(f"column {column} already exists")
        have.add(column.lower())
        fields.append(Field(column, delta_type(type_name), nullable=True))
    if not fields:
        return {"version": dt.version()}
    try:
        dt.alter.add_columns(fields, commit_properties=_commit())
    except Exception as e:  # noqa: BLE001
        raise EngineError(f"cannot add column: {e}") from e
    republish(catalog, schema, name)
    return {"version": DeltaTable(table_row(catalog, schema, name, "none")["path"]).version()}


def add_column(catalog: str, schema: str, name: str, column: str, type_name: str) -> dict:
    return add_columns(catalog, schema, name, [(column, type_name)])


def set_properties(catalog: str, schema: str, name: str, props: dict[str, str]) -> dict:
    dt = open_table(catalog, schema, name, "manage")
    try:
        dt.alter.set_table_properties(props, raise_if_not_exists=False, commit_properties=_commit())
    except Exception as e:  # noqa: BLE001
        raise EngineError(f"cannot set properties: {e}") from e
    return {"properties": DeltaTable(table_row(catalog, schema, name, "none")["path"]).metadata().configuration}


# ---------- NOT NULL ----------
# NOT NULL is the `nullable` flag of a column's field in the table schema, and a Delta writer refuses a null in a column whose flag is false. delta-rs can clear the flag
# (`drop_column_not_null`) but has no call that sets it, so SET NOT NULL writes the commit Delta Lake itself writes for ALTER COLUMN: one new version of the log that carries
# the table's metadata with that one field changed. No data file is added, removed or rewritten, so the cost does not grow with the table. Older versions keep the old flag
# (time travel works), and the partitions, properties, CHECK constraints, change data feed and column mapping come through as they were.

class CommitConflict(EngineError):
    """Another writer committed to the table while this change was being made. Nothing was changed, and running the change again is safe."""


_CHECK_PREFIX = "delta.constraints."
# The Columns tab used to require a value with a CHECK named `<column>_not_null` whose condition is `<column> IS NOT NULL`, because the flag could not be set.
_EMULATED_NOT_NULL = re.compile(r"^\s*\(?\s*[`\"]?([A-Za-z_][A-Za-z0-9_]*)[`\"]?\s+is\s+not\s+null\s*\)?\s*$", re.I)
_NEEDS_COMMIT_TIMESTAMP = "inCommitTimestamp"  # a table with this feature needs a timestamp inside every commit, which the NOT NULL commit does not write


def emulated_not_null_checks(configuration: dict[str, str] | None) -> dict[str, str]:
    """{lower-cased column: constraint name} of the CHECK constraints the old Columns tab added to require a value in a column."""
    out: dict[str, str] = {}
    for key, expression in (configuration or {}).items():
        if not key.lower().startswith(_CHECK_PREFIX):
            continue
        name = key[len(_CHECK_PREFIX):]
        m = _EMULATED_NOT_NULL.match(expression)
        if m and name.lower() == f"{m.group(1).lower()}_not_null":
            out[m.group(1).lower()] = name
    return out


def nullable_columns(catalog: str, schema: str, name: str, engine: str = "duckdb") -> dict[str, bool]:
    """{column: allows nulls} from the Delta schema. DuckDB's view over a table reports every column as nullable, so whoever lists the columns asks the table's log."""
    with using(engine):
        dt = open_table(catalog, schema, name, "none")
    return {f.name: f.nullable for f in dt.schema().fields}


def _find_column(dt: DeltaTable, fqn: str, column: str) -> Any:
    found = next((f for f in dt.schema().fields if f.name.lower() == column.lower()), None)
    if found is None:
        raise EngineError(f"column {column} does not exist on {fqn} (UNRESOLVED_COLUMN)")
    return found


def _null_count(path: str, version: int, column: str) -> int:
    """Rows of the table at `version` with no value in `column`, counted by DuckDB's reader so column mapping, deletion vectors and partitions read as they do for a query."""
    ensure_extension()
    return int(_sql(f"select count(*) from delta_scan({_lit(path)}, version = {version}) where {_q(column)} is null", 1).rows[0][0])


def _put_commit(path: str, version: int, actions: list[dict]) -> Path:
    """Write `<version>.json` of the table's log unless a writer already took that version (FileExistsError). The text goes to a hidden file first and is hard-linked into place,
    the exclusive create delta-rs uses on a local disk, so a reader never meets a half-written commit and two writers never share a version."""
    log_dir = Path(path) / "_delta_log"
    final = log_dir / f"{version:020d}.json"
    tmp = log_dir / f".{final.name}.{uuid.uuid4().hex}.tmp"
    data = ("\n".join(json.dumps(a, separators=(",", ":")) for a in actions) + "\n").encode()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, final)
    finally:
        tmp.unlink(missing_ok=True)
    dir_fd = os.open(log_dir, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
    return final


def _protocol_for_not_null(proto: Any) -> dict | None:
    """The protocol action a table needs before it can carry a NOT NULL column (writer version 2, or the `invariants` writer feature on a table with a feature list), or None."""
    reader, writer = proto.min_reader_version, proto.min_writer_version
    if writer < 2:
        return {"minReaderVersion": reader, "minWriterVersion": 2}
    if writer >= 7 and "invariants" not in (proto.writer_features or []):
        out: dict[str, Any] = {"minReaderVersion": reader, "minWriterVersion": writer, "writerFeatures": [*(proto.writer_features or []), "invariants"]}
        if proto.reader_features is not None:
            out["readerFeatures"] = list(proto.reader_features)
        return out
    return None


def _commit_not_null(dt: DeltaTable, path: str, fqn: str, column: str, drop_checks: list[str]) -> int:
    """Commit the next version of `dt` with `column` not nullable and the CHECK constraints named in `drop_checks` removed; returns the new version."""
    proto, meta = dt.protocol(), dt.metadata()
    if _NEEDS_COMMIT_TIMESTAMP in (proto.writer_features or []):
        raise EngineError(f"{fqn} keeps a timestamp in every commit (the inCommitTimestamp feature), which this change does not write")
    version = dt.version()
    schema = json.loads(dt.schema().to_json())
    field = next(f for f in schema["fields"] if f["name"] == column)
    field["nullable"] = False
    dropped = {f"{_CHECK_PREFIX}{c}".lower() for c in drop_checks}
    metadata: dict[str, Any] = {"id": meta.id, "format": {"provider": "parquet", "options": {}}, "schemaString": json.dumps(schema, separators=(",", ":")),
                                "partitionColumns": list(meta.partition_columns),
                                "configuration": {k: v for k, v in (meta.configuration or {}).items() if k.lower() not in dropped}}
    for key, value in (("name", meta.name), ("description", meta.description), ("createdTime", meta.created_time)):
        if value is not None:
            metadata[key] = value
    parameters = {"column": json.dumps(field, separators=(",", ":"))}
    if drop_checks:
        parameters["droppedConstraints"] = json.dumps(sorted(drop_checks))
    info: dict[str, Any] = {"timestamp": int(datetime.now(timezone.utc).timestamp() * 1000), "operation": "CHANGE COLUMN", "operationParameters": parameters,
                            "readVersion": version, "isolationLevel": "Serializable", "isBlindAppend": False, "operationMetrics": {},
                            "engineInfo": f"Lakehouse-Studio delta-rs:py-{deltalake.__version__}", "txnId": str(uuid.uuid4())}
    if _actor.get():
        info["userName"] = _actor.get()
    actions: list[dict] = [{"commitInfo": info}]
    upgrade = _protocol_for_not_null(proto)
    if upgrade:
        actions.append({"protocol": upgrade})
    actions.append({"metaData": metadata})
    try:
        final = _put_commit(path, version + 1, actions)
    except FileExistsError as e:
        raise CommitConflict(f"{fqn} was changed by another writer while this change was being made. Nothing was changed; run it again.") from e
    problem = None
    try:  # a commit that cannot be read back must not stay as the table's latest version
        if next(f for f in DeltaTable(path, version=version + 1).schema().fields if f.name == column).nullable:
            problem = f"{column} is still nullable"
    except Exception as e:  # noqa: BLE001 - delta-rs raises plain exceptions for an unreadable log
        problem = str(e)
    if problem:
        if not (final.parent / f"{version + 2:020d}.json").exists():
            final.unlink(missing_ok=True)
        raise EngineError(f"the new version of {fqn} could not be read back ({problem}), so it was not kept")
    return version + 1


def set_not_null(catalog: str, schema: str, name: str, column: str) -> dict:
    """ALTER TABLE ALTER COLUMN ... SET NOT NULL, as Databricks does it: every row already in the table is checked first (a refusal says how many rows have no value, never which),
    then the column's field is marked not nullable in one new table version. A column that is already NOT NULL changes nothing. A `<column>_not_null` CHECK from the old Columns tab
    is dropped in the same commit, since the flag now does its job."""
    dt = open_table(catalog, schema, name, "manage")
    return _set_not_null(dt, table_row(catalog, schema, name, "none")["path"], f"{catalog}.{schema}.{name}", column)


def _set_not_null(dt: DeltaTable, path: str, fqn: str, column: str) -> dict:
    field = _find_column(dt, fqn, column)
    if not field.nullable:
        return {"version": dt.version()}
    nulls = _null_count(path, dt.version(), field.name)
    if nulls:
        raise EngineError(f"{nulls} row(s) in {fqn} violate the new NOT NULL constraint on {field.name} (DELTA_NEW_NOT_NULL_VIOLATION). The change was not made.")
    emulated = emulated_not_null_checks(dt.metadata().configuration).get(field.name.lower())
    return {"version": _commit_not_null(dt, path, fqn, field.name, [emulated] if emulated else [])}


def drop_not_null(catalog: str, schema: str, name: str, column: str) -> dict:
    """ALTER TABLE ALTER COLUMN ... DROP NOT NULL: the field allows nulls again, as one new version. A column that already allows them changes nothing. A `<column>_not_null` CHECK
    from the old Columns tab is dropped as well, or the column would still refuse a null."""
    dt = open_table(catalog, schema, name, "manage")
    path = table_row(catalog, schema, name, "none")["path"]
    field = _find_column(dt, f"{catalog}.{schema}.{name}", column)
    emulated = emulated_not_null_checks(dt.metadata().configuration).get(field.name.lower())
    try:
        if emulated:
            dt.alter.drop_constraint(emulated, raise_if_not_exists=False, commit_properties=_commit())
            dt = DeltaTable(path)
        if not field.nullable:
            dt.alter.drop_column_not_null(field.name, commit_properties=_commit())
    except Exception as e:  # noqa: BLE001
        raise EngineError(f"cannot drop NOT NULL: {e}") from e
    return {"version": DeltaTable(path).version()}


def convert_emulated_not_null(dt: DeltaTable, path: str, fqn: str) -> list[str]:
    """Turn each `<column>_not_null` CHECK of the table into the column's real NOT NULL: the flag is set and the CHECK dropped in one commit (the flag is already set: the CHECK is
    just dropped). A column that holds a null in some version of the data (a RESTORE can bring old rows back) keeps its CHECK, which still refuses new nulls. Returns the columns converted."""
    converted: list[str] = []
    for column, check in emulated_not_null_checks(dt.metadata().configuration).items():
        field = next((f for f in dt.schema().fields if f.name.lower() == column), None)
        if field is None:
            continue
        try:
            if field.nullable:
                _set_not_null(dt, path, fqn, field.name)
            else:
                dt.alter.drop_constraint(check, raise_if_not_exists=False, commit_properties=_commit())
        except EngineError as e:
            log.warning("kept the CHECK %s on %s: %s", check, fqn, e)
            continue
        dt = DeltaTable(path)
        converted.append(field.name)
    return converted


def migrate_emulated_not_null() -> None:
    """Startup: convert the `<column>_not_null` CHECKs of every registered Delta table (see `convert_emulated_not_null`). Idempotent: a table with none is only read."""
    for row in registry.all_tables():
        fqn = f"{row['catalog']}.{row['schema']}.{row['name']}"
        try:
            dt = DeltaTable(row["path"])
            if emulated_not_null_checks(dt.metadata().configuration):
                with acting_as("system"):
                    done = convert_emulated_not_null(dt, row["path"], fqn)
                if done:
                    log.info("%s: the CHECK that required a value is now NOT NULL on %s", fqn, ", ".join(done))
        except Exception as e:  # noqa: BLE001 - a table that cannot be opened or converted must not stop the others, or the start of the app
            log.warning("could not look for NOT NULL CHECKs on %s: %s", fqn, e)


_CONSTRAINT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def add_constraint(catalog: str, schema: str, name: str, constraint: str, expression: str) -> dict:
    """ALTER TABLE ADD CONSTRAINT name CHECK (expression): every row of the table must satisfy it now, and every later write must (a violation fails the write)."""
    if not _CONSTRAINT_NAME.match(constraint):
        raise EngineError("a constraint name uses letters, digits and underscores and cannot start with a digit")
    if not expression.strip():
        raise EngineError("the CHECK needs a condition, for example id > 0")
    dt = open_table(catalog, schema, name, "manage")
    if f"delta.constraints.{constraint.lower()}" in {k.lower() for k in (dt.metadata().configuration or {})}:
        raise EngineError(f"constraint {constraint} already exists on {catalog}.{schema}.{name} (DELTA_CONSTRAINT_ALREADY_EXISTS)")
    try:
        dt.alter.add_constraint({constraint: expression.strip()}, commit_properties=_commit())
    except Exception as e:  # noqa: BLE001
        text = _constraint_message(e, rows_preview=False)  # these rows are the table's own: a MANAGE holder without SELECT must not read them from the error
        raise EngineError(f"cannot add constraint {constraint}: " + (text.replace("The change was not made.", "Existing rows violate it.") if text else str(e))) from e
    return {"version": DeltaTable(table_row(catalog, schema, name, "none")["path"]).version()}


def drop_constraint(catalog: str, schema: str, name: str, constraint: str, if_exists: bool = False) -> dict:
    dt = open_table(catalog, schema, name, "manage")
    if f"delta.constraints.{constraint.lower()}" not in {k.lower() for k in (dt.metadata().configuration or {})}:
        if if_exists:
            return {"version": dt.version()}
        raise EngineError(f"constraint {constraint} does not exist on {catalog}.{schema}.{name} (DELTA_CONSTRAINT_DOES_NOT_EXIST)")
    try:
        dt.alter.drop_constraint(constraint, raise_if_not_exists=False, commit_properties=_commit())
    except Exception as e:  # noqa: BLE001
        raise EngineError(f"cannot drop constraint {constraint}: {e}") from e
    return {"version": DeltaTable(table_row(catalog, schema, name, "none")["path"]).version()}


def _policy_columns(fqn: str) -> set[str]:
    """Lower-cased columns a row filter predicate or a column mask of the table names."""
    from app.stores import policies

    words = {m.lower() for f in policies.list_row_filters(fqn) for m in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", f["predicate"])}
    return words | {m["column"].lower() for m in policies.list_column_masks(fqn) if m.get("column")}


_DELTA_ARROW = {"byte": pa.int8(), "short": pa.int16(), "integer": pa.int32(), "long": pa.int64(), "float": pa.float32(), "double": pa.float64(), "date": pa.date32(),
                "timestamp_ntz": pa.timestamp("us")}
_INT_LADDER = ["byte", "short", "integer", "long"]


def _widened_type(old: pa.DataType, new_name: str) -> pa.DataType:
    """The Arrow type of a legal widening of `old` to the Delta/SQL type `new_name` (Databricks type widening: byte to short to int to long, float to double, byte, short or int
    to double, a decimal to one with more integer digits and at least the same scale, date to timestamp_ntz), or EngineError naming what is allowed."""
    target = delta_type(new_name)
    if target.startswith("decimal("):
        p, s = (int(x) for x in target[8:-1].split(","))
        new = pa.decimal128(p, s)
    else:
        new = _DELTA_ARROW.get(target)
    ladder = {pa.int8(): 0, pa.int16(): 1, pa.int32(): 2, pa.int64(): 3}
    ok = False
    if new is None:
        ok = False
    elif old == new:
        raise EngineError(f"the column already has the type {target}")
    elif old in ladder and new in ladder:
        ok = ladder[new] > ladder[old]
    elif old == pa.float32():
        ok = new == pa.float64()
    elif old in (pa.int8(), pa.int16(), pa.int32()):
        ok = new == pa.float64() or (pa.types.is_decimal(new) and new.precision - new.scale >= 10)
    elif old == pa.int64():
        ok = pa.types.is_decimal(new) and new.precision - new.scale >= 20
    elif pa.types.is_decimal(old):
        ok = pa.types.is_decimal(new) and new.scale >= old.scale and new.precision - new.scale >= old.precision - old.scale
    elif old == pa.date32():
        ok = new == pa.timestamp("us")
    if not ok:
        raise EngineError(f"a {old} column cannot be changed to {target}. A type can only get wider: byte to short to int to bigint, float to double, byte, short or int to double or a "
                          "large enough decimal, a decimal to one with more integer digits and the same or more decimals, date to timestamp_ntz")
    return new


def change_columns(catalog: str, schema: str, name: str, rename: dict[str, str] | None = None, drop: list[str] | None = None, retype: dict[str, str] | None = None) -> dict:
    """ALTER TABLE RENAME COLUMN, DROP COLUMN and ALTER COLUMN ... TYPE (widening only, `retype` maps a column to the new type). Delta does this in the log through column
    mapping and the type widening feature; delta-rs has neither, so the table is rewritten as one new version with the new schema (older versions keep theirs and still read
    by VERSION AS OF). The rewrite reads the table's files, so a table with a policy that applies to the caller is refused (`write_access.read_table_exactly`), and a column
    a row filter or mask names, a partition column (for a drop or a type change) or a CHECK constraint column (for a rename or drop) cannot change."""
    rename, drop, retype = {k.lower(): v for k, v in (rename or {}).items()}, [d.lower() for d in (drop or [])], {k.lower(): v for k, v in (retype or {}).items()}
    dt = open_table(catalog, schema, name, "manage")
    cols = {f.name.lower(): f.name for f in dt.schema().fields}
    for c in [*rename, *drop, *retype]:
        if c not in cols:
            raise EngineError(f"column {c} does not exist on {catalog}.{schema}.{name} (UNRESOLVED_COLUMN)")
    if set(retype) & set(drop):
        raise EngineError(f"column {cols[next(iter(set(retype) & set(drop)))]} cannot be dropped and changed in one step")
    meta = dt.metadata()
    fqn = f"{catalog}.{schema}.{name}".lower()
    used = _policy_columns(fqn)
    in_checks = {w.lower() for k, v in (meta.configuration or {}).items() if k.startswith("delta.constraints.") for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", v)}
    parts = {p.lower() for p in meta.partition_columns}
    for c in [*rename, *drop, *retype]:
        if c in used:
            raise EngineError(f"column {cols[c]} is used by a row filter or column mask of {fqn}; remove the policy first")
        if c in in_checks and c not in retype:
            raise EngineError(f"column {cols[c]} is used by a CHECK constraint of {fqn}; drop the constraint first")
        if c in parts and (c in drop or c in retype):
            raise EngineError(f"column {cols[c]} is a partition column and cannot be {'dropped' if c in drop else 'changed to another type'}")
    if drop and len(drop) >= len(cols):
        raise EngineError("a table needs at least one column; you cannot drop every column")
    for new in rename.values():
        _valid_name(new, "column")
    remaining = [c for c in cols if c not in drop]
    names = {c: rename.get(c, cols[c]) for c in remaining}
    clash = [n for n in names.values() if list(map(str.lower, names.values())).count(n.lower()) > 1]
    if clash:
        raise EngineError(f"column {clash[0]} already exists")
    from app.governance import write_access
    write_access.read_table_exactly(catalog, schema, name, "Changing a column")
    path = table_row(catalog, schema, name, "manage")["path"]
    target = pa.schema(dt.schema().to_arrow())
    new_types = {c: _widened_type(target.field(cols[c]).type, retype[c]) if c in retype else target.field(cols[c]).type for c in remaining}
    out_fields = [pa.field(names[c], new_types[c], nullable=target.field(cols[c]).nullable) for c in remaining]
    out_schema = pa.schema(out_fields)
    source = dt.to_pyarrow_dataset().scanner(columns=[cols[c] for c in remaining])

    def batches() -> Iterator[pa.RecordBatch]:
        for b in source.to_batches():
            yield pa.RecordBatch.from_arrays([col if col.type == f.type else col.cast(f.type) for col, f in zip(b.columns, out_schema)], schema=out_schema)

    try:
        write_deltalake(path, pa.RecordBatchReader.from_batches(out_schema, batches()), mode="overwrite", schema_mode="overwrite",
                        partition_by=[names[p] for p in meta.partition_columns if p.lower() in names] or None, name=meta.name, description=meta.description,
                        configuration=dict(meta.configuration or {}), commit_properties=_commit())
    except Exception as e:  # noqa: BLE001
        raise EngineError(f"cannot change the columns: {e}") from e
    republish(catalog, schema, name)
    return {"version": DeltaTable(path).version()}


# ---------- reads ----------

def history(catalog: str, schema: str, name: str, limit: int | None = None) -> list[dict]:
    dt = open_table(catalog, schema, name)
    out = []
    for h in dt.history(limit):
        out.append({
            "version": h.get("version"), "timestamp": _iso(h.get("timestamp")), "operation": h.get("operation") or "",
            "user": h.get("userName") or h.get("user_name") or "", "read_version": h.get("readVersion"),
            "parameters": jsonable(h.get("operationParameters") or {}), "metrics": jsonable(h.get("operationMetrics") or {}),
            "engine_info": h.get("engineInfo") or h.get("clientVersion") or "", "blind_append": h.get("isBlindAppend"),
        })
    return sorted(out, key=lambda r: -(r["version"] if r["version"] is not None else -1))


def _feed_since(dt: DeltaTable) -> int | None:
    """The first version whose change feed can be read: the commit that turned the feed on (0 when it was on from creation), None while it is off."""
    if str((dt.metadata().configuration or {}).get("delta.enableChangeDataFeed", "false")).lower() != "true":
        return None
    since = 0
    for h in sorted(dt.history(), key=lambda h: h.get("version") or 0):
        raw = (h.get("operationParameters") or {}).get("properties")
        try:
            props = json.loads(raw) if isinstance(raw, str) else raw or {}
        except ValueError:
            continue
        if str(props.get("delta.enableChangeDataFeed", "")).lower() == "true":
            since = h.get("version") or 0
    return since


def details(catalog: str, schema: str, name: str) -> dict:
    row = table_row(catalog, schema, name)
    dt = open_table(catalog, schema, name)
    meta, proto = dt.metadata(), dt.protocol()
    adds = pa.table(dt.get_add_actions(flatten=True))
    sizes = adds.column("size_bytes").to_pylist() if adds.num_rows else []
    records = adds.column("num_records").to_pylist() if adds.num_rows and "num_records" in adds.column_names else []
    path = Path(row["path"])
    total_dir = sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.exists() else 0
    return {
        "id": meta.id, "name": meta.name, "description": meta.description, "location": row["path"], "version": dt.version(),
        "created": _iso(meta.created_time), "partition_columns": list(meta.partition_columns),
        "properties": dict(meta.configuration or {}),
        "protocol": {"min_reader_version": proto.min_reader_version, "min_writer_version": proto.min_writer_version,
                     "reader_features": list(proto.reader_features or []), "writer_features": list(proto.writer_features or [])},
        "num_files": len(sizes), "size_bytes": sum(sizes), "total_size_on_disk": total_dir,
        "num_records": sum(r or 0 for r in records) if records and all(r is not None for r in records) else None,
        "avg_file_size": round(sum(sizes) / len(sizes)) if sizes else 0,
        "change_data_feed": str(meta.configuration.get("delta.enableChangeDataFeed", "false")).lower() == "true" if meta.configuration else False,
        "change_data_feed_since": _feed_since(dt),
        "source": row["source"], "registered_at": row["created_at"],
    }


def sample(catalog: str, schema: str, name: str, limit: int, version: int | None, timestamp: str | None) -> dict:
    """Rows of the table at a version, read by table name so data policies and time travel apply like any query."""
    dt = open_table(catalog, schema, name)
    target = resolve_target(dt, version, timestamp)
    limit = max(1, min(limit, _MAX_ROWS))
    at = "" if target is None else f" VERSION AS OF {target}"
    r = get_engine("uc" if _backend.get() == "uc" else "duckdb").execute(f"select * from {_q(catalog, schema, name)}{at} limit {limit}", limit)
    return {"version": dt.version() if target is None else target, "latest_version": dt.version(), "limit": limit,
            "columns": [{"name": c, "type": ""} for c in r.columns], "rows": [[jsonable(v) for v in x] for x in r.rows]}


def _change_bounds(dt: DeltaTable, start: int | str, end: int | str | None) -> tuple[int, int | None]:
    """table_changes bounds as versions. A timestamp start is the first commit at or after it, a timestamp end the last commit at or before it (Databricks)."""
    history = dt.history()
    if isinstance(start, str):
        wanted = parse_timestamp(start).timestamp() * 1000
        after = [h["version"] for h in history if h["timestamp"] >= wanted]
        if not after:
            raise EngineError(f"the start timestamp {start} is after the latest commit of the table (DELTA_TIMESTAMP_GREATER_THAN_COMMIT)")
        start = min(after)
    if isinstance(end, str):
        end = version_at(history, parse_timestamp(end))
    if start > dt.version():
        raise EngineError(f"the start version {start} is after the latest version {dt.version()} of the table (DELTA_START_VERSION_AFTER_LATEST)")
    if end is not None and end < start:
        raise EngineError(f"the end version {end} is before the start version {start} (DELTA_INVALID_CDC_RANGE)")
    return start, end


def _read_feed(path: str, dt: DeltaTable, start: int, end: int | None) -> pa.Table:
    """The change feed between two versions as one Arrow table. delta-rs checks every row against the schema of the version it loaded, so a feed that spans a SET NOT NULL fails
    when an older row holds the null the schema now forbids. That feed is read in pieces, each loaded at the last version of its piece (the schema its rows were written
    under, plus any column added inside it): the pieces end at the commits that changed a column (CHANGE COLUMN), which is where SET NOT NULL tightens the schema."""
    try:
        return pa.table(dt.load_cdf(starting_version=start, ending_version=end).read_all())
    except Exception as e:  # noqa: BLE001 - delta-rs raises plain exceptions
        if "non-nullable but contains null" not in str(e):
            raise
    last = dt.version() if end is None else end
    cuts = sorted(h["version"] for h in dt.history() if h.get("operation") == "CHANGE COLUMN" and start < h["version"] <= last)
    bounds = [start, *cuts, last + 1]
    pieces = [pa.table(DeltaTable(path, version=b - 1).load_cdf(starting_version=a, ending_version=b - 1).read_all()) for a, b in zip(bounds, bounds[1:])]
    return pa.concat_tables(pieces, promote_options="permissive")


def changes_table(catalog: str, schema: str, name: str, start: int | str, end: int | str | None) -> pa.Table:
    """The change data feed between two versions or timestamps (both included) as an Arrow table with _change_type, _commit_version and _commit_timestamp, oldest commit first."""
    dt = open_table(catalog, schema, name)
    start, end = _change_bounds(dt, start, end)
    try:
        tbl = _read_feed(table_row(catalog, schema, name, "none")["path"], dt, start, end)
    except Exception as e:  # noqa: BLE001
        text = str(e)
        hint = " Turn on the change data feed, then make changes; versions before it was enabled have none." if "change data" in text.lower() else ""
        raise EngineError(f"cannot read the change feed: {text}.{hint}") from e
    if "_commit_version" not in tbl.column_names:
        return tbl
    # delta-rs hands text back as string_view, which Arrow cannot reorder; plain strings can
    plain = pa.schema([f.with_type(pa.string()) if f.type == pa.string_view() else f.with_type(pa.binary()) if f.type == pa.binary_view() else f for f in tbl.schema])
    return tbl.cast(plain).sort_by([("_commit_version", "ascending")])


def changes(catalog: str, schema: str, name: str, start: int, end: int | None, limit: int = _MAX_ROWS) -> dict:
    tbl = changes_table(catalog, schema, name, start, end)
    total = tbl.num_rows
    tbl = tbl.slice(0, limit)
    cols = tbl.column_names
    return {"total": total, "columns": cols, "rows": [[jsonable(tbl.column(c)[i].as_py()) for c in cols] for i in range(tbl.num_rows)]}


# ---------- convert and drop ----------

def convert(catalog: str, schema: str, name: str, target: str | None = None) -> dict:
    """Write a DuckDB table (for example one built by dbt) as a Delta table.

    With no `target`, or the same name, the table is replaced by a Delta table of the same name in one transaction;
    dbt will rebuild it as a plain table on its next run. Otherwise a Delta copy named `target` is created.
    """
    target = _valid_name(target or name, "table")
    from app.governance import write_access
    if target == name:  # in place: the table is rebuilt from the rows as read, so a row filter or mask that applies to the caller would be written into it
        write_access.read_table_exactly(catalog, schema, name, "Converting in place")
        write_access.manage_table(catalog, schema, name)
    else:
        write_access.read_table(catalog, schema, name)  # a copy: CREATE TABLE on the schema is checked where the copy is created
    if is_delta(catalog, schema, name) and target == name:
        raise EngineError(f"{catalog}.{schema}.{name} is already a Delta table")
    kind = _sql(f"select table_type from information_schema.tables where table_catalog = {_lit(catalog)} and table_schema = {_lit(schema)} and table_name = {_lit(name)}", 1).rows
    if not kind:
        raise LookupError(f"{catalog}.{schema}.{name} does not exist")
    if kind[0][0] != "BASE TABLE":
        raise EngineError(f"{catalog}.{schema}.{name} is a {kind[0][0].lower()}; only tables can be converted")
    source = f"select * from {_q(catalog, schema, name)}"
    if target != name:
        return {**create_from_query(catalog, schema, target, source, source="convert"), "replaced": False}
    path = managed_path(catalog, schema, name)
    if path.exists():
        shutil.rmtree(path)
    try:
        with duck_reader(source) as reader:
            write_deltalake(str(path), reader, mode="error", name=name, commit_properties=_commit())
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(path, ignore_errors=True)
        raise EngineError(f"could not write the Delta table: {e}") from e
    ensure_extension()
    try:
        _sql(f"begin; drop table {_q(catalog, schema, name)}; create view {_q(catalog, schema, name)} as select * from delta_scan({_lit(str(path))}); commit")
    except EngineError:
        shutil.rmtree(path, ignore_errors=True)
        raise
    registry.add(catalog, schema, name, str(path), "convert")
    return {"fqn": f"{catalog}.{schema}.{name}", "path": str(path), "version": DeltaTable(str(path)).version(), "replaced": True}


def drop(catalog: str, schema: str, name: str) -> None:
    row = table_row(catalog, schema, name, "manage")
    _sql(f"drop view if exists {_q(catalog, schema, name)}")
    registry.remove(catalog, schema, name)
    path = Path(row["path"])
    if path.exists() and managed_root() in path.parents:
        shutil.rmtree(path, ignore_errors=True)


def rename(catalog: str, schema: str, name: str, new_name: str) -> None:
    table_row(catalog, schema, name, "manage")
    _sql(f"alter view {_q(catalog, schema, name)} rename to {_q(_valid_name(new_name, 'table'))}")
    registry.rename(catalog, schema, name, new_name)


# ---------- catalog integration ----------

def mark_tables(inventory: dict[str, dict[str, list[dict]]]) -> None:
    """Tell the catalog that registered Delta views are tables (in place), and forget entries whose view is gone."""
    for row in registry.all_tables():
        items = inventory.get(row["catalog"], {}).get(row["schema"])
        match = next((t for t in items if t["name"] == row["name"]), None) if items is not None else None
        if match is None or match["type"] != "VIEW":
            # the inventory may be the caller's filtered view of the catalog: forget an entry only when the system itself finds no such view
            gone = not _sql(f"select 1 from information_schema.tables where table_catalog = {_lit(row['catalog'])} and table_schema = {_lit(row['schema'])} "
                            f"and table_name = {_lit(row['name'])} and table_type = 'VIEW'", 1).rows
            if gone and (match is not None or row["catalog"] in inventory):
                registry.remove(row["catalog"], row["schema"], row["name"])
            continue
        match["type"] = "TABLE"
        match["format"] = "delta"


# ---------- SQL editor statements ----------

_MAYBE_DELTA = re.compile(r"\busing\s+delta\b|\bclone\b|\binsert\s+(?:into|overwrite)\b|\bdelete\s+from\b|\bupdate\b|\bdrop\s+table\b|\bmerge\s+into\b|\balter\s+table\b"
                          r"|\b(?:describe|desc|show|optimize|vacuum|restore)\b|\btable_changes\s*\(", re.I)
_DML_START = re.compile(r"^\s*(insert\s+(?:into|overwrite)|delete\s+from|update|drop\s+table)\b", re.I)


def intercept(statement: str, row_limit: int) -> QueryResult | None:
    """Run Delta-only statements: CREATE TABLE ... USING DELTA (columns, AS, CLONE), INSERT INTO, UPDATE, DELETE, DROP TABLE, MERGE INTO, ALTER TABLE, OPTIMIZE, VACUUM, RESTORE,
    DESCRIBE (HISTORY, DETAIL, TABLE), SHOW TBLPROPERTIES and SHOW CREATE TABLE on a Delta table, and `table_changes(...)` (the Databricks forms are in `lake/delta_sql.py`).

    Returns None when the statement is not one, so the engine executes it normally.
    """
    if not _MAYBE_DELTA.search(statement):
        return None
    import sqlglot
    from sqlglot import exp

    try:
        parsed = [s for s in sqlglot.parse(statement, read="duckdb") if s is not None]
    except sqlglot.errors.SqlglotError:
        parsed = []
    if len(parsed) > 1 or (parsed and not isinstance(parsed[0], (exp.Insert, exp.Update, exp.Delete, exp.Drop))):
        # multi statement text, or CTAS (not understood by sqlglot's duckdb dialect): split on top level semicolons
        raw = split_statements(statement)
    else:
        raw = [statement]
    schema = "main"
    result: QueryResult | None = None
    handled = False
    use: list[str] = []  # USE statements seen so far; each engine call starts from a fresh session
    pending: list[str] = []  # engine statements before the first Delta statement, run only once one is found

    def run_plain(text: str) -> QueryResult:
        return get_engine("duckdb").execute("; ".join([*use, text.strip().rstrip(";")]), row_limit)

    for text in raw:
        head = text.strip().lower()
        if head.startswith("use "):
            m = re.match(r"use\s+(?:\"([^\"]+)\"|(\w+))", head, re.I)
            schema = (m.group(1) or m.group(2)) if m else schema
            use.append(text.strip().rstrip(";"))
            continue
        delta_stmt = _delta_statement(text, schema, row_limit)
        if delta_stmt is None:
            if handled:
                result = run_plain(text)
            else:
                pending.append(text)
            continue
        if not handled:
            handled = True
            for p in pending:
                result = run_plain(p)
        result = delta_stmt()
    return result if handled else None


def _delta_statement(text: str, schema: str, row_limit: int):
    """A callable that runs `text` against the lake, or None when it is not a statement on a Delta table."""
    import sqlglot
    from sqlglot import exp

    from app.lake import delta_sql

    if re.search(r"\btable_changes\s*\(", text, re.I):
        return lambda: delta_sql.table_changes(text, schema, row_limit)
    special = delta_sql.statement(text, schema)
    if special is not None:
        return special
    if not _DML_START.match(text):
        return None
    try:
        st = sqlglot.parse_one(text, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return None
    if isinstance(st, exp.Drop):
        return _drop_statement(st, schema)
    tbl = st.this if isinstance(st, (exp.Delete, exp.Update)) or not isinstance(st.this, exp.Schema) else st.this.this
    if not isinstance(tbl, exp.Table):
        return None
    row = _registered(tbl, schema)
    if row is None:
        return None
    c, s = row["catalog"], row["schema"]
    n = tbl.name

    def run() -> QueryResult:
        if isinstance(st, exp.Insert):
            source = st.expression
            if source is None:
                raise EngineError("INSERT INTO a Delta table needs a SELECT or VALUES source")
            names = [col.name for col in st.this.expressions] if isinstance(st.this, exp.Schema) else None
            positional = names or [f.name for f in open_table(c, s, n).schema().fields]
            out = write(c, s, n, f"select * from ({source.sql('duckdb')}) as q", mode="overwrite" if st.args.get("overwrite") else "append", positional_names=positional)
            return QueryResult(["num_inserted_rows"], [[out["metrics"].get("num_added_rows", 0)]], False)
        if isinstance(st, exp.Delete):
            where = st.args.get("where")
            out = delete_where(c, s, n, where.this.sql("duckdb") if where else None)
            return QueryResult(["num_affected_rows"], [[out.get("num_deleted_rows", 0)]], False)
        assigns = {}
        for e in st.args.get("expressions") or []:
            assigns[e.this.name if isinstance(e.this, exp.Column) else e.this.sql("duckdb")] = e.expression.sql("duckdb")
        where = st.args.get("where")
        out = update_where(c, s, n, assigns, where.this.sql("duckdb") if where else None)
        return QueryResult(["num_affected_rows"], [[out.get("num_updated_rows", 0)]], False)
    return run


def _registered(tbl, schema: str) -> dict | None:
    """The registered Delta table a table reference in SQL points at, or None."""
    c, s = tbl.catalog or None, tbl.db or schema
    return registry.get(c, s, tbl.name) if c else next(iter(registry.find_by_schema(s, tbl.name)), None)


def _drop_statement(st, schema: str):
    """DROP TABLE where every named table is a Delta table: remove the view, the registry entry and the managed files."""
    from sqlglot import exp

    if str(st.args.get("kind") or "").upper() != "TABLE":
        return None
    rows = [_registered(t, schema) for t in st.args.get("tables") or [] if isinstance(t, exp.Table)]
    if not rows or not all(rows):
        return None

    def run() -> QueryResult:
        for row in rows:
            drop(row["catalog"], row["schema"], row["name"])
        return QueryResult(["Success"], [[True]], False)
    return run


def split_statements(sql: str) -> list[str]:
    parts, buf, i, quote = [], [], 0, ""
    while i < len(sql):
        ch = sql[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                if i + 1 < len(sql) and sql[i + 1] == quote:
                    buf.append(sql[i + 1])
                    i += 1
                else:
                    quote = ""
        elif ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch == "-" and sql[i:i + 2] == "--":
            j = sql.find("\n", i)
            j = len(sql) if j < 0 else j
            buf.append(sql[i:j])
            i = j - 1
        elif ch == ";":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [p for p in parts if p.strip()]
