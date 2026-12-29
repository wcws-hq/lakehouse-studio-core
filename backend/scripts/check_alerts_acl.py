#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for per-alert sharing with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_alerts_acl.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME. An alert has the two levels of a Databricks alert ACL, CAN_RUN and
CAN_MANAGE (https://docs.databricks.com/gcp/en/security/auth/access-control#alerts-acls):

  matrix      no access: hidden everywhere (403, not in lists); CAN_RUN sees, runs, subscribes and reads the history but changes, shares and deletes nothing; CAN_MANAGE edits,
              shares and deletes; the creator and an administrator hold CAN_MANAGE without any entry
  failures    unknown person, group, level or alert, a level an alert does not have (CAN_VIEW, CAN_EDIT), a person listed twice, a read-only role
  idempotent  granting twice, revoking twice, subscribing twice, deleting twice, restoring twice and permanent delete twice leave one consistent state
  groups      a grant to a group reaches its members, "account users" reaches everyone
  folders     a folder's CAN_RUN gives CAN_RUN on the alerts in it, its CAN_EDIT gives no more than that (an alert has no edit level), its CAN_MANAGE gives CAN_MANAGE,
              its CAN_VIEW shows nothing
  lists       GET /api/alerts, the workspace browser, `rbac.visible` and the Trash show the same alerts to the same person
  owner       only an administrator assigns a new owner, to an active person; the old owner loses the creator right, the same call twice changes nothing
"""
import os
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-alerts-acl-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import rbac  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import alerts as alert_store  # noqa: E402
from app.stores import ml  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402
from app.stores import workspace  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str, *, admin: bool = False) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    token = settings_store.create_token(p["id"], creator=p, comment="alerts acl check", lifetime_days=1, all_permissions=True, allow_admin=admin)[1]
    return p, {"Authorization": f"Bearer {token}"}


def main() -> int:
    settings_store.update_token_policy({"allow_admin_scopes": True})  # an administrator's all-permissions token needs this switch
    client = TestClient(app)
    alice, a = person("alice@example.com", "Editor")  # creates the alerts
    bob, b = person("bob@example.com", "Analyst")
    carol, c = person("carol@example.com", "Analyst")
    dave, d = person("dave@example.com", "Editor")
    vera, v = person("vera@example.com", "Viewer")  # a read-only role
    root, r = person("root@example.com", "Admin", admin=True)
    analysts = settings_store.create_group("analysts", "", [carol["id"]], [])

    def entry(who: dict, level: str) -> dict:
        return {"principal_kind": "user", "principal_id": who["id"], "level": level}

    def share(h: dict, alert_id: str, entries: list[dict], kind: str = "alert"):
        return client.put(f"/api/ml-permissions/{kind}/{alert_id}", headers=h, json={"entries": entries})

    def new_query(name: str, statement: str = "select 1 as x") -> str:
        return client.post("/api/queries", headers=a, json={"name": name, "statement": statement}).json()["id"]

    query = new_query("acl query")
    check("setup: the query is private to alice (bob cannot open it)", client.get(f"/api/queries/{query}", headers=b).status_code == 403)

    def new_alert(name: str, parent: str | None = None) -> dict:
        body = {"name": name, "query_id": query, "operator": "is_not_null"}
        if parent:
            body["parent_id"] = parent
        made = client.post("/api/alerts", headers=a, json=body)
        assert made.status_code == 201, made.text
        return made.json()

    alert = new_alert("Revenue drop")
    aid = alert["id"]
    ids = lambda h: [x["id"] for x in client.get("/api/alerts", headers=h).json()]  # noqa: E731
    code = lambda resp: resp.status_code  # noqa: E731
    check("matrix: the creator holds CAN_MANAGE and is the owner", alert["my_level"] == "CAN_MANAGE" and alert["owner"] == "alice@example.com", str(alert.get("my_level")))

    # matrix: nothing granted -------------------------------------------------------------------------------------------------------
    nothing = {
        "get": client.get(f"/api/alerts/{aid}", headers=b), "history": client.get(f"/api/alerts/{aid}/evaluations", headers=b),
        "destinations": client.get(f"/api/alerts/{aid}/destinations", headers=b), "run now": client.post(f"/api/alerts/{aid}/evaluate", headers=b),
        "subscribe": client.put(f"/api/alerts/{aid}/subscription", headers=b), "edit": client.patch(f"/api/alerts/{aid}", headers=b, json={"paused": True}),
        "delete": client.delete(f"/api/alerts/{aid}", headers=b), "clone": client.post(f"/api/alerts/{aid}/clone", headers=b),
        "permissions": client.get(f"/api/ml-permissions/alert/{aid}", headers=b), "share": share(b, aid, [entry(bob, "CAN_MANAGE")]),
        "workspace item": client.get(f"/api/workspace/items/alert/{aid}", headers=b), "workspace trash": client.post(f"/api/workspace/items/alert/{aid}/trash", headers=b),
    }
    check("matrix: with no access every route answers 403", all(code(x) == 403 for x in nothing.values()), str({k: code(x) for k, x in nothing.items() if code(x) != 403}))
    check("matrix: with no access the alert is not in the list", aid not in ids(b))
    missing = client.get("/api/alerts/not-an-alert", headers=b)
    check("matrix: a hidden alert answers like one that does not exist (same 403 and words)", missing.status_code == 403 and missing.json()["detail"] == nothing["get"].json()["detail"], missing.text[:200])
    check("matrix: an administrator sees it at CAN_MANAGE without any entry", client.get(f"/api/alerts/{aid}", headers=r).json()["my_level"] == "CAN_MANAGE" and aid in ids(r))
    check("matrix: an administrator asking for an alert that does not exist gets 404", client.get("/api/alerts/not-an-alert", headers=r).status_code == 404)
    check("matrix: ... and so does sharing it", share(r, "not-an-alert", []).status_code == 404 and share(a, "not-an-alert", []).status_code == 403)

    # CAN_RUN -----------------------------------------------------------------------------------------------------------------------
    granted = share(a, aid, [entry(bob, "CAN_RUN")])
    check("matrix: the creator shares it with bob at CAN_RUN (200)", granted.status_code == 200 and [(e["principal_id"], e["level"]) for e in granted.json()["entries"]] == [(bob["id"], "CAN_RUN")]
          and granted.json()["levels"] == ["CAN_RUN", "CAN_MANAGE"] and granted.json()["owner"] == "alice@example.com", granted.text[:300])
    seen = client.get(f"/api/alerts/{aid}", headers=b)
    check("matrix: CAN_RUN opens it and reports its level", seen.status_code == 200 and seen.json()["my_level"] == "CAN_RUN", seen.text[:200])
    check("matrix: ... it is in his list with that level", [x["my_level"] for x in client.get("/api/alerts", headers=b).json() if x["id"] == aid] == ["CAN_RUN"])
    check("matrix: ... the history and destinations open", client.get(f"/api/alerts/{aid}/evaluations", headers=b).status_code == 200
          and client.get(f"/api/alerts/{aid}/destinations", headers=b).status_code == 200)
    check("matrix: ... the query behind the alert stays hidden from him", seen.json()["query_name"] == "Private item" and seen.json()["query_statement"] is None)
    refused = client.post(f"/api/alerts/{aid}/evaluate", headers=b)
    check("matrix: Run now is refused (403) while he cannot view the query, and nothing is recorded", refused.status_code == 403 and "query" in refused.json()["detail"]
          and client.get(f"/api/alerts/{aid}/evaluations", headers=a).json() == [], refused.text[:200])
    check("matrix: the creator shares the query too (200)", share(a, query, [entry(bob, "CAN_VIEW")], "query").status_code == 200)
    ran = client.post(f"/api/alerts/{aid}/evaluate", headers=b)
    check("matrix: CAN_RUN runs it now as himself (200, TRIGGERED), recorded once", ran.status_code == 200 and ran.json()["evaluation"]["state"] == "TRIGGERED"
          and len(client.get(f"/api/alerts/{aid}/evaluations", headers=a).json()) == 1, ran.text[:300])
    first, again = client.put(f"/api/alerts/{aid}/subscription", headers=b), client.put(f"/api/alerts/{aid}/subscription", headers=b)
    check("matrix: CAN_RUN subscribes, twice leaves one address", first.status_code == 200 and again.status_code == 200 and again.json()["subscribers"] == ["bob@example.com"], again.text[:200])
    first, again = client.delete(f"/api/alerts/{aid}/subscription", headers=b), client.delete(f"/api/alerts/{aid}/subscription", headers=b)
    check("matrix: ... and unsubscribes, twice", first.status_code == 200 and again.status_code == 200 and again.json()["subscribers"] == [])
    check("matrix: CAN_RUN stars it for himself only", client.patch(f"/api/alerts/{aid}", headers=b, json={"favorite": True}).json()["favorite"] is True
          and client.get(f"/api/alerts/{aid}", headers=a).json()["favorite"] is False)
    above = {
        "edit": client.patch(f"/api/alerts/{aid}", headers=b, json={"paused": True}), "rename": client.patch(f"/api/workspace/items/alert/{aid}", headers=b, json={"name": "x"}),
        "delete": client.delete(f"/api/alerts/{aid}", headers=b), "trash": client.post(f"/api/workspace/items/alert/{aid}/trash", headers=b),
        "share": share(b, aid, [entry(bob, "CAN_MANAGE")]), "add destination": client.post(f"/api/alerts/{aid}/destinations", headers=b, json={"url": "json://example.com/hook"}),
        "assign owner": client.put(f"/api/alerts/{aid}/owner", headers=b, json={"username": bob["username"]}),
    }
    check("matrix: CAN_RUN cannot edit, rename, trash, delete, share, add a destination or take ownership (403)", all(code(x) == 403 for x in above.values()),
          str({k: code(x) for k, x in above.items() if code(x) != 403}))
    check("matrix: ... and the alert is unchanged", client.get(f"/api/alerts/{aid}", headers=a).json()["paused"] is False and client.get(f"/api/alerts/{aid}", headers=a).json()["name"] == "Revenue drop")
    check("matrix: CAN_RUN reads the access list (200)", client.get(f"/api/ml-permissions/alert/{aid}", headers=b).status_code == 200)
    cloned = client.post(f"/api/alerts/{aid}/clone", headers=b)
    check("matrix: CAN_RUN clones it into his own Home, paused, owned by him", cloned.status_code == 201 and cloned.json()["owner"] == "bob@example.com" and cloned.json()["paused"] is True
          and cloned.json()["my_level"] == "CAN_MANAGE", cloned.text[:200])
    check("matrix: the copy is not shared with anyone", client.get(f"/api/alerts/{cloned.json()['id']}", headers=a).status_code == 403)

    # failures ----------------------------------------------------------------------------------------------------------------------
    def put(entries: list[dict], h: dict | None = None):
        return client.put(f"/api/ml-permissions/alert/{aid}", headers=h or a, json={"entries": entries})
    before = client.get(f"/api/ml-permissions/alert/{aid}", headers=a).json()["entries"]
    check("failures: an unknown person is refused and the list stays as it was", put([entry(bob, "CAN_RUN"), {"principal_kind": "user", "principal_id": "nobody", "level": "CAN_RUN"}]).status_code in (400, 404, 422)
          and client.get(f"/api/ml-permissions/alert/{aid}", headers=a).json()["entries"] == before)
    check("failures: an unknown group is refused", put([{"principal_kind": "group", "principal_id": "nobody", "level": "CAN_RUN"}]).status_code in (400, 404, 422))
    for level in ("CAN_VIEW", "CAN_EDIT", "CAN_USE", "nonsense", ""):
        bad = put([entry(carol, level)])
        check(f"failures: level '{level}' is not an alert level (422) and the list stays as it was", bad.status_code == 422 and "CAN_RUN" in bad.json()["detail"]
              and client.get(f"/api/ml-permissions/alert/{aid}", headers=a).json()["entries"] == before, bad.text[:200])
    check("failures: a person listed twice is refused (422)", put([entry(carol, "CAN_RUN"), entry(carol, "CAN_MANAGE")]).status_code == 422)
    check("failures: a principal kind that is neither a person nor a group is refused (422)", put([{"principal_kind": "robot", "principal_id": carol["id"], "level": "CAN_RUN"}]).status_code == 422)
    check("failures: a read-only role cannot share even with CAN_MANAGE (403)", share(a, aid, [entry(bob, "CAN_RUN"), entry(vera, "CAN_MANAGE")]).status_code == 200
          and put([entry(vera, "CAN_RUN")], v).status_code == 403)
    check("failures: ... and CAN_MANAGE to a read-only role stays an alert level they cannot use to change it", client.patch(f"/api/alerts/{aid}", headers=v, json={"paused": True}).status_code == 403)
    check("failures: assigning an owner who does not exist is refused (400), the owner is unchanged",
          client.put(f"/api/alerts/{aid}/owner", headers=r, json={"username": "ghost@example.com"}).status_code == 400
          and client.get(f"/api/alerts/{aid}", headers=a).json()["owner"] == "alice@example.com")
    check("failures: assigning an owner to an alert that does not exist is 404", client.put("/api/alerts/not-an-alert/owner", headers=r, json={"username": bob["username"]}).status_code == 404)
    check("failures: an empty user name is refused (422)", client.put(f"/api/alerts/{aid}/owner", headers=r, json={"username": ""}).status_code == 422)
    check("failures: only an administrator assigns an owner (403 for the creator)", client.put(f"/api/alerts/{aid}/owner", headers=a, json={"username": bob["username"]}).status_code == 403)

    # CAN_MANAGE and call-twice -----------------------------------------------------------------------------------------------------
    one, two = share(a, aid, [entry(bob, "CAN_MANAGE")]), share(a, aid, [entry(bob, "CAN_MANAGE")])
    check("idempotent: granting the same entry twice answers 200 both times with one entry", one.status_code == 200 and two.status_code == 200 and one.json()["entries"] == two.json()["entries"]
          and len(two.json()["entries"]) == 1, two.text[:200])
    check("idempotent: the audit trail does not matter, the stored list is exactly one row", ml.list_acl("alert", aid) == [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_MANAGE"}])
    check("matrix: CAN_MANAGE reports its level", client.get(f"/api/alerts/{aid}", headers=b).json()["my_level"] == "CAN_MANAGE")
    check("matrix: CAN_MANAGE edits (200)", client.patch(f"/api/alerts/{aid}", headers=b, json={"paused": True}).json()["paused"] is True)
    check("matrix: ... renames through the workspace routes", client.patch(f"/api/workspace/items/alert/{aid}", headers=b, json={"name": "Revenue drop (renamed)"}).status_code == 200)
    check("matrix: ... shares it further (200) and sees who has access", share(b, aid, [entry(bob, "CAN_MANAGE"), entry(carol, "CAN_RUN")]).status_code == 200
          and len(client.get(f"/api/ml-permissions/alert/{aid}", headers=b).json()["entries"]) == 2)
    check("matrix: ... but may not assign an owner (admin only, 403)", client.put(f"/api/alerts/{aid}/owner", headers=b, json={"username": bob["username"]}).status_code == 403)
    check("matrix: carol at CAN_RUN sees it, and her list says CAN_RUN", [x["my_level"] for x in client.get("/api/alerts", headers=c).json() if x["id"] == aid] == ["CAN_RUN"])

    # trash, restore, delete: twice --------------------------------------------------------------------------------------------------
    check("matrix: CAN_MANAGE deletes (moves to the Trash, 200)", client.delete(f"/api/alerts/{aid}", headers=b).status_code == 200)
    second = client.delete(f"/api/alerts/{aid}", headers=b)
    check("idempotent: deleting again answers 404 and says it is in the Trash", second.status_code == 404 and "Trash" in second.json()["detail"], second.text[:200])
    check("matrix: a trashed alert is out of the lists, and CAN_RUN cannot run it (404)", aid not in ids(b) and aid not in ids(c) and client.post(f"/api/alerts/{aid}/evaluate", headers=c).status_code == 404)
    trash = [i["id"] for i in client.get("/api/workspace/nodes", headers=b, params={"view": "trash"}).json()["items"]]
    check("lists: the Trash shows it to the manager and to the CAN_RUN holder (who can see it) and not to a stranger", aid in trash
          and aid in [i["id"] for i in client.get("/api/workspace/nodes", headers=c, params={"view": "trash"}).json()["items"]]
          and aid not in [i["id"] for i in client.get("/api/workspace/nodes", headers=d, params={"view": "trash"}).json()["items"]])
    check("matrix: CAN_RUN cannot restore it (403)", client.post(f"/api/workspace/items/alert/{aid}/restore", headers=c).status_code == 403)
    restored = client.post(f"/api/workspace/items/alert/{aid}/restore", headers=b)
    check("matrix: CAN_MANAGE restores it (200), it is back in both lists", restored.status_code == 200 and aid in ids(b) and aid in ids(c), restored.text[:200])
    check("idempotent: restoring a live alert again answers 404 and changes nothing", client.post(f"/api/workspace/items/alert/{aid}/restore", headers=b).status_code == 404 and aid in ids(b))
    check("idempotent: the access list survived the Trash and restore", len(ml.list_acl("alert", aid)) == 2)

    # revoke ------------------------------------------------------------------------------------------------------------------------
    check("matrix: revoking everyone (empty list) answers 200", share(a, aid, []).status_code == 200)
    check("idempotent: revoking again answers 200 and changes nothing", share(a, aid, []).status_code == 200 and ml.list_acl("alert", aid) == [])
    check("matrix: after the revoke bob and carol are shut out again", client.get(f"/api/alerts/{aid}", headers=b).status_code == 403 and aid not in ids(c)
          and client.post(f"/api/alerts/{aid}/evaluate", headers=b).status_code == 403)
    check("matrix: the creator still holds it", client.get(f"/api/alerts/{aid}", headers=a).json()["my_level"] == "CAN_MANAGE")

    # groups and everyone -----------------------------------------------------------------------------------------------------------
    check("groups: sharing with a group (200)", share(a, aid, [{"principal_kind": "group", "principal_id": analysts["id"], "level": "CAN_RUN"}]).status_code == 200)
    check("groups: a member sees it at CAN_RUN, a stranger does not", [x["my_level"] for x in client.get("/api/alerts", headers=c).json() if x["id"] == aid] == ["CAN_RUN"] and aid not in ids(b))
    check("groups: a direct entry beats nothing and adds to the group's level", share(a, aid, [{"principal_kind": "group", "principal_id": analysts["id"], "level": "CAN_RUN"}, entry(carol, "CAN_MANAGE")]).status_code == 200
          and client.get(f"/api/alerts/{aid}", headers=c).json()["my_level"] == "CAN_MANAGE")
    everyone = share(a, aid, [{"principal_kind": "all", "principal_id": "account users", "level": "CAN_RUN"}])
    check("groups: 'account users' is accepted (200)", everyone.status_code == 200, everyone.text[:200])
    check("groups: ... and everyone sees it at CAN_RUN, a read-only role too", all(client.get(f"/api/alerts/{aid}", headers=h).json()["my_level"] == "CAN_RUN" for h in (b, d, v)))
    check("groups: a read-only role subscribes (200) but Run now follows the role (403)", client.put(f"/api/alerts/{aid}/subscription", headers=v).status_code == 200
          and client.delete(f"/api/alerts/{aid}/subscription", headers=v).status_code == 200 and client.post(f"/api/alerts/{aid}/evaluate", headers=v).status_code == 403)
    check("groups: 'account users' at CAN_MANAGE is accepted too, nobody else is changed", share(a, aid, [{"principal_kind": "all", "principal_id": "account users", "level": "CAN_MANAGE"}]).status_code == 200
          and client.get(f"/api/alerts/{aid}", headers=d).json()["my_level"] == "CAN_MANAGE")
    check("groups: sharing with 'all' under another name is refused (422)", put([{"principal_kind": "all", "principal_id": "everybody", "level": "CAN_RUN"}]).status_code == 422)
    share(a, aid, [])

    # folders -----------------------------------------------------------------------------------------------------------------------
    folder = client.post("/api/workspace/nodes", headers=a, json={"parent_id": "home", "name": "Alert folder", "kind": "folder"}).json()["id"]
    inside = new_alert("Filed alert", folder)["id"]
    fshare = lambda level: client.put(f"/api/ml-permissions/folder/{folder}", headers=a, json={"entries": [entry(dave, level)]} if level else {"entries": []})  # noqa: E731
    level_of = lambda: next((x["my_level"] for x in client.get("/api/alerts", headers=d).json() if x["id"] == inside), None)  # noqa: E731
    check("folders: with no entry dave does not see an alert filed in alice's folder", level_of() is None and client.get(f"/api/alerts/{inside}", headers=d).status_code == 403)
    check("folders: folder CAN_VIEW shows no alert (an alert has no view level below CAN_RUN)", fshare("CAN_VIEW").status_code == 200 and level_of() is None)
    check("folders: folder CAN_RUN gives CAN_RUN on its alerts", fshare("CAN_RUN").status_code == 200 and level_of() == "CAN_RUN")
    check("folders: ... and he can subscribe but not edit", client.put(f"/api/alerts/{inside}/subscription", headers=d).status_code == 200
          and client.patch(f"/api/alerts/{inside}", headers=d, json={"paused": True}).status_code == 403)
    check("folders: folder CAN_EDIT gives CAN_RUN too, not CAN_MANAGE (Databricks alerts are edited with CAN_MANAGE)", fshare("CAN_EDIT").status_code == 200 and level_of() == "CAN_RUN"
          and client.patch(f"/api/alerts/{inside}", headers=d, json={"paused": True}).status_code == 403)
    check("folders: folder CAN_MANAGE gives CAN_MANAGE", fshare("CAN_MANAGE").status_code == 200 and level_of() == "CAN_MANAGE" and client.patch(f"/api/alerts/{inside}", headers=d, json={"paused": True}).status_code == 200)
    check("folders: the alert's own list and the folder's add up (own CAN_MANAGE beats folder CAN_RUN)", fshare("CAN_RUN").status_code == 200
          and share(a, inside, [entry(dave, "CAN_MANAGE")]).status_code == 200 and level_of() == "CAN_MANAGE")
    share(a, inside, [])
    check("folders: removing the own entry falls back to the folder's level", level_of() == "CAN_RUN")
    check("folders: the folder's inherited entries are shown on the alert's access list", [e["principal_id"] for e in client.get(f"/api/ml-permissions/alert/{inside}", headers=a).json()["inherited"]] == [dave["id"]])
    listing = client.get("/api/workspace/nodes", headers=d, params={"parent": folder}).json()["items"]
    check("lists: the workspace browser lists the alert for dave", inside in [i["id"] for i in listing])
    check("lists: a folder that is closed to bob cannot even be listed by him (403)", client.get("/api/workspace/nodes", headers=b, params={"parent": folder}).status_code == 403)
    check("lists: recursive browse and search leave a hidden alert out",
          inside not in [i["id"] for i in client.get("/api/workspace/nodes", headers=b, params={"view": "folder", "parent": "shared", "recursive": "true", "q": "Filed"}).json()["items"]])
    fshare("")
    check("folders: removing the folder entry hides the alert from dave again", level_of() is None)

    # lists agree ------------------------------------------------------------------------------------------------------------------
    share(a, aid, [entry(bob, "CAN_RUN"), entry(carol, "CAN_MANAGE")])
    everything = [x["id"] for x in alert_store.list_all(text=None, state=None, owner=None)]
    agree = True
    for who, h in ((alice, a), (bob, b), (carol, c), (dave, d), (vera, v), (root, r)):
        listed = set(ids(h))
        agree &= listed == rbac.visible(who["id"], "alert", everything, "CAN_RUN")
    check("lists: GET /api/alerts equals rbac.visible for every person", agree)
    check("lists: each person's list holds exactly what they were given", set(ids(b)) == {aid, cloned.json()["id"]} and set(ids(c)) == {aid} and set(ids(d)) == set()
          and inside in ids(r) and inside in ids(a) and inside not in ids(b))
    check("lists: rbac.can_object and the route agree on CAN_MANAGE for carol and not for bob", rbac.can_object(carol["id"], "alert", aid, "CAN_MANAGE") and not rbac.can_object(bob["id"], "alert", aid, "CAN_MANAGE"))
    check("lists: the resolver has no CAN_VIEW or CAN_EDIT on an alert", not rbac.can_object(alice["id"], "alert", aid, "CAN_VIEW") and not rbac.can_object(alice["id"], "alert", aid, "CAN_EDIT"))

    # owner -------------------------------------------------------------------------------------------------------------------------
    moved = client.put(f"/api/alerts/{aid}/owner", headers=r, json={"username": dave["username"]})
    check("owner: an administrator assigns a new owner (200)", moved.status_code == 200 and moved.json()["owner"] == "dave@example.com", moved.text[:200])
    check("owner: the new owner holds CAN_MANAGE and the old one nothing", client.get(f"/api/alerts/{aid}", headers=d).json()["my_level"] == "CAN_MANAGE" and client.get(f"/api/alerts/{aid}", headers=a).status_code == 403)
    check("owner: the access list is kept (bob still CAN_RUN, carol CAN_MANAGE) and the owner is shown", [x["my_level"] for x in client.get("/api/alerts", headers=b).json() if x["id"] == aid] == ["CAN_RUN"]
          and client.get(f"/api/ml-permissions/alert/{aid}", headers=d).json()["owner"] == "dave@example.com")
    check("owner: the alert stayed in alice's home, so what her home folder shared still reaches it", workspace.placements().get(("alert", aid)) == workspace.home_id(alice["username"]))
    check("idempotent: naming the new owner again answers 200 and changes nothing", client.put(f"/api/alerts/{aid}/owner", headers=r, json={"username": dave["username"]}).json()["owner"] == "dave@example.com")
    check("owner: the previous owner can be handed it back (200)", client.put(f"/api/alerts/{aid}/owner", headers=r, json={"username": alice["username"]}).json()["owner"] == "alice@example.com"
          and client.get(f"/api/alerts/{aid}", headers=a).json()["my_level"] == "CAN_MANAGE")

    # permanent delete, twice -------------------------------------------------------------------------------------------------------
    check("matrix: carol (CAN_MANAGE) moves it to the Trash (200)", client.delete(f"/api/alerts/{aid}", headers=c).status_code == 200)
    check("matrix: bob (CAN_RUN) cannot delete it for good (403)", client.delete(f"/api/workspace/nodes/{aid}", headers=b).status_code == 403 and alert_store.get_any(aid) is not None)
    check("matrix: a stranger cannot (403)", client.delete(f"/api/workspace/nodes/{aid}", headers=d).status_code == 403 and alert_store.get_any(aid) is not None)
    gone = client.delete(f"/api/workspace/nodes/{aid}", headers=c)
    check("matrix: carol (CAN_MANAGE) deletes it for good (200)", gone.status_code == 200 and gone.json()["deleted"] == 1 and alert_store.get_any(aid) is None, gone.text[:200])
    check("idempotent: the access list went with it", ml.list_acl("alert", aid) == [])
    check("idempotent: deleting for good again answers 404", client.delete(f"/api/workspace/nodes/{aid}", headers=c).status_code in (403, 404))
    check("idempotent: and the alert is gone for the creator and the administrator", client.get(f"/api/alerts/{aid}", headers=a).status_code == 403 and client.get(f"/api/alerts/{aid}", headers=r).status_code == 404)

    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
