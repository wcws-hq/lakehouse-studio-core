#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the Managed PostgreSQL Data API (PostgREST behind the workspace proxy). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_lakebase_dataapi.py

Runs the real app in-process (FastAPI TestClient, API tokens, LAKEHOUSE_AUTH=enabled) against a throwaway LAKEHOUSE_HOME, with a real PostgreSQL cluster and a real
PostgREST process started by the application. Needs `postgrest` and the PostgreSQL server binaries on the machine. It checks that:

  lifecycle      enable twice changes nothing; the port is bound to 127.0.0.1; disable stops the process; a missing binary is reported truthfully; a remote instance is refused
  direct port    the loopback PostgREST refuses anonymous requests, a tampered signature and an expired token, and accepts a token signed with the vault secret
  exposure       only exposed schemas and enabled tables answer; PostgreSQL refuses the rest; enabling and disabling are idempotent and recorded
  roles          two people with different workspace roles run as different database roles; row-level security templates (owner, tenant, role) show them different rows;
                 writes obey WITH CHECK; mapping modes `role` and `user`; precedence of several roles; no mapped role is privileged
  proxy          Authorization and Cookie are never forwarded, Location is rewritten, errors pass through, bodies and answers are capped, HEAD and OPTIONS work
  scopes         a read-only token cannot write, a token without a Managed PostgreSQL scope cannot call the proxy, nobody without credentials can
  secrets        rotation invalidates old tokens and is retry-safe; no secret appears in files, logs, API answers or audit rows
  guards         disabled Data API and stopped instance answer 503; quota refusals 429; a burst of writes 429; a read-only environment refuses writes
  supervision    a stale pid file is adopted when it is ours and ignored when it is not; a killed process comes back; deleting a clone stops its process and drops its rows
"""
import atexit
import base64
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

HOME = tempfile.mkdtemp(prefix="lh-dataapi-")
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_PORT_OFFSET"] = "200"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.engines import register  # noqa: E402
from app.engines.postgres_engine import PostgresEngine  # noqa: E402
from app.env import runtime  # noqa: E402
from app.lakebase import dataapi, instances, restproxy, store, tools  # noqa: E402
from app.lakebase import sql as lbsql  # noqa: E402
from app.lakebase.errors import LakebaseError  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits as ops_limits  # noqa: E402
from app.ops import quotas as ops_quotas  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
seen_bodies: list[str] = []  # every API answer, searched for secrets at the end
client = TestClient(app)
INST = "postgres"
BASE = f"/api/lakebase/{INST}"
DA = f"{BASE}/data-api"
ALICE_TENANT, BOB_TENANT = "acme", "globex"


def check(name: str, ok: bool, detail: Any = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{str(detail)[:300]}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def call(method: str, path: str, headers: dict[str, str] | None = None, **kw: Any):
    r = client.request(method, path, headers=headers, **kw)
    seen_bodies.append(r.text if "octet" not in r.headers.get("content-type", "") else "")
    return r


def wait_for(fn: Callable[[], bool], timeout: float = 30.0, step: float = 0.3) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(step)
    return False


def listening(port: int) -> list[str]:
    out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True, timeout=10).stdout
    return [line for line in out.splitlines()[1:] if line.strip()]


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    out = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True, timeout=10).stdout.strip()
    return bool(out) and not out.startswith("Z")


def admin(inst: instances.Instance, statement: str, params: tuple = ()) -> list[dict]:
    return lbsql.query(inst, statement, params, dataapi.served_database(inst))


def person(username: str, roles: list[str], groups: list[str]) -> dict:
    role_ids = [r["id"] for r in settings_store.list_roles() if r["name"] in roles]
    group_ids = []
    for g in groups:
        existing = next((x for x in settings_store.list_groups() if x["name"] == g), None)
        group_ids.append((existing or settings_store.create_group(g, "", [], []))["id"])
    return settings_store.create_principal("user", username, username, role_ids, group_ids)


def token(p: dict, scopes: list[str] | None = None, all_permissions: bool = False) -> dict[str, str]:
    secret = settings_store.create_token(p["id"], creator=owner, comment="dataapi check", lifetime_days=1, scopes=scopes, all_permissions=all_permissions,
                                         allow_admin=all_permissions)[1]
    return {"Authorization": f"Bearer {secret}"}


def rest(who: dict[str, str], method: str, path: str, headers: dict[str, str] | None = None, **kw: Any):
    return call(method, f"{BASE}/rest/{path}", {**who, **(headers or {})}, **kw)


def direct(secret: str | None, claims: dict | None, path: str = "notes", method: str = "GET", port: int | None = None, **kw: Any) -> httpx.Response:
    headers = {"Authorization": f"Bearer {restproxy.sign(claims, secret)}"} if claims and secret else {}
    return httpx.request(method, f"http://127.0.0.1:{port or inst.ports.rest}/{path}", headers=headers, timeout=10, **kw)


def read_audit(action: str) -> list[dict]:
    return settings_store.query_audit(None, action, None, 500, 0)["items"]


# --------------------------------------------------------------------------------------------------------------------------------- setup
owner = settings_store.owner()
settings_store.update_token_policy({"allow_admin_scopes": True})
owner_h = {"Authorization": f"Bearer {settings_store.create_token(owner['id'], creator=owner, comment='owner', lifetime_days=1, all_permissions=True, allow_admin=True)[1]}"}
inst = instances.get(INST)
CLONE_ENGINE = PostgresEngine("postgres-tclone", Path(HOME) / "clone-engine", 3, "PostgreSQL clone tclone")
CLONE = instances.Instance("postgres-tclone", "clone", CLONE_ENGINE, 3, CLONE_ENGINE.label)
alice = person("alice@example.com", ["Editor"], [ALICE_TENANT])
bob = person("bob@example.com", ["Editor"], [BOB_TENANT])
carol = person("carol@example.com", ["Viewer"], [ALICE_TENANT])
dave = person("dave@example.com", ["Viewer", "Editor"], [])
nobody = person("erin@example.com", [], [])
alice_h, bob_h, carol_h, dave_h = (token(p, ["lakebase.data.write"]) for p in (alice, bob, carol, dave))
alice_read = token(alice, ["lakebase.data.read"])
alice_other = token(alice, ["sql.read"])
carol_read = token(carol, ["lakebase.data.read"])
nobody_h = token(nobody, ["lakebase.data.read"])


def seed() -> None:
    r = call("POST", f"{BASE}/start", owner_h)
    check("setup: the instance starts", r.status_code == 200 and r.json()["status"] == "ready", r.text)
    for statement in (
        "create schema shop", "create schema hidden",
        "create table shop.notes (id serial primary key, owner_id text not null, body text)",
        "create table shop.orders (id serial primary key, tenant text not null, item text)",
        "create table shop.reports (id serial primary key, title text)",
        "create table shop.vault (id int, secret text)", "create table hidden.stuff (id int)",
        "create function shop.whoami() returns json language plpgsql stable as $$ begin return json_build_object('role', current_user, 'uid', lakebase_api.uid(), "
        "'tenant', lakebase_api.tenant(), 'workspace_role', lakebase_api.workspace_role(), 'roles', lakebase_api.workspace_roles()); end $$",
        "create function shop.request_headers() returns json language sql stable as $$ select current_setting('request.headers', true)::json $$",
        "insert into shop.vault values (1, 'top secret')", "insert into hidden.stuff values (1)",
        "insert into shop.reports (title) values ('q1'), ('q2')",
        f"insert into shop.orders (tenant, item) values ('{ALICE_TENANT}', 'acme-1'), ('{ALICE_TENANT}', 'acme-2'), ('{BOB_TENANT}', 'globex-1')",
    ):
        admin(inst, statement)
    admin(inst, "insert into shop.notes (owner_id, body) values (%s, 'alice-1'), (%s, 'alice-2'), (%s, 'bob-1')", (alice["id"], alice["id"], bob["id"]))


def config_text() -> str:
    return dataapi.config_path(inst).read_text()


# ----------------------------------------------------------------------------------------------------------------------------- lifecycle
def lifecycle() -> None:
    r = call("GET", DA, owner_h)
    check("status: disabled before enabling, tool found", r.status_code == 200 and r.json()["state"] == "disabled" and r.json()["tool"]["found"] and not r.json()["enabled"], r.text)
    check("status: needs engines.manage (an Editor token with lakebase.read only is refused)", call("GET", DA, alice_other).status_code == 403)
    check("summary: readable, no secrets", call("GET", f"{DA}/summary", owner_h).json()["state"] == "disabled")
    r = rest(alice_h, "GET", "notes")
    check("proxy: Data API off answers 503", r.status_code == 503 and r.json()["code"] == "data_api_unavailable", r.text)

    real_find = tools.find
    tools.find = lambda name: None if name == "postgrest" else real_find(name)  # type: ignore[assignment]
    r = call("GET", DA, owner_h)
    check("missing binary: status says so with install text", r.json()["state"] == "missing_binary" and "brew install postgrest" in r.json()["detail"], r.text)
    r = call("POST", f"{DA}/enable", owner_h)
    check("missing binary: enable answers 503 missing_binary", r.status_code == 503 and r.json()["code"] == "missing_binary", r.text)
    tools.find = real_find  # type: ignore[assignment]
    check("missing binary: nothing was enabled", not dataapi.settings(inst)["enabled"])

    remote = instances.Instance("postgres:worker-1", "remote", None, None, "worker-1")  # type: ignore[arg-type]
    try:
        dataapi.enable(remote)
        check("remote instance is refused", False)
    except LakebaseError as e:
        check("remote instance is refused (remote_unsupported)", e.code == "remote_unsupported" and e.status == 409, e.code)

    r1 = call("POST", f"{DA}/enable", owner_h)
    r2 = call("POST", f"{DA}/enable", owner_h)
    check("enable: first call starts it", r1.status_code == 200 and r1.json()["changed"] is True, r1.text)
    check("enable: second call changes nothing", r2.status_code == 200 and r2.json()["changed"] is False, r2.text)
    st = call("GET", DA, owner_h).json()
    check("status: running with a pid", st["state"] == "running" and st["pid"] and st["enabled"], st)
    pid = st["pid"]
    lines = listening(inst.ports.rest)
    check("process: listens on 127.0.0.1 only", bool(lines) and all("127.0.0.1" in line for line in lines), lines)
    mode = oct(dataapi.config_path(inst).stat().st_mode & 0o777)
    check("config file: mode 600", mode == "0o600", mode)
    check("config file: the JWT audience and port, no secret", f"server-port = {inst.ports.rest}" in config_text() and "PGRST" not in config_text() and "password" not in config_text().lower())
    time.sleep(0.2)
    check("pid file names the running process", json.loads(dataapi.pid_path(inst).read_text())["pid"] == pid)
    check("environment: authenticator is a login role without inheritance, never a superuser",
          admin(inst, "select rolcanlogin, rolinherit, rolsuper, rolcreaterole, rolbypassrls from pg_roles where rolname=%s", (dataapi.AUTHENTICATOR,))[0]
          == {"rolcanlogin": True, "rolinherit": False, "rolsuper": False, "rolcreaterole": False, "rolbypassrls": False})
    bad = admin(inst, "select rolname from pg_roles where rolname like 'lbapi\\_%%' and (rolsuper or rolcreaterole or rolcreatedb or rolbypassrls or rolreplication)")
    check("roles: no lbapi_ role is privileged", bad == [], bad)
    check("roles: the helper functions exist", admin(inst, "select count(*) n from pg_proc p join pg_namespace n on n.oid=p.pronamespace where n.nspname='lakebase_api'")[0]["n"] >= 6)
    ps = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=10).stdout
    secret, pw = dataapi.jwt_secret(inst), store.secret_get(INST, dataapi.SECRET_PASSWORD)
    check("process: command line carries no secret", secret not in ps and (pw or "") not in ps and "postgres://" not in ps, ps)


# ------------------------------------------------------------------------------------------------------------------------------ direct port
def direct_port() -> None:
    secret = dataapi.jwt_secret(inst)
    now = int(time.time())
    claims = {"role": "lbapi_editor", "sub": "x", "aud": dataapi.jwt_audience(inst), "iat": now, "exp": now + 60}
    r = direct(None, None)
    check("direct: no token is refused (401, anonymous access disabled)", r.status_code == 401 and r.json()["code"] == "PGRST302", r.text)
    good = restproxy.sign(claims, secret)
    r = httpx.get(f"http://127.0.0.1:{inst.ports.rest}/", headers={"Authorization": f"Bearer {good}"}, timeout=10)
    check("direct: a token signed with the vault secret is accepted", r.status_code == 200, r.text[:200])
    head, body, sig = good.split(".")
    tampered = f"{head}.{body}.{sig[:-2]}{'AA' if sig[-2:] != 'AA' else 'BB'}"
    r = httpx.get(f"http://127.0.0.1:{inst.ports.rest}/", headers={"Authorization": f"Bearer {tampered}"}, timeout=10)
    check("direct: a tampered signature is refused", r.status_code == 401, r.text)
    r = direct(secret, {**claims, "exp": now - 300}, "")  # PostgREST allows 30 seconds of clock skew
    check("direct: an expired token is refused", r.status_code == 401 and r.json()["code"] == "PGRST303", r.text)
    r = direct("x" * 64, claims, "")
    check("direct: a token signed with another secret is refused", r.status_code == 401, r.text)
    r = direct(secret, {**claims, "aud": "lakebase-data-api:someone-else"}, "")
    check("direct: a token for another audience is refused", r.status_code == 401, r.text)
    r = direct(secret, {**claims, "role": "lakehouse"}, "")
    check("direct: a token naming the superuser role cannot switch to it", r.status_code in (401, 403), r.text)
    r = direct(secret, {**claims, "role": "postgres"}, "")
    check("direct: a token naming another database role cannot switch to it", r.status_code in (401, 403), r.text)


# ------------------------------------------------------------------------------------------------------------------------------ exposure
def exposure() -> None:
    r = call("PUT", f"{DA}/settings", owner_h, json={"exposed_schemas": ["pg_catalog"]})
    check("settings: a system schema is refused", r.status_code == 400 and r.json()["code"] == "invalid_schemas", r.text)
    r = call("PUT", f"{DA}/settings", owner_h, json={"exposed_schemas": ["lakebase_guard"]})
    check("settings: the guard schema of the SQL role is refused", r.status_code == 400 and r.json()["code"] == "invalid_schemas", r.text)
    r = call("PUT", f"{DA}/settings", owner_h, json={"exposed_schemas": ["nope"]})
    check("settings: a schema that does not exist is refused (404)", r.status_code == 404 and r.json()["code"] == "schema_not_found", r.text)
    check("settings: max_rows 0 is refused (422)", call("PUT", f"{DA}/settings", owner_h, json={"max_rows": 0}).status_code == 422)
    check("settings: unknown mapping mode is refused (422)", call("PUT", f"{DA}/settings", owner_h, json={"role_mapping": "everyone"}).status_code == 422)
    pid = call("GET", DA, owner_h).json()["pid"]
    r1 = call("PUT", f"{DA}/settings", owner_h, json={"exposed_schemas": ["shop"], "max_rows": 100})
    check("settings: exposing a schema restarts PostgREST", r1.status_code == 200 and r1.json()["changed"] and r1.json()["restarted"], r1.text)
    pid2 = call("GET", DA, owner_h).json()["pid"]
    check("settings: a new process serves the new configuration", pid2 != pid and 'db-schemas = "shop"' in config_text() and "db-max-rows = 100" in config_text())
    check("settings: old process is gone", not pid_alive(pid))
    r2 = call("PUT", f"{DA}/settings", owner_h, json={"exposed_schemas": ["shop"], "max_rows": 100})
    check("settings: the same settings again change nothing and restart nothing", r2.json() == {"changed": False, "restarted": False} and call("GET", DA, owner_h).json()["pid"] == pid2, r2.text)

    roles = call("GET", f"{DA}/roles", owner_h).json()
    pg = {r["name"]: r["pg_role"] for r in roles["roles"]}
    check("roles: one database role per workspace role, lbapi_ prefix", pg["Editor"] == "lbapi_editor" and pg["Viewer"] == "lbapi_viewer" and pg["Admin"] == "lbapi_admin", pg)
    check("roles: claims are documented", any(c["name"] == "tenant" for c in roles["claims"]) and "permissions" in roles["precedence"])

    page = call("GET", f"{DA}/objects?schema=shop", owner_h).json()
    names = {(i["kind"], i["name"]) for i in page["items"]}
    check("objects: tables and functions are listed, no table is granted", ("table", "notes") in names and ("function", "whoami") in names
          and not any(i["granted"] for i in page["items"] if i["kind"] == "table"), page)
    check("objects: a database other than the served one is refused", call("GET", f"{DA}/objects?schema=shop&database=template1", owner_h).status_code == 409)
    check("objects: pagination (limit 2, offset 2)", (lambda p: len(p["items"]) == 2 and p["total"] == page["total"] and p["offset"] == 2)(call("GET", f"{DA}/objects?schema=shop&limit=2&offset=2", owner_h).json()))
    check("objects: filter by name and kind", [i["name"] for i in call("GET", f"{DA}/objects?schema=shop&kind=table&q=note", owner_h).json()["items"]] == ["notes"])
    check("objects: a system schema is refused", call("GET", f"{DA}/objects?schema=pg_catalog", owner_h).status_code == 400)

    def grants(table: str, kind: str = "table", enabled: bool = True, editor=("SELECT", "INSERT", "UPDATE", "DELETE"), viewer=("SELECT",), signature: str = "", **extra):
        body = {"schema": "shop", "name": table, "kind": kind, "signature": signature, "enabled": enabled, **extra,
                "grants": [{"role": "lbapi_editor", "privileges": list(editor)}, {"role": "lbapi_viewer", "privileges": list(viewer)}]}
        return call("PUT", f"{DA}/objects", owner_h, json=body)

    r = grants("notes")
    check("objects: enable a table for two roles", r.status_code == 200 and r.json()["enabled"] and r.json()["grants"]["lbapi_editor"] == ["DELETE", "INSERT", "SELECT", "UPDATE"], r.text)
    r2 = grants("notes")
    check("objects: enabling again is the same result", r2.status_code == 200 and r2.json() == r.json(), r2.text)
    item = next(i for i in call("GET", f"{DA}/objects?schema=shop&q=notes", owner_h).json()["items"] if i["name"] == "notes")
    check("objects: live grants are listed, recorded, no drift", item["granted"] and item["grants"]["lbapi_viewer"] == ["SELECT"] and item["recorded"] and not item["drift"] and item["schema_exposed"], item)
    check("objects: a table with RLS off shows a warning", item["rls"] is False and any("Row-level security is off" in w for w in item["warnings"]), item["warnings"])
    check("objects: the schema USAGE was granted to the roles", admin(inst, "select has_schema_privilege('lbapi_viewer','shop','usage') u")[0]["u"])
    check("objects: the serial sequence follows INSERT", admin(inst, "select has_sequence_privilege('lbapi_editor','shop.notes_id_seq','usage') u, has_sequence_privilege('lbapi_viewer','shop.notes_id_seq','usage') v")[0] == {"u": True, "v": False})
    check("objects: unknown role is refused", call("PUT", f"{DA}/objects", owner_h, json={"schema": "shop", "name": "notes", "kind": "table", "enabled": True, "grants": [{"role": "postgres", "privileges": ["SELECT"]}]}).status_code == 400)
    check("objects: a privilege outside the list is refused", grants("notes", editor=("TRUNCATE",)).status_code == 400)
    check("objects: enabling without grants is refused", call("PUT", f"{DA}/objects", owner_h, json={"schema": "shop", "name": "notes", "kind": "table", "enabled": True, "grants": []}).status_code == 400)
    check("objects: a missing table is 404", grants("nonexistent").status_code == 404)
    check("objects: a view kind on a table is refused", grants("notes", kind="view").status_code == 400)

    # row-level security: templates, preview, idempotency, switches
    policy = {"schema": "shop", "table": "notes", "name": "own_notes", "command": "ALL", "template": "owner", "column": "owner_id", "roles": []}
    pv = call("POST", f"{DA}/rls/preview", owner_h, json=policy)
    check("rls: preview shows the exact statement", pv.status_code == 200 and 'create policy "own_notes" on "shop"."notes"' in pv.json()["sql"] and "lakebase_api.uid()" in pv.json()["sql"], pv.text)
    check("rls: preview ran nothing", not admin(inst, "select 1 from pg_policies where policyname='own_notes'"))
    c1 = call("POST", f"{DA}/rls/policies", owner_h, json=policy)
    c2 = call("POST", f"{DA}/rls/policies", owner_h, json=policy)
    check("rls: create a policy from the owner template", c1.status_code == 200 and c1.json()["result"] == "created", c1.text)
    check("rls: creating the same policy again changes nothing", c2.status_code == 200 and c2.json()["result"] == "unchanged" and c2.json()["created"] is False, c2.text)
    c3 = call("POST", f"{DA}/rls/policies", owner_h, json={**policy, "command": "SELECT"})
    check("rls: a different policy with that name needs replace (409)", c3.status_code == 409 and c3.json()["code"] == "policy_exists", c3.text)
    c4 = call("POST", f"{DA}/rls/policies", owner_h, json={**policy, "command": "SELECT", "replace": True})
    check("rls: replace swaps the definition", c4.status_code == 200 and c4.json()["result"] == "replaced", c4.text)
    c5 = call("POST", f"{DA}/rls/policies", owner_h, json=policy | {"replace": True})
    check("rls: and back (replace is a normal create when it differs)", c5.json()["result"] == "replaced")
    check("rls: no temporary policy is left behind", [r["policyname"] for r in admin(inst, "select policyname from pg_policies where tablename='notes'")] == ["own_notes"])
    check("rls: a column that is not in the table is refused", call("POST", f"{DA}/rls/policies", owner_h, json=policy | {"name": "x", "column": "nope"}).status_code == 400)
    check("rls: an unsafe policy name is refused", call("POST", f"{DA}/rls/policies", owner_h, json=policy | {"name": "x; drop table shop.notes"}).status_code in (400, 422))
    check("rls: a custom expression with a semicolon is refused", call("POST", f"{DA}/rls/policies", owner_h, json={
        "schema": "shop", "table": "notes", "name": "evil", "template": "custom", "command": "ALL", "using": "true); drop table shop.notes; --"}).status_code == 400)
    check("rls: the table survived", admin(inst, "select count(*) n from shop.notes")[0]["n"] == 3)
    custom = call("POST", f"{DA}/rls/policies", owner_h, json={"schema": "shop", "table": "notes", "name": "custom_ok", "template": "custom", "command": "SELECT", "using": "body is not null", "roles": ["lbapi_admin"]})
    check("rls: a custom expression works for an administrator", custom.status_code == 200 and custom.json()["created"], custom.text)
    check("rls: an unknown role in a policy is refused", call("POST", f"{DA}/rls/policies", owner_h, json=policy | {"name": "x2", "roles": ["postgres"]}).status_code == 400)
    check("rls: a custom INSERT policy with USING is refused", call("POST", f"{DA}/rls/policies", owner_h, json={"schema": "shop", "table": "notes", "name": "x3", "template": "custom", "command": "INSERT", "using": "true"}).status_code == 400)
    d1 = call("DELETE", f"{DA}/rls/policies?schema=shop&table=notes&name=custom_ok", owner_h)
    check("rls: dropping needs the typed name (400)", d1.status_code == 400 and d1.json()["code"] == "confirmation_required", d1.text)
    d2 = call("DELETE", f"{DA}/rls/policies?schema=shop&table=notes&name=custom_ok&confirm=custom_ok", owner_h)
    d3 = call("DELETE", f"{DA}/rls/policies?schema=shop&table=notes&name=custom_ok&confirm=custom_ok", owner_h)
    check("rls: drop works, dropping again is a no-op", d2.json()["dropped"] is True and d3.status_code == 200 and d3.json()["dropped"] is False, (d2.text, d3.text))

    s1 = call("PUT", f"{DA}/rls/table", owner_h, json={"schema": "shop", "table": "notes", "enabled": True, "force": False})
    s2 = call("PUT", f"{DA}/rls/table", owner_h, json={"schema": "shop", "table": "notes", "enabled": True, "force": False})
    check("rls: switch on, twice", s1.json() == {"rls": True, "force": False, "changed": True} and s2.json()["changed"] is False, (s1.text, s2.text))
    f1 = call("PUT", f"{DA}/rls/table", owner_h, json={"schema": "shop", "table": "notes", "enabled": True, "force": True})
    check("rls: FORCE applies to the owner too", f1.json()["force"] is True and admin(inst, "select relforcerowsecurity f from pg_class where oid='shop.notes'::regclass")[0]["f"])
    nd = call("PUT", f"{DA}/rls/table", owner_h, json={"schema": "shop", "table": "notes", "enabled": False})
    check("rls: switching off needs the table name (400)", nd.status_code == 400 and nd.json()["code"] == "confirmation_required" and admin(inst, "select relrowsecurity r from pg_class where oid='shop.notes'::regclass")[0]["r"], nd.text)
    info = call("GET", f"{DA}/rls?schema=shop&table=notes", owner_h).json()
    check("rls: the policy listing shows command, roles and expressions", info["rls"] and info["policies"][0]["name"] == "own_notes" and info["policies"][0]["command"] == "ALL"
          and "lakebase_api.uid()" in info["policies"][0]["using"] and info["policies"][0]["check"], info["policies"])
    item = next(i for i in call("GET", f"{DA}/objects?schema=shop&q=notes", owner_h).json()["items"] if i["name"] == "notes")
    check("objects: with RLS on there is no warning and the policy is counted", item["rls"] and item["policies"] == 1 and not item["warnings"], item)

    grants("orders")
    call("PUT", f"{DA}/rls/table", owner_h, json={"schema": "shop", "table": "orders", "enabled": True, "force": False})
    tenant_policy = {"schema": "shop", "table": "orders", "name": "same_tenant", "command": "ALL", "template": "tenant", "column": "tenant"}
    check("rls: tenant template", call("POST", f"{DA}/rls/policies", owner_h, json=tenant_policy).json()["result"] == "created")
    grants("reports", viewer=("SELECT",))
    call("PUT", f"{DA}/rls/table", owner_h, json={"schema": "shop", "table": "reports", "enabled": True, "force": False})
    role_policy = {"schema": "shop", "table": "reports", "name": "editors_only", "command": "ALL", "template": "role", "role_values": ["Editor", "Admin", "Owner"]}
    rp = call("POST", f"{DA}/rls/policies", owner_h, json=role_policy)
    check("rls: role template", rp.json()["result"] == "created" and "'Admin'" in rp.json()["sql"], rp.text)
    check("rls: role template needs values", call("POST", f"{DA}/rls/policies", owner_h, json=role_policy | {"name": "r2", "role_values": []}).status_code == 400)
    for fn, sig in (("whoami", ""), ("request_headers", "")):
        r = grants(fn, kind="function", editor=("EXECUTE",), viewer=("EXECUTE",), signature=sig)
        check(f"objects: enable the function {fn}", r.status_code == 200, r.text)
    pub = admin(inst, "select has_function_privilege('public', 'shop.whoami()', 'execute') p")
    check("objects: a function open to PUBLIC is flagged", any(i["name"] == "whoami" and i["public"] for i in call("GET", f"{DA}/objects?schema=shop&kind=function", owner_h).json()["items"]) and pub[0]["p"])
    r = grants("whoami", kind="function", enabled=False)
    check("objects: disabling a function open to PUBLIC needs confirmation (409)", r.status_code == 409 and r.json()["code"] == "public_access", r.text)
    r = grants("whoami", kind="function", enabled=False, revoke_public=True)
    r2 = grants("whoami", kind="function", enabled=False)
    check("objects: with revoke_public it is disabled, again is a no-op", r.status_code == 200 and r2.status_code == 200 and not admin(inst, "select has_function_privilege('lbapi_editor', 'shop.whoami()', 'execute') p")[0]["p"], (r.text, r2.text))
    grants("whoami", kind="function", editor=("EXECUTE",), viewer=("EXECUTE",))
    check("objects: and enabled again, executable by the roles only", admin(inst, "select has_function_privilege('lbapi_viewer', 'shop.whoami()', 'execute') a, has_function_privilege('public', 'shop.whoami()', 'execute') b")[0] == {"a": True, "b": False})
    wait_for(lambda: rest(alice_h, "GET", "notes").status_code == 200, 10)


# --------------------------------------------------------------------------------------------------------------------------------- proxy
def ids(r: httpx.Response, key: str = "body") -> list[str]:
    return sorted(row[key] for row in r.json())


def roles_and_rows() -> None:
    check("proxy: Alice sees only her notes (owner template)", ids(rest(alice_h, "GET", "notes")) == ["alice-1", "alice-2"], rest(alice_h, "GET", "notes").text)
    check("proxy: Bob sees only his note", ids(rest(bob_h, "GET", "notes")) == ["bob-1"])
    check("proxy: Alice sees acme orders", ids(rest(alice_h, "GET", "orders"), "item") == ["acme-1", "acme-2"])
    check("proxy: Bob sees globex orders", ids(rest(bob_h, "GET", "orders"), "item") == ["globex-1"])
    check("proxy: Carol (Viewer, group acme) sees acme orders (tenant from her group)", ids(rest(carol_read, "GET", "orders"), "item") == ["acme-1", "acme-2"])
    check("proxy: Alice (Editor) sees the reports", ids(rest(alice_h, "GET", "reports"), "title") == ["q1", "q2"])
    r = rest(carol_read, "GET", "reports")
    check("proxy: Carol (Viewer) sees no reports (role template)", r.status_code == 200 and r.json() == [], r.text)
    who_a = rest(alice_h, "GET", "rpc/whoami").json()
    who_c = rest(carol_read, "GET", "rpc/whoami").json()
    check("proxy: Alice runs as lbapi_editor with her claims", who_a == {"role": "lbapi_editor", "uid": alice["id"], "tenant": ALICE_TENANT, "workspace_role": "Editor", "roles": ["Editor"]}, who_a)
    check("proxy: Carol runs as lbapi_viewer", who_c["role"] == "lbapi_viewer" and who_c["workspace_role"] == "Viewer", who_c)
    who_d = rest(dave_h, "GET", "rpc/whoami").json()
    check("precedence: Viewer plus Editor runs as the role with more permissions (Editor)", who_d["role"] == "lbapi_editor" and who_d["roles"] == ["Editor", "Viewer"], who_d)
    r = rest(nobody_h, "GET", "notes")
    check("a person with no workspace role is refused (403 no_role)", r.status_code == 403 and r.json()["code"] == "no_role", r.text)
    who_o = call("GET", f"{BASE}/rest/rpc/whoami", owner_h)
    check("an administrator (Owner role) is a plain database role, not the superuser", who_o.status_code in (200, 403) and (who_o.status_code == 403 or who_o.json()["role"] == "lbapi_owner"), who_o.text)

    # exposure refusals from PostgreSQL itself
    r = rest(alice_h, "GET", "vault")
    check("not enabled: a table in an exposed schema is refused by PostgreSQL (403)", r.status_code == 403 and r.json()["code"] == "42501", r.text)
    r = rest(alice_h, "GET", "stuff", headers={"Accept-Profile": "hidden"})
    check("not exposed: a table in another schema is refused (406)", r.status_code == 406, r.text)
    check("unknown table is 404 and PostgREST's error body is passed through", rest(alice_h, "GET", "nothing").status_code == 404 and rest(alice_h, "GET", "nothing").json()["code"] == "PGRST205")
    check("viewer cannot write by role (403 from the role gate)", rest(carol_h, "POST", "notes", json={"owner_id": carol["id"], "body": "x"}).status_code == 403)

    # writes honour WITH CHECK
    r = rest(alice_h, "POST", "notes", json={"owner_id": alice["id"], "body": "alice-3"}, headers={"Prefer": "return=representation"})
    check("write: insert own row (201, serial works)", r.status_code == 201 and r.json()[0]["body"] == "alice-3", r.text)
    new_id = r.json()[0]["id"]
    r = rest(alice_h, "POST", "notes", json={"owner_id": bob["id"], "body": "forged"})
    check("write: insert a row for someone else is refused by WITH CHECK (403)", r.status_code == 403 and r.json()["code"] == "42501", r.text)
    r = rest(alice_h, "PATCH", f"notes?owner_id=eq.{bob['id']}", json={"body": "hacked"}, headers={"Prefer": "return=representation"})
    check("write: updating Bob's row touches nothing", r.status_code == 200 and r.json() == [] and admin(inst, "select body from shop.notes where owner_id=%s", (bob["id"],))[0]["body"] == "bob-1", r.text)
    r = rest(alice_h, "PATCH", f"notes?id=eq.{new_id}", json={"owner_id": bob["id"]})
    check("write: moving her row to Bob is refused by WITH CHECK (403)", r.status_code == 403, r.text)
    r = rest(alice_h, "PATCH", f"notes?id=eq.{new_id}", json={"body": "alice-3b"}, headers={"Prefer": "return=representation"})
    check("write: updating her own row works", r.status_code == 200 and r.json()[0]["body"] == "alice-3b", r.text)
    r = rest(alice_h, "DELETE", f"notes?owner_id=eq.{bob['id']}")
    check("write: deleting Bob's row deletes nothing", r.status_code == 204 and admin(inst, "select count(*) n from shop.notes where owner_id=%s", (bob["id"],))[0]["n"] == 1)
    r = rest(alice_h, "DELETE", f"notes?id=eq.{new_id}")
    check("write: deleting her own row works", r.status_code == 204 and admin(inst, "select count(*) n from shop.notes where id=%s", (new_id,))[0]["n"] == 0)
    r = rest(alice_h, "POST", "orders", json={"tenant": BOB_TENANT, "item": "forged"})
    check("write: the tenant template refuses a row for another tenant", r.status_code == 403, r.text)

    # proxy behaviour
    r = rest(alice_h, "POST", "notes", json={"owner_id": alice["id"], "body": "loc"}, headers={"Prefer": "return=headers-only"})
    check("proxy: Location points back at the proxy", r.status_code == 201 and r.headers.get("location", "").startswith(f"{BASE}/rest/notes?id=eq."), dict(r.headers))
    rest(alice_h, "DELETE", "notes?body=eq.loc")
    r = rest(alice_h, "GET", "notes?select=body&limit=1", headers={"Prefer": "count=exact"})
    check("proxy: Content-Range passes through", re.fullmatch(r"0-0/2", r.headers.get("content-range", "")) is not None, dict(r.headers))
    check("proxy: other upstream headers are dropped", "server" not in r.headers or not r.headers["server"].startswith("postgrest"), dict(r.headers))
    hdr = rest(alice_h, "GET", "rpc/request_headers", headers={"Cookie": "ls-session=abc", "X-Evil": "1", "Accept": "application/json", "Range-Unit": "items"}).json()
    low = {k.lower(): v for k, v in hdr.items()}
    jwt = low.get("authorization", "").removeprefix("Bearer ")
    api_token = alice_h["Authorization"].removeprefix("Bearer ")
    check("proxy: Cookie and unknown headers are not forwarded", "cookie" not in low and "x-evil" not in low and "range-unit" not in low, low)
    check("proxy: the browser's Authorization is replaced by a one-request token", jwt.count(".") == 2 and jwt != api_token and api_token not in json.dumps(hdr), low.get("authorization"))
    claims = json.loads(base64.urlsafe_b64decode(jwt.split(".")[1] + "=="))
    check("proxy: the token lives 60 seconds with the documented claims", claims["exp"] - claims["iat"] == 60 and claims["sub"] == alice["id"] and claims["aud"] == dataapi.jwt_audience(inst)
          and claims["role"] == "lbapi_editor" and claims["instance"] == INST and claims["tenant"] == ALICE_TENANT, claims)
    check("proxy: HEAD works", call("HEAD", f"{BASE}/rest/notes", alice_h).status_code == 200)
    r = call("OPTIONS", f"{BASE}/rest/notes")
    check("proxy: OPTIONS is answered locally, without credentials, naming the methods", r.status_code == 204 and "PATCH" in r.headers.get("allow", ""), dict(r.headers))
    check("proxy: a path with .. is refused (400)", rest(alice_h, "GET", "%2e%2e/notes").status_code in (400, 404))
    r = rest(alice_h, "POST", "notes", content=b"x" * (restproxy.MAX_REQUEST_BYTES + 10), headers={"Content-Type": "application/json"})
    check("proxy: an oversized body is refused (413)", r.status_code == 413, r.status_code)
    r = rest(alice_h, "GET", "")
    check("proxy: the root answers PostgREST's description", r.status_code == 200 and "swagger" in r.json() or "openapi" in r.json(), r.text[:100])
    oa = call("GET", f"{DA}/openapi?role=lbapi_editor", owner_h)
    check("openapi route: describes what a role may reach (view as Editor)", oa.status_code == 200 and "/notes" in oa.json()["paths"], oa.text[:200])
    check("openapi route: an unknown role is refused", call("GET", f"{DA}/openapi?role=postgres", owner_h).status_code == 400)
    check("openapi route: the Owner's own role reaches nothing here", "/notes" not in call("GET", f"{DA}/openapi", owner_h).json()["paths"])
    check("logs: tail is bounded", len(call("GET", f"{DA}/logs?lines=3", owner_h).json()["lines"]) <= 3 and call("GET", f"{DA}/logs?lines=100000", owner_h).status_code == 422)

    # disable a table: PostgreSQL refuses again
    body = {"schema": "shop", "name": "reports", "kind": "table", "enabled": False, "grants": []}
    d1, d2 = call("PUT", f"{DA}/objects", owner_h, json=body), call("PUT", f"{DA}/objects", owner_h, json=body)
    check("objects: disabling revokes (idempotent)", d1.status_code == 200 and d2.status_code == 200 and d1.json() == d2.json(), (d1.text, d2.text))
    r = rest(alice_h, "GET", "reports")
    check("objects: a disabled table is refused by PostgreSQL (403)", r.status_code == 403, r.text)
    check("objects: schema usage is kept while other tables are enabled", admin(inst, "select has_schema_privilege('lbapi_viewer','shop','usage') u")[0]["u"])
    call("PUT", f"{DA}/objects", owner_h, json={"schema": "shop", "name": "reports", "kind": "table", "enabled": True, "grants": [{"role": "lbapi_editor", "privileges": ["SELECT"]}]})
    wait_for(lambda: rest(alice_h, "GET", "reports").status_code == 200, 10)
    check("objects: enabling for the Editor role only: Editor sees rows, Viewer is refused", rest(alice_h, "GET", "reports").status_code == 200 and rest(carol_read, "GET", "reports").status_code == 403)
    r = rest(alice_h, "POST", "reports", json={"title": "x"})
    check("write: no INSERT grant on reports is refused by PostgreSQL (403)", r.status_code == 403 and r.json()["code"] == "42501", r.text)


def mapping_modes() -> None:
    r = call("PUT", f"{DA}/settings", owner_h, json={"role_mapping": "user"})
    check("mapping: switching to user mode needs no restart", r.json() == {"changed": True, "restarted": False, "fields": ["role_mapping"]}, r.text)
    who = rest(alice_h, "GET", "rpc/whoami").json()
    expected = dataapi.user_role_name(alice["id"])
    check("mapping user mode: Alice runs as her own role", who["role"] == expected and expected.startswith("lbapi_u_"), who)
    check("mapping user mode: her rows are the same (privileges inherited from lbapi_editor)", ids(rest(alice_h, "GET", "notes")) == ["alice-1", "alice-2"])
    check("mapping user mode: Dave inherits both his roles", rest(dave_h, "GET", "rpc/whoami").json()["role"] == dataapi.user_role_name(dave["id"]))
    members = {r["rolname"] for r in admin(inst, "select r.rolname from pg_auth_members m join pg_roles r on r.oid=m.roleid join pg_roles g on g.oid=m.member where g.rolname=%s", (expected,))}
    check("mapping user mode: her role is a member of lbapi_editor only", members == {"lbapi_editor"}, members)
    call("PUT", f"{DA}/settings", owner_h, json={"role_mapping": "role"})
    check("mapping: back to role mode", rest(alice_h, "GET", "rpc/whoami").json()["role"] == "lbapi_editor")
    check("mapping: role names with equal slugs get a hash", len(set(dataapi.role_map(["Data Eng", "data-eng", "anon", "u x", "Viewer"]).values())) == 5
          and dataapi.role_map(["anon"])["anon"] != "lbapi_anon" and dataapi.role_map(["Viewer"])["Viewer"] == "lbapi_viewer")

    r = call("PUT", f"{DA}/settings", owner_h, json={"allow_anon": True})
    check("anonymous: turning it on restarts and sets the anon role", r.json()["restarted"] and f'db-anon-role = "{dataapi.ANON}"' in config_text(), r.text)
    r = direct(None, None, "notes")
    check("anonymous: the anon role can reach nothing (401/403, no rows)", r.status_code in (401, 403) and "alice" not in r.text, r.text)
    check("anonymous: the grants editor offers it", any(x["pg_role"] == dataapi.ANON for x in call("GET", f"{DA}/roles", owner_h).json()["roles"]))
    call("PUT", f"{DA}/settings", owner_h, json={"allow_anon": False})
    check("anonymous: and off again refuses", direct(None, None, "notes").status_code == 401)


# ---------------------------------------------------------------------------------------------------------------------------------- scopes
def scopes_and_secrets() -> None:
    r = rest(alice_read, "POST", "notes", json={"owner_id": alice["id"], "body": "x"})
    check("scopes: a data.read token cannot POST (403)", r.status_code == 403, r.text)
    check("scopes: a data.read token cannot PATCH or DELETE", rest(alice_read, "PATCH", "notes?id=eq.1", json={"body": "x"}).status_code == 403 and rest(alice_read, "DELETE", "notes?id=eq.1").status_code == 403)
    check("scopes: a data.read token can read", rest(alice_read, "GET", "notes").status_code == 200)
    r = rest(alice_other, "GET", "notes")
    check("scopes: a token without a Managed PostgreSQL scope cannot use the proxy (403)", r.status_code == 403, r.text)
    check("scopes: no credentials is 401", call("GET", f"{BASE}/rest/notes").status_code == 401)
    check("scopes: the same token cannot reach management either", call("POST", f"{DA}/enable", alice_h).status_code == 403)

    # secrets
    old_secret = dataapi.jwt_secret(inst)
    old_pw = store.secret_get(INST, dataapi.SECRET_PASSWORD)
    old_token, _ = restproxy.token_for(inst, alice)
    r = httpx.get(f"http://127.0.0.1:{inst.ports.rest}/notes", headers={"Authorization": f"Bearer {old_token}"}, timeout=10)
    check("rotation: a fresh token works on the loopback port", r.status_code == 200, r.text)
    version = call("GET", DA, owner_h).json()["secret_version"]
    pid = call("GET", DA, owner_h).json()["pid"]
    r1 = call("POST", f"{DA}/rotate-secret", owner_h, json={"from_version": version})
    r2 = call("POST", f"{DA}/rotate-secret", owner_h, json={"from_version": version})
    check("rotation: first call rotates and restarts", r1.status_code == 200 and r1.json() == {"rotated": True, "secret_version": version + 1}, r1.text)
    check("rotation: the same request again does nothing", r2.json() == {"rotated": False, "secret_version": version + 1}, r2.text)
    st = call("GET", DA, owner_h).json()
    check("rotation: a new process runs with the new version", st["state"] == "running" and st["pid"] != pid and st["secret_version"] == version + 1, st)
    check("rotation: the secrets changed", dataapi.jwt_secret(inst) != old_secret and store.secret_get(INST, dataapi.SECRET_PASSWORD) != old_pw)
    r = httpx.get(f"http://127.0.0.1:{inst.ports.rest}/notes", headers={"Authorization": f"Bearer {old_token}"}, timeout=10)
    check("rotation: the old token is refused", r.status_code == 401, r.text)
    check("rotation: the proxy works with the new secret", rest(alice_h, "GET", "notes").status_code == 200)
    check("rotation: the old password no longer logs in", subprocess.run(["psql", f"postgresql://{dataapi.AUTHENTICATOR}:{old_pw}@127.0.0.1:{inst.ports.postgres}/{dataapi.served_database(inst)}", "-Atc", "select 1"],
                                                                          capture_output=True, text=True, timeout=20).returncode != 0)
    check("rotation: a stale from_version of 0 is rejected as invalid (422)", call("POST", f"{DA}/rotate-secret", owner_h, json={"from_version": 0}).status_code == 422)


# ------------------------------------------------------------------------------------------------------------------------------- guards
def guards() -> None:
    # quota
    ops_quotas.set_defaults({"lakebase_requests_per_day": 1}, None, "check")
    r = rest(alice_h, "GET", "notes")
    check("quota: a used-up daily limit answers 429", r.status_code == 429 and r.json()["code"] == "quota_exceeded", r.text)
    ops_quotas.set_defaults({}, None, "check")
    check("quota: and works again without the limit", rest(alice_h, "GET", "notes").status_code == 200)

    # read-only environment: the guard in app/env/protection.py runs before the route; patch the runtime view of the environment
    real = runtime.current
    runtime.current = lambda: {"name": "check", "slug": "check", "read_only": True, "readonly_allow": [], "deploy_freeze": False, "require_confirm": False}  # type: ignore[assignment]
    try:
        r = rest(alice_h, "POST", "notes", json={"owner_id": alice["id"], "body": "ro"})
        check("read-only environment: POST is refused before it reaches the proxy (403 environment_read_only)", r.status_code == 403 and r.json()["code"] == "environment_read_only", r.text)
        check("read-only environment: DELETE and PATCH too", rest(alice_h, "DELETE", "notes?id=eq.1").status_code == 403 and rest(alice_h, "PATCH", "notes?id=eq.1", json={}).status_code == 403)
        check("read-only environment: GET still works", rest(alice_h, "GET", "notes").status_code == 200)
    finally:
        runtime.current = real  # type: ignore[assignment]
    check("read-only environment: normal again afterwards", rest(alice_h, "POST", "notes", json={"owner_id": alice["id"], "body": "rw"}).status_code == 201)
    rest(alice_h, "DELETE", "notes?body=eq.rw")

    # stopped instance
    r = call("POST", f"{BASE}/stop", owner_h)
    check("guard: the instance stops", r.status_code == 200, r.text)
    time.sleep(dataapi.UP_CACHE_SECONDS + 0.3)
    r = rest(alice_h, "GET", "notes")
    check("guard: stopped instance answers 503 with a plain reason", r.status_code == 503 and "stopped" in r.json()["detail"], r.text)
    check("guard: summary says unavailable", call("GET", f"{DA}/summary", owner_h).json()["available"] is False)
    r = call("POST", f"{BASE}/start", owner_h)
    check("guard: the instance starts again", r.status_code == 200, r.text)
    check("guard: the Data API serves again after the instance is back (PostgREST reconnects)",
          wait_for(lambda: rest(alice_h, "GET", "notes").status_code == 200, 40), rest(alice_h, "GET", "notes").text)

    # burst of writes against a lowered write limit
    ops_limits.save({"write": 4})
    ops_limits.reset()
    codes = [rest(alice_h, "POST", "notes", json={"owner_id": alice["id"], "body": f"burst-{i}"}).status_code for i in range(10)]
    ops_limits.save({"write": ops_limits.DEFAULTS["write"]})
    ops_limits.reset()
    check("rate limit: a burst of writes gets 429 once the limit is lowered", 429 in codes and 201 in codes, codes)
    admin(inst, "delete from shop.notes where body like 'burst-%%'")

    # disabled
    pid = call("GET", DA, owner_h).json()["pid"]
    d1, d2 = call("POST", f"{DA}/disable", owner_h), call("POST", f"{DA}/disable", owner_h)
    check("disable: first call stops, second changes nothing", d1.json()["changed"] is True and d2.json()["changed"] is False, (d1.text, d2.text))
    check("disable: the process is gone and the port is free", wait_for(lambda: not pid_alive(pid), 15) and not listening(inst.ports.rest))
    r = rest(alice_h, "GET", "notes")
    check("disable: the proxy answers 503", r.status_code == 503 and r.json()["code"] == "data_api_unavailable", r.text)
    check("disable: the authenticator cannot log in", admin(inst, "select rolcanlogin c from pg_roles where rolname=%s", (dataapi.AUTHENTICATOR,))[0]["c"] is False)
    check("disable: the pid file is gone", not dataapi.pid_path(inst).exists())
    check("disable: restart refuses while disabled (409)", call("POST", f"{DA}/restart", owner_h).status_code == 409)
    r = call("POST", f"{DA}/enable", owner_h)
    check("enable: again after disable", r.status_code == 200 and r.json()["changed"] is True and rest(alice_h, "GET", "notes").status_code == 200, r.text)


# ---------------------------------------------------------------------------------------------------------------------------- supervision
def supervision() -> None:
    proc = dataapi._procs[INST]
    pid = proc.pid
    # app crash: the process lives on, the application forgets it; the next start adopts it
    dataapi._procs.pop(INST)
    changed = dataapi.enable(inst)
    adopted = dataapi._procs.get(INST)
    check("adoption: a process of an earlier run with the same configuration is adopted, not restarted",
          adopted is not None and adopted.pid == pid and adopted.popen is None and pid_alive(pid) and changed["changed"] is False, (adopted, changed))
    # same, but started with another configuration: killed and replaced
    rec = json.loads(dataapi.pid_path(inst).read_text())
    dataapi.pid_path(inst).write_text(json.dumps({**rec, "fingerprint": "stale"}))
    dataapi._procs.pop(INST)
    dataapi.enable(inst)
    new = dataapi._procs[INST]
    check("adoption: a process with another configuration is killed and replaced", new.pid != pid and wait_for(lambda: not pid_alive(pid), 15) and pid_alive(new.pid), (pid, new.pid))
    # a pid file that names a process that is not ours: it must not be killed
    foreign = subprocess.Popen(["sleep", "120"])
    try:
        dataapi._procs.pop(INST)
        old = new.pid
        dataapi.pid_path(inst).write_text(json.dumps({"pid": foreign.pid, "fingerprint": "x", "started": time.time()}))
        dataapi._terminate(old, None)  # stands in for the crash that left the earlier process behind
        wait_for(lambda: not pid_alive(old), 15)
        dataapi.enable(inst)
        check("adoption: a pid file of a foreign process is ignored and the foreign process is left alone", foreign.poll() is None and dataapi._procs[INST].pid != foreign.pid
              and dataapi.runtime(inst)["state"] == "running")
    finally:
        foreign.kill()
        foreign.wait()
    # a pid file for a dead process
    pid = dataapi._procs[INST].pid
    dataapi._stop_locked(inst)
    dataapi.pid_path(inst).write_text(json.dumps({"pid": 999999, "fingerprint": "x", "started": time.time()}))
    dataapi.enable(inst)
    check("adoption: a pid file of a dead process is replaced", dataapi.runtime(inst)["state"] == "running" and json.loads(dataapi.pid_path(inst).read_text())["pid"] == dataapi._procs[INST].pid)

    # crash recovery by the supervisor
    dataapi.ensure_supervisor()
    pid = dataapi._procs[INST].pid
    os.kill(pid, signal.SIGKILL)
    check("supervisor: a killed process comes back", wait_for(lambda: dataapi.runtime(inst)["state"] == "running" and dataapi._procs[INST].pid != pid, 40), dataapi.runtime(inst))
    check("supervisor: and serves", rest(alice_h, "GET", "notes").status_code == 200)

    # log rotation
    log = dataapi.log_path(inst)
    with log.open("ab") as f:
        f.write(b"x\n" * dataapi.LOG_MAX_BYTES)
    dataapi._rotate_log(inst)
    check("log: a log over the limit is rotated at start", log.with_suffix(".log.1").exists() and not log.exists() or log.stat().st_size < dataapi.LOG_MAX_BYTES)


def clone_cleanup() -> None:
    register(CLONE.id, CLONE_ENGINE)  # the backup module's provider looks every instance up by name
    clone, engine = CLONE, CLONE_ENGINE
    engine.start()
    try:
        admin_ok = dataapi.enable(clone)
        check("clone: the Data API runs on its own port", admin_ok["changed"] and dataapi.runtime(clone)["state"] == "running" and clone.ports.rest != inst.ports.rest
              and bool(listening(clone.ports.rest)))
        pid = dataapi._procs[clone.id].pid
        dataapi.apply_settings(clone, {"exposed_schemas": []})
        check("clone: its secrets are its own", dataapi.jwt_secret(clone) != dataapi.jwt_secret(inst))
        instances.run_drop(clone)
        check("clone: deleting it stops the process", wait_for(lambda: not pid_alive(pid), 15) and not listening(clone.ports.rest))
        check("clone: its settings, secrets and object rows are gone", store.kv_get(clone.id, dataapi.SETTINGS_KEY) is None and store.secret_names(clone.id) == [])
        check("clone: the primary is untouched", dataapi.runtime(inst)["state"] == "running")
    finally:
        engine.stop()


# ------------------------------------------------------------------------------------------------------------------------------- secrets scan
def audit_and_secrets() -> None:
    writes = read_audit("lakebase.dataapi.write")
    check("audit: writes through the proxy are audited with method, table and status", any(a["details"]["method"] == "POST" and a["details"]["table"] == "notes" and a["details"]["status"] == 201 for a in writes), writes[:2])
    check("audit: refusals are audited as denied", any(a["outcome"] == "denied" for a in writes))
    check("audit: no body is recorded", all(set(a["details"]) <= {"method", "table", "status", "rows", "role"} for a in writes))
    reads = read_audit("lakebase.dataapi.read")
    check("audit: reads are sampled (far fewer rows than reads)", 0 < len(reads) < 20, len(reads))
    for action in ("enable", "disable", "settings", "rotate_secret", "object.enable", "object.disable", "rls.policy.create", "rls.policy.drop", "rls.table"):
        check(f"audit: lakebase.dataapi.{action} is recorded", bool(read_audit(f"lakebase.dataapi.{action}")))
    rows = json.dumps(settings_store.query_audit(None, None, None, 5000, 0)["items"])
    secrets = {"jwt secret": dataapi.jwt_secret(inst), "authenticator password": store.secret_get(INST, dataapi.SECRET_PASSWORD) or ""}
    for label, value in secrets.items():
        check(f"secrets: the {label} is not in an audit row", value and value not in rows)
        check(f"secrets: the {label} is not in an API answer", value and not any(value in b for b in seen_bodies))
        hits = []
        for root, _dirs, files in os.walk(HOME):
            for f in files:
                p = Path(root) / f
                try:
                    if p.stat().st_size < 200_000_000 and value.encode() in p.read_bytes():
                        hits.append(str(p.relative_to(HOME)))
                except OSError:
                    continue
        check(f"secrets: the {label} is in no file under the data root (config, logs, server log, stores)", not hits, hits)
    check("secrets: the sealed copy in the vault is not clear text", all(v not in sqlite_text() for v in secrets.values()))


def sqlite_text() -> str:
    return Path(store.path()).read_bytes().decode("latin-1")


def cleanup() -> None:
    try:
        instances.run_shutdown()
    except Exception as e:  # noqa: BLE001
        print("cleanup: shutdown hooks failed:", e)
    for i in instances.list_all():
        try:
            i.engine.stop()
        except Exception as e:  # noqa: BLE001
            print("cleanup: could not stop", i.id, e)


def main() -> int:
    try:
        seed()
        lifecycle()
        direct_port()
        exposure()
        roles_and_rows()
        mapping_modes()
        scopes_and_secrets()
        guards()
        supervision()
        clone_cleanup()
        audit_and_secrets()
    finally:
        cleanup()
    ports = [inst.ports.rest, inst.ports.postgres, CLONE.ports.rest, CLONE.ports.postgres]
    check("cleanup: nothing of ours listens any more", wait_for(lambda: not any(listening(p) for p in ports), 20), [listening(p) for p in ports])
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
