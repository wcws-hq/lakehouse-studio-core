#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the SCIM 2.0 API at /api/2.0/preview/scim/v2 (`app/routers/scim.py`). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_scim.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled. It checks that:

  shape          ListResponse (startIndex is 1 based, count, itemsPerPage, totalResults), sort, filters (eq ne co sw, and, or), attributes and excludedAttributes, the SCIM
                 error body (kept as it is by the Databricks error layer), application/scim+json, 409 on a duplicate, 204 on DELETE
  users          create, duplicate, PUT, PATCH (active, displayName, name parts, unstored profile attributes), deactivate and reactivate, delete, every write twice (the second
                 changes nothing and leaves no audit row), service principals the same way
  entitlements   workspace-access, databricks-sql-access, allow-cluster-create, allow-instance-pool-create on users, service principals and groups: derived from permissions, PATCH
                 add, remove (by filter, by list, all), replace and several operations, PUT and POST, one that a role or group gives cannot be removed (400 naming it), bounded by what the
                 actor holds (403, audited, nothing half done), a refused create leaves no user, tokens (admin.read reads, admin.manage writes), idempotent, one audit row per change
  groups         create with members, PATCH add and remove (path filters too) and replace, PUT, nesting, cycles, unknown members, rename, delete, every write twice
  authority      the same guards and audit events as the Settings pages: an Editor, Analyst or Viewer creates, edits and deletes nothing and is audited as denied, a group
                 owner changes only the members of their own group, an identity manager cannot add themselves to a group that holds an administrative role, the approval flow
                 for such a group (the request is sent, nobody approves their own, the owner is exempt), nobody deletes or deactivates the owner or themselves
  tokens         admin.read reads, admin.manage writes, a token without them is refused, /Me is open to every token, no token and a session without Origin are refused
  audit          user, service principal and group events carry the actor and the same action names as the form routes
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-scim-")
atexit.register(shutil.rmtree, HOME, True)  # registered before the app is imported, so it runs after the app's own exit hooks
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import passwords, rbac_admin, scopes, store  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import account as account_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
BASE = "/api/2.0/preview/scim/v2"
USER, GROUP, PATCH = ("urn:ietf:params:scim:schemas:core:2.0:User", "urn:ietf:params:scim:schemas:core:2.0:Group", "urn:ietf:params:scim:api:messages:2.0:PatchOp")
ERROR, LIST = "urn:ietf:params:scim:api:messages:2.0:Error", "urn:ietf:params:scim:api:messages:2.0:ListResponse"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str | None) -> tuple[dict, TestClient]:
    roles = [r["id"] for r in settings_store.list_roles() if r["name"] == role] if role else []
    p = settings_store.create_principal("user", username, username, roles, [])
    store.set_hash(p["id"], passwords.hash_password(PASSWORD))
    client = TestClient(app)
    r = client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return p, client


def call(c: TestClient, method: str, path: str, **kw):
    return c.request(method, path, headers={**ORIGIN, **kw.pop("headers", {})}, **kw)


def scim(c: TestClient, method: str, path: str, body=None, **kw):
    return call(c, method, BASE + path, **({"json": body} if body is not None else {}), **kw)


def ops(*operations: dict) -> dict:
    return {"schemas": [PATCH], "Operations": list(operations)}


def count(action: str, target: str | None = None) -> int:
    return settings_store.query_audit(None, action, target, 1, 0)["total"]


def exact(action: str, target: str) -> int:
    """Audit rows of `action` whose target is exactly `target` (`count` matches the text anywhere)."""
    return sum(1 for i in settings_store.query_audit(None, action, target, 500, 0)["items"] if i["target_name"] == target)


def is_error(r, status: int) -> bool:
    b = r.json()
    return r.status_code == status and b.get("schemas") == [ERROR] and b.get("status") == str(status) and "detail" in b and "error_code" not in b


def main() -> int:
    owner_p = settings_store.owner()
    store.set_hash(owner_p["id"], passwords.hash_password(PASSWORD))
    O = TestClient(app)
    assert O.post("/api/auth/login", headers=ORIGIN, json={"username": owner_p["username"], "password": PASSWORD}).status_code == 200
    admin_p, A = person("admin@example.com", "Admin")
    editor_p, E = person("editor@example.com", "Editor")
    editor2_p, E2 = person("editor2@example.com", "Editor")
    analyst_p, AN = person("analyst@example.com", "Analyst")
    viewer_p, V = person("viewer@example.com", "Viewer")
    viewer2_p, _ = person("viewer2@example.com", "Viewer")
    rbac_admin.create_role(owner_p, "Identity manager", "Manages people and groups, nothing else", ["identity.manage", "identity.read"])
    im_p, IM = person("idmgr@example.com", "Identity manager")
    anon = TestClient(app)
    anon.__enter__()

    # ---- shape
    r = scim(O, "GET", "/Me")
    check("Me: the caller's own User record", r.status_code == 200 and r.json()["userName"] == owner_p["username"] and r.json()["schemas"] == [USER] and r.headers["content-type"].startswith("application/scim+json"), r.text[:120])
    r = scim(O, "GET", "/Users")
    body = r.json()
    check("list: ListResponse with totalResults, startIndex 1, itemsPerPage and Resources",
          r.status_code == 200 and body["schemas"] == [LIST] and body["startIndex"] == 1 and body["totalResults"] == len(body["Resources"]) == body["itemsPerPage"] >= 7, r.text[:200])
    names = [u["userName"] for u in body["Resources"]]
    check("list: sorted by userName by default", names == sorted(names), str(names))
    page = scim(O, "GET", "/Users?startIndex=2&count=2").json()
    check("paging: startIndex is 1 based (2 is the second user), count caps the page, totalResults is the whole list",
          [u["userName"] for u in page["Resources"]] == names[1:3] and page["itemsPerPage"] == 2 and page["startIndex"] == 2 and page["totalResults"] == len(names), str(page)[:200])
    check("paging: startIndex 0 is 1, count 0 is an empty page, a negative count is an empty page, count above 100 is 100, beyond the end is empty",
          scim(O, "GET", "/Users?startIndex=0&count=1").json()["startIndex"] == 1 and scim(O, "GET", "/Users?count=0").json()["Resources"] == []
          and scim(O, "GET", "/Users?count=-3").json()["itemsPerPage"] == 0 and scim(O, "GET", "/Users?startIndex=999").json()["Resources"] == []
          and scim(O, "GET", "/Users?count=100000").json()["itemsPerPage"] == len(names))
    check("sort: descending", [u["userName"] for u in scim(O, "GET", "/Users?sortOrder=descending").json()["Resources"]] == names[::-1])
    check("sort: an attribute that is not sortable is a 400 invalidPath, a bad order is a 400", is_error(scim(O, "GET", "/Users?sortBy=password"), 400)
          and scim(O, "GET", "/Users?sortBy=password").json()["scimType"] == "invalidPath" and is_error(scim(O, "GET", "/Users?sortOrder=up"), 400))
    flt = lambda q: [u["userName"] for u in scim(O, "GET", "/Users", params={"filter": q}).json().get("Resources", [])]  # noqa: E731
    check("filter: eq is case insensitive, ne, co, sw", flt('userName eq "EDITOR@example.com"') == ["editor@example.com"] and "editor@example.com" not in flt('userName ne "editor@example.com"')
          and flt('userName co "dmgr"') == ["idmgr@example.com"] and flt('userName sw "viewer"') == ["viewer2@example.com", "viewer@example.com"])
    check("filter: and binds tighter than or", sorted(flt('userName sw "viewer" and userName ew "2@example.com" or userName eq "editor@example.com"')) == ["editor@example.com", "viewer2@example.com"])
    check("filter: active as a boolean literal", len(flt("active eq true")) == len(names) and flt("active eq false") == [])
    check("filter: an unknown attribute, parentheses, pr and more than 200 conditions are 400 invalidFilter",
          all(is_error(scim(O, "GET", "/Users", params={"filter": f}), 400) and scim(O, "GET", "/Users", params={"filter": f}).json()["scimType"] == "invalidFilter"
              for f in ("password eq 1", '(userName eq "a")', "userName pr", " or ".join(['userName eq "a"'] * 201))))
    one = scim(O, "GET", "/Users?attributes=userName&count=1").json()["Resources"][0]
    check("attributes keeps the named ones (and schemas, id); excludedAttributes drops", set(one) == {"schemas", "id", "userName"}
          and "groups" not in scim(O, "GET", "/Users?excludedAttributes=groups&count=1").json()["Resources"][0])
    check("a malformed number is a 400", is_error(scim(O, "GET", "/Users?startIndex=abc"), 400))

    # ---- users
    before_create = count("user.create")
    r = scim(O, "POST", "/Users", {"schemas": [USER], "userName": "Pat@Example.com", "displayName": "Pat", "active": True, "externalId": "x", "groups": [], "roles": [], "entitlements": []})
    pat = r.json()
    check("create user: 201, userName normalised, id, active, emails, entitlements derived from roles",
          r.status_code == 201 and pat["userName"] == "pat@example.com" and pat["active"] is True and pat["emails"][0]["value"] == "pat@example.com" and pat["entitlements"] == [] and pat["id"], r.text[:200])
    check("create user: audited as user.create", count("user.create") == before_create + 1)
    r = scim(O, "POST", "/Users", {"userName": "pat@example.com"})
    check("create user twice: 409 with scimType uniqueness and no second user", is_error(r, 409) and r.json()["scimType"] == "uniqueness" and count("user.create") == before_create + 1, r.text[:200])
    check("create user: userName required, must be an email, text only, active must be a boolean",
          all(is_error(scim(O, "POST", "/Users", b), 400) for b in ({}, {"userName": "nope"}, {"userName": 5}, {"userName": "a@example.com", "active": "maybe"}, {"userName": "b@example.com", "displayName": "x" * 101})))
    check("create user: a body that is not an object, not JSON, groups or roles with content or an unknown entitlement is a 400",
          all(is_error(r, 400) for r in (scim(O, "POST", "/Users", [1]), call(O, "POST", BASE + "/Users", content=b"{", headers={"content-type": "application/scim+json"}),
                                         scim(O, "POST", "/Users", {"userName": "c@example.com", "groups": [{"value": "x"}]}), scim(O, "POST", "/Users", {"userName": "c@example.com", "roles": [{"value": "x"}]}),
                                         scim(O, "POST", "/Users", {"userName": "c@example.com", "entitlements": [{"value": "nope"}]}))))
    check("create user: the application/scim+json content type is accepted", call(O, "POST", BASE + "/Users", content=json.dumps({"userName": "ct@example.com"}), headers={"content-type": "application/scim+json"}).status_code == 201)
    check("create user: inactive from the start", scim(O, "POST", "/Users", {"userName": "idle@example.com", "active": False}).json()["active"] is False)
    pid = pat["id"]
    check("get user", scim(O, "GET", f"/Users/{pid}").json()["userName"] == "pat@example.com")
    check("get unknown user: 404 in the SCIM shape", is_error(scim(O, "GET", "/Users/nope"), 404))
    updates = count("user.update")
    put = {"schemas": [USER], "userName": "pat@example.com", "displayName": "Pat Two", "active": True, "groups": [], "emails": [{"value": "other@example.com"}], "name": {"givenName": "Pat"}}
    r1 = scim(O, "PUT", f"/Users/{pid}", put)
    check("PUT user: displayName changes; userName and emails do not", r1.status_code == 200 and r1.json()["displayName"] == "Pat Two" and r1.json()["userName"] == "pat@example.com"
          and r1.json()["emails"][0]["value"] == "pat@example.com", r1.text[:200])
    r2 = scim(O, "PUT", f"/Users/{pid}", put)
    check("PUT user twice: same answer, one audit row", r2.status_code == 200 and r2.json() == r1.json() and count("user.update") == updates + 1)
    check("PUT user: a different groups list is a 400 (membership is the Group's members), the same list is fine",
          is_error(scim(O, "PUT", f"/Users/{pid}", {**put, "groups": [{"value": "g"}]}), 400) and scim(O, "PUT", f"/Users/{pid}", {**put, "groups": []}).status_code == 200)
    r = scim(O, "PATCH", f"/Users/{pid}", ops({"op": "replace", "path": "active", "value": [{"value": "false"}]}))
    check("PATCH active false (the form the Databricks documentation shows)", r.status_code == 200 and r.json()["active"] is False, r.text[:160])
    deactivated = count("user.update")
    r = scim(O, "PATCH", f"/Users/{pid}", ops({"op": "Replace", "path": "active", "value": "False"}))
    check("PATCH active False again (Microsoft Entra ID's spelling): still inactive, no new audit row", r.json()["active"] is False and count("user.update") == deactivated)
    check("deactivated: cannot sign in", TestClient(app).post("/api/auth/login", headers=ORIGIN, json={"username": "pat@example.com", "password": PASSWORD}).status_code == 401)
    check("PATCH without a path reactivates", scim(O, "PATCH", f"/Users/{pid}", ops({"op": "replace", "value": {"active": True}})).json()["active"] is True)
    check("PATCH name.givenName and name.familyName set the display name",
          scim(O, "PATCH", f"/Users/{pid}", ops({"op": "add", "path": "name.givenName", "value": "Patty"}, {"op": "add", "path": "name.familyName", "value": "Q"})).json()["displayName"] == "Patty Q")
    check("PATCH name as an object, then displayName wins over name parts",
          scim(O, "PATCH", f"/Users/{pid}", ops({"op": "replace", "path": "name", "value": {"givenName": "A", "familyName": "B"}})).json()["displayName"] == "A B"
          and scim(O, "PATCH", f"/Users/{pid}", ops({"op": "replace", "path": "displayName", "value": "Pat Z"}, {"op": "replace", "path": "name.givenName", "value": "Q"})).json()["displayName"] == "Pat Z")
    unchanged = count("user.update")
    check("PATCH unstored profile attributes (title, userName, emails, externalId, a department) change nothing and are accepted",
          scim(O, "PATCH", f"/Users/{pid}", ops({"op": "replace", "path": "title", "value": "x"}, {"op": "replace", "path": "userName", "value": "z@example.com"},
                                              {"op": "replace", "path": 'emails[type eq "work"].value', "value": "z@example.com"}, {"op": "replace", "path": "externalId", "value": "1"},
                                              {"op": "add", "path": "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User:department", "value": "d"})).status_code == 200
          and count("user.update") == unchanged)
    check("PATCH: a bad op, no Operations, a wrong schemas, an unsupported attribute, removing active are 400",
          all(is_error(r, 400) for r in (scim(O, "PATCH", f"/Users/{pid}", ops({"op": "move", "path": "active", "value": 1})), scim(O, "PATCH", f"/Users/{pid}", {"Operations": []}),
                                         scim(O, "PATCH", f"/Users/{pid}", {"schemas": ["x"], "Operations": [{"op": "add", "path": "active", "value": True}]}),
                                         scim(O, "PATCH", f"/Users/{pid}", ops({"op": "replace", "path": "password", "value": "x"})), scim(O, "PATCH", f"/Users/{pid}", ops({"op": "remove", "path": "active"})))))

    # ---- entitlements
    SQL, WS, CL, POOL = "databricks-sql-access", "workspace-access", "allow-cluster-create", "allow-instance-pool-create"
    ent_p, _ = person("ent@example.com", None)
    eid = ent_p["id"]
    names = lambda r: sorted(e["value"] for e in r.json()["entitlements"])  # noqa: E731
    held = lambda i, kind="Users": names(scim(O, "GET", f"/{kind}/{i}"))  # noqa: E731
    effective = lambda i: call(O, "GET", f"/api/rbac/effective/principal/{i}").json()  # noqa: E731
    add_e = lambda who, *n, kind="Users", c=O: scim(c, "PATCH", f"/{kind}/{who}", ops({"op": "add", "path": "entitlements", "value": [{"value": x} for x in n]}))  # noqa: E731
    del_e = lambda who, n, kind="Users", c=O: scim(c, "PATCH", f"/{kind}/{who}", ops({"op": "remove", "path": f'entitlements[value eq "{n}"]'}))  # noqa: E731
    check("entitlements: held when the person's permissions cover the bundle: a Viewer has workspace-access, an Editor also databricks-sql-access, an Admin all four, nobody with no role any",
          held(viewer_p["id"]) == [WS] and held(editor_p["id"]) == sorted((SQL, WS)) and held(admin_p["id"]) == sorted((WS, SQL, CL, POOL)) and held(eid) == [])
    n_up = count("user.update")
    r = add_e(eid, SQL, WS)
    row = settings_store.query_audit(None, "user.update", "ent@example.com", 1, 0)["items"][0]
    check("PATCH add entitlements: listed, the permissions of the bundles are all the person holds, no role shows, one audit row records the change",
          r.status_code == 200 and names(r) == sorted((SQL, WS)) and effective(eid)["permissions"] == ["catalog.read", "sql.execute", "warehouses.use"] and effective(eid)["roles"] == []
          and count("user.update") == n_up + 1 and row["details"]["entitlements"] == {"from": [], "to": [WS, SQL]} and row["actor"] == owner_p["username"], r.text[:200])
    check("PATCH add twice: the same answer and no second audit row", add_e(eid, SQL, WS).status_code == 200 and names(add_e(eid, WS)) == sorted((SQL, WS)) and count("user.update") == n_up + 1)
    r = del_e(eid, SQL)
    check("PATCH remove entitlements[value eq ...]: only what it granted goes, twice changes nothing", r.status_code == 200 and names(r) == [WS] and effective(eid)["permissions"] == ["catalog.read"]
          and del_e(eid, SQL).status_code == 200 and count("user.update") == n_up + 2)
    r = scim(O, "PATCH", f"/Users/{eid}", ops({"op": "replace", "path": "entitlements", "value": [{"value": CL}, {"value": SQL}]}))
    check("PATCH replace: exactly the listed entitlements afterwards", r.status_code == 200 and names(r) == sorted((CL, SQL)) and effective(eid)["permissions"] == ["sql.execute", "warehouses.manage", "warehouses.use"], r.text[:200])
    put = {"schemas": [USER], "userName": "ent@example.com", "active": True, "entitlements": [{"value": WS}, {"value": POOL}]}
    n_up = count("user.update")
    r = scim(O, "PUT", f"/Users/{eid}", put)
    check("PUT with entitlements replaces them; the same PUT again changes nothing and writes no audit row", r.status_code == 200 and names(r) == sorted((POOL, WS)) and scim(O, "PUT", f"/Users/{eid}", put).status_code == 200
          and count("user.update") == n_up + 1, r.text[:200])
    check("PUT with an empty or missing entitlements leaves them as they are (clients send an empty list on every sync)",
          names(scim(O, "PUT", f"/Users/{eid}", {**put, "entitlements": []})) == sorted((POOL, WS)) and names(scim(O, "PUT", f"/Users/{eid}", {k: v for k, v in put.items() if k != "entitlements"})) == sorted((POOL, WS))
          and count("user.update") == n_up + 1)
    r = scim(O, "PATCH", f"/Users/{eid}", ops({"op": "remove", "path": "entitlements"}))
    check("PATCH remove without a name takes away every explicit grant", r.status_code == 200 and names(r) == [] and effective(eid)["permissions"] == [])
    r = scim(O, "PATCH", f"/Users/{eid}", ops({"op": "add", "path": "entitlements", "value": [{"value": WS}]}, {"op": "add", "path": "entitlements", "value": [{"value": SQL}]}, {"op": "remove", "path": f'entitlements[value eq "{WS}"]'}))
    check("several operations on entitlements build on each other and are one change", r.status_code == 200 and names(r) == [SQL] and count("user.update") == n_up + 3)
    check("PATCH without a path takes entitlements too", names(scim(O, "PATCH", f"/Users/{eid}", ops({"op": "add", "value": {"entitlements": [{"value": WS}]}}))) == sorted((SQL, WS)))
    r = del_e(viewer_p["id"], WS)
    inherited = next(e for e in effective(viewer_p["id"])["entitlements"] if e["name"] == WS)
    check("one a role gives cannot be removed here: a 400 that names the role, nothing changes; adding it is a no-op that stores nothing",
          is_error(r, 400) and "Viewer" in r.json()["detail"] and held(viewer_p["id"]) == [WS] and add_e(viewer_p["id"], WS).status_code == 200 and inherited["direct"] is False and inherited["inherited"] is True
          and inherited["sources"][0]["kind"] == "role", r.text[:240])
    check("an unknown entitlement, workspace-consume (no counterpart here) and a non-list are 400; nothing is granted",
          all(is_error(x, 400) for x in (add_e(eid, "nope"), add_e(eid, "workspace-consume"), scim(O, "PATCH", f"/Users/{eid}", ops({"op": "add", "path": "entitlements", "value": 5}))))
          and held(eid) == sorted((SQL, WS)))
    r = scim(O, "POST", "/Users", {"userName": "born@example.com", "entitlements": [{"value": WS}, {"value": SQL}]})
    check("create user with entitlements: 201, listed, one user.create row", r.status_code == 201 and names(r) == sorted((SQL, WS)) and exact("user.create", "born@example.com") == 1, r.text[:200])
    secadmin_p, SA = person("secadmin@example.com", "Security Admin")
    ent2_p, _ = person("ent2@example.com", None)
    e2 = ent2_p["id"]
    denied = count("permission.denied")
    check("handing out is bounded by what the actor holds: an identity manager with no catalog or SQL access cannot grant either (403, audited, nothing granted), a Security Admin may grant workspace-access but not databricks-sql-access",
          is_error(add_e(e2, WS, c=IM), 403) and is_error(add_e(e2, SQL, c=SA), 403) and held(e2) == [] and count("permission.denied") >= denied + 2 and add_e(e2, WS, c=SA).status_code == 200 and held(e2) == [WS])
    check("a refused create leaves no user behind: an identity manager creating a user with databricks-sql-access is a 403 and the user is not there",
          is_error(scim(IM, "POST", "/Users", {"userName": "nohand@example.com", "entitlements": [{"value": SQL}]}), 403) and settings_store.principal_by_username("nohand@example.com") is None)
    check("an Editor, Analyst and Viewer grant and remove nothing", all(is_error(f(e2, WS, c=c), 403) for c in (E, AN, V) for f in (add_e, lambda w, n, c: del_e(w, n, c=c))) and held(e2) == [WS])
    check("an administrator grants all four; a Security Admin cannot take away what they do not hold (allow-instance-pool-create), and the grant stays",
          add_e(e2, SQL, CL, POOL, c=A).status_code == 200 and held(e2) == sorted((WS, SQL, CL, POOL)) and is_error(del_e(e2, POOL, c=SA), 403) and POOL in held(e2)
          and del_e(e2, POOL, c=A).status_code == 200 and POOL not in held(e2))
    account_store.assign("dev", pid, "check")
    deletes = count("user.delete")
    check("delete user: 204 and an empty body", (r := scim(O, "DELETE", f"/Users/{pid}")).status_code == 204 and r.content == b"")
    check("delete user: the person's workspace assignments go with them", account_store.workspaces_of(pid) == [])
    check("delete user twice: 404 in the SCIM shape, one audit row", is_error(scim(O, "DELETE", f"/Users/{pid}"), 404) and count("user.delete") == deletes + 1)
    check("a deleted user is gone from get and list", is_error(scim(O, "GET", f"/Users/{pid}"), 404) and "pat@example.com" not in [u["userName"] for u in scim(O, "GET", "/Users").json()["Resources"]])

    # ---- service principals
    r = scim(O, "POST", "/ServicePrincipals", {"displayName": "etl-bot", "active": True})
    sp = r.json()
    check("create service principal: 201, a stable applicationId, no userName", r.status_code == 201 and sp["schemas"] == ["urn:ietf:params:scim:schemas:core:2.0:ServicePrincipal"] and len(sp["applicationId"]) == 36 and "userName" not in sp, r.text[:200])
    check("create service principal twice: 409 uniqueness", is_error(r2 := scim(O, "POST", "/ServicePrincipals", {"displayName": "ETL-Bot"}), 409) and r2.json()["scimType"] == "uniqueness")
    check("create service principal: applicationId cannot be chosen, a blank name is refused", is_error(scim(O, "POST", "/ServicePrincipals", {"displayName": "x", "applicationId": "a"}), 400)
          and is_error(scim(O, "POST", "/ServicePrincipals", {"displayName": "  "}), 400))
    spid = sp["id"]
    check("service principals and users are separate: a user id is a 404 under /ServicePrincipals and the reverse",
          is_error(scim(O, "GET", f"/ServicePrincipals/{viewer_p['id']}"), 404) and is_error(scim(O, "GET", f"/Users/{spid}"), 404))
    check("service principal filter by displayName and applicationId", [x["id"] for x in scim(O, "GET", "/ServicePrincipals", params={"filter": 'displayName eq "etl-bot"'}).json()["Resources"]] == [spid]
          and [x["id"] for x in scim(O, "GET", "/ServicePrincipals", params={"filter": f'applicationId eq "{sp["applicationId"]}"'}).json()["Resources"]] == [spid])
    check("PATCH service principal inactive, twice; PUT renames", scim(O, "PATCH", f"/ServicePrincipals/{spid}", ops({"op": "replace", "path": "active", "value": False})).json()["active"] is False
          and scim(O, "PATCH", f"/ServicePrincipals/{spid}", ops({"op": "replace", "path": "active", "value": False})).json()["active"] is False
          and scim(O, "PUT", f"/ServicePrincipals/{spid}", {"displayName": "etl-bot-2", "active": True}).json()["displayName"] == "etl-bot-2")
    sp_up = count("service_principal.update")
    check("service principal entitlements: granted twice (one audit row), listed, removed twice (one more audit row)",
          held(spid, "ServicePrincipals") == [] and names(add_e(spid, SQL, kind="ServicePrincipals")) == [SQL] and names(add_e(spid, SQL, kind="ServicePrincipals")) == [SQL]
          and count("service_principal.update") == sp_up + 1 and names(del_e(spid, SQL, kind="ServicePrincipals")) == [] and names(del_e(spid, SQL, kind="ServicePrincipals")) == []
          and count("service_principal.update") == sp_up + 2)
    check("delete service principal: 204, again 404", scim(O, "DELETE", f"/ServicePrincipals/{spid}").status_code == 204 and is_error(scim(O, "DELETE", f"/ServicePrincipals/{spid}"), 404))
    check("service principal events are audited as service_principal.*", count("service_principal.create") >= 1 and count("service_principal.update") >= 2 and count("service_principal.delete") >= 1)

    # ---- groups
    created = count("group.create")
    r = scim(O, "POST", "/Groups", {"schemas": [GROUP], "displayName": "team-a", "externalId": "ext-1", "members": [{"value": viewer_p["id"]}]})
    g = r.json()
    gid = g["id"]
    check("create group: 201 with members, externalId, groups (parents) and $ref", r.status_code == 201 and g["externalId"] == "ext-1" and g["members"][0]["value"] == viewer_p["id"] and g["members"][0]["$ref"] == f"Users/{viewer_p['id']}"
          and g["groups"] == [] and count("group.create") == created + 1, r.text[:200])
    check("create group twice: 409 uniqueness (case insensitive)", is_error(r2 := scim(O, "POST", "/Groups", {"displayName": "TEAM-A"}), 409) and r2.json()["scimType"] == "uniqueness")
    check("create group: a blank name, a member that does not exist and a member that is not text are 400, and leave no group behind",
          all(is_error(scim(O, "POST", "/Groups", b), 400) for b in ({"displayName": ""}, {"displayName": "ghost", "members": [{"value": "nope"}]}, {"displayName": "ghost", "members": [{"x": 1}]}))
          and not [x for x in scim(O, "GET", "/Groups").json()["Resources"] if x["displayName"] == "ghost"])
    audits = count("group.members")
    add = ops({"op": "add", "path": "members", "value": [{"value": viewer2_p["id"]}, {"value": analyst_p["id"]}]})
    r = scim(O, "PATCH", f"/Groups/{gid}", add)
    check("PATCH add members", r.status_code == 200 and {m["value"] for m in r.json()["members"]} == {viewer_p["id"], viewer2_p["id"], analyst_p["id"]}, r.text[:200])
    check("PATCH add the same members again: unchanged, no audit row", scim(O, "PATCH", f"/Groups/{gid}", add).status_code == 200 and count("group.members") == audits + 1)
    r = scim(O, "PATCH", f"/Groups/{gid}", ops({"op": "remove", "path": f'members[value eq "{analyst_p["id"]}"]'}))
    check("PATCH remove with a path filter", {m["value"] for m in r.json()["members"]} == {viewer_p["id"], viewer2_p["id"]}, r.text[:200])
    r = scim(O, "PATCH", f"/Groups/{gid}", ops({"op": "remove", "path": "members", "value": [{"value": viewer2_p["id"]}]}))
    check("PATCH remove with values", {m["value"] for m in r.json()["members"]} == {viewer_p["id"]})
    removed = count("group.members")
    check("PATCH remove a member that is not in the group: unchanged, no audit row", scim(O, "PATCH", f"/Groups/{gid}", ops({"op": "remove", "path": f'members[value eq "{viewer2_p["id"]}"]'})).status_code == 200 and count("group.members") == removed)
    check("PATCH replace members", {m["value"] for m in scim(O, "PATCH", f"/Groups/{gid}", ops({"op": "replace", "path": "members", "value": [{"value": editor2_p["id"]}]})).json()["members"]} == {editor2_p["id"]})
    check("PATCH rename and externalId", scim(O, "PATCH", f"/Groups/{gid}", ops({"op": "replace", "path": "displayName", "value": "team-a2"}, {"op": "replace", "path": "externalId", "value": "ext-2"})).json()["displayName"] == "team-a2")
    put = {"schemas": [GROUP], "displayName": "team-a2", "externalId": "ext-2", "members": [{"value": viewer_p["id"]}, {"value": analyst_p["id"]}]}
    r1 = scim(O, "PUT", f"/Groups/{gid}", put)
    n = count("group.members")
    r2 = scim(O, "PUT", f"/Groups/{gid}", put)
    check("PUT group replaces the members; twice gives the same answer and no second audit row", r1.status_code == 200 and {m["value"] for m in r1.json()["members"]} == {viewer_p["id"], analyst_p["id"]}
          and r2.json() == r1.json() and count("group.members") == n)
    r = scim(O, "POST", "/Groups", {"displayName": "team-b", "members": [{"value": gid}]})
    gb = r.json()["id"]
    check("nesting: a group is a member of a group, shown as a member with a Groups $ref, and the child lists its parent",
          r.status_code == 201 and r.json()["members"][0]["$ref"] == f"Groups/{gid}" and scim(O, "GET", f"/Groups/{gid}").json()["groups"][0]["value"] == gb)
    check("nesting: a user's groups list the direct group", scim(O, "GET", f"/Users/{viewer_p['id']}").json()["groups"][0]["value"] == gid)
    check("nesting: a cycle and a group inside itself are 400", is_error(scim(O, "PATCH", f"/Groups/{gid}", ops({"op": "add", "path": "members", "value": [{"value": gb}]})), 400)
          and is_error(scim(O, "PATCH", f"/Groups/{gid}", ops({"op": "add", "path": "members", "value": [{"value": gid}]})), 400))
    check("group filter, sort and excludedAttributes", [x["displayName"] for x in scim(O, "GET", "/Groups", params={"filter": 'displayName sw "team"', "sortOrder": "descending"}).json()["Resources"]] == ["team-b", "team-a2"]
          and "members" not in scim(O, "GET", "/Groups?excludedAttributes=members").json()["Resources"][0])
    check("group: unsupported attributes in a PATCH and a Group that is not there", is_error(scim(O, "PATCH", f"/Groups/{gid}", ops({"op": "replace", "path": "roles", "value": []})), 400)
          and is_error(scim(O, "GET", "/Groups/nope"), 404) and is_error(scim(O, "PATCH", "/Groups/nope", add), 404))

    # ---- entitlements on groups
    r = scim(O, "POST", "/Groups", {"displayName": "ent-team", "entitlements": [{"value": WS}]})
    egid = r.json()["id"]
    member_p, _ = person("member@example.com", None)
    mid = member_p["id"]
    check("create group with entitlements: 201 and listed", r.status_code == 201 and names(r) == [WS], r.text[:200])
    scim(O, "PATCH", f"/Groups/{egid}", ops({"op": "add", "path": "members", "value": [{"value": mid}]}))
    mem = next(e for e in effective(mid)["entitlements"] if e["name"] == WS)
    check("members hold what their group holds, shown as coming from the group", held(mid) == [WS] and mem["direct"] is False and mem["sources"][0]["kind"] == "group" and mem["sources"][0]["via"] == ["ent-team"])
    r = del_e(mid, WS)
    check("one a group gives cannot be removed from a member: a 400 naming the group, nothing changes", is_error(r, 400) and "ent-team" in r.json()["detail"] and held(mid) == [WS], r.text[:200])
    g_up = count("group.update")
    r = add_e(egid, SQL, kind="Groups")
    row = settings_store.query_audit(None, "group.update", "ent-team", 1, 0)["items"][0]
    check("PATCH add on a group: listed, every member gets it, one audit row records it, twice changes nothing",
          r.status_code == 200 and names(r) == sorted((SQL, WS)) and held(mid) == sorted((SQL, WS)) and add_e(egid, SQL, kind="Groups").status_code == 200 and count("group.update") == g_up + 1
          and row["details"]["entitlements"] == {"from": [WS], "to": [WS, SQL]}, r.text[:200])
    r = del_e(egid, WS, kind="Groups")
    check("PATCH remove on a group takes it from members who have no other source, twice changes nothing",
          r.status_code == 200 and names(r) == [SQL] and held(mid) == [SQL] and del_e(egid, WS, kind="Groups").status_code == 200 and count("group.update") == g_up + 2)
    r = scim(O, "PUT", f"/Groups/{egid}", {"displayName": "ent-team", "members": [{"value": mid}], "entitlements": [{"value": CL}]})
    check("PUT a group with entitlements replaces them", r.status_code == 200 and names(r) == [CL] and held(mid) == [CL], r.text[:200])
    check("a group's entitlements are bounded by the actor: an identity manager cannot hand a group databricks-sql-access, an Editor changes nothing, and unknown names are 400",
          is_error(add_e(egid, SQL, kind="Groups", c=IM), 403) and is_error(add_e(egid, WS, kind="Groups", c=E), 403) and is_error(add_e(egid, "nope", kind="Groups"), 400) and held(egid, "Groups") == [CL])
    deleted = count("group.delete")
    check("delete group: 204, a nested group stays, again 404 with one audit row", scim(O, "DELETE", f"/Groups/{gb}").status_code == 204 and is_error(scim(O, "DELETE", f"/Groups/{gb}"), 404)
          and count("group.delete") == deleted + 1 and scim(O, "GET", f"/Groups/{gid}").status_code == 200)

    # ---- who may: Editor, Analyst, Viewer
    for who, c in (("editor", E), ("analyst", AN), ("viewer", V)):
        denied = count("permission.denied")
        check(f"{who}: lists, reads other people, creates, replaces, patches and deletes nothing; each refusal is a SCIM 403",
              all(is_error(r, 403) for r in (scim(c, "GET", "/Users"), scim(c, "GET", "/Groups"), scim(c, "GET", "/ServicePrincipals"), scim(c, "GET", f"/Users/{owner_p['id']}"), scim(c, "POST", "/Users", {"userName": f"x-{who}@example.com"}),
                                             scim(c, "POST", "/ServicePrincipals", {"displayName": f"x-{who}"}), scim(c, "POST", "/Groups", {"displayName": f"x-{who}"}), scim(c, "PUT", f"/Users/{viewer2_p['id']}", {"displayName": "h"}),
                                             scim(c, "PATCH", f"/Users/{owner_p['id']}", ops({"op": "replace", "path": "active", "value": False})), scim(c, "DELETE", f"/Users/{viewer2_p['id']}"),
                                             scim(c, "DELETE", f"/Groups/{gid}"), scim(c, "PATCH", f"/Groups/{gid}", ops({"op": "replace", "path": "displayName", "value": "h"})),
                                             scim(c, "PATCH", "/Groups/nope", add))), "")
        check(f"{who}: refusals are audited as permission.denied", count("permission.denied") >= denied + 13)
        me = scim(c, "GET", "/Me")
        check(f"{who}: reads their own record through /Me and /Users/<own id>", me.status_code == 200 and scim(c, "GET", f"/Users/{me.json()['id']}").status_code == 200)
    check("nothing the Editor, Analyst or Viewer tried exists", not any(u["userName"].startswith("x-") for u in scim(O, "GET", "/Users").json()["Resources"]))

    # ---- group owners
    r = call(O, "PUT", f"/api/rbac/groups/{gid}/owners", json={"owners": [editor_p["id"]]})
    check("setup: an Editor owns team-a2", r.status_code == 200, r.text[:160])
    check("a group owner reads their group and changes its members only (PATCH add and remove), twice",
          scim(E, "GET", f"/Groups/{gid}").status_code == 200 and scim(E, "PATCH", f"/Groups/{gid}", add).status_code == 200 and scim(E, "PATCH", f"/Groups/{gid}", add).status_code == 200
          and scim(E, "PATCH", f"/Groups/{gid}", ops({"op": "remove", "path": "members", "value": [{"value": viewer2_p["id"]}]})).status_code == 200)
    check("a group owner cannot rename, replace or delete the group, create groups, list groups or touch a group they do not own",
          all(is_error(r, 403) for r in (scim(E, "PATCH", f"/Groups/{gid}", ops({"op": "replace", "path": "displayName", "value": "mine"})), scim(E, "PUT", f"/Groups/{gid}", put), scim(E, "DELETE", f"/Groups/{gid}"),
                                         scim(E, "POST", "/Groups", {"displayName": "mine"}), scim(E, "GET", "/Groups")))
          and is_error(scim(E2, "PATCH", f"/Groups/{gid}", add), 403) and is_error(scim(E2, "GET", f"/Groups/{gid}"), 403))

    # ---- administrative groups
    roles = {r["name"]: r["id"] for r in settings_store.list_roles()}
    r = scim(O, "POST", "/Groups", {"displayName": "ops-admins"})
    ag = r.json()["id"]
    check("setup: ops-admins holds the Admin role", call(O, "POST", "/api/rbac/assignments", json={"principal_id": ag, "role_id": roles["Admin"], "scope_type": "account"}).status_code == 201)
    check("setup: the Editor owns ops-admins", call(O, "PUT", f"/api/rbac/groups/{ag}/owners", json={"owners": [editor_p["id"]]}).status_code == 200)
    join = lambda c, who: scim(c, "PATCH", f"/Groups/{ag}", ops({"op": "add", "path": "members", "value": [{"value": who}]}))  # noqa: E731
    check("an owner who holds less cannot add themselves or anyone to a group that holds more", is_error(join(E, editor_p["id"]), 403) and is_error(join(E, viewer_p["id"]), 403))
    check("an identity manager cannot add themselves (or anyone) to a group that holds permissions they lack", is_error(join(IM, im_p["id"]), 403) and is_error(join(IM, viewer_p["id"]), 403))
    check("an identity manager cannot nest a group under it either, nor change what a user form would refuse",
          is_error(scim(IM, "PATCH", f"/Groups/{ag}", ops({"op": "add", "path": "members", "value": [{"value": gid}]})), 403)
          and call(IM, "PATCH", f"/api/settings/users/{im_p['id']}", json={"groups": [ag]}).status_code == 403)
    check("an administrator adds to it straight away while approval is off, and removes again", join(A, viewer2_p["id"]).status_code == 200
          and scim(A, "PATCH", f"/Groups/{ag}", ops({"op": "remove", "path": "members", "value": [{"value": viewer2_p["id"]}]})).status_code == 200)
    check("approval on", call(O, "PUT", "/api/rbac/settings", json={"require_admin_approval": True}).status_code == 200)
    r = join(A, viewer2_p["id"])
    pending = call(O, "GET", "/api/rbac/approvals", params={"status": "pending"}).json()
    mine = [a for a in pending if a["payload"].get("group_id") == ag and viewer2_p["id"] in a["payload"].get("add", [])]
    check("with approval on an administrator's add is a 409 that names the approval, and nobody is added", is_error(r, 409) and len(mine) == 1 and mine[0]["id"] in r.json()["detail"]
          and viewer2_p["id"] not in [m["value"] for m in scim(O, "GET", f"/Groups/{ag}").json()["members"]], r.text[:240])
    again = join(A, viewer2_p["id"])
    check("the same request twice does not queue a second approval", is_error(again, 409) and len([a for a in call(O, "GET", "/api/rbac/approvals", params={"status": "pending"}).json()
                                                                                             if a["payload"].get("group_id") == ag and viewer2_p["id"] in a["payload"].get("add", [])]) == 1)
    own = join(A, admin_p["id"])
    check("an administrator adding themselves is a request too (no add without a second administrator)", is_error(own, 409) and any(
        admin_p["id"] in a["payload"].get("add", []) for a in call(O, "GET", "/api/rbac/approvals", params={"status": "pending"}).json())
          and admin_p["id"] not in [m["value"] for m in scim(O, "GET", f"/Groups/{ag}").json()["members"]])
    check("nobody approves their own request", call(A, "POST", f"/api/rbac/approvals/{mine[0]['id']}/decision", json={"approve": True}).status_code == 403)
    check("another administrator approves it and the member is then in the group", call(O, "POST", f"/api/rbac/approvals/{mine[0]['id']}/decision", json={"approve": True}).status_code == 200
          and viewer2_p["id"] in [m["value"] for m in scim(O, "GET", f"/Groups/{ag}").json()["members"]])
    check("the owner is exempt from approval, as for assignments", join(O, viewer_p["id"]).status_code == 200)
    admin2_p, A2 = person("admin2@example.com", "Admin")
    r = join(A2, analyst_p["id"])
    stale = next(a for a in call(O, "GET", "/api/rbac/approvals", params={"status": "pending"}).json() if analyst_p["id"] in a["payload"].get("add", []))
    admin2_held = call(O, "GET", "/api/rbac/assignments", params={"principal_id": admin2_p["id"]}).json()
    check("setup: a second request waits, then its requester loses the Admin role", is_error(r, 409) and admin2_held and all(call(O, "DELETE", f"/api/rbac/assignments/{a['id']}").status_code == 200 for a in admin2_held))
    r = call(O, "POST", f"/api/rbac/approvals/{stale['id']}/decision", json={"approve": True})
    check("approving a request the requester may no longer make is refused, nobody is added and the request stays pending",
          r.status_code == 403 and analyst_p["id"] not in [m["value"] for m in scim(O, "GET", f"/Groups/{ag}").json()["members"]]
          and next(a for a in call(O, "GET", "/api/rbac/approvals").json() if a["id"] == stale["id"])["status"] == "pending", r.text[:200])
    check("rejecting it closes it", call(O, "POST", f"/api/rbac/approvals/{stale['id']}/decision", json={"approve": False}).json()["status"] == "rejected")
    check("approval off again", call(O, "PUT", "/api/rbac/settings", json={"require_admin_approval": False}).status_code == 200)

    # ---- last administrator, owner, yourself
    check("nobody deletes or deactivates the owner (even an administrator or an identity manager)",
          all(is_error(r, 409) for r in (scim(A, "DELETE", f"/Users/{owner_p['id']}"), scim(IM, "DELETE", f"/Users/{owner_p['id']}"),
                                         scim(A, "PATCH", f"/Users/{owner_p['id']}", ops({"op": "replace", "path": "active", "value": False})), scim(O, "DELETE", f"/Users/{owner_p['id']}"))))
    check("nobody renames the owner but the owner", is_error(scim(A, "PUT", f"/Users/{owner_p['id']}", {"displayName": "hax"}), 403) and scim(O, "PUT", f"/Users/{owner_p['id']}", {"displayName": "Owner"}).status_code == 200)
    check("nobody deletes or deactivates themselves", is_error(scim(A, "DELETE", f"/Users/{admin_p['id']}"), 409) and is_error(scim(A, "PATCH", f"/Users/{admin_p['id']}", ops({"op": "replace", "path": "active", "value": False})), 409))
    check("the owner is untouched after all of it", scim(O, "GET", f"/Users/{owner_p['id']}").json()["active"] is True and scim(O, "GET", "/Me").json()["userName"] == owner_p["username"])

    # ---- same events as the form routes
    form_before = count("user.create")
    call(O, "POST", "/api/settings/users", json={"username": "form@example.com", "display_name": "Form"})
    scim(O, "POST", "/Users", {"userName": "viaform@example.com", "displayName": "Via"})
    check("audit: a user made through SCIM and one made through the form both write user.create with the actor", exact("user.create", "form@example.com") == 1 and exact("user.create", "viaform@example.com") == 1
          and count("user.create") >= form_before + 2 and settings_store.query_audit(owner_p["username"], "user.create", "viaform@example.com", 1, 0)["total"] == 1)
    check("audit: group members, rename and delete use group.members, group.update, group.delete", count("group.members") > 0 and count("group.update") > 0 and count("group.delete") > 0)

    # ---- tokens
    check("token policy: admin scopes allowed", call(O, "PUT", "/api/settings/token-policy", json={"allow_admin_scopes": True}).status_code == 200)

    def mint(**body) -> dict[str, str]:
        r = call(O, "POST", "/api/settings/tokens", json={"lifetime_days": 7, **body})
        assert r.status_code == 201, r.text
        return {"Authorization": "Bearer " + r.json()["token"]}

    read, manage, sql = mint(scopes=["admin.read"], allow_admin_scopes=True), mint(scopes=["admin.manage"], allow_admin_scopes=True), mint(scopes=["sql.read"])
    check("admin.read token: reads users and groups, writes nothing", anon.get(BASE + "/Users?count=1", headers=read).status_code == 200 and anon.get(BASE + "/Groups", headers=read).status_code == 200
          and anon.post(BASE + "/Users", headers=read, json={"userName": "t1@example.com"}).status_code == 403 and anon.delete(BASE + f"/Groups/{gid}", headers=read).status_code == 403)
    r = anon.post(BASE + "/Users", headers=manage, json={"userName": "t2@example.com"})
    check("admin.manage token: creates a user (audited with the token's owner as actor)", r.status_code == 201 and exact("user.create", "t2@example.com") == 1, r.text[:160])
    ent_t = scim(O, "POST", "/Users", {"userName": "tok-ent@example.com"}).json()["id"]
    grant_body = ops({"op": "add", "path": "entitlements", "value": [{"value": "workspace-access"}]})
    check("tokens: admin.read reads entitlements and cannot change them; in a plain run (no named workspace) grants are stored at account scope, which no scoped token manages, so admin.manage is refused too "
          "(403, nothing granted: fails closed; a workspace process accepts it, see check_entitlements.py)",
          anon.get(BASE + f"/Users/{ent_t}", headers=read).json()["entitlements"] == [] and anon.patch(BASE + f"/Users/{ent_t}", headers=read, json=grant_body).status_code == 403
          and anon.patch(BASE + f"/Users/{ent_t}", headers=manage, json=grant_body).status_code == 403 and held(ent_t) == [] and add_e(ent_t, "workspace-access").status_code == 200)
    check("a token with other scopes reads and writes nothing here, but /Me answers", anon.get(BASE + "/Users", headers=sql).status_code == 403 and anon.post(BASE + "/Users", headers=sql, json={"userName": "t3@example.com"}).status_code == 403
          and anon.get(BASE + "/Me", headers=sql).status_code == 200 and anon.get(BASE + "/Me", headers=sql).json()["userName"] == owner_p["username"])
    check("a token cannot write /Me or anything else under it", anon.patch(BASE + "/Me", headers=manage, json=ops()).status_code in (403, 404, 405))
    check("no credential is a 401", anon.get(BASE + "/Users").status_code == 401 and anon.get(BASE + "/Me").status_code == 401)
    check("a bad token is a 401", anon.get(BASE + "/Users", headers={"Authorization": "Bearer lks_nope"}).status_code == 401)
    r = call(E, "POST", "/api/settings/tokens", json={"lifetime_days": 7, "scopes": ["sql.read"]})
    eh = {"Authorization": "Bearer " + r.json()["token"]} if r.status_code == 201 else {}
    check("an Editor's token cannot list or create people either", anon.get(BASE + "/Users", headers=eh).status_code == 403 and anon.post(BASE + "/Users", headers=eh, json={"userName": "t4@example.com"}).status_code == 403)
    check("scope rules: reading needs admin.read, writing admin.manage, /Me needs none", scopes.route_needs("GET", BASE + "/Users") == ("admin.read",) and scopes.route_needs("DELETE", BASE + "/Groups/x") == ("admin.manage",)
          and scopes.route_needs("GET", BASE + "/Me") == () and scopes.route_needs("PATCH", BASE + "/Users/x") == ("admin.manage",))

    # ---- browser safety and error bodies
    plain = TestClient(app)
    assert plain.post("/api/auth/login", headers=ORIGIN, json={"username": owner_p["username"], "password": PASSWORD}).status_code == 200
    check("a session without a trusted Origin cannot write (cross-site request protection)", plain.post(BASE + "/Users", json={"userName": "csrf@example.com"}).status_code == 403
          and plain.post(BASE + "/Users", headers={"Origin": "http://evil.example"}, json={"userName": "csrf@example.com"}).status_code == 403
          and "csrf@example.com" not in [u["userName"] for u in scim(O, "GET", "/Users").json()["Resources"]])
    notscim = call(O, "GET", "/api/settings/users/nope")
    check("the Databricks error layer adds error_code to other routes and leaves SCIM errors as they are", notscim.status_code == 404 and "error_code" in notscim.json() and is_error(scim(O, "GET", "/Users/nope"), 404))
    check("the OpenAPI document lists the SCIM operations", {p for p in app.openapi()["paths"] if p.startswith(BASE)} == {f"{BASE}/{x}" for x in ("Users", "Users/{pid}", "ServicePrincipals", "ServicePrincipals/{pid}", "Groups", "Groups/{gid}", "Me")})

    print()
    print(f"{len(failures)} failed" if failures else "all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
