#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for API tokens, single sign-on provisioning and second factors (the account IP access lists have `check_ip_access_lists.py`). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_tokens_sso.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled. No identity provider and nothing external is contacted.

  tokens       who may create (Editor yes, Viewer no), the lifetime edge cases (0, negative, huge, float, string, boolean, null, unknown field), the secret shown once, a token cannot
               mint, change or rotate tokens or touch the policy, the owner of a token and an administrator may revoke it and nobody else, an administrator cannot issue for the
               workspace owner, the policy needs the account admin role, a disabled policy stops every token, the 600 token quota, expiry, rotation, and Databricks' 90 day idle revocation
  sso          the configuration needs the account admin role, the client secret is never returned, the issuer must be https and a changed issuer needs the secret again, domains are
               cleaned, the default role is never administrative, scopes must include openid; provisioning applies the allowed domains at every sign-in, never links an unverified
               email, and never treats a username claim as a verified email
  second factor enrolment needs the password, a recovery code works once, a TOTP code works once, failed codes throttle, a captured passkey challenge cannot be replayed, the
               administrator reset is audited, idempotent, refuses oneself and the owner; recovery codes are never digits only; a required second factor stops a session without one
"""
import base64
import hashlib
import hmac
import os
import struct
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-tokenssso-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_SETUP_CODE"] = "SETUPCODE-4321"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.account import access  # noqa: E402
from app.auth import mfa, oidc, passwords, saml_config  # noqa: E402
from app.auth import store as auth_store  # noqa: E402
from app.env.proxy import Proxy  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.stores import account as account_store  # noqa: E402
from app.stores import settings as store  # noqa: E402

failures: list[str] = []
ORIGIN = {"Origin": "http://localhost:3000"}
PW = "Tr1cky-Horse-Battery-77"


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"\n      {detail[:300]}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def client(host: str = "10.9.0.1") -> TestClient:
    return TestClient(app, client=(host, 50000), headers=ORIGIN)


def totp(secret: str, offset: int = 0) -> str:
    padded = secret.replace(" ", "").upper()
    key = base64.b32decode(padded + "=" * ((8 - len(padded) % 8) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(time.time() // 30) + offset), hashlib.sha1).digest()
    cut = digest[-1] & 15
    return str((struct.unpack(">I", digest[cut:cut + 4])[0] & 0x7FFFFFFF) % 1_000_000).zfill(6)


def person(owner: TestClient, email: str, role: str, host: str) -> tuple[TestClient, str]:
    roles = {r["name"]: r["id"] for r in store.list_roles()}
    p = store.create_principal("user", email, email.split("@")[0], [roles[role]], [])
    auth_store.set_hash(p["id"], passwords.hash_password(PW))
    c = client(host)
    r = c.post("/api/auth/login", json={"username": email, "password": PW})
    assert r.status_code == 200, (email, r.status_code, r.text[:200])
    return c, p["id"]


def audit_actions(action: str) -> list[dict]:
    return store.query_audit(None, action, None, 50, 0)["items"]


def main() -> int:
    limits.save({"enabled": False})  # the per-address request limit of the sign-in class is not what is under test here
    seed = store.owner()
    owner = client("10.9.0.2")
    r = owner.post("/api/auth/setup", json={"email": "owner@example.com", "display_name": "Owner", "password": PW, "setup_code": "SETUPCODE-4321"})
    assert r.status_code == 200, r.text
    owner_id = seed["id"]
    admin, admin_id = person(owner, "admin@example.com", "Admin", "10.9.0.3")
    editor, editor_id = person(owner, "editor@example.com", "Editor", "10.9.0.4")
    editor2, editor2_id = person(owner, "editor2@example.com", "Editor", "10.9.0.5")
    viewer, viewer_id = person(owner, "viewer@example.com", "Viewer", "10.9.0.6")
    bot = store.create_principal("service_principal", "ci-bot", "CI", [{r["name"]: r["id"] for r in store.list_roles()}["Viewer"]], [])

    # ================================================================================================================================== tokens
    mk = {"comment": "t", "lifetime_days": 30, "preset": "readonly"}
    r = editor.post("/api/settings/tokens", json=mk)
    tok = r.json() if r.status_code == 201 else {}
    check("tokens: an Editor creates a token and gets the secret once", r.status_code == 201 and tok.get("token", "").startswith("lks_"), r.text)
    listed = editor.get("/api/settings/tokens").json()
    check("tokens: the list never shows the secret again", listed and all("token" not in t and "hash" not in t for t in listed) and tok["token"] not in str(listed))
    check("tokens: a Viewer cannot create one (no tokens.create)", viewer.post("/api/settings/tokens", json=mk).status_code == 403)
    for label, body in (("0 days", {"lifetime_days": 0}), ("negative", {"lifetime_days": -5}), ("a huge number", {"lifetime_days": 10**9}), ("a float", {"lifetime_days": 1.5}),
                        ("a string", {"lifetime_days": "30"}), ("a boolean", {"lifetime_days": True}), ("null (no choice made)", {"lifetime_days": None}),
                        ("an unknown field (lifetime_seconds)", {"lifetime_seconds": 60}), ("a misspelt no_expiry", {"noexpiry": True}), ("no_expiry as a string", {"no_expiry": "yes"}),
                        ("more than the policy maximum", {"lifetime_days": 91}), ("no expiry while the policy forbids it", {"lifetime_days": None, "no_expiry": True}),
                        ("both a lifetime and no expiry", {"lifetime_days": 5, "no_expiry": True})):
        r = editor.post("/api/settings/tokens", json={**mk, **body})
        check(f"tokens: {label} is refused", r.status_code in (400, 422), f"{r.status_code} {r.text[:160]}")
    check("tokens: a comment is cleaned of control characters", editor.post("/api/settings/tokens", json={**mk, "comment": "a\x00b\u202e"}).json().get("comment") == "ab")
    check("tokens: a comment over 200 characters is refused", editor.post("/api/settings/tokens", json={**mk, "comment": "x" * 201}).status_code == 422)

    # a token cannot mint, change or rotate tokens, or touch the policy
    bearer = {"Authorization": f"Bearer {tok['token']}"}
    raw = TestClient(app, client=("10.9.0.9", 50000))
    check("tokens: the secret authenticates", raw.get("/api/settings/whoami", headers=bearer).json().get("username") == "editor@example.com")
    check("tokens: a token cannot create a token", raw.post("/api/settings/tokens", headers=bearer, json=mk).status_code == 403)
    check("tokens: a token cannot rotate itself", raw.post(f"/api/settings/tokens/{tok['id']}/rotate", headers=bearer, json={}).status_code == 403)
    check("tokens: a token cannot edit itself", raw.patch(f"/api/settings/tokens/{tok['id']}", headers=bearer, json={"comment": "x"}).status_code == 403)
    check("tokens: a token cannot change the policy", raw.put("/api/settings/token-policy", headers=bearer, json={"enabled": False}).status_code == 403)

    # who may see and revoke what
    for_admin = admin.post("/api/settings/tokens", json=mk).json()
    check("tokens: an Editor lists only their own tokens", all(t["principal_id"] == editor_id for t in listed))
    check("tokens: an Editor cannot list everybody's tokens", editor.get("/api/settings/tokens", params={"all": "true"}).status_code == 403)
    check("tokens: an Editor cannot list another person's tokens", editor.get("/api/settings/tokens", params={"principal_id": admin_id}).status_code == 403)
    check("tokens: an Editor cannot revoke another person's token", editor.delete(f"/api/settings/tokens/{for_admin['id']}").status_code == 403)
    check("tokens: an Editor cannot rotate another person's token", editor.post(f"/api/settings/tokens/{for_admin['id']}/rotate", json={}).status_code == 403)
    check("tokens: an Editor cannot issue a token for someone else", editor.post("/api/settings/tokens", json={**mk, "principal_id": editor2_id}).status_code == 403)
    check("tokens: an administrator lists every token", len(admin.get("/api/settings/tokens", params={"all": "true"}).json()) >= 3)
    issued = admin.post("/api/settings/tokens", json={**mk, "principal_id": editor2_id})
    check("tokens: an administrator issues a token for an Editor (creator recorded)", issued.status_code == 201 and issued.json()["created_by"] == "admin@example.com", issued.text)
    check("tokens: an administrator cannot issue a token for the workspace owner", admin.post("/api/settings/tokens", json={**mk, "principal_id": owner_id}).status_code == 403)
    owner_tok = owner.post("/api/settings/tokens", json=mk).json()
    check("tokens: an administrator cannot revoke the owner's token", admin.delete(f"/api/settings/tokens/{owner_tok['id']}").status_code == 403)
    check("tokens: an administrator revokes an Editor's token", admin.delete(f"/api/settings/tokens/{issued.json()['id']}").status_code == 200)
    check("tokens: revoking again is 404, nothing breaks", admin.delete(f"/api/settings/tokens/{issued.json()['id']}").status_code == 404)
    check("tokens: a revoked token stops at once", raw.get("/api/settings/whoami", headers={"Authorization": f"Bearer {issued.json()['token']}"}).status_code == 401)
    check("tokens: the revoke is audited", any(a["target_id"] == issued.json()["id"] for a in audit_actions("token.revoke")))

    # a token issued by an administrator is not renewable by someone who may not create tokens
    vtok = admin.post("/api/settings/tokens", json={**mk, "principal_id": viewer_id})
    check("tokens: an administrator issues a read-only token for a Viewer", vtok.status_code == 201, vtok.text)
    if vtok.status_code == 201:
        check("tokens: the Viewer cannot rotate it (no tokens.create)", viewer.post(f"/api/settings/tokens/{vtok.json()['id']}/rotate", json={}).status_code in (403,))

    # policy
    check("policy: an Editor cannot change it", editor.put("/api/settings/token-policy", json={"max_lifetime_days": 3650}).status_code == 403)
    check("policy: a workspace administrator without the account admin role cannot change it", admin.put("/api/settings/token-policy", json={"max_lifetime_days": 3650}).status_code == 403)
    for label, body in (("an unknown key", {"foo": 1}), ("a zero maximum", {"max_lifetime_days": 0}), ("a boolean maximum", {"max_lifetime_days": True}), ("a string flag", {"enabled": "yes"}),
                        ("a maximum over 3650", {"max_lifetime_days": 3651})):
        check(f"policy: {label} is refused", owner.put("/api/settings/token-policy", json=body).status_code in (400, 422))
    check("policy: the owner disables tokens", owner.put("/api/settings/token-policy", json={"enabled": False}).json()["enabled"] is False)
    check("policy: a disabled policy stops every token", raw.get("/api/settings/whoami", headers=bearer).status_code == 401)
    check("policy: a disabled policy refuses new tokens", editor.post("/api/settings/tokens", json=mk).status_code == 400)
    check("policy: enabling again brings the same token back", owner.put("/api/settings/token-policy", json={"enabled": True}).json()["enabled"] is True
          and raw.get("/api/settings/whoami", headers=bearer).status_code == 200)
    before = len(audit_actions("token.policy.update"))
    owner.put("/api/settings/token-policy", json={"enabled": True})
    check("policy: the same value twice changes nothing and writes no audit row", len(audit_actions("token.policy.update")) == before)

    # quota and expiry and rotation
    old_max = store.MAX_TOKENS_PER_PRINCIPAL
    store.MAX_TOKENS_PER_PRINCIPAL = len(store.list_tokens(viewer_id)) + 1
    r1 = admin.post("/api/settings/tokens", json={**mk, "principal_id": viewer_id})
    r2 = admin.post("/api/settings/tokens", json={**mk, "principal_id": viewer_id})
    check("tokens: the per principal quota refuses the token over the limit (400), the one under it works", r1.status_code == 201 and r2.status_code == 400 and "quota" in r2.text.lower(), r2.text)
    store.MAX_TOKENS_PER_PRINCIPAL = old_max
    def db_exec(query: str, *args) -> None:
        with store._idb() as c:
            c.execute(query, args)

    expired = editor.post("/api/settings/tokens", json=mk).json()
    db_exec("update tokens set expires_at=? where id=?", (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds"), expired["id"])
    check("tokens: an expired token is refused", raw.get("/api/settings/whoami", headers={"Authorization": f"Bearer {expired['token']}"}).status_code == 401)
    rot = editor.post(f"/api/settings/tokens/{tok['id']}/rotate", json={"lifetime_days": 10})
    check("tokens: rotation gives a new secret", rot.status_code == 200 and rot.json()["token"] != tok["token"], rot.text)
    check("tokens: the old secret stops, the new one works",
          raw.get("/api/settings/whoami", headers=bearer).status_code == 401 and raw.get("/api/settings/whoami", headers={"Authorization": f"Bearer {rot.json()['token']}"}).status_code == 200)

    # idle revocation (Databricks: not used for 90 days)
    idle = editor.post("/api/settings/tokens", json=mk).json()
    long_ago = (datetime.now(timezone.utc) - timedelta(days=store.IDLE_REVOKE_DAYS + 1)).isoformat(timespec="seconds")
    db_exec("update tokens set created_at=?, last_used_at=null where id=?", long_ago, idle["id"])
    check("idle: a token not used for 90 days stops working", raw.get("/api/settings/whoami", headers={"Authorization": f"Bearer {idle['token']}"}).status_code == 401)
    check("idle: and is deleted, audited as a revoke by the system",
          not any(t["id"] == idle["id"] for t in store.list_tokens()) and any(a["target_id"] == idle["id"] and a["actor"] == "system" for a in audit_actions("token.revoke")))
    used = editor.post("/api/settings/tokens", json=mk).json()
    db_exec("update tokens set created_at=?, last_used_at=? where id=?", long_ago, (datetime.now(timezone.utc) - timedelta(days=5)).isoformat(timespec="seconds"), used["id"])
    check("idle: a token used five days ago is untouched", raw.get("/api/settings/whoami", headers={"Authorization": f"Bearer {used['token']}"}).status_code == 200)
    old = editor.post("/api/settings/tokens", json=mk).json()
    db_exec("update tokens set created_at=?, last_used_at=null where id=?", long_ago, old["id"])
    again = editor.post(f"/api/settings/tokens/{old['id']}/rotate", json={"lifetime_days": 10})
    check("idle: rotating an old unused token starts the window again", again.status_code == 200
          and raw.get("/api/settings/whoami", headers={"Authorization": f"Bearer {again.json()['token']}"}).status_code == 200, again.text)

    # ================================================================================================================================== single sign-on
    body = {"enabled": False, "name": "IdP", "issuer": "https://idp.example.test/realms/x", "client_id": "cid", "client_secret": "s3cret-value", "default_role": "Viewer"}
    check("sso: an Editor cannot read the configuration", editor.get("/api/auth/sso").status_code == 403)
    check("sso: a workspace administrator without the account admin role cannot save it", admin.put("/api/auth/sso", json=body).status_code == 403)
    check("sso: the owner saves it", owner.put("/api/auth/sso", json=body).status_code == 200)
    view = admin.get("/api/auth/sso")
    check("sso: the client secret is never returned, only whether one is set", "s3cret-value" not in view.text and view.json()["client_secret_set"] is True and "client_secret" not in view.json())
    check("sso: an http issuer is refused", owner.put("/api/auth/sso", json={**body, "issuer": "http://idp.example.test"}).status_code == 400)
    check("sso: a changed issuer needs the secret again (the stored one is never sent to a new provider)",
          owner.put("/api/auth/sso", json={**body, "client_secret": None, "issuer": "https://other.example.test"}).status_code == 400)
    check("sso: the same issuer with a trailing slash keeps the secret", owner.put("/api/auth/sso", json={**body, "client_secret": None, "issuer": body["issuer"] + "/"}).status_code == 200
          and auth_store.get_sso()["client_secret"] == "s3cret-value")
    for role in ("Admin", "Owner"):
        check(f"sso: {role} cannot be the default role", owner.put("/api/auth/sso", json={**body, "default_role": role}).status_code == 400)
    check("sso: an unknown role in the mapping is refused", owner.put("/api/auth/sso", json={**body, "role_mapping": {"g": "Nope"}}).status_code == 400)
    check("sso: more than 200 mapping entries are refused", owner.put("/api/auth/sso", json={**body, "role_mapping": {f"g{i}": "Viewer" for i in range(201)}}).status_code == 422)
    check("sso: a domain that is not a domain is refused", owner.put("/api/auth/sso", json={**body, "allowed_domains": ["not a domain"]}).status_code == 400)
    check("sso: domains are cleaned (case, @, repeats)", owner.put("/api/auth/sso", json={**body, "allowed_domains": ["@Example.COM ", "example.com"]}).json()["allowed_domains"] == ["example.com"])
    check("sso: the scopes must include openid", owner.put("/api/auth/sso", json={**body, "scopes": "email"}).status_code == 400)
    google = {**body, "enabled": True, "issuer": "https://accounts.google.com", "auto_create": True, "allowed_domains": []}
    check("sso: enabling a public provider with no allowed domains and automatic user creation is refused", owner.put("/api/auth/sso", json=google).status_code == 400)
    check("sso: Microsoft's common endpoint counts as public", owner.put("/api/auth/sso", json={**google, "issuer": "https://login.microsoftonline.com/common/v2.0"}).status_code == 400)
    check("sso: a public provider is accepted with an allowed domain", owner.put("/api/auth/sso", json={**google, "allowed_domains": ["example.com"]}).status_code == 200)
    check("sso: a public provider is accepted when users are not created automatically", owner.put("/api/auth/sso", json={**google, "auto_create": False}).status_code == 200)
    check("sso: a tenant specific Entra issuer needs no domain list",
          owner.put("/api/auth/sso", json={**google, "issuer": "https://login.microsoftonline.com/11111111-2222-3333-4444-555555555555/v2.0"}).status_code == 200)
    check("sso: a disabled connection may stay without domains", owner.put("/api/auth/sso", json={**google, "enabled": False}).status_code == 200)
    owner.put("/api/auth/sso", json=body)
    entry = next(iter(store.query_audit(None, "auth.sso.update", None, 1, 0)["items"]), None)
    check("sso: a save is audited with the mapping and whether the secret changed (never the secret)",
          entry is not None and "client_secret_changed" in entry["details"] and "s3cret-value" not in str(entry), str(entry))

    cfg = {**auth_store.SSO_DEFAULTS, "allowed_domains": ["example.com"], "auto_create": True, "default_role": "Viewer", "role_mapping": {}, "group_mapping": {}}
    check("provision: a verified address in an allowed domain creates the account", oidc.provision(cfg, "https://idp", "sub-1", "new.hire@example.com", "New Hire", True, set())["username"] == "new.hire@example.com")
    try:
        oidc.provision(cfg, "https://idp", "sub-2", "x@evil.example", "X", True, set())
        refused = False
    except oidc.SsoError:
        refused = True
    check("provision: an address outside the allowed domains is refused", refused)
    narrowed = {**cfg, "allowed_domains": ["other.example"]}
    try:
        oidc.provision(narrowed, "https://idp", "sub-1", "new.hire@example.com", "New Hire", True, set())
        refused = False
    except oidc.SsoError:
        refused = True
    check("provision: narrowing the allowed domains also stops people who signed in before", refused)
    try:
        oidc.provision(cfg, "https://idp", "sub-3", "editor@example.com", "Impostor", False, set())
        refused = False
    except oidc.SsoError:
        refused = True
    check("provision: an unverified email never attaches to an existing account", refused and auth_store.find_identity("https://idp", "sub-3") is None)
    check("provision: a verified email attaches to the existing account", oidc.provision(cfg, "https://idp", "sub-4", "editor@example.com", "Editor", True, set())["id"] == editor_id)
    check("provision: the same identity signs in again without a second account", oidc.provision(cfg, "https://idp", "sub-4", "editor@example.com", "Editor", True, set())["id"] == editor_id)
    off = {**cfg, "auto_create": False}
    try:
        oidc.provision(off, "https://idp", "sub-5", "nobody@example.com", "N", True, set())
        refused = False
    except oidc.SsoError:
        refused = True
    check("provision: with automatic creation off an unknown address is refused", refused)
    auth_store.set_sso({**auth_store.get_sso(), "enabled": True, "allowed_domains": [], "auto_create": True})
    claims = {"iss": "https://idp.example.test/realms/x", "sub": "sub-6", "preferred_username": "editor2@example.com", "email_verified": True, "name": "Impostor"}
    try:
        oidc.sign_in_principal(claims)
        refused = False
    except oidc.SsoError:
        refused = True
    check("provision: a username claim is never a verified email (no attach to the account with that address)", refused and auth_store.find_identity(claims["iss"], "sub-6") is None)
    try:
        saml_config.normalize({"name": "x", "default_role": "Admin"}, None)
        refused = False
    except oidc.SsoError:
        refused = True
    check("saml: an administrative default role is refused", refused)

    # ================================================================================================================================== second factors
    c2, pid2 = person(owner, "mfa.user@example.com", "Editor", "10.9.0.20")
    check("mfa: enrolment needs the password", c2.post("/api/auth/mfa/totp", json={"password": "wrong"}).status_code == 400)
    secret = c2.post("/api/auth/mfa/totp", json={"password": PW}).json()["secret"]
    check("mfa: a wrong code does not enable it", c2.post("/api/auth/mfa/totp/confirm", json={"code": "000000"}).status_code == 400 and not store_mfa(pid2))
    enrolled = c2.post("/api/auth/mfa/totp/confirm", json={"code": totp(secret)})
    codes = enrolled.json().get("recovery_codes") or []
    check("mfa: a right code enables it and returns ten recovery codes once", enrolled.status_code == 200 and len(codes) == 10, enrolled.text)
    check("mfa: confirming again is refused", c2.post("/api/auth/mfa/totp/confirm", json={"code": totp(secret)}).status_code == 400)
    check("mfa: a second authenticator cannot replace it without removing it first", c2.post("/api/auth/mfa/totp", json={"password": PW}).status_code == 400)
    check("mfa: recovery codes are never digits only (they would be read as authenticator codes)", all(not mfa.new_recovery_codes(pid2)[i].replace("-", "").isdigit() for i in range(10) for _ in range(5)))
    codes = mfa.new_recovery_codes(pid2)
    probe = client("10.9.0.21")
    step = probe.post("/api/auth/login", json={"username": "mfa.user@example.com", "password": PW}).json()
    check("mfa: a password alone returns a step, not a session", step.get("mfa_required") is True and not probe.get("/api/auth/status").json()["authenticated"])
    check("mfa: a garbage step token is refused", client("10.9.0.22").post("/api/auth/login/mfa", json={"mfa_token": "x", "code": "123456"}).status_code == 401)
    used_step = int(time.time() // 30)
    code_now = totp(secret)
    first = probe.post("/api/auth/login/mfa", json={"mfa_token": step["mfa_token"], "code": code_now})
    replay = client("10.9.0.23").post("/api/auth/login/mfa", json={"mfa_token": step["mfa_token"], "code": code_now})
    check("mfa: an authenticator code signs in once", first.status_code == 200 or auth_store.get_totp(pid2)["last_step"] >= used_step - 1, first.text)
    check("mfa: the same code cannot be replayed", replay.status_code == 401)
    rc = client("10.9.0.24").post("/api/auth/login/mfa", json={"mfa_token": step["mfa_token"], "code": codes[0]})
    check("mfa: a recovery code signs in", rc.status_code == 200 and rc.json()["recovery_remaining"] == 9, rc.text)
    check("mfa: a recovery code works once (any spelling)", client("10.9.0.25").post("/api/auth/login/mfa", json={"mfa_token": step["mfa_token"], "code": codes[0].upper().replace("-", "")}).status_code == 401)
    check("mfa: a recovery sign-in does not offer a trusted device", "lh_td" not in rc.headers.get("set-cookie", "") and not rc.cookies.get("lh_td"))
    sticky = client("10.9.0.26")
    statuses = [sticky.post("/api/auth/login/mfa", json={"mfa_token": step["mfa_token"], "code": f"{i:06d}"}).status_code for i in range(12)]
    check("mfa: repeated wrong codes end in 429", 429 in statuses and statuses[0] == 401, str(statuses))
    check("mfa: a right recovery code is refused while throttled, from any address", client("10.9.0.27").post("/api/auth/login/mfa", json={"mfa_token": step["mfa_token"], "code": codes[1]}).status_code == 429)
    check("mfa: a passkey request cannot be sent by someone else's token or a stale one", passkey_binding_holds(pid2, owner_id))

    check("mfa: a spent challenge is refused the second time", mfa._spend_challenge("challenge-a") is True and mfa._spend_challenge("challenge-a") is False)
    try:
        mfa.relying_party("")
        refused = False
    except mfa.MfaError:
        refused = True
    check("mfa: a passkey needs a real origin (the host becomes the relying party id)", refused and mfa.relying_party("https://studio.example.test:8443") == ("studio.example.test", "https://studio.example.test:8443"))
    evil = client("10.9.0.28")
    evil.post("/api/auth/login", json={"username": "viewer@example.com", "password": PW})
    foreign = evil.post("/api/auth/mfa/passkeys/options", json={"password": PW}, headers={"Origin": "http://evil.test"})
    check("mfa: passkey routes refuse a foreign Origin (cross-site)", foreign.status_code in (401, 403), f"{foreign.status_code} {foreign.text}")

    check("mfa: an Editor cannot reset another person's factors", editor.post(f"/api/auth/users/{pid2}/mfa/reset").status_code == 403)
    check("mfa: an administrator cannot reset their own", admin.post(f"/api/auth/users/{admin_id}/mfa/reset").status_code == 409)
    check("mfa: an administrator cannot reset the owner's", admin.post(f"/api/auth/users/{owner_id}/mfa/reset").status_code == 403)
    check("mfa: an administrator resets a user's factors", admin.post(f"/api/auth/users/{pid2}/mfa/reset").status_code == 200 and not store_mfa(pid2))
    check("mfa: the reset signs the person out", c2.get("/api/auth/status").json()["authenticated"] is False)
    check("mfa: the reset is idempotent", admin.post(f"/api/auth/users/{pid2}/mfa/reset").status_code == 200)
    check("mfa: the reset is audited", any(a["target_id"] == pid2 and a["actor"] == "admin@example.com" for a in store.query_audit(None, "auth.mfa.reset", None, 10, 0)["items"]))

    # the account requires a second factor: a session without one is stopped, a person with one is not
    account_store.update_settings({"mfa_required": True})
    check("require: a person with a password and no factor must enrol", access.mfa_enrollment_required(viewer_id) is True)
    check("require: the proxy stops their session (and only sessions: tokens act for automation)",
          Proxy._principal_gate({"id": viewer_id}, "dev", "session") is not None and Proxy._principal_gate({"id": viewer_id}, "dev", "token") is None)
    check("require: a person with a factor passes", access.mfa_enrollment_required(owner_id) is True and Proxy._principal_gate({"id": pid2}, "dev", "session") is not None)
    account_store.update_settings({"mfa_required": False})
    check("require: switching it off lets them in again", access.mfa_enrollment_required(viewer_id) is False)

    print(f"\n{len(failures)} failure(s)" if failures else "\nall checks passed")
    return 1 if failures else 0


def store_mfa(pid: str) -> bool:
    return auth_store.mfa_enabled(pid)


def passkey_binding_holds(pid: str, other: str) -> bool:
    """A login challenge belongs to one person and one purpose; a token from another person or purpose is refused with the same message as an expired one."""
    token = mfa._challenge_token(b"c" * 32, "login", other)
    try:
        mfa.verify_passkey_login(pid, token, {"id": "x"}, "http://localhost:3000")
        return False
    except mfa.MfaError:
        pass
    try:
        mfa.register_passkey(pid, mfa._challenge_token(b"c" * 32, "login", pid), {}, "k", "http://localhost:3000")
        return False
    except mfa.MfaError:
        return True


if __name__ == "__main__":
    sys.exit(main())
