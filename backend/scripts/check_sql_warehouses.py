#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for SQL warehouse access, queueing and the query history status, with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_sql_warehouses.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME. Checks, against the Databricks "SQL warehouse ACLs" table:

  creating     only a person with the warehouses.manage permission creates a warehouse (no warehouse exists yet to hold a level)
  levels       CAN_USE starts and runs but cannot stop, edit, delete or change permissions; CAN_MONITOR also starts; CAN_MANAGE (without the workspace
               permission) stops, edits, shares and deletes; CAN_VIEW sees the warehouse and cannot start or run; nobody on a restricted list sees it
  my_level     the list and the detail answer the caller's strongest level, so the pages show only the buttons that work
  idempotent   starting a running warehouse and stopping a stopped one change nothing and answer 200
  auto start   a statement on a stopped warehouse of every type starts it (Classic too)
  queue        a statement that finds every slot taken waits and starts when one frees up; a full queue and a wait past the limit are refused; a
               statement that waited and was refused leaves no slot or queue entry behind
  params       :name markers bind outside strings, comments and variant paths (`payload:id`, `parse_json(x):a`, `x::int`); values are escaped; missing and bad values are refused
  history      a statement stopped with Cancel is recorded as CANCELED, not FAILED, and a failing one as FAILED
"""
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-sqlwh-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.routers.sql import ParamValue, bind_params  # noqa: E402
from app.stores import compute, settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    token = settings_store.create_token(p["id"], creator=p, comment="warehouse check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
    return p, {"Authorization": f"Bearer {token}"}


def main() -> int:
    client = TestClient(app)
    settings_store.update_token_policy({"allow_admin_scopes": True})
    owner = settings_store.owner()
    owner_h = {"Authorization": "Bearer " + settings_store.create_token(owner["id"], creator=owner, comment="owner", lifetime_days=1, all_permissions=True, allow_admin=True)[1]}
    admin, admin_h = person("wh-admin@example.com", "Admin")
    editor, editor_h = person("wh-editor@example.com", "Editor")  # warehouses.use but not warehouses.manage
    analyst, analyst_h = person("wh-analyst@example.com", "Analyst")
    viewer, viewer_h = person("wh-viewer@example.com", "Viewer")
    stranger, stranger_h = person("wh-stranger@example.com", "Editor")

    # ---- creating
    body = {"name": "Reports", "engine": "duckdb", "type": "Serverless", "size": "Small", "auto_stop_minutes": 0}
    check("creating: an Editor without warehouses.manage cannot create", client.post("/api/warehouses", headers=editor_h, json=body).status_code == 403)
    made = client.post("/api/warehouses", headers=admin_h, json=body)
    check("creating: an administrator creates one", made.status_code == 201, made.text[:120])
    wid = made.json()["id"]
    url = f"/api/warehouses/{wid}"

    def grant(entries: list[tuple[dict, str]]) -> None:
        r = client.put(url + "/permissions", headers=admin_h, json={"entries": [{"principal_kind": "user", "principal_id": p["id"], "level": lv} for p, lv in entries]})
        assert r.status_code == 200, r.text

    # ---- levels
    grant([(editor, "CAN_MANAGE"), (analyst, "CAN_MONITOR"), (viewer, "CAN_VIEW")])
    stopped = client.post(url + "/stop", headers=editor_h)
    check("levels: CAN_MANAGE without the workspace permission stops the warehouse", stopped.status_code == 200 and stopped.json()["state"] == "Stopped", stopped.text[:120])
    check("levels: ... and stopping a stopped warehouse again is a 200 that changes nothing", client.post(url + "/stop", headers=editor_h).status_code == 200)
    check("levels: CAN_MONITOR starts it", client.post(url + "/start", headers=analyst_h).status_code == 200)
    again = client.post(url + "/start", headers=editor_h)
    check("levels: starting what is starting or running is a 200 that changes nothing", again.status_code == 200 and again.json()["state"] in ("Starting", "Running"), again.text[:120])
    for _ in range(50):
        if client.get(url, headers=admin_h).json()["state"] == "Running":
            break
        time.sleep(0.2)
    check("levels: CAN_MONITOR cannot stop", client.post(url + "/stop", headers=analyst_h).status_code == 403)
    check("levels: CAN_MONITOR cannot edit", client.patch(url, headers=analyst_h, json={"size": "Large"}).status_code == 403)
    check("levels: CAN_MONITOR cannot change permissions", client.put(url + "/permissions", headers=analyst_h, json={"entries": []}).status_code == 403)
    check("levels: CAN_MONITOR cannot delete", client.delete(url, headers=analyst_h).status_code == 403)
    check("levels: CAN_VIEW cannot start", client.post(url + "/start", headers=viewer_h).status_code in (403, 409))
    check("levels: CAN_VIEW cannot run a statement", client.post(url + "/execute", headers=viewer_h, json={"statement": "select 1"}).status_code == 403)
    check("levels: nobody on a restricted list sees it (list)", wid not in [w["id"] for w in client.get("/api/warehouses", headers=stranger_h).json()])
    check("levels: ... by id it answers 404 and start, stop, edit and delete cannot probe it",
          [client.get(url, headers=stranger_h).status_code, client.post(url + "/start", headers=stranger_h).status_code, client.post(url + "/stop", headers=stranger_h).status_code,
           client.patch(url, headers=stranger_h, json={"size": "Large"}).status_code, client.delete(url, headers=stranger_h).status_code] == [404, 404, 404, 404, 404])
    edited = client.patch(url, headers=editor_h, json={"size": "Medium"})
    check("levels: CAN_MANAGE edits", edited.status_code == 200 and edited.json()["size"] == "Medium", edited.text[:120])
    grant([(editor, "CAN_MANAGE"), (analyst, "CAN_USE")])
    check("levels: CAN_USE runs a statement", client.post(url + "/execute", headers=analyst_h, json={"statement": "select 1 as a"}).status_code == 200)

    # ---- my_level
    levels = {n: {w["id"]: w["my_level"] for w in client.get("/api/warehouses", headers=h).json()}.get(wid) for n, h in (("admin", admin_h), ("editor", editor_h), ("analyst", analyst_h), ("stranger", stranger_h))}
    check("my_level: the list reports each caller's strongest level", levels == {"admin": "CAN_MANAGE", "editor": "CAN_MANAGE", "analyst": "CAN_USE", "stranger": None}, str(levels))
    check("my_level: the detail reports it too", client.get(url, headers=analyst_h).json()["my_level"] == "CAN_USE")

    # ---- auto start for every type
    for wtype in ("Serverless", "Pro", "Classic"):
        w = client.post("/api/warehouses", headers=admin_h, json={"name": f"auto-{wtype}", "engine": "duckdb", "type": wtype, "size": "X-Small", "auto_stop_minutes": 0}).json()
        client.post(f"/api/warehouses/{w['id']}/stop", headers=admin_h)
        ran = client.post(f"/api/warehouses/{w['id']}/execute", headers=admin_h, json={"statement": "select 7 as n"})
        check(f"auto start: a statement starts a stopped {wtype} warehouse", ran.status_code == 200 and ran.json()["rows"] == [[7]], ran.text[:120])

    # ---- queue (one slot per cluster so a single running statement fills the warehouse)
    compute.QUERIES_PER_CLUSTER = 1
    qw = client.post("/api/warehouses", headers=admin_h, json={"name": "tiny", "engine": "duckdb", "size": "2X-Small", "auto_stop_minutes": 0}).json()["id"]
    release = threading.Event()
    order: list[str] = []

    def hold() -> None:
        with compute.query_slot(qw, "select 'holder'", "wh-admin@example.com"):
            order.append("holder in")
            release.wait(10)
        order.append("holder out")

    def waiter() -> None:
        with compute.query_slot(qw, "select 'waiter'", "wh-admin@example.com"):
            order.append("waiter in")

    holder = threading.Thread(target=hold)
    holder.start()
    time.sleep(0.3)
    waiting = threading.Thread(target=waiter)
    waiting.start()
    time.sleep(0.5)
    snap = compute.get_warehouse(qw)
    check("queue: the second statement waits instead of failing", waiting.is_alive() and snap["queued_queries"] == 1 and snap["active_queries"] == 1, str(snap["queued_queries"]))
    release.set()
    holder.join(5)
    waiting.join(5)
    check("queue: it starts when the slot frees up", order == ["holder in", "holder out", "waiter in"] or order == ["holder in", "waiter in", "holder out"], str(order))
    after = compute.get_warehouse(qw)
    check("queue: nothing is left active or queued afterwards", after["active_queries"] == 0 and after["queued_queries"] == 0)

    old_limit, old_wait = compute.QUEUE_LIMIT, compute.QUEUE_WAIT_SECONDS
    release.clear()
    holder = threading.Thread(target=hold)
    holder.start()
    time.sleep(0.3)
    compute.QUEUE_LIMIT = 0
    try:
        with compute.query_slot(qw, "select 'overflow'", "x"):
            refused_full = False
    except compute.Invalid as e:
        refused_full = "queue is full" in str(e)
    check("queue: a full queue refuses with a clear message", refused_full)
    compute.QUEUE_LIMIT, compute.QUEUE_WAIT_SECONDS = old_limit, 1
    try:
        with compute.query_slot(qw, "select 'too late'", "x"):
            refused_late = False
    except compute.Invalid as e:
        refused_late = "waited" in str(e)
    check("queue: a statement that waits past the limit is refused", refused_late)
    check("queue: ... and leaves no queue entry behind", compute.get_warehouse(qw)["queued_queries"] == 0)
    compute.QUEUE_WAIT_SECONDS = old_wait
    release.set()
    holder.join(5)
    check("queue: the slot is free again", compute.get_warehouse(qw)["active_queries"] == 0)

    # ---- parameter markers
    text = {"v": ParamValue(type="text", value="it's")}
    check("params: a marker binds with its quote doubled", bind_params("select :v", text, "duckdb") == "select 'it''s'")
    check("params: a marker inside a string or a comment stays", bind_params("select ':v' -- :v", text, "duckdb") == "select ':v' -- :v")
    check("params: a variant path and a cast are not markers", bind_params("select parse_json(x):a, p:id, y[0]:b, 5::int, :v", text, "duckdb") == "select parse_json(x):a, p:id, y[0]:b, 5::int, 'it''s'")
    check("params: the same marker twice binds twice", bind_params(":v :v", text, "duckdb") == "'it''s' 'it''s'")
    for label, call in (("a missing value", lambda: bind_params("select :nope", {}, "duckdb")),
                        ("a bad number", lambda: bind_params("select :n", {"n": ParamValue(type="number", value="1; drop")}, "duckdb")),
                        ("a bad date", lambda: bind_params("select :d", {"d": ParamValue(type="date", value="2026-13-45x")}, "duckdb")),
                        ("an empty multi-select", lambda: bind_params("select :m", {"m": ParamValue(type="dropdown", multiple=True, values=[])}, "duckdb"))):
        try:
            call()
            refused = False
        except ValueError:
            refused = True
        check(f"params: {label} is refused", refused)

    # ---- history status
    result: dict[str, object] = {}

    def slow() -> None:
        r = client.post("/api/sql/execute", headers=owner_h, json={"statement": "select count(*) from range(3000000000) a(x), range(4) b(y)", "run_id": "wh-cancel-check-1"})
        result["status"] = r.status_code

    t = threading.Thread(target=slow)
    t.start()
    cancelled = False
    for _ in range(40):
        time.sleep(0.25)
        if client.post("/api/sql/cancel", headers=owner_h, json={"run_id": "wh-cancel-check-1"}).json()["cancelled"]:
            cancelled = True
            break
    t.join(20)
    check("history: Cancel stops the statement", cancelled and result.get("status") == 400, str(result))
    client.post("/api/sql/execute", headers=owner_h, json={"statement": "select * from table_that_does_not_exist_zz"})
    items = client.get("/api/history?limit=20", headers=owner_h).json()["items"]
    by_text = {i["statement"][:40]: i["status"] for i in items}
    check("history: a cancelled statement is CANCELED", any(s == "CANCELED" and "range(3000000000)" in i["statement"] for i in items for s in [i["status"]]), str(by_text))
    check("history: a failing statement is FAILED", any(i["status"] == "FAILED" and "table_that_does_not_exist_zz" in i["statement"] for i in items))
    by_status = client.get("/api/history?status=CANCELED", headers=owner_h).json()
    check("history: the CANCELED filter finds it", by_status["total"] >= 1 and all(i["status"] == "CANCELED" for i in by_status["items"]))

    # ---- delete (last: it removes the warehouse)
    check("levels: CAN_MANAGE deletes", client.delete(url, headers=editor_h).status_code == 200)
    check("levels: deleting twice is a 404", client.delete(url, headers=editor_h).status_code == 404)
    check("levels: a deleted warehouse is gone from every list", wid not in [w["id"] for w in client.get("/api/warehouses", headers=owner_h).json()])

    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
