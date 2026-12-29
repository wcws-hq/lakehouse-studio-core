# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Skills: versioned instructions, tool allow-lists and restricted Python tools. CRUD, versions, test calls, JSON import and export.

A skill belongs to the person who made it (`ml.set_owner`), who holds CAN_MANAGE; administrators manage every skill; anyone else holds only what its access list gives.
CAN_VIEW lists it and reads its description and tool names, CAN_USE runs its tools (a skill with Python also needs the `code.execute` permission), CAN_EDIT changes it,
reads its Python source and exports it, CAN_MANAGE deletes it and decides who else has access.
"""
import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app import pagination as pg
from app.agents import skills as sk
from app.auth import rbac
from app.pagination_routes import paged
from app.routers.ml_permissions import require_visible
from app.routers.settings import audit, current_principal
from app.stores import agents as store
from app.stores import ml as ml_store

router = APIRouter(prefix="/api/skills", tags=["skills"])
FORMAT = "lakehouse-skill"
KIND = "skill"


def _fail(e: sk.SkillError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=str(e))


def _require(p: dict[str, Any], name: str, needed: str) -> None:
    """404 when the skill does not exist or the caller cannot see it, 403 when they can see it but lack `needed`."""
    if store.get_skill(name) is None:
        raise HTTPException(status_code=404, detail="Skill not found")
    require_visible(p, KIND, name, needed, "Skill not found")


def _require_code(p: dict[str, Any], python_code: Any) -> None:
    """Skill Python runs on the server (inside an OS sandbox), so writing or running it needs code.execute, not just a signed-in session."""
    if python_code and not rbac.has_permission(p["id"], "code.execute"):
        raise HTTPException(status_code=403, detail="Skills with Python tools run code on the server and need the code.execute permission")


def _shown(skill: dict[str, Any], code_readers: set[str]) -> dict[str, Any]:
    """The skill as the caller may see it: without its Python source unless they may edit it. The tool list stays visible."""
    if skill["name"] in code_readers:
        return skill
    return {**skill, "python_code": None, "code_hidden": True}


class SkillBody(BaseModel):
    description: str = Field(max_length=1000)
    instructions: str = Field("", max_length=50000)
    allowed_tools: list[str] = []
    python_code: str | None = Field(None, max_length=200000)


class SkillCreate(SkillBody):
    name: str


@router.get("", **paged("items", mode="native", default=1000, maximum=1000))
async def list_skills(request: Request, p: dict[str, Any] = Depends(current_principal)):
    skills = store.list_skills()
    names = [s["name"] for s in skills]
    seen, editors = rbac.visible(p["id"], KIND, names), rbac.visible(p["id"], KIND, names, "CAN_EDIT")
    page, token = pg.keyset_slice(pg.from_request(request, default=1000, maximum=1000), [s for s in skills if s["name"] in seen], lambda s: [s["name"]])  # visible ones only, then the page
    return {"items": [_shown(await asyncio.to_thread(sk.public, s), editors) for s in page], **({pg.NEXT_TOKEN: token} if token else {})}


@router.post("", status_code=201)
async def create_skill(body: SkillCreate, p: dict[str, Any] = Depends(current_principal)):
    _require_code(p, body.python_code)
    try:
        out = await asyncio.to_thread(sk.create, body.name, body.model_dump(exclude={"name"}), p["username"])
    except sk.SkillError as e:
        raise _fail(e) from e
    ml_store.set_owner(KIND, body.name, p["username"])
    audit(p, "skill.create", "skill", body.name, body.name)
    return out


@router.post("/import")
async def import_skill(body: dict[str, Any], p: dict[str, Any] = Depends(current_principal)):
    doc, overwrite = body.get("document"), bool(body.get("overwrite"))
    if not isinstance(doc, dict) or doc.get("format") != FORMAT or not isinstance(doc.get("skill"), dict):
        raise HTTPException(status_code=400, detail=f"Not a skill export. Expected a JSON document with format '{FORMAT}'.")
    s = doc["skill"]
    name = str(s.get("name") or "")
    fields = {"description": s.get("description"), "instructions": s.get("instructions"), "allowed_tools": s.get("allowed_tools") or [], "python_code": s.get("python_code")}
    exists = store.get_skill(name) is not None
    if exists:
        _require(p, name, "CAN_EDIT")
    _require_code(p, fields["python_code"])
    try:
        if exists:
            if not overwrite:
                raise HTTPException(status_code=409, detail=f"A skill named '{name}' already exists")
            out = await asyncio.to_thread(sk.update, name, fields, p["username"])
        else:
            out = await asyncio.to_thread(sk.create, name, fields, p["username"])
            ml_store.set_owner(KIND, name, p["username"])
    except sk.SkillError as e:
        raise _fail(e) from e
    audit(p, "skill.import", "skill", name, name)
    return out


@router.get("/{name}")
async def get_skill(name: str, version: int | None = None, p: dict[str, Any] = Depends(current_principal)):
    _require(p, name, "CAN_VIEW")
    try:
        skill = await asyncio.to_thread(sk.get, name, version)
    except sk.SkillError as e:
        raise _fail(e) from e
    return _shown(skill, rbac.visible(p["id"], KIND, [name], "CAN_EDIT"))


@router.put("/{name}")
async def update_skill(name: str, body: SkillBody, p: dict[str, Any] = Depends(current_principal)):
    _require(p, name, "CAN_EDIT")
    _require_code(p, body.python_code)
    try:
        out = await asyncio.to_thread(sk.update, name, body.model_dump(), p["username"])
    except sk.SkillError as e:
        raise _fail(e) from e
    audit(p, "skill.update", "skill", name, name, {"version": out["version"]})
    return out


@router.delete("/{name}")
def delete_skill(name: str, p: dict[str, Any] = Depends(current_principal)):
    _require(p, name, "CAN_MANAGE")
    if not store.delete_skill(name):
        raise HTTPException(status_code=404, detail="Skill not found")
    ml_store.delete_acl(KIND, name)
    audit(p, "skill.delete", "skill", name, name)
    return {"deleted": name}


@router.get("/{name}/versions", **paged("items", mode="native", default=1000, maximum=1000))
def versions(name: str, request: Request, p: dict[str, Any] = Depends(current_principal)):
    _require(p, name, "CAN_VIEW")
    pager = pg.from_request(request, default=1000, maximum=1000)
    rows = store.skill_versions(name, pager.size + 1, pg.sql_after(["version"], pager))
    page, token = pg.keyset_finish(pager, rows, lambda v: [v["version"]])
    return {"items": [{**{k: v[k] for k in ("version", "description", "updated_at", "updated_by")}, "tool_count": len(sk.introspect(v["python_code"])[0])} for v in page],
            **({pg.NEXT_TOKEN: token} if token else {})}


@router.post("/{name}/versions/{version}/restore")
async def restore(name: str, version: int, p: dict[str, Any] = Depends(current_principal)):
    _require(p, name, "CAN_EDIT")
    old = store.get_skill(name, version)
    _require_code(p, (old or {}).get("python_code"))
    if old is None:
        raise HTTPException(status_code=404, detail="Version not found")
    out = await asyncio.to_thread(sk.update, name, old, p["username"])
    audit(p, "skill.restore", "skill", name, name, {"from": version, "version": out["version"]})
    return out


class CallIn(BaseModel):
    arguments: dict[str, Any] = {}


@router.post("/{name}/tools/{tool}/call")
async def call_tool(name: str, tool: str, body: CallIn, p: dict[str, Any] = Depends(current_principal)):
    """A test call of one Python tool: it runs the skill's code in the sandbox, so it needs CAN_USE on the skill and the code.execute permission."""
    _require_code(p, True)
    _require(p, name, "CAN_USE")
    s = store.get_skill(name)
    if not s["python_code"]:
        raise HTTPException(status_code=400, detail="This skill has no Python tools")
    audit(p, "skill.tool.test-call", "skill", name, name, {"tool": tool})
    return await sk.acall_tool(s["python_code"], tool, body.arguments)


@router.get("/{name}/export")
def export(name: str, p: dict[str, Any] = Depends(current_principal)):
    """The export carries the Python source, so it needs CAN_EDIT (the level that reads the source)."""
    _require(p, name, "CAN_EDIT")
    s = store.get_skill(name)
    return {"format": FORMAT, "format_version": 1, "skill": {k: s[k] for k in ("name", "description", "instructions", "allowed_tools", "python_code")}}
