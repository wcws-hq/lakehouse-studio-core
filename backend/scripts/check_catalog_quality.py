#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for personal data scans and erasure, quality suites, data contracts and anomaly monitors against what Databricks documents for data classification,
data quality monitoring and data profiling. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_catalog_quality.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled, in the `grants` table access mode and then in `open`.
The owner makes a table of customers with e-mail addresses, phone numbers and SSNs, a Delta table of orders, a row filter and a column mask on the Editor, and three more
people: an Analyst with SELECT, a Viewer with BROWSE only and a Data Engineer with nothing. What is checked:

  numbers         row counts, observed values, unexpected counts and monitor series of a stored run are shown only to a person with SELECT and no policy on the table, and the
                  parameters of a check (allowed values, SQL) only to a person who may read the table (Databricks: health to SELECT or BROWSE, quality details to SELECT)
  whole table     a scan, suite run, contract check or monitor collection that a row filter or column mask limits is refused for a person and recorded as a failure for a schedule:
                  what is stored is shown to everyone, so it must be measured on the whole table (a series of 2 rows for a table of 5 was the bug)
  authorization   applying `pii.*` tags needs APPLY TAG or MANAGE as the catalog tag route does, a schedule or a monitor needs MANAGE, a suite is changed by its owner, an
                  administrator or a manager of the table, a scan or certificate of a table nobody may see is as unknown as one that does not exist
  erasure         confirmation and reason are required, an erasure repeated changes nothing and issues no second certificate, a certificate is verified against its salted
                  digest and the answer says how many certificates it compared, a purge needs its own confirmation and only touches tables the caller sees
  idempotency     a scan started twice runs once, an anomaly acknowledged twice answers 409, a mute twice is one mute, an apply twice is the same tags
  gate            a job that runs a suite as an account that may not read the table logs and records nothing about it
  table page      every call of the Quality tab answers 2xx or 403 for each of the four people, never a 5xx
  follow          a dropped table takes its suites, monitors and scans with it; a renamed table keeps them under the new name
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-catquality-")
atexit.register(shutil.rmtree, HOME, True)  # registered before the app is imported, so it runs after the app's own exit hooks
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access, passwords, rbac_admin, store  # noqa: E402
from app.auth import data_access_admin as data_admin  # noqa: E402
from app.governance import context as governance  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.quality import contracts, gate, suites  # noqa: E402
from app.quality import pii as pii_scan  # noqa: E402
from app.quality.common import QualityError  # noqa: E402
from app.stores import anomalies as anomaly_store  # noqa: E402
from app.stores import catalog as catalog_store  # noqa: E402
from app.stores import contracts as contract_store  # noqa: E402
from app.stores import pii as pii_store  # noqa: E402
from app.stores import quality as quality_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
SCHEMA = "qc"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


class Person:
    def __init__(self, username: str, role: str | None, role_id: str | None = None) -> None:
        rid = role_id or (next(r["id"] for r in settings_store.list_roles() if r["name"] == role) if role else None)
        self.principal = settings_store.create_principal("user", username, username, [rid] if rid else [], [])
        store.set_hash(self.principal["id"], passwords.hash_password(PASSWORD))
        self.name = username
        self.client = TestClient(app, raise_server_exceptions=False)
        r = self.client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
        assert r.status_code == 200, r.text

    def call(self, method: str, path: str, **kw: Any) -> Any:
        return self.client.request(method, path, headers=ORIGIN, follow_redirects=False, **kw)

    def get(self, path: str, **kw: Any) -> Any:
        return self.call("GET", path, **kw)

    def post(self, path: str, body: Any = None, **kw: Any) -> Any:
        return self.call("POST", path, json=body if body is not None else {}, **kw)

    def put(self, path: str, body: Any) -> Any:
        return self.call("PUT", path, json=body)

    def sql(self, statement: str) -> Any:
        return self.post("/api/sql/execute", {"statement": statement})


def login_owner() -> Person:
    owner = settings_store.owner()
    store.set_hash(owner["id"], passwords.hash_password(PASSWORD))
    p = Person.__new__(Person)
    p.principal, p.name = owner, owner["username"]
    p.client = TestClient(app, raise_server_exceptions=False)
    r = p.client.post("/api/auth/login", headers=ORIGIN, json={"username": owner["username"], "password": PASSWORD})
    assert r.status_code == 200, r.text
    return p


def wait_scan(person: Person, scan_id: int) -> dict[str, Any]:
    for _ in range(240):
        j = person.get(f"/api/pii/scans/{scan_id}").json()
        if j.get("status") != "running":
            return j
        time.sleep(0.5)
    raise AssertionError("the scan did not finish")


def error_text(r: Any) -> str:
    try:
        return str(r.json().get("detail", ""))
    except Exception:  # noqa: BLE001 - a body that is not JSON is its own text
        return r.text


limits.save({"enabled": False})
owner = login_owner()
analyst = Person("analyst@example.com", "Analyst")  # SELECT on the customers table, no catalog.write
editor = Person("editor@example.com", "Editor")  # SELECT and MODIFY, a row filter and a column mask apply to this person
viewer = Person("viewer@example.com", "Viewer")  # BROWSE only
engineer = Person("engineer@example.com", "Data Engineer")  # nothing at all
tagger = Person("tagger@example.com", "Editor")  # APPLY TAG on the table, nothing else
manager = Person("manager@example.com", "Editor")  # MANAGE on the table, not its owner
eraser_role = rbac_admin.create_role(settings_store.owner(), "Eraser without tables", "may erase, holds no table grant", ["catalog.read", "catalog.write", "pii.erase", "sql.execute"])
eraser = Person("eraser@example.com", None, eraser_role["id"])
CAT = owner.sql("select current_database()").json()["rows"][0][0]
T = f"{CAT}.{SCHEMA}.customers"
D = f"{CAT}.{SCHEMA}.orders"


def grant(fqn: str, who: Person, *privileges: str) -> None:
    r = owner.call("POST", "/api/catalog/grants", json={"fqn": fqn, "principals": [who.name], "privileges": list(privileges)})
    assert r.status_code == 200, f"grant {privileges} on {fqn}: {r.status_code} {r.text[:200]}"
    if data_access.mode() == "grants":
        data_admin.add_usage_grants(catalog_store.all_grants(), catalog_store.add_grants)
        data_access.invalidate()


def build(mode: str) -> None:
    """Customers, orders, the policies and the grants, rebuilt from nothing in a table access mode."""
    data_access.set_mode(mode)
    for g in catalog_store.all_grants():
        catalog_store.remove_grant(g["fqn"], g["principal"], g["privilege"])
    data_access.invalidate()
    for extra in (SCHEMA,):
        catalog_store.forget(f"{CAT}.{extra}")
        owner.sql(f"drop schema if exists {CAT}.{extra} cascade")
    for statement in (f"create schema {CAT}.{SCHEMA}",
                      f"create table {T} as select * from (values "
                      "(1,'Alice Smith','alice@example.org','+1 415 555 0101','US','078-05-1120',120.5,timestamp '2026-10-16 10:00:00'),"
                      "(2,'Bob Jones','bob.jones@example.com','+44 20 7946 0958','UK','219-09-9999',80.0,timestamp '2026-10-16 11:00:00'),"
                      "(3,'Carla Diaz','carla@example.net','+34 91 123 4567','ES',NULL,NULL,timestamp '2026-10-16 12:00:00'),"
                      "(4,'Dan Wu','dan.wu@example.com',NULL,'US','123-45-6789',55.25,timestamp '2026-10-17 01:00:00'),"
                      "(5,'Eve Adams','eve@example.com','+1 212 555 0199','UK','987-65-4321',300.0,timestamp '2026-10-17 02:00:00')"
                      ") t(id,name,email,phone,country,ssn,amount,created_at)"):
        r = owner.sql(statement)
        assert r.status_code == 200, f"{statement[:60]}: {r.text[:200]}"
    r = owner.call("POST", "/api/delta/tables", json={"schema_name": SCHEMA, "name": "orders", "catalog": CAT, "replace": True,
                                                      "query": "select i as id, 'cust' || (i % 5) || '@example.com' as email, 'bob.jones@example.com' as notes, i * 10.5 as amount "
                                                               "from range(1, 101) t(i)"})
    assert r.status_code in (200, 201), r.text
    cond = {"mode": "apply_to", "users": [editor.name], "groups": [], "roles": [], "admins_exempt": True}
    for url, body in (("/api/policies/data/column-masks", {"name": "qc mask email", "fqn": T, "column": "email", "mask": {"kind": "redact", "text": "MASKED"}, "condition": cond}),
                      ("/api/policies/data/row-filters", {"name": "qc us only", "fqn": T, "predicate": "country = 'US'", "condition": cond})):
        r = owner.call("POST", url, json=body)
        assert r.status_code == 201, r.text
    if mode == "grants":
        grant(CAT, viewer, "BROWSE")
        grant(T, analyst, "SELECT")
        grant(T, editor, "SELECT", "MODIFY")
        grant(D, analyst, "SELECT")
        grant(D, editor, "SELECT")
        grant(T, tagger, "SELECT", "APPLY TAG")
        grant(T, manager, "SELECT", "MANAGE")
        grant(D, manager, "SELECT", "MANAGE")
    else:
        grant(CAT, owner, "ALL PRIVILEGES")  # the way a migrated workspace is secured: everything not named is closed
        for who in (analyst, editor, tagger, manager):
            grant(T, who, "SELECT")
        grant(D, editor, "SELECT")
        grant(T, editor, "MODIFY")
        grant(T, tagger, "APPLY TAG")
        grant(T, manager, "MANAGE")
        grant(D, manager, "MANAGE")
    for c in contract_store.list_contracts():
        contract_store.delete(c["id"])


EXPS = [{"type": "not_null", "column": "ssn"}, {"type": "unique", "column": "id"}, {"type": "in_set", "column": "country", "params": {"values": ["US", "UK"]}},
        {"type": "row_count_between", "params": {"min": 1, "max": 100}}, {"type": "regex", "column": "email", "params": {"pattern": "@example\\.com$"}, "severity": "warn"}]


def table_state(label: str) -> None:
    mode = data_access.mode()
    print(f"\n-- {label}: table access mode {mode}")

    # ------------------------------------------------------------------ personal data scan
    r = owner.post("/api/pii/scan", {"table": T})
    check(f"{mode}: the owner starts a scan (202)", r.status_code == 202, r.text[:150])
    scan_id = r.json()["id"]
    scan = wait_scan(owner, scan_id)
    cols = {f["column"] for f in scan["findings"] if f["classified"]}
    check(f"{mode}: the scan finds e-mail, name and phone columns", {"email", "name", "phone"} <= cols and scan["status"] == "success", str(cols))
    check(f"{mode}: the owner sees counts of the scan", scan["stats_hidden"] is False and scan["findings"][0]["hit_count"] is not None)
    wide = f"{CAT}.{SCHEMA}.wide"
    assert owner.sql(f"create table {wide} as select {', '.join(f'cast(i as varchar) || {chr(39)}@example.com{chr(39)} as c{n}' for n in range(25))} from range(10) t(i)").status_code == 200
    wide_scan = wait_scan(owner, owner.post("/api/pii/scan", {"table": wide, "sample_size": 5000, "max_columns": 50}).json()["id"])
    check(f"{mode}: a wide table is sampled in batches and every column is scanned", wide_scan["status"] == "success" and len(wide_scan["columns"]) == 25
          and len({f["column"] for f in wide_scan["findings"] if f["classified"]}) == 25, str(wide_scan)[:200])
    seen = analyst.get(f"/api/pii/scans/{scan_id}").json()
    check(f"{mode}: SELECT without a policy sees the counts", seen["stats_hidden"] is False and seen["findings"][0]["hit_count"] is not None)
    seen = editor.get(f"/api/pii/scans/{scan_id}").json()
    check(f"{mode}: a person a filter and mask apply to sees no counts", seen["stats_hidden"] is True and all(f["hit_count"] is None for f in seen["findings"]))
    if mode == "grants":
        seen = viewer.get(f"/api/pii/scans/{scan_id}")
        check("grants: BROWSE only sees which columns are classified but no counts", seen.status_code == 200 and seen.json()["stats_hidden"] is True and all(f["hit_count"] is None for f in seen.json()["findings"]), seen.text[:150])
        r = engineer.get(f"/api/pii/scans/{scan_id}")
        check("grants: nobody without access reads a scan (403)", r.status_code == 403, str(r.status_code))
        r = engineer.post("/api/pii/apply", {"scan_id": scan_id, "columns": ["email"]})
        check("grants: applying a scan of a table nobody may see is 404, as for a scan that does not exist, and names no table", r.status_code == 404 and T not in r.text, f"{r.status_code} {r.text[:150]}")
    r = owner.post("/api/pii/apply", {"scan_id": 999999, "columns": ["email"]})
    check(f"{mode}: an unknown scan is 404", r.status_code == 404)

    # a scan through a mask and a filter is refused, and nothing is recorded
    before = len(pii_store.list_scans(T, 200))
    r = editor.post("/api/pii/scan", {"table": T})
    check(f"{mode}: a scan by a person a row filter or mask limits is refused (403)", r.status_code == 403 and "row filter or column mask" in error_text(r), f"{r.status_code} {r.text[:150]}")
    check(f"{mode}: the refused scan is not recorded", len(pii_store.list_scans(T, 200)) == before)
    with governance.as_owner(editor.name):
        pii_scan.scheduled_scan(T, None, pii_scan.normalize({}), editor.name)
    last = pii_store.list_scans(T, 1)[0]
    check(f"{mode}: a schedule whose owner is limited by a policy records a failed scan with the reason", last["status"] == "failed" and "row filter or column mask" in (last["error"] or ""), str(last))
    # the same call twice starts once
    pii_store.fail_interrupted(int(time.time() * 1000) + 10_000)
    first = pii_scan.start(T, None, pii_scan.normalize({}), "manual", owner.name)
    try:
        pii_scan.start(T, None, pii_scan.normalize({}), "manual", owner.name)
        check(f"{mode}: starting a scan twice at once is refused the second time", False)
    except QualityError as e:
        check(f"{mode}: starting a scan twice at once is refused the second time", e.status == 409)
    pii_store.finish_scan(first, status="success", now=int(time.time() * 1000))

    # apply: APPLY TAG or MANAGE, as the catalog's tag route; idempotent
    if mode == "grants":
        for who, expect in ((analyst, 403), (editor, 403), (engineer, 404)):
            r = who.post("/api/pii/apply", {"scan_id": scan_id, "columns": ["email"]})
            check(f"grants: {who.name} cannot apply tags ({expect})", r.status_code == expect, f"{r.status_code} {r.text[:120]}")
    r = tagger.post("/api/pii/apply", {"scan_id": scan_id, "columns": ["email"]})
    check(f"{mode}: APPLY TAG alone applies the scan's tags", r.status_code == 200, f"{r.status_code} {r.text[:150]}")
    r2 = tagger.post("/api/pii/apply", {"scan_id": scan_id, "columns": ["email"]})
    tags = {t["key"]: t["value"] for t in catalog_store.column_tags(T).get("email", [])}
    check(f"{mode}: applying twice leaves the same tags", r2.status_code == 200 and r2.json() == r.json() and tags == {"pii.email": "high"}, str(tags))
    r = owner.post("/api/pii/apply", {"scan_id": scan_id, "columns": ["id"]})
    check(f"{mode}: a column with no finding is 400", r.status_code == 400)

    # the schedule runs as the table's owner, so MANAGE sets it
    cfg = {"table": T, "cron": "0 6 * * *", "timezone": "UTC", "enabled": True}
    check(f"{mode}: MODIFY alone cannot set a scan schedule (403)", editor.put("/api/pii/config", cfg).status_code == 403)
    r = manager.put("/api/pii/config", cfg)
    check(f"{mode}: MANAGE sets it and it runs as the table's owner", r.status_code == 200 and r.json()["owner"] == owner.name, f"{r.status_code} {r.text[:150]}")
    again = manager.put("/api/pii/config", cfg)
    check(f"{mode}: saving the same schedule twice changes nothing", again.status_code == 200 and {k: v for k, v in again.json().items() if k != "updated_at"} == {k: v for k, v in r.json().items() if k != "updated_at"})
    check(f"{mode}: a bad cron is 400", owner.put("/api/pii/config", {**cfg, "cron": "bad cron"}).status_code == 400)
    owner.put("/api/pii/config", {**cfg, "enabled": False, "cron": None})

    # ------------------------------------------------------------------ erasure
    ident = "cust1@example.com"
    body = {"identifier": ident, "targets": [{"table": D, "columns": ["email", "notes"], "action": "delete"}]}
    check(f"{mode}: erasure preview needs catalog.write (403 for an Analyst)", analyst.post("/api/pii/erasure/preview", body).status_code == 403)
    pv = owner.post("/api/pii/erasure/preview", body).json()
    check(f"{mode}: the preview counts the rows of a Delta table", pv["total"] == 20 and pv["tables"][0]["kind"] == "delta", str(pv)[:200])
    ex = {**body, "confirm": "ERASE", "reason": "gdpr request 77"}
    check(f"{mode}: erasing needs pii.erase (403 for an Editor)", editor.post("/api/pii/erasure/execute", ex).status_code == 403)
    check(f"{mode}: erasing needs the confirmation text (400)", owner.post("/api/pii/erasure/execute", {**ex, "confirm": "erase"}).status_code == 400)
    check(f"{mode}: the reason must not hold the identifier (400)", owner.post("/api/pii/erasure/execute", {**ex, "reason": f"about {ident}"}).status_code == 400)
    check(f"{mode}: a reason is needed (400)", owner.post("/api/pii/erasure/execute", {**ex, "reason": " "}).status_code == 400)
    r = owner.post("/api/pii/erasure/execute", ex)
    cert = r.json()
    check(f"{mode}: the erasure deletes the rows and issues a certificate", r.status_code == 200 and cert["status"] == "complete" and cert["tables"][0]["rows_affected"] == 20, str(cert)[:200])
    check(f"{mode}: the certificate holds no identifier", ident not in json.dumps(cert) and "salt" not in cert and "digest" not in cert)
    n_certs = pii_store.certificate_count()
    r = owner.post("/api/pii/erasure/execute", ex)
    check(f"{mode}: the same erasure again changes nothing and issues no second certificate (409)", r.status_code == 409 and pii_store.certificate_count() == n_certs, f"{r.status_code} {r.text[:120]}")
    left = owner.sql(f"select count(*) from {D} where email = '{ident}'").json()["rows"][0][0]
    check(f"{mode}: no row of the subject is left", left == 0)
    codes: list[int] = []
    twice = {"identifier": "cust2@example.com", "targets": [{"table": D, "columns": ["email"], "action": "delete"}], "confirm": "ERASE", "reason": "gdpr request 78"}
    certs_before = pii_store.certificate_count()
    workers = [threading.Thread(target=lambda: codes.append(owner.post("/api/pii/erasure/execute", twice).status_code)) for _ in range(2)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    check(f"{mode}: two simultaneous requests erase once: one certificate, the other is refused", sorted(codes) == [200, 409] and pii_store.certificate_count() == certs_before + 1, str(codes))
    n_certs = pii_store.certificate_count()
    r = owner.post("/api/pii/erasure/verify", {"identifier": " CUST1@example.com "})
    j = r.json()
    check(f"{mode}: verify matches by salted digest, trimmed and case-folded, and reports what it compared", r.status_code == 200 and j["matched"] and j["checked"] == j["total"] == n_certs, str(j))
    check(f"{mode}: verify of someone else matches nothing", owner.post("/api/pii/erasure/verify", {"identifier": "other@example.com"}).json()["matched"] is False)
    check(f"{mode}: verify against an unknown certificate is 404", owner.post("/api/pii/erasure/verify", {"identifier": ident, "certificate_id": "nope"}).status_code == 404)
    check(f"{mode}: verify needs pii.erase (403 for an Editor)", editor.post("/api/pii/erasure/verify", {"identifier": ident}).status_code == 403)

    # certificates and purge: only the tables a person may see
    cid = cert["id"]
    listed = eraser.get("/api/pii/erasure/certificates").json()["certificates"]
    check(f"{mode}: a person with pii.erase and no access to the table sees no certificate of it", listed == [])
    for label2, r in (("get", eraser.get(f"/api/pii/erasure/certificates/{cid}")), ("download", eraser.get(f"/api/pii/erasure/certificates/{cid}/download")),
                      ("purge", eraser.post(f"/api/pii/erasure/certificates/{cid}/purge", {"dry_run": True}))):
        check(f"{mode}: certificate {label2} by that person is 404 and names no table", r.status_code == 404 and D not in r.text, f"{r.status_code} {r.text[:120]}")
    check(f"{mode}: the owner downloads the certificate with its digest", owner.get(f"/api/pii/erasure/certificates/{cid}/download").json()["verification"]["digest_hex"])
    check(f"{mode}: a purge dry run lists the file", owner.post(f"/api/pii/erasure/certificates/{cid}/purge", {"dry_run": True}).json()["tables"][0]["files"] is not None)
    check(f"{mode}: a real purge needs PURGE HISTORY (400)", owner.post(f"/api/pii/erasure/certificates/{cid}/purge", {"dry_run": False}).status_code == 400)
    check(f"{mode}: the real purge works", owner.post(f"/api/pii/erasure/certificates/{cid}/purge", {"dry_run": False, "confirm": "PURGE HISTORY"}).status_code == 200)
    # a table a filter or mask limits is refused for the erasure, not counted
    pe = editor.post("/api/pii/erasure/preview", {"identifier": "dan.wu@example.com", "targets": [{"table": T, "columns": ["name"], "action": "null"}]})
    check(f"{mode}: preview on a table a filter limits is refused per table", pe.status_code == 200 and pe.json()["tables"][0]["eligible"] is False and "row filter or column mask" in pe.json()["tables"][0]["reason"], pe.text[:200])

    # ------------------------------------------------------------------ quality suites
    r = owner.post("/api/quality/suites", {"name": "customers basic", "table": T, "expectations": EXPS})
    check(f"{mode}: the owner creates a suite", r.status_code == 200, r.text[:150])
    sid = r.json()["id"]
    check(f"{mode}: a suite by an Analyst is refused", analyst.post("/api/quality/suites", {"name": "x", "table": T, "expectations": EXPS[:1]}).status_code == 403)
    check(f"{mode}: a suite on a table a person may not edit is refused", engineer.post("/api/quality/suites", {"name": "x", "table": T, "expectations": EXPS[:1]}).status_code == 403)
    r = owner.post(f"/api/quality/suites/{sid}/run")
    run = r.json()
    check(f"{mode}: the owner runs it and sees counts", r.status_code == 200 and run["total_rows"] == 5 and run["failed"] == 3 and run["values_hidden"] is False, r.text[:200])
    r = editor.post(f"/api/quality/suites/{sid}/run")
    check(f"{mode}: a run by a person a filter limits is refused (403)", r.status_code == 403 and "row filter or column mask" in error_text(r), f"{r.status_code} {r.text[:120]}")
    check(f"{mode}: the refused run is not recorded", len(quality_store.list_runs(sid, 50)) == 1)
    with governance.as_owner(editor.name):
        suites.run_suite(quality_store.get_suite(sid), "schedule", editor.name)
    check(f"{mode}: a scheduled run whose owner is limited records an error run with the reason", quality_store.list_runs(sid, 1)[0]["status"] == "error" and "row filter or column mask" in (quality_store.list_runs(sid, 1)[0]["error"] or ""))
    owner.post(f"/api/quality/suites/{sid}/run")  # the newest run is the owner's again
    for who in (owner, analyst):
        d = who.get(f"/api/quality/suites/{sid}").json()
        check(f"{mode}: {who.name} reads counts and parameters of a suite", d["latest"]["total_rows"] == 5 and d["expectations"][2]["params"] == {"values": ["US", "UK"]}, str(d["latest"])[:150])
    d = editor.get(f"/api/quality/suites/{sid}").json()
    check(f"{mode}: a person a policy limits sees verdicts only", d["latest"]["total_rows"] is None and all(x["unexpected_count"] is None and x["observed_value"] is None for x in d["latest"]["results"]) and d["restricted"], str(d["latest"])[:200])
    rs = editor.get(f"/api/quality/suites/{sid}/runs").json()["runs"]
    check(f"{mode}: the run list of a limited person has no counts", all(x["total_rows"] is None for x in rs))
    fl = editor.get(f"/api/quality/suites/{sid}/failures", params={"expectation": d["expectations"][4]["id"]}).json()
    check(f"{mode}: failing rows pass through the filter and the mask", fl["restricted"] and all(row[1] != "Carla Diaz" for row in fl["rows"]) and all(row[2] == "MASKED" for row in fl["rows"]), str(fl["rows"])[:200])
    check(f"{mode}: failing rows of a suite need SELECT (403 for the engineer)", engineer.get(f"/api/quality/suites/{sid}/failures", params={"expectation": d["expectations"][0]["id"]}).status_code == 403)
    if mode == "grants":
        check("grants: BROWSE only does not read a suite (403)", viewer.get(f"/api/quality/suites/{sid}").status_code == 403)
        listing = viewer.get("/api/quality/suites").json()["suites"]
        check("grants: BROWSE only sees the suite in the list with verdicts, the checks without parameters",
              len(listing) == 1 and listing[0]["latest"]["total_rows"] is None and all(e["params"] == {} for e in listing[0]["expectations"]), str(listing)[:200])
        check("grants: nobody without access sees the suite in a list", engineer.get("/api/quality/suites").json()["suites"] == [] and engineer.get("/api/quality/summary").json()["tables"] == [])
    # who may change a suite: owner, administrator, a manager of the table; not everyone who may edit it
    mine = editor.post("/api/quality/suites", {"name": "editors own", "table": T, "expectations": EXPS[:1]})
    check(f"{mode}: an Editor makes a suite on a table they may edit", mine.status_code == 200, mine.text[:150])
    check(f"{mode}: another Editor cannot change the owner's suite (403)", tagger.put(f"/api/quality/suites/{sid}", {"description": "x"}).status_code == 403)
    check(f"{mode}: MODIFY does not change another person's suite (403)", editor.put(f"/api/quality/suites/{sid}", {"description": "x"}).status_code == 403)
    check(f"{mode}: nor delete it (403)", editor.call("DELETE", f"/api/quality/suites/{sid}").status_code == 403)
    check(f"{mode}: a manager of the table changes the editor's suite", manager.put(f"/api/quality/suites/{mine.json()['id']}", {"description": "managed"}).status_code == 200)
    check(f"{mode}: the suite says who may change it", editor.get(f"/api/quality/suites/{sid}").json()["can_manage"] is False and owner.get(f"/api/quality/suites/{sid}").json()["can_manage"] is True)
    check(f"{mode}: the person deletes their own suite", editor.call("DELETE", f"/api/quality/suites/{mine.json()['id']}").status_code == 200)
    check(f"{mode}: deleting it again is 404", editor.call("DELETE", f"/api/quality/suites/{mine.json()['id']}").status_code == 404)
    # custom SQL runs as whoever last wrote it: a manager who adds SQL does not lend the owner's rights to it
    locked = f"{CAT}.{SCHEMA}.locked_ra"
    for statement in (f"create table {locked} (id integer)", f"insert into {locked} values (1)"):
        assert owner.sql(statement).status_code == 200, statement
    sql_check = {"type": "custom_sql", "params": {"sql": f"select * from {locked} where id = 2"}}
    own = owner.post("/api/quality/suites", {"name": "run as", "table": T, "expectations": EXPS[1:2]}).json()["id"]
    check(f"{mode}: a new suite runs as its owner", suites.run_as(quality_store.get_suite(own)) == owner.name)
    check(f"{mode}: a manager adds custom SQL to the owner's suite", manager.put(f"/api/quality/suites/{own}", {"expectations": [*EXPS[1:2], sql_check]}).status_code == 200)
    check(f"{mode}: the suite now runs as that manager", suites.run_as(quality_store.get_suite(own)) == manager.name)
    check(f"{mode}: a description edit by the owner leaves the run-as identity", owner.put(f"/api/quality/suites/{own}", {"description": "x"}).status_code == 200 and suites.run_as(quality_store.get_suite(own)) == manager.name)
    with governance.as_owner(suites.run_as(quality_store.get_suite(own))):
        suites.run_suite(quality_store.get_suite(own), "schedule", suites.run_as(quality_store.get_suite(own)))
    last = quality_store.list_runs(own, 1)[0]
    check(f"{mode}: the scheduled run as the manager is denied what the manager may not read", last["actor"] == manager.name and last["status"] in ("error", "failed") and not last["success"], str(last)[:300])
    kept = quality_store.get_suite(own)["expectations"]
    check(f"{mode}: the owner saving the same SQL again does not take over the run-as identity", owner.put(f"/api/quality/suites/{own}", {"expectations": kept}).status_code == 200 and suites.run_as(quality_store.get_suite(own)) == manager.name)
    owner.put(f"/api/quality/suites/{own}", {"expectations": [*EXPS[1:2], {**sql_check, "params": {"sql": f"select * from {locked} where id = 3"}}]})
    check(f"{mode}: the owner changing the SQL runs it as the owner again", suites.run_as(quality_store.get_suite(own)) == owner.name)
    with governance.as_owner(owner.name):
        suites.run_suite(quality_store.get_suite(own), "schedule", owner.name)
    check(f"{mode}: and the owner may read it", quality_store.list_runs(own, 1)[0]["status"] == "passed", str(quality_store.list_runs(own, 1)[0])[:300])
    suites._claim(sid)
    r = owner.post(f"/api/quality/suites/{sid}/run")
    suites._running.discard(sid)
    check(f"{mode}: a run started while the suite runs is 409", r.status_code == 409, str(r.status_code))
    profile = owner.post("/api/quality/profile", {"table": T})
    check(f"{mode}: the profile proposes checks", profile.status_code == 200 and profile.json()["proposals"], profile.text[:120])
    if mode == "grants":
        check("grants: the profile needs SELECT (403)", engineer.post("/api/quality/profile", {"table": T}).status_code in (403, 404))

    # the job gate: an account that may not read the table logs nothing about it
    lines: list[str] = []
    runs_before = len(quality_store.list_runs(sid, 500))
    with governance.as_principal(engineer.principal):
        ok, why = gate.run_gate({"suite_id": sid, "fail_on": "error"}, lines.append, type("S", (), {"is_set": lambda self: False})())
    check(f"{mode}: a job gate run as an account that may not read the table fails without naming it", (not ok) and T not in (why or "") and not any(T in x or "customers" in x for x in lines) and len(quality_store.list_runs(sid, 500)) == runs_before, f"{ok} {why} {lines}")
    with governance.as_principal(settings_store.owner()):
        ok, why = gate.run_gate({"suite_id": sid, "fail_on": "any"}, lines.append, type("S", (), {"is_set": lambda self: False})())
    check(f"{mode}: the same gate run by an account that may read it runs the suite and fails on its failures", not ok and "failed" in (why or "") and len(quality_store.list_runs(sid, 500)) == runs_before + 1, f"{ok} {why}")

    # ------------------------------------------------------------------ data contracts
    prop = owner.get("/api/contracts/propose", params={"table": T}).json()
    cbody = {"table": T, "description": "customers", "status": "active", "schema": prop["schema"],
             "expectations": [{"type": "in_set", "column": "country", "params": {"values": ["US", "UK", "ES"]}},
                              {"type": "custom_sql", "params": {"sql": f"select * from {T} where amount < 0 and name = 'Secret Name'"}}],
             "freshness_sla": {"column": "created_at", "max_age_hours": 87600}, "schedule": "0 */6 * * *"}
    check(f"{mode}: a contract needs MANAGE (403 for MODIFY)", editor.post("/api/contracts", cbody).status_code == 403)
    r = owner.post("/api/contracts", cbody)
    check(f"{mode}: the owner makes a contract", r.status_code == 201, r.text[:150])
    cid2 = r.json()["id"]
    check(f"{mode}: a second contract for the table is 409", owner.post("/api/contracts", cbody).status_code == 409)
    for who in (owner, analyst):
        got = who.get(f"/api/contracts/{cid2}").json()
        check(f"{mode}: {who.name} reads the check parameters of the contract", got["expectations"][0]["params"] == {"values": ["US", "UK", "ES"]} and "Secret Name" in got["expectations"][1]["params"]["sql"])
    if mode == "grants":
        got = viewer.get(f"/api/contracts/{cid2}").json()
        check("grants: BROWSE only sees the contract's schema and checks, not allowed values or SQL", got["schema"] and all(e["params"] == {} for e in got["expectations"]), str(got["expectations"])[:200])
    r = owner.post(f"/api/contracts/{cid2}/check")
    check(f"{mode}: the owner checks the contract", r.status_code == 200 and r.json()["status"] == "compatible", r.text[:200])
    r = editor.post(f"/api/contracts/{cid2}/check")
    check(f"{mode}: a check by a person a policy limits is refused (403)", r.status_code == 403 and "row filter or column mask" in error_text(r), f"{r.status_code} {r.text[:120]}")
    ci = editor.post("/api/contracts/check", {"tables": [T]}).json()
    check(f"{mode}: a CI check by that person reports the refusal, not a pass", ci["ok"] is False and ci["results"][0]["violations"][0]["kind"] == "check_failed", str(ci)[:200])
    n_checks = len(contract_store.checks(cid2, 200))
    with governance.as_owner(editor.name):
        contracts._scheduled(cid2)
    last = contract_store.checks(cid2, 1)[0]
    check(f"{mode}: a scheduled check that could not run is recorded", len(contract_store.checks(cid2, 200)) == n_checks + 1 and last["status"] == "breaking" and last["report"]["violations"][0]["kind"] == "check_failed")
    shown = editor.get(f"/api/contracts/{cid2}").json()["last_check"]["report"]
    check(f"{mode}: a person a policy limits sees no observed values in the contract report", shown["expectations"] is None or all(x["observed_value"] is None for x in shown["expectations"]["results"]))
    check(f"{mode}: a contract changed by MODIFY is refused", editor.put(f"/api/contracts/{cid2}", {**cbody, "description": "x"}).status_code == 403)
    mgr_body = {**cbody, "expectations": [*cbody["expectations"], sql_check]}
    check(f"{mode}: a contract made with custom SQL runs as its creator", contract_store.get(cid2)["run_as"] == owner.name)
    check(f"{mode}: a manager adds custom SQL to the contract", manager.put(f"/api/contracts/{cid2}", mgr_body).status_code == 200 and contract_store.get(cid2)["run_as"] == manager.name)
    n_checks = len(contract_store.checks(cid2, 200))
    with governance.as_owner(manager.name):
        contracts._scheduled(cid2)
    last = contract_store.checks(cid2, 1)[0]
    check(f"{mode}: the scheduled check as the manager is denied what the manager may not read", len(contract_store.checks(cid2, 200)) == n_checks + 1 and last["status"] != "compatible", str(last["report"])[:300])
    check(f"{mode}: the owner changing the contract's SQL takes the run-as identity back", owner.put(f"/api/contracts/{cid2}", {**mgr_body, "expectations": [*cbody["expectations"], {**sql_check, "params": {"sql": sql_check["params"]["sql"].replace("= 2", "= 3")}}]}).status_code == 200
          and contract_store.get(cid2)["run_as"] == owner.name)

    # constraints: a Delta NOT NULL column is NOT NULL for a contract and for an erasure plan (DuckDB's view over the files reports every column as nullable)
    cons = f"{CAT}.{SCHEMA}.cons"
    for statement in (f"create table {cons} (id integer not null, email varchar) using delta", f"insert into {cons} values (1, 'a@b.com'), (2, 'c@d.com')"):
        assert owner.sql(statement).status_code == 200, statement
    proposed = owner.get("/api/contracts/propose", params={"table": cons}).json()
    check(f"{mode}: a contract proposed for a Delta table keeps its NOT NULL column", [c["nullable"] for c in proposed["schema"]] == [False, True], str(proposed["schema"]))
    made = owner.post("/api/contracts", {"table": cons, "status": "active", "schema": proposed["schema"], "expectations": []})
    checked = owner.post(f"/api/contracts/{made.json()['id']}/check").json()
    check(f"{mode}: and checking it finds no nullability change", checked["status"] == "compatible" and checked["violations"] == [], str(checked["violations"]))
    plan = owner.post("/api/pii/erasure/preview", {"identifier": "1", "targets": [{"table": cons, "columns": ["id"], "action": "null"}]}).json()["tables"][0]
    check(f"{mode}: an erasure plan that nulls a NOT NULL Delta column says so instead of failing at run time", plan["eligible"] is False and "not nullable" in plan["reason"], str(plan))

    # ------------------------------------------------------------------ anomaly monitors
    check(f"{mode}: a monitor needs MANAGE (403 for MODIFY)", editor.post("/api/anomalies/monitors", {"table": T}).status_code == 403)
    check(f"{mode}: a monitor by an Analyst is refused", analyst.post("/api/anomalies/monitors", {"table": T}).status_code == 403)
    r = owner.post("/api/anomalies/monitors", {"table": T, "min_history": 8})
    check(f"{mode}: the owner makes a monitor", r.status_code == 201, r.text[:150])
    mid = r.json()["id"]
    check(f"{mode}: one monitor per table (409)", owner.post("/api/anomalies/monitors", {"table": T}).status_code == 409)
    r = owner.post("/api/anomalies/monitors", {"table": D, "min_history": 8})
    mid_d = r.json()["id"]
    check(f"{mode}: the owner collects now", owner.post(f"/api/anomalies/monitors/{mid}/collect").status_code == 200)
    owner.post(f"/api/anomalies/monitors/{mid}/collect")
    series = lambda who: who.get(f"/api/anomalies/monitors/{mid}/series", params={"metric": "row_count"})  # noqa: E731
    check(f"{mode}: the series holds the whole table's row count", [p["value"] for p in series(owner).json()["points"]] == [5.0, 5.0])
    check(f"{mode}: SELECT without a policy reads the series", [p["value"] for p in series(analyst).json()["points"]] == [5.0, 5.0])
    check(f"{mode}: a person a policy limits gets no values of the series", all(p["value"] is None for p in series(editor).json()["points"]) and series(editor).json()["values_hidden"] is True)
    if mode == "grants":
        check("grants: BROWSE only gets no values of the series", all(p["value"] is None for p in series(viewer).json()["points"]))
        check("grants: nobody without access reads the series (403)", series(engineer).status_code == 403)
        check("grants: nobody without access sees the monitor in a list", engineer.get("/api/anomalies/monitors").json() == [] and engineer.get("/api/anomalies").json() == [])
    check(f"{mode}: collect now by someone who is neither owner nor manager is 403", analyst.post(f"/api/anomalies/monitors/{mid}/collect").status_code == 403)
    check(f"{mode}: a manager of the table changes the monitor", manager.put(f"/api/anomalies/monitors/{mid_d}", {"sensitivity": "high"}).status_code == 200)
    check(f"{mode}: the monitor says who may change it", next(m for m in manager.get("/api/anomalies/monitors").json() if m["id"] == mid)["can_manage"] is True)
    # a monitor whose owner a policy limits refuses to collect and says why
    anomaly_store.update_monitor(mid, {"owner": editor.name}, int(time.time() * 1000))
    r = owner.post(f"/api/anomalies/monitors/{mid}/collect")
    check(f"{mode}: collecting for an owner a policy limits is refused (403) and nothing is stored", r.status_code == 403 and "row filter or column mask" in error_text(r) and len(anomaly_store.series(mid, "row_count", 0)) == 2, f"{r.status_code} {r.text[:150]}")
    check(f"{mode}: the monitor shows the failed collection", (anomaly_store.get_monitor(mid)["last_status"] or "") == "error", str(anomaly_store.get_monitor(mid)))
    anomaly_store.update_monitor(mid, {"owner": owner.name}, int(time.time() * 1000))
    # acknowledge twice, mute twice
    point = {"ts": int(time.time() * 1000), "value": 50.0, "severity": "high", "score": 3.0, "z": 9.0, "expected": 5.0, "lower": 4.0, "upper": 6.0}
    ep = anomaly_store.open_anomaly(mid, "row_count", T, "open", point)
    check(f"{mode}: a person a policy limits gets the anomaly without its numbers", editor.get("/api/anomalies", params={"table": T}).json()[0]["observed"] is None and analyst.get("/api/anomalies", params={"table": T}).json()[0]["observed"] == 50.0)
    check(f"{mode}: acknowledging an anomaly", analyst.call("POST", f"/api/anomalies/{ep['id']}/acknowledge", json={}).status_code in (200, 403))
    first_ack = owner.call("POST", f"/api/anomalies/{ep['id']}/acknowledge", json={"note": "looking"})
    second_ack = owner.call("POST", f"/api/anomalies/{ep['id']}/acknowledge", json={})
    check(f"{mode}: acknowledging twice answers 409 the second time", (first_ack.status_code, second_ack.status_code) in ((200, 409), (409, 409)), f"{first_ack.status_code} {second_ack.status_code}")
    m1 = owner.post(f"/api/anomalies/monitors/{mid}/mute", {"metric": "row_count", "hours": 2})
    m2 = owner.post(f"/api/anomalies/monitors/{mid}/mute", {"metric": "row_count", "hours": 2})
    check(f"{mode}: muting twice is one mute", m1.status_code == 200 and m2.status_code == 200 and len(anomaly_store.mutes_of(mid)) == 1)
    check(f"{mode}: unmuting twice answers 404 the second time", (owner.call("DELETE", f"/api/anomalies/monitors/{mid}/mute", params={"metric": "row_count"}).status_code,
                                                                 owner.call("DELETE", f"/api/anomalies/monitors/{mid}/mute", params={"metric": "row_count"}).status_code) == (200, 404))

    # ------------------------------------------------------------------ the Quality tab of the table page
    base = f"/api/catalog/table/{CAT}/{SCHEMA}/customers"
    paths = (base + "/quality", base + "/insights", f"/api/contracts/by-table?table={T}", f"/api/anomalies?table={T}", f"/api/pii/table?table={T}", "/api/quality/summary", "/api/anomalies/monitors", "/api/contracts")
    for who in (owner, analyst, editor, viewer, engineer):
        codes = {p.split("?")[0].rsplit("/", 1)[-1]: who.get(p).status_code for p in paths}
        check(f"{mode}: the table page calls answer 2xx or 403 for {who.name}", all(c in (200, 403) for c in codes.values()), str(codes))
    if mode == "grants":
        q = viewer.get(base + "/quality").json()
        check("grants: BROWSE only sees the table's checks as verdicts without parameters", all(s["latest"] is None or s["latest"]["total_rows"] is None for s in q["suites"]) and all(e["params"] == {} for s in q["suites"] for e in s["expectations"]))

    # ------------------------------------------------------------------ rename and drop
    renamed = f"{CAT}.{SCHEMA}.customers_v2"
    r = owner.call("PUT", "/api/catalog/rename", json={"fqn": T, "name": "customers_v2"})
    if r.status_code == 200:
        check(f"{mode}: a renamed table keeps its suites, monitors and scans under the new name",
              any(s["table_fqn"] == renamed for s in quality_store.list_suites(None)) and anomaly_store.list_monitors(renamed) != [] and pii_store.list_scans(renamed, 5) != [] and not quality_store.list_suites(T))
        owner.call("PUT", "/api/catalog/rename", json={"fqn": renamed, "name": "customers"})
    else:
        check(f"{mode}: renaming the table works ({r.status_code})", False, r.text[:150])
    r = owner.call("DELETE", f"/api/catalog/tables/{CAT}/{SCHEMA}/customers")
    check(f"{mode}: dropping the table works", r.status_code == 200, f"{r.status_code} {r.text[:150]}")
    check(f"{mode}: a dropped table takes its suites, monitors and scans with it", quality_store.list_suites(T) == [] and anomaly_store.list_monitors(T) == [] and pii_store.list_scans(T, 5) == [])
    check(f"{mode}: erasure certificates stay after the drop", pii_store.certificate_count() >= 1)


build("grants")
table_state("grants")
build("open")
table_state("open")

print()
if failures:
    print(f"{len(failures)} check(s) failed:")
    for f in failures:
        print("  - " + f)
    sys.exit(1)
print("all checks passed")
