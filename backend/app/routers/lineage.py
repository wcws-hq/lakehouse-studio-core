# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import time
from contextlib import contextmanager
from typing import Any, Iterator

from fastapi import APIRouter, Depends, HTTPException, Query

from app import lineagegraph
from app.pagination_routes import paged
from app.auth import rbac
from app.kg.access import Gate
from app.routers.settings import current_principal, require

router = APIRouter(prefix="/api/lineage", tags=["lineage"], dependencies=[Depends(require("catalog.read"))])

RANGE_DAYS = {"day": 1, "week": 7, "month": 30, "quarter": 90, "year": 365}
MODEL_RETRY_AFTER_MS = 5_000


@contextmanager
def _available() -> Iterator[None]:
    """The model could not be built and no earlier one exists to serve."""
    try:
        yield
    except lineagegraph.Unavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


def _rebuild() -> None:
    """Rebuild now. When that fails the earlier model keeps serving (the response's `errors` say the refresh failed); with none, Unavailable is raised."""
    try:
        lineagegraph.get_model(force=True)
    except lineagegraph.Unavailable:
        lineagegraph.get_model()


@router.get("/search", **paged("items", mode="offset", default=30, maximum=99))
def search(q: str = "", limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0), p: dict[str, Any] = Depends(current_principal)):
    with _available():
        with rbac.bulk():  # notebook, query and dashboard visibility for every node from one resolver pass
            return {"items": lineagegraph.search(q, offset + limit, Gate(p))[offset:]}


@router.get("/explore", **paged("nodes", ident=("id",)))
def explore(node: str, direction: str = "both", depth: int = Query(2, ge=1, le=10), range: str = "all", refresh: bool = False,
            p: dict[str, Any] = Depends(current_principal)):
    if direction not in ("both", "up", "down"):
        raise HTTPException(status_code=400, detail="direction must be both, up or down")
    if range != "all" and range not in RANGE_DAYS:
        raise HTTPException(status_code=400, detail=f"range must be all or one of {', '.join(RANGE_DAYS)}")
    gate = Gate(p)

    def run():
        model = lineagegraph.get_model()
        since = None if range == "all" else model.generated_at - RANGE_DAYS[range] * lineagegraph.DAY_MS
        with rbac.bulk():
            return lineagegraph.explore(node, direction, depth, since, gate)

    with _available():
        if refresh:
            _rebuild()
        try:
            try:
                return run()
            except KeyError:
                if refresh or time.time() * 1000 - lineagegraph.get_model().generated_at < MODEL_RETRY_AFTER_MS:
                    raise
                _rebuild()  # the object may have been created after the cached model was built
                return run()
        except KeyError:
            raise HTTPException(status_code=404, detail=f"{node} is not a table, view or asset known to lineage")
