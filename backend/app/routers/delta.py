# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Delta Lake tables: create, history, time travel, merge, maintenance. Backed by app.lake.delta (delta-rs + DuckDB)."""
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field, model_validator

from app.engines import EngineError
from app.governance import lineage_capture
from app.governance import rewrite as governance_rewrite
from app.governance import write_access
from app.governance.context import identity_of
from app.lake import delta
from app.pagination_routes import bounded, paged
from app.ops import quotas
from app.routers.ml_permissions import has_level, require_level
from app.routers.settings import require
from app.stores.settings import record_audit

router = APIRouter(prefix="/api/delta", tags=["delta"])
MAX_UPLOAD_BYTES = 2 * 1024**3  # one uploaded file, streamed to disk
MAX_NAME, MAX_EXPRESSION = 128, 2000  # a new column or constraint name, and a CHECK condition, in characters
read = require("catalog.read")
write = require("catalog.write")


@contextmanager
def _errors(p: dict[str, Any], engine: str | None = None) -> Iterator[None]:
    """Map lake errors to HTTP errors; `engine` selects the catalog the table names are resolved in (default: the DuckDB lake)."""
    try:
        with delta.using(engine), delta.acting_as(p["username"]):
            yield
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e).strip("'\""))
    except governance_rewrite.DataPolicyDenied as e:  # a refusal of the lake layer's own check (MODIFY, MANAGE, CREATE TABLE) is a 403, not a bad request
        raise HTTPException(status_code=403, detail=str(e))
    except (FileExistsError, delta.CommitConflict) as e:
        raise HTTPException(status_code=409, detail=str(e))
    except (EngineError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))


def _audit(p: dict[str, Any], action: str, fqn: str, details: dict[str, Any] | None = None) -> None:
    record_audit(p["username"], action, "table", fqn, fqn, details, actor_id=p["id"])


def _catalog(catalog: str | None) -> str:
    if catalog:
        return catalog
    from app.engines import get_engine
    return str(get_engine("duckdb").execute("select current_database()", 1).rows[0][0])


def _ref(catalog: str, schema: str, table: str) -> str:
    return f"{catalog}.{schema}.{table}"


def _need(p: dict[str, Any], catalog: str, schema: str, table: str, level: str) -> None:
    """403 unless `p` holds `level` on the table: its access list, the grants on it and on its schema and catalog (the resolver in auth/rbac.py)."""
    require_level(p, "table", _ref(catalog, schema, table), level)


def _need_create(p: dict[str, Any], catalog: str, schema: str, table: str, replace: bool = False) -> None:
    """403 unless `p` may create a table in the schema (CREATE TABLE) and, to replace one that exists, may change it (MODIFY): the answer a statement would get."""
    write_access.create_table(catalog, schema, table, replace=replace, table_exists=replace and delta.is_delta(catalog, schema, table), principal=p)


class NewTable(BaseModel):
    catalog: str | None = None
    schema_name: str
    name: str
    query: str | None = None
    columns: list[dict[str, str]] | None = None
    partition_by: list[str] = []
    description: str | None = None
    change_data_feed: bool = False
    replace: bool = False
    not_null: list[str] = []
    properties: dict[str, str] = {}


def _lineage(p: dict[str, Any], statement: str, engine: str | None = None) -> None:
    """A write these routes made, recorded in `system.access.table_lineage` as the statement it stands for (they take a query, not a statement), like the same write from SQL.
    Never raises: lineage is a record of the write, not a condition of it."""
    if engine not in (None, "duckdb"):
        return  # lineage is captured for the DuckDB catalog only
    from app.engines import get_engine

    inner = get_engine("duckdb")
    lineage_capture.after_statement(statement, getattr(inner, "inner", inner), identity_of(p), None)


@router.post("/tables", status_code=201)
def create_table(body: NewTable, p: dict[str, Any] = Depends(write)):
    """CREATE TABLE ... USING DELTA AS <query>, or an empty table from a column list."""
    catalog = _catalog(body.catalog)
    _need_create(p, catalog, body.schema_name, body.name, body.replace)
    with _errors(p):
        if body.query and body.query.strip():
            out = delta.create_from_query(catalog, body.schema_name, body.name, body.query, partition_by=body.partition_by,
                                          description=body.description, cdf=body.change_data_feed, replace=body.replace, properties=body.properties or None)
        elif body.columns:
            out = delta.create_empty(catalog, body.schema_name, body.name, [(c["name"], c["type"]) for c in body.columns],
                                     partition_by=body.partition_by, description=body.description, cdf=body.change_data_feed,
                                     not_null=body.not_null, properties=body.properties or None)
        else:
            raise EngineError("give a query or a column list")
    fqn = f"{catalog}.{body.schema_name}.{body.name}"
    _audit(p, "delta.create", fqn, {"source": "query" if body.query else "columns"})
    if body.query and body.query.strip():
        _lineage(p, f"create table {delta._q(catalog, body.schema_name, body.name)} as {body.query}")
    return {"fqn": fqn, **{k: v for k, v in out.items() if k != "fqn"}}


@router.post("/tables/upload", status_code=201)
def create_from_upload(schema_name: str = Form(...), name: str = Form(...), catalog: str | None = Form(None),
                       partition_by: str = Form(""), change_data_feed: bool = Form(False), file: UploadFile = File(...),
                       p: dict[str, Any] = Depends(write)):
    """Create a Delta table from an uploaded CSV, TSV, JSON, JSONL or Parquet file."""
    cat = _catalog(catalog)
    _need_create(p, cat, schema_name, name)  # before the file is read: a refused person uploads nothing
    if (file.size or 0) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=f"upload a file of at most {MAX_UPLOAD_BYTES // 1024**3} GB")
    quotas.check_storage(file.size or 0)
    suffix = Path(file.filename or "upload").suffix
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / f"upload{suffix}"
        size = 0
        with open(target, "wb") as out:
            while chunk := file.file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail=f"upload a file of at most {MAX_UPLOAD_BYTES // 1024**3} GB")
                out.write(chunk)
        with _errors(p):
            res = delta.create_from_file(cat, schema_name, name, target, file.filename or "upload", cdf=change_data_feed,
                                         partition_by=[c.strip() for c in partition_by.split(",") if c.strip()] or None)
    fqn = f"{cat}.{schema_name}.{name}"
    _audit(p, "delta.create", fqn, {"source": "upload", "file": file.filename})
    return {"fqn": fqn, **res}


class ConvertBody(BaseModel):
    catalog: str | None = None
    schema_name: str
    name: str
    target: str | None = None


@router.post("/convert")
def convert(body: ConvertBody, p: dict[str, Any] = Depends(write)):
    """Convert a DuckDB table, such as one built by dbt, to Delta (in place, or as a Delta copy named `target`)."""
    catalog = _catalog(body.catalog)
    if body.target and body.target != body.name:  # a copy: read this table, create the other
        _need(p, catalog, body.schema_name, body.name, "CAN_READ")
        _need_create(p, catalog, body.schema_name, body.target)
    else:  # in place: the table is dropped and rebuilt as Delta
        _need(p, catalog, body.schema_name, body.name, "CAN_MANAGE")
    with _errors(p):
        out = delta.convert(catalog, body.schema_name, body.name, body.target)
    _audit(p, "delta.convert", f"{catalog}.{body.schema_name}.{body.name}", {"target": body.target, "replaced": out["replaced"]})
    return out


def _ungoverned(p: dict[str, Any], catalog: str, schema: str, table: str, what: str, hint: str = "Query it with SQL instead.") -> None:
    """Change feed, history, merge and overwrite read or probe the table files directly, so a data policy cannot be applied to them: deny when one applies to the caller."""
    if governance_rewrite.is_restricted(_ref(catalog, schema, table), identity_of(p)):
        raise HTTPException(status_code=403, detail=f"{what} is not available on {_ref(catalog, schema, table)}: a data policy applies to you on this table. {hint}")


@router.get("/table/{catalog}/{schema}/{table}")
def table_details(catalog: str, schema: str, table: str, engine: str | None = None, p: dict[str, Any] = Depends(read)):
    _need(p, catalog, schema, table, "CAN_VIEW")
    with _errors(p, engine):
        out = delta.details(catalog, schema, table)
    # The file statistics count every row, including the ones a row filter hides from this caller.
    restricted = governance_rewrite.is_restricted(_ref(catalog, schema, table), identity_of(p))
    mine = {"can_manage": has_level(p, "table", _ref(catalog, schema, table), "CAN_MANAGE")}
    return {**out, **mine, "num_records": None, "restricted": True} if restricted else {**out, **mine, "restricted": False}


HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT = 1000, 10000  # newest commits returned when no limit is sent, and the most a caller may ask for


@router.get("/table/{catalog}/{schema}/{table}/history", **paged(None, ident=("version",)))
def table_history(catalog: str, schema: str, table: str, limit: int = Query(HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT), engine: str | None = None, p: dict[str, Any] = Depends(read)):
    _need(p, catalog, schema, table, "CAN_READ")
    _ungoverned(p, catalog, schema, table, "History")
    with _errors(p, engine):
        return delta.history(catalog, schema, table, limit)


@router.get("/table/{catalog}/{schema}/{table}/sample", **bounded("rows are cut to `limit`, clamped to _MAX_ROWS = 1000 in app.lake.delta.sample"))
def table_sample(catalog: str, schema: str, table: str, limit: int = 100, version: int | None = None, timestamp: str | None = None,
                 engine: str | None = None, p: dict[str, Any] = Depends(read)):
    _need(p, catalog, schema, table, "CAN_READ")
    with _errors(p, engine):
        return delta.sample(catalog, schema, table, limit, version, timestamp)


@router.get("/table/{catalog}/{schema}/{table}/changes", **bounded("rows are cut to _MAX_ROWS = 1000 in app.lake.delta.changes (`tbl.slice(0, limit)`), `total` reports the full count"))
def table_changes(catalog: str, schema: str, table: str, start: int = 0, end: int | None = None, engine: str | None = None, p: dict[str, Any] = Depends(read)):
    _need(p, catalog, schema, table, "CAN_READ")
    _ungoverned(p, catalog, schema, table, "The change feed")
    with _errors(p, engine):
        return delta.changes(catalog, schema, table, start, end)


class WriteBody(BaseModel):
    query: str
    mode: Literal["append", "overwrite"] = "append"
    evolve_schema: bool = False


@router.post("/table/{catalog}/{schema}/{table}/write")
def table_write(catalog: str, schema: str, table: str, body: WriteBody, engine: str | None = None, p: dict[str, Any] = Depends(write)):
    """Append the query result to the table, or overwrite its contents (a new version either way)."""
    _need(p, catalog, schema, table, "CAN_EDIT")
    if body.mode == "overwrite":  # the query only sees the rows and values the policy lets this caller see, so the table would lose the rest
        _ungoverned(p, catalog, schema, table, "Overwrite", "Append instead, or ask an administrator.")
    with _errors(p, engine):
        out = delta.write(catalog, schema, table, body.query, mode=body.mode, evolve_schema=body.evolve_schema)
    _audit(p, f"delta.{body.mode}", _ref(catalog, schema, table), {"version": out["version"]})
    _lineage(p, f"insert into {delta._q(catalog, schema, table)} by name {body.query}", engine)
    return out


class Clause(BaseModel):
    action: str
    set: dict[str, str] = {}
    condition: str | None = None


class MergeBody(BaseModel):
    source_query: str
    predicate: str
    when_matched: Clause | None = None
    when_not_matched: Clause | None = None
    when_not_matched_by_source: Clause | None = None
    evolve_schema: bool = False


@router.post("/table/{catalog}/{schema}/{table}/merge")
def table_merge(catalog: str, schema: str, table: str, body: MergeBody, engine: str | None = None, p: dict[str, Any] = Depends(write)):
    _need(p, catalog, schema, table, "CAN_EDIT")
    _ungoverned(p, catalog, schema, table, "Merge")
    with _errors(p, engine):
        out = delta.merge(
            catalog, schema, table, source_query=body.source_query, predicate=body.predicate,
            when_matched=body.when_matched.model_dump() if body.when_matched else None,
            when_not_matched=body.when_not_matched.model_dump() if body.when_not_matched else None,
            when_not_matched_by_source=body.when_not_matched_by_source.model_dump() if body.when_not_matched_by_source else None,
            evolve_schema=body.evolve_schema)
    _audit(p, "delta.merge", _ref(catalog, schema, table), {"version": out["version"]})
    _lineage(p, f"insert into {delta._q(catalog, schema, table)} by name {body.source_query}", engine)  # a merge reads its source and writes the target's columns by name
    return out


class OptimizeBody(BaseModel):
    z_order: list[str] = []


@router.post("/table/{catalog}/{schema}/{table}/optimize")
def table_optimize(catalog: str, schema: str, table: str, body: OptimizeBody | None = None, engine: str | None = None, p: dict[str, Any] = Depends(write)):
    _need(p, catalog, schema, table, "CAN_EDIT")
    with _errors(p, engine):
        out = delta.optimize(catalog, schema, table, (body.z_order if body else None) or None)
    _audit(p, "delta.optimize", _ref(catalog, schema, table), {"z_order": body.z_order if body else []})
    return {"metrics": out}


VACUUM_LIST_LIMIT = 1000


class VacuumBody(BaseModel):
    retention_hours: int | None = Field(None, ge=0)
    dry_run: bool = True
    enforce_retention: bool = True


@router.post("/table/{catalog}/{schema}/{table}/vacuum")
def table_vacuum(catalog: str, schema: str, table: str, body: VacuumBody, engine: str | None = None, p: dict[str, Any] = Depends(write)):
    """VACUUM; dry run is the default and lists the files that would be deleted."""
    # Databricks turns the retention check off with a cluster setting only an administrator of the compute holds; here it needs MANAGE, not just MODIFY
    _need(p, catalog, schema, table, "CAN_EDIT" if body.enforce_retention else "CAN_MANAGE")
    with _errors(p, engine):
        out = delta.vacuum(catalog, schema, table, body.retention_hours, body.dry_run, body.enforce_retention)
    if not body.dry_run:
        _audit(p, "delta.vacuum", _ref(catalog, schema, table), {"deleted": out["count"], "retention_hours": out["retention_hours"], "retention_check": body.enforce_retention})
    # A dry run lists at most 1000 files, as in Databricks; `count` is the whole number.
    return {**out, "files": out["files"][:VACUUM_LIST_LIMIT]}


class RestoreBody(BaseModel):
    version: int | None = None
    timestamp: str | None = None


@router.post("/table/{catalog}/{schema}/{table}/restore")
def table_restore(catalog: str, schema: str, table: str, body: RestoreBody, engine: str | None = None, p: dict[str, Any] = Depends(write)):
    """RESTORE: a new version that matches an earlier one (MODIFY). It puts back rows a policy may hide from the caller, so it is refused while one applies."""
    _need(p, catalog, schema, table, "CAN_EDIT")
    _ungoverned(p, catalog, schema, table, "Restore")
    with _errors(p, engine):
        out = delta.restore(catalog, schema, table, body.version, body.timestamp)
    _audit(p, "delta.restore", _ref(catalog, schema, table), {"restored_to": out["restored_to"], "version": out["version"]})
    return out


class ColumnBody(BaseModel):
    name: str
    type: str


@router.post("/table/{catalog}/{schema}/{table}/columns")
def table_add_column(catalog: str, schema: str, table: str, body: ColumnBody, engine: str | None = None, p: dict[str, Any] = Depends(write)):
    """Schema evolution: add a nullable column (Delta type name such as string, long, double, boolean, date, timestamp, decimal(10,2))."""
    _need(p, catalog, schema, table, "CAN_MANAGE")
    with _errors(p, engine):
        out = delta.add_column(catalog, schema, table, body.name, body.type)
    _audit(p, "delta.add_column", _ref(catalog, schema, table), {"column": body.name, "type": body.type})
    return out


class PropertiesBody(BaseModel):
    properties: dict[str, str]


class ChangeColumnBody(BaseModel):
    new_name: str | None = Field(None, min_length=1, max_length=MAX_NAME)
    type: str | None = Field(None, min_length=1, max_length=MAX_NAME)
    not_null: bool | None = None  # true: ALTER COLUMN ... SET NOT NULL; false: DROP NOT NULL

    @model_validator(mode="after")
    def _something(self) -> "ChangeColumnBody":
        if self.new_name is None and self.type is None and self.not_null is None:
            raise ValueError("give a new_name, a type or not_null")
        if self.not_null is not None and (self.new_name is not None or self.type is not None):
            raise ValueError("change whether a column allows nulls on its own, not together with a new name or type")
        return self


@router.patch("/table/{catalog}/{schema}/{table}/columns/{column}")
def table_change_column(catalog: str, schema: str, table: str, column: str, body: ChangeColumnBody, engine: str | None = None, p: dict[str, Any] = Depends(write)):
    """ALTER TABLE RENAME COLUMN and ALTER COLUMN ... TYPE (MANAGE); a type can only get wider (see `delta.change_columns`). The table is rewritten as one new version.
    `not_null` is ALTER COLUMN ... SET NOT NULL (true) or DROP NOT NULL (false): the rows are checked, then one new version flips the flag without rewriting any data."""
    _need(p, catalog, schema, table, "CAN_MANAGE")
    if body.not_null is not None:
        with _errors(p, engine):
            out = (delta.set_not_null if body.not_null else delta.drop_not_null)(catalog, schema, table, column)
        _audit(p, "delta.set_not_null" if body.not_null else "delta.drop_not_null", _ref(catalog, schema, table), {"column": column, "version": out["version"]})
        return out
    with _errors(p, engine):
        out = delta.change_columns(catalog, schema, table, rename={column: body.new_name} if body.new_name else None, retype={column: body.type} if body.type else None)
    _audit(p, "delta.rename_column" if body.new_name else "delta.widen_column", _ref(catalog, schema, table), {"column": column, "new_name": body.new_name, "type": body.type})
    return out


@router.delete("/table/{catalog}/{schema}/{table}/columns/{column}")
def table_drop_column(catalog: str, schema: str, table: str, column: str, engine: str | None = None, p: dict[str, Any] = Depends(write)):
    """ALTER TABLE DROP COLUMN (MANAGE). Older versions still have the column (VERSION AS OF, RESTORE)."""
    _need(p, catalog, schema, table, "CAN_MANAGE")
    with _errors(p, engine):
        out = delta.change_columns(catalog, schema, table, drop=[column])
    _audit(p, "delta.drop_column", _ref(catalog, schema, table), {"column": column})
    return out


class ConstraintBody(BaseModel):
    name: str = Field(min_length=1, max_length=MAX_NAME)
    expression: str = Field(min_length=1, max_length=MAX_EXPRESSION)


@router.post("/table/{catalog}/{schema}/{table}/constraints", status_code=201)
def table_add_constraint(catalog: str, schema: str, table: str, body: ConstraintBody, engine: str | None = None, p: dict[str, Any] = Depends(write)):
    """ALTER TABLE ADD CONSTRAINT name CHECK (expression): rows already in the table must satisfy it, and every later write is checked."""
    _need(p, catalog, schema, table, "CAN_MANAGE")
    with _errors(p, engine):
        out = delta.add_constraint(catalog, schema, table, body.name, body.expression)
    _audit(p, "delta.add_constraint", _ref(catalog, schema, table), {"constraint": body.name, "expression": body.expression})
    return out


@router.delete("/table/{catalog}/{schema}/{table}/constraints/{name}")
def table_drop_constraint(catalog: str, schema: str, table: str, name: str, engine: str | None = None, p: dict[str, Any] = Depends(write)):
    _need(p, catalog, schema, table, "CAN_MANAGE")
    with _errors(p, engine):
        out = delta.drop_constraint(catalog, schema, table, name)
    _audit(p, "delta.drop_constraint", _ref(catalog, schema, table), {"constraint": name})
    return out


@router.put("/table/{catalog}/{schema}/{table}/properties")
def table_properties(catalog: str, schema: str, table: str, body: PropertiesBody, engine: str | None = None, p: dict[str, Any] = Depends(write)):
    """Set table properties, for example delta.enableChangeDataFeed = true."""
    _need(p, catalog, schema, table, "CAN_MANAGE")
    with _errors(p, engine):
        out = delta.set_properties(catalog, schema, table, body.properties)
    _audit(p, "delta.properties", _ref(catalog, schema, table), {"keys": sorted(body.properties)})
    return out
