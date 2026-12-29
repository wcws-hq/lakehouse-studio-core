#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for enterprise RBAC. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_rbac.py                 # in process, throwaway LAKEHOUSE_HOME, sign-in on
    uv run python scripts/check_rbac.py --url http://127.0.0.1:8770   # against an ISOLATED launcher started with LAKEHOUSE_AUTH=enabled on a fresh data root

In-process it first migrates a hand-built legacy database (old role maps, per-environment overrides, account admins) and checks nothing was lost or widened,
then runs the matrix: people with preset, custom, group-inherited, nested-group, expired and per-workspace roles, a service principal, and about 100 outcomes
across account, workspace and object scope: deny precedence, expiry, last-admin protection, role-in-use deletion, token scope intersection, explain, cache
invalidation, approvals and self-elevation. It then runs the escalation matrix: a workspace administrator against the owner and the account admins (password and second-factor
resets, reset links, deleting and deactivating), invitations carrying account-scope roles and groups (at issue time and again at acceptance), the user, service principal and
group forms and group routes, role edits, access settings, single sign-on, the token policy, tokens of other people, and a scope-limited token against the account console. It ends
with a sweep of every API route: unauthenticated callers get 401 unless the route is intentionally public,
a Viewer cannot change anything, and every non-public route is covered by a token scope rule. Against a launcher (`--url`) the matrix runs over HTTP with a
second workspace (`prod`) and the in-process-only parts (legacy migration, route sweep) are skipped. A short block checks entitlements per workspace (a grant in `dev` is not one in
`prod`, explain names it, an inherited one cannot be removed); the rest is `check_entitlements.py`.
"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ORIGIN = {"Origin": "http://localhost:3000"}
_visitors = iter(range(1, 250))


def visitor() -> dict[str, str]:
    """Origin header plus a distinct caller address for a sign-in or another unauthenticated call: against a launcher every request comes from this machine and the
    sign-in rate class counts per address, so the launcher is told who the visitor is the way a reverse proxy does (X-Forwarded-For from loopback, app/clientip.py)."""
    return {**ORIGIN, "X-Forwarded-For": f"203.0.113.{next(_visitors)}"}


PASSWORD = "Rbac-Check-Passw0rd!x1"
failures: list[str] = []
passed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
    else:
        failures.append(name)
        print(f"FAIL  {name} {detail}")


# ================================================================================================================================ legacy migration

LEGACY_ADMIN = ["admin.manage", "tokens.create", "engines.manage", "warehouses.manage", "warehouses.use", "sql.execute", "code.execute", "catalog.read", "catalog.write",
                "audit.read", "metrics.read", "pii.erase", "secrets.read", "secrets.manage", "docintel.read", "docintel.run", "docintel.manage"]
LEGACY_EDITOR = ["tokens.create", "warehouses.use", "sql.execute", "code.execute", "catalog.read", "catalog.write", "secrets.read", "secrets.manage", "docintel.read",
                 "docintel.run", "docintel.manage"]
LEGACY_VIEWER = ["catalog.read", "warehouses.use", "secrets.read", "docintel.read"]


def legacy_phase() -> None:
    home = tempfile.mkdtemp(prefix="lh-rbac-legacy-")
    os.environ.update({"LAKEHOUSE_HOME": home, "LAKEHOUSE_AUTH": "enabled"})
    for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_IDENTITY_DB"):
        os.environ.pop(name, None)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from app import paths
        from app.stores import environments as control

        control.create_env(slug="dev", name="Dev", instance_port=18001, port_offset=0, is_default=True)
        control.create_env(slug="prod", name="Prod", instance_port=18002, port_offset=1000)
        k = sqlite3.connect(paths.control_dir() / "control.sqlite")
        k.execute("create table env_role_overrides (slug text not null, principal_id text not null, roles text not null, primary key (slug, principal_id))")
        k.executemany("insert into env_role_overrides values (?,?,?)", [("prod", "bob", json.dumps(["Admin"])), ("prod", "carol", json.dumps(["Viewer"]))])
        k.commit()
        k.close()
        a = sqlite3.connect(paths.control_dir() / "account.sqlite")
        a.execute("create table account_admins (principal_id text primary key, granted_at text not null, granted_by text not null)")
        a.execute("insert into account_admins values ('alice','2026-01-01','owner')")
        a.commit()
        a.close()
        c = sqlite3.connect(paths.data_file("settings.sqlite"))
        c.executescript("""
            create table principals (id text primary key, kind text not null, username text not null unique, display_name text not null default '',
              active integer not null default 1, created_at text not null);
            create table groups (id text primary key, name text not null unique, description text not null default '', created_at text not null);
            create table group_members (group_id text not null, principal_id text not null, primary key (group_id, principal_id));
            create table roles (id text primary key, name text not null unique, description text not null default '', permissions text not null, builtin integer not null default 0);
            create table principal_roles (principal_id text not null, role_id text not null, primary key (principal_id, role_id));
            create table group_roles (group_id text not null, role_id text not null, primary key (group_id, role_id));
        """)
        roles = {"Admin": ("r-admin", LEGACY_ADMIN, 1), "Editor": ("r-editor", LEGACY_EDITOR, 1), "Viewer": ("r-viewer", LEGACY_VIEWER, 1),
                 "Analyst": ("r-analyst", ["catalog.read", "audit.read"], 0), "Reporter": ("r-reporter", ["catalog.read", "metrics.read"], 0)}
        for name, (rid, perms, builtin) in roles.items():
            c.execute("insert into roles values (?,?,?,?,?)", (rid, name, "", json.dumps(perms), builtin))
        for i, (pid, kind) in enumerate((("owner", "user"), ("alice", "user"), ("bob", "user"), ("carol", "user"), ("svc", "service_principal"), ("dave", "user"))):
            c.execute("insert into principals values (?,?,?,?,1,?)", (pid, kind, f"{pid}@localhost" if kind == "user" else pid, pid, f"2026-01-0{i + 1}"))
        c.execute("insert into groups values ('g-eng','Eng','','2026-01-01')")
        c.execute("insert into group_members values ('g-eng','carol')")
        c.execute("insert into group_roles values ('g-eng','r-editor')")
        for pid, rid in (("owner", "r-admin"), ("alice", "r-editor"), ("bob", "r-viewer"), ("svc", "r-viewer"), ("dave", "r-reporter")):
            c.execute("insert into principal_roles values (?,?)", (pid, rid))
        c.commit()
        c.close()

        from app.auth import rbac, rbac_schema
        from app.auth import permissions as perms
        from app.stores import settings as store

        by_name = {r["name"]: r for r in store.list_roles()}
        pset = lambda n: set(by_name[n]["permissions"])  # noqa: E731

        def held(pid: str, ws: str | None) -> set[str]:
            with rbac.use_environment(ws):
                return set(rbac.own_permissions(pid))

        check("legacy: roles table gained kinds; Admin, Editor, Viewer are system roles", all(by_name[n]["kind"] == "system" for n in ("Admin", "Editor", "Viewer")))
        check("legacy: a custom role named like a new preset is renamed, not overwritten", "Analyst (custom 1)" in by_name and set(by_name["Analyst (custom 1)"]["permissions"]) == {"audit.read", "catalog.read"})
        check("legacy: the new Analyst preset exists and is protected", by_name["Analyst"]["kind"] == "preset")
        check("legacy: the custom Reporter role is untouched", by_name["Reporter"]["kind"] == "custom" and set(by_name["Reporter"]["permissions"]) == {"catalog.read", "metrics.read"})
        check("legacy: owner keeps admin in every workspace", all(perms.PERMISSIONS.keys() <= held("owner", ws) for ws in ("dev", "prod")) and rbac.owner_id() == "owner")
        check("legacy: alice keeps Editor everywhere", held("alice", "dev") - perms.ACCOUNT_PERMISSIONS == pset("Editor"))
        check("legacy: alice stays an account admin (account_admins migrated)", rbac.is_account_admin("alice"))
        check("legacy: bob is a Viewer in dev", held("bob", "dev") == pset("Viewer"))
        check("legacy: bob's prod override (Admin) became a workspace assignment", pset("Admin") <= held("bob", "prod"))
        check("legacy: carol inherits Editor through her group in dev", held("carol", "dev") == pset("Editor"))
        check("legacy: carol's prod override (Viewer) still REPLACES the group role there", held("carol", "prod") == pset("Viewer"))
        check("legacy: a Migrated deny role was generated for the replace semantics", any(n.startswith("Migrated deny") for n in by_name) or any(r["kind"] == "migrated" for r in store.list_roles()))
        check("legacy: service principal keeps Viewer", held("svc", "dev") == pset("Viewer") and held("svc", "prod") == pset("Viewer"))
        check("legacy: dave keeps his custom role", held("dave", "dev") == {"catalog.read", "metrics.read"})
        new_perms = {"shell.execute", "apps.create"}
        check("legacy: the migrated Admin and the owner pick up shell.execute and apps.create (the code-defined roles carry them)", new_perms <= pset("Admin") and new_perms <= held("owner", "dev"))
        check("legacy: nobody else gained them: alice's Editor, bob's Viewer, carol's group Editor and dave's custom role", not new_perms & (held("alice", "dev") | held("bob", "dev") | held("carol", "dev") | held("dave", "dev"))
              and not new_perms & (pset("Editor") | pset("Viewer")))
        check("legacy: nobody gained admin they did not have", not any("admin.manage" in held(p, ws) for p in ("alice", "bob", "carol", "svc", "dave") for ws in ("dev",)) and "admin.manage" not in held("carol", "prod"))
        with store._idb() as conn:
            tables = {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
            before = conn.execute("select count(*) from role_assignments").fetchone()[0]
            rbac_schema.ensure(conn)
            after = conn.execute("select count(*) from role_assignments").fetchone()[0]
            members = conn.execute("select source, member_kind from group_members where group_id='g-eng'").fetchall()
        check("legacy: the old role tables are gone", not ({"principal_roles", "group_roles"} & tables))
        check("legacy: running the migration again changes nothing", before == after)
        check("legacy: group membership kept as manual", [tuple(m) for m in members] == [("manual", "principal")])
        k = sqlite3.connect(paths.control_dir() / "control.sqlite")
        check("legacy: env_role_overrides dropped from the control store", k.execute("select 1 from sqlite_master where name='env_role_overrides'").fetchone() is None)
        k.close()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def seeded_phase() -> None:
    """A database seeded by the release before shell.execute and apps.create existed. Opening it with this release gives the code-defined roles (Owner, Admin) both, leaves
    the Editor permissions, a custom role and every assignment exactly as they were, records a new role version once, and changes nothing the second time."""
    home = tempfile.mkdtemp(prefix="lh-rbac-seeded-")
    os.environ.update({"LAKEHOUSE_HOME": home, "LAKEHOUSE_AUTH": "enabled"})
    for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_IDENTITY_DB"):
        os.environ.pop(name, None)
    backend = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(backend))
    try:
        from app.auth import rbac_admin
        from app.stores import settings as store

        new = {"shell.execute", "apps.create"}
        owner = store.owner()
        custom = rbac_admin.create_role(owner, "Builder", "Python and SQL", ["catalog.read", "catalog.write", "code.execute"])
        role_ids = {r["name"]: r["id"] for r in store.list_roles()}
        store.create_principal("user", "eve@example.com", "Eve", [role_ids["Editor"]], [])
        store.create_principal("user", "cam@example.com", "Cam", [custom["id"]], [])
        store.create_principal("user", "ada@example.com", "Ada", [role_ids["Admin"]], [])
        path = store.IDENTITY_PATH

        def rows() -> dict[str, tuple[list[str], int, str]]:
            con = sqlite3.connect(path)
            try:
                return {n: (sorted(json.loads(p)), v, d) for n, p, v, d in con.execute("select name, permissions, version, description from roles")}
            finally:
                con.close()

        def counts() -> tuple[int, int]:
            con = sqlite3.connect(path)
            try:
                return con.execute("select count(*) from role_assignments").fetchone()[0], con.execute("select count(*) from role_versions").fetchone()[0]
            finally:
                con.close()

        # leave the rows as the previous release stored them: no new permissions on the code-defined roles, the old Editor description
        con = sqlite3.connect(path)
        for name in ("Owner", "Admin"):
            had = [p for p in rows()[name][0] if p not in new]
            con.execute("update roles set permissions=?, version=1 where name=?", (json.dumps(had), name))
        con.execute("update roles set description='Build and run workloads.' where name='Editor'")
        con.commit()
        con.close()
        before = rows()
        check("seeded: setup, the stored Owner and Admin lack both permissions", not new & (set(before["Owner"][0]) | set(before["Admin"][0])))
        assignments_before, versions_before = counts()

        def open_with_this_release() -> None:
            subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(backend)!r}); from app.stores import settings; settings.list_roles()"], check=True, env=dict(os.environ))

        open_with_this_release()
        after = rows()
        check("seeded: Owner and Admin gained shell.execute and apps.create", new <= set(after["Owner"][0]) and new <= set(after["Admin"][0]), str({n: sorted(new - set(after[n][0])) for n in ("Owner", "Admin")}))
        check("seeded: ... and their version moved on once", after["Admin"][1] == before["Admin"][1] + 1 and after["Owner"][1] == before["Owner"][1] + 1)
        check("seeded: Editor kept its permissions exactly and has neither", after["Editor"][0] == before["Editor"][0] and not new & set(after["Editor"][0]))
        check("seeded: Viewer and the presets (Data Engineer, ML Engineer, Analyst) have neither", not new & {p for n in ("Viewer", "Data Engineer", "ML Engineer", "Analyst", "Auditor") for p in after[n][0]})
        check("seeded: the custom role is untouched (permissions, version)", after["Builder"][:2] == before["Builder"][:2] and not new & set(after["Builder"][0]))
        assignments_after, versions_after = counts()
        check("seeded: every assignment is as it was", assignments_after == assignments_before)
        check("seeded: the new role versions are recorded (Owner, Admin and the Editor description)", versions_after > versions_before)
        open_with_this_release()
        check("seeded: opening it again changes nothing", rows() == after and counts() == (assignments_after, versions_after))
    finally:
        shutil.rmtree(home, ignore_errors=True)


# ====================================================================================================================================== matrix


class Person:
    def __init__(self, name: str, client, pid: str) -> None:
        self.name, self.client, self.id = name, client, pid

    def call(self, method: str, path: str, workspace: str | None = None, **kw):
        headers = {**ORIGIN, **kw.pop("headers", {})}
        if workspace:
            headers["X-Lakehouse-Env"] = workspace
        return self.client.request(method, path, headers=headers, **kw)


def matrix(base_url: str | None) -> None:
    import httpx

    home = None
    if base_url is None:
        home = tempfile.mkdtemp(prefix="lh-rbac-")
        os.environ.update({"LAKEHOUSE_HOME": home, "LAKEHOUSE_AUTH": "enabled"})
        for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_IDENTITY_DB", "LAKEHOUSE_ORIGINS"):
            os.environ.pop(name, None)
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from fastapi.testclient import TestClient

        from app.auth import passwords
        from app.auth import store as auth_store
        from app.main import app
        from app.stores import environments as control
        from app.stores import settings as store

        control.create_env(slug="dev", name="Dev", instance_port=18001, port_offset=0, is_default=True)
        control.create_env(slug="prod", name="Prod", instance_port=18002, port_offset=1000)

        def new_client():
            return TestClient(app)

        owner = store.owner()
        auth_store.set_hash(owner["id"], passwords.hash_password(PASSWORD))
        owner_name = owner["username"]
        os.environ["LAKEHOUSE_ENV"] = "dev"  # the process serves `dev`; a request for another workspace swaps it (in a launcher each workspace is its own process)

        def workspace_scope(ws: str | None):
            class _Ctx:
                def __enter__(self_inner):
                    self_inner.old = os.environ.get("LAKEHOUSE_ENV")
                    if ws:
                        os.environ["LAKEHOUSE_ENV"] = ws

                def __exit__(self_inner, *a):
                    os.environ["LAKEHOUSE_ENV"] = self_inner.old or "dev"
            return _Ctx()
    else:
        def new_client():
            return httpx.Client(base_url=base_url, timeout=60)

        workspace_scope = None
        c0 = new_client()
        r = c0.post("/api/auth/setup", headers=ORIGIN, json={"email": "owner@example.com", "display_name": "Owner", "password": PASSWORD})
        check("setup: the first owner is created", r.status_code == 200, r.text[:200])
        owner_name = c0.get("/api/settings/whoami").json()["username"]

    def login(name: str, password: str = PASSWORD) -> Person:
        c = new_client()
        r = c.post("/api/auth/login", headers=visitor(), json={"username": name, "password": password})
        assert r.status_code == 200, f"login {name}: {r.status_code} {r.text[:200]}"
        who = c.get("/api/settings/whoami").json()
        return Person(name, c, who["id"])

    O = login(owner_name)
    if base_url is not None:
        r = O.call("POST", "/api/account/workspaces", json={"name": "Prod", "slug": "prod"})
        check("setup: a second workspace (prod) is created", r.status_code == 201, r.text[:200])
        for _ in range(60):
            items = O.call("GET", "/api/environments").json()["items"]
            if next((e for e in items if e["slug"] == "prod"), {}).get("status") == "running":
                break
            time.sleep(2)

    def req(person: Person, method: str, path: str, ws: str | None = None, **kw):
        if base_url is None and ws:
            with workspace_scope(ws):
                return person.call(method, path, **kw)
        return person.call(method, path, workspace=ws, **kw)

    def make_user(name: str, kind: str = "user") -> str:
        if base_url is None:
            p = store.create_principal(kind, name if kind != "user" else f"{name}@example.com", name, [], [])
            if kind == "user":
                auth_store.set_hash(p["id"], passwords.hash_password(PASSWORD))
            return p["id"]
        path = "/api/account/users" if kind == "user" else "/api/account/service-principals"
        body = {"username": f"{name}@example.com" if kind == "user" else name, "display_name": name, **({"password": PASSWORD} if kind == "user" else {})}
        r = O.call("POST", path, json=body)
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def role_id(name: str) -> str:
        return next(r["id"] for r in O.call("GET", "/api/rbac/roles").json() if r["name"] == name)

    def assign(holder: str, role: str, scope: str = "account", ws: str | None = None, **extra):
        r = O.call("POST", "/api/rbac/assignments", json={"principal_id": holder, "role_id": role_id(role), "scope_type": scope, "scope_id": ws, **extra})
        assert r.status_code in (200, 201), f"assign {role}: {r.status_code} {r.text}"
        return r.json()

    def explain(pid: str, permission: str, ws: str | None = None) -> bool:
        r = O.call("GET", "/api/rbac/explain", params={"principal_id": pid, "permission": permission, **({"workspace": ws} if ws else {})})
        assert r.status_code == 200, r.text
        return r.json()["allowed"]

    def can_object(pid: str, kind: str, obj: str, needed: str, ws: str | None = None) -> bool:
        r = O.call("GET", "/api/rbac/explain", params={"principal_id": pid, "kind": kind, "object": obj, "needed": needed, **({"workspace": ws} if ws else {})})
        assert r.status_code == 200, r.text
        return r.json()["allowed"]

    # ---------------------------------------------------------------------------------------------------------------------------- registry and roles
    reg = O.call("GET", "/api/rbac/registry").json()
    check("registry: permissions carry area, plain description and risk", all(p["description"] and p["risk"] in reg["risks"] for p in reg["permissions"]))
    check("registry: account permissions are flagged", {p["key"] for p in reg["permissions"] if p["account"]} == {"account.admin", "account.billing.read", "access_requests.read", "access_requests.manage"})
    roles = {r["name"]: r for r in O.call("GET", "/api/rbac/roles").json()}
    for n in ("Owner", "Admin", "Editor", "Viewer", "Account Admin", "Analyst", "Data Engineer", "ML Engineer", "Auditor", "Security Admin", "Billing and Ops Viewer"):
        check(f"roles: {n} is a protected template", n in roles and roles[n]["kind"] in ("system", "preset"))
    check("roles: Auditor holds read, audit.read, ai.activity.read and identity.read, and no write permission", set(roles["Auditor"]["permissions"]) >= {"catalog.read", "audit.read", "metrics.read", "secrets.read", "ai.activity.read", "identity.read"}
          and not set(roles["Auditor"]["permissions"]) & {"catalog.write", "sql.execute", "code.execute", "identity.manage", "admin.manage"})
    ai_keys = {"ai.governance.manage", "ai.activity.read"}
    check("registry: the AI governance permissions are listed in their own area with plain descriptions", ai_keys <= {p["key"] for p in reg["permissions"] if p["area"] == "ai"}
          and "ai" in {a["id"] for a in reg["areas"]} and {p["key"]: p["risk"] for p in reg["permissions"] if p["key"] in ai_keys} == {"ai.governance.manage": "critical", "ai.activity.read": "high"})
    check("roles: Admin and Owner hold both AI governance permissions", all(ai_keys <= set(roles[n]["permissions"]) for n in ("Admin", "Owner")))
    check("roles: Security Admin holds both, Auditor only the activity permission, Editor and Viewer neither",
          ai_keys <= set(roles["Security Admin"]["permissions"]) and "ai.governance.manage" not in roles["Auditor"]["permissions"]
          and not ai_keys & (set(roles["Editor"]["permissions"]) | set(roles["Viewer"]["permissions"])))
    build_keys = {"shell.execute", "apps.create"}
    check("registry: shell.execute and apps.create are listed in the build area with risk high, so the role editor shows the badge",
          {p["key"]: (p["area"], p["risk"]) for p in reg["permissions"] if p["key"] in build_keys} == {k: ("build", "high") for k in build_keys})
    check("registry: code.execute no longer claims to be a shell on the server", "shell on the server" not in next(p["description"] for p in reg["permissions"] if p["key"] == "code.execute"))
    check("roles: Admin and Owner hold shell.execute and apps.create", all(build_keys <= set(roles[n]["permissions"]) for n in ("Admin", "Owner")))
    check("roles: Editor, Viewer and every preset hold neither, and Editor keeps code.execute",
          not any(build_keys & set(roles[n]["permissions"]) for n in ("Editor", "Viewer", "Analyst", "Data Engineer", "ML Engineer", "Auditor", "Security Admin", "Billing and Ops Viewer"))
          and "code.execute" in roles["Editor"]["permissions"])
    r = O.call("POST", f"/api/rbac/roles/{roles['Editor']['id']}/clone", json={"name": "Editor with apps and shell"})
    cloned = r.json() if r.status_code == 201 else {"id": ""}
    r = O.call("PATCH", f"/api/rbac/roles/{cloned['id']}", json={"permissions": sorted({*cloned.get("permissions", []), *build_keys}), "note": "builders"})
    check("roles: an administrator clones Editor and adds both permissions", r.status_code == 200 and build_keys <= set(r.json()["permissions"]) and r.json()["kind"] == "custom", r.text[:200])
    O.call("DELETE", f"/api/rbac/roles/{cloned['id']}")  # keeps the role list the later checks count as it was
    r = O.call("PATCH", f"/api/rbac/roles/{roles['Viewer']['id']}", json={"permissions": ["catalog.read", "code.execute"]})
    check("roles: a protected role cannot be edited", r.status_code == 400, r.text[:120])
    r = O.call("DELETE", f"/api/rbac/roles/{roles['Editor']['id']}")
    check("roles: a protected role cannot be deleted", r.status_code == 400)
    r = O.call("POST", f"/api/rbac/roles/{roles['Analyst']['id']}/clone", json={"name": "Reporter"})
    check("roles: a preset can be cloned into an editable custom role", r.status_code == 201 and r.json()["kind"] == "custom")
    reporter = r.json()
    r = O.call("PATCH", f"/api/rbac/roles/{reporter['id']}", json={"permissions": ["catalog.read", "metrics.read"], "note": "narrow"})
    check("roles: editing a custom role bumps its version", r.status_code == 200 and r.json()["version"] == 2)
    v = O.call("GET", f"/api/rbac/roles/{reporter['id']}/versions").json()
    check("roles: versions record what was added and removed", len(v) == 2 and "metrics.read" in v[0]["added"] and "sql.execute" in v[0]["removed"])
    r = O.call("POST", "/api/rbac/roles", json={"name": "Bad", "permissions": ["nope.nope"]})
    check("roles: unknown permissions are refused", r.status_code == 400)
    r = O.call("POST", "/api/rbac/roles", json={"name": "Reporter", "permissions": ["catalog.read"]})
    check("roles: duplicate names are refused", r.status_code == 409)

    # ------------------------------------------------------------------------------------------------------------------------------------ people
    ids = {n: make_user(n) for n in ("alice", "bob", "carol", "dave", "erin", "frank", "grace", "heidi", "sec", "acct", "ivan")}
    sp = make_user("ci-bot", "service_principal")
    assign(ids["alice"], "Analyst")
    assign(ids["bob"], "Data Engineer")
    assign(ids["carol"], "Viewer")
    assign(ids["dave"], "Reporter", "workspace", "dev")
    expired = assign(ids["frank"], "Editor", days=1)
    with __import__("app.stores.settings", fromlist=["x"])._idb() if base_url is None else _Null() as conn:
        if base_url is None:
            conn.execute("update role_assignments set expires_at='2020-01-01T00:00:00+00:00' where id=?", (expired["id"],))
    if base_url is not None:
        r = O.call("PATCH", f"/api/rbac/assignments/{expired['id']}", json={"expires_at": (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3)))})
        time.sleep(4)
    assign(ids["grace"], "Admin", "workspace", "dev")
    assign(ids["grace"], "Viewer", "workspace", "prod")
    assign(ids["sec"], "Security Admin")
    assign(ids["acct"], "Account Admin")
    assign(sp, "Viewer")
    # groups: erin is in Eng, nested in Data; Data holds Data Engineer in dev only
    g_data = O.call("POST", "/api/settings/groups", json={"name": "Data", "description": "", "members": [], "roles": []}).json()["id"]
    g_eng = O.call("POST", "/api/settings/groups", json={"name": "Eng", "description": "", "members": [ids["erin"]], "roles": []}).json()["id"]
    r = O.call("PUT", f"/api/rbac/groups/{g_data}/children", json={"children": [g_eng]})
    check("groups: a group can be nested in another", r.status_code == 200 and r.json()["child_groups"][0]["id"] == g_eng)
    r = O.call("PUT", f"/api/rbac/groups/{g_eng}/children", json={"children": [g_data]})
    check("groups: a nesting cycle is refused", r.status_code == 400)
    assign(g_data, "Data Engineer", "workspace", "dev")
    assign(ids["heidi"], "Editor")
    r = O.call("POST", "/api/rbac/roles", json={"name": "NoCode", "description": "", "permissions": ["code.execute"]})
    nocode = r.json()["id"]
    r = O.call("POST", "/api/rbac/assignments", json={"principal_id": ids["heidi"], "role_id": nocode, "scope_type": "workspace", "scope_id": "prod", "effect": "deny"})
    check("deny: an administrator can add a deny assignment", r.status_code == 201)

    # ------------------------------------------------------------------------------------------------------------ the permission matrix (about 45)
    cases = [
        # (person, permission, workspace, expected)
        ("alice", "sql.execute", "dev", True), ("alice", "catalog.write", "dev", False), ("alice", "code.execute", "dev", False), ("alice", "catalog.read", "prod", True),
        ("bob", "code.execute", "dev", True), ("bob", "warehouses.manage", "prod", True), ("bob", "admin.manage", "dev", False), ("bob", "identity.manage", "dev", False),
        ("carol", "catalog.read", "dev", True), ("carol", "sql.execute", "dev", False), ("carol", "catalog.write", "prod", False), ("carol", "audit.read", "dev", False),
        ("dave", "metrics.read", "dev", True), ("dave", "metrics.read", "prod", False), ("dave", "catalog.read", "prod", False), ("dave", "sql.execute", "dev", False),
        ("erin", "code.execute", "dev", True), ("erin", "warehouses.manage", "dev", True), ("erin", "code.execute", "prod", False), ("erin", "catalog.read", "prod", False),
        ("frank", "sql.execute", "dev", False), ("frank", "catalog.read", "dev", False),
        ("grace", "admin.manage", "dev", True), ("grace", "code.execute", "dev", True), ("grace", "admin.manage", "prod", False), ("grace", "catalog.write", "prod", False),
        ("grace", "catalog.read", "prod", True),
        ("heidi", "code.execute", "dev", True), ("heidi", "code.execute", "prod", False), ("heidi", "sql.execute", "prod", True),
        ("sec", "identity.manage", "dev", True), ("sec", "audit.read", "prod", True), ("sec", "sql.execute", "dev", False), ("sec", "admin.manage", "dev", False),
        ("acct", "account.admin", "dev", True), ("acct", "catalog.read", "dev", False), ("acct", "sql.execute", "prod", False),
        ("ci-bot", "catalog.read", "dev", True), ("ci-bot", "sql.execute", "dev", False), ("ci-bot", "secrets.read", "prod", True),
        ("owner", "admin.manage", "prod", True), ("owner", "account.admin", "dev", True), ("owner", "code.execute", "prod", True),
        ("grace", "shell.execute", "dev", True), ("grace", "apps.create", "dev", True), ("owner", "shell.execute", "prod", True), ("owner", "apps.create", "prod", True),
        ("bob", "shell.execute", "dev", False), ("bob", "apps.create", "dev", False), ("heidi", "shell.execute", "dev", False), ("heidi", "apps.create", "dev", False),
        ("erin", "shell.execute", "dev", False), ("erin", "apps.create", "dev", False), ("alice", "apps.create", "dev", False), ("carol", "shell.execute", "dev", False),
        ("ivan", "catalog.read", "dev", False),
        ("sec", "ai.governance.manage", "dev", True), ("sec", "ai.activity.read", "prod", True), ("carol", "ai.activity.read", "dev", False), ("carol", "ai.governance.manage", "dev", False),
        ("bob", "ai.governance.manage", "dev", False), ("alice", "ai.activity.read", "dev", False), ("grace", "ai.governance.manage", "dev", True), ("owner", "ai.activity.read", "prod", True),
    ]
    ids["ci-bot"] = sp
    ids["owner"] = O.id
    for who, perm, ws, want in cases:
        check(f"matrix: {who} {'holds' if want else 'lacks'} {perm} in {ws}", explain(ids[who], perm, ws) is want)
    r = O.call("GET", "/api/rbac/explain", params={"principal_id": ids["erin"], "permission": "code.execute", "workspace": "dev"}).json()
    via = [s for s in r["chain"] if s.get("via")]
    check("explain: the chain names the nested groups the grant came through", bool(via) and via[0]["via"] == ["Eng", "Data"] and via[0]["role"] == "Data Engineer", str(via)[:200])
    r = O.call("GET", "/api/rbac/explain", params={"principal_id": ids["heidi"], "permission": "code.execute", "workspace": "prod"}).json()
    check("explain: a deny is reported as the reason and beats the Editor allow", not r["allowed"] and any(s["effect"] == "deny" for s in r["chain"]))
    r = O.call("GET", "/api/rbac/explain", params={"principal_id": ids["frank"], "permission": "sql.execute", "workspace": "dev"}).json()
    check("explain: an expired assignment grants nothing and is not listed as a source", not r["allowed"] and not any(s.get("contributes") for s in r["chain"]))
    r = O.call("GET", f"/api/rbac/effective/principal/{ids['grace']}", params={"workspace": "prod"}).json()
    check("effective: grace is a Viewer in prod", sorted(r["permissions"]) == sorted(roles["Viewer"]["permissions"]))
    r = O.call("GET", f"/api/rbac/effective/principal/{ids['grace']}", params={"workspace": "dev"}).json()
    check("effective: grace is an Admin in dev", "admin.manage" in r["permissions"] and r["risk"] == "critical")

    # ------------------------------------------------------------------------------------------------------------------------------- entitlements (the rest is check_entitlements.py)
    ent = ["workspace-access", "databricks-sql-access", "allow-cluster-create", "allow-instance-pool-create"]
    check("entitlements: the hidden entitlement roles are not in the role list; each role lists the entitlements it holds whole",
          not any(n.startswith("Entitlement: ") and n.split(": ", 1)[1] in ent for n in roles) and roles["Editor"]["entitlements"] == ent[:2] and roles["Admin"]["entitlements"] == ent
          and roles["Viewer"]["entitlements"] == ent[:1] and roles["Billing and Ops Viewer"]["entitlements"] == [])
    check("entitlements: the registry lists the four with their bundles", [e["name"] for e in reg["entitlements"]] == ent and reg["entitlements"][2]["permissions"] == ["warehouses.manage"])
    ent_user = make_user("entitled")
    ent_path = f"/api/settings/users/{ent_user}"
    r = req(O, "PATCH", ent_path, "dev", json={"entitlements": [ent[1]]})
    check("entitlements: a grant made in dev is a workspace-scope grant: sql.execute holds in dev and not in prod",
          r.status_code == 200 and explain(ent_user, "sql.execute", "dev") is True and explain(ent_user, "sql.execute", "prod") is False and explain(ent_user, "warehouses.manage", "dev") is False)
    r = req(O, "GET", f"/api/rbac/effective/principal/{ent_user}", "dev").json()
    check("entitlements: effective access lists it as a direct grant in dev and nothing in prod", [e["name"] for e in r["entitlements"]] == [ent[1]] and r["entitlements"][0]["direct"] is True
          and req(O, "GET", f"/api/rbac/effective/principal/{ent_user}", "prod").json()["entitlements"] == [])
    r = req(O, "GET", "/api/rbac/explain", "dev", params={"principal_id": ent_user, "permission": "sql.execute", "workspace": "dev"}).json()
    check("entitlements: explain names the entitlement as the reason", any(s.get("entitlement") == ent[1] for s in r["chain"]) and r["entitlements"] == [ent[1]])
    check("entitlements: an Analyst holds databricks-sql-access through the role, so it cannot be removed (400 naming the role) and a grant of it stores nothing",
          req(O, "PATCH", f"/api/settings/users/{ids['alice']}", "dev", json={"entitlements": []}).status_code == 400 and req(O, "PATCH", f"/api/settings/users/{ids['alice']}", "dev", json={"entitlements": [ent[0], ent[1]]}).status_code == 200)
    check("entitlements: taking it away takes only what it granted", req(O, "PATCH", ent_path, "dev", json={"entitlements": []}).status_code == 200 and explain(ent_user, "sql.execute", "dev") is False)
    req(O, "DELETE", ent_path, "dev")

    # ---------------------------------------------------------------------------------------------------------------- real enforcement over HTTP
    alice, carol, bob, sec, acct = (login(f"{n}@example.com") for n in ("alice", "carol", "bob", "sec", "acct"))
    check("enforce: a Viewer cannot send a write (403 from the route gate)", req(carol, "POST", "/api/queries", json={"name": "x"}).status_code == 403)
    check("enforce: an Analyst may run SQL", req(alice, "POST", "/api/sql/execute", json={"sql": "select 1"}).status_code != 403)
    check("enforce: a Viewer may not read the role assignments", req(carol, "GET", "/api/rbac/assignments").status_code == 403)
    check("enforce: a Viewer may read the registry and roles", req(carol, "GET", "/api/rbac/registry").status_code == 200 and req(carol, "GET", "/api/rbac/roles").status_code == 200)
    check("enforce: a Viewer may ask why they themselves hold something", req(carol, "GET", "/api/rbac/explain", params={"principal_id": carol.id, "permission": "catalog.read"}).status_code == 200)
    check("enforce: ... but not about someone else", req(carol, "GET", "/api/rbac/explain", params={"principal_id": alice.id, "permission": "catalog.read"}).status_code == 403)
    check("enforce: whoami lists the effective permissions", "catalog.read" in req(carol, "GET", "/api/settings/whoami").json()["permissions"])
    # names are unique ignoring case (sign-in, invitations and the CSV import look names up ignoring case, so a case variant would shadow the real one), and a read the
    # caller may not make is a 403, never a server error
    check("names: a user whose email differs only in case is refused", O.call("POST", "/api/settings/users", json={"username": "ALICE@Example.com", "display_name": "x"}).status_code == 409)
    check("names: ... also a service principal, a group and a role",
          O.call("POST", "/api/settings/service-principals", json={"username": "CI-BOT"}).status_code == 409 and O.call("POST", "/api/settings/groups", json={"name": "DATA"}).status_code == 409
          and O.call("POST", "/api/rbac/roles", json={"name": "VIEWER", "permissions": ["catalog.read"]}).status_code == 409)
    check("names: ... and renaming a group or a role onto one",
          O.call("PATCH", f"/api/settings/groups/{g_eng}", json={"name": "data"}).status_code == 409 and O.call("PATCH", f"/api/rbac/roles/{reporter['id']}", json={"name": "NOCODE"}).status_code == 409)
    check("enforce: listing the assignments of a workspace without standing there is a 403", req(carol, "GET", "/api/rbac/assignments", params={"scope_type": "workspace", "scope_id": "dev"}).status_code == 403)
    if base_url is None:
        from app.auth import rbac as resolver

        held_recheck = resolver._RECHECK
        resolver._RECHECK = 3600.0  # the resolver does not re-read the database file by itself: what the answer shows is only what the write dropped from the snapshot
        try:
            resolver.snapshot()
            made = store.create_principal("user", "stale-probe@example.com", "probe", [role_id("Viewer")], [])
            check("writes: a person created with a role comes back holding it", [x["name"] for x in made["roles"]] == ["Viewer"], str(made["roles"]))
            check("writes: ... and removing the role shows in the answer to the change", store.update_principal(made["id"], "user", None, None, [], None)["roles"] == [])
            grp = store.create_group("StaleProbe", "", [made["id"]], [role_id("Viewer")])
            resolver.snapshot()
            check("writes: a group created with a role comes back holding it, and its member inherits it", [x["name"] for x in grp["roles"]] == ["Viewer"] and
                  [x["name"] for x in store.get_principal(made["id"])["roles"]] == ["Viewer"])
            r = O.call("PATCH", f"/api/settings/users/{made['id']}", json={"roles": [role_id("Editor")]})
            logged = next(a for a in O.call("GET", "/api/settings/audit", params={"action": "user.update"}).json()["items"] if a["target_id"] == made["id"])
            check("writes: the audit entry of a role change records the roles before and after",
                  r.status_code == 200 and [x["name"] for x in r.json()["roles"]] == ["Editor", "Viewer"] and (logged["details"] or {}).get("roles", {}).get("to") == ["Editor", "Viewer"], str(logged))
        finally:
            resolver._RECHECK = held_recheck

    # AI governance and AI data protection: the routers decide by permission (the coarse role gate skips these prefixes, so a Security Admin may write)
    def live(path: str) -> bool:
        return req(O, "GET", path).status_code != 404  # the routers land from other work; each group of checks runs when its routes exist
    gov, prot, act = "/api/ai-governance", "/api/ai-protection", "/api/ai-governance/activity/summary"
    auditor_id = make_user("auditor")
    assign(auditor_id, "Auditor")
    auditor, heidi = login("auditor@example.com"), login("heidi@example.com")
    mutations = [("POST", f"{gov}/templates", {"name": "Denied", "description": "", "base": "builtin-internal"}), ("PUT", f"{gov}/assignments", {"scope_kind": "workspace", "scope_id": "*", "template_id": "builtin-open"}),
                 ("POST", f"{gov}/test-prompt", {"texts": ["hello"]}), ("PUT", f"{prot}/settings", {"enabled": True}), ("POST", f"{prot}/migration", {"dry_run": True}),
                 ("POST", f"{prot}/verify", {}), ("POST", f"{prot}/rotate/data-key", {"confirm": "rotate_data_key"}), ("POST", f"{prot}/legal-access", {"owner_id": carol.id, "reason": "x" * 30})]
    if live(f"{gov}/templates"):
        for who, label in ((carol, "a Viewer"), (heidi, "an Editor")):
            codes = [req(who, "GET", p).status_code for p in (f"{gov}/templates", f"{gov}/assignments", f"{gov}/effective")]
            check(f"ai: {label} cannot read templates, assignments or the effective policy", codes == [403, 403, 403], str(codes))
            codes = [req(who, m, p, json=b).status_code for m, p, b in mutations]
            check(f"ai: {label} gets 403 on every AI governance and protection change", codes == [403] * len(mutations), str(codes))
        codes = [req(auditor, m, p, json=b).status_code for m, p, b in mutations]
        check("ai: an Auditor cannot change anything (templates, assignments, test prompt, settings, migration, rotation, legal access)", codes == [403] * len(mutations), str(codes))
        check("ai: an Auditor reads the templates and the effective policy (ai.activity.read)", req(auditor, "GET", f"{gov}/templates").status_code == 200 and req(auditor, "GET", f"{gov}/effective").status_code == 200)
        check("ai: a Security Admin creates a template and repeating it is safe",
              (first := req(sec, "POST", f"{gov}/templates", json={"name": "Rbac check", "description": "", "base": "builtin-internal"})).status_code in (200, 201)
              and req(sec, "POST", f"{gov}/templates", json={"name": "Rbac check", "description": "", "base": "builtin-internal"}).json()["id"] == first.json()["id"], first.text[:160])
        tid = first.json()["id"]
        check("ai: a Security Admin edits it, and an Auditor cannot", req(sec, "PUT", f"{gov}/templates/{tid}", json={"description": "edited"}).status_code == 200
              and req(auditor, "PUT", f"{gov}/templates/{tid}", json={"description": "nope"}).status_code == 403 and req(auditor, "DELETE", f"{gov}/templates/{tid}").status_code == 403)
        check("ai: a Security Admin changes where it applies", req(sec, "PUT", f"{gov}/assignments", json={"scope_kind": "workspace", "scope_id": "*", "template_id": tid}).status_code == 200
              and req(sec, "DELETE", f"{gov}/assignments/workspace/*").status_code == 200)
        check("ai: an administrator (Admin role) does everything: read, create and archive", req(O, "GET", f"{gov}/templates").status_code == 200
              and req(O, "PUT", f"{gov}/templates/{tid}", json={"description": "owner"}).status_code == 200 and req(O, "DELETE", f"{gov}/templates/{tid}").status_code == 200)
        check("ai: anonymous callers get 401", new_client().get(f"{gov}/templates").status_code == 401)
    else:
        print("note  ai: /api/ai-governance/templates is not registered; the template permission checks were skipped")
    if live(act):
        check("ai: a Viewer and an Editor cannot read the activity", [req(who, "GET", act).status_code for who in (carol, heidi)] == [403, 403])
        check("ai: an Auditor, a Security Admin and an Admin read the activity", [req(who, "GET", act).status_code for who in (auditor, sec, O)] == [200, 200, 200])
    else:
        print("note  ai: /api/ai-governance/activity/summary is not registered; the activity checks were skipped")
    if live(f"{prot}/status"):
        check("ai: protection status is refused to a Viewer and an Editor, read by an Auditor, a Security Admin and an Admin",
              [req(who, "GET", f"{prot}/status").status_code for who in (carol, heidi, auditor, sec, O)] == [403, 403, 200, 200, 200])
        check("ai: an Auditor cannot see the key provider", req(auditor, "GET", f"{prot}/provider").status_code == 403)
    else:
        print("note  ai: /api/ai-protection/status is not registered; the protection checks were skipped")

    # token scopes intersect with role permissions
    r = req(alice, "POST", "/api/settings/tokens", json={"comment": "scoped", "lifetime_days": 1, "scopes": ["catalog.read"]})
    check("token: an Analyst may create a read-only token", r.status_code == 201, r.text[:150])
    tok = r.json().get("token", "")
    t = new_client()
    me = t.get("/api/settings/whoami", headers={"Authorization": f"Bearer {tok}"}).json()
    check("token: effective permissions are the roles INTERSECT the scopes", me.get("permissions") == ["catalog.read"], str(me.get("permissions")))
    r = t.post("/api/sql/execute", headers={**ORIGIN, "Authorization": f"Bearer {tok}"}, json={"sql": "select 1"})
    check("token: a call outside the scopes is refused with token_scope", r.status_code == 403 and r.json().get("code") == "token_scope")
    r = req(alice, "POST", "/api/settings/tokens", json={"comment": "greedy", "lifetime_days": 1, "scopes": ["jobs.manage"]})
    check("token: a scope the owner's role cannot back is refused", r.status_code == 400)

    # ---------------------------------------------------------------------------------------------------------------------------- object levels
    def put_acl(kind: str, obj: str, entries: list[dict]) -> int:
        return O.call("PUT", f"/api/ml-permissions/{kind}/{obj}", json={"entries": entries}).status_code

    check("object: owner sets an access list on a dashboard", put_acl("dashboard", "d1", [{"principal_kind": "group", "principal_id": g_data, "level": "CAN_EDIT"},
                                                                                       {"principal_kind": "user", "principal_id": ids["carol"], "level": "CAN_VIEW"}]) == 200)
    check("object: a member of a NESTED group inherits the group's level", can_object(ids["erin"], "dashboard", "d1", "CAN_EDIT", "dev"))
    check("object: a direct entry gives its level", can_object(ids["carol"], "dashboard", "d1", "CAN_VIEW", "dev"))
    check("object: ... and not a stronger one", not can_object(ids["carol"], "dashboard", "d1", "CAN_EDIT", "dev"))
    check("object: somebody not on the list is shut out of a restricted object", not can_object(ids["alice"], "dashboard", "d1", "CAN_VIEW", "dev"))
    set_items = lambda mode: O.call("PUT", "/api/rbac/workspace-visibility", json={"mode": mode}).status_code == 200  # noqa: E731
    check("object: with workspace items open, an unlisted object stays open", set_items("open") and can_object(ids["alice"], "dashboard", "never-shared", "CAN_VIEW", "dev"))
    check("object: with workspace items private (the default), an unlisted one is closed to everyone but administrators",
          set_items("private") and not can_object(ids["alice"], "dashboard", "never-shared", "CAN_VIEW", "dev") and can_object(ids["owner"], "dashboard", "never-shared", "CAN_VIEW", "dev"))
    check("object: workspace admins bypass the list", can_object(ids["grace"], "dashboard", "d1", "CAN_MANAGE", "dev"))
    check("object: ... but not in the workspace where they are only a Viewer", not can_object(ids["grace"], "dashboard", "d1", "CAN_MANAGE", "prod"))
    r = O.call("POST", "/api/policies/models/rules", json={"kind": "dashboard", "object": "d1", "principal": {"kind": "group", "id": g_data}, "level": "CAN_EDIT", "effect": "deny", "note": "freeze"})
    check("object: a deny rule can be added", r.status_code == 201, r.text[:150])
    check("object: deny beats the group grant (nested group member)", not can_object(ids["erin"], "dashboard", "d1", "CAN_EDIT", "dev"))
    check("object: deny leaves the weaker levels above the line alone", can_object(ids["carol"], "dashboard", "d1", "CAN_VIEW", "dev"))
    rule_id = r.json()["id"]
    O.call("DELETE", f"/api/policies/models/rules/{rule_id}")
    check("object: removing the deny restores access at once (cache invalidated)", can_object(ids["erin"], "dashboard", "d1", "CAN_EDIT", "dev"))
    # inheritance: catalog -> schema -> table
    check("object: a catalog grant is set", put_acl("catalog", "main", [{"principal_kind": "group", "principal_id": g_data, "level": "CAN_READ"}]) == 200)
    check("object: it is inherited by a schema", can_object(ids["erin"], "schema", "main.sales", "CAN_READ", "dev"))
    check("object: and by a table", can_object(ids["erin"], "table", "main.sales.orders", "CAN_READ", "dev"))
    check("object: but not as a stronger level", not can_object(ids["erin"], "table", "main.sales.orders", "CAN_EDIT", "dev"))
    check("object: others are shut out of the restricted catalog subtree", not can_object(ids["alice"], "table", "main.sales.orders", "CAN_READ", "dev"))
    put_acl("schema", "main.sales", [{"principal_kind": "user", "principal_id": ids["alice"], "level": "CAN_EDIT"}])
    check("object: a schema grant applies to its tables", can_object(ids["alice"], "table", "main.sales.orders", "CAN_EDIT", "dev"))
    who = O.call("GET", "/api/rbac/effective/object", params={"kind": "table", "object": "main.sales.orders", "needed": "CAN_READ", "workspace": "dev"}).json()
    names = {p["username"] for p in who["principals"]}
    check("object: 'who can read this table' lists the people with a reason", {"erin@example.com", "alice@example.com"} <= names and all(p["reason"] for p in who["principals"]))
    put_acl("secret", "s1", [])
    check("object: a secret with no list is closed to non-admins", not can_object(ids["bob"], "secret", "s1", "CAN_USE", "dev") and can_object(ids["grace"], "secret", "s1", "CAN_USE", "dev"))

    # ------------------------------------------------------------------------------------------------------------------------------------ safety
    r = O.call("DELETE", f"/api/rbac/roles/{reporter['id']}")
    check("safety: a role in use cannot be deleted without reassigning", r.status_code == 409 and "assigned" in r.text, r.text[:160])
    imp = O.call("POST", f"/api/rbac/roles/{reporter['id']}/impact", json={"permissions": ["catalog.read"]}).json()
    check("safety: impact preview says who changes access", imp["user_count"] == 1 and "will change effective access" in imp["summary"], str(imp)[:200])
    r = O.call("DELETE", f"/api/rbac/roles/{reporter['id']}", params={"reassign_to": roles["Viewer"]["id"]})
    check("safety: deleting with a reassign target moves the assignments", r.status_code == 200 and explain(ids["dave"], "catalog.read", "dev"))
    owner_assign = next(a for a in O.call("GET", "/api/rbac/assignments", params={"principal_id": O.id}).json() if a["role_name"] == "Owner")
    check("safety: the owner's Owner assignment is protected", owner_assign["protected"] and O.call("DELETE", f"/api/rbac/assignments/{owner_assign['id']}").status_code == 403)
    r = O.call("POST", "/api/rbac/assignments", json={"principal_id": O.id, "role_id": nocode, "scope_type": "account", "effect": "deny"})
    check("safety: the owner cannot be denied (break-glass)", r.status_code == 403)
    check("safety: the owner still holds everything", explain(O.id, "code.execute", "dev"))
    r = O.call("PATCH", f"/api/settings/users/{O.id}", json={"active": False})
    check("safety: the owner, the last administrator, cannot be deactivated", r.status_code in (400, 409, 422) and ("admin.manage" in r.text or "owner" in r.text), r.text[:160])
    r = O.call("DELETE", f"/api/settings/users/{O.id}")
    check("safety: ... nor deleted", r.status_code in (400, 409, 422))
    r = req(sec, "POST", "/api/rbac/roles", json={"name": "Sneaky", "description": "", "permissions": ["code.execute"]})
    check("safety: a Security Admin cannot create a role with permissions they lack", r.status_code == 403, r.text[:160])
    r = req(sec, "POST", "/api/rbac/roles", json={"name": "Sneaky shell", "description": "", "permissions": ["shell.execute", "apps.create"]})
    check("safety: ... and cannot hand out shell.execute or apps.create they do not hold", r.status_code == 403, r.text[:160])
    r = req(sec, "POST", "/api/rbac/assignments", json={"principal_id": sec.id, "role_id": roles["Admin"]["id"], "scope_type": "account"})
    check("safety: ... nor give themselves Admin", r.status_code == 403)
    catalog_only = O.call("POST", "/api/rbac/roles", json={"name": "CatalogOnly", "description": "", "permissions": ["catalog.read"]}).json()["id"]
    r = req(sec, "POST", "/api/rbac/assignments", json={"principal_id": ids["ivan"], "role_id": catalog_only, "scope_type": "workspace", "scope_id": "dev"})
    check("safety: a Security Admin may hand out roles within their own permissions", r.status_code == 201, r.text[:160])
    check("cache: the new assignment applies at once", explain(ids["ivan"], "catalog.read", "dev"))
    aid = r.json()["id"]
    O.call("DELETE", f"/api/rbac/assignments/{aid}")
    check("cache: ... and removing it applies at once", not explain(ids["ivan"], "catalog.read", "dev"))
    r = O.call("POST", "/api/rbac/assignments", json={"principal_id": ids["ivan"], "role_id": roles["Viewer"]["id"], "scope_type": "workspace", "scope_id": "dev", "expires_at": "2020-01-01"})
    check("expiry: an expiry in the past is refused", r.status_code == 400)
    r = O.call("POST", "/api/rbac/assignments", json={"principal_id": ids["ivan"], "role_id": roles["Viewer"]["id"], "scope_type": "workspace", "scope_id": "nowhere"})
    check("scope: an unknown workspace is refused", r.status_code == 400)
    r = O.call("POST", "/api/rbac/assignments", json={"principal_id": ids["ivan"], "role_id": roles["Billing and Ops Viewer"]["id"], "scope_type": "workspace", "scope_id": "dev"})
    check("scope: a role is assigned at account scope when it has account permissions", r.status_code == 201 and not explain(ids["ivan"], "account.billing.read", "dev"))
    # self-elevation by an account admin, then approvals
    r = req(acct, "POST", "/api/rbac/assignments", json={"principal_id": acct.id, "role_id": roles["Admin"]["id"], "scope_type": "workspace", "scope_id": "dev"})
    check("elevation: an account admin may hand themselves a workspace role", r.status_code == 201, r.text[:160])
    audit = O.call("GET", "/api/settings/audit", params={"action": "rbac.self_elevation"}).json()
    check("elevation: ... and it is audited as self-elevation", audit["total"] >= 1)
    r = O.call("PUT", "/api/rbac/settings", json={"require_admin_approval": True})
    check("approval: the second-administrator setting can be turned on", r.status_code == 200 and r.json()["require_admin_approval"])
    r = req(acct, "POST", "/api/rbac/assignments", json={"principal_id": ids["ivan"], "role_id": roles["Admin"]["id"], "scope_type": "workspace", "scope_id": "dev"})
    pending = r.json().get("pending")
    check("approval: granting an administrative role waits for a second administrator", r.status_code == 201 and pending and not explain(ids["ivan"], "admin.manage", "dev"), r.text[:200])
    again = req(acct, "POST", "/api/rbac/assignments", json={"principal_id": ids["ivan"], "role_id": roles["Admin"]["id"], "scope_type": "workspace", "scope_id": "dev"}).json().get("pending")
    waiting = [a for a in O.call("GET", "/api/rbac/approvals", params={"status": "pending"}).json() if a["payload"]["holder_id"] == ids["ivan"]]
    check("approval: asking twice for the same grant (a double click) is still one request", bool(again) and again["id"] == pending["id"] and len(waiting) == 1, str(waiting)[:200])
    r = req(acct, "POST", f"/api/rbac/approvals/{pending['id']}/decision", json={"approve": True})
    check("approval: nobody approves their own request", r.status_code == 403)
    r = O.call("POST", f"/api/rbac/approvals/{pending['id']}/decision", json={"approve": True, "reason": "ok"})
    check("approval: another administrator approves and the grant is made", r.status_code == 200 and explain(ids["ivan"], "admin.manage", "dev"))
    r = O.call("PUT", "/api/rbac/settings", json={"require_admin_approval": False})
    r = O.call("POST", "/api/rbac/assignments", json={"principal_id": ids["ivan"], "role_id": roles["Auditor"]["id"], "scope_type": "workspace", "scope_id": "dev", "note": "why \u202e\u200bthis\x07 "})
    note_id = r.json().get("id")
    check("assignment: a note drops bidirectional overrides, zero-width and control characters", r.status_code == 201 and r.json()["note"] == "why this", r.text[:200])
    r = O.call("PATCH", f"/api/rbac/assignments/{note_id}", json={"note": "\u2066a\u202eb\u2069"})
    check("assignment: ... and when the note is edited", r.status_code == 200 and r.json()["note"] == "ab", r.text[:200])
    O.call("DELETE", f"/api/rbac/assignments/{note_id}")
    # reviews and csv
    rv = O.call("GET", "/api/rbac/reviews").json()
    check("review: the report lists who has what with last use and flags", rv["count"] > 12 and all("last_used" in x and "flags" in x for x in rv["items"]))
    check("review: expired assignments and never-used people are flagged", any("expired" in x["flags"] for x in rv["items"]) or base_url is not None)
    csv = O.call("GET", "/api/rbac/reviews.csv")
    check("review: CSV export", csv.status_code == 200 and csv.text.splitlines()[0].startswith("username,kind,active,role") and "alice@example.com" in csv.text)
    O.call("POST", "/api/settings/users", json={"username": "=1+1@example.com", "display_name": "formula"})
    csv = O.call("GET", "/api/rbac/reviews.csv")
    check("review: CSV export neutralises names a spreadsheet would run as formulas", "\n'=1+1@example.com," in csv.text and "\n=1+1@example.com" not in csv.text, csv.text[-200:])
    # group owners
    g_plain = O.call("POST", "/api/settings/groups", json={"name": "Plain", "description": "", "members": [], "roles": []}).json()["id"]
    O.call("PUT", f"/api/rbac/groups/{g_plain}/owners", json={"owners": [ids["carol"]]})
    O.call("PUT", f"/api/rbac/groups/{g_eng}/owners", json={"owners": [ids["carol"]]})
    r = req(carol, "POST", f"/api/rbac/groups/{g_plain}/members", json={"add": [ids["ivan"]]})
    check("groups: a group owner may add a member to their group", r.status_code == 200, r.text[:160])
    r = req(carol, "POST", f"/api/rbac/groups/{g_data}/members", json={"add": [ids["ivan"]]})
    check("groups: ... but not to a group they do not own", r.status_code == 403)
    r = req(carol, "POST", f"/api/rbac/groups/{g_eng}/members", json={"add": [ids["ivan"]]})
    check("groups: an owner cannot hand out, through membership, permissions the group inherits and they lack", r.status_code == 403)
    r = req(carol, "POST", "/api/rbac/assignments", json={"principal_id": ids["ivan"], "role_id": roles["Viewer"]["id"], "scope_type": "account"})
    check("groups: owning a group does not allow handing out roles", r.status_code == 403)
    # config as code
    cfg = O.call("GET", "/api/rbac/config").json()
    check("config: export lists custom roles and assignments by name", any(x["name"] == "NoCode" for x in cfg["roles"]) and cfg["assignments"])
    plan = O.call("POST", "/api/rbac/config/import", json={"config": cfg, "dry_run": True}).json()
    check("config: re-importing an export is a no-op", not plan["roles_created"] and not plan["assignments_created"], str(plan)[:200])
    cfg2 = {"version": 1, "roles": [{"name": "Imported", "description": "", "permissions": ["catalog.read"]}, {"name": "Viewer", "description": "", "permissions": ["code.execute"]}],
            "assignments": [{"principal": "ivan@example.com", "principal_kind": "user", "role": "Imported", "scope": "workspace:dev", "effect": "allow"}]}
    plan = O.call("POST", "/api/rbac/config/import", json={"config": cfg2, "dry_run": False}).json()
    check("config: import creates roles and assignments, never edits a protected role", "Imported" in plan["roles_created"] and any(s["role"] == "Viewer" for s in plan["skipped"])
          and explain(ids["ivan"], "catalog.read", "dev"))
    check("config: the protected Viewer role is unchanged", "code.execute" not in {r["name"]: r for r in O.call("GET", "/api/rbac/roles").json()}["Viewer"]["permissions"])
    role_count = len(O.call("GET", "/api/rbac/roles").json())
    for label, bad_roles, want in (("a case variant of a protected role", [{"name": "viewer", "description": "", "permissions": ["catalog.read"]}], 409),
                                   ("a case variant of a custom role", [{"name": "IMPORTED", "description": "", "permissions": ["catalog.read"]}], 409),
                                   ("two new roles that differ only by case", [{"name": "Rbac2Twin", "description": "", "permissions": ["catalog.read"]}, {"name": "rbac2twin", "description": "", "permissions": ["catalog.read"]}], 409),
                                   ("a new role with no permissions", [{"name": "Rbac2Empty", "description": "", "permissions": []}], 400),
                                   ("a role with an invisible character in its name", [{"name": "Rbac2\u200bX", "description": "", "permissions": ["catalog.read"]}], 400),
                                   ("roles that are not objects", ["Rbac2Text"], 400)):
        statuses = [O.call("POST", "/api/rbac/config/import", json={"config": {"version": 1, "roles": [{"name": "Rbac2First", "description": "", "permissions": ["catalog.read"]}, *bad_roles]}, "dry_run": dry}).status_code
                    for dry in (True, False)]
        check(f"config: {label} is refused by the dry run and by the apply alike, before anything is created", statuses == [want, want], str(statuses))
    check("config: ... and the refused apply created nothing", len(O.call("GET", "/api/rbac/roles").json()) == role_count and "Rbac2First" not in {r["name"] for r in O.call("GET", "/api/rbac/roles").json()})
    r = O.call("PUT", "/api/rbac/settings", json={"max_assignment_days": True})
    check("settings: true is not accepted as one day", r.status_code == 422, f"{r.status_code} {r.text[:120]}")
    r = O.call("PUT", "/api/rbac/settings", json={"require_admin_approval": 1})
    check("settings: 1 is not accepted as true", r.status_code == 422, f"{r.status_code} {r.text[:120]}")
    check("settings: neither refused call changed anything", O.call("GET", "/api/rbac/settings").json() == {"require_admin_approval": False, "max_assignment_days": 0})

    # ------------------------------------------------------------------------------------------ workspace administrators against the account (final review findings 1 to 4 and 7)
    # People: wadmin and wadmin2 administer dev only, padmin and padmin2 administer prod only, acct is an account admin (also Admin in dev), acct2 and acct3 are account
    # admins, victim is an ordinary person. g_admins holds Account Admin at account scope; g_dev_team and g_prod_team hold Editor in one workspace each.
    esc_ids = {n: make_user(n) for n in ("wadmin", "wadmin2", "padmin", "padmin2", "victim", "acct2", "acct3", "doomed")}
    for who_, role_, scope_, ws_ in (("wadmin", "Admin", "workspace", "dev"), ("wadmin2", "Admin", "workspace", "dev"), ("padmin", "Admin", "workspace", "prod"),
                                     ("padmin2", "Admin", "workspace", "prod"), ("victim", "Viewer", "account", None), ("acct2", "Account Admin", "account", None),
                                     ("acct2", "Admin", "workspace", "dev"), ("acct3", "Account Admin", "account", None)):
        assign(esc_ids[who_], role_, scope_, ws_)
    wadmin, wadmin2, padmin, victim, acct2 = (login(f"{n}@example.com") for n in ("wadmin", "wadmin2", "padmin", "victim", "acct2"))
    owner_id, aa_role, admin_role, editor_role = O.id, roles["Account Admin"]["id"], roles["Admin"]["id"], roles["Editor"]["id"]
    g_admins = O.call("POST", "/api/settings/groups", json={"name": "EscAdmins", "description": "", "members": [esc_ids["acct3"]], "roles": [aa_role]}).json()["id"]
    g_dev_team = O.call("POST", "/api/settings/groups", json={"name": "EscDevTeam", "description": "", "members": [], "roles": []}).json()["id"]
    g_prod_team = O.call("POST", "/api/settings/groups", json={"name": "EscProdTeam", "description": "", "members": [], "roles": []}).json()["id"]
    assign(g_dev_team, "Editor", "workspace", "dev")
    assign(g_prod_team, "Editor", "workspace", "prod")
    fresh = iter(f"Escalation-Check-Passw0rd!x{i}" for i in range(1000))

    def reset(who: Person, target: str, ws: str = "dev") -> int:
        return req(who, "POST", f"/api/auth/users/{target}/password", ws, json={"password": next(fresh)}).status_code

    def mfa_reset(who: Person, target: str, ws: str = "dev") -> int:
        return req(who, "POST", f"/api/auth/users/{target}/mfa/reset", ws).status_code

    def sign_in_row(pid: str) -> dict:
        return next(u for u in O.call("GET", "/api/auth/users").json() if u["id"] == pid)

    if base_url is None:
        from app.env import control_api

        def acall(person: Person, method: str, path: str, **kw):
            c = TestClient(control_api.api)  # the account console is served by the control plane; the session is the person's own
            c.cookies.update(person.client.cookies)
            return c.request(method, path, headers={**ORIGIN, **kw.pop("headers", {})}, **kw)
    else:
        def acall(person: Person, method: str, path: str, **kw):
            return person.call(method, path, **kw)

    # 1. credentials of the owner and the account admins
    check("escalation 1: a workspace admin cannot reset the owner's password", reset(wadmin, owner_id) == 403)
    check("escalation 1: ... nor the owner's second factor", mfa_reset(wadmin, owner_id) == 403)
    check("escalation 1: ... nor hand out a reset link for the owner", req(wadmin, "POST", f"/api/auth/users/{owner_id}/reset-link", "dev", json={}).status_code == 403)
    check("escalation 1: ... nor require the owner to change the password", req(wadmin, "POST", f"/api/auth/users/{owner_id}/password-change-required", "dev", json={"required": True}).status_code == 403)
    check("escalation 1: ... nor reset an account admin", reset(wadmin, acct.id) == 403 and mfa_reset(wadmin, acct.id) == 403)
    check("escalation 1: ... nor an administrator of another workspace", reset(wadmin, padmin.id) == 403 and mfa_reset(wadmin, padmin.id) == 403)
    check("escalation 1: the route follows the workspace the caller names: no admin there, no reset", reset(wadmin, victim.id, "prod") == 403)
    trusted = None
    if base_url is None:
        from app.auth import store as auth_store_

        trusted = auth_store_.add_trusted_device(esc_ids["victim"], "device-secret", "laptop", "10.0.0.1", 3600)
    check("escalation 1: a workspace admin may reset an ordinary person", reset(wadmin, victim.id) == 200)
    check("escalation 1: ... who must then choose a new password", sign_in_row(victim.id)["password_change_required"])
    check("escalation 1: ... and is signed out everywhere", req(victim, "GET", "/api/settings/whoami").status_code == 401)
    if trusted:
        check("escalation 1: ... trusted devices included", not auth_store_.list_trusted_devices(esc_ids["victim"]))
    check("escalation 1: a workspace admin may reset a fellow administrator of the same workspace", reset(wadmin, wadmin2.id) == 200)
    check("escalation 1: nobody resets their own password or second factor this way", reset(wadmin, wadmin.id) == 409 and mfa_reset(wadmin, wadmin.id) == 409)
    check("escalation 1: an account admin cannot reset the owner", reset(acct, owner_id) == 403 and mfa_reset(acct, owner_id) == 403)
    check("escalation 1: ... nor another account admin", reset(acct, acct2.id) == 403 and mfa_reset(acct, acct2.id) == 403)
    check("escalation 1: ... but may reset a workspace administrator", reset(acct, esc_ids["padmin2"]) == 200)
    check("escalation 1: the owner may reset an account admin", reset(O, esc_ids["acct3"]) == 200 and mfa_reset(O, esc_ids["acct3"]) == 200)
    check("escalation 1: console: an account admin cannot reset the owner's password or second factor",
          acall(acct, "POST", f"/api/account/users/{owner_id}/password", json={"password": next(fresh)}).status_code == 403
          and acall(acct, "POST", f"/api/account/users/{owner_id}/mfa/reset").status_code == 403)
    check("escalation 1: console: ... nor another account admin's", acall(acct, "POST", f"/api/account/users/{acct2.id}/password", json={"password": next(fresh)}).status_code == 403
          and acall(acct, "POST", f"/api/account/users/{acct2.id}/mfa/reset").status_code == 403)
    r = acall(acct, "POST", f"/api/account/users/{esc_ids['padmin']}/password", json={"password": next(fresh)})
    check("escalation 1: console: ... a reset of a workspace administrator forces a new password", r.status_code == 200 and sign_in_row(esc_ids["padmin"])["password_change_required"], r.text[:160])
    check("escalation 1: console: the owner may reset another account admin", acall(O, "POST", f"/api/account/users/{esc_ids['acct3']}/password", json={"password": next(fresh)}).status_code == 200)
    selfadm = make_user("selfadm")
    assign(selfadm, "Admin")
    assign(selfadm, "Account Admin")
    sa = login("selfadm@example.com")
    if base_url is None:
        from app.auth import rbac as resolver

        held_recheck = resolver._RECHECK
        resolver._RECHECK = 3600.0  # without the snapshot dropped by the write, the guard below would read the roles from before it
    try:
        r = acall(sa, "PATCH", f"/api/account/users/{sa.id}", json={"roles": []})
        check("console: an account admin cannot take the admin role away from themselves, however fast the check runs", r.status_code == 409 and explain(sa.id, "admin.manage", "dev"), r.text[:160])
    finally:
        if base_url is None:
            resolver._RECHECK = held_recheck
    inheritor = make_user("inheritor")
    g_inherit = O.call("POST", "/api/settings/groups", json={"name": "InheritGroup", "description": "", "members": [inheritor], "roles": []}).json()["id"]
    assign(g_inherit, "Editor")
    assign(inheritor, "Viewer", "workspace", "dev")
    r = acall(O, "PATCH", f"/api/account/users/{inheritor}", json={"groups": ["no-such-group"]})
    held_roles = O.call("GET", "/api/rbac/assignments", params={"principal_id": inheritor}).json()
    check("console: a refused update puts back only the roles set by hand, never the ones inherited from a group or held in one workspace",
          r.status_code == 404 and [(a["role_name"], a["scope_type"]) for a in held_roles] == [("Viewer", "workspace")], str(held_roles)[:200])

    # 2. invitations
    def invite(who: Person, email: str, ws: str = "dev", **body):
        return req(who, "POST", "/api/auth/invites", ws, json={"emails": [email], **body})

    check("escalation 2: a workspace admin cannot invite someone as an account admin", invite(wadmin, "inv1@example.com", role_ids=[aa_role]).status_code == 403)
    check("escalation 2: ... nor with the Admin role at account scope", invite(wadmin, "inv2@example.com", role_ids=[admin_role]).status_code == 403)
    check("escalation 2: ... nor into a group that holds account admin", invite(wadmin, "inv3@example.com", group_ids=[g_admins]).status_code == 403)
    check("escalation 2: ... nor pre-assign workspaces", invite(wadmin, "inv4@example.com", workspaces=["dev"]).status_code == 403)
    check("escalation 2: ... nor use the bulk route", req(wadmin, "POST", "/api/auth/invites/bulk", "dev", json={"csv": "inv8@example.com", "role_ids": [aa_role]}).status_code == 403)
    r = invite(wadmin, "inv5@example.com")
    check("escalation 2: a plain invitation without roles is still fine", r.status_code == 200 and r.json()["items"][0]["ok"], r.text[:160])
    r = invite(acct, "inv6@example.com", role_ids=[editor_role])
    check("escalation 2: an account admin may invite with a role", r.status_code == 200 and r.json()["items"][0]["ok"], r.text[:160])
    check("escalation 2: ... but only the owner hands out the Owner role", invite(acct, "inv7@example.com", role_ids=[roles["Owner"]["id"]]).status_code == 403)
    PW_INVITE = "Invite-Accept-Passw0rd!x7"
    anon = new_client()
    ok = invite(acct, "welcome@example.com", role_ids=[editor_role]).json()["items"][0]
    r = anon.post(f"/api/auth/invites/{ok['link'].rsplit('/', 1)[1]}/accept", headers=visitor(), json={"password": PW_INVITE})
    welcome = next((u for u in O.call("GET", "/api/settings/users", params={"q": "welcome@"}).json()), None)
    check("escalation 2: an invitation from an account admin who is still one is accepted with its role", r.status_code == 200 and welcome and "Editor" in [x["name"] for x in welcome["roles"]], r.text[:160])
    late = invite(acct2, "late@example.com", role_ids=[editor_role]).json()["items"][0]
    aa_assignment = next(a for a in O.call("GET", "/api/rbac/assignments", params={"principal_id": esc_ids["acct2"]}).json() if a["role_name"] == "Account Admin")
    O.call("DELETE", f"/api/rbac/assignments/{aa_assignment['id']}")
    r = new_client().post(f"/api/auth/invites/{late['link'].rsplit('/', 1)[1]}/accept", headers=visitor(), json={"password": PW_INVITE})
    check("escalation 2: an invitation is refused when its creator can no longer hand the role out", r.status_code == 404, r.text[:160])
    check("escalation 2: ... no account is made and the invitation is revoked",
          not O.call("GET", "/api/settings/users", params={"q": "late@"}).json() and next(i for i in O.call("GET", "/api/auth/invites").json()["items"] if i["email"] == "late@example.com")["status"] == "revoked")
    if base_url is None:
        from app.auth import invites as invites_mod

        stale = invites_mod.new_token()
        auth_store_.create_invite({"id": "stale1", "token_hash": stale[1], "email": "stale@example.com", "role_ids": [aa_role], "group_ids": [], "workspaces": [], "note": "",
                                   "created_by": esc_ids["wadmin"], "created_by_name": "wadmin", "created_at": int(time.time()), "expires_at": int(time.time()) + 3600})
        r = new_client().post(f"/api/auth/invites/{stale[0]}/accept", headers=visitor(), json={"password": PW_INVITE})
        check("escalation 2: an invitation a workspace admin issued before the fix cannot make an account admin when accepted", r.status_code == 404
              and not O.call("GET", "/api/settings/users", params={"q": "stale@"}).json(), r.text[:160])

    # 3. account-scope roles and groups through the forms and the group routes
    check("escalation 3: a workspace admin cannot give themselves the Admin role at account scope", req(wadmin, "PATCH", f"/api/settings/users/{wadmin.id}", "dev", json={"roles": [admin_role]}).status_code == 403)
    check("escalation 3: ... nor Account Admin", req(wadmin, "PATCH", f"/api/settings/users/{wadmin.id}", "dev", json={"roles": [aa_role]}).status_code == 403)
    check("escalation 3: ... nor an account-wide Editor role for somebody else", req(wadmin, "PATCH", f"/api/settings/users/{victim.id}", "dev", json={"roles": [editor_role]}).status_code == 403)
    check("escalation 3: ... nor create a user or service principal with an account-wide role",
          req(wadmin, "POST", "/api/settings/users", "dev", json={"username": "newbie@example.com", "roles": [admin_role]}).status_code == 403
          and req(wadmin, "POST", "/api/settings/service-principals", "dev", json={"username": "esc-sp", "roles": [admin_role]}).status_code == 403)
    check("escalation 3: ... nor put people into a group that holds account admin through the user forms",
          req(wadmin, "PATCH", f"/api/settings/users/{wadmin.id}", "dev", json={"groups": [g_admins]}).status_code == 403
          and req(wadmin, "POST", "/api/settings/users", "dev", json={"username": "newbie2@example.com", "groups": [g_admins]}).status_code == 403)
    check("escalation 3: ... nor through the group routes (add, replace, owners, nesting, remove, delete)",
          req(wadmin, "POST", f"/api/rbac/groups/{g_admins}/members", "dev", json={"add": [wadmin.id]}).status_code == 403
          and req(wadmin, "PATCH", f"/api/settings/groups/{g_admins}", "dev", json={"members": [wadmin.id]}).status_code == 403
          and req(wadmin, "PUT", f"/api/rbac/groups/{g_admins}/owners", "dev", json={"owners": [wadmin.id]}).status_code == 403
          and req(wadmin, "PUT", f"/api/rbac/groups/{g_admins}/children", "dev", json={"children": [g_dev_team]}).status_code == 403
          and req(wadmin, "POST", f"/api/rbac/groups/{g_admins}/members", "dev", json={"remove": [esc_ids["acct3"]]}).status_code == 403
          and req(wadmin, "DELETE", f"/api/settings/groups/{g_admins}", "dev").status_code == 403)
    check("escalation 3: ... nor give a group an account-wide role", req(wadmin, "PATCH", f"/api/settings/groups/{g_dev_team}", "dev", json={"roles": [admin_role]}).status_code == 403)
    check("escalation 3: the group stayed what it was", [x["id"] for x in O.call("GET", f"/api/settings/groups/{g_admins}").json()["members"]] == [esc_ids["acct3"]])
    check("escalation 3: a workspace admin may still edit a person's display name", req(wadmin, "PATCH", f"/api/settings/users/{victim.id}", "dev", json={"display_name": "Vic"}).status_code == 200)
    check("escalation 3: ... add people to a group that holds roles in their own workspace", req(wadmin, "POST", f"/api/rbac/groups/{g_dev_team}/members", "dev", json={"add": [victim.id]}).status_code == 200)
    check("escalation 3: ... but not to one that holds roles in another workspace", req(wadmin, "POST", f"/api/rbac/groups/{g_prod_team}/members", "dev", json={"add": [victim.id]}).status_code == 403)
    r = req(wadmin, "POST", "/api/settings/groups", "dev", json={"name": "EscPlain", "description": "", "members": [], "roles": []})
    check("escalation 3: ... and manage a group that holds no role", r.status_code == 201 and req(wadmin, "POST", f"/api/rbac/groups/{r.json()['id']}/members", "dev", json={"add": [victim.id]}).status_code == 200)
    check("escalation 3: an account admin may add to the account admin group", req(acct, "POST", f"/api/rbac/groups/{g_admins}/members", "dev", json={"add": [esc_ids["doomed"]]}).status_code == 200)
    O.call("POST", f"/api/rbac/groups/{g_admins}/members", json={"remove": [esc_ids["doomed"]]})

    # 4. deleting and deactivating the owner and account admins
    check("escalation 4: a workspace admin cannot delete or deactivate the owner",
          req(wadmin, "DELETE", f"/api/settings/users/{owner_id}", "dev").status_code == 409 and req(wadmin, "PATCH", f"/api/settings/users/{owner_id}", "dev", json={"active": False}).status_code == 409)
    check("escalation 4: ... nor an account admin", req(wadmin, "DELETE", f"/api/settings/users/{esc_ids['acct3']}", "dev").status_code == 403
          and req(wadmin, "PATCH", f"/api/settings/users/{esc_ids['acct3']}", "dev", json={"active": False}).status_code == 403)
    check("escalation 4: ... nor an administrator of another workspace", req(wadmin, "DELETE", f"/api/settings/users/{padmin.id}", "dev").status_code == 403)
    check("escalation 4: ... nor themselves", req(wadmin, "DELETE", f"/api/settings/users/{wadmin.id}", "dev").status_code == 409)
    check("escalation 4: ... nor rename the owner or an account admin", req(wadmin, "PATCH", f"/api/settings/users/{owner_id}", "dev", json={"display_name": "Not the owner"}).status_code == 403
          and req(wadmin, "PATCH", f"/api/settings/users/{esc_ids['acct3']}", "dev", json={"display_name": "Not an admin"}).status_code == 403)
    check("escalation 4: ... but an ordinary person yes", req(wadmin, "DELETE", f"/api/settings/users/{esc_ids['doomed']}", "dev").status_code == 200)
    check("escalation 4: the owner and the account admins are still active", all(sign_in_row(i)["active"] for i in (owner_id, esc_ids["acct3"])))

    # the same class: other writes of account-wide state with a workspace permission
    shared = O.call("POST", "/api/rbac/roles", json={"name": "EscShared", "description": "", "permissions": ["catalog.read"]}).json()["id"]
    assign(esc_ids["victim"], "EscShared")
    check("class: a workspace admin cannot change the permissions of a role that is assigned account-wide", req(wadmin, "PATCH", f"/api/rbac/roles/{shared}", "dev", json={"permissions": ["catalog.read", "sql.execute"]}).status_code == 403)
    check("class: ... nor delete it", req(wadmin, "DELETE", f"/api/rbac/roles/{shared}", "dev").status_code == 403)
    local = req(wadmin, "POST", "/api/rbac/roles", "dev", json={"name": "EscLocal", "description": "", "permissions": ["catalog.read"]})
    check("class: ... but may edit a role nobody holds", local.status_code == 201 and req(wadmin, "PATCH", f"/api/rbac/roles/{local.json()['id']}", "dev", json={"permissions": ["catalog.read", "sql.execute"]}).status_code == 200)
    check("class: a workspace admin cannot change the access settings", req(wadmin, "PUT", "/api/rbac/settings", "dev", json={"require_admin_approval": True}).status_code == 403)
    check("class: an account admin can", req(acct, "PUT", "/api/rbac/settings", "dev", json={"max_assignment_days": 0}).status_code == 200)
    check("class: a workspace admin cannot change the token policy", req(wadmin, "PUT", "/api/settings/token-policy", "dev", json={"allow_admin_scopes": True}).status_code == 403)
    assign(make_user("wadmin3"), "Admin", "workspace", "dev")
    wadmin3 = login("wadmin3@example.com")  # a fresh person: the sign-in rate class counts per person
    sso_refusals = [req(wadmin3, "PUT", "/api/auth/sso", "dev", json={"enabled": False, "default_role": "Admin"}), req(wadmin3, "POST", "/api/auth/saml/connections", "dev", json={"name": "Mine"}),
                    req(wadmin3, "POST", "/api/auth/saml/sp/rotate", "dev")]
    check("class: ... nor single sign-on or SAML", all(r.status_code == 403 for r in sso_refusals), str([(r.status_code, r.text[:80]) for r in sso_refusals]))
    r = req(wadmin3, "GET", "/api/auth/sso", "dev")
    check("class: ... but may read the sign-in configuration", r.status_code == 200, f"{r.status_code} {r.text[:120]}")
    check("class: the owner can change single sign-on", req(O, "PUT", "/api/auth/sso", "dev", json={"enabled": False}).status_code == 200)
    owner_token = O.call("POST", "/api/settings/tokens", json={"comment": "owner ci", "lifetime_days": 1, "scopes": ["catalog.read"]}).json()
    check("class: a workspace admin cannot issue, rotate or revoke the owner's tokens",
          req(wadmin, "POST", "/api/settings/tokens", "dev", json={"principal_id": owner_id, "lifetime_days": 1, "scopes": ["catalog.read"]}).status_code == 403
          and req(wadmin, "POST", f"/api/settings/tokens/{owner_token['id']}/rotate", "dev", json={}).status_code == 403
          and req(wadmin, "DELETE", f"/api/settings/tokens/{owner_token['id']}", "dev").status_code == 403)
    check("class: ... but may issue one for an ordinary person", req(wadmin, "POST", "/api/settings/tokens", "dev", json={"principal_id": victim.id, "lifetime_days": 1, "scopes": ["catalog.read"]}).status_code == 201)
    denials = O.call("GET", "/api/settings/audit", params={"action": "permission.denied"}).json()
    check("audit: refused account-level changes are audited as denials", denials["total"] >= 8, str(denials["total"]))

    # 7. account standing never comes through a scope-limited token
    check("escalation 7: the token policy can be opened for administrator scopes by an account admin", req(O, "PUT", "/api/settings/token-policy", "dev", json={"allow_admin_scopes": True}).status_code == 200)
    scoped = O.call("POST", "/api/settings/tokens", json={"comment": "scoped admin", "lifetime_days": 1, "scopes": ["admin.read", "admin.manage"], "allow_admin_scopes": True})
    full = O.call("POST", "/api/settings/tokens", json={"comment": "everything", "lifetime_days": 1, "all_permissions": True, "allow_admin_scopes": True})
    check("escalation 7: an owner can mint a scoped administrator token and an all-permissions token", scoped.status_code == 201 and full.status_code == 201, scoped.text[:120] + full.text[:120])
    th, fh = ({"Authorization": f"Bearer {t.json()['token']}", **ORIGIN} for t in (scoped, full))
    tc = new_client()
    cc = TestClient(control_api.api) if base_url is None else tc  # the account console is served by the control plane
    r = cc.get("/api/account/users", headers=th)
    check("escalation 7: a scope-limited admin token cannot read the account console", r.status_code == 403 and r.json().get("code") == "token_scope", r.text[:160])
    r = cc.post("/api/account/users", headers=th, json={"username": "tokmade@example.com", "password": PW_INVITE})
    check("escalation 7: ... nor create an account through it", r.status_code == 403 and r.json().get("code") == "token_scope", r.text[:160])
    check("escalation 7: ... nor reset a password there", cc.post(f"/api/account/users/{victim.id}/password", headers=th, json={"password": next(fresh)}).status_code == 403)
    check("escalation 7: ... nor change account-wide roles through the settings forms", tc.patch(f"/api/settings/users/{victim.id}", headers=th, json={"roles": [editor_role]}).status_code == 403)
    check("escalation 7: ... nor add people to an account admin group", tc.post(f"/api/rbac/groups/{g_admins}/members", headers=th, json={"add": [victim.id]}).status_code == 403)
    check("escalation 7: ... and the owner's session still can", req(O, "PATCH", f"/api/settings/users/{victim.id}", "dev", json={"roles": [editor_role]}).status_code == 200)
    check("escalation 7: an all-permissions token acts as its owner, account console included (its documented meaning)", cc.get("/api/account/users", headers=fh).status_code == 200)
    if base_url is None:
        from app.auth import rbac, rbac_admin
        from app.auth import scopes as token_scopes_

        owner_p = store.get_principal(O.id)
        with token_scopes_.granted(token_scopes_.make_grant("t1", O.id, ["admin.manage"])):
            check("escalation 7: account permissions and account-scope management are empty under a scope-limited token",
                  not rbac.account_permissions(O.id) and not rbac.is_account_admin(O.id) and not rbac_admin.can_manage(owner_p, "account", None))
        with token_scopes_.granted(token_scopes_.make_grant("t2", O.id, ["*"])):
            check("escalation 7: ... and kept under an all-permissions token", rbac.is_account_admin(O.id) and rbac_admin.can_manage(owner_p, "account", None))
    # ----------------------------------------------------------------------------------------------------------------------- directory minimisation
    # Anyone signed in used to be able to list every user with email, roles and groups. The full lists now need identity.read, identity.manage or admin.manage; the
    # picker (/api/directory/principals) finds people by name for sharing dialogs and tells nothing else.
    idr = next((p for p in reg["permissions"] if p["key"] == "identity.read"), None)
    check("directory: identity.read is registered in the identity area, risk medium, with a plain description", bool(idr) and idr["area"] == "identity" and idr["risk"] == "medium" and bool(idr["description"]) and "\u2014" not in idr["description"])
    check("directory: Owner, Admin, Security Admin and Auditor hold identity.read; Editor, Viewer and Analyst do not",
          all("identity.read" in roles[n]["permissions"] for n in ("Owner", "Admin", "Security Admin", "Auditor")) and not any("identity.read" in roles[n]["permissions"] for n in ("Editor", "Viewer", "Analyst", "Data Engineer", "ML Engineer")))
    if base_url is None:
        from app.auth import scopes as scope_registry

        check("directory: the admin.read and admin.manage token scopes grant identity.read", all("identity.read" in scope_registry.BY_ID[s].grants for s in ("admin.read", "admin.manage")))
    O.call("POST", "/api/rbac/roles", json={"name": "DirectoryReader", "description": "", "permissions": ["identity.read", "catalog.read"]})
    reader_grant = assign(bob.id, "DirectoryReader")  # bob now holds identity.read without any right to manage identity
    carol_group = O.call("POST", "/api/settings/groups", json={"name": "OwnedByCarol", "description": "", "members": [], "roles": []}).json()["id"]
    O.call("PUT", f"/api/rbac/groups/{carol_group}/owners", json={"owners": [carol.id]})
    full = ["/api/settings/users", "/api/settings/service-principals", "/api/settings/groups", f"/api/settings/users/{ids['bob']}", f"/api/settings/service-principals/{sp}",
            f"/api/settings/groups/{g_data}", f"/api/rbac/roles/{roles['Viewer']['id']}/versions"]
    for who, label in ((carol, "a Viewer"), (alice, "an Analyst"), (heidi, "an Editor")):
        codes = [req(who, "GET", p).status_code for p in full]
        check(f"directory: {label} gets 403 from every full directory endpoint", codes == [403] * len(full), str(codes))
    for who, label in ((O, "the owner"), (wadmin, "an Admin"), (sec, "a Security Admin"), (auditor, "an Auditor"), (bob, "a holder of identity.read alone")):
        codes = [req(who, "GET", p).status_code for p in full]
        users = req(who, "GET", "/api/settings/users").json()
        check(f"directory: {label} still sees the full directory", codes == [200] * len(full) and all({"id", "username", "roles", "groups", "active"} <= set(u) for u in users), str(codes))
    check("directory: identity.read shows a person's details but not what they may do; managers see both",
          "permissions" not in req(bob, "GET", f"/api/settings/users/{ids['dave']}").json() and "permissions" in req(sec, "GET", f"/api/settings/users/{ids['dave']}").json())
    check("directory: identity.read alone changes nothing", [req(bob, m, p, json=b).status_code for m, p, b in (("POST", "/api/settings/users", {"username": "x@example.com"}), ("POST", "/api/settings/groups", {"name": "nope"}),
                                                                                                                  ("PATCH", f"/api/settings/users/{ids['dave']}", {"active": False}))] == [403, 403, 403])
    check("directory: everyone still reads their own profile", all(req(w, "GET", f"/api/settings/users/{w.id}").status_code == 200 and req(w, "GET", "/api/settings/whoami").status_code == 200 for w in (carol, alice, heidi)))
    check("directory: ... and the role list the role pickers need", all(req(w, "GET", "/api/rbac/roles").status_code == 200 for w in (carol, alice)))
    tree = req(carol, "GET", "/api/rbac/groups/tree").json()
    check("directory: the group tree shows a Viewer only the groups they own", "OwnedByCarol" in {n["name"] for n in tree["roots"]} and "Data" not in {n["name"] for n in tree["roots"]} and set(tree["owned"]) >= {carol_group}, str(tree)[:200])
    check("directory: ... and a group they own opens, another one does not", req(carol, "GET", f"/api/settings/groups/{carol_group}").status_code == 200 and req(carol, "GET", f"/api/settings/groups/{g_data}").status_code == 403)
    check("directory: an Analyst owning nothing sees an empty tree, an identity reader the whole forest", req(alice, "GET", "/api/rbac/groups/tree").json()["roots"] == [] and len(req(bob, "GET", "/api/rbac/groups/tree").json()["roots"]) >= 2)
    O.call("DELETE", f"/api/rbac/assignments/{reader_grant['id']}")

    def denials(who: Person) -> int:
        return O.call("GET", "/api/settings/audit", params={"action": "permission.denied", "actor": who.name, "limit": 500}).json()["total"]

    before = denials(carol)
    req(carol, "GET", "/api/settings/users")
    after_one = denials(carol)
    req(carol, "GET", f"/api/settings/groups/{g_data}")
    check("directory: a refused read of the directory writes one audit row per call", after_one == before + 1 and denials(carol) == after_one + 1, f"{before} {after_one}")

    picker = "/api/directory/principals"
    user_keys, group_keys = {"kind", "id", "name", "username"}, {"kind", "id", "name"}
    for who, label in ((carol, "a Viewer"), (alice, "an Analyst"), (heidi, "an Editor")):
        r = req(who, "GET", picker, params={"q": "ali"})
        found = r.json() if r.status_code == 200 else []
        check(f"directory picker: {label} finds a person by a part of the name, with exactly id, name and username",
              r.status_code == 200 and [u["id"] for u in found] == [ids["alice"]] and {frozenset(u) for u in found} == {frozenset(user_keys)}, r.text[:200])
    r = req(carol, "GET", picker, params={"q": "Data", "kinds": "group"})
    check("directory picker: a group comes back with id and name only (no members, roles or owners)", r.status_code == 200 and [g["id"] for g in r.json()] == [g_data] and {frozenset(g) for g in r.json()} == {frozenset(group_keys)}, r.text[:200])
    r = req(carol, "GET", picker, params={"q": "e", "kinds": "user,group"})
    check("directory picker: one letter is refused with a plain message and no dump", r.status_code == 422 and "at least 2" in r.json()["detail"], r.text[:200])
    check("directory picker: an empty query, blanks and a single wildcard character list nobody", [req(carol, "GET", picker, params={"q": q}).status_code for q in ("", " ", " a ", "%", "_")] == [422] * 5
          and [req(carol, "GET", picker, params={"q": q}).json() for q in ("%%", "__", "a%b", "\\\\")] == [[], [], [], []])
    check("directory picker: no query and no ids is refused, and so are both together", req(carol, "GET", picker).status_code == 422 and req(carol, "GET", picker, params={"q": "alice", "ids": ids["alice"]}).status_code == 422)
    check("directory picker: the search ignores case", [u["id"] for u in req(carol, "GET", picker, params={"q": "ALICE@EXAMPLE"}).json()] == [ids["alice"]])
    pick_ids = [make_user(f"pickcap{i:02d}") for i in range(25)]
    default_page, wide_page = req(carol, "GET", picker, params={"q": "pickcap"}).json(), req(carol, "GET", picker, params={"q": "pickcap", "limit": 20}).json()
    check("directory picker: results are capped at 10 by default and 20 at most, and a larger limit is refused",
          len(default_page) == 10 and len(wide_page) == 20 and all(req(carol, "GET", picker, params={"q": "pickcap", "limit": n}).status_code == 422 for n in (21, 0, -1)), f"{len(default_page)} {len(wide_page)}")
    check("directory picker: asking twice answers the same", req(carol, "GET", picker, params={"q": "pickcap"}).json() == default_page)
    check("directory picker: a deactivated person is not found", O.call("PATCH", f"/api/settings/users/{pick_ids[0]}", json={"active": False}).status_code == 200
          and req(carol, "GET", picker, params={"q": "pickcap00"}).json() == [])
    check("directory picker: service principals are found only when asked for", req(carol, "GET", picker, params={"q": "ci-bot"}).json() == []
          and [u["id"] for u in req(carol, "GET", picker, params={"q": "ci-bot", "kinds": "service_principal"}).json()] == [sp])
    check("directory picker: an unknown kind is refused", req(carol, "GET", picker, params={"q": "alice", "kinds": "role"}).status_code == 422 and req(carol, "GET", picker, params={"q": "alice", "kinds": ""}).status_code == 422)
    asked = req(carol, "GET", picker, params={"ids": f"{ids['alice']},{ids['bob']},{g_data},no-such-id,{pick_ids[0]}"})
    check("directory picker: ids resolve to names, unknown and inactive ids are simply left out",
          asked.status_code == 200 and {x["id"] for x in asked.json()} == {ids["alice"], ids["bob"], g_data}
          and {frozenset(x) for x in asked.json()} == {frozenset(user_keys), frozenset(group_keys)}, asked.text[:200])
    check("directory picker: ids of the wrong kind are left out", [x["id"] for x in req(carol, "GET", picker, params={"ids": f"{ids['alice']},{g_data}", "kinds": "group"}).json()] == [g_data])
    check("directory picker: 50 ids are accepted and 51 are refused",
          req(carol, "GET", picker, params={"ids": ",".join([ids["alice"]] + [f"x{i}" for i in range(49)])}).status_code == 200
          and req(carol, "GET", picker, params={"ids": ",".join([ids["alice"]] + [f"x{i}" for i in range(50)])}).status_code == 422)
    check("directory picker: usernames resolve to display names the same way", [u["id"] for u in req(carol, "GET", picker, params={"usernames": "ALICE@example.com,nobody@example.com", "kinds": "user"}).json()] == [ids["alice"]])
    payload = json.dumps([req(carol, "GET", picker, params={"q": "ali"}).json(), asked.json(), default_page])
    check("directory picker: nothing about roles, groups, members, activity or the account's state leaves it", not any(k in payload for k in ('"roles"', '"groups"', '"members"', '"active"', '"email"', '"created_at"', '"permissions"', '"owners"')))
    check("directory picker: its calls write no denial rows", denials(carol) == after_one + 1)
    check("directory picker: someone not signed in is refused", new_client().get(picker, params={"q": "alice"}, headers=ORIGIN).status_code == 401)

    # scoped tokens: the picker needs workspace.read, the full lists admin.read (which grants identity.read), and nothing else gets either
    def mint(scopes: list[str]) -> dict[str, str]:
        return {"Authorization": f"Bearer {O.call('POST', '/api/settings/tokens', json={'comment': 'directory', 'lifetime_days': 1, 'scopes': scopes}).json()['token']}", **ORIGIN}

    reader_t, catalog_t = mint(["workspace.read"]), mint(["catalog.read"])
    check("directory: a workspace.read token searches the picker but cannot list the directory",
          tc.get(picker, params={"q": "alice"}, headers=reader_t).status_code == 200 and tc.get("/api/settings/users", headers=reader_t).status_code == 403)
    check("directory: a token without workspace.read cannot use the picker (fail closed)", tc.get(picker, params={"q": "alice"}, headers=catalog_t).status_code == 403)
    check("directory: the scoped administrator token keeps reading the full directory", tc.get("/api/settings/users", headers=th).status_code == 200 and tc.get("/api/settings/groups", headers=th).status_code == 200)

    O.call("PUT", "/api/settings/token-policy", json={"allow_admin_scopes": False})

    if base_url is None:
        from app.auth import rbac, rbac_admin

        g_sso = O.call("POST", "/api/settings/groups", json={"name": "FromIdP", "description": "", "members": [], "roles": []}).json()["id"]
        auditor = roles["Auditor"]["id"]
        check("sso: claims add a managed group membership and a managed role", rbac_admin.sync_claims(ids["ivan"], [auditor], [g_sso], {auditor}, {g_sso})
              and any(m["source"] == "sso" for m in O.call("GET", f"/api/settings/groups/{g_sso}").json()["members"]) and "Auditor" in [x["name"] for x in rbac.roles_of(ids["ivan"], "dev")])
        r = O.call("POST", f"/api/rbac/groups/{g_sso}/members", json={"remove": [ids["ivan"]]})
        check("sso: a managed membership cannot be removed by hand", r.status_code == 409, r.text[:120])
        check("sso: a manual membership in the same group is independent of the claim", O.call("POST", f"/api/rbac/groups/{g_sso}/members", json={"add": [ids["frank"]]}).status_code == 200)
        check("sso: when the claim goes away the managed membership and role go with it", rbac_admin.sync_claims(ids["ivan"], [], [], {auditor}, {g_sso})
              and "Auditor" not in [x["name"] for x in rbac.roles_of(ids["ivan"], "dev")] and all(m["id"] != ids["ivan"] for m in O.call("GET", f"/api/settings/groups/{g_sso}").json()["members"]))
        sweep(login)
    if base_url is None and home:
        shutil.rmtree(home, ignore_errors=True)


# ================================================================================================================================ table access


def tables_phase(base_url: str | None) -> None:
    """Table access modes and SQL enforcement: who may read, change, create and drop tables through the SQL editor path, a dashboard dataset, an export, MCP run_sql,
    the catalog API and the explorer tree, in `grants` mode (new workspaces) and `open` mode (migrated ones), plus the mode switch with its migration and the
    shared-metastore decision. In process it also measures the resolver (20-table statement under 5 ms, 5,000-table list without database queries)."""
    import httpx

    home = None
    inproc = base_url is None
    if inproc:
        home = tempfile.mkdtemp(prefix="lh-rbac-tables-")
        os.environ.update({"LAKEHOUSE_HOME": home, "LAKEHOUSE_AUTH": "enabled"})
        for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_IDENTITY_DB", "LAKEHOUSE_ORIGINS"):
            os.environ.pop(name, None)
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from fastapi.testclient import TestClient

        from app.auth import passwords
        from app.auth import store as auth_store
        from app.main import app
        from app.stores import settings as store

        def new_client():
            return TestClient(app)

        owner = store.owner()
        auth_store.set_hash(owner["id"], passwords.hash_password(PASSWORD))
        owner_name = owner["username"]
    else:
        def new_client():
            return httpx.Client(base_url=base_url, timeout=120)

        c0 = new_client()
        r = c0.post("/api/auth/setup", headers=ORIGIN, json={"email": "owner@example.com", "display_name": "Owner", "password": PASSWORD})
        owner_name = c0.get("/api/settings/whoami").json()["username"] if r.status_code == 200 else "owner@example.com"

    def login(name: str) -> Person:
        c = new_client()
        r = c.post("/api/auth/login", headers=visitor(), json={"username": name, "password": PASSWORD})
        assert r.status_code == 200, f"login {name}: {r.status_code} {r.text[:200]}"
        return Person(name, c, c.get("/api/settings/whoami").json()["id"])

    O = login(owner_name)

    def make_user(name: str) -> str:
        if inproc:
            p = store.create_principal("user", f"{name}@example.com", name, [], [])
            auth_store.set_hash(p["id"], passwords.hash_password(PASSWORD))
            return p["id"]
        r = O.call("POST", "/api/account/users", json={"username": f"{name}@example.com", "display_name": name, "password": PASSWORD})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    roles = {r["name"]: r["id"] for r in O.call("GET", "/api/rbac/roles").json()}

    def assign(pid: str, role_id: str) -> None:
        r = O.call("POST", "/api/rbac/assignments", json={"principal_id": pid, "role_id": role_id, "scope_type": "account"})
        assert r.status_code in (200, 201), r.text

    r = O.call("POST", "/api/rbac/roles", json={"name": "Steward", "description": "reads all data", "permissions": ["catalog.read", "catalog.admin", "sql.execute", "warehouses.use"]})
    roles["Steward"] = r.json()["id"]
    check("steward: a role with catalog.admin can be created", r.status_code == 201, r.text[:150])
    ids = {n: make_user(n) for n in ("ta", "tb", "tc", "td", "te", "tv")}
    for n, role in (("ta", "Analyst"), ("tb", "Analyst"), ("tc", "Data Engineer"), ("td", "Analyst"), ("te", "Steward"), ("tv", "Viewer")):
        assign(ids[n], roles[role])
    A, B, C, D, E, V = (login(f"{n}@example.com") for n in ("ta", "tb", "tc", "td", "te", "tv"))

    def sql(who: Person, statement: str):
        return who.call("POST", "/api/sql/execute", json={"statement": statement})

    def ok(r) -> bool:
        return r.status_code == 200

    def closed(r) -> bool:
        return r.status_code == 403 and "table access" in r.text

    # sql.execute gates the SQL route and SQL job tasks (before, catalog.write alone passed the coarse gate, and a deny of sql.execute changed nothing for an Editor)
    roles["NoSql"] = O.call("POST", "/api/rbac/roles", json={"name": "NoSql", "description": "changes the catalog, cannot run SQL", "permissions": ["catalog.read", "catalog.write"]}).json()["id"]
    roles["SqlOnly"] = O.call("POST", "/api/rbac/roles", json={"name": "SqlOnly", "description": "sql.execute only", "permissions": ["sql.execute"]}).json()["id"]
    ids["tw"], ids["tn"] = make_user("tw"), make_user("tn")
    assign(ids["tw"], roles["NoSql"])
    W, N = login("tw@example.com"), login("tn@example.com")
    r = W.call("POST", "/api/sql/execute", json={"statement": "select 1"})
    check("sql: a role with catalog.write but not sql.execute cannot run SQL", r.status_code == 403 and "sql.execute" in r.text, r.text[:160])
    job = {"name": "no-sql-job", "tasks": [{"task_key": "t", "type": "sql", "config": {"statement": "select 1"}}]}
    check("sql: ... nor create a job with a SQL task", W.call("POST", "/api/jobs", json=job).status_code == 403)
    check("sql: ... while a person holding sql.execute does", C.call("POST", "/api/jobs", json={**job, "name": "sql-job"}).status_code == 200)
    r = O.call("POST", "/api/rbac/assignments", json={"principal_id": ids["tc"], "role_id": roles["SqlOnly"], "scope_type": "account", "effect": "deny"})
    check("sql: a deny of sql.execute stops a Data Engineer who still holds catalog.write", r.status_code == 201 and C.call("POST", "/api/sql/execute", json={"statement": "select 1"}).status_code == 403)
    O.call("DELETE", f"/api/rbac/assignments/{r.json()['id']}")
    check("sql: ... and removing the deny restores SQL at once", C.call("POST", "/api/sql/execute", json={"statement": "select 1"}).status_code == 200)

    r = sql(O, "select current_database()")
    CAT = r.json()["rows"][0][0]
    for s in ("sales", "hr"):
        sql(O, f"create schema if not exists {CAT}.{s}")
    for t in ("sales.orders", "sales.customers", "sales.payroll", "hr.people"):
        r = sql(O, f"create table {CAT}.{t} as select 1 as id, 'x' as note")
        assert ok(r), r.text
    T = lambda n: f"{CAT}.{n}"
    sel = lambda n: f"select * from {T(n)}"

    def grant(fqn: str, who: str, *privs: str) -> int:
        status = O.call("POST", "/api/catalog/grants", json={"fqn": fqn, "principals": [who], "privileges": list(privs)}).status_code
        from app.auth import data_access, data_access_admin
        from app.stores import catalog as catalog_store
        if status == 200 and base_url is None and data_access.mode() == "grants":  # a grant needs USE CATALOG and USE SCHEMA above it, as in Databricks: what the table access migration adds
            data_access_admin.add_usage_grants(catalog_store.all_grants(), catalog_store.add_grants)
            data_access.invalidate()
        return status

    def revoke(fqn: str, who: str, priv: str) -> int:
        return O.call("POST", "/api/catalog/grants/revoke", json={"fqn": fqn, "grants": [{"principal": who, "privilege": priv}]}).status_code

    def set_mode(mode: str, **kw):
        return O.call("PUT", "/api/rbac/data-access", json={"mode": mode, **kw})

    # ------------------------------------------------------------------------------------------------------------------------ grants mode (the default of a new workspace)
    check("mode: a new workspace starts in grants mode", O.call("GET", "/api/rbac/data-access").json()["mode"] == "grants")
    check("mode: only managers read the setting", V.call("GET", "/api/rbac/data-access").status_code == 403 and A.call("GET", "/api/rbac/data-access").status_code == 403)
    check("grants: the owner reads every table", ok(sql(O, sel("sales.orders"))) and ok(sql(O, sel("hr.people"))))
    r = sql(A, sel("sales.orders"))
    check("grants: an Analyst without a grant is refused through the SQL editor path", closed(r), r.text[:200])
    check("grants: the refusal names the missing privilege and the object", "SELECT" in r.text and f"{CAT}.sales.orders" in r.text, r.text[:200])
    check("grants: ... and who can grant it", "workspace administrator" in r.text and "Catalog > Permissions" in r.text)
    check("grants: a second person without a grant is refused too", closed(sql(B, sel("sales.customers"))))
    check("grants: a Viewer is stopped by the route gate before the data layer", sql(V, sel("sales.orders")).status_code == 403)
    check("grants: a data steward (catalog.admin) reads everything", ok(sql(E, sel("hr.people"))) and ok(sql(E, sel("sales.payroll"))))
    check("grants: the explain endpoint reports the privilege for a refused table", "SELECT" in str(O.call("GET", "/api/rbac/explain", params={"principal_id": ids["ta"], "kind": "table", "object": T("sales.orders"), "needed": "CAN_READ"}).json()))
    check("grants: a grant on the schema (SELECT) is made", grant(T("sales"), "ta@example.com", "SELECT") == 200)
    check("grants: a schema grant applies to its tables", ok(sql(A, sel("sales.orders"))) and ok(sql(A, sel("sales.customers"))))
    check("grants: ... not to another schema", closed(sql(A, sel("hr.people"))))
    check("grants: ... and not to someone else", closed(sql(B, sel("sales.orders"))))
    check("grants: a join is refused when one side is not granted", closed(sql(A, f"select * from {T('sales.orders')} o join {T('hr.people')} p on o.id = p.id")))
    check("grants: a subquery cannot reach a table the person lacks", closed(sql(A, f"select * from {T('sales.orders')} where id in (select id from {T('hr.people')})")))
    check("grants: a union cannot either", closed(sql(A, f"{sel('sales.orders')} union all {sel('hr.people')}")))
    check("grants: EXPLAIN of a refused statement is refused", closed(sql(A, "explain " + sel("hr.people"))))
    check("grants: INSERT ... SELECT from a refused table is refused", closed(sql(A, f"insert into {T('sales.orders')} select * from {T('hr.people')}")))
    check("grants: a CTE named like a table does not open that table", ok(sql(A, "with people as (select 1 as id) select * from people")))
    check("grants: ... but a real table next to a same-named CTE is still checked", closed(sql(A, f"select * from (with people as (select 1 as id) select * from people) a, {T('hr.people')} p")))
    check("grants: reading files by path is refused for a limited person", closed(sql(A, "select * from read_csv('/etc/hosts')")))
    check("grants: SELECT does not allow INSERT", closed(sql(A, f"insert into {T('sales.orders')} values (9, 'z')")))
    check("grants: MODIFY on the table allows INSERT", grant(T("sales.orders"), "ta@example.com", "MODIFY") == 200 and ok(sql(A, f"insert into {T('sales.orders')} values (9, 'z')")))
    check("grants: ... but not on a sibling table", closed(sql(A, f"insert into {T('sales.customers')} values (9, 'z')")))
    check("grants: dropping needs MANAGE", closed(sql(A, f"drop table {T('sales.orders')}")))
    check("grants: creating a table needs CREATE TABLE on its schema", closed(sql(A, f"create table {T('sales.mine')} as select 1 as id")))
    check("grants: a CREATE TABLE grant does not let the person read what is already there", grant(T("hr"), "tb@example.com", "CREATE TABLE") == 200 and closed(sql(B, sel("hr.people"))))
    r = sql(B, f"create table {T('hr.b_table')} as select 1 as id")
    check("grants: ... but allows creating in the schema", ok(r), r.text[:200])
    check("grants: whoever creates a table owns it and may read, change and drop it", ok(sql(B, sel("hr.b_table"))) and ok(sql(B, f"insert into {T('hr.b_table')} values (2)")) and ok(sql(B, f"drop table {T('hr.b_table')}")))
    check("grants: ... and the new table is closed to others meanwhile", ok(sql(B, f"create table {T('hr.b2')} as select 1 as id")) and closed(sql(A, sel("hr.b2"))))
    check("grants: the creator is recorded as the owner in the catalog", O.call("GET", "/api/catalog/grants", params={"fqn": T("hr.b2")}).json()["owner"].startswith("tb@"))
    # groups and nesting
    gp = O.call("POST", "/api/settings/groups", json={"name": "Readers", "description": "", "members": [], "roles": []}).json()["id"]
    gc = O.call("POST", "/api/settings/groups", json={"name": "ReadersChild", "description": "", "members": [ids["td"]], "roles": []}).json()["id"]
    O.call("PUT", f"/api/rbac/groups/{gp}/children", json={"children": [gc]})
    check("grants: a grant to a group (by name) applies to a member of a NESTED group", grant(T("hr.people"), "Readers", "SELECT") == 200 and ok(sql(D, sel("hr.people"))))
    check("grants: ... only to that table", closed(sql(D, sel("hr.b2"))))
    check("grants: a revoke closes the table again at once", revoke(T("hr.people"), "Readers", "SELECT") == 200 and closed(sql(D, sel("hr.people"))))
    check("grants: a catalog-level SELECT to account users opens everything below to everyone", grant(CAT, "account users", "SELECT") == 200 and ok(sql(B, sel("hr.people"))))
    check("grants: ... and revoking it closes it again", revoke(CAT, "account users", "SELECT") == 200 and closed(sql(B, sel("hr.people"))))
    rv = O.call("GET", "/api/rbac/reviews").json()["items"]
    check("review: Catalog > Permissions grants appear in the access review as object rows",
          any(x["scope_type"] == "object" and x["scope_id"] == f"schema:{T('sales')}" and x["role"] == "SELECT" and x["username"] == "ta@example.com" and x["source"] == "object" for x in rv))
    check("grants: DROP SCHEMA needs MANAGE on the schema", closed(sql(A, f"drop schema {T('sales')} cascade")))
    check("grants: ALTER TABLE needs MANAGE", closed(sql(A, f"alter table {T('sales.orders')} add column z int")))
    check("grants: TRUNCATE needs MODIFY", closed(sql(A, f"truncate table {T('sales.customers')}")))
    check("grants: DESCRIBE needs a privilege on the table", closed(sql(B, f"describe {T('hr.people')}")) and ok(sql(A, f"describe {T('sales.orders')}")))
    # the other paths
    r = A.call("POST", "/api/dashboards/query", json={"sql": sel("sales.orders")})
    check("dataset: a dashboard dataset runs for a person with the grant", r.status_code == 200, r.text[:160])
    r = B.call("POST", "/api/dashboards/query", json={"sql": sel("sales.orders")})
    check("dataset: ... and is refused for a person without it", r.status_code in (400, 403) and "table access" in r.text, r.text[:160])
    r = A.call("POST", "/api/export/query", json={"statement": sel("sales.orders"), "format": "csv"})
    check("export: a download works for a person with the grant", r.status_code == 200 and "note" in r.text, r.text[:160])
    r = B.call("POST", "/api/export/query", json={"statement": sel("sales.orders"), "format": "csv"})
    check("export: ... and is refused for a person without it", r.status_code == 403 and "table access" in r.text, r.text[:160])
    check("catalog: a table overview needs access", B.call("GET", f"/api/catalog/table/{CAT}/sales/orders").status_code == 403 and A.call("GET", f"/api/catalog/table/{CAT}/sales/orders").status_code == 200)
    check("catalog: a sample of the data needs SELECT", B.call("GET", f"/api/catalog/table/{CAT}/sales/orders/sample").status_code == 403 and A.call("GET", f"/api/catalog/table/{CAT}/sales/orders/sample").status_code == 200)
    names = lambda who: {f"{s['name']}.{t['name']}" for c in who.call("GET", "/api/catalog/tree").json()["catalogs"] if c["name"] == CAT for s in c["schemas"] for t in s["tables"]}
    check("catalog: the explorer tree lists only the tables a person may see", {"sales.orders", "sales.customers", "sales.payroll"} <= names(A) and "hr.people" not in names(A)
          and "hr.people" not in names(B) and "sales.orders" not in names(B) and "hr.b2" in names(B), str((names(A), names(B))))
    check("catalog: ... and everything for a data steward", {"hr.people", "sales.orders"} <= names(E))
    if inproc:
        import asyncio

        from app.agents import workspace as agent_tools
        from app.governance.context import as_principal

        def mcp(pid: str, statement: str) -> str:
            with as_principal(store.get_principal(pid)):
                try:
                    asyncio.run(agent_tools.run_sql(agent_tools.Ctx(store.get_principal(pid), "MCP"), statement))
                    return "ok"
                except Exception as e:  # noqa: BLE001 - the tool's own error text is what the client sees
                    return str(e)
        check("mcp: run_sql works for a person with the grant", mcp(ids["ta"], sel("sales.orders")) == "ok")
        check("mcp: ... and is refused without it, naming the privilege", "table access" in mcp(ids["tb"], sel("sales.orders")) and "SELECT" in mcp(ids["tb"], sel("sales.orders")))
        # dbt: the run-as person owns what the run built
        from app import dbtsync
        from app.stores import catalog as catalog_store

        class _G:
            nodes = {"model.p.m1": {"fqn": f"{CAT}.sales.dbt_model", "type": "model"}, "test.p.t1": {"fqn": None, "type": "test"}}
        import app.dbtmeta as dbtmeta
        real = dbtmeta.load_graph
        dbtmeta.load_graph = lambda force=False: _G
        try:
            dbtsync.record_owners([{"unique_id": "model.p.m1", "status": "success"}, {"unique_id": "test.p.t1", "status": "pass"}], "ta@example.com")
        finally:
            dbtmeta.load_graph = real
        check("dbt: the person a run acts as owns the tables it built", catalog_store.owner_of(f"{CAT}.sales.dbt_model") == "ta@example.com")
        sql(O, f"create table {T('sales.dbt_model')} as select 1 as id")
        check("dbt: ... and may read them without any grant", ok(sql(A, sel("sales.dbt_model"))))

    # ------------------------------------------------------------------------------------------------------------------------------------------------ the mode switch
    pv = O.call("POST", "/api/rbac/data-access/preview", json={"mode": "open"}).json()
    check("switch: the preview of the other mode counts tables that change", pv["current"] == "grants" and pv["changes"] and pv["becomes_open"] > 0 and pv["tables"] >= 5, str(pv)[:240])
    r = set_mode("open", dry_run=True)
    check("switch: a dry run changes nothing", r.status_code == 200 and not r.json()["applied"] and O.call("GET", "/api/rbac/data-access").json()["mode"] == "grants")
    check("switch: only managers may change it", A.call("PUT", "/api/rbac/data-access", json={"mode": "open"}).status_code == 403)
    r = set_mode("open", migrate=False)
    check("switch: grants -> open is applied", r.status_code == 200 and r.json()["applied"] and O.call("GET", "/api/rbac/data-access").json()["mode"] == "open")
    check("open: a table nobody restricted is readable by every member who may run SQL", ok(sql(D, sel("hr.people"))) and ok(sql(B, sel("hr.people"))))
    check("open: a grant elsewhere in the chain still closes a table to people not named", closed(sql(B, sel("sales.orders"))) and ok(sql(A, sel("sales.orders"))))
    check("open: ... including a table inside a restricted schema", closed(sql(B, sel("sales.customers"))))
    check("open: the tree hides what is restricted", "sales.orders" not in names(B) and "sales.orders" in names(A))
    check("open: an account users grant opens a restricted table to everyone", grant(T("sales.orders"), "account users", "SELECT") == 200 and ok(sql(B, sel("sales.orders"))))
    revoke(T("sales.orders"), "account users", "SELECT")
    check("open: a Viewer still has no SQL (route gate)", sql(V, sel("sales.payroll")).status_code == 403)
    check("open: a person with no role (no catalog.read) reads no table and sees no tree",
          N.call("GET", f"/api/catalog/table/{CAT}/hr/people/sample").status_code == 403 and "hr.people" not in names(N) and V.call("GET", f"/api/catalog/table/{CAT}/hr/people/sample").status_code == 200)
    listed = lambda who: ({t["name"] for t in who.call("GET", "/api/catalog/tables", params={"schema": "hr"}).json()}, [s for s in who.call("GET", "/api/catalog/schemas").json() if s["schema"] == "hr"],
                          [c["name"] for c in who.call("GET", "/api/catalog/columns", params={"schema": "hr", "table": "people"}).json()])
    check("open: the plain schema, table and column lists show nothing to a person with no role and still list them for a Viewer",
          listed(N) == (set(), [], []) and "people" in listed(V)[0] and listed(V)[1] and listed(V)[2])
    check("open: ... and explain names the missing permission", "catalog.read" in str(O.call("GET", "/api/rbac/explain", params={"principal_id": ids["tn"], "kind": "table", "object": T("hr.people"), "needed": "CAN_READ"}).json()))
    pv = O.call("POST", "/api/rbac/data-access/preview", json={"mode": "grants"}).json()
    plan = pv["grants_to_create"]
    check("migrate: the preview says how many tables become restricted", pv["becomes_restricted"] > 0 and f"{pv['becomes_restricted']} table" in pv["summary"], pv["summary"])
    n_tables, n_grants = pv["becomes_restricted"], len(plan)
    check("migrate: the preview's verbs agree with its counts", f"{n_tables} table{'s' if n_tables != 1 else ''} {'become' if n_tables != 1 else 'becomes'} restricted" in pv["summary"]
          and f"{n_grants} grant{'s' if n_grants != 1 else ''} to account users {'are' if n_grants != 1 else 'is'} created" in pv["summary"], pv["summary"])
    check("migrate: grants go to account users on the widest unrestricted object (with the usage grants they need)",
          plan and all(g["principal"] == "account users" and set(g["privileges"]) <= {"SELECT", "MODIFY", "USE CATALOG", "USE SCHEMA"} for g in plan)
          and any({"SELECT", "MODIFY"} <= set(g["privileges"]) for g in plan))
    check("migrate: an object with its own grant is not opened by the migration", not any(g["object"] in (T("sales"), T("sales.orders"), T("sales.customers"), T("sales.payroll")) and g["kind"] == "schema" and "SELECT" in g["privileges"] for g in plan) and not any(g["object"] == CAT and "SELECT" in g["privileges"] for g in plan))
    r = set_mode("grants")
    check("migrate: switching with migration applies and creates the grants first", r.status_code == 200 and r.json()["applied"] and r.json()["grants_created"] == len(plan), r.text[:200])
    check("migrate: nobody lost access: a table nobody restricted is still readable", ok(sql(B, sel("hr.people"))) and ok(sql(D, sel("hr.people"))))
    check("migrate: a table with an earlier grant stays closed to others", closed(sql(B, sel("sales.orders"))))
    check("migrate: ... and open for the person named", ok(sql(A, sel("sales.orders"))))
    check("migrate: the migration is audited", O.call("GET", "/api/settings/audit", params={"action": "data_access.mode"}).json()["total"] >= 2)
    sql(O, f"create schema if not exists {CAT}.fresh")
    check("migrate: a table made in a new schema after the switch starts closed", ok(sql(O, f"create table {T('fresh.after')} as select 1 as id")) and closed(sql(B, sel("fresh.after"))))
    # custom roles and the steward
    check("steward: catalog.admin is in the permission registry as a high-risk data permission", next(p for p in O.call("GET", "/api/rbac/registry").json()["permissions"] if p["key"] == "catalog.admin")["risk"] == "high")
    check("steward: a data steward still sees the whole tree", {"hr.people", "sales.orders"} <= names(E))
    # deny rules still beat grants
    r = O.call("POST", "/api/policies/models/rules", json={"kind": "table", "object": T("sales.customers"), "principal": {"kind": "user", "id": ids["ta"]}, "level": "CAN_READ", "effect": "deny", "note": "check"})
    check("deny: a deny rule on a table can be added", r.status_code == 201, r.text[:160])
    check("deny: it beats a schema grant on the SQL path", closed(sql(A, sel("sales.customers"))) and ok(sql(A, sel("sales.orders"))))
    O.call("DELETE", f"/api/policies/models/rules/{r.json()['id']}")
    check("deny: removing it restores access at once", ok(sql(A, sel("sales.customers"))))

    if inproc:
        # ---------------------------------------------------------------------------------------------------------------------- shared metastore (uc_access) decisions
        from app.governance.context import identity_of
        from app.lake import uc_access
        from app.stores import metastores

        ident = identity_of(store.get_principal(ids["ta"]))
        identity_b = identity_of(store.get_principal(ids["tb"]))
        mid = "ms-check"
        f = "cat1.sch1.tbl1"
        check("uc: nothing is allowed without a grant (a shared metastore is never open)", not uc_access.allowed(ident, mid, f, ("SELECT",)))
        check("uc: SELECT without USE CATALOG and USE SCHEMA does not read (Databricks usage privileges)", (metastores.add_grants(mid, "cat1.sch1", "ta@example.com", ["SELECT"], "check") or True) and not uc_access.allowed(ident, mid, f, ("SELECT",)))
        metastores.add_grants(mid, "cat1", "ta@example.com", ["USE CATALOG", "USE SCHEMA"], "check")
        check("uc: SELECT on the schema applies to its tables through the container chain", uc_access.allowed(ident, mid, f, ("SELECT",)))
        check("uc: ... not MODIFY, not MANAGE", not uc_access.allowed(ident, mid, f, ("MODIFY", "INSERT")) and not uc_access.allowed(ident, mid, f, ()))
        check("uc: ... and not for someone else", not uc_access.allowed(identity_b, mid, f, ("SELECT",)))
        metastores.add_grants(mid, "cat1", "tb@example.com", ["CREATE SCHEMA", "USE CATALOG"], "check")
        check("uc: CREATE SCHEMA on the catalog lets a person create there", uc_access.allowed(identity_b, mid, "cat1", ("CREATE SCHEMA",)))
        check("uc: ... but never read what is already in it", not uc_access.allowed(identity_b, mid, f, ("SELECT",)))
        metastores.set_owner(mid, "cat1", "ReadersChild")
        check("uc: owning a catalog (here through a nested group) allows everything below it", uc_access.allowed(identity_of(store.get_principal(ids["td"])), mid, f, ()))
        metastores.add_grants(mid, f, "account users", ["MANAGE"], "check")
        metastores.add_grants(mid, "cat1", "account users", ["USE CATALOG", "USE SCHEMA"], "check")
        check("uc: MANAGE granted to account users reaches everyone", uc_access.allowed(identity_b, mid, f, ("MODIFY",)))
        check("uc: a workspace administrator is not restricted", uc_access.allowed(identity_of(store.get_principal(O.id)), mid, "other.obj.x", ()))
        from fastapi import HTTPException

        from app.routers import catalog as catalog_router
        person_a = store.get_principal(ids["ta"])
        catalog_router._shared_meta.set({"id": mid, "name": "ms-check"})
        catalog_router._shared_src.set(None)
        refused = None
        try:
            catalog_router._need(person_a, "cat9.s.t", "CAN_READ")
        except HTTPException as e:
            refused = e
        check("uc: the catalog explorer decides a shared metastore's objects with the metastore's grants", catalog_router._sees(person_a, f) and not catalog_router._sees(person_a, "cat9.s.t"))
        check("uc: ... and refuses with the missing privilege named", refused is not None and refused.status_code == 403 and "SELECT" in refused.detail and "cat9.s.t" in refused.detail)
        catalog_router._shared_meta.set(None)
        catalog_router._shared_src.set(None)

        # ------------------------------------------------------------------------------------------------------------------------------------------- performance
        import statistics

        from app.auth import data_access, rbac
        from app.engines import get_engine
        from app.governance import rewrite
        from app.stores import catalog as catalog_store
        from app.stores import ml as ml_store

        inner = get_engine().inner
        data_access.set_mode("grants")
        pid = ids["ta"]
        ident = identity_of(store.get_principal(pid))
        for i in range(20):
            sql(O, f"create table {T(f'sales.p{i}')} as select 1 as id")
        query = " union all ".join(f"select id from {T(f'sales.p{i}')}" for i in range(20))
        rewrite.plan(query, inner, inner.name, ident)
        runs = []
        for _ in range(21):
            t0 = time.perf_counter()
            rewrite.plan(query, inner, inner.name, ident)
            runs.append((time.perf_counter() - t0) * 1000)
        check(f"perf: a 20-table statement is checked and rewritten in under 5 ms (median {statistics.median(runs):.2f} ms)", statistics.median(runs) < 5)
        fqns = [f"{CAT}.s{i % 50}.t{i}" for i in range(5000)]
        opened = {"n": 0}
        real_conn, real_ml = catalog_store._conn, ml_store._connect

        def counting(f):
            def g(*a, **k):
                opened["n"] += 1
                return f(*a, **k)
            return g
        rbac.can_object(pid, "table", fqns[0], "CAN_READ")
        catalog_store._conn, ml_store._connect = counting(real_conn), counting(real_ml)
        try:
            t0 = time.perf_counter()
            seen = sum(rbac.can_object(pid, "table", f, "CAN_READ") for f in fqns)
            seen += sum(rbac.can_object(pid, "schema", f.rsplit(".", 1)[0], "CAN_VIEW") for f in fqns)
            took = (time.perf_counter() - t0) * 1000
        finally:
            catalog_store._conn, ml_store._connect = real_conn, real_ml
        check(f"perf: visibility of 5,000 tables takes no per-table database query ({opened['n']} opens, {took:.0f} ms)", opened["n"] == 0 and took < 1500)
        import subprocess as sp

        def mode_in_new_process(prefill: bool) -> str:
            """The mode a data root reports on first use: `open` when its settings file already existed (a workspace from before the setting), else `grants`."""
            h = tempfile.mkdtemp(prefix="lh-rbac-mode-")
            env = {**os.environ, "LAKEHOUSE_HOME": h, "LAKEHOUSE_AUTH": "enabled"}
            for n in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_IDENTITY_DB"):
                env.pop(n, None)
            root = str(Path(__file__).resolve().parents[1])
            if prefill:
                path = sp.check_output([sys.executable, "-c", "from app.paths import data_file; print(data_file('settings.sqlite'))"], env=env, cwd=root, text=True).strip()
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                db = sqlite3.connect(path)
                db.execute("create table settings (key text primary key, value text not null)")
                db.execute("insert into settings values ('workspace_name', '\"Old workspace\"')")
                db.commit()
                db.close()
            out = sp.check_output([sys.executable, "-c", "from app.auth import data_access; print(data_access.mode())"], env=env, cwd=root, text=True).strip()
            shutil.rmtree(h, ignore_errors=True)
            return out
        check("mode: a workspace that existed before the setting keeps reading as open", mode_in_new_process(True) == "open")
        check("mode: a new workspace starts in grants", mode_in_new_process(False) == "grants")
    if inproc and home:
        shutil.rmtree(home, ignore_errors=True)


class _Null:
    def __enter__(self):
        return None

    def __exit__(self, *a):
        return False


# ================================================================================================================================== route sweep


def sweep(login) -> None:
    from fastapi.testclient import TestClient

    from app.auth import middleware, scopes
    from app.main import app

    schema = app.openapi()
    carol = login("carol@example.com")
    anon = TestClient(app)
    methods = ("get", "post", "put", "patch", "delete")
    routes = [(m.upper(), p) for p, item in schema["paths"].items() for m in methods if m in item]
    unauth = bad_viewer = no_scope = 0
    intentionally_open = {"POST /api/environments/switch", "POST /api/diagnostics/reports", "PUT /api/diagnostics/me/preferences"}  # a person reports a problem and sets their own diagnostics opt-out whatever their role
    read_only_posts = ("/datasets/", "/api/export/rows", "/indexes/", "/subscription")  # a consumer subscribes themselves to a dashboard schedule (the router checks CAN_VIEW)
    for method, path in routes:
        url = path
        for part in [seg for seg in path.split("/") if seg.startswith("{")]:
            url = url.replace(part, "x")
        public = middleware.is_public(url)
        if not public:
            r = anon.request(method, url, headers=ORIGIN)
            if r.status_code != 401:
                unauth += 1
                print(f"FAIL  sweep: anonymous {method} {path} answered {r.status_code}, not 401")
            if scopes.route_needs(method, url) is None:
                no_scope += 1
                print(f"FAIL  sweep: {method} {path} has no token scope rule")
            # /api/onboarding, /api/notifications and /api/learn are self-gated like /api/rbac: a Viewer keeps their own tour, notifications and course progress, each action is gated by the permission
            # of the feature it touches (scripts/check_onboarding.py and scripts/check_export_notify_backup.py have the matrices)
            if method != "GET" and f"{method} {path}" not in intentionally_open and not path.startswith(("/api/rbac", "/api/account", "/api/onboarding", "/api/notifications", "/api/learn")) and not any(s in path for s in read_only_posts):
                r = carol.call(method, url, json={})
                if r.status_code != 403:
                    bad_viewer += 1
                    print(f"FAIL  sweep: a Viewer's {method} {path} answered {r.status_code}, not 403")
    check(f"sweep: all {len(routes)} routes answer anonymous callers with 401 unless intentionally public", unauth == 0)
    check("sweep: every non-public route is covered by a token scope rule (fail closed)", no_scope == 0)
    check("sweep: a Viewer cannot change anything through any route", bad_viewer == 0)
    rbac_routes = [r for r in routes if r[1].startswith("/api/rbac")]
    viewer_hits = [m for m, p in rbac_routes if m != "GET" and carol.call(m, p.replace("{rid}", "x").replace("{aid}", "x").replace("{gid}", "x"), json={}).status_code not in (403, 422, 404)]
    check("sweep: a Viewer is refused on every write route of the access API", not viewer_hits, str(viewer_hits))


# ======================================================================================================================================= main


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", help="base URL of an isolated launcher with sign-in on and a fresh data root (runs the matrix over HTTP)")
    ap.add_argument("--phase", choices=("all", "legacy", "seeded", "matrix", "tables"), default="all")
    args = ap.parse_args()
    script = str(Path(__file__).resolve())
    if args.url is None and args.phase == "all":
        code = subprocess.call([sys.executable, script, "--phase", "legacy"]) or subprocess.call([sys.executable, script, "--phase", "seeded"])
        return code or subprocess.call([sys.executable, script, "--phase", "matrix"]) or subprocess.call([sys.executable, script, "--phase", "tables"])
    if args.url is None and args.phase == "legacy":
        legacy_phase()
    elif args.url is None and args.phase == "seeded":
        seeded_phase()
    elif args.phase == "tables":
        tables_phase(args.url)
    else:
        matrix(args.url)
        if args.url is not None:
            tables_phase(args.url)
    print(f"\n{passed} checks passed" + (f", {len(failures)} FAILED: " + "; ".join(failures) if failures else ""))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
