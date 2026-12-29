#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for Discover and the per-person favorites and recents of the Catalog, with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_discover_parity.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME:

  mine         `mine=true` (Owned by me, My assets) returns what the caller owns and nobody else's, and `owner=<username>` agrees
  curators     domains, the page layout and "dismiss for everyone" are for workspace admins and data stewards (catalog.admin), as MANAGE DISCOVER is in Databricks;
               an Editor is refused (403) and does not see an unpublished draft; every refusal changes nothing
  metadata     certify, uncertify, tag and domain assignment on a table need MANAGE on it; a reader with SELECT is refused; repeating a certification changes nothing
  favorites    a star on a table is one person's: the other still sees it unstarred and keeps their own; removing it twice is quiet
  recents      what a person opened is theirs, popularity counts everyone, and the old shared tables are migrated to the workspace owner once (second open changes nothing)
"""
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-discover-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# The catalog store as an older release left it: one list of favorites and recents for the whole workspace.
legacy = sqlite3.connect(Path(HOME) / "catalog.sqlite")
legacy.executescript("""
create table favorites (fqn text primary key, kind text not null, added_at text not null);
create table recents (fqn text primary key, kind text not null, opened_at text not null, open_count integer not null default 1);
insert into favorites values ('warehouse.disc_check.old_star', 'TABLE', '2026-01-01T00:00:00+00:00');
insert into recents values ('warehouse.disc_check.old_star', 'TABLE', '2026-01-02T00:00:00+00:00', 7);
""")
legacy.commit()
legacy.close()

from fastapi.testclient import TestClient  # noqa: E402

from app.engines import get_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import catalog as catalog_store, settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def token(p: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='discover check', lifetime_days=1, all_permissions=True, allow_admin=True)[1]}"}


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, token(p)


def main() -> int:
    client = TestClient(app)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    owner_h = token(owner)
    alice, a = person("alice@example.com", "Editor")
    bob, b = person("bob@example.com", "Analyst")
    eng = get_engine("duckdb")
    eng.execute("create schema if not exists disc_check")
    eng.execute("create or replace table disc_check.shared_t as select 1 as id")
    eng.execute("create or replace table disc_check.old_star as select 1 as id")

    # ---- mine
    nb_a = client.post("/api/workspace/nodes", headers=a, json={"parent_id": "home", "name": "mineprobe alice nb", "kind": "notebook"}).json()
    nb_b = client.post("/api/workspace/nodes", headers=owner_h, json={"parent_id": "home", "name": "mineprobe owner nb", "kind": "notebook"}).json()
    mine_a = client.get("/api/discover/search?q=mineprobe&mine=true", headers=a).json()["items"]
    mine_o = client.get("/api/discover/search?q=mineprobe&mine=true", headers=owner_h).json()["items"]
    check("mine: alice gets her own notebook and only that", [i["name"] for i in mine_a] == ["mineprobe alice nb"], str([i["name"] for i in mine_a]))
    check("mine: the owner gets theirs and not alice's (alice's is private)", [i["name"] for i in mine_o] == ["mineprobe owner nb"], str([i["name"] for i in mine_o]))
    by_name = client.get(f"/api/discover/search?q=mineprobe&owner={alice['username']}", headers=a).json()["items"]
    check("mine: owner=<username> agrees with mine=true", [i["name"] for i in by_name] == [i["name"] for i in mine_a])
    check("mine: the literal owner 'me' matches nobody", client.get("/api/discover/search?q=mineprobe&owner=me", headers=a).json()["items"] == [])
    check("mine: a person who owns nothing gets an empty list, not an error", client.get("/api/discover/search?q=mineprobe&mine=true", headers=b).json()["items"] == [])

    # ---- curators
    check("curators: domains answer can_curate per person", client.get("/api/discover/domains", headers=owner_h).json()["can_curate"] is True
          and client.get("/api/discover/domains", headers=a).json()["can_curate"] is False)
    made = client.post("/api/discover/domains", headers=owner_h, json={"name": "Disc Check Domain"})
    check("curators: an administrator creates a domain", made.status_code == 200, made.text[:200])
    domain = made.json()
    check("curators: an Editor cannot create, rename or delete a domain",
          client.post("/api/discover/domains", headers=a, json={"name": "alice domain"}).status_code == 403
          and client.patch(f"/api/discover/domains/{domain['id']}", headers=a, json={"name": "renamed"}).status_code == 403
          and client.delete(f"/api/discover/domains/{domain['id']}", headers=a).status_code == 403)
    check("curators: the refused calls changed nothing", [d["name"] for d in client.get("/api/discover/domains", headers=owner_h).json()["items"]] == ["Disc Check Domain"])
    layout = client.get("/api/discover/layout", headers=owner_h).json()
    check("curators: an Editor cannot save a draft or publish the layout",
          client.put("/api/discover/layout/draft", headers=a, json=layout["published"]).status_code == 403
          and client.post("/api/discover/layout/publish", headers=a, json=layout["published"]).status_code == 403)
    check("curators: an administrator saves a draft; an Editor does not see it and the page shows the published layout",
          client.put("/api/discover/layout/draft", headers=owner_h, json=layout["published"]).status_code == 200
          and client.get("/api/discover/layout", headers=owner_h).json()["draft"] is not None
          and client.get("/api/discover/layout", headers=a).json()["draft"] is None)
    check("curators: dismissing a suggestion for me is anyone's, for everyone is a curator's",
          client.post("/api/discover/suggested-domains/dismiss", headers=a, json={"key": "finance", "scope": "me"}).status_code == 200
          and client.post("/api/discover/suggested-domains/dismiss", headers=a, json={"key": "finance", "scope": "all"}).status_code == 403
          and client.post("/api/discover/suggested-domains/dismiss", headers=owner_h, json={"key": "finance", "scope": "all"}).status_code == 200)
    twice = client.post("/api/discover/suggested-domains/dismiss", headers=owner_h, json={"key": "finance", "scope": "all"})
    check("curators: dismissing twice is quiet", twice.status_code == 200)

    # ---- metadata of a table
    table_id = "table:warehouse.disc_check.shared_t"
    client.get("/api/discover/search?q=shared_t", headers=owner_h)  # refresh the index
    check("metadata: the owner sees the table in Discover", any(i["asset_id"] == table_id for i in client.get("/api/discover/search?q=shared_t", headers=owner_h).json()["items"]))
    granted = client.post("/api/catalog/grants", headers=owner_h, json={"fqn": "warehouse.disc_check.shared_t", "principals": [bob["username"]], "privileges": ["SELECT"]})
    check("metadata: SELECT is granted to bob", granted.status_code == 200, granted.text[:200])
    detail_b = client.get(f"/api/discover/asset?asset_id={table_id}", headers=b)
    check("metadata: bob reads the table but is told he cannot edit it", detail_b.status_code == 200 and detail_b.json()["can_edit"] is False and "APPLY TAG or MANAGE" in (detail_b.json()["edit_denied"] or ""), detail_b.text[:200])
    check("metadata: bob cannot certify, tag or assign a domain", all(r.status_code == 403 for r in (
        client.post("/api/discover/certify", headers=b, json={"asset_id": table_id, "note": "x"}),
        client.put("/api/discover/tags", headers=b, json={"asset_id": table_id, "tags": ["bob"]}),
        client.put("/api/discover/domain", headers=b, json={"asset_ids": [table_id], "domain_id": domain["id"]}))))
    after = client.get(f"/api/discover/asset?asset_id={table_id}", headers=owner_h).json()
    check("metadata: the refused calls left no certification, tag or domain", after["certification"] is None and after["extra_tags"] == [] and after["domain"] is None)
    for container, privilege in (("warehouse.disc_check", "USE SCHEMA"), ("warehouse", "USE CATALOG")):  # APPLY TAG counts only with usage of what holds the table
        client.post("/api/catalog/grants", headers=owner_h, json={"fqn": container, "principals": [bob["username"]], "privileges": [privilege]})
    tag_grant = client.post("/api/catalog/grants", headers=owner_h, json={"fqn": "warehouse.disc_check.shared_t", "principals": [bob["username"]], "privileges": ["APPLY TAG"]})
    check("metadata: with APPLY TAG bob can tag the table, and tagging twice is the same tag list",
          tag_grant.status_code == 200 and client.put("/api/discover/tags", headers=b, json={"asset_id": table_id, "tags": ["bob"]}).status_code == 200
          and client.put("/api/discover/tags", headers=b, json={"asset_id": table_id, "tags": ["bob"]}).json()["extra_tags"] == ["bob"], tag_grant.text[:200] + client.put("/api/discover/tags", headers=b, json={"asset_id": table_id, "tags": ["bob"]}).text[:300])
    client.put("/api/discover/tags", headers=owner_h, json={"asset_id": table_id, "tags": []})
    check("metadata: the owner of the table certifies it", client.post("/api/discover/certify", headers=owner_h, json={"asset_id": table_id, "note": "ok"}).status_code == 200)
    again = client.post("/api/discover/certify", headers=owner_h, json={"asset_id": table_id, "note": "ok"})
    check("metadata: certifying again answers 200 and leaves one certification by the same person",
          again.status_code == 200 and client.get(f"/api/discover/asset?asset_id={table_id}", headers=owner_h).json()["certification"]["by"] == owner["username"])
    check("metadata: removing the certification twice answers 409 the second time",
          client.post("/api/discover/uncertify", headers=owner_h, json={"asset_id": table_id, "note": ""}).status_code == 200
          and client.post("/api/discover/uncertify", headers=owner_h, json={"asset_id": table_id, "note": ""}).status_code == 409)

    # ---- favorites and recents
    star = {"fqn": "warehouse.disc_check.shared_t"}
    check("favorites: alice and the owner star the table", client.put("/api/catalog/favorites", headers=owner_h, json=star).status_code == 200
          and client.put("/api/catalog/favorites", headers=owner_h, json=star).status_code == 200)  # twice: idempotent
    fav_owner = [i["fqn"] for i in client.get("/api/catalog/favorites", headers=owner_h).json()]
    check("favorites: the owner's list holds the star, and the migrated old star", "warehouse.disc_check.shared_t" in fav_owner and "warehouse.disc_check.old_star" in fav_owner, str(fav_owner))
    check("favorites: bob sees none of them", client.get("/api/catalog/favorites", headers=b).json() == [])
    check("favorites: the star is shown only to the person who set it",
          client.get(f"/api/discover/asset?asset_id={table_id}", headers=owner_h).json()["favorite"] is True
          and client.get(f"/api/discover/asset?asset_id={table_id}", headers=b).json()["favorite"] is False)
    check("favorites: bob stars it through Discover and the owner's star survives bob removing his",
          client.put("/api/discover/favorite", headers=b, json={"asset_id": table_id, "favorite": True}).json()["favorite"] is True
          and client.put("/api/discover/favorite", headers=b, json={"asset_id": table_id, "favorite": False}).json()["favorite"] is False
          and client.put("/api/discover/favorite", headers=b, json={"asset_id": table_id, "favorite": False}).json()["favorite"] is False
          and client.get(f"/api/discover/asset?asset_id={table_id}", headers=owner_h).json()["favorite"] is True)
    check("favorites: removing a star twice is quiet", client.delete("/api/catalog/favorites?fqn=warehouse.disc_check.shared_t", headers=owner_h).status_code == 200
          and client.delete("/api/catalog/favorites?fqn=warehouse.disc_check.shared_t", headers=owner_h).status_code == 200)
    opened = client.post("/api/catalog/recents", headers=b, json=star)
    check("recents: bob opens the table", opened.status_code == 200, opened.text[:200])
    check("recents: it is in bob's list and not in alice's", "warehouse.disc_check.shared_t" in [i["fqn"] for i in client.get("/api/catalog/recents", headers=b).json()]
          and "warehouse.disc_check.shared_t" not in [i["fqn"] for i in client.get("/api/catalog/recents", headers=a).json()])
    client.post("/api/catalog/recents", headers=owner_h, json=star)
    totals = {r["fqn"]: r["open_count"] for r in catalog_store.open_totals()}
    check("recents: popularity adds everyone's opens", totals.get("warehouse.disc_check.shared_t") == 2, str(totals))
    check("migration: the old shared rows went to the workspace owner once, with their counts",
          totals.get("warehouse.disc_check.old_star") == 7
          and [r["fqn"] for r in catalog_store.recents(owner["username"])].count("warehouse.disc_check.old_star") == 1
          and catalog_store.recents(bob["username"]) != [] and all(r["fqn"] != "warehouse.disc_check.old_star" for r in catalog_store.recents(bob["username"])))
    catalog_store.ensure_schema()
    catalog_store.ensure_schema()
    check("migration: running the store again changes nothing", {r["fqn"]: r["open_count"] for r in catalog_store.open_totals()}.get("warehouse.disc_check.old_star") == 7)
    return 0 if not failures else 1


if __name__ == "__main__":
    code = main()
    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    sys.stdout.flush()
    shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)  # worker threads of the app may outlive the checks
