#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check of Delta Sharing against Databricks behaviour, the Marketplace provider rules, catalog metadata on the SQL path and the Unity Catalog proxy
when nothing is configured. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_catalog_sharing.py

Runs the real app in-process (FastAPI TestClient, API tokens, LAKEHOUSE_AUTH=enabled) against a throwaway LAKEHOUSE_HOME. People: the workspace owner, an administrator
(ada), an Editor (eve), an Analyst (ann) and a Viewer (vic). What it pins (Databricks: opensharing/create-recipient-token, manage-recipients, create-share, grant-access,
manage-provider, marketplace/get-started-consumer, sql-ref-information-schema):

  visibility     a person sees and acts on the shares and recipients they made; an administrator on all (a metastore admin); activity is the owner's, too
  tokens         at most one year, one year by default; a rotation ends the earlier token at once or after existing_token_expire_in_seconds; a recipient holds two tokens at most;
                 revoking a recipient with no working token changes nothing and leaves no second audit row
  identity       a shared name stands for the table that was added: dropped and created again it is not served until it is added again; an insert or overwrite keeps it shared
  privilege      a table is served only while the person who added it still holds SELECT on it (Databricks: the share owner must keep that privilege); a row filter or mask
                 blocks adding it and serving it
  marketplace    a provider is created with catalog.write, and known to the person who added it and to administrators only (Databricks: CREATE PROVIDER, USE PROVIDER); anyone
                 else gets 404 for it, its tables, a preview and an install; refreshing a table the caller may modify still works; an unreachable provider answers 400 or 502
                 with the reason, never 500
  catalog views  SELECT FROM sqlite_master (and sqlite_schema) is refused for a limited person, information_schema lists only what they may see, in both table access modes
  unity catalog  with the server not running, credentials and external locations answer 503 with the reason (administrators only: 403 for everyone else), and an unknown
                 resource such as connections is a plain 404
"""
import atexit
import os
import shutil
import sys
import tempfile
import types
from datetime import datetime
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-catsharing-")
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = "127.0.0.1"  # the unreachable provider below is a closed port on this machine
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd  # noqa: E402
from delta_sharing.protocol import Table  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.lake import uc_server  # noqa: E402
from app.main import app  # noqa: E402
from app.routers import marketplace  # noqa: E402
from app.stores import lake as lake_registry  # noqa: E402
from app.stores import marketplace as market_store  # noqa: E402
from app.stores import policies  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402
from app.stores import sharing as sharing_store  # noqa: E402

failures: list[str] = []
PW_PATH = "/api/sharing/delta"


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def headers_for(p: dict) -> dict[str, str]:
    return {"Authorization": "Bearer " + settings_store.create_token(p["id"], creator=p, comment="catalog sharing check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]}


def person(username: str, role: str) -> tuple[dict[str, str], dict]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    principal = settings_store.create_principal("user", username, username, [role_id], [])
    return headers_for(principal), principal


class World:
    def __init__(self, client: TestClient) -> None:
        self.c = client
        settings_store.update_token_policy({"allow_admin_scopes": True})  # the owner is an administrator: an all-permissions token needs this switch
        self.owner = headers_for(settings_store.owner())
        self.ada, self.ada_p = person("ada@example.com", "Admin")
        self.eve, self.eve_p = person("eve@example.com", "Editor")
        self.ann, self.ann_p = person("ann@example.com", "Analyst")
        self.vic, self.vic_p = person("vic@example.com", "Viewer")
        cat = marketplace.CATALOG
        for fqn, privileges in ((cat, ["USE CATALOG"]), (f"{cat}.main", ["USE SCHEMA", "CREATE TABLE"])):  # what a new workspace gives its members; these people joined after it
            for who in ("eve@example.com", "ann@example.com"):
                r = client.post("/api/catalog/grants", headers=self.owner, json={"fqn": fqn, "principals": [who], "privileges": privileges})
                assert r.status_code == 200, r.text

    def sql(self, who: dict[str, str], statement: str) -> object:
        return self.c.post("/api/sql/execute", headers=who, json={"statement": statement})

    def delta(self, who: dict[str, str], name: str, query: str = "select 1 as id, 'a' as v") -> str:
        r = self.c.post("/api/delta/tables", headers=who, json={"schema_name": "main", "name": name, "query": query})
        assert r.status_code == 201, r.text
        return r.json()["fqn"]

    def read_as(self, token: str, path: str, method: str = "GET", **kw):
        return self.c.request(method, f"{PW_PATH}{path}", headers={"Authorization": f"Bearer {token}"}, **kw)

    def token_of(self, issued: dict) -> str:
        """The bearer token of a recipient just created or rotated: it is sealed, so it comes from opening the activation link, once."""
        r = self.c.get(issued["activation_url"])
        assert r.status_code == 200, r.text
        return r.json()["bearerToken"]


def visibility_checks(w: World) -> None:
    c = w.c
    fqn = w.delta(w.owner, "vis_orders")
    share = c.post("/api/sharing/shares", headers=w.owner, json={"name": "vis_share"}).json()
    mine = c.post("/api/sharing/shares", headers=w.eve, json={"name": "eve_share"}).json()
    issued = c.post("/api/sharing/recipients", headers=w.owner, json={"name": "vis_partner"}).json()
    eve_issued = c.post("/api/sharing/recipients", headers=w.eve, json={"name": "eve_partner"}).json()
    rid, erid = issued["recipient"]["id"], eve_issued["recipient"]["id"]
    check("setup: the owner shares a table", c.post(f"/api/sharing/shares/{share['id']}/tables", headers=w.owner, json={"table": fqn}).status_code == 201)
    names = lambda r: sorted(x["name"] for x in r.json())  # noqa: E731
    check("an Editor lists only the shares they made", names(c.get("/api/sharing/shares", headers=w.eve)) == ["eve_share"])
    check("... and only the recipients they made", names(c.get("/api/sharing/recipients", headers=w.eve)) == ["eve_partner"])
    check("an administrator lists every share and recipient", {"vis_share", "eve_share"} <= set(names(c.get("/api/sharing/shares", headers=w.ada)))
          and {"vis_partner", "eve_partner"} <= set(names(c.get("/api/sharing/recipients", headers=w.ada))))
    check("an Analyst and a Viewer see none of them", names(c.get("/api/sharing/shares", headers=w.ann)) == [] and names(c.get("/api/sharing/recipients", headers=w.vic)) == [])
    check("an Editor cannot open another person's share or recipient (403)", c.get(f"/api/sharing/shares/{share['id']}", headers=w.eve).status_code == 403
          and c.get(f"/api/sharing/recipients/{rid}", headers=w.eve).status_code == 403)
    check("... nor add a table to it, grant it or rotate its token", c.post(f"/api/sharing/shares/{share['id']}/tables", headers=w.eve, json={"table": fqn}).status_code == 403
          and c.put(f"/api/sharing/shares/{share['id']}/recipients/{erid}", headers=w.eve).status_code == 403
          and c.post(f"/api/sharing/recipients/{rid}/token", headers=w.eve).status_code == 403)
    check("granting needs both the share and the recipient to be yours", c.put(f"/api/sharing/shares/{mine['id']}/recipients/{rid}", headers=w.eve).status_code == 403
          and c.put(f"/api/sharing/shares/{mine['id']}/recipients/{erid}", headers=w.eve).status_code == 204)
    check("either owner may end an access, a stranger may not", c.delete(f"/api/sharing/shares/{mine['id']}/recipients/{erid}", headers=w.ann).status_code == 403
          and c.delete(f"/api/sharing/shares/{mine['id']}/recipients/{erid}", headers=w.eve).status_code == 204)
    check("an administrator acts on anyone's share", c.patch(f"/api/sharing/shares/{mine['id']}", headers=w.ada, json={"comment": "reviewed"}).status_code == 200)
    # what a recipient did is for the owner of the recipient and administrators
    c.get(f"{PW_PATH}/shares", headers={"Authorization": f"Bearer {w.token_of(issued)}"})
    c.get(f"{PW_PATH}/shares", headers={"Authorization": f"Bearer {w.token_of(eve_issued)}"})
    seen = lambda who: {x["recipient"] for x in c.get("/api/sharing/activity", headers=who).json()["items"]}  # noqa: E731
    check("activity shows an Editor only their own recipients' requests", seen(w.eve) == {"eve_partner"}, str(seen(w.eve)))
    check("... and an administrator all of them", {"vis_partner", "eve_partner"} <= seen(w.ada))
    check("... and an Analyst none", seen(w.ann) == set())


def token_checks(w: World) -> None:
    c = w.c
    over = c.post("/api/sharing/recipients", headers=w.owner, json={"name": "too_long", "expiry_days": 366})
    check("a token valid for more than a year is refused (422)", over.status_code == 422)
    made = c.post("/api/sharing/recipients", headers=w.owner, json={"name": "year"}).json()
    lifetime = (datetime.fromisoformat(made["expires_at"]) - datetime.fromisoformat(made["recipient"]["created_at"])).days
    check("the default lifetime is one year", made["recipient"]["token_days"] == 365 and lifetime in (364, 365), str(lifetime))
    rid, t0 = made["recipient"]["id"], w.token_of(made)
    check("a rotation of more than a year, none or a negative grace is refused (422)", c.post(f"/api/sharing/recipients/{rid}/token", headers=w.owner, json={"expiry_days": 400}).status_code == 422
          and c.post(f"/api/sharing/recipients/{rid}/token", headers=w.owner, json={"existing_token_expire_in_seconds": -1}).status_code == 422)
    r1 = c.post(f"/api/sharing/recipients/{rid}/token", headers=w.owner, json={"existing_token_expire_in_seconds": 3600})
    t1 = w.token_of(r1.json())
    state = r1.json()["recipient"]["token"]
    check("rotating with a grace period keeps the earlier token working", w.read_as(t0, "/shares").status_code == 200 and w.read_as(t1, "/shares").status_code == 200)
    check("... and reports it with its end", state["rotated"] is not None and state["rotated"]["expires_at"] is not None and state["status"] == "active", str(state))
    again = c.post(f"/api/sharing/recipients/{rid}/token", headers=w.owner, json={"existing_token_expire_in_seconds": 600})
    check("a second rotation with a grace period while a rotated token works is refused (409) and changes nothing",
          again.status_code == 409 and w.read_as(t0, "/shares").status_code == 200 and w.read_as(t1, "/shares").status_code == 200, again.text[:160])
    r2 = c.post(f"/api/sharing/recipients/{rid}/token", headers=w.owner, json={})
    t2 = w.token_of(r2.json())
    check("a rotation with no grace ends every earlier token at once", w.read_as(t0, "/shares").status_code == 401 and w.read_as(t1, "/shares").status_code == 401
          and w.read_as(t2, "/shares").status_code == 200 and r2.json()["recipient"]["token"]["rotated"] is None)
    ended = [r for r in settings_store.iter_audit(action="sharing.token.rotate") if r["target_id"] == rid]
    check("the audit trail records how long the earlier token kept working", any('"previous_token_expires_in_seconds": 3600' in (r["details"] or "") or "'previous_token_expires_in_seconds': 3600" in str(r["details"]) for r in ended))
    codes = [c.delete(f"/api/sharing/recipients/{rid}/token", headers=w.owner).status_code for _ in range(2)]
    check("revoking the token twice is 204 twice", codes == [204, 204])
    check("... and is audited once", len([r for r in settings_store.iter_audit(action="sharing.token.revoke") if r["target_id"] == rid]) == 1)
    check("a revoked token answers 401", w.read_as(t2, "/shares").status_code == 401)
    expiring = w.token_of(c.post(f"/api/sharing/recipients/{rid}/token", headers=w.owner).json())
    with sharing_store._db() as conn:
        conn.execute("update tokens set expires_at = '2020-01-01T00:00:00+00:00' where hash = ?", (sharing_store.hash_token(expiring),))
    expired = w.read_as(expiring, "/shares")
    check("an expired token answers 401 with the reason", expired.status_code == 401 and "expired" in expired.text.lower(), expired.text[:120])
    check("rotating after expiry issues a working token", w.read_as(w.token_of(c.post(f"/api/sharing/recipients/{rid}/token", headers=w.owner).json()), "/shares").status_code == 200)


def identity_checks(w: World) -> None:
    c = w.c
    fqn = w.delta(w.eve, "eve_orders")
    share = c.post("/api/sharing/shares", headers=w.eve, json={"name": "identity_share"}).json()
    issued = c.post("/api/sharing/recipients", headers=w.eve, json={"name": "identity_partner"}).json()
    token = w.token_of(issued)
    c.put(f"/api/sharing/shares/{share['id']}/recipients/{issued['recipient']['id']}", headers=w.eve)
    added = c.post(f"/api/sharing/shares/{share['id']}/tables", headers=w.eve, json={"table": fqn, "history": True})
    check("an Editor shares the table they own", added.status_code == 201, added.text[:160])
    version = lambda: w.read_as(token, "/shares/identity_share/schemas/main/tables/eve_orders/version")  # noqa: E731
    check("the recipient reads it", version().status_code == 200)
    check("... an insert keeps it shared", w.sql(w.eve, f"insert into {fqn} values (2, 'b')").status_code == 200 and version().status_code == 200)
    check("... so does replacing its contents", w.sql(w.eve, f"create or replace table {fqn} using delta as select 3 as id, 'c' as v").status_code == 200 and version().status_code == 200)

    w.sql(w.eve, f"drop table {fqn}")
    w.delta(w.eve, "eve_orders", "select 9 as id, 'other' as secret")
    gone = version()
    check("a table dropped and created again under the same name is not served (404)", gone.status_code == 404 and "created again" in gone.text, gone.text[:160])
    check("... nor its data or metadata", w.read_as(token, "/shares/identity_share/schemas/main/tables/eve_orders/query", "POST", json={}).status_code == 404
          and w.read_as(token, "/shares/identity_share/schemas/main/tables/eve_orders/metadata").status_code == 404)
    view = c.get(f"/api/sharing/shares/{share['id']}", headers=w.eve).json()["tables"][0]
    check("the share page says why", view["available"] is False and "created again" in (view["error"] or ""))
    c.delete(f"/api/sharing/shares/{share['id']}/tables/{view['id']}", headers=w.eve)
    check("adding it again shares the new table", c.post(f"/api/sharing/shares/{share['id']}/tables", headers=w.eve, json={"table": fqn}).status_code == 201 and version().status_code == 200)

    # a row that predates the binding is bound to the first table served
    row = sharing_store.share_tables(share["id"])[0]
    with sharing_store._db() as conn:
        conn.execute("update share_tables set table_uid = null where id = ?", (row["id"],))
    version()
    check("a shared table made before tables were bound is bound when first served", sharing_store.share_tables(share["id"])[0]["table_uid"] is not None)

    # the person who added it must keep SELECT
    w.c.put("/api/catalog/owner", headers=w.owner, json={"fqn": fqn, "owner": "ann@example.com"})
    lost = version()
    check("a table is not served once the person who added it has lost SELECT (403)", lost.status_code == 403 and "no longer has SELECT" in lost.text, lost.text[:160])
    check("... for data and files too", w.read_as(token, "/shares/identity_share/schemas/main/tables/eve_orders/query", "POST", json={}).status_code == 403)
    page = c.get(f"/api/sharing/shares/{share['id']}", headers=w.ada).json()["tables"][0]  # the Editor can no longer see the table, so the page leaves it out for them
    check("... and the share page says why", page["available"] is False and "no longer has SELECT" in (page["error"] or ""), str(page))
    w.c.put("/api/catalog/owner", headers=w.owner, json={"fqn": fqn, "owner": "eve@example.com"})
    check("giving the table back serves it again", version().status_code == 200)
    settings_store.update_principal(w.eve_p["id"], "user", None, False, None, None)
    check("an adder whose account is deactivated cannot be judged: the table stays served until an administrator removes it", version().status_code == 200)
    settings_store.update_principal(w.eve_p["id"], "user", None, True, None, None)

    # row filters and masks
    flt = w.delta(w.owner, "filtered_orders")
    everyone = {"mode": "everyone_except", "groups": [], "roles": [], "users": [], "admins_exempt": False}  # a policy for every person, administrators too
    first = policies.save_row_filter(None, "cs_filter", flt, "id > 0", "", everyone, True, "check")
    owner_share = c.post("/api/sharing/shares", headers=w.owner, json={"name": "filtered_share"}).json()
    blocked = c.post(f"/api/sharing/shares/{owner_share['id']}/tables", headers=w.owner, json={"table": flt})
    check("a table with a row filter cannot be added to a share (400)", blocked.status_code == 400 and "row filter" in blocked.text, blocked.text[:160])
    plain = w.delta(w.owner, "later_filtered")
    c.post(f"/api/sharing/shares/{owner_share['id']}/tables", headers=w.owner, json={"table": plain})
    rec = c.post("/api/sharing/recipients", headers=w.owner, json={"name": "filtered_partner"}).json()
    c.put(f"/api/sharing/shares/{owner_share['id']}/recipients/{rec['recipient']['id']}", headers=w.owner)
    rec_token = w.token_of(rec)
    ok = w.read_as(rec_token, "/shares/filtered_share/schemas/main/tables/later_filtered/version").status_code
    later = policies.save_row_filter(None, "cs_later", plain, "id > 0", "", everyone, True, "check")
    after = w.read_as(rec_token, "/shares/filtered_share/schemas/main/tables/later_filtered/version").status_code
    policies.delete_row_filter(first["id"])
    policies.delete_row_filter(later["id"])
    check("a filter added after sharing stops the table being served (403)", ok == 200 and after == 403, f"{ok} {after}")


def marketplace_checks(w: World) -> None:
    c = w.c
    profile = {"shareCredentialsVersion": 1, "endpoint": "http://127.0.0.1:9/delta-sharing/", "bearerToken": "token-for-the-check"}
    pid = market_store.new_provider_id()
    market_store.write_profile(pid, profile)
    market_store.add_provider(pid, "eve provider", profile["endpoint"], "bearer_token", None, "eve@example.com")
    legacy = market_store.new_provider_id()
    market_store.write_profile(legacy, profile)
    market_store.add_provider(legacy, "legacy provider", profile["endpoint"], "bearer_token", None, None)
    names = lambda who: sorted(x["name"] for x in c.get("/api/marketplace/providers", headers=who).json()["items"])  # noqa: E731
    check("the person who added a provider sees it, and nothing else", names(w.eve) == ["eve provider"], str(names(w.eve)))
    check("an administrator sees every provider, also one made before creators were recorded", names(w.ada) == ["eve provider", "legacy provider"])
    check("an Analyst and a Viewer see none", names(w.ann) == [] and names(w.vic) == [])
    for who, label in ((w.ann, "an Analyst"), (w.vic, "a Viewer")):
        check(f"{label} cannot browse, preview or install from it (404, not a leak)", c.get(f"/api/marketplace/providers/{pid}/tables", headers=who).status_code == 404
              and c.get(f"/api/marketplace/providers/{pid}/table", headers=who, params={"share": "s", "schema": "sc", "table": "t"}).status_code == 404
              and c.post(f"/api/marketplace/providers/{pid}/install", headers=who, json={"share": "s", "schema": "sc", "table": "t", "target_schema": "main", "target_table": "x"}).status_code in (403, 404))
    add = lambda who: c.post("/api/marketplace/providers", headers=who, json={"name": "new", "profile": {**profile, "bearerToken": "another-token-for-the-check"}})  # noqa: E731
    check("adding a provider needs catalog.write: an Analyst and a Viewer are refused (403)", add(w.ann).status_code == 403 and add(w.vic).status_code == 403)
    unreachable = add(w.eve)
    check("... an unreachable provider is refused with the reason, not a 500 (400)", unreachable.status_code == 400 and "Could not reach" in unreachable.text, unreachable.text[:200])
    check("... and nothing is stored", names(w.eve) == ["eve provider"])
    listing = c.get(f"/api/marketplace/providers/{pid}/tables", headers=w.eve)
    check("browsing a provider that cannot be reached answers 502 with the reason", listing.status_code == 502 and "Could not reach" in listing.text, listing.text[:200])
    check("the demo provider needs catalog.write too", c.post("/api/marketplace/providers/demo", headers=w.ann).status_code == 403)
    check("only the person who added a provider or an administrator removes it", c.delete(f"/api/marketplace/providers/{pid}", headers=w.ann).status_code == 403)

    # refresh of a table the caller may modify does not need to know the provider
    original = marketplace._stage_share
    marketplace._stage_share = lambda *a, **k: (pd.DataFrame({"id": [1, 2], "label": ["x", "y"]}).to_parquet(a[-1]), 2)[1]  # type: ignore[assignment]
    try:
        schema = "mk_schema"
        c.post("/api/catalog/grants", headers=w.owner, json={"fqn": marketplace.CATALOG, "principals": ["eve@example.com"], "privileges": ["CREATE SCHEMA"]})
        made = c.post(f"/api/marketplace/providers/{pid}/install", headers=w.eve, json={"share": "s", "schema": "sc", "table": "t", "target_schema": schema, "target_table": "t"})
        check("the person who added the provider installs a table from it", made.status_code == 200, made.text[:200])
        local = f"{marketplace.CATALOG}.{schema}.t"
        for fqn, privileges in ((f"{marketplace.CATALOG}.{schema}", ["USE SCHEMA", "CREATE TABLE"]), (local, ["SELECT", "MODIFY"])):
            c.post("/api/catalog/grants", headers=w.eve, json={"fqn": fqn, "principals": ["ann@example.com"], "privileges": privileges})
        another = c.post(f"/api/marketplace/providers/{pid}/install", headers=w.ann, json={"share": "s", "schema": "sc", "table": "t", "target_schema": schema, "target_table": "t2"})
        check("someone who may create the table but does not know the provider gets 404 for it", another.status_code == 404, f"{another.status_code} {another.text[:120]}")
        install_id = made.json()["id"]
        refreshed = [c.post(f"/api/marketplace/installed/{install_id}/refresh", headers=w.ann).status_code for _ in range(2)]
        check("refreshing a table they may modify works for them, twice", refreshed == [200, 200], str(refreshed))
        check("... and not for a Viewer", c.post(f"/api/marketplace/installed/{install_id}/refresh", headers=w.vic).status_code == 403)
        check("an open dataset stays available to anyone who may create the table", c.get("/api/marketplace/datasets", headers=w.vic).status_code == 200)
    finally:
        marketplace._stage_share = original  # type: ignore[assignment]
    # a provider that was removed cannot be refreshed, and its stored profile (the token) is gone
    check("removing a provider deletes its profile file", c.delete(f"/api/marketplace/providers/{pid}", headers=w.eve).status_code == 200 and not market_store.profile_path(pid).exists())
    check("... and a refresh of what came from it is a clear 409", c.post(f"/api/marketplace/installed/{install_id}/refresh", headers=w.eve).status_code == 409)
    c.delete(f"/api/marketplace/providers/{legacy}", headers=w.ada)


def catalog_view_checks(w: World) -> None:
    c = w.c
    for mode in ("grants", "open"):
        check(f"[{mode}] switch table access mode", c.put("/api/rbac/data-access", headers=w.owner, json={"mode": mode}).status_code == 200)
        secret = w.delta(w.owner, f"cv_secret_{mode}", "select 1 as id")
        c.post("/api/catalog/grants", headers=w.owner, json={"fqn": secret, "principals": ["eve@example.com"], "privileges": ["SELECT"]})
        name = secret.rsplit(".", 1)[1]
        for statement in ("select name from sqlite_master", "select sql from sqlite_schema", "select * from main.sqlite_master", "select * from sqlite_temp_master"):
            r = w.sql(w.ann, statement)
            check(f"[{mode}] an Analyst is refused `{statement}` (403)", r.status_code == 403 and name not in r.text, f"{r.status_code} {r.text[:120]}")
        listed = w.sql(w.ann, "select table_name from information_schema.tables")
        check(f"[{mode}] information_schema.tables does not list a table the Analyst may not see", listed.status_code == 200 and name not in str(listed.json()["rows"]), str(listed.json()))
        cols = w.sql(w.ann, "select table_name from information_schema.columns")
        check(f"[{mode}] ... nor information_schema.columns", cols.status_code == 200 and name not in str(cols.json()["rows"]))
        shown = w.sql(w.ann, "show all tables")
        check(f"[{mode}] ... nor SHOW ALL TABLES", shown.status_code == 200 and name not in str(shown.json()["rows"]))
        seen = w.sql(w.eve, "select table_name from information_schema.tables")
        check(f"[{mode}] a person with SELECT on it sees it", name in str(seen.json()["rows"]))
        admin_seen = w.sql(w.ada, "select name from sqlite_master")
        check(f"[{mode}] an administrator is never limited", admin_seen.status_code == 200 and name in str(admin_seen.json()["rows"]))
    # a limited person opening the catalog explorer must not de-register Delta tables they cannot see
    hidden = w.delta(w.owner, "cv_hidden", "select 1 as id")
    c.put("/api/rbac/data-access", headers=w.owner, json={"mode": "grants"})
    before = {t["name"] for t in lake_registry.all_tables()}
    c.get("/api/catalog/tree", headers=w.ann)
    after = {t["name"] for t in lake_registry.all_tables()}
    check("a person who cannot see a Delta table opening the catalog tree does not de-register it", "cv_hidden" in before and "cv_hidden" in after, f"{hidden} {sorted(before - after)}")


def unity_catalog_checks(w: World) -> None:
    c = w.c
    real = uc_server.target
    uc_server.target = lambda: types.SimpleNamespace(api="http://127.0.0.1:1/api/2.1/unity-catalog", metastore=None)  # type: ignore[assignment]
    try:
        for resource in ("credentials", "external-locations"):
            r = c.get(f"/api/uc/{resource}", headers=w.owner)
            check(f"/api/uc/{resource} with no server running answers 503 and says how to start it", r.status_code == 503 and "not running" in r.text, f"{r.status_code} {r.text[:160]}")
            check(f"/api/uc/{resource} is for administrators: an Editor and an Analyst get 403", c.get(f"/api/uc/{resource}", headers=w.eve).status_code == 403
                  and c.get(f"/api/uc/{resource}", headers=w.ann).status_code == 403)
        check("creating an external location with no server running is a 503, not a crash",
              c.post("/api/uc/external-locations", headers=w.owner, json={"name": "x", "url": "s3://bucket/path", "credential_name": "c"}).status_code == 503)
        check("Lakehouse Federation connections are not offered: an unknown resource is a plain 404", c.get("/api/uc/connections", headers=w.owner).status_code == 404)
    finally:
        uc_server.target = real  # type: ignore[assignment]
    check("the server status never needs the server", c.get("/api/uc/status", headers=w.eve).status_code == 200)
    tables = c.get("/api/sharing/tables", headers=w.owner)
    check("the list of shareable tables works while the Unity Catalog server is stopped", tables.status_code == 200)


def main() -> int:
    client = TestClient(app)
    w = World(client)
    for section in (visibility_checks, token_checks, identity_checks, marketplace_checks, catalog_view_checks, unity_catalog_checks):
        print(f"\n== {section.__name__}")
        section(w)
    return 1 if failures else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
    print("\nFAILED: " + ", ".join(failures) if failures else "\nall checks passed")
    sys.exit(code)
