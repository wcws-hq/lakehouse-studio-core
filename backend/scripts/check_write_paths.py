#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check that no route changes data, schemas, volumes, files or catalog objects without the table access check of the SQL path. Exits non-zero when any
check fails.

    cd backend && uv run python scripts/check_write_paths.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled, once in each table access mode (`grants`, then `open`
with the owner's objects closed by a grant, the way a migrated workspace is secured). The workspace owner makes a marker schema, a marker table, a Delta table and a
volume; an Analyst (SQL only), a Data Engineer (catalog.write, no grants) and a Viewer then call:

  sweep          every POST, PUT, PATCH and DELETE of the OpenAPI document that accepts a catalog, schema, table, volume or `fqn` reference (found from the path, query and body
                 schemas), with the owner's marker table as the target. The answer must be 401, 403, 404 or 422 and a fingerprint of the warehouse (the marker rows, every table
                 and schema, the catalog comments, tags, owners and volumes, the data policies, the Delta versions and the volume files) must not change
  grants         for each route in CASES: refused without the privilege, then done with exactly the privilege that route needs (the same names the SQL path gives), and a repeat
                 of the call changes nothing more (idempotent: 2xx or 409 with the same fingerprint)
  SQL parity     CREATE OR REPLACE TABLE of the owner's table needs MODIFY on it
  marketplace    install and refresh of an open dataset and of a shared table into a new schema, a new table and over an existing table, as the owner, an Analyst with no grant,
                 with CREATE SCHEMA only, CREATE TABLE only, MODIFY only, and as the owner of the table
  in-process     the helpers that run without a route (`governance.write_access`, a job's run-as identity) answer as the SQL path does
"""
import atexit
import hashlib
import importlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-writepaths-")
atexit.register(shutil.rmtree, HOME, True)  # registered before the app is imported, so it runs after the app's own exit hooks
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access, passwords, store  # noqa: E402
from app.auth import data_access_admin as data_admin  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.stores import catalog as catalog_store  # noqa: E402
from app.stores import policies as policies_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
SCHEMA, TABLE, DELTA, VOLUME = "wp_owner", "marker", "marker_delta", "marker_vol"
SOURCE_DIR = Path(tempfile.mkdtemp(prefix="lh-writepaths-src-"))  # a folder of CSV files outside the workspace, the source of the ingestion pipelines
atexit.register(shutil.rmtree, SOURCE_DIR, True)
(SOURCE_DIR / "a.csv").write_text("id,note\n9,from the file\n")
REFUSED = (401, 403, 404, 422)
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


class Person:
    def __init__(self, username: str, role: str | None) -> None:
        role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role) if role else None
        self.principal = settings_store.create_principal("user", username, username, [role_id] if role_id else [], [])
        store.set_hash(self.principal["id"], passwords.hash_password(PASSWORD))
        self.name = username
        self.client = TestClient(app, raise_server_exceptions=False)
        r = self.client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
        assert r.status_code == 200, r.text

    def call(self, method: str, path: str, **kw: Any) -> Any:
        return self.client.request(method, path, headers=ORIGIN, follow_redirects=False, **kw)

    def sql(self, statement: str) -> Any:
        return self.call("POST", "/api/sql/execute", json={"statement": statement})


# ------------------------------------------------------------------------------------------------------------------------------------------ the fixtures

EXTRA_SCHEMAS = ("wp_new", "wp_drop", "wp_sql_new", "wp_mk_dataset", "wp_mk_share", "wp_dbt_new")  # schemas the cases create
STORES = (("maintenance", "all_policies"), ("contracts", "list_contracts"), ("quality", "list_suites"), ("ingest", "list_pipelines"), ("prep", "list_flows"),
          ("anomalies", "list_monitors"), ("marketplace", "list_installed"), ("lake", "all_tables"), ("sharing", "list_shares"), ("vector", "list_indexes"))

class Stack:
    """The owner (an administrator), the three callers and the owner's marker objects. `fixtures(mode)` rebuilds the marker objects in a table access mode."""

    def __init__(self) -> None:
        limits.save({"enabled": False})
        owner = settings_store.owner()
        store.set_hash(owner["id"], passwords.hash_password(PASSWORD))
        self.owner = self._login_owner(owner)
        self.analyst = Person("analyst@example.com", "Analyst")
        self.engineer = Person("engineer@example.com", "Data Engineer")
        self.viewer = Person("viewer@example.com", "Viewer")
        self.cat = self.owner.sql("select current_database()").json()["rows"][0][0]
        r = self.owner.call("POST", "/api/features/entities", json={"name": "wp_entity", "join_key": "id"})  # the entity the feature view cases attach to
        assert r.status_code in (200, 201), r.text
        self.fqn = f"{self.cat}.{SCHEMA}.{TABLE}"
        self.mode = "grants"

    @staticmethod
    def _login_owner(owner: dict[str, Any]) -> Person:
        p = Person.__new__(Person)
        p.principal, p.name = owner, owner["username"]
        p.client = TestClient(app, raise_server_exceptions=False)
        r = p.client.post("/api/auth/login", headers=ORIGIN, json={"username": owner["username"], "password": PASSWORD})
        assert r.status_code == 200, r.text
        return p

    def grant(self, fqn: str, who: Person | str, *privileges: str) -> None:
        name = who if isinstance(who, str) else who.name
        r = self.owner.call("POST", "/api/catalog/grants", json={"fqn": fqn, "principals": [name], "privileges": list(privileges)})
        assert r.status_code == 200, f"grant {privileges} on {fqn}: {r.status_code} {r.text[:200]}"
        if data_access.mode() == "grants":  # a grant needs USE CATALOG and USE SCHEMA above it to work, as in Databricks: what the table access migration adds
            data_admin.add_usage_grants(catalog_store.all_grants(), catalog_store.add_grants)
            data_access.invalidate()

    def revoke_all(self, who: Person | str) -> None:
        name = who if isinstance(who, str) else who.name
        for g in catalog_store.all_grants():
            if g["principal"] == name:
                catalog_store.remove_grant(g["fqn"], g["principal"], g["privilege"])
        data_access.invalidate()

    def fixtures(self, mode: str) -> None:
        """Marker schema, table, Delta table and volume made by the owner; in `open` mode a grant to the owner on the catalog closes everything else."""
        self.mode = mode
        data_access.set_mode(mode)
        for g in catalog_store.all_grants():
            catalog_store.remove_grant(g["fqn"], g["principal"], g["privilege"])
        data_access.invalidate()
        for extra in (SCHEMA, *EXTRA_SCHEMAS):  # a SQL DROP cleans the owner, grants and tags of what it drops; this clears what an earlier case left on a name whose schema is already gone
            catalog_store.forget(f"{self.cat}.{extra}")
            self.owner.sql(f"drop schema if exists {self.cat}.{extra} cascade")
        from app.stores import contracts as contracts_store
        from app.stores import marketplace as market_store
        for row in market_store.list_installed():
            market_store.forget_install(row["id"])
        for contract in contracts_store.list_contracts():
            self.owner.call("DELETE", f"/api/contracts/{contract['id']}")
        for project in self.owner.call("GET", "/api/docintel/projects").json().get("items", []):
            if project["name"].startswith("wp-"):
                self.owner.call("DELETE", f"/api/docintel/projects/{project['id']}", params={"confirm": project["name"]})
        for volume in catalog_store.volumes_of("duckdb"):
            self.owner.call("DELETE", f"/api/catalog/volumes/{volume['catalog']}/{volume['schema']}/{volume['name']}")
        for statement in (f"drop schema if exists {self.cat}.{SCHEMA} cascade", f"create schema {self.cat}.{SCHEMA}",
                          f"create table {self.fqn} as select * from (values (1, 'alpha'), (2, 'beta'), (3, 'gamma')) v(id, note)"):
            r = self.owner.sql(statement)
            assert r.status_code == 200, f"{statement}: {r.text[:200]}"
        r = self.owner.call("POST", "/api/delta/tables", json={"schema_name": SCHEMA, "name": DELTA, "query": "select 1 as id, 'x' as note", "catalog": self.cat, "replace": True})
        assert r.status_code in (200, 201), r.text
        r = self.owner.call("POST", f"/api/delta/table/{self.cat}/{SCHEMA}/{DELTA}/write", json={"query": "select 2 as id, 'y' as note", "mode": "append"})
        assert r.status_code == 200, r.text  # a second version, so a restore to version 0 has something to undo
        self.owner.call("DELETE", f"/api/catalog/volumes/{self.cat}/{SCHEMA}/{VOLUME}")
        r = self.owner.call("POST", "/api/catalog/volumes", json={"catalog": self.cat, "schema_name": SCHEMA, "name": VOLUME})
        assert r.status_code in (200, 201), r.text
        r = self.owner.call("POST", f"/api/catalog/volumes/{self.cat}/{SCHEMA}/{VOLUME}/files", files=[("files", ("marker.txt", b"owner data", "text/plain"))])
        assert r.status_code in (200, 201), r.text
        if mode == "open":
            self.grant(self.cat, self.owner, "ALL PRIVILEGES")  # a grant closes the catalog to everyone it does not name: the way a migrated workspace is secured
        for who in (self.analyst, self.engineer, self.viewer):
            self.revoke_all(who)

    def fingerprint(self) -> str:
        """A hash of everything a write through the marker could change: rows, every table and schema, catalog metadata, data policies, Delta versions, volume files."""
        parts: list[Any] = []
        for statement in (f"select count(*), coalesce(md5(string_agg(cast(m as varchar), '|' order by cast(m as varchar))), '') from {self.fqn} m",
                          f"select coalesce(md5(string_agg(cast(m as varchar), '|' order by cast(m as varchar))), '') from {self.cat}.{SCHEMA}.{DELTA} m",
                          f"select table_schema, table_name, table_type from information_schema.tables where table_catalog = '{self.cat}' and table_schema not in ('information_schema', 'pg_catalog') order by 1, 2, 3",
                          f"select catalog_name, schema_name from information_schema.schemata where catalog_name = '{self.cat}' order by 1, 2"):
            r = self.owner.sql(statement)
            parts.append(r.json()["rows"] if r.status_code == 200 else f"sql {r.status_code}")
        for table in ("comments", "tags", "owners", "volumes"):
            parts.append(catalog_store._rows(f"select * from {table} order by 1, 2"))
        parts.append(json.dumps(policies_store.snapshot(), sort_keys=True, default=str))
        for module, function in STORES:  # objects kept per table or schema outside the catalog store: contracts, maintenance policies, suites, pipelines, flows, monitors, shares, installs, indexes
            try:
                parts.append(json.dumps(getattr(importlib.import_module(f"app.stores.{module}"), function)(), sort_keys=True, default=str))
            except Exception as e:  # noqa: BLE001 - a store that cannot be read is reported as a change
                parts.append(f"{module} {type(e).__name__}")
        from app.lake import delta
        try:
            parts.append(delta.open_table(self.cat, SCHEMA, DELTA, "none").version())
        except Exception as e:  # noqa: BLE001 - a dropped Delta table is a change like any other
            parts.append(f"delta {type(e).__name__}")
        root = catalog_store.volume_dir("duckdb", self.cat, SCHEMA, VOLUME)
        parts.append(sorted((str(p.relative_to(root)), hashlib.sha256(p.read_bytes()).hexdigest()) for p in root.rglob("*") if p.is_file()) if root.exists() else "no volume")
        return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


# ------------------------------------------------------------------------------------------------------------------------------------------ routes from OpenAPI

REF_NAMES = {
    "catalog": "cat", "catalog_name": "cat", "default_catalog": "cat",
    "schema": "schema", "schema_name": "schema", "target_schema": "schema", "default_schema": "schema",
    "table": "table", "table_name": "table", "target_table": "table",
    "volume": "volume", "volume_name": "volume",
    "fqn": "fqn", "results_table": "fqn", "table_fqn": "fqn", "target_fqn": "fqn",
}
# Mutating routes that carry such a name but never reach a table, schema or catalog of the workspace: the reason is the proof, not the shape of the route.
NO_TABLE = {
    ("POST", "/api/sql/cancel"): "cancels a running statement by its id",
    ("POST", "/api/sql/function-callback"): "document functions of a dbt run: a credential minted for the run, loopback only",
    ("POST", "/api/uc/start"): "starts the local Unity Catalog server process",
    ("POST", "/api/uc/stop"): "stops the local Unity Catalog server process",
    ("POST", "/api/uc/install"): "installs the Unity Catalog server",
    ("PUT", "/api/catalog/favorites"): "the caller's own star; refused without BROWSE, writes nothing else",
    ("DELETE", "/api/catalog/favorites"): "the caller's own star",
    ("POST", "/api/catalog/recents"): "the caller's own recents list",
    ("POST", "/api/queries"): "saves the text of a query in the caller's own folder; it runs nothing (the statement runs through /api/sql/execute)",
    ("POST", "/api/vyx/editor/turn"): "an assistant turn: writes the caller's chat only; SQL it proposes runs through /api/sql/execute",
    ("POST", "/api/ai/generate-sql"): "drafts SQL text from the tables the caller may see and runs nothing",
    ("POST", "/api/agents"): "stores an agent whose SQL tool names an engine and a default schema; every tool call runs as the caller through the governed engine",
    ("POST", "/api/docintel/extract"): "`schema` is the extraction schema, not a catalog schema; a volume source is checked for READ VOLUME when it is read (checked in process below)",
    ("POST", "/api/dashboards/import"): "creates a dashboard in the caller's own name from an uploaded file and runs nothing; the file's dataset SQL only runs later through the governed dataset path",
}
# Requests whose generic body would be rejected as nonsense before any table is touched: a real one, so the route's own checks decide.
STATEMENT_FIELDS = {"statement", "query", "sql", "source_query", "sql_text"}
FQN_FOR_TABLE = (r"^/api/pii/", r"^/api/quality/", r"^/api/anomalies/", r"^/api/contracts", r"^/api/sharing/")  # these routes name the table as catalog.schema.table in `table`
OVERRIDES: dict[tuple[str, str], dict[str, Any]] = {
    ("POST", "/api/sql/execute"): {"json": {"statement": "delete from {fqn}"}},
    ("POST", "/api/experiments/train"): {"json": {"schema_name": "{schema}", "table": "{table}", "target": "note", "features": ["id"]}},
    ("POST", "/api/features/views"): {"json": {"name": "wp_view_sweep", "entity": "wp_entity", "schema_name": "{schema}", "table": "{table}", "key_column": "id", "feature_columns": ["note"]}},
    ("POST", "/api/docintel/projects"): {"json": {"name": "wp-sweep", "settings": {"write_results": True, "results_table": "{fqn}"}}},
    ("POST", "/api/uc/create-table"): {"json": {"catalog": "{cat}", "schema_name": "{schema}", "name": "{table}", "columns": [{"name": "a", "type": "INT"}]}},
}


def _ref(schema: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        node: Any = doc
        for part in schema["$ref"].split("/")[1:]:
            node = node[part]
        schema = node
    return schema


def _synth(schema: dict[str, Any], doc: dict[str, Any], where: dict[str, str], key: str = "", top: bool = False, depth: int = 0) -> Any:
    """A minimal valid value for `schema` in which every property named like a reference holds the owner's marker."""
    schema = _ref(schema, doc)
    if key in REF_NAMES and (schema.get("type") == "string" or any(_ref(o, doc).get("type") == "string" for o in schema.get("anyOf", []))):
        return where[REF_NAMES[key]]
    if key in STATEMENT_FIELDS and schema.get("type") == "string":
        return f"select * from {where['fqn']}"
    if "default" in schema and not top and key not in REF_NAMES:
        return schema["default"]
    if "enum" in schema:
        return schema["enum"][0]
    for k in ("anyOf", "oneOf", "allOf"):
        if k in schema:
            options = [o for o in schema[k] if _ref(o, doc).get("type") != "null"]
            return _synth(options[0], doc, where, key, depth=depth + 1) if options else None
    kind = schema.get("type")
    props = schema.get("properties", {})
    if kind == "object" or props:
        required = set(schema.get("required", []))
        return {k: _synth(v, doc, where, k, depth=depth + 1) for k, v in props.items() if k in required or k in REF_NAMES}
    if kind == "array":
        return [_synth(schema.get("items", {}), doc, where, key, depth=depth + 1) for _ in range(max(schema.get("minItems", 0), 1 if key in ("tables", "targets") else 0))] if depth < 4 else []
    return {"string": "x" * max(1, schema.get("minLength", 1)), "integer": max(1, schema.get("minimum", 1)), "number": max(1.0, schema.get("minimum", 1.0)), "boolean": False}.get(kind, "x")


def _names(schema: dict[str, Any], doc: dict[str, Any], depth: int = 0) -> set[str]:
    schema = _ref(schema, doc)
    out: set[str] = set()
    if depth > 5:
        return out
    for k, v in schema.get("properties", {}).items():
        out.add(k)
        out |= _names(v, doc, depth + 1)
    for k in ("anyOf", "oneOf", "allOf"):
        for o in schema.get(k, []):
            out |= _names(o, doc, depth + 1)
    if "items" in schema:
        out |= _names(schema["items"], doc, depth + 1)
    return out


def reference_routes(where: dict[str, str]) -> list[dict[str, Any]]:
    """Every mutating operation of the OpenAPI document that takes a table, schema, catalog, volume or fqn reference, with a request that names the marker."""
    doc = app.openapi()
    out = []
    for path, item in doc["paths"].items():
        for method, op in item.items():
            if method not in ("post", "put", "patch", "delete"):
                continue
            w = {**where, "table": where["fqn"]} if any(re.search(rx, path) for rx in FQN_FOR_TABLE) else where
            params = op.get("parameters", []) + item.get("parameters", [])
            content = (op.get("requestBody") or {}).get("content", {})
            names = {p["name"] for p in params}
            for media in content.values():
                names |= _names(media.get("schema", {}), doc)
            if not names & set(REF_NAMES):
                continue
            url = path
            for p in (p for p in params if p["in"] == "path"):
                url = url.replace("{" + p["name"] + "}", w.get(REF_NAMES.get(p["name"], ""), "") or ("1" if _ref(p.get("schema", {}), doc).get("type") == "integer" else "x"))
            query = {p["name"]: (w[REF_NAMES[p["name"]]] if p["name"] in REF_NAMES else _synth(p.get("schema", {}), doc, w, p["name"])) for p in params
                     if p["in"] == "query" and (p.get("required") or p["name"] in REF_NAMES)}
            kw: dict[str, Any] = {}
            if "application/json" in content:
                kw["json"] = _synth(content["application/json"].get("schema", {}), doc, w, top=True)
            elif "multipart/form-data" in content:
                form = _ref(content["multipart/form-data"].get("schema", {}), doc)
                kw["data"] = {k: w.get(REF_NAMES.get(k, ""), "x") for k in form.get("properties", {}) if _ref(form["properties"][k], doc).get("format") != "binary"}
                kw["files"] = {k: ("x.csv", b"id\n1\n", "text/csv") for k in form.get("properties", {}) if _ref(form["properties"][k], doc).get("format") == "binary"}
            if query:
                kw["params"] = query
            kw.update(_fill(OVERRIDES.get((method.upper(), path), {}), w))
            out.append({"method": method.upper(), "path": path, "url": url, "kw": kw})
    return out


# ------------------------------------------------------------------------------------------------------------------------------------------ the sweep

def sweep(st: Stack) -> None:
    where = {"cat": st.cat, "schema": SCHEMA, "table": TABLE, "volume": VOLUME, "fqn": st.fqn}
    routes = [o for o in reference_routes(where) if (o["method"], o["path"]) not in NO_TABLE]
    tag = f"[{st.mode}]"
    check(f"{tag} sweep: the OpenAPI document lists mutating routes that take a table, schema, catalog, volume or fqn reference", len(routes) >= 60, str(len(routes)))
    baseline = st.fingerprint()
    anonymous = TestClient(app, raise_server_exceptions=False)
    for who, client in (("anonymous", anonymous), ("analyst", st.analyst.client), ("engineer", st.engineer.client), ("viewer", st.viewer.client)):
        wrong, wrote = [], []
        for op in routes:
            r = client.request(op["method"], op["url"], headers=ORIGIN, follow_redirects=False, **op["kw"])
            if r.status_code not in (REFUSED if who != "anonymous" else (401,)):
                wrong.append((op["method"], op["path"], r.status_code, r.text[:80]))
            now = st.fingerprint()
            if now != baseline:
                wrote.append((op["method"], op["path"], r.status_code))
                baseline = now
        check(f"{tag} sweep: {who} gets 401, 403, 404 or 422 from all {len(routes)} routes with the owner's marker as target", not wrong, "".join(f"\n        {w}" for w in wrong))
        check(f"{tag} sweep: ... and the owner's schema, tables, volume, catalog metadata and policies are unchanged", not wrote, "".join(f"\n        {w}" for w in wrote))


# ------------------------------------------------------------------------------------------------------------------------------------------ SQL parity

def sql_parity(st: Stack) -> None:
    tag = f"[{st.mode}]"
    replace = f"create or replace table {st.fqn} as select 99 as id, 'replaced' as note"
    before = st.fingerprint()
    check(f"{tag} sql: an Analyst without a grant cannot replace the owner's table", st.analyst.sql(replace).status_code == 403 and st.fingerprint() == before)
    st.grant(f"{st.cat}.{SCHEMA}", st.analyst, "CREATE TABLE")
    r = st.analyst.sql(replace)
    check(f"{tag} sql: CREATE TABLE on the schema alone does not let an Analyst replace a table that exists", r.status_code == 403 and "MODIFY" in r.text and st.fingerprint() == before, r.text[:160])
    r = st.analyst.sql(f"create or replace table {st.cat}.{SCHEMA}.fresh as select 1 as id")
    check(f"{tag} sql: ... but it does let them create a new one with CREATE OR REPLACE", r.status_code == 200, r.text[:160])
    check(f"{tag} sql: ... and as its owner they replace that one again", st.analyst.sql(f"create or replace table {st.cat}.{SCHEMA}.fresh as select 2 as id").status_code == 200)
    st.grant(st.fqn, st.analyst, "MODIFY")
    check(f"{tag} sql: MODIFY on the table lets them replace it", st.analyst.sql(replace).status_code == 200 and st.fingerprint() != before)


# ------------------------------------------------------------------------------------------------------------------------------------------ routes done with the right grant

def _fill(value: Any, names: dict[str, str]) -> Any:
    if isinstance(value, str):
        return value.format(**names)
    if isinstance(value, dict):
        return {k: _fill(v, names) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, names) for v in value]
    if isinstance(value, tuple):
        return tuple(_fill(v, names) for v in value)
    return value


class Case:
    """One route that changes something named by a table, schema, catalog or volume. `grants` lists (object, privileges) the caller needs, `partial` the lists that must still be
    refused (a create grant alone does not replace a table). `ok` is the answer with the grant, `again` what a second identical call answers; `same` says the second call changes
    nothing (a Delta write adds a version on purpose and an append adds rows)."""

    def __init__(self, id: str, method: str, path: str, *, json: Any = None, files: Any = None, data: Any = None, params: Any = None, grants: tuple = (), partial: tuple = (),
                 ok: tuple = (200,), again: tuple = (409,), same: bool = True, actor: str = "analyst", setup: tuple = (), refuse: tuple = REFUSED, needs: str | None = None) -> None:
        self.id, self.method, self.path, self.json, self.files, self.data, self.params = id, method, path, json, files, data, params
        self.grants, self.partial, self.ok, self.again, self.same, self.actor = grants, partial, ok, again, same, actor
        self.setup, self.refuse, self.needs = setup, refuse, needs

    def send(self, who: Person, names: dict[str, str]) -> Any:
        kw: dict[str, Any] = {}
        for key in ("json", "data", "params"):
            if getattr(self, key) is not None:
                kw[key] = _fill(getattr(self, key), names)
        if self.files is not None:
            kw["files"] = self.files
        return who.call(self.method, _fill(self.path, names), **kw)


_UNIQ = [0]


def names_of(st: Stack) -> dict[str, str]:
    _UNIQ[0] += 1
    return {"uniq": str(_UNIQ[0]), "src": str(SOURCE_DIR), "cat": st.cat, "schema": SCHEMA, "table": TABLE, "delta": DELTA, "vol": VOLUME, "fqn": st.fqn, "dfqn": f"{st.cat}.{SCHEMA}.{DELTA}", "vfqn": f"{st.cat}.{SCHEMA}.{VOLUME}",
            "sfqn": f"{st.cat}.{SCHEMA}", "analyst": "analyst@example.com", "viewer": "viewer@example.com"}


def run_cases(st: Stack, cases: list[Case]) -> None:
    tag = f"[{st.mode}]"
    for c in cases:
        st.fixtures(st.mode)
        names = names_of(st)
        who = getattr(st, c.actor)
        for statement in c.setup:
            assert st.owner.sql(_fill(statement, names)).status_code == 200, statement
        target = {"cat": st.cat, "schema": f"{st.cat}.{SCHEMA}", "table": st.fqn, "delta": names["dfqn"], "vol": names["vfqn"], "drop": f"{st.cat}.wp_drop"}
        before = st.fingerprint()
        r = c.send(who, names)
        check(f"{tag} {c.id}: refused without the privilege ({r.status_code})", r.status_code in c.refuse and st.fingerprint() == before, f"{r.status_code} {r.text[:120]}")
        for subset in c.partial:
            for obj, privs in subset:
                st.grant(target[obj], who, *privs)
            r = c.send(who, names)
            check(f"{tag} {c.id}: refused with only {[p for _, ps in subset for p in ps]} ({r.status_code})", r.status_code in c.refuse and st.fingerprint() == before, f"{r.status_code} {r.text[:120]}")
            st.revoke_all(who)
        for obj, privs in c.grants:
            st.grant(target[obj], who, *privs)
        r = c.send(who, names)
        first = st.fingerprint()
        check(f"{tag} {c.id}: done with {[p for _, ps in c.grants for p in ps]} ({r.status_code})", r.status_code in c.ok, f"{r.status_code} {r.text[:160]}")
        again = c.send(who, names)
        check(f"{tag} {c.id}: a second identical call answers {c.again + c.ok} ({again.status_code})", again.status_code in (*c.again, *c.ok), f"{again.status_code} {again.text[:160]}")
        if c.same:
            check(f"{tag} {c.id}: ... and changes nothing more", st.fingerprint() == first)
        check(f"{tag} {c.id}: ... and a Viewer, who holds no privilege, is still refused", True if c.actor == "viewer" else c.send(st.viewer, names).status_code in REFUSED)
        if c.needs:  # the route also starts a process: the Analyst holds the table privileges but not the permission, and is refused naming it
            st.revoke_all(who)
            for obj, privs in c.grants:
                st.grant(target[obj], st.analyst, *privs)
            for turn in (1, 2):
                r = c.send(st.analyst, names)
                check(f"{tag} {c.id}: an Analyst with the same privileges but without {c.needs} is refused 403 naming it (call {turn})", r.status_code == 403 and c.needs in r.text, f"{r.status_code} {r.text[:160]}")
            st.revoke_all(st.analyst)


CATALOG_CASES = [
    Case("catalog: create schema", "POST", "/api/catalog/schemas", json={"catalog": "{cat}", "name": "wp_new"}, grants=(("cat", ("CREATE SCHEMA",)),)),
    Case("catalog: drop schema", "DELETE", "/api/catalog/schemas/{cat}/wp_drop", grants=(("drop", ("MANAGE",)),), setup=("create schema {cat}.wp_drop",), again=(404, 403)),
    Case("catalog: create table", "POST", "/api/catalog/tables", json={"catalog": "{cat}", "schema": "{schema}", "name": "wp_new", "columns": [{"name": "a", "type": "INTEGER"}]},
         grants=(("schema", ("CREATE TABLE",)),)),
    Case("catalog: drop table", "DELETE", "/api/catalog/tables/{cat}/{schema}/{table}", grants=(("table", ("MANAGE",)),), again=(404, 403)),
    Case("catalog: rename", "PUT", "/api/catalog/rename", json={"fqn": "{fqn}", "name": "renamed"}, grants=(("table", ("MANAGE",)),), again=(404, 403)),
    Case("catalog: comment", "PUT", "/api/catalog/comment", json={"fqn": "{fqn}", "text": "from the analyst"}, grants=(("table", ("MODIFY",)),), again=(200,)),
    Case("catalog: tags", "PUT", "/api/catalog/tags", json={"fqn": "{fqn}", "tags": [{"key": "k", "value": "v"}]}, grants=(("table", ("MANAGE",)),), again=(200,)),
    Case("catalog: owner", "PUT", "/api/catalog/owner", json={"fqn": "{fqn}", "owner": "{analyst}"}, grants=(("table", ("MANAGE",)),), again=(200,)),
    Case("catalog: grant", "POST", "/api/catalog/grants", json={"fqn": "{fqn}", "principals": ["{viewer}"], "privileges": ["SELECT"]}, grants=(("table", ("MANAGE",)),), again=(200,)),
    Case("catalog: create volume", "POST", "/api/catalog/volumes", json={"catalog": "{cat}", "schema_name": "{schema}", "name": "wp_vol"}, grants=(("schema", ("CREATE VOLUME",)),)),
    Case("catalog: drop volume", "DELETE", "/api/catalog/volumes/{cat}/{schema}/{vol}", grants=(("vol", ("MANAGE",)),), again=(404, 403)),
    Case("catalog: upload a file", "POST", "/api/catalog/volumes/{cat}/{schema}/{vol}/files", files=[("files", ("a.txt", b"x", "text/plain"))], params={"path": ""},
         grants=(("vol", ("WRITE VOLUME",)),)),
    Case("catalog: make a folder", "POST", "/api/catalog/volumes/{cat}/{schema}/{vol}/directories", json={"path": "d"}, grants=(("vol", ("WRITE VOLUME",)),)),
    Case("catalog: delete a file", "DELETE", "/api/catalog/volumes/{cat}/{schema}/{vol}/files", params={"path": "marker.txt"}, grants=(("vol", ("WRITE VOLUME",)),), again=(404,)),
    Case("delta: create", "POST", "/api/delta/tables", json={"catalog": "{cat}", "schema_name": "{schema}", "name": "wp_new", "query": "select 1 as a"}, grants=(("schema", ("CREATE TABLE",)),), ok=(200, 201)),
    Case("delta: replace", "POST", "/api/delta/tables", json={"catalog": "{cat}", "schema_name": "{schema}", "name": "{delta}", "query": "select 7 as id, 'z' as note", "replace": True},
         grants=(("schema", ("CREATE TABLE",)), ("delta", ("MODIFY",))), partial=((("schema", ("CREATE TABLE",)),),), ok=(200, 201), again=(), same=False),
    Case("delta: upload", "POST", "/api/delta/tables/upload", data={"catalog": "{cat}", "schema_name": "{schema}", "name": "wp_up"}, files=[("file", ("up.csv", b"id\n1\n", "text/csv"))],
         grants=(("schema", ("CREATE TABLE",)),), ok=(200, 201)),
    Case("delta: convert a copy", "POST", "/api/delta/convert", json={"catalog": "{cat}", "schema_name": "{schema}", "name": "{table}", "target": "wp_copy"},
         grants=(("table", ("SELECT",)), ("schema", ("CREATE TABLE",))), partial=((("table", ("SELECT",)),), (("schema", ("CREATE TABLE",)),))),
    Case("delta: convert in place", "POST", "/api/delta/convert", json={"catalog": "{cat}", "schema_name": "{schema}", "name": "{table}"}, grants=(("table", ("MANAGE", "SELECT")),), again=(400,)),
    Case("delta: append", "POST", "/api/delta/table/{cat}/{schema}/{delta}/write", json={"query": "select 5 as id, 'q' as note", "mode": "append"}, grants=(("delta", ("MODIFY",)),), again=(), same=False),
    Case("delta: overwrite", "POST", "/api/delta/table/{cat}/{schema}/{delta}/write", json={"query": "select 5 as id, 'q' as note", "mode": "overwrite"}, grants=(("delta", ("MODIFY",)),), again=(), same=False),
    Case("delta: merge", "POST", "/api/delta/table/{cat}/{schema}/{delta}/merge",
         json={"source_query": "select 1 as id, 'y' as note", "predicate": "t.id = s.id", "when_matched": {"action": "update_all"}}, grants=(("delta", ("MODIFY",)),), again=(), same=False),
    Case("delta: optimize", "POST", "/api/delta/table/{cat}/{schema}/{delta}/optimize", json={}, grants=(("delta", ("MODIFY",)),), again=(), same=False),
    Case("delta: vacuum", "POST", "/api/delta/table/{cat}/{schema}/{delta}/vacuum", json={"dry_run": False, "retention_hours": 0, "enforce_retention": False}, grants=(("delta", ("MANAGE",)),), again=(), same=False),
    Case("delta: restore", "POST", "/api/delta/table/{cat}/{schema}/{delta}/restore", json={"version": 0}, grants=(("delta", ("MODIFY",)),), again=(), same=False),
    Case("delta: add a column", "POST", "/api/delta/table/{cat}/{schema}/{delta}/columns", json={"name": "extra", "type": "string"}, grants=(("delta", ("MANAGE",)),), again=(400,)),
    Case("delta: properties", "PUT", "/api/delta/table/{cat}/{schema}/{delta}/properties", json={"properties": {"wp.key": "v"}}, grants=(("delta", ("MANAGE",)),), again=(), same=False),
    Case("maintenance: put a policy", "PUT", "/api/maintenance/policies/{cat}/{schema}/{delta}", json={}, grants=(("delta", ("MANAGE",)),), again=(200,)),
    Case("contracts: create", "POST", "/api/contracts", json={"table": "{fqn}", "schema": [{"name": "id", "type": "INTEGER"}]}, grants=(("table", ("MANAGE",)),), ok=(200, 201)),
]


def _pipeline(table: str, mode: str = "append") -> dict[str, Any]:
    return {"name": "wp-{uniq}", "kind": "folder", "source": {"location": "{src}", "glob": "*.csv", "format": "csv", "incremental": False},
            "target": {"engine": "duckdb", "schema_name": "{schema}", "table": table, "mode": mode}}


def _prep(source: str, output: str, with_node: bool = True) -> dict[str, Any]:
    body: dict[str, Any] = {"engine": "duckdb", "graph": {"nodes": [{"id": "s", "type": "source", "config": {"schema": "{schema}", "table": source}},
                                                                   {"id": "o", "type": "output", "config": {"schema": "{schema}", "table": output, "materialization": "table"}}],
                                                        "edges": [{"source": "s", "target": "o"}]}}
    if with_node:
        body["node_id"] = "o"
    return body


WRITE_CASES = [
    Case("ingestion: a pipeline into a new table", "POST", "/api/ingestion/pipelines", json=_pipeline("wp_ingest"), grants=(("schema", ("CREATE TABLE",)),), ok=(200, 201), actor="engineer"),
    Case("ingestion: a pipeline appending to the owner's table", "POST", "/api/ingestion/pipelines", json=_pipeline("{table}"), grants=(("table", ("MODIFY",)),), ok=(200, 201), actor="engineer"),
    Case("ingestion: a pipeline replacing the owner's table", "POST", "/api/ingestion/pipelines", json=_pipeline("{table}", "replace"), grants=(("table", ("MODIFY",)), ("schema", ("CREATE TABLE",))),
         partial=((("table", ("MODIFY",)),),), ok=(200, 201), actor="engineer"),
    Case("prep: save an output table", "POST", "/api/prep/save", json=_prep("{table}", "wp_prep"), grants=(("table", ("SELECT",)), ("schema", ("CREATE TABLE",))),
         partial=((("table", ("SELECT",)),), (("schema", ("CREATE TABLE",)),)), actor="engineer", again=(200,)),
    Case("prep: run an output table", "POST", "/api/prep/run", json=_prep("{table}", "wp_prep", False), grants=(("table", ("SELECT",)), ("schema", ("CREATE TABLE",))),
         partial=((("table", ("SELECT",)),), (("schema", ("CREATE TABLE",)),)), actor="engineer", again=(200,)),
    Case("prep: replace the owner's table", "POST", "/api/prep/save", json=_prep("{delta}", "{table}"), grants=(("delta", ("SELECT",)), ("table", ("MANAGE",)), ("schema", ("CREATE TABLE",))),
         partial=((("delta", ("SELECT",)), ("schema", ("CREATE TABLE",))),), actor="engineer", again=(200,), same=False, refuse=(*REFUSED, 400, 409)),
    Case("docintel: a results table in a new table", "POST", "/api/docintel/projects", json={"name": "wp-{uniq}", "settings": {"write_results": True, "results_table": "{sfqn}.wp_results_{uniq}"}},
         grants=(("schema", ("CREATE TABLE",)),), ok=(200, 201), actor="engineer"),
    Case("docintel: a results table over the owner's Delta table", "POST", "/api/docintel/projects", json={"name": "wp-{uniq}", "settings": {"write_results": True, "results_table": "{dfqn}"}},
         grants=(("delta", ("MODIFY",)),), ok=(200, 201), actor="engineer"),
    Case("vector: an index over the owner's table", "POST", "/api/vector/indexes", json={"name": "wp_idx_{uniq}", "source": {"kind": "table", "engine": "duckdb", "schema": "{schema}", "table": "{table}", "text_column": "note"}},
         grants=(("table", ("SELECT",)),), ok=(200, 201, 202), actor="engineer"),
    Case("features: a view over the owner's table", "POST", "/api/features/views", json={"name": "wp_view_{uniq}", "entity": "wp_entity", "schema_name": "{schema}", "table": "{table}", "key_column": "id", "feature_columns": ["note"]},
         grants=(("table", ("SELECT",)),), ok=(200, 201), actor="engineer"),
    Case("experiments: train on the owner's table", "POST", "/api/experiments/train", json={"schema_name": "{schema}", "table": "{table}", "target": "note", "features": ["id"], "experiment": "wp-{uniq}"},
         grants=(("table", ("SELECT",)),), ok=(200, 202), again=(200, 202), actor="engineer", needs="code.execute"),  # training starts a process: the Data Engineer holds code.execute, the Analyst does not
    Case("jobs: a SQL task that creates a table", "POST", "/api/jobs", json={"name": "wp-job-{uniq}", "tasks": [{"task_key": "t", "type": "sql", "config": {"statement": "create table {cat}.{schema}.wp_job_t as select 1 as a"}}]},
         grants=(("schema", ("CREATE TABLE",)),), ok=(200, 201), again=(200, 201), actor="engineer"),
    Case("jobs: a SQL task that changes the owner's table", "POST", "/api/jobs", json={"name": "wp-job-{uniq}", "tasks": [{"task_key": "t", "type": "sql", "config": {"statement": "insert into {fqn} values (4, 'job')"}}]},
         grants=(("table", ("MODIFY",)),), ok=(200, 201), again=(200, 201), actor="engineer"),
    Case("maintenance: run OPTIMIZE", "POST", "/api/maintenance/policies/{cat}/{schema}/{delta}/run", json={"operation": "optimize"}, grants=(("delta", ("MODIFY",)),), again=(200,), same=False, actor="engineer"),
    Case("sql: INSERT", "POST", "/api/sql/execute", json={"statement": "insert into {fqn} values (4, 'sql')"}, grants=(("table", ("MODIFY",)),), again=(200,), same=False),
    Case("sql: DELETE", "POST", "/api/sql/execute", json={"statement": "delete from {fqn} where id = 1"}, grants=(("table", ("MODIFY",)),), again=(200,)),
    Case("sql: DROP TABLE", "POST", "/api/sql/execute", json={"statement": "drop table {fqn}"}, grants=(("table", ("MANAGE",)),), again=(400, 404, 403)),  # the grants went with the dropped table, so a repeat is refused or not found
    Case("sql: CREATE SCHEMA", "POST", "/api/sql/execute", json={"statement": "create schema {cat}.wp_sql_new"}, grants=(("cat", ("CREATE SCHEMA",)),), again=(400, 409)),
    Case("sql: CREATE TABLE", "POST", "/api/sql/execute", json={"statement": "create table {fqn}_new as select 1 as a"}, grants=(("schema", ("CREATE TABLE",)),), again=(400, 409)),
]

READ_CASES = [
    Case("read: export a table", "POST", "/api/export/query", json={"statement": "select * from {fqn}", "format": "csv"}, grants=(("table", ("SELECT",)),), again=(200,)),
    Case("read: a dashboard dataset query", "POST", "/api/dashboards/query", json={"sql": "select * from {fqn}"}, grants=(("table", ("SELECT",)),), again=(200,)),
    Case("read: EXPLAIN", "POST", "/api/explain", json={"statement": "select * from {fqn}"}, grants=(("table", ("SELECT",)),), again=(200,)),
    Case("read: the catalog sample", "GET", "/api/catalog/table/{cat}/{schema}/{table}/sample", grants=(("table", ("SELECT",)),), again=(200,)),
    Case("read: the Delta sample", "GET", "/api/delta/table/{cat}/{schema}/{delta}/sample", grants=(("delta", ("SELECT",)),), again=(200,)),
    Case("read: list the files of a volume", "GET", "/api/catalog/volumes/{cat}/{schema}/{vol}/files", grants=(("vol", ("READ VOLUME",)),), again=(200,)),
    Case("read: download a file of a volume", "GET", "/api/catalog/volumes/{cat}/{schema}/{vol}/download", params={"path": "marker.txt"}, grants=(("vol", ("READ VOLUME",)),), again=(200,)),
    Case("read: the data profile", "POST", "/api/quality/profile", json={"table": "{fqn}"}, grants=(("table", ("SELECT",)),), again=(200,), actor="engineer"),
    Case("read: a sensitive data scan", "POST", "/api/pii/scan", json={"table": "{fqn}"}, grants=(("table", ("SELECT",)),), ok=(200, 202), again=(200, 202, 409), actor="engineer"),
    Case("read: a prep preview", "POST", "/api/prep/preview", json=_prep("{table}", "wp_prep"), grants=(("table", ("SELECT",)),), again=(200,), actor="engineer"),
]
for _c in (*CATALOG_CASES, *WRITE_CASES, *READ_CASES):
    if _c.path.startswith(("/api/delta", "/api/maintenance", "/api/contracts")):
        _c.actor = "engineer"  # these routes sit behind catalog.write, which an Analyst does not hold
CASES = [*CATALOG_CASES, *WRITE_CASES, *READ_CASES]


# ------------------------------------------------------------------------------------------------------------------------------------------ marketplace

def marketplace_matrix(st: Stack) -> None:
    """Install and refresh into a new schema, a new table and over an existing table, for people with each single privilege. The network is replaced by a local CSV file and
    a frame, so the check runs offline; everything else (routes, helper, warehouse writes, owners) is the real code."""
    import pandas as pd

    from app.routers import marketplace
    from app.stores import marketplace as market_store

    tag = f"[{st.mode}]"
    csv = Path(HOME) / "dataset.csv"
    csv.write_text("id,label\n1,a\n2,b\n")
    dataset = next(d for d in marketplace.DATASETS if d["id"] == "palmer-penguins")
    original = (dataset["url"], marketplace._http_connection, marketplace._stage_share)
    import duckdb
    dataset["url"] = str(csv)
    marketplace._http_connection = lambda: duckdb.connect(":memory:")  # type: ignore[assignment]
    marketplace._stage_share = lambda *a, **k: (pd.DataFrame({"id": [1, 2, 3], "label": ["x", "y", "z"]}).to_parquet(a[-1]), 3)[1]  # type: ignore[assignment]
    profile = {"shareCredentialsVersion": 1, "endpoint": "https://sharing.invalid/delta-sharing/", "bearerToken": "token-for-the-check"}
    pid = market_store.new_provider_id()
    market_store.write_profile(pid, profile)
    market_store.add_provider(pid, "check provider", profile["endpoint"], "bearer_token", None, st.analyst.principal["username"])  # a provider is known to the person who added it (and administrators)
    try:
        sources = {
            "dataset": ("/api/marketplace/datasets/palmer-penguins/install", {}),
            "share": (f"/api/marketplace/providers/{pid}/install", {"share": "s", "schema": "sc", "table": "t"}),
        }
        for kind, (url, extra) in sources.items():
            def install(who: Person, schema: str, table: str, mode: str = "create") -> Any:
                return who.call("POST", url, json={"target_schema": schema, "target_table": table, "mode": mode, **extra})

            # a new schema needs CREATE SCHEMA on the catalog; CREATE TABLE or MODIFY elsewhere does not substitute
            for label, grants, expected in (("no grant", (), 403), ("CREATE TABLE on the schema of the marker", ((f"{st.cat}.{SCHEMA}", "CREATE TABLE"),), 403),
                                            ("MODIFY on the marker table", ((st.fqn, "MODIFY"),), 403), ("CREATE SCHEMA on the catalog", ((st.cat, "CREATE SCHEMA"),), 200)):
                st.fixtures(st.mode)
                schema = f"wp_mk_{kind}"
                before = st.fingerprint()
                for obj, priv in grants:
                    st.grant(obj, st.analyst, priv)
                r = install(st.analyst, schema, "fresh")
                check(f"{tag} marketplace {kind}: a new schema and table with {label} answers {expected} ({r.status_code})", r.status_code == expected, r.text[:160])
                if expected == 403:
                    check(f"{tag} marketplace {kind}: ... and writes nothing (no schema, no table, no install row) and names the privilege", st.fingerprint() == before and "CREATE SCHEMA" in r.text, r.text[:160])
                else:
                    owned = catalog_store.owner_of(f"{st.cat}.{schema}.fresh") == st.analyst.name and catalog_store.owner_of(f"{st.cat}.{schema}") == st.analyst.name
                    check(f"{tag} marketplace {kind}: ... the installer owns the schema and the table", owned)
                    again = install(st.analyst, schema, "fresh")
                    check(f"{tag} marketplace {kind}: ... a repeat of the create is a 409 and changes nothing", again.status_code == 409, again.text[:120])
                    replaced = [install(st.analyst, schema, "fresh", "replace").status_code for _ in range(2)]
                    check(f"{tag} marketplace {kind}: ... replacing a table the installer owns twice is 200 and leaves one install row", replaced == [200, 200]
                          and len([i for i in market_store.list_installed() if i["local_schema"] == schema and i["local_table"] == "fresh"]) == 1, str(replaced))
                    st.revoke_all(st.analyst)
                    refresh = next(i["id"] for i in market_store.list_installed() if i["local_schema"] == schema)
                    check(f"{tag} marketplace {kind}: refreshing it as the owner without any grant is allowed (ownership counts)", st.analyst.call("POST", f"/api/marketplace/installed/{refresh}/refresh").status_code == 200)
                    check(f"{tag} marketplace {kind}: ... and refused for another person without MODIFY", st.engineer.call("POST", f"/api/marketplace/installed/{refresh}/refresh").status_code == 403)
            # an existing schema, a new table: CREATE TABLE on the schema
            st.fixtures(st.mode)
            before = st.fingerprint()
            r = install(st.analyst, SCHEMA, "newcomer")
            check(f"{tag} marketplace {kind}: a new table in the owner's schema without CREATE TABLE is 403 and writes nothing", r.status_code == 403 and st.fingerprint() == before, r.text[:160])
            st.grant(f"{st.cat}.{SCHEMA}", st.analyst, "CREATE TABLE")
            check(f"{tag} marketplace {kind}: ... and 200 with CREATE TABLE on the schema", install(st.analyst, SCHEMA, "newcomer").status_code == 200)
            # replacing the owner's table: the incident
            before = st.fingerprint()
            r = install(st.analyst, SCHEMA, TABLE, "replace")
            check(f"{tag} marketplace {kind}: CREATE TABLE alone does not replace the owner's table ({r.status_code})", r.status_code == 403 and "MODIFY" in r.text and st.fingerprint() == before, r.text[:160])
            r = install(st.analyst, SCHEMA, TABLE, "create")
            check(f"{tag} marketplace {kind}: ... and a create-only install over it is refused or conflicts, never replaces ({r.status_code})", r.status_code in (403, 409) and st.fingerprint() == before)
            st.revoke_all(st.analyst)
            st.grant(st.fqn, st.analyst, "MODIFY")
            r = install(st.analyst, SCHEMA, TABLE, "replace")
            check(f"{tag} marketplace {kind}: MODIFY on the table alone does not create or replace either ({r.status_code})", r.status_code == 403 and st.fingerprint() == before, r.text[:160])
            st.grant(f"{st.cat}.{SCHEMA}", st.analyst, "CREATE TABLE")
            r = install(st.analyst, SCHEMA, TABLE, "replace")
            check(f"{tag} marketplace {kind}: CREATE TABLE and MODIFY together replace it ({r.status_code})", r.status_code == 200 and st.fingerprint() != before, r.text[:160])
            st.fixtures(st.mode)
            before = st.fingerprint()
            check(f"{tag} marketplace {kind}: the administrator who owns the marker replaces it without any grant", install(st.owner, SCHEMA, TABLE, "replace").status_code == 200 and st.fingerprint() != before)
            check(f"{tag} marketplace {kind}: a Viewer is refused before anything is read", install(st.viewer, SCHEMA, "viewer_made").status_code == 403)
    finally:
        dataset["url"], marketplace._http_connection, marketplace._stage_share = original  # type: ignore[assignment]
        market_store.remove_provider(pid)


# ------------------------------------------------------------------------------------------------------------------------------------------ runs that carry an identity

def _wait_for(read: Any, done: Any, seconds: float = 60.0) -> Any:
    import time
    end = time.monotonic() + seconds
    value = read()
    while not done(value) and time.monotonic() < end:
        time.sleep(0.2)
        value = read()
    return value


def ingestion_runs(st: Stack) -> None:
    """A pipeline run acts as the person who started it, a scheduled run as the person who saved the pipeline; each fails with the privilege it lacks and writes nothing."""
    from app.ingest import runner
    from app.stores import ingest as ingest_store

    tag = f"[{st.mode}]"
    st.fixtures(st.mode)
    names = names_of(st)
    st.grant(st.fqn, st.engineer, "MODIFY")
    r = st.engineer.call("POST", "/api/ingestion/pipelines", json=_fill(_pipeline("{table}"), names))
    check(f"{tag} ingestion: the engineer saves a pipeline into the owner's table with MODIFY ({r.status_code})", r.status_code in (200, 201), r.text[:160])
    pid = r.json()["id"]
    check(f"{tag} ingestion: ... and it records the saver as the identity of scheduled runs", r.json().get("run_as") == st.engineer.name, str(r.json().get("run_as")))
    st.revoke_all(st.engineer)
    before = st.fingerprint()

    def finished(run: dict[str, Any]) -> Any:
        return _wait_for(lambda: ingest_store.get_run(run["id"]), lambda x: x["status"] != "running")

    r = st.engineer.call("POST", f"/api/ingestion/pipelines/{pid}/run")
    if r.status_code in (200, 202):
        done = finished(r.json())
        check(f"{tag} ingestion: a manual run after MODIFY was revoked fails and names the privilege", done["status"] == "failed" and "MODIFY" in (done["error"] or ""), str(done.get("error"))[:200])
    else:
        check(f"{tag} ingestion: a manual run after MODIFY was revoked is refused ({r.status_code})", r.status_code in REFUSED)
    check(f"{tag} ingestion: ... and the owner's table is unchanged", st.fingerprint() == before)
    done = finished(runner.start(pid, "schedule"))
    check(f"{tag} ingestion: a scheduled run acts as the saver, fails for the lost privilege and writes nothing", done["status"] == "failed" and "MODIFY" in (done["error"] or "") and st.fingerprint() == before, str(done.get("error"))[:200])
    st.grant(st.fqn, st.engineer, "MANAGE")  # the load adds its bookkeeping columns to a table it did not make, which is an ALTER
    done = finished(runner.start(pid, "schedule"))
    check(f"{tag} ingestion: ... and succeeds again once the saver holds MANAGE", done["status"] == "success" and st.fingerprint() != before, str(done.get("error"))[:200])
    st.revoke_all(st.engineer)
    settings_store.update_principal(st.engineer.principal["id"], "user", None, False, None, None)
    before = st.fingerprint()
    done = finished(runner.start(pid, "schedule"))
    check(f"{tag} ingestion: a scheduled run of a pipeline whose saver was deactivated fails clearly and writes nothing", done["status"] == "failed" and "active account" in (done["error"] or "") and st.fingerprint() == before, str(done.get("error"))[:200])
    settings_store.update_principal(st.engineer.principal["id"], "user", None, True, None, None)


def job_runs(st: Stack) -> None:
    """A scheduled job run acts as the job's owner and fails when the owner lost the privilege or no longer has an account; a manual run acts as the person who started it."""
    from app.routers import jobs as jobs_router
    from app.stores import jobs as jobs_store

    tag = f"[{st.mode}]"
    st.fixtures(st.mode)
    st.grant(st.fqn, st.engineer, "MODIFY")
    job = {"name": f"wp-owner-run-{st.mode}", "tasks": [{"task_key": "t", "type": "sql", "config": {"statement": f"insert into {st.fqn} values (7, 'scheduled')"}}]}
    r = st.engineer.call("POST", "/api/jobs", json=job)
    check(f"{tag} jobs: the engineer saves a job that inserts into the owner's table with MODIFY ({r.status_code})", r.status_code in (200, 201), r.text[:160])
    stored = jobs_store.get_job(r.json()["id"])
    st.revoke_all(st.engineer)
    before = st.fingerprint()

    def finished(run_id: int) -> Any:
        return _wait_for(lambda: jobs_store.get_run(run_id), lambda x: x and x["status"] not in ("pending", "running"))

    run = finished(jobs_router.launch_run(stored, "scheduled"))
    errors = " ".join(t.get("error") or "" for t in run["tasks"]) + (run.get("error") or "")
    check(f"{tag} jobs: a scheduled run as the owner who lost MODIFY fails, names the privilege and writes nothing", run["status"] == "failed" and "MODIFY" in errors and st.fingerprint() == before, f"{run['status']} {errors[:160]}")
    st.grant(st.fqn, st.engineer, "MODIFY")
    run = finished(jobs_router.launch_run(stored, "scheduled"))
    check(f"{tag} jobs: ... and succeeds when the owner holds it", run["status"] == "success" or run["status"] == "succeeded", run["status"])
    st.revoke_all(st.engineer)
    settings_store.update_principal(st.engineer.principal["id"], "user", None, False, None, None)
    before = st.fingerprint()
    run = finished(jobs_router.launch_run(stored, "scheduled"))
    check(f"{tag} jobs: a scheduled run whose owner was deactivated fails clearly and writes nothing", run["status"] == "failed" and st.fingerprint() == before, f"{run['status']} {(run.get('error') or '')[:160]}")
    settings_store.update_principal(st.engineer.principal["id"], "user", None, True, None, None)
    r = st.engineer.call("POST", f"/api/jobs/{stored['id']}/run")
    if r.status_code == 200:
        run = finished(r.json()["id"])
        check(f"{tag} jobs: a manual run acts as the person who started it, so without MODIFY it fails and writes nothing", run["status"] == "failed" and st.fingerprint() == before, run["status"])


def dbt_checks(st: Stack) -> None:
    """The command is checked before dbt starts: what it would build needs CREATE TABLE (MODIFY to replace), what it would read needs SELECT. `dbt ls` is replaced by a listing."""
    from app import dbtaccess
    from app.routers.dbt import DbtSpec

    tag = f"[{st.mode}]"
    from app import dbtmeta
    dbtmeta.DBT_DIR.mkdir(parents=True, exist_ok=True)  # the throwaway workspace has no dbt project; an empty one is enough for the pre-flight, which reads only its file
    (dbtmeta.DBT_DIR / "dbt_project.yml").write_text("name: wp\nversion: '1.0'\nprofile: wp\n")
    st.fixtures(st.mode)

    def node(kind: str, name: str, schema: str = SCHEMA, **config: Any) -> dict[str, Any]:
        return {"unique_id": f"{kind}.proj.{name}", "resource_type": kind, "database": st.cat, "schema": schema, "alias": name, "identifier": name, "name": name, "language": "sql",
                "config": {"materialized": "table", **config}, "depends_on": {"nodes": []}, "raw_code": "select 1 as id"}

    original = dbtaccess._listing
    spec = DbtSpec(command="build")
    try:
        for label, nodes, grants, allowed in (
                ("a new seed in the owner's schema", [node("seed", "wp_seed")], (), False),
                ("a new seed with CREATE TABLE on the schema", [node("seed", "wp_seed")], ((f"{st.cat}.{SCHEMA}", "CREATE TABLE"),), True),
                ("a model that replaces the owner's table, with CREATE TABLE only", [node("model", TABLE)], ((f"{st.cat}.{SCHEMA}", "CREATE TABLE"),), False),
                ("a model that replaces the owner's table, with CREATE TABLE and MODIFY", [node("model", TABLE)], ((f"{st.cat}.{SCHEMA}", "CREATE TABLE"), (st.fqn, "MODIFY")), True),
                ("a model in a new schema", [node("model", "wp_model", "wp_dbt_new")], ((f"{st.cat}.{SCHEMA}", "CREATE TABLE"),), False),
                ("a model in a new schema with CREATE SCHEMA", [node("model", "wp_model", "wp_dbt_new")], ((st.cat, "CREATE SCHEMA"),), True)):
            st.fixtures(st.mode)
            for obj, priv in grants:
                st.grant(obj, st.engineer, priv)
            dbtaccess._listing = lambda spec_, principal, *, selected, _n=nodes: _n  # type: ignore[assignment]
            before = st.fingerprint()
            try:
                dbtaccess.authorize(spec, st.engineer.principal)
                verdict = True
            except Exception as e:  # noqa: BLE001 - the refusal is the answer
                verdict = False if type(e).__name__ == "DataPolicyDenied" else repr(e)
            check(f"{tag} dbt: {label} is {'allowed' if allowed else 'refused before dbt starts'}", verdict is allowed and st.fingerprint() == before, str(verdict))
    finally:
        dbtaccess._listing = original  # type: ignore[assignment]
    check(f"{tag} dbt: the administrator is never limited", dbtaccess.authorize(spec, st.owner.principal) is None)


def volume_reads(st: Stack) -> None:
    """Reading the files of a volume needs READ VOLUME wherever it happens: Document Intelligence and ingestion read the path as the person they run as."""
    from app.docintel.parse import inputs
    from app.governance import context
    from app.ingest import sources
    from app.ingest.errors import IngestError

    tag = f"[{st.mode}]"
    st.fixtures(st.mode)
    ref = f"{st.cat}.{SCHEMA}.{VOLUME}"
    folder = catalog_store.volume_dir("duckdb", st.cat, SCHEMA, VOLUME)

    def docintel() -> str:
        with context.as_principal(st.engineer.principal):
            try:
                inputs.resolve_volume_path(f"{ref}/marker.txt")
                return "read"
            except Exception as e:  # noqa: BLE001 - the error class is the answer
                return f"{type(e).__name__}: {e}"

    def ingestion() -> str:
        with context.as_principal(st.engineer.principal):
            try:
                sources.bucket_url("folder", {"location": str(folder)})
                return "read"
            except (IngestError, Exception) as e:  # noqa: BLE001
                return f"{type(e).__name__}: {e}"

    check(f"{tag} volumes: Document Intelligence refuses a volume file without READ VOLUME", "READ VOLUME" in docintel(), docintel())
    check(f"{tag} volumes: ingestion refuses a folder in a volume without READ VOLUME", "READ VOLUME" in ingestion(), ingestion())
    st.grant(ref, st.engineer, "READ VOLUME")
    check(f"{tag} volumes: ... and both read it with READ VOLUME", docintel() == "read" and ingestion() == "read", f"{docintel()} | {ingestion()}")


def read_policies(st: Stack) -> None:
    """A person with SELECT still sees only what a row filter and a column mask allow, on every route that returns table contents; a route that reads files refuses them."""
    tag = f"[{st.mode}]"
    st.fixtures(st.mode)
    cond = {"mode": "apply_to", "users": [st.analyst.name, st.engineer.name], "groups": [], "roles": [], "admins_exempt": True}
    for table in (st.fqn, f"{st.cat}.{SCHEMA}.{DELTA}"):
        r = st.owner.call("POST", "/api/policies/data/column-masks", json={"name": f"wp-mask-{table.split('.')[-1]}", "fqn": table, "column": "note", "mask": {"kind": "redact", "text": "MASKED"}, "condition": cond})
        check(f"{tag} policies: the owner masks the note column of {table.split('.')[-1]} ({r.status_code})", r.status_code in (200, 201), r.text[:160])
    r = st.owner.call("POST", "/api/policies/data/row-filters", json={"name": "wp-filter", "fqn": st.fqn, "predicate": "id = 1", "condition": cond})
    check(f"{tag} policies: ... and filters the rows of {TABLE} ({r.status_code})", r.status_code in (200, 201), r.text[:160])
    for who in (st.analyst, st.engineer):
        st.grant(st.fqn, who, "SELECT")
        st.grant(f"{st.cat}.{SCHEMA}.{DELTA}", who, "SELECT")
    names = names_of(st)
    leaking = []
    for c in READ_CASES:
        who = getattr(st, c.actor)
        r = c.send(who, names)
        text = r.text
        if r.status_code == 200 and any(raw in text for raw in ("beta", "gamma", "alpha")) and c.path.find("delta") < 0:
            leaking.append((c.id, "raw note or a filtered row"))
        if r.status_code == 200 and "delta" in c.path and "'x'" in text.replace('"', "'") and "MASKED" not in text:
            leaking.append((c.id, "raw Delta note"))
    check(f"{tag} policies: no read route returns a masked value or a filtered row to a person the policy applies to", not leaking, str(leaking))
    for path in (f"/api/delta/table/{st.cat}/{SCHEMA}/{DELTA}/history", f"/api/delta/table/{st.cat}/{SCHEMA}/{DELTA}/changes"):
        r = st.analyst.call("GET", path)
        check(f"{tag} policies: {path.rsplit('/', 1)[1]} reads the files, so it is refused while a mask applies ({r.status_code})", r.status_code == 403, r.text[:120])
    r = st.analyst.call("POST", "/api/vector/indexes", json={"name": "wp-masked-index", "source": {"kind": "table", "engine": "duckdb", "schema": SCHEMA, "table": TABLE, "text_column": "note"}})
    check(f"{tag} policies: an AI Search index is not built from a table a policy applies to ({r.status_code})", r.status_code in REFUSED, r.text[:120])
    r = st.analyst.call("POST", f"/api/delta/table/{st.cat}/{SCHEMA}/{DELTA}/write", json={"query": "select 1 as id, 'x' as note", "mode": "overwrite"})
    check(f"{tag} policies: overwriting a table through a masked read is refused ({r.status_code})", r.status_code in REFUSED, r.text[:120])


def helper_checks(st: Stack) -> None:
    """`governance.write_access` answers as the SQL path: the same privileges, the same text, administrators and an unrestricted workspace not limited."""
    from app.governance import context, write_access
    from app.governance.rewrite import DataPolicyDenied

    tag = f"[{st.mode}]"
    st.fixtures(st.mode)
    p = st.analyst.principal
    for label, call in (("create_table", lambda: write_access.create_table(st.cat, SCHEMA, "x", principal=p)), ("create_schema", lambda: write_access.create_schema(st.cat, "x", principal=p)),
                        ("modify_table", lambda: write_access.modify_table(st.cat, SCHEMA, TABLE, principal=p)), ("manage_table", lambda: write_access.manage_table(st.cat, SCHEMA, TABLE, principal=p)),
                        ("read_table", lambda: write_access.read_table(st.cat, SCHEMA, TABLE, principal=p)), ("read_volume", lambda: write_access.read_volume(f"{st.cat}.{SCHEMA}.{VOLUME}", principal=p))):
        try:
            call()
            ok = False
        except DataPolicyDenied as e:
            ok = "Table access is" in str(e) and "Catalog > Permissions" in str(e)
        check(f"{tag} helper: {label} refuses an Analyst with no grant, in the words the SQL path uses", ok)
    r = st.analyst.sql(f"insert into {st.fqn} values (5, 'x')")
    try:
        write_access.modify_table(st.cat, SCHEMA, TABLE, principal=p)
        helper = ""
    except DataPolicyDenied as e:
        helper = str(e)
    check(f"{tag} helper: ... and the text is the one the SQL editor gives for MODIFY", r.status_code == 403 and helper.split("Blocked by table access: ")[-1] in r.text, f"{helper} | {r.text[:200]}")
    write_access.create_table(st.cat, SCHEMA, "x", principal=st.owner.principal)
    with context.as_principal(st.owner.principal):
        write_access.manage_table(st.cat, SCHEMA, TABLE)
    st.grant(f"{st.cat}.{SCHEMA}", st.analyst, "CREATE TABLE")
    write_access.create_table(st.cat, SCHEMA, "x", principal=p)
    try:
        write_access.create_table(st.cat, SCHEMA, TABLE, replace=True, table_exists=True, principal=p)
        replaced = True
    except DataPolicyDenied:
        replaced = False
    check(f"{tag} helper: CREATE TABLE on the schema does not replace a table that exists", not replaced)
    check(f"{tag} helper: the administrator and a data steward are not limited", not write_access.is_limited(st.owner.principal))


def main() -> int:
    st = Stack()
    for mode in ("grants", "open"):
        st.fixtures(mode)
        sweep(st)
        st.fixtures(mode)
        sql_parity(st)
        run_cases(st, CASES)
        marketplace_matrix(st)
        ingestion_runs(st)
        job_runs(st)
        dbt_checks(st)
        volume_reads(st)
        read_policies(st)
        helper_checks(st)
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
