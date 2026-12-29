# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""One background event loop for work that must outlive a request or be started from synchronous code (queued runs, evaluations, batches, SQL functions).

FastAPI handlers await service coroutines directly on the server's loop. Everything else uses this loop:

    fut = runtime.spawn(coro)        # fire and keep a concurrent.futures.Future (the caller's context, including the principal, is carried over)
    out = runtime.run_sync(coro)     # block the calling thread until the coroutine finishes (SQL functions, scripts, tools running in worker threads)

Nothing in Document Intelligence binds to a particular loop (the parser pool uses threads and subprocesses), so both paths are equivalent.
"""
import asyncio
import concurrent.futures
import contextvars
import threading
from typing import Any, Coroutine

from app import workers

_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None


def _ensure() -> asyncio.AbstractEventLoop:
    global _loop
    with _lock:
        if _loop is None or _loop.is_closed():
            workers.require_primary("the Document Intelligence runtime")
            loop = asyncio.new_event_loop()
            ready = threading.Event()

            def run() -> None:
                asyncio.set_event_loop(loop)
                loop.call_soon(ready.set)
                loop.run_forever()

            threading.Thread(target=run, name="docintel-loop", daemon=True).start()
            ready.wait(5)
            _loop = loop
        return _loop


def spawn(coro: Coroutine[Any, Any, Any]) -> concurrent.futures.Future:
    """Runs `coro` on the background loop inside a copy of the caller's context. Returns immediately."""
    loop = _ensure()
    ctx = contextvars.copy_context()
    fut: concurrent.futures.Future = concurrent.futures.Future()

    def start() -> None:
        task = loop.create_task(coro, context=ctx)

        def done(t: asyncio.Task) -> None:
            if t.cancelled():
                fut.cancel()
            elif t.exception() is not None:
                fut.set_exception(t.exception())  # type: ignore[arg-type]
            else:
                fut.set_result(t.result())

        task.add_done_callback(done)

    loop.call_soon_threadsafe(start)
    return fut


def run_sync(coro: Coroutine[Any, Any, Any], timeout: float | None = None) -> Any:
    """Blocks the calling thread until `coro` finishes on the background loop. Do not call it from the loop itself or from a coroutine."""
    return spawn(coro).result(timeout)
