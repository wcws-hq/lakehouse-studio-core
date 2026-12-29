# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Operations API: the health overview, health alert rules, rate limits, telemetry, and the audit trail's integrity, export, forwarding and retention.

Reads of health data need `metrics.read`; reads of the audit trail need `audit.read`; every change needs `admin.manage` and is audited.
Paths are spelled out in full because `GET /api/settings/audit/export` lives beside the audit log in the settings namespace.
"""
import json
from datetime import datetime, timezone
from typing import Any, Iterator, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.account import access
from app.ops import auditchain, health, limits, tracing
from app.pagination_routes import bounded
from app.routers import export
from app.routers.settings import admin, audit, require
from app.stores import ops as store
from app.stores import settings as settings_store

router = APIRouter(tags=["ops"])
read = require("metrics.read")
audit_read = require("audit.read")


# ---------------------------------------------------------------- overview and health rules

@router.get("/api/ops/overview")
def overview(p: dict[str, Any] = Depends(read)):
    return health.snapshot(p)


class RuleBody(BaseModel):
    id: str | None = None
    name: str
    metric: str
    operator: str
    threshold: float
    for_seconds: int = 0
    enabled: bool = False
    repeat_minutes: int = 60
    owner: str | None = None


class RulesBody(BaseModel):
    rules: list[RuleBody]


@router.get("/api/ops/health-rules", **bounded("at most health.MAX_RULES (100) rules: health.save_rules rejects a longer list; the unsaved defaults are a fixed template"))
def get_rules(_p: dict[str, Any] = Depends(read)):
    return {"rules": health.list_rules(), **health.rule_state()}


@router.put("/api/ops/health-rules")
def put_rules(body: RulesBody, p: dict[str, Any] = Depends(admin)):
    before = {r["id"]: r for r in health.list_rules()}
    try:
        rules = health.save_rules([r.model_dump() for r in body.rules])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    changed = [r["id"] for r in rules if before.get(r["id"]) != r] + [rid for rid in before if rid not in {r["id"] for r in rules}]
    audit(p, "ops.health_rules.update", "health_rules", details={"changed": changed, "enabled": [r["id"] for r in rules if r["enabled"]]})
    return {"rules": rules, **health.rule_state()}


# ---------------------------------------------------------------- rate limits

def _limits_doc() -> dict[str, Any]:
    return {"config": limits.config(), "defaults": limits.DEFAULTS, "labels": limits.LABELS,
            "recent": [{**r, "ts": datetime.fromtimestamp(r["ts"], timezone.utc).isoformat(timespec="seconds")} for r in limits.recent]}


@router.get("/api/ops/limits")
def get_limits(_p: dict[str, Any] = Depends(read)):
    return _limits_doc()


class LimitsBody(BaseModel):
    enabled: bool | None = None
    auth: int | None = None
    write: int | None = None
    read: int | None = None
    heavy: int | None = None


@router.put("/api/ops/limits")
def put_limits(body: LimitsBody, p: dict[str, Any] = Depends(admin)):
    before = dict(limits.config())
    if body.auth is not None and body.auth != before["auth"] and not access.is_account_admin(p):
        raise HTTPException(status_code=403, detail="The sign-in limit applies to every environment. Only an account admin can change it.")
    try:
        config = limits.save(body.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    changes = {k: {"from": before[k], "to": v} for k, v in config.items() if before.get(k) != v}
    if changes:
        audit(p, "ratelimit.update", "rate_limits", details=changes)
    return _limits_doc()


# ---------------------------------------------------------------- telemetry

def _telemetry() -> dict[str, Any]:
    return {**tracing.apply_config(), "log_format": tracing.log_format(), "header": "X-Trace-Id", "trace_id": tracing.current_trace_id()}


@router.get("/api/ops/telemetry")
def get_telemetry(_p: dict[str, Any] = Depends(read)):
    return _telemetry()


class TelemetryBody(BaseModel):
    endpoint: str | None = Field(default=None, max_length=500)  # "" switches export off, whatever the environment variable says
    sample_ratio: float | None = Field(default=None, ge=0.0, le=1.0)


@router.put("/api/ops/telemetry")
def put_telemetry(body: TelemetryBody, p: dict[str, Any] = Depends(admin)):
    saved = store.kv_get("telemetry", {}) or {}
    before = tracing.configured()
    try:
        if body.endpoint is not None:
            saved["endpoint"] = tracing.validate_endpoint(body.endpoint)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if body.sample_ratio is not None:
        saved["sample_ratio"] = body.sample_ratio
    store.kv_set("telemetry", saved)
    result = _telemetry()
    audit(p, "telemetry.update", "telemetry", details={"endpoint": {"from": before["endpoint"] or None, "to": result["endpoint"] or None},
                                                        "sample_ratio": {"from": before["sample_ratio"], "to": result["sample_ratio"]}})
    return result


# ---------------------------------------------------------------- audit: status, verify, retention, forwarding, export

@router.get("/api/ops/audit")
def audit_status(_p: dict[str, Any] = Depends(audit_read)):
    return {"chain": auditchain.status(), "retention": auditchain.retention(), "forward": auditchain.public_forward(auditchain.forward_config())}


@router.post("/api/ops/audit/verify")
def audit_verify(p: dict[str, Any] = Depends(audit_read)):
    result = auditchain.verify()
    audit(p, "audit.verify", "audit", details={"ok": result["ok"], "rows": result["rows"], "bad_count": result["bad_count"]}, outcome="success" if result["ok"] else "failed")
    return result


class RetentionBody(BaseModel):
    days: int = Field(ge=settings_store.MIN_AUDIT_RETENTION_DAYS, le=3650)
    auto_purge: bool = False


@router.put("/api/ops/audit/retention")
def audit_retention(body: RetentionBody, p: dict[str, Any] = Depends(admin)):
    try:
        return auditchain.set_retention(body.days, body.auto_purge, p)
    except settings_store.StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e


class ForwardBody(BaseModel):
    enabled: bool | None = None
    kind: Literal["file", "webhook"] | None = None
    format: Literal["ndjson", "syslog"] | None = None
    file_name: str | None = None
    url: str | None = None
    rotate_secret: bool = False
    from_now: bool = True


@router.put("/api/ops/audit/forward")
def audit_forward(body: ForwardBody, p: dict[str, Any] = Depends(admin)):
    try:
        return auditchain.set_forward(body.model_dump(exclude_none=True), p)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


def _spool_audit(filters: dict[str, Any], limit: int) -> tuple[export.Spool, int, bool]:
    spool = export.Spool()
    batch: list[list[Any]] = []
    n = 0
    truncated = False
    try:
        for r in auditchain.export_rows(filters, limit + 1):
            if n >= limit:
                truncated = True
                break
            batch.append(auditchain.row_values(r))
            n += 1
            if len(batch) >= export.BATCH_ROWS:
                spool.add(auditchain.EXPORT_COLUMNS, batch)
                batch = []
        spool.add(auditchain.EXPORT_COLUMNS, batch)
    except BaseException:
        spool.close()
        raise
    return spool, n, truncated


def _ndjson(frame: export.Frame) -> Iterator[bytes]:
    try:
        for batch in frame.batches():
            for row in batch:
                d = dict(zip(frame.columns, row))
                d["details"] = json.loads(d["details"]) if d["details"] else None
                yield (json.dumps(d, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    finally:
        frame.close()


@router.get("/api/settings/audit/export")
async def audit_export(format: Literal["csv", "ndjson"] = "csv", actor: str | None = None, action: str | None = None, q: str | None = None,
                       outcome: str | None = None, since: str | None = None, until: str | None = None, max_rows: int | None = Query(None, ge=1),
                       p: dict[str, Any] = Depends(audit_read)):
    """Audit rows, oldest first, with the same filters as the audit page plus outcome and a time range. Streams through the export spool; capped at
    LAKEHOUSE_EXPORT_MAX_ROWS (the response says so in `X-Export-Truncated`). Every row carries `prev_hash` and `row_hash`, so an export can be checked against a verification."""
    for name, value in (("since", since), ("until", until)):
        if value:
            try:
                datetime.fromisoformat(value)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=f"{name} must be an ISO date or time, for example 2026-01-31 or 2026-01-31T12:00:00") from e
    ceiling = export.max_rows_ceiling()
    limit = min(max_rows or ceiling, ceiling)
    filters = {"actor": actor, "action": action, "q": q, "outcome": outcome, "since": since, "until": until}
    spool, n, truncated = await run_in_threadpool(_spool_audit, filters, limit)
    audit(p, "audit.export", "audit", details={"format": format, "rows": n, "truncated": truncated, "filters": {k: v for k, v in filters.items() if v}})
    name = f"audit-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    extra = {"X-Export-Truncated": "true" if truncated else "false", "X-Export-Max-Rows": str(limit)}
    if format == "csv":
        return await export._respond(spool.frame(), "csv", name, False, None, extra)  # noqa: SLF001 - the one download path shared by every export
    headers = {"Content-Disposition": export._disposition(f"{name}.ndjson"), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Export-Rows": str(n), **extra}  # noqa: SLF001
    return StreamingResponse(_ndjson(spool.frame()), media_type="application/x-ndjson", headers=headers)
