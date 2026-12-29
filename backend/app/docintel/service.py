# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Document Intelligence service: the one typed interface every caller uses (REST router, SQL functions, agent tools, the job task, batches).

Rules of the interface
* Functions are `async` unless marked sync; all run as the caller (`governance.current_principal()`), check workspace permissions and object access lists
  themselves, write the audit trail, and raise `DocIntelError` (stable `code`, HTTP `status`, plain `message`).
* Documents are always stored (content-addressed, encrypted when configured) and referenced by `document_id`. Where a call takes a `DocInput` it may name an
  existing document or give a source (volume path, URL, bytes, workspace file); a source is registered into the project first.
* Configurations (`ConfigRef`, `"<id>"`, `"<id>@1.2.0"` or an inline body) resolve to an exact version; the version, its content hash, the parser and its
  options, the model ids and the prompt template version are recorded on every run (`RunVersions`).
* Every operation records a `RunRecord`, unless `record=False`. `process` is `parse -> classify -> extract -> decide` with results cached by content.
* Engines are reached through `app.docintel.registry` and the modules named in each section; this file is orchestration only.
"""
import asyncio
import base64
import hashlib
import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Iterator

from pydantic import BaseModel

from app import diagnostics, notify
from app.docintel import access, blobs, config, configs, observability, registry, runtime
from app.docintel.document import Document
from app.docintel.errors import DocIntelError, wrap
from app.docintel.interfaces import Cancelled, RunContext
from app.docintel.models import (PROMPT_TEMPLATE_VERSION, SCHEMA_VERSIONS, BatchIn, BatchRecord, CalibrationRun, CalibrationState, ClassificationResult, ClassifyOptions, ConfigIn, ConfigKind,
                                 ConfigRecord, ConfigRef, ConfigVersion, DecisionResult, DocumentLatest, DocumentRecord, DocumentSource, EvalRunIn, EvalRunRecord, EvalSetIn, EvalSetRecord,
                                 ExtractionResult, ExtractionSchema, ExtractOptions, Facts, ParseOptions, ParseSummary, Policy, ProcessOptions, ProjectIn, ProjectRecord, ProjectSettings,
                                 QueueIn, QueueRecord, ResolvedRef, ReviewActionIn, ReviewItem, RunRecord, RunVersions, Taxonomy, Usage, VersionIn)
from app.stores import docintel as store
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")
_TASKS: dict[str, Any] = {}
_CANCEL: dict[str, threading.Event] = {}
_PID = os.getpid()

DocInput = str | DocumentSource | dict[str, Any]  # a document id, or a source (see DocumentSource)


class ParseResult(BaseModel):
    """`document` is None when the call asked for the summary only."""
    summary: ParseSummary
    document: Document | None = None
    run_id: str | None = None
    document_record: DocumentRecord | None = None


# ====================================================================== helpers

def _now() -> str:
    from app.agents.db import now_iso
    return now_iso()


def _audit(action: str, target_type: str, target_id: str, name: str, details: dict[str, Any] | None = None, outcome: str = "success") -> None:
    p = access.principal()
    settings_store.record_audit(p.get("username") or "unknown", action, target_type, target_id, name, details or {}, outcome, actor_id=p.get("id"))


def _project(project_id: str, need: str | None = "CAN_VIEW", perm: str = "docintel.read") -> tuple[dict[str, Any], ProjectSettings]:
    """The project row and its settings, after the permission and access-list checks. `need` None skips the access list."""
    if perm:
        access.require_perm(perm)
    p = store.get_project(project_id)
    if not p:
        raise DocIntelError("not_found", f"Project {project_id} does not exist")
    if need:
        access.require_level(access.PROJECT, project_id, need)
    return p, ProjectSettings.model_validate(p["settings"])


def _need_run(project_id: str) -> tuple[dict[str, Any], ProjectSettings]:
    return _project(project_id, "CAN_RUN", "docintel.run")


def _need_edit(project_id: str) -> tuple[dict[str, Any], ProjectSettings]:
    return _project(project_id, "CAN_EDIT", "docintel.manage")


def _ctx(project_id: str | None, settings: ProjectSettings | None, run_id: str | None, cancel: threading.Event | None = None) -> RunContext:
    return RunContext(principal=access.principal(), project_id=project_id, project_settings=settings, run_id=run_id, models=registry.get("model_adapter", "gateway"),
                      cancel=cancel or threading.Event())


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)


def _hash(*parts: Any) -> str:
    return hashlib.sha256(_canon(list(parts)).encode()).hexdigest()


def _doc_record(d: dict[str, Any], latest: dict[str, Any] | None = None) -> DocumentRecord:
    rec = DocumentRecord(**{k: v for k, v in d.items() if k not in ("blob_path",)})
    if latest is None:
        latest = store.latest_process_runs([d["id"]]).get(d["id"])
    rec.latest = DocumentLatest(**latest) if latest else None
    return rec


def _engine_versions(kind: str, *ids: str) -> list[str]:
    """`id:version` of the named engines and of every parser (a result depends on the text the parser produced). Part of every result cache key, so upgrading an
    engine or a parser never serves results the old one computed."""
    return [f"{i}:{getattr(registry.find(kind, i), 'version', '')}" for i in ids] + sorted(f"{p.id}:{p.version}" for p in registry.all("parser"))


def _models_for_cache(model: str | None) -> list[str]:
    try:
        return registry.get("model_adapter", "gateway").candidates("chat", model)
    except DocIntelError:
        return []


# ====================================================================== projects

def _results_table_of(project_id: str | None, name: str, settings: ProjectSettings) -> str | None:
    """The results table (lower case) a project with this name and settings writes to, or None when it writes none or its settings name no valid table."""
    from app.docintel import results_table

    if not settings.write_results:
        return None
    if not settings.results_table and not results_table.slug(name, ""):
        return None  # a name with no ASCII letter or digit is named after the project id, which no other project shares
    try:
        return results_table.table_fqn({"id": project_id or "", "name": name}, settings).lower()
    except DocIntelError:
        return None


def _check_results_table_free(project_id: str | None, name: str, settings: ProjectSettings) -> None:
    """One results table belongs to one project. Names that differ only in case, spacing or punctuation (`Invoices 2026` and `invoices-2026`) make the same default table name,
    and two projects on one table would show each other's rows and deleting one would drop the other's results."""
    mine = _results_table_of(project_id, name, settings)
    if mine is None:
        return
    for other in store.list_projects():
        if other["id"] != project_id and _results_table_of(other["id"], other["name"], ProjectSettings.model_validate(other["settings"])) == mine:
            raise DocIntelError("conflict", f"The results table {mine} would be shared with the project '{other['name']}'. Choose a name that differs by more than case, spacing "
                                            "or punctuation, or set another results table in the project settings.")


def _check_results_access(fqn: str) -> None:
    """A project that names its own results table needs what writing it needs, held by the person who saves the settings: MODIFY on a table that exists, else CREATE TABLE
    on its schema. Runs write the table as the person the run belongs to (`results_table.require_write`), so a refusal here is the one every run would get."""
    from app.docintel import results_table
    from app.governance.rewrite import DataPolicyDenied

    try:
        results_table.require_write(*results_table.parse_fqn(fqn))
    except DataPolicyDenied as e:
        raise DocIntelError("forbidden", str(e)) from e


def create_project(body: ProjectIn) -> ProjectRecord:
    """Needs `docintel.manage`. Names are unique. The creator holds CAN_MANAGE on the project (recorded with `ml.set_owner`); everyone else with `docintel.read` sees it only when the
    workspace shows items to everyone, and changes it only through an access list entry."""
    access.require_perm("docintel.manage")
    _check_results_table_free(None, body.name, body.settings)
    if body.settings.write_results and body.settings.results_table:
        _check_results_access(body.settings.results_table)
    try:
        row = store.create_project(body.name, body.description, json.loads(body.settings.model_dump_json()), access.username())
    except store.Conflict as e:
        raise DocIntelError("conflict", str(e)) from e
    _audit("docintel.project.create", "docintel-project", row["id"], row["name"])
    access.created(access.PROJECT, row["id"])
    return _project_record(row)


def _project_record(row: dict[str, Any]) -> ProjectRecord:
    from app.docintel import results_table

    settings = ProjectSettings.model_validate(row["settings"])
    try:
        table = results_table.table_fqn(row, settings) if settings.write_results else None
    except DocIntelError:
        table = None
    return ProjectRecord(id=row["id"], name=row["name"], description=row["description"], settings=settings, counts=store.project_counts(row["id"]), results_table=table,
                         created_by=row["created_by"], created_at=row["created_at"], updated_at=row["updated_at"])


def get_project(project_id: str) -> ProjectRecord:
    row, _ = _project(project_id)
    return _project_record(row)


def find_project(ref: str) -> ProjectRecord:
    """By id or exact name (what SQL functions and tools pass)."""
    access.require_perm("docintel.read")
    row = store.find_project(ref)
    if not row:
        raise DocIntelError("not_found", f"No project '{ref}'")
    access.require_level(access.PROJECT, row["id"], "CAN_VIEW")
    return _project_record(row)


def list_projects() -> list[ProjectRecord]:
    """The projects the caller may see."""
    access.require_perm("docintel.read")
    return [_project_record(r) for r in store.list_projects() if access.can(access.PROJECT, r["id"], "CAN_VIEW")]


def update_project(project_id: str, *, name: str | None = None, description: str | None = None, settings: ProjectSettings | None = None) -> ProjectRecord:
    row, _ = _need_edit(project_id)
    cols: dict[str, Any] = {}
    if name is not None:
        cols["name"] = name
    if description is not None:
        cols["description"] = description
    if settings is not None:
        _check_project_settings(settings)
        cols["settings"] = json.loads(settings.model_dump_json())
    old_settings = ProjectSettings.model_validate(row["settings"])
    new_name, new_settings = (row["name"] if name is None else name), (old_settings if settings is None else settings)
    if _results_table_of(project_id, new_name, new_settings) != _results_table_of(project_id, row["name"], old_settings):
        _check_results_table_free(project_id, new_name, new_settings)  # only a change of table is checked, so a project that already shares one can still be edited
    if settings is not None and settings.write_results and settings.results_table and (not old_settings.write_results or settings.results_table != old_settings.results_table):
        _check_results_access(settings.results_table)
    try:
        out = store.update_project(project_id, **cols)
    except store.Conflict as e:
        raise DocIntelError("conflict", str(e)) from e
    _audit("docintel.project.update", "docintel-project", project_id, out["name"], {"changed": sorted(cols)})
    return _project_record(out)


def _check_project_settings(s: ProjectSettings) -> None:
    for ref in [s.default_schema, s.default_taxonomy, s.default_policy, *s.label_schemas.values()]:
        if ref is not None:
            configs.resolve(ref.id, ref.version)
    if s.default_queue and not store.get_queue(s.default_queue):
        raise DocIntelError("not_found", f"Queue {s.default_queue} does not exist")
    if s.results_table:
        from app.docintel import results_table
        results_table.parse_fqn(s.results_table)


async def delete_project(project_id: str, confirm: str) -> dict[str, Any]:
    """Deletes the project with everything in it (documents and files, parsed models, results, configurations, queues, evaluations, batches). `confirm` must be the project's exact name."""
    row, _ = _project(project_id, "CAN_MANAGE", "docintel.manage")
    if confirm != row["name"]:
        raise DocIntelError("confirm_required", f"Type the project name '{row['name']}' to confirm", details={"expected": row["name"]})
    from app.docintel import retention
    children = store.project_children(project_id)
    out = await retention.purge_project(project_id)
    acl_kinds = {**access.CONFIG_ACL, "queue": access.QUEUE}
    for kind, obj in [(access.PROJECT, project_id), *((acl_kinds[k], i) for k, i in children)]:
        access.forget(kind, obj)
    _audit("docintel.project.delete", "docintel-project", project_id, row["name"], out)
    return out


# ====================================================================== documents

def _check_size(size: int, settings: ProjectSettings | None) -> None:
    lim = config.limits(settings)
    if size > lim.max_file_bytes:
        raise DocIntelError("file_too_large", f"The file is {size / 1048576:.1f} MB; the limit is {lim.max_file_bytes // 1048576} MB", details={"size": size, "limit": lim.max_file_bytes})


async def add_document(project_id: str, *, filename: str, data: bytes | None = None, path: Path | None = None, source: dict[str, Any] | None = None,
                       metadata: dict[str, Any] | None = None, labels: list[str] | None = None) -> DocumentRecord:
    """Stores a file (bytes or a path on disk) as a project document. Rejects unsupported types, oversized files, too many pages and decompression bombs before anything is
    stored. A password-protected PDF is stored without a page count: it can be read only with its password in the parse options (`ParseOptions.password`, never stored).
    Uploading the same content twice returns the existing document. Needs `docintel.run` and CAN_RUN on the project."""
    row, settings = _need_run(project_id)
    from app.docintel.parse import inputs
    from app.ops import quotas

    if (data is None) == (path is None):
        raise DocIntelError("invalid_input", "Give the file content as bytes or a path")
    size = len(data) if data is not None else path.stat().st_size  # type: ignore[union-attr]
    _check_size(size, settings)
    try:
        quotas.check_storage(size)
    except Exception as e:  # noqa: BLE001
        raise wrap(e) from e
    lim = config.limits(settings)
    with blobs.scratch() as tmp:
        src = tmp / blobs.safe_name(filename)
        if data is not None:
            src.write_bytes(data)
        else:
            _copy_big(path, src)  # type: ignore[arg-type]
        sha = blobs.sha256_file(src)
        existing, _ = store.list_documents(project_id, sha256=sha, limit=1)
        if existing and existing[0]["status"] != "purged":
            return _doc_record(existing[0])
        detected = await asyncio.to_thread(inputs.detect, src, filename)
        pages = None if detected.encrypted else await asyncio.to_thread(inputs.validate, src, detected, lim, None)  # a protected PDF is stored; reading it needs the password in the parse options
        encrypt = config.encrypt_at_rest(settings)
        rel = await asyncio.to_thread(blobs.put_file, src, sha, encrypt)
    days = config.retention_days(settings)
    until = None
    if days:
        from datetime import datetime, timedelta, timezone
        until = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")
    doc = store.create_document(project_id=project_id, filename=blobs.safe_name(filename), mime=detected.mime, size=size, sha256=sha, pages=pages, status="stored",
                                source=source or {"kind": "upload"}, blob_path=rel, encrypted=rel.endswith(".enc"), metadata=metadata or {}, labels=labels or [],
                                retention_until=until, created_by=access.username())
    _audit("docintel.document.add", "docintel-project", project_id, row["name"], {"document": doc["id"], "filename": doc["filename"], "bytes": size, "kind": detected.kind})
    return _doc_record(doc)


def _copy_big(src: Path, dst: Path) -> None:
    import shutil
    shutil.copyfile(src, dst)


async def register_document(project_id: str, src: DocumentSource, *, metadata: dict[str, Any] | None = None, labels: list[str] | None = None) -> DocumentRecord:
    """Registers a document from a source: a catalog volume path, a URL (fetched through the SSRF guard), base64 bytes, a workspace file, or a path inside a volume."""
    _need_run(project_id)
    from app.docintel.parse import inputs

    _, settings = _need_run(project_id)
    lim = config.limits(settings)
    fetched = await inputs.load_source(src, lim)  # FetchedSource: bytes or path, filename, source descriptor without secrets
    return await add_document(project_id, filename=fetched.filename, data=fetched.data, path=fetched.path, source=fetched.descriptor, metadata=metadata, labels=labels)


def get_document(document_id: str) -> DocumentRecord:
    d = store.get_document(document_id)
    if not d:
        raise DocIntelError("not_found", f"Document {document_id} does not exist")
    if d["project_id"]:
        _project(d["project_id"])
    else:
        access.require_perm("docintel.read")
    return _doc_record(d)


def list_documents(project_id: str, *, q: str | None = None, status: str | None = None, language: str | None = None, label: str | None = None,
                   needs_review: bool | None = None, outcome: str | None = None, limit: int = 50, offset: int = 0, after: tuple[str, list[Any]] | None = None) -> tuple[list[DocumentRecord], int]:
    """Each record carries `latest`: the newest `process` run's label, confidences, outcome and review item. `needs_review` and `outcome` filter on it."""
    _project(project_id)
    rows, total = store.list_documents(project_id, q=q, status=status, language=language, label=label, needs_review=needs_review, outcome=outcome, limit=limit, offset=offset, after=after)
    latest = store.latest_process_runs([r["id"] for r in rows])
    return [_doc_record(r, latest.get(r["id"], {})) for r in rows], total


async def delete_document(document_id: str) -> dict[str, Any]:
    """Removes the document, its blob (when no other document shares it), parse cache entries, runs and results-table rows. Needs `docintel.manage` and CAN_EDIT on the project."""
    d = store.get_document(document_id)
    if not d:
        raise DocIntelError("not_found", f"Document {document_id} does not exist")
    if d["project_id"]:
        _project(d["project_id"], "CAN_EDIT", "docintel.manage")
    else:
        access.require_perm("docintel.manage")
    from app.docintel import retention
    out = await retention.purge_document(document_id, remove_row=True)
    _audit("docintel.document.delete", "docintel-project", d["project_id"] or "", d["filename"], {"document": document_id, **out})
    return out


@contextmanager
def open_original(document_id: str) -> Iterator[tuple[Path, DocumentRecord]]:
    """A readable path of the original file (decrypted to a scratch file if stored encrypted; removed afterwards) and its record. Needs read access to the project."""
    rec = get_document(document_id)
    d = store.get_document(document_id)
    if not d or not d["blob_path"]:
        raise DocIntelError("not_found", "The original file is no longer stored (it was purged)")
    with blobs.open_path(d["blob_path"], d["encrypted"], rec.filename) as p:
        yield p, rec


def page_image_path(document_id: str, page: int, thumb: bool = False) -> Path:
    """The stored page image (`p<N>.png`) or thumbnail (`t<N>.jpg`) of a parsed document. Images are not encrypted by the parser pipeline; they hold what the page shows,
    so access follows the document's project. Raises not_found when the document was not parsed with images."""
    rec = get_document(document_id)
    if not rec.parse_hash:
        raise DocIntelError("not_found", "The document has not been parsed yet")
    from app.docintel.parse import pipeline
    p = pipeline.artifact_path(rec.parse_hash, f"{'t' if thumb else 'p'}{page}.{'jpg' if thumb else 'png'}")
    if not p.exists():
        raise DocIntelError("not_found", f"No image of page {page}")
    return p


# ====================================================================== parsing

async def _resolve_doc(ref: DocInput, project_id: str | None, need_run: bool = True) -> tuple[dict[str, Any], str | None, ProjectSettings | None]:
    """The document row (registering a source into the project first), its project id and the project's settings."""
    if isinstance(ref, DocumentSource) or isinstance(ref, dict):
        src = ref if isinstance(ref, DocumentSource) else DocumentSource.model_validate(ref)
        if not project_id:
            raise DocIntelError("invalid_input", "A project is needed to register a document from a source")
        rec = await register_document(project_id, src)
        d = store.get_document(rec.id)
    else:
        d = store.get_document(ref)
        if not d:
            raise DocIntelError("not_found", f"Document {ref} does not exist")
    assert d is not None
    pid = d["project_id"]
    if project_id and pid and project_id != pid:
        raise DocIntelError("invalid_input", "The document belongs to another project")
    if pid:
        _, settings = _need_run(pid) if need_run else _project(pid)
    else:
        access.require_perm("docintel.run" if need_run else "docintel.read")
        settings = None
    return d, pid, settings


async def _parse_core(d: dict[str, Any], options: ParseOptions, settings: ProjectSettings | None, ctx: RunContext) -> tuple[Document, ParseSummary, bool]:
    from app.docintel.parse import pipeline

    if d["status"] == "purged" or not d["blob_path"]:
        raise DocIntelError("not_found", "The original file is no longer stored (it was purged)")
    lim = config.limits(settings)
    with blobs.open_path(d["blob_path"], d["encrypted"], d["filename"]) as path:
        out = await pipeline.parse_path(path, d["filename"], options, ctx, lim, project=settings, sha256=d["sha256"], document_id=d["id"])
    store.update_document(d["id"], status="parsed", pages=out.summary.page_count, language=out.summary.language, parse_hash=out.summary.parse_hash, error=None)
    return out.document, out.summary, out.cached


def _effective_parse(options: ParseOptions | None, settings: ProjectSettings | None) -> ParseOptions:
    return options or (settings.parse if settings else ParseOptions())


async def parse(ref: DocInput, options: ParseOptions | None = None, *, project_id: str | None = None, include_document: bool = True, record: bool = True,
                cancel: threading.Event | None = None) -> ParseResult:
    """Parses a document to the canonical model `docintel.document/v1` (cached by content hash of file bytes + parser version + options; `options.reparse` bypasses the cache).
    Needs `docintel.run`. Page and daily-page quotas apply to real parses, not to cache hits."""
    d, pid, settings = await _resolve_doc(ref, project_id)
    opts = _effective_parse(options, settings)
    run_id = _begin("parse", pid, d["id"], {"parse": opts.key_dict()}) if record else None
    ctx = _ctx(pid, settings, run_id, cancel)
    t0 = time.perf_counter()
    try:
        with observability.operation("parse", strategy=opts.strategy) as o:
            doc, summary, cached = await _parse_core(d, opts, settings, ctx)
            o["pages"] = 0 if cached else summary.page_count
            o["cache_hit"] = cached
        usage = Usage(pages=0 if cached else summary.page_count, cache_hits=int(cached), parse_ms=int((time.perf_counter() - t0) * 1000), total_ms=int((time.perf_counter() - t0) * 1000))
        if run_id:
            _finish(run_id, "succeeded", usage=usage, parse_hash=summary.parse_hash, cache={"parse": cached},
                    versions=RunVersions(parser=summary.parser, parser_version=summary.parser_version, ocr_engine=summary.ocr_engine, options={"parse": opts.key_dict()}))
        _audit("docintel.parse", "docintel-document", d["id"], d["filename"], {"run": run_id, "cached": cached, "pages": summary.page_count})
        return ParseResult(summary=summary, document=doc if include_document else None, run_id=run_id, document_record=_doc_record(store.get_document(d["id"])))  # type: ignore[arg-type]
    except BaseException as e:
        if isinstance(e, (DocIntelError, Cancelled)) and d["status"] != "purged":  # a purged document stays purged; it has no original to fail on
            store.update_document(d["id"], status="failed", error=wrap(e).record() if not isinstance(e, Cancelled) else None)
        if run_id:
            _fail(run_id, e)
        raise


async def load_parsed(document_id: str, options: ParseOptions | None = None) -> Document:
    """The canonical model of a document, parsing it first when it was never parsed. Read access is enough when it is already parsed."""
    rec = get_document(document_id)
    if rec.parse_hash and options is None:
        from app.docintel.parse import pipeline
        try:
            return pipeline.load_document(rec.parse_hash)
        except DocIntelError:
            pass
    return (await parse(document_id, options, include_document=True, record=False)).document  # type: ignore[return-value]


# ====================================================================== run bookkeeping

def _begin(kind: str, project_id: str | None, document_id: str | None, options: dict[str, Any], batch_id: str | None = None, status: str = "running") -> str:
    row = store.create_run(project_id=project_id, document_id=document_id, batch_id=batch_id, kind=kind, status=status, options=options, created_by=access.username(), worker=_PID,
                           started_at=_now() if status == "running" else None)
    return row["id"]


def _finish(run_id: str, status: str, *, usage: Usage | None = None, classification: ClassificationResult | None = None, extraction: ExtractionResult | None = None,
            decision: DecisionResult | None = None, versions: RunVersions | None = None, parse_hash: str | None = None, cache: dict[str, bool] | None = None,
            review_item_ids: list[str] | None = None, cache_key: str | None = None) -> None:
    cols: dict[str, Any] = {"status": status, "finished_at": _now(), "progress": {}}
    for k, v in (("usage", usage), ("classification", classification), ("extraction", extraction), ("decision", decision), ("versions", versions)):
        if v is not None:
            cols[k] = json.loads(v.model_dump_json())
    if parse_hash:
        cols["parse_hash"] = parse_hash
    if cache is not None:
        cols["cache"] = cache
    if review_item_ids is not None:
        cols["review_item_ids"] = review_item_ids
    if cache_key:
        cols["cache_key"] = cache_key
    store.update_run(run_id, **cols)


def _fail(run_id: str, e: BaseException) -> None:
    if isinstance(e, Cancelled):
        store.update_run(run_id, status="cancelled", finished_at=_now(), error={"code": "cancelled", "message": "Cancelled", "details": {}, "retryable": False})
    else:
        store.update_run(run_id, status="failed", finished_at=_now(), error=wrap(e).record())


def _progress(run_id: str | None, step: str, done: int, total: int) -> None:
    if run_id:
        store.update_run(run_id, progress={"step": step, "done": done, "total": total})


def _run_record(row: dict[str, Any]) -> RunRecord:
    return RunRecord.model_validate({k: v for k, v in row.items() if k not in ("options", "worker")})


def get_run(run_id: str) -> RunRecord:
    row = store.get_run(run_id)
    if not row:
        raise DocIntelError("not_found", f"Run {run_id} does not exist")
    if row["project_id"]:
        _project(row["project_id"])
    else:
        access.require_perm("docintel.read")
    return _run_record(row)


def list_runs(project_id: str, *, document_id: str | None = None, kind: str | None = None, status: str | None = None, batch_id: str | None = None, since: str | None = None,
              limit: int = 50, offset: int = 0, after: tuple[str, list[Any]] | None = None) -> tuple[list[RunRecord], int]:
    _project(project_id)
    rows, total = store.list_runs(project_id, document_id=document_id, kind=kind, status=status, batch_id=batch_id, since=since, limit=limit, offset=offset, after=after)
    return [_run_record(r) for r in rows], total


def cancel_run(run_id: str) -> RunRecord:
    """Cancels a queued or running run: its context is signalled (a parse in a worker process is killed), the run ends `cancelled`."""
    row = store.get_run(run_id)
    if not row:
        raise DocIntelError("not_found", f"Run {run_id} does not exist")
    _need_run(row["project_id"]) if row["project_id"] else access.require_perm("docintel.run")
    ev = _CANCEL.get(run_id)
    if ev:
        ev.set()
    t = _TASKS.get(run_id)
    if row["status"] in ("queued", "running") and not ev and not t:
        store.update_run(run_id, status="cancelled", finished_at=_now(), error={"code": "cancelled", "message": "Cancelled", "details": {}, "retryable": False})
    _audit("docintel.run.cancel", "docintel-run", run_id, run_id)
    return get_run(run_id)


async def stream_run(run_id: str, *, poll: float = 0.4, heartbeat: float = 15.0) -> AsyncIterator[dict[str, Any]]:
    """Server-sent-event payloads for a run: `{"event": "progress", "data": {...}}` whenever status or progress changes, then `{"event": "done", "data": RunRecord}`.
    Polls the store, so it also works for a run owned by another process. A `{"event": "ping"}` keeps idle connections open."""
    last: Any = None
    quiet = 0.0
    while True:
        row = store.get_run(run_id)
        if not row:
            yield {"event": "error", "data": {"code": "not_found", "message": f"Run {run_id} does not exist"}}
            return
        snap = (row["status"], _canon(row["progress"]))
        if snap != last:
            last, quiet = snap, 0.0
            yield {"event": "progress", "data": {"run_id": run_id, "status": row["status"], "progress": row["progress"]}}
        if row["status"] in ("succeeded", "failed", "cancelled", "needs_review"):
            yield {"event": "done", "data": json.loads(_run_record(row).model_dump_json())}
            return
        await asyncio.sleep(poll)
        quiet += poll
        if quiet >= heartbeat:
            quiet = 0.0
            yield {"event": "ping", "data": {}}


# ====================================================================== configurations (schemas, taxonomies, policies)

def _cfg(config_id: str, kind: ConfigKind | None, need: str, perm: str) -> dict[str, Any]:
    access.require_perm(perm)
    cfg = store.get_config(config_id)
    if not cfg or (kind and cfg["kind"] != kind):
        raise DocIntelError("not_found", f"No {kind or 'configuration'} {config_id}")
    if cfg["project_id"]:
        access.require_level(access.PROJECT, cfg["project_id"], "CAN_VIEW" if need == "CAN_VIEW" else "CAN_EDIT" if need in ("CAN_EDIT", "CAN_MANAGE") else "CAN_RUN")
    access.require_level(access.CONFIG_ACL[cfg["kind"]], config_id, need)
    return cfg


def create_config(kind: ConfigKind, body: ConfigIn) -> ConfigRecord:
    """Creates a schema, taxonomy or policy with version 1.0.0. The body is validated by the engine that will run it. Needs `docintel.manage` (and CAN_EDIT on the project)."""
    access.require_perm("docintel.manage")
    if body.project_id:
        _need_edit(body.project_id)
    row = configs.create(kind, body.name, body.description, body.project_id, access.username(), body.body, body.changelog)
    _audit(f"docintel.{kind}.create", access.CONFIG_ACL[kind], row["id"], row["name"], {"version": row["latest"]["version"]})
    access.created(access.CONFIG_ACL[kind], row["id"])
    return configs.record(row)


def get_config(config_id: str, kind: ConfigKind | None = None) -> ConfigRecord:
    return configs.record(_cfg(config_id, kind, "CAN_VIEW", "docintel.read"))


def list_configs(kind: ConfigKind, project_id: str | None = None, q: str | None = None, limit: int = 100, offset: int = 0) -> tuple[list[ConfigRecord], int]:
    access.require_perm("docintel.read")
    if project_id:
        _project(project_id)
    rows, total = store.list_configs(kind, project_id, q, True, limit, offset)
    return [configs.record(r) for r in rows if (not r["project_id"] or access.can(access.PROJECT, r["project_id"], "CAN_VIEW")) and access.can(access.CONFIG_ACL[kind], r["id"], "CAN_VIEW")], total


def get_version(config_id: str, version: str | None = None, kind: ConfigKind | None = None) -> ConfigVersion:
    _cfg(config_id, kind, "CAN_VIEW", "docintel.read")
    v = store.get_version(config_id, version)
    if not v:
        raise DocIntelError("not_found", f"Version {version} does not exist")
    return ConfigVersion(**v)


def list_versions(config_id: str, kind: ConfigKind | None = None) -> list[ConfigVersion]:
    _cfg(config_id, kind, "CAN_VIEW", "docintel.read")
    return [ConfigVersion(**v) for v in store.list_versions(config_id)]


def add_config_version(config_id: str, body: VersionIn, kind: ConfigKind | None = None) -> ConfigVersion:
    cfg = _cfg(config_id, kind, "CAN_EDIT", "docintel.manage")
    v = configs.add_version(config_id, body.body, body.changelog, body.bump, body.version, access.username())
    _audit(f"docintel.{cfg['kind']}.version", access.CONFIG_ACL[cfg["kind"]], config_id, cfg["name"], {"version": v["version"], "changelog": v["changelog"]})
    return ConfigVersion(**v)


def rollback_config(config_id: str, to_version: str, changelog: str = "", kind: ConfigKind | None = None) -> ConfigVersion:
    cfg = _cfg(config_id, kind, "CAN_EDIT", "docintel.manage")
    v = configs.rollback(config_id, to_version, access.username(), changelog)
    _audit(f"docintel.{cfg['kind']}.rollback", access.CONFIG_ACL[cfg["kind"]], config_id, cfg["name"], {"to": to_version, "new_version": v["version"]})
    return ConfigVersion(**v)


def diff_config(config_id: str, from_version: str, to_version: str, kind: ConfigKind | None = None) -> Any:
    _cfg(config_id, kind, "CAN_VIEW", "docintel.read")
    return configs.diff_versions(config_id, from_version, to_version)


def update_config(config_id: str, *, name: str | None = None, description: str | None = None, kind: ConfigKind | None = None) -> ConfigRecord:
    cfg = _cfg(config_id, kind, "CAN_EDIT", "docintel.manage")
    cols = {k: v for k, v in (("name", name), ("description", description)) if v is not None}
    try:
        row = store.update_config_meta(config_id, **cols)
    except store.Conflict as e:
        raise DocIntelError("conflict", str(e)) from e
    _audit(f"docintel.{cfg['kind']}.update", access.CONFIG_ACL[cfg["kind"]], config_id, row["name"], cols)
    return configs.record(row)


def delete_config(config_id: str, kind: ConfigKind | None = None) -> dict[str, Any]:
    """Deletes a configuration with all its versions. Refused while a project's defaults still point at it. Past results keep their recorded refs."""
    cfg = _cfg(config_id, kind, "CAN_MANAGE", "docintel.manage")
    for p in store.list_projects():
        s = ProjectSettings.model_validate(p["settings"])
        if config_id in {r.id for r in [s.default_schema, s.default_taxonomy, s.default_policy, *s.label_schemas.values()] if r}:
            raise DocIntelError("conflict", f"The project '{p['name']}' still uses '{cfg['name']}' as a default. Change the project first.")
    store.delete_config(config_id)
    if cfg["kind"] == "taxonomy":
        blobs.delete_tree(f"classifiers/{config_id}")
    if cfg["kind"] in ("taxonomy", "schema"):
        store.delete_config_state(config_id)
    access.forget(access.CONFIG_ACL[cfg["kind"]], config_id)
    _audit(f"docintel.{cfg['kind']}.delete", access.CONFIG_ACL[cfg["kind"]], config_id, cfg["name"])
    return {"deleted": config_id}


def validate_config_body(kind: ConfigKind, body: dict[str, Any]) -> dict[str, Any]:
    """Dry validation of a body (what `create_config` would accept): returns the normalized body or raises. Needs only `docintel.read`."""
    access.require_perm("docintel.read")
    return configs.validate_body(kind, body)


def _resolve(kind: ConfigKind, ref: Any, project_id: str | None) -> tuple[ResolvedRef, Any, str | None]:
    """A `ConfigRef`, "<id>[@version]", an inline body (dict or typed model) -> (exact ref, typed model, config id or None for inline). Needs CAN_USE on stored configurations."""
    if isinstance(ref, BaseModel) and not isinstance(ref, ConfigRef):
        ref = json.loads(ref.model_dump_json())
    if isinstance(ref, str):
        cid, version = configs.parse_ref(ref)
        ref = ConfigRef(id=cid, version=version)
    if isinstance(ref, dict) and "id" in ref and "name" not in ref:
        ref = ConfigRef.model_validate(ref)
    if isinstance(ref, ConfigRef):
        cfg = store.get_config(ref.id)
        if not cfg or cfg["kind"] != kind:
            raise DocIntelError("not_found", f"No {kind} {ref.id}")
        access.require_level(access.CONFIG_ACL[kind], ref.id, "CAN_USE")
        if cfg["project_id"] and project_id and cfg["project_id"] != project_id:
            raise DocIntelError("invalid_input", f"The {kind} '{cfg['name']}' belongs to another project")
        r, model, _ = configs.resolve(ref.id, ref.version)
        return r, model, ref.id
    r, model = configs.inline_ref(kind, ref)
    return r, model, None


def resolve_config(kind: ConfigKind, ref: Any, project_id: str | None = None) -> tuple[ResolvedRef, Any, str | None]:
    """Public form of the resolution above (used by evaluation and batches)."""
    access.require_perm("docintel.run")
    return _resolve(kind, ref, project_id)


# ====================================================================== extract / classify / decide

async def extract(ref: DocInput, schema: Any, options: ExtractOptions | None = None, *, project_id: str | None = None, parse_options: ParseOptions | None = None,
                  record: bool = True, reuse: bool = True, cancel: threading.Event | None = None) -> ExtractionResult:
    """Structured extraction against a schema (a stored schema `"<id>[@version]"`, a `ConfigRef`, or an inline body). Parses first (cached). Needs `docintel.run`, CAN_RUN on the
    project and CAN_USE on the schema. Model-backed work goes through the `docintel` gateway route and the external-model gate; with `engine="rules"` no model is used."""
    d, pid, settings = await _resolve_doc(ref, project_id)
    sref, smodel, _ = _resolve("schema", schema, pid)
    opts = options or (settings.extract if settings else ExtractOptions())
    popts = _effective_parse(parse_options, settings)
    key = _hash("extract", d["sha256"], popts.key_dict(), sref.content_hash, opts.model_dump(), _models_for_cache(opts.model) if opts.engine != "rules" else [], PROMPT_TEMPLATE_VERSION,
                _engine_versions("extractor", "rules", "llm"))
    if reuse and record:
        hit = store.find_cached_run(key)
        if hit and hit["extraction"]:
            res = ExtractionResult.model_validate(hit["extraction"])
            res.usage = Usage(cache_hits=1)
            _audit("docintel.extract", "docintel-document", d["id"], d["filename"], {"run": hit["id"], "cached": True, "schema": sref.name, "version": sref.version})
            return res
    run_id = _begin("extract", pid, d["id"], {"extract": opts.model_dump(), "parse": popts.key_dict()}) if record else None
    ctx = _ctx(pid, settings, run_id, cancel)
    t0 = time.perf_counter()
    try:
        with observability.operation("extract", engine=opts.engine) as o:
            doc, summary, cached = await _parse_core(d, popts, settings, ctx)
            ctx.usage.cache_hits += int(cached)
            _progress(run_id, "extract", 1, 2)
            from app.docintel.extract import engine as extract_engine
            res = await extract_engine.run_extraction(doc, smodel, sref, opts, ctx, project_id=pid, document_id=d["id"], parse_hash=summary.parse_hash)
            o["tokens_in"], o["tokens_out"] = ctx.usage.tokens_in, ctx.usage.tokens_out
        res.document_id, res.parse_hash = d["id"], summary.parse_hash
        res.usage = ctx.usage
        res.usage.total_ms = int((time.perf_counter() - t0) * 1000)
        if run_id:
            _finish(run_id, "needs_review" if res.needs_review else "succeeded", usage=res.usage, extraction=res, parse_hash=summary.parse_hash, cache={"parse": cached}, cache_key=key,
                    versions=RunVersions(parser=summary.parser, parser_version=summary.parser_version, ocr_engine=summary.ocr_engine, schema_ref=sref, model=res.model,
                                         models=[res.model] if res.model else [], options={"extract": opts.model_dump(), "parse": popts.key_dict()}, settings_hash=_hash(opts.model_dump(), popts.key_dict())))
        _audit("docintel.extract", "docintel-document", d["id"], d["filename"], {"run": run_id, "schema": sref.name, "version": sref.version, "engine": res.engine, "model": res.model,
                                                                                   "tokens": ctx.usage.tokens_in + ctx.usage.tokens_out})
        return res
    except BaseException as e:
        if run_id:
            _fail(run_id, e)
        raise


async def classify(ref: DocInput, taxonomy: Any, options: ClassifyOptions | None = None, *, project_id: str | None = None, parse_options: ParseOptions | None = None,
                   extraction: ExtractionResult | None = None, record: bool = True, reuse: bool = True, cancel: threading.Event | None = None) -> ClassificationResult:
    """Classifies a document (or its pages, or extracted fields when `options.scope` says so) against a taxonomy with the engine its policy chooses (LLM, embeddings, the trained
    local model, or an ensemble). Needs `docintel.run`, CAN_RUN on the project and CAN_USE on the taxonomy."""
    d, pid, settings = await _resolve_doc(ref, project_id)
    tref, tmodel, tid = _resolve("taxonomy", taxonomy, pid)
    opts = options or (settings.classify if settings else ClassifyOptions())
    popts = _effective_parse(parse_options, settings)
    from app.docintel.classify import engine as classify_engine
    local_version = classify_engine.local_model_version(tid)
    key = _hash("classify", d["sha256"], popts.key_dict(), tref.content_hash, opts.model_dump(), local_version, _models_for_cache(opts.model), PROMPT_TEMPLATE_VERSION,
                extraction.values if extraction else None, _engine_versions("classifier", "llm", "embedding", "local"))
    if reuse and record:
        hit = store.find_cached_run(key)
        if hit and hit["classification"]:
            res = ClassificationResult.model_validate(hit["classification"])
            res.usage = Usage(cache_hits=1)
            return res
    run_id = _begin("classify", pid, d["id"], {"classify": opts.model_dump(), "parse": popts.key_dict()}) if record else None
    ctx = _ctx(pid, settings, run_id, cancel)
    t0 = time.perf_counter()
    try:
        with observability.operation("classify") as o:
            doc, summary, cached = await _parse_core(d, popts, settings, ctx)
            ctx.usage.cache_hits += int(cached)
            res = await classify_engine.run_classification(doc, tmodel, tref, tid, opts, ctx, extraction=extraction, parse_hash=summary.parse_hash, document_id=d["id"], project_id=pid)
            o["tokens_in"], o["tokens_out"] = ctx.usage.tokens_in, ctx.usage.tokens_out
        res.document_id, res.parse_hash = d["id"], summary.parse_hash
        res.usage = ctx.usage
        res.usage.total_ms = int((time.perf_counter() - t0) * 1000)
        if run_id:
            _finish(run_id, "needs_review" if res.needs_review else "succeeded", usage=res.usage, classification=res, parse_hash=summary.parse_hash, cache={"parse": cached}, cache_key=key,
                    versions=RunVersions(parser=summary.parser, parser_version=summary.parser_version, ocr_engine=summary.ocr_engine, taxonomy_ref=tref, model=res.model,
                                         models=[res.model] if res.model else [], local_classifier_version=local_version, options={"classify": opts.model_dump(), "parse": popts.key_dict()},
                                         settings_hash=_hash(opts.model_dump(), popts.key_dict())))
        _audit("docintel.classify", "docintel-document", d["id"], d["filename"], {"run": run_id, "taxonomy": tref.name, "version": tref.version, "engine": res.engine,
                                                                                   "labels": [x.label for x in res.labels]})
        return res
    except BaseException as e:
        if run_id:
            _fail(run_id, e)
        raise


async def decide(policy: Any, *, facts: Facts | dict[str, Any] | None = None, run_id: str | None = None, document: str | None = None, dry_run: bool = True,
                 project_id: str | None = None, record: bool = True) -> DecisionResult:
    """Applies a decision policy to facts (labels, extracted fields, confidences, PII flags) given directly, taken from an earlier run (`run_id`), or from the latest run of a
    `document`. With `dry_run=True` (the default here) nothing is executed: the result lists the actions that would happen and why each rule fired. `dry_run=False` executes
    actions (review items, jobs, webhooks, table writes, notifications) as the caller, and needs `docintel.run`."""
    pid = project_id
    src_run = None
    if run_id:
        src_run = store.get_run(run_id)
        if not src_run:
            raise DocIntelError("not_found", f"Run {run_id} does not exist")
        pid = pid or src_run["project_id"]
    elif document and not facts:
        d = store.get_document(document)
        if not d:
            raise DocIntelError("not_found", f"Document {document} does not exist")
        pid = pid or d["project_id"]
        rows, _ = store.list_runs(pid, document_id=document, limit=1, light=False) if pid else ([], 0)
        src_run = rows[0] if rows else None
    if pid:
        _project(pid, "CAN_RUN" if not dry_run else "CAN_VIEW", "docintel.run" if not dry_run else "docintel.read")
    else:
        access.require_perm("docintel.run" if not dry_run else "docintel.read")
    settings = ProjectSettings.model_validate(store.get_project(pid)["settings"]) if pid else None  # type: ignore[index]
    pref, pmodel, _ = _resolve("policy", policy, pid)
    from app.docintel.decide import engine as decide_engine
    from app.docintel.decide import facts as decide_facts
    if facts is None:
        if not src_run:
            raise DocIntelError("invalid_input", "Give facts, a run id or a document with a previous run")
        report = None
        if decide_facts.policy_reads_pii(pmodel) and src_run.get("document_id"):
            from app.docintel import pii
            report = await pii.scan_document_async(await load_parsed(src_run["document_id"]))
        f = decide_facts.from_run(src_run, pii_report=report)
    else:
        f = facts if isinstance(facts, Facts) else Facts.model_validate(facts)
    rid = _begin("decide", pid, f.document_id or (src_run or {}).get("document_id"), {"dry_run": dry_run, "policy": pref.model_dump()}) if record else None
    ctx = _ctx(pid, settings, rid)
    try:
        with observability.operation("decide", dry_run=dry_run):
            res = await decide_engine.run_decision(pmodel, pref, f, ctx, dry_run=dry_run, project_id=pid, document_id=f.document_id, run_id=rid or run_id, options={})
        res.usage = ctx.usage
        if rid:
            _finish(rid, "needs_review" if res.review_item_ids else "succeeded", usage=ctx.usage, decision=res, review_item_ids=res.review_item_ids,
                    versions=RunVersions(policy_ref=pref, prompt_template_version=PROMPT_TEMPLATE_VERSION))
        _audit("docintel.decide", "docintel-run", rid or run_id or "", pref.name, {"policy": pref.name, "version": pref.version, "dry_run": dry_run, "outcome": res.outcome,
                                                                              "fired": [x.rule_id for x in res.fired]})
        return res
    except BaseException as e:
        if rid:
            _fail(rid, e)
        raise


async def simulate_policy(policy: Any, samples: list[Facts | dict[str, Any] | str], *, project_id: str | None = None) -> list[DecisionResult]:
    """Dry-runs a policy (stored version, or an inline draft) over sample facts, or over the latest results of documents (give document ids). Nothing is recorded or executed."""
    access.require_perm("docintel.run")
    out = []
    for s in samples:
        if isinstance(s, str):
            out.append(await decide(policy, document=s, dry_run=True, project_id=project_id, record=False))
        else:
            out.append(await decide(policy, facts=s, dry_run=True, project_id=project_id, record=False))
    return out


# ====================================================================== process (parse -> classify -> extract -> decide)

def _pick_schema(options: ProcessOptions, settings: ProjectSettings, label: str | None) -> ConfigRef | None:
    if options.schema_ref:
        return options.schema_ref
    if label and label in settings.label_schemas:
        return settings.label_schemas[label]
    return settings.default_schema


async def _process_core(run_id: str, d: dict[str, Any], project: dict[str, Any], settings: ProjectSettings, options: ProcessOptions, ctx: RunContext, key: str) -> RunRecord:
    from app.docintel import pii, results_table
    from app.docintel.classify import engine as classify_engine
    from app.docintel.decide import engine as decide_engine
    from app.docintel.decide import facts as decide_facts
    from app.docintel.extract import engine as extract_engine

    t0 = time.perf_counter()
    popts = options.parse if options.parse != ParseOptions() else settings.parse
    ver = RunVersions(options={"parse": popts.key_dict()})
    classification: ClassificationResult | None = None
    extraction: ExtractionResult | None = None
    decision: DecisionResult | None = None
    cache: dict[str, bool] = {}
    try:
        with observability.operation("process", project=project["name"]):
            _progress(run_id, "parse", 0, 4)
            doc, summary, cached = await _parse_core(d, popts, settings, ctx)
            cache["parse"] = cached
            ctx.usage.cache_hits += int(cached)
            ctx.usage.pages += 0 if cached else summary.page_count
            ver.parser, ver.parser_version, ver.ocr_engine = summary.parser, summary.parser_version, summary.ocr_engine
            ctx.check()
            tref_in = options.taxonomy_ref or settings.default_taxonomy
            label: str | None = None
            if tref_in and "classify" not in options.skip:
                _progress(run_id, "classify", 1, 4)
                tref, tmodel, tid = _resolve("taxonomy", tref_in, project["id"])
                copts = options.classify or settings.classify
                classification = await classify_engine.run_classification(doc, tmodel, tref, tid, copts, ctx, extraction=None, parse_hash=summary.parse_hash, document_id=d["id"], project_id=project["id"])
                classification.document_id, classification.parse_hash = d["id"], summary.parse_hash
                ver.taxonomy_ref, ver.local_classifier_version = tref, classify_engine.local_model_version(tid)
                label = classification.labels[0].label if classification.labels and not classification.unknown else None
                store.update_document(d["id"], labels=[x.label for x in classification.labels])
            ctx.check()
            sref_in = _pick_schema(options, settings, label)
            if sref_in and "extract" not in options.skip:
                _progress(run_id, "extract", 2, 4)
                sref, smodel, _ = _resolve("schema", sref_in, project["id"])
                eopts = options.extract or settings.extract
                extraction = await extract_engine.run_extraction(doc, smodel, sref, eopts, ctx, project_id=project["id"], document_id=d["id"], parse_hash=summary.parse_hash)
                extraction.document_id, extraction.parse_hash = d["id"], summary.parse_hash
                ver.schema_ref = sref
            ctx.check()
            pref_in = options.policy_ref or settings.default_policy
            if pref_in and "decide" not in options.skip:
                _progress(run_id, "decide", 3, 4)
                pref, pmodel, _ = _resolve("policy", pref_in, project["id"])
                pii_report = await pii.scan_document_async(doc) if decide_facts.policy_reads_pii(pmodel) else None
                facts = decide_facts.build(doc, d, classification, extraction, pii_report)
                decision = await decide_engine.run_decision(pmodel, pref, facts, ctx, dry_run=options.dry_run, project_id=project["id"], document_id=d["id"], run_id=run_id, options={})
                ver.policy_ref = pref
        models = sorted({m for m in [extraction.model if extraction else None, classification.model if classification else None, decision.llm.get("model") if decision and decision.llm else None] if m})
        ver.model, ver.models = (models[0] if models else None), models
        ver.settings_hash = _hash(_dump(options, "wait", "reuse"))
        ver.options = {**ver.options, "process": options.model_dump(exclude={"parse"})}
        ctx.usage.total_ms = int((time.perf_counter() - t0) * 1000)
        reviews = decision.review_item_ids if decision else []
        needs_review = bool(reviews) or bool((extraction and extraction.needs_review) or (classification and classification.needs_review))
        status = "needs_review" if needs_review else "succeeded"
        _finish(run_id, status, usage=ctx.usage, classification=classification, extraction=extraction, decision=decision, versions=ver, parse_hash=summary.parse_hash, cache=cache,
                review_item_ids=reviews, cache_key=key)
        row = store.get_run(run_id)
        run = _run_record(row)  # type: ignore[arg-type]
        if options.persist and settings.write_results and not options.dry_run:
            try:
                await results_table.append_result(project, settings, d, run)
            except Exception as e:  # noqa: BLE001 - a results-table problem is reported, it does not fail the processed document
                log.warning("docintel: results table write failed: %s", e)
                ctx.warn(f"The results table could not be written: {e}")
        _audit("docintel.process", "docintel-project", project["id"], project["name"], {"run": run_id, "document": d["id"], "status": status, "schema": ver.schema_ref.name if ver.schema_ref else None,
                                                                                          "taxonomy": ver.taxonomy_ref.name if ver.taxonomy_ref else None,
                                                                                          "policy": ver.policy_ref.name if ver.policy_ref else None, "outcome": decision.outcome if decision else None})
        _notify("docintel.review_needed" if needs_review else "docintel.completed", project, d, run_id, decision)
        return run
    except BaseException as e:
        if run_id:
            _fail(run_id, e)
        if not isinstance(e, Cancelled):
            _notify("docintel.failed", project, d, run_id, None, wrap(e))
        raise


def _notify(event: str, project: dict[str, Any], d: dict[str, Any], run_id: str, decision: DecisionResult | None, err: DocIntelError | None = None) -> None:
    who = access.username()
    titles = {"docintel.completed": "Document processed", "docintel.review_needed": "Document needs review", "docintel.failed": "Document processing failed"}
    body = f"{d['filename']} in {project['name']}" + (f": {err.message}" if err else (f". Outcome: {decision.outcome}" if decision else ""))
    notify.emit(event, {"title": titles[event], "body": body, "url": f"/docintel/{project['id']}/documents/{d['id']}?run={run_id}", "owner": who, "project_id": project["id"], "document_id": d["id"],
                        "run_id": run_id, **({"code": err.code} if err else {})})


def _dump(options: ProcessOptions, *exclude: str) -> dict[str, Any]:
    """The options as they are stored and hashed, without the keys in `exclude`: the password of a protected PDF is never part of them."""
    return options.model_dump(exclude={**dict.fromkeys(exclude, True), "parse": {"password": True}})


INLINE_MAX_TEXT_BYTES = 64 * 1024  # a text, CSV or Office file above this is queued, whatever its page count


def _inline(d: dict[str, Any], lim: config.Limits) -> bool:
    """Whether `process` runs while the request waits. Pages bound the work of a PDF or a scan; a text, CSV or Office file counts as one page however large it is, and a model reads
    it in windows, so its size bounds the work instead."""
    if (d["pages"] or 1) > lim.inline_max_pages:
        return False
    return d["mime"] == "application/pdf" or d["mime"].startswith("image/") or d["size"] <= INLINE_MAX_TEXT_BYTES


async def process(ref: DocInput, project_id: str, options: ProcessOptions | None = None, *, batch_id: str | None = None, cancel: threading.Event | None = None) -> RunRecord:
    """End to end: parse (cached) -> classify -> extract -> decide, as one recorded run, using the project's defaults unless `options` override them.
    Returns the finished `RunRecord` for small documents; with `options.wait=False`, or a document above the workspace's inline page limit (or a text file above `INLINE_MAX_TEXT_BYTES`), returns the run
    in status `queued` after starting it in the background (poll `get_run` or `stream_run`). An identical earlier run (same content, versions and options) is returned instead of running again when `options.reuse`."""
    options = options or ProcessOptions()
    project, settings = _need_run(project_id)
    d, _, _ = await _resolve_doc(ref, project_id)
    lim = config.limits(settings)
    inline = _inline(d, lim) if options.wait is None else options.wait
    key = _hash("process", d["sha256"], settings.model_dump(exclude={"max_file_mb", "max_pages", "retention_days", "encrypt_at_rest"}), _dump(options, "wait", "reuse", "persist", "store_run"),
                _models_for_cache(None), PROMPT_TEMPLATE_VERSION, _engine_versions("extractor", "rules", "llm"), _engine_versions("classifier", "llm", "embedding", "local"),
                _engine_versions("decision", "rules"))
    if options.reuse and not options.dry_run:
        hit = store.find_cached_run(key)
        if hit and hit["kind"] == "process":
            run = _run_record(hit)
            run.cache = {**run.cache, "result": True}
            run.usage = Usage(cache_hits=1)
            return run
    run_id = _begin("process", project_id, d["id"], _dump(options), batch_id, status="running" if inline else "queued")
    cev = cancel or threading.Event()
    _CANCEL[run_id] = cev
    ctx = _ctx(project_id, settings, run_id, cev)
    if inline:
        try:
            return await _process_core(run_id, d, project, settings, options, ctx, key)
        finally:
            _CANCEL.pop(run_id, None)

    async def _bg() -> None:
        try:
            store.update_run(run_id, status="running", started_at=_now())
            await _process_core(run_id, d, project, settings, options, ctx, key)
        except BaseException as e:  # noqa: BLE001 - recorded on the run by _process_core
            if not (isinstance(e, (Cancelled, asyncio.CancelledError)) or (isinstance(e, DocIntelError) and e.code == "cancelled")):
                diagnostics.capture("background", e, source="docintel.parse", group=f"project:{project_id}", context={"project_id": project_id, "run_id": run_id, "document_id": d["id"]})
            if not isinstance(e, (DocIntelError, Cancelled)):
                log.exception("docintel run %s failed", run_id)
        finally:
            _CANCEL.pop(run_id, None)
            _TASKS.pop(run_id, None)

    _TASKS[run_id] = runtime.spawn(_bg())
    return _run_record(store.get_run(run_id))  # type: ignore[arg-type]


async def ingest(project_id: str, *, filename: str, data: bytes, metadata: dict[str, Any] | None = None, options: ProcessOptions | None = None) -> RunRecord:
    """The inbound endpoint's behaviour: store the file and start `process` without waiting (event-driven ingestion from a webhook or a mail gateway)."""
    rec = await add_document(project_id, filename=filename, data=data, source={"kind": "inbound"}, metadata=metadata)
    opts = (options or ProcessOptions()).model_copy(update={"wait": False})
    return await process(rec.id, project_id, opts)


# ====================================================================== review, evaluation, batches, retention (thin, permission-checked delegations)

MAX_QUEUE_ASSIGNEES = 100


def _queue_links(project_id: str, queue_id: str | None, assignees: list[str] | None, escalation_queue: str | None, current: list[str] | None = None) -> list[str] | None:
    """Checks what a queue points to and returns the assignees to store (trimmed, without repeats, in order). A person newly named must be an active user, so new items are never
    assigned to nobody; names the queue already holds stay (a person who left can still be removed). The escalation queue is another queue of the same project."""
    if escalation_queue:
        if escalation_queue == queue_id:
            raise DocIntelError("invalid_input", "A queue cannot escalate to itself")
        target = store.get_queue(escalation_queue)
        if not target or target["project_id"] != project_id:
            raise DocIntelError("not_found", f"The escalation queue '{escalation_queue}' does not exist in this project")
    if assignees is None:
        return None
    from app.docintel import review

    people = list(dict.fromkeys(a.strip() for a in assignees if a.strip()))
    if len(people) > MAX_QUEUE_ASSIGNEES:
        raise DocIntelError("invalid_input", f"A queue can have at most {MAX_QUEUE_ASSIGNEES} assignees")
    held = set(current or [])
    return list(dict.fromkeys(p if p in held else review.resolve_user(p) for p in people))


def create_queue(body: QueueIn) -> QueueRecord:
    _need_edit(body.project_id)
    assignees = _queue_links(body.project_id, None, body.assignees, body.escalation_queue)
    try:
        row = store.create_queue(body.project_id, body.name, body.description, body.sla_hours, body.default_priority, assignees or [], body.escalation_queue, access.username())
    except store.Conflict as e:
        raise DocIntelError("conflict", str(e)) from e
    _audit("docintel.queue.create", access.QUEUE, row["id"], row["name"])
    access.created(access.QUEUE, row["id"])
    return QueueRecord(**row)


def _queue(queue_id: str, need: str, perm: str) -> dict[str, Any]:
    access.require_perm(perm)
    q = store.get_queue(queue_id)
    if not q:
        raise DocIntelError("not_found", f"Queue {queue_id} does not exist")
    _project(q["project_id"], "CAN_VIEW" if need == "CAN_VIEW" else "CAN_RUN" if need == "CAN_REVIEW" else "CAN_EDIT", perm)
    access.require_level(access.QUEUE, queue_id, need)
    return q


def get_queue(queue_id: str) -> QueueRecord:
    return QueueRecord(**_queue(queue_id, "CAN_VIEW", "docintel.read"))


def list_queues(project_id: str) -> list[QueueRecord]:
    _project(project_id)
    return [QueueRecord(**q) for q in store.list_queues(project_id) if access.can(access.QUEUE, q["id"], "CAN_VIEW")]


def update_queue(queue_id: str, **changes: Any) -> QueueRecord:
    q = _queue(queue_id, "CAN_MANAGE", "docintel.manage")
    nullable = ("sla_hours", "escalation_queue")  # an explicit null clears these two; the others keep their value when null
    allowed = {k: v for k, v in changes.items() if k in ("name", "description", "sla_hours", "default_priority", "assignees", "escalation_queue") and (v is not None or k in nullable)}
    if "assignees" in allowed or allowed.get("escalation_queue"):
        checked = _queue_links(q["project_id"], queue_id, allowed.get("assignees"), allowed.get("escalation_queue"), q["assignees"])
        if checked is not None:
            allowed["assignees"] = checked
    try:
        out = store.update_queue(queue_id, **allowed)
    except store.Conflict as e:
        raise DocIntelError("conflict", str(e)) from e
    _audit("docintel.queue.update", access.QUEUE, queue_id, q["name"], {"changed": sorted(allowed)})
    return QueueRecord(**out)


def delete_queue(queue_id: str) -> dict[str, Any]:
    """Deletes a queue with its items. Refused while it is the project's default queue; queues that escalate to it lose that link."""
    q = _queue(queue_id, "CAN_MANAGE", "docintel.manage")
    project = store.get_project(q["project_id"])
    if project and ProjectSettings.model_validate(project["settings"]).default_queue == queue_id:
        raise DocIntelError("conflict", f"The queue '{q['name']}' is the default queue of this project. Change the default queue in the project settings first.")
    store.delete_queue(queue_id)
    access.forget(access.QUEUE, queue_id)
    _audit("docintel.queue.delete", access.QUEUE, queue_id, q["name"])
    return {"deleted": queue_id}


def list_review_items(project_id: str, *, queue_id: str | None = None, status: str | None = None, assignee: str | None = None, document_id: str | None = None,
                      overdue: bool | None = None, priority: str | None = None, open_only: bool = False, mine: bool = False, limit: int = 50,
                      offset: int = 0, after: tuple[str, list[Any]] | None = None) -> tuple[list[ReviewItem], int]:
    _project(project_id)
    if queue_id:
        _queue(queue_id, "CAN_VIEW", "docintel.read")
        visible = None  # the queue is checked above: every item of it may be shown
    else:  # the queues the caller may not view are left out in SQL, so a page is never short and the total never counts their items
        visible = [q["id"] for q in store.list_queues(project_id) if access.can(access.QUEUE, q["id"], "CAN_VIEW")]
    rows, total = store.list_review_items(queue_id=queue_id, project_id=project_id, status=status, assignee=access.username() if mine else assignee, document_id=document_id,
                                          overdue=overdue, priority=priority, open_only=open_only, limit=limit, offset=offset, queue_ids=visible, after=after)
    extras = store.review_extras(rows)
    return [ReviewItem(**{**r, **extras[r["id"]]}) for r in rows], total


def get_review_item(item_id: str) -> tuple[ReviewItem, list[dict[str, Any]]]:
    it = store.get_review_item(item_id)
    if not it:
        raise DocIntelError("not_found", f"Review item {item_id} does not exist")
    _queue(it["queue_id"], "CAN_VIEW", "docintel.read")
    return ReviewItem(**{**it, **store.review_extras([it])[it["id"]]}), store.list_review_actions(item_id)


async def review_action(item_id: str, body: ReviewActionIn) -> ReviewItem:
    """Accept, correct (values or labels), reject, escalate, assign, comment or reopen. `expected_version` is the optimistic-concurrency token (409 `version_conflict` when stale).
    Corrections are written as training examples (labels), field feedback (calibration) and evaluation examples. Needs `docintel.run` and CAN_REVIEW on the queue."""
    it = store.get_review_item(item_id)
    if not it:
        raise DocIntelError("not_found", f"Review item {item_id} does not exist")
    _queue(it["queue_id"], "CAN_REVIEW", "docintel.run")
    from app.docintel import review
    out = await review.act(item_id, body, access.username())
    _audit("docintel.review." + body.action, access.QUEUE, it["queue_id"], item_id, {"document": it["document_id"], "field": body.field, "labels": body.labels})
    return out


async def run_evaluation(set_id: str, req: EvalRunIn) -> EvalRunRecord:
    """Starts an evaluation run of the set in the background and returns it (status queued/running); poll `get_eval_run`."""
    es = store.get_eval_set(set_id)
    if not es:
        raise DocIntelError("not_found", f"Evaluation set {set_id} does not exist")
    _project(es["project_id"], "CAN_RUN", "docintel.run")
    from app.docintel import evaluation
    rec = await evaluation.start_run(set_id, req, access.username())
    _audit("docintel.eval.run", "docintel-project", es["project_id"], es["name"], {"run": rec.id})
    return rec


async def start_batch(body: BatchIn) -> BatchRecord:
    _need_run(body.project_id)
    from app.docintel import batch
    rec = await batch.start(body, access.username())
    _audit("docintel.batch.start", "docintel-project", body.project_id, rec.name or rec.id, {"batch": rec.id, "source": body.source.kind})
    return rec


def recover() -> dict[str, int]:
    """At server start: stored taxonomies are migrated, runs and evaluations left running by the previous process are marked interrupted; batches with `auto_resume` continue."""
    configs.migrate_unknown_labels()
    n = store.mark_interrupted(_PID)
    e = store.mark_interrupted_evals(_PID)
    from app.docintel import batch
    b = batch.recover()
    return {"runs_interrupted": n, "evaluations_interrupted": e, "batches_resumed": b}


def meta() -> dict[str, Any]:
    """What the UI needs to build forms: registered engines, supported types, effective limits, model availability and the external-model switch."""
    access.require_perm("docintel.read")
    from app.docintel.parse import inputs
    adapter = registry.get("model_adapter", "gateway")
    lim = config.limits()
    try:
        chat = adapter.candidates("chat")
    except DocIntelError as e:
        chat = []
        chat_error = e.message
    else:
        chat_error = None
    return {"engines": registry.describe(), "formats": inputs.SUPPORTED, "limits": {"max_file_bytes": lim.max_file_bytes, "max_pages": lim.max_pages, "inline_max_pages": lim.inline_max_pages,
                                                                              "parse_timeout_seconds": lim.parse_timeout_seconds, "workers": lim.workers},
            "models": {"chat": chat, "chat_error": chat_error, "embedding_available": adapter.available("embedding"), "allow_external": config.allow_external_models()},
            "schema_versions": SCHEMA_VERSIONS, "prompt_template_version": PROMPT_TEMPLATE_VERSION}


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def run_sync(coro: Any, timeout: float | None = None) -> Any:
    """Runs any coroutine of this module from synchronous code (SQL functions, scripts, tools in worker threads), as the caller. `service.run_sync(service.parse(...))`."""
    return runtime.run_sync(coro, timeout)


# ====================================================================== evaluation sets and runs

def _eval_set(set_id: str, need: str = "CAN_VIEW", perm: str = "docintel.read") -> dict[str, Any]:
    es = store.get_eval_set(set_id)
    if not es:
        raise DocIntelError("not_found", f"Evaluation set {set_id} does not exist")
    _project(es["project_id"], need, perm)
    return es


def _eval_record(es: dict[str, Any]) -> EvalSetRecord:
    return EvalSetRecord(**es)


def create_eval_set(body: EvalSetIn) -> EvalSetRecord:
    """A labeled set of documents with expected fields and labels. Needs `docintel.manage` and CAN_EDIT on the project."""
    _need_edit(body.project_id)
    for kind, ref in (("schema", body.schema_ref), ("taxonomy", body.taxonomy_ref)):
        if ref is not None:
            _resolve(kind, ref, body.project_id)
    for ex in body.examples:
        _own_document(ex.document_id, body.project_id)
    try:
        es = store.create_eval_set(body.project_id, body.name, body.description, body.schema_ref.model_dump() if body.schema_ref else None,
                                   body.taxonomy_ref.model_dump() if body.taxonomy_ref else None, json.loads(body.thresholds.model_dump_json()), False, access.username())
    except store.Conflict as e:
        raise DocIntelError("conflict", str(e)) from e
    for ex in body.examples:
        store.upsert_eval_example(es["id"], ex.document_id, ex.expected_fields, ex.expected_labels, ex.notes)
    _audit("docintel.eval.create", "docintel-project", body.project_id, es["name"], {"set": es["id"], "examples": len(body.examples)})
    return _eval_record(store.get_eval_set(es["id"]))  # type: ignore[arg-type]


def _own_document(document_id: str, project_id: str) -> dict[str, Any]:
    d = store.get_document(document_id)
    if not d or d["project_id"] != project_id:
        raise DocIntelError("not_found", f"Document {document_id} is not in this project")
    return d


def get_eval_set(set_id: str) -> tuple[EvalSetRecord, list[dict[str, Any]]]:
    es = _eval_set(set_id)
    return _eval_record(es), store.list_eval_examples(set_id)


def list_eval_sets(project_id: str) -> list[EvalSetRecord]:
    _project(project_id)
    return [_eval_record(e) for e in store.list_eval_sets(project_id)]


def update_eval_set(set_id: str, *, name: str | None = None, description: str | None = None, schema_ref: ConfigRef | None = None, taxonomy_ref: ConfigRef | None = None,
                    thresholds: Any = None) -> EvalSetRecord:
    es = _eval_set(set_id, "CAN_EDIT", "docintel.manage")
    cols: dict[str, Any] = {k: v for k, v in (("name", name), ("description", description)) if v is not None}
    for key, kind, ref in (("schema_ref", "schema", schema_ref), ("taxonomy_ref", "taxonomy", taxonomy_ref)):
        if ref is not None:
            _resolve(kind, ref, es["project_id"])
            cols[key] = ref.model_dump()
    if thresholds is not None:
        cols["thresholds"] = json.loads(thresholds.model_dump_json())
    try:
        out = store.update_eval_set(set_id, **cols)
    except store.Conflict as e:
        raise DocIntelError("conflict", str(e)) from e
    _audit("docintel.eval.update", "docintel-project", es["project_id"], out["name"], {"set": set_id, "changed": sorted(cols)})
    return _eval_record(out)


def delete_eval_set(set_id: str) -> dict[str, Any]:
    es = _eval_set(set_id, "CAN_EDIT", "docintel.manage")
    store.delete_eval_set(set_id)
    _audit("docintel.eval.delete", "docintel-project", es["project_id"], es["name"], {"set": set_id})
    return {"deleted": set_id}


def add_eval_examples(set_id: str, examples: list[Any]) -> EvalSetRecord:
    """Adds or replaces examples (one per document)."""
    es = _eval_set(set_id, "CAN_EDIT", "docintel.manage")
    for ex in examples:
        _own_document(ex.document_id, es["project_id"])
        store.upsert_eval_example(set_id, ex.document_id, ex.expected_fields, ex.expected_labels, ex.notes)
    _audit("docintel.eval.examples", "docintel-project", es["project_id"], es["name"], {"set": set_id, "added": len(examples)})
    return _eval_record(store.get_eval_set(set_id))  # type: ignore[arg-type]


def remove_eval_example(set_id: str, document_id: str) -> dict[str, Any]:
    es = _eval_set(set_id, "CAN_EDIT", "docintel.manage")
    store.delete_eval_example(set_id, document_id)
    _audit("docintel.eval.examples", "docintel-project", es["project_id"], es["name"], {"set": set_id, "removed": document_id})
    return {"removed": document_id}


def list_eval_runs(set_id: str | None = None, project_id: str | None = None, limit: int = 50, offset: int = 0, after: tuple[str, list[Any]] | None = None) -> tuple[list[EvalRunRecord], int]:
    if set_id:
        es = _eval_set(set_id)
        project_id = es["project_id"]
    elif project_id:
        _project(project_id)
    else:
        raise DocIntelError("invalid_input", "Give a set or a project")
    rows, total = store.list_eval_runs(set_id, project_id, True, limit, offset, after)
    return [EvalRunRecord.model_validate(r) for r in rows], total


def get_eval_run(run_id: str) -> EvalRunRecord:
    row = store.get_eval_run(run_id)
    if not row:
        raise DocIntelError("not_found", f"Evaluation run {run_id} does not exist")
    _project(row["project_id"])
    return EvalRunRecord.model_validate(row)


def cancel_eval_run(run_id: str) -> EvalRunRecord:
    row = store.get_eval_run(run_id)
    if not row:
        raise DocIntelError("not_found", f"Evaluation run {run_id} does not exist")
    _need_run(row["project_id"])
    from app.docintel import evaluation
    evaluation.cancel(run_id)
    _audit("docintel.eval.cancel", "docintel-project", row["project_id"], run_id)
    return get_eval_run(run_id)


def gate_eval_run(run_id: str, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Pass/fail of a finished evaluation against the set's thresholds (optionally overridden for this check). Suitable as a CI gate: the REST route can turn a failure into HTTP 412."""
    rec = get_eval_run(run_id)
    from app.docintel import evaluation
    return evaluation.gate_run(rec.id, overrides)


def compare_eval_runs(a: str, b: str) -> dict[str, Any]:
    ra, rb = get_eval_run(a), get_eval_run(b)
    if ra.project_id != rb.project_id:
        raise DocIntelError("invalid_input", "Both runs must belong to the same project")
    from app.docintel import evaluation
    return evaluation.compare_runs(a, b)


# ====================================================================== batches

def _batch(batch_id: str, need: str = "CAN_VIEW", perm: str = "docintel.read") -> dict[str, Any]:
    b = store.get_batch(batch_id)
    if not b:
        raise DocIntelError("not_found", f"Batch {batch_id} does not exist")
    _project(b["project_id"], need, perm)
    return b


def get_batch(batch_id: str) -> BatchRecord:
    from app.docintel import batch
    return batch.record(_batch(batch_id))


def list_batches(project_id: str, status: str | None = None, limit: int = 50, offset: int = 0, after: tuple[str, list[Any]] | None = None) -> tuple[list[BatchRecord], int]:
    from app.docintel import batch
    _project(project_id)
    rows, total = store.list_batches(project_id, status, limit, offset, after)
    return [batch.record(r) for r in rows], total


def list_batch_items(batch_id: str, status: str | None = None, limit: int = 100, offset: int = 0, after_id: int | None = None) -> tuple[list[Any], int]:
    from app.docintel.models import BatchItem
    _batch(batch_id)
    rows, total = store.list_batch_items(batch_id, status, limit, offset, after_id)
    return [BatchItem.model_validate(r) for r in rows], total


def batch_action(batch_id: str, action: str) -> BatchRecord:
    """`cancel`, `pause`, `resume` or `retry` (requeue failed items)."""
    b = _batch(batch_id, "CAN_RUN", "docintel.run")
    from app.docintel import batch
    fn = {"cancel": batch.cancel, "pause": batch.pause, "resume": batch.resume, "retry": batch.retry_failed}.get(action)
    if fn is None:
        raise DocIntelError("invalid_input", f"Unknown batch action '{action}'")
    fn(batch_id)
    _audit(f"docintel.batch.{action}", "docintel-project", b["project_id"], b["name"] or batch_id, {"batch": batch_id})
    return get_batch(batch_id)


# ====================================================================== classifier training, calibration, schema suggestion, corrections

def _taxonomy_cfg(taxonomy_id: str, need: str, perm: str) -> dict[str, Any]:
    return _cfg(taxonomy_id, "taxonomy", need, perm)


async def train_classifier(taxonomy_id: str, algorithm: str = "auto", activate: bool = True) -> Any:
    """Trains the local classifier from the taxonomy's reviewed examples (cross-validated, versioned). Needs `docintel.run` and CAN_USE on the taxonomy."""
    cfg = _taxonomy_cfg(taxonomy_id, "CAN_USE", "docintel.run")
    from app.docintel.classify import engine as classify_engine
    with observability.operation("train"):
        rec = await classify_engine.train(taxonomy_id, access.username(), algorithm=algorithm, activate=activate)
    _audit("docintel.taxonomy.train", access.TAXONOMY, taxonomy_id, cfg["name"], {"model": rec.id, "version": rec.version, "cv_accuracy": rec.metrics.get("cv_accuracy"), "active": rec.active})
    return rec


def classifier_overview(taxonomy_id: str, days: int = 30) -> dict[str, Any]:
    cfg = _taxonomy_cfg(taxonomy_id, "CAN_VIEW", "docintel.read")
    from app.docintel.classify import engine as classify_engine
    models = [m for m in store.list_classifier_models(taxonomy_id)]
    return {"taxonomy": {"id": taxonomy_id, "name": cfg["name"]}, "models": models, "active": next((m for m in models if m["active"]), None),
            "training_examples": store.count_training_examples(taxonomy_id), "label_counts": store.label_counts(taxonomy_id), "drift": classify_engine.drift_report(taxonomy_id, days)}


def activate_classifier(taxonomy_id: str, model_id: str) -> dict[str, Any]:
    cfg = _taxonomy_cfg(taxonomy_id, "CAN_EDIT", "docintel.manage")
    try:
        store.activate_classifier_model(taxonomy_id, model_id)
    except store.NotFound as e:
        raise DocIntelError("not_found", str(e)) from e
    _audit("docintel.taxonomy.activate", access.TAXONOMY, taxonomy_id, cfg["name"], {"model": model_id})
    return {"active": model_id}


def drift(taxonomy_id: str, days: int = 30) -> dict[str, Any]:
    _taxonomy_cfg(taxonomy_id, "CAN_VIEW", "docintel.read")
    from app.docintel.classify import engine as classify_engine
    return classify_engine.drift_report(taxonomy_id, days)


def list_training_examples(taxonomy_id: str, limit: int = 50, offset: int = 0, q: str | None = None, label: str | None = None,
                           after: tuple[str, list[Any]] | None = None) -> tuple[list[dict[str, Any]], int]:
    """Reviewed examples of a taxonomy (text cut to 600 characters). `q` filters by a substring of the text, `label` by an exact label path; `total` is the filtered count."""
    _taxonomy_cfg(taxonomy_id, "CAN_VIEW", "docintel.read")
    rows = store.list_training_examples(taxonomy_id, limit, offset, q, label, after)
    return [{"id": r["id"], "document_id": r["document_id"], "labels": r["labels"], "text": r["text"][:600], "source": r["source"], "created_by": r["created_by"],
             "created_at": r["created_at"]} for r in rows], store.count_training_examples(taxonomy_id, q, label)


def import_training_examples(taxonomy_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Adds reviewed (text, labels) pairs to a taxonomy's training data (a bulk import of existing labeled data). Labels must be leaf labels of the taxonomy."""
    cfg = _taxonomy_cfg(taxonomy_id, "CAN_EDIT", "docintel.manage")
    from app.docintel.classify import taxonomy as classify_taxonomy
    tax = configs.parse_body("taxonomy", store.get_version(taxonomy_id)["body"])  # type: ignore[index]
    leaves = {leaf.path for leaf in classify_taxonomy.flatten(tax)}
    added = replaced = 0
    for it in items[:5000]:
        labels = [str(x) for x in it.get("labels") or []]
        text = str(it.get("text") or "").strip()
        if not text or not labels or any(x not in leaves for x in labels):
            raise DocIntelError("invalid_input", "Every item needs text and labels that are labels of the taxonomy", details={"unknown": [x for x in labels if x not in leaves]})
        new = store.add_training_example(cfg["project_id"] or "", taxonomy_id, None, labels, text, hashlib.sha256(text.encode()).hexdigest(), "import", access.username())
        added, replaced = added + int(new), replaced + int(not new)
    _audit("docintel.taxonomy.import", access.TAXONOMY, taxonomy_id, cfg["name"], {"added": added, "replaced": replaced})
    return {"added": added, "replaced": replaced, "total": store.count_training_examples(taxonomy_id)}


def calibration(schema_id: str) -> CalibrationState:
    cfg = _cfg(schema_id, "schema", "CAN_VIEW", "docintel.read")
    counts: dict[str, int] = {}
    for f in store.list_field_feedback(schema_id):
        counts[f["field"]] = counts.get(f["field"], 0) + 1
    return CalibrationState(schema_id=schema_id, schema_name=cfg["name"], calibrators=store.get_calibrators(schema_id), feedback_counts=counts)


def calibrate_schema(schema_id: str) -> CalibrationRun:
    cfg = _cfg(schema_id, "schema", "CAN_EDIT", "docintel.manage")
    from app.docintel.extract.calibration import Calibrator
    out = CalibrationRun(**Calibrator().fit(schema_id))
    _audit("docintel.schema.calibrate", access.SCHEMA, schema_id, cfg["name"], {"fitted": sorted(out.fitted), "skipped": sorted(out.skipped)})
    return out


async def suggest_schema(project_id: str, ref: DocInput, instructions: str = "") -> dict[str, Any]:
    """Proposes an extraction schema from a sample document (fields a person would want from it, with types and descriptions). Sends the text to a model, through the same
    gates as extraction. Returns the body for `create_config("schema", ...)` after the person reviews it."""
    d, pid, settings = await _resolve_doc(ref, project_id)
    ctx = _ctx(pid, settings, None)
    doc, _summary, _cached = await _parse_core(d, _effective_parse(None, settings), settings, ctx)
    from app.docintel import suggest
    with observability.operation("suggest"):
        out = await suggest.suggest_schema(doc, instructions, ctx)
    _audit("docintel.schema.suggest", "docintel-document", d["id"], d["filename"], {"model": out.get("model"), "fields": len(out["body"]["fields"])})
    return out


async def record_corrections(document_id: str, *, run_id: str | None = None, corrections: dict[str, Any] | None = None, labels: list[str] | None = None,
                             taxonomy_id: str | None = None, comment: str = "") -> dict[str, Any]:
    """Corrections made outside a review queue (the document viewer): same training, calibration and evaluation data as a review action. Needs `docintel.run` and CAN_RUN on the project."""
    d = store.get_document(document_id)
    if not d or not d["project_id"]:
        raise DocIntelError("not_found", f"Document {document_id} does not exist")
    _need_run(d["project_id"])
    if not corrections and not labels:
        raise DocIntelError("invalid_input", "Give corrected fields or labels")
    from app.docintel import review
    out = await review.record_corrections(d["project_id"], document_id, access.username(), run_id=run_id, corrections=corrections, labels=labels, taxonomy_id=taxonomy_id, comment=comment)
    _audit("docintel.correction", "docintel-document", document_id, d["filename"], {"fields": sorted(corrections or {}), "labels": labels})
    return out


# ====================================================================== retention, statistics, results, watchers, tables

def _purge_scope(project_id: str | None) -> None:
    """Retention reaches documents and results for good: CAN_MANAGE on the project it names, administrator rights when it names none."""
    if project_id:
        _project(project_id, "CAN_MANAGE", "docintel.manage")
    elif not access.is_admin():
        raise DocIntelError("forbidden", "Purging across projects is for administrators. Name a project you manage.")


def retention_preview(project_id: str | None = None, older_than_days: int | None = None, document_ids: list[str] | None = None) -> dict[str, Any]:
    _purge_scope(project_id)
    from app.docintel import retention
    return retention.preview(project_id, older_than_days, document_ids, count_rows=False)


async def retention_purge(*, project_id: str | None = None, document_ids: list[str] | None = None, older_than_days: int | None = None, include_results: bool = True, confirm: str = "") -> dict[str, Any]:
    """Purges documents, parsed models and (with `include_results`) results, leaving tombstones. `confirm` must equal the string `retention_preview` returned (`purge <n> documents`).
    A purge of one project needs CAN_MANAGE on it; a purge across projects is for administrators only."""
    _purge_scope(project_id)
    from app.docintel import retention

    rows = await asyncio.to_thread(retention.select, project_id, older_than_days, document_ids)
    expected = retention.confirmation_for(len(rows))
    if confirm != expected:
        raise DocIntelError("confirm_required", f"Type '{expected}' to confirm", details={"expected": expected, "documents": len(rows)})
    done = {"documents": 0, "bytes": 0}
    for r in rows:
        out = await retention.purge_document(r["id"], include_results=include_results)
        done["documents"] += 1
        done["bytes"] += int(out.get("bytes", 0))
    _audit("docintel.retention.purge", "docintel-project", project_id or "", project_id or "workspace", {**done, "include_results": include_results})
    return done


def stats(project_id: str | None = None, days: int = 30) -> dict[str, Any]:
    """Counts for one project, or for the whole workspace when no project is named: that needs administrator rights or sight of every project, because the figures add up runs
    of projects the caller may not see."""
    if project_id:
        _project(project_id)
    else:
        access.require_perm("docintel.read")
        if not access.is_admin() and not all(access.can(access.PROJECT, r["id"], "CAN_VIEW") for r in store.list_projects()):
            raise DocIntelError("forbidden", "Workspace-wide statistics are for administrators and people who can see every project. Give a project.")
    from app.docintel import stats as stats_mod
    return stats_mod.stats(project_id, max(1, min(days, 365)))


async def read_results(project_id: str, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """Rows of the project's results table, read through the governed SQL engine as the caller (row filters and masks apply)."""
    project, settings = _project(project_id)
    from app.docintel import results_table
    return await asyncio.to_thread(results_table.read_results, project, settings, limit, offset)


def create_watcher(project_id: str, *, path: str, pattern: str = "*", recursive: bool = True, wait_seconds: int = 10, options: ProcessOptions | None = None) -> dict[str, Any]:
    """Event-driven ingestion: a job with a file-arrival trigger on a volume folder whose task processes new files through the project."""
    project, _ = _need_edit(project_id)
    from app.docintel import watchers
    out = watchers.create_watcher(project_id, path, pattern, recursive, wait_seconds, _dump(options or ProcessOptions()), access.username())
    _audit("docintel.watcher.create", "docintel-project", project_id, project["name"], {"path": path, "job": out.get("job_id")})
    return out


def list_watchers(project_id: str) -> list[dict[str, Any]]:
    _project(project_id)
    from app.docintel import watchers
    return watchers.list_watchers(project_id)


def delete_watcher(project_id: str, job_id: int) -> dict[str, Any]:
    project, _ = _need_edit(project_id)
    from app.docintel import watchers
    watchers.delete_watcher(project_id, job_id)
    _audit("docintel.watcher.delete", "docintel-project", project_id, project["name"], {"job": job_id})
    return {"deleted": job_id}


async def table_rows(document_id: str, index: int, header: bool = True) -> list[dict[str, str]]:
    """Rows of the `index`-th table of a parsed document (list of dicts)."""
    doc = await load_parsed(document_id)
    try:
        return doc.table_rows(index, header)
    except IndexError as e:
        raise DocIntelError("not_found", str(e)) from e


def upload_limit(project_id: str) -> int:
    """The largest file, in bytes, the project accepts (the router stops reading an upload once it is exceeded)."""
    _, settings = _need_run(project_id)
    return config.limits(settings).max_file_bytes


def find_config_ref(kind: ConfigKind, ref: str, project_id: str | None = None) -> str:
    """`"<id>[@version]"` or a configuration NAME (in the project, else workspace-level) as an id reference. Used by tools and SQL functions that pass names."""
    if ref.startswith("cfg_"):
        return ref
    name, _, version = ref.partition("@")
    row = store.find_config(kind, name, project_id) or (store.find_config(kind, name, None) if project_id else None)
    if not row:
        raise DocIntelError("not_found", f"No {kind} named '{name}'" + (" in this project" if project_id else ""))
    return row["id"] + (f"@{version}" if version else "")


def source_of(value: str) -> DocumentSource:
    """A string as a `DocumentSource`: `http(s)://...` is a URL, anything else a catalog volume path (`catalog.schema.volume/relative/path`)."""
    return DocumentSource(kind="url", url=value) if value.lower().startswith(("http://", "https://")) else DocumentSource(kind="volume", path=value)
