# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Catalog metadata persisted in backend/data/catalog.sqlite: comments, tags, owners, grants,
favorites, recents, change events and the latest dbt test results.

Objects are addressed by dotted fully qualified names: `catalog`, `catalog.schema` or `catalog.schema.table`.
"""
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.stores import anomalies, pii, policies, profiling, quality
from app.paths import data_dir, data_file

DB_PATH = data_file("catalog.sqlite")
GEN = 0  # bumped by every write to owners or grants: caches built from them (app/auth/data_access.py) reload when it moves
DEFAULT_OWNER = "workspace"

_FAVORITES = "favorites (fqn text not null, username text not null, kind text not null, added_at text not null, primary key (username, fqn))"
_RECENTS = "recents (fqn text not null, username text not null, kind text not null, opened_at text not null, open_count integer not null default 1, primary key (username, fqn))"
_SCHEMA = f"""
create table if not exists comments (fqn text not null, col text not null default '', text text not null, primary key (fqn, col));
create table if not exists tags (fqn text not null, key text not null, value text not null default '', primary key (fqn, key));
create table if not exists owners (fqn text primary key, owner text not null);
create table if not exists grants (fqn text not null, principal text not null, privilege text not null, granted_at text not null, primary key (fqn, principal, privilege));
create table if not exists {_FAVORITES};
create table if not exists {_RECENTS};
create table if not exists events (id integer primary key autoincrement, fqn text not null, ts text not null, operation text not null, actor text not null, detail text not null default '', status text not null default '', source_key text unique);
create index if not exists events_fqn on events (fqn, ts);
create table if not exists test_results (unique_id text primary key, status text not null, failures integer, message text, execution_time real, executed_at text not null);
create table if not exists seen (fqn text primary key, first_seen text not null);
create table if not exists volumes (engine text not null, catalog text not null, schema text not null, name text not null, created_at text not null, primary key (engine, catalog, schema, name));
create table if not exists inventory (id integer primary key check (id = 1), saved_at real not null, payload text not null);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _per_person(c: sqlite3.Connection) -> None:
    """Favorites and recents used to be one list for the whole workspace. Databricks keeps them per person: an old table is rebuilt with a `username` column and
    its rows go to the workspace owner, who was the one person using the workspace when they were written."""
    for ddl, columns in ((_FAVORITES, "fqn, kind, added_at"), (_RECENTS, "fqn, kind, opened_at, open_count")):
        table = ddl.split(" ", 1)[0]
        if "username" in {r[1] for r in c.execute(f"pragma table_info({table})")}:
            continue
        c.execute("begin immediate")
        try:
            if "username" not in {r[1] for r in c.execute(f"pragma table_info({table})")}:  # another connection rebuilt it while this one waited for the lock
                old = c.execute(f"select {columns} from {table}").fetchall()
                if old:
                    from app.stores import settings as settings_store
                    try:
                        owner = settings_store.owner()["username"]
                    except settings_store.StoreError:
                        owner = DEFAULT_OWNER
                c.execute(f"drop table {table}")
                c.execute(f"create table {ddl}")
                c.executemany(f"insert or ignore into {table} ({columns}, username) values ({','.join('?' * (columns.count(',') + 2))})", [(*r, owner) for r in old])
            c.commit()
        except BaseException:
            c.rollback()
            raise


def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript(_SCHEMA)
    _per_person(c)
    return c


def _rows(sql: str, params: tuple = ()) -> list[dict]:
    with closing(_conn()) as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


def _write(sql: str, params: tuple = ()) -> None:
    with closing(_conn()) as c, c:
        c.execute(sql, params)


def _like_prefix(fqn: str) -> str:
    return fqn.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"


def _like_columns(fqn: str) -> str:
    """LIKE pattern for column-level rows, which are addressed `fqn#column`."""
    return _like_prefix(fqn)[:-2] + "#%"


# comments (col == "" is the object-level comment)

def comments_for(fqn: str) -> dict[str, str]:
    return {r["col"]: r["text"] for r in _rows("select col, text from comments where fqn = ?", (fqn,))}


def set_comment(fqn: str, col: str, text: str) -> None:
    if text.strip():
        _write("insert into comments (fqn, col, text) values (?, ?, ?) on conflict (fqn, col) do update set text = excluded.text", (fqn, col, text))
    else:
        _write("delete from comments where fqn = ? and col = ?", (fqn, col))


def comments_under(fqns: list[str]) -> dict[str, str]:
    """Object-level comments for many objects at once."""
    if not fqns:
        return {}
    marks = ",".join("?" * len(fqns))
    return {r["fqn"]: r["text"] for r in _rows(f"select fqn, text from comments where col = '' and fqn in ({marks})", tuple(fqns))}


# tags

def tags_for(fqn: str) -> list[dict]:
    return _rows("select key, value from tags where fqn = ? order by key", (fqn,))


def set_tags(fqn: str, tags: list[dict]) -> None:
    with closing(_conn()) as c, c:
        c.execute("delete from tags where fqn = ?", (fqn,))
        c.executemany("insert into tags (fqn, key, value) values (?, ?, ?)", [(fqn, t["key"], t.get("value", "")) for t in tags])


def all_tags() -> dict[str, list[dict]]:
    """Object-level tags for every object (column tags, addressed `fqn#column`, are excluded)."""
    out: dict[str, list[dict]] = {}
    for r in _rows("select fqn, key, value from tags where fqn not like '%#%' order by fqn, key"):
        out.setdefault(r["fqn"], []).append({"key": r["key"], "value": r["value"]})
    return out


def column_tags(fqn: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in _rows("select fqn, key, value from tags where fqn like ? escape '\\' order by fqn, key", (_like_columns(fqn),)):
        out.setdefault(r["fqn"].split("#", 1)[1], []).append({"key": r["key"], "value": r["value"]})
    return out


def all_column_tags() -> list[tuple[str, str, str, str]]:
    """Every column tag as (table fqn, column, key, value); column tags are addressed `fqn#column`."""
    return [(r["fqn"].split("#", 1)[0], r["fqn"].split("#", 1)[1], r["key"], r["value"])
            for r in _rows("select fqn, key, value from tags where fqn like '%#%' order by fqn, key")]


def tag_keys() -> list[str]:
    return [r["key"] for r in _rows("select distinct key from tags order by key")]


# owners

def all_owners() -> dict[str, str]:
    return {r["fqn"]: r["owner"] for r in _rows("select fqn, owner from owners")}


def owner_of(fqn: str) -> str:
    rows = _rows("select owner from owners where fqn = ?", (fqn,))
    return rows[0]["owner"] if rows else DEFAULT_OWNER


def owners_of(fqns: list[str]) -> dict[str, str]:
    if not fqns:
        return {}
    marks = ",".join("?" * len(fqns))
    found = {r["fqn"]: r["owner"] for r in _rows(f"select fqn, owner from owners where fqn in ({marks})", tuple(fqns))}
    return {f: found.get(f, DEFAULT_OWNER) for f in fqns}


def set_owner(fqn: str, owner: str) -> None:
    global GEN
    _write("insert into owners (fqn, owner) values (?, ?) on conflict (fqn) do update set owner = excluded.owner", (fqn, owner))
    GEN += 1


def set_owner_if_new(fqn: str, owner: str) -> None:
    """The creator owns what they create; an object that already has an owner keeps it."""
    global GEN
    _write("insert or ignore into owners (fqn, owner) values (?, ?)", (fqn, owner))
    GEN += 1


# grants

def grants_for(fqn: str) -> list[dict]:
    return _rows("select principal, privilege, granted_at from grants where fqn = ? order by principal, privilege", (fqn,))


def all_grants() -> list[dict]:
    """Every grant on every object, for the access resolver (one query instead of one per object)."""
    return _rows("select fqn, principal, privilege from grants")


def add_grants(fqn: str, principal: str, privileges: list[str]) -> None:
    global GEN
    with closing(_conn()) as c, c:
        c.executemany(
            "insert or ignore into grants (fqn, principal, privilege, granted_at) values (?, ?, ?, ?)",
            [(fqn, principal, p, now()) for p in privileges],
        )
    GEN += 1


def remove_grant(fqn: str, principal: str, privilege: str) -> int:
    global GEN
    with closing(_conn()) as c, c:
        removed = c.execute("delete from grants where fqn = ? and principal = ? and privilege = ?", (fqn, principal, privilege)).rowcount
    GEN += 1
    return removed


# favorites and recents: one list per person (`username`); the open counts of everyone add up for popularity (`open_totals`, `usage_of`)

def favorites(username: str) -> list[dict]:
    return _rows("select fqn, kind, added_at from favorites where username = ? order by added_at desc", (username,))


def is_favorite(fqn: str, username: str) -> bool:
    return bool(_rows("select 1 from favorites where fqn = ? and username = ?", (fqn, username)))


def add_favorite(fqn: str, kind: str, username: str) -> None:
    _write("insert or ignore into favorites (fqn, username, kind, added_at) values (?, ?, ?, ?)", (fqn, username, kind, now()))


def remove_favorite(fqn: str, username: str) -> None:
    _write("delete from favorites where fqn = ? and username = ?", (fqn, username))


def touch_recent(fqn: str, kind: str, username: str) -> None:
    _write(
        "insert into recents (fqn, username, kind, opened_at) values (?, ?, ?, ?) "
        "on conflict (username, fqn) do update set opened_at = excluded.opened_at, open_count = open_count + 1",
        (fqn, username, kind, now()),
    )


def recents(username: str, limit: int = 50) -> list[dict]:
    """What `username` opened, newest first."""
    return _rows("select fqn, kind, opened_at, open_count from recents where username = ? order by opened_at desc limit ?", (username, limit))


def open_totals(limit: int = 100_000) -> list[dict]:
    """How often everyone opened each object and when it was last opened: the popularity of a table, whoever looked at it."""
    return _rows("select fqn, kind, max(opened_at) as opened_at, sum(open_count) as open_count from recents group by fqn order by opened_at desc limit ?", (limit,))


def usage_of(fqn: str) -> dict:
    r = _rows("select max(opened_at) as opened_at, sum(open_count) as open_count from recents where fqn = ?", (fqn,))[0]
    fav = _rows("select count(*) as n from favorites where fqn = ?", (fqn,))[0]["n"]
    return {"views": r["open_count"] or 0, "last_viewed": r["opened_at"], "favorites": fav}

def ensure_schema() -> None:
    """Creates or migrates catalog.sqlite. Discover attaches the file and reads the stars in SQL, so the tables must exist and have their final shape."""
    with closing(_conn()):
        pass



# events

def add_event(fqn: str, operation: str, actor: str, detail: str = "", ts: str | None = None, source_key: str | None = None, status: str = "") -> None:
    _write(
        "insert or ignore into events (fqn, ts, operation, actor, detail, status, source_key) values (?, ?, ?, ?, ?, ?, ?)",
        (fqn, ts or now(), operation, actor, detail, status, source_key),
    )


def events_for(fqn: str, limit: int = 1000) -> list[dict]:
    """The newest `limit` events of one table, newest first (a table a job rewrites every minute collects thousands)."""
    return _rows("select ts, operation, actor, detail, status from events where fqn = ? order by ts desc, id desc limit ?", (fqn, max(1, limit)))


def events_page(fqn: str, limit: int, after: tuple[str, list] = ("", [])) -> list[dict]:
    """`limit` events of one table, newest first by (ts, id), strictly after the keyset `after` (`pagination.sql_after`); each row carries its `id` for the page token."""
    clause, args = after
    where = f" and {clause}" if clause else ""
    return _rows(f"select id, ts, operation, actor, detail, status from events where fqn = ?{where} order by ts desc, id desc limit ?", (fqn, *args, max(1, limit)))


def event_span(fqn: str) -> tuple[str | None, str | None]:
    r = _rows("select min(ts) as first, max(ts) as last from events where fqn = ?", (fqn,))[0]
    return r["first"], r["last"]


def last_status(fqns: list[str]) -> dict[str, dict]:
    """Newest event that carries a status (dbt runs) per object."""
    if not fqns:
        return {}
    marks = ",".join("?" * len(fqns))
    rows = _rows(f"select fqn, ts, status from events where status != '' and fqn in ({marks}) order by ts, id", tuple(fqns))
    return {r["fqn"]: {"ts": r["ts"], "status": r["status"]} for r in rows}


def last_modified(fqns: list[str]) -> dict[str, str]:
    if not fqns:
        return {}
    marks = ",".join("?" * len(fqns))
    return {r["fqn"]: r["last"] for r in _rows(f"select fqn, max(ts) as last from events where fqn in ({marks}) group by fqn", tuple(fqns))}


# first-seen timestamps: the engines do not expose creation times, so the earlier of the first time an object shows up in the inventory and its first recorded event is used

def touch_seen(fqns: list[str]) -> dict[str, str]:
    """Record first-seen for objects not yet known and return the creation time (first seen, or first event if earlier) for all of them."""
    if not fqns:
        return {}
    with closing(_conn()) as c, c:
        c.executemany("insert or ignore into seen (fqn, first_seen) values (?, ?)", [(f, now()) for f in fqns])
        found: dict[str, str] = {}
        for i in range(0, len(fqns), 500):
            chunk = fqns[i:i + 500]
            marks = ",".join("?" * len(chunk))
            found.update({r["fqn"]: r["first_seen"] for r in c.execute(f"select fqn, first_seen from seen where fqn in ({marks})", tuple(chunk))})
            for r in c.execute(f"select fqn, min(ts) as first from events where fqn in ({marks}) group by fqn", tuple(chunk)):
                found[r["fqn"]] = min(found[r["fqn"]], r["first"])
    return found


def created_of(fqn: str) -> str | None:
    """Earliest of the first-seen time and the first recorded event."""
    seen = _rows("select first_seen from seen where fqn = ?", (fqn,))
    first = event_span(fqn)[0]
    cands = [x for x in ([seen[0]["first_seen"]] if seen else []) + ([first] if first else []) if x]
    return min(cands) if cands else None


# snapshot of the warehouse inventory: one row the primary process writes (app/routers/catalog.py `_publish_inventory`) and a front process reads, because only the primary may open the warehouse

_loaded: tuple[float, dict, list] | None = None


def save_inventory(inv: dict[str, dict[str, list[dict]]], function_rows: list[dict]) -> None:
    """Replace the snapshot: the catalogs, schemas and tables the engine reports (before the `system` catalog is added) and the user-defined functions, as of now."""
    payload = json.dumps({"inventory": inv, "functions": function_rows})
    _write("insert into inventory (id, saved_at, payload) values (1, ?, ?) on conflict (id) do update set saved_at = excluded.saved_at, payload = excluded.payload", (time.time(), payload))


def load_inventory() -> tuple[dict[str, dict[str, list[dict]]], list[dict], float] | None:
    """(inventory, function rows, epoch seconds it was saved) or None when none was saved yet. The parsed copy is shared between calls until a newer one is saved: callers must not change it."""
    global _loaded
    rows = _rows("select saved_at from inventory where id = 1")
    if not rows:
        return None
    saved_at = rows[0]["saved_at"]
    cached = _loaded
    if cached is None or cached[0] != saved_at:
        row = _rows("select saved_at, payload from inventory where id = 1")[0]
        saved_at = row["saved_at"]  # a newer snapshot may have replaced it between the two reads
        body = json.loads(row["payload"])
        cached = _loaded = (saved_at, body["inventory"], body["functions"])
    return cached[1], cached[2], cached[0]


# volumes (metadata only; files live on disk under VOLUMES_ROOT)

VOLUMES_ROOT = data_dir("volumes")


def volumes_of(engine: str) -> list[dict]:
    return _rows("select catalog, schema, name, created_at from volumes where engine = ? order by catalog, schema, name", (engine,))


def volume_exists(engine: str, catalog: str, schema: str, name: str) -> bool:
    return bool(_rows("select 1 from volumes where engine = ? and catalog = ? and schema = ? and name = ?", (engine, catalog, schema, name)))


def add_volume(engine: str, catalog: str, schema: str, name: str) -> None:
    _write("insert into volumes (engine, catalog, schema, name, created_at) values (?, ?, ?, ?, ?)", (engine, catalog, schema, name, now()))


def remove_volume(engine: str, catalog: str, schema: str, name: str) -> None:
    _write("delete from volumes where engine = ? and catalog = ? and schema = ? and name = ?", (engine, catalog, schema, name))


def volume_dir(engine: str, catalog: str, schema: str, name: str) -> Path:
    safe_engine = engine.replace(":", "_").replace("/", "_")
    return VOLUMES_ROOT / safe_engine / catalog / schema / name


# dbt test results

def upsert_test_result(unique_id: str, status: str, failures: int | None, message: str | None, execution_time: float | None, executed_at: str) -> None:
    _write(
        "insert into test_results (unique_id, status, failures, message, execution_time, executed_at) values (?, ?, ?, ?, ?, ?) "
        "on conflict (unique_id) do update set status = excluded.status, failures = excluded.failures, message = excluded.message, "
        "execution_time = excluded.execution_time, executed_at = excluded.executed_at where excluded.executed_at >= test_results.executed_at",
        (unique_id, status, failures, message, execution_time, executed_at),
    )


def test_results() -> dict[str, dict]:
    return {r["unique_id"]: r for r in _rows("select * from test_results")}


# rename: every row keyed by the old name (and its `fqn#column` rows) moves to the new name

def rename(old: str, new: str) -> None:
    global GEN
    with closing(_conn()) as c, c:
        for table in ("comments", "tags", "owners", "grants", "favorites", "recents", "seen", "events"):
            c.execute(f"update {table} set fqn = ? || substr(fqn, ?) where fqn = ? or fqn like ? escape '\\'", (new, len(old) + 1, old, _like_columns(old)))
    GEN += 1
    policies.rename_object(old, new)
    for trust in (quality, anomalies, pii, profiling):  # suites, anomaly monitors, personal data scans and data profiles keep watching the table under its new name
        trust.rename_object(old, new)


# cleanup when an object is dropped (the object and everything beneath it)

def forget(fqn: str) -> dict[str, int]:
    """Removes everything stored about the object and what is beneath it (names compare case-insensitively, as the engines do). Returns the rows removed per kind."""
    global GEN
    pat = _like_prefix(fqn)
    removed: dict[str, int] = {}
    with closing(_conn()) as c, c:
        for table in ("comments", "tags", "owners", "grants", "favorites", "recents", "seen"):
            removed[table] = c.execute(f"delete from {table} where lower(fqn) = lower(?) or fqn like ? escape '\\' or fqn like ? escape '\\'", (fqn, pat, _like_columns(fqn))).rowcount
    GEN += 1
    removed["policies"] = policies.forget_object(fqn)
    for trust in (quality, anomalies, pii, profiling):  # a dropped table must not leave suites, monitors, scans or profiles that a later table of the same name would inherit
        removed[trust.__name__.rsplit(".", 1)[-1]] = trust.forget_object(fqn)
    return removed


def asset_id_filter(fqn: str, column: str = "asset_id") -> tuple[str, tuple[str, ...]]:
    """SQL condition and parameters that select the Discover asset ids of the table or view `fqn`, of its columns, and of everything beneath a schema or catalog of that name
    (`table:a.b.c`, `view:a.b.c`, `column:a.b.c.col`). Names compare case-insensitively."""
    prefix = _like_prefix(fqn)
    kinds = ("table", "view", "column")
    like = " or ".join(f"lower({column}) like lower(?) escape '\\'" for _ in kinds)
    return (f"(lower({column}) in (lower(?), lower(?)) or {like})", (f"table:{fqn}", f"view:{fqn}", *(f"{kind}:{prefix}" for kind in kinds)))
