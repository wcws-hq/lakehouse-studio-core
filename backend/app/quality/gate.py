# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The `quality` job task: run an expectation suite as a gate. The task fails when the suite fails, so tasks that depend on it are skipped."""
from contextlib import nullcontext
from typing import Any, Callable

from app.auth import rbac
from app.engines.duckdb_engine import LockCancelled, duckdb_lock
from app.governance import context as governance
from app.quality import common, suites
from app.quality.common import QualityError
from app.stores import quality as store

FAIL_ON = ("error", "any")


def validate_task_config(config: dict[str, Any]) -> dict[str, Any]:
    """Normalized config of a `quality` task: {suite_id, fail_on}. Raises ValueError with a user message."""
    sid = str(config.get("suite_id") or "").strip()
    if not sid:
        raise ValueError("choose the quality suite to run")
    try:
        store.get_suite(sid)
    except store.Missing as e:
        raise ValueError("the selected quality suite does not exist") from e
    fail_on = config.get("fail_on") or "error"
    if fail_on not in FAIL_ON:
        raise ValueError("fail_on must be 'error' or 'any'")
    return {"suite_id": sid, "fail_on": fail_on}


def run_gate(config: dict[str, Any], log: Callable[[str], None], stop: Any) -> tuple[bool, str | None]:
    """Run the suite as the job's principal. `stop` is the run's cancel Event. Returns (ok, error)."""
    try:
        suite = store.get_suite(str(config.get("suite_id") or ""))
    except store.Missing:
        log("Error: the quality suite no longer exists")
        return False, "Quality gate failed: the suite no longer exists"
    fail_on = config.get("fail_on") or "error"
    principal = governance.current_principal()
    if not rbac.can_object(principal["id"], "table", suite["table_fqn"], "CAN_READ"):  # nothing is logged or recorded that names the suite or its table
        return False, "Quality gate failed: the account this job runs as may not read the table of the selected suite"
    log(f"Running quality suite '{suite['name']}' on {suite['table_fqn']} ({len(suite['expectations'])} expectations, fail on {fail_on})")
    if stop.is_set():
        return False, "Cancelled"
    try:
        with (duckdb_lock(timeout=None, what="a quality gate", cancel=stop.is_set) if suite["engine"] == "duckdb" else nullcontext()):
            run = suites.run_suite(suite, "job", common.actor_name(governance.current_principal()))
    except LockCancelled:
        return False, "Cancelled while waiting for the warehouse"
    except QualityError as e:
        log(f"Error: {e}")
        return False, f"Quality gate failed: {e}"
    if run["error"]:
        log(f"Error: {run['error']}")
        return False, f"Quality gate failed: {run['error']}"
    if run["sampled"]:
        log(f"Column checks ran on a sample of {run['rows_checked']:,} of {run['total_rows']:,} rows")
    for r in run["results"]:
        label = "passed" if r["success"] else "FAILED"
        detail = f" ({r['unexpected_count']} unexpected)" if r["unexpected_count"] else ""
        log(f"{label} [{r['severity']}] {r['type']}{' ' + r['column'] if r['column'] else ''}{detail}" + (f": {r['error']}" if r["error"] else ""))
    breaking = run["error_failed"] if fail_on == "error" else run["failed"]
    log(f"{run['evaluated'] - run['failed']} of {run['evaluated']} expectations passed")
    if breaking:
        return False, f"Quality gate failed: {breaking} of {run['evaluated']} expectations failed in suite '{suite['name']}'"
    return True, None

