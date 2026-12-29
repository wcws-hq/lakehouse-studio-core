# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Seed of the `compute` area for scripts/check_pagination.py: jobs, alerts, dashboards, apps, git, workspace, sharing, outbound webhooks, warehouses, serverless pools,
cloud connections and SSH hosts, backups, the marketplace and Managed PostgreSQL. Every list gets more than 25 rows where it can be created."""
import atexit
import os
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

N = 28
_STATE: dict = {}  # what one part leaves for a later one (the sharing recipients are the marketplace providers)


def _wait_run(ctx, run_id: int, seconds: float = 60) -> dict:
    end = time.time() + seconds
    run: dict = {}
    while time.time() < end:
        run = ctx.get(f"/api/jobs/runs/{run_id}").json()
        if run["status"] not in ("pending", "running"):
            return run
        time.sleep(0.15)
    return run


def _bind(ctx, templates: list[str], name: str, value: str) -> None:
    """Bind a path parameter for these routes only (the name `rid`, `pid`, `run_id` means different objects in different areas)."""
    for t in templates:
        ctx.bind[f"{t}:{name}"] = value


def _accepted(ctx, path: str, body: dict) -> dict:
    """POST that answers 202 (a background run) and ctx.post, which takes 200 and 201 only, would refuse."""
    r = ctx.client.post(path, headers=ctx.OWNER, json=body)
    if r.status_code not in (200, 201, 202):
        raise RuntimeError(f"POST {path} -> {r.status_code} {r.text[:120]}")
    return r.json()


def _step(ctx, name: str, fn) -> None:
    try:
        fn()
    except Exception as e:  # noqa: BLE001 - a part that cannot be seeded here is reported, the other parts still run
        ctx.notes.append(f"compute seed {name}: {type(e).__name__}: {str(e)[:140]}")


# ------------------------------------------------------------------------------------------------------------------------------------------------ jobs

def jobs(ctx) -> None:
    from app.stores import jobs as jobs_store

    sql_job = {"name": "cmp quick sql", "tasks": [{"task_key": "t", "type": "sql", "depends_on": [], "config": {"statement": "select 1", "engine": "duckdb"}}]}
    job = ctx.post("/api/jobs", sql_job)
    ids: list[int] = []

    def one(i: int):
        run = ctx.post(f"/api/jobs/{job['id']}/run", {"parameters": {}})
        ids.append(run["id"])
        return _wait_run(ctx, run["id"])["status"] != "pending"

    ctx.seed("job runs", one)
    inputs = "[" + ",".join(f'"v{i:02d}"' for i in range(N)) + "]"
    each = {"name": "cmp for each", "tasks": [{"task_key": "per", "type": "for_each", "depends_on": [], "config": {
        "inputs": inputs, "concurrency": 8, "task": {"task_key": "work", "type": "sql", "config": {"statement": "select '{{input}}' as v", "engine": "duckdb"}}}}]}
    made = ctx.post("/api/jobs", each)
    run = ctx.post(f"/api/jobs/{made['id']}/run", {"parameters": {}})
    done = _wait_run(ctx, run["id"], 120)
    t = "/api/jobs/runs/{run_id}/tasks/{task_key}/iterations"
    _bind(ctx, [t], "run_id", str(run["id"]))
    _bind(ctx, [t], "task_key", "per")
    if done["status"] != "success":
        ctx.notes.append(f"compute seed: the for each run ended {done['status']}")
        return
    # the list is read filtered to `success`; the first two iterations are failed now and turn to success one at a time, which is how a row arrives at the head of that filter
    waiting = ["per#0", "per#1"]
    for key in waiting:
        jobs_store.update_task(run["id"], key, status="failed")
    ctx.query[t] = {"status": "success"}
    ctx.arrive[t] = lambda: jobs_store.update_task(run["id"], waiting.pop(0), status="success")


# ------------------------------------------------------------------------------------------------------------------------------------------------ alerts

def alerts(ctx) -> None:
    queries = ctx.get("/api/queries").json()["items"]
    qid = queries[0]["id"]
    made: list[dict] = []

    def alert(i: int):
        made.append(ctx.post("/api/alerts", {"name": f"cmp alert {i:02d}", "query_id": qid, "operator": "is_not_null"}))

    ctx.seed("alerts", alert)
    first = made[0]["id"]
    ctx.seed("alert evaluations", lambda i: ctx.client.post(f"/api/alerts/{first}/evaluate", headers=ctx.OWNER).raise_for_status())
    ctx.seed("alert destinations", lambda i: ctx.post(f"/api/alerts/{first}/destinations", {"label": f"hook {i:02d}", "url": f"json://example.com/hook{i:02d}"}))
    _bind(ctx, ["/api/alerts/{alert_id}/destinations", "/api/alerts/{alert_id}/evaluations"], "alert_id", first)


# ------------------------------------------------------------------------------------------------------------------------------------------------ dashboards

def dashboards(ctx) -> None:
    def definition(i: int) -> dict:
        return {"version": 2, "datasets": [{"id": "d1", "name": "numbers", "sql": "select 1 as a", "catalog": "", "schema": "", "params": []}],
                "pages": [{"id": "p1", "name": f"Page {i:02d}", "widgets": []}], "global_filters": [], "settings": {"canvas_width": "fluid"}}

    made: list[dict] = []
    ctx.seed("dashboards", lambda i: made.append(ctx.post("/api/dashboards", {"name": f"cmp dashboard {i:02d}", "draft": definition(i)})))
    ctx.seed("dashboard schedules", lambda i: ctx.post(f"/api/dashboards/{made[0]['id']}/schedules", {"name": f"cmp schedule {i:02d}", "cron": f"{i} 9 * * *", "timezone": "UTC"}), 10)
    _bind(ctx, ["/api/dashboards/{dash_id}/schedules"], "dash_id", made[0]["id"])
    ctx.seed("notification destinations", lambda i: ctx.post("/api/settings/notification-destinations", {"name": f"cmp destination {i:02d}", "url": f"json://example.com/dest{i:02d}"}))


# ------------------------------------------------------------------------------------------------------------------------------------------------ apps

def apps(ctx) -> None:
    from app.stores import apps as apps_store

    made: list[dict] = []
    ctx.seed("apps", lambda i: made.append(ctx.post("/api/apps", {"name": f"cmp app {i:02d}", "kind": ("flask", "fastapi", "streamlit")[i % 3]})))
    first = made[0]["id"]

    def deployment(i: int):
        d = apps_store.add_deployment(first, "manual")
        apps_store.finish_deployment(d["id"], "succeeded" if i % 2 else "failed", None, None if i % 2 else "seeded failure")

    ctx.seed("app deployments", deployment)

    def file(i: int):
        r = ctx.client.put(f"/api/apps/{first}/files/pages/page_{i:02d}.py", headers=ctx.OWNER, json={"content": f"print({i})\n"})
        assert r.status_code == 200, r.text[:100]

    ctx.seed("app files", file)
    _bind(ctx, ["/api/apps/{app_id}/deployments", "/api/apps/{app_id}/files"], "app_id", first)
    ctx.arrive["/api/apps/{app_id}/deployments"] = lambda: apps_store.add_deployment(first, "manual")


# ------------------------------------------------------------------------------------------------------------------------------------------------ git

def _sh(*cmd: str, cwd: str | None = None) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "seed", "GIT_AUTHOR_EMAIL": "s@example.com", "GIT_COMMITTER_NAME": "seed", "GIT_COMMITTER_EMAIL": "s@example.com"}
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout


def git(ctx) -> None:
    from app.stores import git as git_store

    root = tempfile.mkdtemp(prefix="lh-pagseed-git-")
    atexit.register(shutil.rmtree, root, True)
    bare, work = f"{root}/remote.git", f"{root}/work"
    _sh("git", "init", "--bare", "-q", "-b", "main", bare)
    _sh("git", "clone", "-q", bare, work)
    for i in range(N + 5):  # a long history
        (Path(work) / f"history_{i:02d}.txt").write_text(f"{i}\n")
        _sh("git", "add", "-A", cwd=work)
        _sh("git", "commit", "-q", "-m", f"commit {i:02d}", cwd=work)
    (Path(work) / "dir").mkdir()
    for i in range(N):  # one commit that touches many files: the files of a commit
        (Path(work) / "dir" / f"bulk_{i:02d}.txt").write_text(f"bulk {i}\n")
    _sh("git", "add", "-A", cwd=work)
    _sh("git", "commit", "-q", "-m", "bulk", cwd=work)
    _sh("git", "push", "-q", "origin", "main", cwd=work)
    for i in range(N):
        _sh("git", "branch", f"feature/b{i:02d}", cwd=work)
    _sh("git", "push", "-q", "origin", "--all", cwd=work)
    sha = _sh("git", "rev-parse", "HEAD", cwd=work).strip()
    url = f"file://{bare}"

    made: list[dict] = []
    ctx.seed("git repos", lambda i: made.append(ctx.post("/api/git/repos", {"url": url, "name": f"cmp repo {i:02d}"})), N)
    rid = made[0]["id"]

    def untracked(i: int):
        r = ctx.client.post(f"/api/git/repos/{rid}/file", headers=ctx.OWNER, json={"path": f"new/untracked_{i:02d}.txt", "content": "x\n"})
        assert r.status_code == 201, r.text[:100]

    ctx.seed("git untracked files", untracked)
    ctx.seed("git credentials", lambda i: ctx.post("/api/git/credentials", {"name": f"cmp credential {i:02d}", "provider": "generic", "host": f"git{i:02d}.example.com", "username": "me",
                                                                              "secret": f"token-value-{i:02d}-" + "x" * 20}))
    jobs = ctx.get("/api/jobs").json()
    ctx.seed("git triggers", lambda i: ctx.client.put(f"/api/git/repos/{rid}/triggers/{jobs[i]['id']}", headers=ctx.OWNER, json={"branches": ["main"]}).raise_for_status())
    ctx.seed("git deliveries", lambda i: git_store.record_delivery(rid, "github", f"seed-{i:02d}", "push", "main", sha, "octo", "accepted", None, []))
    arrived: list[int] = []

    def commit_arrives() -> None:
        path = f"new/arrived_{len(arrived):02d}.txt"
        arrived.append(1)
        for step, body in ((f"/api/git/repos/{rid}/file", {"path": path, "content": "x\n"}), (f"/api/git/repos/{rid}/stage", {"paths": [path]}),
                           (f"/api/git/repos/{rid}/commit", {"message": f"arrived {path}"})):
            r = ctx.client.post(step, headers=ctx.OWNER, json=body)
            assert r.status_code in (200, 201), f"{step} {r.status_code} {r.text[:100]}"

    ctx.arrive["/api/git/repos/{rid}/log"] = commit_arrives
    ctx.arrive["/api/git/repos/{rid}/deliveries"] = lambda: git_store.record_delivery(rid, "github", "seed-arrived", "push", "main", sha, "octo", "accepted", None, [])
    t = ["/api/git/repos/{rid}/status", "/api/git/repos/{rid}/branches", "/api/git/repos/{rid}/deliveries", "/api/git/repos/{rid}/log", "/api/git/repos/{rid}/tree",
         "/api/git/repos/{rid}/commits/{sha}"]
    _bind(ctx, t, "rid", rid)
    _bind(ctx, ["/api/git/repos/{rid}/commits/{sha}"], "sha", sha)


# ------------------------------------------------------------------------------------------------------------------------------------------------ workspace

def workspace(ctx) -> None:
    ctx.seed("workspace folders", lambda i: ctx.post("/api/workspace/nodes", {"parent_id": "home", "name": f"cmp folder {i:02d}", "kind": "folder"}))
    nb = ctx.post("/api/workspace/nodes", {"parent_id": "home", "name": "cmp commented notebook", "kind": "notebook"})
    cell = ctx.get(f"/api/workspace/nodes/{nb['id']}").json()["content"]["cells"][0]["id"]
    ctx.seed("notebook comments", lambda i: ctx.post(f"/api/workspace/notebooks/{nb['id']}/comments", {"cell_id": cell, "text": f"comment {i:02d}"}))
    # a kernel with 28 variables: the cell runs in the owner's own kernel of this notebook (a real worker process)
    r = ctx.client.post(f"/api/workspace/notebooks/{nb['id']}/run", headers=ctx.OWNER, json={"code": "for _i in range(28):\n    globals()[f'pagvar_{_i:02d}'] = _i\n", "op": "python"})
    if r.status_code != 200 or '"error": {' in r.text:
        ctx.notes.append(f"compute seed: kernel cell answered {r.status_code} {r.text[-160:]!r}")
    _bind(ctx, ["/api/workspace/notebooks/{node_id}/comments", "/api/workspace/notebooks/{node_id}/kernel/variables"], "node_id", nb["id"])


# ------------------------------------------------------------------------------------------------------------------------------------------------ sharing

def sharing(ctx) -> None:
    from app.stores import sharing as sharing_store

    tables: list[str] = []

    def table(i: int):
        r = ctx.post("/api/delta/tables", {"schema_name": "main", "name": f"cmp_shared_{i:02d}", "query": f"select {i} as id, 'a' as v"})
        tables.append(r["fqn"])

    ctx.seed("delta tables", table)
    wide = ctx.post("/api/delta/tables", {"schema_name": "main", "name": "cmp_wide", "query": "select " + ", ".join(f"{i} as c{i:02d}" for i in range(N))})  # 28 columns: the marketplace column list
    tables.append(wide["fqn"])
    shares: list[dict] = []
    ctx.seed("shares", lambda i: shares.append(ctx.post("/api/sharing/shares", {"name": f"cmp_share_{i:02d}"})))
    for fqn in tables:
        ctx.post(f"/api/sharing/shares/{shares[0]['id']}/tables", {"table": fqn, "name": fqn.split(".")[-1], "schema_name": "cmp"}, None)
    recipients: list[dict] = []
    issued: list[dict] = []
    ctx.seed("recipients", lambda i: issued.append(ctx.post("/api/sharing/recipients", {"name": f"cmp_recipient_{i:02d}"})))
    recipients = [x["recipient"] for x in issued]
    for s in shares:  # recipient 0 reads every share, share 0 is read by every recipient
        r = ctx.client.put(f"/api/sharing/shares/{s['id']}/recipients/{recipients[0]['id']}", headers=ctx.OWNER)
        assert r.status_code == 204, r.text[:100]
    for rc in recipients[1:]:
        ctx.client.put(f"/api/sharing/shares/{shares[0]['id']}/recipients/{rc['id']}", headers=ctx.OWNER)
    ctx.seed("sharing activity", lambda i: sharing_store.log_activity(recipient_id=recipients[0]["id"], recipient=recipients[0]["name"], share=shares[0]["name"], schema="cmp",
                                                                      table=f"cmp_shared_{i:02d}", operation="query", status=200, rows=1, files=1, bytes_=10, ip="127.0.0.1"), 30)
    _bind(ctx, ["/api/sharing/shares/{share_id}"], "share_id", shares[0]["id"])
    _bind(ctx, ["/api/sharing/recipients/{recipient_id}"], "recipient_id", recipients[0]["id"])
    _STATE.update(issued=issued, shares=shares, tables=tables)


# ------------------------------------------------------------------------------------------------------------------------------------------------ outbound webhooks

def webhooks(ctx) -> None:
    from app.ops import webhooks as hooks

    os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = ",".join(filter(None, [os.environ.get("LAKEHOUSE_FETCH_ALLOW_HOSTS", ""), "127.0.0.1"]))  # a receiver on this machine that refuses the connection
    ctx.seed("outbound webhook subscriptions", lambda i: ctx.post("/api/outbound-webhooks/subscriptions", {"name": f"cmp hook {i:02d}", "url": f"http://127.0.0.1:9/hook{i:02d}",
                                                                                                        "events": ["job.failed"], "enabled": i != 0}))
    ctx.seed("outbound webhook deliveries", lambda i: hooks.enqueue_event("job.failed", {"title": f"seed {i:02d}"}) or False, 4)


# ------------------------------------------------------------------------------------------------------------------------------------------------ warehouses

def warehouses(ctx) -> None:
    from app.stores import settings as settings_store

    made: list[dict] = []
    ctx.seed("warehouses", lambda i: made.append(ctx.post("/api/warehouses", {"name": f"cmp warehouse {i:02d}", "engine": "duckdb"})))
    users = [u for u in settings_store.list_principals("user") if u["username"].startswith("seed")][:N]
    entries = [{"principal_kind": "user", "principal_id": u["id"], "level": "CAN_USE"} for u in users]
    r = ctx.client.put(f"/api/warehouses/{made[0]['id']}/permissions", headers=ctx.OWNER, json={"entries": entries})
    assert r.status_code == 200, r.text[:150]
    _bind(ctx, ["/api/warehouses/{wid}/permissions"], "wid", made[0]["id"])


# ------------------------------------------------------------------------------------------------------------------------------------------------ serverless

def serverless(ctx) -> None:
    from app.stores import serverless as sstore

    pools: list[dict] = []
    ctx.seed("serverless pools", lambda i: pools.append(ctx.post("/api/serverless/pools", {"name": f"cmp-pool-{i:02d}", "kind": "local", "config": {}})))
    pid = pools[0]["id"]
    ctx.seed("serverless events", lambda i: sstore.add_event(pid, None, "pool.note", f"seed event {i:02d}", {}))
    ctx.seed("serverless runs", lambda i: sstore.create_run(pid, "sql", f"seed run {i:02d}", "owner"))
    _bind(ctx, ["/api/serverless/pools/{pid}/events", "/api/serverless/pools/{pid}/runs"], "pid", pid)
    ctx.arrive["/api/serverless/pools/{pid}/events"] = lambda: sstore.add_event(pid, None, "pool.note", "seed event that arrives between pages", {})
    ctx.arrive["/api/serverless/pools/{pid}/runs"] = lambda: sstore.create_run(pid, "sql", "seed run that arrives between pages", "owner")


# ------------------------------------------------------------------------------------------------------------------------------------------------ cloud connections and hosts

def clouds(ctx) -> None:
    ctx.skip["/api/instances"] = "listing instances calls each cloud provider's API with real credentials; there is no cloud account or network here, so every connection answers an error and none lists a machine"
    ctx.skip["/api/remote/hosts/{connection_id}/tunnels"] = "tunnels are live SSH port forwards held by an open SSH session to a real host; the seeded hosts (documentation addresses) cannot be reached"
    ctx.seed("cloud connections", lambda i: ctx.post("/api/clouds", {"name": f"cmp-cloud-{i:02d}", "provider": ("digitalocean", "hetzner", "linode", "vultr")[i % 4],
                                                                       "values": {"token": f"tok-{i:02d}-" + "x" * 30}, "verify": False}))
    ctx.seed("ssh hosts", lambda i: ctx.post("/api/clouds", {"name": f"cmp-host-{i:02d}", "provider": "custom", "verify": False,
                                                               "values": {"host": f"203.0.113.{i + 1}", "port": 22, "username": "ubuntu", "auth_method": "password",
                                                                          "password": f"pw-{i:02d}-xxxxxxxx", "trust_on_first_use": True}}))


# ------------------------------------------------------------------------------------------------------------------------------------------------ backups

def backups(ctx) -> None:
    from app.ops import backups as ops_backups

    ctx.seed("backups", lambda i: ops_backups.run(ops_backups.current(), kind="manual", actor="owner", include_delta=False, include_secrets=False, passphrase=None, note=f"seed {i:02d}"))


# ------------------------------------------------------------------------------------------------------------------------------------------------ marketplace

def marketplace(ctx) -> None:
    """The providers are this application's own Delta Sharing server (the shares and recipients seeded above) answering on a real port; the delta-sharing client needs HTTP."""
    import socket
    import threading

    import uvicorn

    from app.main import app
    from app.sharing import signing
    from app.stores import sharing as sharing_store

    issued = _STATE["issued"]
    os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = ",".join(filter(None, [os.environ.get("LAKEHOUSE_FETCH_ALLOW_HOSTS", ""), "127.0.0.1"]))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="warning"))
    threading.Thread(target=server.run, daemon=True, name="pagination-seed-sharing").start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    endpoint = f"http://127.0.0.1:{port}/api/sharing/delta"
    tokens = []
    for x in issued:  # the activation link is rate limited per address and a test token lives five minutes: store the token an opened link would have delivered
        token = signing.new_token()
        with sharing_store._db() as c:  # noqa: SLF001
            sharing_store._insert_token(c, x["recipient"]["id"], token, "recipient", datetime.now(timezone.utc), None, None)  # noqa: SLF001
        tokens.append(token)
    ctx.seed("marketplace providers", lambda i: ctx.post("/api/marketplace/providers", {"name": f"cmp provider {i:02d}", "profile": {"shareCredentialsVersion": 1, "endpoint": endpoint, "bearerToken": tokens[i]}}))
    provider = ctx.get("/api/marketplace/providers").json()["items"][-1]["id"]
    share = _STATE["shares"][0]["name"]
    ctx.query["/api/marketplace/providers/{provider_id}/table"] = {"share": share, "schema": "cmp", "table": "cmp_wide"}
    _bind(ctx, ["/api/marketplace/providers/{provider_id}/tables", "/api/marketplace/providers/{provider_id}/table"], "provider_id", provider)
    tables = [t.split(".")[-1] for t in _STATE["tables"]]  # the last one is the wide table
    ctx.seed("marketplace installs", lambda i: ctx.post(f"/api/marketplace/providers/{provider}/install", {"share": share, "schema": "cmp", "table": tables[i],
                                                                                                         "target_schema": f"mkt_{i:02d}", "target_table": f"installed_{i:02d}"}))


# ------------------------------------------------------------------------------------------------------------------------------------------------ Managed PostgreSQL

def lakebase(ctx) -> None:
    """The managed local PostgreSQL cluster (initdb and pg_ctl are installed here): databases, schemas, tables, statements, pgBackRest backups and restores into clones."""
    from app.lakebase import instances as lb_instances
    from app.lakebase import sql as lbsql

    base = "/api/lakebase/postgres"
    ctx.post(f"{base}/start", {})
    inst = lb_instances.get("postgres")
    ctx.seed("lakebase databases", lambda i: ctx.post(f"{base}/databases", {"name": f"cmpdb_{i:02d}"}))
    ctx.seed("lakebase schemas", lambda i: ctx.post(f"{base}/databases/cmpdb_00/schemas", {"name": f"cmp_s{i:02d}"}))
    ctx.seed("lakebase tables", lambda i: lbsql.execute(inst, f"create table public.cmp_t{i:02d} (id int primary key, note text)"))

    # pg_stat_statements is loaded at server start: preload it, restart, install it, then run distinct statements so that there is a top list
    ctx.post(f"{base}/extensions/preload", {"library": "pg_stat_statements", "enabled": True})
    ctx.post(f"{base}/extensions/restart", {"confirm": True})
    ctx.post(f"{base}/extensions", {"name": "pg_stat_statements"})
    ctx.seed("lakebase statements", lambda i: lbsql.execute(inst, f"select count(*) from public.cmp_t{i:02d}"))  # one statement per table: the alias of a column is not part of a statement's identity

    # backups: archiving on, a full backup and incremental ones on top of it, checks, and restores into clones
    backups = f"{base}/backups"
    ctx.client.put(f"{backups}/settings", headers=ctx.OWNER, json={"retention": {"full": 10, "diff": 10, "archive": 10}}).raise_for_status()
    ctx.post(f"{backups}/archiving", {"restart": True})

    def run(kind: str) -> bool:
        started = _accepted(ctx, f"{backups}/run", {"type": kind})
        end = time.time() + 240
        while time.time() < end:
            r = ctx.get(f"{backups}/runs/{started['run']['id']}").json()
            if r["status"] != "running":
                return r["status"] == "ok"
            time.sleep(0.5)
        return False

    ctx.seed("lakebase full backups", lambda i: run("full"), 2)
    ctx.seed("lakebase incremental backups", lambda i: run("incr"), N)
    ctx.seed("lakebase backup checks", lambda i: ctx.post(f"{backups}/check", {}), N)

    def clone(i: int):
        job = _accepted(ctx, f"{backups}/restore", {"mode": "new_instance", "target_type": "latest", "name": f"cmpclone{i}"})["job"]["id"]
        end = time.time() + 240
        while time.time() < end:
            j = ctx.get(f"{backups}/restores/{job}").json()
            if j["status"] != "running":
                return j["status"] != "failed"
            time.sleep(1)
        return False

    ctx.seed("lakebase clones", clone, 4)
    inst_t = ["/api/lakebase/{instance}/backups/list", "/api/lakebase/{instance}/backups/operations", "/api/lakebase/{instance}/backups/restores", "/api/lakebase/{instance}/backups/runs",
              "/api/lakebase/{instance}/data-api/objects", "/api/lakebase/{instance}/data-api/roles", "/api/lakebase/{instance}/databases",
              "/api/lakebase/{instance}/databases/{database}/schemas", "/api/lakebase/{instance}/extensions", "/api/lakebase/{instance}/extensions/pg_stat_statements/top"]
    _bind(ctx, inst_t, "instance", "postgres")
    _bind(ctx, ["/api/lakebase/{instance}/databases/{database}/schemas"], "database", "cmpdb_00")
    ctx.query["/api/lakebase/{instance}/data-api/objects"] = {"schema": "public"}
    # the statistics are live and the reads of the sweep are statements too: rank by calls, and read the list often enough now that its own statements already lead the
    # ranking by a wide margin (they would otherwise climb past the statements of the other routes' sweeps in the middle of this one and reorder the list)
    ctx.query["/api/lakebase/{instance}/extensions/pg_stat_statements/top"] = {"order": "calls"}
    ctx.volatile["/api/lakebase/{instance}/extensions/pg_stat_statements/top"] = "pg_stat_statements are live counters: every request of the sweep is itself a counted statement"
    for _ in range(150):
        ctx.get(f"{base}/extensions/pg_stat_statements/top", order="calls", limit=100)
    for t in ("/api/lakebase/{instance}/extensions/vector/columns", "/api/lakebase/{instance}/extensions/vector/indexes"):
        ctx.skip[t] = "pgvector is not installed for this PostgreSQL 16 server (Homebrew ships it for postgresql@17 only), so the extension cannot be created and there are no vector columns or indexes"


PARTS = (("jobs", jobs), ("alerts", alerts), ("dashboards", dashboards), ("apps", apps), ("git", git), ("workspace", workspace), ("sharing", sharing), ("marketplace", marketplace),
         ("webhooks", webhooks), ("warehouses", warehouses), ("serverless", serverless), ("clouds", clouds), ("backups", backups), ("lakebase", lakebase))


def seed(ctx) -> None:
    for name, fn in PARTS:
        _step(ctx, name, lambda fn=fn: fn(ctx))
