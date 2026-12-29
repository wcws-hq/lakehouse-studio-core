# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The one answer for a request body or query that fails validation: 422 with the list of problems (`type`, `loc`, `msg`), never the values that were sent.

FastAPI's own handler echoes every rejected value back (`input`). That is wrong for a sign-in or a password reset, where the rejected value can be a password
of the wrong length, and it crashes the answer itself when the value holds a lone UTF-16 surrogate (`"\\ud800"` is legal JSON but cannot be written as UTF-8, so
the 422 became a 500). The web app reads only `loc` and `msg`."""
import json
import re
from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


def problems(exc: RequestValidationError) -> list[dict[str, object]]:
    return [{"type": e["type"], "loc": list(e["loc"]), "msg": _printable(str(e["msg"]))} for e in exc.errors()]


def _printable(text: str) -> str:
    """A message can quote a value (`Value error, ...`): keep it writable as UTF-8."""
    return text.encode("utf-8", "replace").decode("utf-8")


async def handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse({"detail": problems(exc)}, status_code=422)


async def overflow_handler(_request: Request, _exc: OverflowError) -> JSONResponse:
    """An id or count beyond 64 bits (a path, query or body integer) reaches SQLite, which cannot bind it. Say so instead of answering 500."""
    return JSONResponse({"detail": [{"type": "int_out_of_range", "loc": ["request"], "msg": "A number in the request is out of range"}]}, status_code=422)


def document_error_body(app: Any) -> None:
    """The OpenAPI document says a 422 carries `detail` as a list of problems. That is what a failed validation sends, but a route that refuses a request itself
    (`HTTPException(422, "use the full name catalog.schema.table")`) sends `detail` as a sentence, so generated clients and schema checks rejected real answers.
    Describe both, and the `error_code`, `message` and `details` every error answer also carries (app/errorbody.py)."""
    build = app.openapi

    def openapi() -> dict[str, Any]:
        first = app.openapi_schema is None
        doc = build()
        if first:
            body = doc.get("components", {}).get("schemas", {}).get("HTTPValidationError")
            if body is not None:
                props = body.setdefault("properties", {})
                props["detail"] = {"anyOf": [props.get("detail", {"type": "array"}), {"type": "string"}]}
                props["error_code"] = {"type": "string"}
                props["message"] = {"type": "string"}
                props["details"] = {"type": "array", "items": {"type": "object"}}
        return doc

    app.openapi = openapi


_ESCAPE = re.compile(rb"\\u[dD][89a-fA-F][0-9a-fA-F]{2}")  # a JSON \uD800 to \uDFFF escape: only these can put a surrogate into a decoded string
_SURROGATE = re.compile("[\ud800-\udfff]")
_SURROGATE_MESSAGE = "Text must not contain an unpaired UTF-16 surrogate"


def _has_lone_surrogate(value: object) -> bool:
    """After `json.loads` a valid surrogate pair is one astral character, so any surrogate left in a string (a key or a value) is unpaired."""
    if isinstance(value, str):
        return _SURROGATE.search(value) is not None
    if isinstance(value, dict):
        return any(_has_lone_surrogate(k) or _has_lone_surrogate(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_lone_surrogate(v) for v in value)
    return False


class SurrogateGuardMiddleware:
    """Pure ASGI. A JSON body with an unpaired surrogate (`"\\ud800"` is legal JSON) cannot be written as UTF-8, so SQLite, the audit log, a file name or a log line
    that later receives the string raises and the request ends in a 500. The body is refused here with the 422 shape of `handler`, before any route reads it.
    Only bodies that contain a surrogate escape are decoded (one byte-pattern scan); every other body is replayed untouched."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            return await self.app(scope, receive, send)
        kind = next((v for k, v in scope["headers"] if k == b"content-type"), b"").split(b";", 1)[0].strip().lower()
        if kind != b"application/json" and not kind.endswith(b"+json"):
            return await self.app(scope, receive, send)
        chunks: list[bytes] = []
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return  # the client went away before the body was complete
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        if _ESCAPE.search(body):
            try:
                refuse = _has_lone_surrogate(json.loads(body))
            except (ValueError, RecursionError):
                refuse = False  # not JSON after all: the route's own parser answers
            if refuse:
                payload = json.dumps({"detail": [{"type": "value_error", "loc": ["body"], "msg": _SURROGATE_MESSAGE}]}).encode()
                await send({"type": "http.response.start", "status": 422, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode())]})
                await send({"type": "http.response.body", "body": payload})
                return
        replayed = False

        async def replay() -> dict[str, Any]:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)
