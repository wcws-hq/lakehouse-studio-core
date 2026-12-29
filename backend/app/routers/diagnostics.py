# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Diagnostics API (`/api/diagnostics`): browser event ingestion, issues, activity, traces, per-user timelines, settings, export and erasure.

Permissions: `diagnostics.read` (issues, activity, traces, settings), `diagnostics.users.read` (per-user timelines and user lists; every read is audited),
`diagnostics.manage` (settings, resolving, deleting, erasing). The ingestion endpoints accept any signed-in person for their own events (the user comes from the
session, never from the body) and, for pre-login pages, anonymous callers under a tight limit. See docs/diagnostics.md and app/diagnostics/.
"""
import asyncio
import json
import time
from typing import Any, AsyncIterator

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from app import pagination as pg
from app.auth import config as auth_config
from app.auth import rbac
from app.diagnostics import alerts, context, forward, ingest, lookup, retention, store
from app.diagnostics import settings as cfg
from app.pagination_routes import paged
from app.routers.settings import audit, current_principal, require
from app.stores import settings as identity

router = APIRouter(prefix="/api/diagnostics", tags=["diagnostics"])
read = require("diagnostics.read")
users_read = require("diagnostics.users.read")
manage = require("diagnostics.manage")
Limit = Query(50, ge=1, le=200)
Offset = Query(0, ge=0, le=1_000_000)
LIVE_SECONDS = 30 * 60
LIVE_POLL_SECONDS = 1.0
KEEPALIVE_SECONDS = 15.0


def _fail(e: Exception) -> HTTPException:
    if isinstance(e, store.NotFound):
        return HTTPException(status_code=404, detail=str(e))
    return HTTPException(status_code=422, detail=[{"type": "value_error", "loc": ["query"], "msg": str(e)}])


def _can(p: dict[str, Any], permission: str) -> bool:
    return rbac.has_permission(p["id"], permission)


# ------------------------------------------------------------------------------------------------------------------------------ ingestion

def _session_user(request: Request) -> dict[str, Any] | None:
    """The signed-in person behind an ingestion call, or None for an anonymous page. With sign-in off every caller is the owner."""
    p = getattr(request.state, "principal", None)
    if p is not None:
        return p
    if auth_config.enabled():
        return None
    try:
        return identity.owner()
    except identity.StoreError:
        return None


@router.post("/client-events", status_code=202)
async def client_events(request: Request):
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > ingest.MAX_BODY:
        raise HTTPException(status_code=413, detail=f"Send at most {ingest.MAX_BODY // 1024} KB per request.")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > ingest.MAX_BODY:
            raise HTTPException(status_code=413, detail=f"Send at most {ingest.MAX_BODY // 1024} KB per request.")
        chunks.append(chunk)
    try:
        body = json.loads(b"".join(chunks) or b"null")
    except (ValueError, RecursionError) as e:
        raise HTTPException(status_code=422, detail=[{"type": "json_invalid", "loc": ["body"], "msg": "The body is not valid JSON"}]) from e
    user = await run_in_threadpool(_session_user, request)
    document, status = await run_in_threadpool(ingest.process, body, user=user, ip=request.client.host if request.client else None)
    headers = {"Retry-After": str(document["retry_after"])} if status == 429 else None
    return JSONResponse(document, status_code=status, headers=headers)


@router.get("/client-config")
def client_config(p: dict[str, Any] = Depends(current_principal)):
    return store.client_config(p)


class Prefs(BaseModel):
    opt_out: bool


@router.put("/me/preferences")
def put_preferences(body: Prefs, p: dict[str, Any] = Depends(current_principal)):
    if not cfg.get().privacy.allow_user_opt_out:
        raise HTTPException(status_code=403, detail="Your workspace administrator has not allowed opting out of diagnostics.")
    return {"opted_out": store.set_opted_out(p["id"], body.opt_out)}


def _ndjson(user_id: str) -> Response:
    rows: list[bytes] = []
    truncated = False
    for table, row in store.export_user(user_id):
        if table == "_meta":
            truncated = bool(row["truncated"])
        else:
            rows.append((json.dumps({"table": table, "row": row}, default=str) + "\n").encode())
    return Response(b"".join(rows), media_type="application/x-ndjson", headers={"Content-Disposition": 'attachment; filename="diagnostics-export.ndjson"',
                                                                                  "X-Export-Truncated": "1" if truncated else "0", "Cache-Control": "no-store"})


@router.get("/me/export")
def export_me(p: dict[str, Any] = Depends(current_principal)):
    audit(p, "diagnostics.me.export", "user", p["id"], p["username"])
    return _ndjson(p["id"])


class ReportBody(BaseModel):
    client_id: str = Field(pattern=r"^[A-Za-z0-9_\-]{8,40}$")
    message: str | None = Field(default=None, max_length=2000)
    trace_id: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{32}$")
    route: str | None = Field(default=None, max_length=200)
    release: str | None = Field(default=None, max_length=64)
    breadcrumbs: list[dict[str, Any]] = Field(default_factory=list, max_length=50)


@router.post("/reports")
def post_report(body: ReportBody, p: dict[str, Any] = Depends(current_principal)):
    allowed = list(cfg.get().privacy.query_keys_allowed)
    clean = {"client_id": body.client_id, "message": ingest._s(body.message, 2000, allowed) or None, "trace_id": body.trace_id, "route": context.normalize_path(ingest._s(body.route, 200, allowed), ":id") or None,
             "release": ingest._s(body.release, 64, allowed) or None, "breadcrumbs": ingest._breadcrumbs(body.breadcrumbs, allowed)}
    result, created = store.add_report(p, clean)
    return JSONResponse(result, status_code=201 if created else 200)


@router.get("/reports", **paged("items", mode="native", default=50, maximum=200))
def get_reports(request: Request, status: str | None = None, limit: int = Limit, offset: int = Offset, _p: dict[str, Any] = Depends(read)):
    pager = pg.from_request(request, default=50, maximum=200, exclusive=("offset",))
    try:
        if pager.active:  # page_size / page_token: newest first by id
            out = store.list_reports(status, pager.size + 1, 0, pg.sql_after(["id"], pager))
            items, token = pg.keyset_finish(pager, out["items"], lambda r: [r["id"]])
            return {**out, "items": items, "limit": pager.size, **({pg.NEXT_TOKEN: token} if token else {})}
        return store.list_reports(status, limit, offset)
    except store.Invalid as e:
        raise _fail(e) from e


class ReportPatch(BaseModel):
    status: str


@router.patch("/reports/{report_id}")
def patch_report(report_id: int, body: ReportPatch, _p: dict[str, Any] = Depends(manage)):
    try:
        return store.set_report_status(report_id, body.status)
    except (store.NotFound, store.Invalid) as e:
        raise _fail(e) from e


# ------------------------------------------------------------------------------------------------------------------------------ issues

def _issue_resume(pager: pg.Pager) -> tuple[int, int] | None:
    """The [sort value, id] of the last issue of the previous page, from the token (None on the first page)."""
    if pager.state is None:
        return None
    k = pager.state.get("k")
    if not (isinstance(k, list) and len(k) == 2 and all(isinstance(v, int) and not isinstance(v, bool) for v in k)):
        raise pg.PageError("page_token is not valid for this request")
    return k[0], k[1]


@router.get("/issues", **paged("items", mode="native", default=50, maximum=200))
def get_issues(request: Request, status: str | None = None, type: str | None = None, environment: str | None = Query(None, max_length=80), release: str | None = Query(None, max_length=80),
               user: str | None = Query(None, max_length=80), route: str | None = Query(None, max_length=200), q: str | None = Query(None, max_length=200),
               since: str | None = None, until: str | None = None, sort: str = "last_seen", order: str = "desc", limit: int = Limit, offset: int = Offset,
               p: dict[str, Any] = Depends(read)):
    if user and not _can(p, "diagnostics.users.read"):
        audit(p, "permission.denied", details={"permission": "diagnostics.users.read"}, outcome="denied")
        raise HTTPException(status_code=403, detail="Filtering by user needs the diagnostics.users.read permission.")
    pager = pg.from_request(request, default=50, maximum=200, exclusive=("offset",))
    try:
        if pager.active:  # page_size / page_token: keyset on (sort column, id), in the requested direction
            out = store.list_issues(status=status, type_=type, environment=environment, release=release, user=user, route=route, q=q, since=since, until=until, sort=sort,
                                    order=order, limit=pager.size + 1, offset=0, after=_issue_resume(pager), keys=True)
            keys = out.pop("keys")
            more = len(out["items"]) > pager.size
            out["items"], out["limit"] = out["items"][:pager.size], pager.size
            return {**out, **({pg.NEXT_TOKEN: pager.token({"k": keys[pager.size - 1]})} if more else {})}
        return store.list_issues(status=status, type_=type, environment=environment, release=release, user=user, route=route, q=q, since=since, until=until, sort=sort,
                                 order=order, limit=limit, offset=offset)
    except store.Invalid as e:
        raise _fail(e) from e


class BulkBody(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=200)
    action: str


@router.post("/issues/bulk")
def bulk(body: BulkBody, p: dict[str, Any] = Depends(manage)):
    try:
        updated = store.bulk_update(body.ids, body.action, p["username"])
    except store.Invalid as e:
        raise _fail(e) from e
    audit(p, "diagnostics.issue.bulk", "issue", details={"action": body.action, "count": len(body.ids), "updated": updated})
    return {"updated": updated}


@router.get("/issues/{issue_id}")
def get_issue(issue_id: int, _p: dict[str, Any] = Depends(read)):
    try:
        return store.get_issue(issue_id)
    except store.NotFound as e:
        raise _fail(e) from e


@router.get("/issues/{issue_id}/occurrences/{occurrence_id}")
def get_occurrence(issue_id: int, occurrence_id: int, _p: dict[str, Any] = Depends(read)):
    try:
        return store.get_occurrence(issue_id, occurrence_id)
    except store.NotFound as e:
        raise _fail(e) from e


@router.get("/issues/{issue_id}/fixer")
def get_fixer(issue_id: int, occurrence: int | None = None, _p: dict[str, Any] = Depends(read)):
    try:
        return {"markdown": lookup.fixer(issue_id, occurrence)}
    except store.NotFound as e:
        raise _fail(e) from e


class IssuePatch(BaseModel):
    status: str | None = None
    assignee: str | None = Field(default=None, max_length=80)
    fix_ref: str | None = Field(default=None, max_length=500)


@router.patch("/issues/{issue_id}")
def patch_issue(issue_id: int, body: IssuePatch, p: dict[str, Any] = Depends(manage)):
    fields = body.model_fields_set
    assignee = (body.assignee or "").strip() or None
    if "assignee" in fields and assignee and identity.principal_by_username(assignee) is None:
        raise HTTPException(status_code=422, detail=[{"type": "value_error", "loc": ["body", "assignee"], "msg": "There is no active user with that name"}])
    try:
        before = store.get_issue(issue_id)
        issue = store.update_issue(issue_id, p["username"], status=body.status, assignee=assignee, set_assignee="assignee" in fields, fix_ref=(body.fix_ref or "").strip() or None,
                                   set_fix_ref="fix_ref" in fields)
    except (store.NotFound, store.Invalid) as e:
        raise _fail(e) from e
    changed = {k: {"from": before[k], "to": issue[k]} for k in ("status", "assignee", "fix_ref") if before[k] != issue[k]}
    if changed:
        audit(p, "diagnostics.issue.update", "issue", str(issue_id), issue["short_id"], details=changed)
    return issue


class CommentBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    client_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_\-]{8,40}$")


@router.post("/issues/{issue_id}/comments", status_code=201)
def post_comment(issue_id: int, body: CommentBody, p: dict[str, Any] = Depends(manage)):
    try:
        return store.add_comment(issue_id, p["username"], body.text.strip(), body.client_id)
    except store.NotFound as e:
        raise _fail(e) from e


@router.delete("/issues/{issue_id}", status_code=204)
def delete_issue(issue_id: int, p: dict[str, Any] = Depends(manage)):
    if store.delete_issue(issue_id):
        audit(p, "diagnostics.issue.delete", "issue", str(issue_id), f"LH-{issue_id}")
    return Response(status_code=204)


# ------------------------------------------------------------------------------------------------------------------------------ overview, activity, trace, live

@router.get("/overview")
def get_overview(range: str = "24h", environment: str | None = Query(None, max_length=80), _p: dict[str, Any] = Depends(read)):
    try:
        return store.overview(range, environment)
    except store.Invalid as e:
        raise _fail(e) from e


@router.get("/activity", **paged("items", mode="native", default=50, maximum=200))
def get_activity(request: Request, since: str | None = None, until: str | None = None, method: str | None = Query(None, max_length=10), route: str | None = Query(None, max_length=200),
                 status: str | None = Query(None, max_length=5), trace_id: str | None = Query(None, max_length=64), user: str | None = Query(None, max_length=80),
                 limit: int = Limit, offset: int = Offset, p: dict[str, Any] = Depends(read)):
    can_users = _can(p, "diagnostics.users.read")
    if user and not can_users:
        audit(p, "permission.denied", details={"permission": "diagnostics.users.read"}, outcome="denied")
        raise HTTPException(status_code=403, detail="Filtering by user needs the diagnostics.users.read permission.")
    pager = pg.from_request(request, default=50, maximum=200, exclusive=("offset",))
    try:
        if pager.active:  # page_size / page_token: newest first by id; the user columns are masked per caller in every row
            out = store.list_activity(since=since, until=until, method=method, route=route, status=status, trace_id=trace_id, user=user, users_visible=can_users,
                                      limit=pager.size + 1, offset=0, after=pg.sql_after(["id"], pager))
            items, token = pg.keyset_finish(pager, out["items"], lambda r: [r["id"]])
            return {**out, "items": items, "limit": pager.size, **({pg.NEXT_TOKEN: token} if token else {})}
        return store.list_activity(since=since, until=until, method=method, route=route, status=status, trace_id=trace_id, user=user, users_visible=can_users, limit=limit,
                                   offset=offset)
    except store.Invalid as e:
        raise _fail(e) from e


@router.get("/trace/{trace_id}")
def get_trace(trace_id: str, p: dict[str, Any] = Depends(read)):
    try:
        return lookup.trace(trace_id, _can(p, "diagnostics.users.read"))
    except store.Invalid as e:
        raise _fail(e) from e


def _live_rows(after: int) -> list[dict[str, Any]]:
    from contextlib import closing

    with closing(store.open_ro()) as c:
        rows = c.execute("select o.*, i.title, i.type, i.source, i.status istatus from occurrences o join issues i on i.id=o.issue_id where o.id > ? order by o.id limit 100", (after,)).fetchall()
    return [{**store._occ_summary(r), "issue_id": r["issue_id"], "title": r["title"], "type": r["type"], "source": r["source"], "status": r["istatus"]} for r in rows]


def _max_occurrence() -> int:
    from contextlib import closing

    with closing(store.open_ro()) as c:
        return c.execute("select coalesce(max(id),0) m from occurrences").fetchone()["m"]


@router.get("/live", responses={200: {"content": {"text/event-stream": {}}, "description": "Server-sent events: one occurrence event per new error, a keepalive comment while quiet; ends after 30 minutes"}})
async def live(request: Request, after: int | None = Query(None, ge=0), _p: dict[str, Any] = Depends(read)):
    last = after if after is not None else await run_in_threadpool(_max_occurrence)

    async def stream() -> AsyncIterator[bytes]:
        nonlocal last
        started = time.monotonic()
        quiet = 0.0
        yield b": connected\n\n"
        while time.monotonic() - started < LIVE_SECONDS:
            if await request.is_disconnected():
                return
            rows = await run_in_threadpool(_live_rows, last)
            for r in rows:
                last = max(last, r["id"])
                yield f"id: {r['id']}\nevent: occurrence\ndata: {json.dumps(r)}\n\n".encode()
            if rows:
                quiet = 0.0
            else:
                quiet += LIVE_POLL_SECONDS
                if quiet >= KEEPALIVE_SECONDS:
                    quiet = 0.0
                    yield b": keepalive\n\n"
            await asyncio.sleep(LIVE_POLL_SECONDS)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------------------------------------------------------------------ users

@router.get("/users", **paged("items", mode="offset", default=50, maximum=199))
def get_users(q: str | None = Query(None, max_length=80), since: str | None = None, sort: str = "last_active", limit: int = Limit, offset: int = Offset,
              p: dict[str, Any] = Depends(users_read)):
    try:
        result = store.list_users(q=q, since=since, sort=sort, limit=limit, offset=offset)
    except store.Invalid as e:
        raise _fail(e) from e
    audit(p, "diagnostics.user.read", "users", details={"view": "list", "q": bool(q), "returned": len(result["items"])})
    return result


@router.get("/users/{user_id}/timeline", **paged("items", mode="cursor", default=50, maximum=200, cursor_param="before", next_cursor="next_before"))
def get_timeline(user_id: str, types: str | None = None, since: str | None = None, until: str | None = None, route: str | None = Query(None, max_length=200),
                 session_id: str | None = Query(None, max_length=40), before: str | None = Query(None, max_length=60), limit: int = Limit, p: dict[str, Any] = Depends(users_read)):
    try:
        result = store.timeline(user_id, types=types, since=since, until=until, route=route, session_id=session_id, before=before, limit=limit)
    except (store.NotFound, store.Invalid) as e:
        raise _fail(e) from e
    audit(p, "diagnostics.user.read", "user", user_id, result["user"]["username"],
          {"view": "timeline", "types": types, "since": since, "until": until, "route": route, "session": bool(session_id), "returned": len(result["items"])})
    return result


@router.get("/users/{user_id}/export")
def export_user(user_id: str, p: dict[str, Any] = Depends(users_read)):
    try:
        name = store.principal_name(user_id)
    except store.NotFound as e:
        raise _fail(e) from e
    audit(p, "diagnostics.user.export", "user", user_id, name["username"])
    return _ndjson(user_id)


@router.delete("/users/{user_id}")
def erase_user(user_id: str, p: dict[str, Any] = Depends(manage)):
    counts = store.erase_user(user_id)
    audit(p, "diagnostics.user.erase", "user", user_id, details={"rows": counts})
    return {"erased": counts}


class UxBody(BaseModel):
    days: int = Field(ge=1, le=30)


@router.put("/ux-trail/{user_id}")
def put_ux_trail(user_id: str, body: UxBody, p: dict[str, Any] = Depends(manage)):
    try:
        target = identity.get_principal(user_id, "user")
    except identity.NotFound as e:
        raise HTTPException(status_code=404, detail="user not found") from e
    result = store.set_ux_trail(user_id, target["username"], body.days)
    audit(p, "diagnostics.ux_trail.update", "user", user_id, target["username"], {"days": body.days})
    return result


@router.delete("/ux-trail/{user_id}")
def delete_ux_trail(user_id: str, p: dict[str, Any] = Depends(manage)):
    result = store.set_ux_trail(user_id, "", None)
    audit(p, "diagnostics.ux_trail.update", "user", user_id, details={"days": 0})
    return result


# ------------------------------------------------------------------------------------------------------------------------------ settings and operations

@router.get("/settings")
def get_settings(_p: dict[str, Any] = Depends(read)):
    return store.settings_document()


def _validation_422(e: ValidationError) -> HTTPException:
    detail = [{"type": err["type"], "loc": ["body", *err["loc"]], "msg": str(err["msg"]).removeprefix("Value error, ")} for err in e.errors()]
    return HTTPException(status_code=422, detail=detail)


@router.put("/settings")
def put_settings(body: dict[str, Any] = Body(...), p: dict[str, Any] = Depends(manage)):
    dsn = (body.get("forwarder") or {}).get("dsn") if isinstance(body.get("forwarder"), dict) else None
    if dsn:
        try:
            forward.validate(dsn)
        except (ValueError, forward.netsafe.UnsafeTarget) as e:
            raise HTTPException(status_code=422, detail=[{"type": "value_error", "loc": ["body", "forwarder", "dsn"], "msg": str(e)}]) from e
    try:
        document, changed = store.update_settings(body)
    except ValidationError as e:
        raise _validation_422(e) from e
    if changed:
        audit(p, "diagnostics.settings.update", "diagnostics", details={"changed": changed})
    return document


@router.post("/purge")
def post_purge(p: dict[str, Any] = Depends(manage)):
    result = retention.purge()
    alerts.audit_purge(p["username"], result, p["id"])
    return result


@router.post("/alerts/test")
def post_alert_test(p: dict[str, Any] = Depends(manage)):
    return {"sent": alerts.send_test(p)}


@router.post("/forwarder/test")
def post_forwarder_test(_p: dict[str, Any] = Depends(manage)):
    dsn = store.forwarder_dsn()
    if not dsn:
        return {"ok": False, "detail": "No DSN is saved. Add one first."}
    ok, detail = forward.test(dsn)
    return {"ok": ok, "detail": detail}
