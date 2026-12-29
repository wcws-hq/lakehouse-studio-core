# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse access-requests list|approve|decline`: review requests from the public request form (account admins)."""
from typing import Annotated

import typer

from . import output
from .common import EnvOpt, JsonOpt, ProfileOpt, UrlOpt, open_client, wants_json

app = typer.Typer(help="Review requests for access sent through the public request form.", no_args_is_help=True)

MessageOpt = Annotated[str, typer.Option("--message", "-m", help="Optional note, up to 500 characters.")]


@app.command("list")
def list_requests(
    ctx: typer.Context,
    status: Annotated[str | None, typer.Option("--status", help="pending, approved, declined or invited.")] = None,
    q: Annotated[str | None, typer.Option("--q", help="Search name, email and company.")] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=200, help="Most requests to show (1 to 200).")] = 50,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """List access requests, newest first."""
    with open_client(ctx, url, env, profile) as lh:
        page = lh.access_requests.list(status=status, q=q, limit=limit)
    if wants_json(ctx, as_json):
        output.print_json(page)
        return
    output.print_records(page["items"], ["id", "status", "name", "email", "company", "created_at"], as_json=False)
    counts = page.get("counts", {})
    output.info(f"{len(page['items'])} of {page['total']} shown. " + ", ".join(f"{k} {v}" for k, v in counts.items()))


@app.command("approve")
def approve(ctx: typer.Context, request_id: Annotated[str, typer.Argument(help="Request id.")], message: MessageOpt = "",
            url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Approve a request: creates an invitation with the default role and emails it. When the email cannot be sent the link is printed."""
    with open_client(ctx, url, env, profile) as lh:
        r = lh.access_requests.approve(request_id, message=message)
    if wants_json(ctx, as_json):
        output.print_json(r)
        return
    who = r["request"]["email"]
    if r.get("emailed"):
        output.info(f"Approved {who}. The invitation was emailed.")
    elif r.get("link"):
        output.info(f"Approved {who}. The email could not be sent ({r.get('email_error') or 'no mail server'}). Share this link:")
        typer.echo(r["link"])
    else:
        output.info(f"{who} was already invited. Nothing changed.")


@app.command("decline")
def decline(ctx: typer.Context, request_id: Annotated[str, typer.Argument(help="Request id.")], message: MessageOpt = "",
            url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Decline a request. The message is emailed only when given and a mail server is configured."""
    with open_client(ctx, url, env, profile) as lh:
        r = lh.access_requests.decline(request_id, message=message)
    if wants_json(ctx, as_json):
        output.print_json(r)
        return
    output.info(f"Declined {r['request']['email']}." + (" The message was emailed." if r.get("emailed") else ""))
