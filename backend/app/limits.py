# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Request body size limits, enforced while the body streams in (a lying or missing Content-Length does not help a client).

Two ceilings: JSON, form and plain-text bodies (everything an API call sends) are small; uploads (multipart or binary: volumes, ingestion
files, notebook imports, proxied hosted-app uploads) get a large one. Both are environment variables for operators:

    LAKEHOUSE_MAX_BODY_MB     default 32     bodies of type application/json, urlencoded forms, text, or no declared type
    LAKEHOUSE_MAX_UPLOAD_MB   default 4096   every other body type

A request over its ceiling is answered 413 and its handler never sees more than the ceiling. Pure ASGI so streaming responses are untouched.

Marketplace installs (a shared table copied out of a Delta Sharing provider) have their own two ceilings, checked against what the provider reports before anything is
downloaded and again against what actually arrives while the files stream in (app/marketplace_stage.py); over either, the install is answered 413 and nothing is written:

    LAKEHOUSE_MAX_INSTALL_MB     default 2048       size of the shared table's data files, in megabytes
    LAKEHOUSE_MAX_INSTALL_ROWS   default 50000000   rows copied
"""
import json
import os
from typing import Any


def _megabytes(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default))) * 1024 * 1024
    except ValueError:
        return default * 1024 * 1024


_SMALL_TYPES = (b"application/json", b"application/x-www-form-urlencoded", b"text/")


def limit_for(content_type: bytes) -> int:
    kind = content_type.split(b";", 1)[0].strip().lower()
    if not kind or kind.startswith(_SMALL_TYPES) or kind.endswith(b"+json"):
        return _megabytes("LAKEHOUSE_MAX_BODY_MB", 32)
    return _megabytes("LAKEHOUSE_MAX_UPLOAD_MB", 4096)


def install_limits() -> tuple[int, int]:
    """(bytes, rows) a Marketplace install may copy. Read on every call, so an operator's change applies to the next install."""
    try:
        rows = max(1, int(os.environ.get("LAKEHOUSE_MAX_INSTALL_ROWS", 50_000_000)))
    except ValueError:
        rows = 50_000_000
    return _megabytes("LAKEHOUSE_MAX_INSTALL_MB", 2048), rows


class BodyLimitMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        headers = {k: v for k, v in scope["headers"] if k in (b"content-length", b"content-type")}
        limit = limit_for(headers.get(b"content-type", b""))
        declared = headers.get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            return await self._refuse(send, limit)

        seen = 0
        exceeded = False
        started = False

        async def counted_receive() -> dict[str, Any]:
            nonlocal seen, exceeded
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    exceeded = True
                    return {"type": "http.disconnect"}  # the handler stops reading; the refusal is sent below
            return message

        async def guarded_send(message: dict[str, Any]) -> None:
            nonlocal started
            if exceeded:
                return  # whatever the aborted handler tried to answer is replaced by the 413
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, guarded_send)
        except Exception:
            if not exceeded:
                raise
        if exceeded and not started:
            await self._refuse(send, limit)

    @staticmethod
    async def _refuse(send: Any, limit: int) -> None:
        body = json.dumps({"detail": f"Request body is larger than the {limit // (1024 * 1024)} MB limit"}).encode()
        await send({"type": "http.response.start", "status": 413, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
