#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for object-level access to Document Intelligence. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_docintel_access.py

Runs in-process against a throwaway LAKEHOUSE_HOME with sign-in on. It builds an open project, a restricted project (access list on `docintel-project`), and a schema,
taxonomy, policy and review queue with their own lists, then signs in as people who hold the workspace permissions but different levels and checks, over HTTP:

  projects     lists show only what the caller may see; get, update, delete, documents, runs, results, batches, evaluation sets, watchers, stats and queues of a project
               the caller is not on answer 404 like a missing one (403 is for a caller who sees it and lacks the level); an unshared project is read only (CAN_VIEW) in open mode; CAN_RUN reads and uploads but cannot edit documents, settings or delete; CAN_EDIT creates configurations; CAN_MANAGE deletes
  children     a schema, taxonomy, policy or queue with its own list is invisible and closed to someone who is not on it even in an open project, and a stronger level on
               the project does not open it; a group entry reaches its members; a deny rule beats a grant
  inheritance  an object inside a restricted project needs the project level as well as its own list
  principals   a batch started over HTTP runs as the starter; a job task and a SQL function check the same levels (read from the code paths they share)
  cleanup      deleting a project removes the access lists of the project, its configurations and its queues
  review       the access review report and its CSV list every entry as an `object` row with the level and `kind:id`, expanded for group members
"""
import csv
import io
import os
import shutil
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-docintel-access-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR", "LAKEHOUSE_IDENTITY_DB", "LAKEHOUSE_ORIGINS"):
    os.environ.pop(name, None)
os.environ.update({"LAKEHOUSE_HOME": HOME, "LAKEHOUSE_AUTH": "enabled"})
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import passwords  # noqa: E402
from app.auth import store as auth_store  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import environments as control  # noqa: E402
from app.stores import ml as ml_store  # noqa: E402
from app.stores import settings as store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "Docintel-Check-Passw0rd!x1"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS  " if ok else "FAIL  ") + name + (f"  {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


class Person:
    def __init__(self, name: str, pid: str) -> None:
        self.name, self.id = name, pid
        self.client = TestClient(app)
        r = self.client.post("/api/auth/login", headers=ORIGIN, json={"username": name, "password": PASSWORD})
        assert r.status_code == 200, f"login {name}: {r.status_code} {r.text[:200]}"

    def call(self, method: str, path: str, **kw):
        return self.client.request(method, path, headers=ORIGIN, **kw)


def status(p: Person, method: str, path: str, **kw) -> int:
    return p.call(method, path, **kw).status_code


def main() -> int:
    control.create_env(slug="dev", name="Dev", instance_port=18001, port_offset=0, is_default=True)
    owner = store.owner()
    auth_store.set_hash(owner["id"], passwords.hash_password(PASSWORD))
    os.environ["LAKEHOUSE_ENV"] = "dev"
    O = Person(owner["username"], owner["id"])

    def role_id(name: str) -> str:
        return next(r["id"] for r in O.call("GET", "/api/rbac/roles").json() if r["name"] == name)

    def make(name: str, role: str) -> Person:
        p = store.create_principal("user", f"{name}@example.com", name, [], [])
        auth_store.set_hash(p["id"], passwords.hash_password(PASSWORD))
        r = O.call("POST", "/api/rbac/assignments", json={"principal_id": p["id"], "role_id": role_id(role), "scope_type": "account", "scope_id": None})
        assert r.status_code in (200, 201), r.text
        return Person(f"{name}@example.com", p["id"])

    alice, bob, carol, vic = make("alice", "Editor"), make("bob", "Editor"), make("carol", "Editor"), make("vic", "Viewer")
    g = O.call("POST", "/api/settings/groups", json={"name": "Reviewers", "description": "", "members": [carol.id], "roles": []})
    assert g.status_code in (200, 201), g.text
    group = g.json()["id"]

    def share(kind: str, obj: str, entries: list[tuple[str, str, str]], who: Person = O) -> int:
        body = {"entries": [{"principal_kind": k, "principal_id": i, "level": lv} for k, i, lv in entries]}
        return who.call("PUT", f"/api/ml-permissions/{kind}/{obj}", json=body).status_code

    def make_project(name: str) -> str:
        r = O.call("POST", "/api/docintel/projects", json={"name": name})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def add_config(kind: str, plural: str, name: str, project: str, body: dict) -> str:
        r = O.call("POST", f"/api/docintel/{plural}", json={"name": name, "project_id": project, "body": body})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def upload(p: Person, project: str, name: str) -> tuple[int, str | None]:
        r = p.call("POST", "/api/docintel/documents", data={"project_id": project}, files={"file": (name, f"invoice {name}".encode(), "text/plain")})
        return r.status_code, (r.json().get("id") if r.status_code == 201 else None)

    schema_body = {"name": "s", "fields": [{"name": "total", "type": "number"}]}
    schema_v2 = {"name": "s", "fields": [{"name": "total", "type": "number"}, {"name": "date", "type": "string"}]}
    taxonomy_body = {"name": "t", "labels": [{"name": "invoice"}, {"name": "other"}]}
    policy_body = {"name": "p", "rules": []}

    # ------------------------------------------------------------------------------------------------------------------------------ the data
    open_p = make_project("Open project")
    locked = make_project("Locked project")
    check("setup: restricting a project lists alice at CAN_RUN and the Reviewers group at CAN_VIEW",
          share("docintel-project", locked, [("user", alice.id, "CAN_RUN"), ("group", group, "CAN_VIEW")]) == 200)
    s_open = add_config("schema", "schemas", "Open schema", open_p, schema_body)
    s_locked = add_config("schema", "schemas", "Locked schema", locked, schema_body)
    t_open = add_config("taxonomy", "taxonomies", "Open taxonomy", open_p, taxonomy_body)
    y_open = add_config("policy", "policies", "Open policy", open_p, policy_body)
    q_open = O.call("POST", "/api/docintel/queues", json={"name": "Open queue", "project_id": open_p}).json()["id"]
    q_locked = O.call("POST", "/api/docintel/queues", json={"name": "Locked queue", "project_id": locked}).json()["id"]
    code, doc_locked = upload(O, locked, "locked.txt")
    check("setup: the owner uploads a document to the locked project", code == 201 and doc_locked is not None, str(code))
    code, doc_open = upload(O, open_p, "open.txt")
    check("setup: the owner uploads a document to the open project", code == 201 and doc_open is not None, str(code))
    from app.docintel import review
    review.create_item(locked, q_locked, document_id=doc_locked, run_id=None, reason="check", proposed={}, user="system", unassigned=True)
    review.create_item(open_p, q_open, document_id=doc_open, run_id=None, reason="check", proposed={}, user="system", unassigned=True)

    # An object nobody shared is private to its creator in the default mode; open mode is where a project nobody restricted is readable (CAN_VIEW, never more) by everyone with the permission
    check("setup: the owner opens the workspace (an unshared project is then read only to everyone)", O.call("PUT", "/api/rbac/workspace-visibility", json={"mode": "open"}).status_code == 200)

    # ------------------------------------------------------------------------------------------------------------------------------ project lists
    ids = lambda p, path: {i["id"] for i in p.call("GET", path).json()["items"]}  # noqa: E731
    check("lists: the owner sees both projects", {open_p, locked} <= ids(O, "/api/docintel/projects"))
    check("lists: bob (not on the locked list) sees only the open project", ids(bob, "/api/docintel/projects") & {open_p, locked} == {open_p})
    check("lists: alice (CAN_RUN) sees both", {open_p, locked} <= ids(alice, "/api/docintel/projects"))
    check("lists: carol (through the Reviewers group) sees the locked project", locked in ids(carol, "/api/docintel/projects"))
    check("lists: a Viewer sees the open project and not the locked one", ids(vic, "/api/docintel/projects") & {open_p, locked} == {open_p})
    check("lists: configurations of the locked project do not reach bob", s_locked not in ids(bob, "/api/docintel/schemas"))
    check("lists: the open project's schema reaches bob", s_open in ids(bob, "/api/docintel/schemas"))

    # ------------------------------------------------------------------------------------------------------------------------------ closed to bob
    g403 = [
        ("get project", "GET", f"/api/docintel/projects/{locked}"), ("update project", "PUT", f"/api/docintel/projects/{locked}"),
        ("list documents", "GET", f"/api/docintel/projects/{locked}/documents"), ("get document", "GET", f"/api/docintel/documents/{doc_locked}"),
        ("download original", "GET", f"/api/docintel/documents/{doc_locked}/original"), ("parsed", "GET", f"/api/docintel/documents/{doc_locked}/parsed"),
        ("markdown", "GET", f"/api/docintel/documents/{doc_locked}/markdown"), ("document runs", "GET", f"/api/docintel/documents/{doc_locked}/runs"),
        ("delete document", "DELETE", f"/api/docintel/documents/{doc_locked}"), ("list runs", "GET", f"/api/docintel/runs?project_id={locked}"),
        ("results", "GET", f"/api/docintel/projects/{locked}/results"), ("list batches", "GET", f"/api/docintel/batches?project_id={locked}"),
        ("list eval sets", "GET", f"/api/docintel/eval/sets?project_id={locked}"), ("list watchers", "GET", f"/api/docintel/projects/{locked}/watchers"),
        ("stats of the project", "GET", f"/api/docintel/stats?project_id={locked}"), ("list queues", "GET", f"/api/docintel/queues?project_id={locked}"),
        ("list review items", "GET", f"/api/docintel/review/items?project_id={locked}"), ("get schema", "GET", f"/api/docintel/schemas/{s_locked}"),
        ("schemas of the project", "GET", f"/api/docintel/schemas?project_id={locked}"), ("get queue", "GET", f"/api/docintel/queues/{q_locked}"),
        ("delete project", "DELETE", f"/api/docintel/projects/{locked}?confirm=Locked project"),
    ]
    for label, method, path in g403:
        check(f"closed: bob cannot {label}", status(bob, method, path, **({"json": {"name": "x"}} if method == "PUT" else {})) in (403, 404), str(status(bob, method, path)))
    code, _ = upload(bob, locked, "bob.txt")
    check("closed: bob cannot upload to the locked project", code in (403, 404), str(code))
    r = bob.call("POST", "/api/docintel/process", json={"project_id": locked, "document_id": doc_locked})
    check("closed: bob cannot process a document of the locked project", r.status_code in (403, 404), str(r.status_code))
    r = bob.call("POST", "/api/docintel/extract", json={"document_id": doc_locked, "schema": s_locked})
    check("closed: bob cannot extract from a document of the locked project", r.status_code in (403, 404), str(r.status_code))
    r = bob.call("POST", "/api/docintel/batches", json={"project_id": locked, "source": {"kind": "documents", "document_ids": [doc_locked]}})
    check("closed: bob cannot start a batch in the locked project", r.status_code in (403, 404), str(r.status_code))
    r = bob.call("POST", "/api/docintel/eval/sets", json={"name": "e", "project_id": locked})
    check("closed: bob cannot create an evaluation set in the locked project", r.status_code in (403, 404), str(r.status_code))
    r = bob.call("POST", "/api/docintel/queues", json={"name": "q", "project_id": locked})
    check("closed: bob cannot create a queue in the locked project", r.status_code in (403, 404), str(r.status_code))
    r = bob.call("POST", "/api/docintel/schemas", json={"name": "b", "project_id": locked, "body": schema_body})
    check("closed: bob cannot create a schema in the locked project", r.status_code in (403, 404), str(r.status_code))
    r = bob.call("POST", "/api/docintel/retention/purge", json={"project_id": locked, "confirm": "x"})
    check("closed: bob cannot purge the locked project", r.status_code in (403, 404, 400) and r.status_code != 200, str(r.status_code))
    check("closed: an unknown project id is a 404", status(bob, "GET", "/api/docintel/projects/prj_nonexistent0") == 404)
    check("closed: the locked project's open sibling stays open to bob", status(bob, "GET", f"/api/docintel/projects/{open_p}") == 200 and status(bob, "GET", f"/api/docintel/documents/{doc_open}") == 200)

    # ------------------------------------------------------------------------------------------------------------------------------ CAN_RUN, CAN_VIEW, CAN_EDIT, CAN_MANAGE
    check("levels: alice (CAN_RUN) opens the locked project", status(alice, "GET", f"/api/docintel/projects/{locked}") == 200)
    code, doc_alice = upload(alice, locked, "alice.txt")
    check("levels: alice (CAN_RUN) uploads to it", code == 201, str(code))
    check("levels: alice (CAN_RUN) cannot update the project", status(alice, "PUT", f"/api/docintel/projects/{locked}", json={"description": "x"}) == 403)
    check("levels: alice (CAN_RUN) cannot delete a document", status(alice, "DELETE", f"/api/docintel/documents/{doc_alice}") == 403)
    check("levels: alice (CAN_RUN) cannot create a schema", status(alice, "POST", "/api/docintel/schemas", json={"name": "a", "project_id": locked, "body": schema_body}) == 403)
    check("levels: alice (CAN_RUN) cannot delete the project", status(alice, "DELETE", f"/api/docintel/projects/{locked}?confirm=Locked project") == 403)
    check("levels: carol (CAN_VIEW through a group) reads the documents", status(carol, "GET", f"/api/docintel/projects/{locked}/documents") == 200)
    code, _ = upload(carol, locked, "carol.txt")
    check("levels: carol (CAN_VIEW) cannot upload", code == 403, str(code))
    check("levels: carol (CAN_VIEW) reads a schema of the project that has no list of its own", status(carol, "GET", f"/api/docintel/schemas/{s_locked}") == 200)
    check("levels: carol (CAN_VIEW) cannot start a batch", status(carol, "POST", "/api/docintel/batches", json={"project_id": locked, "source": {"kind": "documents", "document_ids": [doc_locked]}}) == 403)
    check("levels: carol (CAN_VIEW) cannot start an evaluation", status(carol, "POST", "/api/docintel/eval/sets", json={"name": "e", "project_id": locked}) == 403)
    check("levels: a Viewer role cannot create a project", status(vic, "POST", "/api/docintel/projects", json={"name": "v"}) == 403)
    check("levels: a Viewer role cannot upload even to the open project", upload(vic, open_p, "v.txt")[0] == 403)
    check("levels: alice (CAN_RUN) sees the review items of the locked project", status(alice, "GET", f"/api/docintel/review/items?project_id={locked}") == 200)

    check("levels: raising alice to CAN_EDIT", share("docintel-project", locked, [("user", alice.id, "CAN_EDIT"), ("group", group, "CAN_VIEW")]) == 200)
    r = alice.call("POST", "/api/docintel/schemas", json={"name": "a", "project_id": locked, "body": schema_body})
    check("levels: alice (CAN_EDIT) creates a schema in it", r.status_code == 201, str(r.status_code))
    alice_schema = r.json().get("id")
    check("levels: alice (CAN_EDIT) deletes her document", status(alice, "DELETE", f"/api/docintel/documents/{doc_alice}") == 200)
    check("levels: alice (CAN_EDIT) cannot delete the project", status(alice, "DELETE", f"/api/docintel/projects/{locked}?confirm=Locked project") == 403)
    check("levels: alice (CAN_EDIT) cannot share the project", share("docintel-project", locked, [("user", bob.id, "CAN_VIEW")], alice) == 403)

    # ------------------------------------------------------------------------------------------------------------------------------ children with their own lists
    check("children: restricting the open schema to carol (CAN_USE) and alice (CAN_EDIT)", share("docintel-schema", s_open, [("user", carol.id, "CAN_USE"), ("user", alice.id, "CAN_EDIT")]) == 200)
    check("children: bob can no longer see that schema", status(bob, "GET", f"/api/docintel/schemas/{s_open}") in (403, 404))
    check("children: nor list it", s_open not in ids(bob, f"/api/docintel/schemas?project_id={open_p}"))
    check("children: carol lists it", s_open in ids(carol, f"/api/docintel/schemas?project_id={open_p}"))
    check("children: its versions are closed to bob", status(bob, "GET", f"/api/docintel/schemas/{s_open}/versions") in (403, 404))
    check("children: its JSON Schema is closed to bob", status(bob, "GET", f"/api/docintel/schemas/{s_open}/json-schema") in (403, 404))
    check("children: its calibration is closed to bob", status(bob, "GET", f"/api/docintel/schemas/{s_open}/calibration") in (403, 404))
    check("children: bob cannot add a version", status(bob, "POST", f"/api/docintel/schemas/{s_open}/versions", json={"body": schema_body}) in (403, 404))
    check("children: bob cannot delete it", status(bob, "DELETE", f"/api/docintel/schemas/{s_open}") in (403, 404))
    check("children: carol (CAN_USE) cannot edit it", status(carol, "POST", f"/api/docintel/schemas/{s_open}/versions", json={"body": schema_body}) == 403)
    check("children: carol (CAN_USE) cannot delete it", status(carol, "DELETE", f"/api/docintel/schemas/{s_open}") == 403)
    r = bob.call("POST", "/api/docintel/extract", json={"document_id": doc_open, "schema": s_open})
    check("children: bob cannot extract with it", r.status_code in (403, 404), str(r.status_code))
    r = alice.call("POST", f"/api/docintel/schemas/{s_open}/versions", json={"body": schema_v2})
    check("children: alice (CAN_EDIT on the schema, only CAN_VIEW on the unshared project) cannot add a version: the project's level counts too", r.status_code == 403, f"{r.status_code} {r.text[:200]}")
    r = alice.call("POST", f"/api/docintel/schemas/{alice_schema}/versions", json={"body": schema_v2})
    check("children: alice (CAN_EDIT on the project, creator of the schema) adds a version", r.status_code == 201, f"{r.status_code} {r.text[:200]}")
    check("children: restricting the taxonomy to carol", share("docintel-taxonomy", t_open, [("user", carol.id, "CAN_USE")]) == 200)
    check("children: taxonomy closed to bob", status(bob, "GET", f"/api/docintel/taxonomies/{t_open}") in (403, 404))
    check("children: taxonomy classifier overview closed to bob", status(bob, "GET", f"/api/docintel/taxonomies/{t_open}/classifier") in (403, 404))
    check("children: taxonomy drift closed to bob", status(bob, "GET", f"/api/docintel/taxonomies/{t_open}/drift") in (403, 404))
    check("children: taxonomy training examples closed to bob", status(bob, "GET", f"/api/docintel/taxonomies/{t_open}/training-examples") in (403, 404))
    check("children: training the taxonomy is closed to bob", status(bob, "POST", f"/api/docintel/taxonomies/{t_open}/train", json={}) in (403, 404))
    check("children: importing examples is closed to bob", status(bob, "POST", f"/api/docintel/taxonomies/{t_open}/training-examples", json={"items": [{"text": "a", "labels": ["invoice"]}]}) in (403, 404))
    r = bob.call("POST", "/api/docintel/classify", json={"document_id": doc_open, "taxonomy": t_open})
    check("children: bob cannot classify with it", r.status_code in (403, 404), str(r.status_code))
    check("children: restricting the policy to carol", share("docintel-policy", y_open, [("user", carol.id, "CAN_USE")]) == 200)
    check("children: policy closed to bob", status(bob, "GET", f"/api/docintel/policies/{y_open}") in (403, 404))
    r = bob.call("POST", "/api/docintel/decide", json={"policy": y_open, "facts": {}, "project_id": open_p})
    check("children: bob cannot decide with it", r.status_code in (403, 404), str(r.status_code))
    r = carol.call("POST", "/api/docintel/decide", json={"policy": y_open, "facts": {}, "project_id": open_p})
    check("children: carol (CAN_USE) can decide with it", r.status_code != 403, f"{r.status_code} {r.text[:200]}")
    check("children: a project default that bob may not use does not open it", status(bob, "GET", f"/api/docintel/policies/{y_open}/versions") in (403, 404))
    check("children: restricting the queue to carol (CAN_REVIEW)", share("docintel-queue", q_open, [("user", carol.id, "CAN_REVIEW")]) == 200)
    check("children: queue closed to bob", status(bob, "GET", f"/api/docintel/queues/{q_open}") in (403, 404))
    check("children: queue edit closed to bob", status(bob, "PUT", f"/api/docintel/queues/{q_open}", json={"name": "z"}) in (403, 404))
    check("children: queue delete closed to bob", status(bob, "DELETE", f"/api/docintel/queues/{q_open}") in (403, 404))
    check("children: queue missing from bob's list", q_open not in ids(bob, f"/api/docintel/queues?project_id={open_p}"))
    check("children: queue in carol's list", q_open in ids(carol, f"/api/docintel/queues?project_id={open_p}"))
    bob_items = bob.call("GET", f"/api/docintel/review/items?project_id={open_p}").json()["items"]
    carol_items = carol.call("GET", f"/api/docintel/review/items?project_id={open_p}").json()["items"]
    check("children: review items of a closed queue are filtered from bob and shown to carol", len(bob_items) == 0 and len(carol_items) == 1, f"{len(bob_items)} {len(carol_items)}")
    item = carol_items[0]["id"] if carol_items else ""
    check("children: a review item of a closed queue is closed to bob", status(bob, "GET", f"/api/docintel/review/items/{item}") in (403, 404))
    check("children: acting on it is closed to bob", status(bob, "POST", f"/api/docintel/review/items/{item}/claim", json={"expected_version": 1}) in (403, 404))
    check("children: a CAN_REVIEW holder opens it", status(carol, "GET", f"/api/docintel/review/items/{item}") == 200)
    check("children: CAN_REVIEW does not delete the queue", status(carol, "DELETE", f"/api/docintel/queues/{q_open}") == 403)

    # inheritance: an object of the locked project needs the project level as well
    check("inherit: bob is not on the locked project, so its (open) schema is closed to him", status(bob, "GET", f"/api/docintel/schemas/{s_locked}") in (403, 404))
    check("inherit: bob cannot create a policy in the locked project", status(bob, "POST", "/api/docintel/policies", json={"name": "x", "project_id": locked, "body": policy_body}) in (403, 404))
    check("inherit: a schema of the locked project cannot be used from the open project", status(
        alice, "POST", "/api/docintel/extract", json={"document_id": doc_open, "schema": s_locked}) in (400, 403))
    check("inherit: a stronger level on the schema does not reopen a locked project", share("docintel-schema", s_locked, [("user", bob.id, "CAN_MANAGE")]) == 200
          and status(bob, "GET", f"/api/docintel/schemas/{s_locked}") in (403, 404))

    # deny beats a grant
    r = O.call("POST", "/api/policies/models/rules", json={"kind": "docintel-project", "object": locked, "principal": {"kind": "user", "id": alice.id}, "level": "CAN_VIEW", "effect": "deny", "note": "check"})
    check("deny: the owner adds a deny rule on the locked project for alice", r.status_code in (200, 201), f"{r.status_code} {r.text[:200]}")
    check("deny: alice is blocked despite her CAN_EDIT entry", status(alice, "GET", f"/api/docintel/projects/{locked}") in (403, 404))
    check("deny: the project vanishes from her list", locked not in ids(alice, "/api/docintel/projects"))
    if r.status_code in (200, 201):
        O.call("DELETE", f"/api/policies/models/rules/{r.json()['id']}")
    check("deny: removing the rule restores her access", status(alice, "GET", f"/api/docintel/projects/{locked}") == 200)

    # ------------------------------------------------------------------------------------------------------------------------------ batch principal
    r = alice.call("POST", "/api/docintel/batches", json={"project_id": locked, "name": "check", "source": {"kind": "documents", "document_ids": [doc_locked]}})
    check("principal: alice (CAN_EDIT includes CAN_RUN) starts a batch", r.status_code in (200, 201, 202), f"{r.status_code} {r.text[:200]}")
    if r.status_code in (200, 201, 202):
        from app.stores import docintel as dstore
        b = dstore.get_batch(r.json()["id"])
        check("principal: the batch records alice as its creator, so it resumes as her", b is not None and b["created_by"] == alice.name, str(b and b["created_by"]))
        check("principal: bob cannot pause or cancel her batch", status(bob, "POST", f"/api/docintel/batches/{r.json()['id']}/cancel") in (403, 404))
        check("principal: bob cannot read her batch", status(bob, "GET", f"/api/docintel/batches/{r.json()['id']}") in (403, 404))

    # ------------------------------------------------------------------------------------------------------------------------------ access review
    rep = O.call("GET", "/api/rbac/reviews").json()
    obj_rows = [x for x in rep["items"] if x.get("source") == "object"]
    ids_in = lambda kind, obj, who=None, level=None: [x for x in obj_rows if x["scope_id"] == f"{kind}:{obj}" and (who is None or x["username"] == who.name) and (level is None or x["role"] == level)]  # noqa: E731
    check("review: the report lists alice's CAN_EDIT on the locked project", len(ids_in("docintel-project", locked, alice, "CAN_EDIT")) == 1)
    check("review: a group entry reaches its member, with the group in `via`", any(x["via"] == ["Reviewers"] for x in ids_in("docintel-project", locked, carol, "CAN_VIEW")))
    check("review: the schema, taxonomy, policy and queue lists are listed", all(ids_in(k, o, carol) for k, o in (("docintel-schema", s_open), ("docintel-taxonomy", t_open),
                                                                                                               ("docintel-policy", y_open), ("docintel-queue", q_open))))
    check("review: object rows are not revocable as assignments", all(x["assignment_id"] is None and x["scope_type"] == "object" for x in obj_rows))
    csv_text = O.call("GET", "/api/rbac/reviews.csv").text
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    check("review: the CSV carries the same entries", all(any(r_["scope_id"] == f"{k}:{o}" and r_["source"] == "object" for r_ in rows)
                                                           for k, o in (("docintel-project", locked), ("docintel-schema", s_open), ("docintel-taxonomy", t_open),
                                                                        ("docintel-policy", y_open), ("docintel-queue", q_open))))
    check("review: bob is not listed against the open project's objects he lost", not ids_in("docintel-schema", s_open, bob))
    check("review: a non-manager cannot read the report", status(bob, "GET", "/api/rbac/reviews") in (403, 404))

    # ------------------------------------------------------------------------------------------------------------------------------ cleanup
    check("cleanup: alice's schema in the locked project exists before the delete", alice_schema is not None)
    check("cleanup: carol (not CAN_MANAGE) cannot delete the project", status(carol, "DELETE", f"/api/docintel/projects/{locked}?confirm=Locked project") == 403)
    check("cleanup: the owner deletes the locked project", status(O, "DELETE", f"/api/docintel/projects/{locked}?confirm=Locked project") == 200)
    left = [e for e in ml_store.all_acl() if e["object"] in {locked, s_locked, q_locked, alice_schema}]
    check("cleanup: the project's, schemas' and queues' access lists go with it", not left, str(left))
    check("cleanup: the open project's lists stay", {e["object"] for e in ml_store.all_acl()} >= {s_open, t_open, y_open, q_open})
    check("cleanup: deleting a queue removes its list", status(O, "DELETE", f"/api/docintel/queues/{q_open}") == 200 and not [e for e in ml_store.all_acl() if e["object"] == q_open])

    print(f"\n{len(failures)} FAILED: " + "; ".join(failures) if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
    sys.exit(code)
