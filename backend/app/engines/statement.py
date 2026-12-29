# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What an engine knows about the statement it is running: who may stop it, and what it cost beyond the engine's own time.

`run_and_log` (app/routers/sql.py) opens a `Statement` around every governed statement, the DuckDB engine reads it while the statement runs, and code
that runs inside the statement on other threads (the Document Intelligence SQL functions) holds the same object:

* `token` is the one cancellation signal. A client's Cancel (`POST /api/sql/cancel`), the statement time limit and a closed connection all call
  `token.cancel()`; the engine interrupts DuckDB from it and a SQL function that is waiting on a model call stops waiting.
* `meter` collects what SQL functions spent (calls, cache hits, pages, tokens, errors). The history row of the statement stores its snapshot.
* `redactor` collects the secret values `secret()` resolved (app/docintel/sqlfuncs/secretfn.py). `GovernedEngine` masks the result and the errors of the statement with it.

Outside a request (jobs, timers) no statement is open; `GovernedEngine` then opens a private one so limits, cancellation and masking behave the same.
"""
import logging
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from app.engines.base import EngineError

log = logging.getLogger("uvicorn.error")
CANCELLED = "cancelled"
TIMEOUT = "timeout"


class StatementCancelled(EngineError):
    """The statement was stopped on request (Cancel). The name is matched by the metrics outcome classifier (`Cancel` in the name)."""


class FunctionError(Exception):
    """A SQL function refuses the whole statement (an invalid schema argument, a missing permission). Raised inside a DuckDB UDF, it reaches the person as
    its own message (`DuckDBEngine._message` unwraps it by this class name, so do not rename it). Document-level failures are never raised: they come back
    as the `error` field of that row."""


class CancelToken:
    def __init__(self) -> None:
        self.event = threading.Event()  # what blocking code waits on, and what the Document Intelligence service takes as `cancel=`
        self.kind = ""
        self.message = ""
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[], None]] = []

    @property
    def cancelled(self) -> bool:
        return self.event.is_set()

    def cancel(self, message: str = "The statement was cancelled", kind: str = CANCELLED) -> bool:
        """Stops the statement. Returns False when it was already stopped (the first reason stays)."""
        with self._lock:
            if self.event.is_set():
                return False
            self.kind, self.message = kind, message
            self.event.set()
            callbacks, self._callbacks = self._callbacks, []
        for cb in callbacks:
            try:
                cb()
            except Exception:  # noqa: BLE001 - one failing hook must not keep the others from running
                log.exception("statement cancel callback failed")
        return True

    def on_cancel(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Runs `callback` when the token is cancelled (at once when it already is). Returns the function that withdraws it."""
        with self._lock:
            if not self.event.is_set():
                self._callbacks.append(callback)

                def withdraw() -> None:
                    with self._lock:
                        if callback in self._callbacks:
                            self._callbacks.remove(callback)

                return withdraw
        callback()
        return lambda: None

    def failure(self) -> EngineError:
        """The error to raise once the token is cancelled: a time limit is a plain EngineError, a request to stop is `StatementCancelled`."""
        return StatementCancelled(self.message) if self.kind == CANCELLED else EngineError(self.message)


class Meter:
    """Thread-safe usage counters of one statement. `add` takes any numeric keywords; `error` keeps the first message and a count."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._n: dict[str, float] = {}
        self._first_error: str | None = None
        self._functions: dict[str, int] = {}

    def add(self, function: str | None = None, **amounts: float) -> None:
        with self._lock:
            for k, v in amounts.items():
                if v:
                    self._n[k] = self._n.get(k, 0) + v
            if function:
                self._functions[function] = self._functions.get(function, 0) + int(amounts.get("rows", 0))

    def error(self, message: str, count: int = 1) -> None:
        with self._lock:
            self._n["errors"] = self._n.get("errors", 0) + count
            self._first_error = self._first_error or message

    def snapshot(self) -> dict[str, Any] | None:
        """What was spent, or None when no function ran. Counts are integers; `functions` maps each function to the rows it saw."""
        with self._lock:
            if not self._functions:
                return None
            out: dict[str, Any] = {k: (round(v, 6) if k == "cost_usd" else int(v)) for k, v in sorted(self._n.items())}
            out["functions"] = dict(sorted(self._functions.items()))
            if self._first_error:
                out["first_error"] = self._first_error
            return out


def _new_redactor() -> Any:
    from app.secrets_manager.redaction import Redactor  # local: the secrets manager imports the stores, which import the engines

    return Redactor()


@dataclass
class Statement:
    token: CancelToken = field(default_factory=CancelToken)
    meter: Meter = field(default_factory=Meter)
    run_id: str | None = None
    statement_id: str | None = None  # the query history id of this run, when something records it (`routers/sql.py::run_and_log`)
    redactor: Any = field(default_factory=_new_redactor)  # the secret values `secret()` resolved while it ran; the governed engine masks its result and errors with it


_current: ContextVar[Statement | None] = ContextVar("engine_statement", default=None)
_lock = threading.Lock()
_running: dict[tuple[str, str], Statement] = {}  # (owner, run id) -> statement, for the statements a client may cancel


def current() -> Statement | None:
    return _current.get()


@contextmanager
def begin(run_id: str | None = None, owner: str | None = None, statement_id: str | None = None) -> Iterator[Statement]:
    """Opens a statement for the body (and the threads it copies its context into). With a `run_id` the owner can stop it through `cancel`. `statement_id` is the id the query
    history will store the run under, which the lineage the statement writes carries (`governance/lineage_capture.py`)."""
    st = Statement(run_id=run_id, statement_id=statement_id)
    key = (owner or "", run_id) if run_id else None
    if key is not None:
        with _lock:
            _running[key] = st
    reset = _current.set(st)
    try:
        yield st
    finally:
        _current.reset(reset)
        if key is not None:
            with _lock:
                if _running.get(key) is st:
                    del _running[key]


def cancel(run_id: str, owner: str | None) -> bool:
    """Stops the running statement `owner` started with `run_id`. False when there is none (it finished, or never started)."""
    with _lock:
        st = _running.get((owner or "", run_id))
    return st is not None and st.token.cancel("The statement was cancelled")
