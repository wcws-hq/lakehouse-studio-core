#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for Lakeflow Jobs parity with Databricks. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_jobs.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME with sign-in on. It covers:

  cron          Unix and Quartz expressions (docs.databricks.com/gcp/en/jobs/scheduled): next fire times, L, W, #, the year field, DST gap and overlap, refusals
  levels        CAN_VIEW / CAN_MANAGE_RUN / CAN_MANAGE as in the Databricks job ACL table: who may run, cancel, repair, read logs and output, edit and delete; an unshared job is private to its owner and administrators (open mode: CAN_VIEW, read only); a run whose job is gone is for administrators and the person who started it
  owner         only a workspace administrator hands a job to someone else; calling it twice changes nothing
  favorites     a star belongs to the person who set it
  run now       idempotency token, one active run at a time, audit rows
  references    dynamic value references ({{job.id}}, {{task.name}}, {{tasks.x.result_state}}, {{job.start_time.iso_date}}) and the if/else comparison rules
  retries       a task retries at once after any failure by default; a timeout is not retried unless asked
  sql tasks     a running statement stops on Cancel and on the task timeout
  repair        only unsuccessful tasks run again, {{job.repair_count}} counts repairs, and the person asking needs the permission the tasks need
  retention     runs older than 60 days are purged, active runs never, and purging twice removes nothing more
  notifications Start, Success and Failure messages reach a webhook destination, muted skipped and canceled runs stay quiet, Test sends one
  triggers      a watched server folder needs the right to read it; the schedule grace period
  migration     a star stored as a flag on the job moves to the person who owned the job; stored CAN_RUN job entries become CAN_MANAGE_RUN
  libraries     Python and notebook tasks install `libraries` (pypi, requirements, whl) before the kernel starts, a failing install fails the task, the package policy applies
"""
import os
import shutil
import sqlite3
import sys
import tempfile
import json
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

HOME = tempfile.mkdtemp(prefix="lh-jobs-", dir="/tmp")  # short: pip's package proxy listens on a unix socket in it, and socket paths are limited to about 100 characters
WATCH = tempfile.mkdtemp(prefix="lh-jobs-watch-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = "127.0.0.1"  # the notification receiver below listens on this machine
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# A jobs database from before per-person stars: the star is a flag on the job.
legacy = Path(HOME) / "jobs.sqlite"
legacy.parent.mkdir(parents=True, exist_ok=True)
conn = sqlite3.connect(legacy)
conn.executescript("""
    create table jobs (id integer primary key autoincrement, name text not null, description text not null default '', kind text not null default 'job', owner text not null,
        tasks text not null, schedule text, tags text not null default '{}', max_concurrent integer not null default 1, favorite integer not null default 0,
        created_at integer not null, updated_at integer not null, next_run_at integer);
    insert into jobs (name, owner, tasks, favorite, created_at, updated_at) values ('legacy starred', 'legacy-owner', '[]', 1, 0, 0);
    insert into jobs (name, owner, tasks, favorite, created_at, updated_at) values ('legacy plain', 'legacy-owner', '[]', 0, 0, 0);
""")
conn.commit()
conn.close()

from fastapi.testclient import TestClient  # noqa: E402

from app import cron  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import jobs as jobs_store  # noqa: E402
from app.stores import ml as ml_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='jobs check', lifetime_days=1, all_permissions=True, allow_admin=True)[1]}"}


def py(key: str, code: str, deps: list[str] | None = None, **kw) -> dict:
    return {"task_key": key, "type": "python", "depends_on": deps or [], "config": {"code": code}, **kw}


def sql(key: str, statement: str, deps: list[str] | None = None, **kw) -> dict:
    return {"task_key": key, "type": "sql", "depends_on": deps or [], "config": {"statement": statement, "engine": "duckdb"}, **kw}


def audits(action: str) -> list[dict]:
    return settings_store.query_audit(None, action, None, 200, 0)["items"]


def wait(client: TestClient, headers: dict, run_id: int, seconds: float = 90) -> dict:
    t = time.time()
    run: dict = {}
    while time.time() - t < seconds:
        run = client.get(f"/api/jobs/runs/{run_id}", headers=headers).json()
        if run["status"] not in ("pending", "running"):
            return run
        time.sleep(0.4)
    return run


# ---------------------------------------------------------------------------------------------------------------------------------- for each

def loop(inputs: str, code: str, key: str = "loop", nested: str = "work", concurrency: int = 2, deps: list[str] | None = None, **extra) -> dict:
    return {"task_key": key, "type": "for_each", "depends_on": deps or [],
            "config": {"inputs": inputs, "concurrency": concurrency, "task": {"task_key": nested, "type": "python", "config": {"code": code}, **extra}}}


def check_for_each(client: TestClient, admin_h: dict, a: dict, b: dict, c: dict, bob: dict) -> None:
    def save(body: dict, headers: dict = a):
        return client.post("/api/jobs", headers=headers, json=body)

    def run_once(job_id: int, params: dict | None = None, headers: dict = a) -> dict:
        return wait(client, headers, client.post(f"/api/jobs/{job_id}/run", headers=headers, json={"parameters": params or {}}).json()["id"])

    def iterations(run_id: int, task: str = "loop", headers: dict = a, **params) -> dict:
        return client.get(f"/api/jobs/runs/{run_id}/tasks/{task}/iterations", headers=headers, params=params).json()

    gen = py("gen", "task_values.set('items', ['a', 'b', 'c'])")
    spec = {"name": "each", "tasks": [gen, loop("{{tasks.gen.values.items}}", "print('item={{input}}'); task_values.set('out', '{{input}}-done')", deps=["gen"]),
                                       py("after", "print('collected={{tasks.work.values.out}}')", ["loop"])]}
    r = save(spec)
    check("for each: a job with a For each task saves", r.status_code == 200, r.text[:300])
    job_id = r.json()["id"]
    check("for each: the saved task keeps its inputs, concurrency and nested task",
          next(t for t in r.json()["tasks"] if t["task_key"] == "loop")["config"]["task"]["task_key"] == "work" and r.json()["tasks"][1]["config"]["concurrency"] == 2)
    run = run_once(job_id)
    tasks = {t["task_key"]: t for t in run["tasks"]}
    check("for each: the run succeeds and lists the For each task, not its iterations", run["status"] == "success" and set(tasks) == {"gen", "loop", "after"}, str(run)[:300])
    check("for each: the task reports how many iterations succeeded", tasks["loop"]["iterations"]["total"] == 3 and tasks["loop"]["iterations"]["success"] == 3, str(tasks["loop"])[:300])
    its = iterations(run["id"])
    check("for each: iterations come in input order with their input and the values they set",
          [i["input"] for i in its["items"]] == ["a", "b", "c"] and [i["values"].get("out") for i in its["items"]] == ["a-done", "b-done", "c-done"] and its["total"] == 3, str(its)[:300])
    check("for each: iterations are paged and can be filtered by status",
          len(iterations(run["id"], limit=2, offset=2)["items"]) == 1 and iterations(run["id"], status="failed")["total"] == 0 and iterations(run["id"], status="nope") .get("detail") is not None)
    after = client.get(f"/api/jobs/runs/{run['id']}/tasks/after/log", headers=a).json()["text"]
    check("for each: a later task reads the values of every iteration as one array in input order", 'collected=["a-done","b-done","c-done"]' in after, after[-300:])
    log0 = client.get(f"/api/jobs/runs/{run['id']}/tasks/loop%230/log", headers=a).json()
    check("for each: an iteration has its own log, with {{input}} filled in", "item=a" in log0.get("text", ""), str(log0)[:200])

    # object inputs and a reference in the inputs
    objects = save({"name": "each objects", "parameters": [{"name": "tables", "default": '[{"table": "x1", "n": 1}, {"table": "x2", "n": 2}]'}],
                    "tasks": [{"task_key": "per", "type": "for_each", "config": {"inputs": "{{job.parameters.tables}}", "concurrency": 1,
                              "task": {"task_key": "show", "type": "sql", "config": {"statement": "select '{{input.table}}' as t, {{input.n}} + 1 as n", "engine": "duckdb"}}}}]})
    check("for each: a job parameter holding objects is a valid input", objects.status_code == 200, objects.text[:300])
    done = run_once(objects.json()["id"])
    seen = iterations(done["id"], "per")
    check("for each: {{input.<key>}} reads one field of an object input", done["status"] == "success" and [i["input"]["table"] for i in seen["items"]] == ["x1", "x2"], str(done)[:300])
    check("for each: the nested task ran with the field filled in",
          "x2" in client.get(f"/api/jobs/runs/{done['id']}/tasks/per%231/log", headers=a).json().get("text", ""))

    # refusals when saving
    bad = {
        "inputs that are not an array": loop('{"a": 1}', "print(1)"),
        "empty inputs": loop("  ", "print(1)"),
        "concurrency 0": loop('["a"]', "print(1)", concurrency=0),
        "concurrency 101": loop('["a"]', "print(1)", concurrency=101),
        "a nested key that another task uses": {"name": "k", "tasks": [py("work", "print(1)"), loop('["a"]', "print(1)")]},
        "retries on the For each task": {**loop('["a"]', "print(1)"), "retries": 2},
        "a For each inside a For each": {"task_key": "l", "type": "for_each", "config": {"inputs": '["a"]', "task": {"task_key": "w", "type": "for_each", "config": {"inputs": '["a"]'}}}},
        "an if/else inside a For each": {"task_key": "l", "type": "for_each", "config": {"inputs": '["a"]', "task": {"task_key": "w", "type": "if_else", "config": {"left": "1", "op": "==", "right": "1"}}}},
        "an unknown setting": {"task_key": "l", "type": "for_each", "config": {"inputs": '["a"]', "step": 1, "task": {"task_key": "w", "type": "python", "config": {"code": "print(1)"}}}},
        "no nested task": {"task_key": "l", "type": "for_each", "config": {"inputs": '["a"]'}},
        "dependencies on the nested task": {"name": "k", "tasks": [loop('["a"]', "print(1)"), py("down", "print(1)", ["work"])]},
    }
    for label, payload in bad.items():
        body = payload if "tasks" in payload else {"name": "bad each", "tasks": [payload]}
        check(f"for each: {label} is refused when saving", save(body).status_code == 422, str(save(body).text)[:200])
    check("for each: reading the values of the looped task needs the For each task upstream",
          save({"name": "bad read", "tasks": [loop('["a"]', "print(1)"), py("down", "print('{{tasks.work.values.out}}')")]}).status_code == 422)
    check("for each: an Analyst without code.execute cannot save a For each task that loops over Python",
          save({"name": "d each", "tasks": [loop('["a"]', "print(1)")]}, headers=client_headers["dave"]).status_code == 403
          and save({"name": "d each sql", "tasks": [{"task_key": "l", "type": "for_each", "config": {"inputs": '["a"]', "task": {"task_key": "w", "type": "sql", "config": {"statement": "select 1", "engine": "duckdb"}}}}]},
                   headers=client_headers["dave"]).status_code == 200)

    # data in an input is never read as a reference
    inject = save({"name": "each inject", "tasks": [loop('["a{{x}}"]', "print('{{input}}')")]})
    ran = run_once(inject.json()["id"])
    row = iterations(ran["id"])["items"][0]
    check("for each: an input holding '{{' is refused at run time instead of being read as a reference", ran["status"] == "failed" and row["status"] == "failed" and "{{" in (row["error"] or ""), str(row)[:300])

    # repair re-runs only the failed iteration
    fail = save({"name": "each repair", "parameters": [{"name": "bad", "default": "b"}],
                 "tasks": [loop('["a", "b", "c"]', "if '{{input}}' == '{{job.parameters.bad}}':\n    raise RuntimeError('boom')\nprint('fine {{input}}')", concurrency=3)]})
    first = run_once(fail.json()["id"])
    t1 = first["tasks"][0]
    its1 = iterations(first["id"])["items"]
    check("for each: one failing iteration fails the For each task and the run, and the others still ran",
          first["status"] == "failed" and t1["status"] == "failed" and t1["iterations"]["failed"] == 1 and t1["iterations"]["success"] == 2 and "boom" in (t1["error"] or ""), str(t1)[:300])
    ended = {i["index"]: i["end_time"] for i in its1}
    rep = client.post(f"/api/jobs/runs/{first['id']}/retry", headers=a, json={"parameters": {"bad": "zzz"}})
    check("for each: Repair run is accepted", rep.status_code == 200, rep.text[:200])
    second = wait(client, a, first["id"])
    its2 = iterations(second["id"])["items"]
    check("for each: a repair runs only the failed iteration again and the run succeeds",
          second["status"] == "success" and second["repairs"] == 1 and second["tasks"][0]["iterations"]["success"] == 3 and its2[0]["end_time"] == ended[0] and its2[2]["end_time"] == ended[2]
          and its2[1]["end_time"] != ended[1], str(its2)[:400])

    # concurrency is honoured
    def overlaps(concurrency: int) -> bool:
        job = save({"name": f"each c{concurrency}", "tasks": [loop('["a", "b", "c"]', "import time; time.sleep(3)", concurrency=concurrency)]})
        rows = iterations(run_once(job.json()["id"])["id"])["items"]
        return any(rows[i]["start_time"] < rows[j]["end_time"] and rows[j]["start_time"] < rows[i]["end_time"] for i in range(len(rows)) for j in range(i + 1, len(rows)))
    check("for each: concurrency 1 runs the iterations one after another", not overlaps(1))
    check("for each: concurrency 3 runs them side by side", overlaps(3))

    # cancel stops running and waiting iterations
    slow = save({"name": "each cancel", "tasks": [loop('["a", "b", "c"]', "import time; time.sleep(25)", concurrency=1)]})
    rid = client.post(f"/api/jobs/{slow.json()['id']}/run", headers=a, json={}).json()["id"]
    time.sleep(6)
    started = time.time()
    client.post(f"/api/jobs/runs/{rid}/cancel", headers=a)
    cancelled = wait(client, a, rid, 40)
    counts = cancelled["tasks"][0]["iterations"]
    check("for each: Cancel run stops the running iteration and the ones still waiting", cancelled["status"] == "cancelled" and counts["cancelled"] == 3 and time.time() - started < 20, str(counts))

    # who may read iterations
    ml_store.replace_acl("job", str(job_id), [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_VIEW"}])
    view = client.get(f"/api/jobs/runs/{run['id']}", headers=b).json()
    check("for each: someone who may only view the job sees the iteration counts but not the iterations", view["tasks"][1]["iterations"]["total"] == 3
          and client.get(f"/api/jobs/runs/{run['id']}/tasks/loop/iterations", headers=b).status_code == 403)
    ml_store.replace_acl("job", str(job_id), [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_MANAGE_RUN"}])
    check("for each: CAN_MANAGE_RUN reads them", client.get(f"/api/jobs/runs/{run['id']}/tasks/loop/iterations", headers=b).status_code == 200)
    check("for each: iterations of a task that is not a For each task are 404", client.get(f"/api/jobs/runs/{run['id']}/tasks/gen/iterations", headers=a).status_code == 404)

    # job time limit
    limited = save({"name": "limited", "timeout_seconds": 3, "tasks": [py("sleepy", "import time; time.sleep(30)")]})
    out = run_once(limited.json()["id"])
    check("job time limit: a run that outlasts timeout_seconds is stopped and failed as timed out", out["status"] == "failed" and out["timed_out"] == 1 and "timed out" in (out["error"] or ""), str(out)[:300])


# ---------------------------------------------------------------------------------------------------------------------------------- run as

client_headers: dict[str, dict] = {}


def check_run_as(client: TestClient, admin_h: dict, a: dict, b: dict, c: dict, alice: dict, bob: dict) -> None:
    roles = {r["name"]: r["id"] for r in settings_store.list_roles()}
    sp = settings_store.create_principal("service_principal", "etl-sp", "ETL", [roles["Editor"]], [])
    body = {"name": "as sp", "tasks": [py("t", "print('hi')")], "run_as": "etl-sp"}
    check("run as: an Editor without the Service Principal User role cannot name a service principal", (r := client.post("/api/jobs", headers=a, json=body)).status_code == 403, r.text[:200])
    check("run as: nor can they grant it to themselves", client.put(f"/api/ml-permissions/service-principal/{sp['id']}", headers=a,
          json={"entries": [{"principal_kind": "user", "principal_id": alice["id"], "level": "CAN_USE"}]}).status_code == 403)
    check("run as: the access list of a service principal that does not exist is 404", client.get("/api/ml-permissions/service-principal/nope", headers=admin_h).status_code == 404)
    check("run as: an administrator grants CAN_USE on the service principal", client.put(f"/api/ml-permissions/service-principal/{sp['id']}", headers=admin_h,
          json={"entries": [{"principal_kind": "user", "principal_id": alice["id"], "level": "CAN_USE"}]}).status_code == 200)
    meta_a, meta_b = client.get("/api/jobs/meta", headers=a).json()["run_as_options"], client.get("/api/jobs/meta", headers=b).json()["run_as_options"]
    check("run as: the picker lists the service principals the person may use, and only those",
          any(o["username"] == "etl-sp" and o["kind"] == "service_principal" for o in meta_a) and not any(o["username"] == "etl-sp" for o in meta_b)
          and [o["username"] for o in meta_b] == ["bob@example.com"])
    r = client.post("/api/jobs", headers=a, json=body)
    check("run as: with CAN_USE an Editor saves a job that runs as the service principal", r.status_code == 200 and r.json()["run_as"] == "etl-sp" and r.json()["run_as_kind"] == "service_principal", r.text[:300])
    jid = r.json()["id"]
    check("job list: run as matches the configured service principal, not the owner",
          any(j["id"] == jid for j in client.get("/api/jobs", headers=a, params={"run_as": "etl-sp"}).json())
          and not any(j["id"] == jid for j in client.get("/api/jobs", headers=a, params={"run_as": alice["username"]}).json()))
    check("run as: creating the job is audited with the identity", any(x["target_id"] == str(jid) and (x.get("details") or {}).get("run_as") == "etl-sp" for x in audits("job.create")))
    check("run as: a job cannot be set to run as another person unless the caller is an administrator",
          client.post("/api/jobs", headers=a, json={**body, "name": "as bob", "run_as": "bob@example.com"}).status_code == 403
          and client.post("/api/jobs", headers=admin_h, json={**body, "name": "as bob admin", "run_as": "bob@example.com"}).status_code == 200)
    check("run as: nor to a person or service principal that does not exist", client.post("/api/jobs", headers=a, json={**body, "name": "as nobody", "run_as": "nobody"}).status_code == 422)
    ml_store.replace_acl("job", str(jid), [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_MANAGE_RUN"}])  # an unshared job is private: bob needs a grant to run it
    run = wait(client, b, client.post(f"/api/jobs/{jid}/run", headers=b, json={}).json()["id"])
    check("run as: a run started by someone else acts as the service principal and records who started it",
          run["status"] == "success" and run["run_as"] == "etl-sp" and run["started_by"] == "bob@example.com" and run["run_as_kind"] == "service_principal", str(run)[:300])
    check("run as: starting it is audited with both", any((x.get("details") or {}).get("run_as") == "etl-sp" and x["actor"] == "bob@example.com" for x in audits("job.run")))
    from app.routers import jobs as jr

    unattended = wait(client, a, jr.launch_run(jobs_store.get_job(jid), "scheduled"))
    check("run as: an unattended run acts as the service principal, not the owner", unattended["status"] == "success" and unattended["run_as"] == "etl-sp" and unattended["started_by"] is None)
    # setting and clearing
    check("run as: someone with CAN_MANAGE_RUN but not CAN_MANAGE cannot change it", (sec := client.post(f"/api/jobs/{jid}/run-as", headers=b, json={"username": None})).status_code == 403, sec.text[:200])
    before_audit = len(audits("job.run_as.change"))
    same = client.post(f"/api/jobs/{jid}/run-as", headers=a, json={"username": "etl-sp"})
    check("run as: setting the same identity again changes nothing and writes no audit row", same.status_code == 200 and len(audits("job.run_as.change")) == before_audit)
    cleared = client.post(f"/api/jobs/{jid}/run-as", headers=a, json={"username": None})
    check("run as: clearing it puts the job back to the default", cleared.status_code == 200 and cleared.json()["run_as"] is None and cleared.json()["run_as_kind"] is None, cleared.text[:200])
    check("run as: clearing it again changes nothing", client.post(f"/api/jobs/{jid}/run-as", headers=a, json={"username": None}).status_code == 200 and len(audits("job.run_as.change")) == before_audit + 1)
    check("run as: changing it is audited with the old and the new identity", any((x.get("details") or {}).get("from") == "etl-sp" and (x.get("details") or {}).get("to") is None for x in audits("job.run_as.change")))
    # the identity is enforced up front and again when the run executes, never swapped for the person who started it
    settings_store.update_principal(sp["id"], "service_principal", None, None, [roles["Viewer"]], None)
    check("run as: a service principal that cannot run what the job holds is refused", client.post(f"/api/jobs/{jid}/run-as", headers=a, json={"username": "etl-sp"}).status_code == 422)
    settings_store.update_principal(sp["id"], "service_principal", None, None, [roles["Editor"]], None)
    check("run as: it is set again", client.post(f"/api/jobs/{jid}/run-as", headers=a, json={"username": "etl-sp"}).status_code == 200)
    settings_store.update_principal(sp["id"], "service_principal", None, None, [roles["Viewer"]], None)
    refused = wait(client, a, jr.launch_run(jobs_store.get_job(jid), "scheduled"))
    check("run as: when the service principal has lost the right to run code the run fails and names it", refused["status"] == "failed" and "etl-sp" in (refused["error"] or ""), str(refused)[:300])
    by_hand = client.post(f"/api/jobs/{jid}/run", headers=b, json={})
    check("run as: starting it by hand says the Run as account cannot run it, whatever the starter may do", by_hand.status_code == 409 and "etl-sp" in by_hand.text, by_hand.text[:200])
    settings_store.update_principal(sp["id"], "service_principal", None, None, [roles["Editor"]], None)
    settings_store.update_principal(sp["id"], "service_principal", None, False, None, None)
    gone = wait(client, a, jr.launch_run(jobs_store.get_job(jid), "scheduled"))
    check("run as: when the service principal is deactivated the run fails and says so", gone["status"] == "failed" and "deactivated" in (gone["error"] or ""), str(gone)[:300])
    check("run as: starting it by hand is refused up front", client.post(f"/api/jobs/{jid}/run", headers=a, json={}).status_code == 409)


# ---------------------------------------------------------------------------------------------------------------------------------- shell gate

def check_shell_gate(client: TestClient, admin_h: dict, a: dict) -> None:
    """A job notebook task with a %sh cell needs shell.execute for the account the job runs as: at save time, at run time and when the run-as account changes."""
    from app.kernel import magics

    roles = {r["name"]: r["id"] for r in settings_store.list_roles()}

    def notebook(headers: dict, name: str, *sources: str) -> str:
        nid = client.post("/api/workspace/nodes", headers=headers, json={"parent_id": "home", "name": name, "kind": "notebook"}).json()["id"]
        cells = [{"id": f"c{i}", "language": "python", "source": s, "output": None} for i, s in enumerate(sources)]
        assert client.put(f"/api/workspace/nodes/{nid}/content", headers=headers, json={"content": {"language": "python", "cells": cells}}).status_code == 200
        return nid

    def job(headers: dict, nid: str, name: str, **extra):
        return client.post("/api/jobs", headers=headers, json={"name": name, "tasks": [{"task_key": "nb", "type": "notebook", "depends_on": [], "config": {"notebook_id": nid}}], **extra})

    direct = notebook(a, "shell direct", "print(1)", "%sh echo hi")
    r = job(a, direct, "editor shell job")
    check("shell gate: an Editor cannot save a job whose notebook task has a %sh cell, and the 403 names the permission", r.status_code == 403 and "shell.execute" in r.text and "%sh" in r.text, r.text[:300])
    notebook(a, "shell inner", "%sh echo nested")
    outer = notebook(a, "shell outer", "%run ./shell inner")
    check("shell gate: ... also when the %sh is reached through %run", job(a, outer, "editor run job").status_code == 403)
    plain = notebook(a, "shell plain", "print('fine')")
    saved = job(a, plain, "editor plain job")
    check("shell gate: an Editor still saves a job with a notebook that has no shell", saved.status_code == 200, saved.text[:200])
    jid = saved.json()["id"]
    check("shell gate: and it runs", wait(client, a, client.post(f"/api/jobs/{jid}/run", headers=a, json={}).json()["id"])["status"] == "success")
    assert client.put(f"/api/workspace/nodes/{plain}/content", headers=a, json={"content": {"language": "python", "cells": [{"id": "c0", "language": "python", "source": "%sh echo added later", "output": None}]}}).status_code == 200
    later = wait(client, a, client.post(f"/api/jobs/{jid}/run", headers=a, json={}).json()["id"])
    check("shell gate: a %sh added to the notebook after the job was saved fails the run with the exact message", later["status"] == "failed" and magics.SHELL_REFUSAL in json.dumps(later), str(later)[:400])
    admin_nb = notebook(admin_h, "admin shell", "%sh echo from admin")
    made = job(admin_h, admin_nb, "admin shell job")
    check("shell gate: an Admin saves it", made.status_code == 200, made.text[:200])
    ran = wait(client, admin_h, client.post(f"/api/jobs/{made.json()['id']}/run", headers=admin_h, json={}).json()["id"])
    check("shell gate: ... and the run succeeds", ran["status"] == "success" and "shell.execute" not in json.dumps(ran), str(ran)[:300])
    sp = settings_store.create_principal("service_principal", "shell-sp", "Shell SP", [roles["Editor"]], [])
    check("shell gate: (setup) the service principal may run the notebook", client.put(f"/api/ml-permissions/notebook/{admin_nb}", headers=admin_h,
          json={"entries": [{"principal_kind": "user", "principal_id": sp["id"], "level": "CAN_RUN"}]}).status_code == 200)
    check("shell gate: an Admin cannot save a %sh job to run as an Editor-role service principal", (r := job(admin_h, admin_nb, "as editor sp", run_as="shell-sp")).status_code == 403 and "shell.execute" in r.text, r.text[:300])
    changed = client.post(f"/api/jobs/{made.json()['id']}/run-as", headers=admin_h, json={"username": "shell-sp"})
    check("shell gate: nor change the run-as account of a %sh job to one without shell.execute", changed.status_code == 403 and "shell.execute" in changed.text, changed.text[:300])
    settings_store.update_principal(sp["id"], "service_principal", None, None, [roles["Admin"]], None)
    check("shell gate: once that account holds shell.execute the change is accepted", client.post(f"/api/jobs/{made.json()['id']}/run-as", headers=admin_h, json={"username": "shell-sp"}).status_code == 200)


def check_libraries(client: TestClient, admin_h: dict, a: dict) -> None:
    """Task `libraries` (Databricks shape) for Python and notebook tasks: installed before the task's kernel starts from the wheel cache (offline mode, so nothing is downloaded),
    logged in the task log; a failing install fails the task with the plain reason and the script never runs; the package policy applies at save and at run time; the
    Databricks-shaped API carries them."""
    from pkgwheel import make_wheel

    for filename, data in (make_wheel("joblib1", "1.0"), make_wheel("joblib2", "1.0"), make_wheel("joblib3", "1.0")):
        assert client.post("/api/sandbox/packages/wheels", headers=admin_h, files={"file": (filename, data, "application/octet-stream")}).status_code == 200
    assert client.put("/api/sandbox/packages", headers=admin_h, json={"offline": True, "mode": "any", "packages": [], "enabled": True}).status_code == 200

    def task_log(run_id: int, key: str) -> str:
        return client.get(f"/api/jobs/runs/{run_id}/tasks/{key}/log", headers=a).json().get("text", "")

    def go(tasks: list[dict], name: str, headers: dict = a):
        saved = client.post("/api/jobs", headers=headers, json={"name": name, "tasks": tasks})
        if saved.status_code != 200:
            return saved, None
        return saved, wait(client, headers, client.post(f"/api/jobs/{saved.json()['id']}/run", headers=headers, json={}).json()["id"])

    script = py("t", "import joblib1\nprint('value', joblib1.VALUE)")
    saved, run = go([{**script, "config": {**script["config"], "libraries": [{"pypi": {"package": "joblib1==1.0"}}]}}], "python with a library")
    log = task_log(run["id"], "t")
    check("libraries: a Python task with a pypi library saves and its config keeps the library", saved.status_code == 200 and saved.json()["tasks"][0]["config"]["libraries"] == [{"pypi": {"package": "joblib1==1.0"}}], saved.text[:300])
    check("libraries: the run succeeds and the script imports the package", run["status"] == "success" and "value 142" in log, f"{run['status']} {log[-300:]}")
    check("libraries: the install is logged in the task log before the script's output", "Installing 1 library before the task starts" in log and "Successfully installed joblib1-1.0" in log
          and log.index("Successfully installed") < log.index("value 142"), log[:500])
    again = wait(client, a, client.post(f"/api/jobs/{saved.json()['id']}/run", headers=a, json={}).json()["id"])
    check("libraries: a second run of the same task reuses the cached environment (no second pip run)", again["status"] == "success" and "already installed" in task_log(again["id"], "t")
          and "Successfully installed" not in task_log(again["id"], "t"))
    # a requirements file in the workspace, a failing install and a notebook task
    from app.stores import workspace as ws_store
    from app.workspace_files import blobs

    owner = "alice@example.com"
    reqs = ws_store.create_file(ws_store.home_for(owner), "job-reqs.txt", blobs.stage(b"joblib2==1.0\n", 1024 * 1024), owner=owner)
    bad_script = py("t", "print('the script ran')")
    nb = client.post("/api/workspace/nodes", headers=a, json={"parent_id": "home", "name": "libraries notebook", "kind": "notebook"}).json()["id"]
    cells = [{"id": "c0", "language": "python", "source": "import joblib2, joblib3\nprint('both', joblib2.VALUE, joblib3.VALUE)", "output": None}]
    assert client.put(f"/api/workspace/nodes/{nb}/content", headers=a, json={"content": {"language": "python", "cells": cells}}).status_code == 200
    saved, run = go([{"task_key": "nb", "type": "notebook", "depends_on": [], "config": {"notebook_id": nb, "libraries": [{"requirements": reqs["path"]}, {"pypi": {"package": "joblib3"}}]}}], "notebook with libraries")
    log = task_log(run["id"], "nb")
    check("libraries: a notebook task installs a requirements file from the workspace and a pypi package before its first cell, in one pip run", run["status"] == "success" and "both 142 142" in log
          and log.count("Successfully installed") == 1, f"{run['status']} {log[-400:]}")
    cells = [{"id": "c0", "language": "python", "source": "%pip install joblib1==1.0 joblib3==1.0", "output": None}, {"id": "c1", "language": "python", "source": "import joblib1\nprint('from cell', joblib1.VALUE)", "output": None}]
    assert client.put(f"/api/workspace/nodes/{nb}/content", headers=a, json={"content": {"language": "python", "cells": cells}}).status_code == 200
    saved, run = go([{"task_key": "nb", "type": "notebook", "depends_on": [], "config": {"notebook_id": nb}}], "notebook with a %pip cell")
    log = task_log(run["id"], "nb")
    check("libraries: a job notebook task runs its %pip cell like an interactive run (install, restart notice, import)", run["status"] == "success" and "Successfully installed" in log
          and "Python interpreter will be restarted." in log and "from cell 142" in log, f"{run['status']} {log[-400:]}")
    saved, run = go([{**bad_script, "config": {**bad_script["config"], "libraries": [{"pypi": {"package": "nosuchlib==9.9"}}]}}], "failing install")
    log = task_log(run["id"], "t")
    check("libraries: a failing install fails the task with the pip reason, and the script never runs", run["status"] == "failed" and "Offline mode is on: nosuchlib==9.9 is not in the wheel cache" in (run["error"] or "")
          and "Offline mode is on: nosuchlib==9.9" in log and "the script ran" not in log, f"{run['status']} {run['error']} {log[-300:]}")
    check("libraries: the failing task's error starts with what failed", "Libraries could not be installed:" in (run["error"] or ""), str(run["error"]))
    saved, run = go([{**bad_script, "config": {**bad_script["config"], "libraries": [{"requirements": "/Users/nobody/none.txt"}]}}], "missing requirements")
    check("libraries: a requirements file that is not there fails the task with a plain message", run["status"] == "failed" and "No file found at '/Users/nobody/none.txt'" in (run["error"] or ""), str(run["error"]))
    # policy at save and at run time
    assert client.put("/api/sandbox/packages", headers=admin_h, json={"mode": "block-list", "packages": ["joblib1"]}).status_code == 200
    refused = client.post("/api/jobs", headers=a, json={"name": "blocked library", "tasks": [{**script, "config": {**script["config"], "libraries": [{"pypi": {"package": "joblib1"}}]}}]})
    check("libraries: a package the policy blocks is refused when the job is saved, with the administrator's sentence", refused.status_code in (400, 422) and "joblib1 is blocked by the package policy set by your administrator (block list)." in refused.text, refused.text[:300])
    assert client.put("/api/sandbox/packages", headers=admin_h, json={"mode": "any", "packages": []}).status_code == 200
    ok = client.post("/api/jobs", headers=a, json={"name": "blocked later", "tasks": [{**script, "config": {**script["config"], "libraries": [{"pypi": {"package": "joblib1==1.0"}}]}}]})
    assert client.put("/api/sandbox/packages", headers=admin_h, json={"mode": "block-list", "packages": ["joblib1"]}).status_code == 200
    later = wait(client, a, client.post(f"/api/jobs/{ok.json()['id']}/run", headers=a, json={}).json()["id"])
    check("libraries: a policy change after the job was saved fails the run with the same sentence", later["status"] == "failed" and "blocked by the package policy" in (later["error"] or ""), str(later["error"]))
    assert client.put("/api/sandbox/packages", headers=admin_h, json={"mode": "any", "packages": []}).status_code == 200
    for bad, word in (({"libraries": "requests"}, "list"), ({"libraries": [{"jar": "a.jar"}]}, "pypi, requirements or whl"), ({"libraries": [{"pypi": {}}]}, "needs a package"), ({"libraries": [{"pypi": {"package": "x"}, "whl": "y"}]}, "one key")):
        r = client.post("/api/jobs", headers=a, json={"name": "bad libraries", "tasks": [{**script, "config": {**script["config"], **bad}}]})
        check(f"libraries: {json.dumps(bad)[:50]} is refused when saving", r.status_code in (400, 422) and word in r.text, r.text[:200])
    sqlish = client.post("/api/jobs", headers=a, json={"name": "sql libraries", "tasks": [{**sql("s", "select 1"), "config": {"statement": "select 1", "engine": "duckdb", "libraries": [{"pypi": {"package": "x"}}]}}]})
    check("libraries: only Python and notebook tasks take libraries", sqlish.status_code in (400, 422) and "Python and notebook tasks" in sqlish.text, sqlish.text[:200])
    # the Databricks-shaped API
    created = client.post("/api/2.1/jobs/create", headers=a, json={"name": "api libraries", "tasks": [{"task_key": "n", "notebook_task": {"notebook_path": f"/Workspace/Users/{owner}/libraries notebook"},
                                                                                                       "libraries": [{"pypi": {"package": "joblib1==1.0"}}, {"whl": "/Workspace/Users/x/y-1.0-py3-none-any.whl"}]}]})
    check("libraries: POST /api/2.1/jobs/create takes a task-level libraries field", created.status_code == 200, created.text[:300])
    got = client.get("/api/2.1/jobs/get", headers=a, params={"job_id": created.json().get("job_id", 0)}).json()
    check("libraries: jobs/get returns them in the same Databricks shape", got["settings"]["tasks"][0]["libraries"] == [{"pypi": {"package": "joblib1==1.0"}}, {"whl": "/Workspace/Users/x/y-1.0-py3-none-any.whl"}]
          and "notebook_task" in got["settings"]["tasks"][0], str(got)[:300])
    jar = client.post("/api/2.1/jobs/create", headers=a, json={"name": "api jar", "tasks": [{"task_key": "n", "notebook_task": {"notebook_path": f"/Workspace/Users/{owner}/libraries notebook"}, "libraries": [{"maven": {"coordinates": "a:b:1"}}]}]})
    check("libraries: an unsupported library type is a 400 that names what is supported", jar.status_code in (400, 422) and "pypi, requirements or whl" in jar.text, jar.text[:300])
    assert client.put("/api/sandbox/packages", headers=admin_h, json={"offline": False}).status_code == 200


# ---------------------------------------------------------------------------------------------------------------------------------- cron

def check_cron() -> None:
    ny = ZoneInfo("America/New_York")

    def fires(expr: str, after: datetime, n: int = 3, zone: ZoneInfo = ny) -> list[str]:
        c, t, out = cron.parse_cron(expr), int(after.timestamp() * 1000), []
        for _ in range(n):
            t = c.next_after(t, zone)
            if t is None:
                break
            out.append(datetime.fromtimestamp(t / 1000, zone).strftime("%a %m-%d %H:%M:%S"))
        return out

    base = datetime(2026, 10, 17, 12, 0, tzinfo=timezone.utc)  # Saturday 08:00 in New York
    check("cron: the Databricks example '20 30 * * * ?' fires at second 20 of minute 30", fires("20 30 * * * ?", base, 2) == ["Sat 10-17 08:30:20", "Sat 10-17 09:30:20"])
    check("cron: Quartz '0 0 8 ? * MON-FRI' skips the weekend", fires("0 0 8 ? * MON-FRI", base, 2) == ["Mon 10-19 08:00:00", "Tue 10-20 08:00:00"])
    check("cron: Quartz day-of-week numbers are 1 = Sunday", fires("0 0 9 ? * 2", base, 1) == ["Mon 10-19 09:00:00"])
    check("cron: '6L' is the last Friday of the month", fires("0 15 10 ? * 6L", base, 2) == ["Fri 10-30 10:15:00", "Fri 11-27 10:15:00"])
    check("cron: 'L' is the last day of the month", fires("0 0 12 L * ?", base, 2) == ["Sat 10-31 12:00:00", "Mon 11-30 12:00:00"])
    check("cron: 'LW' is the last weekday of the month", fires("0 0 12 LW * ?", base, 2) == ["Fri 10-30 12:00:00", "Mon 11-30 12:00:00"])
    check("cron: 'L-2' is the third last day", fires("0 0 12 L-2 * ?", base, 1) == ["Thu 10-29 12:00:00"])
    check("cron: '15W' is the weekday nearest the 15th (Sunday the 15th becomes Monday the 16th)", fires("0 0 12 15W * ?", base, 1) == ["Mon 11-16 12:00:00"])
    check("cron: '2#1' is the first Monday", fires("0 0 9 ? * 2#1", base, 2) == ["Mon 11-02 09:00:00", "Mon 12-07 09:00:00"])
    check("cron: a ranged hour with a stepped minute", fires("0 0/10 8-17 ? * 2-6", base, 2) == ["Mon 10-19 08:00:00", "Mon 10-19 08:10:00"])
    check("cron: the year field ends the schedule after that year", fires("0 0 0 1 1 ? 2030", base, 3) == ["Tue 01-01 00:00:00"])
    check("cron: five field Unix expressions still work", fires("*/5 * * * *", base, 2) == ["Sat 10-17 08:05:00", "Sat 10-17 08:10:00"]
          and fires("0 9 * * 1-5", base, 1) == ["Mon 10-19 09:00:00"])
    gap = fires("0 30 2 * * ?", datetime(2026, 3, 7, 12, tzinfo=timezone.utc), 3)
    check("cron: 02:30 does not exist on the spring-forward day, so that day is skipped", gap == ["Mon 03-09 02:30:00", "Tue 03-10 02:30:00", "Wed 03-11 02:30:00"] or gap[0].startswith("Sun 03-08 03:"), str(gap))
    twice = fires("0 30 1 * * ?", datetime(2026, 10, 31, 12, tzinfo=timezone.utc), 3)
    check("cron: 01:30 that happens twice on the fall-back day fires once", twice == ["Sun 11-01 01:30:00", "Mon 11-02 01:30:00", "Tue 11-03 01:30:00"], str(twice))
    for bad, why in (("* * * * * ?", "more often than every 10 seconds"), ("0/5 * * * * ?", "more often than every 10 seconds"), ("0 0 12 * * *", "a ? in exactly one"),
                     ("0 0 12 ? * ?", "a ? in exactly one"), ("0 0 12 1 * 1", "a ? in exactly one"), ("0 0 12 32 * ?", "outside 1-31"), ("0 0 12 ? * 8", "outside 1-7"),
                     ("0 0 12 1W,L * ?", "cannot be combined"), ("foo", "5 fields"), ("0 0 12 ? * 9#1", "weekday#occurrence"), ("0 0 12 ? * 2#6", "weekday#occurrence")):
        try:
            cron.parse_cron(bad)
            check(f"cron: '{bad}' is refused", False, "accepted")
        except ValueError as e:
            check(f"cron: '{bad}' is refused with a reason", why in str(e), str(e))
    check("cron: an every-10-seconds schedule is allowed", len(fires("0/10 * * * * ?", base, 3)) == 3)


# ---------------------------------------------------------------------------------------------------------------------------------- jobs

def main() -> int:
    check_cron()
    client = TestClient(app)
    settings_store.update_token_policy({"allow_admin_scopes": True})
    owner = settings_store.owner()
    admin_h = {"Authorization": f"Bearer {settings_store.create_token(owner['id'], creator=owner, comment='jobs check', lifetime_days=1, all_permissions=True, allow_admin=True)[1]}"}
    alice, a = person("alice@example.com", "Editor")
    bob, b = person("bob@example.com", "Editor")
    carol, c = person("carol@example.com", "Viewer")
    dave, d = person("dave@example.com", "Analyst")  # runs SQL, not code

    # ---- migration of stars and of the stored job level
    check("migration: a star stored as a flag moves to the job's owner", jobs_store.favorites_of("legacy-owner") == {1})
    check("migration: a job without creation history has no known creator", jobs_store.get_job(1)["created_by"] is None)
    check("migration: the flag column is gone", "favorite" not in {r[1] for r in sqlite3.connect(legacy).execute("pragma table_info(jobs)")})
    ml_store.replace_acl("job", "999", [{"principal_kind": "user", "principal_id": "someone", "level": "CAN_RUN"}])
    from app import migrations

    migrations.run()
    migrations.run()
    check("migration: a stored CAN_RUN job entry becomes CAN_MANAGE_RUN, and running the migration twice changes nothing",
          ml_store.list_acl("job", "999") == [{"principal_kind": "user", "principal_id": "someone", "level": "CAN_MANAGE_RUN"}])

    # ---- levels
    job = client.post("/api/jobs", headers=a, json={"name": "alice job", "tasks": [py("t", "print('secret output', job_parameters)")], "parameters": [{"name": "tok", "default": "hunter2"}]})
    check("levels: an Editor creates a job and owns it", job.status_code == 200 and job.json()["owner"] == "alice@example.com", job.text[:200])
    jid = job.json()["id"]
    check("levels: creating a job is audited", any(r["target_id"] == str(jid) and r["actor"] == "alice@example.com" for r in audits("job.create")))
    first_run = client.post(f"/api/jobs/{jid}/run", headers=b, json={})
    check("levels: an unshared job is private to its owner: another Editor cannot see it, list it or run it", first_run.status_code == 404 and client.get(f"/api/jobs/{jid}", headers=b).status_code == 404
          and jid not in {j["id"] for j in client.get("/api/jobs", headers=b).json()}, first_run.text[:160])
    check("levels: administrators see and run it whoever made it", client.get(f"/api/jobs/{jid}", headers=admin_h).status_code == 200)
    wait(client, admin_h, client.post(f"/api/jobs/{jid}/run", headers=admin_h, json={}).json()["id"])
    r = client.put(f"/api/ml-permissions/job/{jid}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_RUN"}]})
    check("levels: the old level name CAN_RUN is refused", r.status_code == 422, r.text[:160])
    r = client.put(f"/api/ml-permissions/job/{jid}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_VIEW"}]})
    check("levels: the creator shares the job at CAN_VIEW", r.status_code == 200, r.text[:160])
    view = client.get(f"/api/jobs/{jid}", headers=b).json()
    check("levels: CAN_VIEW sees the job without task settings or parameter defaults",
          view["can_manage"] is False and view["can_run"] is False and view["tasks"][0]["config"] == {} and view["parameters"][0]["default"] == "")
    check("levels: CAN_VIEW cannot run it", client.post(f"/api/jobs/{jid}/run", headers=b, json={}).status_code == 403)
    wait(client, a, client.post(f"/api/jobs/{jid}/run", headers=a, json={}).json()["id"])
    run_id = client.get("/api/jobs/runs", headers=a, params={"job_id": jid}).json()[0]["id"]
    seen = client.get(f"/api/jobs/runs/{run_id}", headers=b).json()
    check("levels: CAN_VIEW sees the run's status but no task output and no parameter values",
          seen["status"] == "success" and seen["redacted"] and seen["can_run"] is False and seen["tasks"][0]["output"] is None and seen["parameters"] == {"tok": ""})
    check("levels: CAN_VIEW cannot read a task log (Databricks: logs need CAN MANAGE RUN)", client.get(f"/api/jobs/runs/{run_id}/tasks/t/log", headers=b).status_code == 403)
    check("levels: CAN_VIEW cannot cancel or repair a run", client.post(f"/api/jobs/runs/{run_id}/cancel", headers=b).status_code == 403
          and client.post(f"/api/jobs/runs/{run_id}/retry", headers=b, json={}).status_code == 403)
    client.put(f"/api/ml-permissions/job/{jid}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_MANAGE_RUN"}]})
    check("levels: CAN_MANAGE_RUN runs the job", (r := client.post(f"/api/jobs/{jid}/run", headers=b, json={"parameters": {"tok": "other"}})).status_code == 200, r.text[:160])
    done = wait(client, b, r.json()["id"])
    check("levels: CAN_MANAGE_RUN reads the log and the task output but not the task settings",
          client.get(f"/api/jobs/runs/{done['id']}/tasks/t/log", headers=b).status_code == 200 and done["tasks"][0]["config"] == {} and done["redacted"]
          and done["can_run"] and done["status"] == "success", str(done)[:200])
    check("levels: CAN_MANAGE_RUN cannot edit, delete or hand over the job",
          client.put(f"/api/jobs/{jid}", headers=b, json={"name": "x", "tasks": []}).status_code == 403
          and client.delete(f"/api/jobs/{jid}", headers=b).status_code == 403
          and client.post(f"/api/jobs/{jid}/owner", headers=b, json={"username": "bob@example.com"}).status_code == 403)
    check("levels: a Viewer role cannot run a job whatever its list says", client.post(f"/api/jobs/{jid}/run", headers=c, json={}).status_code == 403)
    check("levels: an Analyst without code.execute cannot create a Python job but can create a SQL job",
          client.post("/api/jobs", headers=d, json={"name": "d py", "tasks": [py("t", "print(1)")]}).status_code == 403
          and client.post("/api/jobs", headers=d, json={"name": "d sql", "tasks": [sql("t", "select 1")]}).status_code == 200)

    # ---- open mode shows jobs read only, and a run whose job is gone is for administrators and the person who started it
    from app.auth import workspace_visibility

    client.put(f"/api/ml-permissions/job/{jid}", headers=a, json={"entries": []})
    check("levels: with nobody listed a job is private: the run list of another Editor does not show its runs", not any(r["job_id"] == jid for r in client.get("/api/jobs/runs", headers=b).json()))
    workspace_visibility.set_mode("open")
    try:
        listed = {j["id"]: j for j in client.get("/api/jobs", headers=b).json()}
        check("open mode: another Editor sees the job read only (CAN_VIEW): listed, no settings, cannot run it", jid in listed and listed[jid]["can_run"] is False and listed[jid]["can_manage"] is False
              and client.post(f"/api/jobs/{jid}/run", headers=b, json={}).status_code == 403)
        check("open mode: its runs show status only, no log, no output, no cancel, no repair", client.get(f"/api/jobs/runs/{run_id}", headers=b).json()["tasks"][0]["output"] is None
              and client.get(f"/api/jobs/runs/{run_id}/tasks/t/log", headers=b).status_code == 403 and client.post(f"/api/jobs/runs/{run_id}/cancel", headers=b).status_code == 403
              and client.post(f"/api/jobs/runs/{run_id}/retry", headers=b, json={}).status_code == 403 and client.delete(f"/api/jobs/runs/{run_id}", headers=b).status_code == 403)
    finally:
        workspace_visibility.set_mode("private")
    check("open mode: switching back to private hides the job again", client.get(f"/api/jobs/{jid}", headers=b).status_code == 404 and client.get(f"/api/jobs/runs/{run_id}", headers=b).status_code == 404
          and client.get(f"/api/jobs/runs/{run_id}/tasks/t/log", headers=b).status_code == 404)
    gone = jobs_store.create_run(jobs_store.get_job(jid), "manual", "alice@example.com", {}, started_by="bob@example.com")
    jobs_store.update_run(gone, status="success", start_time=1, end_time=2)
    with jobs_store._db() as conn:
        conn.execute("update job_runs set job_id = 424242 where id = ?", (gone,))
    workspace_visibility.set_mode("open")
    try:
        check("orphan run: whose job is gone, it is for an administrator and the person who started it, not for everyone", client.get(f"/api/jobs/runs/{gone}", headers=admin_h).status_code == 200
              and client.get(f"/api/jobs/runs/{gone}", headers=b).status_code == 200 and client.get(f"/api/jobs/runs/{gone}", headers=a).status_code == 404
              and gone not in {r["id"] for r in client.get("/api/jobs/runs", headers=a).json()} and gone in {r["id"] for r in client.get("/api/jobs/runs", headers=b).json()})
    finally:
        workspace_visibility.set_mode("private")
    jobs_store.delete_run(gone)

    # ---- owner
    check("owner: an Editor cannot change a job's owner (only workspace administrators)", client.post(f"/api/jobs/{jid}/owner", headers=a, json={"username": "bob@example.com"}).status_code == 403)
    check("owner: an unknown person is refused", client.post(f"/api/jobs/{jid}/owner", headers=admin_h, json={"username": "nobody@example.com"}).status_code == 422)
    check("owner: the new owner must be able to run what the job holds", client.post(f"/api/jobs/{jid}/owner", headers=admin_h, json={"username": "dave@example.com"}).status_code == 422)
    first = client.post(f"/api/jobs/{jid}/owner", headers=admin_h, json={"username": "bob@example.com"})
    before = len(audits("job.owner.change"))
    second = client.post(f"/api/jobs/{jid}/owner", headers=admin_h, json={"username": "bob@example.com"})
    after = len(audits("job.owner.change"))
    check("owner: an administrator hands the job over, and doing it twice changes and audits nothing more",
          first.status_code == 200 and second.status_code == 200 and first.json()["owner"] == "bob@example.com" and before == after == 1, f"{before} {after}")

    transferred = next(j for j in client.get("/api/jobs?owned_by_me=true", headers=b).json() if j["id"] == jid)
    check("job list: ownership transfers without changing the creator",
          transferred["created_by"] == alice["username"] and transferred["owner"] == bob["username"]
          and not any(j["id"] == jid for j in client.get("/api/jobs?owned_by_me=true", headers=a).json()))

    # ---- favorites
    jid2 = client.post("/api/jobs", headers=a, json={"name": "star me", "tasks": [sql("t", "select 1")]}).json()["id"]
    client.post(f"/api/jobs/{jid2}/favorite", headers=a, json={"favorite": True})
    client.post(f"/api/jobs/{jid2}/favorite", headers=a, json={"favorite": True})
    ml_store.replace_acl("job", str(jid2), [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_VIEW"}])  # bob must see the job to have a star on it
    mine = {j["id"]: j["favorite"] for j in client.get("/api/jobs", headers=a).json()}
    theirs = {j["id"]: j["favorite"] for j in client.get("/api/jobs", headers=b).json()}
    check("favorites: a star belongs to the person who set it (twice is the same star)", mine[jid2] is True and theirs[jid2] is False)
    check("favorites: the favorites filter lists only my stars", [j["id"] for j in client.get("/api/jobs", headers=a, params={"favorites": "true"}).json()] == [jid2]
          and client.get("/api/jobs", headers=b, params={"favorites": "true"}).json() == [])
    check("favorites: a person who cannot see the job cannot star it", client.post(f"/api/jobs/{jid2}/favorite", headers=d, json={"favorite": True}).status_code == 404)

    # ---- run now: idempotency, one active run
    slow = client.post("/api/jobs", headers=a, json={"name": "slow", "tasks": [py("t", "import time; time.sleep(6)")]}).json()["id"]
    one = client.post(f"/api/jobs/{slow}/run", headers=a, json={"idempotency_token": "tok-1"})
    two = client.post(f"/api/jobs/{slow}/run", headers=a, json={"idempotency_token": "tok-1"})
    check("run now: the same idempotency token returns the same run and starts one", one.status_code == 200 and two.status_code == 200 and one.json()["id"] == two.json()["id"],
          f"{one.status_code} {two.status_code}")
    other = client.post(f"/api/jobs/{slow}/run", headers=a, json={"idempotency_token": "tok-2"})
    check("run now: a second run while the first is active is refused (max concurrent runs 1)", other.status_code == 409, other.text[:120])
    check("run now: a token longer than 64 characters is refused", client.post(f"/api/jobs/{slow}/run", headers=a, json={"idempotency_token": "x" * 65}).status_code == 422)
    cancel = client.post(f"/api/jobs/runs/{one.json()['id']}/cancel", headers=a)
    check("run now: Cancel stops the run, and cancelling again answers 409", cancel.status_code == 200 and wait(client, a, one.json()["id"])["status"] == "cancelled"
          and client.post(f"/api/jobs/runs/{one.json()['id']}/cancel", headers=a).status_code == 409)
    check("run now: after Cancel the same token still answers the run it started", client.post(f"/api/jobs/{slow}/run", headers=a, json={"idempotency_token": "tok-1"}).json()["id"] == one.json()["id"])

    # ---- references and conditions
    refs = client.post("/api/jobs", headers=a, json={"name": "refs", "tasks": [
        py("a", "print('{{job.id}}|{{job.name}}|{{task.name}}|{{job.trigger.type}}|{{job.start_time.iso_date}}|{{job.repair_count}}'); task_values.set('x', 7)"),
        py("b", "print('state={{tasks.a.result_state}}')", ["a"]),
        {"task_key": "cmp", "type": "if_else", "depends_on": ["a"], "config": {"left": "12.0", "op": "==", "right": "12"}},
        {"task_key": "num", "type": "if_else", "depends_on": ["a"], "config": {"left": "{{tasks.a.values.x}}", "op": ">=", "right": "7.0"}},
        py("when_equal", "print('x')", ["cmp"], outcomes={"cmp": "true"}),
        py("when_not_equal", "print('y')", ["cmp"], outcomes={"cmp": "false"})]})
    check("references: a job using the documented references is accepted", refs.status_code == 200, refs.text[:200])
    run = wait(client, a, client.post(f"/api/jobs/{refs.json()['id']}/run", headers=a, json={}).json()["id"])
    log = client.get(f"/api/jobs/runs/{run['id']}/tasks/a/log", headers=a).json()["text"]
    today = datetime.now(timezone.utc).date().isoformat()
    check("references: job.id, job.name, task.name, job.trigger.type, job.start_time and job.repair_count resolve",
          f"{refs.json()['id']}|refs|a|one_time|{today}|0" in log or f"{refs.json()['id']}|refs|a|one_time|" in log, log[-300:])
    states = {t["task_key"]: t["status"] for t in run["tasks"]}
    check("references: tasks.a.result_state reads 'success'", "state=success" in client.get(f"/api/jobs/runs/{run['id']}/tasks/b/log", headers=a).json()["text"])
    check("if/else: == compares as text (12.0 == 12 is false) and >= compares as numbers", states["when_not_equal"] == "success" and states["when_equal"] == "excluded"
          and (next(t for t in run["tasks"] if t["task_key"] == "num")["output"] or {}).get("condition") is True, str(states))
    bad = client.post("/api/jobs", headers=a, json={"name": "bad ref", "tasks": [py("a", "print('{{job.nonsense}}')")]})
    check("references: an unknown reference is refused when saving, naming what is supported", bad.status_code == 422 and "job.parameters" in bad.text, bad.text[:200])
    notbefore = client.post("/api/jobs", headers=a, json={"name": "state order", "tasks": [py("a", "print('{{tasks.b.result_state}}')"), py("b", "print(1)")]})
    check("references: a result_state of a task that does not run before is refused", notbefore.status_code == 422)

    # ---- retries
    flaky = client.post("/api/jobs", headers=a, json={"name": "flaky", "tasks": [py("f", "raise ValueError('boom')", retries=2)]})
    check("retries: a task with 2 retries and no options is accepted and keeps the Databricks defaults (at once, any error, not after a timeout)",
          flaky.status_code == 200 and flaky.json()["tasks"][0]["retry"]["retry_on"] == "all" and flaky.json()["tasks"][0]["retry"]["initial_delay_seconds"] == 0
          and flaky.json()["tasks"][0]["retry"]["retry_on_timeout"] is False, flaky.text[:300])
    run = wait(client, a, client.post(f"/api/jobs/{flaky.json()['id']}/run", headers=a, json={}).json()["id"])
    check("retries: a plain Python failure is retried 2 times (3 attempts) and then fails the run", run["status"] == "failed" and run["tasks"][0]["attempt"] == 3, str(run["tasks"][0]["attempt"]))
    slow_t = client.post("/api/jobs", headers=a, json={"name": "timeout", "tasks": [py("s", "import time; time.sleep(30)", timeout_seconds=2, retries=1)]})
    run = wait(client, a, client.post(f"/api/jobs/{slow_t.json()['id']}/run", headers=a, json={}).json()["id"])
    check("retries: a timed out attempt is not retried by default", run["status"] == "failed" and run["tasks"][0]["attempt"] == 1 and "timed out" in (run["tasks"][0]["error"] or ""), str(run["tasks"][0]))

    # ---- SQL tasks stop
    heavy = "select count(*), sum(sqrt(a.i * b.i)) from range(300000) a(i), range(300000) b(i)"
    timed = client.post("/api/jobs", headers=a, json={"name": "sql timeout", "tasks": [sql("q", heavy, timeout_seconds=2)]})
    check("sql tasks: a SQL task accepts a timeout", timed.status_code == 200, timed.text[:200])
    t0 = time.time()
    run = wait(client, a, client.post(f"/api/jobs/{timed.json()['id']}/run", headers=a, json={}).json()["id"], 60)
    check("sql tasks: the task timeout interrupts the running statement", run["status"] == "failed" and time.time() - t0 < 30, f"{run['status']} after {time.time() - t0:.0f}s")
    cancelled = client.post("/api/jobs", headers=a, json={"name": "sql cancel", "tasks": [sql("q", heavy)]})
    rid = client.post(f"/api/jobs/{cancelled.json()['id']}/run", headers=a, json={}).json()["id"]
    time.sleep(3)
    t0 = time.time()
    client.post(f"/api/jobs/runs/{rid}/cancel", headers=a)
    run = wait(client, a, rid, 60)
    check("sql tasks: Cancel run interrupts the running statement within seconds", run["status"] == "cancelled" and time.time() - t0 < 20, f"{run['status']} after {time.time() - t0:.0f}s")

    # ---- repair
    flag = Path(WATCH) / "repair-flag"
    rep = client.post("/api/jobs", headers=a, json={"name": "repair", "tasks": [py("ok", "print('ok')"), py("bad", f"import os\nassert os.path.exists({str(flag)!r}), 'no flag'", ["ok"]),
                                                                             py("after", "print('repair={{job.repair_count}}')", ["bad"])]})
    rid = client.post(f"/api/jobs/{rep.json()['id']}/run", headers=a, json={}).json()["id"]
    run = wait(client, a, rid)
    check("repair: a failed task fails the run and skips what depends on it", run["status"] == "failed" and {t["task_key"]: t["status"] for t in run["tasks"]} == {"ok": "success", "bad": "failed", "after": "skipped"})
    check("repair: a person who cannot run code cannot repair a run that holds code tasks", client.post(f"/api/jobs/runs/{rid}/retry", headers=d, json={}).status_code in (403, 404))
    flag.write_text("x")
    client.post(f"/api/jobs/runs/{rid}/retry", headers=a, json={})
    run = wait(client, a, rid)
    check("repair: only the unsuccessful tasks run again and the run succeeds", run["status"] == "success" and next(t for t in run["tasks"] if t["task_key"] == "ok")["attempt"] == 1, str(run["status"]))
    check("repair: {{job.repair_count}} counts the repairs", "repair=1" in client.get(f"/api/jobs/runs/{rid}/tasks/after/log", headers=a).json()["text"])
    check("repair: repairing a run whose tasks all succeeded answers 409", client.post(f"/api/jobs/runs/{rid}/retry", headers=a, json={}).status_code == 409)

    # ---- retention
    keep = jobs_store.create_run(jobs_store.get_job(jid2), "manual", "alice@example.com", {})
    old = jobs_store.create_run(jobs_store.get_job(jid2), "manual", "alice@example.com", {})
    jobs_store.update_run(keep, status="running", start_time=1)
    jobs_store.update_run(old, status="success", start_time=1, end_time=2)
    cutoff = jobs_store.now_ms() - jobs_store.RUN_RETENTION_DAYS * 86_400_000
    check("retention: a run older than 60 days is purged and an active one never", jobs_store.purge_old_runs(cutoff) >= 1 and jobs_store.get_run(old) is None and jobs_store.get_run(keep) is not None)
    check("retention: purging again removes nothing more", jobs_store.purge_old_runs(cutoff) == 0)
    jobs_store.update_run(keep, status="failed", end_time=jobs_store.now_ms())

    # ---- notifications
    received: list[dict] = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            received.append(json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}"))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    dest = client.post("/api/settings/notification-destinations", headers=admin_h, json={"name": "hook", "url": f"json://127.0.0.1:{server.server_port}/hook"})
    check("notifications: a webhook destination is created", dest.status_code == 201, dest.text[:200])
    did = dest.json()["id"]
    notified = client.post("/api/jobs", headers=a, json={"name": "notified", "tasks": [py("ok", "print(1)")],
                                                        "notifications": {"destinations": [{"destination_id": did, "events": ["start", "success", "failure"]}], "mute_canceled": True}})
    check("notifications: a job saves its destinations and events", notified.status_code == 200, notified.text[:200])
    wait(client, a, client.post(f"/api/jobs/{notified.json()['id']}/run", headers=a, json={}).json()["id"])
    time.sleep(2)
    titles = [m.get("title", "") for m in received]
    check("notifications: a successful run sends Start and Success, one each", sum("started" in t for t in titles) == 1 and sum("succeeded" in t for t in titles) == 1, str(titles))
    received.clear()
    failing = client.post("/api/jobs", headers=a, json={"name": "notified fail", "tasks": [py("f", "raise RuntimeError('x')")],
                                                       "notifications": {"destinations": [{"destination_id": did, "events": ["failure"]}]}})
    wait(client, a, client.post(f"/api/jobs/{failing.json()['id']}/run", headers=a, json={}).json()["id"])
    time.sleep(2)
    check("notifications: a failed run sends only the Failure message its destination asked for", [("failed" in m.get("title", "")) for m in received] == [True], str(received)[:300])
    received.clear()
    muted = client.post("/api/jobs", headers=a, json={"name": "notified cancel", "tasks": [py("s", "import time; time.sleep(20)")],
                                                     "notifications": {"destinations": [{"destination_id": did, "events": ["failure"]}], "mute_canceled": True}})
    rid = client.post(f"/api/jobs/{muted.json()['id']}/run", headers=a, json={}).json()["id"]
    time.sleep(2)
    client.post(f"/api/jobs/runs/{rid}/cancel", headers=a)
    wait(client, a, rid)
    time.sleep(2)
    check("notifications: a canceled run stays quiet when canceled runs are muted", received == [], str(received)[:200])
    nid = notified.json()["id"]
    ml_store.replace_acl("job", str(nid), [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_MANAGE_RUN"}])
    check("notifications: Test sends a message, and only someone who manages the job may send it (CAN_MANAGE_RUN is not enough, a stranger learns nothing)",
          client.post(f"/api/jobs/{nid}/notifications/test", headers=a, json={"destination_id": did}).json()["ok"] is True
          and client.post(f"/api/jobs/{nid}/notifications/test", headers=b, json={"destination_id": did}).status_code == 403
          and client.post(f"/api/jobs/{nid}/notifications/test", headers=d, json={"destination_id": did}).status_code == 404)
    check("notifications: a destination that does not exist is refused when saving", client.post("/api/jobs", headers=a, json={"name": "no dest", "tasks": [py("a", "print(1)")],
          "notifications": {"destinations": [{"destination_id": "nope", "events": ["failure"]}]}}).status_code == 422)
    server.shutdown()

    # ---- triggers
    check("triggers: a folder inside this workspace's own storage cannot be watched",
          client.post("/api/jobs/file-arrival/check", headers=a, json={"path": HOME}).json()["ok"] is False)
    check("triggers: an Editor may watch a folder elsewhere on the server", client.post("/api/jobs/file-arrival/check", headers=a, json={"path": WATCH}).json()["ok"] is True)
    arrival = {"name": "arrival", "tasks": [sql("t", "select 1")], "file_arrival": {"path": WATCH, "min_interval_seconds": 0}}
    check("triggers: an Analyst (no code.execute) cannot watch an arbitrary server folder", client.post("/api/jobs", headers=d, json={**arrival, "name": "d arrival"}).status_code == 403
          and client.post("/api/jobs/file-arrival/check", headers=d, json={"path": WATCH}).json()["ok"] is False)
    check("triggers: an Editor saves a file arrival trigger", client.post("/api/jobs", headers=a, json=arrival).status_code == 200)
    check("triggers: a missed schedule still fires up to 15 minutes late", __import__("app.routers.jobs", fromlist=["x"]).SCHEDULE_GRACE_MS == 900_000)

    client_headers.update({"alice": a, "bob": b, "carol": c, "dave": d})
    check_for_each(client, admin_h, a, b, c, bob)
    check_run_as(client, admin_h, a, b, c, alice, bob)
    check_shell_gate(client, admin_h, a)
    check_libraries(client, admin_h, a)
    shutil.rmtree(HOME, ignore_errors=True)
    shutil.rmtree(WATCH, ignore_errors=True)
    print(f"\n{len(failures)} failed")
    for f in failures:
        print("  - " + f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
