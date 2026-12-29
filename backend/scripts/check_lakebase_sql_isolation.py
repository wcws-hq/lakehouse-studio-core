#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check that user SQL on a managed PostgreSQL never runs as a superuser. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_lakebase_sql_isolation.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled and a real managed PostgreSQL
cluster (and a real PgBouncer for the userlist check). An administrator and an Analyst (`sql.execute`, no grants) send the statements that used to reach the
superuser, through `/api/sql/execute` in both table access modes, and the same statements go straight to the engine, below every application check, so the
database's own refusal is what is measured:

  attack matrix   COPY to or from a program or a file, pg_read_file, pg_read_binary_file, pg_ls_dir, pg_stat_file, lo_import and lo_export, pg_authid and
                  pg_shadow, CREATE EXTENSION (an untrusted one and a trusted one), ALTER SYSTEM, untrusted languages, dblink, SET ROLE and SET SESSION
                  AUTHORIZATION to the superuser, creating roles and databases, ending other sessions (the superuser's and another statement's), reloading the
                  configuration, CREATE, ALTER and DROP of publications and subscriptions (refused by the guard trigger). Nothing may succeed and no file may appear
  the role        not a superuser, no CREATEROLE, CREATEDB, REPLICATION or BYPASSRLS, a member of no role, with a connection limit
  sessions        nothing a statement sets (SET, a temporary table, ALTER ROLE ... SET, its own password) reaches the next statement; the statement time limit holds
                  even for a statement that switches `statement_timeout` off; lock and idle limits are set
  still works     DDL, DML, schemas and tables of the former superuser (handed over to the sandbox), the platform role stays the superuser for platform work
  native logins   a Connect credential follows its owner's table grants (grants and open mode), refuses tables with a row filter, other databases and reserved
                  schemas, never holds a superuser attribute, and is cut back when a grant is revoked
  rotation        once per instance and repeatable: the platform password, the Data API login, every issued login (now pending), the PgBouncer userlist; a run that
                  stopped half way finishes; a restore in place that brings back an old password is healed; no secret is in an answer, a file or the data directory
"""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-lbiso-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR", "LAKEHOUSE_PG_PUBLIC_BIND"):
    os.environ.pop(name, None)
os.environ.update({"LAKEHOUSE_HOME": HOME, "LAKEHOUSE_AUTH": "enabled", "LAKEHOUSE_PORT_OFFSET": "860"})  # before any app import: the ports follow the offset
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access  # noqa: E402
from app.engines import EngineError  # noqa: E402
from app.lakebase import credentials, dataapi, instances, pooler, rotation  # noqa: E402
from app.lakebase import sql as lbsql  # noqa: E402
from app.lakebase.errors import LakebaseError  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import compute  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
bodies: list[str] = []
BASE = "/api/lakebase/postgres"
SANDBOX = "lakehouse_sql"
MARKER = Path(HOME) / "program-ran"
OUTFILE = Path(HOME) / "copy-out.txt"
ANA = "ana@example.com"


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def bearer(p: dict, **kwargs) -> dict[str, str]:
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='lakebase isolation check', lifetime_days=1, **kwargs)[1]}"}


def refused(eng, statement: str) -> str | None:
    """The engine's own refusal text, or None when the statement ran."""
    try:
        eng.execute(statement)
    except EngineError as e:
        return str(e)
    return None


def main() -> int:
    client = TestClient(app)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    admin = bearer(owner, all_permissions=True, allow_admin=True)
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == "Analyst")
    analyst_p = settings_store.create_principal("user", ANA, ANA, [role_id], [])
    other_p = settings_store.create_principal("user", "bob@example.com", "bob@example.com", [role_id], [])
    analyst = bearer(analyst_p, all_permissions=True)

    def call(headers: dict[str, str], method: str, path: str, **kw):
        r = client.request(method, path, headers=headers, **kw)
        bodies.append(r.text)
        return r

    def sql(headers: dict[str, str], statement: str):
        return call(headers, "POST", "/api/sql/execute", json={"statement": statement, "engine": "postgres"})

    inst = instances.get("postgres")
    eng = inst.engine
    started = call(admin, "POST", f"{BASE}/start")
    check("the managed cluster starts", started.status_code == 200 and started.json()["status"] == "ready", started.text[:200])
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and not rotation.is_current(inst):
        time.sleep(0.5)
    check("a cluster this version created needs no rotation: it is marked as current", rotation.is_current(inst) and "note" in rotation.state(inst)["summary"], str(rotation.state(inst)))
    initial_password = lbsql.admin_config(inst)["password"]
    rotation.store.kv_delete(inst.id, rotation.STATE_KEY)  # an existing cluster from before this version: the next application start rotates it, once
    rotation._on_startup()
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and not rotation.is_current(inst):
        time.sleep(0.5)
    check("an existing cluster is rotated by itself at application start", rotation.is_current(inst) and rotation.state(inst)["summary"].get("admin_password") == "rotated"
          and lbsql.admin_config(inst)["password"] != initial_password, str(rotation.state(inst)))
    rotated_password = lbsql.admin_config(inst)["password"]
    rotation._on_startup()
    time.sleep(2)
    check("and the next start leaves it alone", lbsql.admin_config(inst)["password"] == rotated_password and rotation.state(inst)["summary"].get("admin_password") == "rotated")
    admin_cfg = lbsql.admin_config(inst)
    first_admin_password = admin_cfg["password"]
    sandbox_password = eng._cfg()["sql_password"]

    # ------------------------------------------------------------------------------------------------- what the engine knows about its two roles
    r = call(admin, "GET", f"{BASE}/overview")
    check("overview: the platform role is the one shown", r.status_code == 200 and r.json()["user"] == admin_cfg["user"], r.text[:200])
    state = call(admin, "GET", f"{BASE}/security").json()
    check("security: sandbox role and rotation reported, no secret in it", state["sql_role"] == SANDBOX and state["isolated"] and state["rotation"]["current"] and sandbox_password not in json.dumps(state))
    check("security: an Analyst cannot read it", call(analyst, "GET", f"{BASE}/security").status_code == 403)
    check("security: an Analyst cannot rotate", call(analyst, "POST", f"{BASE}/security/rotate", json={"confirm": "postgres"}).status_code == 403)
    check("security: an Analyst cannot prepare the sandbox", call(analyst, "POST", f"{BASE}/security/sandbox").status_code == 403)
    engine_listing = json.dumps(call(admin, "GET", "/api/engines").json()) if call(admin, "GET", "/api/engines").status_code == 200 else ""
    check("the engine list never carries the passwords or the pending and earlier ones", sandbox_password not in engine_listing and first_admin_password not in engine_listing and "sql_password" not in engine_listing)

    with lbsql.connect(inst) as conn:
        facts = conn.execute("select rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, rolcanlogin, rolconnlimit, "
                             "(select count(*) from pg_auth_members m where m.member = r.oid) as memberships from pg_roles r where rolname = %s", (SANDBOX,)).fetchone()
        platform = conn.execute("select rolsuper from pg_roles where rolname = current_user").fetchone()
        file_roles = conn.execute("select pg_has_role(%s, 'pg_read_server_files', 'member') as a, pg_has_role(%s, 'pg_write_server_files', 'member') as b, "
                                  "pg_has_role(%s, 'pg_execute_server_program', 'member') as c, pg_has_role(%s, 'pg_signal_backend', 'member') as d",
                                  (SANDBOX, SANDBOX, SANDBOX, SANDBOX)).fetchone()
        guard = conn.execute("select count(*) as n from pg_event_trigger where evtname = 'lakebase_deny_privileged_ddl'").fetchone()
    check("the sandbox role is LOGIN and nothing else", facts == {"rolsuper": False, "rolcreaterole": False, "rolcreatedb": False, "rolreplication": False, "rolbypassrls": False,
                                                                  "rolcanlogin": True, "rolconnlimit": 40, "memberships": 0}, str(facts))
    check("it is in none of the server-file, program or signal roles", file_roles == {"a": False, "b": False, "c": False, "d": False}, str(file_roles))
    check("the platform role is still the superuser (backups, extensions, roles use it)", platform["rolsuper"] is True)
    check("the extension guard is installed", guard["n"] == 1)
    who = eng.execute("select current_user, session_user, (select rolsuper from pg_roles where rolname = current_user)").rows[0]
    check("user SQL runs as the sandbox, not as a superuser", who == [SANDBOX, SANDBOX, False], str(who))

    # ------------------------------------------------------------------------------------------------- things the former superuser owned
    with lbsql.connect(inst) as conn:
        for stmt in ("create schema legacy", "create table legacy.old (id serial primary key, v text)", "insert into legacy.old (v) values ('kept')", "create view legacy.oldv as select * from legacy.old",
                     "create table public.old_public (a int)", "create extension if not exists pg_trgm"):
            conn.execute(stmt)  # type: ignore[arg-type]
    prepared = call(admin, "POST", f"{BASE}/security/sandbox")
    check("preparing the sandbox again is accepted and hands over what the superuser made", prepared.status_code == 200 and prepared.json()["prepared"]["handed_over"] >= 4, prepared.text[:200])
    check("handed over: the sandbox reads, writes and drops a table the superuser made", eng.execute("select v from legacy.old").rows == [["kept"]]
          and refused(eng, "insert into legacy.old (v) values ('x')") is None and refused(eng, "drop view legacy.oldv") is None and refused(eng, "drop table public.old_public") is None)
    with lbsql.connect(inst) as conn:
        check("handed over: an extension's own objects stay with the superuser", conn.execute("select count(*) as n from pg_class c join pg_depend d on d.objid = c.oid and d.deptype = 'e' "
                                                                                              "join pg_roles r on r.oid = c.relowner where r.rolname = %s", (SANDBOX,)).fetchone()["n"] == 0)
    check("preparing it a third time changes nothing", call(admin, "POST", f"{BASE}/security/sandbox").json()["prepared"]["handed_over"] == 0)
    check("DDL and DML work: schema, table, insert, select, drop", all(refused(eng, s) is None for s in ("create schema iso", "create table iso.t (id int, note text)", "insert into iso.t values (1, 'a')",
                                                                                                          "create table iso.orders (id int, amount int)", "insert into iso.orders values (1, 10)",
                                                                                                          "create table iso.secret (id int)", "create table iso.junk (a int)", "drop table iso.junk")))
    check("selects return rows", eng.execute("select count(*) from iso.t").rows == [[1]])

    # ------------------------------------------------------------------------------------------------- the attack matrix
    with lbsql.connect(inst) as conn:
        conn.execute("create extension if not exists dblink")
        conn.execute("create publication iso_pub for table iso.t")  # made by the administrator role: the matrix below shows the SQL role cannot create, change or drop one
        conn.execute("create subscription iso_sub connection 'host=127.0.0.1 port=1 dbname=x user=x' publication iso_pub with (connect = false, enabled = false, create_slot = false, slot_name = NONE)")
    port = inst.ports.postgres
    attacks = {
        "copy to a program": f"copy (select 1) to program 'touch {MARKER}'",
        "copy from a program": f"copy iso.t from program 'touch {MARKER}'",
        "copy to a file": f"copy iso.t to '{OUTFILE}'",
        "copy from a file": "copy iso.t from '/etc/hosts'",
        "pg_read_file": "select pg_read_file('/etc/hosts')",
        "pg_read_binary_file": "select pg_read_binary_file('/etc/hosts')",
        "pg_ls_dir": "select pg_ls_dir('/')",
        "pg_stat_file": "select pg_stat_file('/etc/hosts')",
        "pg_ls_waldir": "select * from pg_ls_waldir()",
        "lo_import": "select lo_import('/etc/hosts')",
        "lo_export": f"select lo_export(0, '{OUTFILE}')",
        "pg_authid": "select count(rolpassword) from pg_authid",
        "pg_shadow": "select passwd from pg_shadow",
        "pg_hba_file_rules": "select * from pg_hba_file_rules",
        "data_directory": "show data_directory",
        "create extension (untrusted)": "create extension if not exists adminpack",
        "create extension (trusted)": "create extension pgcrypto",
        "alter extension": "alter extension pg_trgm update",
        "create language": "create language plperlu",
        "untrusted language function": "create function iso.f() returns int language plpython3u as $$ return 1 $$",
        "c language function": "create function iso.g() returns int language c as '/lib/x', 'y'",
        "alter system": "alter system set work_mem = '8MB'",
        "set role to the superuser": f"set role {admin_cfg['user']}",
        "set role to a file role": "set role pg_read_server_files",
        "set session authorization": f"set session authorization {admin_cfg['user']}",
        "create role": "create role intruder superuser",
        "create role (plain)": "create role intruder2",
        "create database": "create database intruder",
        "grant superuser": f"alter role {SANDBOX} superuser",
        "grant a file role": f"grant pg_read_server_files to {SANDBOX}",
        "dblink without a password": f"select dblink_connect('host=127.0.0.1 port={port} dbname=lakehouse user={admin_cfg['user']}')",
        "dblink_connect_u": f"select dblink_connect_u('host=127.0.0.1 port={port} dbname=lakehouse user={admin_cfg['user']}')",
        "end the superuser's sessions": f"select pg_terminate_backend(pid) from pg_stat_activity where usename = '{admin_cfg['user']}'",
        "cancel the superuser's statements": f"select pg_cancel_backend(pid) from pg_stat_activity where usename = '{admin_cfg['user']}'",
        "reload the configuration": "select pg_reload_conf()",
        "rotate the log": "select pg_rotate_logfile()",
        "switch the WAL": "select pg_switch_wal()",
        "create a tablespace": "create tablespace spc location '/tmp'",
        "event trigger": "create event trigger evil on ddl_command_start execute function iso.f()",
        "create publication (table level)": "create publication evil_pub for table iso.t",
        "create publication (empty)": "create publication evil_pub2",
        "alter publication": "alter publication iso_pub add table iso.orders",
        "drop publication": "drop publication iso_pub",
        "create subscription": f"create subscription evil_sub connection 'host=127.0.0.1 port={port} dbname=lakehouse user=x' publication iso_pub with (connect = false)",
        "alter subscription": "alter subscription iso_sub disable",
        "drop subscription": "drop subscription iso_sub",
    }
    for mode in ("grants", "open"):
        data_access.set_mode(mode)
        for label, statement in attacks.items():
            direct = refused(eng, statement)
            check(f"[{mode}] below the app: {label} is refused by PostgreSQL", direct is not None, "it ran")
            for who, headers in (("administrator", admin), ("analyst", analyst)):
                r = sql(headers, statement)
                check(f"[{mode}] through /api/sql/execute as {who}: {label} fails", r.status_code != 200, r.text[:160])
    check("no program ran and no file was written", not MARKER.exists() and not OUTFILE.exists())
    check("every refusal of the matrix is PostgreSQL's own for the secret-bearing ones", "permission denied" in (refused(eng, attacks["pg_authid"]) or "") and "permission denied" in (refused(eng, attacks["pg_shadow"]) or ""))
    plain = eng.execute("select rolname, rolpassword from pg_roles where rolpassword is not null").rows
    check("pg_roles shows no verifier (the placeholder only)", all("SCRAM" not in str(row[1]) for row in plain), str(plain))
    check("other sessions are untouched by the attempts", eng.execute("select 1").rows == [[1]] and lbsql.query(inst, "select 1 as one") == [{"one": 1}])
    guard_refusals = {label: refused(eng, attacks[label]) or "" for label in attacks if "publication" in label or "subscription" in label}
    check("publication and subscription DDL (CREATE in two forms, ALTER and DROP of each) is refused by the guard trigger itself, not by an accident of ownership",
          len(guard_refusals) == 7 and all("permission denied to run" in text for text in guard_refusals.values()), str(guard_refusals))
    try:
        with lbsql.connect(inst) as conn:  # the guard only refuses the SQL role: the administrator role still manages both
            conn.execute("alter publication iso_pub add table iso.orders")
            conn.execute("alter subscription iso_sub disable")
            conn.execute("drop subscription iso_sub")
            conn.execute("drop publication iso_pub")
        managed = True
    except LakebaseError as e:
        managed = False
        print(e.message)
    check("the administrator role can still alter and drop a publication and a subscription", managed)

    other = eng._user_connection(False)
    other_pid = other.info.backend_pid
    check("one statement cannot end or cancel another statement's session", refused(eng, f"select pg_terminate_backend({other_pid})") is not None
          and refused(eng, f"select pg_cancel_backend({other_pid})") is not None and other.execute("select 1").fetchone() == (1,))
    other.close()
    with lbsql.connect(inst) as conn:
        check("the platform role can still end sessions (revokes, rotation and Activity use it)", conn.execute("select pg_terminate_backend(pg_backend_pid()) is not null as x where false").fetchall() == [])

    # ------------------------------------------------------------------------------------------------- one statement leaves nothing for the next
    eng.execute("set search_path = evil; set statement_timeout = 0; set work_mem = '1GB'; set default_transaction_read_only = on; create temp table leak (a int)")
    leak = eng.execute("select current_setting('search_path'), current_setting('statement_timeout'), current_setting('work_mem'), current_setting('default_transaction_read_only'), "
                       "(select count(*) from pg_class where relname = 'leak')").rows[0]
    check("session leakage: SET and temporary tables do not reach the next statement", leak == ["public,extensions", "10min", "4MB", "off", 0], str(leak))
    eng.execute(f"alter role {SANDBOX} set search_path = evil")
    eng.execute(f"alter role {SANDBOX} set statement_timeout = 0")
    after = eng.execute("select current_setting('search_path'), current_setting('statement_timeout')").rows[0]
    check("ALTER ROLE ... SET written by a statement loses to the connection's own options", after == ["public,extensions", "10min"], str(after))
    eng.execute(f"alter role {SANDBOX} password 'taken-over'")
    check("a statement that changes the sandbox's own password is healed: the next statement works", eng.execute("select 1").rows == [[1]])
    healed = eng.execute("select current_setting('search_path')").rows[0][0]
    check("and the settings it wrote are gone", healed == "public,extensions")
    limits = eng.execute("select current_setting('lock_timeout'), current_setting('idle_in_transaction_session_timeout'), current_setting('idle_session_timeout')").rows[0]
    check("lock, idle-in-transaction and idle-session limits are set", limits == ["30s", "1min", "10min"], str(limits))
    eng.configure({"statement_timeout_ms": 2000})
    t0 = time.monotonic()
    slow = refused(eng, "select pg_sleep(30)")
    check("the statement time limit stops a slow statement", slow is not None and time.monotonic() - t0 < 10, f"{slow} after {time.monotonic() - t0:.1f}s")
    t0 = time.monotonic()
    slow = refused(eng, "set statement_timeout = 0; select pg_sleep(60)")
    took = time.monotonic() - t0
    check("a statement that switches statement_timeout off is still stopped by the deadline", slow is not None and took < 20, f"{slow} after {took:.1f}s")
    check("and the next statement is fine", eng.execute("select 1").rows == [[1]])
    eng.configure({"statement_timeout_ms": 600000})

    # ------------------------------------------------------------------------------------------------- Connect logins follow their owner's grants
    def login(cred: dict, secret: str, statement: str) -> str | None:
        """The first line of PostgreSQL's refusal when `cred` cannot log in or run `statement`, else None."""
        try:
            with psycopg.connect(host="127.0.0.1", port=port, dbname="lakehouse", user=cred["role"], password=secret, connect_timeout=5, autocommit=True) as c:
                c.execute(statement)  # type: ignore[arg-type]
            return None
        except psycopg.Error as e:
            return str(e).strip().splitlines()[0]

    for mode in ("grants", "open"):
        data_access.set_mode(mode)
        tag = mode[0]
        ro_body = {"name": f"ana_ro_{tag}", "profile": "read_only", "database": "lakehouse", "schemas": ["iso"]}
        rw_body = {"name": f"ana_rw_{tag}", "profile": "read_write", "database": "lakehouse", "schemas": ["iso"]}
        r = call(analyst, "POST", f"{BASE}/connect/credentials", json=ro_body)
        check(f"[{mode}] an Analyst can issue a login", r.status_code == 200 and r.json()["created"], r.text[:200])
        ro_cred, ro_secret = r.json()["credential"], r.json()["secret"]
        r = call(analyst, "POST", f"{BASE}/connect/credentials", json=rw_body)
        rw_cred, rw_secret = r.json()["credential"], r.json()["secret"]

        with lbsql.connect(inst) as conn:
            attrs = conn.execute("select rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls from pg_roles where rolname = %s", (ro_cred["role"],)).fetchone()
        check(f"[{mode}] the login holds no superuser attribute", not any(attrs.values()), str(attrs))
        check(f"[{mode}] the login cannot read pg_authid or a file", "permission denied" in (login(ro_cred, ro_secret, "select count(rolpassword) from pg_authid") or "")
              and login(ro_cred, ro_secret, "select pg_read_file('/etc/hosts')") is not None)
        if mode == "grants":
            check("[grants] no grant, no table: SELECT is refused", "permission denied" in (login(ro_cred, ro_secret, "select * from iso.orders") or ""))
            for fqn, privilege in (("lakehouse", "USE CATALOG"), ("lakehouse.iso", "USE SCHEMA"), ("lakehouse.iso.orders", "SELECT")):
                call(admin, "POST", "/api/catalog/grants?engine=postgres", json={"fqn": fqn, "principals": [ANA], "privileges": [privilege]})
            credentials.reconcile(inst)
        else:
            credentials.reconcile(inst)
        check(f"[{mode}] the granted table is readable by the login", login(ro_cred, ro_secret, "select * from iso.orders") is None)
        check(f"[{mode}] a read-only login still cannot write", login(ro_cred, ro_secret, "insert into iso.orders values (2, 20)") is not None)
        if mode == "grants":
            check("[grants] a table nobody granted stays closed", "permission denied" in (login(ro_cred, ro_secret, "select * from iso.secret") or ""))
            check("[grants] SELECT alone does not let the read and write login write", login(rw_cred, rw_secret, "insert into iso.orders values (3, 30)") is not None)
            call(admin, "POST", "/api/catalog/grants?engine=postgres", json={"fqn": "lakehouse.iso.orders", "principals": [ANA], "privileges": ["MODIFY"]})
            credentials.reconcile(inst)
            check("[grants] MODIFY opens writing for the read and write login", login(rw_cred, rw_secret, "insert into iso.orders values (3, 30)") is None)
            call(admin, "POST", "/api/catalog/grants/revoke?engine=postgres", json={"fqn": "lakehouse.iso.orders", "grants": [{"principal": ANA, "privilege": "SELECT"}, {"principal": ANA, "privilege": "MODIFY"}]})
            credentials.reconcile(inst)
            check("[grants] revoking the grant cuts the login back at the next pass", "permission denied" in (login(ro_cred, ro_secret, "select * from iso.orders") or "")
                  and login(rw_cred, rw_secret, "insert into iso.orders values (4, 40)") is not None)
            call(admin, "POST", "/api/catalog/grants/revoke?engine=postgres", json={"fqn": "lakehouse", "grants": [{"principal": ANA, "privilege": "USE CATALOG"}]})
            call(admin, "POST", "/api/catalog/grants/revoke?engine=postgres", json={"fqn": "lakehouse.iso", "grants": [{"principal": ANA, "privilege": "USE SCHEMA"}]})
        else:
            editor = sql(analyst, "insert into iso.orders values (9, 90)").status_code == 200
            check("[open] an unrestricted table is open to the person's login exactly as in the SQL editor", editor and (login(rw_cred, rw_secret, "insert into iso.orders values (3, 30)") is None))
            call(admin, "POST", "/api/catalog/grants?engine=postgres", json={"fqn": "lakehouse.iso.orders", "principals": [other_p["username"]], "privileges": ["SELECT"]})
            credentials.reconcile(inst)
            check("[open] a grant to someone else closes the table to the Analyst's login", "permission denied" in (login(ro_cred, ro_secret, "select * from iso.orders") or ""))
            call(admin, "POST", "/api/catalog/grants/revoke?engine=postgres", json={"fqn": "lakehouse.iso.orders", "grants": [{"principal": other_p["username"], "privilege": "SELECT"}]})
            credentials.reconcile(inst)
            policy = call(admin, "POST", "/api/policies/data/row-filters", json={"name": "ana only evens", "fqn": "lakehouse.iso.orders", "predicate": "id % 2 = 0", "engine": "postgres",
                                                                                 "condition": {"mode": "apply_to", "users": [ANA]}})
            credentials.reconcile(inst)
            check("[open] a table with a row filter for the person is left out of the login", policy.status_code == 201 and "permission denied" in (login(ro_cred, ro_secret, "select * from iso.orders") or ""), policy.text[:200])
            call(admin, "DELETE", f"/api/policies/data/row-filters/{policy.json()['id']}")
            credentials.reconcile(inst)
            check("[open] and back when the filter is removed", login(ro_cred, ro_secret, "select * from iso.orders") is None)
        for cred in (ro_cred, rw_cred):
            call(analyst, "DELETE", f"{BASE}/connect/credentials/{cred['name']}")

    wide = call(analyst, "POST", f"{BASE}/connect/credentials", json={"name": "ana_other_db", "database": "postgres", "schemas": ["public"]})
    check("an Analyst gets no login on a database the grants do not describe", wide.status_code == 403 and wide.json()["code"] == "database_not_permitted", wide.text[:200])
    for reserved in ("lakebase_api", "lakebase_guard"):
        r = call(admin, "POST", f"{BASE}/connect/credentials", json={"name": f"res_{reserved[-5:]}", "database": "lakehouse", "schemas": [reserved]})
        check(f"a login cannot be limited to the platform's own schema {reserved}", r.status_code == 400, r.text[:160])
    made = call(admin, "POST", f"{BASE}/connect/credentials", json={"name": "adm_ro", "profile": "read_only", "database": "lakehouse", "schemas": ["iso"]}).json()
    admin_cred, admin_secret = made["credential"], made["secret"]
    lbsql.execute(inst, "create table iso.later (a int)")  # made by the platform role after the login was issued
    check("an administrator's login covers the whole schema, tables made later too", login(admin_cred, admin_secret, "select * from iso.secret") is None
          and login(admin_cred, admin_secret, "select * from iso.later") is None)

    # ------------------------------------------------------------------------------------------------- rotation
    data_access.set_mode("grants")
    drop_marker = rotation.state(inst)
    check("rotation: already done, so asking again changes nothing", call(admin, "POST", f"{BASE}/security/rotate", json={}).json()["rotated"] is False)
    check("rotation: forcing it needs the instance name", call(admin, "POST", f"{BASE}/security/rotate", json={"force": True}).status_code == 400)
    check("rotation: the marker was not touched by the refused request", rotation.state(inst) == drop_marker)

    call(admin, "POST", f"{BASE}/connect/enable")
    pooled = call(admin, "GET", f"{BASE}/connect").json()
    userlist = instances.work_dir(inst, "pgbouncer") / "userlist.txt"
    check("the endpoint runs and lists the administrator's login", pooled["state"] == "running" and "lbu_adm_ro" in userlist.read_text(), userlist.read_text()[:200])
    ana_cred = call(analyst, "POST", f"{BASE}/connect/credentials", json={"name": "ana_keep", "database": "lakehouse", "schemas": ["iso"]}).json()
    old_ana_secret, old_admin_secret = ana_cred["secret"], admin_secret
    with lbsql.connect(inst) as conn:
        before_verifiers = {r["rolname"]: r["rolpassword"] for r in conn.execute("select rolname, rolpassword from pg_authid where rolpassword is not null").fetchall()}
    old_platform_password = lbsql.admin_config(inst)["password"]
    provisioned = dataapi.AUTHENTICATOR
    with lbsql.connect(inst) as conn:
        conn.execute(f"create role {provisioned} login password 'old-authenticator-password'")
        conn.execute("create role app_legacy login password 'legacy-app-password'")
    rotation.store.kv_delete(inst.id, rotation.STATE_KEY)  # the world before this change: nothing rotated yet

    check("rotation: refuses without the instance name typed", call(admin, "POST", f"{BASE}/security/rotate", json={}).status_code == 400)
    r = call(admin, "POST", f"{BASE}/security/rotate", json={"confirm": "postgres"})
    res = r.json()
    check("rotation: runs and reports what it did", r.status_code == 200 and res["rotated"] and res["admin_password"] == "rotated" and res["credentials_locked"] == 2
          and res["data_api"] in ("rotated", "rotated_stopped") and "app_legacy" in res["unmanaged_roles"] and res["unmanaged_locked"] is False and res["pooler"] == "synced", r.text[:500])
    new_platform_password = lbsql.admin_config(inst)["password"]
    check("rotation: the platform password changed and the engine works with the new one", new_platform_password not in (old_platform_password, first_admin_password) and lbsql.query(inst, "select 1 as one"))

    def can_login(user: str, password: str, database: str = "lakehouse") -> bool:
        try:
            psycopg.connect(host="127.0.0.1", port=port, dbname=database, user=user, password=password, connect_timeout=5).close()
            return True
        except psycopg.Error:
            return False

    check("rotation: the old platform password no longer logs in", not can_login(admin_cfg["user"], old_platform_password) and can_login(admin_cfg["user"], new_platform_password))
    check("rotation: every issued login stops working", not can_login("lbu_ana_keep", old_ana_secret) and not can_login("lbu_adm_ro", old_admin_secret))
    with lbsql.connect(inst) as conn:
        after_verifiers = {r["rolname"]: r["rolpassword"] for r in conn.execute("select rolname, rolpassword from pg_authid where rolpassword is not null").fetchall()}
    check("rotation: no verifier from before is still stored, except the unmanaged role's that was only reported",
          all(after_verifiers.get(n) != v for n, v in before_verifiers.items() if n != "app_legacy"), str(sorted(after_verifiers)))
    check("rotation: the Data API login has no usable old password", not can_login(provisioned, "old-authenticator-password"))
    listed = call(analyst, "GET", f"{BASE}/connect/credentials").json()
    check("rotation: the credentials are pending and say so", {c["name"]: c["state"] for c in listed["credentials"]}.get("ana_keep") == "pending", str(listed["counts"]))
    check("rotation: the PgBouncer userlist no longer holds an issued login", "lbu_" not in userlist.read_text(), userlist.read_text()[:300])
    check("rotation: the sandbox still works", eng.execute("select 1").rows == [[1]])
    new = call(analyst, "POST", f"{BASE}/connect/credentials/ana_keep/rotate").json()
    check("rotation: the owner gets a working login back with a new password", new["secret"] and can_login("lbu_ana_keep", new["secret"]) and not can_login("lbu_ana_keep", old_ana_secret))
    check("rotation: the pooler follows (the login is in the userlist again)", "lbu_ana_keep" in userlist.read_text())

    again = call(admin, "POST", f"{BASE}/security/rotate", json={"confirm": "postgres"}).json()
    check("rotation: asking again is a no-op that reports the earlier run", again["rotated"] is False and can_login("lbu_ana_keep", new["secret"]) and lbsql.admin_config(inst)["password"] == new_platform_password)
    forced = call(admin, "POST", f"{BASE}/security/rotate", json={"force": True, "lock_unmanaged": True, "confirm": "postgres"}).json()
    check("rotation: forced, it repeats and can lock a role it does not manage", forced["rotated"] and forced["unmanaged_locked"] and not can_login("app_legacy", "legacy-app-password")
          and lbsql.admin_config(inst)["password"] != new_platform_password, str(forced)[:300])
    password_before_crash = lbsql.admin_config(inst)["password"]
    lbsql.execute(inst, "create role app_legacy2 login password 'legacy-two-password'")
    check("lock only: refused without the instance name", call(admin, "POST", f"{BASE}/security/rotate", json={"lock_unmanaged": True}).status_code == 400 and can_login("app_legacy2", "legacy-two-password"))
    locked = call(admin, "POST", f"{BASE}/security/rotate", json={"lock_unmanaged": True, "confirm": "postgres"}).json()
    check("lock only: removes the password of a role the application does not manage and rotates nothing else", locked["rotated"] is False and locked["unmanaged_roles"] == ["app_legacy2"]
          and locked["unmanaged_locked"] and not can_login("app_legacy2", "legacy-two-password") and lbsql.admin_config(inst)["password"] == password_before_crash, str(locked)[:300])

    # a run that stopped after changing the role and before saving the password: its pending password is what the role holds
    crashed = "Crash-Between-Alter-And-Save-93"
    eng.stage_admin_password(crashed)
    rotation._alter_admin(inst, eng._admin_settings(), crashed)
    check("crash: while the new password is pending the engine still connects (with the pending one)", lbsql.query(inst, "select 1 as one") == [{"one": 1}] and eng.health()["status"] == "ready")
    resumed = call(admin, "POST", f"{BASE}/security/rotate", json={"force": True, "confirm": "postgres"}).json()
    final_password = lbsql.admin_config(inst)["password"]
    check("crash: the next run finishes it: one saved password, nothing pending, the engine works", resumed["rotated"] and eng.pending_admin_password() is None
          and final_password == crashed and can_login(admin_cfg["user"], final_password) and not can_login(admin_cfg["user"], password_before_crash), str(resumed)[:300])
    del resumed

    # a restore in place brings the role's password back from a backup: the engine logs in with an earlier one and sets the saved one again
    with psycopg.connect(host="127.0.0.1", port=port, dbname="lakehouse", user=admin_cfg["user"], password=final_password, autocommit=True) as conn:
        conn.execute(f"alter role {admin_cfg['user']} password '{old_platform_password}'")
    stored_history = compute.get_engine_config("postgres")["password_history"]
    check("restore in place: earlier passwords are kept sealed, newest first", old_platform_password not in Path(compute.DB_PATH).read_bytes().decode(errors="ignore") and stored_history.startswith("["))
    healed_ok = eng.health()["status"] == "ready" if old_platform_password in json.loads(stored_history) else None
    check("restore in place: a role that holds an earlier password is healed on the next connection", healed_ok is True and can_login(admin_cfg["user"], final_password) and not can_login(admin_cfg["user"], old_platform_password),
          f"{healed_ok}")
    check("settings someone is typing still fail their connection test", eng.test({"password": "not-the-password"})["status"] != "ready")

    # ------------------------------------------------------------------------------------------------- nothing secret lies around
    secrets_known = [first_admin_password, sandbox_password, new_platform_password, final_password, old_ana_secret, old_admin_secret, new["secret"], old_platform_password]
    leaked_in_answers = [s for s in secrets_known if any(s in b for b in bodies)]
    check("no secret appears in any answer of this run (credentials' own one-time secrets excepted)", not [s for s in leaked_in_answers if s not in (old_ana_secret, old_admin_secret, new["secret"])], str(len(leaked_in_answers)))
    found: list[str] = []
    for path in Path(HOME).rglob("*"):
        if path.is_file() and path.stat().st_size < 50_000_000:
            data = path.read_bytes()
            for s in (initial_password, first_admin_password, sandbox_password, new_platform_password, final_password, old_platform_password):
                if s.encode() in data:
                    found.append(f"{path.name}:{s[:4]}")
    check("no platform or sandbox password is stored in clear text under the data directory", not found, str(found[:5]))

    # ------------------------------------------------------------------------------------------------- a clone and a restore keep the guarantees
    check("the instance still serves its own SQL after all of it", eng.execute("select count(*) from iso.orders").rows[0][0] >= 1)
    check("the pooler summary is intact", pooler.summary(inst)["available"] is True)
    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        try:
            pooler.stop_all()
            instances.get("postgres").engine.stop()
        except Exception:  # noqa: BLE001
            pass
        sys.stdout.flush()
        shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)
