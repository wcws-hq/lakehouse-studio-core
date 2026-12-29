# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Document Intelligence in the SDK and the command line, against an in-memory stand-in for the server (no server is started)."""
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from lakehouse_cli import docintel as cli
from lakehouse_cli.main import app
from lakehouse_sdk import Client, LakehouseError

SCHEMA_BODY = {"name": "invoice", "fields": [{"name": "total", "type": "currency", "required": True}]}


class FakeServer:
    """Just enough of /api/docintel for configuration push and pull, project lookup and the evaluation gate."""

    def __init__(self) -> None:
        self.configs: dict[str, dict[str, Any]] = {}
        self.writes: list[tuple[str, str, Any]] = []
        self.gate: dict[str, Any] = {"passed": True, "checks": []}
        self.eval_status = "succeeded"

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/__env/qa").removeprefix("/api/docintel")
        method = request.method
        body = json.loads(request.content) if request.content and request.headers.get("content-type", "").startswith("application/json") else None
        if request.method != "GET" and not path.endswith("/validate"):  # validating changes nothing
            self.writes.append((method, path, body))
        if path == "/projects":
            return httpx.Response(200, json={"items": [{"id": "prj_1", "name": "Invoices", "settings": {}}], "total": 1, "limit": 1, "offset": 0})
        if path == "/schemas/validate":
            return httpx.Response(200, json={"body": {"strict": True, **body["body"]}})  # the server fills defaults in
        if path == "/schemas" and method == "GET":
            items = list(self.configs.values())
            return httpx.Response(200, json={"items": items, "total": len(items), "limit": 500, "offset": 0})
        if path == "/schemas" and method == "POST":
            cfg = {"id": "cfg_1", "name": body["name"], "description": body["description"], "project_id": body["project_id"], "latest": {"version": "1.0.0"},
                   "bodies": {"1.0.0": body["body"]}}
            self.configs["cfg_1"] = cfg
            return httpx.Response(201, json=cfg)
        if path.startswith("/schemas/cfg_1/versions/"):
            version = path.rsplit("/", 1)[1]
            return httpx.Response(200, json={"version": version, "body": self.configs["cfg_1"]["bodies"][version], "changelog": ""})
        if path == "/schemas/cfg_1/versions" and method == "POST":
            self.configs["cfg_1"]["latest"] = {"version": "1.1.0"}
            self.configs["cfg_1"]["bodies"]["1.1.0"] = body["body"]
            return httpx.Response(201, json={"version": "1.1.0"})
        if path == "/queues":
            return httpx.Response(200, json={"items": [{"id": "que_1", "name": "manual-review"}], "total": 1, "limit": 1, "offset": 0})
        if path == "/eval/sets":
            return httpx.Response(200, json={"items": [{"id": "evs_1", "name": "golden", "schema_ref": {"id": "cfg_1"}, "taxonomy_ref": None}], "total": 1, "limit": 1, "offset": 0})
        if path == "/eval/sets/evs_1/runs":
            return httpx.Response(202, json={"id": "evr_1", "status": "queued"})
        if path == "/eval/runs/evr_1":
            return httpx.Response(200, json={"id": "evr_1", "status": self.eval_status, "metrics": {"field": {"micro_f1": 0.91}, "n": 12}, "error": {"message": "boom"}})
        if path == "/eval/runs/evr_1/gate":
            self.queries = dict(request.url.params)
            return httpx.Response(200, json=self.gate)
        return httpx.Response(404, json={"detail": f"no route {method} {path}"})


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest.fixture
def lh(server: FakeServer) -> Client:
    return Client("http://lakehouse.test", token="lks_x", env="qa", transport=httpx.MockTransport(server.handle))


def test_push_creates_then_reports_unchanged_then_adds_a_version(lh: Client, server: FakeServer) -> None:
    doc = {"kind": "schema", "name": "invoice", "project": "Invoices", "body": SCHEMA_BODY}
    created = lh.docintel.push_config(doc)
    assert (created["action"], created["version"]) == ("created", "1.0.0")
    assert server.writes[-1][2]["project_id"] == "prj_1"
    assert server.writes[-1][2]["body"]["strict"] is True  # the normalized body is stored, not the file's

    writes = len(server.writes)
    again = lh.docintel.push_config(doc)
    assert again["action"] == "unchanged" and len(server.writes) == writes  # nothing was written

    changed = {**doc, "body": {**SCHEMA_BODY, "fields": SCHEMA_BODY["fields"] + [{"name": "vendor"}]}}
    dry = lh.docintel.push_config(changed, dry_run=True)
    assert dry["action"] == "updated" and len(server.writes) == writes
    updated = lh.docintel.push_config(changed, changelog="vendor added", bump="minor")
    assert (updated["action"], updated["version"]) == ("updated", "1.1.0")
    assert server.writes[-1][2]["changelog"] == "vendor added" and server.writes[-1][2]["bump"] == "minor"


def test_push_refuses_a_document_without_kind_or_body(lh: Client) -> None:
    with pytest.raises(LakehouseError):
        lh.docintel.push_config({"name": "x", "body": {}})
    with pytest.raises(LakehouseError):
        lh.docintel.push_config({"kind": "schema", "body": {"fields": []}})  # no name anywhere


def test_a_project_scoped_name_never_falls_back_to_a_workspace_level_one(lh: Client, server: FakeServer) -> None:
    server.configs["cfg_1"] = {"id": "cfg_1", "name": "invoice", "description": "", "project_id": None, "latest": {"version": "1.0.0"}, "bodies": {"1.0.0": SCHEMA_BODY}}
    assert lh.docintel.lookup_config("schema", "invoice", project="Invoices") is None
    assert lh.docintel.find_config("schema", "invoice", project="Invoices")["id"] == "cfg_1"  # something to use may come from the workspace level


def test_pull_then_dump_then_load_round_trips(lh: Client, server: FakeServer) -> None:
    body = {**SCHEMA_BODY, "instructions": "Amounts are in the invoice currency.\nIgnore the remittance slip."}
    lh.docintel.push_config({"kind": "schema", "name": "invoice", "body": body, "description": "Invoices"})
    pulled = lh.docintel.pull_config("schema", "invoice")
    text = cli._dump_yaml(pulled)
    assert "instructions: |" in text  # a multi-line value is a block, not one escaped line
    assert yaml.safe_load(text) == pulled
    assert lh.docintel.push_config(yaml.safe_load(text))["action"] == "unchanged"


def test_value_parsing_of_set_options() -> None:
    assert cli._pairs(["total=450.5", "paid=true", "vendor=Acme Corp", 'items=[{"a": 1}]'], "--set") == {
        "total": 450.5, "paid": True, "vendor": "Acme Corp", "items": [{"a": 1}]}
    with pytest.raises(Exception):
        cli._pairs(["no-equals-sign"], "--set")


def _patched(monkeypatch: pytest.MonkeyPatch, server: FakeServer) -> None:
    """Every command opens (and closes) its own client, like the real thing."""
    monkeypatch.setattr(cli, "open_client", lambda ctx, url=None, env=None, profile=None: Client("http://lakehouse.test", token="lks_x", env="qa", transport=httpx.MockTransport(server.handle)))


def test_eval_gate_exit_codes(monkeypatch: pytest.MonkeyPatch, server: FakeServer) -> None:
    _patched(monkeypatch, server)
    runner = CliRunner()
    args = ["docintel", "eval", "run", "golden", "--project", "Invoices", "--fail-under", "0.9"]
    ok = runner.invoke(app, args)
    assert ok.exit_code == 0, ok.output
    assert server.queries == {"min_field_f1": "0.9"}  # --fail-under is the threshold of the main metric of a set with a schema

    server.gate = {"passed": False, "checks": [{"name": "min_field_f1", "value": 0.81, "threshold": 0.9, "passed": False}]}
    missed = runner.invoke(app, args)
    assert missed.exit_code == 4, missed.output
    assert "FAILED" in missed.output

    server.eval_status = "failed"
    broken = runner.invoke(app, args)
    assert broken.exit_code == 1, broken.output  # a run that did not finish is an error, not a missed gate


def test_push_command_reports_each_file_and_fails_on_a_bad_one(monkeypatch: pytest.MonkeyPatch, server: FakeServer, tmp_path: Path) -> None:
    _patched(monkeypatch, server)
    (tmp_path / "invoice.yaml").write_text(yaml.safe_dump({"kind": "schema", "name": "invoice", "body": SCHEMA_BODY}))
    (tmp_path / "wrong.yaml").write_text(yaml.safe_dump({"kind": "policy", "name": "p", "body": {}}))
    result = CliRunner().invoke(app, ["docintel", "schemas", "push", str(tmp_path), "--json"])
    assert result.exit_code == 1
    rows = json.loads(result.stdout)
    assert {r["file"].rsplit("/", 1)[1]: r["action"] for r in rows} == {"invoice.yaml": "created", "wrong.yaml": "failed"}


def test_policy_files_name_queues_and_the_server_gets_ids(lh: Client) -> None:
    body = {"name": "routing", "rules": [{"id": "big", "when": "true", "then": [{"type": "flag_review", "params": {"queue": "manual-review"}},
                                                                              {"type": "route", "params": {"to": "queue", "target": "que_1"}},
                                                                              {"type": "flag_review", "params": {"queue": "{{queue}}"}}]}]}
    ids = lh.docintel._policy_ids(body, "prj_1")
    assert [a["params"].get("queue") or a["params"].get("target") for a in ids["rules"][0]["then"]] == ["que_1", "que_1", "{{queue}}"]  # an id and a placeholder are kept
    assert lh.docintel._policy_names(ids, "prj_1")["rules"][0]["then"][0]["params"]["queue"] == "manual-review"
    assert body["rules"][0]["then"][0]["params"]["queue"] == "manual-review"  # the caller's document is not changed
    with pytest.raises(LakehouseError):
        lh.docintel._policy_ids(body, None)  # a queue name needs a project to be found in
    with pytest.raises(LakehouseError):
        lh.docintel._policy_ids({"name": "p", "rules": [{"id": "r", "when": "true", "then": [{"type": "flag_review", "params": {"queue": "nope"}}]}]}, "prj_1")
