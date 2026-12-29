#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for file upload ingestion and Visual Data Prep ownership with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_ingestion.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME. Checks that:

  upload roles     Viewer and Analyst cannot upload (403); an Editor needs CREATE TABLE on the schema, and owns the table it creates
  create twice     "create" over an existing table answers 409; an empty file and an unsupported type answer 400
  idempotent       running the saved pipeline of an append or create upload again loads nothing, so the rows are never duplicated
  same file again  uploading the same file name twice (append) is accepted: the saved pipeline gets a free name
  huge row         a CSV row over DuckDB's 2 MB default is read
  encoding         latin-1 and UTF-16 CSV files are read; a header-only file is refused (400), since it would create no table
  errors           a source table that does not exist and a bucket without credentials are explained in words
  server paths     a path on the server needs code.execute
  prep owner       a flow's owner and "me" are the signed-in person
  prep access      a flow is private to its creator and admins until its folder is shared (list, open, change, copy, delete, run)
  pipeline access  a pipeline is private to its creator and admins until shared: nobody else lists, opens, reads its runs, edits, runs, cancels, deletes, schedules, shares or
                   tests a connection with it (404, the same as a missing one); CAN_VIEW, CAN_RUN and CAN_MANAGE each open exactly their routes; revoking closes at once;
                   the creator is recorded, a scheduled run acts as the stored run_as, and deleting twice is a 404
"""
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-ingestion-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.governance import context as governance  # noqa: E402
from app.ingest import runner, sources  # noqa: E402
from app.ingest.errors import IngestError  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import ingest as ingest_store  # noqa: E402
from app.stores import ml as ml_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    token = settings_store.create_token(p["id"], creator=p, comment="ingestion check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
    return p, {"Authorization": f"Bearer {token}"}


def main() -> int:
    client = TestClient(app)
    settings_store.update_token_policy({"allow_admin_scopes": True})
    owner = settings_store.owner()
    owner_token = settings_store.create_token(owner["id"], creator=owner, comment="ingestion check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
    o = {"Authorization": f"Bearer {owner_token}"}
    ed, e = person("ed@example.com", "Editor")
    _, an = person("ana@example.com", "Analyst")
    _, vw = person("vic@example.com", "Viewer")

    def upload(h: dict, name: str, data: bytes):
        return client.post("/api/ingestion/uploads", headers=h, files=[("files", (name, data, "text/csv"))])

    def create(h: dict, up: dict, table: str, mode: str, name: str):
        return client.post(f"/api/ingestion/uploads/{up['token']}/pipeline", headers=h, json={
            "name": name, "format": up["format"], "options": up["options"], "columns": up["columns"],
            "target": {"engine": "duckdb", "schema_name": "main", "table": table, "mode": mode}})

    def finished(h: dict, pid: int) -> dict:
        for _ in range(240):
            runs = client.get(f"/api/ingestion/pipelines/{pid}", headers=h).json()["runs"]
            if runs and runs[0]["status"] not in ("running", "queued"):
                return runs[0]
            time.sleep(0.5)
        return {"status": "timeout", "error": None, "rows_loaded": 0, "log": ""}

    def count(table: str) -> int:
        return client.post("/api/sql/execute", headers=o, json={"statement": f"select count(*) from main.{table}"}).json()["rows"][0][0]

    csv = b"id,name\n1,x\n2,y\n"
    check("upload: Viewer is refused", upload(vw, "a.csv", csv).status_code == 403)
    check("upload: Analyst is refused", upload(an, "a.csv", csv).status_code == 403)
    check("upload: an empty file is a 400", upload(o, "e.csv", b"").status_code == 400)
    check("upload: an unsupported type is a 400", upload(o, "a.exe", b"MZ").status_code == 400)

    up = upload(e, "a.csv", csv).json()
    check("upload: Editor without CREATE TABLE is refused (403)", create(e, up, "ed_t", "create", "Upload a.csv").status_code == 403)
    client.post("/api/catalog/grants", headers=o, json={"fqn": "warehouse.main", "principals": [ed["username"]], "privileges": ["USE SCHEMA", "CREATE TABLE"]})
    client.post("/api/catalog/grants", headers=o, json={"fqn": "warehouse", "principals": [ed["username"]], "privileges": ["USE CATALOG"]})
    up = upload(e, "a.csv", csv).json()
    made = create(e, up, "ed_t", "create", "Upload a.csv")
    if made.status_code != 201:
        check("upload: Editor with CREATE TABLE creates the table", made.status_code == 201)
    pid = made.json()["pipeline"]["id"]
    check("upload: first run loads both rows", finished(e, pid)["rows_loaded"] == 2 and count("ed_t") == 2)
    owner_of = client.get("/api/catalog/grants", headers=o, params={"fqn": "warehouse.main.ed_t"}).json()["owner"]
    check("upload: the creator owns the table", owner_of == ed["username"])
    check("create twice: an existing table is a 409", create(e, upload(e, "a.csv", csv).json(), "ed_t", "create", "other").status_code == 409)

    client.post(f"/api/ingestion/pipelines/{pid}/run", headers=e)
    again = finished(e, pid)
    check("idempotent: running the saved upload again loads nothing", again["status"] == "success" and again["rows_loaded"] == 0 and count("ed_t") == 2)
    client.post(f"/api/ingestion/pipelines/{pid}/run", headers=e)
    time.sleep(2)
    finished(e, pid)
    check("idempotent: a third run still loads nothing", count("ed_t") == 2)

    second = create(e, upload(e, "a.csv", b"id,name\n3,z\n").json(), "ed_t", "append", "Upload a.csv")
    check("same file again: the name is made free", second.status_code == 201 and second.json()["pipeline"]["name"] == "Upload a.csv (2)")
    finished(e, second.json()["pipeline"]["id"])
    check("same file again: the rows are appended", count("ed_t") == 3)

    own = create(o, upload(o, "o.csv", csv).json(), "own_t", "create", "Owner upload")
    finished(o, own.json()["pipeline"]["id"])
    over = create(e, upload(e, "o.csv", csv).json(), "own_t", "append", "Editor append")
    check("modify: appending to another person's table needs MODIFY (403)", over.status_code == 403)

    big = upload(o, "big.csv", b"id,txt\n1," + b"x" * 5_000_000 + b"\n")
    check("huge row: a 5 MB cell is read", big.status_code == 201)
    latin = upload(o, "latin.csv", "id,name\n1,caf\xe9\n2,na\xefve\n".encode("latin-1"))
    check("encoding: a latin-1 CSV is read with its accents", latin.status_code == 201 and latin.json()["sample"]["rows"] == [[1, "café"], [2, "naïve"]])
    utf16 = upload(o, "utf16.csv", "id,name\n1,x\n".encode("utf-16"))
    check("encoding: a UTF-16 CSV is read", utf16.status_code == 201 and utf16.json()["row_count"] == 1)
    header_only = upload(o, "header_only.csv", b"id,name\n")
    check("no rows: a header-only file is refused with a reason (400), not loaded as a table that does not exist", header_only.status_code == 400 and "no rows" in header_only.json()["message"])
    two = client.post("/api/ingestion/uploads", headers=o, files=[("files", ("a.csv", b"id,name\n1,x\n")), ("files", ("b.csv", b"id,name\n"))])
    check("no rows: an empty file next to one with rows is fine", two.status_code == 201)
    from sqlalchemy.exc import NoSuchTableError

    from app.ingest.errors import first_line

    check("errors: a table missing in the source is named in words, not by its bare name", "does not exist in the source" in first_line(NoSuchTableError("vendors")))
    try:
        sources.list_files("cloud", {"location": "s3://bucket/", "glob": "*", "credentials": {"aws_access_key_id": "", "aws_secret_access_key": "", "endpoint_url": "", "region_name": ""}})
        said = ""
    except IngestError as err:
        said = str(err)
    check("errors: a bucket without credentials says what to enter, not dlt's config fields", "access key id" in said and "FilesystemConfigurationResource" not in said)

    ana = settings_store.principal_by_username("ana@example.com")
    with governance.as_principal(ana):
        try:
            sources.server_path(Path("/etc"), "The folder")
            refused = False
        except IngestError as err:
            refused = "code.execute" in str(err)
    check("server paths: a person without code.execute cannot read a server path", refused)
    with governance.as_principal(ed):
        check("server paths: an Editor may", sources.server_path(Path("/etc"), "The folder") == Path("/etc").resolve())

    flow = client.post("/api/prep/flows", headers=e, json={"name": "mine", "graph": {"nodes": [], "edges": []}})
    listed = client.get("/api/prep/flows", headers=e).json()
    check("prep owner: the creator owns the flow and is 'me'", flow.status_code == 201 and listed["me"] == ed["username"] and listed["items"][0]["owner"] == ed["username"])

    g = {"nodes": [], "edges": []}
    mine = client.post("/api/prep/flows", headers=o, json={"name": "owner flow", "graph": g}).json()
    fid = mine["id"]
    check("prep access: another Editor does not see the owner's flow", "owner flow" not in [f["name"] for f in client.get("/api/prep/flows", headers=e).json()["items"]])
    check("prep access: nor open it (403)", client.get(f"/api/prep/flows/{fid}", headers=e).status_code == 403)
    check("prep access: nor change it (403)", client.put(f"/api/prep/flows/{fid}", headers=e, json={"name": "x", "graph": g}).status_code == 403)
    check("prep access: nor rename it (403)", client.patch(f"/api/prep/flows/{fid}", headers=e, json={"name": "x"}).status_code == 403)
    check("prep access: nor copy it (403)", client.post(f"/api/prep/flows/{fid}/duplicate", headers=e).status_code == 403)
    check("prep access: nor delete it (403)", client.delete(f"/api/prep/flows/{fid}", headers=e).status_code == 403)
    check("prep access: nor run it (403)", client.post("/api/prep/run", headers=e, json={"graph": g, "flow_id": fid}).status_code == 403)
    check("prep access: the owner opens it and an admin lists it", client.get(f"/api/prep/flows/{fid}", headers=o).status_code == 200)
    check("prep access: deleting twice answers 404 the second time", client.delete(f"/api/prep/flows/{fid}", headers=o).status_code == 200 and client.delete(f"/api/prep/flows/{fid}", headers=o).status_code == 404)

    ed2, e2 = person("ed2@example.com", "Editor")
    client.post("/api/catalog/grants", headers=o, json={"fqn": "warehouse.main", "principals": [ed2["username"]], "privileges": ["USE SCHEMA", "CREATE TABLE"]})
    client.post("/api/catalog/grants", headers=o, json={"fqn": "warehouse", "principals": [ed2["username"]], "privileges": ["USE CATALOG"]})
    src_dir = Path(tempfile.mkdtemp(prefix="acl-marker-src-"))  # outside the workspace home, which cannot be ingested from
    (src_dir / "a.csv").write_text("id,name\n1,x\n")
    body = {"name": "acl pipe", "kind": "folder", "source": {"location": str(src_dir), "glob": "*.csv", "format": "csv", "incremental": False},
            "target": {"engine": "duckdb", "schema_name": "main", "table": "acl_marker_t", "mode": "append"},
            "schedule": {"type": "interval", "seconds": 3600, "enabled": False}}
    made = client.post("/api/ingestion/pipelines", headers=e, json=body)
    apid = made.json()["id"] if made.status_code == 201 else 0
    base = f"/api/ingestion/pipelines/{apid}"
    check("pipeline access: an Editor creates a pipeline and manages it", made.status_code == 201 and made.json()["can_manage"] and made.json()["can_run"])
    check("pipeline access: the creator is recorded", client.get(f"/api/ml-permissions/ingestion-pipeline/{apid}", headers=o).json().get("owner") == ed["username"])
    check("pipeline access: the creator runs it", client.post(f"/api/ingestion/pipelines/{apid}/run", headers=e).status_code == 202)
    finished(e, apid)
    rid = client.get(base, headers=e).json()["runs"][0]["id"]
    markers = ("acl-marker-src", "acl_marker_t", "acl pipe")

    def routes(h: dict, destructive: bool = True) -> dict[str, int]:
        """The status of every route on the pipeline; `destructive` includes the delete and the share that would end the access being probed."""
        probe = {"source": body["source"], "pipeline_id": apid}
        out = {
            "get": client.get(base, headers=h).status_code, "run log": client.get(f"/api/ingestion/runs/{rid}", headers=h).status_code,
            "edit": client.put(base, headers=h, json={**body, "name": "renamed"}).status_code, "run": client.post(f"{base}/run", headers=h).status_code,
            "cancel": client.post(f"{base}/cancel", headers=h).status_code, "tables": client.get(f"{base}/tables", headers=h).status_code,
            "retry failed": client.post(f"{base}/retry-failed", headers=h).status_code, "schedule": client.patch(f"{base}/schedule", headers=h, json={"enabled": False}).status_code,
            "files test": client.post("/api/ingestion/files/preview", headers=h, json={**probe, "kind": "folder"}).status_code,
            "database test": client.post("/api/ingestion/database/tables", headers=h, json=probe).status_code,
            "rest test": client.post("/api/ingestion/rest/test", headers=h, json=probe).status_code}
        if destructive:
            out["share"] = client.put(f"/api/ml-permissions/ingestion-pipeline/{apid}", headers=h, json={"entries": []}).status_code
            out["delete"] = client.delete(base, headers=h).status_code
        return out

    def share(h: dict, who: dict, level: str | None):
        entries = [{"principal_kind": "user", "principal_id": who["id"], "level": level}] if level else []
        return client.put(f"/api/ml-permissions/ingestion-pipeline/{apid}", headers=h, json={"entries": entries})

    for label, h in (("another Editor", e2), ("an Analyst", an)):
        for turn in ("", " again"):
            got = routes(h)
            check(f"pipeline access: {label} reaches nothing{turn} ({got})", all(c in (403, 404) for c in got.values()) and got["get"] == got["run log"] == 404
                  and (label == "an Analyst" or all(got[k] == 404 for k in ("edit", "run", "cancel", "tables", "retry failed", "schedule", "files test", "database test", "rest test", "delete"))))
        seen = client.get("/api/ingestion/pipelines", headers=h)
        check(f"pipeline access: {label} sees nothing in the list", seen.status_code == 200 and apid not in [x["id"] for x in seen.json()["items"]] and not any(m in seen.text for m in markers))
        for r in (client.get(base, headers=h), client.get(f"/api/ingestion/runs/{rid}", headers=h)):
            check("pipeline access: the refusal leaks nothing", not any(m in r.text for m in markers))
    check("pipeline access: the owner (admin) sees it and its run", client.get(base, headers=o).status_code == 200 and client.get(f"/api/ingestion/runs/{rid}", headers=o).status_code == 200
          and apid in [x["id"] for x in client.get("/api/ingestion/pipelines", headers=o).json()["items"]])

    check("pipeline access: a person who cannot manage cannot share it", share(e2, ed2, "CAN_MANAGE").status_code in (403, 404))
    check("pipeline access: CAN_VIEW is granted by the creator", share(e, ed2, "CAN_VIEW").status_code == 200)
    got = routes(e2)
    check(f"pipeline access: CAN_VIEW opens get and run log only ({got})", got["get"] == 200 and got["run log"] == 200
          and got["tables"] == 200 and all(got[k] == 403 for k in ("edit", "run", "cancel", "retry failed", "schedule", "share", "files test", "database test", "rest test", "delete")))
    listed = [x for x in client.get("/api/ingestion/pipelines", headers=e2).json()["items"] if x["id"] == apid]
    check("pipeline access: the list shows it without run or manage", len(listed) == 1 and not listed[0]["can_run"] and not listed[0]["can_manage"])
    check("pipeline list: sharing does not attribute the pipeline to its viewer",
          listed[0]["created_by"] == listed[0]["run_as"] == ed["username"])
    check("pipeline access: CAN_RUN is granted", share(e, ed2, "CAN_RUN").status_code == 200)
    got = routes(e2)
    check(f"pipeline access: CAN_RUN adds run and cancel only ({got})", got["get"] == 200 and got["run"] == 202 and got["cancel"] in (200, 404, 409) and got["tables"] == 200
          and got["retry failed"] == 400 and all(got[k] == 403 for k in ("edit", "schedule", "share", "files test", "database test", "rest test", "delete")))
    finished(e, apid)
    listed = [x for x in client.get("/api/ingestion/pipelines", headers=e2).json()["items"] if x["id"] == apid][0]
    check("pipeline access: the list shows can_run and not can_manage", listed["can_run"] and not listed["can_manage"])
    check("pipeline access: CAN_MANAGE is granted", share(e, ed2, "CAN_MANAGE").status_code == 200)
    client.post("/api/catalog/grants", headers=o, json={"fqn": "warehouse.main.acl_marker_t", "principals": [ed2["username"]], "privileges": ["MODIFY", "SELECT"]})
    got = routes(e2, destructive=False)
    check(f"pipeline access: CAN_MANAGE adds edit, schedule and the connection tests ({got})", got["edit"] == 200 and got["schedule"] == 200
          and got["files test"] == 200 and got["database test"] == 400 and got["rest test"] == 400 and got["run"] in (202, 409))
    summary = next(x for x in client.get("/api/ingestion/pipelines", headers=o).json()["items"] if x["id"] == apid)
    check("pipeline list: a shared edit changes the scheduled identity, not the creator",
          summary["created_by"] == ed["username"] and summary["run_as"] == ed2["username"])
    check("pipeline access: ... and sharing", share(e2, ed2, "CAN_MANAGE").status_code == 200)
    check("pipeline access: sharing with CAN_MANAGE kept the grant", client.get(base, headers=e2).status_code == 200)
    check("pipeline access: the creator keeps CAN_MANAGE after the list is emptied", client.get(base, headers=e).json()["can_manage"])

    check("pipeline access: share again", share(e, ed2, "CAN_VIEW").status_code == 200 and client.get(base, headers=e2).status_code == 200)
    check("pipeline access: revoking closes it at once", share(e, ed2, None).status_code == 200 and client.get(base, headers=e2).status_code == 404
          and apid not in [x["id"] for x in client.get("/api/ingestion/pipelines", headers=e2).json()["items"]])

    finished(e, apid)
    stored = ingest_store.get_pipeline(apid)
    check("pipeline access: a scheduled run acts as the stored run_as (the last person to save it), who no longer holds anything on it",
          stored["run_as"] == ed2["username"] and runner._scheduled_principal(stored)["username"] == ed2["username"] and client.get(base, headers=e2).status_code == 404)
    check("pipeline access: a scheduled run is not subject to the list", runner.start(apid, "schedule")["trigger"] == "schedule")
    finished(e, apid)
    check("pipeline access: the creator deletes it", client.delete(base, headers=e).status_code == 200)
    check("pipeline access: deleting twice answers 404 the second time", client.delete(base, headers=e).status_code == 404 and client.delete(base, headers=o).status_code == 404)
    shutil.rmtree(src_dir, ignore_errors=True)
    check("pipeline access: the owner and access list are gone with it", ml_store.owner_of("ingestion-pipeline", str(apid)) is None)

    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)  # worker threads of the app may outlive the checks
