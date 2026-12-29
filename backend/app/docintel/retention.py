# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Retention: removing documents and what was derived from them, on request and on schedule.

A purge is ordered and can be repeated: every step skips what is already gone, so a purge that stopped half way is finished by running it again.

    purge_document(id, remove_row=False, include_results=True)
        1. the original file, unless another live document row holds the same content (files are stored once per content hash)
        2. the parsed copies of that content (text, page images), under the same condition
        3. with include_results: what the system derived from the text. Run rows stay as an audit skeleton (status, usage, versions and errors) but lose their
           classification, extraction and decision; field feedback loses the values (confidence and correctness stay, calibration still works); review items lose
           their proposed and resolved payloads, their actions lose their payloads and items still waiting are closed; training examples and evaluation examples of
           the document are deleted; the document's rows in the project's results table are deleted
        4. the document row: kept as a tombstone (`status='purged'`, no blob, no parse, no error; name, hash and size stay for the audit trail), or deleted with
           `remove_row`, which also deletes the run rows of the document when results are included
    purge_project(id)      every document with its row, the project's classifier files and their rows, its results table (dropped when it is the default one),
                           then the project row, which removes configurations, runs, queues, review items, evaluation sets and batches with it
    purge_expired(...)     the documents whose `retention_until` has passed, with a tombstone; `start_scheduler()` runs it once an hour
    select / preview       what a purge request names, and what it would remove, without changing anything; `confirmation_for(n)` is the text to type

Not covered by a purge: classifier model files already trained from the document's text keep what a classifier keeps (a vocabulary and weights, not the text);
an audit log entry is written by the caller.
"""
import contextlib
import inspect
import logging
import threading
import time
from typing import Any, Iterator

from app import diagnostics
from app.agents.db import now_iso
from app.docintel import blobs, runtime
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import to_thread
from app.docintel.models import ProjectSettings
from app.stores import docintel as store
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")

INTERVAL_SECONDS = 3600
STARTUP_DELAY_SECONDS = 60
PREVIEW_DOCUMENTS = 200
_COUNT_TIMEOUT_SECONDS = 60.0

_scheduler_guard = threading.Lock()
_scheduler_started = False


def confirmation_for(n: int) -> str:
    """The text a person types to confirm purging `n` documents."""
    return f"purge {n} documents"


def _file_bytes(sha: str) -> int:
    total = 0
    for encrypted in (False, True):
        with contextlib.suppress(OSError):
            total += (store.root() / blobs.rel_path(sha, encrypted)).stat().st_size
    return total


def _settings(project: dict[str, Any] | None) -> ProjectSettings:
    return ProjectSettings.model_validate((project or {}).get("settings") or {})


# ====================================================================== one document

def _purge_files(document: dict[str, Any]) -> dict[str, Any]:
    """Step 1 and 2: the original file and the parsed copies, unless the content is still used by another live document."""
    sha = document["sha256"]
    out: dict[str, Any] = {"blob": {"removed": False, "shared": False, "bytes": 0}, "parses": {"removed": 0, "bytes": 0}, "warnings": []}
    if not sha:
        return out
    if store.blob_referenced(sha, document["id"]):
        out["blob"]["shared"] = True
        return out
    size = _file_bytes(sha)
    try:
        if blobs.delete_blob(sha, document["id"]):
            out["blob"].update(removed=True, bytes=size)
    except OSError as e:
        out["warnings"].append(f"The original file could not be removed: {e}")
    from app.docintel.parse import pipeline

    for row in store.parses_of_sha(sha):
        try:
            pipeline.purge_parse(row["parse_hash"])
            store.delete_parse(row["parse_hash"])
        except Exception as e:  # noqa: BLE001 - one parsed copy must not stop the others; the entry stays so a later purge retries it
            out["warnings"].append(f"A parsed copy could not be removed: {e}")
            continue
        out["parses"]["removed"] += 1
        out["parses"]["bytes"] += int(row.get("size_bytes") or 0)
    return out


def _scrub(document_id: str, remove_row: bool) -> dict[str, int]:
    counts = store.scrub_document_results(document_id)
    if remove_row:
        counts["runs"] = store.delete_runs_of_document(document_id)
    return counts


def _finish_row(document_id: str, remove_row: bool) -> None:
    if remove_row:
        store.delete_document(document_id)
    else:
        store.update_document(document_id, status="purged", blob_path=None, parse_hash=None, error=None)


async def _delete_result_rows(project_id: str | None, document_ids: list[str], warnings: list[str]) -> int:
    """Rows of the documents in the project's results table. Where the table or the function is not available the purge goes on and says so."""
    project = store.get_project(project_id) if project_id else None
    if project is None:
        return 0
    try:
        from app.docintel import results_table

        out = results_table.delete_document_rows(project, _settings(project), document_ids)
        return int(await out if inspect.isawaitable(out) else out or 0)
    except Exception as e:  # noqa: BLE001
        warnings.append(f"Rows of this document in the results table were not removed: {e}")
        return 0


async def _purge(document_id: str, remove_row: bool, scrub: bool, rows: bool) -> dict[str, Any]:
    document = store.get_document(document_id)
    if document is None:
        return {"document_id": document_id, "status": "not_found", "bytes": 0, "blob": {"removed": False, "shared": False, "bytes": 0}, "parses": {"removed": 0, "bytes": 0},
                "results": None, "results_rows": 0, "warnings": []}
    out = await to_thread(_purge_files, document)
    warnings: list[str] = out.pop("warnings")
    results = await to_thread(_scrub, document_id, remove_row) if scrub else None
    result_rows = await _delete_result_rows(document["project_id"], [document_id], warnings) if rows else 0
    await to_thread(_finish_row, document_id, remove_row)
    return {"document_id": document_id, "filename": document["filename"], "status": "removed" if remove_row else "purged", "bytes": out["blob"]["bytes"] + out["parses"]["bytes"],
            **out, "results": results, "results_rows": result_rows, "warnings": warnings}


async def purge_document(document_id: str, remove_row: bool = False, include_results: bool = True) -> dict[str, Any]:
    """Purges one document (see the module description for the order). Returns what was removed:
    `{document_id, filename, status: "purged" | "removed" | "not_found", bytes, blob: {removed, shared, bytes}, parses: {removed, bytes},
    results: {runs, field_feedback, review_items, training_examples, eval_examples} | None, results_rows, warnings: [..]}`.
    `blob.shared` means another live document holds the same content, so the file and its parsed copies stay. A document that does not exist is `not_found`."""
    return await _purge(document_id, remove_row, include_results, include_results)


# ====================================================================== one project

def _document_ids(project_id: str) -> list[str]:
    ids: list[str] = []
    while True:
        page, _ = store.list_documents(project_id, limit=500, offset=len(ids))
        if not page:
            return ids
        ids += [d["id"] for d in page]


def _config_ids(project_id: str, kind: str) -> list[str]:
    ids: list[str] = []
    while True:
        page, _ = store.list_configs(kind, project_id, include_shared=False, limit=500, offset=len(ids))
        if not page:
            return ids
        ids += [c["id"] for c in page]


def _remove_classifier_state(project_id: str) -> dict[str, int]:
    """Trained classifier files and rows of the project's taxonomies, and the calibration rows of its schemas, which no foreign key reaches."""
    files = 0
    for taxonomy_id in _config_ids(project_id, "taxonomy"):
        for model in store.list_classifier_models(taxonomy_id):
            if model.get("path"):
                blobs.delete_tree(model["path"])
                files += 1
        blobs.delete_tree(f"classifiers/{taxonomy_id}")
        store.delete_config_state(taxonomy_id)
    for schema_id in _config_ids(project_id, "schema"):
        store.delete_config_state(schema_id)
    return {"classifier_files": files}


async def _drop_results_table(project: dict[str, Any], settings: ProjectSettings, warnings: list[str]) -> str:
    """`dropped`, `absent`, `kept` or `failed`. A table the project was pointed at (`settings.results_table`) may hold other data, so it is kept and the project's
    rows are deleted per document instead; only the default table, which belongs to the project alone, is dropped."""
    if settings.results_table:
        return "kept"
    try:
        from app.docintel import results_table

        return "dropped" if await results_table.drop_table(project, settings) else "absent"
    except Exception as e:  # noqa: BLE001 - the purge goes on and says so
        warnings.append(f"The results table could not be dropped: {e}")
        return "failed"


async def purge_project(project_id: str) -> dict[str, Any]:
    """Removes the project with everything in it. Returns `{project_id, name, documents, bytes, blobs, parses, classifier_files, results_table:
    "dropped" | "absent" | "kept" | "failed", counts: <store.project_counts before the purge>, warnings: [..]}`."""
    project = store.get_project(project_id)
    if project is None:
        raise DocIntelError("not_found", f"Project {project_id} does not exist")
    settings = _settings(project)
    counts = store.project_counts(project_id)
    warnings: list[str] = []
    done = {"documents": 0, "bytes": 0, "blobs": 0, "parses": 0}
    for document_id in await to_thread(_document_ids, project_id):
        r = await _purge(document_id, remove_row=True, scrub=False, rows=bool(settings.results_table))  # the project row takes the derived rows with it
        done["documents"] += r["status"] == "removed"
        done["bytes"] += r["bytes"]
        done["blobs"] += r["blob"]["removed"]
        done["parses"] += r["parses"]["removed"]
        warnings += r["warnings"]
    classifiers = await to_thread(_remove_classifier_state, project_id)
    table = await _drop_results_table(project, settings, warnings)
    await to_thread(store.delete_project, project_id)
    return {"project_id": project_id, "name": project["name"], **done, **classifiers, "results_table": table, "counts": counts, "warnings": warnings}


# ====================================================================== what a request names

def select(project_id: str | None = None, older_than_days: int | None = None, document_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Every live (not purged) document a purge request names, as store rows. `document_ids` names documents (only those of `project_id` when given);
    `older_than_days` names documents created more than that many days ago; both together name the documents that match both; neither names the documents whose
    retention time has passed. Not limited in number: use it, not `preview`, to know what to purge."""
    if older_than_days is not None and older_than_days < 0:
        raise DocIntelError("invalid_input", "older_than_days cannot be negative")
    if document_ids is not None:
        rows = []
        for document_id in dict.fromkeys(document_ids):
            d = store.get_document(document_id)
            if d and d["status"] != "purged" and (not project_id or d["project_id"] == project_id):
                rows.append(d)
        return [d for d in rows if d["created_at"] < store.day_floor(older_than_days)] if older_than_days is not None else rows
    if older_than_days is not None:
        return store.documents_created_before(store.day_floor(older_than_days), project_id)
    return store.expired_documents(now_iso(), project_id)


def _count_result_rows(rows: list[dict[str, Any]], warnings: list[str]) -> int | None:
    """Rows of the selected documents in the results tables of their projects, None when that cannot be counted."""
    by_project: dict[str, list[str]] = {}
    for d in rows:
        if d["project_id"]:
            by_project.setdefault(d["project_id"], []).append(d["id"])
    total = 0
    try:
        from app.docintel import results_table

        for project_id, ids in by_project.items():
            project = store.get_project(project_id)
            if project is None:
                continue
            out = results_table.count_document_rows(project, _settings(project), ids)
            total += int(runtime.run_sync(out, _COUNT_TIMEOUT_SECONDS) if inspect.isawaitable(out) else out or 0)
    except Exception as e:  # noqa: BLE001
        warnings.append(f"Rows in the results table could not be counted: {e}")
        return None
    return total


def preview(project_id: str | None = None, older_than_days: int | None = None, document_ids: list[str] | None = None, *, count_rows: bool = True) -> dict[str, Any]:
    """What a purge of `select(...)` would remove, without changing anything: `{documents: [first 200 as {id, filename, project_id, size, pages, status,
    created_at, retention_until}], documents_total, blobs, blob_bytes, parses, parse_bytes, bytes, results: {runs, field_feedback, review_items, training_examples,
    eval_examples} (what `include_results` touches), results_rows (None when not counted), confirmation, warnings}`. Files that another document outside the
    selection still holds are not counted. `count_rows=False` skips the results table (the count runs on the background loop and waits for it)."""
    rows = select(project_id, older_than_days, document_ids)
    chosen = {d["id"] for d in rows}
    warnings: list[str] = []
    blob_count = blob_bytes = parse_count = parse_bytes = 0
    for sha in dict.fromkeys(d["sha256"] for d in rows if d["sha256"]):
        holders, _ = store.list_documents(sha256=sha, limit=500)
        if any(h["blob_path"] and h["id"] not in chosen for h in holders):
            continue
        size = _file_bytes(sha)
        blob_count += bool(size)
        blob_bytes += size
        for p in store.parses_of_sha(sha):
            parse_count += 1
            parse_bytes += int(p.get("size_bytes") or 0)
    results_rows = 0 if not rows else _count_result_rows(rows, warnings) if count_rows else None
    return {
        "documents": [{k: d[k] for k in ("id", "filename", "project_id", "size", "pages", "status", "created_at", "retention_until")} for d in rows[:PREVIEW_DOCUMENTS]],
        "documents_total": len(rows), "blobs": blob_count, "blob_bytes": blob_bytes, "parses": parse_count, "parse_bytes": parse_bytes, "bytes": blob_bytes + parse_bytes,
        "results": store.count_document_results(list(chosen)), "results_rows": results_rows,
        "confirmation": confirmation_for(len(rows)), "warnings": warnings,
    }


# ====================================================================== expiry

async def purge_expired(project_id: str | None = None) -> dict[str, Any]:
    """Purges every document whose `retention_until` has passed (results included, tombstone left). A document that fails is reported and does not stop the others.
    Returns `{documents, bytes, by_project: {project_id: n}, failed: [{document_id, error}], warnings}`."""
    done: dict[str, Any] = {"documents": 0, "bytes": 0, "by_project": {}, "failed": [], "warnings": []}
    for d in await to_thread(store.expired_documents, now_iso(), project_id):
        try:
            r = await purge_document(d["id"], remove_row=False, include_results=True)
        except Exception as e:  # noqa: BLE001
            log.warning("docintel retention: purging %s failed", d["id"], exc_info=True)
            done["failed"].append({"document_id": d["id"], "error": str(e)})
            continue
        done["documents"] += 1
        done["bytes"] += r["bytes"]
        done["by_project"][d["project_id"] or ""] = done["by_project"].get(d["project_id"] or "", 0) + 1
        done["warnings"] += r["warnings"]
    return done


@contextlib.contextmanager
def _exclusive() -> Iterator[bool]:
    """True when this process may run the schedule now: a lock file keeps two processes that share a data directory from running it at the same time."""
    try:
        import fcntl
    except ImportError:  # no file locks on this platform: the purge is repeatable, so overlapping runs are harmless
        yield True
        return
    path = store.root() / ".retention.lock"
    with path.open("a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def run_scheduled() -> dict[str, Any] | None:
    """One scheduled pass: purges the expired documents and writes one audit entry per project. None when another process is already doing it."""
    with _exclusive() as free:
        if not free:
            return None
        out = runtime.run_sync(purge_expired())
    for project_id, n in out["by_project"].items():
        project = store.get_project(project_id) if project_id else None
        settings_store.record_audit("system", "docintel.retention.purge", "docintel-project", project_id, project["name"] if project else None,
                                    {"documents": n, "trigger": "schedule", "include_results": True})
    for failure in out["failed"]:
        settings_store.record_audit("system", "docintel.retention.purge", "docintel-document", failure["document_id"], None, {"trigger": "schedule", "error": failure["error"]},
                                    outcome="failure")
    return out


def _loop() -> None:
    time.sleep(STARTUP_DELAY_SECONDS)
    while True:
        try:
            run_scheduled()
        except Exception as e:  # noqa: BLE001 - the schedule outlives any single failure
            diagnostics.capture("background", e, source="scheduler:docintel-retention")
            log.warning("docintel retention: the scheduled purge failed", exc_info=True)
        time.sleep(INTERVAL_SECONDS)


def start_scheduler() -> None:
    """Starts the hourly purge of expired documents on a daemon thread, once per process."""
    global _scheduler_started
    with _scheduler_guard:
        if _scheduler_started:
            return
        _scheduler_started = True
    threading.Thread(target=_loop, daemon=True, name="docintel-retention").start()
