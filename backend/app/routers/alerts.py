# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import json
import logging
import re
import statistics
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from app import pagination as pg
from app.pagination_routes import bounded, paged
from app import diagnostics, notifier, notify, workers
from app.auth import rbac
from app.cron import parse_cron
from app.engines import EngineError
from app.engines import statement as statement_ctx
from app.governance import context as governance
from app.governance import lineage_capture
from app.governance.rewrite import DataPolicyDenied
from app.routers import warehouses
from app.routers.ml_permissions import require_level
from app.routers.settings import audit, current_principal
from app.routers.sql import ParamValue, bind_params, run_and_log
from app.stores import alerts as store
from app.stores import compute
from app.stores import notify as notify_store
from app.stores import settings as settings_store
from app.stores import workspace, workspace_items
from app.stores import destinations as workspace_destinations
from app.stores import queries as queries_store

router = APIRouter(prefix="/api/alerts", tags=["alerts"])
log = logging.getLogger("alerts")

Operator = Literal[">", ">=", "<", "<=", "==", "!=", "is_null", "is_not_null"]
EmptyState = Literal["UNKNOWN", "OK", "TRIGGERED", "ERROR"]
Frequency = Literal["once", "always", "interval"]
Aggregation = Literal["first", "sum", "avg", "count", "count_distinct", "min", "max", "median", "stddev"]
MAX_AGGREGATED_ROWS = 100_000
SCHEDULER_TICK_SECONDS = 5
EVALUATION_WORKERS = 8  # alerts evaluated at the same time: a slow query never holds back the others
EVALUATION_TIMEOUT_SECONDS = 600  # a query that runs longer is stopped and the evaluation is an ERROR
LATE_SLOT_SECONDS = 300  # a scheduled slot found later than this (the server was down) is skipped: the next slot runs, not a burst of old ones
MIN_RETRIGGER_SECONDS = 60
TIMEZONES = sorted(z for z in available_timezones() if "/" in z or z == "UTC")  # what the schedule editor offers: IANA names, as Databricks takes a Java time zone id
MAX_RETRIGGER_SECONDS = 31 * 86400
MAX_SUBSCRIBERS = 50
_EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


class DestinationCreate(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    label: str | None = Field(None, max_length=100)


class AlertCreate(BaseModel):
    name: str = Field(min_length=1, max_length=store.NAME_MAX)
    query_id: str
    column_name: str | None = None
    aggregation: Aggregation = "first"
    operator: Operator
    threshold: str | None = None  # a static value, or leave it empty and name `threshold_column`
    threshold_column: str | None = Field(None, max_length=200)  # a column of the query result to compare with (Databricks `threshold.column`); instead of a static value
    threshold_aggregation: Aggregation = "first"  # how that column is reduced, like `aggregation` for the checked column
    empty_state: EmptyState = "UNKNOWN"
    schedule_cron: str | None = Field(None, max_length=200)  # Quartz (6 or 7 fields) or Unix (5 fields); the time zone is `schedule_timezone`
    schedule_timezone: str = Field("UTC", max_length=64)
    warehouse_id: str | None = None  # the SQL warehouse that runs the query; none: the engine the saved query names
    paused: bool = False
    notify_subject: str | None = Field(None, max_length=300)
    notify_body: str | None = Field(None, max_length=4000)
    notify_frequency: Frequency = "once"
    retrigger_seconds: int | None = Field(None, ge=MIN_RETRIGGER_SECONDS, le=MAX_RETRIGGER_SECONDS)  # "At most every": needed with notify_frequency interval
    notify_on_ok: bool = False
    subscribers: list[str] = []  # e-mail addresses told through the workspace mail server
    destination_ids: list[str] = []
    destination_urls: list[DestinationCreate] = []  # Apprise URLs owned by this alert
    parent_id: str | None = None  # workspace folder to file the alert in; default: Home


class AlertPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=store.NAME_MAX)
    query_id: str | None = None
    column_name: str | None = None
    aggregation: Aggregation | None = None
    operator: Operator | None = None
    threshold: str | None = None
    threshold_column: str | None = Field(None, max_length=200)
    threshold_aggregation: Aggregation | None = None
    empty_state: EmptyState | None = None
    schedule_cron: str | None = Field(None, max_length=200)
    schedule_timezone: str | None = Field(None, max_length=64)
    warehouse_id: str | None = None
    paused: bool | None = None
    notify_subject: str | None = Field(None, max_length=300)
    notify_body: str | None = Field(None, max_length=4000)
    notify_frequency: Frequency | None = None
    retrigger_seconds: int | None = Field(None, ge=MIN_RETRIGGER_SECONDS, le=MAX_RETRIGGER_SECONDS)
    notify_on_ok: bool | None = None
    subscribers: list[str] | None = None
    favorite: bool | None = None
    destination_ids: list[str] | None = None


class CloneAlert(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=store.NAME_MAX)
    parent_id: str | None = None


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(status_code=400, detail=f"Unknown time zone '{name}'. Use an IANA name such as UTC or America/New_York")


def _schedule(cron: str, timezone_name: str):
    """(parsed expression, zone) of a schedule, or a 400 that says what is wrong with it."""
    zone = _zone(timezone_name)
    try:
        parsed = parse_cron(" ".join(cron.split()))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Schedule: {e}")
    if parsed.next_after(int(time.time() * 1000), zone) is None:
        raise HTTPException(status_code=400, detail="Schedule: this expression never fires")
    return parsed, zone


def _clean_subscribers(addresses: list[str]) -> list[str]:
    out: list[str] = []
    for raw in addresses:
        address = raw.strip().lower()
        if not _EMAIL.match(address) or len(address) > 320:
            raise HTTPException(status_code=400, detail=f"'{raw.strip()}' is not an e-mail address")
        if address not in out:
            out.append(address)
    if len(out) > MAX_SUBSCRIBERS:
        raise HTTPException(status_code=400, detail=f"An alert can notify at most {MAX_SUBSCRIBERS} e-mail addresses. Use a notification destination for more")
    return out


def _validate(a: dict[str, Any], *, check_query: bool) -> None:
    """Checks an alert about to be saved. The query is checked when it is new or changed: an alert whose query was deleted can still be paused, renamed or pointed elsewhere."""
    if not a["name"].strip():
        raise HTTPException(status_code=400, detail="An alert name is required")
    if check_query and queries_store.get(a["query_id"]) is None:
        raise HTTPException(status_code=400, detail="Query not found")
    if a["operator"] not in ("is_null", "is_not_null") and not (a.get("threshold_column") or (a["threshold"] or "").strip()):
        raise HTTPException(status_code=400, detail="A threshold is required for this condition: a static value or a column of the query result")
    if a["schedule_cron"] is not None:
        _schedule(a["schedule_cron"], a["schedule_timezone"])
    if a["notify_frequency"] == "interval" and not a["retrigger_seconds"]:
        raise HTTPException(status_code=400, detail="Choose how often to notify again (At most every) for this notification frequency")
    for field_name, what in (("notify_subject", "Message subject"), ("notify_body", "Message body")):
        try:
            notifier.validate_template(a.get(field_name), what)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))


def _resolve_threshold(fields: dict[str, Any], current: dict[str, Any] | None = None) -> None:
    """A threshold is a static value or a column of the result, never both. Settles what is stored from what the caller sent (`fields`) and, on an update, the saved alert
    (`current`): naming a column clears the static value, giving a static value clears the column, sending both is refused, and a column that is gone takes its aggregation with it."""
    if isinstance(fields.get("threshold_column"), str):
        fields["threshold_column"] = fields["threshold_column"].strip() or None
    static = (fields.get("threshold") or "").strip() if "threshold" in fields else ""
    column = fields.get("threshold_column")
    if static and column:
        raise HTTPException(status_code=400, detail="Compare with a static value or with a column of the query result, not both")
    if column:
        fields["threshold"] = None
    elif static:
        fields["threshold_column"] = None
    if (fields["threshold_column"] if "threshold_column" in fields else (current or {}).get("threshold_column")) is None:
        fields["threshold_aggregation"] = "first"


def _check_warehouse(p: dict[str, Any], warehouse_id: str | None) -> None:
    """The SQL warehouse an alert runs on exists and the person saving the alert may use it."""
    if warehouse_id is None:
        return
    try:
        w = compute.get_warehouse(warehouse_id)
    except settings_store.NotFound:
        raise HTTPException(status_code=400, detail="SQL warehouse not found")
    if not rbac.can_object(p["id"], "warehouse", w["id"], "CAN_USE"):
        raise HTTPException(status_code=403, detail=f"requires CAN_USE on warehouse {w['name']}")


def _describe(url: str) -> dict[str, str]:
    try:
        return notifier.validate(url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _check_destinations(ids: list[str]) -> list[str]:
    ids = list(dict.fromkeys(ids))
    known = {d["id"] for d in workspace_destinations.list_all()}
    missing = [i for i in ids if i not in known]
    if missing:
        raise HTTPException(status_code=400, detail="Notification destination not found")
    return ids


def _viewable_query(pid: str, query_id: str) -> dict[str, Any] | None:
    """The saved query when the principal `pid` may view it, else None."""
    q = queries_store.get(query_id)
    return q if q and rbac.can_object(pid, "query", query_id, "CAN_VIEW") else None


def _next_run(alert: dict[str, Any]) -> str | None:
    """When the schedule fires next (ISO, UTC), none for an alert with no schedule or a paused one."""
    if not alert["schedule_cron"] or alert["paused"]:
        return None
    try:
        parsed = parse_cron(alert["schedule_cron"])
        due = parsed.next_after(int(time.time() * 1000), ZoneInfo(alert["schedule_timezone"]))
    except (ValueError, ZoneInfoNotFoundError):
        return None
    return datetime.fromtimestamp(due / 1000, timezone.utc).isoformat(timespec="seconds") if due else None


RUN, MANAGE = "CAN_RUN", "CAN_MANAGE"  # the two levels of a Databricks alert ACL: CAN_RUN sees, runs and subscribes, CAN_MANAGE edits, shares and deletes
_PRIVATE = ("Workspace items are private: this alert is open only to its creator, workspace administrators and the people or groups it is shared with. "
            "Its creator can share it from the Share button")
_NEEDS_MANAGE = "Only the alert's creator, an admin or someone with CAN_MANAGE on it can change, share, move or delete it"


def _holds(p: dict[str, Any], alert_id: str, level: str) -> bool:
    return rbac.can_object(p["id"], "alert", alert_id, level)


def _out(alert: dict[str, Any], p: dict[str, Any], stars: set[str] | None = None) -> dict[str, Any]:
    """The alert as the caller sees it: the name and statement of its query only when the caller may view that query, else a placeholder. `my_level` is the caller's level on
    the alert (CAN_MANAGE or CAN_RUN), `favorite` is the caller's own star."""
    stars = stars if stars is not None else store.starred(p["username"])
    q = queries_store.get(alert["query_id"])
    shown = _viewable_query(p["id"], alert["query_id"])
    known = {d["id"] for d in workspace_destinations.list_all()}
    linked = [d for d in store.linked_destination_ids(alert["id"]) if d in known]
    warehouse = None
    if alert["warehouse_id"]:
        try:
            warehouse = compute.get_warehouse(alert["warehouse_id"])["name"]
        except settings_store.NotFound:
            warehouse = None
    return {**alert, "favorite": alert["id"] in stars, "query_name": (shown["name"] if shown else "Private item") if q else None,
            "query_statement": shown["statement"] if shown else None,
            "warehouse_name": warehouse,
            "destination_ids": linked, "next_run_at": _next_run(alert),
            "destination_count": len(store.destinations(alert["id"])) + len(linked) + len(alert["subscribers"]),
            "my_level": MANAGE if _holds(p, alert["id"], MANAGE) else RUN if _holds(p, alert["id"], RUN) else None}


def _require(p: dict[str, Any], alert: dict[str, Any] | None, level: str) -> dict[str, Any]:
    """The alert when `p` holds `level` on it, through the resolver. As for every workspace item, one the caller may not see and one that does not exist answer the same 403
    (a missing one is a 404 only for an administrator), so a hidden alert cannot be told from a missing one; someone who sees it but lacks `level` gets a 403 that says what
    is needed."""
    if alert is None and rbac.has_permission(p["id"], "admin.manage"):
        raise HTTPException(status_code=404, detail="Alert not found")
    if alert is None or not _holds(p, alert["id"], RUN):
        raise HTTPException(status_code=403, detail=_PRIVATE)
    if level != RUN and not _holds(p, alert["id"], level):
        raise HTTPException(status_code=403, detail=_NEEDS_MANAGE)
    return alert


def _load(p: dict[str, Any], alert_id: str, level: str) -> dict[str, Any]:
    """The live alert when `p` holds `level` on it. One in the Trash answers 404 to people who could have seen it, so a second delete says what happened."""
    raw = store.get_any(alert_id)
    if raw is not None and raw["trashed_at"] and _holds(p, alert_id, RUN):
        raise HTTPException(status_code=404, detail="Alert is in the Trash. Restore it from the workspace Trash first")
    return _require(p, store.get(alert_id), level)


def _number(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _condition_met(value: Any, operator: str, threshold: str | None) -> bool:
    if operator == "is_null":
        return value is None
    if operator == "is_not_null":
        return value is not None
    if value is None:
        return False  # comparisons against NULL are never true
    assert threshold is not None
    left, right = _number(value), _number(threshold)
    if left is not None and right is not None:
        a, b = left, right
    elif isinstance(value, bool) and threshold.strip().lower() in ("true", "false"):
        a, b = value, threshold.strip().lower() == "true"
    else:
        a, b = str(value), threshold
    return {">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b, "==": a == b, "!=": a != b}[operator]  # type: ignore[operator]


class _AggregationError(ValueError):
    pass


def _aggregate(values: list[Any], aggregation: str, column: str) -> Any:
    """Reduce a result column to one value the way SQL aggregates do: NULLs are ignored and an empty input gives NULL (0 for counts)."""
    present = [v for v in values if v is not None]
    if aggregation == "count":
        return len(present)
    if aggregation == "count_distinct":
        return len({json.dumps(v, sort_keys=True, default=str) for v in present})
    if not present:
        return None
    numbers = [_number(v) for v in present]
    if aggregation in ("min", "max"):
        pick = min if aggregation == "min" else max
        if all(n is not None for n in numbers):
            return pick(present, key=lambda v: float(v))
        return pick(present, key=str)
    if any(n is None for n in numbers):
        raise _AggregationError(f"Column '{column}' has non-numeric values, so {aggregation} cannot be computed")
    nums = [float(n) for n in numbers if n is not None]
    if aggregation == "sum":
        return sum(int(v) for v in present) if all(isinstance(v, int) and not isinstance(v, bool) for v in present) else sum(nums)
    if aggregation == "avg":
        return statistics.fmean(nums)
    if aggregation == "median":
        return statistics.median(nums)
    return statistics.stdev(nums) if len(nums) > 1 else None  # sample standard deviation, like STDDEV in SQL


def _display(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, float):
        return str(round(value, 10))
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    return str(value)


class NotAllowed(Exception):
    """The person who runs an alert by hand may not run what it needs (see the query, use the warehouse, read the data): nothing is recorded, they are told."""


@dataclass
class Outcome:
    state: str
    value: str | None = None
    error: str | None = None
    columns: list[str] = field(default_factory=list)  # what a message shows of the result: the first rows, or the one aggregated row
    rows: list[list[Any]] = field(default_factory=list)
    threshold: str | None = None  # what the value was compared with in this evaluation: the static value, or what the reference column held


ORDERING_OPERATORS = (">", ">=", "<", "<=")


def _reduce(rows: list[list[Any]], index: int, aggregation: str, column: str) -> Any:
    """The first row's value of a result column, or its aggregate over every row."""
    return rows[0][index] if aggregation == "first" else _aggregate([r[index] for r in rows], aggregation, column)


def _threshold_used(alert: dict[str, Any], names: list[str], rows: list[list[Any]]) -> tuple[str | None, str | None]:
    """(threshold, error) for one evaluation. A static threshold is itself. A reference column is read from the result (the first row, or the aggregate over every row, like the
    checked column) and must exist, hold a value and, for > >= < <=, be a number: anything else is an ERROR that says which."""
    operator = alert["operator"]
    if operator in ("is_null", "is_not_null"):
        return None, None
    ref = alert["threshold_column"]
    if not ref:
        return alert["threshold"], None
    if ref not in names:
        return None, f"Threshold column '{ref}' is not in the query result"
    aggregation = alert["threshold_aggregation"] or "first"
    label = ref if aggregation == "first" else f"{aggregation}({ref})"
    try:
        raw = _reduce(rows, names.index(ref), aggregation, ref)
    except _AggregationError as e:
        return None, f"Threshold: {e}"
    if raw is None:
        return None, f"Threshold column '{label}' has no value (NULL), so there is nothing to compare with"
    if operator in ORDERING_OPERATORS and _number(raw) is None:
        return None, f"Threshold column '{label}' is '{_display(raw)}', which is not a number, so it cannot be compared with {operator}"
    return _display(raw), None


def _run_query(alert: dict[str, Any], q: dict[str, Any], statement: str, row_limit: int) -> dict[str, Any]:
    """Runs the alert's statement on the SQL warehouse chosen for the alert (started when it is stopped), else on the engine of the saved query, and stops it after
    EVALUATION_TIMEOUT_SECONDS."""
    principal = governance.current_principal()
    run_id = uuid.uuid4().hex
    timed_out = threading.Event()

    def stop() -> None:
        timed_out.set()
        statement_ctx.cancel(run_id, principal.get("id") or principal["username"])

    timer = threading.Timer(EVALUATION_TIMEOUT_SECONDS, stop)
    timer.daemon = True
    timer.start()
    try:
        with lineage_capture.entity("DBSQL_QUERY", alert["query_id"], sql_query_id=alert["query_id"], alert_id=alert["id"]):  # what the query writes names the saved query and the alert
            if alert["warehouse_id"]:
                w = warehouses.open_warehouse(alert["warehouse_id"], principal)
                w = warehouses.wake_warehouse(w)
                with compute.query_slot(w["id"], statement, principal["username"]) as info:
                    result = run_and_log(statement, engine=w["engine"], schema_name=q["schema_name"], row_limit=row_limit, source="Alert", run_id=run_id)
                    info["rows"] = result["row_count"]
                return result
            return run_and_log(statement, engine=q["engine"], schema_name=q["schema_name"], row_limit=row_limit, source="Alert", run_id=run_id)
    except EngineError as e:
        if timed_out.is_set():
            raise EngineError(f"The query ran longer than {EVALUATION_TIMEOUT_SECONDS} seconds and was stopped") from e
        raise
    finally:
        timer.cancel()


def _evaluate_query(alert: dict[str, Any], trigger: str) -> Outcome:
    """Run the alert's query and return the outcome. Whoever runs it (the alert owner when scheduled, the caller when evaluated by hand) must still be able to view the query
    and use the warehouse. A scheduled run that cannot is an ERROR evaluation; a person who runs it by hand without that right is refused (`NotAllowed`) and nothing is
    recorded, so someone with less access cannot turn the alert red for everyone."""
    manual = trigger == "manual"
    q = queries_store.get(alert["query_id"])
    if q is None:
        return Outcome("ERROR", error="The query for this alert no longer exists")
    principal = governance.current_principal()
    if not rbac.can_object(principal["id"], "query", alert["query_id"], "CAN_VIEW"):
        if manual:
            raise NotAllowed("You cannot view the query this alert runs")
        return Outcome("ERROR", error="The user running this alert can no longer view its query")
    aggregation = alert.get("aggregation") or "first"
    needs_every_row = aggregation != "first" or bool(alert["threshold_column"] and alert["operator"] not in ("is_null", "is_not_null")
                                                     and alert["threshold_aggregation"] != "first")
    try:
        statement = bind_params(q["statement"], {k: ParamValue(**v) for k, v in q["parameters"].items()})
        result = _run_query(alert, q, statement, MAX_AGGREGATED_ROWS if needs_every_row else 1)
    except DataPolicyDenied as e:
        if manual:
            raise NotAllowed(str(e)) from e
        return Outcome("ERROR", error=str(e))
    except HTTPException as e:  # the warehouse refuses the person who runs the alert
        if manual:
            raise NotAllowed(str(e.detail)) from e
        return Outcome("ERROR", error=f"The SQL warehouse of this alert cannot be used: {e.detail}")
    except (EngineError, ValueError, settings_store.StoreError) as e:
        return Outcome("ERROR", error=str(e))
    names = [c["name"] for c in result["columns"]]
    if not result["rows"]:
        state = alert["empty_state"]
        return Outcome(state, error="Query returned no rows" if state == "ERROR" else None, columns=names)
    column = alert["column_name"] or names[0]
    if column not in names:
        return Outcome("ERROR", error=f"Column '{column}' is not in the query result", columns=names, rows=result["rows"][:notifier.RESULT_ROWS])
    index = names.index(column)
    if needs_every_row and result["truncated"]:
        return Outcome("ERROR", error=f"The query returned more than {MAX_AGGREGATED_ROWS} rows. Aggregate in the query instead.")
    threshold, problem = _threshold_used(alert, names, result["rows"])
    if problem:
        return Outcome("ERROR", error=problem, columns=names, rows=result["rows"][:notifier.RESULT_ROWS])
    if aggregation == "first":
        value = result["rows"][0][index]
        shown_columns, shown_rows = names, result["rows"][:1]
    else:
        try:
            value = _aggregate([r[index] for r in result["rows"]], aggregation, column)
        except _AggregationError as e:
            return Outcome("ERROR", error=str(e))
        shown_columns, shown_rows = [f"{aggregation}({column})"], [[value]]  # the variables of a message hold the aggregated result, as in Databricks
    met = _condition_met(value, alert["operator"], threshold)
    return Outcome("TRIGGERED" if met else "OK", _display(value), None, shown_columns, shown_rows, threshold)


def evaluate(alert: dict[str, Any], trigger: Literal["manual", "schedule"], failure: str | None = None) -> dict[str, Any] | None:
    """Evaluate the alert as the current principal. `failure` records an ERROR evaluation with that message instead of running the query (the alert's owner is gone).
    A scheduled evaluation also decides, in the same transaction that records it, whether the subscribers are told (`notifier.should_notify`); a manual one never notifies,
    like Databricks, where only scheduled runs send notifications."""
    evaluated_at = store.now_iso()
    t0 = time.perf_counter()
    outcome = Outcome("ERROR", error=failure) if failure else _evaluate_query(alert, trigger)
    duration_ms = round((time.perf_counter() - t0) * 1000)
    scheduled = trigger == "schedule"
    recorded = store.record_evaluation(alert["id"], evaluated_at=evaluated_at, state=outcome.state, value=outcome.value, error=outcome.error, duration_ms=duration_ms, trigger=trigger,
                                       decide=notifier.should_notify if scheduled else None, pending={"columns": outcome.columns, "rows": outcome.rows[:notifier.RESULT_ROWS]},
                                       threshold=outcome.threshold)
    if recorded is None:
        return None
    if scheduled:
        if outcome.state == "ERROR":
            diagnostics.capture("background", "Alert query failed", source="alert.run", group=f"alert:{alert['id']}", context={"alert_id": alert["id"], "evaluation_id": recorded["id"]})
        else:
            diagnostics.succeeded("alert.run", f"alert:{alert['id']}")
    if recorded["notify"]:
        _announce(alert["id"], recorded["id"], state=outcome.state, previous=recorded["previous"], value=outcome.value, threshold=outcome.threshold, error=outcome.error,
                  evaluated_at=evaluated_at, result={"columns": outcome.columns, "rows": outcome.rows})
    return {"evaluated_at": evaluated_at, "state": outcome.state, "value": outcome.value, "threshold": outcome.threshold, "error": outcome.error, "duration_ms": duration_ms,
            "trigger": trigger, "notified": recorded["notify"]}


def _announce(alert_id: str, evaluation_id: int, *, state: str, previous: str, value: str | None, threshold: str | None, error: str | None, evaluated_at: str,
              result: dict[str, Any]) -> None:
    """Tell the alert's destinations and subscribers (in the background, with retries) and its owner (through their own notification channels) about one evaluation."""
    alert = store.get(alert_id)
    if alert is None:
        return
    owner = settings_store.principal_by_username(alert["owner"])  # the message names the query only when the alert's owner may view it
    q = _viewable_query(owner["id"], alert["query_id"]) if owner else None
    ctx = notifier.context(alert, state=state, previous=previous, value=value, threshold=threshold, error=error, evaluated_at=evaluated_at, query_name=q["name"] if q else None,
                           result=result)
    notifier.deliver_async(alert, ctx, evaluation_id)
    notify.emit("alert.triggered", {"title": f"Alert {alert['name']} is {state}", "body": notifier.render(notifier.DEFAULT_BODY, ctx), "url": f"/alerts/detail?id={alert['id']}",
                                    "owner": alert["owner"], "alert_id": alert["id"], "kind": "success" if state == "OK" else "failure" if state == "ERROR" else "warning"})


def _replay_pending(before: str) -> None:
    """Sends the notifications a stopped server decided on but never finished sending (`store.pending_notifications`). At least once: a destination that was already told
    before the stop is told again."""
    for e in store.pending_notifications(before):
        alert = store.get(e["alert_id"])
        if alert is None:
            store.record_evaluation_delivery(e["id"], [], [])
            continue
        data = e["pending_data"] or {}
        try:
            _announce(alert["id"], e["id"], state=e["state"], previous=data.get("previous", "UNKNOWN"), value=e["value"], threshold=e["threshold"], error=e["error"],
                      evaluated_at=e["evaluated_at"], result={"columns": data.get("columns", []), "rows": data.get("rows", [])})
        except Exception:  # noqa: BLE001 - one alert must not keep the others from being told
            log.exception("could not resend the notification of alert %s evaluation %s", alert["id"], e["id"])


_pool = ThreadPoolExecutor(max_workers=EVALUATION_WORKERS, thread_name_prefix="alert-eval")
_running: set[str] = set()
_running_lock = threading.Lock()


def _run_scheduled(alert: dict[str, Any]) -> None:
    try:
        try:
            with governance.as_owner(alert["owner"]):  # the creator's data access, not the workspace owner's
                evaluate(alert, "schedule")
        except governance.IdentityGone as e:  # the creator was deleted or deactivated: the alert errors with that message and sends nothing as anyone else
            evaluate(alert, "schedule", failure=str(e))
    except Exception as e:  # noqa: BLE001 - one failing alert must not stop the others
        diagnostics.capture("background", e, source="scheduler:alert-scheduler", context={"alert_id": alert["id"]})
        log.exception("alert %s evaluation failed", alert["id"])
    finally:
        with _running_lock:
            _running.discard(alert["id"])


def _due_at(alert: dict[str, Any]) -> int | None:
    """When the alert's next scheduled slot opens (epoch ms) counting from the last slot taken, or none when its schedule can no longer fire."""
    try:
        reference = datetime.fromisoformat(alert["last_scheduled_at"] or alert["created_at"])
        return parse_cron(alert["schedule_cron"]).next_after(int(reference.timestamp() * 1000), ZoneInfo(alert["schedule_timezone"]))
    except (ValueError, ZoneInfoNotFoundError):
        return None


def _tick() -> None:
    now_ms = int(time.time() * 1000)
    for alert in store.scheduled():
        due = _due_at(alert)
        if due is None or due > now_ms:
            continue
        if not store.claim_schedule(alert["id"], alert["last_scheduled_at"], store.now_iso()):
            continue  # another tick, or another server process on the same data, took this slot
        if now_ms - due > LATE_SLOT_SECONDS * 1000:
            continue  # the server was down at the time: the slot is passed, the next one runs
        with _running_lock:
            if alert["id"] in _running:
                log.warning("alert %s is still running its previous evaluation: this slot is skipped", alert["id"])
                continue
            _running.add(alert["id"])
        _pool.submit(governance.thread_target(_run_scheduled), alert)


def _scheduler_loop() -> None:
    try:
        _replay_pending(store.now_iso())
    except Exception as e:  # noqa: BLE001
        diagnostics.capture("background", e, source="scheduler:alert-scheduler")
        log.exception("could not resend pending alert notifications")
    while True:
        time.sleep(SCHEDULER_TICK_SECONDS)
        try:
            _tick()
        except Exception as e:  # noqa: BLE001 - the evaluator must outlive any single failure
            diagnostics.capture("background", e, source="scheduler:alert-scheduler")
            log.exception("alert scheduler iteration failed")


if workers.is_primary():
    threading.Thread(target=_scheduler_loop, name="alert-scheduler", daemon=True).start()


@router.get("", **paged(None, ident=("id",)))
def list_alerts(search: str | None = None, state: str | None = None, owner: str | None = None,
                favorite: bool = False, modified_within_days: int | None = Query(None, ge=1), p: dict[str, Any] = Depends(current_principal)):
    """The alerts the caller may see: their own, those in a folder they can view, and everything for an administrator."""
    since = None
    if modified_within_days:
        since = (datetime.now(timezone.utc) - timedelta(days=modified_within_days)).isoformat(timespec="milliseconds")
    alerts = store.list_all(text=search, state=state, owner=owner, favorite_of=p["username"] if favorite else None, modified_since=since)
    with rbac.bulk():
        stars = store.starred(p["username"])
        return [_out(a, p, stars) for a in alerts if _holds(p, a["id"], RUN)]


@router.post("", status_code=201)
def create_alert(body: AlertCreate, p: dict[str, Any] = Depends(current_principal)):
    data = body.model_dump()
    destination_ids = _check_destinations(data.pop("destination_ids"))
    urls = data.pop("destination_urls")
    labelled = [(_describe(u["url"])["service"] if not (u["label"] or "").strip() else u["label"].strip(), u["url"].strip()) for u in urls]
    require_level(p, "query", data["query_id"], "CAN_VIEW")  # pointing at a query needs the right to view it
    folder = workspace.resolve_home(p["username"], data.pop("parent_id"))
    data["name"] = data["name"].strip()
    data["subscribers"] = _clean_subscribers(data["subscribers"])
    if data["notify_frequency"] != "interval":
        data["retrigger_seconds"] = None  # the interval belongs to "At most every" only
    _resolve_threshold(data)
    _validate(data, check_query=True)
    _check_warehouse(p, data["warehouse_id"])
    if folder is not None:
        require_level(p, "folder", folder, "CAN_EDIT")
        try:
            workspace_items.require_folder(folder)
        except LookupError:
            raise HTTPException(status_code=404, detail="Folder not found")
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    alert = store.create(**data, owner=p["username"])
    if folder is not None:
        workspace.place("alert", alert["id"], folder)
    if destination_ids:
        store.set_linked_destinations(alert["id"], destination_ids)
    for label, url in labelled:
        store.add_destination(alert["id"], label, url)
    return _out(alert, p)


@router.get("/{alert_id}")
def get_alert(alert_id: str, p: dict[str, Any] = Depends(current_principal)):
    return _out(_load(p, alert_id, RUN), p)


@router.patch("/{alert_id}")
def update_alert(alert_id: str, body: AlertPatch, p: dict[str, Any] = Depends(current_principal)):
    fields = body.model_dump(exclude_unset=True)
    favorite = fields.pop("favorite", None) if "favorite" in fields else None
    if "favorite" in body.model_fields_set and favorite is None:
        raise HTTPException(status_code=400, detail="favorite must not be null")
    current = _load(p, alert_id, MANAGE if fields else RUN)  # a favorite is the caller's own mark: seeing the alert is enough
    for key in ("name", "query_id", "operator", "empty_state", "aggregation", "threshold_aggregation", "paused", "notify_frequency", "notify_on_ok", "schedule_timezone", "subscribers"):
        if key in fields and fields[key] is None:
            raise HTTPException(status_code=400, detail=f"{key} must not be null")
    if fields.get("query_id") not in (None, current["query_id"]):
        require_level(p, "query", fields["query_id"], "CAN_VIEW")
    if "name" in fields:
        fields["name"] = fields["name"].strip()
    if "subscribers" in fields:
        fields["subscribers"] = _clean_subscribers(fields["subscribers"])
    if fields.get("warehouse_id") not in (None, current["warehouse_id"]):
        _check_warehouse(p, fields["warehouse_id"])
    destination_ids = fields.pop("destination_ids", None)
    if destination_ids is not None:
        destination_ids = _check_destinations(destination_ids)
    _resolve_threshold(fields, current)
    merged = {**current, **fields}
    if merged["notify_frequency"] != "interval" and merged["retrigger_seconds"] is not None:
        fields["retrigger_seconds"] = merged["retrigger_seconds"] = None  # the interval belongs to "At most every" only
    _validate(merged, check_query="query_id" in fields)
    if destination_ids is not None:
        store.set_linked_destinations(alert_id, destination_ids)
    updated = store.update(alert_id, fields)
    if updated is None:
        raise HTTPException(status_code=404, detail="Alert not found")
    if favorite is not None:
        store.set_starred(p["username"], alert_id, favorite)
    return _out(updated, p)


@router.post("/{alert_id}/clone", status_code=201)
def clone_alert(alert_id: str, body: CloneAlert | None = None, p: dict[str, Any] = Depends(current_principal)):
    """Copies an alert; the copy is paused, belongs to the caller and is filed next to the original (when the caller can edit that folder, else in their Home) unless `parent_id`
    says otherwise. Someone who can only view the original gets its settings and the workspace destinations, not the destination URLs its creator typed in (they hold secrets)."""
    src = _load(p, alert_id, RUN)
    require_level(p, "query", src["query_id"], "CAN_VIEW")  # the copy points at the same query
    body = body or CloneAlert()
    name = (body.name or "").strip() or f"Clone of {src['name']}"[:store.NAME_MAX]
    parent = workspace.resolve_home(p["username"], body.parent_id)
    if parent is not None:
        require_level(p, "folder", parent, "CAN_EDIT")
    elif not _holds(p, alert_id, MANAGE):
        parent = workspace.ensure_home(p["username"])
    try:
        copy = workspace_items.clone_item("alert", alert_id, name=name, parent_id=parent, owner=p["username"], with_secrets=_holds(p, alert_id, MANAGE))
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if src["warehouse_id"] and not rbac.can_object(p["id"], "warehouse", src["warehouse_id"], "CAN_USE"):
        store.update(copy["id"], {"warehouse_id": None})  # the copy runs as its maker, who may not use the original's warehouse
    return _out(store.get(copy["id"]), p)  # type: ignore[arg-type]


@router.delete("/{alert_id}")
def delete_alert(alert_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Moves the alert to the workspace Trash, where it can be restored or deleted for good."""
    _load(p, alert_id, MANAGE)
    if not store.trash(alert_id):
        raise HTTPException(status_code=404, detail="Alert not found")
    return {"ok": True}


class NewOwner(BaseModel):
    username: str = Field(min_length=1, max_length=200)


@router.put("/{alert_id}/owner")
def assign_owner(alert_id: str, body: NewOwner, p: dict[str, Any] = Depends(current_principal)):
    """Hands the alert to another active person (Databricks: Share > Assign new owner, for a workspace admin, for example when the owner left). Trashed alerts can be handed
    over too. The alert stays in the folder it is filed in, so the access it gets from that folder does not change; the previous owner keeps nothing unless granted. Naming
    the current owner again changes nothing."""
    if not rbac.has_permission(p["id"], "admin.manage"):
        raise HTTPException(status_code=403, detail="Only a workspace administrator can assign a new owner")
    alert = store.get_any(alert_id)
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")
    person = settings_store.principal_by_username(body.username.strip())
    if person is None:
        raise HTTPException(status_code=400, detail=f"There is no active user named {body.username.strip()}")
    if alert["owner"] != person["username"]:
        if ("alert", alert_id) not in workspace.placements():
            try:
                workspace.place("alert", alert_id, workspace.default_parent(alert["owner"]) if alert["owner"] in workspace.PLACEHOLDER_OWNERS else workspace.ensure_home(alert["owner"]))
            except (LookupError, ValueError):
                pass  # its folder is in the Trash: the alert then lives in the new owner's home
        store.set_owner(alert_id, person["username"])
        audit(p, "alert.owner.assign", "alert", alert_id, alert["name"], {"from": alert["owner"], "to": person["username"]})
    return _out(store.get_any(alert_id), p)  # type: ignore[arg-type]


@router.post("/{alert_id}/evaluate")
def evaluate_now(alert_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Run now: evaluates the alert as the caller (CAN_RUN) and records it in the history. Like Databricks, this never sends notifications: only scheduled runs do."""
    alert = _load(p, alert_id, RUN)
    try:
        evaluation = evaluate(alert, "manual")
    except NotAllowed as e:
        raise HTTPException(status_code=403, detail=str(e))
    if evaluation is None:
        raise HTTPException(status_code=404, detail="Alert not found")
    return {"alert": _out(store.get(alert_id), p), "evaluation": evaluation}  # type: ignore[arg-type]


@router.get("/{alert_id}/evaluations", **paged(None, mode="native", default=100, maximum=500))
def list_evaluations(request: Request, response: Response, alert_id: str, limit: int = Query(100, ge=1, le=500), state: list[str] | None = Query(None),
                     since: str | None = None, until: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    _load(p, alert_id, RUN)
    pager = pg.from_request(request, default=100, maximum=500)
    if not pager.active:
        return store.evaluations(alert_id, limit, state=state, since=since, until=until)
    rows = store.evaluations(alert_id, pager.size + 1, state=state, since=since, until=until, after=pg.sql_after(["id"], pager))  # newest first by id: new evaluations never shift a page
    page, token = pg.keyset_finish(pager, rows, lambda r: [r["id"]])
    if token:
        response.headers[pg.NEXT_HEADER] = token
    return page


@router.put("/{alert_id}/subscription")
def subscribe(alert_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Adds the caller's own e-mail address to the people the alert notifies. Needs CAN_RUN, like Databricks. Calling it twice changes nothing."""
    alert = _load(p, alert_id, RUN)
    address = _own_address(p)
    if address not in alert["subscribers"]:
        updated = store.update(alert_id, {"subscribers": _clean_subscribers([*alert["subscribers"], address])})
        alert = updated or alert
    return _out(alert, p)


@router.delete("/{alert_id}/subscription")
def unsubscribe(alert_id: str, p: dict[str, Any] = Depends(current_principal)):
    alert = _load(p, alert_id, RUN)
    address = _own_address(p)
    if address in alert["subscribers"]:
        updated = store.update(alert_id, {"subscribers": [s for s in alert["subscribers"] if s != address]})
        alert = updated or alert
    return _out(alert, p)


def _own_address(p: dict[str, Any]) -> str:
    """The e-mail address of the caller: the one on their notification settings, else their user name when it is an address."""
    address = (notify_store.get_user_settings(p["id"])["email"] or "").strip().lower() or (p["username"] if "@" in p["username"] else "")
    if not _EMAIL.match(address):
        raise HTTPException(status_code=400, detail="Your account has no e-mail address. Add one on your notification settings page")
    return address


# ---------------------------------------------------------------- notification destinations

def _destination_out(d: dict[str, Any]) -> dict[str, Any]:
    """Public view of a destination: the URL is replaced by a masked form."""
    full = store.get_destination(d["alert_id"], d["id"])
    info = notifier.describe(full["url"]) if full else {"service": "", "masked": ""}
    return {**{k: v for k, v in d.items() if k != "url"}, "service": info["service"], "url_masked": info["masked"]}


@router.get("/notifications/variables", **bounded("fixed registry of notification template variables"))
def notification_variables():
    return {"variables": notifier.VARIABLES, "default_subject": notifier.DEFAULT_SUBJECT, "default_body": notifier.DEFAULT_BODY}


class SchedulePreview(BaseModel):
    cron: str = Field(min_length=1, max_length=200)
    timezone: str = Field("UTC", max_length=64)
    count: int = Field(5, ge=1, le=20)


@router.get("/schedule/timezones", **bounded("fixed timezone catalogue"))
def schedule_timezones():
    return {"timezones": TIMEZONES}


@router.post("/schedule/preview")
def schedule_preview(body: SchedulePreview):
    """The next `count` times (epoch ms) a schedule fires, or a 400 that says what is wrong with it: the editor shows them as the person types."""
    parsed, zone = _schedule(body.cron, body.timezone)
    out: list[int] = []
    after = int(time.time() * 1000)
    for _ in range(body.count):
        due = parsed.next_after(after, zone)
        if due is None:
            break
        out.append(due)
        after = due
    return {"next": out}


@router.get("/{alert_id}/destinations", **paged(None, ident=("id",)))
def list_destinations(alert_id: str, p: dict[str, Any] = Depends(current_principal)):
    _load(p, alert_id, RUN)
    return [_destination_out(d) for d in store.destinations(alert_id)]


@router.post("/{alert_id}/destinations", status_code=201)
def add_destination(alert_id: str, body: DestinationCreate, p: dict[str, Any] = Depends(current_principal)):
    _load(p, alert_id, MANAGE)
    info = _describe(body.url)
    label = (body.label or "").strip() or info["service"]
    did = store.add_destination(alert_id, label, body.url.strip())
    return _destination_out(next(d for d in store.destinations(alert_id) if d["id"] == did))


@router.delete("/{alert_id}/destinations/{destination_id}")
def delete_destination(alert_id: str, destination_id: str, p: dict[str, Any] = Depends(current_principal)):
    _load(p, alert_id, MANAGE)
    if not store.delete_destination(alert_id, destination_id):
        raise HTTPException(status_code=404, detail="Destination not found")
    return {"ok": True}


@router.post("/{alert_id}/destinations/{destination_id}/test")
def test_destination(alert_id: str, destination_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Send a test message through one destination, using the alert's templates with sample values."""
    alert = _load(p, alert_id, MANAGE)
    dest = store.get_destination(alert_id, destination_id)
    if dest is None:
        raise HTTPException(status_code=404, detail="Destination not found")
    q = _viewable_query(p["id"], alert["query_id"])
    ctx = notifier.context(alert, state="TEST", previous=alert["state"], value=alert["last_value"], threshold=alert["last_threshold"], error=None,
                           evaluated_at=store.now_iso(), query_name=q["name"] if q else None)
    title, body = notifier.message(alert, ctx)
    ok, err = notifier.send_alert(dest["url"], alert, ctx, "[Test] " + title, body)
    store.record_delivery(destination_id, ok, err)
    return {"ok": ok, "error": err}
