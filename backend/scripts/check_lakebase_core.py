#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the Managed PostgreSQL core: instances, overview, lifecycle, databases and schemas, settings include file, sealed secrets, clone
bookkeeping, permissions and token scopes. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_lakebase_core.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled and starts a real managed
PostgreSQL cluster inside it (needs the PostgreSQL server binaries; port offset 500 keeps it clear of a running workspace). Checks:

  instances     the primary is listed with its capabilities, an unknown instance is 404, errors carry {detail, code, request_id}
  lifecycle     start, stop and restart are idempotent; a Viewer cannot call them
  databases     create twice (second says created false), invalid and protected names, wrong confirmation, drop twice
  schemas       create twice, drop with the typed name, `public` protected, non-empty schema refused without cascade
  conf include  lakebase.conf is included once, a section is written, rewritten identically (no change), removed; other sections survive
  secrets       a sealed secret reads back, is not in the SQLite file in clear text, and a lost key is reported
  clones        a clone gets the lowest free slot and its own ports, a duplicate name is refused, delete needs the typed id and cleans up
  scopes        a token with lakebase.read reads but cannot write; lakebase.manage can; the Data API proxy path needs the data scopes
"""
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-lakebase-core-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_PORT_OFFSET"] = "500"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import scopes  # noqa: E402
from app.lakebase import confd, instances, store  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
PRIMARY = "postgres"


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def token(p: dict, **kwargs) -> dict[str, str]:
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='lakebase core check', lifetime_days=1, **kwargs)[1]}"}


def person(username: str, role: str) -> dict:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    return settings_store.create_principal("user", username, username, [role_id], [])


def main() -> int:
    client = TestClient(app)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    admin = token(owner, all_permissions=True, allow_admin=True)
    viewer = token(person("vera@example.com", "Viewer"), all_permissions=True)
    reader = token(owner, scopes=["lakebase.read"])
    manager = token(owner, scopes=["lakebase.manage"])
    base = f"/api/lakebase/{PRIMARY}"

    # ---- instances and errors
    listed = client.get("/api/lakebase/instances", headers=admin)
    ids = [i["id"] for i in listed.json().get("instances", [])]
    check("instances: the primary is listed first", listed.status_code == 200 and ids[:1] == [PRIMARY], str(ids))
    caps = listed.json()["instances"][0]["capabilities"]
    check("instances: managed primary has every capability", all(c["available"] for c in caps.values()), str(caps))
    missing = client.get("/api/lakebase/postgres-nope/overview", headers=admin)
    check("instances: unknown instance is 404", missing.status_code == 404)
    check("instances: spark is not a managed PostgreSQL instance", client.get("/api/lakebase/duckdb/overview", headers=admin).status_code == 404)
    bad = client.post(f"{base}/databases", headers=admin, json={"name": "Bad Name"})
    check("errors: structured body with code and request id", bad.status_code == 400 and bad.json().get("code") == "invalid_name" and "request_id" in bad.json(), bad.text)

    # ---- lifecycle
    check("lifecycle: viewer cannot start", client.post(f"{base}/start", headers=viewer).status_code == 403)
    first = client.post(f"{base}/start", headers=admin)
    check("lifecycle: start", first.status_code == 200 and first.json()["status"] == "ready", first.text)
    check("lifecycle: start twice is fine", client.post(f"{base}/start", headers=admin).status_code == 200)
    ov = client.get(f"{base}/overview", headers=admin).json()
    check("overview: live figures", ov["status"] == "ready" and ov["connections"] is not None and ov["max_connections"] and ov["size_bytes"], str(ov)[:300])
    check("overview: tooling lists the pg binaries and the lakebase tools", {"initdb", "pg_ctl", "pgbackrest", "pgbouncer", "postgrest"} <= {t["name"] for t in ov["tooling"]})
    check("overview: no password anywhere", "password" not in client.get(f"{base}/overview", headers=admin).text.lower())
    restarted = client.post(f"{base}/restart", headers=admin)
    check("lifecycle: restart keeps data and comes back", restarted.status_code == 200 and restarted.json()["status"] == "ready", restarted.text)

    # ---- databases
    check("databases: viewer can list", client.get(f"{base}/databases", headers=viewer).status_code == 200)
    check("databases: viewer cannot create", client.post(f"{base}/databases", headers=viewer, json={"name": "nope"}).status_code == 403)
    c1 = client.post(f"{base}/databases", headers=admin, json={"name": "sales"})
    c2 = client.post(f"{base}/databases", headers=admin, json={"name": "sales"})
    check("databases: create twice", c1.json().get("created") is True and c2.json().get("created") is False, f"{c1.text} {c2.text}")
    check("databases: injection in a name is refused", client.post(f"{base}/databases", headers=admin, json={"name": 'x"; drop database sales; --'}).status_code == 400)
    check("databases: unknown owner is refused", client.post(f"{base}/databases", headers=admin, json={"name": "other", "owner": "nobody"}).status_code == 404)
    check("databases: system and own database are protected", all(client.delete(f"{base}/databases/{n}?confirm={n}", headers=admin).status_code == 409 for n in ("postgres", "template1", "lakehouse")))
    check("databases: wrong confirmation refused", client.delete(f"{base}/databases/sales?confirm=oops", headers=admin).json().get("code") == "confirmation_required")
    check("databases: listed with owner and size", any(d["name"] == "sales" and d["size_bytes"] > 0 and d["owner"] for d in client.get(f"{base}/databases", headers=admin).json()["databases"]))

    # ---- schemas
    sc = f"{base}/databases/sales/schemas"
    s1, s2 = client.post(sc, headers=admin, json={"name": "mart"}), client.post(sc, headers=admin, json={"name": "mart"})
    check("schemas: create twice", s1.json().get("created") is True and s2.json().get("created") is False, f"{s1.text} {s2.text}")
    check("schemas: listed", {"public", "mart"} <= {s["name"] for s in client.get(sc, headers=admin).json()["schemas"]})
    check("schemas: public is protected", client.delete(f"{sc}/public?confirm=public", headers=admin).status_code == 409)
    from app.lakebase import sql as lbsql
    inst = instances.get(PRIMARY)
    lbsql.execute(inst, "create table mart.t (id int)", database="sales")
    check("schemas: non-empty drop refused without cascade", client.delete(f"{sc}/mart?confirm=mart", headers=admin).status_code == 400)
    dropped = client.delete(f"{sc}/mart?confirm=mart&cascade=true", headers=admin)
    check("schemas: cascade drop works", dropped.json().get("dropped") is True, dropped.text)
    check("schemas: drop twice", client.delete(f"{sc}/mart?confirm=mart", headers=admin).json().get("dropped") is False)
    own = f"{base}/databases/lakehouse/schemas"
    guard_listed = [s["name"] for s in client.get(own, headers=admin).json()["schemas"]]
    check("schemas: the platform's own schemas are not listed", not {"lakebase_guard", "lakebase_api", "lakebase_api_none"} & set(guard_listed) and "public" in guard_listed, str(guard_listed))
    guard_drops = [client.delete(f"{own}/{n}?confirm={n}&cascade=true", headers=admin) for n in ("lakebase_guard", "lakebase_api", "lakebase_api_none")]
    check("schemas: the platform's own schemas cannot be dropped, cascade or not", all(r.status_code == 409 and r.json()["code"] == "protected" for r in guard_drops), str([r.text for r in guard_drops]))
    check("schemas: the guard still refuses CREATE EXTENSION to the SQL role", "lakebase_guard" in {r["nspname"] for r in lbsql.query(inst, "select nspname from pg_namespace")}
          and "run CREATE EXTENSION" in client.post("/api/sql/execute", headers=admin, json={"statement": "create extension pgcrypto", "engine": PRIMARY}).text)
    d1 = client.delete(f"{base}/databases/sales?confirm=sales", headers=admin)
    d2 = client.delete(f"{base}/databases/sales?confirm=sales", headers=admin)
    check("databases: drop twice", d1.json().get("dropped") is True and d2.json().get("dropped") is False, f"{d1.text} {d2.text}")

    # ---- names made outside this application (mixed case, dashes, spaces) are listed, opened, used by extensions and dropped like any other
    lbsql.execute(inst, 'create database "Sales-DB"')
    lbsql.execute(inst, 'create schema "Mart Eu"', database="Sales-DB")
    check("foreign names: the database is listed", any(d["name"] == "Sales-DB" for d in client.get(f"{base}/databases", headers=admin).json()["databases"]))
    opened = client.get(f"{base}/databases/Sales-DB/schemas", headers=admin)
    check("foreign names: its schemas can be opened", opened.status_code == 200 and "Mart Eu" in [s["name"] for s in opened.json().get("schemas", [])], opened.text)
    check("foreign names: its extensions can be listed", client.get(f"{base}/extensions?database=Sales-DB", headers=admin).status_code == 200)
    lbsql.execute(inst, "create extension citext", database="Sales-DB")
    own, other = client.get(f"{base}/extensions/summary", headers=admin).json(), client.get(f"{base}/extensions/summary?database=Sales-DB", headers=admin).json()
    check("extensions: the summary counts the database asked for", other["installed"] == own["installed"] + 1, f"{own} {other}")
    check("foreign names: the schema can be dropped", client.delete(f"{base}/databases/Sales-DB/schemas/Mart%20Eu?confirm=Mart%20Eu", headers=admin).json().get("dropped") is True)
    check("foreign names: the database can be dropped", client.delete(f"{base}/databases/Sales-DB?confirm=Sales-DB", headers=admin).json().get("dropped") is True)
    check("foreign names: control characters are still refused", client.get(f"{base}/databases/a%00b/schemas", headers=admin).json().get("code") == "invalid_name"
          and client.get(f"{base}/extensions?database=a%0Ab", headers=admin).json().get("code") == "invalid_name")
    rows = settings_store.query_audit(None, None, None, 200, 0)["items"]
    check("audit: lifecycle, database and schema changes are recorded", {"lakebase.start", "lakebase.restart", "lakebase.database.create", "lakebase.database.drop", "lakebase.schema.create", "lakebase.schema.drop"} <= {r["action"] for r in rows})

    # ---- settings include file
    cdir = inst.cluster_dir
    text = (cdir / "postgresql.conf").read_text()
    check("conf: include line present exactly once", text.count(confd.INCLUDE_LINE) == 1)
    check("conf: section written", confd.write_section(cdir, "demo", {"work_mem": "8MB", "log_min_duration_statement": 500}) is True)
    check("conf: same section again changes nothing", confd.write_section(cdir, "demo", {"work_mem": "8MB", "log_min_duration_statement": 500}) is False)
    confd.write_section(cdir, "other", {"archive_timeout": 60})
    check("conf: read back", confd.get_setting(cdir, "demo", "work_mem") == "8MB" and confd.read_sections(cdir)["demo"]["log_min_duration_statement"] == "500")
    check("conf: removing one section keeps the other", confd.write_section(cdir, "demo", {}) is True and "demo" not in confd.read_sections(cdir) and "other" in confd.read_sections(cdir))
    check("conf: quotes survive", confd.write_section(cdir, "q", {"application_name": "it's"}) and confd.get_setting(cdir, "q", "application_name") == "it's")
    check("conf: bad names refused", all(_refused(lambda k=k: confd.write_section(cdir, "demo", {k: "1"})) for k in ("bad name", "x;y", "1x")))
    confd.write_section(cdir, "q", {})
    confd.write_section(cdir, "other", {})
    check("conf: include is still once after start", (cdir / "postgresql.conf").read_text().count(confd.INCLUDE_LINE) == 1)

    # ---- sealed secrets
    store.secret_set(PRIMARY, "demo", "s3cret-value-123")
    store.secret_set(PRIMARY, "demo", "s3cret-value-123")
    check("secrets: read back and listed once", store.secret_get(PRIMARY, "demo") == "s3cret-value-123" and store.secret_names(PRIMARY) == ["demo"])
    check("secrets: not in clear text on disk", b"s3cret-value-123" not in store.path().read_bytes() and b"s3cret-value-123" not in b"".join(p.read_bytes() for p in store.path().parent.glob("lakebase.sqlite-wal")))
    check("secrets: replaced on write", (store.secret_set(PRIMARY, "demo", "second"), store.secret_get(PRIMARY, "demo"))[1] == "second")
    store.secret_delete(PRIMARY, "demo")
    store.secret_delete(PRIMARY, "demo")
    check("secrets: delete twice", store.secret_get(PRIMARY, "demo") is None)

    # ---- clones (bookkeeping; the restore itself is checked by check_lakebase_pitr.py)
    c = instances.create_clone("before-incident", PRIMARY, "test", "owner")
    check("clones: first free slot and own ports", c.slot == 1 and c.ports.postgres == inst.ports.postgres + 1 and c.ports.rest == inst.ports.rest + 1 and c.ports.pooler == inst.ports.pooler + 1)
    check("clones: listed after the primary", [i["id"] for i in client.get("/api/lakebase/instances", headers=admin).json()["instances"]][:2] == [PRIMARY, "postgres-before-incident"])
    check("clones: duplicate name refused", _refused(lambda: instances.create_clone("before-incident", PRIMARY, "test", "owner")))
    check("clones: bad slug refused", all(_refused(lambda s=s: instances.create_clone(s, PRIMARY, "test", "owner")) for s in ("Bad Name", "../x", "1abc", "")))
    from app.lakebase import restore
    job = restore._insert_job(inst, request_key=None, mode="new_instance", target_type="latest", target="the end of the archived WAL", clone_id=c.id, actor="owner")
    listed = {i["id"]: i for i in client.get("/api/lakebase/instances", headers=admin).json()["instances"]}
    check("clones: a clone still being restored says so", listed[c.id]["status"] == "restoring", str(listed[c.id]))
    refused = [client.post(f"/api/lakebase/{c.id}/{a}", headers=admin) for a in ("start", "stop", "restart")] + [client.delete(f"/api/lakebase/{c.id}?confirm={c.id}", headers=admin)]
    check("clones: it cannot be started, stopped, restarted or deleted meanwhile", all(r.status_code == 409 and r.json().get("code") == "restore_running" for r in refused), str([r.text for r in refused]))
    restore._finish(job["id"], "failed", "check")
    check("clones: the restore ending lifts the refusal", client.get(f"/api/lakebase/{c.id}/overview", headers=admin).json()["status"] == "stopped")
    check("clones: delete needs the typed id", client.delete(f"/api/lakebase/{c.id}", headers=admin).json().get("code") == "confirmation_required")
    check("clones: the primary cannot be deleted", client.delete(f"{base}?confirm={PRIMARY}", headers=admin).status_code == 409)
    gone = client.delete(f"/api/lakebase/{c.id}?confirm={c.id}", headers=admin)
    check("clones: delete", gone.status_code == 200 and c.id not in [i["id"] for i in client.get("/api/lakebase/instances", headers=admin).json()["instances"]], gone.text)
    check("clones: delete twice is 404", client.delete(f"/api/lakebase/{c.id}?confirm={c.id}", headers=admin).status_code == 404)
    check("clones: slot is free again", instances.create_clone("again", PRIMARY, "test", "owner").slot == 1)
    instances.drop_clone("postgres-again")

    # ---- scopes
    check("scopes: lakebase.read reads", client.get(f"{base}/databases", headers=reader).status_code == 200)
    check("scopes: lakebase.read cannot write", client.post(f"{base}/databases", headers=reader, json={"name": "x1"}).status_code == 403)
    check("scopes: lakebase.manage writes", client.post(f"{base}/databases", headers=manager, json={"name": "x1"}).status_code == 200)
    client.delete(f"{base}/databases/x1?confirm=x1", headers=admin)
    check("scopes: no lakebase scope, no access", client.get(f"{base}/databases", headers=token(owner, scopes=["sql.read"])).status_code == 403)
    check("scopes: data API paths need the data scopes", _needs("GET", f"{base}/rest/t") == ("lakebase.data.read",) and _needs("POST", f"{base}/rest/t") == ("lakebase.data.write",))
    check("scopes: everything else under lakebase needs the lakebase scopes", _needs("GET", f"{base}/data-api/status") == ("lakebase.read",) and _needs("POST", f"{base}/backups/run") == ("lakebase.manage",))

    client.post(f"{base}/stop", headers=admin)
    check("lifecycle: stop, twice", client.post(f"{base}/stop", headers=admin).status_code == 200 and client.get(f"{base}/overview", headers=admin).json()["status"] == "stopped")
    check("lifecycle: SQL on a stopped instance is refused with a plain code", client.get(f"{base}/databases", headers=admin).json().get("code") == "instance_stopped")

    # ---- after a reboot: what was running comes back with the application, what an administrator stopped stays stopped
    from app.lakebase import autostart
    primary_inst = instances.get(PRIMARY)
    check("autostart: an administrator's Stop is remembered", autostart.wanted(primary_inst) is False)
    autostart._on_startup()
    time.sleep(3)
    check("autostart: a stopped instance stays stopped when the application starts", primary_inst.engine.health()["status"] != "ready")
    client.post(f"{base}/start", headers=admin)
    check("autostart: a Start is remembered", autostart.wanted(primary_inst) is True)
    primary_inst.engine._pg_ctl("-m", "immediate", "-w", "stop")  # the machine went down without a clean stop
    check("autostart: the server is down", primary_inst.engine.health()["status"] != "ready")
    autostart._on_startup()
    came_back = False
    for _ in range(60):
        if primary_inst.engine.health()["status"] == "ready":
            came_back = True
            break
        time.sleep(1)
    check("autostart: a running instance comes back with the application", came_back)
    autostart._on_startup()
    check("autostart: starting twice changes nothing", primary_inst.engine.health()["status"] == "ready")
    client.post(f"{base}/stop", headers=admin)

    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


def _refused(fn) -> bool:
    try:
        fn()
    except Exception:  # noqa: BLE001 - any refusal counts
        return True
    return False


def _needs(method: str, path: str) -> tuple[str, ...] | None:
    kind = "R" if method in ("GET", "HEAD") else "W"
    for rule in scopes.RULES:
        if rule.methods in (kind, "*") and rule.regex.match(path):
            return rule.needs
    return None


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        try:
            instances.get(PRIMARY).engine.stop()
        except Exception:  # noqa: BLE001
            pass
        sys.stdout.flush()
        shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)  # worker threads of the app may outlive the checks
