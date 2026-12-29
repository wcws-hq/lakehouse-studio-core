# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Batches: process many documents through a project, durably.

`start` resolves the source (a volume folder, a table column, a list of paths or URLs, or existing documents) into one row per item (`batch_items`) and starts
a coordinator on the Document Intelligence runtime loop (`app.docintel.runtime`). The item rows are the checkpoints, so nothing is lost when the server stops:

    pending -> running -> succeeded | failed | skipped | cancelled

* The coordinator claims pending items in small waves (at most `concurrency` in flight), paced by a rate limiter when `rate_per_minute` is set.
* Per item it registers the document (`service.register_document`) and runs `service.process` as the person who started the batch. A failure that can pass
  (`DocIntelError.retryable`, or a transient network, lock or rate-limit error) is retried with the platform policy of `app.retry`; any other failure ends
  the item at once. `skipped` means an identical earlier result was reused (`BatchSource.skip_processed`).
* `cancel` signals the runs in flight and cancels what is still pending; `pause` stops claiming; `resume` continues a paused, cancelled or interrupted batch
  with exactly its unfinished items; `retry_failed` queues the failed items again; `recover` (server start) restarts the batches that were running.
* `stop_on_error_rate` pauses a batch whose failure share is above the limit once 20 items finished since the coordinator started.
"""
import asyncio
import fnmatch
import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app import diagnostics, notify, retry
from app.agents.db import now_iso
from app.docintel import access, runtime, service
from app.docintel.errors import DocIntelError, from_record, wrap
from app.docintel.interfaces import Cancelled, to_thread
from app.docintel.models import IDENT, BatchIn, BatchRecord, BatchSource, DocumentSource, ProcessOptions, Usage
from app.governance import context as governance
from app.stores import docintel as store
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")

TABLE_ITEM_CAP = 100_000  # rows a `table` source may name without `max_items`
ERROR_RATE_MIN_ITEMS = 20
MAX_RETRY_DELAY_SECONDS = 300  # a document is not worth waiting an hour for
POLL_SECONDS = 0.25
OnItem = Callable[[dict[str, Any]], None]


# ====================================================================== rate limit

class _TokenBucket:
    """Token bucket holding one token, refilled at `rate_per_minute`: item starts are spaced evenly, so the ceiling holds in every window, not just on average."""

    def __init__(self, rate_per_minute: float) -> None:
        self.interval = 60.0 / rate_per_minute
        self._next = 0.0
        self._lock = threading.Lock()

    async def acquire(self, cancel: threading.Event) -> None:
        with self._lock:
            due = max(self._next, time.monotonic())
            self._next = due + self.interval
        while (left := due - time.monotonic()) > 0:
            if cancel.is_set():
                raise Cancelled()
            await asyncio.sleep(min(left, 0.1))


# ====================================================================== running batches

@dataclass
class _Ctl:
    """What the coordinator of one batch shares with `cancel`, `pause` and `resume` (which run on other threads)."""
    batch_id: str
    on_item: OnItem | None = None
    cancel: threading.Event = field(default_factory=threading.Event)
    paused: threading.Event = field(default_factory=threading.Event)
    items: dict[int, threading.Event] = field(default_factory=dict)  # cancel event of every item in flight
    lock: threading.Lock = field(default_factory=threading.Lock)

    def item_event(self, item_id: int) -> threading.Event:
        ev = threading.Event()
        with self.lock:
            if self.cancel.is_set():
                ev.set()
            self.items[item_id] = ev
        return ev

    def signal_items(self) -> None:
        with self.lock:
            for ev in self.items.values():
                ev.set()


_LOCK = threading.Lock()  # guards `_CTL`; a coordinator ends, and a stopped batch starts again, only while holding it
_CTL: dict[str, _Ctl] = {}


_now = now_iso


def _row(batch_id: str) -> dict[str, Any]:
    b = store.get_batch(batch_id)
    if not b:
        raise DocIntelError("not_found", f"Batch {batch_id} does not exist")
    return b


def record(b: dict[str, Any]) -> BatchRecord:
    """A batch row as a record with its counts (`total`, `pending`, `running`, `succeeded`, `failed`, `skipped`, `cancelled`, and `review`: items whose run waits for a person)."""
    b["counts"]["review"] = store.list_runs(b["project_id"], batch_id=b["id"], status="needs_review", limit=1)[1]
    return BatchRecord.model_validate(b)


def get(batch_id: str) -> BatchRecord:
    return record(_row(batch_id))


def _options(b: dict[str, Any]) -> ProcessOptions:
    """The options a batch runs with: inline (the caller waits for each document) and reusing earlier results only when `skip_processed` says so."""
    return ProcessOptions.model_validate(b["options"]).model_copy(update={"wait": True, "reuse": bool(b["source"].get("skip_processed", True))})


def _policy(max_attempts: int) -> retry.RetryPolicy:
    return retry.RetryPolicy(max_attempts=max_attempts, max_delay_seconds=MAX_RETRY_DELAY_SECONDS)


def _verdict(policy: retry.RetryPolicy, attempt: int, error: BaseException) -> retry.Decision:
    """Another attempt? A `DocIntelError` says itself whether it can pass; anything else is judged by the platform's transient-error rules."""
    if isinstance(error, DocIntelError):
        if not error.retryable:
            return retry.Decision(False, 0, "Not retried: permanent error")
        return retry.decide(policy.model_copy(update={"retry_on": "all"}), attempt, error)
    return retry.decide(policy, attempt, error)


def _source(ref: str) -> DocumentSource:
    low = ref.lower()
    if low.startswith(("http://", "https://")):
        return DocumentSource(kind="url", url=ref)
    if ref.startswith("/") and not low.startswith("/volumes/"):
        return DocumentSource(kind="path", path=ref)
    return DocumentSource(kind="volume", path=ref)


async def _document(project_id: str, kind: str, ref: str) -> str:
    if kind == "documents":
        return ref
    return (await service.register_document(project_id, _source(ref))).id


def _end(ctl: _Ctl, item: dict[str, Any], status: str, **cols: Any) -> None:
    cols = {"status": status, "finished_at": _now(), **cols}
    store.update_batch_item(item["id"], **cols)
    if ctl.on_item:
        try:
            ctl.on_item({"id": item["id"], "ref": item["ref"], "status": status, "document_id": item.get("document_id"), "run_id": cols.get("run_id"), "error": cols.get("error")})
        except Exception:  # noqa: BLE001 - a listener must not break the batch
            log.exception("docintel batch item listener failed")


async def _run_item(ctl: _Ctl, b: dict[str, Any], options: ProcessOptions, policy: retry.RetryPolicy, bucket: _TokenBucket | None, item: dict[str, Any], usage: Usage) -> None:
    ev = ctl.item_event(item["id"])
    batch_id, project_id, kind = b["id"], b["project_id"], b["source"].get("kind")
    claimed_attempts = item["attempts"]
    if item.get("finished_at") or item.get("run_id"):  # an item that is being run again
        store.update_batch_item(item["id"], finished_at=None, run_id=None)
    try:
        for attempt in range(1, policy.max_attempts + 1):
            if ev.is_set():
                _end(ctl, item, "cancelled")
                return
            if attempt > 1:
                store.update_batch_item(item["id"], attempts=claimed_attempts + attempt - 1)
            try:
                if bucket:
                    await bucket.acquire(ev)
                doc_id = item.get("document_id") or await _document(project_id, kind, item["ref"])
                if doc_id != item.get("document_id"):
                    item["document_id"] = doc_id
                    store.update_batch_item(item["id"], document_id=doc_id)
                run = await service.process(doc_id, project_id, options, batch_id=batch_id, cancel=ev)
                if run.cache.get("result") and run.project_id not in (None, project_id):  # another project's result is not this project's result
                    run = await service.process(doc_id, project_id, options.model_copy(update={"reuse": False}), batch_id=batch_id, cancel=ev)
                if run.status in ("failed", "cancelled"):
                    raise from_record(run.error) or DocIntelError("internal", f"The run {run.id} ended {run.status}")
            except asyncio.CancelledError:
                raise  # the loop is shutting down: the item stays `running` and `recover` queues it again
            except Exception as e:  # noqa: BLE001 - every failure of one item is recorded on the item
                if isinstance(e, Cancelled) or ev.is_set() or (isinstance(e, DocIntelError) and e.code == "cancelled"):
                    _end(ctl, item, "cancelled")
                    return
                err = wrap(e)
                decision = _verdict(policy, attempt, e)
                if decision.retry:
                    log.info("docintel batch %s: %s failed (attempt %d of %d), retrying in %.0fs: %s", batch_id, item["ref"], attempt, policy.max_attempts, decision.delay, err.message)
                    store.update_batch_item(item["id"], error=err.record())
                    if not await asyncio.to_thread(retry.wait, ev, decision.delay):
                        _end(ctl, item, "cancelled")
                        return
                    continue
                failed = store.list_runs(project_id, document_id=item.get("document_id"), batch_id=batch_id, limit=1)[0] if item.get("document_id") else []
                diagnostics.capture("background", e, source="docintel.parse", group=f"project:{project_id}",
                                    context={"project_id": project_id, "batch_id": batch_id, "item_id": item["id"], "attempts": attempt})
                _end(ctl, item, "failed", error={**err.record(), "attempts": attempt, "note": decision.note}, run_id=failed[0]["id"] if failed else None)
                return
            else:
                usage.add(run.usage)
                diagnostics.succeeded("docintel.parse", f"project:{project_id}")
                _end(ctl, item, "skipped" if run.cache.get("result") else "succeeded", run_id=run.id, error=None)
                return
    finally:
        with ctl.lock:
            ctl.items.pop(item["id"], None)


def _error_rate_exceeded(b: dict[str, Any], base: tuple[int, int], counts: dict[str, int]) -> dict[str, Any] | None:
    limit = b["stop_on_error_rate"]
    done = counts["succeeded"] + counts["failed"] - base[0]
    failed = counts["failed"] - base[1]
    if done < ERROR_RATE_MIN_ITEMS or failed / done <= limit:
        return None
    return {"code": "error_rate_exceeded", "message": f"Paused: {failed} of {done} documents failed ({failed / done:.0%}), more than the {limit:.0%} you allowed. Fix the cause, then resume or retry.",
            "details": {"failed": failed, "processed": done, "limit": limit}, "retryable": False}


def _release_locked(ctl: _Ctl) -> None:
    if _CTL.get(ctl.batch_id) is ctl:
        del _CTL[ctl.batch_id]


def _finish_locked(batch_id: str, usage: Usage, cancelled: bool) -> str | None:
    """Writes the final state of a batch. The caller holds `_LOCK` and releases the coordinator in the same step, so `retry_failed` and `resume` either queue work this
    still sees (None: items are pending) or find no coordinator and start a new one."""
    counts = store.get_batch(batch_id)["counts"]  # type: ignore[index]
    if cancelled:
        store.cancel_pending_items(batch_id)
        status = "cancelled"
    elif counts["pending"]:
        return None
    else:
        status = "failed" if counts["total"] and counts["failed"] == counts["total"] else "succeeded"
    store.update_batch(batch_id, status=status, finished_at=_now(), usage=json.loads(usage.model_dump_json()))
    return status


def _announce(batch_id: str, status: str) -> None:
    b = get(batch_id)
    group, ids = f"project:{b.project_id}", {"project_id": b.project_id, "batch_id": b.id}
    if status == "failed":
        diagnostics.capture("background", "Every document of the batch failed", source="docintel.batch", group=group, context=ids)
    else:
        diagnostics.succeeded("docintel.batch", group)
    c = b.counts
    project = store.get_project(b.project_id)
    name = b.name or b.id
    done = c.get("succeeded", 0)
    parts = [f"{done} processed", *(f"{c[k]} {label}" for k, label in (("failed", "failed"), ("skipped", "skipped"), ("review", "need review")) if c.get(k))]
    body = f"{name} in {project['name'] if project else b.project_id}: " + ", ".join(parts)
    failed_all = status == "failed"
    payload = {"title": "Batch failed" if failed_all else "Batch finished", "body": body, "url": f"/docintel/{b.project_id}/batches/{b.id}", "owner": b.created_by,
               "project_id": b.project_id, "batch_id": b.id}
    notify.emit("docintel.failed" if failed_all else "docintel.completed", payload if failed_all or not c.get("failed") else {**payload, "kind": "warning"})


async def _coordinate(ctl: _Ctl, options: ProcessOptions) -> None:
    batch_id = ctl.batch_id
    try:
        status = await _drive(ctl, options)
    except Exception as e:  # noqa: BLE001 - the batch is failed with the reason; the server keeps running
        project_id = (store.get_batch(batch_id) or {}).get("project_id")
        diagnostics.capture("background", e, source="docintel.batch", group=f"project:{project_id}", context={"batch_id": batch_id, "project_id": project_id})
        log.exception("docintel batch %s crashed", batch_id)
        store.update_batch(batch_id, status="failed", error=wrap(e).record(), finished_at=_now())
        status = None
    finally:
        with _LOCK:
            _release_locked(ctl)
    if status in ("succeeded", "failed"):
        try:
            _announce(batch_id, status)
        except Exception:  # noqa: BLE001 - a notice is never worth failing the batch for (the project may be gone)
            log.exception("docintel batch %s: the completion notice failed", batch_id)


async def _drive(ctl: _Ctl, options: ProcessOptions) -> str | None:
    """Claims and runs items until none are left, the batch is cancelled, or it is paused with nothing in flight. Returns the final status, None when it only stopped."""
    batch_id = ctl.batch_id
    b = _row(batch_id)
    usage = Usage.model_validate(b["usage"] or {})
    policy = _policy(b["max_attempts"])
    bucket = _TokenBucket(b["rate_per_minute"]) if b["rate_per_minute"] else None
    c0 = b["counts"]
    base = (c0["succeeded"] + c0["failed"], c0["failed"])
    store.update_batch(batch_id, status="paused" if ctl.paused.is_set() else "running", started_at=b["started_at"] or _now(), finished_at=None, error=None, worker=os.getpid())
    tasks: set[asyncio.Task] = set()
    while not ctl.cancel.is_set():
        if ctl.paused.is_set():
            if not tasks:
                with _LOCK:  # leave only while no `resume` or `cancel` is racing us, so neither finds a coordinator that is about to end
                    if ctl.paused.is_set() and not ctl.cancel.is_set():
                        _release_locked(ctl)
                        return None
        elif (room := b["concurrency"] - len(tasks)) > 0:
            claimed = store.claim_batch_items(batch_id, room)
            tasks.update(asyncio.create_task(_run_item(ctl, b, options, policy, bucket, it, usage)) for it in claimed)
            if not claimed and not tasks:
                with _LOCK:
                    if (status := _finish_locked(batch_id, usage, False)) is not None:
                        _release_locked(ctl)
                        return status
                continue
        if not tasks:
            await asyncio.sleep(POLL_SECONDS)
            continue
        done, tasks = await asyncio.wait(tasks, timeout=POLL_SECONDS, return_when=asyncio.FIRST_COMPLETED)
        if done:
            for t in done:
                t.result()
            store.update_batch(batch_id, usage=json.loads(usage.model_dump_json()))
            if b["stop_on_error_rate"] is not None and not ctl.paused.is_set() and (err := _error_rate_exceeded(b, base, store.get_batch(batch_id)["counts"])):  # type: ignore[index]
                ctl.paused.set()
                store.update_batch(batch_id, status="paused", error=err)
                notify.emit("docintel.failed", {"title": "Batch paused", "body": f"{b['name'] or batch_id}: {err['message']}", "url": f"/docintel/{b['project_id']}/batches/{batch_id}",
                                                "owner": b["created_by"], "project_id": b["project_id"], "batch_id": batch_id})
    if tasks:
        await asyncio.gather(*tasks)
    with _LOCK:
        status = _finish_locked(batch_id, usage, True)
        _release_locked(ctl)
    return status


def _spawn_locked(batch_id: str, principal: dict[str, Any], options: ProcessOptions, on_item: OnItem | None = None) -> None:
    """Starts the coordinator of a batch that has none. The caller holds `_LOCK`."""
    ctl = _Ctl(batch_id, on_item)
    _CTL[batch_id] = ctl
    with governance.as_principal(principal):
        runtime.spawn(_coordinate(ctl, options))


def _creator(b: dict[str, Any]) -> dict[str, Any] | None:
    return settings_store.principal_by_username(b["created_by"])


# ====================================================================== sources

def _supported_extensions() -> set[str]:
    from app.docintel.parse import inputs

    return {ext.lower() for s in inputs.SUPPORTED for ext in s["extensions"]}


def _volume_refs(src: BatchSource) -> list[str]:
    from app.docintel.parse import inputs

    if not src.path:
        raise DocIntelError("invalid_input", "Give the volume folder as catalog.schema.volume/folder")
    root, target = inputs.resolve_volume_path(src.path)
    catalog, schema, volume, _ = inputs._volume_parts(src.path)  # noqa: SLF001 - same package; the path was validated by resolve_volume_path
    prefix = f"{catalog}.{schema}.{volume}"
    if target.is_file():
        return [f"{prefix}/{target.relative_to(root).as_posix()}"]
    wanted, pattern = _supported_extensions(), src.pattern.lower()
    found: list[str] = []
    for dirpath, dirs, names in os.walk(target, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".")) if src.recursive else []
        for name in sorted(names):
            if name.startswith(".") or Path(name).suffix.lstrip(".").lower() not in wanted or not fnmatch.fnmatchcase(name.lower(), pattern):
                continue
            path = Path(dirpath, name)
            real = path.resolve()
            if root in real.parents:  # a link that leads out of the volume is not a file of the volume
                found.append(f"{prefix}/{path.relative_to(root).as_posix()}")
    return sorted(found)


def _table_refs(src: BatchSource, limit: int | None) -> list[str]:
    import sqlglot
    from sqlglot import exp

    from app.docintel.results_table import parse_fqn
    from app.engines import EngineError, get_engine

    if not (src.table and src.column):
        raise DocIntelError("invalid_input", "Give the table and the column that holds the file paths or URLs")
    catalog, schema, table = parse_fqn(src.table)
    if not IDENT.match(src.column):
        raise DocIntelError("invalid_input", "The column name uses letters, digits and underscores")
    q = exp.select(exp.column(src.column, quoted=True)).from_(exp.Table(this=exp.to_identifier(table, quoted=True), db=exp.to_identifier(schema, quoted=True),
                                                                          catalog=exp.to_identifier(catalog, quoted=True)))
    try:
        if src.where and src.where.strip():
            q = q.where(src.where.strip(), dialect="duckdb")
    except sqlglot.errors.SqlglotError as e:
        raise DocIntelError("invalid_input", f"The where condition is not valid SQL: {e}") from e
    cap = limit or TABLE_ITEM_CAP
    try:
        res = get_engine().execute(q.sql(dialect="duckdb"), cap)  # the caller's own access applies: row filters and column masks included
    except EngineError as e:
        raise DocIntelError("invalid_input", f"The table could not be read: {e}") from e
    if res.truncated and limit is None:
        raise DocIntelError("invalid_input", f"The query returns more than {TABLE_ITEM_CAP:,} rows. Narrow it with a where condition or set max_items.")
    return [v for r in res.rows if r[0] is not None and (v := str(r[0]).strip())]


def _document_refs(project_id: str, ids: list[str]) -> list[str]:
    missing = [i for i in ids if not (d := store.get_document(i)) or d["project_id"] != project_id]
    if missing:
        raise DocIntelError("not_found", f"{len(missing)} of the documents are not in this project, for example {missing[0]}", details={"document_ids": missing[:20]})
    return ids


def _resolve_items(body: BatchIn) -> list[str]:
    src = body.source
    if src.kind == "volume":
        refs = _volume_refs(src)
    elif src.kind == "table":
        refs = _table_refs(src, body.max_items)
    elif src.kind == "paths":
        refs = [p.strip() for p in src.paths if p.strip()]
        if not refs:
            raise DocIntelError("invalid_input", "Give at least one path or URL")
    else:
        refs = _document_refs(body.project_id, [i.strip() for i in src.document_ids if i.strip()]) if src.document_ids else []
        if not refs:
            raise DocIntelError("invalid_input", "Give at least one document id")
    refs = list(dict.fromkeys(refs))
    return refs[:body.max_items] if body.max_items else refs


# ====================================================================== the interface

async def start(body: BatchIn, user: str, *, on_item: OnItem | None = None) -> BatchRecord:
    """Resolves the source into items and starts the batch as the current principal. `on_item` (optional) is called from the runtime loop whenever an item reaches a final
    state, with `{"id", "ref", "status", "document_id", "run_id", "error"}`. A source with no matching file gives a batch that is already `succeeded` with no items."""
    if not store.get_project(body.project_id):
        raise DocIntelError("not_found", f"Project {body.project_id} does not exist")
    refs = await to_thread(_resolve_items, body)
    principal = access.principal()
    row = store.create_batch(body.project_id, body.name, "queued" if refs else "succeeded", json.loads(body.source.model_dump_json()),
                             json.loads(body.options.model_dump_json(exclude={"parse": {"password"}})), body.concurrency, body.rate_per_minute, body.max_attempts, body.max_items,
                             body.stop_on_error_rate, body.auto_resume, user)
    store.add_batch_items(row["id"], refs)
    if not refs:
        store.update_batch(row["id"], started_at=_now(), finished_at=_now())
        return get(row["id"])
    with _LOCK:
        _spawn_locked(row["id"], principal, body.options.model_copy(update={"wait": True, "reuse": body.source.skip_processed}), on_item)
    return get(row["id"])


def cancel(batch_id: str) -> BatchRecord:
    """Stops the batch: runs in flight are signalled, pending items become `cancelled`. Items already done stay done."""
    b = _row(batch_id)
    if b["status"] == "cancelled":
        return get(batch_id)
    if b["status"] in ("succeeded", "failed"):
        raise DocIntelError("conflict", "The batch has already finished")
    with _LOCK:
        ctl = _CTL.get(batch_id)
        if ctl is None:
            _close_stopped(batch_id)
            return get(batch_id)
        store.update_batch(batch_id, status="cancelling")
        ctl.cancel.set()
    ctl.signal_items()
    return get(batch_id)


def _close_stopped(batch_id: str) -> None:
    """Cancels a batch that has no coordinator (paused, or left over from a restart): its running items cannot finish, so they are cancelled too."""
    for item in store.list_batch_items(batch_id, "running", 500)[0]:
        store.update_batch_item(item["id"], status="cancelled", finished_at=_now())
    store.cancel_pending_items(batch_id)
    store.update_batch(batch_id, status="cancelled", finished_at=_now())


def pause(batch_id: str) -> BatchRecord:
    """Stops claiming new items; items in flight finish. `resume` continues."""
    b = _row(batch_id)
    if b["status"] == "paused":
        return get(batch_id)
    if b["status"] not in ("queued", "running"):
        raise DocIntelError("conflict", f"A batch that is {b['status']} cannot be paused")
    with _LOCK:
        store.update_batch(batch_id, status="paused")
        if (ctl := _CTL.get(batch_id)) is not None:
            ctl.paused.set()
    return get(batch_id)


def _restart(b: dict[str, Any], statuses: tuple[str, ...]) -> None:
    """Runs the batch again. The caller holds `_LOCK`. While a coordinator still exists (a paused batch with items in flight) it only stops being paused and its items stay as
    they are; otherwise nothing runs the items left `running` (their process is gone), so those in `statuses` go back to pending and a new coordinator starts."""
    bid = b["id"]
    if (ctl := _CTL.get(bid)) is not None:
        ctl.paused.clear()
    else:
        if statuses:
            store.requeue_batch_items(bid, statuses)
        _spawn_locked(bid, _creator(b) or access.principal(), _options(b))
    store.update_batch(bid, status="running", error=None, finished_at=None)


def resume(batch_id: str) -> BatchRecord:
    """Continues a paused, cancelled or interrupted batch with exactly the items that are not finished. Items that succeeded are never run again."""
    b = _row(batch_id)
    status = b["status"]
    if status in ("queued", "running"):
        return get(batch_id)
    if status == "cancelling":
        raise DocIntelError("conflict", "The batch is still cancelling; resume it when it has stopped")
    if status in ("succeeded", "failed"):
        raise DocIntelError("conflict", "The batch has finished. Use retry to run its failed items again")
    with _LOCK:
        _restart(b, ("running", "cancelled") if status in ("cancelled", "interrupted") else ("running",))
    return get(batch_id)


def retry_failed(batch_id: str) -> BatchRecord:
    """Queues the failed items again (with a fresh set of attempts) and runs the batch."""
    b = _row(batch_id)
    if b["status"] == "cancelling":
        raise DocIntelError("conflict", "The batch is still cancelling")
    with _LOCK:
        orphans = ("running",) if batch_id not in _CTL else ()  # with no coordinator nothing is running these: their process is gone
        if store.requeue_batch_items(batch_id, ("failed", *orphans)) and b["status"] != "paused":  # a paused batch stays paused: resume continues with these items too
            _restart(b, ())
    return get(batch_id)


def recover() -> int:
    """At server start: batches that were queued or running continue as the person who started them when `auto_resume` is set (their running items go back to pending);
    the others become `interrupted` and wait for `resume`. A batch that was being cancelled finishes cancelling. Returns how many batches were restarted."""
    resumed = 0
    for b in store.unfinished_batches():
        bid = b["id"]
        with _LOCK:
            if bid in _CTL:
                continue
            if b["status"] == "cancelling":
                _close_stopped(bid)
                continue
            principal = _creator(b)
            if b["auto_resume"] and principal is not None:
                store.requeue_batch_items(bid, ("running",))
                _spawn_locked(bid, principal, _options(b))
                resumed += 1
                continue
            store.requeue_batch_items(bid, ("running",))
            reason = ("The server restarted while this batch was running. Resume it to continue." if principal is not None
                      else "The user who started this batch no longer exists, so it was not continued. Resume it as someone else to continue.")
            store.update_batch(bid, status="interrupted", error={"code": "interrupted", "message": reason, "details": {}, "retryable": True})
    return resumed
