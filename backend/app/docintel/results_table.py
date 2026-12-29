# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The results table: one Delta table per project in the lakehouse that holds what Document Intelligence found, one row per processed run.

The table is an ordinary catalog table (`catalog.schema.table`, default `<default catalog>.docintel.<project name as a slug>`, or
`ProjectSettings.results_table`), so SQL, dashboards, dbt, Vyx and the governance policies see it like any other. It is created on the first write with the
fixed columns of `docintel.results-row/v1` (see `FIXED`) plus one typed column `f_<field>` and one `f_<field>_conf` for every top-level scalar field of the
schema that produced the row (a currency field also gets `f_<field>_currency`); a newer schema version that adds fields adds columns by Delta schema
evolution. JSON-valued columns hold the complete values, so nothing is lost when a field is not flattened (arrays, objects, a type that changed).

A re-run appends a new row (history is kept). `<table>_latest` is a view next to the table that keeps the newest row of every document:

    select * from <catalog>.<schema>.<table>_latest

Writes use the Delta writer (`app.lake.delta`) inside the workspace owner's context, because the table is shared state; the audit trail and the Delta commit
history carry the real user. Reads (`read_results`) run as the caller, so row filters and column masks apply.
"""
import functools
import json
import os
import re
import tempfile
import threading
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

import duckdb
import pyarrow as pa

from app.docintel import access
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import to_thread
from app.docintel.models import SCHEMA_VERSIONS, ExtractionSchema, ProjectSettings, RunRecord
from app.engines import EngineError, get_engine
from app.engines.base import quote_string
from app.governance import context as governance
from app.governance import write_access
from app.lake import delta
from app.paths import duckdb_file
from app.stores import catalog as catalog_store

ROW_SCHEMA = SCHEMA_VERSIONS["results_row"]
SCHEMA_NAME = "docintel"  # schema (database) of the default table
MAX_QUOTE_CHARS = 300
MAX_CITATIONS_PER_FIELD = 5
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_IN_CHUNK = 400  # document ids per statement

FIXED: list[tuple[str, str]] = [
    ("document_id", "VARCHAR"), ("project_id", "VARCHAR"), ("filename", "VARCHAR"), ("file_sha256", "VARCHAR"), ("parse_hash", "VARCHAR"), ("run_id", "VARCHAR"),
    ("schema_version", "VARCHAR"), ("processed_at", "TIMESTAMPTZ"), ("status", "VARCHAR"), ("label", "VARCHAR"), ("label_confidence", "DOUBLE"), ("labels", "VARCHAR"),
    ("scores", "VARCHAR"), ("fields", "VARCHAR"), ("field_confidence", "VARCHAR"), ("field_status", "VARCHAR"), ("citations", "VARCHAR"),
    ("decision_outcome", "VARCHAR"), ("decision_actions", "VARCHAR"), ("needs_review", "BOOLEAN"), ("overall_confidence", "DOUBLE"),
    ("schema_name", "VARCHAR"), ("schema_version_ref", "VARCHAR"), ("taxonomy_name", "VARCHAR"), ("taxonomy_version_ref", "VARCHAR"),
    ("policy_name", "VARCHAR"), ("policy_version_ref", "VARCHAR"), ("parser", "VARCHAR"), ("parser_version", "VARCHAR"), ("model", "VARCHAR"),
    ("prompt_template_version", "VARCHAR"), ("pages", "BIGINT"), ("tokens_in", "BIGINT"), ("tokens_out", "BIGINT"), ("duration_ms", "BIGINT"), ("error", "VARCHAR"),
]
_ARROW = {"VARCHAR": pa.string(), "DOUBLE": pa.float64(), "BIGINT": pa.int64(), "BOOLEAN": pa.bool_(), "DATE": pa.date32(), "TIMESTAMPTZ": pa.timestamp("us", tz="UTC")}
_FLAT_TYPES = {"string": "VARCHAR", "enum": "VARCHAR", "number": "DOUBLE", "currency": "DOUBLE", "integer": "BIGINT", "boolean": "BOOLEAN", "date": "DATE"}
_DESCRIPTION = ("Results of Document Intelligence project {project}: one row per processed run (row schema " + ROW_SCHEMA + "). Managed by Document Intelligence; do not write to it by hand. "
                "The view {latest} keeps the newest row of every document.")
_write_lock = threading.Lock()  # creating the table and appending to it are one step at a time inside this process


# ====================================================================== names

def parse_fqn(text: str) -> tuple[str, str, str]:
    """`catalog.schema.table` as its three parts. Each uses letters, digits and underscores and starts with a letter or underscore; anything else is `invalid_input`."""
    parts = (text or "").strip().split(".")
    if len(parts) != 3 or not all(_IDENT.match(p) for p in parts):
        raise DocIntelError("invalid_input", "Name the results table catalog.schema.table, using only letters, digits and underscores", details={"value": text})
    return parts[0], parts[1], parts[2]


def slug(name: str, fallback: str) -> str:
    """A project name as a table name: lower case ASCII words joined by underscores (`fallback` when nothing is left, for example a name in another script)."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    out = re.sub(r"[^a-z0-9]+", "_", text).strip("_")[:48].strip("_")
    if not out:
        return fallback
    return f"p_{out}" if out[0].isdigit() else out


@functools.lru_cache(maxsize=4)
def _catalog_of(db_file: str) -> str:
    # DuckDB names a database after its file, so an empty database with the same file name has the same catalog name. The warehouse itself is never asked: a dbt run holds
    # it exclusively, and the document functions that run inside that run look projects up (`table_fqn`), so asking would wait for the lock until it times out.
    with tempfile.TemporaryDirectory() as folder, duckdb.connect(os.path.join(folder, os.path.basename(db_file))) as c:
        return str(c.execute("select current_database()").fetchone()[0])  # type: ignore[index]


def default_catalog() -> str:
    """The catalog new tables go to when none is named: the warehouse database of this environment."""
    return _catalog_of(str(duckdb_file()))


def table_fqn(project: dict[str, Any], settings: ProjectSettings) -> str:
    """The project's results table: `ProjectSettings.results_table`, else `<default catalog>.docintel.<slug of the project name>`.
    A default name follows a project rename; pin `results_table` first when the old table must stay the target."""
    if settings.results_table:
        return ".".join(parse_fqn(settings.results_table))
    fqn = f"{default_catalog()}.{SCHEMA_NAME}.{slug(project['name'], project['id'])}"
    parse_fqn(fqn)
    return fqn


def latest_name(table: str) -> str:
    return f"{table}_latest"


def _q(*parts: str) -> str:
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


def _lit(text: str) -> str:
    return quote_string(text, "duckdb")  # the governed engine reads a backslash in a string as an escape (Databricks SQL)


# ====================================================================== columns

@dataclass(frozen=True)
class _Col:
    name: str
    type: str
    field: str
    role: str  # value | conf | currency


def _flat(schema: ExtractionSchema | None) -> list[_Col]:
    """The flattened columns of a schema in declaration order. Column names are lower case (Delta and DuckDB ignore case), so a later field that would
    collide with an earlier column keeps only its JSON value."""
    taken = {name.lower() for name, _ in FIXED}
    cols: list[_Col] = []
    for spec in schema.fields if schema else []:
        typ = _FLAT_TYPES.get(spec.type)
        if typ is None:
            continue
        base = f"f_{spec.name}".lower()
        wanted = [(base, typ, "value"), (f"{base}_conf", "DOUBLE", "conf")] + ([(f"{base}_currency", "VARCHAR", "currency")] if spec.type == "currency" else [])
        for name, t, role in wanted:
            if name not in taken:
                taken.add(name)
                cols.append(_Col(name, t, spec.name, role))
    return cols


def columns_for(schema_model: ExtractionSchema | None) -> list[tuple[str, str]]:
    """`(column, DuckDB type)` of the table for rows produced with `schema_model`: the fixed columns, then the flattened fields."""
    return [*FIXED, *((c.name, c.type) for c in _flat(schema_model))]


def _family(t: pa.DataType) -> str:
    if pa.types.is_string(t) or pa.types.is_large_string(t) or pa.types.is_string_view(t):
        return "string"
    if pa.types.is_floating(t) or pa.types.is_decimal(t):
        return "float"
    if pa.types.is_integer(t):
        return "int"
    if pa.types.is_boolean(t):
        return "bool"
    if pa.types.is_date(t):
        return "date"
    return "timestamp" if pa.types.is_timestamp(t) else str(t)


# ====================================================================== one row

def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str, sort_keys=True)


def _timestamp(text: str | None) -> datetime:
    if text:
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _citations(run: RunRecord) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, fr in (run.extraction.fields if run.extraction else {}).items():
        cites = [*fr.citations, *(c for item in (fr.items or []) for c in item.citations)]
        picked = [{"page": c.page, "bbox": c.bbox.model_dump() if c.bbox else None, "quote": c.quote[:MAX_QUOTE_CHARS]} for c in cites[:MAX_CITATIONS_PER_FIELD]]
        if picked:
            out[name] = picked
    return out


def _flat_value(col: _Col, value: Any, confidence: float | None) -> Any:
    if col.role == "conf":
        return confidence
    if value is None:
        return None
    try:
        if col.role == "currency":
            return str(value["currency"]) if isinstance(value, dict) and value.get("currency") else None
        if isinstance(value, dict):  # a currency value
            value = value.get("amount")
            if value is None:
                return None
        if col.type == "DOUBLE":
            return None if isinstance(value, bool) else float(value)
        if col.type == "BIGINT":
            return None if isinstance(value, bool) else int(value)
        if col.type == "BOOLEAN":
            return value if isinstance(value, bool) else {"true": True, "false": False}.get(str(value).strip().lower())
        if col.type == "DATE":
            return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
        return value if isinstance(value, str) else _json(value) if isinstance(value, (dict, list)) else str(value)
    except (TypeError, ValueError, OverflowError):
        return None  # the complete value stays in the `fields` JSON


def build_row(project: dict[str, Any], document: dict[str, Any], run: RunRecord, schema_model: ExtractionSchema | None) -> dict[str, Any]:
    """The row for one run, keyed by column name. A missing part (no classification, no extraction, no decision) leaves its columns null."""
    cls, ext, dec, ver = run.classification, run.extraction, run.decision, run.versions
    top = cls.labels[0] if cls and cls.labels and not cls.unknown else None
    fields = ext.fields if ext else {}
    row: dict[str, Any] = {
        "document_id": document["id"], "project_id": project["id"], "filename": document.get("filename"), "file_sha256": document.get("sha256") or None,
        "parse_hash": run.parse_hash, "run_id": run.id, "schema_version": ROW_SCHEMA, "processed_at": _timestamp(run.finished_at or run.created_at), "status": run.status,
        "label": top.label if top else None, "label_confidence": top.confidence if top else None,
        "labels": _json([{"label": x.label, "confidence": x.confidence} for x in cls.labels]) if cls else None, "scores": _json(cls.scores) if cls else None,
        "fields": _json(ext.values) if ext else None, "field_confidence": _json({n: f.confidence for n, f in fields.items()}) if ext else None,
        "field_status": _json({n: f.status for n, f in fields.items()}) if ext else None, "citations": _json(_citations(run)) if ext else None,
        "decision_outcome": dec.outcome if dec else None,
        "decision_actions": _json([{"type": a.action.type, "rule_id": a.rule_id, "reason": a.reason, "executed": a.executed, "error": a.error} for a in dec.actions]) if dec else None,
        "needs_review": run.status == "needs_review", "overall_confidence": ext.overall_confidence if ext else (top.confidence if top else None),
        "schema_name": ver.schema_ref.name if ver.schema_ref else None, "schema_version_ref": ver.schema_ref.version if ver.schema_ref else None,
        "taxonomy_name": ver.taxonomy_ref.name if ver.taxonomy_ref else None, "taxonomy_version_ref": ver.taxonomy_ref.version if ver.taxonomy_ref else None,
        "policy_name": ver.policy_ref.name if ver.policy_ref else None, "policy_version_ref": ver.policy_ref.version if ver.policy_ref else None,
        "parser": ver.parser, "parser_version": ver.parser_version, "model": ver.model, "prompt_template_version": ver.prompt_template_version,
        "pages": document.get("pages"), "tokens_in": run.usage.tokens_in, "tokens_out": run.usage.tokens_out, "duration_ms": run.usage.total_ms,
        "error": (run.error or {}).get("message") if run.error else None}
    for col in _flat(schema_model):
        fr = fields.get(col.field)
        row[col.name] = _flat_value(col, ext.values.get(col.field) if ext else None, fr.confidence if fr and fr.status != "missing" else None)
    return row


def _schema_of(run: RunRecord) -> ExtractionSchema | None:
    ref = run.versions.schema_ref
    if ref is None or ref.id.startswith("inline:"):
        return None
    from app.docintel import configs

    try:
        return configs.resolve(ref.id, ref.version)[1]
    except DocIntelError:
        return None  # the schema was deleted since; the row keeps its JSON columns


# ====================================================================== the table

def _lake_error(e: Exception) -> DocIntelError:
    from app.governance.rewrite import DataPolicyDenied

    if isinstance(e, DataPolicyDenied):
        return DocIntelError("forbidden", str(e))
    if isinstance(e, FileExistsError):
        return DocIntelError("conflict", f"{e}. Choose another results table in the project settings.")
    return DocIntelError("internal", f"The results table could not be reached: {e}")


def _exists(cat: str, schema: str, table: str) -> bool:
    """Whether the results table is a registered Delta table whose view is still in the catalog."""
    if not delta.is_delta(cat, schema, table):
        return False
    rows = get_engine("duckdb").execute("select 1 from information_schema.tables where table_catalog = " + _lit(cat) + " and table_schema = " + _lit(schema) +
                                        " and table_name = " + _lit(table), 1).rows
    return bool(rows)


def _create_latest_view(cat: str, schema: str, table: str) -> None:
    get_engine("duckdb").execute(
        f"create or replace view {_q(cat, schema, latest_name(table))} as select * exclude (rn) from "
        f"(select *, row_number() over (partition by document_id order by processed_at desc, run_id desc) as rn from {_q(cat, schema, table)}) where rn = 1")


def _empty_query(columns: list[tuple[str, str]]) -> str:
    return "select " + ", ".join(f"cast(null as {t}) as {_q(n)}" for n, t in columns) + " where false"


def _schema_exists(cat: str, schema: str) -> bool:
    return bool(get_engine("duckdb").execute("select 1 from information_schema.schemata where catalog_name = " + _lit(cat) + " and schema_name = " + _lit(schema), 1).rows)


def require_write(cat: str, schema: str, table: str, *, principal: dict[str, Any] | None = None) -> None:
    """Raises `DataPolicyDenied` unless `principal` (default: the current person) may write the results table: MODIFY on a table that exists, else CREATE TABLE on its
    schema (and CREATE SCHEMA on the catalog when the schema is new too). The table is written in the workspace owner's context, so this check is what stands for the person."""
    if delta.is_delta(cat, schema, table):
        write_access.modify_table(cat, schema, table, principal=principal)
    else:
        with governance.as_workspace_owner():  # the owner sees every schema: whether it exists must not depend on what the person may view
            known = _schema_exists(cat, schema)
        write_access.create_table(cat, schema, table, schema_exists=known, principal=principal)


def _create_table(project: dict[str, Any], who: dict[str, Any], cat: str, schema: str, table: str, columns: list[tuple[str, str]]) -> None:
    """Creates the schema, the Delta table (empty, with the row columns) and the `_latest` view, owned by `who`. Called in the owner's context after `require_write`."""
    engine = get_engine("duckdb")
    if not _schema_exists(cat, schema):
        engine.execute(f"create schema {_q(cat, schema)}")
        catalog_store.set_owner_if_new(f"{cat}.{schema}".lower(), who["username"])
    with governance.as_principal(who):
        delta.create_from_query(cat, schema, table, _empty_query(columns), source="docintel", description=_DESCRIPTION.format(project=project["id"], latest=latest_name(table)))
    catalog_store.set_owner_if_new(f"{cat}.{schema}.{latest_name(table)}".lower(), who["username"])
    _create_latest_view(cat, schema, table)


def _arrow_table(row: dict[str, Any], columns: list[tuple[str, str]]) -> pa.Table:
    return pa.table({n: pa.array([row.get(n)], type=_ARROW[t]) for n, t in columns})


def _append(project: dict[str, Any], settings: ProjectSettings, document: dict[str, Any], run: RunRecord, user: str) -> None:
    cat, schema, table = parse_fqn(table_fqn(project, settings))
    model = _schema_of(run)
    columns = columns_for(model)
    row = build_row(project, document, run, model)
    who = governance.current_principal()  # the person this run belongs to (a background run carries its stored identity)
    with governance.as_workspace_owner(), delta.acting_as(user), _write_lock:
        try:
            exists = _exists(cat, schema, table)
            if exists and get_engine("duckdb").execute(
                    f"select 1 from {_q(cat, schema, table)} where run_id = {_lit(run.id)} limit 1", 1).rows:
                return  # this run is already in the table
            require_write(cat, schema, table, principal=who)
            if not exists:
                _create_table(project, who, cat, schema, table, columns)
            with governance.as_principal(who):  # the table is written as that person, so the Delta layer checks them too
                existing = {f.name.lower(): f.type for f in pa.schema(delta.open_table(cat, schema, table, "write").schema().to_arrow())}
                table_path = delta.table_row(cat, schema, table, "write")["path"]
            # a field whose type changed between schema versions keeps only its JSON value: casting would fail the whole row
            columns = [(n, t) for n, t in columns if n.lower() not in existing or _family(existing[n.lower()]) == _family(_ARROW[t])]
            evolved = any(n.lower() not in existing for n, _ in columns)
            data = _arrow_table(row, columns)
            delta.write_reader(table_path, pa.RecordBatchReader.from_batches(data.schema, data.to_batches()), mode="append", evolve_schema=True)
            if evolved:
                _create_latest_view(cat, schema, table)  # the view lists its columns when it is created
        except DocIntelError:
            raise
        except (EngineError, LookupError, FileExistsError) as e:
            raise _lake_error(e) from e


async def append_result(project: dict[str, Any], settings: ProjectSettings, document: dict[str, Any], run: RunRecord) -> None:
    """Appends the row of `run` to the project's results table, creating the schema, the table and the `_latest` view on first use and adding columns when
    the schema grew. Idempotent per `run.id`. Raises `DocIntelError` when the lakehouse cannot be written (the caller reports it without failing the run)."""
    await to_thread(_append, project, settings, document, run, run.created_by or access.username())


# ====================================================================== reads and deletes

def _predicate(document_ids: list[str] | None) -> list[str]:
    if document_ids is None:
        return [""]
    return [f" where document_id in ({', '.join(_lit(d) for d in document_ids[i:i + _IN_CHUNK])})" for i in range(0, len(document_ids), _IN_CHUNK)]


def _count(project: dict[str, Any], settings: ProjectSettings, document_ids: list[str] | None) -> int:
    cat, schema, table = parse_fqn(table_fqn(project, settings))
    if document_ids is not None and not document_ids:
        return 0
    with governance.as_workspace_owner():
        try:
            if not _exists(cat, schema, table):
                return 0
            return sum(int(get_engine("duckdb").execute(f"select count(*) from {_q(cat, schema, table)}{where}", 1).rows[0][0]) for where in _predicate(document_ids))
        except (EngineError, LookupError) as e:
            raise _lake_error(e) from e


async def count_document_rows(project: dict[str, Any], settings: ProjectSettings, document_ids: list[str] | None) -> int:
    """How many rows the table holds for these documents (all rows when `document_ids` is None); 0 when the table does not exist."""
    return await to_thread(_count, project, settings, document_ids)


def _delete(project: dict[str, Any], settings: ProjectSettings, document_ids: list[str], user: str) -> int:
    cat, schema, table = parse_fqn(table_fqn(project, settings))
    if not document_ids:
        return 0
    who = governance.current_principal()
    with governance.as_workspace_owner(), delta.acting_as(user), _write_lock:
        try:
            if not _exists(cat, schema, table):
                return 0
            write_access.modify_table(cat, schema, table, principal=who)  # rows are deleted in the owner's context; whoever deletes them needs MODIFY on the table
            return sum(int(delta.delete_where(cat, schema, table, where.removeprefix(" where ")).get("num_deleted_rows") or 0) for where in _predicate(document_ids))
        except (EngineError, LookupError) as e:
            raise _lake_error(e) from e


async def delete_document_rows(project: dict[str, Any], settings: ProjectSettings, document_ids: list[str]) -> int:
    """Deletes every row of these documents from the table (a Delta DELETE: a new table version, so the history shows when) and returns how many were removed;
    0 when the table does not exist. Used by purge: the removed text and values stay readable only in older Delta versions until the table is vacuumed."""
    return await to_thread(_delete, project, settings, document_ids, access.username())


def _drop(project: dict[str, Any], settings: ProjectSettings) -> bool:
    cat, schema, table = parse_fqn(table_fqn(project, settings))
    who = governance.current_principal()
    with governance.as_workspace_owner(), _write_lock:
        try:
            if not delta.is_delta(cat, schema, table):
                return False
            write_access.manage_table(cat, schema, table, principal=who)  # the table is dropped in the owner's context; whoever drops it needs MANAGE on it
            get_engine("duckdb").execute(f"drop view if exists {_q(cat, schema, latest_name(table))}")
            delta.drop(cat, schema, table)
            return True
        except (EngineError, LookupError) as e:
            raise _lake_error(e) from e


async def drop_table(project: dict[str, Any], settings: ProjectSettings) -> bool:
    """Drops the results table and its `_latest` view, with their files. True when there was a table."""
    return await to_thread(_drop, project, settings)


def read_results(project: dict[str, Any], settings: ProjectSettings, limit: int = 50, offset: int = 0, *, latest: bool = False) -> dict[str, Any]:
    """A page of the results table, newest first, read through the governed engine AS THE CALLER (their row filters and column masks apply).
    `latest=True` reads the `_latest` view (one row per document). Blocking: run it in a thread. A table that does not exist yet gives `exists: false` and no rows."""
    cat, schema, table = parse_fqn(table_fqn(project, settings))
    limit, offset = max(1, min(int(limit), 500)), max(0, int(offset))
    name = latest_name(table) if latest else table
    engine = get_engine("duckdb")
    try:
        if not engine.execute("select 1 from information_schema.tables where table_catalog = " + _lit(cat) + " and table_schema = " + _lit(schema) + " and table_name = " +
                              _lit(name), 1).rows:
            return {"fqn": f"{cat}.{schema}.{name}", "exists": False, "columns": [], "rows": [], "total": 0, "limit": limit, "offset": offset}
        total = int(engine.execute(f"select count(*) from {_q(cat, schema, name)}", 1).rows[0][0])
        res = engine.execute(f"select * from {_q(cat, schema, name)} order by processed_at desc, run_id desc limit {limit} offset {offset}", limit)
    except (EngineError, LookupError) as e:
        raise _lake_error(e) from e
    return {"fqn": f"{cat}.{schema}.{name}", "exists": True, "columns": res.columns, "rows": [[delta.jsonable(v) for v in r] for r in res.rows], "total": total,
            "limit": limit, "offset": offset, "governed": res.governed}
