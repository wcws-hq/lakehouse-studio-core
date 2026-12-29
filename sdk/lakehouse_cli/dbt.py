# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse dbt run|test|build`: start a dbt command on the server and follow it."""
import sys
from typing import Annotated, Any

import typer

from lakehouse_sdk import Client, LakehouseError

from . import output
from .common import EXIT_ERROR, EnvOpt, JsonOpt, ProfileOpt, UrlOpt, open_client, wants_json

app = typer.Typer(help="Run dbt commands in the environment's dbt project.", no_args_is_help=True)

SelectOpt = Annotated[str | None, typer.Option("--select", "-s", help="dbt node selection, for example 'my_model+' or 'tag:daily'.")]
ExcludeOpt = Annotated[str | None, typer.Option("--exclude", help="dbt node exclusion.")]
VarsOpt = Annotated[str | None, typer.Option("--vars", help="YAML or JSON mapping passed to dbt --vars, for example '{min_amount: 20}'.")]
ThreadsOpt = Annotated[int | None, typer.Option("--threads", min=1, max=16, help="Number of dbt threads.")]
FullRefreshOpt = Annotated[bool, typer.Option("--full-refresh", help="Rebuild incremental models and seeds from scratch.")]
PollOpt = Annotated[bool, typer.Option("--poll", help="Poll for the log every second instead of streaming it.")]
DetachOpt = Annotated[bool, typer.Option("--detach", help="Start the run, print its id and return without waiting.")]


def _follow(lh: Client, run_id: int, poll: bool) -> dict[str, Any]:
    """Prints the log as it grows and returns the finished run. Ctrl-C cancels the run on the server."""
    try:
        if poll:
            return lh.dbt_wait(run_id, on_log=lambda lines: sys.stdout.write("\n".join(lines) + "\n"))
        final: dict[str, Any] | None = None
        for event, data in lh.dbt_stream(run_id):
            if event == "log":
                sys.stdout.write("\n".join(data["lines"]) + "\n")
                sys.stdout.flush()
            elif event == "done":
                final = data
        return final or lh.dbt_wait(run_id)  # the stream closed early: finish by polling
    except KeyboardInterrupt:
        try:
            lh.dbt_cancel(run_id)
            output.info(f"Cancelled dbt run {run_id}.")
        except LakehouseError:
            output.info(f"Could not cancel dbt run {run_id}; it may already have finished.")
        raise


def _execute(ctx: typer.Context, command: str, *, select: str | None, exclude: str | None, full_refresh: bool, vars: str | None,
             threads: int | None, poll: bool, detach: bool, url: str | None, env: str | None, profile: str | None, as_json: bool) -> None:
    with open_client(ctx, url, env, profile) as lh:
        run = lh.dbt_start(command, select=select, exclude=exclude, full_refresh=full_refresh, vars=vars, threads=threads)
        output.info(f"dbt {command}: run {run['id']} started")
        if detach:
            if wants_json(ctx, as_json):
                output.print_json(run)
            return
        run = _follow(lh, run["id"], poll)
    counts = (run.get("summary") or {}).get("counts") or {}
    if wants_json(ctx, as_json):
        output.print_json(run)
    else:
        output.info(f"dbt {command} {run['status']}" + (": " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items())) if counts else ""))
    if run["status"] != "success":
        raise typer.Exit(EXIT_ERROR)


@app.command("run")
def dbt_run(
    ctx: typer.Context, select: SelectOpt = None, exclude: ExcludeOpt = None, full_refresh: FullRefreshOpt = False, vars: VarsOpt = None,
    threads: ThreadsOpt = None, poll: PollOpt = False, detach: DetachOpt = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """dbt run: build models. Streams the log; exits 1 when the run does not succeed."""
    _execute(ctx, "run", select=select, exclude=exclude, full_refresh=full_refresh, vars=vars, threads=threads, poll=poll, detach=detach,
             url=url, env=env, profile=profile, as_json=as_json)


@app.command("test")
def dbt_test(
    ctx: typer.Context, select: SelectOpt = None, exclude: ExcludeOpt = None, vars: VarsOpt = None, threads: ThreadsOpt = None,
    poll: PollOpt = False, detach: DetachOpt = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """dbt test: run the project's tests. Exits 1 when a test fails."""
    _execute(ctx, "test", select=select, exclude=exclude, full_refresh=False, vars=vars, threads=threads, poll=poll, detach=detach,
             url=url, env=env, profile=profile, as_json=as_json)


@app.command("build")
def dbt_build(
    ctx: typer.Context, select: SelectOpt = None, exclude: ExcludeOpt = None, full_refresh: FullRefreshOpt = False, vars: VarsOpt = None,
    threads: ThreadsOpt = None, poll: PollOpt = False, detach: DetachOpt = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """dbt build: seeds, models, snapshots and tests in dependency order."""
    _execute(ctx, "build", select=select, exclude=exclude, full_refresh=full_refresh, vars=vars, threads=threads, poll=poll, detach=detach,
             url=url, env=env, profile=profile, as_json=as_json)
