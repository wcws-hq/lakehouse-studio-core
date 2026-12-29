# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Lakehouse Studio as an MCP server: Streamable HTTP at /mcp, authenticated with an API token from the settings store.

Tools are the workspace tools in `app.agents.workspace` plus the Python tools of every skill; each skill's instructions are an MCP prompt.
The caller's token principal drives permission checks, so an MCP client can do exactly what that user could do in the UI.
"""
import asyncio
import contextvars
import json
import logging
from typing import Any

import mcp_types as types
from mcp.server.lowlevel import Server
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.agents import skills, workspace
from app.auth import rbac, scopes
from app.stores import agents as agent_store
from app.stores import settings as settings_store

log = logging.getLogger(__name__)
PATH = "/mcp"
_principal: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("mcp_principal", default=None)
INSTRUCTIONS = ("Lakehouse Studio workspace. Use run_sql for read-only queries (qualify tables as schema.table), list_* and describe_table to explore the catalog, "
                "vector_search for AI Search indexes and ask_vyx for plain-language data questions. Skill tools are named skill__<skill>__<tool>.")


def skill_tool_defs() -> list[dict[str, Any]]:
    out = []
    for s in agent_store.list_skills():
        tools, _ = skills.introspect(s["python_code"])
        for t in tools:
            out.append({"name": skills.tool_name(s["name"], t["name"]), "description": f"[skill {s['name']}] {t['description']}", "input_schema": t["input_schema"],
                        "skill": s["name"], "tool": t["name"]})
    return out


def tool_defs() -> list[dict[str, Any]]:
    """Every tool the server exposes: name, description, input_schema."""
    base = [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in workspace.TOOLS]
    return base + [{k: v for k, v in d.items() if k in ("name", "description", "input_schema")} for d in skill_tool_defs()]


def prompt_defs(principal: dict[str, Any] | None) -> list[dict[str, str]]:
    """The skills the caller may use, as prompts (a skill's instructions are only for people who may use it)."""
    skills_all = agent_store.list_skills()
    ok = rbac.visible(principal["id"], "skill", [s["name"] for s in skills_all], "CAN_USE") if principal else set()
    return [{"name": s["name"], "description": s["description"]} for s in skills_all if s["name"] in ok]


def _audit_tool_use(principal: dict[str, Any], tool: str, denial: str | None) -> None:
    """Every tool call made with an API token is in the audit log with the token and its scopes, allowed or refused."""
    info = principal["token"]
    settings_store.record_audit(principal["username"], "token.denied" if denial else "token.use", "mcp_tool", tool, tool,
                                {"via": "mcp", "token_id": info["id"], "scopes": ["legacy"] if info["legacy"] else info["scopes"], **({"reason": denial} if denial else {})},
                                outcome="denied" if denial else "success", actor_id=principal["id"])


def callable_tool_defs(principal: dict[str, Any], grant: scopes.Grant | None) -> list[dict[str, Any]]:
    """The tools this caller can run: the token's scopes cover them (`grant` None is a signed-in session, which has no scopes) and the account holds the
    permission each enforces. `tools/call` refuses everything else, so the list and the calls agree."""
    held = set(rbac.effective_permissions(principal["id"]))
    with rbac.bulk_ml():
        skill_tools = {d["name"]: d["skill"] for d in skill_tool_defs()}
        return [d for d in tool_defs() if ((need := workspace.needs(d["name"])) is None or need in held) and (grant is None or scopes.authorize_mcp(grant, d["name"], {}) is None)
                and (d["name"] not in skill_tools or rbac.can_object(principal["id"], "skill", skill_tools[d["name"]], "CAN_USE"))]


async def _list_tools(ctx: Any, params: Any) -> types.ListToolsResult:
    principal = _principal.get()
    defs = callable_tool_defs(principal, scopes.active()) if principal else []
    return types.ListToolsResult(tools=[types.Tool(name=d["name"], description=d["description"], input_schema=d["input_schema"]) for d in defs])


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, default=str)


async def _call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
    principal = _principal.get()
    if principal is None:
        return types.CallToolResult(content=[types.TextContent(type="text", text="Not authenticated")], is_error=True)
    args = params.arguments or {}
    grant = scopes.active()
    if grant is not None:
        denial = scopes.authorize_mcp(grant, params.name, args)
        await asyncio.to_thread(_audit_tool_use, principal, params.name, denial)
        if denial:
            return types.CallToolResult(content=[types.TextContent(type="text", text=denial)], is_error=True)
    try:
        if params.name in workspace.BY_NAME:
            result = await workspace.call(workspace.Ctx(principal, "MCP"), params.name, args)
            return types.CallToolResult(content=[types.TextContent(type="text", text=_text(result))], structured_content=result if isinstance(result, dict) else None)
        match = next((d for d in skill_tool_defs() if d["name"] == params.name), None)
        if match is None:
            return types.CallToolResult(content=[types.TextContent(type="text", text=f"Unknown tool '{params.name}'")], is_error=True)
        workspace.Ctx(principal, "MCP").require(workspace.SKILL_PERMISSION)  # skill tools run Python on the server (sandboxed, but still author-written code)
        if not rbac.can_object(principal["id"], "skill", match["skill"], "CAN_USE"):
            return types.CallToolResult(content=[types.TextContent(type="text", text=f"Unknown tool '{params.name}'")], is_error=True)
        skill = agent_store.get_skill(match["skill"])
        res = await skills.acall_tool(skill["python_code"] or "", match["tool"], args)
        if not res["ok"]:
            return types.CallToolResult(content=[types.TextContent(type="text", text=res["error"] or "The skill tool failed")], is_error=True)
        return types.CallToolResult(content=[types.TextContent(type="text", text=_text(res["result"]))],
                                    structured_content=res["result"] if isinstance(res["result"], dict) else None)
    except workspace.ToolError as e:
        return types.CallToolResult(content=[types.TextContent(type="text", text=str(e))], is_error=True)
    except Exception as e:  # noqa: BLE001 - an MCP client should get the failure as the tool result, not a dropped connection
        log.exception("MCP tool %s failed", params.name)
        return types.CallToolResult(content=[types.TextContent(type="text", text=f"Unexpected error: {e}")], is_error=True)


async def _list_prompts(ctx: Any, params: Any) -> types.ListPromptsResult:
    grant = scopes.active()
    if grant is not None and not grant.covers(("ai.read",)):
        return types.ListPromptsResult(prompts=[])
    return types.ListPromptsResult(prompts=[types.Prompt(name=p["name"], description=p["description"]) for p in prompt_defs(_principal.get())])


async def _get_prompt(ctx: Any, params: types.GetPromptRequestParams) -> types.GetPromptResult:
    grant = scopes.active()
    if grant is not None and not grant.covers(("ai.read",)):
        raise ValueError("This API token's scopes do not allow reading prompts. It needs: ai.read")
    principal = _principal.get()
    s = agent_store.get_skill(params.name)
    if s is None or principal is None or not rbac.can_object(principal["id"], "skill", params.name, "CAN_USE"):
        raise ValueError(f"Unknown prompt '{params.name}'")
    return types.GetPromptResult(description=s["description"], messages=[types.PromptMessage(role="user", content=types.TextContent(type="text", text=s["instructions"] or s["description"]))])


server = Server("lakehouse-studio", instructions=INSTRUCTIONS, on_list_tools=_list_tools, on_call_tool=_call_tool, on_list_prompts=_list_prompts, on_get_prompt=_get_prompt)
asgi = server.streamable_http_app(streamable_http_path=PATH, stateless_http=True, json_response=True)


def _bearer(scope: Scope) -> str | None:
    for k, v in scope["headers"]:
        if k == b"authorization":
            scheme, _, token = v.decode("latin-1").partition(" ")
            return token.strip() if scheme.lower() == "bearer" else None
    return None


class HostedMcp:
    """ASGI endpoint for /mcp: checks the bearer API token, then hands the request to the MCP Streamable HTTP app."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        token = _bearer(scope)
        client = scope.get("client")
        try:
            principal = settings_store.authenticate_token(token, client_ip=client[0] if client else None) if token else None
        except settings_store.TokenDenied as e:
            await JSONResponse({"error": "forbidden" if e.status == 403 else "unauthorized", "detail": str(e), "code": e.code}, status_code=e.status)(scope, receive, send)
            return
        if principal is None:
            body = {"error": "unauthorized", "detail": "Send an API token as 'Authorization: Bearer lks_...'. Create one under Settings > Developer > Access tokens."}
            await JSONResponse(body, status_code=401, headers={"WWW-Authenticate": 'Bearer realm="lakehouse-studio"'})(scope, receive, send)
            return
        reset = _principal.set(principal)
        bound = scopes.bind(scopes.grant_of(principal))
        try:
            await self.app(scope, receive, send)
        finally:
            scopes.unbind(bound)
            _principal.reset(reset)
