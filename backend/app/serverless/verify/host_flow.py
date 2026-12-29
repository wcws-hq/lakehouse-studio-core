# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Runnable proof of a serverless pool over an SSH host: tasks run through the existing SSH layer with the shared runner.

Run from backend/:  LAKEHOUSE_API=http://127.0.0.1:8000 .venv/bin/python -m app.serverless.verify.host_flow
Spawns a real sshd as the current user (see app.cloud.verify.worker_check, which this reuses) with a temporary HOME, registers it
as an SSH host through the API, bootstraps the DuckDB + dbt worker on it (needs PyPI or a warm uv cache), then runs dbt, SQL,
shell and Python tasks through a host pool and exercises start, stop and the idle session close. Removes everything it creates.
"""
import getpass
import shutil
import sys
import tempfile
import time
from pathlib import Path

from app.cloud.verify import worker_check as wc

failed: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    wc.check(name, ok, detail)
    if not ok:
        failed.append(name)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="lh-hostpool-", dir="/tmp"))
    port = wc.free_port(list(range(46720, 46740)))
    name = f"hp-{tmp.name.split('-')[-1]}"
    sshd = wc.Sshd(tmp, port)
    host_id = pool_id = job_id = None
    try:
        sshd.start()
        conn = wc.api("POST", "/api/clouds", json={"name": name, "provider": "custom", "verify": True, "values": {
            "host": "127.0.0.1", "port": port, "username": getpass.getuser(), "auth_method": "key", "private_key": (tmp / "client_ed25519").read_text()}})
        host_id = conn["id"]
        scan = wc.api("POST", f"/api/remote/hosts/{host_id}/hostkey/scan")["keys"]
        wc.api("POST", f"/api/remote/hosts/{host_id}/hostkey/pin", json={"role": "target", "fingerprint": scan[0]["fingerprint"]})
        pool_id = wc.api("POST", "/api/serverless/pools", expect=201, json={"name": name, "kind": "host", "connection_id": host_id, "config": {"idle_minutes": 1}})["id"]
        poll = wc.bootstrap(host_id, {"components": ["duckdb"]}, "bootstrap")
        check("the host's DuckDB and dbt worker bootstrapped", poll["run"]["status"] == "success", str(poll["run"]))

        run = wc.api("POST", f"/api/serverless/pools/{pool_id}/run", expect=202, json={"kind": "sql", "config": {"statement": "select 6 * 7 as answer"}})["run_id"]
        done = wait_run(run)
        check("a SQL run on the host pool succeeds and prints its table", done["run"]["status"] == "success" and "answer" in done["log"] and "42" in done["log"], done["log"][-500:])
        check("the cluster is the host, UP, free of cost", [(c["state"], c["hourly_cost"]) for c in wc.api("GET", f"/api/serverless/pools/{pool_id}/clusters")] == [("UP", 0.0)])

        job_id = wc.api("POST", "/api/jobs", json={"name": f"{name}-job", "tasks": [
            {"task_key": "seed", "type": "dbt", "config": {"command": "seed", "select": "raw_customers", "run_on": {"serverless": pool_id}}},
            {"task_key": "count", "type": "sql", "depends_on": ["seed"], "config": {"statement": "select count(*) as customers from raw_customers", "engine": "duckdb", "run_on": {"serverless": pool_id}}},
            {"task_key": "sh", "type": "shell", "depends_on": ["count"], "config": {"command": "echo home=$HOME db=$(basename $LAKEHOUSE_WORKER_DB)", "run_on": {"serverless": pool_id}}},
        ]})["id"]
        cur = wc.run_job(job_id, 600)
        logs = {k: wc.task_log(cur["id"], k) for k in ("seed", "count", "sh")}
        check("dbt, SQL and shell tasks on the host pool succeed", cur["status"] == "success", f"{cur['status']} {cur.get('error')}\n{logs['seed'][-600:]}")
        check("dbt ran on the host in its own worker database", "Completed successfully" in logs["seed"] and str(sshd.home) in logs["seed"], logs["seed"][-500:])
        check("the SQL task saw the seeded table", "12" in logs["count"], logs["count"])
        check("the shell task ran inside the host's temporary HOME", f"home={sshd.home}" in logs["sh"] and "db=warehouse.duckdb" in logs["sh"], logs["sh"])
        check("task bundles were removed from the host", not list((sshd.home / ".lakehouse" / "serverless").glob("run-*")))

        cluster = wc.api("GET", f"/api/serverless/pools/{pool_id}/clusters")[0]
        stopped = wc.api("POST", f"/api/serverless/clusters/{cluster['id']}/stop", json={"force": False})
        check("stop closes the SSH session and marks the cluster STOPPED", stopped["state"] == "STOPPED", str(stopped))
        run = wc.api("POST", f"/api/serverless/pools/{pool_id}/run", expect=202, json={"kind": "shell", "config": {"command": "echo again"}})["run_id"]
        done = wait_run(run)
        check("the next run restarts it (reconnects) and succeeds", done["run"]["status"] == "success" and "Restarting stopped cluster" in done["log"], done["log"])
    except Exception as e:  # noqa: BLE001 - reported as a failed check, teardown still runs
        check("host_flow ran to completion", False, f"{type(e).__name__}: {e}")
    finally:
        if job_id:
            wc.http.delete(f"/api/jobs/{job_id}")
        if pool_id:
            wc.http.delete(f"/api/serverless/pools/{pool_id}")
        if host_id:
            wc.http.delete(f"/api/clouds/{host_id}")
        sshd.stop()
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n" + ("FAILED: " + ", ".join(failed) if failed else "all checks passed"))
    return 1 if failed else 0


def wait_run(run_id: int) -> dict:
    end = time.time() + 300
    while time.time() < end:
        d = wc.api("GET", f"/api/serverless/runs/{run_id}")
        if d["run"]["status"] not in ("queued", "starting", "running"):
            return d
        time.sleep(1)
    raise RuntimeError(f"run {run_id} did not finish")


if __name__ == "__main__":
    sys.exit(main())
