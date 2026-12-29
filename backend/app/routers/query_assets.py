# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app import pagination as pg
from app.auth import rbac
from app.pagination_routes import paged
from app.routers.ml_permissions import require_level
from app.routers.settings import current_principal
from app.stores import queries, query_assets as store

router = APIRouter(prefix="/api/query-assets", tags=["queries"])

VizType = Literal[
    "bar", "line", "area", "pie", "scatter", "bubble", "histogram", "heatmap", "counter",
    "box", "cohort", "combo", "funnel", "map", "pivot", "sankey", "sunburst", "wordcloud",
]


class VizCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    type: VizType
    config: dict[str, Any] = {}


class VizPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    type: VizType | None = None
    config: dict[str, Any] | None = None


class CommentCreate(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


class VersionCreate(BaseModel):
    statement: str


class ComputeBody(BaseModel):
    choice: str = Field(min_length=1, max_length=200)


def _require_query(query_id: str, p: dict[str, Any], needed: str) -> None:
    """403 unless `p` holds `needed` on the query (it inherits the access list of its folder; an unknown id answers like a private one), then 404 for an unknown query."""
    require_level(p, "query", query_id, needed)
    if queries.get(query_id) is None:
        raise HTTPException(status_code=404, detail="Query not found")


@router.get("/{query_id}/visualizations", **paged(None, ident=("id",)))
def list_visualizations(query_id: str, p: dict[str, Any] = Depends(current_principal)):
    _require_query(query_id, p, "CAN_VIEW")
    return store.list_visualizations(query_id)


@router.post("/{query_id}/visualizations", status_code=201)
def create_visualization(query_id: str, body: VizCreate, p: dict[str, Any] = Depends(current_principal)):
    _require_query(query_id, p, "CAN_EDIT")
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name must not be empty")
    return store.create_visualization(query_id, name, body.type, body.config)


@router.patch("/{query_id}/visualizations/{viz_id}")
def update_visualization(query_id: str, viz_id: str, body: VizPatch, p: dict[str, Any] = Depends(current_principal)):
    _require_query(query_id, p, "CAN_EDIT")
    fields = body.model_dump(exclude_unset=True)
    for key in ("name", "type", "config"):
        if key in fields and fields[key] is None:
            raise HTTPException(status_code=400, detail=f"{key} must not be null")
    if "name" in fields:
        fields["name"] = fields["name"].strip()
        if not fields["name"]:
            raise HTTPException(status_code=400, detail="Name must not be empty")
    viz = store.update_visualization(query_id, viz_id, fields)
    if viz is None:
        raise HTTPException(status_code=404, detail="Visualization not found")
    return viz


@router.delete("/{query_id}/visualizations/{viz_id}")
def delete_visualization(query_id: str, viz_id: str, p: dict[str, Any] = Depends(current_principal)):
    _require_query(query_id, p, "CAN_EDIT")
    if not store.delete_visualization(query_id, viz_id):
        raise HTTPException(status_code=404, detail="Visualization not found")
    return {"ok": True}


@router.get("/{query_id}/comments", **paged(None, ident=("id",)))
def list_comments(query_id: str, p: dict[str, Any] = Depends(current_principal)):
    _require_query(query_id, p, "CAN_VIEW")
    return store.list_comments(query_id)


@router.post("/{query_id}/comments", status_code=201)
def add_comment(query_id: str, body: CommentCreate, p: dict[str, Any] = Depends(current_principal)):
    _require_query(query_id, p, "CAN_VIEW")
    text = body.body.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Comment must not be empty")
    return store.add_comment(query_id, p["username"], text)


@router.delete("/{query_id}/comments/{comment_id}")
def delete_comment(query_id: str, comment_id: str, p: dict[str, Any] = Depends(current_principal)):
    _require_query(query_id, p, "CAN_VIEW")
    comment = store.get_comment(query_id, comment_id)
    if comment is None:
        raise HTTPException(status_code=404, detail="Comment not found")
    if comment["author"] != p["username"] and not rbac.has_permission(p["id"], "admin.manage"):
        raise HTTPException(status_code=403, detail="Only the author or an administrator can delete a comment")
    store.delete_comment(query_id, comment_id)
    return {"ok": True}


@router.get("/{query_id}/versions", **paged(None, mode="native"))
def list_versions(request: Request, response: Response, query_id: str, p: dict[str, Any] = Depends(current_principal)):
    _require_query(query_id, p, "CAN_VIEW")
    pager = pg.from_request(request, default=100, maximum=500)
    if not pager.active:
        return store.list_versions(query_id)
    after = pg.sql_after(["id"], pager)  # newest first by id: a snapshot saved while someone pages never shifts a page
    rows = store.list_versions(query_id, pager.size + 1, before=int(after[1][0]) if after[1] else None)
    page, token = pg.keyset_finish(pager, rows, lambda r: [r["id"]])
    if token:
        response.headers[pg.NEXT_HEADER] = token
    return page


@router.get("/{query_id}/versions/{version_id}")
def get_version(query_id: str, version_id: int, p: dict[str, Any] = Depends(current_principal)):
    _require_query(query_id, p, "CAN_VIEW")
    v = store.get_version(query_id, version_id)
    if v is None:
        raise HTTPException(status_code=404, detail="Version not found")
    return v


@router.post("/{query_id}/versions")
def add_version(query_id: str, body: VersionCreate, p: dict[str, Any] = Depends(current_principal)):
    _require_query(query_id, p, "CAN_EDIT")
    return {"version": store.add_version(query_id, body.statement, p["username"])}


@router.delete("/{query_id}/versions")
def clear_versions(query_id: str, p: dict[str, Any] = Depends(current_principal)):
    _require_query(query_id, p, "CAN_EDIT")
    store.clear_versions(query_id)
    return {"ok": True}


@router.get("/{query_id}/compute")
def get_compute(query_id: str, p: dict[str, Any] = Depends(current_principal)):
    _require_query(query_id, p, "CAN_VIEW")
    return {"choice": store.get_compute(query_id)}


@router.put("/{query_id}/compute")
def set_compute(query_id: str, body: ComputeBody, p: dict[str, Any] = Depends(current_principal)):
    _require_query(query_id, p, "CAN_EDIT")
    store.set_compute(query_id, body.choice)
    return {"choice": body.choice}
