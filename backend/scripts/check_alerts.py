#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for SQL alerts: when a scheduled run notifies, that two ticks never both notify, one scheduler slot is taken once, an upgrade keeps old alerts working,
and a notification decided but not sent survives a stop. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_alerts.py

Runs the store and the notifier in-process against a throwaway LAKEHOUSE_HOME (no server, no network). Who may see, run, change, share and delete an alert is
`scripts/check_alerts_acl.py`.

  rules         `notifier.should_notify` for every previous and new state, "Just once", "Each time", "At most every" and "notify on OK"
  atomic        two evaluations of one alert recorded at the same moment: exactly one is told to notify; a manual run never moves the point the schedule compares with
  slot          two ticks that saw the same last slot: exactly one takes it; taking it again after it moved changes nothing
  upgrade       an alert from before cron schedules (interval, shared favorite, lower-case template variables) is converted once and opening the store again changes nothing
  outbox        a notification decided but not reported as sent is handed out again, and reporting it twice is harmless
  schedule      every cron the upgrade writes is one the scheduler can parse
  threshold     a threshold read from a column of the result: every operator, the aggregations, NULL, text and missing column errors, a saved alert evaluated twice, saving, upgrade, promotion
"""
import os
import sqlite3
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-alerts-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import notifier  # noqa: E402
from app.cron import parse_cron  # noqa: E402
from app.stores import alerts as store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def make(**kw):
    base = dict(name="a", query_id="q", column_name="x", operator=">", threshold="1", empty_state="UNKNOWN", schedule_cron="0 * * * *", paused=False, owner="alice@example.com")
    return store.create(**{**base, **kw})


def rules() -> None:
    def alert(prev: str, freq: str = "once", on_ok: bool = False, retrigger: int | None = None, last: str | None = None) -> dict:
        return {"scheduled_state": prev, "notify_frequency": freq, "notify_on_ok": on_ok, "retrigger_seconds": retrigger, "last_notified_at": last}
    n = notifier.should_notify
    check("rules: a change to TRIGGERED notifies, staying there does not (just once)", n(alert("OK"), "TRIGGERED") and not n(alert("TRIGGERED"), "TRIGGERED"))
    check("rules: the first run of a new alert (UNKNOWN) that triggers notifies", n(alert("UNKNOWN"), "TRIGGERED"))
    check("rules: each time notifies every time", n(alert("TRIGGERED", "always"), "TRIGGERED"))
    old = (datetime.now(timezone.utc) - timedelta(seconds=7200)).isoformat()
    fresh = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
    check("rules: at most every N notifies after N seconds and not before", n(alert("TRIGGERED", "interval", retrigger=3600, last=old), "TRIGGERED")
          and not n(alert("TRIGGERED", "interval", retrigger=3600, last=fresh), "TRIGGERED"))
    check("rules: ERROR notifies on the change and not while it stays", n(alert("OK"), "ERROR") and not n(alert("ERROR"), "ERROR") and n(alert("TRIGGERED"), "ERROR"))
    check("rules: OK notifies only when asked and only after TRIGGERED or ERROR", not n(alert("TRIGGERED"), "OK") and n(alert("TRIGGERED", on_ok=True), "OK")
          and n(alert("ERROR", on_ok=True), "OK") and not n(alert("OK", on_ok=True), "OK") and not n(alert("UNKNOWN", on_ok=True), "OK"))
    check("rules: UNKNOWN never notifies", not n(alert("TRIGGERED", "always"), "UNKNOWN"))


def atomic() -> None:
    a = make(name="race")
    results: list[bool] = []
    barrier = threading.Barrier(2)

    def run() -> None:
        barrier.wait()
        r = store.record_evaluation(a["id"], evaluated_at=store.now_iso(), state="TRIGGERED", value="5", error=None, duration_ms=1, trigger="schedule", decide=notifier.should_notify)
        results.append(bool(r and r["notify"]))
    threads = [threading.Thread(target=run) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check("atomic: two scheduled evaluations at the same moment notify exactly once", sorted(results) == [False, True], str(results))
    after = store.get(a["id"])
    check("atomic: the schedule's reference state moved and the notification time is recorded", after["scheduled_state"] == "TRIGGERED" and after["last_notified_at"] is not None)
    b = make(name="manual")
    store.record_evaluation(b["id"], evaluated_at=store.now_iso(), state="TRIGGERED", value="5", error=None, duration_ms=1, trigger="manual")
    got = store.get(b["id"])
    check("atomic: a manual run shows its state but leaves the schedule's reference alone", got["state"] == "TRIGGERED" and got["scheduled_state"] == "UNKNOWN")
    r = store.record_evaluation(b["id"], evaluated_at=store.now_iso(), state="TRIGGERED", value="5", error=None, duration_ms=1, trigger="schedule", decide=notifier.should_notify)
    check("atomic: the next scheduled run still notifies after a manual one", bool(r and r["notify"]))
    check("atomic: an alert that is gone records nothing", store.record_evaluation("nope", evaluated_at=store.now_iso(), state="OK", value=None, error=None, duration_ms=1, trigger="schedule") is None)


def slot() -> None:
    a = make(name="slot")
    seen = a["last_scheduled_at"]
    wins = []
    barrier = threading.Barrier(2)

    def take() -> None:
        barrier.wait()
        wins.append(store.claim_schedule(a["id"], seen, store.now_iso()))
    threads = [threading.Thread(target=take) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check("slot: two ticks that saw the same last slot, one takes it", sorted(wins) == [False, True], str(wins))
    check("slot: taking it again with the old value changes nothing", store.claim_schedule(a["id"], seen, store.now_iso()) is False)
    store.update(a["id"], {"paused": True})
    check("slot: a paused alert has no slot to take", store.claim_schedule(a["id"], store.get(a["id"])["last_scheduled_at"], store.now_iso()) is False)
    before = store.get(a["id"])["last_scheduled_at"]
    store.update(a["id"], {"paused": True, "name": "slot renamed"})
    check("slot: saving without touching the schedule leaves the slot clock alone", store.get(a["id"])["last_scheduled_at"] == before)
    store.update(a["id"], {"paused": False})
    check("slot: resuming restarts the clock (no catch-up run for the paused time)", store.get(a["id"])["last_scheduled_at"] > before)


def outbox() -> None:
    a = make(name="outbox")
    r = store.record_evaluation(a["id"], evaluated_at="2020-01-01T00:00:00.000+00:00", state="TRIGGERED", value="9", error=None, duration_ms=1, trigger="schedule",
                                decide=notifier.should_notify, pending={"columns": ["x"], "rows": [[9]]})
    pending = [p for p in store.pending_notifications(store.now_iso()) if p["id"] == r["id"]]
    check("outbox: an evaluation decided to notify is pending with what the message needs",
          len(pending) == 1 and pending[0]["pending_data"]["previous"] == "UNKNOWN" and pending[0]["pending_data"]["rows"] == [[9]])
    store.record_evaluation_delivery(r["id"], ["hook"], [])
    store.record_evaluation_delivery(r["id"], ["hook"], [])
    check("outbox: reporting the delivery clears it, twice is harmless", not [p for p in store.pending_notifications(store.now_iso()) if p["id"] == r["id"]])
    shown = store.evaluations(a["id"], 5)[0]
    check("outbox: the history lists who was told and no result rows", shown["notified"] == ["hook"] and shown["sending"] is False and "pending_data" not in shown and "result" not in shown)


def upgrade() -> None:
    path = store.DB_PATH
    store._initialized = False  # noqa: SLF001 - reopen the store the way a new process does
    conn = sqlite3.connect(path)
    conn.executescript("""
        drop table if exists alert_user; drop table if exists evaluations; drop table if exists destinations; drop table if exists workspace_links; drop table if exists alerts;
        create table alerts (id text primary key, name text not null, query_id text not null, column_name text, operator text not null, threshold text, empty_state text not null,
            interval_seconds integer, paused integer not null default 0, owner text not null, state text not null default 'UNKNOWN', last_value text, last_error text,
            last_evaluated_at text, created_at text not null, updated_at text not null, notify_subject text, notify_body text, favorite integer not null default 0,
            notify_frequency text not null default 'once', trashed_at text, aggregation text not null default 'first');
        insert into alerts (id, name, query_id, operator, threshold, empty_state, interval_seconds, owner, state, created_at, updated_at, notify_subject, notify_body, favorite)
            values ('old1', 'old', 'q', '>', '1', 'UNKNOWN', 900, 'alice@example.com', 'TRIGGERED', '2020-01-01', '2020-01-01', '[x] {{alert_name}} is {{ state }}', '{{value}} {{unknown_var}}', 1),
                   ('old2', 'seconds', 'q', '>', '1', 'UNKNOWN', 30, 'unassigned', 'OK', '2020-01-01', '2020-01-01', null, null, 1),
                   ('old3', 'manual', 'q', '>', '1', 'UNKNOWN', null, 'bob@example.com', 'OK', '2020-01-01', '2020-01-01', null, null, 0);
    """)
    conn.commit()
    conn.close()
    one, two, three = store.get("old1"), store.get("old2"), store.get("old3")
    check("upgrade: an interval becomes the equivalent cron", one["schedule_cron"] == "0 0/15 * * * ?" and two["schedule_cron"] == "0/30 * * * * ?" and three["schedule_cron"] is None,
          str((one["schedule_cron"], two["schedule_cron"])))
    check("upgrade: the old state is the schedule's reference, so an upgrade notifies nothing", one["scheduled_state"] == "TRIGGERED" and three["scheduled_state"] == "OK")
    check("upgrade: lower-case template variables are renamed, unknown text is left alone", one["notify_subject"] == "[x] {{ALERT_NAME}} is {{ALERT_STATUS}}"
          and one["notify_body"] == "{{QUERY_RESULT_VALUE}} {{unknown_var}}", str(one["notify_subject"]))
    check("upgrade: the creator keeps the favorite, an alert nobody created keeps none", store.starred("alice@example.com") == {"old1"} and store.starred("unassigned") == set())
    cols = {r[1] for r in sqlite3.connect(path).execute("pragma table_info(alerts)")}
    check("upgrade: the old columns are gone", "interval_seconds" not in cols and "favorite" not in cols)
    store._initialized = False  # noqa: SLF001
    check("upgrade: opening the store again changes nothing", store.get("old1")["schedule_cron"] == one["schedule_cron"] and store.get("old1")["notify_subject"] == one["notify_subject"])
    store.set_starred("bob@example.com", "old1", True)
    store.set_starred("bob@example.com", "old1", True)
    check("upgrade: a favorite is one person's and setting it twice changes nothing", store.starred("bob@example.com") == {"old1"} and store.starred("carol@example.com") == set()
          and [a["id"] for a in store.list_all(text=None, state=None, owner=None, favorite_of="bob@example.com")] == ["old1"])


def schedule() -> None:
    for seconds in (10, 30, 59, 60, 90, 300, 900, 3600, 7200, 5400, 86400, 172800):
        expr = store._cron_for_interval(seconds)  # noqa: SLF001
        try:
            parse_cron(expr)
            ok = True
        except ValueError:
            ok = False
        check(f"schedule: {seconds} seconds becomes {expr!r}, which parses", ok)


def threshold() -> None:
    """A threshold taken from a column of the query result: every operator, the aggregations, the ways it can be wrong, a saved alert evaluated twice, saving, upgrade, promotion."""
    from fastapi import HTTPException

    from app.env import assets
    from app.routers import alerts as router

    query = {"id": "q", "statement": "select 1", "parameters": {}, "engine": "duckdb", "schema_name": None}
    router.queries_store.get = lambda query_id: query
    router.rbac.can_object = lambda *a, **k: True
    router.governance.current_principal = lambda: {"id": "p1", "username": "alice@example.com"}
    router.bind_params = lambda statement, params: statement
    served: dict = {}
    router._run_query = lambda alert, q, statement, limit: {"columns": [{"name": n} for n in served["names"]], "rows": served["rows"], "truncated": False}  # noqa: SLF001

    def run(rows: list, names: tuple = ("x", "limit"), **fields) -> dict:
        served.update(rows=rows, names=list(names))
        alert = make(name="t", threshold=None, **{"threshold_column": "limit", **fields})
        return router.evaluate(store.get(alert["id"]), "manual") or {}

    def outcome(rows: list, expect_state: str, expect_threshold: str | None, *, why: str = "", **fields) -> bool:
        got = run(rows, **fields)
        return got["state"] == expect_state and got["threshold"] == expect_threshold and why in (got["error"] or "")

    for op, over, equal, under in ((">", "TRIGGERED", "OK", "OK"), (">=", "TRIGGERED", "TRIGGERED", "OK"), ("<", "OK", "OK", "TRIGGERED"),
                                   ("<=", "OK", "TRIGGERED", "TRIGGERED"), ("==", "OK", "TRIGGERED", "OK"), ("!=", "TRIGGERED", "OK", "TRIGGERED")):
        check(f"threshold: {op} against a column, value above, equal and below",
              outcome([[5, 3]], over, "3", operator=op) and outcome([[5, 5]], equal, "5", operator=op) and outcome([[5, 9]], under, "9", operator=op))
    check("threshold: is null and is not null ignore the column, even one that is not there",
          outcome([[5, 3]], "OK", None, operator="is_null", threshold_column="nope") and outcome([[5, 3]], "TRIGGERED", None, operator="is_not_null", threshold_column="nope"))
    check("threshold: the first row of the column is used", outcome([[5, 3], [5, 99]], "TRIGGERED", "3", operator=">"))
    check("threshold: a column of numbers stored as text is a number", outcome([[5, "3"]], "TRIGGERED", "3", operator=">"))
    rows = [[5, 3], [1, 9]]
    for aggregation, shown in (("max", "9"), ("min", "3"), ("sum", "12"), ("avg", "6.0"), ("count", "2"), ("median", "6.0"), ("count_distinct", "2")):
        check(f"threshold: aggregation {aggregation} of the column", outcome(rows, "TRIGGERED" if 5 > float(shown) else "OK", shown, operator=">", threshold_aggregation=aggregation))
    check("threshold: the checked column and the threshold column can both aggregate", outcome(rows, "OK", "9", operator=">", aggregation="sum", threshold_aggregation="max"))
    check("threshold: a NULL in the column is an ERROR that says so", outcome([[5, None]], "ERROR", None, why="has no value (NULL)", operator=">"))
    check("threshold: an aggregate of only NULLs is an ERROR that says so", outcome([[5, None]], "ERROR", None, why="sum(limit)", operator=">", threshold_aggregation="sum"))
    check("threshold: text under > is an ERROR that says so", outcome([[5, "abc"]], "ERROR", None, why="'abc', which is not a number", operator=">"))
    check("threshold: a true/false value under > is an ERROR", outcome([[5, True]], "ERROR", None, why="not a number", operator=">="))
    check("threshold: text under == compares as text", outcome([["abc", "abc"]], "TRIGGERED", "abc", operator="=="))
    check("threshold: a column that is not in the result is an ERROR that names it", outcome([[5, 3]], "ERROR", None, why="Threshold column 'nope' is not in the query result",
                                                                                            operator=">", threshold_column="nope"))
    check("threshold: summing a text column is an ERROR", outcome([[5, "a"], [1, "b"]], "ERROR", None, why="non-numeric", operator=">", threshold_aggregation="sum"))
    check("threshold: no rows gives the empty result state and no threshold", outcome([], "OK", None, operator=">", empty_state="OK"))

    served.update(rows=[[5, 3]], names=["x", "limit"])
    saved = make(name="twice", threshold=None, threshold_column="limit")
    first, second = router.evaluate(store.get(saved["id"]), "manual"), router.evaluate(store.get(saved["id"]), "manual")
    history = store.evaluations(saved["id"], 10)
    check("threshold: a saved alert evaluated twice gives the same answer and two records that show the threshold used",
          first["state"] == second["state"] == "TRIGGERED" and [e["threshold"] for e in history] == ["3", "3"] and store.get(saved["id"])["last_threshold"] == "3")
    served["rows"] = [[5, 8]]
    moved = router.evaluate(store.get(saved["id"]), "manual")
    check("threshold: the column is read at every evaluation (the limit moved, the answer follows)", moved["state"] == "OK" and store.get(saved["id"])["last_threshold"] == "8")

    ctx = notifier.context(store.get(saved["id"]), state="TRIGGERED", previous="OK", value="5", error=None, evaluated_at=store.now_iso(), query_name="q", threshold="3")
    check("threshold: the message shows the value the column held and says where it came from",
          ctx["ALERT_THRESHOLD"] == "3" and ctx["ALERT_CONDITION_TEXT"] == "x > 3 (column limit)")
    maxed = make(name="maxed", threshold=None, threshold_column="limit", threshold_aggregation="max")
    check("threshold: an aggregated column is named as such in the condition", notifier.context(maxed, state="OK", previous="OK", value="1", error=None, evaluated_at=store.now_iso(),
                                                                                               query_name=None)["ALERT_CONDITION_TEXT"] == "x > column max(limit)")
    check("threshold: a static threshold still reads as before", notifier.context(make(name="static"), state="OK", previous="OK", value="1", error=None, evaluated_at=store.now_iso(),
                                                                                   query_name=None)["ALERT_THRESHOLD"] == "1")

    def refused(fields: dict, current: dict | None = None) -> bool:
        try:
            router._resolve_threshold(fields, current)  # noqa: SLF001
        except HTTPException as e:
            return e.status_code == 400
        return False

    check("threshold: sending a static value and a column together is refused", refused({"threshold": "5", "threshold_column": "limit"}))
    created = {"threshold": "", "threshold_column": "  limit  ", "threshold_aggregation": "max"}
    router._resolve_threshold(created)  # noqa: SLF001
    check("threshold: a new alert with a column keeps no static value and the trimmed name", created["threshold"] is None and created["threshold_column"] == "limit" and created["threshold_aggregation"] == "max")
    plain = {"threshold": "7", "threshold_column": None, "threshold_aggregation": "max"}
    router._resolve_threshold(plain)  # noqa: SLF001
    check("threshold: a new alert with a static value keeps no column and no aggregation", plain["threshold_column"] is None and plain["threshold_aggregation"] == "first")
    to_column = {"threshold_column": "limit"}
    router._resolve_threshold(to_column, {"threshold": "5", "threshold_column": None})  # noqa: SLF001
    check("threshold: an update that names a column clears the static value", to_column["threshold"] is None)
    to_static = {"threshold": "7"}
    router._resolve_threshold(to_static, {"threshold": None, "threshold_column": "limit", "threshold_aggregation": "max"})  # noqa: SLF001
    check("threshold: an update that gives a static value clears the column and its aggregation", to_static == {"threshold": "7", "threshold_column": None, "threshold_aggregation": "first"})
    unrelated = {"name": "renamed"}
    router._resolve_threshold(unrelated, {"threshold": None, "threshold_column": "limit", "threshold_aggregation": "max"})  # noqa: SLF001
    check("threshold: an update that leaves the threshold alone changes nothing about it", unrelated == {"name": "renamed"})
    aggregation_only = {"threshold_aggregation": "avg"}
    router._resolve_threshold(aggregation_only, {"threshold": None, "threshold_column": "limit", "threshold_aggregation": "max"})  # noqa: SLF001
    check("threshold: an update can change only the aggregation of the column", aggregation_only == {"threshold_aggregation": "avg"})

    def validated(**over) -> bool:
        base = {"name": "a", "query_id": "q", "operator": ">", "threshold": None, "threshold_column": None, "schedule_cron": None, "schedule_timezone": "UTC",
                "notify_frequency": "once", "retrigger_seconds": None, "notify_subject": None, "notify_body": None}
        try:
            router._validate({**base, **over}, check_query=True)  # noqa: SLF001
        except HTTPException:
            return False
        return True

    check("threshold: saving needs a static value or a column for a comparison", not validated() and validated(threshold="1") and validated(threshold_column="limit"))
    check("threshold: the null checks need neither", validated(operator="is_null") and validated(operator="is_not_null"))

    patch = {"threshold": None, "threshold_column": "limit", "threshold_aggregation": "max"}
    before = store.update(saved["id"], patch)
    again = store.update(saved["id"], patch)
    check("threshold: saving the same threshold twice changes nothing", {k: v for k, v in before.items() if k != "updated_at"} == {k: v for k, v in again.items() if k != "updated_at"}
          and again["threshold_column"] == "limit" and again["threshold_aggregation"] == "max")

    old = store.get("old1")
    check("threshold: an alert from before the column existed has none, reads its first row, and its history opens",
          old is not None and old["threshold_column"] is None and old["threshold_aggregation"] == "first" and old["last_threshold"] is None
          and all(e["threshold"] is None for e in store.evaluations("old1", 5)))

    promoted = assets._Alerts().normalize({"query": assets._ref("queries", "q"), "operator": ">", "threshold": "5", "threshold_column": "limit", "threshold_aggregation": "avg"})  # noqa: SLF001
    bare = assets._Alerts().normalize({"query": assets._ref("queries", "q"), "operator": ">", "threshold": "5", "threshold_aggregation": "avg"})  # noqa: SLF001
    check("threshold: environment promotion carries the column and its aggregation, and a payload from before has neither",
          promoted["threshold"] is None and promoted["threshold_column"] == "limit" and promoted["threshold_aggregation"] == "avg"
          and bare["threshold"] == "5" and bare["threshold_column"] is None and bare["threshold_aggregation"] == "first")


def main() -> int:
    for step in (rules, atomic, slot, outbox, upgrade, schedule, threshold):
        step()
    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
