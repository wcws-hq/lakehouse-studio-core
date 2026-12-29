# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`GET /api/metrics`: Prometheus exposition of this environment instance (see app/ops/metrics.py).

Needs the `metrics.read` permission: send an API token (Authorization: Bearer) of a service principal that holds it, or sign in. The control-plane
proxy answers `GET /api/metrics?environment=all` itself by asking every running instance and merging the results with an `environment` label.
"""
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST

from app.ops import metrics
from app.routers.settings import require

router = APIRouter(tags=["metrics"])


@router.get("/api/metrics")
def scrape(_p: dict[str, Any] = Depends(require("metrics.read"))):
    return Response(metrics.render(), media_type=CONTENT_TYPE_LATEST, headers={"Cache-Control": "no-store"})
