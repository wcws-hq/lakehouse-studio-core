# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`Client.lakebase` and `lakehouse lakebase ...` against an in-memory stand-in for /api/lakebase (no server is started)."""
import json
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from typer.testing import CliRunner

from lakehouse_cli import lakebase as cli
from lakehouse_cli.main import app
from lakehouse_sdk import Client, LakehouseError

PRIMARY = "postgres"


class FakeServer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, str], Any]] = []
        self.run_polls = 0
        self.job_polls = 0
        self.job_final = "succeeded"

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path.removeprefix("/__env/qa"))
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, dict(request.url.params), body))
        key = (request.method, path)
        base = f"/api/lakebase/{PRIMARY}"
        if key == ("GET", "/api/lakebase/instances"):
            return httpx.Response(200, json={"instances": [{"id": PRIMARY, "kind": "primary", "status": "ready", "version": "PostgreSQL 16.15", "detail": "ok"}]})
        if key == ("GET", f"{base}/extensions"):
            return httpx.Response(200, json={"items": [{"name": "vector", "state": "not_installed_on_server", "installed_version": None, "default_version": None, "category": "AI"}]})
        if key == ("POST", f"{base}/extensions"):
            return httpx.Response(200, json={"name": body["name"], "installed": [body["name"]], "already_installed": False})
        if key == ("DELETE", f"{base}/extensions/vector"):
            return httpx.Response(200, json={"dropped": request.url.params.get("confirm") == "vector"})
        if key == ("POST", f"{base}/backups/run"):
            return httpx.Response(202, json={"run": {"id": 7, "type": body["type"], "status": "running"}, "created": True})
        if key == ("GET", f"{base}/backups/runs/7"):
            self.run_polls += 1
            status = "ok" if self.run_polls >= 2 else "running"
            return httpx.Response(200, json={"id": 7, "type": "full", "status": status, "error": None})
        if key == ("GET", f"{base}/backups/runs"):
            return httpx.Response(200, json={"items": [{"id": 7, "type": "full", "trigger": "manual", "status": "ok", "started_at": "t", "finished_at": "t", "size_bytes": 1, "error": None}]})
        if key == ("POST", f"{base}/backups/restore"):
            return httpx.Response(202, json={"job": {"id": "job1", "status": "running", "clone_id": f"postgres-{body['name']}" if body.get("name") else None}, "created": True})
        if key == ("GET", f"{base}/backups/restores/job1"):
            self.job_polls += 1
            status = self.job_final if self.job_polls >= 2 else "running"
            return httpx.Response(200, json={"id": "job1", "status": status, "error": "disk full" if status == "failed" else None, "clone_id": "postgres-b"})
        if key == ("GET", f"{base}/connect"):
            return httpx.Response(200, json={"state": "running", "detail": "", "connection": {"host": "127.0.0.1", "port": 54360, "database": "lakehouse", "sslmode": "verify-full",
                                                                                                "pooling_mode": "transaction", "exposed": False}})
        if key == ("POST", f"{base}/connect/credentials"):
            return httpx.Response(200, json={"credential": {"name": body["name"], "role": "lbu_" + body["name"]}, "secret": "S3cret-once" if body["name"] != "dup" else None,
                                             "created": body["name"] != "dup"})
        if key == ("POST", f"{base}/connect/credentials/rep/rotate"):
            return httpx.Response(200, json={"credential": {"name": "rep"}, "secret": "New-once"})
        if key == ("DELETE", f"{base}/connect/credentials/rep"):
            return httpx.Response(200, json={"name": "rep", "revoked": True})
        if key == ("GET", f"{base}/connect/credentials"):
            return httpx.Response(200, json={"credentials": [{"name": "rep", "kind": "password", "profile": "read_only", "database": "lakehouse", "state": "active",
                                                              "expires_at": None, "last_used_at": None}], "total": 1})
        replication = f"{base}/replication"
        if key == ("PUT", f"{replication}/settings"):
            return httpx.Response(200, json={"changed": True, "restart_required": True, "wal_level": "replica"})
        if key == ("POST", f"{replication}/restart"):
            return httpx.Response(200, json={"restarted": True, "restart_required": False, "wal_level": "logical"})
        if key == ("POST", f"{replication}/publications"):
            return httpx.Response(200, json={"name": body["name"], "created": True, "warnings": []})
        if key == ("DELETE", f"{replication}/publications/orders_out"):
            return httpx.Response(200, json={"name": "orders_out", "dropped": True})
        if key == ("POST", f"{replication}/subscriptions"):
            return httpx.Response(200, json={"name": body["name"], "slot_name": body["name"], "created": True, "warnings": []})
        if key == ("PATCH", f"{replication}/subscriptions/migrate"):
            return httpx.Response(200, json={"name": "migrate", "enabled": body["enabled"]})
        if key == ("GET", f"{replication}/subscriptions/migrate/cutover"):
            return httpx.Response(200, json={"name": "migrate", "ready": False, "checks": [{"id": "tables", "ok": False, "detail": "1 of 2"}],
                                             "sequences": ["SELECT setval('s', 1);"], "lag": {"known": False, "detail": ""}, "steps": []})
        if key == ("DELETE", f"{replication}/subscriptions/migrate"):
            return httpx.Response(200, json={"name": "migrate", "dropped": True, "slot_left_on_source": "migrate" if request.url.params.get("force_local") else None})
        if key == ("POST", f"{replication}/role"):
            return httpx.Response(200, json={"role": "lakebase_replication", "password": "Repl-once", "created": True})
        if key == ("GET", f"{replication}/subscriptions"):
            return httpx.Response(200, json={"items": [{"name": "migrate", "state": "streaming", "tables": {"ready": 1, "total": 2}, "source": {"host": "db", "port": 5432}, "slot_name": "migrate"}]})
        if key == ("GET", f"{base}/rest/orders"):
            return httpx.Response(200, json=[{"id": 1}])
        return httpx.Response(404, json={"detail": f"no {request.method} {path}"})


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


def _client(server: FakeServer) -> Client:
    return Client("http://lakehouse.test", token="lks_x", env="qa", transport=httpx.MockTransport(server.handle))


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lakehouse_sdk.lakebase.POLL_SECONDS", 0.0)


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch, server: FakeServer) -> CliRunner:
    monkeypatch.setattr(cli, "open_client", lambda ctx, url=None, env=None, profile=None: _client(server))
    return CliRunner()


def test_extension_calls_and_the_drop_confirmation(server: FakeServer) -> None:
    with _client(server) as lh:
        assert lh.lakebase.instances()[0]["id"] == PRIMARY
        assert lh.lakebase.extension_install("vector", database="lakehouse")["installed"] == ["vector"]
        assert lh.lakebase.extension_drop("vector")["dropped"] is True
        lh.lakebase.extensions(q="vec", state="installed")
    install = next(c for c in server.calls if c[0] == "POST" and c[1].endswith("/extensions"))
    assert install[3] == {"name": "vector", "database": "lakehouse"}
    assert next(c for c in server.calls if c[0] == "DELETE")[2] == {"confirm": "vector"}
    assert next(c for c in server.calls if c[1].endswith("/extensions") and c[0] == "GET")[2] == {"q": "vec", "state": "installed"}


def test_backup_run_waits_until_it_is_ok(server: FakeServer) -> None:
    with _client(server) as lh:
        assert lh.lakebase.backup_run("diff")["status"] == "running"
        done = lh.lakebase.backup_run("full", wait=True, request_key="abc12345")
    assert done["status"] == "ok" and server.run_polls == 2
    assert [c[3] for c in server.calls if c[1].endswith("/backups/run")][1] == {"type": "full", "request_key": "abc12345"}


def test_restore_arguments_are_checked_before_any_call(server: FakeServer) -> None:
    with _client(server) as lh:
        with pytest.raises(LakehouseError):
            lh.lakebase.restore(name="x", at="2026-10-16T09:30:00Z", backup="20261016-000000F")
        with pytest.raises(LakehouseError):
            lh.lakebase.restore()
        with pytest.raises(LakehouseError):
            lh.lakebase.restore(in_place=True)
        assert [c for c in server.calls if c[1].endswith("/backups/restore")] == []
        lh.lakebase.restore(name="b", at="2026-10-16T09:30:00Z")
        lh.lakebase.restore(in_place=True, confirm=PRIMARY)
    sent = [c[3] for c in server.calls if c[1].endswith("/backups/restore")]
    assert sent[0] == {"mode": "new_instance", "target_type": "time", "target": "2026-10-16T09:30:00Z", "name": "b"}
    assert sent[1] == {"mode": "in_place", "target_type": "latest", "confirm": PRIMARY}


def test_restore_wait_returns_the_finished_job_and_raises_on_failure(server: FakeServer) -> None:
    with _client(server) as lh:
        assert lh.lakebase.restore(name="b", wait=True)["status"] == "succeeded"
        server.job_polls, server.job_final = 0, "failed"
        with pytest.raises(LakehouseError, match="disk full"):
            lh.lakebase.restore(name="b", wait=True)


def test_credentials_commands_print_the_secret_once(runner: CliRunner, server: FakeServer) -> None:
    made = runner.invoke(app, ["lakebase", "credentials", "create", "rep", "-d", "lakehouse", "-s", "public,sales", "--days", "7", "--allow", "10.0.0.0/8"])
    assert made.exit_code == 0, made.output
    assert made.stdout.strip().splitlines()[-1] == "S3cret-once"
    sent = next(c[3] for c in server.calls if c[0] == "POST" and c[1].endswith("/connect/credentials"))
    assert sent["schemas"] == ["public", "sales"] and sent["lifetime_minutes"] == 7 * 24 * 60 and sent["allowed_addresses"] == ["10.0.0.0/8"] and sent["kind"] == "password"
    posts_before = sum(1 for c in server.calls if c[0] == "POST" and c[1].endswith("/connect/credentials"))
    bare = runner.invoke(app, ["lakebase", "credentials", "create", "rep2"])
    assert bare.exit_code != 0 and "--schemas" in bare.output, bare.output
    assert sum(1 for c in server.calls if c[0] == "POST" and c[1].endswith("/connect/credentials")) == posts_before  # public is never assumed: nothing was sent
    again = runner.invoke(app, ["lakebase", "credentials", "create", "dup", "-s", "sales"])
    assert again.exit_code == 0 and "S3cret" not in again.output and "nothing changed" in again.output
    assert runner.invoke(app, ["lakebase", "credentials", "rotate", "rep"]).stdout.strip().splitlines()[-1] == "New-once"
    assert "revoked" in runner.invoke(app, ["lakebase", "credentials", "revoke", "rep"]).output
    listed = json.loads(runner.invoke(app, ["lakebase", "credentials", "list", "--json"]).output)
    assert listed[0]["name"] == "rep"


def test_connect_info_backup_and_extension_commands(runner: CliRunner) -> None:
    info = runner.invoke(app, ["lakebase", "connect-info"])
    assert info.exit_code == 0 and "54360" in info.output and "verify-full" in info.output
    ran = runner.invoke(app, ["lakebase", "backup", "run", "--type", "full", "--wait"])
    assert ran.exit_code == 0 and "is ok" in ran.output
    assert json.loads(runner.invoke(app, ["lakebase", "backup", "list", "--json"]).output)[0]["id"] == 7
    assert json.loads(runner.invoke(app, ["lakebase", "extensions", "list", "--json"]).output)[0]["state"] == "not_installed_on_server"
    assert "installed" in runner.invoke(app, ["lakebase", "extensions", "install", "vector"]).output
    assert "dropped" in runner.invoke(app, ["lakebase", "extensions", "drop", "vector"]).output
    restored = runner.invoke(app, ["lakebase", "restore", "--name", "b", "--at", "2026-10-16T09:30:00Z", "--wait"])
    assert restored.exit_code == 0 and "postgres-b" in restored.output


def test_rest_goes_through_the_proxy_path(server: FakeServer) -> None:
    with _client(server) as lh:
        assert lh.lakebase.rest("GET", "/orders", params={"limit": "5"}) == [{"id": 1}]
    assert server.calls[-1][1] == "/api/lakebase/postgres/rest/orders" and server.calls[-1][2] == {"limit": "5"}


def test_replication_calls_send_the_documented_bodies(server: FakeServer) -> None:
    source = {"host": "db.example.com", "database": "shop", "user": "mig", "password": "pw"}
    with _client(server) as lh:
        assert lh.lakebase.replication_settings_set(publishing=True)["restart_required"] is True
        assert lh.lakebase.replication_restart()["restarted"] is True
        lh.lakebase.publication_create("orders_out", tables=["public.orders", "sales.items"], publish=["insert"], database="lakehouse")
        assert lh.lakebase.publication_drop("orders_out")["dropped"] is True
        lh.lakebase.subscription_create("migrate", source, ["orders_pub"], copy_data=False)
        lh.lakebase.subscription_enable("migrate", False)
        assert lh.lakebase.subscription_cutover("migrate")["checks"][0]["id"] == "tables"
        assert lh.lakebase.subscription_drop("migrate", force_local=True)["slot_left_on_source"] == "migrate"
        with pytest.raises(LakehouseError):
            lh.lakebase.publication_create("both", tables=["public.t"], all_tables=True)
        with pytest.raises(LakehouseError):
            lh.lakebase.publication_create("bad", tables=["no_schema"])
    sent = {(c[0], c[1].removeprefix(f"/api/lakebase/{PRIMARY}/replication")): c for c in server.calls if "/replication" in c[1]}
    assert sent[("PUT", "/settings")][3] == {"publishing": True}
    assert sent[("POST", "/restart")][3] == {"confirm": True}
    assert sent[("POST", "/publications")][3] == {"name": "orders_out", "database": "lakehouse", "mode": "tables", "tables": [{"schema": "public", "name": "orders"}, {"schema": "sales", "name": "items"}],
                                                  "schemas": [], "publish": ["insert"], "via_root": False}
    assert sent[("DELETE", "/publications/orders_out")][2] == {"confirm": "orders_out"}
    assert sent[("POST", "/subscriptions")][3] == {"name": "migrate", "source": source, "publications": ["orders_pub"], "copy_data": False, "enabled": True}
    assert sent[("PATCH", "/subscriptions/migrate")][3] == {"enabled": False}
    assert sent[("DELETE", "/subscriptions/migrate")][2] == {"confirm": "migrate", "force_local": "true"}
    assert len([c for c in server.calls if c[1].endswith("/replication/publications") and c[0] == "POST"]) == 1  # the two refused calls never reached the server


def test_replication_commands_keep_the_password_out_of_the_output(runner: CliRunner, monkeypatch: pytest.MonkeyPatch, server: FakeServer) -> None:
    monkeypatch.setenv("LAKEHOUSE_SOURCE_PASSWORD", "src-secret")
    made = runner.invoke(app, ["lakebase", "replication", "subscription-create", "migrate", "--host", "db.example.com", "--source-database", "shop", "--user", "mig", "-p", "orders_pub"])
    assert made.exit_code == 0 and "src-secret" not in made.output and "created" in made.output, made.output
    sent = next(c[3] for c in server.calls if c[0] == "POST" and c[1].endswith("/replication/subscriptions"))
    assert sent["source"]["password"] == "src-secret" and sent["source"]["sslmode"] == "require" and sent["publications"] == ["orders_pub"]
    login = runner.invoke(app, ["lakebase", "replication", "login"])
    assert login.exit_code == 0 and login.stdout.strip().splitlines()[-1] == "Repl-once"
    cut = runner.invoke(app, ["lakebase", "replication", "cutover", "migrate"])
    assert cut.exit_code == 1 and "FAIL tables" in cut.output and "setval" in cut.output
    published = runner.invoke(app, ["lakebase", "replication", "publish", "--on"])
    assert published.exit_code == 0 and "restart" in published.output
    dropped = runner.invoke(app, ["lakebase", "replication", "subscription-drop", "migrate", "--force-local"])
    assert dropped.exit_code == 0 and "slot 'migrate'" in dropped.output
    assert json.loads(runner.invoke(app, ["lakebase", "replication", "subscriptions", "--json"]).output)[0]["tables"] == "1/2"
