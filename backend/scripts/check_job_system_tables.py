#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check of `system.lakeflow.jobs` and `system.lakeflow.job_tasks` and of the no-op save of a job, with real users, through the real app.
Exits non-zero on a failure.

    cd backend && uv run python scripts/check_job_system_tables.py

Runs in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled. What it pins (Databricks: admin/system-tables/jobs):

  shape        Databricks' columns in its order with their types (and the one extra column of job_tasks); SHOW, DESCRIBE and information_schema list both for catalog readers
  create       a new job is one jobs row and one job_tasks row per task, change_time = create_time, delete_time NULL, the creator and the Run as identity by name and by id
  no-op save   an unchanged PUT /api/jobs/{id}, an unchanged /api/2.1/jobs/reset and an unchanged dashboard-style store update add no row, keep change_time and updated_at, write
               no job.update audit row and leave next_run_at alone (an overdue fire stays due); moving a task on the canvas is saved but is no history row
  changes      one changed task is exactly one jobs row and one job_tasks row (the other tasks emit nothing), also through reset and update; a new trigger, a new owner and a new Run as
               are one jobs row and no task row; a removed task is a row with delete_time
  delete       a deleted job is a jobs row with delete_time and a row with delete_time for each task it still had; the same through the Jobs API
  backfill     jobs that predate the history get one first version at their last update, and starting again adds nothing
  retention    rows older than 365 days go except the newest row of each job and task, a repeat removes nothing
  who          catalog.read to read; a job's rows need CAN_VIEW on it (its tasks CAN_MANAGE); the rows of a deleted job are for administrators and its owner; an API token needs scope
  read-only    INSERT, UPDATE, DELETE, MERGE, TRUNCATE, CREATE, ALTER, DROP, COMMENT, a view and a schema over them are refused; the tables are on duckdb only; the names of the other schema
"""
import atexit
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-lakeflow-")
WATCH = tempfile.mkdtemp(prefix="lh-lakeflow-watch-")  # a folder a file arrival trigger may watch: outside the workspace's own storage
atexit.register(shutil.rmtree, HOME, True)
atexit.register(shutil.rmtree, WATCH, True)
for _name in [k for k in os.environ if k.startswith("LAKEHOUSE_")]:
    os.environ.pop(_name)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import passwords, rbac_admin, store  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.stores import jobs as jobs_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
failures: list[str] = []
passed = 0

JOBS_COLUMNS = [("account_id", "VARCHAR"), ("workspace_id", "VARCHAR"), ("job_id", "VARCHAR"), ("name", "VARCHAR"), ("description", "VARCHAR"), ("creator_id", "VARCHAR"),
                ("tags", "MAP(VARCHAR, VARCHAR)"), ("change_time", "TIMESTAMP"), ("delete_time", "TIMESTAMP"), ("run_as", "VARCHAR"),
                ("trigger", "STRUCT(type VARCHAR, cron_expression VARCHAR, timezone VARCHAR, path VARCHAR, min_interval_seconds BIGINT, wait_seconds BIGINT, paused BOOLEAN)"),
                ("trigger_type", "VARCHAR"),
                ("triggers", "STRUCT(type VARCHAR, cron_expression VARCHAR, timezone VARCHAR, path VARCHAR, min_interval_seconds BIGINT, wait_seconds BIGINT, paused BOOLEAN)[]"),
                ("run_as_user_name", "VARCHAR"), ("creator_user_name", "VARCHAR"), ("paused", "BOOLEAN"), ("timeout_seconds", "BIGINT"),
                ("health_rules", "STRUCT(metric VARCHAR, op VARCHAR, value BIGINT)[]"), ("deployment", "STRUCT(kind VARCHAR, metadata_file_path VARCHAR)"),
                ("create_time", "TIMESTAMP")]
TASKS_COLUMNS = [("account_id", "VARCHAR"), ("workspace_id", "VARCHAR"), ("job_id", "VARCHAR"), ("task_key", "VARCHAR"), ("depends_on_keys", "VARCHAR[]"),
                 ("change_time", "TIMESTAMP"), ("delete_time", "TIMESTAMP"), ("timeout_seconds", "BIGINT"), ("health_rules", "STRUCT(metric VARCHAR, op VARCHAR, value BIGINT)[]"),
                 ("task_type", "VARCHAR")]
JT, TT = "system.lakeflow.jobs", "system.lakeflow.job_tasks"


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
    else:
        failures.append(name)
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail[:600]}]" if detail and not ok else ""))


def say(r: Any) -> str:
    try:
        body = r.json()
        return str(body.get("detail", r.text)) if isinstance(body, dict) else r.text[:300]
    except Exception:  # noqa: BLE001 - a body that is not JSON is reported as it is
        return r.text[:300]


class Person:
    def __init__(self, username: str, role: str | None, owner: dict[str, Any] | None = None, role_id: str | None = None) -> None:
        if owner is None:
            rid = role_id or next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
            self.principal = settings_store.create_principal("user", username, username, [rid], [])
            store.set_hash(self.principal["id"], passwords.hash_password(PASSWORD))
        else:
            self.principal = owner
            store.set_hash(owner["id"], passwords.hash_password(PASSWORD))
        self.name = username
        self.client = TestClient(app, raise_server_exceptions=False)
        r = self.client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
        assert r.status_code == 200, r.text

    def call(self, method: str, path: str, **kw: Any) -> Any:
        return self.client.request(method, path, headers={**ORIGIN, **kw.pop("headers", {})}, follow_redirects=False, **kw)

    def sql(self, statement: str, engine: str | None = None) -> Any:
        return self.call("POST", "/api/sql/execute", json={"statement": statement, **({"engine": engine} if engine else {}), "row_limit": 100000})

    def rows(self, statement: str) -> list[list[Any]]:
        r = self.sql(statement)
        assert r.status_code == 200, f"{statement}: {r.status_code} {say(r)}"
        return r.json()["rows"]

    def one(self, statement: str) -> Any:
        return self.rows(statement)[0][0]

    def token(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {settings_store.create_token(self.principal['id'], creator=self.principal, comment='lakeflow check', lifetime_days=1, allow_admin=True, all_permissions=True)[1]}"}


def task(key: str, statement: str = "select 1", after: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    return {"task_key": key, "type": "sql", "depends_on": after or [], "config": {"statement": statement, "engine": "duckdb"}, **extra}


def stored(table: str, job_id: int) -> list[sqlite3.Row]:
    with sqlite3.connect(jobs_store.DB_PATH) as c:
        c.row_factory = sqlite3.Row
        return c.execute(f"select * from {table} where job_id=? order by id", (job_id,)).fetchall()


def main() -> int:
    limits.save({"enabled": False})
    owner_row = settings_store.owner()
    owner = Person(owner_row["username"], None, owner_row)
    admin = Person("adam@example.com", "Admin")
    ann = Person("ann@example.com", "Editor")
    bob = Person("bob@example.com", "Editor")
    cy = Person("cy@example.com", "Analyst")
    viewer = Person("vic@example.com", "Viewer")
    sql_only_role = rbac_admin.create_role(owner_row, "SQL without catalog", "Runs SQL, reads no catalog", ["sql.execute", "warehouses.use"])
    settings_store.update_token_policy({"allow_admin_scopes": True})
    sql_only = Person("sonja@example.com", None, role_id=sql_only_role["id"])
    anonymous = TestClient(app, raise_server_exceptions=False)
    api_ann, api_admin = ann.token(), admin.token()

    def nj(jid: int) -> int:
        return owner.one(f"select count(*) from {JT} where job_id = '{jid}'")

    def nt(jid: int) -> int:
        return owner.one(f"select count(*) from {TT} where job_id = '{jid}'")

    def newest(jid: int) -> list[Any]:
        return owner.rows(f"select change_time, delete_time, name, trigger_type, creator_user_name, run_as_user_name from {JT} where job_id = '{jid}' order by change_time desc, delete_time desc nulls last limit 1")[0]

    def audit_updates() -> int:
        return owner.one("select count(*) from system.access.audit where request_params['audit_action'] = 'job.update'")

    # ------------------------------------------------------------------------------------------------------------------------------------- shape
    for table, expected in (("jobs", JOBS_COLUMNS), ("job_tasks", TASKS_COLUMNS)):
        got = [tuple(r) for r in owner.rows("select column_name, data_type from information_schema.columns where table_catalog = 'system' and table_schema = 'lakeflow' "
                                            f"and table_name = '{table}' order by ordinal_position")]
        check(f"shape: system.lakeflow.{table} has Databricks' columns in order with their types", got == expected, str(got))
    check("shape: SHOW SCHEMAS, SHOW TABLES and information_schema list the two tables beside the access tables",
          ["lakeflow"] in owner.rows("show schemas in system") and sorted(r[1] for r in owner.rows("show tables in system.lakeflow")) == ["job_tasks", "jobs"]
          and ["system"] in owner.rows("show catalogs")
          and owner.rows("select table_name from information_schema.tables where table_catalog = 'system' order by 1")
          == [["audit"], ["column_lineage"], ["job_tasks"], ["jobs"], ["table_lineage"]], str(owner.rows("show tables in system.lakeflow")))
    check("shape: a table is only in its own schema", all("does not exist here" in say(owner.sql(s)) for s in ("select * from system.access.jobs", "select * from system.lakeflow.audit")))
    check("shape: an empty table is a table, not an error", owner.one(f"select count(*) from {JT}") == 0 and owner.one(f"select count(*) from {TT}") == 0)

    # ------------------------------------------------------------------------------------------------------------------------------------- create
    body = {"name": "nightly", "description": "d", "tags": {"team": "data"}, "tasks": [task("a"), task("b", "select 2", ["a"]), task("c", "select 3", ["b"])]}
    made = ann.call("POST", "/api/jobs", json=body)
    check("create: a job is saved", made.status_code == 200, say(made))
    jid = made.json()["id"]
    first = newest(jid)
    check("create: one jobs row and one job_tasks row per task", nj(jid) == 1 and nt(jid) == 3)
    check("create: change_time is the creation time, delete_time is NULL, the creator and Run as are named",
          first[0] is not None and first[1] is None and first[2] == "nightly" and first[3] is None and first[4] == ann.name and first[5] == ann.name, str(first))
    row = owner.rows(f"select creator_id, run_as, tags['team'], description, paused, timeout_seconds, health_rules, deployment, create_time = change_time, triggers from {JT} where job_id = '{jid}'")[0]
    check("create: ids are principal ids, the tags a map, paused NULL without a trigger, health_rules and deployment NULL, no trigger in triggers",
          row[0] == ann.principal["id"] and row[1] == ann.principal["id"] and row[2] == "data" and row[3] == "d" and row[4] is None and row[5] == 0 and row[6] is None and row[7] is None
          and row[8] is True and row[9] == [], str(row))
    deps = {r[0]: (r[1], r[2]) for r in owner.rows(f"select task_key, depends_on_keys, task_type from {TT} where job_id = '{jid}'")}
    check("create: depends_on_keys and the task type", deps == {"a": ([], "sql"), "b": (["a"], "sql"), "c": (["b"], "sql")}, str(deps))
    check("create: SQL joins the two tables the way the SCD2 query of the documentation does",
          owner.one(f"select count(*) from (select *, row_number() over (partition by workspace_id, job_id order by change_time desc) rn from {JT}) where rn = 1 and delete_time is null and job_id = '{jid}'") == 1)

    # ------------------------------------------------------------------------------------------------------------------------------------- no-op save
    stored_job = jobs_store.get_job(jid)
    updated_before, change_before, audits_before = stored_job["updated_at"], first[0], audit_updates()
    again = ann.call("PUT", f"/api/jobs/{jid}", json=body)
    check("no-op: an unchanged PUT answers with the job", again.status_code == 200 and again.json()["id"] == jid and again.json()["name"] == "nightly", say(again))
    check("no-op: it adds no jobs row and no job_tasks row and change_time stays", nj(jid) == 1 and nt(jid) == 3 and newest(jid)[0] == change_before)
    check("no-op: updated_at stays and no job.update audit row is written", jobs_store.get_job(jid)["updated_at"] == updated_before and audit_updates() == audits_before)
    with sqlite3.connect(jobs_store.DB_PATH) as c:
        c.execute("update jobs set notifications='{}' where id=?", (jid,))  # a job saved before notifications existed
    check("no-op: a save over a legacy empty notification record (a job from before notifications) is still unchanged",
          ann.call("PUT", f"/api/jobs/{jid}", json={**body, "tags": {"team": "data"}}).status_code == 200 and nj(jid) == 1 and jobs_store.get_job(jid)["updated_at"] == updated_before)
    check("no-op: the store itself skips a save of the same settings, whatever the scheduler state in it",
          jobs_store.update_job(jid, {**jobs_store.get_job(jid), "next_run_at": 12345, "trigger_state": {"seen": {}}})["updated_at"] == updated_before and jobs_store.get_job(jid)["next_run_at"] is None)

    scheduled = ann.call("POST", "/api/jobs", json={"name": "ticker", "tasks": [task("t")], "schedule": {"cron": "0 3 * * *", "timezone": "UTC", "paused": False}})
    sid = scheduled.json()["id"]
    jobs_store.set_next_run(sid, 1)  # a tick that is overdue
    stamp = jobs_store.get_job(sid)["updated_at"]
    ann.call("PUT", f"/api/jobs/{sid}", json={"name": "ticker", "tasks": [task("t")], "schedule": {"cron": "0 3 * * *", "timezone": "UTC", "paused": False}})
    check("no-op: an unchanged save of a scheduled job does not move an overdue next_run_at", jobs_store.get_job(sid)["next_run_at"] == 1 and jobs_store.get_job(sid)["updated_at"] == stamp)
    trigger_row = owner.rows(f"select trigger_type, trigger.cron_expression, trigger.timezone, paused, len(triggers), triggers[0]['type'] from {JT} where job_id = '{sid}'")
    check("create: a schedule is a CRON trigger with its details and paused false", trigger_row == [["CRON", "0 3 * * *", "UTC", False, 1, "CRON"]], str(trigger_row))

    moved = [dict(task("a"), position={"x": 10, "y": 20}), task("b", "select 2", ["a"]), task("c", "select 3", ["b"])]
    check("canvas: moving a task is saved", ann.call("PUT", f"/api/jobs/{jid}", json={**body, "tasks": moved}).status_code == 200
          and jobs_store.get_job(jid)["tasks"][0].get("position") == {"x": 10.0, "y": 20.0})
    check("canvas: but it is no change of the job or of the task", nj(jid) == 1 and nt(jid) == 3 and newest(jid)[0] == change_before)
    body = {**body, "tasks": moved}

    # ------------------------------------------------------------------------------------------------------------------------------------- one changed task
    changed = [moved[0], task("b", "select 22", ["a"]), moved[2]]
    audits_before = audit_updates()
    r = ann.call("PUT", f"/api/jobs/{jid}", json={**body, "tasks": changed})
    check("change: a changed task is saved and audited once", r.status_code == 200 and audit_updates() == audits_before + 1, say(r))
    check("change: it is exactly one more jobs row and one more job_tasks row", nj(jid) == 2 and nt(jid) == 4, f"{nj(jid)} {nt(jid)}")
    rows = owner.rows(f"select task_key, change_time from {TT} where job_id = '{jid}' order by change_time, task_key")
    check("change: the new task row is the changed task, the other two keep their time", [r[0] for r in rows[:3]] == ["a", "b", "c"] and rows[3][0] == "b" and rows[3][1] > rows[0][1], str(rows))
    check("change: change_time of the job moved", newest(jid)[0] > change_before)
    body = {**body, "tasks": changed}
    after_change = newest(jid)[0]
    check("change: saving it again is a no-op again", ann.call("PUT", f"/api/jobs/{jid}", json=body).status_code == 200 and nj(jid) == 2 and nt(jid) == 4 and newest(jid)[0] == after_change)

    # trigger, run as, owner: jobs rows only
    watch = {"path": WATCH, "min_interval_seconds": 60, "wait_seconds": 0}
    r = ann.call("PUT", f"/api/jobs/{jid}", json={**body, "file_arrival": watch})
    check("change: a file arrival trigger is one jobs row and no task row", r.status_code == 200 and nj(jid) == 3 and nt(jid) == 4, say(r))
    check("change: it reads as FILE_ARRIVAL with its path", owner.rows(f"select trigger_type, trigger.path, paused, triggers[0]['min_interval_seconds'] from {JT} where job_id = '{jid}' "
                                                                        "order by change_time desc limit 1") == [["FILE_ARRIVAL", WATCH, False, 60]])
    body = {**body, "file_arrival": watch}
    check("change: and saving that again adds nothing", ann.call("PUT", f"/api/jobs/{jid}", json=body).status_code == 200 and nj(jid) == 3)
    handed = admin.call("POST", f"/api/jobs/{jid}/owner", json={"username": bob.name})
    check("change: a new owner is one jobs row and no task row, with the new creator", handed.status_code == 200 and nj(jid) == 4 and nt(jid) == 4 and newest(jid)[4] == bob.name, say(handed))
    check("change: the same owner again adds nothing", admin.call("POST", f"/api/jobs/{jid}/owner", json={"username": bob.name}).status_code == 200 and nj(jid) == 4)
    cleared = admin.call("POST", f"/api/jobs/{jid}/run-as", json={"username": ann.name})
    check("change: a new Run as identity is one jobs row and no task row", cleared.status_code == 200 and nj(jid) == 5 and nt(jid) == 4 and newest(jid)[5] == ann.name, say(cleared))
    check("change: the same Run as again adds nothing", admin.call("POST", f"/api/jobs/{jid}/run-as", json={"username": ann.name}).status_code == 200 and nj(jid) == 5)
    done = admin.call("POST", f"/api/jobs/{jid}/run-as", json={"username": None})
    check("change: clearing it is one more jobs row", done.status_code == 200 and nj(jid) == 6 and nt(jid) == 4, say(done))

    # a removed task
    two = [moved[0], changed[1]]
    r = bob.call("PUT", f"/api/jobs/{jid}", json={**body, "tasks": two})
    check("change: removing a task is one jobs row and one job_tasks row", r.status_code == 200 and nj(jid) == 7 and nt(jid) == 5, say(r))
    gone = owner.rows(f"select task_key, delete_time is not null, change_time = delete_time from {TT} where job_id = '{jid}' and delete_time is not null")
    check("change: the row of the removed task has delete_time and the same change_time", gone == [["c", True, True]], str(gone))
    live = owner.rows(f"select task_key from (select *, row_number() over (partition by job_id, task_key order by change_time desc, delete_time desc nulls last) rn from {TT} "
                      f"where job_id = '{jid}') where rn = 1 and delete_time is null order by 1")
    check("change: the live tasks by the SCD2 query are the two left", live == [["a"], ["b"]], str(live))
    r = bob.call("PUT", f"/api/jobs/{jid}", json={**body, "tasks": [*two, task("c", "select 3", ["b"])]})
    check("change: a task that comes back is a new row with delete_time NULL", r.status_code == 200 and nj(jid) == 8 and nt(jid) == 6
          and owner.one(f"select count(*) from {TT} where job_id = '{jid}' and task_key = 'c' and delete_time is null") == 2)

    # ------------------------------------------------------------------------------------------------------------------------------------- delete
    before = (nj(jid), nt(jid))
    deleted = bob.call("DELETE", f"/api/jobs/{jid}")
    check("delete: the job is deleted", deleted.status_code == 200, say(deleted))
    check("delete: one jobs row with delete_time and one job_tasks row with delete_time for each live task", nj(jid) == before[0] + 1 and nt(jid) == before[1] + 3, f"{nj(jid)} {nt(jid)}")
    last = owner.rows(f"select delete_time is not null, change_time = delete_time, name, creator_user_name from {JT} where job_id = '{jid}' order by change_time desc, delete_time desc nulls last limit 1")
    check("delete: the deletion row keeps what the job was", last == [[True, True, "nightly", bob.name]], str(last))
    check("delete: the SCD2 query that filters delete_time after the newest row finds the job gone",
          owner.one(f"select count(*) from (select *, row_number() over (partition by job_id order by change_time desc, delete_time desc nulls last) rn from {JT} where job_id = '{jid}') "
                    "where rn = 1 and delete_time is null") == 0)

    # ------------------------------------------------------------------------------------------------------------------------------------- the Jobs API
    lt = lambda key, code, deps=(): {"task_key": key, "depends_on": [{"task_key": d} for d in deps], "lakehouse_task": {"type": "python", "config": {"code": code}}}  # noqa: E731
    settings = {"name": "api job", "max_concurrent_runs": 1, "tasks": [lt("x", "print(1)"), lt("y", "print(2)", ["x"])]}
    created = ann.client.post("/api/2.1/jobs/create", headers=api_ann, json=settings)
    check("api: create makes one jobs row and one row per task", created.status_code == 200 and (aid := created.json()["job_id"]) and nj(aid) == 1 and nt(aid) == 2, created.text[:200])
    got = ann.client.get("/api/2.1/jobs/get", headers=api_ann, params={"job_id": aid}).json()["settings"]
    stamp = newest(aid)[0]
    audits_before = audit_updates()
    r = ann.client.post("/api/2.1/jobs/reset", headers=api_ann, json={"job_id": aid, "new_settings": got})
    check("api: an unchanged reset adds no row, keeps change_time and writes no audit row", r.status_code == 200 and nj(aid) == 1 and nt(aid) == 2 and newest(aid)[0] == stamp
          and audit_updates() == audits_before, r.text[:200])
    r = ann.client.post("/api/2.1/jobs/update", headers=api_ann, json={"job_id": aid, "new_settings": {"max_concurrent_runs": 1, "tasks": [got["tasks"][0]]}})
    check("api: an unchanged update (a task replaced by itself) adds no row", r.status_code == 200 and nj(aid) == 1 and nt(aid) == 2 and audit_updates() == audits_before, r.text[:200])
    changed_tasks = [got["tasks"][0], {**got["tasks"][1], "lakehouse_task": {"type": "python", "config": {"code": "print(3)"}}}]
    r = ann.client.post("/api/2.1/jobs/reset", headers=api_ann, json={"job_id": aid, "new_settings": {**got, "tasks": changed_tasks}})
    check("api: a reset that changes one task is one jobs row and one job_tasks row", r.status_code == 200 and nj(aid) == 2 and nt(aid) == 3 and audit_updates() == audits_before + 1, r.text[:200])
    check("api: the task row is the changed task", owner.rows(f"select task_key from {TT} where job_id = '{aid}' order by change_time desc limit 1") == [["y"]])
    r = ann.client.post("/api/2.1/jobs/update", headers=api_ann, json={"job_id": aid, "new_settings": {"tasks": [lt("z", "print(4)", ["y"])]}})
    check("api: an update that adds a task is one jobs row and one job_tasks row", r.status_code == 200 and nj(aid) == 3 and nt(aid) == 4, r.text[:200])
    r = ann.client.post("/api/2.1/jobs/update", headers=api_ann, json={"job_id": aid, "fields_to_remove": ["tasks/z"]})
    check("api: removing it is one jobs row and a deletion row for the task", r.status_code == 200 and nj(aid) == 4 and nt(aid) == 5
          and owner.one(f"select count(*) from {TT} where job_id = '{aid}' and task_key = 'z' and delete_time is not null") == 1, r.text[:200])
    r = ann.client.post("/api/2.1/jobs/delete", headers=api_ann, json={"job_id": aid})
    check("api: delete is a jobs row with delete_time and a row with delete_time for each task left", r.status_code == 200 and nj(aid) == 5 and nt(aid) == 7
          and owner.one(f"select count(*) from {JT} where job_id = '{aid}' and delete_time is not null") == 1, r.text[:200])

    # ------------------------------------------------------------------------------------------------------------------------------------- backfill
    legacy = ann.call("POST", "/api/jobs", json={"name": "legacy", "tasks": [task("p"), task("q", "select 2", ["p"])]}).json()["id"]
    with sqlite3.connect(jobs_store.DB_PATH) as c:
        c.execute("delete from job_versions where job_id=?", (legacy,))
        c.execute("delete from job_task_versions where job_id=?", (legacy,))
        c.execute("update jobs set updated_at = 1700000000000 where id=?", (legacy,))
    check("backfill: with the history gone the job has no row", nj(legacy) == 0 and nt(legacy) == 0)
    jobs_store._ready = False  # noqa: SLF001 - a process start: the migrations run again
    jobs_store.get_job(legacy)
    check("backfill: the first start after the change gives it one first version at its last update",
          nj(legacy) == 1 and nt(legacy) == 2 and owner.one(f"select epoch_ms(change_time) from {JT} where job_id = '{legacy}'") == 1700000000000)
    jobs_store._ready = False  # noqa: SLF001
    jobs_store.get_job(legacy)
    check("backfill: another start adds nothing", nj(legacy) == 1 and nt(legacy) == 2)
    check("backfill: the one-time jobs behind submitted runs are never in the history",
          (hid := jobs_store.create_job({**jobs_store.get_job(legacy), "name": "one time", "hidden": True})["id"]) and owner.one(f"select count(*) from {JT} where job_id = '{hid}'") == 0)

    # ------------------------------------------------------------------------------------------------------------------------------------- retention
    old, cutoff = int((time.time() - 400 * 86400) * 1000), int((time.time() - 365 * 86400) * 1000)
    full = (nj(jid), nt(jid))
    with sqlite3.connect(jobs_store.DB_PATH) as c:
        c.execute("update job_versions set change_time=? where job_id=? and id in (select min(id) from job_versions where job_id=?)", (old, jid, jid))
        c.execute("update job_task_versions set change_time=? where job_id=? and id in (select min(id) from job_task_versions where job_id=?)", (old, jid, jid))
    check("retention: a row older than 365 days is not in the table", (nj(jid), nt(jid)) == (full[0] - 1, full[1] - 1), f"{full} -> {nj(jid)} {nt(jid)}")
    removed = jobs_store.purge_old_versions(cutoff)
    check("retention: the purge removes those rows only and a repeat removes nothing", removed == 2 and jobs_store.purge_old_versions(cutoff) == 0, str(removed))
    with sqlite3.connect(jobs_store.DB_PATH) as c:
        c.execute("update job_versions set change_time=? where job_id=?", (old, jid))
        c.execute("update job_task_versions set change_time=? where job_id=?", (old, jid))
    check("retention: the newest row of the job and of each task stays in the table however old",
          nj(jid) == 1 and owner.one(f"select delete_time is not null from {JT} where job_id = '{jid}'") is True and nt(jid) == 3)
    jobs_store.purge_old_versions(cutoff)
    check("retention: the purge keeps them too", len(stored("job_versions", jid)) == 1 and len(stored("job_task_versions", jid)) == 3)

    # ------------------------------------------------------------------------------------------------------------------------------------- who
    shared = ann.call("POST", "/api/jobs", json={"name": "shared", "tasks": [task("only")]}).json()["id"]
    for who in (bob, cy):
        check(f"who: {who.name.split('@')[0]} sees nothing of a private job", who.one(f"select count(*) from {JT} where job_id = '{shared}'") == 0 and who.one(f"select count(*) from {TT} where job_id = '{shared}'") == 0)
    check("who: the owner, an administrator and the workspace owner see its rows", ann.one(f"select count(*) from {JT} where job_id = '{shared}'") == 1 and admin.one(f"select count(*) from {TT} where job_id = '{shared}'") == 1
          and owner.one(f"select count(*) from {JT} where job_id = '{shared}'") == 1)
    ann.call("PUT", f"/api/ml-permissions/job/{shared}", json={"entries": [{"principal_kind": "user", "principal_id": cy.principal["id"], "level": "CAN_VIEW"}]})
    check("who: CAN_VIEW shows the jobs row and not the tasks (the page shows tasks to CAN_MANAGE only)",
          cy.one(f"select count(*) from {JT} where job_id = '{shared}'") == 1 and cy.one(f"select count(*) from {TT} where job_id = '{shared}'") == 0)
    ann.call("PUT", f"/api/ml-permissions/job/{shared}", json={"entries": [{"principal_kind": "user", "principal_id": cy.principal["id"], "level": "CAN_MANAGE"}]})
    check("who: CAN_MANAGE shows the tasks too", cy.one(f"select count(*) from {TT} where job_id = '{shared}'") == 1)
    ann.call("DELETE", f"/api/jobs/{shared}")
    check("who: the rows of a deleted job are for its owner and administrators, not for someone who had CAN_MANAGE",
          ann.one(f"select count(*) from {JT} where job_id = '{shared}'") == 2 and admin.one(f"select count(*) from {TT} where job_id = '{shared}'") == 2
          and cy.one(f"select count(*) from {JT} where job_id = '{shared}'") == 0 and bob.one(f"select count(*) from {TT} where job_id = '{shared}'") == 0)
    refused = sql_only.sql(f"select * from {JT}")
    check("who: a person who runs SQL but holds no catalog.read is refused with the permission named", refused.status_code == 403 and "catalog.read" in say(refused) and sql_only.sql(f"select * from {TT}").status_code == 403)
    check("who: a Viewer cannot run SQL and anonymous is not signed in", viewer.sql(f"select * from {JT}").status_code == 403 and anonymous.post("/api/sql/execute", headers=ORIGIN, json={"statement": f"select * from {JT}"}).status_code in (401, 403))
    check("who: the tables are absent from the catalog for a person who may read none of them",
          sql_only.sql("select table_name from information_schema.tables where table_catalog = 'system'").json()["rows"] == [])
    check("who: a catalog reader sees the schema, the tables and their columns", sorted(r[1] for r in cy.rows("show tables in system.lakeflow")) == ["job_tasks", "jobs"]
          and len(cy.rows("select * from information_schema.columns where table_catalog = 'system' and table_schema = 'lakeflow'")) == len(JOBS_COLUMNS) + len(TASKS_COLUMNS))
    mine = ann.call("POST", "/api/jobs", json={"name": "token job", "tasks": [task("only")]}).json()["id"]

    def token_sql(scopes: list[str]) -> Any:
        made = ann.call("POST", "/api/settings/tokens", json={"comment": "check", "lifetime_days": 1, "scopes": scopes})
        assert made.status_code == 201, say(made)
        return TestClient(app, raise_server_exceptions=False).post("/api/sql/execute", headers={"Authorization": f"Bearer {made.json()['token']}"},
                                                                   json={"statement": f"select job_id from {JT} where job_id = '{mine}'"})

    wide, narrow = token_sql(["sql.read", "catalog.read", "jobs.read"]), token_sql(["sql.read", "catalog.read"])
    check("who: an API token sees the job only with the scope that gives object access to jobs (jobs.read), as the owner would",
          wide.status_code == 200 and wide.json()["rows"] == [[str(mine)]] and narrow.status_code == 200 and narrow.json()["rows"] == [], f"{wide.text[:150]} {narrow.text[:150]}")

    # ------------------------------------------------------------------------------------------------------------------------------------- read-only
    writes = [f"insert into {JT} (job_id) values ('1')", f"update {JT} set name = 'x'", f"delete from {TT}", f"drop table {JT}", f"truncate table {TT}", f"alter table {JT} add column x int",
              f"create table {JT}2 as select 1", f"comment on table {JT} is 'x'", f"merge into {TT} t using (select 1) s on true when matched then delete", f"create view mine as select * from {JT}",
              "create table system.lakeflow.mine (x int)", "create schema system.lakeflow", "drop schema system.lakeflow cascade"]
    for person in (owner, admin, cy):
        bad = [(s, r.status_code, say(r)[:100]) for s in writes if (r := person.sql(s)).status_code not in (400, 403)]
        check(f"read-only: {person.name.split('@')[0]} cannot change them ({len(writes)} statements)", not bad, str(bad[:3]))
    check("read-only: the messages say it is a system table", all("system table" in say(owner.sql(s)) for s in (f"delete from {JT}", f"drop table {TT}", "create schema system.lakeflow")))
    check("read-only: nothing changed", nj(legacy) == 1 and owner.rows("select table_name from information_schema.tables where table_name in ('mine', 'jobs2') and table_catalog <> 'system'") == [])
    check("read-only: CREATE TABLE ... AS SELECT from it is a read", owner.sql(f"create table copied_jobs as select * from {JT}").status_code == 200 and owner.one("select count(*) from copied_jobs") > 0)
    mixed = owner.rows(f"select (select count(*) from {JT}), (select count(*) from {TT}), (select count(*) from system.access.table_lineage) >= 0")
    check("read-only: a statement can read both schemas at once", mixed[0][0] > 0 and mixed[0][1] > 0 and mixed[0][2] is True)
    other = owner.sql(f"select * from {JT}", engine="postgres")
    check("read-only: another engine answers that they are on duckdb only", other.status_code in (400, 422, 403) and "duckdb" in say(other).lower(), say(other))
    check("read-only: a string that spells the name is no reference", cy.one("select 'system.lakeflow.jobs'") == "system.lakeflow.jobs")

    print(f"\n{passed} passed, {len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
