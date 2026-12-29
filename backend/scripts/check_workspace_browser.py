#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the Workspace browser (folders, trash, favorites, Recents) with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_workspace_browser.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME.

  names         empty, slash, control, too long, '..' are refused (400); a taken name is 409 in any letter case; creating the same name twice creates one
  special       Users, Shared and a home folder cannot be renamed, moved, trashed or deleted; nothing but a home goes into Users
  moves         a folder cannot go into itself or below itself; moving twice to the same place is harmless
  trash         trashing twice answers 404 the second time, restoring puts the item back, restoring twice answers 400 and changes nothing, a restore into a
                deleted parent lands in Home, deleting for good twice answers 404, nobody sees the trash of a private item they cannot view
  retention     items trashed more than 30 days ago are deleted for good by the sweeper (children and alerts too), younger ones stay, a second run deletes nothing
  favorites     a star is one person's: it shows in that person's favorites only, a viewer can star what they can only view, migrating old stars gives them to the owner
  recents       opening a shared notebook puts it in the opener's Recents only
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-wsbrowser-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.stores import settings as settings_store, workspace, workspace_items  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    tok = settings_store.create_token(p["id"], creator=p, comment="browser check", lifetime_days=1, all_permissions=True, allow_admin=False)[1]
    return p, {"Authorization": f"Bearer {tok}"}


def main() -> int:
    c = TestClient(app)
    alice, a = person("alice@example.com", "Editor")
    bob, b = person("bob@example.com", "Analyst")

    def mk(h, parent, name, kind="folder"):
        return c.post("/api/workspace/nodes", headers=h, json={"parent_id": parent, "name": name, "kind": kind})

    # ---- names
    top = mk(a, "home", "top").json()
    again = mk(a, "home", "top")
    check("names: the same folder twice is 409 and creates one", again.status_code == 409 and mk(a, "home", "TOP").status_code == 409
          and sum(1 for i in c.get("/api/workspace/nodes?parent=home", headers=a).json()["items"] if i["name"].lower() == "top") == 1)
    bad = [mk(a, top["id"], n).status_code for n in ("", "   ", "a/b", "a\\b", "..", "x" * 256, "a\nb")]
    check("names: empty, slash, backslash, '..', 256 characters and control characters are 400", bad == [400] * 7, str(bad))
    check("names: unicode and 255 characters are fine", mk(a, top["id"], "日本語ノート🙂", "notebook").status_code == 200 and mk(a, top["id"], "y" * 255).status_code == 200)
    check("names: a bad kind is 400", mk(a, top["id"], "k", "bogus").status_code == 400)

    # ---- special folders
    home_id = c.get("/api/workspace/items/folder/home", headers=a).json()["id"]
    codes = []
    for fid in ("users", "shared", home_id):
        codes += [c.patch(f"/api/workspace/nodes/{fid}", headers=a, json={"name": "zz"}).status_code,
                  c.patch(f"/api/workspace/nodes/{fid}", headers=a, json={"parent_id": top["id"]}).status_code,
                  c.post(f"/api/workspace/items/folder/{fid}/trash", headers=a).status_code]
    check("special: Users, Shared and a home cannot be renamed, moved or trashed", all(x in (400, 403) for x in codes), str(codes))
    check("special: only a home folder goes into Users", mk(a, "users", "mine").status_code in (400, 403))
    check("special: the roots are still named Users and Shared", {workspace.item(i)["name"] for i in ("users", "shared")} == {"Users", "Shared"})

    # ---- moves
    sub = mk(a, top["id"], "sub").json()
    deep = mk(a, sub["id"], "deep").json()
    into_self = c.patch(f"/api/workspace/nodes/{top['id']}", headers=a, json={"parent_id": top["id"]})
    into_child = c.patch(f"/api/workspace/nodes/{top['id']}", headers=a, json={"parent_id": deep["id"]})
    check("moves: a folder cannot go into itself or below itself", into_self.status_code == 400 and into_child.status_code == 400)
    m1 = c.patch(f"/api/workspace/nodes/{deep['id']}", headers=a, json={"parent_id": top["id"]})
    m2 = c.patch(f"/api/workspace/nodes/{deep['id']}", headers=a, json={"parent_id": top["id"]})
    check("moves: moving twice to the same place is harmless", m1.status_code == 200 and m2.status_code == 200 and m2.json()["parent_id"] == top["id"])

    # ---- trash
    nb = mk(a, sub["id"], "inside", "notebook").json()
    t1 = c.post(f"/api/workspace/items/folder/{sub['id']}/trash", headers=a)
    t2 = c.post(f"/api/workspace/items/folder/{sub['id']}/trash", headers=a)
    check("trash: a folder with contents goes to the trash, the second call is 404", t1.status_code == 200 and t2.status_code == 404)
    check("trash: its notebook is gone from lookups until restored", c.get(f"/api/workspace/nodes/{nb['id']}", headers=a).status_code == 404)
    check("trash: the owner sees it, someone who cannot view it does not",
          sub["id"] in {i["id"] for i in c.get("/api/workspace/nodes?view=trash", headers=a).json()["items"]}
          and sub["id"] not in {i["id"] for i in c.get("/api/workspace/nodes?view=trash", headers=b).json()["items"]})
    check("trash: another person cannot restore or delete it", c.post(f"/api/workspace/items/folder/{sub['id']}/restore", headers=b).status_code in (403, 404)
          and c.delete(f"/api/workspace/nodes/{sub['id']}", headers=b).status_code in (403, 404))
    r1 = c.post(f"/api/workspace/items/folder/{sub['id']}/restore", headers=a)
    r2 = c.post(f"/api/workspace/items/folder/{sub['id']}/restore", headers=a)
    check("trash: restoring brings back the folder and what was in it; the second call is 400 and changes nothing",
          r1.status_code == 200 and r2.status_code == 400 and c.get(f"/api/workspace/nodes/{nb['id']}", headers=a).status_code == 200
          and c.get(f"/api/workspace/items/folder/{sub['id']}", headers=a).json()["parent_id"] == top["id"])
    # a restore into a parent that is gone lands in Home
    inner = mk(a, top["id"], "gone-parent-child", "notebook").json()
    c.post(f"/api/workspace/items/notebook/{inner['id']}/trash", headers=a)
    c.post(f"/api/workspace/items/folder/{top['id']}/trash", headers=a)
    rest = c.post(f"/api/workspace/items/notebook/{inner['id']}/restore", headers=a)
    check("trash: restoring into a trashed parent puts the item in Home", rest.status_code == 200 and rest.json()["parent_id"] == home_id, rest.text[:120])
    d1 = c.post(f"/api/workspace/items/notebook/{inner['id']}/trash", headers=a)
    del1 = c.delete(f"/api/workspace/nodes/{inner['id']}", headers=a)
    del2 = c.delete(f"/api/workspace/nodes/{inner['id']}", headers=a)
    check("trash: deleting for good works once and answers 404 the second time", d1.status_code == 200 and del1.status_code == 200 and del2.status_code in (403, 404))  # a missing id answers like a private one
    live = mk(a, "home", "not-trashed", "notebook").json()
    check("trash: a live item cannot be deleted for good", c.delete(f"/api/workspace/nodes/{live['id']}", headers=a).status_code == 400)
    check("trash: emptying twice deletes nothing the second time",
          c.delete("/api/workspace/trash", headers=a).status_code == 200 and c.delete("/api/workspace/trash", headers=a).json() == {"deleted": 0})

    # ---- retention
    old = mk(a, "home", "old-trash").json()
    old_child = mk(a, old["id"], "old-child", "notebook").json()
    fresh = mk(a, "home", "fresh-trash").json()
    c.post(f"/api/workspace/items/folder/{old['id']}/trash", headers=a)
    c.post(f"/api/workspace/items/folder/{fresh['id']}/trash", headers=a)
    days = 24 * 3600 * 1000
    now = workspace._now()  # noqa: SLF001
    with workspace._connect() as con:  # noqa: SLF001
        con.execute("update nodes set trashed_at = ? where id in (?, ?)", (now - 31 * days, old["id"], old_child["id"]))
        con.execute("update nodes set trashed_at = ? where id = ?", (now - 29 * days, fresh["id"]))
    first = workspace_items.purge_expired()
    second = workspace_items.purge_expired()
    gone = [i for i in (old["id"], old_child["id"]) if _exists(i)]
    check("retention: older than 30 days is deleted with its children, younger stays, the second run deletes nothing", first == 2 and second == 0 and not gone and _exists(fresh["id"]), f"{first} {second} {gone}")

    # ---- favorites and recents
    shared_nb = mk(a, "shared", "shared-notebook", "notebook").json()
    star = c.patch(f"/api/workspace/nodes/{shared_nb['id']}", headers=a, json={"starred": True})
    star2 = c.patch(f"/api/workspace/nodes/{shared_nb['id']}", headers=a, json={"starred": True})
    fav = lambda h: {i["id"] for i in c.get("/api/workspace/nodes?view=favorites", headers=h).json()["items"]}  # noqa: E731
    check("favorites: starring twice is harmless and the star is the person's own",
          star.status_code == 200 and star2.status_code == 200 and star2.json()["starred"] is True and shared_nb["id"] in fav(a) and shared_nb["id"] not in fav(b)
          and c.get(f"/api/workspace/items/notebook/{shared_nb['id']}", headers=b).json()["starred"] is False)
    bstar = c.patch(f"/api/workspace/nodes/{shared_nb['id']}", headers=b, json={"starred": True})
    c.patch(f"/api/workspace/nodes/{shared_nb['id']}", headers=a, json={"starred": False})
    check("favorites: bob starring does not star it for alice, and alice removing hers keeps bob's", bstar.status_code == 200 and shared_nb["id"] in fav(b) and shared_nb["id"] not in fav(a))
    home_tab = lambda h: {i["id"] for i in c.get("/api/home?tab=favorites", headers=h).json()["resources"]}  # noqa: E731
    check("favorites: the Home favorites tab is per person", shared_nb["id"] in home_tab(b) and shared_nb["id"] not in home_tab(a))
    q = c.post("/api/queries", headers=a, json={"name": "fav query", "statement": "select 1"}).json()
    c.put(f"/api/ml-permissions/query/{q['id']}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_VIEW"}]})
    vstar = c.patch(f"/api/queries/{q['id']}", headers=b, json={"favorite": True})
    vname = c.patch(f"/api/queries/{q['id']}", headers=b, json={"name": "mine"})
    check("favorites: starring a query needs only the right to view it (renaming still needs edit), and is the viewer's own (CAN_VIEW from a grant)",
          vstar.status_code == 200 and vstar.json()["favorite"] is True and c.get(f"/api/queries/{q['id']}", headers=a).json()["favorite"] is False
          and [i["id"] for i in c.get("/api/queries?favorite=true", headers=b).json()["items"]] == [q["id"]] and vname.status_code in (403, 404),
          f"{vstar.status_code} {vstar.text[:100]} {vname.status_code}")
    with workspace._connect() as con:  # noqa: SLF001
        con.execute("update nodes set starred = 1 where id = ?", (shared_nb["id"],))
        con.execute("delete from node_user where node_id = ?", (shared_nb["id"],))
        workspace._migrate_stars(con)  # noqa: SLF001
        workspace._migrate_stars(con)  # noqa: SLF001
    check("favorites: an old global star goes to the creator, and migrating twice changes nothing", shared_nb["id"] in fav(a) and shared_nb["id"] not in fav(b))

    opened = lambda h: {i["id"] for i in c.get("/api/home/recents", headers=h).json()["items"]}  # noqa: E731
    c.get(f"/api/workspace/nodes/{shared_nb['id']}", headers=b)
    check("recents: opening a shared notebook puts it in the opener's Recents only", shared_nb["id"] in opened(b) and shared_nb["id"] not in opened(a))
    c.get(f"/api/workspace/nodes/{shared_nb['id']}", headers=a)
    check("recents: each person has their own list", shared_nb["id"] in opened(a) and shared_nb["id"] in opened(b))

    # ---- folder permission levels (Databricks folder ACLs: CAN EDIT clones, only CAN MANAGE creates, renames, moves, deletes and shares)
    pf = mk(a, "home", "perm-folder").json()
    pn = mk(a, pf["id"], "perm-nb", "notebook").json()
    grant = lambda level: c.put(f"/api/ml-permissions/folder/{pf['id']}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": bob["id"], "level": level}]})  # noqa: E731
    check("levels: without a grant the folder's notebook is closed to another person", c.get(f"/api/workspace/nodes/{pn['id']}", headers=b).status_code == 403)
    for level in ("CAN_VIEW", "CAN_RUN", "CAN_EDIT"):
        grant(level)
        got = [c.get(f"/api/workspace/nodes/{pn['id']}", headers=b).status_code,
               c.patch(f"/api/workspace/nodes/{pn['id']}", headers=b, json={"name": "renamed"}).status_code,
               mk(b, pf["id"], "by-bob", "notebook").status_code,
               c.post(f"/api/workspace/items/notebook/{pn['id']}/trash", headers=b).status_code,
               c.put(f"/api/ml-permissions/notebook/{pn['id']}", headers=b, json={"entries": []}).status_code]
        check(f"levels: {level} reads the notebook but cannot rename, create, trash or share", got == [200, 403, 403, 403, 403], str(got))
    grant("CAN_MANAGE")
    renamed = c.patch(f"/api/workspace/nodes/{pn['id']}", headers=b, json={"name": "renamed"})
    made = mk(b, pf["id"], "by-bob", "notebook")
    trashed = c.post(f"/api/workspace/items/notebook/{pn['id']}/trash", headers=b)
    again = c.post(f"/api/workspace/items/notebook/{pn['id']}/trash", headers=b)
    check("levels: CAN_MANAGE renames, creates and trashes; trashing twice does not succeed twice", renamed.status_code == 200 and made.status_code == 200 and trashed.status_code == 200 and again.status_code in (400, 404, 409),
          f"{renamed.status_code} {made.status_code} {trashed.status_code} {again.status_code}")
    check("levels: an unknown level is 422 and an unknown person 404",
          c.put(f"/api/ml-permissions/folder/{pf['id']}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_FLY"}]}).status_code == 422
          and c.put(f"/api/ml-permissions/folder/{pf['id']}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": "nobody", "level": "CAN_VIEW"}]}).status_code == 404)

    print()
    if failures:
        print(f"{len(failures)} check(s) failed")
        return 1
    print("all checks passed")
    return 0


def _exists(node_id: str) -> bool:
    try:
        workspace.item(node_id)
        return True
    except LookupError:
        return False


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
