# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Data ingestion: saved dlt pipelines (file upload, database, REST API, cloud storage, watched folder), schedules and runs."""
import functools
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from app.auth import rbac
from app.engines import EngineError, engine_names, get_engine
from app.ingest import capabilities, database, files, models, paths, runner, scheduler, sink, sources
from app.ingest.errors import Conflict, IngestError, NotFound
from app.ingest.sink import DIALECTS
from app.ops import quotas
from app.pagination_routes import paged
from app.routers.ml_permissions import require_visible
from app.routers.settings import audit, current_principal, require
from app.stores import ingest as store

router = APIRouter(prefix="/api/ingestion", tags=["ingestion"])

# Ingestion pipelines are workspace configuration that connects to outside systems with stored credentials and writes tables: changing, running or testing one needs the
# permission to change the catalog (an Analyst, who only runs SQL, cannot).
_load = require("catalog.write")
KIND = store.OBJECT_KIND  # `ingestion-pipeline`: who may see, run and manage one pipeline is its access list (CAN_VIEW, CAN_RUN, CAN_MANAGE) and its creator, decided by `rbac`

scheduler.start()

UPLOAD_TTL_SECONDS = 24 * 3600
MAX_UPLOAD_BYTES = 2 * 1024**3
MAX_UPLOAD_FILES = 10


def _guard(fn):
    """Map ingestion errors to HTTP statuses."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except NotFound as e:
            raise HTTPException(status_code=404, detail=str(e))
        except Conflict as e:
            raise HTTPException(status_code=409, detail=str(e))
        except IngestError as e:
            raise HTTPException(status_code=400, detail=str(e))
    return wrapper


def _check_engine(target: dict[str, Any]) -> None:
    if target["engine"] not in DIALECTS or target["engine"] not in engine_names():
        raise IngestError(f"'{target['engine']}' cannot be a target. Choose one of: {', '.join(sorted(DIALECTS))}.")


def _check_upload_keys(source: dict[str, Any], target: dict[str, Any]) -> None:
    """A merge key must be one of the columns the upload keeps, or every run would fail."""
    if target["mode"] != "merge":
        return
    kept = [c["name"] for c in source["columns"] if c["include"]]
    missing = [k for k in target["keys"] if k not in kept]
    if missing:
        raise IngestError(f"Merge key '{missing[0]}' is not one of the loaded columns: {', '.join(kept)}.")


def _check_source(kind: str, source: dict[str, Any], target: dict[str, Any]) -> None:
    """Problems a saved pipeline would otherwise only report on its first run."""
    if kind == "upload":
        if target["mode"] == "create":
            raise IngestError("Create is only for the first load. Choose replace, append or merge.")
        _check_upload_keys(source, target)
    elif kind in ("folder", "cloud"):
        sources.bucket_url(kind, source)
    elif kind == "database":
        if not source["tables"]:
            raise IngestError("Pick at least one table to ingest")
        if target["mode"] == "merge":
            keyless = [t["name"] for t in source["tables"] if not t["primary_key"]]
            if keyless:
                raise IngestError(f"Merge needs key columns for every table. Set them for: {', '.join(keyless)}.")


def _public(p: dict[str, Any]) -> dict[str, Any]:
    source, secrets = models.mask_secrets(p["kind"], p["source"])
    return {**p, "source": source, "secrets_set": secrets, "running_run_id": runner.running_run_id(p["id"])}


def _may_read_output(who: dict[str, Any]) -> bool:
    """A run's log and error text hold file and table names and, for a failed load, values from the rows: they are read by the people who may change pipelines (the permission
    every other action on a pipeline needs), not by everyone who can list them."""
    return rbac.has_permission(who["id"], "catalog.write")


def _without_output(run: dict[str, Any]) -> dict[str, Any]:
    return {**run, "log": "", "error": None, "attempts": [{**a, "error": None} for a in run["attempts"]]}


def _pipeline_or_404(pipeline_id: int, who: dict[str, Any], needed: str) -> dict[str, Any]:
    """The pipeline. 404 when it does not exist or `who` cannot even see it (the same answer, so an id cannot be probed); 403 naming what is missing when they can see it but
    lack `needed`. Changing, running and testing a pipeline also need the `catalog.write` permission (`_load`): this is the second check, on the object."""
    p = store.get_pipeline(pipeline_id)
    require_visible(who, KIND, str(pipeline_id), needed, f"Pipeline {pipeline_id} does not exist")
    return p


def _levels(who: dict[str, Any], ids: list[int]) -> tuple[set[str], set[str]]:
    """Which of the pipelines (ids) `who` can run and which they can manage, as object ids: the person must also hold `catalog.write`, the permission every one of those
    actions needs, so the page offers only what a request would be allowed to do."""
    if not rbac.has_permission(who["id"], "catalog.write"):
        return set(), set()
    keys = [str(i) for i in ids]
    return rbac.visible(who["id"], KIND, keys, "CAN_RUN"), rbac.visible(who["id"], KIND, keys, "CAN_MANAGE")


def _with_access(view: dict[str, Any], who: dict[str, Any]) -> dict[str, Any]:
    can_run, can_manage = _levels(who, [view["id"]])
    return {**view, "can_run": str(view["id"]) in can_run, "can_manage": str(view["id"]) in can_manage}


# ---------- capabilities ----------

@router.get("/capabilities")
@_guard
def get_capabilities():
    return capabilities.all_capabilities()


def _table_state(engine: str, schema: str, table: str) -> dict[str, Any]:
    """Whether the target schema and table exist on the engine, and the table's columns if it does."""
    try:
        eng = get_engine(engine)
        if schema not in {s["schema"] for s in eng.schemas()}:
            return {"schema_exists": False, "table_exists": False, "columns": []}
        if table not in {t["name"] for t in eng.tables(schema)}:
            return {"schema_exists": True, "table_exists": False, "columns": []}
        return {"schema_exists": True, "table_exists": True, "columns": eng.columns(schema, table)}
    except EngineError as e:
        raise IngestError(f"Could not read the target: {e}") from e


@router.get("/targets/check")
@_guard
def check_target(engine: str, schema: str, table: str):
    """Validates a target name the way a saved pipeline will and reports whether it exists, so the form can warn before loading."""
    try:
        models.check_ident(schema, "Schema")
        models.check_ident(table, "Table")
    except ValueError as e:
        return {"valid": False, "message": str(e), "schema_exists": False, "table_exists": False, "columns": []}
    if engine not in DIALECTS or engine not in engine_names():
        raise IngestError(f"'{engine}' cannot be a target. Choose one of: {', '.join(sorted(DIALECTS))}.")
    return {"valid": True, "message": None, **_table_state(engine, schema, models.normalize_name(table))}


# ---------- pipelines ----------

def _summary(p: dict[str, Any], last: dict[str, Any] | None, can_run: bool, can_manage: bool) -> dict[str, Any]:
    t = p["target"]
    return {"id": p["id"], "name": p["name"], "kind": p["kind"], "mode": t["mode"], "engine": t["engine"], "schema_name": t["schema_name"],
            "table": t["table"] or (t["prefix"] + "*" if t["prefix"] else None), "schedule": p["schedule"], "next_run_at": p["next_run_at"],
            "created_by": rbac.owner_of(KIND, str(p["id"])), "run_as": p["run_as"],
            "created_at": p["created_at"], "running": runner.running_run_id(p["id"]) is not None, "can_run": can_run, "can_manage": can_manage,
            "last_run": None if last is None else {k: last[k] for k in ("id", "status", "started_at", "finished_at", "duration_ms", "rows_loaded", "error", "trigger")}}


@router.get("/pipelines", **paged("items", ident=("id",)))
@_guard
def list_pipelines(who: dict[str, Any] = Depends(current_principal)):
    """The pipelines the caller may see (CAN_VIEW or more: their own, shared with them, and all of them for an administrator), with what they may do with each."""
    rows = sorted(store.list_pipelines(), key=lambda p: (p["name"].lower(), p["id"]))
    with rbac.bulk_ml():  # share one creator and access-list index across visibility, levels and summaries
        seen = rbac.visible(who["id"], KIND, [str(p["id"]) for p in rows])
        rows = [p for p in rows if str(p["id"]) in seen]
        can_run, can_manage = _levels(who, [p["id"] for p in rows])
        last = store.last_runs()
        if not _may_read_output(who):
            last = {pid: _without_output(r) for pid, r in last.items()}
        return {"items": [_summary(p, last.get(p["id"]), str(p["id"]) in can_run, str(p["id"]) in can_manage) for p in rows]}


class PipelineBody(BaseModel):
    name: str
    kind: models.Kind | None = None
    source: dict[str, Any]
    target: dict[str, Any]
    schedule: dict[str, Any] | None = None
    retry: dict[str, Any] | None = None  # omitted: the default policy on create, the current one on update
    notify_on_retry: bool | None = None


def _clean_name(name: str) -> str:
    n = name.strip()
    if not n or len(n) > 80:
        raise IngestError("Pipeline name must be 1 to 80 characters")
    return n


def _require_access(kind: str, source: dict[str, Any], target: dict[str, Any]) -> None:
    """Saving a pipeline needs what each of its runs will: the privileges on its target tables, held by the person saving it, who is the identity its scheduled runs act as."""
    sink.require_access(target["engine"], target["schema_name"], dict.fromkeys(models.target_tables(kind, source, target)), target["mode"])


@router.post("/pipelines", status_code=201, dependencies=[Depends(_load)])
@_guard
def create_pipeline(body: PipelineBody, who: dict[str, Any] = Depends(current_principal)):
    if body.kind is None or body.kind == "upload":
        raise IngestError("Uploads are created from an uploaded file. Use the Upload files page.")
    source = models.parse_source(body.kind, body.source)
    target = models.parse_target(body.target, body.kind)
    _check_engine(target)
    _check_source(body.kind, source, target)
    _require_access(body.kind, source, target)
    schedule = models.parse_schedule(body.schedule)
    p = store.create_pipeline(_clean_name(body.name), body.kind, source, target, schedule, scheduler.next_fire(schedule, store.now_ms()),
                              models.parse_retry(body.retry), bool(body.notify_on_retry), run_as=who["username"], created_by=who["username"])
    audit(who, "ingestion.create", "pipeline", str(p["id"]), p["name"], {"kind": p["kind"]})
    return _with_access(_public(p), who)


@router.get("/pipelines/{pipeline_id}")
@_guard
def get_pipeline(pipeline_id: int, who: dict[str, Any] = Depends(current_principal)):
    pipeline = _with_access(_public(_pipeline_or_404(pipeline_id, who, "CAN_VIEW")), who)
    runs = store.list_runs(pipeline_id)
    return {**pipeline, "runs": runs if _may_read_output(who) else [_without_output(r) for r in runs]}


@router.put("/pipelines/{pipeline_id}", dependencies=[Depends(_load)])
@_guard
def update_pipeline(pipeline_id: int, body: PipelineBody, who: dict[str, Any] = Depends(current_principal)):
    cur = _pipeline_or_404(pipeline_id, who, "CAN_MANAGE")
    kind = cur["kind"]
    incoming = models.keep_secrets(kind, body.source, cur["source"])
    if kind == "upload":
        incoming = {**cur["source"], **{k: v for k, v in incoming.items() if k in ("columns", "delimiter", "header", "sheet")}}
    source = models.parse_source(kind, incoming)
    target = models.parse_target(body.target, kind)
    _check_engine(target)
    _check_source(kind, source, target)
    _require_access(kind, source, target)
    schedule = models.parse_schedule(body.schedule)
    p = store.update_pipeline(pipeline_id, _clean_name(body.name), source, target, schedule, scheduler.next_fire(schedule, store.now_ms()),
                              models.parse_retry(body.retry) if body.retry is not None else cur["retry"],
                              cur["notify_on_retry"] if body.notify_on_retry is None else body.notify_on_retry, run_as=who["username"])
    audit(who, "ingestion.update", "pipeline", str(pipeline_id), p["name"])
    return _with_access(_public(p), who)


@router.delete("/pipelines/{pipeline_id}", dependencies=[Depends(_load)])
@_guard
def delete_pipeline(pipeline_id: int, who: dict[str, Any] = Depends(current_principal)):
    p = _pipeline_or_404(pipeline_id, who, "CAN_MANAGE")
    if runner.running_run_id(pipeline_id) is not None:
        raise Conflict("This pipeline is running. Delete it when the run finishes.")
    if p["kind"] == "database":
        try:
            database.discard(p)  # the hidden tables and markers it left in the target; an unreachable target does not keep the pipeline from being deleted
        except IngestError:
            pass
    store.delete_pipeline(pipeline_id)
    shutil.rmtree(paths.pipeline_dir(pipeline_id), ignore_errors=True)
    audit(who, "ingestion.delete", "pipeline", str(pipeline_id), p["name"])
    return {"ok": True}


class RunBody(BaseModel):
    full_reload: bool = False  # database pipelines: start a new pass and rebuild every table from the source instead of reading only what is new


@router.post("/pipelines/{pipeline_id}/run", status_code=202, dependencies=[Depends(_load)])
@_guard
def run_pipeline(pipeline_id: int, body: RunBody | None = None, who: dict[str, Any] = Depends(current_principal)):
    p = _pipeline_or_404(pipeline_id, who, "CAN_RUN")
    full = bool(body and body.full_reload)
    run = runner.start(pipeline_id, "manual", database.Options(full_reload=full))
    if full:
        audit(who, "ingestion.full_reload", "pipeline", str(pipeline_id), p["name"], {"run_id": run["id"]})
    return run


@router.post("/pipelines/{pipeline_id}/retry-failed", status_code=202, dependencies=[Depends(_load)])
@_guard
def retry_failed_tables(pipeline_id: int, who: dict[str, Any] = Depends(current_principal)):
    """Run again only the tables of a database pipeline that failed in its current pass. What finished is not read again."""
    p = _pipeline_or_404(pipeline_id, who, "CAN_RUN")
    run = runner.start(pipeline_id, "manual", database.Options(retry_failed=True))
    audit(who, "ingestion.retry_failed", "pipeline", str(pipeline_id), p["name"], {"run_id": run["id"]})
    return run


TABLE_PAGE = 100
TABLE_PAGE_MAX = 500


@router.get("/pipelines/{pipeline_id}/tables", **paged("items", mode="offset", default=TABLE_PAGE, maximum=TABLE_PAGE_MAX - 1))
@_guard
def pipeline_tables(pipeline_id: int, status: str | None = None, limit: int = TABLE_PAGE, offset: int = 0, who: dict[str, Any] = Depends(current_principal)):
    """What the current pass over a database pipeline has done for each table (mode, status, rows, last cursor, attempts, first line of the error, duration), a page of them,
    optionally only those with one status, with the pass's counts, rows per second and concurrency. The error text is shown to people who may read run output."""
    _pipeline_or_404(pipeline_id, who, "CAN_VIEW")
    if status is not None and status not in store.TASK_STATUSES:
        raise IngestError(f"status must be one of: {', '.join(store.TASK_STATUSES)}")
    if limit < 1 or offset < 0:
        raise IngestError("limit must be at least 1 and offset cannot be negative")
    items, total = store.list_tasks(pipeline_id, status, min(limit, TABLE_PAGE_MAX), offset)
    if not _may_read_output(who):
        items = [{**t, "error": None} for t in items]
    return {"items": items, "total": total, "summary": store.task_state(pipeline_id)}


@router.post("/pipelines/{pipeline_id}/cancel", dependencies=[Depends(_load)])
@_guard
def cancel_run(pipeline_id: int, who: dict[str, Any] = Depends(current_principal)):
    """Stop a run that waits for a retry at once. An attempt in progress finishes, and no other follows it."""
    p = _pipeline_or_404(pipeline_id, who, "CAN_RUN")
    if not runner.cancel(pipeline_id):
        raise Conflict("This pipeline is not running")
    audit(who, "ingestion.cancel", "pipeline", str(pipeline_id), p["name"])
    return {"ok": True}


class ScheduleToggle(BaseModel):
    enabled: bool


@router.patch("/pipelines/{pipeline_id}/schedule", dependencies=[Depends(_load)])
@_guard
def set_schedule_enabled(pipeline_id: int, body: ScheduleToggle, who: dict[str, Any] = Depends(current_principal)):
    """Pause or resume a pipeline's schedule without touching anything else."""
    p = _pipeline_or_404(pipeline_id, who, "CAN_MANAGE")
    if p["schedule"] is None:
        raise IngestError("This pipeline has no schedule. Edit it to add one.")
    schedule = models.parse_schedule({**p["schedule"], "enabled": body.enabled})
    updated = store.update_pipeline(pipeline_id, p["name"], p["source"], p["target"], schedule, scheduler.next_fire(schedule, store.now_ms()),
                                    p["retry"], p["notify_on_retry"], run_as=p["run_as"])
    audit(who, "ingestion.schedule", "pipeline", str(pipeline_id), p["name"], {"enabled": body.enabled})
    return _with_access(_public(updated), who)


@router.get("/runs/{run_id}")
@_guard
def get_run(run_id: int, who: dict[str, Any] = Depends(current_principal)):
    run = store.get_run(run_id)
    require_visible(who, KIND, str(run["pipeline_id"]), "CAN_VIEW", f"Run {run_id} does not exist")
    return run if _may_read_output(who) else _without_output(run)


# ---------- connection tests and previews ----------

class TestBody(BaseModel):
    source: dict[str, Any]
    pipeline_id: int | None = None  # when editing, blank secrets fall back to the stored ones


def _source_for_test(kind: str, body: TestBody, who: dict[str, Any]) -> dict[str, Any]:
    raw = body.source
    if body.pipeline_id is not None:
        cur = _pipeline_or_404(body.pipeline_id, who, "CAN_MANAGE")  # the stored secrets are used: only the people who may edit the pipeline may test with them
        if cur["kind"] != kind:
            raise IngestError("That pipeline is not a " + kind + " pipeline")
        raw = models.keep_secrets(kind, raw, cur["source"])
    return models.parse_source(kind, raw)


@router.post("/database/tables", dependencies=[Depends(_load)])
@_guard
def database_tables(body: TestBody, who: dict[str, Any] = Depends(current_principal)):
    return {"tables": sources.list_db_tables(_source_for_test("database", body, who))}


@router.post("/rest/test", dependencies=[Depends(_load)])
@_guard
def rest_test(body: TestBody, who: dict[str, Any] = Depends(current_principal)):
    return sources.rest_first_page(_source_for_test("rest", body, who))


class FilesTestBody(TestBody):
    kind: models.Kind


@router.post("/files/preview", dependencies=[Depends(_load)])
@_guard
def files_preview(body: FilesTestBody, who: dict[str, Any] = Depends(current_principal)):
    if body.kind not in ("cloud", "folder"):
        raise IngestError("kind must be cloud or folder")
    return sources.preview_files(body.kind, _source_for_test(body.kind, body, who))


# ---------- uploads ----------

def _sweep_uploads() -> None:
    if not paths.UPLOADS.is_dir():
        return
    cutoff = time.time() - UPLOAD_TTL_SECONDS
    for d in paths.UPLOADS.iterdir():
        if d.is_dir() and d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)


def _upload_dir(token: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise NotFound("Upload not found")
    d = paths.UPLOADS / token
    if not d.is_dir():
        raise NotFound("This upload expired. Choose the file again.")
    return d


def _upload_files(token: str) -> list[Path]:
    found = sorted(f for f in _upload_dir(token).iterdir() if f.is_file())
    if not found:
        raise NotFound("This upload expired. Choose the files again.")
    return found


def _original_name(stored: Path) -> str:
    return stored.name.split("_", 1)[1]


def _proposed_columns(inferred: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[str, int] = {}
    out = []
    for c in inferred:
        base = models.normalize_name(c["source"])
        seen[base] = seen.get(base, 0) + 1
        name = base if seen[base] == 1 else f"{base}_{seen[base]}"
        out.append({"source": c["source"], "name": name, "type": "JSON" if c["nested"] else c["type"], "inferred_type": c["type"], "include": True})
    return out


def _inspect_upload(paths_: list[Path], fmt: str, delimiter: str | None, header: bool, sheet: str | None) -> dict[str, Any]:
    """Schema and sample from the first file. Files uploaded together must have the same columns so they load into one table."""
    info = files.inspect(str(paths_[0]), fmt, delimiter, header, sheet)
    names = [c["source"] for c in info["columns"]]
    rows = info["row_count"]
    for other in paths_[1:]:
        more = files.inspect(str(other), fmt, delimiter, header, sheet, sample=1)
        theirs = [c["source"] for c in more["columns"]]
        if theirs != names:
            missing = [n for n in names if n not in theirs]
            extra = [n for n in theirs if n not in names]
            detail = (f" Missing: {', '.join(missing)}." if missing else "") + (f" Not in the first file: {', '.join(extra)}." if extra else "")
            raise IngestError(f"'{_original_name(other)}' does not have the same columns as '{_original_name(paths_[0])}'.{detail} "
                              "Files uploaded together load into one table, so their columns must match.")
        rows += more["row_count"]
    if rows == 0:  # a load of no rows creates no table, so the run would succeed and leave nothing to query
        raise IngestError("The file has no rows to load." if len(paths_) == 1 else "The files have no rows to load.")
    return {"format": fmt, "options": {"delimiter": delimiter, "header": header, "sheet": sheet},
            "columns": _proposed_columns(info["columns"]), "sample": info["sample"], "row_count": rows}


def _upload_response(token: str, paths_: list[Path], info: dict[str, Any]) -> dict[str, Any]:
    listing = [{"name": _original_name(f), "size": f.stat().st_size} for f in paths_]
    return {"token": token, "files": listing, "size": sum(f["size"] for f in listing), **info}


@router.post("/uploads", status_code=201, dependencies=[Depends(_load)])
@_guard
def upload_files(files_in: list[UploadFile] = File(..., alias="files")):
    _sweep_uploads()
    quotas.check_storage(sum(f.size or 0 for f in files_in))
    if not files_in:
        raise IngestError("Choose at least one file")
    if len(files_in) > MAX_UPLOAD_FILES:
        raise IngestError(f"Upload up to {MAX_UPLOAD_FILES} files at a time")
    formats = {files.detect_format(Path(f.filename or "upload").name) for f in files_in}
    if len(formats) > 1:
        raise IngestError(f"Upload files of one format at a time. These files are {', '.join(sorted(f.upper() for f in formats))}.")
    fmt = formats.pop()
    token = uuid.uuid4().hex
    d = paths.UPLOADS / token
    d.mkdir(parents=True)
    total = 0
    try:
        saved: list[Path] = []
        for i, f in enumerate(files_in, start=1):
            original = Path(f.filename or "upload").name
            dest = d / f"{i:02d}_{re.sub(r'[^A-Za-z0-9._-]+', '_', original) or 'upload'}"
            size = 0
            with open(dest, "wb") as out:
                while chunk := f.file.read(1024 * 1024):
                    size += len(chunk)
                    total += len(chunk)
                    if total > MAX_UPLOAD_BYTES:
                        raise IngestError("The files are larger than 2 GB in total. Put them in a folder and use the folder source instead.")
                    out.write(chunk)
            if size == 0:
                raise IngestError(f"'{original}' is empty")
            saved.append(dest)
        info = _inspect_upload(saved, fmt, None, True, None)
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    return _upload_response(token, saved, info)


class InspectBody(BaseModel):
    format: models.UploadFormat
    delimiter: str | None = None
    header: bool = True
    sheet: str | None = None


@router.post("/uploads/{token}/inspect", dependencies=[Depends(_load)])
@_guard
def inspect_upload(token: str, body: InspectBody):
    paths_ = _upload_files(token)
    return _inspect_upload(paths_, body.format, body.delimiter or None, body.header, body.sheet or None)


class UploadPipelineBody(BaseModel):
    name: str
    format: models.UploadFormat
    options: dict[str, Any] = {}
    columns: list[dict[str, Any]]
    target: dict[str, Any]
    schedule: dict[str, Any] | None = None


@router.post("/uploads/{token}/pipeline", status_code=201, dependencies=[Depends(_load)])
@_guard
def create_upload_pipeline(token: str, body: UploadPipelineBody, who: dict[str, Any] = Depends(current_principal)):
    paths_ = _upload_files(token)
    names = [_original_name(f) for f in paths_]
    source = models.parse_source("upload", {
        "filename": names[0] if len(names) == 1 else f"{names[0]} and {len(names) - 1} more", "stored": [f.name for f in paths_], "format": body.format,
        "columns": body.columns, "delimiter": body.options.get("delimiter") or None, "header": body.options.get("header", True), "sheet": body.options.get("sheet") or None})
    target = models.parse_target(body.target, "upload")
    _check_engine(target)
    _check_upload_keys(source, target)
    sink.require_access(target["engine"], target["schema_name"], {target["table"]: None}, target["mode"])  # 403 without CREATE TABLE or MODIFY, 409 when "create" meets an existing table
    if target["mode"] == "create":
        target["mode"] = "append"  # "create" is a one-time intent, checked above. The first run creates the table; a later run of the saved pipeline loads nothing new (see runner) and never rewrites a table others may have changed
    schedule = models.parse_schedule(body.schedule)
    p = store.create_pipeline(store.unused_name(_clean_name(body.name)), "upload", source, target, schedule, scheduler.next_fire(schedule, store.now_ms()), models.parse_retry(None), False,
                              run_as=who["username"], created_by=who["username"])
    dest = paths.pipeline_dir(p["id"]) / "files"
    dest.mkdir(parents=True, exist_ok=True)
    for f in paths_:
        shutil.move(str(f), dest / f.name)
    shutil.rmtree(paths.UPLOADS / token, ignore_errors=True)
    audit(who, "ingestion.create", "pipeline", str(p["id"]), p["name"], {"kind": "upload", "files": names})
    run = runner.start(p["id"], "upload")
    return {"pipeline": _with_access(_public(p), who), "run": run}


@router.delete("/uploads/{token}", dependencies=[Depends(_load)])
@_guard
def discard_upload(token: str):
    shutil.rmtree(_upload_dir(token), ignore_errors=True)
    return {"ok": True}
