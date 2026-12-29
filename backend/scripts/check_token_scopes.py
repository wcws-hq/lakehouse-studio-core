#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for API token scopes. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_token_scopes.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled. It checks that:

  registry         every rule, preset and MCP tool names real scopes; every route of the OpenAPI document has a rule (or is a documented exception)
  fail closed      a route without a rule, and a scoped token on /api/auth/* other than whoami, is refused
  sql.read         can SELECT, gets 403 on INSERT, DROP, creating jobs, settings and revealing a secret, and sees only the intersected permissions
  read-only sweep  with the Read-only preset, every non-GET route of the app answers 403 (all routes enumerated from the OpenAPI document)
  ceiling          a Viewer cannot mint an Editor-scoped token; unknown scopes, admin scopes without the policy switch and expiry beyond the cap are refused
  account          a scope-limited administrator token holds no account permission: the console answers 403 token_scope and account-wide roles cannot be changed through it;
                   an all-permissions token still acts as its owner
  limits           expired, wrong-address and wrong-environment tokens fail; a revoked or rotated token stops at once
  legacy           a token without scopes keeps working, is listed as legacy, and stops when the policy turns legacy tokens off
  narrowing        editing a token can only narrow it
  mcp              /mcp lists and runs only the tools the token's scopes cover
  audit            denied and sensitive uses are written with the token id and scopes
  kernel           a kernel credential carries the token it was started with
"""
import atexit
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-tokscope-")
atexit.register(shutil.rmtree, HOME, True)  # registered before the app is imported, so it runs after the app's own exit hooks
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access, passwords, permissions, rbac, rbac_admin, scopes, store, tokens  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

data_access.set_mode("open")  # these checks are about token scopes; a new workspace's `grants` mode would also refuse an Editor's CREATE TABLE (scripts/check_rbac.py covers table grants)
failures: list[str] = []
ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
PUBLIC_SELF_AUTHENTICATED = ("/api/webhooks/git/", "/api/sharing/delta/", "/api/sql/function-callback", "/api/access-requests")  # authenticated by their own proof (or public, the request-access form), never by a token
NOT_ROUTES = {"/api/docs", "/api/redoc", "/api/openapi.json", "/api/docs/oauth2-redirect"}  # the interactive docs: denied to scoped tokens on purpose


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, TestClient]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    store.set_hash(p["id"], passwords.hash_password(PASSWORD))
    client = TestClient(app)
    r = client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return p, client


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def mint(session: TestClient, **body) -> dict:
    r = session.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 30, **body})
    assert r.status_code == 201, r.text
    return r.json()


def concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x", path)


def main() -> int:
    owner_p = settings_store.owner()
    store.set_hash(owner_p["id"], passwords.hash_password(PASSWORD))
    admin = TestClient(app)
    assert admin.post("/api/auth/login", headers=ORIGIN, json={"username": owner_p["username"], "password": PASSWORD}).status_code == 200
    editor_p, editor = person("editor@example.com", "Editor")
    viewer_p, viewer = person("viewer@example.com", "Viewer")
    rbac_admin.create_role(owner_p, "Token reader", "Runs SQL read-only and may make tokens", ["catalog.read", "sql.execute", "tokens.create"])
    reader_p, reader = person("reader@example.com", "Token reader")
    anon = TestClient(app)
    anon.__enter__()  # runs the app's lifespan, which the hosted MCP server needs

    # ---- registry
    reg = anon.get("/api/auth/scopes")
    body = reg.json()
    ids = {s["id"] for s in body["scopes"]}
    check("registry: GET /api/auth/scopes is public and lists scopes, areas, presets and rate classes",
          reg.status_code == 200 and len(ids) == len(scopes.SCOPES) and body["presets"] and body["rate_classes"] and "grantable" not in body)
    check("registry: every rule needs only real scopes", all(n in ids or n == scopes.NEVER for r in scopes.RULES for n in r.needs))
    check("registry: every preset and implied scope is real", all(set(p.scopes) <= ids for p in scopes.PRESETS) and all(set(s.implies) <= ids for s in scopes.SCOPES))
    check("registry: every MCP tool maps to a real scope", set(scopes.MCP_TOOL_NEEDS.values()) <= ids)
    check("registry: every scope's grants are real permissions", all(set(s.grants) <= set(permissions.PERMISSIONS) for s in scopes.SCOPES))
    check("registry: a signed-in caller also gets grantable scopes, the policy and the caller's admin flag",
          {"grantable", "policy", "caller"} <= set(editor.get("/api/auth/scopes").json()))
    paths = app.openapi()["paths"]
    operations = [(m.upper(), p) for p, item in paths.items() for m in item if m in ("get", "post", "put", "patch", "delete")]
    unmapped = sorted((m, p) for m, p in operations if not p.startswith(PUBLIC_SELF_AUTHENTICATED) and p not in NOT_ROUTES
                      and scopes.route_needs(m, concrete(p)) is None and p != "/api/health")
    check(f"registry: all {len(operations)} operations of the OpenAPI document have a scope rule", not unmapped, str(unmapped[:8]))
    check("fail closed: a route without a rule is denied", scopes.authorize_route(scopes.make_grant("t", "p", ["catalog.read"]), "GET", "/api/not/a/route") is not None)

    # ---- sql.read
    sql_token = mint(editor, scopes=["sql.read"], comment="sql only")
    h = bearer(sql_token["token"])

    def sql(statement: str, headers=h):
        return anon.post("/api/sql/execute", headers=headers, json={"statement": statement})

    check("sql.read: SELECT works", sql("select 1 as one").status_code == 200, sql("select 1 as one").text[:120])
    r_ins, r_drop, r_create = sql("insert into t values (1)"), sql("drop table t"), sql("create table t as select 1")
    check("sql.read: INSERT, DROP and CREATE get 403", {r_ins.status_code, r_drop.status_code, r_create.status_code} == {403}, f"{r_ins.status_code} {r_drop.status_code} {r_create.status_code}")
    check("sql.read: the refusal names the missing scope", "sql.write" in r_ins.text and r_ins.json().get("code") == "token_scope", r_ins.text[:160])
    check("sql.read: creating a job is 403", anon.post("/api/jobs", headers=h, json={"name": "j", "tasks": []}).status_code == 403)
    check("sql.read: workspace settings are 403", anon.get("/api/settings/workspace", headers=h).status_code == 403)
    check("sql.read: revealing a secret is 403", anon.post("/api/secrets/abc/reveal", headers=h, json={"reason": "x"}).status_code == 403)
    check("sql.read: a token cannot create a token", anon.post("/api/settings/tokens", headers=h, json={"lifetime_days": 1, "scopes": ["sql.read"]}).status_code == 403)
    who = anon.get("/api/settings/whoami", headers=h).json()
    check("sql.read: whoami lists only the intersected permissions and the token",
          set(who["permissions"]) <= {"sql.execute", "warehouses.use", "catalog.read"} and who["token"]["scopes"] == ["sql.read"], str(who.get("permissions")))
    check("sql.read: an unmapped route is denied", anon.get("/api/docs", headers=h).status_code == 403)
    check("sql.read: /api/auth/me is allowed, other /api/auth routes are not",
          anon.get("/api/auth/me", headers=h).status_code == 200 and anon.put("/api/auth/password", headers=h, json={"current_password": "a", "new_password": "b"}).status_code == 403)
    sw = mint(editor, scopes=["sql.write"], comment="sql write")
    check("sql.write: the same statement is not refused by the token", sql("create table scoped_t as select 1 as a", bearer(sw["token"])).status_code == 200)

    # ---- read-only preset sweep
    ro = mint(editor, preset="readonly", comment="readonly")
    ro_h = bearer(ro["token"])
    check("read-only: the preset has no scope that a non-GET route accepts",
          all(scopes.authorize_route(scopes.make_grant("t", "p", list(scopes.PRESET_BY_ID["readonly"].scopes)), m, concrete(p)) is not None for m, p in operations if m != "GET"))
    bad: list[str] = []
    for method, path in operations:
        if method == "GET" or path.startswith(PUBLIC_SELF_AUTHENTICATED):
            continue
        r = anon.request(method, concrete(path), headers=ro_h, json={})
        if r.status_code != 403:
            bad.append(f"{method} {path} -> {r.status_code}")
    check(f"read-only sweep: all {sum(1 for m, p in operations if m != 'GET' and not p.startswith(PUBLIC_SELF_AUTHENTICATED))} non-GET routes answer 403", not bad, "; ".join(bad[:6]))
    wrote = [p for m, p in operations if m != "GET" and p.startswith(PUBLIC_SELF_AUTHENTICATED) and anon.request(m, concrete(p), headers=ro_h, json={}).status_code < 300]
    check("read-only sweep: the self-authenticated public routes do not accept the token as proof", not wrote, str(wrote))
    got = (anon.get("/api/catalog/catalogs", headers=ro_h).status_code, anon.get("/api/jobs", headers=ro_h).status_code)
    check("read-only: GET of mapped read routes reaches the handler (not 401 or 403)", all(s not in (401, 403) for s in got), str(got))

    # ---- ceiling
    check("ceiling: a built-in Viewer holds no tokens.create and gets 403", viewer.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 7, "scopes": ["catalog.read"]}).status_code == 403)
    check("ceiling: a role that may run SQL and make tokens cannot mint sql.write (it lacks catalog.write)", reader.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 7, "scopes": ["sql.write"]}).status_code == 400)
    check("ceiling: ... nor jobs.manage (it lacks code.execute)", reader.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 7, "scopes": ["jobs.manage"]}).status_code == 400)
    check("ceiling: ... but can mint sql.read", reader.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 7, "scopes": ["sql.read"]}).status_code == 201)
    check("ceiling: an unknown scope is rejected", editor.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 7, "scopes": ["sql.read", "nope.read"]}).status_code == 400)
    check("ceiling: a token needs a scope choice", editor.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 7}).status_code == 400)
    check("ceiling: expiry is a required choice", editor.post("/api/settings/tokens", headers=ORIGIN, json={"scopes": ["sql.read"]}).status_code == 400)
    check("ceiling: no expiry is refused while the policy forbids it", editor.post("/api/settings/tokens", headers=ORIGIN, json={"no_expiry": True, "scopes": ["sql.read"]}).status_code == 400)
    check("ceiling: a lifetime above the cap is refused", editor.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 91, "scopes": ["sql.read"]}).status_code == 400)
    check("ceiling: admin scopes are refused for an Editor", editor.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 7, "scopes": ["admin.read"], "allow_admin_scopes": True}).status_code == 400)
    check("ceiling: an administrator is refused admin scopes while the policy switch is off",
          admin.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 7, "scopes": ["admin.read"], "allow_admin_scopes": True}).status_code == 400)
    check("ceiling: an all-permissions token for an administrator is refused while the switch is off",
          admin.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 7, "preset": "all"}).status_code == 400)
    check("ceiling: only an administrator changes the token policy", editor.put("/api/settings/token-policy", headers=ORIGIN, json={"allow_admin_scopes": True}).status_code == 403)
    check("ceiling: an administrator turns admin scopes on", admin.put("/api/settings/token-policy", headers=ORIGIN, json={"allow_admin_scopes": True, "allow_no_expiry": True}).json()["allow_admin_scopes"] is True)
    for label, body in (("true is not accepted as a one day lifetime", {"max_lifetime_days": True}), ("a string is not accepted as a number", {"max_lifetime_days": "30"}),
                        ("1 is not accepted as true", {"allow_no_expiry": 1}), ("yes is not accepted as true", {"enabled": "yes"}), ("a float is not accepted as days", {"max_lifetime_days": 30.5})):
        before = admin.get("/api/settings/token-policy").json()
        r = admin.put("/api/settings/token-policy", headers=ORIGIN, json=body)
        check(f"token policy: {label}", r.status_code == 422 and admin.get("/api/settings/token-policy").json() == before, f"{r.status_code} {r.text[:100]}")
    named = mint(editor, scopes=["catalog.read"], comment="rbac2 \u202eevil\u200b name\x07 ")
    check("token name: bidirectional overrides, zero-width and control characters are dropped when a token is created", named["comment"] == "rbac2 evil name", repr(named["comment"]))
    renamed = editor.patch(f"/api/settings/tokens/{named['id']}", headers=ORIGIN, json={"comment": "\u2066a\u202eb\u2069"}).json()
    check("token name: ... and when it is renamed", renamed["comment"] == "ab", repr(renamed.get("comment")))
    rotated = editor.post(f"/api/settings/tokens/{named['id']}/rotate", headers=ORIGIN, json={"comment": "c\ufeffd"}).json()
    check("token name: ... and when it is rotated", rotated["comment"] == "cd", repr(rotated.get("comment")))
    check("ceiling: the tick is still required", admin.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 7, "scopes": ["admin.read"]}).status_code == 400)
    admin_read = mint(admin, scopes=["admin.read"], allow_admin_scopes=True)
    check("ceiling: admin.read then reads settings but cannot change them",
          anon.get("/api/settings/workspace", headers=bearer(admin_read["token"])).status_code == 200 and anon.put("/api/settings/workspace", headers=bearer(admin_read["token"]), json={"values": {}}).status_code == 403)
    admin_sql = mint(admin, scopes=["sql.read"], comment="admin sql")
    check("ceiling: an administrator's token without admin scopes is not an administrator",
          "admin.manage" not in anon.get("/api/settings/whoami", headers=bearer(admin_sql["token"])).json()["permissions"]
          and anon.post("/api/settings/service-principals", headers=bearer(admin_sql["token"]), json={"username": "sp"}).status_code == 403)
    check("ceiling: no expiry works once the policy allows it", admin.post("/api/settings/tokens", headers=ORIGIN, json={"no_expiry": True, "scopes": ["catalog.read"]}).json().get("expires_at", 1) is None)

    # ---- account standing never comes through a scope-limited token
    from app.env import control_api  # noqa: E402

    console = TestClient(control_api.api)  # the account console is served by the control plane
    admin_scoped = mint(admin, scopes=["admin.read", "admin.manage"], allow_admin_scopes=True, comment="scoped admin")
    admin_all = mint(admin, preset="all", allow_admin_scopes=True, comment="everything")
    scoped_grant, full_grant = scopes.make_grant("t1", owner_p["id"], ["admin.read", "admin.manage"]), scopes.make_grant("t2", owner_p["id"], ["*"])
    check("account: the route table denies the whole console to scoped tokens", all(scopes.match_rule(m, "/api/account/users").needs == (scopes.NEVER,) for m in ("GET", "POST", "PATCH", "DELETE")))
    check("account: ... even one that holds both administrator scopes, and an all-permissions token is not covered by the table",
          all(scopes.authorize_route(scoped_grant, m, "/api/account/users") is not None for m in ("GET", "POST", "PATCH", "DELETE")) and scopes.authorize_route(full_grant, "GET", "/api/account/users") is None)
    r = console.get("/api/account/users", headers=bearer(admin_scoped["token"]))
    check("account: a scoped administrator token gets 403 token_scope from the console", r.status_code == 403 and r.json().get("code") == "token_scope", r.text[:120])
    r = console.post("/api/account/users", headers=bearer(admin_scoped["token"]), json={"username": "tokmade@example.com", "password": PASSWORD + "9"})
    check("account: ... also when it tries to create an account", r.status_code == 403 and r.json().get("code") == "token_scope" and not settings_store.principal_by_username("tokmade@example.com"), r.text[:120])
    check("account: an all-permissions token acts as its owner in the console (its documented meaning)", console.get("/api/account/users", headers=bearer(admin_all["token"])).status_code == 200)
    with scopes.granted(scoped_grant):
        check("account: a scoped token holds no account permission and manages no account scope",
              not rbac.account_permissions(owner_p["id"]) and not rbac.is_account_admin(owner_p["id"]) and not rbac_admin.can_manage(owner_p, "account", None))
    with scopes.granted(full_grant):
        check("account: ... an all-permissions token keeps them", rbac.is_account_admin(owner_p["id"]) and rbac_admin.can_manage(owner_p, "account", None))
    editor_role = next(r["id"] for r in settings_store.list_roles() if r["name"] == "Editor")
    r = anon.patch(f"/api/settings/users/{viewer_p['id']}", headers=bearer(admin_scoped["token"]), json={"roles": [editor_role]})
    check("account: a scoped administrator token cannot change account-wide roles through the settings forms", r.status_code == 403, r.text[:120])
    r = admin.patch(f"/api/settings/users/{viewer_p['id']}", headers=ORIGIN, json={"roles": [next(x["id"] for x in settings_store.list_roles() if x["name"] == "Viewer")]})
    check("account: ... while the owner's own session can", r.status_code == 200, r.text[:120])

    # ---- asking, querying and commenting: the role gate lets a read-only role post these with an object grant (app/auth/object_posts.py); a token still needs the route's own scope
    from app.auth import object_posts  # noqa: E402

    samples = [("POST", "/api/playground/conversations", "ai.query"), ("POST", "/api/playground/conversations/x/send", "ai.query"), ("DELETE", "/api/playground/conversations/x", "ai.query"),
               ("DELETE", "/api/playground/conversations/x/panels/0", "ai.query"), ("DELETE", "/api/playground/conversations/x/panels/0/messages", "ai.query"),
               ("POST", "/api/gateway/models/x/query", "gateway.query"), ("POST", "/api/serving/x/invocations", "ml.serve"), ("POST", "/api/vyx/spaces/x/chat", "ai.query"),
               ("POST", "/api/vyx/conversations/x/stop", "ai.query"), ("POST", "/api/workspace/notebooks/x/comments", "workspace.write"),
               ("POST", "/api/workspace/notebooks/x/comments/y/resolve", "workspace.write"), ("DELETE", "/api/workspace/notebooks/x/comments/y", "workspace.write")]
    check("query posts: every entry of the role gate's allow-list has a sample here, and every sample is an entry", all(any(m in e.methods and e.pattern.match(p) for m, p, _ in samples) for e in object_posts.POSTS)
          and all(any(m in e.methods and e.pattern.match(p) for e in object_posts.POSTS) for m, p, _ in samples))
    check("query posts: each one needs the scope of its area, never a read scope", all(scopes.route_needs(m, p) == (need,) for m, p, need in samples), str([(m, p, scopes.route_needs(m, p)) for m, p, _ in samples]))
    query_grants = {need: scopes.make_grant(f"t-{need}", viewer_p["id"], [need]) for need in {n for _, _, n in samples}}
    read_only_grant = scopes.make_grant("t-ro2", viewer_p["id"], list(scopes.PRESET_BY_ID["readonly"].scopes))
    check("query posts: the read-only preset and a token holding a different area's scope are refused on every one (403 token_scope before the role gate)",
          all(scopes.authorize_route(read_only_grant, m, p) is not None and all(scopes.authorize_route(g, m, p) is not None for n, g in query_grants.items() if n != need) for m, p, need in samples))
    check("query posts: only the matching scope passes the token gate", all(scopes.authorize_route(query_grants[need], m, p) is None for m, p, need in samples))
    viewer_can = set(scopes.grantable(set(rbac.effective_permissions(viewer_p["id"])), admin_ok=False))
    check("query posts: a Viewer can hold gateway.query and ml.serve (they need only catalog.read); ai.query and workspace.write need permissions it does not hold",
          {"gateway.query", "ml.serve"} <= viewer_can and not {"ai.query", "workspace.write"} & viewer_can)
    sweep_bad = [f"{m} {p} -> {r.status_code}" for m, p, _ in samples for r in [anon.request(m, p, headers=ro_h, json={})] if r.status_code != 403 or r.json().get("code") != "token_scope"]
    check("query posts: a read-only token on each of them answers 403 token_scope", not sweep_bad, "; ".join(sweep_bad[:5]))
    viewer_gateway = bearer(settings_store.create_token(viewer_p["id"], creator=viewer_p, comment="viewer gateway", lifetime_days=1, scopes=["gateway.query"])[1])
    r = anon.post("/api/playground/conversations", headers=viewer_gateway, json={"config": {"panels": [{"model": "x"}]}})
    check("query posts: a Viewer's gateway.query token cannot use the Playground (needs ai.query: 403 token_scope)", r.status_code == 403 and r.json().get("code") == "token_scope", r.text[:160])
    viewer_serve = bearer(settings_store.create_token(viewer_p["id"], creator=viewer_p, comment="viewer serve", lifetime_days=1, scopes=["ml.serve"])[1])
    r = anon.post("/api/serving/nope/invocations", headers=viewer_serve, json={"inputs": [[1]]})
    check("query posts: a Viewer's ml.serve token reaches the role gate, which refuses it with no grant on the endpoint (403 read-only, not token_scope)", r.status_code == 403 and r.json().get("code") != "token_scope" and "read-only" in r.text, r.text[:160])
    r = anon.post("/api/gateway/models/nope/query", headers=viewer_gateway, json={"messages": [{"role": "user", "content": "hi"}]})
    check("query posts: ... while gateway.query reaches the gate, which refuses a Viewer with no grant on the alias (403 read-only, not token_scope)", r.status_code == 403 and r.json().get("code") != "token_scope", r.text[:160])

    # ---- AI governance and AI data protection (/api/ai-governance, /api/ai-protection)
    ai_read, ai_manage = scopes.make_grant("t-air", owner_p["id"], ["admin.read"]), scopes.make_grant("t-aim", owner_p["id"], ["admin.read", "admin.manage"])
    ai_query, ai_ro = scopes.make_grant("t-aiq", owner_p["id"], ["ai.query"]), scopes.make_grant("t-ro", owner_p["id"], list(scopes.PRESET_BY_ID["readonly"].scopes))
    denied = lambda g, m, p: scopes.authorize_route(g, m, p) is not None  # noqa: E731
    check("ai governance: reads need admin.read and changes admin.manage (both administrator scopes)",
          scopes.route_needs("GET", "/api/ai-governance/templates") == ("admin.read",) and scopes.route_needs("POST", "/api/ai-governance/templates") == ("admin.manage",)
          and scopes.route_needs("GET", "/api/ai-protection/status") == ("admin.read",) and scopes.route_needs("PUT", "/api/ai-protection/settings") == ("admin.manage",)
          and all(scopes.BY_ID[s].restricted for s in ("admin.read", "admin.manage")))
    check("ai governance: admin.read reads activity and the effective policy but cannot create a template or change a setting",
          not denied(ai_read, "GET", "/api/ai-governance/activity/summary") and not denied(ai_read, "GET", "/api/ai-governance/effective")
          and denied(ai_read, "POST", "/api/ai-governance/templates") and denied(ai_read, "PUT", "/api/ai-protection/settings") and denied(ai_read, "POST", "/api/ai-governance/test-prompt"))
    check("ai governance: admin.manage may change policy and run a migration", not denied(ai_manage, "POST", "/api/ai-governance/templates") and not denied(ai_manage, "POST", "/api/ai-protection/migration"))
    check("ai governance: an ai.query token is refused on both prefixes, reads and writes",
          all(denied(ai_query, m, p) for m in ("GET", "POST") for p in ("/api/ai-governance/activity/summary", "/api/ai-governance/templates", "/api/ai-protection/status", "/api/ai-protection/migration")))
    check("ai governance: the read-only preset cannot change either prefix", all(denied(ai_ro, m, p) for m in ("POST", "PUT", "DELETE") for p in ("/api/ai-governance/templates", "/api/ai-protection/settings")))
    never_paths = [("GET", "/api/ai-protection/legal-access/log"), ("POST", "/api/ai-protection/legal-access"), ("POST", "/api/ai-protection/rotate/data-key"), ("POST", "/api/ai-protection/rotate/master-key"),
                   ("POST", "/api/ai-protection/erase-user"), ("POST", "/api/ai-protection/export-recovery-bundle"), ("POST", "/api/ai-protection/import-recovery-bundle"),
                   ("GET", "/api/ai-protection/provider"), ("PUT", "/api/ai-protection/provider"), ("POST", "/api/ai-protection/provider/test")]
    full = scopes.make_grant("t-full", owner_p["id"], ["*"])
    check("ai governance: legal access, key rotation, erase, recovery bundles and the key provider are sessions only: no scoped token passes, not even both administrator scopes",
          all(scopes.route_needs(m, p) == (scopes.NEVER,) and all(denied(g, m, p) for g in (ai_read, ai_manage, ai_query, ai_ro)) for m, p in never_paths))
    check("ai governance: the key custody routes are denied before the broader prefix would allow them (first match wins)",
          scopes.route_needs("POST", "/api/ai-protection/rotate/data-key") != scopes.route_needs("POST", "/api/ai-protection/migration"))
    check("ai governance: the permissions are capped by the token: admin.read holds only ai.activity.read, admin.manage both",
          {"ai.activity.read", "ai.governance.manage"} & scopes.permission_cap(ai_read.scopes) == {"ai.activity.read"}
          and {"ai.activity.read", "ai.governance.manage"} <= scopes.permission_cap(ai_manage.scopes) and "ai.governance.manage" not in scopes.permission_cap(ai_query.scopes))
    if "/api/ai-governance/templates" in paths and "/api/ai-protection/status" in paths:  # the live routes: the gate, then the handler
        t_read, t_manage, t_query = (bearer(admin_read["token"]), bearer(admin_scoped["token"]), bearer(mint(admin, scopes=["ai.query"], comment="ai query")["token"]))
        r = anon.post("/api/ai-governance/templates", headers=t_read, json={})
        check("ai governance: an admin.read token POSTing a template gets 403 token_scope", r.status_code == 403 and r.json().get("code") == "token_scope" and "admin.manage" in r.text, r.text[:160])
        check("ai governance: an admin.read token reads activity (the handler answers)", anon.get("/api/ai-governance/activity/summary", headers=t_read).status_code == 200)
        check("ai governance: an admin.read token reads protection status", anon.get("/api/ai-protection/status", headers=t_read).status_code == 200)
        check("ai governance: an ai.query token gets 403 token_scope on both prefixes",
              all(anon.get(p, headers=t_query).status_code == 403 and anon.get(p, headers=t_query).json().get("code") == "token_scope"
                  for p in ("/api/ai-governance/templates", "/api/ai-governance/activity/summary", "/api/ai-protection/status")))
        check("ai governance: legal access with a scoped administrator token is 403 token_scope, for the read and the write",
              all(r.status_code == 403 and r.json().get("code") == "token_scope" for r in (anon.get("/api/ai-protection/legal-access/log", headers=t_manage),
                                                                                         anon.post("/api/ai-protection/legal-access", headers=t_manage, json={"user_id": "x", "reason": "check"}))))
        check("ai governance: key rotation with a scoped administrator token is 403 token_scope", anon.post("/api/ai-protection/rotate/data-key", headers=t_manage, json={}).status_code == 403)
        who = anon.get("/api/settings/whoami", headers=t_read).json()["permissions"]
        check("ai governance: whoami under admin.read lists ai.activity.read and not ai.governance.manage", "ai.activity.read" in who and "ai.governance.manage" not in who, str(who))
        check("ai governance: an all-permissions token acts as its owner on legal access (its documented meaning, same as secret reveal)", scopes.route_needs("POST", "/api/ai-protection/legal-access") == (scopes.NEVER,)
              and scopes.authorize_route(full, "POST", "/api/ai-protection/legal-access") is None)

    # ---- limits
    expired = mint(editor, scopes=["catalog.read"])
    with sqlite3.connect(settings_store.IDENTITY_PATH) as c:
        c.execute("update tokens set expires_at='2000-01-01T00:00:00+00:00' where id=?", (expired["id"],))
    check("limits: an expired token is 401", anon.get("/api/settings/whoami", headers=bearer(expired["token"])).status_code == 401)
    ip_tok = mint(editor, scopes=["catalog.read"], ip_allowlist=["10.0.0.0/8"])
    inside, outside = TestClient(app, client=("10.1.2.3", 5000)), TestClient(app, client=("192.168.1.9", 5000))
    check("limits: a token works from an allowed address", inside.get("/api/settings/whoami", headers=bearer(ip_tok["token"])).status_code == 200)
    wrong_ip = outside.get("/api/settings/whoami", headers=bearer(ip_tok["token"]))
    check("limits: a token from another address is 403 token_ip_not_allowed", wrong_ip.status_code == 403 and wrong_ip.json().get("code") == "token_ip_not_allowed", wrong_ip.text[:120])
    env_tok = mint(editor, scopes=["catalog.read"])
    with sqlite3.connect(settings_store.IDENTITY_PATH) as c:
        c.execute("update tokens set environments=? where id=?", (json.dumps(["qa"]), env_tok["id"]))
    check("limits: a token is valid in its environment", settings_store.authenticate_token(env_tok["token"], env="qa") is not None)
    try:
        settings_store.authenticate_token(env_tok["token"], env="dev")
        wrong_env = None
    except settings_store.TokenDenied as e:
        wrong_env = e
    check("limits: a token in another environment is refused with token_environment_not_allowed", wrong_env is not None and wrong_env.code == "token_environment_not_allowed" and wrong_env.status == 403)
    check("limits: an instance behind the proxy checks the token's environment again", settings_store.principal_for_token(env_tok["id"], client_ip="1.1.1.1", env="qa") is not None)
    try:
        settings_store.principal_for_token(env_tok["id"], client_ip="1.1.1.1", env="dev")
        again = True
    except settings_store.TokenDenied:
        again = False
    check("limits: ... and refuses another environment", not again)
    rev = mint(editor, scopes=["catalog.read"])
    check("limits: a token works before it is revoked", anon.get("/api/settings/whoami", headers=bearer(rev["token"])).status_code == 200)
    editor.delete(f"/api/settings/tokens/{rev['id']}", headers=ORIGIN)
    check("limits: a revoked token is 401", anon.get("/api/settings/whoami", headers=bearer(rev["token"])).status_code == 401)
    rot = mint(editor, scopes=["catalog.read"])
    new = editor.post(f"/api/settings/tokens/{rot['id']}/rotate", headers=ORIGIN, json={}).json()
    check("limits: after rotation the old secret fails and the new one works with the same scopes",
          anon.get("/api/settings/whoami", headers=bearer(rot["token"])).status_code == 401 and anon.get("/api/settings/whoami", headers=bearer(new["token"])).json()["token"]["scopes"] == ["catalog.read"])
    last = [t for t in editor.get("/api/settings/tokens").json() if t["id"] == ip_tok["id"]][0]
    check("limits: last use time and address are recorded", last["last_used_at"] and last["last_used_ip"] == "10.1.2.3", str(last))

    # ---- legacy
    legacy_secret = "lks_" + "legacy" * 8
    with sqlite3.connect(settings_store.IDENTITY_PATH) as c:
        c.execute("insert into tokens (id,principal_id,comment,prefix,hash,created_at) values ('legacy1',?,?,?,?,?)",  # recent: a token idle for 90 days is revoked
                  (editor_p["id"], "old token", "lks_lega", settings_store._hash(legacy_secret), settings_store._now()))
    check("legacy: a token from before scopes still works", anon.post("/api/sql/execute", headers=bearer(legacy_secret), json={"statement": "create table legacy_t as select 1"}).status_code == 200)
    listed = [t for t in editor.get("/api/settings/tokens").json() if t["id"] == "legacy1"][0]
    check("legacy: it is listed as legacy full access", listed["legacy"] is True and listed["all_permissions"] is True and listed["risk"] == "admin" and listed["scopes"] == [])
    check("legacy: rotating it without choosing scopes is refused", editor.post("/api/settings/tokens/legacy1/rotate", headers=ORIGIN, json={}).status_code == 400)
    admin.put("/api/settings/token-policy", headers=ORIGIN, json={"disable_legacy": True})
    off = anon.get("/api/settings/whoami", headers=bearer(legacy_secret))
    check("legacy: the admin switch turns legacy tokens off (401 token_legacy_disabled)", off.status_code == 401 and off.json().get("code") == "token_legacy_disabled", off.text[:120])
    check("legacy: scoped tokens are unaffected by the switch", anon.get("/api/settings/whoami", headers=h).status_code == 200)
    rotated = editor.post("/api/settings/tokens/legacy1/rotate", headers=ORIGIN, json={"preset": "analyst", "lifetime_days": 30}).json()
    check("legacy: rotating with a preset ends legacy status and the new secret works",
          rotated["legacy"] is False and rotated["preset"] == "analyst" and anon.get("/api/settings/whoami", headers=bearer(rotated["token"])).status_code == 200)
    admin.put("/api/settings/token-policy", headers=ORIGIN, json={"disable_legacy": False})

    # ---- narrowing
    wide = mint(editor, preset="developer", comment="to narrow")
    check("narrowing: editing cannot add a scope", editor.patch(f"/api/settings/tokens/{wide['id']}", headers=ORIGIN, json={"scopes": ["jobs.manage", "ai.manage"]}).status_code == 400)
    narrowed = editor.patch(f"/api/settings/tokens/{wide['id']}", headers=ORIGIN, json={"scopes": ["jobs.read", "catalog.read"]})
    check("narrowing: editing can remove scopes", narrowed.status_code == 200 and narrowed.json()["effective_scopes"] == ["catalog.read", "jobs.read"] and narrowed.json()["preset"] == "custom", narrowed.text[:160])
    check("narrowing: the address list can only shrink",
          editor.patch(f"/api/settings/tokens/{ip_tok['id']}", headers=ORIGIN, json={"ip_allowlist": ["0.0.0.0/0"]}).status_code == 400
          and editor.patch(f"/api/settings/tokens/{ip_tok['id']}", headers=ORIGIN, json={"ip_allowlist": ["10.1.0.0/16"]}).status_code == 200)
    check("narrowing: the expiry can only come forward", editor.patch(f"/api/settings/tokens/{wide['id']}", headers=ORIGIN, json={"lifetime_days": 60}).status_code == 400
          and editor.patch(f"/api/settings/tokens/{wide['id']}", headers=ORIGIN, json={"lifetime_days": 5}).status_code == 200)
    check("narrowing: the rate class can only get stricter", editor.patch(f"/api/settings/tokens/{wide['id']}", headers=ORIGIN, json={"rate_class": "minimal"}).status_code == 200
          and editor.patch(f"/api/settings/tokens/{wide['id']}", headers=ORIGIN, json={"rate_class": "standard"}).status_code == 400)
    check("narrowing: a token cannot edit or rotate tokens", anon.patch(f"/api/settings/tokens/{wide['id']}", headers=bearer(admin_read["token"]), json={"comment": "x"}).status_code == 403)
    check("narrowing: another user cannot edit someone's token", viewer.patch(f"/api/settings/tokens/{wide['id']}", headers=ORIGIN, json={"comment": "x"}).status_code == 403)
    preview = editor.post("/api/settings/tokens/preview", headers=ORIGIN, json={"scopes": ["sql.write", "admin.read"]}).json()
    check("preview: the permission list is the owner's permissions intersected with the scopes, and unavailable scopes say why",
          set(preview["permissions"]) == {"sql.execute", "warehouses.use", "catalog.read", "catalog.write"} and preview["not_grantable"] and preview["not_grantable"][0]["scope"] == "admin.read", str(preview))

    # ---- ACL ceiling and permission helpers
    from app.routers import ml_permissions
    grant = scopes.make_grant("tid", editor_p["id"], ["ml.read"])
    with scopes.granted(grant):
        check("ceiling: ml.read cannot hold CAN_EDIT on an experiment, even with no access list", not ml_permissions.has_level(editor_p, "experiment", "e1", "CAN_EDIT")
              and not ml_permissions.has_level(editor_p, "experiment", "e1", "CAN_MANAGE"))
        check("ceiling: ... and the same principal is not an administrator or a code runner while the grant is active",
              not rbac.has_permission(editor_p["id"], "code.execute") and rbac.has_permission(editor_p["id"], "catalog.read"))
    check("ceiling: outside the request the owner has the permission again", rbac.has_permission(editor_p["id"], "code.execute"))

    # ---- ingestion pipelines: every object kind has a scope family (one without it would give a scoped token no level at all), and the pipeline's ceilings
    from app.stores import ml as ml_store
    check("ceiling: every object kind of the resolver has a scope family in ACL_CEILING", all(kind in scopes.ACL_CEILING for kind in permissions.OBJECT_KINDS),
          str([kind for kind in permissions.OBJECT_KINDS if kind not in scopes.ACL_CEILING]))
    pipeline_levels = permissions.LEVELS["ingestion-pipeline"]
    ml_store.set_owner("ingestion-pipeline", "910001", editor_p["username"])

    def pipeline_levels_held(scope_ids: list[str]) -> list[str]:
        with scopes.granted(scopes.make_grant("tid-ingest", editor_p["id"], scope_ids)):
            return [lv for lv in pipeline_levels if rbac.can_object(editor_p["id"], "ingestion-pipeline", "910001", lv)]

    check("ceiling: ingest.read holds CAN_VIEW on the pipeline its holder created and nothing more", pipeline_levels_held(["ingest.read"]) == ["CAN_VIEW"], str(pipeline_levels_held(["ingest.read"])))
    check("ceiling: ingest.write holds every level (the creator manages)", pipeline_levels_held(["ingest.write"]) == list(pipeline_levels), str(pipeline_levels_held(["ingest.write"])))
    check("ceiling: scopes of other families (ml.write, jobs.manage, ai.manage) hold no level on a pipeline", pipeline_levels_held(["ml.write", "jobs.manage", "ai.manage"]) == [])
    check("ceiling: ... and the creator holds every level again outside the token's request", [lv for lv in pipeline_levels if rbac.can_object(editor_p["id"], "ingestion-pipeline", "910001", lv)] == list(pipeline_levels))
    ml_store.delete_acl("ingestion-pipeline", "910001")
    check("ceiling: a pipeline whose record was deleted is closed to its former creator", not rbac.can_object(editor_p["id"], "ingestion-pipeline", "910001", "CAN_VIEW"))

    # ---- shell.execute and apps.create fail closed: only the scopes that carry them grant them, and the owner's role still caps the token
    both = {"shell.execute", "apps.create"}

    def holds(pid: str, scope_ids: list[str]) -> set[str]:
        with scopes.granted(scopes.make_grant("tid-build", pid, scope_ids)):
            return {p for p in both if rbac.has_permission(pid, p)}

    check("build permissions: exactly workspace.run, jobs.run, jobs.manage and apps.manage list them in their grants (admin.manage reaches them by implying those)",
          {s.id for s in scopes.SCOPES if both & set(s.grants)} == {"workspace.run", "jobs.run", "jobs.manage", "apps.manage"})
    check("build permissions: an owner's token with any other scope holds neither (SQL, catalog, workspace edit, dbt, AI, apps use and read)",
          all(not holds(owner_p["id"], [s]) for s in ("sql.read", "sql.write", "catalog.write", "workspace.write", "dbt.run", "ai.manage", "apps.read", "apps.use", "jobs.read")))
    check("build permissions: workspace.run, jobs.run and jobs.manage carry shell.execute and not apps.create", all(holds(owner_p["id"], [s]) == {"shell.execute"} for s in ("workspace.run", "jobs.run", "jobs.manage")))
    check("build permissions: apps.manage carries apps.create and not shell.execute", holds(owner_p["id"], ["apps.manage"]) == {"apps.create"})
    check("build permissions: an Editor's token with those scopes holds neither, because the role does not", all(not holds(editor_p["id"], [s]) for s in ("workspace.run", "jobs.run", "jobs.manage", "apps.manage")))
    check("build permissions: an Editor cannot mint apps.manage (it needs apps.create), and still mints workspace.run for Python and SQL",
          editor.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 7, "scopes": ["apps.manage"]}).status_code == 400
          and editor.post("/api/settings/tokens", headers=ORIGIN, json={"lifetime_days": 7, "scopes": ["workspace.run"]}).status_code == 201)

    # ---- kernel credential
    with scopes.granted(scopes.make_grant("tid-k", editor_p["id"], ["sql.read"])):
        credential = tokens.mint_kernel_credential(editor_p["id"])
    check("kernel: the credential carries the token's id", tokens.verify_kernel_credential(credential, 60) == (editor_p["id"], "tid-k"))
    check("kernel: a credential minted outside a token carries none", tokens.verify_kernel_credential(tokens.mint_kernel_credential(editor_p["id"]), 60) == (editor_p["id"], None))
    kernel_tok = mint(editor, scopes=["sql.read"], comment="kernel")
    with scopes.granted(scopes.make_grant(kernel_tok["id"], editor_p["id"], ["sql.read"])):
        k = tokens.mint_kernel_credential(editor_p["id"])
    kh = {"X-Lakehouse-Kernel": k}
    check("kernel: the kernel's sql() keeps the token's read-only limit",
          anon.post("/api/sql/execute", headers=kh, json={"statement": "select 1"}).status_code == 200 and anon.post("/api/sql/execute", headers=kh, json={"statement": "drop table scoped_t"}).status_code == 403)
    editor.delete(f"/api/settings/tokens/{kernel_tok['id']}", headers=ORIGIN)
    check("kernel: revoking the token stops its kernels", anon.post("/api/sql/execute", headers=kh, json={"statement": "select 1"}).status_code == 401)

    # ---- mcp
    mcp_headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Host": "localhost:8000"}

    def rpc(token: str, method: str, params: dict | None = None):
        r = anon.post("/mcp", headers={**bearer(token), **mcp_headers}, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
        return r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else {})

    code, listing = rpc(sql_token["token"], "tools/list")
    names = {t["name"] for t in listing.get("result", {}).get("tools", [])}
    check("mcp: tools/list shows only tools the scopes cover", code == 200 and names == {"run_sql", "query_history"}, str(names))
    code, called = rpc(sql_token["token"], "tools/call", {"name": "run_sql", "arguments": {"sql": "select 1 as one"}})
    check("mcp: run_sql (read-only) works", code == 200 and not called["result"].get("isError"), str(called)[:200])
    code, denied = rpc(sql_token["token"], "tools/call", {"name": "run_sql", "arguments": {"sql": "drop table scoped_t", "read_only": False}})
    check("mcp: a write through run_sql is refused with the missing scope", denied["result"].get("isError") and "sql.write" in json.dumps(denied), str(denied)[:200])
    code, other = rpc(sql_token["token"], "tools/call", {"name": "vector_search", "arguments": {"index": "x", "query": "y"}})
    check("mcp: a tool outside the scopes is refused", other["result"].get("isError") and "vector.query" in json.dumps(other), str(other)[:200])
    code, unknown = rpc(sql_token["token"], "tools/call", {"name": "not_a_tool", "arguments": {}})
    check("mcp: an unmapped tool is refused", unknown["result"].get("isError"), str(unknown)[:200])
    code, _ = rpc(editor_secret := mint(editor, scopes=["sql.read"], ip_allowlist=["10.0.0.0/8"])["token"], "tools/list")
    check("mcp: the address list applies to /mcp too", code == 403)

    # ---- audit
    def audit_rows(action: str) -> list[dict]:
        rows = settings_store.query_audit(None, action, None, 500, 0)
        return [{**r, "details": r["details"] if isinstance(r["details"], dict) else json.loads(r["details"] or "{}")} for r in (rows["items"] if isinstance(rows, dict) else rows)]

    detail = next((r["details"] for r in audit_rows("token.denied") if "path" in r["details"]), {})
    check("audit: refusals record the token id, its scopes and the scopes it lacked", bool(detail.get("token_id")) and "scopes" in detail and "needs" in detail, str(detail))
    anon.post("/api/jobs", headers=bearer(mint(editor, scopes=["jobs.manage"])["token"]), json={"name": "audit job", "tasks": []})
    used = [r["details"] for r in audit_rows("token.use")]
    check("audit: a use of a sensitive route records the token id and scopes", any(u.get("path") == "/api/jobs" and u.get("token_id") and u.get("scopes") == ["jobs.manage"] for u in used), str(used[:3]))
    check("audit: mcp tool calls are recorded with the token", any(u.get("via") == "mcp" and u.get("token_id") and u.get("scopes") == ["sql.read"] for u in used), str(used[:3]))
    check("audit: creation records the scopes, expiry and limits", any({"scopes", "expires_at", "ip_allowlist", "environments", "rate_class"} <= set(r["details"]) for r in audit_rows("token.create")))

    # ---- rate class
    from app.ops import limits
    grant_state = {"state": {"principal": {"id": editor_p["id"], "username": "e", "token": {"id": "tr", "rate_class": "minimal"}}}, "type": "http", "method": "GET", "path": "/api/jobs"}
    limits.reset()
    hits = [limits.check(dict(grant_state)) for _ in range(80)]
    check("rate class: a minimal token is limited to a twentieth of the read limit on its own counter", hits[:75] == [None] * 75 and hits[-1] is not None and limits.check({**grant_state, "state": {"principal": {"id": editor_p["id"], "username": "e"}}}) is None)

    anon.__exit__(None, None, None)
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
