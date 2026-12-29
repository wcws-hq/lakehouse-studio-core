# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Job task integration: tasks whose config carries `run_on: {"serverless": <pool id>, "dbt_target": null}`.

Called by app.routers.jobs (validation) and app.job_tasks (execution). A task on a pool cold starts a worker if none is
warm, runs, streams its log into the task log and lets the pool scale to zero afterwards.
"""
import json
import threading
from typing import Any, Callable

from app.engines import EngineError, QueryResult
from app.serverless import bundle as bundles
from app.serverless import service
from app.stores import serverless as store
from app.stores.settings import NotFound, record_audit

TASK_TYPES = ("dbt", "sql", "shell", "python")


def targets(config: dict[str, Any]) -> bool:
    run_on = config.get("run_on")
    return isinstance(run_on, dict) and "serverless" in run_on


def check_run_on(task_key: str, task_type: str, config: dict[str, Any]) -> dict[str, Any]:
    """Validate a task's serverless target and return its normalised form. Raises ValueError."""
    run_on = config.get("run_on") or {}
    pool_id = run_on.get("serverless")
    if not isinstance(pool_id, str) or not pool_id:
        raise ValueError(f"task '{task_key}': run_on needs a serverless pool id")
    try:
        pool = store.get_pool(pool_id)
    except NotFound as e:
        raise ValueError(f"task '{task_key}': serverless pool '{pool_id}' does not exist") from e
    if task_type not in TASK_TYPES:
        raise ValueError(f"task '{task_key}': {task_type} tasks cannot run on a serverless pool")
    if run_on.get("dbt_target") not in (None, "", "duckdb"):
        raise ValueError(f"task '{task_key}': serverless workers build into DuckDB; dbt_target must be duckdb or empty")
    if task_type == "sql" and (config.get("engine") or "duckdb") != "duckdb":
        raise ValueError(f"task '{task_key}': SQL tasks on a serverless pool use the worker's DuckDB, not '{config.get('engine')}'")
    if pool["kind"] == "host":
        from app.cloud import hosts

        caps = hosts.capabilities(pool["connection_id"])
        if not caps["duckdb"] or not caps["dbt"]:
            raise ValueError(f"task '{task_key}': host behind pool '{pool['name']}' has no DuckDB and dbt worker; set it up from the host page first")
    return {"serverless": pool_id, "dbt_target": None}


def banner(run_on: dict[str, Any]) -> str:
    pool = store.get_pool(run_on["serverless"])
    return f"Running on serverless pool {pool['name']} ({pool['kind']})"


def _dbt_failure(run_id: int) -> str | None:
    """Counts of failed nodes from the collected run_results.json, in the same words as local dbt tasks."""
    path = bundles.artifact_dir(run_id) / "run_results.json"
    if not path.exists():
        return None
    try:
        results = json.loads(path.read_text()).get("results", [])
    except (OSError, json.JSONDecodeError):
        return None
    bad: dict[str, int] = {}
    for r in results:
        if r.get("status") in ("error", "fail", "runtime error"):
            bad[r["status"]] = bad.get(r["status"], 0) + 1
    return ", ".join(f"{n} {k}" for k, n in bad.items()) or None


def run(task_type: str, config: dict[str, Any], parameters: dict[str, str], sink: Callable[[str], None], cancel: threading.Event,
        job_run_id: int, task_key: str, actor: str) -> tuple[bool, str | None]:
    """Run a dbt, Python or shell task on its pool. Returns (ok, error) like the other task executors."""
    pool_id = config["run_on"]["serverless"]
    result = service.run_on_pool(pool_id, task_type, config, parameters, actor=actor, sink=sink, cancel=cancel, job_run_id=job_run_id, task_key=task_key,
                                 label=f"job {job_run_id} / {task_key}")
    error = result.error
    if task_type == "dbt" and not result.ok and not result.cancelled and not result.refused and result.exit_code:
        detail = _dbt_failure(result.run_id)
        error = f"dbt {config.get('command', '')} exited with code {result.exit_code}" + (f" ({detail})" if detail else "")
    _audit(actor, pool_id, task_type, job_run_id, task_key, result, error)
    return result.ok, error


class SqlEngine:
    """Engine facade for a SQL task: each execute() runs the statement on a pool worker."""

    def __init__(self, pool_id: str, pool_name: str, sink: Callable[[str], None], cancel: threading.Event, job_run_id: int | None, task_key: str | None, actor: str):
        self.pool_id, self.sink, self.cancel, self.job_run_id, self.task_key, self.actor = pool_id, sink, cancel, job_run_id, task_key, actor
        self.name = f"serverless:{pool_name}"

    def execute(self, statement: str, row_limit: int = 1000) -> QueryResult:
        result = service.run_on_pool(self.pool_id, "sql", {"statement": statement}, {}, actor=self.actor, sink=self.sink, cancel=self.cancel,
                                     job_run_id=self.job_run_id, task_key=self.task_key, label=f"job {self.job_run_id} / {self.task_key}", row_limit=row_limit)
        _audit(self.actor, self.pool_id, "sql", self.job_run_id, self.task_key, result, result.error)
        if result.cancelled:
            raise EngineError("Cancelled")
        if result.sql_result is None or "error" in result.sql_result:
            raise EngineError((result.sql_result or {}).get("error") or result.error or "The worker returned no result")
        out = result.sql_result
        return QueryResult(out["columns"], out["rows"], out["truncated"])

    def schemas(self) -> list[dict[str, str]]:
        raise EngineError("catalog browsing is not available for a serverless task engine")

    def tables(self, schema: str) -> list[dict[str, str]]:
        raise EngineError("catalog browsing is not available for a serverless task engine")

    def columns(self, schema: str, table: str) -> list[dict[str, str]]:
        raise EngineError("catalog browsing is not available for a serverless task engine")


def sql_engine(config: dict[str, Any], sink: Callable[[str], None], cancel: threading.Event, job_run_id: int, task_key: str, actor: str) -> SqlEngine:
    pool_id = config["run_on"]["serverless"]
    try:
        pool = store.get_pool(pool_id)
    except NotFound as e:
        raise EngineError("The serverless pool this task runs on no longer exists") from e
    return SqlEngine(pool_id, pool["name"], sink, cancel, job_run_id, task_key, actor)


def _audit(actor: str, pool_id: str, task_type: str, job_run_id: int | None, task_key: str | None, result: service.RunResult, error: str | None) -> None:
    """job.serverless_run: identifiers and outcome only, never the task's command, code or output."""
    try:
        pool = store.get_pool(pool_id)
        record_audit(actor, "job.serverless_run", "serverless_pool", pool_id, pool["name"],
                     {"job_run": job_run_id, "task": task_key, "type": task_type, "serverless_run": result.run_id, "cold_start": result.cold_start,
                      "cluster": result.cluster_id, "error": (error or "")[:200] or None}, "success" if result.ok else "failed")
    except NotFound:
        pass

