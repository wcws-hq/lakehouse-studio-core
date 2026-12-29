#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for entitlements (workspace-access, databricks-sql-access, allow-cluster-create, allow-instance-pool-create). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_entitlements.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled and two workspaces (`dev`, `prod`). It checks:

  migration      a hand-built world (every protected role, custom roles, group, nested group, workspace-scope, deny, expiring, inactive, service principal and role-name-collision
                 cases) is read before and after the entitlement roles are seeded: every person's permissions, roles, workspace admission, group roles, role list and assignment
                 list in account, dev and prod scope are identical (a matrix of every person against every scope), the seeding is idempotent, and no entitlement is claimed that the
                 old derivation did not give (the ones that narrow, because the old rule was "any one permission", are listed)
  semantics      explicit grants at workspace scope (not in another workspace), effective = roles union entitlements, removing one takes away only what it granted, direct and inherited
                 sources, groups and nested groups, deny, deactivation, restricted workspaces, hidden roles (never listed, never an assignable role), idempotency of every write, audit rows
  authority      identity.manage or admin.manage to edit, never more than the editor holds (also through a token), refusals audited, owner and administrators keep theirs
  surfaces       the settings routes (users, service principals, groups), SCIM with tokens, rbac.explain, effective access, the roles list, the access review, config export and import
  plain run      with no named workspace grants are stored at account scope and no scoped token can change them
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-ent-")
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.account import access  # noqa: E402
from app.auth import passwords, rbac, rbac_admin, rbac_schema, store  # noqa: E402
from app.auth import permissions as perms  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import account as account_store  # noqa: E402
from app.stores import environments as control  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
SCIM = "/api/2.0/preview/scim/v2"
PATCH_OP = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
WS, SQL, CL, POOL = "workspace-access", "databricks-sql-access", "allow-cluster-create", "allow-instance-pool-create"
ALL = [WS, SQL, CL, POOL]
failures: list[str] = []
passed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
    else:
        failures.append(name)
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))


def call(c: TestClient, method: str, path: str, **kw):
    return c.request(method, path, headers={**ORIGIN, **kw.pop("headers", {})}, **kw)


def count(action: str, target: str | None = None) -> int:
    return settings_store.query_audit(None, action, target, 1, 0)["total"]


def newest(action: str, target: str) -> dict:
    return settings_store.query_audit(None, action, target, 1, 0)["items"][0]


def changes(action: str, target: str) -> int:
    """Audit rows of `action` on exactly `target` that record an entitlement change (a PATCH that changes nothing still writes its row, without one)."""
    return len(recorded(action, target))


def recorded(action: str, target: str) -> list[dict]:
    return [i for i in settings_store.query_audit(None, action, target, 500, 0)["items"] if i["target_name"] == target and i["details"] and "entitlements" in i["details"]]


def login(username: str) -> TestClient:
    client = TestClient(app)
    r = client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return client


def person(username: str, role: str | None, roles_by_name: dict[str, str]) -> tuple[dict, TestClient]:
    p = settings_store.create_principal("user", username, username, [roles_by_name[role]] if role else [], [])
    store.set_hash(p["id"], passwords.hash_password(PASSWORD))
    return p, login(username)


# ====================================================================================================================================== migration matrix

def legacy_entitlements(held: set[str]) -> set[str]:
    """The derivation this release replaced (routers/scim.py `entitlements_of`): any one permission for workspace-access, any of two for SQL, administrators all four."""
    admin = "admin.manage" in held
    rules = {WS: bool(held), SQL: bool(held & {"sql.execute", "warehouses.use"}), CL: bool(held & {"engines.manage", "warehouses.manage"}), POOL: "engines.manage" in held}
    return {e for e in ALL if admin or rules[e]}


def matrix() -> dict:
    """Every person and service principal against account scope (None), dev and prod: what they hold, which roles apply (by id), whether they are assigned to the workspace;
    plus what the pickers and lists show."""
    s = rbac.snapshot()
    cells = {}
    for pid, p in s.principals.items():
        for env in (None, "dev", "prod"):
            a = rbac.access_in(s, pid, env)
            cells[f"{p['username']}@{env or 'account'}"] = {"active": a.active, "perms": sorted(a.permissions), "roles": sorted(i for i, _ in a.roles),
                                                           "assigned": rbac.has_workspace_assignment(pid, env) if env else None, "entitlements": list(a.entitlements)}
    return {"cells": cells, "groups": {g["name"]: sorted(r["id"] for r in g["roles"]) for g in settings_store.list_groups()},
            "role_ids": sorted(r["id"] for r in settings_store.list_roles()),
            "assignments": sorted((a["principal_name"], a["role_id"], a["scope_type"], a["scope_id"], a["effect"], a["expires_at"] is not None) for a in rbac_admin.list_assignments())}


def oracle_permissions() -> dict[str, list[str]]:
    """What every person holds in account scope, dev and prod, worked out again straight from the tables with none of the resolver's code: the union of every allow of the person
    and of the groups they are in (nested ones too), minus the union of every deny, not expired, account-only permissions only from account scope; the owner everything, the inactive nothing."""
    from datetime import datetime, timezone
    with settings_store._idb() as c:
        roles = {r["id"]: set(json.loads(r["permissions"])) for r in c.execute("select id, permissions from roles")}
        people = {r["id"]: (r["username"], bool(r["active"])) for r in c.execute("select id, username, active from principals")}
        parents: dict[str, set[str]] = {}
        for r in c.execute("select group_id, principal_id from group_members"):
            parents.setdefault(r["principal_id"], set()).add(r["group_id"])
        assignments = [dict(r) for r in c.execute("select * from role_assignments")]
    now, owner = datetime.now(timezone.utc), rbac.owner_id()

    def holders(pid: str) -> set[str]:
        seen, todo = {pid}, [pid]
        while todo:
            for g in parents.get(todo.pop(), ()):
                if g not in seen:
                    seen.add(g)
                    todo.append(g)
        return seen

    out: dict[str, list[str]] = {}
    for pid, (name, active) in people.items():
        mine = holders(pid)
        for env in (None, "dev", "prod"):
            held: set[str] = set()
            if active and pid == owner:
                held = set(perms.PERMISSIONS)
            elif active:
                allow: set[str] = set()
                deny: set[str] = set()
                for a in assignments:
                    if a["principal_id"] not in mine or a["role_id"] not in roles or (a["expires_at"] and datetime.fromisoformat(a["expires_at"]) <= now):
                        continue
                    if not (a["scope_type"] == "account" or (env and a["scope_id"] == env)):
                        continue
                    (allow if a["effect"] == "allow" else deny).update(roles[a["role_id"]] if a["scope_type"] == "account" else roles[a["role_id"]] - perms.ACCOUNT_PERMISSIONS)
                held = allow - deny
            out[f"{name}@{env or 'account'}"] = sorted(held)
    return out


def migration_phase() -> None:
    owner = settings_store.owner()
    control.create_env(slug="dev", name="Dev", instance_port=18701, port_offset=0, is_default=True)
    control.create_env(slug="prod", name="Prod", instance_port=18702, port_offset=1000)
    by = {r["name"]: r["id"] for r in settings_store.list_roles()}
    check("hidden roles: the four entitlement roles exist after a first start and are not in the role list",
          {r["name"] for r in settings_store.list_roles()}.isdisjoint(perms.ENTITLEMENT_OF_ROLE) and len(perms.ENTITLEMENT_ROLES) == 4)

    # ---- the database as the release before this one left it: no entitlement roles
    with settings_store._idb() as c:
        ids = [r["id"] for r in c.execute("select id from roles where kind=?", (perms.ENTITLEMENT_ROLE_KIND,))]
        check("setup: this release seeded four hidden roles of kind entitlement", len(ids) == 4)
        for table in ("role_assignments", "role_versions"):
            c.execute(f"delete from {table} where role_id in ({','.join('?' * len(ids))})", ids)
        c.execute(f"delete from roles where id in ({','.join('?' * len(ids))})", ids)
    rbac.invalidate()

    custom = {}
    for name, held in (("Warehouse user", ["warehouses.use"]), ("SQL only", ["sql.execute"]), ("Metrics only", ["metrics.read"]), ("Engine admin", ["engines.manage"]),
                       ("Warehouse admin", ["warehouses.manage"]), ("Catalog denier", ["catalog.read"]), ("Identity only", ["identity.read"]),
                       ("Entitlement: workspace-access", ["sql.execute", "catalog.read"])):  # a custom role that already uses a name the new hidden role will take
        custom[name] = rbac_admin.create_role(owner, name, "check", held)["id"]
    roles = {**by, **custom}

    def user(name: str, *role_names: str, kind: str = "user", groups: list[str] | None = None) -> str:
        return settings_store.create_principal(kind, f"{name}@example.com" if kind == "user" else name, name, [roles[r] for r in role_names], groups or [])["id"]

    def assign(holder: str, role: str, scope: str, ws: str | None = None, **kw) -> None:
        rbac_admin.create_assignment(owner, holder, roles[role], scope, ws, **kw)

    for r in ("Admin", "Editor", "Viewer", "Analyst", "Data Engineer", "ML Engineer", "Auditor", "Security Admin", "Billing and Ops Viewer", "Account Admin"):
        user(r.lower().replace(" ", "-"), r)
    user("nobody")
    for r in ("Warehouse user", "SQL only", "Metrics only", "Engine admin", "Warehouse admin", "Identity only"):
        user(r.lower().replace(" ", "-"), r)
    user("collide", "Entitlement: workspace-access")
    user("union", "Viewer", "Warehouse user", "SQL only")
    dev_editor, prod_admin, mixed = user("dev-editor"), user("prod-admin"), user("mixed", "Viewer")
    assign(dev_editor, "Editor", "workspace", "dev")
    assign(prod_admin, "Admin", "workspace", "prod")
    assign(mixed, "Editor", "workspace", "dev")
    assign(mixed, "Analyst", "workspace", "prod")
    denied, denied_dev, expiring, inactive = user("denied", "Editor"), user("denied-dev", "Viewer"), user("expiring", "Viewer"), user("inactive", "Admin")
    assign(denied, "Catalog denier", "account", effect="deny")
    assign(denied_dev, "SQL only", "workspace", "dev", effect="deny")
    assign(expiring, "Editor", "workspace", "dev", days=30)
    settings_store.update_principal(inactive, "user", None, False, None, None)
    g1 = settings_store.create_group("g-editors", "", [], [roles["Editor"]])["id"]
    g2 = settings_store.create_group("g-viewers", "", [], [])["id"]
    g3 = settings_store.create_group("g-engines", "", [], [])["id"]
    assign(g2, "Viewer", "workspace", "dev")
    assign(g3, "Engine admin", "workspace", "prod")
    rbac_admin.change_group_members(owner, g2, add=[g1])
    user("in-g1", groups=[g1])
    user("in-g2-g3", groups=[g2, g3])
    user("svc-editor", "Editor", kind="service_principal")
    user("svc-none", kind="service_principal")
    user("svc-in-g2", kind="service_principal", groups=[g2])
    rbac.invalidate()

    oracle_before = oracle_permissions()
    before = matrix()
    people = len(rbac.snapshot().principals)
    with settings_store._idb() as c:
        rbac_schema.ensure(c)
        mid = [tuple(r) for r in c.execute("select id, name, kind, permissions, version from roles order by id")]
        versions = c.execute("select count(*) from role_versions").fetchone()[0]
        rbac_schema.ensure(c)
        again = [tuple(r) for r in c.execute("select id, name, kind, permissions, version from roles order by id")]
        versions_again = c.execute("select count(*) from role_versions").fetchone()[0]
    rbac.invalidate()
    after = matrix()
    oracle_after = oracle_permissions()
    check("migration: an independent recomputation from the raw tables (roles, assignments, groups, expiry, deny, owner) agrees with the resolver before and after, in every cell",
          oracle_before == oracle_after and all(oracle_after[k] == v["perms"] for k, v in after["cells"].items()) and all(oracle_before[k] == v["perms"] for k, v in before["cells"].items()))

    check(f"migration: {people} people and service principals x 3 scopes = {len(after['cells'])} cells; every one holds exactly the same permissions as before",
          all(before["cells"][k]["perms"] == v["perms"] for k, v in after["cells"].items()) and before["cells"].keys() == after["cells"].keys(),
          str([k for k, v in after["cells"].items() if before["cells"][k]["perms"] != v["perms"]][:5]))
    check("migration: the roles that apply (by id), who is active and who is assigned to a workspace are the same in every cell",
          all({k2: before["cells"][k][k2] for k2 in ("roles", "active", "assigned")} == {k2: v[k2] for k2 in ("roles", "active", "assigned")} for k, v in after["cells"].items()))
    check("migration: group roles, the role list and every assignment (with scope, effect and expiry) are the same", before["groups"] == after["groups"] and before["role_ids"] == after["role_ids"]
          and before["assignments"] == after["assignments"])
    seeded = {r[1]: r for r in mid}
    check("migration: four hidden entitlement roles exist with the bundles from the registry, none of them in the role list",
          all(seeded[e.role][2] == "entitlement" and json.loads(seeded[e.role][3]) == sorted(e.permissions) for e in perms.ENTITLEMENT_LIST)
          and {r["name"] for r in settings_store.list_roles()}.isdisjoint(perms.ENTITLEMENT_OF_ROLE))
    renamed = next(r for r in settings_store.list_roles() if r["id"] == custom["Entitlement: workspace-access"])
    check("migration: a custom role that already had a hidden role's name is renamed, keeps its permissions and its holder", renamed["name"] == "Entitlement: workspace-access (custom 1)"
          and set(renamed["permissions"]) == {"sql.execute", "catalog.read"} and after["cells"]["collide@example.com@dev"]["perms"] == ["catalog.read", "sql.execute"])
    check("migration: running it again changes nothing (roles, versions)", mid == again and versions == versions_again)
    check("migration: no explicit grant exists afterwards: nothing was written for anyone", not any(a["source"] == perms.ENTITLEMENT_SOURCE for a in rbac_admin.list_assignments(role_id=seeded[perms.ENTITLEMENT_LIST[0].role][0])))

    # ---- entitlements shown: derived from permissions, never more than the old rule, and where it narrows the reason is a bundle that is not whole
    narrowed: dict[str, list[str]] = {}
    gained: list[str] = []
    for k, v in after["cells"].items():
        old = legacy_entitlements(set(v["perms"]) if v["active"] else set())
        new = set(v["entitlements"])
        gained += [f"{k}:{e}" for e in new - old]
        if old - new:
            narrowed[k] = sorted(old - new)
    check("entitlements: nobody is shown an entitlement the old derivation did not show", not gained, str(gained[:5]))
    check("entitlements: every entitlement that is no longer shown is one whose whole bundle the person does not hold",
          all(not set(perms.ENTITLEMENTS[e].permissions) <= set(after["cells"][k]["perms"]) for k, es in narrowed.items() for e in es))
    admin_cells = [k for k, v in after["cells"].items() if "admin.manage" in v["perms"]]
    check("entitlements: administrators and the owner hold all four everywhere they administer", admin_cells and all(set(after["cells"][k]["entitlements"]) == set(ALL) for k in admin_cells))
    named = {k.split("@example.com")[0]: v for k, v in narrowed.items() if k.endswith("@dev")}
    print(f"      entitlements that narrow in dev (old rule: any one permission), by person: {json.dumps(named, sort_keys=True)}")
    for k in ("viewer@example.com@dev", "editor@example.com@dev", "data-engineer@example.com@dev", "auditor@example.com@dev"):
        print(f"      {k}: {after['cells'][k]['entitlements']}")


# ====================================================================================================================================== semantics

def main() -> int:
    migration_phase()
    owner_p = settings_store.owner()
    store.set_hash(owner_p["id"], passwords.hash_password(PASSWORD))
    O = login(owner_p["username"])
    roles = {r["name"]: r["id"] for r in settings_store.list_roles()}
    os.environ["LAKEHOUSE_ENV"] = "dev"  # the process serves `dev` from here on (a launcher runs each workspace in its own process)

    def eff(pid: str, ws: str | None = None) -> dict:
        return call(O, "GET", f"/api/rbac/effective/principal/{pid}", params={"workspace": ws} if ws else None).json()

    def perms_of(pid: str, ws: str = "dev") -> set[str]:
        return set(rbac.access_in(rbac.snapshot(), pid, ws).permissions)

    def names(pid: str, ws: str = "dev") -> list[str]:
        return [e["name"] for e in rbac.entitlements_of(pid, ws)]

    def put(c: TestClient, path: str, entitlements: list[str] | None, **more):
        return call(c, "PATCH", path, json={"entitlements": entitlements, **more})

    def rows(pid: str) -> list[dict]:
        return [a for a in rbac_admin.list_assignments(principal_id=pid, role_id=rbac_schema.role_id_by_name(perms.ENTITLEMENTS[WS].role))] + \
               [a for e in ALL[1:] for a in rbac_admin.list_assignments(principal_id=pid, role_id=rbac_schema.role_id_by_name(perms.ENTITLEMENTS[e].role))]

    # ---- the people the checks act on
    bare, _ = person("bare@example.com", None, roles)
    viewer, V = person("viewer1@example.com", "Viewer", roles)
    editor, E = person("editor1@example.com", "Editor", roles)
    analyst, AN = person("analyst1@example.com", "Analyst", roles)
    admin, A = person("admin1@example.com", "Admin", roles)
    secadmin, SA = person("secadmin1@example.com", "Security Admin", roles)
    rbac_admin.create_role(owner_p, "Identity manager", "identity only", ["identity.manage", "identity.read", "tokens.create"])
    rbac_admin.create_role(owner_p, "Identity and catalog", "may hand out workspace-access only", ["identity.manage", "identity.read", "catalog.read", "tokens.create"])
    roles = {r["name"]: r["id"] for r in settings_store.list_roles()}
    im, IM = person("idmgr@example.com", "Identity manager", roles)
    imc, IMC = person("idcat@example.com", "Identity and catalog", roles)
    bpath = lambda pid: f"/api/settings/users/{pid}"  # noqa: E731

    # ---- hidden roles and the lists
    listed = call(O, "GET", "/api/rbac/roles").json()
    byname = {r["name"]: r for r in listed}
    check("roles page: the entitlement roles are not listed; each role shows the entitlements it holds whole",
          not any(n.startswith("Entitlement: ") and n.endswith(tuple(ALL)) for n in byname) and byname["Editor"]["entitlements"] == [WS, SQL] and byname["Viewer"]["entitlements"] == [WS]
          and byname["Admin"]["entitlements"] == ALL and byname["Billing and Ops Viewer"]["entitlements"] == [] and byname["Data Engineer"]["entitlements"] == [WS, SQL, CL])
    reg = call(V, "GET", "/api/rbac/registry").json()["entitlements"]
    check("registry: the four entitlements with their bundles, for everyone signed in", [e["name"] for e in reg] == ALL and next(e for e in reg if e["name"] == SQL)["permissions"] == ["sql.execute", "warehouses.use"])
    ov = call(O, "GET", "/api/rbac/entitlements")
    check("GET /api/rbac/entitlements: bundle, risk, the roles that include each whole, explicit holders; an Editor is refused",
          ov.status_code == 200 and [e["name"] for e in ov.json()] == ALL and "Editor" in next(e for e in ov.json() if e["name"] == SQL)["roles"]
          and "Viewer" not in next(e for e in ov.json() if e["name"] == SQL)["roles"] and call(E, "GET", "/api/rbac/entitlements").status_code == 403)

    # ---- grant: explicit, workspace scope, idempotent, audited
    check("setup: the entitlement roles are four hidden roles", len(perms.ENTITLEMENT_LIST) == 4)
    r = put(O, bpath(bare["id"]), [SQL, WS])
    row = newest("user.update", "bare@example.com")
    held = {e["name"]: e for e in r.json()["entitlements"]}
    check("grant: PATCH entitlements on a user: 200, both listed as direct with their sources, the bundles are everything the person holds, one audit row",
          r.status_code == 200 and sorted(held) == sorted((SQL, WS)) and all(e["direct"] and not e["inherited"] and e["sources"][0]["kind"] == "direct" for e in held.values())
          and perms_of(bare["id"]) == {"catalog.read", "sql.execute", "warehouses.use"} and changes("user.update", "bare@example.com") == 1 and row["details"]["entitlements"] == {"from": [], "to": [WS, SQL]}
          and row["actor"] == owner_p["username"], r.text[:240])
    stored = rows(bare["id"])
    check("grant: stored as assignments of the hidden roles at workspace scope in dev, source entitlement, never in the role list of the person",
          len(stored) == 2 and all(a["scope_type"] == "workspace" and a["scope_id"] == "dev" and a["source"] == "entitlement" and a["role_kind"] == "entitlement" for a in stored)
          and call(O, "GET", bpath(bare["id"])).json()["roles"] == [] and eff(bare["id"])["roles"] == [])
    check("grant: it is a grant in dev only: nothing in prod, and the other workspace shows no entitlement", perms_of(bare["id"], "prod") == set() and names(bare["id"], "prod") == []
          and eff(bare["id"], "prod")["entitlements"] == [])
    check("grant twice: the same answer, no second row, no second audit row that records a change", put(O, bpath(bare["id"]), [WS, SQL]).status_code == 200 and len(rows(bare["id"])) == 2
          and changes("user.update", "bare@example.com") == 1)
    plan = rbac_admin.plan_entitlements(owner_p, bare["id"], [WS, SQL, CL])
    rbac_admin.apply_entitlements(owner_p, plan)
    rbac_admin.apply_entitlements(owner_p, plan)  # a stale plan applied again (two requests racing): the unique grant row absorbs it
    check("a plan applied twice writes one grant", sorted(names(bare["id"])) == sorted(ALL[:3]) and len(rows(bare["id"])) == 3)
    check("take away only what it granted: removing allow-cluster-create leaves the other two and their permissions exactly",
          put(O, bpath(bare["id"]), [WS, SQL]).status_code == 200 and names(bare["id"]) == [WS, SQL] and perms_of(bare["id"]) == {"catalog.read", "sql.execute", "warehouses.use"})

    # ---- union of roles and entitlements, and removal beside a role
    wh_role = roles.get("Warehouse user") or rbac_admin.create_role(owner_p, "Warehouse user 2", "check", ["warehouses.use"])["id"]
    mix, _ = person("mix@example.com", None, roles)
    settings_store.update_principal(mix["id"], "user", None, None, [wh_role], None)
    put(O, bpath(mix["id"]), [SQL])
    check("union: a role that gives warehouses.use plus the entitlement is exactly the permissions of both", perms_of(mix["id"]) == {"warehouses.use", "sql.execute"} and names(mix["id"]) == [SQL])
    put(O, bpath(mix["id"]), [])
    check("removing it takes away only sql.execute: warehouses.use stays with the role, and the entitlement is gone (its bundle is no longer whole)",
          perms_of(mix["id"]) == {"warehouses.use"} and names(mix["id"]) == [])
    put(O, bpath(mix["id"]), [SQL])
    settings_store.update_principal(mix["id"], "user", None, None, [], None)
    check("losing the role leaves the entitlement and what it grants; losing the entitlement then leaves nothing", perms_of(mix["id"]) == {"warehouses.use", "sql.execute"} and names(mix["id"]) == [SQL]
          and put(O, bpath(mix["id"]), []).status_code == 200 and perms_of(mix["id"]) == set())

    # ---- inherited: roles, groups, owner
    r = put(O, bpath(viewer["id"]), [])
    check("a role gives workspace-access to a Viewer: removing it is a 400 naming the role, nothing changes", r.status_code == 400 and "role Viewer" in r.json()["detail"] and names(viewer["id"]) == [WS])
    held = eff(viewer["id"])["entitlements"][0]
    check("... and it shows as inherited, not direct, from a role", held["inherited"] is True and held["direct"] is False and held["sources"][0] == {"kind": "role", "roles": [{"role": "Viewer", "via": []}]})
    check("granting what a role already gives is a no-op that stores nothing and records no change", put(O, bpath(viewer["id"]), [WS]).status_code == 200 and rows(viewer["id"]) == []
          and changes("user.update", "viewer1@example.com") == 0)
    put(O, bpath(viewer["id"]), [WS, SQL])
    held = {e["name"]: e for e in eff(viewer["id"])["entitlements"]}
    check("a Viewer given databricks-sql-access holds both, only the grant is direct", sorted(held) == sorted((WS, SQL)) and held[SQL]["direct"] and not held[WS]["direct"] and perms_of(viewer["id"]) == perms_of(owner_p["id"]) & set()
          | {"catalog.read", "warehouses.use", "secrets.read", "docintel.read", "sql.execute"})
    check("an administrator's four entitlements cannot be removed: a 400 that names the Admin role; the owner's names the owner",
          put(O, bpath(admin["id"]), [WS]).status_code == 400 and "role Admin" in put(O, bpath(admin["id"]), []).json()["detail"] and "workspace owner" in put(O, bpath(owner_p["id"]), []).json()["detail"])

    # ---- groups, nesting, deletion
    g = call(O, "POST", "/api/settings/groups", json={"name": "ent-parent", "entitlements": [CL]})
    gid = g.json()["id"]
    child = call(O, "POST", "/api/settings/groups", json={"name": "ent-child"}).json()["id"]
    call(O, "POST", f"/api/rbac/groups/{gid}/children", json={}) if False else rbac_admin.change_group_members(owner_p, gid, add=[child])
    member, _ = person("member1@example.com", None, roles)
    rbac_admin.change_group_members(owner_p, child, add=[member["id"]])
    held = next(e for e in eff(member["id"])["entitlements"] if e["name"] == CL)
    check("groups: create with entitlements (audited), members of a nested group hold it through the whole chain, shown as inherited from the group",
          g.status_code == 201 and newest("group.create", "ent-parent")["details"]["entitlements"] == [CL] and held["sources"][0]["kind"] == "group" and held["sources"][0]["via"] == ["ent-child", "ent-parent"]
          and held["direct"] is False and perms_of(member["id"]) == {"warehouses.manage"} and [e["name"] for e in rbac.entitlements_of(child, "dev")] == [CL])
    check("groups: a member cannot lose it by itself (400 naming the group); the group's own entitlements show on the group", put(O, bpath(member["id"]), []).status_code == 400
          and "ent-parent" in put(O, bpath(member["id"]), []).json()["detail"] and [e["name"] for e in call(O, "GET", f"/api/settings/groups/{gid}").json()["entitlements"]] == [CL])
    r = put(O, f"/api/settings/groups/{gid}", [CL, SQL])
    check("groups: PATCH adds one, twice changes nothing, one audit row records it", r.status_code == 200 and names(member["id"]) == [SQL, CL] and put(O, f"/api/settings/groups/{gid}", [SQL, CL]).status_code == 200
          and changes("group.update", "ent-parent") == 1 and recorded("group.update", "ent-parent")[0]["details"]["entitlements"] == {"from": [CL], "to": [SQL, CL]})
    put(O, f"/api/settings/groups/{gid}", [])
    check("groups: taking them from the group takes them from every member", names(member["id"]) == [] and perms_of(member["id"]) == set())
    put(O, f"/api/settings/groups/{gid}", [WS])
    check("a group's explicit grants go with the group when it is deleted", len(rbac_admin.list_assignments(principal_id=gid, role_id=rbac_schema.role_id_by_name(perms.ENTITLEMENTS[WS].role))) == 1
          and call(O, "DELETE", f"/api/settings/groups/{gid}").status_code == 200
          and not rbac_admin.list_assignments(principal_id=gid, role_id=rbac_schema.role_id_by_name(perms.ENTITLEMENTS[WS].role)) and names(member["id"]) == [])
    gone, _ = person("gone@example.com", None, roles)
    put(O, bpath(gone["id"]), [SQL, CL])
    call(O, "DELETE", bpath(gone["id"]))
    check("a deleted person's explicit grants go with them (no orphan rows)", rows(gone["id"]) == [])

    # ---- deny, deactivation, restricted workspaces
    dn, _ = person("denied1@example.com", None, roles)
    put(O, bpath(dn["id"]), [WS])
    deny_role = rbac_admin.create_role(owner_p, "No catalog", "deny", ["catalog.read"])["id"]
    deny = rbac_admin.create_assignment(owner_p, dn["id"], deny_role, "workspace", "dev", effect="deny")
    check("deny beats an entitlement: the permission is gone, the entitlement is not held, the grant is still stored", perms_of(dn["id"]) == set() and names(dn["id"]) == [] and len(rows(dn["id"])) == 1)
    check("... asking for the same set again changes nothing, and lifting the deny brings it back", put(O, bpath(dn["id"]), [WS]).status_code == 200 and changes("user.update", "denied1@example.com") == 1
          and rbac_admin.delete_assignment(owner_p, deny["id"]) and names(dn["id"]) == [WS])
    settings_store.update_principal(dn["id"], "user", None, False, None, None)
    check("a deactivated person holds nothing (no entitlements shown), the grant waits, reactivating restores it", names(dn["id"]) == [] and len(rows(dn["id"])) == 1
          and (settings_store.update_principal(dn["id"], "user", None, True, None, None) and names(dn["id"]) == [WS]))
    account_store.set_workspace_state("dev", restrict_access=True)
    outsider, _ = person("outsider@example.com", None, roles)
    check("a workspace restricted to assigned people: a person without any role or grant is kept out",
          access.workspace_allowed(settings_store.get_principal(outsider["id"]), "dev") is False)
    put(O, bpath(outsider["id"]), [WS])
    check("... an entitlement in that workspace is an assignment to it, so they are admitted, and kept out again when it goes",
          access.workspace_allowed(settings_store.get_principal(outsider["id"]), "dev") is True and put(O, bpath(outsider["id"]), []).status_code == 200
          and access.workspace_allowed(settings_store.get_principal(outsider["id"]), "dev") is False)
    account_store.set_workspace_state("dev", restrict_access=False)

    # ---- explain and effective access
    r = call(O, "GET", "/api/rbac/explain", params={"principal_id": bare["id"], "permission": "sql.execute"}).json()
    steps = [s for s in r["chain"] if s.get("entitlement")]
    check("explain: the grant is named an entitlement, with its scope and how it was assigned; the answer lists the entitlements held",
          r["allowed"] and steps and steps[0]["entitlement"] == SQL and steps[0]["text"].startswith(f"Entitlement {SQL} at workspace dev, assigned directly, grants sql.execute")
          and r["entitlements"] == [WS, SQL] and steps[0]["source"] == "entitlement")
    mem = call(O, "GET", "/api/rbac/explain", params={"principal_id": member["id"], "permission": "catalog.read"}).json()
    put(O, bpath(member["id"]), [])
    g2 = call(O, "POST", "/api/settings/groups", json={"name": "ent-team", "entitlements": [SQL], "members": [member["id"]]}).json()["id"]
    r = call(O, "GET", "/api/rbac/explain", params={"principal_id": member["id"], "permission": "sql.execute"}).json()
    check("explain: through a group it says which, and a person who lacks it gets no entitlement step", any("through group ent-team" in s["text"] and s["text"].startswith(f"Entitlement {SQL}") for s in r["chain"])
          and mem["allowed"] is False and not [s for s in mem["chain"] if s.get("entitlement")])
    check("effective access: lists the entitlements with their sources, and the explicit grant among the assignments that apply", any(a["entitlement"] == SQL and a["source"] == "entitlement" for a in eff(bare["id"])["assignments"])
          and [e["name"] for e in eff(bare["id"])["entitlements"]] == [WS, SQL])
    check("the access review lists the explicit grants (role Entitlement: x, source entitlement) so an auditor sees every way in",
          any(x["username"] == "bare@example.com" and x["source"] == "entitlement" and x["role"] == perms.ENTITLEMENTS[SQL].role for x in rbac_admin.access_report()))

    # ---- hidden roles are not roles
    hidden = rbac_schema.role_id_by_name(perms.ENTITLEMENTS[SQL].role)
    check("hidden roles: never in assignments lists unless asked for by role, never in a group's or person's roles, not exportable",
          not any(a["role_kind"] == "entitlement" for a in rbac_admin.list_assignments()) and any(a["role_kind"] == "entitlement" for a in rbac_admin.list_assignments(role_id=hidden))
          and not any(r["name"].startswith("Entitlement: ") for r in call(O, "GET", f"/api/settings/groups/{g2}").json()["roles"] + call(O, "GET", bpath(bare["id"])).json()["roles"])
          and not any(a["role"] in perms.ENTITLEMENT_OF_ROLE for a in rbac_admin.export_config()["assignments"]))
    check("hidden roles: they cannot be edited or deleted, handed out as a role, or named in a default-role list",
          call(O, "PATCH", f"/api/rbac/roles/{hidden}", json={"permissions": ["admin.manage"]}).status_code == 400 and call(O, "DELETE", f"/api/rbac/roles/{hidden}").status_code == 400
          and call(O, "POST", "/api/rbac/assignments", json={"principal_id": bare["id"], "role_id": hidden, "scope_type": "workspace", "scope_id": "dev"}).status_code == 400
          and call(O, "PATCH", bpath(bare["id"]), json={"roles": [hidden]}).status_code == 404 and perms.ENTITLEMENT_ROLE_KIND not in {r["kind"] for r in settings_store.list_roles()})
    before_rows = len(rows(bare["id"]))
    done = rbac_admin.import_config(owner_p, rbac_admin.export_config(), dry_run=False, prune=True)
    check("config as code: importing the exported configuration with prune removes no explicit grant", len(rows(bare["id"])) == before_rows and done is not None)

    # ---- who may
    n_denied = count("permission.denied")
    check("an Editor, Analyst and Viewer change no entitlement (403, audited), nothing is granted",
          all(put(c, bpath(bare["id"]), [WS]).status_code == 403 for c in (E, AN, V)) and count("permission.denied") >= n_denied + 3 and names(bare["id"]) == [WS, SQL])
    target, _ = person("target@example.com", None, roles)
    check("an identity manager who holds no catalog or SQL permission cannot hand out either (403, audited, nothing granted)",
          put(IM, bpath(target["id"]), [WS]).status_code == 403 and put(IM, bpath(target["id"]), [SQL]).status_code == 403 and names(target["id"]) == [] and count("permission.denied") >= n_denied + 5)
    check("an identity manager who holds catalog.read may hand out workspace-access, not databricks-sql-access, and cannot grant themselves what they lack",
          put(IMC, bpath(target["id"]), [WS]).status_code == 200 and names(target["id"]) == [WS] and put(IMC, bpath(target["id"]), [WS, SQL]).status_code == 403 and names(target["id"]) == [WS]
          and put(IMC, bpath(imc["id"]), [WS, SQL]).status_code == 403 and put(IMC, bpath(imc["id"]), [WS]).status_code == 200 and names(imc["id"]) == [WS])
    put(A, bpath(target["id"]), [WS, SQL, CL, POOL])
    check("an administrator hands out all four; the identity manager cannot take away what they do not hold, and the grant stays",
          names(target["id"]) == ALL and put(IMC, bpath(target["id"]), [WS, CL, POOL]).status_code == 403 and names(target["id"]) == ALL)
    check("a Security Admin (identity.manage, catalog.read) hands out workspace-access only", put(SA, bpath(bare["id"]), [WS, SQL, CL]).status_code == 403 and put(SA, bpath(bare["id"]), [WS, SQL]).status_code == 200)
    check("every refusal left the targets as they were", names(target["id"]) == ALL and names(bare["id"]) == [WS, SQL])

    # ---- tokens and SCIM
    call(O, "PUT", "/api/settings/token-policy", json={"allow_admin_scopes": True})

    def mint(for_person: str, scopes: list[str]) -> dict[str, str]:
        r = call(O, "POST", "/api/settings/tokens", json={"lifetime_days": 7, "principal_id": for_person, "scopes": scopes, "allow_admin_scopes": True})
        assert r.status_code == 201, r.text
        return {"Authorization": "Bearer " + r.json()["token"]}

    anon = TestClient(app)
    read_t, manage_t = mint(owner_p["id"], ["admin.read"]), mint(owner_p["id"], ["admin.manage"])
    admin_t = mint(admin["id"], ["admin.manage"])
    body = {"schemas": [PATCH_OP], "Operations": [{"op": "add", "path": "entitlements", "value": [{"value": WS}]}]}
    tid = settings_store.create_principal("user", "tokperson@example.com", "t", [], [])["id"]
    check("tokens: admin.read reads the entitlements of a person and cannot change them", anon.get(f"{SCIM}/Users/{tid}", headers=read_t).json()["entitlements"] == []
          and anon.patch(f"{SCIM}/Users/{tid}", headers=read_t, json=body).status_code == 403 and anon.patch(bpath(tid), headers=read_t, json={"entitlements": [WS]}).status_code == 403 and names(tid) == [])
    check("tokens: admin.manage grants them through SCIM and the settings route, audited with the token's owner as the actor",
          anon.patch(f"{SCIM}/Users/{tid}", headers=manage_t, json=body).status_code == 200 and names(tid) == [WS]
          and anon.patch(bpath(tid), headers=manage_t, json={"entitlements": [WS, SQL]}).status_code == 200 and names(tid) == [WS, SQL] and newest("user.update", "tokperson@example.com")["actor"] == owner_p["username"])
    tid2 = settings_store.create_principal("user", "tokperson2@example.com", "t2", [], [])["id"]
    check("tokens: an Admin's admin.manage token hands out all four through SCIM; an identity manager cannot even mint an admin.manage token (it needs an administrator owner), so no token reaches past its owner",
          anon.patch(f"{SCIM}/Users/{tid2}", headers=admin_t, json={"schemas": [PATCH_OP], "Operations": [{"op": "replace", "path": "entitlements", "value": [{"value": e} for e in ALL]}]}).status_code == 200
          and names(tid2) == ALL and call(IM, "POST", "/api/settings/tokens", json={"lifetime_days": 7, "scopes": ["admin.manage"], "allow_admin_scopes": True}).status_code in (400, 403))
    check("tokens: names are checked at the boundary (unknown, workspace-consume, not a list)", call(O, "PATCH", bpath(tid), json={"entitlements": ["nope"]}).status_code == 400
          and call(O, "PATCH", bpath(tid), json={"entitlements": [WS, "workspace-consume"]}).status_code == 400 and call(O, "PATCH", bpath(tid), json={"entitlements": "all"}).status_code == 422 and names(tid) == [WS, SQL])

    # ---- service principals
    sp = call(O, "POST", "/api/settings/service-principals", json={"username": "etl", "entitlements": [SQL]})
    spid = sp.json()["id"]
    check("service principals: create with an entitlement, patch it away, each audited once", sp.status_code == 201 and names(spid) == [SQL] and newest("service_principal.create", "etl")["details"]["entitlements"] == [SQL]
          and put(O, f"/api/settings/service-principals/{spid}", []).status_code == 200 and names(spid) == [] and newest("service_principal.update", "etl")["details"]["entitlements"] == {"from": [SQL], "to": []})
    r = call(O, "POST", "/api/settings/users", json={"username": "born@example.com", "entitlements": [WS, "nope"]})
    check("create with an unknown entitlement is a 400 and creates nobody", r.status_code == 400 and settings_store.principal_by_username("born@example.com") is None)
    r = call(IM, "POST", "/api/settings/users", json={"username": "born2@example.com", "entitlements": [SQL]})
    check("create with an entitlement the creator may not hand out is a 403 and creates nobody", r.status_code == 403 and settings_store.principal_by_username("born2@example.com") is None)

    # ---- a plain run: no named workspace, grants at account scope, no scoped token manages them
    del os.environ["LAKEHOUSE_ENV"]
    plain_p, _ = person("plain@example.com", None, roles)
    r = put(O, bpath(plain_p["id"]), [SQL])
    stored = rows(plain_p["id"])
    check("a plain run stores the grant at account scope and the person holds it", r.status_code == 200 and [a["scope_type"] for a in stored] == ["account"] and names(plain_p["id"], None) == [SQL]
          and rbac.entitlements_of(plain_p["id"])[0]["name"] == SQL)
    check("... and no scoped token can change it, even admin.manage (fails closed)", anon.patch(bpath(plain_p["id"]), headers=manage_t, json={"entitlements": [WS]}).status_code == 403
          and names(plain_p["id"], None) == [SQL] and put(O, bpath(plain_p["id"]), []).status_code == 200 and names(plain_p["id"], None) == [])
    os.environ["LAKEHOUSE_ENV"] = "dev"

    print()
    print(f"{passed} checks passed" if not failures else f"{len(failures)} failed, {passed} passed: " + "; ".join(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
