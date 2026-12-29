# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Public inbound webhooks. Only the git push receiver lives here; it authenticates by signature, not by session
(see app.git.webhooks and the PUBLIC_PREFIXES entry in app.auth.middleware)."""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.git import webhooks

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


@router.post("/git/{provider}/{repo_id}")
async def git_push(provider: str, repo_id: str, request: Request):
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > webhooks.MAX_BODY:
        return JSONResponse({"detail": "Payload too large"}, status_code=413)
    body = b""
    async for chunk in request.stream():  # chunked uploads carry no Content-Length, so the cap is applied while reading
        body += chunk
        if len(body) > webhooks.MAX_BODY:
            return JSONResponse({"detail": "Payload too large"}, status_code=413)
    headers = {k.lower(): v for k, v in request.headers.items()}
    status, content = await run_in_threadpool(webhooks.handle, provider, repo_id, headers, body, request.client.host if request.client else "")
    return JSONResponse(content, status_code=status)
