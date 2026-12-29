# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Expectation suites: validation of what a user saves, running (on demand, on a schedule, from a job), alerts, trends and failure drill-down.

Routes in `routers/quality.py` stay thin and call into here; so do the catalog Quality tab and the `quality` job task (`gate.py`).
A run executes as the current principal: the caller for requests, the suite owner for schedules (`scheduler.submit`), the run-as account
for jobs. Stored results hold counts and aggregates only; observed aggregates are hidden at read time from principals a data policy
restricts on the table.
"""
import threading
from typing import Any

from app import diagnostics
from app.auth import rbac
from app.engines import EngineError
from app.governance.rewrite import DataPolicyDenied
from app.quality import common, expectations, runner, scheduler
from app.quality.common import QualityError
from app.stores import quality as store

MAX_EXPECTATIONS = 50
RENOTIFY_MS = 24 * 3600 * 1000
FAILING = ("failed", "error")
_running: set[str] = set()
_guard = threading.Lock()


# ---------------------------------------------------------------- validation

def _schedule(cron: str | None, timezone: str, firing: bool) -> tuple[str | None, str]:
    cron = " ".join((cron or "").split()) or None
    zone = (timezone or "UTC").strip() or "UTC"
    if cron:
        try:
            scheduler.validate(cron, zone, firing=firing)
        except ValueError as e:
            raise QualityError(f"schedule: {e}") from e
    return cron, zone


def _can_run_sql(principal: dict[str, Any]) -> bool:
    return rbac.has_permission(principal["id"], "sql.execute")


def build(values: dict[str, Any], principal: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validated, normalized suite values from request fields (`existing` supplies what a partial update leaves out)."""
    merged = {**(existing or {}), **{k: v for k, v in values.items() if v is not None or k in ("cron", "sample_rows")}}
    name = str(merged.get("name") or "").strip()
    if not name or len(name) > 120:
        raise QualityError("give the suite a name of up to 120 characters")
    fqn = str(merged.get("table_fqn") or "").strip()
    eng = common.engine(merged.get("engine") or None)
    cols = common.require_columns(eng, fqn)
    raw = merged.get("expectations") or []
    if not isinstance(raw, list) or not raw:
        raise QualityError("a suite needs at least one expectation")
    if len(raw) > MAX_EXPECTATIONS:
        raise QualityError(f"a suite is limited to {MAX_EXPECTATIONS} expectations")
    defs = [expectations.validate(d, cols, eng.name) for d in raw]
    if len({d["id"] for d in defs}) != len(defs):
        raise QualityError("expectation ids must be unique within a suite")
    before = (existing or {}).get("expectations", [])
    changed_sql = expectations.adds_custom_sql(before, defs)
    if changed_sql and not _can_run_sql(principal):
        raise QualityError("custom SQL checks need the sql.execute permission", 403)
    sample = merged.get("sample_rows")
    if sample is not None:
        if isinstance(sample, bool) or not isinstance(sample, int) or not runner.MIN_SAMPLE <= sample <= runner.MAX_SAMPLE:
            raise QualityError(f"sample_rows must be between {runner.MIN_SAMPLE} and {runner.MAX_SAMPLE}")
    paused = bool(merged.get("paused", False))
    cron, zone = _schedule(merged.get("cron"), merged.get("timezone") or "UTC", not paused)
    values_out = {
        "name": name, "description": str(merged.get("description") or "").strip()[:500], "engine": eng.name, "table_fqn": fqn, "expectations": defs,
        "sample_rows": sample, "cron": cron, "timezone": zone, "paused": paused, "notify": bool(merged.get("notify", True)),
        "next_run_at": scheduler.next_fire(cron, zone, common.now_ms()) if cron and not paused else None,
    }
    if changed_sql and existing:  # custom SQL never runs with more rights than whoever last wrote it; a new suite already runs as its creator, the owner
        values_out["run_as"] = principal["username"]
    return values_out


def run_as(suite: dict[str, Any]) -> str:
    """The account a scheduled run uses: whoever last added custom SQL, otherwise the owner."""
    return suite["run_as"] or suite["owner"]


def create(values: dict[str, Any], principal: dict[str, Any]) -> dict[str, Any]:
    try:
        return store.create_suite(build(values, principal), principal["username"], common.now_ms())
    except store.Conflict as e:
        raise QualityError(str(e), 409) from e


def update(sid: str, values: dict[str, Any], principal: dict[str, Any]) -> dict[str, Any]:
    existing = store.get_suite(sid)
    merged = build(values, principal, existing)
    try:
        return store.update_suite(sid, merged, common.now_ms())
    except store.Conflict as e:
        raise QualityError(str(e), 409) from e


# ---------------------------------------------------------------- running

def _claim(sid: str) -> bool:
    with _guard:
        if sid in _running:
            return False
        _running.add(sid)
        return True


def run_suite(suite: dict[str, Any], trigger: str, actor: str, failure: str | None = None) -> dict[str, Any]:
    """Evaluate the suite as the current principal and record the run (including a run that could not start: unknown table, denied access).
    With `failure` nothing is evaluated: an error run with that message is recorded (the suite's owner is gone)."""
    sid = suite["id"]
    if not _claim(sid):
        raise QualityError("this suite is already running", 409)
    try:
        started = common.now_ms()
        outcome: dict[str, Any] = {}
        error: str | None = None
        try:
            if failure:
                raise QualityError(failure)
            common.require_whole_table(suite["table_fqn"], "a run")
            outcome = runner.run_expectations(suite["table_fqn"], suite["expectations"], engine=suite["engine"], sample_rows=suite.get("sample_rows"))
        except (QualityError, EngineError, DataPolicyDenied, LookupError) as e:
            error = runner.safe_message(e)
            if trigger == "schedule":  # a manual run answers the person who asked
                diagnostics.capture("background", e, source="quality.run", group=f"suite:{sid}", context={"suite_id": sid})
        status = "error" if error else "failed" if not outcome.get("success") else "warning" if outcome.get("failed") else "passed"
        if trigger == "schedule" and error is None:
            diagnostics.succeeded("quality.run", f"suite:{sid}")
        run = store.add_run({
            "suite_id": sid, "trigger": trigger, "actor": actor, "status": status, "success": status in ("passed", "warning"),
            "started_at": started, "finished_at": common.now_ms(), "duration_ms": outcome.get("duration_ms", 0), "evaluated": outcome.get("evaluated", 0),
            "failed": outcome.get("failed", 0), "error_failed": outcome.get("error_failed", 0), "rows_checked": outcome.get("rows_checked", 0),
            "total_rows": outcome.get("total_rows"), "sampled": outcome.get("sampled", False), "governed": outcome.get("governed", False),
            "results": outcome.get("results", []), "error": error,
        })
        _alert(suite, run)
        return run
    finally:
        with _guard:
            _running.discard(sid)


def _alert(suite: dict[str, Any], run: dict[str, Any]) -> None:
    """Notify when a suite goes from passing to failing, and at most once a day while it keeps failing. Messages carry counts, never values."""
    now = common.now_ms()
    try:
        current = store.get_suite(suite["id"])
    except store.Missing:
        return  # deleted while it ran
    prev = current.get("last_status")
    failing = run["status"] in FAILING
    notify_now = (suite["notify"] and failing and (prev not in FAILING or now - (current.get("last_notified_at") or 0) > RENOTIFY_MS))
    store.record_outcome(suite["id"], run["status"], now if notify_now else None)
    if not notify_now:
        return
    if run["error"]:
        body = f"Suite '{suite['name']}' on {suite['table_fqn']} could not run: {run['error']}"
    else:
        body = (f"Suite '{suite['name']}' on {suite['table_fqn']}: {run['failed']} of {run['evaluated']} expectations failed "
                f"({run['error_failed']} at error severity).")
    try:
        common.notify("quality.failed", f"Data quality check failed: {suite['name']}", body, f"/quality?suite={suite['id']}", suite["owner"], kind="failure")
    except Exception:  # noqa: BLE001 - an undeliverable alert must not fail the run
        common.log.exception("quality alert for suite %s was not delivered", suite["id"])


def tick(now: int) -> None:
    """Scheduler callback: start every scheduled suite that is due, after moving its next run time forward."""
    for suite in store.due_suites(now):
        due = suite["next_run_at"]
        nxt = scheduler.next_fire(suite["cron"], suite["timezone"], now)
        if nxt is None:
            store.update_suite(suite["id"], {"paused": True}, now)
            continue
        store.set_next_run(suite["id"], nxt)
        if due is None or scheduler.is_stale(due, now):
            continue
        scheduler.submit(run_as(suite), _scheduled, suite["id"], gone=lambda message, sid=suite["id"]: _scheduled(sid, message))


def _scheduled(sid: str, failure: str | None = None) -> None:
    try:
        suite = store.get_suite(sid)
    except store.Missing:
        return
    try:
        run_suite(suite, "schedule", run_as(suite), failure)
    except QualityError:
        pass  # still running from the previous slot


scheduler.register("quality", tick)


# ---------------------------------------------------------------- presentation

def pass_rate(run: dict[str, Any] | None) -> float | None:
    if not run or not run.get("evaluated"):
        return None
    return round((run["evaluated"] - run["failed"]) * 100 / run["evaluated"], 1)


_NUMBERS = ("observed_value", "unexpected_count", "unexpected_percent")


def _hide(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The results without the numbers derived from rows (counts, percents, observed aggregates): what is left is each check's verdict."""
    return [{**r, **dict.fromkeys(_NUMBERS), "observed_hidden": any(r.get(k) is not None for k in _NUMBERS)} for r in results]


def present_run(run: dict[str, Any], hidden: bool, with_results: bool = True) -> dict[str, Any]:
    """The run as a person may see it: with `hidden` (a data policy applies to them, or they hold no SELECT) only verdicts and the pass rate, because every other
    number of a stored run was measured on the runner's view of the table (a row count outside a row filter is a leak)."""
    out = {**run, "pass_rate": pass_rate(run)}
    results = run.get("results") or []
    out["results"] = (_hide(results) if hidden else results) if with_results else []
    out["values_hidden"] = bool(hidden and (run.get("total_rows") is not None or any(r.get(k) is not None for r in results for k in _NUMBERS)))
    if hidden:
        out["rows_checked"] = out["total_rows"] = None
    return out


def can_manage(principal: dict[str, Any], suite: dict[str, Any]) -> bool:
    """The suite's owner, an administrator, or anyone who manages its table. A scheduled suite runs as its owner, so changing what it checks (a custom SQL check can read any
    table) is not for everyone who may merely edit the table."""
    return suite["owner"] == principal["username"] or rbac.has_permission(principal["id"], "admin.manage") or rbac.can_object(principal["id"], "table", suite["table_fqn"], "CAN_MANAGE")


def present_suite(suite: dict[str, Any], latest: dict[str, Any] | None, hidden: bool, readable: bool = True, manage: bool = False) -> dict[str, Any]:
    out = {**suite, "latest": present_run(latest, hidden, with_results=False) if latest else None, "restricted": hidden, "can_manage": manage}
    return out if readable else {**out, "expectations": expectations.outline(suite["expectations"])}


def sees(principal: dict[str, Any], fqn: str) -> bool:
    """May the person see the table (BROWSE or more)? A suite, run, trend or summary of a table they may not see is not shown to them."""
    return rbac.can_object(principal["id"], "table", fqn, "CAN_VIEW")


def listing(principal: dict[str, Any], table: str | None = None) -> list[dict[str, Any]]:
    latest = store.latest_runs()
    flags: dict[str, tuple[bool, bool]] = {}
    out = []
    for s in (s for s in store.list_suites(table) if sees(principal, s["table_fqn"])):
        fqn = s["table_fqn"]
        if fqn not in flags:
            flags[fqn] = (common.numbers_hidden(principal, fqn), rbac.can_object(principal["id"], "table", fqn, "CAN_READ"))
        out.append(present_suite(s, latest.get(s["id"]), *flags[fqn], manage=can_manage(principal, s)))
    return out


def detail(sid: str, principal: dict[str, Any]) -> dict[str, Any]:
    suite = store.get_suite(sid)
    latest = store.list_runs(sid, 1)
    full = store.get_run(latest[0]["id"]) if latest else None
    restricted = common.numbers_hidden(principal, suite["table_fqn"])
    out = present_suite(suite, full, restricted, manage=can_manage(principal, suite))
    if full:
        out["latest"] = present_run(full, restricted)
    return out


def run_detail(rid: str, principal: dict[str, Any]) -> dict[str, Any]:
    run = store.get_run(rid)
    suite = store.get_suite(run["suite_id"])
    return present_run(run, common.numbers_hidden(principal, suite["table_fqn"]))


def trends(table: str | None, suite_id: str | None, days: int, principal: dict[str, Any]) -> dict[str, Any]:
    suites = [s for s in ([store.get_suite(suite_id)] if suite_id else store.list_suites(table)) if sees(principal, s["table_fqn"])]
    if suite_id and table and suites and suites[0]["table_fqn"] != table:
        suites = []
    days = max(1, min(days, 365))
    points = store.run_points([s["id"] for s in suites], common.now_ms() - days * 86_400_000)
    return {"days": days, "series": [
        {"suite_id": s["id"], "name": s["name"], "table": s["table_fqn"],
         "points": [{"at": p["started_at"], "status": p["status"], "evaluated": p["evaluated"], "failed": p["failed"],
                     "pass_rate": pass_rate(p)} for p in points[s["id"]]]}
        for s in suites]}


def summary(principal: dict[str, Any], table: str | None = None) -> dict[str, Any]:
    latest = store.latest_runs()
    by_table: dict[str, dict[str, Any]] = {}
    for s in (s for s in store.list_suites(table) if sees(principal, s["table_fqn"])):
        t = by_table.setdefault(s["table_fqn"], {"table": s["table_fqn"], "engine": s["engine"], "suites": 0, "evaluated": 0, "failed": 0, "error_failed": 0,
                                                 "last_run_at": None, "scheduled": False, "statuses": []})
        t["suites"] += 1
        t["scheduled"] = t["scheduled"] or bool(s["cron"] and not s["paused"])
        run = latest.get(s["id"])
        t["statuses"].append(run["status"] if run else "not run")
        if run:
            t["evaluated"] += run["evaluated"]
            t["failed"] += run["failed"]
            t["error_failed"] += run["error_failed"]
            t["last_run_at"] = max(t["last_run_at"] or 0, run["finished_at"])
    rows = []
    for t in sorted(by_table.values(), key=lambda x: x["table"]):
        st = t.pop("statuses")
        status = "failed" if any(s in FAILING for s in st) else "warning" if "warning" in st else "passed" if "passed" in st else "not run"
        t["status"] = status
        t["pass_rate"] = round((t["evaluated"] - t["failed"]) * 100 / t["evaluated"], 1) if t["evaluated"] else None
        rows.append(t)
    return {
        "totals": {"tables": len(rows), "suites": sum(t["suites"] for t in rows), "passing": sum(1 for t in rows if t["status"] == "passed"),
                   "warning": sum(1 for t in rows if t["status"] == "warning"), "failing": sum(1 for t in rows if t["status"] == "failed"),
                   "not_run": sum(1 for t in rows if t["status"] == "not run")},
        "tables": rows,
    }


# ---------------------------------------------------------------- drill-down

def failures(sid: str, expectation_id: str, limit: int, principal: dict[str, Any]) -> dict[str, Any]:
    """Rows that break one expectation right now, read through the governed engine as `principal` (filters and masks apply)."""
    suite = store.get_suite(sid)
    defn = next((d for d in suite["expectations"] if d["id"] == expectation_id), None)
    if defn is None:
        raise QualityError("that expectation is not part of this suite", 404)
    if defn["type"] == "custom_sql" and not _can_run_sql(principal):
        raise QualityError("showing the rows of a custom SQL check needs the sql.execute permission", 403)
    limit = max(1, min(limit, 200))
    eng = common.engine(suite["engine"])
    sql = expectations.failing_sql(suite["table_fqn"], defn, eng.name, limit)
    res = eng.execute(sql, limit)
    return {"expectation": {"id": defn["id"], "type": defn["type"], "column": defn["column"], "description": expectations.describe(defn)},
            "sql": sql, "limit": limit, "restricted": common.restricted_for(principal, suite["table_fqn"]), **common.rows_json(res)}


# ---------------------------------------------------------------- catalog table view

def table_view(fqn: str, engine: str, principal: dict[str, Any]) -> dict[str, Any]:
    """Suites on one table with the latest results of each, for the catalog table page."""
    suites = store.list_suites(fqn, engine)
    latest = store.latest_runs()
    hidden = common.numbers_hidden(principal, fqn) if suites else False  # numbers are data: they need SELECT and no policy on the table
    readable = rbac.can_object(principal["id"], "table", fqn, "CAN_READ") if suites else True
    shown = []
    for s in suites:
        run = latest.get(s["id"])
        shown.append({"suite_id": s["id"], "name": s["name"], "source": "great_expectations", "latest": present_run(run, hidden) if run else None})
    return {"suites": [present_suite(s, latest.get(s["id"]), hidden, readable, can_manage(principal, s)) for s in suites], "expectations": shown, "restricted": hidden}


def counts_for(fqn: str, engine: str | None = None) -> dict[str, int]:
    """Additive numbers for the table overview: suites and how many of their latest expectation results pass or fail."""
    suites = store.list_suites(fqn, engine)
    latest = store.latest_runs()
    passing = failing = 0
    for s in suites:
        run = latest.get(s["id"])
        if run:
            passing += run["evaluated"] - run["failed"]
            failing += run["failed"]
    return {"ge_suites": len(suites), "ge_passing": passing, "ge_failing": failing}
