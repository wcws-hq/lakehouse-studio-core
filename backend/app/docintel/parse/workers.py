# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A bounded pool of warm document-conversion processes (`worker.py`).

Loading the models costs several seconds, so a worker is started on first use and then kept for many documents. At most `limits().workers` jobs run at
once; the rest wait in a FIFO queue, and a job's timeout counts from the moment it starts, not from the moment it was queued.

The pool is built on threads and `subprocess`, not on an event loop, so `run()` can be awaited from the server's loop, from the module's own loop
(`app.docintel.runtime`) or from any other. A worker is replaced after `MAX_JOBS` documents, when it passes its memory limit (it exits with a distinctive
code and the job fails with `parse_memory`), when a job times out or is cancelled (its whole process group is killed), and when it has been idle for a long
time. It exits by itself when the API process dies. All workers are stopped at interpreter exit and by `shutdown()`.
"""
import asyncio
import atexit
import collections
import concurrent.futures
import json
import logging
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from app import workers
from app.docintel import errors
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import Cancelled
from app.subprocess_env import scrubbed

log = logging.getLogger("uvicorn.error")

MAX_JOBS = 25
DEFAULT_MAX_RSS_MB = 4096
EXIT_MEMORY = 87
EXIT_IMPORT = 3
POLL_SECONDS = 0.2
SIZE_REFRESH_SECONDS = 5.0
BACKEND_DIR = Path(__file__).resolve().parents[3]


def max_rss_mb() -> int:
    try:
        return max(512, int(os.environ.get("LAKEHOUSE_DOCINTEL_WORKER_MAX_RSS_MB", DEFAULT_MAX_RSS_MB)))
    except ValueError:
        return DEFAULT_MAX_RSS_MB


def idle_seconds() -> float:
    try:
        return float(os.environ.get("LAKEHOUSE_DOCINTEL_WORKER_IDLE_SECONDS", "900"))
    except ValueError:
        return 900.0


def _pool_size() -> int:
    from app.docintel import config

    return max(1, config.limits().workers)


class _Proc:
    """One worker process and the threads that read its pipes. Messages from its stdout land in `messages`; `None` marks its end."""

    def __init__(self, threads: int) -> None:
        workers.require_primary("a document converter process")
        env = scrubbed({"TOKENIZERS_PARALLELISM": "false", "HF_HUB_DISABLE_PROGRESS_BARS": "1", "HF_HUB_OFFLINE": "1", "OMP_NUM_THREADS": str(threads),
                        "LAKEHOUSE_DOCINTEL_WORKER_MAX_RSS_MB": str(max_rss_mb()), "PYTHONUNBUFFERED": "1"})
        try:
            self.proc = subprocess.Popen([sys.executable, "-m", "app.docintel.parse.worker"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(BACKEND_DIR),
                                         env=env, start_new_session=True)
        except OSError as e:
            raise DocIntelError("parser_unavailable", f"The document converter could not be started ({e.strerror or e}).") from e
        self.pid = self.proc.pid
        self.messages: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self.stderr: collections.deque[str] = collections.deque(maxlen=40)
        self.jobs = 0
        self.info: dict[str, Any] = {}
        threading.Thread(target=self._read_stdout, name=f"docintel-worker-{self.pid}-out", daemon=True).start()
        threading.Thread(target=self._read_stderr, name=f"docintel-worker-{self.pid}-err", daemon=True).start()

    def _read_stdout(self) -> None:
        try:
            for raw in self.proc.stdout:  # type: ignore[union-attr]
                try:
                    self.messages.put(json.loads(raw))
                except ValueError:
                    self.stderr.append(raw.decode("utf-8", "replace").rstrip())
        finally:
            self.messages.put(None)

    def _read_stderr(self) -> None:
        for raw in self.proc.stderr:  # type: ignore[union-attr]
            line = raw.decode("utf-8", "replace").rstrip()
            if line.strip():
                self.stderr.append(line)

    def alive(self) -> bool:
        return self.proc.poll() is None

    def send(self, message: dict[str, Any]) -> None:
        try:
            self.proc.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))  # type: ignore[union-attr]
            self.proc.stdin.flush()  # type: ignore[union-attr]
        except (BrokenPipeError, OSError, ValueError):
            pass  # the reader sees the end of the process and the job fails with its exit status

    def kill(self) -> None:
        try:
            os.killpg(self.pid, signal.SIGKILL)  # the worker leads its own process group, so anything it started goes too
        except (ProcessLookupError, PermissionError):
            pass
        self._reap()

    def stop(self) -> None:
        """Asks politely, then kills."""
        if self.alive():
            self.send({"cmd": "exit"})
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        self.kill()

    def _reap(self) -> None:
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            log.warning("docintel: worker %s did not exit after SIGKILL", self.pid)
        for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                pipe.close()  # type: ignore[union-attr]
            except OSError:
                pass

    def last_error(self) -> str:
        """The last informative stderr line (log lines of the converter's libraries are skipped when something better exists)."""
        lines = [ln.strip() for ln in self.stderr if ln.strip()]
        noisy = [ln for ln in lines if not ln.startswith(("[INFO]", "[WARNING]", "Loading weights"))]
        return (noisy or lines or [""])[-1][:300]


class _Job:
    def __init__(self, payload: dict[str, Any], timeout: float, cancel: threading.Event) -> None:
        self.payload, self.timeout, self.cancel = payload, timeout, cancel
        self.abandoned = threading.Event()  # the awaiting task went away
        self.future: concurrent.futures.Future[dict[str, Any]] = concurrent.futures.Future()

    def stopped(self) -> bool:
        return self.cancel.is_set() or self.abandoned.is_set()


class WorkerPool:
    def __init__(self, size: Any = None) -> None:
        self._size_fn = size or _pool_size
        self._size_cache: tuple[float, int] = (0.0, 0)
        self._cond = threading.Condition()
        self._queue: collections.deque[_Job] = collections.deque()
        self._slots: dict[int, "_Slot"] = {}
        self._idle = 0
        self._shutdown = False
        self._counter = 0
        self._stats = {"jobs": 0, "recycled": 0, "failed": 0}

    # ---------------------------------------------------------------- public

    async def run(self, job: dict[str, Any], *, timeout: float, cancel: threading.Event) -> dict[str, Any]:
        """Runs one conversion job and returns the worker's reply (`{"document": ..., "timings_ms": ..., "pid": ...}`).
        Raises `Cancelled` when `cancel` is set (the worker is killed), `DocIntelError` otherwise."""
        item = self._submit(job, timeout, cancel)
        waiter = asyncio.wrap_future(item.future)
        try:
            while True:
                done, _ = await asyncio.wait({waiter}, timeout=POLL_SECONDS)
                if done:
                    return waiter.result()
                if cancel.is_set():
                    self._withdraw(item)
        except asyncio.CancelledError:
            item.abandoned.set()
            self._withdraw(item)
            raise

    def stats(self) -> dict[str, Any]:
        with self._cond:
            procs = [s.proc for s in self._slots.values() if s.proc is not None and s.proc.alive()]
            return {"workers": len(procs), "busy": sum(1 for s in self._slots.values() if s.busy), "queued": len(self._queue), "size": self.size(), "recycled": self._stats["recycled"],
                    "jobs": self._stats["jobs"], "failed": self._stats["failed"], "pids": [p.pid for p in procs]}

    def shutdown(self) -> None:
        """Stops every worker and every waiting job; the pool starts again if it is used afterwards."""
        with self._cond:
            self._shutdown = True
            slots = list(self._slots.values())
            pending = list(self._queue)
            self._queue.clear()
            self._cond.notify_all()
        for item in pending:
            if item.future.set_running_or_notify_cancel():
                item.future.set_exception(DocIntelError("interrupted", "The server is shutting down."))
        for slot in slots:
            if slot.proc is not None:
                slot.proc.kill()
        for slot in slots:
            slot.join(timeout=5)
        with self._cond:
            self._shutdown = False

    def size(self) -> int:
        now = time.monotonic()
        if now - self._size_cache[0] > SIZE_REFRESH_SECONDS:
            self._size_cache = (now, int(self._size_fn()))
        return self._size_cache[1]

    # ---------------------------------------------------------------- queue

    def _submit(self, payload: dict[str, Any], timeout: float, cancel: threading.Event) -> _Job:
        item = _Job(payload, timeout, cancel)
        with self._cond:
            if self._shutdown:
                raise DocIntelError("interrupted", "The server is shutting down.")
            self._queue.append(item)
            if len(self._slots) < self.size() and len(self._queue) > self._idle:
                self._counter += 1
                index = next(i for i in range(len(self._slots) + 1) if i not in self._slots)
                slot = _Slot(self, index, self._counter)
                self._slots[index] = slot
                slot.start()
            self._cond.notify()
        return item

    def _withdraw(self, item: _Job) -> None:
        """A cancelled job that is still waiting leaves the queue; a running one is stopped by its slot."""
        with self._cond:
            try:
                self._queue.remove(item)
            except ValueError:
                return
        if item.future.set_running_or_notify_cancel():
            item.future.set_exception(Cancelled())

    def _take(self, slot: "_Slot") -> _Job | None:
        """Blocks until there is a job for `slot`; None when the slot should end (pool shut down or shrunk)."""
        idle_since = time.monotonic()
        with self._cond:
            self._idle += 1
            try:
                while True:
                    if self._shutdown or slot.index >= self.size():
                        return None
                    while self._queue:
                        item = self._queue.popleft()
                        if item.future.set_running_or_notify_cancel():
                            slot.busy = True
                            return item
                    waited = time.monotonic() - idle_since
                    if slot.proc is not None and waited > idle_seconds():
                        self._cond.release()
                        try:
                            slot.drop_proc()
                        finally:
                            self._cond.acquire()
                    self._cond.wait(timeout=max(1.0, min(30.0, idle_seconds() - waited)))
            finally:
                self._idle -= 1

    def _finished(self, slot: "_Slot") -> None:
        with self._cond:
            slot.busy = False

    def _gone(self, slot: "_Slot") -> None:
        with self._cond:
            if self._slots.get(slot.index) is slot:
                del self._slots[slot.index]
            if self._queue and len(self._slots) < self.size() and not self._shutdown:  # work arrived while this slot was ending
                self._counter += 1
                index = next(i for i in range(len(self._slots) + 1) if i not in self._slots)
                fresh = _Slot(self, index, self._counter)
                self._slots[index] = fresh
                fresh.start()

    def _bump(self, key: str) -> None:
        with self._cond:
            self._stats[key] += 1


class _Slot(threading.Thread):
    """Runs jobs one at a time on its own warm process."""

    def __init__(self, pool: WorkerPool, index: int, serial: int) -> None:
        super().__init__(name=f"docintel-slot-{serial}", daemon=True)
        self.pool, self.index = pool, index
        self.proc: _Proc | None = None
        self.busy = False

    def run(self) -> None:
        try:
            while (item := self.pool._take(self)) is not None:
                try:
                    reply = self._execute(item)
                except BaseException as e:  # noqa: BLE001 - delivered to the awaiting caller
                    self.pool._bump("jobs")
                    if not isinstance(e, Cancelled):
                        self.pool._bump("failed")
                    item.future.set_exception(e)
                else:
                    self.pool._bump("jobs")
                    item.future.set_result(reply)
                finally:
                    self.pool._finished(self)
        finally:
            self.drop_proc()
            self.pool._gone(self)

    def drop_proc(self, kill: bool = False) -> None:
        """Ends the worker process: asked to exit when idle, killed at once when a job must stop or it already misbehaves."""
        proc, self.proc = self.proc, None
        if proc is not None:
            if kill:
                proc.kill()
            else:
                proc.stop()

    def _execute(self, item: _Job) -> dict[str, Any]:
        deadline = time.monotonic() + item.timeout
        if self.proc is None or not self.proc.alive():
            self.drop_proc()
            self.proc = _Proc(self._threads())
        proc = self.proc
        job_id = f"{proc.pid}-{proc.jobs}"
        proc.send({**item.payload, "id": job_id})
        while True:
            if item.stopped():
                self.drop_proc(kill=True)
                raise Cancelled()
            left = deadline - time.monotonic()
            if left <= 0:
                self.drop_proc(kill=True)
                raise DocIntelError("parse_timeout", f"Parsing took longer than {item.timeout:g} seconds and was stopped.", details={"timeout_seconds": item.timeout})
            try:
                msg = proc.messages.get(timeout=min(POLL_SECONDS, left))
            except queue.Empty:
                continue
            if msg is None:
                raise self._died(proc)
            if msg.get("event") == "ready":
                proc.info = msg
                continue
            if msg.get("id") != job_id:
                continue
            proc.jobs += 1
            msg["pid"] = proc.pid
            if proc.jobs >= MAX_JOBS:
                self.pool._bump("recycled")
                self.drop_proc()
            if not msg.get("ok"):
                code = msg.get("code") if msg.get("code") in errors.CODES else "parse_failed"
                raise DocIntelError(code, msg.get("message") or "The file could not be converted.")
            return msg

    def _threads(self) -> int:
        return max(2, min(8, (os.cpu_count() or 4) // max(1, self.pool.size())))

    def _died(self, proc: _Proc) -> DocIntelError:
        try:
            code = proc.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            code = None
        detail = proc.last_error()
        self.drop_proc(kill=True)
        if self.pool._shutdown:
            return DocIntelError("interrupted", "The server is shutting down.")
        if code == EXIT_MEMORY:
            return DocIntelError("parse_memory", f"The document needs more memory than a converter process may use ({max_rss_mb()} MB).", details={"limit_mb": max_rss_mb()})
        if code == EXIT_IMPORT:
            return DocIntelError("parser_unavailable", f"The document converter could not start ({detail or 'its libraries failed to load'}).")
        return DocIntelError("parse_failed", "The document converter stopped while reading this file" + (f" ({detail})." if detail else "."), details={"exit_code": code}, retryable=True)


# ---------------------------------------------------------------- module singleton

_pool: WorkerPool | None = None
_pool_lock = threading.Lock()


def pool() -> WorkerPool:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = WorkerPool()
        return _pool


def stats() -> dict[str, Any]:
    """Counters of the pool for the API; an unused pool reports zeros without starting anything."""
    return _pool.stats() if _pool is not None else {"workers": 0, "busy": 0, "queued": 0, "size": _pool_size(), "recycled": 0, "jobs": 0, "failed": 0, "pids": []}


def _stop_at_exit() -> None:
    if _pool is not None:
        _pool.shutdown()


atexit.register(_stop_at_exit)
