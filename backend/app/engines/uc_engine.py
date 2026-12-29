# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unity Catalog (OSS) as an engine and catalog source.

The catalog explorer drives engines through SQL (information_schema plus DDL), so this engine answers those statements
from the UC REST API and runs data queries in an in-memory DuckDB where every Unity Catalog table is replaced by a
reader over its storage location (`delta_scan` for Delta tables, honouring `VERSION AS OF`). Tables created here are
external Delta tables stored under the server's `tables/` directory; volumes are UC managed volumes on local storage.
The server is the workspace's own sidecar, or the shared metastore the workspace is attached to (`uc_server.target()`);
with a shared metastore the grants kept by the account's metastore store are enforced here (`app/lake/uc_access.py`).
"""
import json
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlparse

import duckdb
import pyarrow as pa
import sqlglot
from deltalake import DeltaTable, write_deltalake
from sqlglot import exp

from app.engines import EngineError, QueryResult, register
from app.engines.admin import Health
from app.lake import uc_access, uc_client, uc_server
from app.lake.delta import split_statements, write_reader
from app.lake.sqlrewrite import Resolution, replace_tables
from app.lake.uc_client import UCError, listing, request, seg

_IS = "uc_is"
_INFO_REF = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/|\binformation_schema\s*\.\s*(schemata|tables|columns)\b", re.S | re.I)
_READERS = {"PARQUET": ("read_parquet", "/**/*.parquet"), "CSV": ("read_csv", "/**/*.csv"), "JSON": ("read_json_auto", "/**/*.json")}
_UC_TYPES = {"string": ("STRING", "string"), "long": ("LONG", "bigint"), "integer": ("INT", "int"), "short": ("SHORT", "smallint"),
             "byte": ("BYTE", "tinyint"), "double": ("DOUBLE", "double"), "float": ("FLOAT", "float"), "boolean": ("BOOLEAN", "boolean"),
             "date": ("DATE", "date"), "timestamp": ("TIMESTAMP", "timestamp"), "timestamp_ntz": ("TIMESTAMP_NTZ", "timestamp_ntz"),
             "binary": ("BINARY", "binary")}


def _location_path(location: str | None) -> str | None:
    """Local filesystem path of a file: location, else None."""
    if not location:
        return None
    u = urlparse(location)
    if u.scheme == "file":
        return unquote(u.netloc + u.path) if u.netloc else unquote(u.path)
    return None if u.scheme else location


def _table(catalog: str, schema: str, name: str) -> dict:
    try:
        return request("GET", f"tables/{seg(f'{catalog}.{schema}.{name}')}")
    except UCError as e:
        if e.status == 404:
            raise LookupError(f"{catalog}.{schema}.{name} does not exist in Unity Catalog") from e
        raise


def delta_row(catalog: str, schema: str, name: str) -> dict:
    """Delta backend hook: where a UC table lives, if it is a Delta table on this machine."""
    t = _table(catalog, schema, name)
    path = _location_path(t.get("storage_location"))
    if t.get("data_source_format") != "DELTA" or path is None:
        raise LookupError(f"{catalog}.{schema}.{name} is not a Delta table on local storage")
    return {"path": path, "source": "unity catalog", "created_at": _iso(t.get("created_at"))}


def is_local_delta(catalog: str, schema: str, name: str) -> bool:
    try:
        delta_row(catalog, schema, name)
        return True
    except (LookupError, UCError):
        return False


def _iso(ms: int | None) -> str | None:
    if not ms:
        return None
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="seconds")


def _resolver():
    def resolve(catalog: str | None, schema: str | None, name: str) -> Resolution | None:
        if schema == _IS or schema is None:
            return None
        cats = [catalog] if catalog else [c["name"] for c in listing("catalogs", "catalogs")]
        for c in cats:
            try:
                t = _table(c, schema, name)
            except LookupError:
                continue
            uc_access.read_table(c, schema, name)
            path = _location_path(t.get("storage_location")) or t.get("storage_location")
            fmt = t.get("data_source_format") or "DELTA"
            if fmt == "DELTA":
                return path
            if fmt in _READERS:
                fn, suffix = _READERS[fmt]
                return fn, path.rstrip("/") + suffix
            raise EngineError(f"{c}.{schema}.{name} is stored as {fmt}, which the query engine cannot read")
        return None

    return resolve


_SNAPSHOT_TTL = 5.0
_snap: tuple[str, float, dict[str, Any]] | None = None  # (server key, taken at, inventory)
_snap_lock = threading.Lock()


def invalidate() -> None:
    """Forget the cached inventory after a change made through this workspace."""
    global _snap
    with _snap_lock:
        _snap = None


uc_client.on_change(invalidate)


def snapshot() -> dict[str, Any]:
    """Catalogs, schemas, tables (with columns), volumes and functions of the server in use, read in parallel and cached for a few seconds
    (per server, so attaching or detaching a metastore never shows the other server's inventory)."""
    global _snap
    t = uc_server.target()
    api = t.api
    key = f"{t.key}:{t.port}"
    with _snap_lock:
        if _snap is not None and _snap[0] == key and time.monotonic() - _snap[1] < _SNAPSHOT_TTL:
            return _snap[2]
    catalogs = [c["name"] for c in listing("catalogs", "catalogs", api=api)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        schema_lists = list(pool.map(lambda c: [s["name"] for s in listing("schemas", "schemas", {"catalog_name": c}, api=api)], catalogs))
        pairs = [(c, s) for c, ss in zip(catalogs, schema_lists) for s in ss]

        def one(pair: tuple[str, str]) -> tuple[list[dict], list[dict], list[dict]]:
            params = {"catalog_name": pair[0], "schema_name": pair[1]}
            return (listing("tables", "tables", params, api=api), listing("volumes", "volumes", params, api=api),
                    listing("functions", "functions", params, api=api))

        loaded = list(pool.map(one, pairs))
    snap = {"catalogs": catalogs, "schemas": dict(zip(catalogs, schema_lists)),
            "tables": {p: r[0] for p, r in zip(pairs, loaded)}, "volumes": {p: r[1] for p, r in zip(pairs, loaded)},
            "functions": {p: r[2] for p, r in zip(pairs, loaded)}}
    with _snap_lock:
        _snap = (key, time.monotonic(), snap)
    return snap


def _connect(delta: bool = True) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    if delta:
        con.execute("install delta")
        con.execute("load delta")
    return con


def _fill_info_schema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(f"create schema {_IS}")
    con.execute(f"create table {_IS}.schemata (catalog_name varchar, schema_name varchar)")
    con.execute(f"create table {_IS}.tables (table_catalog varchar, table_schema varchar, table_name varchar, table_type varchar)")
    con.execute(f"create table {_IS}.columns (table_catalog varchar, table_schema varchar, table_name varchar, column_name varchar, "
                "data_type varchar, is_nullable varchar, ordinal_position integer)")
    snap = snapshot()
    schemata, tables, columns = [], [], []
    for cn in snap["catalogs"]:
        for sn in snap["schemas"][cn]:
            schemata.append([cn, sn])
            for t in snap["tables"][(cn, sn)]:
                tables.append([cn, sn, t["name"], "BASE TABLE"])
                for col in t.get("columns") or []:
                    columns.append([cn, sn, t["name"], col["name"], col.get("type_text") or col.get("type_name"),
                                    "YES" if col.get("nullable", True) else "NO", int(col.get("position", 0)) + 1])
    for sql, rows in ((f"insert into {_IS}.schemata values (?, ?)", schemata), (f"insert into {_IS}.tables values (?, ?, ?, ?)", tables),
                      (f"insert into {_IS}.columns values (?, ?, ?, ?, ?, ?, ?)", columns)):
        if rows:  # executemany rejects an empty parameter list
            con.executemany(sql, rows)


@contextmanager
def arrow_reader(sql: str) -> Iterator[pa.RecordBatchReader]:
    """Run a query over Unity Catalog tables (used by Delta writes whose source reads UC tables)."""
    text = _info_to_local(sql)
    rewritten = replace_tables(text, _resolver())
    con = _connect("delta_scan" in rewritten)
    try:
        if _IS in text:
            _fill_info_schema(con)
        try:
            yield con.execute(rewritten).to_arrow_reader()
        except duckdb.Error as e:
            raise EngineError(str(e)) from e
    finally:
        con.close()


def _info_to_local(sql: str) -> str:
    return _INFO_REF.sub(lambda m: f"{_IS}.{m.group(1)}" if m.group(1) else m.group(0), sql)


# ---------- DDL ----------

def _parts(t: exp.Table) -> tuple[str | None, str | None, str]:
    return (t.catalog or None, t.db or None, t.name)


def _uc_column(field: dict, position: int) -> dict:
    t = field["type"]
    if isinstance(t, str) and t.startswith("decimal"):
        m = re.match(r"decimal\((\d+),\s*(\d+)\)", t)
        p, s = (int(m.group(1)), int(m.group(2))) if m else (10, 0)
        return {"name": field["name"], "type_name": "DECIMAL", "type_text": t, "type_json": json.dumps(field), "type_precision": p,
                "type_scale": s, "position": position, "nullable": field.get("nullable", True)}
    if not isinstance(t, str) or t not in _UC_TYPES:
        raise EngineError(f"column {field['name']} has a type ({t if isinstance(t, str) else t.get('type')}) that Unity Catalog tables created here do not support yet; "
                          "use primitive types")
    name, text = _UC_TYPES[t]
    return {"name": field["name"], "type_name": name, "type_text": text, "type_json": json.dumps(field), "position": position,
            "nullable": field.get("nullable", True)}


def _register_table(catalog: str, schema: str, name: str, path: Path, comment: str | None = None) -> dict:
    fields = json.loads(DeltaTable(str(path)).schema().to_json())["fields"]
    body = {"name": name, "catalog_name": catalog, "schema_name": schema, "table_type": "EXTERNAL", "data_source_format": "DELTA",
            "storage_location": uc_server.file_url(path), "comment": comment,
            "columns": [_uc_column(f, i) for i, f in enumerate(fields)]}
    return request("POST", "tables", body=body)


def _new_table_dir(catalog: str, schema: str, name: str) -> Path:
    # The UC id would be nicer, but it is not known before the table exists; a path per name is enough because names are unique per schema.
    if any(not p or p in (".", "..") or "/" in p or "\\" in p for p in (catalog, schema, name)):
        raise EngineError("catalog, schema and table names cannot contain slashes or be . or ..")
    path = uc_server.target().tables_dir / catalog / schema / name
    if path.exists():
        raise EngineError(f"the storage directory {path} already exists; remove it or pick another name")
    return path


def _create_table_from_reader(catalog: str, schema: str, name: str, reader: pa.RecordBatchReader, comment: str | None = None) -> str:
    uc_access.create_table(catalog, schema, name)
    request("GET", f"schemas/{seg(f'{catalog}.{schema}')}")
    try:
        _table(catalog, schema, name)
    except LookupError:
        pass
    else:
        raise EngineError(f"{catalog}.{schema}.{name} already exists")
    path = _new_table_dir(catalog, schema, name)
    try:
        write_deltalake(str(path), reader, mode="error", name=name)
        _register_table(catalog, schema, name, path, comment)
    except BaseException:
        shutil.rmtree(path, ignore_errors=True)
        raise
    uc_access.record_owner(f"{catalog}.{schema}.{name}")
    return f"{catalog}.{schema}.{name}"


def _empty_reader(con: duckdb.DuckDBPyConnection, columns: list[tuple[str, str]]) -> pa.RecordBatchReader:
    select = ", ".join(f"cast(null as {t}) as \"{n.replace(chr(34), chr(34) * 2)}\"" for n, t in columns)
    return con.execute(f"select {select} where false").to_arrow_reader()


def _require_catalog(name: str | None) -> str:
    if name:
        return name
    raise EngineError("name the catalog, for example my_catalog.my_schema.my_table")


class UcEngine:
    name = "uc"
    kind = "uc"
    description = "Open source Unity Catalog server. Tables are external Delta tables on local storage."
    can_lifecycle = True
    fields: list[dict[str, Any]] = []

    @property
    def label(self) -> str:
        meta = uc_server.attached()
        return f"Metastore: {meta['name']}" if meta else "Unity Catalog (OSS)"

    # ----- Engine protocol -----

    def execute(self, statement: str, row_limit: int = 1000) -> QueryResult:
        statements = split_statements(statement)
        if not statements:
            return QueryResult([], [], False)
        schema: str | None = None
        result = QueryResult([], [], False)
        for stmt in statements:
            m = re.match(r"^\s*use\s+(?:\"([^\"]+)\"|(\w+))\s*$", stmt, re.I)
            if m:
                schema = m.group(1) or m.group(2)
                continue
            result = self._one(stmt, schema, row_limit)
        return result

    def _one(self, stmt: str, schema: str | None, row_limit: int) -> QueryResult:
        head = stmt.lstrip()[:20].lower()
        if head.startswith(("create", "drop", "alter", "insert")):
            try:
                tree = sqlglot.parse_one(stmt, read="duckdb")
            except sqlglot.errors.SqlglotError as e:
                raise EngineError(str(e)) from e
            handled = self._ddl(tree, schema)
            if handled is not None:
                return handled
        return self._query(stmt, schema, row_limit)

    def _query(self, stmt: str, schema: str | None, row_limit: int) -> QueryResult:
        text = _info_to_local(stmt)
        rewritten = replace_tables(f'use "{schema}"; {text}' if schema else text, _resolver())
        con = _connect("delta_scan" in rewritten)
        try:
            if _IS in text:
                _fill_info_schema(con)
            try:
                cur = con.execute(rewritten)
                if cur.description is None:
                    return QueryResult([], [], False)
                cols = [d[0] for d in cur.description]
                rows = cur.fetchmany(row_limit + 1)
            except duckdb.Error as e:
                raise EngineError(str(e)) from e
        finally:
            con.close()
        return QueryResult(cols, [list(r) for r in rows[:row_limit]], len(rows) > row_limit)

    def _ddl(self, tree: exp.Expression, schema: str | None) -> QueryResult | None:
        done = QueryResult([], [], False)
        if isinstance(tree, exp.Create):
            kind = str(tree.args.get("kind") or "").upper()
            target = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
            if kind == "SCHEMA":
                # sqlglot reads `a.b` after CREATE SCHEMA as a table with catalog a and db b
                self.create_schema(_require_catalog(target.catalog or None if target.db else None), target.db or target.name, if_not_exists=bool(tree.args.get("exists")))
                return done
            if kind == "TABLE" and isinstance(target, exp.Table):
                c, s, n = _parts(target)
                s = s or schema
                if not s:
                    raise EngineError("name the schema, for example catalog.schema.table")
                c = _require_catalog(c)
                if tree.expression is not None:  # CREATE TABLE ... AS SELECT
                    with arrow_reader(tree.expression.sql("duckdb")) as reader:
                        _create_table_from_reader(c, s, n, reader)
                    return done
                cols = [(d.name, d.args["kind"].sql("duckdb")) for d in (tree.this.expressions if isinstance(tree.this, exp.Schema) else []) if isinstance(d, exp.ColumnDef)]
                if not cols:
                    raise EngineError("a table needs at least one column")
                con = duckdb.connect(":memory:")
                try:
                    try:
                        _create_table_from_reader(c, s, n, _empty_reader(con, cols))
                    except duckdb.Error as e:
                        raise EngineError(str(e)) from e
                finally:
                    con.close()
                return done
            return None
        if isinstance(tree, exp.Drop):
            kind = str(tree.args.get("kind") or "").upper()
            target = (tree.args.get("tables") or [None])[0]
            if target is None:
                return None
            if kind == "SCHEMA":
                fqn = f"{_require_catalog(target.catalog or None)}.{target.db or target.name}"
                uc_access.manage(fqn, f"drop schema {fqn}")
                request("DELETE", f"schemas/{seg(fqn)}")
                uc_access.forget(fqn)
                return done
            if kind in ("TABLE", "VIEW"):
                c, s, n = _parts(target)
                self.drop_table(_require_catalog(c), s or schema or "", n)
                return done
            return None
        if isinstance(tree, exp.Alter):
            raise EngineError("Unity Catalog OSS cannot rename tables or change them with ALTER; drop and recreate the table instead")
        if isinstance(tree, exp.Insert):
            target = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
            if tree.expression is None:
                raise EngineError("INSERT INTO a Unity Catalog table needs a SELECT or VALUES source")
            c, s, n = _parts(target)
            c, s = _require_catalog(c), s or schema or ""
            uc_access.modify_table(f"{c}.{s}.{n}", f"insert into {c}.{s}.{n}")
            row = delta_row(c, s, n)
            names = [col.name for col in tree.this.expressions] if isinstance(tree.this, exp.Schema) else None
            positional = names or [f["name"] for f in json.loads(DeltaTable(row["path"]).schema().to_json())["fields"]]
            with arrow_reader(f"select * from ({tree.expression.sql('duckdb')}) as q") as reader:
                out = write_reader(row["path"], reader, mode="overwrite" if tree.args.get("overwrite") else "append", positional_names=positional)
            return QueryResult(["num_inserted_rows"], [[out["metrics"].get("num_added_rows", 0)]], False)
        return None

    def schemas(self) -> list[dict[str, str]]:
        snap = snapshot()
        return [{"catalog": c, "schema": sn} for c in snap["catalogs"] for sn in snap["schemas"][c]]

    def catalog_names(self) -> list[str]:
        """Every catalog, including those with no schemas, which information_schema cannot show."""
        return list(snapshot()["catalogs"])

    def tables(self, schema: str) -> list[dict[str, str]]:
        snap = snapshot()
        return sorted(({"name": t["name"], "type": "BASE TABLE"} for (c, sn), ts in snap["tables"].items() if sn == schema for t in ts), key=lambda t: t["name"])

    def columns(self, schema: str, table: str) -> list[dict[str, str]]:
        for (c, sn), ts in snapshot()["tables"].items():
            for t in ts:
                if sn == schema and t["name"] == table:
                    return [{"name": col["name"], "type": col.get("type_text") or col.get("type_name")} for col in t.get("columns") or []]
        return []

    # ----- catalog hooks (used by routers/catalog.py when present) -----

    def create_catalog(self, name: str, comment: str | None = None) -> None:
        uc_access.require_admin(f"create catalog {name}")
        root = uc_server.target().managed_dir / "catalogs" / name
        request("POST", "catalogs", body={"name": name, "comment": comment, "storage_root": uc_server.file_url(root)})
        uc_access.record_owner(name)
        # The explorer lists a catalog through its schemas, and UC OSS creates none; Databricks adds `default` the same way.
        self.create_schema(name, "default")

    def drop_catalog(self, name: str, force: bool = False) -> None:
        uc_access.manage(name, f"drop catalog {name}")
        request("DELETE", f"catalogs/{seg(name)}", params={"force": "true" if force else None})
        uc_access.forget(name)

    def create_schema(self, catalog: str, name: str, comment: str | None = None, if_not_exists: bool = False) -> None:
        uc_access.create_schema(catalog, name)
        try:
            request("POST", "schemas", body={"catalog_name": catalog, "name": name, "comment": comment})
        except UCError as e:
            if not (if_not_exists and e.status == 409):
                raise
        else:
            uc_access.record_owner(f"{catalog}.{name}")

    def drop_table(self, catalog: str, schema: str, name: str) -> None:
        fqn = f"{catalog}.{schema}.{name}"
        uc_access.manage(fqn, f"drop {fqn}")
        t = _table(catalog, schema, name)
        request("DELETE", f"tables/{seg(fqn)}")
        uc_access.forget(fqn)
        path = _location_path(t.get("storage_location"))
        if path and Path(path).is_dir() and uc_server.target().tables_dir.resolve() in Path(path).resolve().parents:
            shutil.rmtree(path, ignore_errors=True)

    def volumes(self) -> dict[tuple[str, str], list[str]]:
        return {k: sorted(v["name"] for v in vols) for k, vols in snapshot()["volumes"].items() if vols}

    def volume_root(self, catalog: str, schema: str, name: str) -> Path | None:
        try:
            v = request("GET", f"volumes/{seg(f'{catalog}.{schema}.{name}')}")
        except UCError as e:
            if e.status == 404:
                return None
            raise
        path = _location_path(v.get("storage_location"))
        if path is None:
            raise EngineError(f"volume {catalog}.{schema}.{name} is stored at {v.get('storage_location')}, which is not on this machine")
        return Path(path)

    def create_volume(self, catalog: str, schema: str, name: str) -> None:
        uc_access.create_volume(catalog, schema, name)
        request("POST", "volumes", body={"catalog_name": catalog, "schema_name": schema, "name": name, "volume_type": "MANAGED"})
        uc_access.record_owner(f"{catalog}.{schema}.{name}")

    def drop_volume(self, catalog: str, schema: str, name: str) -> None:
        fqn = f"{catalog}.{schema}.{name}"
        uc_access.manage(fqn, f"drop volume {fqn}")
        request("DELETE", f"volumes/{seg(fqn)}")
        uc_access.forget(fqn)

    def function_rows(self) -> list[dict]:
        out = []
        for (c, sn), fns in snapshot()["functions"].items():
            for f in fns:
                params = (f.get("input_params") or {}).get("parameters") or []
                out.append({"catalog": c, "schema": sn, "name": f["name"], "type": "function", "return_type": f.get("full_data_type") or f.get("data_type"),
                            "parameters": [{"name": p["name"], "type": p.get("type_text")} for p in params],
                            "definition": f.get("routine_definition"), "description": f.get("comment")})
        return out

    def table_location(self, catalog: str, schema: str, name: str) -> str | None:
        return _table(catalog, schema, name).get("storage_location")

    # ----- admin -----

    def get_config(self) -> dict[str, Any]:
        st = uc_server.status()
        meta = st["metastore"]
        return {"url": st["url"], "version": st["version"], "data_dir": st["data_dir"], "java_home": st["java_home"], **({"metastore": meta["name"]} if meta else {})}

    def configure(self, patch: dict[str, Any]) -> None:
        raise EngineError("Unity Catalog has no editable connection settings; it is managed by this workspace or, when attached, by its shared metastore")

    def test(self, patch: dict[str, Any]) -> Health:
        return self.health()

    def health(self) -> Health:
        st = uc_server.status()
        if st["state"] == "running":
            t0 = time.perf_counter()
            try:
                request("GET", "catalogs", params={"max_results": 1})
            except UCError as e:
                return {"status": "unreachable", "detail": str(e), "version": None, "latency_ms": None}
            return {"status": "ready", "detail": st["detail"], "version": f"Unity Catalog {st['version']}", "latency_ms": round((time.perf_counter() - t0) * 1000)}
        if st["java_home"] is None and st["state"] == "not_installed":
            return {"status": "unavailable", "detail": st["detail"], "version": None, "latency_ms": None}
        return {"status": "stopped", "detail": st["detail"], "version": None, "latency_ms": None}

    def is_ready(self) -> bool:
        return uc_server.status()["state"] == "running"

    def start(self) -> None:
        uc_server.start()

    def stop(self) -> None:
        meta = uc_server.attached()
        if meta:
            raise EngineError(f"This workspace uses the shared metastore {meta['name']}. Stop it in the account console (Metastores).")
        uc_server.stop()

    def dbt_profile(self) -> str:
        return ""


register("uc", UcEngine())
