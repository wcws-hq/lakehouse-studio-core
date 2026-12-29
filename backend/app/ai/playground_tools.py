# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Built-in tools the Playground offers to a model and runs itself: they read the workspace's own data through the same engines and the same
read-only SQL checks as Vyx, so a model can look at tables instead of guessing. Any other tool a user defines is only described to the
model; the user supplies its result by hand."""
import json
from typing import Any, Callable

from app.ai import context, sqlkit
from app.ai.governance import datarules, enforce
from app.auth import rbac
from app.engines import EngineError, engine_names, get_engine

ROW_LIMIT = 50
MAX_RESULT_CHARS = 12000


def _engine(args: dict[str, Any]) -> str:
    names = engine_names()
    wanted = args.get("engine")
    if wanted:
        if wanted not in names:
            raise EngineError(f"Unknown engine '{wanted}'. Available: {', '.join(names)}")
        return wanted
    return "duckdb" if "duckdb" in names else names[0]


def _list_tables(args: dict[str, Any]) -> Any:
    return {"engine": _engine(args), "tables": context.list_tables(_engine(args))[:300]}


def _describe_table(args: dict[str, Any]) -> Any:
    engine, schema, table = _engine(args), str(args.get("schema") or ""), str(args.get("table") or "")
    if not schema or not table:
        raise EngineError("Both schema and table are required")
    cols = context.visible_columns(engine, schema, table)
    if not cols:
        raise EngineError(f"{schema}.{table} does not exist or has no columns")
    cols, _ = datarules.schema_columns(schema, table, cols)  # columns the AI governance policy keeps out of prompts
    return {"engine": engine, "table": f"{schema}.{table}", "columns": cols}


def _run_sql(args: dict[str, Any]) -> Any:
    engine = _engine(args)
    checked = sqlkit.validate(str(args.get("sql") or ""), engine, allowed=None)
    if not checked.ok:
        raise EngineError(checked.error or "The statement was rejected")
    res = get_engine(engine).execute(checked.sql, ROW_LIMIT)
    columns, rows, report = datarules.prepare(res.columns, res.rows, checked.tables)
    out = {"engine": engine, "columns": columns, "rows": rows, "truncated": res.truncated, "row_limit": ROW_LIMIT}
    if report["dropped_columns"] or report["truncated_rows"]:
        out["policy"] = report  # tells the model (and the person reading the transcript) why values are missing
    return out


_ENGINE_PROP = {"type": "string", "description": "Engine to use. Defaults to duckdb when it exists."}

TOOLS: dict[str, dict[str, Any]] = {
    "lakehouse_list_tables": {
        "description": "List the tables and views in the workspace, with their schema names.",
        "parameters": {"type": "object", "properties": {"engine": _ENGINE_PROP}},
        "run": _list_tables,
    },
    "lakehouse_describe_table": {
        "description": "List the columns and types of one table.",
        "parameters": {"type": "object", "properties": {"schema": {"type": "string", "description": "Schema name"}, "table": {"type": "string", "description": "Table name"},
                                                         "engine": _ENGINE_PROP}, "required": ["schema", "table"]},
        "run": _describe_table,
    },
    "lakehouse_run_sql": {
        "description": f"Run one read-only SQL SELECT statement and return up to {ROW_LIMIT} rows. Qualify tables as schema.table.",
        "parameters": {"type": "object", "properties": {"sql": {"type": "string", "description": "A single SELECT statement"}, "engine": _ENGINE_PROP}, "required": ["sql"]},
        "run": _run_sql,
    },
}


def _may_use(name: str, principal: dict[str, Any] | None) -> bool:
    return name != "lakehouse_run_sql" or bool(principal and rbac.has_permission(principal["id"], "sql.execute"))


def definitions(principal: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The built-in tools in the shape the UI lists them: name, description and JSON-schema parameters, then MCP, agent and skill tools with a `group`.
    A tool the principal may not run (SQL without `sql.execute`) is left out; `run` refuses it as well."""
    from app.agents import playground_bridge
    return [{"name": n, "description": t["description"], "parameters": t["parameters"]} for n, t in TOOLS.items() if principal is None or _may_use(n, principal)] + playground_bridge.definitions(principal)


def is_builtin(name: str) -> bool:
    from app.agents import playground_bridge
    return name in TOOLS or playground_bridge.is_extra(name)


def openai_tool(name: str) -> dict[str, Any]:
    if name not in TOOLS:
        from app.agents import playground_bridge
        return playground_bridge.openai_tool(name)
    t = TOOLS[name]
    return {"type": "function", "function": {"name": name, "description": t["description"], "parameters": t["parameters"]}}


def refusal(name: str) -> str | None:
    """Why the AI governance policy in force does not let the model use the tool `name` (built-in, function, agent, skill or MCP tool), else None. An MCP tool is
    judged by its server's name, every other tool by its own name."""
    from app.agents import playground_bridge
    return enforce.tool_refusal(name, mcp_server=playground_bridge.server_name_of(name))


def run(name: str, arguments: str, principal: dict[str, Any] | None = None) -> tuple[str, bool]:
    """Execute a built-in tool for the arguments a model wrote. Returns (result text, failed). Failures are returned as text so the model can react.
    MCP, agent and skill tools run as `principal`, the user who is chatting. A tool the policy does not allow is refused with a message naming the policy."""
    why = refusal(name)
    if why is not None:
        return json.dumps({"error": why}), True
    if name not in TOOLS:
        from app.agents import playground_bridge
        return playground_bridge.run(name, arguments, principal or {})
    fn: Callable[[dict[str, Any]], Any] = TOOLS[name]["run"]
    if not _may_use(name, principal):
        return json.dumps({"error": "Your account lacks the 'sql.execute' permission needed for this tool"}), True
    try:
        args = json.loads(arguments or "{}")
        if not isinstance(args, dict):
            raise ValueError("Arguments must be a JSON object")
        text = json.dumps(fn(args), default=str)
        failed = False
    except (EngineError, ValueError) as e:
        text, failed = json.dumps({"error": str(e)}), True
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + "... (truncated)"
    return text, failed
