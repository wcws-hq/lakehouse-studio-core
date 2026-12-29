#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Concurrency controls, in process and deterministic. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_concurrency.py

What it checks (no server is started, nothing depends on how fast the machine is):

  gate        app/admission.py FairGate: at most `limit` holders; the queue is fair across people (a person with many requests waiting does not delay the others by more than
              one turn each); one person holds at most `per_user` places and the next request is refused 429 with Retry-After; a full queue refuses 503; a waiter gives up after
              its wait (503) without leaking a place; a cancelled waiter gives its place on
  lane        app/concurrency.py Lane and lane_of: short requests keep flowing while long ones run, the number of long ones is bounded, a cancelled waiter leaks nothing; which
              paths take which lane
  hashes      app/auth/hashgate.py: the semaphore bounds concurrent password derivations to its slots, a waiter that cannot get one in time gets Busy (503) and the slot count
              returns to full afterwards; the sign-in middleware admits `slots()` at a time and refuses the rest with 503 and Retry-After
  settings    the numbers read from LAKEHOUSE_* settings (defaults, bounds, a typo falls back with a warning)
"""
import asyncio
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import admission, concurrency  # noqa: E402
from app.auth import hashgate  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        failures.append(name)


async def gate_checks() -> None:
    gate = admission.FairGate(limit=2, queue_max=3, wait=0.3, per_user=3)
    order: list[str] = []
    release = {name: asyncio.Event() for name in "abcdefg"}

    async def request(owner: str, tag: str) -> None:
        await gate.acquire(owner)
        order.append(tag)
        try:
            await release[tag[0]].wait() if tag[0] in release else await asyncio.sleep(0)
        finally:
            gate.release(owner)

    # two holders fill the gate; a, b hold; then 'x' queues three requests and 'y' one: round-robin must serve y after the first x, not after all three
    loop = asyncio.get_running_loop()
    big = admission.FairGate(limit=1, queue_max=50, wait=5, per_user=50)
    served: list[str] = []
    holder = loop.create_future()

    async def hold() -> None:
        await big.acquire("h")
        await holder
        big.release("h")

    async def short(owner: str, tag: str) -> None:
        await big.acquire(owner)
        served.append(tag)
        big.release(owner)

    holder_task = asyncio.create_task(hold())
    await asyncio.sleep(0.01)
    tasks = [asyncio.create_task(short("x", f"x{i}")) for i in range(4)]
    await asyncio.sleep(0.01)
    tasks.append(asyncio.create_task(short("y", "y0")))
    await asyncio.sleep(0.01)
    holder.set_result(None)
    await asyncio.gather(holder_task, *tasks)
    check("gate: round-robin across people (y is served second, not after four x)", served.index("y0") == 1, str(served))
    check("gate: every place came back", big.holding == 0 and big.waiting == 0 if hasattr(big, "waiting") else big.holding == 0 and big._waiting == 0)

    # per person cap: three held, the fourth refused with 429 at once
    held = []
    for _ in range(3):
        await gate.acquire("p") if gate.holding < gate.limit else None
    gate2 = admission.FairGate(limit=10, queue_max=10, wait=1, per_user=3)
    for _ in range(3):
        await gate2.acquire("p")
    try:
        await gate2.acquire("p")
        refused = None
    except admission.Refused as r:
        refused = r
    check("gate: a person over their share is refused 429 with Retry-After", refused is not None and refused.status == 429 and refused.retry_after >= 1, str(refused and refused.status))
    await gate2.acquire("q")
    check("gate: another person is not affected", gate2.holding == 4)
    for _ in range(3):
        gate2.release("p")
    gate2.release("q")
    del held

    # full queue: 503 at once
    gate3 = admission.FairGate(limit=1, queue_max=1, wait=5, per_user=10)
    await gate3.acquire("a")
    waiter = asyncio.create_task(gate3.acquire("b"))
    await asyncio.sleep(0.01)
    try:
        await gate3.acquire("c")
        full = None
    except admission.Refused as r:
        full = r
    check("gate: a full queue refuses 503", full is not None and full.status == 503 and full.code == "server_busy", str(full))
    gate3.release("a")
    await waiter
    gate3.release("b")
    check("gate: a refused request leaves nothing behind", gate3.holding == 0 and gate3._waiting == 0 and not gate3._owned and not gate3._queues and not gate3._ring)

    # wait expires: 503, nothing leaks, and the place is still usable
    gate4 = admission.FairGate(limit=1, queue_max=5, wait=0.1, per_user=5)
    await gate4.acquire("a")
    t0 = time.monotonic()
    try:
        await gate4.acquire("b")
        timeout = None
    except admission.Refused as r:
        timeout = r
    check("gate: a waiter gives up after its wait with 503", timeout is not None and timeout.status == 503 and 0.08 < time.monotonic() - t0 < 1.0, str(timeout))
    check("gate: a timed-out waiter leaks nothing", gate4._waiting == 0 and gate4.holding == 1 and gate4._owned == {"a": 1})
    gate4.release("a")
    await gate4.acquire("c")
    gate4.release("c")
    check("gate: usable after a timeout", gate4.holding == 0 and not gate4._owned)

    # cancel while waiting
    gate5 = admission.FairGate(limit=1, queue_max=5, wait=5, per_user=5)
    await gate5.acquire("a")
    pending = asyncio.create_task(gate5.acquire("b"))
    await asyncio.sleep(0.01)
    pending.cancel()
    try:
        await pending
    except asyncio.CancelledError:
        pass
    gate5.release("a")
    await gate5.acquire("c")
    check("gate: a cancelled waiter does not take the place", gate5.holding == 1 and gate5._owned == {"c": 1}, str(gate5._owned))
    gate5.release("c")

    # a burst of 200 requests through limit 5: never more than 5 at once, all served
    gate6 = admission.FairGate(limit=5, queue_max=1000, wait=10, per_user=1000)
    peak = running = 0

    async def burst(i: int) -> None:
        nonlocal peak, running
        await gate6.acquire(f"u{i % 7}")
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.001)
        running -= 1
        gate6.release(f"u{i % 7}")

    await asyncio.gather(*(burst(i) for i in range(200)))
    check("gate: 200 requests through 5 places never exceed 5 at once", peak == 5 and gate6.holding == 0, f"peak {peak}")


async def lane_checks() -> None:
    lane = concurrency.Lane(fast=2, long=2, demote_after=0.1)
    started: list[tuple[str, float]] = []
    t0 = time.monotonic()

    async def request(name: str, seconds: float) -> None:
        async with lane.hold():
            started.append((name, time.monotonic() - t0))
            await asyncio.sleep(seconds)

    longs = [asyncio.create_task(request(f"L{i}", 0.6)) for i in range(2)]
    await asyncio.sleep(0.02)
    shorts = [asyncio.create_task(request(f"s{i}", 0.01)) for i in range(3)]
    await asyncio.gather(*longs, *shorts)
    at = dict(started)
    check("lane: a short request starts as soon as a long one is demoted, not when it ends", at["s0"] < 0.4, str(at))
    check("lane: every place came back", lane._fast == 0 and lane._long == 0 and not lane._waiters)

    # the number of long requests is bounded: with 2 long places taken, a new request waits for one to end
    lane2 = concurrency.Lane(fast=1, long=1, demote_after=0.05)
    seen: list[str] = []

    async def hold_for(name: str, seconds: float) -> None:
        async with lane2.hold():
            seen.append(name)
            await asyncio.sleep(seconds)

    first = asyncio.create_task(hold_for("long", 0.4))
    await asyncio.sleep(0.15)  # demoted: the one long place is taken, the fast place is free
    second = asyncio.create_task(hold_for("next", 0.01))
    await asyncio.sleep(0.1)
    check("lane: with every long place taken a new request waits (the pool cannot fill with long requests)", seen == ["long"], str(seen))
    await asyncio.gather(first, second)
    check("lane: and starts when a long one ends", seen == ["long", "next"], str(seen))

    # cancelled waiter
    lane3 = concurrency.Lane(fast=1, long=1, demote_after=5)
    gate = asyncio.Event()

    async def blocker() -> None:
        async with lane3.hold():
            await gate.wait()

    b = asyncio.create_task(blocker())
    await asyncio.sleep(0.01)
    w = asyncio.create_task(hold_for("never", 0.0))
    await asyncio.sleep(0.01)
    w.cancel()
    try:
        await w
    except asyncio.CancelledError:
        pass
    gate.set()
    await b
    check("lane: a cancelled waiter leaks no place", lane3._fast == 0 and lane3._long == 0)

    check("lane: sql, catalog and table reads take the engine lane", all(concurrency.lane_of(p) == "engine" for p in ("/api/sql/execute", "/api/catalog/tree", "/api/catalog/table/a/b/c", "/api/home", "/api/export/query")))
    check("lane: model calls take the io lane", all(concurrency.lane_of(p) == "io" for p in ("/api/ai/chat", "/api/agents/run", "/api/playground/chat")))
    check("lane: light reads take none", all(concurrency.lane_of(p) is None for p in ("/api/workspace/nodes", "/api/settings/whoami", "/api/dashboards", "/api/dashboards/abc", "/api/queries", "/api/notifications/unread-count")))
    check("lane: a dashboard dataset run takes the engine lane", concurrency.lane_of("/api/dashboards/abc/datasets/x/run") == "engine")


async def hash_checks() -> None:
    slots = hashgate.slots()
    check("hashes: the slot count is bounded by the memory budget and the cores", 1 <= slots <= max(1, (os.cpu_count() or 2)) and slots * hashgate.HASH_MB <= 512 + hashgate.HASH_MB, str(slots))
    peak = running = 0
    lock = threading.Lock()

    def derive() -> None:
        nonlocal peak, running
        with hashgate.slot():
            with lock:
                running += 1
                peak = max(peak, running)
            time.sleep(0.02)
            with lock:
                running -= 1

    await asyncio.gather(*(asyncio.to_thread(derive) for _ in range(slots * 4)))
    check("hashes: concurrent derivations never exceed the slots", peak <= slots, f"peak {peak} slots {slots}")
    check("hashes: every slot came back", all(hashgate._semaphore.acquire(blocking=False) for _ in range(slots)))
    for _ in range(slots):
        hashgate._semaphore.release()

    # a waiter that cannot get a slot in time is refused with Busy; the slots are intact afterwards
    held = [hashgate._semaphore.acquire() for _ in range(slots)]
    old = os.environ.get("LAKEHOUSE_SIGNIN_WAIT_SECONDS")
    os.environ["LAKEHOUSE_SIGNIN_WAIT_SECONDS"] = "0.2"
    try:
        t0 = time.monotonic()
        try:
            with hashgate.slot():
                pass
            busy = None
        except hashgate.Busy as e:
            busy = e
        check("hashes: no slot within the wait is Busy (503 with Retry-After)", busy is not None and busy.retry_after >= 1 and 0.15 < time.monotonic() - t0 < 2.0)
    finally:
        if old is None:
            os.environ.pop("LAKEHOUSE_SIGNIN_WAIT_SECONDS")
        else:
            os.environ["LAKEHOUSE_SIGNIN_WAIT_SECONDS"] = old
        for _ in held:
            hashgate._semaphore.release()
    check("hashes: slots intact after a refusal", all(hashgate._semaphore.acquire(blocking=False) for _ in range(slots)))
    for _ in range(slots):
        hashgate._semaphore.release()

    # the sign-in middleware: slots() at a time, the rest wait their turn and are served, a request that waits too long is 503 with Retry-After
    inside = peak_inside = 0
    release = asyncio.Event()

    async def app(scope, receive, send):  # noqa: ANN001
        nonlocal inside, peak_inside
        inside += 1
        peak_inside = max(peak_inside, inside)
        await release.wait()
        inside -= 1
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    middleware = hashgate.HashGateMiddleware(app)
    sent: list[list[dict]] = []

    async def call(path: str = "/api/auth/login") -> None:
        messages: list[dict] = []

        async def send(m: dict) -> None:
            messages.append(m)

        async def receive() -> dict:
            return {"type": "http.disconnect"}

        await middleware({"type": "http", "method": "POST", "path": path}, receive, send)
        sent.append(messages)

    os.environ["LAKEHOUSE_SIGNIN_WAIT_SECONDS"] = "0.3"
    try:
        calls = [asyncio.create_task(call()) for _ in range(slots + 2)]
        await asyncio.sleep(0.1)
        check("hashes: the sign-in middleware admits `slots` requests at a time", inside == slots, f"{inside} inside, {slots} slots")
        await asyncio.sleep(0.4)  # the two that waited run out of patience
        refused = [m for m in sent if m and m[0]["status"] == 503]
        check("hashes: those that wait too long are answered 503 with Retry-After", len(refused) == 2 and all(dict(m[0]["headers"]).get(b"retry-after") for m in refused), str(len(refused)))
        release.set()
        await asyncio.gather(*calls)
        check("hashes: the rest are served", sum(1 for m in sent if m and m[0]["status"] == 200) == slots and peak_inside == slots)
    finally:
        os.environ.pop("LAKEHOUSE_SIGNIN_WAIT_SECONDS", None)


def settings_checks() -> None:
    for name in ("LAKEHOUSE_API_THREADS", "LAKEHOUSE_API_ENGINE_SLOTS", "LAKEHOUSE_MAX_INFLIGHT"):
        os.environ.pop(name, None)
    check("settings: defaults", concurrency.threads() == 2 and concurrency.engine_slots() == 2 and concurrency.io_slots() == 16 and concurrency.long_slots() >= 4)
    os.environ["LAKEHOUSE_API_THREADS"] = "five"
    check("settings: a typo falls back to the default", concurrency.threads() == 2)
    os.environ["LAKEHOUSE_API_THREADS"] = "100000"
    check("settings: a value out of bounds falls back to the default", concurrency.threads() == 2)
    os.environ["LAKEHOUSE_API_THREADS"] = "6"
    check("settings: a good value is used", concurrency.threads() == 6)
    os.environ.pop("LAKEHOUSE_API_THREADS")
    os.environ["LAKEHOUSE_MAX_INFLIGHT"] = "0"
    check("settings: LAKEHOUSE_MAX_INFLIGHT=0 turns the gate off", admission.make_gate() is None)
    os.environ.pop("LAKEHOUSE_MAX_INFLIGHT")
    gate = admission.make_gate()
    check("settings: the gate defaults", gate is not None and gate.limit >= 64 and gate.queue_max >= 256 and gate.per_user == 32 and gate.wait == 10.0)


def main() -> int:
    asyncio.run(gate_checks())
    asyncio.run(lane_checks())
    asyncio.run(hash_checks())
    settings_checks()
    print("\nfailures: " + (", ".join(failures) if failures else "none"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
