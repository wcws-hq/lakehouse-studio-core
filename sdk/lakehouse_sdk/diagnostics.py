# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`Client.diagnostics`: grouped errors (issues), request activity, traces and per-person timelines.

    with Client.from_config() as lh:
        for i in lh.diagnostics.issues(status="new,regressed", type="server")["items"]:
            print(i["short_id"], i["title"], i["count"])
        print(lh.diagnostics.fixer(12))        # markdown to paste into a ticket or hand to an assistant
        lh.diagnostics.resolve(12, fix_ref="https://example.test/pr/9")

Every method returns the server's JSON as plain dicts (shapes: `/api/diagnostics`, see docs/diagnostics.md), except `fixer`, which
returns the markdown string. The token needs `diagnostics.read` for reads, `diagnostics.users.read` for `users`, `user_timeline` and the
`user` filters, and `diagnostics.manage` for `resolve`, `ignore`, `reopen`, `assign` and `comment`. Errors are the SDK's usual ones."""
from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

if TYPE_CHECKING:
    from .client import Client

BASE = "/api/diagnostics"
_TIMEOUT = 30.0  # every call is a bounded query; nothing here streams


def _seg(value: str | int) -> str:
    return quote(str(value), safe="")


def _csv(value: str | Iterable[str] | None) -> str | None:
    """A comma list parameter given as text or as several values."""
    if value is None or isinstance(value, str):
        return value or None
    return ",".join(value) or None


class Diagnostics:
    def __init__(self, client: "Client") -> None:
        self._c = client

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        return self._c.call(method, BASE + path, timeout=_TIMEOUT, **kwargs)

    # ---------------------------------------------------------------------------------------------- issues

    def issues(self, *, status: str | Iterable[str] | None = None, type: str | Iterable[str] | None = None, environment: str | None = None,
               release: str | None = None, user: str | None = None, route: str | None = None, q: str | None = None,
               since: str | None = None, until: str | None = None, sort: str | None = None, order: str | None = None,
               limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """`{"items": [...], "total", "limit", "offset", "counts": {new, ongoing, resolved, ignored, regressed}}`. `status` and `type` take a
        comma list or several values. `since` and `until` are ISO 8601 times. `sort` is last_seen, first_seen, count or users. `user` needs `diagnostics.users.read`."""
        return self._call("GET", "/issues", params={
            "status": _csv(status), "type": _csv(type), "environment": environment, "release": release, "user": user, "route": route, "q": q,
            "since": since, "until": until, "sort": sort, "order": order, "limit": limit, "offset": offset})

    def issue(self, issue_id: int | str) -> dict[str, Any]:
        """One issue with its first and recent occurrences, affected users, comments, history, audit rows and trace ids."""
        return self._call("GET", f"/issues/{_seg(issue_id)}")

    def occurrence(self, issue_id: int | str, occurrence_id: int | str) -> dict[str, Any]:
        """One occurrence with its stack, breadcrumbs, request and client details."""
        return self._call("GET", f"/issues/{_seg(issue_id)}/occurrences/{_seg(occurrence_id)}")

    def fixer(self, issue_id: int | str, occurrence: int | str | None = None) -> str:
        """The compact markdown report for a developer or an assistant. `occurrence` picks one occurrence (default: the newest)."""
        return self._call("GET", f"/issues/{_seg(issue_id)}/fixer", params={"occurrence": occurrence})["markdown"]

    def _patch(self, issue_id: int | str, body: dict[str, Any]) -> dict[str, Any]:
        return self._call("PATCH", f"/issues/{_seg(issue_id)}", json=body)

    def resolve(self, issue_id: int | str, fix_ref: str | None = None) -> dict[str, Any]:
        """Marks the issue resolved, optionally recording where the fix is (a PR link, commit or text). Repeating it changes nothing."""
        body: dict[str, Any] = {"status": "resolved"}
        if fix_ref is not None:
            body["fix_ref"] = fix_ref
        return self._patch(issue_id, body)

    def ignore(self, issue_id: int | str) -> dict[str, Any]:
        """Marks the issue ignored: it stops alerting. Repeating it changes nothing."""
        return self._patch(issue_id, {"status": "ignored"})

    def reopen(self, issue_id: int | str) -> dict[str, Any]:
        """Sets a resolved or ignored issue back to ongoing. Repeating it changes nothing."""
        return self._patch(issue_id, {"status": "ongoing"})

    def assign(self, issue_id: int | str, username: str | None) -> dict[str, Any]:
        """Assigns the issue to a username, or to nobody with None."""
        return self._patch(issue_id, {"assignee": username})

    def comment(self, issue_id: int | str, text: str, client_id: str | None = None) -> dict[str, Any]:
        """Adds a comment (1 to 2000 characters). The same `client_id` sent twice returns the first comment, so a retry never doubles it;
        one is generated when you give none."""
        return self._call("POST", f"/issues/{_seg(issue_id)}/comments", json={"text": text, "client_id": client_id or uuid.uuid4().hex[:32]})

    # ---------------------------------------------------------------------------------------------- overview, activity, trace

    def overview(self, *, range: str = "24h", environment: str | None = None) -> dict[str, Any]:
        """Series, totals, top issues, slowest routes and health for `range` (24h, 7d or 30d)."""
        return self._call("GET", "/overview", params={"range": range, "environment": environment})

    def activity(self, *, since: str | None = None, until: str | None = None, method: str | None = None, route: str | None = None,
                 status: str | int | None = None, trace_id: str | None = None, user: str | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """Request log rows, newest first. `status` is 2xx, 3xx, 4xx, 5xx or one code. Person fields are empty without `diagnostics.users.read`."""
        return self._call("GET", "/activity", params={
            "since": since, "until": until, "method": method, "route": route, "status": status, "trace_id": trace_id, "user": user,
            "limit": limit, "offset": offset})

    def trace(self, trace_or_request_id: str) -> dict[str, Any]:
        """Everything tied to one X-Trace-Id or X-Request-Id: requests, errors, audit rows, runs and log lines. An unknown id gives empty lists."""
        return self._call("GET", f"/trace/{_seg(trace_or_request_id)}")

    # ---------------------------------------------------------------------------------------------- people

    def users(self, *, q: str | None = None, since: str | None = None, sort: str | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """People with activity. `sort` is last_active, errors or requests."""
        return self._call("GET", "/users", params={"q": q, "since": since, "sort": sort, "limit": limit, "offset": offset})

    def user_timeline(self, user_id: str, *, types: str | Iterable[str] | None = None, since: str | None = None, until: str | None = None,
                      route: str | None = None, session_id: str | None = None, before: str | None = None, limit: int = 50) -> dict[str, Any]:
        """One person's timeline, newest first. `types` are request, pageview, error, audit, action and report. Pass the answer's
        `next_before` as `before` for the next page. The server audits every read."""
        return self._call("GET", f"/users/{_seg(user_id)}/timeline", params={
            "types": _csv(types), "since": since, "until": until, "route": route, "session_id": session_id, "before": before, "limit": limit})

    # ---------------------------------------------------------------------------------------------- settings and reports

    def settings(self) -> dict[str, Any]:
        """The workspace diagnostics settings. The forwarder DSN is never returned, only a hint."""
        return self._call("GET", "/settings")

    def report(self, message: str = "", trace_id: str | None = None, client_id: str | None = None) -> dict[str, Any]:
        """Files a problem report (up to 2000 characters) as the signed-in person. `{"id", "created"}`: the same `client_id` again returns the
        first report with `created` false. One is generated when you give none."""
        body: dict[str, Any] = {"client_id": client_id or uuid.uuid4().hex[:32], "message": message}
        if trace_id:
            body["trace_id"] = trace_id
        return self._call("POST", "/reports", json=body)
