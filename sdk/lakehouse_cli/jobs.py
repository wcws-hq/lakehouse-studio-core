# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse jobs list|run|status|logs`."""
import sys
import time
from datetime import datetime
from typing import Annotated, Any

import typer

from lakehouse_sdk import Client

from . import output
from .common import EXIT_ERROR, EnvOpt, JsonOpt, ProfileOpt, UrlOpt, open_client, wants_json

app = typer.Typer(help="List, start and follow jobs.", no_args_is_help=True)

_ACTIVE = {"pending", "running"}


def _when(ms: int | None) -> str | None:
    return datetime.fromtimestamp(ms / 1000).astimezone().strftime("%Y-%m-%d %H:%M:%S") if ms else None


def _seconds(run: dict[str, Any]) -> str | None:
    if not run.get("start_time"):
        return None
    end = run.get("end_time") or int(time.time() * 1000)
    return f"{(end - run['start_time']) / 1000:.1f}s"


@app.command("list")
def jobs_list(
    ctx: typer.Context,
    q: Annotated[str | None, typer.Option("--search", "-q", help="Only jobs whose name contains this text.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """List jobs with the state of their latest run."""
    with open_client(ctx, url, env, profile) as lh:
        jobs = lh.jobs_list(q=q)
    if wants_json(ctx, as_json):
        output.print_json(jobs)
        return
    rows = [{"id": j["id"], "name": j["name"], "kind": j["kind"], "owner": j.get("owner"),
             "schedule": (j.get("schedule") or {}).get("cron") if isinstance(j.get("schedule"), dict) else None,
             "last_run": (j.get("recent_runs") or [{}])[0].get("status"), "last_run_at": _when((j.get("recent_runs") or [{}])[0].get("created_at"))}
            for j in jobs]
    output.print_records(rows, ["id", "name", "kind", "owner", "schedule", "last_run", "last_run_at"], as_json=False)


def _params(pairs: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise typer.BadParameter(f"'{pair}' is not name=value", param_hint="--param")
        out[key] = value
    return out


@app.command("run")
def jobs_run(
    ctx: typer.Context,
    job: Annotated[str, typer.Argument(help="Job id or name.")],
    param: Annotated[list[str] | None, typer.Option("--param", "-p", help="Job parameter as name=value. Repeat for several.")] = None,
    wait: Annotated[bool, typer.Option("--wait", help="Wait for the run to end; exit 1 unless it succeeded.")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Start a job run now."""
    parameters = _params(param or [])
    with open_client(ctx, url, env, profile) as lh:
        found = lh.find_job(job)
        run = lh.job_run(found["id"], parameters)
        output.info(f"Started run {run['id']} of '{found['name']}' (#{found['id']}).")
        if wait:
            last = {"status": None}

            def show(r: dict[str, Any]) -> None:
                if r["status"] != last["status"]:
                    last["status"] = r["status"]
                    output.info(f"run {r['id']}: {r['status']}")

            run = lh.job_wait(run["id"], on_update=show)
    if wants_json(ctx, as_json):
        output.print_json(run)
    elif not wait:
        sys.stdout.write(f"{run['id']}\n")
    if wait and run["status"] != "success":
        if run.get("error"):
            output.info(f"error: {run['error']}")
        raise typer.Exit(EXIT_ERROR)


@app.command("status")
def jobs_status(
    ctx: typer.Context,
    run_id: Annotated[int, typer.Argument(help="Run id, printed by `jobs run`.")],
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Show a run and the state of each of its tasks."""
    with open_client(ctx, url, env, profile) as lh:
        run = lh.job_run_get(run_id)
    if wants_json(ctx, as_json):
        output.print_json(run)
        return
    output.print_fields([("run", run["id"]), ("job", f"{run['job_name']} (#{run['job_id']})"), ("status", run["status"]), ("trigger", run.get("trigger")),
                         ("run as", run.get("run_as")), ("started", _when(run.get("start_time"))), ("duration", _seconds(run)), ("error", run.get("error"))])
    output.print_table(["task", "type", "status", "attempt", "duration", "error"],
                       [[t["task_key"], t["type"], t["status"], t.get("attempt"), _seconds(t), t.get("error")] for t in run["tasks"]])


def _print_new(lh: Client, run_id: int, keys: list[str], offsets: dict[str, int], labelled: bool) -> bool:
    printed = False
    for key in keys:
        log = lh.job_log(run_id, key, offsets[key])
        offsets[key] = log["offset"]
        if log["text"]:
            printed = True
            if labelled:
                sys.stdout.write(f"==> {key} <==\n")
            sys.stdout.write(log["text"] if log["text"].endswith("\n") else log["text"] + "\n")
            sys.stdout.flush()
    return printed


@app.command("logs")
def jobs_logs(
    ctx: typer.Context,
    run_id: Annotated[int, typer.Argument(help="Run id.")],
    task: Annotated[str | None, typer.Option("--task", "-t", help="Only this task (its task key). Default: every task.")] = None,
    follow: Annotated[bool, typer.Option("--follow", "-f", help="Keep printing until the run ends.")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
) -> None:
    """Print the logs of a run's tasks."""
    with open_client(ctx, url, env, profile) as lh:
        run = lh.job_run_get(run_id)
        keys = [task] if task else [t["task_key"] for t in run["tasks"]]
        offsets = dict.fromkeys(keys, 0)
        labelled = len(keys) > 1
        try:
            _print_new(lh, run_id, keys, offsets, labelled)
            while follow and run["status"] in _ACTIVE:
                time.sleep(1.0)
                run = lh.job_run_get(run_id)
                _print_new(lh, run_id, keys, offsets, labelled)
        except KeyboardInterrupt:
            output.info("stopped following (the run continues)")
            raise typer.Exit(130) from None
