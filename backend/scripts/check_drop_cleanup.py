#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check that dropping an object takes its owner, grants, tags, masks, row filters and the rest with it, and that replacing one does not. Exits non-zero when any
check fails.

    cd backend && uv run python scripts/check_drop_cleanup.py

Reuses the throwaway LAKEHOUSE_HOME, sign-in and people of `check_write_paths.py` (imported, not run). Person A creates a table through SQL, grants B SELECT, tags, comments,
stars, masks and files it (row filter, glossary term, Discover certification, contract, maintenance policy); then:

  drop          A drops it with SQL: nothing about it is left, one `catalog.drop.cleanup` audit row carries the counts, B can no longer read a table of that name, and C, who creates
                the name afterwards, owns it with no grant, tag, mask, filter or comment from before
  rules         DROP IF EXISTS of a missing object changes nothing (a planted grant on the name stays, no audit row), a person without MANAGE is refused and nothing is removed,
                a person who holds MANAGE may drop (allowed, cleaned), the same drop twice cleans once, a failed DROP cleans nothing, a view and a schema with its tables are cleaned
  replace       the paths that drop and recreate keep owner and grants: CREATE OR REPLACE TABLE, Visual Data Prep over an existing output, a DROP inside `keeping_metadata()`,
                a script that drops and creates the name in one call, a drop on the raw engine (ingestion, dbt and Marketplace use it)
  routes        the catalog API's drops (table, schema, volume) use the same cleanup
"""
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_write_paths as wp  # noqa: E402  (sets up the throwaway home and the app)
from app.engines import get_engine  # noqa: E402
from app.governance import drop_cleanup  # noqa: E402
from app.stores import catalog as catalog_store  # noqa: E402
from app.stores import contracts as contracts_store  # noqa: E402
from app.stores import discover as discover_store  # noqa: E402
from app.stores import kg as kg_store  # noqa: E402
from app.stores import maintenance as maintenance_store  # noqa: E402
from app.stores import policies as policies_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

check = wp.check
S1, S2 = "dc_main", "dc_cascade"
COND = {"mode": "apply_to", "users": ["dc_b@example.com"], "groups": [], "roles": [], "admins_exempt": True}


def under(fqn: str) -> str:
    return f"(lower(fqn) = '{fqn}' or lower(fqn) like '{fqn}.%' or lower(fqn) like '{fqn}#%')"


def left(fqn: str) -> dict[str, int]:
    """Everything still stored about `fqn` and what is beneath it, per kind (empty when nothing is)."""
    f = fqn.lower()
    out = {t: len(catalog_store._rows(f"select 1 from {t} where {under(f)}")) for t in ("owners", "grants", "tags", "comments", "favorites", "recents")}
    out["masks_filters"] = len([m for m in policies_store.list_column_masks() if m["fqn"].lower().startswith(f)]) + len([r for r in policies_store.list_row_filters() if r["fqn"].lower().startswith(f)])
    out["contracts"] = len([c for c in contracts_store.list_contracts() if c["fqn"].lower().startswith(f)])
    out["maintenance"] = len([p for p in maintenance_store.all_policies() if p["fqn"].lower().startswith(f)])
    out["glossary"] = len([x for x in kg_store.all_links() if x["asset_id"].lower().split(":", 1)[-1].startswith(f)])
    certified = discover_store.get_asset(f"table:{f}")
    out["certified"] = int(bool(certified and certified.get("certified")))
    return {k: v for k, v in out.items() if v}


def cleanup_rows(fqn: str) -> list[dict[str, Any]]:
    return [r for r in settings_store.query_audit(None, "catalog.drop.cleanup", None, 500, 0)["items"] if r["target_name"] == fqn.lower()]


def owner(fqn: str) -> str | None:
    rows = catalog_store._rows("select owner from owners where lower(fqn) = ?", (fqn.lower(),))
    return rows[0]["owner"] if rows else None


def seed(st: wp.Stack, who: wp.Person, fqn: str, readers: list[wp.Person]) -> None:
    """Metadata of every kind on `fqn`, put there the way a person would (API where there is one)."""
    for reader in readers:
        r = who.call("POST", "/api/catalog/grants", json={"fqn": fqn, "principals": [reader.name], "privileges": ["SELECT"]})
        assert r.status_code == 200, r.text
    wp.data_admin.add_usage_grants(catalog_store.all_grants(), catalog_store.add_grants)  # a grant works with USE CATALOG and USE SCHEMA above it
    wp.data_access.invalidate()
    assert who.call("PUT", "/api/catalog/tags", json={"fqn": fqn, "tags": [{"key": "pii", "value": "yes"}]}).status_code == 200
    assert who.call("PUT", "/api/catalog/comment", json={"fqn": fqn, "text": "owned by the first person"}).status_code == 200
    assert who.call("PUT", "/api/catalog/favorites", json={"fqn": fqn}).status_code == 200
    catalog_store.touch_recent(fqn, "table", who.name)
    r = st.owner.call("POST", "/api/policies/data/column-masks", json={"name": f"dc-mask-{fqn}", "fqn": fqn, "column": "note", "mask": {"kind": "redact", "text": "MASKED"}, "condition": COND})
    assert r.status_code in (200, 201), r.text
    r = st.owner.call("POST", "/api/policies/data/row-filters", json={"name": f"dc-filter-{fqn}", "fqn": fqn, "predicate": "id = 1", "condition": COND})
    assert r.status_code in (200, 201), r.text
    term = kg_store.create_term(name=f"term {fqn} {len(kg_store.list_terms())}", definition="d", synonyms=[], owner="x", status="draft", parent_id=None, actor=who.name)
    kg_store.link_term(term["id"], [f"table:{fqn}"], who.name)
    discover_store.certify(f"table:{fqn}", who.name, "good")
    content = {"description": "", "owner": who.name, "status": "draft", "schedule": None, "timezone": "UTC", "allow_additional": True, "columns": [], "expectations": [],
              "freshness_sla": None, "consumers_manual": []}
    contracts_store.create("duckdb", fqn, content, [], who.name, [], 1, None)
    maintenance_store.put_policy(fqn, engine="duckdb", owner=who.name, optimize={}, vacuum={}, checkpoint={}, notify_on_failure=False, notify_on_success=False, vacuum_epoch=0,
                                 next_at={}, now=1, actor=who.name)


def seeded(fqn: str) -> bool:
    got = left(fqn)
    return all(k in got for k in ("owners", "grants", "tags", "comments", "favorites", "recents", "masks_filters", "contracts", "maintenance", "glossary"))


def main_checks(st: wp.Stack) -> None:
    cat = st.cat
    a, b, c = wp.Person("dc_a@example.com", "Data Engineer"), wp.Person("dc_b@example.com", "Analyst"), wp.Person("dc_c@example.com", "Data Engineer")
    d = wp.Person("dc_d@example.com", "Data Engineer")
    st.fixtures("grants")
    assert st.owner.sql(f"create schema if not exists {cat}.{S1}").status_code == 200
    for who in (a, c, d):
        st.grant(f"{cat}.{S1}", who, "CREATE TABLE")
    t1 = f"{cat}.{S1}.t1"

    # ---- drop: the next object of the name starts clean
    r = a.sql(f"create table {t1} as select 1 as id, 'x' as note")
    check("A creates a table with SQL and owns it", r.status_code == 200 and owner(t1) == a.name, r.text[:160])
    seed(st, a, t1, [b])
    check("B reads it once A grants SELECT", b.sql(f"select count(*) from {t1}").status_code == 200)
    check("every kind of metadata is stored on it", seeded(t1), str(left(t1)))
    r = a.sql(f"drop table {t1}")
    check("A drops it with SQL", r.status_code == 200, r.text[:160])
    check("no owner, grant, tag, comment, star, recent, mask, filter, contract, maintenance policy, glossary link or certification is left", not left(t1), str(left(t1)))
    rows = cleanup_rows(t1)
    counts = (rows[0]["details"] or {}).get("removed", {}) if rows else {}
    check("one catalog.drop.cleanup audit row carries the counts", len(rows) == 1 and counts.get("owners") == 1 and counts.get("grants", 0) >= 1 and counts.get("masks_and_filters") == 2
          and counts.get("glossary_links") == 1 and counts.get("contracts") == 1 and rows[0]["actor"] == a.name, str(rows))
    check("... and the actor is the person who dropped it", rows[0]["actor"] == a.name if rows else False)
    r = c.sql(f"create table {t1} as select 1 as id, 'y' as note")
    check("C creates the same name", r.status_code == 200, r.text[:160])
    check("C owns it", owner(t1) == c.name, str(owner(t1)))
    check("B has no access to C's table", b.sql(f"select * from {t1}").status_code == 403)
    check("... C's table carries no tag, mask, filter, comment, star, glossary link, certification or contract of A's", left(t1) == {"owners": 1}, str(left(t1)))
    r = b.sql(f"select note from {t1}")
    check("... and nothing of A's grants reaches it (B refused again after C's own grant to nobody)", r.status_code == 403)

    # ---- rules
    ghost = f"{cat}.{S1}.ghost"
    catalog_store.add_grants(ghost, b.name, ["SELECT"])
    r = st.owner.sql(f"drop table if exists {ghost}")
    check("DROP IF EXISTS of a missing object is a no-op: 200", r.status_code == 200, r.text[:160])
    check("... it removes nothing (a grant planted on the name stays) and writes no cleanup row", left(ghost) == {"grants": 1} and not cleanup_rows(ghost), str(left(ghost)))
    catalog_store.remove_grant(ghost, b.name, "SELECT")
    r = st.owner.sql(f"drop table {ghost}")
    check("DROP of a missing object without IF EXISTS fails and cleans nothing", r.status_code in (400, 404) and not cleanup_rows(ghost), r.text[:160])

    before = left(t1)
    r = a.sql(f"drop table {t1}")
    check("a person without MANAGE cannot drop C's table", r.status_code == 403, f"{r.status_code} {r.text[:160]}")
    check("... and its owner is still C", owner(t1) == c.name and left(t1) == before)
    r = a.sql(f"drop table if exists {t1}")
    check("... also with IF EXISTS", r.status_code == 403 and owner(t1) == c.name, f"{r.status_code} {r.text[:160]}")

    seed(st, c, t1, [b])
    r = c.call("POST", "/api/catalog/grants", json={"fqn": t1, "principals": [d.name], "privileges": ["MANAGE"]})
    check("C grants D MANAGE", r.status_code == 200, r.text[:160])
    r = d.sql(f"drop table {t1}")
    check("a person who holds MANAGE may drop it", r.status_code == 200, f"{r.status_code} {r.text[:160]}")
    check("... and the cleanup ran as D's drop of C's table", not left(t1) and len(cleanup_rows(t1)) == 2, str(left(t1)))
    again = st.owner.sql(f"drop table if exists {t1}")  # D lost its MANAGE with the table
    check("the same drop again is a no-op (IF EXISTS): 200, one more row is not written", again.status_code == 200 and len(cleanup_rows(t1)) == 2, again.text[:160])
    again = st.owner.sql(f"drop table {t1}")
    check("... and without IF EXISTS it fails like any missing table", again.status_code in (400, 404) and len(cleanup_rows(t1)) == 2, again.text[:160])

    # a view, with its own grant
    v = f"{cat}.{S1}.v1"
    assert a.sql(f"create view {v} as select 1 as id").status_code == 200
    a.call("POST", "/api/catalog/grants", json={"fqn": v, "principals": [b.name], "privileges": ["SELECT"]})
    check("a view carries an owner and a grant", left(v).get("owners") == 1 and left(v).get("grants") == 1, str(left(v)))
    check("DROP VIEW cleans them", a.sql(f"drop view {v}").status_code == 200 and not left(v), str(left(v)))

    # a drop that fails changes nothing
    assert a.sql(f"create table {cat}.{S1}.t2 as select 1 as id").status_code == 200
    a.call("POST", "/api/catalog/grants", json={"fqn": f"{cat}.{S1}.t2", "principals": [b.name], "privileges": ["SELECT"]})
    r = a.sql(f"drop view {cat}.{S1}.t2")
    check("DROP VIEW on a table fails, and the table keeps owner and grant", r.status_code in (400, 404, 409) and left(f"{cat}.{S1}.t2").get("grants") == 1, f"{r.status_code} {r.text[:160]}")
    t2 = f"{cat}.{S1}.t2"
    r = a.sql(f"begin; drop table {t2}; rollback")
    check("a drop that is rolled back changes nothing", left(t2).get("grants") == 1 and owner(t2) == a.name, f"{r.status_code} {r.text[:160]}")

    # ---- schema drop cascades
    assert st.owner.sql(f"create schema {cat}.{S2}").status_code == 200
    for who in (a, c):
        st.grant(f"{cat}.{S2}", who, "CREATE TABLE")
    s2 = f"{cat}.{S2}"
    for name in ("ta", "tb"):
        assert a.sql(f"create table {s2}.{name} as select 1 as id, 'x' as note").status_code == 200
        seed(st, a, f"{s2}.{name}", [b])
    st.grant(s2, b, "SELECT")
    check("a schema and its tables carry grants, tags and an owner", all(seeded(f"{s2}.{n}") for n in ("ta", "tb")) and "grants" in left(s2))
    r = st.owner.sql(f"drop schema {s2} cascade")
    check("DROP SCHEMA ... CASCADE succeeds", r.status_code == 200, r.text[:160])
    check("... and nothing is left under the schema or of the schema itself", not left(s2), str(left(s2)))
    rows = cleanup_rows(s2)
    check("... the schema's own row counts its grant and owner, and the tables got their own rows", len(rows) == 1 and (rows[0]["details"] or {}).get("removed", {}).get("grants", 0) >= 1, str(rows))
    assert st.owner.sql(f"create schema {s2}").status_code == 200
    st.grant(s2, c, "CREATE TABLE")
    assert c.sql(f"create table {s2}.ta as select 1 as id, 'y' as note").status_code == 200
    check("a schema and table recreated by C start clean", left(f"{s2}.ta") == {"owners": 1} and owner(f"{s2}.ta") == c.name and b.sql(f"select * from {s2}.ta").status_code == 403, str(left(f"{s2}.ta")))
    st.owner.sql(f"drop schema {s2} cascade")

    # ---- replace paths keep owner and grants
    t3 = f"{cat}.{S1}.t3"
    assert a.sql(f"create table {t3} as select 1 as id, 'x' as note").status_code == 200
    a.call("POST", "/api/catalog/grants", json={"fqn": t3, "principals": [b.name], "privileges": ["SELECT"]})
    a.call("PUT", "/api/catalog/tags", json={"fqn": t3, "tags": [{"key": "keep", "value": "me"}]})

    def kept(label: str) -> None:
        got = left(t3)
        check(f"replace: {label} keeps owner, grant and tag", owner(t3) == a.name and got.get("grants") == 1 and got.get("tags") == 1 and b.sql(f"select count(*) from {t3}").status_code == 200, str(got))
        check(f"replace: {label} writes no cleanup row", not cleanup_rows(t3))

    r = a.sql(f"create or replace table {t3} as select 2 as id, 'y' as note")
    check("CREATE OR REPLACE TABLE by the owner", r.status_code == 200, r.text[:160])
    kept("CREATE OR REPLACE TABLE")
    r = a.sql(f"begin; drop table {t3}; create table {t3} as select 3 as id, 'z' as note; commit")
    check("a script that drops and creates the name", r.status_code == 200, r.text[:160])
    kept("a script that drops and creates the name")
    from app.governance import context as governance
    with governance.as_principal(a.principal), drop_cleanup.keeping_metadata():
        get_engine("duckdb").execute(f"drop table {t3}")
    get_engine("duckdb").execute(f"create table {t3} as select 4 as id, 'w' as note")  # recreated: the object exists again
    check("a DROP run under keeping_metadata() leaves owner, grants and tags in place", owner(t3) == a.name and left(t3).get("grants") == 1 and left(t3).get("tags") == 1, str(left(t3)))
    with governance.as_principal(a.principal):
        get_engine("duckdb").execute(f"drop table {t3}")
    check("... and the same DROP outside the block cleans (the block is what keeps it)", not left(t3), str(left(t3)))

    t4 = f"{cat}.{S1}.t4"
    assert a.sql(f"create table {t4} as select 1 as id, 'x' as note").status_code == 200
    a.call("POST", "/api/catalog/grants", json={"fqn": t4, "principals": [b.name], "privileges": ["SELECT"]})
    get_engine("duckdb").inner.execute(f"drop table {t4}")
    get_engine("duckdb").inner.execute(f"create table {t4} as select 5 as id, 'v' as note")
    check("replace: a drop and create on the raw engine (ingestion, dbt, Marketplace installs) keeps owner and grant", owner(t4) == a.name and left(t4).get("grants") == 1, str(left(t4)))

    src = f"{cat}.{S1}.prep_src"
    assert a.sql(f"create table {src} as select 1 as id").status_code == 200
    out = f"{cat}.{S1}.prep_out"
    body = {"engine": "duckdb", "node_id": "o", "graph": {"nodes": [{"id": "s", "type": "source", "config": {"schema": S1, "table": "prep_src"}},
                                                                  {"id": "o", "type": "output", "config": {"schema": S1, "table": "prep_out", "materialization": "table"}}],
                                                       "edges": [{"source": "s", "target": "o"}]}}
    r = a.call("POST", "/api/prep/save", json=body)
    check("Visual Data Prep saves a new output", r.status_code == 200 and owner(out) == a.name, f"{r.status_code} {r.text[:200]}")
    a.call("POST", "/api/catalog/grants", json={"fqn": out, "principals": [b.name], "privileges": ["SELECT"]})
    r = a.call("POST", "/api/prep/save", json=body)
    check("... saves it again over the existing table", r.status_code == 200, f"{r.status_code} {r.text[:200]}")
    check("replace: Visual Data Prep keeps owner and grant on the table it replaced", owner(out) == a.name and left(out).get("grants") == 1 and not cleanup_rows(out), str(left(out)))

    # ---- the catalog API's drops
    t5 = f"{cat}.{S1}.t5"
    assert a.sql(f"create table {t5} as select 1 as id").status_code == 200
    a.call("POST", "/api/catalog/grants", json={"fqn": t5, "principals": [b.name], "privileges": ["SELECT"]})
    r = a.call("DELETE", f"/api/catalog/tables/{cat}/{S1}/t5")
    check("DELETE /api/catalog/tables cleans through the same function", r.status_code == 200 and not left(t5) and len(cleanup_rows(t5)) == 1, f"{r.status_code} {left(t5)}")
    st.grant(f"{cat}.{S1}", a, "CREATE VOLUME")
    r = a.call("POST", "/api/catalog/volumes", json={"catalog": cat, "schema_name": S1, "name": "dc_vol"})
    vol = f"{cat}.{S1}.dc_vol"
    a.call("POST", "/api/catalog/grants", json={"fqn": vol, "principals": [b.name], "privileges": ["READ VOLUME"]})
    check("a volume carries an owner and a grant", r.status_code in (200, 201) and left(vol).get("grants") == 1 and left(vol).get("owners") == 1, f"{r.status_code} {left(vol)}")
    r = a.call("DELETE", f"/api/catalog/volumes/{cat}/{S1}/dc_vol")
    check("DELETE /api/catalog/volumes cleans them", r.status_code == 200 and not left(vol) and len(cleanup_rows(vol)) == 1, f"{r.status_code} {left(vol)}")
    s3 = f"{cat}.dc_api"
    assert st.owner.call("POST", "/api/catalog/schemas", json={"catalog": cat, "name": "dc_api"}).status_code == 200
    catalog_store.add_grants(s3, b.name, ["USE SCHEMA"])
    check("DELETE /api/catalog/schemas cleans the schema's grants and owner", st.owner.call("DELETE", f"/api/catalog/schemas/{cat}/dc_api").status_code == 200 and not left(s3), str(left(s3)))
    # the function itself: a catalog name takes everything beneath it
    catalog_store.set_owner_if_new("dc_cat.s.t", "x")
    catalog_store.add_grants("dc_cat.s.t", b.name, ["SELECT"])
    catalog_store.add_grants("dc_cat", b.name, ["USE CATALOG"])
    counts = drop_cleanup.cleanup("dc_cat", "catalog", "tester")
    check("cleanup of a catalog name removes what is beneath it and returns the counts", not left("dc_cat") and counts.get("grants") == 2 and counts.get("owners") == 1, f"{counts} {left('dc_cat')}")
    check("... a second call removes nothing and writes no second audit row", drop_cleanup.cleanup("dc_cat", "catalog", "tester") == {} and len(cleanup_rows("dc_cat")) == 1)


def main() -> int:
    main_checks(wp.Stack())
    print(f"\n{len(wp.failures)} failed" if wp.failures else "\nall passed")
    return 1 if wp.failures else 0


if __name__ == "__main__":
    sys.exit(main())
