# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared metastores (SQLite, `control/metastores.sqlite` under app.paths.control_dir(), mode 600).

A metastore is a named Unity Catalog OSS server owned by the account. This file holds the registry (name, region, port, state
directory), which workspace uses which metastore (a workspace has at most one) and the privileges and owners of the objects in each
metastore, so every workspace attached to it sees the same permissions. The proxy (control plane) writes the registry and the
attachments; workspace instances read them (a per-call lookup cached for a moment, see `app.lake.uc_server.target`) and write grants
and owners when a user manages permissions in Catalog.
"""
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.paths import control_dir
from app.stores.account import Conflict, Invalid, NotFound, StoreError, now  # noqa: F401  (StoreError is mapped to HTTP by the control plane)
from app.stores.settings import unseen

NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]{1,62}$")
PORT_LOW, PORT_HIGH = 8300, 8400  # metastore servers get an even port of [8300, 8400) and use the next one too (UC's URL transcoder)
MAX_COMMENT = 500

_SCHEMA = """
create table if not exists metastores (
  id text primary key, name text not null unique, region text not null default 'local', comment text not null default '',
  owner text not null default '', port integer not null unique, created_at text not null, created_by text not null default '');
create table if not exists metastore_attachments (
  env_slug text primary key, metastore_id text not null, attached_at text not null, attached_by text not null default '');
create table if not exists metastore_grants (
  metastore_id text not null, fqn text not null, principal text not null, privilege text not null, granted_at text not null,
  granted_by text not null default '', primary key (metastore_id, fqn, principal, privilege));
create table if not exists metastore_owners (metastore_id text not null, fqn text not null, owner text not null, primary key (metastore_id, fqn));
create table if not exists metastore_flags (metastore_id text not null, key text not null, primary key (metastore_id, key));
"""

_lock = threading.Lock()
_ready: set[Path] = set()


def _path() -> Path:
    return control_dir() / "metastores.sqlite"


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    path = _path()
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        if path not in _ready:
            with _lock:
                if path not in _ready:
                    conn.execute("pragma journal_mode=wal")
                    conn.executescript(_SCHEMA)
                    path.chmod(0o600)
                    _ready.add(path)
        yield conn
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------- registry

def list_metastores() -> list[dict[str, Any]]:
    with _db() as c:
        return [dict(r) for r in c.execute("select * from metastores order by name collate nocase")]


def find(metastore_id: str) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from metastores where id=?", (metastore_id,)).fetchone()
    return dict(r) if r else None


def get(metastore_id: str) -> dict[str, Any]:
    row = find(metastore_id)
    if row is None:
        raise NotFound(f"metastore not found: {metastore_id}")
    return row


def validate_name(name: Any) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name.strip()):
        raise Invalid("a metastore name starts with a letter and uses 2 to 63 letters, digits, underscores or hyphens")
    return name.strip()


def validate_text(value: Any, what: str, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise Invalid(f"{what} must be text of at most {limit} characters")
    if any(unseen(ch) for ch in value):
        raise Invalid(f"{what} cannot contain control or invisible characters")
    return value.strip()


def create(*, name: str, region: str, comment: str, owner: str, created_by: str, free_port: Any) -> dict[str, Any]:
    """Add a registry row. `free_port(taken)` picks a port not in `taken`; it runs under the write lock so two creates never share one."""
    with _db() as c:
        c.execute("begin immediate")
        if c.execute("select 1 from metastores where name = ? collate nocase", (name,)).fetchone():
            raise Conflict(f"a metastore named {name} already exists")
        taken = {r["port"] for r in c.execute("select port from metastores")}
        port = free_port(taken)
        metastore_id = uuid.uuid4().hex[:12]
        c.execute("insert into metastores (id, name, region, comment, owner, port, created_at, created_by) values (?,?,?,?,?,?,?,?)",
                  (metastore_id, name, region, comment, owner, port, now(), created_by))
    return get(metastore_id)


def update(metastore_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    row = get(metastore_id)
    values = {k: row[k] for k in ("name", "region", "comment", "owner")}
    if "name" in patch:
        values["name"] = validate_name(patch["name"])
    for key, limit in (("region", 80), ("comment", MAX_COMMENT), ("owner", 80)):
        if key in patch:
            values[key] = validate_text(patch[key], key, limit)
    if not values["region"]:
        raise Invalid("region cannot be empty")
    with _db() as c:
        if c.execute("select 1 from metastores where name = ? collate nocase and id != ?", (values["name"], metastore_id)).fetchone():
            raise Conflict(f"a metastore named {values['name']} already exists")
        c.execute("update metastores set name=?, region=?, comment=?, owner=? where id=?",
                  (values["name"], values["region"], values["comment"], values["owner"], metastore_id))
    return get(metastore_id)


def delete(metastore_id: str) -> None:
    with _db() as c:
        c.execute("begin immediate")
        if c.execute("select 1 from metastore_attachments where metastore_id=?", (metastore_id,)).fetchone():
            raise Conflict("detach every workspace from this metastore before deleting it")
        c.execute("delete from metastore_grants where metastore_id=?", (metastore_id,))
        c.execute("delete from metastore_owners where metastore_id=?", (metastore_id,))
        c.execute("delete from metastores where id=?", (metastore_id,))


# ---------------------------------------------------------------- attachments

def attachments(metastore_id: str | None = None) -> list[dict[str, Any]]:
    with _db() as c:
        if metastore_id:
            rows = c.execute("select * from metastore_attachments where metastore_id=? order by env_slug", (metastore_id,))
        else:
            rows = c.execute("select * from metastore_attachments order by env_slug")
        return [dict(r) for r in rows]


def attached_to(env_slug: str) -> dict[str, Any] | None:
    """The metastore row a workspace uses, or None."""
    with _db() as c:
        r = c.execute("select m.* from metastore_attachments a join metastores m on m.id = a.metastore_id where a.env_slug = ?", (env_slug,)).fetchone()
    return dict(r) if r else None


def attach(env_slug: str, metastore_id: str, by: str) -> None:
    get(metastore_id)
    with _db() as c:
        c.execute("begin immediate")
        current = c.execute("select metastore_id from metastore_attachments where env_slug=?", (env_slug,)).fetchone()
        if current and current["metastore_id"] == metastore_id:
            return
        if current:
            raise Conflict("this workspace already uses another metastore; detach it first")
        c.execute("insert into metastore_attachments (env_slug, metastore_id, attached_at, attached_by) values (?,?,?,?)", (env_slug, metastore_id, now(), by))


def detach(env_slug: str, metastore_id: str) -> None:
    with _db() as c:
        gone = c.execute("delete from metastore_attachments where env_slug=? and metastore_id=?", (env_slug, metastore_id)).rowcount
    if not gone:
        raise NotFound(f"workspace {env_slug} is not attached to this metastore")


def detach_workspace(env_slug: str) -> None:
    """Drop a workspace's attachment (the workspace was deleted)."""
    with _db() as c:
        c.execute("delete from metastore_attachments where env_slug=?", (env_slug,))


# ---------------------------------------------------------------- owners and grants (read and written by workspace instances too)

def owner_of(metastore_id: str, fqn: str) -> str | None:
    with _db() as c:
        r = c.execute("select owner from metastore_owners where metastore_id=? and fqn=?", (metastore_id, fqn)).fetchone()
    return r["owner"] if r else None


def owners(metastore_id: str) -> dict[str, str]:
    with _db() as c:
        return {r["fqn"]: r["owner"] for r in c.execute("select fqn, owner from metastore_owners where metastore_id=?", (metastore_id,))}


def set_owner(metastore_id: str, fqn: str, owner: str) -> None:
    with _db() as c:
        c.execute("insert into metastore_owners (metastore_id, fqn, owner) values (?,?,?) on conflict (metastore_id, fqn) do update set owner=excluded.owner",
                  (metastore_id, fqn, owner))


def set_owner_if_new(metastore_id: str, fqn: str, owner: str) -> None:
    with _db() as c:
        c.execute("insert or ignore into metastore_owners (metastore_id, fqn, owner) values (?,?,?)", (metastore_id, fqn, owner))


def grants_for(metastore_id: str, fqn: str) -> list[dict[str, Any]]:
    with _db() as c:
        rows = c.execute("select principal, privilege, granted_at, granted_by from metastore_grants where metastore_id=? and fqn=? order by principal, privilege",
                         (metastore_id, fqn))
        return [dict(r) for r in rows]


def grants_on(metastore_id: str, fqns: list[str]) -> list[dict[str, Any]]:
    """Every grant on any of `fqns` (an object and its ancestors), for permission checks."""
    if not fqns:
        return []
    marks = ",".join("?" * len(fqns))
    with _db() as c:
        return [dict(r) for r in c.execute(f"select fqn, principal, privilege from metastore_grants where metastore_id=? and fqn in ({marks})", (metastore_id, *fqns))]


def all_grants(metastore_id: str) -> list[dict[str, Any]]:
    """Every grant in the metastore, for listing objects without one query per object."""
    with _db() as c:
        return [dict(r) for r in c.execute("select fqn, principal, privilege from metastore_grants where metastore_id=?", (metastore_id,))]


def owners_on(metastore_id: str, fqns: list[str]) -> dict[str, str]:
    if not fqns:
        return {}
    marks = ",".join("?" * len(fqns))
    with _db() as c:
        return {r["fqn"]: r["owner"] for r in c.execute(f"select fqn, owner from metastore_owners where metastore_id=? and fqn in ({marks})", (metastore_id, *fqns))}


def add_grants(metastore_id: str, fqn: str, principal: str, privileges: list[str], by: str) -> None:
    with _db() as c:
        c.executemany("insert or ignore into metastore_grants (metastore_id, fqn, principal, privilege, granted_at, granted_by) values (?,?,?,?,?,?)",
                      [(metastore_id, fqn, principal, p, now(), by) for p in privileges])


def remove_grant(metastore_id: str, fqn: str, principal: str, privilege: str) -> int:
    with _db() as c:
        return c.execute("delete from metastore_grants where metastore_id=? and fqn=? and principal=? and privilege=?", (metastore_id, fqn, principal, privilege)).rowcount


def claim_flag(metastore_id: str, key: str) -> bool:
    """True the first time anyone asks for `key` on this metastore, False ever after (a one-time step shared by every workspace attached to it)."""
    with _db() as c:
        return c.execute("insert or ignore into metastore_flags (metastore_id, key) values (?, ?)", (metastore_id, key)).rowcount == 1


def forget_object(metastore_id: str, fqn: str) -> None:
    """An object (and everything below it) was dropped: its grants and owner go with it."""
    like = fqn.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"
    with _db() as c:
        c.execute("delete from metastore_grants where metastore_id=? and (fqn=? or fqn like ? escape '\\')", (metastore_id, fqn, like))
        c.execute("delete from metastore_owners where metastore_id=? and (fqn=? or fqn like ? escape '\\')", (metastore_id, fqn, like))


def grant_summary(metastore_id: str, limit: int = 500) -> list[dict[str, Any]]:
    with _db() as c:
        return [dict(r) for r in c.execute("select fqn, principal, privilege, granted_at, granted_by from metastore_grants where metastore_id=? "
                                           "order by fqn, principal, privilege limit ?", (metastore_id, limit))]


# ---------------------------------------------------------------- cached lookup for workspace instances

_attach_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}
_ATTACH_TTL = 2.0


def attached_cached(env_slug: str) -> dict[str, Any] | None:
    """`attached_to` remembered for ~2 seconds: the UC client and engine ask on every call."""
    hit = _attach_cache.get(env_slug)
    if hit and time.monotonic() - hit[0] < _ATTACH_TTL:
        return hit[1]
    row = attached_to(env_slug)
    _attach_cache[env_slug] = (time.monotonic(), row)
    return row


def forget_attachment_cache() -> None:
    _attach_cache.clear()
