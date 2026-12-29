# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pagination seed, area `identity`: invites, linked identities, SAML connections, role assignments, approvals, secrets, quotas, destinations, push subscriptions, diagnostics.

`seed(ctx)` runs after the base seeding of check_pagination.py (users, groups, tokens, roles, notifications exist). Each kind is created through the app's own route
where an API token may do it, and through the store the route itself calls where the route insists on a browser session (role assignments, SP secrets).
"""
import time
import uuid

from app.auth import rbac_admin
from app.auth import store as auth_store
from app.stores import ml as ml_store
from app.stores import oauth_m2m
from app.stores import settings as settings_store

N = 28
PASSWORD = "Pagination-Seed-Passw0rd!x1"


def _letters(i: int) -> str:
    """A label that differs in letters only: diagnostics groups equal failures by a message template that folds digits."""
    out = ""
    for _ in range(2):
        out += chr(ord("a") + i % 26)
        i //= 26
    return out + "x" * (i % 3)


def _role(name: str) -> dict:
    return next(r for r in settings_store.list_roles() if r["name"] == name)


def _token(ctx, principal: dict) -> dict[str, str]:
    plain = settings_store.create_token(principal["id"], creator=ctx.owner, comment="identity seed", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
    return {"Authorization": f"Bearer {plain}"}


def seed(ctx) -> None:
    owner = ctx.owner
    users = [u for u in settings_store.list_principals("user") if u["username"].startswith("seed")]
    sps = settings_store.list_principals("service_principal")
    groups = [g for g in settings_store.list_groups() if g["name"].startswith("seed-group-")]
    seed_roles = [r for r in settings_store.list_roles() if r["name"].startswith("seed role ")]

    # ---- invites (POST /api/auth/invites takes a list of addresses)
    ctx.seed("invites", lambda i: ctx.post("/api/auth/invites", {"emails": [f"invitee{i:02d}@example.com"], "role_ids": [_role("Viewer")["id"]]}))
    made = ctx.get("/api/auth/invites").json()["items"]
    for inv in made[:4]:  # a few other statuses
        ctx.client.delete(f"/api/auth/invites/{inv['id']}", headers=ctx.OWNER)

    ctx.skip["/api/auth/sessions"] = "a browser-session route: an API token is answered 403 (api_sessions.session_user), and the sweep calls with the owner's token"
    ctx.skip["/api/auth/workspaces"] = "a browser-session route: an API token is answered 403 (api_sessions.session_user), and the sweep calls with the owner's token"
    ctx.skip["/api/environment/assets"] = "404 on a single-workspace stack: the route needs the launcher's managed environments (env_slug is None here)"

    # ---- linked identity-provider accounts of the owner
    ctx.seed("linked identities", lambda i: auth_store.link_identity("https://idp.example.com", f"subject-{i:02d}", owner["id"], f"linked{i:02d}@example.com"))

    # ---- SAML connections (a disabled one needs only a name)
    ctx.seed("saml connections", lambda i: ctx.post("/api/auth/saml/connections", {"name": f"SAML connection {i:02d}"}))

    # ---- role assignments: several roles over users, service principals and groups, at account scope (the route needs a browser session, the store does not)
    def assign(i: int) -> None:
        holders = [*users, *sps[:6], *groups[:6]]
        holder = holders[i % len(holders)]
        rbac_admin.create_assignment(owner, holder["id"], seed_roles[i % 9]["id"], "account", note=f"seed assignment {i}")
    ctx.seed("role assignments", assign, 40)
    ctx.seed("role assignments (second role)", lambda i: rbac_admin.create_assignment(owner, [*users][i % len(users)]["id"], _role("Analyst")["id"], "account"), 20)
    # a role with many holders and many versions
    heavy = seed_roles[0]
    ctx.seed("heavy role holders", lambda i: rbac_admin.create_assignment(owner, users[i % len(users)]["id"], heavy["id"], "account"), 16)
    keys = ["catalog.read", "sql.execute", "warehouses.use", "secrets.read", "docintel.read", "metrics.read", "tokens.create", "code.execute"]
    ctx.seed("role versions", lambda i: ctx.client.patch(f"/api/rbac/roles/{heavy['id']}", headers=ctx.OWNER, json={"permissions": keys[: 1 + i % len(keys)], "note": f"v{i}"}).raise_for_status(), 10)
    ctx.bind["/api/rbac/roles/{rid}/usage:rid"] = heavy["id"]
    ctx.bind["/api/rbac/roles/{rid}/versions:rid"] = heavy["id"]

    # ---- groups: members, nesting (a forest with children)
    if len(groups) >= 10:
        ids = [g["id"] for g in groups]
        rbac_admin.set_group_nesting(owner, ids[0], ids[1:4])
        rbac_admin.set_group_nesting(owner, ids[4], ids[5:8])
        for k, gid in enumerate(ids[:10]):
            rbac_admin.change_group_members(owner, gid, add=[u["id"] for u in users[k:k + 4]])
        for gid in ids[10:18]:  # the analyst owns eight groups: the tree shows an owner only those
            rbac_admin.set_group_owners(owner, gid, [ctx.alice["id"]])

    # ---- approvals: a second administrator hands out an administrative role while require_admin_approval is on
    approver = settings_store.create_principal("user", "approver@example.com", "Approver", [_role("Admin")["id"]], [])
    try:
        rbac_admin.update_settings(owner, {"require_admin_approval": True})
        admin_role = _role("Admin")
        ctx.seed("approvals", lambda i: rbac_admin.create_assignment(approver, users[i % len(users)]["id"], admin_role["id"], "account", note=f"please {i}")["pending"], 24)
    finally:
        rbac_admin.update_settings(owner, {"require_admin_approval": False})
    pending = ctx.get("/api/rbac/approvals", status="pending").json()
    for k, ap in enumerate(pending[:6]):  # decided ones: approved and rejected
        rbac_admin.decide_approval(owner, ap["id"], k % 2 == 0, "seed decision")

    # ---- secrets (scope is one of workspace, env, user; the key starts with a letter or digit)
    created: list[dict] = []
    ctx.seed("secrets", lambda i: created.append(ctx.post("/api/secrets", {"scope": ("workspace", "env", "user")[i % 3], "key": f"SEED_SECRET_{i:02d}", "value": f"value-{i}",
                                                                          "description": f"seed secret {i}"})) or True)
    ctx.seed("secret versions", lambda i: ctx.client.patch(f"/api/secrets/{created[1]['id']}", headers=ctx.OWNER, json={"value": f"rotated-value-{i}", "comment": f"change {i}"}).raise_for_status(), 9)
    if created:
        shared = next((s for s in created if s["scope"] != "user"), created[0])
        ctx.bind["/api/secrets/{secret_id}/versions:secret_id"] = created[1]["id"]
        ml_store.replace_acl("secret", shared["id"], [{"principal_kind": "user", "principal_id": u["id"], "level": "CAN_READ"} for u in users[:14]])
        ctx.query["/api/rbac/effective/object"] = {"kind": "secret", "object": shared["id"], "needed": "CAN_READ"}
        for s in [s for s in created if s["scope"] != "user"][1:11]:  # the analyst reads ten of the workspace and environment secrets and nothing else: a filtered list that must not page short
            ml_store.replace_acl("secret", s["id"], [{"principal_kind": "user", "principal_id": ctx.alice["id"], "level": "CAN_READ"}])

    # ---- quotas: a per-person override for every seeded person
    ctx.seed("quota overrides", lambda i: ctx.client.put(f"/api/quotas/users/{users[i % len(users)]['id']}", headers=ctx.OWNER,
                                                         json={"limits": {"sql_seconds_per_day": 100 + i}}).raise_for_status())

    # ---- settings: notification destinations (workspace) and the secrets of a service principal
    ctx.seed("settings destinations", lambda i: ctx.post("/api/settings/notification-destinations", {"name": f"Seed hook {i:02d}", "url": f"json://hooks.example.com/seed{i:02d}"}))
    if sps:
        sp = sps[0]
        ctx.seed("service principal secrets", lambda i: oauth_m2m.create_secret(sp["id"], creator=owner, lifetime=86400 * (i + 1)), oauth_m2m.MAX_SECRETS)
        ctx.bind["/api/settings/service-principals/{pid}/secrets:pid"] = sp["id"]

    # ---- notifications: personal destinations and web-push subscriptions
    ctx.seed("notification destinations", lambda i: ctx.post("/api/notifications/destinations", {"name": f"Mine {i:02d}", "url": f"json://hooks.example.com/mine{i:02d}"}))
    ctx.seed("push subscriptions", lambda i: ctx.post("/api/notifications/push/subscriptions", {"endpoint": f"https://push.example.com/send/{uuid.uuid4().hex}",
                                                                                              "keys": {"p256dh": "BPubKey" + uuid.uuid4().hex, "auth": uuid.uuid4().hex[:16]}}))

    # ---- diagnostics: issues (one per distinct message, sent by several signed-in people: a token-only caller is an anonymous page to the ingestion route), reports,
    # and the people behind them
    from fastapi.testclient import TestClient
    from app.auth import passwords
    from app.diagnostics.sink import sink
    from app.main import app
    origin = {"Origin": "http://localhost:3000"}
    pages = []
    for k, u in enumerate(users[:8]):
        auth_store.set_hash(u["id"], passwords.hash_password(PASSWORD))
        page = TestClient(app, client=(f"198.51.100.{20 + k}", 50000), headers=origin)
        r = page.post("/api/auth/login", headers={**origin, "X-Forwarded-For": f"203.0.113.{20 + k}"}, json={"username": u["username"], "password": PASSWORD})
        assert r.status_code == 200, f"login {u['username']}: {r.status_code} {r.text[:100]}"
        pages.append(page)

    def send(page, events: list[dict], session: str) -> None:
        r = page.post("/api/diagnostics/client-events", json={"session_id": session, "events": events})
        assert r.status_code == 202, r.text[:100]

    def occurrence(i: int) -> dict:
        return {"id": uuid.uuid4().hex[:20], "ts": int(time.time() * 1000), "type": "error", "level": "error", "message": f"Widget {_letters(i)} exploded", "route": "/jobs/:id",
                "release": "1.0.0", "breadcrumbs": [], "extra": {}}

    ctx.seed("diagnostics issues", lambda i: send(pages[i % len(pages)], [occurrence(i)], f"seed-session-{i % 5:02d}"), 30)
    ctx.seed("diagnostics pageviews", lambda i: send(pages[i % len(pages)], [{"id": uuid.uuid4().hex[:20], "ts": int(time.time() * 1000), "type": "pageview",
                                                                            "route": f"/page{_letters(i)}", "extra": {}}], "seed-session-pv"), 24)
    ctx.seed("diagnostics reports", lambda i: ctx.post("/api/diagnostics/reports", {"client_id": f"seed-report-{i:04d}", "message": f"report {i}"}))
    # a person who only reads over a token: every row of their timeline is one request, so the timeline's rows share one id space
    reader = users[10]
    reader_headers = _token(ctx, reader)
    ctx.seed("timeline requests", lambda i: ctx.client.get("/api/settings/whoami", headers=reader_headers).raise_for_status(), 14)
    sink().drain(15)
    ctx.bind["/api/diagnostics/users/{user_id}/timeline:user_id"] = reader["id"]
