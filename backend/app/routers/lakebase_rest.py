# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Managed PostgreSQL Data API itself: `ANY /api/lakebase/{instance}/rest/{path}`.

Kept apart from the management routes (`lakebase_dataapi.py`) because it has its own token scopes (`lakebase.data.read` for GET and HEAD, `lakebase.data.write`
for the other methods, see app/auth/scopes.py) and answers with PostgREST's bodies. All the logic is in `app/lakebase/restproxy.py`.

OPTIONS is answered here without asking PostgreSQL: the sign-in layer lets it through without credentials (a browser's CORS preflight carries none), so it
only says which methods the Data API accepts.
"""
from typing import Any

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from app.lakebase import deps, restproxy
from app.lakebase.instances import Instance

router = APIRouter(prefix="/api/lakebase/{instance}/rest", tags=["lakebase-data-api"])

SUPPORTED = list(restproxy.METHODS)


@router.options("", include_in_schema=False)
@router.options("/{path:path}", summary="Methods of the Data API")
async def options(path: str = "", inst: Instance = Depends(deps.instance)) -> Response:
    return Response(status_code=204, headers={"Allow": restproxy.ALLOW})


@router.api_route("", methods=SUPPORTED, include_in_schema=False)
@router.api_route("/", methods=SUPPORTED, include_in_schema=False)
async def rest_root(request: Request, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)) -> Response:
    """PostgREST's root: the description of the API."""
    return await restproxy.forward(request, inst, p, "")


async def rest(path: str, request: Request, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)) -> Response:
    return await restproxy.forward(request, inst, p, path)


for _method in SUPPORTED:
    router.add_api_route("/{path:path}", rest, methods=[_method], summary="Data API request",
                         description="Forwards the request to PostgREST as the caller's database role. See the Data API tab for the claims, filters and limits.")
