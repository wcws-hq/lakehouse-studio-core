# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Page tokens for list routes without touching their handlers.

A list route declares itself on its decorator (or says why it needs no paging: `**bounded("fixed catalogue of 12 engines")`):

    @router.get("", **paged("items"))                        # {"items": [...]}: the handler returns the whole (filtered) list, this layer cuts the page
    @router.get("", **paged(None, default=200))              # a bare JSON array: the next page token travels in the X-Next-Page-Token header
    @router.get("", **paged("items", mode="offset", maximum=99))   # the handler already takes limit/offset: page_token becomes an offset inside the token
    @router.get("", **paged("items", mode="cursor"))         # the handler already takes cursor/limit and answers next_cursor: the cursor goes inside the token
    @router.get("", **paged("items", mode="native"))         # the handler pages itself with app.pagination (keyset): documentation and inventory only

`PageMiddleware` (pure ASGI, innermost, so it sees the signed-in person) answers the paging parameters of those routes. What a caller who sends no paging
parameter sees does not change, except that a `slice` list never returns more than `default` items (the safety cap): when it had more, the response carries
`next_page_token` (or the header for a bare array) so nothing is silently lost. `offset` and `cursor` routes keep their own limits for callers that send no
paging parameter.

The handler's list is already filtered by what the caller may see, so a page is never short because items were hidden and a total is whatever the handler
counted for that caller. `paged` also adds `page_size` and `page_token` to the route's OpenAPI document and an `x-paged` extension that the inventory reads.
"""
import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode

from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from app import pagination as pg

_ABSENT = object()


@dataclass(frozen=True)
class Spec:
    items: str | None  # dotted key of the list inside the JSON object, None when the body is the list
    mode: str  # slice | offset | cursor | native
    default: int
    maximum: int
    ident: tuple[str, ...] = ()  # fields that identify an item (slice mode); the first present one is used, else the whole item
    limit_param: str = "limit"
    offset_param: str = "offset"
    cursor_param: str = "cursor"
    next_cursor: str = "next_cursor"


def paged(items: str | None, *, mode: str = "slice", default: int = pg.SAFETY_DEFAULT, maximum: int = pg.CEILING, ident: tuple[str, ...] = (), declare: bool = True,
          limit_param: str = "limit", offset_param: str = "offset", cursor_param: str = "cursor", next_cursor: str = "next_cursor") -> dict[str, Any]:
    """Keyword arguments for the route decorator: `@router.get(path, **paged("items"))`."""
    if mode not in ("slice", "offset", "cursor", "native"):
        raise ValueError(f"unknown paging mode {mode!r}")
    maximum = min(maximum, pg.CEILING)
    if not 1 <= default <= maximum:
        raise ValueError("default page size must be between 1 and the maximum")
    spec = {"items": items, "mode": mode, "default": default, "maximum": maximum, "ident": list(ident), "limit_param": limit_param, "offset_param": offset_param,
            "cursor_param": cursor_param, "next_cursor": next_cursor}
    extra: dict[str, Any] = {"x-paged": spec}
    if declare:
        extra["parameters"] = [
            {"name": pg.PAGE_SIZE, "in": "query", "required": False, "schema": {"type": "integer", "minimum": 1, "maximum": maximum, "default": default},
             "description": f"Items per page (default {default}, at most {maximum}; a larger value is reduced to {maximum}). Whole numbers from 1 only: anything else is a 400."},
            {"name": pg.PAGE_TOKEN, "in": "query", "required": False, "schema": {"type": "string", "maxLength": pg.MAX_TOKEN_CHARS},
             "description": "The next_page_token of the previous page (the X-Next-Page-Token header when the response is a bare array). Bound to the caller, the route and "
                            "the other query parameters; expires; never edit it."}]
    return {"openapi_extra": extra}


def bounded(reason: str) -> dict[str, Any]:
    """Marks a GET route that returns a collection but is deliberately not paged because the response cannot grow without limit: a fixed catalogue or enumeration, a
    list the server itself caps, a list of at most a handful of items by design. The reason is the audit trail (it appears in the OpenAPI document as `x-bounded`)."""
    if not reason.strip():
        raise ValueError("say why the collection is bounded")
    return {"openapi_extra": {"x-bounded": reason}}


@dataclass(frozen=True)
class Entry:
    template: str
    spec: Spec | None  # None: a GET route that does not page (it still takes part in matching, so a literal route is never taken for a paged template)
    regex: re.Pattern[str]
    order: int


_by_prefix: dict[str, list[Entry]] = {}
_wild: list[Entry] = []


def _iter_routes(routes: Any):
    """Every concrete route of the application. FastAPI keeps routers included into the app unexpanded; each one yields its routes with the prefix applied."""
    for route in routes:
        expand = getattr(route, "effective_route_contexts", None)
        if expand is not None:
            yield from expand()
        elif isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "routes"):
            yield from _iter_routes(route.routes)


def specs(app: FastAPI) -> dict[str, Spec]:
    """Route template -> declaration, for every GET route that carries `paged(...)`."""
    found: dict[str, Spec] = {}
    for route in _iter_routes(app.routes):
        extra = route.openapi_extra
        if extra and "x-paged" in extra and "GET" in route.methods:
            raw = dict(extra["x-paged"])
            raw["ident"] = tuple(raw.get("ident") or ())
            found[route.path_format] = Spec(**raw)
    return found


def _dedupe_openapi(app: FastAPI) -> None:
    """A route that already declares page_token (its own) must not list it twice in the OpenAPI document: the handler's own declaration stays."""
    original = app.openapi
    if getattr(original, "_paged", False):
        return

    def openapi() -> dict[str, Any]:
        cached = app.openapi_schema is not None
        schema = original()
        if not cached:
            for item in schema.get("paths", {}).values():
                for op in item.values():
                    params = op.get("parameters") if isinstance(op, dict) else None
                    if params:
                        seen: set[tuple[str, str]] = set()
                        op["parameters"] = [x for x in params if not ((x["name"], x["in"]) in seen or seen.add((x["name"], x["in"])))]
        return schema
    openapi._paged = True  # type: ignore[attr-defined]
    app.openapi = openapi  # type: ignore[method-assign]


def _prefix(path: str) -> str:
    return "/".join(path.split("/")[:3])


def install(app: FastAPI) -> None:
    """Called once after the routers are mounted: index every GET route in matching order, so the middleware resolves a path exactly as the router would."""
    _by_prefix.clear()
    _wild.clear()
    _dedupe_openapi(app)
    for order, route in enumerate(r for r in _iter_routes(app.routes) if "GET" in r.methods):
        spec = None
        extra = route.openapi_extra
        if extra and "x-paged" in extra:
            raw = dict(extra["x-paged"])
            raw["ident"] = tuple(raw.get("ident") or ())
            spec = Spec(**raw)
            spec = None if spec.mode == "native" else spec
        entry = Entry(route.path_format, spec, route.path_regex, order)
        head = _prefix(route.path_format)
        (_wild if "{" in head else _by_prefix.setdefault(head, [])).append(entry)


def _lookup(path: str) -> Entry | None:
    candidates = sorted([*_by_prefix.get(_prefix(path), ()), *_wild], key=lambda e: e.order) if _wild else _by_prefix.get(_prefix(path), ())
    hit = next((e for e in candidates if e.regex.match(path)), None)
    return hit if hit is not None and hit.spec is not None else None


def _dig(data: Any, dotted: str | None) -> tuple[Any, Any]:
    """(container, key) of the list the route pages, or (None, None) when the response is not shaped as declared."""
    if dotted is None:
        return (data, _ABSENT) if isinstance(data, list) else (None, None)
    node: Any = data
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node.get(part) if isinstance(node, dict) else None
    if isinstance(node, dict) and isinstance(node.get(parts[-1]), list):
        return node, parts[-1]
    return None, None


def _items(container: Any, key: Any) -> list[Any]:
    return container if key is _ABSENT else container[key]


def _identity(spec: Spec):
    if not spec.ident:
        return None

    def ident(item: Any) -> str:
        if isinstance(item, dict):
            for k in spec.ident:
                if item.get(k) is not None:
                    return f"{k}:{item[k]}"
        return pg._identity(item)  # noqa: SLF001
    return ident


def _dumps(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _slice(spec: Spec, pager: pg.Pager, raw: bytes) -> tuple[bytes, str | None] | None:
    data = json.loads(raw)
    container, key = _dig(data, spec.items)
    if container is None:
        return None
    page, token = pg.slice_list(pager, _items(container, key), _identity(spec))
    if token is None and len(_items(container, key)) == len(page):
        return None  # nothing was cut: the handler's own bytes stand
    if key is _ABSENT:
        data = page
    else:
        container[key] = page
        container.pop(pg.NEXT_TOKEN, None)
        if token:
            container[pg.NEXT_TOKEN] = token
    return _dumps(data), token


def _offset(spec: Spec, pager: pg.Pager, offset: int, raw: bytes) -> tuple[bytes, str | None] | None:
    data = json.loads(raw)
    container, key = _dig(data, spec.items)
    if container is None:
        return None
    page, token = pg.offset_finish(pager, _items(container, key), offset)
    if key is _ABSENT:
        data = page
    else:
        container[key] = page
        container.pop(pg.NEXT_TOKEN, None)
        if token:
            container[pg.NEXT_TOKEN] = token
    return _dumps(data), token


def _cursor(spec: Spec, pager: pg.Pager, raw: bytes) -> tuple[bytes, str | None] | None:
    data = json.loads(raw)
    if not isinstance(data, dict):
        return None
    nxt = data.get(spec.next_cursor)
    token = pager.token({"c": str(nxt)}) if nxt else None
    data.pop(pg.NEXT_TOKEN, None)
    if token:
        data[pg.NEXT_TOKEN] = token
    return _dumps(data), token


def _requery(query: list[tuple[str, str]], drop: set[str], add: list[tuple[str, str]]) -> bytes:
    return urlencode([(k, v) for k, v in query if k not in drop] + add).encode("latin-1")


def _header(headers: list[tuple[bytes, bytes]], name: bytes) -> bytes | None:
    return next((v for k, v in headers if k.lower() == name), None)


class PageMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("method") != "GET" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)
        entry = _lookup(scope["path"])
        if entry is None:
            return await self.app(scope, receive, send)
        spec = entry.spec
        query = parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)
        exclusive = {"offset": (spec.offset_param,), "cursor": (spec.cursor_param,)}.get(spec.mode, ())
        try:
            pager = pg.pager_for(sub=pg.principal_id(scope), route=entry.template, path=scope["path"], query=query, default=spec.default, maximum=spec.maximum,
                                 exclusive=exclusive)
        except pg.PageError as e:
            return await JSONResponse({"detail": e.detail}, status_code=400)(scope, receive, send)
        if spec.mode != "slice" and not pager.active:
            return await self.app(scope, receive, send)  # a caller that does not page keeps the route's own limits
        inner = scope
        offset = 0
        try:
            if spec.mode == "offset":
                offset = pg.offset_of(pager)
                inner = {**scope, "query_string": _requery(query, {pg.PAGE_SIZE, pg.PAGE_TOKEN, spec.limit_param, spec.offset_param},
                                                           [(spec.limit_param, str(pager.size + 1)), (spec.offset_param, str(offset))])}
            elif spec.mode == "cursor":
                state = pager.state or {}
                cursor = state.get("c")
                if pager.state is not None and not isinstance(cursor, str):
                    raise pg.PageError("page_token is not valid for this request")
                inner = {**scope, "query_string": _requery(query, {pg.PAGE_SIZE, pg.PAGE_TOKEN, spec.limit_param, spec.cursor_param},
                                                           [(spec.limit_param, str(pager.size))] + ([(spec.cursor_param, cursor)] if cursor else []))}
        except pg.PageError as e:
            return await JSONResponse({"detail": e.detail}, status_code=400)(scope, receive, send)
        start: dict[str, Any] | None = None
        chunks: list[bytes] = []
        direct = False

        async def intercept(message: dict[str, Any]) -> None:
            nonlocal start, direct
            if direct:
                return await send(message)
            if message["type"] == "http.response.start":
                headers = message.get("headers", [])
                ctype = (_header(headers, b"content-type") or b"").lower()
                if message["status"] != 200 or b"json" not in ctype or _header(headers, b"content-encoding"):
                    direct = True
                    return await send(message)
                start = message
                return
            chunks.append(message.get("body", b""))

        await self.app(inner, receive, intercept)
        if direct or start is None:
            return
        raw = b"".join(chunks)

        def cut() -> tuple[bytes, str | None] | None:
            if spec.mode == "slice":
                return _slice(spec, pager, raw)
            if spec.mode == "offset":
                return _offset(spec, pager, offset, raw)
            return _cursor(spec, pager, raw)

        try:
            result = await run_in_threadpool(cut) if len(raw) > 32768 else cut()
        except pg.PageError as e:
            return await JSONResponse({"detail": e.detail}, status_code=400)(scope, receive, send)
        except ValueError:  # not JSON after all: hand it over as it came
            result = None
        body, token = result if result is not None else (raw, None)
        headers = [(k, v) for k, v in start["headers"] if k.lower() not in (b"content-length", pg.NEXT_HEADER.lower().encode())]
        headers.append((b"content-length", str(len(body)).encode()))
        if token and spec.items is None:
            headers.append((pg.NEXT_HEADER.lower().encode(), token.encode()))
        await send({**start, "headers": headers})
        await send({"type": "http.response.body", "body": body})
