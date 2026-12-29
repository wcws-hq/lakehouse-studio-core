# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Evaluation runs: ask an agent or a model every question of a set, grade each answer with an LLM judge through the AI gateway, record the run in MLflow."""
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from app import aiprotect
from app.agents import protect
from app.agents import trace_seal
from app.agents import runtime
from app.agents.db import now_iso
from app.ai import gateway
from app.ai.gateway import GatewayError
from app.ai.governance.scope import ai_scope
from app.ai.routing import resolve_model
from app.ml import MLFLOW_URI, child_env, tracking
from app.stores import agents as store
from app.stores import ml as ml_store

log = logging.getLogger(__name__)
PASS_SCORE = 4
_tasks: dict[str, asyncio.Task] = {}

JUDGE_SYSTEM = (
    "You are a strict grader of answers. Compare the candidate answer with the reference answer and the rubric when they are given; otherwise judge accuracy and usefulness.\n"
    "Scale: 5 = fully correct and complete, 4 = correct with a minor omission, 3 = partly correct, 2 = mostly wrong, 1 = wrong, empty or irrelevant.\n"
    'Reply with only a JSON object: {"score": <integer 1 to 5>, "rationale": "<one or two sentences>"}.')


class EvalError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _judge_prompt(question: str, expected: str | None, rubric: str | None, criteria: str | None, answer: str) -> list[dict[str, str]]:
    parts = [f"Question:\n{question}"]
    if expected:
        parts.append(f"Reference answer:\n{expected}")
    if rubric:
        parts.append(f"Rubric for this question:\n{rubric}")
    if criteria:
        parts.append(f"Additional grading instruction:\n{criteria}")
    parts.append(f"Candidate answer:\n{answer or '(empty)'}")
    return [{"role": "system", "content": JUDGE_SYSTEM}, {"role": "user", "content": "\n\n".join(parts)}]


def parse_verdict(text: str) -> tuple[int, str] | None:
    """Pull {score, rationale} out of a judge reply, tolerating prose or code fences around the JSON."""
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            score = int(round(float(d["score"])))
            why = str(d.get("rationale") or "").strip()
            if why.startswith("{"):  # some models nest the whole verdict inside the rationale
                inner = parse_verdict(why)
                why = inner[1] if inner else why
            return max(1, min(5, score)), why
        except (ValueError, KeyError, TypeError):
            pass
    m = re.search(r"score\D{0,12}([1-5])", text, re.I)
    return (int(m.group(1)), text.strip()[:300]) if m else None


async def _judge(judge_model: str | None, row: dict[str, Any], answer: str, criteria: str | None) -> dict[str, Any]:
    with ai_scope(endpoint=judge_model):  # the judge's own endpoint policy applies to what it is shown
        reply = await gateway.chat("agents", _judge_prompt(row["input"], row["expected"], row["rubric"], criteria, answer), model=judge_model, temperature=0, max_tokens=400,
                                   source="eval-judge", timeout=300)
    verdict = parse_verdict(reply["content"])
    if verdict is None:
        raise EvalError(f"The judge did not return a score. It said: {reply['content'][:200]}")
    return {"score": verdict[0], "rationale": verdict[1], "model": reply["model"]}


async def _answer(target: dict[str, str], row: dict[str, Any], principal: dict[str, Any]) -> dict[str, Any]:
    """The target's answer to one row: {output, latency_ms, input_tokens, output_tokens, trace_id}; raises EvalError when it fails."""
    t0 = time.perf_counter()
    if target["kind"] == "agent":
        a = store.get_agent(target["name"])
        if a is None:
            raise EvalError(f"Agent '{target['name']}' no longer exists")
        cfg = runtime.run_config(a, memory=False)
        r = await runtime.run(cfg, row["input"], principal=principal, source="eval")
        if r.get("status") != "ok":
            raise EvalError(r.get("error") or "The agent failed")
        return {"output": r["output_text"] or "", "latency_ms": r["duration_ms"], "input_tokens": r["input_tokens"], "output_tokens": r["output_tokens"], "trace_id": r["trace_id"]}
    try:
        with ai_scope(endpoint=target["name"]):  # a model under evaluation is called through its endpoint, so its policy applies
            reply = await gateway.chat("agents", [{"role": "user", "content": row["input"]}], model=target["name"], temperature=0.2, source="eval", timeout=300)
    except GatewayError as e:
        raise EvalError(str(e)) from e
    usage = reply.get("usage") or {}
    return {"output": reply["content"], "latency_ms": round((time.perf_counter() - t0) * 1000), "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0), "trace_id": None}


def _sealed_rows(scored: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows as the MLflow subprocess gets them: every text cell already sealed for the workspace, so the job file, the traces, the assessments and the results
    table hold no prompt, answer, expected answer or judge reasoning in clear. A cell that cannot be sealed stops the recording (it is never sent in clear)."""
    def seal(value: str | None, field: str) -> str | None:
        return protect.seal_text(value, subject=protect.WORKSPACE, label=f"mlflow_traces.{field}")

    try:
        return [{"row_id": r["row_id"], "input": seal(r["input"], "inputs"), "expected": seal(r["expected"], "assessments"), "rubric": seal(r["rubric"], "assessments"),
                 "output": seal(r["output"], "outputs"), "rationale": seal(r["rationale"] or "", "assessments"), "score": r["score"], "passed": r["passed"],
                 "table": {k: seal(r[k] or "", "table") for k in ("input", "expected", "output", "rationale")}} for r in scored]
    except Exception as e:  # noqa: BLE001 - fail closed: nothing is recorded in clear
        log.exception("could not seal the evaluation rows for MLflow")
        raise EvalError("The results could not be sealed, so they were not recorded in MLflow") from e


def _log_to_mlflow(run: dict[str, Any], results: list[dict[str, Any]]) -> dict[str, str]:
    """Record the run with mlflow.genai.evaluate in a subprocess. Returns {run_id, experiment_id}."""
    tracking.ensure_server()
    scored = [r for r in results if r["score"] is not None and r["output"] is not None]
    rows = _sealed_rows(scored)
    # The data key version the cells were sealed with; None when sealing is off and the rows are in clear (then nothing is marked as sealed).
    version = next((aiprotect.token_version(r["output"]) for r in rows if aiprotect.is_sealed(r["output"])), None)
    summary = run["summary"]
    job = {"tracking_uri": MLFLOW_URI, "experiment": f"evals/{run['set_name']}", "run_name": run["name"],
           "params": {"target_kind": run["target"]["kind"], "target": run["target"]["name"], "judge_model": run["judge_model"] or "", "set": run["set_name"], "rows": run["progress"]["total"]},
           "tags": {"lakehouse.eval_run": run["id"], "lakehouse.target": f"{run['target']['kind']}:{run['target']['name']}",
                    **({trace_seal.STATE_TAG: f"sealed.{version}"} if version is not None else {})},
           "metrics": {k: v for k, v in (("mean_score", summary["mean_score"]), ("pass_rate", summary["pass_rate"]), ("avg_latency_ms", summary["avg_latency_ms"])) if v is not None},
           "rows": rows}
    with tempfile.TemporaryDirectory(prefix="eval-") as tmp:
        jp, rp = Path(tmp) / "job.json", Path(tmp) / "result.json"
        jp.write_text(json.dumps(job))
        env = child_env({**os.environ, "MLFLOW_DISABLE_AGENT_HINT": "1"})
        p = subprocess.run([sys.executable, "-m", "app.agents.eval_worker", str(jp), str(rp)], capture_output=True, text=True, timeout=600, env=env,
                           cwd=str(Path(__file__).resolve().parents[2]))
        if p.returncode != 0 or not rp.exists():
            raise EvalError("MLflow could not record the run: " + " ".join((p.stderr or p.stdout).strip().splitlines()[-2:])[:400])
        ids = json.loads(rp.read_text())
    return ids


async def _execute(run_id: str, rows: list[dict[str, Any]], principal: dict[str, Any], criteria: str | None) -> None:
    run = store.get_eval_run(run_id) or {}
    target, judge = run["target"], run["judge_model"]
    try:
        for pos, row in enumerate(rows):
            fields: dict[str, Any] = {"input": row["input"], "expected": row["expected"], "rubric": row["rubric"]}
            try:
                ans = await _answer(target, row, principal)
                fields |= {"output": ans["output"], "latency_ms": ans["latency_ms"], "input_tokens": ans["input_tokens"], "output_tokens": ans["output_tokens"], "trace_id": ans["trace_id"]}
                verdict = await _judge(judge, row, ans["output"], criteria)
                fields |= {"score": verdict["score"], "passed": int(verdict["score"] >= PASS_SCORE), "rationale": verdict["rationale"]}
                if judge is None:  # a routed judge is pinned to the model that answered first so every row is graded the same way
                    judge = verdict["model"]
                    store.update_eval_run(run_id, judge_model=judge)
            except (EvalError, GatewayError) as e:
                fields["error"] = str(e)
            store.save_result(run_id, row["id"], pos, **fields)
        done = store.get_eval_run(run_id) or run
        results = store.eval_results(run_id)
        error = None
        ids: dict[str, str] = {}
        try:
            ids = await asyncio.to_thread(_log_to_mlflow, done, results)
            if ids.get("experiment_id") and ml_store.owner_of("experiment", str(ids["experiment_id"])) is None:  # the worker made `evals/<set>`: its creator is who ran the evaluation
                ml_store.set_owner("experiment", str(ids["experiment_id"]), principal["username"])
        except (EvalError, subprocess.SubprocessError, OSError) as e:
            error = f"Scored, but not recorded in MLflow. {e}"
        if all(r["error"] for r in results) and results:
            store.update_eval_run(run_id, status="error", error=results[0]["error"], finished_at=now_iso())
        else:
            store.update_eval_run(run_id, status="done", error=error, finished_at=now_iso(), experiment_id=ids.get("experiment_id"), mlflow_run_id=ids.get("run_id"))
    except asyncio.CancelledError:
        store.update_eval_run(run_id, status="stopped", finished_at=now_iso())
        raise
    except Exception as e:  # noqa: BLE001 - the run row must record why it ended
        log.exception("eval run %s failed", run_id)
        store.update_eval_run(run_id, status="error", error=f"Unexpected error: {e}", finished_at=now_iso())
    finally:
        _tasks.pop(run_id, None)


async def start(*, set_id: str, target: dict[str, str], judge_model: str | None, name: str | None, criteria: str | None, principal: dict[str, Any]) -> dict[str, Any]:
    s = store.get_set(set_id)
    if s is None:
        raise EvalError("Evaluation set not found", 404)
    if not s["rows"]:
        raise EvalError("The evaluation set has no rows")
    if target["kind"] == "agent":
        if store.get_agent(target["name"]) is None:
            raise EvalError(f"Agent '{target['name']}' not found", 404)
    try:
        resolve_model("agents", None if target["kind"] == "agent" else target["name"])
        resolve_model("agents", None if judge_model in (None, "", "auto") else judge_model)
    except GatewayError as e:
        raise EvalError(str(e)) from e
    label = name or f"{target['name']} on {s['name']} {time.strftime('%Y-%m-%d %H:%M')}"
    run_id = store.create_eval_run(name=label, set_id=set_id, set_name=s["name"], target_kind=target["kind"], target_name=target["name"],
                                   judge_model=None if judge_model in (None, "", "auto") else judge_model, criteria=criteria, total=len(s["rows"]),
                                   created_by=principal["username"], worker=os.getpid())
    _tasks[run_id] = asyncio.create_task(_execute(run_id, s["rows"], principal, criteria))
    return store.get_eval_run(run_id) or {}


async def stop(run_id: str) -> dict[str, Any]:
    task = _tasks.get(run_id)
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return store.get_eval_run(run_id) or {}
