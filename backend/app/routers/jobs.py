# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Jobs and pipelines: task graphs of dbt, SQL, Python, notebook, shell, run-job and if/else tasks with job parameters and task
values, schedule, continuous and file arrival triggers, notifications, runs, logs, cancel and repair."""
import contextvars
import json
import logging
import os
import stat as stat_module
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Callable, Literal
from zoneinfo import ZoneInfo, available_timezones

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, ValidationError

from app import pagination as pg
from app.pagination_routes import paged
from app import dashboard_refresh, dbtaccess, diagnostics, job_notify, job_tasks, notify, retry, secrets_manager, workers
from app.auth import rbac
from app.cron import parse_cron
from app.retry import RetryOptions
from app.docintel import jobtask as docintel_jobtask
from app.quality import gate
from app.git import jobsource
from app.stores import git as git_store
from app.cloud import hosts, remote_jobs
from app.engines import EngineError, engine_names, get_engine
from app.governance import compute_policy
from app.governance import context as governance
from app.governance.rewrite import DataPolicyDenied
from app.routers import dbt as dbt_router
from app.routers.ml_permissions import require_level, require_visible
from app.routers.settings import audit, current_principal
from app.routers.sql import ParamValue
from app.serverless import tasks as serverless_tasks
from app.stores import cloud as cloud_store
from app.stores import destinations as destinations_store
from app.stores import settings as settings_store
from app.stores import jobs as store
from app.stores import ml as ml_store
from app.stores import serverless as serverless_store
from app.stores import workspace as workspace_store

log = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/api/jobs", tags=["jobs"])

# Task types that execute code on this server or on a host the workspace controls: they need the code.execute permission, not just sql.execute.
_CODE_TASKS = {"dbt", "python", "notebook", "shell"}


def _code_refusal(p: dict[str, Any], task_types: Any) -> str | None:
    """Why `p` may not run tasks of these types (the permission it lacks), or None."""
    types = set(task_types)
    if _CODE_TASKS & types and not rbac.has_permission(p["id"], "code.execute"):
        return "Jobs with dbt, Python, notebook or shell tasks run code on the server and need the code.execute permission."
    if "sql" in types and not rbac.has_permission(p["id"], "sql.execute"):
        return "Jobs with SQL tasks need the sql.execute permission."
    if "docintel" in types and not rbac.has_permission(p["id"], "docintel.run"):
        return "Jobs with Document Intelligence tasks need the docintel.run permission."
    return None


def _require_code(p: dict[str, Any], task_types: Any) -> None:
    reason = _code_refusal(p, task_types)
    if reason:
        raise HTTPException(status_code=403, detail=reason)


def _body_types(tasks: list[Any]) -> set[str]:
    """The task types of a request body, a For each task's nested task included."""
    out: set[str] = set()
    for t in tasks:
        out.add(t.type)
        nested = t.config.get("task") if t.type == "for_each" else None
        if isinstance(nested, dict) and isinstance(nested.get("type"), str):
            out.add(nested["type"])
    return out


def _stored_types(tasks: list[dict[str, Any]]) -> set[str]:
    return {t["type"] for t in job_tasks.with_nested(tasks)}


# What a task may point at in the workspace, and the level a person needs on it to create or change that reference. At run time the run-as person must hold the
# same level (job_tasks and dashboard_refresh check it and fail the task with a plain message).
_REFERENCES = {"notebook_id": ("notebook", "CAN_RUN"), "query_id": ("query", "CAN_VIEW"), "dashboard_id": ("dashboard", "CAN_VIEW"), "job_id": ("job", "CAN_MANAGE_RUN")}


def _references(tasks: list[dict[str, Any]]) -> set[tuple[str, str, str]]:
    return {(kind, str(t["config"][key]), level) for t in job_tasks.with_nested(tasks) for key, (kind, level) in _REFERENCES.items() if t["config"].get(key)}


def _require_references(p: dict[str, Any], tasks: list[dict[str, Any]], current: list[dict[str, Any]] | None = None) -> None:
    """403 when a task points at a notebook, saved query or dashboard that `p` may not use. A reference the job already held is not asked again, so a
    manager can still edit the other parts of a job that points at something private. The answer is the same for a hidden and a missing item."""
    for kind, ref, level in sorted(_references(tasks) - _references(current or [])):
        try:
            require_level(p, kind, ref, level)
        except HTTPException:
            raise HTTPException(status_code=403, detail=f"A task points at a {kind} you cannot use here. It needs {level} on it.") from None


def _require_data_access(p: dict[str, Any], tasks: list[dict[str, Any]], current: list[dict[str, Any]] | None = None) -> None:
    """403 (naming the privilege) when `p` could not run a local SQL or dbt task it saves: a job must not let someone write where they could not write themselves.
    Tasks the job already held unchanged are not asked again. A statement or selection that holds {{references}} cannot be read before the run and is
    checked when it runs, for the person the run acts as."""
    held = {(t["task_key"], json.dumps(t["config"], sort_keys=True)) for t in job_tasks.with_nested(current or [])}
    for t in job_tasks.with_nested(tasks):
        cfg = t["config"]
        if cfg.get("run_on") or cfg.get("source") or (t["task_key"], json.dumps(cfg, sort_keys=True)) in held:
            continue
        if t["type"] == "sql" and "{{" not in cfg.get("statement", "{{"):
            try:
                get_engine(cfg.get("engine")).governed_plan(cfg["statement"])
            except DataPolicyDenied:
                raise
            except EngineError:
                continue  # a statement the engine cannot plan is reported when it runs
        elif t["type"] == "dbt" and "{{" not in json.dumps(cfg):
            try:
                spec = dbt_router.DbtSpec.model_validate(cfg)
                spec.validate_args()
            except ValueError:
                continue
            dbtaccess.authorize(spec, p)


# ---------------------------------------------------------------- cron (the syntax and parser are shared by every scheduler: app/cron.py)

def next_fire(schedule: dict[str, Any], after_ms: int) -> int | None:
    return parse_cron(schedule["cron"]).next_after(after_ms, ZoneInfo(schedule["timezone"]))


# ---------------------------------------------------------------- models

NAME = job_tasks.NAME
MAX_SCAN_FILES = 20_000
FILE_POLL_MS = 5_000
MAX_PARALLEL_TASKS = 4


class ScheduleIn(BaseModel):
    cron: str
    timezone: str = "UTC"
    paused: bool = False


class ContinuousIn(BaseModel):
    paused: bool = False


class FileArrivalIn(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    min_interval_seconds: int = Field(default=60, ge=0, le=86400)
    wait_seconds: int = Field(default=0, ge=0, le=3600)
    paused: bool = False


class ParameterIn(BaseModel):
    name: str = Field(pattern=rf"^{NAME}$")
    default: str = ""


class NotifyDestinationIn(BaseModel):
    destination_id: str
    events: list[Literal["start", "success", "failure"]] = Field(min_length=1)


class NotificationsIn(BaseModel):
    destinations: list[NotifyDestinationIn] = []
    mute_skipped: bool = False
    mute_canceled: bool = False


class PositionIn(BaseModel):
    x: float
    y: float


class JobRetryOptions(RetryOptions):
    """A job task retries at once after any failure and not after a timeout unless asked, as Databricks does (max_retries with min_retry_interval_millis unset
    and retry_on_timeout off, docs.databricks.com/api/workspace/jobs/create); the options an ingestion pipeline shares default to temporary errors only. A job
    picks 'temporary errors only', a delay or a backoff per task or in its default policy."""
    initial_delay_seconds: int = Field(default=0, ge=0, le=retry.MAX_DELAY_SECONDS)
    retry_on: retry.RetryOn = "all"
    retry_on_timeout: bool = False


class DefaultRetryIn(JobRetryOptions):
    retries: int = Field(default=0, ge=0, le=retry.MAX_ATTEMPTS - 1)


class TaskIn(BaseModel):
    task_key: str = Field(pattern=r"^[A-Za-z0-9_.\-]{1,100}$")
    type: Literal["dbt", "sql", "shell", "python", "notebook", "run_job", "if_else", "dashboard", "quality", "docintel", "for_each"]
    description: str = ""
    depends_on: list[str] = []
    retries: int | None = Field(default=None, ge=0, le=retry.MAX_ATTEMPTS - 1)  # extra attempts after a failure; None takes the job's default policy
    retry: JobRetryOptions | None = None
    run_if: Literal["all_success", "at_least_one_success", "none_failed", "all_done", "at_least_one_failed", "all_failed"] = "all_success"
    outcomes: dict[str, Literal["true", "false"]] = {}
    timeout_seconds: int = Field(default=0, ge=0, le=86400)
    position: PositionIn | None = None
    config: dict[str, Any]


class JobIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    kind: Literal["job", "pipeline"] = "job"
    tasks: list[TaskIn] = []
    schedule: ScheduleIn | None = None
    continuous: ContinuousIn | None = None
    file_arrival: FileArrivalIn | None = None
    parameters: list[ParameterIn] = []
    notifications: NotificationsIn = NotificationsIn()
    tags: dict[str, str] = {}
    max_concurrent: int = Field(default=1, ge=1, le=10)
    default_retry: DefaultRetryIn | None = None  # tasks that set no retries of their own take this policy
    run_as: str | None = Field(default=None, min_length=1, max_length=320)  # the user or service principal every run executes as; omitted on an update: unchanged (clear it with POST /{id}/run-as)
    timeout_seconds: int = Field(default=0, ge=0, le=2_592_000)  # a run that is still going after this many seconds is stopped and failed as timed out; 0: no limit


class RunIn(BaseModel):
    parameters: dict[str, str] = {}
    idempotency_token: str | None = Field(default=None, min_length=1, max_length=64)  # a repeated request with the same token returns the run it started (Databricks run-now)


def _bad(msg: str) -> HTTPException:
    return HTTPException(status_code=422, detail=msg)


def _topological(tasks: list[dict[str, Any]]) -> list[str]:
    deps = {t["task_key"]: t["depends_on"] for t in tasks}
    order: list[str] = []
    state: dict[str, int] = {}

    def visit(k: str) -> None:
        if state.get(k) == 2:
            return
        if state.get(k) == 1:
            raise _bad(f"task dependencies form a cycle at '{k}'")
        state[k] = 1
        for d in deps[k]:
            visit(d)
        state[k] = 2
        order.append(k)

    for k in deps:
        visit(k)
    return order


def _ancestors(tasks: list[dict[str, Any]], key: str) -> set[str]:
    deps = {t["task_key"]: t["depends_on"] for t in tasks}
    out: set[str] = set()
    stack = list(deps[key])
    while stack:
        k = stack.pop()
        if k not in out:
            out.add(k)
            stack.extend(deps[k])
    return out


def _strings(obj: Any) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, list):
        return [s for v in obj for s in _strings(v)]
    if isinstance(obj, dict):
        return [s for k, v in obj.items() if k != "run_on" for s in _strings(v)]
    return []


def _mask_refs(text: str | None) -> str | None:
    return None if text is None else job_tasks.INPUT_REF.sub("x", job_tasks.REF.sub("x", text))


def _reaches(start: int, target: int, seen: set[int] | None = None) -> bool:
    """True when job `start` runs job `target` through nested run-job tasks (directly or indirectly)."""
    seen = seen if seen is not None else set()
    if start == target:
        return True
    if start in seen:
        return False
    seen.add(start)
    job = store.get_job(start)
    return any(_reaches(int(t["config"]["job_id"]), target, seen) for t in (job_tasks.with_nested(job["tasks"]) if job else []) if t["type"] == "run_job")


def _for_each_config(t: TaskIn, job_id: int | None, param_names: set[str]) -> dict[str, Any]:
    """The stored configuration of a For each task: its inputs, concurrency and the nested task, which is normalized like any task of its own (docs.databricks.com/gcp/en/jobs/tasks/for-each).
    The nested task carries its own key, which downstream tasks use to read its task values, and can use {{input}} and {{input.<key>}} in its configuration."""
    cfg, where = t.config, f"task '{t.task_key}'"
    unknown = sorted(set(cfg) - {"inputs", "concurrency", "task"})
    if unknown:
        raise _bad(f"{where}: unknown For each setting '{unknown[0]}'; use inputs, concurrency and task")
    if t.retries is not None or t.retry is not None:
        raise _bad(f"{where}: a For each task does not retry itself; set the retries of the task it loops over")
    inputs = cfg.get("inputs")
    if not isinstance(inputs, str) or not inputs.strip():
        raise _bad(f"{where}: enter the inputs, a JSON array or a reference to one such as {{{{job.parameters.names}}}}")
    inputs = inputs.strip()
    if len(inputs) > job_tasks.MAX_INPUTS_CHARS:
        raise _bad(f"{where}: the inputs are at most {job_tasks.MAX_INPUTS_CHARS} characters; keep a longer list in a task value or a job parameter and reference it")
    if not job_tasks.references(inputs):  # a literal array can be checked now; a reference is checked when the task starts
        try:
            job_tasks.parse_inputs(inputs)
        except job_tasks.Unresolved as e:
            raise _bad(f"{where}: {e}") from e
    concurrency = cfg.get("concurrency", 1)
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or not 1 <= concurrency <= job_tasks.MAX_CONCURRENCY:
        raise _bad(f"{where}: concurrency must be a whole number from 1 to {job_tasks.MAX_CONCURRENCY}")
    raw = cfg.get("task")
    if not isinstance(raw, dict):
        raise _bad(f"{where}: add the task to loop over")
    if raw.get("depends_on") or raw.get("outcomes") or raw.get("run_if", "all_success") != "all_success":
        raise _bad(f"{where}: the task to loop over has no dependencies or run condition of its own")
    try:
        nested_in = TaskIn.model_validate({**raw, "depends_on": [], "outcomes": {}, "run_if": "all_success"})
    except ValidationError as e:
        first = e.errors()[0]
        raise _bad(f"{where}: the task to loop over is not valid ({'.'.join(str(x) for x in first['loc'])}: {first['msg']})") from e
    if nested_in.type not in job_tasks.NESTED_TYPES:
        raise _bad(f"{where}: a For each task cannot loop over a {nested_in.type.replace('_', ' ')} task; use a {', '.join(job_tasks.NESTED_TYPES)} task")
    if nested_in.task_key == t.task_key:
        raise _bad(f"{where}: the task to loop over needs a key of its own")
    nested = _normalize_task(nested_in, job_id, param_names)
    return {"inputs": inputs, "concurrency": concurrency, "task": {k: nested[k] for k in ("task_key", "type", "description", "config", "retries", "retry", "timeout_seconds")}}


def _task_folder(value: Any, where: str) -> str:
    """The id of the workspace folder a Python task imports from, given as an id or an absolute path such as /Shared/etl. The run-as person's own access to its files
    is applied when the task runs (app/workspace_files/snapshot.py), so a folder they cannot read contributes nothing."""
    text = str(value).strip()
    try:
        node = workspace_store.find_by_path(text, workspace_store.ROOT_ID) if text.startswith("/") else workspace_store.item(text, "folder")
    except LookupError as e:
        raise _bad(f"{where}: choose an existing workspace folder for the script's imports") from e
    if node["kind"] != "folder":
        raise _bad(f"{where}: the script's import folder must be a workspace folder")
    return node["id"]


def _task_libraries(cfg: dict[str, Any], task_type: str, run_on: Any, where: str) -> list[dict[str, Any]]:
    """The task's `libraries` (Databricks shape: {"pypi": {"package": "x==1"}}, {"requirements": "/path"}, {"whl": "/path"}), checked for shape and for the package policy
    that applies right now. Requirements files and wheels are workspace files and are read, as the run-as person, when the task runs."""
    value = cfg.get("libraries")
    if not value:
        return []
    if task_type not in ("python", "notebook") or run_on:
        raise _bad(f"{where}: libraries are installed for Python and notebook tasks that run on this server")
    from app.sandbox.packages import policy as pkg_policy
    from app.sandbox.packages import requirements as pkg_req

    try:
        libraries = pkg_req.normalize_libraries(value)
        ctx = pkg_req.Context(policy=pkg_policy.get())
        for lib in libraries:
            if "pypi" in lib:
                pkg_req.parse_requirement(lib["pypi"]["package"], ctx)
    except pkg_req.RequirementError as e:
        raise _bad(f"{where}: {e}") from e
    return libraries


def _normalize_task(t: TaskIn, job_id: int | None, param_names: set[str]) -> dict[str, Any]:
    cfg = t.config
    where = f"task '{t.task_key}'"
    run_on = None
    if t.type in ("notebook", "run_job", "if_else", "dashboard", "quality", "docintel", "for_each") and cfg.get("run_on"):
        raise _bad(f"{where}: {t.type.replace('_', ' ')} tasks always run on this server")
    if t.type in ("shell",) or cfg.get("run_on") is not None:
        if not cfg.get("run_on"):
            raise _bad(f"{where}: shell tasks run on a host; choose one in run_on")
        serverless = serverless_tasks.targets(cfg)
        try:
            run_on = (serverless_tasks.check_run_on if serverless else remote_jobs.check_run_on)(t.task_key, t.type, cfg)
        except ValueError as e:
            raise _bad(str(e)) from e
        if serverless:
            pool = serverless_store.get_pool(run_on["serverless"])
            compute_policy.enforce("job.run_on", {"name": pool["name"], "host": pool["name"], "provider": pool["kind"], "region": pool["config"].get("region") or "",
                                                  "task_type": t.type, "engine": "serverless"}, resource_id=run_on["serverless"])
        else:
            compute_policy.enforce("job.run_on", compute_policy.host_attrs(cloud_store.get_connection(run_on["host"]), task_type=t.type, engine=cfg.get("engine") or ""),
                                   resource_id=run_on["host"])
    source = None
    if cfg.get("source"):
        if t.type not in ("dbt", "sql", "notebook") or run_on:
            raise _bad(f"{where}: only dbt, SQL and notebook tasks that run on this server can use a Git folder as their source")
        try:
            source = jobsource.normalize(cfg["source"], where)
        except ValueError as e:
            raise _bad(str(e)) from e
        if t.type == "sql" and not source["path"]:
            raise _bad(f"{where}: choose the SQL file in the repository")
    libraries = _task_libraries(cfg, t.type, run_on, where)
    if t.type == "dbt":
        try:
            spec = dbt_router.DbtSpec.model_validate(cfg)
            spec.validate_args()
            probe = spec.model_copy(update={"select": _mask_refs(spec.select), "exclude": _mask_refs(spec.exclude), "vars": _mask_refs(spec.vars)})
            probe.validate_args()
        except ValueError as e:
            raise _bad(f"{where}: {e}") from e
        config: dict[str, Any] = spec.model_dump()
    elif t.type == "shell":
        command = str(cfg.get("command", "")).strip()
        if not command:
            raise _bad(f"{where}: shell command is empty")
        config = {"command": command}
    elif t.type == "python":
        code = str(cfg.get("code", ""))
        if not code.strip():
            raise _bad(f"{where}: the Python script is empty")
        args = cfg.get("parameters") or []
        if not isinstance(args, list):
            raise _bad(f"{where}: parameters must be a list of command line arguments")
        config = {"code": code, "parameters": [str(a) for a in args]}
        if cfg.get("folder"):  # internal to this app (Databricks has no equivalent): the workspace folder the script imports modules from
            config["folder"] = _task_folder(cfg["folder"], where)
        if libraries:
            config["libraries"] = libraries
    elif t.type == "notebook":
        params = cfg.get("parameters") or {}
        if not isinstance(params, dict):
            raise _bad(f"{where}: notebook parameters must be key/value pairs")
        params = {str(k): str(v) for k, v in params.items() if str(k).strip()}
        if source:
            if not source["path"]:
                raise _bad(f"{where}: choose the notebook file in the repository")
            config = {"parameters": params}
        else:
            nid = str(cfg.get("notebook_id", ""))
            try:
                if workspace_store.kind_of(nid) != "notebook":
                    raise _bad(f"{where}: the selected workspace object is not a notebook")
            except LookupError as e:
                raise _bad(f"{where}: choose an existing notebook") from e
            config = {"notebook_id": nid, "parameters": params}
        if libraries:
            config["libraries"] = libraries
    elif t.type == "dashboard":
        try:
            config = dashboard_refresh.validate_task_config(cfg)
        except ValueError as e:
            raise _bad(f"{where}: {e}") from e
    elif t.type == "quality":
        try:
            config = gate.validate_task_config(cfg)
        except ValueError as e:
            raise _bad(f"{where}: {e}") from e
    elif t.type == "docintel":
        try:
            config = docintel_jobtask.validate_task_config(cfg)
        except ValueError as e:
            raise _bad(f"{where}: {e}") from e
    elif t.type == "run_job":
        try:
            target = int(cfg.get("job_id"))
        except (TypeError, ValueError) as e:
            raise _bad(f"{where}: choose the job to run") from e
        child = store.get_job(target)
        if child is None:
            raise _bad(f"{where}: job {target} does not exist")
        if job_id is not None and _reaches(target, job_id):
            raise _bad(f"{where}: running job '{child['name']}' from here would start this job again (a loop)")
        params = {str(k): str(v) for k, v in (cfg.get("parameters") or {}).items() if str(k).strip()}
        known = {p["name"] for p in child["parameters"]}
        unknown = sorted(set(params) - known)
        if unknown:
            raise _bad(f"{where}: job '{child['name']}' has no parameter named {unknown[0]}")
        config = {"job_id": target, "parameters": params}
    elif t.type == "sql":
        statement = str(cfg.get("statement", "")).strip()
        engine = cfg.get("engine") or None
        if not statement and not source:
            raise _bad(f"{where}: SQL statement is empty")
        if engine and not run_on and engine not in engine_names():
            raise _bad(f"{where}: unknown engine '{engine}'")
        config = {"engine": engine} if source else {"statement": statement, "engine": engine}
        if cfg.get("query_id") and not source:
            # A task made by Schedule in the SQL editor: it remembers the saved query it came from (kept if the query is later deleted) and the parameter values to run with.
            config["query_id"] = str(cfg["query_id"])
            params = cfg.get("params") or {}
            try:
                config["params"] = {str(k): ParamValue.model_validate(v).model_dump() for k, v in params.items()}
            except (AttributeError, ValueError) as e:
                raise _bad(f"{where}: query parameters must map each name to a type and a value") from e
    elif t.type == "for_each":
        config = _for_each_config(t, job_id, param_names)
    else:
        left, op = str(cfg.get("left", "")).strip(), cfg.get("op")
        if not left:
            raise _bad(f"{where}: the condition needs a left operand")
        if op not in job_tasks.OPERATORS:
            raise _bad(f"{where}: operator must be one of {', '.join(job_tasks.OPERATORS)}")
        config = {"left": left, "op": op, "right": str(cfg.get("right", ""))}
    if run_on:
        config["run_on"] = run_on
    if source:
        config["source"] = source
    if t.timeout_seconds:
        if t.type == "if_else":
            raise _bad(f"{where}: a condition cannot be time limited")
        if t.type == "sql" and not run_on and get_engine(config.get("engine")).name != "duckdb":
            raise _bad(f"{where}: only a DuckDB statement can be interrupted, so a SQL task on another engine cannot be time limited")
    for text in _strings(config):
        for ref in job_tasks.references(text):
            try:
                kind, name, key = job_tasks.split_reference(ref)
            except job_tasks.Unresolved as e:
                raise _bad(f"{where}: {e}") from e
            if kind == "parameters" and name not in param_names:
                raise _bad(f"{where}: references job parameter '{name}', which is not defined")
    retries, retry_options = t.retries, None
    if retries is not None:
        retry_options = (t.retry or JobRetryOptions()).model_dump()
    elif t.retry is not None:
        raise _bad(f"{where}: retry options need a retries count; leave both empty to use the job default")
    out: dict[str, Any] = {"task_key": t.task_key, "type": t.type, "description": t.description, "depends_on": t.depends_on,
                           "retries": retries, "retry": retry_options, "run_if": t.run_if, "outcomes": dict(t.outcomes),
                           "timeout_seconds": t.timeout_seconds, "config": config}
    if t.position:
        out["position"] = {"x": t.position.x, "y": t.position.y}
    return out


def _scan_files(path: str) -> dict[str, int]:
    """Every regular file below `path` with its modification time in nanoseconds. Raises OSError, or ValueError past the file cap."""
    root = Path(path)
    if not root.is_dir():
        raise OSError(f"{path} is not a directory")
    out: dict[str, int] = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            try:
                st = os.stat(os.path.join(dirpath, name))
            except OSError:
                continue
            if stat_module.S_ISREG(st.st_mode):
                out[os.path.relpath(os.path.join(dirpath, name), root)] = st.st_mtime_ns
                if len(out) > MAX_SCAN_FILES:
                    raise ValueError(f"The directory holds more than {MAX_SCAN_FILES} files")
    return out


def _require_watchable(path: str) -> None:
    """403 unless the person saving may read this server path: a volume needs READ VOLUME, this workspace's own storage is refused, and any other path needs
    code.execute (the same rule ingestion pipelines apply to a server path). Without it a file arrival trigger would be a way to list what the server holds."""
    from app.ingest.errors import IngestError
    from app.ingest.sources import server_path

    try:
        server_path(Path(path), "The watched folder")
    except IngestError as e:
        raise HTTPException(status_code=403, detail=str(e)) from e



def _normalize(body: JobIn, job_id: int | None = None, current: dict[str, Any] | None = None) -> dict[str, Any]:
    if not body.name.strip():
        raise _bad("the job name cannot be blank")
    keys = [t.task_key for t in body.tasks]
    if len(set(keys)) != len(keys):
        raise _bad("task keys must be unique")
    param_names = [p.name for p in body.parameters]
    if len(set(param_names)) != len(param_names):
        raise _bad("job parameter names must be unique")
    by_key = {t.task_key: t for t in body.tasks}
    tasks: list[dict[str, Any]] = []
    for t in body.tasks:
        for d in t.depends_on:
            if d not in keys:
                raise _bad(f"task '{t.task_key}' depends on unknown task '{d}'")
            if d == t.task_key:
                raise _bad(f"task '{t.task_key}' cannot depend on itself")
        for up in t.outcomes:
            if up not in t.depends_on or by_key[up].type != "if_else":
                raise _bad(f"task '{t.task_key}': an outcome is set for '{up}', which is not an upstream condition task")
        tasks.append(_normalize_task(t, job_id, set(param_names)))
    _topological(tasks)
    nested_owner = {t["config"]["task"]["task_key"]: t["task_key"] for t in tasks if t["type"] == "for_each"}  # the key of a looped task -> the For each task that runs it
    nested_keys = [t["config"]["task"]["task_key"] for t in tasks if t["type"] == "for_each"]
    clash = sorted({k for k in nested_keys if nested_keys.count(k) > 1} | (set(nested_keys) & set(keys)))
    if clash:
        raise _bad(f"the task key '{clash[0]}' is used twice; the task a For each task loops over needs a key of its own, different from every other task")
    for t in tasks:
        ancestors = _ancestors(tasks, t["task_key"])
        for text in _strings(t["config"]):
            for ref in job_tasks.references(text):
                kind, name, key = job_tasks.split_reference(ref)
                if kind == "values" and nested_owner.get(key, key) in ancestors:  # a looped task's values come from the For each task that runs it
                    continue
                if kind in ("values", "state") and key not in ancestors:
                    raise _bad(f"task '{t['task_key']}': reads a value of '{key}', which does not run before it. Add '{nested_owner.get(key, key)}' to Depends on")
    if body.kind == "pipeline" and not (len(tasks) == 1 and tasks[0]["type"] == "dbt"):
        raise _bad("a pipeline is a single dbt task")
    if sum(x is not None for x in (body.schedule, body.continuous, body.file_arrival)) > 1:
        raise _bad("a job has one trigger: scheduled, continuous or file arrival")
    schedule = None
    next_run = None
    if body.schedule:
        try:
            ZoneInfo(body.schedule.timezone)
            schedule = body.schedule.model_dump()
            schedule["cron"] = " ".join(schedule["cron"].split())
            fire = next_fire(schedule, store.now_ms())
        except (ValueError, KeyError) as e:
            raise _bad(str(e) if isinstance(e, ValueError) else f"unknown timezone '{body.schedule.timezone}'") from e
        if fire is None:
            raise _bad("cron expression never fires")
        next_run = None if schedule["paused"] else fire
    file_arrival, trigger_state = None, None
    if body.file_arrival:
        path = str(Path(body.file_arrival.path).expanduser())
        if not os.path.isabs(path):
            raise _bad("the file arrival path must be an absolute directory path on this server")
        file_arrival = {**body.file_arrival.model_dump(), "path": path}
        previous = (current or {}).get("file_arrival")
        state = (current or {}).get("trigger_state")
        if previous and previous["path"] == path and state and "seen" in state:
            trigger_state = state
        else:  # new location: only files that appear after saving fire the trigger
            _require_watchable(path)
            try:
                trigger_state = {"seen": _scan_files(path), "last_check": store.now_ms(), "last_error": None}
            except (OSError, ValueError) as e:
                raise _bad(f"cannot watch {path}: {e}") from e
    destinations_in = body.notifications.destinations
    if len({d.destination_id for d in destinations_in}) != len(destinations_in):
        raise _bad("a destination can be added to the notifications only once")
    for d in destinations_in:
        try:
            destinations_store.get(d.destination_id)
        except destinations_store.NotFound as e:
            raise _bad("a selected notification destination no longer exists") from e
    return {"name": body.name.strip(), "description": body.description, "kind": body.kind, "tasks": tasks,
            "schedule": schedule, "continuous": body.continuous.model_dump() if body.continuous else None,
            "file_arrival": file_arrival, "trigger_state": trigger_state,
            "parameters": [{"name": p.name, "default": p.default} for p in body.parameters],
            "notifications": body.notifications.model_dump(),
            "tags": {k.strip(): v for k, v in body.tags.items() if k.strip()},
            "max_concurrent": body.max_concurrent, "default_retry": body.default_retry.model_dump() if body.default_retry else None,
            "timeout_seconds": body.timeout_seconds, "next_run_at": next_run}


# ---------------------------------------------------------------- execution

RunCtl = job_tasks.RunCtl
CTL = job_tasks.CTL


def effective_parameters(job: dict[str, Any], overrides: dict[str, str] | None, extra_known: set[str] | None = None) -> dict[str, str]:
    """The job's parameter defaults with `overrides` applied. Raises ValueError for a name the job does not define."""
    defaults = {p["name"]: p["default"] for p in job["parameters"]}
    for name in overrides or {}:
        if name not in defaults and name not in (extra_known or set()):
            raise ValueError(f"The job has no parameter named '{name}'")
    return {**defaults, **(overrides or {})}


def _decide(task: dict[str, Any], statuses: dict[str, str], outputs: dict[str, dict[str, Any]]) -> tuple[str, str | None]:
    """What to do with a task whose upstream tasks have all finished: ('run'|'skip'|'exclude', reason)."""
    deps = task["depends_on"]
    if not deps:
        return "run", None
    outcomes = task.get("outcomes") or {}
    succ, failed, excluded, unmet = [], [], [], []  # succeeded; did not succeed; excluded themselves (they count as succeeded); a condition that did not pick this branch
    for d in deps:
        s = statuses[d]
        if s == "success":
            want = outcomes.get(d)
            got = (outputs.get(d) or {}).get("condition")
            if want is not None and str(bool(got)).lower() != want:
                unmet.append(d)
            else:
                succ.append(d)
        elif s == "excluded":
            excluded.append(d)
        else:
            failed.append(d)
    if len(excluded) + len(unmet) == len(deps):  # when every upstream was excluded the task is excluded whatever its Run if says (docs.databricks.com/gcp/en/jobs/run-if)
        return "exclude", f"Condition of '{unmet[0]}' was not met" if unmet else f"Upstream task '{excluded[0]}' was excluded"
    rule = task.get("run_if") or "all_success"
    done = succ + excluded  # an excluded upstream task counts as succeeded when Run if is evaluated
    unmet_reason = f"Upstream task '{failed[0]}' did not succeed" if failed else (f"Condition of '{unmet[0]}' was not met" if unmet else "")
    if rule == "all_success":
        ok = not failed and not unmet
    elif rule == "at_least_one_success":
        ok = bool(done)
    elif rule == "none_failed":
        ok = not failed and bool(done)
    elif rule == "all_done":
        return "run", None
    elif rule == "at_least_one_failed":
        ok = bool(failed)
        unmet_reason = "No upstream task failed"
    else:
        ok = len(failed) == len(deps)
        unmet_reason = "Not every upstream task failed"
    if ok:
        return "run", None
    if failed and rule in ("all_success", "at_least_one_success", "none_failed"):
        return "skip", unmet_reason
    return "exclude", unmet_reason


def _watch(ctl: RunCtl, ctx: job_tasks.TaskCtx, seconds: int, done: threading.Event, fired: list[bool], parent_stop: threading.Event | None = None) -> None:
    """Stops the task when the run is cancelled, its timeout passes or, for an iteration of a For each task, the For each task itself is stopped."""
    deadline = time.monotonic() + seconds if seconds else None
    while not done.wait(0.2):
        timed_out = deadline is not None and time.monotonic() > deadline
        if ctl.cancel or timed_out or (parent_stop is not None and parent_stop.is_set()):
            if timed_out and not ctl.cancel:
                fired.append(True)
            ctx.stop.set()
            for stop in list(ctx.on_stop):
                try:
                    stop()
                except Exception:  # noqa: BLE001 - a failing stopper must not leave the task unwatched
                    log.exception("could not stop task %s", ctx.key)
            return


def _values_lookup(run_id: int, run: dict[str, Any]) -> Callable[[str], dict[str, str] | None]:
    """`{{tasks.<key>.values.<name>}}`: the values a finished task set. The key of the task a For each task loops over reads the values of all its iterations as one JSON array."""
    plain = {t["task_key"]: (t.get("output") or {}).get("values") for t in run.get("tasks", [])}
    looped = {t["config"]["task"]["task_key"]: t for t in run.get("tasks", []) if t["type"] == "for_each"}

    def values_of(key: str) -> dict[str, str] | None:
        owner = looped.get(key)
        if owner is None:
            return plain.get(key)
        return None if owner["status"] in ("pending", "running") else job_tasks.aggregate_values(run_id, owner["task_key"], key)
    return values_of


def _execute_task(run_id: int, job: dict[str, Any], task: dict[str, Any], ctl: RunCtl, principal: dict[str, Any], parent_stop: threading.Event | None = None) -> str:
    key = task["task_key"]
    policy = retry.task_policy(task["retries"], task.get("retry"))
    attempts = policy.max_attempts
    history: list[dict[str, Any]] = []  # one record per attempt, in the run detail
    waited_ms = 0  # backoff slept before the attempt about to start
    store.update_task(run_id, key, start_time=store.now_ms(), end_time=None)
    crash: BaseException | None = None  # the exception that ended the last attempt, when it was an internal error and not the task's own failure
    for attempt in range(1, attempts + 1):
        crash = None
        store.update_task(run_id, key, status="running", attempt=attempt, error=None, dbt_run_id=None, output=None)
        history.append(retry.attempt_record(attempt, store.now_ms(), waited_ms))
        store.set_task_attempts(run_id, key, history)
        run = store.get_run(run_id) or {}
        redactor = secrets_manager.Redactor()  # collects the secret values this attempt resolves; its log, output and error are masked with it
        tl = job_tasks.TaskLog(run_id, key, redactor)
        if attempts > 1:
            tl.line(f"--- attempt {attempt} of {attempts} ---")
        done, fired = threading.Event(), []
        ctx = job_tasks.TaskCtx(run_id=run_id, job=job, run=run, task=task, tl=tl, ctl=ctl, stop=threading.Event(), principal=principal, redactor=redactor)
        watcher = threading.Thread(target=_watch, args=(ctl, ctx, int(task.get("timeout_seconds") or 0), done, fired, parent_stop), daemon=True)
        watcher.start()
        try:
            values_of = _values_lookup(run_id, run)
            states = {t["task_key"]: t["status"] for t in run.get("tasks", []) if t["status"] not in ("pending", "running")}
            # A For each task resolves its inputs here; the task it loops over is resolved by each iteration, which also gets its input put in last.
            nested = task["config"]["task"] if task["type"] == "for_each" else None
            template = {k: v for k, v in task["config"].items() if k != "task"} if nested else task["config"]
            ctx.plain = job_tasks.resolve_config(template, run, values_of, task.get("ref_name") or key, states.get)
            # {{secrets/...}} is resolved last, here, at run time. A dbt task that runs on this server resolves the secrets of its `vars` inside the dbt
            # runner instead, so its run record keeps the reference text and never the value.
            local_dbt = task["type"] == "dbt" and not ctx.plain.get("run_on")
            resolved = ctx.plain if local_dbt else secrets_manager.resolve(ctx.plain, principal, ctx.context, redactor)
            if nested:
                ctx.plain, resolved = {**ctx.plain, "task": nested}, {**resolved, "task": nested}
            if task.get("has_input"):  # an iteration of a For each task: {{input}} and {{input.<key>}} last, so the data is never read as a reference
                ctx.plain, resolved = job_tasks.substitute_input(ctx.plain, task["input"]), job_tasks.substitute_input(resolved, task["input"])
            ctx.task = {**task, "config": resolved}
            if task["type"] in ("python", "notebook"):  # these hand the run's parameters to a kernel or worker
                ctx.run = {**run, "parameters": secrets_manager.resolve(run.get("parameters") or {}, principal, ctx.context, redactor)}
            ok, err = job_tasks.run_task(ctx)
        except (job_tasks.Unresolved, secrets_manager.ResolutionError) as e:
            tl.line(f"Error: {e}")
            ok, err = False, str(e)
        except Exception as e:  # noqa: BLE001 - a task crash must fail the task, never the scheduler thread
            crash = e
            diagnostics.capture("background", e, source="job.task", group=f"job:{job['id']}",
                                context={"job_id": job["id"], "run_id": run_id, "task": key, "task_type": task["type"], "attempt": attempt})
            log.exception("task %s of run %s crashed", key, run_id)
            tl.line(f"Internal error: {e}")
            ok, err = False, f"Internal error: {e}"
        finally:
            done.set()
            watcher.join(timeout=2)
        if fired and not ok:
            err = f"Task timed out after {task['timeout_seconds']} seconds"
            tl.line(err)
        err = redactor.mask(err) if err else err
        tl.flush()
        output = json.loads(json.dumps(redactor.mask_obj(ctx.output), default=str)) if ctx.output else None
        if ok:
            history[-1] = retry.finish_attempt(history[-1], "success")
            store.set_task_attempts(run_id, key, history)
            store.update_task(run_id, key, status="success", end_time=store.now_ms(), output=output)
            return "success"
        if ctl.cancel:
            history[-1] = retry.finish_attempt(history[-1], "cancelled", "Canceled", retry.Decision(False, 0, "Canceled"))
            store.set_task_attempts(run_id, key, history)
            store.update_task(run_id, key, status="cancelled", end_time=store.now_ms(), error="Canceled", output=output)
            return "cancelled"
        decision = retry.decide(policy, attempt, err or "", timed_out=bool(fired))
        history[-1] = retry.finish_attempt(history[-1], "failed", err, decision)
        store.set_task_attempts(run_id, key, history)
        store.update_task(run_id, key, error=err, output=output)
        if attempts > 1:
            then = (f"Retrying in {retry.fmt_seconds(decision.delay)} (attempt {attempt + 1} of {attempts})" if decision.retry else f"{decision.note}.")
            store.append_task_log(run_id, key, f"Attempt {attempt} failed: {err}\n{then}\n")
        if not decision.retry:
            break
        began = time.monotonic()
        if not retry.wait(ctl.event, decision.delay):  # Cancel run ends the backoff at once
            history[-1] = {**history[-1], "retry_at": None, "retry_note": "Canceled"}
            store.set_task_attempts(run_id, key, history)
            store.update_task(run_id, key, status="cancelled", end_time=store.now_ms(), error="Canceled")
            return "cancelled"
        waited_ms = round((time.monotonic() - began) * 1000)
    if crash is None:  # a crash was recorded with its stack when it happened; a task's own failure is recorded without its error text, which can carry SQL or notebook output
        diagnostics.capture("background", f"Task failed ({task['type']}){' after a timeout' if fired else ''}", source="job.task", group=f"job:{job['id']}",
                            context={"job_id": job["id"], "run_id": run_id, "task": key, "task_type": task["type"], "attempts": attempts})
    store.update_task(run_id, key, status="failed", end_time=store.now_ms())
    return "failed"


def _watch_run(ctl: RunCtl, run_id: int, seconds: int, over: threading.Event) -> None:
    """Stops a run that is still going when the job's time limit passes: the run is failed as timed out (not cancelled), as Databricks does for `timeout_seconds`."""
    if not over.wait(seconds):
        ctl.timed_out = True
        request_cancel(run_id)


def _execute_run(run_id: int) -> None:
    ctl = CTL[run_id]
    over = threading.Event()  # set when the run ends, so its time limit watcher stops
    try:
        run = store.get_run(run_id)
        assert run is not None
        job = store.get_job(run["job_id"]) or {"id": run["job_id"], "name": run["job_name"], "notifications": {}}
        store.update_run(run_id, status="running", start_time=run["start_time"] or store.now_ms())
        job_notify.notify(run["job_id"], run_id, "start")
        limit = int(job.get("timeout_seconds") or 0)
        if limit:
            threading.Thread(target=_watch_run, args=(ctl, run_id, limit, over), daemon=True, name=f"job-run-{run_id}-limit").start()
        principal = governance.current_principal()  # the identity this run acts as: secrets and kernels take it explicitly, SQL and dbt read it from the context
        reason = _code_refusal(principal, _stored_types(run["tasks"]))  # the person it acts as must still hold what the job needs, whoever saved it
        if reason:
            return _refuse_run(run_id, f"The run-as user {principal['username']} can no longer run this job. {reason}")
        tasks = {t["task_key"]: t for t in run["tasks"]}
        waiting = [k for k, t in tasks.items() if t["status"] == "pending"]
        running: dict[Future[str], str] = {}
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL_TASKS, thread_name_prefix=f"job-run-{run_id}-task") as pool:
            while waiting or running:
                rows = {t["task_key"]: t for t in store.task_runs(run_id)}
                statuses = {k: r["status"] for k, r in rows.items()}
                outputs = {k: r.get("output") or {} for k, r in rows.items()}
                progressed = False
                for key in list(waiting):
                    task = tasks[key]
                    if any(statuses[d] in ("pending", "running") for d in task["depends_on"]):
                        continue
                    waiting.remove(key)
                    progressed = True
                    if ctl.cancel:
                        store.update_task(run_id, key, status="cancelled", end_time=store.now_ms(), error="Run canceled")
                        continue
                    decision, reason = _decide(task, statuses, outputs)
                    if decision == "skip":
                        store.update_task(run_id, key, status="skipped", error=reason)
                    elif decision == "exclude":
                        store.update_task(run_id, key, status="excluded", output={"note": reason})
                    else:
                        statuses[key] = "running"
                        running[pool.submit(contextvars.copy_context().run, _execute_task, run_id, job, task, ctl, principal)] = key
                    if decision != "run":
                        statuses[key] = "skipped" if decision == "skip" else "excluded"
                if running:
                    finished, _ = wait(list(running), timeout=0.3, return_when=FIRST_COMPLETED)
                    for f in finished:
                        key = running.pop(f)
                        if f.exception() is not None:
                            diagnostics.capture("background", f.exception(), source="job.task", group=f"job:{job['id']}", context={"job_id": job["id"], "run_id": run_id, "task": key})
                            log.error("task %s of run %s crashed: %s", key, run_id, f.exception())
                            store.update_task(run_id, key, status="failed", end_time=store.now_ms(), error=f"Internal error: {f.exception()}")
                elif waiting and not progressed:
                    for key in waiting:  # unreachable for a valid DAG; never leave a run waiting forever
                        store.update_task(run_id, key, status="skipped", error="Upstream tasks never finished")
                    waiting = []
        final = store.task_runs(run_id)
        if ctl.timed_out:
            status, error = "failed", f"Run timed out after {limit} seconds"
            store.update_run(run_id, timed_out=1)
        elif ctl.cancel:
            status, error = "cancelled", "Run canceled"
        elif any(t["status"] == "failed" for t in final):
            bad = next(t for t in final if t["status"] == "failed")
            status, error = "failed", f"Task '{bad['task_key']}' failed: {bad['error']}"
        elif all(t["status"] in ("success", "excluded") for t in final):
            status, error = "success", None
            diagnostics.succeeded("job.run", f"job:{run['job_id']}")
            diagnostics.succeeded("job.task", f"job:{run['job_id']}")
        else:
            status, error = "failed", "Run did not complete"
            diagnostics.capture("background", error, source="job.run", group=f"job:{run['job_id']}", context={"job_id": run["job_id"], "run_id": run_id})
        store.update_run(run_id, status=status, end_time=store.now_ms(), error=error)
    except Exception as e:  # noqa: BLE001
        diagnostics.capture("background", e, source="job.run", group=f"job:{run['job_id']}", context={"job_id": run["job_id"], "run_id": run_id})
        log.exception("run %s crashed", run_id)
        status = "failed"
        store.update_run(run_id, status="failed", end_time=store.now_ms(), error=f"Internal error: {e}")
    finally:
        over.set()
        CTL.pop(run_id, None)
    event = job_notify.event_for(status, (store.get_job(run["job_id"]) or {}).get("notifications") or {})
    if event:
        job_notify.notify(run["job_id"], run_id, event)
    _emit_run_event(run_id, run["job_id"], status)


def _emit_run_event(run_id: int, job_id: int, status: str) -> None:
    """Tell the notification center that a run finished: users see it through their own channels."""
    if status not in ("failed", "success"):
        return
    job, run = store.get_job(job_id), store.get_run(run_id)
    if job is None or run is None:
        return
    ok = status == "success"
    detail = f"Run #{run_id} {'succeeded' if ok else 'failed'}" + (f": {run['error']}" if run.get("error") and not ok else "")
    notify.emit("job.succeeded" if ok else "job.failed",
                {"title": f"Job {job['name']} {'succeeded' if ok else 'failed'}", "body": detail, "url": f"/jobs/{job_id}/runs/{run_id}",
                 "owner": job["owner"], "job_id": job_id, "run_id": run_id})


def request_cancel(run_id: int) -> bool:
    """Cancel an active run: its tasks stop, running dbt commands are terminated and nested runs are cancelled too."""
    ctl = CTL.get(run_id)
    if ctl is None:
        return False
    ctl.cancel = True
    for dbt_run_id in list(ctl.dbt_run_ids.values()):
        dbt_router.cancel_dbt_run(dbt_run_id)
    for child in list(ctl.child_runs.values()):
        request_cancel(child)
    return True


def _run_as_owner(run_id: int) -> None:
    """Who a run acts as. A job with a Run as identity (a user or a service principal) always runs as that account, whoever pressed Run now or whichever schedule fired
    (docs.databricks.com/gcp/en/jobs/privileges), so table grants, data policies, object access lists and the audit trail see it. Without one the principal is whoever started the
    run (the request's context is copied into this thread), else the job's owner: scheduled, file-arrival and Git-triggered runs have no request, and must neither run as an
    unrestricted admin nor lose data policies. When that account no longer exists or is deactivated the run fails with that message (`_refuse_run`) instead of running as anyone else."""
    run = store.get_run(run_id)
    job = store.get_job(run["job_id"]) if run else None
    try:
        if job and job.get("run_as"):
            if run["run_as"] != job["run_as"]:  # a repair acts as the identity the job names now
                store.update_run(run_id, run_as=job["run_as"])
            with governance.as_run_as(job["run_as"]):
                _execute_run(run_id)
        else:
            with governance.as_owner(job["owner"] if job else None):
                _execute_run(run_id)
    except governance.IdentityGone as e:
        _refuse_run(run_id, str(e))


def _refuse_run(run_id: int, reason: str) -> None:
    """Ends a run that cannot start: its tasks are skipped with the reason, the run is failed, and the usual failure notifications go out."""
    run = store.get_run(run_id)
    if run is None:
        return
    now = store.now_ms()
    for t in store.task_runs(run_id):
        if t["status"] == "pending":
            store.update_task(run_id, t["task_key"], status="skipped", error=reason)
    store.update_run(run_id, status="failed", start_time=run["start_time"] or now, end_time=now, error=reason)
    CTL.pop(run_id, None)
    diagnostics.capture("background", reason, source="job.run", group=f"job:{run['job_id']}", context={"job_id": run["job_id"], "run_id": run_id})
    event = job_notify.event_for("failed", (store.get_job(run["job_id"]) or {}).get("notifications") or {})
    if event:
        job_notify.notify(run["job_id"], run_id, event)
    _emit_run_event(run_id, run["job_id"], "failed")


def _spawn(run_id: int) -> None:
    CTL[run_id] = RunCtl()
    threading.Thread(target=governance.thread_target(_run_as_owner), args=(run_id,), daemon=True, name=f"job-run-{run_id}").start()


_launch_guard = threading.Lock()


class RunLimitReached(Exception):
    """A run that was asked not to be skipped found the job at its maximum number of concurrent runs."""


def launch_run(job: dict[str, Any], trigger: str, overrides: dict[str, str] | None = None, git: dict[str, Any] | None = None, started_by: str | None = None,
               refuse_when_busy: bool = False, idempotency_token: str | None = None) -> int:
    """Create a run and start it. `started_by` names the person who started it; runs nobody started (schedules, triggers) have none. The run acts as the job's Run as identity
    when it has one, else as whoever started it, else as the job's owner.
    Raises ValueError when `overrides` names a parameter the job does not define, and RunLimitReached when `refuse_when_busy` is set and the job
    already has `max_concurrent` active runs (instead of recording a skipped run).
    `git` carries the push that triggered it ({"push": {repo_id, branch, sha, ...}}); tasks on that branch run that commit."""
    params = effective_parameters(job, overrides)
    with _launch_guard:  # insert and count together, or two simultaneous launches both see each other and both skip
        if idempotency_token and (earlier := store.run_by_token(job["id"], idempotency_token)) is not None:
            return earlier
        if refuse_when_busy and store.count_active_runs(job["id"]) >= job["max_concurrent"]:
            raise RunLimitReached
        run_id = store.create_run(job, trigger, job.get("run_as") or started_by or job["owner"], params, git, idempotency_token, started_by)
        skipped = store.count_active_runs(job["id"]) > job["max_concurrent"]  # the new pending run counts itself
        if skipped:
            now = store.now_ms()
            store.update_run(run_id, status="skipped", start_time=now, end_time=now,
                             error=f"Skipped: {job['max_concurrent']} concurrent run(s) already active")
            for t in store.task_runs(run_id):
                store.update_task(run_id, t["task_key"], status="skipped")
    if skipped:
        if job_notify.event_for("skipped", job["notifications"]):
            job_notify.notify(job["id"], run_id, "failure")
        return run_id
    _spawn(run_id)
    return run_id


# ---------------------------------------------------------------- scheduler

_scheduler_started = False
_scheduler_guard = threading.Lock()
_FILE_WATCH: dict[int, dict[str, Any]] = {}  # in-memory polling state per file arrival job


SCHEDULE_GRACE_MS = 900_000  # a scheduled run that is late because the server was restarting still fires within 15 minutes (Databricks runs delayed schedules once the service is back)


def _tick_schedules(t: int) -> None:
    for job in store.due_jobs(t):
        sched = job["schedule"]
        due_at = job["next_run_at"]
        try:
            store.set_next_run(job["id"], next_fire(sched, t) if sched and not sched["paused"] else None)
        except (ValueError, KeyError):
            store.set_next_run(job["id"], None)
            continue
        if t - due_at > SCHEDULE_GRACE_MS or not job["tasks"]:
            continue  # the server was down for longer than the grace period when this was due (or there is nothing to run); do not fire a stale run
        launch_run(job, "scheduled")


def _tick_continuous(t: int) -> None:
    """A continuous job always has one active run: a new one starts when the previous ends (backing off after failures)."""
    for job in store.jobs_with_trigger("continuous"):
        if job["continuous"]["paused"] or not job["tasks"] or store.count_active_runs(job["id"]) > 0:
            continue
        last = store.latest_run(job["id"])
        if last and last["end_time"]:
            streak = store.streak_of_failures(job["id"])
            wait_ms = 2_000 if streak == 0 else min(300_000, 10_000 * 2 ** (streak - 1))
            if t - last["end_time"] < wait_ms:
                continue
        launch_run(job, "continuous")


def _tick_file_arrival(t: int) -> None:
    for job in store.jobs_with_trigger("file_arrival"):
        cfg = job["file_arrival"]
        mem = _FILE_WATCH.setdefault(job["id"], {"checked": 0, "changed_at": None, "signature": None})
        if cfg["paused"] or not job["tasks"] or t - mem["checked"] < FILE_POLL_MS:
            continue
        mem["checked"] = t
        state = job["trigger_state"] or {}
        try:
            files = _scan_files(cfg["path"])
        except (OSError, ValueError) as e:
            if state.get("last_error") != str(e):
                store.set_trigger_state(job["id"], {**state, "last_error": str(e), "last_check": t})
            continue
        seen = state.get("seen")
        if seen is None:  # first look at this location: existing files do not count as arrivals
            store.set_trigger_state(job["id"], {**state, "seen": files, "last_check": t, "last_error": None})
            continue
        new = sorted(p for p, m in files.items() if seen.get(p) != m)
        if not new:
            mem["changed_at"] = None
            if files != seen or state.get("last_error"):
                store.set_trigger_state(job["id"], {**state, "seen": files, "last_check": t, "last_error": None})
            continue
        signature = hash(tuple((p, files[p]) for p in new))
        if mem["signature"] != signature:  # still changing: restart the quiet period
            mem["signature"], mem["changed_at"] = signature, t
        if t - mem["changed_at"] < cfg["wait_seconds"] * 1000:
            continue
        last_fired = state.get("last_fired")
        if last_fired and t - last_fired < cfg["min_interval_seconds"] * 1000:
            continue
        if store.count_active_runs(job["id"]) >= job["max_concurrent"]:
            continue
        launch_run(job, "file_arrival")
        store.set_trigger_state(job["id"], {"seen": files, "last_check": t, "last_error": None, "last_fired": t, "last_files": new[:20]})
        mem["signature"] = mem["changed_at"] = None


_PURGE_EVERY_MS = 3_600_000
_purged_at = 0


def _forget_submits() -> None:
    """The one-time jobs behind submitted runs go with their last run, and so does their access list."""
    for job_id in store.drop_orphan_submits():
        ml_store.delete_acl("job", str(job_id))


def _purge_old_runs(t: int) -> None:
    """Finished runs are kept for `store.RUN_RETENTION_DAYS` days, as in Databricks, so the run history cannot grow without end."""
    global _purged_at
    if t - _purged_at < _PURGE_EVERY_MS:
        return
    _purged_at = t
    removed = store.purge_old_runs(t - store.RUN_RETENTION_DAYS * 86_400_000)
    _forget_submits()
    if removed:
        log.info("removed %d job runs older than %d days", removed, store.RUN_RETENTION_DAYS)
    store.purge_old_versions(t - store.HISTORY_RETENTION_DAYS * 86_400_000)


def _tick() -> None:
    t = store.now_ms()
    _tick_schedules(t)
    _tick_continuous(t)
    _tick_file_arrival(t)
    _purge_old_runs(t)


def _scheduler_loop() -> None:
    while True:
        try:
            _tick()
        except Exception as e:  # noqa: BLE001
            diagnostics.capture("background", e, source="scheduler:job-scheduler")
            log.exception("scheduler tick failed")
        time.sleep(1)


def _resync_schedules() -> None:
    t = store.now_ms()
    for job in store.list_jobs():
        sched = job["schedule"]
        if sched and not sched["paused"] and job["next_run_at"] is None:
            store.set_next_run(job["id"], next_fire(sched, t))


def start_scheduler() -> None:
    if not workers.is_primary():
        return
    global _scheduler_started
    with _scheduler_guard:
        if _scheduler_started:
            return
        _scheduler_started = True
    _resync_schedules()
    threading.Thread(target=_scheduler_loop, daemon=True, name="job-scheduler").start()


start_scheduler()


# ---------------------------------------------------------------- routes

def _identity_info(username: str | None, memo: dict[str, tuple[str | None, str | None]] | None = None) -> tuple[str | None, str | None]:
    """(kind, display name) of the account a job or run acts as: `user` or `service_principal`; kind None when it no longer exists or is deactivated."""
    if not username:
        return None, None
    if memo is not None and username in memo:
        return memo[username]
    found = settings_store.principal_by_username(username)
    info = (found["kind"], found["display_name"] or username) if found else (None, username)
    if memo is not None:
        memo[username] = info
    return info


def _present(job: dict[str, Any], with_recent: bool = True, memo: dict[str, tuple[str | None, str | None]] | None = None) -> dict[str, Any]:
    job.setdefault("can_manage", True)  # list_jobs and get_job set it first; every other caller has already checked CAN_MANAGE on the job
    job.setdefault("can_run", True)
    job.setdefault("favorite", False)
    if with_recent:
        job["recent_runs"] = store.recent_runs(job["id"], 5)
    if job.get("trigger_state"):
        job["trigger_state"] = {k: v for k, v in job["trigger_state"].items() if k != "seen"}
    job["run_as_kind"], job["run_as_display"] = _identity_info(job.get("run_as"), memo)
    return job


def _must_get(job_id: int) -> dict[str, Any]:
    job = store.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return job


def _may_inspect(p: dict[str, Any], job_id: int) -> bool:
    """Task settings and parameter values can hold credentials: only CAN_MANAGE holders read them. An unshared job gives CAN_MANAGE to its owner and to
    administrators only; the resolver decides."""
    return rbac.can_object(p["id"], "job", str(job_id), "CAN_MANAGE")


def _may_operate(p: dict[str, Any], job_id: int) -> bool:
    """CAN_MANAGE_RUN: run it, run it with other parameters, cancel and repair runs, read their logs and output (docs.databricks.com/gcp/en/security/auth/access-control, "Job ACLs")."""
    return rbac.can_object(p["id"], "job", str(job_id), "CAN_MANAGE_RUN")


def need(p: dict[str, Any], job_id: int, level: str) -> None:
    """`level` on the job, or an error: 404 for a person who cannot see the job at all (they learn nothing about whether it exists), 403 naming the missing level for one who can."""
    require_visible(p, "job", str(job_id), level, "job not found")


def _refuse(p: dict[str, Any], job_id: int, message: str) -> None:
    """The refusal for a level the person lacks: a job they cannot see is a 404 like one that does not exist, else a 403 with `message`."""
    need(p, job_id, "CAN_VIEW")
    raise HTTPException(status_code=403, detail=message)


def _may_see_run(p: dict[str, Any], run: dict[str, Any], memo: dict[int, bool] | None = None) -> bool:
    """Whether `p` may know this run exists: CAN_VIEW on its job. A run whose job is gone is for administrators and the person who started it. `memo` keeps the answer per job
    across a list."""
    jid = run["job_id"]
    if memo is not None and jid in memo:
        return memo[jid]
    if store.get_job(jid) is None:
        return rbac.has_permission(p["id"], "admin.manage") or p["username"] == run.get("started_by")
    seen = rbac.can_object(p["id"], "job", str(jid), "CAN_VIEW")
    if memo is not None:
        memo[jid] = seen
    return seen


def _visible_run(p: dict[str, Any], run_id: int) -> dict[str, Any]:
    """The run, or the 404 of a run that does not exist when the person may not see it."""
    run = store.get_run(run_id)
    if run is None or not _may_see_run(p, run):
        raise HTTPException(status_code=404, detail="run not found")
    return run


def _require_inspect(p: dict[str, Any], job_id: int, what: str) -> None:
    if not _may_inspect(p, job_id):
        _refuse(p, job_id, f"Only the job's owner, an admin or someone with CAN_MANAGE on it can open this {what}")


def _require_operate(p: dict[str, Any], job_id: int, action: str, run: dict[str, Any] | None = None) -> None:
    """CAN_MANAGE_RUN lets a person cancel and repair runs and read logs and output; the person who started a run may also cancel it."""
    if not _may_operate(p, job_id) and not (run is not None and p["username"] in (run.get("started_by"), run["run_as"])):
        _refuse(p, job_id, f"Only the job's owner, an admin or someone with CAN_MANAGE_RUN on it can {action}")


def _require_manage(p: dict[str, Any], job_id: int, action: str) -> None:
    """CAN_MANAGE on the job lets a person delete it and its runs and test its notifications."""
    if not _may_inspect(p, job_id):
        _refuse(p, job_id, f"Only the job's owner, an admin or someone with CAN_MANAGE on it can {action}")


def _for(p: dict[str, Any], job: dict[str, Any], favorites: set[int] | None = None, recent: dict[int, list[dict[str, Any]]] | None = None,
         memo: dict[str, tuple[str | None, str | None]] | None = None) -> dict[str, Any]:
    """The job as `p` may see it: tasks and parameter defaults are left out unless they can manage it; the star is theirs alone. A list passes `recent` (every job's newest
    runs, one query) and `memo` (who each Run as name is), so a page of jobs is not one query per job."""
    job["can_manage"] = _may_inspect(p, job["id"])
    job["can_run"] = job["can_manage"] or _may_operate(p, job["id"])
    job["favorite"] = job["id"] in (favorites if favorites is not None else store.favorites_of(p["username"]))
    if not job["can_manage"]:
        job["tasks"] = _without_config(job["tasks"])
        job["parameters"] = [{**prm, "default": ""} for prm in job["parameters"]]
    if recent is not None:
        job["recent_runs"] = recent.get(job["id"], [])
    return _present(job, with_recent=recent is None, memo=memo)


def _without_config(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**t, "config": {}} for t in tasks]


def _for_run(p: dict[str, Any], run: dict[str, Any], memo: dict[str, tuple[str | None, str | None]] | None = None) -> dict[str, Any]:
    """A run as `p` may see it. `redacted` is true when they can view the job but not manage it: task configuration and parameter values (defaults can be
    credentials) are blanked, and task output (it can hold query results) unless they hold CAN_MANAGE_RUN; status, timings and errors stay.
    `can_run` says whether they may open the logs, cancel and repair. `run_as_kind` says whether the identity the run acted as is a person or a service principal."""
    kind = _identity_info(run["run_as"], memo)[0]
    if _may_inspect(p, run["job_id"]):
        return {**run, "redacted": False, "can_run": True, "run_as_kind": kind}
    operate = _may_operate(p, run["job_id"])
    tasks = [{**t, "output": t.get("output") if operate else None} for t in _without_config(run["tasks"])]
    return {**run, "redacted": True, "can_run": operate, "tasks": tasks, "parameters": dict.fromkeys(run["parameters"], ""), "run_as_kind": kind}


def _resolve_run_as(p: dict[str, Any], username: str) -> dict[str, Any]:
    """The account a job may be set to run as by `p`, or an HTTP error. Databricks: Run as is yourself or a service principal you hold the Service Principal User role on;
    workspace administrators may name any user or service principal (docs.databricks.com/gcp/en/jobs/privileges, .../security/auth/access-control/service-principal-acl).
    Here that role is CAN_USE on the object kind `service-principal`, and the resolver gives administrators every level."""
    name = username.strip()
    target = settings_store.principal_by_username(name)
    if target is None:
        raise _bad(f"'{name}' is not an active user or service principal in this workspace")
    if target["id"] == p["id"]:
        return target
    if target["kind"] == "service_principal":
        if not rbac.can_object(p["id"], "service-principal", target["id"], "CAN_USE"):
            raise HTTPException(status_code=403, detail=f"You cannot set Run as to the service principal {name}. It needs the Service Principal User role (CAN_USE on it), which a workspace administrator or its manager grants.")
    elif not rbac.has_permission(p["id"], "admin.manage"):
        raise HTTPException(status_code=403, detail="Only a workspace administrator can set Run as to another person. Choose yourself or a service principal you may use.")
    return target


def _acting(p: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    """Who a run of `job` that `p` starts acts as: the job's Run as account, else `p`. 409 when that account is gone."""
    name = job.get("run_as")
    if not name:
        return p
    target = settings_store.principal_by_username(name)
    if target is None:
        raise HTTPException(status_code=409, detail=f"The account {name} that this job runs as no longer exists or is deactivated. Choose another Run as identity for the job.")
    return target


def _require_runnable(p: dict[str, Any], job: dict[str, Any], types: set[str]) -> None:
    """The run needs its identity to hold what the tasks of these types need: 403 when that is the person asking, 409 naming the Run as account when it is someone else."""
    who = _acting(p, job)
    reason = _code_refusal(who, types)
    if reason:
        raise HTTPException(status_code=403 if who["id"] == p["id"] else 409, detail=reason if who["id"] == p["id"] else f"The job runs as {who['username']}, who cannot run it. {reason}")


def _run_as_options(p: dict[str, Any]) -> list[dict[str, Any]]:
    """The identities `p` may pick as a job's Run as: themselves, the service principals they hold CAN_USE on and, for an administrator, every active person (the first 100)."""
    out = [{"username": p["username"], "display_name": p.get("display_name") or p["username"], "kind": "user", "self": True}]
    admin = rbac.has_permission(p["id"], "admin.manage")
    for kind in ("service_principal", "user"):
        if kind == "user" and not admin:
            continue
        shown = 0
        for x in settings_store.list_principals(kind):
            if not x["active"] or x["id"] == p["id"] or shown >= 100:
                continue
            if kind == "service_principal" and not rbac.can_object(p["id"], "service-principal", x["id"], "CAN_USE"):
                continue
            shown += 1
            out.append({"username": x["username"], "display_name": x["display_name"] or x["username"], "kind": kind, "self": False})
    return out


def _remote_hosts() -> list[dict[str, Any]]:
    """Hosts a task can run on: custom connections that have a worker, with what each can do."""
    return [{"id": c["id"], "name": c["name"], "capabilities": hosts.capabilities(c["id"])}
            for c in cloud_store.list_connections("custom") if cloud_store.get_worker(c["id"])]


def _serverless_pools() -> list[dict[str, Any]]:
    """Serverless pools a task can run on."""
    return [{"id": p["id"], "name": p["name"], "kind": p["kind"]} for p in serverless_store.list_pools()]


@router.get("/meta")
def meta(p: dict[str, Any] = Depends(current_principal)):
    all_jobs = store.list_jobs()
    shown = rbac.visible(p["id"], "job", [str(j["id"]) for j in all_jobs], "CAN_VIEW")
    jobs = [j for j in all_jobs if str(j["id"]) in shown]  # names, tags and owners of jobs the person cannot see stay out of the filter lists
    tags = sorted({f"{k}:{v}" if v else k for j in jobs for k, v in j["tags"].items()})
    return {
        "user": p["username"], "engines": engine_names(), "tags": tags,
        "timezones": sorted(z for z in available_timezones() if "/" in z or z == "UTC"),
        "dbt_commands": list(dbt_router.Command.__args__), "run_as": sorted({p["username"], *(j["run_as"] or j["owner"] for j in jobs)}), "hosts": _remote_hosts(), "serverless_pools": _serverless_pools(),
        "run_as_options": _run_as_options(p),
    }


class PreviewIn(BaseModel):
    cron: str
    timezone: str = "UTC"
    count: int = Field(default=5, ge=1, le=20)


@router.post("/schedule/preview")
def schedule_preview(body: PreviewIn):
    try:
        tz = ZoneInfo(body.timezone)
        cron = parse_cron(body.cron)
    except ValueError as e:
        raise _bad(str(e)) from e
    except Exception as e:  # noqa: BLE001 - ZoneInfoNotFoundError and malformed keys
        raise _bad(f"unknown timezone '{body.timezone}'") from e
    out: list[int] = []
    t = store.now_ms()
    for _ in range(body.count):
        n = cron.next_after(t, tz)
        if n is None:
            break
        out.append(n)
        t = n
    if not out:
        raise _bad("cron expression never fires")
    return {"next": out}


class FileCheckIn(BaseModel):
    path: str = Field(min_length=1, max_length=1000)


@router.post("/file-arrival/check")
def file_arrival_check(body: FileCheckIn):
    """Test trigger: can the server watch this directory, and how many files does it hold right now?"""
    path = str(Path(body.path).expanduser())
    if not os.path.isabs(path):
        return {"ok": False, "files": 0, "error": "Enter an absolute directory path on this server"}
    try:
        _require_watchable(path)
        return {"ok": True, "files": len(_scan_files(path)), "error": None}
    except HTTPException as e:
        return {"ok": False, "files": 0, "error": str(e.detail)}
    except (OSError, ValueError) as e:
        return {"ok": False, "files": 0, "error": str(e)}


@router.get("", **paged(None))
def list_jobs(kind: str | None = None, q: str | None = None, favorites: bool = False, owned_by_me: bool = False,
              tag: str | None = None, run_as: str | None = None, sort: Literal["asc", "desc"] = "asc", p: dict[str, Any] = Depends(current_principal)):
    shown = []
    mine = store.favorites_of(p["username"])
    with rbac.bulk_ml():  # creators and access lists of every job from a few queries, not one or more per job
        for j in store.list_jobs():
            if kind and j["kind"] != kind:
                continue
            if q and q.lower() not in j["name"].lower() and q != str(j["id"]):
                continue
            if favorites and j["id"] not in mine:
                continue
            if owned_by_me and j["owner"] != p["username"]:
                continue
            if run_as and run_as != (j["run_as"] or j["owner"]):
                continue
            if tag:
                k, _, v = tag.partition(":")
                if k not in j["tags"] or (v and j["tags"][k] != v):
                    continue
            if not rbac.can_object(p["id"], "job", str(j["id"]), "CAN_VIEW"):
                continue
            shown.append(j)
        recent = store.recent_runs_by_job([j["id"] for j in shown], 5)
        memo: dict[str, tuple[str | None, str | None]] = {}
        out = [_for(p, j, mine, recent, memo) for j in shown]
    out.sort(key=lambda j: (j["name"].lower(), j["id"]), reverse=sort == "desc")
    return out


def _require_code_as(p: dict[str, Any], who: dict[str, Any], types: set[str]) -> None:
    """The identity a job runs as (`who`, the person saving it unless the job names another) must hold what its tasks need to run code, query and so on."""
    reason = _code_refusal(who, types)
    if reason:
        raise HTTPException(status_code=403, detail=reason) if who["id"] == p["id"] else _bad(f"{who['username']} could not run this job. {reason}")


def _require_shell(who: dict[str, Any], tasks: list[dict[str, Any]]) -> None:
    """403 when a notebook task points at a notebook that runs `%sh` (directly or through %run) and the account the job runs as lacks `shell.execute`. The run checks
    again where %sh is expanded, because a notebook can change after the job is saved; this makes the person find out when they save, not when the schedule fires."""
    from app.kernel import magics

    if rbac.has_permission(who["id"], "shell.execute"):
        return
    for t in job_tasks.with_nested(tasks):
        notebook_id = t["config"].get("notebook_id")
        if notebook_id and magics.contains_shell(str(notebook_id)):
            raise HTTPException(status_code=403, detail=f"Task '{t['task_key']}' runs a notebook with a %sh cell. " + magics.SHELL_REFUSAL)


def _require_access_as(p: dict[str, Any], who: dict[str, Any], tasks: list[dict[str, Any]], current: list[dict[str, Any]] | None = None) -> None:
    """The notebooks, queries, dashboards, tables and dbt selections the tasks use must be ones `who` may use: a job never reaches further than the account it runs as."""
    try:
        _require_references(who, tasks, current)
        _require_shell(who, tasks)
        _require_data_access(who, tasks, current)
    except HTTPException as e:
        if who["id"] == p["id"]:
            raise
        raise HTTPException(status_code=e.status_code, detail=f"The job runs as {who['username']}, who is refused: {e.detail}") from None


def save_job(p: dict[str, Any], body: JobIn, *, hidden: bool = False) -> dict[str, Any]:
    """Create a job for `p`: checks what the identity it runs as may do, normalizes, stores, audits. `hidden` makes the one-time job behind a submitted run (never listed
    or scheduled): private to its maker through an access list, so other people cannot see, cancel or read the run (docs.databricks.com/gcp/en/jobs/privileges)."""
    who = _resolve_run_as(p, body.run_as) if body.run_as else p
    _require_code_as(p, who, _body_types(body.tasks))
    data = _normalize(body)
    _require_access_as(p, who, data["tasks"])
    data["run_as"] = who["username"] if body.run_as else None
    job = store.create_job({**data, "owner": p["username"], "hidden": hidden})
    if hidden:
        ml_store.replace_acl("job", str(job["id"]), [{"principal_kind": "user", "principal_id": p["id"], "level": "CAN_MANAGE"}])
    else:
        audit(p, "job.create", "job", str(job["id"]), job["name"], {"tasks": len(job["tasks"]), **({"run_as": job["run_as"]} if job["run_as"] else {})})
    return job


@router.post("")
def create_job(body: JobIn, p: dict[str, Any] = Depends(current_principal)):
    return _present(save_job(p, body))


@router.get("/runs", **paged(None, mode="native", default=100, maximum=500))
def list_runs(request: Request, response: Response, job_id: int | None = None, kind: str | None = None, status: str | None = None, start: int | None = None,
              end: int | None = None, q: str | None = None, run_as: str | None = None, limit: int = 500, p: dict[str, Any] = Depends(current_principal)):
    statuses = [s for s in (status or "").split(",") if s] or None
    memo: dict[str, tuple[str | None, str | None]] = {}
    seen: dict[int, bool] = {}  # per job: may this person see its runs
    pager = pg.from_request(request, default=100, maximum=500)
    if not pager.active:
        runs = store.list_runs(job_id, kind, statuses, start, end, q, run_as, max(1, min(limit, 2000)))  # a negative limit would be SQLite's "no limit"
        return [_for_run(p, run, memo) for run in runs if _may_see_run(p, run, seen)]
    # page_size / page_token: newest start first by (start, id), a keyset so runs that start while someone pages never shift a page; the permission filter runs before the cut
    after = pg.sql_after(["coalesce(start_time, created_at)", "id"], pager)
    out: list[dict[str, Any]] = []
    last: list[int] | None = None
    more = False
    done = False
    chunk = max(pager.size + 1, 50)
    while not done and not more:
        batch = store.list_runs(job_id, kind, statuses, start, end, q, run_as, chunk, 0, after)
        done = len(batch) < chunk
        for run in batch:
            if not _may_see_run(p, run, seen):
                continue
            if len(out) == pager.size:
                more = True
                break
            out.append(_for_run(p, run, memo))
            last = [run.get("start_time") or run["created_at"], run["id"]]
        if batch:
            tail = batch[-1]
            after = (after[0] or "(coalesce(start_time, created_at), id) < (?, ?)", [tail.get("start_time") or tail["created_at"], tail["id"]])
    if more and last:
        response.headers[pg.NEXT_HEADER] = pager.token({"k": last})
    return out


@router.get("/runs/{run_id}")
def get_run(run_id: int, p: dict[str, Any] = Depends(current_principal)):
    return _for_run(p, _visible_run(p, run_id))


@router.get("/runs/{run_id}/tasks/{task_key}/log")
def task_log(run_id: int, task_key: str, offset: int = 0, p: dict[str, Any] = Depends(current_principal)):
    run = _visible_run(p, run_id)
    _require_operate(p, run["job_id"], "run log")
    out = store.task_log(run_id, task_key, offset)
    if out is None:
        raise HTTPException(status_code=404, detail="task run not found")
    return out


@router.get("/runs/{run_id}/tasks/{task_key}/iterations", **paged("items", mode="native", default=50, maximum=199))
def task_iterations(request: Request, run_id: int, task_key: str, status: str | None = None, offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=200),
                    p: dict[str, Any] = Depends(current_principal)):
    """The iterations of a For each task of a run, in input order: each one's input, status, timings, attempt, error and task values; filter by one `status` (for example
    failed). Needs the same level as the task log (CAN_MANAGE_RUN): an input and a value can be data. Open an iteration's log through the task log route with its `task_key`."""
    run = _visible_run(p, run_id)
    _require_operate(p, run["job_id"], "iterations")
    parent = next((t for t in run["tasks"] if t["task_key"] == task_key and t["type"] == "for_each"), None)
    if parent is None:
        raise HTTPException(status_code=404, detail="for each task not found")
    if status is not None and status not in store.ITERATION_STATUSES:
        raise _bad(f"status must be one of {', '.join(store.ITERATION_STATUSES)}")
    pager = pg.from_request(request, default=50, maximum=199, exclusive=("offset",))
    counts = parent["iterations"]
    if pager.active:  # page_size / page_token: ascending by the unique iteration index, so an iteration that changes status while the filter is on never shifts a page
        rows = store.iterations(run_id, task_key, status, 0, pager.size + 1, with_output=True, after=pg.sql_after(["iteration"], pager, desc=False))
        rows, token = pg.keyset_finish(pager, rows, lambda r: [r["iteration"]])
        offset, limit = 0, pager.size
    else:
        rows, token = store.iterations(run_id, task_key, status, offset, limit, with_output=True), None
    items = [{"index": r["iteration"], "task_key": r["task_key"], "status": r["status"], "attempt": r["attempt"], "start_time": r["start_time"], "end_time": r["end_time"],
              "error": r["error"], "input": r["input"], "values": (r.get("output") or {}).get("values") or {}} for r in rows]
    return {"total": counts["total"] if not status else counts[status], "counts": counts, "offset": offset, "limit": limit, "items": items, **({pg.NEXT_TOKEN: token} if token else {})}


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: int, p: dict[str, Any] = Depends(current_principal)):
    run = _visible_run(p, run_id)
    _require_operate(p, run["job_id"], "cancel this run", run)
    if run["status"] not in store.ACTIVE_RUN or not request_cancel(run_id):
        raise HTTPException(status_code=409, detail="run is not active")
    audit(p, "job.run.cancel", "job", str(run["job_id"]), run["job_name"], {"run_id": run_id})
    return {"ok": True}


_repair_guard = threading.Lock()


def repair_run(p: dict[str, Any], run_id: int, parameters: dict[str, str] | None = None, only: list[str] | None = None) -> dict[str, Any]:
    """Re-run tasks of a finished run, keeping the results of the others: the tasks that did not succeed, or exactly the task keys in `only`. `parameters` replace the run's
    parameters for the tasks that run again. The repair acts as the job's Run as account, else as `p`. Returns the run."""
    with _repair_guard:  # two requests for the same run must not both start executing it
        run = _visible_run(p, run_id)
        _require_operate(p, run["job_id"], "repair this run")
        if run["status"] in store.ACTIVE_RUN or run_id in CTL:
            raise HTTPException(status_code=409, detail="run is still active")
        if run["status"] == "success" and only is None:
            raise HTTPException(status_code=409, detail="every task already succeeded")
        job = store.get_job(run["job_id"])
        if job is None:
            raise HTTPException(status_code=409, detail="the job was deleted")
        again = [t for t in run["tasks"] if (t["task_key"] in only if only is not None else t["status"] != "success")]
        _require_runnable(p, job, _stored_types(again))  # the repair runs as the job's Run as account, else the person who asks for it
        params = None
        if parameters:
            try:
                params = effective_parameters({"parameters": [{"name": k, "default": v} for k, v in run["parameters"].items()]}, parameters)
            except ValueError as e:
                raise _bad(str(e)) from e
        store.reset_for_repair(run_id, params, only)
        _spawn(run_id)
    audit(p, "job.run.repair", "job", str(run["job_id"]), run["job_name"], {"run_id": run_id})
    return store.get_run(run_id)  # type: ignore[return-value]


@router.post("/runs/{run_id}/retry")
def retry_run(run_id: int, body: RunIn | None = None, p: dict[str, Any] = Depends(current_principal)):
    """Repair run: re-run the tasks that did not succeed, keeping the results of those that did.
    Parameters in the body replace the run's parameters for the tasks that run again."""
    return repair_run(p, run_id, body.parameters if body else None)


@router.delete("/runs/{run_id}")
def delete_run(run_id: int, p: dict[str, Any] = Depends(current_principal)):
    run = _visible_run(p, run_id)
    _require_manage(p, run["job_id"], "delete this run")
    if run_id in CTL:
        raise HTTPException(status_code=409, detail="cancel the run before deleting it")
    store.delete_run(run_id)
    _forget_submits()
    audit(p, "job.run.delete", "job", str(run["job_id"]), run["job_name"], {"run_id": run_id})
    return {"ok": True}


@router.get("/{job_id}")
def get_job(job_id: int, p: dict[str, Any] = Depends(current_principal)):
    job = _must_get(job_id)
    need(p, job_id, "CAN_VIEW")
    return _for(p, job)


@router.put("/{job_id}")
def update_job(job_id: int, body: JobIn, p: dict[str, Any] = Depends(current_principal)):
    current = _must_get(job_id)
    _require_inspect(p, job_id, "job")
    changed = body.run_as is not None and body.run_as.strip() != (current.get("run_as") or "")
    who = _resolve_run_as(p, body.run_as) if changed else (settings_store.principal_by_username(current["run_as"]) if current.get("run_as") else None) or p
    _require_code_as(p, who, _body_types(body.tasks))
    data = _normalize(body, job_id, current)
    _require_access_as(p, who, data["tasks"], current["tasks"])
    if data["kind"] != current["kind"]:
        raise _bad("a job cannot change between job and pipeline")
    data["run_as"] = who["username"] if changed else current.get("run_as")
    if store.same_settings(current, data):  # nothing changed: no write, no new updated_at, no next_run_at from now (an overdue fire stays due), no audit row, no history row
        return _present(current)
    updated = store.update_job(job_id, data)
    audit(p, "job.update", "job", str(job_id), data["name"])
    if changed:
        audit(p, "job.run_as.change", "job", str(job_id), data["name"], {"from": current.get("run_as"), "to": data["run_as"]})
    return _present(updated)  # type: ignore[arg-type]


@router.delete("/{job_id}")
def delete_job(job_id: int, p: dict[str, Any] = Depends(current_principal)):
    job = _must_get(job_id)
    _require_manage(p, job_id, "delete this job")
    for run_id in store.run_ids_by_status(store.ACTIVE_RUN):
        run = store.get_run(run_id)
        if run and run["job_id"] == job_id and run_id in CTL:
            raise HTTPException(status_code=409, detail="cancel the active run before deleting this job")
    for other in store.list_jobs():
        if other["id"] != job_id and any(t["type"] == "run_job" and int(t["config"]["job_id"]) == job_id for t in job_tasks.with_nested(other["tasks"])):
            raise HTTPException(status_code=409, detail=f"job '{other['name']}' runs this job as a task; remove that task first")
    store.delete_job(job_id)
    ml_store.delete_acl("job", str(job_id))
    git_store.delete_job_triggers(job_id)
    _FILE_WATCH.pop(job_id, None)
    audit(p, "job.delete", "job", str(job_id), job["name"])
    return {"ok": True}


class FavoriteIn(BaseModel):
    favorite: bool


@router.post("/{job_id}/favorite")
def favorite(job_id: int, body: FavoriteIn, p: dict[str, Any] = Depends(current_principal)):
    _must_get(job_id)
    need(p, job_id, "CAN_VIEW")
    store.set_favorite(p["username"], job_id, body.favorite)
    return {"favorite": body.favorite}


class OwnerIn(BaseModel):
    username: str = Field(min_length=1, max_length=200)


@router.post("/{job_id}/owner")
def change_owner(job_id: int, body: OwnerIn, p: dict[str, Any] = Depends(current_principal)):
    """Hand the job to another person: they become its IS OWNER and the identity its scheduled, file arrival, continuous and Git-triggered runs act as. Only
    workspace administrators may (docs.databricks.com/gcp/en/jobs/privileges: "Only workspace admins can edit the job owner"). The new owner must be active and
    able to run what the job holds. Calling it again with the same person changes nothing."""
    job = _must_get(job_id)
    if not rbac.has_permission(p["id"], "admin.manage"):
        raise HTTPException(status_code=403, detail="Only a workspace administrator can change who owns a job")
    target = settings_store.principal_by_username(body.username.strip())
    if target is None:
        raise _bad(f"'{body.username.strip()}' is not an active user in this workspace")
    reason = _code_refusal(target, _stored_types(job["tasks"]))
    if reason:
        raise _bad(f"{target['username']} could not run this job. {reason}")
    if target["username"] != job["owner"]:
        store.set_owner(job_id, target["username"])
        audit(p, "job.owner.change", "job", str(job_id), job["name"], {"from": job["owner"], "to": target["username"]})
    return _for(p, _must_get(job_id))


class RunAsIn(BaseModel):
    username: str | None = Field(default=None, min_length=1, max_length=320)


@router.post("/{job_id}/run-as")
def change_run_as(job_id: int, body: RunAsIn, p: dict[str, Any] = Depends(current_principal)):
    """Set the account every run of the job executes as, or clear it (`username` null: back to whoever starts the run, and the owner for schedules). Needs CAN_MANAGE on the
    job, and the account must be yourself, a service principal you hold CAN_USE on (Databricks: the Service Principal User role) or, for a workspace administrator, anyone.
    The account must be able to run what the job holds. Calling it again with the same account changes nothing."""
    job = _must_get(job_id)
    _require_inspect(p, job_id, "setting")
    who = _resolve_run_as(p, body.username) if body.username is not None else None
    new = who["username"] if who else None
    if new != job.get("run_as"):
        if who is not None:
            _require_code_as(p, who, _stored_types(job["tasks"]))
            _require_access_as(p, who, job["tasks"])
        store.set_run_as(job_id, new)
        audit(p, "job.run_as.change", "job", str(job_id), job["name"], {"from": job.get("run_as"), "to": new})
    return _for(p, _must_get(job_id))


def start_run(p: dict[str, Any], job: dict[str, Any], parameters: dict[str, str] | None, token: str | None, *, refuse_when_busy: bool = True) -> dict[str, Any]:
    """Run now for `p` (CAN_MANAGE_RUN): the run, acting as the job's Run as account or else as `p`. A job already at its maximum of concurrent runs answers 409 when
    `refuse_when_busy`, else records a skipped run, which is what Databricks does."""
    need(p, job["id"], "CAN_MANAGE_RUN")
    _require_runnable(p, job, _stored_types(job["tasks"]))
    if not job["tasks"]:
        raise HTTPException(status_code=409, detail="Add a task before running this job")
    try:
        run = store.get_run(launch_run(job, "manual", parameters, started_by=p["username"], refuse_when_busy=refuse_when_busy, idempotency_token=token))
    except RunLimitReached as e:
        raise HTTPException(status_code=409, detail="This job is already running. Wait for the active run to finish or cancel it first." if job["max_concurrent"] == 1
                            else f"This job already has {job['max_concurrent']} active runs, the most it allows at once.") from e
    except ValueError as e:
        raise _bad(str(e)) from e
    audit(p, "job.run", "job", str(job["id"]), job["name"], {"run_id": run["id"], "run_as": run["run_as"]})  # type: ignore[index]
    return run  # type: ignore[return-value]


@router.post("/{job_id}/run")
def run_now(job_id: int, body: RunIn | None = None, p: dict[str, Any] = Depends(current_principal)):
    job = _must_get(job_id)
    return _for_run(p, start_run(p, job, body.parameters if body else None, body.idempotency_token if body else None))


class TestDeliveryIn(BaseModel):
    destination_id: str


@router.post("/{job_id}/notifications/test")
def test_notification(job_id: int, body: TestDeliveryIn, p: dict[str, Any] = Depends(current_principal)):
    job = _must_get(job_id)
    _require_manage(p, job_id, "send test notifications for this job")
    try:
        ok, err = job_notify.send_test(job, body.destination_id)
    except destinations_store.NotFound as e:
        raise HTTPException(status_code=404, detail="notification destination not found") from e
    return {"ok": ok, "error": err}
