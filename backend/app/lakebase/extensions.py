# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL extensions of a managed PostgreSQL instance: the catalogue, install, update, drop, the libraries the server preloads and pg_stat_statements.

What the server offers comes from `pg_available_extensions`; what a database has comes from `pg_extension`. `CATALOGUE` adds the plain description, the risk and the
OS packages for the extensions people usually want; every other extension the server offers is listed as it is, without curation. Only names the server itself
lists can be installed, names are validated before they reach SQL, and every identifier goes through `psycopg.sql`.

Server settings that need a restart (`shared_preload_libraries`, `cron.database_name`) live in the `extensions` block of `lakebase.conf` (see `confd.py`). The block
always holds the libraries of the main `postgresql.conf` plus the ones this application added, so nothing configured elsewhere is lost, and removing the last
library removes the block. A restart that fails with new settings puts the previous ones back.
"""
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg import errors as pgerr
from psycopg import sql

from app.engines import EngineError, pg_schemas
from app.lakebase import confd, instances
from app.lakebase import sql as lbsql
from app.lakebase.errors import Conflict, LakebaseError, NotFound, Unavailable

EXT_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,62}$")
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,62}$")
INSTALL_TIMEOUT_MS = 120_000
SECTION = "extensions"
PRELOAD_KEY = "shared_preload_libraries"
PROTECTED = {"plpgsql"}
BREW_MAJORS = (17, 18)  # the PostgreSQL versions Homebrew builds pgvector, PostGIS and pg_cron for
LIST_LIMIT_DEFAULT = 200
LIST_LIMIT_MAX = 500
DEPENDENT_LIMIT = 100
DEPENDENT_LOCK_TIMEOUT_MS = 2000
STATEMENT_TEXT_LIMIT = 2000
STATEMENTS_LIMIT_DEFAULT = 25
STATEMENTS_LIMIT_MAX = 100
STATEMENTS_MIN_VERSION = 130000  # pg_stat_statements has total_exec_time from PostgreSQL 13
STATEMENT_ORDERS = {"total_time": "total_exec_time", "mean_time": "mean_exec_time", "calls": "calls", "rows": "rows"}
LIBRARY_SUFFIXES = (".so", ".dylib")
OTHER = "Other"


@dataclass(frozen=True)
class Curated:
    name: str
    label: str
    category: str
    description: str
    risk: str
    brew: str | None = None  # Homebrew formula; None when the extension ships with the PostgreSQL package itself
    apt: str | None = None  # Ubuntu package, `{major}` is the server's major version; None when it ships with postgresql-contrib
    preload: str | None = None  # library that must be in shared_preload_libraries before the extension works
    database_setting: str | None = None  # setting that names the one database the library works in


CATALOGUE: tuple[Curated, ...] = (
    Curated("vector", "pgvector", "AI and search", "Stores embeddings in a column and finds the nearest ones by distance. Adds the vector, halfvec and sparsevec types and the HNSW and IVFFlat indexes.",
            "Indexes are approximate, so results can differ slightly from an exact scan. Building one on a large table takes a lot of memory and time.", "pgvector", "postgresql-{major}-pgvector"),
    Curated("postgis", "PostGIS", "Geospatial", "Maps and spatial data: points, lines and areas, distance and containment queries, and spatial indexes.",
            "Large. It adds hundreds of functions and tables to the database, and upgrading it between versions needs care.", "postgis", "postgresql-{major}-postgis-3"),
    Curated("postgis_topology", "PostGIS topology", "Geospatial", "Topology on top of PostGIS: shared edges and faces, so neighbouring areas never overlap or leave gaps.",
            "Installs the topology schema. Needs PostGIS and is installed after it.", "postgis", "postgresql-{major}-postgis-3"),
    Curated("postgis_raster", "PostGIS raster", "Geospatial", "Raster images (elevation, satellite tiles) stored and queried next to vector data.",
            "Needs PostGIS. Raster tables can get very large.", "postgis", "postgresql-{major}-postgis-3"),
    Curated("pg_trgm", "Trigram search", "Text and search", "Fuzzy text matching: similar spellings and fast LIKE and ILIKE searches through trigram indexes.",
            "Trigram indexes are large on long text columns."),
    Curated("btree_gin", "B-tree operators for GIN", "Indexing", "Lets a GIN index cover ordinary types such as numbers and text, so one index serves array or full-text search plus a plain filter.",
            "None beyond the size of the indexes you build with it."),
    Curated("btree_gist", "B-tree operators for GiST", "Indexing", "Lets a GiST index cover ordinary types, and enables exclusion constraints such as no overlapping bookings for one room.",
            "None beyond the size of the indexes you build with it."),
    Curated("hstore", "hstore", "Data types", "A column type for a set of text keys and values, with operators to look inside it.",
            "For new designs, jsonb is usually the better choice."),
    Curated("citext", "Case-insensitive text", "Data types", "A text type that compares without regard to case, handy for email addresses and user names.",
            "Comparisons are a little slower than plain text, and it follows the database's language rules."),
    Curated("uuid-ossp", "UUID generators", "Identifiers and security", "Functions that generate UUIDs of several kinds.",
            "PostgreSQL 13 and later already has gen_random_uuid() built in, which is enough for most uses."),
    Curated("pgcrypto", "Cryptography functions", "Identifiers and security", "Hashing, random bytes and symmetric or public-key encryption inside SQL.",
            "Keys passed to these functions can end up in query logs and statistics. Prefer encrypting in the application."),
    Curated("pg_stat_statements", "Query statistics", "Monitoring and scheduling", "Counts calls, time and rows for every kind of statement the server runs, so slow queries are easy to find.",
            "Needs a server restart the first time (it is preloaded). Adds a small cost to every query.", preload="pg_stat_statements"),
    Curated("pg_cron", "Scheduled jobs", "Monitoring and scheduling", "Runs SQL on a schedule from inside the database, using cron syntax.",
            "Needs a server restart the first time (it is preloaded) and works in one database only. Jobs run with the rights of the person who scheduled them.",
            "pg_cron", "postgresql-{major}-cron", preload="pg_cron", database_setting="cron.database_name"),
)
BY_NAME = {c.name: c for c in CATALOGUE}
CATEGORIES = tuple(dict.fromkeys([c.category for c in CATALOGUE] + [OTHER]))


class HasDependents(Conflict):
    """Dropping an extension was refused because objects use it; `dependents` lists them."""

    def __init__(self, name: str, dependents: list[dict[str, str]]):
        shown = "; ".join(d["description"] for d in dependents[:5])
        more = f" and {len(dependents) - 5} more" if len(dependents) > 5 else ""
        super().__init__(f"{name} cannot be dropped because other things use it: {shown}{more}. Drop or change those first.", code="has_dependents")
        self.dependents = dependents


# ---------------------------------------------------------------------------------------------------------------- inputs

def ext_name(value: str) -> str:
    if not EXT_NAME.match(value):
        raise LakebaseError("An extension name uses letters, digits, underscores and dashes only (63 characters at most).", code="invalid_name")
    return value


def ident(value: str, what: str) -> str:
    if not IDENT.match(value):
        raise LakebaseError(f"{what} uses letters, digits and underscores only, and does not start with a digit (63 characters at most).", code="invalid_name")
    return value


def database_name(inst: instances.Instance, database: str | None) -> str:
    """The database a request works in: the instance's own by default, otherwise one that exists and accepts connections."""
    default = lbsql.admin_config(inst)["database"]
    if not database or database == default:
        return default
    lbsql.existing_name(database, "A database name")
    rows = lbsql.query(inst, "select 1 from pg_database where datname = %s and not datistemplate and datallowconn", (database,))
    if not rows:
        raise NotFound(f"There is no database named {database} on this instance.", code="database_not_found")
    return database


def install_hint(c: Curated, major: int) -> dict[str, str]:
    """The exact OS package that provides `c` for a server of `major`."""
    if c.brew:
        note = "" if major in BREW_MAJORS else f"Homebrew builds {c.brew} for PostgreSQL {' and '.join(map(str, BREW_MAJORS))} only, and this server is version {major}."
        macos = f"brew install {c.brew}"
    else:
        note, macos = "It ships with the PostgreSQL server packages, so this server was installed without it.", f"brew install postgresql@{major}"
    ubuntu = f"sudo apt install {c.apt.format(major=major)}" if c.apt else "sudo apt install postgresql-contrib"
    return {"macos": macos, "ubuntu": ubuntu, "note": note}


def _libs(value: str | None) -> list[str]:
    return [p.strip().strip('"') for p in (value or "").split(",") if p.strip()]


def _server(conn: psycopg.Connection) -> dict[str, Any]:
    row = conn.execute("select current_setting('server_version_num')::int as num, current_setting('server_version') as version, "
                       "current_setting('shared_preload_libraries') as libraries").fetchone()
    assert row is not None
    return {"major": row["num"] // 10000, "version": row["version"], "version_num": row["num"], "libraries": _libs(row["libraries"])}


# ---------------------------------------------------------------------------------------------------------------- catalogue

_LISTING = """
select a.name, a.default_version, a.installed_version, a.comment, coalesce(v.requires::text[], '{}') as requires,
       e.extnamespace::regnamespace::text as schema,
       coalesce((select array_agg(e2.extname order by e2.extname) from pg_depend d join pg_extension e2 on e2.oid = d.objid
                 where d.classid = 'pg_extension'::regclass and d.refclassid = 'pg_extension'::regclass and d.refobjid = e.oid and d.deptype = 'n'), '{}') as required_by
from pg_available_extensions a
left join pg_available_extension_versions v on v.name = a.name and v.version = a.default_version
left join pg_extension e on e.extname = a.name
order by a.name
"""


def _item(row: dict[str, Any] | None, cur: Curated | None, server: dict[str, Any]) -> dict[str, Any]:
    """One catalogue row. `row` is None for a curated extension the server does not offer."""
    libs = server["libraries"]
    name = cur.name if cur else row["name"]  # type: ignore[index]
    base = {"name": name, "label": cur.label if cur else name, "category": cur.category if cur else OTHER, "curated": cur is not None,
            "description": cur.description if cur else (row or {}).get("comment") or "", "risk": cur.risk if cur else None,
            "preload": {"library": cur.preload, "loaded": cur.preload in libs} if cur and cur.preload else None}
    if row is None:
        assert cur is not None
        return {**base, "state": "not_installed_on_server", "installed_version": None, "default_version": None, "update_available": False, "schema": None,
                "requires": [], "required_by": [], "install_hint": install_hint(cur, server["major"])}
    if row["installed_version"]:
        state = "installed"
    elif base["preload"] and not base["preload"]["loaded"]:
        state = "needs_preload"
    else:
        state = "available"
    return {**base, "state": state, "installed_version": row["installed_version"], "default_version": row["default_version"],
            "update_available": bool(row["installed_version"] and row["installed_version"] != row["default_version"]), "schema": row["schema"],
            "requires": row["requires"], "required_by": row["required_by"], "install_hint": None}


def catalogue(inst: instances.Instance, database: str | None, q: str = "", category: str = "", state: str = "", limit: int = LIST_LIMIT_DEFAULT, offset: int = 0) -> dict[str, Any]:
    """Every extension the server offers plus the curated ones it lacks, for one database. Curated first (catalogue order), then the rest by name."""
    db = database_name(inst, database)
    with lbsql.connect(inst, db) as conn:
        server = _server(conn)
        rows = {r["name"]: r for r in conn.execute(_LISTING).fetchall()}
    items = [_item(rows.get(c.name), c, server) for c in CATALOGUE] + [_item(r, None, server) for n, r in rows.items() if n not in BY_NAME]
    needle = q.strip().lower()
    items = [i for i in items if (not needle or needle in f"{i['name']} {i['label']} {i['description']}".lower()) and (not category or i["category"] == category)
             and (not state or i["state"] == state)]
    return {"database": db, "server": {"major": server["major"], "version": server["version"]}, "total": len(items), "categories": list(CATEGORIES),
            "items": items[offset:offset + limit]}


def _installed_names(conn: psycopg.Connection) -> set[str]:
    return {r["extname"] for r in conn.execute("select extname from pg_extension").fetchall()}


def _resolve(conn: psycopg.Connection, name: str, server: dict[str, Any]) -> list[str]:
    """The extensions to create for `name`, required ones first. Raises for a name the server does not offer."""
    offered = {r["name"]: r["requires"] for r in conn.execute(
        "select a.name, coalesce(v.requires::text[], '{}') as requires from pg_available_extensions a "
        "left join pg_available_extension_versions v on v.name = a.name and v.version = a.default_version").fetchall()}
    order: list[str] = []

    def visit(n: str, trail: tuple[str, ...]) -> None:
        if n in order:
            return
        if n not in offered:
            cur = BY_NAME.get(n)
            hint = f" Install it with: {install_hint(cur, server['major'])['ubuntu']} (Ubuntu) or {install_hint(cur, server['major'])['macos']} (macOS)." if cur else ""
            if n == name:
                raise NotFound(f"The server does not offer an extension named {n}.{hint}", code="not_installed_on_server" if cur else "unknown_extension")
            raise Unavailable(f"{name} needs {n}, which the server does not offer.{hint}", code="not_installed_on_server")
        if n in trail:
            raise LakebaseError(f"The extensions {', '.join(trail)} require each other in a loop.", code="dependency_loop")
        for r in offered[n]:
            visit(r, (*trail, n))
        order.append(n)

    visit(name, ())
    return order


def _preload_missing(order: list[str], installed: set[str], server: dict[str, Any]) -> None:
    for n in order:
        cur = BY_NAME.get(n)
        if n not in installed and cur and cur.preload and cur.preload not in server["libraries"]:
            raise Conflict(f"{n} needs the {cur.preload} library loaded when the server starts. Turn on preloading in the Server libraries panel and restart the server, then install it.",
                           code="preload_required")


def detail(inst: instances.Instance, database: str | None, name: str) -> dict[str, Any]:
    """One extension in one database: its row, all versions, the install plan (when it is not installed) and the things that use it (when it is)."""
    name = ext_name(name)
    db = database_name(inst, database)
    with lbsql.connect(inst, db) as conn:
        server = _server(conn)
        row = next((r for r in conn.execute(_LISTING).fetchall() if r["name"] == name), None)
        cur = BY_NAME.get(name)
        if row is None and cur is None:
            raise NotFound(f"The server does not offer an extension named {name}.", code="unknown_extension")
        item = _item(row, cur, server)
        versions = [{"version": r["version"], "installed": r["installed"], "requires": r["requires"]} for r in conn.execute(
            "select version, installed, coalesce(requires::text[], '{}') as requires from pg_available_extension_versions where name = %s order by version desc", (name,)).fetchall()]
        installed = _installed_names(conn)
        plan = None
        if row is not None and not item["installed_version"]:
            plan = [{"name": n, "action": "already_installed" if n in installed else "install", "preload_missing": bool(
                BY_NAME.get(n) and BY_NAME[n].preload and BY_NAME[n].preload not in server["libraries"] and n not in installed)} for n in _resolve(conn, name, server)]
        deps_ = dependents(conn, name) if item["installed_version"] else []
    return {**item, "database": db, "versions": versions, "plan": plan, "dependents": deps_}


def dependents_from(e: pgerr.DependentObjectsStillExist) -> list[dict[str, str]]:
    """PostgreSQL's own list of what blocks a RESTRICT drop (its DETAIL lines read "<object> depends on <object of the extension>")."""
    seen: dict[str, dict[str, str]] = {}
    for line in (e.diag.message_detail or "").splitlines():
        text = line.strip()
        if not text:
            continue
        what = text.split(" (see")[0] if text.startswith("and ") else text.split(" depends on ")[0]
        seen.setdefault(what, {"kind": "extension" if what.startswith("extension ") else "object", "description": what})
    return list(seen.values())[:DEPENDENT_LIMIT]


def dependents(conn: psycopg.Connection, name: str) -> list[dict[str, str]]:
    """What uses this extension: columns, indexes, views, functions and other extensions. Found by trying the RESTRICT drop inside a transaction that is always
    rolled back, so the answer is exactly the one the real drop would give."""
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(f"set local lock_timeout = '{DEPENDENT_LOCK_TIMEOUT_MS}ms'")
            conn.execute(sql.SQL("drop extension {} restrict").format(sql.Identifier(name)))
    except pgerr.DependentObjectsStillExist as e:
        return dependents_from(e)
    return []


# ---------------------------------------------------------------------------------------------------------------- changes

def install(inst: instances.Instance, database: str | None, name: str, schema: str | None) -> dict[str, Any]:
    """CREATE EXTENSION IF NOT EXISTS for `name` and, first, every missing extension it requires, in one transaction (all or nothing). Calling it again
    changes nothing and answers `already_installed: true`. Nothing goes into `public`: with no `schema` given, every extension that is free to choose goes into the
    `extensions` schema (made, and opened for use by every role, on the first install); an extension whose control file fixes its own schema (pg_cron, PostGIS
    topology) keeps it, and a `schema` the caller names is honoured for the extension asked for. `notes` says what to do when the database has a custom search_path."""
    name = ext_name(name)
    schema = ident(schema, "A schema name") if schema else None
    db = database_name(inst, database)
    with lbsql.connect(inst, db, timeout_ms=INSTALL_TIMEOUT_MS) as conn:
        server = _server(conn)
        order = _resolve(conn, name, server)
        installed = _installed_names(conn)
        if name in installed:
            return {"name": name, "database": db, "already_installed": True, "created": [], "steps": [_step(conn, n, "already_installed") for n in order]}
        _preload_missing(order, installed, server)
        if schema and not conn.execute("select 1 from pg_namespace where nspname = %s", (schema,)).fetchone():
            raise NotFound(f"There is no schema named {schema} in {db}. Create it first.", code="schema_not_found")
        created: list[str] = []
        notes: list[str] = []
        try:
            with conn.transaction():
                prepared = False
                for n in order:
                    if n in installed:
                        continue
                    stmt = sql.SQL("create extension if not exists {}").format(sql.Identifier(n))
                    if schema and n == name:
                        stmt = sql.SQL("{} schema {}").format(stmt, sql.Identifier(schema))
                    elif _fixed_schema(conn, n) is None:
                        if not prepared:
                            notes = pg_schemas.ensure_extensions_schema(conn, db)
                            prepared = True
                        stmt = sql.SQL("{} schema {}").format(stmt, sql.Identifier(pg_schemas.EXTENSIONS_SCHEMA))
                    conn.execute(stmt)
                    created.append(n)
        except (pgerr.DuplicateObject, pgerr.UniqueViolation):  # another request created it between the check and the statement: same end state
            created = []
        return {"name": name, "database": db, "already_installed": not created, "created": created, "notes": notes,
                "steps": [_step(conn, n, "installed" if n in created else "already_installed") for n in order]}


def _fixed_schema(conn: psycopg.Connection, name: str) -> str | None:
    """The schema an extension's control file insists on, or None when it may go anywhere (then it goes into the extensions schema, never `public`)."""
    row = conn.execute("select v.schema as fixed from pg_available_extension_versions v join pg_available_extensions e on e.name = v.name and e.default_version = v.version "
                       "where v.name = %s", (name,)).fetchone()
    return row["fixed"] if row else None


def _step(conn: psycopg.Connection, name: str, action: str) -> dict[str, Any]:
    row = conn.execute("select extversion from pg_extension where extname = %s", (name,)).fetchone()
    return {"name": name, "action": action, "version": row["extversion"] if row else None}


def drop(inst: instances.Instance, database: str | None, name: str, confirm: str) -> dict[str, Any]:
    """DROP EXTENSION ... RESTRICT. `confirm` must equal the name. Raises HasDependents (with the list) when something uses it; answers `dropped: false` when absent."""
    name = ext_name(name)
    if name in PROTECTED:
        raise Conflict(f"{name} is part of every database and cannot be dropped.", code="protected")
    if confirm != name:
        raise LakebaseError(f"Type the extension name ({name}) to confirm.", code="confirmation_required")
    db = database_name(inst, database)
    with lbsql.connect(inst, db, timeout_ms=INSTALL_TIMEOUT_MS) as conn:
        if name not in _installed_names(conn):
            return {"name": name, "database": db, "dropped": False}
        try:
            conn.execute(sql.SQL("drop extension {} restrict").format(sql.Identifier(name)))
        except pgerr.DependentObjectsStillExist as e:
            raise HasDependents(name, dependents_from(e) or [{"kind": "object", "description": str(e).strip().splitlines()[0]}]) from e
    return {"name": name, "database": db, "dropped": True}


def update(inst: instances.Instance, database: str | None, name: str) -> dict[str, Any]:
    """ALTER EXTENSION ... UPDATE to the server's default version; `updated: false` when it is already there."""
    name = ext_name(name)
    db = database_name(inst, database)
    with lbsql.connect(inst, db, timeout_ms=INSTALL_TIMEOUT_MS) as conn:
        row = conn.execute("select installed_version, default_version from pg_available_extensions where name = %s", (name,)).fetchone()
        if row is None:
            raise NotFound(f"The server does not offer an extension named {name}.", code="unknown_extension")
        if not row["installed_version"]:
            raise Conflict(f"{name} is not installed in {db}.", code="not_installed")
        if row["installed_version"] == row["default_version"]:
            return {"name": name, "database": db, "updated": False, "version": row["installed_version"]}
        conn.execute(sql.SQL("alter extension {} update").format(sql.Identifier(name)))
        return {"name": name, "database": db, "updated": True, "from_version": row["installed_version"], "version": row["default_version"]}


# ---------------------------------------------------------------------------------------------------------------- preload

def _entries(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Every place a configuration file sets shared_preload_libraries, in the order the server reads them (the last one wins)."""
    return conn.execute("select sourcefile, setting from pg_file_settings where name = %s and setting is not null order by seqno", (PRELOAD_KEY,)).fetchall()


def _ours(entry: dict[str, Any]) -> bool:
    return Path(entry["sourcefile"]).name == confd.CONF_NAME


def _split(inst: instances.Instance, entries: list[dict[str, Any]]) -> tuple[list[str], list[str], bool]:
    """(libraries the other configuration files set, libraries this application added on top, whether a later file overrides this application's block)."""
    others = [e for e in entries if not _ours(e)]
    base = _libs(others[-1]["setting"]) if others else []
    block = _libs(confd.get_setting(inst.cluster_dir, SECTION, PRELOAD_KEY))
    shadowed = bool(entries) and not _ours(entries[-1]) and bool(block)
    return base, [lib for lib in block if lib not in base], shadowed


def _preload_state(conn: psycopg.Connection, inst: instances.Instance) -> dict[str, Any]:
    running = _libs(conn.execute("select current_setting(%s) as v", (PRELOAD_KEY,)).fetchone()["v"])  # type: ignore[index]
    flagged = bool(conn.execute("select pending_restart from pg_settings where name = %s", (PRELOAD_KEY,)).fetchone()["pending_restart"])  # type: ignore[index]
    editable = inst.managed
    base: list[str] = []
    ours: list[str] = []
    pending = running
    if editable:
        entries = _entries(conn)
        base, ours, _ = _split(inst, entries)
        pending = _libs(entries[-1]["setting"]) if entries else []
    options = []
    for c in CATALOGUE:
        if not c.preload:
            continue
        options.append({"library": c.preload, "extension": c.name, "label": c.label, "loaded": c.preload in running, "configured": c.preload in pending,
                        "source": None if c.preload not in pending else ("lakehouse" if c.preload in ours else "postgresql.conf")})
    note = None if editable else ("This server runs on a host this application does not manage. Ask the host's administrator to edit shared_preload_libraries in postgresql.conf "
                                  "and restart PostgreSQL there.")
    return {"editable": editable, "running": running, "pending": pending, "restart_required": pending != running or flagged, "options": options, "note": note,
            "cron_database": confd.get_setting(inst.cluster_dir, SECTION, "cron.database_name") if editable else None}


def preload_status(inst: instances.Instance) -> dict[str, Any]:
    with lbsql.connect(inst) as conn:
        return _preload_state(conn, inst)


def _library_file(conn: psycopg.Connection, library: str) -> bool:
    row = conn.execute("select setting from pg_config where name = 'PKGLIBDIR'").fetchone()
    return bool(row) and any((Path(row["setting"]) / f"{library}{s}").exists() for s in LIBRARY_SUFFIXES)


def _write_block(inst: instances.Instance, base: list[str], ours: list[str], database_settings: dict[str, str]) -> bool:
    """Write the block for `base` plus `ours`. Empty `ours` removes it. Returns True when the file changed."""
    settings: dict[str, str] = {}
    if ours:
        settings[PRELOAD_KEY] = ",".join([*base, *sorted(ours)])
        for c in CATALOGUE:
            if c.preload in ours and c.database_setting:
                settings[c.database_setting] = database_settings[c.database_setting]
    try:
        return confd.write_section(inst.cluster_dir, SECTION, settings)
    except confd.ConfError as e:
        raise LakebaseError(str(e), code="invalid") from e


def set_preload(inst: instances.Instance, library: str, enabled: bool, database: str | None) -> dict[str, Any]:
    """Add or remove one library in the block and ask the server to re-read its files (the change applies after a restart). Calling it again changes nothing."""
    spec = next((c for c in CATALOGUE if c.preload == library), None)
    if spec is None:
        raise LakebaseError(f"{library} is not a library this page manages. Choose one of: {', '.join(sorted({c.preload for c in CATALOGUE if c.preload}))}.", code="unknown_library")
    instances.require_managed(inst, "Changing the preloaded libraries")
    db = database_name(inst, database)
    with lbsql.connect(inst) as conn:
        entries = _entries(conn)
        base, ours, shadowed = _split(inst, entries)
        if shadowed:
            raise Conflict("postgresql.auto.conf sets shared_preload_libraries and overrides this application's setting. Remove it there (ALTER SYSTEM RESET shared_preload_libraries) first.",
                           code="preload_overridden")
        if enabled and not conn.execute("select 1 from pg_available_extensions where name = %s", (spec.name,)).fetchone():
            raise Unavailable(f"{spec.label} is not installed on the server, so its library cannot be loaded. Install it with {install_hint(spec, _server(conn)['major'])['ubuntu']} (Ubuntu) "
                              f"or {install_hint(spec, _server(conn)['major'])['macos']} (macOS) first.", code="not_installed_on_server")
        if enabled and library not in base and not _library_file(conn, library):
            raise Unavailable(f"The library file for {library} was not found in the server's library folder. Starting the server with it would fail, so nothing was changed.", code="library_missing")
    if library in base and not enabled:
        raise Conflict(f"{library} is set in postgresql.conf, not by this application. Remove it from that file to turn it off.", code="preload_external")
    new = sorted(set(ours) | {library}) if enabled and library not in base else sorted(set(ours) - {library})
    cron_settings = {c.database_setting: confd.get_setting(inst.cluster_dir, SECTION, c.database_setting) or db for c in CATALOGUE if c.database_setting}
    if spec.database_setting and enabled:
        cron_settings[spec.database_setting] = db
    if _write_block(inst, base, new, cron_settings):
        try:
            inst.engine.reload()
        except EngineError as e:
            raise LakebaseError(str(e), status=503, code="engine_error") from e
    return preload_status(inst)


def restart(inst: instances.Instance) -> dict[str, Any]:
    """Restart the server so the preloaded libraries apply. If it does not come back with the new settings, the previous ones are written back and it is started again."""
    instances.require_managed(inst, "Restarting the server for new libraries")
    with lbsql.connect(inst) as conn:
        running = _libs(conn.execute("select current_setting(%s) as v", (PRELOAD_KEY,)).fetchone()["v"])  # type: ignore[index]
        base, ours, _ = _split(inst, _entries(conn))
    try:
        inst.engine.restart()
    except EngineError as first:
        keep = [lib for lib in ours if lib in running]
        cron = {c.database_setting: confd.get_setting(inst.cluster_dir, SECTION, c.database_setting) or "" for c in CATALOGUE if c.database_setting}
        _write_block(inst, base, keep, cron)
        try:
            inst.engine.restart()
            outcome = "The previous settings were put back and the server is running again."
        except EngineError as second:
            outcome = f"The previous settings were put back, but the server still did not start: {second}"
        raise LakebaseError(f"The server did not start with the new libraries: {first}. {outcome}", status=503, code="restart_failed") from first
    return preload_status(inst)


def summary(inst: instances.Instance, database: str | None = None) -> dict[str, Any]:
    """A few figures for the Overview and the Extensions tab: how many extensions the database (the instance's own by default) has and the server offers, and whether a restart is waiting."""
    try:
        db = database_name(inst, database)
        with lbsql.connect(inst, db) as conn:
            counts = conn.execute("select (select count(*) from pg_extension) as installed, (select count(*) from pg_available_extensions) as offered").fetchone()
            assert counts is not None
            restart_needed = _preload_state(conn, inst)["restart_required"]
    except Unavailable as e:
        return {"available": False, "detail": e.message, "installed": 0, "available_count": 0, "restart_required": False}
    return {"available": True, "detail": "", "installed": counts["installed"], "available_count": counts["offered"], "restart_required": restart_needed}


# ---------------------------------------------------------------------------------------------------------------- pg_stat_statements

def _statements_ready(conn: psycopg.Connection, db: str) -> None:
    server = _server(conn)
    if "pg_stat_statements" not in _installed_names(conn):
        raise Conflict(f"pg_stat_statements is not installed in {db}. Install it from the extension list first.", code="not_installed")
    if "pg_stat_statements" not in server["libraries"]:
        raise Unavailable("pg_stat_statements is installed but its library is not loaded. Turn on preloading in the Server libraries panel and restart the server.", code="preload_required")
    if server["version_num"] < STATEMENTS_MIN_VERSION:
        raise Unavailable(f"This server is PostgreSQL {server['major']}. The statistics view needs version 13 or later.", code="version_unsupported")


def top_statements(inst: instances.Instance, database: str | None, order: str, limit: int, offset: int) -> dict[str, Any]:
    """The heaviest statements of one database from pg_stat_statements, `order` is a key of STATEMENT_ORDERS. Query text is the normalised form the view keeps."""
    if order not in STATEMENT_ORDERS:
        raise LakebaseError(f"Order by one of: {', '.join(STATEMENT_ORDERS)}.", code="invalid")
    db = database_name(inst, database)
    where = sql.SQL("dbid = (select oid from pg_database where datname = current_database())")
    with lbsql.connect(inst, db) as conn:
        _statements_ready(conn, db)
        total = conn.execute(sql.SQL("select count(*) as n from pg_stat_statements where {}").format(where)).fetchone()["n"]  # type: ignore[index]
        rows = conn.execute(
            sql.SQL("select queryid::text as query_id, left(query, %s) as query, calls, total_exec_time as total_ms, mean_exec_time as mean_ms, rows, pg_get_userbyid(userid) as role "
                    "from pg_stat_statements where {} order by {} desc, queryid limit %s offset %s").format(where, sql.Identifier(STATEMENT_ORDERS[order])),
            (STATEMENT_TEXT_LIMIT, limit, offset)).fetchall()
    return {"database": db, "order": order, "total": total, "items": rows}


def reset_statements(inst: instances.Instance, database: str | None, confirm: bool) -> dict[str, Any]:
    if not confirm:
        raise LakebaseError("Confirm that the collected statistics of every database on this server are cleared.", code="confirmation_required")
    db = database_name(inst, database)
    with lbsql.connect(inst, db) as conn:
        _statements_ready(conn, db)
        conn.execute("select pg_stat_statements_reset()")
    return {"database": db, "reset": True}

