# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Writes an agent run into MLflow as a trace (experiment `agents/<name>`): one AGENT span, an LLM span per model request and a TOOL span per tool call.

Spans are created after the run from the recorded steps so their times are exact and a failing tracking server never slows or breaks a run.
"""
import logging
import threading
from datetime import datetime
from typing import Any, Iterator

import mlflow
from mlflow.entities import SpanStatusCode, SpanType

from app.agents import protect, trace_seal
from app.ml import MLFLOW_URI, tracking
from app.stores import ml, workspace

log = logging.getLogger(__name__)
_lock = threading.Lock()
_experiments: dict[str, str] = {}
_configured = False
TEXT_LIMIT = 4000


def _configure() -> None:
    """The trace exporter reads the global tracking URI, so point it at the managed server once."""
    global _configured
    if not _configured:
        mlflow.set_tracking_uri(MLFLOW_URI)
        mlflow.set_registry_uri(MLFLOW_URI)
        _configured = True


def experiment_id(name: str, owner: str) -> str:
    """The experiment `name`, made when it does not exist yet. `owner` becomes its creator (it holds CAN_MANAGE, which also shows it every trace in it): the creator of the
    agent for `agents/<agent>`, `workspace.SYSTEM_OWNER` for the Vyx experiments, which gather many people's runs and belong to none of them."""
    with _lock:
        if name not in _experiments:
            c = tracking.client()
            _configure()
            e = c.get_experiment_by_name(name)
            if e and e.lifecycle_stage == "active":
                _experiments[name] = e.experiment_id
            else:
                _experiments[name] = c.create_experiment(name)
                ml.set_owner("experiment", _experiments[name], owner)
        return _experiments[name]


def _ns(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp() * 1e9)


def _clip(v: Any) -> Any:
    """Clipped before sealing: a sealed token cannot be cut afterwards."""
    if isinstance(v, str):
        return v[:TEXT_LIMIT]
    if isinstance(v, dict):
        return {k: _clip(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clip(x) for x in v]
    return v


def write_trace(*, agent: str, version: int | None, run_id: str, source: str, message: str, output: Any, error: str | None, started_at: str, duration_ms: int, model: str | None,
                steps: list[dict[str, Any]], usage: dict[str, Any], principal: str, owner_id: str | None = None) -> tuple[str, str] | None:
    """Create the trace; returns (trace_id, experiment_id) or None when MLflow is unavailable.

    Prompts, answers, tool arguments and tool results are sealed for the person who ran the agent (see `trace_seal`); names, times, status, token usage, model, tool kind and
    source, and the tags (agent, version, run id, source, user) stay in clear. A payload that cannot be sealed is dropped, never written in clear."""
    try:
        sealer = trace_seal.TraceSealer(owner_id or protect.owner_id_of(principal))
        out_text = _clip(output if isinstance(output, str) else str(output)) if output is not None else None
        root_inputs = sealer.payload({"input": _clip(message)}, "inputs")
        root_outputs = sealer.payload({"output": out_text}, "outputs") if out_text is not None else {"output": None}
        planned = []
        n_model = 0
        for s in steps:
            if s["kind"] == "model":
                n_model += 1
                planned.append((f"model request {n_model}", SpanType.LLM, s, sealer.payload({"input": _clip(message) if n_model == 1 else "tool results of the previous step"}, "inputs"),
                                sealer.payload({"text": _clip(s.get("text") or "")}, "outputs"), None,
                                {"model": model, "mlflow.chat.tokenUsage": {"input_tokens": s.get("input_tokens") or 0, "output_tokens": s.get("output_tokens") or 0,
                                                                            "total_tokens": (s.get("input_tokens") or 0) + (s.get("output_tokens") or 0)}}))
            else:
                planned.append((s.get("tool") or "tool", SpanType.TOOL, s, sealer.payload(_clip(s.get("args") or {}), "inputs"),
                                sealer.payload({"result": _clip(s.get("result") or "")}, "outputs"), SpanStatusCode.ERROR if s.get("error") else SpanStatusCode.OK,
                                {"tool.kind": s.get("tool_kind"), "tool.source": s.get("source")}))
        tags = {"agent": agent, "agent.version": str(version or ""), "run_id": run_id, "source": source, "user": principal, **sealer.tags({"input": _clip(message)}, {"output": out_text})}
        who = ml.owner_of("agent", agent)
        exp_id = experiment_id(f"agents/{agent}", who if who and who not in workspace.PLACEHOLDER_OWNERS else principal)
        c = tracking.client()
        start = _ns(started_at)
        end = start + duration_ms * 1_000_000
        root = c.start_trace(f"{agent}", span_type=SpanType.AGENT, inputs=root_inputs, experiment_id=exp_id, start_time_ns=start, tags=tags,
                             attributes={"model": model, "source": source})
        tid = root.trace_id
        for name, span_type, s, inputs, outputs, status, attributes in planned:
            s_start = _ns(s["started_at"])
            s_end = min(s_start + s["duration_ms"] * 1_000_000, end)
            sp = c.start_span(name, trace_id=tid, parent_id=root.span_id, span_type=span_type, start_time_ns=s_start, inputs=inputs, attributes=sealer.attributes(attributes))
            c.end_span(tid, sp.span_id, outputs=outputs, end_time_ns=s_end, **({"status": status} if status is not None else {}))
        c.end_trace(tid, outputs=root_outputs, end_time_ns=end,
                    attributes={"mlflow.trace.tokenUsage": {"input_tokens": usage.get("input_tokens", 0), "output_tokens": usage.get("output_tokens", 0),
                                                            "total_tokens": usage.get("input_tokens", 0) + usage.get("output_tokens", 0)}},
                    status=SpanStatusCode.ERROR if error else SpanStatusCode.OK)
        mlflow.flush_trace_async_logging()
        return tid, exp_id
    except Exception:  # noqa: BLE001 - tracing must never fail a run
        log.exception("could not write the MLflow trace for run %s", run_id)
        return None


# ---------- retention (the purge job, app/ai/governance/purge.py) ----------

TRACE_PAGE = 200
TRACE_PREFIXES = ("agents", "vyx")  # the experiment families this module and app/ai/vyx_trace.py write


def expired_traces(prefix: str, cutoff_ms: int) -> Iterator[tuple[str, str, str, dict[str, str]]]:
    """(experiment id, experiment name, trace id, tags) of every trace older than `cutoff_ms` in the experiments `<prefix>/...`. Spans are not loaded."""
    if prefix not in TRACE_PREFIXES:
        raise ValueError(f"unknown trace family: {prefix}")
    c = tracking.client()
    for exp in c.search_experiments(filter_string=f"name LIKE '{prefix}/%'", max_results=1000):
        token = None
        while True:
            page = c.search_traces(locations=[exp.experiment_id], filter_string=f"trace.timestamp_ms < {int(cutoff_ms)}", max_results=TRACE_PAGE, include_spans=False,
                                   page_token=token)
            for t in page:
                yield exp.experiment_id, exp.name, t.info.trace_id, dict(t.info.tags or {})
            token = page.token
            if not token:
                break


def delete_traces(experiment_id: str, trace_ids: list[str]) -> int:
    """Delete these traces of one experiment; returns how many MLflow reports deleted."""
    return tracking.client().delete_traces(experiment_id, trace_ids=trace_ids) if trace_ids else 0
