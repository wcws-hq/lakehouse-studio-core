#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check of the Delta table features against Databricks behaviour. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_catalog_delta.py

Real app in-process (FastAPI TestClient), throwaway LAKEHOUSE_HOME, LAKEHOUSE_AUTH=enabled. Covers: change feed with text columns (string_view sort crash), table_changes with
timestamps, TIMESTAMP AS OF expressions, MERGE column validation, RESTORE size metrics and a view refresh after a schema change (RESTORE, ADD COLUMNS), and that a grant
holder (MODIFY, SELECT) may run OPTIMIZE, VACUUM, RESTORE and DESCRIBE HISTORY from SQL while a SELECT-only user may not, each call twice, and NOT NULL as a real schema flag:
SET NOT NULL and DROP NOT NULL (API and SQL) check the rows, make one new version without touching a data file, keep the partitions, properties, constraints and field metadata,
refuse a column that holds a null with the count only, lose a race to a concurrent writer with a 409 and no change, take back a commit that cannot be read, and the
startup migration of the `<column>_not_null` CHECKs the old Columns tab made.
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-catdelta-")
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pyarrow as pa  # noqa: E402
from deltalake import DeltaTable, write_deltalake  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.auth import passwords, store  # noqa: E402
from app.main import app  # noqa: E402
from app.lake import delta as lake_delta  # noqa: E402  (after app.main: the engines import this module back)
from app.ops import limits  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


class Person:
    def __init__(self, username: str, role: str | None, existing: dict[str, Any] | None = None) -> None:
        if existing is None:
            role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
            existing = settings_store.create_principal("user", username, username, [role_id], [])
        self.principal, self.name = existing, username
        store.set_hash(existing["id"], passwords.hash_password(PASSWORD))
        self.client = TestClient(app, raise_server_exceptions=False)
        r = self.client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
        assert r.status_code == 200, r.text

    def call(self, method: str, path: str, **kw: Any) -> Any:
        return self.client.request(method, path, headers=ORIGIN, follow_redirects=False, **kw)

    def sql(self, statement: str) -> Any:
        return self.call("POST", "/api/sql/execute", json={"statement": statement})

    def rows(self, statement: str) -> list[list[Any]]:
        r = self.sql(statement)
        assert r.status_code == 200, f"{statement}: {r.status_code} {r.text[:200]}"
        return r.json()["rows"]


def main() -> None:
    limits.save({"enabled": False})
    owner = Person.__new__(Person)
    o = settings_store.owner()
    owner.__init__(o["username"], None, o)
    editor = Person("editor@example.com", "Analyst")
    reader = Person("reader@example.com", "Analyst")
    cat = owner.rows("select current_database()")[0][0]
    t = f"{cat}.cd.t"
    owner.rows(f"create schema {cat}.cd")

    def grant(who: Person, fqn: str, *privileges: str) -> None:
        r = owner.call("POST", "/api/catalog/grants", json={"fqn": fqn, "principals": [who.name], "privileges": list(privileges)})
        assert r.status_code == 200, r.text

    # ---- change feed with a text column, versions and timestamps
    owner.rows(f"create table {t} (id int, name string, v double) using delta tblproperties ('delta.enableChangeDataFeed' = 'true')")
    owner.rows(f"insert into {t} values (1, 'a', 1.0), (2, 'b', 2.0)")
    owner.rows(f"update {t} set v = 9 where id = 1")
    r = owner.sql(f"select _change_type, name from table_changes('{t}', 1) order by _commit_version")
    check("table_changes with a text column answers", r.status_code == 200 and len(r.json()["rows"]) >= 3, r.text[:200])
    r = owner.call("GET", f"/api/delta/table/{cat}/cd/t/changes?start=1")
    check("change feed endpoint with a text column answers", r.status_code == 200 and r.json()["total"] >= 3, r.text[:200])
    r = owner.sql(f"select count(*) from table_changes('{t}', '2000-01-01 00:00:00')")
    check("table_changes takes a timestamp start", r.status_code == 200 and r.json()["rows"][0][0] >= 3, r.text[:200])
    r = owner.sql(f"select count(*) from table_changes('{t}', '2999-01-01')")
    check("table_changes with a start after the latest commit is a 400", r.status_code == 400 and "after the latest" in r.text, r.text[:200])
    r = owner.sql(f"select count(*) from table_changes('{t}', 999)")
    check("table_changes with a start version after the latest is a 400", r.status_code == 400, r.text[:200])

    # ---- TIMESTAMP AS OF expressions
    r = owner.sql(f"select count(*) from {t} timestamp as of current_timestamp() + interval 1 hour")
    check("TIMESTAMP AS OF accepts an expression", r.status_code == 200 and r.json()["rows"][0][0] == 2, r.text[:200])
    r = owner.sql(f"select count(*) from {t} timestamp as of current_timestamp() - interval 1 day")
    check("an expression before the first commit says the table did not exist", r.status_code == 400 and "did not exist" in r.text, r.text[:200])
    r = owner.sql(f"select count(*) from {t} timestamp as of (select 1)")
    check("a subquery in TIMESTAMP AS OF is refused", r.status_code == 400 and "subquery" in r.text, r.text[:200])

    # ---- MERGE validation
    owner.rows(f"create table {cat}.cd.src as select 1 as id, 'z' as name")
    for stmt, word in ((f"merge into {t} x using {cat}.cd.src s on x.id = s.id when matched then update set nope = 1", "UNRESOLVED_COLUMN"),
                       (f"merge into {t} x using {cat}.cd.src s on x.id = s.id when matched then update set *", "DELTA_MERGE_UNRESOLVED_EXPRESSION")):
        before = owner.rows(f"select * from {t} order by id")
        for attempt in (1, 2):
            r = owner.sql(stmt)
            check(f"merge refuses ({word}) attempt {attempt}", r.status_code == 400 and word in r.text, r.text[:200])
        check(f"merge ({word}) changed nothing", owner.rows(f"select * from {t} order by id") == before)

    # ---- RESTORE metrics and the view columns after a schema change
    owner.rows(f"alter table {t} add columns (extra int)")
    cols = [c[0] for c in owner.rows(f"select column_name from information_schema.columns where table_schema = 'cd' and table_name = 't' order by ordinal_position")]
    check("ADD COLUMNS shows in information_schema at once", "extra" in cols, str(cols))
    version = owner.rows(f"describe history {t}")[-1][0]
    r = owner.sql(f"restore table {t} to version as of {version}")
    row = r.json()["rows"][0] if r.status_code == 200 else []
    check("RESTORE reports the bytes it removed", r.status_code == 200 and row[4] > 0 and row[5] == 0, r.text[:200])
    cols = [c[0] for c in owner.rows(f"select column_name from information_schema.columns where table_schema = 'cd' and table_name = 't' order by ordinal_position")]
    check("RESTORE brings the old column list back in information_schema", "extra" not in cols, str(cols))
    r = owner.sql(f"restore table {t} to version as of {version}")
    check("a second RESTORE to the same version changes nothing", r.status_code == 200 and r.json()["rows"][0][2] == 0, r.text[:200])

    # ---- a limited person browsing the catalog must not de-register Delta tables they cannot see
    stranger = Person("stranger@example.com", "Viewer")
    for attempt in (1, 2):
        stranger.call("GET", "/api/catalog/tree")
        check(f"the catalog tree of a person with no access keeps the Delta table registered (attempt {attempt})",
              owner.call("GET", f"/api/delta/table/{cat}/cd/t").status_code == 200)

    # ---- who may run the maintenance statements from SQL (grants mode)
    for who in (editor, reader):
        grant(who, cat, "USE CATALOG")
        grant(who, f"{cat}.cd", "USE SCHEMA")
    grant(editor, t, "SELECT", "MODIFY")
    grant(reader, t, "SELECT")
    for stmt in (f"describe history {t} limit 1", f"show tblproperties {t}", f"show create table {t}", f"describe detail {t}"):
        for who in (editor, reader):
            check(f"{who.name} may {stmt.split()[0]} {stmt.split()[1]} with SELECT", who.sql(stmt).status_code == 200, who.sql(stmt).text[:200])
    for stmt in (f"optimize {t}", f"vacuum {t} dry run", f"restore table {t} to version as of 0"):
        for attempt in (1, 2):
            r = editor.sql(stmt)
            check(f"editor (MODIFY) runs {stmt.split()[0]} attempt {attempt}", r.status_code == 200, r.text[:200])
        r = reader.sql(stmt)
        check(f"reader (SELECT only) is refused {stmt.split()[0]}", r.status_code == 403 and "MODIFY" in r.text, r.text[:200])

    # ---- INSERT OVERWRITE and MERGE with a subquery source
    o2 = f"{cat}.cd.ow"
    owner.rows(f"create table {o2} (id int, name string) using delta")
    owner.rows(f"insert into {o2} values (1, 'a'), (2, 'b')")
    grant(editor, o2, "SELECT", "MODIFY")
    grant(reader, o2, "SELECT")
    for attempt in (1, 2):
        r = editor.sql(f"insert overwrite table {o2} select 7, 'x'")
        check(f"INSERT OVERWRITE by a MODIFY holder replaces the rows (attempt {attempt})", r.status_code == 200 and owner.rows(f"select id from {o2}") == [[7]], r.text[:200])
    r = reader.sql(f"insert overwrite table {o2} select 8, 'y'")
    check("INSERT OVERWRITE by a SELECT-only user is refused and changes nothing", r.status_code == 403 and owner.rows(f"select id from {o2}") == [[7]], r.text[:200])
    for attempt in (1, 2):
        r = owner.sql(f"merge into {o2} t using (select 7 as id, 'merged' as name) s on t.id = s.id when matched then update set name = s.name "
                      f"when not matched then insert (id, name) values (s.id, s.name)")
        check(f"MERGE with a subquery source (attempt {attempt})", r.status_code == 200 and owner.rows(f"select id, name from {o2}") == [[7, "merged"]], r.text[:200])

    # ---- column and constraint changes: MANAGE only, bounded input, safe to repeat
    base = f"/api/delta/table/{cat}/cd/ow"
    for who, expected in ((owner, True), (editor, False), (reader, False)):
        check(f"table details tell {who.name} whether they can manage the table", who.call("GET", base).json().get("can_manage") is expected)
    for who in (editor, reader):
        r = who.call("POST", f"{base}/constraints", json={"name": "ow_pos", "expression": "id > 0"})
        check(f"{who.name} cannot add a constraint without MANAGE", r.status_code == 403, r.text[:200])
        r = who.call("PATCH", f"{base}/columns/name", json={"new_name": "label"})
        check(f"{who.name} cannot rename a column without MANAGE", r.status_code == 403, r.text[:200])
        r = who.call("DELETE", f"{base}/columns/name")
        check(f"{who.name} cannot drop a column without MANAGE", r.status_code == 403, r.text[:200])
    check("a constraint name over the limit is refused", owner.call("POST", f"{base}/constraints", json={"name": "c" * 200, "expression": "id > 0"}).status_code == 422)
    check("a CHECK condition over the limit is refused", owner.call("POST", f"{base}/constraints", json={"name": "big", "expression": "id > 0 " + "and id > 0 " * 400}).status_code == 422)
    check("a new column name over the limit is refused", owner.call("PATCH", f"{base}/columns/name", json={"new_name": "c" * 200}).status_code == 422)
    r = owner.call("POST", f"{base}/constraints", json={"name": "ow_pos", "expression": "id > 0"})
    check("owner adds a CHECK constraint", r.status_code == 201, r.text[:200])
    r = owner.call("POST", f"{base}/constraints", json={"name": "ow_pos", "expression": "id > 0"})
    check("adding the same constraint again is refused with a reason", r.status_code == 400 and "already exists" in r.text, r.text[:200])
    r = owner.call("POST", f"{base}/constraints", json={"name": "ow_never", "expression": "id < 0"})
    check("a constraint the existing rows violate is refused with a reason", r.status_code == 400 and "violate" in r.text, r.text[:200])
    check("... and the refusal carries the count, never the table's rows", "merged" not in r.text and "+--" not in r.text, r.text[:300])
    r = owner.call("PATCH", f"{base}/columns/id", json={"new_name": "key"})
    check("a column a CHECK constraint names cannot be renamed", r.status_code == 400 and "CHECK" in r.text, r.text[:200])
    r = owner.call("PATCH", f"{base}/columns/name", json={"new_name": "label"})
    check("owner renames a column", r.status_code == 200 and owner.rows(f"select label from {o2}") == [["merged"]], r.text[:200])
    r = owner.call("PATCH", f"{base}/columns/name", json={"new_name": "label2"})
    check("renaming a column that no longer exists is refused", r.status_code == 404 or r.status_code == 400, r.text[:200])
    r = owner.call("DELETE", f"{base}/columns/label")
    check("owner drops a column", r.status_code == 200, r.text[:200])
    r = owner.call("DELETE", f"{base}/columns/label")
    check("dropping the same column again is refused with a reason", r.status_code in (400, 404) and "label" in r.text, r.text[:200])
    for who in (editor, reader):
        r = who.call("PATCH", f"{base}/columns/id", json={"type": "bigint"})
        check(f"{who.name} cannot change a column type without MANAGE", r.status_code == 403, r.text[:200])
    check("a column change with neither a name nor a type is refused", owner.call("PATCH", f"{base}/columns/id", json={}).status_code == 422)
    for attempt in (1, 2):
        r = owner.call("PATCH", f"{base}/columns/id", json={"type": "bigint"})
        check(f"owner widens int to bigint, the repeat is refused with a reason (attempt {attempt})",
              (r.status_code == 200) if attempt == 1 else (r.status_code == 400 and "already" in r.text), r.text[:200])
    got = owner.rows(f"select id, typeof(id) from {o2}")
    check("the widened column keeps its rows and has the new type", got == [[7, "bigint"]], str(got))
    for bad in ("int", "string", "timestamp"):
        r = owner.call("PATCH", f"{base}/columns/id", json={"type": bad})
        check(f"narrowing or changing bigint to {bad} is refused and says what is allowed", r.status_code == 400 and "wider" in r.text, r.text[:200])
    r = owner.sql(f"alter table {o2} alter column id type double")
    check("a bigint cannot become a double (Delta type widening does not allow it)", r.status_code == 400 and "wider" in r.text, r.text[:200])
    r = owner.sql(f"alter table {o2} alter column id type decimal(25, 0)")
    check("ALTER COLUMN ... TYPE widens from SQL", r.status_code == 200 and owner.rows(f"select typeof(id) from {o2}") == [["decimal(25,0)"]], r.text[:200])
    r = owner.sql(f"alter table {o2} alter column id type bigint")
    check("ALTER COLUMN ... TYPE refuses a narrowing from SQL", r.status_code == 400, r.text[:200])
    for attempt in (1, 2):
        r = owner.call("DELETE", f"{base}/constraints/ow_pos")
        check(f"owner drops the constraint, then the repeat is refused (attempt {attempt})", r.status_code == (200 if attempt == 1 else 400), r.text[:200])

    check_not_null(owner, editor, reader, cat, grant)


def check_not_null(owner: Person, editor: Person, reader: Person, cat: str, grant) -> None:
    """ALTER COLUMN ... SET NOT NULL and DROP NOT NULL change the Delta schema field itself: one new version, no data file touched."""
    t, base = f"{cat}.cd.nn", f"/api/delta/table/{cat}/cd/nn"
    owner.rows(f"create table {t} (id int, name string, region string) using delta partitioned by (region) tblproperties ('delta.enableChangeDataFeed' = 'true')")
    owner.rows(f"insert into {t} values (1, 'alpha', 'x'), (2, null, 'x'), (3, 'gamma', 'y')")
    check("a CHECK constraint is added next to the column changes", owner.call("POST", f"{base}/constraints", json={"name": "id_pos", "expression": "id > 0"}).status_code == 201)
    path = lake_delta.location(cat, "cd", "nn")

    def table(version: int | None = None) -> DeltaTable:
        return DeltaTable(path, version=version)

    def nullable(column: str, version: int | None = None) -> bool:
        return next(f for f in table(version).schema().fields if f.name == column).nullable

    def data_files() -> list[str]:
        return sorted(str(p.relative_to(path)) for p in Path(path).rglob("*.parquet"))

    # ---- a column that holds a null is refused with the count, never the rows
    v0, files0 = table().version(), data_files()
    for attempt in (1, 2):
        r = owner.call("PATCH", f"{base}/columns/name", json={"not_null": True})
        check(f"SET NOT NULL on a column with a null is a 400 that counts the rows (attempt {attempt})",
              r.status_code == 400 and "1 row(s)" in r.text and "DELTA_NEW_NOT_NULL_VIOLATION" in r.text, r.text[:300])
        check(f"... and names no value of the table (attempt {attempt})", "alpha" not in r.text and "gamma" not in r.text, r.text[:300])
    check("... and the table is untouched", table().version() == v0 and nullable("name") and data_files() == files0)
    r = owner.sql(f"alter table {t} alter column name set not null")
    check("SET NOT NULL from SQL is refused the same way", r.status_code == 400 and "DELTA_NEW_NOT_NULL_VIOLATION" in r.text, r.text[:200])
    r = owner.call("PATCH", f"{base}/columns/nope", json={"not_null": True})
    check("SET NOT NULL on a column that does not exist is a 400 that says so", r.status_code == 400 and "UNRESOLVED_COLUMN" in r.text, r.text[:200])
    check("a change of nulls together with a rename is refused", owner.call("PATCH", f"{base}/columns/name", json={"not_null": True, "new_name": "label"}).status_code == 422)

    # ---- who may change it
    grant(editor, t, "SELECT", "MODIFY")
    grant(reader, t, "SELECT")
    for who in (editor, reader):
        r = who.call("PATCH", f"{base}/columns/name", json={"not_null": False})
        check(f"{who.name} cannot change whether a column allows nulls without MANAGE (API)", r.status_code == 403, r.text[:200])
        r = who.sql(f"alter table {t} alter column name set not null")
        check(f"{who.name} cannot change it from SQL without MANAGE", r.status_code == 403, r.text[:200])
    check("... and a refused change touched nothing", table().version() == v0)

    # ---- SET NOT NULL: one new version, metadata only, everything else kept
    owner.rows(f"delete from {t} where name is null")
    before, files1 = table().metadata(), data_files()
    v1 = table().version()
    r = owner.call("PATCH", f"{base}/columns/name", json={"not_null": True})
    check("SET NOT NULL succeeds once no row lacks a value", r.status_code == 200 and r.json()["version"] == v1 + 1, r.text[:200])
    after = table().metadata()
    check("... as exactly one new table version", table().version() == v1 + 1)
    check("... that marks the field not nullable and leaves the old version as it was", not nullable("name") and nullable("name", v1) and nullable("id"))
    check("... without adding, removing or rewriting a data file", data_files() == files1)
    check("... keeping the id, partitions, properties, CHECK constraints and description",
          (after.id, after.partition_columns, after.configuration, after.name, after.description, after.created_time)
          == (before.id, before.partition_columns, before.configuration, before.name, before.description, before.created_time) and after.configuration.get("delta.constraints.id_pos") == "id > 0")
    last = table().history(1)[0]
    check("... recorded in the history as a CHANGE COLUMN by the person who made it", last.get("operation") == "CHANGE COLUMN" and last.get("userName") == owner.name, str(last)[:300])
    check("... and the rows read", owner.rows(f"select count(*) from {t}") == [[2]])
    check("... and time travel reads the version before", owner.rows(f"select count(*) from {t} version as of {v1}") == [[2]])
    feed = owner.sql(f"select * from table_changes('{t}', 1)")
    check("... and the change feed reads across the commit, including the null row that was deleted before it",
          feed.status_code == 200 and any(row[1] is None for row in feed.json()["rows"]), feed.text[:300])
    cols = {c["name"]: c["nullable"] for c in owner.call("GET", f"/api/catalog/table/{cat}/cd/nn").json()["columns"]}
    check("the catalog tells the Columns tab which column is required", cols == {"id": True, "name": False, "region": True}, str(cols))
    check("SHOW CREATE TABLE shows NOT NULL", "name STRING NOT NULL" in str(owner.rows(f"show create table {t}")).replace("\\n", " "))
    r = owner.call("PATCH", f"{base}/columns/name", json={"not_null": True})
    check("SET NOT NULL again changes nothing", r.status_code == 200 and table().version() == v1 + 1, r.text[:200])
    for stmt in (f"insert into {t} values (4, null, 'x')", f"update {t} set name = null where id = 1"):
        r = owner.sql(stmt)
        check(f"a write that leaves the column empty fails: {stmt.split()[0]}", r.status_code == 400 and "NOT NULL" in r.text, r.text[:200])
    check("... and wrote nothing", table().version() == v1 + 1 and owner.rows(f"select count(*) from {t}") == [[2]])

    # ---- DROP NOT NULL, from SQL, twice
    for attempt in (1, 2):
        r = owner.sql(f"alter table {t} alter column name drop not null")
        check(f"DROP NOT NULL from SQL (attempt {attempt})", r.status_code == 200 and nullable("name") and table().version() == v1 + 2, r.text[:200])
    check("a null is accepted again", owner.sql(f"insert into {t} values (4, null, 'x')").status_code == 200)
    r = owner.sql(f"alter table {t} alter column name set not null")
    check("SET NOT NULL from SQL is refused while a null is there", r.status_code == 400, r.text[:200])
    owner.rows(f"delete from {t} where name is null")
    for attempt in (1, 2):
        r = owner.sql(f"alter table {t} alter column name set not null")
        check(f"SET NOT NULL from SQL (attempt {attempt})", r.status_code == 200 and not nullable("name"), r.text[:200])
    r = owner.call("PATCH", f"{base}/columns/name", json={"not_null": False})
    check("DROP NOT NULL through the API", r.status_code == 200 and nullable("name"), r.text[:200])

    # ---- a concurrent writer wins: 409, nothing changed, and running it again works
    real = lake_delta._null_count

    def racing(path_: str, version: int, column: str) -> int:
        count = real(path_, version, column)
        write_deltalake(DeltaTable(path_), pa.table({"id": pa.array([5], pa.int32()), "name": ["late"], "region": ["y"]}), mode="append")  # another writer commits after the rows were checked
        return count

    v2, lake_delta._null_count = table().version(), racing
    try:
        r = owner.call("PATCH", f"{base}/columns/name", json={"not_null": True})
    finally:
        lake_delta._null_count = real
    check("a writer that commits during the change makes it a 409", r.status_code == 409 and "run it again" in r.text, r.text[:200])
    check("... the table has the other writer's version and the column still allows nulls", table().version() == v2 + 1 and nullable("name"))
    r = owner.call("PATCH", f"{base}/columns/name", json={"not_null": True})
    check("... and running it again succeeds", r.status_code == 200 and not nullable("name") and table().version() == v2 + 2, r.text[:200])
    check("... with no stray file left in the log", sorted(p.name for p in (Path(path) / "_delta_log").iterdir() if not p.name.endswith(".json") and "checkpoint" not in p.name) == [])

    # ---- a commit that cannot be read back is taken back
    z = f"{cat}.cd.zz"
    owner.rows(f"create table {z} (a int, b string) using delta")
    owner.rows(f"insert into {z} values (1, 'p')")
    zpath = lake_delta.location(cat, "cd", "zz")
    zv, real_table = DeltaTable(zpath).version(), lake_delta.DeltaTable

    class Unreadable(real_table):  # type: ignore[valid-type, misc]
        def __init__(self, uri: str, *a: Any, **kw: Any) -> None:
            if kw.get("version") is not None:
                raise RuntimeError("cannot read this version")
            super().__init__(uri, *a, **kw)

    lake_delta.DeltaTable = Unreadable
    try:
        r = owner.call("PATCH", f"/api/delta/table/{cat}/cd/zz/columns/b", json={"not_null": True})
    finally:
        lake_delta.DeltaTable = real_table
    check("a new version that cannot be read back is refused", r.status_code == 400 and "not kept" in r.text, r.text[:200])
    check("... and withdrawn, so the table is as it was", DeltaTable(zpath).version() == zv and next(f for f in DeltaTable(zpath).schema().fields if f.name == "b").nullable)
    check("... and the same change works afterwards", owner.call("PATCH", f"/api/delta/table/{cat}/cd/zz/columns/b", json={"not_null": True}).status_code == 200)

    # ---- the commit keeps what the table carries, on tables written by other engines
    with tempfile.TemporaryDirectory(prefix="lh-nn-") as tmp:
        meta_field = pa.field("b", pa.string(), metadata={"comment": "the label", "owner": "data team"})
        p1 = str(Path(tmp) / "meta")
        write_deltalake(p1, pa.table({"a": pa.array([1, 2], pa.int64()), "b": pa.array(["x", "y"])}, schema=pa.schema([pa.field("a", pa.int64()), meta_field])))
        written = json.loads(DeltaTable(p1).schema().to_json())["fields"][1]["metadata"]
        lake_delta._set_not_null(DeltaTable(p1), p1, "t.s.meta", "b")
        check("field metadata (comments and any other key, such as column mapping ids) survives the commit",
              written and json.loads(DeltaTable(p1).schema().to_json())["fields"][1]["metadata"] == written and not next(f for f in DeltaTable(p1).schema().fields if f.name == "b").nullable)
        p2 = str(Path(tmp) / "w1")
        write_deltalake(p2, pa.table({"a": [1, 2], "b": ["x", "y"]}))
        log0 = Path(p2) / "_delta_log" / f"{0:020d}.json"
        log0.write_text(log0.read_text().replace('"minWriterVersion":2', '"minWriterVersion":1'))  # a table at writer version 1: no NOT NULL yet
        lake_delta._set_not_null(DeltaTable(p2), p2, "t.s.w1", "b")
        check("a table at writer version 1 is raised to 2, which carries NOT NULL columns", DeltaTable(p2).protocol().min_writer_version == 2)
        features = lambda writer, reader=1, feats=None, rfeats=None: type("P", (), {"min_writer_version": writer, "min_reader_version": reader, "writer_features": feats, "reader_features": rfeats})  # noqa: E731
        need = lake_delta._protocol_for_not_null
        check("a table with a feature list gets the invariants feature, once",
              need(features(7, 3, ["columnMapping"], ["columnMapping"])) == {"minReaderVersion": 3, "minWriterVersion": 7, "writerFeatures": ["columnMapping", "invariants"], "readerFeatures": ["columnMapping"]}
              and need(features(7, 2, ["columnMapping", "invariants"])) is None)
        check("a table at writer version 2 to 6 needs no protocol change", all(need(features(w)) is None for w in (2, 3, 4, 5, 6)))
        exists = Path(p2) / "_delta_log" / f"{DeltaTable(p2).version():020d}.json"
        try:
            lake_delta._put_commit(p2, DeltaTable(p2).version(), [{"commitInfo": {}}])
            clash = False
        except FileExistsError:
            clash = True
        check("a commit never replaces a version that exists, and leaves no temporary file", clash and exists.read_text().count("metaData") == 1
              and not [p for p in exists.parent.iterdir() if p.name.startswith(".")])

    # ---- the old Columns tab's CHECK becomes the real flag
    m, mbase = f"{cat}.cd.legacy", f"/api/delta/table/{cat}/cd/legacy"
    owner.rows(f"create table {m} (id int, label string, note string) using delta")
    owner.rows(f"insert into {m} values (1, 'x', 'n'), (2, 'y', null)")
    check("the old tab's CHECK is added through the constraints route", owner.call("POST", f"{mbase}/constraints", json={"name": "label_not_null", "expression": "label IS NOT NULL"}).status_code == 201)
    lpath = lake_delta.location(cat, "cd", "legacy")
    legacy = DeltaTable(lpath)  # a CHECK that rows already in the table break (a RESTORE can bring such rows back): written into the log without the validation ADD CONSTRAINT does
    lake_delta._put_commit(lpath, legacy.version() + 1, [
        {"commitInfo": {"timestamp": 1, "operation": "ADD CONSTRAINT"}},
        {"metaData": {"id": legacy.metadata().id, "format": {"provider": "parquet", "options": {}}, "schemaString": legacy.schema().to_json(), "partitionColumns": [],
                      "configuration": {**legacy.metadata().configuration, "delta.constraints.note_not_null": "note IS NOT NULL"}}}])
    owner.call("POST", f"{mbase}/constraints", json={"name": "label_filled", "expression": "label IS NOT NULL"})  # same condition, other name: not the old tab's
    check("the old tab's CHECKs are recognised by name and condition",
          lake_delta.emulated_not_null_checks(DeltaTable(lpath).metadata().configuration) == {"label": "label_not_null", "note": "note_not_null"})
    lv = DeltaTable(lpath).version()
    for attempt in (1, 2):
        lake_delta.migrate_emulated_not_null()
        conf = DeltaTable(lpath).metadata().configuration
        fields = {f.name: f.nullable for f in DeltaTable(lpath).schema().fields}
        check(f"the startup migration turns a CHECK into NOT NULL in one commit (attempt {attempt})",
              DeltaTable(lpath).version() == lv + 1 and fields == {"id": True, "label": False, "note": True}
              and "delta.constraints.label_not_null" not in conf, str((DeltaTable(lpath).version(), fields)))
        check(f"... a column that holds a null keeps its CHECK, and other CHECKs stay (attempt {attempt})", "delta.constraints.note_not_null" in conf and "delta.constraints.label_filled" in conf)
    r = owner.call("PATCH", f"{mbase}/columns/note", json={"not_null": False})
    check("DROP NOT NULL on a column that only has the old CHECK drops the CHECK", r.status_code == 200
          and "delta.constraints.note_not_null" not in DeltaTable(lpath).metadata().configuration and owner.sql(f"insert into {m} values (3, 'z', null)").status_code == 200, r.text[:200])
    r = owner.call("PATCH", f"{mbase}/columns/label", json={"not_null": False})
    check("DROP NOT NULL on a migrated column makes it nullable", r.status_code == 200 and {f.name: f.nullable for f in DeltaTable(lpath).schema().fields}["label"], r.text[:200])

    # ---- a large table: the check reads one column, the commit writes no data
    big = f"{cat}.cd.big"
    owner.rows(f"create table {big} using delta as select range as id, 'row ' || range as label from range(300000)")
    bpath = lake_delta.location(cat, "cd", "big")
    bfiles = sorted(str(p.relative_to(bpath)) for p in Path(bpath).rglob("*.parquet"))
    r = owner.call("PATCH", f"/api/delta/table/{cat}/cd/big/columns/label", json={"not_null": True})
    check("SET NOT NULL on a table of 300000 rows is one metadata commit",
          r.status_code == 200 and DeltaTable(bpath).version() == 1 and sorted(str(p.relative_to(bpath)) for p in Path(bpath).rglob("*.parquet")) == bfiles, r.text[:200])


if __name__ == "__main__":
    main()
    print(f"\n{len(failures)} failure(s)" if failures else "\nall checks passed")
    sys.exit(1 if failures else 0)
