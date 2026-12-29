# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`Client.rbac` and `lakehouse rbac ...` against an in-memory stand-in for /api/rbac (no server is started)."""
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from lakehouse_cli import rbac as cli
from lakehouse_cli.main import app
from lakehouse_sdk import Client, LakehouseError, NotFound

ROLES = [
    {"id": "r-admin", "name": "Admin", "kind": "system", "permissions": ["admin.manage"], "risk": "critical", "usage": {"assignments": 1}},
    {"id": "r-ana", "name": "Analyst", "kind": "preset", "permissions": ["sql.execute"], "risk": "low", "usage": {"assignments": 2}},
    {"id": "r-x", "name": "Custom X", "kind": "custom", "permissions": ["sql.execute"], "risk": "low", "usage": {"assignments": 0}},
]


class FakeServer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, str], Any]] = []
        self.assignments = [{"id": "a1", "principal_id": "u-ada", "principal_kind": "user", "principal_name": "ada", "role_id": "r-ana",
                             "role_name": "Analyst", "scope_type": "workspace", "scope_id": "qa", "effect": "allow", "expires_at": None, "source": "manual"}]
        self.allowed = True
        self.plan = {"dry_run": True, "roles_created": ["Custom X"], "assignments_created": [], "skipped": []}

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/__env/qa")
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, dict(request.url.params), body))
        key = (request.method, path)
        if path == "/api/settings/users":
            return httpx.Response(200, json=[{"id": "u-ada", "username": "ada", "name": "Ada"}])
        if path in ("/api/settings/service-principals", "/api/settings/groups"):
            return httpx.Response(200, json=[])
        if key == ("GET", "/api/rbac/roles"):
            return httpx.Response(200, json=ROLES)
        if key == ("POST", "/api/rbac/roles"):
            return httpx.Response(201, json={"id": "r-new", "kind": "custom", **body})
        if key == ("POST", "/api/rbac/roles/r-ana/clone"):
            return httpx.Response(201, json={"id": "r-c", "name": body.get("name") or "Analyst copy", "permissions": ["sql.execute"], "kind": "custom"})
        if request.method == "DELETE" and path.startswith("/api/rbac/roles/"):
            return httpx.Response(204)
        if key == ("GET", "/api/rbac/assignments"):
            return httpx.Response(200, json=self.assignments)
        if key == ("POST", "/api/rbac/assignments"):
            return httpx.Response(201, json={"id": "a2", "scope_type": body["scope_type"], "scope_id": body["scope_id"], **body})
        if key == ("DELETE", "/api/rbac/assignments/a1"):
            return httpx.Response(204)
        if key == ("GET", "/api/rbac/explain"):
            return httpx.Response(200, json={"allowed": self.allowed, "reason": "granted by Analyst" if self.allowed else "no role holds it", "workspace": "qa",
                                             "chain": [{"part": "permission", "step": 1, "effect": "grant", "text": "Analyst at qa"}]})
        if key == ("GET", "/api/rbac/reviews"):
            return httpx.Response(200, json={"items": [{"username": "ada", "kind": "user", "role": "Analyst", "effect": "allow", "scope_type": "workspace",
                                                        "scope_id": "qa", "source": "manual", "last_used": None, "flags": ["never_used"]}], "count": 1, "flagged": 1})
        if key == ("GET", "/api/rbac/reviews.csv"):
            return httpx.Response(200, text="username,role\nada,Analyst\n", headers={"content-type": "text/csv"})
        if key == ("GET", "/api/rbac/approvals"):
            return httpx.Response(200, json=[{"id": "ap1", "status": "pending", "requested_by": "bob", "summary": "Admin to ada", "created_at": "2026-01-01"}])
        if key == ("POST", "/api/rbac/approvals/ap1/decision"):
            return httpx.Response(200, json={"id": "ap1", "status": "approved" if body["approve"] else "rejected"})
        if key == ("GET", "/api/rbac/config"):
            return httpx.Response(200, json={"version": 1, "roles": [{"name": "Custom X", "description": "", "permissions": ["sql.execute"]}],
                                             "assignments": [{"principal": "ada", "principal_kind": "user", "role": "Analyst", "scope": "workspace:qa", "effect": "allow", "expires_at": None}]})
        if key == ("POST", "/api/rbac/config/import"):
            return httpx.Response(200, json={**self.plan, "dry_run": body["dry_run"]})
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


def test_roles_are_found_by_name_or_id(server: FakeServer) -> None:
    with _client(server) as lh:
        assert lh.rbac.role("Analyst")["id"] == "r-ana" and lh.rbac.role("r-x")["name"] == "Custom X"
        with pytest.raises(NotFound):
            lh.rbac.role("Nope")


def test_assign_resolves_names_and_defaults_to_the_environment(server: FakeServer) -> None:
    with _client(server) as lh:
        lh.rbac.assign("ada", "Analyst", days=30, note="temp")
        lh.rbac.assign("ada", "Analyst", scope="account", effect="deny")
        with pytest.raises(LakehouseError):
            lh.rbac.assign("ada", "Analyst", scope="galaxy")
    posts = [c[3] for c in server.calls if c[0] == "POST" and c[1] == "/api/rbac/assignments"]
    assert posts[0] == {"principal_id": "u-ada", "role_id": "r-ana", "scope_type": "workspace", "scope_id": "qa", "effect": "allow", "days": 30, "note": "temp"}
    assert posts[1]["scope_type"] == "account" and posts[1]["scope_id"] == "*" and posts[1]["effect"] == "deny"


def test_explain_needs_a_permission_or_an_object(server: FakeServer) -> None:
    with _client(server) as lh:
        with pytest.raises(LakehouseError):
            lh.rbac.explain("ada", kind="table")
        lh.rbac.explain("ada", kind="table", object="main.s.t", needed="view", workspace="qa")
    params = [c[2] for c in server.calls if c[1] == "/api/rbac/explain"][0]
    assert params == {"principal_id": "u-ada", "kind": "table", "object": "main.s.t", "needed": "view", "workspace": "qa"}


def test_roles_list_and_show_commands(runner: CliRunner) -> None:
    rows = json.loads(runner.invoke(app, ["rbac", "roles", "list", "--json"]).output)
    assert [r["name"] for r in rows] == ["Admin", "Analyst", "Custom X"]
    shown = runner.invoke(app, ["rbac", "roles", "show", "Analyst"])
    assert shown.exit_code == 0 and "sql.execute" in shown.output


def test_role_create_clone_delete(runner: CliRunner, server: FakeServer) -> None:
    r = runner.invoke(app, ["rbac", "roles", "create", "Reader", "-p", "sql.execute,catalog.read", "-p", "sql.execute"])
    assert r.exit_code == 0, r.output
    assert [c[3] for c in server.calls if c[0] == "POST" and c[1] == "/api/rbac/roles"][0]["permissions"] == ["sql.execute", "catalog.read"]
    assert runner.invoke(app, ["rbac", "roles", "clone", "Analyst", "--name", "Mine"]).exit_code == 0
    assert runner.invoke(app, ["rbac", "roles", "delete", "Custom X", "--reassign-to", "Analyst"]).exit_code == 0
    delete = [c for c in server.calls if c[0] == "DELETE"][0]
    assert delete[1] == "/api/rbac/roles/r-x" and delete[2] == {"reassign_to": "r-ana"}
    assert runner.invoke(app, ["rbac", "roles", "update", "Custom X"]).exit_code == 2


def test_export_writes_versioned_yaml_and_import_defaults_to_a_dry_run(runner: CliRunner, server: FakeServer, tmp_path: Path) -> None:
    out = tmp_path / "rbac.yaml"
    assert runner.invoke(app, ["rbac", "roles", "export", str(out)]).exit_code == 0
    doc = yaml.safe_load(out.read_text())
    assert doc["version"] == 1 and doc["roles"][0]["name"] == "Custom X"

    dry = runner.invoke(app, ["rbac", "roles", "import", str(out)])
    assert dry.exit_code == 0 and "Dry run" in dry.output
    applied = runner.invoke(app, ["rbac", "roles", "import", str(out), "--apply", "--prune"])
    assert applied.exit_code == 0
    sent = [c[3] for c in server.calls if c[1] == "/api/rbac/config/import"]
    assert [(s["dry_run"], s["prune"]) for s in sent] == [(True, False), (False, True)]
    assert runner.invoke(app, ["rbac", "roles", "import", str(out), "--apply", "--dry-run"]).exit_code == 2

    bad = tmp_path / "bad.yaml"
    bad.write_text("roles: []\n")
    failed = runner.invoke(app, ["rbac", "roles", "import", str(bad)])
    assert failed.exit_code != 0


def test_assign_unassign_and_assignments(runner: CliRunner, server: FakeServer) -> None:
    assert runner.invoke(app, ["rbac", "assign", "ada", "Analyst", "--scope", "account"]).exit_code == 0
    assert runner.invoke(app, ["rbac", "unassign", "ada", "Analyst"]).exit_code == 0
    assert ("DELETE", "/api/rbac/assignments/a1") in [(c[0], c[1]) for c in server.calls]
    listed = json.loads(runner.invoke(app, ["rbac", "assignments", "--json"]).output)
    assert listed[0]["role_name"] == "Analyst"
    server.assignments = []
    assert runner.invoke(app, ["rbac", "unassign", "ada", "Analyst"]).exit_code != 0


def test_explain_command_exit_code_follows_the_answer(runner: CliRunner, server: FakeServer) -> None:
    ok = runner.invoke(app, ["rbac", "explain", "--principal", "ada", "--permission", "sql.execute"])
    assert ok.exit_code == 0 and "granted by Analyst" in ok.output
    server.allowed = False
    assert runner.invoke(app, ["rbac", "explain", "--principal", "ada", "--permission", "sql.execute"]).exit_code == 1
    assert runner.invoke(app, ["rbac", "explain", "--principal", "ada"]).exit_code == 2
    assert runner.invoke(app, ["rbac", "explain", "--principal", "ada", "--kind", "table", "--object", "t"]).exit_code == 2


def test_reviews_table_and_csv_file(runner: CliRunner, tmp_path: Path) -> None:
    shown = runner.invoke(app, ["rbac", "reviews"])
    assert shown.exit_code == 0 and "never_used" in shown.output
    out = tmp_path / "review.csv"
    assert runner.invoke(app, ["rbac", "reviews", "--csv", str(out)]).exit_code == 0
    assert out.read_text().startswith("username,role")


def test_approvals_commands(runner: CliRunner, server: FakeServer) -> None:
    assert "ap1" in runner.invoke(app, ["rbac", "approvals", "list"]).output
    assert runner.invoke(app, ["rbac", "approvals", "approve", "ap1", "--reason", "ok"]).exit_code == 0
    assert runner.invoke(app, ["rbac", "approvals", "reject", "ap1"]).exit_code == 0
    decisions = [c[3] for c in server.calls if c[1].endswith("/decision")]
    assert [d["approve"] for d in decisions] == [True, False]
