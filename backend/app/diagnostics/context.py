# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The per-request record diagnostics fills while a request runs, and the route templates every row is keyed by.

`ActivityMiddleware` (outermost diagnostics layer) creates a `RequestInfo` and binds it to a context variable; the authentication middleware adds who the
caller is (`bind`), `RouteTagMiddleware` (innermost) adds the route template and catches unhandled exceptions. Anything running inside the request, on the
event loop or in a worker thread (the context is copied into it), can read the same object through `current()`, which is how `capture()` knows the trace
id, the user and the route without being told.
"""
import re
import time
from contextvars import ContextVar
from functools import lru_cache
from typing import Any

_current: ContextVar["RequestInfo | None"] = ContextVar("diagnostics_request", default=None)


class RequestInfo:
    __slots__ = ("started", "method", "path", "route", "user_id", "username", "token_id", "via", "ip", "scope_denied", "denied_reason", "exc", "captured",
                 "status", "size", "request_id", "trace_id")

    def __init__(self, method: str, path: str) -> None:
        self.started = time.perf_counter()
        self.method, self.path = method, path
        self.route: str | None = None
        self.user_id: str | None = None
        self.username: str | None = None
        self.token_id: str | None = None
        self.via: str | None = None
        self.ip: str | None = None
        self.scope_denied: str | None = None
        self.denied_reason: str | None = None
        self.exc: BaseException | None = None
        self.captured = False
        self.status = 0
        self.size = 0
        self.request_id: str | None = None
        self.trace_id: str | None = None


def current() -> RequestInfo | None:
    return _current.get()


def bind_info(info: RequestInfo) -> Any:
    return _current.set(info)


def unbind_info(token: Any) -> None:
    _current.reset(token)


def bind(scope: dict[str, Any], principal: dict[str, Any] | None, token_id: str | None = None, via: str | None = None) -> None:
    """Called by the authentication middleware once it knows who is calling (or that nobody is): fills user, token and the caller's address."""
    info = _current.get()
    if info is None:
        return
    client = scope.get("client")
    if client:
        info.ip = client[0]
    if principal is not None:
        info.user_id, info.username = principal.get("id"), principal.get("username")
    info.token_id = token_id or ((principal or {}).get("token") or {}).get("id") or info.token_id
    info.via = via or info.via


def denied(kind: str, detail: str | None = None) -> None:
    """The request was refused for lack of permission (`permission`) or of token scope (`token_scope`)."""
    info = _current.get()
    if info is not None:
        info.scope_denied = kind
        info.denied_reason = (detail or "")[:200] or None


_SEGMENT_ID = re.compile(r"^(?:\d+|[0-9a-fA-F]{8,}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|[A-Za-z0-9_\-]{20,}|.*@.*)$")


@lru_cache(maxsize=4096)
def normalize_path(path: str, placeholder: str = "{id}") -> str:
    """A route template for a path no route matched (a 401 before routing, a 404): the query and fragment are dropped, and ids, numbers, hex strings, e-mail addresses
    and long tokens become `placeholder` (`{id}` for API paths, `:id` for pages)."""
    out = []
    for i, seg in enumerate(path.split("#", 1)[0].split("?", 1)[0].split("/")):
        if i > 1 and seg and _SEGMENT_ID.match(seg) and any(c.isdigit() for c in seg):
            out.append(placeholder)
        else:
            out.append(seg[:60])
    return "/".join(out)[:200] or "/"


def route_of(scope: dict[str, Any]) -> str | None:
    route = scope.get("route")
    template = getattr(route, "path_format", None) or getattr(route, "path", None)
    root = scope.get("root_path") or ""
    if template and root and template.startswith(root):
        template = template[len(root):]
    return template
