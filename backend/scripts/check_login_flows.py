#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the sign-in and account lifecycle backend. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_login_flows.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled and a fixed setup code. It checks:

  setup gate        the owner enters their own name and email (normalized, validated, unique, never name@localhost); wrong or missing code, a taken or reserved email and a weak password
                    leave setup open; the right input creates the owner once and a second setup is refused (409)
  owner identity    the seeded name@localhost account becomes the owner (same id): Settings > Users lists only the owner, role assignments, tokens and other stores follow the
                    new email, the audit actor is the email, sign-in works by email only, break-glass holds, python -m app.auth.recover works, TOTP enrolment works
  email change      Profile: password re-entry without a mail server, a confirmation link with one (once, only for that account), old sessions end, names follow
  invites           lookup, wrong/used/revoked tokens answer the same 404, weak password refused, accept signs in, a used link is dead, an existing address is not invited again,
                    addresses with control or invisible characters are refused and a display name loses them
  password reset    the forgot answer is the same for known and unknown addresses, an admin link works, a weak password keeps the link valid, use ends every
                    session, the link works once, the old password no longer signs in
  sessions          list, end one, end all others, end everywhere; API tokens cannot reach these routes
  trusted devices   a second factor with "trust this device" skips the factor at the next sign-in until revoked
  forced change     an administrator-required change shows in the user view and clears after the person changes the password
  lockout           failures end in 429 with Retry-After
  enumeration       sign-in and forgot-password take about as long for unknown as for known addresses
  next targets      the server-side checks for the sign-in return path refuse other origins
"""
import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-loginflows-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_SETUP_CODE"] = "SETUPCODE-4321"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import invites, oidc, rbac  # noqa: E402
from app.auth import store as auth_store  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.routers import auth as auth_router  # noqa: E402
from app.stores import environments as control  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
ORIGIN = {"Origin": "http://localhost:3000"}
OWNER_PW = "Tr1cky-Horse-Battery-77"
USER_PW = "Yonder-Falcon-Basalt-518"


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


def token_of(link: str) -> str:
    return link.rsplit("/", 1)[1]


class Planted:
    """Rows that carry a person's name in files outside the identity database: the control directory, the first workspace and a registered second environment."""

    def __init__(self, old: str, files: list[Path]) -> None:
        self.old, self.files = old, files

    def verify(self, new: str) -> bool:
        ok = True
        for f in self.files:
            c = sqlite3.connect(f)
            rows = {r[0]: r for r in c.execute("select title, owner, created_by from things")}
            ok &= rows["mine"][1:] == (new, new) and rows["note"][1:] == ("someone@example.com", "someone@example.com") and f"made by {self.old} on a laptop" in rows  # free text stays
            ok &= c.execute("select actor from audit").fetchone()[0] == self.old  # the hash-chained audit keeps who it recorded
            node = c.execute("select id, name, fqn, props from nodes").fetchall()  # the knowledge graph draws the person as user:<email>
            ok &= [(n[0], n[1], n[2], json.loads(n[3])["username"]) for n in node] == [(f"user:{new}", new, new, new)] and c.execute("select target from edges").fetchall() == [(f"user:{new}",)]
            c.close()
        return bool(ok)


def plant_old_name(old: str) -> Planted:
    control.create_env(slug="dev", name="Development", instance_port=19990, port_offset=0, is_default=True, paths={"data_root": HOME, "duckdb_file": HOME + "/w.duckdb", "dbt_dir": HOME + "/dbt"})
    qa = control.create_env(slug="qa", name="QA", instance_port=19991, port_offset=1000, paths=control.env_paths("qa"))
    files = [Path(HOME, "control", "legacy-control.sqlite"), Path(HOME, "legacy-dev.sqlite"), Path(qa["data_root"], "legacy-qa.sqlite")]
    for f in files:
        f.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(f)
        c.execute("create table things (title text, owner text, created_by text, size integer)")
        c.execute("create table audit (actor text, row_hash text)")
        c.execute("create table nodes (id text primary key, name text, fqn text, owner text, props text)")
        c.execute("create table edges (source text, target text, kind text, primary key (source, target, kind))")
        c.execute("insert into nodes values (?,?,?,?,?)", (f"user:{old}", old, old, None, json.dumps({"principal_id": "p1", "username": old})))
        c.execute("insert into edges values ('table:x', ?, 'owned_by')", (f"user:{old}",))
        c.executemany("insert into things values (?,?,?,?)", [("mine", old, old.upper(), 1), ("note", "someone@example.com", "someone@example.com", 2), (f"made by {old} on a laptop", "x", "y", 3)])
        c.execute("insert into audit values (?, 'h')", (old,))
        c.commit()
        c.close()
    return Planted(old, files)


def recover(*args: str) -> subprocess.CompletedProcess:
    """`python -m app.auth.recover` as an operator runs it: a separate process on the same data directory."""
    return subprocess.run([sys.executable, "-m", "app.auth.recover", *args], cwd=Path(__file__).resolve().parents[1], env=os.environ.copy(), capture_output=True, text=True, timeout=120)


def main() -> int:
    limits.save({"enabled": False})  # the per-address request limit of the sign-in class is not what is under test here
    seed = settings_store.owner()
    admin = client("10.9.0.2")
    OWNER_EMAIL, OWNER_NAME = "owner.person@example.com", "Olive Owner"
    BODY = {"email": " Owner.Person@Example.COM ", "display_name": OWNER_NAME, "password": OWNER_PW, "setup_code": "SETUPCODE-4321"}

    # ---- the seeded placeholder is never the owner's identity
    check("seed: a new install starts with the operating system placeholder (name@localhost)", seed["username"].endswith("@localhost") and settings_store.is_placeholder(seed["username"]))
    legacy = plant_old_name(seed["username"])
    seed_token, _ = settings_store.create_token(seed["id"], creator=seed, comment="before setup", lifetime_days=1, scopes=["compute.read"])

    # ---- setup gate
    first = admin.get("/api/auth/status").json()
    check("setup: status asks for setup and a code", first["setup_required"] and first["setup_code_required"])
    check("setup: status never offers the placeholder as the owner's email", first["setup_user"] is None)
    check("setup: no code is refused (403)", admin.post("/api/auth/setup", json={**BODY, "setup_code": None}).status_code == 403)
    check("setup: a wrong code is refused (403)", admin.post("/api/auth/setup", json={**BODY, "setup_code": "WRONG"}).status_code == 403)
    check("setup: the account does not exist yet after refused attempts", admin.get("/api/auth/status").json()["setup_required"] is True)
    for label, patch in (("no email", {"email": None}), ("a blank email", {"email": "  "}), ("no name", {"display_name": None}), ("a blank name", {"display_name": "   "}),
                         ("not an address", {"email": "nobody"}), ("the seeded placeholder", {"email": seed["username"]}), ("another localhost name", {"email": "me@localhost"}),
                         ("a .local name", {"email": "me@laptop.local"}), ("a name with a space", {"email": "a b@example.com"}), ("a weak password", {"password": "password1"}),
                         ("a password containing the name", {"password": "Olive-Owner-Is-Here-2026-xyz"})):
        check(f"setup: {label} is refused (400) and leaves setup open", admin.post("/api/auth/setup", json={**BODY, **patch}).status_code == 400 and admin.get("/api/auth/status").json()["setup_required"])
    settings_store.create_principal("user", OWNER_EMAIL, "Someone else", [], [])
    r = admin.post("/api/auth/setup", json=BODY)
    check("setup: an email that belongs to another account is refused (409) and setup stays open", r.status_code == 409 and admin.get("/api/auth/status").json()["setup_required"])
    settings_store.delete_principal(settings_store.principal_by_username(OWNER_EMAIL)["id"], "user")
    r = admin.post("/api/auth/setup", json=BODY)
    mine = r.json() if r.status_code == 200 else {}
    check("setup: the owner's own name and email (trimmed, lower case) create the owner and sign in",
          r.status_code == 200 and mine["username"] == OWNER_EMAIL and mine["display_name"] == OWNER_NAME and admin.get("/api/auth/status").json()["authenticated"])
    check("setup: a second setup is refused (409)", client("10.9.0.3").post("/api/auth/setup", json=BODY).status_code == 409)
    check("setup: the repeat did not touch the owner", settings_store.get_principal(seed["id"])["username"] == OWNER_EMAIL)

    # ---- the placeholder was replaced everywhere, not left behind
    users = admin.get("/api/settings/users").json()
    check("owner: Settings > Users lists only the real owner", [u["username"] for u in users] == [OWNER_EMAIL], str([u["username"] for u in users]))
    check("owner: no person or service principal keeps a localhost name", not any(settings_store.is_placeholder(p["username"]) for k in ("user", "service_principal") for p in settings_store.list_principals(k)))
    check("owner: the same account (same id) is now the owner, with the Owner role", mine["id"] == seed["id"] and rbac.owner_id() == seed["id"] and "Owner" in mine["roles"])
    check("owner: authentication lists show the owner under the email", [u["username"] for u in admin.get("/api/auth/users").json()] == [OWNER_EMAIL])
    check("owner: account admins resolve to the owner", rbac.account_admin_ids() == [seed["id"]] and settings_store.get_principal(rbac.account_admin_ids()[0])["username"] == OWNER_EMAIL)
    granted = next(a for a in admin.get("/api/rbac/assignments", params={"principal_id": seed["id"]}).json() if a["role_name"] == "Owner")
    check("owner: the Owner role assignment came with the account and is protected", granted["protected"] and granted["principal_id"] == seed["id"])
    audit = settings_store.query_audit(None, "auth.setup", None, 5, 0)["items"]
    check("audit: setup is recorded with the email as actor and the replaced placeholder", bool(audit) and audit[0]["actor"] == OWNER_EMAIL and audit[0]["details"]["replaced"] == seed["username"])
    check("owner: tokens made before setup carry the email as creator", settings_store.get_token(seed_token["id"])["created_by"] == OWNER_EMAIL)
    check("migration: names the placeholder had left in other stores follow the owner (control, dev and another environment)", legacy.verify(OWNER_EMAIL))
    check("owner: the old placeholder cannot sign in", client("10.9.0.5").post("/api/auth/login", json={"username": seed["username"], "password": OWNER_PW}).status_code == 401)
    out = client("10.9.0.6")
    check("owner: signing in with the email (any case) works", out.post("/api/auth/login", json={"username": OWNER_EMAIL.upper(), "password": OWNER_PW}).status_code == 200
          and out.get("/api/auth/status").json()["user"]["username"] == OWNER_EMAIL)
    check("owner: sign out and back in with the email", out.post("/api/auth/logout").status_code == 200 and not out.get("/api/auth/status").json()["authenticated"]
          and out.post("/api/auth/login", json={"username": OWNER_EMAIL, "password": OWNER_PW}).status_code == 200)
    viewer = next(r for r in settings_store.list_roles() if r["name"] == "Viewer")
    check("owner: break-glass holds (the Owner assignment cannot be removed, the owner cannot be denied, and holds every permission)",
          admin.delete(f"/api/rbac/assignments/{granted['id']}").status_code == 403
          and admin.post("/api/rbac/assignments", json={"principal_id": seed["id"], "role_id": viewer["id"], "scope_type": "account", "effect": "deny"}).status_code == 403
          and set(out.get("/api/auth/me").json()["permissions"]) >= {"admin.manage", "account.admin", "code.execute"})
    code = recover("--user", OWNER_EMAIL, "--keep-password", "--reset-mfa")
    check("recovery: python -m app.auth.recover works with the entered email and signs every session out",
          code.returncode == 0 and OWNER_EMAIL in code.stdout and not out.get("/api/auth/status").json()["authenticated"] and not admin.get("/api/auth/status").json()["authenticated"], code.stdout + code.stderr)
    code = recover("--grant-admin", OWNER_EMAIL.upper())
    check("recovery: --grant-admin accepts the email", code.returncode == 0 and OWNER_EMAIL in code.stdout, code.stdout + code.stderr)
    check("recovery: the old placeholder name is unknown", recover("--user", seed["username"], "--reset-mfa", "--keep-password").returncode == 1)
    check("recovery: the owner signs in with the same password afterwards", admin.post("/api/auth/login", json={"username": OWNER_EMAIL, "password": OWNER_PW}).status_code == 200)

    # ---- the owner enrols a second factor
    secret = admin.post("/api/auth/mfa/totp", json={"password": OWNER_PW}).json()["secret"]
    check("owner mfa: enrolment with a good code works", admin.post("/api/auth/mfa/totp/confirm", json={"code": totp(secret)}).status_code == 200)
    probe = client("10.9.0.7")
    step = probe.post("/api/auth/login", json={"username": OWNER_EMAIL, "password": OWNER_PW}).json()
    check("owner mfa: sign-in with the email now asks for the code", step.get("mfa_required") is True)
    check("owner mfa: the code completes the sign-in", probe.post("/api/auth/login/mfa", json={"mfa_token": step["mfa_token"], "code": totp(secret, 1)}).status_code == 200
          and probe.get("/api/auth/status").json()["user"]["username"] == OWNER_EMAIL)

    # ---- password strength endpoint
    weak = client("10.9.0.4").post("/api/auth/password/check", json={"password": "password1"}).json()
    strong = client("10.9.0.4").post("/api/auth/password/check", json={"password": USER_PW}).json()
    check("strength: a common password is not ok, a long unusual one is", weak["ok"] is False and strong["ok"] is True)

    # ---- invites
    r = admin.post("/api/auth/invites", json={"emails": ["ann@example.com", "ann@example.com"], "role_ids": [], "group_ids": [], "workspaces": []})
    items = r.json()["items"]
    check("invite: a repeated address in one batch is reported", r.status_code == 200 and items[0]["ok"] and not items[1]["ok"])
    tok = token_of(items[0]["link"])
    anon = client("10.9.1.1")
    check("invite: the link opens and names the address", anon.get(f"/api/auth/invites/{tok}").json()["email"] == "ann@example.com")
    missing = anon.get("/api/auth/invites/" + "x" * 43)
    check("invite: an unknown token is 404", missing.status_code == 404)
    check("invite: a weak password is refused and the link stays valid",
          anon.post(f"/api/auth/invites/{tok}/accept", json={"password": "password1"}).status_code == 400 and anon.get(f"/api/auth/invites/{tok}").status_code == 200)
    check("invite: a password with the person's name is refused",
          anon.post(f"/api/auth/invites/{tok}/accept", json={"password": "Annabelle-Is-Here-2026-xyz", "display_name": "Annabelle"}).status_code == 400)
    r = anon.post(f"/api/auth/invites/{tok}/accept", json={"password": USER_PW, "display_name": "Ann"})
    check("invite: accepting creates the account and signs in", r.status_code == 200 and anon.get("/api/auth/status").json()["authenticated"])
    used = client("10.9.1.2").get(f"/api/auth/invites/{tok}")
    check("invite: a used link answers like an unknown one", used.status_code == 404 and used.json() == missing.json())
    r = admin.post("/api/auth/invites", json={"emails": ["ann@example.com"], "role_ids": [], "group_ids": [], "workspaces": []}).json()["items"][0]
    check("invite: an address that already has an account is not invited again", r["ok"] is False and "already has an account" in r["error"])
    r = admin.post("/api/auth/invites", json={"emails": ["gone@example.com"], "role_ids": [], "group_ids": [], "workspaces": []}).json()["items"][0]
    check("invite: a revoked link is dead", admin.delete(f"/api/auth/invites/{r['invite_id']}").status_code == 200
          and client("10.9.1.4").get(f"/api/auth/invites/{token_of(r['link'])}").status_code == 404)
    check("invite: only an administrator can invite", anon.post("/api/auth/invites", json={"emails": ["x@example.com"], "role_ids": [], "group_ids": [], "workspaces": []}).status_code in (401, 403))
    hidden = admin.post("/api/auth/invites", json={"emails": ["zero\u200bwidth@example.com", "rlo\u202e@example.com", "nul\x00@example.com", "bell\x07@example.com"], "role_ids": [], "group_ids": [], "workspaces": []})
    check("invite: an address with a control or invisible character is refused", hidden.status_code == 200 and not any(i["ok"] for i in hidden.json()["items"]), hidden.text)
    r = admin.post("/api/auth/invites", json={"emails": ["dina@example.com"], "role_ids": [], "group_ids": [], "workspaces": []}).json()["items"][0]
    dina = client("10.9.1.9").post(f"/api/auth/invites/{token_of(r['link'])}/accept", json={"password": USER_PW, "display_name": "Di\u202ena\u200b\x07 \u05d3\u200c\u05d9"})
    check("invite: a display name loses control and direction-override characters (it would reorder 'Signed in as ... Not you?') and keeps right-to-left text",
          dina.status_code == 200 and dina.json()["display_name"] == "Dina \u05d3\u200c\u05d9", dina.text)
    for what, clean in (("group name", lambda: settings_store.clean_name("Ops\u202e", "group name")), ("email", lambda: settings_store.normalize_email("a\ufeff@example.com"))):
        try:
            clean()
            refused = False
        except settings_store.Invalid:
            refused = True
        check(f"identity: a {what} with an invisible character is refused", refused)

    # ---- password reset
    ann = next(u for u in admin.get("/api/auth/users").json() if u["username"] == "ann@example.com")
    forgot = client("10.9.2.1")
    a = forgot.post("/api/auth/password/forgot", json={"email": "ann@example.com"})
    b = forgot.post("/api/auth/password/forgot", json={"email": "nobody@example.com"})
    check("reset: forgot answers the same for a known and an unknown address", a.status_code == b.status_code == 200 and a.json() == b.json() == {"ok": True})
    check("reset: an unknown token is 410", client("10.9.2.2").post("/api/auth/password/reset/check", json={"token": "x" * 43}).status_code == 410)
    link = admin.post(f"/api/auth/users/{ann['id']}/reset-link").json()["link"]
    rt = token_of(link)
    ann_session = client("10.9.2.3")
    ann_session.post("/api/auth/login", json={"username": "ann@example.com", "password": USER_PW})
    other = client("10.9.2.4")
    check("reset: the link checks out and shows only a masked address", (lambda j: j["valid"] and "ann@example.com" not in str(j))(other.post("/api/auth/password/reset/check", json={"token": rt}).json()))
    check("reset: a weak new password is refused and the link stays valid",
          other.post("/api/auth/password/reset", json={"token": rt, "password": "password1"}).status_code == 400
          and other.post("/api/auth/password/reset/check", json={"token": rt}).status_code == 200)
    NEW_PW = "Marble-Ocelot-Tundra-264"
    check("reset: a good password is accepted", other.post("/api/auth/password/reset", json={"token": rt, "password": NEW_PW}).status_code == 200)
    check("reset: the link works once", other.post("/api/auth/password/reset", json={"token": rt, "password": NEW_PW + "x"}).status_code == 410)
    check("reset: every session of the person ended", ann_session.get("/api/auth/status").json()["authenticated"] is False)
    check("reset: the old password no longer signs in", client("10.9.2.5").post("/api/auth/login", json={"username": "ann@example.com", "password": USER_PW}).status_code == 401)
    check("reset: the new password signs in", client("10.9.2.6").post("/api/auth/login", json={"username": "ann@example.com", "password": NEW_PW}).status_code == 200)

    # ---- sessions
    one = client("10.9.3.1")
    one.post("/api/auth/login", json={"username": "ann@example.com", "password": NEW_PW})
    two, three = client("10.9.3.2"), client("10.9.3.3")
    two.post("/api/auth/login", json={"username": "ann@example.com", "password": NEW_PW})
    three.post("/api/auth/login", json={"username": "ann@example.com", "password": NEW_PW})
    listing = one.get("/api/auth/sessions").json()
    mine = [s for s in listing["items"] if s["current"]]
    check("sessions: the list marks this browser and shows the others", len(mine) == 1 and len(listing["items"]) >= 3)
    check("sessions: this session cannot be ended from the list (409)", one.delete(f"/api/auth/sessions/{mine[0]['id']}").status_code == 409)
    victim = next(s for s in listing["items"] if not s["current"])
    check("sessions: ending another session works", one.delete(f"/api/auth/sessions/{victim['id']}").status_code == 200)
    check("sessions: ending it twice is 404", one.delete(f"/api/auth/sessions/{victim['id']}").status_code == 404)
    check("sessions: end all others keeps this one", one.post("/api/auth/sessions/revoke-others").status_code == 200
          and one.get("/api/auth/status").json()["authenticated"] and len(one.get("/api/auth/sessions").json()["items"]) == 1)
    check("sessions: the others are signed out", not two.get("/api/auth/status").json()["authenticated"] and not three.get("/api/auth/status").json()["authenticated"])
    _, token = settings_store.create_token(ann["id"], creator=settings_store.get_principal(ann["id"]), comment="x", lifetime_days=1, all_permissions=True, allow_admin=False)
    bearer = TestClient(app, client=("10.9.3.5", 50000), headers={**ORIGIN, "Authorization": f"Bearer {token}"})
    check("sessions: an API token cannot list or end sessions", bearer.get("/api/auth/sessions").status_code == 403 and bearer.post("/api/auth/sessions/revoke-all").status_code in (401, 403))
    check("sessions: end everywhere signs this browser out too", one.post("/api/auth/sessions/revoke-all").status_code == 200 and not one.get("/api/auth/status").json()["authenticated"])

    # ---- trusted devices (needs a second factor)
    bob = client("10.9.4.1")
    bob_invite = admin.post("/api/auth/invites", json={"emails": ["bob@example.com"], "role_ids": [], "group_ids": [], "workspaces": []}).json()["items"][0]
    bob.post(f"/api/auth/invites/{token_of(bob_invite['link'])}/accept", json={"password": USER_PW})
    secret = bob.post("/api/auth/mfa/totp", json={"password": USER_PW}).json()["secret"]
    check("mfa: enrolment with a good code works", bob.post("/api/auth/mfa/totp/confirm", json={"code": totp(secret)}).status_code == 200)
    bob.post("/api/auth/logout")
    step = bob.post("/api/auth/login", json={"username": "bob@example.com", "password": USER_PW}).json()
    check("mfa: a password alone is not enough", step.get("mfa_required") is True and not bob.get("/api/auth/status").json()["authenticated"])
    check("mfa: a wrong code is refused", bob.post("/api/auth/login/mfa", json={"mfa_token": step["mfa_token"], "code": "000000"}).status_code == 401)
    r = bob.post("/api/auth/login/mfa", json={"mfa_token": step["mfa_token"], "code": totp(secret, 1), "trust_device": True})
    check("mfa: the right code signs in and trusts the device", r.status_code == 200 and bob.get("/api/auth/sessions").json()["trusted_devices"])
    bob.post("/api/auth/logout")
    r = bob.post("/api/auth/login", json={"username": "bob@example.com", "password": USER_PW})
    check("trusted device: the next sign-in skips the second factor", r.status_code == 200 and not r.json().get("mfa_required") and bob.get("/api/auth/status").json()["authenticated"])
    check("trusted device: revoking all brings the second factor back", bob.post("/api/auth/trusted-devices/revoke-all").status_code == 200
          and (bob.post("/api/auth/logout") and bob.post("/api/auth/login", json={"username": "bob@example.com", "password": USER_PW}).json().get("mfa_required") is True))

    # ---- administrator resets end trusted devices; an invitation is applied only while its creator may still hand it out
    bob_id = next(u for u in admin.get("/api/auth/users").json() if u["username"] == "bob@example.com")["id"]
    auth_store.add_trusted_device(bob_id, "device-secret", "laptop", "10.0.0.1", 3600)
    check("admin reset: a second-factor reset removes the factor and every trusted device",
          admin.post(f"/api/auth/users/{bob_id}/mfa/reset").status_code == 200 and not auth_store.list_trusted_devices(bob_id) and not auth_store.mfa_enabled(bob_id))
    auth_store.add_trusted_device(bob_id, "device-secret-2", "phone", "10.0.0.2", 3600)
    check("admin reset: a password reset removes trusted devices too", admin.post(f"/api/auth/users/{bob_id}/password", json={"password": os.urandom(16).hex() + "Ab!1"}).status_code == 200
          and not auth_store.list_trusted_devices(bob_id))
    editor_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == "Editor")
    account_admin_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == "Account Admin")
    owner_pid = settings_store.owner()["id"]
    plain_pid = next(u for u in admin.get("/api/auth/users").json() if u["username"] == "ann@example.com")["id"]

    def pending(email: str, creator: str, creator_name: str, roles: list[str]) -> dict:
        row = {"id": email.split("@")[0], "token_hash": invites.hash_token(email), "email": email, "role_ids": roles, "group_ids": [], "workspaces": [], "note": "",
               "created_by": creator, "created_by_name": creator_name, "created_at": int(time.time()), "expires_at": int(time.time()) + 3600}
        auth_store.create_invite(row)
        return row

    stale = pending("sso-stale@example.com", plain_pid, "ann", [account_admin_id])
    person = settings_store.create_principal("user", "sso-stale@example.com", "stale", [], [])
    invites.apply_pending("sso-stale@example.com", person)
    check("sso invite: an invitation a plain user issued for Account Admin grants nothing when applied at sign-in",
          not rbac.is_account_admin(person["id"]) and auth_store.get_invite(stale["id"])["status"] == "revoked")
    good = pending("sso-good@example.com", owner_pid, "owner", [editor_id])
    person = settings_store.create_principal("user", "sso-good@example.com", "good", [], [])
    invites.apply_pending("sso-good@example.com", person)
    rbac.invalidate()  # the store writes roles without telling this process' snapshot; the next request would see them
    check("sso invite: one from the owner is applied", "Editor" in [r["name"] for r in settings_store.get_principal(person["id"])["roles"]] and auth_store.get_invite(good["id"])["status"] == "accepted")

    # ---- forced password change
    cat = client("10.9.5.1")
    cat_invite = admin.post("/api/auth/invites", json={"emails": ["cat@example.com"], "role_ids": [], "group_ids": [], "workspaces": []}).json()["items"][0]
    cat.post(f"/api/auth/invites/{token_of(cat_invite['link'])}/accept", json={"password": USER_PW})
    cat_id = next(u for u in admin.get("/api/auth/users").json() if u["username"] == "cat@example.com")["id"]
    check("forced change: off by default", cat.get("/api/auth/status").json()["user"]["password_change_required"] is False)
    check("forced change: an administrator can require it", admin.post(f"/api/auth/users/{cat_id}/password-change-required", json={"required": True}).status_code == 200
          and cat.get("/api/auth/status").json()["user"]["password_change_required"] is True)
    check("forced change: the same password is refused", cat.put("/api/auth/password", json={"current_password": USER_PW, "new_password": USER_PW}).status_code == 400)
    check("forced change: a wrong current password is refused", cat.put("/api/auth/password", json={"current_password": "nope", "new_password": "Cobalt-Heron-Quarry-882"}).status_code == 400)
    check("forced change: a new password clears the requirement", cat.put("/api/auth/password", json={"current_password": USER_PW, "new_password": "Cobalt-Heron-Quarry-882"}).status_code == 200
          and cat.get("/api/auth/status").json()["user"]["password_change_required"] is False)
    reset_password = os.urandom(16).hex() + "Ab!1"
    check("forced change: an administrator-set password requires a change", admin.post(f"/api/auth/users/{cat_id}/password", json={"password": reset_password}).status_code == 200
          and (lambda c: c.post("/api/auth/login", json={"username": "cat@example.com", "password": reset_password}) and c.get("/api/auth/status").json()["user"]["password_change_required"])(client("10.9.5.2")))

    # ---- lockout
    statuses = []
    for _ in range(9):
        r = TestClient(app, client=("10.9.6.1", 50000), headers=ORIGIN).post("/api/auth/login", json={"username": "ann@example.com", "password": "wrong-password-1"})
        statuses.append(r.status_code)
    check("lockout: 8 failures, then 429 with Retry-After", statuses[:8] == [401] * 8 and statuses[8] == 429 and int(r.headers.get("Retry-After", "0")) > 0)
    check("lockout: another address is not locked by the first", client("10.9.6.2").post("/api/auth/login", json={"username": "ann@example.com", "password": NEW_PW}).status_code == 200)

    # ---- enumeration timing (scrypt runs for unknown users too; medians of 6 each, 2x tolerance)
    def timed(fn, n=6) -> float:
        samples = []
        for i in range(n):
            t0 = time.perf_counter()
            fn(i)
            samples.append(time.perf_counter() - t0)
        return statistics.median(samples)
    known = timed(lambda i: client(f"10.9.7.{i + 1}").post("/api/auth/login", json={"username": "cat@example.com", "password": "wrong-password-1"}))
    unknown = timed(lambda i: client(f"10.9.8.{i + 1}").post("/api/auth/login", json={"username": f"ghost{i}@example.com", "password": "wrong-password-1"}))
    check(f"enumeration: sign-in takes the same time for unknown and known users ({known * 1000:.0f} ms vs {unknown * 1000:.0f} ms)", 0.5 < known / unknown < 2.0)
    k = timed(lambda i: client(f"10.9.9.{i + 1}").post("/api/auth/password/forgot", json={"email": "cat@example.com"}))
    u = timed(lambda i: client(f"10.9.10.{i + 1}").post("/api/auth/password/forgot", json={"email": f"ghost{i}@example.com"}))
    check(f"enumeration: forgot-password takes about the same time ({k * 1000:.1f} ms vs {u * 1000:.1f} ms)", abs(k - u) < 0.05 or 0.5 < k / u < 2.0)

    # ---- changing the sign-in email from Profile (password re-entry without a mail server, a confirmation link with one)
    NEW_EMAIL, NEWER_EMAIL = "olive@corp.example.org", "olive.owner@second.example.org"
    change = "/api/auth/email/change"
    check("email: a wrong password is refused (400)", admin.post(change, json={"email": NEW_EMAIL, "current_password": "nope"}).status_code == 400)
    check("email: no password is refused (400)", admin.post(change, json={"email": NEW_EMAIL}).status_code == 400)
    check("email: the address you already have is refused (400)", admin.post(change, json={"email": OWNER_EMAIL.upper(), "current_password": OWNER_PW}).status_code == 400)
    check("email: another account's address is refused (409)", admin.post(change, json={"email": "Ann@Example.com", "current_password": OWNER_PW}).status_code == 409)
    check("email: localhost and .local names are refused (400)", all(admin.post(change, json={"email": e, "current_password": OWNER_PW}).status_code == 400 for e in ("me@localhost", "me@box.local", "nope")))
    check("email: an API token cannot change it", bearer.post(change, json={"email": NEW_EMAIL, "current_password": USER_PW}).status_code in (401, 403))
    r = admin.post(change, json={"email": NEW_EMAIL.upper(), "current_password": OWNER_PW})
    check("email: without a mail server the password is enough and the change is immediate", r.status_code == 200 and r.json()["status"] == "changed" and r.json()["user"]["username"] == NEW_EMAIL, r.text)
    check("email: the old address no longer signs in, the new one does", client("10.9.0.8").post("/api/auth/login", json={"username": OWNER_EMAIL, "password": OWNER_PW}).status_code == 401
          and client("10.9.0.9").post("/api/auth/login", json={"username": NEW_EMAIL, "password": OWNER_PW}).json().get("mfa_required") is True)
    check("email: this session stays signed in as the same owner, other sessions end", admin.get("/api/auth/status").json()["user"]["username"] == NEW_EMAIL and rbac.owner_id() == seed["id"]
          and not probe.get("/api/auth/status").json()["authenticated"])
    check("email: the owner role, MFA and the only listed user are unchanged", [u["username"] for u in admin.get("/api/settings/users").json() if u["id"] == seed["id"]] == [NEW_EMAIL]
          and admin.get("/api/auth/me").json()["mfa_enabled"] is True and "Owner" in admin.get("/api/auth/me").json()["roles"])
    check("email: names recorded under the old email follow (token creator, other stores)", settings_store.get_token(seed_token["id"])["created_by"] == NEW_EMAIL and legacy.verify(NEW_EMAIL))
    audit = settings_store.query_audit(None, "auth.email.change", None, 5, 0)["items"]
    check("email: audit records the change under the new email, with the old one", bool(audit) and audit[0]["actor"] == NEW_EMAIL and audit[0]["details"]["from"] == OWNER_EMAIL)
    check("email: recovery works with the new email", recover("--user", NEW_EMAIL, "--reset-mfa", "--keep-password").returncode == 0
          and admin.post("/api/auth/login", json={"username": NEW_EMAIL, "password": OWNER_PW}).status_code == 200)

    from app.auth import mailer
    sent: list[tuple[str, str, str]] = []
    real_configured, real_send = mailer.configured, mailer.send
    mailer.configured = lambda: True
    mailer.send = lambda address, subject, body: (sent.append((address, subject, body)), (True, None))[1]
    try:
        check("email: with a mail server a password is still required (400)", admin.post(change, json={"email": NEWER_EMAIL}).status_code == 400)
        mailer.send = lambda address, subject, body: (sent.append((address, subject, body)), (False, "boom"))[1]
        check("email: a mail server that fails is reported (502) and nothing changes", admin.post(change, json={"email": "third@example.org", "current_password": OWNER_PW}).status_code == 502
              and admin.get("/api/auth/status").json()["user"]["username"] == NEW_EMAIL)
        mailer.send = lambda address, subject, body: (sent.append((address, subject, body)), (True, None))[1]
        r = admin.post(change, json={"email": NEWER_EMAIL, "current_password": OWNER_PW})
        check("email: with a mail server the link goes to the new address and nothing changes yet",
              r.status_code == 200 and r.json() == {"status": "confirmation_sent", "email": NEWER_EMAIL} and sent[-1][0] == NEWER_EMAIL and "Confirm" in sent[-1][1]
              and admin.get("/api/auth/status").json()["user"]["username"] == NEW_EMAIL, r.text)
        link_token = re.search(r"/confirm-email/(\S+)", sent[-1][2]).group(1)  # type: ignore[union-attr]
        confirm = "/api/auth/email/confirm"
        ann_now = client("10.9.0.10")
        ann_now.post("/api/auth/login", json={"username": "ann@example.com", "password": NEW_PW})
        check("email: another account cannot use the link (410)", ann_now.post(confirm, json={"token": link_token}).status_code == 410)
        check("email: a bad token is refused (410)", admin.post(confirm, json={"token": "x" * 43}).status_code == 410)
        r = admin.post(confirm, json={"token": link_token})
        check("email: the signed-in owner confirms and the email changes", r.status_code == 200 and r.json()["username"] == NEWER_EMAIL and rbac.owner_id() == seed["id"], r.text)
        check("email: the link works once", admin.post(confirm, json={"token": link_token}).status_code == 410)
        time.sleep(0.5)
        check("email: the previous address is told", any(a == NEW_EMAIL and "changed" in s for a, s, _ in sent))
        check("email: names follow again and every listing shows only the owner", legacy.verify(NEWER_EMAIL) and settings_store.get_token(seed_token["id"])["created_by"] == NEWER_EMAIL
              and NEWER_EMAIL in [u["username"] for u in admin.get("/api/settings/users").json()])
    finally:
        mailer.configured, mailer.send = real_configured, real_send

    # ---- return paths after single sign-on
    attacks = ["//evil.com", "/\\evil.com", "javascript:alert(1)", "https://evil.com", "evil.com", "", None, "/\\\\evil.com", "/\t/evil.com", "/\n/evil.com", "/\x00/evil.com"]
    check("next: the single sign-on return path (OIDC and SAML) refuses other origins and control characters",
          all(oidc.safe_next(a) == "/" for a in attacks) and oidc.safe_next("/catalog?x=1") == "/catalog?x=1" and oidc.safe_next("/%09/x") == "/%09/x")
    resp = auth_router._signed_in("//evil.com")
    check("next: single sign-on returns through the sign-in page", resp.headers["location"].endswith("/login?next=%2F") and resp.status_code == 303)

    print()
    if failures:
        print(f"{len(failures)} check(s) failed:")
        for f in failures:
            print("  -", f)
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        import shutil
        shutil.rmtree(HOME, ignore_errors=True)
    sys.exit(code)
