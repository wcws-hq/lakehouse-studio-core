# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Runs one pipeline: dlt extracts and normalizes into local Parquet staging, then sink.py loads the target table.

dlt keeps incremental state (cursor values, last seen file time) in the pipeline's working directory. That state moves
forward as soon as extraction finishes, so the working directory is snapshotted first and restored if loading the
target fails. A failed run therefore never skips rows or files.

A database pipeline is different (database.py): its tables are tasks with their own durable state, each chunk of a table is committed to the target on its own, and a
failed run is resumed by the next one instead of being undone.
"""
import shutil
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import dlt
from dlt.destinations import filesystem

from app import diagnostics, notify, retry, workers
from app.auth import config as auth_config
from app.governance import context as governance
from app.governance.rewrite import DataPolicyDenied
from app.ingest import database, paths, results, scheduler, sink, sources
from app.ingest.errors import Cancelled, Conflict, IngestError, PartialLoad
from app.ingest.models import target_tables
from app.ingest.results import stamp as _stamp
from app.ingest.database import Options
from app.ops import quotas
from app.stores import ingest as store
from app.stores import settings as settings_store
from app.stores.settings import record_audit

_running: dict[int, int] = {}
_cancels: dict[int, threading.Event] = {}  # set to stop a run that waits for a retry; same keys as _running
_running_lock = threading.Lock()


def running_run_id(pipeline_id: int) -> int | None:
    with _running_lock:
        return _running.get(pipeline_id)


def cancel(pipeline_id: int) -> bool:
    """Ask the running run of a pipeline to stop. A wait for a retry ends at once; an attempt in progress is not interrupted, but none follows it (a database run stops after the
    group of chunks it is reading, and the rest of its tables stay pending for the next run). False when the pipeline is not running."""
    with _running_lock:
        event = _cancels.get(pipeline_id)
    if event is None:
        return False
    event.set()
    return True


def _scheduled_principal(p: dict[str, Any]) -> dict[str, Any] | None:
    """Who a scheduled run acts as: the person who last saved the pipeline, with their table access, never the workspace owner. None when sign-in is off (everyone is the owner).
    Raises IngestError when that person is not recorded or no longer has an active account."""
    if not auth_config.enabled():
        return None
    name = p["run_as"]
    if not name:
        raise IngestError("This pipeline was saved before the person it runs as was recorded, so a scheduled run cannot tell whose table access applies. Open the pipeline and save it to run it as you.")
    who = settings_store.principal_by_username(name)
    if who is None:
        raise IngestError(f"This pipeline runs as '{name}', who no longer has an active account. Open the pipeline and save it to run it as you.")
    return who


def start(pipeline_id: int, trigger: str, options: Options | None = None) -> dict[str, Any]:
    """Begin a run in a background thread and return its run record. Raises Conflict if one is already going.
    A manual or upload run acts as the person who started it; a scheduled run acts as the identity stored with the pipeline, and is recorded as failed when that person is gone.
    `options` (database pipelines only) ask for a full reload, or for only the tables that failed to be retried."""
    workers.require_primary("an ingestion run")
    options = options or Options(continue_failed=trigger != "schedule")
    p = store.get_pipeline(pipeline_id)
    if (options.full_reload or options.retry_failed) and p["kind"] != "database":
        raise IngestError("Only database pipelines can reload in full or retry failed tables")
    if options.retry_failed and not store.task_counts(pipeline_id)["failed"]:
        raise IngestError("This pipeline has no failed tables to retry")
    acting, refusal = None, None
    if trigger == "schedule":
        try:
            acting = _scheduled_principal(p)
        except IngestError as e:
            refusal = str(e)
    try:
        quotas.check_storage()  # a run adds data: refused while the workspace storage quota is used up
    except quotas.QuotaExceeded as e:
        raise IngestError(str(e)) from e
    with _running_lock:
        if pipeline_id in _running:
            raise Conflict("This pipeline is already running")
        run = store.start_run(pipeline_id, trigger)
        _running[pipeline_id] = run["id"]
        cancel = _cancels[pipeline_id] = threading.Event()
    threading.Thread(target=governance.thread_target(_execute), args=(pipeline_id, run["id"], cancel, acting, refusal, options), daemon=True, name=f"ingest-run-{run['id']}").start()
    return run


def _audit(pipeline_id: int, name: str, details: dict[str, Any], outcome: str = "success") -> None:
    """A run is audited as the person it runs as: whoever started it, or the identity stored with the pipeline for a scheduled run (the thread carries that context)."""
    who = governance.current_principal()
    record_audit(who["username"], "ingestion.run", "pipeline", str(pipeline_id), name, details, outcome=outcome, actor_id=who["id"])


def _explain(e: BaseException) -> str:
    from dlt.pipeline.exceptions import PipelineStepFailed

    if isinstance(e, (IngestError, DataPolicyDenied)):
        return str(e)
    if isinstance(e, PipelineStepFailed):
        inner = e.exception
        text = f"The {e.step} step failed: {type(inner).__name__}: {inner}"
    else:
        text = f"{type(e).__name__}: {e}"
    return text[:2000]


def _attempts(pipeline_id: int, run_id: int, log: list[str], history: list[dict[str, Any]], cancel: threading.Event, options: Options) -> dict[str, Any]:
    """Run the pipeline until an attempt succeeds, its policy gives up or the run is canceled. Raises the last error, or Cancelled.

    Every attempt starts from the incremental state the previous one began with: `_run_pipeline` restores the snapshot of dlt's working
    directory and the staged files when it fails, so a retry neither skips rows or files nor loads any twice. The pipeline is read again for
    each attempt, so an edited source or policy applies to the next one. A database pipeline is not undone by a failed attempt: its next attempt resumes the pass and
    works on the tables that did not finish."""
    waited_ms = 0
    attempt = 0
    while True:
        attempt += 1
        pipeline = store.get_pipeline(pipeline_id)
        policy = retry.RetryPolicy.model_validate(pipeline["retry"])
        history.append(retry.attempt_record(attempt, store.now_ms(), waited_ms))
        if policy.max_attempts > 1:
            log.append(f"[{_stamp()}] attempt {attempt} of {policy.max_attempts}")
        store.set_run_progress(run_id, history, "\n".join(log))
        try:
            outcome = _run_pipeline(pipeline, run_id, log, cancel, options)
        except Exception as e:  # noqa: BLE001 - any failure of an attempt is judged by the policy
            message = _explain(e)
            if isinstance(e, PartialLoad):  # rows may already be in the target: repeating the run could load them twice
                decision = retry.Decision(False, 0, "Not retried: part of the data may already be loaded")
            elif isinstance(e, DataPolicyDenied):  # waiting does not grant a privilege
                decision = retry.Decision(False, 0, "Not retried: the person this run acts as lacks table access")
            else:
                decision = retry.decide(policy, attempt, e, cancelled=cancel.is_set())
            history[-1] = retry.finish_attempt(history[-1], "cancelled" if decision.note == "Canceled" else "failed", message, decision)
            if not decision.retry:
                log.append(f"[{_stamp()}] attempt {attempt} failed: {message}")
                log.append(f"[{_stamp()}] {decision.note}.")
                store.set_run_progress(run_id, history, "\n".join(log))
                if cancel.is_set():
                    raise Cancelled from e
                raise
            log.append(f"[{_stamp()}] attempt {attempt} failed: {message}")
            log.append(f"[{_stamp()}] retrying in {retry.fmt_seconds(decision.delay)} (attempt {attempt + 1} of {policy.max_attempts})")
            store.set_run_progress(run_id, history, "\n".join(log))
            if pipeline["notify_on_retry"]:
                notify.emit("ingestion.retrying", {"title": f"Ingestion {pipeline['name']} will retry",
                                                   "body": f"Attempt {attempt} of {policy.max_attempts} failed: {message[:300]} Retrying in {retry.fmt_seconds(decision.delay)}.",
                                                   "url": f"/ingestion/pipelines/{pipeline_id}", "kind": "warning", "pipeline_id": pipeline_id, "run_id": run_id})
            began = time.monotonic()
            if not retry.wait(cancel, decision.delay):  # Cancel run ends the backoff at once
                history[-1] = {**history[-1], "retry_at": None, "retry_note": "Canceled"}
                store.set_run_progress(run_id, history, "\n".join(log))
                raise Cancelled from e
            waited_ms = round((time.monotonic() - began) * 1000)
            continue
        history[-1] = retry.finish_attempt(history[-1], "success")
        return outcome


def _execute(pipeline_id: int, run_id: int, cancel: threading.Event, acting: dict[str, Any] | None = None, refusal: str | None = None, options: Options | None = None) -> None:
    """Runs one pipeline and records the outcome as the person it acts for: `acting` for a scheduled run (the identity stored with the pipeline), else the person whose
    request started it (their context is the thread's). `refusal` is why a scheduled run cannot act as anyone; the run is recorded as failed with it."""
    with governance.as_principal(acting) if acting is not None else nullcontext():
        _record(pipeline_id, run_id, cancel, refusal, options or Options())


def _record(pipeline_id: int, run_id: int, cancel: threading.Event, refusal: str | None, options: Options) -> None:
    log: list[str] = []
    history: list[dict[str, Any]] = []
    pipeline = None
    try:
        pipeline = store.get_pipeline(pipeline_id)
        if refusal:
            raise IngestError(refusal)
        outcome = _attempts(pipeline_id, run_id, log, history, cancel, options)
        store.finish_run(run_id, "success", outcome["rows"], outcome["tables"], outcome["changes"], outcome["files"], None, "\n".join(log), history)
        diagnostics.succeeded("ingestion.run", f"pipeline:{pipeline_id}")
        _audit(pipeline_id, pipeline["name"], {"run_id": run_id, "rows": outcome["rows"]})
        notify.emit("ingestion.finished", {"title": f"Ingestion {pipeline['name']} finished", "body": f"Run #{run_id} loaded {outcome['rows']:,} rows.",
                                           "url": f"/ingestion/pipelines/{pipeline_id}", "kind": "success", "pipeline_id": pipeline_id, "run_id": run_id})
    except Cancelled:
        log.append(f"[{_stamp()}] run canceled")
        store.finish_run(run_id, "cancelled", 0, [], [], [], "Run canceled", "\n".join(log), history)
    except Exception as e:  # noqa: BLE001 - a crashed run must be recorded, never kill the thread silently
        diagnostics.capture("background", e, source="ingestion.run", group=f"pipeline:{pipeline_id}", context={"pipeline_id": pipeline_id, "run_id": run_id})
        message = _explain(e)
        log.append(f"[{_stamp()}] failed: {message}")
        store.finish_run(run_id, "failed", 0, [], [], [], message, "\n".join(log), history)
        if pipeline:  # the failure notification is only sent here, after the policy gave up
            _audit(pipeline_id, pipeline["name"], {"run_id": run_id, "error": message}, "failure")
            notify.emit("ingestion.finished", {"title": f"Ingestion {pipeline['name']} failed", "body": message[:400], "url": f"/ingestion/pipelines/{pipeline_id}",
                                               "kind": "failure", "pipeline_id": pipeline_id, "run_id": run_id})
    finally:
        with _running_lock:
            _running.pop(pipeline_id, None)
            _cancels.pop(pipeline_id, None)
        try:
            p = store.get_pipeline(pipeline_id)
            store.set_next_run(pipeline_id, scheduler.next_fire(p["schedule"], store.now_ms()))
        except IngestError:
            pass  # the pipeline was deleted while it ran


def _copy_back(src: Path, dst: Path) -> None:
    shutil.rmtree(dst, ignore_errors=True)
    if src.exists():
        shutil.copytree(src, dst)


def _restore(pdir: Path) -> None:
    backup = pdir / "backup"
    for name in ("dlt", "stage"):
        _copy_back(backup / name, pdir / name)
    shutil.rmtree(backup, ignore_errors=True)


def _resources(p: dict[str, Any], pdir: Path, seen: list[str]) -> list[Any]:
    kind, src, tgt = p["kind"], p["source"], p["target"]
    incremental = tgt["mode"] != "replace"  # replace reloads everything, so it must ignore incremental state
    if kind == "upload":
        paths_ = [pdir / "files" / name for name in src["stored"]]
        missing = [p_.name for p_ in paths_ if not p_.is_file()]
        if missing:
            raise IngestError(f"The uploaded file '{missing[0]}' is no longer on disk. Delete this pipeline and upload the file again.")
        return [sources.upload_resource(src, [str(p_) for p_ in paths_], tgt["table"])]
    if kind == "rest":
        return sources.rest_resources(src, tgt["table"], incremental)
    return [sources.files_resource(kind, src, tgt["table"], incremental, seen)]


def _staged(stage_ds: Path, schema_tables: dict[str, dict[str, Any]], keys_for: dict[str, list[str]]) -> list[sink.StagedTable]:
    out = []
    if not stage_ds.is_dir():
        return out
    for d in sorted(stage_ds.iterdir()):
        if not d.is_dir() or d.name.startswith("_dlt_") or d.name == "init":
            continue
        files = sorted(d.glob("*.parquet"))
        if files:
            out.append(sink.StagedTable(d.name, files, schema_tables.get(d.name, {}).get("parent"), keys_for.get(d.name, [])))

    def depth(t: sink.StagedTable) -> int:
        n, cur = 0, t.parent
        while cur:
            n, cur = n + 1, schema_tables.get(cur, {}).get("parent")
        return n

    return sorted(out, key=lambda t: (depth(t), t.name))


def _run_pipeline(p: dict[str, Any], run_id: int, log: list[str], cancel: threading.Event, options: Options) -> dict[str, Any]:
    tgt = p["target"]
    sink.require_access(tgt["engine"], tgt["schema_name"], dict.fromkeys(target_tables(p["kind"], p["source"], tgt)), tgt["mode"])  # before anything is read or written
    if p["kind"] == "database":
        log.append(f"[{_stamp()}] database pipeline '{p['name']}' started, mode {tgt['mode']}, target {tgt['engine']}.{tgt['schema_name']}")
        return database.run(p, run_id, log, cancel, options)
    if p["kind"] == "upload" and tgt["mode"] == "append":
        done = store.last_success(p["id"])
        if done is not None:  # the saved files are the whole input: appending them again would only duplicate rows (COPY INTO also skips files it has loaded)
            log.append(f"[{_stamp()}] nothing new to load: run #{done} already appended these files. Use Overwrite or Merge to load them again.")
            return {"rows": 0, "tables": [], "changes": [], "files": []}
    if p["kind"] in ("folder", "cloud"):
        sources.bucket_url(p["kind"], p["source"])  # a folder inside a volume needs READ VOLUME on it
    pdir = paths.pipeline_dir(p["id"])
    stage, dltdir, backup = pdir / "stage", pdir / "dlt", pdir / "backup"
    pdir.mkdir(parents=True, exist_ok=True)
    if backup.exists():  # a previous process died mid-run; its state snapshot is the last known good one
        _restore(pdir)
    for src in (dltdir, stage):
        _copy_back(src, backup / src.name)
    # Only this run's files may be in staging. dlt's own state folders (_dlt_*) stay.
    if (stage / paths.DATASET).is_dir():
        for d in (stage / paths.DATASET).iterdir():
            if d.is_dir() and not d.name.startswith("_dlt_") and d.name != "init":
                shutil.rmtree(d)
    seen: list[str] = []
    log.append(f"[{_stamp()}] {p['kind']} pipeline '{p['name']}' started, mode {tgt['mode']}, target {tgt['engine']}.{tgt['schema_name']}")
    try:
        with sources.DLT_LOCK:
            pipeline = dlt.pipeline(pipeline_name=f"ingest_{p['id']}", pipelines_dir=str(dltdir),
                                    destination=filesystem(stage.resolve().as_uri()), dataset_name=paths.DATASET)
            t0 = time.monotonic()
            info_lines = [line for line in str(pipeline.run(_resources(p, pdir, seen), loader_file_format="parquet")).splitlines() if line.strip()]
            log.append(f"[{_stamp()}] dlt extracted and normalized in {time.monotonic() - t0:.1f}s")
            log.extend(info_lines)
            schema_tables = {t["name"]: t for t in pipeline.default_schema.data_tables()}
        staged = _staged(stage / paths.DATASET, schema_tables, {tgt["table"]: tgt["keys"]})
        loaded = sink.load(tgt["engine"], tgt["schema_name"], staged, tgt["mode"])
    except BaseException:
        _restore(pdir)
        raise
    shutil.rmtree(backup, ignore_errors=True)
    for d in (stage / paths.DATASET).glob("*"):
        if d.is_dir() and not d.name.startswith("_dlt_") and d.name != "init":
            shutil.rmtree(d, ignore_errors=True)  # the rows now live in the target; staged copies would only waste disk

    tables_out, changes = results.record(p, run_id, loaded, log)
    if seen:
        log.append(f"[{_stamp()}] read {len(seen)} file(s)")
    if not loaded:
        log.append(f"[{_stamp()}] nothing new to load")
    return {"rows": sum(r.rows for r in loaded), "tables": tables_out, "changes": changes, "files": seen[:500]}
