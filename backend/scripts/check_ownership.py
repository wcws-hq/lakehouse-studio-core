#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for per-user ownership of private data with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_ownership.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME, so no workspace data is touched. Two Editors
(alice, bob) and the workspace owner (an administrator) check that:

  vyx chats        one person's Vyx editor chats cannot be listed, read, saved, deleted or wiped by another; chats from before ownership was
                   recorded (a database without the owner column) belong to the workspace owner only
  playground       one person's Playground conversations cannot be listed, read, changed or deleted by another
  query history    statements are recorded under the real username; a person without admin.manage or audit.read sees only their own rows (list,
                   facets, single item); an administrator sees all
  prep audit       creating, duplicating, saving, running and deleting Visual Data Prep flows is audited as the signed-in person, never as "me"
"""
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-ownership-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.engines import get_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.paths import data_dir  # noqa: E402
from app.stores import ai, settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        failures.append(name)


def full_token(p: dict) -> str:
    """A token with every permission of its owner."""
    return settings_store.create_token(p["id"], creator=p, comment="ownership check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, {"Authorization": f"Bearer {full_token(p)}"}


def seed_legacy_chat() -> None:
    """A chats database as it was before ownership: no owner column, one chat in it."""
    conn = sqlite3.connect(data_dir() / "vyx_chats.sqlite")
    conn.executescript("""
        create table chats (id text primary key, title text not null default '', created_at text not null, updated_at text not null, query_id text,
                            tab_name text, settings text not null default '{}', messages text not null default '[]',
                            message_count integer not null default 0, last_snippet text not null default '', search_text text not null default '');
        insert into chats (id, title, created_at, updated_at, message_count, messages) values ('legacy', 'old chat', 'x', 'x', 1, '[{"role":"user","content":"old"}]');
    """)
    conn.commit()
    conn.close()


def main() -> int:
    seed_legacy_chat()
    client = TestClient(app)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})  # the owner is an administrator: an all-permissions token needs this switch
    owner_h = {"Authorization": f"Bearer {full_token(owner)}"}
    alice, a = person("alice@example.com", "Editor")
    bob, b = person("bob@example.com", "Editor")

    # ---- Vyx editor chats
    chat = client.post("/api/vyx/editor/chats", headers=a, json={"context": {"query_id": "q1"}}).json()
    saved = client.put(f"/api/vyx/editor/chats/{chat['id']}", headers=a, json={"messages": [{"role": "user", "content": "secret salary question"}]})
    check("chats: owner can save own chat", saved.status_code == 200)
    url = f"/api/vyx/editor/chats/{chat['id']}"
    check("chats: other user cannot read (404)", client.get(url, headers=b).status_code == 404)
    check("chats: other user cannot overwrite (404)", client.put(url, headers=b, json={"messages": [{"role": "user", "content": "x"}]}).status_code == 404)
    check("chats: other user cannot delete (404)", client.delete(url, headers=b).status_code == 404)
    check("chats: other user does not list it", client.get("/api/vyx/editor/chats", headers=b).json()["items"] == [])
    check("chats: other user does not find it by search", client.get("/api/vyx/editor/chats?q=salary", headers=b).json()["items"] == [])
    check("chats: other user has no latest chat for the query", client.get("/api/vyx/editor/chats/latest?query_id=q1", headers=b).json() is None)
    check("chats: other user's wipe-all removes nothing of theirs and none of alice's", client.delete("/api/vyx/editor/chats", headers=b).json() == {"deleted": 0})
    kept = client.get(url, headers=a)
    check("chats: owner's chat is intact after the attempts", kept.status_code == 200 and kept.json()["messages"][0]["content"] == "secret salary question")
    check("chats: owner lists own chat", [c["id"] for c in client.get("/api/vyx/editor/chats", headers=a).json()["items"]] == [chat["id"]])
    check("chats: legacy chat belongs to the workspace owner", client.get("/api/vyx/editor/chats/legacy", headers=owner_h).status_code == 200)
    check("chats: legacy chat is hidden from others", client.get("/api/vyx/editor/chats/legacy", headers=a).status_code == 404)
    check("chats: wipe-all deletes only the caller's chats", client.delete("/api/vyx/editor/chats", headers=a).json() == {"deleted": 1}
          and client.get("/api/vyx/editor/chats/legacy", headers=owner_h).status_code == 200)

    # ---- Playground conversations
    conv = ai.create_conversation(owner=alice["id"], title="alice only", models=["m"], config={"panels": [{"system_prompt": "", "params": {}, "tools": []}]})
    base = f"/api/playground/conversations/{conv['id']}"
    check("playground: other user cannot read (404)", client.get(base, headers=b).status_code == 404)
    check("playground: other user cannot delete (404)", client.delete(base, headers=b).status_code == 404)
    check("playground: other user cannot clear a panel (404)", client.delete(base + "/panels/0/messages", headers=b).status_code == 404)
    check("playground: other user cannot remove a panel (404)", client.delete(base + "/panels/0", headers=b).status_code == 404)
    check("playground: other user cannot send (404)", client.post(base + "/send", headers=b, json={"config": {"panels": [{"model": "m"}]}, "runs": [{"panel": 0, "content": "hi"}]}).status_code == 404)
    check("playground: other user does not list it", client.get("/api/playground/conversations", headers=b).json()["items"] == [])
    check("playground: owner reads and lists it", client.get(base, headers=a).status_code == 200
          and [c["id"] for c in client.get("/api/playground/conversations", headers=a).json()["items"]] == [conv["id"]])
    check("playground: owner can delete", client.delete(base, headers=a).status_code == 200)

    # ---- query history
    for headers, sql in ((a, "select 1 as from_alice"), (b, "select 2 as from_bob")):
        r = client.post("/api/sql/execute", headers=headers, json={"statement": sql})
        check(f"history: {sql} runs", r.status_code == 200)
    alice_row = next((h for h in client.get("/api/history", headers=a).json()["items"] if "from_alice" in h["statement"]), None)
    check("history: statement is recorded under the real username", alice_row is not None and alice_row["user"] == "alice@example.com")
    mine = client.get("/api/history", headers=b).json()
    check("history: user sees only own rows", mine["items"] and {h["user"] for h in mine["items"]} == {"bob@example.com"} and mine["total"] == len(mine["items"]))
    check("history: facets list only own username", mine["facets"]["users"] == ["bob@example.com"])
    check("history: user filter cannot widen the scope", client.get("/api/history?user=alice@example.com", headers=b).json()["items"] == [])
    check("history: other user's statement id is 404", alice_row is not None and client.get(f"/api/history/{alice_row['id']}", headers=b).status_code == 404)
    check("history: own statement id is readable", alice_row is not None and client.get(f"/api/history/{alice_row['id']}", headers=a).status_code == 200)
    everyone = client.get("/api/history", headers=owner_h).json()
    check("history: administrator sees every user", {"alice@example.com", "bob@example.com"} <= {h["user"] for h in everyone["items"]}
          and {"alice@example.com", "bob@example.com"} <= set(everyone["facets"]["users"]))
    check("history: administrator reads any statement", alice_row is not None and client.get(f"/api/history/{alice_row['id']}", headers=owner_h).status_code == 200)

    # ---- audit trail of Visual Data Prep
    get_engine("duckdb").execute("create schema if not exists prep_audit")
    get_engine("duckdb").execute("create or replace table prep_audit.src as select 1 as id, 'x' as name")
    graph = {"nodes": [{"id": "s", "type": "source", "config": {"schema": "prep_audit", "table": "src"}},
                       {"id": "o", "type": "output", "config": {"schema": "prep_audit", "table": "out", "materialization": "table"}}],
             "edges": [{"source": "s", "target": "o"}]}
    flow = client.post("/api/prep/flows", headers=a, json={"name": "audit flow", "graph": graph})
    check("prep: a flow is created", flow.status_code == 201)
    copy = client.post(f"/api/prep/flows/{flow.json()['id']}/duplicate", headers=owner_h)  # an Editor cannot copy someone else's flow (check_ingestion.py); an administrator can
    check("prep: a flow is duplicated", copy.status_code == 201)
    check("prep: an output is saved as a table", client.post("/api/prep/save", headers=owner_h, json={"graph": graph, "node_id": "o"}).status_code == 200)
    check("prep: run all reports every output", client.post("/api/prep/run", headers=owner_h, json={"graph": graph}).json()["status"] == "success")
    check("prep: a flow is deleted", client.delete(f"/api/prep/flows/{flow.json()['id']}", headers=owner_h).status_code == 200)
    prep_rows = list(settings_store.iter_audit(action="prep."))
    actors = {(r["action"], r["actor"]) for r in prep_rows}
    check("prep audit: create, duplicate, save and delete name the signed-in person",
          {("prep.create", "alice@example.com"), ("prep.create", owner["username"]), ("prep.save", owner["username"]),
           ("prep.delete", owner["username"])} <= actors and all(r["actor_id"] for r in prep_rows))
    check("prep audit: nothing is attributed to 'me'", "me" not in {r["actor"] for r in prep_rows})

    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)  # worker threads of the app may outlive the checks
