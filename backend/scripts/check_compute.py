#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for compute permissions and serverless pools with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_compute.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME. An administrator, an Editor and a Viewer check that:

  engines        only engines.manage holders start, stop, restart, configure and test engines; unknown engines are 404
  serverless     only engines.manage holders create, change, start, stop and delete pools; stopping a stopped cluster changes nothing (call twice);
                 run logs and output files are visible to pool managers and to the person who started the run, never to other people
  compute policy only administrators create, change, assign and delete compute policies; everyone may read them
"""
import os
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-compute-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.stores import serverless as pools  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> dict[str, str]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='compute check', lifetime_days=1, all_permissions=True, allow_admin=True)[1]}"}


def main() -> int:
    client = TestClient(app)
    settings_store.update_token_policy({"allow_admin_scopes": True})
    admin = person("admin@example.com", "Admin")
    editor = person("editor@example.com", "Editor")
    viewer = person("viewer@example.com", "Viewer")

    # ---- engines
    for who, h in (("editor", editor), ("viewer", viewer)):
        for action in ("start", "stop", "restart"):
            check(f"engines: {who} cannot {action} (403)", client.post(f"/api/engines/chdb/{action}", headers=h).status_code == 403)
        check(f"engines: {who} cannot save config (403)", client.put("/api/engines/chdb/config", headers=h, json={"config": {}}).status_code == 403)
        check(f"engines: {who} cannot test a connection (403)", client.post("/api/engines/chdb/test", headers=h, json={"config": {}}).status_code == 403)
        check(f"engines: {who} may list", client.get("/api/engines", headers=h).status_code == 200)
    check("engines: unknown engine is 404", client.post("/api/engines/nope/start", headers=admin).status_code == 404)
    check("engines: admin starts chdb", client.post("/api/engines/chdb/start", headers=admin).status_code == 200)
    check("engines: starting twice is accepted", client.post("/api/engines/chdb/start", headers=admin).status_code == 200)
    check("engines: admin stops chdb", client.post("/api/engines/chdb/stop", headers=admin).status_code == 200)
    check("engines: stopping twice is accepted", client.post("/api/engines/chdb/stop", headers=admin).status_code == 200)

    # ---- serverless pools
    body = {"name": "check-pool", "kind": "local"}
    check("serverless: editor cannot create a pool (403)", client.post("/api/serverless/pools", headers=editor, json=body).status_code == 403)
    made = client.post("/api/serverless/pools", headers=admin, json=body)
    check("serverless: admin creates a pool", made.status_code == 201)
    pid = made.json()["id"]
    check("serverless: duplicate name is 409", client.post("/api/serverless/pools", headers=admin, json={**body, "name": "CHECK-POOL"}).status_code == 409)
    check("serverless: bad kind is 400", client.post("/api/serverless/pools", headers=admin, json={"name": "x", "kind": "zz"}).status_code == 400)
    check("serverless: editor cannot start, update or delete a pool",
          all(c == 403 for c in (client.post(f"/api/serverless/pools/{pid}/start", headers=editor).status_code,
                                 client.put(f"/api/serverless/pools/{pid}", headers=editor, json={"config": {}}).status_code,
                                 client.delete(f"/api/serverless/pools/{pid}", headers=editor).status_code)))
    check("serverless: everyone may read the pool", client.get(f"/api/serverless/pools/{pid}", headers=viewer).status_code == 200)

    # run logs: a run started by the administrator is hidden from other people
    run_id = pools.create_run(pid, "shell", "manual shell", "admin@example.com")
    check("serverless runs: manager lists the run", any(r["id"] == run_id for r in client.get(f"/api/serverless/pools/{pid}/runs", headers=admin).json()))
    check("serverless runs: viewer does not list it", client.get(f"/api/serverless/pools/{pid}/runs", headers=viewer).json() == [])
    check("serverless runs: viewer cannot read the log (404)", client.get(f"/api/serverless/runs/{run_id}", headers=viewer).status_code == 404)
    check("serverless runs: viewer cannot download output (404)", client.get(f"/api/serverless/runs/{run_id}/artifacts/out.txt", headers=viewer).status_code == 404)
    check("serverless runs: manager reads the log", client.get(f"/api/serverless/runs/{run_id}", headers=admin).status_code == 200)
    own = pools.create_run(pid, "shell", "manual shell", "editor@example.com")
    check("serverless runs: the person who started a run reads its log", client.get(f"/api/serverless/runs/{own}", headers=editor).status_code == 200)
    check("serverless runs: unknown run is 404", client.get("/api/serverless/runs/99999", headers=admin).status_code == 404)

    # stopping a stopped cluster is a no-op
    cluster = pools.create_cluster(pid, "check-cluster", "STOPPED", 0.0, {}, "local worker process")
    pools.set_cluster(cluster["id"], stopped_at="2000-01-01T00:00:00.000+00:00")
    first = client.post(f"/api/serverless/clusters/{cluster['id']}/stop", headers=admin, json={})
    second = client.post(f"/api/serverless/clusters/{cluster['id']}/stop", headers=admin, json={})
    check("serverless: stopping a stopped cluster twice keeps its stop time", first.status_code == second.status_code == 200
          and first.json()["stopped_at"] == second.json()["stopped_at"] == "2000-01-01T00:00:00.000+00:00")
    check("serverless: stopping an unknown cluster is 404", client.post("/api/serverless/clusters/zzz/stop", headers=admin, json={}).status_code == 404)
    check("serverless: a pool with runs in progress cannot be deleted (409)", client.delete(f"/api/serverless/pools/{pid}", headers=admin).status_code == 409)
    for rid in (run_id, own):
        pools.update_run(rid, status="success")
    check("serverless: admin deletes the pool", client.delete(f"/api/serverless/pools/{pid}", headers=admin).status_code == 200)
    check("serverless: deleting twice is 404", client.delete(f"/api/serverless/pools/{pid}", headers=admin).status_code == 404)

    # ---- compute policies
    rule = {"name": "check-policy", "cedar": "forbid (principal, action == Action::\"instance.launch\", resource);"}
    check("policy: editor cannot create (403)", client.post("/api/policies/compute", headers=editor, json=rule).status_code == 403)
    created = client.post("/api/policies/compute", headers=admin, json=rule)
    check("policy: admin creates", created.status_code == 201)
    if created.status_code == 201:
        cid = created.json()["id"]
        check("policy: everyone may read", client.get("/api/policies/compute", headers=viewer).status_code == 200)
        check("policy: viewer cannot change, assign or delete",
              all(c == 403 for c in (client.put(f"/api/policies/compute/{cid}", headers=viewer, json={"enabled": False}).status_code,
                                     client.put(f"/api/policies/compute/{cid}/assignments", headers=viewer, json={"entries": []}).status_code,
                                     client.delete(f"/api/policies/compute/{cid}", headers=viewer).status_code)))
        check("policy: admin deletes", client.delete(f"/api/policies/compute/{cid}", headers=admin).status_code == 200)
        check("policy: deleting twice is 404", client.delete(f"/api/policies/compute/{cid}", headers=admin).status_code == 404)

    print(f"\n{len(failures)} failure(s)" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
