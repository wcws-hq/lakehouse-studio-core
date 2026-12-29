#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the account SCIM API at /api/2.1/accounts/{account_id}/scim/v2 and /api/2.0/accounts/{account_id}/scim/v2 (`app/account/api_scim.py`, served by the
control plane). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_scim_account.py

Part 1 runs the control-plane app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled. Part 2 starts a real launcher (free ports,
a throwaway home) and calls the API through the proxy with API tokens, the way an identity provider does. It checks that:

  account       the account id is a UUID kept once; any other id is a 404 for an account admin and a 403 for everyone else
  shape         ListResponse, startIndex, count (at most 100 under 2.1, up to 10000 under 2.0), sort, filters, attributes, excludedAttributes, the SCIM error body, content type
  users         create (nothing assigned to a workspace), duplicate, PUT, PATCH (active, displayName, name parts, unstored attributes), roles account_admin through POST, PUT and PATCH,
                deactivate and reactivate, delete (assignments go with the user), entitlements refused, every write twice (the second changes nothing, leaves no audit row)
  service       create, applicationId, filters, PATCH, delete; the Account Admin role of a service principal is shown and cannot be written
   principals
  groups        create with members, PATCH add, remove and replace, PUT, rename, externalId, nesting and cycles, unknown members, approval for an administrative group, delete
  audit         every change writes the account console's own entries (user.create, user.update, account_admin.grant, group.update, ...) with the actor
  who may       an account admin (the owner, anyone with the Account Admin role, a service principal holding it); Editor, Analyst, Viewer, an identity manager and a workspace
                administrator are refused with a SCIM 403 and an audited permission.denied; nobody is a 401
  owner         the owner cannot be deleted, deactivated or lose the account admin role; nobody deletes or deactivates themselves; only the owner touches another account admin
  tokens        a Read-only token and a token with other scopes are refused with token_scope, admin.read reads only, admin.manage changes people and groups but never what only an
                account admin may touch, a scoped token of someone who is not an account admin is refused, an all-permissions token acts as its owner
  hostile       control characters, over-long values, odd filters, 101 operations, bodies that are not objects, ids made of path pieces
  proxy         through a real launcher: a bearer token reaches the API on both versions, the workspace SCIM API still answers, a wrong account id, no credential and a Viewer are refused
"""
import atexit
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-scimacct-")
atexit.register(shutil.rmtree, HOME, True)  # registered before the app is imported, so it runs after the app's own exit hooks
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.account import access  # noqa: E402
from app.auth import passwords, rbac, rbac_admin, scopes, store  # noqa: E402
from app.env import control_api  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import account as account_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
USER, GROUP, PATCH = ("urn:ietf:params:scim:schemas:core:2.0:User", "urn:ietf:params:scim:schemas:core:2.0:Group", "urn:ietf:params:scim:api:messages:2.0:PatchOp")
ERROR, LIST = "urn:ietf:params:scim:api:messages:2.0:Error", "urn:ietf:params:scim:api:messages:2.0:ListResponse"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def ops(*operations: dict) -> dict:
    return {"schemas": [PATCH], "Operations": list(operations)}


def is_error(r: Any, status: int) -> bool:
    b = r.json()
    return r.status_code == status and b.get("schemas") == [ERROR] and b.get("status") == str(status) and "detail" in b and "error_code" not in b


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ================================================================================================================================ part 1: in process

def audit_rows(action: str, target: str | None = None) -> list[dict[str, Any]]:
    """Rows of the ACCOUNT audit trail (the console's own: `control/account.sqlite`) of this action, for this target id when given."""
    return [r for r in account_store.list_audit(100000) if r["action"] == action and (target is None or r["target"] == target)]


def in_process() -> None:
    owner_p = settings_store.owner()
    store.set_hash(owner_p["id"], passwords.hash_password(PASSWORD))
    O = TestClient(app, raise_server_exceptions=False)
    assert O.post("/api/auth/login", headers=ORIGIN, json={"username": owner_p["username"], "password": PASSWORD}).status_code == 200
    roles = {r["name"]: r["id"] for r in settings_store.list_roles()}
    rbac_admin.create_role(owner_p, "Identity manager", "Manages people and groups, nothing else", ["identity.manage", "identity.read"])
    roles = {r["name"]: r["id"] for r in settings_store.list_roles()}

    def console(session: TestClient) -> TestClient:
        c = TestClient(control_api.api, raise_server_exceptions=False)  # the account API is served by the control plane; the session is the person's own
        c.cookies.update(session.cookies)
        return c

    def person(username: str, role: str | None, account_admin: bool = False) -> tuple[dict[str, Any], TestClient, TestClient]:
        p = settings_store.create_principal("user", username, username, [roles[role]] if role else [], [])
        store.set_hash(p["id"], passwords.hash_password(PASSWORD))
        if account_admin:
            rbac_admin.set_account_admin(owner_p, p["id"], True)
        main = TestClient(app, raise_server_exceptions=False)
        assert main.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD}).status_code == 200
        return p, console(main), main

    OC = console(O)
    acct_p, AC, _ = person("acct@example.com", "Viewer", account_admin=True)
    acct2_p, AC2, _ = person("acct2@example.com", "Viewer", account_admin=True)
    acctadm_p, ACADM, ACADM_MAIN = person("acctadm@example.com", "Admin", account_admin=True)  # a workspace administrator who is also an account admin
    admin_p, AD, AD_MAIN = person("admin@example.com", "Admin")  # a workspace administrator, not an account admin
    editor_p, ED, _ = person("editor@example.com", "Editor")
    analyst_p, ANA, _ = person("analyst@example.com", "Analyst")
    viewer_p, VW, _ = person("viewer@example.com", "Viewer")
    viewer2_p, _, _ = person("viewer2@example.com", "Viewer")
    im_p, IM, _ = person("idmgr@example.com", "Identity manager")
    nobody_p, NB, _ = person("nobody@example.com", None)
    anon = TestClient(control_api.api, raise_server_exceptions=False)
    ID = account_store.account_id()
    B21, B20 = f"/api/2.1/accounts/{ID}/scim/v2", f"/api/2.0/accounts/{ID}/scim/v2"

    def call(c: TestClient, method: str, path: str, **kw: Any):
        return c.request(method, path, headers={**ORIGIN, **kw.pop("headers", {})}, **kw)

    def S(c: TestClient, method: str, path: str, body: Any = None, base: str = B21, **kw: Any):
        return call(c, method, base + path, **({"json": body} if body is not None else {}), **kw)

    def mint(session: TestClient, **body: Any) -> dict[str, str]:
        r = session.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 7, **body})
        assert r.status_code == 201, r.text
        return bearer(r.json()["token"])

    # ---- the account
    check("account: the id is a UUID, the same every time, and shown by the settings route", len(ID) == 36 and ID == account_store.account_id() == call(OC, "GET", "/api/account/settings").json()["account_id"])
    check("account: the id cannot be set through the account settings", call(OC, "PUT", "/api/account/settings", json={"account_id": "x"}).status_code == 422 and account_store.account_id() == ID)
    r = S(OC, "GET", "/Users", base=f"/api/2.1/accounts/{ID.upper()}/scim/v2")
    check("account: another id (even this one in capitals) is a 404 in the SCIM shape for an account admin, on both versions",
          is_error(r, 404) and all(is_error(S(OC, "GET", "/Users", base=f"/api/{v}/accounts/{bad}/scim/v2"), 404) for v in ("2.0", "2.1") for bad in ("x", ID + "x", "00000000-0000-0000-0000-000000000000", "default")))
    check("account: a wrong id is a 404 for every method and resource, and writes nothing",
          all(is_error(S(OC, m, p, {"userName": "w@example.com", "displayName": "w"} if m in ("POST", "PUT") else ops({"op": "replace", "path": "active", "value": False}) if m == "PATCH" else None, base="/api/2.1/accounts/x/scim/v2"), 404)
              for m, p in (("GET", "/Users"), ("POST", "/Users"), ("GET", "/Users/abc"), ("PUT", "/Users/abc"), ("PATCH", "/Users/abc"), ("DELETE", "/Users/abc"), ("GET", "/Groups"), ("POST", "/Groups"),
                           ("PATCH", "/Groups/abc"), ("DELETE", "/Groups/abc"), ("GET", "/ServicePrincipals"), ("POST", "/ServicePrincipals"), ("DELETE", "/ServicePrincipals/abc")))
          and settings_store.principal_by_username("w@example.com") is None)
    check("account: someone who is not an account admin learns nothing about the id: a wrong id is 403 for them too", is_error(S(VW, "GET", "/Users", base="/api/2.1/accounts/x/scim/v2"), 403))

    # ---- shape
    r = S(OC, "GET", "/Users")
    body = r.json()
    check("list: ListResponse with totalResults, startIndex 1, itemsPerPage and Resources, as application/scim+json",
          r.status_code == 200 and body["schemas"] == [LIST] and body["startIndex"] == 1 and body["totalResults"] == len(body["Resources"]) == body["itemsPerPage"] >= 10
          and r.headers["content-type"].startswith("application/scim+json"), r.text[:200])
    names = [u["userName"] for u in body["Resources"]]
    check("list: sorted by userName by default; users carry no entitlements (a workspace attribute) and the owner holds the account_admin role",
          names == sorted(names) and all("entitlements" not in u for u in body["Resources"])
          and next(u for u in body["Resources"] if u["id"] == owner_p["id"]).get("roles") == [{"value": "account_admin"}]
          and "roles" not in next(u for u in body["Resources"] if u["id"] == viewer_p["id"]))
    page = S(OC, "GET", "/Users?startIndex=2&count=2").json()
    check("paging: startIndex is 1 based, count caps the page, totalResults is the whole list",
          [u["userName"] for u in page["Resources"]] == names[1:3] and page["itemsPerPage"] == 2 and page["startIndex"] == 2 and page["totalResults"] == len(names))
    check("paging: startIndex 0 is 1, count 0 and a negative count are empty pages, beyond the end is empty",
          S(OC, "GET", "/Users?startIndex=0&count=1").json()["startIndex"] == 1 and S(OC, "GET", "/Users?count=0").json()["Resources"] == [] and S(OC, "GET", "/Users?count=-3").json()["itemsPerPage"] == 0
          and S(OC, "GET", "/Users?startIndex=9999").json()["Resources"] == [])
    check("sort: descending; an attribute that is not sortable and a bad order are 400", [u["userName"] for u in S(OC, "GET", "/Users?sortOrder=descending").json()["Resources"]] == names[::-1]
          and is_error(S(OC, "GET", "/Users?sortBy=password"), 400) and S(OC, "GET", "/Users?sortBy=password").json()["scimType"] == "invalidPath" and is_error(S(OC, "GET", "/Users?sortOrder=up"), 400))
    flt = lambda q, base=B21: [u["userName"] for u in S(OC, "GET", "/Users", params={"filter": q}, base=base).json().get("Resources", [])]  # noqa: E731
    check("filter: eq is case insensitive, ne, co, sw, ew, and binds tighter than or, active as a boolean",
          flt('userName eq "EDITOR@example.com"') == ["editor@example.com"] and "editor@example.com" not in flt('userName ne "editor@example.com"') and flt('userName co "dmgr"') == ["idmgr@example.com"]
          and flt('userName sw "viewer"') == ["viewer2@example.com", "viewer@example.com"] and flt('userName ew "nobody@example.com"') == ["nobody@example.com"]
          and sorted(flt('userName sw "viewer" and userName ew "2@example.com" or userName eq "editor@example.com"')) == ["editor@example.com", "viewer2@example.com"]
          and len(flt("active eq true")) == len(names) and flt("active eq false") == [] and flt('displayName eq "Analyst@example.com"') == ["analyst@example.com"])
    check("filter: the same filters answer under 2.0", flt('userName eq "editor@example.com"', B20) == ["editor@example.com"] and flt('userName sw "viewer"', B20) == ["viewer2@example.com", "viewer@example.com"])
    check("filter: an unknown attribute, parentheses, pr and more than 200 conditions are 400 invalidFilter",
          all(is_error(S(OC, "GET", "/Users", params={"filter": f}), 400) and S(OC, "GET", "/Users", params={"filter": f}).json()["scimType"] == "invalidFilter"
              for f in ("password eq 1", '(userName eq "a")', "userName pr", " or ".join(['userName eq "a"'] * 201), "userName eq " + '"a" ' * 1200)))
    one = S(OC, "GET", "/Users?attributes=userName&count=1").json()["Resources"][0]
    check("attributes keeps the named ones (and schemas, id); excludedAttributes drops", set(one) == {"schemas", "id", "userName"} and "groups" not in S(OC, "GET", "/Users?excludedAttributes=groups&count=1").json()["Resources"][0])
    check("a malformed number is a 400", is_error(S(OC, "GET", "/Users?startIndex=abc"), 400) and is_error(S(OC, "GET", "/Users?count=1e9"), 400))
    base_users = len(names)
    for i in range(105):
        settings_store.create_principal("user", f"bulk{i:03d}@example.com", "", [], [])
    big21, big20 = S(OC, "GET", "/Users").json(), S(OC, "GET", "/Users", base=B20).json()
    check("paging: 2.1 never holds more than 100 users a page (default and maximum), 2.0 holds all of them", big21["itemsPerPage"] == 100 and big21["totalResults"] == base_users + 105
          and S(OC, "GET", "/Users?count=100000").json()["itemsPerPage"] == 100 and big20["itemsPerPage"] == base_users + 105 and S(OC, "GET", "/Users?startIndex=101").json()["itemsPerPage"] == base_users + 5)

    # ---- users
    created = len(audit_rows("user.create"))
    r = S(AC, "POST", "/Users", {"schemas": [USER], "userName": "Pat@Example.com", "displayName": "Pat", "active": True, "externalId": "x", "groups": [], "roles": [], "entitlements": [],
                                 "name": {"givenName": "P", "familyName": "Q"}, "emails": [{"value": "other@example.com", "primary": True}]})
    pat = r.json()
    pid = pat.get("id")
    check("create user: 201, userName normalised, displayName wins over name, id, active, emails, no entitlements and no roles", r.status_code == 201 and pat["userName"] == "pat@example.com" and pat["displayName"] == "Pat"
          and pat["active"] is True and pat["emails"][0]["value"] == "pat@example.com" and "entitlements" not in pat and "roles" not in pat and pid, r.text[:240])
    rows = audit_rows("user.create", pid)
    check("create user: the account audit trail records user.create with the acting account admin", len(audit_rows("user.create")) == created + 1 and len(rows) == 1 and rows[0]["actor"] == "acct@example.com"
          and rows[0]["details"]["username"] == "pat@example.com")
    check("create user: nobody is assigned to a workspace by it (account users are not tied to one)", account_store.workspaces_of(pid) == [])
    r = S(AC, "POST", "/Users", {"userName": "pat@example.com"})
    check("create user twice: 409 uniqueness, no second user, no second audit row", is_error(r, 409) and r.json()["scimType"] == "uniqueness" and len(audit_rows("user.create")) == created + 1, r.text[:200])
    check("create user: userName required, must be an email, text only, active a boolean, displayName at most 100",
          all(is_error(S(AC, "POST", "/Users", b), 400) for b in ({}, {"userName": "nope"}, {"userName": 5}, {"userName": "a@example.com", "active": "maybe"}, {"userName": "b@example.com", "displayName": "x" * 101},
                                                                  {"userName": "c@example.com", "name": {"givenName": 5}})))
    check("create user: a body that is not an object, not JSON, groups with content, an entitlement or an unknown role is a 400",
          all(is_error(r, 400) for r in (S(AC, "POST", "/Users", [1]), call(AC, "POST", B21 + "/Users", content=b"{", headers={"content-type": "application/scim+json"}),
                                         S(AC, "POST", "/Users", {"userName": "c@example.com", "groups": [{"value": "x"}]}), S(AC, "POST", "/Users", {"userName": "c@example.com", "roles": [{"value": "billing"}]}),
                                         S(AC, "POST", "/Users", {"userName": "c@example.com", "entitlements": [{"value": "allow-cluster-create"}]}))) and settings_store.principal_by_username("c@example.com") is None)
    check("create user: the application/scim+json content type is accepted", call(AC, "POST", B21 + "/Users", content=json.dumps({"userName": "ct@example.com"}), headers={"content-type": "application/scim+json"}).status_code == 201)
    check("create user: inactive from the start; under 2.0 too", S(AC, "POST", "/Users", {"userName": "idle@example.com", "active": False}).json()["active"] is False
          and S(AC, "POST", "/Users", {"userName": "v20@example.com"}, base=B20).status_code == 201)
    check("get user, also under 2.0; an unknown id is a 404 in the SCIM shape", S(AC, "GET", f"/Users/{pid}").json()["userName"] == "pat@example.com" and S(AC, "GET", f"/Users/{pid}", base=B20).status_code == 200
          and is_error(S(AC, "GET", "/Users/nope"), 404))
    updates = len(audit_rows("user.update"))
    put = {"schemas": [USER], "userName": "pat@example.com", "displayName": "Pat Two", "active": True, "groups": [], "emails": [{"value": "other@example.com"}], "name": {"givenName": "Pat"}}
    r1 = S(AC, "PUT", f"/Users/{pid}", put)
    r2 = S(AC, "PUT", f"/Users/{pid}", put)
    check("PUT user: displayName changes, userName and emails do not; twice gives the same answer and one audit row", r1.status_code == 200 and r1.json()["displayName"] == "Pat Two" and r1.json()["userName"] == "pat@example.com"
          and r1.json()["emails"][0]["value"] == "pat@example.com" and r2.json() == r1.json() and len(audit_rows("user.update")) == updates + 1)
    check("PUT user: a different groups list is a 400, the same list is fine", is_error(S(AC, "PUT", f"/Users/{pid}", {**put, "groups": [{"value": "g"}]}), 400) and S(AC, "PUT", f"/Users/{pid}", {**put, "groups": []}).status_code == 200)
    r = S(AC, "PATCH", f"/Users/{pid}", ops({"op": "replace", "path": "active", "value": [{"value": "false"}]}))
    n = len(audit_rows("user.update", pid))
    check("PATCH active false (the form the Databricks documentation shows) deactivates", r.status_code == 200 and r.json()["active"] is False and settings_store.get_principal(pid)["active"] is False, r.text[:160])
    check("PATCH active False again (Microsoft Entra ID's spelling): still inactive, no new audit row", S(AC, "PATCH", f"/Users/{pid}", ops({"op": "Replace", "path": "active", "value": "False"})).json()["active"] is False
          and len(audit_rows("user.update", pid)) == n)
    check("PATCH without a path reactivates", S(AC, "PATCH", f"/Users/{pid}", ops({"op": "replace", "value": {"active": True}})).json()["active"] is True)
    check("PATCH name.givenName and name.familyName set the display name",
          S(AC, "PATCH", f"/Users/{pid}", ops({"op": "add", "path": "name.givenName", "value": "Patty"}, {"op": "add", "path": "name.familyName", "value": "Q"})).json()["displayName"] == "Patty Q")
    unchanged = len(audit_rows("user.update"))
    check("PATCH unstored profile attributes (title, userName, emails, externalId, a department) change nothing and are accepted",
          S(AC, "PATCH", f"/Users/{pid}", ops({"op": "replace", "path": "title", "value": "x"}, {"op": "replace", "path": "userName", "value": "z@example.com"},
                                              {"op": "replace", "path": 'emails[type eq "work"].value', "value": "z@example.com"}, {"op": "replace", "path": "externalId", "value": "1"},
                                              {"op": "add", "path": "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User:department", "value": "d"})).status_code == 200
          and len(audit_rows("user.update")) == unchanged)
    check("PATCH: a bad op, no Operations, a wrong schemas, an unsupported attribute (password, entitlements), removing active, 101 operations are 400",
          all(is_error(r, 400) for r in (S(AC, "PATCH", f"/Users/{pid}", ops({"op": "move", "path": "active", "value": 1})), S(AC, "PATCH", f"/Users/{pid}", {"Operations": []}),
                                         S(AC, "PATCH", f"/Users/{pid}", {"schemas": ["x"], "Operations": [{"op": "add", "path": "active", "value": True}]}),
                                         S(AC, "PATCH", f"/Users/{pid}", ops({"op": "replace", "path": "password", "value": "x"})),
                                         S(AC, "PATCH", f"/Users/{pid}", ops({"op": "add", "path": "entitlements", "value": [{"value": "allow-cluster-create"}]})),
                                         S(AC, "PATCH", f"/Users/{pid}", ops({"op": "remove", "path": "active"})), S(AC, "PATCH", f"/Users/{pid}", ops(*[{"op": "replace", "path": "title", "value": "x"}] * 101)))))

    # ---- the account_admin role
    grants, revokes = len(audit_rows("account_admin.grant")), len(audit_rows("account_admin.revoke"))
    add = ops({"op": "add", "path": "roles", "value": [{"value": "account_admin"}]})
    r = S(AC, "PATCH", f"/Users/{pid}", add)
    check("roles: PATCH add account_admin makes the user an account admin (shown as a role, and held by assignment)", r.status_code == 200 and r.json().get("roles") == [{"value": "account_admin"}]
          and rbac.is_account_admin(pid) and len(audit_rows("account_admin.grant", pid)) == 1 and len(audit_rows("account_admin.grant")) == grants + 1, r.text[:200])
    check("roles: the same PATCH again changes nothing and writes nothing", S(AC, "PATCH", f"/Users/{pid}", add).status_code == 200 and len(audit_rows("account_admin.grant")) == grants + 1)
    check("roles: GET and the list show it, and attributes=roles asks for it", S(AC, "GET", f"/Users/{pid}").json()["roles"] == [{"value": "account_admin"}]
          and next(u for u in S(AC, "GET", "/Users", params={"filter": 'userName eq "pat@example.com"'}).json()["Resources"])["roles"] == [{"value": "account_admin"}]
          and set(S(AC, "GET", f"/Users/{pid}?attributes=roles").json()) == {"schemas", "id", "roles"})
    r = S(AC, "PATCH", f"/Users/{pid}", ops({"op": "remove", "path": 'roles[value eq "account_admin"]'}))
    check("roles: remove with a path filter takes it away, twice", r.status_code == 200 and "roles" not in r.json() and not rbac.is_account_admin(pid) and len(audit_rows("account_admin.revoke")) == revokes + 1
          and S(AC, "PATCH", f"/Users/{pid}", ops({"op": "remove", "path": 'roles[value eq "account_admin"]'})).status_code == 200 and len(audit_rows("account_admin.revoke")) == revokes + 1, r.text[:200])
    check("roles: replace with the role, then replace with an empty list", S(AC, "PATCH", f"/Users/{pid}", ops({"op": "replace", "path": "roles", "value": [{"value": "account_admin"}]})).json().get("roles") is not None
          and "roles" not in S(AC, "PATCH", f"/Users/{pid}", ops({"op": "replace", "path": "roles", "value": []})).json())
    check("roles: without a path (the whole object), and remove with no value", S(AC, "PATCH", f"/Users/{pid}", ops({"op": "add", "value": {"roles": [{"value": "account_admin"}]}})).json().get("roles") is not None
          and "roles" not in S(AC, "PATCH", f"/Users/{pid}", ops({"op": "remove", "path": "roles"})).json())
    check("roles: PUT with roles is the whole list (an empty one takes the role away), PUT without roles leaves it alone",
          S(AC, "PUT", f"/Users/{pid}", {**put, "roles": [{"value": "account_admin"}]}).json().get("roles") is not None and S(AC, "PUT", f"/Users/{pid}", put).json().get("roles") is not None
          and "roles" not in S(AC, "PUT", f"/Users/{pid}", {**put, "roles": []}).json())
    check("roles: an unknown role is a 400 and changes nothing", is_error(S(AC, "PATCH", f"/Users/{pid}", ops({"op": "add", "path": "roles", "value": [{"value": "billing_admin"}]})), 400)
          and is_error(S(AC, "PUT", f"/Users/{pid}", {**put, "roles": [{"value": "x"}]}), 400) and not rbac.is_account_admin(pid))
    r = S(AC, "POST", "/Users", {"userName": "newadmin@example.com", "roles": [{"value": "account_admin"}]})
    check("roles: POST with account_admin creates an account admin", r.status_code == 201 and r.json().get("roles") == [{"value": "account_admin"}] and rbac.is_account_admin(r.json()["id"]))
    r = S(AC, "POST", "/Users", {"userName": "inactiveadmin@example.com", "active": False, "roles": [{"value": "account_admin"}]})
    check("roles: an inactive user cannot be made an account admin (400) and is not left behind", is_error(r, 400) and settings_store.principal_by_username("inactiveadmin@example.com") is None
          and not [u for u in S(AC, "GET", "/Users", params={"filter": 'userName eq "inactiveadmin@example.com"'}).json()["Resources"]])

    # ---- delete, assignments
    account_store.assign("dev", pid, "check")
    deletes = len(audit_rows("user.delete"))
    check("delete user: 204 and an empty body", (r := S(AC, "DELETE", f"/Users/{pid}")).status_code == 204 and r.content == b"")
    check("delete user: the person's workspace assignments go with them", account_store.workspaces_of(pid) == [])
    check("delete user twice: 404 in the SCIM shape, one audit row with the actor", is_error(S(AC, "DELETE", f"/Users/{pid}"), 404) and len(audit_rows("user.delete")) == deletes + 1 and audit_rows("user.delete", pid)[0]["actor"] == "acct@example.com")
    check("a deleted user is gone from get and list", is_error(S(AC, "GET", f"/Users/{pid}"), 404) and "pat@example.com" not in [u["userName"] for u in S(AC, "GET", "/Users", base=B20).json()["Resources"]])

    # ---- service principals
    r = S(AC, "POST", "/ServicePrincipals", {"displayName": "etl-bot", "active": True})
    sp = r.json()
    check("create service principal: 201, a stable applicationId, no userName, no entitlements", r.status_code == 201 and sp["schemas"] == ["urn:ietf:params:scim:schemas:core:2.0:ServicePrincipal"] and len(sp["applicationId"]) == 36
          and "userName" not in sp and "entitlements" not in sp and sp["applicationId"] == S(AC, "GET", f"/ServicePrincipals/{sp['id']}").json()["applicationId"], r.text[:200])
    check("create service principal twice: 409 uniqueness; applicationId cannot be chosen; a blank name is refused", is_error(r2 := S(AC, "POST", "/ServicePrincipals", {"displayName": "ETL-Bot"}), 409) and r2.json()["scimType"] == "uniqueness"
          and is_error(S(AC, "POST", "/ServicePrincipals", {"displayName": "x", "applicationId": "a"}), 400) and is_error(S(AC, "POST", "/ServicePrincipals", {"displayName": "  "}), 400))
    spid = sp["id"]
    check("service principals and users are separate", is_error(S(AC, "GET", f"/ServicePrincipals/{viewer_p['id']}"), 404) and is_error(S(AC, "GET", f"/Users/{spid}"), 404))
    check("service principal filter by displayName and applicationId", [x["id"] for x in S(AC, "GET", "/ServicePrincipals", params={"filter": 'displayName eq "etl-bot"'}).json()["Resources"]] == [spid]
          and [x["id"] for x in S(AC, "GET", "/ServicePrincipals", params={"filter": f'applicationId eq "{sp["applicationId"]}"'}).json()["Resources"]] == [spid])
    check("PATCH service principal inactive, twice; PUT renames", S(AC, "PATCH", f"/ServicePrincipals/{spid}", ops({"op": "replace", "path": "active", "value": False})).json()["active"] is False
          and S(AC, "PATCH", f"/ServicePrincipals/{spid}", ops({"op": "replace", "path": "active", "value": False})).json()["active"] is False
          and S(AC, "PUT", f"/ServicePrincipals/{spid}", {"displayName": "etl-bot-2", "active": True}).json()["displayName"] == "etl-bot-2")
    check("a service principal cannot be given account_admin through SCIM (400), an empty roles list is fine", is_error(S(AC, "PATCH", f"/ServicePrincipals/{spid}", add), 400)
          and S(AC, "PUT", f"/ServicePrincipals/{spid}", {"displayName": "etl-bot-2", "roles": []}).status_code == 200 and not rbac.is_account_admin(spid))
    check("delete service principal: 204, again 404; audited as service_principal.*", S(AC, "DELETE", f"/ServicePrincipals/{spid}").status_code == 204 and is_error(S(AC, "DELETE", f"/ServicePrincipals/{spid}"), 404)
          and audit_rows("service_principal.create", spid) and audit_rows("service_principal.update", spid) and audit_rows("service_principal.delete", spid))
    root_sp = settings_store.create_principal("service_principal", "sp-root", "", [], [])
    check("setup: a service principal holds the Account Admin role through an assignment", "pending" not in rbac_admin.create_assignment(owner_p, root_sp["id"], roles["Account Admin"], "account"))
    r = S(AC, "GET", f"/ServicePrincipals/{root_sp['id']}")
    check("a service principal that holds the Account Admin role shows it as a role", r.json().get("roles") == [{"value": "account_admin"}], r.text[:200])

    # ---- groups
    gcreated = len(audit_rows("group.create"))
    r = S(AC, "POST", "/Groups", {"schemas": [GROUP], "displayName": "team-a", "externalId": "ext-1", "members": [{"value": viewer_p["id"]}]})
    assert r.status_code == 201, r.text
    g = r.json()
    gid = g["id"]
    check("create group: 201 with members, externalId, groups (parents) and $ref; audited as group.create", r.status_code == 201 and g["externalId"] == "ext-1" and g["members"][0]["value"] == viewer_p["id"]
          and g["members"][0]["$ref"] == f"Users/{viewer_p['id']}" and g["groups"] == [] and len(audit_rows("group.create")) == gcreated + 1 and audit_rows("group.create", gid)[0]["actor"] == "acct@example.com", r.text[:200])
    check("create group twice: 409 uniqueness (case insensitive)", is_error(r2 := S(AC, "POST", "/Groups", {"displayName": "TEAM-A"}), 409) and r2.json()["scimType"] == "uniqueness")
    check("create group: a blank name, 101 characters, a member that does not exist, a member that is not text, roles with content are 400, and leave no group behind",
          all(is_error(S(AC, "POST", "/Groups", b), 400) for b in ({"displayName": ""}, {"displayName": "g" * 101}, {"displayName": "ghost", "members": [{"value": "nope"}]}, {"displayName": "ghost", "members": [{"x": 1}]},
                                                                  {"displayName": "ghost", "roles": [{"value": "account_admin"}]}))
          and not [x for x in S(AC, "GET", "/Groups").json()["Resources"] if x["displayName"] == "ghost"])
    audits = len(audit_rows("group.update", gid))
    add_m = ops({"op": "add", "path": "members", "value": [{"value": viewer2_p["id"]}, {"value": analyst_p["id"]}]})
    r = S(AC, "PATCH", f"/Groups/{gid}", add_m)
    check("PATCH add members; the account audit trail records group.update with the new members", r.status_code == 200 and {m["value"] for m in r.json()["members"]} == {viewer_p["id"], viewer2_p["id"], analyst_p["id"]}
          and len(audit_rows("group.update", gid)) == audits + 1 and audit_rows("group.update", gid)[0]["actor"] == "acct@example.com", r.text[:200])
    check("PATCH add the same members again: unchanged, no audit row", S(AC, "PATCH", f"/Groups/{gid}", add_m).status_code == 200 and len(audit_rows("group.update", gid)) == audits + 1)
    r = S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "remove", "path": f'members[value eq "{analyst_p["id"]}"]'}))
    check("PATCH remove with a path filter", {m["value"] for m in r.json()["members"]} == {viewer_p["id"], viewer2_p["id"]}, r.text[:200])
    check("PATCH remove with values", {m["value"] for m in S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "remove", "path": "members", "value": [{"value": viewer2_p["id"]}]})).json()["members"]} == {viewer_p["id"]})
    removed = len(audit_rows("group.update", gid))
    check("PATCH remove a member that is not in the group: unchanged, no audit row", S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "remove", "path": f'members[value eq "{viewer2_p["id"]}"]'})).status_code == 200
          and len(audit_rows("group.update", gid)) == removed)
    check("PATCH replace members", {m["value"] for m in S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "replace", "path": "members", "value": [{"value": editor_p["id"]}]})).json()["members"]} == {editor_p["id"]})
    check("PATCH rename and externalId (audited with both), twice", S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "replace", "path": "displayName", "value": "team-a2"}, {"op": "replace", "path": "externalId", "value": "ext-2"})).json()["displayName"] == "team-a2"
          and audit_rows("group.update", gid)[0]["details"]["external_id"] == {"from": "ext-1", "to": "ext-2"})
    n = len(audit_rows("group.update", gid))
    check("PATCH the same rename again: no audit row", S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "replace", "path": "displayName", "value": "team-a2"})).status_code == 200 and len(audit_rows("group.update", gid)) == n)
    putg = {"schemas": [GROUP], "displayName": "team-a2", "externalId": "ext-2", "members": [{"value": viewer_p["id"]}, {"value": analyst_p["id"]}]}
    r1 = S(AC, "PUT", f"/Groups/{gid}", putg)
    n = len(audit_rows("group.update", gid))
    r2 = S(AC, "PUT", f"/Groups/{gid}", putg)
    check("PUT group replaces the members; twice gives the same answer and no second audit row", r1.status_code == 200 and {m["value"] for m in r1.json()["members"]} == {viewer_p["id"], analyst_p["id"]}
          and r2.json() == r1.json() and len(audit_rows("group.update", gid)) == n)
    r = S(AC, "POST", "/Groups", {"displayName": "team-b", "members": [{"value": gid}]})
    gb = r.json()["id"]
    check("nesting: a group is a member of a group, shown with a Groups $ref, and the child lists its parent; a user lists the direct group",
          r.status_code == 201 and r.json()["members"][0]["$ref"] == f"Groups/{gid}" and S(AC, "GET", f"/Groups/{gid}").json()["groups"][0]["value"] == gb
          and S(AC, "GET", f"/Users/{viewer_p['id']}").json()["groups"][0]["value"] == gid)
    check("nesting: a cycle and a group inside itself are 400, nothing changes", is_error(S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "add", "path": "members", "value": [{"value": gb}]})), 400)
          and is_error(S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "add", "path": "members", "value": [{"value": gid}]})), 400) and is_error(S(AC, "PUT", f"/Groups/{gid}", {**putg, "members": [{"value": gb}]}), 400)
          and gb not in [m["value"] for m in S(AC, "GET", f"/Groups/{gid}").json()["members"]])
    deep = S(AC, "POST", "/Groups", {"displayName": "team-c", "members": [{"value": gb}]}).json()["id"]
    check("nesting: a cycle through two levels is a 400 too", is_error(S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "add", "path": "members", "value": [{"value": deep}]})), 400))
    check("group filter by displayName and externalId, sort, excludedAttributes, 2.0 alike",
          [x["displayName"] for x in S(AC, "GET", "/Groups", params={"filter": 'displayName sw "team"', "sortOrder": "descending"}).json()["Resources"]] == ["team-c", "team-b", "team-a2"]
          and [x["id"] for x in S(AC, "GET", "/Groups", params={"filter": 'externalId eq "ext-2"'}, base=B20).json()["Resources"]] == [gid] and "members" not in S(AC, "GET", "/Groups?excludedAttributes=members").json()["Resources"][0])
    check("group: roles, groups and entitlements with content in a PATCH, an unknown attribute and a Group that is not there; empty roles and entitlements are ignored",
          is_error(S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "replace", "path": "roles", "value": [{"value": "account_admin"}]})), 400) and is_error(S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "add", "path": "colour", "value": "x"})), 400)
          and S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "replace", "path": "roles", "value": []}, {"op": "remove", "path": "entitlements"})).status_code == 200
          and is_error(S(AC, "GET", "/Groups/nope"), 404) and is_error(S(AC, "PATCH", "/Groups/nope", add_m), 404) and is_error(S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "replace", "path": "displayName", "value": "n" * 101})), 400))
    deleted = len(audit_rows("group.delete"))
    check("entitlements stay a workspace attribute: a group POST, PUT or PATCH add that carries one is a 400, groups show none, and the hidden entitlement roles are in no account role list",
          is_error(S(AC, "POST", "/Groups", {"displayName": "ent-g", "entitlements": [{"value": "workspace-access"}]}), 400)
          and is_error(S(AC, "PUT", f"/Groups/{gid}", {"displayName": "team-a2", "entitlements": [{"value": "workspace-access"}]}), 400)
          and is_error(S(AC, "PATCH", f"/Groups/{gid}", ops({"op": "add", "path": "entitlements", "value": [{"value": "workspace-access"}]})), 400)
          and "entitlements" not in S(AC, "GET", f"/Groups/{gid}").json() and all(g["name"] != "ent-g" for g in settings_store.list_groups())
          and not any(r["name"] in ("Entitlement: workspace-access", "Entitlement: databricks-sql-access", "Entitlement: allow-cluster-create", "Entitlement: allow-instance-pool-create")
                      for r in call(OC, "GET", "/api/account/rbac/roles").json()))
    check("delete group: 204, a nested group stays, again 404 with one audit row", S(AC, "DELETE", f"/Groups/{deep}").status_code == 204 and S(AC, "DELETE", f"/Groups/{gb}").status_code == 204
          and is_error(S(AC, "DELETE", f"/Groups/{gb}"), 404) and len(audit_rows("group.delete")) == deleted + 2 and S(AC, "GET", f"/Groups/{gid}").status_code == 200)

    # ---- an administrative group needs a second administrator
    r = S(AC, "POST", "/Groups", {"displayName": "ops-admins"})
    ag = r.json()["id"]
    check("setup: ops-admins holds the Admin role", call(O, "POST", "/api/rbac/assignments", json={"principal_id": ag, "role_id": roles["Admin"], "scope_type": "account"}).status_code == 201)
    join = lambda c, who: S(c, "PATCH", f"/Groups/{ag}", ops({"op": "add", "path": "members", "value": [{"value": who}]}))  # noqa: E731
    check("an account admin adds to it straight away while approval is off, and removes again", join(AC, viewer2_p["id"]).status_code == 200
          and S(AC, "PATCH", f"/Groups/{ag}", ops({"op": "remove", "path": "members", "value": [{"value": viewer2_p["id"]}]})).status_code == 200)
    check("approval on", call(O, "PUT", "/api/rbac/settings", json={"require_admin_approval": True}).status_code == 200)
    r = join(AC, viewer2_p["id"])
    pending = call(O, "GET", "/api/rbac/approvals", params={"status": "pending"}).json()
    mine = [a for a in pending if a["payload"].get("group_id") == ag and viewer2_p["id"] in a["payload"].get("add", [])]
    check("with approval on an account admin's add is a 409 that names the approval, and nobody is added", is_error(r, 409) and len(mine) == 1 and mine[0]["id"] in r.json()["detail"]
          and viewer2_p["id"] not in [m["value"] for m in S(AC, "GET", f"/Groups/{ag}").json()["members"]], r.text[:240])
    check("the same request twice does not queue a second approval", is_error(join(AC, viewer2_p["id"]), 409) and len([a for a in call(O, "GET", "/api/rbac/approvals", params={"status": "pending"}).json()
                                                                                                                  if a["payload"].get("group_id") == ag and viewer2_p["id"] in a["payload"].get("add", [])]) == 1)
    check("the owner is exempt from approval, as for assignments", join(OC, viewer_p["id"]).status_code == 200)
    check("approval off again", call(O, "PUT", "/api/rbac/settings", json={"require_admin_approval": False}).status_code == 200)
    r = S(AC, "POST", "/Users", {"userName": "pendingadmin@example.com", "roles": [{"value": "account_admin"}]})
    check("making an account admin with approval off needs none", r.status_code == 201)
    call(O, "PUT", "/api/rbac/settings", json={"require_admin_approval": True})
    r = S(ACADM, "POST", "/Users", {"userName": "waits@example.com", "roles": [{"value": "account_admin"}]})
    check("approval on: a user created as account admin by someone who is not the owner is refused (409) and not left behind (all or nothing)", is_error(r, 409) and settings_store.principal_by_username("waits@example.com") is None, r.text[:200])
    call(O, "PUT", "/api/rbac/settings", json={"require_admin_approval": False})

    # ---- who may
    denied = len(audit_rows("permission.denied"))
    probe = [("GET", "/Users", None), ("GET", f"/Users/{owner_p['id']}", None), ("POST", "/Users", {"userName": "x-hostile@example.com"}), ("PUT", f"/Users/{viewer2_p['id']}", {"displayName": "h"}),
             ("PATCH", f"/Users/{owner_p['id']}", ops({"op": "replace", "path": "active", "value": False})), ("DELETE", f"/Users/{viewer2_p['id']}", None), ("GET", "/Groups", None), ("GET", f"/Groups/{gid}", None),
             ("POST", "/Groups", {"displayName": "x-hostile"}), ("PATCH", f"/Groups/{gid}", ops({"op": "replace", "path": "displayName", "value": "h"})), ("PATCH", "/Groups/nope", add_m), ("DELETE", f"/Groups/{gid}", None),
             ("GET", "/ServicePrincipals", None), ("POST", "/ServicePrincipals", {"displayName": "x-hostile"}), ("DELETE", f"/ServicePrincipals/{root_sp['id']}", None)]
    for who, c in (("editor", ED), ("analyst", ANA), ("viewer", VW), ("identity manager", IM), ("workspace administrator", AD), ("a person with no role", NB)):
        before = len(audit_rows("permission.denied"))
        got = [S(c, m, p, b, base=base) for base in (B21, B20) for m, p, b in probe]
        check(f"{who}: lists, reads, creates, replaces, patches and deletes nothing on either version; each refusal is a SCIM 403 and audited", all(is_error(r, 403) for r in got) and len(audit_rows("permission.denied")) == before + len(got),
              str([r.status_code for r in got]))
    check("nothing they tried exists", not any(u["userName"].startswith("x-hostile") for u in S(OC, "GET", "/Users").json()["Resources"])
          and not [g for g in S(OC, "GET", "/Groups").json()["Resources"] if g["displayName"] == "x-hostile"] and S(OC, "GET", f"/ServicePrincipals/{root_sp['id']}").status_code == 200)
    check("no credential is a 401, a bad token is a 401", anon.get(B21 + "/Users").status_code == 401 and anon.post(B21 + "/Users", json={"userName": "anon@example.com"}).status_code == 401
          and anon.get(B21 + "/Users", headers=bearer("lks_nope")).status_code == 401 and anon.get(B20 + "/Groups").status_code == 401)
    check("a session without a trusted Origin cannot write (cross-site request protection)", AC.post(B21 + "/Users", json={"userName": "csrf@example.com"}).status_code == 403
          and AC.post(B21 + "/Users", headers={"Origin": "http://evil.example"}, json={"userName": "csrf@example.com"}).status_code == 403 and settings_store.principal_by_username("csrf@example.com") is None)
    check("an account admin who is not the owner (and one with the Admin role too) may use it", S(AC2, "GET", "/Users?count=1").status_code == 200 and S(ACADM, "GET", "/Groups").status_code == 200)

    # ---- owner, yourself, other account admins
    owner_id = owner_p["id"]
    check("nobody deletes or deactivates the owner (an account admin, a workspace administrator, the owner)",
          all(is_error(r, 409) for r in (S(AC, "DELETE", f"/Users/{owner_id}"), S(AC2, "DELETE", f"/Users/{owner_id}"), S(OC, "DELETE", f"/Users/{owner_id}"),
                                         S(AC, "PATCH", f"/Users/{owner_id}", ops({"op": "replace", "path": "active", "value": False})), S(OC, "PUT", f"/Users/{owner_id}", {"displayName": "Owner", "active": False}))))
    check("nobody takes the account admin role away from the owner, the owner included", all(is_error(r, 409) for r in (S(AC, "PATCH", f"/Users/{owner_id}", ops({"op": "remove", "path": "roles"})),
                                                                                                                 S(OC, "PATCH", f"/Users/{owner_id}", ops({"op": "remove", "path": 'roles[value eq "account_admin"]'})),
                                                                                                                 S(OC, "PUT", f"/Users/{owner_id}", {"displayName": "Owner", "roles": []}))) and rbac.is_account_admin(owner_id))
    check("nobody deletes or deactivates themselves, or takes the account admin role from themselves",
          is_error(S(AC, "DELETE", f"/Users/{acct_p['id']}"), 409) and is_error(S(AC, "PATCH", f"/Users/{acct_p['id']}", ops({"op": "replace", "path": "active", "value": False})), 409)
          and is_error(S(AC, "PATCH", f"/Users/{acct_p['id']}", ops({"op": "remove", "path": "roles"})), 409) and rbac.is_account_admin(acct_p["id"]))
    check("only the owner touches another account admin: an account admin cannot delete or deactivate one", all(is_error(r, 403) for r in (S(AC, "DELETE", f"/Users/{acct2_p['id']}"),
                                                                                                                                          S(AC, "PATCH", f"/Users/{acct2_p['id']}", ops({"op": "replace", "path": "active", "value": False})))))
    check("the owner is untouched after all of it", S(OC, "GET", f"/Users/{owner_id}").json()["active"] is True and S(OC, "GET", f"/Users/{owner_id}").json()["roles"] == [{"value": "account_admin"}])
    extra = settings_store.create_principal("user", "extra-admin@example.com", "", [], [])
    rbac_admin.set_account_admin(owner_p, extra["id"], True)
    check("an account admin may take the role from another account admin (never the owner's, never their own), as the console lets them", S(AC, "PATCH", f"/Users/{extra['id']}", ops({"op": "remove", "path": "roles"})).status_code == 200
          and not rbac.is_account_admin(extra["id"]) and S(AC, "PATCH", f"/Users/{extra['id']}", add).status_code == 200 and rbac.is_account_admin(extra["id"]))
    check("the owner removes another account admin's role and deletes them", S(OC, "PATCH", f"/Users/{extra['id']}", ops({"op": "remove", "path": "roles"})).status_code == 200 and not rbac.is_account_admin(extra["id"])
          and S(OC, "DELETE", f"/Users/{extra['id']}").status_code == 204)

    # ---- the same events as the console
    console_before = len(audit_rows("user.create"))
    call(OC, "POST", "/api/account/users", json={"username": "viaconsole@example.com", "display_name": "Console"})
    S(OC, "POST", "/Users", {"userName": "viascim@example.com", "displayName": "Via"})
    r_console, r_scim = audit_rows("user.create", settings_store.principal_by_username("viaconsole@example.com")["id"]), audit_rows("user.create", settings_store.principal_by_username("viascim@example.com")["id"])
    check("audit: a user made through SCIM and one made in the console write the same account entry, with the actor", len(audit_rows("user.create")) == console_before + 2 and len(r_console) == len(r_scim) == 1
          and r_console[0]["actor"] == r_scim[0]["actor"] == owner_p["username"] and set(r_console[0]["details"]) == set(r_scim[0]["details"]))
    check("audit: group.create, group.update, group.delete, user.update, user.delete, account_admin.grant and account_admin.revoke were all written", all(audit_rows(a) for a in
          ("group.create", "group.update", "group.delete", "user.update", "user.delete", "account_admin.grant", "account_admin.revoke", "service_principal.create")))
    check("audit: no entry holds a password, a token or a request body", not any(k in r["details"] for r in account_store.list_audit(100000) if r["details"] for k in ("password", "token", "authorization", "body"))
          and "lks_" not in json.dumps(account_store.list_audit(100000)))

    # ---- tokens
    call(O, "PUT", "/api/settings/token-policy", json={"allow_admin_scopes": True})
    t_read, t_manage, t_sql = mint(O, scopes=["admin.read"], allow_admin_scopes=True), mint(O, scopes=["admin.manage"], allow_admin_scopes=True), mint(O, scopes=["sql.read"])
    t_ro, t_all = mint(O, preset="readonly"), mint(O, preset="all", allow_admin_scopes=True)
    t_admin_only = mint(AD_MAIN, scopes=["admin.manage"], allow_admin_scopes=True)  # a workspace administrator who is not an account admin
    t_acctadm = mint(ACADM_MAIN, scopes=["admin.manage"], allow_admin_scopes=True)  # an account admin with the Admin role, scoped
    check("token: admin.read reads users, groups and service principals on both versions and writes nothing",
          all(anon.get(b + p, headers=t_read).status_code == 200 for b in (B21, B20) for p in ("/Users?count=1", "/Groups", "/ServicePrincipals"))
          and all(r.status_code == 403 and r.json().get("code") == "token_scope" for r in (anon.post(B21 + "/Users", headers=t_read, json={"userName": "t1@example.com"}), anon.delete(B21 + f"/Groups/{gid}", headers=t_read),
                                                                                         anon.patch(B20 + f"/Users/{viewer_p['id']}", headers=t_read, json=ops({"op": "replace", "path": "active", "value": False})))))
    r = anon.post(B21 + "/Users", headers=t_manage, json={"userName": "t2@example.com"})
    check("token: admin.manage (the owner's) creates a user, audited with the token's owner as actor", r.status_code == 201 and audit_rows("user.create", r.json()["id"])[0]["actor"] == owner_p["username"], r.text[:160])
    check("token: a Read-only token and a token with other scopes read and write nothing (token_scope)", all(r.status_code == 403 and r.json().get("code") == "token_scope" for r in
          (anon.get(B21 + "/Users", headers=t_ro), anon.post(B21 + "/Users", headers=t_ro, json={"userName": "t3@example.com"}), anon.get(B21 + "/Users", headers=t_sql), anon.get(B20 + "/Groups", headers=t_sql),
           anon.post(B21 + "/Groups", headers=t_sql, json={"displayName": "t3"}))) and settings_store.principal_by_username("t3@example.com") is None)
    check("token: the scope rules are admin.read for reads, admin.manage for writes, on both versions and every resource",
          all(scopes.route_needs("GET", f"/api/{v}/accounts/{ID}/scim/v2{p}") == ("admin.read",) and scopes.route_needs("POST", f"/api/{v}/accounts/{ID}/scim/v2{p}") == ("admin.manage",)
              and scopes.route_needs("DELETE", f"/api/{v}/accounts/x/scim/v2{p}/y") == ("admin.manage",) and scopes.route_needs("PATCH", f"/api/{v}/accounts/x/scim/v2{p}/y") == ("admin.manage",)
              for v in ("2.0", "2.1") for p in ("/Users", "/Groups", "/ServicePrincipals")) and scopes.route_needs("GET", "/api/2.2/accounts/x/scim/v2/Users") is None)
    check("token: a scoped admin token of an account admin creates people and groups and changes membership, twice", anon.post(B21 + "/Users", headers=t_acctadm, json={"userName": "t4@example.com"}).status_code == 201
          and anon.post(B21 + "/Groups", headers=t_acctadm, json={"displayName": "t4-group", "members": [{"value": viewer_p["id"]}]}).status_code == 201
          and all(anon.patch(B21 + f"/Groups/{gid}", headers=t_acctadm, json=add_m).status_code == 200 for _ in range(2)))
    check("token: ... but never what only an account admin may touch: it cannot grant account_admin, delete or deactivate the owner or another account admin",
          all(r.status_code in (403, 409) for r in (anon.patch(B21 + f"/Users/{viewer_p['id']}", headers=t_acctadm, json=add, ), anon.delete(B21 + f"/Users/{owner_id}", headers=t_acctadm), anon.delete(B21 + f"/Users/{acct2_p['id']}", headers=t_acctadm),
                                                    anon.patch(B21 + f"/Users/{acct2_p['id']}", headers=t_acctadm, json=ops({"op": "replace", "path": "active", "value": False})),
                                                    anon.post(B21 + "/Users", headers=t_acctadm, json={"userName": "t5@example.com", "roles": [{"value": "account_admin"}]})))
          and not rbac.is_account_admin(viewer_p["id"]) and settings_store.get_principal(acct2_p["id"])["active"] and settings_store.principal_by_username("t5@example.com") is None)
    check("token: a scoped admin token of someone who is not an account admin is refused with a SCIM 403 and an audited denial", is_error(anon.get(B21 + "/Users", headers=t_admin_only), 403)
          and is_error(anon.post(B21 + "/Users", headers=t_admin_only, json={"userName": "t6@example.com"}), 403) and settings_store.principal_by_username("t6@example.com") is None)
    check("token: a wrong account id is a 404 for a token of an account admin", is_error(anon.get("/api/2.1/accounts/x/scim/v2/Users", headers=t_manage), 404))
    r = anon.patch(B21 + f"/Users/{viewer2_p['id']}", headers=t_all, json=add)
    check("token: an all-permissions token acts as its owner, account admin role changes included (its documented meaning)", r.status_code == 200 and rbac.is_account_admin(viewer2_p["id"]), r.text[:200])
    check("token: ... and takes it back again", anon.patch(B21 + f"/Users/{viewer2_p['id']}", headers=t_all, json=ops({"op": "remove", "path": "roles"})).status_code == 200 and not rbac.is_account_admin(viewer2_p["id"]))
    sp_token = call(OC, "POST", f"/api/account/service-principals/{root_sp['id']}/tokens", json={"lifetime_days": 7, "all_permissions": True, "allow_admin_scopes": True})
    check("token: a service principal that holds the Account Admin role reaches the API with its token", sp_token.status_code == 201 and anon.get(B21 + "/Users?count=1", headers=bearer(sp_token.json()["token"])).status_code == 200
          and anon.post(B21 + "/Users", headers=bearer(sp_token.json()["token"]), json={"userName": "bysp@example.com"}).status_code == 201, sp_token.text[:200])
    plain_sp = settings_store.create_principal("service_principal", "sp-plain", "", [], [])
    plain_token = call(OC, "POST", f"/api/account/service-principals/{plain_sp['id']}/tokens", json={"lifetime_days": 7, "all_permissions": True, "allow_admin_scopes": True})
    check("token: a service principal without the Account Admin role is refused (403)", plain_token.status_code == 201 and is_error(anon.get(B21 + "/Users", headers=bearer(plain_token.json()["token"])), 403))
    check("token: the console itself stays closed to scoped tokens (account permissions never come through one)", anon.get("/api/account/users", headers=t_manage).status_code == 403 and anon.get("/api/account/users", headers=t_acctadm).status_code == 403)

    # ---- hostile input
    bad_users = ["a\x00@example.com", "a\nb@example.com", "a b@example.com", "a@b.c" + "x" * 400, "<script>@example.com", "a@example.com\r\nX-Injected: 1", "\u202ea@example.com", "a@@example.com", "'; drop table principals; --@example.com"]
    check("hostile: control characters, spaces, bidi overrides, an over-long name and SQL-looking text are never a user", all(S(AC, "POST", "/Users", {"userName": u}).status_code in (400, 201) for u in bad_users)
          and not any(("\x00" in u["userName"] or "\n" in u["userName"] or " " in u["userName"] or "\u202e" in u["userName"] or len(u["userName"]) > 254) for u in S(OC, "GET", "/Users", base=B20).json()["Resources"]))
    check("hostile: a display name with control and bidi characters is stored without them", "\u202e" not in S(AC, "POST", "/Users", {"userName": "bidi@example.com", "displayName": "ok\u202e\x00evil"}).json().get("displayName", "\u202e"))
    check("hostile: filter values with quotes, backslashes and SQL are data, never an error body with internals",
          all(S(OC, "GET", "/Users", params={"filter": f}).status_code in (200, 400) and "Traceback" not in S(OC, "GET", "/Users", params={"filter": f}).text for f in
              ('userName eq "x\\" or 1=1"', "userName eq 'a'' or ''1''=''1'", 'userName co "%"', 'userName eq "\\u0000"', 'userName eq "' + "\\\\" * 50 + '"')))
    check("hostile: ids made of path pieces, SQL and control characters are a 404 or a 400, never a 5xx",
          all(S(OC, "GET", f"/Users/{i}").status_code in (404, 400) and S(OC, "DELETE", f"/Groups/{i}").status_code in (404, 400) for i in ("..%2f..%2fetc", "%00", "1 or 1=1", "a" * 5000, "%E2%80%AE", "*")))
    raw = lambda b: call(OC, "POST", B21 + "/Users", content=json.dumps(b), headers={"content-type": "application/scim+json"}).status_code  # noqa: E731
    check("hostile: JSON that is a list, a number, null, deeply nested or has the wrong types is a 400, never a 5xx",
          all(raw(b) == 400 for b in ([], 5, None, "x", [[[[[]]]]], {"userName": ["a@example.com"]}, {"userName": {"a": 1}}, {"schemas": "x", "userName": "a@example.com"}, {"schemas": [1], "userName": "a@example.com"})))
    check("hostile: members that are not ids, a very long member list and a duplicate member are handled", is_error(S(OC, "POST", "/Groups", {"displayName": "h1", "members": [{"value": "x" * 300}]}), 400)
          and is_error(S(OC, "POST", "/Groups", {"displayName": "h2", "members": "nope"}), 400) and S(OC, "POST", "/Groups", {"displayName": "h3", "members": [{"value": viewer_p["id"]}, {"value": viewer_p["id"]}]}).status_code == 201)
    check("hostile: a wrong method, an unknown resource and /Me do not exist at account level", all(S(OC, m, p).status_code in (404, 405) for m, p in (("PUT", "/Users"), ("DELETE", "/Users"), ("GET", "/Me"), ("GET", "/Roles"), ("PATCH", "/Groups"))))
    check("hostile: the SCIM error body never holds the request or a path", "Traceback" not in S(OC, "POST", "/Users", [1]).text and ".py" not in S(OC, "GET", "/Users/nope").text)
    check("the OpenAPI document of the control plane lists the account SCIM operations on both versions", {p for p in control_api.api.openapi()["paths"] if "/scim/v2" in p} ==
          {f"/api/{v}/accounts/{{account_id}}/scim/v2/{x}" for v in ("2.0", "2.1") for x in ("Users", "Users/{pid}", "ServicePrincipals", "ServicePrincipals/{pid}", "Groups", "Groups/{gid}")})
    check("the workspace SCIM API is not served by the control plane, and the account API is not served by an instance", all(p.startswith("/api/2.0/preview") or "accounts" not in p for p in app.openapi()["paths"] if "scim" in p))


# ================================================================================================================================ part 2: through a real launcher

def _free_block(count: int) -> int:
    for _ in range(300):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            base = s.getsockname()[1]
        if base + count >= 65000:
            continue
        socks: list[socket.socket] = []
        try:
            for p in range(base, base + count):
                t = socket.socket()
                t.bind(("127.0.0.1", p))
                socks.append(t)
            return base
        except OSError:
            continue
        finally:
            for t in socks:
                t.close()
    raise RuntimeError("no free port block")


class Launcher:
    def __init__(self) -> None:
        self.home = tempfile.mkdtemp(prefix="lh-scimacct-launcher-")
        self.proxy, self.base = _free_block(1), _free_block(12)
        env = {k: v for k, v in os.environ.items() if not k.startswith("LAKEHOUSE_")}
        env.update({"LAKEHOUSE_HOME": self.home, "LAKEHOUSE_AUTH": "enabled"})
        self.log = open(Path(self.home) / "launcher.log", "wb")
        self.proc = subprocess.Popen([sys.executable, "-m", "app.env.launcher", "--port", str(self.proxy), "--instance-base-port", str(self.base)], cwd=BACKEND, env=env,
                                     stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        self.url = f"http://127.0.0.1:{self.proxy}"
        for _ in range(160):
            try:
                if httpx.get(self.url + "/api/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if self.proc.poll() is not None:
                raise RuntimeError("the launcher exited: " + (Path(self.home) / "launcher.log").read_text()[-800:])
            time.sleep(0.5)
        raise RuntimeError("the launcher did not come up")

    def stop(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGINT)
            self.proc.wait(timeout=30)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.log.close()
        shutil.rmtree(self.home, ignore_errors=True)


class Person:
    def __init__(self, url: str, username: str) -> None:
        self.username, self.client = username, httpx.Client(base_url=url, timeout=120)
        r = self.client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
        assert r.status_code == 200, f"login {username}: {r.status_code} {r.text[:200]}"

    def call(self, method: str, path: str, **kw: Any) -> httpx.Response:
        return self.client.request(method, path, headers={**ORIGIN, **kw.pop("headers", {})}, **kw)


def through_the_proxy(L: Launcher) -> None:
    url = L.url
    anon = httpx.Client(base_url=url, timeout=120)
    r = anon.post("/api/auth/setup", headers=ORIGIN, json={"email": "owner@example.com", "display_name": "Owner", "password": PASSWORD})
    check("proxy: setup creates the first owner", r.status_code == 200, r.text[:200])
    anon.cookies.clear()  # setup signed this client in; from here on it is the caller who has nothing but a token
    O = Person(url, "owner@example.com")
    roles = {x["name"]: x["id"] for x in O.call("GET", "/api/rbac/roles").json()}
    for nick, role in (("editor", "Editor"), ("viewer", "Viewer")):
        u = O.call("POST", "/api/account/users", json={"username": f"{nick}@example.com", "display_name": nick, "password": PASSWORD}).json()
        O.call("POST", "/api/rbac/assignments", json={"principal_id": u["id"], "role_id": roles[role], "scope_type": "account", "scope_id": None})
    V = Person(url, "viewer@example.com")
    aid = O.call("GET", "/api/account/settings").json()["account_id"]
    b21, b20 = f"/api/2.1/accounts/{aid}/scim/v2", f"/api/2.0/accounts/{aid}/scim/v2"
    O.call("PUT", "/api/settings/token-policy", json={"allow_admin_scopes": True})
    mint = lambda **b: {"Authorization": "Bearer " + O.call("POST", "/api/settings/tokens", json={"lifetime_days": 7, **b}).json()["token"]}  # noqa: E731
    idp, scoped, ro = mint(preset="all", allow_admin_scopes=True), mint(scopes=["admin.manage"], allow_admin_scopes=True), mint(preset="readonly")
    content = {"Content-Type": "application/scim+json"}
    r = anon.get(b21 + "/Users", headers=idp)
    check("proxy: an IdP bearer token (an account admin's) lists users at 2.1 and 2.0 as application/scim+json", r.status_code == 200 and r.headers["content-type"].startswith("application/scim+json")
          and r.json()["schemas"] == [LIST] and anon.get(b20 + "/Users", headers=idp).status_code == 200, r.text[:200])
    r = anon.post(b21 + "/Users", headers={**idp, **content}, content=json.dumps({"schemas": [USER], "userName": "okta.user@example.com", "displayName": "Okta User", "active": True, "externalId": "00u1"}))
    created = r.json()
    check("proxy: the IdP creates a user (Content-Type application/scim+json), and the same request again is a 409 with the SCIM error body untouched by the error layer", r.status_code == 201 and created["userName"] == "okta.user@example.com"
          and is_error(anon.post(b21 + "/Users", headers={**idp, **content}, content=json.dumps({"userName": "okta.user@example.com"})), 409), r.text[:200])
    uid = created["id"]
    check("proxy: PATCH active false (Okta's deactivation), then delete (204), as the IdP does", anon.patch(b21 + f"/Users/{uid}", headers={**idp, **content}, content=json.dumps(ops({"op": "replace", "path": "active", "value": False}))).json()["active"] is False
          and anon.delete(b21 + f"/Users/{uid}", headers=idp).status_code == 204 and is_error(anon.get(b21 + f"/Users/{uid}", headers=idp), 404))
    g = anon.post(b21 + "/Groups", headers={**idp, **content}, content=json.dumps({"displayName": "okta-group", "externalId": "00g1", "members": []})).json()
    anon.post(b21 + "/Users", headers=idp, json={"userName": "member@example.com"})
    member = anon.get(b21 + "/Users", headers=idp, params={"filter": 'userName eq "member@example.com"'}).json()["Resources"][0]["id"]
    r = anon.patch(b21 + f"/Groups/{g['id']}", headers={**idp, **content}, content=json.dumps(ops({"op": "add", "path": "members", "value": [{"value": member}]})))
    check("proxy: the IdP adds a member to a group and finds the group by externalId", r.status_code == 200 and [m["value"] for m in r.json()["members"]] == [member]
          and [x["id"] for x in anon.get(b21 + "/Groups", headers=idp, params={"filter": 'externalId eq "00g1"'}).json()["Resources"]] == [g["id"]])
    r = anon.get(f"/api/2.1/accounts/{aid}x/scim/v2/Users", headers=idp)
    check("proxy: a wrong account id is a 404 with the SCIM error body", is_error(r, 404), r.text[:200])
    viewer_r = V.call("GET", b21 + "/Users")
    check("proxy: no credential is a 401, a Viewer's session a SCIM 403, the owner's session reaches it", anon.get(b21 + "/Users").status_code == 401 and is_error(viewer_r, 403) and O.call("GET", b21 + "/Users").status_code == 200,
          f"{anon.get(b21 + '/Users').status_code} {viewer_r.status_code} {viewer_r.text[:200]}")
    check("proxy: a scoped admin.manage token creates, a Read-only token is refused (token_scope) and so is a write with no Origin from a session", anon.post(b21 + "/Users", headers=scoped, json={"userName": "scoped@example.com"}).status_code == 201
          and anon.get(b21 + "/Users", headers=ro).status_code == 403 and anon.get(b21 + "/Users", headers=ro).json().get("code") == "token_scope"
          and O.client.post(b21 + "/Users", json={"userName": "csrf@example.com"}).status_code == 403)
    check("proxy: the workspace SCIM API answers next to it", anon.get("/api/2.0/preview/scim/v2/Users?count=1", headers=idp).status_code == 200 and anon.get("/api/2.0/preview/scim/v2/Me", headers=idp).status_code == 200)
    check("proxy: the console route for settings and the audit show the account id and the SCIM writes", O.call("GET", "/api/account/audit", params={"action": "user.create", "q": "okta.user"}).json()["total"] >= 1)
    r = anon.get(b21 + "/Users", headers=idp, params={"count": "x"})
    check("proxy: a bad parameter is a 400 SCIM error", is_error(r, 400), r.text[:200])


def main() -> int:
    if "--proxy-only" not in sys.argv:  # a way to iterate on part 2 alone
        in_process()
    L = Launcher()
    try:
        through_the_proxy(L)
    finally:
        L.stop()
    print()
    print(f"{len(failures)} failed" if failures else "all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
