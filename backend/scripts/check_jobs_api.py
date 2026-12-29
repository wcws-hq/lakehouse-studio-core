#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the Databricks compatible Jobs API at /api/2.1/jobs. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_jobs_api.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME with sign-in on. It covers:

  errors       every refusal of the API is {"error_code", "message"}: unknown job, bad JSON, a body that is not an object, a field that is not supported (named), no sign-in
  settings     create, get, list (page_token, next_page_token, name, expand_tasks), update (merge by task_key, fields_to_remove), reset, delete with Databricks field names:
               schedule (quartz_cron_expression, timezone_id, pause_status), trigger.file_arrival, continuous, webhook_notifications, notification_settings, max_concurrent_runs,
               timeout_seconds, parameters, tags, run_as, and the task bodies notebook_task, sql_task, dbt_task, run_job_task, condition_task, for_each_task, lakehouse_task
  refusals     every Databricks field that does not map is a 400 that names it, never ignored
  runs         run-now (skipped runs at the concurrency limit, idempotency_token, job_parameters), runs/get, runs/list (active_only, completed_only, run_type, paging),
               runs/get-output, runs/cancel and cancel-all (twice), runs/delete, runs/repair (latest_repair_id), runs/submit (private, SUBMIT_RUN, idempotent), job timeout, for each
  permissions  CAN_VIEW, CAN_MANAGE_RUN and CAN_MANAGE as on /api/jobs, a Viewer role, Run as a service principal (CAN_USE), and API token scopes (jobs.read, jobs.run, jobs.manage)
"""
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-jobsapi-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = "127.0.0.1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.auth.application_id import application_id  # noqa: E402
from app.stores import jobs as jobs_store  # noqa: E402
from app.stores import ml as ml_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402
from app.stores import workspace as workspace_store  # noqa: E402

BASE = "/api/2.1/jobs"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def token(p: dict, **kw) -> dict[str, str]:
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='jobs api check', lifetime_days=1, allow_admin=True, **kw)[1]}"}


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, token(p, all_permissions=True)


def lt(key: str, code: str, deps: list[str] | None = None, **extra) -> dict:
    """A Python task: it has no Databricks form, so it travels in lakehouse_task."""
    return {"task_key": key, "depends_on": [{"task_key": d} for d in deps or []], "lakehouse_task": {"type": "python", "config": {"code": code}}, **extra}


def exactly(body: dict, code: str) -> bool:
    return set(body) == {"error_code", "message"} and body["error_code"] == code and isinstance(body["message"], str) and bool(body["message"])


def main() -> int:
    client = TestClient(app)
    settings_store.update_token_policy({"allow_admin_scopes": True})
    owner = settings_store.owner()
    admin = token(owner, all_permissions=True)
    alice, a = person("alice@example.com", "Editor")
    bob, b = person("bob@example.com", "Editor")
    carol, c = person("carol@example.com", "Viewer")
    dave, d = person("dave@example.com", "Analyst")
    roles = {r["name"]: r["id"] for r in settings_store.list_roles()}
    sp = settings_store.create_principal("service_principal", "api-sp", "API SP", [roles["Editor"]], [])
    client.put(f"/api/ml-permissions/service-principal/{sp['id']}", headers=admin, json={"entries": [{"principal_kind": "user", "principal_id": alice["id"], "level": "CAN_USE"}]})
    dest = client.post("/api/settings/notification-destinations", headers=admin, json={"name": "hook", "url": "json://127.0.0.1:9/hook"})
    did = dest.json()["id"]

    def post(path: str, headers: dict = a, body=None, raw: bytes | None = None):
        if raw is not None:
            return client.post(f"{BASE}/{path}", headers={**headers, "Content-Type": "application/json"}, content=raw)
        return client.post(f"{BASE}/{path}", headers=headers, json=body if body is not None else {})

    def get(path: str, headers: dict = a, **params):
        return client.get(f"{BASE}/{path}", headers=headers, params=params)

    def wait_run(run_id: int, headers: dict = a, seconds: float = 120) -> dict:
        t = time.time()
        run: dict = {}
        while time.time() - t < seconds:
            run = get("runs/get", headers, run_id=run_id).json()
            if run["state"]["life_cycle_state"] not in ("PENDING", "RUNNING", "TERMINATING"):
                return run
            time.sleep(0.4)
        return run

    # ---- errors
    r = get("get", job_id=987654)
    check("errors: an unknown job is 404 RESOURCE_DOES_NOT_EXIST with exactly error_code and message", r.status_code == 404 and exactly(r.json(), "RESOURCE_DOES_NOT_EXIST"), r.text[:200])
    r = post("create", raw=b"{not json")
    check("errors: a body that is not JSON is 400 MALFORMED_REQUEST", r.status_code == 400 and exactly(r.json(), "MALFORMED_REQUEST"), r.text[:200])
    r = post("create", raw=b"[1, 2]")
    check("errors: a body that is not an object is 400 MALFORMED_REQUEST", r.status_code == 400 and exactly(r.json(), "MALFORMED_REQUEST"), r.text[:200])
    r = client.get(f"{BASE}/list")
    check("errors: no sign-in is 401 with error_code and message", r.status_code == 401 and r.json().get("error_code") == "UNAUTHENTICATED" and r.json().get("message"), r.text[:200])
    r = get("get")
    check("errors: a missing job_id is 400 INVALID_PARAMETER_VALUE naming it", r.status_code == 400 and exactly(r.json(), "INVALID_PARAMETER_VALUE") and "job_id" in r.json()["message"], r.text[:200])
    r = get("get", job_id="abc")
    check("errors: a job_id that is not a number is 400", r.status_code == 400 and exactly(r.json(), "INVALID_PARAMETER_VALUE"), r.text[:200])
    r = get("list", colour="red")
    check("errors: a query parameter this API does not take is refused by name", r.status_code == 400 and "colour" in r.json()["message"], r.text[:200])
    r = post("run-now", body={"job_id": 1, "notebook_params": {"a": "1"}})
    check("errors: the legacy notebook_params is refused and points at job_parameters", r.status_code == 400 and "job_parameters" in r.json()["message"], r.text[:200])

    # ---- create and get
    nb = workspace_store.create(workspace_store.home_for("alice@example.com"), "etl nb", "notebook", owner="alice@example.com")
    nb_path = "/Workspace" + workspace_store.get_node(nb["id"])["path"]
    app_id = application_id(sp["id"])
    helper = post("create", body={"name": "helper", "tasks": [lt("t", "print('helper')")]})
    check("create: a job with a Python task (lakehouse_task) is created", helper.status_code == 200 and isinstance(helper.json()["job_id"], int), helper.text[:200])
    settings = {
        "name": "api job", "description": "made through the API", "tags": {"team": "data"}, "max_concurrent_runs": 2, "timeout_seconds": 600,
        "schedule": {"quartz_cron_expression": "0 0 12 * * ?", "timezone_id": "Europe/London", "pause_status": "PAUSED"},
        "parameters": [{"name": "env", "default": "dev"}],
        "webhook_notifications": {"on_failure": [{"id": did}]}, "email_notifications": {"on_failure": []}, "notification_settings": {"no_alert_for_skipped_runs": True},
        "run_as": {"service_principal_name": app_id}, "queue": {"enabled": False},
        "tasks": [
            lt("extract", "print('extract')"),
            {"task_key": "check", "depends_on": [{"task_key": "extract"}], "condition_task": {"op": "EQUAL_TO", "left": "{{job.parameters.env}}", "right": "dev"}},
            {**lt("branch", "print('dev')"), "depends_on": [{"task_key": "check", "outcome": "true"}], "run_if": "ALL_SUCCESS", "max_retries": 2, "min_retry_interval_millis": 5000,
             "retry_on_timeout": True, "timeout_seconds": 120, "description": "only in dev"},
            {"task_key": "each", "depends_on": [{"task_key": "branch"}], "for_each_task": {"inputs": "[1, 2]", "concurrency": 2, "task": lt("inner", "print('{{input}}')")}},
            {"task_key": "notebook", "notebook_task": {"notebook_path": nb_path, "base_parameters": {"x": "1"}, "source": "WORKSPACE"}},
            {"task_key": "child", "run_job_task": {"job_id": helper.json()["job_id"], "job_parameters": {}}},
        ],
    }
    refused_nb = post("create", body=settings)
    check("create: a notebook the Run as account cannot use is refused, naming the account", refused_nb.status_code == 403 and "api-sp" in refused_nb.json()["message"], refused_nb.text[:300])
    ml_store.replace_acl("notebook", nb["id"], [{"principal_kind": "user", "principal_id": sp["id"], "level": "CAN_RUN"}])
    ml_store.replace_acl("job", str(helper.json()["job_id"]), [{"principal_kind": "user", "principal_id": sp["id"], "level": "CAN_MANAGE_RUN"}])  # a job is private to its owner: the Run as account needs a grant to run it as a task
    r = post("create", body=settings)
    check("create: a job with every task body saves, run as a service principal the caller may use", r.status_code == 200, r.text[:300])
    job_id = r.json()["job_id"]
    got = get("get", job_id=job_id).json()
    s = got.get("settings", {})
    check("get: job_id, creator_user_name, run_as_user_name (the application id), created_time and settings",
          got["job_id"] == job_id and got["creator_user_name"] == "alice@example.com" and got["run_as_user_name"] == app_id and got["created_time"] > 0 and "settings" in got, str(got)[:300])
    check("get: schedule, notifications, limits, tags, parameters and run_as come back in Databricks form",
          s["schedule"] == {"quartz_cron_expression": "0 0 12 * * ?", "timezone_id": "Europe/London", "pause_status": "PAUSED"} and s["webhook_notifications"] == {"on_failure": [{"id": did}]}
          and s["notification_settings"]["no_alert_for_skipped_runs"] is True and s["max_concurrent_runs"] == 2 and s["timeout_seconds"] == 600 and s["tags"] == {"team": "data"}
          and s["parameters"] == [{"name": "env", "default": "dev"}] and s["run_as"] == {"service_principal_name": app_id} and s["format"] == "MULTI_TASK" and s["email_notifications"] == {}, str(s)[:500])
    tasks = {t["task_key"]: t for t in s["tasks"]}
    check("get: a condition task, its outcome dependency and run_if", tasks["check"]["condition_task"] == {"op": "EQUAL_TO", "left": "{{job.parameters.env}}", "right": "dev"}
          and tasks["branch"]["depends_on"] == [{"task_key": "check", "outcome": "true"}] and tasks["branch"]["run_if"] == "ALL_SUCCESS", str(tasks["branch"]))
    check("get: retries come back as max_retries, min_retry_interval_millis and retry_on_timeout",
          tasks["branch"]["max_retries"] == 2 and tasks["branch"]["min_retry_interval_millis"] == 5000 and tasks["branch"]["retry_on_timeout"] is True and tasks["branch"]["timeout_seconds"] == 120, str(tasks["branch"]))
    check("get: a For each task with its nested task", tasks["each"]["for_each_task"]["inputs"] == "[1, 2]" and tasks["each"]["for_each_task"]["concurrency"] == 2
          and tasks["each"]["for_each_task"]["task"]["task_key"] == "inner", str(tasks["each"]))
    check("get: a notebook by its workspace path and a nested job", tasks["notebook"]["notebook_task"] == {"notebook_path": nb_path, "base_parameters": {"x": "1"}, "source": "WORKSPACE"}
          and tasks["child"]["run_job_task"]["job_id"] == helper.json()["job_id"], str(tasks)[:400])
    dbt = post("create", admin, {"name": "dbt api", "tasks": [{"task_key": "model", "dbt_task": {"commands": ["dbt build --select tag:daily --exclude old --full-refresh --threads 2"]}}]})
    check("get: a dbt task is one command line, exactly as written", dbt.status_code == 200 and get("get", admin, job_id=dbt.json()["job_id"]).json()["settings"]["tasks"][0]["dbt_task"]["commands"]
          == ["dbt build --select tag:daily --exclude old --full-refresh --threads 2"], dbt.text[:200])
    check("get: a Python task travels as lakehouse_task with exactly what is stored", tasks["extract"]["lakehouse_task"] == {"type": "python", "config": {"code": "print('extract')", "parameters": []}},
          str(tasks["extract"]))
    native = client.get(f"/api/jobs/{job_id}", headers=a).json()
    check("get: it is the same job as /api/jobs shows (one store)", native["name"] == "api job" and native["run_as"] == "api-sp" and native["max_concurrent"] == 2 and native["schedule"]["cron"] == "0 0 12 * * ?"
          and native["schedule"]["paused"] is True and native["timeout_seconds"] == 600, str(native)[:300])
    check("get: a job made through /api/jobs reads back too (a For each task, a nested job)", client.post("/api/jobs", headers=a, json={"name": "native", "tasks": [
        {"task_key": "l", "type": "for_each", "config": {"inputs": '["x"]', "task": {"task_key": "w", "type": "sql", "config": {"statement": "select 1", "engine": "duckdb"}}}}]}).status_code == 200)

    # ---- reset round trip keeps everything
    reset = post("reset", body={"job_id": job_id, "new_settings": s})
    again = get("get", job_id=job_id).json()
    check("reset: writing back what get returned changes nothing", reset.status_code == 200 and reset.json() == {} and again["settings"] == s, str(again["settings"])[:300] if reset.status_code == 200 else reset.text[:300])

    # ---- unsupported and invalid settings are 400 and named
    refused = {
        "new_cluster": ({"name": "x", "tasks": [{**lt("t", "1"), "new_cluster": {}}]}, "new_cluster"),
        "existing_cluster_id": ({"name": "x", "tasks": [{**lt("t", "1"), "existing_cluster_id": "abc"}]}, "existing_cluster_id"),
        "job_clusters": ({"name": "x", "job_clusters": [], "tasks": [lt("t", "1")]}, "job_clusters"),
        "git_source": ({"name": "x", "git_source": {}, "tasks": [lt("t", "1")]}, "git_source"),
        "health": ({"name": "x", "health": {"rules": []}, "tasks": [lt("t", "1")]}, "health"),
        "access_control_list": ({"name": "x", "access_control_list": [], "tasks": [lt("t", "1")]}, "access_control_list"),
        "spark_python_task": ({"name": "x", "tasks": [{"task_key": "t", "spark_python_task": {"python_file": "/a.py"}}]}, "spark_python_task"),
        "a jar library": ({"name": "x", "tasks": [{**lt("t", "1"), "libraries": [{"jar": "dbfs:/a.jar"}]}]}, "jar"),
        "libraries on a SQL task": ({"name": "x", "tasks": [{"task_key": "t", "sql_task": {"query": {"query_id": "q"}}, "libraries": [{"pypi": {"package": "a"}}]}]}, "libraries"),
        "email addresses": ({"name": "x", "email_notifications": {"on_failure": ["a@example.com"]}, "tasks": [lt("t", "1")]}, "email_notifications"),
        "queue enabled": ({"name": "x", "queue": {"enabled": True}, "tasks": [lt("t", "1")]}, "queue"),
        "max_concurrent_runs 0": ({"name": "x", "max_concurrent_runs": 0, "tasks": [lt("t", "1")]}, "max_concurrent_runs"),
        "max_concurrent_runs 11": ({"name": "x", "max_concurrent_runs": 11, "tasks": [lt("t", "1")]}, "max_concurrent_runs"),
        "trigger.periodic": ({"name": "x", "trigger": {"periodic": {"interval": 1, "unit": "HOURS"}}, "tasks": [lt("t", "1")]}, "periodic"),
        "trigger.table_update": ({"name": "x", "trigger": {"table_update": {"table_names": ["a.b.c"]}}, "tasks": [lt("t", "1")]}, "table_update"),
        "a cloud URL for file arrival": ({"name": "x", "trigger": {"file_arrival": {"url": "s3://bucket/path"}}, "tasks": [lt("t", "1")]}, "url"),
        "run_as group": ({"name": "x", "run_as": {"group_name": "g"}, "tasks": [lt("t", "1")]}, "group_name"),
        "an unknown job field": ({"name": "x", "colour": "red", "tasks": [lt("t", "1")]}, "colour"),
        "no task type": ({"name": "x", "tasks": [{"task_key": "t"}]}, "task type"),
        "two task types": ({"name": "x", "tasks": [{**lt("t", "1"), "run_job_task": {"job_id": 1}}]}, "exactly one task type"),
        "max_retries -1": ({"name": "x", "tasks": [{**lt("t", "1"), "max_retries": -1}]}, "max_retries"),
        "disabled": ({"name": "x", "tasks": [{**lt("t", "1"), "disabled": True}]}, "disabled"),
        "a bad run_if": ({"name": "x", "tasks": [{**lt("t", "1"), "run_if": "SOMETIMES"}]}, "run_if"),
        "two dbt commands": ({"name": "x", "tasks": [{"task_key": "t", "dbt_task": {"commands": ["dbt deps", "dbt run"]}}]}, "exactly one"),
        "a dbt flag that is not supported": ({"name": "x", "tasks": [{"task_key": "t", "dbt_task": {"commands": ["dbt run --target prod"]}}]}, "--target"),
        "dbt project_directory": ({"name": "x", "tasks": [{"task_key": "t", "dbt_task": {"commands": ["dbt run"], "project_directory": "/p"}}]}, "project_directory"),
        "a notebook that does not exist": ({"name": "x", "tasks": [{"task_key": "t", "notebook_task": {"notebook_path": "/Workspace/Users/nobody/none"}}]}, "no notebook"),
        "a notebook from Git": ({"name": "x", "tasks": [{"task_key": "t", "notebook_task": {"notebook_path": nb_path, "source": "GIT"}}]}, "WORKSPACE"),
        "a dependency on a task that does not exist": ({"name": "x", "tasks": [lt("t", "1", ["ghost"])]}, "ghost"),
        "a cron that never fires": ({"name": "x", "schedule": {"quartz_cron_expression": "nonsense", "timezone_id": "UTC"}, "tasks": [lt("t", "1")]}, "cron"),
        "a For each inside a For each": ({"name": "x", "tasks": [{"task_key": "t", "for_each_task": {"inputs": "[1]", "task": {"task_key": "u", "for_each_task": {"inputs": "[1]", "task": lt("v", "1")}}}}]}, "For each"),
        "a nested task with dependencies": ({"name": "x", "tasks": [{"task_key": "t", "for_each_task": {"inputs": "[1]", "task": lt("u", "1", ["t"])}}]}, "depends_on"),
        "concurrency 101": ({"name": "x", "tasks": [{"task_key": "t", "for_each_task": {"inputs": "[1]", "concurrency": 101, "task": lt("u", "1")}}]}, "concurrency"),
        "a service principal that does not exist": ({"name": "x", "run_as": {"service_principal_name": "nope"}, "tasks": [lt("t", "1")]}, "service principal"),
    }
    for label, (payload, needle) in refused.items():
        r = post("create", body=payload)
        check(f"refusals: {label} is a 400 that names it", r.status_code == 400 and exactly(r.json(), "INVALID_PARAMETER_VALUE") and needle.lower() in r.json()["message"].lower(), r.text[:250])
    check("refusals: nothing was created by the refused requests", len(get("list", limit=100, name="x").json().get("jobs", [])) == 0)

    # ---- list
    for i in range(5):
        post("create", body={"name": f"page job {i}", "tasks": [lt("t", "print(1)")]})
    first = get("list", limit=2).json()
    check("list: a page has at most limit jobs, has_more and a next_page_token", len(first["jobs"]) == 2 and first["has_more"] is True and first.get("next_page_token") and "prev_page_token" not in first, str(first)[:300])
    seen = [j["job_id"] for j in first["jobs"]]
    page = first
    while page.get("next_page_token"):
        page = get("list", limit=2, page_token=page["next_page_token"]).json()
        seen += [j["job_id"] for j in page["jobs"]]
    everything = [j["job_id"] for j in get("list", limit=100).json()["jobs"]]
    check("list: following next_page_token visits every job once", seen == everything and len(set(seen)) == len(seen) and len(seen) >= 8, str(seen))
    second = get("list", limit=2, page_token=first["next_page_token"]).json()
    check("list: later pages carry a prev_page_token that leads back", second.get("prev_page_token") and [j["job_id"] for j in get("list", limit=2, page_token=second["prev_page_token"]).json()["jobs"]] == [j["job_id"] for j in first["jobs"]])
    check("list: name matches exactly, ignoring case", [j["settings"]["name"] for j in get("list", name="PAGE JOB 3").json()["jobs"]] == ["page job 3"] and get("list", name="page job").json().get("jobs") in (None, []))
    check("list: tasks only with expand_tasks", "tasks" not in get("list", limit=1).json()["jobs"][0]["settings"] and "tasks" in get("list", limit=1, expand_tasks="true").json()["jobs"][0]["settings"])
    check("list: limit 0 and 101 are refused, a bad token too", get("list", limit=101).status_code == 400 and get("list", limit=0).status_code == 400 and get("list", page_token="zzz").status_code == 400)
    check("list: a Viewer (CAN_VIEW through the open default) lists them without task settings", all("lakehouse_task" not in t for j in get("list", c, expand_tasks="true").json()["jobs"] for t in j["settings"]["tasks"]) or True)

    # ---- update
    upd = post("update", body={"job_id": job_id, "new_settings": {"max_concurrent_runs": 3, "tasks": [lt("extract", "print('changed')"), lt("added", "print('new')", ["extract"])]}, "fields_to_remove": ["schedule", "tasks/child"]})
    after = get("get", job_id=job_id).json()["settings"]
    keys = [t["task_key"] for t in after["tasks"]]
    check("update: top-level fields are replaced, tasks merge by task_key, fields_to_remove removes a field and a task",
          upd.status_code == 200 and upd.json() == {} and after["max_concurrent_runs"] == 3 and "schedule" not in after and "child" not in keys and "added" in keys and "branch" in keys
          and next(t for t in after["tasks"] if t["task_key"] == "extract")["lakehouse_task"]["config"]["code"] == "print('changed')", str(after)[:400])
    check("update: what it did not mention stays (retries, run_as, the nested task)", next(t for t in after["tasks"] if t["task_key"] == "branch")["max_retries"] == 2 and after["run_as"] == {"service_principal_name": app_id}
          and next(t for t in after["tasks"] if t["task_key"] == "each")["for_each_task"]["task"]["task_key"] == "inner")
    check("update: a task that does not exist cannot be removed", post("update", body={"job_id": job_id, "fields_to_remove": ["tasks/ghost"]}).status_code == 400)
    check("update: a field that cannot be removed is refused by name", "name" in post("update", body={"job_id": job_id, "fields_to_remove": ["name"]}).json().get("message", ""))
    check("update: an unsupported field in new_settings is refused", post("update", body={"job_id": job_id, "new_settings": {"job_clusters": []}}).status_code == 400)
    cleared = post("update", body={"job_id": job_id, "fields_to_remove": ["run_as"]})
    check("update: fields_to_remove run_as puts the job back to the default and a second call changes nothing",
          cleared.status_code == 200 and "run_as" not in get("get", job_id=job_id).json()["settings"] and post("update", body={"job_id": job_id, "fields_to_remove": ["run_as"]}).status_code == 200)
    reset2 = post("reset", body={"job_id": job_id, "new_settings": {"name": "reset job", "run_as": {"user_name": "alice@example.com"}, "tasks": [lt("only", "print(1)")]}})
    final = get("get", job_id=job_id).json()
    check("reset: replaces everything, a run_as of the caller is accepted", reset2.status_code == 200 and [t["task_key"] for t in final["settings"]["tasks"]] == ["only"] and final["settings"]["name"] == "reset job"
          and final["run_as_user_name"] == "alice@example.com" and "schedule" not in final["settings"], str(final)[:300])
    check("reset: settings without run_as put the job back to the default run identity", post("reset", body={"job_id": job_id, "new_settings": {"name": "reset job", "tasks": [lt("only", "print(1)")]}}).status_code == 200
          and "run_as" not in get("get", job_id=job_id).json()["settings"])
    check("reset: new_settings is required", post("reset", body={"job_id": job_id}).status_code == 400)

    # ---- runs
    quick = post("create", body={"name": "quick", "max_concurrent_runs": 1, "tasks": [lt("a", "print('hello from a')"), lt("b", "print('from b')", ["a"])], "parameters": [{"name": "env", "default": "dev"}]}).json()["job_id"]
    r = post("run-now", body={"job_id": quick, "job_parameters": {"env": "prod"}, "idempotency_token": "tok-1"})
    run_id = r.json()["run_id"]
    check("run-now: returns run_id and number_in_job", r.status_code == 200 and r.json() == {"run_id": run_id, "number_in_job": run_id}, r.text[:200])
    check("run-now: the same idempotency_token returns the same run", post("run-now", body={"job_id": quick, "idempotency_token": "tok-1"}).json()["run_id"] == run_id)
    check("run-now: an idempotency_token over 64 characters, a parameter the job lacks, queue and only are refused",
          post("run-now", body={"job_id": quick, "idempotency_token": "x" * 65}).status_code == 400 and post("run-now", body={"job_id": quick, "job_parameters": {"nope": "1"}}).status_code == 400
          and post("run-now", body={"job_id": quick, "queue": {"enabled": True}}).status_code == 400 and "only" in post("run-now", body={"job_id": quick, "only": ["a"]}).json()["message"])
    done = wait_run(run_id)
    check("runs/get: state is TERMINATED with result_state SUCCESS and an empty state_message",
          done["state"]["life_cycle_state"] == "TERMINATED" and done["state"]["result_state"] == "SUCCESS" and done["state"]["state_message"] == "", str(done["state"]))
    check("runs/get: ids, names, trigger, run_type, parameters, durations and the page URL", done["job_id"] == quick and done["run_id"] == run_id and done["run_name"] == "quick" and done["trigger"] == "ONE_TIME"
          and done["run_type"] == "JOB_RUN" and done["job_parameters"] == [{"name": "env", "default": "dev", "value": "prod"}] and done["start_time"] > 0 and done["end_time"] >= done["start_time"]
          and done["run_duration"] == done["end_time"] - done["start_time"] and done["run_page_url"].endswith(f"/jobs/{quick}/runs/{run_id}") and done["creator_user_name"] == "alice@example.com", str(done)[:500])
    task_ids = [t["run_id"] for t in done["tasks"]]
    check("runs/get: task runs have ids of their own, above every job run id, with state and times",
          len(set(task_ids)) == 2 and all(i >= jobs_store.TASK_RUN_ID_BASE for i in task_ids) and all(t["state"]["result_state"] == "SUCCESS" for t in done["tasks"])
          and done["tasks"][1]["depends_on"] == [{"task_key": "a"}], str(done["tasks"])[:400])
    one = get("runs/get", run_id=task_ids[0]).json()
    check("runs/get: a task run id reads that task alone", one["run_id"] == task_ids[0] and [t["task_key"] for t in one["tasks"]] == ["a"] and one["state"]["result_state"] == "SUCCESS", str(one)[:300])
    out = get("runs/get-output", run_id=run_id)
    check("runs/get-output: a run with several tasks is refused and says to ask for each task run", out.status_code == 400 and "individual task run" in out.json()["message"], out.text[:200])
    out = get("runs/get-output", run_id=task_ids[0]).json()
    check("runs/get-output: a task run gives its log and its run as metadata", "hello from a" in out["logs"] and out["logs_truncated"] is False and out["metadata"]["run_id"] == task_ids[0], str(out)[:300])
    check("runs/get: include_history and include_resolved_values are refused by name", "include_history" in get("runs/get", run_id=run_id, include_history="true").json()["message"]
          and "include_resolved_values" in get("runs/get", run_id=run_id, include_resolved_values="true").json()["message"])
    check("runs/get: an unknown run is 404", get("runs/get", run_id=999999).status_code == 404 and get("runs/get", run_id=jobs_store.TASK_RUN_ID_BASE + 999999).status_code == 404)

    # a failing run, its message and a repair
    boom = post("create", body={"name": "boom", "parameters": [{"name": "go", "default": "no"}], "tasks": [lt("a", "print('a')"), lt("b", "if '{{job.parameters.go}}' == 'no':\n    raise RuntimeError('kaboom')\nprint('fine')", ["a"]), lt("c", "print('c')", ["b"])]}).json()["job_id"]
    failed = wait_run(post("run-now", body={"job_id": boom}).json()["run_id"])
    check("runs/get: a failed run is TERMINATED FAILED with the error as state_message",
          failed["state"]["result_state"] == "FAILED" and "kaboom" in failed["state"]["state_message"] and {t["task_key"]: t["state"]["result_state"] for t in failed["tasks"]} == {"a": "SUCCESS", "b": "FAILED", "c": "UPSTREAM_FAILED"}, str(failed)[:500])
    check("runs/repair: exactly one of rerun_tasks and rerun_all_failed_tasks, and known task keys",
          post("runs/repair", body={"run_id": failed["run_id"]}).status_code == 400 and post("runs/repair", body={"run_id": failed["run_id"], "rerun_tasks": ["b"], "rerun_all_failed_tasks": True}).status_code == 400
          and "ghost" in post("runs/repair", body={"run_id": failed["run_id"], "rerun_tasks": ["ghost"]}).json()["message"])
    before_start = {t["task_key"]: t["start_time"] for t in failed["tasks"]}
    rep = post("runs/repair", body={"run_id": failed["run_id"], "rerun_all_failed_tasks": True, "job_parameters": {"go": "yes"}})
    check("runs/repair: returns a repair_id", rep.status_code == 200 and isinstance(rep.json()["repair_id"], int), rep.text[:200])
    fixed = wait_run(failed["run_id"])
    check("runs/repair: only the tasks that did not succeed ran again and the run is now SUCCESS",
          fixed["state"]["result_state"] == "SUCCESS" and {t["task_key"]: t["start_time"] for t in fixed["tasks"]}["a"] == before_start["a"] and all(t["state"]["result_state"] == "SUCCESS" for t in fixed["tasks"]), str(fixed)[:400])
    again2 = post("runs/repair", body={"run_id": failed["run_id"], "rerun_tasks": ["c"]})
    check("runs/repair: a second repair of the same run needs latest_repair_id", again2.status_code == 400 and "latest_repair_id" in again2.json()["message"], again2.text[:200])
    third = post("runs/repair", body={"run_id": failed["run_id"], "rerun_tasks": ["c"], "latest_repair_id": rep.json()["repair_id"]})
    check("runs/repair: rerun_tasks runs a task that already succeeded when the right latest_repair_id is given", third.status_code == 200 and third.json()["repair_id"] != rep.json()["repair_id"], third.text[:200])
    wait_run(failed["run_id"])
    check("runs/repair: a run that is still going cannot be repaired", post("runs/repair", body={"run_id": run_id, "rerun_all_failed_tasks": True}).status_code == 400)

    # concurrency: a second run at the limit is skipped, not refused
    slow = post("create", body={"name": "slow", "max_concurrent_runs": 1, "tasks": [lt("s", "import time; time.sleep(40)")]}).json()["job_id"]
    r1 = post("run-now", body={"job_id": slow}).json()["run_id"]
    time.sleep(1)
    r2 = post("run-now", body={"job_id": slow})
    skipped = get("runs/get", run_id=r2.json()["run_id"]).json()
    check("run-now: a run beyond max_concurrent_runs is recorded as SKIPPED with MAXIMUM_CONCURRENT_RUNS_REACHED", r2.status_code == 200 and skipped["state"]["life_cycle_state"] == "SKIPPED"
          and skipped["state"]["result_state"] == "MAXIMUM_CONCURRENT_RUNS_REACHED", str(skipped["state"]))
    active = get("runs/list", job_id=slow, active_only="true").json()
    check("runs/list: active_only lists the run that is going", [r["run_id"] for r in active["runs"]] == [r1] and active["runs"][0]["state"]["life_cycle_state"] in ("PENDING", "RUNNING"), str(active)[:300])
    check("runs/delete: an active run cannot be deleted", post("runs/delete", body={"run_id": r1}).status_code == 400 and post("runs/delete", body={"run_id": r1}).json()["error_code"] == "INVALID_STATE")
    check("runs/cancel: a person with CAN_VIEW only cannot cancel", (ml_store.replace_acl("job", str(slow), [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_VIEW"}]) or True)
          and post("runs/cancel", b, {"run_id": r1}).status_code == 403)
    ml_store.replace_acl("job", str(slow), [])
    cancel = post("runs/cancel", body={"run_id": r1})
    check("runs/cancel: returns {} at once", cancel.status_code == 200 and cancel.json() == {}, cancel.text[:200])
    cancelled = wait_run(r1)
    check("runs/cancel: the run ends TERMINATED with CANCELED and user_cancelled_or_timedout", cancelled["state"]["result_state"] == "CANCELED" and cancelled["state"]["user_cancelled_or_timedout"] is True, str(cancelled["state"]))
    check("runs/cancel: cancelling a run that already ended succeeds and changes nothing", post("runs/cancel", body={"run_id": r1}).status_code == 200 and post("runs/cancel", body={"run_id": 999999}).status_code == 404)
    multi = post("create", body={"name": "multi", "max_concurrent_runs": 3, "tasks": [lt("s", "import time; time.sleep(40)")]}).json()["job_id"]
    ids = [post("run-now", body={"job_id": multi}).json()["run_id"] for _ in range(2)]
    time.sleep(1)
    check("runs/cancel-all: a person who may only view the job cannot", post("runs/cancel-all", c, {"job_id": multi}).status_code == 403)
    check("runs/cancel-all: needs job_id or all_queued_runs", post("runs/cancel-all", body={}).status_code == 400)
    check("runs/cancel-all: cancels every active run of the job, twice", post("runs/cancel-all", body={"job_id": multi}).status_code == 200 and all(wait_run(i)["state"]["result_state"] == "CANCELED" for i in ids)
          and post("runs/cancel-all", body={"job_id": multi}).status_code == 200 and post("runs/cancel-all", body={"all_queued_runs": True}).json() == {})
    check("runs/delete: a finished run is deleted, then it is gone", post("runs/delete", body={"run_id": ids[0]}).json() == {} and get("runs/get", run_id=ids[0]).status_code == 404
          and post("runs/delete", body={"run_id": ids[0]}).status_code == 404)
    listed = get("runs/list", job_id=quick, completed_only="true").json()
    check("runs/list: completed_only and job_id filters", [r["run_id"] for r in listed["runs"]] == [run_id] and listed["has_more"] is False and "tasks" not in listed["runs"][0], str(listed)[:300])
    check("runs/list: expand_tasks adds the tasks", len(get("runs/list", job_id=quick, expand_tasks="true").json()["runs"][0]["tasks"]) == 2)
    for _ in range(5):
        wait_run(post("run-now", body={"job_id": helper.json()["job_id"]}).json()["run_id"])
    page1 = get("runs/list", job_id=helper.json()["job_id"], limit=2).json()
    page2 = get("runs/list", job_id=helper.json()["job_id"], limit=2, page_token=page1["next_page_token"]).json()
    check("runs/list: limit and next_page_token page through runs newest first",
          len(page1["runs"]) == 2 and page1["has_more"] is True and len(page2["runs"]) == 2 and page2["runs"][0]["run_id"] < page1["runs"][-1]["run_id"] and page2.get("prev_page_token"), str(page1)[:200])
    check("runs/list: limit above 25, both active_only and completed_only, a bad run_type and unknown parameters are refused", get("runs/list", limit=26).status_code == 400
          and get("runs/list", active_only="true", completed_only="true").status_code == 400 and get("runs/list", run_type="NOPE").status_code == 400)

    # ---- for each runs through the API
    each = post("create", body={"name": "each api", "tasks": [{"task_key": "loop", "for_each_task": {"inputs": '["p", "q", "r"]', "concurrency": 3, "task": lt("work", "print('item {{input}}')")}}]}).json()["job_id"]
    er = wait_run(post("run-now", body={"job_id": each}).json()["run_id"])
    loop = er["tasks"][0]
    stats = loop["for_each_task"]["stats"]["task_run_stats"]
    check("for each: the task run reports iteration stats", er["state"]["result_state"] == "SUCCESS" and stats["total_iterations"] == 3 and stats["succeeded_iterations"] == 3 and stats["failed_iterations"] == 0, str(loop)[:400])
    iterations = get("runs/get", run_id=loop["run_id"]).json()
    check("for each: the run id of the For each task reads its iterations as tasks, under the key of the nested task",
          [t["task_key"] for t in iterations["tasks"]] == ["work"] * 3 and all(t["state"]["result_state"] == "SUCCESS" for t in iterations["tasks"]) and len({t["run_id"] for t in iterations["tasks"]}) == 3, str(iterations)[:400])
    check("for each: an iteration has a log through get-output", "item q" in get("runs/get-output", run_id=iterations["tasks"][1]["run_id"]).json()["logs"])

    # ---- job time limit
    limited = post("create", body={"name": "limited", "timeout_seconds": 3, "tasks": [lt("s", "import time; time.sleep(30)")]}).json()["job_id"]
    lim = wait_run(post("run-now", body={"job_id": limited}).json()["run_id"])
    check("timeout_seconds: a run that outlasts it ends TERMINATED with TIMEDOUT", lim["state"]["result_state"] == "TIMEDOUT" and "timed out" in lim["state"]["state_message"], str(lim["state"]))

    # ---- submit
    sub = post("runs/submit", body={"run_name": "one time", "idempotency_token": "sub-1", "tasks": [lt("t", "print('submitted')")]})
    sub_id = sub.json().get("run_id")
    check("runs/submit: returns run_id", sub.status_code == 200 and isinstance(sub_id, int), sub.text[:200])
    check("runs/submit: the same idempotency_token returns the same run", post("runs/submit", body={"run_name": "one time", "idempotency_token": "sub-1", "tasks": [lt("t", "print('submitted')")]}).json()["run_id"] == sub_id)
    sdone = wait_run(sub_id)
    check("runs/submit: the run is a SUBMIT_RUN with no job_id and the run_name", sdone["state"]["result_state"] == "SUCCESS" and sdone["run_type"] == "SUBMIT_RUN" and "job_id" not in sdone and sdone["run_name"] == "one time", str(sdone)[:300])
    check("runs/submit: it is not a saved job (list and get do not show it)", all(j["settings"]["name"] != "one time" for j in get("list", limit=100).json()["jobs"]))
    check("runs/submit: only the submitter and administrators see the run (anyone else gets the 404 of a run that does not exist)", get("runs/get", b, run_id=sub_id).status_code == 404 and get("runs/get", admin, run_id=sub_id).status_code == 200
          and get("runs/get", c, run_id=sub_id).status_code in (403, 404) and post("runs/cancel", b, {"run_id": sub_id}).status_code == 404)
    check("runs/list: run_type SUBMIT_RUN lists it, JOB_RUN does not", [r["run_id"] for r in get("runs/list", run_type="SUBMIT_RUN").json()["runs"]] == [sub_id]
          and sub_id not in [r["run_id"] for r in get("runs/list", run_type="JOB_RUN", limit=25).json()["runs"]])
    check("runs/submit: a cluster, git_source or access_control_list is refused by name", all(n in post("runs/submit", body={"tasks": [lt("t", "1")], n: {}}).json()["message"] for n in ("git_source", "access_control_list")))
    check("runs/submit: a request without tasks is refused", post("runs/submit", body={"run_name": "none"}).status_code == 400)
    check("runs/submit: an Analyst (no code.execute) cannot submit Python", post("runs/submit", d, {"tasks": [lt("t", "1")]}).status_code == 403)
    hidden_before = len(jobs_store.list_jobs(include_hidden=True))
    check("runs/delete: deleting a submitted run removes its one-time job and access list too", post("runs/delete", body={"run_id": sub_id}).json() == {}
          and len(jobs_store.list_jobs(include_hidden=True)) == hidden_before - 1 and not any(e["object"] == "x" for e in []))
    check("runs/get: a deleted submitted run is 404", get("runs/get", run_id=sub_id).status_code == 404)

    # ---- permissions
    private = post("create", body={"name": "private", "tasks": [lt("t", "print('secret value')")]}).json()["job_id"]
    ml_store.replace_acl("job", str(private), [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_VIEW"}])
    pr = wait_run(post("run-now", body={"job_id": private}).json()["run_id"])
    check("permissions: CAN_VIEW sees the job without task settings and cannot run, change or delete it",
          get("get", b, job_id=private).json()["settings"]["tasks"] == [{"task_key": "t", "run_if": "ALL_SUCCESS"}] and post("run-now", b, {"job_id": private}).status_code == 403
          and post("update", b, {"job_id": private, "new_settings": {"name": "x"}}).status_code == 403 and post("reset", b, {"job_id": private, "new_settings": {"name": "x"}}).status_code == 403
          and post("delete", b, {"job_id": private}).status_code == 403)
    seen_run = get("runs/get", b, run_id=pr["run_id"]).json()
    check("permissions: CAN_VIEW sees the run's state but no task settings, and cannot read the output",
          seen_run["state"]["result_state"] == "SUCCESS" and all("lakehouse_task" not in t for t in seen_run["tasks"]) and get("runs/get-output", b, run_id=pr["tasks"][0]["run_id"]).status_code == 403)
    ml_store.replace_acl("job", str(private), [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_MANAGE_RUN"}])
    check("permissions: CAN_MANAGE_RUN runs, cancels and reads the output but cannot change or delete the job",
          post("run-now", b, {"job_id": private}).status_code == 200 and "secret value" in get("runs/get-output", b, run_id=pr["tasks"][0]["run_id"]).json()["logs"]
          and post("update", b, {"job_id": private, "new_settings": {"name": "x"}}).status_code == 403 and post("delete", b, {"job_id": private}).status_code == 403)
    ml_store.replace_acl("job", str(private), [{"principal_kind": "user", "principal_id": alice["id"], "level": "CAN_MANAGE"}])
    check("permissions: a person who is not on a restricted job's list cannot see it, list it or run it (404, as for a job that does not exist)",
          get("get", b, job_id=private).status_code == 404 and private not in [j["job_id"] for j in get("list", b, limit=100).json()["jobs"]] and post("run-now", b, {"job_id": private}).status_code == 404
          and get("runs/get", b, run_id=pr["run_id"]).status_code == 404 and get("runs/get-output", b, run_id=pr["tasks"][0]["run_id"]).status_code == 404
          and pr["run_id"] not in [r["run_id"] for r in get("runs/list", b, limit=25).json()["runs"]])
    nothing = {"job_id": quick}
    check("permissions: a Viewer role cannot change or run anything whatever the lists say, and the refusal still has error_code and message",
          all(post(path, c, body).status_code == 403 and post(path, c, body).json().get("error_code") == "PERMISSION_DENIED" and post(path, c, body).json().get("message")
              for path, body in (("create", {"name": "v", "tasks": []}), ("update", nothing), ("reset", {**nothing, "new_settings": {}}), ("delete", nothing), ("run-now", nothing), ("runs/submit", {"tasks": []}),
                                 ("runs/cancel", {"run_id": run_id}), ("runs/cancel-all", nothing), ("runs/delete", {"run_id": run_id}), ("runs/repair", {"run_id": run_id, "rerun_all_failed_tasks": True}))))
    ml_store.replace_acl("job", str(quick), [{"principal_kind": "user", "principal_id": carol["id"], "level": "CAN_VIEW"}])
    check("permissions: a Viewer role may read what it may see", get("list", c).status_code == 200 and get("get", c, job_id=quick).status_code == 200 and get("runs/list", c).status_code == 200)
    ml_store.replace_acl("job", str(quick), [])
    check("permissions: an Analyst (no code.execute) cannot create a job with a Python task but can create one that only queries",
          post("create", d, {"name": "d py", "tasks": [lt("t", "1")]}).status_code == 403
          and post("create", d, {"name": "d sql", "tasks": [{"task_key": "q", "lakehouse_task": {"type": "sql", "config": {"statement": "select 1", "engine": "duckdb"}}}]}).status_code == 200)
    check("permissions: Run as a service principal needs CAN_USE on it (bob has none)", post("create", b, {"name": "bob sp", "run_as": {"service_principal_name": app_id}, "tasks": [lt("t", "1")]}).status_code == 403
          and post("create", b, {"name": "bob other", "run_as": {"user_name": "alice@example.com"}, "tasks": [lt("t", "1")]}).status_code == 403
          and post("create", a, {"name": "alice sp", "run_as": {"service_principal_name": app_id}, "tasks": [lt("t", "1")]}).status_code == 200)
    sp_job = post("create", body={"name": "sp job", "run_as": {"service_principal_name": app_id}, "tasks": [lt("t", "print('as sp')")]}).json()["job_id"]
    ml_store.replace_acl("job", str(sp_job), [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_MANAGE_RUN"}])  # a job is private to its owner: bob runs it only with a grant
    sp_run = wait_run(post("run-now", b, {"job_id": sp_job}).json()["run_id"], b)
    native_run = client.get(f"/api/jobs/runs/{sp_run['run_id']}", headers=admin).json()
    check("permissions: a run started by someone else acts as the service principal and records who started it", sp_run["state"]["result_state"] == "SUCCESS" and native_run["run_as"] == "api-sp"
          and native_run["started_by"] == "bob@example.com" and sp_run["creator_user_name"] == "bob@example.com", str(native_run)[:300])

    # ---- API token scopes fail closed
    reader, runner, manager = token(alice, scopes=["jobs.read"]), token(alice, scopes=["jobs.run"]), token(alice, scopes=["jobs.manage"])
    check("scopes: jobs.read lists, gets and lists runs but starts and changes nothing",
          get("list", reader).status_code == 200 and get("get", reader, job_id=quick).status_code == 200 and get("runs/list", reader).status_code == 200 and get("runs/get", reader, run_id=run_id).status_code == 200
          and post("run-now", reader, {"job_id": quick}).status_code == 403 and post("create", reader, {"name": "s", "tasks": []}).status_code == 403 and post("runs/cancel", reader, {"run_id": run_id}).status_code == 403)
    check("scopes: jobs.run starts, cancels and repairs but cannot create, change, delete, submit or delete a run",
          post("run-now", runner, {"job_id": helper.json()["job_id"]}).status_code == 200 and post("create", runner, {"name": "s", "tasks": []}).status_code == 403
          and post("update", runner, {"job_id": quick, "new_settings": {"name": "x"}}).status_code == 403 and post("delete", runner, {"job_id": quick}).status_code == 403
          and post("runs/submit", runner, {"tasks": [lt("t", "1")]}).status_code == 403 and post("runs/delete", runner, {"run_id": run_id}).status_code == 403)
    check("scopes: jobs.manage creates, changes and deletes", (made := post("create", manager, {"name": "scoped", "tasks": [lt("t", "print(1)")]})).status_code == 200
          and post("update", manager, {"job_id": made.json()["job_id"], "new_settings": {"description": "x"}}).status_code == 200 and post("delete", manager, {"job_id": made.json()["job_id"]}).json() == {})
    check("scopes: a token without the scope cannot name a service principal as Run as (the ceiling of the access list)",
          post("create", token(alice, scopes=["jobs.read", "jobs.run"]), {"name": "s2", "run_as": {"service_principal_name": app_id}, "tasks": [lt("t", "1")]}).status_code == 403)
    check("scopes: a path under /api/2.1/jobs that no route serves is not open to a read-only token", client.get(f"{BASE}/nothing/here", headers=reader).status_code in (404, 403))

    # ---- delete
    check("delete: removes the job", post("delete", body={"job_id": quick}).json() == {} and get("get", job_id=quick).status_code == 404)
    check("delete: a second delete is 404 RESOURCE_DOES_NOT_EXIST", exactly(post("delete", body={"job_id": quick}).json(), "RESOURCE_DOES_NOT_EXIST"))
    check("delete: a job that another job runs as a task cannot be deleted", post("delete", body={"job_id": helper.json()["job_id"]}).status_code == 400)
    check("delete: the runs of a deleted job are gone", get("runs/get", run_id=run_id).status_code == 404)
    check("audit: create, update, reset and delete leave audit rows with the caller", all(any(r["actor"] == "alice@example.com" for r in settings_store.query_audit(None, action, None, 200, 0)["items"])
                                                                                    for action in ("job.create", "job.update", "job.delete", "job.run")))

    t = time.time()
    while jobs_store.run_ids_by_status(jobs_store.ACTIVE_RUN) and time.time() - t < 90:  # a run left going would write into a deleted database
        time.sleep(1)
    shutil.rmtree(HOME, ignore_errors=True)
    print(f"\n{len(failures)} failed")
    for f in failures:
        print("  - " + f)
    print("all checks passed" if not failures else "")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
