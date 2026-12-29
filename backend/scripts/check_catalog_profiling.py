#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for data profiling (snapshot and time series profiles, profile metrics and drift) against what Databricks documents for data profiling.
Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_catalog_profiling.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled, in the `grants` table access mode and then in `open`. The owner makes
tables of events (one day of rows and older rows), people (a column mask, a row filter and a pii tag), a table that changes between runs and a table larger than the sample cap,
and six more people: an Admin, an Editor with MANAGE on the tables, an Editor with only SELECT and MODIFY, an Analyst with SELECT, a Viewer with BROWSE only and a Data Engineer
with nothing, plus one person a column mask applies to and one a row filter applies to. What is checked:

  permissions     MANAGE (owner, administrator, manager) sets up, runs and deletes; SELECT reads the figures; BROWSE sees only that a profile exists and how its last run ended;
                  a person a policy limits gets the figures withheld; a person with nothing gets 403; no call answers 5xx for any of them
  measuring       a snapshot holds the counts, ranges, mean, standard deviation, top values and histogram of every column; a time series profile measures only the last complete
                  window; a key or identifier column keeps no values; a pii column keeps counts only
  policies        a column a mask applies to (for the account that runs the profile) is recorded as masked with no figure, the other columns and the row count are whole-table
                  figures; a row filter on that account refuses the run and the schedule records why; a view over a masked table is refused
  drift           a changed table shows a significant drift in the changed columns and a row count delta; an unchanged table shows none; PSI and Jensen-Shannon values are exact
  bounds          a table larger than the sample cap is sampled and the run says so; a statement that outlives the run budget is interrupted and the warehouse is free again; a run
                  that ends the budget before it starts is recorded as failed
  idempotency     saving the same settings twice changes nothing, a profile run twice at once is one run (409 for the other), a schedule slot runs once however often it is fired,
                  a missed slot is skipped, deleting twice answers 404 the second time
  schedules       a schedule that fires more often than every 5 minutes is refused for a profile, a suite, a contract, a maintenance policy and a personal data scan, unless it is switched off
  follow          a renamed table keeps its profile and history, a dropped table takes them with it
"""
import atexit
import os
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-catprofiling-")
atexit.register(shutil.rmtree, HOME, True)  # registered before the app is imported, so it runs after the app's own exit hooks
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access, passwords, store  # noqa: E402
from app.auth import data_access_admin as data_admin  # noqa: E402
from app.engines import EngineError  # noqa: E402
from app.governance import context as governance  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.quality import common, profile_drift, profiling, scheduler, suites  # noqa: E402
from app.quality.common import QualityError  # noqa: E402
from app.stores import catalog as catalog_store  # noqa: E402
from app.stores import profiling as pstore  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
SCHEMA = "pf"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


class Person:
    def __init__(self, username: str, role: str) -> None:
        rid = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
        self.principal = settings_store.create_principal("user", username, username, [rid], [])
        store.set_hash(self.principal["id"], passwords.hash_password(PASSWORD))
        self.name = username
        self.client = TestClient(app, raise_server_exceptions=False)
        r = self.client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
        assert r.status_code == 200, r.text

    def call(self, method: str, path: str, **kw: Any) -> Any:
        return self.client.request(method, path, headers=ORIGIN, follow_redirects=False, **kw)

    def get(self, path: str, **kw: Any) -> Any:
        return self.call("GET", path, **kw)

    def post(self, path: str, body: Any = None, **kw: Any) -> Any:
        return self.call("POST", path, json=body if body is not None else {}, **kw)

    def put(self, path: str, body: Any) -> Any:
        return self.call("PUT", path, json=body)

    def sql(self, statement: str) -> Any:
        return self.post("/api/sql/execute", {"statement": statement})


def login_owner() -> Person:
    owner = settings_store.owner()
    store.set_hash(owner["id"], passwords.hash_password(PASSWORD))
    p = Person.__new__(Person)
    p.principal, p.name = owner, owner["username"]
    p.client = TestClient(app, raise_server_exceptions=False)
    r = p.client.post("/api/auth/login", headers=ORIGIN, json={"username": owner["username"], "password": PASSWORD})
    assert r.status_code == 200, r.text
    return p


def error_text(r: Any) -> str:
    try:
        return str(r.json().get("detail", ""))
    except Exception:  # noqa: BLE001 - a body that is not JSON is its own text
        return r.text


limits.save({"enabled": False})
owner = login_owner()
admin = Person("admin@example.com", "Admin")
manager = Person("manager@example.com", "Editor")  # MANAGE on the tables
editor = Person("editor@example.com", "Editor")  # SELECT and MODIFY only
analyst = Person("analyst@example.com", "Analyst")  # SELECT
viewer = Person("viewer@example.com", "Viewer")  # BROWSE only
nobody = Person("nobody@example.com", "Data Engineer")  # nothing at all
maskuser = Person("maskuser@example.com", "Editor")  # a column mask applies to this person
filteruser = Person("filteruser@example.com", "Editor")  # a row filter applies to this person
CAT = owner.sql("select current_database()").json()["rows"][0][0]
E, P, D, B, V = (f"{CAT}.{SCHEMA}.{t}" for t in ("events", "people", "drift_t", "big", "v_people"))


def url(fqn: str, suffix: str = "") -> str:
    c, s, t = fqn.split(".")
    return f"/api/profiling/{c}/{s}/{t}{suffix}"


def now_ms() -> int:
    return int(time.time() * 1000)


def grant(fqn: str, who: Person, *privileges: str) -> None:
    r = owner.call("POST", "/api/catalog/grants", json={"fqn": fqn, "principals": [who.name], "privileges": list(privileges)})
    assert r.status_code == 200, f"grant {privileges} on {fqn}: {r.status_code} {r.text[:200]}"
    if data_access.mode() == "grants":
        data_admin.add_usage_grants(catalog_store.all_grants(), catalog_store.add_grants)
        data_access.invalidate()


def stamp(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def build(mode: str) -> None:
    """The tables, policies and grants, rebuilt from nothing in a table access mode."""
    data_access.set_mode(mode)
    for g in catalog_store.all_grants():
        catalog_store.remove_grant(g["fqn"], g["principal"], g["privilege"])
    data_access.invalidate()
    catalog_store.forget(f"{CAT}.{SCHEMA}")
    owner.sql(f"drop schema if exists {CAT}.{SCHEMA} cascade")
    start, _end = profiling.window("1_day", now_ms())
    statements = (
        f"create schema {CAT}.{SCHEMA}",
        f"create table {E} as select i as id, case when i % 4 = 0 then 'new' when i % 4 = 1 then 'open' when i % 4 = 2 then 'closed' else 'void' end as status, "
        "case when i % 5 = 0 then 'US' else 'UK' end as country, case when i % 10 = 0 then null else i * 1.5 end as amount, i % 2 = 0 as flag, "
        "'user' || i || '@example.com' as email, case when i % 3 = 0 then null else 'n' || (i % 7) end as note, "
        f"timestamp '{stamp(start)}' + i * interval 20 second as created_at from range(0, 2000) t(i) "
        "union all select 100000 + i, 'old', 'US', 1.0, true, 'old' || i || '@example.com', null, "
        f"timestamp '{stamp(start)}' - interval 2 day + i * interval 20 second from range(0, 500) t(i)",
        f"create table {P} as select i as id, 'Name ' || i as name, 'person' || i || '@example.com' as email, "
        "case when i % 3 = 0 then 'US' when i % 3 = 1 then 'UK' else 'DE' end as country, 50000 + i * 10 as salary from range(0, 300) t(i)",
        f"create view {V} as select * from {P}",
        f"create table {D} as select i as id, case when i % 2 = 0 then 'A' else 'B' end as grp, (i % 100) * 1.0 as score, case when i % 20 = 0 then null else i end as maybe "
        "from range(0, 1000) t(i)",
        f"create table {B} as select i as id, i % 10 as bucket from range(0, 5000) t(i)",
    )
    for statement in statements:
        r = owner.sql(statement)
        assert r.status_code == 200, f"{statement[:60]}: {r.text[:200]}"
    cond = lambda who: {"mode": "apply_to", "users": [who.name], "groups": [], "roles": [], "admins_exempt": True}  # noqa: E731
    for url_, body in (("/api/policies/data/column-masks", {"name": "pf mask email", "fqn": P, "column": "email", "mask": {"kind": "redact", "text": "MASKED"}, "condition": cond(maskuser)}),
                       ("/api/policies/data/row-filters", {"name": "pf us only", "fqn": P, "predicate": "country = 'US'", "condition": cond(filteruser)}),
                       ("/api/policies/data/column-masks", {"name": "pf mask email editor", "fqn": E, "column": "email", "mask": {"kind": "redact", "text": "MASKED"}, "condition": cond(editor)})):
        r = owner.call("POST", url_, json=body)
        assert r.status_code == 201, r.text
    if mode == "grants":
        grant(CAT, viewer, "BROWSE")
        for table in (E, P, D, B):
            grant(table, analyst, "SELECT")
            grant(table, manager, "SELECT", "MANAGE")
        grant(E, editor, "SELECT", "MODIFY")
        grant(P, maskuser, "SELECT")
        grant(V, maskuser, "SELECT")
        grant(P, filteruser, "SELECT")
    else:
        grant(CAT, owner, "ALL PRIVILEGES")  # the way a migrated workspace is secured: everything not named is closed
        for table in (E, P, D, B):
            grant(table, analyst, "SELECT")
            grant(table, manager, "SELECT")
            grant(table, manager, "MANAGE")
        grant(E, editor, "SELECT")
        grant(E, editor, "MODIFY")
        for who, table in ((maskuser, P), (maskuser, V), (filteruser, P)):
            grant(table, who, "SELECT")
    for table in (E, P, D, B, V):
        pstore.delete_profile(table)


def wait_run(run_id: int, seconds: float = 90) -> dict[str, Any]:
    end = time.time() + seconds
    while time.time() < end:
        run = pstore.get_run(run_id)
        if run and run["status"] != "running":
            return run
        time.sleep(0.2)
    raise AssertionError(f"run {run_id} did not end")


def run_now(who: Person, fqn: str) -> dict[str, Any]:
    """Press Run now and wait for the run to end: its stored row."""
    r = who.post(url(fqn, "/run"))
    assert r.status_code == 202, f"run {fqn}: {r.status_code} {r.text[:200]}"
    return wait_run(r.json()["id"])


def metrics_of(who: Person, fqn: str, run_id: int | None = None) -> dict[str, dict[str, Any]]:
    r = who.get(url(fqn, "/metrics"), params={} if run_id is None else {"run_id": run_id})
    return {m["column"]: m for m in r.json()["columns"]}


def settings(**kw: Any) -> dict[str, Any]:
    return {"mode": "snapshot", "sample_rows": 100_000, "cron": None, "timezone": "UTC", "enabled": True, **kw}


def window_checks() -> None:
    sat = int(datetime(2026, 10, 17, 17, 30, tzinfo=timezone.utc).timestamp() * 1000)
    at = lambda *a: int(datetime(*a, tzinfo=timezone.utc).timestamp() * 1000)  # noqa: E731
    want = {"5_minutes": (at(2026, 10, 17, 17, 25), at(2026, 10, 17, 17, 30)), "30_minutes": (at(2026, 10, 17, 17, 0), at(2026, 10, 17, 17, 30)),
            "1_hour": (at(2026, 10, 17, 16), at(2026, 10, 17, 17)), "1_day": (at(2026, 10, 16), at(2026, 10, 17)), "1_week": (at(2026, 10, 5), at(2026, 10, 12)),
            "1_month": (at(2026, 9, 1), at(2026, 10, 1)), "1_year": (at(2025, 1, 1), at(2026, 1, 1))}
    for g, span in want.items():
        check(f"window: the last complete {g} window before Saturday 17:30 UTC", profiling.window(g, sat) == span, str(profiling.window(g, sat)))
    check("window: a month window in January is December of the year before", profiling.window("1_month", at(2026, 1, 15)) == (at(2025, 12, 1), at(2026, 1, 1)))
    check("window: a week window on a Monday is the week that ended that morning", profiling.window("1_week", at(2026, 10, 12, 0, 5)) == (at(2026, 10, 5), at(2026, 10, 12)))
    try:
        profiling.window("2_days", sat)
        check("window: an unknown size is refused", False)
    except QualityError:
        check("window: an unknown size is refused", True)


def drift_math_checks() -> None:
    check("drift math: equal shares have PSI 0 and distance 0", profile_drift.psi([0.5, 0.5], [0.5, 0.5]) == 0 and profile_drift.js_distance([0.5, 0.5], [0.5, 0.5]) == 0)
    check("drift math: PSI of 50/50 against 90/10 is 0.879", abs(profile_drift.psi([0.5, 0.5], [0.9, 0.1]) - 0.8789) < 0.001, str(profile_drift.psi([0.5, 0.5], [0.9, 0.1])))
    check("drift math: the distance of shares that share no value is 1", abs(profile_drift.js_distance([1.0, 0.0], [0.0, 1.0]) - 1.0) < 1e-9)
    check("drift math: Databricks bands: 0.05 none, 0.15 moderate, 0.2 significant", [profile_drift.level(v) for v in (0.05, 0.15, 0.2, None)] == ["none", "moderate", "significant", None])
    a = {"lo": 0.0, "hi": 100.0, "counts": [10] * 10}
    same = profile_drift.bin_shares(a, {"lo": 0.0, "hi": 100.0, "counts": [20] * 10})
    check("drift math: histograms of the same shape have PSI 0 whatever their size", same is not None and profile_drift.psi(*same) < 1e-9)
    moved = profile_drift.bin_shares(a, {"lo": 100.0, "hi": 200.0, "counts": [10] * 10})
    check("drift math: histograms of disjoint ranges are far apart", moved is not None and profile_drift.psi(*moved) > 1.0 and profile_drift.js_distance(*moved) > 0.9)
    point = profile_drift.bin_shares({"lo": 5.0, "hi": 5.0, "counts": [7]}, {"lo": 5.0, "hi": 5.0, "counts": [9]})
    check("drift math: two columns that hold one equal value do not drift", point is not None and profile_drift.psi(*point) == 0)
    values = profile_drift.value_shares([["a", 5], ["b", 5]], [["b", 5], ["c", 5]])
    check("drift math: a value one run lacks counts as 0", values is not None and values[0] == [0.5, 0.5, 0.0] and values[1] == [0.0, 0.5, 0.5])
    check("drift math: an empty distribution cannot be compared", profile_drift.value_shares([], [["a", 1]]) is None)


def schedule_checks(mode: str) -> None:
    for cron, firing, ok in (("* * * * *", True, False), ("* * * * *", False, True), ("*/4 * * * *", True, False), ("*/5 * * * *", True, True), ("0,2 * * * *", True, False),
                             ("0/10 * * * * ?", True, False), ("0 0 12 * * ?", True, True), ("0 */6 * * *", True, True), ("30 8 * * 1-5", True, True)):
        try:
            scheduler.validate(cron, "UTC", firing=firing)
            passed = True
        except ValueError:
            passed = False
        check(f"{mode}: schedule '{cron}' {'firing' if firing else 'switched off'} is {'accepted' if ok else 'refused'}", passed == ok)
    try:
        scheduler.validate("not a cron")
        check(f"{mode}: a schedule that does not parse is refused even when switched off", False)
    except ValueError:
        check(f"{mode}: a schedule that does not parse is refused even when switched off", True)
    check(f"{mode}: a schedule saved before the limit still fires", scheduler.next_fire("* * * * *", "UTC", now_ms()) is not None)
    for label, call in (("a suite", lambda firing: suites._schedule("* * * * *", "UTC", firing)),):
        try:
            call(True)
            check(f"{mode}: {label} fires no more often than every 5 minutes", False)
        except QualityError as e:
            check(f"{mode}: {label} fires no more often than every 5 minutes", "5 minutes" in str(e), str(e))
        check(f"{mode}: {label} that is paused keeps its old schedule", call(False) == ("* * * * *", "UTC"))
    r = owner.put("/api/pii/config", {"table": E, "cron": "* * * * *", "timezone": "UTC", "enabled": True})
    check(f"{mode}: a personal data scan every minute is refused (400)", r.status_code == 400 and "5 minutes" in error_text(r), f"{r.status_code} {r.text[:150]}")
    r = owner.put("/api/pii/config", {"table": E, "cron": "* * * * *", "timezone": "UTC", "enabled": False})
    check(f"{mode}: ... unless the schedule is switched off", r.status_code == 200, f"{r.status_code} {r.text[:150]}")
    owner.put("/api/pii/config", {"table": E, "cron": None, "timezone": "UTC", "enabled": False})
    from app.quality import contracts, maintenance
    try:
        contracts.normalize({"schema": [{"name": "id", "type": "BIGINT", "nullable": False}], "schedule": "* * * * *", "status": "active"}, "duckdb")
        check(f"{mode}: an active contract checked every minute is refused", False)
    except QualityError as e:
        check(f"{mode}: an active contract checked every minute is refused", "5 minutes" in str(e) or "Schedule" in str(e), str(e)[:150])
    draft = contracts.normalize({"schema": [{"name": "id", "type": "BIGINT", "nullable": False}], "schedule": "* * * * *", "status": "draft"}, "duckdb")
    check(f"{mode}: a draft contract is not checked on its schedule, so an old schedule stays", draft["schedule"] == "* * * * *")
    try:
        maintenance._schedule({"enabled": True, "cron": "* * * * *"}, "OPTIMIZE schedule")
        check(f"{mode}: a maintenance schedule every minute is refused", False)
    except QualityError as e:
        check(f"{mode}: a maintenance schedule every minute is refused", "5 minutes" in str(e), str(e))
    check(f"{mode}: ... unless it is switched off", maintenance._schedule({"enabled": False, "cron": "* * * * *"}, "OPTIMIZE schedule")["cron"] == "* * * * *")


def table_state(mode: str) -> None:
    print(f"\n-- {mode}: table access mode {data_access.mode()}")
    schedule_checks(mode)

    # ------------------------------------------------------------------ who may do what
    check(f"{mode}: a table with no profile says so", owner.get(url(E)).json()["exists"] is False and owner.get(url(E)).json()["can_manage"] is True)
    body = settings(mode="snapshot", cron="0 6 * * *")
    for who, label in ((analyst, "an Analyst with SELECT"), (viewer, "a Viewer"), (nobody, "a person with nothing"), (editor, "an Editor with MODIFY but not MANAGE")):
        r = who.put(url(E), body)
        check(f"{mode}: {label} cannot set up a profile ({r.status_code})", r.status_code == 403, r.text[:120])
    r = manager.put(url(E), body)
    check(f"{mode}: a manager of the table sets it up", r.status_code == 200 and r.json()["exists"] and r.json()["config"]["owner"] == owner.name, f"{r.status_code} {r.text[:200]}")
    saved = r.json()
    again = manager.put(url(E), body).json()
    strip = lambda s: {**s["config"], "updated_at": 0}  # noqa: E731
    check(f"{mode}: saving the same settings twice changes nothing, the schedule keeps its next run", strip(again) == strip(saved) and again["config"]["next_run_at"] == saved["config"]["next_run_at"])
    check(f"{mode}: an administrator changes it too", admin.put(url(E), body).status_code == 200 and owner.put(url(E), body).status_code == 200)
    check(f"{mode}: it runs as the table's owner", pstore.get_config(E)["owner"] == owner.name)
    check(f"{mode}: the manager sees the choices of the form", saved["options"]["limits"]["min_interval_minutes"] == 5 and "created_at" in saved["options"]["time_columns"])
    check(f"{mode}: SELECT alone gets no form choices and cannot change anything", analyst.get(url(E)).json()["options"] is None and analyst.get(url(E)).json()["can_manage"] is False)

    check(f"{mode}: a bad mode is 422", owner.put(url(E), {**body, "mode": "stream"}).status_code == 422)
    for label, patch in (("a sample under the minimum", {"sample_rows": 999}), ("a sample over the maximum", {"sample_rows": 500_001}), ("a sample that is a boolean", {"sample_rows": True}),
                         ("a time series without a timestamp column", {"mode": "time_series", "granularity": "1_day"}),
                         ("a time series without a window size", {"mode": "time_series", "timestamp_column": "created_at"}),
                         ("an unknown window size", {"mode": "time_series", "timestamp_column": "created_at", "granularity": "2_days"}),
                         ("a timestamp column that is a number", {"mode": "time_series", "timestamp_column": "id", "granularity": "1_day"}),
                         ("a timestamp column the table lacks", {"mode": "time_series", "timestamp_column": "nope", "granularity": "1_day"}),
                         ("a schedule every minute", {"cron": "* * * * *"}), ("a schedule that does not parse", {"cron": "bad cron"}), ("an unknown time zone", {"cron": "0 6 * * *", "timezone": "Mars/Base"})):
        r = owner.put(url(E), {**body, **patch})
        check(f"{mode}: {label} is refused (400)", r.status_code == 400, f"{r.status_code} {r.text[:120]}")
    r = owner.put(url(E), {**body, "cron": "* * * * *", "enabled": False})
    check(f"{mode}: a schedule every minute is accepted while it is switched off", r.status_code == 200 and r.json()["config"]["next_run_at"] is None, f"{r.status_code} {r.text[:120]}")
    check(f"{mode}: a table that does not exist has no profile to set up (404)", owner.put(url(f"{CAT}.{SCHEMA}.nope"), body).status_code == 404)
    check(f"{mode}: a name with a dot in it is 400", owner.get(f"/api/profiling/{CAT}/{SCHEMA}/a.b").status_code == 400)
    owner.put(url(E), body)

    # ------------------------------------------------------------------ a snapshot
    run = run_now(manager, E)
    check(f"{mode}: a snapshot of 2500 rows ends well", run["status"] == "success" and run["row_count"] == 2500 and run["rows_profiled"] == 2500 and run["sampled"] is False
          and run["trigger"] == "manual" and run["run_by"] == manager.name and run["window_start"] is None, str(run))
    m = metrics_of(owner, E)
    check(f"{mode}: every column has a row", list(m) == ["id", "status", "country", "amount", "flag", "email", "note", "created_at"], str(list(m)))
    amount = [1.5 * i for i in range(2000) if i % 10] + [1.0] * 500
    check(f"{mode}: nulls, distinct values, range, mean and deviation of a number are exact", m["amount"]["num_nulls"] == 200 and abs(m["amount"]["percent_null"] - 8.0) < 1e-9 and m["amount"]["min"] == 1.0
          and m["amount"]["max"] == 2998.5 and abs(m["amount"]["avg"] - sum(amount) / len(amount)) < 1e-6 and m["amount"]["stddev"] > 0, str(m["amount"]))
    check(f"{mode}: the histogram of a number sums to its non-null count", m["amount"]["histogram"] is not None and sum(m["amount"]["histogram"]["counts"]) == 2300 and len(m["amount"]["histogram"]["counts"]) == 10)
    check(f"{mode}: the values of a column that repeats come with counts, the top 5 first", m["status"]["distribution"] == [["closed", 500], ["new", 500], ["old", 500], ["open", 500], ["void", 500]]
          and len(m["status"]["top_values"]) == 5 and m["status"]["top_values"][0]["share"] == 0.2, str(m["status"]))
    check(f"{mode}: a boolean keeps its two counts", sorted(m["flag"]["distribution"], key=lambda x: x[0]) == [["False", 1000], ["True", 1500]], str(m["flag"]["distribution"]))
    check(f"{mode}: an identifier column (every value once) keeps no value", m["email"]["distribution"] is None and m["email"]["top_values"] == [] and m["email"]["distinct_count"] == 2500
          and m["id"]["distribution"] is None, str(m["email"]))
    check(f"{mode}: a date column has its range and no values", m["created_at"]["min"] is not None and m["created_at"]["max"] is not None and m["created_at"]["distribution"] is None)
    check(f"{mode}: a column with nulls counts them", m["note"]["num_nulls"] == 667 + 500 and m["note"]["count"] == 1333, str(m["note"]))

    # ------------------------------------------------------------------ who sees the figures
    check(f"{mode}: SELECT without a policy reads the figures", analyst.get(url(E, "/metrics")).json()["values_hidden"] is False and metrics_of(analyst, E)["amount"]["num_nulls"] == 200)
    for who, label in ((editor, "a person a column mask applies to"),):
        j = who.get(url(E, "/metrics")).json()
        check(f"{mode}: {label} gets the figures withheld", j["values_hidden"] is True and j["columns"] == [] and j["run"]["status"] == "success" and "row_count" not in j["run"], str(j)[:200])
    runs = editor.get(url(E, "/runs")).json()
    check(f"{mode}: ... and sees only how the runs ended", runs["values_hidden"] is True and all(set(r) == {"id", "status", "trigger", "started_at", "finished_at", "mode", "window_start", "window_end"} for r in runs["runs"]))
    check(f"{mode}: ... drift and trend are withheld too", editor.get(url(E, "/drift")).json()["columns"] == [] and editor.get(url(E, "/trend")).json()["points"] == [])
    if mode == "grants":
        j = viewer.get(url(E)).json()
        check("grants: BROWSE only sees that a profile exists and how its last run ended", j["exists"] is True and j["config"] is None and j["options"] is None and j["can_read"] is False
              and j["latest"]["status"] == "success" and "row_count" not in j["latest"], str(j)[:250])
        check("grants: BROWSE only gets no figure", viewer.get(url(E, "/metrics")).json()["columns"] == [] and viewer.get(url(E, "/trend")).json()["points"] == [])
        check("grants: nobody without access reads anything (403)", all(nobody.get(url(E, s)).status_code == 403 for s in ("", "/runs", "/metrics", "/drift", "/trend")))
        check("grants: the owner sees the same profile as before", owner.get(url(E)).json()["config"]["mode"] == "snapshot")
    check(f"{mode}: a run of another table is 404 for this one", owner.get(url(E, "/metrics"), params={"run_id": 999999}).status_code == 404)
    for who in (owner, admin, manager, editor, analyst, viewer, nobody):
        codes = {s or "state": who.get(url(E, s)).status_code for s in ("", "/runs", "/metrics", "/drift", "/trend")}
        check(f"{mode}: every read of the Profile tab answers 2xx or 403 for {who.name}", all(c in (200, 403) for c in codes.values()), str(codes))

    # ------------------------------------------------------------------ running: who, twice, at once
    for who, label in ((analyst, "SELECT"), (editor, "MODIFY"), (viewer, "BROWSE"), (nobody, "nothing")):
        check(f"{mode}: running needs MANAGE (403 for {label})", who.post(url(E, "/run")).status_code == 403)
    check(f"{mode}: a table with no profile cannot run (404)", owner.post(url(D, "/run")).status_code == 404)
    runs_before = len(pstore.list_runs(E, 500))
    codes: list[int] = []
    barrier = threading.Barrier(6)

    def fire() -> None:
        barrier.wait()
        codes.append(manager.post(url(E, "/run")).status_code)

    workers = [threading.Thread(target=fire) for _ in range(6)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    wait_end = time.time() + 60
    while pstore.running_run(E) is not None and time.time() < wait_end:
        time.sleep(0.2)
    made = len(pstore.list_runs(E, 500)) - runs_before
    check(f"{mode}: six clicks at once start one run at a time, the others get 409, none is a 5xx", set(codes) <= {202, 409} and codes.count(202) >= 1 and made == codes.count(202), f"{codes} made {made}")
    wedge = pstore.start_run(E, {**profiling._values(pstore.get_config(E), "manual", "x", None)}, now_ms())
    r = manager.post(url(E, "/run"))
    check(f"{mode}: a run while one is running answers 409 and starts nothing", r.status_code == 409 and "already running" in error_text(r) and len(pstore.list_runs(E, 500)) == runs_before + made + 1, f"{r.status_code} {r.text[:120]}")
    check(f"{mode}: the running run shows on the tab state", owner.get(url(E)).json()["running"] == wedge)
    pstore.finish_run(wedge, status="failed", now=now_ms(), error="test")

    # ------------------------------------------------------------------ a time series: the last complete window
    ts = settings(mode="time_series", timestamp_column="created_at", granularity="1_day")
    r = manager.put(url(E), ts)
    check(f"{mode}: a time series profile is set up on a timestamp column", r.status_code == 200 and r.json()["config"]["granularity"] == "1_day" and r.json()["config"]["timestamp_column"] == "created_at", r.text[:200])
    run = run_now(manager, E)
    start, end = profiling.window("1_day", now_ms())
    check(f"{mode}: it measures only the rows of the last complete day (2000 of 2500)", run["status"] == "success" and run["row_count"] == 2000 and run["window_start"] == start and run["window_end"] == end
          and run["mode"] == "time_series", str(run))
    m = metrics_of(owner, E)
    check(f"{mode}: the figures are those of the window", m["status"]["distribution"] == [["closed", 500], ["new", 500], ["open", 500], ["void", 500]] and m["amount"]["num_nulls"] == 200 and m["amount"]["min"] == 1.5, str(m["status"]))
    d = owner.get(url(E, "/drift")).json()
    check(f"{mode}: the first run of a kind has no drift (a snapshot is not comparable)", d["compared"] is None and d["columns"] == [], str(d)[:200])
    run2 = run_now(manager, E)
    d = owner.get(url(E, "/drift")).json()
    check(f"{mode}: the same window measured again does not drift", run2["status"] == "success" and d["compared"]["id"] == run["id"] and d["row_count_delta"] == 0 and len(d["columns"]) == 8
          and all(c["level"] in ("none", None) and (c["psi"] or 0) < 1e-6 for c in d["columns"]), str(d)[:300])
    ts_runs = owner.get(url(E, "/runs")).json()["runs"]
    check(f"{mode}: the runs list is newest first and tells the window", ts_runs[0]["id"] == run2["id"] and ts_runs[0]["window_start"] == start)
    r = owner.get(url(E, "/trend"), params={"column": "amount"})
    check(f"{mode}: the trend gives the row count and the null share of a column for each successful run", [p["row_count"] for p in r.json()["points"]][-2:] == [2000, 2000]
          and r.json()["points"][-1]["percent_null"] == 10.0, str(r.json())[:250])
    owner.put(url(E), body)

    # ------------------------------------------------------------------ drift between runs after the data changed
    r = owner.put(url(D), settings())
    check(f"{mode}: a profile of a second table", r.status_code == 200)
    first = run_now(owner, D)
    d = owner.get(url(D, "/drift")).json()
    check(f"{mode}: the first run has nothing to compare with", first["status"] == "success" and d["compared"] is None)
    unchanged = run_now(owner, D)
    d = owner.get(url(D, "/drift")).json()
    check(f"{mode}: an unchanged table shows no drift and no row count change", d["compared"]["id"] == first["id"] and d["row_count_delta"] == 0
          and all(c["level"] == "none" for c in d["columns"] if c["psi"] is not None) and {c["column"] for c in d["columns"]} == {"id", "grp", "score", "maybe"}, str(d)[:300])
    for statement in (f"update {D} set grp = 'C'", f"update {D} set score = score + 100", f"insert into {D} select 1000 + i, 'C', 150.0 + i % 10, null from range(0, 500) t(i)"):
        assert owner.sql(statement).status_code == 200, statement
    changed = run_now(owner, D)
    d = owner.get(url(D, "/drift")).json()
    cols = {c["column"]: c for c in d["columns"]}
    check(f"{mode}: a changed table drifts from the run before: 500 more rows", changed["row_count"] == 1500 and d["compared"]["id"] == unchanged["id"] and d["row_count_delta"] == 500, str(d)[:300])
    check(f"{mode}: a column whose values all changed has a significant drift over its values", cols["grp"]["level"] == "significant" and cols["grp"]["basis"] == "values" and cols["grp"]["psi"] > 2
          and cols["grp"]["js_distance"] > 0.9, str(cols["grp"]))
    check(f"{mode}: a number that moved has a significant drift over value ranges, the mean moved by 110", cols["score"]["level"] == "significant" and cols["score"]["basis"] in ("bins", "values") and abs(cols["score"]["avg_delta"] - 105.0) < 15, str(cols["score"]))
    check(f"{mode}: more nulls show as a change of the null share (5% to 36.7%)", abs(cols["maybe"]["percent_null_delta"] - (550 / 1500 * 100 - 5.0)) < 1e-6, str(cols["maybe"]))
    check(f"{mode}: distinct values change is a delta", cols["grp"]["distinct_delta"] == -1, str(cols["grp"]))
    again = run_now(owner, D)
    d = owner.get(url(D, "/drift")).json()
    check(f"{mode}: and settles again when it stops changing", again["status"] == "success" and d["row_count_delta"] == 0 and all(c["level"] in ("none", None) for c in d["columns"]), str(d)[:300])
    old = owner.get(url(D, "/drift"), params={"run_id": changed["id"]}).json()
    check(f"{mode}: an older run keeps its own drift", old["run"]["id"] == changed["id"] and old["row_count_delta"] == 500)
    check(f"{mode}: the trend of the null share shows the jump", [round(p["percent_null"], 1) for p in owner.get(url(D, "/trend"), params={"column": "maybe"}).json()["points"]] == [5.0, 5.0, 36.7, 36.7])

    # ------------------------------------------------------------------ a table larger than the cap is sampled
    r = owner.put(url(B), settings(sample_rows=1000))
    run = run_now(owner, B)
    check(f"{mode}: a table of 5000 rows with a cap of 1000 is sampled and the run says so", r.status_code == 200 and run["status"] == "success" and run["sampled"] is True
          and run["row_count"] == 5000 and run["rows_profiled"] == 1000 and run["sample_rows"] == 1000, str(run))
    m = metrics_of(owner, B)
    check(f"{mode}: the figures of a sample count its rows", m["id"]["count"] == 1000 and m["bucket"]["distinct_count"] == 10 and sum(m["id"]["histogram"]["counts"]) == 1000, str(m["id"])[:200])
    owner.put(url(B), settings(sample_rows=10_000))
    run = run_now(owner, B)
    check(f"{mode}: a cap above the table's size reads all of it", run["sampled"] is False and run["rows_profiled"] == 5000 and metrics_of(owner, B)["id"]["max"] == 4999)

    # ------------------------------------------------------------------ policies: masks, filters, views, pii
    owner.put(url(P), settings())
    catalog_store.set_tags(f"{P}#name", [{"key": "pii.person_name", "value": "high"}])
    run = run_now(owner, P)
    m = metrics_of(owner, P)
    check(f"{mode}: a column tagged pii keeps counts and no value or range", run["status"] == "success" and m["name"]["status"] == "sensitive" and m["name"]["count"] == 300 and m["name"]["distinct_count"] == 300
          and m["name"]["min"] is None and m["name"]["distribution"] is None and m["name"]["top_values"] == [], str(m["name"]))
    check(f"{mode}: a column no policy limits is measured", m["country"]["status"] == "ok" and m["country"]["distribution"] == [["DE", 100], ["UK", 100], ["US", 100]] and m["salary"]["min"] == 50000)
    pcfg = pstore.get_config(P)
    pstore.save_config(P, {**pcfg, "owner": maskuser.name, "next_run_at": None}, now_ms())
    run = run_now(manager, P)
    m = metrics_of(owner, P)
    check(f"{mode}: run as an account a column mask applies to, the masked column is recorded masked with no figure", run["status"] == "success" and run["columns_masked"] == 1 and m["email"]["status"] == "masked"
          and all(m["email"][k] is None for k in ("count", "num_nulls", "percent_null", "distinct_count", "min", "max", "distribution", "histogram")) and "mask" in m["email"]["reason"], str(m["email"]))
    check(f"{mode}: ... and every other column and the row count are the whole table's", run["row_count"] == 300 and m["country"]["distribution"] == [["DE", 100], ["UK", 100], ["US", 100]] and m["salary"]["count"] == 300
          and m["id"]["count"] == 300, str(m["country"]))
    check(f"{mode}: the run records who clicked and that the masked account measured", run["run_by"] == manager.name and pstore.get_config(P)["owner"] == maskuser.name)
    check(f"{mode}: a reader a policy does not limit sees the masked column as masked", metrics_of(analyst, P)["email"]["status"] == "masked")
    r = maskuser.get(url(P, "/metrics"))
    check(f"{mode}: the person the mask applies to gets no figure from what was measured for everyone", r.status_code in (200, 403) and (r.status_code == 403 or r.json()["columns"] == []), r.text[:150])

    pstore.save_config(P, {**pcfg, "owner": filteruser.name, "next_run_at": None}, now_ms())
    before = len(pstore.list_runs(P, 500))
    r = manager.post(url(P, "/run"))
    check(f"{mode}: run as an account a row filter applies to is refused (403) and stores nothing", r.status_code == 403 and "row filter" in error_text(r) and len(pstore.list_runs(P, 500)) == before, f"{r.status_code} {r.text[:200]}")
    with governance.as_owner(filteruser.name):
        profiling.run_scheduled(P, 4242)
    last = pstore.list_runs(P, 1)[0]
    check(f"{mode}: the same on a schedule is recorded as a refused run with the reason", last["status"] == "refused" and last["slot"] == 4242 and "row filter" in (last["error"] or ""), str(last))
    check(f"{mode}: a refused run shows on the tab", owner.get(url(P)).json()["latest"]["status"] == "refused" and "row filter" in owner.get(url(P)).json()["latest"]["error"])
    with governance.as_owner(filteruser.name):
        profiling.run_scheduled(P, 4242)
    check(f"{mode}: firing the refused slot again records nothing more", len([r for r in pstore.list_runs(P, 500) if r["slot"] == 4242]) == 1)
    pstore.save_config(P, {**pcfg, "owner": owner.name, "next_run_at": None}, now_ms())

    owner.put(url(V), settings())
    pstore.save_config(V, {**pstore.get_config(V), "owner": maskuser.name, "next_run_at": None}, now_ms())
    run = run_now(owner, V)
    check(f"{mode}: a view over a masked table, run as the account the mask applies to, is refused", run["status"] == "refused" and "policy" in (run["error"] or ""), str(run))
    pstore.save_config(V, {**pstore.get_config(V), "owner": owner.name, "next_run_at": None}, now_ms())
    run = run_now(owner, V)
    check(f"{mode}: a view is profiled like a table for an account no policy applies to", run["status"] == "success" and run["row_count"] == 300 and metrics_of(owner, V)["salary"]["max"] == 52990)

    # ------------------------------------------------------------------ bounds: a statement that never ends, a budget that ended
    eng = common.engine(None)
    t0 = time.time()
    try:
        with scheduler.bounded(eng, 1) as budgeted:
            budgeted.execute("select max(a.i * b.i + a.i % 7) from range(60000) a(i), range(60000) b(i)", 1)
        check(f"{mode}: a slow statement is stopped by the run budget", False, "it finished")
    except scheduler.RunTimeout as e:
        check(f"{mode}: a slow statement is stopped by the run budget within seconds, as a RunTimeout", time.time() - t0 < 15 and "longer than 1 seconds" in str(e), f"{time.time() - t0:.1f}s {e}")
    except EngineError as e:
        check(f"{mode}: a slow statement is stopped by the run budget", False, f"plain EngineError {e}")
    check(f"{mode}: the warehouse is free again after the interrupt", common.scalar(eng, "select 41 + 1") == 42)
    with scheduler.bounded(eng, 0.2) as budgeted:
        time.sleep(0.5)
        try:
            budgeted.execute("select 1", 1)
            check(f"{mode}: no statement starts after the budget ended", False)
        except scheduler.RunTimeout:
            check(f"{mode}: no statement starts after the budget ended", True)
    patched = scheduler.RUN_TIMEOUT_SECONDS
    scheduler.RUN_TIMEOUT_SECONDS = 0.0005
    try:
        run_id = profiling.begin(pstore.get_config(D), "manual", owner.name)
        profiling.execute(run_id, pstore.get_config(D))
        run = pstore.get_run(run_id)
    finally:
        scheduler.RUN_TIMEOUT_SECONDS = patched
    check(f"{mode}: a profile whose budget ended is recorded as failed with the reason", run["status"] == "failed" and "longer than" in (run["error"] or ""), str(run))
    check(f"{mode}: a failed run leaves no metrics and does not block the next run", pstore.metrics_of(run["id"]) == [] and run_now(owner, D)["status"] == "success")

    # ------------------------------------------------------------------ schedules: one run per slot
    owner.put(url(D), settings(cron="0 6 * * *"))
    slot = now_ms() - 30_000
    pstore.set_next_run(D, slot)
    profiling.tick(now_ms())
    deadline = time.time() + 60
    while time.time() < deadline and not any(r["slot"] == slot and r["status"] != "running" for r in pstore.list_runs(D, 100)):
        time.sleep(0.2)
    slot_runs = [r for r in pstore.list_runs(D, 100) if r["slot"] == slot]
    check(f"{mode}: a due schedule runs once as the owner", len(slot_runs) == 1 and slot_runs[0]["status"] == "success" and slot_runs[0]["trigger"] == "schedule" and slot_runs[0]["run_by"] == owner.name, str(slot_runs))
    nxt = pstore.get_config(D)["next_run_at"]
    check(f"{mode}: the next run was advanced before the run started", nxt is not None and nxt > now_ms())
    profiling.run_scheduled(D, slot)
    profiling.tick(now_ms())
    check(f"{mode}: the same slot fired again, by hand and by a tick, makes no second run", len([r for r in pstore.list_runs(D, 100) if r["slot"] == slot]) == 1)
    n = len(pstore.list_runs(D, 100))
    pstore.set_next_run(D, now_ms() - 10 * 60_000)
    profiling.tick(now_ms())
    time.sleep(0.5)
    check(f"{mode}: a slot missed by more than 2 minutes is skipped, not run late", len(pstore.list_runs(D, 100)) == n and pstore.get_config(D)["next_run_at"] > now_ms())
    busy = pstore.start_run(D, profiling._values(pstore.get_config(D), "manual", "x", None), now_ms())
    profiling.run_scheduled(D, 777)
    check(f"{mode}: a slot that finds the table busy does nothing", not any(r["slot"] == 777 for r in pstore.list_runs(D, 100)))
    pstore.finish_run(busy, status="failed", now=now_ms(), error="test")
    pstore.fail_interrupted(now_ms() + 10_000)
    check(f"{mode}: a run left running by a server that stopped is closed at the next start", pstore.running_run(D) is None)
    cfg_d = pstore.get_config(D)
    scheduler.submit("ghost@example.com", profiling.run_scheduled, D, 9001, gone=lambda message: profiling._gone(cfg_d, 9001, message))
    deadline = time.time() + 30
    while time.time() < deadline and not any(r["slot"] == 9001 for r in pstore.list_runs(D, 100)):
        time.sleep(0.2)
    gone_run = next((r for r in pstore.list_runs(D, 100) if r["slot"] == 9001), None)
    check(f"{mode}: a schedule whose owner account is gone records a failed run that says so and measures nothing", gone_run is not None and gone_run["status"] == "failed"
          and "ghost@example.com" in (gone_run["error"] or "") and pstore.metrics_of(gone_run["id"]) == [], str(gone_run))
    pending = pstore.start_run(D, profiling._values(pstore.get_config(D), "manual", "x", None), now_ms())
    manager.call("DELETE", url(D))
    pstore.finish_run(pending, status="success", now=now_ms(), row_count=1, rows_profiled=1, metrics=[{"column": "id", "type": "BIGINT", "status": "ok"}])
    check(f"{mode}: a run that ends after its profile was deleted stores nothing", pstore.get_run(pending) is None and pstore.metrics_of(pending) == [] and pstore.get_config(D) is None)
    owner.put(url(D), settings())
    owner.put(url(D), settings(cron="0 6 * * *", enabled=False))
    check(f"{mode}: a switched off schedule has no next run and is never due", pstore.get_config(D)["next_run_at"] is None and all(c["fqn"] != D for c in pstore.due_configs(now_ms() + 10 ** 12)))

    # ------------------------------------------------------------------ delete, rename, drop
    for who, label in ((analyst, "SELECT"), (editor, "MODIFY"), (viewer, "BROWSE")):
        check(f"{mode}: deleting needs MANAGE (403 for {label})", who.call("DELETE", url(B)).status_code == 403)
    r1, r2 = manager.call("DELETE", url(B)), manager.call("DELETE", url(B))
    check(f"{mode}: deleting twice answers 404 the second time", (r1.status_code, r2.status_code) == (200, 404), f"{r1.status_code} {r2.status_code}")
    check(f"{mode}: a deleted profile takes its runs and metrics with it", pstore.list_runs(B, 5) == [] and owner.get(url(B)).json()["exists"] is False)
    runs_e = len(pstore.list_runs(E, 500))
    renamed = f"{CAT}.{SCHEMA}.events_v2"
    r = owner.call("PUT", "/api/catalog/rename", json={"fqn": E, "name": "events_v2"})
    check(f"{mode}: renaming the table works", r.status_code == 200, r.text[:150])
    check(f"{mode}: a renamed table keeps its profile and its runs under the new name", pstore.get_config(renamed) is not None and pstore.get_config(E) is None and len(pstore.list_runs(renamed, 500)) == runs_e)
    check(f"{mode}: ... and its metrics are still readable", metrics_of(owner, renamed)["amount"]["num_nulls"] == 200)
    owner.call("PUT", "/api/catalog/rename", json={"fqn": renamed, "name": "events"})
    r = owner.call("DELETE", f"/api/catalog/tables/{CAT}/{SCHEMA}/drift_t")
    check(f"{mode}: dropping the table works", r.status_code == 200, f"{r.status_code} {r.text[:150]}")
    check(f"{mode}: a dropped table takes its profile, runs, metrics and drift with it", pstore.get_config(D) is None and pstore.list_runs(D, 5) == [] and pstore.history(D, None, 5) == [])
    catalog_store.forget(f"{CAT}.{SCHEMA}")
    check(f"{mode}: dropping the schema takes the profiles of every table in it", all(pstore.get_config(t) is None for t in (E, P, V)) and pstore.list_runs(P, 5) == [])


window_checks()
drift_math_checks()
build("grants")
table_state("grants")
build("open")
table_state("open")

print()
if failures:
    print(f"{len(failures)} check(s) failed:")
    for f in failures:
        print("  - " + f)
    sys.exit(1)
print("all checks passed")
