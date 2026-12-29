# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse diagnostics issues|issue|trace|user|resolve|ignore|reopen`: find what went wrong and who it touched."""
import sys
from typing import Annotated, Any

import typer

from lakehouse_sdk import Client

from . import output
from .common import EnvOpt, JsonOpt, ProfileOpt, UrlOpt, open_client, wants_json

app = typer.Typer(help="Errors, request activity and per-person timelines: find what went wrong and who it touched.", no_args_is_help=True)

IssueArg = Annotated[str, typer.Argument(help="Issue number (12) or short id (LH-12).")]


def _issue_id(value: str) -> str:
    """`LH-12` and `12` both name issue 12."""
    v = value.strip()
    return v.split("-", 1)[1] if v.upper().startswith("LH-") else v


def _section(title: str, columns: list[str], rows: list[dict[str, Any]]) -> None:
    if rows:
        output.print_records(rows, columns, as_json=False, title=title)


@app.command("issues")
def issues(
    ctx: typer.Context,
    status: Annotated[str | None, typer.Option("--status", help="Comma list of new, ongoing, regressed, resolved, ignored.")] = None,
    type_: Annotated[str | None, typer.Option("--type", help="Comma list of client, server, background.")] = None,
    environment: Annotated[str | None, typer.Option("--environment", help="Only issues seen in this environment.")] = None,
    release: Annotated[str | None, typer.Option("--release", help="Only issues seen in this release.")] = None,
    since: Annotated[str | None, typer.Option("--since", help="Only issues seen since this time (ISO 8601, e.g. 2026-10-16T00:00:00Z).")] = None,
    sort: Annotated[str, typer.Option("--sort", help="last_seen, first_seen, count or users.")] = "last_seen",
    limit: Annotated[int, typer.Option("--limit", min=1, max=200, help="Most issues to show (1 to 200).")] = 50,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """List issues, newest activity first by default."""
    with open_client(ctx, url, env, profile) as lh:
        page = lh.diagnostics.issues(status=status, type=type_, environment=environment, release=release, since=since, sort=sort, limit=limit)
    if wants_json(ctx, as_json):
        output.print_json(page)
        return
    output.print_records(page["items"], ["short_id", "status", "type", "level", "title", "culprit", "count", "users", "last_seen", "assignee"], as_json=False)
    counts = page.get("counts", {})
    output.info(f"{len(page['items'])} of {page['total']} shown. " + ", ".join(f"{k} {v}" for k, v in counts.items()))


def _app_frames(lh: Client, issue: dict[str, Any]) -> list[dict[str, Any]]:
    """The application frames of the newest occurrence (library frames are left out)."""
    if not issue.get("occurrences"):
        return []
    detail = lh.diagnostics.occurrence(issue["id"], issue["occurrences"][0]["id"])
    return [f for f in detail.get("stack") or [] if f.get("app")][:8]


@app.command("issue")
def issue(
    ctx: typer.Context, issue_id: IssueArg,
    fixer: Annotated[bool, typer.Option("--fixer", help="Print only the markdown report for a developer or an AI assistant.")] = False,
    occurrence: Annotated[str | None, typer.Option("--occurrence", help="With --fixer: the occurrence to describe (default: the newest).")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Show one issue: its head, the top application frames and the last occurrence."""
    iid = _issue_id(issue_id)
    if occurrence is not None and not fixer:
        raise typer.BadParameter("--occurrence only works with --fixer.")
    with open_client(ctx, url, env, profile) as lh:
        if fixer:
            text = lh.diagnostics.fixer(iid, occurrence)
            if wants_json(ctx, as_json):
                output.print_json({"markdown": text})
            else:
                sys.stdout.write(text if text.endswith("\n") else text + "\n")
            return
        head = lh.diagnostics.issue(iid)
        frames = _app_frames(lh, head)
    if wants_json(ctx, as_json):
        output.print_json({**head, "app_frames": frames})
        return
    output.print_fields([(k, head.get(k)) for k in (
        "short_id", "title", "type", "source", "culprit", "level", "status", "assignee", "fix_ref", "count", "users", "environments", "releases",
        "first_seen", "last_seen", "resolved_at", "regressions")])
    _section("Top application frames", ["file", "function", "line", "col"], frames)
    occurrences = head.get("occurrences") or []
    if occurrences:
        _section("Last occurrence", ["id", "ts", "username", "environment", "release", "method", "route", "status", "duration_ms", "trace_id", "message"], occurrences[:1])
    _section("Affected people", ["username", "count", "last_seen"], (head.get("affected_users") or [])[:10])
    _section("Comments", ["ts", "author", "text"], head.get("comments") or [])
    output.info(f"Copy for a fixer: lakehouse diagnostics issue {head.get('short_id', issue_id)} --fixer")


@app.command("trace")
def trace(
    ctx: typer.Context, trace_id: Annotated[str, typer.Argument(help="An X-Trace-Id (32 hex) or X-Request-Id.")],
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Everything tied to one request: requests, errors, audit rows, runs and log lines."""
    with open_client(ctx, url, env, profile) as lh:
        t = lh.diagnostics.trace(trace_id)
    if wants_json(ctx, as_json):
        output.print_json(t)
        return
    empty = not any(t.get(k) for k in ("requests", "occurrences", "audit", "runs", "logs"))
    if empty:
        output.info(f"Nothing is recorded for {trace_id}. It may be older than the retention period or from another environment.")
        return
    output.print_fields([("trace_id", t.get("trace_id")), ("request_id", t.get("request_id"))])
    _section("Requests", ["ts", "method", "route", "status", "latency_ms", "username", "request_id"], t.get("requests") or [])
    _section("Errors", ["ts", "issue_id", "title", "route", "status", "message"], t.get("occurrences") or [])
    _section("Audit", ["ts", "actor", "action", "target_type", "target_name", "outcome"], t.get("audit") or [])
    _section("Runs", ["kind", "id", "name", "status", "started_at"], t.get("runs") or [])
    logs = t.get("logs") or []
    if logs:
        sys.stdout.write("\nLog lines\n" + "\n".join(str(row.get("line", "")) for row in logs) + "\n")
    if t.get("truncated"):
        output.info("The log lines were cut at the server's limit.")


def _resolve_user(lh: Client, who: str) -> str:
    """A username becomes its user id through the people list; anything that matches no username is used as an id."""
    page = lh.diagnostics.users(q=who, limit=200)
    for u in page["items"]:
        if u.get("user_id") == who:
            return who
    for u in page["items"]:
        if str(u.get("username", "")).lower() == who.lower():
            return str(u["user_id"])
    return who


@app.command("user")
def user(
    ctx: typer.Context, who: Annotated[str, typer.Argument(help="User id or username.")],
    types: Annotated[str | None, typer.Option("--types", help="Comma list of request, pageview, error, audit, action, report.")] = None,
    since: Annotated[str | None, typer.Option("--since", help="Only items since this time (ISO 8601).")] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=200, help="Most items to show (1 to 200).")] = 50,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Show one person's timeline, newest first. Needs the diagnostics.users.read permission, and the server records that you looked."""
    with open_client(ctx, url, env, profile) as lh:
        t = lh.diagnostics.user_timeline(_resolve_user(lh, who), types=types, since=since, limit=limit)
    if wants_json(ctx, as_json):
        output.print_json(t)
        return
    u = t.get("user") or {}
    output.print_fields([(k, u.get(k)) for k in ("user_id", "username", "display_name", "last_active", "requests", "errors")])
    _section("Sessions", ["session_id", "first_ts", "last_ts", "items", "errors", "routes"], t.get("sessions") or [])
    output.print_records(t.get("items") or [], ["ts", "type", "summary", "trace_id", "issue_id", "session_id"], as_json=False, title="Timeline")
    if t.get("next_before"):
        output.info("More items exist. Narrow with --since or --types, or raise --limit.")


def _set_state(ctx: typer.Context, issue_id: str, url: str | None, env: str | None, profile: str | None, as_json: bool, action: str,
               fix_ref: str | None = None) -> None:
    iid = _issue_id(issue_id)
    with open_client(ctx, url, env, profile) as lh:
        r = lh.diagnostics.resolve(iid, fix_ref) if action == "resolve" else getattr(lh.diagnostics, action)(iid)
    if wants_json(ctx, as_json):
        output.print_json(r)
        return
    output.info(f"{r.get('short_id', issue_id)} is now {r.get('status')}." + (f" Fix: {r['fix_ref']}" if r.get("fix_ref") else ""))


@app.command("resolve")
def resolve(ctx: typer.Context, issue_id: IssueArg,
            fix_ref: Annotated[str | None, typer.Option("--fix-ref", help="Where the fix is: a PR link, a commit or a note.")] = None,
            url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Mark an issue resolved. If it happens again in a later release it comes back as regressed. Running it twice changes nothing."""
    _set_state(ctx, issue_id, url, env, profile, as_json, "resolve", fix_ref)


@app.command("ignore")
def ignore(ctx: typer.Context, issue_id: IssueArg, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Ignore an issue: it stops alerting. Running it twice changes nothing."""
    _set_state(ctx, issue_id, url, env, profile, as_json, "ignore")


@app.command("reopen")
def reopen(ctx: typer.Context, issue_id: IssueArg, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Set a resolved or ignored issue back to ongoing."""
    _set_state(ctx, issue_id, url, env, profile, as_json, "reopen")
