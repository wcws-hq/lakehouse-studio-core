#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for Recents of saved queries. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_walkcore.py

Runs the real app in-process (FastAPI TestClient, auth off) against a throwaway LAKEHOUSE_HOME:

  plain read     GET /api/queries/{id} (the dropdown of a parameter does this) leaves Recents alone
  opened         GET /api/queries/{id}?open=true puts the query into Recents and counts one open
  twice          opening it again keeps one Recents row and counts the second open
  unknown        an unknown id answers 404 with and without the flag, and records nothing
  other kinds    the flag on a notebook id answers 404 and does not count an open for the notebook

and for the tables the Learn courses query (`app/learn_data.py`, a fresh workspace has none of them):

  needed         the status of a course whose practice SQL reads them says needed and not loaded, an unknown course answers 404, a lesson query fails before the load
  failure        missing tutorial files answer 409, a model that cannot be built answers 400, and each leaves no table behind (nothing is half filled)
  load           the first load makes all eight with the CSV rows and derived rows, a lesson query then works
  twice          the second load makes nothing and changes no row; a table someone made under one of the names is never touched
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-walkcore-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR", "LAKEHOUSE_AUTH"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import learn_data  # noqa: E402
from app.main import app  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def recents(c: TestClient) -> dict[str, dict]:
    r = c.get("/api/home/recents")
    return {i["id"]: i for i in r.json()["items"]} if r.status_code == 200 else {}


def popular(c: TestClient) -> dict[str, dict]:
    r = c.get("/api/home?tab=popular")
    return {i["id"]: i for i in r.json()["resources"]} if r.status_code == 200 else {}


try:
    c = TestClient(app, base_url="http://127.0.0.1:8000", headers={"Origin": "http://127.0.0.1:3000"})
    q = c.post("/api/queries", json={"name": "walkcore-recents", "statement": "select 1"})
    check("create query", q.status_code == 201, q.text[:200])
    qid = q.json()["id"]
    nb = c.post("/api/workspace/nodes", json={"parent_id": "home", "name": "walkcore-nb", "kind": "notebook"})
    check("create notebook", nb.status_code in (200, 201), nb.text[:200])
    nid = nb.json()["id"]

    r = c.get(f"/api/queries/{qid}")
    check("plain read answers", r.status_code == 200, r.text[:200])
    check("plain read leaves Recents alone", qid not in recents(c))

    r = c.get(f"/api/queries/{qid}?open=true")
    check("open answers with the query", r.status_code == 200 and r.json()["id"] == qid, r.text[:200])
    got = recents(c).get(qid)
    check("opened query is in Recents", got is not None and got["type"] == "Query", str(got))
    check("one open counted", popular(c).get(qid, {}).get("open_count") == 1, str(popular(c).get(qid)))

    r = c.get(f"/api/queries/{qid}?open=true")
    check("second open answers", r.status_code == 200)
    check("still one Recents row", sum(1 for i in recents(c).values() if i["id"] == qid) == 1)
    check("second open counted", popular(c).get(qid, {}).get("open_count") == 2, str(popular(c).get(qid)))

    for suffix in ("", "?open=true"):
        r = c.get(f"/api/queries/nope{suffix}")
        check(f"unknown id answers 404 {suffix or 'plain'}", r.status_code == 404, f"{r.status_code} {r.text[:120]}")

    before = popular(c).get(nid, {}).get("open_count", 0)
    r = c.get(f"/api/queries/{nid}?open=true")
    check("notebook id through the query route is refused", r.status_code in (403, 404), f"{r.status_code} {r.text[:120]}")
    check("and counts no open for the notebook", popular(c).get(nid, {}).get("open_count", 0) == before)

    def count(table: str) -> int | None:
        r = c.post("/api/sql/execute", json={"statement": f"select count(*) from warehouse.main.{table}"})
        return r.json()["rows"][0][0] if r.status_code == 200 else None

    st = c.get("/api/learn/sample-data?course=sql-basics")
    check("status of a course that reads the tables", st.status_code == 200 and st.json()["needed"] is True and st.json()["loaded"] is False
          and len(st.json()["missing"]) == 8 and st.json()["can_load"] is True, st.text[:200])
    check("unknown course answers 404", c.get("/api/learn/sample-data?course=nope").status_code == 404)
    check("a lesson query fails before the load", c.post("/api/sql/execute", json={"statement": "select * from warehouse.main.sales_transactions"}).status_code == 400)

    seeds = learn_data.SEEDS
    learn_data.SEEDS = Path(HOME) / "no-such-folder"
    r = c.post("/api/learn/sample-data")
    check("missing tutorial files answer 409", r.status_code == 409, f"{r.status_code} {r.text[:120]}")
    learn_data.SEEDS = seeds
    check("and nothing was made", len(c.get("/api/learn/sample-data?course=sql-basics").json()["missing"]) == 8)

    real = learn_data.TABLES
    learn_data.TABLES = tuple(t if t.name != "stg_customers" else learn_data.Table(t.name, t.columns, "select nope from {raw_customers}") for t in real)
    r = c.post("/api/learn/sample-data")
    check("a model that cannot be built answers 400", r.status_code == 400, f"{r.status_code} {r.text[:120]}")
    check("and leaves no table behind", len(c.get("/api/learn/sample-data?course=sql-basics").json()["missing"]) == 8)
    learn_data.TABLES = real

    r = c.post("/api/learn/sample-data")
    check("first load answers with eight tables made", r.status_code == 200 and len(r.json()["created"]) == 8 and r.json()["loaded"] is True, r.text[:200])
    counts = {t: count(t) for t in learn_data.table_names()}
    check("seed rows come from the CSV files", (counts["sales_transactions"], counts["raw_customers"], counts["raw_orders"]) == (5, 12, 40), str(counts))
    check("derived tables are filled", counts["sales_by_franchise"] and counts["stg_orders"] and counts["customer_orders"] == 12 and counts["revenue_by_region"], str(counts))
    lesson = c.post("/api/sql/execute", json={"statement": "select franchise, sum(quantity * unit_price) as revenue from sales_transactions group by franchise"})
    check("a lesson query works after the load", lesson.status_code == 200 and lesson.json()["row_count"] > 0, lesson.text[:150])

    r = c.post("/api/learn/sample-data")
    check("second load makes nothing", r.status_code == 200 and r.json()["created"] == [], r.text[:200])
    check("and changes no row", {t: count(t) for t in learn_data.table_names()} == counts)

    c.post("/api/sql/execute", json={"statement": "drop table warehouse.main.sales_by_franchise"})
    c.post("/api/sql/execute", json={"statement": "create table warehouse.main.sales_by_franchise (mine integer)"})
    c.post("/api/sql/execute", json={"statement": "insert into warehouse.main.sales_by_franchise values (42)"})
    r = c.post("/api/learn/sample-data")
    check("a table someone made is not made again", r.status_code == 200 and r.json()["created"] == [], r.text[:200])
    mine = c.post("/api/sql/execute", json={"statement": "select mine from warehouse.main.sales_by_franchise"})
    check("and is not touched", mine.status_code == 200 and mine.json()["rows"] == [[42]], mine.text[:150])
finally:
    shutil.rmtree(HOME, ignore_errors=True)

print()
print("FAILED: " + ", ".join(failures) if failures else "all checks passed")
sys.exit(1 if failures else 0)
