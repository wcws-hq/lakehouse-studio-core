# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workspace notification destinations: named Apprise URLs that alerts and jobs can pick from (backend/data/destinations.sqlite).

The URL holds the credentials, so it never leaves the backend: callers that deliver messages use get(id, with_url=True),
API responses carry only the service name and a masked URL. URLs are stored encrypted with the notify vault (`enc:v1:` + a Fernet
token, key in data/notify/secret.key); rows written by older versions in clear text are sealed the first time the store opens.
"""
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from app.git.vault import Vault
from app.paths import data_file

DB_PATH = data_file("destinations.sqlite")
SEALED = "enc:v1:"
vault = Vault("notify")

_SCHEMA = """
create table if not exists destinations (
    id text primary key,
    name text not null unique,
    url text not null,
    created_at text not null,
    created_by text not null,
    last_status text,
    last_attempt_at text,
    last_error text
);
"""

_init_lock = threading.Lock()
_initialized = False


class DestinationError(Exception):
    status = 400


class NotFound(DestinationError):
    status = 404


class Conflict(DestinationError):
    status = 409


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if not _initialized:
            with _init_lock:
                conn.executescript(_SCHEMA)
                DB_PATH.chmod(0o600)  # destination URLs carry credentials
                for row in conn.execute("select id, url from destinations where url not like ?", (SEALED + "%",)).fetchall():
                    conn.execute("update destinations set url=? where id=?", (_seal(row["url"]), row["id"]))
                conn.commit()
                _initialized = True
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _seal(url: str) -> str:
    return SEALED + vault.encrypt({"url": url})


def _row(r: sqlite3.Row, with_url: bool) -> dict[str, Any]:
    d = dict(r)
    if with_url:
        d["url"] = vault.decrypt(d["url"].removeprefix(SEALED))["url"]
    else:
        d.pop("url")
    return d


def list_all(with_url: bool = False) -> list[dict[str, Any]]:
    with _connect() as c:
        return [_row(r, with_url) for r in c.execute("select * from destinations order by name collate nocase")]


def get(did: str, with_url: bool = False) -> dict[str, Any]:
    with _connect() as c:
        r = c.execute("select * from destinations where id=?", (did,)).fetchone()
    if r is None:
        raise NotFound("Notification destination not found")
    return _row(r, with_url)


def _clean_name(name: str) -> str:
    name = (name or "").strip()
    if not name:
        raise DestinationError("A name is required")
    if len(name) > 120:
        raise DestinationError("Name must be at most 120 characters")
    return name


def create(name: str, url: str, created_by: str) -> dict[str, Any]:
    did = uuid.uuid4().hex[:12]
    try:
        with _connect() as c:
            c.execute("insert into destinations (id,name,url,created_at,created_by) values (?,?,?,?,?)",
                      (did, _clean_name(name), _seal(url.strip()), _now(), created_by))
    except sqlite3.IntegrityError as e:
        raise Conflict(f"A destination named {name.strip()!r} already exists") from e
    return get(did)


def update(did: str, name: str | None, url: str | None) -> dict[str, Any]:
    get(did)
    sets, args = [], []
    if name is not None:
        sets.append("name=?")
        args.append(_clean_name(name))
    if url is not None:
        sets.append("url=?")
        args.append(_seal(url.strip()))
        sets.append("last_status=null")
        sets.append("last_attempt_at=null")
        sets.append("last_error=null")
    if sets:
        try:
            with _connect() as c:
                c.execute(f"update destinations set {', '.join(sets)} where id=?", (*args, did))
        except sqlite3.IntegrityError as e:
            raise Conflict(f"A destination named {(name or '').strip()!r} already exists") from e
    return get(did)


def delete(did: str) -> dict[str, Any]:
    d = get(did)
    with _connect() as c:
        c.execute("delete from destinations where id=?", (did,))
    return d


def record_delivery(did: str, ok: bool, error: str | None) -> None:
    with _connect() as c:
        c.execute("update destinations set last_status=?, last_attempt_at=?, last_error=? where id=?",
                  ("ok" if ok else "failed", _now(), error, did))
