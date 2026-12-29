# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Databricks style error bodies next to FastAPI's `detail`.

Databricks answers every failure with `{"error_code": "...", "message": "...", "details": [...]}` (https://docs.databricks.com/api/workspace/errors), and its SDKs
and CLI branch on `error_code`. This API has always answered `{"detail": ...}` (plus a `code` on some routes) and the web app reads only `detail`. Rather than touch
every `raise HTTPException`, one pure ASGI layer, installed outermost on every instance and on the control-plane proxy, adds the three Databricks fields to any JSON
error response that does not already carry them. `detail` and `code` are never changed or removed, the HTTP status is never changed.

`error_code` follows the status (and `ENDPOINT_NOT_FOUND` for a path nothing serves); `message` is the `detail` text (validation problems joined as `field: reason`);
`details` holds `RequestInfo` with the request id of the response (`X-Request-Id`), `BadRequest.field_violations` for a 422 and `RetryInfo` for a 429 with `Retry-After`.
Only error responses with a small JSON body are rewritten; streams, downloads and compressed bodies pass through untouched.
"""
import http
import json
from typing import Any

MAX_BODY = 256 * 1024  # an error body larger than this is not one of ours: it is passed through unchanged
# The public request-access form keeps its deliberately stable body (`check_access_requests.py`), SCIM answers errors in the RFC 7644 shape (`routers/scim.py`),
# and the hosted-app proxy relays other people's responses.
_SKIP_PREFIXES = ("/api/access-requests", "/api/2.0/preview/scim/")
_APP_PROXY_MARK = "/api/apps/"
# Sign-in, invite and reset answers are deliberately identical for a person who exists and one who does not (`check_login_flows.py`): a per-request id would make
# two refusals differ, so these paths get `error_code` and `message` but no RequestInfo.
_NO_REQUEST_ID_PREFIXES = ("/api/auth/",)

_BY_STATUS = {400: "BAD_REQUEST", 401: "UNAUTHENTICATED", 403: "PERMISSION_DENIED", 404: "NOT_FOUND", 409: "ABORTED", 429: "RESOURCE_EXHAUSTED",
              500: "INTERNAL_ERROR", 502: "TEMPORARILY_UNAVAILABLE", 503: "TEMPORARILY_UNAVAILABLE", 504: "DEADLINE_EXCEEDED", 422: "INVALID_PARAMETER_VALUE"}


def error_code(status: int, detail: Any) -> str:
    """The Databricks `error_code` for an HTTP status. A 404 whose detail is FastAPI's own `Not Found` names no object, so the endpoint is what is missing."""
    if status == 404 and detail == "Not Found":
        return "ENDPOINT_NOT_FOUND"
    if status == 409 and isinstance(detail, str) and "already" in detail.lower():
        return "ALREADY_EXISTS"
    return _BY_STATUS.get(status) or ("BAD_REQUEST" if status < 500 else "INTERNAL_ERROR")


def _field(loc: Any) -> str:
    return ".".join(str(x) for x in (loc or []) if x not in ("body", "query", "path", "header", "cookie"))


def message_of(status: int, detail: Any) -> str:
    """The human text of a `detail`: a string as it is, validation problems as `field: reason; ...`, anything else the status phrase."""
    if isinstance(detail, str) and detail:
        return detail
    if isinstance(detail, list):
        parts = []
        for item in detail:
            if isinstance(item, dict):
                where = _field(item.get("loc"))
                parts.append(f"{where}: {item.get('msg')}" if where else str(item.get("msg")))
            else:
                parts.append(str(item))
        text = "; ".join(p for p in parts if p)
        if text:
            return text
    if isinstance(detail, dict) and isinstance(detail.get("message"), str):
        return detail["message"]
    try:
        return http.HTTPStatus(status).phrase
    except ValueError:
        return "Request failed"


def _details(status: int, detail: Any, request_id: str | None, retry_after: str | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if request_id:
        out.append({"@type": "type.googleapis.com/google.rpc.RequestInfo", "request_id": request_id})
    if status == 422 and isinstance(detail, list):
        violations = [{"field": _field(i.get("loc")), "description": str(i.get("msg"))} for i in detail if isinstance(i, dict)]
        if violations:
            out.append({"@type": "type.googleapis.com/google.rpc.BadRequest", "field_violations": violations})
    if status == 429 and retry_after and retry_after.isdigit():
        out.append({"@type": "type.googleapis.com/google.rpc.RetryInfo", "retry_delay": f"{int(retry_after)}s"})
    return out


def enrich(status: int, body: Any, request_id: str | None = None, retry_after: str | None = None) -> Any:
    """`body` with `error_code`, `message` and `details` added where it has a `detail` and does not already carry them; anything else is returned as it is.
    A SCIM error (`schemas` holds the Error message schema, see routers/scim.py) keeps its own shape: SCIM clients read `detail` and `status` only."""
    if not isinstance(body, dict) or "detail" not in body or "error_code" in body or "urn:ietf:params:scim:api:messages:2.0:Error" in (body.get("schemas") or ()):
        return body
    out = dict(body)
    out["error_code"] = error_code(status, body["detail"])
    out.setdefault("message", message_of(status, body["detail"]))
    if "details" not in out:
        extra = _details(status, body["detail"], request_id, retry_after)
        if extra:
            out["details"] = extra
    return out


def _header(headers: list[tuple[bytes, bytes]], name: bytes) -> str | None:
    value = next((v for k, v in headers if k.lower() == name), None)
    return value.decode("latin-1") if value is not None else None


class ErrorBodyMiddleware:
    """Pure ASGI. Holds back the start of an error response with a JSON content type until its (small) body is complete, adds the Databricks fields and sends it on
    with the right `content-length`. Every other response is forwarded the moment it starts."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or scope["method"] == "HEAD" or path.startswith(_SKIP_PREFIXES) or (_APP_PROXY_MARK in path and "/proxy" in path):
            return await self.app(scope, receive, send)
        held: dict[str, Any] = {"start": None, "chunks": [], "size": 0}
        with_request_id = not path.startswith(_NO_REQUEST_ID_PREFIXES)

        async def forward_held(last: dict[str, Any] | None = None) -> None:
            start, held["start"] = held["start"], None
            await send(start)
            for chunk in held["chunks"]:
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            held["chunks"] = []
            if last is not None:
                await send(last)

        async def wrapped(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = message.get("headers", [])
                kind = (_header(headers, b"content-type") or "").split(";", 1)[0].strip().lower()
                plain = _header(headers, b"content-encoding") in (None, "", "identity")
                size = _header(headers, b"content-length")
                if message["status"] >= 400 and plain and (kind == "application/json" or kind.endswith("+json")) and (size is None or size.isdigit() and int(size) <= MAX_BODY):
                    held["start"] = message
                    return
                return await send(message)
            if held["start"] is None or message["type"] != "http.response.body":
                return await send(message)
            held["chunks"].append(message.get("body", b""))
            held["size"] += len(held["chunks"][-1])
            if held["size"] > MAX_BODY:  # not an error object of ours: stream it as it came
                held["chunks"].pop()
                return await forward_held(message)
            if message.get("more_body", False):
                return
            start = held["start"]
            raw = b"".join(held["chunks"])
            try:
                body = json.loads(raw)
            except ValueError:
                return await forward_held({"type": "http.response.body", "body": b"", "more_body": False})
            headers = list(start.get("headers", []))
            changed = enrich(start["status"], body, _header(headers, b"x-request-id") if with_request_id else None, _header(headers, b"retry-after"))
            if changed is body:
                return await forward_held({"type": "http.response.body", "body": b"", "more_body": False})
            raw = json.dumps(changed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers = [(k, v) for k, v in headers if k.lower() != b"content-length"] + [(b"content-length", str(len(raw)).encode())]
            await send({**start, "headers": headers})
            await send({"type": "http.response.body", "body": raw, "more_body": False})
            held["start"] = None

        await self.app(scope, receive, wrapped)
        if held["start"] is not None:  # the app ended without finishing the body: release what it sent
            await forward_held({"type": "http.response.body", "body": b"", "more_body": False})
