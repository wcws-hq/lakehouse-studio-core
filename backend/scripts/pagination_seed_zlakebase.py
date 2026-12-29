# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Arrivals of the Managed PostgreSQL lists that page by keyset tokens, for scripts/check_pagination.py. Loaded after the compute seed (the `z` in the name), which starts the managed
PostgreSQL instance `postgres`, runs the backups and binds `{instance}`: this module only adds rows at the head of those lists while a reader pages them."""
import itertools
import time

BASE = "/api/lakebase/postgres"
WAIT_SECONDS = 240
ROUTES = "/api/lakebase/{instance}"
_table_numbers = itertools.count(999, -1)  # each arriving table sorts before the one before it, so it lands at the head of the objects list
_clones = itertools.count(10)


def _accepted(ctx, path: str, body: dict) -> dict:
    """POST that answers 202 (a background run); `ctx.post` takes 200 and 201 only."""
    r = ctx.client.post(path, headers=ctx.OWNER, json=body)
    if r.status_code not in (200, 201, 202):
        raise RuntimeError(f"POST {path} -> {r.status_code} {r.text[:120]}")
    return r.json()


def _finished(ctx, path: str) -> dict:
    """Poll a background row until it is no longer running (a second backup or restore is refused while one runs)."""
    end = time.time() + WAIT_SECONDS
    while time.time() < end:
        row = ctx.get(path).json()
        if row["status"] != "running":
            return row
        time.sleep(0.5)
    raise RuntimeError(f"{path} still running after {WAIT_SECONDS} seconds")


def _backup_run(ctx) -> None:
    started = _accepted(ctx, f"{BASE}/backups/run", {"type": "incr"})
    _finished(ctx, f"{BASE}/backups/runs/{started['run']['id']}")


def _check(ctx) -> None:
    ctx.post(f"{BASE}/backups/check", {})


def _clone(ctx) -> None:
    job = _accepted(ctx, f"{BASE}/backups/restore", {"mode": "new_instance", "target_type": "latest", "name": f"cmpclone{next(_clones)}"})["job"]
    _finished(ctx, f"{BASE}/backups/restores/{job['id']}")


def _table(ctx) -> None:
    from app.lakebase import instances as lb_instances
    from app.lakebase import sql as lbsql
    lbsql.execute(lb_instances.get("postgres"), f"create table public.a{next(_table_numbers):03d}_arrived (id int primary key)")


def seed(ctx) -> None:
    # The compute seed makes four restores into clones; the arrival check reads a list of more than six rows
    ctx.seed("lakebase more clones", lambda i: _clone(ctx), 3)
    ctx.arrive[f"{ROUTES}/backups/runs"] = lambda: _backup_run(ctx)
    ctx.arrive[f"{ROUTES}/backups/operations"] = lambda: _check(ctx)
    ctx.arrive[f"{ROUTES}/backups/restores"] = lambda: _clone(ctx)
    ctx.arrive[f"{ROUTES}/data-api/objects"] = lambda: _table(ctx)
