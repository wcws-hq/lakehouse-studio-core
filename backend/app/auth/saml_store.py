# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SAML persistence in the auth database: identity provider connections, the service provider key pair, outstanding requests,
the assertion replay cache and the sessions that came from SAML (kept for Single Logout).

Connection settings and the service provider private key are sealed with Fernet (key derived from the auth signing secret), so a
copy of auth.sqlite alone does not reveal them.
"""
import base64
import hashlib
import json
import re
import secrets
import sqlite3
import time
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.auth import config, store

REQUEST_SECONDS = 600
_SP_KEY = "saml_sp"


def _now() -> int:
    return int(time.time())


def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"lakehouse-saml|" + config.secret().encode()).digest()))


def _seal(value: Any) -> str:
    return _fernet().encrypt(json.dumps(value).encode()).decode()


def _open(sealed: str) -> Any:
    try:
        return json.loads(_fernet().decrypt(sealed.encode()))
    except InvalidToken:
        raise ValueError("The stored SAML settings cannot be decrypted with this installation's signing secret") from None


# ---------------------------------------------------------------- connections

RESERVED_IDS = {"connections", "discover", "metadata", "sp"}  # path segments of /api/auth/saml/*


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "saml"
    return f"{slug}-sso" if slug in RESERVED_IDS else slug


def list_connections() -> list[dict[str, Any]]:
    with store.connect() as c:
        rows = c.execute("select id, data, created_at, updated_at from saml_connections order by created_at, id").fetchall()
    return [{**_open(r["data"]), "id": r["id"], "created_at": r["created_at"], "updated_at": r["updated_at"]} for r in rows]


def get_connection(connection_id: str) -> dict[str, Any] | None:
    with store.connect() as c:
        r = c.execute("select id, data, created_at, updated_at from saml_connections where id = ?", (connection_id,)).fetchone()
    return {**_open(r["data"]), "id": r["id"], "created_at": r["created_at"], "updated_at": r["updated_at"]} if r else None


def create_connection(name: str, data: dict[str, Any]) -> dict[str, Any]:
    """Insert with an id derived from the name (unique, usable in URLs)."""
    base = slugify(name)
    with store.connect() as c:
        taken = {r["id"] for r in c.execute("select id from saml_connections")}
        cid, n = base, 2
        while cid in taken:
            cid, n = f"{base}-{n}", n + 1
        c.execute("insert into saml_connections (id, data, created_at, updated_at) values (?,?,?,?)", (cid, _seal(data), _now(), _now()))
    return get_connection(cid) or {}


def save_connection(connection_id: str, data: dict[str, Any]) -> None:
    with store.connect() as c:
        c.execute("update saml_connections set data = ?, updated_at = ? where id = ?", (_seal(data), _now(), connection_id))


def delete_connection(connection_id: str) -> bool:
    """Removes the connection together with its outstanding requests, replay cache and SAML sessions' logout state."""
    with store.connect() as c:
        for table in ("saml_requests", "saml_assertions", "saml_sessions"):
            c.execute(f"delete from {table} where connection_id = ?", (connection_id,))
        return c.execute("delete from saml_connections where id = ?", (connection_id,)).rowcount > 0


# ---------------------------------------------------------------- the service provider key pair

def get_sp_credentials() -> dict[str, str] | None:
    with store.connect() as c:
        r = c.execute("select value from kv where key = ?", (_SP_KEY,)).fetchone()
    return _open(r["value"]) if r else None


def put_sp_credentials(creds: dict[str, str]) -> None:
    with store.connect() as c:
        c.execute("insert into kv (key, value) values (?, ?) on conflict(key) do update set value = excluded.value", (_SP_KEY, _seal(creds)))


# ---------------------------------------------------------------- outstanding authentication requests

def add_request(request_id: str, connection_id: str, next_path: str, nonce: str | None) -> None:
    with store.connect() as c:
        c.execute("delete from saml_requests where expires_at < ?", (_now(),))
        c.execute("insert into saml_requests (id, connection_id, next, nonce, expires_at) values (?,?,?,?,?)",
                  (request_id, connection_id, next_path, nonce, _now() + REQUEST_SECONDS))


def take_request(request_id: str, connection_id: str) -> dict[str, Any] | None:
    """Single use: the request is deleted as it is read, so one login attempt can only be answered once."""
    with store.connect() as c:
        r = c.execute("select * from saml_requests where id = ? and connection_id = ? and expires_at >= ?", (request_id, connection_id, _now())).fetchone()
        if r is None:
            return None
        if c.execute("delete from saml_requests where id = ?", (request_id,)).rowcount == 0:
            return None
    return dict(r)


def new_nonce() -> str:
    return secrets.token_urlsafe(24)


# ---------------------------------------------------------------- replay cache

def remember_assertion(connection_id: str, assertion_id: str, expires_at: int) -> bool:
    """False when this assertion id was already accepted (a replay). Entries are kept until the assertion itself could no longer be valid."""
    with store.connect() as c:
        c.execute("delete from saml_assertions where expires_at < ?", (_now(),))
        try:
            c.execute("insert into saml_assertions (assertion_id, connection_id, expires_at) values (?,?,?)", (assertion_id, connection_id, expires_at))
        except sqlite3.IntegrityError:
            return False
    return True


# ---------------------------------------------------------------- sessions started by SAML

def add_session(session_id: str, connection_id: str, name_id: str, name_id_format: str | None, session_index: str | None) -> None:
    with store.connect() as c:
        c.execute("delete from saml_sessions where session_id not in (select id from sessions)")
        c.execute("insert or replace into saml_sessions (session_id, connection_id, name_id, name_id_format, session_index, created_at) values (?,?,?,?,?,?)",
                  (session_id, connection_id, name_id, name_id_format, session_index, _now()))


def get_session(session_id: str) -> dict[str, Any] | None:
    with store.connect() as c:
        r = c.execute("select * from saml_sessions where session_id = ?", (session_id,)).fetchone()
    return dict(r) if r else None


def session_ids(connection_id: str) -> list[str]:
    with store.connect() as c:
        return [r["session_id"] for r in c.execute("select session_id from saml_sessions where connection_id = ?", (connection_id,))]


def sessions_for(connection_id: str, name_id: str, session_indexes: list[str]) -> list[str]:
    """Local session ids of this IdP subject; narrowed to the given SessionIndex values when the logout request names any."""
    with store.connect() as c:
        rows = c.execute("select session_id, session_index from saml_sessions where connection_id = ? and name_id = ?", (connection_id, name_id)).fetchall()
    return [r["session_id"] for r in rows if not session_indexes or r["session_index"] in session_indexes]
