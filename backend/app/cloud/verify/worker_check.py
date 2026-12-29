# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Live acceptance run for the worker slice: bootstrap, remote PostgreSQL engine and jobs that run on a host.

    cd backend && .venv/bin/python -m app.cloud.verify.worker_check

Spawns a real sshd as the current user on 127.0.0.1 (2225, or the next free port among 2226, 2223-2224, 2229) with temporary
keys under /tmp/lh-worker-<rand>. The sshd sets HOME for its sessions to /tmp/lh-worker-<rand>/home (sshd_config SetEnv), so
everything the bootstrap installs lands there and never in the real home. The host is registered through the RUNNING API
(http://localhost:8000), then through the API: bootstrap duckdb + postgres (needs PyPI; a PostgreSQL install from Homebrew
must exist locally), the engine `postgres:<host>` in the SQL editor surface, reconnect after the SSH session is killed,
and jobs with shell, SQL and dbt tasks that run on the host, including a cancel. Everything is removed at the end: jobs,
host, engine, the PostgreSQL cluster, sshd, temp files and the crontab entry. Exits non-zero when any check fails.
"""
import getpass
import os
import random
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

import httpx

from app.stores import cloud as store
from app.stores.history import DB_PATH as HISTORY_DB

SSHD = "/usr/sbin/sshd"
API = os.environ.get("LAKEHOUSE_API", "http://localhost:8000")
USER = getpass.getuser()
REAL_HOME = Path.home()
BOOTSTRAP_TIMEOUT = 25 * 60
SLEEP_MARK = "sleep 7311"

results: list[tuple[bool, str]] = []
http = httpx.Client(base_url=API, timeout=120)


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((bool(ok), name))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""), flush=True)
    return bool(ok)


def info(text: str) -> None:
    print(f"      {text}", flush=True)


class Restarted(Exception):
    """The API process was reloaded (another agent saved a backend file) while this step was running."""


def interrupted_check(record: dict[str, Any]) -> None:
    if record.get("status") == "failed" and "Interrupted by server restart" in str(record.get("error")):
        raise Restarted


def retrying(fn: Any, attempts: int = 3) -> Any:
    for _ in range(attempts):
        try:
            return fn()
        except Restarted:
            info("the API was restarted (uvicorn --reload) during this step; running it again")
    raise RuntimeError(f"the API restarted during this step {attempts} times")


def api(method: str, path: str, expect: int | tuple[int, ...] = 200, **kw: Any) -> Any:
    for attempt in range(45):
        try:
            r = http.request(method, path, **kw)
            break
        except (httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError) as e:
            if attempt == 44 or (method != "GET" and not isinstance(e, httpx.ConnectError)):
                raise
            time.sleep(2)  # the API is reloading
    ok = r.status_code in ((expect,) if isinstance(expect, int) else expect)
    if not ok:
        raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:500]}")
    return r.json() if r.content else None


def free_port(candidates: list[int]) -> int:
    for p in candidates:
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError(f"none of the ports {candidates} is free")


# ---------------------------------------------------------------- sshd

class Sshd:
    def __init__(self, tmp: Path, port: int):
        self.tmp, self.port = tmp, port
        self.home = tmp / "home"
        self.home.mkdir()
        self.conf = tmp / "sshd_config"
        self.proc: subprocess.Popen | None = None
        for name in ("host_ed25519", "client_ed25519"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp / name)], check=True)
        shutil.copy(tmp / "client_ed25519.pub", tmp / "authorized_keys")
        self.conf.write_text(
            f"Port {port}\nListenAddress 127.0.0.1\nHostKey {tmp / 'host_ed25519'}\nPidFile {tmp / 'sshd.pid'}\n"
            f"AuthorizedKeysFile {tmp / 'authorized_keys'}\nStrictModes no\nUsePAM no\nPubkeyAuthentication yes\n"
            f"PasswordAuthentication no\nKbdInteractiveAuthentication no\nSubsystem sftp internal-sftp\nAllowTcpForwarding yes\n"
            f"SetEnv HOME={self.home}\n")

    def start(self) -> None:
        self.proc = subprocess.Popen([SSHD, "-D", "-e", "-f", str(self.conf)], stderr=open(self.tmp / "sshd.log", "ab"))
        for _ in range(50):
            with socket.socket() as s:
                s.settimeout(0.3)
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    return
            time.sleep(0.2)
        raise RuntimeError(f"sshd did not open port {self.port}: {(self.tmp / 'sshd.log').read_text()[-400:]}")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def kill_sessions(self) -> int:
        """Kill every per-connection sshd process (monitor and session): the API's SSH session dies like a dropped network connection."""
        assert self.proc is not None
        victims: list[int] = []
        frontier = [self.proc.pid]
        while frontier:
            kids = [int(p) for parent in frontier for p in subprocess.run(["pgrep", "-P", str(parent)], capture_output=True, text=True).stdout.split()]
            victims = kids + victims  # children before parents
            frontier = kids
        for pid in victims:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        return len(victims)

    def ssh(self, command: str) -> str:
        return subprocess.run(["ssh", "-i", str(self.tmp / "client_ed25519"), "-p", str(self.port), "-o", "StrictHostKeyChecking=no",
                               "-o", "UserKnownHostsFile=/dev/null", "-o", "IdentitiesOnly=yes", "-o", "LogLevel=ERROR", "127.0.0.1", command],
                              capture_output=True, text=True, timeout=30).stdout.strip()


# ---------------------------------------------------------------- helpers

def crontab_text() -> tuple[int, str]:
    r = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    return r.returncode, r.stdout


def restore_crontab(before: tuple[int, str]) -> None:
    rc, now = crontab_text()
    if rc != 0:
        return
    kept, skip = [], False
    for line in now.splitlines():
        if line == "# BEGIN lakehouse-postgres":
            skip = True
        elif line == "# END lakehouse-postgres":
            skip = False
        elif not skip:
            kept.append(line)
    text = "\n".join(kept) + ("\n" if kept else "")
    if before[0] != 0 and not text.strip():
        subprocess.run(["crontab", "-r"], check=False)
    else:
        subprocess.run(["crontab", "-"], input=text, text=True, check=False)


def wait_bootstrap(host_id: str, run_id: int, label: str, timeout: float = BOOTSTRAP_TIMEOUT) -> dict[str, Any]:
    offset, shown, t0 = 0, 0, time.time()
    log = ""
    while True:
        poll = api("GET", f"/api/remote/hosts/{host_id}/bootstrap/{run_id}", params={"offset": offset})
        offset = poll["next_offset"]
        log += poll["log"]
        for line in poll["log"].splitlines():
            if line.startswith(("==> ", "RESULT ", "ERROR ", "WARN ", "===")) or "check " in line:
                info(f"[{label}] {line}")
                shown += 1
        if poll["run"]["status"] != "running":
            poll["full_log"] = log
            interrupted_check(poll["run"])
            return poll
        if time.time() - t0 > timeout:
            api("POST", f"/api/remote/hosts/{host_id}/bootstrap/{run_id}/cancel")
            raise RuntimeError(f"bootstrap {label} did not finish within {timeout:.0f}s")
        time.sleep(2)


def bootstrap(host_id: str, body: dict[str, Any], label: str) -> dict[str, Any]:
    return retrying(lambda: wait_bootstrap(host_id, api("POST", f"/api/remote/hosts/{host_id}/bootstrap", json=body)["run_id"], label))


def run_job(job_id: int, timeout: float = 600) -> dict[str, Any]:
    def once() -> dict[str, Any]:
        run = api("POST", f"/api/jobs/{job_id}/run")
        t0 = time.time()
        while time.time() - t0 < timeout:
            cur = api("GET", f"/api/jobs/runs/{run['id']}")
            if cur["status"] in ("success", "failed", "cancelled", "skipped"):
                interrupted_check(cur)
                return cur
            time.sleep(1)
        raise RuntimeError(f"job run {run['id']} still active after {timeout}s")
    return retrying(once)


def task_log(run_id: int, key: str) -> str:
    return api("GET", f"/api/jobs/runs/{run_id}/tasks/{key}/log")["text"]


def make_job(name: str, tasks: list[dict[str, Any]]) -> int:
    return api("POST", "/api/jobs", json={"name": name, "tasks": tasks})["id"]


# ---------------------------------------------------------------- the run

def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="lh-worker-", dir="/tmp"))
    port = free_port([2225, 2226, 2223, 2224, 2229])
    pg_port = free_port(random.sample(range(5400, 5500), 40))
    suffix = tmp.name.split("-")[-1]
    host_name = f"wcheck-{suffix}"
    engine = f"postgres:{host_name}"
    sshd = Sshd(tmp, port)
    cron_before = crontab_text()
    real_state_before = (REAL_HOME / ".lakehouse").exists()
    host_id: str | None = None
    job_ids: list[int] = []
    print(f"temp dir {tmp}, sshd port {port}, postgres port {pg_port}, host {host_name}", flush=True)
    try:
        sshd.start()
        check("sshd sessions get the temporary HOME (nothing can land in the real home)", sshd.ssh("echo $HOME") == str(sshd.home), sshd.ssh("echo $HOME"))
        if not results[-1][0]:
            return 1
        api("GET", "/api/remote/hosts")

        # ---- register the host: create, scan, pin, test
        conn = api("POST", "/api/clouds", json={"name": host_name, "provider": "custom", "verify": True, "values": {
            "host": "127.0.0.1", "port": port, "username": USER, "auth_method": "key",
            "private_key": (tmp / "client_ed25519").read_text()}})
        host_id = conn["id"]
        scan = api("POST", f"/api/remote/hosts/{host_id}/hostkey/scan")["keys"]
        check("host key scan returns the sshd host key", bool(scan) and scan[0]["fingerprint"].startswith("SHA256:"))
        api("POST", f"/api/remote/hosts/{host_id}/hostkey/pin", json={"role": "target", "fingerprint": scan[0]["fingerprint"]})
        test = api("POST", f"/api/remote/hosts/{host_id}/test")
        check("test connection succeeds after pinning", test["ok"], str(test))

        # ---- bootstrap duckdb + postgres
        poll = bootstrap(host_id, {"components": ["duckdb", "postgres"], "postgres_port": pg_port}, "bootstrap")
        log = poll["full_log"]
        check("bootstrap duckdb + postgres run status is success", poll["run"]["status"] == "success", f"{poll['run']['status']}: {poll['run']['error']}\n{log[-1500:]}")
        if poll["run"]["status"] != "success":
            print(log[-3000:])
            return 1
        check("log has RESULT duckdb=ok and RESULT postgres=ok", "RESULT duckdb=ok" in log and "RESULT postgres=ok" in log)
        host = api("GET", f"/api/remote/hosts/{host_id}")
        lv = (host["worker"] or {}).get("last_verified") or {}
        check("verification checks all pass", lv.get("ok") is True and len(lv.get("checks", [])) >= 4, str(lv))
        for c in lv.get("checks", []):
            info(f"check {'ok  ' if c['ok'] else 'FAIL'} {c['name']}: {c['detail'][:90]}")
        pw = store.worker_secrets(host_id).get("postgres_password", "")
        check("postgres password is stored encrypted and was generated", len(pw) >= 24)
        check("password is absent from the run log and the host JSON", pw not in log and pw not in str(host))
        check("password file was deleted on the host", not list((sshd.home / ".lakehouse" / "bootstrap").glob("*.pw")))
        check("everything installed under the temporary HOME", (sshd.home / ".lakehouse" / "worker" / "venv" / "bin" / "dbt").exists()
              and (sshd.home / ".lakehouse" / "postgres" / "data" / "PG_VERSION").exists())
        comps = host["worker"]["components"]
        check("worker record has duckdb and postgres components", comps.get("duckdb", {}).get("installed") and comps.get("postgres", {}).get("port") == pg_port, str(comps))
        cron_now = crontab_text()[1]
        check("crontab @reboot block installed for postgres", "# BEGIN lakehouse-postgres" in cron_now and f"{sshd.home}/.lakehouse/postgres/data" in cron_now)
        profiles = api("GET", f"/api/remote/hosts/{host_id}/dbt-profiles")["profiles"]
        check("dbt profiles: duckdb, postgres_on_host, postgres_via_tunnel", [p["id"] for p in profiles] == ["duckdb", "postgres_on_host", "postgres_via_tunnel"], str([p["id"] for p in profiles]))
        check("dbt profile snippets do not contain the password", all(pw not in p["yaml"] + p["note"] for p in profiles))

        # ---- engine surface
        engines = api("GET", "/api/engines")["engines"]
        entry = next((e for e in engines if e["name"] == engine), None)
        check(f"GET /api/engines lists {engine} with status ready", bool(entry) and entry["status"] == "ready" and entry["kind"] == "postgres", str(entry))
        check("GET /api/catalog/engines (SQL editor picker) lists it", engine in api("GET", "/api/catalog/engines")["engines"])
        sql = lambda s: api("POST", "/api/sql/execute", json={"statement": s, "engine": engine})  # noqa: E731
        sql("create table lh_check_t (id int primary key, name text)")
        sql("insert into lh_check_t values (1, 'alpha'), (2, 'beta')")
        res = sql("select id, name from lh_check_t order by id")
        check("SQL execute on the remote engine returns the inserted rows", res["rows"] == [[1, "alpha"], [2, "beta"]], str(res))
        where = sql("select current_setting('listen_addresses') as l, inet_server_port() as p")
        check("server runs on the host with loopback-only listen_addresses and the chosen port", where["rows"] == [["127.0.0.1", pg_port]], str(where))
        qs = lambda path, **p: api("GET", path, params={"engine": engine, **p})  # noqa: E731
        check("catalog schemas lists public", "public" in [s["schema"] for s in qs("/api/catalog/schemas")])
        check("catalog tables lists lh_check_t", "lh_check_t" in [t["name"] for t in qs("/api/catalog/tables", schema="public")])
        check("catalog columns lists id, name", [c["name"] for c in qs("/api/catalog/columns", table="lh_check_t", schema="public")] == ["id", "name"])
        r = api("POST", "/api/sql/execute", json={"statement": "select generate_series(1, 50) as n", "engine": engine, "row_limit": 10})
        check("row_limit truncates and flags truncated", r["row_count"] == 10 and r["truncated"] is True)
        bad = http.post("/api/sql/execute", json={"statement": "select * from no_such_table", "engine": engine})
        check("SQL errors come back as the PostgreSQL message", bad.status_code == 400 and "no_such_table" in bad.text, bad.text[:200])
        h = api("GET", f"/api/engines/{engine}")
        check("engine health reports ready with a version", h["status"] == "ready" and (h["version"] or "").startswith("PostgreSQL"), str(h))

        # ---- reconnect after the SSH session is killed
        killed = sshd.kill_sessions()
        check("killed the SSH session processes on the host", killed >= 1, str(killed))
        time.sleep(1)
        res = sql("select count(*) from lh_check_t")
        check("query after the SSH session was killed works (auto reconnect)", res["rows"] == [[2]], str(res))
        check("engine health ready after reconnect", api("GET", f"/api/engines/{engine}")["status"] == "ready")

        # ---- truthful health: sshd down, then postgres down
        sshd.kill_sessions()
        sshd.stop()
        time.sleep(1)
        down = api("GET", f"/api/engines/{engine}")
        check("health with sshd stopped says unreachable and names SSH", down["status"] == "unreachable" and "SSH" in down["detail"], str(down))
        sshd.start()
        up = api("GET", f"/api/engines/{engine}")
        check("health ready again once sshd is back", up["status"] == "ready", str(up))
        pg_ctl = Path(comps["postgres"]["path"]) / "pg_ctl"
        data_dir = sshd.home / ".lakehouse" / "postgres" / "data"
        subprocess.run([str(pg_ctl), "-D", str(data_dir), "-m", "fast", "-w", "stop"], capture_output=True, check=True)
        down = api("GET", f"/api/engines/{engine}")
        check("health with postgres stopped says it is not listening", down["status"] == "unreachable" and "not listening" in down["detail"], str(down))
        subprocess.run([str(pg_ctl), "-D", str(data_dir), "-l", str(tmp / "pg-restart.log"), "-w", "start"], capture_output=True, check=True, env={**os.environ, "LC_ALL": "C"})
        check("health ready after postgres restarts", api("GET", f"/api/engines/{engine}")["status"] == "ready")

        # ---- bootstrap again: idempotent, keeps cluster and password; then a lost password is reset
        pg_version_file = data_dir / "PG_VERSION"
        marker = pg_version_file.stat().st_ino
        poll = bootstrap(host_id, {"components": ["postgres"], "postgres_port": pg_port}, "re-run")
        check("re-running the postgres bootstrap succeeds", poll["run"]["status"] == "success", f"{poll['run']['error']}\n{poll['full_log'][-800:]}")
        check("re-run keeps the cluster and the password", pg_version_file.stat().st_ino == marker and store.worker_secrets(host_id).get("postgres_password") == pw
              and "cluster exists" in poll["full_log"] and "accepts the Lakehouse password" in poll["full_log"])
        check("table still there after the re-run", sql("select count(*) from lh_check_t")["rows"] == [[2]])
        new_pw = "reset-" + "".join(random.choices("abcdefghijklmnop", k=24))
        store.save_worker(host_id, store.get_worker(host_id) or {}, {"postgres_password": new_pw})
        poll = bootstrap(host_id, {"components": ["postgres"], "postgres_port": pg_port}, "reset")
        check("a stored password that differs from the cluster is converged over the unix socket", poll["run"]["status"] == "success"
              and "resetting it over the unix socket" in poll["full_log"] and new_pw not in poll["full_log"], f"{poll['run']['error']}\n{poll['full_log'][-800:]}")
        check("engine works with the converged password", sql("select count(*) from lh_check_t")["rows"] == [[2]])

        # ---- jobs run on the host
        job = make_job(f"wcheck-stream-{suffix}", [{"task_key": "tick", "type": "shell", "config": {
            "command": "for i in 1 2 3 4 5; do echo tick-$i; sleep 1.5; done; echo whoami=$(id -un) home=$HOME",
            "run_on": {"host": host_id}}}])
        job_ids.append(job)

        def stream_case() -> tuple[dict[str, Any], str, bool]:
            run = api("POST", f"/api/jobs/{job}/run")
            mid, t0 = False, time.time()
            while time.time() - t0 < 60:
                cur = api("GET", f"/api/jobs/runs/{run['id']}")
                text = task_log(run["id"], "tick")
                if cur["status"] == "running" and "tick-1" in text and "tick-5" not in text:
                    mid = True
                if cur["status"] in ("success", "failed", "cancelled"):
                    break
                time.sleep(0.5)
            interrupted_check(cur)
            return cur, task_log(run["id"], "tick"), mid

        cur, text, seen_mid_run = retrying(stream_case)
        check("shell task on the host succeeds", cur["status"] == "success", f"{cur['status']} {cur.get('error')}\n{text}")
        check("log lines streamed while the task was still running", seen_mid_run)
        check("log names the host and shows the remote HOME", f"Running on host {host_name} (127.0.0.1)" in text and f"home={sshd.home}" in text, text[:400])

        job = make_job(f"wcheck-cancel-{suffix}", [{"task_key": "wait", "type": "shell", "config": {
            "command": f"echo started; {SLEEP_MARK}", "run_on": {"host": host_id}}}])
        job_ids.append(job)

        def cancel_case() -> tuple[dict[str, Any], float, bool, bool]:
            subprocess.run(["pkill", "-f", SLEEP_MARK])
            run = api("POST", f"/api/jobs/{job}/run")
            t0 = time.time()
            while "started" not in task_log(run["id"], "wait") and time.time() - t0 < 30:
                time.sleep(0.5)
            running = subprocess.run(["pgrep", "-f", SLEEP_MARK], capture_output=True).returncode == 0
            t_cancel = time.time()
            api("POST", f"/api/jobs/runs/{run['id']}/cancel")
            final = {"status": "running"}
            while time.time() - t_cancel < 40:
                final = api("GET", f"/api/jobs/runs/{run['id']}")
                if final["status"] not in ("pending", "running"):
                    break
                time.sleep(0.3)
            took = time.time() - t_cancel
            interrupted_check(final)
            time.sleep(1)
            return final, took, running, subprocess.run(["pgrep", "-f", SLEEP_MARK], capture_output=True).returncode != 0

        final, took, was_running, gone = retrying(cancel_case)
        check("long shell task is running remotely", was_running)
        check("cancelled run ends 'cancelled' quickly", final["status"] == "cancelled" and took < 15, f"{final['status']} after {took:.1f}s")
        check("the remote process is gone after the cancel", gone)

        job = make_job(f"wcheck-sql-{suffix}", [
            {"task_key": "duck", "type": "sql", "config": {"statement": "select 42 as answer, 'remote' as src", "engine": "duckdb", "run_on": {"host": host_id}}},
            {"task_key": "pg", "type": "sql", "depends_on": ["duck"], "config": {
                "statement": "select count(*) as n from lh_check_t", "engine": "postgres", "run_on": {"host": host_id}}}])
        job_ids.append(job)
        cur = run_job(job)
        duck_log, pg_log = task_log(cur["id"], "duck"), task_log(cur["id"], "pg")
        check("SQL task run_on host with engine duckdb succeeds and prints rows", cur["status"] == "success" and "answer" in duck_log and "42" in duck_log, f"{cur['status']}\n{duck_log}")
        check("SQL task run_on host with engine postgres reads the remote table", cur["status"] == "success" and "\nn\n-\n2" in pg_log, pg_log)

        job = make_job(f"wcheck-dbt-{suffix}", [
            {"task_key": "seed_duck", "type": "dbt", "config": {"command": "seed", "select": "raw_customers", "run_on": {"host": host_id, "dbt_target": "duckdb"}}},
            {"task_key": "count", "type": "sql", "depends_on": ["seed_duck"], "config": {
                "statement": "select count(*) as customers from raw_customers", "engine": "duckdb", "run_on": {"host": host_id}}},
            {"task_key": "seed_pg", "type": "dbt", "depends_on": ["count"], "config": {"command": "seed", "select": "raw_customers", "run_on": {"host": host_id, "dbt_target": "postgres"}}}])
        job_ids.append(job)
        cur = run_job(job, timeout=900)
        seed_log = task_log(cur["id"], "seed_duck")
        check("dbt task run_on host (duckdb target) succeeds with the synced project", cur["status"] == "success" or next(t for t in cur["tasks"] if t["task_key"] == "seed_duck")["status"] == "success",
              f"{cur['status']} {cur.get('error')}\n{seed_log[-1200:]}")
        check("dbt log shows sync, generated profile and a remote dbt run", "Syncing the dbt project" in seed_log and "Generated profiles.yml with target duckdb" in seed_log
              and "Completed successfully" in seed_log, seed_log[-800:])
        check("dbt wrote the seed into the host DuckDB (SQL task sees the rows)", "customers" in task_log(cur["id"], "count") and "0 rows" not in task_log(cur["id"], "count"), task_log(cur["id"], "count"))
        pg_seed = task_log(cur["id"], "seed_pg")
        check("dbt task with the postgres target succeeds on the host", next(t for t in cur["tasks"] if t["task_key"] == "seed_pg")["status"] == "success" and "Generated profiles.yml with target postgres" in pg_seed,
              pg_seed[-1200:])
        check("the generated profile password never appears in a job log", pw not in pg_seed and new_pw not in pg_seed)
        remote_tables = api("POST", "/api/sql/execute", json={"statement": "select count(*) from analytics.raw_customers", "engine": engine})
        check("dbt seed landed in PostgreSQL schema analytics (visible through the engine)", remote_tables["rows"][0][0] > 0, str(remote_tables))
        check("synced project lives under the temporary HOME", (sshd.home / ".lakehouse" / "projects" / "lakehouse" / "dbt_project.yml").exists())

        bad = http.post("/api/jobs", json={"name": f"wcheck-bad-{suffix}", "tasks": [{"task_key": "x", "type": "shell", "config": {"command": "echo hi"}}]})
        check("a shell task without run_on is rejected (never executed locally)", bad.status_code == 422, bad.text[:200])
        bad = http.post("/api/jobs", json={"name": f"wcheck-bad-{suffix}", "tasks": [{"task_key": "x", "type": "sql", "config": {
            "statement": "select 1", "engine": "spark", "run_on": {"host": host_id}}}]})
        check("SQL run_on with an unsupported engine is rejected", bad.status_code == 422, bad.text[:200])
        bad = http.post("/api/jobs", json={"name": f"wcheck-bad-{suffix}", "tasks": [{"task_key": "x", "type": "shell", "config": {"command": "echo hi", "run_on": {"host": "c_nope"}}}]})
        check("run_on an unknown host is rejected", bad.status_code == 422 and "does not exist" in bad.text, bad.text[:200])
        meta = api("GET", "/api/jobs/meta")
        check("/api/jobs/meta lists the host with capabilities", any(h["id"] == host_id and h["capabilities"]["dbt"] and h["capabilities"]["postgres"] for h in meta["hosts"]), str(meta["hosts"]))
        entries = api("GET", "/api/settings/audit", params={"q": host_name, "limit": 500})["items"]
        acts = {(e["action"], (e["details"] or {}).get("phase"), e["outcome"]) for e in entries}
        check("audit: host.bootstrap start and finish entries (success) recorded", ("host.bootstrap", "start", "success") in acts and ("host.bootstrap", "finish", "success") in acts, str(sorted(acts, key=str)))
        remote = [e for e in entries if e["action"] == "job.remote_run"]
        check("audit: job.remote_run recorded for shell, sql and dbt tasks without command text",
              {"shell", "sql", "dbt"} <= {e["details"]["task_type"] for e in remote} and "tick-" not in str(remote) and SLEEP_MARK not in str(remote) and any(e["outcome"] == "failed" for e in remote), str(remote)[:600])

        # ---- a cancelled bootstrap (spark: the pyspark download is the long step)
        run = api("POST", f"/api/remote/hosts/{host_id}/bootstrap", json={"components": ["spark"]})["run_id"]
        t0 = time.time()
        while time.time() - t0 < 120:
            p = api("GET", f"/api/remote/hosts/{host_id}/bootstrap/{run}")
            if "Install pyspark" in p["log"] or p["run"]["status"] != "running":
                break
            time.sleep(1)
        if p["run"]["status"] == "running":
            t_cancel = time.time()
            api("POST", f"/api/remote/hosts/{host_id}/bootstrap/{run}/cancel")
            while p["run"]["status"] == "running" and time.time() - t_cancel < 40:
                time.sleep(0.5)
                p = api("GET", f"/api/remote/hosts/{host_id}/bootstrap/{run}")
            check("cancelling a running bootstrap ends it 'cancelled' quickly", p["run"]["status"] == "cancelled" and time.time() - t_cancel < 30,
                  f"{p['run']['status']} after {time.time() - t_cancel:.1f}s")
        else:
            info(f"spark bootstrap ended on its own with status {p['run']['status']}: {p['run']['error']}")

        # ---- spark (local mode) through the API, needs a JDK 17+ on this machine and PyPI
        poll = bootstrap(host_id, {"components": ["spark"], "spark_mode": "local"}, "spark")
        spark_checks = [c for c in ((api("GET", f"/api/remote/hosts/{host_id}")["worker"] or {}).get("last_verified") or {}).get("checks", []) if c["name"].startswith("spark")]
        check("spark (local mode) bootstrap succeeds and spark.range(5).count() verifies", poll["run"]["status"] == "success" and bool(spark_checks) and all(c["ok"] for c in spark_checks),
              f"{poll['run']['error']}\n{poll['full_log'][-1500:]}")
        return 0
    except Exception as e:  # noqa: BLE001 - report and fall through to the teardown
        check("no unexpected exception", False, f"{type(e).__name__}: {e}")
        traceback.print_exc()
        return 1
    finally:
        teardown(tmp, sshd, host_id, host_name, engine, job_ids, cron_before, real_state_before, pg_port)


def teardown(tmp: Path, sshd: Sshd, host_id: str | None, host_name: str, engine: str, job_ids: list[int], cron_before: tuple[int, str],
             real_state_before: bool, pg_port: int) -> None:
    print("--- teardown", flush=True)
    for jid in job_ids:
        try:
            http.delete(f"/api/jobs/{jid}")
        except Exception as e:  # noqa: BLE001
            check(f"delete job {jid}", False, str(e))
    if host_id:
        try:
            api("DELETE", f"/api/clouds/{host_id}")
            names = [e["name"] for e in api("GET", "/api/engines")["engines"]]
            check("deleting the host removed its engine", engine not in names)
            check("deleting the host removed its worker record and runs", store.get_worker(host_id) is None and store.list_runs(host_id) == [])
        except Exception as e:  # noqa: BLE001
            check("delete the host through the API", False, str(e))
    data = tmp / "home" / ".lakehouse" / "postgres" / "data"
    if data.exists():
        for ctl in sorted(Path("/opt/homebrew/opt").glob("postgresql@*/bin/pg_ctl"), reverse=True):
            subprocess.run([str(ctl), "-D", str(data), "-m", "immediate", "-w", "stop"], capture_output=True)
    if sshd.proc is not None:
        sshd.kill_sessions()
    sshd.stop()
    left = subprocess.run(["pgrep", "-f", str(tmp)], capture_output=True, text=True).stdout.split()
    for pid in left:
        if int(pid) != os.getpid():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
    time.sleep(0.5)
    check("no process of the test is left running", not [p for p in subprocess.run(["pgrep", "-f", str(tmp)], capture_output=True, text=True).stdout.split() if int(p) != os.getpid()])
    restore_crontab(cron_before)
    check("crontab restored to its original content", crontab_text() == cron_before)
    check("real ~/.lakehouse was not created or touched", (REAL_HOME / ".lakehouse").exists() == real_state_before)
    try:
        db = sqlite3.connect(HISTORY_DB, timeout=15)
        db.execute("delete from history where engine = ?", (engine,))
        db.commit()
        db.close()
    except sqlite3.Error as e:
        info(f"could not clean SQL history rows: {e}")
    shutil.rmtree(tmp, ignore_errors=True)
    check("temp dir removed", not tmp.exists())


if __name__ == "__main__":
    code = main()
    failed = [n for ok, n in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    for n in failed:
        print(f"FAILED: {n}")
    sys.exit(1 if failed or code else 0)
