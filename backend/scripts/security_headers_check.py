#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for app/security_headers.py. Needs no running server and touches no data: it mounts the middleware on a tiny app.

    cd backend && uv run python scripts/security_headers_check.py

Exits non-zero when a check fails.
"""
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["LAKEHOUSE_ORIGINS"] = "http://localhost:3000"

from starlette.applications import Starlette  # noqa: E402
from starlette.responses import HTMLResponse, JSONResponse  # noqa: E402
from starlette.routing import Route  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app.security_headers import SecurityHeadersMiddleware  # noqa: E402

STRICT_CSP = "default-src 'none'; frame-ancestors 'none'"


async def ok(_request):
    return JSONResponse({"ok": True})


async def denied(_request):
    return JSONResponse({"detail": "Authentication required"}, status_code=401)


async def own_headers(_request):
    return JSONResponse({}, headers={"X-Frame-Options": "SAMEORIGIN", "Cache-Control": "max-age=60", "Content-Security-Policy": "default-src 'self'"})


async def page(_request):
    return HTMLResponse("<p>hi</p>")


async def hosted(_request):
    return HTMLResponse("<p>app</p>")


app = Starlette(routes=[
    Route("/api/ok", ok), Route("/api/auth/me", denied), Route("/api/own", own_headers), Route("/api/docs", page),
    Route("/api/apps/a1/proxy/", hosted), Route("/__env/dev/api/apps/a1/proxy/x", hosted),
])
app.add_middleware(SecurityHeadersMiddleware)
http, https = TestClient(app), TestClient(app, base_url="https://testserver")
failures: list[str] = []


def check(name: str, condition: bool) -> None:
    print(("ok   " if condition else "FAIL ") + name)
    if not condition:
        failures.append(name)


r = http.get("/api/ok")
check("json 200 gets the full set", (r.headers["x-content-type-options"], r.headers["x-frame-options"], r.headers["referrer-policy"],
                                      r.headers["content-security-policy"], r.headers["cache-control"]) == ("nosniff", "DENY", "no-referrer", STRICT_CSP, "no-store"))
check("no HSTS over http", "strict-transport-security" not in r.headers)
check("HSTS over https", https.get("/api/ok").headers.get("strict-transport-security") == "max-age=31536000")

r = http.get("/api/auth/me")
check("401 carries the headers", r.status_code == 401 and r.headers["x-content-type-options"] == "nosniff" and r.headers["content-security-policy"] == STRICT_CSP)

r = http.get("/api/missing")
check("404 carries the headers", r.status_code == 404 and r.headers["x-frame-options"] == "DENY")

r = http.get("/api/own")
check("handler headers are kept", (r.headers["x-frame-options"], r.headers["cache-control"], r.headers["content-security-policy"]) == ("SAMEORIGIN", "max-age=60", "default-src 'self'")
      and r.headers["x-content-type-options"] == "nosniff")

r = http.get("/api/docs")
check("served HTML only loses default-src none", r.headers["content-security-policy"] == "frame-ancestors 'none'" and "cache-control" not in r.headers)

for path in ("/api/apps/a1/proxy/", "/__env/dev/api/apps/a1/proxy/x"):
    r = http.get(path)
    check(f"hosted app route {path} may only be framed by the frontend",
          r.headers["content-security-policy"] == "frame-ancestors http://localhost:3000" and "x-frame-options" not in r.headers and "x-content-type-options" not in r.headers)

async def streaming_app(_scope, _receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/event-stream")]})
    for i in range(3):
        await send({"type": "http.response.body", "body": f"data: {i}\n\n".encode(), "more_body": True})
    await send({"type": "http.response.body", "body": b""})


async def collect() -> list[dict]:
    sent: list[dict] = []

    async def record(message):
        sent.append(message)

    await SecurityHeadersMiddleware(streaming_app)({"type": "http", "path": "/api/stream", "scheme": "http"}, None, record)
    return sent


sent = asyncio.run(collect())
check("stream: start carries the headers, body messages pass through one by one",
      dict(sent[0]["headers"])[b"x-content-type-options"] == b"nosniff" and b"cache-control" not in dict(sent[0]["headers"])
      and [m.get("more_body", False) for m in sent[1:]] == [True, True, True, False])

if failures:
    sys.exit(f"{len(failures)} check(s) failed")
