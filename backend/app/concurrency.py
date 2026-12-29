# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""How many things one API process does at once: the worker-thread pool that every plain `def` route and every blocking lookup runs on, the lanes that keep long
requests from filling it, and the file-descriptor limit.

The pool is small on purpose. anyio's default is 40 threads, and a request that is mostly short SQLite and Python work (almost every call) made 40 threads fight for the
interpreter lock: each needs the lock back after every SQLite call and waits for whoever holds it, so the process spent its cores on that hand-off instead of on requests.
Measured on 50 people (docs/scale.md), same workload: 8 requests a second with 40 threads, 14 with 8, 25 with 4. Requests that cannot be served yet wait in the event loop,
where waiting is free.

A small pool needs a second rule: a long SQL statement, an export or a model call holds its thread for as long as it runs, and a few of them would stop every light call (sign-in
checks run on the same pool). Requests to slow paths therefore pass through a lane first, a count of places that is its own for each kind of slow work: the `engine` lane for what runs
on the DuckDB warehouse and the `io` lane for what mostly waits on somebody else (a model, a remote host), which can be many. The pool holds the light threads plus all lane places, so
light calls always have their own threads.

The engine lane has two kinds of place. A statement takes a *fast* place (few: the short statements that make up almost all of them are Python work, and more than two or three at a time
only make each slower) and gives it back after a second, taking a *long* place instead (more: a long statement is DuckDB working with the interpreter lock released, it costs the
other requests nothing). Short statements therefore never wait behind long ones, and the number of long ones is bounded because a new request is admitted only while a long place is free.
"""
import asyncio
import collections
import contextlib
import logging
import os
import resource
from typing import Any, AsyncIterator

import anyio.to_thread

log = logging.getLogger("uvicorn.error")

# Routes that run SQL or read a table through the engine, ingest, scan or export: `engine` lane. Routes that call out to a model or a remote service: `io` lane.
ENGINE_PREFIXES = ("/api/sql/", "/api/export/", "/api/catalog/", "/api/ingest", "/api/dbt", "/api/quality", "/api/profiling", "/api/pii", "/api/kernel", "/api/vector", "/api/docintel",
                   "/api/workspace/notebooks/run", "/api/dashboards/", "/api/home", "/api/discover")
ENGINE_SUFFIXES = ("/run", "/refresh", "/pdf", "/export", "/insights")  # under /api/dashboards/: the list and `<id>` are SQLite reads; only a dataset run, a refresh, a PDF or insights (which run the datasets) reach the engine
IO_PREFIXES = ("/api/ai/", "/api/agents", "/api/playground", "/api/vyx", "/api/evals", "/api/gateway/test")
NOFILE_WANTED = 65_536


def _number(name: str, default: float, low: float, high: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        log.warning("%s=%r is not a number; using %s", name, raw, default)
        return default
    if not low <= value <= high:
        log.warning("%s=%s is outside %s to %s; using %s", name, raw, low, high, default)
        return default
    return value


def threads() -> int:
    """LAKEHOUSE_API_THREADS: threads that run light blocking work in one process (default 2)."""
    return int(_number("LAKEHOUSE_API_THREADS", 2, 1, 512))


def engine_slots() -> int:
    """LAKEHOUSE_API_ENGINE_SLOTS: requests that may run SQL or read a table at once in one process, for their first second (default 2)."""
    return int(_number("LAKEHOUSE_API_ENGINE_SLOTS", 2, 1, 512))


def long_slots() -> int:
    """LAKEHOUSE_API_LONG_SLOTS: engine requests running for more than `LAKEHOUSE_API_FAST_SECONDS` that may run at once in one process (default: half the cores, at least 4)."""
    return int(_number("LAKEHOUSE_API_LONG_SLOTS", max(4, (os.cpu_count() or 4) // 2), 1, 512))


def fast_seconds() -> float:
    return _number("LAKEHOUSE_API_FAST_SECONDS", 1.0, 0.05, 600.0)


def io_slots() -> int:
    """LAKEHOUSE_API_IO_SLOTS: requests that may wait on a model or a remote service at once in one process (default 16)."""
    return int(_number("LAKEHOUSE_API_IO_SLOTS", 16, 1, 4096))


def raise_file_limit() -> None:
    """One browser tab holds two sockets in the control plane and one in the instance for as long as it is open: the soft limit of 256 (macOS) or 1,024 (Linux) is
    too low for a few hundred people. Raise it to what the hard limit allows, up to 65,536."""
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        wanted = NOFILE_WANTED if hard == resource.RLIM_INFINITY else min(hard, NOFILE_WANTED)
        if soft != resource.RLIM_INFINITY and soft < wanted:
            resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))
    except (ValueError, OSError):
        log.warning("could not raise the open-file limit")


def configure(*, lanes: bool = True, extra: int = 0) -> None:
    """Applies the settings. Call it from inside the running event loop (the lifespan of the app): the pool belongs to the loop. The control plane has no lanes and passes
    `lanes=False`, and `extra` for the threads its own work needs on top (the password hashes that run at once)."""
    anyio.to_thread.current_default_thread_limiter().total_tokens = threads() + extra + (engine_slots() + long_slots() + io_slots() if lanes else 0)
    raise_file_limit()


def lane_of(path: str) -> str | None:
    """`engine`, `io`, or None for a request that runs on the light threads."""
    if path.startswith(IO_PREFIXES):
        return "io"
    if path.startswith(ENGINE_PREFIXES) and not (path.startswith("/api/dashboards/") and not path.endswith(ENGINE_SUFFIXES)):
        return "engine"
    return None


class Lane:
    """Admission to the engine lane: `fast` places for a request's first `demote_after` seconds, `long` places after that (see the module doc). First come, first served."""

    def __init__(self, fast: int, long: int, demote_after: float) -> None:
        self.fast_limit, self.long_limit, self.demote_after = fast, long, demote_after
        self._fast = self._long = 0
        self._waiters: collections.deque[asyncio.Future[None]] = collections.deque()

    def _grant(self) -> None:
        while self._waiters and self._fast < self.fast_limit and self._long < self.long_limit:
            waiter = self._waiters.popleft()
            if not waiter.cancelled():
                self._fast += 1
                waiter.set_result(None)

    @contextlib.asynccontextmanager
    async def hold(self) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        if self._waiters or self._fast >= self.fast_limit or self._long >= self.long_limit:
            waiter: asyncio.Future[None] = loop.create_future()
            self._waiters.append(waiter)
            try:
                await waiter
            except BaseException:
                if waiter.done() and not waiter.cancelled():  # granted at the moment it was cancelled: give the place back
                    self._fast -= 1
                    self._grant()
                else:
                    waiter.cancel()
                raise
        else:
            self._fast += 1
        demoted = False

        def demote() -> None:
            nonlocal demoted
            demoted = True
            self._fast -= 1
            self._long += 1
            self._grant()

        timer = loop.call_later(self.demote_after, demote)
        try:
            yield
        finally:
            timer.cancel()
            if demoted:
                self._long -= 1
            else:
                self._fast -= 1
            self._grant()


class LaneMiddleware:
    """Pure ASGI, innermost layer: a request for a slow path waits (suspended, holding no thread) until a place in its lane is free."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._engine: Lane | None = None
        self._io: asyncio.Semaphore | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        lane = lane_of(scope["path"]) if scope["type"] == "http" else None
        if lane is None:
            return await self.app(scope, receive, send)
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._engine, self._io, self._loop = Lane(engine_slots(), long_slots(), fast_seconds()), asyncio.Semaphore(io_slots()), loop
        if lane == "engine":
            assert self._engine is not None
            async with self._engine.hold():
                await self.app(scope, receive, send)
        else:
            assert self._io is not None
            async with self._io:
                await self.app(scope, receive, send)
