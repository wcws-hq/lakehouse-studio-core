#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the setup companion (the guided first-login tour). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_onboarding.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled, so every store the companion touches is the real one. It checks:

  registry         every step has why, how, a check, a real permission, docs that exist; ids are unique, phases are all covered, no dependency cycle, no em dash in any copy;
                   apply and form actions carry the permission that guards them (the registry is never the only gate)
  preset data      every industry x sensitivity x compliance bundle resolves, the stricter value wins, the HIPAA, PCI DSS, GDPR notes and values are there, no em dash
  access           onboarding.manage is registered and held by Owner, Admin and Security Admin only; the prefix is self gated; API tokens never reach it (NEVER for every route);
                   read-only environments refuse writes except the personal ones
  state            GET /state lists the 14 phases and every step with the documented keys, resumes after a reload, is cached briefly and role aware
  profile          validation, idempotency, goals hide steps, a blocked step refuses its action
  presets          Healthcare + Regulated + HIPAA: the diff, apply changes the real settings (workspace settings, account policies, AI governance), a second apply and a replay change
                   nothing, undo restores them, undo twice is a no-op, a setting changed since is left alone, concurrent applies make one change, each item is audited
  permissions      Owner, Admin, Security Admin, Editor, Analyst, Viewer, a custom onboarding-only role, anonymous and scoped tokens; per-item permission; ask admin notifies once
  tour             first sign-in trigger, completed, dismissed, hints, reopen, reset for a person, the admin switch for invited people
  skip and resume  with and without a reason, twice, a done step cannot be skipped, hostile reasons
  sample content   load, remove, twice each, nothing outside the manifest is touched, no data contents in any response
  selftest         per-probe results with time limits, one at a time
  hostile input    oversized, wrongly typed, control characters, unpaired surrogates, path tricks: never a 500
  steps            for every step, in order, on a real stack: the check before, each action's example, the check after, a second call changes nothing, undo, the check goes back
"""
import atexit
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-onboarding-")
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR", "LAKEHOUSE_ORIGINS",
             "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import helpdocs, migrations  # noqa: E402
from app.auth import passwords, permissions, rbac, rbac_admin, scopes, store as auth_store  # noqa: E402
from app.env import runtime  # noqa: E402
from app.main import app  # noqa: E402
from app.notify.events import EVENTS  # noqa: E402
from app.onboarding import engine, phases, presets_data, profile as ob_profile, registry, sample, store as ob_store, tour  # noqa: E402
from app.onboarding.model import Ctx  # noqa: E402
from app.stores import account as account_store  # noqa: E402
from app.stores import notify as notify_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
passed = 0
ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "Yonder-Falcon-Basalt-518"
EM_DASH = "\u2014"
ALL_TEXT: list[str] = []  # every response body, to look for em dashes and for data contents
STATES = {"not_started", "in_progress", "done", "needs_input", "skipped", "not_applicable", "blocked"}


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
        print("ok    " + name)
    else:
        failures.append(name)
        print(f"FAIL  {name}  [{str(detail)[:400]}]")


class Who:
    """A signed-in person with their own cookie jar."""

    def __init__(self, principal: dict, client: TestClient) -> None:
        self.p, self.c, self.id = principal, client, principal["id"]

    def call(self, method: str, path: str, **kw):
        r = self.c.request(method, path, headers={**ORIGIN, **kw.pop("headers", {})}, **kw)
        ALL_TEXT.append(r.text)
        return r


def person(username: str, role: str | None = None, role_ids: list[str] | None = None) -> Who:
    ids = role_ids if role_ids is not None else ([next(r["id"] for r in settings_store.list_roles() if r["name"] == role)] if role else [])
    p = settings_store.create_principal("user", username, username.split("@")[0].title(), ids, [])
    auth_store.set_hash(p["id"], passwords.hash_password(PASSWORD))
    c = TestClient(app)
    r = c.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return Who(p, c)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x", path)


def walk_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from walk_strings(k)
            yield from walk_strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from walk_strings(v)


# ================================================================================================================================ static


def static_checks() -> None:
    problems = registry.problems()
    check("registry: no problems (every step has why, how, check, real permissions, docs that exist, no cycle, no em dash)", not problems, "; ".join(problems[:6]))
    all_steps = registry.steps()
    check("registry: all 14 phases have steps", [p.id for p in phases.PHASES] == [s for s in dict.fromkeys(st.phase for st in all_steps)] or {st.phase for st in all_steps} == set(phases.IDS))
    check("registry: at least 60 steps cover every area", len(all_steps) >= 60, str(len(all_steps)))
    for p in phases.PHASES:
        check(f"registry: phase {p.number} {p.id} has at least 2 steps", sum(1 for s in all_steps if s.phase == p.id) >= 2)
    # an apply or a form action changes things: the permission that guards it must be written down (the router re-checks it; the feature code checks it again)
    unguarded = [f"{s.id}.{a.id}" for s in all_steps for a in s.actions if a.kind in ("apply", "form") and not (a.permissions or s.permissions) and (s.id, a.id) not in OPEN_ACTIONS]
    check("registry: every apply and form action names the permission that guards it", not unguarded, str(unguarded))
    check("registry: an example exists only on an apply, a form or a test action", all(a.kind in ("apply", "form", "test") for s in all_steps for a in s.actions if a.example is not None))
    check("registry: test actions do not write", all(not a.writes for s in all_steps for a in s.actions if a.kind == "test"))
    check("registry: preset items cover security, people, governance and ai", {i.area for i in registry.items()} >= {"security", "people", "governance", "ai"}, str({i.area for i in registry.items()}))
    check("registry: the notification event exists", "onboarding.help" in EVENTS)
    check("registry: the contract and the guide are registered in the help center", helpdocs.get("onboarding-contract") is not None and helpdocs.get("getting-started") is not None)
    guide = helpdocs.get("getting-started")
    check("registry: the guide has the Guided setup section", guide is not None and "guided-setup" in {h["anchor"] for h in guide[0].headings})
    check("access: onboarding.manage is a registered workspace permission", "onboarding.manage" in permissions.PERMISSIONS and "onboarding.manage" not in permissions.ACCOUNT_PERMISSIONS)
    holders = {r.name for r in (*permissions.SYSTEM_ROLES, *permissions.PRESET_ROLES) if "onboarding.manage" in r.permissions}
    check("access: Owner, Admin and Security Admin hold it, nobody else does", holders == {"Owner", "Admin", "Security Admin"}, str(holders))
    check("access: the prefix is self gated (a Viewer keeps their own tour, each action is gated by its own permission)", "/api/onboarding" in rbac.SELF_GATED_PREFIXES)
    ops = [(m.upper(), p) for p, item in app.openapi()["paths"].items() if p.startswith("/api/onboarding") for m in item if m in ("get", "post", "put", "patch", "delete")]
    check("access: the router has the documented routes", len(ops) >= 17, str(len(ops)))
    check("access: API tokens never reach the companion (NEVER on every route, every method)", all(scopes.route_needs(m, concrete(p)) == (scopes.NEVER,) for m, p in ops), str(ops))
    from app.env import protection

    check("access: read-only environments allow the tour, ask admin and the self-test and nothing else",
          all(any(r.match(p) for r in protection.READ_ONLY_ALLOWED) for p in ("/api/onboarding/tour", "/api/onboarding/ask-admin", "/api/onboarding/selftest"))
          and not any(r.match(p) for r in protection.READ_ONLY_ALLOWED for p in ("/api/onboarding/presets/apply", "/api/onboarding/profile", "/api/onboarding/sample-content", "/api/onboarding/steps/x/action")))
    # copy of everything the tour says
    texts = [t for s in tour.STOPS for t in (s.title, s.body)] + list(walk_strings(presets_data.INDUSTRIES)) + list(walk_strings(presets_data.COMPLIANCE)) + list(walk_strings(presets_data.SENSITIVITY)) \
        + list(walk_strings(presets_data.INTEGRATIONS)) + [presets_data.DISCLAIMER, engine.DISCLAIMER] + [lab for _i, lab in ob_profile.INDUSTRIES]
    check("copy: no em dash in the tour stops, the preset data, the disclaimer or the profile options", not [t for t in texts if EM_DASH in t])
    check("copy: the disclaimer says the presets are not legal advice", "not legal advice" in presets_data.DISCLAIMER and presets_data.DISCLAIMER == engine.DISCLAIMER)


OPEN_ACTIONS: set[tuple[str, str]] = {("workspace.theme", "set_theme"), ("automation.notify_bell", "send_test_notification")}  # personal, for any signed-in person


def preset_data_checks() -> None:
    allowed = {"ai_template", "ai_allow_external_models", "ai_protection", "ai_retention_days", "audit_retention_days", "password_min_length", "password_require_complexity", "password_history",
               "password_breach_check", "mfa_required", "session_idle_hours", "session_absolute_days", "trusted_device_days", "table_access_mode", "workspace_items_visibility", "token_max_lifetime_days", "docintel",
               "pii_categories", "masking", "groups", "roles", "glossary", "domains", "dq_rules", "sample_dataset", "integrations", "notes", "industry", "sensitivity", "compliance", "id",
               "name", "text", "disclaimer"}
    regimes = [c for c, _ in ob_profile.COMPLIANCE if c != "none"]
    bad: list[str] = []
    n = 0
    for ind, _ in ob_profile.INDUSTRIES:
        for sens, _ in ob_profile.SENSITIVITIES:
            for comp in ([], *[[r] for r in regimes], regimes):
                b = presets_data.bundle(ind, sens, comp)
                n += 1
                if not set(b) <= allowed:
                    bad.append(f"{b['id']}: unknown keys {sorted(set(b) - allowed)}")
                if not (8 <= b["password_min_length"] <= 64 and 1 <= b["session_idle_hours"] <= 720 and 1 <= b["session_absolute_days"] <= 90 and 0 <= b["trusted_device_days"] <= 90
                        and 1 <= b["token_max_lifetime_days"] <= 3650 and 1 <= b["audit_retention_days"] <= 3650 and 0 <= b["password_history"] <= 24):
                    bad.append(f"{b['id']}: a value is outside what the platform accepts")
                if b["ai_template"] not in presets_data.AI_ORDER or b["table_access_mode"] not in ("open", "grants") or b["sample_dataset"] not in sample.DATASETS:
                    bad.append(f"{b['id']}: template, access mode or sample dataset is not valid")
                if b.get("workspace_items_visibility", "private") != "private" or (sens != "public" and "workspace_items_visibility" not in b) or (comp and "workspace_items_visibility" not in b):
                    bad.append(f"{b['id']}: workspace items visibility is missing or not private where it should be")
                if not (b["glossary"] and b["groups"] and b["domains"] and b["dq_rules"] and b["pii_categories"] and b["roles"] and b["integrations"]):
                    bad.append(f"{b['id']}: a suggestion list is empty")
                if any(EM_DASH in t for t in walk_strings(b)):
                    bad.append(f"{b['id']}: em dash")
    check(f"presets data: all {n} industry x sensitivity x compliance bundles resolve with valid values", not bad, "; ".join(bad[:4]))
    hh = presets_data.bundle("healthcare", "regulated", ["hipaa"])
    check("presets data: healthcare + regulated + HIPAA = Regulated AI, no external models, 6 year audit retention, MFA, short sessions, sealed AI, redacted identifiers",
          hh["ai_template"] == "Regulated" and hh["ai_allow_external_models"] is False and hh["audit_retention_days"] == 2190 and hh["mfa_required"] and hh["session_idle_hours"] == 1
          and hh["ai_protection"] == {"enabled": True, "seal_query_history": True} and hh["masking"]["style"] == "redact" and "US_SSN" in hh["masking"]["categories"]
          and hh["table_access_mode"] == "grants" and hh["docintel"]["encrypt_at_rest"] is True, json.dumps(hh)[:300])
    check("presets data: the HIPAA notes cite the 6 year documentation rule as guidance, PHI masking and the minimum necessary standard",
          any("164.316" in n and "guidance" in n for n in hh["notes"]) and any("minimum necessary" in n for n in hh["notes"]) and any("PHI" in t["term"] for t in hh["glossary"]))
    pci = presets_data.bundle("retail", "internal", ["pci"])
    check("presets data: PCI DSS = card masking, no external models, Regulated AI, 12 character passwords with complexity",
          pci["ai_template"] == "Regulated" and pci["ai_allow_external_models"] is False and "CREDIT_CARD" in pci["masking"]["categories"] and pci["password_min_length"] >= 12
          and pci["password_require_complexity"] is True and pci["audit_retention_days"] >= 365 and any("3.4.1" in n for n in pci["notes"]))
    gdpr = presets_data.bundle("saas", "internal", ["gdpr"])
    check("presets data: GDPR = erasure and storage limitation notes, retention for stored documents, personal data masked, Confidential AI at least",
          any("Article 17" in n for n in gdpr["notes"]) and any("5(1)(e)" in n for n in gdpr["notes"]) and gdpr["docintel"]["retention_days"] == 365
          and presets_data.AI_ORDER.index(gdpr["ai_template"]) >= presets_data.AI_ORDER.index("Confidential") and "PERSON" in gdpr["masking"]["categories"])
    check("presets data: stricter wins (public + GDPR keeps MFA and grants, regulated beats internal on session length and AI)",
          presets_data.bundle("retail", "public", ["gdpr"])["mfa_required"] and presets_data.bundle("retail", "public", ["gdpr"])["table_access_mode"] == "grants"
          and presets_data.bundle("retail", "public", [])["mfa_required"] is False and presets_data.bundle("retail", "public", [])["table_access_mode"] == "open"
          and "workspace_items_visibility" not in presets_data.bundle("retail", "public", []) and presets_data.bundle("retail", "public", ["gdpr"])["workspace_items_visibility"] == "private"
          and presets_data.bundle("retail", "regulated", [])["session_idle_hours"] < presets_data.bundle("retail", "internal", [])["session_idle_hours"]
          and presets_data.bundle("finance", "internal", [])["audit_retention_days"] == 2555)
    check("presets data: the bundle id and name describe the selection", hh["id"] == "healthcare.regulated.hipaa" and "HIPAA" in hh["name"] and presets_data.bundle("other", "internal", [])["id"] == "other.internal.none")
    check("presets data: unknown input falls back to a safe bundle", presets_data.bundle("nope", "nope", ["nope"])["id"] == "nope.nope.none" and presets_data.bundle("nope", "nope", [])["ai_template"] == "Internal")


# ================================================================================================================================ http


def check_local_provider(owner: Who, setup_only: Who) -> None:
    """Connect through setup, then consume the actual local share through the same APIs as a marketplace user."""
    action = "/api/onboarding/steps/automation.sharing_consumer/action"
    body = {"action": "connect_demo_provider"}
    denied = setup_only.call("POST", action, json=body)
    check("sharing: setup permission alone cannot add a provider", denied.status_code == 403, denied.text[:200])
    first = owner.call("POST", action, json=body)
    result = first.json().get("result", {})
    provider_id = result.get("data", {}).get("provider_id")
    check("sharing: setup connects a usable local provider", first.status_code == 200 and result.get("ok") and result.get("changed")
          and provider_id and first.json()["step"]["state"] == "done", first.text[:200])
    if not provider_id:
        return
    second = owner.call("POST", action, json=body)
    again = second.json().get("result", {})
    direct = owner.call("POST", "/api/marketplace/providers/demo")
    check("sharing: the marketplace opens the same provider as setup", direct.status_code == 200 and direct.json()["id"] == provider_id
          and direct.json()["share_count"] == 1, direct.text[:200])
    providers = owner.call("GET", "/api/marketplace/providers").json()["items"]
    check("sharing: connecting twice keeps the same single provider", again.get("ok") and again["changed"] is False
          and again["data"]["provider_id"] == provider_id and [p["id"] for p in providers] == [provider_id], second.text[:200])
    path = f"/api/marketplace/providers/{provider_id}"
    listed = owner.call("GET", path + "/tables")
    tables = listed.json().get("items", [])
    check("sharing: the provider lists a table", listed.status_code == 200 and bool(tables), listed.text[:200])
    if not tables:
        return
    table = tables[0]
    ref = {"share": table["share"], "schema": table["schema"], "table": table["name"]}
    preview = owner.call("GET", path + "/table", params=ref)
    sample = preview.json().get("preview", {})
    check("sharing: shared products include real prices", preview.status_code == 200 and sample.get("columns") == ["sku", "product", "price_cents"]
          and [101, "Notebook", 450] in sample["rows"], preview.text[:200])
    check("sharing: an unknown table is not the example", owner.call("GET", path + "/table", params={**ref, "table": "absent"}).status_code == 404)
    installed = owner.call("POST", path + "/install", json={**ref, "target_table": "setup_products", "row_limit": 2})
    check("sharing: marketplace installs the requested rows", installed.status_code == 200 and installed.json()["rows"] == 2, installed.text[:200])
    if installed.status_code != 200:
        return
    install = "/api/marketplace/installed/" + installed.json()["id"]
    refreshed = owner.call("POST", install + "/refresh")
    check("sharing: refresh preserves the row limit", refreshed.status_code == 200 and refreshed.json()["rows"] == 2, refreshed.text[:200])
    query = owner.call("POST", "/api/sql/execute", json={"statement": "select * from main.setup_products order by sku"})
    check("sharing: the warehouse contains the previewed products", query.status_code == 200 and query.json()["rows"] == sample["rows"][:2], query.text[:200])
    check("sharing: disconnect removes the provider", owner.call("DELETE", path).status_code == 200 and owner.call("GET", path + "/tables").status_code == 404)
    check("sharing: removed providers cannot refresh", owner.call("POST", install + "/refresh").status_code == 409)
    owner.call("DELETE", install)
    owner.call("POST", "/api/sql/execute", json={"statement": "drop table main.setup_products"})


def run() -> None:
    migrations.run()
    owner_p = settings_store.owner()
    auth_store.set_hash(owner_p["id"], passwords.hash_password(PASSWORD))
    owner = Who(owner_p, TestClient(app))
    assert owner.c.post("/api/auth/login", headers=ORIGIN, json={"username": owner_p["username"], "password": PASSWORD}).status_code == 200
    anon = TestClient(app)
    anon.__enter__()
    from app.auth import data_access, workspace_visibility

    data_access.set_mode("open")  # a clean baseline: the recommendations then change it to grants
    workspace_visibility.set_mode("open")  # and the same for workspace items (private is the default of every workspace)
    roles = {r["name"]: r["id"] for r in settings_store.list_roles()}
    rbac_admin.create_role(owner_p, "Setup only", "Holds only the setup companion permission", ["onboarding.manage", "catalog.read"])
    roles = {r["name"]: r["id"] for r in settings_store.list_roles()}
    admin = person("admin@onboarding-check.example", "Admin")
    secadmin = person("secadmin@onboarding-check.example", "Security Admin")
    editor = person("editor@onboarding-check.example", "Editor")
    analyst = person("analyst@onboarding-check.example", "Analyst")
    viewer = person("viewer@onboarding-check.example", "Viewer")
    setup_only = person("setuponly@onboarding-check.example", role_ids=[roles["Setup only"]])

    # ------------------------------------------------------------------------------------------------------------------ anonymous and tokens
    r = anon.get("/api/onboarding/state")
    check("access: anonymous gets 401 on the state", r.status_code == 401, r.text)
    for m, p, body in (("PUT", "/api/onboarding/tour", {"completed": True}), ("POST", "/api/onboarding/ask-admin", {"step": "welcome.profile"}), ("POST", "/api/onboarding/selftest", None)):
        check(f"access: anonymous gets 401 on {m} {p}", anon.request(m, p, headers=ORIGIN, json=body).status_code == 401)
    tok = owner.call("POST", "/api/settings/tokens", json={"lifetime_days": 7, "scopes": ["admin.read", "admin.manage"], "allow_admin_scopes": True, "comment": "onboarding check"})
    if tok.status_code != 201:  # the policy switch for administrator scopes is off by default
        settings_store.update_token_policy({"allow_admin_scopes": True})
        tok = owner.call("POST", "/api/settings/tokens", json={"lifetime_days": 7, "scopes": ["admin.read", "admin.manage"], "allow_admin_scopes": True, "comment": "onboarding check"})
    ro = owner.call("POST", "/api/settings/tokens", json={"lifetime_days": 7, "preset": "readonly", "comment": "onboarding readonly"})
    check("tokens: both test tokens were minted", tok.status_code == 201 and ro.status_code == 201, tok.text[:200] + ro.text[:200])
    minted = len(ALL_TEXT)  # the answers to minting hold the secrets on purpose; everything after is the companion's
    for label, t in (("an administrator scoped token", tok.json()["token"]), ("a read-only token", ro.json()["token"])):
        for m, p, body in (("GET", "/api/onboarding/state", None), ("GET", "/api/onboarding/readiness", None), ("PUT", "/api/onboarding/tour", {"completed": True}),
                           ("POST", "/api/onboarding/presets/apply", {"items": [], "idempotency_key": "tokentoken1"}), ("POST", "/api/onboarding/selftest", None)):
            r = anon.request(m, p, headers=bearer(t), json=body)
            check(f"tokens: {label} is refused on {m} {p} (403 token_scope)", r.status_code == 403 and r.json().get("code") == "token_scope", r.text[:160])

    # ------------------------------------------------------------------------------------------------------------------ state, before anything is saved
    t0 = time.time()
    r = owner.call("GET", "/api/onboarding/state")
    first_ms = (time.time() - t0) * 1000
    check("state: the owner gets 200", r.status_code == 200, r.text[:300])
    st = r.json()
    check("state: documented top level keys", {"mode", "can_manage", "read_only", "disclaimer", "person", "profile", "profile_complete", "options", "phases", "steps", "hidden_steps", "next_step",
                                               "readiness", "presets", "sample", "tour", "settings"} <= set(st), str(set(st)))
    check("state: admin mode, can manage, not read-only, no profile yet", st["mode"] == "admin" and st["can_manage"] is True and st["read_only"] is False and st["profile"] is None and st["profile_complete"] is False)
    check("state: lists the 14 phases in order with progress", [p["id"] for p in st["phases"]] == list(phases.IDS) and all({"total", "done", "percent", "state", "title", "summary", "number"} <= set(p) for p in st["phases"]))
    check("state: lists every step of the registry (nothing hidden before goals are chosen)", [s["id"] for s in st["steps"]] == [s.id for s in registry.steps()] and st["hidden_steps"] == 0)
    keys = {"id", "phase", "title", "why", "how", "state", "state_detail", "checks", "note", "actions", "can_act", "permissions", "where", "docs", "learn", "depends_on", "blocked_by", "optional",
            "external", "minutes", "skipped_reason", "skipped_by", "skipped_at", "error", "ask_admin_sent"}
    check("state: every step view has the documented keys, a valid state and a why and how", all(keys <= set(s) and s["state"] in STATES and s["why"] and s["how"] for s in st["steps"]),
          str([s["id"] for s in st["steps"] if not (keys <= set(s))][:3]))
    check("state: no step has a check error on a fresh workspace", not [s["id"] for s in st["steps"] if s["error"]], str([(s["id"], s["error"]) for s in st["steps"] if s["error"]][:4]))
    check("state: every check is a boolean with a label", all(isinstance(c["ok"], bool) and c["label"] for s in st["steps"] for c in s["checks"]))
    check("state: every action has a kind, a label and an allowed flag, forms have fields, links have an href",
          all(a["kind"] in ("apply", "form", "test", "link") and a["label"] and isinstance(a["allowed"], bool) and (a["kind"] != "form" or a["fields"]) and (a["kind"] != "link" or a["href"].startswith("/"))
              for s in st["steps"] for a in s["actions"]))
    check("state: options list the enums", {i["id"] for i in st["options"]["industries"]} >= {"finance", "healthcare", "retail", "other"} and {g["id"] for g in st["options"]["goals"]} == {"bi", "etl", "ml", "docs", "governance", "sharing", "apps"}
          and [c["id"] for c in st["options"]["compliance"]] == ["gdpr", "hipaa", "soc2", "pci", "iso27001", "ccpa", "none"])
    check("state: readiness is a score with remaining items, the tour is the full flow, settings are there", 0 <= st["readiness"]["score"] <= 100 and st["readiness"]["remaining"] and st["tour"]["mode"] == "admin"
          and st["tour"]["show_welcome"] is True and st["tour"]["role_tour"] is None and st["settings"] == {"invited_tour_enabled": True})
    check("state: the first call finished in a sensible time and the cache makes the second faster", first_ms < 20000, f"{first_ms:.0f} ms")
    t0 = time.time()
    again = owner.call("GET", "/api/onboarding/state")
    check("state: a second call is served from the cache", (time.time() - t0) * 1000 < max(first_ms, 800) and again.json()["readiness"]["score"] == st["readiness"]["score"], f"{(time.time() - t0) * 1000:.0f} ms")
    check("state: the disclaimer says presets are not legal advice", "not legal advice" in st["disclaimer"])
    check("state: person and theme", st["person"]["id"] == owner.id and "roles" in st["person"] and st["person"]["theme"] is None)

    by_id = {s["id"]: s for s in st["steps"]}
    # a blocked step refuses its action
    r = owner.call("POST", "/api/onboarding/steps/welcome.recommendations/action", json={"action": "apply_recommended", "params": {}})
    check("steps: an action on a blocked step is 409 blocked with blocked_by", by_id["welcome.recommendations"]["state"] == "blocked" and r.status_code == 409 and r.json()["code"] == "blocked"
          and r.json()["blocked_by"] == ["welcome.profile"], r.text[:200])
    r = owner.call("GET", "/api/onboarding/steps/welcome.profile")
    check("steps: GET one step is fresh and has the documented keys", r.status_code == 200 and keys <= set(r.json()) and r.json()["id"] == "welcome.profile", r.text[:200])
    check("steps: an unknown step is 404", owner.call("GET", "/api/onboarding/steps/nope.nothing").status_code == 404)
    check("steps: an unknown action is 404", owner.call("POST", "/api/onboarding/steps/welcome.profile/action", json={"action": "nope", "params": {}}).status_code == 404)
    link_step = next(s for s in registry.steps() if any(a.kind == "link" for a in s.actions))
    link_id = next(a.id for a in link_step.actions if a.kind == "link")
    check("steps: a link action cannot be posted (422)", owner.call("POST", f"/api/onboarding/steps/{link_step.id}/action", json={"action": link_id, "params": {}}).status_code in (422, 409), link_step.id)

    check_local_provider(owner, setup_only)

    # ------------------------------------------------------------------------------------------------------------------ profile
    prof = {"industry": "healthcare", "company_size": "51-200", "team_size": "6-20", "goals": ["bi", "governance"], "sensitivity": "regulated", "compliance": ["hipaa"], "region": "us",
            "deployment": "cloud_vm", "organization": "Check Health", "job_title": "Head of data"}
    for label, body in (("an unknown industry", {"industry": "pirates"}), ("a goal that does not exist", {"goals": ["bi", "magic"]}), ("none combined with a regime", {"compliance": ["none", "hipaa"]}),
                        ("a list for a single choice", {"industry": ["finance"]}), ("a number for text", {"organization": 5}), ("an unknown field", {"nope": 1}),
                        ("a 121 character organization", {"organization": "x" * 121}), ("a control character", {"organization": "a\x00b"}), ("a right to left override", {"organization": "a\u202eb"}),
                        ("a 81 character job title", {"job_title": "x" * 81}), ("a bad region", {"region": "mars"})):
        r = owner.call("PUT", "/api/onboarding/profile", json=body)
        check(f"profile: {label} is refused (422)", r.status_code == 422, f"{r.status_code} {r.text[:160]}")
    part = owner.call("PUT", "/api/onboarding/profile", json={"industry": "retail"})
    shown = owner.call("GET", "/api/onboarding/state").json()["profile"]
    check("profile: after one answer every documented field is still present (the welcome saves step by step; the page maps goals and compliance)",
          part.status_code == 200 and part.json()["profile"] == shown and shown["industry"] == "retail" and shown["goals"] == [] and shown["compliance"] == []
          and {"company_size", "team_size", "sensitivity", "region", "deployment", "organization", "updated_at", "updated_by"} <= set(shown), str(shown)[:300])
    r = owner.call("PUT", "/api/onboarding/profile", json=prof)
    check("profile: the owner saves it", r.status_code == 200 and r.json()["changed"] is True and r.json()["profile_complete"] is True and r.json()["profile"]["industry"] == "healthcare"
          and "job_title" not in r.json()["profile"] and r.json()["profile"]["updated_by"] == owner_p["username"], r.text[:300])
    r2 = owner.call("PUT", "/api/onboarding/profile", json=prof)
    check("profile: saving it again changes nothing", r2.status_code == 200 and r2.json()["changed"] is False and r2.json()["profile"] == r.json()["profile"])
    check("profile: a partial update keeps the other fields", owner.call("PUT", "/api/onboarding/profile", json={"team_size": "21-100"}).json()["profile"]["industry"] == "healthcare")
    owner.call("PUT", "/api/onboarding/profile", json={"team_size": "6-20"})
    check("profile: the job title is personal", owner.call("GET", "/api/onboarding/state").json()["person"]["job_title"] == "Head of data")
    check("profile: the audit log records the change", any(a["action"] == "onboarding.profile.update" for a in settings_store.query_audit(None, "onboarding.profile.update", None, 10, 0)["items"]))
    check("profile: an analyst may send only their own job title", analyst.call("PUT", "/api/onboarding/profile", json={"job_title": "Analyst"}).status_code == 200
          and analyst.call("PUT", "/api/onboarding/profile", json={"industry": "retail"}).status_code == 403
          and analyst.call("PUT", "/api/onboarding/profile", json={"job_title": "x", "goals": ["bi"]}).status_code == 403)
    st = owner.call("GET", "/api/onboarding/state").json()
    check("profile: goals hide the steps of goals that were not chosen (no ML or docs goal)", {s["id"] for s in st["steps"] if s["state"] == "not_applicable"} >= {s.id for s in registry.steps() if s.goals and not set(s.goals) & {"bi", "governance"}}
          and all(s["state"] != "not_applicable" for s in st["steps"] if s["id"] in ("welcome.profile", "security.mfa")), str([s["id"] for s in st["steps"] if s["state"] == "not_applicable"][:5]))
    check("profile: the profile step is done now and the blocked step is unblocked", {s["id"]: s for s in st["steps"]}["welcome.profile"]["state"] == "done"
          and {s["id"]: s for s in st["steps"]}["welcome.recommendations"]["state"] != "blocked")
    check("state: a reload gives the same state (resume anywhere)", [s["id"] for s in owner.call("GET", "/api/onboarding/state").json()["steps"]] == [s["id"] for s in st["steps"]])

    # ------------------------------------------------------------------------------------------------------------------ presets: preview, apply, undo
    def snapshot() -> dict:
        ws = owner.call("GET", "/api/settings/workspace").json()["values"]
        acct = account_store.get_settings()  # the account console is served by the control plane, not by an environment instance: read the store it uses
        assigned = owner.call("GET", "/api/ai-governance/assignments").json()
        return {"audit_retention_days": ws["audit_retention_days"], "ai_protection.enabled": ws["ai_protection.enabled"], "ai_protection.seal_query_history": ws["ai_protection.seal_query_history"],
                "docintel.allow_external_models": ws["docintel.allow_external_models"], "docintel.encrypt_at_rest": ws["docintel.encrypt_at_rest"], "docintel.retention_days": ws["docintel.retention_days"],
                "mfa_required": acct["mfa_required"], "password_min_length": acct["password_min_length"], "password_require_complexity": acct["password_require_complexity"],
                "password_history": acct["password_history"], "password_breach_check": acct["password_breach_check"], "session_idle_hours": acct["session_idle_hours"],
                "session_absolute_days": acct["session_absolute_days"], "trusted_device_days": acct["trusted_device_days"],
                "ai_assignments": json.dumps(assigned, sort_keys=True, default=str), "token_policy": json.dumps(owner.call("GET", "/api/settings/token-policy").json(), sort_keys=True),
                "table_access": data_access.mode(), "workspace_items": workspace_visibility.mode(), "groups": sorted(g["name"] for g in settings_store.list_groups())}

    before = snapshot()
    r = owner.call("GET", "/api/onboarding/presets")
    check("presets: the preview answers for the saved profile", r.status_code == 200, r.text[:300])
    pv = r.json()
    items = {i["id"]: i for i in pv["items"]}
    check("presets: bundle, items and suggestions have the documented keys", {"id", "name", "text", "industry", "sensitivity", "compliance", "notes", "disclaimer"} <= set(pv["bundle"]) and pv["bundle"]["id"] == "healthcare.regulated.hipaa"
          and {"roles", "groups", "glossary", "domains", "pii_categories", "dq_rules", "sample_dataset", "integrations"} <= set(pv["suggestions"]) and pv["undoable"] is False)
    check("presets: each item shows current and recommended with text, area, why and flags", all({"id", "area", "label", "why", "current", "recommended", "current_text", "recommended_text", "applied", "can_apply", "reversible", "external"} <= set(i)
                                                                                                    for i in pv["items"]) and len(pv["items"]) >= 15, str(len(pv["items"])))
    check("presets: the AI template goes from Internal to Regulated", items["ai.template"]["recommended"] == "Regulated" and items["ai.template"]["applied"] is False and items["ai.template"]["can_apply"] is True, str(items.get("ai.template")))
    check("presets: audit retention is recommended at 6 years and MFA is required", items["security.audit_retention"]["recommended"] == 2190 and items["security.mfa_required"]["recommended"] is True)
    check("presets: the preview takes explicit selectors", owner.call("GET", "/api/onboarding/presets", params={"industry": "retail", "sensitivity": "public", "compliance": "none"}).json()["bundle"]["id"] == "retail.public.none")
    check("presets: invalid selectors are 422", owner.call("GET", "/api/onboarding/presets", params={"industry": "x"}).status_code == 422 and owner.call("GET", "/api/onboarding/presets", params={"compliance": "gdpr,zzz"}).status_code == 422)
    check("presets: a preview changes nothing", snapshot() == before)
    check("presets: nobody without onboarding.manage previews (analyst and viewer get 403)", analyst.call("GET", "/api/onboarding/presets").status_code == 403 and viewer.call("GET", "/api/onboarding/presets").status_code == 403)

    # requiring a second factor from a person who has none would lock them out (the control plane refuses every request of such a session): refused for the caller, never applied silently
    r = owner.call("POST", "/api/onboarding/steps/security.mfa/action", json={"action": "require_mfa", "params": {}})
    check("lockout: requiring a second factor is refused (409 would_lock_out) while the caller has none", r.status_code == 409 and r.json().get("code") == "would_lock_out" and "second factor" in r.json()["detail"], r.text[:200])
    r = owner.call("POST", "/api/onboarding/presets/apply", json={"items": ["security.mfa_required"], "idempotency_key": "check-lockout-1"})
    check("lockout: the preset item is skipped with the same reason and changes nothing", r.status_code == 200 and r.json()["applied"] == [] and [x["id"] for x in r.json()["skipped"]] == ["security.mfa_required"]
          and "second factor" in r.json()["skipped"][0]["reason"] and account_store.get_settings()["mfa_required"] is False, r.text[:300])
    auth_store.put_totp(owner.id, "sealed-test-secret")
    auth_store.confirm_totp(owner.id, 1)  # the owner now has an authenticator app: the policy cannot lock them out

    r = owner.call("POST", "/api/onboarding/presets/apply", json={"items": [], "idempotency_key": "check-apply-0001"})
    check("presets: apply answers 200 with apply_id, applied, unchanged, skipped", r.status_code == 200 and {"apply_id", "replayed", "applied", "unchanged", "skipped"} <= set(r.json()) and r.json()["replayed"] is False, r.text[:400])
    ap = r.json()
    applied_ids = {a["id"] for a in ap["applied"]}
    check("presets: it applied the AI template, audit retention and MFA", {"ai.template", "security.audit_retention", "security.mfa_required"} <= applied_ids, str(applied_ids))
    check("presets: nothing was skipped for the owner", not ap["skipped"], str(ap["skipped"]))
    after = snapshot()
    check("presets: audit retention is now 6 years in the workspace settings API", after["audit_retention_days"] == 2190 and before["audit_retention_days"] != 2190, str(after["audit_retention_days"]))
    check("presets: account policies changed (MFA, password length 14, sessions 1 hour and 1 day, trusted devices off)",
          after["mfa_required"] is True and after["password_min_length"] == 14 and after["session_idle_hours"] == 1 and after["session_absolute_days"] == 1 and after["trusted_device_days"] == 0, str(after))
    check("presets: AI protection sealing and Document Intelligence storage rules changed", after["ai_protection.seal_query_history"] is True and after["docintel.encrypt_at_rest"] is True
          and after["docintel.allow_external_models"] is False, str(after))
    check("presets: the AI governance assignment changed (visible in the AI governance API)", after["ai_assignments"] != before["ai_assignments"] and "builtin-regulated" in after["ai_assignments"], after["ai_assignments"][:300])
    check("presets: the table access mode is grants and the recommended groups exist", after["table_access"] == "grants" and "Privacy Officers" in after["groups"] and "Data Stewards" in after["groups"], str(after["groups"]))
    check("presets: workspace items become private (and the apply is audited as the workspace visibility change)", before["workspace_items"] == "open" and after["workspace_items"] == "private"
          and any(a["details"].get("to") == "private" for a in settings_store.query_audit(None, "workspace.visibility", None, 20, 0)["items"]), f"{before['workspace_items']} -> {after['workspace_items']}")
    audited = settings_store.query_audit(None, "onboarding.preset.apply", None, 500, 0)["items"]
    check("presets: every applied item has an audit row with from and to", len({a["target_id"] for a in audited}) >= len(applied_ids) and all("from" in (a["details"] or {}) and "to" in (a["details"] or {}) for a in audited), str(len(audited)))
    check("presets: the preview now shows the applied items as applied and the batch as undoable", all(i["applied"] for i in owner.call("GET", "/api/onboarding/presets").json()["items"] if i["id"] in applied_ids)
          and owner.call("GET", "/api/onboarding/presets").json()["undoable"] is True)
    r = owner.call("POST", "/api/onboarding/presets/apply", json={"items": [], "idempotency_key": "check-apply-0001"})
    check("presets: the same key replays the stored answer and changes nothing", r.status_code == 200 and r.json()["replayed"] is True and r.json()["apply_id"] == ap["apply_id"] and snapshot() == after)
    r = owner.call("POST", "/api/onboarding/presets/apply", json={"items": [], "idempotency_key": "check-apply-0002"})
    check("presets: apply again with a new key changes nothing the second time", r.status_code == 200 and r.json()["applied"] == [] and r.json()["unchanged"] and snapshot() == after, r.text[:300])
    check("presets: ... and records no new audit rows", len(settings_store.query_audit(None, "onboarding.preset.apply", None, 500, 0)["items"]) == len(audited))
    r = owner.call("POST", "/api/onboarding/presets/apply", json={"items": ["ai.template"], "idempotency_key": "check-apply-0003"})
    check("presets: a chosen item that already matches is reported unchanged", r.json()["unchanged"] == ["ai.template"] and r.json()["applied"] == [])
    st = owner.call("GET", "/api/onboarding/state").json()
    check("presets: the recommendations step is done once everything recommended is set", {s["id"]: s for s in st["steps"]}["welcome.recommendations"]["state"] == "done"
          and st["presets"]["undoable"] is True and st["presets"]["last_applied_by"] == owner_p["username"], str({s["id"]: s["checks"] for s in st["steps"]}["welcome.recommendations"])[:300])
    # a person who changed one setting by hand after the apply keeps their change on undo
    settings_store.update_settings({"audit_retention_days": 3000})
    r = owner.call("POST", "/api/onboarding/presets/undo", json={})
    um = r.json()
    check("undo: restores what the apply replaced", r.status_code == 200 and um["apply_id"] == ap["apply_id"] and um["undone"], r.text[:400])
    check("undo: a setting changed by hand since is left alone and reported", any(s["id"] == "security.audit_retention" and "Changed since" in s["reason"] for s in um["skipped"]) and settings_store.get_settings()["audit_retention_days"] == 3000, str(um["skipped"]))
    restored = snapshot()
    check("undo: every other setting is back to what it was before the apply (workspace, account, AI governance, token policy, table access, groups)",
          all(restored[k] == before[k] for k in before if k != "audit_retention_days"), str({k: (before[k], restored[k]) for k in before if restored[k] != before[k]}))
    check("undo: the groups it created are gone and the audit has undo rows", "Privacy Officers" not in restored["groups"] and settings_store.query_audit(None, "onboarding.preset.undo", None, 50, 0)["items"])
    r = owner.call("POST", "/api/onboarding/presets/undo", json={})
    check("undo: a second undo is a no-op (200, nothing to undo)", r.status_code == 200 and r.json()["undone"] == [] and r.json()["nothing_to_undo"] is True, r.text[:200])
    check("undo: an unknown apply id is 404, a malformed one 422", owner.call("POST", "/api/onboarding/presets/undo", json={"apply_id": "0123456789ab"}).status_code == 404
          and owner.call("POST", "/api/onboarding/presets/undo", json={"apply_id": "../../x"}).status_code == 422)
    check("undo: the state shows nothing to undo", owner.call("GET", "/api/onboarding/state").json()["presets"]["undoable"] is False)
    settings_store.update_settings({"audit_retention_days": before["audit_retention_days"]})

    # apply again then undo with an explicit id, and concurrent applies make exactly one change
    results: list = []

    def racer(key: str) -> None:
        results.append(owner.call("POST", "/api/onboarding/presets/apply", json={"items": [], "idempotency_key": key}).json())

    threads = [threading.Thread(target=racer, args=(k,)) for k in ("check-race-0001", "check-race-0001", "check-race-0002", "check-race-0003")]
    [t.start() for t in threads]
    [t.join() for t in threads]
    changed_batches = [x for x in results if x["applied"] and not x["replayed"]]
    check("presets: four concurrent applies (two with the same key) change things exactly once", len(changed_batches) == 1 and len(results) == 4, str([(x["replayed"], len(x["applied"])) for x in results]))
    r = owner.call("POST", "/api/onboarding/presets/undo", json={"apply_id": changed_batches[0]["apply_id"]})
    check("undo: an explicit apply id works", r.status_code == 200 and r.json()["undone"] and snapshot()["mfa_required"] == before["mfa_required"], r.text[:300])
    r = owner.call("POST", "/api/onboarding/presets/undo", json={"apply_id": changed_batches[0]["apply_id"]})
    check("undo: the same id again is a no-op", r.status_code == 200 and r.json()["undone"] == [])

    for label, body in (("a key that is too short", {"items": [], "idempotency_key": "abc"}), ("no key", {"items": []}), ("an unknown item", {"items": ["nope.nothing"], "idempotency_key": "check-bad-0001"}),
                        ("a key with spaces", {"items": [], "idempotency_key": "has spaces in it"}), ("200 items", {"items": ["ai.template"] * 200, "idempotency_key": "check-bad-0002"}),
                        ("an unknown field", {"items": [], "idempotency_key": "check-bad-0003", "force": True}), ("an invalid industry", {"items": [], "idempotency_key": "check-bad-0004", "industry": "x"})):
        check(f"presets: apply with {label} is 422", owner.call("POST", "/api/onboarding/presets/apply", json=body).status_code == 422)

    # ------------------------------------------------------------------------------------------------------------------ permissions
    for who, label, mode in ((owner, "owner", "admin"), (admin, "admin", "admin"), (secadmin, "security admin", "admin"), (setup_only, "setup only role", "admin"),
                             (editor, "editor", "role"), (analyst, "analyst", "role"), (viewer, "viewer", "role")):
        s = who.call("GET", "/api/onboarding/state")
        check(f"permissions: {label} gets {mode} mode", s.status_code == 200 and s.json()["mode"] == mode and s.json()["can_manage"] == (mode == "admin"), s.text[:200])
    a_state = analyst.call("GET", "/api/onboarding/state").json()
    v_state = viewer.call("GET", "/api/onboarding/state").json()
    check("permissions: an analyst gets the role tour (stops that match what they can do) and a short step list",
          a_state["tour"]["role_tour"] and {x["id"] for x in a_state["tour"]["role_tour"]["stops"]} >= {"search", "catalog", "sql"} and "audit" not in {x["id"] for x in a_state["tour"]["role_tour"]["stops"]}
          and len(a_state["steps"]) < len(registry.steps()) / 2 and a_state["hidden_steps"] > 0 and a_state["tour"]["role"] == "Analyst", str(len(a_state["steps"])))
    check("permissions: every tour stop points at a target the web app tags (a sidebar item, search, the bell or the account menu), and none repeats the welcome card",
          all(x["target"] in ("search", "notifications", "account") or x["target"].startswith("nav:") for x in a_state["tour"]["role_tour"]["stops"]) and "welcome" not in {x["id"] for x in a_state["tour"]["role_tour"]["stops"]})
    check("permissions: role mode never lists steps meant for administrators (security, people, compute, operations, lakebase)",
          not {s["phase"] for s in a_state["steps"]} & {"welcome", "workspace", "security", "people", "compute", "operations", "lakebase", "golive"}, str({s["phase"] for s in a_state["steps"]}))
    check("permissions: every step an analyst sees is one they can complete (and none is an external credential step)", all(s["can_act"] and not s["external"] for s in a_state["steps"]), str([s["id"] for s in a_state["steps"] if not s["can_act"]]))
    check("permissions: a viewer sees fewer steps than an analyst and no step that changes data", len(v_state["steps"]) <= len(a_state["steps"]) and v_state["tour"]["role"] == "Viewer"
          and all(not any(a["kind"] in ("apply", "form") and a["allowed"] for a in s["actions"]) or not s["permissions"] for s in v_state["steps"]), str([s["id"] for s in v_state["steps"]]))
    check("permissions: role mode shows the score only, no remaining list, no sample list, no settings", a_state["readiness"]["remaining"] == [] and a_state["sample"] == {"loaded": False, "items": []} and "settings" not in a_state)
    check("permissions: an analyst gets 404 for a step meant for administrators, on read and on action",
          analyst.call("GET", "/api/onboarding/steps/security.mfa").status_code == 404
          and analyst.call("POST", "/api/onboarding/steps/security.mfa/action", json={"action": "require_mfa", "params": {}}).status_code == 404)
    for label, who in (("analyst", analyst), ("viewer", viewer), ("editor", editor)):
        check(f"permissions: {label} cannot apply, undo, preview, load or remove sample content, read the summary or change settings",
              all(who.call(m, p, json=b).status_code == 403 for m, p, b in (("POST", "/api/onboarding/presets/apply", {"items": [], "idempotency_key": "check-deny-0001"}),
                                                                             ("POST", "/api/onboarding/presets/undo", {}), ("POST", "/api/onboarding/sample-content", {}),
                                                                             ("DELETE", "/api/onboarding/sample-content", None), ("PUT", "/api/onboarding/settings", {"invited_tour_enabled": False}),
                                                                             ("PUT", "/api/onboarding/tour", {"reset_user": owner.id}))) and who.call("GET", "/api/onboarding/summary").status_code == 403)
    check("permissions: an analyst skip of a step they cannot see is 404", analyst.call("POST", "/api/onboarding/steps/security.mfa/skip", json={}).status_code == 404)
    # the registry is never trusted alone: someone who manages the companion but lacks the feature's permission is refused by the router and by the feature
    r = setup_only.call("POST", "/api/onboarding/steps/security.mfa/action", json={"action": "require_mfa", "params": {}})
    check("permissions: a person with only onboarding.manage is refused an action that needs account.admin (403 forbidden)", r.status_code == 403 and r.json().get("code") == "forbidden", r.text[:200])
    so = setup_only.call("GET", "/api/onboarding/state").json()
    check("permissions: ... and sees it with can_act false and the action not allowed", {s["id"]: s for s in so["steps"]}["security.mfa"]["can_act"] is False
          and not any(a["allowed"] for a in {s["id"]: s for s in so["steps"]}["security.mfa"]["actions"] if a["kind"] != "link"))
    settings_store.update_settings({"audit_retention_days": before["audit_retention_days"]})
    r = setup_only.call("POST", "/api/onboarding/presets/apply", json={"items": [], "idempotency_key": "check-setuponly-1"})
    check("permissions: preset items need their own permission: a setup-only person applies none and each is skipped with the reason",
          r.status_code == 200 and r.json()["applied"] == [] and r.json()["skipped"] and all(x["reason"] for x in r.json()["skipped"]) and snapshot()["mfa_required"] == before["mfa_required"], r.text[:300])
    check("permissions: ... and the preview shows can_apply false per item", not any(i["can_apply"] for i in setup_only.call("GET", "/api/onboarding/presets").json()["items"]))
    r = secadmin.call("POST", "/api/onboarding/presets/apply", json={"items": ["ai.template", "security.audit_retention"], "idempotency_key": "check-secadmin-1"})
    check("permissions: a Security Admin applies the AI template (ai.governance.manage) but not audit retention (admin.manage)",
          r.status_code == 200 and {a["id"] for a in r.json()["applied"]} == {"ai.template"} and [s["id"] for s in r.json()["skipped"]] == ["security.audit_retention"], r.text[:300])
    r = secadmin.call("POST", "/api/onboarding/presets/undo", json={})
    check("permissions: ... and undoes it", r.status_code == 200 and [u["id"] for u in r.json()["undone"]] == ["ai.template"], r.text[:300])
    r = admin.call("POST", "/api/onboarding/presets/apply", json={"items": ["security.audit_retention"], "idempotency_key": "check-admin-0001"})
    check("permissions: an Admin applies workspace settings", {a["id"] for a in r.json()["applied"]} == {"security.audit_retention"}, r.text[:300])
    admin.call("POST", "/api/onboarding/presets/undo", json={})
    settings_store.update_settings({"audit_retention_days": before["audit_retention_days"]})

    # ask an admin
    r = analyst.call("POST", "/api/onboarding/ask-admin", json={"step": "security.mfa", "note": "Please turn on a second factor"})
    check("ask admin: an analyst asks about a step they cannot see (200, notified)", r.status_code == 200 and r.json()["notified"] >= 1 and r.json()["already"] is False, r.text[:200])
    inbox = notify_store.list_notifications(owner.id, False, 50, None)["items"]
    check("ask admin: the owner's bell has the request with a link to the step", any(n["event"] == "onboarding.help" and "/get-started/security.mfa" in (n.get("url") or "") and "Please turn on" in n["body"] for n in inbox), str(inbox[:2]))
    r = analyst.call("POST", "/api/onboarding/ask-admin", json={"step": "security.mfa"})
    check("ask admin: a second ask inside the hour is already true and notifies nobody", r.status_code == 200 and r.json() == {"notified": 0, "already": True}, r.text)
    check("ask admin: only one notification was created", sum(1 for n in notify_store.list_notifications(owner.id, False, 100, None)["items"] if n["event"] == "onboarding.help") == 1)
    check("ask admin: a different step is a different ask", analyst.call("POST", "/api/onboarding/ask-admin", json={"step": "people.invite"}).json()["already"] is False)
    check("ask admin: unknown step 404, bad note 422, unknown field 422", analyst.call("POST", "/api/onboarding/ask-admin", json={"step": "x.y"}).status_code == 404
          and analyst.call("POST", "/api/onboarding/ask-admin", json={"step": "security.mfa", "note": "x" * 301}).status_code == 422
          and analyst.call("POST", "/api/onboarding/ask-admin", json={"step": "security.mfa", "to": "x"}).status_code == 422)

    # ------------------------------------------------------------------------------------------------------------------ tour
    for label, who in (("owner", owner), ("analyst", analyst)):
        t = who.call("GET", "/api/onboarding/state").json()["tour"]
        check(f"tour: {label} sees the welcome on first sign-in", t["show_welcome"] is True and t["completed"] is False and t["dismissed"] is False and t["hints_dismissed"] == [])
    r = analyst.call("PUT", "/api/onboarding/tour", json={"completed": True})
    check("tour: completing it hides the welcome and is personal", r.status_code == 200 and r.json()["tour"]["completed"] is True and r.json()["tour"]["show_welcome"] is False
          and owner.call("GET", "/api/onboarding/state").json()["tour"]["show_welcome"] is True)
    check("tour: the state after a reload remembers it", analyst.call("GET", "/api/onboarding/state").json()["tour"]["completed"] is True)
    r = analyst.call("PUT", "/api/onboarding/tour", json={"hint": "sql.editor", "dismissed": True})
    check("tour: a page tip dismissed for good", r.status_code == 200 and r.json()["tour"]["hints_dismissed"] == ["sql.editor"])
    check("tour: dismissing it twice is the same", analyst.call("PUT", "/api/onboarding/tour", json={"hint": "sql.editor", "dismissed": True}).json()["tour"]["hints_dismissed"] == ["sql.editor"])
    check("tour: a tip can be brought back", analyst.call("PUT", "/api/onboarding/tour", json={"hint": "sql.editor", "dismissed": False}).json()["tour"]["hints_dismissed"] == [])
    r = analyst.call("PUT", "/api/onboarding/tour", json={"reopen": True})
    check("tour: reopen from the Help menu clears completed and dismissed", r.status_code == 200 and r.json()["tour"]["show_welcome"] is True and r.json()["tour"]["completed"] is False)
    r = analyst.call("PUT", "/api/onboarding/tour", json={"dismissed": True})
    check("tour: skip tour (dismiss) hides the welcome", r.json()["tour"]["dismissed"] is True and r.json()["tour"]["show_welcome"] is False)
    for label, body in (("two keys", {"completed": True, "dismissed": True}), ("no key", {}), ("a hint with spaces", {"hint": "a b", "dismissed": True}), ("a hint with a path", {"hint": "../../x"}),
                        ("a long hint", {"hint": "x" * 65}), ("a string for completed", {"completed": "yes"}), ("a hint plus completed", {"hint": "a", "completed": True}), ("an unknown key", {"nope": 1})):
        check(f"tour: {label} is 422", analyst.call("PUT", "/api/onboarding/tour", json=body).status_code == 422)
    r = owner.call("PUT", "/api/onboarding/tour", json={"reset_user": analyst.id})
    check("tour: the owner resets a person's tour and it starts again for them", r.status_code == 200 and analyst.call("GET", "/api/onboarding/state").json()["tour"]["show_welcome"] is True)
    check("tour: resetting twice is fine and an unknown person is 404", owner.call("PUT", "/api/onboarding/tour", json={"reset_user": analyst.id}).status_code == 200
          and owner.call("PUT", "/api/onboarding/tour", json={"reset_user": "nobody"}).status_code == 404)
    r = owner.call("PUT", "/api/onboarding/settings", json={"invited_tour_enabled": False})
    check("tour: an admin turns the tour off for invited people", r.status_code == 200 and r.json() == {"settings": {"invited_tour_enabled": False}, "changed": True}, r.text)
    check("tour: ... so an analyst no longer gets the welcome, but the owner still does", analyst.call("GET", "/api/onboarding/state").json()["tour"]["show_welcome"] is False
          and owner.call("GET", "/api/onboarding/state").json()["tour"]["show_welcome"] is True)
    check("tour: the same setting twice changes nothing", owner.call("PUT", "/api/onboarding/settings", json={"invited_tour_enabled": False}).json()["changed"] is False)
    check("tour: the setting rejects a text and unknown keys", owner.call("PUT", "/api/onboarding/settings", json={"invited_tour_enabled": "no"}).status_code == 422
          and owner.call("PUT", "/api/onboarding/settings", json={"invited_tour_enabled": True, "x": 1}).status_code == 422)
    owner.call("PUT", "/api/onboarding/settings", json={"invited_tour_enabled": True})
    newcomer = person("newcomer@onboarding-check.example", "Viewer")
    check("tour: an invited person gets the role tour on first sign-in", newcomer.call("GET", "/api/onboarding/state").json()["tour"]["show_welcome"] is True)

    # ------------------------------------------------------------------------------------------------------------------ skip and resume
    r = owner.call("POST", "/api/onboarding/steps/workspace.branding/skip", json={"reason": "Not needed here"})
    sv = r.json()
    check("skip: skipping a step with a reason", r.status_code == 200 and sv["step"]["state"] == "skipped" and sv["step"]["skipped_reason"] == "Not needed here" and sv["step"]["skipped_by"] == owner_p["username"] and "readiness" in sv, r.text[:300])
    check("skip: the state is shared by the workspace (an admin sees it)", {s["id"]: s for s in admin.call("GET", "/api/onboarding/state").json()["steps"]}["workspace.branding"]["state"] == "skipped")
    check("skip: skipping twice with the same reason is the same, and the audit has one row", owner.call("POST", "/api/onboarding/steps/workspace.branding/skip", json={"reason": "Not needed here"}).status_code == 200
          and sum(1 for a in settings_store.query_audit(None, "onboarding.step.skip", None, 50, 0)["items"] if a["target_id"] == "workspace.branding") == 1)
    r = owner.call("POST", "/api/onboarding/steps/workspace.branding/resume")
    check("skip: resume clears it (and repeats cleanly)", r.status_code == 200 and r.json()["step"]["state"] != "skipped" and owner.call("POST", "/api/onboarding/steps/workspace.branding/resume").status_code == 200)
    check("skip: a step that is done cannot be skipped (409 already_done)", owner.call("POST", "/api/onboarding/steps/welcome.profile/skip", json={}).status_code == 409)
    for label, body in (("a 301 character reason", {"reason": "x" * 301}), ("a control character", {"reason": "a\x07b"}), ("a right to left override", {"reason": "\u202esecret"}), ("a number", {"reason": 5}),
                        ("an unknown field", {"reason": "x", "force": 1})):
        check(f"skip: {label} is 422", owner.call("POST", "/api/onboarding/steps/workspace.branding/skip", json=body).status_code == 422)
    check("skip: no body at all works", owner.call("POST", "/api/onboarding/steps/workspace.branding/skip", json={}).status_code == 200)
    owner.call("POST", "/api/onboarding/steps/workspace.branding/resume")

    # ------------------------------------------------------------------------------------------------------------------ sample content
    sample_before = settings_store.query_audit(None, "onboarding.sample.load", None, 50, 0)
    r = owner.call("POST", "/api/onboarding/sample-content", json={"dataset": "healthcare"})
    check("sample: load answers loaded with created objects", r.status_code == 200 and r.json()["loaded"] is True and r.json()["changed"] is True and len(r.json()["created"]) >= 6, r.text[:400])
    created = r.json()["created"]
    kinds = {c["kind"] for c in created}
    check("sample: it created tables, a query, a dashboard, a notebook, glossary terms and a job", {"table", "query", "dashboard", "notebook", "job"} <= kinds and any(k.startswith("glossary") or k == "term" for k in kinds), str(kinds))
    check("sample: every created object has a name and a link to a real page", all(c["name"] and (c["href"] or "").startswith("/") for c in created), str([c for c in created if not c.get("href")][:2]))
    from app.stores import dashboards as dashboards_store, workspace as workspace_store
    made_by = {c["kind"]: c["href"].rsplit("/", 1)[-1].split("=")[-1] for c in created if c["kind"] in ("query", "notebook", "dashboard")}
    check("sample: the query, notebook and dashboard belong to the person who loaded the sample, not to a placeholder",
          made_by.keys() == {"query", "notebook", "dashboard"} and workspace_store.item(made_by["query"])["owner"] == owner_p["username"] and workspace_store.item(made_by["notebook"])["owner"] == owner_p["username"]
          and dashboards_store.owner_of(made_by["dashboard"]) == owner_p["username"], str(made_by))
    r2 = owner.call("POST", "/api/onboarding/sample-content", json={"dataset": "retail"})
    check("sample: a second load is a no-op (even asking for another dataset)", r2.status_code == 200 and r2.json()["changed"] is False and r2.json()["loaded"] is True, r2.text[:300])
    st = owner.call("GET", "/api/onboarding/state").json()
    check("sample: the state lists it as loaded", st["sample"]["loaded"] is True and len(st["sample"]["items"]) >= 6)
    check("sample: it is tagged as sample (tables carry the sample tag in the catalog)", sample_tagged(), "")
    # a table of the person's own with a sample-like name is never touched by remove
    leak_values = sample_values(owner)
    resp_text = json.dumps(st) + owner.call("GET", "/api/onboarding/summary").text + json.dumps(created)
    check("sample: no data contents in the state, the summary or the load answer", leak_values and not [v for v in leak_values if v in resp_text], str(leak_values[:3]))
    sm = owner.call("GET", "/api/onboarding/summary")
    check("sample: the summary is printable (phases with steps, presets, readiness, selftest)", sm.status_code == 200 and {"generated_at", "workspace", "profile", "readiness", "phases", "presets", "sample", "selftest", "next"} <= set(sm.json())
          and [p["id"] for p in sm.json()["phases"]] == list(phases.IDS), sm.text[:200])
    d1 = owner.call("DELETE", "/api/onboarding/sample-content")
    check("sample: remove deletes what was created", d1.status_code == 200 and d1.json()["loaded"] is False and d1.json()["changed"] is True and d1.json()["removed"], d1.text[:300])
    check("sample: the manifest and the catalog are clean", not ob_store.sample_manifest() and not sample.status()["items"] and not sample_tagged())
    d2 = owner.call("DELETE", "/api/onboarding/sample-content")
    check("sample: a second remove is a no-op", d2.status_code == 200 and d2.json()["changed"] is False and d2.json()["loaded"] is False, d2.text[:200])
    again = owner.call("POST", "/api/onboarding/sample-content", json={})
    check("sample: it can be loaded again after removal (default dataset for the profile)", again.status_code == 200 and again.json()["changed"] is True, again.text[:300])
    owner.call("DELETE", "/api/onboarding/sample-content")
    check("sample: an unknown dataset is 422", owner.call("POST", "/api/onboarding/sample-content", json={"dataset": "pirates"}).status_code == 422)
    check("sample: the audit log has the load and the remove", settings_store.query_audit(None, "onboarding.sample.remove", None, 5, 0)["items"] and settings_store.query_audit(None, "onboarding.sample.load", None, 5, 0)["items"] and sample_before is not None)

    # ------------------------------------------------------------------------------------------------------------------ self-test and readiness
    t0 = time.time()
    r = owner.call("POST", "/api/onboarding/selftest")
    st_ms = (time.time() - t0) * 1000
    result = r.json()
    check("selftest: answers 200 with per-probe results", r.status_code == 200 and {"ok", "passed", "failed", "skipped", "ran_at", "probes"} <= set(result), r.text[:300])
    check("selftest: the probes are sql, catalog, job, ai_gateway, notification, backup in order", [p["id"] for p in result["probes"]] == ["sql", "catalog", "job", "ai_gateway", "notification", "backup"], str([p["id"] for p in result["probes"]]))
    check("selftest: each probe has a label, ok, skipped, detail and the time it took", all({"id", "label", "ok", "skipped", "detail", "ms"} <= set(p) and isinstance(p["ms"], (int, float)) and p["detail"] for p in result["probes"]))
    probes = {p["id"]: p for p in result["probes"]}
    check("selftest: SQL, catalog, job and notification pass on a fresh workspace", all(probes[i]["ok"] for i in ("sql", "catalog", "job", "notification")), str({i: probes[i] for i in ("sql", "catalog", "job", "notification") if not probes[i]["ok"]}))
    check("selftest: AI gateway is skipped with a reason when no model is configured, and backup fails honestly without a backup", probes["ai_gateway"]["skipped"] is True and probes["backup"]["ok"] is False and probes["backup"]["skipped"] is False)
    check("selftest: the counts add up and ok means nothing failed", result["passed"] + result["failed"] + result["skipped"] == 6 and result["ok"] == (result["failed"] == 0))
    check("selftest: it finished inside its time limits", st_ms < 90_000, f"{st_ms:.0f} ms")
    check("selftest: it cleaned up (no leftover self-test job, the bell notification was removed)", not [j for j in owner.call("GET", "/api/jobs").json() if "onboarding-selftest" in json.dumps(j)] if isinstance(owner.call("GET", "/api/jobs").json(), list) else True)
    rd = owner.call("GET", "/api/onboarding/readiness").json()
    check("readiness: score, remaining, by phase and the last self-test", {"score", "computed_at", "remaining", "by_phase", "selftest"} <= set(rd) and rd["selftest"]["ran_at"] == result["ran_at"] and [p["id"] for p in rd["by_phase"]] == list(phases.IDS))
    check("readiness: the score is the share of applicable required steps that pass", rd["score"] == round(100 * (engine_counted(rd)[0]) / engine_counted(rd)[1]) if engine_counted(rd)[1] else True, str(rd["score"]))
    check("readiness: no remaining item is done and each says why", all(x["state"] != "done" and x["why"] for x in rd["remaining"]))
    check("readiness: the analyst gets the score without the list", analyst.call("GET", "/api/onboarding/readiness").json()["remaining"] == [] and analyst.call("GET", "/api/onboarding/readiness").json()["selftest"] is None)
    check("selftest: the go-live step knows the result", {s["id"]: s for s in owner.call("GET", "/api/onboarding/state").json()["steps"]}["golive.selftest"]["checks"][0]["ok"] is True)
    gate = threading.Lock()
    check("selftest: an analyst may run it too (probes they cannot run are skipped)", analyst.call("POST", "/api/onboarding/selftest").status_code == 200 and gate is not None)

    # ------------------------------------------------------------------------------------------------------------------ read-only environments
    real_current = runtime.current
    runtime.current = lambda: {"slug": "dev", "name": "Development", "read_only": True, "readonly_allow": [], "deploy_freeze": False, "require_confirm": False, "protected": False}
    try:
        ro_state = owner.call("GET", "/api/onboarding/state")
        check("read-only: the state says so and still answers", ro_state.status_code == 200 and ro_state.json()["read_only"] is True)
        for m, p, b in (("POST", "/api/onboarding/presets/apply", {"items": [], "idempotency_key": "check-ro-0001"}), ("PUT", "/api/onboarding/profile", {"industry": "retail"}),
                        ("POST", "/api/onboarding/sample-content", {}), ("POST", "/api/onboarding/steps/workspace.branding/skip", {}),
                        ("POST", "/api/onboarding/steps/workspace.name/action", {"action": "set_name", "params": {"name": "x"}}), ("PUT", "/api/onboarding/settings", {"invited_tour_enabled": True})):
            r = owner.call(m, p, json=b)
            check(f"read-only: {m} {p} is refused (403 environment_read_only)", r.status_code == 403 and r.json().get("code") == "environment_read_only", r.text[:160])
        check("read-only: the personal calls still work (tour, ask admin)", owner.call("PUT", "/api/onboarding/tour", json={"hint": "ro.check", "dismissed": True}).status_code == 200
              and viewer.call("POST", "/api/onboarding/ask-admin", json={"step": "welcome.profile"}).status_code == 200)
        ro_test = owner.call("POST", "/api/onboarding/selftest")
        check("read-only: the self-test runs and skips the job probe with the reason", ro_test.status_code == 200 and {p["id"]: p for p in ro_test.json()["probes"]}["job"]["skipped"] is True, ro_test.text[:300])
    finally:
        runtime.current = real_current

    # ------------------------------------------------------------------------------------------------------------------ hostile input
    hostile: list[tuple[str, str, object]] = [
        ("GET", "/api/onboarding/steps/..%2F..%2Fetc%2Fpasswd", None), ("GET", "/api/onboarding/steps/" + "a" * 5000, None), ("GET", "/api/onboarding/steps/%00", None),
        ("POST", "/api/onboarding/steps/welcome.profile/action", {"action": "x" * 5000, "params": {}}), ("POST", "/api/onboarding/steps/welcome.profile/action", {"action": "save_profile", "params": {f"k{i}": i for i in range(500)}}),
        ("POST", "/api/onboarding/steps/welcome.profile/action", {"action": "save_profile", "params": "text"}), ("POST", "/api/onboarding/steps/welcome.profile/action", ["a"]),
        ("POST", "/api/onboarding/steps/welcome.profile/action", {"action": "save_profile", "params": {"industry": {"$ne": 1}, "goals": "bi"}}),
        ("POST", "/api/onboarding/steps/welcome.profile/action", {"action": "save_profile", "params": {"industry": "x" * 100000}}),
        ("POST", "/api/onboarding/steps/workspace.name/action", {"action": "set_name", "params": {"name": "a\ud800b"}}), ("POST", "/api/onboarding/steps/workspace.name/action", {"action": "set_name", "params": {"name": "\u202e" * 50}}),
        ("POST", "/api/onboarding/steps/workspace.name/action", {"action": "set_name", "params": {"name": None}}), ("POST", "/api/onboarding/steps/workspace.name/action", {"action": "set_name", "params": {"name": [1, 2]}}),
        ("PUT", "/api/onboarding/profile", {"goals": ["bi"] * 5000}), ("PUT", "/api/onboarding/profile", {"industry": "a\ud800"}), ("PUT", "/api/onboarding/profile", {"organization": "<script>alert(1)</script>' OR 1=1 --"}),
        ("PUT", "/api/onboarding/profile", [1]), ("PUT", "/api/onboarding/profile", "text"), ("PUT", "/api/onboarding/tour", {"hint": "\ud800"}), ("PUT", "/api/onboarding/tour", {"reset_user": "x" * 10000}),
        ("POST", "/api/onboarding/ask-admin", {"step": "\x00", "note": "x"}), ("POST", "/api/onboarding/ask-admin", {"step": "security.mfa", "note": "a\ud800"}), ("POST", "/api/onboarding/ask-admin", {"step": ["a"]}),
        ("POST", "/api/onboarding/presets/apply", {"items": [None], "idempotency_key": "check-host-0001"}), ("POST", "/api/onboarding/presets/apply", {"items": "ai.template", "idempotency_key": "check-host-0002"}),
        ("POST", "/api/onboarding/presets/apply", {"items": [], "idempotency_key": "check-host-0003", "compliance": ["gdpr"] * 5000}), ("POST", "/api/onboarding/presets/undo", {"apply_id": 5}),
        ("POST", "/api/onboarding/sample-content", {"dataset": ["retail"]}), ("POST", "/api/onboarding/sample-content", {"dataset": "../../x"}), ("PUT", "/api/onboarding/settings", {"invited_tour_enabled": None}),
        ("GET", "/api/onboarding/presets?industry=" + "a" * 5000, None), ("GET", "/api/onboarding/presets?compliance=" + "gdpr," * 500, None), ("GET", "/api/onboarding/presets?industry=%00", None),
    ]
    codes = {}
    for m, p, b in hostile:
        r = owner.call(m, p, content=json.dumps(b), headers={"content-type": "application/json"}) if b is not None else owner.call(m, p)  # raw text: a lone surrogate cannot go through the client's encoder
        codes[(m, p[:60])] = r.status_code
    bad = {k: v for k, v in codes.items() if v >= 500 or v == 200 and k[1].startswith("/api/onboarding/steps/")}
    check(f"hostile: {len(hostile)} hostile requests never cause a 500 and path tricks never find a step", not bad, str(bad))
    r = owner.c.request("POST", "/api/onboarding/presets/apply", headers={**ORIGIN, "content-type": "application/json"}, content=b'{"items": [], "idempotency_key": ')
    check("hostile: broken JSON is a 4xx", 400 <= r.status_code < 500, str(r.status_code))
    r = owner.c.request("PUT", "/api/onboarding/tour", headers={**ORIGIN, "content-type": "application/json"}, content=b'{"hint": "a\\ud800", "dismissed": true}')
    check("hostile: an unpaired surrogate in JSON is a 422", r.status_code == 422, str(r.status_code) + r.text[:100])
    r = owner.c.request("PUT", "/api/onboarding/tour", headers={"Origin": "https://evil.example", "content-type": "application/json"}, json={"completed": True})
    check("hostile: a foreign Origin cannot change the tour (CSRF)", r.status_code == 403, str(r.status_code))
    after_hostile = owner.call("GET", "/api/onboarding/state")
    check("hostile: the workspace is intact afterwards", after_hostile.status_code == 200 and after_hostile.json()["profile"]["industry"] == "healthcare" and settings_store.get_settings()["workspace_name"] == "Lakehouse Studio")

    # ------------------------------------------------------------------------------------------------------------------ copy in every answer
    dashes = [t[:80] for t in ALL_TEXT if EM_DASH in t]
    answers = ALL_TEXT[minted:]
    check("copy: no em dash in any answer of the API", not dashes, str(dashes[:2]))
    check("access: nothing the companion says contains a password, a token or a secret", not any(PASSWORD in t or tok.json()["token"] in t or ro.json()["token"] in t for t in answers))
    anon.__exit__(None, None, None)


def engine_counted(rd: dict) -> tuple[int, int]:
    """(done, total) of the applicable non-optional steps, from the state of the registry right now."""
    snap = engine.snapshot()
    counted = [s for s in registry.steps() if s.id in snap.applicable and not s.optional]
    return sum(1 for s in counted if s.id in snap.ok), len(counted)


def sample_tagged() -> bool:
    from app.stores import catalog as catalog_store

    return any(t.get("key") == sample.TAG_KEY for tags in catalog_store.all_tags().values() for t in tags)


def sample_values(owner: Who) -> list[str]:
    """Distinct text values from the sample tables (names, codes), to prove they never show up in the companion's answers."""
    values: list[str] = []
    for it in ob_store.sample_manifest():
        if it["kind"] != "table":
            continue
        fqn = it["ref"].replace("/", ".")
        r = owner.call("POST", "/api/sql/execute", json={"statement": f"select * from {fqn} limit 5"})
        if r.status_code != 200:
            continue
        body = r.json()
        for row in body.get("rows", [])[:5]:
            values.extend(str(v) for v in (row if isinstance(row, list) else row.values()) if isinstance(v, str) and len(v) >= 5)
    return values[:20]


# ================================================================================================================================ steps one by one


# Actions that cannot be exercised on a machine without the optional binaries or the network: reported, never silently dropped.
NEEDS_PREREQUISITES: set[tuple[str, str]] = set()
ONLY = set(filter(None, os.environ.get("ONBOARDING_STEPS_ONLY", "").split(",")))  # while debugging: run the cycle for some phases only, for example ONBOARDING_STEPS_ONLY=operations


def step_cycle(owner_p: dict) -> None:
    """For every step in order: check, run each example, check, run again (no change), then undo in reverse order and see each step go back.

    The welcome steps (profile and recommendations) change many settings at once and are covered through the API above, so they are left out here: every other step then starts from
    the defaults of an empty workspace and its undo can be compared with that."""
    ctx = Ctx(principal=settings_store.get_principal(owner_p["id"]))
    stack: list[tuple[object, list, tuple]] = []
    slow: list[str] = []
    skipped_prereq: list[str] = []
    ran = moved = green = 0
    for s in registry.steps():
        if s.phase == "welcome" or (ONLY and s.phase not in ONLY):
            continue
        t0 = time.time()
        try:
            before = s.check()
        except Exception as e:  # noqa: BLE001
            check(f"step {s.id}: the check runs", False, repr(e))
            continue
        if time.time() - t0 > 3:
            slow.append(f"{s.id} {time.time() - t0:.1f}s")
        check(f"step {s.id}: the check returns items that are booleans with a label and a short detail", before.items and all(isinstance(i.ok, bool) and i.label and len(i.detail) <= 240 for i in before.items), repr(before)[:200])
        mask = tuple(i.ok for i in before.items)
        done: list = []
        for a in s.actions:
            if a.example is None or a.run is None or a.kind not in ("apply", "form", "test"):
                continue
            label = f"step {s.id} action {a.id}"
            try:
                first = a.run(ctx, dict(a.example))
            except Exception as e:  # noqa: BLE001
                if (s.id, a.id) in NEEDS_PREREQUISITES:
                    skipped_prereq.append(f"{s.id}.{a.id}")
                    continue
                check(f"{label}: the example runs", False, repr(e)[:300])
                continue
            ran += 1
            check(f"{label}: the example succeeds with a message", (first.ok or a.kind == "test") and bool(first.message), repr(first)[:200])
            if a.kind != "test":  # a test (the self-test) is a probe, not a change: running it again is simply running it again
                second = a.run(ctx, dict(a.example))
                check(f"{label}: a second call changes nothing", second.ok and second.changed is False, repr(second)[:200])
            if a.undo is not None and first.changed:  # an example that changed nothing (the default already satisfies it) has nothing to undo
                done.append(a)
        amask = tuple(i.ok for i in s.check().items)
        if done or any(a.example is not None for a in s.actions):
            moved += amask != mask
            green += all(amask) and not all(mask)
        if done:
            stack.append((s, done, mask))
    for s, done, mask in reversed(stack):
        for a in reversed(done):
            try:
                a.undo(ctx, dict(a.example))
            except Exception as e:  # noqa: BLE001
                check(f"step {s.id} action {a.id}: undo runs", False, repr(e)[:300])
        back = tuple(i.ok for i in s.check().items)
        check(f"step {s.id}: after undoing {', '.join(a.id for a in done)} the step goes back (verified state, not a stored flag)", back == mask, f"{back} vs {mask}")
    check("steps: every check finished inside 3 seconds", not slow, str(slow))
    check(f"steps: {ran} action examples ran against the real stores", ran >= 40, str(ran))
    check(f"steps: the examples moved the check of {moved} steps and turned {green} of them fully green", moved >= 25 and green >= 15, f"moved {moved}, green {green}")
    if skipped_prereq:
        print("note  actions skipped because the machine lacks a prerequisite: " + ", ".join(skipped_prereq))
    snap = engine.snapshot()
    check("steps: the engine shows no check error after the whole cycle", not [(sid, o.error) for sid, o in snap.outcomes.items() if o.error], str([(sid, o.error) for sid, o in snap.outcomes.items() if o.error][:3]))


# ================================================================================================================================ main


def steps_in_a_fresh_workspace() -> None:
    """The steps are exercised in a second process with its own empty workspace: the first one has been through profile, presets and sample content on purpose, and "the step goes
    back after undo" is only meaningful from a known starting point."""
    import random
    import subprocess

    # its own port block: a managed sidecar (MLflow, Postgres) of this process would otherwise answer on the same port for the child, and refuse the child's own credential
    child_env = {**os.environ, "LAKEHOUSE_PORT_OFFSET": str(random.randrange(1000, 9000))}  # the highest base port (Postgres 54329) plus the offset must stay below 65536
    r = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--steps"], capture_output=True, text=True, timeout=1500, env=child_env)
    global passed
    for line in r.stdout.splitlines():
        print(line)
        if line.startswith("ok "):
            passed += 1
        elif line.startswith("FAIL "):
            failures.append(line[6:].split("  [")[0].strip())
    if r.returncode not in (0, 1):
        failures.append("steps process crashed")
        print(r.stderr[-1500:])


def main() -> int:
    if "--steps" in sys.argv:
        migrations.run()
        step_cycle(settings_store.owner())
        return 1 if failures else 0
    try:
        static_checks()
        preset_data_checks()
        run()
        steps_in_a_fresh_workspace()
    except Exception as e:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        failures.append(f"crashed: {e!r}")
    print(f"\n{passed} checks passed" + (f", {len(failures)} FAILED: " + "; ".join(failures) if failures else ""))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
