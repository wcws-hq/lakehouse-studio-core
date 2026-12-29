# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The MCP server registry as agents, the Playground and the router use it: discovery, allow-lists, access checks and calls that respect all three."""
import re
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app import secrets_manager
from app.auth import rbac
from app.governance import context as governance
from app.mcp.client import McpError, manager, result_text
from app.stores import mcp as store
from app.agents.db import now_iso

KIND = "mcp-server"


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "server"


def tool_name(server: dict[str, Any], tool: str) -> str:
    """Name a model sees for a registry tool: unique across servers and valid for function calling."""
    return f"mcp__{slug(server['name'])}__{re.sub(r'[^a-zA-Z0-9_-]', '_', tool)}"[:64]


def permitted(principal: dict[str, Any], server_id: str, needed: str) -> bool:
    """Whether the principal holds `needed` on the server: its creator and administrators always do, everyone else through an access-list entry (or, in a workspace in `open`
    mode, read-only through the shared default)."""
    return rbac.can_object(principal["id"], KIND, server_id, needed)


def can_manage(principal: dict[str, Any], s: dict[str, Any]) -> bool:
    """Who sees and may change connection details: administrators, users who manage engines, and CAN_MANAGE holders of a restricted server."""
    return rbac.has_any(principal["id"], "admin.manage", "engines.manage") or rbac.holds_explicitly(principal["id"], KIND, s["id"], "CAN_MANAGE")


def visible(servers: list[dict[str, Any]], principal: dict[str, Any]) -> list[dict[str, Any]]:
    ok = rbac.visible(principal["id"], KIND, [s["id"] for s in servers], "CAN_VIEW")
    return [s for s in servers if s["id"] in ok]


SECRET_NAME = re.compile(r"authorization|key|token|secret|password", re.I)


def mask_url(url: str | None) -> str | None:
    """Keep scheme, host and path; hide userinfo and query values."""
    if not url:
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return "***"
    userinfo, at, host = parts.netloc.rpartition("@")
    if at:
        user, colon, _ = userinfo.partition(":")
        host = f"{user}:***@{host}" if colon else f"***@{host}"
    query = "&".join(f"{k}{sep}***" if sep else k for k, sep, _ in (q.partition("=") for q in parts.query.split("&") if q))
    return urlunsplit((parts.scheme, host, parts.path, query, ""))


def mask_args(args: list[str]) -> list[str]:
    """Hide the value of secret-looking options (`--token=x`, `--api-key x`, `KEY=x`) and credentials inside URL arguments."""
    out: list[str] = []
    hide_next = False
    for a in args:
        if hide_next:
            out.append("***")
            hide_next = False
        elif re.match(r"^https?://", a):
            out.append(mask_url(a) or a)
        elif "=" in a:
            name, _, value = a.partition("=")
            out.append(f"{name}=***" if SECRET_NAME.search(name) else f"{name}={mask_url(value)}" if re.match(r"^https?://", value) else a)
        elif a.startswith("-") and SECRET_NAME.search(a):
            out.append(a)
            hide_next = True
        else:
            out.append(a)
    return out


def view(s: dict[str, Any], principal: dict[str, Any]) -> dict[str, Any]:
    """The server as the API shows it. Only managers see the real URL and arguments, which may carry tokens."""
    allowed = s["allowed_tools"]
    status = "disabled" if not s["enabled"] else s["status"]
    manage = can_manage(principal, s)
    return {"id": s["id"], "name": s["name"], "description": s["description"], "transport": s["transport"], "url": s["url"] if manage else mask_url(s["url"]), "command": s["command"],
            "args": s["args"] if manage else mask_args(s["args"]),
            "env_keys": s["env_keys"], "auth_type": s["auth_type"], "auth_header_name": s["auth_header_name"], "has_secret": s["has_secret"], "enabled": s["enabled"],
            "allowed_tools": allowed, "status": status, "error": s["error"], "last_checked": s["last_checked"], "latency_ms": s["latency_ms"],
            "tools": [{**t, "allowed": allowed is None or t["name"] in allowed} for t in s["tools"]], "created_at": s["created_at"], "updated_at": s["updated_at"]}


def _with_secrets(s: dict[str, Any], principal: dict[str, Any], redactor: secrets_manager.Redactor) -> dict[str, Any]:
    """The connection settings with `{{secrets/...}}` in the env values and the auth value replaced. The stored server keeps the reference text."""
    try:
        context = f"MCP server {s['name']}"
        return {**s, "env": secrets_manager.resolve(s.get("env") or {}, principal, context, redactor),
                "auth_secret": secrets_manager.resolve(s.get("auth_secret") or "", principal, context, redactor)}
    except secrets_manager.ResolutionError as e:
        raise McpError(str(e)) from None


async def discover(server_id: str, principal: dict[str, Any] | None = None) -> dict[str, Any]:
    """Connect, list tools and store the outcome (tools, status, error, latency). Returns the stored server. Secret references in the
    server's settings resolve for `principal` (default: the current principal)."""
    s = store.get_server(server_id, secrets=True)
    if s is None:
        raise KeyError(server_id)
    if not s["enabled"]:
        await manager.drop(server_id)
        return store.update_server(server_id, {"status": "disabled", "error": None, "last_checked": now_iso()}) or s
    t0 = time.perf_counter()
    redactor = secrets_manager.Redactor()
    try:
        tools = await manager.list_tools(server_id, _with_secrets(s, principal or governance.current_principal(), redactor))
        fields: dict[str, Any] = {"tools": tools, "status": "connected", "error": None}
    except McpError as e:
        fields = {"status": "error", "error": redactor.mask(str(e))}
    fields |= {"last_checked": now_iso(), "latency_ms": round((time.perf_counter() - t0) * 1000)}
    return store.update_server(server_id, fields) or s


def allowed_tools(s: dict[str, Any]) -> list[dict[str, Any]]:
    allowed = s["allowed_tools"]
    return [t for t in s["tools"] if allowed is None or t["name"] in allowed]


async def call(server_id: str, tool: str, arguments: dict[str, Any], principal: dict[str, Any], *, governed: bool = False) -> dict[str, Any]:
    """Call a tool of a registered server as `principal`, who needs CAN_USE on it. The server must be enabled and the tool allow-listed.
    Secret references in the server's env and auth value resolve for `principal` too, who needs CAN_USE on those secrets.
    `governed` is true when a model chose the call (agents, the Playground): the AI governance policy in force must allow the server (`allowed_mcp_servers`)."""
    s = store.get_server(server_id, secrets=True)
    if s is None:
        raise McpError("The MCP server is no longer registered")
    if not permitted(principal, server_id, "CAN_USE"):
        raise McpError(f"Your account may not use MCP server '{s['name']}'")
    if not s["enabled"]:
        raise McpError(f"MCP server '{s['name']}' is disabled")
    if s["allowed_tools"] is not None and tool not in s["allowed_tools"]:
        raise McpError(f"Tool '{tool}' is not allowed on MCP server '{s['name']}'")
    if governed:
        from app.ai.governance import enforce  # local: governance reads the stores this module's callers also read
        why = enforce.tool_refusal(tool, mcp_server=s["name"])
        if why is not None:
            raise McpError(why)
    redactor = secrets_manager.Redactor()
    cfg = _with_secrets(s, principal, redactor)
    try:
        return await manager.call_tool(server_id, cfg, tool, arguments)
    except McpError as e:
        raise McpError(redactor.mask(str(e))) from e


async def call_text(server_id: str, tool: str, arguments: dict[str, Any], principal: dict[str, Any], *, governed: bool = False) -> tuple[str, bool]:
    res = await call(server_id, tool, arguments, principal, governed=governed)
    return result_text(res), res["is_error"]
