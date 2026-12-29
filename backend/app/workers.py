# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which API process of an environment this is, when the environment runs more than one (`LAKEHOUSE_WORKERS` > 1, docs/scale.md "More than one process").

One environment is one `primary` process and, with `LAKEHOUSE_WORKERS=N`, N-1 `front` processes. They share the data folder and nothing else. The primary is the process an
environment has always had: it owns everything that exists once per environment (the DuckDB warehouse file, which one process may open for writing, notebook kernels, hosted
apps, MLflow, model serving, Postgres, the scheduler of jobs, alerts, quality, ingestion and the other background loops, the registries of running work that a cancel request has
to find) and it runs the start-up that cleans up after a crash. A front serves only the routes the control plane sends it (app/env/routing.py: reads and small writes against the
SQLite stores, which are safe from any process): it starts no background thread, no child process, never opens the warehouse, and does no start-up work.

The control plane starts them and sets `LAKEHOUSE_WORKER_ROLE=front` for the fronts; a process with no such variable is the primary, which is also every environment that runs one process.
Anything that must happen once per environment asks `is_primary()` first. Anything that a front would do by mistake (a route that was sent to it and needs the primary) fails loudly
through `require_primary()` instead of working half way.
"""
import os

from app.concurrency import _number


class PrimaryRequired(RuntimeError):
    """The work belongs to the primary process of the environment; this process is a front."""


def configured() -> int:
    """LAKEHOUSE_WORKERS: API processes per environment, the primary included (default 1: one process, nothing changes). Read by the control plane."""
    return int(_number("LAKEHOUSE_WORKERS", 1, 1, 64))


def role() -> str:
    return "front" if os.environ.get("LAKEHOUSE_WORKER_ROLE") == "front" else "primary"


def is_primary() -> bool:
    return role() == "primary"


def require_primary(what: str) -> None:
    """Raise `PrimaryRequired` in a front: `what` names the thing that only the primary may do (the message says so, so a misrouted request is found at once)."""
    if not is_primary():
        raise PrimaryRequired(f"{what} belongs to the primary process of this environment; a front process may not do it")


def install_front_guards() -> None:
    """Called once when a front starts: from here on a front that tries to start a child process fails with `PrimaryRequired` (a managed sidecar, a kernel, a `dbt` run, an app).
    The routes a front serves start none; this is what turns a route that was sent to a front by mistake into an error nobody can miss."""
    import asyncio
    import subprocess

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise PrimaryRequired("starting a child process belongs to the primary process of this environment; a front process may not do it")

    subprocess.Popen.__init__ = refuse  # type: ignore[method-assign, assignment]
    asyncio.create_subprocess_exec = asyncio.create_subprocess_shell = refuse  # type: ignore[assignment]
