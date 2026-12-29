# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Connections to external MCP servers, owned by one background event loop so sessions (and stdio subprocesses) stay open between calls.

Each registered server gets a connection actor task that enters the official `mcp.Client` and then waits to be stopped. Callers on any
thread or loop use `list_tools`, `call_tool` and `drop`; a connection is rebuilt when the server's settings change or a call fails.
"""
import asyncio
import hashlib
import json
import logging
import threading
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, Awaitable, TypeVar

import httpx2
from mcp import Client
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import MCP_DEFAULT_SSE_READ_TIMEOUT, MCP_DEFAULT_TIMEOUT

from app import netsafe
from app.ops import hooks

log = logging.getLogger(__name__)
T = TypeVar("T")

CONNECT_TIMEOUT = 30
CALL_TIMEOUT = 90
MAX_TEXT = 20000


class McpError(Exception):
    """A user-visible failure talking to an MCP server."""


def _headers(cfg: dict[str, Any]) -> dict[str, str]:
    secret = cfg.get("auth_secret") or ""
    if cfg["auth_type"] == "bearer" and secret:
        return {"Authorization": f"Bearer {secret}"}
    if cfg["auth_type"] == "header" and secret and cfg.get("auth_header_name"):
        return {cfg["auth_header_name"]: secret}
    return {}


def fingerprint(cfg: dict[str, Any]) -> str:
    keys = ("transport", "url", "command", "args", "env", "auth_type", "auth_header_name", "auth_secret")
    return hashlib.sha256(json.dumps({k: cfg.get(k) for k in keys}, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class _Conn:
    fp: str
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    client: Client | None = None
    error: str | None = None
    task: asyncio.Task | None = None


_, _PinnedTransport = netsafe.transport_classes(httpx2)


def _safe_client(headers: dict[str, str] | None = None, timeout: httpx2.Timeout | None = None, auth: httpx2.Auth | None = None) -> httpx2.AsyncClient:
    """The SDK's default client (create_mcp_http_client) with a transport that resolves, judges and pins the address of every request."""
    kwargs: dict[str, Any] = {"transport": _PinnedTransport(), "timeout": timeout or httpx2.Timeout(MCP_DEFAULT_TIMEOUT, read=MCP_DEFAULT_SSE_READ_TIMEOUT)}
    if headers is not None:
        kwargs["headers"] = headers
    if auth is not None:
        kwargs["auth"] = auth
    return httpx2.AsyncClient(**kwargs)


async def check_url(url: str) -> None:
    """Refuse a URL whose host resolves to a metadata, link-local, loopback, private or other address the server does not connect to (see app.netsafe;
    LAKEHOUSE_FETCH_ALLOW_HOSTS lists deliberate exceptions such as a local MCP server). Run at registration; every connection and redirect is
    checked and pinned again by the client's transport."""
    try:
        await asyncio.to_thread(netsafe.check_url, url)
    except netsafe.Unresolvable:
        return  # the connection attempt reports it
    except netsafe.UnsafeTarget as e:
        raise McpError(str(e)) from e


async def _actor(conn: _Conn, cfg: dict[str, Any]) -> None:
    try:
        async with AsyncExitStack() as stack:
            transport = cfg["transport"]
            if transport == "stdio":
                target: Any = StdioServerParameters(command=cfg["command"], args=list(cfg.get("args") or []), env=dict(cfg.get("env") or {}))
                client = Client(target, read_timeout_seconds=CALL_TIMEOUT)
            elif transport == "http":
                await check_url(cfg["url"])
                http = await stack.enter_async_context(_safe_client(headers=_headers(cfg)))
                client = Client(streamable_http_client(cfg["url"], http_client=http), read_timeout_seconds=CALL_TIMEOUT)
            elif transport == "sse":
                await check_url(cfg["url"])
                client = Client(sse_client(cfg["url"], headers=_headers(cfg), httpx_client_factory=_safe_client), read_timeout_seconds=CALL_TIMEOUT)
            else:
                raise McpError(f"Unknown transport '{transport}'")
            conn.client = await stack.enter_async_context(client)
            conn.ready.set()
            await conn.stop.wait()
    except BaseException as e:  # noqa: BLE001 - transport and protocol errors alike end up as the connection's error text
        conn.error = _describe(e)
        if isinstance(e, asyncio.CancelledError):
            raise
    finally:
        conn.client = None
        conn.ready.set()


def _describe(e: BaseException) -> str:
    if isinstance(e, BaseExceptionGroup):
        parts = [_describe(x) for x in e.exceptions]
        return "; ".join(dict.fromkeys(parts))
    text = str(e).strip()
    return f"{type(e).__name__}: {text}" if text else type(e).__name__


class Manager:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        self._conns: dict[str, _Conn] = {}  # touched only on the manager loop

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                threading.Thread(target=loop.run_forever, name="mcp-client-loop", daemon=True).start()
                self._loop = loop
            return self._loop

    async def _run(self, coro: Awaitable[T]) -> T:
        """Run a coroutine on the manager loop and await it from the caller's loop."""
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, self._ensure_loop()))  # type: ignore[arg-type]

    def run_sync(self, coro: Awaitable[T], timeout: float = CONNECT_TIMEOUT + CALL_TIMEOUT + 5) -> T:
        return asyncio.run_coroutine_threadsafe(coro, self._ensure_loop()).result(timeout)  # type: ignore[arg-type]

    # ----- on the manager loop -----
    async def _connection(self, server_id: str, cfg: dict[str, Any]) -> Client:
        fp = fingerprint(cfg)
        conn = self._conns.get(server_id)
        if conn and conn.fp != fp:
            await self._close(server_id)
            conn = None
        if conn and conn.task and conn.task.done():
            self._conns.pop(server_id, None)
            conn = None
        if conn is None:
            conn = _Conn(fp)
            self._conns[server_id] = conn
            conn.task = asyncio.create_task(_actor(conn, cfg))
        try:
            await asyncio.wait_for(conn.ready.wait(), CONNECT_TIMEOUT)
        except asyncio.TimeoutError:
            await self._close(server_id)
            raise McpError(f"Timed out after {CONNECT_TIMEOUT}s connecting to the server") from None
        if conn.client is None:
            self._conns.pop(server_id, None)
            raise McpError(conn.error or "Could not connect to the server")
        return conn.client

    async def _close(self, server_id: str) -> None:
        conn = self._conns.pop(server_id, None)
        if conn is None:
            return
        conn.stop.set()
        if conn.task:
            try:
                await asyncio.wait_for(asyncio.shield(conn.task), 8)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001 - a stuck subprocess is cancelled below
                conn.task.cancel()
                await asyncio.gather(conn.task, return_exceptions=True)

    async def _with_client(self, server_id: str, cfg: dict[str, Any], fn, timeout: float) -> Any:
        for attempt in (0, 1):
            client = await self._connection(server_id, cfg)
            try:
                return await asyncio.wait_for(fn(client), timeout)
            except asyncio.TimeoutError:
                await self._close(server_id)
                raise McpError(f"The server did not answer within {int(timeout)}s") from None
            except Exception as e:  # noqa: BLE001
                # A dropped connection (server restarted, subprocess died) is retried once on a fresh connection; protocol errors are not.
                conn = self._conns.get(server_id)
                dead = conn is None or conn.task is None or conn.task.done() or type(e).__name__ in {"ClosedResourceError", "BrokenResourceError", "EndOfStream", "ConnectError"}
                if dead and attempt == 0:
                    await self._close(server_id)
                    continue
                raise McpError(_describe(e)) from e
        raise McpError("Could not reach the server")

    async def _list_tools(self, server_id: str, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        async def go(client: Client) -> list[dict[str, Any]]:
            tools: list[dict[str, Any]] = []
            cursor = None
            for _ in range(50):
                page = await client.list_tools(cursor=cursor, cache_mode="refresh")
                tools += [{"name": t.name, "description": t.description or "", "input_schema": _schema(t)} for t in page.tools]
                cursor = page.next_cursor
                if not cursor:
                    break
            return tools
        return await self._with_client(server_id, cfg, go, CONNECT_TIMEOUT)

    async def _call_tool(self, server_id: str, cfg: dict[str, Any], tool: str, arguments: dict[str, Any], timeout: float) -> dict[str, Any]:
        async def go(client: Client) -> Any:
            return await client.call_tool(tool, arguments)
        t0 = time.perf_counter()
        res = await self._with_client(server_id, cfg, go, timeout)
        return {**_normalize(res), "duration_ms": round((time.perf_counter() - t0) * 1000)}

    # ----- public, awaited from any loop -----
    async def list_tools(self, server_id: str, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        return await self._run(self._list_tools(server_id, cfg))

    async def call_tool(self, server_id: str, cfg: dict[str, Any], tool: str, arguments: dict[str, Any], timeout: float = CALL_TIMEOUT) -> dict[str, Any]:
        with hooks.mcp_call(tool, **{"mcp.server": server_id}):  # span and duration metric, made in the caller's context (app/ops/hooks.py)
            return await self._run(self._call_tool(server_id, cfg, tool, arguments, timeout))

    async def drop(self, server_id: str) -> None:
        if self._loop is not None:
            await self._run(self._close(server_id))

    def connected(self, server_id: str) -> bool:
        conn = self._conns.get(server_id)
        return bool(conn and conn.client is not None and conn.task and not conn.task.done())

    async def _close_all(self) -> None:
        for sid in list(self._conns):
            await self._close(sid)

    def shutdown(self) -> None:
        if self._loop is not None:
            try:
                self.run_sync(self._close_all(), 20)
            except Exception:  # noqa: BLE001 - shutting down anyway
                log.exception("Closing MCP connections failed")


def _schema(tool: Any) -> dict[str, Any]:
    raw = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}
    return dict(raw) if raw else {"type": "object", "properties": {}}


def _normalize(res: Any) -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    for item in res.content or []:
        d = item.model_dump(mode="json", exclude_none=True)
        if d.get("type") == "text":
            d["text"] = str(d.get("text", ""))[:MAX_TEXT]
        elif isinstance(d.get("data"), str) and len(d["data"]) > 200:
            d["data"] = d["data"][:200] + "..."
        content.append(d)
    structured = getattr(res, "structured_content", None)
    return {"is_error": bool(getattr(res, "is_error", False)), "content": content, "structured": structured}


def result_text(res: dict[str, Any]) -> str:
    """The text an agent or a model should see for a tool result."""
    texts = [c.get("text", "") for c in res["content"] if c.get("type") == "text"]
    if texts:
        return "\n".join(texts)
    if res.get("structured") is not None:
        return json.dumps(res["structured"], default=str)[:MAX_TEXT]
    return json.dumps(res["content"], default=str)[:MAX_TEXT]


manager = Manager()
