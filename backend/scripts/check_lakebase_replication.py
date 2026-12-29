#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for Managed PostgreSQL logical replication, in both directions, against real PostgreSQL clusters. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_lakebase_replication.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled. The managed primary instance is one
side. The other is a second cluster started with the engine's own helpers (PostgreSQL 16 is put first on PATH), an external server as far as the application can tell.
Port offset 880 keeps it clear of a running workspace. Checks:

  in            a source that is refused (metadata address, private address without the allow list), unreachable, with a wrong password, without the REPLICATION attribute,
                with wal_level replica, or missing a publication or a table; a subscription copies the rows, follows inserts, updates and deletes, reaches state r for every
                table, is disabled and enabled again, picks up a new table on refresh, writes its password file again when it is lost, and is dropped with its slot
                on the source (or locally, naming the slot, when the source is down)
  secrets       the source's password is in no connection string (pg_subscription.subconninfo), no WAL segment, no log, no database file, no answer and no audit row: only in
                the vault and a mode 0600 password file, with a password that holds a colon, a backslash and a quote
  cutover       the helper reports tables, worker, lag from the source and the setval statements that move the sequences
  out           publishing needs a restart that is asked for explicitly (never implicit), is idempotent, refuses to be turned off while a logical slot exists, and a restart that
                fails puts the previous settings back. Publications for tables, schemas and all tables, warnings for a table without a primary key, refusals for views,
                system tables and bad names. The replication login works, real rows reach a subscriber on the second cluster, slots and lag are listed, an active slot cannot
                be dropped, an orphan one can
  sandbox       the SQL role cannot create, alter or drop a publication or a subscription, and a guard trigger made before these tags existed is replaced
  restore       held apply workers never run, subscriptions are cut loose from their slot (the slot on the source stays and is named), the hold is lifted with one restart,
                a real clone and a real restore in place (pgBackRest) with a live subscription leave the original streaming and the copy detached,
                the restored replication login cannot log in
  wal           the `wal` block is the only owner of wal_level: archiving alone writes replica, publishing writes logical and the limits, neither writes nothing
  access        a Viewer and a token without lakebase.manage are refused on every route, audit rows exist and hold no secret
"""
import os
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-lakebase-repl-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR", "LAKEHOUSE_PG_PUBLIC_BIND"):
    os.environ.pop(name, None)
os.environ.update({"LAKEHOUSE_HOME": HOME, "LAKEHOUSE_AUTH": "enabled", "LAKEHOUSE_PORT_OFFSET": "880", "LAKEHOUSE_FETCH_ALLOW_HOSTS": "127.0.0.1,localhost"})
PG16 = "/opt/homebrew/opt/postgresql@16/bin"
os.environ["PATH"] = f"{PG16}:{os.environ['PATH']}"  # before any app import: the engine takes the first PostgreSQL on PATH
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from psycopg import sql  # noqa: E402

from app.engines import EngineError, pg_sandbox  # noqa: E402
from app.lakebase import backrest, confd, instances, replication, store, subscriptions, tools, walconf  # noqa: E402
from app.lakebase import sql as lbsql  # noqa: E402
from app.lakebase.errors import LakebaseError  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

SOURCE = "postgres-extsrc"

failures: list[str] = []
bodies: list[str] = []
PRIMARY = "postgres"
BASE = f"/api/lakebase/{PRIMARY}"
REP = f"{BASE}/replication"
SRC_PASSWORD = "p:a\\ss'wd-Zx9"  # a colon, a backslash and a quote: what a password file and a connection string must escape
MARKER = "wd-Zx9"


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail[:400]}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def token(p: dict, **kwargs) -> dict[str, str]:
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='lakebase replication check', lifetime_days=1, **kwargs)[1]}"}


def wait(condition, seconds: float = 40.0, step: float = 0.4):
    """The value of `condition()` once it is truthy, None when it never is."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            value = condition()
        except (psycopg.Error, LakebaseError):
            value = None
        if value:
            return value
        time.sleep(step)
    return None


def main() -> int:
    client = TestClient(app)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    admin = token(owner, all_permissions=True, allow_admin=True)
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == "Viewer")
    viewer = token(settings_store.create_principal("user", "vera@example.com", "vera@example.com", [role_id], []), all_permissions=True)
    reader = token(owner, scopes=["lakebase.read"])
    inst = instances.get(PRIMARY)
    db = lbsql.admin_config(inst)["database"]

    def call(method: str, path: str, h: dict = admin, **kw):
        r = client.request(method, path, headers=h, **kw)
        bodies.append(r.text)
        return r

    def local(statement: str, params=None) -> list[dict]:
        return lbsql.query(inst, statement, params)

    started = call("POST", f"{BASE}/start")
    check("setup: the primary starts", started.status_code == 200 and started.json()["status"] == "ready", started.text)
    check("setup: the instance reports the replication capability", started.json()["capabilities"]["replication"]["available"] is True, started.text)

    # ---- the second cluster: an external server with wal_level logical, a replication role, tables and a publication
    ext = instances.create_clone("extsrc", PRIMARY, "replication check", "owner").engine  # the engine's own helpers run the second cluster: an external server as far as the check goes
    ext.start()
    ecfg = ext._cfg()

    def ext_conn(database: str = "lakehouse") -> psycopg.Connection:
        return psycopg.connect(host="127.0.0.1", port=ecfg["port"], dbname=database, user=ecfg["user"], password=ecfg["password"], autocommit=True)

    with ext_conn("postgres") as c:
        c.execute("alter system set wal_level = 'logical'")
    ext.restart()
    with ext_conn("postgres") as c:
        c.execute(sql.SQL("create role mig_user login replication password {}").format(sql.Literal(SRC_PASSWORD)))
        c.execute("grant pg_read_all_data to mig_user")
        c.execute("create role plain_user login password 'plain-pw'")
        c.execute("grant pg_read_all_data to plain_user")
        c.execute("create database subdb")
    with ext_conn() as c:
        c.execute("create table src_orders (id serial primary key, item text, qty int)")
        c.execute("insert into src_orders (item, qty) values ('apple', 3), ('pear', 5), ('plum', 7)")
        c.execute("create table src_extra (id int primary key, note text)")
        c.execute("insert into src_extra values (1, 'one')")
        c.execute("create table src_two (id int primary key, v text)")
        c.execute("insert into src_two values (1, 'x')")
        c.execute("create publication pub_orders for table src_orders")
        c.execute("create publication pub_two for table src_two")
    check("setup: the external cluster runs with wal_level logical", ext.execute("show wal_level").rows == [["logical"]])

    def source(**over) -> dict:
        return {"host": "127.0.0.1", "port": ecfg["port"], "database": "lakehouse", "user": "mig_user", "password": SRC_PASSWORD, "sslmode": "disable", **over}

    def ext_rows(statement: str) -> list[tuple]:
        with ext_conn() as c:
            return c.execute(statement).fetchall()

    def local_rows(statement: str) -> list[tuple]:
        return [tuple(r.values()) for r in local(statement)]

    # ================================================================================================================ the state before anything is set up
    st = call("GET", REP).json()
    check("status: available, publishing off, wal_level replica, nothing waiting", st["available"] and st["wal_level"] == "replica" and st["settings"]["publishing"] is False
          and st["restart_required"] is False and st["ready_to_publish"] is False and st["schema_publications"] is True, str(st))
    check("status: subscribers are reachable from this machine only, and it says so", st["reach"]["external_subscribers"] is False and st["reach"]["scope"] == "this_machine"
          and st["reach"]["port"] == inst.ports.postgres and "127.0.0.1" in st["reach"]["detail"] and "tunnel" in st["reach"]["detail"], str(st["reach"]))
    check("status: no replication login yet", st["role"]["exists"] is False)
    check("status: a stopped or unknown database is plain", call("GET", REP, params={"database": "nope"}).status_code == 404)

    # ================================================================================================================ sandbox guard, before any replication object exists
    inst.engine.ensure_sandbox(force=True)  # the sandbox role exists before its guard trigger is replaced below
    with lbsql.connect(inst) as c:
        c.execute(sql.SQL("drop event trigger {}").format(sql.Identifier(pg_sandbox.GUARD_TRIGGER)))
        old = [t for t in pg_sandbox.BLOCKED_DDL if "PUBLICATION" not in t and "SUBSCRIPTION" not in t]
        c.execute(sql.SQL("create event trigger {} on ddl_command_start when tag in ({}) execute function {}.{}()").format(
            sql.Identifier(pg_sandbox.GUARD_TRIGGER), sql.SQL(", ").join(sql.Literal(t) for t in old), sql.Identifier(pg_sandbox.GUARD_SCHEMA), sql.Identifier(pg_sandbox.GUARD_FUNCTION)))
    inst.engine.ensure_sandbox(force=True)
    tags = local("select evttags from pg_event_trigger where evtname = %s", (pg_sandbox.GUARD_TRIGGER,))[0]["evttags"]
    check("sandbox: a guard trigger made before the publication tags existed is replaced", sorted(tags) == sorted(pg_sandbox.BLOCKED_DDL), str(tags))
    lbsql.execute(inst, "create table sbx_t (id int)")
    lbsql.execute(inst, f"alter table sbx_t owner to {pg_sandbox.SANDBOX_USER}")
    refusals = []
    for statement in ("create publication sbx_pub for table sbx_t", "create subscription sbx_sub connection 'host=127.0.0.1 port=1 dbname=x' publication p with (connect = false)"):
        try:
            inst.engine.execute(statement)
            refusals.append("ran: " + statement)
        except EngineError as e:
            refusals.append(str(e))
    check("sandbox: the SQL role cannot create a publication or a subscription (the guard says so)", all("permission denied to run" in r for r in refusals), str(refusals))

    # ================================================================================================================ access
    changes = [("PUT", f"{REP}/settings", {"publishing": True}), ("POST", f"{REP}/restart", {"confirm": True}), ("POST", f"{REP}/role", None),
               ("DELETE", f"{REP}/role?confirm=lakebase_replication", None),
               ("POST", f"{REP}/publications", {"name": "x", "mode": "all_tables"}), ("DELETE", f"{REP}/publications/x?confirm=x", None), ("DELETE", f"{REP}/slots/x?confirm=x", None),
               ("POST", f"{REP}/source/test", {"source": source()}),
               ("POST", f"{REP}/subscriptions", {"name": "x", "source": source(), "publications": ["pub_orders"]}), ("PATCH", f"{REP}/subscriptions/x", {"enabled": False}),
               ("POST", f"{REP}/subscriptions/x/refresh", {}), ("DELETE", f"{REP}/subscriptions/x?confirm=x", None)]
    reads = [f"{REP}", f"{REP}/connection", f"{REP}/publications", f"{REP}/tables", f"{REP}/slots", f"{REP}/subscriptions", f"{REP}/subscriptions/x/cutover"]
    for who, h in (("Viewer", viewer), ("a token without lakebase.manage", reader)):
        codes = [client.request(m, p, headers=h, json=b).status_code for m, p, b in changes]
        check(f"access: {who} is refused on every change", all(c in (401, 403) for c in codes), str(codes))
        codes = [client.get(p, headers=h).status_code for p in reads]
        check(f"access: {who} is refused on every read (they show sources, slots and logins)", all(c in (401, 403) for c in codes), str(codes))
    check("access: unauthenticated is refused", client.get(REP).status_code in (401, 403))

    # ================================================================================================================ in: the source is checked before anything is created
    t = call("POST", f"{REP}/source/test", json={"source": source(password="wrong")})
    check("in: a wrong password is a plain error that does not echo the password", t.status_code == 400 and t.json()["code"] == "source_unreachable" and "password authentication failed" in t.json()["detail"]
          and "wrong" not in t.json()["detail"], t.text)
    t = call("POST", f"{REP}/source/test", json={"source": source(port=1)})
    check("in: an unreachable source is a plain error", t.status_code == 400 and t.json()["code"] == "source_unreachable" and t.json()["detail"].startswith("Could not connect to the source"), t.text)
    t = call("POST", f"{REP}/source/test", json={"source": source(host="169.254.169.254")})
    check("in: the cloud metadata address is refused, even with the allow list", t.status_code == 400 and t.json()["code"] == "source_refused", t.text)
    os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = ""
    t = call("POST", f"{REP}/source/test", json={"source": source()})
    os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = "127.0.0.1,localhost"
    check("in: a loopback source is refused unless LAKEHOUSE_FETCH_ALLOW_HOSTS lists it", t.status_code == 400 and t.json()["code"] == "source_refused", t.text)
    t = call("POST", f"{REP}/source/test", json={"source": source(sslmode="bogus")})
    check("in: an unknown TLS mode is refused", t.status_code == 422, t.text)
    t = call("POST", f"{REP}/source/test", json={"source": source(user="plain_user", password="plain-pw"), "publications": ["pub_orders"]})
    check("in: a role without REPLICATION is named", t.status_code == 200 and t.json()["can_replicate"] is False and any("REPLICATION" in p for p in t.json()["problems"]), t.text)
    t = call("POST", f"{REP}/source/test", json={"source": source(), "publications": ["pub_orders", "nope"]})
    check("in: a publication the source lacks is named", any("nope" in p for p in t.json()["problems"]), t.text)
    t = call("POST", f"{REP}/source/test", json={"source": source(), "publications": ["pub_orders"]})
    j = t.json()
    check("in: the tables that do not exist here yet are listed, and the check says not ok", t.status_code == 200 and j["ok"] is False and j["missing_locally"] == ["public.src_orders"]
          and j["wal_level"] == "logical" and j["can_replicate"] is True, t.text)
    cfg = lbsql.admin_config(inst)
    t = call("POST", f"{REP}/source/test", json={"source": {"host": "127.0.0.1", "port": inst.ports.postgres, "database": db, "user": cfg["user"], "password": cfg["password"], "sslmode": "disable"}})
    check("in: a source with wal_level replica and no publication is told what to change", t.status_code == 200 and any("wal_level" in p for p in t.json()["problems"])
          and any("no publication" in p for p in t.json()["problems"]), t.text)
    refused = call("POST", f"{REP}/subscriptions", json={"name": "migrate", "source": source(), "publications": ["pub_orders"]})
    check("in: creating before the tables exist is refused and leaves no secret or file behind", refused.status_code == 400 and refused.json()["code"] == "source_not_ready"
          and not [n for n in store.secret_names(inst.id) if n.startswith("replication.")] and not list(instances.work_dir(inst, "replication").iterdir()), refused.text)

    lbsql.execute(inst, "create table src_orders (id serial primary key, item text, qty int)")
    lbsql.execute(inst, "create table src_extra (id int primary key, note text)")
    lbsql.execute(inst, "create table src_two (id int primary key, v text)")
    t = call("POST", f"{REP}/source/test", json={"source": source(), "publications": ["pub_orders"]})
    check("in: with the table in place the source is ok", t.json()["ok"] is True and t.json()["problems"] == [] and t.json()["missing_locally"] == [], t.text)

    # ================================================================================================================ in: create, copy, follow
    bad = call("POST", f"{REP}/subscriptions", json={"name": "Bad-Name", "source": source(), "publications": ["pub_orders"]})
    check("in: a bad subscription name is refused", bad.status_code == 400 and bad.json()["code"] == "invalid_name", bad.text)
    made = call("POST", f"{REP}/subscriptions", json={"name": "migrate", "source": source(), "publications": ["pub_orders"]})
    check("in: the subscription is created", made.status_code == 200 and made.json()["created"] is True and made.json()["slot_name"] == "migrate", made.text)
    again = call("POST", f"{REP}/subscriptions", json={"name": "migrate", "source": source(), "publications": ["pub_orders"]})
    check("in: the same name again is a conflict", again.status_code == 409 and again.json()["code"] == "subscription_exists", again.text)

    def sub(name: str = "migrate") -> dict | None:
        rows = call("GET", f"{REP}/subscriptions").json()["items"]
        return next((s for s in rows if s["name"] == name), None)

    streaming = wait(lambda: (s := sub()) and s["state"] == "streaming" and s["tables"]["total"] == 1 and s["tables"]["ready"] == 1 and s)
    check("in: every table reaches state r and the apply worker streams", bool(streaming), str(sub()))
    check("in: the initial rows were copied", local_rows("select item, qty from src_orders order by id") == [("apple", 3), ("pear", 5), ("plum", 7)], str(local_rows("select * from src_orders")))
    with ext_conn() as c:
        c.execute("insert into src_orders (item, qty) values ('fig', 9), ('kiwi', 1)")
        c.execute("update src_orders set qty = 30 where item = 'apple'")
        c.execute("delete from src_orders where item = 'pear'")
    expected = [("apple", 30), ("plum", 7), ("fig", 9), ("kiwi", 1)]
    check("in: inserts, an update and a delete follow", bool(wait(lambda: local_rows("select item, qty from src_orders order by id") == expected)), str(local_rows("select * from src_orders order by id")))
    s = sub()
    check("in: the list shows the source without a secret, and the slot, publications and state",
          s["source"]["host"] == "127.0.0.1" and s["source"]["user"] == "mig_user" and s["source"]["database"] == "lakehouse" and s["slot_name"] == "migrate"
          and s["publications"] == ["pub_orders"] and s["passfile"] is True and s["password_in_catalog"] is False and s["errors"] in (0, None), str(s))

    # ---- secrets
    conninfo = local("select subconninfo from pg_subscription where subname = 'migrate'")[0]["subconninfo"]
    check("secrets: the stored connection string names the password file and holds no password", "passfile=" in conninfo and "password=" not in conninfo and MARKER not in conninfo
          and "hostaddr=127.0.0.1" in conninfo and "host=127.0.0.1" in conninfo, conninfo)
    pf = next(instances.work_dir(inst, "replication").glob("*.pgpass"))
    check("secrets: the password file is mode 0600 and escapes the colon and backslash", stat.S_IMODE(pf.stat().st_mode) == 0o600
          and pf.read_text().strip() == f"127.0.0.1:{ecfg['port']}:*:mig_user:p\\:a\\\\ss'wd-Zx9", pf.read_text())
    check("secrets: the vault holds the password (sealed) and nothing else does", store.secret_get(inst.id, subscriptions._secret_name(db, "migrate")) == SRC_PASSWORD)
    lbsql.execute(inst, "checkpoint")
    leaks = []
    for root in (inst.cluster_dir, Path(store.path()).parent, inst.engine.log_file.parent):
        for f in Path(root).rglob("*"):
            if f.is_file() and f != pf and f.stat().st_size < 64 * 1024 * 1024:
                try:
                    if MARKER.encode() in f.read_bytes():
                        leaks.append(str(f))
                except OSError:
                    pass
    check("secrets: the password is in no WAL segment, log, database file or Managed PostgreSQL store", leaks == [], str(leaks))
    check("secrets: no answer of this run carried the password", all(MARKER not in b for b in bodies))

    # ---- cutover
    cut = wait(lambda: (c := call("GET", f"{REP}/subscriptions/migrate/cutover").json()) and c["ready"] and c)
    check("cutover: ready once every table is r, the worker runs and the source lag is small", bool(cut), str(call("GET", f"{REP}/subscriptions/migrate/cutover").json()))
    cut = call("GET", f"{REP}/subscriptions/migrate/cutover").json()
    check("cutover: it names the four checks and the lag from the source", [c["id"] for c in cut["checks"]] == ["enabled", "worker", "tables", "lag"] and cut["lag"]["known"] is True
          and isinstance(cut["lag"]["bytes"], int) and cut["tables"] == {"total": 1, "ready": 1, "truncated": False} and len(cut["steps"]) == 5, str(cut))
    check("cutover: it offers the statement that moves the sequence", len(cut["sequences"]) == 1 and "setval" in cut["sequences"][0] and "src_orders" in cut["sequences"][0], str(cut["sequences"]))
    before = local_rows("select last_value from src_orders_id_seq")
    local(cut["sequences"][0])
    nxt = local_rows("select nextval('src_orders_id_seq')")[0][0]
    check("cutover: after that statement the next id is above every copied id", before == [(1,)] and nxt == local_rows("select max(id) + 1 from src_orders")[0][0], f"{before} {nxt}")
    local("select setval('src_orders_id_seq', 1, false)")

    # ---- disable, enable, refresh, a lost password file
    off = call("PATCH", f"{REP}/subscriptions/migrate", json={"enabled": False})
    check("in: a subscription is disabled", off.status_code == 200 and off.json()["enabled"] is False and wait(lambda: sub()["state"] == "disabled"), off.text)
    with ext_conn() as c:
        c.execute("insert into src_orders (item, qty) values ('lime', 2)")
    time.sleep(1.5)
    check("in: nothing arrives while it is disabled", local_rows("select count(*) from src_orders where item = 'lime'") == [(0,)])
    cut_off = call("GET", f"{REP}/subscriptions/migrate/cutover").json()
    check("cutover: a disabled subscription is not ready and says why", cut_off["ready"] is False and any(c["id"] == "enabled" and not c["ok"] and "disabled" in c["detail"] for c in cut_off["checks"]), str(cut_off["checks"]))
    pf.unlink()
    on = call("PATCH", f"{REP}/subscriptions/migrate", json={"enabled": True})
    check("in: enabling writes a lost password file again from the vault, mode 0600", on.status_code == 200 and pf.exists() and stat.S_IMODE(pf.stat().st_mode) == 0o600
          and pf.read_text().strip().endswith(":mig_user:p\\:a\\\\ss'wd-Zx9"), on.text)
    check("in: enabled again, it catches up", bool(wait(lambda: local_rows("select count(*) from src_orders where item = 'lime'") == [(1,)])))
    with ext_conn() as c:
        c.execute("alter publication pub_orders add table src_extra")
    nothing = call("POST", f"{REP}/subscriptions/migrate/refresh", json={"copy_data": True})
    check("in: refresh pulls in the table added to the publication", nothing.status_code == 200 and bool(wait(lambda: local_rows("select note from src_extra") == [("one",)])), nothing.text)
    check("in: and both tables are ready", bool(wait(lambda: (s := sub()) and s["tables"]["total"] == 2 and s["tables"]["ready"] == 2)), str(sub()))
    miss = call("PATCH", f"{REP}/subscriptions/nope", json={"enabled": False})
    check("in: an unknown subscription is a plain 404", miss.status_code == 404 and miss.json()["code"] == "subscription_not_found", miss.text)

    # ---- drop: the slot on the source goes with it; with the source down only a local drop is possible and it names the slot
    two = call("POST", f"{REP}/subscriptions", json={"name": "second", "source": source(), "publications": ["pub_two"], "copy_data": True})
    check("in: a second subscription is created", two.status_code == 200, two.text)
    check("in: it is ready", bool(wait(lambda: (s := sub("second")) and s["state"] == "streaming")), str(sub("second")))
    ext.stop()
    wrong = call("DELETE", f"{REP}/subscriptions/second?confirm=nope")
    check("drop: the typed name is required", wrong.status_code == 400 and wrong.json()["code"] == "confirmation_required", wrong.text)
    down = call("DELETE", f"{REP}/subscriptions/second?confirm=second")
    check("drop: with the source down the answer is plain and points at the local drop", down.status_code == 400 and "without its slot" in down.json()["detail"] and sub("second") is not None, down.text)
    local_drop = call("DELETE", f"{REP}/subscriptions/second?confirm=second&force_local=true")
    check("drop: a local drop forgets the subscription, the password file and the secret and names the slot left on the source", local_drop.status_code == 200 and local_drop.json()["dropped"] is True
          and local_drop.json()["slot_left_on_source"] == "second" and sub("second") is None
          and subscriptions._secret_name(db, "second") not in store.secret_names(inst.id) and not subscriptions._passfile(inst, db, "second").exists(), local_drop.text)
    ext.start()
    check("drop: the slot is still on the source after a local drop", ext_rows("select slot_name from pg_replication_slots where slot_name = 'second'") == [("second",)])
    with ext_conn() as c:
        c.execute("select pg_drop_replication_slot('second')")
    gone = call("DELETE", f"{REP}/subscriptions/migrate?confirm=migrate")
    check("drop: the subscription goes and so does its slot on the source", gone.status_code == 200 and gone.json()["dropped"] is True and gone.json()["slot_left_on_source"] is None
          and ext_rows("select count(*) from pg_replication_slots") == [(0,)], gone.text)
    check("drop: its password file and secret are gone and the list is empty", not pf.exists() and not [n for n in store.secret_names(inst.id) if n.startswith("replication.")]
          and call("GET", f"{REP}/subscriptions").json()["items"] == [])
    check("drop: dropping it again answers dropped false", call("DELETE", f"{REP}/subscriptions/migrate?confirm=migrate").json()["dropped"] is False)
    check("drop: the rows stay in the target tables", local_rows("select count(*) from src_orders")[0][0] >= 4)

    # ================================================================================================================ out: publishing
    pubs = call("GET", f"{REP}/publications")
    check("out: no publication yet, and a plain empty list", pubs.status_code == 200 and pubs.json()["items"] == [] and pubs.json()["truncated"] is False, pubs.text)
    bad_settings = call("PUT", f"{REP}/settings", json={"max_wal_senders": 2})
    check("out: a limit outside its bounds is refused with the bounds", bad_settings.status_code == 400 and "4 to 100" in bad_settings.json()["detail"], bad_settings.text)
    on = call("PUT", f"{REP}/settings", json={"publishing": True})
    check("out: turning publishing on writes the settings and says a restart is waiting, without restarting",
          on.status_code == 200 and on.json()["changed"] is True and on.json()["restart_required"] is True and "wal_level" in on.json()["pending"] and on.json()["wal_level"] == "replica"
          and on.json()["ready_to_publish"] is False, on.text)
    block = confd.read_sections(inst.cluster_dir).get("wal", {})
    check("out: the wal block holds wal_level logical, the limits and a finite slot cap", confd.get_setting(inst.cluster_dir, "wal", "wal_level") == "logical"
          and block.get("max_wal_senders") == "10" and block.get("max_replication_slots") == "10" and confd.get_setting(inst.cluster_dir, "wal", "max_slot_wal_keep_size") == "10GB", str(block))
    check("out: sending the same values again changes nothing", call("PUT", f"{REP}/settings", json={"publishing": True}).json()["changed"] is False)
    check("out: the server did not restart by itself", local("show wal_level")[0]["wal_level"] == "replica")
    nope = call("POST", f"{REP}/restart", json={"confirm": False})
    check("out: the restart needs confirm true", nope.status_code == 400 and nope.json()["code"] == "confirmation_required", nope.text)

    # a restart that fails puts the settings of the running server back
    real_restart = inst.engine.restart
    attempts: list[int] = []

    def failing_restart() -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise EngineError("simulated start failure")
        real_restart()

    inst.engine.restart = failing_restart  # type: ignore[method-assign]
    failed = call("POST", f"{REP}/restart", json={"confirm": True})
    del inst.engine.restart
    check("out: a restart that fails is reported, the previous settings are put back and the server runs again", failed.status_code == 503 and failed.json()["code"] == "restart_failed"
          and "previous settings were put back" in failed.json()["detail"] and len(attempts) == 2 and walconf.load(inst)["publishing"] is False
          and "wal" not in confd.read_sections(inst.cluster_dir) and local("show wal_level")[0]["wal_level"] == "replica", failed.text)
    call("PUT", f"{REP}/settings", json={"publishing": True})
    done = call("POST", f"{REP}/restart", json={"confirm": True})
    check("out: the confirmed restart applies wal_level logical", done.status_code == 200 and done.json()["restarted"] is True and done.json()["wal_level"] == "logical"
          and done.json()["restart_required"] is False and done.json()["ready_to_publish"] is True, done.text)
    again = call("POST", f"{REP}/restart", json={"confirm": True})
    check("out: a second restart is refused, nothing is waiting", again.status_code == 409 and again.json()["code"] == "no_restart_needed", again.text)

    lbsql.execute(inst, "create table local_nopk (a int, b text)")
    lbsql.execute(inst, "create view local_view as select * from src_orders")
    c1 = call("POST", f"{REP}/publications", json={"name": "pub_orders", "mode": "tables", "tables": [{"schema": "public", "name": "src_orders"}, {"schema": "public", "name": "local_nopk"}]})
    check("out: a publication for chosen tables is created and warns about the table without a primary key",
          c1.status_code == 200 and c1.json()["created"] is True and len(c1.json()["warnings"]) == 1 and "local_nopk" in c1.json()["warnings"][0], c1.text)
    check("out: the same name again answers created false", call("POST", f"{REP}/publications", json={"name": "pub_orders", "mode": "all_tables"}).json()["created"] is False)
    c2 = call("POST", f"{REP}/publications", json={"name": "pub_schema", "mode": "schemas", "schemas": ["public"], "publish": ["insert"]})
    c3 = call("POST", f"{REP}/publications", json={"name": "pub_all", "mode": "all_tables", "via_root": True})
    check("out: a schema publication and an all-tables publication are created", c2.json()["created"] is True and c3.json()["created"] is True, f"{c2.text} {c3.text}")
    listed = {p["name"]: p for p in call("GET", f"{REP}/publications").json()["items"]}
    check("out: the list shows scope, operations, owner and a table sample", set(listed) == {"pub_orders", "pub_schema", "pub_all"} and listed["pub_schema"]["schemas"] == ["public"]
          and listed["pub_schema"]["insert"] is True and listed["pub_schema"]["update"] is False and listed["pub_all"]["all_tables"] is True and listed["pub_all"]["via_root"] is True
          and listed["pub_orders"]["table_count"] == 2 and "public.src_orders" in listed["pub_orders"]["sample"] and listed["pub_orders"]["owner"] == cfg["user"], str(listed))
    tabs = {(t["schema"], t["name"]): t for t in call("GET", f"{REP}/tables").json()["tables"]}
    check("out: the table list marks primary keys and the publications holding a table", tabs[("public", "src_orders")]["primary_key"] is True and tabs[("public", "local_nopk")]["primary_key"] is False
          and "pub_orders" in tabs[("public", "src_orders")]["publications"] and ("public", "local_view") not in tabs and not any(s in ("information_schema", "lakebase_guard") for s, _ in tabs), str(list(tabs)[:8]))
    refusals = {
        "unknown table": ({"name": "p1", "mode": "tables", "tables": [{"schema": "public", "name": "nope"}]}, 404, "table_not_found"),
        "a view": ({"name": "p2", "mode": "tables", "tables": [{"schema": "public", "name": "local_view"}]}, 400, "table_not_allowed"),
        "a system table": ({"name": "p3", "mode": "tables", "tables": [{"schema": "pg_catalog", "name": "pg_class"}]}, 400, "table_not_allowed"),
        "the guard schema": ({"name": "p4", "mode": "schemas", "schemas": ["lakebase_guard"]}, 400, "schema_not_allowed"),
        "an unknown schema": ({"name": "p5", "mode": "schemas", "schemas": ["nope"]}, 404, "schema_not_found"),
        "no tables": ({"name": "p6", "mode": "tables", "tables": []}, 400, "tables_required"),
        "a bad name": ({"name": "Bad Name", "mode": "all_tables"}, 400, "invalid_name"),
        "an injection in the name": ({"name": 'x"; drop table src_orders; --', "mode": "all_tables"}, 400, "invalid_name"),
        "no operations": ({"name": "p7", "mode": "all_tables", "publish": []}, 400, "invalid_operations"),
    }
    for label, (body, status_code, code) in refusals.items():
        r = call("POST", f"{REP}/publications", json=body)
        check(f"out: {label} is refused", r.status_code == status_code and r.json().get("code") == code, r.text)
    check("out: the refusals created nothing", {p["name"] for p in call("GET", f"{REP}/publications").json()["items"]} == {"pub_orders", "pub_schema", "pub_all"}
          and local_rows("select count(*) from src_orders")[0][0] >= 4)
    check("out: the SQL role still cannot touch them", all("permission denied to run" in (str(e)) for e in [_refuse(inst, "drop publication pub_orders"), _refuse(inst, "alter publication pub_orders add table sbx_t")]))

    # ---- the replication login and a real subscriber on the second cluster
    role = call("POST", f"{REP}/role")
    password = role.json().get("password", "")
    check("out: the replication login is created with a password shown once", role.status_code == 200 and role.json()["created"] is True and len(password) >= 24, role.text)
    cfg = lbsql.admin_config(inst)

    def as_role(pw: str):
        return psycopg.connect(host="127.0.0.1", port=inst.ports.postgres, dbname=db, user=replication.ROLE, password=pw, connect_timeout=5)

    with as_role(password) as c:
        attrs = c.execute("select rolreplication, rolsuper, rolcreaterole, rolbypassrls from pg_roles where rolname = current_user").fetchone()
    check("out: the login can replicate and is nothing else", attrs == (True, False, False, False), str(attrs))
    rotated = call("POST", f"{REP}/role")
    try:
        as_role(password).close()
        old_works = True
    except psycopg.OperationalError:
        old_works = False
    check("out: a second request gives a new password and the old one stops working", rotated.json()["created"] is False and rotated.json()["password"] != password and old_works is False, rotated.text)
    password = rotated.json()["password"]
    st = call("GET", REP).json()
    check("out: status shows the login without a secret", st["role"] == {"name": "lakebase_replication", "exists": True, "replication": True} and password not in str(st))
    conn_info = call("GET", f"{REP}/connection").json()
    check("out: connection details name the address and give a statement with a password file, never a password", conn_info["host"] == "127.0.0.1" and conn_info["port"] == inst.ports.postgres
          and conn_info["role"] == "lakebase_replication" and "passfile=" in conn_info["sql"] and "password=" not in conn_info["sql"] and password not in conn_info["sql"] and "pub_all" in conn_info["sql"], str(conn_info))

    passfile = Path(HOME) / "out.pgpass"
    passfile.write_text(f"127.0.0.1:{inst.ports.postgres}:*:lakebase_replication:{password}\n")
    passfile.chmod(0o600)
    with ext_conn("subdb") as c:
        c.execute("create table src_orders (id int primary key, item text, qty int)")
        c.execute("create table local_nopk (a int, b text)")
        c.execute(sql.SQL("create subscription from_lakebase connection {} publication pub_orders").format(
            sql.Literal(f"host=127.0.0.1 port={inst.ports.postgres} dbname={db} user=lakebase_replication passfile={passfile} sslmode=disable")))
    expected_rows = local_rows("select id, item, qty from src_orders order by id")

    def subscriber_rows() -> list[tuple]:
        with ext_conn("subdb") as c:
            return c.execute("select id, item, qty from src_orders order by id").fetchall()

    check("out: a subscriber on the second cluster receives the existing rows", bool(wait(lambda: subscriber_rows() == expected_rows)), f"{subscriber_rows()} vs {expected_rows}")
    local("insert into src_orders (id, item, qty) values (100, 'new', 1)")
    local("update src_orders set qty = qty + 1 where id = 100")
    check("out: and the changes that follow", bool(wait(lambda: (100, "new", 2) in subscriber_rows())), str(subscriber_rows()))
    slots = call("GET", f"{REP}/slots").json()["items"]
    mine = next((s for s in slots if s["name"] == "from_lakebase"), None)
    check("out: the slot is listed as logical, active, with its plugin and lag", mine is not None and mine["type"] == "logical" and mine["active"] is True and mine["plugin"] == "pgoutput"
          and isinstance(mine["lag_bytes"], int) and mine["database"] == db, str(slots))
    busy = call("DELETE", f"{REP}/slots/from_lakebase?confirm=from_lakebase")
    check("out: a slot in use cannot be dropped", busy.status_code == 409 and busy.json()["code"] == "slot_active", busy.text)
    local("select pg_create_logical_replication_slot('orphan', 'pgoutput')")
    orphan = next(s for s in call("GET", f"{REP}/slots").json()["items"] if s["name"] == "orphan")
    check("out: an orphan slot is listed as inactive", orphan["active"] is False, str(orphan))
    check("out: dropping it needs the typed name", call("DELETE", f"{REP}/slots/orphan?confirm=x").status_code == 400)
    check("out: it drops, and dropping again answers dropped false", call("DELETE", f"{REP}/slots/orphan?confirm=orphan").json()["dropped"] is True
          and call("DELETE", f"{REP}/slots/orphan?confirm=orphan").json()["dropped"] is False)
    blocked = call("PUT", f"{REP}/settings", json={"publishing": False})
    check("out: publishing cannot be turned off while a logical slot exists", blocked.status_code == 409 and blocked.json()["code"] == "slots_exist", blocked.text)
    with ext_conn("subdb") as c:
        c.execute("alter subscription from_lakebase disable")
        c.execute("alter subscription from_lakebase set (slot_name = none)")
        c.execute("drop subscription from_lakebase")
    wait(lambda: local("select active from pg_replication_slots where slot_name = 'from_lakebase'")[0]["active"] is False)
    local("select pg_drop_replication_slot('from_lakebase')")
    off = call("PUT", f"{REP}/settings", json={"publishing": False})
    check("out: once the slots are gone it turns off, with a restart waiting", off.status_code == 200 and off.json()["restart_required"] is True and "wal" not in confd.read_sections(inst.cluster_dir), off.text)
    call("POST", f"{REP}/restart", json={"confirm": True})
    check("out: after the restart wal_level is replica again", call("GET", REP).json()["wal_level"] == "replica")

    # ================================================================================================================ restore: held workers, detached subscriptions, the restored login
    with ext_conn() as c:
        c.execute("create table src_hook (id int primary key, v text)")
        c.execute("insert into src_hook values (1, 'a')")
        c.execute("create publication pub_hook for table src_hook")
    lbsql.execute(inst, "create table src_hook (id int primary key, v text)")
    hooked = call("POST", f"{REP}/subscriptions", json={"name": "hooked", "source": source(), "publications": ["pub_hook"]})
    check("restore: a subscription to cut loose is created", hooked.status_code == 200 and bool(wait(lambda: (s := sub("hooked")) and s["state"] == "streaming")), hooked.text)
    check("restore: an instance with a subscription holds the apply workers of a restore", subscriptions.may_have(inst) is True)
    subscriptions.hold(inst)
    inst.engine.restart()
    check("restore: the hold keeps every apply worker from starting", local("show max_logical_replication_workers")[0]["max_logical_replication_workers"] == "0"
          and sub("hooked")["worker"]["running"] is False and sub("hooked")["enabled"] is True)
    with ext_conn() as c:
        c.execute("insert into src_hook values (2, 'b')")
    time.sleep(1.5)
    check("restore: nothing is applied and the slot on the source stays untouched", local_rows("select count(*) from src_hook") == [(1,)])
    cut_loose = subscriptions.detach_all(inst)
    row = local("select subenabled, subslotname from pg_subscription where subname = 'hooked'")[0]
    check("restore: every subscription is disabled and cut loose from its slot", cut_loose == [f"{db}/hooked"] and row == {"subenabled": False, "subslotname": None}, str(row))
    subscriptions.release(inst)
    check("restore: the hold is lifted with one restart and the workers are back", local("show max_logical_replication_workers")[0]["max_logical_replication_workers"] != "0"
          and confd.get_setting(inst.cluster_dir, subscriptions.HOLD_SECTION, "max_logical_replication_workers") is None)
    s = sub("hooked")
    check("restore: the list says detached and names the slot the source still holds", s["state"] == "detached" and s["detached"] is True and s["detached_slot"] == "hooked", str(s))
    check("restore: the slot is still on the source, unused", ext_rows("select active from pg_replication_slots where slot_name = 'hooked'") == [(False,)])
    enable = call("PATCH", f"{REP}/subscriptions/hooked", json={"enabled": True})
    check("restore: a detached subscription cannot be enabled", enable.status_code == 409 and enable.json()["code"] == "subscription_detached", enable.text)
    started_at = local("select pg_postmaster_start_time() as t")[0]["t"]
    subscriptions.release(inst)
    check("restore: releasing without a hold restarts nothing", local("select pg_postmaster_start_time() as t")[0]["t"] == started_at)
    removed = call("DELETE", f"{REP}/subscriptions/hooked?confirm=hooked")
    check("restore: it drops without contacting the source and names the slot to drop there", removed.status_code == 200 and removed.json()["slot_left_on_source"] == "hooked", removed.text)
    with ext_conn() as c:
        c.execute("select pg_drop_replication_slot('hooked')")
    role_again = call("POST", f"{REP}/role").json()["password"]
    replication.lock_role(inst)
    try:
        as_role(role_again).close()
        can_log_in = True
    except psycopg.OperationalError:
        can_log_in = False
    check("restore: a restored replication login cannot log in until a new password is issued", can_log_in is False)
    check("restore: issuing a password again unlocks it", as_role(call("POST", f"{REP}/role").json()["password"]).close() is None)
    gone = call("DELETE", f"{REP}/role?confirm=wrong")
    check("out: dropping the login needs its typed name", gone.status_code == 400 and gone.json()["code"] == "confirmation_required", gone.text)
    check("out: it drops, and dropping again answers dropped false", call("DELETE", f"{REP}/role?confirm=lakebase_replication").json()["dropped"] is True
          and call("DELETE", f"{REP}/role?confirm=lakebase_replication").json()["dropped"] is False)

    # ================================================================================================================ wal: one owner of wal_level
    check("wal: neither archiving nor publishing writes nothing", walconf.desired({**walconf.DEFAULTS}, archiving=False) == {})
    check("wal: archiving alone writes replica", walconf.desired({**walconf.DEFAULTS}, archiving=True) == {"wal_level": "replica"})
    check("wal: publishing writes logical, the limits and a finite cap, with or without archiving",
          walconf.desired({**walconf.DEFAULTS, "publishing": True}, archiving=True) == walconf.desired({**walconf.DEFAULTS, "publishing": True}, archiving=False)
          == {"wal_level": "logical", "max_wal_senders": 10, "max_replication_slots": 10, "max_slot_wal_keep_size": "10GB"})
    try:
        keys = set(backrest.archive_section(inst, {"archive_timeout_seconds": 60}))
    except LakebaseError:
        keys = None  # pgBackRest is not installed here: the sync below is skipped too
    if keys is not None:
        check("wal: the backrest block no longer sets wal_level", "wal_level" not in keys and {"archive_mode", "archive_command", "archive_timeout"} <= keys, str(keys))
        store.kv_set(inst.id, backrest.STANZA_KEY, {"identity": backrest.identity(inst, backrest.settings(inst)["repo"]), "encrypted": False, "at": store.now()})
        try:
            backrest.sync_server_settings(inst)
            check("wal: with archiving set up the wal block holds replica, and the backrest block holds no wal_level",
                  confd.get_setting(inst.cluster_dir, "wal", "wal_level") == "replica" and confd.get_setting(inst.cluster_dir, "backrest", "wal_level") is None
                  and confd.get_setting(inst.cluster_dir, "backrest", "archive_mode") == "on")
            call("PUT", f"{REP}/settings", json={"publishing": True})
            check("wal: publishing on top of archiving writes logical", confd.get_setting(inst.cluster_dir, "wal", "wal_level") == "logical"
                  and confd.get_setting(inst.cluster_dir, "backrest", "archive_mode") == "on")
            call("PUT", f"{REP}/settings", json={"publishing": False})
            check("wal: publishing off again goes back to replica while archiving stays", confd.get_setting(inst.cluster_dir, "wal", "wal_level") == "replica")
        finally:
            store.kv_delete(inst.id, backrest.STANZA_KEY)
            confd.write_section(inst.cluster_dir, "backrest", {})
            confd.write_section(inst.cluster_dir, "wal", {})

    # ================================================================================================================ restore: a real clone and a real restore in place, with a live subscription
    if tools.status("pgbackrest")["found"]:
        backups = f"{BASE}/backups"
        call("PUT", f"{backups}/settings", json={"encrypted": False})
        armed = call("POST", f"{backups}/archiving", json={"restart": True})
        check("restore: archiving is on for the real restores", armed.status_code == 200, armed.text)
        with ext_conn() as c:
            c.execute("create table src_live (id int primary key, v text)")
            c.execute("insert into src_live values (1, 'a')")
            c.execute("create publication pub_live for table src_live")
        lbsql.execute(inst, "create table src_live (id int primary key, v text)")
        live = call("POST", f"{REP}/subscriptions", json={"name": "live", "source": source(), "publications": ["pub_live"]})
        check("restore: a live subscription exists", live.status_code == 200 and bool(wait(lambda: (s := sub("live")) and s["state"] == "streaming")), live.text)
        run = call("POST", f"{backups}/run", json={"type": "full"})
        run_id = run.json()["run"]["id"] if run.status_code in (200, 202) else None
        check("restore: a full backup finishes", run_id is not None and bool(wait(lambda: call("GET", f"{backups}/runs/{run_id}").json()["status"] == "ok", 240)), run.text)

        def job_done(job_id: str) -> dict:
            wait(lambda: call("GET", f"{backups}/restores/{job_id}").json()["status"] != "running", 400, 2.0)
            return call("GET", f"{backups}/restores/{job_id}").json()

        started = call("POST", f"{backups}/restore", json={"mode": "new_instance", "target_type": "latest", "name": "rcopy"})
        job = job_done(started.json()["job"]["id"]) if started.status_code == 202 else {"status": "refused", "error": started.text}
        check("restore: the clone is created", job["status"] == "succeeded", str(job))
        if job["status"] == "succeeded":
            clone = instances.get("postgres-rcopy")
            row = lbsql.query(clone, "select subname, subenabled, subslotname from pg_subscription")
            check("restore: the clone holds the subscription, disabled and cut loose from its slot", row == [{"subname": "live", "subenabled": False, "subslotname": None}], str(row))
            check("restore: the hold is lifted on the clone and nothing of it is left in lakebase.conf", lbsql.query(clone, "show max_logical_replication_workers")[0]["max_logical_replication_workers"] != "0"
                  and subscriptions.HOLD_SECTION not in confd.read_sections(clone.cluster_dir) and "wal" not in confd.read_sections(clone.cluster_dir))
            check("restore: the clone's replication login cannot log in", lbsql.query(clone, "select rolcanlogin from pg_roles where rolname = 'lakebase_replication'") in ([], [{"rolcanlogin": False}]))
            with ext_conn() as c:
                c.execute("insert into src_live values (2, 'b')")
            check("restore: the original still streams, and the source still has one active slot of it", bool(wait(lambda: local_rows("select count(*) from src_live") == [(2,)]))
                  and ext_rows("select count(*), bool_and(active) from pg_replication_slots where slot_name = 'live'") == [(1, True)])
            check("restore: the clone never applied the row the source sent afterwards", lbsql.query(clone, "select count(*) as n from src_live")[0]["n"] == 1)
        placed = call("POST", f"{backups}/restore", json={"mode": "in_place", "target_type": "latest", "confirm": PRIMARY})
        place_job = job_done(placed.json()["job"]["id"]) if placed.status_code == 202 else {"status": "refused", "error": placed.text}
        check("restore: the in place restore succeeds", place_job["status"] == "succeeded", str(place_job))
        s = sub("live")
        check("restore: afterwards the subscription is cut loose and names the slot that is still on the source", s is not None and s["state"] == "detached" and s["detached_slot"] == "live", str(s))
        check("restore: the slot on the source is unused, and the hold of the restore is gone", ext_rows("select active from pg_replication_slots where slot_name = 'live'") == [(False,)]
              and subscriptions.HOLD_SECTION not in confd.read_sections(inst.cluster_dir) and local("show max_logical_replication_workers")[0]["max_logical_replication_workers"] != "0")
        gone = call("DELETE", f"{REP}/subscriptions/live?confirm=live")
        check("restore: the cut-loose subscription is dropped and names the slot to drop on the source", gone.status_code == 200 and gone.json()["slot_left_on_source"] == "live", gone.text)
    else:
        print("skip  restore: pgBackRest is not installed, so the real clone and in place restores were not run")

    # ================================================================================================================ audit
    rows = [r for r in settings_store.query_audit(None, None, None, 1000, 0)["items"] if r["action"].startswith("lakebase.replication.")]
    actions = {r["action"] for r in rows}
    wanted = {"lakebase.replication.settings", "lakebase.replication.restart", "lakebase.replication.role.issue", "lakebase.replication.role.drop", "lakebase.replication.publication.create",
              "lakebase.replication.subscription.create", "lakebase.replication.subscription.enable", "lakebase.replication.subscription.refresh", "lakebase.replication.subscription.drop",
              "lakebase.replication.slot.drop"}
    check("audit: every kind of change is recorded", wanted <= actions, str(wanted - actions))
    check("audit: failed attempts are recorded as failed", any(r["outcome"] == "failed" for r in rows))
    check("audit: no secret is in a row", MARKER not in str(rows) and "password" not in str(rows).replace("password_in_catalog", "").lower())
    check("no answer of this run carried the source password", all(MARKER not in b for b in bodies))

    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


def _refuse(inst: instances.Instance, statement: str) -> str:
    try:
        inst.engine.execute(statement)
    except EngineError as e:
        return str(e)
    return "ran"


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        for name in ("postgres-rcopy", SOURCE, PRIMARY):
            try:
                instances.get(name).engine.stop()
            except Exception:  # noqa: BLE001 - the instance may not exist or may already be stopped
                pass
        sys.stdout.flush()
        shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)  # worker threads of the app may outlive the checks
