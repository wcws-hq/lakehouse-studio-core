# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""AI data protection: migration of existing content, the verifier and break-glass legal access. The rest of /api/ai-protection (status, keys, provider,
rotation, erase) is in ai_protection.py."""
from contextlib import contextmanager
from typing import Any, Iterator, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from app import pagination as pg
from app.aiprotect import legal, migrate
from app.pagination_routes import paged
from app.routers.settings import audit, require
from app.stores import settings as settings_store

router = APIRouter(prefix="/api/ai-protection", tags=["ai-protection"])

manage = require("ai.governance.manage")
read_status = require("ai.governance.manage", "ai.activity.read")
read_log = require("ai.governance.manage", "audit.read")


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except migrate.MigrationError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    except legal.LegalAccessError as e:
        headers = {"Retry-After": str(e.retry_after)} if e.retry_after else None
        raise HTTPException(status_code=e.status, detail=str(e), headers=headers) from e


# ---------------------------------------------------------------- migration

class MigrationBody(BaseModel):
    kind: Literal["migrate", "reseal"] = "migrate"
    dry_run: bool = False
    confirm: str | None = Field(default=None, max_length=20)


class CancelBody(BaseModel):
    id: str | None = Field(default=None, max_length=64)


class VerifyBody(BaseModel):
    marker: str | None = Field(default=None, max_length=migrate.MARKER_MAX_CHARS)


@router.get("/migration")
def get_migration(job_id: str | None = Query(default=None, alias="id", max_length=64), _p: dict[str, Any] = Depends(read_status)):
    """The running job, else the last one ({state: "none"} when none ever ran): state, percent, rows per second, eta, progress per target."""
    with _errors():
        return migrate.status(job_id)


@router.post("/migration")
def post_migration(body: MigrationBody, p: dict[str, Any] = Depends(manage)):
    """Start sealing existing plaintext (kind migrate) or re-sealing older key versions (kind reseal). A dry run only counts. A real run needs
    `confirm` equal to the kind. While a job runs, the same request returns that job."""
    if not body.dry_run and body.confirm != body.kind:
        raise HTTPException(status_code=422, detail=f"confirm must be {body.kind!r} to start a real run")
    with _errors():
        job = migrate.start(body.kind, dry_run=body.dry_run, actor=p["username"])
    if job.pop("created"):
        audit(p, "ai.migration.start", "ai-migration", job["id"], None, {"kind": job["kind"], "dry_run": job["dry_run"]})
    return job


@router.post("/migration/cancel")
def post_cancel(body: CancelBody, p: dict[str, Any] = Depends(manage)):
    """Stop the running job after its current batch (the id defaults to the running job). Nothing running: returns the last job unchanged."""
    with _errors():
        current = migrate.status(body.id)
        if current["state"] not in migrate.ACTIVE:
            return current
        job = migrate.cancel(current["id"])
    audit(p, "ai.migration.cancel", "ai-migration", job["id"], None, {"kind": job["kind"]})
    return job


@router.post("/verify")
def post_verify(body: VerifyBody, p: dict[str, Any] = Depends(manage)):
    """Every target reports no plaintext rows and, with a `marker`, the marker is found nowhere in the stores or in the raw database files."""
    with _errors():
        result = migrate.verify(body.marker)
    audit(p, "ai.verify", "ai-protection", None, None, {"marker_checked": body.marker is not None, "ok": result["ok"], "hits": len(result["marker_hits"])})
    return result


# ---------------------------------------------------------------- legal access

class GrantBody(BaseModel):
    owner_id: str = Field(min_length=1, max_length=64)
    reason: str = Field(max_length=4 * legal.REASON_MAX_CHARS)
    ttl_minutes: int = legal.TTL_DEFAULT_MINUTES
    notify_owner: bool = True


def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


@router.post("/legal-access")
def post_legal_access(body: GrantBody, p: dict[str, Any] = Depends(manage)):
    """Open one person's AI history to you for `ttl_minutes` (1 to 60) because of `reason` (20 to 500 characters). Asking again while your grant for that
    person is active returns the same grant."""
    with _errors():
        return legal.grant(p, body.owner_id, body.reason, body.ttl_minutes, body.notify_owner)


@router.get("/legal-access", **paged("items", mode="cursor", default=legal.GRANTS_PAGE_DEFAULT, maximum=legal.GRANTS_PAGE_MAX))
def get_legal_access(limit: int = Query(default=legal.GRANTS_PAGE_DEFAULT, ge=1, le=legal.GRANTS_PAGE_MAX), cursor: str | None = Query(default=None, max_length=32),
                     _p: dict[str, Any] = Depends(manage)):
    with _errors():
        return legal.list_grants(limit, cursor)


@router.get("/legal-access/log", **paged("items", mode="native", default=legal.LOG_PAGE_DEFAULT, maximum=legal.LOG_PAGE_MAX))
def get_legal_log(request: Request, limit: int = Query(default=legal.LOG_PAGE_DEFAULT, ge=1, le=legal.LOG_PAGE_MAX), offset: int = Query(default=0, ge=0),
                  _p: dict[str, Any] = Depends(read_log)):
    """Audit rows of every grant, read and revoke (who, whose, why, which kind and ids; never content)."""
    pager = pg.from_request(request, default=legal.LOG_PAGE_DEFAULT, maximum=legal.LOG_PAGE_MAX, exclusive=("offset",))
    if pager.active:  # page_size / page_token: newest first by id, so rows written while someone pages never shift a page
        out = settings_store.query_audit(None, legal.AUDIT_PREFIX, None, pager.size + 1, 0, after=pg.sql_after(["id"], pager))
        items, token = pg.keyset_finish(pager, out["items"], lambda r: [r["id"]])
        return {"items": items, "total": out["total"], **({pg.NEXT_TOKEN: token} if token else {})}
    return legal.access_log(limit, offset)


@router.post("/legal-access/{grant_id}/revoke")
def post_revoke(grant_id: str, p: dict[str, Any] = Depends(manage)):
    with _errors():
        return legal.revoke(p, grant_id)


@router.get("/legal-access/{grant_id}/items", **paged("items", mode="cursor", default=legal.ITEMS_PAGE_DEFAULT, maximum=legal.ITEMS_PAGE_MAX))
def get_items(grant_id: str, response: Response, kind: str = Query(max_length=40), cursor: str | None = Query(default=None, max_length=200),
              limit: int = Query(default=legal.ITEMS_PAGE_DEFAULT, ge=1, le=legal.ITEMS_PAGE_MAX), p: dict[str, Any] = Depends(manage)):
    """One page of the grant owner's items of `kind` (`kinds` of the grant lists the registered kinds). Only the grant's administrator, only while it
    is active."""
    no_store(response)
    with _errors():
        return legal.list_items(p, grant_id, kind, cursor, limit)


@router.get("/legal-access/{grant_id}/items/{kind}/{resource_id}")
def get_item(grant_id: str, kind: str, resource_id: str, response: Response, p: dict[str, Any] = Depends(manage)):
    no_store(response)
    with _errors():
        return legal.read_item(p, grant_id, kind, resource_id)
