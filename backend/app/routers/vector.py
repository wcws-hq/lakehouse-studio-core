# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""AI Search: vector indexes over warehouse tables and uploaded documents (LanceDB). Used by the AI Search page, agents and the MCP server.

An index belongs to the person who made it (`ml.set_owner`), who holds CAN_MANAGE; administrators manage every index; anyone else holds only what its access list gives.
CAN_VIEW lists it, CAN_USE searches it and reads its documents and preview, CAN_EDIT syncs it and adds or removes documents, CAN_MANAGE deletes it and decides who else has
access. An index built from a table also needs read access to that table for everything that returns its rows (`vindex.require_table`), so the index never widens the table's grants.
"""
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from app import pagination as pg
from app import workers
from app.auth import rbac
from app.ops import quotas
from app.pagination_routes import bounded, paged
from app.routers.ml_permissions import require_visible
from app.routers.settings import audit, require
from app.stores import ml as ml_store
from app.vector import embedding, index as vindex

KIND = "vector-index"


@asynccontextmanager
async def _lifespan(_: Any) -> AsyncIterator[None]:
    if workers.is_primary():
        vindex.recover()
    yield


router = APIRouter(prefix="/api/vector", tags=["vector"], lifespan=_lifespan)


read = require("catalog.read")
write = require("catalog.write")


def _fail(e: vindex.IndexOpError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=str(e))


def _index(name: str, p: dict[str, Any], needed: str) -> dict[str, Any]:
    """The index, 404 when it does not exist or the caller cannot see it, 403 when they can see it but lack `needed`."""
    try:
        idx = vindex.get(name)
    except vindex.IndexOpError as e:
        raise _fail(e) from e
    require_visible(p, KIND, name, needed, f"Index '{name}' not found")
    return idx


@router.get("/embedding-models", **bounded("enabled AI Gateway embedding models plus local Ollama embedding models: an admin-managed set, not user data"))
def embedding_models(p: dict[str, Any] = Depends(read)):
    opts = embedding.options()
    return {"ready": bool(opts), "default": embedding.default_choice(), "options": opts}


@router.get("/indexes", **paged("items", ident=("name",)))
def list_indexes(p: dict[str, Any] = Depends(read)):
    from app.stores import vector as store
    items = vindex.visible(store.list_indexes())
    seen = rbac.visible(p["id"], KIND, [i["name"] for i in items])
    return {"items": [i for i in items if i["name"] in seen]}


@router.get("/indexes/{name}")
def get_index(name: str, p: dict[str, Any] = Depends(read)):
    try:
        idx = _index(name, p, "CAN_VIEW")
        vindex.require_table(idx, "CAN_VIEW")
        return idx
    except vindex.IndexOpError as e:
        raise _fail(e) from e


class TableSource(BaseModel):
    kind: Literal["table"]
    engine: str
    schema_name: str = Field(alias="schema")
    table: str
    text_column: str
    id_column: str | None = None
    metadata_columns: list[str] = []


class DocSource(BaseModel):
    kind: Literal["documents"]


class IndexIn(BaseModel):
    name: str
    description: str = Field("", max_length=1000)
    source: TableSource | DocSource
    embedding_model: str = "auto"
    hybrid: bool = True
    chunk_size: int = 800
    chunk_overlap: int = 100


@router.post("/indexes", status_code=202)
async def create_index(body: IndexIn, p: dict[str, Any] = Depends(write)):
    try:
        src = body.source
        source = ({"kind": "table", "engine": src.engine, "schema": src.schema_name, "table": src.table, "text_column": src.text_column,
                   "id_column": src.id_column, "metadata_columns": src.metadata_columns} if isinstance(src, TableSource) else {"kind": "documents"})
        idx = await vindex.create(name=body.name, description=body.description, source=source,
                                  embedding_model=body.embedding_model, hybrid=body.hybrid, chunk_size=body.chunk_size, chunk_overlap=body.chunk_overlap, user=p["username"])
    except vindex.IndexOpError as e:
        raise _fail(e) from e
    ml_store.set_owner(KIND, body.name, p["username"])
    audit(p, "vector.index.create", "vector-index", body.name, body.name)
    return idx


@router.delete("/indexes/{name}")
async def delete_index(name: str, p: dict[str, Any] = Depends(write)):
    _index(name, p, "CAN_MANAGE")
    try:
        await vindex.delete(name)
    except vindex.IndexOpError as e:
        raise _fail(e) from e
    ml_store.delete_acl(KIND, name)
    audit(p, "vector.index.delete", "vector-index", name, name)
    return {"deleted": name}


@router.post("/indexes/{name}/sync", status_code=202)
async def sync_index(name: str, p: dict[str, Any] = Depends(write)):
    _index(name, p, "CAN_EDIT")
    try:
        out = await vindex.sync(name)
    except vindex.IndexOpError as e:
        raise _fail(e) from e
    audit(p, "vector.index.sync", "vector-index", name, name)
    return out


@router.get("/indexes/{name}/documents", **paged("items", mode="native"))
def list_documents(name: str, request: Request, p: dict[str, Any] = Depends(read)):
    """Newest first by (added_at, id). A call without page parameters gets the newest 1000 and a `next_page_token` when there are more."""
    from app.stores import vector as store
    _index(name, p, "CAN_USE")
    pager = pg.from_request(request)
    after = pg.sql_after(["added_at", "id"], pager)
    rows = store.list_documents(name, pager.size + 1, after if after[0] else None)
    items, token = pg.keyset_finish(pager, rows, lambda r: [r["added_at"], r["id"]])
    return {"items": items, **({pg.NEXT_TOKEN: token} if token else {})}


@router.post("/indexes/{name}/documents", status_code=202)
async def upload_document(name: str, file: UploadFile = File(...), p: dict[str, Any] = Depends(write)):
    _index(name, p, "CAN_EDIT")
    quotas.check_storage(file.size or 0)
    data = await file.read(vindex.MAX_UPLOAD + 1)
    try:
        doc = await vindex.add_document(name, file.filename or "document", data)
    except vindex.IndexOpError as e:
        raise _fail(e) from e
    audit(p, "vector.document.add", "vector-index", name, name, {"file": doc["filename"], "bytes": doc["size"]})
    return {"document": {k: doc[k] for k in ("id", "filename", "size", "chunks", "status", "error", "added_at")}}


@router.delete("/indexes/{name}/documents/{doc_id}")
async def delete_document(name: str, doc_id: str, p: dict[str, Any] = Depends(write)):
    _index(name, p, "CAN_EDIT")
    try:
        await vindex.delete_document(name, doc_id)
    except vindex.IndexOpError as e:
        raise _fail(e) from e
    audit(p, "vector.document.delete", "vector-index", name, name, {"document": doc_id})
    return {"deleted": doc_id}


class QueryIn(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    k: int = Field(5, ge=1, le=50)
    mode: Literal["hybrid", "vector", "fulltext"] = "hybrid"
    filter: str | None = Field(None, max_length=1000)


@router.post("/indexes/{name}/query")
async def query_index(name: str, body: QueryIn, p: dict[str, Any] = Depends(read)):
    _index(name, p, "CAN_USE")
    try:
        return await vindex.query(name, body.query, body.k, body.mode, body.filter)
    except vindex.IndexOpError as e:
        raise _fail(e) from e


@router.get("/indexes/{name}/preview", **bounded("a sample: vindex.preview clamps limit to 1..200 rows in code"))
def preview(name: str, limit: int = 20, p: dict[str, Any] = Depends(read)):
    _index(name, p, "CAN_USE")
    try:
        return vindex.preview(name, limit)
    except vindex.IndexOpError as e:
        raise _fail(e) from e
