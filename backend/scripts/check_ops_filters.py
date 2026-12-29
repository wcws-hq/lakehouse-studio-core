#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the audit filters, the audit outcome words, the contract CI check limits and the contract freshness SLA column. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_ops_filters.py

Runs the real app in-process (FastAPI TestClient, sign-in off, so the caller is the workspace owner) against a throwaway LAKEHOUSE_HOME. It checks that:

  search        a % or _ typed in the audit search or the area filter is a character to find, not a wildcard (it used to match every row)
  time range    `since` and `until` of the audit export compare moments: a bare `until` date includes that whole day, an offset such as +05:30 and a
                compact date such as 20261016 mean what they say (they used to be compared as text against the UTC column)
  outcomes      a backup verification that fails is audited as `failed`, the word the audit export's outcome filter offers, not `failure`
  ci check      `POST /api/contracts/check` refuses a list of more than 200 tables and checks a table named twice once
  freshness     a contract's freshness SLA must name a date, timestamp or text column: a number column was saved and then reported 'breaking' on every check
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-opsfilters-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "disabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        failures.append(name)


def actions(**filters: str) -> set[str]:
    return {r["action"] for r in settings_store.iter_audit(**filters)}


def main() -> None:
    settings_store.record_audit("filters", "probe.plain", "probe", details={"note": "nothing special"})
    settings_store.record_audit("filters", "probe_under", "probe", details={"note": "100% done"})
    settings_store.record_audit("filters", "probe%pct", "probe", target_name="a_b")
    page = settings_store.query_audit(None, None, "%", 50, 0)
    found = {i["action"] for i in page["items"]}
    check("search: % finds rows that contain a percent sign and not the others", "probe_under" in found and "probe.plain" not in found)
    page = settings_store.query_audit(None, None, "a_b", 50, 0)
    check("search: _ is a character, not 'any one character'", {i["action"] for i in page["items"]} == {"probe%pct"})
    check("area filter: probe_ matches the underscore row only", {i["action"] for i in settings_store.query_audit(None, "probe_", None, 50, 0)["items"]} == {"probe_under"})
    check("area filter: a typed % no longer widens the prefix", {i["action"] for i in settings_store.query_audit(None, "probe%", None, 50, 0)["items"]} == {"probe%pct"})
    check("export filter: q and action are escaped the same way", "probe.plain" not in actions(q="%") and "probe_under" in actions(q="%") and actions(action="probe%") == {"probe%pct"})

    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    check("time range: a bare until date includes that whole day", {"probe.plain", "probe_under", "probe%pct"} <= actions(until=today))
    check("time range: a bare since date starts at that day", {"probe.plain"} <= actions(since=today))
    check("time range: compact dates are read as dates", {"probe.plain"} <= actions(since=now.strftime("%Y%m%d"), until=now.strftime("%Y%m%d")))
    check("time range: tomorrow's since finds nothing", not actions(since=(now + timedelta(days=1)).date().isoformat()))
    ahead = (now + timedelta(hours=2)).astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat(timespec="seconds")
    check("time range: an offset is converted before comparing", not actions(since=ahead))
    behind = (now - timedelta(hours=2)).astimezone(timezone(timedelta(hours=-7))).isoformat(timespec="seconds")
    check("time range: an offset in the past includes today's rows", {"probe.plain"} <= actions(since=behind))

    client = TestClient(app, base_url="http://localhost")  # with sign-in off the app refuses host names other than loopback ones
    r = client.get("/api/settings/audit/export", params={"format": "ndjson", "q": "%", "until": today})
    check("export: q=% with a bare until answers 200 and only the percent row", r.status_code == 200 and "probe_under" in r.text and "probe.plain" not in r.text)
    r = client.get("/api/settings/audit/export", params={"since": "garbage"})
    check("export: a since that is not a date is refused with 400", r.status_code == 400)

    r = client.post("/api/backups", json={"passphrase": "correct horse", "note": "ops filters check"})
    check("backup: an encrypted backup starts", r.status_code == 202)
    if r.status_code == 202:
        backup_id = r.json()["id"]
        deadline = datetime.now() + timedelta(seconds=120)
        while datetime.now() < deadline:
            row = client.get(f"/api/backups/{backup_id}").json()
            if row["status"] != "running":
                break
        r = client.post(f"/api/backups/{backup_id}/verify", json={"passphrase": "wrong passphrase"})
        check("backup: a wrong passphrase is reported as not ok", r.status_code == 200 and r.json()["ok"] is False)
        outcome = [x["outcome"] for x in settings_store.query_audit(None, "backup.verify", None, 5, 0)["items"]]
        check("backup: the failed verification is audited as 'failed'", outcome[:1] == ["failed"])
        client.delete(f"/api/backups/{backup_id}")

    r = client.post("/api/contracts/check", json={"tables": [f"warehouse.s.t{i}" for i in range(201)]})
    check("ci check: more than 200 tables is refused with 422", r.status_code == 422)
    r = client.post("/api/contracts/check", json={"tables": ["warehouse.s.nope", " warehouse.s.nope "]})
    check("ci check: a table without a contract answers 404 once", r.status_code == 404)

    from app.quality import contracts
    from app.quality.common import QualityError

    def sla_error(column: str) -> str:
        body = {"schema": [{"name": "id", "type": "INTEGER"}, {"name": "at", "type": "TIMESTAMP"}, {"name": "d", "type": "DATE"}, {"name": "iso", "type": "VARCHAR"}],
                "freshness_sla": {"column": column, "max_age_hours": 24}}
        try:
            contracts.normalize(body, "duckdb")
        except QualityError as e:
            return str(e)
        return ""

    check("contract: a freshness SLA on an integer column is refused at save (it could only ever be 'breaking')", "use a date or timestamp column" in sla_error("id"))
    check("contract: a freshness SLA on a timestamp, a date or an ISO text column is accepted", not (sla_error("at") or sla_error("d") or sla_error("iso")))
    check("contract: an empty freshness column asks for a column", "Choose the date or timestamp column" in sla_error(""))


try:
    main()
finally:
    import shutil

    shutil.rmtree(HOME, ignore_errors=True)

if failures:
    print(f"\n{len(failures)} check(s) failed")
    sys.exit(1)
print("\nall checks passed")
