# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQLite persistence for git folders (data_dir('git', 'git.sqlite')): credentials, repositories, notebook links, file links,
push triggers and the webhook delivery log. Secrets are Fernet-encrypted by `app.git.vault`; this module stores and
returns the ciphertext only, decrypting happens in `app.git.credentials`.
"""
import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from app.paths import data_dir

# Credential and repository names are unique per person: two people each clone the same repository into their own Git folder, and each keeps
# their own credential names (Databricks Git folders and credentials are per user). `_per_owner_names` upgrades databases that still
# carry the older workspace-wide `unique` on `name`.
_TABLES: dict[str, tuple[str, str]] = {
    "credentials": ("id,name,provider,auth_type,username,host,known_host,secret,shared,owner,created_at,updated_at", """(
    id text primary key,
    name text not null,
    provider text not null,
    auth_type text not null,
    username text not null default '',
    host text not null default '',
    known_host text not null default '',
    secret text not null,
    shared integer not null default 0,
    owner text not null,
    created_at integer not null,
    updated_at integer not null
)"""),
    "repos": ("id,name,url,credential_id,default_branch,folder_id,webhook_secret,owner,created_at,last_fetch_at", """(
    id text primary key,
    name text not null,
    url text not null,
    credential_id text,
    default_branch text not null default '',
    folder_id text,
    webhook_secret text not null,
    owner text not null,
    created_at integer not null,
    last_fetch_at integer
)"""),
}
_SCHEMA = "".join(f"create table if not exists {t} {ddl};\n" for t, (_cols, ddl) in _TABLES.items()) + """
create table if not exists notebook_links (
    node_id text primary key,
    repo_id text not null,
    path text not null,
    format text not null,
    hash text not null,
    unique (repo_id, path)
);
create table if not exists file_links (
    node_id text primary key,
    repo_id text not null,
    path text not null,
    sha256 text not null,
    size integer not null,
    mtime_ns integer not null,
    unique (repo_id, path)
);
create table if not exists triggers (
    id integer primary key autoincrement,
    repo_id text not null,
    job_id integer not null,
    branches text not null default '[]',
    enabled integer not null default 1,
    created_at integer not null,
    unique (repo_id, job_id)
);
create table if not exists webhook_seen (
    repo_id text not null,
    key text not null,
    seen_at integer not null,
    primary key (repo_id, key)
);
create table if not exists deliveries (
    id integer primary key autoincrement,
    repo_id text not null,
    provider text not null,
    delivery_id text,
    received_at integer not null,
    event text,
    branch text,
    sha text,
    pusher text,
    outcome text not null,
    detail text,
    runs text not null default '[]'
);
create index if not exists deliveries_repo on deliveries(repo_id, id desc);
"""

SEEN_TTL_MS = 7 * 24 * 3600 * 1000
MAX_DELIVERIES = 500

_lock = threading.Lock()
_ready = False


class GitStoreError(Exception):
    status = 400


class NotFound(GitStoreError):
    status = 404


class Conflict(GitStoreError):
    status = 409


def now_ms() -> int:
    return int(time.time() * 1000)


def _per_owner_names(conn: sqlite3.Connection) -> None:
    """Replace the workspace-wide `unique` on `name` of an older database by uniqueness per owner (the table is rebuilt once, rows unchanged)."""
    conn.execute("begin immediate")
    for table, (cols, ddl) in _TABLES.items():
        if any(ix[3] == "u" for ix in conn.execute(f"pragma index_list({table})")):
            conn.execute(f"alter table {table} rename to {table}_old")
            conn.execute(f"create table {table} {ddl}")
            conn.execute(f"insert into {table} ({cols}) select {cols} from {table}_old")
            conn.execute(f"drop table {table}_old")
        conn.execute(f"create unique index if not exists {table}_owner_name on {table}(owner, name)")
    conn.commit()


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    global _ready
    conn = sqlite3.connect(data_dir("git") / "git.sqlite", timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if not _ready:
            with _lock:
                if not _ready:
                    conn.execute("pragma journal_mode=wal")
                    conn.executescript(_SCHEMA)
                    if not any(col[1] == "shared" for col in conn.execute("pragma table_info(credentials)")):
                        conn.execute("alter table credentials add column shared integer not null default 0")
                    _per_owner_names(conn)
                    _ready = True
        yield conn
        conn.commit()
    finally:
        conn.close()


def _uid() -> str:
    return uuid.uuid4().hex[:12]


# ---------------------------------------------------------------- credentials

def list_credentials() -> list[dict[str, Any]]:
    with _db() as c:
        return [dict(r) for r in c.execute("select * from credentials order by name collate nocase, id")]


def get_credential(cid: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from credentials where id=?", (cid,)).fetchone()
    if r is None:
        raise NotFound("Credential not found")
    return dict(r)


def create_credential(name: str, provider: str, auth_type: str, username: str, host: str, known_host: str, secret: str, owner: str, shared: bool = False) -> dict[str, Any]:
    cid, now = _uid(), now_ms()
    try:
        with _db() as c:
            c.execute("insert into credentials (id,name,provider,auth_type,username,host,known_host,secret,shared,owner,created_at,updated_at) "
                      "values (?,?,?,?,?,?,?,?,?,?,?,?)", (cid, name, provider, auth_type, username, host, known_host, secret, int(shared), owner, now, now))
    except sqlite3.IntegrityError as e:
        raise Conflict(f"A credential named {name!r} already exists") from e
    return get_credential(cid)


def update_credential(cid: str, **fields: Any) -> dict[str, Any]:
    get_credential(cid)
    if fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        try:
            with _db() as c:
                c.execute(f"update credentials set {sets}, updated_at=? where id=?", (*fields.values(), now_ms(), cid))
        except sqlite3.IntegrityError as e:
            raise Conflict("A credential with this name already exists") from e
    return get_credential(cid)


def delete_credential(cid: str) -> None:
    with _db() as c:
        used = c.execute("select name from repos where credential_id=?", (cid,)).fetchall()
        if used:
            raise Conflict(f"Credential is used by repository {used[0]['name']!r}; change or remove that repository first")
        c.execute("delete from credentials where id=?", (cid,))


# ---------------------------------------------------------------- repositories

def list_repos() -> list[dict[str, Any]]:
    with _db() as c:
        return [dict(r) for r in c.execute("select * from repos order by name collate nocase, id")]


def get_repo(rid: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from repos where id=?", (rid,)).fetchone()
    if r is None:
        raise NotFound("Repository not found")
    return dict(r)


def new_repo_id() -> str:
    return _uid()


def create_repo(rid: str, name: str, url: str, credential_id: str | None, default_branch: str, folder_id: str | None,
                webhook_secret: str, owner: str) -> dict[str, Any]:
    try:
        with _db() as c:
            c.execute("insert into repos (id,name,url,credential_id,default_branch,folder_id,webhook_secret,owner,created_at) values (?,?,?,?,?,?,?,?,?)",
                      (rid, name, url, credential_id, default_branch, folder_id, webhook_secret, owner, now_ms()))
    except sqlite3.IntegrityError as e:
        raise Conflict(f"A repository named {name!r} already exists") from e
    return get_repo(rid)


def update_repo(rid: str, **fields: Any) -> dict[str, Any]:
    get_repo(rid)
    if fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        try:
            with _db() as c:
                c.execute(f"update repos set {sets} where id=?", (*fields.values(), rid))
        except sqlite3.IntegrityError as e:
            raise Conflict("A repository with this name already exists") from e
    return get_repo(rid)


def delete_repo(rid: str) -> None:
    with _db() as c:
        for table in ("notebook_links", "file_links", "triggers", "webhook_seen", "deliveries"):
            c.execute(f"delete from {table} where repo_id=?", (rid,))
        c.execute("delete from repos where id=?", (rid,))


# ---------------------------------------------------------------- notebook links

def link_for_path(repo_id: str, path: str) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from notebook_links where repo_id=? and path=?", (repo_id, path)).fetchone()
    return dict(r) if r else None


def link_for_node(node_id: str) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from notebook_links where node_id=?", (node_id,)).fetchone()
    return dict(r) if r else None


def links_for_repo(repo_id: str) -> list[dict[str, Any]]:
    with _db() as c:
        return [dict(r) for r in c.execute("select * from notebook_links where repo_id=?", (repo_id,))]


def save_link(node_id: str, repo_id: str, path: str, fmt: str, digest: str) -> None:
    with _db() as c:
        c.execute("delete from notebook_links where repo_id=? and path=?", (repo_id, path))
        c.execute("insert or replace into notebook_links (node_id,repo_id,path,format,hash) values (?,?,?,?,?)", (node_id, repo_id, path, fmt, digest))


def delete_link(node_id: str) -> None:
    with _db() as c:
        c.execute("delete from notebook_links where node_id=?", (node_id,))


def set_link_hash(node_id: str, digest: str) -> None:
    with _db() as c:
        c.execute("update notebook_links set hash=? where node_id=?", (digest, node_id))


# ---------------------------------------------------------------- file links (workspace files that mirror files of the working tree)

def file_link_for_node(node_id: str) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from file_links where node_id=?", (node_id,)).fetchone()
    return dict(r) if r else None


def file_links_for_repo(repo_id: str) -> list[dict[str, Any]]:
    with _db() as c:
        return [dict(r) for r in c.execute("select * from file_links where repo_id=?", (repo_id,))]


def save_file_link(node_id: str, repo_id: str, path: str, sha256: str, size: int, mtime_ns: int) -> None:
    with _db() as c:
        c.execute("delete from file_links where repo_id=? and path=? and node_id!=?", (repo_id, path, node_id))
        c.execute("insert or replace into file_links (node_id,repo_id,path,sha256,size,mtime_ns) values (?,?,?,?,?,?)", (node_id, repo_id, path, sha256, size, mtime_ns))


def delete_file_link(node_id: str) -> None:
    with _db() as c:
        c.execute("delete from file_links where node_id=?", (node_id,))


# ---------------------------------------------------------------- push triggers

def _trigger(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["branches"] = json.loads(d["branches"])
    d["enabled"] = bool(d["enabled"])
    return d


def list_triggers(repo_id: str | None = None, job_id: int | None = None) -> list[dict[str, Any]]:
    where, args = [], []
    if repo_id is not None:
        where.append("repo_id=?")
        args.append(repo_id)
    if job_id is not None:
        where.append("job_id=?")
        args.append(job_id)
    with _db() as c:
        rows = c.execute(f"select * from triggers {'where ' + ' and '.join(where) if where else ''} order by id", args).fetchall()
    return [_trigger(r) for r in rows]


def upsert_trigger(repo_id: str, job_id: int, branches: list[str], enabled: bool) -> dict[str, Any]:
    with _db() as c:
        c.execute("insert into triggers (repo_id,job_id,branches,enabled,created_at) values (?,?,?,?,?) "
                  "on conflict(repo_id,job_id) do update set branches=excluded.branches, enabled=excluded.enabled",
                  (repo_id, job_id, json.dumps(branches), int(enabled), now_ms()))
        return _trigger(c.execute("select * from triggers where repo_id=? and job_id=?", (repo_id, job_id)).fetchone())


def delete_trigger(repo_id: str, job_id: int) -> None:
    with _db() as c:
        c.execute("delete from triggers where repo_id=? and job_id=?", (repo_id, job_id))


def delete_job_triggers(job_id: int) -> None:
    with _db() as c:
        c.execute("delete from triggers where job_id=?", (job_id,))


# ---------------------------------------------------------------- webhook deliveries

def mark_seen(repo_id: str, key: str) -> bool:
    """Record a delivery key of a validly signed request. False when it was seen before (a replay)."""
    now = now_ms()
    with _db() as c:
        c.execute("delete from webhook_seen where seen_at < ?", (now - SEEN_TTL_MS,))
        try:
            c.execute("insert into webhook_seen (repo_id,key,seen_at) values (?,?,?)", (repo_id, key, now))
        except sqlite3.IntegrityError:
            return False
    return True


def record_delivery(repo_id: str, provider: str, delivery_id: str | None, event: str | None, branch: str | None, sha: str | None,
                    pusher: str | None, outcome: str, detail: str | None, runs: list[int]) -> int:
    with _db() as c:
        cur = c.execute("insert into deliveries (repo_id,provider,delivery_id,received_at,event,branch,sha,pusher,outcome,detail,runs) values (?,?,?,?,?,?,?,?,?,?,?)",
                        (repo_id, provider, delivery_id, now_ms(), event, branch, sha, pusher, outcome, detail, json.dumps(runs)))
        c.execute("delete from deliveries where repo_id=? and id not in (select id from deliveries where repo_id=? order by id desc limit ?)",
                  (repo_id, repo_id, MAX_DELIVERIES))
        return cur.lastrowid  # type: ignore[return-value]


def list_deliveries(repo_id: str, limit: int, offset: int = 0, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Newest first by id. `after` is a keyset resume clause (app.pagination.sql_after over id)."""
    resume = f" and {after[0]}" if after and after[0] else ""
    with _db() as c:
        rows = c.execute(f"select * from deliveries where repo_id=?{resume} order by id desc limit ? offset ?", (repo_id, *(after[1] if after else ()), limit, offset)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["runs"] = json.loads(d["runs"])
        out.append(d)
    return out
