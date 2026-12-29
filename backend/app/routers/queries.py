# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from starlette.concurrency import run_in_threadpool

from app.ai.gateway import GatewayError, chat
from app.auth import rbac
from app.pagination_routes import paged
from app.routers.ml_permissions import require_level
from app.routers.settings import current_principal
from app.routers.sql import ParamValue
from app.stores import history, queries as store, workspace

router = APIRouter(prefix="/api/queries", tags=["queries"])

T = TypeVar("T")

USAGE_WINDOW_DAYS = 30
MAX_TAGS = 20
SORTS = ("relevance", "name", "modified", "created")


def _clean_tags(tags: list[str]) -> list[str]:
    out: list[str] = []
    for t in tags:
        t = t.strip()
        if not t:
            continue
        if len(t) > 50:
            raise HTTPException(status_code=400, detail="A tag can have at most 50 characters")
        if t.lower() not in (x.lower() for x in out):
            out.append(t)
    if len(out) > MAX_TAGS:
        raise HTTPException(status_code=400, detail=f"A query can have at most {MAX_TAGS} tags")
    return out


class QueryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    statement: str
    engine: str | None = None
    schema_name: str | None = None
    parameters: dict[str, ParamValue] = {}
    tags: list[str] = []
    parent_id: str | None = None  # folder to create the query in (`home` is the caller's own home); default: the caller's home


class QueryPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    statement: str | None = None
    engine: str | None = None
    schema_name: str | None = None
    parameters: dict[str, ParamValue] | None = None
    favorite: bool | None = None
    tags: list[str] | None = None


def _iso(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) - delta).isoformat(timespec="milliseconds")


@router.get("", **paged("items", ident=("id",)))
def list_queries(search: str | None = None, owner: list[str] | None = Query(None), favorite: bool = False,
                 modified_within_days: int | None = Query(None, ge=1),
                 modified_within_hours: int | None = Query(None, ge=1),
                 tag: list[str] | None = Query(None),
                 sort: str = Query("relevance"), direction: str = Query("desc", pattern="^(asc|desc)$"), p: dict[str, Any] = Depends(current_principal)):
    if sort not in SORTS:
        raise HTTPException(status_code=400, detail=f"sort must be one of {', '.join(SORTS)}")
    since = None
    if modified_within_hours:
        since = _iso(timedelta(hours=modified_within_hours))
    elif modified_within_days:
        since = _iso(timedelta(days=modified_within_days))
    decided: dict[str, bool] = {}  # the list, its creators and its tags each ask about every query: one resolver answer per query per request

    def keep(_kind: str, query_id: str) -> bool:
        if query_id not in decided:
            decided[query_id] = rbac.can_object(p["id"], "query", query_id, "CAN_VIEW")
        return decided[query_id]

    with rbac.bulk():  # one resolver, answered from four queries instead of one or more per row
        items = store.list_all(text=search, owner=owner, favorite=favorite, modified_since=since, tags=tag, sort=sort, descending=direction == "desc", keep=keep, user=p["username"])
        owners, tags = store.owners(keep), store.all_tags(keep)  # only creators and tags of queries the caller may see
    counts = history.run_counts([q["statement"] for q in items], _iso(timedelta(days=USAGE_WINDOW_DAYS)))
    for q in items:
        q["usage"] = counts.get(q["statement"], 0)
    return {"items": items, "owners": owners, "tags": tags}


def _guard(fn: Callable[[], T]) -> T:
    try:
        return fn()
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e.args[0]) if e.args else "not found")
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("", status_code=201)
def create_query(body: QueryCreate, p: dict[str, Any] = Depends(current_principal)):
    parent = workspace.resolve_home(p["username"], body.parent_id)
    if parent:
        require_level(p, "folder", parent, "CAN_EDIT")
    return _guard(lambda: store.create(
        name=body.name.strip(), statement=body.statement, engine=body.engine, schema_name=body.schema_name,
        parameters={k: v.model_dump() for k, v in body.parameters.items()}, owner=p["username"],
        tags=_clean_tags(body.tags), parent_id=parent))


@router.get("/{query_id}")
def get_query(query_id: str, opened: bool = Query(False, alias="open", description="Count this read as opening the query in the editor (Recents, Popular)"),
              p: dict[str, Any] = Depends(current_principal)):
    require_level(p, "query", query_id, "CAN_VIEW")
    q = store.get(query_id, p["username"], opened=opened)
    if q is None:
        raise HTTPException(status_code=404, detail="Query not found")
    return q


@router.patch("/{query_id}")
def update_query(query_id: str, body: QueryPatch, p: dict[str, Any] = Depends(current_principal)):
    fields = body.model_dump(exclude_unset=True)
    require_level(p, "query", query_id, "CAN_VIEW" if set(fields) == {"favorite"} else "CAN_EDIT")  # a star is the caller's own flag, not an edit
    if "name" in fields:
        if fields["name"] is None or not fields["name"].strip():
            raise HTTPException(status_code=400, detail="Name must not be empty")
        fields["name"] = fields["name"].strip()
    for key in ("statement", "favorite", "parameters"):
        if key in fields and fields[key] is None:
            raise HTTPException(status_code=400, detail=f"{key} must not be null")
    if "tags" in fields:
        if fields["tags"] is None:
            raise HTTPException(status_code=400, detail="tags must not be null")
        fields["tags"] = _clean_tags(fields["tags"])
    q = _guard(lambda: store.update(query_id, fields, p["username"]))
    if q is None:
        raise HTTPException(status_code=404, detail="Query not found")
    return q


@router.delete("/{query_id}")
def delete_query(query_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Moves the query to the workspace Trash; it is deleted for good from there."""
    require_level(p, "query", query_id, "CAN_EDIT")
    if not _guard(lambda: store.delete(query_id)):
        raise HTTPException(status_code=404, detail="Query not found")
    return {"ok": True}


@router.post("/{query_id}/summarize")
async def summarize_query(query_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Plain-language description of what a saved query does, written by the configured AI model."""
    require_level(p, "query", query_id, "CAN_VIEW")
    q = await run_in_threadpool(store.get, query_id)
    if q is None:
        raise HTTPException(status_code=404, detail="Query not found")
    messages = [
        {"role": "system", "content": "You explain SQL to analysts. Describe what the query returns and where the data "
         "comes from in at most three short sentences of plain prose. No code blocks, no lists, no preamble."},
        {"role": "user", "content": q["statement"][:12000]},
    ]
    try:
        reply = await chat("sql_assistant", messages, temperature=0.1, max_tokens=300, source="query-summary", timeout=120)
    except GatewayError as e:
        raise HTTPException(status_code=502, detail=str(e))
    return {"summary": reply["content"].strip(), "model": reply["model"]}
