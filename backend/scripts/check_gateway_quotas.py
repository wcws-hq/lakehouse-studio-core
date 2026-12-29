#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for quotas and consumer access on the AI Gateway. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_gateway_quotas.py

Runs the LiteLLM proxy hooks (app/ai/litellm_hooks.py) in-process, the way check_ai_governance.py does, with a stand-in for the proxy's request and
LiteLLM's own auth and logging types, against a throwaway LAKEHOUSE_HOME. No model is called. It proves:

  quotas       a virtual-key call is refused while the workspace's daily AI token limit is used up and is recorded (tokens in the quota ledger, cost and the
               person in the request log) otherwise; a refusal is logged once; a master-key call (the app's own, already counted by ai/gateway.py) is neither
               refused nor counted a second time
  per person   a key call counts for the key's user, never for whoever the request metadata names; the app's calls count for the person the app names; a per-user
               token limit and a per-user spend limit refuse one person and not another; rows without a person count toward the workspace only; the spend_logs
               migration adds the column without touching old rows
  direct       the workspace setting `gateway.direct_access_enabled` refuses every virtual key (and nothing else) at the proxy and refuses key creation and
  access       rotation, with the settings route as the only way to change it
  consumers    the gateway overview tells the page whether direct access is on and whether the caller manages each endpoint (CAN_MANAGE or administrator)
"""
import asyncio
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

HOME = tempfile.mkdtemp(prefix="lh-gateway-quotas-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LITELLM_MASTER_KEY"] = "master-for-check"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402
from litellm.proxy._types import ProxyException, UserAPIKeyAuth  # noqa: E402

from app.ai import litellm_hooks as hooks  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import quotas  # noqa: E402
from app.stores import ai as ai_store, settings as settings_store  # noqa: E402

DIRECT = "gateway.direct_access_enabled"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail[:300]}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    token = settings_store.create_token(p["id"], creator=p, comment="gateway quotas check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
    return p, {"Authorization": f"Bearer {token}"}


def refused(coro) -> ProxyException | None:
    try:
        asyncio.run(coro)
    except ProxyException as e:
        return e
    return None


def pre_call(logger: hooks.SpendLogger, uid: str, model: str = "chk-ep", metadata: dict | None = None):
    """One pre-call hook for the user id the proxy's auth handed over; raises ProxyException when the hook refuses."""
    data = {"model": model, "messages": [{"role": "user", "content": "hi"}], "metadata": {"source": "chk", **(metadata or {})}}
    return asyncio.run(logger.async_pre_call_hook(UserAPIKeyAuth(user_id=uid), None, data, "atext_completion"))  # not a guarded call: governance has its own check


def finished(logger: hooks.SpendLogger, uid: str, tokens: int, cost: float, *, requester: dict | None = None, status: str = "success", error: str | None = None) -> None:
    """What LiteLLM hands the logger after a call: the standard logging object with usage, cost and the request metadata."""
    now = datetime.now(timezone.utc)
    slo = {"id": f"req-{os.urandom(3).hex()}", "model_group": "chk-ep", "custom_llm_provider": "openai", "prompt_tokens": tokens // 2, "completion_tokens": tokens - tokens // 2,
           "total_tokens": tokens, "response_cost": cost,
           "metadata": {"user_api_key_alias": "master" if uid == "master" else "chk-key", "user_api_key_user_id": uid, "requester_metadata": {"source": "chk", **(requester or {})}}}
    logger._record({"standard_logging_object": slo, "model": "chk-ep"}, status, error, now, now + timedelta(milliseconds=5))


def spend_rows() -> list[dict]:
    return ai_store.query_spend(limit=500)["items"]


def set_limits(workspace: dict | None = None, user_default: dict | None = None) -> None:
    quotas.set_defaults(workspace or {}, user_default or {}, "check")


def section_direct_access(alice: dict, key: str, key_id: str) -> None:
    print("\n== direct access switch (proxy)")
    request = SimpleNamespace(url=SimpleNamespace(path="/v1/chat/completions"))
    models = SimpleNamespace(url=SimpleNamespace(path="/v1/models"))

    ok = asyncio.run(hooks.user_api_key_auth(request, key))
    check("on by default: a valid key is accepted", ok.user_id == "vk:" + key_id, str(ok))
    settings_store.update_settings({DIRECT: False})
    for label, req in (("chat", request), ("model list", models)):
        e = refused(hooks.user_api_key_auth(req, key))
        check(f"off: the key is refused on {label} with 403 direct_access_disabled and a message that names the switch",
              e is not None and str(e.code) == "403" and e.type == "direct_access_disabled" and "Direct model access is turned off" in e.message and "administrator" in e.message,
              str(e and (e.code, e.type, e.message)))
    master = asyncio.run(hooks.user_api_key_auth(request, "master-for-check"))
    check("off: the app's own calls (master key) are unaffected", master.user_id == "master")
    bad = refused(hooks.user_api_key_auth(request, "lks_not_a_key"))
    check("off: a wrong key is still the plain 401 (the switch tells nothing to someone without a key)", bad is not None and str(bad.code) == "401")
    settings_store.update_settings({DIRECT: True})
    check("on again: the same key works", asyncio.run(hooks.user_api_key_auth(request, key)).user_id == "vk:" + key_id)


def section_quotas(logger: hooks.SpendLogger, alice: dict, bob: dict, alice_key: str, bob_key: str) -> None:
    print("\n== quotas on key traffic")
    set_limits(workspace={"ai_tokens_per_day": 1000})
    check("under the workspace token limit the key call passes the hook", pre_call(logger, "vk:" + alice_key)["model"] == "chk-ep")
    finished(logger, "vk:" + alice_key, tokens=1100, cost=0.25)
    check("the key call's tokens are in the quota ledger for the workspace and for the key's user",
          quotas.usage_of("ai_tokens_per_day", quotas.WORKSPACE, "") == 1100 and quotas.usage_of("ai_tokens_per_day", quotas.USER, alice["id"]) == 1100)
    row = next(r for r in spend_rows() if r["key_id"] == alice_key)
    check("the request log row names the key's user and carries the cost", row["principal_id"] == alice["id"] and row["cost"] == 0.25 and row["total_tokens"] == 1100, str(row))

    e = refused_pre(logger, "vk:" + alice_key)
    check("the workspace token limit is used up: the key call is refused with 429 quota_exceeded and the plain quota message",
          e is not None and str(e.code) == "429" and e.type == "quota_exceeded" and e.message.startswith("Quota exceeded: The workspace limit of 1,000 AI tokens per day is reached")
          and "resets at 00:00 UTC" in e.message, str(e and (e.code, e.type, e.message)))
    try:
        quotas.check_ai((alice["id"], alice["username"]))
        app_text = ""
    except quotas.QuotaExceeded as qe:  # what ai/gateway.py::_quota_check turns into the app's own refusal
        app_text = str(qe)
    check("the refusal is the same one the app's own calls get (same QuotaExceeded text)", bool(app_text) and e is not None and e.message.split(" It resets")[0] == "Quota exceeded: " + app_text.split(" It resets")[0], app_text)
    refusals = [r for r in spend_rows() if (r["error"] or "").startswith("Quota exceeded")]
    check("the refusal is logged once, as a failure of that key with no tokens", len(refusals) == 1 and refusals[0]["key_id"] == alice_key and refusals[0]["total_tokens"] == 0, str(refusals))
    finished(logger, "vk:" + alice_key, tokens=0, cost=0.0, status="failure", error=refusals[0]["error"])  # LiteLLM reports a pre-call refusal as a failed call too
    check("... and the failed-call report of the refusal does not log it a second time",
          len([r for r in spend_rows() if (r["error"] or "").startswith("Quota exceeded")]) == 1)
    check("a refused call adds nothing to the token ledger", quotas.usage_of("ai_tokens_per_day", quotas.WORKSPACE, "") == 1100)
    check("the other person's key is refused by the same workspace limit", refused_pre(logger, "vk:" + bob_key) is not None)

    print("\n== the app's own calls (master key) are not double counted")
    check("the hook lets a master-key call through even though the limit is used up (ai/gateway.py already refuses its own calls)",
          pre_call(logger, "master")["model"] == "chk-ep")
    finished(logger, "master", tokens=50, cost=0.10, requester={"principal_id": bob["id"]})
    check("the master-key call's tokens are not added to the ledger by the hook (the app records them)", quotas.usage_of("ai_tokens_per_day", quotas.WORKSPACE, "") == 1100)
    mrow = next(r for r in spend_rows() if r["key_id"] is None and r["total_tokens"] == 50)
    check("... but its log row names the person the app put in the metadata", mrow["principal_id"] == bob["id"] and mrow["key_name"] == "master", str(mrow))
    quotas.record_ai_usage({"total_tokens": 50}, bob["id"])  # what ai/gateway.py does after the call
    check("with the app's own record the workspace total is each token once", quotas.usage_of("ai_tokens_per_day", quotas.WORKSPACE, "") == 1150)

    print("\n== per person")
    finished(logger, "vk:" + alice_key, tokens=10, cost=0.0, requester={"principal_id": bob["id"]})
    row = next(r for r in reversed(spend_rows()) if r["key_id"] == alice_key and r["total_tokens"] == 10)
    check("a key call counts for the key's user; the request metadata of a key call is never believed", row["principal_id"] == alice["id"], str(row))
    finished(logger, "vk:" + "no-such-key", tokens=7, cost=0.0)
    row = next(r for r in spend_rows() if r["total_tokens"] == 7)
    check("a key that no longer exists logs the call with no person and the row is kept", row["principal_id"] is None)
    ai_store.add_spend(request_id="old", model="chk-ep", provider=None, key_id=None, key_name="master", source="api", status="success", prompt_tokens=1, completion_tokens=1,
                       total_tokens=2, cost=5.0, latency_ms=1, error=None)
    check("a row without a person (an older one) is in nobody's spend", ai_store.principal_spend(alice["id"], quotas.today()) == 0.25 and ai_store.principal_spend(bob["id"], quotas.today()) == 0.10)

    set_limits(user_default={"ai_tokens_per_day": 1000})
    ea = refused_pre(logger, "vk:" + alice_key)
    check("per-user token limit: the person over it is refused with their own limit named", ea is not None and ea.message.startswith("Quota exceeded: Your limit of 1,000 AI tokens per day"), str(ea and ea.message))
    check("... and the person under it is not", pre_call(logger, "vk:" + bob_key)["model"] == "chk-ep")

    set_limits(user_default={"ai_spend_per_day": 0.2})
    ea = refused_pre(logger, "vk:" + alice_key)
    check("per-user spend limit: Alice (spent $0.25 through a key) is refused with her own limit named",
          ea is not None and ea.message.startswith("Quota exceeded: Your limit of") and "AI spend per day" in ea.message, str(ea and ea.message))
    check("... Bob ($0.10, spent through the app) is not", pre_call(logger, "vk:" + bob_key)["model"] == "chk-ep")
    try:
        quotas.validate_limits({"ai_spend_per_day": 0.2}, quotas.USER)
        accepted = True
    except settings_store.Invalid:
        accepted = False
    check("the quota settings accept a per-person AI spend limit", accepted)

    set_limits(workspace={"ai_spend_per_day": 1.0})
    ew = refused_pre(logger, "vk:" + bob_key)
    check("workspace spend limit: the old row without a person counts toward the workspace ($5.35 > $1) and refuses Bob's key",
          ew is not None and "The workspace limit of" in ew.message and "AI spend per day" in ew.message, str(ew and ew.message))
    set_limits()
    check("no limits: both keys pass again", pre_call(logger, "vk:" + alice_key) and pre_call(logger, "vk:" + bob_key))

    print("\n== the spend log migration")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("create table spend_logs (id integer primary key autoincrement, request_id text, ts text not null, model text not null, provider text, key_id text, "
                 "key_name text not null, source text, status text not null, prompt_tokens integer not null default 0, completion_tokens integer not null default 0, "
                 "total_tokens integer not null default 0, cost real not null default 0, latency_ms integer, error text)")
    conn.execute("insert into spend_logs (ts, model, key_name, status, cost) values ('2026-01-01T00:00:00.000+00:00', 'm', 'k', 'success', 1.5)")
    ai_store._migrate(conn)
    ai_store._migrate(conn)  # a second run changes nothing
    cols = {r["name"] for r in conn.execute("pragma table_info(spend_logs)")}
    old = conn.execute("select * from spend_logs").fetchall()
    check("an older database gains the nullable principal_id column and keeps its rows", "principal_id" in cols and len(old) == 1 and old[0]["principal_id"] is None and old[0]["cost"] == 1.5)


def refused_pre(logger: hooks.SpendLogger, uid: str) -> ProxyException | None:
    try:
        pre_call(logger, uid)
    except ProxyException as e:
        return e
    return None


def section_routes(admin_h: dict, viewer: dict, viewer_h: dict) -> None:
    print("\n== routes and consumers")
    client = TestClient(app)
    prov = ai_store.create_provider(name="p-chk", kind="openai", config={}, secrets={})
    ai_store.create_model(alias="chk-ep", provider_id=prov["id"], upstream="m")

    r = client.get("/api/gateway/overview", headers=admin_h)
    check("overview (admin): direct access is on and every endpoint is manageable", r.status_code == 200 and r.json()["direct_access"] is True and all(m["can_manage"] for m in r.json()["models"]), r.text[:200])
    r = client.get("/api/gateway/overview", headers=viewer_h)
    check("overview (viewer with no grant): sees the endpoint, cannot manage it, direct access is on",
          r.status_code == 200 and r.json()["direct_access"] is True and [m["can_manage"] for m in r.json()["models"]] == [False], r.text[:200])
    r = client.post("/api/gateway/keys", headers=viewer_h, json={"name": "nope", "models": []})
    check("a viewer cannot create a virtual key (the page hides the button for the same reason)", r.status_code == 403, f"{r.status_code} {r.text[:120]}")
    r = client.put("/api/ml-permissions/gateway-endpoint/chk-ep", headers=admin_h, json={"entries": [{"principal_kind": "user", "principal_id": viewer["id"], "level": "CAN_QUERY"}]})
    check("an administrator gives the viewer Can query", r.status_code == 200, r.text[:200])
    r = client.get("/api/gateway/overview", headers=viewer_h)
    check("overview (viewer with Can query): lists the endpoint and still no manage rights, no limits or upstream in the row",
          r.status_code == 200 and [m["alias"] for m in r.json()["models"]] == ["chk-ep"] and r.json()["models"][0]["can_manage"] is False and "upstream" not in r.json()["models"][0], r.text[:300])
    r = client.put("/api/ml-permissions/gateway-endpoint/chk-ep", headers=admin_h, json={"entries": [{"principal_kind": "user", "principal_id": viewer["id"], "level": "CAN_MANAGE"}]})
    check("an administrator gives the viewer Can manage", r.status_code == 200, r.text[:200])
    r = client.get("/api/gateway/overview", headers=viewer_h)
    check("overview (viewer with Can manage): can_manage is true", r.status_code == 200 and r.json()["models"][0]["can_manage"] is True, r.text[:200])

    r = client.post("/api/gateway/keys", headers=admin_h, json={"name": "route-key", "models": []})
    check("direct access on: an administrator creates a key", r.status_code == 201 and r.json()["key"], r.text[:200])
    key_id = r.json()["id"]
    r = client.put("/api/settings/workspace", headers=admin_h, json={"values": {DIRECT: False}})
    check("an administrator turns direct access off through the settings route", r.status_code == 200 and r.json()["values"][DIRECT] is False, r.text[:200])
    r = client.put("/api/settings/workspace", headers=viewer_h, json={"values": {DIRECT: True}})
    check("a person without admin.manage cannot turn it back on", r.status_code == 403 and settings_store.get_setting(DIRECT) is False, f"{r.status_code} {r.text[:120]}")
    r = client.get("/api/gateway/overview", headers=admin_h)
    check("overview: direct_access is false", r.json()["direct_access"] is False)
    r = client.get("/api/gateway/overview", headers=viewer_h)
    check("overview (viewer): direct_access is false too, so the page can say so", r.json()["direct_access"] is False)
    r = client.post("/api/gateway/keys", headers=admin_h, json={"name": "blocked", "models": []})
    b = r.json()
    check("off: creating a key is a 403 workspace_setting_disabled that names the switch and who can change it",
          r.status_code == 403 and b.get("code") == "workspace_setting_disabled" and b.get("setting") == DIRECT and "Direct model access" in b["detail"] and "administrator" in b["detail"], r.text[:240])
    r = client.post(f"/api/gateway/keys/{key_id}/rotate", headers=admin_h, json={})
    check("off: rotating a key is refused the same way", r.status_code == 403 and r.json().get("setting") == DIRECT, r.text[:200])
    r = client.delete(f"/api/gateway/keys/{key_id}", headers=admin_h)
    check("off: revoking a key still works (an administrator can always close access)", r.status_code == 200, r.text[:200])
    r = client.put("/api/settings/workspace", headers=admin_h, json={"values": {DIRECT: True}})
    check("turned on again", r.status_code == 200 and settings_store.get_setting(DIRECT) is True)


def main() -> int:
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})  # the owner is an administrator: an all-permissions token needs this switch
    admin_h = {"Authorization": "Bearer " + settings_store.create_token(owner["id"], creator=owner, comment="gateway quotas check", lifetime_days=1,
                                                                        all_permissions=True, allow_admin=True)[1]}
    alice, _ = person("alice@example.com", "Editor")
    bob, _ = person("bob@example.com", "Editor")
    viewer, viewer_h = person("viewer@example.com", "Viewer")
    a_row, a_key = ai_store.create_virtual_key(name="alice-key", owner=alice["username"], models=[], max_budget=None, rpm_limit=None, expires_at=None, principal_id=alice["id"])
    b_row, b_key = ai_store.create_virtual_key(name="bob-key", owner=bob["username"], models=[], max_budget=None, rpm_limit=None, expires_at=None, principal_id=bob["id"])
    logger = hooks.SpendLogger()
    section_direct_access(alice, a_key, a_row["id"])
    section_quotas(logger, alice, bob, a_row["id"], b_row["id"])
    section_routes(admin_h, viewer, viewer_h)
    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)  # worker threads of the app may outlive the checks
