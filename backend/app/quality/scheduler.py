# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""One daemon thread that drives every scheduled data trust task: quality suites, anomaly collection, PII rescans, Delta maintenance, data profiling.

Each area registers a tick function (`register("quality", tick)`); the loop calls every tick with the current time in epoch ms about
every 5 seconds. A tick finds its own due items in its store, advances their next run time first (so a slow run is never started twice for
the same slot) and starts the work with `submit`, which runs it on a small worker pool as the owner of the object, never on the loop.
Cron expressions use the shared parser (`app.cron.parse_cron`: five-field Unix cron or six or seven field Quartz cron), so the syntax is the same everywhere.

Two limits protect the pool. `validate` refuses a schedule that fires more often than every MIN_INTERVAL_SECONDS when it is saved (a schedule that is
paused or disabled is only checked for syntax, so an old schedule can always be switched off). `bounded` gives a run one wall-clock budget: the
statement that is running when it ends is interrupted and no later statement of the run starts, so a hung statement cannot hold a worker for good.
"""
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app import workers
from app.governance import context as governance
from app.quality import common
from app.engines import EngineError
from app.engines import statement as stmt
from app.engines.base import QueryResult

log = logging.getLogger("uvicorn.error")

TICK_SECONDS = 5
STALE_MS = 120_000  # a slot that was due this long ago was missed (server down); it is skipped, not run late
MIN_INTERVAL_SECONDS = 300  # the shortest time between two runs of a saved schedule: a per-minute schedule of a table scan would keep the 3 workers busy
RUN_TIMEOUT_SECONDS = 600  # wall-clock budget of one `bounded` run
_INTERVAL_SAMPLES = 12  # fires examined for the interval check: covers every gap of a daily pattern, a pair of close fires inside an hour, a weekday list

_ticks: dict[str, Callable[[int], None]] = {}
_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="quality")
_started = False
_guard = threading.Lock()


def register(name: str, tick: Callable[[int], None]) -> None:
    _ticks[name] = tick


def parse(cron: str, timezone: str = "UTC"):
    """(Cron, ZoneInfo) for a schedule, or ValueError saying what is wrong with it."""
    from app.cron import parse_cron

    expr = " ".join((cron or "").split())
    try:
        zone = ZoneInfo(timezone or "UTC")
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"unknown time zone '{timezone}'") from e
    parsed = parse_cron(expr)
    if parsed.next_after(common.now_ms(), zone) is None:
        raise ValueError("cron expression never fires")
    return parsed, zone


def validate(cron: str, timezone: str = "UTC", *, firing: bool = True) -> None:
    """ValueError unless `cron` parses and can fire. When it will fire (`firing`: not paused, not disabled, not a draft) it must also leave MIN_INTERVAL_SECONDS
    between any two of its next fires. Call this when a schedule is saved; `next_fire` and `parse` stay lenient, so a schedule saved before the limit still runs
    and can still be switched off."""
    parsed, zone = parse(cron, timezone)
    if not firing:
        return
    at, last = common.now_ms(), None
    for _ in range(_INTERVAL_SAMPLES):
        at = parsed.next_after(at, zone)
        if at is None:
            return
        if last is not None and at - last < MIN_INTERVAL_SECONDS * 1000:
            gap = (at - last) // 1000
            raise ValueError(f"the schedule runs again after {gap} seconds; the shortest time between two runs is {MIN_INTERVAL_SECONDS // 60} minutes")
        last = at


def next_fire(cron: str | None, timezone: str, after_ms: int) -> int | None:
    """Next run time in epoch ms after `after_ms`, or None for no schedule or an expression that cannot fire."""
    if not cron:
        return None
    try:
        parsed, zone = parse(cron, timezone)
    except ValueError:
        return None
    return parsed.next_after(after_ms, zone)


def is_stale(due_at: int | None, now: int) -> bool:
    return due_at is not None and now - due_at > STALE_MS


class RunTimeout(EngineError):
    """The run's wall-clock budget ended: the statement in flight was interrupted, or a later one was not started."""


class _Budgeted:
    """An engine whose statements share the budget of one run (see `bounded`). Everything but `execute` is the engine's own."""

    def __init__(self, engine: Any, token: stmt.CancelToken) -> None:
        self._engine, self._token = engine, token

    def __getattr__(self, name: str) -> Any:
        return getattr(self._engine, name)

    def execute(self, statement: str, row_limit: int = 1000) -> QueryResult:
        if self._token.cancelled:
            raise RunTimeout(self._token.message)
        try:
            return self._engine.execute(statement, row_limit)
        except EngineError as e:
            if self._token.cancelled:
                raise RunTimeout(self._token.message) from e
            raise


@contextmanager
def bounded(engine: Any, seconds: float | None = None) -> Iterator[_Budgeted]:
    """One wall-clock budget (RUN_TIMEOUT_SECONDS unless `seconds` is given) for all the statements a run sends to `engine`: yields the engine, wrapped. A statement that is
    running when the budget ends is interrupted and no later one starts. Both surface as RunTimeout (an EngineError), so a caller that retries on EngineError can tell them
    apart: catch RunTimeout first.

    The budget is the cancel token of the engine's statement (`app.engines.statement`): DuckDB interrupts its connection from it, which also frees the warehouse lock.
    Engines that do not read the token (PostgreSQL has its own `statement_timeout`) stop at the next statement boundary instead."""
    seconds = RUN_TIMEOUT_SECONDS if seconds is None else seconds
    with stmt.begin() as st:
        timer = threading.Timer(seconds, st.token.cancel, (f"The run took longer than {seconds:g} seconds and was stopped", stmt.TIMEOUT))
        timer.daemon = True
        timer.start()
        try:
            yield _Budgeted(engine, st.token)
        finally:
            timer.cancel()


def submit(owner: str | None, fn: Callable[..., Any], *args: Any, gone: Callable[[str], None]) -> None:
    """Run `fn(*args)` on the worker pool as `owner`. With sign-in on, an owner that no longer exists or is deactivated runs nothing as anyone else:
    `gone(message)` records the failed run instead, so the schedule shows what is wrong."""
    def run() -> None:
        try:
            with common.as_actor(owner):
                fn(*args)
        except governance.IdentityGone as e:
            log.warning("scheduled data trust task %s not run: %s", getattr(fn, "__name__", fn), e)
            try:
                gone(str(e))
            except Exception:  # noqa: BLE001 - recording the failure must not take the pool down
                log.exception("could not record the failed scheduled run of %s", getattr(fn, "__name__", fn))
        except Exception:  # noqa: BLE001 - a failing task must not take the pool down
            log.exception("scheduled data trust task %s failed", getattr(fn, "__name__", fn))

    _pool.submit(governance.thread_target(run))


def _loop() -> None:
    while True:
        time.sleep(TICK_SECONDS)
        now = common.now_ms()
        for name, tick in list(_ticks.items()):
            try:
                tick(now)
            except Exception:  # noqa: BLE001 - the scheduler thread outlives any single failure
                log.exception("data trust scheduler tick %s failed", name)


def start() -> None:
    global _started
    if not workers.is_primary():
        return
    with _guard:
        if _started:
            return
        _started = True
    threading.Thread(target=_loop, daemon=True, name="quality-scheduler").start()
