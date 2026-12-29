#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the workspace setting `workspace_items_visibility` (private by default) with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_workspace_privacy.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME. The workspace owner (an administrator), two Editors (alice, who
creates things, and dave) and an Analyst (bob, who is the person the items must stay hidden from) check that, in `private` mode:

  default        the setting is private on a new workspace, the Shared folder carries its access list and one audit row says it defaulted
  creators       a notebook, folder, saved query and dashboard made through every route records the real person as owner
  hidden         bob cannot get, list, search, find in Home or Recents, see in lineage or Discover, run, export, version, comment on or open by link what alice made
  allowed        alice and the administrator can; Home of an administrator shows only their own; `view=all` is for administrators only
  grants         a direct grant, a grant through a group and a grant on the folder it is filed in each open exactly the item, folder or kind they name, at their level
  Shared         anything filed in Shared is usable by every member, and moving an item there opens it
  references     a job, alert or schedule that points at a private item is refused to someone who cannot use it, and its viewers see a placeholder instead of the name
  switching      `open` follows Databricks (open outside the personal folders, Users/<name> and Unassigned stay private), switching back closes it at once (no stale answer), and
                 asking for the mode already set changes and records nothing; a job follows the setting too (private: its creator's, open: Can view, read only)
  sweep          a unique marker in the name of every private item, then bob calls every GET route of the OpenAPI document with the real ids and q=marker: no answer may hold a
                 marker or an id (also against a stored knowledge graph that has no access lists); the creator's own sweep must see them, so the sweep can detect a leak
  scopes         a token without admin scopes cannot change the setting; bob cannot either

The Setup Companion step and the preset item are checked in scripts/check_onboarding.py.
"""
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-wsprivacy-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import workspace_visibility  # noqa: E402
from app.engines import get_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits as rate_limits  # noqa: E402
from app.kg import build as kg_build  # noqa: E402
from app.stores import dashboards, kg as kg_store, ml, settings as settings_store, workspace  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def token(p: dict, **kw) -> dict[str, str]:
    kw = kw or {"all_permissions": True, "allow_admin": True}
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='privacy check', lifetime_days=1, **kw)[1]}"}


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, token(p, all_permissions=True, allow_admin=False)


def ids_of(listing: dict) -> set[str]:
    return {i["id"] for i in listing["items"]}


def main() -> int:
    client = TestClient(app)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    owner_h = token(owner)
    alice, a = person("alice@example.com", "Editor")
    bob, b = person("bob@example.com", "Analyst")
    dave, d = person("dave@example.com", "Editor")
    erin, e = person("erin@example.com", "Data Engineer")  # may manage jobs, but cannot use alice's private notebook
    get_engine("duckdb").execute("create schema if not exists privacy_check")
    get_engine("duckdb").execute("create or replace table privacy_check.src as select 1 as id")
    team = settings_store.create_group("team", "", [bob["id"]], [])

    # ---- default and the Shared folder
    check("default: a new workspace is private", workspace_visibility.mode() == "private" and client.get("/api/workspace/visibility", headers=b).json() == {"mode": "private"})
    workspace_visibility.migrate()  # what a start does (these checks run the app without its lifespan)
    workspace_visibility.migrate()
    shared_acl = ml.list_acl("folder", workspace.SHARED_ID)
    check("default: Shared carries an access list for every signed-in person", shared_acl == [{"principal_kind": "all", "principal_id": "account users", "level": "CAN_MANAGE"}])
    rows = [r for r in settings_store.iter_audit(action="workspace.visibility.default")]
    check("default: migrating twice writes the default audit row once", len(rows) == 1 and "private" in (rows[0]["details"] or ""))
    check("default: the roots belong to the workspace, not to 'me'", {workspace.item(i)["owner"] for i in workspace.ROOTS} == {workspace.SYSTEM_OWNER})
    check("default: the setting page API is for administrators", client.get("/api/rbac/workspace-visibility", headers=b).status_code == 403
          and client.get("/api/rbac/workspace-visibility", headers=owner_h).json()["mode"] == "private")

    # ---- creators through every path
    nb = client.post("/api/workspace/nodes", headers=a, json={"parent_id": "home", "name": "alice notebook", "kind": "notebook"}).json()
    folder = client.post("/api/workspace/nodes", headers=a, json={"parent_id": "home", "name": "alice folder", "kind": "folder"}).json()
    inner = client.post("/api/workspace/nodes", headers=a, json={"parent_id": folder["id"], "name": "inner notebook", "kind": "notebook"}).json()
    plain = client.post("/api/workspace/nodes", headers=a, json={"parent_id": "home", "name": "alice plain folder", "kind": "folder"}).json()  # never shared: only its creator sees it in private mode
    query = client.post("/api/queries", headers=a, json={"name": "alice secret query", "statement": "select 'topsecretvalue' as x, id from privacy_check.src"}).json()
    dash = client.post("/api/dashboards", headers=a, json={"name": "alice dashboard"}).json()
    copy = client.post(f"/api/workspace/nodes/{nb['id']}/duplicate", headers=a).json()
    dash_copy = client.post(f"/api/dashboards/{dash['id']}/duplicate", headers=a).json()
    dash_import = client.post("/api/dashboards/import", headers=a, json={"content": {"format": "lakehouse-dashboard", "version": 1, "name": "imported", "draft": dashboards.empty_definition()}}).json()
    imp = client.post("/api/workspace/notebooks/import", headers=a, json={"parent_id": "home", "filename": "imp.py", "content": "# Databricks notebook source\nprint(1)\n"})
    clone = client.post(f"/api/workspace/items/query/{query['id']}/clone", headers=a, json={}).json()
    check("creators: notebook, folder, query, dashboard, copies and imports record alice",
          all(x.get("owner") == alice["username"] for x in (nb, folder, inner, query, dash, copy, dash_copy, dash_import, clone))
          and imp.status_code == 201 and imp.json()["node"]["owner"] == alice["username"])
    check("creators: a copy made by someone else belongs to the person who made it",
          client.post(f"/api/workspace/nodes/{nb['id']}/duplicate", headers=owner_h).json()["owner"] == owner["username"])
    alice_home = workspace.home_id(alice["username"])
    home_row = client.get(f"/api/workspace/items/folder/{alice_home}", headers=a).json()
    check("homes: a query saved without a folder lands in its creator's home folder, Users/<username>", query["parent_id"] == alice_home and home_row["path"] == "/Users/alice@example.com" and home_row["owner"] == alice["username"])
    check("homes: 'home' in a request is the caller's own home, and a person's home exists from their first visit",
          client.get("/api/workspace/items/folder/home", headers=a).json()["id"] == alice_home and client.get("/api/auth/me", headers=b).status_code in (200, 404) and client.get("/api/settings/whoami", headers=b).status_code == 200
          and workspace.home_id(bob["username"]) in {f["id"] for f in workspace.tree()})

    # ---- hidden from bob
    def denied(response) -> bool:
        return response.status_code in (403, 404)

    check("hidden: bob cannot open the notebook", denied(client.get(f"/api/workspace/nodes/{nb['id']}", headers=b)))
    check("hidden: bob cannot open the item route", denied(client.get(f"/api/workspace/items/notebook/{nb['id']}", headers=b)))
    check("hidden: bob cannot read the versions, save content or create a version",
          denied(client.get(f"/api/workspace/nodes/{nb['id']}/versions", headers=b)) and denied(client.put(f"/api/workspace/nodes/{nb['id']}/content", headers=b, json={"content": {"cells": []}}))
          and denied(client.post(f"/api/workspace/nodes/{nb['id']}/versions", headers=b, json={})))
    check("hidden: bob cannot export, run or read the kernel of the notebook",
          denied(client.get(f"/api/workspace/notebooks/{nb['id']}/export", headers=b)) and denied(client.post(f"/api/workspace/notebooks/{nb['id']}/run", headers=b, json={"code": "1"}))
          and denied(client.get(f"/api/workspace/notebooks/{nb['id']}/kernel", headers=b)))
    check("hidden: bob cannot rename, move, duplicate, trash or clone it",
          denied(client.patch(f"/api/workspace/nodes/{nb['id']}", headers=b, json={"name": "mine"})) and denied(client.post(f"/api/workspace/nodes/{nb['id']}/duplicate", headers=b))
          and denied(client.post(f"/api/workspace/items/notebook/{nb['id']}/trash", headers=b)) and denied(client.post(f"/api/workspace/items/notebook/{nb['id']}/clone", headers=b, json={})))
    check("hidden: bob cannot open the saved query, its versions or its summary", denied(client.get(f"/api/queries/{query['id']}", headers=b))
          and denied(client.get(f"/api/workspace/nodes/{query['id']}/versions", headers=b)) and denied(client.post(f"/api/queries/{query['id']}/summarize", headers=b)))
    check("hidden: bob cannot change or delete the saved query", denied(client.patch(f"/api/queries/{query['id']}", headers=b, json={"name": "x"}))
          and denied(client.delete(f"/api/queries/{query['id']}", headers=b)))
    check("hidden: bob cannot read the query's visualizations", denied(client.get(f"/api/queries/{query['id']}/visualizations", headers=b)))
    check("hidden: bob cannot open, export, publish or run the dashboard", denied(client.get(f"/api/dashboards/{dash['id']}", headers=b))
          and denied(client.get(f"/api/dashboards/{dash['id']}/export", headers=b)) and denied(client.post(f"/api/dashboards/{dash['id']}/publish", headers=b, json={}))
          and denied(client.post(f"/api/dashboards/{dash['id']}/duplicate", headers=b)))
    check("hidden: bob cannot read the access list of an item or share it",
          denied(client.get(f"/api/ml-permissions/notebook/{nb['id']}", headers=b))
          and denied(client.put(f"/api/ml-permissions/notebook/{nb['id']}", headers=b, json={"entries": [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_MANAGE"}]})))
    check("hidden: an unknown id answers like a hidden one for bob", client.get("/api/workspace/nodes/does-not-exist", headers=b).status_code == client.get(f"/api/workspace/nodes/{nb['id']}", headers=b).status_code)

    home_b = client.get("/api/workspace/nodes?view=folder&parent=home", headers=b).json()
    check("hidden: Home lists none of alice's items for bob", not ({nb["id"], folder["id"], query["id"], dash["id"]} & ids_of(home_b)))
    check("hidden: the recursive listing does not reach inside alice's folder", inner["id"] not in ids_of(client.get("/api/workspace/nodes?view=folder&parent=home&recursive=true", headers=b).json()))
    check("hidden: the folder's contents cannot be listed", denied(client.get(f"/api/workspace/nodes?view=folder&parent={folder['id']}", headers=b)))
    check("hidden: the tree does not show alice's folders", not ({folder["id"], plain["id"]} & {f["id"] for f in client.get("/api/workspace/tree", headers=b).json()["folders"]}))
    check("hidden: workspace search finds nothing of alice's",
          not (ids_of(client.get("/api/workspace/nodes?view=folder&parent=root&recursive=true&q=alice", headers=b).json())))
    check("hidden: the owners facet does not name alice", alice["username"] not in client.get("/api/workspace/nodes?view=folder&parent=home", headers=b).json()["owners"])
    queries_b = client.get("/api/queries", headers=b).json()
    check("hidden: the query list, its owners and tags show nothing of alice's", query["id"] not in {q["id"] for q in queries_b["items"]} and alice["username"] not in queries_b["owners"])
    check("hidden: the dashboard list does not show alice's", dash["id"] not in {x["id"] for x in client.get("/api/dashboards", headers=b).json()["dashboards"]})
    for tab in ("suggested", "favorites", "popular"):
        resources = client.get(f"/api/home?tab={tab}", headers=b).json()["resources"]
        check(f"hidden: Home feed ({tab}) shows nothing of alice's", not ({nb["id"], query["id"], dash["id"]} & {r["id"] for r in resources}))
    check("hidden: Home counts do not include alice's items", client.get("/api/home", headers=b).json()["stats"]["dashboards"] == 0)
    check("hidden: Recents shows nothing of alice's", not ({nb["id"], query["id"], dash["id"]} & {i["id"] for i in client.get("/api/home/recents", headers=b).json()["items"]}))
    found = client.get("/api/discover/search?q=alice", headers=b).json()
    check("hidden: Discover finds none of alice's items by name", not any(a_["name"].startswith("alice") for a_ in found.get("items", found.get("results", []))))
    check("hidden: Discover does not match the text of a hidden query", not client.get("/api/discover/search?q=topsecretvalue", headers=b).json().get("items", []))
    check("hidden: lineage search finds none of alice's items", not [i for i in client.get("/api/lineage/search?q=alice", headers=b).json()["items"] if i.get("name", "").startswith("alice")])
    check("hidden: the knowledge graph does not list alice's items", "alice notebook" not in json.dumps(client.get("/api/graph/search?q=alice", headers=b).json()))
    check("hidden: query history carries no hidden saved query", "topsecretvalue" not in json.dumps(client.get("/api/history", headers=b).json()))
    check("hidden: an alert on a hidden query cannot be made by bob", denied(client.post("/api/alerts", headers=b, json={"name": "peek", "query_id": query["id"], "operator": ">", "threshold": "0"})))

    # ---- allowed
    check("allowed: alice opens her notebook, query and dashboard", all(r.status_code == 200 for r in (
        client.get(f"/api/workspace/nodes/{nb['id']}", headers=a), client.get(f"/api/queries/{query['id']}", headers=a), client.get(f"/api/dashboards/{dash['id']}", headers=a))))
    check("allowed: alice lists them", {nb["id"], folder["id"]} <= ids_of(client.get("/api/workspace/nodes?view=folder&parent=home", headers=a).json()) and query["id"] in {q["id"] for q in client.get("/api/queries", headers=a).json()["items"]}
          and dash["id"] in {x["id"] for x in client.get("/api/dashboards", headers=a).json()["dashboards"]})
    check("allowed: the administrator opens every one of them", all(r.status_code == 200 for r in (
        client.get(f"/api/workspace/nodes/{nb['id']}", headers=owner_h), client.get(f"/api/queries/{query['id']}", headers=owner_h), client.get(f"/api/dashboards/{dash['id']}", headers=owner_h))))
    home_owner = client.get("/api/workspace/nodes?view=folder&parent=home", headers=owner_h).json()
    check("allowed: an administrator's Home shows their own items, not everyone's", nb["id"] not in ids_of(home_owner))
    everything = client.get("/api/workspace/nodes?view=all", headers=owner_h)
    check("allowed: the administrator's 'all workspace items' view lists everything", everything.status_code == 200 and {nb["id"], inner["id"], query["id"]} <= ids_of(everything.json()))
    check("allowed: 'all workspace items' is for administrators only", client.get("/api/workspace/nodes?view=all", headers=a).status_code == 403)
    marked = {i["id"]: i for i in client.get("/api/workspace/nodes?view=folder&parent=home", headers=a).json()["items"]}
    check("allowed: the owner's listing marks the item as private", marked[nb["id"]].get("private") is True)
    check("allowed: the owner may share it: the access list shows it as restricted", client.get(f"/api/ml-permissions/notebook/{nb['id']}", headers=a).json()["restricted"] is False)
    check("allowed: the lineage of alice shows her items to her", any(i.get("name", "").startswith("alice") for i in client.get("/api/lineage/search?q=alice", headers=a).json()["items"]))

    # ---- grants
    def share(h, kind: str, obj: str, entries: list[dict]):
        return client.put(f"/api/ml-permissions/{kind}/{obj}", headers=h, json={"entries": entries})

    to_bob = {"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_VIEW"}
    check("grants: the creator shares her notebook with bob (CAN_VIEW)", share(a, "notebook", nb["id"], [to_bob]).status_code == 200)
    check("grants: bob opens it now", client.get(f"/api/workspace/nodes/{nb['id']}", headers=b).status_code == 200)
    check("grants: only at the level given (no edit, no manage)", denied(client.put(f"/api/workspace/nodes/{nb['id']}/content", headers=b, json={"content": {"cells": []}}))
          and denied(share(b, "notebook", nb["id"], [to_bob])))
    check("grants: the other notebook of the same person stays hidden", denied(client.get(f"/api/workspace/nodes/{copy['id']}", headers=b)))
    check("grants: dave, who was not named, still sees nothing", denied(client.get(f"/api/workspace/nodes/{nb['id']}", headers=d)))
    check("grants: sharing again with the same list is idempotent", share(a, "notebook", nb["id"], [to_bob]).json()["entries"] == share(a, "notebook", nb["id"], [to_bob]).json()["entries"])
    check("grants: bob sees the shared notebook in Recents after opening it", nb["id"] in {i["id"] for i in client.get("/api/home/recents", headers=b).json()["items"]})
    to_team = {"principal_kind": "group", "principal_id": team["id"], "level": "CAN_EDIT"}
    check("grants: a grant to a group the person is in opens the query at the group's level",
          share(a, "query", query["id"], [to_team]).status_code == 200 and client.get(f"/api/queries/{query['id']}", headers=b).status_code == 200
          and client.patch(f"/api/queries/{query['id']}", headers=b, json={"name": "renamed by team"}).status_code == 200 and denied(client.delete(f"/api/queries/{query['id']}", headers=d)))
    check("grants: the query shared with bob's group shows in his lineage search", any(i.get("name", "").startswith("alice secret") for i in client.get("/api/lineage/search?q=secret", headers=b).json()["items"])
          and not any(i.get("name", "").startswith("alice secret") for i in client.get("/api/lineage/search?q=secret", headers=d).json()["items"]))
    check("grants: a grant on the folder reaches what is filed in it, and only that folder",
          share(a, "folder", folder["id"], [{"principal_kind": "user", "principal_id": dave["id"], "level": "CAN_VIEW"}]).status_code == 200
          and client.get(f"/api/workspace/nodes/{inner['id']}", headers=d).status_code == 200
          and inner["id"] in ids_of(client.get(f"/api/workspace/nodes?view=folder&parent={folder['id']}", headers=d).json())
          and denied(client.get(f"/api/workspace/nodes/{nb['id']}", headers=d)) and denied(client.get(f"/api/workspace/nodes/{copy['id']}", headers=d)))
    check("grants: the person granted inside a folder sees the folder name only through the breadcrumb",
          [c["name"] for c in client.get(f"/api/workspace/nodes/{inner['id']}", headers=d).json()["breadcrumb"]][-2:] == ["alice folder", "inner notebook"])
    check("grants: a dashboard grant opens that dashboard only", share(a, "dashboard", dash["id"], [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_VIEW"}]).status_code == 200
          and client.get(f"/api/dashboards/{dash['id']}", headers=b).status_code == 200 and denied(client.get(f"/api/dashboards/{dash_copy['id']}", headers=b))
          and dash["id"] in {x["id"] for x in client.get("/api/dashboards", headers=b).json()["dashboards"]})
    to_all = {"principal_kind": "all", "principal_id": "account users", "level": "CAN_VIEW"}
    check("grants: a grant to everyone shares with every signed-in person", share(a, "notebook", copy["id"], [to_all]).status_code == 200
          and client.get(f"/api/workspace/nodes/{copy['id']}", headers=d).status_code == 200 and client.get(f"/api/workspace/nodes/{copy['id']}", headers=b).status_code == 200)
    check("grants: 'everyone' needs the right name and only exists for workspace items",
          share(a, "notebook", copy["id"], [{**to_all, "principal_id": "nobody"}]).status_code == 422 and client.put("/api/ml-permissions/serving-endpoint/x", headers=owner_h, json={"entries": [to_all]}).status_code == 422)
    share(a, "notebook", copy["id"], [])
    check("grants: removing the grant closes the item again at once", share(a, "notebook", nb["id"], []).status_code == 200 and denied(client.get(f"/api/workspace/nodes/{nb['id']}", headers=b)))

    # ---- Shared
    shared_nb = client.post("/api/workspace/nodes", headers=a, json={"parent_id": workspace.SHARED_ID, "name": "team notebook", "kind": "notebook"}).json()
    check("Shared: a member files a notebook there and every member opens it", client.get(f"/api/workspace/nodes/{shared_nb['id']}", headers=b).status_code == 200
          and shared_nb["id"] in ids_of(client.get(f"/api/workspace/nodes?view=folder&parent={workspace.SHARED_ID}", headers=d).json()))
    check("Shared: every member has full permission on what is filed there (edit, share)",
          client.put(f"/api/workspace/nodes/{shared_nb['id']}/content", headers=b, json={"content": {"language": "python", "cells": []}}).status_code == 200
          and share(b, "notebook", shared_nb["id"], []).status_code == 200)
    moved = client.patch(f"/api/workspace/items/dashboard/{dash_copy['id']}", headers=a, json={"parent_id": workspace.SHARED_ID})
    check("Shared: moving an item there opens it to every member", moved.status_code == 200 and client.get(f"/api/dashboards/{dash_copy['id']}", headers=d).status_code == 200)
    moved_q = client.patch(f"/api/workspace/items/query/{clone['id']}", headers=a, json={"parent_id": workspace.SHARED_ID})
    check("Shared: a saved query moved there is listed to others", moved_q.status_code == 200 and clone["id"] in {q["id"] for q in client.get("/api/queries", headers=d).json()["items"]})
    check("Shared: the Shared folder cannot be renamed or moved, and its list is not editable by members",
          client.patch(f"/api/workspace/nodes/{workspace.SHARED_ID}", headers=b, json={"name": "x"}).status_code in (400, 403) and denied(share(b, "folder", workspace.SHARED_ID, [])))
    check("Shared: members cannot empty the Shared list, an administrator can", denied(share(b, "folder", workspace.SHARED_ID, [])) and ml.list_acl("folder", workspace.SHARED_ID) == shared_acl)
    check("homes: the Users folder holds home folders only, and homes cannot be renamed, moved or deleted",
          client.post("/api/workspace/nodes", headers=b, json={"parent_id": workspace.USERS_ID, "name": "x", "kind": "notebook"}).status_code == 400
          and client.patch(f"/api/workspace/nodes/{alice_home}", headers=a, json={"name": "x"}).status_code == 400 and client.post(f"/api/workspace/items/folder/{alice_home}/trash", headers=a).status_code == 400)
    users_b = ids_of(client.get(f"/api/workspace/nodes?view=folder&parent={workspace.USERS_ID}", headers=b).json())
    users_o = ids_of(client.get(f"/api/workspace/nodes?view=folder&parent={workspace.USERS_ID}", headers=owner_h).json())
    check("homes: bob sees only his own home under Users, the administrator sees every home", users_b == {workspace.home_id(bob["username"])} and {alice_home, workspace.home_id(bob["username"])} <= users_o)
    check("homes: nobody else can open or list a person's home in private mode", denied(client.get(f"/api/workspace/nodes?view=folder&parent={alice_home}", headers=b)) and denied(client.get(f"/api/workspace/items/folder/{alice_home}", headers=b)))
    check("homes: items made without a folder are filed in the owner's home for dashboards too", dash["id"] in {i["id"] for i in client.get(f"/api/workspace/nodes?view=folder&parent=home", headers=a).json()["items"]})
    check("homes: a home folder can be shared as a whole (inheritance) and the grant reaches what is filed there",
          share(a, "folder", alice_home, [{"principal_kind": "user", "principal_id": dave["id"], "level": "CAN_VIEW"}]).status_code == 200
          and client.get(f"/api/workspace/nodes/{copy['id']}", headers=d).status_code == 200 and share(a, "folder", alice_home, []).status_code == 200 and denied(client.get(f"/api/workspace/nodes/{copy['id']}", headers=d)))

    # ---- references (jobs, alerts, schedules)
    job_body = {"name": "uses alice notebook", "tasks": [{"task_key": "t", "type": "notebook", "config": {"notebook_id": inner["id"]}}]}
    check("references: a person who cannot use the notebook cannot point a job at it", denied(client.post("/api/jobs", headers=e, json=job_body)))
    made = client.post("/api/jobs", headers=owner_h, json={**job_body, "name": "owner job"})
    check("references: an administrator can", made.status_code in (200, 201))
    alert_ok = client.post("/api/alerts", headers=a, json={"name": "alice alert", "query_id": query["id"], "operator": ">", "threshold": "0"})
    check("references: the creator can point an alert at her query", alert_ok.status_code == 201)
    share(a, "query", query["id"], [])  # back to private
    seen = client.get("/api/alerts", headers=b).json()
    mine = next((x for x in seen if x.get("id") == alert_ok.json().get("id")), None)
    check("references: a viewer who cannot see the query gets a placeholder instead of its name and SQL",
          mine is None or (mine.get("query_name") == "Private item" and not mine.get("query_statement")))


    # ---- the marker sweep: every GET route of the OpenAPI document, as bob, must not return a private item's marker or id
    dash_def = {**dashboards.empty_definition(), "datasets": [{"id": "ds1", "name": "ZZPRIVATEDS", "sql": "select 'ZZPRIVATEDS' as v from privacy_check.src"}]}
    sw_nb = client.post("/api/workspace/nodes", headers=a, json={"parent_id": "home", "name": "ZZPRIVATENB notebook", "kind": "notebook"}).json()
    client.put(f"/api/workspace/nodes/{sw_nb['id']}/content", headers=a, json={"content": {"language": "sql", "cells": [{"id": "c1", "language": "sql", "source": "select 'ZZPRIVATENB' from privacy_check.src", "output": None}]}})
    sw_q = client.post("/api/queries", headers=a, json={"name": "ZZPRIVATEQ query", "statement": "select 'ZZPRIVATEQ' as x, id from privacy_check.src"}).json()
    sw_d = client.post("/api/dashboards", headers=a, json={"name": "ZZPRIVATED dashboard", "draft": dash_def}).json()
    sw_f = client.post("/api/workspace/nodes", headers=a, json={"parent_id": "home", "name": "ZZPRIVATEF folder", "kind": "folder"}).json()
    items = {"NB": sw_nb["id"], "Q": sw_q["id"], "D": sw_d["id"], "F": sw_f["id"]}
    kg_build.run("manual", "privacy check")
    rate_limits.save({"read": rate_limits.MAX_PER_MINUTE})  # a sweep asks hundreds of routes in a few seconds: a 429 would read as "nothing leaked"
    streams = re.compile(r"/stream$|/events$|/live$|^/api/apps/|/logs/follow$")
    by_name = {"node_id": sw_nb["id"], "item_id": sw_nb["id"], "notebook_id": sw_nb["id"], "query_id": sw_q["id"], "dash_id": sw_d["id"], "dashboard_id": sw_d["id"], "folder_id": sw_f["id"],
               "id": f"notebook:{sw_nb['id']}", "node": f"notebook:{sw_nb['id']}", "asset_id": f"query:{sw_q['id']}", "kind": "notebook", "obj": sw_nb["id"], "object": sw_nb["id"], "item_kind": "notebook"}

    def sweep(allowed: set[str], headers: dict[str, str]) -> tuple[list[str], int, bool]:
        """(routes whose answer held the marker or id of an item not in `allowed`, routes asked, whether any answer held a marker)."""
        spec = app.openapi()
        leaks: list[str] = []
        asked, seen = 0, False
        for path, ops in sorted(spec["paths"].items()):
            op = ops.get("get")
            if op is None or streams.search(path) or path.startswith("/api/auth/"):
                continue
            url = re.sub(r"\{([^}:]+)(?::path)?\}", lambda m: by_name.get(m.group(1), "x"), path)
            query = {}
            for prm in op.get("parameters", []):
                if prm["in"] == "query" and prm["name"] in ("q", "query", "search", "text", "name"):
                    query[prm["name"]] = "ZZPRIVATE"
                elif prm["in"] == "query" and prm["name"] in by_name:
                    query[prm["name"]] = by_name[prm["name"]]
            r = client.get(url, headers=headers, params=query)
            asked += 1
            if r.status_code == 429:
                leaks.append(f"{path} rate limited")
            body = r.text.lower()
            seen = seen or "zzprivate" in body
            for tag, ident in items.items():
                if tag not in allowed and (f"zzprivate{tag.lower()}" in body or (r.status_code < 300 and ident in body)):  # a refusal that repeats the id the caller sent is not a leak
                    leaks.append(f"{path} ({r.status_code}) {tag}")
        return leaks, asked, seen

    leaks, asked, seen = sweep(set(), b)
    check(f"sweep: no GET route ({asked} asked) returns a private notebook, query, dashboard or folder to bob", not leaks and asked > 300, str(leaks[:8]))
    stored = kg_store.all_nodes()  # a graph stored before notebooks and queries carried an access list must not show them either
    with kg_store._write_lock, kg_store._connect() as kc:
        for n in stored:
            if n["kind"] in ("notebook", "query", "dashboard", "dataset"):
                n["props"].pop("acl", None)
                kc.execute("update nodes set props = ? where id = ?", (json.dumps(n["props"], sort_keys=True, default=str), n["id"]))
        kg_store._bump(kc)
    leaks, _, _ = sweep(set(), b)
    check("sweep: the same holds for a stored graph that has no access lists on its notebooks and queries", not leaks, str(leaks[:8]))
    share(a, "notebook", sw_nb["id"], [to_bob])
    leaks, _, _ = sweep({"NB"}, b)
    check("sweep: after sharing the notebook only that one may appear", not leaks, str(leaks[:8]))
    share(a, "notebook", sw_nb["id"], [])
    leaks, _, _ = sweep(set(), b)
    check("sweep: after the grant is removed nothing of it remains in any answer", not leaks, str(leaks[:8]))
    leaks, _, seen_owner = sweep({"NB", "Q", "D", "F"}, a)
    check("sweep: the creator's own sweep does see the markers (the sweep can detect a leak)", seen_owner)
    assert client.put("/api/rbac/workspace-visibility", headers=owner_h, json={"mode": "open"}).status_code == 200
    _, _, seen_open = sweep({"NB", "Q", "D", "F"}, b)
    check("sweep: in open mode the markers are allowed and visible to bob", seen_open)
    assert client.put("/api/rbac/workspace-visibility", headers=owner_h, json={"mode": "private"}).status_code == 200
    leaks, _, _ = sweep(set(), b)
    check("sweep: back in private mode the sweep is clean again", not leaks, str(leaks[:8]))
    run = client.post(f"/api/workspace/notebooks/{nb['id']}/run", headers=a, json={"op": "python", "code": "1 + 1"})
    rate_limits.save({"read": rate_limits.DEFAULTS["read"]})
    check("run: the owner of a notebook can run a Python cell (no 500)", run.status_code == 200)

    # ---- flipping the setting
    check("switching: asking for private again changes and records nothing", client.put("/api/rbac/workspace-visibility", headers=owner_h, json={"mode": "private"}).json()["applied"] is False)
    # Outside the personal folders an item with no access list is what Databricks calls open: Shared without its list stands for any such folder (nothing else can hold items)
    check("switching: an administrator may empty the Shared list", share(owner_h, "folder", workspace.SHARED_ID, []).status_code == 200)
    git_nb = client.post("/api/workspace/nodes", headers=a, json={"parent_id": workspace.SHARED_ID, "name": "alice outside notebook", "kind": "notebook"}).json()
    git_folder = client.post("/api/workspace/nodes", headers=a, json={"parent_id": workspace.SHARED_ID, "name": "alice outside folder", "kind": "folder"}).json()
    git_query = client.post("/api/queries", headers=a, json={"name": "alice outside query", "statement": "select 1", "parent_id": workspace.SHARED_ID}).json()
    git_dash = client.post("/api/dashboards", headers=a, json={"name": "alice outside dashboard"}).json()
    client.patch(f"/api/workspace/items/dashboard/{git_dash['id']}", headers=a, json={"parent_id": workspace.SHARED_ID})
    check("switching: in private mode what alice filed outside a personal folder, with no list, is hers alone",
          all(denied(r) for r in (client.get(f"/api/workspace/nodes/{git_nb['id']}", headers=b), client.get(f"/api/dashboards/{git_dash['id']}", headers=b), client.get(f"/api/queries/{git_query['id']}", headers=b))))
    alice_job = client.post("/api/jobs", headers=a, json={"name": "alice private job", "tasks": [{"task_key": "t", "type": "sql", "config": {"statement": "select 1"}}]}).json()["id"]
    job_run = client.post(f"/api/jobs/{alice_job}/run", headers=a, json={}).json()["id"]
    check("switching: in private mode a job nobody shared is its creator's: bob cannot get, list, run it or read its runs",
          all(denied(r) for r in (client.get(f"/api/jobs/{alice_job}", headers=b), client.post(f"/api/jobs/{alice_job}/run", headers=b, json={}), client.get(f"/api/jobs/runs/{job_run}", headers=b),
                                  client.get(f"/api/jobs/runs/{job_run}/tasks/t/log", headers=b))) and alice_job not in {j["id"] for j in client.get("/api/jobs", headers=b).json()}
          and job_run not in {r["id"] for r in client.get("/api/jobs/runs", headers=b).json()})
    before = len(list(settings_store.iter_audit(action="workspace.visibility")))
    flipped = client.put("/api/rbac/workspace-visibility", headers=owner_h, json={"mode": "open"})
    check("switching: open is applied and audited once", flipped.status_code == 200 and flipped.json()["applied"] is True and len(list(settings_store.iter_audit(action="workspace.visibility"))) == before + 1)
    check("switching: calling it twice records nothing more", client.put("/api/rbac/workspace-visibility", headers=owner_h, json={"mode": "open"}).json()["applied"] is False
          and len(list(settings_store.iter_audit(action="workspace.visibility"))) == before + 1)
    check("switching: open follows Databricks: what is filed outside a personal folder is open to bob at once",
          client.get(f"/api/workspace/nodes/{git_nb['id']}", headers=b).status_code == 200 and client.get(f"/api/dashboards/{git_dash['id']}", headers=b).status_code == 200
          and client.get(f"/api/queries/{git_query['id']}", headers=b).status_code == 200 and git_folder["id"] in {f["id"] for f in client.get("/api/workspace/tree", headers=b).json()["folders"]})
    listed_job = next((j for j in client.get("/api/jobs", headers=b).json() if j["id"] == alice_job), {})
    check("switching: open shows the job to bob read only (Can view): listed, run page, nothing to run, no log",
          listed_job.get("can_run") is False and client.get(f"/api/jobs/runs/{job_run}", headers=b).status_code == 200 and client.post(f"/api/jobs/{alice_job}/run", headers=b, json={}).status_code == 403
          and client.get(f"/api/jobs/runs/{job_run}/tasks/t/log", headers=b).status_code == 403)
    check("switching: open keeps Users/<name> private: what alice filed in her home stays hers",
          denied(client.get(f"/api/workspace/nodes/{copy['id']}", headers=b)) and denied(client.get(f"/api/dashboards/{dash_import['id']}", headers=b)) and denied(client.get(f"/api/queries/{query['id']}", headers=b)))
    check("switching: open keeps a personal folder private: it is not listed, not in the tree and cannot be opened",
          plain["id"] not in {f["id"] for f in client.get("/api/workspace/tree", headers=b).json()["folders"]} and denied(client.get(f"/api/workspace/nodes?view=folder&parent={alice_home}", headers=b)),
          str(sorted(f["id"] for f in client.get("/api/workspace/tree", headers=b).json()["folders"])))
    check("switching: open lists a home only to its person and administrators",
          alice_home not in ids_of(client.get(f"/api/workspace/nodes?view=folder&parent={workspace.USERS_ID}", headers=b).json())
          and alice_home in ids_of(client.get(f"/api/workspace/nodes?view=folder&parent={workspace.USERS_ID}", headers=owner_h).json()))
    check("switching: in open mode the Shared list is gone again and an item restricted inside Shared stays restricted",
          ml.list_acl("folder", workspace.SHARED_ID) == [] and share(a, "notebook", shared_nb["id"], [to_bob]).status_code == 200 and denied(client.get(f"/api/workspace/nodes/{shared_nb['id']}", headers=d)))
    share(a, "notebook", shared_nb["id"], [])
    closed = client.put("/api/rbac/workspace-visibility", headers=owner_h, json={"mode": "private"})
    check("switching: private again is applied and the Shared list is back", closed.json()["applied"] is True and ml.list_acl("folder", workspace.SHARED_ID) == shared_acl)
    check("switching: back to private closes everything at once (no stale answer)",
          denied(client.get(f"/api/workspace/nodes/{nb['id']}", headers=b)) and denied(client.get(f"/api/dashboards/{dash_import['id']}", headers=b)) and denied(client.get(f"/api/queries/{query['id']}", headers=b))
          and denied(client.get(f"/api/workspace/nodes?view=folder&parent={alice_home}", headers=b)) and plain["id"] not in {f["id"] for f in client.get("/api/workspace/tree", headers=b).json()["folders"]})
    check("switching: back to private hides the job and its runs from bob at once", denied(client.get(f"/api/jobs/{alice_job}", headers=b)) and denied(client.get(f"/api/jobs/runs/{job_run}", headers=b))
          and alice_job not in {j["id"] for j in client.get("/api/jobs", headers=b).json()})
    check("switching: a dry run changes nothing", client.put("/api/rbac/workspace-visibility", headers=owner_h, json={"mode": "open", "dry_run": True}).json()["applied"] is False and workspace_visibility.mode() == "private")
    check("switching: the preview counts what would change", client.post("/api/rbac/workspace-visibility/preview", headers=owner_h, json={"mode": "open"}).json()["notebooks"] >= 3)
    check("switching: a value that is not a mode is refused", client.put("/api/rbac/workspace-visibility", headers=owner_h, json={"mode": "everyone"}).status_code == 422)

    # ---- an item nobody's creation was recorded for stays for administrators
    orphan = workspace.create(alice_home, "orphan", "notebook", owner="me")
    check("orphans: an item with a placeholder creator is for administrators only", denied(client.get(f"/api/workspace/nodes/{orphan['id']}", headers=a)) and client.get(f"/api/workspace/nodes/{orphan['id']}", headers=owner_h).status_code == 200)
    old = dashboards.create("old dashboard", None, owner="me")
    dashboards.fix_owners()
    check("orphans: a dashboard with no recoverable creator takes the workspace placeholder, twice over", dashboards.owner_of(old["id"]) == workspace.SYSTEM_OWNER
          and (dashboards.fix_owners() or dashboards.owner_of(old["id"]) == workspace.SYSTEM_OWNER))

    # ---- the move from the single Home folder of earlier versions
    legacy = sqlite3.connect(":memory:")
    legacy.row_factory = sqlite3.Row
    legacy.executescript(workspace._SCHEMA)
    for i, (nid, parent, name, kind, who) in enumerate([("home", None, "Home", "folder", "me"), ("drafts1", "home", "Drafts", "folder", "workspace"), ("l1", "home", "alice nb", "notebook", alice["username"]),
                                                        ("l2", "drafts1", "bob draft", "query", bob["username"]), ("l3", "home", "lost", "notebook", "me"), ("l4", "home", "ghost", "notebook", "gone@example.com"),
                                                        ("l5", "home", "alice folder", "folder", alice["username"]), ("l6", "l5", "inside", "notebook", bob["username"])]):
        legacy.execute("insert into nodes (id, parent_id, name, kind, owner, created_at, updated_at) values (?,?,?,?,?,?,?)", (nid, parent, name, kind, who, i, i))
    legacy.execute("insert into placements (kind, ref_id, parent_id) values ('dashboard', 'd-old', 'home')")
    workspace._migrate_homes(legacy)
    where = {r["id"]: r["parent_id"] for r in legacy.execute("select id, parent_id from nodes")}
    check("migration: what was filed in the old Home moves to the home of its recorded creator, Drafts is dissolved item by item",
          where["l1"] == alice_home and where["l5"] == alice_home and where["l6"] == "l5" and where["l2"] == workspace.home_id(bob["username"]) and "drafts1" not in where and "home" not in where)
    with workspace._connect() as live:
        workspace._unassigned_row(live)  # the real workspace's Unassigned folder, to see who may open it
    check("migration: what has no recoverable creator goes to Unassigned, which is for administrators only",
          where["l3"] == workspace.UNASSIGNED_ID and where["l4"] == workspace.UNASSIGNED_ID and denied(client.get(f"/api/workspace/nodes?view=folder&parent={workspace.UNASSIGNED_ID}", headers=a))
          and client.get(f"/api/workspace/nodes?view=folder&parent={workspace.UNASSIGNED_ID}", headers=owner_h).status_code == 200)
    check("migration: every person gets a home, placements of the old Home are dropped", {workspace.home_id(p) for p in (alice["username"], bob["username"], dave["username"])} <= set(where)
          and legacy.execute("select count(*) from placements").fetchone()[0] == 0)
    before_rows = [tuple(r) for r in legacy.execute("select * from nodes order by id")]
    workspace._migrate_homes(legacy)
    check("migration: running it again changes nothing", before_rows == [tuple(r) for r in legacy.execute("select * from nodes order by id")])

    # ---- scopes and who may change it
    read_only = token(owner, scopes=["admin.read"], allow_admin=True)
    check("scopes: a token without the admin write scope cannot change the setting", client.put("/api/rbac/workspace-visibility", headers=read_only, json={"mode": "open"}).status_code == 403 and workspace_visibility.mode() == "private")
    check("scopes: a read scope does not read the admin page either", client.get("/api/rbac/workspace-visibility", headers=read_only).status_code == 403)
    scoped = token(owner, scopes=["admin.read", "admin.manage"], allow_admin=True)
    check("scopes: an administrator token with the manage scope can read and change it",
          client.get("/api/rbac/workspace-visibility", headers=scoped).status_code == 200 and client.put("/api/rbac/workspace-visibility", headers=scoped, json={"mode": "private"}).status_code == 200)
    check("scopes: bob and alice cannot change it", all(client.put("/api/rbac/workspace-visibility", headers=h, json={"mode": "open"}).status_code == 403 for h in (a, b)) and workspace_visibility.mode() == "private")
    sql_only = token(alice, scopes=["sql.read"])
    check("scopes: a token limited to sql.read cannot open the workspace tree", denied(client.get(f"/api/workspace/nodes/{nb['id']}", headers=sql_only)))

    return 0 if not failures else 1


if __name__ == "__main__":
    code = main()
    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    sys.stdout.flush()
    shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)  # worker threads of the app may outlive the checks
