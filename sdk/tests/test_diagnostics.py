# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`Client.diagnostics` and `lakehouse diagnostics ...` against an in-memory stand-in for /api/diagnostics (no server is started)."""
import json
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from lakehouse_cli import diagnostics as cli
from lakehouse_cli.main import app
from lakehouse_sdk import Client, NotFound, PermissionDenied

BASE = "/api/diagnostics"
MARKDOWN = "# LH-12 KeyError: 'name'\n\n- fingerprint: abc\n- look up: `lakehouse diagnostics trace t1`\n"
TRACE = "a" * 32


def _occ(oid: int = 101) -> dict[str, Any]:
    return {"id": oid, "ts": "2026-10-16T10:00:00+00:00", "trace_id": TRACE, "request_id": "r-1", "user_id": "u1", "username": "ada", "role": "Admin",
            "environment": "dev", "release": "1.4.2", "route": "/api/jobs/{job_id}", "method": "GET", "status": 500, "duration_ms": 12,
            "session_id": None, "message": "KeyError: 'name'", "is_first": False}


def _issue(iid: int = 12, status: str = "new") -> dict[str, Any]:
    return {"id": iid, "short_id": f"LH-{iid}", "fingerprint": "f" * 40, "type": "server", "source": "api", "title": "KeyError: 'name'",
            "culprit": "GET /api/jobs/{job_id}", "level": "error", "status": status, "first_seen": "2026-10-15T10:00:00+00:00",
            "last_seen": "2026-10-16T10:00:00+00:00", "count": 5, "users": 2, "environments": ["dev"], "releases": ["1.4.2"], "assignee": None,
            "fix_ref": None, "resolved_at": None, "regressions": 0, "comments": 0, "trend": []}


class FakeServer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, str], Any]] = []
        self.issues = {12: _issue(12), 13: _issue(13, "resolved")}
        self.denied = False
        self.comments: dict[str, dict[str, Any]] = {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/__env/qa")
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, dict(request.url.params), body))
        if self.denied:
            return httpx.Response(403, json={"detail": "Missing permission: diagnostics.read"})
        rest = path.removeprefix(BASE)
        if request.method == "GET" and rest == "/issues":
            items = list(self.issues.values())
            return httpx.Response(200, json={"items": items, "total": len(items), "limit": 50, "offset": 0,
                                             "counts": {"new": 1, "ongoing": 0, "resolved": 1, "ignored": 0, "regressed": 0}})
        if rest.startswith("/issues/"):
            parts = rest.split("/")[2:]
            if not parts[0].isdigit() or int(parts[0]) not in self.issues:
                return httpx.Response(404, json={"detail": "Issue not found"})
            issue = self.issues[int(parts[0])]
            if request.method == "GET" and len(parts) == 1:
                return httpx.Response(200, json={**issue, "first_occurrence": _occ(1), "occurrences": [_occ()], "affected_users": [
                    {"user_id": "u1", "username": "ada", "count": 3, "last_seen": "2026-10-16T10:00:00+00:00"}],
                    "comments": [], "history": [], "audit": [], "trace_ids": [TRACE]})
            if request.method == "GET" and parts[1:] == ["occurrences", "101"]:
                return httpx.Response(200, json={**_occ(), "stack": [
                    {"file": "app/routers/jobs.py", "function": "get_job", "line": 40, "col": 4, "app": True},
                    {"file": "starlette/routing.py", "function": "app", "line": 9, "col": 1, "app": False}]})
            if request.method == "GET" and parts[1:] == ["fixer"]:
                return httpx.Response(200, json={"markdown": MARKDOWN})
            if request.method == "PATCH":
                if "status" in body:
                    issue["status"] = body["status"]
                if "fix_ref" in body:
                    issue["fix_ref"] = body["fix_ref"]
                if "assignee" in body:
                    issue["assignee"] = body["assignee"]
                return httpx.Response(200, json=issue)
            if request.method == "POST" and parts[1:] == ["comments"]:
                first = self.comments.setdefault(body["client_id"], {"id": len(self.comments) + 1, "ts": "2026-10-16T10:00:00+00:00", "author": "ada", "text": body["text"]})
                return httpx.Response(200, json=first)
        if request.method == "GET" and rest.startswith("/trace/"):
            if rest.endswith("/nothing"):
                return httpx.Response(200, json={"trace_id": "nothing", "request_id": None, "requests": [], "occurrences": [], "audit": [], "runs": [], "logs": [], "truncated": False})
            return httpx.Response(200, json={
                "trace_id": TRACE, "request_id": "r-1",
                "requests": [{"ts": "t", "method": "GET", "route": "/api/jobs/{job_id}", "status": 500, "latency_ms": 12, "username": "ada", "request_id": "r-1"}],
                "occurrences": [{**_occ(), "issue_id": 12, "title": "KeyError: 'name'"}],
                "audit": [{"ts": "t", "actor": "ada", "action": "job.read", "target_type": "job", "target_name": "etl", "outcome": "ok"}],
                "runs": [{"kind": "job_run", "id": "9", "status": "failed", "started_at": "t", "name": "etl", "link": "/jobs/1"}],
                "logs": [{"line": "boom at step 3"}], "truncated": False})
        if request.method == "GET" and rest == "/users":
            q = request.url.params.get("q", "")
            people = [{"user_id": "u1", "username": "ada", "display_name": "Ada", "last_active": "t", "requests": 4, "errors": 1, "page_views": 2, "sessions": 1}]
            return httpx.Response(200, json={"items": [p for p in people if q.lower() in p["username"]], "total": 1, "limit": 50, "offset": 0})
        if request.method == "GET" and rest == "/users/u1/timeline":
            return httpx.Response(200, json={
                "user": {"user_id": "u1", "username": "ada", "display_name": "Ada", "last_active": "t", "errors": 1, "requests": 4},
                "items": [{"ts": "2026-10-16T10:00:00+00:00", "type": "request", "session_id": "s1", "summary": "GET /api/jobs 200 12ms", "trace_id": TRACE, "issue_id": None}],
                "next_before": "cur", "sessions": [{"session_id": "s1", "first_ts": "a", "last_ts": "b", "items": 1, "errors": 0, "routes": 1}]})
        if request.method == "GET" and rest == "/settings":
            return httpx.Response(200, json={"enabled": True})
        if request.method == "POST" and rest == "/reports":
            return httpx.Response(201, json={"id": 1, "created": True})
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


def test_issues_encodes_filters_and_skips_unset_ones(server: FakeServer) -> None:
    with _client(server) as lh:
        page = lh.diagnostics.issues(status=["new", "regressed"], type="server,background", since="2026-10-16T00:00:00+00:00", route="/jobs & co", limit=10, offset=20)
    assert page["total"] == 2 and page["counts"]["new"] == 1
    method, path, params, _ = server.calls[0]
    assert (method, path) == ("GET", BASE + "/issues")
    assert params == {"status": "new,regressed", "type": "server,background", "since": "2026-10-16T00:00:00+00:00", "route": "/jobs & co", "limit": "10", "offset": "20"}


def test_issue_detail_and_occurrence(server: FakeServer) -> None:
    with _client(server) as lh:
        assert lh.diagnostics.issue(12)["trace_ids"] == [TRACE]
        assert lh.diagnostics.occurrence(12, 101)["stack"][0]["app"] is True


def test_unknown_issue_is_not_found_and_missing_permission_is_denied(server: FakeServer) -> None:
    with _client(server) as lh:
        with pytest.raises(NotFound):
            lh.diagnostics.issue(999)
    server.denied = True
    with _client(server) as lh:
        with pytest.raises(PermissionDenied) as e:
            lh.diagnostics.issues()
    assert e.value.status == 403


def test_fixer_returns_the_markdown_untouched_and_passes_the_occurrence(server: FakeServer) -> None:
    with _client(server) as lh:
        assert lh.diagnostics.fixer(12) == MARKDOWN
        assert lh.diagnostics.fixer(12, occurrence=101) == MARKDOWN
    assert server.calls[0][2] == {} and server.calls[1][2] == {"occurrence": "101"}


def test_ids_are_escaped_in_the_path() -> None:
    seen: list[bytes] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path)
        return httpx.Response(200, json={})

    with Client("http://lakehouse.test", token="lks_x", transport=httpx.MockTransport(handle)) as lh:
        lh.diagnostics.trace("../x y")
    assert seen == [(BASE + "/trace/..%2Fx%20y").encode()]


def test_resolve_twice_sends_the_same_request_and_keeps_the_result(server: FakeServer) -> None:
    with _client(server) as lh:
        first = lh.diagnostics.resolve(12, fix_ref="https://git.test/pr/9")
        second = lh.diagnostics.resolve(12, fix_ref="https://git.test/pr/9")
    assert first == second and second["status"] == "resolved" and second["fix_ref"] == "https://git.test/pr/9"
    assert server.calls[0] == server.calls[1] == ("PATCH", BASE + "/issues/12", {}, {"status": "resolved", "fix_ref": "https://git.test/pr/9"})


def test_resolve_without_a_fix_ref_does_not_send_one_and_ignore_reopen_assign(server: FakeServer) -> None:
    with _client(server) as lh:
        lh.diagnostics.resolve(12)
        assert lh.diagnostics.ignore(12)["status"] == "ignored"
        assert lh.diagnostics.reopen(12)["status"] == "ongoing"
        assert lh.diagnostics.assign(12, "ada")["assignee"] == "ada"
        assert lh.diagnostics.assign(12, None)["assignee"] is None
    assert [c[3] for c in server.calls] == [{"status": "resolved"}, {"status": "ignored"}, {"status": "ongoing"}, {"assignee": "ada"}, {"assignee": None}]


def test_comment_retry_with_the_same_client_id_returns_the_first(server: FakeServer) -> None:
    with _client(server) as lh:
        a = lh.diagnostics.comment(12, "looking", client_id="abcdefgh1")
        b = lh.diagnostics.comment(12, "looking again", client_id="abcdefgh1")
        generated = lh.diagnostics.comment(12, "x")
    assert a == b and a["text"] == "looking"
    assert 8 <= len(generated["id"] and server.calls[2][3]["client_id"]) <= 40


def test_trace_users_timeline_settings_and_report(server: FakeServer) -> None:
    with _client(server) as lh:
        assert lh.diagnostics.trace(TRACE)["logs"] == [{"line": "boom at step 3"}]
        assert lh.diagnostics.users(q="ad", sort="errors")["items"][0]["user_id"] == "u1"
        tl = lh.diagnostics.user_timeline("u1", types=["request", "error"], since="2026-10-16T00:00:00+00:00", before="c0", limit=5)
        assert tl["next_before"] == "cur"
        assert lh.diagnostics.settings() == {"enabled": True}
        assert lh.diagnostics.report("it broke", trace_id=TRACE, client_id="abcdefgh1") == {"id": 1, "created": True}
    assert server.calls[1][2] == {"q": "ad", "sort": "errors", "limit": "50", "offset": "0"}
    assert server.calls[2][2] == {"types": "request,error", "since": "2026-10-16T00:00:00+00:00", "before": "c0", "limit": "5"}
    assert server.calls[4][3] == {"client_id": "abcdefgh1", "message": "it broke", "trace_id": TRACE}


def test_issues_command_table_json_and_filters(runner: CliRunner, server: FakeServer) -> None:
    shown = runner.invoke(app, ["diagnostics", "issues", "--status", "new,regressed", "--type", "server", "--sort", "count", "--limit", "5"])
    assert shown.exit_code == 0, shown.output
    assert "LH-12" in shown.stdout and "KeyError" in shown.stdout
    assert server.calls[0][2] == {"status": "new,regressed", "type": "server", "sort": "count", "limit": "5", "offset": "0"}
    rows = json.loads(runner.invoke(app, ["diagnostics", "issues", "--json"]).stdout)
    assert rows["total"] == 2


def test_issues_command_rejects_a_limit_out_of_range(runner: CliRunner) -> None:
    assert runner.invoke(app, ["diagnostics", "issues", "--limit", "0"]).exit_code == 2
    assert runner.invoke(app, ["diagnostics", "issues", "--limit", "201"]).exit_code == 2


def test_issue_command_shows_head_frames_and_accepts_a_short_id(runner: CliRunner, server: FakeServer) -> None:
    r = runner.invoke(app, ["diagnostics", "issue", "LH-12"])
    assert r.exit_code == 0, r.output
    assert "KeyError: 'name'" in r.stdout and "get_job" in r.stdout and "starlette" not in r.stdout
    assert [c[1] for c in server.calls] == [BASE + "/issues/12", BASE + "/issues/12/occurrences/101"]


def test_issue_fixer_prints_only_the_markdown(runner: CliRunner) -> None:
    r = runner.invoke(app, ["diagnostics", "issue", "12", "--fixer"])
    assert r.exit_code == 0 and r.stdout == MARKDOWN
    assert json.loads(runner.invoke(app, ["diagnostics", "issue", "12", "--fixer", "--json"]).stdout) == {"markdown": MARKDOWN}
    assert runner.invoke(app, ["diagnostics", "issue", "12", "--occurrence", "1"]).exit_code == 2


def test_trace_command_prints_every_section_and_handles_empty(runner: CliRunner) -> None:
    r = runner.invoke(app, ["diagnostics", "trace", TRACE])
    assert r.exit_code == 0, r.output
    for needle in ("Requests", "Errors", "Audit", "Runs", "boom at step 3", "job.read"):
        assert needle in r.stdout
    assert runner.invoke(app, ["diagnostics", "trace", "nothing"]).exit_code == 0
    assert json.loads(runner.invoke(app, ["diagnostics", "trace", TRACE, "--json"]).stdout)["request_id"] == "r-1"


def test_user_command_resolves_a_username_and_prints_the_timeline(runner: CliRunner, server: FakeServer) -> None:
    r = runner.invoke(app, ["diagnostics", "user", "Ada", "--types", "request", "--limit", "5"])
    assert r.exit_code == 0, r.output
    assert "GET /api/jobs 200 12ms" in r.stdout and "s1" in r.stdout
    assert [c[1] for c in server.calls] == [BASE + "/users", BASE + "/users/u1/timeline"]
    assert server.calls[1][2] == {"types": "request", "limit": "5"}


def test_resolve_ignore_reopen_commands_and_failures(runner: CliRunner, server: FakeServer) -> None:
    ok = runner.invoke(app, ["diagnostics", "resolve", "LH-12", "--fix-ref", "PR 9"])
    assert ok.exit_code == 0 and "resolved" in ok.output and "PR 9" in ok.output
    assert server.calls[0][3] == {"status": "resolved", "fix_ref": "PR 9"}
    assert "ignored" in runner.invoke(app, ["diagnostics", "ignore", "12"]).output
    assert "ongoing" in runner.invoke(app, ["diagnostics", "reopen", "12"]).output
    assert runner.invoke(app, ["diagnostics", "resolve", "999"]).exit_code != 0
    server.denied = True
    assert runner.invoke(app, ["diagnostics", "issues"]).exit_code != 0


def test_help_lists_the_commands() -> None:
    r = CliRunner().invoke(app, ["diagnostics", "--help"])
    assert r.exit_code == 0
    for name in ("issues", "issue", "trace", "user", "resolve", "ignore", "reopen"):
        assert name in r.stdout
