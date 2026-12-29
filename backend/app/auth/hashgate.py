# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A bound on the password hashes that run at once.

A password hash (scrypt, N=2^15, r=8, p=3: app/auth/passwords.py) costs 32 MiB and about 0.3 s of one core. Sixty sign-ins at the same moment used to run sixty hashes at
once: the control plane grew to 2.6 GB and every one of them took 2 to 3 seconds. Now at most `slots()` hashes run together (the cores, and at most `LAKEHOUSE_SIGNIN_MEMORY_MB`
of memory, 512 MB by default, so 16), whoever asks: the rest wait their turn in the order they came, and one that cannot get a slot within `LAKEHOUSE_SIGNIN_WAIT_SECONDS`
(20) is answered 503 with `Retry-After`. The memory the hashes can hold is therefore `slots() * 32 MiB`, however many people sign in.

Two layers, one budget. `slot()` is the hard guard around every derivation (a thread blocks for it). `HashGateMiddleware` admits sign-in requests in the event loop before they
take a worker thread, so a queue of waiting sign-ins is a list of suspended coroutines and not 40 threads that the rest of the control plane (every authenticated request is checked on
that thread pool) would be starved of.
"""
import asyncio
import contextlib
import os
import threading
from typing import Any, Iterator

from starlette.responses import JSONResponse

from app.concurrency import _number

HASH_MB = 32  # 128 * N * r bytes of scrypt state
HEALTH = {"waited": 0, "refused": 0}


class Busy(Exception):
    """No hash slot became free in time. The answer is 503 with `retry_after`."""

    def __init__(self, retry_after: int = 5) -> None:
        super().__init__("Sign-in is busy: too many people are signing in at this moment. Wait a few seconds and try again.")
        self.retry_after = retry_after


def slots() -> int:
    """LAKEHOUSE_SIGNIN_SLOTS when set, else the number of cores bounded by LAKEHOUSE_SIGNIN_MEMORY_MB / 32 (at least 1)."""
    fixed = int(_number("LAKEHOUSE_SIGNIN_SLOTS", 0, 0, 1024))
    if fixed:
        return fixed
    return max(1, min(os.cpu_count() or 2, int(_number("LAKEHOUSE_SIGNIN_MEMORY_MB", 512, HASH_MB, 1_048_576) // HASH_MB)))


def wait_seconds() -> float:
    return _number("LAKEHOUSE_SIGNIN_WAIT_SECONDS", 20.0, 0.1, 600.0)


_semaphore = threading.BoundedSemaphore(slots())


@contextlib.contextmanager
def slot() -> Iterator[None]:
    """Held around one password derivation. Raises Busy when no slot frees up within `wait_seconds()`."""
    if not _semaphore.acquire(blocking=False):
        HEALTH["waited"] += 1
        if not _semaphore.acquire(timeout=wait_seconds()):
            HEALTH["refused"] += 1
            raise Busy()
    try:
        yield
    finally:
        _semaphore.release()


def response(exc: Busy) -> JSONResponse:
    return JSONResponse({"detail": str(exc), "code": "signin_busy"}, status_code=503, headers={"Retry-After": str(exc.retry_after)})


async def handler(_request: Any, exc: Exception) -> JSONResponse:
    assert isinstance(exc, Busy)
    return response(exc)


# Requests that run a password derivation and arrive in bursts: the sign-in itself. Everything else (setting a password, accepting an invitation) is rare and is held by `slot()` alone.
GATED = {("POST", "/api/auth/login"), ("POST", "/api/auth/setup")}


class HashGateMiddleware:
    """Pure ASGI, outermost layer of the authentication app: a gated request waits here (in the event loop, in arrival order) for one of `slots()` places."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._gate: asyncio.Semaphore | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http" or (scope["method"], scope["path"]) not in GATED:
            return await self.app(scope, receive, send)
        loop = asyncio.get_running_loop()
        if self._gate is None or self._loop is not loop:
            self._gate, self._loop = asyncio.Semaphore(slots()), loop
        try:
            await asyncio.wait_for(self._gate.acquire(), wait_seconds())
        except asyncio.TimeoutError:
            HEALTH["refused"] += 1
            scope.setdefault("state", {})["diag_shed"] = True
            return await response(Busy())(scope, receive, send)
        try:
            await self.app(scope, receive, send)
        finally:
            self._gate.release()
