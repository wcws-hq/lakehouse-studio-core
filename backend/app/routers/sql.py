# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import re
import time
import uuid
from contextlib import AbstractContextManager, nullcontext
from datetime import date, datetime, time as dtime, timedelta
from decimal import Decimal
from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.ai.vyx_audit import audit_assistant_run
from app.docintel.sqlfuncs import catalog as ai_catalog
from app.pagination_routes import bounded
from app.engines import EngineError, default_engine_name, get_engine
from app.engines import statement as statement_ctx
from app.engines.base import quote_string
from app.auth import rbac
from app.governance import context as governance
from app.governance import lineage_capture
from app.governance.rewrite import DataPolicyDenied
from app.ops.quotas import QuotaExceeded
from app.routers.settings import current_principal, require
from app.stores import history, workspace

router = APIRouter(prefix="/api/sql", tags=["sql"])

# Tokens that must never be scanned for :parameters, followed by the parameter marker itself (a date range is used as :name.min and :name.max). A colon right after a
# name, `)` or `]` is a variant path (`payload:id`, `parse_json(x):a`), never a marker.
_PARAM_TOKENS = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*.*?\*/|(?<![:\w)\]]):([A-Za-z_]\w*)(?:\.(min|max)\b)?", re.S)
_NUMBER = re.compile(r"-?\d+(\.\d+)?([eE][+-]?\d+)?")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?")


class ParamValue(BaseModel):
    """A query parameter widget and its value. `value` is the text, number, date or chosen option; a date range uses `value` (start) and
    `end`; a dropdown that allows several choices uses `values`. `options` and `query_id` only describe where a dropdown gets its choices."""
    type: Literal["text", "number", "dropdown", "query", "date", "datetime", "daterange"] = "text"
    value: str = ""
    end: str = ""
    values: list[str] = []
    multiple: bool = False
    options: list[str] = []
    query_id: str | None = None


class SqlRequest(BaseModel):
    statement: str
    row_limit: int = Field(1000, ge=1, le=100000)
    engine: str | None = None
    schema_name: str | None = None
    params: dict[str, ParamValue] = {}
    source: str | None = Field(None, max_length=40)  # who ran it, shown in Query History (the editor sends "Vyx" for assistant runs)
    run_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{8,64}$")  # chosen by the client so it can stop this statement with POST /api/sql/cancel
    notebook_id: str | None = Field(None, max_length=64)  # the notebook whose cell runs this (sent by the kernel); the lineage the statement writes names it when the caller may see it


def source_label(requested: str | None, default: str) -> str:
    """The history source for a run: the caller's label with whitespace normalised, or `default` when none was given."""
    return " ".join((requested or "").split()) or default


def _notebook_entity(notebook_id: str | None, principal: dict[str, Any]) -> AbstractContextManager[None]:
    """The lineage entity of a notebook cell: the notebook the kernel names, when it is a notebook the caller may see (a name that is no notebook, or one they could not open, is
    no entity, so lineage never attributes a statement to something its author cannot see)."""
    if not notebook_id:
        return nullcontext()
    try:
        is_notebook = workspace.kind_of(notebook_id) == "notebook"
    except LookupError:
        is_notebook = False
    if is_notebook and rbac.can_object(principal["id"], "notebook", notebook_id, "CAN_VIEW"):
        return lineage_capture.entity("NOTEBOOK", notebook_id, notebook_id=notebook_id)
    return nullcontext()


def _temporal(name: str, v: str, *, with_time: bool, what: str) -> str:
    v = v.strip()
    if len(v) > 10:
        v = v.replace("T", " ", 1)
    if not _ISO_DATE.fullmatch(v) or (with_time and len(v) <= 10):
        raise ValueError(f"Parameter '{name}' must be {what}")
    return f"TIMESTAMP '{v}'" if len(v) > 10 else f"DATE '{v}'"


def _literal(name: str, p: ParamValue, engine: str | None = None, part: str | None = None) -> str:
    if p.type == "number":
        v = p.value.strip()
        if not _NUMBER.fullmatch(v):
            raise ValueError(f"Parameter '{name}' must be a number")
        return v
    if p.type == "date":
        return _temporal(name, p.value, with_time=False, what="an ISO date such as 2026-10-14")
    if p.type == "datetime":
        return _temporal(name, p.value, with_time=True, what="an ISO date and time such as 2026-10-14 08:30")
    if p.type == "daterange":
        if part is None:
            raise ValueError(f"Parameter '{name}' is a date range: use :{name}.min and :{name}.max")
        return _temporal(f"{name}.{part}", p.value if part == "min" else p.end, with_time=False, what="an ISO date such as 2026-10-14")
    if p.type in ("dropdown", "query") and p.multiple:
        if not p.values:
            raise ValueError(f"Parameter '{name}' needs at least one selected value")
        return ", ".join(quote_string(v, engine) for v in p.values)
    return quote_string(p.value, engine)


def bind_params(statement: str, params: dict[str, ParamValue], engine: str | None = None) -> str:
    """Replace :name markers (outside strings and comments) with escaped SQL literals; a date range fills :name.min and :name.max."""
    def sub(m: re.Match[str]) -> str:
        name, part = m.group(1), m.group(2)
        if name is None:
            return m.group(0)
        if name not in params:
            raise ValueError(f"Missing value for parameter '{name}'")
        p = params[name]
        if p.type == "daterange":
            return _literal(name, p, engine, part)
        return _literal(name, p, engine) + (f".{part}" if part else "")
    return _PARAM_TOKENS.sub(sub, statement)


def _type_name(values: list[Any]) -> str:
    v = next((x for x in values if x is not None), None)
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "BOOLEAN"
    if isinstance(v, int):
        return "BIGINT" if abs(v) >= 2**31 else "INTEGER"
    if isinstance(v, float):
        return "DOUBLE"
    if isinstance(v, Decimal):
        return "DECIMAL"
    if isinstance(v, str):
        return "STRING"
    if isinstance(v, datetime):
        return "TIMESTAMP"
    if isinstance(v, date):
        return "DATE"
    if isinstance(v, dtime):
        return "TIME"
    if isinstance(v, timedelta):
        return "INTERVAL"
    if isinstance(v, (bytes, bytearray)):
        return "BINARY"
    if isinstance(v, (list, tuple)):
        return "ARRAY"
    if isinstance(v, dict):
        return "STRUCT"
    return type(v).__name__.upper()


def _json_value(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else str(v)
    if isinstance(v, (datetime, date, dtime)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return "0x" + bytes(v).hex()
    if isinstance(v, (list, tuple)):
        return [_json_value(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _json_value(x) for k, x in v.items()}
    return str(v)


JS_SAFE_INT = 2 ** 53 - 1


def browser_rows(rows: list[list[Any]]) -> list[list[Any]]:
    """Rows for a browser grid: an integer a JSON.parse would round (beyond 2^53, BIGINT and HUGEINT) travels as its digits, like DECIMAL,
    so the grid and its downloads show it exactly. Other callers of `run_and_log` (alerts, apps, agents) keep the numbers."""
    def safe(v: Any) -> Any:
        if isinstance(v, int) and not isinstance(v, bool):
            return str(v) if abs(v) > JS_SAFE_INT else v
        if isinstance(v, list):
            return [safe(x) for x in v]
        if isinstance(v, dict):
            return {k: safe(x) for k, x in v.items()}
        return v
    return [[safe(v) for v in r] for r in rows]


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _scoped(statement: str, engine_name: str, schema_name: str | None) -> str:
    """The statement prefixed with the schema switch the caller asked for (postgres has no USE; every other engine accepts it)."""
    if not schema_name:
        return statement
    set_schema = "SET search_path TO {}" if engine_name == "postgres" else "USE {}"
    return f"{set_schema.format(_quote_ident(schema_name))}; {statement}"


def run_and_log(statement: str, *, engine: str | None, schema_name: str | None, row_limit: int, source: str, run_id: str | None = None) -> dict[str, Any]:
    """Execute a statement on an engine and record it in the query history. Raises EngineError after logging. With a `run_id` the person who runs it can stop it
    (`cancel`). What the document functions (`ai_extract`, ...) spent while it ran is stored on the history row and returned as `ai`."""
    engine_name = engine or default_engine_name()
    started_at = history.now_iso()
    t0 = time.perf_counter()
    status, error, columns, rows, truncated, governed = "FINISHED", None, [], [], False, False
    failure: EngineError | None = None
    principal = governance.current_principal()
    statement_id = str(uuid.uuid4())  # known before the run, so the lineage the statement writes carries the id its history row gets
    with statement_ctx.begin(run_id, principal.get("id") or principal["username"], statement_id) as running:
        try:
            result = get_engine(engine_name).execute(_scoped(statement, engine_name, schema_name), row_limit)
            columns = [{"name": c, "type": _type_name([r[i] for r in result.rows])} for i, c in enumerate(result.columns)]
            rows = [[_json_value(v) for v in r] for r in result.rows]
            truncated, governed = result.truncated, result.governed
        except EngineError as e:
            status, error, failure = "CANCELED" if isinstance(e, statement_ctx.StatementCancelled) else "FAILED", str(e), e
        ai = running.meter.snapshot()
    duration_ms = round((time.perf_counter() - t0) * 1000)
    history.record(
        statement=statement, status=status, error=error, duration_ms=duration_ms, row_count=len(rows),
        truncated=truncated, engine=engine_name, schema_name=schema_name, source=source, user=principal["username"],
        started_at=started_at, ai=ai, statement_id=statement_id)
    if failure is not None:
        raise failure
    out = {"statement_id": statement_id, "columns": columns, "rows": rows, "row_count": len(rows),
           "truncated": truncated, "duration_ms": duration_ms, "governed": governed}
    if ai is not None:
        out["ai"] = ai
    return out


def run_batches_and_log(statement: str, *, engine: str | None, schema_name: str | None, max_rows: int, source: str,
                        on_batch: Callable[[list[str], list[list[Any]]], None]) -> dict[str, Any]:
    """`run_and_log` for exports: the same engine path (governance, read-only rules, history), but rows go to `on_batch` in batches
    with native Python values instead of being collected. Raises EngineError after logging; `on_batch` may raise one to stop the run."""
    engine_name = engine or default_engine_name()
    started_at = history.now_iso()
    t0 = time.perf_counter()
    status, error, columns, count, truncated = "FINISHED", None, [], 0, False
    failure: EngineError | None = None
    principal = governance.current_principal()
    with statement_ctx.begin() as running:
        try:
            columns, count, truncated = get_engine(engine_name).execute_batches(_scoped(statement, engine_name, schema_name), max_rows, on_batch)
        except EngineError as e:
            status, error, failure = "CANCELED" if isinstance(e, statement_ctx.StatementCancelled) else "FAILED", str(e), e
        ai = running.meter.snapshot()
    duration_ms = round((time.perf_counter() - t0) * 1000)
    statement_id = history.record(
        statement=statement, status=status, error=error, duration_ms=duration_ms, row_count=count,
        truncated=truncated, engine=engine_name, schema_name=schema_name, source=source, user=principal["username"],
        started_at=started_at, ai=ai)
    if failure is not None:
        raise failure
    return {"statement_id": statement_id, "columns": columns, "row_count": count, "truncated": truncated, "duration_ms": duration_ms}


def cancel(run_id: str) -> bool:
    """Stops the statement the current person started with `run_id`. False when it is not running (it finished, or has not started)."""
    principal = governance.current_principal()
    return statement_ctx.cancel(run_id, principal.get("id") or principal["username"])


class CancelRequest(BaseModel):
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")


@router.post("/cancel")
def cancel_statement(req: CancelRequest, p: dict[str, Any] = Depends(current_principal)):
    """Stops a statement the editor started with this `run_id`: the engine interrupts it and document functions stop waiting on models. Only its owner can."""
    return {"cancelled": cancel(req.run_id)}


@router.get("/ai-functions", **bounded("fixed catalogue of built-in document SQL functions"))
def ai_functions(p: dict[str, Any] = Depends(current_principal)):
    """The document functions callable in SQL (`ai_extract`, ...): signatures and descriptions for the editor's autocomplete and signature help."""
    return {"items": ai_catalog.describe()}


@router.post("/execute")
def execute(req: SqlRequest, p: dict[str, Any] = Depends(require("sql.execute"))):
    if not req.statement.strip():
        raise HTTPException(status_code=400, detail="Statement is empty")
    try:
        statement = bind_params(req.statement, req.params, req.engine or default_engine_name())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    source = source_label(req.source, "SQL Editor")
    try:
        with _notebook_entity(req.notebook_id, p):
            result = run_and_log(statement, engine=req.engine, schema_name=req.schema_name, row_limit=req.row_limit, source=source, run_id=req.run_id)
    except DataPolicyDenied as e:
        audit_assistant_run(p, source, statement, req.engine, "denied")
        raise HTTPException(status_code=403, detail=str(e))
    except QuotaExceeded:
        audit_assistant_run(p, source, statement, req.engine, "denied")
        raise  # the app's quota handler answers 429 with the structured body
    except EngineError as e:
        audit_assistant_run(p, source, statement, req.engine, "failure")
        raise HTTPException(status_code=400, detail=str(e))
    audit_assistant_run(p, source, statement, req.engine, "success", result["statement_id"])
    result["rows"] = browser_rows(result["rows"])
    return result
