# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import hashlib
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import threading
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep, time as epoch

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from app import dbsig, dbtmeta, workers
from app.ai import context as ai_context
from app.ai.governance import datarules
from app.ai.gateway import GatewayError, chat
from app.auth import data_access, rbac
from app.dbtsync import load_synced as _dbt_graph
from app.engines import EngineError, QueryResult, default_engine_name, duckdb_engine, engine_names, get_engine
from app.engines.base import quote_ident, quote_string
from app.governance import context as governance_context
from app.governance import data_policy, drop_cleanup, system_tables
from app.governance.rewrite import DataPolicyDenied
from app.lake import delta as lake_delta
from app.lake import uc_access, uc_server
from app.ops import quotas
from app.paths import data_dir
from app.quality import suites as quality_suites
from app.routers.settings import audit, current_principal
from app import pagination as pg
from app.pagination_routes import bounded, paged
from app.stores import catalog as store
from app.stores import metastores as metastores_store
from app.stores import ml as ml_store
from app.stores import settings as settings_store


@asynccontextmanager
async def _lifespan(_):
    start_inventory_refresher()  # the primary keeps the snapshot of the inventory that the front processes serve (`_publish_inventory`)
    yield


router = APIRouter(prefix="/api/catalog", tags=["catalog"], lifespan=_lifespan)
log = logging.getLogger("uvicorn.error")

_INTERNAL_NAMES = ("information_schema", "pg_catalog", "pg_toast")
INTERNAL_SCHEMAS = "(" + ",".join(f"'{n}'" for n in _INTERNAL_NAMES) + ")"
# Engine-internal catalogs that hold no user data (DuckDB always attaches `system` and `temp`).
HIDDEN_CATALOGS = {"duckdb": {"system", "temp"}}

# privilege -> (what it allows, beta). Grants are recorded in the catalog store and the engines do not enforce them, except for Unity Catalog in a
# workspace attached to a shared metastore: its grants and owners live in the metastore's store and `app/lake/uc_access.py` enforces them.
PRIVILEGE_INFO: dict[str, tuple[str, bool]] = {
    "ALL PRIVILEGES": ("gives all privileges but MANAGE, as in Databricks", False),
    "APPLY TAG": ("gives ability to apply tags to an object", False),
    "BROWSE": ("gives ability to discover objects and see their names, descriptions and tags without access to the data", False),
    "CREATE FUNCTION": ("gives ability to create functions in a schema", False),
    "CREATE SCHEMA": ("gives ability to create schemas in a catalog", False),
    "CREATE TABLE": ("gives ability to create tables and views in a schema", False),
    "CREATE VOLUME": ("gives ability to create volumes in a schema", False),
    "DELETE": ("gives ability to delete data from a table", True),
    "EXECUTE": ("gives ability to call a function", False),
    "INSERT": ("gives ability to insert data into a table", True),
    "MANAGE": ("gives ownership-like ability for the object, such as managing permissions, dropping, or renaming", False),
    "MODIFY": ("gives ability to add, delete, and modify data to or from an object", False),
    "READ METADATA": ("gives ability to view all metadata for an object, including permissions", False),
    "READ VOLUME": ("gives ability to read files in a volume", False),
    "SELECT": ("gives read access to an object", False),
    "UPDATE": ("gives ability to update data in a table", True),
    "USE CATALOG": ("gives ability to look up objects in a catalog", False),
    "USE SCHEMA": ("gives ability to look up objects in a schema", False),
    "WRITE VOLUME": ("gives ability to add, replace and delete files in a volume", False),
}
_COMMON = ["ALL PRIVILEGES", "MANAGE", "READ METADATA"]
PRIVILEGES = {
    "catalog": ["APPLY TAG", "BROWSE", "CREATE FUNCTION", "CREATE SCHEMA", "CREATE TABLE", "CREATE VOLUME", "EXECUTE", "MODIFY", "READ VOLUME", "SELECT", "USE CATALOG", "USE SCHEMA", "WRITE VOLUME"] + _COMMON,
    "schema": ["APPLY TAG", "CREATE FUNCTION", "CREATE TABLE", "CREATE VOLUME", "EXECUTE", "MODIFY", "READ VOLUME", "SELECT", "USE SCHEMA", "WRITE VOLUME"] + _COMMON,
    "table": ["APPLY TAG", "DELETE", "INSERT", "MODIFY", "SELECT", "UPDATE"] + _COMMON,
    "view": ["APPLY TAG", "SELECT"] + _COMMON,
    "volume": ["APPLY TAG", "READ VOLUME", "WRITE VOLUME"] + _COMMON,
    "function": ["APPLY TAG", "EXECUTE"] + _COMMON,
}
_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_\-]*$")
MAX_COMMENT, MAX_TAG_KEY, MAX_TAG_VALUE = 4096, 255, 1000
_COLUMN_TYPE = re.compile(r"^[A-Za-z0-9_ ,()\[\]<>:]+$")
MAX_UPLOAD_BYTES, MAX_UPLOAD_FILES = 2 * 1024**3, 100  # one volume upload request: bytes streamed to disk and files in it


# ---------- helpers ----------

_shared_meta: ContextVar[dict[str, str] | None] = ContextVar("catalog_shared_metastore", default=None)
_shared_src: ContextVar[data_access.MetastoreSource | None] = ContextVar("catalog_shared_source", default=None)


def _engine(name: str | None):
    try:
        eng = get_engine(name)
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))
    _shared_meta.set(uc_server.attached() if eng.name == "uc" else None)  # the request's objects are the shared metastore's: decided with its grants and owners
    _shared_src.set(None)
    return eng


def _run(eng, sql: str, limit: int = 100000) -> QueryResult:
    try:
        return eng.execute(sql, limit)
    except DataPolicyDenied as e:
        raise HTTPException(status_code=403, detail=str(e))
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _lit(eng, s: str) -> str:
    """A string literal in the dialect of `eng` (a backslash is an escape in chDB and Spark, so it is doubled there)."""
    return quote_string(s, eng.name)


def _q(eng, *parts: str) -> str:
    return ".".join(quote_ident(p, eng.name) for p in parts)


def _json(v):
    if v is None or isinstance(v, (bool, str)):
        return v
    if isinstance(v, int):
        return v if abs(v) < 2**53 else str(v)
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, (list, tuple)):
        return [_json(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _json(x) for k, x in v.items()}
    if isinstance(v, (datetime, date, time)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (bytes, bytearray)):
        return "0x" + bytes(v).hex()
    return str(v)


def _kind_of(tbl_type: str) -> str:
    return "VIEW" if "VIEW" in tbl_type.upper() else "TABLE"


def _hidden(eng) -> set[str]:
    return HIDDEN_CATALOGS.get(eng.name, set())


def _object_id(eng, fqn: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"lakehouse:{eng.name}:{fqn}"))


NEEDS_PRIMARY = 421  # a front process answers this status, with `X-Lakehouse-Retry: primary`, for what only the primary can answer: the proxy then sends the request to the primary
SNAPSHOT_MAX_AGE = 120.0  # seconds: a front answers from the snapshot only when the primary last verified it at most this long ago
PUBLISH_LOOK_SECONDS = 2.0  # `_inventory` compares the live inventory with the snapshot at most this often (and so writes at most this often)
PUBLISH_REWRITE_SECONDS = 30.0  # an unchanged snapshot is saved again this often, so its age keeps meaning "verified recently"
REFRESH_TICK_SECONDS = 10.0  # how often the refresher thread looks at whether anything may have changed
REFRESH_MAX_AGE = 60.0  # the refresher recomputes the snapshot when it is older than this, whatever the files say

_publish_lock = threading.Lock()
_published_looked = _published_written = float("-inf")  # monotonic times of the last comparison and the last write
_published_digest: str | None = None
_refresher: threading.Thread | None = None
_refresher_lock = threading.Lock()


def needs_primary() -> HTTPException:
    return HTTPException(status_code=NEEDS_PRIMARY, detail="needs the primary", headers={"X-Lakehouse-Retry": "primary"})


def stored_inventory(eng, system: bool = True) -> tuple[dict[str, dict[str, list[dict]]], list[dict]]:
    """The inventory and the user-defined function rows as the primary saved them (`_publish_inventory`), for a front process, which cannot open the warehouse. The inventory is
    what `_raw_inventory` returns: without the `system` catalog, which `_inventory` adds. Raises `needs_primary()` when the engine is not DuckDB, nothing was saved yet or the
    primary has not verified it for SNAPSHOT_MAX_AGE seconds. The result is shared: callers must not change it."""
    snap = store.load_inventory() if eng.name == "duckdb" else None
    if snap is None or epoch() - snap[2] > SNAPSHOT_MAX_AGE:
        raise needs_primary()
    inv, funcs, _ = snap
    if system:
        return inv, funcs
    kept = {c: {s: ts for s, ts in schs.items() if s not in _INTERNAL_NAMES} for c, schs in inv.items()}
    return {c: schs for c, schs in kept.items() if schs or not inv[c]}, funcs


def _raw_inventory(eng, system: bool = False) -> dict[str, dict[str, list[dict]]]:
    """{catalog: {schema: [{"name", "type"}]}} in name order, from the engine, without the `system` catalog. Schemas with no tables are kept.

    Engine-internal schemas (information_schema, pg_catalog) are left out unless `system` is set."""
    skip = "" if system else f"where schema_name not in {INTERNAL_SCHEMAS}"
    tskip = "" if system else f"where table_schema not in {INTERNAL_SCHEMAS}"
    raw = getattr(eng, "inner", eng)  # the whole catalog, not the person's cut of it: the caller filters (`_visible_inventory`), and registered Delta tables are pruned against this list (`mark_tables`)
    schemata = _run(raw, f"select catalog_name, schema_name from information_schema.schemata {skip} order by 1, 2")
    tables = _run(raw, f"select table_catalog, table_schema, table_name, table_type from information_schema.tables {tskip} order by 1, 2, 3")
    hidden = _hidden(eng)
    inv: dict[str, dict[str, list[dict]]] = {}
    for cat, sch in schemata.rows:
        if cat not in hidden:
            inv.setdefault(cat, {}).setdefault(sch, [])
    for cat, sch, name, ttype in tables.rows:
        if cat not in hidden:
            inv.setdefault(cat, {}).setdefault(sch, []).append({"name": name, "type": _kind_of(ttype)})
    if hasattr(eng, "catalog_names"):  # catalogs without schemas do not appear in information_schema
        for cat in eng.catalog_names():
            inv.setdefault(cat, {})
        inv = dict(sorted(inv.items()))
    if eng.name == "duckdb":
        lake_delta.mark_tables(inv)  # registered Delta views are tables
    return inv


def _inventory(eng, system: bool = False) -> dict[str, dict[str, list[dict]]]:
    """{catalog: {schema: [{"name", "type"}]}} in name order. Schemas with no tables are kept.

    Engine-internal schemas (information_schema, pg_catalog) are left out unless `system` is set. A front process reads the primary's snapshot instead of the engine (`stored_inventory`)."""
    inv = _raw_inventory(eng, system) if workers.is_primary() else stored_inventory(eng, system)[0]
    if eng.name == "duckdb":
        if system and workers.is_primary():
            _publish_inventory(eng, inv)
        inv = dict(sorted({**inv, **system_tables.inventory()}.items()))  # the `system` catalog: the resolver shows each table to whoever may read it (audit.read for the audit log, catalog.read for the lineage tables)
    return inv


def _publish_inventory(eng, inv: dict[str, dict[str, list[dict]]], force: bool = False) -> None:
    """Primary only: save `inv` (the complete inventory of a DuckDB warehouse, before `system_tables` is added) and the user-defined functions as the snapshot the front processes
    read, when it differs from the last one saved or the last save is PUBLISH_REWRITE_SECONDS old. It looks at most every PUBLISH_LOOK_SECONDS (`force`: now) and never waits for
    another thread that is doing it. A snapshot that cannot be taken or saved is logged: the live answer of the caller does not depend on it."""
    global _published_looked, _published_written, _published_digest
    if not _publish_lock.acquire(blocking=False):
        return
    try:
        now = monotonic()
        if not force and now - _published_looked < PUBLISH_LOOK_SECONDS:
            return
        _published_looked = now
        funcs = _function_rows(getattr(eng, "inner", eng))
        digest = hashlib.sha1(json.dumps([inv, funcs]).encode()).hexdigest()
        if digest == _published_digest and now - _published_written < PUBLISH_REWRITE_SECONDS:
            return
        store.save_inventory(inv, funcs)
        _published_digest, _published_written = digest, now
    except (HTTPException, EngineError, sqlite3.Error) as e:
        log.warning("the catalog inventory snapshot was not saved: %s", e)
    finally:
        _publish_lock.release()


def refresh_inventory() -> None:
    """Primary only: compute the inventory from the engine and save it as the snapshot (see `_publish_inventory`), even when no request asked for it. Opens the warehouse the usual
    way (`duckdb_lock`, which closes it again after its linger time)."""
    eng = get_engine("duckdb")
    _publish_inventory(eng, _raw_inventory(eng, True), force=True)


def _inventory_signature() -> tuple:
    """Stat signatures of what the inventory is computed from: the warehouse file (and the write-ahead log DuckDB keeps next to it) and the registry of Delta tables."""
    wal = Path(f"{duckdb_engine.DB_PATH}.wal")
    return dbsig.signature(duckdb_engine.DB_PATH), dbsig.signature(wal), dbsig.signature(data_dir("lake") / "lake.sqlite")


def _refresh_loop() -> None:
    seen = None
    while True:
        try:
            signature = _inventory_signature()  # taken before the computation, so a change made while it runs is seen on the next tick
            saved = store.load_inventory()
            if signature != seen or saved is None or epoch() - saved[2] >= REFRESH_MAX_AGE:
                refresh_inventory()
                seen = signature
        except Exception:  # noqa: BLE001 - a warehouse that is busy now may answer on the next tick
            log.exception("refreshing the catalog inventory snapshot failed")
        sleep(REFRESH_TICK_SECONDS)


def start_inventory_refresher() -> None:
    """Start the daemon thread `catalog-inventory` (idempotent) that keeps the snapshot up to date. Called from the router's lifespan hook; a front process starts nothing."""
    global _refresher
    if not workers.is_primary():
        return
    with _refresher_lock:
        if _refresher is not None and _refresher.is_alive():
            return
        _refresher = threading.Thread(target=_refresh_loop, name="catalog-inventory", daemon=True)
        _refresher.start()


def _call(fn, *args):
    """Call an engine-provided hook, mapping engine errors to HTTP errors (Unity Catalog reports its own status codes)."""
    try:
        return fn(*args)
    except (DataPolicyDenied, uc_access.Denied) as e:
        raise HTTPException(status_code=403, detail=str(e))
    except EngineError as e:
        status = getattr(e, "status", 400)
        raise HTTPException(status_code=status if 400 <= status < 600 else 502, detail=str(e))


def _remote_volumes(eng) -> bool:
    """Engines that keep volumes themselves (Unity Catalog) instead of in the workspace's local volume store."""
    return hasattr(eng, "volume_root")


def _volume_exists(eng, catalog: str, schema: str, name: str) -> bool:
    if _remote_volumes(eng):
        return _call(eng.volume_root, catalog, schema, name) is not None
    return store.volume_exists(eng.name, catalog, schema, name)


def _volumes(eng, inv: dict[str, dict[str, list[dict]]]) -> dict[tuple[str, str], list[str]]:
    """Volumes whose schema still exists, keyed (catalog, schema)."""
    out: dict[tuple[str, str], list[str]] = {}
    if _remote_volumes(eng):
        return {k: v for k, v in _call(eng.volumes).items() if k[1] in inv.get(k[0], {})}
    for v in store.volumes_of(eng.name):
        if v["schema"] in inv.get(v["catalog"], {}):
            out.setdefault((v["catalog"], v["schema"]), []).append(v["name"])
    return out


def _function_rows(eng) -> list[dict]:
    """User-defined functions as the engine reports them: DuckDB macros, PostgreSQL routines. Other engines report none. A front process reads the primary's snapshot (`stored_inventory`)."""
    if not workers.is_primary():
        return stored_inventory(eng)[1]
    if hasattr(eng, "function_rows"):
        return _call(eng.function_rows)
    if eng.name == "duckdb":
        r = _run(eng, "select database_name, schema_name, function_name, function_type, return_type, parameters, parameter_types, macro_definition, description "
                      "from duckdb_functions() where not internal and database_name not in ('system', 'temp') order by 1, 2, 3")
        out = []
        for db, sch, name, ftype, rtype, params, ptypes, definition, desc in r.rows:
            names = list(params or [])
            types = list(ptypes or [])
            out.append({"catalog": db, "schema": sch, "name": name, "type": ftype, "return_type": rtype,
                        "parameters": [{"name": n, "type": types[i] if i < len(types) else None} for i, n in enumerate(names)],
                        "definition": definition, "description": desc})
        return out
    if eng.name.startswith("postgres"):
        r = _run(eng, "select routine_catalog, routine_schema, routine_name, routine_type, data_type, routine_definition from information_schema.routines "
                      f"where routine_schema not in {INTERNAL_SCHEMAS} order by 1, 2, 3")
        return [{"catalog": c, "schema": s, "name": n, "type": t.lower(), "return_type": rt, "parameters": [], "definition": d, "description": None}
                for c, s, n, t, rt, d in r.rows]
    return []


def _functions(eng, inv: dict[str, dict[str, list[dict]]]) -> dict[tuple[str, str], list[str]]:
    out: dict[tuple[str, str], list[str]] = {}
    for f in _function_rows(eng):
        if f["schema"] in inv.get(f["catalog"], {}) and f["name"] not in out.get((f["catalog"], f["schema"]), []):
            out.setdefault((f["catalog"], f["schema"]), []).append(f["name"])
    return out


def _require_table(eng, catalog: str, schema: str, table: str) -> str:
    """Return TABLE or VIEW, or raise 404."""
    if eng.name == "duckdb" and system_tables.is_table(catalog, schema, table):
        return "TABLE"
    r = _run(eng, f"select table_type from information_schema.tables where table_catalog = {_lit(eng, catalog)} and table_schema = {_lit(eng, schema)} and table_name = {_lit(eng, table)}")
    if not r.rows:
        raise HTTPException(status_code=404, detail=f"{catalog}.{schema}.{table} does not exist")
    if eng.name == "duckdb" and lake_delta.is_delta(catalog, schema, table):
        return "TABLE"
    return _kind_of(r.rows[0][0])


def _require_schema(eng, catalog: str, schema: str) -> None:
    if schema not in _inventory(eng, True).get(catalog, {}):
        raise HTTPException(status_code=404, detail=f"{catalog}.{schema} does not exist")


def _require_volume(eng, catalog: str, schema: str, name: str) -> Path:
    if not _volume_exists(eng, catalog, schema, name):
        raise HTTPException(status_code=404, detail=f"volume {catalog}.{schema}.{name} does not exist")
    root = _call(eng.volume_root, catalog, schema, name) if _remote_volumes(eng) else store.volume_dir(eng.name, catalog, schema, name)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _columns(eng, catalog: str, schema: str, table: str) -> list[dict]:
    if eng.name == "duckdb" and system_tables.is_table(catalog, schema, table):
        return system_tables.columns_of(table)
    r = _run(eng, "select column_name, data_type, is_nullable from information_schema.columns "
                  f"where table_catalog = {_lit(eng, catalog)} and table_schema = {_lit(eng, schema)} and table_name = {_lit(eng, table)} order by ordinal_position")
    cols = [{"name": n, "type": t, "nullable": str(nl).upper() != "NO"} for n, t, nl in r.rows]
    if _is_delta(eng, catalog, schema, table):  # the engine's view over a Delta table marks every column nullable; the table's own schema says which ones refuse a null
        try:
            flags = lake_delta.nullable_columns(catalog, schema, table, eng.name)
        except EngineError:  # an unreadable log is reported by the Delta tab; the columns still list
            return cols
        cols = [{**c, "nullable": flags.get(c["name"], c["nullable"])} for c in cols]
    return cols


def _scalar(eng, sql: str):
    r = _run(eng, sql, 1)
    return r.rows[0][0] if r.rows else None


def _db_path(eng, catalog: str) -> str | None:
    """File backing a catalog, for engines where a catalog is a database file."""
    if eng.name != "duckdb":
        return None
    try:
        return _scalar(eng, f"select path from duckdb_databases() where database_name = {_lit(eng, catalog)}")
    except HTTPException:
        return None


def _is_delta(eng, catalog: str, schema: str, table: str) -> bool:
    """A Delta table on local storage: a registered lake table (DuckDB) or a local Unity Catalog table."""
    return eng.name in ("duckdb", "uc") and lake_delta.is_delta(catalog, schema, table, eng.name)


def _size_bytes(eng, catalog: str, schema: str, table: str) -> int | None:
    if eng.name in ("duckdb", "uc"):
        return lake_delta.size_bytes(catalog, schema, table, eng.name)
    if not eng.name.startswith("postgres"):
        return None
    try:
        return _scalar(eng, f"select pg_total_relation_size({_lit(eng, _q(eng, schema, table))})")
    except HTTPException:
        return None


def _depth_kind(eng, fqn: str) -> tuple[str, list[str]]:
    """Resolve a dotted name to (kind, parts) and verify the object exists."""
    parts = fqn.split(".")
    inv = _inventory(eng, True)
    if len(parts) == 1 and parts[0] in inv:
        return "catalog", parts
    if len(parts) == 2 and parts[1] in inv.get(parts[0], {}):
        return "schema", parts
    if len(parts) == 3:
        for t in inv.get(parts[0], {}).get(parts[1], []):
            if t["name"] == parts[2]:
                return t["type"].lower(), parts
        if _volume_exists(eng, *parts):
            return "volume", parts
        if parts[2] in _functions(eng, inv).get((parts[0], parts[1]), []):
            return "function", parts
    raise HTTPException(status_code=404, detail=f"{fqn} does not exist")


def _dbt_info(g: dbtmeta.Graph | None, fqn: str) -> dict | None:
    if not g or fqn not in g.by_fqn:
        return None
    n = g.nodes[g.by_fqn[fqn]]
    return {"unique_id": n["id"], "resource_type": n["type"], "materialized": n["materialized"], "description": n["description"], "path": n["path"]}


def _item(fqn: str, kind: str, **extra) -> dict:
    parts = fqn.split(".")
    return {"fqn": fqn, "kind": kind, "catalog": parts[0], "schema": parts[1] if len(parts) > 1 else None, "name": parts[-1], **extra}


def _live_items(eng, rows: list[dict], key: str, p: dict) -> list[dict]:
    """Keep store rows whose object still exists and that `p` may see (favorites and recents are the workspace's, not one person's), shaped as catalog items."""
    inv = _inventory(eng, True)
    vols = _volumes(eng, inv)
    funcs = None
    out = []
    for r in rows:
        parts = r["fqn"].split(".")
        kind = None
        if len(parts) == 1 and parts[0] in inv:
            kind = "CATALOG"
        elif len(parts) == 2 and parts[1] in inv.get(parts[0], {}):
            kind = "SCHEMA"
        elif len(parts) == 3:
            kind = next((t["type"] for t in inv.get(parts[0], {}).get(parts[1], []) if t["name"] == parts[2]), None)
            if not kind and parts[2] in vols.get((parts[0], parts[1]), []):
                kind = "VOLUME"
            if not kind:
                funcs = funcs if funcs is not None else _functions(eng, inv)
                if parts[2] in funcs.get((parts[0], parts[1]), []):
                    kind = "FUNCTION"
        if kind and _sees(p, ".".join(parts[:2]) if kind in ("VOLUME", "FUNCTION") else r["fqn"]):  # volumes and functions follow their schema, as in the explorer tree
            out.append(_item(r["fqn"], kind, ts=r[key]))
    return out


def _valid_name(name: str, what: str) -> str:
    name = name.strip()
    if not _NAME.match(name):
        raise HTTPException(status_code=400, detail=f"{what} names can contain letters, digits, underscores and hyphens, and cannot start with a hyphen")
    return name


def _object_name(name: str, what: str) -> str:
    """Schema and table names: any text the engine can quote, except what a dotted name or URL path cannot carry."""
    name = name.strip()
    if not name:
        raise HTTPException(status_code=400, detail=f"{what} name is required")
    if len(name) > 255 or any(ch in "./\\" or ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise HTTPException(status_code=400, detail=f"{what} names are at most 255 characters and cannot contain periods, slashes or control characters")
    return name


_LEVEL_KINDS = ("catalog", "schema", "table")  # access list kind by depth of the dotted name; a table's list inherits its schema's and catalog's


def _level_kind(fqn: str) -> str:
    return _LEVEL_KINDS[min(fqn.count("."), 2)]


def _decide(p: dict, fqn: str, needed: str, privilege: str | None = None) -> rbac.ObjectDecision:
    """The resolver's decision for the catalog, schema or table `fqn` of the request's engine: with this workspace's grants, or with the shared metastore's own
    (loaded once per request) when the engine is Unity Catalog in an attached workspace. `privilege` is what the check stands for when it is not the data of a table
    (READ VOLUME, WRITE VOLUME, CREATE TABLE ...): only a grant of that privilege counts."""
    meta = _shared_meta.get()
    if meta is None:
        return rbac.decide_object(p["id"], _level_kind(fqn), fqn, needed, privilege=privilege)
    src = _shared_src.get()
    if src is None:
        src = data_access.MetastoreSource(meta["id"])
        _shared_src.set(src)
    return rbac.decide_object(p["id"], _level_kind(fqn), fqn, needed, source=src, privilege=privilege)


def _need(p: dict, fqn: str, needed: str, privilege: str | None = None, label: str | None = None) -> None:
    """403 unless `p` holds `needed` on the catalog, schema or table `fqn`: its access list, the grants made in Permissions on it and on its containers, decided by
    the resolver. What nobody granted is open or closed according to the workspace's table access mode (a shared metastore is always closed). The refusal names the
    privilege the SQL path would name (`privilege` when it is not the usual one for the level, for example CREATE TABLE or READ VOLUME, which also decides which grants
    count) and the usage privilege of a catalog or schema when that is what is missing."""
    d = _decide(p, fqn, needed, privilege)
    if not d.allowed:
        kind = _level_kind(fqn)
        if d.missing:
            raise HTTPException(status_code=403, detail=f"Blocked by table access: you need {d.missing[0]} on {d.missing[1]} {d.missing[2]}: {d.steps[-1]['text']}")
        raise HTTPException(status_code=403, detail=f"Blocked by table access: you need {privilege or data_access.privilege_for(kind, needed)} on {label or kind} {fqn}: "
                                                    f"{d.steps[-1]['text'] if d.steps else d.reason}")


def _sees(p: dict, fqn: str) -> bool:
    return _decide(p, fqn, "CAN_VIEW").allowed


# ---------- legacy listing endpoints (used by other pages) ----------

@router.get("/engines", **bounded("the registered engines: a fixed set of at most a dozen names"))
def engines():
    return {"default": default_engine_name(), "engines": engine_names()}


@router.get("/schemas", **paged(None))
def schemas(engine: str | None = None, p: dict = Depends(current_principal)):
    try:
        return sorted((s for s in _engine(engine).schemas() if _sees(p, f"{s['catalog']}.{s['schema']}")), key=lambda s: (s["catalog"], s["schema"]))
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/tables", **paged(None))
def tables(schema: str = "main", engine: str | None = None, p: dict = Depends(current_principal)):
    try:
        eng = _engine(engine)
        catalogs = {s["catalog"] for s in eng.schemas() if s["schema"] == schema}
        return sorted((t for t in eng.tables(schema) if any(_sees(p, f"{c}.{schema}.{t['name']}") for c in catalogs)), key=lambda t: (t["name"], t["type"]))
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/columns", **paged(None))
def columns(table: str, schema: str = "main", engine: str | None = None, p: dict = Depends(current_principal)):
    try:
        eng = _engine(engine)
        if not any(_sees(p, f"{s['catalog']}.{schema}.{table}") for s in eng.schemas() if s["schema"] == schema):
            return []
        return eng.columns(schema, table)
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ---------- explorer tree and landing tabs ----------

def _visible_inventory(eng, p: dict, system: bool = False) -> dict[str, dict[str, list[dict]]]:
    """The inventory of what `p` may see: catalogs, schemas and tables they hold CAN_VIEW on (the explorer tree and the suggestions use the same cut)."""
    return {c: {s: [t for t in ts if _sees(p, f"{c}.{s}.{t['name']}")] for s, ts in schs.items() if _sees(p, f"{c}.{s}")}
            for c, schs in _inventory(eng, system).items() if _sees(p, c)}


@router.get("/tree", **paged("catalogs"))
def tree(engine: str | None = None, system: bool = False, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    inv = _visible_inventory(eng, p, system)
    vols, funcs = _volumes(eng, inv), _functions(eng, inv)
    owners, tags = _all_owners(eng), store.all_tags()

    def meta(fqn: str) -> dict:
        return {"owner": owners.get(fqn, store.DEFAULT_OWNER), "tags": tags.get(fqn, [])}

    return {
        "engine": eng.name,
        "can_create_catalog": hasattr(eng, "create_catalog"),
        "catalogs": [
            {"name": c, **meta(c), "schemas": [
                {"name": s, **meta(f"{c}.{s}"),
                 "tables": [{**t, **meta(f"{c}.{s}.{t['name']}")} for t in ts],
                 "volumes": [{"name": v, **meta(f"{c}.{s}.{v}")} for v in vols.get((c, s), [])],
                 "functions": [{"name": f, **meta(f"{c}.{s}.{f}")} for f in funcs.get((c, s), [])]}
                for s, ts in schs.items()]}
            for c, schs in inv.items()
        ],
        "tag_keys": store.tag_keys(),
    }


@router.get("/suggested", **bounded("the response is cut to 20 items in code (`(viewed + items)[:20]`)"))
def suggested(engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    inv = _visible_inventory(eng, p)
    g, _ = _dbt_graph()
    viewed = [{**i, "reason": "You viewed", "rank": -1} for i in _live_items(eng, [{"fqn": r["fqn"], "ts": r["opened_at"]} for r in store.recents(p["username"], 8)], "ts", p)]
    seen = {i["fqn"] for i in viewed}
    fqns = [f"{c}.{s}.{t['name']}" for c, schs in inv.items() for s, ts in schs.items() for t in ts]
    modified = store.last_modified(fqns)
    kinds = {f"{c}.{s}.{t['name']}": t["type"] for c, schs in inv.items() for s, ts in schs.items() for t in ts}
    items = []
    for fqn in fqns:
        if fqn in seen:
            continue
        info = _dbt_info(g, fqn)
        if info and info["resource_type"] == "seed":
            reason = "Loaded by dbt seed"
        elif info:
            reason = f"Built by dbt model ({info['materialized']})"
        else:
            reason = "Available in this warehouse"
        items.append(_item(fqn, kinds[fqn], reason=reason, ts=modified.get(fqn), rank=0 if info else 1))
    items.sort(key=lambda i: (i["rank"], -(datetime.fromisoformat(i["ts"].replace("Z", "+00:00")).timestamp() if i["ts"] else 0), i["fqn"]))
    return (viewed + items)[:20]


@router.get("/favorites", **paged(None, ident=("fqn",)))
def favorites_list(engine: str | None = None, p: dict = Depends(current_principal)):
    rows = sorted((r for r in store.favorites(p["username"])), key=lambda r: r["fqn"])
    rows.sort(key=lambda r: r["added_at"], reverse=True)  # newest first; stable, so a tie on the time keeps the name order
    return _live_items(_engine(engine), [{"fqn": r["fqn"], "ts": r["added_at"]} for r in rows], "ts", p)


@router.get("/recents", **bounded("the store returns at most the last 50 objects the person opened (`store.recents(username, limit=50)`)"))
def recents_list(engine: str | None = None, p: dict = Depends(current_principal)):
    rows = [{"fqn": r["fqn"], "ts": r["opened_at"]} for r in store.recents(p["username"])]
    return _live_items(_engine(engine), rows, "ts", p)


class Ref(BaseModel):
    fqn: str


@router.put("/favorites")
def favorite_add(body: Ref, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, body.fqn, "CAN_VIEW")  # starring is also a way to ask whether a name exists
    kind, _ = _depth_kind(eng, body.fqn)
    store.add_favorite(body.fqn, kind, p["username"])
    return {"fqn": body.fqn, "favorite": True}


@router.delete("/favorites")
def favorite_remove(fqn: str, p: dict = Depends(current_principal)):
    store.remove_favorite(fqn, p["username"])
    return {"fqn": fqn, "favorite": False}


@router.post("/recents")
def recent_touch(body: Ref, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, body.fqn, "CAN_VIEW")
    kind, _ = _depth_kind(eng, body.fqn)
    store.touch_recent(body.fqn, kind, p["username"])
    return {"fqn": body.fqn}


# ---------- create / drop / rename ----------

class NewCatalog(BaseModel):
    name: str
    comment: str | None = None


@router.post("/catalogs")
def catalog_create(body: NewCatalog, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    if not hasattr(eng, "create_catalog"):
        raise HTTPException(status_code=400, detail=f"{eng.name} has one fixed catalog; catalogs can be created in Unity Catalog")
    name = _valid_name(body.name, "catalog")
    _need(p, name, "CAN_EDIT", "CREATE CATALOG")  # the answer the Unity Catalog REST proxy gives for the same request
    _call(eng.create_catalog, name, body.comment or None)
    store.set_owner_if_new(name, p["username"])
    store.add_event(name, "CREATE CATALOG", p["username"])
    audit(p, "catalog.create", "catalog", name, name)
    return {"fqn": name}


@router.delete("/catalogs/{catalog}")
def catalog_drop(catalog: str, force: bool = False, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, catalog, "CAN_MANAGE")
    if not hasattr(eng, "drop_catalog"):
        raise HTTPException(status_code=400, detail=f"catalogs cannot be dropped in {eng.name}")
    if catalog not in _inventory(eng, True):
        raise HTTPException(status_code=404, detail=f"catalog {catalog} does not exist")
    _call(eng.drop_catalog, catalog, force)
    audit(p, "catalog.drop", "catalog", catalog, catalog, {"force": force})
    drop_cleanup.cleanup(catalog, "catalog", p["username"], p.get("id"))
    return {"fqn": catalog}


class NewSchema(BaseModel):
    catalog: str
    name: str


@router.post("/schemas")
def schema_create(body: NewSchema, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, body.catalog, "CAN_EDIT", "CREATE SCHEMA")
    name = _object_name(body.name, "schema")
    inv = _inventory(eng, True)
    if body.catalog not in inv:
        raise HTTPException(status_code=404, detail=f"catalog {body.catalog} does not exist")
    if name in inv[body.catalog]:
        raise HTTPException(status_code=409, detail=f"schema {body.catalog}.{name} already exists")
    _run(eng, f"create schema {_q(eng, body.catalog, name)}")
    store.set_owner_if_new(f"{body.catalog}.{name}", p["username"])
    store.add_event(f"{body.catalog}.{name}", "CREATE SCHEMA", p["username"])
    audit(p, "schema.create", "schema", f"{body.catalog}.{name}", name)
    return {"fqn": f"{body.catalog}.{name}"}


class NewColumn(BaseModel):
    name: str
    type: str


class NewTable(BaseModel):
    catalog: str
    schema_name: str = Field(alias="schema")
    name: str
    columns: list[NewColumn]


@router.post("/tables")
def table_create(body: NewTable, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{body.catalog.strip()}.{body.schema_name.strip()}", "CAN_EDIT", "CREATE TABLE")
    catalog, schema, name = body.catalog.strip(), body.schema_name.strip(), body.name.strip()
    cols = [(c.name.strip(), c.type.strip()) for c in body.columns]
    if not cols or any(not n or not t for n, t in cols):
        raise HTTPException(status_code=400, detail="at least one column with a name and type is required")
    if any(not _COLUMN_TYPE.match(t) for _, t in cols):
        raise HTTPException(status_code=400, detail="column types can contain letters, digits, spaces, commas and brackets only, for example VARCHAR(20) or DECIMAL(10,2)")
    name = _object_name(name, "table")
    if len({n for n, _ in cols}) != len(cols):
        raise HTTPException(status_code=400, detail="column names must be unique")
    _require_schema(eng, catalog, schema)
    if any(t["name"] == name for t in _inventory(eng, True)[catalog][schema]) or _volume_exists(eng, catalog, schema, name):
        raise HTTPException(status_code=409, detail=f"{catalog}.{schema}.{name} already exists")
    # Column types are engine type names (INTEGER, VARCHAR(20), DECIMAL(10,2)); the engine validates them.
    _run(eng, f"create table {_q(eng, catalog, schema, name)} ({', '.join(f'{_q(eng, n)} {t}' for n, t in cols)})")
    fqn = f"{catalog}.{schema}.{name}"
    store.set_owner_if_new(fqn, p["username"])
    store.add_event(fqn, "CREATE TABLE", p["username"], f"{len(cols)} columns")
    audit(p, "table.create", "table", fqn, name, {"columns": len(cols)})
    return {"fqn": fqn}


@router.delete("/schemas/{catalog}/{schema}")
def schema_drop(catalog: str, schema: str, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}", "CAN_MANAGE")
    _require_schema(eng, catalog, schema)
    if store.volumes_of(eng.name) and any(v["catalog"] == catalog and v["schema"] == schema for v in store.volumes_of(eng.name)):
        raise HTTPException(status_code=400, detail=f"schema {catalog}.{schema} still contains volumes; drop them first")
    _run(eng, f"drop schema {_q(eng, catalog, schema)}")  # restrict: engines reject a non-empty schema
    audit(p, "schema.drop", "schema", f"{catalog}.{schema}", schema)
    drop_cleanup.cleanup(f"{catalog}.{schema}", "schema", p["username"], p.get("id"))
    return {"fqn": f"{catalog}.{schema}"}


@router.delete("/tables/{catalog}/{schema}/{table}")
def table_drop(catalog: str, schema: str, table: str, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}.{table}", "CAN_MANAGE")
    kind = _require_table(eng, catalog, schema, table)
    if eng.name == "duckdb" and lake_delta.is_delta(catalog, schema, table):
        _call(lake_delta.drop, catalog, schema, table)
    else:
        _run(eng, f"drop {kind.lower()} {_q(eng, catalog, schema, table)}")
    fqn = f"{catalog}.{schema}.{table}"
    store.add_event(fqn, f"DROP {kind}", p["username"])
    audit(p, "table.drop" if kind == "TABLE" else "view.drop", kind.lower(), fqn, table)
    drop_cleanup.cleanup(fqn, kind.lower(), p["username"], p.get("id"))
    return {"fqn": fqn}


class RenameBody(BaseModel):
    fqn: str
    name: str


@router.put("/rename")
def rename(body: RenameBody, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, body.fqn, "CAN_MANAGE")
    kind, parts = _depth_kind(eng, body.fqn)
    if kind not in {"table", "view", "volume"}:
        raise HTTPException(status_code=400, detail=f"a {kind} cannot be renamed")
    new = body.name.strip()
    if not new or new == parts[2]:
        raise HTTPException(status_code=400, detail="enter a new name")
    if kind != "volume":
        new = _object_name(new, kind)
    new_fqn = ".".join([parts[0], parts[1], new])
    if kind == "volume":
        if _remote_volumes(eng):
            raise HTTPException(status_code=400, detail="volumes of this catalog source cannot be renamed; create a new volume and copy the files")
        _valid_name(new, "volume")
        if store.volume_exists(eng.name, parts[0], parts[1], new):
            raise HTTPException(status_code=409, detail=f"volume {new_fqn} already exists")
        old_dir, new_dir = store.volume_dir(eng.name, *parts), store.volume_dir(eng.name, parts[0], parts[1], new)
        if old_dir.exists():
            old_dir.rename(new_dir)
        store.add_volume(eng.name, parts[0], parts[1], new)
        store.remove_volume(eng.name, *parts)
    elif eng.name == "duckdb" and lake_delta.is_delta(*parts):
        _call(lake_delta.rename, *parts, new)
    else:
        _run(eng, f"alter {kind} {_q(eng, *parts)} rename to {_q(eng, new)}")
    store.rename(body.fqn, new_fqn)
    ml_store.rename_acl("table", body.fqn, new_fqn)
    store.add_event(new_fqn, f"RENAME {kind.upper()}", p["username"], f"from {parts[2]}")
    audit(p, f"{kind}.rename", kind, new_fqn, new, {"from": body.fqn})
    return {"fqn": new_fqn}


# ---------- generic object metadata: comments, tags, owner, grants ----------

class CommentBody(BaseModel):
    fqn: str
    column: str | None = None
    text: str


class TagItem(BaseModel):
    key: str
    value: str = ""


class TagsBody(BaseModel):
    fqn: str
    column: str | None = None
    tags: list[TagItem]


class OwnerBody(BaseModel):
    fqn: str
    owner: str


class GrantBody(BaseModel):
    fqn: str
    principals: list[str]
    privileges: list[str]


class RevokeItem(BaseModel):
    principal: str
    privilege: str


class RevokeBody(BaseModel):
    fqn: str
    grants: list[RevokeItem]


def _check_column(eng, kind: str, parts: list[str], column: str, fqn: str) -> None:
    if kind not in {"table", "view"} or column not in {c["name"] for c in _columns(eng, *parts)}:
        raise HTTPException(status_code=404, detail=f"column {column} does not exist on {fqn}")


@router.put("/comment")
def comment_set(body: CommentBody, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, body.fqn, "CAN_EDIT")
    kind, parts = _depth_kind(eng, body.fqn)
    if body.column is not None:
        _check_column(eng, kind, parts, body.column, body.fqn)
    if len(body.text) > MAX_COMMENT:
        raise HTTPException(status_code=400, detail=f"comments are at most {MAX_COMMENT} characters")
    store.set_comment(body.fqn, body.column or "", body.text)
    return {"fqn": body.fqn, "column": body.column, "text": body.text.strip()}


def _need_tag(eng, p: dict, fqn: str) -> None:
    """Tags drive column masks, so Databricks asks for APPLY TAG on the object (or a container), or MANAGE or ownership, as well as usage of its catalog and schema."""
    if _decide(p, fqn, "CAN_MANAGE").allowed:
        return
    meta = _shared(eng)
    if rbac.holds_privilege(p["id"], _level_kind(fqn), fqn, "APPLY TAG", source=data_access.MetastoreSource(meta["id"], fqn) if meta else None):
        return
    kind = _level_kind(fqn)
    raise HTTPException(status_code=403, detail=f"Blocked by table access: you need APPLY TAG or MANAGE on {kind} {fqn}. Ask its owner, someone holding MANAGE on it or a container of it, "
                                                "or a workspace administrator to grant it in Catalog > Permissions.")


@router.put("/tags")
def tags_set(body: TagsBody, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need_tag(eng, p, body.fqn)
    kind, parts = _depth_kind(eng, body.fqn)
    if body.column is not None:
        _check_column(eng, kind, parts, body.column, body.fqn)
    cleaned: dict[str, str] = {}
    for t in body.tags:
        key = t.key.strip()
        if not key:
            raise HTTPException(status_code=400, detail="tag keys cannot be empty")
        if len(key) > MAX_TAG_KEY or len(t.value) > MAX_TAG_VALUE:
            raise HTTPException(status_code=400, detail=f"tag keys are at most {MAX_TAG_KEY} characters and values at most {MAX_TAG_VALUE}")
        cleaned[key] = t.value.strip()
    data_policy.check_governed_values(cleaned)
    target = f"{body.fqn}#{body.column}" if body.column is not None else body.fqn
    store.set_tags(target, [{"key": k, "value": v} for k, v in cleaned.items()])
    data_policy.forget_tags()
    audit(p, "catalog.tags.set", kind, body.fqn, body.fqn, {"column": body.column, "tags": cleaned})
    return {"fqn": body.fqn, "column": body.column, "tags": store.tags_for(target)}


def _shared(eng) -> dict[str, str] | None:
    """The shared metastore whose store holds the grants and owners of this engine's objects (Unity Catalog in an attached workspace), else None."""
    return uc_server.attached() if eng.name == "uc" else None


def _owner_of(eng, fqn: str) -> str:
    meta = _shared(eng)
    return (metastores_store.owner_of(meta["id"], fqn) if meta else store.owner_of(fqn)) or store.DEFAULT_OWNER


def _owners_of(eng, fqns: list[str]) -> dict[str, str]:
    meta = _shared(eng)
    if meta is None:
        return store.owners_of(fqns)
    found = metastores_store.owners_on(meta["id"], fqns)
    return {f: found.get(f, store.DEFAULT_OWNER) for f in fqns}


def _all_owners(eng) -> dict[str, str]:
    meta = _shared(eng)
    return metastores_store.owners(meta["id"]) if meta else store.all_owners()


def _can_manage(eng, fqn: str, p: dict) -> bool:
    return uc_access.can_manage(fqn) if _shared(eng) else _decide(p, fqn, "CAN_MANAGE").allowed


def _require_manage(eng, fqn: str, p: dict) -> None:
    """On a shared metastore only workspace admins, owners (of the object or a parent) and holders of MANAGE or ALL PRIVILEGES change permissions; otherwise
    CAN_MANAGE on the object or its containers decides."""
    if _shared(eng):
        if not _can_manage(eng, fqn, p):
            raise HTTPException(status_code=403, detail=f"Changing permissions on {fqn} needs ownership of it or of a parent, the MANAGE privilege, or workspace admin rights.")
    else:
        _need(p, fqn, "CAN_MANAGE")


def transfer_owner(p: dict, eng, fqn: str, kind: str, owner: str) -> str:
    """Change the owner of an object, for the Permissions tab and for ALTER ... OWNER TO. Returns the owner now in force."""
    owner = owner.strip()
    if not owner:
        raise HTTPException(status_code=400, detail="owner is required")
    before = _owner_of(eng, fqn)
    if owner not in {store.DEFAULT_OWNER, before} | _principal_names():
        raise HTTPException(status_code=400, detail=f"{owner} is not a user, service principal or group in this workspace")
    if kind in ("view", "function") and not rbac.has_any(p["id"], "admin.manage", "catalog.admin") and owner != p["username"] and owner not in rbac.group_names(p["id"]):
        # Databricks: only a metastore admin gives a view, function or model to anyone; an owner or a MANAGE holder keeps it or hands it to a group they belong to (no privilege escalation).
        raise HTTPException(status_code=403, detail=f"Only a workspace administrator can make someone else the owner of a {kind}. You can keep it yourself or give it to a group you belong to.")
    meta = _shared(eng)
    if meta:
        metastores_store.set_owner(meta["id"], fqn, owner)
    else:
        store.set_owner(fqn, owner)
    if before != owner:
        store.add_event(fqn, "SET OWNER", p["username"], f"{before} to {owner}")
        audit(p, "catalog.owner.set", kind, fqn, fqn, {"from": before, "to": owner})
    return owner


@router.put("/owner")
def owner_set(body: OwnerBody, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _require_manage(eng, body.fqn, p)
    kind, _ = _depth_kind(eng, body.fqn)
    return {"fqn": body.fqn, "owner": transfer_owner(p, eng, body.fqn, kind, body.owner)}


def _principal_names() -> set[str]:
    """Every active user and service principal name and every group name: who an owner may be named as. Never sent to a caller (pickers use /api/directory/principals)."""
    people = {p["username"] for kind in ("user", "service_principal") for p in settings_store.list_principals(kind) if p["active"]}
    return people | {g["name"] for g in settings_store.list_groups()}


def _holds_read_metadata(eng, p: dict, fqn: str) -> bool:
    meta = _shared(eng)
    return rbac.holds_privilege(p["id"], _level_kind(fqn), fqn, "READ METADATA", source=data_access.MetastoreSource(meta["id"], fqn) if meta else None)


def _owner_holds(p: dict, owner: str) -> bool:
    return owner.lower() == p["username"].lower() or owner.lower() in {g.lower() for g in rbac.group_names(p["id"])}


def _sees_every_grant(eng, p: dict, fqn: str) -> bool:
    """Databricks: the owner, an owner of a container, a holder of MANAGE or READ METADATA and an administrator see every grant on an object; anyone else sees only their own."""
    return _decide(p, fqn, "CAN_MANAGE").allowed or _holds_read_metadata(eng, p, fqn)


@router.get("/grants", **paged("grants"))
def grants_get(fqn: str, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, fqn, "CAN_VIEW")
    kind, parts = _depth_kind(eng, fqn)
    meta = _shared(eng)
    everyone = _sees_every_grant(eng, p, fqn)
    mine = {p["username"].lower(), data_access.ALL_USERS, *(g.lower() for g in rbac.group_names(p["id"]))}
    rows = []
    for depth in range(1, len(parts) + 1):
        obj = ".".join(parts[:depth])
        for g in (metastores_store.grants_for(meta["id"], obj) if meta else store.grants_for(obj)):
            if everyone or g["principal"].lower() in mine:
                rows.append({**g, "object": obj, "inherited": obj != fqn})
    return {"owner": _owner_of(eng, fqn), "kind": kind, "grants": rows, "own_only": not everyone, "can_manage": _can_manage(eng, fqn, p), "shared_metastore": meta["name"] if meta else None,
            "table_access_mode": "grants" if meta else data_access.mode(),
            "privileges": [{"name": p, "description": PRIVILEGE_INFO[p][0], "beta": PRIVILEGE_INFO[p][1]} for p in PRIVILEGES[kind]]}


def grant_privileges(p: dict, eng, fqn: str, kind: str, principals: list[str], privileges: list[str]) -> None:
    """GRANT, for the Permissions tab and for the SQL statement: validates the privileges and the people, then records only what is not held yet (a repeat changes nothing)."""
    principals_ = list(dict.fromkeys(x.strip() for x in principals if x.strip()))
    if not principals_ or not privileges:
        raise HTTPException(status_code=400, detail="at least one principal and one privilege are required")
    bad = [x for x in privileges if x not in PRIVILEGES[kind]]
    if bad:
        raise HTTPException(status_code=400, detail=f"{', '.join(bad)} cannot be granted on a {kind}")
    known = _principal_names() | {data_access.ALL_USERS}
    unknown = [x for x in principals_ if x not in known]
    if unknown:
        raise HTTPException(status_code=400, detail=f"{', '.join(unknown)} {'is' if len(unknown) == 1 else 'are'} not a user, service principal or group in this workspace")
    meta = _shared(eng)
    held = {(g["principal"], g["privilege"]) for g in (metastores_store.grants_for(meta["id"], fqn) if meta else store.grants_for(fqn))}
    new = [(principal, privilege) for principal in principals_ for privilege in dict.fromkeys(privileges) if (principal, privilege) not in held]
    for principal in principals_:
        granted = [privilege for who, privilege in new if who == principal]
        if granted and meta:
            metastores_store.add_grants(meta["id"], fqn, principal, granted, uc_access.identity().username)
        elif granted:
            store.add_grants(fqn, principal, granted)
    if new:  # a repeated grant changes nothing and leaves no second event
        store.add_event(fqn, "GRANT", p["username"], f"{', '.join(dict.fromkeys(privilege for _, privilege in new))} to {', '.join(dict.fromkeys(who for who, _ in new))}")
        audit(p, "permissions.update", kind, fqn, fqn, {"grant": [{"principal": who, "privilege": privilege} for who, privilege in new]})


def revoke_privileges(p: dict, eng, fqn: str, kind: str, items: list[tuple[str, str]]) -> None:
    """REVOKE, for the Permissions tab and for the SQL statement. Revoking what nobody holds is not an error (a second click, a retry): nothing changes and nothing is recorded."""
    bad = [privilege for _, privilege in items if privilege not in PRIVILEGES[kind]]
    if bad:
        raise HTTPException(status_code=400, detail=f"{', '.join(dict.fromkeys(bad))} is not a privilege of a {kind}")
    meta = _shared(eng)
    removed = [(who, privilege) for who, privilege in items
               if (metastores_store.remove_grant(meta["id"], fqn, who, privilege) if meta else store.remove_grant(fqn, who, privilege))]
    if removed:
        store.add_event(fqn, "REVOKE", p["username"], ", ".join(f"{privilege} from {who}" for who, privilege in removed))
        audit(p, "permissions.update", kind, fqn, fqn, {"revoke": [{"principal": who, "privilege": privilege} for who, privilege in removed]})


@router.post("/grants")
def grants_add(body: GrantBody, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _require_manage(eng, body.fqn, p)
    kind, _ = _depth_kind(eng, body.fqn)
    grant_privileges(p, eng, body.fqn, kind, body.principals, body.privileges)
    return grants_get(body.fqn, engine, p)


@router.post("/grants/revoke")
def grants_revoke(body: RevokeBody, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _require_manage(eng, body.fqn, p)
    kind, _ = _depth_kind(eng, body.fqn)
    revoke_privileges(p, eng, body.fqn, kind, [(g.principal, g.privilege) for g in body.grants])
    return grants_get(body.fqn, engine, p)


# ---------- AI descriptions ----------

class DescribeBody(BaseModel):
    fqn: str
    columns: bool = False


@router.post("/describe")
async def describe(body: DescribeBody, engine: str | None = None, p: dict = Depends(current_principal)):
    """Draft a description for a table or view (or short comments for its columns that have none) with the workspace's summarization model."""
    eng = _engine(engine)
    _need(p, body.fqn, "CAN_VIEW")  # the draft is written from the table's columns, so a person who cannot see the table gets no answer about it
    kind, parts = await run_in_threadpool(_depth_kind, eng, body.fqn)
    if kind not in {"table", "view"}:
        raise HTTPException(status_code=400, detail="descriptions can be drafted for tables and views")
    try:
        block = await run_in_threadpool(ai_context.table_block, eng.name, parts[1], parts[2])
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))
    saved = store.comments_for(body.fqn)
    if body.columns:
        askable, _ = datarules.schema_columns(parts[1], parts[2], _columns(eng, *parts))  # columns the AI governance policy keeps out of prompts get no draft comment
        todo = [c["name"] for c in askable if not saved.get(c["name"])]
        if not todo:
            return {"columns": {}, "model": None}
        system = ("You write data catalog column comments. Reply with only a JSON object mapping each requested column name to a comment of at most 15 words. "
                  "Describe what the column holds, never restate its name or type. No markdown.")
        user = f"{block}\n\nColumns needing a comment: {json.dumps(todo)}"
    else:
        system = ("You write data catalog descriptions. Reply with one to three plain sentences describing what this table contains and what it is useful for. "
                  "Use only the facts in the schema and sample rows. No markdown, no title.")
        user = block
    try:
        reply = await chat("summarization", [{"role": "system", "content": system}, {"role": "user", "content": user}], temperature=0.2, max_tokens=700, source="catalog.describe")
    except GatewayError as e:
        raise HTTPException(status_code=502, detail=str(e))
    text = reply["content"].strip()
    if not body.columns:
        return {"description": text, "model": reply["model"]}
    match = re.search(r"\{.*\}", text, re.S)
    try:
        parsed = json.loads(match.group(0)) if match else {}
    except ValueError:
        parsed = {}
    cols = {k: str(v).strip() for k, v in parsed.items() if k in todo and str(v).strip()}
    if not cols:
        raise HTTPException(status_code=502, detail="the model did not return column comments in the expected format; try again")
    return {"columns": cols, "model": reply["model"]}


@router.get("/kind")
def object_kind(fqn: str, engine: str | None = None, p: dict = Depends(current_principal)):
    """What a dotted name refers to: catalog, schema, table, view, volume or function."""
    eng = _engine(engine)
    _need(p, fqn, "CAN_VIEW")
    kind, _ = _depth_kind(eng, fqn)
    return {"fqn": fqn, "kind": kind}


# ---------- catalog and schema pages ----------

def _container_common(eng, fqn: str, name: str, username: str) -> dict:
    first, last = store.event_span(fqn)
    return {
        "fqn": fqn, "name": name, "engine": eng.name,
        "comment": store.comments_for(fqn).get(""), "tags": store.tags_for(fqn), "owner": _owner_of(eng, fqn),
        "favorite": store.is_favorite(fqn, username), "created": store.created_of(fqn), "modified": last or first or store.created_of(fqn),
        "id": _object_id(eng, fqn),
    }


@router.get("/catalogs/{catalog}")
def catalog_info(catalog: str, system: bool = False, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    inv = _inventory(eng, system)
    if catalog not in inv:
        raise HTTPException(status_code=404, detail=f"catalog {catalog} does not exist")
    _need(p, catalog, "CAN_VIEW")
    inv = {catalog: {s: ts for s, ts in inv[catalog].items() if _sees(p, f"{catalog}.{s}")}, **{c: v for c, v in inv.items() if c != catalog}}
    schs = [f"{catalog}.{s}" for s in inv[catalog]]
    comments = store.comments_under(schs)
    owners = _owners_of(eng, schs)
    created = store.touch_seen([catalog] + schs)
    vols, funcs = _volumes(eng, inv), _functions(eng, inv)
    return {
        **_container_common(eng, catalog, catalog, p["username"]),
        "created": created.get(catalog),
        "storage": _db_path(eng, catalog),
        "schemas": [
            {"name": s, "fqn": f"{catalog}.{s}", "tables": sum(1 for t in ts if t["type"] == "TABLE"), "views": sum(1 for t in ts if t["type"] == "VIEW"),
             "volumes": len(vols.get((catalog, s), [])), "functions": len(funcs.get((catalog, s), [])),
             "owner": owners[f"{catalog}.{s}"], "comment": comments.get(f"{catalog}.{s}"), "created": created.get(f"{catalog}.{s}")}
            for s, ts in inv[catalog].items()
        ],
    }


@router.get("/schemas/{catalog}/{schema}", **paged("tables", ident=("fqn",)))
def schema_info(catalog: str, schema: str, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    inv = _inventory(eng, True)
    if schema not in inv.get(catalog, {}):
        raise HTTPException(status_code=404, detail=f"{catalog}.{schema} does not exist")
    fqn = f"{catalog}.{schema}"
    _need(p, fqn, "CAN_VIEW")
    inv[catalog][schema] = [t for t in inv[catalog][schema] if _sees(p, f"{fqn}.{t['name']}")]
    vols = _volumes(eng, inv).get((catalog, schema), [])
    funcs = _functions(eng, inv).get((catalog, schema), [])
    fqns = [f"{fqn}.{t['name']}" for t in inv[catalog][schema]]
    vfqns = [f"{fqn}.{v}" for v in vols]
    ffqns = [f"{fqn}.{f}" for f in funcs]
    everything = fqns + vfqns + ffqns
    comments, owners, modified = store.comments_under(everything), _owners_of(eng, everything), store.last_modified(everything)
    created = store.touch_seen([fqn] + everything)
    popularity = {r["fqn"]: r["open_count"] for r in store.open_totals(10000)}
    return {
        **_container_common(eng, fqn, schema, p["username"]), "catalog": catalog, "created": created.get(fqn),
        "tables": [
            {"name": t["name"], "fqn": f, "kind": t["type"], "owner": owners[f], "comment": comments.get(f), "modified": modified.get(f), "created": created.get(f), "opens": popularity.get(f, 0)}
            for t, f in zip(inv[catalog][schema], fqns)
        ],
        "volumes": [{"name": v, "fqn": f, "owner": owners[f], "comment": comments.get(f), "created": created.get(f), "opens": popularity.get(f, 0)} for v, f in zip(vols, vfqns)],
        "functions": [{"name": n, "fqn": f, "owner": owners[f], "comment": comments.get(f), "created": created.get(f), "opens": popularity.get(f, 0)} for n, f in zip(funcs, ffqns)],
    }


# ---------- table pages ----------

def _quality_summary(g: dbtmeta.Graph | None, fqn: str, engine: str) -> dict:
    """dbt test counts plus the counts of the Great Expectations suites on the table (ge_suites, ge_passing, ge_failing)."""
    ge = quality_suites.counts_for(fqn, engine)
    uid = g.by_fqn.get(fqn) if g else None
    if not g or not uid:
        return {"available": False, "passing": 0, "failing": 0, "not_run": 0, **ge}
    results = store.test_results()
    passing = failing = not_run = 0
    for t in g.tests_for(uid):
        r = results.get(t)
        if not r:
            not_run += 1
        elif r["status"] in {"pass", "success"}:
            passing += 1
        elif r["status"] in {"fail", "error"}:
            failing += 1
        else:
            not_run += 1
    return {"available": True, "passing": passing, "failing": failing, "not_run": not_run, **ge}


@router.get("/table/{catalog}/{schema}/{table}")
def table_overview(catalog: str, schema: str, table: str, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}.{table}", "CAN_VIEW")
    kind = _require_table(eng, catalog, schema, table)
    fqn = f"{catalog}.{schema}.{table}"
    g, dbt_error = _dbt_graph()
    info = _dbt_info(g, fqn)
    saved = store.comments_for(fqn)
    col_tags = store.column_tags(fqn)
    dbt_cols = g.columns_of(info["unique_id"]) if info else {}
    cols = []
    for i, c in enumerate(_columns(eng, catalog, schema, table), 1):
        doc = (dbt_cols.get(c["name"]) or {}).get("description") or None
        cols.append({**c, "position": i, "comment": saved.get(c["name"]) or doc, "comment_saved": c["name"] in saved, "tags": col_tags.get(c["name"], [])})
    created = store.touch_seen([fqn]).get(fqn)
    _, last = store.event_span(fqn)
    downstream = 0
    if g and info:
        downstream = sum(1 for i in g.reach(info["unique_id"], False) if g.nodes[i]["type"] != "test")
    return {
        "fqn": fqn, "catalog": catalog, "schema": schema, "name": table, "kind": kind,
        "columns": cols,
        "comment": saved.get("") or (info["description"] if info and info["description"] else None),
        "owner": _owner_of(eng, fqn), "tags": store.tags_for(fqn), "favorite": store.is_favorite(fqn, p["username"]),
        "table_type": "View" if kind == "VIEW" else "External" if eng.name == "uc" else "Delta" if _is_delta(eng, catalog, schema, table) else "Managed",
        "data_source": eng.name, "delta": _is_delta(eng, catalog, schema, table),
        "dbt": info, "dbt_error": dbt_error,
        "created": created, "modified": last or created, "size_bytes": _size_bytes(eng, catalog, schema, table),
        "usage": store.usage_of(fqn), "downstream_count": downstream, "quality": _quality_summary(g, fqn, eng.name),
    }


@router.get("/table/{catalog}/{schema}/{table}/sample", **bounded("the rows are cut to `limit`, clamped to 1..1000 in the handler"))
def table_sample(catalog: str, schema: str, table: str, limit: int = 100, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}.{table}", "CAN_READ")
    _require_table(eng, catalog, schema, table)
    limit = max(1, min(limit, 1000))
    r = _run(eng, f"select * from {_q(eng, catalog, schema, table)} limit {limit}", limit)
    types = {c["name"]: c["type"] for c in _columns(eng, catalog, schema, table)}
    return {"columns": [{"name": n, "type": types.get(n, "")} for n in r.columns], "rows": [_json(row) for row in r.rows], "limit": limit}


@router.get("/table/{catalog}/{schema}/{table}/details")
def table_details(catalog: str, schema: str, table: str, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}.{table}", "CAN_VIEW")
    kind = _require_table(eng, catalog, schema, table)
    fqn = f"{catalog}.{schema}.{table}"
    can_read = _decide(p, fqn, "CAN_READ").allowed
    cols = _columns(eng, catalog, schema, table)
    ddl, ddl_source, props = None, "reconstructed", []
    if eng.name == "duckdb":
        src = "duckdb_views()" if kind == "VIEW" else "duckdb_tables()"
        ddl = _scalar(eng, f"select sql from {src} where database_name = {_lit(eng, catalog)} and schema_name = {_lit(eng, schema)} and {'view_name' if kind == 'VIEW' else 'table_name'} = {_lit(eng, table)}")
        if ddl:
            ddl_source = "engine"
        if kind == "TABLE":
            r = _run(eng, f"select has_primary_key, index_count, check_constraint_count from duckdb_tables() where database_name = {_lit(eng, catalog)} and schema_name = {_lit(eng, schema)} and table_name = {_lit(eng, table)}", 1)
            if r.rows:
                props = [{"key": "has_primary_key", "value": str(r.rows[0][0]).lower()}, {"key": "index_count", "value": str(r.rows[0][1])},
                         {"key": "check_constraints", "value": str(r.rows[0][2])}]
    if kind == "VIEW" and not (can_read or _holds_read_metadata(eng, p, fqn)):  # a view's SQL names the tables behind it and how they are filtered: it is for people who may select from it or hold READ METADATA
        ddl, ddl_source = f"-- the definition of view {fqn} is shown to people who may select from it or hold READ METADATA", "hidden"
    if not ddl:
        body = ",\n".join(f"  {_q(eng, c['name'])} {c['type']}" for c in cols)
        ddl = f"CREATE {kind} {_q(eng, catalog, schema, table)} (\n{body}\n);" if kind == "TABLE" else f"-- the engine did not return a definition for view {fqn}"
    g, dbt_error = _dbt_graph()
    info = _dbt_info(g, fqn)
    if info:
        props += [{"key": "dbt.resource_type", "value": info["resource_type"]}, {"key": "dbt.path", "value": info["path"] or ""}]
        if info["materialized"]:
            props.append({"key": "dbt.materialized", "value": info["materialized"]})
    created = store.touch_seen([fqn]).get(fqn)
    first, last = store.event_span(fqn)
    return {
        "id": _object_id(eng, fqn),
        "row_count": _scalar(eng, f"select count(*) from {_q(eng, catalog, schema, table)}") if can_read else None,  # a count is data: browsing the table does not give it
        "column_count": len(cols), "size_bytes": _size_bytes(eng, catalog, schema, table), "created": store.created_of(fqn) or created, "modified": last or created,
        "table_type": "VIEW" if kind == "VIEW" else "EXTERNAL" if eng.name == "uc" else "DELTA" if _is_delta(eng, catalog, schema, table) else "MANAGED",
        "data_source": eng.name, "owner": _owner_of(eng, fqn),
        "storage": (_call(eng.table_location, catalog, schema, table) if hasattr(eng, "table_location") else lake_delta.location(catalog, schema, table) if eng.name == "duckdb" else None) or _db_path(eng, catalog),
        "ddl": ddl, "ddl_source": ddl_source, "properties": props,
    }


@router.get("/table/{catalog}/{schema}/{table}/history", **paged(None, mode="native", default=1000, maximum=1000))
def table_history(catalog: str, schema: str, table: str, request: Request, engine: str | None = None, limit: int = Query(1000, ge=1, le=10000),
                  p: dict = Depends(current_principal)):
    _need(p, f"{catalog}.{schema}.{table}", "CAN_VIEW")
    _require_table(_engine(engine), catalog, schema, table)
    _dbt_graph()
    fqn = f"{catalog}.{schema}.{table}"
    pager = pg.from_request(request, default=1000, maximum=1000)
    if not pager.active:
        return store.events_for(fqn, limit)
    rows = store.events_page(fqn, pager.size + 1, pg.sql_after(["ts", "id"], pager))  # newest first by (ts, id): events recorded while someone pages never shift a page
    page, token = pg.keyset_finish(pager, rows, lambda r: [r["ts"], r["id"]])
    return JSONResponse([{k: v for k, v in r.items() if k != "id"} for r in page], headers={pg.NEXT_HEADER: token} if token else None)


@router.get("/table/{catalog}/{schema}/{table}/quality")
def table_quality(catalog: str, schema: str, table: str, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}.{table}", "CAN_VIEW")
    _require_table(eng, catalog, schema, table)
    fqn = f"{catalog}.{schema}.{table}"
    ge = quality_suites.table_view(fqn, eng.name, governance_context.current_principal())
    extra = {"expectations": ge["expectations"], "suites": ge["suites"], "restricted": ge["restricted"]}
    g, error = _dbt_graph()
    if not g:
        return {"available": False, "reason": error, "tests": [], "summary": {}, **extra}
    uid = g.by_fqn.get(fqn)
    if not uid:
        return {"available": False, "reason": "This table is not part of the dbt project, so no dbt tests apply to it.", "tests": [], "summary": {}, **extra}
    results = store.test_results()
    tests = []
    for t in g.tests_for(uid):
        n, r = g.nodes[t], results.get(t)
        tests.append({
            "id": t, "name": n["name"], "test": n["test_name"], "column": n["column"], "severity": n["severity"], "source": "dbt",
            "status": r["status"] if r else "not run", "failures": r["failures"] if r else None, "message": r["message"] if r else None,
            "execution_time": r["execution_time"] if r else None, "executed_at": r["executed_at"] if r else None,
        })
    summary: dict[str, int] = {}
    for t in tests:
        summary[t["status"]] = summary.get(t["status"], 0) + 1
    return {"available": True, "tests": tests, "summary": summary, **extra}


INSIGHTS_EXACT_ROWS = 2_000_000  # up to this many rows the distinct counts are exact; above it they are approximate (count(distinct) keeps every value of every column in memory at once: 50M rows x 14 columns took 5.9 GB)
INSIGHTS_TTL_SECONDS = 300  # a profile of a Delta table is reused until the table has a new version or this long has passed; another kind of table, 60 seconds
INSIGHTS_CACHE_SIZE = 256
_insights_cache: dict[tuple[str, str, str | None], tuple[float, str | None, dict]] = {}
_insights_lock = threading.Lock()


def _delta_version(eng, catalog: str, schema: str, table: str) -> str | None:
    """The version of a local Delta table as text, or None when the table is not one (or its log cannot be read)."""
    if not _is_delta(eng, catalog, schema, table):
        return None
    try:
        with lake_delta.using(eng.name):
            return str(lake_delta.open_table(catalog, schema, table, "none").version())
    except (EngineError, LookupError):
        return None


def _insights_lookup(key: tuple[str, str, str | None], version: str | None) -> dict | None:
    with _insights_lock:
        hit = _insights_cache.get(key)
    if hit is None:
        return None
    stamp, cached_version, payload = hit
    return payload if cached_version == version and monotonic() - stamp < (INSIGHTS_TTL_SECONDS if version is not None else 60) else None


def _insights_store(key: tuple[str, str, str | None], version: str | None, payload: dict) -> None:
    with _insights_lock:
        if len(_insights_cache) >= INSIGHTS_CACHE_SIZE:
            _insights_cache.pop(next(iter(_insights_cache)))  # the oldest entry
        _insights_cache[key] = (monotonic(), version, payload)


@router.get("/table/{catalog}/{schema}/{table}/insights")
def table_insights(catalog: str, schema: str, table: str, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}.{table}", "CAN_READ")
    _require_table(eng, catalog, schema, table)
    fqn = f"{catalog}.{schema}.{table}"
    version = _delta_version(eng, catalog, schema, table)
    shared, own = (eng.name, fqn, None), (eng.name, fqn, p["id"])  # a profile no data policy shaped is the same for everyone; a shaped one is kept per person
    cached = _insights_lookup(shared, version) or _insights_lookup(own, version)
    if cached is None:
        cols = _columns(eng, catalog, schema, table)
        rel = _q(eng, catalog, schema, table)
        row_count = _scalar(eng, f"select count(*) from {rel}")
        profile, level, governed = [], "full", False
        approximate = eng.name == "duckdb" and (row_count or 0) > INSIGHTS_EXACT_ROWS
        distinct = (lambda c: f"approx_count_distinct({_q(eng, c)})") if approximate else (lambda c: f"count(distinct {_q(eng, c)})")
        # Try min/max, then counts only. Some column types do not support ordering.
        for level, expr in (
            ("full", lambda c: f"count(*) - count({_q(eng, c)}), {distinct(c)}, cast(min({_q(eng, c)}) as varchar), cast(max({_q(eng, c)}) as varchar)"),
            ("counts", lambda c: f"count(*) - count({_q(eng, c)}), {distinct(c)}, null, null"),
        ):
            if not cols:
                break
            try:
                r = eng.execute(f"select {', '.join(expr(c['name']) for c in cols)} from {rel}", 1)
            except EngineError:
                continue
            row, governed = r.rows[0], r.governed
            profile = [{"column": c["name"], "type": c["type"], "nulls": row[i * 4], "distinct": row[i * 4 + 1],
                        "min": _json(row[i * 4 + 2]), "max": _json(row[i * 4 + 3])} for i, c in enumerate(cols)]
            break
        cached = {"row_count": row_count, "profile": profile, "profile_level": level, "distinct_approximate": approximate}
        _insights_store(own if governed else shared, version, cached)
    g, _ = _dbt_graph()
    info = _dbt_info(g, fqn)
    downstream = upstream = 0
    if g and info:
        downstream = sum(1 for i in g.reach(info["unique_id"], False) if g.nodes[i]["type"] != "test")
        upstream = sum(1 for i in g.reach(info["unique_id"], True) if g.nodes[i]["type"] != "test")
    return {"usage": store.usage_of(fqn), **cached, "downstream_count": downstream, "upstream_count": upstream}


# ---------- volumes ----------

class NewVolume(BaseModel):
    catalog: str
    schema_name: str
    name: str


class PathBody(BaseModel):
    path: str


def _in_volume(root: Path, rel: str) -> Path:
    """Resolve a volume-relative path, refusing anything that escapes the volume directory: `..`, a link that leads out of it, a NUL byte. An absolute path is read as relative to the volume."""
    if "\x00" in rel:
        raise HTTPException(status_code=400, detail="path is not valid")
    base = root.resolve()
    try:
        target = (base / rel.strip("/")).resolve()
    except (OSError, RuntimeError, ValueError):  # a link loop, or a name the file system refuses
        raise HTTPException(status_code=400, detail="path is not valid")
    if target != base and base not in target.parents:
        raise HTTPException(status_code=400, detail="path is outside the volume")
    return target


def _file_name(name: str) -> str:
    name = os.path.basename(name.replace("\\", "/")).strip()
    if not name or name in {".", ".."} or any(ord(ch) < 32 or ord(ch) == 127 for ch in name) or len(name.encode()) > 255:
        raise HTTPException(status_code=400, detail="file names are required, at most 255 bytes, and cannot contain control characters")
    return name


def _stage_uploads(folder: Path, files: list[UploadFile]) -> list[Path]:
    """Stream the uploads to hidden files in `folder` (at most MAX_UPLOAD_BYTES in all), in the order given. Whatever goes wrong removes what was made, folders
    included, so a refused upload leaves nothing behind and an overwrite never truncates the file it replaces."""
    made: list[Path] = []
    d = folder
    while not d.exists():
        made.append(d)
        d = d.parent
    staged: list[Path] = []
    total = 0
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for f in files:
            tmp = folder / f".upload-{uuid.uuid4().hex}"
            staged.append(tmp)
            with open(tmp, "wb") as out:
                while chunk := f.file.read(1024 * 1024):
                    total += len(chunk)
                    if total > MAX_UPLOAD_BYTES:
                        raise HTTPException(status_code=413, detail=f"upload at most {MAX_UPLOAD_BYTES // 1024**3} GB in one request")
                    out.write(chunk)
    except BaseException as e:
        for tmp in staged:
            tmp.unlink(missing_ok=True)
        for d in made:
            try:
                d.rmdir()
            except OSError:
                pass
        if isinstance(e, OSError):
            raise HTTPException(status_code=507, detail=f"the upload could not be stored: {e.strerror or e}") from e
        raise
    return staged


def _volume_totals(root: Path) -> tuple[int, int]:
    files = size = 0
    for dirpath, _, names in os.walk(root):
        for n in names:
            files += 1
            size += (Path(dirpath) / n).stat().st_size
    return files, size


@router.post("/volumes")
def volume_create(body: NewVolume, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{body.catalog}.{body.schema_name}", "CAN_EDIT", "CREATE VOLUME")
    name = _valid_name(body.name, "volume")
    if any(part in {".", ".."} or any(ch in "/\\\x00" for ch in part) for part in (body.catalog, body.schema_name)):
        raise HTTPException(status_code=400, detail="a volume cannot be created in a catalog or schema whose name is not a valid directory name")
    _require_schema(eng, body.catalog, body.schema_name)
    fqn = f"{body.catalog}.{body.schema_name}.{name}"
    if _volume_exists(eng, body.catalog, body.schema_name, name):
        raise HTTPException(status_code=409, detail=f"volume {fqn} already exists")
    if any(t["name"] == name for t in _inventory(eng, True)[body.catalog][body.schema_name]):
        raise HTTPException(status_code=409, detail=f"{fqn} is already a table or view")
    if _remote_volumes(eng):
        _call(eng.create_volume, body.catalog, body.schema_name, name)
    else:
        store.volume_dir(eng.name, body.catalog, body.schema_name, name).mkdir(parents=True, exist_ok=True)
        store.add_volume(eng.name, body.catalog, body.schema_name, name)
    store.set_owner_if_new(fqn, p["username"])
    store.add_event(fqn, "CREATE VOLUME", p["username"])
    audit(p, "volume.create", "volume", fqn, name)
    return {"fqn": fqn}


@router.delete("/volumes/{catalog}/{schema}/{volume}")
def volume_drop(catalog: str, schema: str, volume: str, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}.{volume}", "CAN_MANAGE")
    root = _require_volume(eng, catalog, schema, volume)
    if _remote_volumes(eng):
        _call(eng.drop_volume, catalog, schema, volume)
    else:
        store.remove_volume(eng.name, catalog, schema, volume)
    shutil.rmtree(root, ignore_errors=True)
    drop_cleanup.cleanup(f"{catalog}.{schema}.{volume}", "volume", p["username"], p.get("id"))
    audit(p, "volume.drop", "volume", f"{catalog}.{schema}.{volume}", volume)
    return {"fqn": f"{catalog}.{schema}.{volume}"}


@router.get("/volumes/{catalog}/{schema}/{volume}")
def volume_info(catalog: str, schema: str, volume: str, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}.{volume}", "CAN_VIEW", "READ VOLUME", "volume")
    root = _require_volume(eng, catalog, schema, volume)
    fqn = f"{catalog}.{schema}.{volume}"
    files, size = _volume_totals(root)
    first, last = store.event_span(fqn)
    created = store.created_of(fqn)
    return {
        "fqn": fqn, "catalog": catalog, "schema": schema, "name": volume, "id": _object_id(eng, fqn),
        "comment": store.comments_for(fqn).get(""), "tags": store.tags_for(fqn), "owner": _owner_of(eng, fqn), "favorite": store.is_favorite(fqn, p["username"]),
        "created": created, "modified": max([t for t in (last, _mtime_iso(root)) if t], default=created), "volume_type": "MANAGED",
        "storage": str(root.resolve()), "file_count": files, "size_bytes": size,
    }


def _mtime_iso(p: Path) -> str | None:
    newest = 0.0
    for dirpath, dirs, names in os.walk(p):
        for n in dirs + names:
            newest = max(newest, (Path(dirpath) / n).stat().st_mtime)
    return datetime.fromtimestamp(newest).astimezone().isoformat(timespec="seconds") if newest else None


@router.get("/volumes/{catalog}/{schema}/{volume}/files", **paged("entries", ident=("name",)))
def volume_files(catalog: str, schema: str, volume: str, path: str = "", engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}.{volume}", "CAN_READ", "READ VOLUME", "volume")  # file names are the volume's contents; SELECT is not READ VOLUME
    root = _require_volume(eng, catalog, schema, volume)
    target = _in_volume(root, path)
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"{path or '/'} does not exist in this volume")
    if not target.is_dir():
        raise HTTPException(status_code=400, detail=f"{path} is a file, not a directory")
    entries = []
    for entry in sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower(), x.name)):
        st = entry.stat()
        entries.append({"name": entry.name, "is_dir": entry.is_dir(), "size": None if entry.is_dir() else st.st_size,
                        "modified": datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds")})
    return {"path": "" if target == root.resolve() else target.relative_to(root.resolve()).as_posix(), "entries": entries}


@router.post("/volumes/{catalog}/{schema}/{volume}/files")
def volume_upload(catalog: str, schema: str, volume: str, path: str = "", overwrite: bool = False, files: list[UploadFile] = File(...), engine: str | None = None,
                  p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}.{volume}", "CAN_EDIT", "WRITE VOLUME", "volume")  # decided before a byte of the body is read
    if len(files) > MAX_UPLOAD_FILES:
        raise HTTPException(status_code=400, detail=f"upload up to {MAX_UPLOAD_FILES} files at a time")
    declared = sum(f.size or 0 for f in files)
    if declared > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=f"upload at most {MAX_UPLOAD_BYTES // 1024**3} GB in one request")
    quotas.check_storage(declared)
    root = _require_volume(eng, catalog, schema, volume)
    folder = _in_volume(root, path)
    if folder.exists() and not folder.is_dir():
        raise HTTPException(status_code=400, detail=f"{path} is a file, not a directory")
    names = [_file_name(f.filename or "") for f in files]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise HTTPException(status_code=400, detail=f"{', '.join(twice)} is in this upload more than once")
    dirs = [n for n in names if (folder / n).is_dir()]
    if dirs:
        raise HTTPException(status_code=409, detail=f"{', '.join(dirs)} is a directory in this folder; choose another file name")
    links = [n for n in names if (folder / n).is_symlink()]
    if links:
        raise HTTPException(status_code=400, detail=f"{', '.join(links)} is a link in this folder; a link is never written through")
    clashes = [n for n in names if (folder / n).exists() and not overwrite]
    if clashes:
        raise HTTPException(status_code=409, detail=f"{', '.join(clashes)} already exist{'s' if len(clashes) == 1 else ''} in this folder; turn on overwrite to replace {'it' if len(clashes) == 1 else 'them'}")
    for staged, n in zip(_stage_uploads(folder, files), names):
        os.replace(staged, folder / n)
    store.add_event(f"{catalog}.{schema}.{volume}", "UPLOAD FILE", p["username"], ", ".join(f"{path.strip('/')}/{n}".lstrip("/") for n in names))
    return {"uploaded": names}


@router.post("/volumes/{catalog}/{schema}/{volume}/directories")
def volume_mkdir(catalog: str, schema: str, volume: str, body: PathBody, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}.{volume}", "CAN_EDIT", "WRITE VOLUME", "volume")
    root = _require_volume(eng, catalog, schema, volume)
    rel = body.path.strip("/")
    if not rel:
        raise HTTPException(status_code=400, detail="directory name is required")
    for part in rel.split("/"):
        if part in {"", ".", ".."}:
            raise HTTPException(status_code=400, detail="directory names cannot be empty, '.' or '..'")
    target = _in_volume(root, rel)
    if target.exists():
        raise HTTPException(status_code=409, detail=f"{rel} already exists")
    try:
        target.mkdir(parents=True)
    except (FileExistsError, NotADirectoryError):  # a file is in the way of the path
        raise HTTPException(status_code=409, detail=f"{rel} cannot be created: a file is in the way")
    return {"path": rel}


@router.get("/volumes/{catalog}/{schema}/{volume}/download")
def volume_download(catalog: str, schema: str, volume: str, path: str, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}.{volume}", "CAN_READ", "READ VOLUME", "volume")
    root = _require_volume(eng, catalog, schema, volume)
    target = _in_volume(root, path)
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"{path} is not a file in this volume")
    return FileResponse(target, filename=target.name)


@router.delete("/volumes/{catalog}/{schema}/{volume}/files")
def volume_delete(catalog: str, schema: str, volume: str, path: str, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}.{volume}", "CAN_EDIT", "WRITE VOLUME", "volume")
    root = _require_volume(eng, catalog, schema, volume)
    if not path.strip("/"):
        raise HTTPException(status_code=400, detail="choose a file or directory to delete")
    target = _in_volume(root, path)
    if target == root.resolve():
        raise HTTPException(status_code=400, detail="the volume itself is dropped with DROP VOLUME, not deleted as a path")
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"{path} does not exist in this volume")
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    store.add_event(f"{catalog}.{schema}.{volume}", "DELETE FILE", p["username"], path.strip("/"))
    return {"deleted": path}


# ---------- functions ----------

@router.get("/functions/{catalog}/{schema}/{function}")
def function_info(catalog: str, schema: str, function: str, engine: str | None = None, p: dict = Depends(current_principal)):
    eng = _engine(engine)
    _need(p, f"{catalog}.{schema}", "CAN_VIEW")  # functions follow their schema, as in the explorer tree
    rows = [f for f in _function_rows(eng) if (f["catalog"], f["schema"], f["name"]) == (catalog, schema, function)]
    if not rows:
        raise HTTPException(status_code=404, detail=f"function {catalog}.{schema}.{function} does not exist")
    fqn = f"{catalog}.{schema}.{function}"
    created = store.touch_seen([fqn]).get(fqn)
    owned = _owner_holds(p, _owner_of(eng, fqn))
    see_body = owned or _sees_every_grant(eng, p, f"{catalog}.{schema}")  # as information_schema.routines: the owner, MANAGE, READ METADATA and admins
    return {
        "fqn": fqn, "catalog": catalog, "schema": schema, "name": function, "id": _object_id(eng, fqn), "engine": eng.name,
        "comment": store.comments_for(fqn).get("") or next((r["description"] for r in rows if r["description"]), None),
        "tags": store.tags_for(fqn), "owner": _owner_of(eng, fqn), "favorite": store.is_favorite(fqn, p["username"]),
        "created": created, "modified": store.event_span(fqn)[1] or created, "type": rows[0]["type"],
        "signatures": [{"parameters": r["parameters"], "return_type": r["return_type"], "definition": r["definition"] if see_body else None} for r in rows],
    }
