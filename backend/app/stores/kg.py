# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Knowledge graph store (SQLite, data_dir("kg") / "kg.sqlite").

Persists the property graph that `app/kg/build.py` derives from the workspace's own stores (nodes, typed edges and column lineage), the build
history, and the business glossary (terms, links to assets, dismissed suggestions). Glossary rows are user data; the graph tables are derived
and rewritten per source: a build replaces only the rows of the sources it read successfully (`source` column), so a source that failed this
time (MLflow not running, a broken manifest) keeps what the previous build found.

The glossary is mirrored into the graph (term nodes, `documented_by` and `child_of` edges, source `glossary`) by `sync_glossary`, which every
glossary change calls, so the graph never waits for the next build to show a new term.
"""
import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from app.paths import data_dir

DB_PATH = data_dir("kg") / "kg.sqlite"
GLOSSARY_SOURCE = "glossary"
STATUSES = ("draft", "approved")

_SCHEMA = """
create table if not exists nodes (
    id text primary key,
    kind text not null,
    name text not null,
    fqn text,
    owner text,
    description text not null default '',
    href text,
    updated_at integer,
    source text not null,
    props text not null default '{}'
);
create index if not exists nodes_kind on nodes (kind);
create index if not exists nodes_source on nodes (source);
create table if not exists edges (
    source text not null,
    target text not null,
    kind text not null,
    weight real not null default 1,
    last_activity integer,
    origin text not null,
    props text not null default '{}',
    primary key (source, target, kind)
);
create index if not exists edges_target on edges (target);
create index if not exists edges_origin on edges (origin);
create table if not exists builds (
    id integer primary key autoincrement,
    started_at integer not null,
    finished_at integer,
    trigger text not null,
    actor text not null,
    status text not null,
    added integer not null default 0,
    updated integer not null default 0,
    removed integer not null default 0,
    nodes integer not null default 0,
    edges integer not null default 0,
    errors text not null default '[]',
    sources text not null default '{}'
);
create table if not exists meta (key text primary key, value text not null);
create table if not exists terms (
    id text primary key,
    name text not null unique collate nocase,
    definition text not null default '',
    synonyms text not null default '[]',
    owner text not null default '',
    status text not null default 'draft',
    parent_id text references terms(id) on delete set null,
    created_by text not null,
    created_at integer not null,
    updated_by text not null,
    updated_at integer not null,
    approved_by text,
    approved_at integer
);
create table if not exists term_links (
    term_id text not null references terms(id) on delete cascade,
    asset_id text not null,
    linked_by text not null,
    linked_at integer not null,
    primary key (term_id, asset_id)
);
create index if not exists term_links_asset on term_links (asset_id);
create table if not exists term_dismissed (
    term_id text not null references terms(id) on delete cascade,
    asset_id text not null,
    primary key (term_id, asset_id)
);
"""

_init_lock = threading.Lock()
_initialized = False
_write_lock = threading.RLock()


class GlossaryError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def now_ms() -> int:
    return int(time.time() * 1000)


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("pragma foreign_keys = on")
        if not _initialized:
            with _init_lock:
                if not _initialized:
                    conn.execute("pragma journal_mode = wal")
                    conn.executescript(_SCHEMA)
                    _initialized = True
        yield conn
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------- meta and builds

def get_meta(key: str) -> str | None:
    with _connect() as c:
        r = c.execute("select value from meta where key = ?", (key,)).fetchone()
    return r[0] if r else None


def set_meta(key: str, value: str) -> None:
    with _write_lock, _connect() as c:
        c.execute("insert into meta (key, value) values (?, ?) on conflict(key) do update set value = excluded.value", (key, value))


def generation() -> int:
    """Bumped by every change to the graph; readers key their caches on it."""
    return int(get_meta("generation") or 0)


def _bump(c: sqlite3.Connection) -> None:
    c.execute("insert into meta (key, value) values ('generation', '1') on conflict(key) do update set value = cast(value as integer) + 1")


def start_build(trigger: str, actor: str) -> int:
    with _connect() as c:
        return c.execute("insert into builds (started_at, trigger, actor, status) values (?, ?, ?, 'running')", (now_ms(), trigger, actor)).lastrowid or 0


def finish_build(build_id: int, *, status: str, added: int, updated: int, removed: int, errors: list[str], sources: dict[str, Any]) -> None:
    with _connect() as c:
        counts = c.execute("select (select count(*) from nodes), (select count(*) from edges)").fetchone()
        c.execute("update builds set finished_at = ?, status = ?, added = ?, updated = ?, removed = ?, nodes = ?, edges = ?, errors = ?, sources = ? where id = ?",
                  (now_ms(), status, added, updated, removed, counts[0], counts[1], json.dumps(errors), json.dumps(sources), build_id))


def _build(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["errors"] = json.loads(d["errors"])
    d["sources"] = json.loads(d["sources"])
    return d


def last_build() -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from builds order by id desc limit 1").fetchone()
    return _build(r) if r else None


def fail_stale_builds() -> None:
    """A build left `running` by a process that died."""
    with _connect() as c:
        c.execute("update builds set status = 'failed', finished_at = ?, errors = ? where status = 'running'", (now_ms(), json.dumps(["Interrupted by a restart"])))


# ---------------------------------------------------------------- graph rows

def _node(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["props"] = json.loads(d["props"])
    return d


def _edge(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["props"] = json.loads(d["props"])
    return d


def all_nodes() -> list[dict[str, Any]]:
    with _connect() as c:
        return [_node(r) for r in c.execute("select * from nodes")]


def all_edges() -> list[dict[str, Any]]:
    with _connect() as c:
        return [_edge(r) for r in c.execute("select * from edges")]


def get_node(node_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from nodes where id = ?", (node_id,)).fetchone()
    return _node(r) if r else None


def _same(a: dict[str, Any], b: dict[str, Any], keys: tuple[str, ...]) -> bool:
    return all(a.get(k) == b.get(k) for k in keys)


_NODE_KEYS = ("kind", "name", "fqn", "owner", "description", "href", "updated_at", "source", "props")
_EDGE_KEYS = ("weight", "last_activity", "origin", "props")


def replace_sources(sources: set[str], nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> dict[str, int]:
    """Make the rows of `sources` equal the given ones, writing only what changed. Returns {"added", "updated", "removed"} node and edge totals."""
    added = updated = removed = 0
    with _write_lock, _connect() as c:
        have_nodes = {r["id"]: _node(r) for r in c.execute(f"select * from nodes where source in ({','.join('?' * len(sources))})", tuple(sources))}
        want = {n["id"]: n for n in nodes}
        for nid, n in want.items():
            old = have_nodes.get(nid)
            if old is None:
                other = c.execute("select source from nodes where id = ?", (nid,)).fetchone()
                if other is not None:  # an id another source already owns keeps its owner
                    continue
                added += 1
            elif _same(old, n, _NODE_KEYS):
                continue
            else:
                updated += 1
            c.execute("insert into nodes (id, kind, name, fqn, owner, description, href, updated_at, source, props) values (?,?,?,?,?,?,?,?,?,?) "
                      "on conflict(id) do update set kind=excluded.kind, name=excluded.name, fqn=excluded.fqn, owner=excluded.owner, description=excluded.description, "
                      "href=excluded.href, updated_at=excluded.updated_at, source=excluded.source, props=excluded.props",
                      (nid, n["kind"], n["name"], n.get("fqn"), n.get("owner"), n.get("description", ""), n.get("href"), n.get("updated_at"), n["source"],
                       json.dumps(n.get("props") or {}, sort_keys=True, default=str)))
        gone = [nid for nid in have_nodes if nid not in want]
        for nid in gone:
            c.execute("delete from nodes where id = ?", (nid,))
        removed += len(gone)

        have_edges = {(r["source"], r["target"], r["kind"]): _edge(r) for r in c.execute(f"select * from edges where origin in ({','.join('?' * len(sources))})", tuple(sources))}
        want_edges = {(e["source"], e["target"], e["kind"]): e for e in edges}
        for key, e in want_edges.items():
            old = have_edges.get(key)
            if old is not None and _same(old, e | {"props": e.get("props") or {}}, _EDGE_KEYS):
                continue
            added, updated = (added + 1, updated) if old is None else (added, updated + 1)
            c.execute("insert into edges (source, target, kind, weight, last_activity, origin, props) values (?,?,?,?,?,?,?) "
                      "on conflict(source, target, kind) do update set weight=excluded.weight, last_activity=excluded.last_activity, origin=excluded.origin, props=excluded.props",
                      (*key, e.get("weight", 1.0), e.get("last_activity"), e["origin"], json.dumps(e.get("props") or {}, sort_keys=True, default=str)))
        stale = [k for k in have_edges if k not in want_edges]
        for k in stale:
            c.execute("delete from edges where source = ? and target = ? and kind = ?", k)
        removed += len(stale)
        # Edges whose endpoint no longer exists.
        orphan = c.execute("delete from edges where source not in (select id from nodes) or target not in (select id from nodes)").rowcount
        removed += orphan

        if added or updated or removed:
            _bump(c)
    return {"added": added, "updated": updated, "removed": removed}


def put_nodes(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> None:
    """Add rows that are missing, leave existing ones alone (a column node a term was linked to before the next build would have created it)."""
    with _write_lock, _connect() as c:
        changed = 0
        for n in nodes:
            changed += c.execute("insert or ignore into nodes (id, kind, name, fqn, owner, description, href, updated_at, source, props) values (?,?,?,?,?,?,?,?,?,?)",
                                 (n["id"], n["kind"], n["name"], n.get("fqn"), n.get("owner"), n.get("description", ""), n.get("href"), n.get("updated_at"), n["source"],
                                  json.dumps(n.get("props") or {}, sort_keys=True, default=str))).rowcount
        for e in edges:
            changed += c.execute("insert or ignore into edges (source, target, kind, weight, last_activity, origin, props) values (?,?,?,?,?,?,?)",
                                 (e["source"], e["target"], e["kind"], e.get("weight", 1.0), e.get("last_activity"), e["origin"], json.dumps(e.get("props") or {}, sort_keys=True))).rowcount
        if changed:
            _bump(c)


# ---------------------------------------------------------------- glossary

def _term(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["synonyms"] = json.loads(d["synonyms"])
    return d


def list_terms() -> list[dict[str, Any]]:
    with _connect() as c:
        terms = [_term(r) for r in c.execute("select * from terms order by name collate nocase")]
        counts = dict(c.execute("select term_id, count(*) from term_links group by term_id").fetchall())
    for t in terms:
        t["asset_count"] = counts.get(t["id"], 0)
    return terms


def get_term(term_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from terms where id = ?", (term_id,)).fetchone()
        links = [dict(x) for x in c.execute("select asset_id, linked_by, linked_at from term_links where term_id = ? order by asset_id", (term_id,))]
    if not r:
        return None
    t = _term(r)
    t["links"] = links
    t["asset_count"] = len(links)
    return t


def _clean_synonyms(values: list[str], name: str) -> list[str]:
    seen: dict[str, str] = {}
    for v in values:
        v = v.strip()
        if v and v.lower() != name.lower():
            seen.setdefault(v.lower(), v)
    return list(seen.values())


def _check_parent(c: sqlite3.Connection, term_id: str | None, parent_id: str | None) -> None:
    if parent_id is None:
        return
    if c.execute("select 1 from terms where id = ?", (parent_id,)).fetchone() is None:
        raise GlossaryError("The parent term does not exist", 404)
    cur: str | None = parent_id
    while cur:
        if cur == term_id:
            raise GlossaryError("A term cannot be its own ancestor")
        row = c.execute("select parent_id from terms where id = ?", (cur,)).fetchone()
        cur = row[0] if row else None


def create_term(*, name: str, definition: str, synonyms: list[str], owner: str, status: str, parent_id: str | None, actor: str) -> dict[str, Any]:
    name = name.strip()
    if not name:
        raise GlossaryError("A term needs a name")
    if status not in STATUSES:
        raise GlossaryError(f"status must be one of {', '.join(STATUSES)}")
    term_id, t = uuid.uuid4().hex[:12], now_ms()
    with _write_lock, _connect() as c:
        if c.execute("select 1 from terms where name = ? collate nocase", (name,)).fetchone():
            raise GlossaryError(f"A term named {name} already exists", 409)
        _check_parent(c, None, parent_id)
        c.execute("insert into terms (id, name, definition, synonyms, owner, status, parent_id, created_by, created_at, updated_by, updated_at, approved_by, approved_at) "
                  "values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (term_id, name, definition.strip(), json.dumps(_clean_synonyms(synonyms, name)), owner.strip(), status, parent_id, actor, t, actor, t,
                   actor if status == "approved" else None, t if status == "approved" else None))
    sync_glossary()
    return get_term(term_id) or {}


def update_term(term_id: str, fields: dict[str, Any], actor: str) -> dict[str, Any]:
    with _write_lock, _connect() as c:
        cur = c.execute("select * from terms where id = ?", (term_id,)).fetchone()
        if cur is None:
            raise GlossaryError("Term not found", 404)
        new = dict(cur)
        for k in ("name", "definition", "owner", "status"):
            if fields.get(k) is not None:
                new[k] = fields[k].strip()
        if "parent_id" in fields:
            new["parent_id"] = fields["parent_id"] or None
        name = new["name"]
        if not name:
            raise GlossaryError("A term needs a name")
        if new["status"] not in STATUSES:
            raise GlossaryError(f"status must be one of {', '.join(STATUSES)}")
        if "name" in fields and c.execute("select 1 from terms where name = ? collate nocase and id != ?", (name, term_id)).fetchone():
            raise GlossaryError(f"A term named {name} already exists", 409)
        _check_parent(c, term_id, new["parent_id"])
        synonyms = _clean_synonyms(fields["synonyms"], name) if fields.get("synonyms") is not None else json.loads(cur["synonyms"])
        t = now_ms()
        approved_by, approved_at = cur["approved_by"], cur["approved_at"]
        if new["status"] == "approved" and cur["status"] != "approved":
            approved_by, approved_at = actor, t
        if new["status"] == "draft":
            approved_by = approved_at = None
        c.execute("update terms set name=?, definition=?, synonyms=?, owner=?, status=?, parent_id=?, updated_by=?, updated_at=?, approved_by=?, approved_at=? where id=?",
                  (name, new["definition"], json.dumps(synonyms), new["owner"], new["status"], new["parent_id"], actor, t, approved_by, approved_at, term_id))
    sync_glossary()
    return get_term(term_id) or {}


def delete_term(term_id: str) -> bool:
    with _write_lock, _connect() as c:
        done = c.execute("delete from terms where id = ?", (term_id,)).rowcount > 0
    if done:
        sync_glossary()
    return done


def link_term(term_id: str, asset_ids: list[str], actor: str) -> int:
    added = 0
    with _write_lock, _connect() as c:
        if c.execute("select 1 from terms where id = ?", (term_id,)).fetchone() is None:
            raise GlossaryError("Term not found", 404)
        for a in asset_ids:
            added += c.execute("insert or ignore into term_links (term_id, asset_id, linked_by, linked_at) values (?,?,?,?)", (term_id, a, actor, now_ms())).rowcount
            c.execute("delete from term_dismissed where term_id = ? and asset_id = ?", (term_id, a))
    sync_glossary()
    return added


def unlink_term(term_id: str, asset_id: str) -> bool:
    with _write_lock, _connect() as c:
        done = c.execute("delete from term_links where term_id = ? and asset_id = ?", (term_id, asset_id)).rowcount > 0
    if done:
        sync_glossary()
    return done


def forget_assets(fqn: str) -> int:
    """A table or view was dropped (or everything under a dropped schema or catalog): its glossary links and dismissed suggestions go with it. Returns the links removed."""
    from app.stores import catalog as catalog_store  # local: the catalog store is not needed until an object is dropped

    where, args = catalog_store.asset_id_filter(fqn)
    with _write_lock, _connect() as c:
        removed = c.execute(f"delete from term_links where {where}", args).rowcount
        c.execute(f"delete from term_dismissed where {where}", args)
    if removed:
        sync_glossary()
    return removed


def dismiss_suggestion(term_id: str, asset_id: str) -> None:
    with _write_lock, _connect() as c:
        c.execute("insert or ignore into term_dismissed (term_id, asset_id) values (?, ?)", (term_id, asset_id))


def dismissed() -> set[tuple[str, str]]:
    with _connect() as c:
        return {(r[0], r[1]) for r in c.execute("select term_id, asset_id from term_dismissed")}


def all_links() -> list[dict[str, Any]]:
    with _connect() as c:
        return [dict(r) for r in c.execute("select term_id, asset_id, linked_by, linked_at from term_links")]


def terms_for_asset(asset_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute("select t.* from terms t join term_links l on l.term_id = t.id where l.asset_id = ? order by t.name collate nocase", (asset_id,)).fetchall()
    return [_term(r) for r in rows]


def sync_glossary() -> None:
    """Mirror the glossary into the graph: one `term` node per term, `documented_by` from each linked asset, `child_of` to the parent term."""
    with _connect() as c:
        terms = [_term(r) for r in c.execute("select * from terms")]
        links = [dict(r) for r in c.execute("select * from term_links")]
        known = {r[0] for r in c.execute("select id from nodes")}
    nodes = [{"id": f"term:{t['id']}", "kind": "term", "name": t["name"], "fqn": None, "owner": t["owner"] or None, "description": t["definition"],
              "href": f"/graph?tab=glossary&term={t['id']}", "updated_at": t["updated_at"], "source": GLOSSARY_SOURCE,
              "props": {"status": t["status"], "synonyms": t["synonyms"], "parent_id": t["parent_id"], "term_id": t["id"]}} for t in terms]
    edges = [{"source": link["asset_id"], "target": f"term:{link['term_id']}", "kind": "documented_by", "weight": 1.0, "last_activity": link["linked_at"],
              "origin": GLOSSARY_SOURCE, "props": {"by": link["linked_by"]}} for link in links if link["asset_id"] in known]
    edges += [{"source": f"term:{t['id']}", "target": f"term:{t['parent_id']}", "kind": "child_of", "weight": 1.0, "last_activity": None, "origin": GLOSSARY_SOURCE,
               "props": {}} for t in terms if t["parent_id"]]
    replace_sources({GLOSSARY_SOURCE}, nodes, edges)
