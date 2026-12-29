# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The pgvector index wizard: which columns hold embeddings, which HNSW and IVFFlat indexes exist, and creating or dropping one.

Creating an index returns the exact SQL it runs (`dry_run` returns the same text without running it) and a plain recommendation built from the table's row
count. Names of schemas, tables and columns must match a vector column found in the catalogue and reach SQL only through `psycopg.sql`; the method, operator
class and parameters are checked against the tables below, so nothing free-form is ever spliced into a statement.
"""
import hashlib
import math
import re
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql

from app.lakebase import instances
from app.lakebase import sql as lbsql
from app.lakebase.errors import Conflict, LakebaseError, NotFound
from app.lakebase.extensions import database_name, ident

EXTENSION = "vector"
INDEX_BUILD_TIMEOUT_MS = 900_000  # 15 minutes; a bigger build belongs in psql, the recommendation says so
INDEX_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
NAME_LIMIT = 63
HASH_LENGTH = 8
LIST_LIMIT_DEFAULT = 100
LIST_LIMIT_MAX = 500
M_RANGE = (2, 100)
M_DEFAULT = 16
EF_RANGE = (4, 1000)
EF_DEFAULT = 64
EF_PER_M = 2  # pgvector requires ef_construction to be at least twice m
LISTS_RANGE = (1, 32768)
EXACT_COUNT_MAX_ESTIMATE = 1_000_000  # above this many estimated rows the planner's estimate is used instead of counting
LISTS_ROWS_PER_LIST = 1000
LISTS_SQRT_ABOVE_ROWS = 1_000_000
SMALL_TABLE_ROWS = 1000
LARGE_TABLE_ROWS = 5_000_000
GRAPH_BYTES_PER_LINK = 16  # a rough size of one neighbour link in an HNSW graph
METHODS = ("hnsw", "ivfflat")


@dataclass(frozen=True)
class TypeSpec:
    operator_classes: dict[str, str]  # distance name -> operator class
    max_dimensions: dict[str, int]  # method -> most dimensions an index accepts
    element_bytes: int | None  # bytes per dimension, None when the size depends on the data


TYPES: dict[str, TypeSpec] = {
    "vector": TypeSpec({"l2": "vector_l2_ops", "ip": "vector_ip_ops", "cosine": "vector_cosine_ops"}, {"hnsw": 2000, "ivfflat": 2000}, 4),
    "halfvec": TypeSpec({"l2": "halfvec_l2_ops", "ip": "halfvec_ip_ops", "cosine": "halfvec_cosine_ops"}, {"hnsw": 4000, "ivfflat": 4000}, 2),
    "sparsevec": TypeSpec({"l2": "sparsevec_l2_ops", "ip": "sparsevec_ip_ops", "cosine": "sparsevec_cosine_ops"}, {"hnsw": 1000}, None),
}
_VECTOR_TYPE_FILTER = (
    "exists (select 1 from pg_depend d where d.classid = 'pg_type'::regclass and d.objid = t.oid and d.refclassid = 'pg_extension'::regclass and d.deptype = 'e' "
    "and d.refobjid = (select oid from pg_extension where extname = 'vector'))")
_COLUMN_FROM = (
    "from pg_attribute a join pg_class c on c.oid = a.attrelid join pg_namespace n on n.oid = c.relnamespace join pg_type t on t.oid = a.atttypid "
    f"where {_VECTOR_TYPE_FILTER} and a.attnum > 0 and not a.attisdropped and c.relkind in ('r', 'p', 'm') and n.nspname !~ '^pg_' and n.nspname <> 'information_schema'")


@dataclass(frozen=True)
class IndexRequest:
    schema: str
    table: str
    column: str
    method: str
    distance: str  # a key of the type's operator classes
    name: str | None
    m: int | None
    ef_construction: int | None
    lists: int | None
    concurrently: bool


def options() -> dict[str, Any]:
    """What the wizard offers, so the screen never repeats these tables."""
    return {"methods": list(METHODS), "types": {t: {"operator_classes": s.operator_classes, "methods": [m for m in METHODS if m in s.max_dimensions],
                                                    "max_dimensions": s.max_dimensions} for t, s in TYPES.items()},
            "m": {"min": M_RANGE[0], "max": M_RANGE[1], "default": M_DEFAULT}, "ef_construction": {"min": EF_RANGE[0], "max": EF_RANGE[1], "default": EF_DEFAULT},
            "lists": {"min": LISTS_RANGE[0], "max": LISTS_RANGE[1]}}


def _version(conn: psycopg.Connection) -> str | None:
    row = conn.execute("select extversion from pg_extension where extname = %s", (EXTENSION,)).fetchone()
    return row["extversion"] if row else None


def columns(inst: instances.Instance, database: str | None, limit: int, offset: int, after: list[Any] | None = None) -> dict[str, Any]:
    """The embedding columns of a database (type, dimensions, rows, how many HNSW or IVFFlat indexes cover each) and the pgvector version, None when not installed.
    `after` is the [schema, table, column] of the last column of the previous page (the order of the list, unique): the page starts strictly after it, `total` counts all."""
    db = database_name(inst, database)
    with lbsql.connect(inst, db) as conn:
        version = _version(conn)
        out: dict[str, Any] = {"database": db, "installed": version is not None, "version": version, "options": options(), "total": 0, "columns": []}
        if version is None:
            return out
        out["total"] = conn.execute(f"select count(*) as n {_COLUMN_FROM}").fetchone()["n"]  # type: ignore[index]
        out["columns"] = conn.execute(
            "select n.nspname as schema, c.relname as table, a.attname as column, t.typname as type, nullif(a.atttypmod, -1) as dimensions, "
            "case when c.reltuples < 0 then null else c.reltuples::bigint end as estimated_rows, "
            "(select count(*) from pg_index i join pg_class ic on ic.oid = i.indexrelid join pg_am am on am.oid = ic.relam where i.indrelid = c.oid and am.amname = any(%s) "
            f"and a.attnum = any(i.indkey::int2[])) as vector_indexes {_COLUMN_FROM}" + (" and (n.nspname, c.relname, a.attname) > (%s::name, %s::name, %s::name)" if after else "")
            + " order by 1, 2, 3 limit %s offset %s", (list(METHODS), *(after or []), limit, offset)).fetchall()
        return out


_INDEX_SELECT = (
    "select n.nspname as schema, ic.relname as name, tc.relname as table, a.attname as column, am.amname as method, oc.opcname as opclass, pg_relation_size(ic.oid) as size_bytes, "
    "i.indisvalid as valid, coalesce(ic.reloptions, '{}') as options, pg_get_indexdef(ic.oid) as definition "
    "from pg_index i join pg_class ic on ic.oid = i.indexrelid join pg_class tc on tc.oid = i.indrelid join pg_namespace n on n.oid = ic.relnamespace "
    "join pg_am am on am.oid = ic.relam left join pg_attribute a on a.attrelid = tc.oid and a.attnum = i.indkey[0] left join pg_opclass oc on oc.oid = i.indclass[0] "
    "where am.amname = any(%s)")


def indexes(inst: instances.Instance, database: str | None, limit: int, offset: int, after: list[Any] | None = None) -> dict[str, Any]:
    """The HNSW and IVFFlat indexes of a database with their size and whether they are valid (a failed concurrent build leaves an invalid one). `after` is the
    [schema, name] of the last index of the previous page (the order of the list, unique): the page starts strictly after it, `total` counts all."""
    db = database_name(inst, database)
    with lbsql.connect(inst, db) as conn:
        total = conn.execute("select count(*) as n from pg_index i join pg_class ic on ic.oid = i.indexrelid join pg_am am on am.oid = ic.relam where am.amname = any(%s)",
                             (list(METHODS),)).fetchone()["n"]  # type: ignore[index]
        rows = conn.execute(_INDEX_SELECT + (" and (n.nspname, ic.relname) > (%s::name, %s::name)" if after else "") + " order by 1, 2 limit %s offset %s",
                            (list(METHODS), *(after or []), limit, offset)).fetchall()
    return {"database": db, "total": total, "indexes": rows}


def _find_column(conn: psycopg.Connection, schema: str, table: str, column: str) -> dict[str, Any]:
    row = conn.execute(
        "select t.typname as type, nullif(a.atttypmod, -1) as dimensions, "
        "(select n2.nspname from pg_extension e join pg_namespace n2 on n2.oid = e.extnamespace where e.extname = 'vector') as extension_schema "
        f"{_COLUMN_FROM} and n.nspname = %s and c.relname = %s and a.attname = %s", (schema, table, column)).fetchone()
    if row is None:
        raise NotFound(f"{schema}.{table}.{column} is not a vector column in this database.", code="column_not_found")
    return row


def generated_name(table: str, column: str, method: str, distance: str) -> str:
    """A deterministic index name, so asking twice for the same index names the same one. Over-long names are shortened with a hash of the full text."""
    full = f"{table}_{column}_{method}_{distance}_idx"
    if len(full) <= NAME_LIMIT and INDEX_NAME.match(full):
        return full
    digest = hashlib.sha256(full.encode()).hexdigest()[:HASH_LENGTH]
    head = re.sub(r"[^a-z0-9_]", "_", full.lower()).lstrip("0123456789")[:NAME_LIMIT - HASH_LENGTH - 1] or "vector_idx"
    return f"{head}_{digest}"


def _checked(req: IndexRequest, col: dict[str, Any]) -> tuple[TypeSpec, dict[str, int], str]:
    """Validate method, distance, dimensions and parameters. Returns the type, the effective parameters and the index name."""
    spec = TYPES.get(col["type"])
    if spec is None:
        raise LakebaseError(f"Indexing {col['type']} columns is not supported here.", code="invalid_parameter")
    if req.method not in METHODS:
        raise LakebaseError(f"The method must be one of: {', '.join(METHODS)}.", code="invalid_parameter")
    if req.method not in spec.max_dimensions:
        raise LakebaseError(f"A {col['type']} column can only use {', '.join(spec.max_dimensions)} indexes, not {req.method}.", code="invalid_parameter")
    if req.distance not in spec.operator_classes:
        raise LakebaseError(f"The distance must be one of: {', '.join(spec.operator_classes)}.", code="invalid_parameter")
    dims = col["dimensions"]
    if dims is None:
        raise LakebaseError(f"{col['type']} without a size cannot be indexed. Change the column to {col['type']}(N) with the number of dimensions first.", code="no_dimensions")
    if dims > spec.max_dimensions[req.method]:
        raise LakebaseError(f"{req.method} indexes {col['type']} columns up to {spec.max_dimensions[req.method]} dimensions, and this column has {dims}.", code="too_many_dimensions")
    params: dict[str, int] = {}
    if req.method == "hnsw":
        if req.lists is not None:
            raise LakebaseError("lists belongs to IVFFlat indexes. HNSW uses m and ef_construction.", code="invalid_parameter")
        m = M_DEFAULT if req.m is None else req.m
        ef = max(EF_DEFAULT, EF_PER_M * m) if req.ef_construction is None else req.ef_construction
        if not M_RANGE[0] <= m <= M_RANGE[1]:
            raise LakebaseError(f"m must be between {M_RANGE[0]} and {M_RANGE[1]}.", code="invalid_parameter")
        if not EF_RANGE[0] <= ef <= EF_RANGE[1] or ef < EF_PER_M * m:
            raise LakebaseError(f"ef_construction must be between {EF_RANGE[0]} and {EF_RANGE[1]} and at least {EF_PER_M} times m ({EF_PER_M * m}).", code="invalid_parameter")
        params = {"m": m, "ef_construction": ef}
    else:
        if req.m is not None or req.ef_construction is not None:
            raise LakebaseError("m and ef_construction belong to HNSW indexes. IVFFlat uses lists.", code="invalid_parameter")
        if req.lists is not None and not LISTS_RANGE[0] <= req.lists <= LISTS_RANGE[1]:
            raise LakebaseError(f"lists must be between {LISTS_RANGE[0]} and {LISTS_RANGE[1]}.", code="invalid_parameter")
        params = {"lists": req.lists} if req.lists is not None else {}
    if req.name is not None and not INDEX_NAME.match(req.name):
        raise LakebaseError("An index name uses lower-case letters, digits and underscores only, starts with a letter or underscore (63 characters at most).", code="invalid_name")
    return spec, params, req.name or generated_name(req.table, req.column, req.method, req.distance)


def _rows(conn: psycopg.Connection, schema: str, table: str) -> tuple[int, bool]:
    est = conn.execute("select greatest(c.reltuples, 0)::bigint as n from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = %s and c.relname = %s",
                       (schema, table)).fetchone()["n"]  # type: ignore[index]
    if est > EXACT_COUNT_MAX_ESTIMATE:
        return est, False
    return conn.execute(sql.SQL("select count(*) as n from {}").format(sql.Identifier(schema, table))).fetchone()["n"], True  # type: ignore[index]


def suggested_lists_for(rows: int) -> int:
    """pgvector's rule of thumb for IVFFlat: rows / 1000 up to a million rows, the square root of the rows above that, kept inside the allowed range."""
    lists = max(1, rows // LISTS_ROWS_PER_LIST) if rows <= LISTS_SQRT_ABOVE_ROWS else int(math.sqrt(rows))
    return min(max(lists, LISTS_RANGE[0]), LISTS_RANGE[1])


def recommend(conn: psycopg.Connection, req: IndexRequest, spec: TypeSpec, dims: int, params: dict[str, int]) -> tuple[dict[str, Any], dict[str, int]]:
    """Row count, suggested parameters and plain-language notes. Returns the recommendation and `params` with IVFFlat's lists filled in when it was not given."""
    rows, exact = _rows(conn, req.schema, req.table)
    work_mem = conn.execute("select pg_size_bytes(current_setting('maintenance_work_mem')) as b").fetchone()["b"]  # type: ignore[index]
    suggested_lists = suggested_lists_for(rows)
    if req.method == "ivfflat" and "lists" not in params:
        params = {"lists": suggested_lists}
    notes: list[str] = []
    if rows < SMALL_TABLE_ROWS:
        notes.append(f"The table has {'only ' if exact else 'about '}{rows} rows. Under {SMALL_TABLE_ROWS} rows an exact scan without an index is usually just as fast, and it is exact.")
    if req.method == "ivfflat":
        notes.append(f"lists is {params['lists']}. A good start is rows / {LISTS_ROWS_PER_LIST} up to a million rows and the square root of the rows above that, which is {suggested_lists} here. "
                     f"At query time set ivfflat.probes to about {max(1, int(math.sqrt(params['lists'])))} to balance speed and recall.")
        if rows == 0:
            notes.append("The table is empty. IVFFlat learns its cluster centres from the rows present when it is built, so load the data first, then build it.")
    else:
        notes.append(f"m is {params['m']} and ef_construction is {params['ef_construction']}. Higher values give better recall and a slower, larger build. At query time hnsw.ef_search (40 by default) sets speed against recall.")
    estimate = None
    if spec.element_bytes is not None:
        estimate = rows * (dims * spec.element_bytes + (params.get("m", 0) * GRAPH_BYTES_PER_LINK))
        if estimate > work_mem:
            notes.append(f"Building needs roughly {estimate // (1024 * 1024)} MB and maintenance_work_mem is {work_mem // (1024 * 1024)} MB. The build still works but is much slower. "
                         "Raise maintenance_work_mem for the session first, or expect a long build.")
    if req.concurrently:
        notes.append("CONCURRENTLY lets reads and writes continue during the build but takes longer. If it fails it leaves an invalid index, which the next attempt replaces.")
    else:
        notes.append("Without CONCURRENTLY, writes to the table wait until the build finishes. Reads continue.")
    if rows > LARGE_TABLE_ROWS:
        notes.append(f"For more than {LARGE_TABLE_ROWS // 1_000_000} million rows run the build from psql in a quiet period. This request stops after {INDEX_BUILD_TIMEOUT_MS // 60_000} minutes.")
    return {"rows": rows, "rows_exact": exact, "dimensions": dims, "suggested": {"lists": suggested_lists, "m": M_DEFAULT, "ef_construction": EF_DEFAULT},
            "estimated_build_bytes": estimate, "maintenance_work_mem_bytes": work_mem, "notes": notes}, params


def _statement(req: IndexRequest, col: dict[str, Any], spec: TypeSpec, params: dict[str, int], name: str) -> sql.Composed:
    opclass = spec.operator_classes[req.distance]
    ext_schema = col["extension_schema"]
    op = sql.SQL(opclass) if ext_schema == "public" else sql.SQL("{}.{}").format(sql.Identifier(ext_schema), sql.SQL(opclass))
    with_ = sql.SQL(", ").join(sql.SQL("{} = {}").format(sql.SQL(k), sql.Literal(v)) for k, v in params.items())
    return sql.SQL("create index {}if not exists {} on {} using {} ({} {}){}").format(
        sql.SQL("concurrently ") if req.concurrently else sql.SQL(""), sql.Identifier(name), sql.Identifier(req.schema, req.table), sql.SQL(req.method),
        sql.Identifier(req.column), op, sql.SQL(" with ({})").format(with_) if params else sql.SQL(""))


def _existing(conn: psycopg.Connection, schema: str, name: str) -> dict[str, Any] | None:
    """The relation `schema.name` if there is one: its table, method, operator class, options and validity (method is None for a relation that is not an index)."""
    row = conn.execute("select c.relkind from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = %s and c.relname = %s", (schema, name)).fetchone()
    if row is None:
        return None
    found = conn.execute(f"{_INDEX_SELECT} and n.nspname = %s and ic.relname = %s", (list(METHODS), schema, name)).fetchone()
    return found or {"method": None}


def create_index(inst: instances.Instance, database: str | None, req: IndexRequest, dry_run: bool) -> dict[str, Any]:
    """Create an HNSW or IVFFlat index (IF NOT EXISTS: asking again for the same index changes nothing). `dry_run` returns the SQL and the recommendation only."""
    for value, what in ((req.schema, "A schema name"), (req.table, "A table name"), (req.column, "A column name")):
        ident(value, what)  # the catalogue lookup below proves they name a real vector column
    db = database_name(inst, database)
    with lbsql.connect(inst, db, timeout_ms=INDEX_BUILD_TIMEOUT_MS) as conn:
        if _version(conn) is None:
            raise Conflict(f"pgvector is not installed in {db}. Install the vector extension first.", code="not_installed")
        col = _find_column(conn, req.schema, req.table, req.column)
        spec, params, name = _checked(req, col)
        recommendation, params = recommend(conn, req, spec, col["dimensions"], params)
        stmt = _statement(req, col, spec, params, name)
        text = stmt.as_string(conn)
        out: dict[str, Any] = {"database": db, "dry_run": dry_run, "name": name, "schema": req.schema, "table": req.table, "column": req.column, "method": req.method,
                               "parameters": params, "sql": text, "recommendation": recommendation, "created": False, "rebuilt": False, "existing": None}
        if dry_run:
            return out
        existing = _existing(conn, req.schema, name)
        if existing is not None and existing["method"] is None:
            raise Conflict(f"{req.schema}.{name} is already used by something that is not a vector index. Choose another name.", code="name_taken")
        if existing is not None and existing["table"] != req.table:
            raise Conflict(f"{req.schema}.{name} is an index on the table {existing['table']}. Choose another name.", code="name_taken")
        if existing is not None and existing["valid"]:
            out["existing"] = existing
            out["same_definition"] = (existing["method"] == req.method and existing["opclass"] == spec.operator_classes[req.distance] and existing["column"] == req.column
                                      and sorted(existing["options"]) == sorted(f"{k}={v}" for k, v in params.items()))
            return out
        if existing is not None:  # a failed concurrent build left it invalid: replace it
            conn.execute(sql.SQL("drop index {}if exists {}").format(sql.SQL("concurrently ") if req.concurrently else sql.SQL(""), sql.Identifier(req.schema, name)))
            out["rebuilt"] = True
        conn.execute(stmt)
        out["created"] = True
        return out


def drop_index(inst: instances.Instance, database: str | None, schema: str, name: str, confirm: str, concurrently: bool) -> dict[str, Any]:
    """Drop one HNSW or IVFFlat index (never any other kind of relation). `confirm` must equal the name; an index that is already gone answers `dropped: false`."""
    ident(schema, "A schema name")
    ident(name, "An index name")
    if confirm != name:
        raise LakebaseError(f"Type the index name ({name}) to confirm.", code="confirmation_required")
    db = database_name(inst, database)
    with lbsql.connect(inst, db, timeout_ms=INDEX_BUILD_TIMEOUT_MS) as conn:
        existing = _existing(conn, schema, name)
        if existing is None:
            return {"database": db, "schema": schema, "name": name, "dropped": False}
        if existing["method"] is None:
            raise Conflict(f"{schema}.{name} is not a vector index, so it is not dropped here.", code="not_a_vector_index")
        conn.execute(sql.SQL("drop index {}if exists {}").format(sql.SQL("concurrently ") if concurrently else sql.SQL(""), sql.Identifier(schema, name)))
    return {"database": db, "schema": schema, "name": name, "dropped": True}
