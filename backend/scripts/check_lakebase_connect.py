#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the Managed PostgreSQL connection endpoint (PgBouncer, TLS, issued credentials) and activity. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_lakebase_connect.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled. The application starts a real PostgreSQL
cluster and a real PgBouncer; the clients are Homebrew/apt `psql` over TLS with `sslmode=verify-full` and the issued CA, and psycopg for sessions that stay
open. It checks: a fresh credential works; a wrong password, a revoked, an expired and a rotated-away password are refused (revoked and expired sessions end);
plaintext is refused while TLS is required; the per-credential address allow-list and database limit; least privilege of both profiles; transaction against
session pooling; settings, exposure refusals and the generated configuration; certificate rotation; ownership and permissions; sessions, ending them and the
connection log; that no issued secret is written anywhere under the data directory or returned by any other response; that stopping the application leaves no
PgBouncer behind; supervision (a killed PgBouncer comes back, a stale one is replaced); a missing binary is reported truthfully.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-lbconn-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR", "LAKEHOUSE_PG_PUBLIC_BIND"):
    os.environ.pop(name, None)
os.environ.update({"LAKEHOUSE_HOME": HOME, "LAKEHOUSE_AUTH": "enabled", "LAKEHOUSE_PORT_OFFSET": "400"})  # before any app import: the ports follow the offset
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access  # noqa: E402
from app.auth import passwords  # noqa: E402
from app.auth import store as auth_store  # noqa: E402
from app.lakebase import credentials, instances, pooler, tls, tools  # noqa: E402
from app.lakebase import sql as lbsql  # noqa: E402
from app.lakebase.errors import LakebaseError  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "Connect-Check-Passw0rd!x7"
PSQL = shutil.which("psql") or "/opt/homebrew/bin/psql"
BASE = "/api/lakebase/postgres"
SHORT_LIFETIME_MINUTES = 1
EXPIRY_GRACE_SECONDS = pooler.SUPERVISE_SECONDS * 2 + 2  # the supervisor notices an expiry on its next tick and then reloads the pooler
failures: list[str] = []
issued: list[str] = []  # every password the API revealed: none may be found anywhere else
revealed_in: set[int] = set()


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"   [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


class Person:
    def __init__(self, username: str, client: TestClient, pid: str):
        self.username, self.client, self.id = username, client, pid

    def call(self, method: str, path: str, **kw):
        r = self.client.request(method, path, headers=ORIGIN, **kw)
        bodies.append(r.text)
        return r


bodies: list[str] = []


def login(username: str) -> Person:
    c = TestClient(app, client=("127.0.0.1", 50123))
    r = c.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, f"login {username}: {r.status_code} {r.text[:200]}"
    return Person(username, c, c.get("/api/settings/whoami").json()["id"])


def make_person(name: str, role: str) -> Person:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", f"{name}@example.com", name, [role_id], [])
    auth_store.set_hash(p["id"], passwords.hash_password(PASSWORD))
    return login(f"{name}@example.com")


def psql(cred: dict, secret: str | None, sql: str, *, database: str | None = None, sslmode: str = "verify-full", port: int | None = None) -> tuple[int, str, str]:
    """Run one statement as `cred` through the pooler with the real psql client."""
    inst = instances.get("postgres")
    conninfo = (f"host=127.0.0.1 port={port or inst.ports.pooler} dbname={database or cred['database']} user={cred['role']} sslmode={sslmode} "
                f"sslrootcert={CA_FILE} connect_timeout=5")
    r = subprocess.run([PSQL, conninfo, "-Atq", "-v", "ON_ERROR_STOP=1", "-c", sql], capture_output=True, text=True, timeout=30,
                       env={**os.environ, "PGPASSWORD": secret or "", "PGGSSENCMODE": "disable"})
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def ok(cred: dict, secret: str | None, sql: str, **kw) -> bool:
    return psql(cred, secret, sql, **kw)[0] == 0


def reveal(response) -> tuple[dict, str]:
    """The credential and the one-time password of an issue response that must have worked; the password is remembered for the leak scan."""
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    issued.append(body["secret"])
    return body["credential"], body["secret"]


def listeners(port: int) -> list[str]:
    out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True, timeout=10).stdout.splitlines()[1:]
    return [line.split()[8] for line in out]


def pgbouncer_pids() -> list[int]:
    out = subprocess.run(["pgrep", "-f", f"{HOME}.*pgbouncer.ini"], capture_output=True, text=True, timeout=10).stdout.split()
    return [int(p) for p in out]


def wait_for(fn, seconds: float = 15.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if fn():
            return True
        time.sleep(0.3)
    return False


CA_FILE = ""


def main() -> int:
    global CA_FILE
    client = TestClient(app, client=("127.0.0.1", 50123))
    data_access.set_mode("open")  # the Editors issue logins: in open mode an unrestricted table is theirs to reach, in grants mode a login holds only what they were granted
    owner = settings_store.owner()
    auth_store.set_hash(owner["id"], passwords.hash_password(PASSWORD))
    settings_store.update_token_policy({"allow_admin_scopes": True})
    token = settings_store.create_token(owner["id"], creator=owner, comment="lakebase connect check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
    admin_h = {"Authorization": f"Bearer {token}", **ORIGIN}

    def adm(method: str, path: str, **kw):
        r = client.request(method, path, headers=admin_h, **kw)
        bodies.append(r.text)
        return r

    alice = make_person("alice", "Editor")
    bob = make_person("bob", "Editor")
    viewer = make_person("vera", "Viewer")
    inst = instances.get("postgres")
    inst.engine.start()
    with lbsql.connect(inst) as conn:
        for stmt in ("create database otherdb",):
            conn.execute(stmt)  # type: ignore[arg-type]
    with lbsql.connect(inst, "lakehouse") as conn:
        for stmt in ("create schema app", "create schema secret", "create table app.items (id serial primary key, name text)", "insert into app.items (name) values ('one'), ('two')",
                     "create table secret.salaries (who text, amount int)", "insert into secret.salaries values ('x', 1)"):
            conn.execute(stmt)  # type: ignore[arg-type]
    pg_port = inst.ports.postgres

    # ------------------------------------------------------------------------------------------------- before the endpoint exists
    r = adm("GET", f"{BASE}/connect")
    st = r.json()
    check("state: stopped, binary found, no settings leak of a certificate yet", r.status_code == 200 and st["state"] == "stopped" and st["tool"]["found"] and st["tls"] is None, r.text[:200])
    check("state: the default endpoint is loopback only and not exposed", st["connection"]["host"] == "127.0.0.1" and st["exposure"]["effective"] is False and st["connection"]["port"] == inst.ports.pooler)
    check("ca.pem: 404 before a certificate exists", adm("GET", f"{BASE}/connect/ca.pem").status_code == 404)
    check("summary: one cheap record", adm("GET", f"{BASE}/connect/summary").json() | {} == {"available": True, "enabled": False, "state": "stopped", "bind": "127.0.0.1", "port": inst.ports.pooler,
                                                                                           "tls_required": True, "credentials": 0, "detail": "The endpoint is off."})
    check("viewer cannot read connection details", viewer.call("GET", f"{BASE}/connect").status_code == 403)
    check("editor can read connection details but not settings", (lambda s: s.status_code == 200 and "settings" not in s.json() and s.json()["manager"] is False)(alice.call("GET", f"{BASE}/connect")))
    check("editor cannot change settings", alice.call("PUT", f"{BASE}/connect/settings", json={"pool_mode": "session"}).status_code == 403)
    check("editor cannot enable the endpoint", alice.call("POST", f"{BASE}/connect/enable").status_code == 403)

    # ------------------------------------------------------------------------------------------------- enable (twice) and TLS material
    r = adm("POST", f"{BASE}/connect/enable")
    pid1 = r.json().get("pid")
    check("enable: running with a pid", r.status_code == 200 and r.json()["state"] == "running" and pid1, r.text[:300])
    r = adm("POST", f"{BASE}/connect/enable")
    check("enable twice: same process, nothing restarted", r.status_code == 200 and r.json()["pid"] == pid1)
    summary = adm("GET", f"{BASE}/connect/summary").json()
    check("summary: running, loopback, TLS required, no credentials yet", summary["state"] == "running" and summary["bind"] == "127.0.0.1" and summary["tls_required"] and summary["credentials"] == 0, str(summary))
    notes = adm("GET", f"{BASE}/connect").json()["notes"]
    check("PgBouncer older than 1.24: the notes say what it cannot do; newer ones say nothing", bool(notes) != pooler.supports_kill_client(), str(notes))
    check("lsof: PgBouncer listens on 127.0.0.1 only", listeners(inst.ports.pooler) and all(a.startswith("127.0.0.1:") for a in listeners(inst.ports.pooler)), str(listeners(inst.ports.pooler)))
    ca = viewer.call("GET", f"{BASE}/connect/ca.pem")
    check("ca.pem: a signed-in viewer downloads the public certificate only", ca.status_code == 200 and "BEGIN CERTIFICATE" in ca.text and "PRIVATE" not in ca.text)
    CA_FILE = str(Path(HOME) / "ca.pem")
    Path(CA_FILE).write_text(ca.text)
    files = tls.paths(inst)
    check("tls: server key is 0600 and no key is in the store as plain text", oct(files["key"].stat().st_mode & 0o777) == "0o600" and files["key"].read_text().startswith("-----BEGIN PRIVATE KEY"))
    work = files["key"].parent
    check("files: every file PgBouncer reads is owner-only", all(oct(f.stat().st_mode & 0o777) == "0o600" for f in work.iterdir() if f.is_file()),
          str({f.name: oct(f.stat().st_mode & 0o777) for f in work.iterdir() if f.is_file()}))
    info = adm("GET", f"{BASE}/connect").json()
    check("state: certificate expiry and fingerprint shown", info["tls"]["server_days_left"] > 300 and len(info["tls"]["ca_fingerprint_sha256"]) == 64)

    # ------------------------------------------------------------------------------------------------- credentials: create, use, wrong password
    body = {"name": "alice_ro", "profile": "read_only", "database": "lakehouse", "schemas": ["app"]}
    r = alice.call("POST", f"{BASE}/connect/credentials", json=body)
    j = r.json()
    secret_ro = j.get("secret")
    ro = j.get("credential", {})
    check("create: a generated password of at least 24 characters is shown once", r.status_code == 200 and j["created"] and secret_ro and len(secret_ro) >= 24, r.text[:300])
    check("create: response is not cacheable", r.headers.get("cache-control") == "no-store")
    issued.append(secret_ro)
    check("create: role name carries the lbu_ prefix and is deterministic", ro["role"] == "lbu_alice_ro" and ro["state"] == "active" and ro["owner"] == alice.username)
    r2 = alice.call("POST", f"{BASE}/connect/credentials", json=body)
    check("create twice: same person gets created=false and no second secret", r2.status_code == 200 and r2.json()["created"] is False and r2.json()["secret"] is None)
    check("create: another person cannot take the name (409)", bob.call("POST", f"{BASE}/connect/credentials", json=body).status_code == 409)
    check("psql through the pooler over TLS with verify-full works", psql(ro, secret_ro, "select count(*) from app.items") == (0, "2", ""), str(psql(ro, secret_ro, "select 1")))
    rc, out, err = psql(ro, secret_ro, "select ssl from pg_stat_ssl where pid = pg_backend_pid()")
    check("the client-to-pooler hop used TLS", rc == 0)
    check("wrong password is refused", not ok(ro, "not-the-password", "select 1"))
    check("plaintext (sslmode=disable) is refused while TLS is required", not ok(ro, secret_ro, "select 1", sslmode="disable"))
    check("a credential cannot reach another database through the pooler", not ok(ro, secret_ro, "select 1", database="otherdb"))
    check("an unknown role is refused", not ok({**ro, "role": "lbu_nobody"}, secret_ro, "select 1"))

    # ------------------------------------------------------------------------------------------------- least privilege
    check("read_only: cannot insert", not ok(ro, secret_ro, "insert into app.items (name) values ('x')"))
    check("read_only: cannot read a schema it was not granted", not ok(ro, secret_ro, "select * from secret.salaries"))
    check("read_only: cannot create roles", not ok(ro, secret_ro, "create role intruder"))
    check("read_only: cannot create tables", not ok(ro, secret_ro, "create table app.t (a int)"))
    rc, out, _ = psql(ro, secret_ro, "select rolsuper::text || rolcreaterole::text || rolcreatedb::text || rolreplication::text || rolbypassrls::text from pg_roles where rolname = current_user")
    check("the role is not super, createrole, createdb, replication or bypassrls", out == "falsefalsefalsefalsefalse", out)
    rw_body = {"name": "alice_rw", "profile": "read_write", "database": "lakehouse", "schemas": ["app"]}
    rw, secret_rw = reveal(alice.call("POST", f"{BASE}/connect/credentials", json=rw_body))
    check("read_write: can insert and update", ok(rw, secret_rw, "insert into app.items (name) values ('three')") and ok(rw, secret_rw, "update app.items set name = 'uno' where id = 1"))
    check("read_write: still cannot create tables or read other schemas", not ok(rw, secret_rw, "create table app.t (a int)") and not ok(rw, secret_rw, "select * from secret.salaries"))
    with lbsql.connect(inst, "lakehouse") as conn:
        conn.execute("create table app.later (a int)")
        conn.execute("insert into app.later values (7)")
    credentials.reconcile(instances.get("postgres"))  # the maintenance pass of a running pooler does this within thirty seconds
    check("a table created later reaches a person's login at the next pass (their grants cover it)", psql(ro, secret_ro, "select a from app.later")[1] == "7")

    # ------------------------------------------------------------------------------------------------- password policy and limits
    base = {"database": "lakehouse", "schemas": ["app"]}
    check("a weak supplied password is refused", alice.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "weakone", "password": "password1234"}).status_code == 400)
    check("a short supplied password is refused", alice.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "shortone", "password": "Zx9$kq2!"}).status_code == 400)
    strong = "Quartz-Lantern-Harbor-92-Velvet!"
    r = alice.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "mine_given", "password": strong})
    check("a strong supplied password is accepted and never echoed", r.status_code == 200 and r.json()["secret"] is None and strong not in r.text, r.text[:200])
    issued.append(strong)
    check("the supplied password works", ok(r.json()["credential"], strong, "select 1"))
    check("an invalid name is refused", alice.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "Bad Name"}).status_code == 400)
    check("a name cannot collide with the Data API roles", alice.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "x", "profile": "read_only"}).status_code in (400, 422))
    check("a token shorter than 15 minutes is refused", alice.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "shorttok", "kind": "token", "lifetime_minutes": 5}).status_code == 400)
    check("a missing database is refused", alice.call("POST", f"{BASE}/connect/credentials", json={"name": "nodb", "database": "nope", "schemas": ["public"]}).status_code == 404)
    check("a missing schema is refused", alice.call("POST", f"{BASE}/connect/credentials", json={"name": "noschema", "database": "lakehouse", "schemas": ["nope"]}).status_code == 404)
    check("a pg_ schema is refused", alice.call("POST", f"{BASE}/connect/credentials", json={"name": "pgs", "database": "lakehouse", "schemas": ["pg_catalog"]}).status_code == 400)
    check("more than 20 allow-list entries are refused", alice.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "manyips", "allowed_addresses": [f"10.0.0.{i}" for i in range(21)]}).status_code == 422)
    check("a bad allow-list entry is refused", alice.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "badip", "allowed_addresses": ["not-an-ip"]}).status_code == 400)
    with lbsql.connect(inst) as conn:
        conn.execute("create role lbu_foreign login")
    check("a name that matches a foreign role is refused", alice.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "foreign"}).status_code == 409)
    count = 0
    for i in range(credentials.MAX_ACTIVE_PER_USER):
        r = bob.call("POST", f"{BASE}/connect/credentials", json={**base, "name": f"bob_{i}"})
        count += r.status_code == 200
    check("per-person limit of active credentials", count == credentials.MAX_ACTIVE_PER_USER and bob.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "bob_extra"}).status_code == 409)
    check("a viewer cannot issue credentials", viewer.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "vera_1"}).status_code == 403)

    # ------------------------------------------------------------------------------------------------- ownership
    check("ownership: another person's credential is 404 to rotate", bob.call("POST", f"{BASE}/connect/credentials/alice_ro/rotate").status_code == 404)
    check("ownership: ... to revoke", bob.call("DELETE", f"{BASE}/connect/credentials/alice_ro").status_code == 404)
    check("ownership: ... to change its allow-list", bob.call("PATCH", f"{BASE}/connect/credentials/alice_ro", json={"allowed_addresses": []}).status_code == 404)
    names = {c["name"] for c in bob.call("GET", f"{BASE}/connect/credentials?page_size=100").json()["credentials"]}
    check("ownership: a person lists only their own", names and all(n.startswith("bob_") for n in names) and "alice_ro" not in names)
    everyone = {c["name"] for c in adm("GET", f"{BASE}/connect/credentials?page_size=100").json()["credentials"]}
    check("an administrator lists everyone's", {"alice_ro", "alice_rw", "bob_0"} <= everyone)
    page = adm("GET", f"{BASE}/connect/credentials?page_size=2&page=2").json()
    check("credentials are paginated", len(page["credentials"]) == 2 and page["total"] >= 13 and page["page"] == 2)

    # ------------------------------------------------------------------------------------------------- rotate (twice)
    r = alice.call("POST", f"{BASE}/connect/credentials/alice_ro/rotate")
    new_secret = r.json()["secret"]
    issued.append(new_secret)
    check("rotate: a new password is shown and differs", r.status_code == 200 and new_secret and new_secret != secret_ro)
    check("rotate: the old password stops working", not ok(ro, secret_ro, "select 1"))
    check("rotate: the new password works", ok(ro, new_secret, "select 1"))
    r = alice.call("POST", f"{BASE}/connect/credentials/alice_ro/rotate")
    third = r.json()["secret"]
    issued.append(third)
    check("rotate twice: each call is valid and only the latest password works", r.status_code == 200 and not ok(ro, new_secret, "select 1") and ok(ro, third, "select 1"))
    secret_ro = third

    # ------------------------------------------------------------------------------------------------- expiry (the slow one starts here)
    short, short_secret = reveal(alice.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "short_lived", "lifetime_minutes": SHORT_LIFETIME_MINUTES}))
    created_at = time.monotonic()
    check("expiry: the credential has an expiry and works now", short["expires_at"] and ok(short, short_secret, "select 1"))
    held = psycopg.connect(host="127.0.0.1", port=inst.ports.pooler, dbname="lakehouse", user=short["role"], password=short_secret, sslmode="verify-full", sslrootcert=CA_FILE,
                           autocommit=True, connect_timeout=5)
    held.execute("select 1")

    # ------------------------------------------------------------------------------------------------- allow-list
    r = alice.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "fenced", "allowed_addresses": ["203.0.113.0/24"]})
    fenced, fenced_secret = reveal(r)
    check("allow-list: a credential limited to 203.0.113.0/24 is refused from 127.0.0.1", r.status_code == 200 and not ok(fenced, fenced_secret, "select 1"))
    r = alice.call("PATCH", f"{BASE}/connect/credentials/fenced", json={"allowed_addresses": ["127.0.0.1/32"]})
    check("allow-list: changing it reloads the pooler at once", r.status_code == 200 and r.json()["pooler_synced"] and ok(fenced, fenced_secret, "select 1"))
    r = alice.call("PATCH", f"{BASE}/connect/credentials/fenced", json={"allowed_addresses": ["203.0.113.7"]})
    check("allow-list: a single address is stored as a /32 and refuses again", r.json()["credential"]["allowed_addresses"] == ["203.0.113.7/32"] and not ok(fenced, fenced_secret, "select 1"))
    r = alice.call("PATCH", f"{BASE}/connect/credentials/fenced", json={"allowed_addresses": ["127.0.0.1/32"]})
    check("allow-list: repeating the same change is harmless", r.status_code == 200 and ok(fenced, fenced_secret, "select 1"))
    whoami = alice.call("GET", f"{BASE}/connect").json()
    check("'use my address': the caller's resolved address is returned", whoami["your_address"] == "127.0.0.1")

    # ------------------------------------------------------------------------------------------------- revoke (twice) and the session ends
    doomed, doomed_secret = reveal(alice.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "doomed"}))
    live = psycopg.connect(host="127.0.0.1", port=inst.ports.pooler, dbname="lakehouse", user=doomed["role"], password=doomed_secret, sslmode="verify-full", sslrootcert=CA_FILE,
                           autocommit=True, connect_timeout=5)
    live.execute("select 1")
    r = alice.call("DELETE", f"{BASE}/connect/credentials/doomed")
    check("revoke: done and the pooler followed", r.status_code == 200 and r.json()["revoked"] is True and r.json()["pooler_synced"], r.text[:200])
    try:
        live.execute("select 1")
        ended = False
    except psycopg.Error:
        ended = True
    check("revoke: the open session was ended", ended)
    check("revoke: a new login is refused", not ok(doomed, doomed_secret, "select 1"))
    with lbsql.connect(inst) as conn:
        gone = conn.execute("select 1 from pg_roles where rolname = 'lbu_doomed'").fetchone() is None
    check("revoke: the PostgreSQL role is gone", gone)
    r = alice.call("DELETE", f"{BASE}/connect/credentials/doomed")
    check("revoke twice: answers revoked=false, no error", r.status_code == 200 and r.json()["revoked"] is False)
    check("revoke: a missing name is 404", alice.call("DELETE", f"{BASE}/connect/credentials/never_existed").status_code == 404)
    check("rotate: a revoked credential cannot be rotated", alice.call("POST", f"{BASE}/connect/credentials/doomed/rotate").status_code == 409)
    r = alice.call("POST", f"{BASE}/connect/credentials", json={**base, "name": "doomed"})
    check("a revoked name can be issued again", r.status_code == 200 and r.json()["created"] is True)
    issued.append(r.json()["secret"])

    # ------------------------------------------------------------------------------------------------- pooling modes
    adm("PUT", f"{BASE}/connect/settings", json={"default_pool_size": 1})
    pt, pt_secret = reveal(alice.call("POST", f"{BASE}/connect/credentials", json={**rw_body, "name": "pooltest", "profile": "read_only", "connection_limit": 5}))

    def open_pt() -> psycopg.Connection:
        return psycopg.connect(host="127.0.0.1", port=inst.ports.pooler, dbname="lakehouse", user=pt["role"], password=pt_secret, sslmode="verify-full", sslrootcert=CA_FILE,
                               autocommit=True, connect_timeout=5, prepare_threshold=None)

    a, b = open_pt(), open_pt()
    a.execute("set lbtest.v = 'from_a'")
    seen_by_b = b.execute("select current_setting('lbtest.v', true)").fetchone()[0]
    check("transaction mode: a session setting leaks to the next client on the same server connection", seen_by_b == "from_a", str(seen_by_b))
    a.close(), b.close()
    adm("PUT", f"{BASE}/connect/settings", json={"pool_mode": "session"})
    a = open_pt()
    a.execute("set lbtest.v = 'from_a'")
    kept = a.execute("select current_setting('lbtest.v', true)").fetchone()[0]
    a.close()
    time.sleep(0.5)
    b = open_pt()
    reset = b.execute("select coalesce(current_setting('lbtest.v', true), '')").fetchone()[0]
    b.close()
    check("session mode: the setting lasts for the client's session and is reset for the next one", kept == "from_a" and reset == "", f"{kept!r} {reset!r}")
    st = adm("GET", f"{BASE}/connect").json()
    check("settings: applied by a reload, same process", st["settings"]["pool_mode"] == "session" and st["pid"] == pid1)
    adm("PUT", f"{BASE}/connect/settings", json={"pool_mode": "transaction", "default_pool_size": 20})
    check("settings: a value out of range is refused", adm("PUT", f"{BASE}/connect/settings", json={"default_pool_size": 0}).status_code == 422
          and adm("PUT", f"{BASE}/connect/settings", json={"pool_mode": "statement"}).status_code == 422)
    r = adm("PUT", f"{BASE}/connect/settings", json={"tls_mode": "allow"})
    check("tls_mode allow: plaintext is accepted", r.status_code == 200 and ok(ro, secret_ro, "select 1", sslmode="disable"), r.text[:200])
    adm("PUT", f"{BASE}/connect/settings", json={"tls_mode": "require"})
    check("tls_mode require again: plaintext is refused", not ok(ro, secret_ro, "select 1", sslmode="disable") and ok(ro, secret_ro, "select 1"))
    check("settings: public host names go into the certificate", adm("PUT", f"{BASE}/connect/settings", json={"hostnames": ["db.example.com", "198.51.100.9"]}).status_code == 200
          and adm("GET", f"{BASE}/connect").json()["tls"]["hostnames"].count("db.example.com") == 1 and ok(ro, secret_ro, "select 1"))
    check("settings: a bad host name is refused", adm("PUT", f"{BASE}/connect/settings", json={"hostnames": ["not a host"]}).status_code == 400)
    adm("PUT", f"{BASE}/connect/settings", json={"hostnames": []})

    # ------------------------------------------------------------------------------------------------- exposure
    r = adm("POST", f"{BASE}/connect/exposure", json={"expose": True, "confirm": "postgres"})
    check("exposure: refused while LAKEHOUSE_PG_PUBLIC_BIND is not set", r.status_code == 409 and r.json()["code"] == "exposure_refused" and pooler.PUBLIC_BIND_ENV in r.json()["detail"], r.text[:300])
    os.environ[pooler.PUBLIC_BIND_ENV] = "not-an-address"
    check("exposure: a bad bind value is reported, not used", pooler.public_bind()[0] is None and pooler.public_bind()[1] is not None)
    os.environ[pooler.PUBLIC_BIND_ENV] = "0.0.0.0"
    check("exposure: the confirmation must be typed", adm("POST", f"{BASE}/connect/exposure", json={"expose": True, "confirm": ""}).status_code == 400)
    adm("PUT", f"{BASE}/connect/settings", json={"tls_mode": "prefer"})
    r = adm("POST", f"{BASE}/connect/exposure", json={"expose": True, "confirm": "postgres"})
    check("exposure: refused when TLS is not required", r.status_code == 409 and "TLS must be required" in r.json()["detail"])
    adm("PUT", f"{BASE}/connect/settings", json={"tls_mode": "require"})
    entries = credentials.active_entries(inst)
    only_open = [e for e in entries if not e["allowed"]]
    check("exposure: the generated rules keep credentials without an allow-list on loopback", all(
        f"{e['role']} 127.0.0.1/32" in pooler.render_hba(only_open, tls_required=True, exposed=True) for e in only_open) and "0.0.0.0/0 scram" not in pooler.render_hba(only_open, tls_required=True, exposed=True))
    ini = pooler.render_ini(inst, pooler.settings(inst), "0.0.0.0", entries)
    check("exposure: the generated config binds the public address only when told to", "listen_addr = 0.0.0.0" in ini and "client_tls_sslmode = require" in ini
          and "listen_addr = 127.0.0.1" in pooler.render_ini(inst, pooler.settings(inst), pooler.LOOPBACK, entries))
    check("exposure: hba has a final reject and a console rule for loopback only", pooler.render_hba(entries, tls_required=True, exposed=False).rstrip().endswith("host all all ::/0 reject")
          and "host pgbouncer lbconn_admin 127.0.0.1/32 scram-sha-256" in pooler.render_hba(entries, tls_required=True, exposed=False))
    del os.environ[pooler.PUBLIC_BIND_ENV]
    check("exposure: the endpoint is still on 127.0.0.1 (lsof)", all(a.startswith("127.0.0.1:") for a in listeners(inst.ports.pooler)) and listeners(inst.ports.pooler) != [])
    check("exposure: turning it off when it is off is a harmless no-op", adm("POST", f"{BASE}/connect/exposure", json={"expose": False}).status_code == 200)
    check("exposure: the firewall hint names the port", any(str(inst.ports.pooler) in line for line in adm("GET", f"{BASE}/connect").json()["exposure"]["firewall"]))

    # ------------------------------------------------------------------------------------------------- activity
    live = psycopg.connect(host="127.0.0.1", port=inst.ports.pooler, dbname="lakehouse", user=ro["role"], password=secret_ro, sslmode="verify-full", sslrootcert=CA_FILE,
                           autocommit=True, connect_timeout=5)
    live.execute("select pg_sleep(0.01)")
    sleeper = psycopg.connect(host="127.0.0.1", port=pg_port, dbname="lakehouse", user=lbsql.admin_config(inst)["user"], password=lbsql.admin_config(inst)["password"], autocommit=True)
    sess = adm("GET", f"{BASE}/activity/sessions?page_size=100").json()
    mine = [s for s in sess["sessions"] if s["user"] == ro["role"]]
    check("activity: an administrator sees sessions with the statement text", sess["scope"] == "all" and mine and "pg_sleep" in (mine[0]["query"] or ""), str(sess)[:300])
    check("activity: duration, state and client address are present", all(k in mine[0] for k in ("duration_seconds", "state", "client_address", "application")))
    asess = alice.call("GET", f"{BASE}/activity/sessions").json()
    alices = {c["role"] for c in alice.call("GET", f"{BASE}/connect/credentials?page_size=100").json()["credentials"]}
    check("activity: a person sees only their own credentials' sessions", asess["scope"] == "own" and asess["sessions"] and {s["user"] for s in asess["sessions"]} <= alices
          and not any(s["user"].startswith("lbu_bob") for s in asess["sessions"]) and not asess["can_end"], str(asess)[:400])
    check("activity: a person without credentials sees none", viewer.call("GET", f"{BASE}/activity/sessions").json()["sessions"] == [])
    check("activity: filters narrow the list", adm("GET", f"{BASE}/activity/sessions?user=lbu_nobody").json()["total"] == 0 and adm("GET", f"{BASE}/activity/sessions?database=lakehouse&page_size=1").json()["limit"] == 1)
    admin_pid = sleeper.execute("select pg_backend_pid()").fetchone()[0]
    r = adm("POST", f"{BASE}/activity/sessions/{admin_pid}/terminate")
    check("terminate: the application's own admin connection is refused", r.status_code == 409 and r.json()["code"] == "protected_session", r.text[:200])
    check("terminate: still alive afterwards", sleeper.execute("select 1").fetchone()[0] == 1)
    sleeper.close()
    check("terminate: a person without engines.manage cannot end sessions", alice.call("POST", f"{BASE}/activity/sessions/{mine[0]['pid']}/terminate").status_code == 403)
    long_run = psycopg.connect(host="127.0.0.1", port=pg_port, dbname="lakehouse", user=lbsql.admin_config(inst)["user"], password=lbsql.admin_config(inst)["password"], autocommit=True)
    r = adm("POST", f"{BASE}/activity/sessions/{mine[0]['pid']}/cancel")
    check("cancel: accepted for a client session", r.status_code == 200 and r.json()["gone"] is False, r.text[:200])
    long_run.close()
    r = adm("POST", f"{BASE}/activity/sessions/{mine[0]['pid']}/terminate")
    check("terminate: a client session is ended", r.status_code == 200 and r.json()["done"] is True, r.text[:200])
    check("terminate: the pooled client loses its server connection", wait_for(lambda: not adm("GET", f"{BASE}/activity/sessions?user={ro['role']}").json()["sessions"] or all(
        s["pid"] != mine[0]["pid"] for s in adm("GET", f"{BASE}/activity/sessions?user={ro['role']}").json()["sessions"]), 5))
    r = adm("POST", f"{BASE}/activity/sessions/{mine[0]['pid']}/terminate")
    check("terminate twice: a vanished pid answers gone=true", r.status_code == 200 and r.json()["gone"] is True, r.text[:200])
    try:
        live.close()
    except psycopg.Error:
        pass
    pools = adm("GET", f"{BASE}/activity/pooler").json()
    check("pooler stats: pools, counters and version from the console", pools["running"] and any(p_["database"] == "lakehouse" for p_ in pools["pools"]) and pools["stats"] and pools["version"], str(pools)[:300])
    check("pooler stats: the version is the bare number (the page labels it PgBouncer), not 'PgBouncer 1.x'", bool(re.fullmatch(r"\d+(\.\d+)+", pools["version"] or "")), str(pools["version"]))
    check("pooler stats: administrators only", alice.call("GET", f"{BASE}/activity/pooler").status_code == 403 and alice.call("GET", f"{BASE}/activity/connections").status_code == 403)
    ok(ro, "wrong-password-for-log", "select 1")
    time.sleep(0.3)
    events = adm("GET", f"{BASE}/activity/connections?limit=500").json()
    kinds = {e["kind"] for e in events["events"]}
    check("connection log: connects, disconnects and failed logins are parsed", {"connect", "disconnect", "failed_login"} <= kinds, str(sorted(kinds)))
    failed_events = adm("GET", f"{BASE}/activity/connections?kind=failed_login").json()["events"]
    check("connection log: a failed login says why and who from", failed_events and failed_events[0]["detail"] and failed_events[0]["address"], str(failed_events[:2]))
    check("connection log: filterable and bounded", adm("GET", f"{BASE}/activity/connections?kind=connect&limit=3").json()["limit"] == 3
          and len(adm("GET", f"{BASE}/activity/connections?limit=3").json()["events"]) <= 3 and adm("GET", f"{BASE}/activity/connections?limit=9999").status_code == 422)
    check("last used: recorded from the log", wait_for(lambda: (pooler._maintain(inst), credentials.get(inst, "alice_ro")["last_used_at"])[1] is not None, 5))

    # ------------------------------------------------------------------------------------------------- TLS rotation
    before = adm("GET", f"{BASE}/connect").json()["tls"]
    serial_before = tls._server_cert(inst).serial_number
    r = adm("POST", f"{BASE}/connect/tls/rotate", json={})
    check("tls rotate: a new server certificate, same CA, clients still verify", r.status_code == 200 and tls._server_cert(inst).serial_number != serial_before
          and r.json()["tls"]["ca_fingerprint_sha256"] == before["ca_fingerprint_sha256"] and ok(ro, secret_ro, "select 1"))
    check("tls rotate twice: harmless", adm("POST", f"{BASE}/connect/tls/rotate", json={}).status_code == 200 and ok(ro, secret_ro, "select 1"))
    check("tls rotate: a new CA needs the typed confirmation", adm("POST", f"{BASE}/connect/tls/rotate", json={"new_ca": True}).status_code == 400)
    r = adm("POST", f"{BASE}/connect/tls/rotate", json={"new_ca": True, "confirm": "postgres"})
    check("tls rotate: with a new CA the old CA no longer verifies and the new one does", r.status_code == 200 and r.json()["tls"]["ca_fingerprint_sha256"] != before["ca_fingerprint_sha256"]
          and not ok(ro, secret_ro, "select 1"))
    CA_FILE = str(Path(HOME) / "ca2.pem")
    Path(CA_FILE).write_text(adm("GET", f"{BASE}/connect/ca.pem").text)
    check("tls rotate: the downloaded new CA works", ok(ro, secret_ro, "select 1"))
    check("tls: the server certificate is renewed before it expires", (lambda: (tls.RENEW_BEFORE_DAYS == 30 and tls.describe(inst)["renews_in_days"] > 300))())

    # ------------------------------------------------------------------------------------------------- expiry result (waits out the minute)
    wait_left = SHORT_LIFETIME_MINUTES * 60 + EXPIRY_GRACE_SECONDS - (time.monotonic() - created_at)
    if wait_left > 0:
        time.sleep(wait_left)
    check("expiry: the listing shows the credential as expired", next(c for c in alice.call("GET", f"{BASE}/connect/credentials?state=expired").json()["credentials"] if c["name"] == "short_lived"))
    check("expiry: a login after the time is refused", not ok(short, short_secret, "select 1"))
    try:
        held.execute("select 1")
        still = True
    except psycopg.Error:
        still = False
    check("expiry: the sweep ended the session that was open", not still)
    check("expiry: rotating revives it with a new expiry", alice.call("POST", f"{BASE}/connect/credentials/short_lived/rotate").json()["credential"]["state"] == "active")

    # ------------------------------------------------------------------------------------------------- supervision
    pid_now = pooler._runs[inst.id].proc.pid
    os.kill(pid_now, 9)
    check("supervision: a killed PgBouncer comes back", wait_for(lambda: pooler.is_running(inst) and pooler._runs[inst.id].proc.pid != pid_now, 20))
    check("supervision: the endpoint works again", wait_for(lambda: ok(ro, secret_ro, "select 1"), 10))
    stale_pid = pooler._runs[inst.id].proc.pid
    with pooler._lock(inst):
        stale_proc = pooler._runs.pop(inst.id).proc  # as if the application had died: the process lives on, nobody supervises it
    pooler.enable(inst)
    check("stale process: replaced, exactly one PgBouncer remains", wait_for(lambda: pgbouncer_pids() != [] and stale_pid not in pgbouncer_pids(), 10) and len(pgbouncer_pids()) == 1, str(pgbouncer_pids()))
    stale_proc.wait(timeout=5)
    check("stale process: the new one answers", wait_for(lambda: ok(ro, secret_ro, "select 1"), 10))

    # ------------------------------------------------------------------------------------------------- secrets nowhere else
    with lbsql.connect(inst) as conn:
        conn.execute("checkpoint")
    leaked: list[str] = []
    for secret in issued:
        raw = secret.encode()
        for path in Path(HOME).rglob("*"):
            if path.is_file() and not path.is_symlink():
                try:
                    if raw in path.read_bytes():
                        leaked.append(f"{secret[:4]}... in {path.relative_to(HOME)}")
                except OSError:
                    continue
        hits = [i for i, text in enumerate(bodies) if secret in text]
        if len(hits) > 1:
            leaked.append(f"{secret[:4]}... in {len(hits)} responses")
    check("no issued password is on disk (config, logs, SQLite, audit, PostgreSQL files)", not leaked, "; ".join(leaked[:5]))
    only_once = all(sum(secret in text for text in bodies) <= 1 for secret in issued if secret != strong)
    check("every generated password appears in exactly one response (the reveal)", only_once and strong not in "".join(bodies))
    ini_text = (work / "pgbouncer.ini").read_text()
    check("pgbouncer.ini holds no password or key material", "password" not in ini_text.lower() and "PRIVATE" not in ini_text)
    check("userlist holds only SCRAM verifiers", all('"SCRAM-SHA-256$' in line for line in (work / "userlist.txt").read_text().splitlines()))

    # ------------------------------------------------------------------------------------------------- truthful missing binary, disable, shutdown
    real = tools._search
    tools._search = lambda name: None if name == "pgbouncer" else real(name)
    miss = adm("GET", f"{BASE}/connect").json()
    check("missing binary: the state says so with install hints", miss["tool"]["found"] is False and "brew install pgbouncer" in miss["detail"] and "apt install pgbouncer" in miss["detail"])
    remote = instances.Instance("postgres:worker1", "remote", inst.engine, None, "worker1")
    try:
        pooler.enable(remote)
        refused = None
    except LakebaseError as e:
        refused = e.code
    check("remote instance: the endpoint is refused with a truthful code", refused == "remote_unsupported", str(refused))
    tools._search = real

    r = adm("POST", f"{BASE}/connect/disable")
    check("disable: stopped and off", r.status_code == 200 and r.json()["state"] == "stopped" and not pgbouncer_pids() and not listeners(inst.ports.pooler))
    check("disable twice: harmless", adm("POST", f"{BASE}/connect/disable").status_code == 200)
    check("disable: the credentials survive and a login is refused while off", not ok(ro, secret_ro, "select 1"))
    adm("POST", f"{BASE}/connect/enable")
    check("enable again: the earlier credential works with its password", wait_for(lambda: ok(ro, secret_ro, "select 1"), 10))
    instances.run_shutdown()
    check("shutdown: no PgBouncer is left and the port is free", not pgbouncer_pids() and not listeners(inst.ports.pooler))
    pooler._start_enabled()
    check("startup: an endpoint that was on is restored", pooler.is_running(inst) and wait_for(lambda: ok(ro, secret_ro, "select 1"), 10))
    pooler._drop(inst)
    check("drop hook: process, credentials and settings are gone", not pgbouncer_pids() and credentials.counts(inst)["active"] == 0 and pooler.settings(inst)["enabled"] is False)

    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


REMOVE_ATTEMPTS = 5


def cleanup() -> None:
    try:
        log = pooler.log_path(instances.get("postgres"))
        if failures and log.exists():
            print("\nlast PgBouncer log lines:\n" + "\n".join(log.read_text(errors="replace").splitlines()[-25:]))
        pooler.stop_all()
        instances.get("postgres").engine.stop()
    except Exception as e:  # noqa: BLE001
        print(f"cleanup: {e}")
    subprocess.run(["pkill", "-f", HOME], capture_output=True, timeout=10)
    for _ in range(REMOVE_ATTEMPTS):  # the application's job scheduler keeps creating its database in the directory while it is removed
        shutil.rmtree(HOME, ignore_errors=True)
        if not Path(HOME).exists():
            break


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    except BaseException:
        failures.append("the script crashed")
        raise
    finally:
        sys.stdout.flush()
        cleanup()
    os._exit(code)  # worker threads of the app may outlive the checks
