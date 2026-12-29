# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""PDF snapshot of a published dashboard: the datasets run as the dashboard's credentials (the same governed execution as the dataset run
endpoint and the schedule run), the rows are aggregated and drawn by `render`, and the work happens on its own thread so no request
thread waits on it. A few snapshots render at once; the rest are refused as busy, and one that overruns its time is abandoned at the
next widget or dataset boundary."""
import concurrent.futures
import contextvars
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from app import dashboard_refresh
from app.dashboard_pdf import Cancelled
from app.dashboard_pdf import data as d
from app.dashboard_pdf import render
from app.dashboard_pdf import viz as v
from app.governance.rewrite import DataPolicyDenied
from app.stores import dashboards as store

RENDER_TIMEOUT_SECONDS = 120.0  # the total time one snapshot may take, datasets included
MAX_CONCURRENT = 2
RETRY_AFTER_SECONDS = 10
MAX_BYTES = 9 * 1024 * 1024  # Databricks: a subscription email carries at most 9 MB of attachments (docs.databricks.com/gcp/en/dashboards/limits)
_slots = threading.BoundedSemaphore(MAX_CONCURRENT)


class PdfBusy(Exception):
    """Every render slot is taken."""


class PdfTimeout(Exception):
    """The snapshot did not finish in time."""


@dataclass
class Snapshot:
    pdf: bytes
    pages: int
    filename: str
    notes: list[str] = field(default_factory=list)


@dataclass
class Running:
    """A snapshot being rendered."""
    future: "concurrent.futures.Future[Snapshot]"
    cancel: threading.Event

    def wait(self, cancelled: Callable[[], bool] | None = None) -> Snapshot:
        """The snapshot, or PdfTimeout once the time is up, or `Cancelled` when `cancelled()` turns true; either way the work is abandoned.
        Errors of the render itself propagate."""
        deadline = time.monotonic() + RENDER_TIMEOUT_SECONDS
        while True:
            try:
                return self.future.result(max(0.0, min(0.5, deadline - time.monotonic())))
            except concurrent.futures.TimeoutError:
                if cancelled is not None and cancelled():
                    self.abandon()
                    raise Cancelled() from None
                if time.monotonic() >= deadline:
                    self.abandon()
                    raise PdfTimeout(timeout_message()) from None

    def abandon(self) -> None:
        self.cancel.set()


def timeout_message() -> str:
    return f"The PDF snapshot took longer than {RENDER_TIMEOUT_SECONDS:g} seconds and was stopped. Narrow the dataset queries or try again."


def filename(name: str, when: datetime) -> str:
    """`dashboard-name-YYYY-MM-DD.pdf`, ASCII only."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9._-]+", "-", ascii_name.lower()).strip("-._")[:80] or "dashboard"
    return f"{slug}-{when.strftime('%Y-%m-%d')}.pdf"


def pick_pages(definition: dict[str, Any], page_ids: list[str] | None) -> list[dict[str, Any]]:
    """The dashboard pages to print, in the order asked for (all pages in dashboard order when none were asked for). ValueError for an unknown or repeated page."""
    if not page_ids:
        return definition["pages"]
    by_id = {p["id"]: p for p in definition["pages"]}
    if len(set(page_ids)) != len(page_ids):
        raise ValueError("a page can be listed once")
    missing = [i for i in page_ids if i not in by_id]
    if missing:
        raise ValueError(f"this dashboard has no page {missing[0]}")
    return [by_id[i] for i in page_ids]


def as_data(out: dict[str, Any]) -> d.Data:
    """The rows `dashboard_refresh.execute_dataset` returned, as the JSON shaped values the page works with."""
    return d.Data(list(out["columns"]), [[d.plain(c) for c in row] for row in out["rows"]], bool(out["truncated"]))


def _error_text(e: Exception) -> str:
    if isinstance(e, (ValueError, DataPolicyDenied)) or type(e).__name__ == "EngineError":
        return str(e)
    return f"The dataset could not be run ({type(e).__name__})"


def fetch(dash_id: str, raw: dict[str, Any], definition: dict[str, Any], pages: list[dict[str, Any]], values: dict[str, Any],
          cancel: threading.Event) -> dict[str, d.Data | str]:
    """Runs the datasets the printed pages use, as the dashboard's credentials. A dataset that fails is kept as its error text."""
    needed = v.needed_datasets(definition, pages)
    params = dashboard_refresh.filter_params(raw, values)
    results: dict[str, d.Data | str] = {}
    try:
        with dashboard_refresh.published_credentials(dash_id):
            for ds in definition["datasets"]:
                if ds["id"] not in needed:
                    continue
                if cancel.is_set():
                    raise Cancelled()
                try:
                    out = dashboard_refresh.execute_dataset(ds["sql"], params.get(ds["id"], {}), catalog=ds["catalog"], schema=ds["schema"],
                                                            declared=ds["params"], cancelled=cancel.is_set)
                    results[ds["id"]] = as_data(out)
                except Cancelled:
                    raise
                except Exception as e:  # noqa: BLE001 - a dataset that fails prints its error in its widgets instead of failing the snapshot
                    results[ds["id"]] = _error_text(e)
    except ValueError as e:  # the publisher is gone: every dataset fails the same way
        for ds_id in needed:
            results.setdefault(ds_id, str(e))
    return results


def _build(dash_id: str, page_ids: list[str] | None, filter_values: dict[str, Any], prefetched: dict[str, dict[str, Any]] | None,
           cancel: threading.Event) -> Snapshot:
    summary = store.summary(dash_id)
    raw = store.definition(dash_id, "published")
    definition = v.normalize(raw)
    pages = pick_pages(definition, page_ids)
    values = v.effective_values(definition, filter_values)
    results = {k: as_data(out) for k, out in prefetched.items()} if prefetched is not None else fetch(dash_id, raw, definition, pages, values, cancel)
    now = datetime.now(timezone.utc)
    built = render.build_pdf(name=summary["name"], published_at=summary["published_at"], definition=definition, pages=pages, results=results, values=values,
                             generated=now, cancelled=cancel.is_set)
    return Snapshot(built.pdf, built.pages, filename(summary["name"], now), built.notes)


def start(dash_id: str, *, page_ids: list[str] | None = None, filter_values: dict[str, Any] | None = None,
          prefetched: dict[str, dict[str, Any]] | None = None) -> Running:
    """Starts a snapshot of the published dashboard on its own thread, as the current principal. LookupError when the dashboard is not published
    or in the Trash, ValueError for an unknown page, PdfBusy when every slot is taken. `prefetched` is the datasets of a refresh that just ran
    ({dataset id: execute_dataset result}), so a schedule does not run them twice."""
    pick_pages(v.normalize(store.definition(dash_id, "published")), page_ids)
    if not _slots.acquire(blocking=False):
        raise PdfBusy(f"Too many PDF snapshots are being made. Try again in {RETRY_AFTER_SECONDS} seconds.")
    future: "concurrent.futures.Future[Snapshot]" = concurrent.futures.Future()
    cancel = threading.Event()
    context = contextvars.copy_context()  # the work runs as the person who asked

    def work() -> None:
        future.set_running_or_notify_cancel()  # from here on `cancel()` on the future is refused, so the result can always be set
        try:
            future.set_result(context.run(_build, dash_id, page_ids, filter_values or {}, prefetched, cancel))
        except BaseException as e:  # noqa: BLE001 - handed to whoever waits
            future.set_exception(e)
        finally:
            _slots.release()

    threading.Thread(target=work, name="dashboard-pdf", daemon=True).start()
    return Running(future, cancel)
