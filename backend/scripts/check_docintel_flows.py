#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the write paths of Document Intelligence that a bug hunt found misbehaving. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_docintel_flows.py

Runs in-process against a throwaway LAKEHOUSE_HOME (no workspace data is touched), over HTTP with sign-in off. It checks that:

  feedback     recording the same corrections again (a double Enter in the viewer, a retried request) leaves the calibration data as it was, and a second submission about
               another field neither doubles the rows nor turns a value a person corrected into a prediction that was right
  queues       assignees are existing users (trimmed, no repeats, at most 100, a name already on the queue can stay), the escalation queue is another queue of the same project,
               the default queue of a project cannot be deleted and queues that escalated to a deleted queue lose that link
  eval refs    an evaluation set takes a schema where a schema belongs and a taxonomy where a taxonomy belongs, of its own project
  retention    older_than_days and the project's retention_days stop at 100 years, so a huge number is a 422 and never a 500 on every later upload
  names        a file name and a taxonomy label lose text-direction overrides, so `report<RLO>gpj.exe` cannot read as `reportexe.jpg`
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-docintel-flows-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "disabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.stores import docintel as store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

BASE = "/api/docintel"
RLO = "\u202e"
failures: list[str] = []
client: TestClient


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS  " if ok else "FAIL  ") + name + (f"  {detail[:300]}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def call(method: str, path: str, **kw):
    return client.request(method, BASE + path, **kw)


def project(name: str) -> dict:
    r = call("POST", "/projects", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


def upload(pid: str, filename: str, text: str):
    return client.post(BASE + "/documents", data={"project_id": pid}, files={"file": (filename, text.encode(), "text/plain")})


def feedback() -> None:
    print("\n== feedback")
    p = project("Feedback")
    schema = call("POST", "/schemas", json={"name": "s", "project_id": p["id"], "body": {"name": "s", "fields": [
        {"name": "invoice_number", "type": "string", "rules": [{"kind": "key_value", "labels": ["Invoice number"]}]},
        {"name": "vendor", "type": "string", "rules": [{"kind": "key_value", "labels": ["Vendor"]}]}]}}).json()
    settings = {**p["settings"], "default_schema": {"id": schema["id"]}, "extract": {**p["settings"]["extract"], "engine": "rules"}}
    assert call("PUT", f"/projects/{p['id']}", json={"settings": settings}).status_code == 200
    doc = upload(p["id"], "a.txt", "Invoice number: A1\nVendor: Acme\n").json()
    run = call("POST", "/process", json={"document_id": doc["id"], "project_id": p["id"]})
    check("the document is processed", run.status_code == 200, run.text)

    def rows(field: str) -> list[dict]:
        return store.list_field_feedback(schema["id"], field)

    first = call("POST", f"/documents/{doc['id']}/corrections", json={"corrections": {"vendor": "Globex"}})
    check("a correction is recorded", first.status_code == 200, first.text)
    before = {f: len(rows(f)) for f in ("invoice_number", "vendor")}
    for _ in range(2):
        again = call("POST", f"/documents/{doc['id']}/corrections", json={"corrections": {"vendor": "Globex"}})
        check("the same correction again is accepted", again.status_code == 200, again.text)
    after = {f: len(rows(f)) for f in ("invoice_number", "vendor")}
    check("the same correction three times leaves one verdict per field", before == after == {"invoice_number": 1, "vendor": 1}, f"{before} {after}")
    vendor = rows("vendor")[0]
    check("the corrected value is on record as a miss of what the rules found", vendor["predicted"] == "Acme" and vendor["corrected"] == "Globex" and vendor["correct"] is False, str(vendor))

    call("POST", f"/documents/{doc['id']}/corrections", json={"corrections": {"invoice_number": "A2"}})
    vendor_after = rows("vendor")
    check("a later correction of another field keeps the earlier miss (it is not turned into a hit)", len(vendor_after) == 1 and vendor_after[0]["correct"] is False
          and vendor_after[0]["predicted"] == "Acme", str(vendor_after))
    number = rows("invoice_number")
    check("and records its own", len(number) == 1 and number[0]["predicted"] == "A1" and number[0]["corrected"] == "A2" and number[0]["correct"] is False, str(number))
    counts = call("GET", f"/schemas/{schema['id']}/calibration").json()["feedback_counts"]
    check("the calibration state counts one value per field", counts == {"invoice_number": 1, "vendor": 1}, str(counts))


def queues() -> None:
    print("\n== queues")
    p, other = project("Queues"), project("Other queues")
    anna = settings_store.create_principal("user", "anna@example.com", "anna", [], [])
    check("a user exists for the assignees", bool(anna))
    ghost = call("POST", "/queues", json={"name": "Ghost", "project_id": p["id"], "assignees": ["nobody@example.com"]})
    check("an assignee that is no user is refused (404)", ghost.status_code == 404 and "nobody@example.com" in ghost.text, f"{ghost.status_code} {ghost.text}")
    made = call("POST", "/queues", json={"name": "People", "project_id": p["id"], "assignees": ["  Anna@Example.com ", "anna@example.com", " "]})
    check("assignees are trimmed, matched to the user and listed once", made.status_code == 201 and made.json()["assignees"] == ["anna@example.com"], made.text)
    qid = made.json()["id"]
    many = call("PUT", f"/queues/{qid}", json={"assignees": [f"u{i}@example.com" for i in range(101)]})
    check("more than 100 assignees are refused (400)", many.status_code == 400, f"{many.status_code} {many.text}")
    check("the queue still has its assignee", call("GET", f"/queues/{qid}").json()["assignees"] == ["anna@example.com"])
    # a person who left the directory stays on the queue (and can be removed)
    store.update_queue(qid, assignees=["anna@example.com", "left@example.com"])
    keep = call("PUT", f"/queues/{qid}", json={"assignees": ["anna@example.com", "left@example.com"], "description": "kept"})
    check("a name the queue already holds stays, even when the person is gone", keep.status_code == 200 and keep.json()["assignees"] == ["anna@example.com", "left@example.com"], keep.text)
    check("it can be removed", call("PUT", f"/queues/{qid}", json={"assignees": ["anna@example.com"]}).json()["assignees"] == ["anna@example.com"])

    missing = call("POST", "/queues", json={"name": "Esc ghost", "project_id": p["id"], "escalation_queue": "que_nope"})
    check("an escalation queue that does not exist is refused (404)", missing.status_code == 404, f"{missing.status_code} {missing.text}")
    foreign_q = call("POST", "/queues", json={"name": "Foreign", "project_id": other["id"]}).json()["id"]
    foreign = call("POST", "/queues", json={"name": "Esc foreign", "project_id": p["id"], "escalation_queue": foreign_q})
    check("an escalation queue of another project is refused (404)", foreign.status_code == 404, f"{foreign.status_code} {foreign.text}")
    selfie = call("PUT", f"/queues/{qid}", json={"escalation_queue": qid})
    check("a queue cannot escalate to itself (400)", selfie.status_code == 400, f"{selfie.status_code} {selfie.text}")
    target = call("POST", "/queues", json={"name": "Second line", "project_id": p["id"]}).json()["id"]
    linked = call("PUT", f"/queues/{qid}", json={"escalation_queue": target})
    check("a queue of the same project is fine", linked.status_code == 200 and linked.json()["escalation_queue"] == target, linked.text)
    cleared = call("PUT", f"/queues/{qid}", json={"escalation_queue": None})
    check("an explicit null clears the link", cleared.status_code == 200 and cleared.json()["escalation_queue"] is None, cleared.text)
    call("PUT", f"/queues/{qid}", json={"escalation_queue": target})

    settings = call("GET", f"/projects/{p['id']}").json()["settings"]
    assert call("PUT", f"/projects/{p['id']}", json={"settings": {**settings, "default_queue": target}}).status_code == 200
    blocked = call("DELETE", f"/queues/{target}")
    check("the default queue of a project cannot be deleted (409)", blocked.status_code == 409 and "default queue" in blocked.text, f"{blocked.status_code} {blocked.text}")
    check("it is still there", call("GET", f"/queues/{target}").status_code == 200)
    assert call("PUT", f"/projects/{p['id']}", json={"settings": {**settings, "default_queue": None}}).status_code == 200
    gone = call("DELETE", f"/queues/{target}")
    check("once it is no longer the default it can be deleted", gone.status_code == 200, gone.text)
    check("deleting it again is a 404", call("DELETE", f"/queues/{target}").status_code == 404)
    check("the queue that escalated to it lost the link", call("GET", f"/queues/{qid}").json()["escalation_queue"] is None)
    check("and the project can still be saved", call("PUT", f"/projects/{p['id']}", json={"description": "still fine"}).status_code == 200)


def eval_refs() -> None:
    print("\n== evaluation set references")
    a, b = project("Eval A"), project("Eval B")
    body = {"name": "s", "fields": [{"name": "a", "type": "string"}]}
    schema = call("POST", "/schemas", json={"name": "s", "project_id": a["id"], "body": body}).json()["id"]
    taxonomy = call("POST", "/taxonomies", json={"name": "t", "project_id": a["id"], "body": {"name": "t", "labels": [{"name": "x"}, {"name": "y"}]}}).json()["id"]
    ok = call("POST", "/eval/sets", json={"name": "own", "project_id": a["id"], "schema_ref": {"id": schema}, "taxonomy_ref": {"id": taxonomy}})
    check("a set takes the schema and the taxonomy of its project", ok.status_code == 201, ok.text)
    swapped = call("POST", "/eval/sets", json={"name": "swapped", "project_id": a["id"], "schema_ref": {"id": taxonomy}})
    check("a taxonomy where a schema belongs is refused (404)", swapped.status_code == 404, f"{swapped.status_code} {swapped.text}")
    foreign = call("POST", "/eval/sets", json={"name": "foreign", "project_id": b["id"], "schema_ref": {"id": schema}})
    check("a schema of another project is refused (400)", foreign.status_code == 400 and "another project" in foreign.text, f"{foreign.status_code} {foreign.text}")
    put = call("PUT", f"/eval/sets/{ok.json()['id']}", json={"taxonomy_ref": {"id": schema}})
    check("an update that points the taxonomy at a schema is refused (404)", put.status_code == 404, f"{put.status_code} {put.text}")
    check("the set kept its taxonomy", call("GET", f"/eval/sets/{ok.json()['id']}").json()["set"]["taxonomy_ref"]["id"] == taxonomy)


def retention() -> None:
    print("\n== retention bounds")
    p = project("Retention")
    for days in (36501, 99999999, 10**12):
        preview = call("GET", "/retention", params={"project_id": p["id"], "older_than_days": days})
        check(f"a preview for {days} days is a 422", preview.status_code == 422, f"{preview.status_code} {preview.text[:120]}")
        purge = call("POST", "/retention/purge", json={"project_id": p["id"], "older_than_days": days, "confirm": "purge 0 documents"})
        check(f"a purge for {days} days is a 422", purge.status_code == 422, f"{purge.status_code} {purge.text[:120]}")
        setting = call("PUT", f"/projects/{p['id']}", json={"settings": {**p["settings"], "retention_days": days}})
        check(f"a project cannot keep documents for {days} days (422)", setting.status_code == 422, f"{setting.status_code} {setting.text[:120]}")
    check("100 years is fine", call("GET", "/retention", params={"project_id": p["id"], "older_than_days": 36500}).status_code == 200)
    saved = call("PUT", f"/projects/{p['id']}", json={"settings": {**p["settings"], "retention_days": 36500}})
    check("a project can keep documents for 100 years", saved.status_code == 200, saved.text)
    check("and uploads still work", upload(p["id"], "keep.txt", "kept for a century\n").status_code == 201)


def names() -> None:
    print("\n== names with direction overrides")
    p = project("Names")
    r = upload(p["id"], f"report{RLO}gpj.exe.txt", "a document\n")
    check("a file name with a direction override is stored without it", r.status_code == 201 and RLO not in r.json()["filename"] and r.json()["filename"] == "report_gpj.exe.txt", r.text)
    c1 = upload(p["id"], "c1\x85char.txt", "another document\n")
    check("a C1 control character is replaced too", c1.status_code == 201 and c1.json()["filename"] == "c1_char.txt", c1.text)
    for label, name in (("a direction override", f"{RLO}ab"), ("a C1 control character", "a\x85b"), ("a NUL byte", "a\x00b")):
        bad = call("POST", "/taxonomies/validate", json={"body": {"name": "t", "labels": [{"name": name}]}})
        check(f"a taxonomy label with {label} is refused (422)", bad.status_code == 422 and bad.json()["code"] == "taxonomy_invalid", f"{bad.status_code} {bad.text[:160]}")
    fine = call("POST", "/taxonomies/validate", json={"body": {"name": "t", "labels": [{"name": "Rechnung \U0001F4C4"}, {"name": "\u05e9\u05dc\u05d5\u05dd"}]}})
    check("emoji and right-to-left letters are still fine", fine.status_code == 200, fine.text)


def main() -> int:
    global client
    client = TestClient(app, base_url="http://localhost")
    try:
        feedback()
        queues()
        eval_refs()
        retention()
        names()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
    print(f"\n{len(failures)} check(s) failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # worker threads of the app may outlive the checks
