# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Live push of in-app notifications: the Server-Sent Events behind `GET /api/notifications/stream`.

The notification table is the source of truth and its row id is the SSE event id. A stream reads rows newer than the last id it
sent, so `Last-Event-ID` resumes after a dropped connection without losing or repeating anything. `wake(principal)` only tells open
streams to look now instead of at the next heartbeat; it works from any thread (delivery runs on a worker thread).
"""
import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator
from contextlib import contextmanager
from typing import Any, Iterator

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from app.notify.events import EVENTS
from app.stores import notify as store

HEARTBEAT_SECONDS = 15.0
RETRY_MS = 1000
MAX_AGE_SECONDS = 30.0  # a stream ends after this long and the browser reconnects with Last-Event-ID; see `events`
MAX_REPLAY = 50

_lock = threading.Lock()
_open: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Event]]] = {}


def wake(pid: str) -> None:
    """Called after a notification is stored: every open stream of that user checks the table at once."""
    with _lock:
        waiting = list(_open.get(pid, ()))
    for loop, event in waiting:
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:  # the loop closed while the stream was going away
            pass


@contextmanager
def _listen(pid: str) -> Iterator[asyncio.Event]:
    entry = (asyncio.get_running_loop(), asyncio.Event())
    with _lock:
        _open.setdefault(pid, set()).add(entry)
    try:
        yield entry[1]
    finally:
        with _lock:
            _open[pid].discard(entry)
            if not _open[pid]:
                del _open[pid]


def _frame(event: str, data: dict[str, Any], event_id: int | None = None) -> str:
    return (f"id: {event_id}\n" if event_id is not None else "") + f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _public(row: dict[str, Any], unread: int) -> dict[str, Any]:
    kind = row.get("kind") or EVENTS.get(row["event"], {}).get("kind", "info")
    return {**row, "kind": kind, "unread": unread}


async def events(request: Request, pid: str, last_event_id: int | None) -> AsyncIterator[str]:
    """One SSE connection. A fresh connection starts at "now"; a resumed one replays what it missed (at most 50 per pass)."""
    yield f"retry: {RETRY_MS}\n\n"
    started = time.monotonic()
    last = await run_in_threadpool(store.latest_id, pid) if last_event_id is None else last_event_id
    with _listen(pid) as woken:
        first = True
        while True:
            woken.clear()  # before the read: a notification stored meanwhile sets it again and is picked up on the next pass
            rows, unread = await run_in_threadpool(store.notifications_after, pid, last, MAX_REPLAY)
            if first:
                yield _frame("ready", {"unread": unread, "last_id": last}, last)  # the id makes a reconnect resume from here even if nothing arrives first
                first = False
            for row in rows:
                last = row["id"]
                yield _frame("notification", _public(row, unread), row["id"])
            if len(rows) == MAX_REPLAY:
                continue
            # A stream that never ends would hold up a server reload or stop (uvicorn waits for open responses); ending it every
            # half minute bounds that wait and costs nothing, because the browser reconnects at once and resumes from `last`.
            if await request.is_disconnected() or time.monotonic() - started > MAX_AGE_SECONDS:
                return
            try:
                await asyncio.wait_for(woken.wait(), min(HEARTBEAT_SECONDS, max(0.1, MAX_AGE_SECONDS - (time.monotonic() - started))))
            except asyncio.TimeoutError:
                yield _frame("ping", {})  # a real event, not a comment: the browser can see it and tell a quiet stream from a dead one
