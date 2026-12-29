#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check of `system.access.table_lineage` and `system.access.column_lineage` (lineage captured when statements run), with real users, through the real app.
Exits non-zero on a failure.

    cd backend && uv run python scripts/check_lineage_tables.py

Runs in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled. What it pins (Databricks: admin/system-tables/lineage):

  shape        Databricks' columns in its order with their types, for both tables; DESCRIBE, information_schema and SHOW list them for everyone who may read them
  capture      CREATE TABLE AS, INSERT ... SELECT, MERGE, CREATE VIEW, a table made from a view (direct_access false for the table under the view), INSERT ... VALUES (a write with no
               source), a hostile table name: table rows with the right types, creator and statement id (the id of the query history row), and column rows where the parse gives them
  delta        CREATE TABLE ... USING DELTA AS, INSERT ... SELECT and MERGE INTO on a Delta table from SQL, and the create, write and merge routes of /api/delta (no statement id, the caller
               as creator, one event each, nothing recorded for a refused write)
  entities     SQL editor (none), a notebook cell (NOTEBOOK, only for a notebook the caller may see), a job SQL task and a job notebook task (JOB with run id and job_info, the
               notebook in entity_metadata), ingestion (PIPELINE, write-only), a dbt run (the models of its results, from the manifest and the model code)
  who          administrators see every row; a person with SELECT on only the source, only the target, both, or neither (rows are seen through one end, the other end is masked, none
               is no row); a person without catalog.read, an API token without that scope and anonymous are refused; the audit table still needs audit.read; open mode and a revoke
  read-only    INSERT, UPDATE, DELETE, MERGE, TRUNCATE, CREATE, ALTER, DROP, COMMENT, GRANT and a view over them are refused for everyone, the rows do not change, CTAS from them is a read
  retention    events older than 365 days are not in the table before the purge, the purge removes them, a repeat removes nothing, newer ones stay, the row cap trims oldest first
  no text      no SQL text and no literal is in the store (the file is searched for a marker the statements held)
  never in the way  a capture that raises, one that cannot find the engine's catalog and one that is out of time leave the statement's result as it was
  idempotency  the same statement id captured twice stores one set of rows; a second run of the same SQL is a second event
"""
import atexit
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

HOME = tempfile.mkdtemp(prefix="lh-lineage-")
atexit.register(shutil.rmtree, HOME, True)
for _name in [k for k in os.environ if k.startswith("LAKEHOUSE_")]:
    os.environ.pop(_name)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access, passwords, rbac_admin, store  # noqa: E402
from app.engines import get_engine  # noqa: E402
from app.governance import context as governance_context  # noqa: E402
from app.governance import lineage_capture, system_tables  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import lineage_retention, limits  # noqa: E402
from app.stores import history  # noqa: E402
from app.stores import lineage_events as lineage_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402
from app.stores import workspace as workspace_store  # noqa: E402
from app.stores.lineage_events import ColumnEdge, Edge, Event, Ref  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
failures: list[str] = []
passed = 0
MARK = "LEAKMARK_8271"

TABLE_COLUMNS = ["account_id", "metastore_id", "workspace_id", "entity_type", "entity_id", "entity_run_id", "source_table_full_name", "source_table_catalog", "source_table_schema",
                 "source_table_name", "source_path", "source_type", "target_table_full_name", "target_table_catalog", "target_table_schema", "target_table_name", "target_path",
                 "target_type", "created_by", "event_time", "event_date", "record_id", "event_id", "statement_id", "entity_metadata", "direct_access"]
COLUMN_COLUMNS = ["account_id", "metastore_id", "workspace_id", "entity_type", "entity_id", "entity_run_id", "source_table_full_name", "source_table_catalog", "source_table_schema",
                  "source_table_name", "source_path", "source_type", "source_column_name", "target_table_full_name", "target_table_catalog", "target_table_schema", "target_table_name",
                  "target_path", "target_type", "target_column_name", "created_by", "event_time", "event_date", "record_id", "event_id", "statement_id", "entity_metadata", "direct_access"]
META = ("STRUCT(job_info STRUCT(job_id VARCHAR, job_run_id VARCHAR), dashboard_id VARCHAR, legacy_dashboard_id VARCHAR, notebook_id VARCHAR, sql_query_id VARCHAR, "
        "dlt_pipeline_info STRUCT(dlt_pipeline_id VARCHAR, dlt_update_id VARCHAR), genie_space_id VARCHAR, alert_id VARCHAR)")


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

    def sql(self, statement: str, engine: str | None = None, **extra: Any) -> Any:
        return self.call("POST", "/api/sql/execute", json={"statement": statement, **({"engine": engine} if engine else {}), "row_limit": 100000, **extra})

    def rows(self, statement: str) -> list[list[Any]]:
        r = self.sql(statement)
        assert r.status_code == 200, f"{statement}: {r.status_code} {say(r)}"
        return r.json()["rows"]

    def one(self, statement: str) -> Any:
        return self.rows(statement)[0][0]


class Bearer:
    def __init__(self, token: str) -> None:
        self.client = TestClient(app, raise_server_exceptions=False)
        self.token = token

    def sql(self, statement: str) -> Any:
        return self.client.post("/api/sql/execute", headers={"Authorization": f"Bearer {self.token}"}, json={"statement": statement})


def stored(table: str, where: str = "1 = 1", args: tuple = ()) -> list[sqlite3.Row]:
    with sqlite3.connect(lineage_store.DB_PATH) as c:
        c.row_factory = sqlite3.Row
        return c.execute(f"select * from {table} where {where}", args).fetchall()


def stored_count(table: str) -> int:
    return len(stored(table))


def main() -> int:
    limits.save({"enabled": False})
    owner_row = settings_store.owner()
    owner = Person(owner_row["username"], None, owner_row)
    admin = Person("adam@example.com", "Admin")
    ann = Person("ann@example.com", "Analyst")
    sam = Person("sam@example.com", "Analyst")
    tia = Person("tia@example.com", "Analyst")
    nina = Person("nina@example.com", "Analyst")
    viewer = Person("vic@example.com", "Viewer")
    sql_only_role = rbac_admin.create_role(owner_row, "SQL without catalog", "Runs SQL, reads no catalog", ["sql.execute", "warehouses.use"])
    sql_only = Person("sonja@example.com", None, role_id=sql_only_role["id"])
    anonymous = TestClient(app, raise_server_exceptions=False)
    cat = owner.one("select current_database()")
    inner = get_engine("duckdb").inner
    tl, cl = "system.access.table_lineage", "system.access.column_lineage"
    names = {"ann": ann.name, "sam": sam.name, "tia": tia.name, "nina": nina.name}

    def grant(fqn: str, who: str, *privileges: str) -> None:
        r = owner.call("POST", "/api/catalog/grants", json={"fqn": fqn, "principals": [names.get(who, who)], "privileges": list(privileges)})
        assert r.status_code == 200, say(r)

    # ------------------------------------------------------------------------------------------------------------------------------- the shape
    check("shape: table_lineage has Databricks' 26 columns in order", [r[0] for r in owner.rows(f"describe {tl}")] == TABLE_COLUMNS)
    check("shape: column_lineage has Databricks' 28 columns in order", [r[0] for r in owner.rows(f"describe table {cl}")] == COLUMN_COLUMNS)
    types = dict(owner.rows(f"select column_name, data_type from information_schema.columns where table_catalog = 'system' and table_name = 'table_lineage'"))
    check("shape: the types (strings, TIMESTAMP, DATE, BOOLEAN and the entity_metadata struct)", types["event_time"] == "TIMESTAMP" and types["event_date"] == "DATE" and types["direct_access"] == "BOOLEAN"
          and types["entity_metadata"] == META and all(t == "VARCHAR" for n, t in types.items() if n not in ("event_time", "event_date", "direct_access", "entity_metadata")), str(types))
    check("shape: the tables are empty before anything has been written", owner.rows(f"select * from {tl}") == [] and owner.rows(f"select * from {cl}") == [])

    # --------------------------------------------------------------------------------------------------------------------------------- capture
    check("capture: a schema and a plain CREATE TABLE are no lineage", owner.sql("create schema lin").status_code == 200 and owner.sql("create table lin.src (id int, a int, b int, name varchar)").status_code == 200
          and stored_count("table_lineage") == 0)
    values = owner.sql("insert into lin.src values (1, 10, 5, 'x'), (2, 20, 6, 'y')")
    check("capture: INSERT ... VALUES is a write with no source (source type NULL, target type TABLE)",
          owner.rows(f"select source_table_full_name, source_type, target_table_full_name, target_type, direct_access, statement_id from {tl}") == [
              [None, None, f"{cat}.lin.src", "TABLE", True, values.json()["statement_id"]]], str(owner.rows(f"select * from {tl}")))
    ctas = owner.sql(f"create table lin.ctas as select id, a + b as total, upper(name) as nm, '{MARK}' as marker from lin.src")
    check("capture: CREATE TABLE AS, the statement id is the id of its history row", ctas.status_code == 200 and history.get(ctas.json()["statement_id"]) is not None
          and owner.rows(f"select source_table_full_name, source_table_catalog, source_table_schema, source_table_name, source_type, target_table_full_name, target_type, created_by, statement_id, direct_access "
                         f"from {tl} where target_table_name = 'ctas'") == [
              [f"{cat}.lin.src", cat, "lin", "src", "TABLE", f"{cat}.lin.ctas", "TABLE", owner.name, ctas.json()["statement_id"], True]])
    columns = lambda who, target: sorted(map(tuple, who.rows(f"select source_column_name, target_column_name from {cl} where target_table_name = '{target}'")))  # noqa: E731
    check("capture: column lineage of an expression has every source column, a literal has none", columns(owner, "ctas") == [("a", "total"), ("b", "total"), ("id", "id"), ("name", "nm")], str(columns(owner, "ctas")))
    owner.sql("create table lin.ins (id int, total int)")
    ins = owner.sql("insert into lin.ins (id, total) select id, a * 2 from lin.src")
    check("capture: INSERT ... SELECT names the target's columns in order", ins.status_code == 200 and columns(owner, "ins") == [("a", "total"), ("id", "id")]
          and owner.rows(f"select source_table_name, target_table_name, statement_id from {tl} where target_table_name = 'ins'") == [["src", "ins", ins.json()["statement_id"]]])
    owner.sql("create table lin.tgt as select * from lin.src")
    check("capture: select * is expanded to the columns the engine has", columns(owner, "tgt") == [("a", "a"), ("b", "b"), ("id", "id"), ("name", "name")], str(columns(owner, "tgt")))
    merge = owner.sql("merge into lin.tgt t using (select id, a + b as ab from lin.src) s on t.id = s.id when matched then update set a = s.ab when not matched then insert (id, b) values (s.id, s.ab)")
    merged = sorted(map(tuple, owner.rows(f"select source_column_name, target_column_name from {cl} where statement_id = '{merge.json()['statement_id']}'")))
    check("capture: MERGE is a write from the USING query, with the columns each SET and INSERT takes", merge.status_code == 200 and merged == [("a", "a"), ("a", "b"), ("b", "a"), ("b", "b"), ("id", "id")]
          and owner.rows(f"select source_table_name, target_table_name from {tl} where statement_id = '{merge.json()['statement_id']}'") == [["src", "tgt"]], str(merged))
    view = owner.sql("create view lin.v as select id, upper(nm) as n from lin.ctas")
    check("capture: CREATE VIEW, the target is a VIEW", view.status_code == 200 and owner.rows(
        f"select source_table_name, source_type, target_table_name, target_type from {tl} where statement_id = '{view.json()['statement_id']}'") == [["ctas", "TABLE", "v", "VIEW"]]
          and columns(owner, "v") == [("id", "id"), ("nm", "n")])
    fromview = owner.sql("create table lin.fromview as select id, n from lin.v")
    both = sorted(map(tuple, owner.rows(f"select source_table_name, source_type, direct_access from {tl} where statement_id = '{fromview.json()['statement_id']}'")))
    check("capture: reading a view is direct, the table under it is a row with direct_access false", both == [("ctas", "TABLE", False), ("v", "VIEW", True)], str(both))
    check("capture: column lineage goes to the view's own columns", sorted(map(tuple, owner.rows(f"select source_table_name, source_column_name, target_column_name from {cl} where target_table_name = 'fromview'")))
          == [("v", "id", "id"), ("v", "n", "n")])
    hostile = 'a b\'c"; drop table lin.src; --'
    quoted = owner.sql(f"create table lin.\"{hostile.replace(chr(34), chr(34) * 2)}\" as select id from lin.src")
    check("capture: a hostile table name (it holds a dot, a quote and a semicolon) comes back as data", quoted.status_code == 200
          and owner.rows(f"select count(*) from {tl} where target_table_name = '{hostile.replace(chr(39), chr(39) * 2)}'") == [[1]] and owner.one("select count(*) from lin.src") == 2, say(quoted))
    check("capture: a read writes nothing, a temporary table, a CTE and a table function are no source or target",
          owner.sql("select * from lin.src").status_code == 200 and owner.sql("create temp table tmp_t as select id from lin.src").status_code == 200
          and owner.sql("create table lin.fromcte as with c as (select 1 as x) select x from c").status_code == 200
          and owner.rows(f"select source_table_name from {tl} where target_table_name = 'fromcte'") == [[None]] and owner.rows(f"select count(*) from {tl} where target_table_name = 'tmp_t'") == [[0]])
    again = owner.sql("create or replace table lin.ctas as select id, a + b as total, upper(name) as nm, 'x' as marker from lin.src")
    check("capture: the same SQL a second time is a second event with its own statement id", again.status_code == 200
          and owner.one(f"select count(distinct statement_id) from {tl} where target_table_name = 'ctas'") == 2 and owner.one(f"select count(distinct event_id) from {tl} where target_table_name = 'ctas'") == 2)
    check("capture: record_id is unique per row, every event_date is today", owner.rows(f"select count(*) = count(distinct record_id), min(event_date) = max(event_date), min(event_date) = current_date() from {tl}")
          == [[True, True, True]])
    check("capture: account and workspace ids are on every row, metastore_id is NULL", owner.rows(f"select count(distinct account_id), count(distinct workspace_id), count(metastore_id) from {tl}") == [[1, 1, 0]])
    check("capture: no entity for a statement from the SQL editor", owner.rows(f"select entity_type, entity_id, entity_run_id, entity_metadata.notebook_id from {tl} where target_table_name = 'ctas'")
          == [[None, None, None, None]] * 2)
    check("shape: typeof as a query sees it", owner.rows(f"select typeof(event_time), typeof(event_date), typeof(direct_access), typeof(statement_id) from {tl} limit 1") == [["timestamp", "date", "boolean", "string"]])

    # ------------------------------------------------------------------------------------------------------------------------------ Delta tables
    dsrc = owner.sql("create table lin.dsrc using delta as select id, a from lin.src")
    check("delta: CREATE TABLE ... USING DELTA AS reads its source and writes a TABLE", dsrc.status_code == 200 and owner.rows(
        f"select source_table_name, source_type, target_table_name, target_type, statement_id from {tl} where target_table_name = 'dsrc'") == [["src", "TABLE", "dsrc", "TABLE", dsrc.json()["statement_id"]]])
    owner.sql("create table lin.dtgt using delta as select id, a from lin.dsrc")
    dins = owner.sql("insert into lin.dtgt select id + 100, a from lin.dsrc")
    check("delta: INSERT ... SELECT into a Delta table", dins.status_code == 200 and owner.rows(
        f"select source_table_name, target_table_name from {tl} where statement_id = '{dins.json()['statement_id']}'") == [["dsrc", "dtgt"]]
          and sorted(map(tuple, owner.rows(f"select source_column_name, target_column_name from {cl} where statement_id = '{dins.json()['statement_id']}'"))) == [("a", "a"), ("id", "id")])
    dmerge = owner.sql("merge into lin.dtgt t using lin.dsrc s on t.id = s.id when matched then update set a = s.a when not matched then insert (id, a) values (s.id, s.a)")
    check("delta: MERGE INTO a Delta table", dmerge.status_code == 200 and owner.rows(
        f"select source_table_name, target_table_name from {tl} where statement_id = '{dmerge.json()['statement_id']}'") == [["dsrc", "dtgt"]])
    rest = owner.call("POST", "/api/delta/tables", json={"schema_name": "lin", "name": "drest", "query": "select id, a from lin.dsrc"})
    check("delta: the create route is a write from its query, by the person who called it, with no statement id", rest.status_code == 201 and owner.rows(
        f"select source_table_name, target_table_name, target_type, created_by, statement_id from {tl} where target_table_name = 'drest'") == [["dsrc", "drest", "TABLE", owner.name, None]], say(rest))
    wrote = owner.call("POST", f"/api/delta/table/{cat}/lin/drest/write", json={"query": "select id + 1 as id, a from lin.dsrc", "mode": "append"})
    merged_rest = owner.call("POST", f"/api/delta/table/{cat}/lin/drest/merge", json={"source_query": "select id, a from lin.dsrc", "predicate": "t.id = s.id", "when_matched": {"action": "update_all"}})
    check("delta: the write and merge routes add one event each, with the columns they take by name", wrote.status_code == 200 and merged_rest.status_code == 200
          and owner.one(f"select count(*) from {tl} where target_table_name = 'drest'") == 3 and sorted(set(columns(owner, "drest"))) == [("a", "a"), ("id", "id")], say(merged_rest))
    again_rest = owner.call("POST", f"/api/delta/table/{cat}/lin/drest/write", json={"query": "select id + 1 as id, a from lin.dsrc", "mode": "append"})
    check("delta: a second write is a second event (no statement id to deduplicate on)", again_rest.status_code == 200 and owner.one(f"select count(*) from {tl} where target_table_name = 'drest'") == 4)
    refused = ann.call("POST", f"/api/delta/table/{cat}/lin/drest/write", json={"query": "select id, a from lin.dsrc", "mode": "append"})
    check("delta: a write that is refused is no lineage", refused.status_code == 403 and owner.one(f"select count(*) from {tl} where target_table_name = 'drest'") == 4, say(refused))

    # -------------------------------------------------------------------------------------------------------------------------------- entities
    nb = workspace_store.create(workspace_store.home_for(owner.name), "lineage nb", "notebook", owner=owner.name)
    private_nb = workspace_store.create(workspace_store.home_for(admin.name), "private nb", "notebook", owner=admin.name)
    cell = owner.sql("create table lin.from_cell as select id from lin.src", notebook_id=nb["id"])
    check("entities: a notebook cell is a NOTEBOOK entity with the notebook in entity_metadata", cell.status_code == 200 and owner.rows(
        f"select entity_type, entity_id, entity_run_id, entity_metadata.notebook_id, entity_metadata.job_info.job_id from {tl} where target_table_name = 'from_cell'") == [["NOTEBOOK", nb["id"], None, nb["id"], None]])
    check("entities: a notebook the caller cannot see, and a name that is no notebook, are no entity", ann.sql("select 1", notebook_id=private_nb["id"]).status_code == 200
          and owner.sql("create table lin.from_ghost as select id from lin.src", notebook_id="nosuchnotebook").status_code == 200
          and owner.one(f"select count(entity_type) from {tl} where target_table_name = 'from_ghost'") == 0)

    def job_run(tasks: list[dict[str, Any]]) -> dict[str, Any]:
        made = owner.call("POST", "/api/jobs", json={"name": f"lineage job {time.time_ns()}", "tasks": tasks})
        assert made.status_code == 200, say(made)
        started = owner.call("POST", f"/api/jobs/{made.json()['id']}/run")
        assert started.status_code == 200, say(started)
        for _ in range(240):
            run = owner.call("GET", f"/api/jobs/runs/{started.json()['id']}").json()
            if run["status"] not in ("pending", "running"):
                return {"job_id": made.json()["id"], "run": run}
            time.sleep(0.5)
        return {"job_id": made.json()["id"], "run": {"status": "timeout"}}

    sql_job = job_run([{"task_key": "t", "type": "sql", "config": {"statement": "create table lin.from_job as select id, a from lin.src", "engine": "duckdb"}}])
    row = owner.rows(f"select entity_type, entity_id, entity_run_id, entity_metadata.job_info.job_id, entity_metadata.job_info.job_run_id, statement_id, created_by from {tl} where target_table_name = 'from_job'")
    check("entities: a job SQL task is a JOB entity with its run, job_info, no statement id (it is not a warehouse query)", sql_job["run"]["status"] == "success"
          and row == [["JOB", str(sql_job["job_id"]), str(sql_job["run"]["id"]), str(sql_job["job_id"]), str(sql_job["run"]["id"]), None, owner.name]], f"{sql_job['run'].get('status')} {row}")
    nb_cells = workspace_store.create(workspace_store.home_for(owner.name), "lineage job nb", "notebook", owner=owner.name,
                                      content={"cells": [{"id": "c1", "language": "sql", "source": "create table lin.from_nbjob as select id, name from lin.src"}]})
    nb_job = job_run([{"task_key": "n", "type": "notebook", "config": {"notebook_id": nb_cells["id"]}}])
    row = owner.rows(f"select entity_type, entity_id, entity_metadata.notebook_id, entity_metadata.job_info.job_id from {tl} where target_table_name = 'from_nbjob'")
    check("entities: a job's notebook task is a JOB entity that names the notebook, and column lineage is recorded", nb_job["run"]["status"] == "success"
          and row == [["JOB", str(nb_job["job_id"]), nb_cells["id"], str(nb_job["job_id"])]] and columns(owner, "from_nbjob") == [("id", "id"), ("name", "name")], f"{nb_job['run'].get('status')} {row}")

    up = owner.call("POST", "/api/ingestion/uploads", files=[("files", ("lin.csv", b"id,name\n1,x\n2,y\n", "text/csv"))]).json()
    made = owner.call("POST", f"/api/ingestion/uploads/{up['token']}/pipeline", json={"name": "lineage upload", "format": up["format"], "options": up["options"], "columns": up["columns"],
                                                                                  "target": {"engine": "duckdb", "schema_name": "lin", "table": "ingested", "mode": "create"}})
    pipeline = made.json().get("pipeline", {}).get("id")
    run = {}
    for _ in range(240):
        pipe = owner.call("GET", f"/api/ingestion/pipelines/{pipeline}").json() if pipeline else {}
        run = (pipe.get("runs") or [{}])[0]
        if run.get("status") not in (None, "running", "queued"):
            break
        time.sleep(0.5)
    ingested = owner.rows(f"select entity_type, entity_id, entity_run_id, entity_metadata.dlt_pipeline_info.dlt_pipeline_id, source_type, target_type, created_by, statement_id from {tl} where target_table_name = 'ingested'")
    check("entities: an ingestion run is a PIPELINE entity and a write with no source table", made.status_code == 201 and run.get("status") == "success"
          and ingested == [["PIPELINE", str(pipeline), str(run["id"]), str(pipeline), None, "TABLE", owner.name, None]], f"{made.status_code} {run.get('status')} {ingested}")
    check("entities: ingestion has no column lineage (no source)", owner.one(f"select count(*) from {cl} where target_table_name = 'ingested'") == 0)

    owner.sql("create table lin.dbt_model as select id, a from lin.src")
    graph = SimpleNamespace(
        nodes={"model.p.dbt_model": {"id": "model.p.dbt_model", "type": "model", "fqn": f"{cat}.lin.dbt_model", "materialized": "table"},
               "model.p.opaque": {"id": "model.p.opaque", "type": "model", "fqn": f"{cat}.lin.dbt_model", "materialized": "view"},
               "model.p.eph": {"id": "model.p.eph", "type": "model", "fqn": f"{cat}.lin.eph", "materialized": "ephemeral"},
               "source.p.src": {"id": "source.p.src", "type": "source", "fqn": f"{cat}.lin.src", "materialized": None}},
        edges=[{"source": "source.p.src", "target": "model.p.opaque"}],
        compiled_code=lambda uid: f"select id, a from {cat}.lin.src" if uid == "model.p.dbt_model" else None)
    with mock.patch("app.dbtmeta.load_graph", return_value=graph), mock.patch("app.lineagegraph.render_dbt", return_value=None):
        lineage_capture.record_dbt([{"unique_id": "model.p.dbt_model", "status": "success"}, {"unique_id": "model.p.opaque", "status": "success"}, {"unique_id": "model.p.eph", "status": "success"},
                                    {"unique_id": "model.p.dbt_model", "status": "error"}, {"unique_id": "test.p.t", "status": "success"}], owner.name, inner)
    dbt_rows = owner.rows(f"select source_table_name, target_table_name, entity_type, created_by from {tl} where target_table_name = 'dbt_model' and statement_id is null")
    dbt_columns = sorted(set(map(tuple, owner.rows(f"select source_column_name, target_column_name from {cl} where target_table_name = 'dbt_model' and statement_id is null"))))
    check("entities: a dbt run records its successful models (code and manifest dependencies), not failures, ephemeral models or tests", dbt_rows == [["src", "dbt_model", None, owner.name]] * 2
          and dbt_columns == [("a", "a"), ("id", "id")], f"{dbt_rows} {dbt_columns}")

    # ---------------------------------------------------------------------------------------------------------------------------------- who
    for person in (owner, admin):
        n = person.one(f"select count(*) from {tl}")
        check(f"who: {person.name.split('@')[0]} sees every row, none masked", n == stored_count("table_lineage") and person.one(f"select count(*) from {cl}") == stored_count("column_lineage")
              and person.one(f"select count(*) from {tl} where source_table_full_name is null and source_type is not null") == 0)
    everything = owner.one(f"select count(*) from {tl}")
    check("who: nobody has a grant yet: Analysts read the tables and see no row", all(p.rows(f"select * from {tl}") == [] and p.rows(f"select * from {cl}") == [] for p in (ann, sam, tia, nina)))
    for person in (ann, sam, tia):
        grant(cat, person.name, "USE CATALOG")
        grant(f"{cat}.lin", person.name, "USE SCHEMA")
    grant(f"{cat}.lin.src", "ann", "SELECT")
    grant(f"{cat}.lin.ctas", "ann", "SELECT")
    grant(f"{cat}.lin.src", "sam", "SELECT")
    grant(f"{cat}.lin.ctas", "tia", "SELECT")
    pair = "select source_table_name, source_type, target_table_name, target_type from {t} where {w} order by 1, 3"

    def seen(person: Person, where: str) -> list[list[Any]]:
        return person.rows(pair.format(t=tl, w=where))

    check("who: ann (SELECT on source and target) sees the row whole", seen(ann, "target_table_name = 'ctas' and statement_id is not null and direct_access") == [["src", "TABLE", "ctas", "TABLE"]] * 2, str(seen(ann, "true")))
    check("who: sam (SELECT on the source only) sees the row with the target masked, its type kept",
          sorted(map(tuple, sam.rows(f"select source_table_name, source_type, target_table_name, target_type, target_table_full_name, target_table_catalog, target_table_schema, target_path "
                                    f"from {tl} where source_table_name = 'src' and target_type = 'TABLE' and target_table_name is null"))) and all(
              r[2] is None and r[4] is None and r[5] is None and r[6] is None and r[7] is None for r in sam.rows(
                  f"select source_table_name, source_type, target_table_name, target_type, target_table_full_name, target_table_catalog, target_table_schema, target_path from {tl} "
                  f"where source_table_name = 'src'")), str(sam.rows(f"select * from {tl}"))[:300])
    sam_pairs = {tuple(r) for r in sam.rows(f"select source_table_name, target_table_name from {tl}")}
    check("who: sam sees exactly the rows that read src or write src, and nothing else", sam_pairs <= {("src", None), (None, "src")}
          and sam.one(f"select count(*) from {tl}") == owner.one(f"select count(*) from {tl} where source_table_name = 'src' or target_table_name = 'src'") > 0, str(sam_pairs))
    tia_rows = tia.rows(f"select source_table_name, source_type, target_table_name, target_type from {tl} order by 1, 3")
    check("who: tia (SELECT on the target only) sees the rows into ctas with the source masked, its type kept, and the rows out of ctas with the target masked",
          ["src", "TABLE", "ctas", "TABLE"] not in tia_rows and [None, "TABLE", "ctas", "TABLE"] in tia_rows and ["ctas", "TABLE", None, "VIEW"] in tia_rows and ["ctas", "TABLE", None, "TABLE"] in tia_rows, str(tia_rows))
    check("who: nina (no grant) sees nothing in either table", nina.rows(f"select * from {tl}") == [] and nina.rows(f"select * from {cl}") == [] and nina.one(f"select count(*) from {tl}") == 0)
    check("who: a table whose name holds a dot is never shown to a person who is not an administrator (it cannot be told from a three part name), its row shows as masked",
          all("drop table" not in str(v) for p in (ann, sam, tia) for row in p.rows(f"select * from {tl}") for v in row)
          and any("drop table" in str(v) for row in owner.rows(f"select * from {tl}") for v in row))
    check("who: a person sees fewer rows than the administrator, never more", all(p.one(f"select count(*) from {tl}") < everything for p in (ann, sam, tia)) and ann.one(f"select count(*) from {tl}") > 0)
    col_sam = sam.rows(f"select source_table_name, source_column_name, target_table_name, target_column_name from {cl} where source_table_name = 'src'")
    check("who: column lineage follows the same rule: sam sees source columns and no target name, column or table",
          len(col_sam) > 0 and all(r[0] == "src" and r[1] is not None and r[2] is None and r[3] is None for r in col_sam) and {r[1] for r in col_sam} >= {"id", "a", "b", "name"}, str(col_sam)[:300])
    col_tia = tia.rows(f"select source_table_name, source_column_name, target_table_name, target_column_name from {cl} where target_table_name = 'ctas'")
    check("who: tia sees the target columns of ctas and not the source's names", set(map(tuple, col_tia)) == {(None, None, "ctas", "id"), (None, None, "ctas", "nm"), (None, None, "ctas", "total")}, str(col_tia))
    check("who: ann sees column rows of ctas whole", sorted(map(tuple, ann.rows(f"select source_column_name, target_column_name from {cl} where target_table_name = 'ctas' and source_table_name = 'src'")))[:1]
          == [("a", "total")])
    check("who: the audit table is still refused to them (audit.read), the lineage tables are not", all(p.sql("select * from system.access.audit limit 1").status_code == 403 for p in (ann, sam, tia, nina))
          and all("audit.read" in say(p.sql("select * from system.access.audit limit 1")) for p in (ann, nina)))
    check("who: a person who runs SQL but holds no catalog.read is refused with the permission named", sql_only.sql(f"select * from {tl}").status_code == 403 and "catalog.read" in say(sql_only.sql(f"select * from {tl}"))
          and "catalog.read" in say(sql_only.sql(f"select * from {cl}")))
    check("who: a Viewer cannot run SQL and anonymous is not signed in", viewer.sql(f"select * from {tl}").status_code == 403
          and anonymous.post("/api/sql/execute", headers=ORIGIN, json={"statement": f"select * from {tl}"}).status_code in (401, 403))
    check("who: joins, subqueries and CTEs read it the same way, one snapshot per statement", sam.rows(f"select (select count(*) from {tl}), (select count(*) from {tl} a join {tl} b using (record_id))")[0][0]
          == sam.rows(f"select (select count(*) from {tl}), (select count(*) from {tl} a join {tl} b using (record_id))")[0][1]
          and sam.rows(f"with t as (select * from {tl}) select count(*) from t") == sam.rows(f"select count(*) from {tl}"))
    check("who: a hidden table's name never appears for sam in any column", all(r is None or "ctas" not in str(r) for row in sam.rows(f"select * from {tl}") for r in row))

    def token(client: Person, scopes: list[str]) -> Bearer:
        r = client.call("POST", "/api/settings/tokens", json={"comment": "check", "lifetime_days": 1, "scopes": scopes})
        assert r.status_code == 201, say(r)
        return Bearer(r.json()["token"])

    wide, narrow = token(ann, ["sql.read", "catalog.read"]), token(ann, ["sql.read"])
    check("who: an API token with the catalog.read scope sees what its owner sees, one with only sql.read has no object access and so sees no row",
          wide.sql(f"select * from {tl}").status_code == 200 and len(wide.sql(f"select * from {tl}").json()["rows"]) == ann.one(f"select count(*) from {tl}") > 0
          and narrow.sql(f"select * from {tl}").status_code == 200 and narrow.sql(f"select * from {tl}").json()["rows"] == [])
    check("who: the lineage tables are listed for a catalog reader and the audit table is not", ann.rows("select table_name from information_schema.tables where table_catalog = 'system' order by 1") == [["column_lineage"], ["job_tasks"], ["jobs"], ["table_lineage"]]
          and owner.rows("select table_name from information_schema.tables where table_catalog = 'system' order by 1") == [["audit"], ["column_lineage"], ["job_tasks"], ["jobs"], ["table_lineage"]]
          and ["system"] in ann.rows("show catalogs") and sorted(r[1] for r in ann.rows("show tables in system.access")) == ["column_lineage", "table_lineage"]
          and len(ann.rows("select * from information_schema.columns where table_catalog = 'system' and table_schema = 'access'")) == len(TABLE_COLUMNS) + len(COLUMN_COLUMNS)
          and sorted(wide.sql("select table_name from information_schema.tables where table_catalog = 'system'").json()["rows"]) == [["column_lineage"], ["job_tasks"], ["jobs"], ["table_lineage"]])
    tree = [c["name"] for c in ann.call("GET", "/api/catalog/tree").json()["catalogs"]]
    check("who: the catalog browser shows system to a catalog reader, the lineage table page opens, the audit table page does not", "system" in tree
          and ann.call("GET", "/api/catalog/table/system/access/table_lineage").status_code == 200 and ann.call("GET", "/api/catalog/table/system/access/audit").status_code in (403, 404)
          and [c["name"] for c in ann.call("GET", "/api/catalog/table/system/access/table_lineage").json()["columns"]] == TABLE_COLUMNS)
    check("who: nobody can be granted anything on them", owner.call("POST", "/api/catalog/grants", json={"fqn": tl, "principals": [ann.name], "privileges": ["SELECT"]}).status_code in (400, 403, 404, 422)
          and owner.sql(f"grant select on table {tl} to `{ann.name}`").status_code in (400, 403, 404))
    data_access.set_mode("open")
    check("who: open mode: nina sees the rows of tables nothing restricts, not the rows of tables with a grant", nina.one(f"select count(*) from {tl}") > 0
          and nina.one(f"select count(*) from {tl} where source_table_name = 'src' or target_table_name = 'src' or source_table_name = 'ctas' or target_table_name = 'ctas'") == 0)
    data_access.set_mode("grants")
    revoked = owner.call("POST", "/api/catalog/grants/revoke", json={"fqn": f"{cat}.lin.src", "grants": [{"principal": sam.name, "privilege": "SELECT"}]})
    check("who: a revoke is a change the next statement shows", revoked.status_code == 200 and sam.rows(f"select * from {tl}") == [])

    # ------------------------------------------------------------------------------------------------------------------------------ read-only
    before = (owner.one(f"select count(*) from {tl}"), owner.one(f"select count(*) from {cl}"), stored_count("table_lineage"), stored_count("column_lineage"))
    writes = []
    for t in (tl, cl):
        writes += [f"insert into {t} select * from {t}", f"update {t} set created_by = 'x'", f"delete from {t}", f"delete from {t} where 1 = 0", f"drop table {t}", f"drop table if exists {t}",
                   f"alter table {t} add column x int", f"alter table {t} rename to y", f"truncate table {t}", f"create or replace table {t} as select 1 as x", f"comment on table {t} is 'x'",
                   f"merge into {t} t using (select 1) s on true when matched then delete", f"create view mine as select * from {t}", f"create index i on {t} (event_time)"]
    writes += ["create table system.access.mine (x int)", "create schema system.access", "drop schema system.access cascade"]
    for person in (owner, admin, ann):
        bad = [(s, r.status_code, say(r)[:100]) for s in writes if (r := person.sql(s)).status_code not in (400, 403)]
        check(f"read-only: {person.name.split('@')[0]} cannot change them ({len(writes)} statements)", not bad, str(bad[:3]))
    check("read-only: the messages say it is a system table, or that a view over it cannot be made", all("system table" in say(owner.sql(s)) for s in (f"delete from {tl}", f"drop table {cl}"))
          and "view over system.access.table_lineage cannot be created" in say(owner.sql(f"create view mine as select * from {tl}")))
    check("read-only: no row changed, no table appeared", (owner.one(f"select count(*) from {tl}"), owner.one(f"select count(*) from {cl}"), stored_count("table_lineage"), stored_count("column_lineage")) == before
          and owner.rows("select count(*) from information_schema.tables where table_name in ('mine', 'y') and table_catalog <> 'system'") == [[0]])
    copied_from = owner.one(f"select count(*) from {tl}")
    check("read-only: CTAS from them is a read and makes an ordinary table (and is lineage itself: a write with no source table)",
          owner.sql(f"create table lin.copy_of_lineage as select record_id, target_table_name from {tl}").status_code == 200 and owner.one("select count(*) from lin.copy_of_lineage") == copied_from
          and owner.rows(f"select source_type, target_type from {tl} where target_table_name = 'copy_of_lineage'") == [[None, "TABLE"]])
    for engine in ("postgres", "spark", "chdb", "uc"):
        r = owner.sql(f"select * from {tl}", engine)
        check(f"read-only: {engine} answers that it is on duckdb only", r.status_code == 400 and "duckdb" in say(r), say(r))
    check("read-only: a table that does not exist says so for a catalog reader, and is a permission error for a person who reads none",
          "does not exist here" in say(ann.sql("select * from system.access.nothing")) and sql_only.sql("select * from system.access.nothing").status_code == 403)
    check("read-only: a string that spells the name is no reference", ann.one("select 'system.access.table_lineage'") == "system.access.table_lineage")

    # ----------------------------------------------------------------------------------------------------------------------------- retention
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for days in (400, 366, 364, 1):
        lineage_store.record(Event(created_by="retention@example.com", when=now - timedelta(days=days), statement_id=None, edges=[Edge(Ref(cat, "lin", f"old_src_{days}"), Ref(cat, "lin", f"old_tgt_{days}"))],
                                   columns=[ColumnEdge(Ref(cat, "lin", f"old_src_{days}"), "c", Ref(cat, "lin", f"old_tgt_{days}"), "c")]))
    seen_days = lambda t: sorted(int(r[0]) for r in owner.rows(f"select substr(target_table_name, 9) from {t} where created_by = 'retention@example.com'"))  # noqa: E731
    check("retention: rows older than 365 days are not in either table before any purge", seen_days(tl) == [1, 364] and seen_days(cl) == [1, 364], f"{seen_days(tl)} {seen_days(cl)}")
    check("retention: they are still in the store until the purge", len(stored("table_lineage", "created_by = 'retention@example.com'")) == 4)
    total_before = stored_count("table_lineage"), stored_count("column_lineage")
    removed = lineage_retention.run()
    check("retention: the purge removes the two expired events of each table", removed == {"table_lineage": 2, "column_lineage": 2}, str(removed))
    check("retention: newer ones stay, nothing else is touched", seen_days(tl) == [1, 364] and stored_count("table_lineage") == total_before[0] - 2 and stored_count("column_lineage") == total_before[1] - 2)
    check("retention: a repeated purge removes nothing more", lineage_retention.run() == {"table_lineage": 0, "column_lineage": 0} and stored_count("table_lineage") == total_before[0] - 2)
    check("retention: the purge is one audit row (counts, no names), the repeat none",
          owner.one("select count(*) from system.access.audit where request_params['audit_action'] = 'lineage.purge'") == 1
          and "old_" not in json.dumps(owner.rows("select request_params from system.access.audit where request_params['audit_action'] = 'lineage.purge'")))
    count = stored_count("table_lineage")
    saved_cap = dict(lineage_store.MAX_ROWS)
    lineage_store.MAX_ROWS["table_lineage"] = count - 3
    oldest = [r["record_id"] for r in stored("table_lineage", "1 = 1 order by event_time, rowid limit 3")]
    trimmed = lineage_retention.run()
    check("retention: a table over its row cap loses its oldest rows", trimmed["table_lineage"] == 3 and stored_count("table_lineage") == count - 3
          and not stored("table_lineage", f"record_id in ({','.join('?' * len(oldest))})", tuple(oldest)), str(trimmed))
    check("retention: a second trim at the cap removes nothing", lineage_retention.run()["table_lineage"] == 0)
    lineage_store.MAX_ROWS.update(saved_cap)
    total_rows, saved_rows = owner.one(f"select count(*) from {tl}"), system_tables.MAX_ROWS
    system_tables.MAX_ROWS = total_rows - 1
    capped = owner.sql(f"select * from {tl}")
    check("cap: more rows than a statement may read is an error that names the table and asks for an event_date filter, never a cut table",
          capped.status_code == 400 and "event_date" in say(capped) and "table_lineage" in say(capped) and not capped.json().get("rows"), say(capped))
    check("cap: a filter on event_date narrows what is read, so the same table answers", owner.rows(f"select count(*) from {tl} where event_date >= current_date() + INTERVAL 1 DAY") == [[0]])
    system_tables.MAX_ROWS = saved_rows

    # --------------------------------------------------------------------------------------------------------------------------------- no text
    in_history = owner.one(f"select count(*) from {tl}") > 0 and any(MARK in (h["statement"] or "") for h in history.search(text=None, status=None, engine=None, source=None, user=None, statement_id=None,
                                                                                                              min_duration_ms=None, max_duration_ms=None, since=None, limit=500, offset=0)[0])
    blob = Path(lineage_store.DB_PATH).read_bytes()
    text = " ".join(str(v) for t in ("table_lineage", "column_lineage") for row in stored(t) for v in tuple(row)).lower()
    check("no text: the marker the statements held is in the history and nowhere in the lineage store", in_history and MARK.encode() not in blob and MARK.lower() not in text)
    check("no text: no keyword of the statements is a value, only names, ids and times", all(w not in text for w in ("select ", " from ", "create table", "insert into", "merge into")))

    # ------------------------------------------------------------------------------------------------------------- never in the way, idempotency
    owner_ident = governance_context.identity_of(owner_row)
    sid = "11111111-2222-3333-4444-555555555555"
    stmt = "create or replace table lin.idem as select id, a from lin.src"
    check("idempotent: the statement runs", owner.sql(stmt).status_code == 200)
    lineage_capture.after_statement(stmt, inner, owner_ident, sid)
    first = (len(stored("table_lineage", "statement_id = ?", (sid,))), len(stored("column_lineage", "statement_id = ?", (sid,))))
    lineage_capture.after_statement(stmt, inner, owner_ident, sid)
    lineage_capture.after_statement(stmt, inner, owner_ident, sid)
    second = (len(stored("table_lineage", "statement_id = ?", (sid,))), len(stored("column_lineage", "statement_id = ?", (sid,))))
    check("idempotent: the same statement id captured three times stores one set of rows (1 table row, 2 column rows)", first == (1, 2) and second == first, f"{first} {second}")
    lineage_capture.after_statement(stmt, inner, owner_ident, sid + "-2")
    check("idempotent: another statement id is another event", len(stored("table_lineage", "statement_id = ?", (sid + "-2",))) == 1)
    check("idempotent: the system table shows each event once", owner.one(f"select count(*) from {tl} where statement_id = '{sid}'") == 1)

    broken_before = lineage_capture.failures
    before_rows = stored_count("table_lineage")
    with mock.patch.object(lineage_store, "record", side_effect=RuntimeError("the store is gone")):
        r = owner.sql("create table lin.survives as select id from lin.src")
    check("never in the way: a capture whose store fails leaves the statement's result as it was, and the failure is counted", r.status_code == 200 and owner.one("select count(*) from lin.survives") == 2
          and lineage_capture.failures == broken_before + 1 and stored_count("table_lineage") == before_rows, say(r))
    with mock.patch.object(lineage_capture._Catalog, "look_up", side_effect=RuntimeError("no catalog")):
        r = owner.sql("create table lin.survives2 as select id from lin.src")
    check("never in the way: a capture that cannot read the engine's catalog does the same", r.status_code == 200 and lineage_capture.failures == broken_before + 2 and owner.one("select count(*) from lin.survives2") == 2)
    with mock.patch.object(lineage_capture.log, "warning") as warned:
        r = owner.sql("create table lin.survives3 as select id from lin.src")
        with mock.patch.object(lineage_store, "record", side_effect=sqlite3.OperationalError("database is locked")):
            r2 = owner.sql("create table lin.survives4 as select id from lin.src")
    check("never in the way: the failure is logged with the statement id, not silent", r.status_code == 200 and r2.status_code == 200 and any("lineage capture failed" in str(c.args[0]) and r2.json()["statement_id"] in c.args
                                                                                                                                            for c in warned.call_args_list))
    saved_budget = lineage_capture.BUDGET_S
    lineage_capture.BUDGET_S = -1.0
    with mock.patch.object(lineage_capture.log, "warning") as warned:
        r = owner.sql("create table lin.survives5 as select id from lin.src")
    lineage_capture.BUDGET_S = saved_budget
    check("never in the way: a capture out of time stops, says so, and the statement is unaffected", r.status_code == 200 and owner.one("select count(*) from lin.survives5") == 2
          and owner.one(f"select count(*) from {tl} where target_table_name = 'survives5'") == 0 and any("ran out of time" in str(c.args[0]) for c in warned.call_args_list))
    started = time.perf_counter()
    lineage_capture.after_statement("create or replace table lin.timed as select id, a, b, name from lin.src", inner, owner_ident, "timing")
    check("never in the way: a capture of an ordinary statement takes well under its budget", time.perf_counter() - started < lineage_capture.BUDGET_S)
    failed_so_far = lineage_capture.failures
    check("never in the way: a statement too long to read and one the parser cannot read are no rows and no error",
          owner.sql("select 1").status_code == 200 and lineage_capture.after_statement("create table x as select " + "1," * 100_000 + "1", inner, owner_ident) is None
          and lineage_capture.after_statement("create table (((", inner, owner_ident) is None and lineage_capture.failures == failed_so_far)

    print(f"\n{passed} checks passed, {len(failures)} failed")
    for name in failures:
        print("  FAILED:", name)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
