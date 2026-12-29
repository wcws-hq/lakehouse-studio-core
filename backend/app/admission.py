# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Admission control for the requests the control-plane proxy forwards to an environment: a bounded number run at once, the rest wait in a fair queue for a
bounded time, and what cannot be served is refused at once with a status that says when to come back (429 for a person who has too many requests of their own in
flight, 503 for a platform that is full), never left to pile up.

Without it a flood of requests (a script in a loop, a morning rush, 1,000 tabs refreshing) all enter the API process together, share its cores in thousands of
interleaved slices, and every one of them finishes late: measured, the same 40 requests a second were answered with a median of 50 ms at 50 people and 4.5 s at 200.
A bounded number in flight keeps each request's latency at its own cost plus a short wait, and the wait is spent in the proxy's event loop, where it is free.

Fairness: waiting requests are queued per person and admitted round-robin across people, so a person with 200 requests waiting delays everybody else by one turn, not
by 200. One person can hold at most `per_user` places (running and waiting together); the next request of theirs is answered 429 immediately.
"""
import asyncio
import collections
import os
from typing import Any

from app.concurrency import _number


class Refused(Exception):
    """The gate will not take the request: `status` is 429 or 503, `retry_after` seconds is what to tell the caller, `code` a stable machine-readable reason."""

    def __init__(self, status: int, code: str, detail: str, retry_after: int) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail, self.retry_after = status, code, detail, retry_after


class FairGate:
    """At most `limit` holders at a time; `acquire(owner)` returns when the caller holds a place and must be paired with `release(owner)`."""

    def __init__(self, limit: int, queue_max: int, wait: float, per_user: int) -> None:
        self.limit, self.queue_max, self.wait, self.per_user = limit, queue_max, wait, per_user
        self.holding = 0
        self._owned: collections.Counter[str] = collections.Counter()  # per owner: places held plus places waited for
        self._queues: dict[str, collections.deque[asyncio.Future[None]]] = {}
        self._ring: collections.deque[str] = collections.deque()  # owners that have somebody waiting, in the order their next turn comes
        self._waiting = 0
        self.refused = {"per_user": 0, "queue_full": 0, "timeout": 0}
        self.peak_waiting = 0

    def would_wait(self) -> bool:
        return self.holding >= self.limit or self._waiting > 0

    async def acquire(self, owner: str) -> None:
        if self._owned[owner] >= self.per_user:
            self.refused["per_user"] += 1
            raise Refused(429, "too_many_requests_in_flight", f"You already have {self.per_user} requests in progress. Wait for some to finish, then try again.", 1)
        if self.holding < self.limit and not self._waiting:
            self.holding += 1
            self._owned[owner] += 1
            return
        if self._waiting >= self.queue_max:
            self.refused["queue_full"] += 1
            raise Refused(503, "server_busy", "The platform is at its limit right now. Try again in a few seconds.", 2)
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        queue = self._queues.get(owner)
        if queue is None:
            queue = self._queues[owner] = collections.deque()
            self._ring.append(owner)
        queue.append(future)
        self._owned[owner] += 1
        self._waiting += 1
        self.peak_waiting = max(self.peak_waiting, self._waiting)
        try:
            await asyncio.wait_for(asyncio.shield(future), self.wait)
        except asyncio.TimeoutError:
            if not self._withdraw(owner, future):
                return  # granted at the very moment the wait ran out: the place is the caller's
            self.refused["timeout"] += 1
            raise Refused(503, "server_busy", f"The platform was too busy to start your request within {self.wait:g} seconds. Try again in a few seconds.", 3) from None
        except BaseException:
            if self._withdraw(owner, future):
                raise
            self.release(owner)  # granted, but the caller was cancelled before it could use the place: hand it on
            raise

    def _withdraw(self, owner: str, future: "asyncio.Future[None]") -> bool:
        """Takes a waiter out of the queue. False when it was already granted (the place is then held by the caller)."""
        if future.done() and not future.cancelled():
            return False
        queue = self._queues.get(owner)
        if queue is not None and future in queue:
            queue.remove(future)
            self._waiting -= 1
            self._owned[owner] -= 1
            if not self._owned[owner]:
                del self._owned[owner]
            if not queue:
                del self._queues[owner]
                self._ring.remove(owner)
        future.cancel()
        return True

    def release(self, owner: str) -> None:
        self.holding -= 1
        self._owned[owner] -= 1
        if not self._owned[owner]:
            del self._owned[owner]
        while self._ring and self.holding < self.limit:
            who = self._ring.popleft()
            queue = self._queues[who]
            future = queue.popleft()
            self._waiting -= 1
            if queue:
                self._ring.append(who)  # the next turn goes to somebody else first
            else:
                del self._queues[who]
            if future.cancelled():
                self._owned[who] -= 1
                if not self._owned[who]:
                    del self._owned[who]
                continue
            self.holding += 1
            future.set_result(None)

    def stats(self) -> dict[str, Any]:
        return {"limit": self.limit, "holding": self.holding, "waiting": self._waiting, "peak_waiting": self.peak_waiting, "queue_max": self.queue_max,
                "wait_seconds": self.wait, "per_user": self.per_user, "refused": dict(self.refused)}


def settings() -> tuple[int, int, float, int]:
    """(requests in flight per environment, waiting places, seconds to wait, in flight per person), from LAKEHOUSE_MAX_INFLIGHT, LAKEHOUSE_QUEUE_MAX,
    LAKEHOUSE_QUEUE_WAIT_SECONDS and LAKEHOUSE_MAX_INFLIGHT_PER_USER. 0 for the first turns the gate off."""
    cores = os.cpu_count() or 4
    limit = int(_number("LAKEHOUSE_MAX_INFLIGHT", min(256, max(64, 8 * cores)), 0, 100_000))
    return (limit, int(_number("LAKEHOUSE_QUEUE_MAX", max(256, 8 * limit), 1, 1_000_000)), _number("LAKEHOUSE_QUEUE_WAIT_SECONDS", 10.0, 0.1, 600.0),
            int(_number("LAKEHOUSE_MAX_INFLIGHT_PER_USER", 32, 1, 100_000)))


def make_gate() -> FairGate | None:
    limit, queue_max, wait, per_user = settings()
    return FairGate(limit, queue_max, wait, per_user) if limit else None

