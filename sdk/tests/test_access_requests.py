# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`Client.access_requests` and `lakehouse access-requests ...` against an in-memory stand-in for /api/account/access-requests (no server is started)."""
import json
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from lakehouse_cli import access_requests as cli
from lakehouse_cli.main import app
from lakehouse_sdk import Client, LakehouseError, NotFound

BASE = "/api/account/access-requests"


def _req(rid: str, status: str = "pending", **extra: Any) -> dict[str, Any]:
    return {"id": rid, "name": "Ada Lovelace", "email": f"{rid}@acme.com", "company": "Acme", "status": status, "created_at": 1760000000, **extra}


class FakeServer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, str], Any]] = []
        self.requests = {"r1": _req("r1"), "r2": _req("r2", "declined"), "r3": _req("r3", "invited")}
        self.emailed = True
        self.denied = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, dict(request.url.params), body))
        if self.denied:
            return httpx.Response(403, json={"detail": "Missing permission: access_requests.manage"})
        if request.method == "GET" and path == BASE:
            status = request.url.params.get("status")
            items = [r for r in self.requests.values() if not status or r["status"] == status]
            return httpx.Response(200, json={"items": items, "total": len(items), "counts": {"pending": 1, "approved": 0, "declined": 1, "invited": 1}})
        rid = path.removeprefix(BASE + "/").split("/")[0]
        if not path.startswith(BASE + "/") or rid not in self.requests:
            return httpx.Response(404, json={"detail": "Request not found"})
        r = self.requests[rid]
        if request.method == "GET":
            return httpx.Response(200, json={**r, "history": [{"at": 1760000000, "actor": "system", "action": "created", "note": ""}]})
        if path.endswith("/approve"):
            if r["status"] == "invited":
                return httpx.Response(200, json={"request": r, "invite": {"id": "i0", "expires_at": 1760600000}, "link": None, "emailed": False, "email_error": None})
            r["status"] = "invited"
            return httpx.Response(200, json={"request": r, "invite": {"id": "i1", "expires_at": 1760600000},
                                             "link": None if self.emailed else "https://lh.test/invite/tok", "emailed": self.emailed,
                                             "email_error": None if self.emailed else "no mail server"})
        if path.endswith("/decline"):
            if r["status"] == "invited":
                return httpx.Response(409, json={"detail": "Already invited"})
            r["status"] = "declined"
            return httpx.Response(200, json={"request": r, "emailed": bool(body.get("message")) and self.emailed})
        return httpx.Response(404, json={"detail": "nope"})


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


def _client(server: FakeServer) -> Client:
    return Client("http://lakehouse.test", token="lks_x", env="qa", transport=httpx.MockTransport(server.handle))


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch, server: FakeServer) -> CliRunner:
    monkeypatch.setattr(cli, "open_client", lambda ctx, url=None, env=None, profile=None: _client(server))
    return CliRunner()


def test_list_sends_filters_and_skips_unset_ones(server: FakeServer) -> None:
    with _client(server) as lh:
        page = lh.access_requests.list(status="pending", q="ada", limit=10)
        lh.access_requests.list()
    assert [r["id"] for r in page["items"]] == ["r1"]
    assert server.calls[0][2] == {"status": "pending", "q": "ada", "limit": "10", "offset": "0"}
    assert server.calls[1][2] == {"limit": "50", "offset": "0"}
    assert server.calls[0][1] == BASE  # the account console is not per environment: no /__env prefix


def test_get_includes_history_and_unknown_id_is_not_found(server: FakeServer) -> None:
    with _client(server) as lh:
        assert lh.access_requests.get("r1")["history"][0]["action"] == "created"
        with pytest.raises(NotFound):
            lh.access_requests.get("nope")


def test_ids_are_escaped_in_the_path(server: FakeServer) -> None:
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path.decode())
        return httpx.Response(200, json={"id": "x"})

    with Client("http://lakehouse.test", token="lks_x", transport=httpx.MockTransport(handle)) as lh:
        lh.access_requests.get("../x")
    assert seen == [BASE + "/..%2Fx"]


def test_approve_twice_creates_nothing_the_second_time(server: FakeServer) -> None:
    with _client(server) as lh:
        first = lh.access_requests.approve("r1", message="welcome")
        second = lh.access_requests.approve("r1")
    assert first["request"]["status"] == "invited" and first["invite"]["id"] == "i1" and first["emailed"] is True
    assert second["invite"]["id"] == "i0" and second["emailed"] is False and second["link"] is None
    assert server.calls[0][3] == {"message": "welcome"}


def test_a_declined_request_can_still_be_approved(server: FakeServer) -> None:
    with _client(server) as lh:
        done = lh.access_requests.approve("r2")
    assert done["request"]["status"] == "invited" and done["invite"]["id"] == "i1"


def test_decline_is_a_no_op_twice_and_conflicts_for_invited(server: FakeServer) -> None:
    with _client(server) as lh:
        assert lh.access_requests.decline("r1", message="not now")["emailed"] is True
        assert lh.access_requests.decline("r1")["request"]["status"] == "declined"
        with pytest.raises(LakehouseError) as e:
            lh.access_requests.decline("r3")
    assert e.value.status == 409


def test_missing_permission_is_an_error(server: FakeServer) -> None:
    server.denied = True
    with _client(server) as lh, pytest.raises(LakehouseError) as e:
        lh.access_requests.approve("r1")
    assert e.value.status == 403


def test_list_command_table_and_json(runner: CliRunner) -> None:
    shown = runner.invoke(app, ["access-requests", "list", "--status", "pending"])
    assert shown.exit_code == 0 and "r1@acme.com" in shown.output and "r2@acme.com" not in shown.output
    rows = json.loads(runner.invoke(app, ["access-requests", "list", "--json"]).stdout)
    assert rows["total"] == 3 and rows["counts"]["pending"] == 1


def test_list_command_rejects_a_limit_out_of_range(runner: CliRunner) -> None:
    assert runner.invoke(app, ["access-requests", "list", "--limit", "0"]).exit_code == 2
    assert runner.invoke(app, ["access-requests", "list", "--limit", "201"]).exit_code == 2


def test_approve_command_prints_the_link_only_when_the_email_failed(runner: CliRunner, server: FakeServer) -> None:
    server.emailed = False
    r = runner.invoke(app, ["access-requests", "approve", "r1", "--message", "hi"])
    assert r.exit_code == 0 and "https://lh.test/invite/tok" in r.stdout
    again = runner.invoke(app, ["access-requests", "approve", "r1"])
    assert again.exit_code == 0 and "https://lh.test/invite/tok" not in again.stdout
    assert "already invited" in again.output


def test_decline_command_and_failures(runner: CliRunner, server: FakeServer) -> None:
    ok = runner.invoke(app, ["access-requests", "decline", "r1", "-m", "sorry"])
    assert ok.exit_code == 0 and "Declined r1@acme.com" in ok.output
    assert runner.invoke(app, ["access-requests", "decline", "r3"]).exit_code != 0
    assert runner.invoke(app, ["access-requests", "approve", "missing"]).exit_code != 0
    server.denied = True
    assert runner.invoke(app, ["access-requests", "list"]).exit_code != 0
