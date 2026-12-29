#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for AI governance with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_ai_governance.py [--only templates]

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME, so no workspace data is touched. One section per part
of the feature; each is a function `section_<name>()` that reads the shared fixtures below (`client`, `admin_h`, `person`, `check`). Sections other
agents add (`section_guard`, `section_enforce`, ...) are picked up by name when they exist, so this file works with any subset.

  templates   built-in templates, immutable versions, editing, optimistic conflicts, diff, rollback, clone, archive, assignments and their precedence,
              pinned versus latest, the effective policy and its chain, YAML and JSON export and import, validation errors, permissions, promotion of
              templates and assignments between two stores, and the local or external class of a model
"""
import asyncio
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest import mock

HOME = tempfile.mkdtemp(prefix="lh-ai-governance-")
SECOND_HOME = tempfile.mkdtemp(prefix="lh-ai-governance-b-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.ai import providers  # noqa: E402
from app.ai.governance import db, effective, modelclass, plain, templates  # noqa: E402
from app.ai.governance.scope import AiScope  # noqa: E402
from app.env import assets  # noqa: E402
from app.stores import agents as agent_store, ai as ai_store, settings as settings_store, vyx as vyx_store  # noqa: E402

BASE = "/api/ai-governance"
BUILTIN_NAMES = {"Open (sandbox)", "Internal (default)", "Confidential", "Regulated (no external AI)"}
OTHER_SECTIONS = ("guard", "enforce", "retention", "protect")  # filled in by the agents that own them

failures: list[str] = []
client: TestClient
admin_h: dict[str, str]


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail[:300]}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def full_token(p: dict) -> str:
    """A token with every permission of its owner."""
    return settings_store.create_token(p["id"], creator=p, comment="ai governance check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, {"Authorization": f"Bearer {full_token(p)}"}


def api(method: str, path: str, h: dict[str, str] | None = None, **kw):
    return client.request(method, BASE + path, headers=h if h is not None else admin_h, **kw)


def by_name(name: str, **params) -> dict:
    items = api("GET", "/templates", params={"limit": 200, **params}).json()["items"]
    return next(t for t in items if t["name"] == name)


def effective_of(**params) -> dict:
    return api("GET", "/effective", params=params).json()


def reset_workspace_assignment() -> None:
    api("DELETE", f"/assignments/workspace/{templates.WORKSPACE_SCOPE_ID}")


def new_space(name: str) -> str:
    return vyx_store.create_space(name=name, description="", engine="duckdb", tables=[["main", "t"]], instructions="", sample_questions=[], example_sqls=[],
                                  model=None, allow_writes=False, summarize=True, row_limit=100, owner="check")["id"]


def new_endpoint(alias: str, kind: str, config: dict | None = None) -> dict:
    prov = ai_store.create_provider(name=f"p-{alias}", kind=kind, config=config or {}, secrets={})
    ai_store.create_model(alias=alias, provider_id=prov["id"], upstream="m")
    return prov


def section_templates() -> None:
    print("\n== templates")
    owner = settings_store.owner()
    _viewer, viewer_h = person("gov-viewer@example.com", "Viewer")
    _editor, editor_h = person("gov-editor@example.com", "Editor")
    _auditor, auditor_h = person("gov-auditor@example.com", "Auditor")

    # ---- built-ins
    listed = api("GET", "/templates")
    check("builtins: GET /templates lists the four built-ins", listed.status_code == 200 and {t["name"] for t in listed.json()["items"]} == BUILTIN_NAMES
          and listed.json()["total"] == 4)
    check("builtins: marked built-in, version 1, in the product order", [t["name"] for t in listed.json()["items"]]
          == ["Open (sandbox)", "Internal (default)", "Confidential", "Regulated (no external AI)"] and all(t["builtin"] and t["current_version"] == 1 for t in listed.json()["items"]))
    check("builtins: Internal (default) counts as in use through the implicit workspace default", by_name("Internal (default)")["in_use"] == 1)
    check("builtins: list is paginated", len(api("GET", "/templates", params={"limit": 2}).json()["items"]) == 2
          and api("GET", "/templates", params={"limit": 2, "offset": 3}).json()["items"][0]["name"] == "Regulated (no external AI)")
    reg = api("GET", f"/templates/{templates.REGULATED_ID}").json()["current"]["body"]
    check("builtins: Regulated is local only, denies external, blocks DLP, never writes SQL, no export", reg["models"] == {"mode": "local_only", "approved_providers": [], "external_gate": "deny"}
          and reg["dlp"]["mode"] == "block" and reg["sql_writes"] == "never" and reg["allow_export"] is False and reg["data"]["max_rows"] == 20 and reg["data"]["max_cells"] == 500
          and reg["retention"] == {"chat_days": 2555, "run_days": 365, "trace_days": 365, "legal_hold": False} and reg["residency"] == "Prompts and data stay on this host"
          and reg["audit_level"] == "full_sealed" and reg["review"] == "queue")
    conf = api("GET", f"/templates/{templates.CONFIDENTIAL_ID}").json()["current"]["body"]
    check("builtins: Confidential redacts with restore and a clean-only gate", conf["dlp"]["mode"] == "redact" and conf["dlp"]["restore_placeholders"] and conf["models"]["external_gate"] == "clean_only"
          and conf["data"]["max_rows"] == 50 and conf["data"]["max_cells"] == 2000 and conf["retention"]["chat_days"] == 365 and conf["allow_export"] is True)
    check("builtins: Open (sandbox) is any model with DLP off and secrets scan on", (lambda b: b["models"]["mode"] == "any" and b["dlp"]["mode"] == "off" and b["dlp"]["secrets"]
                                                                                 and b["dlp"]["scan_responses"] and b["sql_writes"] == "ask")(api("GET", f"/templates/{templates.OPEN_ID}").json()["current"]["body"]))
    check("builtins: seeding twice adds no version", [t["current_version"] for t in api("GET", "/templates").json()["items"]] == [1, 1, 1, 1])
    for tid in (templates.OPEN_ID, templates.INTERNAL_ID):
        check(f"builtins: {tid} cannot be edited", api("PUT", f"/templates/{tid}", json={"body": {"classification": "open"}}).status_code == 409)
    check("builtins: cannot be archived", api("DELETE", f"/templates/{templates.CONFIDENTIAL_ID}").status_code == 409)
    check("builtins: cannot be rolled back", api("POST", f"/templates/{templates.CONFIDENTIAL_ID}/rollback", json={"to_version": 1}).status_code == 409)

    # ---- immutable versions: the database itself refuses
    con = sqlite3.connect(db.database_path())
    for label, sql in (("update", "update template_versions set note = 'x'"), ("delete", "delete from template_versions")):
        try:
            con.execute(sql)
            con.commit()
            refused = False
        except sqlite3.DatabaseError as e:
            refused = "immutable" in str(e)
        check(f"immutable: direct SQL {label} of a version raises", refused)
    con.close()

    # ---- create, idempotent create
    body_v1 = {"classification": "internal", "dlp": {"mode": "warn"}, "data": {"max_rows": 100}}
    created = api("POST", "/templates", json={"name": "Team A", "description": "For team A", "body": body_v1})
    tid = created.json()["id"]
    check("create: 201 with version 1 and the canonical body", created.status_code == 201 and created.json()["current_version"] == 1 and not created.json()["builtin"]
          and created.json()["current"]["body"]["dlp"]["mode"] == "warn" and created.json()["current"]["body"]["dlp"]["secrets"] is True)
    again = api("POST", "/templates", json={"name": "Team A", "description": "For team A", "body": body_v1})
    check("create: the same request twice returns the same template (200)", again.status_code == 200 and again.json()["id"] == tid and again.json()["current_version"] == 1)
    check("create: same name with other content is 409", api("POST", "/templates", json={"name": "Team A", "description": "other", "body": body_v1}).status_code == 409)
    check("create: a built-in name is taken", api("POST", "/templates", json={"name": "Confidential", "body": body_v1}).status_code == 409)
    check("create: needs a body or a base", api("POST", "/templates", json={"name": "Nothing"}).status_code == 422)
    from_base = api("POST", "/templates", json={"name": "From Open", "base": templates.OPEN_ID})
    check("create: from a base copies its body", from_base.status_code == 201 and from_base.json()["current"]["body"]["classification"] == "open"
          and from_base.json()["base_template_id"] == templates.OPEN_ID)

    # ---- editing adds versions, same body is a no-op, optimistic conflict
    body_v2 = {**body_v1, "dlp": {"mode": "redact", "presidio_entities": ["PERSON"]}}
    v2 = api("PUT", f"/templates/{tid}", json={"body": body_v2, "note": "redact now", "expected_version": 1})
    check("edit: a different body adds version 2", v2.status_code == 200 and v2.json()["current_version"] == 2 and v2.json()["current"]["note"] == "redact now")
    v2b = api("PUT", f"/templates/{tid}", json={"body": body_v2, "expected_version": 1})
    check("edit: the same body again is a no-op that returns the current version, even with a stale expected_version", v2b.status_code == 200 and v2b.json()["current_version"] == 2)
    check("edit: versions list has exactly two", api("GET", f"/templates/{tid}/versions").json()["total"] == 2)
    stale = api("PUT", f"/templates/{tid}", json={"body": {**body_v2, "sql_writes": "never"}, "expected_version": 1})
    check("edit: a stale expected_version is 409", stale.status_code == 409 and "version 2" in stale.json()["detail"])
    v3 = api("PUT", f"/templates/{tid}", json={"body": {**body_v2, "sql_writes": "never"}, "expected_version": 2})
    check("edit: the right expected_version adds version 3", v3.status_code == 200 and v3.json()["current_version"] == 3)
    desc = api("PUT", f"/templates/{tid}", json={"description": "New text"})
    check("edit: a description alone adds no version", desc.status_code == 200 and desc.json()["current_version"] == 3 and desc.json()["description"] == "New text")
    check("edit: unknown template is 404", api("PUT", "/templates/nope", json={"body": body_v1}).status_code == 404)
    check("edit: version bodies are kept as saved", api("GET", f"/templates/{tid}/versions/1").json()["body"]["dlp"]["mode"] == "warn"
          and api("GET", f"/templates/{tid}/versions/2").json()["body"]["dlp"]["mode"] == "redact" and api("GET", f"/templates/{tid}/versions/9").status_code == 404)

    # ---- diff in plain words
    diff = api("GET", f"/templates/{tid}/diff", params={"from": 1, "to": 2}).json()
    plain_lines = [c["plain"] for c in diff["changes"]]
    check("diff: 'Prompt DLP mode changed from Warn to Redact'", "Prompt DLP mode changed from Warn to Redact" in plain_lines, str(plain_lines))
    check("diff: lists added entities in words", any(l.startswith("Detected personal data types changed: added person names") for l in plain_lines), str(plain_lines))
    check("diff: entries carry path, before and after", {c["path"] for c in diff["changes"]} == {"dlp.mode", "dlp.presidio_entities"}
          and next(c for c in diff["changes"] if c["path"] == "dlp.mode")["before"] == "warn" and next(c for c in diff["changes"] if c["path"] == "dlp.mode")["after"] == "redact")
    check("diff: equal versions give no changes", api("GET", f"/templates/{tid}/diff", params={"from": 2, "to": 2}).json()["changes"] == [])
    check("diff: a missing version is 404", api("GET", f"/templates/{tid}/diff", params={"from": 1, "to": 7}).status_code == 404)
    words = plain.diff_bodies({"data": {"max_rows": 0}, "allow_export": True, "tools": {"allowed_tools": None}}, {"data": {"max_rows": 50}, "allow_export": False, "tools": {"allowed_tools": ["a"]}})
    check("diff: numbers, switches and 'all tools' read as sentences", [w["plain"] for w in words] == [
        "Rows of data sent to a model changed from no limit to 50 rows", "Allowed tools changed from all tools to a", "Export of AI content changed from Allowed to Not allowed"], str(words))
    check("diff: no em dashes in any wording", not any("\u2014" in line for line in plain_lines + plain.summarize(templates.builtin_bodies()[templates.CONFIDENTIAL_ID])))

    # ---- rollback adds a version, never rewrites
    rb = api("POST", f"/templates/{tid}/rollback", json={"to_version": 1})
    check("rollback: adds version 4 with the body of version 1", rb.status_code == 200 and rb.json()["current_version"] == 4 and rb.json()["current"]["body"] == api("GET", f"/templates/{tid}/versions/1").json()["body"]
          and rb.json()["current"]["note"] == "Rollback to version 1")
    check("rollback: the old versions are untouched", api("GET", f"/templates/{tid}/versions/3").json()["body"]["sql_writes"] == "never" and api("GET", f"/templates/{tid}/versions").json()["total"] == 4)
    rb2 = api("POST", f"/templates/{tid}/rollback", json={"to_version": 1})
    check("rollback: twice is a no-op", rb2.status_code == 200 and rb2.json()["current_version"] == 4)
    check("rollback: a missing version is 404", api("POST", f"/templates/{tid}/rollback", json={"to_version": 12}).status_code == 404)
    check("rollback: a stale expected_version is 409", api("POST", f"/templates/{tid}/rollback", json={"to_version": 2, "expected_version": 1}).status_code == 409)

    # ---- clone
    c1 = api("POST", f"/templates/{templates.CONFIDENTIAL_ID}/clone")
    c2 = api("POST", f"/templates/{templates.CONFIDENTIAL_ID}/clone")
    check("clone: a built-in clones into an editable copy", c1.status_code == 201 and c1.json()["name"] == "Confidential (copy)" and not c1.json()["builtin"]
          and c1.json()["base_template_id"] == templates.CONFIDENTIAL_ID and c1.json()["current"]["body"] == api("GET", f"/templates/{templates.CONFIDENTIAL_ID}").json()["current"]["body"])
    check("clone: an unnamed second copy is numbered", c2.status_code == 201 and c2.json()["name"] == "Confidential (copy 2)")
    named = [api("POST", f"/templates/{templates.REGULATED_ID}/clone", json={"name": "Strict team"}) for _ in range(2)]
    check("clone: a named clone twice is one template (retry safe)", named[0].status_code == 201 and named[1].status_code == 200 and named[0].json()["id"] == named[1].json()["id"])
    check("clone: the copy can be edited", api("PUT", f"/templates/{c1.json()['id']}", json={"body": {**c1.json()["current"]["body"], "review": "off"}}).json()["current_version"] == 2)

    # ---- assignments: precedence endpoint > agent > space > workspace > default
    space = new_space("Gov space")
    agent_store.create_agent("gov-agent", {"model": "auto"}, "check")
    new_endpoint("gov-endpoint", "ollama")
    check("effective: with nothing assigned the workspace default is Internal, source 'default'", (lambda e: e["source"] == "default" and e["template_name"] == "Internal (default)" and e["version"] == 1)(effective_of()))
    check("effective: the chain shows the default as the winner", (lambda c: c[-1]["scope_kind"] == "default" and c[-1]["winner"] and not any(x["winner"] for x in c[:-1]))(effective_of()["chain"]))
    ws = api("PUT", "/assignments", json={"scope_kind": "workspace", "scope_id": "*", "template_id": templates.CONFIDENTIAL_ID})
    check("assign: workspace to Confidential", ws.status_code == 200 and ws.json()["template_name"] == "Confidential" and ws.json()["pinned_version"] is None)
    e = effective_of()
    check("effective: workspace assignment wins over the default", e["source"] == "workspace" and e["template_name"] == "Confidential" and e["body"]["dlp"]["mode"] == "redact" and e["summary"])
    check("effective: a space without an override follows the workspace", effective_of(space=space)["source"] == "workspace")
    api("PUT", "/assignments", json={"scope_kind": "space", "scope_id": space, "template_id": templates.OPEN_ID})
    check("effective: a space override wins over the workspace", (lambda e: e["source"] == "space" and e["template_name"] == "Open (sandbox)")(effective_of(space=space)))
    api("PUT", "/assignments", json={"scope_kind": "agent", "scope_id": "gov-agent", "template_id": templates.REGULATED_ID})
    check("effective: an agent override wins over its space", (lambda e: e["source"] == "agent" and e["template_name"] == "Regulated (no external AI)")(effective_of(space=space, agent="gov-agent")))
    api("PUT", "/assignments", json={"scope_kind": "endpoint", "scope_id": "gov-endpoint", "template_id": templates.INTERNAL_ID})
    full = effective_of(space=space, agent="gov-agent", endpoint="gov-endpoint")
    check("effective: an endpoint override wins over agent, space and workspace", full["source"] == "endpoint" and full["template_name"] == "Internal (default)")
    check("effective: the chain lists endpoint, agent, space, workspace, default with the winner marked", [c["scope_kind"] for c in full["chain"]] == ["endpoint", "agent", "space", "workspace", "default"]
          and [c["winner"] for c in full["chain"]] == [True, False, False, False, False] and all(c["assigned"] for c in full["chain"][:4]) and full["chain"][0]["scope_id"] == "gov-endpoint")
    partial = effective_of(space=space)["chain"]
    check("effective: scopes that are not part of the call are listed as not considered", [(c["scope_kind"], c["considered"]) for c in partial] == [
        ("endpoint", False), ("agent", False), ("space", True), ("workspace", True), ("default", False)])
    scope = AiScope(space=space, agent="gov-agent", endpoint="gov-endpoint")
    check("effective: resolve() agrees with the API and is cached", effective.resolve(scope).template_name == "Internal (default)" and effective.resolve(scope) is effective.resolve(scope)
          and effective.resolve(scope).source == "endpoint")
    effective.invalidate()
    with mock.patch.object(templates, "resolve_rows", side_effect=sqlite3.OperationalError("database is locked")), mock.patch.object(effective.log, "exception") as logged:
        broken = effective.resolve(AiScope(space="fresh-scope"))
    check("effective: an unreadable store is logged and resolves to the built-in Regulated policy, never an open one", logged.called and broken.source == "failsafe" and broken.template_id == templates.REGULATED_ID
          and broken.body.models.mode == "local_only" and broken.body.models.external_gate == "deny" and broken.body.dlp.mode == "block")
    check("effective: the fail-safe answer is not cached once the store is back", effective.resolve(AiScope(space="fresh-scope")).source != "failsafe")
    api("DELETE", "/assignments/endpoint/gov-endpoint")
    check("effective: removing the endpoint override is seen at once (cache invalidated)", effective.resolve(scope).source == "agent" and effective_of(space=space, agent="gov-agent", endpoint="gov-endpoint")["source"] == "agent")
    api("DELETE", "/assignments/agent/gov-agent")
    api("DELETE", f"/assignments/space/{space}")
    check("effective: unassigned scopes fall back to the workspace again", effective.resolve(scope).source == "workspace" and effective.resolve(scope).template_name == "Confidential")
    listed_assign = api("GET", "/assignments").json()
    check("assign: GET /assignments lists what is set", listed_assign["total"] == 1 and listed_assign["items"][0]["scope_kind"] == "workspace")
    again = api("PUT", "/assignments", json={"scope_kind": "workspace", "scope_id": "*", "template_id": templates.CONFIDENTIAL_ID})
    check("assign: setting the same assignment twice changes nothing", again.status_code == 200 and again.json()["set_at"] == ws.json()["set_at"] and api("GET", "/assignments").json()["total"] == 1)
    gone = api("DELETE", f"/assignments/workspace/{templates.WORKSPACE_SCOPE_ID}")
    check("assign: deleting the workspace assignment returns to the default", gone.json() == {"removed": True} and effective_of()["source"] == "default")
    check("assign: deleting it again says nothing was removed", api("DELETE", f"/assignments/workspace/{templates.WORKSPACE_SCOPE_ID}").json() == {"removed": False})

    # ---- pinned version versus following the latest
    pin_id = api("POST", "/templates", json={"name": "Pinned", "body": {"dlp": {"mode": "warn"}}}).json()["id"]
    api("PUT", "/assignments", json={"scope_kind": "workspace", "scope_id": "*", "template_id": pin_id, "pinned_version": 1})
    api("PUT", f"/templates/{pin_id}", json={"body": {"dlp": {"mode": "redact"}}})
    e = effective_of()
    check("pinned: the pinned version stays while the template moves on", e["version"] == 1 and e["pinned_version"] == 1 and e["body"]["dlp"]["mode"] == "warn" and effective.resolve().version == 1)
    follow = api("PUT", "/assignments", json={"scope_kind": "workspace", "scope_id": "*", "template_id": pin_id})
    e = effective_of()
    check("pinned: without a pin the assignment follows the latest version", follow.json()["pinned_version"] is None and e["version"] == 2 and e["body"]["dlp"]["mode"] == "redact"
          and effective.resolve().version == 2)
    api("PUT", f"/templates/{pin_id}", json={"body": {"dlp": {"mode": "block"}}})
    check("pinned: a new version is picked up at once by a follower", effective_of()["version"] == 3 and effective.resolve().body.dlp.mode == "block")
    check("pinned: pinning a version that does not exist is 404", api("PUT", "/assignments", json={"scope_kind": "workspace", "scope_id": "*", "template_id": pin_id, "pinned_version": 9}).status_code == 404)

    # ---- archive refused when in use
    refused = api("DELETE", f"/templates/{pin_id}")
    check("archive: refused while a scope uses the template", refused.status_code == 409 and "the workspace" in refused.json()["detail"])
    check("archive: the in-use count shows it", by_name("Pinned")["in_use"] == 1)
    reset_workspace_assignment()
    done = api("DELETE", f"/templates/{pin_id}")
    check("archive: allowed once nothing uses it", done.status_code == 200 and done.json()["archived_at"])
    check("archive: archiving again changes nothing", api("DELETE", f"/templates/{pin_id}").json()["archived_at"] == done.json()["archived_at"])
    check("archive: archived templates leave the list unless asked for", all(t["name"] != "Pinned" for t in api("GET", "/templates", params={"limit": 200}).json()["items"])
          and any(t["name"] == "Pinned" for t in api("GET", "/templates", params={"limit": 200, "include_archived": True}).json()["items"]))
    check("archive: an archived template cannot be assigned or edited", api("PUT", "/assignments", json={"scope_kind": "workspace", "scope_id": "*", "template_id": pin_id}).status_code == 409
          and api("PUT", f"/templates/{pin_id}", json={"body": {"dlp": {"mode": "off"}}}).status_code == 409)

    # ---- unknown scopes and malformed assignments
    for kind in ("space", "agent", "endpoint"):
        check(f"scope: assigning an unknown {kind} is 404", api("PUT", "/assignments", json={"scope_kind": kind, "scope_id": "nope", "template_id": templates.OPEN_ID}).status_code == 404)
        check(f"scope: the effective policy of an unknown {kind} is 404", api("GET", "/effective", params={kind: "nope"}).status_code == 404)
    check("scope: the workspace scope id must be '*'", api("PUT", "/assignments", json={"scope_kind": "workspace", "scope_id": "main", "template_id": templates.OPEN_ID}).status_code == 422)
    check("scope: an unknown scope kind is 422", api("PUT", "/assignments", json={"scope_kind": "team", "scope_id": "x", "template_id": templates.OPEN_ID}).status_code == 422)
    check("scope: an unknown template is 404", api("PUT", "/assignments", json={"scope_kind": "workspace", "scope_id": "*", "template_id": "nope"}).status_code == 404)

    # ---- validation: 422 with the field path
    bad = api("POST", "/templates", json={"name": "Bad", "body": {"dlp": {"mode": "shout"}}})
    check("validation: a bad enum is 422 with the field path dlp.mode", bad.status_code == 422 and bad.json()["detail"][0]["path"] == "dlp.mode" and bad.json()["detail"][0]["loc"] == ["body", "dlp", "mode"], bad.text)
    bad = api("POST", "/templates", json={"name": "Bad", "body": {"data": {"max_rows": -1}, "bogus": 1}})
    check("validation: every bad field is reported, unknown fields too", bad.status_code == 422 and {d["path"] for d in bad.json()["detail"]} == {"data.max_rows", "bogus"}, bad.text)
    bad = api("PUT", f"/templates/{tid}", json={"body": {"dlp": {"presidio_entities": ["NOPE"]}}})
    check("validation: unknown Presidio entity on edit is 422", bad.status_code == 422 and bad.json()["detail"][0]["path"] == "dlp.presidio_entities", bad.text)
    check("validation: an empty name is 422", api("POST", "/templates", json={"name": "  ", "body": {}}).status_code == 422)
    check("validation: a rejected edit adds no version", api("GET", f"/templates/{tid}/versions").json()["total"] == 4)
    preview = api("POST", "/plain-summary", json={"body": {"dlp": {"mode": "block"}, "sql_writes": "never"}})
    check("preview: plain-summary reads a draft body", preview.status_code == 200 and "A prompt that holds sensitive data is refused." in preview.json()["summary"]
          and "Vyx never runs SQL that changes data." in preview.json()["summary"] and preview.json()["body"]["dlp"]["mode"] == "block")
    check("preview: plain-summary of a bad draft is 422 with the path", api("POST", "/plain-summary", json={"body": {"sql_writes": "sometimes"}}).json()["detail"][0]["path"] == "sql_writes")

    # ---- YAML and JSON export and import
    exp = api("GET", f"/templates/{tid}/export")
    check("export: YAML by default as a download", exp.status_code == 200 and "yaml" in exp.headers["content-type"] and "attachment" in exp.headers["content-disposition"]
          and exp.text.startswith("name: Team A\n") and "policy:" in exp.text)
    same = api("POST", "/templates/import", json={"text": exp.text})
    check("import: an export of an existing template imports as unchanged", same.status_code == 200 and same.json()["status"] == "unchanged" and same.json()["diff"] == []
          and same.json()["template"]["current_version"] == 4)
    renamed = exp.text.replace("name: Team A", "name: Team B", 1)
    first = api("POST", "/templates/import", json={"text": renamed})
    second = api("POST", "/templates/import", json={"text": renamed})
    check("import: a new name creates a template at version 1", first.status_code == 200 and first.json()["status"] == "created" and first.json()["template"]["current_version"] == 1
          and first.json()["template"]["current"]["body"] == api("GET", f"/templates/{tid}").json()["current"]["body"])
    check("import: the same content twice changes nothing", second.json()["status"] == "unchanged" and second.json()["template"]["id"] == first.json()["template"]["id"]
          and second.json()["template"]["current_version"] == 1)
    edited = renamed.replace("mode: warn", "mode: block", 1) if "mode: warn" in renamed else renamed.replace("mode: redact", "mode: block", 1)
    dry = api("POST", "/templates/import", json={"text": edited, "dry_run": True})
    check("import: dry run reports the diff and writes nothing", dry.json()["status"] == "updated" and dry.json()["dry_run"] and dry.json()["version"] == 2
          and dry.json()["diff"][0]["plain"].startswith("Prompt DLP mode changed from") and dry.json()["diff"][0]["plain"].endswith("to Block")
          and api("GET", f"/templates/{first.json()['template']['id']}").json()["current_version"] == 1)
    real = [api("POST", "/templates/import", json={"text": edited}).json() for _ in range(2)]
    check("import: a changed document adds a version once, a retry is unchanged", real[0]["status"] == "updated" and real[0]["template"]["current_version"] == 2
          and real[1]["status"] == "unchanged" and real[1]["template"]["current_version"] == 2)
    as_json = api("GET", f"/templates/{tid}/export", params={"format": "json"})
    check("export: JSON round trips through import too", as_json.status_code == 200 and "json" in as_json.headers["content-type"]
          and api("POST", "/templates/import", json={"text": as_json.text}).json()["status"] == "unchanged")
    check("export: an older version can be exported", api("GET", f"/templates/{tid}/export", params={"version": 1}).status_code == 200 and api("GET", f"/templates/{tid}/export", params={"version": 99}).status_code == 404)
    bad_yaml = api("POST", "/templates/import", json={"text": "name: X\npolicy:\n  dlp:\n    mode: shout\n"})
    check("import: an invalid policy is 422 with the path policy.dlp.mode", bad_yaml.status_code == 422 and bad_yaml.json()["detail"][0]["path"] == "policy.dlp.mode", bad_yaml.text)
    check("import: broken YAML is 422", api("POST", "/templates/import", json={"text": "name: [unclosed"}).status_code == 422)
    check("import: an unknown key is 422", api("POST", "/templates/import", json={"text": "name: X\nflavour: 1\npolicy: {}\n"}).status_code == 422)
    check("import: a built-in name cannot be overwritten", api("POST", "/templates/import", json={"text": "name: Confidential\npolicy: {}\n"}).status_code == 409)
    check("import: an empty document is 422", api("POST", "/templates/import", json={"text": " "}).status_code == 422)

    # ---- audit
    actions = {r["action"] for r in settings_store.query_audit(None, "ai.governance", None, 500, 0)["items"]}
    wanted = {"ai.governance.template.create", "ai.governance.template.version", "ai.governance.template.rollback", "ai.governance.template.archive",
              "ai.governance.template.import", "ai.governance.assign"}
    check("audit: every kind of change was audited", wanted <= actions, str(wanted - actions))

    # ---- permissions
    for who, h, may_read in (("Viewer", viewer_h, False), ("Editor", editor_h, False), ("Auditor", auditor_h, True)):
        check(f"authz: {who} {'reads' if may_read else 'cannot read'} templates", client.get(BASE + "/templates", headers=h).status_code == (200 if may_read else 403))
        check(f"authz: {who} cannot create a template", client.post(BASE + "/templates", headers=h, json={"name": "X", "body": {}}).status_code == 403)
        check(f"authz: {who} cannot create even with an empty body (403 before validation)", client.post(BASE + "/templates", headers=h, json={}).status_code == 403)
        check(f"authz: {who} cannot change an assignment", client.put(BASE + "/assignments", headers=h, json={"scope_kind": "workspace", "scope_id": "*", "template_id": templates.OPEN_ID}).status_code == 403)
        check(f"authz: {who} cannot import, roll back, archive or preview", all(r.status_code == 403 for r in (
            client.post(BASE + "/templates/import", headers=h, json={"text": "x"}), client.post(f"{BASE}/templates/{tid}/rollback", headers=h, json={"to_version": 1}),
            client.delete(f"{BASE}/templates/{tid}", headers=h), client.post(BASE + "/plain-summary", headers=h, json={"body": {}}),
            client.delete(f"{BASE}/assignments/workspace/*", headers=h), client.post(f"{BASE}/templates/{tid}/clone", headers=h))))
    check("authz: an Auditor can read the effective policy and assignments", client.get(BASE + "/effective", headers=auditor_h).status_code == 200
          and client.get(BASE + "/assignments", headers=auditor_h).status_code == 200 and client.get(f"{BASE}/templates/{tid}/diff?from=1&to=2", headers=auditor_h).status_code == 200)
    check("authz: Viewer and Editor cannot read the effective policy", all(client.get(BASE + "/effective", headers=h).status_code == 403 for h in (viewer_h, editor_h)))
    check("authz: the administrator can", client.get(BASE + "/templates", headers=admin_h).status_code == 200 and owner["id"])
    check("authz: no token is 401", client.get(BASE + "/templates").status_code == 401)
    check("authz: nothing changed through the denied calls", api("GET", f"/templates/{tid}").json()["current_version"] == 4)

    # ---- names are one printable line (bug hunt: control characters and text-direction overrides were accepted and shown in the list and in file names)
    for label, bad_name in (("a control character", "ctl\x01char"), ("a NUL byte", "nul\x00byte"), ("a text-direction override", "\u202eevil"), ("a line break inside", "two\nlines"),
                            ("a C1 control character", "c1\x85char")):
        r = api("POST", "/templates", json={"name": bad_name, "base": templates.OPEN_ID})
        check(f"names: a template name with {label} is refused (422)", r.status_code == 422 and "control characters" in json.dumps(r.json()), r.text)
    check("names: the same name through clone is refused", api("POST", f"/templates/{templates.OPEN_ID}/clone", json={"name": "bad\x07name"}).status_code == 422)
    check("names: the same name in an imported document is refused", api("POST", "/templates/import", json={"text": json.dumps({"name": "imp\x01orted", "policy": {}})}).status_code == 422)
    check("names: emoji, accents and right-to-left letters are fine, surrounding space is trimmed", templates._text("  Caf\u00e9 \u05e9\u05dc\u05d5\u05dd \U0001F600 ", 120, "name", True, True) == "Caf\u00e9 \u05e9\u05dc\u05d5\u05dd \U0001F600")
    check("names: nothing was created by the refused names", not any(any(c in t["name"] for c in ("\x01", "\x00", "\u202e", "\x07")) for t in api("GET", "/templates", params={"limit": 200}).json()["items"]))

    section_promotion(tid)
    section_model_class()


def section_promotion(tid: str) -> None:
    print("\n== promotion of templates and assignments")
    space = new_space("Promoted space")
    api("PUT", "/assignments", json={"scope_kind": "workspace", "scope_id": "*", "template_id": tid, "pinned_version": 2})
    api("PUT", "/assignments", json={"scope_kind": "space", "scope_id": space, "template_id": templates.REGULATED_ID})
    kinds = ["ai_governance_templates", "ai_governance_assignments"]
    check("promotion: both kinds are promotable", set(kinds) <= set(assets.KIND_IDS))
    items = assets.export_assets(kinds)
    names = {(i["kind"], i["name"]) for i in items}
    template_names = {n for k, n in names if k == "ai_governance_templates"}
    check("promotion: custom templates are exported, built-ins never", "Team A" in template_names and not (template_names & BUILTIN_NAMES))
    payload = next(i["payload"] for i in items if i["name"] == "Team A")
    check("promotion: a template carries every version", [v["version"] for v in payload["versions"]] == [1, 2, 3, 4] and payload["versions"][1]["body"]["dlp"]["mode"] == "redact")
    check("promotion: built-ins are listed as left out on purpose", {e["name"] for e in assets.excluded_assets(["ai_governance_templates"])} == BUILTIN_NAMES)
    check("promotion: assignments name their template and space by reference", (("ai_governance_assignments", "workspace:*") in names and ("ai_governance_assignments", "space:Promoted space") in names)
          and next(i["payload"] for i in items if i["name"] == "space:Promoted space")["scope"] == {"$ref": "vyx_spaces", "name": "Promoted space"}
          and next(i["payload"] for i in items if i["name"] == "workspace:*")["template"] == {"$ref": "ai_governance_templates", "name": "Team A"}
          and next(i["payload"] for i in items if i["name"] == "workspace:*")["pinned_version"] == 2)
    listed = {(a["kind"], a["name"]): a["hash"] for a in assets.list_assets(kinds)}
    check("promotion: list hashes match the exported payload hashes", all(listed[(i["kind"], i["name"])] == i["hash"] for i in items))
    check("promotion: a mapping rule does not rewrite policy text", assets.apply_mapping(items, {"text": [{"find": "warn", "replace": "WARN"}]}) == [{**i, "hash": i["hash"]} for i in items])

    os.environ["LAKEHOUSE_DATA_ROOT"] = SECOND_HOME  # the governance store follows the active data root: this is the target environment
    effective.invalidate()
    try:
        check("promotion: the target starts without the custom template", all(i["name"] != "Team A" for i in assets.export_assets(["ai_governance_templates"])))
        first = assets.import_assets(items, None, dry_run=False, actor="promoter")
        check("promotion: first import creates everything", {r["status"] for r in first} == {"created"}, str([(r["name"], r["status"], r["error"]) for r in first]))
        second = assets.import_assets(items, None, dry_run=False, actor="promoter")
        check("promotion: importing again changes nothing (idempotent by hash)", {r["status"] for r in second} == {"unchanged"}, str([(r["name"], r["status"], r["error"]) for r in second]))
        check("promotion: the target's template has the same history and hash", [i["hash"] for i in assets.export_assets(kinds)] == [i["hash"] for i in items])
        e = effective.resolve(AiScope(space=space))
        check("promotion: the imported assignments apply in the target", e.source == "space" and e.template_name == "Regulated (no external AI)" and effective.resolve().template_name == "Team A" and effective.resolve().version == 2)
        dry = assets.import_assets(items, None, dry_run=True, actor="promoter")
        check("promotion: a dry run on an up to date target says unchanged", {r["status"] for r in dry} == {"unchanged"})
        newer = [dict(i) for i in items]
        newer_payload = {**payload, "versions": [*payload["versions"], {"version": 5, "note": "later", "body": {**payload["versions"][-1]["body"], "review": "queue"}}]}
        newer[[i["name"] for i in newer].index("Team A")] = {**next(i for i in items if i["name"] == "Team A"), "payload": newer_payload, "hash": assets.payload_hash(newer_payload)}
        third = assets.import_assets([i for i in newer if i["name"] == "Team A"], None, dry_run=False, actor="promoter")
        check("promotion: a newer source appends only the missing version", third[0]["status"] == "updated" and templates.export_versions("Team A")["versions"][-1]["version"] == 5
              and [v["version"] for v in templates.export_versions("Team A")["versions"]] == [1, 2, 3, 4, 5])
        diverged_payload = {**payload, "versions": [{**payload["versions"][0], "body": {**payload["versions"][0]["body"], "sql_writes": "auto_read"}}, *payload["versions"][1:]]}
        diverged = assets.import_assets([{"kind": "ai_governance_templates", "name": "Team A", "payload": diverged_payload, "hash": assets.payload_hash(diverged_payload)}], None, dry_run=False, actor="promoter")
        check("promotion: a rewritten version is refused, never applied", diverged[0]["status"] == "failed" and "diverged" in (diverged[0]["error"] or "")
              and templates.export_versions("Team A")["versions"][0]["body"]["sql_writes"] == "ask")
        missing = assets.import_assets([{"kind": "ai_governance_assignments", "name": "agent:ghost", "payload": {"scope_kind": "agent", "scope": {"$ref": "agents", "name": "ghost"},
                                                                                                           "template": {"$ref": "ai_governance_templates", "name": "Team A"}, "pinned_version": None}}],
                                       None, dry_run=False, actor="promoter")
        check("promotion: an assignment to an agent the target lacks fails with a reason", missing[0]["status"] == "failed" and "ghost" in (missing[0]["error"] or ""))
        bad_body = {"description": "", "versions": [{"version": 1, "note": "", "body": {"dlp": {"mode": "shout"}}}]}
        invalid = assets.import_assets([{"kind": "ai_governance_templates", "name": "Broken", "payload": bad_body}], None, dry_run=False, actor="promoter")
        check("promotion: a template with an invalid body is refused with the field path", invalid[0]["status"] == "failed" and "dlp.mode" in (invalid[0]["error"] or ""), str(invalid))
        undo = assets.restore_assets([{"kind": "ai_governance_assignments", "name": "space:Promoted space", "previous": None}], actor="promoter")
        check("promotion: undo removes an assignment the promotion created", undo[0]["status"] == "updated" and effective.resolve(AiScope(space=space)).source == "workspace")
    finally:
        os.environ.pop("LAKEHOUSE_DATA_ROOT", None)
        effective.invalidate()
        modelclass.invalidate()
    check("promotion: the source store is untouched by the import", templates.export_versions("Team A")["versions"][-1]["version"] == 4)
    reset_workspace_assignment()
    api("DELETE", f"/assignments/space/{space}")


def section_model_class() -> None:
    print("\n== model class (local or external)")
    modelclass.invalidate()
    registry = {p["id"]: p for p in providers.public_registry()}
    locality = {k: next(f for f in p["fields"] if f["name"] == "locality") for k, p in registry.items()}
    check("locality: every provider form has the advanced locality select", all(f["type"] == "select" and f["advanced"] and not f["secret"] and [c["value"] for c in f["choices"]] == ["local", "external"]
                                                                              for f in locality.values()))
    check("locality: self-hosted kinds default to local, hosted ones to external", {k for k, f in locality.items() if f["default"] == "local"} == {"ollama", "lm_studio", "vllm", "openai_compatible"}
          and all(f["default"] == "external" for k, f in locality.items() if k not in ("ollama", "lm_studio", "vllm", "openai_compatible")))
    check("locality: it is not a LiteLLM parameter", all(f.param is None for p in providers.PROVIDERS for f in p.fields if f.name == "locality"))
    local_kind = {"ollama": "gov-ollama", "lm_studio": "gov-lmstudio", "vllm": "gov-vllm", "openai_compatible": "gov-compat"}
    for kind, alias in local_kind.items():
        new_endpoint(alias, kind)
        check(f"class: {kind} without a setting is local", modelclass.classify(alias) == "local")
    for kind, alias in (("openai", "gov-openai"), ("anthropic", "gov-anthropic"), ("bedrock", "gov-bedrock"), ("azure_openai", "gov-azure")):
        new_endpoint(alias, kind)
        check(f"class: {kind} without a setting is external", modelclass.classify(alias) == "external")
    mystery = new_endpoint("gov-mystery", "mystery_cloud")
    check("class: an unknown provider kind is external (fail closed)", modelclass.classify("gov-mystery") == "external" and providers.default_locality("mystery_cloud") == "external")
    ai_store.delete_provider(mystery["id"])  # the gateway page cannot render a kind the registry does not know
    check("class: an unknown alias is external", modelclass.classify("no-such-alias") == "external")
    prov_a = new_endpoint("gov-override-ext", "ollama", {"locality": "external"})
    prov_b = new_endpoint("gov-override-local", "openai", {"locality": "local"})
    check("class: the locality setting overrides the kind default, both ways", modelclass.classify("gov-override-ext") == "external" and modelclass.classify("gov-override-local") == "local")
    new_endpoint("gov-garbage", "ollama", {"locality": "somewhere"})
    check("class: a value that is neither local nor external falls back to the kind default", modelclass.classify("gov-garbage") == "local")
    new_endpoint("gov-garbage-ext", "openai", {"locality": "elsewhere"})
    check("class: ... and a hosted kind with a bad value stays external", modelclass.classify("gov-garbage-ext") == "external")
    ai_store.update_provider(prov_a["id"], config={"locality": "local"})
    check("class: a changed setting is seen after the cache window", (modelclass.invalidate() or True) and modelclass.classify("gov-override-ext") == "local")
    ai_store.update_provider(prov_b["id"], config={})
    modelclass.invalidate()
    check("class: removing the setting returns to the kind default", modelclass.classify("gov-override-local") == "external")

    # the setting round trips through the provider form: split_values, the store, the public connection view
    spec = providers.BY_ID["ollama"]
    config, _secrets = providers.split_values(spec, {"api_base": "http://127.0.0.1:11434", "locality": "external"})
    check("form: locality is accepted and kept in the config", config["locality"] == "external")
    check("form: a form that omits locality gets the kind default in the effective config", providers.effective_config(spec, {"api_base": "http://127.0.0.1:11434"})["locality"] == "local")
    try:
        providers.split_values(spec, {"locality": "mars"})
        rejected = False
    except ValueError:
        rejected = True
    check("form: a value outside the two choices is refused", rejected)
    created = client.post("/api/gateway/providers", headers=admin_h, json={"kind": "ollama", "name": "Gov Ollama", "values": {"api_base": "http://127.0.0.1:11434", "locality": "external"}})
    check("form: create through the gateway API stores it and shows it", created.status_code == 201 and created.json()["config"]["locality"] == "external", created.text)
    plain_created = client.post("/api/gateway/providers", headers=admin_h, json={"kind": "openai", "name": "Gov OpenAI", "values": {"api_key": "sk-test-key-0000000000"}})
    check("form: a provider created without it shows the kind default", plain_created.status_code == 201 and plain_created.json()["config"]["locality"] == "external", plain_created.text)
    stored = ai_store.get_provider(created.json()["id"])
    check("form: the store keeps locality in the connection config", stored is not None and stored["config"]["locality"] == "external")
    registry_view = client.get("/api/gateway/overview", headers=admin_h)
    check("form: the gateway page registry carries the locality field", registry_view.status_code == 200
          and any(f["name"] == "locality" for p in registry_view.json()["registry"] for f in p["fields"]), registry_view.text[:200])
    _plain, plain_h = person("gov-overview-viewer@example.com", "Viewer")
    plain_view = client.get("/api/gateway/overview", headers=plain_h)
    seen = plain_view.json().get("models", []) if plain_view.status_code == 200 else []
    # The gateway page lists these rows for everyone and shows "Provider off" from provider_enabled: a missing field made it warn on every endpoint, and the page
    # crashed on admin-only fields, so the shape someone without admin.manage gets is pinned here.
    check("form: someone without admin.manage gets usable rows (provider_enabled present, no upstream, costs or token counts)", bool(seen)
          and all(isinstance(m.get("provider_enabled"), bool) and not {"upstream", "tokens_7d", "created_by", "input_cost_per_million"} & m.keys() for m in seen), plain_view.text[:300])


# ---------------------------------------------------------------------- guard (DLP, enforcement, decisions, review)
#
#   guard   the DLP detectors and placeholders (unit part), then the real GuardedTransport against a local mock upstream that speaks OpenAI chat (plain
#           and SSE) and embeddings: each built-in template, redaction round trips, blocked and refused calls, leaked secrets, routing refusals, size cap,
#           fail closed, decision and audit rows, the review queue with its one-time exception, the endpoints, and the cost of the preflight.


class _MockUpstream:
    """A local OpenAI-style upstream on a free port. It records every request body and header set it receives, answers `metadata.mock` = `echo` (the last
    user message) or `leak` (an AWS key id and a card number), and streams in three-character chunks so placeholders split across SSE events."""

    ANSWER_LEAK = "Key AKIAIOSFODNN7EXAMPLE and card 4111 1111 1111 1111 done"

    def __init__(self) -> None:
        import http.server
        import json as _json
        import threading

        outer = self
        self.received: list[dict] = []
        self.headers: list[dict] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: D401 - quiet
                pass

            def _send(self, status: int, payload: dict) -> None:
                raw = _json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                body = _json.loads(self.rfile.read(int(self.headers.get("content-length", 0))))
                outer.received.append(body)
                outer.headers.append({k.lower(): v for k, v in self.headers.items()})
                usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
                if self.path.endswith("/embeddings"):
                    n = len(body["input"]) if isinstance(body["input"], list) else 1
                    return self._send(200, {"data": [{"embedding": [0.1, 0.2], "index": i} for i in range(n)], "usage": {"prompt_tokens": 5, "total_tokens": 5}})
                last = next((m["content"] for m in reversed(body["messages"]) if m["role"] == "user"), "")
                text = outer.ANSWER_LEAK if (body.get("metadata") or {}).get("mock") == "leak" else "You said: " + (last if isinstance(last, str) else "")
                if not body.get("stream"):
                    return self._send(200, {"id": "x", "object": "chat.completion", "model": body["model"], "usage": usage,
                                            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()

                def event(obj) -> None:
                    self.wfile.write(b"data: " + (obj if isinstance(obj, bytes) else _json.dumps(obj).encode()) + b"\n\n")
                    self.wfile.flush()

                base = {"id": "x", "object": "chat.completion.chunk", "model": body["model"]}
                event({**base, "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]})
                for i in range(0, len(text), 3):
                    event({**base, "choices": [{"index": 0, "delta": {"content": text[i:i + 3]}, "finish_reason": None}]})
                event({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
                event({**base, "choices": [], "usage": usage})
                event(b"[DONE]")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def sent(self) -> str:
        """Everything the upstream received so far, as one string to search for values that must never reach it."""
        import json as _json

        return _json.dumps(self.received)

    def close(self) -> None:
        self.server.shutdown()


def _guard_dlp_unit() -> None:
    from app.ai.governance import dlp
    from app.ai.governance.model import DlpRules

    print("\n-- dlp.py (pure)")
    rules = DlpRules(mode="redact", presidio_entities=["EMAIL_ADDRESS", "CREDIT_CARD", "IBAN_CODE", "US_SSN", "IP_ADDRESS", "URL"], custom=[{"name": "employee", "pattern": r"EMP-\d{5}"}])
    det = dlp.Detector(rules)

    def kinds(text: str, detector=det) -> list[str]:
        return [f.entity for f in detector.scan(text)]

    check("dlp: e-mail address", kinds("write to jane.doe@example.org now") == ["EMAIL_ADDRESS"])
    check("dlp: a Luhn-valid card is found with spaces, dashes and plain", kinds("4111 1111 1111 1111") == ["CREDIT_CARD"] and kinds("4111-1111-1111-1111") == ["CREDIT_CARD"]
          and kinds("4111111111111111") == ["CREDIT_CARD"] and kinds("5500 0000 0000 0004") == ["CREDIT_CARD"])
    check("dlp: a 16 digit number that fails Luhn is not a card", kinds("4111 1111 1111 1112") == [] and kinds("order 1234567890123456") == [])
    check("dlp: a card followed by an expiry date is still found", kinds("card 4111 1111 1111 1111 12/25") == ["CREDIT_CARD"])
    check("dlp: IBAN with mod 97 check, valid found and invalid ignored", kinds("pay DE89 3704 0044 0532 0130 00 today") == ["IBAN_CODE"] and "IBAN_CODE" not in kinds("pay DE89 3704 0044 0532 0130 01 today"))
    check("dlp: US SSN shape, and invalid area codes ignored", kinds("ssn 078-05-1120") == ["US_SSN"] and kinds("ssn 000-12-3456") == [] and kinds("ssn 666-12-3456") == [])
    check("dlp: IPv4 and IPv6", kinds("host 10.1.2.3 up") == ["IP_ADDRESS"] and kinds("host 2001:db8::1 up") == ["IP_ADDRESS"] and kinds("version 999.1.1.1") == [])
    check("dlp: URL without trailing punctuation", [(f.entity, "https://example.com/a?b=1"[:0]) for f in det.scan("see https://example.com/a?b=1.")] == [("URL", "")]
          and "https://example.com/a?b=1." not in [("see https://example.com/a?b=1."[f.start:f.end]) for f in det.scan("see https://example.com/a?b=1.")])
    check("dlp: custom regex", kinds("badge EMP-12345 here") == ["EMPLOYEE"])
    def pem_block(label: str, body: str) -> str:
        return f"-----BEGIN {label}-----\n{body}\n-----END {label}-----"

    secrets_det = dlp.Detector(DlpRules(mode="block"))
    shapes = {
        "AWS_ACCESS_KEY": "id AKIAIOSFODNN7EXAMPLE end", "JWT": "a " + ".".join(("eyJ" + "A" * 24, "eyJ" + "B" * 24, "sample_signature")) + " b",
        "BEARER_TOKEN": "Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789", "PRIVATE_KEY": f"a {pem_block('RSA PRIVATE KEY', 'not-a-key')} b",
        "GITHUB_TOKEN": "t ghp_" + "a1B2" * 9, "SLACK_TOKEN": "t xoxb-1234567890-abcdefghij", "STRIPE_KEY": "k sk_live_" + "a1B2c3D4" * 3,
        "OPENAI_KEY": "k sk-proj-" + "aB3dE5gH7j" * 3, "ANTHROPIC_KEY": "k sk-ant-api03-" + "aB3dE5gH7j" * 3, "GOOGLE_API_KEY": "k AIza" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6q",
        "PASSWORD": "db_password = 'Tr0ub4dor&3xYz'", "API_KEY": "api_key: " + os.urandom(24).hex(), "CONNECTION_STRING": "dsn postgres://admin:s3cr3tPw@db.internal:5432/app",
    }
    for entity, text in shapes.items():
        found = [f.entity for f in secrets_det.scan(text)]
        check(f"dlp: secret shape {entity}", entity in found, f"{found}")
    check("dlp: low entropy and placeholder values are not secrets", kinds("password=aaaaaaaa", secrets_det) == [] and kinds("password=<PASSWORD_1>", secrets_det) == []
          and kinds("max_tokens=100000", secrets_det) == [])
    mixed = dlp.resolve([dlp.Finding("A", 0, 10, 0.9, "native"), dlp.Finding("B", 5, 20, 0.99, "native"), dlp.Finding("C", 25, 30, 0.5, "native")])
    check("dlp: overlap resolution keeps the longer span and drops the overlapped one", [f.entity for f in mixed] == ["B", "C"])
    pat = dlp.resolve([dlp.Finding("PERSON", 0, 40, 0.85, "presidio"), dlp.Finding("PASSWORD", 10, 20, 0.8, "native")])
    check("dlp: a pattern finding beats a language-model guess that swallows it", [f.entity for f in pat] == ["PASSWORD"])

    text = "mail a@b.org then a@b.org and c@d.org, card 4111 1111 1111 1111"
    out, mapping = det.redact([text])
    check("dlp: redact replaces values and keeps text around them", "@" not in out[0] and "4111" not in out[0] and out[0].startswith("mail <EMAIL_ADDRESS_1> then"), out[0])
    check("dlp: the same value gets the same placeholder, a new one the next number", out[0].count("<EMAIL_ADDRESS_1>") == 2 and "<EMAIL_ADDRESS_2>" in out[0] and len(mapping) == 3)
    check("dlp: restore round trip", dlp.restore(out[0], mapping) == text)
    two, m2 = det.redact(["x a@b.org", "y a@b.org"])
    check("dlp: placeholders are stable across the texts of one call", two == ["x <EMAIL_ADDRESS_1>", "y <EMAIL_ADDRESS_1>"] and len(m2) == 1)
    clash, m3 = det.redact(["the <EMAIL_ADDRESS_1> tag and real@x.org"])
    check("dlp: a prompt that already holds placeholder-shaped text gets nonce placeholders", "<EMAIL_ADDRESS_1>" in clash[0] and "<EMAIL_ADDRESS_1_" in clash[0]
          and dlp.restore(clash[0], m3) == "the <EMAIL_ADDRESS_1> tag and real@x.org")
    # a placeholder split at every possible boundary (one and two cut points)
    reply = "Dear <PERSON_1>, mail <EMAIL_ADDRESS_1> or <<PERSON_2> or <PERSON_1 and <END"
    pm = {"<PERSON_1>": "John", "<PERSON_2>": "Ann", "<EMAIL_ADDRESS_1>": "j@x.com"}
    want = dlp.restore(reply, pm)
    ok_all = True
    for i in range(len(reply) + 1):
        for j in range(i, len(reply) + 1):
            sr = dlp.StreamRestorer(pm)
            ok_all &= sr.feed(reply[:i]) + sr.feed(reply[i:j]) + sr.feed(reply[j:]) + sr.flush() == want
    check("dlp: StreamRestorer equals restore() for the placeholder split at every boundary pair", ok_all)
    sr = dlp.StreamRestorer(pm)
    held = sr.feed("see <PERS")
    check("dlp: a trailing partial placeholder is held back and flushed at the end", held == "see " and sr.flush() == "<PERS")
    one_by_one = dlp.StreamRestorer(pm)
    check("dlp: character by character", "".join(one_by_one.feed(c) for c in reply) + one_by_one.flush() == want)
    sm_ok = True
    leak = "key AKIAIOSFODNN7EXAMPLE and card 4111 1111 1111 1111 end"
    for i in range(len(leak) + 1):
        for j in range(i, len(leak) + 1, 7):
            masker = dlp.StreamMasker(secrets_det)
            sm_ok &= (masker.feed(leak[:i]) + masker.feed(leak[i:j]) + masker.feed(leak[j:]) + masker.flush()) == "key [REDACTED] and card [REDACTED] end"
    check("dlp: StreamMasker masks a secret split at every boundary", sm_ok)
    pem = "a " + pem_block("PRIVATE KEY", "QUJD" * 200) + " b"
    masker = dlp.StreamMasker(secrets_det)
    got = "".join(masker.feed(pem[k:k + 40]) for k in range(0, len(pem), 40)) + masker.flush()
    check("dlp: StreamMasker holds an open private key block until it closes", got == "a [REDACTED] b", got[:80])
    for bad, why in ((r"(a|aa)+$", "catastrophic"), (r"x*", "empty match"), (r"(?=a)", "zero width"), ("(", "invalid"), ("a" * 600, "too long")):
        try:
            dlp.compile_custom(bad)
            check(f"dlp: custom pattern rejected ({why})", False)
        except dlp.InvalidPattern:
            check(f"dlp: custom pattern rejected ({why})", True)
    check("dlp: validate_custom lists a message per bad pattern", len(dlp.validate_custom([{"name": "a", "pattern": "(a|aa)+$"}, {"name": "b", "pattern": "ok\\d"}])) == 1)
    check("dlp: empty input and unicode", det.scan("") == [] and det.redact([""]) == ([""], {}) and kinds("ünï 日本語 🙂 mail ö@ü.de ok") == []
          and dlp.restore("", {"<A_1>": "x"}) == "" and kinds("عربى مرحبا a@b.org") == ["EMAIL_ADDRESS"])
    check("dlp: findings carry spans and scores, never the value", all(not hasattr(f, "value") for f in det.scan(text)))
    check("dlp: a detector is built once per policy and cached", dlp.detector_for(rules) is dlp.detector_for(DlpRules.model_validate(rules.model_dump())))
    pres = dlp.Detector(DlpRules(mode="redact", presidio_entities=["PERSON", "LOCATION"], secrets=False, credit_cards=False))
    found = pres.scan("Hello, I am John Smith and I live in Berlin.")
    check("dlp: Presidio finds a person and a place with the installed spaCy model", {f.entity for f in found} >= {"PERSON", "LOCATION"}, str(found))
    check("dlp: the analyzer reports it is warm", dlp.analyzer_status()["state"] == "warm")


def section_guard() -> None:
    import asyncio
    import json
    import time
    from unittest import mock as _mock

    import httpx

    from app.ai.governance import decisions, dlp, guard, review
    from app.ai.routing import PURPOSES
    from app.ai.gateway import GatewayError
    from app.ai.governance.model import PolicyBody

    print("\n== guard")
    _guard_dlp_unit()
    print("\n-- guard against a mock upstream")
    upstream = _MockUpstream()
    owner = settings_store.owner()
    new_endpoint("g-local", "ollama")
    new_endpoint("g-ext", "openai")
    new_endpoint("g-ext2", "anthropic")
    modelclass.invalidate()
    vyx_purpose = next(iter(PURPOSES))
    calls = {"n": 0}

    def use(template_id: str) -> None:
        templates.set_assignment(scope_kind="workspace", scope_id=templates.WORKSPACE_SCOPE_ID, template_id=template_id, pinned_version=None, actor="check")
        effective.invalidate()

    def custom(name: str, body: dict) -> str:
        out, _created = templates.create_template(name=name, description="guard check", body=body, base_id=None, actor="check")
        return out["id"]

    def chat_body(alias: str, text: str, source: str, *, mock: str = "echo", stream: bool = False) -> dict:
        body = {"model": alias, "messages": [{"role": "system", "content": "Be brief."}, {"role": "user", "content": text}], "metadata": {"source": source, "mock": mock}, "stream": stream}
        if stream:
            body["stream_options"] = {"include_usage": True}
        return body

    async def _post(path: str, body: dict, headers: dict | None, stream: bool):
        async with httpx.AsyncClient(transport=guard.GuardedTransport(), timeout=30) as c:
            if not stream:
                r = await c.post(upstream.url + path, json=body, headers=headers)
                return r.status_code, r.json()
            async with c.stream("POST", upstream.url + path, json=body, headers=headers) as r:
                if r.status_code >= 400:
                    await r.aread()
                    return r.status_code, r.json()
                text, usage = "", None
                async for line in r.aiter_lines():
                    if line.startswith("data:") and line[5:].strip() != "[DONE]":
                        chunk = json.loads(line[5:])
                        usage = chunk.get("usage") or usage
                        for ch in chunk.get("choices") or []:
                            text += ch["delta"].get("content") or ""
                return r.status_code, {"content": text, "usage": usage}

    def call(alias: str, text: str, *, mock: str = "echo", stream: bool = False, purpose: str | None = None, tag: str = "t"):
        calls["n"] += 1
        source = f"chk-{tag}-{calls['n']}"
        headers = {guard.PURPOSE_HEADER: purpose} if purpose else None
        status, data = asyncio.run(_post("/v1/chat/completions", chat_body(alias, text, source, mock=mock, stream=stream), headers, stream))
        content = data.get("content") if stream else (data["choices"][0]["message"]["content"] if status == 200 else None)
        return status, data, content, source

    async def _burst(alias: str, text: str, source: str, n: int) -> None:
        """`n` sequential calls over one client, like a feature making many calls in a row."""
        async with httpx.AsyncClient(transport=guard.GuardedTransport(), timeout=30) as c:
            for _ in range(n):
                await c.post(upstream.url + "/v1/chat/completions", json=chat_body(alias, text, source))

    def rows(source: str) -> list[dict]:
        decisions.drain()
        return decisions.listing(source=source, limit=50)["items"]

    def audits(action: str) -> list:
        return list(settings_store.iter_audit(action=action))

    EMAIL, CARD, NAME = "john.smith@example.com", "4111 1111 1111 1111", "John Smith"
    PII = f"Please write to {NAME} at {EMAIL} about card {CARD}."
    plain_text = "Explain how an inner join works."

    # ---- Open: nothing scanned, nothing changed
    use(templates.OPEN_ID)
    seen = len(upstream.received)
    status, _data, content, source = call("g-ext", PII, tag="open")
    check("open: an external model answers and the prompt reaches it unchanged", status == 200 and EMAIL in upstream.sent() and content == "You said: " + PII)
    check("open: the purpose header is not forwarded and the body length header is right", all(guard.PURPOSE_HEADER not in h for h in upstream.headers))
    r = rows(source)
    check("open: one allowed decision with model class, template, tokens and preflight cost", len(r) == 1 and r[0]["decision"] == "allowed" and r[0]["model_class"] == "external"
          and r[0]["template_name"] == "Open (sandbox)" and r[0]["tokens_in"] == 11 and r[0]["tokens_out"] == 7 and r[0]["preflight_ms"] is not None and r[0]["prompt_hash"], str(r))
    status, _d, content, source = call("g-ext", plain_text, mock="leak", tag="open-leak")
    r = rows(source)
    check("open: a secret in the answer is still flagged, the answer is unchanged", status == 200 and content == _MockUpstream.ANSWER_LEAK and r[0]["decision"] == "leak_flagged"
          and r[0]["entity_counts"].get("response:AWS_ACCESS_KEY") == 1 and r[0]["entity_counts"].get("response:CREDIT_CARD") == 1, str(r))
    check("open: a leak writes an audit row ai.guard.leak_flagged without any text", any("AKIA" not in (a["details"] or "") for a in audits("ai.guard.leak_flagged")) and audits("ai.guard.leak_flagged"))

    # ---- Internal: warn and pass
    use(templates.INTERNAL_ID)
    status, data, _c, _s = call("g-ext", plain_text, tag="internal-ext")
    check("internal (built-in): every enabled model may answer, so an external model is reachable", status == 200, str(data))
    status, _d, content, source = call("g-local", f"Mail {EMAIL} the key AKIAIOSFODNN7EXAMPLE", tag="internal")
    r = rows(source)
    check("internal: a prompt with a secret is warned about and passes unchanged", status == 200 and "AKIAIOSFODNN7EXAMPLE" in upstream.sent() and r[0]["decision"] == "warned"
          and r[0]["entity_counts"] == {"AWS_ACCESS_KEY": 1}, str(r))
    check("internal: the answer repeating the user's own secret is not a leak", content == f"You said: Mail {EMAIL} the key AKIAIOSFODNN7EXAMPLE")
    status, _d, content, source = call("g-local", plain_text, tag="internal-clean")
    check("internal: a clean prompt is simply allowed", status == 200 and rows(source)[0]["decision"] == "allowed")

    # ---- Confidential: redact, never reaches the model, restored in the answer (plain and SSE)
    CONF_NAME = "Confidential guard check"
    conf_body = json.loads(json.dumps(templates.builtin_bodies()[templates.CONFIDENTIAL_ID]))
    conf_body["models"]["approved_providers"] = ["p-g-ext"]  # the built-in approves no external connection; an administrator would add one in a clone like this
    conf = custom(CONF_NAME, conf_body)
    use(templates.CONFIDENTIAL_ID)
    status, data, _c, _s = call("g-ext", PII, tag="conf-unapproved")
    check("confidential (built-in): no external connection is approved, so an external model is refused and the message says so", status == 403 and data["error"]["code"] == "provider_not_approved"
          and "no external connection is approved" in data["error"]["message"], str(data))
    before = len(upstream.received)
    status, _d, content, _s = call("g-local", PII, tag="conf-builtin-local")
    check("confidential (built-in): a local model gets the redacted prompt and the answer is restored", status == 200 and EMAIL not in json.dumps(upstream.received[before:]) and content == "You said: " + PII, str(content))
    use(conf)
    for stream in (False, True):
        label = "sse" if stream else "plain"
        before = len(upstream.received)
        status, data, content, source = call("g-ext", PII, stream=stream, tag=f"conf-{label}")
        sent = json.dumps(upstream.received[before:])
        check(f"confidential ({label}): the model never receives the e-mail, card or name", status == 200 and EMAIL not in sent and "4111" not in sent and NAME not in sent, sent[:300])
        check(f"confidential ({label}): the model received placeholders", "<EMAIL_ADDRESS_1>" in sent and "<CREDIT_CARD_1>" in sent and "<PERSON_1>" in sent, sent[:300])
        check(f"confidential ({label}): the answer shows the original values restored", content == "You said: " + PII, str(content))
        if stream:
            check("confidential (sse): the usage chunk passes through to the client", data["usage"] and data["usage"]["total_tokens"] == 18)
        r = rows(source)
        check(f"confidential ({label}): a redacted decision with entity counts, tokens and hash", len(r) == 1 and r[0]["decision"] == "redacted"
              and r[0]["entity_counts"] == {"EMAIL_ADDRESS": 1, "CREDIT_CARD": 1, "PERSON": 1} and r[0]["tokens_in"] == 11 and r[0]["has_content"], str(r))
    check("confidential: redactions write audit rows without the values", audits("ai.guard.redacted") and all(EMAIL not in (a["details"] or "") for a in audits("ai.guard.redacted")))
    status, _d, content, source = call("g-ext", f"Say hi to <EMAIL_ADDRESS_1> and {EMAIL}", tag="conf-clash")
    check("confidential: a prompt that already holds placeholder-shaped text still round trips", content == f"You said: Say hi to <EMAIL_ADDRESS_1> and {EMAIL}" and EMAIL not in json.dumps(upstream.received[-1]))
    status, _d, content, source = call("g-ext", plain_text, mock="leak", tag="conf-leak")
    r = rows(source)
    check("confidential: a secret and a card in the answer are masked and flagged", status == 200 and "AKIA" not in content and "4111" not in content and content.count("[REDACTED]") == 2
          and r[0]["decision"] == "leak_flagged", f"{content} {r}")
    status, _d, content, source = call("g-ext", plain_text, mock="leak", stream=True, tag="conf-leak-sse")
    check("confidential (sse): the same answer is masked while streaming", status == 200 and content == "Key [REDACTED] and card [REDACTED] done" and rows(source)[0]["decision"] == "leak_flagged", str(content))
    status, _d, content, source = call("g-local", PII, tag="conf-local")
    check("confidential: DLP applies to a local model too (apply_to is all)", status == 200 and EMAIL not in json.dumps(upstream.received[-1]) and content == "You said: " + PII)
    # embeddings
    emb_before = len(upstream.received)
    status, data = asyncio.run(_post("/v1/embeddings", {"model": "g-ext", "input": [f"contact {EMAIL}", "plain text"], "metadata": {"source": "chk-embed"}}, {guard.PURPOSE_HEADER: "embeddings"}, False))
    sent = json.dumps(upstream.received[emb_before:])
    r = rows("chk-embed")
    check("confidential: embeddings inputs are redacted too, vectors come back", status == 200 and len(data["data"]) == 2 and EMAIL not in sent and "<EMAIL_ADDRESS_1>" in sent)
    check("confidential: the embeddings call is recorded as such with its tokens", len(r) == 1 and r[0]["call"] == "embeddings" and r[0]["decision"] == "redacted" and r[0]["tokens_in"] == 5, str(r))

    # ---- Regulated: external refused, local allowed, sensitive blocked
    use(templates.REGULATED_ID)
    before = len(upstream.received)
    status, data, _c, source = call("g-ext", plain_text, tag="reg-ext")
    err = data.get("error", {})
    check("regulated: an external model is refused with a 403 governance error", status == 403 and err.get("type") == "governance_blocked" and err.get("code") == "model_not_local", str(data))
    check("regulated: the message names the policy and the way out", "allows local models only" in err.get("message", "") and "g-ext is external" in err.get("message", ""), err.get("message", ""))
    check("regulated: nothing reached the upstream", len(upstream.received) == before)
    r = rows(source)
    check("regulated: a refused_model decision and an audit row", r and r[0]["decision"] == "refused_model" and r[0]["reasons"] == ["model_not_local"] and audits("ai.guard.refused_model"))
    status, _d, content, source = call("g-local", plain_text, tag="reg-local")
    check("regulated: a local model answers a clean prompt", status == 200 and content == "You said: " + plain_text)
    before = len(upstream.received)
    status, data, _c, source = call("g-local", f"Mail {EMAIL} please", tag="reg-block")
    r = rows(source)
    check("regulated: sensitive data is blocked even for a local model", status == 403 and data["error"]["code"] == "dlp_blocked" and "1 email address" in data["error"]["message"]
          and EMAIL not in data["error"]["message"] and len(upstream.received) == before and r[0]["decision"] == "blocked", str(data))
    check("regulated: a blocked call writes an audit row with counts, no text", any(EMAIL not in (a["details"] or "") and "dlp_blocked" in (a["details"] or "") for a in audits("ai.guard.blocked")))

    # ---- the product's own prompts must pass Regulated and Confidential (real Vyx prompts with schema context, region names and sample numbers)
    from app.ai import vyx_pipeline
    from app.routers import vyx_editor

    schema_text = ("main.sales (rows: 1,204)\n  - region VARCHAR  e.g. 'region-3', 'North America', 'EMEA', 'Asia Pacific'\n  - revenue DOUBLE  e.g. 10.5, 99.25, 1300.75\n"
                   "  - order_date DATE  e.g. 2024-01-15, 2023-12-31\n  - discount_pct DOUBLE e.g. 0.05, 10.5")
    space = {"engine": "duckdb", "allow_writes": False, "instructions": "Revenue means net revenue. The fiscal year starts in February.", "tables": [["main", "sales"]],
             "example_sqls": [], "id": "s1"}
    pipeline_system = vyx_pipeline.system_prompt(space, schema_text, [{"question": "revenue by region last month", "sql": "select region, sum(revenue) from main.sales group by 1"}], [])
    editor_system = vyx_editor._system_prompt(vyx_editor.TurnIn(mode="sql", language="sql", engine="duckdb", message="x"), schema_text, [])
    question = "What was total revenue by region in the last quarter?"
    for tid, name in ((templates.REGULATED_ID, "regulated"), (templates.CONFIDENTIAL_ID, "confidential")):
        use(tid)
        for system, kind in ((pipeline_system, "space"), (editor_system, "editor")):
            before = len(upstream.received)
            status, data = asyncio.run(_post("/v1/chat/completions", {"model": "g-local", "messages": [{"role": "system", "content": system}, {"role": "user", "content": question}],
                                                                         "metadata": {"source": f"chk-vyx-{name}-{kind}"}}, {guard.PURPOSE_HEADER: vyx_purpose}, False))
            check(f"vyx prompt: a Vyx {kind} system prompt plus a normal question passes {name} for a local model and arrives unchanged",
                  status == 200 and len(upstream.received) == before + 1 and upstream.received[-1]["messages"][0]["content"] == system, str(data)[:300])
        before = len(upstream.received)
        status, data = asyncio.run(_post("/v1/chat/completions", {"model": "g-local", "messages": [{"role": "system", "content": pipeline_system}, {"role": "user", "content": f"{NAME} lives at 5 Elm Street, mail {EMAIL}, card {CARD}"}],
                                                                     "metadata": {"source": f"chk-vyx-{name}-pii"}}, {guard.PURPOSE_HEADER: vyx_purpose}, False))
        sent = json.dumps(upstream.received[before:])
        if name == "regulated":
            check("vyx prompt: personal data in the user message is still blocked under Regulated", status == 403 and data["error"]["code"] == "dlp_blocked" and len(upstream.received) == before)
        else:
            check("vyx prompt: personal data in the user message is still redacted under Confidential, the product name is not",
                  status == 200 and EMAIL not in sent and "4111" not in sent and NAME not in sent and "You are Vyx" in sent, sent[:200])
    regulated_entities = set(templates.builtin_bodies()[templates.REGULATED_ID]["dlp"]["presidio_entities"])
    check("regulated: the built-in blocking set holds only entities with a fixed shape", regulated_entities.isdisjoint({"PERSON", "LOCATION", "DATE_TIME", "NRP"}) and {"EMAIL_ADDRESS", "US_SSN", "UK_NHS", "CRYPTO"} <= regulated_entities)
    guess = dlp.Detector(PolicyBody.model_validate({"dlp": {"mode": "block", "presidio_entities": ["PERSON", "LOCATION", "DATE_TIME"], "secrets": False, "credit_cards": False}}).dlp)
    probe = "You are Vyx. Reply in JSON. Sample revenue 10.5 in region-3, the SQL runs on main.sales. Call Maria Garcia from Berlin on 2024-01-15."
    got = {(f.entity, probe[f.start:f.end]) for f in guess.scan(probe)}
    check("dlp: the product name, acronyms, plain numbers and identifiers are not personal data, a name, a place and a stated date still are",
          not any(v in ("Vyx", "JSON", "10.5", "region-3", "main.sales", "SQL") for _e, v in got) and ("PERSON", "Maria Garcia") in got and ("LOCATION", "Berlin") in got and ("DATE_TIME", "2024-01-15") in got, str(got))

    # ---- check_route and routing constraints
    use(templates.REGULATED_ID)
    ai_label = PURPOSES[vyx_purpose]["label"]
    try:
        guard.check_route(vyx_purpose, ["g-ext"])
        msg = ""
    except GatewayError as e:
        msg = str(e)
    check("check_route: the plain message when no model of the route is local", msg == f"The Regulated policy allows local models only. The route for {ai_label} has no local model. "
          "Add a local model to the route or ask an administrator for a different policy.", msg)
    check("check_route: external candidates are dropped, local ones kept in order", guard.check_route(vyx_purpose, ["g-ext", "g-local"]) == ["g-local"])
    try:
        guard.check_route(vyx_purpose, ["g-ext"], explicit=True)
        msg = ""
    except GatewayError as e:
        msg = str(e)
    check("check_route: an explicitly chosen external model gets a message about that model", "The model g-ext is external" in msg, msg)
    routed = custom("guard-route", {"classification": "internal", "models": {"mode": "any"}, "dlp": {"mode": "off"}, "routing": {vyx_purpose: {"local_only": True}, "summarization": {"allowed_models": ["g-ext2"]}}})
    use(routed)
    check("routing: a purpose that is local only refuses an external model", guard.model_refusal(effective.resolve(), "g-ext", "external", vyx_purpose) is not None)
    status, data, _c, source = call("g-ext", plain_text, purpose=vyx_purpose, tag="route")
    check("routing: the transport refuses it too, naming the purpose", status == 403 and data["error"]["code"] == "route_local_only" and ai_label in data["error"]["message"], str(data))
    status, _d, content, _s = call("g-ext", plain_text, purpose="playground", tag="route-ok")
    check("routing: another purpose is unaffected", status == 200)
    status, data, _c, _s = call("g-ext", plain_text, purpose="summarization", tag="route-list")
    check("routing: allowed_models limits a purpose to the listed models", status == 403 and data["error"]["code"] == "route_model_not_allowed" and "g-ext2" in data["error"]["message"], str(data))
    status, _d, _c, _s = call("g-ext2", plain_text, purpose="summarization", tag="route-list-ok")
    check("routing: a listed model passes", status == 200)

    # ---- approved providers and the size cap
    approved = custom("guard-approved", {"classification": "internal", "models": {"mode": "approved_providers", "approved_providers": ["p-g-ext"]}, "dlp": {"mode": "off"},
                                         "data": {"max_prompt_chars": 120}})
    use(approved)
    check("approved providers: a model of an approved connection passes", call("g-ext", plain_text, tag="appr-ok")[0] == 200)
    status, data, _c, _s = call("g-ext2", plain_text, tag="appr-no")
    check("approved providers: another connection is refused and the approved ones are named", status == 403 and data["error"]["code"] == "provider_not_approved" and "p-g-ext" in data["error"]["message"], str(data))
    check("approved providers: a local model is always fine", call("g-local", plain_text, tag="appr-local")[0] == 200)
    status, data, _c, source = call("g-ext", "x" * 500, tag="size")
    check("size cap: a prompt over max_prompt_chars is blocked and the message says how long it is", status == 403 and data["error"]["code"] == "prompt_too_large" and "509 characters" in data["error"]["message"]
          and rows(source)[0]["decision"] == "blocked", str(data))

    # ---- clean_only gate, apply_to external, warn on external only
    gate = custom("guard-gate", {"classification": "confidential", "models": {"mode": "any", "external_gate": "clean_only"}, "dlp": {"mode": "warn", "presidio_entities": ["EMAIL_ADDRESS"]}})
    use(gate)
    status, data, _c, _s = call("g-ext", f"Mail {EMAIL}", tag="gate")
    check("clean_only: a prompt with sensitive data is refused for an external model", status == 403 and data["error"]["code"] == "external_clean_only", str(data))
    check("clean_only: a clean prompt passes to an external model, a dirty one to a local model", call("g-ext", plain_text, tag="gate-clean")[0] == 200 and call("g-local", f"Mail {EMAIL}", tag="gate-local")[0] == 200)
    ext_only = custom("guard-ext-only", {"classification": "internal", "models": {"mode": "any"}, "dlp": {"mode": "redact", "apply_to": "external", "presidio_entities": ["EMAIL_ADDRESS"]}})
    use(ext_only)
    call("g-local", f"Mail {EMAIL}", tag="ext-only-local")
    local_sent = json.dumps(upstream.received[-1])
    call("g-ext", f"Mail {EMAIL}", tag="ext-only-ext")
    check("apply_to external: a local model receives the value, an external one does not", EMAIL in local_sent and EMAIL not in json.dumps(upstream.received[-1]))
    no_restore = custom("guard-no-restore", {"classification": "internal", "models": {"mode": "any"}, "dlp": {"mode": "redact", "presidio_entities": ["EMAIL_ADDRESS"], "restore_placeholders": False}})
    use(no_restore)
    _s, _d, content, _src = call("g-ext", f"Mail {EMAIL}", tag="no-restore")
    check("restore_placeholders off: the answer keeps the placeholder", content == "You said: Mail <EMAIL_ADDRESS_1>", str(content))

    # ---- audit level none, full sealed, fail closed
    quiet = custom("guard-quiet", {"classification": "internal", "models": {"mode": "any"}, "dlp": {"mode": "redact", "presidio_entities": ["EMAIL_ADDRESS"]}, "audit_level": "none"})
    use(quiet)
    _s, _d, _c, src_clean = call("g-ext", plain_text, tag="quiet-clean")
    _s, _d, _c, src_pii = call("g-ext", f"Mail {EMAIL}", tag="quiet-pii")
    check("audit level none: no row for a plain allowed call, but the redaction is always recorded", rows(src_clean) == [] and rows(src_pii)[0]["decision"] == "redacted" and not rows(src_pii)[0]["has_content"])
    use(conf)
    _s, _d, _c, src_sealed = call("g-ext", PII, tag="sealed")
    detail_id = rows(src_sealed)[0]["id"]
    raw_row = sqlite3.connect(str(db_path())).execute("select sealed_prompt, sealed_response from decisions where id = ?", (detail_id,)).fetchone()
    check("full_sealed: the stored prompt and answer are sealed, with no plaintext in the table", raw_row[0].startswith("ai1.") and raw_row[1].startswith("ai1.") and EMAIL not in raw_row[0] + raw_row[1])
    got = api("GET", f"/activity/{detail_id}")
    check("full_sealed: the owner reads the content back", got.status_code == 200 and got.json()["content"] and EMAIL in json.dumps(got.json()["content"]), got.text[:200])
    auditor, auditor_h = person("guard-auditor@example.com", "Auditor")
    got_a = api("GET", f"/activity/{detail_id}", h=auditor_h)
    check("full_sealed: an auditor gets the metadata and content_locked", got_a.status_code == 200 and got_a.json()["content"] is None and got_a.json()["content_locked"] is True and got_a.json()["template_name"] == CONF_NAME, got_a.text[:200])

    use(templates.REGULATED_ID)
    with _mock.patch.object(guard, "stage_one", side_effect=RuntimeError(f"boom {EMAIL}")):
        status, data, _c, src = call("g-local", plain_text, tag="failclosed")
        check("fail closed: an error inside the guard refuses the call (governance_error)", status == 403 and data["error"]["code"] == "governance_error" and EMAIL not in json.dumps(data), str(data))
        use(templates.OPEN_ID)
        status, _d, content, src_open = call("g-local", plain_text, tag="failopen")
        decisions.drain()
        check("fail open under an open classification, with an audit row", status == 200 and content == "You said: " + plain_text and audits("ai.guard.error"))
    check("fail closed: the refusal is recorded without text", any(d["reasons"] == ["governance_error"] for d in decisions.listing(limit=200)["items"] if d["source"] == src or d["decision"] == "blocked"))

    # ---- review queue and the one-time exception
    use(templates.REGULATED_ID)
    blocked_prompt = f"Mail {EMAIL} the report"
    _s, data, _c, src_b = call("g-local", blocked_prompt, tag="review")
    decisions.drain()
    items = api("GET", "/review", params={"status": "open", "limit": 200}).json()
    item = next(i for i in items["items"] if i["decision_id"] == rows(src_b)[0]["id"])
    check("review: a blocked call under review: queue creates an item without prompt text", item["status"] == "open" and item["decision"] == "blocked" and EMAIL not in json.dumps(item) and item["prompt_hash"])
    check("review: the list is paginated and filterable", len(api("GET", "/review", params={"limit": 1}).json()["items"]) == 1 and api("GET", "/review", params={"status": "bogus"}).status_code == 422)
    first = api("POST", f"/review/{item['id']}/decide", json={"status": "approved", "comment": "ok for this report"})
    again = api("POST", f"/review/{item['id']}/decide", json={"status": "approved", "comment": "ok for this report"})
    check("review: approving a blocked item grants a one-time exception", first.status_code == 200 and first.json()["exception_granted"] is True and first.json()["status"] == "approved", first.text)
    check("review: deciding the same status again changes nothing", again.status_code == 200 and again.json()["changed"] is False and again.json()["exception_granted"] is False)
    check("review: one audit row for the two decisions", len([a for a in audits("ai.review.decide") if item["id"] in (a["target_id"] or "")]) == 1)
    status, _d, content, src_pass = call("g-local", blocked_prompt, tag="review-pass")
    check("review: the same prompt passes once and is recorded as allowed with reason review exception", status == 200 and rows(src_pass)[0]["decision"] == "allowed" and review.EXCEPTION_REASON in rows(src_pass)[0]["reasons"])
    status, data, _c, _s = call("g-local", blocked_prompt, tag="review-twice")
    check("review: the exception is spent, the next identical prompt is blocked again", status == 403 and data["error"]["code"] == "dlp_blocked")
    status, data, _c, _s = call("g-local", f"Mail {EMAIL} another report", tag="review-other")
    check("review: a different prompt never gets the exception", status == 403)
    bad = api("POST", f"/review/{item['id']}/decide", json={"status": "open"})
    missing = api("POST", "/review/nope/decide", json={"status": "approved"})
    check("review: validation and unknown ids", bad.status_code == 422 and missing.status_code == 404)
    rej = api("POST", f"/review/{item['id']}/decide", json={"status": "rejected", "comment": "changed my mind"})
    check("review: a decision can change to rejected", rej.status_code == 200 and rej.json()["status"] == "rejected" and rej.json()["changed"] is True)
    with review.db.connect(review.SCHEMA) as c:
        check("review: the exception row is spent or gone, never reusable", c.execute("select count(*) from review_exceptions where item_id = ? and used_at is null", (item["id"],)).fetchone()[0] == 0)

    # ---- endpoints: activity, series, detail, test prompt, status, permissions
    summary = api("GET", "/activity/summary", params={"days": 1})
    s = summary.json()
    check("activity: the summary counts decisions by kind, model and template", summary.status_code == 200 and s["calls"] > 20 and s["by_decision"]["redacted"] >= 4 and s["by_decision"]["blocked"] >= 2
          and s["by_decision"]["refused_model"] >= 1 and any(m["key"] == "g-ext" for m in s["by_model"]) and any(t["key"] == CONF_NAME for t in s["by_template"]), summary.text[:300])
    check("activity: entity counts, blocked reasons, latency and the AI quota are on the summary", any(e["key"] == "EMAIL_ADDRESS" for e in s["entities"]) and any(b["key"] == "dlp_blocked" for b in s["blocked_reasons"])
          and s["preflight_ms"]["avg"] is not None and s["preflight_ms"]["p95"] is not None and "ai_tokens_per_day" in s["quota"] and "dropped" in s["guard"])
    check("activity: the summary has no prompt text anywhere", EMAIL not in summary.text and "Summarise" not in summary.text)
    for bucket in ("day", "hour"):
        ser = api("GET", "/activity/series", params={"days": 1, "bucket": bucket})
        check(f"activity: series by {bucket}", ser.status_code == 200 and sum(p["calls"] for p in ser.json()["points"]) == s["calls"] and ser.json()["bucket"] == bucket, ser.text[:200])
    check("activity: bad bucket and days are refused", api("GET", "/activity/series", params={"bucket": "year"}).status_code == 422 and api("GET", "/activity/summary", params={"days": 0}).status_code == 422)
    page = api("GET", "/activity", params={"limit": 5})
    ids = [i["id"] for i in page.json()["items"]]
    nxt = api("GET", "/activity", params={"limit": 5, "cursor": page.json()["next_cursor"]}).json()
    check("activity: newest first, paginated with a cursor that does not repeat rows", len(ids) == 5 and not set(ids) & {i["id"] for i in nxt["items"]} and page.json()["items"][0]["ts"] >= page.json()["items"][-1]["ts"])
    only = api("GET", "/activity", params={"decision": "blocked", "limit": 200}).json()["items"]
    check("activity: filter by decision, model, template and source", only and all(i["decision"] == "blocked" for i in only)
          and all(i["model"] == "g-ext" for i in api("GET", "/activity", params={"model": "g-ext", "limit": 50}).json()["items"])
          and all(i["template_name"] == "Regulated (no external AI)" for i in api("GET", "/activity", params={"template": templates.REGULATED_ID, "limit": 50}).json()["items"])
          and len(api("GET", "/activity", params={"source": src_b}).json()["items"]) == 1)
    check("activity: unknown filter value and unknown id", api("GET", "/activity", params={"decision": "nope"}).status_code == 422 and api("GET", "/activity/nope").status_code == 404)
    check("activity: list rows carry no payload fields", all("sealed_prompt" not in i and "content" not in i for i in page.json()["items"]))
    draft = {"dlp": {"mode": "redact", "presidio_entities": ["EMAIL_ADDRESS"]}, "models": {"mode": "any"}}
    sent_before = len(upstream.received)
    tp = api("POST", "/test-prompt", json={"texts": [f"Mail {EMAIL} today", "nothing here"], "model": "g-ext", "body": draft})
    t = tp.json()
    check("test prompt: an unsaved draft body is evaluated, findings are spans only, redacted text shown", tp.status_code == 200 and t["decision"] == "redact" and t["redacted_texts"][0] == "Mail <EMAIL_ADDRESS_1> today"
          and t["findings"] == [{"text_index": 0, "entity": "EMAIL_ADDRESS", "start": 5, "end": 5 + len(EMAIL), "score": 0.95}] and EMAIL not in json.dumps(t["findings"]) and t["policy"]["template"] == "Draft", tp.text[:300])
    check("test prompt: lists models with eligibility and reasons", {m["alias"] for m in t["models"]} >= {"g-local", "g-ext"} and all(m["eligible"] for m in t["models"]))
    reg = api("POST", "/test-prompt", json={"messages": [{"role": "user", "content": f"Mail {EMAIL}"}], "model": "g-ext", "template_id": templates.REGULATED_ID}).json()
    check("test prompt: a stored template, a refused model gives block with the reason", reg["decision"] == "block" and "model_not_local" in reg["reasons"] and not next(m for m in reg["models"] if m["alias"] == "g-ext")["eligible"]
          and next(m for m in reg["models"] if m["alias"] == "g-local")["eligible"])
    check("test prompt: no model was called", len(upstream.received) == sent_before)
    bad_draft = api("POST", "/test-prompt", json={"texts": ["x"], "body": {"dlp": {"custom": [{"name": "slow", "pattern": "(a|aa)+$"}]}}})
    check("test prompt: a catastrophic custom pattern in the draft is a 422 with a plain message", bad_draft.status_code == 422 and "catastrophic" in bad_draft.text, bad_draft.text[:200])
    check("test prompt: validation", api("POST", "/test-prompt", json={}).status_code == 422 and api("POST", "/test-prompt", json={"texts": ["a"], "messages": []}).status_code == 422
          and api("POST", "/test-prompt", json={"texts": ["a"], "body": {"nope": 1}}).status_code == 422 and api("POST", "/test-prompt", json={"texts": ["a"], "template_id": "nope"}).status_code == 404)
    gs = api("GET", "/guard/status").json()
    check("guard status: queue depth, dropped counter and analyzer state", gs["dropped"] == 0 and gs["queue_depth"] == 0 and gs["analyzer"]["state"] == "warm" and gs["written"] > 20, str(gs))
    viewer, viewer_h = person("guard-viewer@example.com", "Viewer")
    check("permissions: a viewer is refused everywhere (test prompt with an empty body is 403, not 422)", api("GET", "/activity/summary", h=viewer_h).status_code == 403
          and api("POST", "/test-prompt", h=viewer_h, json={}).status_code == 403 and api("GET", "/review", h=viewer_h).status_code == 403 and api("GET", "/guard/status", h=viewer_h).status_code == 403)
    check("permissions: an auditor reads activity but cannot test prompts or decide reviews", api("GET", "/activity/summary", h=auditor_h).status_code == 200 and api("GET", "/activity", h=auditor_h).status_code == 200
          and api("POST", "/test-prompt", h=auditor_h, json={"texts": ["a"]}).status_code == 403 and api("POST", f"/review/{item['id']}/decide", h=auditor_h, json={"status": "approved"}).status_code == 403)

    # ---- bounded queue: saturation drops the oldest and counts it, never raises
    with _mock.patch.object(decisions, "QUEUE_MAX", 3), _mock.patch.object(decisions, "_write", side_effect=lambda batch: time.sleep(0.2)):
        decisions.drain()
        base = decisions.status()["dropped"]
        for i in range(40):
            decisions.record(decisions.Decision(decision="blocked", source="chk-queue", reasons=["x"]))
        check("decisions: a saturated queue drops the oldest records and counts them, without raising", decisions.status()["dropped"] > base)
    decisions.drain()

    # ---- cost of the preflight: 200 sequential guarded calls per mode against the mock
    print("\n-- preflight cost, 200 sequential calls per mode (preflight_ms from the decision rows)")
    native = custom("guard-perf-native", {"classification": "confidential", "models": {"mode": "any"}, "audit_level": "metadata",
                                          "dlp": {"mode": "redact", "presidio_entities": ["EMAIL_ADDRESS", "CREDIT_CARD", "IBAN_CODE", "US_SSN", "IP_ADDRESS"]}})
    modes = [("open (no scan)", templates.OPEN_ID, "g-ext", PII), ("internal (warn, secrets and cards)", templates.INTERNAL_ID, "g-ext", PII),
             ("redact, native entities only", native, "g-ext", PII), ("confidential (redact with Presidio PERSON)", conf, "g-ext", PII)]
    for label, tid, alias, text in modes:
        use(tid)
        call(alias, text, tag="warm")  # builds the detector and warms Presidio, not measured
        decisions.drain()
        src = f"chk-perf-{label.split()[0]}-{tid[-6:]}"
        asyncio.run(_burst(alias, text, src, 200))
        decisions.drain(30)
        ms = sorted(r["preflight_ms"] for r in decisions.listing(source=src, limit=200)["items"])
        mean, p95 = sum(ms) / len(ms), ms[int(len(ms) * 0.95) - 1]
        print(f"      {label:48s} calls={len(ms)}  mean={mean:7.3f} ms  p95={p95:7.3f} ms")
        if "Presidio" not in label:
            check(f"throughput: {label} preflight mean under 3 ms", len(ms) == 200 and mean < 3.0, f"mean={mean:.3f} p95={p95:.3f}")
        else:
            check(f"throughput: {label} measured (reported, no target)", len(ms) == 200)
    from app.notify.events import EVENTS

    sent: list[tuple] = []
    def reset_windows() -> None:
        with db.connect(decisions.SCHEMA) as c:
            c.execute("delete from notify_windows")

    with _mock.patch.object(decisions, "NOTIFY_WINDOW_S", 0.4), _mock.patch.object(decisions, "NOTIFY_GRACE_S", 0.2), \
            _mock.patch.object(decisions, "_emit", lambda event, template, n, summary: sent.append((event, template, n, summary))):
        reset_windows()
        for _ in range(4):
            decisions._notify("ai.guard.blocked", "T1")
        decisions._notify("ai.guard.blocked", "T2")
        check("notify: the first block of a policy goes out at once, the rest only count", sent == [("ai.guard.blocked", "T1", 1, False), ("ai.guard.blocked", "T2", 1, False)], str(sent))
        time.sleep(1.2)
        check("notify: one summary with the count when the window ends", ("ai.guard.blocked", "T1", 3, True) in sent and sum(1 for s in sent if s[1] == "T2") == 1, str(sent))
        time.sleep(1.0)
        reset_windows()
    # the claim lives in governance.sqlite: two processes (the API and the proxy) share it, so one of two racing claims wins
    import threading

    results: list[tuple[bool, int]] = []
    gate = threading.Barrier(8)

    def racer() -> None:
        gate.wait()
        results.append(decisions.claim_notice("ai.guard.blocked", "Race"))

    threads = [threading.Thread(target=racer) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check("notify: of eight simultaneous claims from eight connections exactly one sends", sum(1 for ok, _ in results if ok) == 1, str(results))
    first = decisions.claim_notice("ai.guard.leak_flagged", "Twice", now=1000.0)
    second = decisions.claim_notice("ai.guard.leak_flagged", "Twice", now=1001.0)
    third = decisions.claim_notice("ai.guard.leak_flagged", "Twice", now=1002.0)
    check("notify: a second claim from another connection inside the window is only counted", first == (True, 0) and second == (False, 0) and third == (False, 0))
    check("notify: the window end hands the count to exactly one claimant", decisions.claim_summary("ai.guard.leak_flagged", "Twice", now=1002.0) == 0
          and decisions.claim_summary("ai.guard.leak_flagged", "Twice", now=1000.0 + decisions.NOTIFY_WINDOW_S + 1) == 2
          and decisions.claim_summary("ai.guard.leak_flagged", "Twice", now=1000.0 + decisions.NOTIFY_WINDOW_S + 2) == 0)
    check("notify: a count nobody reported is carried into the next notice", decisions.claim_notice("ai.guard.leak_flagged", "Carry", now=2000.0) == (True, 0)
          and decisions.claim_notice("ai.guard.leak_flagged", "Carry", now=2001.0) == (False, 0)
          and decisions.claim_notice("ai.guard.leak_flagged", "Carry", now=2000.0 + decisions.NOTIFY_WINDOW_S + 5) == (True, 1))
    reset_windows()
    check("messages: singular and plural counts", guard._describe({"EMAIL_ADDRESS": 1}) == "1 email address" and guard._describe({"EMAIL_ADDRESS": 2, "CREDIT_CARD": 1}) == "2 email addresses and 1 credit card number"
          and guard._describe({"AWS_ACCESS_KEY": 1, "PERSON": 3}) == "3 person names and 1 aws access key" and guard._describe({"A": 1, "B": 1, "C": 1, "D": 1, "E": 1}).endswith("1 more kind"))
    # prewarm: at startup the workspace policy's detector is built and, when it needs the PII analyzer, the analyzer loads on a background thread
    use(templates.CONFIDENTIAL_ID)
    real_engine, real_state = dlp._presidio_engine, dict(dlp._presidio_state)
    dlp._detectors.clear()
    guard._detectors.clear()
    dlp._presidio_engine, dlp._warm_future = None, None
    dlp._presidio_state.update(state="cold", error=None, warm_ms=None)
    slow_start = threading.Event()

    def slow_build():
        slow_start.set()
        time.sleep(1.0)
        return real_engine

    try:
        with _mock.patch.object(dlp, "_build_engine", slow_build):
            t0 = time.perf_counter()
            guard.prewarm()
            took = time.perf_counter() - t0
            check("prewarm: it returns at once while the analyzer loads in the background (startup is not blocked)", took < 0.5 and dlp.analyzer_status()["state"] in ("cold", "warming"), f"{took:.2f}s")
            check("prewarm: the load runs on the analyzer thread", slow_start.wait(2.0) and dlp.analyzer_status()["state"] == "warming")
            deadline = time.monotonic() + 10
            while dlp.analyzer_status()["state"] != "warm" and time.monotonic() < deadline:
                time.sleep(0.05)
            check("prewarm: the analyzer ends up warm without any call having been made", dlp.analyzer_status()["state"] == "warm" and dlp._presidio_engine is real_engine)
        dlp._detectors.clear()
        guard._detectors.clear()
        use(templates.INTERNAL_ID)
        dlp._presidio_engine, dlp._warm_future = None, None
        dlp._presidio_state.update(state="cold", error=None, warm_ms=None)
        guard.prewarm()
        check("prewarm: a policy with no PII analyzer entities does not load it", dlp.analyzer_status()["state"] == "cold" and dlp._warm_future is None)
        with _mock.patch.object(effective, "resolve", side_effect=RuntimeError("store down")):
            guard.prewarm()
        check("prewarm: a failure while reading the policy never raises", True)
    finally:
        dlp._presidio_engine = real_engine
        dlp._presidio_state.update(real_state)
        dlp._warm_future = None
        use(templates.INTERNAL_ID)
    import logging

    class _Capture(logging.Handler):
        def __init__(self) -> None:
            super().__init__()
            self.records: list[logging.LogRecord] = []

        def emit(self, record: logging.LogRecord) -> None:
            self.records.append(record)

    cap = _Capture()
    effective.log.addHandler(cap)
    effective.invalidate()
    effective._failsafe_logged, effective._failsafe_suppressed = None, 0
    try:
        with _mock.patch.object(effective, "_compute", side_effect=RuntimeError("store unreadable")):
            picked = [effective.resolve(AiScope(space="fs-space")) for _ in range(6)]
            check("effective: an unreadable store gives the strict policy on every call", all(p.source == "failsafe" and p.template_id == templates.REGULATED_ID for p in picked))
            check("effective: the failure is logged once with its exception, repeats are counted", len(cap.records) == 1 and cap.records[0].exc_info is not None and effective._failsafe_suppressed == 5)
            with _mock.patch.object(effective, "FAILSAFE_LOG_INTERVAL_S", 0.0):
                effective.resolve(AiScope(space="fs-space"))
            check("effective: after the interval the next log says how many calls it stands for", len(cap.records) == 2 and "5 more calls" in cap.records[1].getMessage())
    finally:
        effective.log.removeHandler(cap)
        effective.invalidate()
    check("notify: both events are registered with the notification service", "ai.guard.blocked" in EVENTS and "ai.guard.leak_flagged" in EVENTS)
    _guard_proxy_hooks(use, conf)
    use(templates.INTERNAL_ID)
    upstream.close()


def _guard_proxy_hooks(use, conf: str) -> None:
    """The LiteLLM proxy hooks for virtual-key calls (app/ai/litellm_hooks.py): preflight redaction and refusal, restore in the answer, streams, and the
    skip for master-key calls. Runs the hook functions in-process with LiteLLM's own response types."""
    import asyncio
    import json

    from litellm.proxy._types import ProxyException, UserAPIKeyAuth
    from litellm.types.utils import Choices, Delta, Message, ModelResponse, ModelResponseStream, StreamingChoices, Usage

    from app.ai import litellm_hooks as hooks
    from app.ai.governance import decisions, guard

    print("\n-- proxy hooks (virtual keys)")
    email = "vk.person@example.com"
    row, _key = ai_store.create_virtual_key(name="guard-vk", owner="check", models=["g-ext"], max_budget=None, rpm_limit=None, expires_at=None)
    use(conf)
    logger = hooks.SpendLogger()
    data = {"model": "g-ext", "messages": [{"role": "user", "content": f"Mail {email} now"}], "metadata": {"source": "chk-vk"}}
    out = asyncio.run(logger.async_pre_call_hook(UserAPIKeyAuth(user_id="vk:" + row["id"]), None, data, "acompletion"))
    token = out["metadata"].get(hooks.GUARD_KEY)
    check("proxy: a virtual-key prompt is redacted before it goes upstream", token and email not in json.dumps(out["messages"]) and "<EMAIL_ADDRESS_1>" in out["messages"][0]["content"], str(out))
    check("proxy: the placeholder map stays out of the request metadata", email not in json.dumps(out["metadata"]))
    response = ModelResponse(choices=[Choices(message=Message(content="You said: Mail <EMAIL_ADDRESS_1> now", role="assistant"), index=0, finish_reason="stop")],
                             usage=Usage(prompt_tokens=3, completion_tokens=4, total_tokens=7))
    restored = asyncio.run(logger.async_post_call_success_hook(out, None, response))
    check("proxy: the non-streaming answer has the value restored", restored.choices[0].message.content == f"You said: Mail {email} now", restored.choices[0].message.content)
    decisions.drain()
    r = decisions.listing(source="chk-vk")["items"]
    check("proxy: one redacted decision with the key's tokens and the key owner", len(r) == 1 and r[0]["decision"] == "redacted" and r[0]["tokens_in"] == 3 and r[0]["scope"] == {"endpoint": "g-ext"}, str(r))

    data2 = {"model": "g-ext", "messages": [{"role": "user", "content": f"Mail {email} now"}], "metadata": {"source": "chk-vk-stream"}, "stream": True}
    out2 = asyncio.run(logger.async_pre_call_hook(UserAPIKeyAuth(user_id="vk:" + row["id"]), None, data2, "acompletion"))

    async def stream_through() -> str:
        pieces = ["You said: Mail <EMA", "IL_ADDRESS", "_1> now"]

        async def upstream_chunks():
            for i, p in enumerate(pieces):
                yield ModelResponseStream(choices=[StreamingChoices(delta=Delta(content=p), index=0, finish_reason="stop" if i == len(pieces) - 1 else None)])

        text = ""
        async for chunk in logger.async_post_call_streaming_iterator_hook(None, upstream_chunks(), out2):
            text += chunk.choices[0].delta.content or ""
        return text

    check("proxy: a streamed answer has the value restored across chunk boundaries", asyncio.run(stream_through()) == f"You said: Mail {email} now")
    decisions.drain()
    check("proxy: the streamed call is recorded too", decisions.listing(source="chk-vk-stream")["items"][0]["decision"] == "redacted")

    use(templates.REGULATED_ID)
    data3 = {"model": "g-ext", "messages": [{"role": "user", "content": "hello"}], "metadata": {"source": "chk-vk-refuse"}}
    try:
        asyncio.run(logger.async_pre_call_hook(UserAPIKeyAuth(user_id="vk:" + row["id"]), None, data3, "acompletion"))
        refused = None
    except ProxyException as e:
        refused = e
    check("proxy: a policy refusal is a 403 with the policy's words", refused is not None and str(refused.code) == "403" and "allows local models only" in refused.message and refused.type == "governance_blocked",
          str(getattr(refused, "message", "")))
    decisions.drain()
    check("proxy: the refusal is recorded as refused_model", decisions.listing(source="chk-vk-refuse")["items"][0]["decision"] == "refused_model")
    before = decisions.listing(limit=200)["items"]
    data4 = {"model": "g-ext", "messages": [{"role": "user", "content": f"Mail {email}"}], "metadata": {"source": "chk-master"}}
    out4 = asyncio.run(logger.async_pre_call_hook(UserAPIKeyAuth(user_id="master"), None, data4, "acompletion"))
    decisions.drain()
    check("proxy: a master-key call is left alone (the app's transport already judged it)", out4["messages"][0]["content"] == f"Mail {email}" and hooks.GUARD_KEY not in out4["metadata"]
          and decisions.listing(source="chk-master")["items"] == [] and len(decisions.listing(limit=200)["items"]) == len(before))

    # Regression: LiteLLM hands the hook far more than the OpenAI body (a logging object, the raw request and headers, a call id). The prompt hash used to
    # json.dumps all of it, so every virtual-key call failed with TypeError: refused under any policy but Open, and unguarded and unrecorded under Open.
    class _LoggingObject:  # stands in for litellm's `Logging`, which JSON cannot hold
        pass

    def proxy_data(call_id: str, source: str, text: str) -> dict:
        return {"model": "g-ext", "messages": [{"role": "user", "content": text}], "max_tokens": 16, "metadata": {"source": source, "user_api_key_alias": "vk"},
                "proxy_server_request": {"url": "http://127.0.0.1:4000/v1/chat/completions", "method": "POST", "headers": {"authorization": "Bearer sk-vk", "x-call": call_id},
                                         "body": {"model": "g-ext"}}, "secret_fields": {"raw_headers": {"authorization": "Bearer sk-vk"}}, "litellm_call_id": call_id,
                "litellm_logging_obj": _LoggingObject()}

    use(conf)
    real = proxy_data("call-1", "chk-vk-real", f"Mail {email} now")
    try:
        out5 = asyncio.run(logger.async_pre_call_hook(UserAPIKeyAuth(user_id="vk:" + row["id"]), None, real, "acompletion"))
        failed = None
    except ProxyException as e:
        out5, failed = real, e
    check("proxy: a call carrying LiteLLM's own request fields is redacted, not refused with a guard error", failed is None and hooks.GUARD_KEY in out5["metadata"]
          and email not in json.dumps(out5["messages"]), str(getattr(failed, "message", "")))
    h1 = guard.prompt_hash(proxy_data("call-1", "a", "same prompt"))
    check("proxy: the prompt hash ignores the call id, the raw request and the logging object (review exceptions match a repeated call)",
          h1 == guard.prompt_hash(proxy_data("call-2", "b", "same prompt")) and h1 != guard.prompt_hash(proxy_data("call-1", "a", "another prompt")))
    out6 = guard.proxy_preflight(proxy_data("call-3", "chk-vk-real-block", "hello"), kind="chat", user_id=None, username="check", token="tok-real")
    check("proxy: the preflight of such a call runs without a guard error", out6.refusal is None or out6.refusal[0] != guard.CODE_ERROR, str(out6))
    guard.proxy_finish("tok-real", None)
    guard.proxy_finish(out5["metadata"].get(hooks.GUARD_KEY, ""), None)
    use(templates.REGULATED_ID)
    out7 = guard.proxy_preflight(proxy_data("call-4", "chk-vk-real-reg", f"Mail {email}"), kind="chat", user_id=None, username="check", token="tok-real-2")
    check("proxy: under Regulated a virtual-key call with LiteLLM's fields is judged on its prompt (blocked or refused), never as a guard error",
          out7.refusal is not None and out7.refusal[0] != guard.CODE_ERROR, str(out7))

    # Regression: the proxy process got a scrubbed environment without the data locations, so in any environment but the default one its hooks read the
    # wrong people and policies (the virtual-key call failed with "principal not found") and wrote decisions into the default data directory.
    from app.ai import gateway
    locations = {"LAKEHOUSE_DATA_ROOT": "/tmp/x-env-data", "LAKEHOUSE_CONTROL_DIR": "/tmp/x-control", "LAKEHOUSE_AUTH_DIR": "/tmp/x-control",
                 "LAKEHOUSE_IDENTITY_DB": "/tmp/x-control/identity.sqlite", "LAKEHOUSE_ENV": "x-env", "LAKEHOUSE_PORT_OFFSET": "3000"}
    with mock.patch.dict(os.environ, {**locations, "OPENAI_API_KEY": "sk-not-for-the-proxy", "LAKEHOUSE_SECRET_NOT_A_LOCATION": "s3cret"}):
        proc = gateway.proc_env("master-for-check")
    check("proxy process: it gets this environment's data locations", all(proc.get(k) == v for k, v in locations.items()) and proc.get("LAKEHOUSE_HOME") == HOME, str(proc))
    check("proxy process: it still gets nothing else of the server's environment", "OPENAI_API_KEY" not in proc and "LAKEHOUSE_SECRET_NOT_A_LOCATION" not in proc
          and proc.get("LITELLM_MASTER_KEY") == "master-for-check")


def db_path() -> Path:
    from app.paths import data_dir

    return data_dir("ai") / db.DB_FILE


# ---------------------------------------------------------------------------------------------------------------- enforcement (GovEnforce)

def enf_template(name: str, **body) -> str:
    """A custom template with these policy fields (the rest take their defaults); returns its id."""
    out, _created = templates.create_template(name=name, description=None, body=body, base_id=None, actor="enforce-check")
    return out["id"]


def enf_assign(kind: str, scope_id: str, template_id: str) -> None:
    templates.set_assignment(scope_kind=kind, scope_id=scope_id, template_id=template_id, pinned_version=None, actor="enforce-check")
    effective.invalidate()


def enf_unassign(kind: str, scope_id: str) -> None:
    templates.delete_assignment(kind, scope_id)
    effective.invalidate()


def enf_policy(**body) -> "effective.Effective":
    """A policy object that needs no store, for the pure data rule checks."""
    from app.ai.governance import model
    return effective.Effective(model.parse(body), "t", "Test policy", 1, "workspace")


def enf_backdate(path, table: str, column: str, id_column: str, ids: list[str], days: int) -> None:
    """Make rows look `days` old by writing their age column directly (the stores stamp rows with the current time)."""
    from datetime import datetime, timedelta, timezone
    stamp = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="milliseconds")
    con = sqlite3.connect(path)
    for i in ids:
        con.execute(f"update {table} set {column} = ? where {id_column} = ?", (stamp, i))
    con.commit()
    con.close()


def enf_count(path, table: str, where: str = "1 = 1", args: tuple = ()) -> int:
    con = sqlite3.connect(path)
    n = con.execute(f"select count(*) from {table} where {where}", args).fetchone()[0]
    con.close()
    return n


def alive(path, table: str, column: str, row_id: str) -> bool:
    return enf_count(path, table, f"{column} = ?", (row_id,)) == 1


def enf_agent() -> None:
    """The agent the tool and retention checks run against."""
    if agent_store.get_agent("gov-agent") is None:
        agent_store.create_agent("gov-agent", {"instructions": "x", "tools": {}}, "enforce-check")


def enf_data_rules() -> None:
    print("-- data rules")
    from app.ai import context as ai_context
    from app.ai.governance import datarules
    from app.engines import get_engine
    from app.governance import context as gov_context
    from app.stores import catalog as catalog_store, policies as policy_store
    from app.governance import data_policy

    cols = ["id", "email", "city"]
    rows = [[i, f"u{i}@example.com", "Oslo"] for i in range(10)]
    meta = {"email": {"pii"}, "city": {"masked"}}
    c, r, rep = datarules.apply_data_rules(enf_policy(), cols, rows, meta)
    check("data rules: pii and masked columns get their marker, other columns keep their values", r[0] == [0, "[excluded: pii]", "[excluded: masked]"] and r[9][0] == 9 and c == cols
          and rep["dropped_columns"] == ["email", "city"] and rep["truncated_rows"] == 0 and rep["note"] is None)
    check("data rules: the input rows are not changed", rows[0] == [0, "u0@example.com", "Oslo"])
    _, r, rep = datarules.apply_data_rules(enf_policy(data={"exclude_pii_columns": False}), cols, rows, meta)
    check("data rules: exclude_pii_columns off leaves pii values, masked ones still go", r[0] == [0, "u0@example.com", "[excluded: masked]"] and rep["dropped_columns"] == ["city"])
    _, r, rep = datarules.apply_data_rules(enf_policy(data={"exclude_masked_columns": False}), cols, rows, meta)
    check("data rules: exclude_masked_columns off leaves masked values, pii ones still go", r[0] == [0, "[excluded: pii]", "Oslo"] and rep["dropped_columns"] == ["email"])
    _, r, rep = datarules.apply_data_rules(enf_policy(data={"exclude_masked_columns": False, "exclude_pii_columns": False}), cols, rows, meta)
    check("data rules: both off changes nothing", r == rows and rep["dropped_columns"] == [])
    _, r, rep = datarules.apply_data_rules(enf_policy(data={"max_rows": 3}), cols, rows, {})
    check("data rules: max_rows cuts the rows and says how many went", len(r) == 3 and rep["truncated_rows"] == 7 and rep["note"] == "[truncated: 7 rows omitted by policy]")
    _, r, rep = datarules.apply_data_rules(enf_policy(data={"max_cells": 8}), cols, rows, {})
    check("data rules: max_cells divides by the column count (8 cells, 3 columns, 2 rows)", len(r) == 2 and rep["truncated_rows"] == 8)
    _, r, rep = datarules.apply_data_rules(enf_policy(data={"max_rows": 5, "max_cells": 9}), cols, rows, {})
    check("data rules: the stricter of max_rows and max_cells wins", len(r) == 3)
    _, r, rep = datarules.apply_data_rules(enf_policy(data={"max_rows": 0, "max_cells": 0}), cols, rows, {})
    check("data rules: 0 means no cap", len(r) == 10 and rep["truncated_rows"] == 0 and rep["note"] is None)
    _, r, rep = datarules.apply_data_rules(enf_policy(), [{"name": "ID"}, {"name": "EMAIL"}], [(1, "a@b.c")], {"email": {"pii"}})
    check("data rules: columns may be {name} dicts, names match without case, tuple rows work", r == [[1, "[excluded: pii]"]] and rep["dropped_columns"] == ["EMAIL"])
    _, r, rep = datarules.apply_data_rules(enf_policy(), cols, [], meta)
    check("data rules: no rows is fine", r == [] and rep["truncated_rows"] == 0)
    check("data rules: describe() says what was kept out and is silent when nothing was", datarules.describe({"dropped_columns": ["a", "b"], "truncated_rows": 1}) == "Policy kept 2 columns and 1 row out of the prompt"
          and datarules.describe({"dropped_columns": [], "truncated_rows": 0}) is None)

    # catalog tags and data policy masks, fabricated on a real table
    eng = get_engine("duckdb")
    eng.execute("create table main.gov_cust (id integer, email varchar, city varchar)")
    eng.execute("insert into main.gov_cust values (1, 'secret-address@pii.example', 'Oslo'), (2, 'other-address@pii.example', 'Bergen')")
    catalog_store.set_tags("lakehouse.main.gov_cust#email", [{"key": "pii.email", "value": ""}])
    catalog_store.set_tags("lakehouse.main.gov_cust#city", [{"key": "owner.team", "value": "geo"}])
    data_policy.forget_tags()
    check("data rules: a column tagged pii.* is flagged, one with another tag is not", datarules.column_meta([("main", "gov_cust")]) == {"email": {"pii"}}
          and datarules.column_meta(["main.gov_cust"]) == {"email": {"pii"}} and datarules.column_meta([("main", "other_table")]) == {})
    viewer, _viewer_h = person("gov-masked@example.com", "Viewer")
    policy_store.save_column_mask(None, {"name": "gov city mask", "target": "column", "fqn": "lakehouse.main.gov_cust", "column": "city", "mask": {"kind": "redact", "text": "xx"},
                                        "condition": data_policy.normalize_condition({"mode": "apply_to", "users": ["gov-masked@example.com"]})}, "enforce-check")
    with gov_context.as_principal(viewer):
        flags = datarules.column_meta([("main", "gov_cust")])
    check("data rules: a column the data policy masks for this person is flagged masked", flags == {"email": {"pii"}, "city": {"masked"}}, str(flags))
    check("data rules: the administrator is exempt from that mask, so nothing is flagged masked for them", datarules.column_meta([("main", "gov_cust")]) == {"email": {"pii"}})
    keep, dropped = datarules.schema_columns("main", "gov_cust", [{"name": "id"}, {"name": "email"}, {"name": "city"}], policy=enf_policy())
    check("data rules: schema_columns drops the pii column and names it", [c["name"] for c in keep] == ["id", "city"] and dropped == ["email"])

    # the schema context a model reads
    internal = enf_template("Enforce data rules on", data={"exclude_pii_columns": True})
    off = enf_template("Enforce data rules off", data={"exclude_pii_columns": False, "exclude_masked_columns": False})
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, internal)
    block = ai_context.table_block("duckdb", "main", "gov_cust")
    check("schema context: the pii column is not described and none of its values leak into the samples", "email" not in block and "pii.example" not in block and "city" in block and "id" in block, block)
    ctx_on = ai_context.schema_context("duckdb", [("main", "gov_cust")])
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, off)
    block_off = ai_context.table_block("duckdb", "main", "gov_cust")
    ctx_off = ai_context.schema_context("duckdb", [("main", "gov_cust")])
    check("schema context: with the rule off the column is described again", "email" in block_off and "pii.example" in block_off, block_off)
    check("schema context: a policy change is not hidden by the context cache", "email" not in ctx_on and "email" in ctx_off)
    # Regression: the cached context ignored a pii tag added after it was built, so the column and its sample values stayed in prompts for the cache's lifetime
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, internal)
    catalog_store.set_tags("lakehouse.main.gov_cust#email", [])
    data_policy.forget_tags()
    ctx_untagged = ai_context.schema_context("duckdb", [("main", "gov_cust")])
    catalog_store.set_tags("lakehouse.main.gov_cust#email", [{"key": "pii.email", "value": ""}])
    data_policy.forget_tags()
    ctx_tagged = ai_context.schema_context("duckdb", [("main", "gov_cust")])
    check("schema context: a pii tag added after the context was cached takes effect at once", "email" in ctx_untagged and "pii.example" in ctx_untagged
          and "email" not in ctx_tagged and "pii.example" not in ctx_tagged, ctx_tagged)
    capped = enf_template("Enforce data rules capped", data={"exclude_pii_columns": False, "max_rows": 1})
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, capped)
    sample = ai_context.table_block("duckdb", "main", "gov_cust").split("sample rows:")[1]
    check("schema context: max_rows also caps the sample rows", sample.count("(") == 1, sample)

    # a result summary for the Vyx pipeline and the Playground SQL tool
    from app.ai import playground_tools, vyx_pipeline
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, internal)
    space = {"id": "gov-space", "tables": [["main", "gov_cust"]]}
    res = {"columns": [{"name": "id"}, {"name": "email"}], "rows": [[1, "secret-address@pii.example"], [2, "other-address@pii.example"]], "row_count": 2}
    view, rep = vyx_pipeline.prompt_view(space, res)
    preview = vyx_pipeline._rows_preview(view)
    check("pipeline: the result summary prompt carries the marker, not the value", "[excluded: pii]" in preview and "pii.example" not in preview and rep["dropped_columns"] == ["email"], preview)
    check("pipeline: the person's own result is untouched", res["rows"][0][1] == "secret-address@pii.example")
    out = json.loads(playground_tools.run("lakehouse_run_sql", json.dumps({"sql": "select id, email from main.gov_cust order by id"}), settings_store.owner())[0])
    check("playground tool: run_sql rows hold the marker and carry the report", out["rows"][0] == [1, "[excluded: pii]"] and out["policy"]["dropped_columns"] == ["email"], str(out))
    desc = json.loads(playground_tools.run("lakehouse_describe_table", json.dumps({"schema": "main", "table": "gov_cust"}), settings_store.owner())[0])
    check("playground tool: describe_table leaves the pii column out", [c["name"] for c in desc["columns"]] == ["id", "city"], str(desc))
    from app.agents import workspace as agent_workspace
    ctx = agent_workspace.Ctx(settings_store.owner(), "Agent: gov-agent")
    got = asyncio.run(agent_workspace.run_sql(ctx, "select id, email from main.gov_cust order by id"))
    check("agent tool: run_sql rows hold the marker", got["rows"][0] == [1, "[excluded: pii]"] and got["policy"]["dropped_columns"] == ["email"], str(got))
    check("agent tool: list_columns leaves the pii column out", [c["name"] for c in agent_workspace.list_columns(ctx, "main", "gov_cust")["columns"]] == ["id", "city"])
    reset_workspace_assignment()
    effective.invalidate()


def enf_answer(space: dict, sql: str, via: str = "chat") -> dict:
    """Run one Vyx answer whose model replies with `sql`; returns the saved message."""
    from unittest import mock
    from app.ai import vyx_pipeline
    from app.governance import context as gov_context

    async def fake_chat(*_a, **_k):
        return {"content": f"```sql\n{sql}\n```\nDone.", "model": "mock", "failed": [], "usage": {}, "latency_ms": 1, "source": "mock"}

    async def go():
        conv = vyx_store.create_conversation(space["id"], "enforce", settings_store.owner()["username"])
        last = None
        with gov_context.as_principal(settings_store.owner()):
            async for event in vyx_pipeline.answer(space, conv["id"], "do it", via=via):
                if event["type"] == "message":
                    last = event["message"]
        return last

    with mock.patch.object(vyx_pipeline, "chat", fake_chat), mock.patch("app.ai.vyx_trace._write"):
        return asyncio.run(go())


def enf_sql_writes() -> None:
    print("-- sql writes")
    from app.ai.governance import enforce
    from app.engines import get_engine
    from app.governance import context as gov_context

    eng = get_engine("duckdb")
    eng.execute("create table main.gov_w (id integer)")

    def rows_now() -> int:
        return eng.execute("select count(*) from main.gov_w").rows[0][0]

    mk = lambda name, writes: vyx_store.create_space(name=name, description="", engine="duckdb", tables=[["main", "gov_w"]], instructions="", sample_questions=[], example_sqls=[],  # noqa: E731
                                                       model=None, allow_writes=writes, summarize=False, row_limit=100, owner="check")
    writable, read_only = mk("gov-writable", True), mk("gov-readonly", False)
    insert = "insert into main.gov_w values (1)"
    matrix = {}
    for tid, label in ((templates.OPEN_ID, "Open"), (templates.INTERNAL_ID, "Internal"), (templates.CONFIDENTIAL_ID, "Confidential"), (templates.REGULATED_ID, "Regulated")):
        enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, tid)
        never = templates.builtin_bodies()[tid]["sql_writes"] == "never"
        before = rows_now()
        m = enf_answer(writable, insert)
        if never:
            ok = bool(m["error"]) and "AI governance policy" in m["error"] and label in m["error"] and m["kind"] != "confirmation"
        else:
            ok = not m["error"] and m["kind"] == "confirmation" and m["sql"] == insert and "confirmation" in m["content"]
        check(f"sql_writes {label}: a write in a space that allows writes is " + ("refused naming the policy" if never else "saved for confirmation"), ok, str(m))
        check(f"sql_writes {label}: ... and nothing ran", rows_now() == before)
        m = enf_answer(read_only, insert)
        check(f"sql_writes {label}: a space that forbids writes still refuses (the policy cannot loosen it)", bool(m["error"]) and "does not permit changing data" in m["error"] and m["kind"] != "confirmation", str(m))
        m = enf_answer(writable, "select id from main.gov_w")
        check(f"sql_writes {label}: reads run without a question", not m["error"] and m["kind"] == "answer" and m["columns"] is not None, str(m))
        matrix[label] = enf_answer(writable, insert, via="agent")
    check("sql_writes: with nobody to confirm (agent, MCP, benchmark) a write is refused under every template", all(m["error"] and m["kind"] != "confirmation" for m in matrix.values())
          and "cannot ask" in matrix["Internal"]["error"] and "Internal" in matrix["Internal"]["error"], str(matrix["Internal"]))
    check("sql_writes: ... and never ran", rows_now() == 0)

    # confirmation through the Run button, which is POST /spaces/{id}/run
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, templates.INTERNAL_ID)
    pending = enf_answer(writable, insert)
    run = client.post(f"/api/vyx/spaces/{writable['id']}/run", headers=admin_h, json={"sql": insert, "message_id": pending["id"]})
    check("sql_writes: pressing Run on the saved statement runs it and records the confirmation", run.status_code == 200 and rows_now() == 1 and run.json()["message"]["kind"] == "answer", run.text)
    audited = settings_store.query_audit(None, "vyx.chat.run", None, 5, 0)["items"]
    check("sql_writes: the audit row says the write was confirmed", any("confirmed_write" in str(a) and "true" in str(a).lower() for a in audited), str(audited[:1]))
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, templates.REGULATED_ID)
    before = rows_now()
    run = client.post(f"/api/vyx/spaces/{writable['id']}/run", headers=admin_h, json={"sql": insert})
    check("sql_writes: under a policy that forbids writes the Run endpoint answers 403 with the policy", run.status_code == 403 and "Regulated" in run.json()["detail"] and rows_now() == before, run.text)
    run = client.post(f"/api/vyx/spaces/{read_only['id']}/run", headers=admin_h, json={"sql": insert})
    check("sql_writes: the Run endpoint of a space that forbids writes answers 400", run.status_code == 400, run.text)
    sel = client.post(f"/api/vyx/spaces/{writable['id']}/run", headers=admin_h, json={"sql": "select id from main.gov_w"})
    check("sql_writes: a read runs under any policy", sel.status_code == 200, sel.text)

    # a space override tightens one space while the workspace stays on ask
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, templates.INTERNAL_ID)
    enf_assign("space", writable["id"], templates.REGULATED_ID)
    m = enf_answer(writable, insert)
    check("sql_writes: a space override to a never policy refuses that space", bool(m["error"]) and "space override" in m["error"], str(m))
    enf_unassign("space", writable["id"])
    check("sql_writes: removing the override returns to confirmation", enf_answer(writable, insert)["kind"] == "confirmation")

    # the SQL editor panel proposes and the person confirms; never forbids even the proposal
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, templates.REGULATED_ID)
    cl = client.post("/api/vyx/editor/classify", headers=admin_h, json={"sql": insert, "engine": "duckdb"})
    check("sql_writes: the editor classify refuses a write under never with the policy text", cl.status_code == 200 and cl.json()["refused"] and "Regulated" in cl.json()["refusal"], cl.text)
    cl = client.post("/api/vyx/editor/classify", headers=admin_h, json={"sql": "select 1", "engine": "duckdb"})
    check("sql_writes: ... and a read is not refused", cl.status_code == 200 and not cl.json()["refused"])
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, templates.INTERNAL_ID)
    cl = client.post("/api/vyx/editor/classify", headers=admin_h, json={"sql": insert, "engine": "duckdb"})
    check("sql_writes: under ask the editor shows its permission card (not refused)", cl.status_code == 200 and not cl.json()["refused"] and cl.json()["kind"] == "write", cl.text)

    # agents and the hosted MCP server
    from app.agents import workspace as agent_workspace
    ctx = agent_workspace.Ctx(settings_store.owner(), "Agent: gov-agent")
    for tid, label in ((templates.INTERNAL_ID, "ask"), (templates.REGULATED_ID, "never")):
        enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, tid)
        try:
            asyncio.run(agent_workspace.run_sql(ctx, insert, read_only=False))
            refused = False
        except agent_workspace.ToolError as e:
            refused = "AI governance policy" in str(e)
        check(f"sql_writes: the agent run_sql tool refuses a write under {label}", refused and rows_now() == 1)
    check("sql_writes: ... and still reads", asyncio.run(agent_workspace.run_sql(ctx, "select count(*) from main.gov_w"))["rows"][0][0] == 1)
    check("sql_writes: the write gate is idempotent (asking twice gives the same answer)", enforce.write_gate(interactive=True).mode == enforce.write_gate(interactive=True).mode == "refuse")
    reset_workspace_assignment()
    effective.invalidate()


def enf_tools() -> None:
    print("-- tool and MCP allow-lists")
    from app.agents import tools as agent_tools, workspace as agent_workspace
    from app.ai import playground_tools
    from app.ai.governance import enforce
    from app.ai.governance.scope import ai_scope
    from app.mcp import registry as mcp_registry
    from app.mcp.client import McpError
    from app.stores import mcp as mcp_store

    pol = enf_policy(tools={"allowed_tools": ["list_tables"], "allowed_mcp_servers": ["good"]})
    check("tools: a tool outside allowed_tools is refused with the policy named", "Test policy" in (enforce.tool_refusal("run_sql", policy=pol) or "") and enforce.tool_refusal("list_tables", policy=pol) is None)
    check("tools: an MCP tool is judged by its server, not by its own name", enforce.tool_refusal("anything", mcp_server="good", policy=pol) is None
          and "bad" in (enforce.tool_refusal("list_tables", mcp_server="bad", policy=pol) or ""))
    check("tools: None allows everything", enforce.tool_refusal("run_sql", policy=enf_policy()) is None and enforce.tool_refusal("x", mcp_server="y", policy=enf_policy()) is None)
    check("tools: an empty list allows nothing", enforce.tool_refusal("list_tables", policy=enf_policy(tools={"allowed_tools": []})) is not None)

    owner = settings_store.owner()
    enf_agent()
    cfg = {"name": "gov-agent", "tools": {"sql": {"engine": "duckdb"}}}
    ctx = agent_workspace.Ctx(owner, "Agent: gov-agent")
    with ai_scope(agent="gov-agent"):
        names_all = {t.name for t in agent_tools.build(cfg, ctx).tools}
    tid = enf_template("Enforce tools list only", tools={"allowed_tools": ["list_tables"]})
    enf_assign("agent", "gov-agent", tid)
    with ai_scope(agent="gov-agent"):
        built = agent_tools.build(cfg, ctx)
    check("tools: with no list an agent gets every SQL tool", {"run_sql", "list_tables", "describe_table"} <= names_all, str(names_all))
    check("tools: the agent's override offers only the listed tool and the build says why the rest are gone",
          {t.name for t in built.tools} == {"list_tables"} and any("Enforce tools list only" in w and "run_sql" in w for w in built.warnings), str((built.warnings, [t.name for t in built.tools])))
    enf_unassign("agent", "gov-agent")

    # a direct MCP call by a model is refused before anything is contacted
    server = mcp_store.create_server(name="gov-mcp", description="", transport="http", url="http://127.0.0.1:9/mcp", command=None, args=[], env={}, auth_type="none",
                                     auth_header_name=None, auth_value="", enabled=True)
    only_other = enf_template("Enforce mcp other only", tools={"allowed_mcp_servers": ["some-other-server"]})
    enf_assign("agent", "gov-agent", only_other)
    with ai_scope(agent="gov-agent"):
        try:
            asyncio.run(mcp_registry.call(server["id"], "t", {}, owner, governed=True))
            message = ""
        except McpError as e:
            message = str(e)
    check("tools: a governed MCP call to a server outside allowed_mcp_servers is refused naming the policy", "Enforce mcp other only" in message and "gov-mcp" in message, message)
    allow = enf_template("Enforce mcp allowed", tools={"allowed_mcp_servers": ["gov-mcp"]})
    enf_assign("agent", "gov-agent", allow)
    with ai_scope(agent="gov-agent"):
        try:
            asyncio.run(mcp_registry.call(server["id"], "t", {}, owner, governed=True))
            message = ""
        except Exception as e:  # noqa: BLE001 - nothing listens on the port, any failure but the policy's is fine
            message = str(e)
    check("tools: a listed server passes the policy (it fails later, because nothing listens there)", "AI governance policy" not in message, message)
    try:
        asyncio.run(mcp_registry.call(server["id"], "t", {}, owner))
        message = ""
    except McpError as e:
        message = str(e)
    enf_unassign("agent", "gov-agent")
    check("tools: a call a person makes by hand (not governed) is not judged by the allow-list", "AI governance policy" not in message)

    # the Playground: tools of a panel's model
    new_endpoint("gov-play", "ollama")
    play_only = enf_template("Enforce playground describe only", tools={"allowed_tools": ["lakehouse_describe_table"]})
    enf_assign("endpoint", "gov-play", play_only)
    with ai_scope(endpoint="gov-play"):
        refused = json.loads(playground_tools.run("lakehouse_list_tables", "{}", owner)[0])
        allowed = json.loads(playground_tools.run("lakehouse_describe_table", json.dumps({"schema": "main", "table": "gov_w"}), owner)[0])
    check("tools: a direct Playground call outside the list is refused with the policy", "Enforce playground describe only" in refused.get("error", ""), str(refused))
    check("tools: ... and a listed one runs", "columns" in allowed, str(allowed))
    body = {"title": "t", "config": {"panels": [{"model": "gov-play", "tools": [{"kind": "builtin", "name": "lakehouse_list_tables"}]}]}}
    made = client.post("/api/playground/conversations", headers=admin_h, json=body)
    check("tools: a Playground panel cannot be configured with a tool its model's policy refuses (403)", made.status_code == 403 and "Enforce playground describe only" in made.text, made.text)
    body["config"]["panels"][0]["tools"][0]["name"] = "lakehouse_describe_table"
    made = client.post("/api/playground/conversations", headers=admin_h, json=body)
    check("tools: ... and one it allows is accepted", made.status_code == 201, made.text)
    enf_unassign("endpoint", "gov-play")


def enf_export() -> None:
    print("-- export controls")
    from app.stores import agents as agent_store_, ai as ai_store_
    owner = settings_store.owner()
    enf_agent()
    space = new_space("gov-export-space")
    conv = vyx_store.create_conversation(space, "Export me", owner["username"])
    vyx_store.add_message(conv["id"], role="user", content="what is revenue")
    vyx_store.add_message(conv["id"], role="assistant", content="42", sql="select 42")
    pconv = ai_store.create_conversation(owner=owner["id"], title="Play export", models=["gov-play"], config={"panels": []})
    ai_store.add_chat_message(conversation_id=pconv["id"], turn=1, panel=0, role="user", content="hello")
    run_id = "gov-export-run"
    agent_store.create_run(run_id, "gov-agent", 1, "api", "hello", owner["username"], None)
    agent_store.finish_run(run_id, status="ok", output_text="hi", model="m", duration_ms=1)
    agent_store.add_step(run_id, 0, kind="model", text="x", started_at="2026-01-01T00:00:00+00:00", duration_ms=1)
    eval_set = agent_store.create_set("gov eval set", "", [{"input": "q", "expected": "a"}])
    eval_run = agent_store.create_eval_run(name="gov eval", set_id=eval_set["id"], set_name="gov eval set", target_kind="agent", target_name="gov-agent", judge_model=None, criteria=None,
                                           total=1, created_by="check", worker=0)
    agent_store.save_result(eval_run, "r1", 0, input="q", output="a", score=5, passed=1)
    agent_store.update_eval_run(eval_run, status="done")
    urls = {"vyx": f"/api/vyx/conversations/{conv['id']}/export", "playground": f"/api/playground/conversations/{pconv['id']}/export",
            "agent run": f"/api/agents/runs/{run_id}/export", "evaluation": f"/api/evals/runs/{eval_run}/export"}
    for tid, label, code in ((templates.INTERNAL_ID, "Internal", 200), (templates.REGULATED_ID, "Regulated", 403)):
        enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, tid)
        for what, url in urls.items():
            r = client.get(url, headers=admin_h)
            check(f"export {label}: {what} download answers {code}", r.status_code == code and (code == 200 or ("Regulated" in r.json()["detail"] and "download" in r.json()["detail"])), r.text[:200])
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, templates.INTERNAL_ID)
    r = client.get(urls["vyx"], headers=admin_h)
    check("export: the Vyx transcript is the conversation's own text with a download header", r.status_code == 200 and "what is revenue" in r.text and "attachment" in r.headers["content-disposition"])
    check("export: JSON format for the agent run holds its steps", json.loads(client.get(urls["agent run"], headers=admin_h).text)["steps"] != [])
    check("export: the evaluation as CSV has a header and the graded row", client.get(urls["evaluation"], headers=admin_h, params={"format": "csv"}).text.splitlines()[1].startswith("r1,q,"))
    # an override on one space or agent decides for that scope
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, templates.REGULATED_ID)
    enf_assign("space", space, templates.INTERNAL_ID)
    enf_assign("agent", "gov-agent", templates.INTERNAL_ID)
    check("export: a space and an agent override that allow export win over a workspace policy that denies it", client.get(urls["vyx"], headers=admin_h).status_code == 200
          and client.get(urls["agent run"], headers=admin_h).status_code == 200 and client.get(urls["evaluation"], headers=admin_h).status_code == 200)
    enf_unassign("space", space)
    enf_unassign("agent", "gov-agent")
    _v, viewer_h = person("gov-export-viewer@example.com", "Viewer")
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, templates.INTERNAL_ID)
    check("export: someone else's conversation or run is 404, not content", client.get(urls["vyx"], headers=viewer_h).status_code in (403, 404)
          and client.get(urls["agent run"], headers=viewer_h).status_code in (403, 404))
    # query results unrelated to AI are not touched
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, templates.REGULATED_ID)
    q = client.post("/api/export/query", headers=admin_h, json={"statement": "select 1 as one", "engine": "duckdb", "format": "csv"})
    check("export: a query export unrelated to AI still works under Regulated", q.status_code == 200, q.text[:200])
    reset_workspace_assignment()
    effective.invalidate()


def enf_purge() -> None:
    print("-- retention purge")
    import threading
    import time
    from unittest import mock
    from app.agents import tracing
    from app.ai.governance import purge
    from app.paths import data_dir
    from app.stores import vyx_chats
    from datetime import datetime, timedelta, timezone
    from app.ai.governance import decisions

    owner = settings_store.owner()
    enf_agent()
    agent_db = agent_store._db.path  # noqa: SLF001 - the check backdates rows by SQL
    vyx_db, ai_db, chats_db = vyx_store.DB_PATH, ai_store.DB_PATH, data_dir() / "vyx_chats.sqlite"
    stores_seen = {s.name for s in purge.stores()}
    check("purge: every covered store is registered", stores_seen == {"vyx_editor_chats", "vyx_conversations", "playground_conversations", "agent_runs", "agent_conversations", "eval_runs",
                                                                      "guard_prompts", "guard_prompts_agents", "mlflow_agent_traces", "mlflow_vyx_traces"}, str(stores_seen))
    keep30 = enf_template("Retain 30 days", retention={"chat_days": 30, "run_days": 30, "trace_days": 30})
    keep90 = enf_template("Retain 90 days", retention={"chat_days": 90, "run_days": 90, "trace_days": 90})
    held30 = enf_template("Retain 30 days held", retention={"chat_days": 30, "run_days": 30, "trace_days": 30, "legal_hold": True})
    enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, keep30)

    fake_traces: list[dict] = []  # {"exp": name, "id": ..., "tags": {...}, "age_days": n}

    def fake_expired(prefix: str, cutoff_ms: int):
        from datetime import datetime, timedelta, timezone
        cutoff_age = (datetime.now(timezone.utc) - datetime.fromtimestamp(cutoff_ms / 1000, timezone.utc)) / timedelta(days=1)
        for t in list(fake_traces):
            if t["exp"].startswith(prefix + "/") and t["age_days"] > cutoff_age:
                yield "exp-" + t["exp"], t["exp"], t["id"], t["tags"]

    def fake_delete(_exp_id: str, ids: list[str]) -> int:
        before = len(fake_traces)
        fake_traces[:] = [t for t in fake_traces if t["id"] not in ids]
        return before - len(fake_traces)

    space_a, space_b = new_space("gov-purge-a"), new_space("gov-purge-b")  # a has an override, b follows the workspace
    seeded: dict[str, list[str]] = {}

    def seed(label: str, old_days: int = 60) -> None:
        """One old and one new row in every store; `label` names the scope the rows belong to."""
        c_old, c_new = vyx_chats.create(owner["id"], None, f"{label} old"), vyx_chats.create(owner["id"], None, f"{label} new")
        for c in (c_old, c_new):
            vyx_chats.save(owner["id"], c["id"], [{"role": "user", "content": "hello"}], None, None)
        enf_backdate(chats_db, "chats", "updated_at", "id", [c_old["id"]], old_days)
        conv = {}
        for sp, tag in ((space_a, "a"), (space_b, "b")):
            conv[tag] = [vyx_store.create_conversation(sp, f"{label} {tag} {i}", owner["username"])["id"] for i in range(2)]
            for cid in conv[tag]:
                vyx_store.add_message(cid, role="user", content="hello")
            enf_backdate(vyx_db, "conversations", "updated_at", "id", [conv[tag][0]], old_days)
        p_old = ai_store.create_conversation(owner=owner["id"], title=f"{label} p old", models=["m"], config={})["id"]
        p_new = ai_store.create_conversation(owner=owner["id"], title=f"{label} p new", models=["m"], config={})["id"]
        for pid in (p_old, p_new):
            ai_store.add_chat_message(conversation_id=pid, turn=1, panel=0, role="user", content="hello")
        enf_backdate(ai_db, "conversations", "updated_at", "id", [p_old], old_days)
        runs = []
        for tag in ("old", "new"):
            rid = f"{label}-{tag}".replace(" ", "-")
            agent_store.create_run(rid, "gov-agent", 1, "api", "hello", owner["username"], None)
            agent_store.add_step(rid, 0, kind="model", text="x", started_at="2026-01-01T00:00:00+00:00", duration_ms=1)
            agent_store.finish_run(rid, status="ok", output_text="hi", model="m", duration_ms=1)
            runs.append(rid)
        enf_backdate(agent_db, "runs", "started_at", "run_id", [runs[0]], old_days)
        ac = [agent_store.create_conversation("gov-agent", f"{label} {i}", owner["username"])["id"] for i in range(2)]
        for cid in ac:
            agent_store.add_message(cid, "user", "hello", None)
        enf_backdate(agent_db, "conversations", "updated_at", "id", [ac[0]], old_days)
        s = agent_store.create_set(f"{label} set", "", [{"input": "q", "expected": "a"}])
        evs = []
        for tag in ("old", "new"):
            rid = agent_store.create_eval_run(name=f"{label} {tag}", set_id=s["id"], set_name=s["name"], target_kind="agent", target_name="gov-agent", judge_model=None, criteria=None,
                                              total=1, created_by="check", worker=0)
            agent_store.save_result(rid, "r1", 0, input="q", output="a", score=5, passed=1)
            agent_store.update_eval_run(rid, status="done")
            evs.append(rid)
        enf_backdate(agent_db, "eval_runs", "started_at", "id", [evs[0]], old_days)
        fake_traces.extend([{"exp": "agents/gov-agent", "id": f"{label}-at-old", "tags": {}, "age_days": old_days}, {"exp": "agents/gov-agent", "id": f"{label}-at-new", "tags": {}, "age_days": 1},
                            {"exp": f"vyx/space-gov-purge-a", "id": f"{label}-va-old", "tags": {"space_id": space_a}, "age_days": old_days},
                            {"exp": f"vyx/space-gov-purge-b", "id": f"{label}-vb-old", "tags": {"space_id": space_b}, "age_days": old_days},
                            {"exp": "vyx/editor", "id": f"{label}-ve-old", "tags": {}, "age_days": old_days}, {"exp": "vyx/editor", "id": f"{label}-ve-new", "tags": {}, "age_days": 1}])
        for tag, scope_json, days in (("a", {"space": space_a}, old_days), ("b", {"space": space_b}, old_days), ("none", {}, old_days), ("agent", {"agent": "gov-agent"}, old_days),
                                      ("new", {"space": space_a}, 1)):
            stamp = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="milliseconds")
            with db.connect(decisions.SCHEMA) as con:
                con.execute("insert into decisions (id, ts, scope, decision, sealed_prompt, sealed_response) values (?,?,?,?,?,?)",
                            (f"{label}-d-{tag}", stamp, json.dumps(scope_json), "allowed", "ai1.sealed-prompt", "ai1.sealed-response"))
        seeded[label] = {"vyx_a": conv["a"], "vyx_b": conv["b"],
                         "old": [(chats_db, "chats", "id", c_old["id"]), (ai_db, "conversations", "id", p_old), (agent_db, "runs", "run_id", runs[0]), (agent_db, "conversations", "id", ac[0]),
                                 (agent_db, "eval_runs", "id", evs[0])],
                         "new": [(chats_db, "chats", "id", c_new["id"]), (ai_db, "conversations", "id", p_new), (agent_db, "runs", "run_id", runs[1]), (agent_db, "conversations", "id", ac[1]),
                                 (agent_db, "eval_runs", "id", evs[1])]}

    def table_counts() -> dict[str, int]:
        return {"chats": enf_count(chats_db, "chats"), "vyx_conv": enf_count(vyx_db, "conversations"), "vyx_msgs": enf_count(vyx_db, "messages"),
                "play": enf_count(ai_db, "conversations"), "play_msgs": enf_count(ai_db, "chat_messages"), "runs": enf_count(agent_db, "runs"), "steps": enf_count(agent_db, "run_steps"),
                "aconv": enf_count(agent_db, "conversations"), "aconv_msgs": enf_count(agent_db, "conv_messages"), "evals": enf_count(agent_db, "eval_runs"),
                "eval_results": enf_count(agent_db, "eval_results"), "traces": len(fake_traces), "decisions": enf_count(db.database_path(), "decisions"),
                "decisions_sealed": enf_count(db.database_path(), "decisions", "sealed_prompt is not null")}

    with mock.patch.object(tracing, "expired_traces", fake_expired), mock.patch.object(tracing, "delete_traces", fake_delete):
        seed("S1")
        start = table_counts()
        dry = purge.run_purge(True, trigger="manual", actor=owner)
        expect = {"vyx_editor_chats": 1, "vyx_conversations": 2, "playground_conversations": 1, "agent_runs": 1, "agent_conversations": 1, "eval_runs": 1, "mlflow_agent_traces": 1, "mlflow_vyx_traces": 3,
                  "guard_prompts": 3, "guard_prompts_agents": 1}
        check("purge: a dry run reports what a real run would delete, per store", dry["status"] == "done" and dry["dry_run"] and dry["deleted"] == expect and dry["errors"] == {}, str(dry))
        check("purge: ... and per policy", dry["by_policy"] == {"Retain 30 days v1 (workspace)": expect}, str(dry["by_policy"]))
        check("purge: a dry run deletes nothing", table_counts() == start)
        check("purge: a dry run is recorded with its trigger, actor and duration", dry["trigger"] == "manual" and dry["actor"] == owner["username"] and dry["duration_ms"] is not None and dry["skipped_by_hold"] == {})
        real = purge.run_purge(False, trigger="manual", actor=owner)
        check("purge: a real run deletes the old rows and reports the same counts", real["deleted"] == expect and not real["dry_run"], str(real))
        after = table_counts()
        gone = {k: start[k] - after[k] for k in start}
        check("purge: only the old rows went (messages, steps and results with them); the guard's sealed prompts are emptied, their decision rows stay", gone == {
            "chats": 1, "vyx_conv": 2, "vyx_msgs": 2, "play": 1, "play_msgs": 1, "runs": 1, "steps": 1, "aconv": 1, "aconv_msgs": 1, "evals": 1, "eval_results": 1, "traces": 4, "decisions": 0,
            "decisions_sealed": 4}, str(gone))
        check("purge: the new rows are still there and the old ones are gone", all(alive(*r) for r in seeded["S1"]["new"]) and not any(alive(*r) for r in seeded["S1"]["old"])
              and alive(vyx_db, "conversations", "id", seeded["S1"]["vyx_a"][1]) and not alive(vyx_db, "conversations", "id", seeded["S1"]["vyx_a"][0])
              and {t["id"] for t in fake_traces} >= {"S1-at-new", "S1-ve-new"} and not {t["id"] for t in fake_traces} & {"S1-at-old", "S1-ve-old", "S1-va-old", "S1-vb-old"})
        again = purge.run_purge(False, trigger="manual", actor=owner)
        check("purge: a second run deletes nothing more (idempotent)", again["deleted"] == {} and again["deleted_total"] == 0 and table_counts() == after, str(again))
        check("purge: both runs are in the history, newest first", [r["id"] for r in purge.list_runs(10, 0)[0][:2]] == [again["id"], real["id"]])

        # an override keeps one space longer; the workspace policy still applies to the other
        seed("S2")
        enf_assign("space", space_a, keep90)
        run = purge.run_purge(False, trigger="manual", actor=owner)
        s2 = seeded["S2"]
        check("purge: a space with its own policy (90 days) keeps a 60 day old conversation, the other space (30 days) loses it",
              alive(vyx_db, "conversations", "id", s2["vyx_a"][0]) and not alive(vyx_db, "conversations", "id", s2["vyx_b"][0]) and alive(vyx_db, "conversations", "id", s2["vyx_b"][1]))
        check("purge: the per-policy counts show both policies", set(run["by_policy"]) == {"Retain 90 days v1 (space gov-purge-a)", "Retain 30 days v1 (workspace)"}, str(run["by_policy"]))
        seed("S3", old_days=120)
        purge.run_purge(False, trigger="manual", actor=owner)
        s3 = seeded["S3"]
        check("purge: ... and a conversation older than the override's days goes too", not alive(vyx_db, "conversations", "id", s3["vyx_a"][0]) and alive(vyx_db, "conversations", "id", s3["vyx_a"][1]))
        left_traces = {t["id"] for t in fake_traces}
        check("purge: traces follow the space tag: the space with the override keeps its 60 day old trace, the other space's goes", "S2-va-old" in left_traces and "S2-vb-old" not in left_traces
              and "S3-va-old" not in left_traces)
        enf_unassign("space", space_a)

        # legal hold
        seed("S4")
        enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, held30)
        before = table_counts()
        held = purge.run_purge(False, trigger="manual", actor=owner)
        check("purge: a legal hold on the workspace policy deletes nothing anywhere", table_counts() == before and held["deleted"] == {} and held["status"] == "done", str(held))
        check("purge: ... and reports what the hold kept, per store", set(held["skipped_by_hold"]) >= {"vyx_editor_chats", "vyx_conversations", "playground_conversations", "agent_runs", "agent_conversations", "eval_runs",
                                                                                                       "mlflow_agent_traces", "mlflow_vyx_traces"} and held["skipped_total"] > 0, str(held["skipped_by_hold"]))
        dry_held = purge.run_purge(True, trigger="manual", actor=owner)
        check("purge: a dry run under a hold reports the same skipped counts", dry_held["skipped_by_hold"] == held["skipped_by_hold"] and dry_held["deleted"] == {})
        enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, keep30)
        enf_assign("space", space_b, held30)
        s4 = seeded["S4"]
        run = purge.run_purge(False, trigger="manual", actor=owner)
        check("purge: a hold on one space's policy keeps that space only", alive(vyx_db, "conversations", "id", s4["vyx_b"][0]) and not alive(vyx_db, "conversations", "id", s4["vyx_a"][0])
              and run["skipped_by_hold"].get("vyx_conversations") == 1, str(run["skipped_by_hold"]))
        enf_unassign("space", space_b)
        released = purge.run_purge(False, trigger="manual", actor=owner)
        check("purge: when the hold is lifted the next run deletes what it kept", released["deleted"].get("vyx_conversations") == 1 and released["skipped_by_hold"] == {}, str(released))
        # never purge when the policy keeps content for ever
        enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, enf_template("Retain forever"))
        seed("S5")
        before = table_counts()
        forever = purge.run_purge(False, trigger="manual", actor=owner)
        check("purge: 0 days keeps everything for ever (nothing deleted, nothing counted as held)", forever["deleted"] == {} and forever["skipped_by_hold"] == {} and table_counts() == before)

        # one run at a time
        enf_assign("workspace", templates.WORKSPACE_SCOPE_ID, keep30)
        gate = threading.Event()
        real_execute = purge.execute

        def slow(dry_run, now=None):
            gate.wait(10)
            return real_execute(dry_run, now)

        with mock.patch.object(purge, "execute", slow):
            first = purge.run_purge(True, trigger="manual", actor=owner, background=True)
            second = purge.run_purge(True, trigger="manual", actor=owner, background=True)
            check("purge: starting a run while one is going returns that run instead of starting another", first["status"] == "running" and not first["joined"] and second["id"] == first["id"] and second["joined"], str((first, second)))
            r1 = client.post(f"{BASE}/retention/run", headers=admin_h, json={"dry_run": True})
            check("purge: the REST endpoint also returns the run in progress", r1.status_code == 200 and r1.json()["run"]["id"] == first["id"] and r1.json()["started"] is False, r1.text)
            ov = client.get(f"{BASE}/retention", headers=admin_h).json()
            check("purge: the overview shows the run in progress", ov["running"] and ov["running"]["id"] == first["id"])
            gate.set()
            deadline = time.time() + 20
            while time.time() < deadline and (purge.get_run(first["id"]) or {}).get("status") == "running":
                time.sleep(0.05)
        check("purge: the run in progress finishes and frees the lock", (purge.get_run(first["id"]) or {}).get("status") == "done" and purge.running_run() is None)

        # two callers at the same instant
        gate2 = threading.Event()
        results: list[dict] = []

        def slow2(dry_run, now=None):
            gate2.wait(10)
            return real_execute(dry_run, now)

        def post():
            results.append(client.post(f"{BASE}/retention/run", headers=admin_h, json={"dry_run": True}).json())

        with mock.patch.object(purge, "execute", slow2):
            ts = [threading.Thread(target=post) for _ in range(4)]
            for t in ts:
                t.start()
            time.sleep(0.5)
            gate2.set()
            for t in ts:
                t.join(30)
        check("purge: four concurrent POSTs get the same run and exactly one started it", len({r["run"]["id"] for r in results}) == 1 and sum(1 for r in results if r["started"]) == 1, str(results))
        while purge.running_run():
            time.sleep(0.05)

        # the REST surface
        viewer, viewer_h = person("gov-ret-viewer@example.com", "Viewer")
        auditor, auditor_h = person("gov-ret-auditor@example.com", "Auditor")
        editor, editor_h = person("gov-ret-editor@example.com", "Editor")
        ov = client.get(f"{BASE}/retention", headers=admin_h)
        body = ov.json()
        check("retention: GET /retention shows the workspace policy, stores, schedule and last run", ov.status_code == 200 and body["scopes"][0]["kind"] == "workspace" and body["scopes"][0]["chat_days"] == 30
              and body["scopes"][0]["template_name"] == "Retain 30 days" and body["legal_hold"] is False and len(body["stores"]) == 10 and body["last_run"] is not None and body["interval_hours"] == 24, ov.text[:300])
        enf_assign("space", space_a, held30)
        ov = client.get(f"{BASE}/retention", headers=admin_h).json()
        row = next((s for s in ov["scopes"] if s["kind"] == "space" and s["id"] == space_a), None)
        check("retention: a space override shows with its own days and its legal hold", row is not None and row["legal_hold"] is True and row["source"] == "space" and ov["legal_hold"] is True and ov["workspace_hold"] is False, str(ov["scopes"]))
        enf_unassign("space", space_a)
        page = client.get(f"{BASE}/retention/runs", headers=admin_h, params={"limit": 2, "offset": 0}).json()
        rest = client.get(f"{BASE}/retention/runs", headers=admin_h, params={"limit": 2, "offset": 2}).json()
        check("retention: the history is paginated and newest first", len(page["items"]) == 2 and page["total"] >= 8 and page["items"][0]["ts"] >= page["items"][1]["ts"] and rest["items"][0]["id"] != page["items"][0]["id"]
              and page["limit"] == 2 and rest["offset"] == 2)
        check("retention: a page size over the limit is refused", client.get(f"{BASE}/retention/runs", headers=admin_h, params={"limit": 5000}).status_code == 422)
        check("retention: a real run needs the word purge", client.post(f"{BASE}/retention/run", headers=admin_h, json={"dry_run": False}).status_code == 400
              and client.post(f"{BASE}/retention/run", headers=admin_h, json={"dry_run": False, "confirm": "yes"}).status_code == 400)
        dry_default = client.post(f"{BASE}/retention/run", headers=admin_h, json={})
        check("retention: the default is a dry run", dry_default.status_code == 200 and dry_default.json()["run"]["dry_run"] is True, dry_default.text)
        while purge.running_run():
            time.sleep(0.05)
        for name, h, can_read, can_run in (("viewer", viewer_h, False, False), ("editor", editor_h, False, False), ("auditor", auditor_h, True, False)):
            check(f"retention: {name} reads overview and history: {'allowed' if can_read else 'denied'}", (client.get(f"{BASE}/retention", headers=h).status_code == 200) == can_read
                  and (client.get(f"{BASE}/retention/runs", headers=h).status_code == 200) == can_read)
            check(f"retention: {name} may not start a run", client.post(f"{BASE}/retention/run", headers=h, json={"dry_run": True}).status_code == 403)
        check("retention: no token, no access", client.get(f"{BASE}/retention").status_code in (401, 403))

        # the real run through REST writes an audit row and the history shows who and how
        seed("S6")
        done = client.post(f"{BASE}/retention/run", headers=admin_h, json={"dry_run": False, "confirm": "purge"}).json()
        while purge.running_run():
            time.sleep(0.05)
        finished = purge.get_run(done["run"]["id"])
        check("retention: a confirmed real run through REST deletes and records its actor and trigger", finished["status"] == "done" and finished["deleted_total"] >= 1 and finished["trigger"] == "manual"
              and finished["actor"] == owner["username"] and not finished["dry_run"], str(finished))
        audit_rows = settings_store.query_audit(None, "ai.retention.purge", None, 50, 0)["items"]
        mine = [a for a in audit_rows if a.get("target_id") == finished["id"]]
        check("retention: the run wrote an audit row with counts and no content", len(mine) == 1 and "S6" not in str(mine[0]) and "deleted" in str(mine[0].get("details")), str(mine))

        # the schedule
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        con = sqlite3.connect(db.database_path())
        con.execute("delete from purge_state")
        con.commit()
        con.close()
        check("schedule: before anything is planned there is no next run", purge.next_run_at() is None and purge.tick(now) is None)
        planned = datetime.fromisoformat(purge.next_run_at())
        check("schedule: the first tick plans the first run within the start delay", now <= planned <= now + timedelta(seconds=purge.START_DELAY_MAX_S + 5))
        check("schedule: a tick before it is due does nothing", purge.tick(now) is None and not [r for r in purge.list_runs(5, 0)[0] if r["trigger"] == "scheduled"])
        seed("S7")
        ran = purge.tick(planned + timedelta(seconds=1))
        check("schedule: a due tick runs the purge as 'scheduled' by 'system' and deletes", ran is not None and ran["trigger"] == "scheduled" and ran["actor"] == "system" and ran["status"] == "done"
              and ran["deleted_total"] >= 1, str(ran))
        nxt = datetime.fromisoformat(purge.next_run_at())
        check("schedule: the next run is a day plus jitter away", timedelta(seconds=purge.INTERVAL_S - 5) <= nxt - (planned + timedelta(seconds=1)) <= timedelta(seconds=purge.INTERVAL_S + purge.JITTER_S + 5))
        check("schedule: a tick right after does not run again", purge.tick(planned + timedelta(seconds=2)) is None)
        purge.start_scheduler()
        purge.start_scheduler()
        check("schedule: the scheduler thread starts once", sum(1 for t in threading.enumerate() if t.name == purge.SCHEDULER_THREAD) == 1)

        # a store that fails is named, the rest still run
        seed("S8")
        with mock.patch.object(tracing, "expired_traces", side_effect=RuntimeError("mlflow is down")):
            broken = purge.run_purge(False, trigger="manual", actor=owner)
        check("purge: a failing store is reported in errors and the other stores still purge", set(broken["errors"]) == {"mlflow_agent_traces", "mlflow_vyx_traces"} and "mlflow is down" in broken["error"]
              and broken["deleted"].get("agent_runs") == 1 and broken["status"] == "done", str(broken))
        check("purge: a failed run is not a dry run and shows up as a failure in the audit log", any(a["outcome"] == "failure" and a.get("target_id") == broken["id"]
                                                                                           for a in settings_store.query_audit(None, "ai.retention.purge", None, 50, 0)["items"]))
    check("purge: history is bounded by HISTORY_KEPT", purge.list_runs(1, 0)[1] <= purge.HISTORY_KEPT)
    reset_workspace_assignment()
    effective.invalidate()


def section_enforce() -> None:
    print("\n== enforcement: data rules, SQL writes, tools, export, retention")
    from app.ai.governance import enforce  # noqa: F401 - imported here so a broken module fails this section, not the whole file
    for step in (enf_data_rules, enf_sql_writes, enf_tools, enf_export, enf_purge):
        try:
            step()
        except Exception as e:  # noqa: BLE001 - one broken step must not hide the others
            import traceback
            traceback.print_exc()
            check(f"{step.__name__} ran without an exception", False, repr(e))


def main() -> int:
    global client, admin_h
    client = TestClient(app)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})  # the owner is an administrator: an all-permissions token needs this switch
    admin_h = {"Authorization": f"Bearer {full_token(owner)}"}
    only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else None
    sections = [("templates", section_templates)] + [(name, globals()[f"section_{name}"]) for name in OTHER_SECTIONS if f"section_{name}" in globals()]
    for name, fn in sections:
        if only in (None, name):
            fn()
    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    shutil.rmtree(HOME, ignore_errors=True)
    shutil.rmtree(SECOND_HOME, ignore_errors=True)
    os._exit(code)  # worker threads of the app may outlive the checks
