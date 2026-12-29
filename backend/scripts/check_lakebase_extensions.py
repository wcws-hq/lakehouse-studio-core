#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the Managed PostgreSQL extension manager and the pgvector index wizard. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_lakebase_extensions.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled and starts real PostgreSQL
clusters inside it: the primary instance on PostgreSQL 17 (PostgreSQL 17 is put first on PATH so pgvector and PostGIS are available) and a second instance
whose cluster is created with PostgreSQL 16, where pgvector and PostGIS are not installed. Port offset 100 keeps it clear of a running workspace. Checks:

  catalogue     available against installed, curated descriptions, requires, uncurated extensions, filters and paging, per-database views, unknown database
  install       twice (second says already installed), a dependency pulled in first (postgis_topology installs postgis), a schema, plan preview
  safety        unknown extensions, injection attempts in names, wrong typed confirmation, drop refused with the dependents listed, drop, drop twice, update
  preload       an existing library survives, pending against running, restart confirmation, pg_stat_statements top and reset, a failed restart is rolled back
  vector        columns, dry-run SQL equals executed SQL, HNSW and IVFFlat built and used by a similarity query, idempotent create, invalid index rebuilt, drops
  second server PostgreSQL 16 says not_installed_on_server with the exact apt package, contrib extensions still install, a stopped instance is reported
  access        a Viewer and a token without lakebase.manage are refused on every change, reads work, audit rows are written
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-lakebase-ext-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_PORT_OFFSET"] = "100"
PG17 = "/opt/homebrew/opt/postgresql@17/bin"
PG16 = "/opt/homebrew/opt/postgresql@16/bin"
os.environ["PATH"] = f"{PG17}:{os.environ['PATH']}"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.lakebase import confd, extensions, instances, pgvector  # noqa: E402
from app.lakebase import sql as lbsql  # noqa: E402
from app.lakebase.errors import LakebaseError  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
PRIMARY = "postgres"
SECOND = "postgres-pg16"
BASE = f"/api/lakebase/{PRIMARY}"
EXT = f"{BASE}/extensions"
INJECTIONS = ['vector; drop table docs', 'x" ; --', "../x", "a b", "vector'--", "", "x" * 64]


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail[:300]}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def token(p: dict, **kwargs) -> dict[str, str]:
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='lakebase extensions check', lifetime_days=1, **kwargs)[1]}"}


def person(username: str, role: str) -> dict:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    return settings_store.create_principal("user", username, username, [role_id], [])


def items(client: TestClient, h: dict, path: str = EXT, **params) -> dict[str, dict]:
    r = client.get(path, headers=h, params=params)
    return {i["name"]: i for i in r.json().get("items", [])}


def sqlrows(inst: instances.Instance, statement: str, database: str | None = None) -> list[dict]:
    return lbsql.query(inst, statement, database=database)


def main() -> int:
    client = TestClient(app)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    admin = token(owner, all_permissions=True, allow_admin=True)
    viewer = token(person("vera@example.com", "Viewer"), all_permissions=True)
    reader = token(owner, scopes=["lakebase.read"])
    inst = instances.get(PRIMARY)

    started = client.post(f"{BASE}/start", headers=admin)
    check("setup: primary starts on PostgreSQL 17", started.status_code == 200 and "17" in (started.json().get("version") or ""), started.text)
    client.post(f"{BASE}/databases", headers=admin, json={"name": "vecdb"})

    # ---- catalogue
    r = client.get(EXT, headers=admin)
    cat = {i["name"]: i for i in r.json().get("items", [])}
    check("catalogue: listed with the server version", r.status_code == 200 and r.json()["server"]["major"] == 17 and r.json()["total"] == len(cat) and r.json()["total"] > 10, r.text)
    check("catalogue: plpgsql is installed, pgvector and PostGIS are available", cat["plpgsql"]["state"] == "installed" and cat["vector"]["state"] == "available"
          and cat["postgis"]["state"] == "available", str({k: cat[k]["state"] for k in ("plpgsql", "vector", "postgis")}))
    check("catalogue: curated entries carry description, risk and category", all(cat[n]["curated"] and cat[n]["description"] and cat[n]["risk"] and cat[n]["category"]
                                                                                for n in ("vector", "postgis", "pg_trgm", "pgcrypto", "uuid-ossp", "pg_stat_statements")))
    check("catalogue: requires and default version come from the server", cat["postgis_topology"]["requires"] == ["postgis"] and cat["vector"]["default_version"])
    check("catalogue: other contrib extensions are listed as uncurated", cat["fuzzystrmatch"]["curated"] is False and cat["fuzzystrmatch"]["category"] == "Other")
    check("catalogue: needs-preload state for pg_stat_statements before it is loaded", cat["pg_stat_statements"]["state"] == "needs_preload"
          and cat["pg_stat_statements"]["preload"] == {"library": "pg_stat_statements", "loaded": False})
    cron = cat["pg_cron"]
    check("catalogue: pg_cron is truthful (offered by the server, or not installed with the exact packages)", cron["state"] != "not_installed_on_server" or (
        cron["install_hint"]["ubuntu"] == "sudo apt install postgresql-17-cron" and cron["install_hint"]["macos"] == "brew install pg_cron" and cron["default_version"] is None), str(cron))
    check("catalogue: search and category filters", set(items(client, admin, q="trgm")) == {"pg_trgm"}
          and {"vector"} <= set(items(client, admin, category="AI and search")) and set(items(client, admin, state="installed")) >= {"plpgsql"})
    page = client.get(EXT, headers=admin, params={"limit": 3, "offset": 2}).json()
    check("catalogue: paged, bounded limit", len(page["items"]) == 3 and page["total"] > 3 and client.get(EXT, headers=admin, params={"limit": 100000}).status_code == 422)
    check("catalogue: a Viewer can read it", client.get(EXT, headers=viewer).status_code == 200 and client.get(f"{EXT}/vector", headers=viewer).status_code == 200)
    check("catalogue: unauthenticated is refused", client.get(EXT).status_code in (401, 403))
    check("catalogue: unknown database is 404, a quote-laden name is only a missing database (404), a control character is 400", client.get(EXT, headers=admin, params={"database": "nope"}).status_code == 404
          and client.get(EXT, headers=admin, params={"database": 'x";drop'}).status_code == 404 and client.get(EXT, headers=admin, params={"database": "x\x01y"}).status_code == 400)
    summ = client.get(f"{EXT}/summary", headers=viewer).json()
    check("summary: counts and no restart waiting", summ["available"] is True and summ["installed"] >= 1 and summ["available_count"] > 10 and summ["restart_required"] is False, str(summ))

    # ---- install, dependencies, per database
    plan = client.get(f"{EXT}/postgis_topology", headers=admin).json()
    check("install: plan shows the dependency first", [(s["name"], s["action"]) for s in plan["plan"]] == [("postgis", "install"), ("postgis_topology", "install")], str(plan.get("plan")))
    first = client.post(EXT, headers=admin, json={"name": "pg_trgm"})
    second = client.post(EXT, headers=admin, json={"name": "pg_trgm"})
    check("install: twice, the second says already installed", first.status_code == 200 and first.json()["created"] == ["pg_trgm"] and first.json()["already_installed"] is False
          and second.json()["already_installed"] is True and second.json()["created"] == [], f"{first.text} {second.text}")
    dep = client.post(EXT, headers=admin, json={"name": "postgis_topology"})
    check("install: postgis_topology installs postgis first and reports each step", dep.status_code == 200 and dep.json()["created"] == ["postgis", "postgis_topology"]
          and [s["name"] for s in dep.json()["steps"]] == ["postgis", "postgis_topology"] and all(s["version"] for s in dep.json()["steps"]), dep.text)
    again = client.post(EXT, headers=admin, json={"name": "postgis_topology"})
    check("install: dependency install is idempotent", again.json()["already_installed"] is True and again.json()["created"] == [], again.text)
    client.post(f"{BASE}/databases/vecdb/schemas", headers=admin, json={"name": "ext"})
    scoped = client.post(EXT, headers=admin, json={"name": "citext", "database": "vecdb", "schema": "ext"})
    check("install: into a chosen database and schema", scoped.status_code == 200 and scoped.json()["created"] == ["citext"]
          and client.get(f"{EXT}/citext", headers=admin, params={"database": "vecdb"}).json()["schema"] == "ext", scoped.text)
    check("install: databases are independent", items(client, admin)["citext"]["state"] == "available" and items(client, admin, database="vecdb")["citext"]["state"] == "installed"
          and items(client, admin, database="vecdb")["postgis"]["state"] == "available")
    check("install: schema that does not exist is refused", client.post(EXT, headers=admin, json={"name": "hstore", "schema": "nowhere"}).json().get("code") == "schema_not_found")
    check("install: pg_stat_statements is refused until its library is preloaded", client.post(EXT, headers=admin, json={"name": "pg_stat_statements"}).json().get("code") == "preload_required")

    # ---- nothing of the platform in public, and public closed to everyone (engines/pg_schemas.py)
    homes = {r["extname"]: r["schema"] for r in sqlrows(inst, "select e.extname, n.nspname as schema from pg_extension e join pg_namespace n on n.oid = e.extnamespace")}
    check("public: a default install goes into the extensions schema (a fixed-schema extension keeps its own)",
          homes.get("pg_trgm") == "extensions" and homes.get("postgis") == "extensions" and homes.get("postgis_topology") == "topology" and homes.get("plpgsql") == "pg_catalog", str(homes))
    left = sqlrows(inst, "select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = 'public' and c.relkind in ('r', 'v', 'm', 'S')")
    funcs = sqlrows(inst, "select count(*) as n from pg_proc p join pg_namespace n on n.oid = p.pronamespace where n.nspname = 'public'")[0]["n"]
    types = sqlrows(inst, "select count(*) as n from pg_type t join pg_namespace n on n.oid = t.typnamespace where n.nspname = 'public' and t.typtype <> 'c' and t.typname !~ '^_'")[0]["n"]
    check("public: no table, view, function or type of an extension is left in public", left == [] and funcs == 0 and types == 0, f"{left} functions={funcs} types={types}")
    check("public: a new session finds what is in the extensions schema without a prefix",
          "extensions" in sqlrows(inst, "show search_path")[0]["search_path"] and sqlrows(inst, "select st_astext(st_makepoint(1, 2)) as p")[0]["p"] == "POINT(1 2)")
    lbsql.execute(inst, "drop role if exists pubcheck")
    lbsql.execute(inst, "create role pubcheck nologin")
    priv = {db: sqlrows(inst, "select has_schema_privilege('pubcheck', 'public', 'USAGE') as u, has_schema_privilege('pubcheck', 'public', 'CREATE') as c", database=db)[0]
            for db in ("postgres", "template1", "vecdb")}
    check("public: an unrelated role can neither use nor create in public (default database, template1, a database made through the API)",
          all(not v["u"] and not v["c"] for v in priv.values()), str(priv))
    ext_priv = sqlrows(inst, "select has_schema_privilege('pubcheck', 'extensions', 'USAGE') as u, has_schema_privilege('pubcheck', 'extensions', 'CREATE') as c")[0]
    check("public: the extensions schema is open to use and closed to creating in", ext_priv["u"] and not ext_priv["c"], str(ext_priv))
    lbsql.execute(inst, "create database barecheck")
    bare = sqlrows(inst, "select has_schema_privilege('pubcheck', 'public', 'USAGE') as u", database="barecheck")[0]["u"]
    check("public: a database made with a bare CREATE DATABASE starts closed too (template1)", bare is False)
    lbsql.execute(inst, "drop database barecheck")
    lbsql.execute(inst, "drop role pubcheck")
    try:
        lbsql.execute(inst, "create table public.owner_can (id int)", database="vecdb")
        owner_ok = sqlrows(inst, "select to_regclass('public.owner_can') is not null as there", database="vecdb")[0]["there"]
        lbsql.execute(inst, "drop table public.owner_can", database="vecdb")
    except Exception as e:  # noqa: BLE001 - any refusal is the failure being looked for
        owner_ok = False
        print(f"    owner create in public failed: {e}")
    check("public: the database owner (the administrator role) can still create in public", owner_ok is True)
    other = client.post(EXT, headers=admin, json={"name": "hstore", "database": "vecdb"})
    check("public: the notes are empty when the search path could be set, and the extension is in extensions",
          other.status_code == 200 and other.json().get("notes") == [] and
          sqlrows(inst, "select n.nspname as s from pg_extension e join pg_namespace n on n.oid = e.extnamespace where e.extname = 'hstore'", database="vecdb")[0]["s"] == "extensions", other.text)
    lbsql.execute(inst, "alter database vecdb set search_path to public", database="postgres")
    custom = client.post(EXT, headers=admin, json={"name": "pgcrypto", "database": "vecdb"})
    check("public: a database with its own search_path is not rewritten, and the note says what to add",
          custom.status_code == 200 and len(custom.json().get("notes", [])) == 1 and "extensions" in custom.json()["notes"][0]
          and sqlrows(inst, "show search_path", database="vecdb")[0]["search_path"] == "public", custom.text)
    lbsql.execute(inst, "alter database vecdb reset search_path", database="postgres")

    # ---- unknown names and injection
    unknown = client.post(EXT, headers=admin, json={"name": "does_not_exist"})
    check("safety: an extension the server does not offer is refused", unknown.status_code == 404 and unknown.json().get("code") == "unknown_extension", unknown.text)
    check("safety: injection attempts in install names are refused", all(client.post(EXT, headers=admin, json={"name": n}).status_code in (400, 422) for n in INJECTIONS))
    check("safety: injection in a schema, in a drop name and in a detail name are refused", client.post(EXT, headers=admin, json={"name": "hstore", "schema": "public; drop schema x"}).status_code == 400
          and all(client.delete(f"{EXT}/{n}", headers=admin, params={"confirm": n}).status_code in (400, 404, 405, 422) for n in INJECTIONS[:5])
          and client.get(f"{EXT}/vector%3Bselect", headers=admin).status_code == 400)

    # ---- vector: install, objects that use it, drop refusals
    check("vector: columns say not installed before it is", client.get(f"{EXT}/vector/columns", headers=admin).json()["installed"] is False)
    v1 = client.post(EXT, headers=admin, json={"name": "vector"})
    v2 = client.post(EXT, headers=admin, json={"name": "vector"})
    check("vector: install twice", v1.json()["created"] == ["vector"] and v2.json()["already_installed"] is True, f"{v1.text} {v2.text}")
    lbsql.execute(inst, "create table docs (id serial primary key, title text, embedding vector(3), half halfvec(3), sparse sparsevec(3), loose vector)")
    lbsql.execute(inst, "insert into docs (title, embedding, half, sparse) select 't' || g, ARRAY[random(), random(), random()]::vector, ARRAY[random(), random(), random()]::halfvec, "
                        "ARRAY[random(), random(), random()]::vector::sparsevec from generate_series(1, 3000) g")
    wrong = client.delete(f"{EXT}/vector", headers=admin, params={"confirm": "oops"})
    check("drop: wrong typed confirmation is refused", wrong.status_code == 400 and wrong.json().get("code") == "confirmation_required", wrong.text)
    check("drop: no confirmation at all is refused", client.delete(f"{EXT}/vector", headers=admin).status_code == 400)
    blocked = client.delete(f"{EXT}/vector", headers=admin, params={"confirm": "vector"})
    listed = [d["description"] for d in blocked.json().get("dependents", [])]
    check("drop: RESTRICT refuses and lists the columns that use it", blocked.status_code == 409 and blocked.json().get("code") == "has_dependents"
          and any("embedding" in d and "docs" in d for d in listed) and "request_id" in blocked.json(), blocked.text)
    check("drop: nothing was dropped", items(client, admin)["vector"]["state"] == "installed" and sqlrows(inst, "select count(*) as n from docs")[0]["n"] == 3000)
    ext_block = client.delete(f"{EXT}/postgis", headers=admin, params={"confirm": "postgis"})
    check("drop: another extension depending on it is listed", ext_block.status_code == 409 and any(d["description"] == "extension postgis_topology" for d in ext_block.json().get("dependents", [])), ext_block.text)
    check("drop: plpgsql is protected", client.delete(f"{EXT}/plpgsql", headers=admin, params={"confirm": "plpgsql"}).status_code == 409)
    detail = client.get(f"{EXT}/vector", headers=admin).json()
    check("detail: installed extension lists its dependents and versions", detail["dependents"] and detail["versions"] and detail["plan"] is None, str(detail)[:300])

    # ---- vector wizard
    cols = client.get(f"{EXT}/vector/columns", headers=admin).json()
    by_col = {c["column"]: c for c in cols["columns"]}
    check("wizard: columns with type and dimensions, no-size column has none", cols["installed"] and cols["version"] and by_col["embedding"]["dimensions"] == 3 and by_col["embedding"]["type"] == "vector"
          and by_col["half"]["type"] == "halfvec" and by_col["sparse"]["type"] == "sparsevec" and by_col["loose"]["dimensions"] is None, str(cols)[:300])
    check("wizard: options come from the server code", cols["options"]["m"]["default"] == 16 and "vector_cosine_ops" in cols["options"]["types"]["vector"]["operator_classes"].values())
    body = {"schema": "public", "table": "docs", "column": "embedding", "method": "hnsw", "distance": "cosine"}
    dry = client.post(f"{EXT}/vector/indexes", headers=admin, json={**body, "dry_run": True})
    dj = dry.json()
    check("wizard: dry run returns SQL and a recommendation and creates nothing", dry.status_code == 200 and dj["dry_run"] and dj["created"] is False
          and "using hnsw" in dj["sql"] and "vector_cosine_ops" in dj["sql"] and "m = 16" in dj["sql"] and "ef_construction = 64" in dj["sql"]
          and dj["recommendation"]["rows"] == 3000 and dj["recommendation"]["rows_exact"] and dj["recommendation"]["notes"]
          and client.get(f"{EXT}/vector/indexes", headers=admin).json()["total"] == 0, dry.text)
    real = client.post(f"{EXT}/vector/indexes", headers=admin, json=body)
    rj = real.json()
    check("wizard: HNSW created and the executed SQL equals the dry-run SQL", real.status_code == 200 and rj["created"] is True and rj["sql"] == dj["sql"] and rj["name"] == dj["name"], real.text)
    idx = client.get(f"{EXT}/vector/indexes", headers=admin).json()
    check("wizard: index listed with method, operator class, size and validity", idx["total"] == 1 and idx["indexes"][0]["method"] == "hnsw" and idx["indexes"][0]["opclass"] == "vector_cosine_ops"
          and idx["indexes"][0]["size_bytes"] > 0 and idx["indexes"][0]["valid"] and idx["indexes"][0]["column"] == "embedding", str(idx))
    twice = client.post(f"{EXT}/vector/indexes", headers=admin, json=body).json()
    check("wizard: creating the same index again changes nothing", twice["created"] is False and twice["existing"] and twice["same_definition"] is True, str(twice)[:300])
    check("wizard: the index count shows on the column", {c["column"]: c for c in client.get(f"{EXT}/vector/columns", headers=admin).json()["columns"]}["embedding"]["vector_indexes"] == 1)

    def plan_uses(index: str, op: str = "<=>", column: str = "embedding", database: str | None = None) -> bool:
        with lbsql.connect(inst, database) as conn:
            conn.execute("set enable_seqscan = off")
            lines = [next(iter(r.values())) for r in conn.execute(f"explain select * from docs order by {column} {op} '[0.2,0.4,0.6]' limit 5").fetchall()]
        return any(index in line for line in lines)

    check("wizard: a similarity query uses the HNSW index (EXPLAIN)", plan_uses(rj["name"]))
    check("wizard: dropping needs the typed name", client.delete(f"{EXT}/vector/indexes/public/{rj['name']}", headers=admin, params={"confirm": "no"}).json().get("code") == "confirmation_required")
    dropped = client.delete(f"{EXT}/vector/indexes/public/{rj['name']}", headers=admin, params={"confirm": rj["name"]})
    dropped2 = client.delete(f"{EXT}/vector/indexes/public/{rj['name']}", headers=admin, params={"confirm": rj["name"]})
    check("wizard: drop index, then again is idempotent", dropped.json().get("dropped") is True and dropped2.json().get("dropped") is False, f"{dropped.text} {dropped2.text}")
    ivf_body = {**body, "method": "ivfflat", "concurrently": True}
    ivf_dry = client.post(f"{EXT}/vector/indexes", headers=admin, json={**ivf_body, "dry_run": True}).json()
    check("wizard: IVFFlat suggests lists from the row count and shows CONCURRENTLY", ivf_dry["parameters"] == {"lists": 3} and "lists = 3" in ivf_dry["sql"] and "concurrently" in ivf_dry["sql"]
          and ivf_dry["recommendation"]["suggested"]["lists"] == 3, str(ivf_dry)[:300])
    ivf = client.post(f"{EXT}/vector/indexes", headers=admin, json=ivf_body).json()
    check("wizard: IVFFlat built concurrently, same SQL as the dry run, and used by a query", ivf["created"] is True and ivf["sql"] == ivf_dry["sql"] and plan_uses(ivf["name"]), str(ivf)[:300])
    check("wizard: suggested lists follow rows / 1000, then the square root, within the allowed range", [pgvector.suggested_lists_for(n) for n in (0, 3000, 1_000_000, 4_000_000, 10**12)] == [1, 3, 1000, 2000, 32768])
    half = client.post(f"{EXT}/vector/indexes", headers=admin, json={"schema": "public", "table": "docs", "column": "half", "method": "hnsw", "distance": "l2", "m": 8, "ef_construction": 32})
    check("wizard: halfvec HNSW with chosen parameters", half.status_code == 200 and half.json()["created"] and "halfvec_l2_ops" in half.json()["sql"] and "m = 8" in half.json()["sql"]
          and plan_uses(half.json()["name"], "<->", "half"), half.text)
    spar = client.post(f"{EXT}/vector/indexes", headers=admin, json={"schema": "public", "table": "docs", "column": "sparse", "method": "hnsw", "distance": "ip", "name": "docs_sparse_ip"})
    check("wizard: sparsevec HNSW with a chosen name", spar.status_code == 200 and spar.json()["name"] == "docs_sparse_ip" and spar.json()["created"], spar.text)
    sqlrows(inst, f"update pg_index set indisvalid = false where indexrelid = 'public.{ivf['name']}'::regclass")
    rebuilt = client.post(f"{EXT}/vector/indexes", headers=admin, json=ivf_body).json()
    check("wizard: an invalid index is replaced", rebuilt.get("created") is True and rebuilt.get("rebuilt") is True
          and [i["valid"] for i in client.get(f"{EXT}/vector/indexes", headers=admin).json()["indexes"] if i["name"] == ivf["name"]] == [True], str(rebuilt)[:300])
    lbsql.execute(inst, "create index docs_title_idx on docs (title)")
    check("wizard: only vector indexes can be dropped here", client.delete(f"{EXT}/vector/indexes/public/docs_title_idx", headers=admin, params={"confirm": "docs_title_idx"}).json().get("code") == "not_a_vector_index")
    lbsql.execute(inst, "create table docs_title_idx2 (id int)")
    check("wizard: a name taken by a table is refused", client.post(f"{EXT}/vector/indexes", headers=admin, json={**body, "name": "docs_title_idx2"}).json().get("code") == "name_taken")
    paged = client.get(f"{EXT}/vector/indexes", headers=admin, params={"limit": 1, "offset": 1}).json()
    check("wizard: index list is paged", paged["total"] == 3 and len(paged["indexes"]) == 1)
    bad = [("ef_construction below twice m", {**body, "m": 32, "ef_construction": 40}, 400), ("lists on HNSW", {**body, "lists": 10}, 400), ("m too large", {**body, "m": 500}, 400),
           ("lists out of range", {**body, "method": "ivfflat", "lists": 99999}, 400), ("m on IVFFlat", {**body, "method": "ivfflat", "m": 16}, 400),
           ("unknown column", {**body, "column": "nope"}, 404), ("a text column", {**body, "column": "title"}, 404), ("a column without dimensions", {**body, "column": "loose"}, 400),
           ("injection in the table", {**body, "table": "docs; drop table docs"}, 400), ("injection in the column", {**body, "column": 'embedding" ; --'}, 400),
           ("injection in the schema", {**body, "schema": "public; select 1"}, 400), ("injection in the index name", {**body, "name": "x; drop table docs"}, 400),
           ("IVFFlat on sparsevec", {**body, "column": "sparse", "method": "ivfflat"}, 400), ("unknown method", {**body, "method": "btree"}, 422),
           ("unknown distance", {**body, "distance": "l3"}, 422), ("a table that does not exist", {**body, "table": "missing"}, 404)]
    for label, payload, code in bad:
        got = client.post(f"{EXT}/vector/indexes", headers=admin, json={**payload, "dry_run": True})
        check(f"wizard: refused: {label}", got.status_code == code, got.text)
    check("wizard: the table survived every injection attempt", sqlrows(inst, "select count(*) as n from docs")[0]["n"] == 3000)
    check("wizard: a database without pgvector is reported", client.get(f"{EXT}/vector/columns", headers=admin, params={"database": "vecdb"}).json()["installed"] is False
          and client.post(f"{EXT}/vector/indexes", headers=admin, json={**body, "database": "vecdb"}).json().get("code") == "not_installed")
    for n in (ivf["name"], half.json()["name"], "docs_sparse_ip"):
        client.delete(f"{EXT}/vector/indexes/public/{n}", headers=admin, params={"confirm": n})

    # ---- drop for real, twice; update
    lbsql.execute(inst, "drop table docs, docs_title_idx2")
    d1 = client.delete(f"{EXT}/vector", headers=admin, params={"confirm": "vector"})
    d2 = client.delete(f"{EXT}/vector", headers=admin, params={"confirm": "vector"})
    check("drop: succeeds once nothing uses it, twice is idempotent", d1.json().get("dropped") is True and d2.json().get("dropped") is False, f"{d1.text} {d2.text}")
    check("drop: the extension is gone from the database", items(client, admin)["vector"]["state"] == "available")
    lbsql.execute(inst, "drop extension pg_trgm")
    lbsql.execute(inst, "create extension pg_trgm version '1.5'")
    check("update: an older installed version is flagged", items(client, admin)["pg_trgm"]["update_available"] is True and items(client, admin)["pg_trgm"]["installed_version"] == "1.5")
    u1 = client.post(f"{EXT}/pg_trgm/update", headers=admin, json={})
    u2 = client.post(f"{EXT}/pg_trgm/update", headers=admin, json={})
    check("update: moves to the server's version, second call changes nothing", u1.json().get("updated") is True and u1.json()["from_version"] == "1.5" and u2.json().get("updated") is False
          and u2.json()["version"] == u1.json()["version"], f"{u1.text} {u2.text}")
    check("update: not installed and unknown are refused", client.post(f"{EXT}/hstore/update", headers=admin, json={}).json().get("code") == "not_installed"
          and client.post(f"{EXT}/nothing_here/update", headers=admin, json={}).status_code == 404)

    # ---- preload and restart
    pre = client.get(f"{EXT}/preload", headers=admin).json()
    check("preload: nothing preloaded, editable, no restart waiting", pre["editable"] and pre["running"] == [] and pre["pending"] == [] and pre["restart_required"] is False
          and {o["library"] for o in pre["options"]} >= {"pg_stat_statements", "pg_cron"}, str(pre))
    conf = inst.cluster_dir / "postgresql.conf"
    text = conf.read_text()
    check("preload: the stock postgresql.conf has the commented setting", "#shared_preload_libraries = ''" in text)
    conf.write_text(text.replace("#shared_preload_libraries = ''", "shared_preload_libraries = 'auto_explain'"))
    check("preload: restart needs an explicit confirmation", client.post(f"{EXT}/restart", headers=admin, json={}).json().get("code") == "confirmation_required"
          and client.post(f"{EXT}/restart", headers=admin, json={"confirm": False}).status_code == 400)
    r0 = client.post(f"{EXT}/restart", headers=admin, json={"confirm": True})
    check("preload: restart applies a library configured in postgresql.conf", r0.status_code == 200 and r0.json()["running"] == ["auto_explain"] and r0.json()["restart_required"] is False, r0.text)
    on = client.post(f"{EXT}/preload", headers=admin, json={"library": "pg_stat_statements", "enabled": True})
    block_before = (inst.cluster_dir / confd.CONF_NAME).read_text()
    on2 = client.post(f"{EXT}/preload", headers=admin, json={"library": "pg_stat_statements", "enabled": True})
    check("preload: enabling keeps the existing library, reports pending against running and a restart", on.status_code == 200 and on.json()["running"] == ["auto_explain"]
          and on.json()["pending"] == ["auto_explain", "pg_stat_statements"] and on.json()["restart_required"] is True, on.text)
    check("preload: the block holds both libraries and a second call changes nothing", confd.get_setting(inst.cluster_dir, "extensions", "shared_preload_libraries") == "auto_explain,pg_stat_statements"
          and (inst.cluster_dir / confd.CONF_NAME).read_text() == block_before and on2.json()["pending"] == on.json()["pending"])
    option = {o["library"]: o for o in on.json()["options"]}
    check("preload: source of each library is reported", option["pg_stat_statements"]["source"] == "lakehouse" and option["pg_stat_statements"]["configured"] and not option["pg_stat_statements"]["loaded"])
    check("preload: the summary reports the waiting restart", client.get(f"{EXT}/summary", headers=admin).json()["restart_required"] is True)
    check("preload: a library this page does not manage is refused", client.post(f"{EXT}/preload", headers=admin, json={"library": "auto_explain", "enabled": False}).json().get("code") == "unknown_library")
    check("preload: unknown library is refused", client.post(f"{EXT}/preload", headers=admin, json={"library": "evil; drop", "enabled": True}).json().get("code") == "unknown_library")
    cron_try = client.post(f"{EXT}/preload", headers=admin, json={"library": "pg_cron", "enabled": True})
    check("preload: pg_cron is refused with the package to install when the server lacks it", cron_try.status_code == 200 or cron_try.json().get("code") == "not_installed_on_server", cron_try.text)
    if cron_try.status_code == 200:
        client.post(f"{EXT}/preload", headers=admin, json={"library": "pg_cron", "enabled": False})
    r1 = client.post(f"{EXT}/restart", headers=admin, json={"confirm": True})
    check("preload: after the restart both libraries are running", r1.status_code == 200 and r1.json()["running"] == ["auto_explain", "pg_stat_statements"] and r1.json()["restart_required"] is False, r1.text)
    ps = client.post(EXT, headers=admin, json={"name": "pg_stat_statements"})
    check("preload: pg_stat_statements installs after the restart", ps.status_code == 200 and ps.json()["created"] == ["pg_stat_statements"], ps.text)
    for n in range(5):
        sqlrows(inst, f"select {n} as marker_{n}, count(*) from pg_class")
    sqlrows(inst, "select pg_sleep(0.01)")
    top = client.get(f"{EXT}/pg_stat_statements/top", headers=admin, params={"limit": 5, "order": "calls"})
    tj = top.json()
    check("statements: top queries with calls, time and rows", top.status_code == 200 and tj["total"] > 0 and 0 < len(tj["items"]) <= 5 and all(k in tj["items"][0] for k in ("query", "calls", "total_ms", "mean_ms", "rows", "role", "query_id"))
          and [i["calls"] for i in tj["items"]] == sorted((i["calls"] for i in tj["items"]), reverse=True), top.text)
    check("statements: offset pages and every order works", client.get(f"{EXT}/pg_stat_statements/top", headers=admin, params={"limit": 1, "offset": 1}).json()["items"] != tj["items"][:1]
          and all(client.get(f"{EXT}/pg_stat_statements/top", headers=admin, params={"order": o}).status_code == 200 for o in ("total_time", "mean_time", "calls", "rows")))
    check("statements: limit is bounded and the order is validated", client.get(f"{EXT}/pg_stat_statements/top", headers=admin, params={"limit": 101}).status_code == 422
          and client.get(f"{EXT}/pg_stat_statements/top", headers=admin, params={"order": "query; drop"}).status_code == 422)
    check("statements: a Viewer cannot see what people query", client.get(f"{EXT}/pg_stat_statements/top", headers=viewer).status_code == 403)
    check("statements: reset needs confirmation", client.post(f"{EXT}/pg_stat_statements/reset", headers=admin, json={}).json().get("code") == "confirmation_required")
    reset = client.post(f"{EXT}/pg_stat_statements/reset", headers=admin, json={"confirm": True})
    after = client.get(f"{EXT}/pg_stat_statements/top", headers=admin).json()
    check("statements: reset clears the statistics, twice is fine", reset.json().get("reset") is True and after["total"] < tj["total"] + 5 and client.post(f"{EXT}/pg_stat_statements/reset", headers=admin, json={"confirm": True}).status_code == 200)
    check("statements: not installed in another database is a plain refusal", client.get(f"{EXT}/pg_stat_statements/top", headers=admin, params={"database": "vecdb"}).json().get("code") == "not_installed")
    off = client.post(f"{EXT}/preload", headers=admin, json={"library": "pg_stat_statements", "enabled": False})
    off2 = client.post(f"{EXT}/preload", headers=admin, json={"library": "pg_stat_statements", "enabled": False})
    check("preload: turning a library off keeps the other one and, once nothing is ours, removes the block", off.status_code == 200 and off.json()["pending"] == ["auto_explain"] and off.json()["restart_required"] is True
          and "extensions" not in confd.read_sections(inst.cluster_dir) and off2.json()["pending"] == ["auto_explain"], off.text)

    # a restart that fails with new settings is rolled back
    confd.write_section(inst.cluster_dir, "extensions", {"shared_preload_libraries": "auto_explain,pg_stat_statements,no_such_library"})
    failed = client.post(f"{EXT}/restart", headers=admin, json={"confirm": True})
    health = client.get(f"{BASE}/overview", headers=admin).json()
    check("preload: a failed restart answers restart_failed and the server is running again", failed.status_code == 503 and failed.json().get("code") == "restart_failed" and health["status"] == "ready", failed.text)
    reason = failed.json().get("detail", "")
    check("preload: the failure says the server's own reason (the missing library), not a dump of its log", "no_such_library" in reason and "checkpoint" not in reason and "\n" not in reason and len(reason) < 400, reason)
    after_fail = client.get(f"{EXT}/preload", headers=admin).json()
    check("preload: the previous libraries are back and the bad one is gone", after_fail["running"] == ["auto_explain", "pg_stat_statements"] and "no_such_library" not in
          (confd.get_setting(inst.cluster_dir, "extensions", "shared_preload_libraries") or ""), str(after_fail))
    conf.write_text(conf.read_text().replace("shared_preload_libraries = 'auto_explain'", "shared_preload_libraries = 'auto_explain,pg_stat_statements'"))
    external_on = client.post(f"{EXT}/preload", headers=admin, json={"library": "pg_stat_statements", "enabled": True})
    external_off = client.post(f"{EXT}/preload", headers=admin, json={"library": "pg_stat_statements", "enabled": False})
    check("preload: a library set in postgresql.conf is kept, enabling it changes nothing, turning it off here is refused", external_on.status_code == 200
          and "extensions" not in confd.read_sections(inst.cluster_dir) and external_off.status_code == 409 and external_off.json().get("code") == "preload_external", external_off.text)
    remote = instances.Instance("postgres:worker", "remote", object(), None, "worker")
    try:
        extensions.set_preload(remote, "pg_stat_statements", True, None)
        remote_ok = False
    except LakebaseError as e:
        remote_ok = e.code == "remote_unsupported"
    check("preload: a remote server is told the host administrator must do it, nothing is written", remote_ok)

    # ---- second server on PostgreSQL 16
    clone = instances.create_clone("pg16", PRIMARY, "extension check", "owner")
    cfg = clone.engine._cfg()
    clone.engine.cluster_dir.parent.mkdir(parents=True, exist_ok=True)
    pw = Path(HOME) / "pw16"
    pw.write_text(cfg["password"])
    made = subprocess.run([f"{PG16}/initdb", "-D", str(clone.engine.cluster_dir), "--username", cfg["user"], "--pwfile", str(pw), "--auth", "scram-sha-256", "--encoding", "UTF8", "--no-locale"],
                          capture_output=True, text=True, timeout=120)
    check("second: a PostgreSQL 16 cluster is created for the clone-like instance", made.returncode == 0, made.stderr)
    sbase = f"/api/lakebase/{SECOND}"
    st = client.post(f"{sbase}/start", headers=admin)
    check("second: it starts", st.status_code == 200 and "16" in (st.json().get("version") or ""), st.text)
    sc = {i["name"]: i for i in client.get(f"{sbase}/extensions", headers=admin).json()["items"]}
    check("second: on PostgreSQL 16 vector and PostGIS are not_installed_on_server with the exact apt package", sc["vector"]["state"] == "not_installed_on_server"
          and sc["vector"]["install_hint"]["ubuntu"] == "sudo apt install postgresql-16-pgvector" and sc["vector"]["install_hint"]["macos"] == "brew install pgvector"
          and "17 and 18" in sc["vector"]["install_hint"]["note"] and sc["postgis"]["install_hint"]["ubuntu"] == "sudo apt install postgresql-16-postgis-3"
          and sc["pg_cron"]["state"] == "not_installed_on_server" and sc["pg_cron"]["install_hint"]["ubuntu"] == "sudo apt install postgresql-16-cron", str({k: sc[k]["state"] for k in ("vector", "postgis", "pg_cron")}))
    check("second: contrib extensions are offered without an install hint", sc["pg_trgm"]["state"] == "available" and sc["pg_trgm"]["install_hint"] is None)
    refused = client.post(f"{sbase}/extensions", headers=admin, json={"name": "vector"})
    check("second: installing vector is refused truthfully", refused.status_code == 404 and refused.json().get("code") == "not_installed_on_server" and "postgresql-16-pgvector" in refused.json()["detail"], refused.text)
    dep16 = client.post(f"{sbase}/extensions", headers=admin, json={"name": "pg_trgm"})
    dep16b = client.post(f"{sbase}/extensions", headers=admin, json={"name": "pg_trgm"})
    check("second: a contrib extension installs twice on the second instance", dep16.json()["created"] == ["pg_trgm"] and dep16b.json()["already_installed"] is True, f"{dep16.text} {dep16b.text}")
    check("second: the primary is unaffected", "pg_trgm" in items(client, admin, state="installed"))
    check("second: preload is editable on a clone-like instance and summary reports it", client.post(f"{sbase}/extensions/preload", headers=admin, json={"library": "pg_stat_statements", "enabled": True}).json()["pending"] == ["pg_stat_statements"]
          and client.get(f"{sbase}/extensions/summary", headers=admin).json()["restart_required"] is True)
    client.post(f"{sbase}/extensions/preload", headers=admin, json={"library": "pg_stat_statements", "enabled": False})
    client.post(f"{sbase}/stop", headers=admin)
    stopped = client.get(f"{sbase}/extensions/summary", headers=viewer)
    check("second: a stopped instance reports itself unavailable instead of failing", stopped.status_code == 200 and stopped.json()["available"] is False and stopped.json()["detail"], stopped.text)
    check("second: listing a stopped instance is a plain 503", client.get(f"{sbase}/extensions", headers=admin).json().get("code") == "instance_stopped")

    # ---- access
    changes = [("POST", EXT, {"name": "hstore"}), ("POST", f"{EXT}/pg_trgm/update", {}), ("DELETE", f"{EXT}/pg_trgm?confirm=pg_trgm", None), ("POST", f"{EXT}/preload", {"library": "pg_cron", "enabled": False}),
               ("POST", f"{EXT}/restart", {"confirm": True}), ("POST", f"{EXT}/pg_stat_statements/reset", {"confirm": True}), ("POST", f"{EXT}/vector/indexes", {"schema": "public", "table": "t", "column": "c", "method": "hnsw"}),
               ("DELETE", f"{EXT}/vector/indexes/public/x?confirm=x", None)]
    for who, h in (("Viewer", viewer), ("token without lakebase.manage", reader)):
        codes = [client.request(m, p, headers=h, json=b).status_code for m, p, b in changes]
        check(f"access: {who} is refused on every change", all(c in (401, 403) for c in codes), str(codes))
    check("access: a token with lakebase.read can read the catalogue and the wizard lists", client.get(EXT, headers=reader).status_code == 200 and client.get(f"{EXT}/vector/columns", headers=reader).status_code == 200)
    check("access: a token without lakebase scopes sees nothing", client.get(EXT, headers=token(owner, scopes=["sql.read"])).status_code == 403)
    check("access: the hstore install by the refused callers did nothing", "hstore" not in items(client, admin, state="installed"))
    actions = {r["action"] for r in settings_store.query_audit(None, None, None, 500, 0)["items"]}
    wanted = {"lakebase.extension.install", "lakebase.extension.drop", "lakebase.extension.update", "lakebase.extension.preload", "lakebase.extension.restart", "lakebase.extension.stats_reset",
              "lakebase.vector_index.create", "lakebase.vector_index.drop"}
    check("audit: every kind of change is recorded", wanted <= actions, str(wanted - actions))
    rows = [r for r in settings_store.query_audit(None, None, None, 500, 0)["items"] if r["action"].startswith("lakebase.extension.") or r["action"].startswith("lakebase.vector_index.")]
    check("audit: failed attempts are recorded as failed and nothing secret is in the details", any(r["outcome"] == "failed" for r in rows) and "password" not in str(rows).lower())

    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        for name in (SECOND, PRIMARY):
            try:
                instances.get(name).engine.stop()
            except Exception:  # noqa: BLE001 - the instance may not exist or may already be stopped
                pass
        sys.stdout.flush()
        shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)  # worker threads of the app may outlive the checks
