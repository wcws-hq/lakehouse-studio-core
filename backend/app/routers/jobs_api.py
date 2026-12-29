# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Databricks compatible Jobs API at `/api/2.1/jobs`, next to the native `/api/jobs` and built on it.

    POST create, update, reset, delete, run-now, runs/submit, runs/cancel, runs/cancel-all, runs/delete, runs/repair
    GET  get, list, runs/get, runs/list, runs/get-output

Field names, states (`life_cycle_state`, `result_state`, `state_message`), page tokens (`page_token`, `next_page_token`) and the error body `{"error_code", "message"}` follow
https://docs.databricks.com/api/workspace/jobs. There is no second implementation: a request is turned into the native job model (`routers/jobs.py` `JobIn`) and handed to the same
functions the web app calls (`save_job`, `update_job`, `delete_job`, `start_run`, `repair_run`, `cancel_run`, `delete_run`), so the same checks, the same access lists
(CAN_VIEW, CAN_MANAGE_RUN, CAN_MANAGE and the Run as rules), the same audit rows and the same store apply. Reading goes through the store and the native presenters.

What does not map is refused with a 400 that names the field and says what to use, never ignored (`docs/jobs-api.md` lists every difference). Tasks that have no Databricks
form (Python, shell, data quality, Document Intelligence, SQL written in the task) are carried in `lakehouse_task: {"type", "config"}`, which holds exactly what `/api/jobs` stores,
so a job read here can be written back without losing anything.
"""
import base64
import functools
import json
import shlex
import threading
from typing import Annotated, Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app import job_tasks, retry
from app.pagination_routes import bounded
from app.auth import config as auth_config
from app.auth import rbac
from app.auth.application_id import application_id
from app.governance.rewrite import DataPolicyDenied
from app.routers import dbt as dbt_router
from app.routers import jobs
from app.routers.settings import current_principal
from app.sandbox.packages import requirements as pkg_req
from app.stores import compute as compute_store
from app.stores import jobs as store
from app.stores import queries as queries_store
from app.stores import ml as ml_store
from app.stores import settings as settings_store
from app.stores import workspace as workspace_store

router = APIRouter(prefix="/api/2.1/jobs", tags=["jobs-api"])

# ------------------------------------------------------------------------------------------------------------------------------------------------ errors


class ApiError(Exception):
    """A refusal in the Databricks error shape. `code` is a Databricks error_code (https://docs.databricks.com/api/workspace/errors)."""

    def __init__(self, message: str, code: str = "INVALID_PARAMETER_VALUE", status: int = 400) -> None:
        super().__init__(message)
        self.code, self.status = code, status


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error_code": code, "message": message}, status_code=status)


_BY_STATUS = {401: ("UNAUTHENTICATED", 401), 403: ("PERMISSION_DENIED", 403), 404: ("RESOURCE_DOES_NOT_EXIST", 404), 409: ("INVALID_STATE", 400), 422: ("INVALID_PARAMETER_VALUE", 400),
              429: ("REQUEST_LIMIT_EXCEEDED", 429)}


def _http(e: HTTPException) -> JSONResponse:
    code, status = _BY_STATUS.get(e.status_code, ("INTERNAL_ERROR", e.status_code) if e.status_code >= 500 else ("INVALID_PARAMETER_VALUE", 400))
    return _error(status, code, e.detail if isinstance(e.detail, str) else "The request failed.")


def api(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Every failure of a handler is answered as `{"error_code", "message"}`: refusals of this module, the HTTP errors the native routes raise and table or data policy denials."""
    @functools.wraps(fn)
    async def run(*args: Any, **kwargs: Any) -> Any:
        try:
            return await fn(*args, **kwargs)
        except ApiError as e:
            return _error(e.status, e.code, str(e))
        except HTTPException as e:
            return _http(e)
        except DataPolicyDenied as e:
            return _error(403, "PERMISSION_DENIED", str(e))
    return run


# ------------------------------------------------------------------------------------------------------------------------------------------------ reading a request

async def _body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    try:
        body = json.loads(raw) if raw.strip() else {}
    except ValueError:
        raise ApiError("The request body is not valid JSON.", "MALFORMED_REQUEST") from None
    if not isinstance(body, dict):
        raise ApiError("The request body must be a JSON object.", "MALFORMED_REQUEST")
    return body


def _only(obj: dict[str, Any], allowed: set[str], where: str, unsupported: dict[str, str] | None = None) -> None:
    """400 for a field this API does not take: with the reason when it is a Databricks field that does not map, else as unknown."""
    for key in obj:
        if key in allowed:
            continue
        if unsupported and key in unsupported:
            raise ApiError(f"{where}{key} is not supported: {unsupported[key]}")
        raise ApiError(f"{where}{key} is not a field of this request. Fields: {', '.join(sorted(allowed))}.")


def _int(obj: dict[str, Any], key: str, where: str = "", *, required: bool = False, lo: int | None = None, hi: int | None = None, default: int | None = None) -> int | None:
    if key not in obj or obj[key] is None:
        if required:
            raise ApiError(f"{where}{key} is required.")
        return default
    value = obj[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(f"{where}{key} must be a whole number.")
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        raise ApiError(f"{where}{key} must be " + (f"from {lo} to {hi}." if lo is not None and hi is not None else f"at least {lo}." if lo is not None else f"at most {hi}."))
    return value


def _str(obj: dict[str, Any], key: str, where: str = "", *, required: bool = False, default: str | None = None) -> str | None:
    if key not in obj or obj[key] is None:
        if required:
            raise ApiError(f"{where}{key} is required.")
        return default
    if not isinstance(obj[key], str):
        raise ApiError(f"{where}{key} must be a string.")
    return obj[key]


def _bool(obj: dict[str, Any], key: str, where: str = "", default: bool = False) -> bool:
    if key not in obj or obj[key] is None:
        return default
    if not isinstance(obj[key], bool):
        raise ApiError(f"{where}{key} must be true or false.")
    return obj[key]


def _obj(obj: dict[str, Any], key: str, where: str = "") -> dict[str, Any]:
    value = obj.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ApiError(f"{where}{key} must be an object.")
    return value


def _list(obj: dict[str, Any], key: str, where: str = "") -> list[Any]:
    value = obj.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise ApiError(f"{where}{key} must be an array.")
    return value


def _strings(obj: dict[str, Any], key: str, where: str) -> dict[str, str]:
    """An object of text values (job parameters, notebook parameters). Numbers and true or false are written as text, as Databricks does."""
    out: dict[str, str] = {}
    for k, v in _obj(obj, key, where).items():
        if isinstance(v, bool):
            out[k] = "true" if v else "false"
        elif isinstance(v, (str, int, float)):
            out[k] = str(v)
        else:
            raise ApiError(f"{where}{key}.{k} must be a string.")
    return out


def _query(request: Request, spec: dict[str, str], required: set[str] | None = None) -> dict[str, Any]:
    """The query string of a GET: only the names in `spec` (kind `int`, `bool` or `str`), parsed. A name that is not listed is refused, never ignored."""
    out: dict[str, Any] = {}
    for key, raw in request.query_params.items():
        kind = spec.get(key)
        if kind is None:
            raise ApiError(f"{key} is not a parameter of this request. Parameters: {', '.join(sorted(spec))}.")
        if kind == "int":
            try:
                out[key] = int(raw)
            except ValueError:
                raise ApiError(f"{key} must be a whole number.") from None
        elif kind == "bool":
            if raw.lower() not in ("true", "false"):
                raise ApiError(f"{key} must be true or false.")
            out[key] = raw.lower() == "true"
        else:
            out[key] = raw
    for key in required or ():
        if key not in out:
            raise ApiError(f"{key} is required.")
    return out


def _token(offset: int) -> str:
    return base64.urlsafe_b64encode(f"o{offset}".encode()).decode().rstrip("=")


def _offset(token: str | None, explicit: int | None = None) -> int:
    """The position a page token names (page tokens are opaque to clients; these carry an offset), else the deprecated `offset` parameter, else 0."""
    if token:
        try:
            text = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode()
            if text.startswith("o") and text[1:].isdigit():
                return int(text[1:])
        except ValueError:
            pass
        raise ApiError("page_token is not valid. Use the next_page_token or prev_page_token of a previous response.")
    return explicit or 0


# ------------------------------------------------------------------------------------------------------------------------------------------------ settings in

_NO_CLUSTERS = "there are no clusters to choose: tasks run on this server, on a host or on a serverless pool (put run_on in a lakehouse_task)"
_NO_PERMS = "permissions are set with /api/ml-permissions/job/{job_id} once the job exists"
_JOB_FIELDS = {"name", "description", "tasks", "schedule", "trigger", "continuous", "email_notifications", "webhook_notifications", "notification_settings", "timeout_seconds",
               "max_concurrent_runs", "tags", "parameters", "run_as", "queue", "format", "edit_mode"}
_JOB_UNSUPPORTED = {
    "access_control_list": _NO_PERMS, "git_source": "a Git folder source is a field of a lakehouse_task (config.source)", "health": "run duration thresholds are not built",
    "job_clusters": _NO_CLUSTERS, "environments": "tasks run in this server's own environment", "environment_variables": "tasks run in this server's own environment",
    "budget_policy_id": "there are no budget policies", "usage_policy_id": "there are no usage policies", "performance_target": "there is no serverless performance mode",
    "deployment": "deployment metadata is not stored", "job_id": "put the job id next to settings, not inside them",
}
_TASK_FIELDS = {"task_key", "description", "depends_on", "run_if", "timeout_seconds", "max_retries", "min_retry_interval_millis", "retry_on_timeout", "notebook_task", "sql_task",
                "dbt_task", "run_job_task", "condition_task", "for_each_task", "lakehouse_task", "lakehouse_retry", "libraries"}
_TASK_UNSUPPORTED = {
    "existing_cluster_id": _NO_CLUSTERS, "new_cluster": _NO_CLUSTERS, "job_cluster_key": _NO_CLUSTERS,
    "environment_key": "tasks run in this server's own environment", "environment_variables_key": "tasks run in this server's own environment",
    "spark_jar_task": "there is no Spark cluster to run a JAR", "spark_submit_task": "there is no Spark cluster to submit to", "python_wheel_task": "wheels are not run",
    "spark_python_task": "a Python task keeps its code in the task: use lakehouse_task {\"type\": \"python\", \"config\": {\"code\": \"...\"}}",
    "pipeline_task": "use a dbt_task, or a lakehouse_task of type dbt", "clean_rooms_notebook_task": "there are no clean rooms", "alert_task": "alert tasks are not built",
    "power_bi_task": "there is no Power BI task", "dashboard_task": "use sql_task.dashboard", "ai_runtime_task": "there is no AI runtime task",
    "email_notifications": "tasks have no notifications of their own, set them on the job", "webhook_notifications": "tasks have no notifications of their own, set them on the job",
    "notification_settings": "tasks have no notifications of their own, set them on the job", "health": "run duration thresholds are not built",
    "disabled": "a task cannot be disabled, remove it or set run_if", "disable_auto_optimization": "there is no auto optimization",
}
_RUN_IF = {"ALL_SUCCESS": "all_success", "ALL_DONE": "all_done", "NONE_FAILED": "none_failed", "AT_LEAST_ONE_SUCCESS": "at_least_one_success", "ALL_FAILED": "all_failed",
           "AT_LEAST_ONE_FAILED": "at_least_one_failed"}
_RUN_IF_BACK = {v: k for k, v in _RUN_IF.items()}
_OPS = {"EQUAL_TO": "==", "NOT_EQUAL": "!=", "GREATER_THAN": ">", "GREATER_THAN_OR_EQUAL": ">=", "LESS_THAN": "<", "LESS_THAN_OR_EQUAL": "<="}
_OPS_BACK = {v: k for k, v in _OPS.items()}
_TASK_TYPES = ("notebook_task", "sql_task", "dbt_task", "run_job_task", "condition_task", "for_each_task", "lakehouse_task")


def _find_notebook(path: str, p: dict[str, Any], where: str) -> str:
    """The id of the notebook at a workspace path. A notebook the caller cannot see answers like one that does not exist."""
    missing = ApiError(f"{where}notebook_path: no notebook at '{path}'.")
    home = workspace_store.home_for(p["username"])
    try:
        node = workspace_store.find_by_path(path, home, home)
    except (LookupError, ValueError):
        raise missing from None
    if node["kind"] != "notebook" or not rbac.can_object(p["id"], "notebook", node["id"], "CAN_VIEW"):
        raise missing
    return node["id"]


def _notebook_path(notebook_id: str) -> str | None:
    try:
        return "/Workspace" + workspace_store.get_node(notebook_id)["path"]
    except (LookupError, KeyError):
        return None


def _parse_dbt(commands: Any, where: str) -> dict[str, Any]:
    """`dbt_task.commands` (one command line such as `dbt build --select tag:daily --full-refresh`) as the native dbt task settings."""
    if not isinstance(commands, list) or len(commands) != 1 or not isinstance(commands[0], str):
        raise ApiError(f"{where}commands must hold exactly one dbt command; a task runs one command, use more tasks for more.")
    try:
        tokens = shlex.split(commands[0])
    except ValueError:
        raise ApiError(f"{where}commands has unbalanced quotes.") from None
    if not tokens or tokens[0] != "dbt":
        raise ApiError(f"{where}commands must start with dbt.")
    words: list[str] = []
    i = 1
    while i < len(tokens) and not tokens[i].startswith("-"):
        words.append(tokens[i])
        i += 1
    command = " ".join(words)
    if command not in dbt_router.Command.__args__:
        raise ApiError(f"{where}commands: dbt {command or '(no command)'} is not available. Commands: {', '.join(dbt_router.Command.__args__)}.")
    spec: dict[str, Any] = {"command": command, "select": None, "exclude": None, "full_refresh": False, "vars": None, "threads": None}
    while i < len(tokens):
        flag = tokens[i]
        i += 1
        if flag == "--full-refresh":
            spec["full_refresh"] = True
            continue
        values: list[str] = []
        while i < len(tokens) and not tokens[i].startswith("-"):
            values.append(tokens[i])
            i += 1
        if flag in ("--select", "-s", "--models", "-m"):
            spec["select"] = " ".join(values) or None
        elif flag == "--exclude":
            spec["exclude"] = " ".join(values) or None
        elif flag == "--vars" and len(values) == 1:
            spec["vars"] = values[0]
        elif flag == "--threads" and len(values) == 1 and values[0].isdigit():
            spec["threads"] = int(values[0])
        else:
            raise ApiError(f"{where}commands: {flag} is not supported. Supported: --select (-s, --models, -m), --exclude, --full-refresh, --vars, --threads.")
    return spec


def _dbt_line(config: dict[str, Any]) -> str:
    """A native dbt task as the one command line Databricks shows (`dbt build --select a b --full-refresh`)."""
    parts = ["dbt", config["command"]]
    if config.get("select"):
        parts += ["--select", *(shlex.quote(x) for x in shlex.split(config["select"]))]
    if config.get("exclude"):
        parts += ["--exclude", *(shlex.quote(x) for x in shlex.split(config["exclude"]))]
    if config.get("full_refresh"):
        parts.append("--full-refresh")
    if config.get("vars"):
        parts += ["--vars", shlex.quote(config["vars"])]
    if config.get("threads"):
        parts += ["--threads", str(config["threads"])]
    return " ".join(parts)


def _task_in(raw: Any, p: dict[str, Any], where: str, *, nested: bool = False) -> dict[str, Any]:
    """One Databricks task as a native `TaskIn` (a dict): its task type body becomes `type` and `config`, `depends_on` with outcomes become keys and `outcomes`, retries become
    `retries` and `retry`."""
    if not isinstance(raw, dict):
        raise ApiError(f"{where} must be an object.")
    key = _str(raw, "task_key", where + ".", required=True) or ""
    where = f"tasks[{key}]." if not nested else f"{where}."
    _only(raw, _TASK_FIELDS, where, _TASK_UNSUPPORTED)
    bodies = [k for k in _TASK_TYPES if k in raw]
    if len(bodies) != 1:
        raise ApiError(f"{where}needs exactly one task type ({', '.join(_TASK_TYPES)}); it has {len(bodies)}.")
    kind = bodies[0]
    body = raw[kind]
    if not isinstance(body, dict):
        raise ApiError(f"{where}{kind} must be an object.")
    w = f"{where}{kind}."
    if "libraries" in raw and kind not in ("notebook_task", "lakehouse_task"):
        raise ApiError(f"{where}libraries are installed for notebook tasks and Python tasks only.")
    out: dict[str, Any] = {"task_key": key, "description": _str(raw, "description", where, default="") or ""}
    depends: list[str] = []
    outcomes: dict[str, str] = {}
    for d in _list(raw, "depends_on", where):
        if not isinstance(d, dict):
            raise ApiError(f"{where}depends_on holds objects like {{\"task_key\": \"a\"}}.")
        _only(d, {"task_key", "outcome"}, f"{where}depends_on.")
        up = _str(d, "task_key", f"{where}depends_on.", required=True) or ""
        depends.append(up)
        if d.get("outcome") is not None:
            if d["outcome"] not in ("true", "false"):
                raise ApiError(f"{where}depends_on.outcome must be \"true\" or \"false\".")
            outcomes[up] = d["outcome"]
    if nested and depends:
        raise ApiError(f"{where}depends_on is not allowed: the task a For each task loops over has no dependencies of its own.")
    run_if = _str(raw, "run_if", where, default="ALL_SUCCESS")
    if run_if not in _RUN_IF:
        raise ApiError(f"{where}run_if must be one of {', '.join(_RUN_IF)}.")
    out.update(depends_on=depends, outcomes=outcomes, run_if=_RUN_IF[run_if], timeout_seconds=_int(raw, "timeout_seconds", where, lo=0, default=0))
    retries = _int(raw, "max_retries", where, lo=-1)
    if retries == -1:
        raise ApiError(f"{where}max_retries -1 (retry without end) is not supported; use 0 to {retry.MAX_ATTEMPTS - 1}.")
    if retries is not None:
        if retries > retry.MAX_ATTEMPTS - 1:
            raise ApiError(f"{where}max_retries is at most {retry.MAX_ATTEMPTS - 1}.")
        wait = -(-(_int(raw, "min_retry_interval_millis", where, lo=0, default=0) or 0) // 1000)  # whole seconds, rounded up
        out["retries"] = retries
        out["retry"] = {"initial_delay_seconds": wait, "backoff_multiplier": 1, "max_delay_seconds": wait, "jitter": False, "retry_on": "all",
                        "retry_on_timeout": _bool(raw, "retry_on_timeout", where)}
    elif "min_retry_interval_millis" in raw or "retry_on_timeout" in raw:
        raise ApiError(f"{where}max_retries is needed when min_retry_interval_millis or retry_on_timeout is set.")
    if "lakehouse_retry" in raw:
        if retries is None or not isinstance(raw["lakehouse_retry"], dict):
            raise ApiError(f"{where}lakehouse_retry is the full retry policy next to max_retries: an object.")
        out["retry"] = raw["lakehouse_retry"]
    if kind == "notebook_task":
        _only(body, {"notebook_path", "base_parameters", "source"}, w, {"warehouse_id": "notebooks run on this server", "git_source": "a Git folder source is a field of a lakehouse_task"})
        if body.get("source") not in (None, "WORKSPACE"):
            raise ApiError(f"{w}source: only WORKSPACE is supported; a notebook from a Git folder is a lakehouse_task with config.source.")
        out.update(type="notebook", config={"notebook_id": _find_notebook(_str(body, "notebook_path", w, required=True) or "", p, w), "parameters": _strings(body, "base_parameters", w)})
    elif kind == "sql_task":
        _only(body, {"query", "dashboard", "warehouse_id", "parameters"}, w, {"file": "a SQL file in a Git folder is a lakehouse_task with config.source", "alert": "alert tasks are not built"})
        if ("query" in body) == ("dashboard" in body):
            raise ApiError(f"{w}needs exactly one of query or dashboard.")
        out.update(_sql_task(body, p, w))
    elif kind == "dbt_task":
        _only(body, {"commands"}, w, {k: "the workspace's own dbt project and profile are used" for k in ("project_directory", "schema", "catalog", "warehouse_id", "profiles_directory", "source")})
        out.update(type="dbt", config=_parse_dbt(body.get("commands"), w))
    elif kind == "run_job_task":
        _only(body, {"job_id", "job_parameters"}, w, {"pipeline_params": "there are no pipelines to refresh", "job_parameters_json": "use job_parameters"})
        out.update(type="run_job", config={"job_id": _int(body, "job_id", w, required=True), "parameters": _strings(body, "job_parameters", w)})
    elif kind == "condition_task":
        _only(body, {"op", "left", "right", "outcome"}, w)
        op = _str(body, "op", w, required=True)
        if op not in _OPS:
            raise ApiError(f"{w}op must be one of {', '.join(_OPS)}.")
        out.update(type="if_else", config={"left": _str(body, "left", w, required=True), "op": _OPS[op], "right": _str(body, "right", w, required=True)})
    elif kind == "for_each_task":
        _only(body, {"inputs", "concurrency", "task", "stats"}, w)
        if nested:
            raise ApiError(f"{w}is not allowed: a For each task cannot loop over another For each task.")
        inner = _task_in(body.get("task"), p, f"{where}for_each_task.task", nested=True)
        if "retries" in out:
            raise ApiError(f"{where}max_retries is not allowed on a For each task; set it on the task it loops over.")
        out.update(type="for_each", config={"inputs": _str(body, "inputs", w, required=True), "concurrency": _int(body, "concurrency", w, lo=1, hi=job_tasks.MAX_CONCURRENCY, default=1),
                                            "task": {k: v for k, v in inner.items() if k in ("task_key", "type", "description", "config", "retries", "retry", "timeout_seconds")}})
    else:
        _only(body, {"type", "config"}, w)
        out.update(type=_str(body, "type", w, required=True), config=_obj(body, "config", w))
    if "libraries" in raw:
        if out["type"] not in ("notebook", "python"):
            raise ApiError(f"{where}libraries are installed for notebook tasks and Python tasks only.")
        try:
            out["config"]["libraries"] = pkg_req.normalize_libraries(raw["libraries"])
        except pkg_req.RequirementError as e:
            raise ApiError(f"{where}libraries: {e}") from None
    return out


def _sql_task(body: dict[str, Any], p: dict[str, Any], w: str) -> dict[str, Any]:
    """`sql_task` with a saved query or a dashboard as a SQL task or a dashboard refresh task."""
    engine = None
    if body.get("warehouse_id"):
        try:
            warehouse = compute_store.get_warehouse(str(body["warehouse_id"]))
        except compute_store.NotFound:
            raise ApiError(f"{w}warehouse_id: no SQL warehouse '{body['warehouse_id']}'.") from None
        if not rbac.can_object(p["id"], "warehouse", warehouse["id"], "CAN_USE"):
            raise ApiError(f"{w}warehouse_id: no SQL warehouse '{body['warehouse_id']}'.")
        engine = warehouse["engine"]
    if "dashboard" in body:
        dash = body["dashboard"]
        if not isinstance(dash, dict):
            raise ApiError(f"{w}dashboard must be an object.")
        _only(dash, {"dashboard_id", "subscriptions", "custom_subject", "pause_subscriptions"}, f"{w}dashboard.")
        if dash.get("pause_subscriptions"):
            raise ApiError(f"{w}dashboard.pause_subscriptions is not supported: leave the subscriptions out to send nothing.")
        subscribers: list[str] = []
        for s in _list(dash, "subscriptions", f"{w}dashboard."):
            if not isinstance(s, dict) or len([k for k in ("user_name", "destination_id") if s.get(k)]) != 1:
                raise ApiError(f"{w}dashboard.subscriptions holds objects with one of user_name or destination_id.")
            subscribers.append(s.get("user_name") or s["destination_id"])
        return {"type": "dashboard", "config": {"dashboard_id": _str(dash, "dashboard_id", f"{w}dashboard.", required=True), "subscribers": subscribers,
                                                "subject": _str(dash, "custom_subject", f"{w}dashboard.", default="") or ""}}
    query = body["query"]
    if not isinstance(query, dict):
        raise ApiError(f"{w}query must be an object.")
    _only(query, {"query_id"}, f"{w}query.")
    query_id = _str(query, "query_id", f"{w}query.", required=True) or ""
    saved = queries_store.get(query_id) if rbac.can_object(p["id"], "query", query_id, "CAN_VIEW") else None
    if saved is None:
        raise ApiError(f"{w}query.query_id: no saved query '{query_id}'.")
    params = {name: {"type": "text", "value": value} for name, value in _strings(body, "parameters", w).items()}
    config: dict[str, Any] = {"statement": saved["statement"], "engine": engine or saved.get("engine") or None, "query_id": query_id}
    if params:
        config["params"] = params
    return {"type": "sql", "config": config}


def _notifications(settings: dict[str, Any]) -> dict[str, Any]:
    """`email_notifications`, `webhook_notifications` and `notification_settings` as the native notifications. Webhook ids are notification destination ids. Email addresses are
    not stored on jobs (create a destination for an address and use its id), so a list of them is refused; empty lists are fine."""
    email = _obj(settings, "email_notifications", "email_notifications.")
    for key, value in email.items():
        if key == "no_alert_for_skipped_runs":
            continue
        if not isinstance(value, list):
            raise ApiError(f"email_notifications.{key} must be an array.")
        if value:
            raise ApiError("email_notifications: addresses are not stored on a job. Create a notification destination for the address and list its id in webhook_notifications.")
    hooks = _obj(settings, "webhook_notifications", "webhook_notifications.")
    events: dict[str, list[str]] = {}
    for key, value in hooks.items():
        event = {"on_start": "start", "on_success": "success", "on_failure": "failure"}.get(key)
        items = value if isinstance(value, list) else None
        if items is None:
            raise ApiError(f"webhook_notifications.{key} must be an array.")
        if event is None:
            if items:
                raise ApiError(f"webhook_notifications.{key} is not supported: only on_start, on_success and on_failure exist.")
            continue
        if len(items) > 3:
            raise ApiError(f"webhook_notifications.{key} takes at most 3 destinations.")
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                raise ApiError(f"webhook_notifications.{key} holds objects like {{\"id\": \"<destination id>\"}}.")
            events.setdefault(item["id"], [])
            if event not in events[item["id"]]:
                events[item["id"]].append(event)
    options = _obj(settings, "notification_settings", "notification_settings.")
    _only(options, {"no_alert_for_skipped_runs", "no_alert_for_canceled_runs", "alert_on_last_attempt"}, "notification_settings.")
    if options.get("alert_on_last_attempt"):
        raise ApiError("notification_settings.alert_on_last_attempt is not supported: failure messages are sent for retried attempts' final result only.")
    return {"destinations": [{"destination_id": d, "events": e} for d, e in events.items()],
            "mute_skipped": bool(options.get("no_alert_for_skipped_runs") or email.get("no_alert_for_skipped_runs")), "mute_canceled": bool(options.get("no_alert_for_canceled_runs"))}


def _file_arrival(trigger: dict[str, Any]) -> dict[str, Any]:
    _only(trigger, {"pause_status", "file_arrival"}, "trigger.", {"periodic": "run on a schedule instead", "table_update": "table update triggers are not built"})
    arrival = _obj(trigger, "file_arrival", "trigger.")
    _only(arrival, {"url", "min_time_between_triggers_seconds", "wait_after_last_change_seconds"}, "trigger.file_arrival.")
    url = _str(arrival, "url", "trigger.file_arrival.", required=True) or ""
    path = url[len("file://"):] if url.startswith("file://") else url
    if "://" in path or not path.startswith("/"):
        raise ApiError("trigger.file_arrival.url must be a folder on this server: an absolute path or file:///path.")
    return {"path": path, "min_interval_seconds": _int(arrival, "min_time_between_triggers_seconds", "trigger.file_arrival.", lo=0, hi=86400, default=60),
            "wait_seconds": _int(arrival, "wait_after_last_change_seconds", "trigger.file_arrival.", lo=0, hi=3600, default=0), "paused": _pause(trigger, "trigger.")}


def _pause(obj: dict[str, Any], where: str) -> bool:
    status = _str(obj, "pause_status", where, default="UNPAUSED")
    if status not in ("PAUSED", "UNPAUSED"):
        raise ApiError(f"{where}pause_status must be PAUSED or UNPAUSED.")
    return status == "PAUSED"


def _run_as_name(run_as: dict[str, Any]) -> str:
    """The account of `run_as`: `user_name`, or `service_principal_name` (the application id, or the name, of a service principal)."""
    _only(run_as, {"user_name", "service_principal_name"}, "run_as.", {"group_name": "a group cannot be the identity of a job here: choose a user or a service principal"})
    given = [k for k in ("user_name", "service_principal_name") if run_as.get(k)]
    if len(given) != 1:
        raise ApiError("run_as needs exactly one of user_name or service_principal_name.")
    name = _str(run_as, given[0], "run_as.", required=True) or ""
    if given[0] == "user_name":
        return name
    for sp in settings_store.list_principals("service_principal"):
        if name in (application_id(sp["id"]), sp["username"]):
            return sp["username"]
    raise ApiError(f"run_as.service_principal_name: no service principal '{name}'.")


def _settings_in(settings: Any, p: dict[str, Any]) -> dict[str, Any]:
    """Databricks job settings as a dict that `JobIn` accepts."""
    if not isinstance(settings, dict):
        raise ApiError("settings must be an object.")
    out: dict[str, Any] = {}
    if "tasks" in settings:
        out["tasks"] = _tasks_in(settings["tasks"], p)
    _simple_in(settings, out)
    return out


def _tasks_in(raw: Any, p: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ApiError("tasks must be an array.")
    return [_task_in(t, p, f"tasks[{i}]") for i, t in enumerate(raw)]


def _simple_in(settings: dict[str, Any], out: dict[str, Any]) -> None:
    """The settings other than tasks, written into `out` (only the ones that are present)."""
    _only(settings, _JOB_FIELDS, "", _JOB_UNSUPPORTED)
    if "name" in settings:
        out["name"] = _str(settings, "name") or "Untitled"
    if "description" in settings:
        out["description"] = _str(settings, "description") or ""
    if "tags" in settings:
        out["tags"] = _strings(settings, "tags", "")
        if len(out["tags"]) > 25:
            raise ApiError("tags: at most 25 tags can be added to a job.")
    if "max_concurrent_runs" in settings:
        out["max_concurrent"] = _int(settings, "max_concurrent_runs", lo=1, hi=10)
    if "timeout_seconds" in settings:
        out["timeout_seconds"] = _int(settings, "timeout_seconds", lo=0, hi=2_592_000)
    if "schedule" in settings:
        schedule = _obj(settings, "schedule", "")
        if schedule:
            _only(schedule, {"quartz_cron_expression", "timezone_id", "pause_status"}, "schedule.")
            out["schedule"] = {"cron": _str(schedule, "quartz_cron_expression", "schedule.", required=True), "timezone": _str(schedule, "timezone_id", "schedule.", required=True),
                               "paused": _pause(schedule, "schedule.")}
        else:
            out["schedule"] = None
    if "trigger" in settings:
        trigger = _obj(settings, "trigger", "")
        out["file_arrival"] = _file_arrival(trigger) if trigger else None
    if "continuous" in settings:
        continuous = _obj(settings, "continuous", "")
        if continuous:
            _only(continuous, {"pause_status", "task_retry_mode"}, "continuous.", {"maintenance_window": "there is no platform maintenance"})
            if continuous.get("task_retry_mode") not in (None, "NEVER"):
                raise ApiError("continuous.task_retry_mode: only NEVER is supported; set max_retries on the tasks.")
            out["continuous"] = {"paused": _pause(continuous, "continuous.")}
        else:
            out["continuous"] = None
    if any(k in settings for k in ("email_notifications", "webhook_notifications", "notification_settings")):
        out["notifications"] = _notifications(settings)
    if "parameters" in settings:
        out["parameters"] = []
        for prm in _list(settings, "parameters"):
            if not isinstance(prm, dict):
                raise ApiError("parameters holds objects like {\"name\": \"x\", \"default\": \"1\"}.")
            _only(prm, {"name", "default"}, "parameters.")
            out["parameters"].append({"name": _str(prm, "name", "parameters.", required=True), "default": _str(prm, "default", "parameters.", default="") or ""})
    if "run_as" in settings and settings["run_as"] is not None:
        out["run_as"] = _run_as_name(_obj(settings, "run_as"))
    queue = _obj(settings, "queue", "queue.")
    if queue.get("enabled"):
        raise ApiError("queue.enabled is not supported: a run that finds the job at max_concurrent_runs is skipped, never queued. Send queue: {\"enabled\": false}.")
    if settings.get("edit_mode") not in (None, "EDITABLE"):
        raise ApiError("edit_mode: only EDITABLE is supported.")


def _job_in(data: dict[str, Any]) -> jobs.JobIn:
    try:
        return jobs.JobIn.model_validate(data)
    except ValidationError as e:
        first = e.errors()[0]
        loc = ".".join(str(x) for x in first["loc"])
        raise ApiError(f"{loc}: {first['msg']}" if loc else first["msg"]) from None


def _stored_as_in(job: dict[str, Any]) -> dict[str, Any]:
    """A stored job as the dict `JobIn` takes: what an update starts from before the fields of `new_settings` replace theirs."""
    return {"name": job["name"], "description": job["description"], "kind": job["kind"], "tasks": [_stored_task_in(t) for t in job["tasks"]],
            "schedule": job["schedule"], "continuous": job["continuous"], "file_arrival": job["file_arrival"], "parameters": job["parameters"], "notifications": job["notifications"],
            "tags": job["tags"], "max_concurrent": job["max_concurrent"], "default_retry": job["default_retry"], "timeout_seconds": job.get("timeout_seconds") or 0}


def _stored_task_in(t: dict[str, Any]) -> dict[str, Any]:
    return {k: t[k] for k in ("task_key", "type", "description", "depends_on", "retries", "retry", "run_if", "outcomes", "timeout_seconds", "position", "config") if k in t}


# ------------------------------------------------------------------------------------------------------------------------------------------------ settings out

def _identity_name(username: str | None) -> str | None:
    """How a Databricks response names an account: the user name, or the application id of a service principal."""
    if not username:
        return None
    found = settings_store.principal_by_username(username)
    return application_id(found["id"]) if found and found["kind"] == "service_principal" else username


def _task_body(t: dict[str, Any]) -> dict[str, Any]:
    """The task type key of a stored task (`notebook_task`, ...), or `lakehouse_task` when the task has no Databricks form that holds all of it."""
    kind, config = t["type"], t.get("config") or {}
    plain = not config.get("run_on") and not config.get("source")
    if kind == "notebook" and plain and set(config) <= {"notebook_id", "parameters", "libraries"} and config.get("notebook_id") and (path := _notebook_path(config["notebook_id"])):
        body: dict[str, Any] = {"notebook_task": {"notebook_path": path, "base_parameters": config.get("parameters") or {}, "source": "WORKSPACE"}}
        if config.get("libraries"):
            body["libraries"] = config["libraries"]  # a task-level field in Databricks, next to the task type body
        return body
    if kind == "run_job":
        return {"run_job_task": {"job_id": int(config["job_id"]), "job_parameters": config.get("parameters") or {}}}
    if kind == "if_else":
        return {"condition_task": {"op": _OPS_BACK[config["op"]], "left": config["left"], "right": config.get("right", "")}}
    if kind == "dbt" and plain and set(config) <= {"command", "select", "exclude", "full_refresh", "vars", "threads"}:
        return {"dbt_task": {"commands": [_dbt_line(config)]}}
    if kind == "for_each":
        return {"for_each_task": {"inputs": config["inputs"], "concurrency": config["concurrency"], "task": _api_task({**config["task"]})}}
    if kind == "sql" and plain and config.get("query_id") and set(config) <= {"statement", "engine", "query_id", "params"}:
        saved = queries_store.get(config["query_id"])
        params = config.get("params") or {}
        if saved and saved["statement"] == config["statement"] and (config.get("engine") or None) == (saved.get("engine") or None) \
                and all(v.get("type") == "text" and set(v) <= {"type", "value", "end", "values", "multiple", "options"} for v in params.values()):
            task: dict[str, Any] = {"query": {"query_id": config["query_id"]}}
            if params:
                task["parameters"] = {k: v.get("value", "") for k, v in params.items()}
            return {"sql_task": task}
    if kind == "dashboard" and set(config) <= {"dashboard_id", "subscribers", "subject", "use_filters", "filter_values"} and not config.get("use_filters") and not config.get("filter_values"):
        return {"sql_task": {"dashboard": {"dashboard_id": config["dashboard_id"], "custom_subject": config.get("subject") or "",
                                           "subscriptions": [{"user_name": s} if "@" in s else {"destination_id": s} for s in config.get("subscribers") or []]}}}
    return {"lakehouse_task": {"type": kind, "config": config}}


def _api_task(t: dict[str, Any], *, redacted: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"task_key": t["task_key"]}
    if t.get("description"):
        out["description"] = t["description"]
    if t.get("depends_on"):
        out["depends_on"] = [{"task_key": d, **({"outcome": t["outcomes"][d]} if d in (t.get("outcomes") or {}) else {})} for d in t["depends_on"]]
    out["run_if"] = _RUN_IF_BACK[t.get("run_if") or "all_success"]
    if t.get("timeout_seconds"):
        out["timeout_seconds"] = t["timeout_seconds"]
    if t.get("retries") is not None and t["type"] != "for_each":
        out["max_retries"] = t["retries"]
        options = t.get("retry") or {}
        out["min_retry_interval_millis"] = int(options.get("initial_delay_seconds", 0)) * 1000
        out["retry_on_timeout"] = bool(options.get("retry_on_timeout", False))
        wait = int(options.get("initial_delay_seconds", 0))
        if options and (options.get("backoff_multiplier") != 1 or options.get("jitter") or options.get("retry_on") != "all" or options.get("max_delay_seconds") != wait):
            out["lakehouse_retry"] = options  # what the three Databricks fields cannot say
    if not redacted:
        out.update(_task_body(t))
    return out


def _settings_out(job: dict[str, Any], *, tasks: bool = True, redacted: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"name": job["name"], "format": "MULTI_TASK", "max_concurrent_runs": job["max_concurrent"], "queue": {"enabled": False}}
    if job.get("description"):
        out["description"] = job["description"]
    if job.get("timeout_seconds"):
        out["timeout_seconds"] = job["timeout_seconds"]
    if tasks:
        out["tasks"] = [_api_task(t, redacted=redacted) for t in job["tasks"]]
    if job.get("schedule"):
        s = job["schedule"]
        out["schedule"] = {"quartz_cron_expression": s["cron"], "timezone_id": s["timezone"], "pause_status": "PAUSED" if s.get("paused") else "UNPAUSED"}
    if job.get("file_arrival"):
        f = job["file_arrival"]
        out["trigger"] = {"pause_status": "PAUSED" if f.get("paused") else "UNPAUSED",
                          "file_arrival": {"url": "file://" + f["path"], "min_time_between_triggers_seconds": f["min_interval_seconds"], "wait_after_last_change_seconds": f["wait_seconds"]}}
    if job.get("continuous"):
        out["continuous"] = {"pause_status": "PAUSED" if job["continuous"].get("paused") else "UNPAUSED", "task_retry_mode": "NEVER"}
    notifications = job.get("notifications") or {}
    hooks: dict[str, list[dict[str, str]]] = {}
    for item in notifications.get("destinations") or []:
        for event, name in (("start", "on_start"), ("success", "on_success"), ("failure", "on_failure")):
            if event in item["events"]:
                hooks.setdefault(name, []).append({"id": item["destination_id"]})
    out["email_notifications"] = {}
    out["webhook_notifications"] = hooks
    out["notification_settings"] = {"no_alert_for_skipped_runs": bool(notifications.get("mute_skipped")), "no_alert_for_canceled_runs": bool(notifications.get("mute_canceled")),
                                    "alert_on_last_attempt": False}
    if job.get("tags"):
        out["tags"] = job["tags"]
    if job.get("parameters"):
        out["parameters"] = [{"name": prm["name"], "default": prm["default"]} for prm in job["parameters"]]
    if job.get("run_as"):
        found = settings_store.principal_by_username(job["run_as"])
        out["run_as"] = ({"service_principal_name": application_id(found["id"])} if found and found["kind"] == "service_principal" else {"user_name": job["run_as"]})
    return out


def _job_object(job: dict[str, Any], *, tasks: bool = True) -> dict[str, Any]:
    """A job as `GET /jobs/get` and `/jobs/list` show it. `job` comes from the native presenter: someone who may view a job but not manage it gets task entries without their
    task type bodies (a task's settings can hold credentials), as the web app hides them."""
    return {"job_id": job["id"], "creator_user_name": job["owner"], "run_as_user_name": _identity_name(job.get("run_as") or job["owner"]), "created_time": job["created_at"],
            "settings": _settings_out(job, tasks=tasks, redacted=not job.get("can_manage", True))}


# ------------------------------------------------------------------------------------------------------------------------------------------------ jobs

def _job_or_404(job_id: int) -> dict[str, Any]:
    job = store.get_job(job_id)
    if job is None or job.get("hidden"):
        raise ApiError(f"Job {job_id} does not exist.", "RESOURCE_DOES_NOT_EXIST", 404)
    return job


def _with_positions(tasks: list[dict[str, Any]], current: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A reset or update replaces tasks; the place a task has on the canvas of the web app is kept for a task that keeps its key."""
    kept = {t["task_key"]: t["position"] for t in current if t.get("position")}
    return [{**t, "position": kept[t["task_key"]]} if t["task_key"] in kept and "position" not in t else t for t in tasks]


def _create(body: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    data = _settings_in(body, p)
    job = jobs.save_job(p, _job_in({"name": "Untitled", **data}))
    return {"job_id": job["id"]}


def _reset(body: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    _only(body, {"job_id", "new_settings"}, "")
    job = _job_or_404(_int(body, "job_id", required=True) or 0)
    if "new_settings" not in body:
        raise ApiError("new_settings is required.")
    data = _settings_in(body["new_settings"], p)
    data["tasks"] = _with_positions(data.get("tasks", []), job["tasks"])
    jobs.update_job(job["id"], _job_in({"name": "Untitled", "kind": job["kind"], **data}), p)
    if not data.get("run_as") and job.get("run_as"):  # settings that name no run_as put the job back to the default
        jobs.change_run_as(job["id"], jobs.RunAsIn(username=None), p)
    return {}


_REMOVABLE: dict[str, Callable[[dict[str, Any]], None]] = {
    "description": lambda m: m.update(description=""), "schedule": lambda m: m.update(schedule=None), "trigger": lambda m: m.update(file_arrival=None),
    "continuous": lambda m: m.update(continuous=None), "tags": lambda m: m.update(tags={}), "parameters": lambda m: m.update(parameters=[]),
    "timeout_seconds": lambda m: m.update(timeout_seconds=0), "email_notifications": lambda m: None,  # no addresses are stored on a job
    "webhook_notifications": lambda m: m.update(notifications={**m["notifications"], "destinations": []}),
    "notification_settings": lambda m: m.update(notifications={**m["notifications"], "mute_skipped": False, "mute_canceled": False}),
}


def _update(body: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    _only(body, {"job_id", "new_settings", "fields_to_remove"}, "")
    job = _job_or_404(_int(body, "job_id", required=True) or 0)
    new = body.get("new_settings") or {}
    if not isinstance(new, dict):
        raise ApiError("new_settings must be an object.")
    remove = _list(body, "fields_to_remove")
    if not all(isinstance(x, str) for x in remove):
        raise ApiError("fields_to_remove must be an array of text.")
    jobs._require_manage(p, job["id"], "change this job")  # an update starts from the settings, which only CAN_MANAGE holders may read
    merged = _stored_as_in(job)
    _simple_in(new, merged)  # replaces the top-level fields that are present
    if "tasks" in new:  # tasks are merged by task_key: a key that exists is replaced, a new one is added
        changed = {t["task_key"]: t for t in _tasks_in(new["tasks"], p)}
        merged["tasks"] = [changed.pop(t["task_key"], t) for t in merged["tasks"]] + list(changed.values())
    if "parameters" in new:  # parameters are merged by name
        incoming = {prm["name"]: prm for prm in merged["parameters"]}
        by_name = {prm["name"]: prm for prm in job["parameters"]}
        merged["parameters"] = [incoming.get(n, by_name[n]) for n in by_name] + [prm for n, prm in incoming.items() if n not in by_name]
    cleared_run_as = False
    for field in remove:
        head, _, key = field.partition("/")
        if head == "tasks" and key:
            if key not in {t["task_key"] for t in merged["tasks"]}:
                raise ApiError(f"fields_to_remove: there is no task '{key}'.")
            merged["tasks"] = [t for t in merged["tasks"] if t["task_key"] != key]
        elif head == "run_as" and not key:
            cleared_run_as = True
        elif not key and head in _REMOVABLE:
            _REMOVABLE[head](merged)
        else:
            raise ApiError(f"fields_to_remove: '{field}' cannot be removed. Remove one of {', '.join(sorted([*_REMOVABLE, 'run_as']))}, or tasks/<task_key>.")
    merged["tasks"] = _with_positions(merged["tasks"], job["tasks"])
    jobs.update_job(job["id"], _job_in(merged), p)
    if cleared_run_as and job.get("run_as"):
        jobs.change_run_as(job["id"], jobs.RunAsIn(username=None), p)
    return {}


@router.post("/create", openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}}}})
@api
async def create(request: Request, p: dict[str, Any] = Depends(current_principal)):
    """Create a job from Databricks job settings. Returns `{"job_id"}`."""
    return await run_in_threadpool(_create, await _body(request), p)


@router.post("/update", openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}}}})
@api
async def update(request: Request, p: dict[str, Any] = Depends(current_principal)):
    """Change some settings: `new_settings` replaces the top-level fields it holds, tasks are merged by task_key and parameters by name, `fields_to_remove` removes fields."""
    return await run_in_threadpool(_update, await _body(request), p)


@router.post("/reset", openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}}}})
@api
async def reset(request: Request, p: dict[str, Any] = Depends(current_principal)):
    """Replace all settings of a job with `new_settings`."""
    return await run_in_threadpool(_reset, await _body(request), p)


def _delete(body: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    _only(body, {"job_id"}, "")
    job_id = _int(body, "job_id", required=True) or 0
    _job_or_404(job_id)
    jobs.delete_job(job_id, p)
    return {}


@router.post("/delete", openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}}}})
@api
async def delete(request: Request, p: dict[str, Any] = Depends(current_principal)):
    """Delete a job and its runs. 400 while a run is active or another job runs it as a task."""
    return await run_in_threadpool(_delete, await _body(request), p)


def _get(request: Request, p: dict[str, Any]) -> dict[str, Any]:
    q = _query(request, {"job_id": "int", "page_token": "str"}, {"job_id"})
    job = _job_or_404(q["job_id"])
    return {**_job_object(jobs.get_job(job["id"], p)), "has_more": False}


@router.get("/get")
@api
async def get(request: Request, job_id: Annotated[str | None, Query()] = None, page_token: Annotated[str | None, Query()] = None, p: dict[str, Any] = Depends(current_principal)):
    """One job with its settings. Someone who may only view the job gets its task keys, dependencies and run conditions without task settings."""
    return await run_in_threadpool(_get, request, p)


def _list_jobs(request: Request, p: dict[str, Any]) -> dict[str, Any]:
    q = _query(request, {"limit": "int", "offset": "int", "page_token": "str", "name": "str", "expand_tasks": "bool"})
    limit = q.get("limit", 20)
    if not 1 <= limit <= 100:
        raise ApiError("limit must be from 1 to 100.")
    start = _offset(q.get("page_token"), q.get("offset"))
    wanted = (q.get("name") or "").lower()
    shown: list[dict[str, Any]] = []
    mine = store.favorites_of(p["username"])
    for job in store.list_jobs():
        if wanted and job["name"].lower() != wanted:
            continue
        if not rbac.can_object(p["id"], "job", str(job["id"]), "CAN_VIEW"):
            continue
        shown.append(jobs._for(p, job, mine))
    page = shown[start:start + limit]
    out: dict[str, Any] = {"jobs": [_job_object(j, tasks=bool(q.get("expand_tasks"))) for j in page], "has_more": start + limit < len(shown)}
    if out["has_more"]:
        out["next_page_token"] = _token(start + limit)
    if start > 0:
        out["prev_page_token"] = _token(max(0, start - limit))
    return out


@router.get("/list", **bounded("keeps Databricks Jobs 2.1 paging: page_token, has_more, prev_page_token, limit at most 100"))
@api
async def list_(request: Request, limit: Annotated[str | None, Query()] = None, offset: Annotated[str | None, Query()] = None, page_token: Annotated[str | None, Query()] = None,
                name: Annotated[str | None, Query()] = None, expand_tasks: Annotated[str | None, Query()] = None, p: dict[str, Any] = Depends(current_principal)):
    """Jobs the caller may view, by name, 20 a page (at most 100). `name` matches a job name exactly, ignoring case. `expand_tasks` includes the tasks."""
    return await run_in_threadpool(_list_jobs, request, p)


# ------------------------------------------------------------------------------------------------------------------------------------------------ runs out

_LIFE = {"pending": "PENDING", "running": "RUNNING"}
_TRIGGERS = {"manual": "ONE_TIME", "scheduled": "PERIODIC", "file_arrival": "FILE_ARRIVAL", "continuous": "CONTINUOUS", "run_job": "RUN_JOB_TASK"}


def _terminated(result: str, message: str = "", cancelled: bool = False) -> dict[str, Any]:
    return {"life_cycle_state": "TERMINATED", "result_state": result, "state_message": message, "user_cancelled_or_timedout": cancelled}


def _run_state(run: dict[str, Any]) -> dict[str, Any]:
    status, message = run["status"], run.get("error") or ""
    if status in _LIFE:
        ctl = job_tasks.CTL.get(run["id"])
        return {"life_cycle_state": "TERMINATING" if ctl is not None and ctl.cancel else _LIFE[status], "state_message": "", "user_cancelled_or_timedout": bool(ctl is not None and ctl.cancel)}
    if status == "success":
        return _terminated("SUCCESS")
    if status == "cancelled":
        return _terminated("CANCELED", message, True)
    if status == "skipped":
        return {"life_cycle_state": "SKIPPED", "result_state": "MAXIMUM_CONCURRENT_RUNS_REACHED", "state_message": message, "user_cancelled_or_timedout": False}
    if run.get("timed_out"):
        return _terminated("TIMEDOUT", message, True)
    return _terminated("FAILED", message)


def _task_state(t: dict[str, Any]) -> dict[str, Any]:
    status, message = t["status"], t.get("error") or ""
    if status in _LIFE:
        return {"life_cycle_state": _LIFE[status], "state_message": "", "user_cancelled_or_timedout": False}
    return {"success": lambda: _terminated("SUCCESS"), "cancelled": lambda: _terminated("CANCELED", message, True), "excluded": lambda: _terminated("EXCLUDED", (t.get("output") or {}).get("note", "")),
            "skipped": lambda: _terminated("UPSTREAM_FAILED", message)}.get(status, lambda: _terminated("FAILED", message))()


def _durations(obj: dict[str, Any]) -> dict[str, int]:
    start, end = obj.get("start_time") or 0, obj.get("end_time") or 0
    out = {"start_time": start, "end_time": end, "setup_duration": 0, "cleanup_duration": 0}
    if start and end:
        out["execution_duration"] = out["run_duration"] = end - start
    else:
        out["execution_duration"] = 0
    return out


def _page_url(job_id: int, run_id: int) -> str:
    return f"{auth_config.frontend_url()}/jobs/{job_id}/runs/{run_id}"


def _task_run(run: dict[str, Any], t: dict[str, Any], *, redacted: bool) -> dict[str, Any]:
    """A task run: the task's definition, its state and times. A for each task also reports how its iterations stand."""
    spec = {**t, "retries": None if t["type"] == "for_each" else t.get("retries")}
    out = {"run_id": store.TASK_RUN_ID_BASE + t["uid"], "task_key": t["task_key"], **_api_task(spec, redacted=redacted), "state": _task_state(t), "attempt_number": max(int(t.get("attempt") or 1) - 1, 0),
           **_durations(t), "run_page_url": _page_url(run["job_id"], run["id"])}
    if t["type"] == "for_each":
        n = t["iterations"]
        out.setdefault("for_each_task", {})["stats"] = {"task_run_stats": {"total_iterations": n["total"], "succeeded_iterations": n["success"], "failed_iterations": n["failed"],
                                                                         "active_iterations": n["running"], "scheduled_iterations": n["pending"], "completed_iterations": n["success"] + n["failed"] + n["cancelled"] + n["skipped"]}}
    if t["type"] == "if_else" and "condition" in (t.get("output") or {}):
        out.setdefault("condition_task", {})["outcome"] = "true" if t["output"]["condition"] else "false"
    if t["type"] == "run_job" and (t.get("output") or {}).get("child_run_id"):
        out.setdefault("run_job_task", {})["run_id"] = t["output"]["child_run_id"]
    return out


def _run_object(run: dict[str, Any], view: dict[str, Any], *, tasks: bool = True, task_page: tuple[int, int] | None = None) -> dict[str, Any]:
    """A run as `GET /jobs/runs/get` shows it. `view` is the run as the native presenter shows it to this caller (`redacted` when they may only view it)."""
    job = store.get_job(run["job_id"]) or {}
    hidden = bool(job.get("hidden"))
    parameters = {p["name"]: p["default"] for p in job.get("parameters") or []}
    out: dict[str, Any] = {
        "run_id": run["id"], "number_in_job": run["id"], "original_attempt_run_id": run["id"], "creator_user_name": run.get("started_by") or job.get("owner"),
        "state": _run_state(run), "run_name": run["job_name"], "run_type": "SUBMIT_RUN" if hidden else "WORKFLOW_RUN" if run["trigger"] == "run_job" else "JOB_RUN",
        "trigger": _TRIGGERS.get(run["trigger"], "ONE_TIME"), "attempt_number": 0, "run_page_url": _page_url(run["job_id"], run["id"]),
        "job_parameters": [{"name": n, "default": parameters.get(n, ""), "value": v} for n, v in (run.get("parameters") or {}).items()],
        **_durations({"start_time": run.get("start_time") or run["created_at"], "end_time": run.get("end_time")}),
    }
    if not hidden:
        out["job_id"] = run["job_id"]
    if run["trigger"] == "scheduled" and job.get("schedule"):
        s = job["schedule"]
        out["schedule"] = {"quartz_cron_expression": s["cron"], "timezone_id": s["timezone"], "pause_status": "PAUSED" if s.get("paused") else "UNPAUSED"}
    if tasks:
        rows = view["tasks"] if task_page is None else view["tasks"][task_page[0]:task_page[0] + task_page[1]]
        out["tasks"] = [_task_run(run, t, redacted=view["redacted"]) for t in rows]
        if task_page is not None and task_page[0] + task_page[1] < len(view["tasks"]):
            out["has_more"], out["next_page_token"] = True, _token(task_page[0] + task_page[1])
    return out


def _run_or_404(run_id: int) -> dict[str, Any]:
    run = store.get_run(run_id)
    if run is None:
        raise ApiError(f"Run {run_id} does not exist.", "RESOURCE_DOES_NOT_EXIST", 404)
    return run


def _resolve_run(run_id: int) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The job run behind an id, and the task run when the id is a task run's (ids from `store.TASK_RUN_ID_BASE` up)."""
    if run_id < store.TASK_RUN_ID_BASE:
        return _run_or_404(run_id), None
    found = store.task_run_by_uid(run_id - store.TASK_RUN_ID_BASE)
    if found is None:
        raise ApiError(f"Run {run_id} does not exist.", "RESOURCE_DOES_NOT_EXIST", 404)
    run = _run_or_404(found["run_id"])
    task = next((t for t in run["tasks"] if t["task_key"] == found["task_key"]), None)
    if task is None:  # an iteration of a for each task
        parent = found["task_key"].rpartition("#")[0]
        task = next((t for t in run["tasks"] if t["task_key"] == parent), None)
        row = next((r for r in store.iterations(run["id"], parent, with_output=True) if r["task_key"] == found["task_key"]), None)
        if task is None or row is None:
            raise ApiError(f"Run {run_id} does not exist.", "RESOURCE_DOES_NOT_EXIST", 404)
        return run, {**row, "run_id": run["id"], "_parent": task}
    return run, task


# ------------------------------------------------------------------------------------------------------------------------------------------------ runs

def _run_json(p: dict[str, Any], run_id: int, start: int = 0) -> dict[str, Any]:
    """The run (or task run, or iteration) with this id as `runs/get` shows it, for a caller with CAN_VIEW."""
    run, task = _resolve_run(run_id)
    if not jobs._may_see_run(p, run):
        raise ApiError(f"Run {run_id} does not exist.", "RESOURCE_DOES_NOT_EXIST", 404)
    view = jobs._for_run(p, run)
    if task is None:
        return _run_object(run, view, task_page=(start, 100))
    head = _run_object(run, {**view, "tasks": []}, tasks=False)
    head.update(run_id=store.TASK_RUN_ID_BASE + task["uid"], run_name=task["task_key"], state=_task_state(task), **_durations(task))
    if "_parent" in task:  # an iteration: the run of that one task, under the key of the task it loops over
        parent = next(t for t in run["tasks"] if t["task_key"] == task["_parent"]["task_key"])
        head["tasks"] = [{**_task_run(run, {**task, "depends_on": [], "outcomes": {}}, redacted=view["redacted"]), "task_key": parent["config"]["task"]["task_key"]}]
    elif task["type"] == "for_each":  # the iterations of a for each task are the tasks of its run
        nested_key = task["config"]["task"]["task_key"]
        rows = store.iterations(run["id"], task["task_key"], offset=start, limit=100, with_output=True)
        head["tasks"] = [{**_task_run(run, {**r, "depends_on": [], "outcomes": {}}, redacted=view["redacted"]), "task_key": nested_key} for r in rows]
        if start + 100 < task["iterations"]["total"]:
            head["has_more"], head["next_page_token"] = True, _token(start + 100)
    else:
        head["tasks"] = [_task_run(run, task, redacted=view["redacted"])]
    return head


def _get_run(request: Request, p: dict[str, Any]) -> dict[str, Any]:
    q = _query(request, {"run_id": "int", "include_history": "bool", "include_resolved_values": "bool", "page_token": "str"}, {"run_id"})
    if q.get("include_history"):
        raise ApiError("include_history is not supported: a repaired run keeps its repair count (job_parameters and tasks show the latest results), not a history of attempts.")
    if q.get("include_resolved_values"):
        raise ApiError("include_resolved_values is not supported: read what a task resolved in its log.")
    return _run_json(p, q["run_id"], _offset(q.get("page_token")))


@router.get("/runs/get")
@api
async def runs_get(request: Request, run_id: Annotated[str | None, Query()] = None, include_history: Annotated[str | None, Query()] = None,
                   include_resolved_values: Annotated[str | None, Query()] = None, page_token: Annotated[str | None, Query()] = None, p: dict[str, Any] = Depends(current_principal)):
    """One run with its tasks (the first 100; `next_page_token` for more). Give a task run's id (from `tasks[].run_id`) to read that task alone, or a for each task's id to read its iterations."""
    return await run_in_threadpool(_get_run, request, p)


_ACTIVE = ("pending", "running")
_DONE = ("success", "failed", "cancelled", "skipped")


def _list_runs(request: Request, p: dict[str, Any]) -> dict[str, Any]:
    q = _query(request, {"job_id": "int", "active_only": "bool", "completed_only": "bool", "limit": "int", "offset": "int", "page_token": "str", "run_type": "str", "expand_tasks": "bool",
                         "start_time_from": "int", "start_time_to": "int"})
    if q.get("active_only") and q.get("completed_only"):
        raise ApiError("active_only and completed_only cannot both be true.")
    limit = q.get("limit", 20) or 25
    if not 1 <= limit <= 25:
        raise ApiError("limit must be from 1 to 25 (0 asks for the most).")
    run_type = q.get("run_type")
    if run_type not in (None, "JOB_RUN", "WORKFLOW_RUN", "SUBMIT_RUN"):
        raise ApiError("run_type must be JOB_RUN, WORKFLOW_RUN or SUBMIT_RUN.")
    statuses = list(_ACTIVE) if q.get("active_only") else list(_DONE) if q.get("completed_only") else None
    cursor = _offset(q.get("page_token"), q.get("offset"))
    seen: dict[int, bool] = {}
    hidden: dict[int, bool] = {}
    out: list[dict[str, Any]] = []
    more = False
    while len(out) < limit + 1:
        chunk = store.list_runs(q.get("job_id"), None, statuses, q.get("start_time_from"), q.get("start_time_to"), None, None, 100, cursor)
        if not chunk:
            break
        for run in chunk:
            cursor += 1
            jid = run["job_id"]
            if jid not in hidden:
                hidden[jid] = bool((store.get_job(jid) or {}).get("hidden"))
            kind = "SUBMIT_RUN" if hidden[jid] else "WORKFLOW_RUN" if run["trigger"] == "run_job" else "JOB_RUN"
            if not jobs._may_see_run(p, run, seen) or (run_type and run_type != kind):
                continue
            if len(out) == limit:
                more = True
                cursor -= 1  # the first run of the next page
                break
            out.append(run)
        if more or len(chunk) < 100:
            break
    page_start = _offset(q.get("page_token"), q.get("offset"))
    body: dict[str, Any] = {"runs": [_run_object(r, jobs._for_run(p, r), tasks=bool(q.get("expand_tasks"))) for r in out], "has_more": more}
    if more:
        body["next_page_token"] = _token(cursor)
    if page_start > 0:
        body["prev_page_token"] = _token(max(0, page_start - limit))
    return body


@router.get("/runs/list", **bounded("keeps Databricks Jobs 2.1 paging: page_token, has_more, prev_page_token, limit at most 25"))
@api
async def runs_list(request: Request, job_id: Annotated[str | None, Query()] = None, active_only: Annotated[str | None, Query()] = None, completed_only: Annotated[str | None, Query()] = None,
                    limit: Annotated[str | None, Query()] = None, offset: Annotated[str | None, Query()] = None, page_token: Annotated[str | None, Query()] = None,
                    run_type: Annotated[str | None, Query()] = None, expand_tasks: Annotated[str | None, Query()] = None, start_time_from: Annotated[str | None, Query()] = None,
                    start_time_to: Annotated[str | None, Query()] = None, p: dict[str, Any] = Depends(current_principal)):
    """Runs the caller may view, newest start first, 20 a page (at most 25). Runs started by `runs/submit` are `SUBMIT_RUN`, runs started by a run job task `WORKFLOW_RUN`."""
    return await run_in_threadpool(_list_runs, request, p)


_RUN_NOW = {"job_id", "job_parameters", "idempotency_token", "queue"}
_RUN_NOW_UNSUPPORTED = {
    **{k: "use job_parameters" for k in ("jar_params", "notebook_params", "python_params", "python_named_params", "spark_submit_params", "sql_params", "dbt_commands", "pipeline_params")},
    "only": "running a subset of tasks is not built; use runs/repair with rerun_tasks on a finished run", "performance_target": "there is no serverless performance mode",
}


def _no_queue(body: dict[str, Any]) -> None:
    if _obj(body, "queue").get("enabled"):
        raise ApiError("queue.enabled is not supported: a run that finds the job at max_concurrent_runs is skipped, never queued. Send queue: {\"enabled\": false}.")


def _run_now(body: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    _only(body, _RUN_NOW, "", _RUN_NOW_UNSUPPORTED)
    _no_queue(body)
    job = _job_or_404(_int(body, "job_id", required=True) or 0)
    token = _str(body, "idempotency_token")
    if token is not None and not 1 <= len(token) <= 64:
        raise ApiError("idempotency_token must be from 1 to 64 characters.")
    run = jobs.start_run(p, job, _strings(body, "job_parameters", "") or None, token, refuse_when_busy=False)
    return {"run_id": run["id"], "number_in_job": run["id"]}


@router.post("/run-now", openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}}}})
@api
async def run_now(request: Request, p: dict[str, Any] = Depends(current_principal)):
    """Start a run (CAN_MANAGE_RUN). It acts as the job's `run_as` account. A job already at max_concurrent_runs records a skipped run. The same `idempotency_token` returns the same run."""
    return await run_in_threadpool(_run_now, await _body(request), p)


_submit_guard = threading.Lock()
_SUBMIT = {"run_name", "tasks", "timeout_seconds", "idempotency_token", "queue", "run_as", "email_notifications", "webhook_notifications", "notification_settings"}


def _submit(body: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    _only(body, _SUBMIT, "", {**_JOB_UNSUPPORTED, "access_control_list": "a submitted run is private to the person who submitted it and to administrators"})
    _no_queue(body)
    token = _str(body, "idempotency_token")
    if token is not None and not 1 <= len(token) <= 64:
        raise ApiError("idempotency_token must be from 1 to 64 characters.")
    settings = {k: v for k, v in body.items() if k not in ("run_name", "idempotency_token")}
    data = _settings_in(settings, p)
    if not data.get("tasks"):
        raise ApiError("tasks needs at least one task.")
    with _submit_guard:  # two requests with one token must start one run
        if token and (earlier := store.submit_run_by_token(p["username"], token)) is not None:
            return {"run_id": earlier}
        job = jobs.save_job(p, _job_in({"name": _str(body, "run_name") or "Untitled", **data}), hidden=True)
        try:
            run = jobs.start_run(p, job, None, token, refuse_when_busy=False)
        except HTTPException:
            store.delete_job(job["id"])  # nothing ran: the one-time job goes
            ml_store.delete_acl("job", str(job["id"]))
            raise
    return {"run_id": run["id"]}


@router.post("/runs/submit", openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}}}})
@api
async def runs_submit(request: Request, p: dict[str, Any] = Depends(current_principal)):
    """Run tasks once without saving a job. The run is private to the caller and administrators, shown in the run list as `SUBMIT_RUN`, and kept for 60 days like other runs."""
    return await run_in_threadpool(_submit, await _body(request), p)


def _cancel(body: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    _only(body, {"run_id"}, "")
    run = _run_or_404(_int(body, "run_id", required=True) or 0)
    if run["status"] in _ACTIVE:
        try:
            jobs.cancel_run(run["id"], p)
        except HTTPException as e:
            if e.status_code != 409:  # a run that ended in the meantime is cancelled enough
                raise
    else:
        jobs._require_operate(p, run["job_id"], "cancel this run", run)
    return {}


@router.post("/runs/cancel", openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}}}})
@api
async def runs_cancel(request: Request, p: dict[str, Any] = Depends(current_principal)):
    """Cancel an active run. A run that is not active is left as it is and the call succeeds."""
    return await run_in_threadpool(_cancel, await _body(request), p)


def _cancel_all(body: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    _only(body, {"job_id", "all_queued_runs"}, "")
    job_id = _int(body, "job_id")
    if job_id is None and not _bool(body, "all_queued_runs"):
        raise ApiError("job_id is required (or all_queued_runs: true).")
    if job_id is None:
        return {}  # runs are never queued here, so there are no queued runs to cancel
    _job_or_404(job_id)
    jobs.need(p, job_id, "CAN_MANAGE_RUN")
    for run in store.list_runs(job_id, None, list(_ACTIVE), None, None, None, None, 2000):
        try:
            jobs.cancel_run(run["id"], p)
        except HTTPException as e:
            if e.status_code != 409:
                raise
    return {}


@router.post("/runs/cancel-all", openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}}}})
@api
async def runs_cancel_all(request: Request, p: dict[str, Any] = Depends(current_principal)):
    """Cancel every active run of a job (CAN_MANAGE_RUN)."""
    return await run_in_threadpool(_cancel_all, await _body(request), p)


def _delete_run(body: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    _only(body, {"run_id"}, "")
    run = _run_or_404(_int(body, "run_id", required=True) or 0)
    jobs.delete_run(run["id"], p)
    return {}


@router.post("/runs/delete", openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}}}})
@api
async def runs_delete(request: Request, p: dict[str, Any] = Depends(current_principal)):
    """Delete a finished run (CAN_MANAGE). 400 while it is active."""
    return await run_in_threadpool(_delete_run, await _body(request), p)


def _descendants(tasks: list[dict[str, Any]], keys: set[str]) -> set[str]:
    out, grew = set(keys), True
    while grew:
        more = {t["task_key"] for t in tasks if set(t["depends_on"]) & out} - out
        out |= more
        grew = bool(more)
    return out


def _repair_id(run: dict[str, Any]) -> int:
    return run["id"] * 1000 + int(run.get("repairs") or 0)


def _repair(body: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    _only(body, {"run_id", "latest_repair_id", "rerun_tasks", "rerun_all_failed_tasks", "rerun_dependent_tasks", "job_parameters"},
          "", {"pipeline_params": "there are no pipelines to refresh", "performance_target": "there is no serverless performance mode", "jar_params": "use job_parameters",
               "notebook_params": "use job_parameters", "python_params": "use job_parameters", "python_named_params": "use job_parameters", "spark_submit_params": "use job_parameters",
               "sql_params": "use job_parameters", "dbt_commands": "use job_parameters"})
    run = _run_or_404(_int(body, "run_id", required=True) or 0)
    tasks = [str(x) for x in _list(body, "rerun_tasks")]
    every = _bool(body, "rerun_all_failed_tasks")
    if bool(tasks) == every:
        raise ApiError("Give exactly one of rerun_tasks or rerun_all_failed_tasks.")
    known = {t["task_key"] for t in run["tasks"]}
    unknown = sorted(set(tasks) - known)
    if unknown:
        raise ApiError(f"rerun_tasks: the run has no task '{unknown[0]}'.")
    latest = _int(body, "latest_repair_id")
    if int(run.get("repairs") or 0) and latest != _repair_id(run):
        raise ApiError(f"latest_repair_id must be {_repair_id(run)}, the repair_id of the latest repair of this run.", "INVALID_PARAMETER_VALUE")
    keys = set(tasks) if tasks else {t["task_key"] for t in run["tasks"] if t["status"] != "success"}
    if _bool(body, "rerun_dependent_tasks"):
        keys = _descendants(run["tasks"], keys)
    if not keys:
        raise HTTPException(status_code=409, detail="every task already succeeded")
    done = jobs.repair_run(p, run["id"], _strings(body, "job_parameters", "") or None, sorted(keys))
    return {"repair_id": _repair_id(done)}


@router.post("/runs/repair", openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}}}})
@api
async def runs_repair(request: Request, p: dict[str, Any] = Depends(current_principal)):
    """Run tasks of a finished run again (CAN_MANAGE_RUN) with `rerun_tasks` or every task that did not succeed; the next repair of the run names this repair in `latest_repair_id`."""
    return await run_in_threadpool(_repair, await _body(request), p)


_LOG_LIMIT = 1_000_000


def _get_output(request: Request, p: dict[str, Any]) -> dict[str, Any]:
    q = _query(request, {"run_id": "int"}, {"run_id"})
    run, task = _resolve_run(q["run_id"])
    if not jobs._may_see_run(p, run):
        raise ApiError(f"Run {q['run_id']} does not exist.", "RESOURCE_DOES_NOT_EXIST", 404)
    jobs._require_operate(p, run["job_id"], "read task output and logs")
    if task is None:
        if len(run["tasks"]) != 1:
            raise ApiError("Retrieving the output of runs with multiple tasks is not supported. Please retrieve the output of each individual task run instead.")
        task = run["tasks"][0]
    metadata = _run_json(p, q["run_id"])
    logs, offset = "", 0
    while len(logs) < _LOG_LIMIT:
        chunk = store.task_log(run["id"], task["task_key"], offset)
        if chunk is None or not chunk["text"]:
            break
        logs, offset = logs + chunk["text"], chunk["offset"]
        if not chunk["more"]:
            break
    out: dict[str, Any] = {"metadata": metadata, "logs": logs[:_LOG_LIMIT], "logs_truncated": len(logs) > _LOG_LIMIT}
    if task.get("error"):
        out["error"] = task["error"]
    output = task.get("output") or {}
    if task["type"] == "run_job" and output.get("child_run_id"):
        out["run_job_output"] = {"run_id": output["child_run_id"]}
    return out


@router.get("/runs/get-output")
@api
async def runs_get_output(request: Request, run_id: Annotated[str | None, Query()] = None, p: dict[str, Any] = Depends(current_principal)):
    """The log and error of one task run (CAN_MANAGE_RUN), with its run as `metadata`. A job run with several tasks is refused: ask for each task run (`tasks[].run_id`)."""
    return await run_in_threadpool(_get_output, request, p)
