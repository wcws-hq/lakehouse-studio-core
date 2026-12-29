# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`Client.ai_governance` and `lakehouse ai-governance ...` against an in-memory stand-in for /api/ai-governance and /api/ai-protection (no server is started)."""
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from lakehouse_cli import ai_governance as cli
from lakehouse_cli.main import app
from lakehouse_sdk import Client, LakehouseError, NotFound, PermissionDenied, TokenScopeError

TEMPLATES = [
    {"id": "builtin-internal", "name": "Internal (default)", "description": "Everyday work", "builtin": True, "current_version": 1, "in_use": 1},
    {"id": "builtin-regulated", "name": "Regulated (no external AI)", "description": "Local models only", "builtin": True, "current_version": 1, "in_use": 0},
    {"id": "t-custom", "name": "Finance", "description": "Finance team", "builtin": False, "current_version": 3, "in_use": 0},
]
DOCUMENT = "name: Finance\ndescription: Finance team\npolicy:\n  dlp:\n    mode: redact\n"
JOB = {"id": "j1", "state": "running", "kind": "migrate", "dry_run": False, "percent": 40, "targets": {"chats": {"state": "running", "done": 4, "total": 10, "plaintext": 6, "sealed": 4}}}
TEST_RESULT = {
    "decision": "redact", "reasons": ["dlp_redact"], "entity_counts": {"CREDIT_CARD": 1},
    "findings": [{"text_index": 0, "entity": "CREDIT_CARD", "start": 8, "end": 27, "score": 0.95}], "redacted_texts": ["card <CREDIT_CARD_1>"],
    "models": [{"alias": "qwen", "class": "local", "provider": "ollama", "eligible": True, "reason": ""},
               {"alias": "gpt", "class": "external", "provider": "openai", "eligible": False, "reason": "external models are not allowed"}],
    "policy": {"template": "Finance", "version": 3, "source": "workspace", "summary": ["Prompts are redacted."]},
}


class FakeServer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, str], Any, dict[str, str]]] = []
        self.verify_ok = True
        self.block = False
        self.removed = True

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/__env/qa")
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, dict(request.url.params), body, dict(request.headers)))
        key = (request.method, path)
        if key == ("GET", "/api/ai-governance/templates"):
            return httpx.Response(200, json={"items": TEMPLATES, "total": len(TEMPLATES), "limit": 200, "offset": 0})
        if key == ("GET", "/api/ai-governance/templates/t-custom"):
            return httpx.Response(200, json={**TEMPLATES[2], "current": {"version": 3, "created_at": "2026-01-02", "created_by": "ada", "summary": ["Prompts are redacted."], "body": {}}})
        if key == ("GET", "/api/ai-governance/templates/t-custom/export"):
            return httpx.Response(200, text=DOCUMENT, headers={"content-type": "application/yaml"})
        if key == ("POST", "/api/ai-governance/templates/import"):
            return httpx.Response(200, json={"status": "updated", "dry_run": body["dry_run"], "name": "Finance", "version": 4,
                                             "diff": [{"path": "dlp.mode", "label": "Prompt DLP mode", "before": "warn", "after": "redact", "plain": "Prompt DLP mode changed from Warn to Redact"}], "template": None})
        if key == ("GET", "/api/ai-governance/templates/t-custom/diff"):
            return httpx.Response(200, json={"from": int(request.url.params["from"]), "to": int(request.url.params["to"]),
                                             "changes": [{"path": "dlp.mode", "label": "Prompt DLP mode", "before": "warn", "after": "redact", "plain": "changed"}]})
        if key == ("POST", "/api/ai-governance/templates/t-custom/rollback"):
            return httpx.Response(200, json={**TEMPLATES[2], "current_version": 4})
        if key == ("PUT", "/api/ai-governance/assignments"):
            return httpx.Response(200, json={**body, "template_name": "Finance", "version": 3, "current_version": 3})
        if request.method == "DELETE" and path.startswith("/api/ai-governance/assignments/"):
            return httpx.Response(200, json={"removed": self.removed})
        if key == ("GET", "/api/ai-governance/effective"):
            return httpx.Response(200, json={"source": "space", "template_id": "t-custom", "template_name": "Finance", "version": 3, "pinned_version": None,
                                             "summary": ["Prompts are redacted."], "body": {},
                                             "chain": [{"scope_kind": "space", "scope_id": "s1", "considered": True, "assigned": True, "winner": True, "template_name": "Finance", "version": 3},
                                                       {"scope_kind": "workspace", "scope_id": "*", "considered": True, "assigned": False, "winner": False, "template_name": None, "version": None}]})
        if key == ("POST", "/api/ai-governance/test-prompt"):
            return httpx.Response(200, json={**TEST_RESULT, **({"decision": "block"} if self.block else {})})
        if key == ("GET", "/api/ai-governance/activity/summary"):
            return httpx.Response(200, json={"days": int(request.url.params.get("days", 7)), "since": "2026-01-01", "calls": 12, "tokens_in": 100, "tokens_out": 50,
                                             "preflight_ms": {"avg": 3.2, "p95": 8.1}, "by_decision": {"allowed": 9, "redacted": 3},
                                             "by_model": [{"key": "qwen", "calls": 12, "tokens_in": 100, "tokens_out": 50}], "by_template": [], "by_source": [],
                                             "blocked_reasons": [{"key": "dlp_redact", "count": 3}], "entities": [{"key": "EMAIL_ADDRESS", "count": 3}], "review_open": 2})
        if key == ("GET", "/api/ai-protection/status"):
            return httpx.Response(200, json={"enabled": True, "seal_query_history": False, "provider": {"kind": "local", "label": "Local key file", "health": {"ok": True}},
                                             "master_key_ref": "local:v2", "current_version": 2, "subjects": 3, "erased_subjects": 1,
                                             "data_keys": [{"version": 2, "state": "active", "provider": "local", "rows": 10, "created_at": "2026-01-01", "retired_at": None}],
                                             "stores": [{"name": "chats", "label": "Chats", "sealed": 10, "plaintext": 0}], "rotation": {"job": {"state": "none"}}})
        if key == ("POST", "/api/ai-protection/rotate/data-key"):
            return httpx.Response(200, json={"version": 3, "created": True, "job": JOB})
        if key == ("POST", "/api/ai-protection/rotate/master-key"):
            return httpx.Response(200, json={"key_ref": "local:v3", "rewrapped": 2, "already": False, "retired": []})
        if key == ("POST", "/api/ai-protection/verify"):
            return httpx.Response(200, json={"ok": self.verify_ok, "plaintext_rows_by_target": {"chats": 0 if self.verify_ok else 2}, "marker_hits": [] if self.verify_ok else ["chats: messages"],
                                             "scanned_files": 4, "scanned_bytes": 1024, "incomplete": False, "errors": []})
        if key == ("POST", "/api/ai-protection/migration"):
            return httpx.Response(200, json={**JOB, "dry_run": body["dry_run"]})
        return httpx.Response(404, json={"detail": f"no {request.method} {path}"})


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


def _client(server: FakeServer) -> Client:
    return Client("http://lakehouse.test", token="lks_x", env="qa", transport=httpx.MockTransport(server.handle))


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch, server: FakeServer) -> CliRunner:
    monkeypatch.setattr(cli, "open_client", lambda ctx, url=None, env=None, profile=None: _client(server))
    return CliRunner()


def _sent(server: FakeServer, method: str, path: str) -> list[Any]:
    return [c[3] for c in server.calls if c[0] == method and c[1] == path]


# ------------------------------------------------------------------------------------------------ SDK


def test_templates_are_found_by_name_or_id_and_lists_are_paged_through(server: FakeServer) -> None:
    with _client(server) as lh:
        assert lh.ai_governance.template_id("Finance") == "t-custom" and lh.ai_governance.template_id("builtin-internal") == "builtin-internal"
        with pytest.raises(NotFound):
            lh.ai_governance.template_id("Nope")
    first = [c for c in server.calls if c[1] == "/api/ai-governance/templates"][0]
    assert first[2] == {"limit": "200", "offset": "0"}


def test_assign_names_exactly_one_target(server: FakeServer) -> None:
    with _client(server) as lh:
        lh.ai_governance.template_assign("Finance", workspace=True)
        lh.ai_governance.template_assign("Finance", space="s1", pinned_version=2)
        lh.ai_governance.template_assign("Finance", endpoint="chat-default")
        for bad in ({}, {"workspace": True, "agent": "a"}):
            with pytest.raises(LakehouseError):
                lh.ai_governance.template_assign("Finance", **bad)
    assert _sent(server, "PUT", "/api/ai-governance/assignments") == [
        {"scope_kind": "workspace", "scope_id": "*", "template_id": "t-custom"},
        {"scope_kind": "space", "scope_id": "s1", "template_id": "t-custom", "pinned_version": 2},
        {"scope_kind": "endpoint", "scope_id": "chat-default", "template_id": "t-custom"}]


def test_unassign_encodes_the_scope_in_the_path(server: FakeServer) -> None:
    with _client(server) as lh:
        assert lh.ai_governance.template_unassign(agent="my agent/1") == {"removed": True}
    assert [c[1] for c in server.calls if c[0] == "DELETE"] == ["/api/ai-governance/assignments/agent/my agent/1"]


def test_test_prompt_resolves_a_template_name_and_refuses_two_policies(server: FakeServer) -> None:
    with _client(server) as lh:
        r = lh.ai_governance.test_prompt(["hello"], template="Finance", model="qwen")
        assert r["decision"] == "redact"
        with pytest.raises(LakehouseError):
            lh.ai_governance.test_prompt(["hello"], template="Finance", body={"dlp": {}})
    assert _sent(server, "POST", "/api/ai-governance/test-prompt") == [{"texts": ["hello"], "model": "qwen", "template_id": "t-custom"}]


def test_key_rotation_sends_the_confirmation_and_an_idempotency_key(server: FakeServer) -> None:
    with _client(server) as lh:
        lh.ai_governance.rotate_data_key(idempotency_key="k1")
        lh.ai_governance.rotate_master_key(retire_old=True)
    data, master = [c for c in server.calls if "/rotate/" in c[1]]
    assert data[3] == {"confirm": "rotate_data_key"} and data[4]["idempotency-key"] == "k1"
    assert master[3] == {"confirm": "rotate_master_key", "retire_old": True} and master[4]["idempotency-key"]


def test_migration_needs_confirmation_only_for_a_real_run(server: FakeServer) -> None:
    with _client(server) as lh:
        lh.ai_governance.migrate(dry_run=True)
        lh.ai_governance.migrate()
        lh.ai_governance.migrate(kind="reseal")
    assert _sent(server, "POST", "/api/ai-protection/migration") == [{"kind": "migrate", "dry_run": True}, {"kind": "migrate", "dry_run": False, "confirm": "migrate"},
                                                                     {"kind": "reseal", "dry_run": False, "confirm": "reseal"}]


def test_a_scoped_token_refusal_names_the_scope(server: FakeServer) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"detail": "This token's scopes do not allow this.", "code": "token_scope", "needs": ["admin.manage"]})

    with Client("http://lakehouse.test", token="lks_x", transport=httpx.MockTransport(refuse)) as lh:
        with pytest.raises(TokenScopeError) as e:
            lh.ai_governance.rotate_data_key()
        assert e.value.needs == ["admin.manage"] and isinstance(e.value, PermissionDenied)


# ------------------------------------------------------------------------------------------------ CLI


def test_templates_list_and_show(runner: CliRunner) -> None:
    rows = json.loads(runner.invoke(app, ["ai-governance", "templates", "list", "--json"]).output)
    assert [t["name"] for t in rows] == ["Internal (default)", "Regulated (no external AI)", "Finance"]
    table = runner.invoke(app, ["ai-governance", "templates", "list"])
    assert table.exit_code == 0 and "built-in" in table.output and "custom" in table.output
    shown = runner.invoke(app, ["ai-governance", "templates", "show", "Finance"])
    assert shown.exit_code == 0 and "Prompts are redacted." in shown.output and "version" in shown.output
    assert runner.invoke(app, ["ai-governance", "templates", "show", "Nope"]).exit_code != 0


def test_export_writes_a_file_and_import_round_trips_with_a_dry_run(runner: CliRunner, server: FakeServer, tmp_path: Path) -> None:
    out = tmp_path / "finance.yaml"
    assert runner.invoke(app, ["ai-governance", "templates", "export", "Finance", "--format", "yaml", "-o", str(out)]).exit_code == 0
    assert yaml.safe_load(out.read_text())["name"] == "Finance"
    assert runner.invoke(app, ["ai-governance", "templates", "export", "Finance"]).output.startswith("name: Finance")
    export = [c for c in server.calls if c[1].endswith("/export")][0]
    assert export[2] == {"format": "yaml"}

    dry = runner.invoke(app, ["ai-governance", "templates", "import", str(out), "--dry-run"])
    assert dry.exit_code == 0 and "Dry run" in dry.output and "Prompt DLP mode" in dry.output
    real = runner.invoke(app, ["ai-governance", "templates", "import", str(out)])
    assert real.exit_code == 0 and "new version" in real.output
    sent = _sent(server, "POST", "/api/ai-governance/templates/import")
    assert [(s["dry_run"], s["text"]) for s in sent] == [(True, DOCUMENT), (False, DOCUMENT)]
    assert runner.invoke(app, ["ai-governance", "templates", "import", str(tmp_path / "missing.yaml")]).exit_code != 0


def test_diff_and_rollback(runner: CliRunner, server: FakeServer) -> None:
    diff = runner.invoke(app, ["ai-governance", "templates", "diff", "Finance", "--from", "1", "--to", "3"])
    assert diff.exit_code == 0 and "Prompt DLP mode" in diff.output
    params = [c[2] for c in server.calls if c[1].endswith("/diff")][0]
    assert params == {"from": "1", "to": "3"}
    assert runner.invoke(app, ["ai-governance", "templates", "diff", "Finance", "--from", "1"]).exit_code == 2
    rolled = runner.invoke(app, ["ai-governance", "templates", "rollback", "Finance", "--to", "1"])
    assert rolled.exit_code == 0 and "version 4" in rolled.output
    assert _sent(server, "POST", "/api/ai-governance/templates/t-custom/rollback") == [{"to_version": 1}]
    assert runner.invoke(app, ["ai-governance", "templates", "rollback", "Finance"]).exit_code == 2


def test_apply_and_unassign_need_exactly_one_target(runner: CliRunner, server: FakeServer) -> None:
    assert runner.invoke(app, ["ai-governance", "apply", "--template", "Finance", "--workspace"]).exit_code == 0
    assert runner.invoke(app, ["ai-governance", "apply", "-t", "Finance", "--space", "s1", "--pin", "2"]).exit_code == 0
    assert runner.invoke(app, ["ai-governance", "apply", "-t", "Finance"]).exit_code == 2
    assert runner.invoke(app, ["ai-governance", "apply", "-t", "Finance", "--agent", "a", "--endpoint", "e"]).exit_code == 2
    assert [s["scope_kind"] for s in _sent(server, "PUT", "/api/ai-governance/assignments")] == ["workspace", "space"]
    assert "Removed" in runner.invoke(app, ["ai-governance", "unassign", "--endpoint", "chat"]).output
    server.removed = False
    assert "no assignment" in runner.invoke(app, ["ai-governance", "unassign", "--endpoint", "chat"]).output
    assert runner.invoke(app, ["ai-governance", "unassign"]).exit_code == 2


def test_effective_prints_where_the_policy_comes_from(runner: CliRunner, server: FakeServer) -> None:
    r = runner.invoke(app, ["ai-governance", "effective", "--space", "s1"])
    assert r.exit_code == 0 and "Finance v3" in r.output and "space" in r.output
    assert [c[2] for c in server.calls if c[1].endswith("/effective")] == [{"space": "s1"}]
    assert json.loads(runner.invoke(app, ["ai-governance", "effective", "--json"]).output)["source"] == "space"


def test_test_prompt_prints_the_decision_findings_redacted_text_and_models(runner: CliRunner, server: FakeServer) -> None:
    r = runner.invoke(app, ["ai-governance", "test-prompt", "--template", "Finance", "--model", "qwen", "card 4111 1111 1111 1111"])
    assert r.exit_code == 0, r.output
    assert "redact" in r.output and "CREDIT_CARD" in r.output and "card <CREDIT_CARD_1>" in r.output and "external models are not allowed" in r.output
    assert _sent(server, "POST", "/api/ai-governance/test-prompt")[0] == {"texts": ["card 4111 1111 1111 1111"], "model": "qwen", "template_id": "t-custom"}


def test_test_prompt_reads_stdin_and_a_draft_body_and_exits_1_on_block(runner: CliRunner, server: FakeServer, tmp_path: Path) -> None:
    draft = tmp_path / "body.yaml"
    draft.write_text("dlp:\n  mode: block\n")
    server.block = True
    r = runner.invoke(app, ["ai-governance", "test-prompt", "--file", str(draft), "-"], input="secret text\n")
    assert r.exit_code == 1
    assert _sent(server, "POST", "/api/ai-governance/test-prompt")[0] == {"texts": ["secret text\n"], "body": {"dlp": {"mode": "block"}}}
    assert runner.invoke(app, ["ai-governance", "test-prompt", "-t", "Finance", "--file", str(draft), "x"]).exit_code == 2
    assert runner.invoke(app, ["ai-governance", "test-prompt", "  "]).exit_code == 2
    draft.write_text("- not a mapping\n")
    assert runner.invoke(app, ["ai-governance", "test-prompt", "--file", str(draft), "x"]).exit_code != 0
    assert json.loads(runner.invoke(app, ["ai-governance", "test-prompt", "--json", "x"], catch_exceptions=False).output)["decision"] == "block"


def test_activity_summary(runner: CliRunner, server: FakeServer) -> None:
    r = runner.invoke(app, ["ai-governance", "activity", "summary", "--days", "30"])
    assert r.exit_code == 0 and "last 30 day(s)" in r.output and "EMAIL_ADDRESS" in r.output and "2 open" in r.output
    assert [c[2] for c in server.calls if c[1].endswith("/summary")] == [{"days": "30"}]
    assert json.loads(runner.invoke(app, ["ai-governance", "activity", "summary", "--json"]).output)["calls"] == 12
    assert runner.invoke(app, ["ai-governance", "activity", "summary", "--days", "0"]).exit_code == 2


def test_keys_status(runner: CliRunner) -> None:
    r = runner.invoke(app, ["ai-governance", "keys", "status"])
    assert r.exit_code == 0 and "Local key file" in r.output and "healthy" in r.output and "chats" in r.output


def test_rotation_asks_for_confirmation_unless_yes(runner: CliRunner, server: FakeServer) -> None:
    refused = runner.invoke(app, ["ai-governance", "keys", "rotate-data"])  # not a terminal: no prompt, no call
    assert refused.exit_code == 2 and not _sent(server, "POST", "/api/ai-protection/rotate/data-key")
    assert runner.invoke(app, ["ai-governance", "keys", "rotate-master"]).exit_code == 2
    done = runner.invoke(app, ["ai-governance", "keys", "rotate-data", "--yes"])
    assert done.exit_code == 0 and "version 3" in done.output
    master = runner.invoke(app, ["ai-governance", "keys", "rotate-master", "-y", "--retire-old"])
    assert master.exit_code == 0 and "local:v3" in master.output and "2 keys re-wrapped" in master.output
    assert _sent(server, "POST", "/api/ai-protection/rotate/master-key") == [{"confirm": "rotate_master_key", "retire_old": True}]


def test_verify_exit_code_follows_the_answer(runner: CliRunner, server: FakeServer) -> None:
    ok = runner.invoke(app, ["ai-governance", "keys", "verify", "--marker", "unique-marker-123"])
    assert ok.exit_code == 0 and "clean" in ok.output
    assert _sent(server, "POST", "/api/ai-protection/verify") == [{"marker": "unique-marker-123"}]
    server.verify_ok = False
    bad = runner.invoke(app, ["ai-governance", "keys", "verify", "--marker", "unique-marker-123"])
    assert bad.exit_code == 1 and "plaintext found" in bad.output and "chats: messages" in bad.output


def test_migrate_dry_run_needs_no_confirmation_but_a_real_run_does(runner: CliRunner, server: FakeServer) -> None:
    dry = runner.invoke(app, ["ai-governance", "keys", "migrate", "--dry-run"])
    assert dry.exit_code == 0 and "chats" in dry.output
    assert runner.invoke(app, ["ai-governance", "keys", "migrate"]).exit_code == 2
    assert runner.invoke(app, ["ai-governance", "keys", "migrate", "--yes", "--reseal"]).exit_code == 0
    assert [(s["kind"], s["dry_run"]) for s in _sent(server, "POST", "/api/ai-protection/migration")] == [("migrate", True), ("reseal", False)]
