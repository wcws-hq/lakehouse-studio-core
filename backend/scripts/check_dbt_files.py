#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the dbt editor (files, sources, check, delete) with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_dbt_files.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME with a small dbt project and a DuckDB warehouse that holds one table.
An Editor, an Analyst, a Viewer and a Data Engineer (catalog.write, no code.execute) check:

  paths        `..`, absolute and Windows paths, backslashes, hidden, reserved and top-level files, other folders and extensions, bad names, a link to the outside (folder and
               file), non-UTF-8 content, NUL, and a file over the size cap are refused on every route and write nothing
  access       everybody reads the list and a file; create, change, delete, check and the source builder are 403 for the Analyst and Viewer, and each write by the
               Editor is audited; a read-only environment refuses writes with its own message
  files        create, read, list, change (a repeat of the same text changes nothing), delete; a taken name in any letter case, a model or seed name used elsewhere in the project
               and a name the manifest knows are 409; no temporary file is left behind
  etag         a stale etag is 409 with a clear message and writes nothing, also on delete; of eight saves racing from one etag exactly one wins
  manifest     the explorer shows a new model and source right after the write, and not after the delete; a project that stops parsing is reported in the answer
  sources      the builder makes a new file, appends a table to the file that declares the source and keeps its comments, and refuses a repeated table, another schema and
               freshness without a timestamp
  dependants   the impact route lists what reads a source or model, the delete is 409 until confirmed, and a macro lists its callers
  validate     a good model compiles and shows its SQL; a Jinja error, an unknown source, a duplicate name, a YAML syntax error and an SQL error each answer a readable issue (with
               the line where there is one); nothing of it reaches the project or its manifest
"""
import atexit
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from unittest import mock

HOME = tempfile.mkdtemp(prefix="lh-dbtfiles-")
OUTSIDE = tempfile.mkdtemp(prefix="lh-dbtfiles-outside-")
atexit.register(shutil.rmtree, HOME, True)  # registered before the app is imported, so it runs after the app's own exit hooks
atexit.register(shutil.rmtree, OUTSIDE, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import dbtfiles  # noqa: E402
from app.env import clone  # noqa: E402
from app.main import app  # noqa: E402
from app.paths import dbt_dir, duckdb_file  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
PROJECT = dbt_dir()


def check(name: str, ok: bool, detail: object = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{str(detail)[:400]}]" if detail != "" and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> dict[str, str]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='dbt files check', lifetime_days=1, all_permissions=True, allow_admin=False)[1]}"}


def seed_project() -> None:
    clone.provision_dbt(PROJECT)
    (PROJECT / "profiles.yml").write_text(f"lakehouse:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: {duckdb_file()}\n      schema: main\n")
    con = duckdb.connect(str(duckdb_file()))
    con.execute("create schema depot")
    con.execute("create table depot.products as select i as id, 'sku-' || i as sku, i * 1.5 as price from range(1, 21) t(i)")
    con.close()
    (PROJECT / "models" / "sources").mkdir(parents=True)
    (PROJECT / "models" / "sources" / "depot.yml").write_text(
        "version: 2\n\n# the warehouse tables the depot team loads\nsources:\n  - name: depot  # keep this comment\n    schema: depot\n    tables:\n      - name: products\n")
    (PROJECT / "macros" / "cents.sql").write_text("{% macro cents(col) %}round({{ col }} * 100)::bigint{% endmacro %}\n")


def listed(c: TestClient, h: dict[str, str]) -> set[str]:
    return {f["path"] for f in c.get("/api/dbt/files", headers=h).json()["files"]}


def resource_names(c: TestClient, h: dict[str, str]) -> set[str]:
    body = c.get("/api/dbt/resources", headers=h).json()
    return {r["name"] for r in body} if isinstance(body, list) else set()  # a project that does not parse answers its error instead


def main() -> int:
    seed_project()
    c = TestClient(app)
    ed = person("ed@example.com", "Editor")
    an = person("an@example.com", "Analyst")
    vw = person("vi@example.com", "Viewer")
    de = person("de@example.com", "Data Engineer")
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    adm = {"Authorization": f"Bearer {settings_store.create_token(owner['id'], creator=owner, comment='dbt files check', lifetime_days=1, all_permissions=True, allow_admin=True)[1]}"}

    def post(h, path, content, **kw):
        return c.post("/api/dbt/files", headers=h, json={"path": path, "content": content, **kw})

    def put(h, path, content, etag):
        return c.put("/api/dbt/files", headers=h, json={"path": path, "content": content, "etag": etag})

    def read(h, path):
        return c.get("/api/dbt/files/content", headers=h, params={"path": path})

    def delete(h, path, etag, **q):
        return c.delete("/api/dbt/files", headers=h, params={"path": path, "etag": etag, **q})

    def tree() -> set[str]:
        return {str(p.relative_to(PROJECT)) for p in PROJECT.rglob("*") if p.is_file() and not p.is_symlink() and "target" not in p.parts and "logs" not in p.parts}

    before = tree()

    # ---- paths
    (OUTSIDE_FILE := Path(OUTSIDE) / "secret.sql").write_text("select 'outside'")
    os.symlink(OUTSIDE, PROJECT / "models" / "escape")
    os.symlink(OUTSIDE_FILE, PROJECT / "models" / "link.sql")
    bad = ["../x.sql", "/etc/passwd", "models/../../x.sql", "models/a/../b.sql", "models\\x.sql", "C:/x.sql", "~/x.sql", "dbt_project.yml", "profiles.yml", "target/manifest.json",
           "logs/dbt.log", "models/.hidden.sql", "models/.git/x.sql", "models/target/x.sql", "models/dbt_packages/x.sql", "models/x.exe", "models/x.py", "models/x", "models/",
           "models", "seeds/x.sql", "macros/x.csv", "snapshots/x.csv", "models/a b.sql", "models/1x.sql", "models/x-y.sql", "models//x.sql", "models/./x.sql", "analyses/x.sql",
           "models/escape/secret.sql", "models/link.sql", "models/\u202ex.sql", "models/x\x00.sql", "m/" + "a/" * 8 + "x.sql", "models/" + "x" * 64 + ".sql", "models/" + "a" * 250 + ".sql", ""]
    codes = {p: (post(ed, p, "select 1").status_code, read(ed, p).status_code) for p in bad}
    check("paths: every hostile or unsupported path is refused (4xx, never 2xx or 5xx) for create and read", all(400 <= a < 500 and 400 <= b < 500 for a, b in codes.values()), codes)
    check("paths: nothing was written by those attempts", tree() == before, tree() ^ before)
    check("paths: the list leaves out links, hidden and reserved names", not any("escape" in p or "link" in p for p in listed(c, ed)))
    big = post(ed, "models/big.sql", "-- " + "x" * (dbtfiles.MAX_BYTES + 1))
    check("paths: content over the cap is refused and nothing is made", big.status_code in (413, 422) and "models/big.sql" not in tree())
    check("paths: NUL in the content is 422", post(ed, "models/nul.sql", "select 1\x00").status_code == 422)
    (PROJECT / "models" / "latin.sql").write_bytes(b"select '\xe9'")
    check("paths: a file that is not UTF-8 is 415, not a 500", read(ed, "models/latin.sql").status_code == 415)
    (PROJECT / "models" / "latin.sql").unlink()
    os.unlink(PROJECT / "models" / "escape")
    os.unlink(PROJECT / "models" / "link.sql")

    # ---- access
    lst = {n: c.get("/api/dbt/files", headers=h) for n, h in (("ed", ed), ("an", an), ("vw", vw), ("de", de))}
    check("access: every signed-in role reads the list and a file", all(r.status_code == 200 for r in lst.values()) and all(read(h, "models/sources/depot.yml").status_code == 200 for h in (ed, an, vw, de))
          and c.get("/api/dbt/files").status_code == 401 and read(ed, "models/sources/depot.yml").json()["etag"])
    denied = []
    for who, h in (("analyst", an), ("viewer", vw)):
        got = [post(h, "models/nope.sql", "select 1").status_code, put(h, "models/sources/depot.yml", "x: 1", "0" * 32).status_code, delete(h, "macros/cents.sql", "0" * 32).status_code,
               c.post("/api/dbt/files/validate", headers=h, json={"path": "models/nope.sql", "content": "select 1"}).status_code,
               c.post("/api/dbt/sources/render", headers=h, json={"name": "x", "tables": [{"name": "t"}]}).status_code]
        if got != [403] * 5:
            denied.append((who, got))
    check("access: Analyst and Viewer cannot create, change, delete, check or build a source (403 each)", not denied, denied)
    check("access: nothing was written by the refused calls", tree() == before)

    # ---- files: create, read, change
    first = post(ed, "models/staging/stg_products.sql", "{{ config(materialized='view') }}\n\nselect * from {{ source('depot', 'products') }}\n")
    j = first.json()
    check("files: create answers the file, its etag, and the model dbt now knows", first.status_code == 200 and j["etag"] and j["parse_error"] is None
          and [r["resource_type"] for r in j["resources"]] == ["model"] and j["resources"][0]["name"] == "stg_products", first.text[:500])
    check("manifest: the explorer shows the new model right after the write, and the list and the file agree", "stg_products" in resource_names(c, ed)
          and "models/staging/stg_products.sql" in listed(c, vw) and read(an, "models/staging/stg_products.sql").json()["content"].startswith("{{ config"))
    check("files: no temporary file is left behind", not [p for p in PROJECT.rglob(".lh-*")])
    check("files: a taken name is 409 in any letter case; so is a model of that name in another folder",
          post(ed, "models/staging/stg_products.sql", "select 2").status_code == 409 and post(ed, "models/staging/STG_Products.sql", "select 2").status_code == 409
          and post(ed, "models/marts/stg_products.sql", "select 2").status_code == 409 and post(ed, "seeds/stg_products.csv", "a\n1\n").status_code == 409)
    r = put(ed, "models/staging/stg_products.sql", "select id, sku from {{ source('depot', 'products') }}\n", j["etag"])
    check("files: a change with the right etag is saved and the etag moves", r.status_code == 200 and r.json()["changed"] and r.json()["etag"] != j["etag"], r.text[:300])
    again = put(ed, "models/staging/stg_products.sql", "select id, sku from {{ source('depot', 'products') }}\n", r.json()["etag"])
    check("files: saving the same text again changes nothing", again.status_code == 200 and again.json()["changed"] is False and again.json()["etag"] == r.json()["etag"])
    audit = settings_store.query_audit(None, None, "dbt.file", 50, 0)
    actions = [row["action"] for row in audit["items"]] if isinstance(audit, dict) and "items" in audit else []
    check("access: each write by the Editor is audited (create, update)", "dbt.file.create" in actions and "dbt.file.update" in actions, audit if not actions else actions)

    # ---- etag
    old = r.json()["etag"]
    (PROJECT / "models" / "staging" / "stg_products.sql").write_text("select 1 as id\n")  # someone else edits on disk
    stale = put(ed, "models/staging/stg_products.sql", "select 99 as id\n", old)
    check("etag: a save from an old etag is 409 with a message that says what to do, and writes nothing",
          stale.status_code == 409 and "changed by someone else" in stale.json()["detail"] and (PROJECT / "models/staging/stg_products.sql").read_text() == "select 1 as id\n", stale.text)
    check("etag: delete with an old etag is 409 and keeps the file", delete(ed, "models/staging/stg_products.sql", old).status_code == 409 and (PROJECT / "models/staging/stg_products.sql").exists())
    cur = read(ed, "models/staging/stg_products.sql").json()["etag"]
    results: list[int] = []

    def racer(i: int) -> None:
        results.append(c.put("/api/dbt/files", headers=ed, json={"path": "models/staging/stg_products.sql", "content": f"select {i + 10} as id\n", "etag": cur}).status_code)

    threads = [threading.Thread(target=racer, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check("etag: of eight saves racing from one etag exactly one wins", sorted(results) == [200] + [409] * 7, results)

    # ---- sources
    spec = {"name": "depot", "schema": "depot", "tables": [{"name": "vendors", "description": "Who sells", "loaded_at_field": "updated_at",
                                                            "freshness": {"warn_after": {"count": 1, "period": "day"}, "error_after": {"count": 3, "period": "day"}},
                                                            "columns": [{"name": "id"}, {"name": "name", "description": "Vendor name"}]}]}
    m = c.post("/api/dbt/sources/render", headers=ed, json=spec)
    mj = m.json()
    check("sources: a table is appended to the file that already declares the source, with its comments kept and the etag to save against",
          m.status_code == 200 and mj["path"] == "models/sources/depot.yml" and mj["exists"] and mj["added_tables"] == ["vendors"] and "# keep this comment" in mj["content"]
          and "# the warehouse tables the depot team loads" in mj["content"] and "- name: vendors" in mj["content"] and "warn_after: {count: 1, period: day}" in mj["content"]
          and mj["etag"] == read(ed, "models/sources/depot.yml").json()["etag"], m.text[:600])
    check("sources: rendering writes nothing", "vendors" not in (PROJECT / "models/sources/depot.yml").read_text())
    check("sources: a repeated table, another schema and freshness without a timestamp are refused",
          c.post("/api/dbt/sources/render", headers=ed, json={**spec, "tables": [{"name": "products"}]}).status_code == 422
          and c.post("/api/dbt/sources/render", headers=ed, json={**spec, "schema": "other"}).status_code == 422
          and c.post("/api/dbt/sources/render", headers=ed, json={**spec, "tables": [{"name": "t", "freshness": {"warn_after": {"count": 1, "period": "day"}}}]}).status_code == 422
          and c.post("/api/dbt/sources/render", headers=ed, json={**spec, "name": "bad name"}).status_code == 422)
    fresh = c.post("/api/dbt/sources/render", headers=ed, json={"name": "erp", "tables": [{"name": "orders", "columns": [{"name": "id"}]}]}).json()
    check("sources: a new source goes to models/sources/<name>.yml and defaults its schema to its name", fresh["path"] == "models/sources/erp.yml" and not fresh["exists"] and fresh["etag"] is None
          and "schema: erp" in fresh["content"] and fresh["content"].startswith("version: 2"))
    saved = put(ed, mj["path"], mj["content"], mj["etag"])
    check("sources: saving the built text makes the source known at once", saved.status_code == 200 and saved.json()["parse_error"] is None
          and {x["name"] for x in saved.json()["resources"]} >= {"depot.vendors", "depot.products"}, saved.text[:400])
    check("manifest: the source shows in the explorer without a reload", {"products", "vendors"} <= {r["name"].split(".")[-1] for r in c.get("/api/dbt/resources", headers=ed).json() if r["resource_type"] == "source"})

    # ---- dependants and delete
    mart = post(ed, "models/marts/vendor_stock.sql", "select v.id from {{ ref('stg_products') }} p join {{ source('depot', 'vendors') }} v on true\n")
    check("files: a second model is created", mart.status_code == 200 and mart.json()["parse_error"] is None, mart.text[:400])
    imp = c.get("/api/dbt/files/impact", headers=vw, params={"path": "models/staging/stg_products.sql"}).json()
    check("dependants: the impact lists what reads a model", [d["name"] for d in imp["dependants"]] == ["vendor_stock"] and [x["name"] for x in imp["removes"]] == ["stg_products"], imp)
    imp_src = c.get("/api/dbt/files/impact", headers=ed, params={"path": "models/sources/depot.yml"}).json()
    check("dependants: the impact of a sources file lists the models that read its tables", [d["name"] for d in imp_src["dependants"]] == ["vendor_stock"], imp_src)
    etag = read(ed, "models/staging/stg_products.sql").json()["etag"]
    refused = delete(ed, "models/staging/stg_products.sql", etag)
    check("dependants: deleting a model that others read is 409 and names them, and the file stays", refused.status_code == 409 and "vendor_stock" in refused.json()["detail"]
          and (PROJECT / "models/staging/stg_products.sql").exists())
    done = delete(ed, "models/staging/stg_products.sql", etag, confirm_dependants="true")
    check("dependants: with the confirmation it is deleted, the empty folder goes, and the manifest no longer lists it", done.status_code == 200 and done.json()["deleted"]
          and not (PROJECT / "models/staging").exists() and "stg_products" not in resource_names(c, ed), done.text[:300])
    check("dependants: the project that no longer parses is reported in the answer, not as a failure", done.json()["parse_error"] and "stg_products" in done.json()["parse_error"], done.text[:300])
    mart_etag = read(ed, "models/marts/vendor_stock.sql").json()["etag"]
    gone = delete(ed, "models/marts/vendor_stock.sql", mart_etag)
    check("manifest: after the dependant goes too the project parses again", gone.status_code == 200 and gone.json()["parse_error"] is None and "vendor_stock" not in resource_names(c, ed), gone.text[:300])
    use_macro = post(ed, "models/uses_cents.sql", "select {{ cents('price') }} as c from {{ source('depot', 'products') }}\n")
    macro_imp = c.get("/api/dbt/files/impact", headers=ed, params={"path": "macros/cents.sql"}).json()
    check("dependants: a macro lists the models that call it", use_macro.status_code == 200 and [d["name"] for d in macro_imp["dependants"]] == ["uses_cents"], macro_imp)
    check("files: deleting a file that is gone is 404", delete(ed, "models/staging/stg_products.sql", "0" * 32).status_code == 404)
    delete(ed, "models/uses_cents.sql", read(ed, "models/uses_cents.sql").json()["etag"])

    # ---- validate
    def validate(path, content, h=adm):  # the owner: the EXPLAIN stage reads the table as the person asking, so an Editor with no grant is checked separately below
        return c.post("/api/dbt/files/validate", headers=h, json={"path": path, "content": content})

    good = validate("models/stg_ok.sql", "select id, sku, price from {{ source('depot', 'products') }}\n").json()
    check("validate: a good model is ok, shows the SQL dbt runs and names the model", good["ok"] and good["issues"] == [] and 'depot"."products' in good["compiled"].replace("'", '"')
          and [r["name"] for r in good["resources"]] == ["stg_ok"], good)
    jinja = validate("models/bad.sql", "select *\nfrom {{ source('depot', 'products' }}\n").json()
    check("validate: a Jinja error is a readable issue with its line", not jinja["ok"] and jinja["stage"] == "parse" and jinja["issues"][0]["line"] == 2 and "unexpected" in jinja["issues"][0]["message"]
          and jinja["issues"][0]["path"] == "models/bad.sql", jinja)
    nosrc = validate("models/bad.sql", "select * from {{ source('depot', 'nothere') }}\n").json()
    check("validate: an unknown source names the source", not nosrc["ok"] and "depot.nothere" in nosrc["issues"][0]["message"], nosrc)
    noref = validate("models/bad.sql", "select * from {{ ref('nothere') }}\n").json()
    check("validate: an unknown ref names the model", not noref["ok"] and "nothere" in noref["issues"][0]["message"], noref)
    dup_after = post(ed, "models/stg_ok.sql", "select 1 as id\n")
    dupj = validate("models/other/stg_ok.sql", "select 1 as id\n").json()
    check("validate: a duplicate model name is an issue that names both files", dup_after.status_code == 200 and not dupj["ok"] and "stg_ok" in dupj["issues"][0]["message"] and "models/stg_ok.sql" in dupj["issues"][0]["message"], dupj)
    delete(ed, "models/stg_ok.sql", read(ed, "models/stg_ok.sql").json()["etag"])
    syn = validate("models/bad.sql", "selct id from {{ source('depot', 'products') }}\n").json()
    check("validate: an SQL syntax error is found without running the model and says so", not syn["ok"] and syn["stage"] == "compile" and "rejected" in syn["issues"][0]["message"]
          and syn["compiled"], syn)
    col = validate("models/bad.sql", "select nothere from {{ source('depot', 'products') }}\n").json()
    check("validate: a missing column is found too", not col["ok"] and "nothere" in col["issues"][0]["message"], col)
    ybad = validate("models/bad.yml", "version: 2\nsources:\n  - name: x\n   schema: y\n").json()
    check("validate: a YAML syntax error is reported with its line, without starting dbt", not ybad["ok"] and ybad["stage"] == "yaml" and ybad["issues"][0]["line"] in (3, 4), ybad)
    yprop = validate("models/bad.yml", "version: 2\nsources:\n  - name: x\n    schemaa: y\n    tables: []\n").json()
    check("validate: an unknown property is dbt's own message", not yprop["ok"] and "schemaa" in yprop["issues"][0]["message"], yprop)
    okyml = validate("models/new_sources.yml", "version: 2\nsources:\n  - name: extra\n    schema: depot\n    tables:\n      - name: products\n").json()
    check("validate: a good YAML file is ok", okyml["ok"] and okyml["resources"] and okyml["resources"][0]["resource_type"] == "source", okyml)
    tree_before, manifest_before = tree(), (PROJECT / "target" / "manifest.json").stat().st_mtime
    validate("models/stg_ok.sql", "select id from {{ source('depot', 'products') }}\n")
    validate("models/new_sources.yml", "version: 2\nsources:\n  - name: extra\n    schema: depot\n    tables:\n      - name: products\n")
    check("validate: nothing reached the project or its manifest", tree() == tree_before and (PROJECT / "target" / "manifest.json").stat().st_mtime == manifest_before)
    nogrant = validate("models/stg_ok.sql", "select id from {{ source('depot', 'products') }}\n", ed).json()
    check("validate: a person without SELECT on the table gets a readable refusal, not the table's rows or a 500", not nogrant["ok"] and nogrant["stage"] == "compile"
          and "not allowed to read" in nogrant["issues"][0]["message"], nogrant)
    check("validate: a path outside the project is refused", validate("../x.sql", "select 1").status_code == 422)

    # ---- read-only environment
    with mock.patch("app.routers.dbt_files.env_runtime.write_block_reason", return_value="prod is read-only, so editing dbt files is not allowed."):
        ro = [post(ed, "models/ro.sql", "select 1"), put(ed, "models/sources/depot.yml", "x", "0" * 32), delete(ed, "macros/cents.sql", "0" * 32)]
        files_ro = c.get("/api/dbt/files", headers=ed).json()
    check("access: a read-only environment refuses every write with its own message and still lists the files",
          all(x.status_code == 403 and "read-only" in x.json()["detail"] for x in ro) and files_ro["read_only"] and "models/ro.sql" not in tree(), [x.text for x in ro])
    check("access: a writable environment reports no read-only reason", c.get("/api/dbt/files", headers=ed).json()["read_only"] is None)

    print(f"\n{len(failures)} failures" if failures else "\nall checks passed")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
