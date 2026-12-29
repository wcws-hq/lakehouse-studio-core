# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import asyncio
import json
import logging
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, AsyncIterator, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StringConstraints, field_validator
from starlette.concurrency import run_in_threadpool

from app import diagnostics, workers
from app import pagination as pg
from app.ai import context, vyx_pipeline, vyx_spec
from app.ai.gateway import configured_aliases
from app.ai.governance import enforce
from app.ai.governance.scope import AiScope, ai_scope
from app.engines import EngineError, engine_names, get_engine
from app.env import runtime as env_runtime
from app.auth import permissions, rbac
from app.governance import rewrite
from app.governance.context import identity_of
from app.pagination_routes import bounded, paged
from app.routers.settings import audit, current_principal
from app.stores import vyx as store
from app.stores import ml as ml_store

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/vyx", tags=["vyx"])

MAX_TABLES = 30
ACL_KIND = "vyx-space"
LEVELS = permissions.LEVELS[ACL_KIND]
CERTIFICATIONS = ("", "certified", "deprecated")
SAMPLE_ROWS = 10


class Parameter(BaseModel):
    name: str = Field(max_length=40)
    type: Literal["string", "number", "date"] = "string"
    default: str = Field("", max_length=200)
    description: str = Field("", max_length=200)


class Example(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    sql: str = Field(min_length=1, max_length=20000)
    parameters: list[Parameter] = Field([], max_length=vyx_spec.MAX_PARAMS)
    usage_guidance: str = Field("", max_length=500)


class SqlExpression(BaseModel):
    id: str | None = Field(None, max_length=40)
    kind: Literal["measure", "filter", "dimension"]
    name: str = Field(min_length=1, max_length=80)
    sql: str = Field(min_length=1, max_length=2000)
    synonyms: list[str] = Field([], max_length=10)
    description: str = Field("", max_length=300)


class JoinSpec(BaseModel):
    id: str | None = Field(None, max_length=40)
    left: str = Field(min_length=3, max_length=200)
    right: str = Field(min_length=3, max_length=200)
    condition: str = Field(min_length=1, max_length=1000)
    note: str = Field("", max_length=300)


def _name(v: str | None) -> str | None:
    if v is None:
        return None
    name = " ".join(v.split())
    if not name:
        raise ValueError("A name is required")
    return name


_Question = Annotated[str, StringConstraints(max_length=500)]


class SpaceIn(BaseModel):
    name: str | None = Field(None, max_length=120)
    description: str = Field("", max_length=1000)
    engine: str
    tables: list[tuple[str, str]] = Field(min_length=1, max_length=MAX_TABLES)
    instructions: str = Field("", max_length=8000)
    sample_questions: list[_Question] = Field([], max_length=12)
    example_sqls: list[Example] = Field([], max_length=20)
    sql_expressions: list[SqlExpression] = Field([], max_length=vyx_spec.MAX_EXPRESSIONS)
    join_specs: list[JoinSpec] = Field([], max_length=vyx_spec.MAX_JOINS)
    model: str | None = None
    allow_writes: bool = False
    summarize: bool = True
    share_groups: bool = False
    row_limit: int = Field(500, ge=1, le=10000)
    tags: list[str] = Field([], max_length=20)
    domain: str = Field("", max_length=80)

    _clean_name = field_validator("name")(_name)


class SpacePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    description: str | None = Field(None, max_length=1000)
    engine: str | None = None
    tables: list[tuple[str, str]] | None = Field(None, min_length=1, max_length=MAX_TABLES)
    instructions: str | None = Field(None, max_length=8000)
    sample_questions: list[_Question] | None = Field(None, max_length=12)
    example_sqls: list[Example] | None = Field(None, max_length=20)
    sql_expressions: list[SqlExpression] | None = Field(None, max_length=vyx_spec.MAX_EXPRESSIONS)
    join_specs: list[JoinSpec] | None = Field(None, max_length=vyx_spec.MAX_JOINS)
    model: str | None = None
    clear_model: bool = False
    allow_writes: bool | None = None
    summarize: bool | None = None
    share_groups: bool | None = None
    row_limit: int | None = Field(None, ge=1, le=10000)
    favorite: bool | None = None
    tags: list[str] | None = Field(None, max_length=20)
    certification: Literal["", "certified", "deprecated"] | None = None
    domain: str | None = Field(None, max_length=80)

    _clean_name = field_validator("name")(_name)


# ---------- access ----------

def _restricted(space_id: str) -> bool:
    """Sharing is switched on once someone is granted access or an allow rule exists."""
    return rbac.acl_restricted(ACL_KIND, space_id)


def _allowed(space: dict[str, Any], p: dict[str, Any], needed: str) -> bool:
    """The resolver's decision: the owner and administrators hold every level; a space nobody was added to lets every signed-in user ask questions (CAN_RUN) but
    not edit, share or delete it; once sharing is on, only the listed users and groups, each at their level; deny rules apply to everyone but administrators."""
    return rbac.can_object(p["id"], ACL_KIND, space["id"], needed)


def _level(space: dict[str, Any], p: dict[str, Any]) -> str | None:
    """The strongest level `p` holds on the space, or None."""
    return next((lv for lv in reversed(LEVELS) if _allowed(space, p, lv)), None)


def _require(space: dict[str, Any], p: dict[str, Any], needed: str) -> None:
    if not _allowed(space, p, needed):
        audit(p, "vyx.access.denied", "vyx_space", space["id"], space["name"], {"needed": needed}, outcome="denied")
        raise HTTPException(status_code=403, detail=f"requires {needed} on this Vyx space")


def _space_or_404(space_id: str, p: dict[str, Any] | None = None, needed: str = "CAN_VIEW") -> dict[str, Any]:
    space = store.get_space(space_id)
    if space is None:
        raise HTTPException(status_code=404, detail="Vyx space not found")
    if p is not None:
        if not _allowed(space, p, "CAN_VIEW"):
            raise HTTPException(status_code=404, detail="Vyx space not found")  # a space the person cannot see answers like a missing one
        _require(space, p, needed)
    return space


def require_space(space_id: str, p: dict[str, Any], needed: str) -> dict[str, Any]:
    """The space, or 404 when it does not exist and 403 when `p` lacks `needed`. Used by the permissions API for sharing."""
    return _space_or_404(space_id, p, needed)


def _resolve_tables(engine: str, tables: list[tuple[str, str]]) -> list[list[str]]:
    """The tables with the engine's own spelling, duplicates dropped. Raises 400 for engines and tables that do not exist."""
    if engine not in engine_names():
        raise HTTPException(status_code=400, detail=f"Unknown engine: {engine}")
    try:
        have = {(t["schema"].lower(), t["name"].lower()): [t["schema"], t["name"]] for t in context.list_tables(engine)}
    except EngineError as e:
        raise HTTPException(status_code=400, detail=f"Could not list tables on {engine}: {e}")
    missing = [f"{s}.{t}" for s, t in tables if (s.lower(), t.lower()) not in have]
    if missing:
        raise HTTPException(status_code=400, detail=f"Tables not found on {engine}: {', '.join(missing)}")
    out: list[list[str]] = []
    for s, t in tables:
        canonical = have[(s.lower(), t.lower())]
        if canonical not in out:
            out.append(canonical)
    return out


def _check_readable(engine: str, tables: list[list[str]], p: dict[str, Any]) -> None:
    """A space may only be built over tables its author is allowed to read: a data policy that denies the table blocks it."""
    eng = get_engine(engine)
    inner = getattr(eng, "inner", eng)
    ident = identity_of(p)
    blocked: list[str] = []
    for s, t in tables:
        target = f"{context.quote(engine, s)}.{context.quote(engine, t)}"
        try:
            rewrite.plan(f"select * from {target}", inner, engine, ident)
        except rewrite.DataPolicyDenied:
            blocked.append(f"{s}.{t}")
        except EngineError:
            continue
    if blocked:
        audit(p, "vyx.space.denied", "vyx_space", None, None, {"tables": blocked[:10]}, outcome="denied")
        raise HTTPException(status_code=403, detail=f"A data policy denies you access to {', '.join(blocked)}. Remove those tables from the space")


def _check_model(model: str | None) -> None:
    if model and model not in configured_aliases():
        raise HTTPException(status_code=400, detail=f"Model '{model}' is not configured in the AI Gateway")


def _check_unique_name(name: str, exclude: str | None = None) -> None:
    other = store.find_by_name(name)
    if other is not None and other["id"] != exclude:
        raise HTTPException(status_code=409, detail=f"A Vyx space called '{name}' already exists. Pick another name")


def _free_name(base: str) -> str:
    name, n = base[:120], 1
    while store.find_by_name(name) is not None:
        n += 1
        suffix = f" {n}"
        name = f"{base[:120 - len(suffix)]}{suffix}"
    return name


def _clean_knowledge(space: dict[str, Any], *, examples: bool = True, expressions: bool = True, joins: bool = True) -> dict[str, Any]:
    """Validate (and normalise) the example queries, SQL expressions and join instructions of `space` against its tables."""
    out: dict[str, Any] = {}
    try:
        if examples:
            out["example_sqls"] = [vyx_spec.clean_example(space, e, vyx_pipeline.check_sql) for e in space["example_sqls"]]
        if expressions:
            out["sql_expressions"] = vyx_spec.clean_expressions(space, space["sql_expressions"], vyx_pipeline.check_sql)
        if joins:
            out["join_specs"] = vyx_spec.clean_joins(space, space["join_specs"], vyx_pipeline.check_sql)
    except vyx_spec.SpecError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return out


def _check_examples(space: dict[str, Any], examples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The examples validated for `space` (normalised); raises 400 naming the first one that is not valid."""
    return _clean_knowledge({**space, "example_sqls": examples}, expressions=False, joins=False)["example_sqls"]


def _clean_tags(tags: list[str]) -> list[str]:
    seen: list[str] = []
    for t in tags:
        t = " ".join(t.split())[:40]
        if t and t not in seen:
            seen.append(t)
    return seen


def _clean_questions(questions: list[str]) -> list[str]:
    seen: list[str] = []
    for q in questions:
        q = " ".join(q.split())
        if q and q not in seen:
            seen.append(q)
    return seen


@router.get("/tables", **paged("items"))
def tables(engine: str = "duckdb", _p: dict[str, Any] = Depends(current_principal)):
    if engine not in engine_names():
        raise HTTPException(status_code=400, detail=f"Unknown engine: {engine}")
    try:
        return {"items": sorted(context.list_tables(engine), key=lambda t: (t["schema"], t["name"]))}  # a fixed order so pages never repeat or skip a table
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _with_access(space: dict[str, Any], p: dict[str, Any], favorites: set[str] | None = None) -> dict[str, Any]:
    """The space plus how the signed-in user relates to it: `access` is their permission level, `shared_with_me` marks spaces they do not own
    that were shared with them, and `favorite` is their own star."""
    mine = space["owner"] == p["username"]
    level = _level(space, p)
    starred = space["id"] in (favorites if favorites is not None else store.favorites(p["username"]))
    return {**space, "access": level, "favorite": starred, "shared_with_me": not mine and _restricted(space["id"]) and level is not None}


@router.get("/spaces", **paged("items"))
def list_spaces(search: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    out = []
    stars = store.favorites(p["username"])
    for s in store.list_spaces(search, p["username"]):
        s = _with_access(s, p, stars)
        if s["access"] is not None:
            out.append(s)
    out.sort(key=lambda x: (x["updated_at"], x["id"]), reverse=True)  # newest first as the store answers, with the id as tiebreaker so pages are stable
    return {"items": out}


@router.post("/spaces", status_code=201)
def create_space(body: SpaceIn, p: dict[str, Any] = Depends(current_principal)):
    _check_model(body.model)
    tables = _resolve_tables(body.engine, body.tables)
    _check_readable(body.engine, tables, p)
    name = body.name or _free_name("New Vyx space")
    _check_unique_name(name)
    draft = {**body.model_dump(), "name": name, "tables": tables, "tags": _clean_tags(body.tags), "sample_questions": _clean_questions(body.sample_questions)}
    draft.update(_clean_knowledge(draft))
    space = store.create_space(**{**draft, "owner": p["username"]})
    audit(p, "vyx.space.create", "vyx_space", space["id"], space["name"], {"engine": space["engine"], "tables": len(space["tables"])})
    return _with_access(space, p)


@router.get("/spaces/{space_id}")
def get_space(space_id: str, p: dict[str, Any] = Depends(current_principal)):
    return _with_access(_space_or_404(space_id, p), p)


@router.post("/spaces/{space_id}/view")
def mark_viewed(space_id: str, p: dict[str, Any] = Depends(current_principal)):
    _space_or_404(space_id, p)
    store.touch_view(space_id, p["username"])
    return {"viewed": space_id}


def _ident(item: dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in item.items() if k != "id"}, sort_keys=True)


def _diff(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(added, removed) between two lists of knowledge entries."""
    before, after = {_ident(x) for x in old}, {_ident(x) for x in new}
    return [x for x in new if _ident(x) not in before], [x for x in old if _ident(x) not in after]


@router.patch("/spaces/{space_id}")
def patch_space(space_id: str, body: SpacePatch, p: dict[str, Any] = Depends(current_principal)):
    cur = _space_or_404(space_id, p, "CAN_VIEW")
    fields = body.model_dump(exclude_unset=True, exclude={"clear_model", "favorite"})
    nulls = [k for k, v in fields.items() if v is None and k != "model"]
    if nulls:
        raise HTTPException(status_code=400, detail=f"{', '.join(sorted(nulls))} cannot be empty")
    if body.favorite is not None:  # a star is personal: it needs no edit rights and does not count as a change to the space
        store.set_favorite(space_id, p["username"], body.favorite)
    if body.clear_model:
        fields["model"] = None
    if not fields:
        return _with_access(cur, p)
    # Certifying a space and letting it change data are decisions for whoever manages it, not for every editor.
    _require(cur, p, "CAN_MANAGE" if "certification" in fields or (fields.get("allow_writes") and not cur["allow_writes"]) or (fields.get("share_groups") and not cur["share_groups"]) else "CAN_EDIT")
    if "name" in fields:
        _check_unique_name(fields["name"], space_id)
    if "tags" in fields:
        fields["tags"] = _clean_tags(fields["tags"])
    if "sample_questions" in fields:
        fields["sample_questions"] = _clean_questions(fields["sample_questions"])
    if fields.get("model"):
        _check_model(fields["model"])
    merged = {**cur, **fields}
    if "tables" in fields or "engine" in fields:
        fields["tables"] = merged["tables"] = _resolve_tables(merged["engine"], [(s, t) for s, t in merged["tables"]])
        _check_readable(merged["engine"], [t for t in merged["tables"] if t not in cur["tables"] or merged["engine"] != cur["engine"]], p)
    knowledge = ("tables", "engine", "allow_writes", "example_sqls", "sql_expressions", "join_specs")
    if any(k in fields for k in knowledge):
        cleaned = _clean_knowledge(merged)
        fields.update({k: v for k, v in cleaned.items() if k in fields})
    space = store.update_space(space_id, fields)
    changes: dict[str, Any] = {"fields": sorted(fields)}
    for key, action in (("example_sqls", "example"), ("sql_expressions", "expression"), ("join_specs", "join")):
        if key not in fields:
            continue
        added, removed = _diff(cur[key], fields[key])
        changes[action] = {"added": len(added), "removed": len(removed)}
        if key == "example_sqls":
            for kind, items in (("add", added), ("delete", removed)):
                for e in items:
                    audit(p, f"vyx.example.{kind}", "vyx_space", space_id, cur["name"], {"question": e["question"][:120], "parameters": len(e.get("parameters") or [])})
    for key in ("allow_writes", "certification", "model", "row_limit", "summarize", "share_groups", "engine"):
        if key in fields and fields[key] != cur[key]:
            changes[key] = fields[key]
    audit(p, "vyx.space.update", "vyx_space", space_id, cur["name"], changes)
    return _with_access(space, p)  # type: ignore[arg-type]


@router.delete("/spaces/{space_id}")
def delete_space(space_id: str, p: dict[str, Any] = Depends(current_principal)):
    cur = _space_or_404(space_id, p, "CAN_MANAGE")
    store.delete_space(space_id)
    ml_store.delete_acl(ACL_KIND, space_id)
    audit(p, "vyx.space.delete", "vyx_space", space_id, cur["name"])
    return {"deleted": space_id}


@router.post("/spaces/{space_id}/clone", status_code=201)
def clone_space(space_id: str, p: dict[str, Any] = Depends(current_principal)):
    """A copy owned by the caller: same tables, instructions, examples and settings, no conversations and no sharing. Benchmarks come along
    only for people who may see them."""
    src = _space_or_404(space_id, p, "CAN_VIEW")
    _check_readable(src["engine"], src["tables"], p)
    copy = store.create_space(
        name=_free_name(f"Clone of {src['name']}"), description=src["description"], engine=src["engine"], tables=src["tables"], instructions=src["instructions"],
        sample_questions=src["sample_questions"], example_sqls=src["example_sqls"], model=src["model"], allow_writes=src["allow_writes"],
        summarize=src["summarize"], row_limit=src["row_limit"], owner=p["username"], tags=src["tags"], domain=src["domain"],
        sql_expressions=src["sql_expressions"], join_specs=src["join_specs"], share_groups=src["share_groups"])
    if _allowed(src, p, "CAN_EDIT"):
        for b in store.list_benchmarks(space_id):
            store.add_benchmark(copy["id"], b["question"], b["sql"], b["note"])
    audit(p, "vyx.space.clone", "vyx_space", copy["id"], copy["name"], {"from": space_id})
    return _with_access(copy, p)


@router.get("/spaces/{space_id}/tables/{schema}/{table}")
def table_detail(space_id: str, schema: str, table: str, p: dict[str, Any] = Depends(current_principal)):
    """Columns and the first rows of one of the space's tables."""
    space = _space_or_404(space_id, p)
    if not any(s.lower() == schema.lower() and t.lower() == table.lower() for s, t in space["tables"]):
        raise HTTPException(status_code=404, detail="That table is not part of this space")
    try:
        eng = get_engine(space["engine"])
        cols = eng.columns(schema, table)
        target = f"{context.quote(space['engine'], schema)}.{context.quote(space['engine'], table)}"
        res = eng.execute(f"select * from {target} limit {SAMPLE_ROWS}", SAMPLE_ROWS)
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"schema": schema, "name": table, "engine": space["engine"], "columns": cols, "sample": {"columns": res.columns, "rows": json.loads(json.dumps(res.rows, default=str))}}


# ---------- conversations ----------

def _mine(conv: dict[str, Any], p: dict[str, Any]) -> bool:
    """Chats are private to the person who started them (chats made before ownership was recorded have no owner and stay open)."""
    return conv["username"] in ("", p["username"])


def _elevated(space: dict[str, Any], p: dict[str, Any], needed: str) -> bool:
    """Another person's chat is only reachable through an explicit role on the space (administrator, owner or a granted level). The open default of a space
    nobody was added to lets everyone ask questions, but it does not hand out other people's conversations."""
    explicit = rbac.has_permission(p["id"], "admin.manage") or rbac.is_object_owner(p["id"], ACL_KIND, space["id"]) or _restricted(space["id"])
    return explicit and _allowed(space, p, needed)


def _conversation_or_404(conv_id: str, p: dict[str, Any], needed: str = "CAN_RUN", *, write: bool = True) -> dict[str, Any]:
    """The conversation when `p` may use it. Someone else's chat is readable with CAN_EDIT on the space (monitoring) and changeable with CAN_MANAGE;
    otherwise it answers 404, exactly like an id that does not exist."""
    conv = store.get_conversation(conv_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    space = _space_or_404(conv["space_id"], p, needed)
    if not _mine(conv, p) and not _elevated(space, p, "CAN_MANAGE" if write else "CAN_EDIT"):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conv


@router.get("/spaces/{space_id}/conversations", **paged("items", mode="native", default=100, maximum=1000))
def list_conversations(request: Request, space_id: str, limit: int = Query(500, ge=1, le=2000), p: dict[str, Any] = Depends(current_principal)):
    _space_or_404(space_id, p)
    pager = pg.from_request(request, default=100, maximum=1000)
    if pager.active:  # page_size / page_token: only the caller's own chats (filtered in SQL), newest first by (updated_at, id)
        rows = store.list_conversations(space_id, p["username"], pager.size + 1, after=pg.sql_after(["updated_at", "id"], pager))
        items, token = pg.keyset_finish(pager, rows, lambda r: [r["updated_at"], r["id"]])
        return {"items": items, **({pg.NEXT_TOKEN: token} if token else {})}
    return {"items": store.list_conversations(space_id, p["username"], limit)}


@router.get("/conversations/{conv_id}")
def get_conversation(conv_id: str, p: dict[str, Any] = Depends(current_principal)):
    conv = _conversation_or_404(conv_id, p, "CAN_VIEW", write=False)
    mine = _mine(conv, p)
    msgs = store.messages(conv_id) if mine else [store.locked_view(m) for m in store.messages(conv_id, locked_ok=True)]  # someone else's chat: metadata only
    return {**conv, "messages": msgs, "readonly": not mine}


class RenameIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)


@router.patch("/conversations/{conv_id}")
def rename_conversation(conv_id: str, body: RenameIn, p: dict[str, Any] = Depends(current_principal)):
    _conversation_or_404(conv_id, p)
    title = " ".join(body.title.split())
    if not title:
        raise HTTPException(status_code=400, detail="A conversation needs a name")
    return store.rename_conversation(conv_id, title)


def _transcript(conv: dict[str, Any], msgs: list[dict[str, Any]]) -> str:
    lines = [f"# {conv['title']}", ""]
    for m in msgs:
        if m["role"] == "user":
            lines += [f"**You** ({m['created_at']})", "", m["content"], ""]
            continue
        lines += [f"**Vyx** ({m['created_at']})", ""]
        if m["content"]:
            lines += [m["content"], ""]
        if m["sql"]:
            lines += ["```sql", m["sql"], "```", ""]
        if m["row_count"] is not None:
            lines += [f"Returned {m['row_count']} row{'' if m['row_count'] == 1 else 's'}.", ""]
        if m["error"]:
            lines += [f"Error: {m['error']}", ""]
    return "\n".join(lines)


@router.get("/conversations/{conv_id}/export")
def export_conversation(conv_id: str, format: Literal["markdown", "json"] = "markdown", p: dict[str, Any] = Depends(current_principal)):
    """Download one of your own conversations as Markdown or JSON. The AI governance policy of the space can forbid it (403)."""
    conv = _conversation_or_404(conv_id, p, "CAN_VIEW", write=False)
    if not _mine(conv, p):
        raise HTTPException(status_code=404, detail="Conversation not found")  # someone else's chat is metadata only for everyone but its owner
    enforce.require_export([AiScope(space=conv["space_id"])], "the conversations of this Vyx space")
    msgs = store.messages(conv_id)
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", conv["title"]).strip("-")[:60] or "conversation"
    if format == "json":
        body, media, ext = json.dumps({"conversation": conv, "messages": msgs}, default=str, indent=2), "application/json", "json"
    else:
        body, media, ext = _transcript(conv, msgs), "text/markdown; charset=utf-8", "md"
    audit(p, "vyx.conversation.export", "vyx_space", conv["space_id"], None, {"conversation": conv_id, "format": format, "messages": len(msgs)})
    return Response(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}.{ext}"', "Cache-Control": "no-store"})


@router.delete("/conversations/{conv_id}")
async def delete_conversation(conv_id: str, p: dict[str, Any] = Depends(current_principal)):
    _conversation_or_404(conv_id, p)
    await _cancel_answer(conv_id)  # an answer still being written would otherwise try to save into a conversation that is gone
    store.delete_conversation(conv_id)
    return {"deleted": conv_id}


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = None
    mode: Literal["fast", "deep"] = "deep"


_answers: dict[str, asyncio.Task[None]] = {}  # conversation id -> the running answer; the dict also keeps the tasks from being garbage collected


async def _cancel_answer(conv_id: str) -> bool:
    task = _answers.get(conv_id)
    if task is None or task.done():
        return False
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return True


def _sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, default=str)}\n\n"


@router.post("/spaces/{space_id}/chat")
async def chat(space_id: str, body: ChatIn, p: dict[str, Any] = Depends(current_principal)):
    space = _space_or_404(space_id, p, "CAN_RUN")
    if rbac.is_read_only(p["id"]):  # CAN_RUN lets a read-only role ask; the answer never changes data, whatever the space allows its other users
        space = {**space, "allow_writes": False}
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Ask a question first")
    if body.conversation_id:
        conv = store.get_conversation(body.conversation_id)
        if conv is None or conv["space_id"] != space_id or conv["kind"] != "chat" or not _mine(conv, p):
            raise HTTPException(status_code=404, detail="Conversation not found")
        running = _answers.get(conv["id"])
        if running is not None and not running.done():
            raise HTTPException(status_code=409, detail="Vyx is still answering the previous question in this conversation")
    else:
        conv = store.create_conversation(space_id, " ".join(question.split())[:60], p["username"])
    store.touch_view(space_id, p["username"])

    async def pump(queue: asyncio.Queue[dict[str, Any] | None]) -> None:
        try:
            with ai_scope(space=space_id):
                async for event in vyx_pipeline.answer(space, conv["id"], question, mode=body.mode):
                    queue.put_nowait(event)
        except Exception as e:  # noqa: BLE001 - recorded, then left to end the task as before
            diagnostics.capture("server", e, source="sse:vyx-chat")
            raise
        finally:
            queue.put_nowait(None)

    # The answer runs as its own task: a client that navigates away or closes the tab mid-answer must not cancel it, or the turn would
    # be saved without its answer and the chat history would show a question that never got a reply. Stopping is an explicit request.
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    task = asyncio.create_task(pump(queue))
    _answers[conv["id"]] = task
    task.add_done_callback(lambda t, cid=conv["id"]: _answers.pop(cid, None) if _answers.get(cid) is t else None)

    async def stream() -> AsyncIterator[str]:
        yield _sse({"type": "conversation", "conversation": conv})
        while (event := await queue.get()) is not None:
            yield _sse(event)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/conversations/{conv_id}/stop")
async def stop_answer(conv_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Stop the answer being written for this conversation. The question stays, followed by a note that it was stopped."""
    _conversation_or_404(conv_id, p)
    return {"stopped": await _cancel_answer(conv_id)}


class RunIn(BaseModel):
    sql: str = Field(min_length=1, max_length=20000)
    message_id: str | None = None


def _audit_run(p: dict[str, Any], space: dict[str, Any], body: RunIn, outcome: str, **details: Any) -> None:
    audit(p, "vyx.chat.run", "vyx_space", space["id"], space["name"], {"message": body.message_id, **details}, outcome=outcome)


@router.post("/spaces/{space_id}/run")
async def run_edited(space_id: str, body: RunIn, p: dict[str, Any] = Depends(current_principal)):
    """Run SQL the user edited. It goes through the same validation as model-written SQL."""
    space = _space_or_404(space_id, p, "CAN_RUN")
    msg = None
    if body.message_id:
        msg = _message_or_404(body.message_id, p, "CAN_RUN")
        conv = store.get_conversation(msg["conversation_id"])
        if msg["role"] != "assistant" or conv is None or conv["space_id"] != space_id:
            raise HTTPException(status_code=404, detail="Message not found")
    v = await run_in_threadpool(vyx_pipeline.check_sql, space, body.sql)
    if not v.ok:
        _audit_run(p, space, body, "denied", reason=(v.error or "")[:200], statement=v.statement_kind)
        raise HTTPException(status_code=400, detail=v.error)
    gate = vyx_pipeline.write_gate_for(space, v.sql, interactive=True)  # a statement that changes data: pressing Run is the confirmation the policy asks for
    if gate is not None and gate.refused:
        _audit_run(p, space, body, "denied", reason="ai governance policy", statement=v.statement_kind)
        raise HTTPException(status_code=403, detail=gate.message)
    blocked = env_runtime.sql_block_reason(v.sql)
    if blocked:
        _audit_run(p, space, body, "denied", reason="read-only environment", statement=v.statement_kind)
        raise HTTPException(status_code=403, detail=blocked)
    try:
        res = await run_in_threadpool(vyx_pipeline.run_sql, space, v.sql)
    except rewrite.DataPolicyDenied as e:
        _audit_run(p, space, body, "denied", reason="data policy", statement=v.statement_kind)
        raise HTTPException(status_code=403, detail=str(e))
    except EngineError as e:
        _audit_run(p, space, body, "failure", statement=v.statement_kind)
        raise HTTPException(status_code=400, detail=str(e))
    payload = vyx_pipeline.result_payload(res)
    _audit_run(p, space, body, "success", statement=v.statement_kind, rows=payload["row_count"], tables=v.tables, confirmed_write=gate is not None)
    if msg is not None:
        note = f"Ran your edited SQL and got {payload['row_count']:,} row{'' if payload['row_count'] == 1 else 's'}."
        updated = store.update_message_result(msg["id"], sql=v.sql, content=note, error=None, **payload)
        return {"message": updated if _mine(conv, p) else store.locked_view(updated), **payload}
    return payload


class FeedbackIn(BaseModel):
    value: Literal[-1, 0, 1]
    comment: str | None = Field(None, max_length=1000)


def _message_or_404(message_id: str, p: dict[str, Any], needed: str) -> dict[str, Any]:
    msg = store.get_message(message_id, locked_ok=True)
    if msg is None:
        raise HTTPException(status_code=404, detail="Message not found")
    _conversation_or_404(msg["conversation_id"], p, needed)
    return msg


@router.post("/messages/{message_id}/feedback")
def feedback(message_id: str, body: FeedbackIn, p: dict[str, Any] = Depends(current_principal)):
    msg = _message_or_404(message_id, p, "CAN_RUN")
    if msg["role"] != "assistant" or not (msg["sql"] or msg.get("content_locked")) or msg["error"]:
        raise HTTPException(status_code=400, detail="Only answers with a result can be rated")
    comment = (body.comment or "").strip() or None
    updated = store.set_feedback(message_id, body.value or None, comment if body.value == -1 else None)
    conv = store.get_conversation(msg["conversation_id"])
    audit(p, "vyx.feedback", "vyx_space", conv["space_id"] if conv else None, None,
          {"message": message_id, "value": body.value, "comment": bool(comment and body.value == -1), "trusted": msg["trusted"]})
    return updated if conv is not None and _mine(conv, p) else store.locked_view(updated)  # type: ignore[arg-type]


class ReviewIn(BaseModel):
    state: Literal["requested", "reviewed"] | None


@router.post("/messages/{message_id}/review")
def review(message_id: str, body: ReviewIn, p: dict[str, Any] = Depends(current_principal)):
    """The author of an answer may request a review of it (or withdraw the request); editors of the space mark it reviewed or clear the mark."""
    msg = store.get_message(message_id, locked_ok=True)
    if msg is None:
        raise HTTPException(status_code=404, detail="Message not found")
    conv = _conversation_or_404(msg["conversation_id"], p, "CAN_VIEW", write=False)
    space = _space_or_404(conv["space_id"], p, "CAN_VIEW")
    _require(space, p, "CAN_RUN" if _mine(conv, p) and body.state != "reviewed" else "CAN_EDIT")
    if msg["role"] != "assistant":
        raise HTTPException(status_code=400, detail="Only answers can be reviewed")
    updated = store.set_review(message_id, body.state)
    audit(p, "vyx.review", "vyx_space", space["id"], space["name"], {"message": message_id, "state": body.state})
    return updated if _mine(conv, p) else store.locked_view(updated)  # type: ignore[arg-type]


class CertifyIn(BaseModel):
    message_id: str


@router.post("/spaces/{space_id}/examples", status_code=201)
def certify(space_id: str, body: CertifyIn, p: dict[str, Any] = Depends(current_principal)):
    space = _space_or_404(space_id, p, "CAN_EDIT")
    msg = store.get_message(body.message_id, locked_ok=True)
    conv = store.get_conversation(msg["conversation_id"]) if msg else None
    if msg is None or conv is None or conv["space_id"] != space_id:
        raise HTTPException(status_code=404, detail="That answer has no SQL to certify")
    if not _mine(conv, p):
        raise HTTPException(status_code=403, detail="Only the person who asked can certify an answer: the text of a chat is private to its author")
    msg = store.get_message(body.message_id)  # type: ignore[assignment]
    if msg is None or not msg["sql"] or msg["error"] or not msg["question"]:
        raise HTTPException(status_code=404, detail="That answer has no SQL to certify")
    if any(e["sql"].strip() == msg["sql"].strip() for e in space["example_sqls"]):
        raise HTTPException(status_code=409, detail="This SQL is already a certified example")
    if len(space["example_sqls"]) >= 20:
        raise HTTPException(status_code=400, detail="A space holds up to 20 certified examples")
    new = _check_examples(space, [{"question": msg["question"], "sql": msg["sql"]}])
    examples = [*space["example_sqls"], *new]
    updated = store.update_space(space_id, {"example_sqls": examples})
    audit(p, "vyx.example.certify", "vyx_space", space_id, space["name"], {"question": msg["question"][:120], "message": msg["id"]})
    return _with_access(updated, p)  # type: ignore[arg-type]


# ---------- monitoring ----------

MAX_RANGE_DAYS = 400
MONITOR_ROWS = 1000


def _day(value: str | None, default: datetime) -> datetime:
    if not value:
        return default
    try:
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Not a date: {value}")


@router.get("/spaces/{space_id}/monitoring", **bounded("items is cut to MONITOR_ROWS (1000) rows in this handler and `truncated` says when rows were left out"))
def monitoring(space_id: str, start: str | None = None, end: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    """Questions asked in a date range (inclusive, UTC) with the headline counts and the same counts for the equally long range before it."""
    _space_or_404(space_id, p, "CAN_EDIT")
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    last = _day(end, today)
    first = _day(start, last - timedelta(days=29))
    if first > last:
        raise HTTPException(status_code=400, detail="The start date is after the end date")
    if (last - first).days >= MAX_RANGE_DAYS:
        raise HTTPException(status_code=400, detail=f"Pick a range of at most {MAX_RANGE_DAYS} days")
    until = last + timedelta(days=1)
    span = until - first
    rows = store.monitor_rows(space_id, p["username"])

    def within(r: dict[str, Any], a: datetime, b: datetime) -> bool:
        return a <= datetime.fromisoformat(r["created_at"]) < b

    def summary(items: list[dict[str, Any]]) -> dict[str, int]:
        return {"total": len(items), "users": len({r["user"] for r in items if r["user"]}),
                "up": sum(1 for r in items if r["rating"] == "positive"), "down": sum(1 for r in items if r["rating"] == "negative")}

    current = [r for r in rows if within(r, first, until)]
    before = [r for r in rows if within(r, first - span, first)]
    return {"start": first.date().isoformat(), "end": last.date().isoformat(), "summary": summary(current), "previous": summary(before),
            "users": sorted({r["user"] for r in current if r["user"]}), "items": current[:MONITOR_ROWS], "truncated": len(current) > MONITOR_ROWS}


# ---------- benchmarks ----------

MAX_BENCHMARKS = 200
PREVIEW_ROWS = 10


class BenchIn(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    sql: str | None = Field(None, max_length=20000)
    note: str = Field("", max_length=1000)


def _bench_sql(space: dict[str, Any], sql: str | None) -> str | None:
    sql = (sql or "").strip() or None
    if sql:
        v = vyx_pipeline.check_sql(space, sql)
        if not v.ok:
            raise HTTPException(status_code=400, detail=f"The ground truth SQL is not valid for this space: {v.error}")
    return sql


def _bench_fields(space: dict[str, Any], body: BenchIn) -> tuple[str, str | None, str]:
    question = " ".join(body.question.split())
    if not question:
        raise HTTPException(status_code=400, detail="A question is required")
    return question, _bench_sql(space, body.sql), body.note.strip()


@router.get("/spaces/{space_id}/benchmarks", **paged("items"))
def list_benchmarks(space_id: str, p: dict[str, Any] = Depends(current_principal)):
    _space_or_404(space_id, p, "CAN_EDIT")
    return {"items": store.list_benchmarks(space_id)}


@router.post("/spaces/{space_id}/benchmarks", status_code=201)
def add_benchmark(space_id: str, body: BenchIn, p: dict[str, Any] = Depends(current_principal)):
    space = _space_or_404(space_id, p, "CAN_EDIT")
    if len(store.list_benchmarks(space_id)) >= MAX_BENCHMARKS:
        raise HTTPException(status_code=400, detail=f"A space holds up to {MAX_BENCHMARKS} benchmark questions")
    bench = store.add_benchmark(space_id, *_bench_fields(space, body))
    audit(p, "vyx.benchmark.add", "vyx_space", space_id, space["name"], {"benchmark": bench["id"], "question": bench["question"][:120], "ground_truth": bool(bench["sql"])})
    return bench


@router.put("/benchmarks/{bench_id}")
def update_benchmark(bench_id: str, body: BenchIn, p: dict[str, Any] = Depends(current_principal)):
    b = store.get_benchmark(bench_id)
    if b is None:
        raise HTTPException(status_code=404, detail="Benchmark not found")
    space = _space_or_404(b["space_id"], p, "CAN_EDIT")
    bench = store.update_benchmark(bench_id, *_bench_fields(space, body))
    audit(p, "vyx.benchmark.update", "vyx_space", space["id"], space["name"], {"benchmark": bench_id, "question": body.question[:120]})
    return bench


@router.delete("/benchmarks/{bench_id}")
def delete_benchmark(bench_id: str, p: dict[str, Any] = Depends(current_principal)):
    b = store.get_benchmark(bench_id)
    if b is None:
        raise HTTPException(status_code=404, detail="Benchmark not found")
    space = _space_or_404(b["space_id"], p, "CAN_EDIT")
    store.delete_benchmark(bench_id)
    audit(p, "vyx.benchmark.delete", "vyx_space", space["id"], space["name"], {"benchmark": bench_id, "question": b["question"][:120]})
    return {"deleted": bench_id}


class GenerateIn(BaseModel):
    question: str = Field(min_length=1, max_length=500)


@router.post("/spaces/{space_id}/benchmarks/generate")
async def generate_sql(space_id: str, body: GenerateIn, p: dict[str, Any] = Depends(current_principal)):
    """Let Vyx answer the question once, in a throwaway benchmark conversation, and hand back its SQL to use as the ground truth."""
    space = _space_or_404(space_id, p, "CAN_EDIT")
    conv = store.create_conversation(space_id, f"Benchmark draft: {body.question[:50]}", p["username"], kind="benchmark")
    try:
        msg = await _ask(space, conv["id"], " ".join(body.question.split()))
    finally:
        store.delete_conversation(conv["id"])
    if msg is None or not msg.get("sql"):
        raise HTTPException(status_code=400, detail=(msg or {}).get("error") or (msg or {}).get("content") or "Vyx did not return SQL for that question")
    return {"sql": msg["sql"]}


async def _ask(space: dict[str, Any], conv_id: str, question: str) -> dict[str, Any] | None:
    last = None
    with ai_scope(space=space["id"]):
        async for event in vyx_pipeline.answer(space, conv_id, question, via="benchmark"):  # nobody is there to confirm a write, and a run is audited once, not per answer
            if event["type"] == "message":
                last = event["message"]
    return last


def _norm(v: Any) -> Any:
    if isinstance(v, float):
        return round(v, 6)
    if isinstance(v, str):
        return v.strip()
    return v


def _rowset(rows: list[list[Any]], ordered: bool) -> Counter:
    out = []
    for r in rows:
        cells = [_norm(v) for v in json.loads(json.dumps(r, default=str))]
        out.append(tuple(cells) if ordered else tuple(sorted(cells, key=repr)))
    return Counter(out)


def _same_result(a: list[list[Any]], b: list[list[Any]]) -> bool:
    """Row sets match ignoring row order; column order is ignored when the straight comparison fails."""
    return _rowset(a, True) == _rowset(b, True) or _rowset(a, False) == _rowset(b, False)


def _preview(columns: list[Any], rows: list[list[Any]], row_count: int) -> dict[str, Any]:
    """The first rows of a result as shown beside the verdict: {columns: [name], rows, row_count}."""
    names = [c["name"] if isinstance(c, dict) else str(c) for c in columns]
    return {"columns": names, "rows": json.loads(json.dumps(rows[:PREVIEW_ROWS], default=str)), "row_count": row_count}


async def _grade(space: dict[str, Any], bench: dict[str, Any], username: str) -> dict[str, Any]:
    conv = store.create_conversation(space["id"], f"Benchmark: {bench['question'][:50]}", username, kind="benchmark")
    msg = await _ask(space, conv["id"], bench["question"])
    out: dict[str, Any] = {"benchmark_id": bench["id"], "question": bench["question"], "expected_sql": bench["sql"],
                           "generated_sql": (msg or {}).get("sql"), "message_id": (msg or {}).get("id"), "verdict": "error", "detail": ""}
    if msg is not None and msg.get("rows") is not None:
        out["generated_preview"] = _preview(msg.get("columns") or [], msg["rows"], msg.get("row_count") or len(msg["rows"]))
    if msg is None or msg.get("error") or not msg.get("sql") or msg.get("rows") is None:
        out["detail"] = (msg or {}).get("error") or (msg or {}).get("content") or "Vyx did not return a query for this question"
        return out
    if not bench["sql"]:
        return {**out, "verdict": "manual", "detail": "No ground truth SQL, review the answer by hand"}
    try:
        v = await run_in_threadpool(vyx_pipeline.check_sql, space, bench["sql"])
        if not v.ok:
            raise EngineError(v.error or "invalid SQL")
        expected = await run_in_threadpool(vyx_pipeline.run_sql, space, v.sql)
    except EngineError as e:
        return {**out, "detail": f"The ground truth SQL failed: {e}"}
    out["expected_preview"] = _preview(expected["columns"], expected["rows"], expected["row_count"])
    capped = " (both results are cut at the row limit of the space, so only the first rows were compared)" if msg.get("truncated") or expected["truncated"] else ""
    if _same_result(expected["rows"], msg["rows"]):
        return {**out, "verdict": "correct", "detail": f"Same {expected['row_count']:,} row{'' if expected['row_count'] == 1 else 's'} as the ground truth{capped}"}
    return {**out, "verdict": "incorrect", "detail": f"Vyx returned {msg['row_count']:,} row{'' if msg['row_count'] == 1 else 's'}, the ground truth returns {expected['row_count']:,}, and the values differ{capped}"}


_running: dict[str, asyncio.Task[None]] = {}


async def _execute_run(run_id: str, space_id: str, benches: list[dict[str, Any]], p: dict[str, Any]) -> None:
    status = "failed"
    try:
        for bench in benches:
            space = store.get_space(space_id)
            if space is None:
                return
            try:
                res = await _grade(space, bench, p["username"])
            except Exception as e:  # noqa: BLE001 - one bad question must not stop the run
                log.exception("benchmark question failed")
                res = {"benchmark_id": bench["id"], "question": bench["question"], "expected_sql": bench["sql"], "generated_sql": None,
                       "message_id": None, "verdict": "error", "detail": f"Unexpected error: {e}"}
            if store.get_run(run_id) is None:
                return
            store.add_result(run_id, **res)
        status = "completed"
    except Exception:  # noqa: BLE001
        log.exception("benchmark run %s failed", run_id)
    finally:
        _running.pop(run_id, None)
        run = store.get_run(run_id)
        if run is not None:
            store.finish_run(run_id, status)
            audit(p, "vyx.benchmark.run.finish", "vyx_space", space_id, (store.get_space(space_id) or {}).get("name"),
                  {"run": run_id, "correct": run["correct"], "graded": run["graded"], "accuracy": run["accuracy"]}, outcome="success" if status == "completed" else "failure")


class RunBenchIn(BaseModel):
    benchmark_ids: list[str] | None = None


def _next_run_name(space_id: str) -> str:
    numbers = [int(m.group(1)) for r in store.list_runs(space_id) if (m := re.fullmatch(r"Evaluation (\d+)", r["name"]))]
    return f"Evaluation {max(numbers, default=0) + 1}"


@router.post("/spaces/{space_id}/benchmark-runs", status_code=202)
async def start_run(space_id: str, body: RunBenchIn, p: dict[str, Any] = Depends(current_principal)):
    """Ask Vyx every selected benchmark question in the background and grade each answer against its ground truth SQL."""
    space = _space_or_404(space_id, p, "CAN_EDIT")
    benches = store.list_benchmarks(space_id)
    if body.benchmark_ids is not None:
        wanted = set(body.benchmark_ids)
        if wanted - {b["id"] for b in benches}:
            raise HTTPException(status_code=400, detail="Some of those benchmark questions no longer exist. Reload the page")
        benches = [b for b in benches if b["id"] in wanted]
    if not benches:
        raise HTTPException(status_code=400, detail="Add at least one benchmark question first")
    if any(r["status"] == "running" for r in store.list_runs(space_id)):
        raise HTTPException(status_code=409, detail="An evaluation of this space is already running")
    run = store.create_run(space_id, _next_run_name(space_id), len(benches), p["username"])
    audit(p, "vyx.benchmark.run", "vyx_space", space_id, space["name"], {"run": run["id"], "questions": len(benches)})
    task = asyncio.create_task(_execute_run(run["id"], space_id, benches, p))
    _running[run["id"]] = task
    return store.get_run(run["id"])


@router.get("/spaces/{space_id}/benchmark-runs", **paged("items", mode="native", default=100, maximum=500))
def list_runs(request: Request, space_id: str, limit: int = Query(100, ge=1, le=500), p: dict[str, Any] = Depends(current_principal)):
    _space_or_404(space_id, p, "CAN_EDIT")
    pager = pg.from_request(request, default=100, maximum=500)
    if pager.active:  # page_size / page_token: newest first by (created_at, id)
        rows = store.list_runs(space_id, pager.size + 1, after=pg.sql_after(["created_at", "id"], pager))
        items, token = pg.keyset_finish(pager, rows, lambda r: [r["created_at"], r["id"]])
        return {"items": items, **({pg.NEXT_TOKEN: token} if token else {})}
    return {"items": store.list_runs(space_id, limit)}


@router.delete("/benchmark-runs/{run_id}")
def delete_run(run_id: str, p: dict[str, Any] = Depends(current_principal)):
    run = store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Evaluation not found")
    space = _space_or_404(run["space_id"], p, "CAN_EDIT")
    task = _running.pop(run_id, None)
    if task is not None:
        task.cancel()
    store.delete_run(run_id)
    audit(p, "vyx.benchmark.run.delete", "vyx_space", space["id"], space["name"], {"run": run_id, "name": run["name"]})
    return {"deleted": run_id}


if workers.is_primary():
    store.fail_stale_runs()
