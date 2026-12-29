# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tools the Playground can offer besides its built-in ones: tools of enabled MCP servers, agents (ask one a question) and skill tools.

`app.ai.playground_tools` consults this module, so these show up in the same tool picker and run through the same server-side loop.
"""
import asyncio
import json
from typing import Any

from app.agents import runtime, tools as agent_tools
from app.agents.workspace import SKILL_PERMISSION
from app.agents import skills as skill_mod
from app.auth import rbac
from app.mcp import registry
from app.mcp.client import McpError
from app.stores import agents as agent_store
from app.stores import mcp as mcp_store

GROUP_AGENTS = "Agents"
GROUP_SKILLS = "Skills"


def _mcp() -> list[dict[str, Any]]:
    out = []
    for s in mcp_store.list_servers():
        if not s["enabled"] or s["status"] != "connected":
            continue
        for t in registry.allowed_tools(s):
            out.append({"name": registry.tool_name(s, t["name"]), "description": t["description"] or t["name"], "parameters": t["input_schema"] or {"type": "object", "properties": {}},
                        "group": f"MCP: {s['name']}", "server_id": s["id"], "tool": t["name"]})
    return out


def _agents() -> list[dict[str, Any]]:
    return [{"name": f"agent__{a['name']}", "description": f"Ask the agent '{a['name']}' a question. {a['description']}".strip(),
             "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]}, "group": GROUP_AGENTS, "agent": a["name"]}
            for a in agent_store.list_agents()]


def _skills() -> list[dict[str, Any]]:
    out = []
    for s in agent_store.list_skills():
        tools, _ = skill_mod.introspect(s["python_code"])
        for t in tools:
            out.append({"name": skill_mod.tool_name(s["name"], t["name"]), "description": f"[skill {s['name']}] {t['description']}", "parameters": t["input_schema"], "group": GROUP_SKILLS,
                        "skill": s["name"], "tool": t["name"]})
    return out


def _all() -> list[dict[str, Any]]:
    return [{**d, "name": d["name"][:64]} for d in _mcp() + _agents() + _skills()]


def _listed(d: dict[str, Any], principal: dict[str, Any]) -> bool:
    if "agent" in d:
        return rbac.can_object(principal["id"], "agent", d["agent"], "CAN_RUN")
    if "server_id" in d:
        return registry.permitted(principal, d["server_id"], "CAN_USE")
    if "skill" in d:
        return rbac.can_object(principal["id"], "skill", d["skill"], "CAN_USE") and rbac.has_permission(principal["id"], SKILL_PERMISSION)
    return True


def definitions(principal: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """What the tool picker lists. Agents the principal may not run, MCP servers and skills without CAN_USE (a skill also needs code.execute) are left out."""
    with rbac.bulk_ml():
        return [{k: d[k] for k in ("name", "description", "parameters", "group")} for d in _all() if principal is None or _listed(d, principal)]


def _find(name: str) -> dict[str, Any] | None:
    return next((d for d in _all() if d["name"] == name), None)


def is_extra(name: str) -> bool:
    return _find(name) is not None


def server_name_of(name: str) -> str | None:
    """The name of the registered MCP server a tool belongs to, or None when `name` is not an MCP tool (the AI governance allow-list judges those by server)."""
    d = next((d for d in _mcp() if d["name"][:64] == name), None)
    return d["group"].removeprefix("MCP: ") if d is not None else None


def openai_tool(name: str) -> dict[str, Any]:
    d = _find(name)
    assert d is not None
    return {"type": "function", "function": {"name": d["name"], "description": d["description"], "parameters": d["parameters"]}}


async def _run(d: dict[str, Any], args: dict[str, Any], principal: dict[str, Any]) -> tuple[str, bool]:
    if "server_id" in d:
        try:
            text, failed = await registry.call_text(d["server_id"], d["tool"], args, principal, governed=True)
        except McpError as e:
            return json.dumps({"error": str(e)}), True
        return text, failed
    if "skill" in d:
        if not _listed(d, principal):
            return json.dumps({"error": f"Your account may not use the skill '{d['skill']}'"}), True
        s = agent_store.get_skill(d["skill"])
        res = await skill_mod.acall_tool((s or {}).get("python_code") or "", d["tool"], args)
        return (agent_tools.result_to_text(res["result"]), False) if res["ok"] else (json.dumps({"error": res["error"]}), True)
    name = d["agent"]
    a = agent_store.get_agent(name)
    if a is None:
        return json.dumps({"error": f"Agent '{name}' no longer exists"}), True
    if not rbac.can_object(principal["id"], "agent", name, "CAN_RUN"):
        return json.dumps({"error": f"Your account may not run the agent '{name}'"}), True
    cfg = runtime.run_config(a, memory=False)
    r = await runtime.run(cfg, str(args.get("question") or ""), principal=principal, source="playground")
    return (r["output_text"] or "", False) if r.get("status") == "ok" else (json.dumps({"error": r.get("error") or "The agent failed"}), True)



def run(name: str, arguments: str, principal: dict[str, Any]) -> tuple[str, bool]:
    """Execute an extra tool for the arguments a model wrote. Runs in a worker thread, so it owns a short-lived event loop."""
    d = _find(name)
    if d is None:
        return json.dumps({"error": f"Unknown tool {name}"}), True
    try:
        args = json.loads(arguments or "{}")
        if not isinstance(args, dict):
            raise ValueError("Arguments must be a JSON object")
    except ValueError as e:
        return json.dumps({"error": str(e)}), True
    text, failed = asyncio.run(_run(d, args, principal))
    return agent_tools.result_to_text(text), failed
