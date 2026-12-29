# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""MLflow traces of Vyx runs (experiment `vyx/<scope>`): one CHAIN span per run with an LLM, TOOL or CHAIN child per step.

Like agent traces (app/agents/tracing.py) they are written after the run from recorded steps, on a worker thread, and a failing
tracking server never slows or breaks an answer. Callers record steps as plain dicts with `time.perf_counter()` offsets in ms.
"""
import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

from app.brand import AI_SLUG

log = logging.getLogger(__name__)
TEXT_LIMIT = 4000
_TYPES = {"llm": "LLM", "tool": "TOOL", "chain": "CHAIN"}


class Recorder:
    """Collects the steps of one run. `step()` is a context-free helper: call `begin()` then `end()` around each phase."""

    def __init__(self, scope: str, name: str, inputs: dict[str, Any], principal: str, tags: dict[str, str] | None = None) -> None:
        self.scope, self.name, self.inputs, self.principal = scope, name, inputs, principal
        self.tags = tags or {}
        self.started_at = datetime.now(timezone.utc)
        self._t0 = time.perf_counter()
        self.steps: list[dict[str, Any]] = []
        self.model: str | None = None

    def add(self, kind: str, name: str, started: float, inputs: dict[str, Any] | None = None, outputs: dict[str, Any] | None = None, error: str | None = None,
            attributes: dict[str, Any] | None = None) -> None:
        """`started` is a `time.perf_counter()` reading taken when the step began; it ends now."""
        self.steps.append({"kind": kind, "name": name, "offset_ms": round((started - self._t0) * 1000), "duration_ms": max(1, round((time.perf_counter() - started) * 1000)),
                           "inputs": inputs or {}, "outputs": outputs or {}, "error": error, "attributes": attributes or {}})

    async def finish(self, output: Any, error: str | None = None) -> None:
        duration_ms = max(1, round((time.perf_counter() - self._t0) * 1000))
        await asyncio.to_thread(_write, self, output, error, duration_ms)


def _clip(v: Any) -> Any:
    if isinstance(v, str):
        return v[:TEXT_LIMIT]
    if isinstance(v, dict):
        return {k: _clip(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clip(x) for x in v[:50]]
    return v


def _write(rec: Recorder, output: Any, error: str | None, duration_ms: int) -> None:
    try:
        import mlflow  # imported here: it is slow to load and only needed when a trace is written
        from mlflow.entities import SpanStatusCode, SpanType

        from app.agents import protect, trace_seal, tracing
        from app.stores import workspace
        from app.ml import tracking

        # Everything that is a prompt, an answer, SQL or a tool result is clipped, then sealed for the person who asked (a payload that cannot be sealed is dropped, never
        # written in clear); span names, types, times, status, the model and the tags stay in clear.
        sealer = trace_seal.TraceSealer(protect.owner_id_of(rec.principal))
        out_text = _clip(output if isinstance(output, str) else str(output)) if output is not None else None
        root_inputs = sealer.payload(_clip(rec.inputs), "inputs")
        root_outputs = sealer.payload({"output": out_text}, "outputs") if out_text is not None else {"output": None}
        planned = [(s, sealer.payload(_clip(s["inputs"]), "inputs"), sealer.payload(_clip(s["outputs"]), "outputs"), sealer.attributes(s["attributes"])) for s in rec.steps]
        tags = {"user": rec.principal, "scope": rec.scope, **rec.tags, **sealer.tags(_clip(rec.inputs), {"output": out_text})}
        exp_id = tracing.experiment_id(f"{AI_SLUG}/{rec.scope}", workspace.SYSTEM_OWNER)  # many people's runs: no person owns the experiment, each sees only their own traces
        c = tracking.client()
        start = int(rec.started_at.timestamp() * 1e9)
        end = start + duration_ms * 1_000_000
        root = c.start_trace(rec.name, span_type=SpanType.CHAIN, inputs=root_inputs, experiment_id=exp_id, start_time_ns=start, tags=tags, attributes={"model": rec.model})
        tid = root.trace_id
        for s, inputs, outputs, attributes in planned:
            s_start = start + s["offset_ms"] * 1_000_000
            s_end = min(s_start + s["duration_ms"] * 1_000_000, end)
            sp = c.start_span(s["name"], trace_id=tid, parent_id=root.span_id, span_type=getattr(SpanType, _TYPES.get(s["kind"], "CHAIN")), start_time_ns=s_start,
                              inputs=inputs, attributes=attributes)
            c.end_span(tid, sp.span_id, outputs=outputs, end_time_ns=s_end, status=SpanStatusCode.ERROR if s["error"] else SpanStatusCode.OK)
        c.end_trace(tid, outputs=root_outputs, end_time_ns=end, status=SpanStatusCode.ERROR if error else SpanStatusCode.OK)
        mlflow.flush_trace_async_logging()
    except Exception:  # noqa: BLE001 - tracing must never fail a run
        log.exception("could not write the MLflow trace for %s", rec.name)
