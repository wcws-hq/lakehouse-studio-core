# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Document Intelligence REST API (`/api/docintel`): projects, documents, parse / extract / classify / decide / process, versioned schemas, taxonomies and policies, review queues,
evaluations, batches, folder watchers, results and retention. The router only translates HTTP to `app.docintel.service`; permissions, access lists, audit and errors live there.

Errors have one shape everywhere: `{"detail": message, "code": stable_code, "details": {...}, "retryable": bool}` (see `app/docintel/errors.py`). Lists return
`{"items": [...], "total": n, "limit": n, "offset": n}`. The full contract is `app/docintel/README.md`.
"""
import csv
import io
import json
import re
import shutil
from contextlib import ExitStack, asynccontextmanager
from typing import Any, AsyncIterator, Callable, Literal
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from app import pagination as pg
from app import sse, workspace_settings
from app import workers as process_role
from app.docintel import blobs, observability, registry, service
from app.docintel.errors import DocIntelError, wrap
from app.docintel.models import (BatchIn, CalibrationRun, CalibrationState, ClassifyOptions, ConfigIn, ConfigRef, DocumentSource, EvalExample, EvalRunIn, EvalSetIn, EvalThresholds,
                                 ExtractOptions, ObjectName, ParseOptions, ProcessOptions, ProjectIn, ProjectSettings, QueueIn, ReviewActionIn, VersionIn)
from app.pagination_routes import bounded, paged
from app.routers import export
from app.routers.settings import require
from app.stores import docintel as store

read = require("docintel.read")
run = require("docintel.run")
manage = require("docintel.manage")
_MAX_JSON_UPLOAD_META = 20_000


class _Route(APIRoute):
    """Turns `DocIntelError` and store lookups into the documented error body, whatever the endpoint."""

    def get_route_handler(self) -> Callable[[Request], Any]:
        handler = super().get_route_handler()

        async def wrapped(request: Request) -> Response:
            try:
                return await handler(request)
            except DocIntelError as e:
                return _error(e)
            except store.NotFound as e:
                return _error(DocIntelError("not_found", str(e)))
            except store.Conflict as e:
                return _error(DocIntelError("version_conflict" if e.stale else "conflict", str(e)))

        return wrapped


def _error(e: DocIntelError) -> JSONResponse:
    headers = {"Retry-After": "30"} if e.status in (429, 503) and e.retryable else None
    return JSONResponse(e.body(), status_code=e.status, headers=headers)


@asynccontextmanager
async def _lifespan(_: Any) -> AsyncIterator[None]:
    from app.docintel import retention

    if process_role.is_primary():
        service.recover()
        retention.start_scheduler()
    yield
    if process_role.is_primary():
        from app.docintel.parse import workers

        workers.pool().shutdown()


router = APIRouter(prefix="/api/docintel", tags=["docintel"], route_class=_Route, lifespan=_lifespan)

_ERRORS = {"4XX": {"description": "Error body {detail, code, details, retryable}; codes are listed in app/docintel/errors.py"}}


def _page(items: list[Any], total: int, limit: int, offset: int) -> dict[str, Any]:
    return {"items": items, "total": total, "limit": limit, "offset": offset}


def _native(pager: pg.Pager, rows: list[Any], total: int, key_of: Callable[[Any], list[Any]]) -> dict[str, Any]:
    """A native page: `rows` were fetched with `limit pager.size + 1`; same body as `_page`, plus `next_page_token` while there is more."""
    page, token = pg.keyset_finish(pager, rows, key_of)
    return {**_page(page, total, pager.size, 0), **({pg.NEXT_TOKEN: token} if token else {})}


def _keyset(pager: pg.Pager, shape: tuple[type, ...]) -> list[Any] | None:
    """The sort key a page_token resumes after (None on the first page), checked against the key's types."""
    if pager.state is None:
        return None
    k = pager.state.get("k")
    if not isinstance(k, list) or len(k) != len(shape) or any(type(v) is not t for v, t in zip(k, shape)):
        raise pg.PageError("page_token is not valid for this request")
    return k


def _after_newest(pager: pg.Pager) -> tuple[str, list[Any]] | None:
    """The clause that resumes `order by created_at desc, id` after the token's (created_at, id)."""
    k = _keyset(pager, (str, str))
    return None if k is None else ("(created_at < ? or (created_at = ? and id > ?))", [k[0], k[0], k[1]])


def _created_key(r: Any) -> list[Any]:
    return [r.created_at, r.id]


def _disposition(filename: str) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f/\\:*?\"<>|]+", "_", filename).strip(" .") or "document"
    return f"attachment; filename=\"{re.sub(r'[^\x20-\x7e]', '_', cleaned)}\"; filename*=UTF-8''{quote(cleaned)}"


# ====================================================================== meta and statistics

@router.get("/meta", responses=_ERRORS)
def meta(p: dict = Depends(read)):
    """Registered engines, supported formats, effective limits, model availability and the external-model switch: what the UI needs to build its forms."""
    return service.meta()


@router.get("/stats", responses=_ERRORS)
def stats(project_id: str | None = None, days: int = Query(30, ge=1, le=365), p: dict = Depends(read)):
    """Counts, tokens, pages, cache hit rates, latency percentiles, error codes, daily series and the review backlog."""
    return service.stats(project_id, days)


# ====================================================================== projects

@router.get("/projects", responses=_ERRORS, **paged("items", ident=("id",)))
def list_projects(p: dict = Depends(read)):
    items = service.list_projects()
    return _page(items, len(items), len(items), 0)


@router.post("/projects", status_code=201, responses=_ERRORS)
def create_project(body: ProjectIn, p: dict = Depends(manage)):
    return service.create_project(body)


@router.get("/projects/{project_id}", responses=_ERRORS)
def get_project(project_id: str, p: dict = Depends(read)):
    return service.get_project(project_id)


class ProjectPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: ObjectName | None = None
    description: str | None = Field(None, max_length=1000)
    settings: ProjectSettings | None = None


@router.put("/projects/{project_id}", responses=_ERRORS)
def update_project(project_id: str, body: ProjectPatch, p: dict = Depends(manage)):
    return service.update_project(project_id, name=body.name, description=body.description, settings=body.settings)


@router.delete("/projects/{project_id}", responses=_ERRORS)
async def delete_project(project_id: str, confirm: str = Query(..., description="The project's exact name"), p: dict = Depends(manage)):
    """Deletes the project with its documents (files, parsed models, results), configurations, queues, evaluations and batches. Irreversible; the typed name confirms it."""
    return await service.delete_project(project_id, confirm)


# ====================================================================== documents

@router.get("/projects/{project_id}/documents", responses=_ERRORS, **paged("items", mode="native", default=50, maximum=499))
def list_documents(project_id: str, request: Request, q: str | None = None, status: str | None = None, language: str | None = None, label: str | None = None,
                   needs_review: bool | None = None, outcome: str | None = None, limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0), p: dict = Depends(read)):
    """Each item carries `latest`: the newest process run's label, confidences, outcome and review item. `needs_review` and `outcome` filter on it.
    `page_size` / `page_token` page newest first by (created_at, id): documents added while someone pages never shift a page."""
    pager = pg.from_request(request, default=50, maximum=499, exclusive=("offset",))
    if pager.active:
        items, total = service.list_documents(project_id, q=q, status=status, language=language, label=label, needs_review=needs_review, outcome=outcome, limit=pager.size + 1,
                                              after=_after_newest(pager))
        return _native(pager, items, total, _created_key)
    items, total = service.list_documents(project_id, q=q, status=status, language=language, label=label, needs_review=needs_review, outcome=outcome, limit=limit, offset=offset)
    return _page(items, total, limit, offset)


async def _store_upload(project_id: str, file: UploadFile, handler: Callable[..., Any]) -> Any:
    limit = service.upload_limit(project_id)
    name = file.filename or "document"
    with blobs.scratch("upload-") as tmp:
        dst = tmp / "upload.bin"
        size = 0
        with dst.open("wb") as out:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > limit:
                    raise DocIntelError("file_too_large", f"The file is larger than the limit of {limit // 1048576} MB", details={"limit": limit})
                out.write(chunk)
        return await handler(dst, name, size)


def _meta_form(metadata: str | None, labels: str | None) -> tuple[dict[str, Any], list[str]]:
    meta: dict[str, Any] = {}
    if metadata:
        if len(metadata) > _MAX_JSON_UPLOAD_META:
            raise DocIntelError("invalid_input", "metadata is too large")
        try:
            meta = json.loads(metadata)
        except ValueError as e:
            raise DocIntelError("invalid_input", "metadata must be a JSON object") from e
        if not isinstance(meta, dict):
            raise DocIntelError("invalid_input", "metadata must be a JSON object")
    return meta, [x.strip() for x in (labels or "").split(",") if x.strip()]


@router.post("/documents", status_code=201, responses=_ERRORS)
async def upload_document(project_id: str = Form(...), file: UploadFile = File(...), metadata: str | None = Form(None), labels: str | None = Form(None), p: dict = Depends(run)):
    """Stores a file as a project document (multipart). Uploading identical content again returns the existing document. Rejects unsupported types, encrypted PDFs, files above the
    size or page limit and decompression bombs before anything is stored."""
    meta, labs = _meta_form(metadata, labels)

    async def go(path: Any, name: str, size: int) -> Any:
        return await service.add_document(project_id, filename=name, path=path, metadata=meta, labels=labs)

    return await _store_upload(project_id, file, go)


class RegisterIn(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"project_id": "prj_0123456789ab", "source": {"kind": "volume", "path": "main.default.invoices/2026/03/inv-0142.pdf"}}]})
    project_id: str
    source: DocumentSource
    metadata: dict[str, Any] = Field(default_factory=dict)
    labels: list[str] = Field(default_factory=list)


@router.post("/documents/register", status_code=201, responses=_ERRORS)
async def register_document(body: RegisterIn, p: dict = Depends(run)):
    """Registers a document from a catalog volume path, a URL (fetched through the SSRF guard), base64 bytes or a workspace file."""
    return await service.register_document(body.project_id, body.source, metadata=body.metadata, labels=body.labels)


@router.get("/documents/{document_id}", responses=_ERRORS)
def get_document(document_id: str, p: dict = Depends(read)):
    return service.get_document(document_id)


@router.delete("/documents/{document_id}", responses=_ERRORS)
async def delete_document(document_id: str, p: dict = Depends(manage)):
    """Removes the document, its stored file (unless identical content is stored for another document), parse cache entries, runs and results-table rows."""
    return await service.delete_document(document_id)


@router.get("/documents/{document_id}/original", responses=_ERRORS)
def download_original(document_id: str, p: dict = Depends(read)):
    stack = ExitStack()  # the file is opened before the response starts, so a purged or missing original is a 404 and not a cut-off body
    try:
        path, rec = stack.enter_context(service.open_original(document_id))
        f = stack.enter_context(path.open("rb"))
    except BaseException:
        stack.close()
        raise

    def chunks():
        with stack:
            while chunk := f.read(1 << 20):
                yield chunk

    return StreamingResponse(chunks(), media_type="application/octet-stream", headers={"Content-Disposition": _disposition(rec.filename), "X-Content-Type-Options": "nosniff",
                                                                                      "Content-Length": str(rec.size)}, background=BackgroundTask(stack.close))


@router.get("/documents/{document_id}/pages/{page}/image", responses=_ERRORS)
def page_image(document_id: str, page: int, thumb: bool = False, p: dict = Depends(read)):
    """The upright page image (PNG) or a 240 px wide thumbnail (JPEG). Bounding boxes are 0..1 of exactly this image."""
    path = service.page_image_path(document_id, page, thumb)
    return FileResponse(path, media_type="image/jpeg" if thumb else "image/png", headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})


@router.get("/documents/{document_id}/parsed", responses=_ERRORS)
async def parsed(document_id: str, p: dict = Depends(read)):
    """The canonical `docintel.document/v1` model (parses the document first if it never was)."""
    return (await service.load_parsed(document_id)).model_dump(mode="json")


@router.get("/documents/{document_id}/markdown", responses=_ERRORS)
async def markdown(document_id: str, p: dict = Depends(read)):
    doc = await service.load_parsed(document_id)
    return PlainTextResponse(doc.markdown, media_type="text/markdown; charset=utf-8")


@router.get("/documents/{document_id}/text", responses=_ERRORS)
async def text(document_id: str, p: dict = Depends(read)):
    doc = await service.load_parsed(document_id)
    return PlainTextResponse(doc.text, media_type="text/plain; charset=utf-8")


@router.get("/documents/{document_id}/tables/{index}", responses=_ERRORS, **paged("rows"))
async def table(document_id: str, index: int, format: Literal["json", "csv"] = "json", header: bool = True, p: dict = Depends(read)):
    """Rows of the `index`-th table (reading order) as a list of dicts, or CSV."""
    if format == "csv":
        workspace_settings.require_enabled(workspace_settings.RESULTS_DOWNLOAD)
    rows = await service.table_rows(document_id, index, header)
    if format == "json":
        return {"index": index, "rows": rows}
    buf = io.StringIO()
    if rows:
        columns = list(rows[0])
        w = csv.writer(buf)
        w.writerow([export.text_of(c, True) for c in columns])
        w.writerows([export.text_of(row.get(c), True) for c in columns] for row in rows)
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": _disposition(f"table-{index}.csv")})


@router.get("/documents/{document_id}/pii", responses=_ERRORS)
async def document_pii(document_id: str, p: dict = Depends(read)):
    """Personal data found in the document's text (entity types, counts, pages). The values themselves are not returned."""
    from app.docintel import pii

    return await pii.scan_document_async(await service.load_parsed(document_id))


@router.get("/documents/{document_id}/runs", responses=_ERRORS, **paged("items", mode="native", default=50, maximum=499))
def document_runs(document_id: str, request: Request, limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0), p: dict = Depends(read)):
    pager = pg.from_request(request, default=50, maximum=499, exclusive=("offset",))
    rec = service.get_document(document_id)
    if not rec.project_id:
        return _page([], 0, pager.size if pager.active else limit, 0 if pager.active else offset)
    if pager.active:
        items, total = service.list_runs(rec.project_id, document_id=document_id, limit=pager.size + 1, after=_after_newest(pager))
        return _native(pager, items, total, _created_key)
    items, total = service.list_runs(rec.project_id, document_id=document_id, limit=limit, offset=offset)
    return _page(items, total, limit, offset)


class CorrectionsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str | None = None
    corrections: dict[str, Any] | None = None
    labels: list[str] | None = None
    taxonomy_id: str | None = None
    comment: str = Field("", max_length=2000)


@router.post("/documents/{document_id}/corrections", responses=_ERRORS)
async def document_corrections(document_id: str, body: CorrectionsIn, p: dict = Depends(run)):
    """Corrections made outside a review queue. Writes the same training, calibration and evaluation data as a review action."""
    return await service.record_corrections(document_id, run_id=body.run_id, corrections=body.corrections, labels=body.labels, taxonomy_id=body.taxonomy_id, comment=body.comment)


# ====================================================================== operations

class _DocRef(BaseModel):
    document_id: str | None = None
    project_id: str | None = None
    source: DocumentSource | None = None

    def ref(self) -> Any:
        if bool(self.document_id) == bool(self.source):
            raise DocIntelError("invalid_input", "Give either document_id or source (with project_id)")
        return self.document_id or self.source


class ParseIn(_DocRef):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"document_id": "doc_0123456789ab", "options": {"strategy": "auto"}, "include_document": False}]})
    options: ParseOptions | None = None
    include_document: bool = True


@router.post("/parse", responses=_ERRORS)
async def parse(body: ParseIn, p: dict = Depends(run)):
    """Parses a document to the canonical model (cached by content hash of file bytes, parser version and options). Set `options.reparse` to bypass the cache."""
    return await service.parse(body.ref(), body.options, project_id=body.project_id, include_document=body.include_document)


class ExtractIn(_DocRef):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"document_id": "doc_0123456789ab", "schema": "cfg_0123456789ab@1.0.0", "options": {"engine": "hybrid"}}]})
    schema_: Any = Field(alias="schema", description='A stored schema ("<id>" or "<id>@1.2.0"), a ConfigRef, or an inline ExtractionSchema body')
    options: ExtractOptions | None = None
    parse_options: ParseOptions | None = None
    reuse: bool = True


@router.post("/extract", responses=_ERRORS)
async def extract(body: ExtractIn, p: dict = Depends(run)):
    """Structured extraction: per field a value, a normalized value, a calibrated confidence, citations (page, bounding boxes, source quote) and a found, missing or ambiguous status."""
    return await service.extract(body.ref(), body.schema_, body.options, project_id=body.project_id, parse_options=body.parse_options, reuse=body.reuse)


class ClassifyIn(_DocRef):
    model_config = ConfigDict(extra="forbid")
    taxonomy: Any
    options: ClassifyOptions | None = None
    parse_options: ParseOptions | None = None
    reuse: bool = True


@router.post("/classify", responses=_ERRORS)
async def classify(body: ClassifyIn, p: dict = Depends(run)):
    return await service.classify(body.ref(), body.taxonomy, body.options, project_id=body.project_id, parse_options=body.parse_options, reuse=body.reuse)


class DecideIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policy: Any
    facts: dict[str, Any] | None = None
    run_id: str | None = None
    document_id: str | None = None
    project_id: str | None = None
    dry_run: bool = True


@router.post("/decide", responses=_ERRORS)
async def decide(body: DecideIn, p: dict = Depends(run)):
    """Applies a policy to facts (given, or taken from a run or a document's latest run). `dry_run` (default) only reports what would happen and why each rule fired."""
    return await service.decide(body.policy, facts=body.facts, run_id=body.run_id, document=body.document_id, dry_run=body.dry_run, project_id=body.project_id)


class ProcessIn(_DocRef):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"project_id": "prj_0123456789ab", "document_id": "doc_0123456789ab", "options": {"dry_run": False}}]})
    project_id: str
    options: ProcessOptions | None = None


@router.post("/process", responses={200: {"description": "Finished run (small documents)"}, 202: {"description": "Queued run: poll GET /runs/{id} or follow GET /runs/{id}/events"}, **_ERRORS})
async def process(body: ProcessIn, response: Response, p: dict = Depends(run)):
    """End to end: parse, classify, extract and decide with the project's defaults. Small documents answer 200 with the finished run; large ones, or `options.wait=false`, answer 202 with a queued run."""
    rec = await service.process(body.ref(), body.project_id, body.options)
    if rec.status in ("queued", "running"):
        response.status_code = 202
    return rec


@router.post("/ingest", status_code=202, responses=_ERRORS)
async def ingest(project_id: str = Form(...), file: UploadFile = File(...), metadata: str | None = Form(None), p: dict = Depends(run)):
    """Inbound endpoint for event-driven ingestion (a mail gateway, a scanner, a webhook): stores the file and starts `process` without waiting."""
    meta, _ = _meta_form(metadata, None)

    async def go(path: Any, name: str, size: int) -> Any:
        return await service.ingest(project_id, filename=name, data=path.read_bytes(), metadata=meta)

    return await _store_upload(project_id, file, go)


# ====================================================================== runs

@router.get("/runs", responses=_ERRORS, **paged("items", mode="native", default=50, maximum=499))
def list_runs(project_id: str, request: Request, document_id: str | None = None, kind: str | None = None, status: str | None = None, batch_id: str | None = None, since: str | None = None,
              limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0), p: dict = Depends(read)):
    pager = pg.from_request(request, default=50, maximum=499, exclusive=("offset",))
    if pager.active:  # newest first by (created_at, id): runs started while someone pages never shift a page
        items, total = service.list_runs(project_id, document_id=document_id, kind=kind, status=status, batch_id=batch_id, since=since, limit=pager.size + 1, after=_after_newest(pager))
        return _native(pager, items, total, _created_key)
    items, total = service.list_runs(project_id, document_id=document_id, kind=kind, status=status, batch_id=batch_id, since=since, limit=limit, offset=offset)
    return _page(items, total, limit, offset)


@router.get("/runs/{run_id}", responses=_ERRORS)
def get_run(run_id: str, p: dict = Depends(read)):
    return service.get_run(run_id)


@router.post("/runs/{run_id}/cancel", responses=_ERRORS)
def cancel_run(run_id: str, p: dict = Depends(run)):
    return service.cancel_run(run_id)


@router.get("/runs/{run_id}/events", responses={200: {"content": {"text/event-stream": {}}, "description": "Server-sent events: progress, ping, done"}, **_ERRORS})
async def run_events(run_id: str, request: Request, p: dict = Depends(read)):
    service.get_run(run_id)  # permission and existence before the stream starts

    async def gen() -> AsyncIterator[str]:
        async for ev in service.stream_run(run_id):
            if await request.is_disconnected():
                return
            yield f"event: {ev['event']}\ndata: {json.dumps(ev['data'], default=str)}\n\n"

    return StreamingResponse(sse.recorded("docintel-run", gen()), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ====================================================================== configurations: schemas, taxonomies, policies

class ConfigPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: ObjectName | None = None
    description: str | None = Field(None, max_length=1000)


class BodyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: dict[str, Any]


class RollbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str
    changelog: str = ""


def _register_config_routes(plural: str, kind: Literal["schema", "taxonomy", "policy"], label: str) -> None:
    base = f"/{plural}"

    def list_(request: Request, project_id: str | None = None, q: str | None = None, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0), p: dict = Depends(read)):
        pager = pg.from_request(request, default=100, maximum=500, exclusive=("offset",))
        if pager.active:  # the caller's access is checked per configuration after the SQL read, so gather every visible one (names are few), then cut the page
            items: list[Any] = []
            start = 0
            while True:
                chunk, total = service.list_configs(kind, project_id, q, 500, start)
                items += chunk
                start += 500
                if start >= total:
                    break
            page, token = pg.slice_list(pager, items, lambda c: f"id:{c.id}")
            return {**_page(page, len(items), pager.size, 0), **({pg.NEXT_TOKEN: token} if token else {})}
        items, total = service.list_configs(kind, project_id, q, limit, offset)
        return _page(items, total, limit, offset)

    def create(body: ConfigIn, p: dict = Depends(manage)):
        return service.create_config(kind, body)

    def validate(body: BodyIn, p: dict = Depends(read)):
        return {"body": service.validate_config_body(kind, body.body)}

    def get(config_id: str, p: dict = Depends(read)):
        return service.get_config(config_id, kind)

    def update(config_id: str, body: ConfigPatch, p: dict = Depends(manage)):
        return service.update_config(config_id, name=body.name, description=body.description, kind=kind)

    def delete(config_id: str, p: dict = Depends(manage)):
        return service.delete_config(config_id, kind)

    def versions(config_id: str, p: dict = Depends(read)):
        items = service.list_versions(config_id, kind)
        return _page(items, len(items), len(items), 0)

    def add_version(config_id: str, body: VersionIn, p: dict = Depends(manage)):
        return service.add_config_version(config_id, body, kind)

    def get_version(config_id: str, version: str, p: dict = Depends(read)):
        return service.get_version(config_id, version, kind)

    def rollback(config_id: str, body: RollbackIn, p: dict = Depends(manage)):
        return service.rollback_config(config_id, body.version, body.changelog, kind)

    def diff(config_id: str, from_: str = Query(..., alias="from"), to: str = Query(...), p: dict = Depends(read)):
        return service.diff_config(config_id, from_, to, kind)

    marks = {list_: paged("items", mode="native", default=100, maximum=500), versions: paged("items", ident=("version",))}  # only their GET routes
    for path, fn, methods, status in ((base, list_, ["GET"], 200), (base, create, ["POST"], 201), (f"{base}/validate", validate, ["POST"], 200),
                                      (f"{base}/{{config_id}}", get, ["GET"], 200), (f"{base}/{{config_id}}", update, ["PUT"], 200), (f"{base}/{{config_id}}", delete, ["DELETE"], 200),
                                      (f"{base}/{{config_id}}/versions", versions, ["GET"], 200), (f"{base}/{{config_id}}/versions", add_version, ["POST"], 201),
                                      (f"{base}/{{config_id}}/versions/{{version}}", get_version, ["GET"], 200), (f"{base}/{{config_id}}/rollback", rollback, ["POST"], 201),
                                      (f"{base}/{{config_id}}/diff", diff, ["GET"], 200)):
        router.add_api_route(path, fn, methods=methods, status_code=status, responses=_ERRORS, name=f"{fn.__name__}_{kind}", **(marks.get(fn, {}) if methods == ["GET"] else {}),
                             summary=f"{fn.__name__.replace('_', ' ').capitalize()} ({label})", operation_id=f"docintel_{fn.__name__}_{kind}_{'_'.join(m.lower() for m in methods)}")


for _plural, _kind, _label in (("schemas", "schema", "extraction schema"), ("taxonomies", "taxonomy", "taxonomy"), ("policies", "policy", "decision policy")):
    _register_config_routes(_plural, _kind, _label)


class SuggestIn(_DocRef):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    instructions: str = Field("", max_length=2000)


@router.post("/schemas/suggest", responses=_ERRORS)
async def suggest_schema(body: SuggestIn, p: dict = Depends(manage)):
    """Proposes an extraction schema from a sample document (a starting point to review and save). Needs a model; the text goes only to models the workspace allows."""
    return await service.suggest_schema(body.project_id, body.ref(), body.instructions)


@router.get("/schemas/{config_id}/json-schema", responses=_ERRORS)
def schema_json_schema(config_id: str, version: str | None = None, p: dict = Depends(read)):
    """The extraction schema rendered as standard JSON Schema (2020-12) of the normalized output."""
    from app.docintel import configs
    from app.docintel.extract import schema as extract_schema

    v = service.get_version(config_id, version, "schema")
    return extract_schema.to_json_schema(configs.parse_body("schema", v.body or {}))


@router.get("/schemas/{config_id}/calibration", response_model=CalibrationState, responses=_ERRORS)
def schema_calibration(config_id: str, p: dict = Depends(read)):
    """The fitted calibrators of a schema and the number of reviewed values each field has collected."""
    return service.calibration(config_id)


@router.post("/schemas/{config_id}/calibrate", response_model=CalibrationRun, responses=_ERRORS)
def schema_calibrate(config_id: str, p: dict = Depends(manage)):
    """Fits per-field confidence calibrators from the review feedback collected for this schema; fields without enough feedback are reported in `skipped`."""
    return service.calibrate_schema(config_id)


class SimulateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policy: Any
    samples: list[dict[str, Any] | str] = Field(min_length=1, max_length=200, description="Facts objects, or document ids whose latest results are used")
    project_id: str | None = None


@router.post("/policies/simulate", responses=_ERRORS)
async def simulate_policy(body: SimulateIn, p: dict = Depends(run)):
    """Dry run of a policy (stored version or an unsaved draft) over sample facts or documents; nothing is executed or recorded."""
    items = await service.simulate_policy(body.policy, body.samples, project_id=body.project_id)
    return _page(items, len(items), len(items), 0)


class ExpressionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expression: str = Field(max_length=2000)


@router.post("/expressions/check", responses=_ERRORS)
def check_expression(body: ExpressionIn, p: dict = Depends(read)):
    """Checks a decision expression: whether it parses, the variables and functions it uses, or the error with its position."""
    from app.docintel.decide import expr

    return expr.check(body.expression)


@router.get("/expressions/catalog", responses=_ERRORS)
def expression_catalog(p: dict = Depends(read)):
    """Everything the policy editor needs: variables, functions, constants, operators, action types with their parameters, and the placeholder syntax."""
    from app.docintel.decide import policy

    return policy.describe_variables()


class TrainIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    algorithm: Literal["auto", "logreg", "linear_svm"] = "auto"
    activate: bool = True


@router.post("/taxonomies/{config_id}/train", responses=_ERRORS)
async def train_classifier(config_id: str, body: TrainIn = Body(default_factory=TrainIn), p: dict = Depends(run)):
    """Trains the local classifier from reviewed labels (cross-validated, versioned; activated when not worse than the current model)."""
    return await service.train_classifier(config_id, body.algorithm, body.activate)


@router.get("/taxonomies/{config_id}/classifier", responses=_ERRORS)
def classifier(config_id: str, days: int = Query(30, ge=1, le=365), p: dict = Depends(read)):
    """Trained model versions with their metrics, label counts of the training data and the drift report."""
    return service.classifier_overview(config_id, days)


@router.post("/taxonomies/{config_id}/classifier/{model_id}/activate", responses=_ERRORS)
def activate_classifier(config_id: str, model_id: str, p: dict = Depends(manage)):
    return service.activate_classifier(config_id, model_id)


@router.get("/taxonomies/{config_id}/drift", responses=_ERRORS)
def taxonomy_drift(config_id: str, days: int = Query(30, ge=1, le=365), p: dict = Depends(read)):
    return service.drift(config_id, days)


@router.get("/taxonomies/{config_id}/training-examples", responses=_ERRORS, **paged("items", mode="native", default=50, maximum=499))
def training_examples(config_id: str, request: Request, q: str | None = None, label: str | None = None, limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
                      p: dict = Depends(read)):
    """Reviewed examples; `q` is a substring of the text, `label` an exact label path; `total` counts the filtered set."""
    pager = pg.from_request(request, default=50, maximum=499, exclusive=("offset",))
    if pager.active:  # oldest first by (created_at, id)
        after = pg.sql_after(["created_at", "id"], pager, desc=False)
        items, total = service.list_training_examples(config_id, pager.size + 1, 0, q, label, after if after[0] else None)
        return _native(pager, items, total, lambda r: [r["created_at"], r["id"]])
    items, total = service.list_training_examples(config_id, limit, offset, q, label)
    return _page(items, total, limit, offset)


class TrainingItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=20000)
    labels: list[str] = Field(min_length=1)


class TrainingImportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[TrainingItem] = Field(min_length=1, max_length=5000)


@router.post("/taxonomies/{config_id}/training-examples", responses=_ERRORS)
def import_training_examples(config_id: str, body: TrainingImportIn, p: dict = Depends(manage)):
    """Bulk import of already labeled texts as training data."""
    return service.import_training_examples(config_id, [i.model_dump() for i in body.items])


# ====================================================================== review queues and items

@router.get("/queues", responses=_ERRORS, **paged("items", ident=("id",)))
def list_queues(project_id: str, p: dict = Depends(read)):
    items = service.list_queues(project_id)
    return _page(items, len(items), len(items), 0)


@router.post("/queues", status_code=201, responses=_ERRORS)
def create_queue(body: QueueIn, p: dict = Depends(manage)):
    return service.create_queue(body)


@router.get("/queues/{queue_id}", responses=_ERRORS)
def get_queue(queue_id: str, p: dict = Depends(read)):
    return service.get_queue(queue_id)


class QueuePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: ObjectName | None = None
    description: str | None = Field(None, max_length=500)
    sla_hours: int | None = Field(None, ge=1, le=24 * 90)
    default_priority: Literal["low", "normal", "high", "urgent"] | None = None
    assignees: list[str] | None = None
    escalation_queue: str | None = None


@router.put("/queues/{queue_id}", responses=_ERRORS)
def update_queue(queue_id: str, body: QueuePatch, p: dict = Depends(manage)):
    return service.update_queue(queue_id, **body.model_dump(exclude_unset=True))


@router.delete("/queues/{queue_id}", responses=_ERRORS)
def delete_queue(queue_id: str, p: dict = Depends(manage)):
    return service.delete_queue(queue_id)


@router.get("/review/items", responses=_ERRORS, **paged("items", mode="native", default=50, maximum=499))
def list_review_items(project_id: str, request: Request, queue_id: str | None = None, status: str | None = None, assignee: str | None = None, document_id: str | None = None,
                      priority: str | None = None, mine: bool = False, overdue: bool | None = None, open_only: bool = False, limit: int = Query(50, ge=1, le=500),
                      offset: int = Query(0, ge=0), p: dict = Depends(read)):
    """Ordered by priority, due date, creation time and id. The queues the caller may not view are left out before the page is cut. With `page_size` / `page_token` the
    list is paged by that order (a keyset), so items created or closed while someone pages never repeat or skip a neighbour."""
    pager = pg.from_request(request, default=50, maximum=499, exclusive=("offset",))
    if pager.active:
        key = _keyset(pager, (int, str, str, str))
        items, total = service.list_review_items(project_id, queue_id=queue_id, status=status, assignee=assignee, document_id=document_id, priority=priority, mine=mine,
                                                 overdue=overdue, open_only=open_only, limit=pager.size + 1, after=store.review_after(key) if key else None)
        return _native(pager, items, total, lambda r: store.review_key({"priority": r.priority, "due_at": r.due_at, "created_at": r.created_at, "id": r.id}))
    items, total = service.list_review_items(project_id, queue_id=queue_id, status=status, assignee=assignee, document_id=document_id, priority=priority, mine=mine, overdue=overdue,
                                             open_only=open_only, limit=limit, offset=offset)
    return _page(items, total, limit, offset)


@router.get("/review/items/{item_id}", responses=_ERRORS)
def get_review_item(item_id: str, p: dict = Depends(read)):
    item, actions = service.get_review_item(item_id)
    document = service.get_document(item.document_id) if item.document_id else None
    run_rec = service.get_run(item.run_id) if item.run_id else None
    return {"item": item, "actions": actions, "document": document, "run": run_rec}


@router.post("/review/items/{item_id}/actions", responses=_ERRORS)
async def review_action(item_id: str, body: ReviewActionIn, p: dict = Depends(run)):
    """Accept, correct values or labels, reject, escalate, assign, comment or reopen. `expected_version` is the concurrency token: a stale one answers 409 `version_conflict`."""
    return await service.review_action(item_id, body)


class ClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)


@router.post("/review/items/{item_id}/claim", responses=_ERRORS)
async def claim_review_item(item_id: str, body: ClaimIn, p: dict = Depends(run)):
    """Assigns the item to the caller and moves it to `in_review`."""
    return await service.review_action(item_id, ReviewActionIn(action="assign", expected_version=body.expected_version, assignee=p["username"]))


# ====================================================================== evaluation

@router.get("/eval/sets", responses=_ERRORS, **paged("items", ident=("id",)))
def list_eval_sets(project_id: str, p: dict = Depends(read)):
    items = service.list_eval_sets(project_id)
    return _page(items, len(items), len(items), 0)


@router.post("/eval/sets", status_code=201, responses=_ERRORS)
def create_eval_set(body: EvalSetIn, p: dict = Depends(manage)):
    return service.create_eval_set(body)


@router.get("/eval/sets/{set_id}", responses=_ERRORS)
def get_eval_set(set_id: str, p: dict = Depends(read)):
    rec, examples = service.get_eval_set(set_id)
    return {"set": rec, "examples": examples}


class EvalSetPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: ObjectName | None = None
    description: str | None = None
    schema_ref: ConfigRef | None = None
    taxonomy_ref: ConfigRef | None = None
    thresholds: EvalThresholds | None = None


@router.put("/eval/sets/{set_id}", responses=_ERRORS)
def update_eval_set(set_id: str, body: EvalSetPatch, p: dict = Depends(manage)):
    return service.update_eval_set(set_id, name=body.name, description=body.description, schema_ref=body.schema_ref, taxonomy_ref=body.taxonomy_ref, thresholds=body.thresholds)


@router.delete("/eval/sets/{set_id}", responses=_ERRORS)
def delete_eval_set(set_id: str, p: dict = Depends(manage)):
    return service.delete_eval_set(set_id)


@router.post("/eval/sets/{set_id}/examples", responses=_ERRORS)
def add_eval_examples(set_id: str, examples: list[EvalExample] = Body(..., min_length=1, max_length=5000), p: dict = Depends(manage)):
    return service.add_eval_examples(set_id, examples)


@router.delete("/eval/sets/{set_id}/examples/{document_id}", responses=_ERRORS)
def remove_eval_example(set_id: str, document_id: str, p: dict = Depends(manage)):
    return service.remove_eval_example(set_id, document_id)


@router.post("/eval/sets/{set_id}/runs", status_code=202, responses=_ERRORS)
async def run_evaluation(set_id: str, body: EvalRunIn = Body(default_factory=EvalRunIn), p: dict = Depends(run)):
    """Starts an evaluation run in the background (metrics per field and label, calibration, citation precision, latency, tokens; logged to MLflow experiment `docintel/<project>`)."""
    return await service.run_evaluation(set_id, body)


@router.get("/eval/sets/{set_id}/runs", responses=_ERRORS, **paged("items", mode="native", default=50, maximum=499))
def list_eval_runs(set_id: str, request: Request, limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0), p: dict = Depends(read)):
    pager = pg.from_request(request, default=50, maximum=499, exclusive=("offset",))
    if pager.active:  # newest first by (created_at, id)
        items, total = service.list_eval_runs(set_id=set_id, limit=pager.size + 1, after=_after_newest(pager))
        return _native(pager, items, total, _created_key)
    items, total = service.list_eval_runs(set_id=set_id, limit=limit, offset=offset)
    return _page(items, total, limit, offset)


@router.get("/eval/compare", responses=_ERRORS)
def compare_eval_runs(a: str, b: str, p: dict = Depends(read)):
    """Metric deltas, per-field F1 changes, regressions and improvements between two runs of the same project."""
    return service.compare_eval_runs(a, b)


@router.get("/eval/runs/{run_id}", responses=_ERRORS)
def get_eval_run(run_id: str, p: dict = Depends(read)):
    return service.get_eval_run(run_id)


@router.post("/eval/runs/{run_id}/cancel", responses=_ERRORS)
def cancel_eval_run(run_id: str, p: dict = Depends(run)):
    return service.cancel_eval_run(run_id)


@router.get("/eval/runs/{run_id}/gate", responses={200: {"description": "{passed, checks}"}, 412: {"description": "A threshold was missed and `fail=true`"}, **_ERRORS})
def gate_eval_run(run_id: str, fail: bool = False, min_field_f1: float | None = None, min_field_accuracy: float | None = None, min_label_accuracy: float | None = None,
                  max_ece: float | None = None, min_citation_precision: float | None = None, max_p95_latency_ms: int | None = None, p: dict = Depends(read)):
    """CI gate: pass or fail of a finished run against the set's thresholds (the query parameters override them for this check). With `fail=true` a failure answers HTTP 412."""
    overrides = {k: v for k, v in (("min_field_f1", min_field_f1), ("min_field_accuracy", min_field_accuracy), ("min_label_accuracy", min_label_accuracy), ("max_ece", max_ece),
                                   ("min_citation_precision", min_citation_precision), ("max_p95_latency_ms", max_p95_latency_ms)) if v is not None}
    out = service.gate_eval_run(run_id, overrides or None)
    if fail and not out["passed"]:
        return JSONResponse(out, status_code=412)
    return out


# ====================================================================== batches and watchers

@router.get("/batches", responses=_ERRORS, **paged("items", mode="native", default=50, maximum=499))
def list_batches(project_id: str, request: Request, status: str | None = None, limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0), p: dict = Depends(read)):
    pager = pg.from_request(request, default=50, maximum=499, exclusive=("offset",))
    if pager.active:  # newest first by (created_at, id)
        items, total = service.list_batches(project_id, status, pager.size + 1, 0, _after_newest(pager))
        return _native(pager, items, total, _created_key)
    items, total = service.list_batches(project_id, status, limit, offset)
    return _page(items, total, limit, offset)


@router.post("/batches", status_code=202, responses=_ERRORS)
async def start_batch(body: BatchIn, p: dict = Depends(run)):
    """Processes every document of a volume folder, a table of paths, a list or a set of documents through the project, with progress, retries, throughput limits, cancel and resume."""
    return await service.start_batch(body)


@router.get("/batches/{batch_id}", responses=_ERRORS)
def get_batch(batch_id: str, p: dict = Depends(read)):
    return service.get_batch(batch_id)


@router.get("/batches/{batch_id}/items", responses=_ERRORS, **paged("items", mode="native", default=100, maximum=499))
def list_batch_items(batch_id: str, request: Request, status: str | None = None, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0), p: dict = Depends(read)):
    pager = pg.from_request(request, default=100, maximum=499, exclusive=("offset",))
    if pager.active:  # ascending item id
        key = _keyset(pager, (int,))
        items, total = service.list_batch_items(batch_id, status, pager.size + 1, 0, key[0] if key else None)
        return _native(pager, items, total, lambda r: [r.id])
    items, total = service.list_batch_items(batch_id, status, limit, offset)
    return _page(items, total, limit, offset)


def _batch_action(action: str, doc: str) -> None:
    def endpoint(batch_id: str, p: dict = Depends(run)):
        return service.batch_action(batch_id, action)

    router.add_api_route(f"/batches/{{batch_id}}/{action}", endpoint, methods=["POST"], responses=_ERRORS, name=f"{action}_batch", summary=doc,
                         operation_id=f"docintel_batch_{action}")


for _action, _doc in (("cancel", "Cancel a batch"), ("pause", "Pause a batch"), ("resume", "Resume a paused or interrupted batch"), ("retry", "Retry the failed items of a batch")):
    _batch_action(_action, _doc)


class WatcherIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(description="catalog.schema.volume/folder")
    pattern: str = "*"
    recursive: bool = True
    wait_seconds: int = Field(10, ge=1, le=3600)
    options: ProcessOptions = Field(default_factory=ProcessOptions)


@router.get("/projects/{project_id}/watchers", responses=_ERRORS, **paged("items", ident=("job_id",)))
def list_watchers(project_id: str, p: dict = Depends(read)):
    items = sorted(service.list_watchers(project_id), key=lambda w: (str(w.get("name") or "").lower(), w["job_id"]))  # the job store sorts by name only: ties get the job id
    return _page(items, len(items), len(items), 0)


@router.post("/projects/{project_id}/watchers", status_code=201, responses=_ERRORS)
def create_watcher(project_id: str, body: WatcherIn, p: dict = Depends(manage)):
    """Event-driven ingestion: new files that arrive in a volume folder are processed through the project (a job with a file-arrival trigger)."""
    return service.create_watcher(project_id, path=body.path, pattern=body.pattern, recursive=body.recursive, wait_seconds=body.wait_seconds, options=body.options)


@router.delete("/projects/{project_id}/watchers/{job_id}", responses=_ERRORS)
def delete_watcher(project_id: str, job_id: int, p: dict = Depends(manage)):
    return service.delete_watcher(project_id, job_id)


# ====================================================================== results and retention

@router.get("/projects/{project_id}/results", responses=_ERRORS, **paged("rows", mode="native", default=50, maximum=499))
async def project_results(project_id: str, request: Request, format: Literal["json", "csv"] = "json", limit: int = Query(50, ge=1, le=100000), offset: int = Query(0, ge=0),
                          p: dict = Depends(read)):
    """Rows of the project's results table (also a Delta table in the catalog), read through the governed engine as the caller. `page_size` / `page_token` page it
    newest first (500 rows per page at most; `limit` and `offset` are capped at 500 rows by the engine read)."""
    if format == "csv":
        workspace_settings.require_enabled(workspace_settings.RESULTS_DOWNLOAD)
    pager = pg.from_request(request, default=50, maximum=499, exclusive=("offset",))
    if pager.active:
        start = pg.offset_of(pager)
        out = await service.read_results(project_id, pager.size + 1, start)
        rows, token = pg.offset_finish(pager, out["rows"], start)
        out = {**out, "rows": rows, "limit": pager.size, "offset": start, **({pg.NEXT_TOKEN: token} if token else {})}
    else:
        out = await service.read_results(project_id, limit, offset)
    if format == "json":
        return out
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([export.text_of(c, True) for c in out["columns"]])
    w.writerows([export.text_of(v, True) for v in row] for row in out["rows"])
    headers = {"Content-Disposition": _disposition("results.csv"), **({pg.NEXT_HEADER: out[pg.NEXT_TOKEN]} if out.get(pg.NEXT_TOKEN) else {})}
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8", headers=headers)


@router.get("/retention", responses=_ERRORS, **bounded("documents is a sample capped at PREVIEW_DOCUMENTS (200) in retention.preview; documents_total carries the count"))
def retention_preview(project_id: str | None = None, older_than_days: int | None = Query(None, ge=0, le=36500), p: dict = Depends(manage)):
    """What a purge would remove, with the confirmation text it requires."""
    return service.retention_preview(project_id, older_than_days)


class PurgeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str | None = None
    document_ids: list[str] | None = None
    older_than_days: int | None = Field(None, ge=0, le=36500)
    include_results: bool = True
    confirm: str


@router.post("/retention/purge", responses=_ERRORS)
async def retention_purge(body: PurgeIn, p: dict = Depends(manage)):
    """Purges documents, parsed models and results (tombstones keep name, hash and size for the audit trail). `confirm` must equal the text `GET /retention` returned."""
    return await service.retention_purge(project_id=body.project_id, document_ids=body.document_ids, older_than_days=body.older_than_days, include_results=body.include_results, confirm=body.confirm)
