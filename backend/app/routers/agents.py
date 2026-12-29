# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Agents: create, version, run (SSE with tool events), deploy as a serving-style endpoint, run history and conversations."""
import asyncio
import json
import re
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from jsonschema import Draft202012Validator, SchemaError
from pydantic import BaseModel, Field

from app import pagination as pg
from app import workers
from app import diagnostics
from app.agents import runtime
from app.auth import config_view, rbac
from app.agents import skills as skill_mod
from app.ai import gateway, providers
from app.ai.routing import resolve_model
from app.ai.governance import enforce
from app.ai.governance.scope import AiScope
from app.ai.gateway import GatewayError
from app.engines import default_engine_name, engine_names
from app.pagination_routes import paged
from app.routers import ai as ai_router
from app.routers.ml_permissions import require_level, require_visible, sees_all
from app.routers.playground import _supports_tools
from app.routers.settings import audit, current_principal
from app.stores import agents as store
from app.stores import ai as ai_store
from app.stores import vyx as vyx_store
from app.stores import mcp as mcp_store
from app.stores import ml as ml_store
from app.stores import vector as vector_store
from app.vector import embedding
from app.vector import index as vindex

KIND = "agent"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
RESERVED = {"status", "catalog", "runs", "conversations", "new"}


@asynccontextmanager
async def _lifespan(_: Any) -> AsyncIterator[None]:
    if workers.is_primary():
        runtime.recover()
    yield


router = APIRouter(prefix="/api/agents", tags=["agents"], lifespan=_lifespan)


# ---------- config models ----------

class SqlTool(BaseModel):
    engine: str


class McpRef(BaseModel):
    server_id: str
    tools: list[str] | None = None


class SkillRef(BaseModel):
    name: str
    version: int | None = None


class Tools(BaseModel):
    sql: SqlTool | None = None
    mcp: list[McpRef] = []
    vyx: list[str] = []
    vector: list[str] = []
    skills: list[SkillRef] = []


class Output(BaseModel):
    type: Literal["text", "json"] = "text"
    schema_: dict[str, Any] | None = Field(None, alias="schema")


class DraftIn(BaseModel):
    description: str = Field("", max_length=1000)
    instructions: str = Field("", max_length=20000)
    model: str = "auto"
    tools: Tools = Tools()
    output: Output = Output()
    memory: bool = False
    max_steps: int = Field(10, ge=1, le=30)
    temperature: float | None = Field(None, ge=0, le=2)
    speed: Literal["balanced", "fast"] = "balanced"
    share_groups: bool = False


class AgentIn(DraftIn):
    name: str


def _normalize(body: DraftIn, p: dict[str, Any]) -> dict[str, Any]:
    """Validate references against what exists and what the author may use, and return the stored config (without the name). A model, MCP server, Vyx space, AI Search
    index or skill the author cannot use is refused with the same answer as one that does not exist, so names cannot be probed. Whoever runs the agent later needs
    their own access to each of them: tools run as the caller (see `runtime.run`)."""
    if body.model != "auto":
        chat = {m["alias"] for m in ai_store.list_models() if m["kind"] == providers.CHAT}
        if body.model not in chat or body.model not in rbac.visible(p["id"], "gateway-endpoint", [body.model], "CAN_QUERY"):
            raise HTTPException(status_code=400, detail=f"Model '{body.model}' is not in the AI Gateway")
    t = body.tools
    if t.sql and t.sql.engine not in engine_names():
        raise HTTPException(status_code=400, detail=f"Unknown engine '{t.sql.engine}'")
    for m in t.mcp:
        s = mcp_store.get_server(m.server_id)
        if s is None or not rbac.can_object(p["id"], "mcp-server", m.server_id, "CAN_USE"):
            raise HTTPException(status_code=400, detail=f"MCP server '{m.server_id}' does not exist")
        bad = [x for x in (m.tools or []) if x not in {tool["name"] for tool in s["tools"]}]
        if bad:
            raise HTTPException(status_code=400, detail=f"MCP server '{s['name']}' has no tool(s): {', '.join(bad)}")
    for g in t.vyx:
        if vyx_store.get_space(g) is None or not rbac.can_object(p["id"], "vyx-space", g, "CAN_RUN"):
            raise HTTPException(status_code=400, detail=f"Vyx space '{g}' does not exist")
    for v in t.vector:
        if vector_store.get_index(v) is None or not rbac.can_object(p["id"], "vector-index", v, "CAN_USE"):
            raise HTTPException(status_code=400, detail=f"AI Search index '{v}' does not exist")
    for s in t.skills:
        if store.get_skill(s.name, s.version) is None or not rbac.can_object(p["id"], "skill", s.name, "CAN_USE"):
            raise HTTPException(status_code=400, detail=f"Skill '{s.name}'{f' version {s.version}' if s.version else ''} does not exist")
    schema = body.output.schema_
    if body.output.type == "json":
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise HTTPException(status_code=400, detail="A JSON output needs a JSON Schema of type object")
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as e:
            raise HTTPException(status_code=400, detail=f"Invalid JSON Schema: {e.message}") from e
    return {"description": body.description.strip(), "instructions": body.instructions, "model": body.model,
            "tools": t.model_dump(), "output": {"type": body.output.type, "schema": schema if body.output.type == "json" else None},
            "memory": body.memory, "max_steps": body.max_steps, "temperature": body.temperature, "speed": body.speed, "share_groups": body.share_groups}


def _view(a: dict[str, Any]) -> dict[str, Any]:
    a = {k: v for k, v in a.items() if k != "latest_version"}
    a["endpoint"] = f"/api/agents/{a['name']}/invoke" if a["deployed"] else None
    return a


def _agent_or_404(name: str, p: dict[str, Any], needed: str, version: int | None = None) -> dict[str, Any]:
    """The agent, or 404 when it does not exist or the caller cannot even see it, or 403 when they can see it but lack `needed`."""
    a = store.get_agent(name, version)
    if a is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    require_visible(p, KIND, name, needed, "Agent not found")
    return a


def _runs_visible(name: str, p: dict[str, Any], missing: str) -> None:
    """Whether the caller may look at the runs of an agent: whoever can see the agent, and administrators and `audit.read` holders whatever the agent's access list says (they read
    run metadata only; prompts and answers stay sealed for the owner). 404 for everyone else, like an agent that does not exist."""
    if not sees_all(p):
        require_visible(p, KIND, name, "CAN_VIEW", missing)


def _visible_names(p: dict[str, Any], items: list[dict[str, Any]], key: str, kind: str, level: str) -> list[dict[str, Any]]:
    """The rows of `items` whose `key` names an object of `kind` the caller holds `level` on, from one bulk pass."""
    ok = rbac.visible(p["id"], kind, [i[key] for i in items], level)
    return [i for i in items if i[key] in ok]


# ---------- status and catalog ----------

@router.get("/status")
def status(request: Request, p: dict[str, Any] = Depends(current_principal)):
    provs = {pr["id"]: pr for pr in ai_store.list_providers()}
    chat_models = _visible_names(p, [m for m in ai_store.list_models() if m["kind"] == providers.CHAT and m["enabled"] and m["provider_enabled"]], "alias", "gateway-endpoint", "CAN_QUERY")
    models = [{"alias": m["alias"], "provider": m["provider_name"], "tools": _supports_tools(m, provs[m["provider_id"]]["config"])} for m in chat_models]
    try:
        default = resolve_model("agents").candidates[0]
    except GatewayError:
        default = None
    emb = embedding.options()
    setup = ai_router._setup_steps(chat_models, gateway.ollama_status())
    if not emb:
        setup.append("AI Search needs an embedding model: add one in AI Gateway, or pull a local one with `ollama pull nomic-embed-text`.")
    from app.ml import tracking
    mlflow = tracking.status()
    status_body = {"chat_ready": bool(chat_models), "default_model": default, "models": models,
                   "embeddings": {"ready": bool(emb), "options": emb}, "setup": setup, "mlflow": mlflow,
                   "mcp_url": str(request.base_url).rstrip("/") + "/mcp"}
    # The tracking server's address and process and the address this server sees itself under are for workspace administrators; everyone else learns whether it runs.
    return config_view.for_caller(p, "admin.manage", status_body, drop=("mcp_url",), blank={"mlflow": {"running": mlflow["running"]}})


@router.get("/catalog")
def catalog(p: dict[str, Any] = Depends(current_principal)):
    """What the agent builder may offer this caller: only models they may query and servers, spaces, indexes and skills they may use (a saved agent runs them as the
    caller, so offering anything else would only end in a refusal)."""
    provs = {pr["id"]: pr for pr in ai_store.list_providers()}
    models = [{"alias": m["alias"], "provider": m["provider_name"], "tools": _supports_tools(m, provs[m["provider_id"]]["config"])}
              for m in _visible_names(p, [m for m in ai_store.list_models() if m["kind"] == providers.CHAT and m["enabled"] and m["provider_enabled"]], "alias", "gateway-endpoint", "CAN_QUERY")]
    from app.mcp import registry
    mcp = [{"server_id": s["id"], "server": s["name"], "enabled": s["enabled"], "tools": [{"name": t["name"], "description": t["description"]} for t in registry.allowed_tools(s)]}
           for s in _visible_names(p, mcp_store.list_servers(), "id", registry.KIND, "CAN_USE")]
    skills = []
    for s in _visible_names(p, store.list_skills(), "name", "skill", "CAN_USE"):
        tools, _ = skill_mod.introspect(s["python_code"])
        skills.append({"name": s["name"], "description": s["description"], "version": s["version"], "tools": [t["name"] for t in tools]})
    return {"models": models, "mcp": mcp,
            "vyx": [{"id": s["id"], "name": s["name"], "description": s["description"]} for s in _visible_names(p, vyx_store.list_spaces(), "id", "vyx-space", "CAN_RUN")],
            "vector": [{"name": i["name"], "description": i["description"], "status": i["status"], "row_count": i["row_count"]}
                       for i in _visible_names(p, vindex.visible(vector_store.list_indexes()), "name", "vector-index", "CAN_USE")],
            "skills": skills, "sql": {"engines": engine_names(), "default_engine": default_engine_name() if default_engine_name() in engine_names() else engine_names()[0]}}


# ---------- runs and conversations (fixed paths before /{name}) ----------

@router.get("/runs/{run_id}")
def get_run(run_id: str, p: dict[str, Any] = Depends(current_principal)):
    r = store.get_run(run_id)
    if r is None:
        raise HTTPException(status_code=404, detail="Run not found")
    _runs_visible(r["agent"], p, "Run not found")
    if not _sees_runs_of_all(p, r["agent"]) and r["principal"] != p["username"]:
        raise HTTPException(status_code=404, detail="Run not found")
    return r


@router.get("/runs/{run_id}/export")
def export_run(run_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Download one of your own runs with its steps and trace reference as JSON. The AI governance policy of the agent can forbid it (403)."""
    r = store.get_run(run_id)
    if r is None:
        raise HTTPException(status_code=404, detail="Run not found")
    require_visible(p, KIND, r["agent"], "CAN_VIEW", "Run not found")
    if r["principal"] != p["username"]:
        raise HTTPException(status_code=404, detail="Run not found")  # prompts and tool results are the owner's; everyone else sees metadata only
    enforce.require_export([AiScope(agent=r["agent"])], "the runs and traces of this agent")
    audit(p, "agent.run.export", "agent", r["agent"], r["agent"], {"run_id": run_id, "steps": len(r.get("steps") or [])})
    return Response(json.dumps(r, default=str, indent=2), media_type="application/json", headers={"Content-Disposition": f'attachment; filename="run-{run_id}.json"', "Cache-Control": "no-store"})


def _sees_runs_of_all(p: dict[str, Any], agent: str) -> bool:
    """Runs hold prompts, tool calls and tool results: people see their own; administrators, audit.read holders and agent managers see all."""
    return sees_all(p) or rbac.holds_explicitly(p["id"], KIND, agent, "CAN_MANAGE")


def _conversation_or_404(cid: str, p: dict[str, Any]) -> dict[str, Any]:
    c = store.get_conversation(cid)
    if c is None or (c["principal"] != p["username"] and not rbac.has_permission(p["id"], "admin.manage")):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return c


@router.get("/conversations/{cid}")
def get_conversation(cid: str, p: dict[str, Any] = Depends(current_principal)):
    c = _conversation_or_404(cid, p)
    out = {"id": c["id"], "agent": c["agent"], "title": c["title"], "messages": c["messages"]}
    if c.get("content_locked"):
        out["content_locked"] = True  # an administrator sees the conversation exists, never what was said, unless a legal access grant is active for its owner
    return out


@router.delete("/conversations/{cid}")
def delete_conversation(cid: str, p: dict[str, Any] = Depends(current_principal)):
    _conversation_or_404(cid, p)
    store.delete_conversation(cid)
    return {"deleted": cid}


# ---------- agents ----------

@router.get("", **paged("items", ident=("name",)))
def list_agents(p: dict[str, Any] = Depends(current_principal)):
    return {"items": [_view(a) for a in _visible_names(p, store.list_agents(), "name", KIND, "CAN_VIEW")]}


@router.post("", status_code=201)
def create_agent(body: AgentIn, p: dict[str, Any] = Depends(current_principal)):
    if not NAME_RE.match(body.name) or body.name in RESERVED:
        raise HTTPException(status_code=400, detail="Names use lowercase letters, digits, hyphens and underscores, 2 to 63 characters, and are not reserved words")
    cfg = _normalize(body, p)
    try:
        a = store.create_agent(body.name, cfg, p["username"])
    except store.Conflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    ml_store.set_owner(KIND, body.name, p["username"])
    audit(p, "agent.create", "agent", body.name, body.name)
    return _view(a)


@router.get("/{name}")
def get_agent(name: str, version: int | None = None, p: dict[str, Any] = Depends(current_principal)):
    return _view(_agent_or_404(name, p, "CAN_VIEW", version))


@router.put("/{name}")
def update_agent(name: str, body: DraftIn, p: dict[str, Any] = Depends(current_principal)):
    _agent_or_404(name, p, "CAN_MANAGE")
    a = store.save_agent_version(name, _normalize(body, p), "Edited", p["username"])
    audit(p, "agent.update", "agent", name, name, {"version": a["version"]})
    return _view(a)


@router.delete("/{name}")
def delete_agent(name: str, p: dict[str, Any] = Depends(current_principal)):
    _agent_or_404(name, p, "CAN_MANAGE")
    store.delete_agent(name)
    ml_store.delete_acl(KIND, name)
    audit(p, "agent.delete", "agent", name, name)
    return {"deleted": name}


@router.get("/{name}/versions", **paged("items", mode="native", default=1000, maximum=1000))
def versions(name: str, request: Request, p: dict[str, Any] = Depends(current_principal)):
    _agent_or_404(name, p, "CAN_VIEW")
    pager = pg.from_request(request, default=1000, maximum=1000)
    rows = store.agent_versions(name, pager.size + 1, pg.sql_after(["version"], pager))
    items, token = pg.keyset_finish(pager, rows, lambda r: [r["version"]])
    return {"items": items, **({pg.NEXT_TOKEN: token} if token else {})}


class DeployIn(BaseModel):
    version: int | None = None


@router.post("/{name}/deploy")
def deploy(name: str, body: DeployIn | None = None, p: dict[str, Any] = Depends(current_principal)):
    a = _agent_or_404(name, p, "CAN_MANAGE", body.version if body else None)
    store.set_deployed(name, a["version"])
    audit(p, "agent.deploy", "agent", name, name, {"version": a["version"]})
    return _view(store.get_agent(name) or a)


@router.post("/{name}/undeploy")
def undeploy(name: str, p: dict[str, Any] = Depends(current_principal)):
    _agent_or_404(name, p, "CAN_MANAGE")
    store.set_deployed(name, None)
    audit(p, "agent.undeploy", "agent", name, name)
    return _view(store.get_agent(name) or {})


@router.get("/{name}/runs", **paged("items", mode="native", default=50, maximum=200))
def runs(request: Request, name: str, limit: int = 50, offset: int = 0, p: dict[str, Any] = Depends(current_principal)):
    if store.get_agent(name) is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    _runs_visible(name, p, "Agent not found")
    mine = None if _sees_runs_of_all(p, name) else p["username"]
    pager = pg.from_request(request, default=50, maximum=200, exclusive=("offset",))
    if pager.active:  # page_size / page_token: runs are added at the head while the list is read, so a page resumes after the last (started_at, run_id) seen
        rows, total = store.list_runs(name, pager.size + 1, 0, principal=mine, viewer_id=p["id"], after=pg.sql_after(["started_at", "run_id"], pager))
        items, token = pg.keyset_finish(pager, rows, lambda r: [r["started_at"], r["run_id"]])
        return {"items": items, "total": total, **({pg.NEXT_TOKEN: token} if token else {})}
    items, total = store.list_runs(name, max(1, min(limit, 200)), max(0, offset), principal=mine, viewer_id=p["id"])
    return {"items": items, "total": total}


@router.get("/{name}/conversations", **paged("items", mode="native", default=100, maximum=500))
def conversations(name: str, request: Request, p: dict[str, Any] = Depends(current_principal)):
    _agent_or_404(name, p, "CAN_VIEW")
    pager = pg.from_request(request, default=100, maximum=500)
    rows = store.list_conversations(name, p["username"], pager.size + 1, pg.sql_after(["c.updated_at", "c.id"], pager))
    items, token = pg.keyset_finish(pager, rows, lambda r: [r["updated_at"], r["id"]])
    return {"items": items, **({pg.NEXT_TOKEN: token} if token else {})}


# ---------- running ----------

class RunIn(BaseModel):
    message: str = Field(min_length=1, max_length=20000)
    conversation_id: str | None = None
    config: DraftIn | None = None


def _sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, default=str)}\n\n"


@router.post("/{name}/run")
async def run_agent(name: str, body: RunIn, p: dict[str, Any] = Depends(current_principal)):
    """Run the saved agent for the caller (CAN_RUN). SQL, MCP, Vyx, AI Search and skill tools run as the CALLER, with the caller's own grants, never the author's: editing
    an agent (CAN_MANAGE) therefore cannot borrow anyone's access. Trying an unsaved draft needs CAN_MANAGE."""
    a = _agent_or_404(name, p, "CAN_RUN")
    if body.config is not None:
        require_level(p, KIND, name, "CAN_MANAGE")  # trying a draft can use tools the saved agent does not, so it needs edit rights
        cfg = {**_normalize(body.config, p), "name": name, "version": a["version"]}
    else:
        cfg = runtime.run_config(a)
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    async def work() -> None:
        try:
            await runtime.run(cfg, body.message, principal=p, source="ui", conversation_id=body.conversation_id, emit=queue.put_nowait)
        except Exception as e:  # noqa: BLE001 - recorded, then left to end the task as before
            diagnostics.capture("server", e, source="sse:agent-run")
            raise
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(work())

    async def stream() -> AsyncIterator[str]:
        try:
            while (event := await queue.get()) is not None:
                yield _sse(event)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class InvokeIn(BaseModel):
    input: str = Field(min_length=1, max_length=20000)
    conversation_id: str | None = None


@router.post("/{name}/invoke")
async def invoke(name: str, body: InvokeIn, p: dict[str, Any] = Depends(current_principal)):
    """Call the deployed version (CAN_RUN). Like `run`, every tool runs as the caller; deploying and undeploying need CAN_MANAGE."""
    head = _agent_or_404(name, p, "CAN_RUN")
    if head["deployed_version"] is None:
        raise HTTPException(status_code=409, detail=f"Agent '{name}' is not deployed. Deploy a version first.")
    a = store.get_agent(name, head["deployed_version"]) or head
    cfg = runtime.run_config(a)
    r = await runtime.run(cfg, body.input, principal=p, source="invoke", conversation_id=body.conversation_id)
    if r.get("status") != "ok":
        raise HTTPException(status_code=502, detail=r.get("error") or "The agent failed")
    return {"run_id": r["run_id"], "output": r["output"], "text": r["output_text"], "model": r["model"], "version": r["version"], "conversation_id": r["conversation_id"],
            "steps": r["steps"], "usage": {"input_tokens": r["input_tokens"], "output_tokens": r["output_tokens"], "requests": r["requests"], "cost": r["cost"]}, "trace_id": r["trace_id"]}
