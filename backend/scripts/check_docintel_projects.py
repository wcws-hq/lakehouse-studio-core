#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for project names and results tables of Document Intelligence. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_docintel_projects.py

Runs in-process against a throwaway LAKEHOUSE_HOME (no workspace data is touched), over HTTP with sign-in off. It checks that:

  names        a project, schema, queue or evaluation set name is trimmed, cannot be blank and cannot hold control characters or text-direction overrides, on create and on
               rename, so the name a person types to confirm a delete is the name they can see
  tables       two projects never write to one results table: names that differ only in case, spacing or punctuation make the same default table name and are refused on create and
               on rename (409), a project pinned to another project's table is refused, a name with no ASCII letters is named after the project id and never collides, and a
               project that already shares a table can still be edited
  isolation    the results page of a project shows only its own documents, and deleting a project leaves another project's table alone
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-docintel-projects-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "disabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

BASE = "/api/docintel"
failures: list[str] = []
client: TestClient


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS  " if ok else "FAIL  ") + name + (f"  {detail[:300]}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def call(method: str, path: str, **kw):
    return client.request(method, BASE + path, **kw)


def make(name: str, **settings):
    return call("POST", "/projects", json={"name": name, "settings": settings})


def names() -> None:
    print("\n== names")
    for label, bad in (("blank", "   "), ("a tab", "tab\there"), ("a line break", "line\nbreak"), ("a NUL byte", "nul\x00byte"), ("a text-direction override", "\u202eRTL"),
                       ("a C1 control character", "c1\x85char")):
        r = make(bad)
        check(f"project name {label} is refused", r.status_code == 422, f"{r.status_code} {r.text}")
    r = make("  Spaced name  ")
    check("a project name is trimmed", r.status_code == 201 and r.json()["name"] == "Spaced name", r.text)
    check("the trimmed name is the one that counts as taken", make("Spaced name").status_code == 409)
    check("emoji, accents and right-to-left letters are fine", all(make(n).status_code == 201 for n in ("Rechnungen \U0001F4C4", "Caf\u00e9 factures", "\u05e9\u05dc\u05d5\u05dd")))
    pid = r.json()["id"]
    check("a rename to a blank name is refused", call("PUT", f"/projects/{pid}", json={"name": "  "}).status_code == 422)
    check("a rename with a control character is refused", call("PUT", f"/projects/{pid}", json={"name": "a\x01b"}).status_code == 422)
    check("the name did not change", call("GET", f"/projects/{pid}").json()["name"] == "Spaced name")
    renamed = call("PUT", f"/projects/{pid}", json={"name": "  Renamed  "})
    check("a rename is trimmed too", renamed.status_code == 200 and renamed.json()["name"] == "Renamed", renamed.text)

    body = {"name": "s", "fields": [{"name": "a", "type": "string"}]}
    check("a schema name that is blank is refused", call("POST", "/schemas", json={"name": " ", "project_id": pid, "body": body}).status_code == 422)
    check("a schema name with a control character is refused", call("POST", "/schemas", json={"name": "a\x01b", "project_id": pid, "body": body}).status_code == 422)
    schema = call("POST", "/schemas", json={"name": " invoice ", "project_id": pid, "body": body})
    check("a schema name is trimmed", schema.status_code == 201 and schema.json()["name"] == "invoice", schema.text)
    check("a schema rename to a blank name is refused", call("PUT", f"/schemas/{schema.json()['id']}", json={"name": " "}).status_code == 422)
    check("a queue name that is blank is refused", call("POST", "/queues", json={"name": "\t", "project_id": pid}).status_code == 422)
    check("an evaluation set name with a control character is refused", call("POST", "/eval/sets", json={"name": "x\x07y", "project_id": pid}).status_code == 422)
    queue = call("POST", "/queues", json={"name": "  Review  ", "project_id": pid})
    check("a queue name is trimmed", queue.status_code == 201 and queue.json()["name"] == "Review", queue.text)


def tables() -> None:
    print("\n== results tables")
    first = make("Invoices 2026")
    check("the first project gets the table named after it", first.status_code == 201 and first.json()["results_table"].endswith(".docintel.invoices_2026"), first.text)
    for label, same in (("another case", "INVOICES 2026"), ("hyphen instead of a space", "invoices-2026"), ("punctuation around it", "Invoices 2026!"), ("underscores", "invoices__2026")):
        r = make(same)
        check(f"a name that only differs by {label} is refused (409) and names the other project", r.status_code == 409 and "Invoices 2026" in r.text and "results table" in r.text, f"{r.status_code} {r.text}")
    check("nothing was created by the refused names", [p["name"] for p in call("GET", "/projects").json()["items"] if p["name"] != "Invoices 2026" and "nvoices" in p["name"].lower()] == [])
    other = make("Receipts")
    check("a different name is fine", other.status_code == 201)
    rid = other.json()["id"]
    rename = call("PUT", f"/projects/{rid}", json={"name": "invoices.2026"})
    check("a rename onto another project's table is refused (409)", rename.status_code == 409, rename.text)
    check("the project kept its name and table", call("GET", f"/projects/{rid}").json()["name"] == "Receipts" and call("GET", f"/projects/{rid}").json()["results_table"].endswith(".docintel.receipts"))
    own = call("PUT", f"/projects/{first.json()['id']}", json={"name": "INVOICES 2026"})
    check("a project can change the case of its own name", own.status_code == 200 and own.json()["results_table"].endswith(".docintel.invoices_2026"), own.text)

    catalog = first.json()["results_table"].rsplit(".", 2)[0]
    pinned = make("Pinned", results_table=other.json()["results_table"])
    check("a project pinned to another project's table is refused (409)", pinned.status_code == 409, f"{pinned.status_code} {pinned.text}")
    free = make("Pinned", results_table=f"{catalog}.docintel.pinned_somewhere_else")
    check("a project pinned to a free table is fine", free.status_code == 201 and free.json()["results_table"] == f"{catalog}.docintel.pinned_somewhere_else", free.text)
    repin = call("PUT", f"/projects/{free.json()['id']}", json={"settings": {**free.json()["settings"], "results_table": first.json()["results_table"]}})
    check("pinning an existing project to another project's table is refused (409)", repin.status_code == 409, repin.text)
    quiet = make("Quiet", write_results=False)
    same_name = make("QUIET")
    check("a project that writes no results does not take a table name", quiet.status_code == 201 and quiet.json()["results_table"] is None and same_name.status_code == 201, same_name.text)

    hebrew, arabic = make("\u05d1\u05d9\u05ea"), make("\u0645\u0631\u062d\u0628\u0627")
    check("names with no ASCII letters are named after the project id and never collide", hebrew.status_code == 201 and arabic.status_code == 201
          and arabic.json()["results_table"].endswith(arabic.json()["id"]) and hebrew.json()["results_table"] != arabic.json()["results_table"], f"{hebrew.status_code} {arabic.status_code} {arabic.text}")

    # a project that already shares a table (made before the check existed) can still be edited
    from app.stores import docintel as store

    legacy = store.create_project("invoices_2026", "", {}, "check")
    check("a stored project that shares a table can still be edited", call("PUT", f"/projects/{legacy['id']}", json={"description": "still editable"}).status_code == 200)


def isolation() -> None:
    print("\n== isolation")
    a, b = make("Alpha docs").json(), make("Beta docs").json()
    check("two projects with different names have different tables", a["results_table"] != b["results_table"], f"{a['results_table']} {b['results_table']}")
    for p in (a, b):
        up = client.post(BASE + "/documents", data={"project_id": p["id"]}, files={"file": (f"{p['name']}.txt", f"Invoice number: {p['name']}\n".encode(), "text/plain")})
        check(f"upload to {p['name']}", up.status_code == 201, up.text)
        schema = call("POST", "/schemas", json={"name": "s", "project_id": p["id"], "body": {"name": "s", "fields": [{"name": "invoice_number", "type": "string"}]}})
        settings = {**p["settings"], "default_schema": {"id": schema.json()["id"]}, "extract": {**p["settings"]["extract"], "engine": "rules"}}
        check(f"settings of {p['name']}", call("PUT", f"/projects/{p['id']}", json={"settings": settings}).status_code == 200)
        run = call("POST", "/process", json={"document_id": up.json()["id"], "project_id": p["id"]})
        check(f"process in {p['name']}", run.status_code == 200 and run.json()["status"] in ("succeeded", "needs_review"), run.text)
    seen = {p["id"]: {row[1] for row in call("GET", f"/projects/{p['id']}/results").json()["rows"]} for p in (a, b)}
    check("each results page shows only its own project", seen == {a["id"]: {a["id"]}, b["id"]: {b["id"]}}, str(seen))
    deleted = call("DELETE", f"/projects/{a['id']}", params={"confirm": "Alpha docs"})
    check("deleting a project works", deleted.status_code == 200, deleted.text)
    after = call("GET", f"/projects/{b['id']}/results").json()
    check("deleting one project leaves the other's results alone", after["exists"] and after["total"] == 1, str(after)[:300])


def main() -> int:
    global client
    client = TestClient(app, base_url="http://localhost")
    try:
        names()
        tables()
        isolation()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
    print(f"\n{len(failures)} check(s) failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # worker threads of the app may outlive the checks
