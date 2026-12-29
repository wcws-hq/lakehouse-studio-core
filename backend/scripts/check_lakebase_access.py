#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check that grants and the table access mode apply to every Managed PostgreSQL instance the same way. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_lakebase_access.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled and two real managed
PostgreSQL clusters: the primary `postgres` and a second managed instance `postgres-audit` (what a restored clone is). For each of them, an Analyst
(sql.execute, no grants) is checked against the resolver in both table access modes:

  grants mode   SELECT is refused with the missing privilege named, the table is not in the explorer tree, a SELECT grant opens reading but not writing,
                MODIFY opens writing, a revoke closes it again. Grants and owners are keyed by catalog.schema.table, so a restored clone shares them with the
                instance it came from (the same names hold the same data)
  open mode     a table nobody restricted is readable by the Analyst
  administrator an administrator is never limited
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-lakebase-access-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_PORT_OFFSET"] = "600"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access  # noqa: E402
from app.lakebase import instances  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
INSTANCES = ("postgres", "postgres-audit")
FQN = "lakehouse.public.orders"


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def bearer(p: dict, **kwargs) -> dict[str, str]:
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='lakebase access check', lifetime_days=1, **kwargs)[1]}"}


def sql(client: TestClient, headers: dict[str, str], engine: str, statement: str):
    return client.post("/api/sql/execute", headers=headers, json={"statement": statement, "engine": engine})


def main() -> int:
    client = TestClient(app)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    admin = bearer(owner, all_permissions=True, allow_admin=True)
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == "Analyst")
    analyst_p = settings_store.create_principal("user", "ana@example.com", "ana@example.com", [role_id], [])
    analyst = bearer(analyst_p, all_permissions=True)
    instances.create_clone("audit", "postgres", "access check", "owner")
    for name in INSTANCES:
        started = client.post(f"/api/lakebase/{name}/start", headers=admin)
        check(f"{name}: starts", started.status_code == 200 and started.json()["status"] == "ready", started.text)
        r = sql(client, admin, name, "create table public.orders (id int, amount int)")
        check(f"{name}: administrator creates a table", r.status_code == 200, r.text)
        check(f"{name}: administrator writes", sql(client, admin, name, "insert into public.orders values (1, 10)").status_code == 200)

    data_access.set_mode("grants")
    for name in INSTANCES:
        q = f"select * from {FQN}"
        denied = sql(client, analyst, name, q)
        check(f"{name}/grants: SELECT without a grant is refused", denied.status_code == 403 and "SELECT" in denied.text, denied.text[:200])
        tree = client.get(f"/api/catalog/tree?engine={name}", headers=analyst).json()
        listed = [t["name"] for c in tree["catalogs"] for s in c["schemas"] for t in s["tables"]]
        check(f"{name}/grants: the explorer hides the table", "orders" not in listed, str(listed))
        admin_tree = client.get(f"/api/catalog/tree?engine={name}", headers=admin).json()
        check(f"{name}/grants: the administrator's explorer shows it", "orders" in [t["name"] for c in admin_tree["catalogs"] for s in c["schemas"] for t in s["tables"]])
        check(f"{name}/grants: no engine-internal schema in the explorer", not {s["name"] for c in admin_tree["catalogs"] for s in c["schemas"]} & {"pg_toast", "pg_catalog", "information_schema"})
        check(f"{name}/grants: the plain table list hides it before the grant", "orders" not in [t["name"] for t in client.get(f"/api/catalog/tables?schema=public&engine={name}", headers=analyst).json()])
        for fqn_part in ("lakehouse", "lakehouse.public"):
            client.post(f"/api/catalog/grants?engine={name}", headers=admin, json={"fqn": fqn_part, "principals": ["ana@example.com"], "privileges": ["USE CATALOG" if "." not in fqn_part else "USE SCHEMA"]})
        grant = client.post(f"/api/catalog/grants?engine={name}", headers=admin, json={"fqn": FQN, "principals": ["ana@example.com"], "privileges": ["SELECT"]})
        check(f"{name}/grants: grant is accepted and the mode is reported", grant.status_code == 200 and grant.json()["table_access_mode"] == "grants", grant.text[:200])
        allowed = sql(client, analyst, name, q)
        check(f"{name}/grants: SELECT after the grant", allowed.status_code == 200 and allowed.json()["rows"] == [[1, 10]], allowed.text[:200])
        check(f"{name}/grants: writing still refused", sql(client, analyst, name, "insert into public.orders values (2, 20)").status_code == 403)
        check(f"{name}/grants: the explorer shows the table now", "orders" in [t["name"] for c in client.get(f"/api/catalog/tree?engine={name}", headers=analyst).json()["catalogs"] for s in c["schemas"] for t in s["tables"]])
        listed_after = [t["name"] for t in client.get(f"/api/catalog/tables?schema=public&engine={name}", headers=analyst).json()]
        columns_after = {c["name"] for c in client.get(f"/api/catalog/columns?schema=public&table=orders&engine={name}", headers=analyst).json()}
        check(f"{name}/grants: the plain table and column lists follow the grant too", "orders" in listed_after and {"id", "amount"} <= columns_after, str((listed_after, columns_after)))
        client.post(f"/api/catalog/grants?engine={name}", headers=admin, json={"fqn": FQN, "principals": ["ana@example.com"], "privileges": ["MODIFY"]})
        check(f"{name}/grants: MODIFY opens writing", sql(client, analyst, name, "insert into public.orders values (2, 20)").status_code == 200)
        client.post(f"/api/catalog/grants/revoke?engine={name}", headers=admin, json={"fqn": FQN, "grants": [{"principal": "ana@example.com", "privilege": "SELECT"}, {"principal": "ana@example.com", "privilege": "MODIFY"}]})
        check(f"{name}/grants: revoke closes it again", sql(client, analyst, name, q).status_code == 403)
        check(f"{name}/grants: administrator is never limited", sql(client, admin, name, q).status_code == 200)
        # Clean the grants so the next instance starts from the same state (grants are keyed by name, like every engine's).
        for fqn_part in ("lakehouse", "lakehouse.public"):
            client.post(f"/api/catalog/grants/revoke?engine={name}", headers=admin, json={"fqn": fqn_part, "grants": [{"principal": "ana@example.com", "privilege": "USE CATALOG" if "." not in fqn_part else "USE SCHEMA"}]})

    data_access.set_mode("open")
    for name in INSTANCES:
        opened = sql(client, analyst, name, f"select count(*) from {FQN}")
        check(f"{name}/open: an unrestricted table is readable", opened.status_code == 200, opened.text[:200])
    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        for name in INSTANCES:
            try:
                instances.get(name).engine.stop()
            except Exception:  # noqa: BLE001
                pass
        sys.stdout.flush()
        shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)
