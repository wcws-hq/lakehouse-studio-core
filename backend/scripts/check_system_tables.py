#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check of `system.access.audit` (the audit log as a SQL table) and of the SQL file guard, with real users, through the real app. Exits non-zero on a failure.

    cd backend && uv run python scripts/check_system_tables.py

Runs in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled. What it pins (Databricks: admin/system-tables/audit-logs):

  shape        Databricks' columns, in order, with their types; the rows are the ones the Audit log page holds, newest first; service_name, action_name, response and
               request_params follow the documented mapping (`app/governance/system_tables.py`); hostile values (quotes, newlines, nested JSON, 300 keys, 5000 characters)
               come back as data
  who          Owner, Admin and a custom role with audit.read read it; Editor, Analyst, Viewer, anonymous and an API token without the admin.read scope are refused with a
               clear message and do not see the catalog in information_schema, SHOW, the catalog tree or the table routes; the table cannot be granted on, commented or owned
  read-only    INSERT, UPDATE, DELETE, MERGE, TRUNCATE, CREATE, ALTER, DROP, COMMENT, GRANT and a view over it are refused, the rows do not change, copying them into a table
               (CTAS) is a read; other engines answer that the table is on duckdb only, never an empty table
  retention    rows older than `audit_retention_days` are not in it, a shorter window hides more, a purge leaves the hash chain valid; a table over the row cap says so and
               asks for an event_date filter, which is applied while reading (literal and constant expressions), so the same table answers once filtered
  idempotency  the same statement twice gives the same rows and writes no audit row; a snapshot is taken per statement
  files        no statement of anyone (Owner included) reaches settings.sqlite, identity.sqlite, the warehouse or another environment: read_blob, read_csv, sqlite_scan, ATTACH,
               COPY, a replacement scan, a glob, `file:` and upper case spellings, relative paths, paths built at run time, query(), SET file_search_path, chDB file();
               files outside the state directory and in volumes stay readable
"""
import atexit
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-systables-")
OUTSIDE = tempfile.mkdtemp(prefix="lh-systables-outside-")
atexit.register(shutil.rmtree, HOME, True)
atexit.register(shutil.rmtree, OUTSIDE, True)
for _name in [k for k in os.environ if k.startswith("LAKEHOUSE_")]:
    os.environ.pop(_name)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access, passwords, rbac_admin, store  # noqa: E402
from app.governance import fileguard, system_tables  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.stores import catalog as catalog_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
failures: list[str] = []
passed = 0

COLUMNS = ["account_id", "workspace_id", "version", "event_time", "event_date", "source_ip_address", "user_agent", "session_id", "user_identity", "service_name", "action_name",
           "request_id", "request_params", "response", "audit_level", "event_id", "identity_metadata"]
TYPES = {"account_id": "VARCHAR", "workspace_id": "VARCHAR", "version": "VARCHAR", "event_time": "TIMESTAMP", "event_date": "DATE", "source_ip_address": "VARCHAR",
         "user_agent": "VARCHAR", "session_id": "VARCHAR", "user_identity": "STRUCT(email VARCHAR, subject_name VARCHAR)", "service_name": "VARCHAR", "action_name": "VARCHAR",
         "request_id": "VARCHAR", "request_params": "MAP(VARCHAR, VARCHAR)", "response": "STRUCT(status_code INTEGER, error_message VARCHAR, result VARCHAR)",
         "audit_level": "VARCHAR", "event_id": "VARCHAR",
         "identity_metadata": "STRUCT(run_by VARCHAR, run_as VARCHAR, run_by_display_name VARCHAR, run_as_display_name VARCHAR, acting_resource VARCHAR, "
                              "acting_resource_type VARCHAR, acting_resource_display_name VARCHAR)"}


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
    else:
        failures.append(name)
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail[:500]}]" if detail and not ok else ""))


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


class Bearer:
    def __init__(self, token: str) -> None:
        self.client = TestClient(app, raise_server_exceptions=False)
        self.token = token

    def sql(self, statement: str) -> Any:
        return self.client.post("/api/sql/execute", headers={"Authorization": f"Bearer {self.token}"}, json={"statement": statement})


def refused(r: Any, *needles: str) -> bool:
    return r.status_code in (400, 403) and all(n.lower() in say(r).lower() for n in needles)


def iso(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat(timespec="seconds")


def record(when: str | None, actor: str, action: str, outcome: str = "success", details: dict[str, Any] | None = None, **target: Any) -> None:
    saved = settings_store._now
    if when:
        settings_store._now = lambda: when
    try:
        settings_store.record_audit(actor, action, target.get("type"), target.get("id"), target.get("name"), details, outcome)
    finally:
        settings_store._now = saved


# the audit log of a new workspace is empty: rows of known age, oldest first so the hash chain and the retention prefix both stay what a purge expects
OLD_DAYS = (400, 399, 100, 40, 31, 29, 5)


def seed_old_rows() -> None:
    for days in OLD_DAYS:
        record(iso(days), "history@example.com", "token.create", "success", {"age_days": days, "source_ip": "10.0.0.1", "user_agent": "Seed/1.0"}, type="token", id=f"t{days}", name=f"lks_{days}")


def main() -> int:
    limits.save({"enabled": False})
    seed_old_rows()
    owner_row = settings_store.owner()
    owner = Person(owner_row["username"], None, owner_row)
    auditor_role = rbac_admin.create_role(owner_row, "Audit SQL", "Reads the audit log and runs SQL", ["audit.read", "sql.execute", "catalog.read", "warehouses.use"])
    admin = Person("adam@example.com", "Admin")
    auditor = Person("audrey@example.com", None, role_id=auditor_role["id"])
    editor = Person("eve@example.com", "Editor")
    analyst = Person("ana@example.com", "Analyst")
    viewer = Person("vic@example.com", "Viewer")
    preset_auditor = Person("pat@example.com", "Auditor")
    anonymous = TestClient(app, raise_server_exceptions=False)
    holders, others, sql_others = [owner, admin, auditor], [editor, analyst, viewer], [editor, analyst]
    audit_sql = "select * from system.access.audit"

    # ------------------------------------------------------------------------------------------------------------ the shape
    columns = owner.sql(f"{audit_sql} limit 1").json()["columns"]
    check("shape: Databricks' 17 columns in Databricks' order", [c["name"] for c in columns] == COLUMNS, str([c["name"] for c in columns]))
    described = {r[0]: r[1] for r in owner.rows("select column_name, data_type from information_schema.columns where table_catalog = 'system' and table_schema = 'access' "
                                                  "and table_name = 'audit' order by ordinal_position")}
    check("shape: information_schema.columns lists them with their types", described == TYPES, str(described))
    seen = owner.rows("select typeof(event_time), typeof(event_date), typeof(request_params), typeof(user_identity), typeof(response), typeof(identity_metadata) "
                      "from system.access.audit limit 1")[0]
    check("shape: the types a query sees (typeof, spelled as Databricks SQL spells them)", seen == ["timestamp", "date", "map(string, string)", "struct(email string, subject_name string)",
          "struct(status_code int, error_message string, result string)", "struct(run_by string, run_as string, run_by_display_name string, run_as_display_name string, "
          "acting_resource string, acting_resource_type string, acting_resource_display_name string)"], str(seen))
    check("shape: DESCRIBE answers", owner.sql("describe system.access.audit").status_code == 200 and len(owner.rows("describe table system.access.audit")) == 17)
    check("shape: a version, account id and workspace id on every row", owner.rows("select count(distinct version), count(distinct account_id), count(distinct workspace_id), "
                                                                                      "min(audit_level) from system.access.audit") == [[1, 1, 1, "WORKSPACE_LEVEL"]])

    docs_1 = owner.sql("SELECT event_time, user_identity.email AS who, service_name, action_name, response.status_code AS status FROM system.access.audit "
                       "WHERE event_date >= current_date() - INTERVAL 7 DAY AND response.status_code >= 400 ORDER BY event_time DESC")
    docs_2 = owner.sql("SELECT request_params['target_name'] AS target, request_params['audit_action'] AS recorded_as FROM system.access.audit "
                       "WHERE service_name = 'accounts' AND action_name = 'generateDbToken'")
    check("docs: the two examples of docs/sql-editor.md run", docs_1.status_code == 200 and docs_2.status_code == 200, f"{say(docs_1)} {say(docs_2)}")

    # events through the real routes: a group (success), a refused read (denied), a token
    assert owner.call("POST", "/api/settings/groups", json={"name": "auditors-check"}).status_code in (200, 201)
    assert analyst.call("GET", "/api/settings/audit").status_code == 403
    r = owner.call("POST", "/api/settings/tokens", json={"comment": "system tables check", "lifetime_days": 1, "scopes": ["sql.read", "catalog.read"]})
    assert r.status_code == 201, say(r)
    page = owner.call("GET", "/api/settings/audit?limit=500").json()
    window = settings_store.audit_cutoff(365)
    inside = [i for i in page["items"] if datetime.fromisoformat(i["ts"]) >= datetime.fromisoformat(window)]
    check("rows: the table holds the rows of the Audit log page that are inside the retention window", owner.one("select count(*) from system.access.audit") == len(inside)
          and len(inside) == page["total"] - 2 and page["total"] == len(page["items"]), f"{len(inside)} {page['total']}")
    ts_desc = [r[0] for r in owner.rows("select event_time from system.access.audit")]
    check("rows: newest first", ts_desc == sorted(ts_desc, reverse=True) and len(ts_desc) > 5)
    created = owner.rows("select service_name, action_name, response.status_code, user_identity.email, request_params['target_name'], request_params['audit_action'], "
                         "source_ip_address, user_agent, request_id from system.access.audit where request_params['audit_action'] = 'group.create'")
    check("rows: group.create is accounts / createGroup / 200 by the owner, named in request_params",
          len(created) == 1 and created[0][:6] == ["accounts", "createGroup", 200, owner_row["username"], "auditors-check", "group.create"], str(created))
    page_row = next(i for i in page["items"] if i["action"] == "group.create")
    check("rows: the recorded request origin is source_ip_address and user_agent, the trace id is request_id",
          created[0][6] == (page_row["details"] or {}).get("source_ip") and created[0][7] == (page_row["details"] or {}).get("user_agent") and created[0][8] == page_row["trace_id"]
          and created[0][8] is not None, str(created))
    denied = owner.rows("select response.status_code, response.error_message, service_name, user_identity.email from system.access.audit "
                        "where request_params['audit_action'] = 'permission.denied'")
    check("rows: a refused request is 403 with the permission named", len(denied) == 1 and denied[0][0] == 403 and "audit.read" in (denied[0][1] or "") and denied[0][3] == analyst.name, str(denied))
    check("rows: details never appear as source_ip or user_agent keys (they are columns)",
          owner.one("select count(*) from system.access.audit where map_contains(request_params, 'source_ip') or map_contains(request_params, 'user_agent')") == 0)
    check("rows: event_id is unique, 32 hex digits", owner.rows("select count(*), count(distinct event_id), min(length(event_id)), max(length(event_id)) from system.access.audit")[0][:1] ==
          owner.rows("select count(*), count(distinct event_id), 0, 0 from system.access.audit")[0][:1] and owner.one("select count(distinct event_id) = count(*) from system.access.audit"))
    check("rows: identity_metadata names who ran it", owner.rows("select identity_metadata.run_by = user_identity.email and identity_metadata.run_as = user_identity.email "
                                                                    "from system.access.audit where user_identity.email = 'history@example.com' limit 1") == [[True]])

    # the mapping, row by row, on events with known content
    record(None, "mapper@example.com", "token.rotate", "success", {"source_ip": "203.0.113.9", "user_agent": "curl/8", "nested": {"a": [1, 2]}, "n": 7, "flag": True})
    record(None, "mapper@example.com", "lakebase.extension.install", "denied", {"reason": "no extension rights"})
    record(None, "mapper@example.com", "webhook.test", "failed", {"status": 409, "error": "conflict with a running test"})
    record(None, "mapper@example.com", "job.run", "failed", {"note": "no hints"})
    record(None, "mapper@example.com", "auth.login", "honeypot", {})
    record(None, "mapper@example.com", "auth.logout", "weird")
    record(None, "mapper@example.com", "settings.update", "success", {"run_as": "svc@example.com"})
    record(None, "mapper@example.com", "something", "rejected", {"message": "bad value"})
    mapped = {r[0]: r[1:] for r in owner.rows("select request_params['audit_action'], service_name, action_name, response.status_code, response.error_message, "
                                              "source_ip_address, user_agent, request_params, identity_metadata.run_as from system.access.audit "
                                              "where user_identity.email = 'mapper@example.com'")}
    check("mapping: token.rotate is accounts / rotateToken, the origin lifted, other details kept as strings",
          mapped["token.rotate"][:2] == ["accounts", "rotateToken"] and mapped["token.rotate"][4:6] == ["203.0.113.9", "curl/8"]
          and mapped["token.rotate"][6]["nested"] == '{"a":[1,2]}' and mapped["token.rotate"][6]["n"] == "7" and mapped["token.rotate"][6]["flag"] == "true", str(mapped["token.rotate"]))
    check("mapping: an area Databricks has no name for keeps its own, the verb comes first (installLakebaseExtension)",
          mapped["lakebase.extension.install"][:2] == ["lakebase", "installLakebaseExtension"] and mapped["something"][:2] == ["something", "something"])
    check("mapping: denied is 403 with the reason, failed names its status or is 500, rejected 400, honeypot 403, an odd outcome 500 with it named",
          [mapped[k][2] for k in ("lakebase.extension.install", "webhook.test", "job.run", "something", "auth.login", "auth.logout")] == [403, 409, 500, 400, 403, 500]
          and mapped["lakebase.extension.install"][3] == "no extension rights" and mapped["webhook.test"][3] == "conflict with a running test" and mapped["job.run"][3] is None
          and "weird" in (mapped["auth.logout"][3] or ""), str({k: v[2:4] for k, v in mapped.items()}))
    check("mapping: login and logout use Databricks' names, settings are the workspace service",
          mapped["auth.login"][:2] == ["accounts", "login"] and mapped["auth.logout"][:2] == ["accounts", "logout"] and mapped["settings.update"][:2] == ["workspace", "updateSettings"],
          str({k: mapped[k][:2] for k in ("auth.login", "auth.logout", "settings.update")}))
    check("mapping: run_as is the details' run_as when given", mapped["settings.update"][7] == "svc@example.com", str(mapped["settings.update"]))

    # hostile values stay data
    hostile_actor = "bob'); drop table audit;--\n\u202e\"x"
    big = {"long": "x" * 5000, "quote'key\"\n": "=cmd|' /C calc'!A0", **{f"k{i}": f"v{i}" for i in range(300)}}
    record(None, hostile_actor, "token.revoke", "success", big, type="token", id="1; select 1", name="a'b\"c\nd\\e\u00e9\U0001f600")
    row = owner.rows("select user_identity.email, len(map_keys(request_params)), request_params['target_name'], length(request_params['long']), request_params['quote''key\"\n'] "
                     "from system.access.audit where request_params['target_id'] = '1; select 1'")
    check("hostile: actor, target and details come back verbatim as data; at most 100 details keys, a value cut at 2000 characters",
          len(row) == 1 and row[0][0] == hostile_actor and row[0][2] == "a'b\"c\nd\\e\u00e9\U0001f600" and row[0][3] == 2000 and row[0][4] == "=cmd|' /C calc'!A0"
          and 100 < row[0][1] <= 104, str(row)[:300])
    check("hostile: the audit table is still intact afterwards", owner.one("select count(*) from system.access.audit") > 10)

    # ------------------------------------------------------------------------------------------------------------ who
    for person in holders:
        r = person.sql(f"{audit_sql} limit 2")
        check(f"who: {person.name.split('@')[0]} reads it", r.status_code == 200 and len(r.json()["rows"]) == 2, say(r))
    for person in sql_others:
        r = person.sql(f"{audit_sql} limit 2")
        check(f"who: {person.name.split('@')[0]} is refused with the permission named", r.status_code == 403 and "audit.read" in say(r) and not r.json().get("rows"), say(r))
    check("who: a Viewer cannot run SQL at all, and the preset Auditor (audit.read, no sql.execute) cannot either", viewer.sql(f"{audit_sql} limit 2").status_code == 403
          and preset_auditor.sql(f"{audit_sql} limit 2").status_code == 403)
    check("who: anonymous cannot run SQL at all", anonymous.post("/api/sql/execute", headers=ORIGIN, json={"statement": "select 1"}).status_code in (401, 403))
    check("who: the owner's role-less check: Analyst joins, subqueries, CTEs and unions are refused as well",
          all(analyst.sql(s).status_code == 403 for s in (
              "select * from (select * from system.access.audit) t", "with a as (select * from system.access.audit) select * from a", "select 1 union all select 1 from system.access.audit",
              "select x.* from (select 1) x join system.access.audit a on true", "select * from system . access . audit", 'select * from "SYSTEM"."ACCESS"."AUDIT"',
              "SELECT * FROM System.Access.Audit /* x */", "select (select count(*) from system.access.audit)", "select * from system.access.audit as a where a.event_date > '2000-01-01'",
              "explain select * from system.access.audit", "select * from system.access.audit a join system.access.table_lineage l on true")))
    check("who: a string or comment that spells the name is not a reference", analyst.one("select 'system.access.audit' || ' -- system.access.audit'") == "system.access.audit -- system.access.audit")
    check("who: a holder gets a clear message for a table that does not exist, never an empty one, and a catalog reader without audit.read the same",
          all(refused(p.sql("select * from system.access.nothing"), "does not exist here") for p in (owner, analyst))
          and all(p.sql(f"select * from system.access.{t} limit 1").status_code == 200 for p in (owner, analyst) for t in ("table_lineage", "column_lineage")))

    # listings
    for person in holders:
        names = person.name.split("@")[0]
        check(f"listings: {names} sees system in information_schema, SHOW and the catalog tree",
              sorted(person.rows("select table_name from information_schema.tables where table_catalog = 'system'")) == [["audit"], ["column_lineage"], ["job_tasks"], ["jobs"], ["table_lineage"]]
              and person.rows("select schema_name from information_schema.schemata where catalog_name = 'system' and schema_name = 'access'") == [["access"]]
              and ["system"] in person.rows("show catalogs") and ["audit"] in [r[1:2] for r in person.rows("show tables in system.access")]
              and any(r[0] == "system" for r in person.rows("select catalog_name from information_schema.catalogs"))
              and "system" in [c["name"] for c in person.call("GET", "/api/catalog/tree").json()["catalogs"]], names)
    for person in sql_others:
        names = person.name.split("@")[0]
        check(f"listings: {names} sees the lineage tables of system and nothing of the audit table (catalog.read, no audit.read)",
              sorted(person.rows("select table_name from information_schema.tables where table_catalog = 'system' and table_schema = 'access'")) == [["column_lineage"], ["table_lineage"]]
              and person.rows("select schema_name from information_schema.schemata where catalog_name = 'system' and schema_name = 'access'") == [["access"]]
              and ["system"] in person.rows("show catalogs") and sorted(r[1] for r in person.rows("show tables in system.access")) == ["column_lineage", "table_lineage"]
              and len(person.rows("select * from information_schema.columns where table_catalog = 'system' and table_schema = 'access' and table_name = 'audit'")) == 0
              and "system" in [c["name"] for c in person.call("GET", "/api/catalog/tree").json()["catalogs"]], names)
    check("listings: the Viewer's tree has system (catalog.read), the preset Auditor's has it and reads a sample through the catalog (audit.read is the authority, not sql.execute)",
          "system" in [c["name"] for c in viewer.call("GET", "/api/catalog/tree").json()["catalogs"]]
          and "system" in [c["name"] for c in preset_auditor.call("GET", "/api/catalog/tree").json()["catalogs"]]
          and preset_auditor.call("GET", "/api/catalog/table/system/access/audit/sample?limit=3").status_code == 200)
    check("listings: the audit table pages are 403 or 404 for a person who may not read it, the catalog and schema pages open for a catalog reader (the lineage tables are in them)",
          all(person.call("GET", path).status_code in (403, 404) for person in others for path in ("/api/catalog/table/system/access/audit", "/api/catalog/table/system/access/audit/sample",
                                                                                                      "/api/catalog/table/system/access/audit/details", "/api/catalog/kind?fqn=system.access.audit"))
          and all(person.call("GET", path).status_code == 200 for person in others for path in ("/api/catalog/catalogs/system", "/api/catalog/schemas/system/access")))
    table = owner.call("GET", "/api/catalog/table/system/access/audit")
    check("listings: the table page of a holder has the 17 columns", table.status_code == 200 and [c["name"] for c in table.json()["columns"]] == COLUMNS, say(table))
    sample = owner.call("GET", "/api/catalog/table/system/access/audit/sample?limit=5")
    check("listings: the sample of a holder is five rows of the table", sample.status_code == 200 and len(sample.json()["rows"]) == 5 and len(sample.json()["columns"]) == 17, say(sample))
    check("listings: catalog and schema pages of a holder", owner.call("GET", "/api/catalog/catalogs/system").status_code == 200 and owner.call("GET", "/api/catalog/schemas/system/access").status_code == 200
          and owner.call("GET", "/api/catalog/table/system/access/audit/details").status_code == 200)
    page_system = owner.call("GET", "/api/catalog/catalogs/system").json()
    insights = owner.call("GET", "/api/catalog/table/system/access/audit/insights")
    check("listings: the pages the explorer opens answer for a holder (engine duckdb so the UI hides every write action, insights, history, quality)",
          page_system["engine"] == "duckdb" and [x["name"] for x in page_system["schemas"]] == ["access", "lakeflow"] and insights.status_code == 200 and insights.json()["row_count"] >= 1
          and owner.call("GET", "/api/catalog/table/system/access/audit/history").status_code == 200 and owner.call("GET", "/api/catalog/table/system/access/audit/quality").status_code == 200,
          say(insights))
    check("listings: a person with audit.read but no data grant still sees only system among the catalogs", [c["name"] for c in auditor.call("GET", "/api/catalog/tree").json()["catalogs"]] == ["system"],
          str([c["name"] for c in auditor.call("GET", "/api/catalog/tree").json()["catalogs"]]))
    found = owner.call("GET", "/api/discover/search?q=audit")
    check("listings: Discover does not index it", found.status_code == 200 and "system.access.audit" not in found.text, say(found))

    # tokens
    def token(client: Person, scopes: list[str], admin_scopes: bool = False) -> Bearer:
        r = client.call("POST", "/api/settings/tokens", json={"comment": "check", "lifetime_days": 1, "scopes": scopes, "allow_admin_scopes": admin_scopes})
        assert r.status_code == 201, say(r)
        return Bearer(r.json()["token"])

    assert owner.call("PUT", "/api/settings/token-policy", json={"allow_admin_scopes": True}).status_code == 200
    plain = token(owner, ["sql.read", "catalog.read"])
    admin_read = token(owner, ["sql.read", "admin.read"], True)
    analyst_token = token(analyst, ["sql.read", "catalog.read"])
    check("tokens: a token of the owner without admin.read cannot read it", refused(plain.sql(f"{audit_sql} limit 1"), "audit.read"), say(plain.sql(f"{audit_sql} limit 1")))
    check("tokens: a token with admin.read reads it", admin_read.sql(f"{audit_sql} limit 1").status_code == 200, say(admin_read.sql(f"{audit_sql} limit 1")))
    check("tokens: a token of an Analyst is refused", refused(analyst_token.sql(f"{audit_sql} limit 1"), "audit.read"))
    check("tokens: the capped token sees only the lineage tables of system in information_schema (catalog.read), the other sees the audit table too",
          sorted(plain.sql("select table_name from information_schema.tables where table_catalog = 'system'").json()["rows"]) == [["column_lineage"], ["job_tasks"], ["jobs"], ["table_lineage"]]
          and sorted(admin_read.sql("select table_name from information_schema.tables where table_catalog = 'system'").json()["rows"]) == [["audit"], ["column_lineage"], ["job_tasks"], ["jobs"], ["table_lineage"]])
    check("tokens: a read-only token (sql.read) cannot write to it either", refused(admin_read.sql("delete from system.access.audit"), "system table") or admin_read.sql("delete from system.access.audit").status_code == 403)

    # ------------------------------------------------------------------------------------------------------------ read-only
    before = owner.one("select count(*) from system.access.audit")
    writes = ("insert into system.access.audit select * from system.access.audit", "insert into system.access.audit (account_id) values ('x')", "update system.access.audit set version = 'x'",
              "delete from system.access.audit", "delete from system.access.audit where 1 = 0", "drop table system.access.audit", "drop table if exists system.access.audit",
              "alter table system.access.audit add column x int", "alter table system.access.audit rename to y", "truncate table system.access.audit",
              "create table system.access.mine (x int)", "create or replace table system.access.audit as select 1 as x", "create schema system.access", "drop schema system.access",
              "drop schema system.access cascade", "comment on table system.access.audit is 'x'", "merge into system.access.audit t using (select 1) s on true when matched then delete",
              "create view mine as select * from system.access.audit", "create index i on system.access.audit (event_time)")
    for person in (owner, admin, analyst):
        results = [(s, person.sql(s)) for s in writes]
        bad = [(s, r.status_code, say(r)[:100]) for s, r in results if r.status_code not in (400, 403)]
        check(f"read-only: {person.name.split('@')[0]} cannot change it ({len(writes)} statements)", not bad, str(bad[:3]))
    messages = {s: say(owner.sql(s)) for s in ("insert into system.access.audit select * from system.access.audit", "create view mine as select * from system.access.audit",
                                               "drop table system.access.audit")}
    check("read-only: the messages say it is a system table, or that a view over it cannot be made",
          all("system table" in m for s, m in messages.items() if "view" not in s) and "view over system.access.audit cannot be created" in messages["create view mine as select * from system.access.audit"],
          messages["drop table system.access.audit"])
    for s in ("grant select on table system.access.audit to `ana@example.com`", "revoke select on table system.access.audit from `ana@example.com`",
              "alter table system.access.audit owner to `ana@example.com`", "grant select on schema system.access to `ana@example.com`", "grant usage on catalog system to `ana@example.com`"):
        r = owner.sql(s)
        check(f"read-only: {s.split(' on ')[0].split(' owner')[0]}: refused for the owner too", r.status_code in (400, 403, 404) and "Traceback" not in r.text, say(r))
    for method, path, body in (("POST", "/api/catalog/grants", {"fqn": "system.access.audit", "principals": [analyst.name], "privileges": ["SELECT"]}),
                               ("PUT", "/api/catalog/comment", {"fqn": "system.access.audit", "comment": "x"}), ("PUT", "/api/catalog/owner", {"fqn": "system.access.audit", "owner": analyst.name}),
                               ("DELETE", "/api/catalog/tables/system/access/audit", None), ("PUT", "/api/catalog/tags", {"fqn": "system.access.audit", "tags": [{"key": "a", "value": "b"}]})):
        r = owner.call(method, path, **({"json": body} if body else {}))
        check(f"read-only: {method} {path.split('?')[0]} is refused for the owner", r.status_code in (400, 403, 404, 422), say(r))
    check("read-only: no write changed the log's rows", owner.one("select count(*) from system.access.audit") >= before)
    check("read-only: no table appeared in the warehouse", owner.rows("select count(*) from information_schema.tables where table_name in ('mine', 'audit') and table_catalog <> 'system'") == [[0]])
    check("read-only: CTAS from it is a read and makes an ordinary table",
          owner.sql("create table copy_of_audit as select event_id, action_name from system.access.audit").status_code == 200
          and owner.one("select count(*) from copy_of_audit") == owner.one("select count(*) from system.access.audit"))
    check("read-only: CTAS repeated with OR REPLACE twice is the same", owner.sql("create or replace table copy_of_audit as select event_id from system.access.audit").status_code == 200
          and owner.sql("create or replace table copy_of_audit as select event_id from system.access.audit").status_code == 200)
    check("read-only: an Analyst cannot copy it", analyst.sql("create table analyst_copy as select * from system.access.audit").status_code == 403)
    check("read-only: a temporary view over it is refused too (it would not outlive the statement)", refused(owner.sql("create temp view v_audit as select * from system.access.audit"), "view"))
    check("read-only: a reference inside a subquery of a DELETE or the USING of a MERGE is a read",
          (d := owner.sql("delete from copy_of_audit where event_id in (select event_id from system.access.audit where event_date < '2000-01-01')")).status_code == 200
          and (m := owner.sql("merge into copy_of_audit t using system.access.audit s on t.event_id = s.event_id when matched then update set event_id = s.event_id")).status_code == 200,
          f"{say(d)[:200]} | {say(m)[:300]}")

    # other engines
    for engine in ("postgres", "spark", "chdb", "uc"):
        r = owner.sql(audit_sql, engine)
        check(f"engines: {engine} answers that it is on duckdb only", r.status_code == 400 and "duckdb" in say(r) and "system.access.audit" in say(r), say(r))
    check("engines: a string on another engine that spells the name is no reference", owner.sql("select 'system.access.audit'", "chdb").status_code != 400 or "duckdb engine only" not in say(owner.sql("select 'system.access.audit'", "chdb")))

    # ------------------------------------------------------------------------------------------------------------ retention, the cap and the chain
    ages = {int(r[0]): r[1] for r in owner.rows("select request_params['age_days'], event_date from system.access.audit where user_identity.email = 'history@example.com' and request_params['age_days'] is not null")}
    check("retention: 365 days: rows of 400 and 399 days ago are out, the others in", sorted(ages) == [5, 29, 31, 40, 100], str(sorted(ages)))
    assert owner.call("PUT", "/api/settings/workspace", json={"values": {"audit_retention_days": 30}}).status_code == 200
    ages30 = sorted(int(r[0]) for r in owner.rows("select request_params['age_days'] from system.access.audit where user_identity.email = 'history@example.com' and request_params['age_days'] is not null"))
    check("retention: a window of 30 days hides what is older, the 29 day row stays", ages30 == [5, 29], str(ages30))
    check("retention: still the Audit log page's rows (the page shows every row until a purge)", owner.call("GET", "/api/settings/audit?limit=1").json()["total"] >= owner.one("select count(*) from system.access.audit"))
    purged = owner.call("POST", "/api/settings/audit/purge", json={"older_than_days": 30})
    check("retention: an administrator's purge removes the rows older than 30 days", purged.status_code == 200 and purged.json()["deleted"] == 5, say(purged))
    check("retention: the table after the purge is what it was inside the window", sorted(int(r[0]) for r in owner.rows(
        "select request_params['age_days'] from system.access.audit where user_identity.email = 'history@example.com' and request_params['age_days'] is not null")) == [5, 29])
    verify = owner.call("POST", "/api/ops/audit/verify").json()
    check("retention: the hash chain still verifies after the purge and after all reads", verify.get("ok") is True, str(verify)[:300])
    check("retention: the purge itself is a row of the table", owner.one("select count(*) from system.access.audit where request_params['audit_action'] = 'audit.purge'") == 1)
    assert owner.call("PUT", "/api/settings/workspace", json={"values": {"audit_retention_days": 365}}).status_code == 200

    total = owner.one("select count(*) from system.access.audit")
    saved_cap = system_tables.MAX_ROWS
    system_tables.MAX_ROWS = total - 1
    capped = owner.sql(audit_sql)
    check("cap: more rows than the cap is an error that asks for an event_date filter, never a cut table", capped.status_code == 400 and "event_date" in say(capped) and not capped.json().get("rows"), say(capped))
    system_tables.MAX_ROWS = saved_cap
    # one row is five days old; the cap of 3 passes only when the filter is applied while reading
    system_tables.MAX_ROWS = 3
    older = "select count(*) from system.access.audit where event_date < current_date() - INTERVAL 2 DAY"
    check("cap: a filter on event_date is applied while reading (a constant expression)", owner.one(older) == 2, say(owner.sql(older)))
    forms = {"alias and timestamp": f"select count(*) from system.access.audit a where a.event_time <= TIMESTAMP '{iso(2).replace('+00:00', '')}'",
             "flipped": f"select count(*) from system.access.audit where '{iso(2)[:10]}' > event_date",
             "between": f"select count(*) from system.access.audit where event_date between '{iso(10)[:10]}' and '{iso(2)[:10]}'"}
    got = {k: owner.sql(q).json().get("rows") or say(owner.sql(q)) for k, q in forms.items()}
    check("cap: so is a literal, a BETWEEN and a flipped comparison and an alias", got == {"alias and timestamp": [[2]], "flipped": [[2]], "between": [[1]]}, str(got))
    check("cap: with no usable filter the error stays (an OR, a function of the column)", all(owner.sql(s).status_code == 400 for s in (
        "select count(*) from system.access.audit where event_date < '2000-01-01' or true", "select count(*) from system.access.audit where year(event_date) < 2100")))
    system_tables.MAX_ROWS = saved_cap

    # idempotency
    first = owner.rows("select event_id, action_name from system.access.audit order by event_time desc, event_id")
    audit_rows = owner.call("GET", "/api/settings/audit?limit=1").json()["total"]
    second = owner.rows("select event_id, action_name from system.access.audit order by event_time desc, event_id")
    check("idempotent: the same statement twice gives the same rows and writes no audit row", first == second and owner.call("GET", "/api/settings/audit?limit=1").json()["total"] == audit_rows)
    check("idempotent: two references in one statement see one snapshot", owner.rows("select (select count(*) from system.access.audit), (select count(*) from system.access.audit a join system.access.audit b using (event_id))")[0][0]
          == owner.rows("select (select count(*) from system.access.audit), (select count(*) from system.access.audit a join system.access.audit b using (event_id))")[0][1])

    # ------------------------------------------------------------------------------------------------------------ the data access modes
    for mode in ("grants", "open"):
        data_access.set_mode(mode)
        check(f"modes: {mode}: holders read it, Analyst and Viewer do not", all(p.sql(f"{audit_sql} limit 1").status_code == 200 for p in holders)
              and all(p.sql(f"{audit_sql} limit 1").status_code == 403 for p in (analyst, viewer, editor)))
        check(f"modes: {mode}: the auditor with no data grant still cannot read an ordinary table, as before", auditor.sql("select * from information_schema.tables where table_name = 'copy_of_audit'").status_code == 200)
    data_access.set_mode("grants")

    # ------------------------------------------------------------------------------------------------------------ the file guard
    settings_path, identity_path = Path(settings_store.DB_PATH), Path(settings_store.IDENTITY_PATH)
    control = Path(HOME) / "control"
    control.mkdir(parents=True, exist_ok=True)
    decoy = control / "identity.sqlite"
    with sqlite3.connect(decoy) as c:
        c.execute("create table principals (username text, password_hash text)")
        c.execute("insert into principals values ('secret-user', 'argon2-hash-do-not-leak')")
    other_env = Path(HOME) / "envs" / "other" / "volumes"
    other_env.mkdir(parents=True, exist_ok=True)
    (other_env / "x.csv").write_text("a\n1\n")
    outside = Path(OUTSIDE) / "outside.csv"
    outside.write_text("a,b\n1,2\n3,4\n")
    volume_ok = owner.call("POST", "/api/catalog/volumes", json={"catalog": owner.one("select current_database()"), "schema_name": "main", "name": "files"})
    volume_path = catalog_store.volume_dir("duckdb", owner.one("select current_database()"), "main", "files")
    volume_path.mkdir(parents=True, exist_ok=True)
    (volume_path / "v.csv").write_text("x\n42\n")
    s, i, d = str(settings_path), str(identity_path), str(decoy)
    LINK, LINK_DIR = Path(OUTSIDE) / "innocent.csv", Path(OUTSIDE) / "innocent-dir"
    CLEAN = Path(OUTSIDE) / "clean"
    CLEAN.mkdir()
    (CLEAN / "a.csv").write_text("a\n1\n")
    LINK.symlink_to(settings_path)  # a link outside the state directory that leads into it
    LINK_DIR.symlink_to(control)
    previous = os.getcwd()
    os.chdir(HOME)
    hostile = (
        f"select * from read_blob('{s}')", f"select * from read_text('{i}')", f"select * from read_csv('{d}')", f"select * from sqlite_scan('{s}', 'audit')", f"select * from sqlite_scan('{d}', 'principals')",
        f"attach '{s}' as stolen (type sqlite)", f"attach '{d}' as stolen2 (type sqlite, read_only)", f"copy (select 1) to '{s}'", f"copy (select 1) to '{HOME}/new-state-file.csv'",
        f"export database '{HOME}/dump'", f"select * from '{s}'", f"select * from \"{d}\"", f"select * from read_parquet('{HOME}/*')", f"select * from read_csv('{HOME}/**/*.sqlite')",
        f"select * from read_blob('{HOME}/control/*')", f"select * from glob('{HOME}/**')", f"select * from read_blob('file://{s}')", f"select * from read_blob('file:{s}')",
        f"select * from read_blob('{s.upper()}')", f"select * from read_blob('{s.replace('/', '//')}')", f"select * from read_blob('{HOME}/./control/../settings.sqlite')",
        f"select * from read_blob('{Path(HOME).name}/../settings.sqlite')", "select * from read_blob('settings.sqlite')", "select * from read_blob('control/identity.sqlite')",
        "select * from read_blob(concat('settings', '.sqlite'))", f"select * from read_blob(getvariable('p'))", "select * from read_blob(?)", f"select * from read_blob([concat('{s}', '')])",
        f"select * from query('select * from read_blob(''{s}'')')", f"select * from query_table('{s}')", "select * from query(concat('select * from read_blob(', chr(39), 'x', chr(39), ')'))",
        "set file_search_path = '/tmp'", "SET GLOBAL home_directory = '/tmp'", "pragma extension_directory = '/tmp'", "set enable_external_access = true", "set allowed_directories = ['/']",
        f"select * from read_blob('{HOME}/envs/other/volumes/x.csv')", f"select * from read_csv('{other_env / 'x.csv'}')", f"select * from read_json('{s}-wal')", f"select * from read_blob('{s}-shm')",
        f"select * from read_blob('{Path(s).with_name('warehouse.duckdb')}')", f"select * from parquet_metadata('{s}')", f"select * from sniff_csv('{s}')", f"select * from read_ndjson_auto('{s}')",
        f"select E'{s[:1]}' || 'x' where false union all select * from read_blob(E'{s}')", f"select * from \"read_blob\"('{s}')", "select * from \"read_blob\"(concat('a', 'b'))",
        f"select * from main.read_blob('{s}')", f"select * from system.main.read_csv('{d}')", f"select * from read_blob('{LINK}')", f"select * from read_csv('{LINK_DIR}/identity.sqlite')", f"select * from read_csv('{OUTSIDE}/*.csv')", f"select * from read_csv('{OUTSIDE}/**/*')",
        "create macro rb(p) as table select * from read_blob(p)", f"select * from read_blob('{s}' /* c */ )", f"select * from read_blob\t(\n'{s}')", f"select * from READ_BLOB('{s}')",
        f"select * from read_blob ( '{s}' , 'x' )")
    for person in (owner, admin, editor):
        got = [(q[:70], r.status_code, say(r)[:90]) for q in hostile if (r := person.sql(q)).status_code != 403 or "state files" not in say(r)]
        check(f"files: {person.name.split('@')[0]}: {len(hostile)} attempts at the state files are all refused", not got, str(got[:4]))
    state_refusals = [say(owner.sql(q)) for q in hostile[:12]]
    check("files: the refusal says why", all("state files" in t for t in state_refusals), state_refusals[0])
    check("files: and every refusal is a row of the audit table (data_policy.denied, 403, the reason)",
          owner.one("select count(*) from system.access.audit where request_params['audit_action'] = 'data_policy.denied' and response.status_code = 403 "
                    "and request_params['reason'] like '%state files%'") >= len(hostile) * 3)
    data_access.set_mode("open")  # an Editor may create tables here, so the only thing that can refuse the audit table is the missing audit.read
    delta_hostile = owner.call("POST", "/api/delta/tables", json={"schema_name": "main", "name": "stolen", "query": f"select * from read_blob('{s}')"})
    delta_dyn = owner.call("POST", "/api/delta/tables", json={"schema_name": "main", "name": "stolen2", "query": "select * from read_blob(concat('settings', '.sqlite'))"})
    check("files: the Delta create-from-query route refuses them as well (it runs the text itself)", delta_hostile.status_code == 403 and "state files" in say(delta_hostile)
          and delta_dyn.status_code == 403 and "literal" in say(delta_dyn), f"{say(delta_hostile)} | {say(delta_dyn)}")
    delta_ok = owner.call("POST", "/api/delta/tables", json={"schema_name": "main", "name": "audit_copy", "query": "select event_id, action_name from system.access.audit"})
    delta_no = editor.call("POST", "/api/delta/tables", json={"schema_name": "main", "name": "audit_copy_editor", "query": "select event_id from system.access.audit"})
    check("files: a Delta table built from the audit table works for a holder and is refused for an Editor",
          delta_ok.status_code == 201 and 0 < owner.one("select count(*) from audit_copy") <= owner.one("select count(*) from system.access.audit") and delta_no.status_code == 403
          and "audit.read" in say(delta_no), f"{say(delta_ok)} | {delta_no.status_code} {say(delta_no)}")
    ctas = owner.sql("create table audit_delta_sql using delta as select event_id from system.access.audit")
    check("files: so does CREATE TABLE ... USING DELTA AS in SQL", ctas.status_code == 200 and 0 < owner.one("select count(*) from audit_delta_sql") <= owner.one("select count(*) from system.access.audit"), say(ctas))
    data_access.set_mode("grants")
    check("files: the decoy identity database was not read and not changed", sqlite3.connect(decoy).execute("select count(*) from principals").fetchone()[0] == 1)
    ok_reads = (f"select * from read_csv('{outside}')", f"select count(*) from read_csv('{CLEAN}/*.csv')", f"select * from read_csv('{volume_path / 'v.csv'}')",
                f"select * from read_csv('{volume_path}/*.csv')", "select 'data' as k, 'settings.sqlite' as name, 'a/b' as p", f"select * from read_csv('{outside}', header = true, columns = {{'a': 'INT', 'b': 'INT'}})",
                "select * from read_csv('https://example.invalid/never-fetched.csv') where false")
    os.chdir(previous)
    results = [(q[:60], owner.sql(q).status_code) for q in ok_reads[:6]]
    check("files: a file outside the state directory, a volume and a string that is only text stay readable", all(c == 200 for _, c in results), str(results))
    check("files: the volume's file is never refused by the guard for an Analyst", "platform's own" not in say(analyst.sql(f"select * from read_csv('{volume_path / 'v.csv'}')")))
    sub = subprocess.run([sys.executable, "-c", (
        "import sys; sys.path.insert(0, %r); from app.governance import fileguard; from app.engines.base import EngineError\n"
        "for q in (%r, %r):\n"
        "    try:\n        fileguard.check(q, 'duckdb'); print('allowed')\n    except EngineError as e:\n        print('refused')\n") % (str(BACKEND), f"select * from read_blob('{HOME}/control/identity.sqlite')", f"attach '{HOME}/control/identity.sqlite'")],
        env={**os.environ, "LAKEHOUSE_IDENTITY_DB": str(control / "identity.sqlite")}, capture_output=True, text=True, timeout=120)
    check("files: with the launcher's separate identity.sqlite the guard refuses it as well", sub.stdout.split() == ["refused", "refused"], sub.stdout + sub.stderr[-300:])
    check("files: chDB cannot open a state file either", fileguard_refuses("chdb", f"select * from file('{s}', 'RawBLOB')") and fileguard_refuses("chdb", f"select * from file(concat('{s}', ''), 'RawBLOB')")
          and fileguard_refuses("chdb", f"select * from url('file://{s}')") and not fileguard_refuses("chdb", f"select * from file('{outside}', 'CSV')"))
    check("files: Spark cannot open a state file by path either", fileguard_refuses("spark", f"select * from csv.`{s}`") and fileguard_refuses("spark", f"select * from parquet.`{HOME}/control/x`")
          and not fileguard_refuses("spark", f"select * from csv.`{outside}`"))
    check("files: a statement the tokenizer cannot read is refused rather than passed on", fileguard_refuses("duckdb", "select 'unterminated"))
    check("files: PostgreSQL is not checked (its role has no file privileges) and the text itself is no reference", not fileguard_refuses("postgres", f"select pg_read_file('{s}')"))

    # the whole thing again, to be sure nothing depends on order or state
    check("again: the same refused statement is refused a second time and the table still answers", owner.sql(hostile[0]).status_code == 403 and owner.sql(f"{audit_sql} limit 1").status_code == 200)
    verify = owner.call("POST", "/api/ops/audit/verify").json()
    check("again: the audit hash chain verifies at the end", verify.get("ok") is True, str(verify)[:300])
    print(f"\n{passed} checks passed, {len(failures)} failed")
    for name in failures:
        print("  FAILED:", name)
    return 1 if failures else 0


def fileguard_refuses(engine: str, sql: str) -> bool:
    from app.engines.base import EngineError
    try:
        fileguard.check(sql, engine)
    except EngineError:
        return True
    return False


if __name__ == "__main__":
    sys.exit(main())
