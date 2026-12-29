# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The `docintel` job task: process a volume folder through a Document Intelligence project.

Config: `{"project_id", "path": "catalog.schema.volume/folder", "pattern": "*", "recursive": true, "skip_processed": true, "options": {ProcessOptions}, "max_items": null}`.
The task runs a batch (see `app.docintel.batch`) and waits for it, so the job run shows one log line per file and fails when any file failed. With
`skip_processed` (the default) a file that was processed before with the same versions is skipped, which is what makes a file-arrival trigger on the folder
(see `app.docintel.watchers`) process only the new files. The task runs as the job's principal and needs the `docintel.run` permission and CAN_RUN on the project.
"""
import json
import threading
import time
from typing import Any, Callable

from pydantic import ValidationError

from app.docintel import access, batch, runtime
from app.docintel.errors import DocIntelError
from app.docintel.models import BatchIn, BatchSource, ProcessOptions
from app.governance import context as governance
from app.stores import docintel as store
from app.stores import settings as settings_store

FINISHED = ("succeeded", "failed", "cancelled", "interrupted")
POLL_SECONDS = 0.5
CANCEL_GRACE_SECONDS = 60  # how long a cancelled task waits for the batch to stop its runs
MAX_RESULT_FILES = 200  # files in the task output; the batch page shows them all
MAX_RESULT_FIELDS = 40  # fields kept per file
MAX_VALUE_CHARS = 200


def first_error(e: ValidationError) -> str:
    err = e.errors()[0]
    where = ".".join(str(x) for x in err["loc"])
    return f"{where}: {err['msg']}" if where else err["msg"]


def validate_task_config(config: dict[str, Any]) -> dict[str, Any]:
    """The normalized config of a `docintel` task. Raises ValueError with a message for the person editing the job."""
    from app.docintel.parse import inputs

    project_id = str(config.get("project_id") or "").strip()
    if not project_id:
        raise ValueError("choose the Document Intelligence project")
    if not store.get_project(project_id):
        raise ValueError("the selected Document Intelligence project does not exist")
    path = str(config.get("path") or "").strip()
    if not path:
        raise ValueError("choose the volume folder to process")
    try:
        _, target = inputs.resolve_volume_path(path)
    except DocIntelError as e:
        raise ValueError(e.message) from e
    if not target.is_dir():
        raise ValueError("the path must be a folder in a volume, not a file")
    pattern = str(config.get("pattern") or "*").strip() or "*"
    try:
        options = ProcessOptions.model_validate(config.get("options") or {})
    except ValidationError as e:
        raise ValueError(f"options: {first_error(e)}") from e
    max_items = config.get("max_items")
    if max_items in ("", None):
        max_items = None
    elif isinstance(max_items, bool) or not isinstance(max_items, int) or max_items < 1:
        raise ValueError("max_items must be a whole number of at least 1, or empty for no limit")
    return {"project_id": project_id, "path": path, "pattern": pattern, "recursive": bool(config.get("recursive", True)),
            "skip_processed": bool(config.get("skip_processed", True)), "options": json.loads(options.model_dump_json(exclude={"parse": {"password"}})), "max_items": max_items}


def _value(v: Any) -> Any:
    """A field value as the task output keeps it: scalars and currency as they are, anything longer or nested as short text."""
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, dict) and set(v) == {"amount", "currency"}:
        return v
    text = v if isinstance(v, str) else json.dumps(v, default=str)
    return text if len(text) <= MAX_VALUE_CHARS else text[:MAX_VALUE_CHARS - 1] + "\u2026"


def result_files(batch_id: str) -> dict[str, Any]:
    """What the job run's Output tab shows: one entry per file of the batch with its labels, fields, confidence and decision, and the ids that link to the document."""
    items, total = store.list_batch_items(batch_id, limit=MAX_RESULT_FILES)
    files: list[dict[str, Any]] = []
    for it in items:
        run = store.get_run(it["run_id"]) if it.get("run_id") else None
        doc = store.get_document(it["document_id"]) if it.get("document_id") else None
        ext, cls, dec = (run or {}).get("extraction") or {}, (run or {}).get("classification") or {}, (run or {}).get("decision") or {}
        fields = [{"name": f.get("name") or k, "value": _value(f.get("normalized_value") if f.get("normalized_value") is not None else f.get("value")),
                   "confidence": f.get("confidence"), "status": f.get("status")} for k, f in list((ext.get("fields") or {}).items())[:MAX_RESULT_FIELDS]]
        files.append({"ref": it["ref"], "name": (doc or {}).get("filename") or it["ref"].rsplit("/", 1)[-1], "status": it["status"], "document_id": it.get("document_id"), "run_id": it.get("run_id"),
                      "labels": [{"label": x.get("label"), "confidence": x.get("confidence")} for x in cls.get("labels") or []], "unknown": bool(cls.get("unknown")),
                      "fields": fields, "confidence": ext.get("overall_confidence") if ext else None, "outcome": dec.get("outcome"),
                      "needs_review": bool((run or {}).get("review_item_ids")) or (run or {}).get("status") == "needs_review", "error": (it.get("error") or {}).get("message")})
    return {"batch_id": batch_id, "total": total, "truncated": total > len(files), "files": files}


def run_task(config: dict[str, Any], log: Callable[[str], None], stop: threading.Event, principal: dict[str, Any], output: dict[str, Any]) -> tuple[bool, str | None]:
    """Runs the batch for the folder as `principal` and waits for it. `stop` cancels the batch. Returns (ok, error): ok when no file failed.
    `output` is the task output; the per-file results go under `docintel` with the project id."""
    try:
        cfg = validate_task_config(config)
    except ValueError as e:
        log(f"Error: {e}")
        return False, str(e)
    body = BatchIn(project_id=cfg["project_id"], name=f"Job: {cfg['path']}", options=ProcessOptions.model_validate(cfg["options"]), max_items=cfg["max_items"], auto_resume=False,
                   source=BatchSource(kind="volume", path=cfg["path"], recursive=cfg["recursive"], pattern=cfg["pattern"], skip_processed=cfg["skip_processed"]))

    def on_item(item: dict[str, Any]) -> None:
        detail = f": {item['error'].get('message')}" if item["status"] == "failed" and item.get("error") else ""
        log(f"{item['status']}: {item['ref']}{detail}")

    username = principal.get("username") or "unknown"
    with governance.as_principal(principal):
        try:
            access.require_perm("docintel.run")
            access.require_level(access.PROJECT, cfg["project_id"], "CAN_RUN")
            rec = runtime.run_sync(batch.start(body, username, on_item=on_item))
        except DocIntelError as e:
            log(f"Error: {e.message}")
            return False, e.message
        settings_store.record_audit(username, "docintel.batch.start", "docintel-project", cfg["project_id"], rec.name, {"batch": rec.id, "source": "job", "path": cfg["path"]},
                                    actor_id=principal.get("id"))
    output["docintel"] = {"project_id": cfg["project_id"], "batch_id": rec.id, "total": 0, "truncated": False, "files": []}
    if not rec.counts.get("total"):
        log(f"No supported files matched {cfg['pattern']} in {cfg['path']}")
        return True, None
    log(f"Batch {rec.id}: {rec.counts['total']} files in {cfg['path']}")
    cancelled_at: float | None = None
    while True:
        b = store.get_batch(rec.id)
        if b is None or b["status"] in FINISHED:
            break
        if stop.is_set() and cancelled_at is None:
            log("Cancelling the batch")
            batch.cancel(rec.id)
            cancelled_at = time.monotonic()
        if cancelled_at is not None and time.monotonic() - cancelled_at > CANCEL_GRACE_SECONDS:
            break
        stop.wait(POLL_SECONDS)
    final = batch.get(rec.id)
    output["docintel"].update(result_files(rec.id))
    c = final.counts
    log(f"Finished: {c.get('succeeded', 0)} processed, {c.get('skipped', 0)} skipped, {c.get('failed', 0)} failed" + (f", {c['review']} need review" if c.get("review") else ""))
    if final.status == "cancelled" or stop.is_set():
        return False, "Cancelled"
    if final.status == "interrupted":
        return False, "The server restarted while the batch was running"
    if c.get("failed"):
        return False, f"{c['failed']} of {c['total']} documents failed"
    return True, None
