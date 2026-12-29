# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Turns an agent's configuration into the tools its model can call: SQL, MCP registry tools, Vyx spaces, vector indexes and skills."""
import json
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.agents import skills as skill_mod
from app.auth import rbac
from app.agents import workspace
from app.ai.governance import enforce
from app.mcp import registry
from app.mcp.client import McpError, result_text
from app.stores import agents as agent_store
from app.stores import vyx as vyx_store
from app.stores import vector as vector_store

MAX_RESULT_CHARS = 12000
NAME_OK = re.compile(r"[^a-zA-Z0-9_-]+")

Runner = Callable[[dict[str, Any]], Awaitable[tuple[Any, bool]]]  # (result, failed)


@dataclass
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]
    kind: str  # sql | mcp | vyx | vector | skill
    source: str
    run: Runner


@dataclass
class Built:
    tools: list[ToolSpec] = field(default_factory=list)
    instructions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _slug(text: str) -> str:
    return NAME_OK.sub("_", text).strip("_")[:40] or "x"


def result_to_text(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= MAX_RESULT_CHARS else text[:MAX_RESULT_CHARS] + "... (truncated)"


def _guard(fn: Callable[[dict[str, Any]], Awaitable[Any]]) -> Runner:
    async def run(args: dict[str, Any]) -> tuple[Any, bool]:
        try:
            return await fn(args), False
        except (workspace.ToolError, McpError) as e:
            return {"error": str(e)}, True
        except TypeError as e:
            return {"error": f"Bad arguments: {e}"}, True
    return run


def _sql_tools(engine: str, ctx: workspace.Ctx, built: Built) -> list[ToolSpec]:
    def spec(name: str) -> ToolSpec:
        t = workspace.BY_NAME[name]
        props = {k: v for k, v in t.parameters["properties"].items() if k not in ("engine", "read_only", "catalog")}
        required = [r for r in t.parameters.get("required", []) if r in props]

        async def run(args: dict[str, Any]) -> Any:
            clean = {k: v for k, v in args.items() if k in props}
            return await t.run(ctx, {**clean, "engine": engine, **({"read_only": True} if name == "run_sql" else {})})
        return ToolSpec(name, t.description if name != "run_sql" else f"Run one read-only SQL SELECT on {engine} and return up to {workspace.MAX_ROWS} rows. Qualify tables as schema.table.",
                        {"type": "object", "properties": props, "required": required}, "sql", engine, _guard(run))
    out = []
    for name in ("run_sql", "list_tables", "describe_table"):
        need = workspace.needs(name)
        if need and not ctx.holds(need):  # the tool would only ever answer with a refusal
            warning = f"Your account lacks the '{need}' permission, so the {name} tool was left out"
            if warning not in built.warnings:
                built.warnings.append(warning)
            continue
        out.append(spec(name))
    return out


def _mcp_tools(server_id: str, wanted: list[str] | None, built: Built, ctx: workspace.Ctx) -> list[ToolSpec]:
    from app.stores import mcp as mcp_store
    s = mcp_store.get_server(server_id)
    if s is None:
        built.warnings.append("An MCP server attached to this agent no longer exists")
        return []
    if not s["enabled"]:
        built.warnings.append(f"MCP server '{s['name']}' is disabled, so its tools were left out")
        return []
    if not registry.permitted(ctx.principal, server_id, "CAN_USE"):
        built.warnings.append(f"Your account may not use MCP server '{s['name']}', so its tools were left out")
        return []
    out = []
    for t in registry.allowed_tools(s):
        if wanted is not None and t["name"] not in wanted:
            continue

        def make(tool: str) -> Runner:
            async def run(args: dict[str, Any]) -> tuple[Any, bool]:
                try:
                    res = await registry.call(server_id, tool, args, ctx.principal, governed=True)
                except McpError as e:
                    return {"error": str(e)}, True
                return result_text(res), res["is_error"]
            return run
        out.append(ToolSpec(registry.tool_name(s, t["name"]), t["description"] or t["name"], t["input_schema"] or {"type": "object", "properties": {}}, "mcp", s["name"], make(t["name"])))
    return out


def _vyx_tool(space_id: str, ctx: workspace.Ctx, built: Built) -> ToolSpec | None:
    sp = vyx_store.get_space(space_id)
    if sp is None:
        built.warnings.append("A Vyx space attached to this agent no longer exists")
        return None

    async def run(args: dict[str, Any]) -> Any:
        return await workspace.ask_vyx(ctx, space_id, str(args.get("question") or ""), str(args["conversation_id"]) if args.get("conversation_id") else None)
    description = (f"Ask the Vyx space '{sp['name']}' a business question in plain language. {sp['description']} "
                   "When the result has needs_clarification, answer its question by calling again with the returned conversation_id.").strip()
    return ToolSpec(f"ask_vyx_{_slug(sp['name'])}", description,
                    {"type": "object", "properties": {"question": {"type": "string"}, "conversation_id": {"type": "string", "description": "Continue a previous answer's conversation"}},
                     "required": ["question"]}, "vyx", sp["name"], _guard(run))


def _vector_tool(index: str, ctx: workspace.Ctx, built: Built) -> ToolSpec | None:
    idx = vector_store.get_index(index)
    if idx is None:
        built.warnings.append(f"AI Search index '{index}' no longer exists")
        return None
    if not rbac.can_object(ctx.principal["id"], "vector-index", index, "CAN_USE"):
        built.warnings.append(f"Your account may not search AI Search index '{index}', so it was left out")
        return None

    async def run(args: dict[str, Any]) -> Any:
        res = await workspace.vector_search(ctx, index, str(args.get("query") or ""), int(args.get("k") or 5), "hybrid" if idx["hybrid"] else "vector")
        return {"hits": [{"text": h["text"], "score": h["score"], "source": h["source"], "metadata": h["metadata"]} for h in res["hits"]]}
    return ToolSpec(f"search_{index}", f"Search the '{index}' index and return the most relevant passages. {idx['description']}".strip(),
                    {"type": "object", "properties": {"query": {"type": "string", "description": "What to look for, in natural language"}, "k": {"type": "integer", "default": 5}},
                     "required": ["query"]}, "vector", index, _guard(run))


def _skill_tools(skill: dict[str, Any]) -> list[ToolSpec]:
    tools, _ = skill_mod.introspect(skill["python_code"])
    out = []
    for t in tools:
        def make(tool: str, code: str) -> Runner:
            async def run(args: dict[str, Any]) -> tuple[Any, bool]:
                res = await skill_mod.acall_tool(code, tool, args)
                return (res["result"], False) if res["ok"] else ({"error": res["error"]}, True)
            return run
        out.append(ToolSpec(skill_mod.tool_name(skill["name"], t["name"]), t["description"], t["input_schema"], "skill", skill["name"], make(t["name"], skill["python_code"] or "")))
    return out


def build(cfg: dict[str, Any], ctx: workspace.Ctx) -> Built:
    """Assemble tools and extra instructions for an agent config. Missing or disabled things become warnings, not failures."""
    cfgt = cfg.get("tools") or {}
    built = Built()
    seen: set[str] = set()

    def add(specs: list[ToolSpec | None]) -> None:
        for t in specs:
            if t is not None and t.name not in seen:
                seen.add(t.name)
                built.tools.append(t)

    sql = cfgt.get("sql")
    if sql:
        add(_sql_tools(sql.get("engine") or "duckdb", ctx, built))
    for m in cfgt.get("mcp") or []:
        add(_mcp_tools(m["server_id"], m.get("tools"), built, ctx))
    for g in cfgt.get("vyx") or []:
        add([_vyx_tool(g, ctx, built)])
    for v in cfgt.get("vector") or []:
        add([_vector_tool(v, ctx, built)])
    for ref in cfgt.get("skills") or []:
        sk = agent_store.get_skill(ref["name"], ref.get("version"))
        if sk is None:
            built.warnings.append(f"Skill '{ref['name']}' no longer exists")
            continue
        if not rbac.can_object(ctx.principal["id"], "skill", ref["name"], "CAN_USE"):
            built.warnings.append(f"Your account may not use skill '{ref['name']}', so it was left out")
            continue
        if sk["instructions"]:
            built.instructions.append(f"Skill '{sk['name']}': {sk['instructions']}")
        for allowed in sk["allowed_tools"]:
            kind, _, rest = allowed.partition(":")
            if kind == "sql":
                add(_sql_tools((sql or {}).get("engine") or "duckdb", ctx, built))
            elif kind == "mcp":
                server_id, _, tool = rest.partition(":")
                add(_mcp_tools(server_id, [tool], built, ctx))
            elif kind == "vector":
                add([_vector_tool(rest, ctx, built)])
            elif kind == "vyx":
                add([_vyx_tool(rest, ctx, built)])
        if sk["python_code"] and not ctx.holds(workspace.SKILL_PERMISSION):
            built.warnings.append(f"Skill '{sk['name']}' runs Python and your account lacks the '{workspace.SKILL_PERMISSION}' permission, so its Python tools were left out")
        else:
            add(_skill_tools(sk))
    built.tools = enforce.filter_specs(built.tools, built.warnings)  # tools the AI governance policy does not allow are not offered to the model
    if any(t.name == "run_sql" for t in built.tools):
        built.instructions.append("For data questions, call list_tables, then describe_table for the tables you need, then run_sql. Qualify tables as schema.table. Base every number on query results.")
    if any(t.kind == "vector" for t in built.tools):
        built.instructions.append("For questions about documents or knowledge, call the search tools and answer only from the passages they return. Say so when nothing relevant comes back.")
    return built
