#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check of the Unity Catalog style privilege model, with real users, through the real app. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_catalog_governance.py

Runs in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled, in `grants` mode and, for the parts that differ, `open` mode.
What it pins (Databricks: privileges-reference, permissions-concepts, manage-privileges, GRANT, REVOKE, SHOW GRANTS):

  defaults       a brand new workspace gives every member USE CATALOG on the workspace catalog and USE SCHEMA, CREATE TABLE, CREATE VOLUME and CREATE FUNCTION on its `main`
                 schema (so a person can make a table and read it, and cannot read anyone else's); the startup step is idempotent and never undoes a later revoke
  usage          a grant on a table or schema is not enough without USE CATALOG on its catalog and USE SCHEMA on its schema; the error names the missing usage privilege
  kinds of use   READ VOLUME, WRITE VOLUME and EXECUTE do not read or change tables, SELECT does not read volume files
  ALL PRIVILEGES reads, changes and tags but does not drop, rename or grant (MANAGE does)
  APPLY TAG      tags need APPLY TAG or MANAGE; plain readers are refused
  SHOW GRANTS    only your own grants unless you own, MANAGE or hold READ METADATA; asking for someone else's is refused
  SQL            GRANT, REVOKE, SHOW GRANTS and ALTER ... OWNER TO run the same code as the Permissions tab, twice in a row change nothing more, and fail cleanly
  migration      the usage grants that keep existing grants working when usage is enforced (`usage_to_add`)
  policies       row filter and column mask definitions are shown only to owners, MANAGE and READ METADATA
"""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-catgov-")
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access, data_access_admin, passwords, store  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.stores import catalog as catalog_store  # noqa: E402
from app.stores import ml as ml_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


class Person:
    def __init__(self, username: str, role: str | None, owner: dict[str, Any] | None = None) -> None:
        if owner is None:
            role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
            self.principal = settings_store.create_principal("user", username, username, [role_id], [])
            store.set_hash(self.principal["id"], passwords.hash_password(PASSWORD))
        else:
            self.principal = owner
            store.set_hash(owner["id"], passwords.hash_password(PASSWORD))
        self.name = username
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


def code(r: Any) -> int:
    return r.status_code


def say(r: Any) -> str:
    try:
        return str(r.json().get("detail", r.text))
    except Exception:  # noqa: BLE001 - a body that is not JSON is reported as it is
        return r.text[:200]


def main() -> int:
    limits.save({"enabled": False})
    owner_row = settings_store.owner()
    owner = Person(owner_row["username"], None, owner_row)
    ana = Person("ana@example.com", "Analyst")
    bob = Person("bob@example.com", "Analyst")
    eng = Person("eng@example.com", "Data Engineer")
    cat = owner.rows("select current_database()")[0][0]
    names = {"ana": ana.name, "bob": bob.name, "eng": eng.name}

    # ----------------------------------------------------------------------------------------------------- a brand new workspace
    check("a new workspace starts in grants mode", data_access.mode() == "grants")
    data_access_admin.seed_at_startup(cat)
    seeded = {(g["fqn"], g["principal"], g["privilege"]) for g in catalog_store.all_grants()}
    check("defaults: every member may use the workspace catalog", (cat, "account users", "USE CATALOG") in seeded)
    check("defaults: every member may use main and create tables, volumes and functions in it",
          all((f"{cat}.main", "account users", p) in seeded for p in ("USE SCHEMA", "CREATE TABLE", "CREATE VOLUME", "CREATE FUNCTION")))
    check("defaults: nothing more (no SELECT, no CREATE SCHEMA)", not any(p in ("SELECT", "MODIFY", "CREATE SCHEMA", "MANAGE") for _, _, p in seeded))
    r = ana.sql(f"create table {cat}.main.ana_t as select 1 a")
    check("defaults: a member makes a table in main", code(r) == 200, say(r))
    check("defaults: and reads their own table", code(ana.sql(f"select * from {cat}.main.ana_t")) == 200)
    check("defaults: another member does not read it", code(bob.sql(f"select * from {cat}.main.ana_t")) == 403)
    check("defaults: a member cannot create a schema", code(ana.sql(f"create schema {cat}.ana_s")) == 403)
    catalog_store.remove_grant(cat, "account users", "USE CATALOG")
    data_access_admin.seed_at_startup(cat)
    data_access.invalidate()
    check("the startup step runs once: a later revoke is not undone", ("USE CATALOG" not in {g["privilege"] for g in catalog_store.grants_for(cat)}))
    ml_store.set_flag(data_access_admin.USAGE_FLAG, "1")  # the default USE CATALOG for everyone stays revoked: the usage checks below grant it person by person

    # ----------------------------------------------------------------------------------------------------- the owner's objects
    for st in (f"create schema {cat}.sales", f"create table {cat}.sales.orders as select 1 id, 'a' cust union all select 2, 'b'",
               f"create table {cat}.sales.later as select 5 x", f"create view {cat}.sales.big as select * from {cat}.sales.orders where id > 1"):
        assert owner.sql(st).status_code == 200, st
    assert owner.call("POST", "/api/catalog/volumes", json={"catalog": cat, "schema_name": "sales", "name": "docs"}).status_code == 200
    assert owner.call("POST", f"/api/catalog/volumes/{cat}/sales/docs/files", files=[("files", ("a.txt", b"hello", "text/plain"))]).status_code == 200
    T, SC, VOL = f"{cat}.sales.orders", f"{cat}.sales", f"/api/catalog/volumes/{cat}/sales/docs"

    def grant(fqn: str, who: str, *privileges: str, by: Person = owner) -> Any:
        return by.call("POST", "/api/catalog/grants", json={"fqn": fqn, "principals": [names.get(who, who)], "privileges": list(privileges)})

    def revoke(fqn: str, who: str, *privileges: str, by: Person = owner) -> Any:
        return by.call("POST", "/api/catalog/grants/revoke", json={"fqn": fqn, "grants": [{"principal": names.get(who, who), "privilege": p} for p in privileges]})

    def held(fqn: str) -> set[tuple[str, str]]:
        return {(g["principal"], g["privilege"]) for g in catalog_store.grants_for(fqn)}

    # ----------------------------------------------------------------------------------------------------- usage privileges
    grant(T, "ana", "SELECT")
    r = ana.sql(f"select count(*) from {T}")
    check("usage: SELECT on the table alone does not read it and the error names the schema's USE SCHEMA", code(r) == 403 and "USE SCHEMA" in say(r), say(r))
    grant(SC, "ana", "USE SCHEMA")
    r = ana.sql(f"select count(*) from {T}")
    check("usage: USE SCHEMA without USE CATALOG is still refused and the error names USE CATALOG", code(r) == 403 and "USE CATALOG" in say(r), say(r))
    grant(cat, "ana", "USE CATALOG")
    revoke(SC, "ana", "USE SCHEMA")
    r = ana.sql(f"select count(*) from {T}")
    check("usage: USE CATALOG without USE SCHEMA is refused and the error names USE SCHEMA", code(r) == 403 and "USE SCHEMA" in say(r), say(r))
    grant(SC, "ana", "USE SCHEMA")
    check("usage: SELECT with both usage privileges reads", code(ana.sql(f"select count(*) from {T}")) == 200)
    check("usage: the catalog explorer lists the table for them", any(t["name"] == "orders" for c in ana.call("GET", "/api/catalog/tree").json()["catalogs"]
                                                                  for s in c["schemas"] for t in s["tables"]))
    revoke(cat, "ana", "USE CATALOG")
    check("usage: revoking USE CATALOG closes the table again (REST sample too)", code(ana.call("GET", f"/api/catalog/table/{cat}/sales/orders/sample")) == 403)
    grant(cat, "ana", "USE CATALOG")
    grant(SC, "bob", "SELECT", "USE SCHEMA")
    grant(cat, "bob", "USE CATALOG")
    check("usage: SELECT on the schema reaches current and future tables", code(bob.sql(f"select * from {SC}.later")) == 200 and code(bob.sql(f"select * from {T}")) == 200)
    check("usage: a table the owner of the catalog never opened (another schema) stays closed", code(bob.sql(f"select * from {cat}.main.ana_t")) == 403)
    check("usage: a view needs its own SELECT", code(ana.sql(f"select * from {SC}.big")) == 403)
    grant(f"{SC}.big", "ana", "SELECT")
    check("usage: SELECT on the view reads it without SELECT on its base table", code(ana.sql(f"select * from {SC}.big")) == 200)
    revoke(f"{SC}.big", "ana", "SELECT")

    # ----------------------------------------------------------------------------------------------------- kinds of use
    check("kinds: SELECT on a schema does not read the volume's files", code(bob.call("GET", f"{VOL}/files")) == 403)
    check("kinds: nor download them", code(bob.call("GET", f"{VOL}/download", params={"path": "a.txt"})) == 403)
    grant(f"{SC}.docs", "ana", "READ VOLUME")
    check("kinds: READ VOLUME on the volume lists and downloads", code(ana.call("GET", f"{VOL}/files")) == 200 and code(ana.call("GET", f"{VOL}/download", params={"path": "a.txt"})) == 200)
    r = ana.call("POST", f"{VOL}/files", files=[("files", ("b.txt", b"x", "text/plain"))])
    check("kinds: READ VOLUME does not write, and the error says WRITE VOLUME", code(r) == 403 and "WRITE VOLUME" in say(r), say(r))
    check("kinds: READ VOLUME does not read the table beside it", code(ana.sql(f"select * from {SC}.later")) == 403)
    grant(f"{SC}.docs", "ana", "WRITE VOLUME")
    r = ana.call("POST", f"{VOL}/files", files=[("files", ("b.txt", b"x", "text/plain"))])
    check("kinds: WRITE VOLUME uploads", code(r) == 200, say(r))
    grant(SC, "eng", "READ VOLUME", "WRITE VOLUME", "EXECUTE", "USE SCHEMA")
    grant(cat, "eng", "USE CATALOG")
    check("kinds: READ VOLUME on a schema reads its volume", code(eng.call("GET", f"{VOL}/files")) == 200)
    check("kinds: READ VOLUME, WRITE VOLUME and EXECUTE never read a table", code(eng.sql(f"select * from {T}")) == 403)
    check("kinds: nor change one", code(eng.sql(f"insert into {SC}.later values (1)")) == 403)
    revoke(SC, "eng", "READ VOLUME", "WRITE VOLUME", "EXECUTE")

    # ----------------------------------------------------------------------------------------------------- ALL PRIVILEGES, MANAGE, APPLY TAG
    grant(T, "ana", "ALL PRIVILEGES")
    check("ALL PRIVILEGES reads", code(ana.sql(f"select count(*) from {T}")) == 200)
    check("ALL PRIVILEGES changes data", code(ana.sql(f"insert into {T} (id, cust) values (9, 'z')")) == 200)
    check("ALL PRIVILEGES does not drop", code(ana.sql(f"drop table {T}")) == 403)
    check("ALL PRIVILEGES does not alter", code(ana.sql(f"alter table {T} add column zz int")) == 403)
    check("ALL PRIVILEGES does not grant", code(grant(T, "bob", "SELECT", by=ana)) == 403)
    check("ALL PRIVILEGES tags (it implies APPLY TAG)", code(ana.call("PUT", "/api/catalog/tags", json={"fqn": T, "tags": [{"key": "team", "value": "a"}]})) == 200)
    revoke(T, "ana", "ALL PRIVILEGES")
    check("tags: a reader without APPLY TAG is refused and the error names it",
          code(bob.call("PUT", "/api/catalog/tags", json={"fqn": T, "tags": [{"key": "team", "value": "b"}]})) == 403
          and "APPLY TAG" in say(bob.call("PUT", "/api/catalog/tags", json={"fqn": T, "tags": [{"key": "team", "value": "b"}]})))
    grant(T, "bob", "APPLY TAG")
    check("tags: APPLY TAG tags a table", code(bob.call("PUT", "/api/catalog/tags", json={"fqn": T, "tags": [{"key": "team", "value": "b"}]})) == 200)
    check("tags: and a column", code(bob.call("PUT", "/api/catalog/tags", json={"fqn": T, "column": "cust", "tags": [{"key": "k", "value": "v"}]})) == 200)
    check("tags: APPLY TAG does not grant", code(grant(T, "eng", "SELECT", by=bob)) == 403)
    revoke(T, "bob", "APPLY TAG")
    grant(T, "ana", "MANAGE")
    check("MANAGE grants", code(grant(T, "bob", "SELECT", by=ana)) == 200)
    check("MANAGE alters", code(ana.sql(f"alter table {T} add column zz int")) == 200)
    revoke(T, "ana", "MANAGE")

    # ----------------------------------------------------------------------------------------------------- SHOW GRANTS and who sees grants
    r = bob.call("GET", "/api/catalog/grants", params={"fqn": T})
    seen = {g["principal"] for g in r.json()["grants"]}
    check("grants: a reader sees only their own grants", code(r) == 200 and seen <= {bob.name, "account users"} and r.json()["own_only"] is True, str(seen))
    r = owner.call("GET", "/api/catalog/grants", params={"fqn": T})
    check("grants: the owner sees everyone's", {bob.name, ana.name} <= {g["principal"] for g in r.json()["grants"]} and r.json()["own_only"] is False)
    rows = bob.rows(f"SHOW GRANTS ON TABLE {T}")
    check("show grants: Databricks columns and own rows only", {r[0] for r in rows} <= {bob.name, "account users"} and all(len(r) == 4 for r in rows) and rows)
    r = bob.sql(f"SHOW GRANTS `{ana.name}` ON TABLE {T}")
    check("show grants: someone else's grants are refused", code(r) == 403, say(r))
    rows = owner.rows(f"SHOW GRANTS `{bob.name}` ON TABLE {T}")
    check("show grants: the owner filters by principal", rows and {r[0] for r in rows} == {bob.name} and {r[1] for r in rows} >= {"SELECT", "USE CATALOG"}, str(rows))
    check("show grants: the object type of an inherited grant is its container's", {"CATALOG", "SCHEMA", "TABLE"} >= {r[2] for r in rows})

    # ----------------------------------------------------------------------------------------------------- SQL GRANT, REVOKE, OWNER
    check("sql: GRANT runs", code(owner.sql(f"GRANT SELECT ON TABLE {SC}.later TO `{eng.name}`")) == 200)
    check("sql: and again changes nothing", code(owner.sql(f"GRANT SELECT ON TABLE {SC}.later TO `{eng.name}`")) == 200 and sum(1 for g in catalog_store.grants_for(f"{SC}.later") if g["principal"] == eng.name) == 1)
    check("sql: the grant works (with usage)", code(eng.sql(f"select * from {SC}.later")) == 200)
    check("sql: REVOKE runs", code(owner.sql(f"REVOKE SELECT ON TABLE {SC}.later FROM `{eng.name}`")) == 200 and code(eng.sql(f"select * from {SC}.later")) == 403)
    check("sql: REVOKE twice is not an error", code(owner.sql(f"REVOKE SELECT ON TABLE {SC}.later FROM `{eng.name}`")) == 200)
    check("sql: ALL PRIVILEGES and a catalog or schema keyword", code(owner.sql(f"GRANT ALL PRIVILEGES ON SCHEMA {SC} TO `{eng.name}`")) == 200 and (eng.name, "ALL PRIVILEGES") in held(SC))
    check("sql: a view is granted with VIEW or TABLE", code(owner.sql(f"GRANT SELECT ON VIEW {SC}.big TO `{eng.name}`")) == 200 and code(owner.sql(f"GRANT SELECT ON TABLE {SC}.big TO `{eng.name}`")) == 200)
    check("sql: a person without MANAGE is refused", code(bob.sql(f"GRANT SELECT ON TABLE {T} TO `{eng.name}`")) == 403)
    check("sql: and without any access to the object it is not found", code(eng.sql(f"GRANT SELECT ON TABLE {cat}.main.ana_t TO `{eng.name}`")) in (400, 403))
    check("sql: an unknown privilege is refused", code(owner.sql(f"GRANT FLY ON TABLE {T} TO `{eng.name}`")) == 400)
    check("sql: a privilege of another kind is refused", code(owner.sql(f"GRANT READ VOLUME ON TABLE {T} TO `{eng.name}`")) == 400)
    check("sql: an unknown person is refused", code(owner.sql(f"GRANT SELECT ON TABLE {T} TO `nobody@example.com`")) == 400)
    check("sql: an unknown object is refused", code(owner.sql(f"GRANT SELECT ON TABLE {SC}.missing TO `{eng.name}`")) == 400)
    check("sql: metastore objects are named in the refusal", "not managed with SQL" in say(owner.sql(f"GRANT SELECT ON SHARE s TO `{eng.name}`")))
    check("sql: a malformed GRANT is a clean 400", code(owner.sql("GRANT SELECT TO nobody")) == 400)
    check("sql: ALTER ... OWNER TO hands over a table", code(owner.sql(f"ALTER TABLE {SC}.later OWNER TO `{eng.name}`")) == 200 and catalog_store.owner_of(f"{SC}.later") == eng.name)
    check("sql: and twice changes nothing more", code(owner.sql(f"ALTER TABLE {SC}.later OWNER TO `{eng.name}`")) == 200)
    check("sql: the new owner manages it", code(eng.sql(f"GRANT SELECT ON TABLE {SC}.later TO `{bob.name}`")) == 200)
    check("sql: an owner who is not an administrator cannot give a view to someone else",
          code(eng.sql(f"ALTER VIEW {SC}.big OWNER TO `{bob.name}`")) in (400, 403))
    r = owner.call("PUT", "/api/catalog/owner", json={"fqn": f"{SC}.big", "owner": ana.name})
    check("owner: a workspace administrator may give a view to anyone", code(r) == 200, say(r))
    r = ana.call("PUT", "/api/catalog/owner", json={"fqn": f"{SC}.big", "owner": bob.name})
    check("owner: the owner of a view may not give it to someone else (Databricks: metastore admin only)", code(r) == 403, say(r))

    # ----------------------------------------------------------------------------------------------------- a dropped object takes its grants with it
    assert owner.sql(f"create table {SC}.gone as select 1 a").status_code == 200
    grant(f"{SC}.gone", "bob", "SELECT")
    check("drop: the grant works before the drop", code(bob.sql(f"select * from {SC}.gone")) == 200)
    check("drop: SQL DROP TABLE runs", code(owner.sql(f"drop table {SC}.gone")) == 200)
    check("drop: the grants of the old table are gone", not catalog_store.grants_for(f"{SC}.gone") and catalog_store.owner_of(f"{SC}.gone") == catalog_store.DEFAULT_OWNER)
    owner.sql(f"create table {SC}.gone as select 2 a")
    check("drop: a new table of the same name starts closed (the old grant is not inherited)", code(ana.sql(f"select * from {SC}.gone")) == 403)
    check("drop: dropping twice with IF EXISTS is fine", code(owner.sql(f"drop table if exists {SC}.gone")) == 200 and code(owner.sql(f"drop table if exists {SC}.gone")) == 200)

    # ----------------------------------------------------------------------------------------------------- row filter and mask definitions
    r = owner.call("POST", "/api/policies/data/row-filters", json={"name": "only_a", "fqn": T, "predicate": "cust = 'a'", "condition": {"mode": "apply_to", "users": [bob.name], "admins_exempt": True}})
    check("policies: an administrator creates a row filter", code(r) == 201, say(r))
    r = bob.call("GET", "/api/policies/data/table", params={"fqn": T})
    check("policies: a reader sees that a filter exists but not its predicate", code(r) == 200 and r.json()["row_filters"] and "cust" not in str(r.json()["row_filters"][0]["predicate"]), r.text[:200])
    r = owner.call("GET", "/api/policies/data/table", params={"fqn": T})
    check("policies: the owner sees the predicate", code(r) == 200 and "cust = 'a'" in r.json()["row_filters"][0]["predicate"])
    grant(T, "bob", "READ METADATA")
    r = bob.call("GET", "/api/policies/data/table", params={"fqn": T})
    check("policies: READ METADATA shows it", code(r) == 200 and "cust = 'a'" in r.json()["row_filters"][0]["predicate"])
    check("policies: the filter is enforced for the person it names", [x[0] for x in bob.rows(f"select id from {T} order by 1")] == [1])

    # ----------------------------------------------------------------------------------------------------- READ METADATA
    rmd, allp, brw = Person("rmd@example.com", "Analyst"), Person("allp@example.com", "Analyst"), Person("brw@example.com", "Analyst")
    assert owner.sql(f"create macro {SC}.twice(x) as x * 2").status_code == 200
    FN, VW = f"/api/catalog/functions/{cat}/sales/twice", f"/api/catalog/table/{cat}/sales/big/details"
    r = owner.sql(f"GRANT READ METADATA ON SCHEMA {SC} TO `{rmd.name}`")
    check("read metadata: GRANT READ METADATA runs over SQL", code(r) == 200 and (rmd.name, "READ METADATA") in held(SC), say(r))
    r = owner.sql(f"GRANT ALL PRIVILEGES ON SCHEMA {SC} TO `{allp.name}`")
    check("read metadata: GRANT ALL PRIVILEGES runs over SQL", code(r) == 200 and (allp.name, "ALL PRIVILEGES") in held(SC), say(r))
    for who in (rmd, allp, brw):
        grant(cat, who.name, "USE CATALOG")
        grant(SC, who.name, "USE SCHEMA")
    grant(cat, brw.name, "BROWSE")
    rows = rmd.rows(f"SHOW GRANTS `{ana.name}` ON TABLE {T}")
    check("read metadata: SHOW GRANTS for another principal works for a holder", {r[0] for r in rows} == {ana.name}, str(rows))
    r = rmd.call("GET", "/api/catalog/grants", params={"fqn": T})
    check("read metadata: the Permissions answer lists everyone's grants but can_manage is false", code(r) == 200 and r.json()["own_only"] is False and r.json()["can_manage"] is False
          and {ana.name, bob.name} <= {g["principal"] for g in r.json()["grants"]}, r.text[:200])
    check("read metadata: the owner and a MANAGE holder get can_manage true", owner.call("GET", "/api/catalog/grants", params={"fqn": T}).json()["can_manage"] is True)
    grant(T, "eng", "MANAGE")
    check("read metadata: MANAGE implies it (SHOW GRANTS for others) and can_manage", code(eng.sql(f"SHOW GRANTS `{ana.name}` ON TABLE {T}")) == 200
          and eng.call("GET", "/api/catalog/grants", params={"fqn": T}).json()["can_manage"] is True)
    revoke(T, "eng", "MANAGE")
    r = allp.sql(f"SHOW GRANTS `{ana.name}` ON TABLE {T}")
    check("read metadata: ALL PRIVILEGES does not imply it (SHOW GRANTS for others is refused)", code(r) == 403, say(r))
    ag = allp.call("GET", "/api/catalog/grants", params={"fqn": T}).json()
    check("read metadata: nor does it make an ALL PRIVILEGES holder a manager", ag["own_only"] is True and ag["can_manage"] is False)
    check("read metadata: a holder may not grant", code(grant(T, "bob", "SELECT", by=rmd)) == 403)
    grant(T, "brw", "READ METADATA")
    r = brw.call("GET", f"/api/catalog/table/{cat}/sales/later/sample")
    check("read metadata: without SELECT the sample is refused", code(r) == 403, say(r))
    check("read metadata: and the table still opens for a look", code(brw.call("GET", f"/api/catalog/table/{cat}/sales/later")) == 200)
    r = rmd.call("GET", f"/api/catalog/table/{cat}/sales/orders/sample")
    check("read metadata: a schema holder without SELECT gets 403 on sample data", code(r) == 403, say(r))
    d = rmd.call("GET", VW)
    check("read metadata: a holder sees a view's definition", code(d) == 200 and d.json()["ddl_source"] != "hidden" and "orders" in d.json()["ddl"], d.text[:200])
    d = brw.call("GET", VW)
    check("read metadata: BROWSE alone does not show it", code(d) == 200 and d.json()["ddl_source"] == "hidden" and "orders" not in d.json()["ddl"], d.text[:200])
    d = allp.call("GET", VW)
    check("read metadata: ALL PRIVILEGES shows it through its SELECT", code(d) == 200 and d.json()["ddl_source"] != "hidden", d.text[:200])
    f = rmd.call("GET", FN)
    check("read metadata: a holder sees a function's definition, as information_schema.routines does",
          code(f) == 200 and f.json()["signatures"][0]["definition"], f.text[:200])
    f = brw.call("GET", FN)
    check("read metadata: BROWSE alone gets a null function definition", code(f) == 200 and f.json()["signatures"][0]["definition"] is None, f.text[:200])
    f = allp.call("GET", FN)
    check("read metadata: ALL PRIVILEGES gets a null function definition (it does not imply READ METADATA)", code(f) == 200 and f.json()["signatures"][0]["definition"] is None, f.text[:200])
    check("read metadata: the owner sees it", owner.call("GET", FN).json()["signatures"][0]["definition"])
    for who in (rmd, allp, brw):  # leave the catalog as it was: the migration and open mode checks below look at every grant
        revoke(cat, who.name, "USE CATALOG")
        revoke(SC, who.name, "USE SCHEMA", "READ METADATA", "ALL PRIVILEGES")
    revoke(cat, brw.name, "BROWSE")
    revoke(T, brw.name, "READ METADATA")

    # ----------------------------------------------------------------------------------------------------- the migration
    plan = data_access_admin.usage_to_add([
        {"principal": "p", "fqn": "c.s.t", "privilege": "SELECT"}, {"principal": "p", "fqn": "c.s2", "privilege": "MANAGE"},
        {"principal": "q", "fqn": "c", "privilege": "SELECT"}, {"principal": "r", "fqn": "c.s.t", "privilege": "SELECT"}, {"principal": "r", "fqn": "c", "privilege": "MANAGE"}])
    got = {(g["object"], g["principal"]): set(g["privileges"]) for g in plan}
    check("migration: a table grant needs USE CATALOG and USE SCHEMA", got.get(("c", "p")) == {"USE CATALOG"} and got.get(("c.s", "p")) == {"USE SCHEMA"}, str(got))
    check("migration: MANAGE on a schema needs only USE CATALOG above it", ("c.s2", "p") not in got)
    check("migration: a catalog grant needs both on the catalog", got.get(("c", "q")) == {"USE CATALOG", "USE SCHEMA"}, str(got))
    check("migration: MANAGE above stands in for usage", ("c", "r") not in got and ("c.s", "r") not in got)
    data_access_admin.add_usage_grants(catalog_store.all_grants(), catalog_store.add_grants)
    again = data_access_admin.add_usage_grants(catalog_store.all_grants(), catalog_store.add_grants)
    check("migration: adding the usage grants twice adds nothing the second time", again == 0, str(again))

    # ----------------------------------------------------------------------------------------------------- the raw Unity Catalog REST proxy
    from fastapi import HTTPException

    from app.routers import uc as uc_router
    listing = {"tables": [{"name": "orders", "catalog_name": cat, "schema_name": "sales"}, {"name": "ana_t", "catalog_name": cat, "schema_name": "main"}]}
    shown = uc_router._filter_read("tables", "", listing, bob.principal)["tables"]
    check("uc proxy: a list keeps only the tables the person may see", [t["name"] for t in shown] == ["orders"], str(shown))
    check("uc proxy: an administrator sees all of them", len(uc_router._filter_read("tables", "", listing, owner.principal)["tables"]) == 2)
    try:
        uc_router._filter_read("tables", f"{cat}.main.ana_t", {"name": "ana_t"}, bob.principal)
        hidden = False
    except HTTPException as e:
        hidden = e.status_code == 404
    check("uc proxy: a table the person may not see answers 404", hidden)

    # ----------------------------------------------------------------------------------------------------- a read-only role keeps its own Recents and Favorites
    vic = Person("vic@example.com", "Viewer")
    grant(T, "vic@example.com", "READ METADATA")
    check("read-only: opening an object it may see records it in Recents", code(vic.call("POST", "/api/catalog/recents", json={"fqn": T})) == 200)
    check("read-only: starring it works", code(vic.call("PUT", "/api/catalog/favorites", json={"fqn": T})) == 200)
    check("read-only: and unstarring", code(vic.call("DELETE", "/api/catalog/favorites", params={"fqn": T})) == 200)
    check("read-only: Recents and Favorites still name only objects it may see", code(vic.call("POST", "/api/catalog/recents", json={"fqn": f"{cat}.main.ana_t"})) == 403)
    check("read-only: any other change is still refused", code(vic.call("POST", "/api/catalog/schemas", json={"catalog": cat, "name": "vic_s"})) == 403)

    # ----------------------------------------------------------------------------------------------------- open mode
    data_access.set_mode("open")
    check("open: an object nobody granted is readable by every member", code(bob.sql(f"select * from {cat}.main.ana_t")) == 200)
    check("open: a grant closes the table to everyone it does not name (usage is a grants-mode rule)", code(ana.sql(f"select * from {SC}.later")) == 403)
    data_access.set_mode("grants")

    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
