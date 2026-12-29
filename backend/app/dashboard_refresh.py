# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Running dashboard datasets outside the browser: ad hoc and dataset runs, refresh of the published definition, and the
`dashboard` job task that backs dashboard subscriptions (refresh, then notify subscribers through the destinations).
"""
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator
from urllib.parse import quote

from app import notifier, notify
from app.dashboard_pdf import Cancelled as PdfCancelled
from app.dashboard_pdf import viz as pdf_viz
from app.auth import config as auth_config
from app.auth import rbac
from app.engines import EngineError, get_engine
from app.engines import readonly
from app.engines.duckdb_engine import LockCancelled, duckdb_lock
from app.env import sqlguard
from app.governance import context as governance
from app.stores import dashboards as store
from app.stores import destinations as destinations_store
from app.stores import settings as settings_store

ROW_LIMIT = 10_000
MAX_SUBJECT = 200
MAX_SUBSCRIBERS = 100  # Databricks: a schedule has at most 100 subscribers (a notification destination counts as one)


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _context_statement(engine_name: str, catalog: str, schema: str) -> str:
    """Statement that makes bare table names resolve against the dataset's catalog and schema.
    Postgres and Spark have no cross-catalog USE here, so only the schema applies to them."""
    if engine_name.startswith("postgres"):
        return f"SET search_path TO {_quote_ident(schema)}; " if schema else ""
    if engine_name == "duckdb":
        parts = [p for p in (catalog, schema) if p]
        return f"USE {'.'.join(_quote_ident(p) for p in parts)}; " if parts else ""
    return f"USE {_quote_ident(schema)}; " if schema else ""


@contextmanager
def published_credentials(dash_id: str) -> Iterator[None]:
    """Runs the body as the principal published datasets use. A dashboard published with the publisher's data permission runs
    as the publisher (so viewers see what the publisher may see); with individual data permission it runs as the caller."""
    summary = store.summary(dash_id)
    if summary["credentials"] != "publisher":
        yield
        return
    pid = store.publisher_id(dash_id)
    try:
        principal = settings_store.get_principal(pid) if pid else settings_store.owner()
    except settings_store.StoreError as e:
        raise ValueError("The publisher of this dashboard no longer exists. Publish the dashboard again.") from e
    if not principal["active"]:
        raise ValueError("The publisher of this dashboard is deactivated. Publish the dashboard again.")
    with governance.as_principal(principal):
        yield


def execute_dataset(sql: str, params: dict[str, Any], *, catalog: str = "", schema: str = "",
                    declared: list[dict[str, Any]] | None = None,
                    cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Render and run one dataset query. Returns {columns, rows, truncated, ms}; raises ValueError or EngineError.
    Datasets only read: anything the SQL guard classifies as a write is refused, whoever runs it, and the connection itself is read-only, so a SELECT that
    calls a side-effecting function fails too. The statement runs as the current principal through the governed engine (grants, row filters and masks apply).
    With `cancelled` (job runs) a busy DuckDB warehouse is waited for instead of failing."""
    if not sql.strip():
        raise ValueError("The dataset has no SQL")
    engine = get_engine()
    statement = store.render_sql(sql, store.merge_params(declared, params), engine.name)
    written = sqlguard.write_kind(statement)
    if written is not None:
        raise ValueError(f"A dataset must be a read query (SELECT, WITH, VALUES, SHOW or DESCRIBE), so this was not run. Found: {written}")
    statement = _context_statement(engine.name, catalog, schema) + statement
    started = time.perf_counter()
    try:
        with readonly.enforced():
            if cancelled is not None and engine.name == "duckdb":
                with duckdb_lock(timeout=None, what="a dashboard refresh", cancel=cancelled):
                    result = engine.execute(statement, ROW_LIMIT)
            else:
                result = engine.execute(statement, ROW_LIMIT)
    except LockCancelled as e:
        raise EngineError("Cancelled while waiting for the warehouse") from e
    return {"columns": result.columns, "rows": result.rows, "truncated": result.truncated,
            "ms": round((time.perf_counter() - started) * 1000)}


def filter_params(definition: dict[str, Any], filter_values: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Dataset parameter values selected by filter widgets bound to a parameter: {dataset_id: {param: value}}, typed as the page does (one implementation,
    `dashboard_pdf.viz.dataset_params`). A filter not named in `filter_values` keeps its saved default; filters left on All (empty) and filters bound to a
    column do not contribute."""
    normalized = pdf_viz.normalize(definition)
    filters = pdf_viz.all_filters(normalized)
    return {ds["id"]: params for ds in normalized["datasets"] if (params := pdf_viz.dataset_params(ds, filters, filter_values))}


def refresh(dash_id: str, filter_values: dict[str, Any] | None = None, *, cancelled: Callable[[], bool] | None = None,
            on_result: Callable[[dict[str, Any]], None] | None = None, keep: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Runs every dataset of the published definition (declared defaults, then the selections of the filter widgets: `filter_values` where given, the saved default of
    the rest) as the dashboard's credentials (see `published_credentials`) and records the outcome. Never raises for a failing dataset: its entry carries
    `error`. Raises LookupError when not published. With `keep`, the result of every dataset that ran is stored in it by dataset id (for the PDF snapshot).
    Returns {refreshed_at (None when cancelled), results: [{dataset (id), name, rows, ms, error}]}."""
    store.definition(dash_id, "published")
    try:
        with published_credentials(dash_id):
            return _refresh(dash_id, filter_values, cancelled, on_result, keep)
    except ValueError as e:  # the publisher is gone: every dataset fails the same way, and the outcome is still recorded
        definition = store.definition(dash_id, "published")
        results = [{"dataset": ds["id"], "name": ds["name"], "rows": None, "ms": 0, "error": str(e)} for ds in definition["datasets"]]
        for r in results:
            if on_result:
                on_result(r)
        return {"refreshed_at": store.record_refresh(dash_id, results), "results": results}


def _refresh(dash_id: str, filter_values: dict[str, Any] | None, cancelled: Callable[[], bool] | None,
             on_result: Callable[[dict[str, Any]], None] | None, keep: dict[str, dict[str, Any]] | None) -> dict[str, Any]:
    definition = store.definition(dash_id, "published")
    by_dataset = filter_params(definition, filter_values or {})
    results: list[dict[str, Any]] = []
    for ds in definition["datasets"]:
        if cancelled is not None and cancelled():
            break
        entry: dict[str, Any] = {"dataset": ds["id"], "name": ds["name"], "rows": None, "ms": 0, "error": None}
        started = time.perf_counter()
        try:
            out = execute_dataset(ds["sql"], by_dataset.get(ds["id"], {}), catalog=ds.get("catalog", ""), schema=ds.get("schema", ""),
                                  declared=ds.get("params"), cancelled=cancelled)
            entry["rows"], entry["ms"] = len(out["rows"]), out["ms"]
            if keep is not None:
                keep[ds["id"]] = out
        except (ValueError, EngineError) as e:
            entry["error"] = str(e)
            entry["ms"] = round((time.perf_counter() - started) * 1000)
        results.append(entry)
        if on_result:
            on_result(entry)
    refreshed_at = None if cancelled is not None and cancelled() else store.record_refresh(dash_id, results)
    if refreshed_at is not None:
        failed = [r["name"] for r in results if r["error"]]
        name = store.summary(dash_id)["name"]
        notify.emit("dashboard.refreshed", {
            "title": f"Dashboard {name} was refreshed",
            "body": f"{len(results) - len(failed)} of {len(results)} datasets refreshed" + (f"; failed: {', '.join(failed)}" if failed else "."),
            "url": f"/dashboards/{dash_id}/published", "dashboard_id": dash_id})
    return {"refreshed_at": refreshed_at, "results": results}


# ---------------------------------------------------------------- subscriptions (the `dashboard` job task)

def validate_task_config(config: dict[str, Any]) -> dict[str, Any]:
    """Normalized config of a `dashboard` task: {dashboard_id, subscribers, subject, use_filters, filter_values, attach_pdf, pdf_pages}. `attach_pdf` (default on) sends
    e-mail subscribers a PDF snapshot of `pdf_pages` (page ids in order; none means every page). Raises ValueError with a user message."""
    dash_id = str(config.get("dashboard_id") or "").strip()
    if not dash_id:
        raise ValueError("choose the dashboard to refresh")
    try:
        store.summary(dash_id)
    except LookupError as e:
        raise ValueError("the selected dashboard does not exist") from e
    if not rbac.can_object(governance.current_principal()["id"], "dashboard", dash_id, "CAN_VIEW"):
        raise ValueError("the selected dashboard does not exist")  # a hidden dashboard answers like a missing one
    raw = config.get("subscribers") or []
    if not isinstance(raw, list):
        raise ValueError("subscribers must be a list of destination ids or email addresses")
    subscribers = list(dict.fromkeys(str(s).strip() for s in raw if str(s).strip()))
    if len(subscribers) > MAX_SUBSCRIBERS:
        raise ValueError(f"a schedule can have at most {MAX_SUBSCRIBERS} subscribers")
    subject = str(config.get("subject") or "").strip()
    if len(subject) > MAX_SUBJECT:
        raise ValueError(f"the subject must be at most {MAX_SUBJECT} characters")
    values = config.get("filter_values") or {}
    if not isinstance(values, dict):
        raise ValueError("filter_values must be an object keyed by filter widget id")
    pages = config.get("pdf_pages") or []
    if not isinstance(pages, list) or not all(isinstance(p, str) and p.strip() for p in pages):
        raise ValueError("pdf_pages must be a list of dashboard page ids")
    pages = list(dict.fromkeys(p.strip() for p in pages))
    try:
        known = {p["id"] for p in store.definition(dash_id, "published").get("pages", [])}
    except LookupError:
        known = None  # not published yet: the pages are checked when the schedule runs
    if known is not None and not set(pages) <= known:
        raise ValueError("pdf_pages names a page this dashboard does not have")
    return {"dashboard_id": dash_id, "subscribers": subscribers, "subject": subject, "use_filters": bool(config.get("use_filters", False)), "filter_values": values,
            "attach_pdf": bool(config.get("attach_pdf", True)), "pdf_pages": pages}


def dashboard_url(dash_id: str) -> str:
    return f"{auth_config.frontend_url()}/dashboards/{dash_id}/published"


def _is_mailto(url: str) -> bool:
    return url.lower().startswith(("mailto://", "mailtos://"))


def _notify(subscribers: list[str], title: str, body: str, log_line: Callable[[str], None], *, email_body: str | None = None,
            attachments: list[tuple[str, bytes]] | None = None) -> list[str]:
    """Delivers the message to every subscriber that resolves to a destination. Returns the failures. E-mail subscribers get `email_body` (default: `body`)
    and the `attachments`; the other destinations get the plain message, since a webhook has no place for a file."""
    failures: list[str] = []
    emails = [s for s in subscribers if "@" in s]
    for s in subscribers:
        if s in emails:
            continue
        try:
            d = destinations_store.get(s, with_url=True)
        except destinations_store.NotFound:
            log_line(f"Subscriber '{s}' is neither an existing destination nor an email address; skipped")
            continue
        ok, err = notifier.send(d["url"], title, body, "INFO")
        destinations_store.record_delivery(d["id"], ok, err)
        log_line(f"Notified destination '{d['name']}'" if ok else f"Could not notify destination '{d['name']}': {err}")
        if not ok:
            failures.append(d["name"])
    if emails:
        mail = next((d for d in destinations_store.list_all(with_url=True) if _is_mailto(d["url"])), None)
        if mail is None:
            log_line(f"No email destination is configured, so {len(emails)} email subscriber(s) were not notified. "
                     "Add a mailto:// destination to send email")
        else:
            url = mail["url"] + ("&" if "?" in mail["url"] else "?") + "to=" + ",".join(quote(e, safe="@") for e in emails)
            ok, err = notifier.send(url, title, body if email_body is None else email_body, "INFO", attachments=attachments)
            destinations_store.record_delivery(mail["id"], ok, err)
            log_line(f"Emailed {len(emails)} subscriber(s) through '{mail['name']}'" + (" with the PDF snapshot attached" if attachments else "") if ok
                     else f"Could not email subscribers through '{mail['name']}': {err}")
            if not ok:
                failures.append(mail["name"])
    return failures


def _pdf_snapshot(dash_id: str, config: dict[str, Any], kept: dict[str, dict[str, Any]], body: str, log_line: Callable[[str], None],
                  cancelled: Callable[[], bool]) -> tuple[str, list[tuple[str, bytes]] | None, str | None]:
    """The e-mail body and attachments of a schedule run: the dashboard as a PDF, which Databricks sends to every e-mail subscriber. It draws the datasets the
    refresh just ran (not run twice), as the schedule's run-as person. A snapshot that cannot be made is left out and the message says so (the last item is then
    the reason, so the run is recorded as failed); one over the 9 MB e-mail limit is left out the way Databricks does, with the size in the message."""
    from app.dashboard_pdf import service  # lazy: loads matplotlib
    try:
        deadline = time.monotonic() + service.RENDER_TIMEOUT_SECONDS
        while True:
            try:
                running = service.start(dash_id, page_ids=config.get("pdf_pages") or None, filter_values=config.get("filter_values") if config.get("use_filters") else None, prefetched=kept)
                break
            except service.PdfBusy:  # other snapshots are being made: wait for a free place
                if cancelled() or time.monotonic() >= deadline:
                    raise
                time.sleep(1)
        snapshot = running.wait(cancelled)
    except PdfCancelled:
        raise
    except Exception as e:  # noqa: BLE001 - rendering must never stop subscribers from hearing about the refresh
        reason = str(e).strip() or type(e).__name__
        log_line(f"PDF snapshot failed: {reason}")
        return f"{body}\n\nThe PDF snapshot could not be created ({reason}). Open the dashboard to see it.", None, reason
    log_line(f"PDF snapshot: {snapshot.pages} page(s), {len(snapshot.pdf) / 1024:.0f} KB")
    for note in snapshot.notes:
        log_line(f"PDF snapshot: {note}")
    if len(snapshot.pdf) > service.MAX_BYTES:
        size = f"{len(snapshot.pdf) / 1024 / 1024:.1f} MB"
        log_line(f"PDF snapshot is {size}, over the {service.MAX_BYTES // 1024 // 1024} MB e-mail limit, so it is not attached")
        return f"{body}\n\nThe dashboard PDF is {size}, over the {service.MAX_BYTES // 1024 // 1024} MB e-mail limit, so it is not attached. Open the dashboard to see it.", None, None
    return f"{body}\n\nA PDF snapshot of the dashboard is attached ({snapshot.filename}).", [(snapshot.filename, snapshot.pdf)], None


def run_dashboard_task(config: dict[str, Any], log_line: Callable[[str], None], cancelled: Callable[[], bool]) -> tuple[bool, str | None]:
    """Refresh the published dashboard and notify subscribers. Fails with the first dataset error (subscribers are
    then not notified, since the snapshot is incomplete) or when a notification could not be delivered."""
    dash_id = str(config.get("dashboard_id") or "")
    try:
        dash = store.summary(dash_id)
    except LookupError as e:
        reason = store.IN_TRASH if e.args == (store.IN_TRASH,) else "The dashboard no longer exists"  # a trashed dashboard is not refreshed (its schedules are paused too)
        log_line(f"Error: {reason[0].lower()}{reason[1:]}")
        return False, reason
    if not rbac.can_object(governance.current_principal()["id"], "dashboard", dash_id, "CAN_VIEW"):
        log_line("Error: the run-as user can no longer view this dashboard")
        return False, "The run-as user can no longer view this dashboard"
    log_line(f"Refreshing dashboard '{dash['name']}'")

    def log_result(r: dict[str, Any]) -> None:
        log_line(f"{r['name']}: {r['rows']} rows in {r['ms']} ms" if r["error"] is None else f"{r['name']}: failed in {r['ms']} ms: {r['error']}")

    subscribers = config.get("subscribers") or []
    kept: dict[str, dict[str, Any]] | None = {} if config.get("attach_pdf", True) and any("@" in s for s in subscribers) else None  # only e-mail carries the PDF
    try:
        results = refresh(dash_id, config.get("filter_values") if config.get("use_filters") else None, cancelled=cancelled, on_result=log_result, keep=kept)["results"]
    except LookupError:
        log_line("Error: the dashboard is not published; publish it to refresh it")
        return False, "The dashboard is not published"
    if cancelled():
        return False, "Cancelled"
    failed = next((r for r in results if r["error"] is not None), None)
    if failed is not None:
        return False, f"Dataset '{failed['name']}' failed: {failed['error'].splitlines()[0]}"
    if not subscribers:
        log_line("No subscribers to notify")
        return True, None
    subject = (config.get("subject") or "").strip() or f"Dashboard snapshot: {dash['name']}"
    body = "\n".join([f"Dashboard: {dash['name']}", dashboard_url(dash_id), "", "Datasets refreshed:"]
                     + [f"- {r['name']}: {r['rows']} rows" for r in results])
    email_body, attachments, pdf_failure = body, None, None
    if kept is not None:
        try:
            email_body, attachments, pdf_failure = _pdf_snapshot(dash_id, config, kept, body, log_line, cancelled)
        except PdfCancelled:
            return False, "Cancelled"
    failures = _notify(subscribers, subject, body, log_line, email_body=email_body, attachments=attachments)
    if failures:
        return False, "Could not notify: " + ", ".join(failures)
    if pdf_failure:
        return False, f"Subscribers were notified without the PDF snapshot: {pdf_failure}"
    return True, None
