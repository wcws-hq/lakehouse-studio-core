# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Task executors for job runs: SQL, dbt, Python, notebook, shell, run job, if/else and for each, plus parameter and task-value substitution.

`app.routers.jobs` schedules tasks and calls `run_task`; everything a task needs at run time lives here. Executors write
the task log through `TaskLog` and return (ok, error). Structured results (result tables, task values, the outcome of a
condition) go into `TaskCtx.output`, which the router stores on the task run.
"""
import contextvars
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from fastapi import HTTPException
from app.cloud import remote_jobs
from app.engines import EngineError, get_engine
from app.engines import statement as stmt
from app.engines.duckdb_engine import LockCancelled, duckdb_lock
from app.governance import lineage_capture
from app.governance.rewrite import DataPolicyDenied
from app.git import credentials, jobsource, ops
from app.ops import hooks
from app.serverless import tasks as serverless_tasks
from app.stores import git as git_store
from app.secrets_manager import Redactor
from app.stores import jobs as store

log = logging.getLogger("uvicorn.error")

MAX_TABLE_ROWS = 200
MAX_TABLE_COLUMNS = 50
MAX_CELL_CHARS = 300
MAX_VALUE_CHARS = 49_152  # 48 KiB, the size Databricks allows for a task value (docs.databricks.com/gcp/en/jobs/task-values)
MAX_VALUES = 50
VALUE_MARKER = "@@task_value "
NAME = r"[A-Za-z0-9_\-]{1,100}"
OPERATORS = ("==", "!=", ">", ">=", "<", "<=")


# ---------------------------------------------------------------- run control and log

class RunCtl:
    def __init__(self) -> None:
        self.event = threading.Event()  # set when the run is cancelled; remote tasks hand it to the SSH session
        self.dbt_run_ids: dict[str, int] = {}  # task key -> running dbt invocation, so Cancel run can stop them
        self.child_runs: dict[str, int] = {}  # task key -> run of a nested job
        self.timed_out = False  # the job's own time limit ended the run (not a person): the run is failed as timed out, not cancelled

    @property
    def cancel(self) -> bool:
        return self.event.is_set()

    @cancel.setter
    def cancel(self, value: bool) -> None:
        if value:
            self.event.set()
        else:
            self.event.clear()


CTL: dict[int, RunCtl] = {}


class TaskLog:
    """Buffers task log lines and flushes them to SQLite so the UI can poll a growing log. Values a task resolved from secrets are masked."""

    def __init__(self, run_id: int, key: str, redactor: Redactor | None = None) -> None:
        self.run_id, self.key, self.buf, self.last = run_id, key, [], 0.0
        self.redactor = redactor if redactor is not None else Redactor()
        self.lock = threading.Lock()

    def line(self, text: str) -> None:
        text = self.redactor.mask(text)
        with self.lock:
            self.buf.append(text)
            if time.time() - self.last > 0.3:
                self._flush()

    def flush(self) -> None:
        with self.lock:
            self._flush()

    def _flush(self) -> None:
        if self.buf:
            store.append_task_log(self.run_id, self.key, "\n".join(self.buf) + "\n")
            self.buf = []
        self.last = time.time()


@dataclass
class TaskCtx:
    run_id: int
    job: dict[str, Any]
    run: dict[str, Any]  # its parameters already have {{secrets/...}} resolved for this task
    task: dict[str, Any]  # config already has {{references}} resolved, secret references included
    tl: TaskLog
    ctl: RunCtl
    stop: threading.Event  # cancel of the run or timeout of this task
    principal: dict[str, Any] = field(default_factory=dict)  # who the run acts as: secrets resolve and kernels sign in as them
    redactor: Redactor = field(default_factory=Redactor)  # the values this task resolved, masked in its log, output and error
    plain: dict[str, Any] | None = None  # the config before secret references were resolved; what a run record may store
    output: dict[str, Any] = field(default_factory=dict)
    on_stop: list[Callable[[], None]] = field(default_factory=list)

    @property
    def key(self) -> str:
        return self.task["task_key"]

    @property
    def config(self) -> dict[str, Any]:
        return self.task["config"]

    @property
    def plain_config(self) -> dict[str, Any]:
        return self.plain if self.plain is not None else self.config

    @property
    def context(self) -> str:
        """Where a secret was used, as the audit row and the secret's last-use stamp show it."""
        return f"job {self.job.get('id')} run {self.run_id} task {self.key}"

    def table(self, columns: list[str], rows: list[list[Any]], truncated: bool, title: str = "Result") -> None:
        self.output.setdefault("tables", []).append(_table(title, columns, rows, truncated))

    def set_value(self, name: str, value: Any) -> None:
        values = self.output.setdefault("values", {})
        text = _text(value)
        if len(text) > MAX_VALUE_CHARS:
            self.tl.line(f"Task value '{name}' is larger than 48 KiB and was not set")
            return
        if len(values) < MAX_VALUES or name in values:
            values[name] = text


class ValueFilter:
    """Wraps a log writer: lines `@@task_value name=value` become task values and are not logged."""

    def __init__(self, ctx: TaskCtx) -> None:
        self.ctx = ctx

    def __call__(self, text: str) -> None:
        if not text.startswith(VALUE_MARKER):
            self.ctx.tl.line(text)
            return
        payload = text[len(VALUE_MARKER):].strip()
        try:
            if payload.startswith("{"):
                item = json.loads(payload)
                name, value = str(item["name"]), item.get("value")
            else:
                name, _, value = payload.partition("=")
                name = name.strip()
            if not re.fullmatch(NAME, name):
                raise ValueError(name)
        except (ValueError, KeyError, TypeError):
            self.ctx.tl.line(f"Ignored malformed task value: {payload[:80]}")
            return
        self.ctx.set_value(name, value)
        self.ctx.tl.line(f"Task value set: {name}")


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str)
    return str(value)


def _cell(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    return str(value)[:MAX_CELL_CHARS]


def _table(title: str, columns: list[str], rows: list[list[Any]], truncated: bool) -> dict[str, Any]:
    cols = [str(c) for c in columns[:MAX_TABLE_COLUMNS]]
    shown = [[_cell(v) for v in r[:MAX_TABLE_COLUMNS]] for r in rows[:MAX_TABLE_ROWS]]
    return {"title": title, "columns": cols, "rows": shown, "total": len(rows), "truncated": truncated or len(rows) > MAX_TABLE_ROWS or len(columns) > MAX_TABLE_COLUMNS}


def format_rows(columns: list[str], rows: list[list[Any]], limit: int = 20) -> list[str]:
    shown = [[("" if v is None else str(v)) for v in r] for r in rows[:limit]]
    widths = [max([len(c)] + [len(r[i]) for r in shown]) for i, c in enumerate(columns)]
    out = ["  ".join(c.ljust(w) for c, w in zip(columns, widths)), "  ".join("-" * w for w in widths)]
    out += ["  ".join(v.ljust(w) for v, w in zip(r, widths)) for r in shown]
    if len(rows) > limit:
        out.append(f"... {len(rows) - limit} more rows not shown")
    return out


# ---------------------------------------------------------------- parameters and task values

REF = re.compile(r"\{\{\s*((?:job|task|tasks)\.[^{}\s]+)\s*\}\}")

# The result a task reports to `{{tasks.<key>.result_state}}` (the Databricks names, docs.databricks.com/gcp/en/jobs/dynamic-value-references).
RESULT_STATES = {"success": "success", "failed": "failed", "excluded": "excluded", "cancelled": "canceled", "skipped": "upstream_failed"}
# Our trigger names as `{{job.trigger.type}}` reports them.
TRIGGER_TYPES = {"manual": "one_time", "scheduled": "periodic", "file_arrival": "file_arrival", "continuous": "continuous", "run_job": "run_job_task"}
TIME_ARGS = ("iso_weekday", "is_weekday", "iso_date", "iso_datetime", "year", "month", "day", "hour", "minute", "second", "timestamp_ms")
SUPPORTED_REFERENCES = ("job.parameters.<name>, job.id, job.name, job.run_id, job.repair_count, job.start_time.<" + "|".join(TIME_ARGS) + ">, job.trigger.type, "
                        "job.trigger.time.<same>, task.name, tasks.<task key>.values.<name> or tasks.<task key>.result_state")


class Unresolved(ValueError):
    pass


def references(text: str) -> list[str]:
    return REF.findall(text)


def split_reference(ref: str) -> tuple[str, str, str]:
    """('parameters', name, '') | ('job', field, '') | ('task', 'name', '') | ('values', name, task key) | ('state', '', task key) for a reference without braces."""
    if ref.startswith("job.parameters."):
        return "parameters", ref[len("job.parameters."):], ""
    if ref in ("job.id", "job.name", "job.run_id", "job.repair_count", "job.trigger.type"):
        return "job", ref[4:], ""
    for prefix in ("job.start_time.", "job.trigger.time."):
        if ref.startswith(prefix) and ref[len(prefix):] in TIME_ARGS:
            return "job", ref[4:], ""
    if ref == "task.name":
        return "task", "name", ""
    if ref.startswith("tasks.") and ".values." in ref:
        head, _, name = ref[len("tasks."):].rpartition(".values.")
        return "values", name, head
    if ref.startswith("tasks.") and ref.endswith(".result_state"):
        return "state", "", ref[len("tasks."):-len(".result_state")]
    raise Unresolved(f"Unknown reference {{{{{ref}}}}}. Use {SUPPORTED_REFERENCES}")


def _at(ms: int, arg: str) -> str:
    t = datetime.fromtimestamp(ms / 1000, timezone.utc)
    return {"iso_weekday": str(t.isoweekday()), "is_weekday": "true" if t.isoweekday() <= 5 else "false", "iso_date": t.date().isoformat(),
            "iso_datetime": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "year": str(t.year), "month": str(t.month), "day": str(t.day), "hour": str(t.hour),
            "minute": str(t.minute), "second": str(t.second), "timestamp_ms": str(ms)}[arg]


def resolve_text(text: str, run: dict[str, Any], values_of: Callable[[str], dict[str, str] | None], task_key: str = "",
                 state_of: Callable[[str], str | None] | None = None) -> str:
    def sub(m: re.Match[str]) -> str:
        kind, name, key = split_reference(m.group(1))
        if kind == "parameters":
            params = run.get("parameters") or {}
            if name not in params:
                raise Unresolved(f"Job parameter '{name}' is not defined")
            return str(params[name])
        if kind == "task":
            return task_key
        if kind == "state":
            state = state_of(key) if state_of else None
            if state is None:
                raise Unresolved(f"Task '{key}' has not finished")
            return RESULT_STATES.get(state, state)
        if kind == "job":
            if name.startswith("start_time."):
                return _at(run.get("start_time") or run["created_at"], name[len("start_time."):])
            if name.startswith("trigger.time."):  # when the trigger fired, to the minute like a cron schedule
                return _at((run["created_at"] // 60000) * 60000, name[len("trigger.time."):])
            if name == "trigger.type":
                return TRIGGER_TYPES.get(run["trigger"], run["trigger"])
            return str({"id": run["job_id"], "name": run["job_name"], "run_id": run["id"], "repair_count": run.get("repairs", 0)}[name])
        values = values_of(key)
        if values is None or name not in values:
            raise Unresolved(f"Task '{key}' has not set a value named '{name}'")
        return values[name]
    return REF.sub(sub, text)


def resolve_config(obj: Any, run: dict[str, Any], values_of: Callable[[str], dict[str, str] | None], task_key: str = "",
                   state_of: Callable[[str], str | None] | None = None) -> Any:
    if isinstance(obj, str):
        return resolve_text(obj, run, values_of, task_key, state_of)
    if isinstance(obj, list):
        return [resolve_config(v, run, values_of, task_key, state_of) for v in obj]
    if isinstance(obj, dict):
        return {k: (v if k == "run_on" else resolve_config(v, run, values_of, task_key, state_of)) for k, v in obj.items()}
    return obj


# ---------------------------------------------------------------- SQL

def _run_sql(ctx: TaskCtx) -> tuple[bool, str | None]:
    config, tl = ctx.config, ctx.tl
    if config.get("run_on"):
        try:
            if serverless_tasks.targets(config):
                engine = serverless_tasks.sql_engine(config, tl.line, ctx.stop, ctx.run_id, ctx.key, ctx.principal.get("username") or "")
            else:
                engine = remote_jobs.sql_engine(config, ctx.stop)
        except EngineError as e:
            tl.line(f"Error: {e}")
            return False, str(e)
    else:
        engine = get_engine(config.get("engine"))
    statement = config["statement"]
    if config.get("params"):
        from app.routers.sql import ParamValue, bind_params

        try:
            statement = bind_params(statement, {k: ParamValue(**v) for k, v in config["params"].items()}, engine.name)
        except ValueError as e:
            tl.line(f"Error: {e}")
            return False, str(e)
    tl.line(f"Running on engine '{engine.name}':")
    tl.line(statement)
    tl.line("")
    try:
        # Queue behind a running dbt command instead of failing; cancelling the run aborts the wait.
        with (duckdb_lock(timeout=None, what="a job SQL task", cancel=lambda: ctx.stop.is_set()) if engine.name == "duckdb" else nullcontext()):
            started = time.time()
            try:
                with stmt.begin() as statement_ctx:  # the engine reads this statement's cancel token: Cancel run and the task timeout interrupt a running query
                    ctx.on_stop.append(lambda: statement_ctx.token.cancel("The task was stopped"))
                    if ctx.stop.is_set():
                        statement_ctx.token.cancel("The task was stopped")
                    res = engine.execute(statement, row_limit=1000)
            except EngineError as e:
                tl.line(f"Error: {e}")
                return False, str(e).splitlines()[0]
            took = time.time() - started
    except LockCancelled:
        return False, "Canceled while waiting for the warehouse"
    if res.columns:
        tl.line(f"{len(res.rows)}{'+' if res.truncated else ''} rows returned in {took:.2f}s")
        for row_line in format_rows(res.columns, res.rows):
            tl.line(row_line)
        ctx.table(res.columns, res.rows, res.truncated)
        if res.rows:
            for name, value in zip(res.columns[:MAX_VALUES], res.rows[0]):
                if re.fullmatch(NAME, str(name)):
                    ctx.set_value(str(name), value)
    else:
        tl.line(f"Statement executed in {took:.2f}s")
    return True, None


# ---------------------------------------------------------------- dbt

def _run_dbt(ctx: TaskCtx, project_dir: Path | None = None) -> tuple[bool, str | None]:
    from app.routers import dbt as dbt_router

    # The plain config, not the resolved one: the dbt runner resolves secret references in `vars` itself, so the run record keeps the reference text.
    spec = dbt_router.DbtSpec.model_validate(ctx.plain_config)
    spec.set_project_dir(project_dir)
    try:
        dbt_run_id = dbt_router.create_dbt_run(spec, "job", ctx.principal, ctx.stop.is_set)  # table access is checked for the person the run acts as, before dbt starts
    except LockCancelled:
        return False, "Canceled while waiting for the warehouse"
    except (DataPolicyDenied, HTTPException) as e:
        message = e.detail if isinstance(e, HTTPException) else str(e)
        ctx.tl.line(f"Error: {message}")
        return False, str(message)
    ctx.ctl.dbt_run_ids[ctx.key] = dbt_run_id
    ctx.on_stop.append(lambda: dbt_router.cancel_dbt_run(dbt_run_id))
    store.update_task(ctx.run_id, ctx.key, dbt_run_id=dbt_run_id)
    if ctx.stop.is_set():
        dbt_router.cancel_dbt_run(dbt_run_id)
    try:
        result = dbt_router.execute_dbt(dbt_run_id, spec, on_line=ctx.tl.line, principal=ctx.principal, redactor=ctx.redactor)
    finally:
        ctx.ctl.dbt_run_ids.pop(ctx.key, None)
    if result["status"] == "success":
        return True, None
    if result["status"] == "cancelled":
        return False, "Canceled"
    counts = (result.get("summary") or {}).get("counts", {})
    bad = {k: v for k, v in counts.items() if k in ("error", "fail", "runtime error")}
    detail = ", ".join(f"{v} {k}" for k, v in bad.items())
    return False, f"dbt {spec.command} exited with code {result['returncode']}" + (f" ({detail})" if detail else "")


# ---------------------------------------------------------------- Python and notebooks

def _api_base() -> str:
    return os.environ.get("LAKEHOUSE_API_URL", "http://127.0.0.1:8000")


_PREAMBLE = """import json as _json, sys as _sys
job_parameters = _json.loads({params!r})
_sys.argv = ['script.py'] + _json.loads({argv!r})
class _TaskValues:
    def set(self, name, value):
        print({marker!r} + _json.dumps({{"name": str(name), "value": value}}), flush=True)
task_values = _TaskValues()
"""


def _run_python_local(ctx: TaskCtx) -> tuple[bool, str | None]:
    from app.kernel import manager, notebook_run

    config, tl = ctx.config, ctx.tl
    params: dict[str, str] = ctx.run.get("parameters") or {}
    widgets = [{"name": k, "type": "text", "default": v, "choices": None, "label": None, "value": v} for k, v in params.items()]
    kernel_id = f"job-{uuid.uuid4().hex[:12]}"
    timeout = float(ctx.task.get("timeout_seconds") or 0) or None
    run_as = str(ctx.principal.get("id") or "")  # the kernel's scratch directory is the run-as person's
    folders = [config["folder"]] if config.get("folder") else []  # the script imports from this workspace folder, as seen by the run-as person
    ctx.on_stop.append(lambda: manager.shutdown(kernel_id))
    emit = ValueFilter(ctx)
    tl.line("Running on this server in an isolated Python kernel")
    try:
        if ctx.stop.is_set():
            return False, "Canceled"
        if config.get("libraries"):
            problem = notebook_run.install_libraries(kernel_id, config["libraries"], tl.line, ctx.stop.is_set, api_base=_api_base(), principal=ctx.principal, folders=folders,
                                                     source=ctx.context)
            if problem:
                return False, f"Libraries could not be installed: {problem}".splitlines()[0]
        pre = _PREAMBLE.format(params=json.dumps(params), argv=json.dumps([str(a) for a in config.get("parameters") or []]), marker=VALUE_MARKER)
        credential = notebook_run.credential_for(ctx.principal.get("id"))  # secrets.get() and sql() in the script act as the person the run acts as
        manager.execute(kernel_id, {"op": "python", "code": pre, "credential": None, "widgets": widgets}, _api_base(), run_as=run_as, folders=folders)
        result = manager.execute(kernel_id, {"op": "python", "code": config["code"], "credential": credential, "context": ctx.context, "widgets": widgets},
                                 _api_base(), timeout, run_as=run_as, folders=folders)
    finally:
        manager.shutdown(kernel_id)
    for stream in ("stdout", "stderr"):
        for ln in (result.get(stream) or "").splitlines():
            emit(ln)
    count = 0
    for item in [*result.get("displays", []), *([result["result"]] if result.get("result") else [])]:
        if item.get("type") == "table":
            count += 1
            for ln in format_rows(item["columns"], item["rows"]):
                tl.line(ln)
            ctx.table(item["columns"], item["rows"], bool(item.get("truncated")), f"Output {count}")
        else:
            for ln in item.get("text", "").splitlines() or [""]:
                tl.line(ln)
    if ctx.stop.is_set():
        return False, "Canceled"
    err = result.get("error")
    if err and err["ename"] == "SystemExit" and err["evalue"] in ("", "0", "None"):  # sys.exit(), sys.exit(0) and sys.exit(main()) returning None end a script normally
        err = None
    if err:
        tl.line((err.get("traceback") or f"{err['ename']}: {err['evalue']}").rstrip())
        return False, f"{err['ename']}: {err['evalue']}".splitlines()[0]
    return True, None


def _run_notebook(ctx: TaskCtx) -> tuple[bool, str | None]:
    from app.auth import rbac
    from app.kernel import notebook_run  # written by the notebooks area; imported late so jobs load without it

    if not rbac.can_object(ctx.principal["id"], "notebook", ctx.config["notebook_id"], "CAN_RUN"):  # the run-as person must still hold the level the job was saved with
        ctx.tl.line("Error: the run-as user cannot run this notebook")
        return False, "The run-as user cannot run this notebook"

    params = {**(ctx.run.get("parameters") or {}), **{str(k): str(v) for k, v in (ctx.config.get("parameters") or {}).items()}}
    return notebook_run.run_notebook(ctx.config["notebook_id"], ctx.tl.line, lambda: ctx.stop.is_set(), params,
                                     principal_id=ctx.principal.get("id"), context=ctx.context, principal=ctx.principal, libraries=ctx.config.get("libraries"))


# ---------------------------------------------------------------- run job and condition

def _run_job(ctx: TaskCtx) -> tuple[bool, str | None]:
    from app.routers import jobs as router

    config, tl = ctx.config, ctx.tl
    child = store.get_job(int(config["job_id"]))
    if child is None:
        return False, "The job this task runs no longer exists"
    from app.auth import rbac

    if not rbac.can_object(ctx.principal["id"], "job", str(child["id"]), "CAN_MANAGE_RUN"):  # the run-as person must still hold the level the job was saved with
        tl.line("Error: the run-as user cannot run the job this task starts")
        return False, "The run-as user cannot run the job this task starts"
    overrides = {str(k): str(v) for k, v in (config.get("parameters") or {}).items()}
    try:
        child_run = router.launch_run(child, "run_job", overrides, started_by=ctx.principal.get("username"))
    except ValueError as e:
        tl.line(f"Error: {e}")
        return False, str(e)
    ctx.output["child_run_id"] = child_run
    ctx.ctl.child_runs[ctx.key] = child_run
    tl.line(f"Started run #{child_run} of job '{child['name']}' (id {child['id']})")
    last: dict[str, str] = {}
    try:
        while True:
            run = store.get_run(child_run)
            if run is None:
                return False, "The nested run was deleted"
            for t in run["tasks"]:
                if last.get(t["task_key"]) != t["status"]:
                    last[t["task_key"]] = t["status"]
                    tl.line(f"  {t['task_key']}: {t['status']}")
            if run["status"] not in store.ACTIVE_RUN:
                break
            if ctx.stop.is_set():
                router.request_cancel(child_run)
                time.sleep(1.0)  # `stop` stays set, so waiting on it would not wait
            else:
                ctx.stop.wait(1.0)
    finally:
        ctx.ctl.child_runs.pop(ctx.key, None)
    ctx.set_value("run_id", child_run)
    if run["status"] == "success":
        tl.line(f"Run #{child_run} succeeded")
        return True, None
    reason = run.get("error") or run["status"]
    return False, f"Run #{child_run} of '{child['name']}' {run['status']}: {reason}"


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def _run_condition(ctx: TaskCtx) -> tuple[bool, str | None]:
    config, tl = ctx.config, ctx.tl
    left, op, right = str(config["left"]).strip(), config["op"], str(config.get("right", "")).strip()
    if op in ("==", "!="):  # Databricks compares these two as text: 12.0 == 12 is false (docs.databricks.com/gcp/en/jobs/tasks/if-else)
        cmp = 0 if left == right else 1
    else:
        a, b = _number(left), _number(right)
        if a is None or b is None:
            return False, f"'{op}' needs numbers on both sides, got '{left}' and '{right}'"
        cmp = (a > b) - (a < b)
    result = {"==": cmp == 0, "!=": cmp != 0, ">": cmp > 0, ">=": cmp >= 0, "<": cmp < 0, "<=": cmp <= 0}[op]
    ctx.output["condition"] = result
    tl.line(f"{left!r} {op} {right!r} is {'true' if result else 'false'}")
    return True, None


# ---------------------------------------------------------------- for each

# https://docs.databricks.com/gcp/en/jobs/tasks/for-each: the Inputs text is at most 5,000 characters, concurrency is 1 to 100 (default 1), an array of iteration values read
# through one reference is at most about 48 KB (49,344 characters), and the nested task is any standard task type except another For each.
MAX_INPUTS_CHARS = 5000
MAX_CONCURRENCY = 100
MAX_AGGREGATE_CHARS = 49_344
MAX_ITERATIONS = 1000  # our own limit on the inputs of one For each task
NESTED_TYPES = ("dbt", "sql", "shell", "python", "notebook", "run_job", "dashboard", "quality", "docintel")
INPUT_REF = re.compile(r"\{\{\s*input((?:\.[A-Za-z0-9_\-]+)*)\s*\}\}")


def with_nested(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tasks, each For each task followed by the task it loops over, so that every check of what a job can run (permissions, references, nested jobs) sees both."""
    out: list[dict[str, Any]] = []
    for t in tasks:
        out.append(t)
        if t["type"] == "for_each":
            out.append(t["config"]["task"])
    return out


def parse_inputs(text: str) -> list[Any]:
    """The array a For each task iterates over, from its (already resolved) Inputs text. Raises Unresolved for anything that is not a JSON array of at most MAX_ITERATIONS."""
    try:
        value = json.loads(text)
    except ValueError as e:
        raise Unresolved(f"The inputs of the For each task are not valid JSON: {e}") from e
    if not isinstance(value, list):
        raise Unresolved("The inputs of a For each task must be a JSON array")
    if len(value) > MAX_ITERATIONS:
        raise Unresolved(f"A For each task runs at most {MAX_ITERATIONS} iterations, the inputs hold {len(value)}")
    return value


def _input_text(value: Any) -> str:
    if isinstance(value, str):
        text = value
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif value is None:
        text = "null"
    elif isinstance(value, (dict, list)):
        text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    else:
        text = json.dumps(value)
    if "{{" in text:  # an input is data: it is put in as it is and never read as a reference (it could name a secret)
        raise Unresolved("An input holds '{{', which a For each task does not accept because it could be read as a reference")
    return text


def substitute_input(obj: Any, value: Any) -> Any:
    """`obj` (strings, lists and dicts of them) with `{{input}}` replaced by the iteration's value and `{{input.<key>}}` by one of its fields (a dotted path goes deeper,
    a number picks from a list). Done after every other reference and secret is resolved, so what an input holds is never resolved again. Raises Unresolved."""
    if isinstance(obj, str):
        def sub(m: re.Match[str]) -> str:
            part = value
            for step in [s for s in m.group(1).split(".") if s]:
                if isinstance(part, dict) and step in part:
                    part = part[step]
                elif isinstance(part, list) and step.isdigit() and int(step) < len(part):
                    part = part[int(step)]
                else:
                    raise Unresolved(f"The input has no field '{step}' for {{{{input{m.group(1)}}}}}")
            return _input_text(part)
        return INPUT_REF.sub(sub, obj)
    if isinstance(obj, list):
        return [substitute_input(v, value) for v in obj]
    if isinstance(obj, dict):
        return {k: (v if k == "run_on" else substitute_input(v, value)) for k, v in obj.items()}
    return obj


def aggregate_values(run_id: int, parent: str, nested_key: str) -> dict[str, str]:
    """What `{{tasks.<nested key>.values.<name>}}` reads once a For each task has run: per value name a JSON array with one entry per iteration in input order, null where
    an iteration did not set it (docs.databricks.com/gcp/en/jobs/task-values). Values are kept as text, so a number or a true set by an iteration reads back as a JSON
    number or true, and anything that is not JSON as a string. Raises Unresolved for an array over the size limit."""
    rows = store.iterations(run_id, parent, with_output=True)
    names = sorted({n for r in rows for n in ((r.get("output") or {}).get("values") or {})})
    out: dict[str, str] = {}
    for name in names:
        items: list[Any] = []
        for r in rows:
            text = ((r.get("output") or {}).get("values") or {}).get(name)
            try:
                items.append(None if text is None else json.loads(text))
            except ValueError:
                items.append(text)
        encoded = json.dumps(items, separators=(",", ":"), ensure_ascii=False)
        if len(encoded) > MAX_AGGREGATE_CHARS:
            raise Unresolved(f"The values '{name}' of the iterations of '{nested_key}' make an array larger than 48 KB")
        out[name] = encoded
    return out


def _iteration_task(nested_key: str, row: dict[str, Any]) -> dict[str, Any]:
    """The task `_execute_task` runs for one stored iteration: the nested task's configuration (references still in it) and the iteration's input."""
    return {"task_key": row["task_key"], "type": row["type"], "config": row["config"], "retries": row["retries"], "retry": row.get("retry"),
            "timeout_seconds": row.get("timeout_seconds") or 0, "description": row.get("description") or "", "depends_on": [], "run_if": "all_success", "outcomes": {},
            "ref_name": nested_key, "has_input": True, "input": row["input"]}


def _run_iteration(ctx: TaskCtx, task: dict[str, Any]) -> str:
    from app.routers import jobs as router

    if ctx.ctl.cancel or ctx.stop.is_set():  # the run was cancelled, or the For each task ran out of time, before this iteration got its turn
        store.update_task(ctx.run_id, task["task_key"], status="cancelled", end_time=store.now_ms(), error="Run canceled" if ctx.ctl.cancel else "The For each task was stopped")
        return "cancelled"
    return router._execute_task(ctx.run_id, ctx.job, task, ctx.ctl, ctx.principal, ctx.stop)


def _run_for_each(ctx: TaskCtx) -> tuple[bool, str | None]:
    """Run the nested task once per input, `concurrency` at a time. Every iteration is a task run of its own (retries, timeout, log, values), kept in the run next to
    the For each task's. A repair finds the iterations again and runs only the ones that did not succeed. The task succeeds when every iteration did."""
    config, tl, key = ctx.config, ctx.tl, ctx.key
    nested = config["task"]
    rows = store.iterations(ctx.run_id, key)
    if rows:
        tl.line(f"Repair: {sum(1 for r in rows if r['status'] != 'success')} of {len(rows)} iterations run again")
    else:
        inputs = parse_inputs(config["inputs"])
        store.create_iterations(ctx.run_id, key, nested, inputs)
        rows = store.iterations(ctx.run_id, key)
        tl.line(f"{len(rows)} iteration{'s' if len(rows) != 1 else ''} of '{nested['task_key']}', {min(int(config.get('concurrency') or 1), MAX_CONCURRENCY)} at a time")
    todo = [r for r in rows if r["status"] != "success"]
    if todo:
        workers = max(1, min(int(config.get("concurrency") or 1), MAX_CONCURRENCY, len(todo)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=f"job-run-{ctx.run_id}-each") as pool:
            futures = {pool.submit(contextvars.copy_context().run, _run_iteration, ctx, _iteration_task(nested["task_key"], r)): r for r in todo}
            for done in as_completed(futures):
                row = futures[done]
                if done.exception() is not None:
                    log.error("iteration %s of task %s of run %s crashed: %s", row["iteration"], key, ctx.run_id, done.exception())
                    store.update_task(ctx.run_id, row["task_key"], status="failed", end_time=store.now_ms(), error=f"Internal error: {done.exception()}")
                    tl.line(f"Iteration {row['iteration']}: failed (internal error)")
                else:
                    tl.line(f"Iteration {row['iteration']}: {done.result()}")
    counts = store.iteration_summary(ctx.run_id, key)
    ctx.output["iterations"] = counts
    if counts["success"] == counts["total"]:
        return True, None
    first = next(iter(store.iterations(ctx.run_id, key, status="failed", limit=1)), None)
    reason = f"{counts['failed']} of {counts['total']} iterations failed" if counts["failed"] else f"{counts['total'] - counts['success']} of {counts['total']} iterations did not run"
    return False, reason + (f". Iteration {first['iteration']}: {first['error']}" if first and first.get("error") else "")


# ---------------------------------------------------------------- remote

def _run_remote(ctx: TaskCtx) -> tuple[bool, str | None]:
    """A task with run_on: dbt, SQL, Python or a shell command on a worker host over SSH. Audited as job.remote_run."""
    task, tl = ctx.task, ctx.tl
    config = task["config"]
    ok, err = False, "Did not run"
    try:
        tl.line(remote_jobs.banner(config["run_on"]))
        if task["type"] == "sql":
            ok, err = _run_sql(ctx)
        elif task["type"] == "dbt":
            ok, err = remote_jobs.run_dbt(config, tl.line, ctx.stop)
        elif task["type"] == "python":
            ok, err = remote_jobs.run_python(config, ctx.run.get("parameters") or {}, ValueFilter(ctx), ctx.stop)
        else:
            ok, err = remote_jobs.run_shell(config, ValueFilter(ctx), ctx.stop)
    except remote_jobs.RemoteJobError as e:
        tl.line(f"Error: {e}")
        ok, err = False, str(e)
    finally:
        remote_jobs.audit(ctx.principal.get("username") or "", config["run_on"], task["type"], ctx.run_id, ctx.key, ok, err)
    return ok, err


def _run_serverless(ctx: TaskCtx) -> tuple[bool, str | None]:
    """A task with run_on a serverless pool: a worker cold starts (or is reused) and the task runs on it. Audited as job.serverless_run."""
    from app.stores.settings import NotFound

    task, tl = ctx.task, ctx.tl
    try:
        tl.line(serverless_tasks.banner(task["config"]["run_on"]))
    except NotFound:
        tl.line("Error: the serverless pool this task runs on no longer exists")
        return False, "The serverless pool this task runs on no longer exists"
    if task["type"] == "sql":
        return _run_sql(ctx)
    sink = tl.line if task["type"] == "dbt" else ValueFilter(ctx)
    return serverless_tasks.run(task["type"], task["config"], ctx.run.get("parameters") or {}, sink, ctx.stop, ctx.run_id, ctx.key, ctx.principal.get("username") or "")


@contextmanager
def _git_checkout(ctx: TaskCtx) -> Iterator[jobsource.Checkout]:
    """Clean worktree of the task's repo ref for this run; the commit is recorded on the run and the task output."""
    source = ctx.config["source"]
    push = (ctx.run.get("git") or {}).get("push")
    ctx.tl.line(f"Checking out branch {source['branch']} of the Git folder into a clean worktree")
    with jobsource.checkout(source, ctx.run_id, ctx.key, push) as co:
        entry = {"task_key": ctx.key, "repo_id": co.repo_id, "repo": co.repo_name, "branch": co.branch, "sha": co.sha, "path": source["path"]}
        store.add_run_git(ctx.run_id, entry)
        ctx.output["git"] = entry
        ctx.tl.line(f"Commit {co.sha} ({co.repo_name}@{co.branch}{', pushed ' + push['sha'][:8] if push and push.get('sha', '').startswith(co.sha[:8]) else ''})")
        yield co


def _run_from_git(ctx: TaskCtx) -> tuple[bool, str | None]:
    """dbt, SQL and notebook tasks whose code lives in a repository: run it from the checked out file or folder."""
    t = ctx.task["type"]
    try:
        with _git_checkout(ctx) as co:
            if t == "dbt":
                if not (co.path / "dbt_project.yml").is_file():
                    return False, f"{ctx.config['source']['path'] or '/'} has no dbt_project.yml"
                return _run_dbt(ctx, project_dir=co.path)
            if not co.path.is_file():
                return False, f"{ctx.config['source']['path']} is not a file"
            text = co.path.read_text(encoding="utf-8", errors="replace")
            if t == "sql":
                if not text.strip():
                    return False, "The SQL file is empty"
                ctx.task = {**ctx.task, "config": {**ctx.config, "statement": text}}
                return _run_sql(ctx)
            from app import notebookio
            from app.kernel import notebook_run

            try:
                content, _notes, _fmt = notebookio.parse(text, co.path.name)
            except notebookio.NotebookFormatError as e:
                ctx.tl.line(f"Error: {e}")
                return False, str(e)
            params = {**(ctx.run.get("parameters") or {}), **{str(k): str(v) for k, v in (ctx.config.get("parameters") or {}).items()}}
            return notebook_run.run_content(co.path.name, content, ctx.tl.line, lambda: ctx.stop.is_set(), params,
                                            principal_id=ctx.principal.get("id"), context=ctx.context, principal=ctx.principal, libraries=ctx.config.get("libraries"))
    except (ops.GitError, credentials.CredentialError, git_store.GitStoreError) as e:
        ctx.tl.line(f"Error: {e}")
        return False, str(e).splitlines()[0]


def run_task(ctx: TaskCtx) -> tuple[bool, str | None]:
    job_id = ctx.job.get("id")
    with (hooks.job_task(ctx.task["type"], **{"job.task.key": ctx.task.get("task_key")}),  # span and duration metric (app/ops/hooks.py)
          lineage_capture.entity("JOB", job_id, ctx.run_id, job_id=job_id, job_run_id=ctx.run_id)):  # the tables this task writes carry the job and the run (`system.access.table_lineage`)
        return _run_task(ctx)


def _run_task(ctx: TaskCtx) -> tuple[bool, str | None]:
    t = ctx.task["type"]
    if ctx.config.get("run_on"):
        return _run_serverless(ctx) if serverless_tasks.targets(ctx.config) else _run_remote(ctx)
    if ctx.config.get("source") and t in ("dbt", "sql", "notebook"):
        return _run_from_git(ctx)
    if t == "dbt":
        return _run_dbt(ctx)
    if t == "sql":
        return _run_sql(ctx)
    if t == "python":
        return _run_python_local(ctx)
    if t == "notebook":
        return _run_notebook(ctx)
    if t == "run_job":
        return _run_job(ctx)
    if t == "if_else":
        return _run_condition(ctx)
    if t == "for_each":
        return _run_for_each(ctx)
    if t == "dashboard":
        from app import dashboard_refresh

        return dashboard_refresh.run_dashboard_task(ctx.config, ctx.tl.line, lambda: ctx.stop.is_set())
    if t == "quality":
        from app.quality import gate

        return gate.run_gate(ctx.config, ctx.tl.line, ctx.stop)
    if t == "docintel":
        from app.docintel import jobtask

        return jobtask.run_task(ctx.config, ctx.tl.line, ctx.stop, ctx.principal, ctx.output)
    return False, f"Unsupported task type '{t}'"
