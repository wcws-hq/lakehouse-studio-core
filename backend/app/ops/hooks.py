# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The few functions other packages call to be observed: each pairs an OpenTelemetry span with a Prometheus metric.

    engine_call(engine)      every governed engine statement (app/governance/engine_hook.py)
    job_task(task_type)      one job task run (app/job_tasks.py::run_task)
    gateway_call(kind, ...)  one AI gateway request (app/ai/gateway.py)
    mcp_call(tool)           one MCP tool call (app/mcp/client.py)
    counted(chunks, fmt)     wraps an export download so its size is measured while it streams (app/routers/export.py)
Keep this module free of imports from the rest of `app` at module level other than ops siblings: it is imported by low-level code.
"""
import time
from contextlib import contextmanager
from typing import Any, Iterable, Iterator

from app.ops import metrics, tracing

_RUNNING: dict[str, int] = {}


def _outcome(e: BaseException | None) -> str:
    if e is None:
        return "ok"
    name = type(e).__name__
    return "denied" if name == "DataPolicyDenied" else ("cancelled" if "Cancel" in name else "error")


@contextmanager
def engine_call(engine: str, kind: str = "execute") -> Iterator[None]:
    """Span, duration histogram and running gauge around one statement; the statement itself is never recorded here (query history has it)."""
    metrics.QUERIES_RUNNING.labels(engine).inc()
    t0 = time.perf_counter()
    failure: BaseException | None = None
    try:
        from app.ops import quotas  # local: quotas reads the principal and the stores, which import this package's siblings
        with quotas.statement(engine), tracing.span(f"engine.{kind}", **{"db.system": engine}):
            yield
    except BaseException as e:
        failure = e
        raise
    finally:
        metrics.QUERIES_RUNNING.labels(engine).dec()
        metrics.QUERY_SECONDS.labels(engine, _outcome(failure)).observe(time.perf_counter() - t0)


@contextmanager
def job_task(task_type: str, **attributes: Any) -> Iterator[None]:
    t0 = time.perf_counter()
    failure: BaseException | None = None
    try:
        with tracing.span("job.task", **{"job.task.type": task_type, **attributes}):
            yield
    except BaseException as e:
        failure = e
        raise
    finally:
        metrics.JOB_TASK_SECONDS.labels(task_type, _outcome(failure)).observe(time.perf_counter() - t0)


@contextmanager
def gateway_call(kind: str, **attributes: Any) -> Iterator[dict[str, Any]]:
    """`kind` is chat, embed or chat_stream. Yields a dict the caller fills with `usage` ({prompt_tokens, completion_tokens}) when it knows it."""
    result: dict[str, Any] = {}
    t0 = time.perf_counter()
    failure: BaseException | None = None
    try:
        with tracing.span(f"gateway.{kind}", **attributes):
            yield result
    except BaseException as e:
        failure = e
        raise
    finally:
        metrics.GATEWAY_SECONDS.labels(kind, _outcome(failure)).observe(time.perf_counter() - t0)
        usage = result.get("usage") or {}
        for direction, key in (("prompt", "prompt_tokens"), ("completion", "completion_tokens")):
            n = usage.get(key)
            if isinstance(n, int) and n > 0:
                metrics.GATEWAY_TOKENS.labels(kind, direction).inc(n)


class StreamCall:
    """`gateway_call` for an async generator: its span is not made current (a generator can be closed from another context) and ends in `end()`."""

    def __init__(self, kind: str, **attributes: Any) -> None:
        self.kind, self.usage, self.failure = kind, {}, None
        self._t0 = time.perf_counter()
        self._span = tracing.tracer().start_span(f"gateway.{kind}", attributes={k: v for k, v in attributes.items() if v is not None})

    def end(self) -> None:
        if self.failure is not None:
            self._span.set_status(tracing.Status(tracing.StatusCode.ERROR, str(self.failure)[:200]))
        self._span.end()
        metrics.GATEWAY_SECONDS.labels(self.kind, _outcome(self.failure)).observe(time.perf_counter() - self._t0)
        for direction, key in (("prompt", "prompt_tokens"), ("completion", "completion_tokens")):
            n = (self.usage or {}).get(key)
            if isinstance(n, int) and n > 0:
                metrics.GATEWAY_TOKENS.labels(self.kind, direction).inc(n)


@contextmanager
def mcp_call(tool: str, **attributes: Any) -> Iterator[None]:
    t0 = time.perf_counter()
    failure: BaseException | None = None
    try:
        with tracing.span("mcp.call_tool", **{"mcp.tool": tool, **attributes}):
            yield
    except BaseException as e:
        failure = e
        raise
    finally:
        metrics.MCP_SECONDS.labels(_outcome(failure)).observe(time.perf_counter() - t0)


def lock_waited(seconds: float) -> None:
    """A caller got the DuckDB warehouse lock after waiting `seconds` (called by the lock itself)."""
    from app.ops import health  # local: health imports this package's metrics module

    metrics.LOCK_WAIT.observe(seconds)
    health.record_lock_wait(seconds)


def lock_timed_out(seconds: float) -> None:
    metrics.LOCK_TIMEOUTS.inc()
    metrics.LOCK_WAIT.observe(seconds)


def counted(chunks: Iterable[bytes], fmt: str, rows: int) -> Iterator[bytes]:
    """Passes `chunks` through and records the download's byte size and row count when the stream ends (also when the client goes away)."""
    size = 0
    try:
        for chunk in chunks:
            size += len(chunk)
            yield chunk
    finally:
        metrics.EXPORT_BYTES.labels(fmt).observe(size)
        metrics.EXPORT_ROWS.labels(fmt).observe(rows)
