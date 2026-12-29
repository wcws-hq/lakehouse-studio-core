# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Managed PostgreSQL extensions: the catalogue per database, install, update and drop, the preloaded server libraries with an explicit restart, pg_stat_statements, and
the pgvector index wizard. Reads need a signed-in person (they hold no secrets) except the statement list, which shows what people query; changes need
`engines.manage` and are audited. Logic lives in `app/lakebase/extensions.py` and `app/lakebase/pgvector.py`."""
from contextlib import contextmanager
from typing import Any, Iterator, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import JSONResponse

from app import pagination as pg
from app.lakebase import deps, extensions, pgvector
from app.lakebase.errors import LakebaseError
from app.lakebase.instances import Instance
from app.pagination_routes import paged

router = APIRouter(prefix="/api/lakebase", tags=["lakebase"])

DatabaseQuery = Query(default=None, max_length=63, description="Database to work in; the instance's own when omitted.")


@contextmanager
def _audited(p: dict[str, Any], action: str, inst: Instance, details: dict[str, Any]) -> Iterator[None]:
    """Audit a change as it happens: a failure after validation is recorded as failed, and the error still reaches the caller."""
    try:
        yield
    except LakebaseError as e:
        deps.audit(p, action, inst, {**details, "error": e.message}, outcome="failed")
        raise


class InstallIn(BaseModel):
    name: str = Field(min_length=1, max_length=63)
    database: str | None = Field(default=None, max_length=63)
    schema_name: str | None = Field(default=None, max_length=63, alias="schema")
    model_config = ConfigDict(populate_by_name=True)


class DatabaseIn(BaseModel):
    database: str | None = Field(default=None, max_length=63)


class PreloadIn(BaseModel):
    library: str = Field(min_length=1, max_length=63)
    enabled: bool
    database: str | None = Field(default=None, max_length=63, description="The database pg_cron works in; used only for that library.")


class RestartIn(BaseModel):
    confirm: bool = False


class ResetIn(BaseModel):
    database: str | None = Field(default=None, max_length=63)
    confirm: bool = False


class VectorIndexIn(BaseModel):
    database: str | None = Field(default=None, max_length=63)
    schema_name: str = Field(min_length=1, max_length=63, alias="schema")
    table: str = Field(min_length=1, max_length=63)
    column: str = Field(min_length=1, max_length=63)
    method: Literal["hnsw", "ivfflat"]
    distance: Literal["l2", "ip", "cosine"] = "cosine"
    name: str | None = Field(default=None, min_length=1, max_length=63)
    m: int | None = Field(default=None, ge=1, le=1000)
    ef_construction: int | None = Field(default=None, ge=1, le=100_000)
    lists: int | None = Field(default=None, ge=1, le=10_000_000)
    concurrently: bool = False
    dry_run: bool = False
    model_config = ConfigDict(populate_by_name=True)


# ------------------------------------------------------------------------------------------------------------- overview and catalogue

@router.get("/{instance}/extensions/summary")
def summary(database: str | None = DatabaseQuery, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """Counts for the Overview and Extensions tabs (the instance's own database unless `database` is given); `available: false` with a reason while the instance is stopped or unreachable."""
    return extensions.summary(inst, database)


@router.get("/{instance}/extensions", **paged("items", mode="offset", default=extensions.LIST_LIMIT_DEFAULT, maximum=extensions.LIST_LIMIT_MAX - 1))
def list_extensions(q: str = Query(default="", max_length=100), category: str = Query(default="", max_length=60), state: str = Query(default="", max_length=30),
                    limit: int = Query(default=extensions.LIST_LIMIT_DEFAULT, ge=1, le=extensions.LIST_LIMIT_MAX), offset: int = Query(default=0, ge=0),
                    database: str | None = DatabaseQuery, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """What the server offers and what the database has, with the curated descriptions. A curated extension the server lacks is `not_installed_on_server` with its OS package."""
    return extensions.catalogue(inst, database, q, category, state, limit, offset)


@router.get("/{instance}/extensions/preload")
def preload(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """The libraries the server loads at start, the ones configured for the next start and whether a restart is waiting."""
    return extensions.preload_status(inst)


@router.post("/{instance}/extensions/preload")
def set_preload(body: PreloadIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Add or remove one preloaded library. The server applies it after a restart; libraries configured elsewhere are kept."""
    details = {"library": body.library, "enabled": body.enabled, "database": body.database}
    with _audited(p, "lakebase.extension.preload", inst, details):
        out = extensions.set_preload(inst, body.library, body.enabled, body.database)
    deps.audit(p, "lakebase.extension.preload", inst, details)
    return out


@router.post("/{instance}/extensions/restart")
def restart(body: RestartIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Restart the server so preloaded libraries apply. Connections are dropped. `confirm` must be true."""
    if not body.confirm:
        raise LakebaseError("Confirm the restart: every open connection to this instance is dropped.", code="confirmation_required")
    with _audited(p, "lakebase.extension.restart", inst, {}):
        out = extensions.restart(inst)
    deps.audit(p, "lakebase.extension.restart", inst)
    return out


# ------------------------------------------------------------------------------------------------------------- pgvector

@router.get("/{instance}/extensions/vector/columns", **paged("columns", mode="native", default=pgvector.LIST_LIMIT_DEFAULT, maximum=pgvector.LIST_LIMIT_MAX - 1))
def vector_columns(request: Request, limit: int = Query(default=pgvector.LIST_LIMIT_DEFAULT, ge=1, le=pgvector.LIST_LIMIT_MAX), offset: int = Query(default=0, ge=0),
                   database: str | None = DatabaseQuery, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """The embedding columns of a database, the pgvector version (null when not installed) and what the index wizard offers."""
    pager = pg.from_request(request, default=pgvector.LIST_LIMIT_DEFAULT, maximum=pgvector.LIST_LIMIT_MAX - 1, exclusive=("offset",))
    if pager.active:  # page_size / page_token: by (schema, table, column), the order of the list and unique in a database, so a column added while someone pages never shifts a page
        out = pgvector.columns(inst, database, pager.size + 1, 0, after=pg.sql_after(["schema", "table", "column"], pager)[1] or None)
        page, token = pg.keyset_finish(pager, out["columns"], lambda c: [c["schema"], c["table"], c["column"]])
        return {**out, "columns": page, **({pg.NEXT_TOKEN: token} if token else {})}
    return pgvector.columns(inst, database, limit, offset)


@router.get("/{instance}/extensions/vector/indexes", **paged("indexes", mode="native", default=pgvector.LIST_LIMIT_DEFAULT, maximum=pgvector.LIST_LIMIT_MAX - 1))
def vector_indexes(request: Request, limit: int = Query(default=pgvector.LIST_LIMIT_DEFAULT, ge=1, le=pgvector.LIST_LIMIT_MAX), offset: int = Query(default=0, ge=0),
                   database: str | None = DatabaseQuery, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    pager = pg.from_request(request, default=pgvector.LIST_LIMIT_DEFAULT, maximum=pgvector.LIST_LIMIT_MAX - 1, exclusive=("offset",))
    if pager.active:  # page_size / page_token: by (schema, index name), the order of the list and unique in a database
        out = pgvector.indexes(inst, database, pager.size + 1, 0, after=pg.sql_after(["schema", "name"], pager)[1] or None)
        page, token = pg.keyset_finish(pager, out["indexes"], lambda i: [i["schema"], i["name"]])
        return {**out, "indexes": page, **({pg.NEXT_TOKEN: token} if token else {})}
    return pgvector.indexes(inst, database, limit, offset)


@router.post("/{instance}/extensions/vector/indexes")
def create_vector_index(body: VectorIndexIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Create an HNSW or IVFFlat index. `dry_run: true` returns the exact SQL and a recommendation without changing anything. Asking again for the same index answers `created: false`."""
    req = pgvector.IndexRequest(body.schema_name, body.table, body.column, body.method, body.distance, body.name, body.m, body.ef_construction, body.lists, body.concurrently)
    details = {"database": body.database, "schema": body.schema_name, "table": body.table, "column": body.column, "method": body.method, "distance": body.distance}
    with _audited(p, "lakebase.vector_index.create", inst, details):
        out = pgvector.create_index(inst, body.database, req, body.dry_run)
    if out["created"]:
        deps.audit(p, "lakebase.vector_index.create", inst, {**details, "index": out["name"], "sql": out["sql"], "rebuilt": out["rebuilt"]})
    return out


@router.delete("/{instance}/extensions/vector/indexes/{schema}/{name}")
def drop_vector_index(schema: str, name: str, confirm: str = Query(default="", max_length=63), concurrently: bool = Query(default=False), database: str | None = DatabaseQuery,
                      inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Drop an HNSW or IVFFlat index; the typed name must equal `name`. An index that is already gone answers `dropped: false`."""
    details = {"database": database, "schema": schema, "index": name}
    with _audited(p, "lakebase.vector_index.drop", inst, details):
        out = pgvector.drop_index(inst, database, schema, name, confirm, concurrently)
    if out["dropped"]:
        deps.audit(p, "lakebase.vector_index.drop", inst, details)
    return out


# ------------------------------------------------------------------------------------------------------------- pg_stat_statements

@router.get("/{instance}/extensions/pg_stat_statements/top", **paged("items", mode="offset", default=extensions.STATEMENTS_LIMIT_DEFAULT, maximum=extensions.STATEMENTS_LIMIT_MAX - 1, ident=("query_id",)))
def top_statements(order: Literal["total_time", "mean_time", "calls", "rows"] = "total_time", limit: int = Query(default=extensions.STATEMENTS_LIMIT_DEFAULT, ge=1, le=extensions.STATEMENTS_LIMIT_MAX),
                   offset: int = Query(default=0, ge=0), database: str | None = DatabaseQuery, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """The heaviest statements of a database. Needs `engines.manage` because it shows what people query."""
    return extensions.top_statements(inst, database, order, limit, offset)


@router.post("/{instance}/extensions/pg_stat_statements/reset")
def reset_statements(body: ResetIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Clear the collected statistics of the whole server. `confirm` must be true."""
    details = {"database": body.database}
    with _audited(p, "lakebase.extension.stats_reset", inst, details):
        out = extensions.reset_statements(inst, body.database, body.confirm)
    deps.audit(p, "lakebase.extension.stats_reset", inst, details)
    return out


# ------------------------------------------------------------------------------------------------------------- install, update, drop

@router.post("/{instance}/extensions")
def install(body: InstallIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Install an extension the server offers, with the ones it requires first, in one transaction. Asking again answers `already_installed: true`."""
    details = {"extension": body.name, "database": body.database, "schema": body.schema_name}
    with _audited(p, "lakebase.extension.install", inst, details):
        out = extensions.install(inst, body.database, body.name, body.schema_name)
    if out["created"]:
        deps.audit(p, "lakebase.extension.install", inst, {**details, "created": out["created"]})
    return out


@router.get("/{instance}/extensions/{name}")
def extension_detail(name: str, database: str | None = DatabaseQuery, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """One extension: versions, what installing it would do, and what uses it once it is installed."""
    return extensions.detail(inst, database, name)


@router.post("/{instance}/extensions/{name}/update")
def update(name: str, body: DatabaseIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Update an installed extension to the version the server ships. `updated: false` when it is current."""
    details = {"extension": name, "database": body.database}
    with _audited(p, "lakebase.extension.update", inst, details):
        out = extensions.update(inst, body.database, name)
    if out["updated"]:
        deps.audit(p, "lakebase.extension.update", inst, {**details, "from": out["from_version"], "to": out["version"]})
    return out


@router.delete("/{instance}/extensions/{name}")
def drop(name: str, confirm: str = Query(default="", max_length=63), database: str | None = DatabaseQuery,
         inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Drop an extension with RESTRICT; `confirm` must equal the name. When something uses it the answer is 409 with `dependents`. Already absent answers `dropped: false`."""
    details = {"extension": name, "database": database}
    try:
        with _audited(p, "lakebase.extension.drop", inst, details):
            out = extensions.drop(inst, database, name, confirm)
    except extensions.HasDependents as e:
        return JSONResponse({**deps.body(e.message, e.code), "dependents": e.dependents}, status_code=e.status)
    if out["dropped"]:
        deps.audit(p, "lakebase.extension.drop", inst, details)
    return out
