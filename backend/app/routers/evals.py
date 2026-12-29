# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Evaluation sets and runs: grade an agent or a model against a set with an LLM judge, compare runs, results stored in MLflow."""
import csv
import io
import json
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app import pagination as pg
from app.agents import evals
from app.ai.governance import enforce
from app.ai.governance.scope import AiScope
from app.auth import rbac
from app.pagination_routes import bounded, paged
from app.routers import export
from app.routers.ml_permissions import require_level, require_visible, runner, sees_all
from app.routers.settings import audit, current_principal
from app.stores import agents as store
from app.stores import ml as ml_store

MAX_ROWS = 500


router = APIRouter(prefix="/api/evals", tags=["evals"])

KIND = "eval-set"


def _set_or_404(set_id: str, p: dict[str, Any], needed: str) -> dict[str, Any]:
    """The set, 404 when it does not exist or the caller cannot see it, 403 when they can see it but lack `needed`."""
    s = store.get_set(set_id)
    if s is None:
        raise HTTPException(status_code=404, detail="Evaluation set not found")
    require_visible(p, KIND, set_id, needed, "Evaluation set not found")
    return s


def _may_read_run(p: dict[str, Any], r: dict[str, Any]) -> bool:
    """A run holds the answers of an agent or model that ran with its starter's access, so people see their own runs of a set they can view; administrators, audit.read
    holders and managers of the set see all of them."""
    if not rbac.can_object(p["id"], KIND, r["set_id"], "CAN_VIEW"):
        return False
    return r["created_by"] == p["username"] or sees_all(p) or rbac.holds_explicitly(p["id"], KIND, r["set_id"], "CAN_MANAGE")


def _run_or_404(run_id: str, p: dict[str, Any]) -> dict[str, Any]:
    r = store.get_eval_run(run_id)
    if r is None or not _may_read_run(p, r):
        raise HTTPException(status_code=404, detail="Run not found")
    return r


def _require_run_control(p: dict[str, Any], r: dict[str, Any]) -> None:
    """Stopping or deleting a run: the person who started it, or a manager of its set."""
    if r["created_by"] != p["username"]:
        require_level(p, KIND, r["set_id"], "CAN_MANAGE")


class RowIn(BaseModel):
    id: str | None = None
    input: str = Field(min_length=1, max_length=20000)
    expected: str | None = Field(None, max_length=20000)
    rubric: str | None = Field(None, max_length=4000)


class SetIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field("", max_length=1000)
    rows: list[RowIn] = Field(default_factory=list, max_length=MAX_ROWS)


class SetPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    description: str | None = Field(None, max_length=1000)
    rows: list[RowIn] | None = Field(None, max_length=MAX_ROWS)


class ImportIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field("", max_length=1000)
    format: Literal["csv", "json"]
    content: str


def _rows(items: list[RowIn]) -> list[dict[str, Any]]:
    return [{"id": r.id, "input": r.input.strip(), "expected": (r.expected or "").strip() or None, "rubric": (r.rubric or "").strip() or None} for r in items if r.input.strip()]


def _parse_import(fmt: str, content: str) -> list[RowIn]:
    try:
        if fmt == "json":
            data = json.loads(content)
            items = data.get("rows") if isinstance(data, dict) else data
            if not isinstance(items, list) or not all(isinstance(i, dict) and "input" in i for i in items):
                raise ValueError("Expected a JSON list of objects, each with an 'input' field")
            return [RowIn(input=str(i["input"]), expected=i.get("expected"), rubric=i.get("rubric")) for i in items]
        reader = csv.DictReader(io.StringIO(content))
        if not reader.fieldnames or "input" not in [f.strip().lower() for f in reader.fieldnames]:
            raise ValueError("The CSV needs a header row with an 'input' column (optional: expected, rubric)")
        out = []
        for r in reader:
            low = {(k or "").strip().lower(): v for k, v in r.items()}
            if (low.get("input") or "").strip():
                out.append(RowIn(input=low["input"], expected=low.get("expected"), rubric=low.get("rubric")))
        return out
    except (ValueError, KeyError, TypeError, csv.Error) as e:
        raise HTTPException(status_code=400, detail=f"Could not read the {fmt.upper()} file: {e}") from e


@router.get("/sets", **paged("items"))
def list_sets(p: dict[str, Any] = Depends(current_principal)):
    rows = sorted(store.list_sets(), key=lambda s: (s["updated_at"], s["id"]), reverse=True)  # newest first; the id settles ties so pages never repeat or skip a set
    seen = rbac.visible(p["id"], KIND, [s["id"] for s in rows])
    return {"items": [s for s in rows if s["id"] in seen]}


@router.post("/sets", status_code=201)
def create_set(body: SetIn, p: dict[str, Any] = Depends(current_principal)):
    try:
        rows = _rows(body.rows)
        if not rows:
            raise HTTPException(status_code=400, detail="An eval set needs at least one row with an input")
        s = store.create_set(body.name.strip(), body.description, rows)
    except store.Conflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    ml_store.set_owner(KIND, s["id"], p["username"])
    audit(p, "eval.set.create", "eval-set", s["id"], s["name"])
    return s


@router.post("/sets/import", status_code=201)
def import_set(body: ImportIn, p: dict[str, Any] = Depends(current_principal)):
    rows = _rows(_parse_import(body.format, body.content))
    if not rows:
        raise HTTPException(status_code=400, detail="The file has no rows with an input")
    if len(rows) > MAX_ROWS:
        raise HTTPException(status_code=400, detail=f"At most {MAX_ROWS} rows per set")
    try:
        s = store.create_set(body.name.strip(), body.description, rows)
    except store.Conflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    ml_store.set_owner(KIND, s["id"], p["username"])
    audit(p, "eval.set.import", "eval-set", s["id"], s["name"], {"rows": len(rows)})
    return s


@router.get("/sets/{set_id}")
def get_set(set_id: str, p: dict[str, Any] = Depends(current_principal)):
    return _set_or_404(set_id, p, "CAN_VIEW")


@router.put("/sets/{set_id}")
def update_set(set_id: str, body: SetPatch, p: dict[str, Any] = Depends(current_principal)):
    _set_or_404(set_id, p, "CAN_EDIT")
    try:
        rows = _rows(body.rows) if body.rows is not None else None
        if rows is not None and not rows:
            raise HTTPException(status_code=400, detail="An eval set needs at least one row with an input")
        s = store.update_set(set_id, body.name.strip() if body.name else None, body.description, rows)
    except store.NotFound as e:
        raise HTTPException(status_code=404, detail="Evaluation set not found") from e
    except store.Conflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    audit(p, "eval.set.update", "eval-set", set_id, s["name"])
    return s


@router.delete("/sets/{set_id}")
def delete_set(set_id: str, p: dict[str, Any] = Depends(current_principal)):
    _set_or_404(set_id, p, "CAN_MANAGE")
    if not store.delete_set(set_id):
        raise HTTPException(status_code=404, detail="Evaluation set not found")
    ml_store.delete_acl(KIND, set_id)
    audit(p, "eval.set.delete", "eval-set", set_id, set_id)
    return {"deleted": set_id}


class Target(BaseModel):
    kind: Literal["agent", "model"]
    name: str


class RunIn(BaseModel):
    set_id: str
    target: Target
    judge_model: str | None = "auto"
    name: str | None = Field(None, max_length=200)
    criteria: str | None = Field(None, max_length=4000)


@router.post("/runs", status_code=202, dependencies=[Depends(runner("start evaluations"))])
async def start_run(body: RunIn, p: dict[str, Any] = Depends(current_principal)):
    """Start a run (CAN_RUN on the set). The agent under test runs with the caller's own access, so the caller also needs CAN_RUN on that agent, or CAN_QUERY on the
    model under test and on a chosen judge model."""
    _set_or_404(body.set_id, p, "CAN_RUN")
    if body.target.kind == "agent":
        require_visible(p, "agent", body.target.name, "CAN_RUN", f"Agent '{body.target.name}' not found")
    else:
        require_visible(p, "gateway-endpoint", body.target.name, "CAN_QUERY", f"Model '{body.target.name}' not found")
    if body.judge_model not in (None, "", "auto"):
        require_visible(p, "gateway-endpoint", body.judge_model, "CAN_QUERY", f"Model '{body.judge_model}' not found")
    try:
        run = await evals.start(set_id=body.set_id, target=body.target.model_dump(), judge_model=body.judge_model, name=body.name, criteria=body.criteria, principal=p)
    except evals.EvalError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    audit(p, "eval.run.start", "eval-run", run["id"], run["name"])
    return run


@router.get("/runs", **paged("items", mode="native", default=200, maximum=1000))
def list_runs(request: Request, set_id: str | None = None, target: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    pager = pg.from_request(request, default=200, maximum=1000)
    with rbac.bulk_ml():  # the permission check runs on each row before the page is full, so a page is never short because runs were hidden
        rows = store.list_eval_runs(set_id, target, pager.size + 1, pg.sql_after(["started_at", "id"], pager), keep=lambda r: _may_read_run(p, r))
    items, token = pg.keyset_finish(pager, rows, lambda r: [r["started_at"], r["id"]])
    return {"items": items, **({pg.NEXT_TOKEN: token} if token else {})}


@router.get("/compare", **bounded("compares at most 5 runs (cut in code) of eval sets of at most 500 rows each (MAX_ROWS)"))
def compare(runs: str, p: dict[str, Any] = Depends(current_principal)):
    ids = [i for i in runs.split(",") if i][:5]
    found = [store.get_eval_run(i) for i in ids]
    if len(ids) < 2 or any(r is None or not _may_read_run(p, r) for r in found):
        raise HTTPException(status_code=400, detail="Pick two or more existing runs to compare")
    rows: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for rid in ids:
        for r in store.eval_results(rid):
            key = r["input"]
            if key not in rows:
                rows[key] = {"row_id": r["row_id"], "input": r["input"], "expected": r["expected"], "results": {i: None for i in ids}}
                order.append(key)
            rows[key]["results"][rid] = {k: r[k] for k in ("output", "score", "passed", "rationale", "error")}
    return {"runs": found, "rows": [rows[k] for k in order]}


@router.get("/runs/{run_id}")
def get_run(run_id: str, p: dict[str, Any] = Depends(current_principal)):
    r = _run_or_404(run_id, p)
    return {"run": r, "results": store.eval_results(run_id)}


EXPORT_COLUMNS = ("row_id", "input", "expected", "rubric", "output", "score", "passed", "rationale", "latency_ms", "input_tokens", "output_tokens", "error")


@router.get("/runs/{run_id}/export")
def export_run(run_id: str, format: Literal["json", "csv"] = "json", p: dict[str, Any] = Depends(current_principal)):
    """Download an evaluation run with every row's answer and grade. The AI governance policy of the agent or model that was evaluated can forbid it (403)."""
    r = _run_or_404(run_id, p)
    target = r["target"]
    enforce.require_export([AiScope(agent=target["name"]) if target["kind"] == "agent" else AiScope(endpoint=target["name"])], "this evaluation run")
    results = store.eval_results(run_id)
    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(EXPORT_COLUMNS)
        for row in results:
            w.writerow(["" if row.get(c) is None else export.guard(str(row[c])) for c in EXPORT_COLUMNS])
        body, media, ext = buf.getvalue(), "text/csv; charset=utf-8", "csv"
    else:
        body, media, ext = json.dumps({"run": r, "results": results}, default=str, indent=2), "application/json", "json"
    audit(p, "eval.run.export", "eval-run", run_id, r["name"], {"format": format, "rows": len(results)})
    return Response(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="eval-{run_id}.{ext}"', "Cache-Control": "no-store"})


@router.post("/runs/{run_id}/stop")
async def stop_run(run_id: str, p: dict[str, Any] = Depends(current_principal)):
    _require_run_control(p, _run_or_404(run_id, p))
    return await evals.stop(run_id)


@router.delete("/runs/{run_id}")
async def delete_run(run_id: str, p: dict[str, Any] = Depends(current_principal)):
    _require_run_control(p, _run_or_404(run_id, p))
    await evals.stop(run_id)
    if not store.delete_eval_run(run_id):
        raise HTTPException(status_code=404, detail="Run not found")
    audit(p, "eval.run.delete", "eval-run", run_id, run_id)
    return {"deleted": run_id}
