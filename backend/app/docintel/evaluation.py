# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Evaluation runs: measure extraction and classification against documents whose right answers are known.

An evaluation set holds examples (a document, its expected field values, its expected labels). `start_run` pins the exact schema and taxonomy versions, creates
the run record and returns at once; the run itself executes on the Document Intelligence runtime (`app.docintel.runtime`), so it outlives the request. Per example
it calls `service.extract` and `service.classify` with `record=False, reuse=False`, so every evaluation really computes (nothing is read from or written to the
result cache or the run history), compares the answer with the expectation (`app.docintel.eval_metrics`), and stores the per-example verdicts and the
aggregate metrics on the run (`eval_runs.examples`, `eval_runs.metrics`). Two examples run at a time. A failing example is recorded as errored, never a crash of the run.

When the run ends the set's thresholds give the gate (`gate_run` checks it again on demand, which is what a CI step calls), and unless `EvalRunIn.log_to_mlflow` is
off the run is also logged to MLflow: experiment `docintel/<project name>`, one MLflow run per evaluation with its parameters, headline metrics and the whole result
as the artifact `docintel_eval.json`. An MLflow problem becomes a warning on the run; it never fails the evaluation.

Permission checks belong to `app.docintel.service`; the functions here assume the caller was allowed. Runs that a restart interrupted are closed by `store.mark_interrupted_evals`.
"""
import asyncio
import hashlib
import json
import logging
import math
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.agents.db import now_iso
from app.docintel import eval_metrics, runtime, service
from app.docintel.errors import DocIntelError, wrap
from app.docintel.interfaces import Cancelled
from app.docintel.models import (PROMPT_TEMPLATE_VERSION, ClassifyOptions, ConfigRef, EvalRunIn, EvalRunRecord, EvalSetRecord, EvalThresholds, ExtractionSchema,
                                 ExtractOptions, ParseOptions, ProjectSettings, ResolvedRef, RunVersions, Taxonomy, Usage)
from app.stores import docintel as store

log = logging.getLogger("uvicorn.error")

CONCURRENCY = 2
ARTIFACT = "docintel_eval.json"
_CANCEL: dict[str, threading.Event] = {}
_TASKS: dict[str, Any] = {}


# ====================================================================== starting a run

@dataclass
class _Job:
    """Everything a run needs, fixed when it starts."""
    run_id: str
    set_row: dict[str, Any]
    project: dict[str, Any]
    examples: list[dict[str, Any]]
    user: str
    name: str
    log_to_mlflow: bool
    extract_options: ExtractOptions
    classify_options: ClassifyOptions
    parse_options: ParseOptions
    config: dict[str, Any]
    schema_ref: ResolvedRef | None = None
    schema: ExtractionSchema | None = None
    taxonomy_ref: ResolvedRef | None = None
    taxonomy: Taxonomy | None = None
    warnings: list[str] = field(default_factory=list)
    observed: dict[str, Any] = field(default_factory=lambda: {"models": set()})  # what the engines reported while running


def _pinned(ref: ResolvedRef) -> ConfigRef:
    return ConfigRef(id=ref.id, version=ref.version)  # a new version added while the run is going must not change what it measures


def _pick(kind: str, project_id: str, *candidates: Any) -> tuple[ResolvedRef, Any] | None:
    for c in candidates:
        if c is not None:
            ref, model, _ = service.resolve_config(kind, c if isinstance(c, ConfigRef) else ConfigRef.model_validate(c), project_id)  # type: ignore[arg-type]
            return ref, model
    return None


def _hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False).encode()).hexdigest()


def _plain(obj: Any) -> Any:
    """`obj` as plain JSON values (dates, decimals and sets as text), so it can be stored and logged."""
    return json.loads(json.dumps(obj, default=lambda o: sorted(o) if isinstance(o, set) else str(o)))


async def start_run(set_id: str, req: EvalRunIn, user: str) -> EvalRunRecord:
    """Pins the schema and taxonomy versions, creates the run and starts it in the background. Returns the run (queued). `req` overrides the set's own references
    and the project's options for this run only."""
    es = store.get_eval_set(set_id)
    if not es:
        raise DocIntelError("not_found", f"Evaluation set {set_id} does not exist")
    project = store.get_project(es["project_id"])
    if not project:
        raise DocIntelError("not_found", f"Project {es['project_id']} does not exist")
    settings = ProjectSettings.model_validate(project["settings"])
    examples = store.list_eval_examples(set_id)
    if req.sample:
        examples = examples[:req.sample]
    if not examples:
        raise DocIntelError("invalid_input", "The evaluation set has no examples yet. Add documents with their expected values first.")
    need_fields = any(e["expected_fields"] for e in examples)
    need_labels = any(e["expected_labels"] for e in examples)
    if not (need_fields or need_labels):
        raise DocIntelError("invalid_input", "None of the examples has expected fields or expected labels, so there is nothing to measure.")
    schema = _pick("schema", project["id"], req.schema_ref, es["schema_ref"], settings.default_schema) if need_fields else None
    taxonomy = _pick("taxonomy", project["id"], req.taxonomy_ref, es["taxonomy_ref"], settings.default_taxonomy) if need_labels else None
    if need_fields and schema is None:
        raise DocIntelError("invalid_input", "The examples expect field values, but no schema is chosen. Pick a schema for the set or for this run.")
    if need_labels and taxonomy is None:
        raise DocIntelError("invalid_input", "The examples expect labels, but no taxonomy is chosen. Pick a taxonomy for the set or for this run.")
    job = _Job(run_id="", set_row=es, project=project, examples=examples, user=user, name=req.name.strip() or f"{es['name']} {datetime.now().strftime('%Y-%m-%d %H:%M')}",
               log_to_mlflow=req.log_to_mlflow, extract_options=req.extract or settings.extract, classify_options=req.classify or settings.classify,
               parse_options=req.parse or settings.parse, config={})
    if schema:
        job.schema_ref, job.schema = schema
    if taxonomy:
        job.taxonomy_ref, job.taxonomy = taxonomy
    if job.schema:
        known = {f.name for f in job.schema.fields}
        unknown = sorted({k for e in examples for k in e["expected_fields"] if k not in known})
        if unknown:
            job.warnings.append(f"Expected fields that the schema does not have were not measured: {', '.join(unknown)}")
    job.config = {
        "request": json.loads(req.model_dump_json(exclude={"parse": {"password"}})), "set": {"id": es["id"], "name": es["name"]}, "examples": len(examples), "sample": req.sample,
        "schema_ref": job.schema_ref.model_dump() if job.schema_ref else None, "taxonomy_ref": job.taxonomy_ref.model_dump() if job.taxonomy_ref else None,
        "effective": {"extract": json.loads(job.extract_options.model_dump_json()) if job.schema else None, "classify": json.loads(job.classify_options.model_dump_json()) if job.taxonomy else None,
                      "parse": job.parse_options.key_dict()}}
    row = store.create_eval_run(set_id, project["id"], job.name, job.config, user, os.getpid())
    job.run_id = row["id"]
    versions = RunVersions(schema_ref=job.schema_ref, taxonomy_ref=job.taxonomy_ref, prompt_template_version=PROMPT_TEMPLATE_VERSION, settings_hash=_hash(job.config["effective"]),
                           options=job.config["effective"])
    store.update_eval_run(job.run_id, versions=json.loads(versions.model_dump_json()), progress={"done": 0, "total": len(examples), "errored": 0})
    _CANCEL[job.run_id] = threading.Event()
    _TASKS[job.run_id] = runtime.spawn(_execute(job))
    return get_run(job.run_id)


# ====================================================================== running it

def _found(fr: Any, predicted: Any) -> bool:
    return fr is not None and fr.status != "missing" and predicted not in (None, "", [], {})


def _judge_fields(job: _Job, ex: dict[str, Any], ext: Any) -> dict[str, Any]:
    infos = eval_metrics.type_infos(job.schema) if job.schema else {}
    out: dict[str, Any] = {}
    for name, expected in ex["expected_fields"].items():
        if name not in infos:
            continue
        fr = ext.fields.get(name) if ext else None
        predicted = ext.values.get(name, fr.normalized_value if fr else None) if ext else None
        found = _found(fr, predicted)
        verdict = eval_metrics.judge_field(infos[name], expected, found=found, value=fr.value if fr else None, normalized=predicted)
        cites = [c.model_dump() for c in [*(fr.citations if fr else []), *(c for item in ((fr.items or []) if fr else []) for c in item.citations)]]
        verdict["confidence"] = fr.confidence if found and fr else None
        verdict["citation_ok"] = eval_metrics.citation_supports(cites, expected, infos[name]) if found and verdict["present"] else None
        verdict["status"] = fr.status if fr else "missing"
        verdict["validation_errors"] = list(fr.validation_errors) if fr else []
        out[name] = verdict
    return out


def _judge_label(job: _Job, ex: dict[str, Any], cls: Any) -> dict[str, Any] | None:
    if not (job.taxonomy and ex["expected_labels"]):
        return None
    answered = [x.label for x in cls.labels] if cls is not None and not cls.unknown else []
    unknown = job.taxonomy.unknown.label if job.taxonomy.unknown.mode == "label" else None
    expected = [eval_metrics.UNKNOWN if x == unknown else x for x in ex["expected_labels"]]  # the taxonomy's unknown label expects "no label was chosen"
    verdict = eval_metrics.judge_labels(expected, answered or ([eval_metrics.UNKNOWN] if eval_metrics.UNKNOWN in expected else []), multi_label=job.taxonomy.multi_label)
    verdict["confidence"] = cls.labels[0].confidence if answered and cls is not None else None
    verdict["unknown"] = not answered
    return verdict


async def _example(job: _Job, ex: dict[str, Any], cev: threading.Event) -> dict[str, Any] | None:
    """The result of one example, or None when the run was cancelled before or during it."""
    pid, doc_id = job.project["id"], ex["document_id"]
    doc = store.get_document(doc_id)
    usage, ext, cls, error = Usage(), None, None, None
    t0 = time.perf_counter()
    try:
        if job.schema and ex["expected_fields"]:
            ext = await service.extract(doc_id, _pinned(job.schema_ref), job.extract_options, project_id=pid, parse_options=job.parse_options, record=False, reuse=False, cancel=cev)  # type: ignore[arg-type]
            usage.add(ext.usage)
        if job.taxonomy and ex["expected_labels"]:
            cls = await service.classify(doc_id, _pinned(job.taxonomy_ref), job.classify_options, project_id=pid, parse_options=job.parse_options, record=False, reuse=False, cancel=cev)  # type: ignore[arg-type]
            usage.add(cls.usage)
    except Cancelled:
        return None
    except Exception as e:  # noqa: BLE001 - one failing example is a result, not a crash of the run
        if cev.is_set():
            return None
        error = wrap(e).record()
    obs = job.observed
    for res in (ext, cls):
        if res is not None and res.model:
            obs["models"].add(res.model)
    if ext is not None:
        obs.setdefault("parse_hash", ext.parse_hash)
        obs.setdefault("extract_engine", ext.engine)
    if cls is not None:
        obs.setdefault("parse_hash", cls.parse_hash)
        obs.setdefault("classify_engine", cls.engine)
        obs.setdefault("local_classifier_version", (cls.engine_details or {}).get("local_model_version"))
    fields = _judge_fields(job, ex, ext)
    label = _judge_label(job, ex, cls)
    return {"document_id": doc_id, "filename": doc["filename"] if doc else None,
            "passed": error is None and all(f["correct"] for f in fields.values()) and (label is None or bool(label["correct"])),
            "expected": {"fields": {k: v for k, v in ex["expected_fields"].items() if k in fields}, "labels": ex["expected_labels"]},
            "predicted": {"fields": {k: f["predicted"] for k, f in fields.items()}, "labels": label["predicted"] if label else []},
            "fields": fields, "label": label, "latency_ms": int((time.perf_counter() - t0) * 1000), "tokens_in": usage.tokens_in, "tokens_out": usage.tokens_out,
            "model_calls": usage.model_calls, "cost_usd": usage.cost_usd, "error": error}


async def _evaluate(job: _Job, cev: threading.Event) -> list[dict[str, Any]]:
    total = len(job.examples)
    results: list[dict[str, Any] | None] = [None] * total
    sem = asyncio.Semaphore(CONCURRENCY)
    state = {"done": 0, "errored": 0}

    async def one(i: int, ex: dict[str, Any]) -> None:
        async with sem:
            if cev.is_set():
                return
            res = await _example(job, ex, cev)
            if res is None:
                return
            results[i] = res
            state["done"] += 1
            state["errored"] += bool(res["error"])
            store.update_eval_run(job.run_id, progress={"done": state["done"], "total": total, "errored": state["errored"]})

    await asyncio.gather(*(one(i, ex) for i, ex in enumerate(job.examples)))
    return [r for r in results if r is not None]


def _versions(job: _Job) -> RunVersions:
    obs = job.observed
    parse = (store.get_parse(obs["parse_hash"]) if obs.get("parse_hash") else None) or {}
    models = sorted(obs["models"])
    return RunVersions(parser=parse.get("parser"), parser_version=parse.get("parser_version"), ocr_engine=parse.get("ocr_engine"), schema_ref=job.schema_ref, taxonomy_ref=job.taxonomy_ref,
                       model=models[0] if models else None, models=models, prompt_template_version=PROMPT_TEMPLATE_VERSION, local_classifier_version=obs.get("local_classifier_version"),
                       settings_hash=_hash(job.config["effective"]),
                       options={**job.config["effective"], "observed": {"extract_engine": obs.get("extract_engine"), "classify_engine": obs.get("classify_engine")}})


async def _execute(job: _Job) -> None:
    cev = _CANCEL[job.run_id]
    try:
        store.update_eval_run(job.run_id, status="running")
        results = _plain(await _evaluate(job, cev))
        metrics = eval_metrics.aggregate(results, multi_label=bool(job.taxonomy and job.taxonomy.multi_label))
        metrics["warnings"] = list(job.warnings)
        versions = _versions(job)
        if cev.is_set():
            store.update_eval_run(job.run_id, status="cancelled", finished_at=now_iso(), metrics=metrics, examples=results, versions=json.loads(versions.model_dump_json()),
                                  error={"code": "cancelled", "message": "Cancelled", "details": {}, "retryable": False})
            return
        gate = eval_metrics.gate(metrics, EvalThresholds.model_validate(job.set_row["thresholds"]))
        mlflow_ref = None
        if job.log_to_mlflow:
            try:
                mlflow_ref = await asyncio.to_thread(_log_mlflow, job, versions, metrics, gate, results)
            except Exception as e:  # noqa: BLE001 - MLflow is optional: the evaluation stands without it
                log.warning("docintel evaluation %s: MLflow logging failed: %s", job.run_id, e)
                metrics["warnings"].append(f"The run was not logged to MLflow: {e}")
        store.update_eval_run(job.run_id, status="succeeded", finished_at=now_iso(), metrics=metrics, examples=results, gate=gate, mlflow=mlflow_ref,
                              versions=json.loads(versions.model_dump_json()))
    except Exception as e:  # noqa: BLE001 - recorded on the run
        log.exception("docintel evaluation %s failed", job.run_id)
        store.update_eval_run(job.run_id, status="failed", finished_at=now_iso(), error=wrap(e).record())
    finally:
        _CANCEL.pop(job.run_id, None)
        _TASKS.pop(job.run_id, None)


# ====================================================================== MLflow

def _finite(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _log_mlflow(job: _Job, versions: RunVersions, metrics: dict[str, Any], gate: dict[str, Any], results: list[dict[str, Any]]) -> dict[str, str]:
    """Logs the evaluation to the managed MLflow server as `docintel/<project>` / run `<name>`. Blocking."""
    from mlflow.entities import Metric, Param
    from mlflow.exceptions import MlflowException

    from app.ml import tracking
    from app.stores import ml as ml_store

    c = tracking.client()
    name = f"docintel/{job.project['name']}"
    exp = c.get_experiment_by_name(name)
    if exp is None:
        try:
            experiment_id = c.create_experiment(name, tags={"lakehouse.owner": job.user, "lakehouse.experiment_type": "machine_learning"})
            ml_store.set_owner("experiment", str(experiment_id), job.user)
        except MlflowException as e:  # two evaluations of one project ending together both found the experiment missing: the one that lost uses the winner's
            exp = c.get_experiment_by_name(name)
            if e.error_code != "RESOURCE_ALREADY_EXISTS" or exp is None:
                raise
            experiment_id = exp.experiment_id
    else:
        experiment_id = exp.experiment_id
        if exp.lifecycle_stage == "deleted":
            c.restore_experiment(experiment_id)
    s = metrics["summary"]
    obs = job.observed
    params = {"set": job.set_row["name"], "set_id": job.set_row["id"], "examples": len(results), "sample": job.config["sample"],
              "schema": versions.schema_ref.name if versions.schema_ref else None, "schema_ref": f"{versions.schema_ref.id}@{versions.schema_ref.version}" if versions.schema_ref else None,
              "schema_version": versions.schema_ref.version if versions.schema_ref else None,
              "taxonomy": versions.taxonomy_ref.name if versions.taxonomy_ref else None,
              "taxonomy_ref": f"{versions.taxonomy_ref.id}@{versions.taxonomy_ref.version}" if versions.taxonomy_ref else None,
              "taxonomy_version": versions.taxonomy_ref.version if versions.taxonomy_ref else None,
              "engine": obs.get("extract_engine"), "classify_engine": obs.get("classify_engine"), "model": versions.model, "prompt_template_version": versions.prompt_template_version,
              "parser": versions.parser, "parser_version": versions.parser_version}
    now = int(time.time() * 1000)
    flat = {k: s[k] for k in ("field_f1_micro", "field_f1_macro", "field_precision_micro", "field_recall_micro", "field_accuracy", "field_exact_accuracy", "label_accuracy", "label_macro_f1",
                              "ece", "brier", "citation_precision", "coverage", "latency_p50_ms", "latency_p95_ms", "latency_mean_ms", "tokens_in", "tokens_out", "tokens_total", "errored",
                              "cost_usd")}
    flat.update({f"f1.{k}": v for k, v in (s.get("per_field_f1") or {}).items()})
    tags = {"mlflow.user": job.user, "mlflow.source.name": f"docintel:eval:{job.set_row['name']}", "mlflow.source.type": "JOB", "lakehouse.docintel.project_id": job.project["id"],
            "lakehouse.docintel.set_id": job.set_row["id"], "lakehouse.docintel.eval_run_id": job.run_id, "lakehouse.docintel.gate": "passed" if gate["passed"] else "failed",
            "lakehouse.docintel.metrics_version": metrics["schema_version"]}
    run = c.create_run(experiment_id, run_name=job.name, tags=tags)
    run_id = run.info.run_id
    try:
        c.log_batch(run_id, metrics=[Metric(k, float(v), now, 0) for k, v in flat.items() if _finite(v)], params=[Param(k, str(v)[:500]) for k, v in params.items() if v is not None])
        c.log_dict(run_id, {"run": {"id": job.run_id, "name": job.name, "set_id": job.set_row["id"], "project_id": job.project["id"], "created_by": job.user},
                            "config": job.config, "versions": json.loads(versions.model_dump_json()), "metrics": metrics, "gate": gate, "examples": results}, ARTIFACT)
        c.set_terminated(run_id, "FINISHED")
    except Exception:
        c.set_terminated(run_id, "FAILED")
        raise
    return {"experiment_id": str(experiment_id), "run_id": run_id, "experiment_name": name}


# ====================================================================== reading, cancelling, comparing

def get_run(run_id: str) -> EvalRunRecord:
    row = store.get_eval_run(run_id)
    if not row:
        raise DocIntelError("not_found", f"Evaluation run {run_id} does not exist")
    return EvalRunRecord.model_validate(row)


def list_sets(project_id: str) -> list[EvalSetRecord]:
    return [EvalSetRecord(**es) for es in store.list_eval_sets(project_id)]


def cancel(run_id: str) -> EvalRunRecord:
    """Stops a queued or running evaluation: the examples in flight are signalled and the run ends `cancelled` with the metrics of the examples that finished."""
    row = store.get_eval_run(run_id)
    if not row:
        raise DocIntelError("not_found", f"Evaluation run {run_id} does not exist")
    ev = _CANCEL.get(run_id)
    if ev is not None:
        ev.set()
    elif row["status"] in ("queued", "running"):  # its process is gone: nothing will ever finish it
        store.update_eval_run(run_id, status="cancelled", finished_at=now_iso(), error={"code": "cancelled", "message": "Cancelled", "details": {}, "retryable": False})
    return get_run(run_id)


def _finished(run_id: str) -> dict[str, Any]:
    row = store.get_eval_run(run_id)
    if not row:
        raise DocIntelError("not_found", f"Evaluation run {run_id} does not exist")
    if row["status"] != "succeeded":
        raise DocIntelError("conflict", f"Evaluation run {run_id} is {row['status']}; only a finished run has results to use", details={"status": row["status"]})
    return row


def compare_runs(a: str, b: str) -> dict[str, Any]:
    """Run `b` against run `a`: the change of every headline metric and field F1, what regressed or improved, and the documents whose result changed."""
    ra, rb = _finished(a), _finished(b)
    meta = lambda r: {"id": r["id"], "name": r["name"], "set_id": r["set_id"], "created_at": r["created_at"], "versions": r["versions"]}  # noqa: E731
    return {"a": meta(ra), "b": meta(rb), **eval_metrics.compare(ra["metrics"], rb["metrics"]), "examples": eval_metrics.compare_examples(ra["examples"], rb["examples"])}


def gate_run(run_id: str, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Pass or fail of a finished run against the set's CURRENT thresholds (the gate stored on the run is what they were when it ran), optionally with `overrides`
    for this check, for example `{"min_field_f1": 0.9}`."""
    row = _finished(run_id)
    es = store.get_eval_set(row["set_id"])
    try:
        thresholds = EvalThresholds.model_validate({**(es["thresholds"] if es else {}), **(overrides or {})})
    except ValueError as e:
        raise DocIntelError("invalid_input", f"Not a valid threshold: {e}") from e
    return {"run_id": run_id, "set_id": row["set_id"], "thresholds": json.loads(thresholds.model_dump_json()), **eval_metrics.gate(row["metrics"], thresholds)}


def import_expected_from_reviews(set_id: str) -> dict[str, Any]:
    """Adds the answers people approved in the review queues to the set: for every accepted or corrected review item of the project, the final field values and labels
    become the example of its document (merged into an existing example). Rejected items and documents that were purged are skipped."""
    es = store.get_eval_set(set_id)
    if not es:
        raise DocIntelError("not_found", f"Evaluation set {set_id} does not exist")
    imported = skipped = 0
    for status in ("accepted", "corrected"):
        offset = 0
        while True:
            items, total = store.list_review_items(project_id=es["project_id"], status=status, limit=500, offset=offset)
            for it in items:
                resolved = it.get("resolved") or {}
                doc = store.get_document(it["document_id"]) if it["document_id"] else None
                fields, labels = resolved.get("fields") or {}, resolved.get("labels") or []
                if not doc or doc["project_id"] != es["project_id"] or doc["status"] == "purged" or not (fields or labels):
                    skipped += 1
                    continue
                store.upsert_eval_example(set_id, doc["id"], fields, labels, f"From review item {it['id']}", merge=True)
                imported += 1
            offset += len(items)
            if not items or offset >= total:
                break
    return {"imported": imported, "skipped": skipped, "examples": store.get_eval_set(set_id)["example_count"]}  # type: ignore[index]
