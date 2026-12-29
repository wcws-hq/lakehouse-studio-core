#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check of the information_schema views DuckDB lacks, with real users, through the real app. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_catalog_infoschema.py

Runs in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled, in `grants` mode and in `open` mode.
What it pins (Databricks: sql-ref-information-schema and one page per view):

  columns      catalogs, catalog_privileges, schema_privileges, table_privileges, volumes, volume_privileges and routines have Databricks' column names in its order
  visibility   a person sees the catalogs, volumes and routines they may see, as `information_schema.tables` does: an administrator everything, a person with one grant
               only what that grant reaches, a person with no grant nothing (grants mode); every member everything not restricted (open mode)
  privileges   the owner and administrators see every grant on an object, anyone else only grants made to them, a group of theirs or `account users`; a grant on a catalog
               or schema is a row of every object below it with `inherited_from` naming it
  SQL          aliases, joins with information_schema.tables, `system.` and `<catalog>.` qualification, WHERE, and a repeat of the same statement gives the same rows;
               a bad column is a clean 400; the refused catalog listings stay refused
"""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-infoschema-")
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access, passwords, store  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
failures: list[str] = []

PRIV = ["grantor", "grantee"]
TAIL = ["privilege_type", "is_grantable", "inherited_from"]
COLUMNS = {
    "catalogs": ["catalog_name", "catalog_owner", "comment", "created", "created_by", "last_altered", "last_altered_by"],
    "catalog_privileges": [*PRIV, "catalog_name", *TAIL],
    "schema_privileges": [*PRIV, "catalog_name", "schema_name", *TAIL],
    "table_privileges": [*PRIV, "table_catalog", "table_schema", "table_name", *TAIL],
    "volumes": ["volume_catalog", "volume_schema", "volume_name", "volume_type", "volume_owner", "comment", "created", "created_by", "last_altered", "last_altered_by", "storage_location"],
    "volume_privileges": [*PRIV, "volume_catalog", "volume_schema", "volume_name", *TAIL],
    "routines": ["specific_catalog", "specific_schema", "specific_name", "routine_catalog", "routine_schema", "routine_name", "routine_type", "data_type", "full_data_type",
                 "character_maximum_length", "character_octet_length", "numeric_precision", "numeric_precision_radix", "numeric_scale", "datetime_precision", "interval_type",
                 "interval_precision", "maximum_cardinality", "routine_body", "routine_definition", "external_name", "external_language", "parameter_style", "is_deterministic",
                 "sql_data_access", "is_null_call", "sql_path", "security_type", "as_locator", "comment", "created", "created_by", "last_altered", "last_altered_by"],
}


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
        assert r.status_code == 200, f"{statement}: {r.status_code} {r.text[:300]}"
        return r.json()["rows"]

    def columns(self, statement: str) -> list[str]:
        r = self.sql(statement)
        assert r.status_code == 200, f"{statement}: {r.status_code} {r.text[:300]}"
        return [c["name"] if isinstance(c, dict) else c for c in r.json()["columns"]]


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
    cat = owner.rows("select current_database()")[0][0]
    names = {"ana": ana.name, "bob": bob.name}

    for st in (f"create schema {cat}.sales", f"create schema {cat}.hr", f"create table {cat}.sales.orders as select 1 id", f"create table {cat}.sales.later as select 2 x",
               f"create table {cat}.hr.pay as select 3 y", f"create macro {cat}.sales.plus_one(x) as x + 1"):
        assert owner.sql(st).status_code == 200, st
    for schema in ("sales", "hr"):
        assert owner.call("POST", "/api/catalog/volumes", json={"catalog": cat, "schema_name": schema, "name": "docs"}).status_code == 200

    def grant(fqn: str, who: str, *privileges: str) -> Any:
        r = owner.call("POST", "/api/catalog/grants", json={"fqn": fqn, "principals": [names.get(who, who)], "privileges": list(privileges)})
        assert r.status_code == 200, say(r)
        return r

    # ----------------------------------------------------------------------------------------------------- column names
    for view, expected in COLUMNS.items():
        got = owner.columns(f"select * from information_schema.{view}")
        check(f"columns: {view} has Databricks' column names in order", got == expected, f"{got}")
    check("columns: the same through system.information_schema", owner.columns("select * from system.information_schema.catalogs") == COLUMNS["catalogs"])

    # ----------------------------------------------------------------------------------------------------- grants mode
    nobody = Person("nobody@example.com", "Analyst")
    check("grants: a person with no grant at all sees no catalog, schema, volume, routine or privilege row (the `system` catalog, which holds the lineage tables, is for every catalog reader)",
          all(nobody.rows(f"select * from information_schema.{v}" + (" where catalog_name <> 'system'" if v == "catalogs" else "")) == [] for v in COLUMNS)
          and nobody.rows("select catalog_name from information_schema.catalogs") == [["system"]])
    grant(cat, "ana", "USE CATALOG")
    grant(f"{cat}.sales", "ana", "USE SCHEMA", "CREATE TABLE", "SELECT")
    grant(f"{cat}.sales.orders", "ana", "SELECT")
    grant(f"{cat}.sales.docs", "ana", "READ VOLUME")
    grant(f"{cat}.sales.orders", "bob", "SELECT")
    grant(f"{cat}.sales.orders", "account users", "APPLY TAG")
    # bob holds SELECT on orders but neither usage privilege: nothing is open to him
    TP = "select table_schema, table_name, grantee, privilege_type, is_grantable, inherited_from from information_schema.table_privileges order by 1, 2, 3, 4"

    cats = owner.rows("select catalog_name, catalog_owner from information_schema.catalogs where catalog_name <> 'system'")  # the owner holds audit.read, so `system` is listed too (check_system_tables.py)
    check("grants: the owner sees the catalog with its owner", [r[0] for r in cats] == [cat] and cats[0][1], str(cats))
    tp = owner.rows(TP)
    check("grants: the owner sees every grant on tables", {(r[1], r[2], r[3]) for r in tp} >= {("orders", ana.name, "SELECT"), ("orders", bob.name, "SELECT"), ("orders", "account users", "APPLY TAG")}, str(tp))
    check("grants: is_grantable is always NO", {r[4] for r in tp} == {"NO"})
    check("grants: a direct table grant has inherited_from NONE, a schema grant names the schema and usage privileges are not inherited by tables", ("orders", ana.name, "SELECT", "NONE") in {(r[1], r[2], r[3], r[5]) for r in tp}
          and ("later", ana.name, "SELECT", f"{cat}.sales") in {(r[1], r[2], r[3], r[5]) for r in tp}
          and not any(r[3] in ("USE CATALOG", "USE SCHEMA", "CREATE TABLE") for r in tp))
    check("grants: the owner sees the schemas' and catalog's grants", {(r[0], r[1]) for r in owner.rows("select grantee, privilege_type from information_schema.schema_privileges where schema_name = 'sales'")} >= {(ana.name, "USE SCHEMA"), (ana.name, "CREATE TABLE")}
          and (ana.name, "USE CATALOG") in {(r[0], r[1]) for r in owner.rows("select grantee, privilege_type from information_schema.catalog_privileges")})
    check("grants: the owner sees both volumes and the routine", {r[1] for r in owner.rows("select volume_schema, volume_name from information_schema.volumes")} == {"docs"}
          and len(owner.rows("select * from information_schema.volumes")) == 2 and [r[0] for r in owner.rows("select routine_name from information_schema.routines")] == ["plus_one"])
    check("grants: the owner sees the routine's definition", owner.rows("select routine_definition from information_schema.routines")[0][0])

    # ana: one catalog, schema sales through USE SCHEMA, the table she was granted, her volume
    check("grants: ana sees the catalog", [r[0] for r in ana.rows("select catalog_name from information_schema.catalogs where catalog_name <> 'system'")] == [cat])  # a catalog reader also sees `system` (its lineage tables, check_lineage_tables.py)
    atp = ana.rows(TP)
    check("grants: ana sees only grants made to her or to account users", {r[2] for r in atp} <= {ana.name, "account users"} and any(r[2] == ana.name for r in atp), str(atp))
    check("grants: ana sees none of bob's grants and nothing of the hr schema", not any(r[2] == bob.name or r[0] == "hr" for r in atp))
    check("grants: ana sees her direct SELECT", ("orders", ana.name, "SELECT") in {(r[1], r[2], r[3]) for r in atp})
    check("grants: ana sees only the schema she may see", {r[0] for r in ana.rows("select schema_name from information_schema.schema_privileges")} == {"sales"})
    check("grants: ana sees the sales volume and its grant, not hr's", [r[0] for r in ana.rows("select volume_schema from information_schema.volumes")] == ["sales"]
          and [(r[0], r[1]) for r in ana.rows("select grantee, privilege_type from information_schema.volume_privileges where volume_name = 'docs' and inherited_from is null")] == [(ana.name, "READ VOLUME")])
    rt = ana.rows("select routine_name, routine_definition from information_schema.routines")
    check("grants: ana sees the routine in a schema she may see, without its definition", len(rt) == 1 and rt[0][0] == "plus_one" and rt[0][1] is None, str(rt))

    # bob: a SELECT grant without usage reaches nothing
    check("grants: bob's SELECT inside sales makes the catalog and sales visible, as in information_schema.tables, and hr stays hidden",
          [r[0] for r in bob.rows("select catalog_name from information_schema.catalogs where catalog_name <> 'system'")] == [cat]
          and [r[0] for r in bob.rows("select volume_schema from information_schema.volumes")] == ["sales"])
    check("grants: bob sees only his own and account users' table grants, and no schema or volume grants",
          {r[2] for r in bob.rows(TP)} == {bob.name, "account users"} and bob.rows("select * from information_schema.schema_privileges") == []
          and bob.rows("select * from information_schema.volume_privileges") == [])

    # SQL forms
    check("sql: alias and WHERE", ana.rows(f"select p.privilege_type from information_schema.table_privileges as p where p.table_name = 'orders' and p.grantee = '{ana.name}' and p.inherited_from = 'NONE'") == [["SELECT"]])
    joined = ana.rows("select t.table_name, p.privilege_type from information_schema.tables t join information_schema.table_privileges p "
                      "on p.table_catalog = t.table_catalog and p.table_schema = t.table_schema and p.table_name = t.table_name where t.table_schema = 'sales' and p.inherited_from = 'NONE' order by 1, 2")
    check("sql: a join with information_schema.tables", ["orders", "SELECT"] in joined and all(r[0] == "orders" for r in joined), str(joined))
    check("sql: a join of two new views", ana.rows("select count(*) from information_schema.catalogs c join information_schema.catalog_privileges p on p.catalog_name = c.catalog_name")[0][0] >= 1)
    check("sql: a catalog's own information_schema describes that catalog", [r[0] for r in ana.rows(f"select catalog_name from {cat}.information_schema.catalogs")] == [cat])
    check("sql: in a CTE and a subquery", ana.rows("with c as (select catalog_name from information_schema.catalogs) select count(*) from c where catalog_name in (select catalog_name from information_schema.catalog_privileges)")[0][0] == 1)
    check("sql: a repeat gives the same rows", ana.rows(TP) == atp and owner.rows(TP) == tp)
    r = ana.sql("select nosuch from information_schema.table_privileges")
    check("sql: a column that does not exist is a 400", r.status_code == 400, f"{r.status_code} {say(r)}")
    r = ana.sql("select * from pragma_database_list()")
    check("sql: the refused catalog listings stay refused", r.status_code == 403, f"{r.status_code}")
    check("sql: tables is still filtered", all(row[0] != "pay" for row in ana.rows("select table_name from information_schema.tables where table_schema in ('sales', 'hr')")))

    # READ METADATA and MANAGE show every grant and the routine definition, ALL PRIVILEGES does not imply either
    rmd, mgr, allp = Person("rmd@example.com", "Analyst"), Person("mgr@example.com", "Analyst"), Person("allp@example.com", "Analyst")
    r = owner.sql(f"GRANT READ METADATA ON SCHEMA {cat}.sales TO `{rmd.name}`")
    check("metadata: GRANT READ METADATA runs over SQL", r.status_code == 200, say(r))
    for who in ("rmd@example.com", "mgr@example.com", "allp@example.com"):  # holding a privilege on an object needs usage of its containers
        grant(cat, who, "USE CATALOG")
        grant(f"{cat}.sales", who, "USE SCHEMA")
    grant(f"{cat}.sales", "mgr@example.com", "MANAGE")
    grant(f"{cat}.sales", "allp@example.com", "ALL PRIVILEGES")
    got = {(r[1], r[2], r[3]) for r in rmd.rows(TP)}
    check("metadata: a READ METADATA holder sees every principal's table grants, including their own READ METADATA row",
          {("orders", ana.name, "SELECT"), ("orders", bob.name, "SELECT"), ("orders", rmd.name, "READ METADATA")} <= got, str(got))
    check("metadata: and every schema grant", {(r[0], r[1]) for r in rmd.rows("select grantee, privilege_type from information_schema.schema_privileges where schema_name = 'sales'")}
          >= {(ana.name, "USE SCHEMA"), (rmd.name, "READ METADATA")})
    check("metadata: and the routine definition", rmd.rows("select routine_definition from information_schema.routines where routine_name = 'plus_one'")[0][0])
    check("metadata: MANAGE sees every grant and the routine definition too", {r[2] for r in mgr.rows(TP)} >= {ana.name, bob.name}
          and mgr.rows("select routine_definition from information_schema.routines where routine_name = 'plus_one'")[0][0])
    arows = allp.rows(TP)
    check("metadata: ALL PRIVILEGES does not imply READ METADATA: only their own rows and no routine definition", {r[2] for r in arows} <= {allp.name, "account users"}
          and allp.rows("select routine_definition from information_schema.routines where routine_name = 'plus_one'")[0][0] is None, str({r[2] for r in arows}))

    # ----------------------------------------------------------------------------------------------------- open mode
    data_access.set_mode("open")
    check("open: bob sees the catalog and every volume and routine", [r[0] for r in bob.rows("select catalog_name from information_schema.catalogs where catalog_name <> 'system'")] == [cat]
          and len(bob.rows("select * from information_schema.volumes")) == 2 and len(bob.rows("select * from information_schema.routines")) == 1)
    check("open: bob sees only his own grant rows", {r[2] for r in bob.rows(TP)} <= {bob.name, "account users"} and any(r[2] == bob.name for r in bob.rows(TP)))
    check("open: ana still sees none of bob's rows", not any(r[2] == bob.name for r in ana.rows(TP)))
    check("open: the owner still sees every grant", {r[2] for r in owner.rows(TP)} >= {ana.name, bob.name})
    check("open: a repeat gives the same rows", bob.rows(TP) == bob.rows(TP))
    data_access.set_mode("grants")

    # a revoke is a change the next statement shows
    r = owner.call("POST", "/api/catalog/grants/revoke", json={"fqn": f"{cat}.sales.orders", "grants": [{"principal": ana.name, "privilege": "SELECT"}]})
    assert r.status_code == 200, say(r)
    after = {(r[1], r[2], r[3], r[5]) for r in ana.rows(TP)}
    check("grants: after a revoke the direct row is gone and the inherited one stays", ("orders", ana.name, "SELECT", "NONE") not in after and ("orders", ana.name, "SELECT", f"{cat}.sales") in after)

    print(f"\n{len(failures)} failure(s)" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
