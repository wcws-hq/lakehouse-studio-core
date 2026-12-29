# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""EXPLAIN plan viewer API: the plan (or the profile of a run) of one read-only query, through the governed engine."""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.engines import default_engine_name
from app.quality import explain as explainer
from app.quality.common import errors
from app.routers.settings import require
from app.routers.sql import ParamValue, bind_params
from app.stores.settings import record_audit

router = APIRouter(prefix="/api/explain", tags=["explain"])


class ExplainRequest(BaseModel):
    statement: str
    engine: str | None = None
    schema_name: str | None = None
    params: dict[str, ParamValue] = {}
    analyze: bool = False  # runs the statement (read-only) and reports real row counts and timings


@router.post("")
def explain(req: ExplainRequest, p: dict[str, Any] = Depends(require("sql.execute"))):
    engine = req.engine or default_engine_name()
    if not req.statement.strip():
        raise HTTPException(status_code=400, detail="Statement is empty")
    try:
        statement = bind_params(req.statement, req.params, engine)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    outcome = "failed"
    try:
        with errors():
            result = explainer.explain(statement, engine=engine, analyze=req.analyze, schema=req.schema_name)
        outcome = "success"
        return result
    except HTTPException as e:
        if e.status_code == 403:
            outcome = "denied"
        raise
    finally:
        record_audit(p["username"], "sql.explain", "engine", engine, engine, {"statement": statement[:500], "analyze": req.analyze},
                     outcome=outcome, actor_id=p["id"])
