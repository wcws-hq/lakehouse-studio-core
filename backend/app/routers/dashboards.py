# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import asyncio
import json
import re
from contextlib import nullcontext
from typing import Any, Callable, Literal, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.pagination_routes import paged
from app import dashboard_insights, dashboard_lifecycle, dashboard_lvdash, dashboard_refresh, notifier, notify, workspace_settings
from app.ai import gateway as ai_gateway
from app.auth import rbac
from app.dashboard_lifecycle import SCHEDULE_KIND, SCHEDULE_LOCK, remove_schedule_job, schedule_jobs
from app.engines import EngineError
from app.governance.rewrite import DataPolicyDenied
from app.routers.ml_permissions import require_level
from app.routers.settings import audit, current_principal
from app.stores import dashboards as store
from app.stores import destinations as destinations_store
from app.stores import discover as discover_store
from app.stores import jobs as jobs_store

router = APIRouter(prefix="/api/dashboards", tags=["dashboards"])

T = TypeVar("T")
SCHEDULE_TASK_KEY = "refresh"
MAX_SCHEDULE_NAME = 200
MAX_SCHEDULES = 10  # Databricks: a dashboard is limited to 10 schedules (Lakeview REST, create schedule)
ACL_KIND = "dashboard"
Principal = dict[str, Any]


def _guard(fn: Callable[[], T]) -> T:
    try:
        return fn()
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e.args[0]) if e.args else "not found")
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except DataPolicyDenied as e:
        raise HTTPException(status_code=403, detail=str(e))
    except (ValueError, EngineError) as e:
        raise HTTPException(status_code=400, detail=str(e))


def _need(p: Principal, dash_id: str, level: str) -> None:
    """403 unless the principal holds `level` (a hidden dashboard answers like a missing one in private mode), 404 for an unknown dashboard."""
    require_level(p, ACL_KIND, dash_id, level)
    _guard(lambda: store.summary(dash_id))


def _can(p: Principal, dash_id: str, level: str) -> bool:
    return rbac.can_object(p["id"], ACL_KIND, dash_id, level)


def _can_write(p: Principal) -> bool:
    """True when the principal's role may change things at all (Viewer roles may only look)."""
    return rbac.has_any(p["id"], *rbac.WRITE_PERMISSIONS)


class Create(BaseModel):
    name: str
    draft: dict[str, Any] | None = None


class Update(BaseModel):
    name: str | None = None
    starred: bool | None = None


class Draft(BaseModel):
    draft: dict[str, Any]
    base_rev: int | None = None  # the draft revision the editor last saw; a newer save by someone else answers 409


class AdHocQuery(BaseModel):
    sql: str
    params: dict[str, Any] = {}
    catalog: str = ""
    schema_name: str = Field(default="", alias="schema")
    dataset_params: list[dict[str, Any]] = []

    model_config = {"populate_by_name": True}


class DatasetRun(BaseModel):
    version: str = "draft"
    params: dict[str, Any] = {}


class InsightsIn(BaseModel):
    version: Literal["published"] = "published"  # insights read the published dashboard, like a viewer does
    page_id: str = ""  # the page to analyze; empty means the first page (or the page holding `widget_id`)
    widget_id: str = ""  # one chart instead of the whole page
    filters: dict[str, Any] = {}  # the viewer's filter selections keyed by filter id, as for the PDF


class Publish(BaseModel):
    credentials: Literal["publisher", "viewer"] = "publisher"
    notify: bool = False
    base_rev: int | None = None  # the draft revision the publisher saw; a draft someone else changed since is not published (409)


class ImportIn(BaseModel):
    name: str | None = None
    content: Any
    catalog: str = ""  # a default catalog and schema for the datasets that name none (a .lvdash.json carries neither)
    schema_name: str = Field(default="", alias="schema")
    preview: bool = False

    model_config = {"populate_by_name": True}


class ScheduleIn(BaseModel):
    name: str
    cron: str
    timezone: str = "UTC"
    subject: str = ""
    subscribers: list[str] = []
    use_filters: bool = False
    filter_values: dict[str, Any] = {}
    attach_pdf: bool = True  # Databricks: an email subscriber gets a PDF snapshot
    pdf_pages: list[str] = []  # the dashboard pages in the PDF, in order; none means every page
    paused: bool = False


class SchedulePatch(BaseModel):
    name: str | None = None
    cron: str | None = None
    timezone: str | None = None
    subject: str | None = None
    subscribers: list[str] | None = None
    use_filters: bool | None = None
    filter_values: dict[str, Any] | None = None
    attach_pdf: bool | None = None
    pdf_pages: list[str] | None = None
    paused: bool | None = None


# ---------------------------------------------------------------- Discover metadata and schedules merged into summaries

def _tags(asset: dict[str, Any] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for tag in (asset or {}).get("tags", []):
        key, _, value = tag.partition(":")
        out[key.strip()] = value.strip()
    return out


def _enrich(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Adds certification, tags, domain (from Discover, keyed `dashboard:<id>`) and the schedule count."""
    assets = {a["asset_id"]: a for a in discover_store.list_assets(("dashboard",))}
    counts: dict[str, int] = {}
    for j in schedule_jobs():
        counts[j["tags"]["dashboard_id"]] = counts.get(j["tags"]["dashboard_id"], 0) + 1
    out = []
    for d in items:
        asset = assets.get(f"dashboard:{d['id']}")
        tags = _tags(asset)
        deprecated = any(k.lower() == "deprecated" for k in tags)
        certification = "deprecated" if deprecated else ("certified" if asset and asset["certification"] else None)
        out.append({**d, "certification": certification, "tags": tags,
                    "domain": asset["domain"]["name"] if asset and asset["domain"] else None, "schedules": counts.get(d["id"], 0)})
    return out


# ---------------------------------------------------------------- queries

def _run(sql: str, params: dict[str, Any], *, catalog: str = "", schema: str = "", declared: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return _guard(lambda: dashboard_refresh.execute_dataset(sql, params, catalog=catalog, schema=schema, declared=declared))


def _my_level(p: Principal, dash_id: str, writer: bool) -> str:
    """The highest level the caller may use on the dashboard, for the buttons the pages offer (the server still decides). A read-only role never goes past CAN_VIEW."""
    if writer:
        for level in ("CAN_MANAGE", "CAN_EDIT"):
            if _can(p, dash_id, level):
                return level
    return "CAN_VIEW"


@router.get("", **paged("dashboards", ident=("id",)))
def list_dashboards(q: str = "", favorites: bool = False, published: bool = False, modified_since: int | None = None,
                    owner: str = "", certified: bool = False, deprecated: bool = False, popular: bool = False,
                    domain: str = "", sort: str = "updated_at", order: str = "desc", p: Principal = Depends(current_principal)):
    """Filters combine with AND. `domain` matches the Discover domain name. `popular` keeps the 10 most opened
    dashboards (opened at least once) the caller can see. Sorts: relevance (open count, then recency), name, created_at, updated_at, owner.
    Only dashboards the caller holds CAN_VIEW on are listed (see the workspace items visibility setting)."""
    writer = _can_write(p)
    with rbac.bulk():
        items = _guard(lambda: store.list_dashboards(
            q=q, favorites=favorites, published=published, modified_since=modified_since, owner=owner, popular=popular, sort=sort, order=order,
            keep=lambda dash_id: _can(p, dash_id, "CAN_VIEW"), user=p["username"]))
        levels = {d["id"]: _my_level(p, d["id"], writer) for d in items}
    items = [{**d, "my_level": levels[d["id"]]} for d in _enrich(items)]
    if certified:
        items = [d for d in items if d["certification"] == "certified"]
    if deprecated:
        items = [d for d in items if d["certification"] == "deprecated"]
    if domain.strip():
        items = [d for d in items if (d["domain"] or "").lower() == domain.strip().lower()]
    return {"dashboards": items}


@router.post("")
def create(req: Create, p: Principal = Depends(current_principal)):
    return _enrich([_guard(lambda: store.create(req.name, req.draft, owner=p["username"]))])[0]


@router.post("/query")
def query(req: AdHocQuery):
    return _run(req.sql, req.params, catalog=req.catalog, schema=req.schema_name, declared=req.dataset_params)


@router.get("/destinations", **paged("destinations", ident=("id",)))
def destinations():
    """Notification destinations that can be offered as schedule subscribers. Never carries URLs."""
    out = []
    for d in destinations_store.list_all(with_url=True):
        try:
            kind = notifier.describe(d["url"])["service"]
        except ValueError:
            kind = "Unknown"
        out.append({"id": d["id"], "name": d["name"], "kind": kind})
    return {"destinations": out}


@router.post("/import")
def import_dashboard(req: ImportIn, p: Principal = Depends(current_principal)):
    """Creates a dashboard from a Databricks `.lvdash.json` (or a Lakehouse export) in the caller's name. The answer carries `report`: `not_imported` (left out) and `adjusted`
    (kept, changed), each a list of {item, reason}. With `preview` nothing is created: {name, source, definition, report} lets the caller show the report first, or
    replace the draft of a dashboard with it."""
    def build() -> dict[str, Any]:
        read = dashboard_lvdash.read_file(req.content)
        definition = read["definition"]
        if req.catalog or req.schema_name:  # Databricks fills in a default catalog and schema when it creates a dashboard; a file never carries them
            definition = {**definition, "datasets": [{**d, "catalog": d.get("catalog") or req.catalog, "schema": d.get("schema") or req.schema_name} for d in definition["datasets"]]}
        name = (req.name or "").strip() or read["name"] or "Imported dashboard"
        if req.preview:
            return {"name": name, "source": read["source"], "definition": definition, "report": read["report"]}
        return {**_enrich([store.create(name, definition, owner=p["username"])])[0], "source": read["source"], "report": read["report"]}
    return _guard(build)


@router.get("/{dash_id}")
def get(dash_id: str, p: Principal = Depends(current_principal)):
    """Fetching a dashboard counts as opening it (feeds Recents and Popular). Principals who cannot edit it get the published
    definition in place of the draft, and `editable` says whether the draft is theirs to open."""
    _need(p, dash_id, "CAN_VIEW")
    full = _guard(lambda: store.get(dash_id, user=p["username"], open_=True))
    extra = _enrich([store.summary(dash_id, p["username"])])[0]
    editable = _can(p, dash_id, "CAN_EDIT") and _can_write(p)
    if not editable:
        full["draft"] = full["published_definition"] or store.empty_definition()
    return {**full, **{k: extra[k] for k in ("certification", "tags", "domain", "schedules")}, "editable": editable, "my_level": _my_level(p, dash_id, _can_write(p))}


@router.patch("/{dash_id}")
def update(dash_id: str, req: Update, p: Principal = Depends(current_principal)):
    _need(p, dash_id, "CAN_EDIT" if req.name is not None else "CAN_VIEW")
    return _enrich([_guard(lambda: store.update(dash_id, name=req.name, starred=req.starred, user=p["username"]))])[0]


@router.delete("/{dash_id}")
def delete(dash_id: str, p: Principal = Depends(current_principal)):
    """Moves the dashboard to the workspace Trash (Databricks: File actions > Move to trash). It stays there for 30 days, its schedules paused; restore it or delete it for good from
    the workspace Trash. One already in the Trash answers 404."""
    _need(p, dash_id, "CAN_MANAGE")
    out = _guard(lambda: dashboard_lifecycle.trash(dash_id, p["username"]))
    return {"trashed": True, "trashed_at": out["trashed_at"]}


@router.post("/{dash_id}/duplicate")
def duplicate(dash_id: str, p: Principal = Depends(current_principal)):
    """Anyone who can view a dashboard may clone it (Databricks: Clone dashboard needs CAN VIEW). Editors copy the draft; everyone else copies what they can see, the published version."""
    _need(p, dash_id, "CAN_VIEW")
    editable = _can(p, dash_id, "CAN_EDIT") and _can_write(p)
    return _enrich([_guard(lambda: store.duplicate(dash_id, owner=p["username"], version="draft" if editable else "published"))])[0]


@router.put("/{dash_id}/draft")
def save_draft(dash_id: str, req: Draft, p: Principal = Depends(current_principal)):
    _need(p, dash_id, "CAN_EDIT")
    return _guard(lambda: store.save_draft(dash_id, req.draft, req.base_rev))


@router.post("/{dash_id}/publish")
def publish(dash_id: str, req: Publish | None = None, p: Principal = Depends(current_principal)):
    req = req or Publish()
    _need(p, dash_id, "CAN_EDIT")
    out = _enrich([_guard(lambda: store.publish(dash_id, req.credentials, req.notify, p["id"], req.base_rev))])[0] | {"notify": req.notify}
    if req.notify:  # "Notify viewers": the recipients are the viewer list saved for this dashboard (see /api/notifications/dashboards)
        notify.emit("dashboard.published", {"title": f"Dashboard {out['name']} was published", "body": f"{out['owner']} published {out['name']}.",
                                            "url": f"/dashboards/{dash_id}/published", "dashboard_id": dash_id})
    return out


@router.delete("/{dash_id}/publish")
def unpublish(dash_id: str, p: Principal = Depends(current_principal)):
    _need(p, dash_id, "CAN_EDIT")
    return _enrich([_guard(lambda: store.unpublish(dash_id))])[0]


@router.get("/{dash_id}/export")
def export(dash_id: str, p: Principal = Depends(current_principal)):
    """The draft as a Databricks `.lvdash.json` (File actions > Export). What the file cannot carry is listed in the `X-Export-Notes` header (a JSON list of {item, reason})."""
    _need(p, dash_id, "CAN_EDIT")
    full = _guard(lambda: store.get(dash_id))
    out = _guard(lambda: dashboard_lvdash.write_file(full["draft"]))
    filename = re.sub(r"[^A-Za-z0-9._ -]+", "_", full["name"]).strip() or "dashboard"
    return JSONResponse(out["file"], headers={"Content-Disposition": f'attachment; filename="{filename}.lvdash.json"', "X-Export-Notes": json.dumps(out["notes"][:50])})


@router.post("/{dash_id}/datasets/{dataset_id}/run")
def run_dataset(dash_id: str, dataset_id: str, req: DatasetRun, p: Principal = Depends(current_principal)):
    """Published datasets run as the dashboard's credentials (the publisher, or the caller with individual data permission);
    the draft needs edit rights."""
    published = req.version == "published"
    _need(p, dash_id, "CAN_VIEW" if published else "CAN_EDIT")
    if not published and not _can_write(p):
        raise HTTPException(status_code=403, detail="Your role is read-only. Ask an admin for the Editor role to run the draft.")
    definition = _guard(lambda: store.definition(dash_id, req.version))
    ds = next((d for d in definition["datasets"] if d["id"] == dataset_id), None)
    if ds is None:
        raise HTTPException(status_code=404, detail="dataset not found")

    def execute() -> dict[str, Any]:
        with dashboard_refresh.published_credentials(dash_id) if published else nullcontext():
            return dashboard_refresh.execute_dataset(ds["sql"], req.params, catalog=ds.get("catalog", ""), schema=ds.get("schema", ""),
                                                     declared=ds.get("params"))
    return _guard(execute)


@router.post("/{dash_id}/insights")
async def insights(dash_id: str, req: InsightsIn, p: Principal = Depends(current_principal)):
    """Dashboard Insights: the configured AI model describes the notable findings (trends, outliers, comparisons) of a page or one chart of the published dashboard as cards.
    Needs CAN_VIEW. The datasets are run again here as the dashboard's credentials with the filter selections sent, so the client cannot put data in front of the model; the
    AI data rules apply to the rows, trend and outlier figures are computed on the server and the model only words them. 400 when no model is set up or there is nothing to
    analyze, 403 when the AI governance policy refuses, 502 when the model call fails. A reply the server cannot read gives no cards (and a note), not an error."""
    await run_in_threadpool(_need, p, dash_id, "CAN_VIEW")
    try:
        dashboard_insights.require_model()
    except ai_gateway.GatewayError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    gathered = await run_in_threadpool(lambda: _guard(lambda: dashboard_insights.collect(dash_id, req.page_id, req.widget_id, req.filters)))
    prompt = dashboard_insights.messages(gathered)
    details = {"page": req.page_id or None, "widget": req.widget_id or None, "charts": len(gathered.widgets), "dropped_columns": gathered.dropped_columns,
               "truncated_rows": gathered.truncated_rows}
    try:
        reply = await ai_gateway.chat(dashboard_insights.PURPOSE, prompt, temperature=0.2, max_tokens=1500, source=dashboard_insights.SOURCE, timeout=120)
    except ai_gateway.GovernanceBlocked as e:
        audit(p, "dashboard.insights", ACL_KIND, dash_id, gathered.dashboard, details, outcome="denied")
        raise HTTPException(status_code=403, detail=str(e)) from e
    except ai_gateway.GatewayError as e:
        audit(p, "dashboard.insights", ACL_KIND, dash_id, gathered.dashboard, details, outcome="failure")
        raise HTTPException(status_code=502, detail=str(e)) from e
    cards = dashboard_insights.parse_cards(reply["content"], {w["widget_id"] for w in gathered.widgets})
    notes = gathered.notes + ([] if cards else ["The model's answer could not be read as insight cards, or it found nothing that stands out."])
    audit(p, "dashboard.insights", ACL_KIND, dash_id, gathered.dashboard, {**details, "cards": len(cards), "model": reply["model"]})
    return {"cards": cards, "model": reply["model"], "notes": notes, "charts": len(gathered.widgets)}


MAX_FILTER_QUERY = 8000


def _filter_query(raw: str) -> dict[str, Any]:
    """The `filters` query value: a JSON object of filter selections keyed by filter widget id."""
    if not raw.strip():
        return {}
    try:
        values = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="filters must be a JSON object of selections keyed by filter id") from None
    if not isinstance(values, dict):
        raise HTTPException(status_code=400, detail="filters must be a JSON object of selections keyed by filter id")
    return values


def _reraise(e: BaseException) -> None:
    raise e


@router.get("/{dash_id}/pdf")
async def download_pdf(dash_id: str, page: list[str] = Query(default=[]), filters: str = Query(default="", max_length=MAX_FILTER_QUERY),
                       p: Principal = Depends(current_principal)):
    """A PDF snapshot of the published dashboard (Databricks: Download as PDF). Anyone who can view it may ask; the datasets run as the dashboard's credentials, so a
    viewer sees exactly what the page shows them. `page` (repeatable) picks pages by id, in that order; `filters` is a JSON object of filter selections (filters not named
    keep their saved default). A dataset that fails prints its error where its widgets are. Busy answers 503 with Retry-After; one that overruns its time answers 504."""
    workspace_settings.require_enabled(workspace_settings.RESULTS_DOWNLOAD)
    from app.dashboard_pdf import service  # lazy: matplotlib is only loaded by the first snapshot
    values = _filter_query(filters)

    def begin() -> Any:
        _need(p, dash_id, "CAN_VIEW")
        return _guard(lambda: service.start(dash_id, page_ids=page, filter_values=values))
    try:
        running = await run_in_threadpool(begin)
    except service.PdfBusy as e:
        raise HTTPException(status_code=503, detail=str(e), headers={"Retry-After": str(service.RETRY_AFTER_SECONDS)}) from e
    try:
        snapshot = await asyncio.wait_for(asyncio.wrap_future(running.future), timeout=service.RENDER_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        running.abandon()
        raise HTTPException(status_code=504, detail=f"The PDF snapshot took longer than {service.RENDER_TIMEOUT_SECONDS:g} seconds and was stopped. Narrow the dataset queries or try again.") from None
    except asyncio.CancelledError:
        running.abandon()  # the person closed the request: stop drawing pages nobody will read
        raise
    except (LookupError, FileExistsError, DataPolicyDenied, ValueError, EngineError) as e:
        _guard(lambda: _reraise(e))
        raise
    return Response(snapshot.pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{snapshot.filename}"', "Cache-Control": "no-store", "X-PDF-Pages": str(snapshot.pages)})


# ---------------------------------------------------------------- schedules (jobs with one `dashboard` task)

def _jobs_router() -> Any:
    from app.routers import jobs  # lazy: the jobs router is a much larger module that must not load at import time here
    return jobs


def _subscribed(subscribers: list[str], p: Principal) -> bool:
    me = p["username"].casefold()
    return any(s.casefold() == me for s in subscribers)


def _schedule(job: dict[str, Any], p: Principal, *, editor: bool) -> dict[str, Any]:
    """The schedule as `p` may see it: who is told is listed for editors only, everyone else learns whether they themselves are subscribed."""
    cfg = job["tasks"][0]["config"]
    sched = job["schedule"]
    runs = jobs_store.list_runs(job["id"], None, None, None, None, None, None, 1)
    last = runs[0] if runs else None
    return {"id": job["id"], "name": job["name"], "cron": sched["cron"], "timezone": sched["timezone"], "paused": sched["paused"],
            "next_run_at": job["next_run_at"], "subscribers": cfg["subscribers"] if editor else [], "subscribed": _subscribed(cfg["subscribers"], p),
            "subject": cfg["subject"], "use_filters": cfg["use_filters"], "filter_values": cfg["filter_values"],
            "attach_pdf": cfg.get("attach_pdf", True), "pdf_pages": cfg.get("pdf_pages", []),
            "last_run": {"id": last["id"], "status": last["status"], "start_time": last["start_time"], "end_time": last["end_time"],
                         "error": last["error"]} if last else None}


def _schedule_job(dash_id: str, schedule_id: int) -> dict[str, Any]:
    job = jobs_store.get_job(schedule_id)
    if job is None or job["tags"].get("kind") != SCHEDULE_KIND or job["tags"].get("dashboard_id") != dash_id:
        raise LookupError("schedule not found")
    return job


def _clean_schedule_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise ValueError("name is required")
    if len(name) > MAX_SCHEDULE_NAME:
        raise ValueError(f"name must be at most {MAX_SCHEDULE_NAME} characters")
    return name


@router.get("/{dash_id}/schedules", **paged("schedules", ident=("id",)))
def list_schedules(dash_id: str, p: Principal = Depends(current_principal)):
    """Viewers see when the dashboard refreshes and whether they are subscribed; who else is told (destination ids and email addresses) is for the people who manage it."""
    _need(p, dash_id, "CAN_VIEW")
    editor = _can(p, dash_id, "CAN_EDIT") and _can_write(p)
    return {"schedules": [_schedule(j, p, editor=editor) for j in sorted(schedule_jobs(dash_id), key=lambda j: j["id"])]}


def _job_data(dash_id: str, name: str, cron: str, timezone: str, paused: bool, config: dict[str, Any], job_id: int | None = None,
              current: dict[str, Any] | None = None) -> dict[str, Any]:
    """The jobs store payload for a schedule, validated and normalized by the jobs router (cron, timezone, next run)."""
    jobs = _jobs_router()
    body = jobs.JobIn(
        name=_clean_schedule_name(name), tasks=[jobs.TaskIn(task_key=SCHEDULE_TASK_KEY, type="dashboard", config=config)],
        schedule=jobs.ScheduleIn(cron=cron, timezone=timezone, paused=paused), tags={"dashboard_id": dash_id, "kind": SCHEDULE_KIND})
    try:
        return jobs._normalize(body, job_id, current)
    except HTTPException as e:
        raise ValueError(str(e.detail)) from e


@router.post("/{dash_id}/schedules")
def create_schedule(dash_id: str, req: ScheduleIn, p: Principal = Depends(current_principal)):
    _need(p, dash_id, "CAN_EDIT")
    def build() -> dict[str, Any]:
        with SCHEDULE_LOCK:
            store.summary(dash_id)
            if len(schedule_jobs(dash_id)) >= MAX_SCHEDULES:
                raise ValueError(f"A dashboard can have at most {MAX_SCHEDULES} schedules. Delete one to add another.")
            config = dashboard_refresh.validate_task_config({
                "dashboard_id": dash_id, "subscribers": req.subscribers, "subject": req.subject,
                "use_filters": req.use_filters, "filter_values": req.filter_values, "attach_pdf": req.attach_pdf, "pdf_pages": req.pdf_pages})
            return jobs_store.create_job({**_job_data(dash_id, req.name, req.cron, req.timezone, req.paused, config), "owner": p["username"]})
    return _schedule(_guard(build), p, editor=True)


@router.patch("/{dash_id}/schedules/{schedule_id}")
def update_schedule(dash_id: str, schedule_id: int, req: SchedulePatch, p: Principal = Depends(current_principal)):
    _need(p, dash_id, "CAN_EDIT")
    def build() -> dict[str, Any]:
        with SCHEDULE_LOCK:
            job = _schedule_job(dash_id, schedule_id)
            cfg, sched = job["tasks"][0]["config"], job["schedule"]
            config = dashboard_refresh.validate_task_config({
                "dashboard_id": dash_id,
                "subscribers": cfg["subscribers"] if req.subscribers is None else req.subscribers,
                "subject": cfg["subject"] if req.subject is None else req.subject,
                "use_filters": cfg["use_filters"] if req.use_filters is None else req.use_filters,
                "filter_values": cfg["filter_values"] if req.filter_values is None else req.filter_values,
                "attach_pdf": cfg.get("attach_pdf", True) if req.attach_pdf is None else req.attach_pdf,
                "pdf_pages": cfg.get("pdf_pages", []) if req.pdf_pages is None else req.pdf_pages})
            data = _job_data(dash_id, job["name"] if req.name is None else req.name, req.cron if req.cron is not None else sched["cron"],
                             req.timezone if req.timezone is not None else sched["timezone"],
                             sched["paused"] if req.paused is None else req.paused, config, schedule_id, job)
            updated = jobs_store.update_job(schedule_id, data)
            assert updated is not None
            return updated
    return _schedule(_guard(build), p, editor=True)


def _set_subscribed(dash_id: str, schedule_id: int, p: Principal, subscribed: bool) -> dict[str, Any]:
    """Adds or removes the caller's own email address on the schedule. Saying the same thing twice changes nothing."""
    with SCHEDULE_LOCK:
        job = _schedule_job(dash_id, schedule_id)
        cfg, sched = job["tasks"][0]["config"], job["schedule"]
        if _subscribed(cfg["subscribers"], p) == subscribed:
            return job
        if subscribed and "@" not in p["username"]:
            raise ValueError("Your account has no email address, so a snapshot cannot be sent to you.")
        me = p["username"].casefold()
        others = [s for s in cfg["subscribers"] if s.casefold() != me]
        config = dashboard_refresh.validate_task_config({**cfg, "dashboard_id": dash_id, "subscribers": [*others, p["username"]] if subscribed else others})
        data = _job_data(dash_id, job["name"], sched["cron"], sched["timezone"], sched["paused"], config, schedule_id, job)
        updated = jobs_store.update_job(schedule_id, data)
        assert updated is not None
        return updated


@router.put("/{dash_id}/schedules/{schedule_id}/subscription")
def subscribe(dash_id: str, schedule_id: int, p: Principal = Depends(current_principal)):
    """Subscribes the caller to a schedule: anyone who can view the dashboard may (Databricks: add yourself with CAN VIEW or higher)."""
    _need(p, dash_id, "CAN_VIEW")
    editor = _can(p, dash_id, "CAN_EDIT") and _can_write(p)
    return _schedule(_guard(lambda: _set_subscribed(dash_id, schedule_id, p, True)), p, editor=editor)


@router.delete("/{dash_id}/schedules/{schedule_id}/subscription")
def unsubscribe(dash_id: str, schedule_id: int, p: Principal = Depends(current_principal)):
    _need(p, dash_id, "CAN_VIEW")
    editor = _can(p, dash_id, "CAN_EDIT") and _can_write(p)
    return _schedule(_guard(lambda: _set_subscribed(dash_id, schedule_id, p, False)), p, editor=editor)


@router.delete("/{dash_id}/schedules/{schedule_id}")
def delete_schedule(dash_id: str, schedule_id: int, p: Principal = Depends(current_principal)):
    _need(p, dash_id, "CAN_EDIT")
    remove_schedule_job(_guard(lambda: _schedule_job(dash_id, schedule_id)))
    return {"deleted": True}


@router.post("/{dash_id}/schedules/{schedule_id}/run")
def run_schedule(dash_id: str, schedule_id: int, p: Principal = Depends(current_principal)):
    """Run now through the job scheduler. Returns the run (see /api/jobs/runs/{id})."""
    _need(p, dash_id, "CAN_EDIT")
    job = _guard(lambda: _schedule_job(dash_id, schedule_id))
    if jobs_store.count_active_runs(job["id"]) >= job["max_concurrent"]:
        raise HTTPException(status_code=409, detail="This schedule is already running")
    run_id = _jobs_router().launch_run(job, "manual", started_by=p["username"])  # runs as the person who clicked, like a manual job run
    return jobs_store.get_run(run_id)
