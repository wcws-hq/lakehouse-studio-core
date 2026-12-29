# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app import pagination as pg
from app.pagination_routes import paged

from app.routers.settings import current_principal
from app.stores import history as store

router = APIRouter(prefix="/api/history", tags=["history"])


@router.get("", **paged("items", mode="native", default=100, maximum=500))
def list_history(
    request: Request,
    search: str | None = None,
    status: list[str] | None = Query(None),
    engine: list[str] | None = Query(None),
    source: list[str] | None = Query(None),
    user: list[str] | None = Query(None),
    statement_type: list[str] | None = Query(None),
    statement_id: str | None = None,
    min_duration_ms: int | None = Query(None, ge=0),
    max_duration_ms: int | None = Query(None, ge=0),
    since: str | None = None,
    until: str | None = None,
    uses_ai: bool = False,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    p: dict[str, Any] = Depends(current_principal),
):
    only_user = store.visible_user(p)
    pager = pg.from_request(request, default=100, maximum=500, exclusive=("offset",))
    if pager.active:  # page_size / page_token: newest first by (started_at, id), so statements recorded while someone pages never shift a page
        after = pg.sql_after(["started_at", "id"], pager)
        rows, total = store.search(
            text=search, status=status, engine=engine, source=source, user=user, statement_id=statement_id,
            min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms, since=since, until=until, statement_type=statement_type, limit=pager.size + 1, offset=0,
            only_user=only_user, uses_ai=uses_ai, after=after)
        items, token = pg.keyset_finish(pager, rows, lambda r: [r["started_at"], r["id"]])
        return {"items": items, "total": total, "facets": store.facets(only_user), **({pg.NEXT_TOKEN: token} if token else {})}
    items, total = store.search(
        text=search, status=status, engine=engine, source=source, user=user, statement_id=statement_id,
        min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms, since=since, until=until, statement_type=statement_type, limit=limit, offset=offset,
        only_user=only_user, uses_ai=uses_ai)
    return {"items": items, "total": total, "facets": store.facets(only_user)}


@router.get("/{statement_id}")
def get_history_item(statement_id: str, p: dict[str, Any] = Depends(current_principal)):
    item = store.get(statement_id, store.visible_user(p))
    if item is None:
        raise HTTPException(status_code=404, detail="Statement not found")
    return item
