# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Personal data: scan tables for sensitive columns (Presidio), tag them, and forget a data subject with a certificate.

Scans keep counts and entity types only. The identifier of an erasure only ever travels in a POST body: it is never put in a URL, a log
line, an audit row, a notification, an error message or a stored record (the certificate holds a salted scrypt digest). Request bodies of the
erasure routes are read as plain objects and checked by hand, because the framework's validation errors echo the rejected input.
"""
import json
import threading
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app import pagination as pg
from app.auth import rbac
from app.governance import context as governance
from app.pagination_routes import bounded, paged
from app.quality import common, erasure, pii, scheduler
from app.quality.common import QualityError, errors
from app.routers.ml_permissions import require_level
from app.routers.settings import require
from app.stores import pii as store
from app.stores.settings import record_audit

router = APIRouter(prefix="/api/pii", tags=["pii"])

read = require("catalog.read")
write = require("catalog.write")
eraser = require("pii.erase")


def _audit(p: dict[str, Any], action: str, target_type: str, target_id: str, name: str | None, details: dict[str, Any] | None = None) -> None:
    record_audit(p["username"], action, target_type, target_id, name, details, actor_id=p["id"])


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="not found")


def _table(fqn: str) -> str:
    fqn = (fqn or "").strip()
    with errors():
        common.split_fqn(fqn)
    return fqn


def _sees(p: dict[str, Any], fqn: str) -> bool:
    return rbac.can_object(p["id"], "table", fqn, "CAN_VIEW")


def _shown(c: dict[str, Any], p: dict[str, Any]) -> dict[str, Any] | None:
    """A certificate as `p` may see it: only the tables they may see (the stored copy names every table of the erasure), and None when they may see none of them,
    so that nobody learns an erasure happened on tables they cannot even browse."""
    tables = [t for t in c["tables"] if _sees(p, t["table"])]
    if not tables:
        return None
    return {**c, "tables": tables, "purges": [{**x, "tables": [t for t in x["tables"] if _sees(p, t["table"])]} for x in c["purges"]]}


def _need_tag(p: dict[str, Any], fqn: str) -> None:
    """403 unless `p` holds APPLY TAG on the table (or a container of it), or MANAGE: tags drive column masks, so the catalog's tag route asks the same."""
    if rbac.decide_object(p["id"], "table", fqn, "CAN_MANAGE").allowed or rbac.holds_privilege(p["id"], "table", fqn, "APPLY TAG"):
        return
    raise HTTPException(status_code=403, detail=f"Blocked by table access: you need APPLY TAG or MANAGE on table {fqn}. Ask its owner, someone holding MANAGE on it or a container of it, "
                                                "or a workspace administrator to grant it in Catalog > Permissions.")


# ---------------------------------------------------------------- options and overview

@router.get("/options", **bounded("a fixed catalogue: the entity types Presidio can detect and the scan limits"))
def options(_p: dict[str, Any] = Depends(read)):
    return pii.options()


@router.get("/overview", **paged("tables", ident=("fqn",)))
def overview(p: dict[str, Any] = Depends(read)):
    """Every table that was scanned (newest successful scan) and every table with a schedule."""
    scheduled = {r["fqn"]: r for r in store.scheduled_tables()}
    rows = {r["fqn"]: {**r, "schedule": None} for r in store.latest_classified()}
    for fqn, s in scheduled.items():
        rows.setdefault(fqn, {"fqn": fqn, "id": None, "finished_at": None, "classified": 0})["schedule"] = {"cron": s["cron"], "timezone": s["timezone"], "enabled": bool(s["enabled"]), "next_run_at": s["next_run_at"]}
    return {"tables": sorted((r for r in rows.values() if _sees(p, r["fqn"])), key=lambda r: r["fqn"])}


@router.get("/columns", **paged("columns"))
def columns(table: str, engine: str | None = None, p: dict[str, Any] = Depends(read)):
    """Columns of a table with their types, for choosing the columns of an erasure."""
    fqn = _table(table)
    require_level(p, "table", fqn, "CAN_VIEW")
    with errors():
        cols = common.require_columns(common.engine(engine), fqn)
    return {"table": fqn, "columns": cols}


# ---------------------------------------------------------------- scans

class ScanIn(BaseModel):
    table: str
    engine: str | None = None
    entities: list[str] | None = None
    threshold: float | None = None
    sample_size: int | None = None
    ratio: float | None = None
    max_columns: int | None = None


def _detail(fqn: str, scan: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    return {**pii.view(fqn, scan, p), "suggestions": pii.suggestions(fqn, scan)}


@router.post("/scan", status_code=202)
def scan_now(body: ScanIn, p: dict[str, Any] = Depends(write)):
    """Start a scan as the caller; fields left out come from the table's saved settings, then the defaults. It runs in the background. Poll `GET /api/pii/scans/{id}` until the status is not `running`."""
    fqn = _table(body.table)
    require_level(p, "table", fqn, "CAN_READ")
    with errors():
        saved = store.get_config(fqn) or {}
        given = {k: v for k, v in body.model_dump(exclude={"table", "engine"}).items() if v is not None}
        settings = pii.normalize({**{k: saved[k] for k in ("entities", "threshold", "sample_size", "ratio", "max_columns") if k in saved}, **given})
        scan_id = pii.start(fqn, body.engine or saved.get("engine") or None, settings, "manual", p["username"])
    threading.Thread(target=governance.thread_target(pii.run), args=(scan_id, fqn, body.engine or saved.get("engine") or None, settings), daemon=True, name=f"pii-scan-{scan_id}").start()
    _audit(p, "pii.scan", "table", fqn, fqn, {"scan_id": scan_id, "entities": settings["entities"], "sample_size": settings["sample_size"]})
    return {"id": scan_id, "status": "running"}


@router.get("/scans", **paged("scans", mode="native", default=30, maximum=199))
def scans(request: Request, table: str, limit: int = 30, offset: int = Query(0, ge=0), p: dict[str, Any] = Depends(read)):
    pager = pg.from_request(request, default=30, maximum=199, exclusive=("offset",))
    fqn = _table(table)
    require_level(p, "table", fqn, "CAN_VIEW")
    if not pager.active:
        return {"table": fqn, "scans": store.list_scans(fqn, max(1, min(limit, 200)), offset)}
    # newest first by the unique id: scans recorded while someone pages never shift a page
    page, token = pg.keyset_finish(pager, store.list_scans(fqn, pager.size + 1, after=pg.sql_after(["id"], pager)), lambda r: [r["id"]])
    return {"table": fqn, "scans": page, **({pg.NEXT_TOKEN: token} if token else {})}


@router.get("/scans/{scan_id}")
def scan_detail(scan_id: int, p: dict[str, Any] = Depends(read)):
    scan = store.get_scan(scan_id)
    if scan is None:
        raise _not_found()
    require_level(p, "table", scan["fqn"], "CAN_VIEW")
    return _detail(scan["fqn"], scan, p)


@router.get("/table")
def table_state(table: str, p: dict[str, Any] = Depends(read)):
    """Settings, newest successful scan (with diff and suggestions), the running scan and the tags a table carries."""
    fqn = _table(table)
    require_level(p, "table", fqn, "CAN_VIEW")
    latest = store.latest_scan(fqn)
    recent = store.list_scans(fqn, 1)
    return {
        "table": fqn,
        "config": store.get_config(fqn),
        "latest": _detail(fqn, latest, p) if latest else None,
        "running": store.running_scan(fqn),
        "last_error": recent[0]["error"] if recent and recent[0]["status"] == "failed" else None,
        "tags": pii.table_tags(fqn),
    }


# ---------------------------------------------------------------- settings and schedule

class ConfigIn(ScanIn):
    cron: str | None = None
    timezone: str = "UTC"
    enabled: bool = True


@router.put("/config")
def save_config(body: ConfigIn, p: dict[str, Any] = Depends(write)):
    fqn = _table(body.table)
    require_level(p, "table", fqn, "CAN_MANAGE")  # the schedule scans the table's values on its own, as the table's owner: setting one is part of managing the table
    with errors():
        settings = pii.normalize(body.model_dump(exclude={"table", "engine", "cron", "timezone", "enabled"}))
        common.table_kind(common.engine(body.engine), fqn)
        cron = " ".join((body.cron or "").split()) or None
        if cron:
            try:
                scheduler.validate(cron, body.timezone, firing=body.enabled)
            except ValueError as e:
                raise QualityError(str(e)) from e
        owner = common.owner_of(fqn) or p["username"]
        saved = store.save_config(fqn, {**settings, "engine": body.engine or "", "cron": cron, "timezone": body.timezone or "UTC", "enabled": body.enabled,
                                        "owner": owner, "next_run_at": pii.next_run(cron, body.timezone, body.enabled, common.now_ms())}, common.now_ms())
    _audit(p, "pii.config", "table", fqn, fqn, {"cron": cron, "timezone": body.timezone, "enabled": body.enabled, "entities": settings["entities"]})
    return saved


# ---------------------------------------------------------------- tags

class ApplyIn(BaseModel):
    scan_id: int
    columns: list[str] = Field(min_length=1, max_length=500)


@router.post("/apply")
def apply_tags(body: ApplyIn, p: dict[str, Any] = Depends(read)):
    """Write the suggested `pii.<entity>` tags of the chosen columns, keeping the tags those columns already have. Needs what the catalog's own tag route needs:
    APPLY TAG or MANAGE on the table. A scan of a table the caller may not see is as unknown as a scan that does not exist."""
    scan = store.get_scan(body.scan_id)
    if scan is None or not _sees(p, scan["fqn"]):
        raise _not_found()
    _need_tag(p, scan["fqn"])
    with errors():
        applied = pii.apply_tags(scan["fqn"], scan, body.columns)
    _audit(p, "pii.apply", "table", scan["fqn"], scan["fqn"], {"scan_id": scan["id"], "columns": [a["column"] for a in applied], "tags": sorted({k for a in applied for k in a["tags"]})})
    return {"table": scan["fqn"], "applied": applied}


# ---------------------------------------------------------------- erasure

def _text(body: dict[str, Any], key: str, limit: int) -> str:
    v = body.get(key)
    return v.strip()[:limit] if isinstance(v, str) else ""


def _request(body: Any) -> tuple[str, list[dict[str, Any]], bool, str | None]:
    """(identifier, targets, case-insensitive, engine) from a request body, with errors that never quote the body."""
    if not isinstance(body, dict):
        raise QualityError("send a JSON object")
    engine = body.get("engine")
    return erasure.clean_identifier(body.get("identifier")), erasure.normalize_targets(body.get("targets")), body.get("case_insensitive", True) is not False, engine if isinstance(engine, str) and engine else None


@router.get("/erasure/tag-keys", **paged("keys", ident=("key",)))
def erasure_tag_keys(p: dict[str, Any] = Depends(read)):
    return {"keys": erasure.tag_keys(p)}


@router.get("/erasure/targets", **paged("targets", ident=("id",)))
def erasure_targets(tag_key: str, p: dict[str, Any] = Depends(read)):
    """Columns that carry a tag, in every table the caller may see: the mapping of an erasure by tag."""
    with errors():
        return {"tag_key": tag_key.strip(), "targets": [{**t, "id": f"{t['table']}#{t['column']}"} for t in erasure.targets_by_tag(p, tag_key)]}  # `id`: what a page token follows (a table repeats for each of its columns)


@router.post("/erasure/plan")
def erasure_plan(body: dict[str, Any] = Body(...), p: dict[str, Any] = Depends(write)):
    """The statements an erasure would run, with the identifier shown as `<identifier>`. The body carries no identifier."""
    if not isinstance(body, dict):
        raise QualityError("send a JSON object")
    with errors():
        targets = erasure.normalize_targets(body.get("targets"))
        return {"tables": erasure.plan(p, targets, body.get("case_insensitive", True) is not False, body.get("engine") or None)}


@router.post("/erasure/preview")
def erasure_preview(body: dict[str, Any] = Body(...), p: dict[str, Any] = Depends(write)):
    """How many rows of each mapped table hold the identifier. Counts only: no row and no part of the identifier is returned."""
    with errors():
        ident, targets, ci, engine = _request(body)
        tables = erasure.preview(p, targets, ci, ident, engine)
    _audit(p, "pii.erase.preview", "erasure", "preview", None, {"tables": [{"table": t["table"], "matches": t["matches"]} for t in tables]})
    return {"tables": tables, "total": sum(t["matches"] or 0 for t in tables)}


@router.post("/erasure/execute")
def erasure_execute(body: dict[str, Any] = Body(...), p: dict[str, Any] = Depends(eraser)):
    """Erase the identifier from the mapped tables and store a certificate. Needs `pii.erase`, the confirmation text ERASE and a reason."""
    with errors():
        ident, targets, ci, engine = _request(body)
        if body.get("confirm") != erasure.CONFIRM:
            raise QualityError(f"type {erasure.CONFIRM} to confirm")
        reason = _text(body, "reason", 500)
        if len(reason) < 3:
            raise QualityError("give a reason for the erasure (at least 3 characters)")
        if ident.casefold() in reason.casefold():
            raise QualityError("the reason is stored with the certificate and must not contain the identifier")
        tag_key = _text(body, "tag_key", 200) or None
        cert = erasure.execute(p, targets, ci, ident, engine, reason, tag_key)
    _audit(p, "pii.erase", "erasure", cert["id"], None, {"certificate": cert["id"], "reason": reason, "status": cert["status"],
                                                          "tables": [{"table": t["table"], "action": t["action"], "status": t["status"], "rows_affected": t["rows_affected"]} for t in cert["tables"]]})
    return cert


@router.post("/erasure/verify")
def erasure_verify(body: dict[str, Any] = Body(...), p: dict[str, Any] = Depends(eraser)):
    """Which certificates were issued for this identifier (compared by salted digest). With `certificate_id` only that one is checked; otherwise the newest ones, and
    `checked` of `total` says whether an older certificate was left out."""
    if not isinstance(body, dict):
        raise QualityError("send a JSON object")
    with errors():
        ident = erasure.clean_identifier(body.get("identifier"))
        cid = body.get("certificate_id")
        matches, checked, total = erasure.verify(ident, cid if isinstance(cid, str) and cid else None)
    _audit(p, "pii.erase.verify", "erasure", (cid if isinstance(cid, str) and cid else "all"), None, {"matches": len(matches), "checked": checked, "total": total})
    return {"matches": matches, "matched": bool(matches), "checked": checked, "total": total}


@router.get("/erasure/certificates", **bounded("store.list_certificates returns the newest 200 certificates (`limit: int = 200`, never raised by this route)"))
def certificates(p: dict[str, Any] = Depends(read)):
    return {"certificates": [shown for c in store.list_certificates() if (shown := _shown(c, p)) is not None]}


@router.get("/erasure/certificates/{cid}")
def certificate(cid: str, p: dict[str, Any] = Depends(read)):
    c = store.get_certificate(cid)
    shown = _shown(c, p) if c is not None else None
    if shown is None:
        raise _not_found()
    return shown


@router.get("/erasure/certificates/{cid}/download")
def certificate_download(cid: str, p: dict[str, Any] = Depends(eraser)):
    """The certificate as a JSON file, with the salt and digest that let anyone holding the identifier verify it."""
    c = store.get_certificate(cid, secret=True)
    shown = _shown(c, p) if c is not None else None
    if shown is None:
        raise _not_found()
    salt, digest = shown.pop("salt"), shown.pop("digest")
    doc = {**shown, "verification": {"algorithm": shown["algorithm"], "input": "the identifier trimmed and case-folded (UTF-8)", "salt_hex": salt, "digest_hex": digest}}
    _audit(p, "pii.erase.download", "erasure", cid, None)
    return Response(json.dumps(doc, indent=2), media_type="application/json", headers={"Content-Disposition": f'attachment; filename="erasure-certificate-{cid}.json"'})


class PurgeIn(BaseModel):
    dry_run: bool = True
    confirm: str = ""
    expire_log: bool = True


@router.post("/erasure/certificates/{cid}/purge")
def certificate_purge(cid: str, body: PurgeIn, p: dict[str, Any] = Depends(eraser)):
    """VACUUM with retention 0 on the Delta tables of a certificate (and, by default, clean their older transaction log entries) so earlier versions stop
    holding the erased rows. A dry run counts; a real run needs the confirmation text and ends time travel to earlier versions of those tables."""
    with errors():
        if not body.dry_run and body.confirm != erasure.CONFIRM_PURGE:
            raise QualityError(f"type {erasure.CONFIRM_PURGE} to confirm")
        out = erasure.purge(p, cid, body.dry_run, body.expire_log)
    _audit(p, "pii.purge", "erasure", cid, None, {"dry_run": body.dry_run, "expire_log": body.expire_log,
                                                 "tables": [{"table": t["table"], "files": t["files"], "log_versions": t["log_versions"], "error": bool(t["error"])} for t in out["tables"]]})
    return out


pii.init()
scheduler.start()
