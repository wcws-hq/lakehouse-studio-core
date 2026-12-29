#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for route authorization. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_routes_authz.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled. It enumerates every operation of the OpenAPI
documents of the API (what an environment instance serves) and of the control plane (`/api/environments*`, `/api/account*`), builds a minimal valid body for each one
from its schema (so a handler's own checks run instead of stopping at a 422), and checks that:

  scope map        every operation that is not self-authenticated has a token scope rule (control plane routes included)
  anonymous        a caller with no session gets 401 everywhere except the explicit allow-list PUBLIC below, and every other /api/auth/* route refuses anonymous callers
  state changing   a Viewer and a person with no roles get a client error from every POST, PUT, PATCH and DELETE, never a 2xx and never a 5xx, except the few documented
                   read-only POSTs in READ_ONLY_WRITES (and /api/auth/*, the caller's own credentials and sessions)
  reads            a person with no roles gets a 2xx only from the routes in OPEN_TO_SIGNED_IN: a new route that answers a person who holds no permission must be added there
                   on purpose (data inside is still filtered by object access). No read answers 5xx for a Viewer, a person with no roles or the owner
  fixes            the cases found by this sweep: a malformed table name is a 400, the dashboard notification list is for editors, Catalog suggestions, favorites and
                   recents show only what the caller may see, the server's public address is for engine managers, another person's effective permissions are for identity
                   managers, a repeated role edit or quota override writes nothing new, and the history and conversation lists are capped
"""
import atexit
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-routeauthz-")
atexit.register(shutil.rmtree, HOME, True)  # registered before the app is imported, so it runs after the app's own exit hooks
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access, middleware, passwords, scopes, store  # noqa: E402
from app.env import control_api  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
failures: list[str] = []

# Routes a caller reaches without a session, and why. Everything else under /api/ answers an anonymous caller with 401.
PUBLIC = (
    (r"^/api/health$", "liveness probe"),
    (r"^/api/access-requests(/form)?$", "the public request-access form: anonymous by design, rate limited in the sign-in class per client address"),
    (r"^/api/webhooks/git/", "git provider webhook: authenticated by the repository's signature"),
    (r"^/api/sharing/delta/", "Delta Sharing protocol: the recipient's bearer token, a signed file URL, or the secret of a one-time activation link"),
    (r"^/api/sql/function-callback$", "document functions of a dbt run: the credential minted for the run, loopback only"),
    (r"^/api/auth/(login|login/mfa|login/passkey|login/passkey/options|logout|status|scopes|discover|branding/logo|setup|passkey/signin|passkey/signin/options)$",
     "sign-in steps, sign-out (idempotent), the login page's configuration, the token scope registry and first-run setup (needs the setup code)"),
    (r"^/api/auth/password/(check|forgot|reset|reset/check)$", "password recovery by emailed link; the strength meter"),
    (r"^/api/auth/invites/\{token\}(/accept)?$", "an invitation is proven by its single-use token"),
    (r"^/api/auth/(oidc/(login|callback)|saml/\{cid\}/(login|acs|slo|metadata))$", "single sign-on redirects and assertions: proven by the identity provider"),
    (r"^/api/diagnostics/client-events$", "the browser's error events, also from pre-login pages: a session is attached when there is one, an anonymous caller is held to a tight per-address limit and the workspace can switch anonymous events off (app/diagnostics/ingest.py)"),
)
# Self-authenticated: no token scope can reach them (a token is not the proof they ask for).
SELF_AUTHENTICATED = (r"^/api/webhooks/git/", r"^/api/sharing/delta/", r"^/api/sql/function-callback$", r"^/api/health$", r"^/api/access-requests(/form)?$")
# Writes a Viewer or a person with no roles may make: the route itself changes nothing in the workspace.
READ_ONLY_WRITES = {
    ("POST", "/api/environments/switch"): "choosing the environment to work in",
    ("POST", "/api/export/rows"): "writes back rows the caller already sees as a download",
    ("POST", "/api/dashboards/{dash_id}/datasets/{dataset_id}/run"): "runs a published dataset as the viewer",
    ("POST", "/api/dashboards/{dash_id}/insights"): "describes a published dashboard page as the viewer with the AI model; it reads what the viewer already sees and the router asks CAN_VIEW",
    ("POST", "/api/vector/indexes/{name}/query"): "a search; the route needs catalog.read",
    ("POST", "/api/rbac/assignments/bulk"): "answers 200 with every row listed as failed (checked below: nothing is created)",
    ("POST", "/api/onboarding/selftest"): "probes the platform as the caller: a probe the caller may not run is skipped, and each probe removes what it made (scripts/check_onboarding.py)",
    ("DELETE", "/api/catalog/favorites"): "removes an object from the caller's own list of starred objects (Databricks lets every user star and un-star); the router asks CAN_VIEW when adding",
}
# Routers that keep only the caller's own state (notifications, destinations, push subscriptions, course progress): a read-only role or one with no role may change its own.
# Every other person's rows answer 404 (scripts/check_export_notify_backup.py), and the workspace mail server needs admin under /api/settings.
SELF_SERVICE_PREFIXES = ("/api/notifications", "/api/learn")
# /api/auth/* routes that change only the caller's own credentials and sessions, plus the ones that need no signed-in caller.
SELF_SERVICE_AUTH = re.compile(r"^/api/auth/(session|sessions|trusted-devices|notices|workspaces|email|mfa|linked|password|logout|login|setup|passkey|oidc|saml/\{cid\}|invites/\{token\}|discover)")
ADMIN_AUTH = re.compile(r"^/api/auth/(users|invites$|invites/|sso|saml/connections|saml/metadata|saml/sp)")
STREAMS = (r"^/api/notifications/stream$", r"^/api/docintel/runs/\{run_id\}/events$", r"^/api/dbt/runs/\{run_id\}/stream$", r"^/api/diagnostics/live$", r"^/api/apps/")
NEEDS_DBT_PROJECT = r"^/api/dbt/"  # the temporary workspace has no dbt project to parse
OPEN_TO_SIGNED_IN = set("""
/api/health /api/about /api/agents/status /api/agents/catalog /api/agents /api/ai/status /api/alerts /api/alerts/notifications/variables /api/alerts/schedule/timezones /api/apps/templates /api/apps
/api/apps/resource-types /api/auth/session /api/auth/sessions /api/auth/workspaces /api/auth/status /api/auth/discover /api/auth/me /api/auth/scopes /api/auth/mfa /api/2.0/preview/scim/v2/Me
/api/auth/linked /api/auth/oauth/grants /api/catalog/engines /api/catalog/schemas /api/catalog/tables /api/catalog/columns /api/catalog/tree /api/catalog/suggested /api/catalog/favorites
/api/catalog/recents /api/clouds/providers /api/clouds /api/compute/resources /api/dashboards /api/dashboards/destinations /api/dbt/runs /api/diagnostics/client-config /api/diagnostics/me/export /api/engines
/api/environment/current /api/evals/sets /api/evals/runs /api/experiments/server /api/experiments /api/export/formats /api/export/jobs/{export_id} /api/features/status
/api/features/sources /api/features/entities /api/features/views /api/features/services /api/features/server /api/features/server/logs /api/gateway/overview
/api/gateway/status /api/gateway/keys /api/gateway/usage /api/gateway/logs /api/git/meta /api/git/credentials /api/git/repos /api/git/links/node/{node_id} /api/git/triggers
/api/help/docs /api/help/search /api/history /api/home /api/home/recents /api/workspace/visibility /api/ingestion/capabilities /api/ingestion/pipelines /api/instances /api/jobs/meta /api/jobs
/api/2.1/jobs/list /api/2.1/jobs/runs/list /api/2.1/clusters/list
/api/jobs/runs /api/lakebase/instances /api/learn /api/learn/achievements /api/marketplace/providers /api/marketplace/datasets /api/marketplace/warehouse/schemas
/api/marketplace/installed /api/marketplace/limits /api/mcp/servers /api/mcp/hosted /api/models /api/notifications /api/notifications/unread-count
/api/notifications/settings /api/notifications/toast-prefs /api/notifications/deliveries /api/notifications/destinations /api/notifications/push/public-key
/api/notifications/push/subscriptions /api/notifications/mail-server /api/onboarding/state /api/onboarding/readiness /api/playground/models /api/playground/conversations
/api/policies/compute/meta /api/policies/compute /api/policies/data/tags /api/policies/models/meta /api/policies/models/rules /api/prep/flows /api/prep/tables /api/queries
/api/quotas/me /api/rbac/registry /api/rbac/roles /api/rbac/groups/tree /api/remote/hosts /api/remote/targets /api/serverless/meta /api/serverless/pools /api/serving
/api/sandbox/status /api/settings/whoami /api/settings/workspace /api/settings/tokens /api/settings/token-policy /api/2.0/workspace-conf
/api/settings/notification-destinations /api/skills /api/sql/ai-functions /api/vyx/tables /api/vyx/spaces /api/vyx/editor/chats /api/vyx/editor/chats/latest
/api/warehouses/meta /api/warehouses /api/workspace/tree /api/workspace/nodes /api/workspace/files/limits /api/account/me /api/environments /api/environments/audit
/api/environments/connection-kinds /api/environments/promotions/kinds /api/environments/promotions
""".split())


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


# ---------------------------------------------------------------------------------------------------------------- operations with a minimal valid body

def _ref(schema: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        node: Any = doc
        for part in schema["$ref"].split("/")[1:]:
            node = node[part]
        schema = node
    return schema


def _synth(schema: dict[str, Any], doc: dict[str, Any], top: bool = False, depth: int = 0) -> Any:
    schema = _ref(schema, doc)
    if "default" in schema and not top:
        return schema["default"]
    if "enum" in schema:
        return schema["enum"][0]
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            options = [o for o in schema[key] if _ref(o, doc).get("type") != "null"]
            return _synth(options[0], doc, depth=depth + 1) if options else None
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        required = set(schema.get("required", []))
        return {k: (True if k == "dry_run" else _synth(v, doc, depth=depth + 1)) for k, v in schema.get("properties", {}).items() if k in required or k == "dry_run"}
    if kind == "array":
        return [_synth(schema.get("items", {}), doc, depth=depth + 1) for _ in range(schema.get("minItems", 0))] if depth < 4 else []
    return {"string": "x" * max(1, schema.get("minLength", 1)), "integer": max(1, schema.get("minimum", 1)), "number": max(1.0, schema.get("minimum", 1.0)), "boolean": False}.get(kind, "x")


def operations(application: Any) -> list[dict[str, Any]]:
    doc = application.openapi()
    out = []
    for path, item in doc["paths"].items():
        for method, op in item.items():
            if method not in ("get", "post", "put", "patch", "delete"):
                continue
            params = op.get("parameters", []) + item.get("parameters", [])
            url = path
            for p in (p for p in params if p["in"] == "path"):
                url = url.replace("{" + p["name"] + "}", "1" if _ref(p.get("schema", {}), doc).get("type") in ("integer", "number") else "x")
            query = {p["name"]: _synth(p.get("schema", {}), doc) for p in params if p["in"] == "query" and p.get("required")}
            content = (op.get("requestBody") or {}).get("content", {})
            body = _synth(content["application/json"].get("schema", {}), doc, top=True) if "application/json" in content else None
            out.append({"method": method.upper(), "path": path, "url": url, "query": query, "body": body, "json": "application/json" in content})
    return out


def matches(patterns: tuple[str, ...], path: str) -> bool:
    return any(re.search(p, path) for p in patterns)


def person(username: str, role: str | None) -> tuple[dict[str, Any], TestClient, TestClient]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role) if role else None
    p = settings_store.create_principal("user", username, username, [role_id] if role_id else [], [])
    store.set_hash(p["id"], passwords.hash_password(PASSWORD))
    main = TestClient(app, raise_server_exceptions=False)
    r = main.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    control = TestClient(control_api.api, raise_server_exceptions=False)  # the console is served by the control plane; the session is the person's own
    control.cookies.update(main.cookies)
    return p, main, control


def send(clients: tuple[TestClient, TestClient], surface: str, op: dict[str, Any]) -> Any:
    client = clients[1] if surface == "control" else clients[0]
    kw: dict[str, Any] = {"json": op["body"]} if op["json"] and op["method"] != "GET" and op["body"] is not None else {}
    return client.request(op["method"], op["url"], headers=ORIGIN, params=op["query"] or None, follow_redirects=False, **kw)


def main() -> int:
    limits.save({"enabled": False})
    data_access.set_mode("grants")
    owner_p = settings_store.owner()
    store.set_hash(owner_p["id"], passwords.hash_password(PASSWORD))
    owner = TestClient(app, raise_server_exceptions=False)
    assert owner.post("/api/auth/login", headers=ORIGIN, json={"username": owner_p["username"], "password": PASSWORD}).status_code == 200
    owner_control = TestClient(control_api.api, raise_server_exceptions=False)
    owner_control.cookies.update(owner.cookies)
    viewer_p, viewer, viewer_control = person("viewer@example.com", "Viewer")
    nobody_p, nobody, nobody_control = person("nobody@example.com", None)
    editor_p, editor, _ = person("editor@example.com", "Editor")

    surfaces = [("instance", app, operations(app)), ("control", control_api.api, operations(control_api.api))]
    every = [(s, op) for s, _, ops in surfaces for op in ops]

    # ---- the token scope map covers the control plane too
    unmapped = sorted((op["method"], op["path"]) for _, op in every if not matches(SELF_AUTHENTICATED, op["path"]) and scopes.route_needs(op["method"], op["url"]) is None)
    check(f"scope map: all {len(every)} operations (API and control plane) have a token scope rule", not unmapped, str(unmapped[:6]))

    # ---- state changing routes: a Viewer and a person with no roles
    bad, bulk_created = [], []
    for who, clients in (("viewer", (viewer, viewer_control)), ("nobody", (nobody, nobody_control))):
        for surface, op in every:
            path, method = op["path"], op["method"]
            if method == "GET" or matches(STREAMS, path) or (path.startswith("/api/auth/") and SELF_SERVICE_AUTH.match(path) and not ADMIN_AUTH.match(path)):
                continue
            r = send(clients, surface, op)
            allowed = (method, path) in READ_ONLY_WRITES or path.startswith(SELF_SERVICE_PREFIXES)
            if r.status_code >= 500 or (not allowed and r.status_code < 400):
                bad.append((who, method, path, r.status_code))
            if path == "/api/rbac/assignments/bulk" and r.status_code == 200:
                bulk_created += r.json().get("created", []) + r.json().get("pending", [])
    check("state changing: a Viewer and a person with no roles get a client error from every write route, never a 2xx or 5xx", not bad, str(bad[:8]))
    check("state changing: a bulk role assignment by either creates nothing", not bulk_created)

    # ---- reads: no 5xx for anybody, and the routes that answer a person with no roles are the listed ones
    open_extra, server_errors = [], []
    for who, clients in (("owner", (owner, owner_control)), ("viewer", (viewer, viewer_control)), ("nobody", (nobody, nobody_control))):
        for surface, op in every:
            if op["method"] != "GET" or matches(STREAMS, op["path"]) or (op["path"].startswith("/api/auth/") and who != "nobody"):  # the others' own session routes are the caller's
                continue
            r = send(clients, surface, op)
            if r.status_code >= 500 and not re.search(NEEDS_DBT_PROJECT, op["path"]):
                server_errors.append((who, op["path"], r.status_code))
            if who == "nobody" and 200 <= r.status_code < 300 and op["path"] not in OPEN_TO_SIGNED_IN and not any(re.search(p, op["path"]) for p, _ in PUBLIC):
                open_extra.append(op["path"])
    check("reads: no GET answers 5xx for the owner, a Viewer or a person with no roles", not server_errors, str(server_errors[:6]))
    check("reads: a person with no roles gets a 2xx only from the routes listed in OPEN_TO_SIGNED_IN", not open_extra, str(sorted(set(open_extra))[:8]))

    # ---- anonymous callers
    anon = TestClient(app, raise_server_exceptions=False)
    anon_control = TestClient(control_api.api, raise_server_exceptions=False)
    refused = []
    for surface, op in every:
        r = send((anon, anon_control), surface, op)
        listed = any(re.search(p, op["path"]) for p, _ in PUBLIC)
        if r.status_code >= 500 and not re.search(NEEDS_DBT_PROJECT, op["path"]):
            refused.append((op["method"], op["path"], r.status_code))
        elif not listed and r.status_code != 401:
            refused.append((op["method"], op["path"], r.status_code))
    check("anonymous: every route answers 401 unless it is on the PUBLIC allow-list, and nothing answers 5xx", not refused, str(refused[:8]))
    check("anonymous: every PUBLIC allow-list entry matches a route (no stale entries)", all(any(re.search(p, o["path"]) for _, o in every) for p, _ in PUBLIC))
    check("anonymous: a path outside /api/auth/ that the middleware treats as public is on the allow-list (the /api/auth/ routes are held to the 401 rule above)",
          all(any(re.search(p, o["path"]) for p, _ in PUBLIC) for _, o in every if middleware.is_public(o["path"]) and not o["path"].startswith("/api/auth/")))

    # ---- the cases this sweep found
    check("fix: a malformed table name for the anomaly metrics is a 400, not a 500", viewer.get("/api/anomalies/metrics?table=x").status_code == 400)

    dash = owner.post("/api/dashboards", headers=ORIGIN, json={"name": "routes-authz", "draft": {"datasets": [], "widgets": []}}).json()["id"]
    put = owner.put(f"/api/notifications/dashboards/{dash}/viewers", headers=ORIGIN, json={"emails": ["someone@example.com"]})
    check("fix: an editor reads and writes the notification list of a dashboard", put.status_code == 200 and owner.get(f"/api/notifications/dashboards/{dash}/viewers").json()["emails"] == ["someone@example.com"])
    check("fix: a Viewer and a person with no roles cannot read who a dashboard notifies", viewer.get(f"/api/notifications/dashboards/{dash}/viewers").status_code == 403
          and nobody.get(f"/api/notifications/dashboards/{dash}/viewers").status_code == 403)
    check("fix: the notification list of a dashboard that does not exist is a 404", owner.get("/api/notifications/dashboards/nothing/viewers").status_code == 404)

    made = owner.post("/api/sql/execute", headers=ORIGIN, json={"statement": "create table main.routes_authz_t as select 1 as a"})
    seen = owner.get("/api/catalog/suggested").json()
    fqn = next((i["fqn"] for i in seen if i["name"] == "routes_authz_t"), "")
    owner.put("/api/catalog/favorites", headers=ORIGIN, json={"fqn": fqn})
    owner.post("/api/catalog/recents", headers=ORIGIN, json={"fqn": fqn})
    check("fix: the owner sees the new table in the suggestions, favorites and recents", made.status_code == 200 and bool(fqn)
          and all(any(i["fqn"] == fqn for i in owner.get(f"/api/catalog/{k}").json()) for k in ("suggested", "favorites", "recents")), str(made.text[:120]))
    check("fix: in grants mode a person with no grant sees none of it in the suggestions, favorites and recents",
          all(not any(i["fqn"] == fqn for i in c.get(f"/api/catalog/{k}").json()) for c in (viewer, nobody) for k in ("suggested", "favorites", "recents")))
    check("fix: starring or opening a table the caller cannot see is refused", editor.put("/api/catalog/favorites", headers=ORIGIN, json={"fqn": fqn}).status_code == 403
          and editor.post("/api/catalog/recents", headers=ORIGIN, json={"fqn": fqn}).status_code == 403)

    check("fix: the server's public address is for engine managers (an Editor gets 403 before any lookup)", editor.get("/api/instances/my-ip").status_code == 403)

    detail = f"/api/settings/users/{owner_p['id']}"
    check("fix: another person's profile is for identity readers (403 for an Editor); one's own is always readable, with its permissions",
          editor.get(detail).status_code == 403 and "permissions" in owner.get(detail).json() and "permissions" in editor.get(f"/api/settings/users/{editor_p['id']}").json())

    from app.routers import jobs as jobs_router
    seen_limit: list[int] = []
    original = jobs_router.store.list_runs
    jobs_router.store.list_runs = lambda *a, **k: seen_limit.append(a[-1]) or []  # type: ignore[assignment]
    try:
        owner.get("/api/jobs/runs?limit=-1")
        owner.get("/api/jobs/runs?limit=100000")
    finally:
        jobs_router.store.list_runs = original  # type: ignore[assignment]
    check("fix: the job runs list never reaches the store with a negative or unbounded limit (SQLite reads -1 as no limit)", seen_limit == [1, 2000], str(seen_limit))

    from app.lake import delta as lake_delta
    asked: list[Any] = []
    original_history = lake_delta.history
    lake_delta.history = lambda c, s, t, limit=None: asked.append(limit) or []  # type: ignore[assignment]
    try:
        default = owner.get("/api/delta/table/c/s/t/history").status_code
        too_many, none = owner.get("/api/delta/table/c/s/t/history?limit=10001").status_code, owner.get("/api/delta/table/c/s/t/history?limit=0").status_code
    finally:
        lake_delta.history = original_history  # type: ignore[assignment]
    check("fix: Delta table history returns the newest 1000 commits by default and refuses a limit outside 1 to 10000", asked == [1000] and default == 200 and too_many == 422 and none == 422, f"{asked} {default} {too_many} {none}")

    from app.stores import catalog as catalog_store
    for i in range(1100):
        catalog_store.add_event(fqn, f"STATIC {i}", "routes-authz", ts=f"2030-01-01T00:{i // 60:02d}:{i % 60:02d}+00:00", source_key=f"routes-authz-{i}")
    history = f"/api/catalog/table/{fqn.replace('.', '/')}/history"
    check("fix: the catalog history of a table returns the newest 1000 events by default, and `limit` narrows it",
          len(owner.get(history).json()) == 1000 and len(owner.get(history + "?limit=5").json()) == 5 and owner.get(history + "?limit=0").status_code == 422)

    check("fix: the conversation, chat and evaluation lists take a limit of 1 or more",
          all(owner.get(f"{p}?limit=0").status_code == 422 and owner.get(f"{p}?limit=1").status_code != 422
              for p in ("/api/playground/conversations", "/api/vyx/spaces/x/conversations", "/api/vyx/spaces/x/benchmark-runs", "/api/vyx/editor/chats")))
    from app.stores import ai as ai_store
    check("fix: the Playground list reads one person's conversations only", ai_store.list_conversations(owner_p["id"], True, 1) == [] and ai_store.list_conversations(editor_p["id"], False, 1) == [])

    role = owner.post("/api/rbac/roles", headers=ORIGIN, json={"name": "routes-authz-role", "permissions": ["catalog.read"]}).json()["id"]
    body = {"description": "same", "permissions": ["catalog.read", "docintel.read"]}
    versions = [owner.patch(f"/api/rbac/roles/{role}", headers=ORIGIN, json=body).status_code for _ in range(2)] and len(owner.get(f"/api/rbac/roles/{role}/versions").json())
    check("fix: saving the same role edit twice writes one version", versions == 2, str(versions))

    path = f"/api/quotas/users/{editor_p['id']}"
    limit_body = {"limits": {"sql_seconds_per_day": 500}}
    again = [owner.put(path, headers=ORIGIN, json=limit_body).status_code for _ in range(2)]
    rows = owner.get("/api/settings/audit?action=quota.override.update&limit=50").json()
    check("fix: setting the same quota override twice leaves one audit row", again == [200, 200] and len(rows["items"] if isinstance(rows, dict) else rows) == 1)

    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
