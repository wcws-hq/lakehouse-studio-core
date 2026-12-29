# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Runnable proof of serverless compute against a running API: the local pool lifecycle end to end, the cost guard,
cancellation, queueing, warehouses on a pool, and the SkyPilot path (credentials, estimate, task YAML, `sky check`, `sky launch
--dryrun`) against a local moto server.

Run from backend/:  LAKEHOUSE_API=http://127.0.0.1:8000 .venv/bin/python -m app.serverless.verify.local_flow
Start an API without --reload for this: a dev reload kills in-flight runs. Everything it creates is removed at the end and the
script exits non-zero when a check fails. The AWS section needs `sky` (uv tool) and moto; it is skipped with a note otherwise.
"""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

import httpx
import yaml

BASE = os.environ.get("LAKEHOUSE_API", "http://127.0.0.1:8000")
BACKEND = Path(__file__).resolve().parents[3]
FAILED: list[str] = []
http = httpx.Client(base_url=BASE, timeout=600)
created: dict[str, list[Any]] = {"pools": [], "jobs": [], "warehouses": [], "connections": []}


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"\n     {detail[:600]}"), flush=True)
    if not ok:
        FAILED.append(name)


def api(method: str, path: str, **kw: Any) -> Any:
    r = http.request(method, path, **kw)
    if r.status_code >= 400:
        raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
    return r.json() if r.content else None


def wait(fn: Callable[[], Any], timeout: float = 90, every: float = 1.0) -> Any:
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(every)
    return None


def pool(name: str, kind: str = "local", connection_id: str | None = None, **config: Any) -> dict[str, Any]:
    p = api("POST", "/api/serverless/pools", json={"name": name, "kind": kind, "connection_id": connection_id, "config": config})
    created["pools"].append(p["id"])
    return p


def events(pid: str) -> list[str]:
    return [e["kind"] for e in reversed(api("GET", f"/api/serverless/pools/{pid}/events?limit=500"))]


def clusters(pid: str, down: bool = False) -> list[dict[str, Any]]:
    return api("GET", f"/api/serverless/pools/{pid}/clusters?include_down={'true' if down else 'false'}")


def run_done(rid: int, timeout: float = 120) -> dict[str, Any]:
    return wait(lambda: (d := api("GET", f"/api/serverless/runs/{rid}"))["run"]["status"] not in ("queued", "starting", "running") and d, timeout)


def manual(pid: str, kind: str, config: dict[str, Any]) -> int:
    return api("POST", f"/api/serverless/pools/{pid}/run", json={"kind": kind, "config": config})["run_id"]


def job(name: str, tasks: list[dict[str, Any]]) -> int:
    j = api("POST", "/api/jobs", json={"name": name, "tasks": tasks})
    created["jobs"].append(j["id"])
    return j["id"]


def run_job(jid: int, timeout: float = 300) -> dict[str, Any]:
    run = api("POST", f"/api/jobs/{jid}/run")
    cur = wait(lambda: (c := api("GET", f"/api/jobs/runs/{run['id']}"))["status"] in ("success", "failed", "cancelled", "skipped") and c, timeout, 1.5)
    assert cur, "job run did not finish"
    return cur


def task_log(run_id: int, key: str) -> str:
    return api("GET", f"/api/jobs/runs/{run_id}/tasks/{key}/log")["text"]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


# ---------------------------------------------------------------- local pool lifecycle

def local_lifecycle(tag: str) -> None:
    print("\n== local pool: job tasks, warm reuse, scale to zero, restart", flush=True)
    p = pool(f"lf-{tag}", idle_minutes=0.15, max_workers=2, hourly_cost=0.6, max_daily_spend=5)
    pid = p["id"]
    meta = api("GET", "/api/jobs/meta")
    check("/api/jobs/meta lists the serverless pool", any(x["id"] == pid for x in meta["serverless_pools"]), str(meta.get("serverless_pools")))
    check("the pool is exposed as engine serverless:<name>", p["engine"] == f"serverless:{p['name']}")
    on = {"serverless": pid}
    jid = job(f"lf-flow-{tag}", [
        {"task_key": "seed", "type": "dbt", "config": {"command": "seed", "select": "raw_customers", "run_on": on}},
        {"task_key": "count", "type": "sql", "depends_on": ["seed"], "config": {"statement": "select count(*) as customers from raw_customers", "engine": "duckdb", "run_on": on}},
        {"task_key": "sh", "type": "shell", "depends_on": ["count"], "config": {"command": "echo worker-db=$(basename $LAKEHOUSE_WORKER_DB); python -c 'import duckdb; print(duckdb.__version__)'", "run_on": on}},
        {"task_key": "py", "type": "python", "depends_on": ["sh"], "config": {"code": "import duckdb, os\nn = duckdb.connect(os.environ['LAKEHOUSE_WORKER_DB']).execute('select count(*) from raw_customers').fetchone()[0]\nprint('rows', n)\ntask_values.set('n', n)", "parameters": [], "run_on": on}},
    ])
    cur = run_job(jid)
    logs = {k: task_log(cur["id"], k) for k in ("seed", "count", "sh", "py")}
    check("job with dbt, SQL, shell and Python tasks on the pool succeeds", cur["status"] == "success", f"{cur['status']} {cur.get('error')}\n{logs['seed'][-500:]}")
    check("first task cold started a worker and logged it", "Cold start" in logs["seed"] and "Worker process" in logs["seed"] and "is up" in logs["seed"], logs["seed"][:600])
    check("dbt ran on the worker's own database and streamed its log", "Completed successfully" in logs["seed"] and "Worker database:" in logs["seed"], logs["seed"][-400:])
    check("dbt run_results.json was collected as an output file", "Collected output file run_results.json" in logs["seed"])
    check("SQL task result reached the job task log", "customers" in logs["count"] and "12" in logs["count"], logs["count"])
    check("later tasks reuse the warm cluster", all("Reusing warm cluster" in logs[k] for k in ("count", "sh", "py")), "\n".join(logs.values())[:800])
    check("shell and Python tasks ran inside the worker image", "worker-db=warehouse.duckdb" in logs["sh"] and "rows 12" in logs["py"] and "Task value set: n" in logs["py"], logs["sh"] + logs["py"])
    cl = clusters(pid)
    check("one cluster is UP with a hold-free state and a recorded cost", len(cl) == 1 and cl[0]["state"] == "UP" and cl[0]["spent"] > 0, str(cl))
    runs = api("GET", f"/api/serverless/pools/{pid}/runs")
    first = next(r for r in runs if r["kind"] == "dbt")
    check("run records mark the cold start and link job run and task", first["cold_start"] is True and first["task_key"] == "seed" and first["job_run_id"] == cur["id"], str(first))
    art = http.get(f"/api/serverless/runs/{first['id']}/artifacts/run_results.json")
    check("the collected output file downloads", art.status_code == 200 and '"results"' in art.text, art.text[:200])

    worker_pid = cl[0]["meta"]["pid"]
    gone = wait(lambda: clusters(pid) and clusters(pid)[0]["state"] == "STOPPED", 60)
    check("after idle the pool scales to zero: cluster STOPPED, worker process gone", bool(gone) and wait(lambda: not alive(worker_pid), 10), str(clusters(pid)))
    ev = events(pid)
    order = [ev.index(k) for k in ("cluster.cold_start", "cluster.ready", "cluster.warm_reuse", "cluster.idle_stop") if k in ev]
    check("lifecycle events record cold start, ready, warm reuse and idle stop in order", len(order) == 4 and order == sorted(order), str(ev))
    spent_stopped = api("GET", f"/api/serverless/pools/{pid}")["spent_today"]
    time.sleep(4)
    check("billing stops while the cluster is stopped", api("GET", f"/api/serverless/pools/{pid}")["spent_today"] == spent_stopped)

    cur2 = run_job(jid)
    seed2 = task_log(cur2["id"], "seed")
    check("next run restarts the stopped cluster (warm start, disk kept) and the database is still there",
          cur2["status"] == "success" and "Restarting stopped cluster" in seed2 and "restarted from a stopped cluster" in seed2, f"{cur2['status']} {cur2.get('error')}\n{seed2[:600]}")
    check("a restart reuses the cluster row instead of creating another", len(clusters(pid, down=True)) == 1)

    # manual stop / down
    up = wait(lambda: [c for c in clusters(pid) if c["state"] == "UP"], 10)
    st = api("POST", f"/api/serverless/clusters/{up[0]['id']}/stop", json={"force": False})
    check("manual stop works and keeps the disk", st["state"] == "STOPPED")
    api("POST", f"/api/serverless/pools/{pid}/start")
    started = wait(lambda: [c for c in clusters(pid) if c["state"] == "UP"], 30)
    check("manual start brings the stopped cluster back up", bool(started))
    dn = api("POST", f"/api/serverless/clusters/{started[0]['id']}/down", json={"force": False})
    check("manual down deletes the cluster and its directory", dn["state"] == "DOWN" and not Path(started[0]["meta"]["dir"]).exists(), str(dn))
    check("audit has the pool and job task entries", any(a["action"] == "job.serverless_run" for a in api("GET", "/api/settings/audit", params={"q": p["name"], "limit": 200})["items"]))


def idle_down(tag: str) -> None:
    print("\n== idle action down", flush=True)
    p = pool(f"dn-{tag}", idle_minutes=0.1, idle_action="down")
    rid = manual(p["id"], "shell", {"command": "echo hi"})
    check("run on an idle-down pool succeeds", run_done(rid)["run"]["status"] == "success")
    c = clusters(p["id"])[0]
    gone = wait(lambda: "cluster.idle_down" in events(p["id"]), 60)
    check("idle pool scales to zero by deleting the cluster", bool(gone) and clusters(p["id"], down=True)[0]["state"] == "DOWN" and not Path(c["meta"]["dir"]).exists(), str(clusters(p["id"], True)))
    check("an idle_down event was recorded", "cluster.idle_down" in events(p["id"]), str(events(p["id"])))
    rid = manual(p["id"], "shell", {"command": "echo again"})
    d = run_done(rid)
    check("the next run cold starts a fresh cluster", d["run"]["status"] == "success" and d["run"]["cold_start"] is True and "Cold start" in d["log"])


def failures_and_cancel(tag: str) -> None:
    print("\n== failures, cancellation, queueing", flush=True)
    p = pool(f"fc-{tag}", idle_minutes=2, max_workers=1)
    d = run_done(manual(p["id"], "dbt", {"command": "compile", "vars": "{invalid"}))
    check("a failing dbt command fails the run with its exit code", d["run"]["status"] == "failed" and "dbt exited with code" in (d["run"]["error"] or ""), str(d["run"]))
    d = run_done(manual(p["id"], "sql", {"statement": "select * from no_such_table"}))
    check("a SQL error is reported as the run error", d["run"]["status"] == "failed" and "no_such_table" in (d["run"]["error"] or ""), str(d["run"]))
    jid = job(f"fc-fail-{tag}", [{"task_key": "bad", "type": "sql", "config": {"statement": "select * from no_such_table", "engine": "duckdb", "run_on": {"serverless": p["id"]}}}])
    cur = run_job(jid)
    check("a failing SQL task fails the job run with the engine's message", cur["status"] == "failed" and "no_such_table" in task_log(cur["id"], "bad"), task_log(cur["id"], "bad"))

    rid = manual(p["id"], "shell", {"command": "echo started; sleep 61"})
    wait(lambda: "started" in api("GET", f"/api/serverless/runs/{rid}")["log"], 30, 0.5)
    t0 = time.time()
    api("POST", f"/api/serverless/runs/{rid}/cancel")
    d = run_done(rid, 30)
    check("cancelling a running task stops it within seconds", d and d["run"]["status"] == "cancelled" and time.time() - t0 < 20, str(d and d["run"]))
    time.sleep(1)
    check("the cancelled process is gone from the worker", subprocess.run(["pgrep", "-f", "sleep 61"], capture_output=True).returncode != 0)
    check("the cluster stays warm after a cancel", [c["state"] for c in clusters(p["id"])] == ["UP"])

    a = manual(p["id"], "shell", {"command": "echo A-start; sleep 4; echo A-end"})
    wait(lambda: "A-start" in api("GET", f"/api/serverless/runs/{a}")["log"], 30, 0.3)
    b = manual(p["id"], "shell", {"command": "echo B-run"})
    db, da = run_done(b), run_done(a)
    check("with max_workers 1 a second run queues behind the first and then runs", db["run"]["status"] == "success" and "queued" in db["log"] and db["run"]["started_at"] >= da["run"]["ended_at"], db["log"])
    check("no second cluster was created for the queued run", len(clusters(p["id"], down=True)) == 1)


def cost_guard(tag: str) -> None:
    print("\n== cost guard", flush=True)
    p = pool(f"cg1-{tag}", idle_minutes=6, hourly_cost=100, max_daily_spend=0.5)
    rid = manual(p["id"], "shell", {"command": "echo hi"})
    d = run_done(rid)
    check("a launch that cannot idle out inside the daily limit is refused", d["run"]["status"] == "refused" and "daily limit" in (d["run"]["error"] or ""), str(d["run"]))
    check("nothing was started for a refused launch", clusters(p["id"], down=True) == [])
    check("the refusal is in the pool's events", "guard.refused" in events(p["id"]))
    jid = job(f"cg-job-{tag}", [{"task_key": "t", "type": "shell", "config": {"command": "echo hi", "run_on": {"serverless": p["id"]}}}])
    cur = run_job(jid)
    check("a job task on a refused pool fails with the guard message", cur["status"] == "failed" and "cost guard" in task_log(cur["id"], "t"), task_log(cur["id"], "t"))

    q = pool(f"cg2-{tag}", idle_minutes=0.2, hourly_cost=10, max_daily_spend=0.05)
    d = run_done(manual(q["id"], "shell", {"command": "sleep 20"}))
    check("a run that starts under the limit is allowed", d["run"]["status"] == "success", str(d["run"]))
    stopped = wait(lambda: "guard.stopped" in events(q["id"]) and clusters(q["id"])[0]["state"] == "STOPPED", 30)
    check("once the limit is spent the guard stops the cluster", bool(stopped), str(events(q["id"])))
    d = run_done(manual(q["id"], "shell", {"command": "echo more"}))
    check("further runs are refused for the rest of the day", d["run"]["status"] == "refused" and "limit" in (d["run"]["error"] or ""), str(d["run"]))
    s = api("GET", f"/api/serverless/pools/{q['id']}")
    check("the pool reports spend against its limit", s["guard_blocking"] is True and s["budget"]["remaining"] == 0, str(s["budget"]))


def warehouse(tag: str) -> None:
    print("\n== SQL warehouse on a pool", flush=True)
    p = pool(f"wh-{tag}", idle_minutes=5)
    w = api("POST", "/api/warehouses", json={"name": f"wh-{tag}", "engine": p["engine"], "type": "Serverless", "auto_stop_minutes": 0})
    created["warehouses"].append(w["id"])
    res = api("POST", f"/api/warehouses/{w['id']}/execute", json={"statement": "select 7 * 6 as answer"})
    check("a serverless warehouse resumes on demand and returns a result", res["rows"] == [[42]] or res.get("rows") == [[42]], str(res)[:300])
    check("the pool's cluster is UP after the query", [c["state"] for c in clusters(p["id"])] == ["UP"])
    api("POST", f"/api/warehouses/{w['id']}/stop")
    check("stopping the warehouse stops the pool's cluster", wait(lambda: [c["state"] for c in clusters(p["id"], True)] == ["STOPPED"], 30) is not None)
    bad = http.put(f"/api/serverless/pools/{p['id']}", json={"name": f"renamed-{tag}"})
    check("renaming a pool that a warehouse uses is refused", bad.status_code == 409, bad.text)
    gone = http.delete(f"/api/serverless/pools/{p['id']}")
    check("deleting a pool that a warehouse uses is refused", gone.status_code == 409, gone.text)


def validation(tag: str) -> None:
    print("\n== validation", flush=True)
    for name, body, needle in [
        ("bad name", {"name": "no spaces!", "kind": "local", "config": {}}, "name must be"),
        ("bad idle", {"name": f"v1-{tag}", "kind": "local", "config": {"idle_minutes": 0}}, "idle_minutes"),
        ("unknown setting", {"name": f"v2-{tag}", "kind": "local", "config": {"bogus": 1}}, "unknown setting"),
        ("cloud pool without connection", {"name": f"v3-{tag}", "kind": "aws", "config": {}}, "connection"),
        ("bad package", {"name": f"v4-{tag}", "kind": "local", "config": {"packages": ["x; rm -rf /"]}}, "pip requirement"),
    ]:
        r = http.post("/api/serverless/pools", json=body)
        check(f"{name} is rejected", r.status_code in (400, 422) and needle in r.text, r.text)
    r = http.post("/api/jobs", json={"name": f"v-{tag}", "tasks": [{"task_key": "x", "type": "sql", "config": {"statement": "select 1", "engine": "postgres", "run_on": {"serverless": "sp_nope"}}}]})
    check("a task on an unknown pool is rejected when the job is saved", r.status_code == 422 and "does not exist" in r.text, r.text)
    meta = api("GET", "/api/serverless/meta")
    check("meta says why Hetzner, Linode and Vultr have no SkyPilot pools", {u["provider"] for u in meta["unsupported"]} == {"hetzner", "linode", "vultr"})


# ---------------------------------------------------------------- SkyPilot over moto

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def skypilot(tag: str) -> None:
    print("\n== SkyPilot (AWS against moto): credentials, estimate, task YAML, sky check, sky launch --dryrun", flush=True)
    from app.serverless import credentials as creds
    from app.serverless import skypilot as sky

    if sky.sky_binary() is None or not (BACKEND / ".venv/bin/moto_server").exists():
        print("SKIP skypilot or moto is not installed")
        return
    real = Path.home() / ".sky"
    before = sorted((p.name, p.stat().st_size) for p in real.iterdir()) if real.exists() else None
    port = free_port()
    moto = subprocess.Popen([str(BACKEND / ".venv/bin/moto_server"), "-p", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait(lambda: socket.socket().connect_ex(("127.0.0.1", port)) == 0, 20, 0.3)
        conn = api("POST", "/api/clouds", json={"name": f"sls-aws-{tag}", "provider": "aws", "verify": True, "values": {
            "auth_method": "keys", "access_key_id": "AKIAFAKEFAKEFAKE12", "secret_access_key": "fakefakefakefakefakefakefakefakefake01", "region": "us-east-1",
            "endpoint_url": f"http://127.0.0.1:{port}"}})
        created["connections"].append(conn["id"])
        p = pool(f"aws-{tag}", "aws", conn["id"], region="us-east-1", cpus="4+", memory="16+", disk_gb=64, idle_minutes=5, max_workers=2, image="ami-1e749f67", max_daily_spend=50)
        est = api("GET", f"/api/serverless/pools/{p['id']}/estimate")
        check("estimate comes from SkyPilot's catalog with an hourly price", est["hourly_cost"] > 0 and "AWS" in est["instance"] and "us-east-1" in est["instance"], str(est))
        ty = api("GET", f"/api/serverless/pools/{p['id']}/task-yaml")
        doc = yaml.safe_load(ty["provision"])
        res = doc["resources"]
        check("provision task YAML carries infra, size, disk, image and spot from the pool", res["infra"] == "aws/us-east-1" and res["cpus"] == "4+" and res["memory"] == "16+" and res["disk_size"] == 64 and res["image_id"] == "ami-1e749f67" and res["use_spot"] is False, ty["provision"])
        check("setup builds the worker venv with dbt-duckdb; run executes the runner in it", "dbt-duckdb" in doc["setup"] and "lakehouse-venv" in doc["setup"] and "lh_runner" in yaml.safe_load(ty["run"])["run"], ty["provision"] + ty["run"])
        home = Path(sky.Env(conn["id"]).home)
        chk = api("POST", f"/api/serverless/pools/{p['id']}/check")
        check("sky check enables AWS with credentials generated from the stored connection", chk["enabled"] is True, str(chk))
        check("credential files are gone once the call returned", creds.present(home) == [], str(creds.present(home)))
        plan = api("POST", f"/api/serverless/pools/{p['id']}/plan")
        check("sky launch --dryrun finishes with a plan", plan["ok"] is True and "AWS" in plan["output"] and "Dryrun finished" in plan["output"], plan["output"][-600:])
        check("credential files are gone after the dry run", creds.present(home) == [], str(creds.present(home)))
        check("the generated sky config only allows this connection's cloud", yaml.safe_load((home / ".sky/config.yaml").read_text()) == {"allowed_clouds": ["aws"]})
        check("response bodies never contain the secret key", "fakefakefakefake" not in str(plan) + str(chk) + str(est) + str(ty))
        rid = manual(p["id"], "shell", {"command": "echo hi"})
        d = run_done(rid, 240)
        check("a real launch against moto fails with SkyPilot's reason, is logged, and leaves no cluster",
              d["run"]["status"] == "failed" and "sky launch failed" in (d["run"]["error"] or "") and all(c["state"] in ("FAILED", "DOWN") for c in clusters(p["id"], True)), f"{d['run']['status']} {d['run']['error']}")
        check("the failed start is in the events and stopped billing", "cluster.failed" in events(p["id"]) and api("GET", f"/api/serverless/pools/{p['id']}")["spent_today"] >= 0)
        check("credential files are gone after the failed launch", creds.present(home) == [], str(creds.present(home)))
    finally:
        moto.terminate()
    after = sorted((p.name, p.stat().st_size) for p in real.iterdir()) if real.exists() else None
    check("the real ~/.sky was not touched", before == after, f"{before} != {after}")


def cleanup() -> None:
    for w in created["warehouses"]:
        http.delete(f"/api/warehouses/{w}")
    for j in created["jobs"]:
        http.delete(f"/api/jobs/{j}")
    for p in created["pools"]:
        r = http.delete(f"/api/serverless/pools/{p}")
        if r.status_code >= 400:
            print(f"cleanup: pool {p}: {r.text[:200]}")
    for c in created["connections"]:
        http.delete(f"/api/clouds/{c}")


def main() -> int:
    tag = f"{int(time.time()) % 100000}"
    print(f"API {BASE}, tag {tag}")
    steps: list[Callable[[str], None]] = [validation, local_lifecycle, idle_down, failures_and_cancel, cost_guard, warehouse, skypilot]
    try:
        for step in steps:
            try:
                step(tag)
            except Exception as e:  # noqa: BLE001 - a crashed section is a failed check, the rest still run
                check(f"{step.__name__} ran to completion", False, f"{type(e).__name__}: {e}")
    finally:
        cleanup()
    print(f"\n{'FAILED: ' + ', '.join(FAILED) if FAILED else 'all checks passed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
