#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the shared retry policy (`app/retry.py`) and its use by job tasks and ingestion pipelines. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_retry.py

Runs the real ingestion runner in-process against a throwaway LAKEHOUSE_HOME (no workspace data is touched). It checks that:

  policy        delays are fixed or exponential, capped, and stay inside the jitter bounds; temporary errors are retried, validation, syntax,
                permission and cancel errors are not (unless "retry on all errors" is set, and a cancel is never retried); a wait ends at once
                when its cancel event is set
  jobs          tasks saved before policies keep their count and their old behavior (at once, every error), task runs carry the policy, a task
                without retries takes the job default and a run freezes it
  exactly once  a folder pipeline whose first attempt fails after dlt extracted the files (its incremental state already moved forward) loads
                every row once, no file is skipped or read twice by the runs that follow, and the history lists both attempts
  no retry      a non-retryable error and a partial load stop after one attempt
  notices       the failure notification is sent once, after the attempts are used up, and "notify on each retry" adds one per retry
  rest          a REST source that answers 503 until its own connection retries give up fails the first attempt, the second reads all five rows once;
                an answer of 401 is never retried
  cancel        a run that waits for a retry ends 'cancelled' at once when it is cancelled
  api           retry settings out of range, not numbers or NaN are refused with 422 (NaN used to make the refusal itself a 500); a job and its
                default policy save and read back the same; a pipeline that is created, changed, deleted or run is audited as the signed-in person,
                never as "me"
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-retry-")
SRC = tempfile.mkdtemp(prefix="lh-retry-src-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "disabled"
os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = "127.0.0.1"  # the REST check talks to a server on this machine
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import notify, retry  # noqa: E402
from app.engines import get_engine  # noqa: E402
from app.ingest import models, runner, sink  # noqa: E402
from app.ingest.errors import IngestError, PartialLoad  # noqa: E402
from app.stores import ingest as store  # noqa: E402
from app.stores import jobs as jobs_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        failures.append(name)


def policy_checks() -> None:
    p = retry.RetryPolicy(max_attempts=5, initial_delay_seconds=30, backoff_multiplier=2, max_delay_seconds=100, jitter=False)
    check("policy: exponential delays are capped", [retry.delay_for(p, n) for n in (1, 2, 3, 4)] == [30, 60, 100, 100])
    check("policy: fixed delay", [retry.delay_for(retry.RetryPolicy(initial_delay_seconds=10, backoff_multiplier=1, jitter=False), n) for n in (1, 2, 3)] == [10, 10, 10])
    j = p.model_copy(update={"jitter": True})
    seen = [retry.delay_for(j, 1) for _ in range(300)]
    lo, hi = retry.delay_bounds(j, 1)
    check("policy: jitter stays inside its bounds and varies", all(lo <= s <= hi for s in seen) and len(set(seen)) > 100 and (lo, hi) == (22.5, 37.5))
    check("policy: jitter never passes the maximum delay", retry.delay_bounds(j, 4)[1] == 100)
    for text, kind in {
        "Request failed: 503 Server Error: Service Unavailable for url: http://x": "transient",
        "Invalid Input Error: connection reset by peer": "transient",
        "Warehouse busy: waited 120s; try again when it finishes.": "transient",
        "database is locked": "transient",
        "429 Too Many Requests": "transient",
        "Read timed out. (read timeout=60)": "transient",
        "warehouse is starting": "transient",
        "serverless cold start in progress": "transient",
        "Catalog Error: Table with name x does not exist": "syntax",
        "Parser Error: syntax error at or near": "syntax",
        "Permission denied for table sales": "permission",
        "Denied by a data policy": "permission",
        "403 Forbidden": "permission",
        "Merge key id is not a column; 422": "validation",
        "exit code 1": "unknown",
    }.items():
        check(f"classify: {text[:50]!r} is {kind}", retry.classify(text) == kind)
    check("classify: an HTTP 500 on the exception beats a neutral message", retry.classify(_http_error(500, "boom")) == "transient")
    check("classify: an HTTP 403 on the exception is never retried", retry.classify(_http_error(403, "Request failed")) == "permission")
    check("classify: the cause of a wrapper is judged", retry.classify(_wrapped(ConnectionError("net down"))) == "transient")
    t = retry.RetryPolicy(max_attempts=3)
    check("decide: transient error is retried", retry.decide(t, 1, "connection reset").retry)
    check("decide: attempts used up", not retry.decide(t, 3, "connection reset").retry and retry.decide(t, 3, "connection reset").note == "Attempts exhausted")
    check("decide: syntax error is not retried", not retry.decide(t, 1, "Parser Error: syntax error").retry)
    check("decide: an unrecognised error is not retried by default", not retry.decide(t, 1, "exit code 1").retry)
    a = t.model_copy(update={"retry_on": "all"})
    check("decide: retry on all errors retries an unrecognised and a syntax error", retry.decide(a, 1, "exit code 1").retry and retry.decide(a, 1, "Parser Error: syntax error").retry)
    check("decide: a cancel is never retried, even on all errors", not retry.decide(a, 1, "x", cancelled=True).retry)
    check("decide: the word cancel in a table name is not a cancel", retry.decide(a, 1, "Constraint Error: NOT NULL constraint failed: cancel_me.extra").retry)
    check("decide: a timeout is retried unless switched off", retry.decide(t, 1, "x", timed_out=True).retry
          and not retry.decide(t.model_copy(update={"retry_on_timeout": False}), 1, "x", timed_out=True).retry)
    ev = threading.Event()
    threading.Timer(0.2, ev.set).start()
    began = time.monotonic()
    done = retry.wait(ev, 60)
    check("wait: a set cancel event ends a 60 s backoff at once", not done and time.monotonic() - began < 2)
    check("wait: an elapsed backoff returns True", retry.wait(threading.Event(), 0.05))


def _http_error(status: int, text: str) -> Exception:
    class Response:
        status_code = status

    e = RuntimeError(text)
    e.response = Response()  # type: ignore[attr-defined]
    return e


def _wrapped(cause: Exception) -> Exception:
    try:
        try:
            raise cause
        except Exception as inner:
            raise IngestError("Request failed") from inner
    except IngestError as e:
        return e


def make_pipeline(name: str, policy: dict, notify_on_retry: bool = False) -> dict:
    (Path(SRC) / name).mkdir()  # every pipeline reads its own folder
    source = models.parse_source("folder", {"location": str(Path(SRC) / name), "glob": "*.csv", "format": "csv", "incremental": True})
    target = models.parse_target({"engine": "duckdb", "schema_name": "main", "table": name, "mode": "append"}, "folder")
    return store.create_pipeline(name, "folder", source, target, None, None, models.parse_retry(policy), notify_on_retry, created_by="owner")


def run_once(pid: int) -> dict:
    run = store.start_run(pid, "manual")
    runner._execute(pid, run["id"], threading.Event())
    return store.get_run(run["id"])


def rows(table: str) -> list[int]:
    return sorted(r[0] for r in get_engine("duckdb").execute(f'select id from main."{table}"').rows)


def write_csv(folder: str, name: str, ids: range) -> None:
    (Path(SRC) / folder / name).write_text("id,v\n" + "".join(f"{i},x{i}\n" for i in ids))


def ingestion_checks() -> None:
    events: list[tuple[str, dict]] = []
    real_emit, real_load = notify.emit, sink.load
    notify.emit = lambda event, payload, *a, **k: events.append((event, payload))  # type: ignore[assignment]
    fast = {"max_attempts": 3, "initial_delay_seconds": 0, "backoff_multiplier": 1, "max_delay_seconds": 0, "jitter": False}
    try:
        # ---- exactly once across a failed first attempt
        p = make_pipeline("flaky_files", fast, notify_on_retry=True)
        write_csv("flaky_files", "a.csv", range(1, 4))
        calls = {"n": 0}

        def flaky_load(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise IngestError("duckdb: connection reset by peer")  # after dlt extracted a.csv: its incremental state has already moved on
            return real_load(*args, **kwargs)

        sink.load = flaky_load
        run = run_once(p["id"])
        check("exactly once: the run succeeds on the second attempt", run["status"] == "success" and calls["n"] == 2)
        check("exactly once: both attempts are in the history, the first with its error",
              [a["status"] for a in run["attempts"]] == ["failed", "success"] and "connection reset" in run["attempts"][0]["error"] and run["attempts"][0]["retry_at"])
        check("exactly once: the file's rows are loaded once, none skipped", rows("flaky_files") == [1, 2, 3])
        check("exactly once: the run reports the files it read", run["files"] and run["rows_loaded"] == 3)
        sink.load = real_load
        write_csv("flaky_files", "b.csv", range(4, 6))
        again = run_once(p["id"])
        check("exactly once: a later run loads only the new file", again["status"] == "success" and again["rows_loaded"] == 2 and rows("flaky_files") == [1, 2, 3, 4, 5])
        check("exactly once: a run with nothing new loads nothing", run_once(p["id"])["rows_loaded"] == 0 and rows("flaky_files") == [1, 2, 3, 4, 5])
        check("notices: a retry notified, the final failure notice was not sent for a run that recovered",
              [e for e, _ in events if e == "ingestion.retrying"] == ["ingestion.retrying"] and not [e for e, pl in events if e == "ingestion.finished" and pl["kind"] == "failure"])

        # ---- the attempts run out: one failure notice, after the last attempt
        events.clear()
        q = make_pipeline("always_down", fast, notify_on_retry=False)
        write_csv("always_down", "c.csv", range(1, 3))
        sink.load = lambda *a, **k: (_ for _ in ()).throw(IngestError("duckdb: connection reset by peer"))
        run = run_once(q["id"])
        failure_notices = [e for e, pl in events if e == "ingestion.finished"]
        check("exhausted: three attempts, then failed", run["status"] == "failed" and len(run["attempts"]) == 3 and run["attempts"][-1]["retry_note"] == "Attempts exhausted")
        check("exhausted: exactly one failure notice and no retry notices", failure_notices == ["ingestion.finished"] and not [e for e, _ in events if e == "ingestion.retrying"])
        sink.load = real_load
        recovered = run_once(q["id"])
        check("exhausted: the state was restored every time, so the next run loads the files once", recovered["status"] == "success" and rows("always_down") == [1, 2])

        # ---- errors that must not be retried
        for label, error in (("syntax error", IngestError("duckdb: Parser Error: syntax error at or near")), ("permission error", IngestError("duckdb: Permission denied for table t")),
                             ("partial load", PartialLoad("duckdb: connection reset by peer. Already loaded: t"))):
            pipeline_name = "no_retry_" + label.replace(" ", "_")
            r = make_pipeline(pipeline_name, {**fast, "retry_on": "all" if label == "partial load" else "transient"})
            write_csv(pipeline_name, "d.csv", range(1, 2))
            sink.load = lambda *a, e=error, **k: (_ for _ in ()).throw(e)
            run = run_once(r["id"])
            check(f"no retry: a {label} stops after one attempt", run["status"] == "failed" and len(run["attempts"]) == 1)
            sink.load = real_load
            shutil.rmtree(Path(SRC) / pipeline_name)
        r = make_pipeline("retry_all", {**fast, "retry_on": "all"})
        write_csv("retry_all", "e.csv", range(1, 2))
        sink.load = lambda *a, **k: (_ for _ in ()).throw(IngestError("duckdb: exit code 1"))
        check("retry on all errors: an unrecognised error is retried", len(run_once(r["id"])["attempts"]) == 3)
        sink.load = real_load

        # ---- cancel while waiting for a retry
        c = make_pipeline("cancel_me", {**fast, "initial_delay_seconds": 60, "max_delay_seconds": 60})
        write_csv("cancel_me", "f.csv", range(1, 2))
        sink.load = lambda *a, **k: (_ for _ in ()).throw(IngestError("duckdb: connection reset by peer"))
        started = runner.start(c["id"], "manual")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            seen = store.get_run(started["id"])["attempts"]
            if seen and seen[0]["retry_at"]:
                break
            time.sleep(0.2)
        waiting = store.get_run(started["id"])
        check("cancel: the run waits for its retry", waiting["status"] == "running" and waiting["attempts"][0]["retry_at"] > retry.now_ms() + 30_000)
        began = time.monotonic()
        check("cancel: a run that is not waiting cannot be canceled twice by mistake", runner.cancel(c["id"]))
        while time.monotonic() - began < 10 and store.get_run(started["id"])["status"] == "running":
            time.sleep(0.1)
        done = store.get_run(started["id"])
        check("cancel: the wait ends at once and the run is cancelled", done["status"] == "cancelled" and time.monotonic() - began < 5 and done["attempts"][0]["retry_note"] == "Canceled")
        check("cancel: the pipeline can run again", runner.running_run_id(c["id"]) is None and not runner.cancel(c["id"]))
    finally:
        notify.emit = real_emit  # type: ignore[assignment]
        sink.load = real_load


class _Flaky(BaseHTTPRequestHandler):
    hits = 0
    fail_first = 0

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        type(self).hits += 1
        if self.path.startswith("/denied"):
            self.send_response(401)
        elif type(self).hits <= type(self).fail_first:
            self.send_response(503)
        else:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps([{"id": i, "name": f"row{i}"} for i in range(1, 6)]).encode())
            return
        self.end_headers()


def rest_checks() -> None:
    server = HTTPServer(("127.0.0.1", 0), _Flaky)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    fast = {"max_attempts": 3, "initial_delay_seconds": 0, "backoff_multiplier": 1, "max_delay_seconds": 0, "jitter": False}
    try:
        for name, path, fail in (("rest_flaky", "/data", 4), ("rest_denied", "/denied", 0)):  # 4: the first request and the session's 3 own retries
            source = models.parse_source("rest", {"base_url": base, "path": path, "paginator": {"type": "none"}})
            target = models.parse_target({"engine": "duckdb", "schema_name": "main", "table": name, "mode": "append"}, "rest")
            p = store.create_pipeline(name, "rest", source, target, None, None, models.parse_retry(fast), False, created_by="owner")
            _Flaky.hits, _Flaky.fail_first = 0, fail
            run = run_once(p["id"])
            if name == "rest_flaky":
                check("rest: the first attempt fails on the 503s, the second succeeds", run["status"] == "success" and [a["status"] for a in run["attempts"]] == ["failed", "success"])
                check("rest: the first attempt's error names the 503", "503" in run["attempts"][0]["error"])
                check("rest: the five rows are loaded once", rows(name) == [1, 2, 3, 4, 5])
            else:
                check("rest: a 401 is not retried", run["status"] == "failed" and len(run["attempts"]) == 1 and _Flaky.hits == 1)
    finally:
        server.shutdown()


def seed_legacy_jobs() -> None:
    """A jobs database as it was before retry policies: tasks with a numeric `retries` only, and finished task runs."""
    conn = sqlite3.connect(jobs_store.DB_PATH)
    conn.executescript("""
        create table jobs (id integer primary key autoincrement, name text not null, description text not null default '', kind text not null default 'job',
            owner text not null, tasks text not null, schedule text, tags text not null default '{}', max_concurrent integer not null default 1,
            favorite integer not null default 0, created_at integer not null, updated_at integer not null, next_run_at integer);
        create table job_runs (id integer primary key autoincrement, job_id integer not null, job_name text not null, kind text not null, trigger text not null,
            status text not null, run_as text not null, created_at integer not null, start_time integer, end_time integer, error text);
        create table task_runs (run_id integer not null, task_key text not null, type text not null, depends_on text not null, config text not null,
            retries integer not null default 0, status text not null, attempt integer not null default 0, start_time integer, end_time integer,
            log text not null default '', dbt_run_id integer, error text, primary key (run_id, task_key));
    """)
    tasks = [{"task_key": "a", "type": "sql", "depends_on": [], "retries": 2, "config": {"statement": "select 1"}},
             {"task_key": "b", "type": "sql", "depends_on": [], "retries": 0, "config": {"statement": "select 1"}}]
    conn.execute("insert into jobs (name, owner, tasks, created_at, updated_at) values ('legacy', 'me', ?, 1, 1)", (json.dumps(tasks),))
    conn.execute("insert into job_runs (job_id, job_name, kind, trigger, status, run_as, created_at) values (1, 'legacy', 'job', 'manual', 'failed', 'me', 1)")
    for key, retries in (("a", 2), ("b", 0)):
        conn.execute("insert into task_runs (run_id, task_key, type, depends_on, config, retries, status) values (1, ?, 'sql', '[]', '{}', ?, 'failed')", (key, retries))
    conn.commit()
    conn.close()


def job_policy_checks() -> None:
    job = jobs_store.get_job(1)
    a, b = job["tasks"]
    check("migration: a task with retries keeps its count and its old behavior (at once, every error)",
          a["retries"] == 2 and a["retry"] == retry.IMMEDIATE.model_dump())
    check("migration: a task without retries stays at none", b["retries"] == 0 and b["retry"] is None)
    old = {t["task_key"]: t for t in jobs_store.get_run(1)["tasks"]}
    check("migration: the stored task runs carry the same policy, so a repair behaves as before", old["a"]["retry"] == retry.IMMEDIATE.model_dump() and old["b"]["retry"] is None
          and old["a"]["attempts"] == [])
    policy = retry.task_policy(a["retries"], a["retry"])
    check("migration: the old policy retries a plain failure at once", retry.decide(policy, 1, "exit code 1").retry and retry.decide(policy, 1, "exit code 1").delay == 0)
    default = {"retries": 2, "initial_delay_seconds": 5, "backoff_multiplier": 2, "max_delay_seconds": 60, "jitter": True, "retry_on": "transient", "retry_on_timeout": True}
    check("job default: a task without retries takes the job's policy",
          retry.resolve_task({"retries": None, "retry": None}, default) == (2, {k: v for k, v in default.items() if k != "retries"}))
    check("job default: a task with its own retries ignores it", retry.resolve_task({"retries": 0, "retry": None}, default) == (0, None))
    check("job default: without a job default a task does not retry", retry.resolve_task({"retries": None, "retry": None}, None) == (0, None))
    job_new = {"id": 2, "name": "new", "kind": "job", "tasks": [{"task_key": "t", "type": "sql", "depends_on": [], "config": {}, "retries": None, "retry": None}], "default_retry": default}
    run_id = jobs_store.create_run(job_new, "manual", "me", {})
    task = jobs_store.get_run(run_id)["tasks"][0]
    check("job default: a run freezes the policy it was launched with", task["retries"] == 2 and task["retry"]["initial_delay_seconds"] == 5)


def api_checks() -> None:
    from fastapi.testclient import TestClient

    from app.main import app
    from app.stores import settings as settings_store

    client = TestClient(app, base_url="http://localhost")  # with sign-in off the app refuses host names other than loopback ones
    owner = settings_store.owner()["username"]

    def job(retries=None, retry=None, default=None, raw: str | None = None):
        task = {"task_key": "a", "type": "sql", "retries": retries, "retry": retry, "config": {"statement": "select 1"}}
        body = {"name": "api check", "tasks": [task], "default_retry": default}
        return client.post("/api/jobs", content=raw if raw is not None else json.dumps(body), headers={"content-type": "application/json"})

    refused = {"retries 10": job(retries=10), "retries -1": job(retries=-1), "retries 1.5": job(retries=1.5), "retries text": job(retries="x"),
               "initial delay -1": job(retries=1, retry={"initial_delay_seconds": -1}), "initial delay 3601": job(retries=1, retry={"initial_delay_seconds": 3601}),
               "maximum below initial": job(retries=1, retry={"initial_delay_seconds": 60, "max_delay_seconds": 30}),
               "backoff 0.5": job(retries=1, retry={"backoff_multiplier": 0.5}), "backoff 11": job(retries=1, retry={"backoff_multiplier": 11}),
               "backoff text": job(retries=1, retry={"backoff_multiplier": "x"}), "retry on never": job(retries=1, retry={"retry_on": "never"}),
               "options without retries": job(retry={"jitter": True}), "default retries 10": job(default={"retries": 10}),
               "default maximum below initial": job(default={"retries": 1, "initial_delay_seconds": 100, "max_delay_seconds": 50}),
               "backoff NaN": job(raw='{"name":"n","tasks":[{"task_key":"a","type":"sql","retries":1,"retry":{"backoff_multiplier":NaN},"config":{"statement":"select 1"}}]}'),
               "backoff Infinity": job(raw='{"name":"n","tasks":[{"task_key":"a","type":"sql","retries":1,"retry":{"backoff_multiplier":Infinity},"config":{"statement":"select 1"}}]}'),
               "default backoff NaN": job(raw='{"name":"n","tasks":[],"default_retry":{"retries":1,"backoff_multiplier":NaN}}')}
    for what, r in refused.items():
        check(f"api: a job with {what} is refused with 422", r.status_code == 422)
    nan_body = job(raw='{"name":"n","tasks":[{"task_key":"a","type":"sql","retries":1,"retry":{"backoff_multiplier":NaN},"config":{"statement":"select 1"}}]}')
    check("api: the refusal of NaN is JSON with a list of problems", isinstance(nan_body.json().get("detail"), list))
    bounds = job(retries=9, retry={"initial_delay_seconds": 3600, "max_delay_seconds": 3600, "backoff_multiplier": 10, "jitter": False, "retry_on": "all", "retry_on_timeout": False},
                 default={"retries": 0, "initial_delay_seconds": 0, "max_delay_seconds": 0})
    check("api: the largest values are accepted", bounds.status_code == 200)
    saved = client.get(f"/api/jobs/{bounds.json()['id']}").json()
    check("api: ... and read back as saved", saved["tasks"][0]["retries"] == 9 and saved["tasks"][0]["retry"]["initial_delay_seconds"] == 3600
          and saved["tasks"][0]["retry"]["retry_on_timeout"] is False and saved["default_retry"]["retries"] == 0)
    again = client.put(f"/api/jobs/{bounds.json()['id']}", json={"name": "api check", "tasks": [{"task_key": "a", "type": "sql", "retries": None, "retry": None, "config": {"statement": "select 1"}}],
                                                                  "default_retry": {"retries": 2}})
    check("api: a task can go back to the job default, and the default saves", again.status_code == 200 and again.json()["tasks"][0]["retries"] is None and again.json()["default_retry"]["retries"] == 2)

    folder = Path(SRC) / "api_pipeline"
    folder.mkdir()
    body = {"name": "api_pipeline", "kind": "folder", "source": {"location": str(folder), "glob": "*.csv", "format": "csv", "incremental": True},
            "target": {"engine": "duckdb", "schema_name": "main", "table": "api_pipeline", "mode": "append"}}
    bad_pipeline = {i: client.post("/api/ingestion/pipelines", json={**body, "name": f"bad_{i}", "retry": retry_body}) for i, retry_body in enumerate((
        {"max_attempts": 0}, {"max_attempts": 11}, {"max_attempts": 2, "initial_delay_seconds": -1}, {"max_attempts": 2, "initial_delay_seconds": 60, "max_delay_seconds": 30},
        {"max_attempts": 2, "backoff_multiplier": 0}, {"max_attempts": "many"}))}
    check("api: pipeline retry settings out of range are refused with 400", all(r.status_code == 400 for r in bad_pipeline.values()))
    nan_text = json.dumps({**body, "name": "nan", "retry": {"max_attempts": 2, "backoff_multiplier": 1}}).replace('"backoff_multiplier": 1', '"backoff_multiplier": NaN')
    nan_pipeline = client.post("/api/ingestion/pipelines", content=nan_text, headers={"content-type": "application/json"})
    check("api: ... NaN included, never a 500", nan_pipeline.status_code in (400, 422))
    made = client.post("/api/ingestion/pipelines", json={**body, "retry": {"max_attempts": 4, "initial_delay_seconds": 5, "max_delay_seconds": 50, "backoff_multiplier": 3, "jitter": False,
                                                                          "retry_on": "all"}, "notify_on_retry": True})
    check("api: a pipeline is created with its retry policy", made.status_code == 201 and made.json()["retry"]["max_attempts"] == 4 and made.json()["notify_on_retry"] is True)
    pid = made.json()["id"]
    check("api: ... and reads back the same", client.get(f"/api/ingestion/pipelines/{pid}").json()["retry"]["backoff_multiplier"] == 3)
    kept = client.put(f"/api/ingestion/pipelines/{pid}", json=body)
    check("api: an update that sends no retry keeps the policy and the notice setting", kept.status_code == 200 and kept.json()["retry"]["max_attempts"] == 4 and kept.json()["notify_on_retry"] is True)
    check("api: saving twice gives the same result", client.put(f"/api/ingestion/pipelines/{pid}", json=body).json()["retry"] == kept.json()["retry"])
    reset = client.put(f"/api/ingestion/pipelines/{pid}", json={**body, "retry": {}, "notify_on_retry": False})
    check("api: an empty retry object means the default policy", reset.json()["retry"] == models.parse_retry(None) and reset.json()["notify_on_retry"] is False)
    run = run_once(pid)
    client.delete(f"/api/ingestion/pipelines/{pid}")
    actors = {r["action"]: (r["actor"], r["actor_id"]) for r in settings_store.iter_audit(action="ingestion.")}
    check("audit: creating, changing and deleting a pipeline name the signed-in person", all(actors.get(a, ("me", None))[0] == owner and actors[a][1] for a in ("ingestion.create", "ingestion.update", "ingestion.delete")))
    check("audit: a run names the person it runs as", run["status"] in ("success", "failed") and actors.get("ingestion.run", ("me", None))[0] == owner and actors["ingestion.run"][1])
    check("audit: nothing is attributed to 'me'", "me" not in {r["actor"] for r in settings_store.iter_audit(action="ingestion.")})


def main() -> int:
    seed_legacy_jobs()
    policy_checks()
    job_policy_checks()
    ingestion_checks()
    api_checks()
    rest_checks()
    shutil.rmtree(HOME, ignore_errors=True)
    shutil.rmtree(SRC, ignore_errors=True)
    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
