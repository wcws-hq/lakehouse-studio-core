# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Discover store (SQLite, backend/data/discover.sqlite).

Holds the full-text asset index (FTS5), domains, domain assignments, certifications with their log, tags for
assets that have no catalog tags, discover opens, and per-query usage derived from the query history.

The index tables (`assets`, `asset_fts`, `usage`) are derived data and rebuilt by `replace_index`. Domains,
assignments, certifications, extra tags and opens are user data keyed by `asset_id` and survive a rebuild.
Asset ids look like `table:warehouse.main.sales_by_franchise` or `notebook:<node id>`.
"""
import json
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Collection
from contextlib import contextmanager
from typing import Any, Iterator

from app.stores import catalog as catalog_store
from app.paths import data_file

DB_PATH = data_file("discover.sqlite")

_SCHEMA = """
create table if not exists assets (
    id integer primary key,
    asset_id text not null unique,
    type text not null,
    name text not null,
    fqn text not null,
    schema text,
    parent text,
    owner text,
    description text not null default '',
    tags text not null default '[]',
    href text not null,
    updated_at integer,
    opens_total integer not null default 0,
    opens_7d integer not null default 0,
    extra text not null default '{}'
);
create index if not exists assets_type on assets (type);
create virtual table if not exists asset_fts using fts5(name, fqn, description, body, tags, tokenize = 'porter unicode61');
create table if not exists usage (
    history_id text not null,
    asset_id text not null,
    ts integer not null,
    user text not null,
    primary key (history_id, asset_id)
);
create index if not exists usage_asset on usage (asset_id, ts);
create table if not exists meta (key text primary key, value text not null);
create table if not exists domains (
    id text primary key,
    name text not null unique collate nocase,
    description text not null default '',
    color text not null default '#5a97da',
    created_by text not null,
    created_at integer not null
);
create table if not exists assignments (asset_id text primary key, domain_id text not null references domains(id) on delete cascade);
create table if not exists certifications (asset_id text primary key, certified_by text not null, note text not null default '', certified_at integer not null);
create table if not exists certification_log (
    id integer primary key autoincrement,
    asset_id text not null,
    action text not null,
    actor text not null,
    note text not null default '',
    ts integer not null
);
create index if not exists certification_log_asset on certification_log (asset_id, ts);
create table if not exists extra_tags (asset_id text not null, tag text not null, primary key (asset_id, tag));
create table if not exists opens (asset_id text not null, ts integer not null);
create index if not exists opens_asset on opens (asset_id, ts);
create table if not exists favorites (asset_id text not null, username text not null, added_at integer not null, primary key (username, asset_id));
"""

# Columns added after the first release: (table, column, ddl).
_MIGRATIONS = (
    ("assets", "opened_at", "integer"),
    ("domains", "subtitle", "text not null default ''"),
    ("domains", "icon", "text not null default 'briefcase'"),
    ("domains", "tag", "text"),
    ("domains", "technical_contacts", "text not null default '[]'"),
    ("domains", "business_contacts", "text not null default '[]'"),
)

_init_lock = threading.Lock()
_initialized = False
DAY_MS = 86_400_000


def now_ms() -> int:
    return int(time.time() * 1000)


def _viewer() -> str:
    """The person whose request is running: the stars `favorite` shows are theirs."""
    from app.governance import context as governance
    return governance.current_principal()["username"]


def _favorites_per_person(conn: sqlite3.Connection) -> None:
    """Stars used to be one list for the workspace. An old table is rebuilt with a `username` column and its rows go to the workspace owner."""
    if "username" in {r[1] for r in conn.execute("pragma table_info(favorites)")}:
        return
    conn.execute("begin immediate")
    old = conn.execute("select asset_id, added_at from favorites").fetchall()
    if old:
        from app.stores import settings as settings_store
        try:
            owner = settings_store.owner()["username"]
        except settings_store.StoreError:
            owner = catalog_store.DEFAULT_OWNER
    conn.execute("drop table favorites")
    conn.execute("create table favorites (asset_id text not null, username text not null, added_at integer not null, primary key (username, asset_id))")
    conn.executemany("insert or ignore into favorites (asset_id, username, added_at) values (?, ?, ?)", [(r[0], owner, r[1]) for r in old])
    conn.commit()


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.create_function("viewer_name", 0, _viewer)
    try:
        conn.execute("pragma foreign_keys = on")
        # Table and view favorites live in the catalog store; attach it so search can read them in SQL.
        catalog_store.ensure_schema()
        conn.execute("attach database ? as cat", (str(catalog_store.DB_PATH),))
        if not _initialized:
            with _init_lock:
                if not _initialized:
                    conn.execute("pragma journal_mode = wal")
                    conn.executescript(_SCHEMA)
                    for table, column, ddl in _MIGRATIONS:
                        if column not in {r[1] for r in conn.execute(f"pragma table_info({table})")}:
                            conn.execute(f"alter table {table} add column {column} {ddl}")
                    _favorites_per_person(conn)
                    _initialized = True
        yield conn
        conn.commit()
    finally:
        conn.close()


def get_meta(key: str) -> str | None:
    with _connect() as c:
        r = c.execute("select value from meta where key = ?", (key,)).fetchone()
    return r["value"] if r else None


def delete_meta(key: str) -> None:
    with _connect() as c:
        c.execute("delete from meta where key = ?", (key,))


def set_meta(key: str, value: str) -> None:
    with _connect() as c:
        c.execute("insert into meta (key, value) values (?, ?) on conflict (key) do update set value = excluded.value", (key, value))


# ---------------------------------------------------------------- index

def replace_index(records: list[dict[str, Any]]) -> None:
    """Swap the whole asset index in one transaction. A record has the asset columns plus a `body` string."""
    with _connect() as c:
        c.execute("delete from assets")
        c.execute("delete from asset_fts")
        for r in records:
            cur = c.execute(
                "insert into assets (asset_id, type, name, fqn, schema, parent, owner, description, tags, href, updated_at, "
                "opens_total, opens_7d, extra, opened_at) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (r["asset_id"], r["type"], r["name"], r["fqn"], r.get("schema"), r.get("parent"), r.get("owner"),
                 r.get("description", ""), json.dumps(r.get("tags", [])), r["href"], r.get("updated_at"),
                 r.get("opens_total", 0), r.get("opens_7d", 0), json.dumps(r.get("extra", {})), r.get("opened_at")))
            c.execute("insert into asset_fts (rowid, name, fqn, description, body, tags) values (?,?,?,?,?,?)",
                      (cur.lastrowid, r["name"], r["fqn"], r.get("description", ""), r.get("body", ""), " ".join(r.get("tags", []))))
        c.execute("insert into meta (key, value) values ('indexed_at', ?) on conflict (key) do update set value = excluded.value", (str(now_ms()),))


def indexed_at() -> int | None:
    v = get_meta("indexed_at")
    return int(v) if v else None


def forget_object(fqn: str) -> int:
    """A table or view was dropped (or everything under a dropped schema or catalog): its domain, certification and log, extra tags, opens and personal favorites go with it, so a
    later object of the same name is not certified or filed under a domain by somebody else's decision. The search index and usage are derived and rebuilt. Returns the assets
    that had something stored."""
    where, args = catalog_store.asset_id_filter(fqn)
    with _connect() as c:
        touched: set[str] = set()
        for table in ("assignments", "certifications", "certification_log", "extra_tags", "opens", "favorites"):
            touched |= {r[0] for r in c.execute(f"select distinct asset_id from {table} where {where}", args)}
            c.execute(f"delete from {table} where {where}", args)
    return len(touched)


def add_usage(rows: list[tuple[str, str, int, str]]) -> None:
    with _connect() as c:
        c.executemany("insert or ignore into usage (history_id, asset_id, ts, user) values (?,?,?,?)", rows)


# ---------------------------------------------------------------- search

_VIEW = """
select a.id, a.asset_id, a.type, a.name, a.fqn, a.schema, a.parent, a.owner, a.description, a.href, a.updated_at, a.extra,
       a.opens_total, a.opens_7d,
       max(coalesce(a.opened_at, 0), coalesce((select max(ts) from opens o where o.asset_id = a.asset_id), 0)) as last_opened,
       (a.type in ('table', 'view') and exists (select 1 from cat.favorites cf where cf.fqn = a.fqn and cf.username = viewer_name()))
           or exists (select 1 from favorites f where f.asset_id = a.asset_id and f.username = viewer_name()) as favorite,
       (select count(*) from usage u where u.asset_id = a.asset_id and u.ts >= :t30) as q30,
       (select count(*) from usage u where u.asset_id = a.asset_id and u.ts >= :t7) as q7,
       (select max(ts) from usage u where u.asset_id = a.asset_id) as last_used,
       (select count(*) from opens o where o.asset_id = a.asset_id) as own_opens,
       (select count(*) from opens o where o.asset_id = a.asset_id and o.ts >= :t7) as own_opens_7d,
       c.certified_by, c.note as cert_note, c.certified_at,
       d.id as domain_id, d.name as domain_name, d.color as domain_color, d.icon as domain_icon,
       a.tags as base_tags,
       (select json_group_array(t.tag) from extra_tags t where t.asset_id = a.asset_id) as extra_tags
from assets a
left join certifications c on c.asset_id = a.asset_id
left join assignments g on g.asset_id = a.asset_id
left join domains d on d.id = g.domain_id
"""


def _fts_query(q: str) -> str | None:
    """Turn free text into an FTS5 query: every word must match as a prefix."""
    words = re.findall(r"[^\W_]+", q.lower())
    return " AND ".join(f'"{w}"*' for w in words) or None


def _decorate(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    base = json.loads(d.pop("base_tags"))
    extra = sorted({t for t in json.loads(d.pop("extra_tags") or "[]") if t})
    d.pop("rank", None)
    d["base_tags"], d["extra_tags"] = sorted(set(base)), extra
    d["tags"] = sorted(set(base) | set(extra))
    d["extra"] = json.loads(d["extra"])
    d["popularity"] = d["q30"] + d["opens_total"] + d["own_opens"]
    d["trending"] = 2 * d["q7"] + d["opens_7d"] + d["own_opens_7d"]
    d["certification"] = ({"by": d["certified_by"], "note": d["cert_note"], "at": d["certified_at"]} if d["certified_by"] else None)
    d["domain"] = ({"id": d["domain_id"], "name": d["domain_name"], "color": d["domain_color"], "icon": d["domain_icon"]} if d["domain_id"] else None)
    d["favorite"] = bool(d["favorite"])
    d["last_opened"] = d["last_opened"] or None
    for k in ("certified_by", "cert_note", "certified_at", "domain_id", "domain_name", "domain_color", "domain_icon", "opens_total", "opens_7d", "own_opens", "own_opens_7d", "opened_at"):
        d.pop(k, None)
    return d


def _filters(f: dict[str, Any], skip: str | None) -> tuple[list[str], dict[str, Any]]:
    where: list[str] = []
    args: dict[str, Any] = {}
    if f.get("type") and skip != "type":
        where.append("type = :f_type")
        args["f_type"] = f["type"]
    if f.get("schema") and skip != "schema":
        where.append("schema = :f_schema")
        args["f_schema"] = f["schema"]
    if f.get("owner") and skip != "owner":
        where.append("owner = :f_owner")
        args["f_owner"] = f["owner"]
    if f.get("domain") and skip != "domain":
        where.append("domain_id is null" if f["domain"] == "none" else "domain_id = :f_domain")
        if f["domain"] != "none":
            args["f_domain"] = f["domain"]
    if f.get("certified") is not None and skip != "certified":
        where.append("certified_by is not null" if f["certified"] else "certified_by is null")
    if f.get("mine") and skip != "mine":
        where.append("owner = :f_mine")
        args["f_mine"] = f["mine"]
    if f.get("modified_since") and skip != "modified":
        where.append("coalesce(updated_at, 0) >= :f_modified")
        args["f_modified"] = f["modified_since"]
    if f.get("hidden"):
        where.append("asset_id not in (select value from json_each(:f_hidden))")
        args["f_hidden"] = json.dumps(sorted(f["hidden"]))
    if f.get("favorite") and skip != "favorite":
        where.append("favorite = 1")
    if f.get("tag") and skip != "tag":
        where.append("exists (select 1 from json_each(base_tags) j where j.value = :f_tag) or exists (select 1 from json_each(extra_tags) j where j.value = :f_tag)")
        args["f_tag"] = f["tag"]
    return where, args


def search(*, q: str, filters: dict[str, Any], sort: str, limit: int, offset: int) -> dict[str, Any]:
    t = now_ms()
    base = {"t30": t - 30 * DAY_MS, "t7": t - 7 * DAY_MS}
    match = _fts_query(q) if q.strip() else None
    if q.strip() and match is None:
        match = '""'
    rank_join = ""
    margs: dict[str, Any] = {}
    if match is not None:
        rank_join = "join (select rowid as rid, bm25(asset_fts, 10, 6, 3, 1, 2) as rank from asset_fts where asset_fts match :match) m on m.rid = v.id"
        margs["match"] = match

    def source(skip: str | None) -> tuple[str, dict[str, Any]]:
        where, fargs = _filters(filters, skip)
        # An object-level wrapper so filters can use the view's computed columns.
        sql = f"select v.* from ({_VIEW}) v {rank_join} " + (f"where {' and '.join(f'({w})' for w in where)}" if where else "")
        return sql, {**base, **margs, **fargs}

    with _connect() as c:
        sql, args = source(None)
        order = {
            "relevance": "rank + (type = 'column') * 3 asc, (q30 + opens_total + own_opens) desc, name, asset_id" if match is not None else "(q30 + opens_total + own_opens) desc, name, asset_id",
            "popular": "(q30 + opens_total + own_opens) desc, name, asset_id",
            "recent": "coalesce(updated_at, 0) desc, name, asset_id",
            "name": "name collate nocase asc, asset_id",
        }[sort]
        if match is not None:
            sql = sql.replace("select v.* from", "select v.*, m.rank as rank from", 1)
        total = c.execute(f"select count(*) from ({sql})", args).fetchone()[0]
        rows = c.execute(f"select * from ({sql}) order by {order} limit :lim offset :off", {**args, "lim": limit, "off": offset}).fetchall()
        facets: dict[str, Any] = {}
        for key, col in (("types", "type"), ("schemas", "schema"), ("owners", "owner"), ("domains", "domain_id")):
            fsql, fargs = source({"types": "type", "schemas": "schema", "owners": "owner", "domains": "domain"}[key])
            facets[key] = [{"value": r[0], "count": r[1]} for r in c.execute(
                f"select {col}, count(*) from ({fsql}) where {col} is not null group by {col} order by count(*) desc, {col}", fargs)]
        fsql, fargs = source("certified")
        cert = c.execute(f"select sum(certified_by is not null), sum(certified_by is null) from ({fsql})", fargs).fetchone()
        facets["certified"] = {"yes": cert[0] or 0, "no": cert[1] or 0}
        fsql, fargs = source("tag")
        tag_counts: dict[str, int] = {}
        for r in c.execute(f"select base_tags, extra_tags from ({fsql})", fargs):
            for tg in set(json.loads(r[0])) | set(json.loads(r[1] or "[]")):
                if tg:
                    tag_counts[tg] = tag_counts.get(tg, 0) + 1
        facets["tags"] = [{"value": k, "count": v} for k, v in sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    return {"items": [_decorate(r) for r in rows], "total": total, "facets": facets}


def get_asset(asset_id: str, hidden: Collection[str] = ()) -> dict[str, Any] | None:
    """The asset, or None when it is not indexed or is in `hidden` (ids the caller may not see, see `routers/discover.py::_hidden`)."""
    if asset_id in hidden:
        return None
    t = now_ms()
    with _connect() as c:
        r = c.execute(f"select * from ({_VIEW}) where asset_id = :a", {"t30": t - 30 * DAY_MS, "t7": t - 7 * DAY_MS, "a": asset_id}).fetchone()
    return _decorate(r) if r else None


def list_assets(types: tuple[str, ...], parent: str | None = None, hidden: Collection[str] = ()) -> list[dict[str, Any]]:
    t = now_ms()
    where = f"type in ({','.join('?' * len(types))})"
    args: list[Any] = list(types)
    if parent is not None:
        where += " and parent = ?"
        args.append(parent)
    if hidden:
        where += " and asset_id not in (select value from json_each(?))"
        args.append(json.dumps(sorted(hidden)))
    sql = f"select * from ({_VIEW}) where {where} order by name collate nocase"
    with _connect() as c:
        rows = c.execute(sql.replace(":t30", str(t - 30 * DAY_MS)).replace(":t7", str(t - 7 * DAY_MS)), args).fetchall()
    return [_decorate(r) for r in rows]


def guarded_assets(types: tuple[str, ...]) -> list[str]:
    """The id of every asset of these types: the kinds that have access lists, for the caller's visibility check."""
    with _connect() as c:
        return [r[0] for r in c.execute(f"select asset_id from assets where type in ({','.join('?' * len(types))})", types)]


def table_assets() -> list[tuple[str, str, str]]:
    """(asset id, type, lower-cased fqn) of every table, view and dbt model: what the caller's table grants decide for."""
    with _connect() as c:
        return [(r[0], r[1], r[2]) for r in c.execute("select asset_id, type, lower(fqn) from assets where type in ('table', 'view', 'dbt_model')")]


def columns_of(tables: Collection[str]) -> list[tuple[str, str, str]]:
    """(asset id, lower-cased table fqn, column name) of every column asset of these tables (lower-cased fqns)."""
    with _connect() as c:
        return [(r[0], r[1], r[2]) for r in c.execute(
            "select asset_id, lower(parent), name from assets where type = 'column' and lower(parent) in (select value from json_each(?))",
            (json.dumps(sorted(tables)),))]


def related(asset: dict[str, Any], limit: int = 8, hidden: Collection[str] = ()) -> list[dict[str, Any]]:
    """Assets whose text mentions this asset's name (queries, notebooks, dashboards that read a table)."""
    words = re.findall(r"[^\W_]+", asset["name"].lower())
    if not words or asset["type"] == "column":
        return []
    phrase = '"' + " ".join(words) + '"'
    with _connect() as c:
        ids = [r[0] for r in c.execute(
            "select a.asset_id from asset_fts f join assets a on a.id = f.rowid where asset_fts match ? and a.asset_id != ? "
            "and a.type not in ('column') and a.asset_id not in (select value from json_each(?)) order by bm25(asset_fts, 10, 6, 3, 1, 2) limit ?",
            (phrase, asset["asset_id"], json.dumps(sorted(hidden)), limit))]
    out = [get_asset(i) for i in ids]
    return [a for a in out if a]


def usage_for(asset_id: str) -> dict[str, Any]:
    t = now_ms()
    with _connect() as c:
        r = c.execute("select count(*), count(distinct user), max(ts) from usage where asset_id = ?", (asset_id,)).fetchone()
        r30 = c.execute("select count(*) from usage where asset_id = ? and ts >= ?", (asset_id, t - 30 * DAY_MS)).fetchone()[0]
        daily = c.execute(
            "select strftime('%Y-%m-%d', ts / 1000, 'unixepoch') as day, count(*) as n from usage where asset_id = ? and ts >= ? group by day order by day",
            (asset_id, t - 14 * DAY_MS)).fetchall()
        users = c.execute("select user, count(*) as n from usage where asset_id = ? group by user order by n desc limit 5", (asset_id,)).fetchall()
    return {"queries_total": r[0], "users": r[1], "last_queried": r[2], "queries_30d": r30,
            "daily": [{"day": d["day"], "count": d["n"]} for d in daily], "top_users": [{"user": u["user"], "count": u["n"]} for u in users]}


def record_open(asset_id: str) -> None:
    with _connect() as c:
        c.execute("insert into opens (asset_id, ts) values (?, ?)", (asset_id, now_ms()))


# ---------------------------------------------------------------- domains

def _domain(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["technical_contacts"] = json.loads(d["technical_contacts"])
    d["business_contacts"] = json.loads(d["business_contacts"])
    return d


def list_domains(hidden: Collection[str] = ()) -> list[dict[str, Any]]:
    """Every domain with the number of assets in it that are not in `hidden`."""
    with _connect() as c:
        rows = c.execute(
            "select d.*, (select count(*) from assignments a join assets s on s.asset_id = a.asset_id where a.domain_id = d.id "
            "and a.asset_id not in (select value from json_each(?))) as asset_count from domains d order by lower(d.name), d.id",
            (json.dumps(sorted(hidden)),)).fetchall()
    return [_domain(r) for r in rows]


def create_domain(fields: dict[str, Any], actor: str) -> dict[str, Any]:
    name = fields["name"].strip()
    if not name:
        raise ValueError("name is required")
    did = uuid.uuid4().hex[:10]
    try:
        with _connect() as c:
            c.execute(
                "insert into domains (id, name, description, color, created_by, created_at, subtitle, icon, tag, technical_contacts, business_contacts) "
                "values (?,?,?,?,?,?,?,?,?,?,?)",
                (did, name, fields["description"].strip(), fields["color"], actor, now_ms(), fields["subtitle"].strip(), fields["icon"],
                 fields.get("tag") or None, json.dumps(fields["technical_contacts"]), json.dumps(fields["business_contacts"])))
    except sqlite3.IntegrityError:
        raise FileExistsError(f"A domain named {name} already exists")
    return get_domain(did)  # type: ignore[return-value]


def get_domain(domain_id: str, hidden: Collection[str] = ()) -> dict[str, Any] | None:
    return next((d for d in list_domains(hidden) if d["id"] == domain_id), None)


def update_domain(domain_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    sets, args = [], []
    for k in ("name", "description", "color", "subtitle", "icon", "technical_contacts", "business_contacts"):
        if k in fields and fields[k] is not None:
            v = fields[k]
            if isinstance(v, str):
                v = v.strip()
            if k == "name" and not v:
                raise ValueError("name is required")
            if k in ("technical_contacts", "business_contacts"):
                v = json.dumps(v)
            sets.append(f"{k} = ?")
            args.append(v)
    try:
        with _connect() as c:
            if sets:
                cur = c.execute(f"update domains set {', '.join(sets)} where id = ?", [*args, domain_id])
                if cur.rowcount == 0:
                    raise LookupError("domain not found")
            elif c.execute("select 1 from domains where id = ?", (domain_id,)).fetchone() is None:
                raise LookupError("domain not found")
    except sqlite3.IntegrityError:
        raise FileExistsError("A domain with that name already exists")
    return get_domain(domain_id)  # type: ignore[return-value]


def delete_domain(domain_id: str) -> None:
    with _connect() as c:
        if c.execute("delete from domains where id = ?", (domain_id,)).rowcount == 0:
            raise LookupError("domain not found")


def assign_domain(asset_ids: list[str], domain_id: str | None) -> None:
    with _connect() as c:
        if domain_id is not None and c.execute("select 1 from domains where id = ?", (domain_id,)).fetchone() is None:
            raise LookupError("domain not found")
        for a in asset_ids:
            if domain_id is None:
                c.execute("delete from assignments where asset_id = ?", (a,))
            else:
                c.execute("insert into assignments (asset_id, domain_id) values (?, ?) on conflict (asset_id) do update set domain_id = excluded.domain_id", (a, domain_id))


# ---------------------------------------------------------------- certification and tags

def certify(asset_id: str, actor: str, note: str) -> None:
    t = now_ms()
    with _connect() as c:
        c.execute("insert into certifications (asset_id, certified_by, note, certified_at) values (?,?,?,?) "
                  "on conflict (asset_id) do update set certified_by = excluded.certified_by, note = excluded.note, certified_at = excluded.certified_at",
                  (asset_id, actor, note.strip(), t))
        c.execute("insert into certification_log (asset_id, action, actor, note, ts) values (?, 'certified', ?, ?, ?)", (asset_id, actor, note.strip(), t))


def uncertify(asset_id: str, actor: str, note: str) -> bool:
    with _connect() as c:
        if c.execute("delete from certifications where asset_id = ?", (asset_id,)).rowcount == 0:
            return False
        c.execute("insert into certification_log (asset_id, action, actor, note, ts) values (?, 'uncertified', ?, ?, ?)", (asset_id, actor, note.strip(), now_ms()))
    return True


def certification_log(asset_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        return [dict(r) for r in c.execute("select action, actor, note, ts from certification_log where asset_id = ? order by ts desc, id desc", (asset_id,))]


def set_extra_tags(asset_id: str, tags: list[str]) -> None:
    with _connect() as c:
        c.execute("delete from extra_tags where asset_id = ?", (asset_id,))
        c.executemany("insert or ignore into extra_tags (asset_id, tag) values (?, ?)", [(asset_id, t) for t in tags])


# ---------------------------------------------------------------- favorites

def set_favorite(asset_id: str, username: str, on: bool) -> None:
    with _connect() as c:
        if on:
            c.execute("insert or ignore into favorites (asset_id, username, added_at) values (?, ?, ?)", (asset_id, username, now_ms()))
        else:
            c.execute("delete from favorites where asset_id = ? and username = ?", (asset_id, username))


def match_any(words: list[str], limit: int, hidden: Collection[str] = ()) -> list[dict[str, Any]]:
    """Assets (never columns) whose name, path, description, body or tags start with any of `words`, best match first."""
    terms = [w for word in words for w in re.findall(r"[^\W_]+", word.lower())]
    if not terms:
        return []
    query = " OR ".join(f'"{w}"*' for w in terms)
    with _connect() as c:
        ids = [r[0] for r in c.execute(
            "select a.asset_id from asset_fts f join assets a on a.id = f.rowid where asset_fts match ? and a.type != 'column' "
            "and a.asset_id not in (select value from json_each(?)) order by bm25(asset_fts, 10, 6, 3, 1, 2) limit ?",
            (query, json.dumps(sorted(hidden)), limit))]
    return [a for a in (get_asset(i) for i in ids) if a]
