# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""MCP: the registry of external MCP servers (/api/mcp) and Lakehouse Studio's own MCP server (/mcp)."""
import asyncio
import re
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app import pagination as pg
from app.auth import rbac, scopes
from app.mcp import registry, server as hosted
from app.mcp.client import McpError, check_url, manager
from app.pagination_routes import paged
from app.routers.ml_permissions import require_visible
from app.routers.settings import audit, current_principal
from app.stores import mcp as store
from app.stores import ml as ml_store


@asynccontextmanager
async def _lifespan(_: Any) -> AsyncIterator[None]:
    async with hosted.asgi.router.lifespan_context(hosted.asgi):
        yield
    await asyncio.to_thread(manager.shutdown)


router = APIRouter(lifespan=_lifespan)
router.add_route(hosted.PATH, hosted.HostedMcp(hosted.asgi), methods=["GET", "POST", "DELETE"], include_in_schema=False)
api = APIRouter(prefix="/api/mcp", tags=["mcp"])

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,62}$")
TOKEN_PAGE = "/settings/user/developer/access-tokens"


def _server_or_404(server_id: str, p: dict[str, Any], needed: str = "CAN_VIEW") -> dict[str, Any]:
    """The server with its stored credentials (callers only ever return it through `registry.view`, which masks them), 404 when it does not exist or the caller cannot see
    it, 403 when they can see it but lack `needed`."""
    s = store.get_server(server_id, secrets=True)
    if s is None:
        raise HTTPException(status_code=404, detail="MCP server not found")
    require_visible(p, registry.KIND, server_id, needed, "MCP server not found")
    return s


def _stdio_permission(p: dict[str, Any]) -> None:
    """A stdio server runs a command on the host, which is as powerful as changing engines."""
    if not rbac.has_permission(p["id"], "engines.manage"):
        raise HTTPException(status_code=403, detail="Only users who may manage engines can register a server that runs a local command")


def _admin_permission(p: dict[str, Any]) -> None:
    """The allow-list decides which tools agents and the Playground may run with the server's shared credentials."""
    if not rbac.has_any(p["id"], "admin.manage", "engines.manage"):
        raise HTTPException(status_code=403, detail="Only administrators and users who may manage engines can change a server's allowed tools")


async def _check(transport: str, url: str | None, command: str | None, auth_type: str, header: str | None) -> None:
    if transport in ("http", "sse"):
        try:
            host = (urlsplit(url or "").hostname or "").lower()
        except ValueError:
            host = ""
        if not url or not re.match(r"^https?://[^\s]+$", url) or not host:
            raise HTTPException(status_code=400, detail="Enter the server URL, starting with http:// or https://")
        try:
            await check_url(url)
        except McpError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    elif not command or not command.strip():
        raise HTTPException(status_code=400, detail="Enter the command that starts the server")
    if auth_type == "header" and not (header or "").strip():
        raise HTTPException(status_code=400, detail="Enter the header name that carries the secret")


class ServerIn(BaseModel):
    name: str
    description: str = Field("", max_length=1000)
    transport: Literal["http", "sse", "stdio"]
    url: str | None = None
    command: str | None = None
    args: list[str] = []
    env: dict[str, str] = {}
    auth_type: Literal["none", "bearer", "header"] = "none"
    auth_value: str = ""
    auth_header_name: str | None = None
    enabled: bool = True


class ServerPatch(BaseModel):
    name: str | None = None
    description: str | None = Field(None, max_length=1000)
    transport: Literal["http", "sse", "stdio"] | None = None
    url: str | None = None
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str | None] | None = None
    auth_type: Literal["none", "bearer", "header"] | None = None
    auth_value: str | None = None
    auth_header_name: str | None = None
    enabled: bool | None = None


@api.get("/servers", **paged("items", mode="native", default=1000, maximum=1000))
def list_servers(request: Request, p: dict[str, Any] = Depends(current_principal)):
    with rbac.bulk_ml():
        page, token = pg.keyset_slice(pg.from_request(request, default=1000, maximum=1000), registry.visible(store.list_servers(), p), lambda s: [s["name"], s["id"]])  # visible first, then the page
        return {"items": [registry.view(s, p) for s in page], **({pg.NEXT_TOKEN: token} if token else {})}


@api.post("/servers", status_code=201)
async def create_server(body: ServerIn, p: dict[str, Any] = Depends(current_principal)):
    if not NAME_RE.match(body.name):
        raise HTTPException(status_code=400, detail="Names start with a letter or digit and use letters, digits, spaces, dots, dashes and underscores")
    if body.transport == "stdio":
        _stdio_permission(p)
    await _check(body.transport, body.url, body.command, body.auth_type, body.auth_header_name)
    try:
        s = store.create_server(name=body.name, description=body.description, transport=body.transport, url=body.url if body.transport != "stdio" else None,
                                command=body.command if body.transport == "stdio" else None, args=body.args if body.transport == "stdio" else [],
                                env=body.env if body.transport == "stdio" else {}, auth_type=body.auth_type if body.transport != "stdio" else "none",
                                auth_header_name=body.auth_header_name, auth_value=body.auth_value if body.auth_type != "none" else "", enabled=body.enabled)
    except store.Conflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    ml_store.set_owner(registry.KIND, s["id"], p["username"])
    audit(p, "mcp.server.create", "mcp-server", s["id"], s["name"], {"transport": s["transport"]})
    return registry.view(await registry.discover(s["id"], p), p)


@api.get("/servers/{server_id}")
def get_server(server_id: str, p: dict[str, Any] = Depends(current_principal)):
    return registry.view(_server_or_404(server_id, p), p)


@api.patch("/servers/{server_id}")
async def patch_server(server_id: str, body: ServerPatch, p: dict[str, Any] = Depends(current_principal)):
    cur = _server_or_404(server_id, p, "CAN_MANAGE")
    fields = body.model_dump(exclude_unset=True)
    transport = fields.get("transport", cur["transport"])
    if transport == "stdio" or cur["transport"] == "stdio":
        _stdio_permission(p)
    if "name" in fields and not NAME_RE.match(fields["name"] or ""):
        raise HTTPException(status_code=400, detail="Names start with a letter or digit and use letters, digits, spaces, dots, dashes and underscores")
    update: dict[str, Any] = {k: v for k, v in fields.items() if k not in ("env", "auth_value")}
    if "env" in fields and fields["env"] is not None:
        env = dict(cur["env"])
        for k, v in fields["env"].items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        update["env"] = env
    merged = {**cur, **update}
    if merged["transport"] == "stdio":
        merged["auth_type"], update["auth_type"] = "none", "none"
        update["url"] = None
    else:
        update["command"], update["args"], update["env"] = None, [], {}
    if merged["auth_type"] == "none":
        update["auth_secret"] = ""
    elif fields.get("auth_value"):
        update["auth_secret"] = fields["auth_value"]
    await _check(merged["transport"], merged["url"], merged["command"], merged["auth_type"], merged["auth_header_name"])
    try:
        store.update_server(server_id, update)
    except store.Conflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    audit(p, "mcp.server.update", "mcp-server", server_id, merged["name"])
    return registry.view(await registry.discover(server_id, p), p)


@api.delete("/servers/{server_id}")
async def delete_server(server_id: str, p: dict[str, Any] = Depends(current_principal)):
    s = _server_or_404(server_id, p, "CAN_MANAGE")
    await manager.drop(server_id)
    store.delete_server(server_id)
    ml_store.delete_acl(registry.KIND, server_id)
    audit(p, "mcp.server.delete", "mcp-server", server_id, s["name"])
    return {"deleted": server_id}


@api.post("/servers/{server_id}/discover")
async def discover_server(server_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Reconnect and refresh the stored tool list. It rewrites what everyone sees of the server, so it needs CAN_MANAGE."""
    _server_or_404(server_id, p, "CAN_MANAGE")
    return registry.view(await registry.discover(server_id, p), p)


class AllowedIn(BaseModel):
    tools: list[str] | None


@api.put("/servers/{server_id}/allowed-tools")
def set_allowed(server_id: str, body: AllowedIn, p: dict[str, Any] = Depends(current_principal)):
    s = _server_or_404(server_id, p, "CAN_MANAGE")
    _admin_permission(p)
    if body.tools is not None:
        unknown = [t for t in body.tools if t not in {x["name"] for x in s["tools"]}]
        if unknown:
            raise HTTPException(status_code=400, detail=f"Not tools of this server: {', '.join(unknown)}")
    out = store.update_server(server_id, {"allowed_tools": body.tools})
    audit(p, "mcp.server.allow-list", "mcp-server", server_id, s["name"], {"tools": body.tools})
    return registry.view(out or s, p)


class CallIn(BaseModel):
    tool: str
    arguments: dict[str, Any] = {}


@api.post("/servers/{server_id}/call")
async def call_tool(server_id: str, body: CallIn, p: dict[str, Any] = Depends(current_principal)):
    s = _server_or_404(server_id, p, "CAN_USE")
    if not s["enabled"]:
        raise HTTPException(status_code=409, detail="Enable the server before calling its tools")
    if s["allowed_tools"] is not None and body.tool not in s["allowed_tools"]:
        raise HTTPException(status_code=403, detail=f"Tool '{body.tool}' is not allowed on this server")
    audit(p, "mcp.tool.test-call", "mcp-server", server_id, s["name"], {"tool": body.tool})
    try:
        res = await registry.call(server_id, body.tool, body.arguments, p)
    except McpError as e:
        return {"ok": False, "is_error": True, "content": [], "structured": None, "duration_ms": 0, "error": str(e)}
    return {"ok": not res["is_error"], "is_error": res["is_error"], "content": res["content"], "structured": res["structured"], "duration_ms": res["duration_ms"],
            "error": None if not res["is_error"] else (next((c.get("text") for c in res["content"] if c.get("type") == "text"), None) or "The tool reported an error")}


def public_url(request: Request) -> str:
    return str(request.base_url).rstrip("/") + hosted.PATH


@api.get("/hosted")
def hosted_info(request: Request, p: dict[str, Any] = Depends(current_principal)):
    url = public_url(request)
    py = ("import asyncio\nfrom mcp import Client\nfrom mcp.client.streamable_http import streamable_http_client\nfrom mcp.shared._httpx_utils import create_mcp_http_client\n\n\n"
          "async def main():\n    headers = {\"Authorization\": \"Bearer <YOUR_TOKEN>\"}\n    async with create_mcp_http_client(headers=headers) as http:\n"
          f"        async with Client(streamable_http_client(\"{url}\", http_client=http)) as client:\n"
          "            print([t.name for t in (await client.list_tools()).tools])\n"
          "            print(await client.call_tool(\"run_sql\", {\"sql\": \"select 1 as one\"}))\n\n\nasyncio.run(main())\n")
    return {"url": url, "transport": "streamable-http", "auth": "bearer", "token_page": TOKEN_PAGE, "tools": hosted.callable_tool_defs(p, scopes.active()), "prompts": hosted.prompt_defs(p),
            "snippets": {"claude_code": f"claude mcp add --transport http lakehouse-studio {url} --header \"Authorization: Bearer <YOUR_TOKEN>\"",
                         "cursor": '{\n  "mcpServers": {\n    "lakehouse-studio": {\n      "url": "' + url + '",\n      "headers": { "Authorization": "Bearer <YOUR_TOKEN>" }\n    }\n  }\n}',
                         "python": py}}


router.include_router(api)
