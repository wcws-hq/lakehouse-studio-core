# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Managed PostgreSQL search: Chinese, Japanese and Korean full-text search for a database. Status, the text columns for the preview's pickers and the tokenizer's version
need a signed-in person (nothing secret); enabling, disabling and the preview need `engines.manage` and are audited, because the preview reads table contents as the
SQL role. Logic lives in `app/lakebase/search.py`."""
from contextlib import contextmanager
from typing import Any, Iterator, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from starlette.responses import JSONResponse

from app.lakebase import deps, extensions, search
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


class EnableIn(BaseModel):
    database: str | None = Field(default=None, max_length=63)


class DisableIn(BaseModel):
    database: str | None = Field(default=None, max_length=63)
    confirm: str = Field(default="", max_length=63, description=f"Must equal {search.SCHEMA}.")


class PreviewIn(BaseModel):
    database: str | None = Field(default=None, max_length=63)
    schema_name: str = Field(min_length=1, max_length=63, alias="schema")
    table: str = Field(min_length=1, max_length=63)
    column: str = Field(min_length=1, max_length=63)
    query: str = Field(min_length=1, max_length=search.QUERY_MAX_CHARS)
    config: Literal["tokenizer_chinese", "tokenizer_japanese", "tokenizer_korean"] = "tokenizer_chinese"
    mode: Literal["plain", "operators"] = "plain"
    limit: int = Field(default=search.PREVIEW_LIMIT_DEFAULT, ge=1, le=search.PREVIEW_LIMIT_MAX)

    model_config = {"populate_by_name": True}


@router.get("/{instance}/search")
def status(database: str | None = DatabaseQuery, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """Whether CJK search is enabled in a database (the instance's own unless `database` is given), its version, a newer one shipped with this application, and the configurations."""
    return search.status(inst, database)


@router.get("/{instance}/search/columns", **paged("columns", mode="offset", default=search.LIST_LIMIT_DEFAULT, maximum=search.LIST_LIMIT_MAX - 1))
def columns(limit: int = Query(default=search.LIST_LIMIT_DEFAULT, ge=1, le=search.LIST_LIMIT_MAX), offset: int = Query(default=0, ge=0), database: str | None = DatabaseQuery,
            inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """The text columns of a database's tables, for choosing what to search."""
    return search.columns(inst, database, limit, offset)


@router.post("/{instance}/search/enable")
def enable(body: EnableIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Install the tokenizer functions in a database, or replace them by the version this application ships. Asking again answers `action: already_current`."""
    details = {"database": body.database, "version": search.VERSION}
    with _audited(p, "lakebase.search.enable", inst, details):
        out = search.enable(inst, body.database)
    if out["action"] != "already_current":
        deps.audit(p, "lakebase.search.enable", inst, {**details, "action": out["action"]})
    return out


@router.post("/{instance}/search/disable")
def disable(body: DisableIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Drop the tokenizer schema; `confirm` must be `lakebase_tokenizer`. A generated column or index that uses it makes the answer 409 with `dependents`. Not installed answers `dropped: false`."""
    details = {"database": body.database}
    try:
        with _audited(p, "lakebase.search.disable", inst, details):
            out = search.disable(inst, body.database, body.confirm)
    except extensions.HasDependents as e:
        deps.audit(p, "lakebase.search.disable", inst, {**details, "error": e.message}, outcome="failed")
        return JSONResponse({**deps.body(e.message, e.code), "dependents": e.dependents}, status_code=e.status)
    if out["dropped"]:
        deps.audit(p, "lakebase.search.disable", inst, details)
    return out


@router.post("/{instance}/search/preview")
def preview(body: PreviewIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Search one text column and return the best rows (`ts_rank`), at most `limit`. Reads as the SQL role in a read-only session, so a table it may not read answers 403 `permission_denied`.
    It reads table contents, so it needs `engines.manage`; the audit row names the table and column, never the search text."""
    details = {"database": body.database, "schema": body.schema_name, "table": body.table, "column": body.column, "config": body.config, "mode": body.mode}
    with _audited(p, "lakebase.search.preview", inst, details):
        out = search.preview(inst, body.database, body.schema_name, body.table, body.column, body.query, body.config, body.mode, body.limit)
    deps.audit(p, "lakebase.search.preview", inst, {**details, "rows": len(out["rows"])})
    return out
