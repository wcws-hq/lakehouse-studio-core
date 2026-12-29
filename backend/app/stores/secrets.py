# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Secrets manager store: named secrets with sealed, versioned values (SQLite).

Scopes decide where a secret lives and who sees it:
    workspace  shared by every environment of the installation: `control/secrets/secrets.sqlite`, sealed with `control/secrets/secret.key`
    env        this environment only: `data_dir("secrets")/secrets.sqlite`, sealed with `data_dir("secrets")/secret.key`
    user       one person's own secret, this environment only (same file and key as `env`), resolvable only for that person

Values are sealed with the shared Fernet vault (`app.git.vault.Vault`, `enc:v1:` prefix, key file mode 600). Every write adds a version; a
rollback adds a new version that points at an older value, so history is never rewritten. The API layers above this module never return a
value: `read_value` is called only by the resolver (a run that references the secret) and by the audited admin reveal.
"""
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

from app.git.vault import Vault, VaultError, hint
from app.paths import control_dir, data_dir

SCOPES = ("workspace", "env", "user")
SEALED = "enc:v1:"
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
MIN_VALUE = 6
MAX_VALUE = 128 * 1024  # bytes (UTF-8), the Databricks limit for a secret value
MAX_COMMENT = 500
MAX_SECRETS = 1000  # per scope, as Databricks (a user scope counts per person)

_SCHEMA = """
create table if not exists secrets (
    id text primary key,
    scope text not null,
    key text not null,
    description text not null default '',
    owner_id text,
    current_version integer not null,
    created_at text not null,
    created_by text not null,
    created_by_id text,
    updated_at text not null,
    updated_by text not null,
    last_used_at text,
    last_used_by text,
    last_used_context text
);
create unique index if not exists secrets_name on secrets (scope, key, coalesce(owner_id, ''));
create table if not exists versions (
    secret_id text not null references secrets(id) on delete cascade,
    version integer not null,
    sealed text not null,
    hint text not null,
    created_at text not null,
    created_by text not null,
    comment text not null default '',
    source text not null,
    restored_from integer,
    primary key (secret_id, version)
);
"""


class SecretsError(Exception):
    status = 400


class NotFound(SecretsError):
    status = 404


class Conflict(SecretsError):
    status = 409


class Invalid(SecretsError):
    status = 422


class LimitExceeded(SecretsError):
    status = 429


_init_lock = threading.Lock()
_ready: set[Path] = set()


def _folder(scope: str) -> Path:
    if scope == "workspace":
        folder = control_dir() / "secrets"
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o700)
        return folder
    return data_dir("secrets")


@lru_cache(maxsize=None)
def _vault_for(folder: Path) -> Vault:
    return Vault("secrets", folder)


def _vault(scope: str) -> Vault:
    return _vault_for(_folder(scope))


def _path(scope: str) -> Path:
    return _folder(scope) / "secrets.sqlite"


@contextmanager
def _connect(scope: str) -> Iterator[sqlite3.Connection]:
    path = _path(scope)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if path not in _ready:
            with _init_lock:
                conn.execute("pragma journal_mode=wal")
                conn.executescript(_SCHEMA)
                path.chmod(0o600)
                _ready.add(path)
        conn.execute("pragma foreign_keys=on")
        conn.execute("pragma secure_delete=on")  # a deleted secret leaves no readable pages behind
        yield conn
        conn.commit()
    finally:
        conn.close()


def _db_scope(scope: str) -> str:
    """Which file holds secrets of `scope`: workspace has its own, env and user share this environment's."""
    return "workspace" if scope == "workspace" else "env"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _seal(scope: str, value: str) -> str:
    return SEALED + _vault(scope).encrypt({"v": value})


def _unseal(scope: str, token: str) -> str:
    try:
        return _vault(scope).decrypt(token[len(SEALED):])["v"]
    except VaultError as e:
        raise SecretsError(f"A stored secret cannot be decrypted: {_folder(scope) / 'secret.key'} changed or is damaged") from e


def reference(scope: str, key: str) -> str:
    return "{{secrets/%s/%s}}" % (scope, key)


def _public(c: sqlite3.Connection, r: sqlite3.Row) -> dict[str, Any]:
    cur = c.execute("select hint, comment from versions where secret_id = ? and version = ?", (r["id"], r["current_version"])).fetchone()
    count = c.execute("select count(*) from versions where secret_id = ?", (r["id"],)).fetchone()[0]
    return {**{k: r[k] for k in r.keys()}, "reference": reference(r["scope"], r["key"]), "hint": cur["hint"] if cur else hint(""), "version_count": count}


def check_key(key: Any) -> str:
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise Invalid("A secret name starts with a letter or digit and uses letters, digits, dots, dashes and underscores (up to 128 characters)")
    return key


def check_value(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise Invalid("Enter the secret value")
    if "\x00" in value:
        raise Invalid("A secret value cannot contain a NUL character")
    if len(value) < MIN_VALUE:
        raise Invalid(f"A secret value needs at least {MIN_VALUE} characters, so it can be masked in logs and run output")
    if len(value.encode("utf-8", "replace")) > MAX_VALUE:
        raise Invalid("A secret value can be at most 128 KB")
    return value


def _comment(text: str | None) -> str:
    text = (text or "").strip()
    if len(text) > MAX_COMMENT:
        raise Invalid(f"A comment can be at most {MAX_COMMENT} characters")
    return text


# ---------------------------------------------------------------- reads

def list_secrets(scope: str | None = None) -> list[dict[str, Any]]:
    """Metadata of every secret in the requested scope (all scopes when None), without values."""
    out: list[dict[str, Any]] = []
    for db in dict.fromkeys(_db_scope(s) for s in ([scope] if scope else SCOPES)):
        with _connect(db) as c:
            rows = c.execute("select * from secrets" + (" where scope = ?" if scope else ""), (scope,) if scope else ()).fetchall()
            out += [_public(c, r) for r in rows]
    return sorted(out, key=lambda s: (SCOPES.index(s["scope"]), s["key"].lower(), s["owner_id"] or "", s["id"]))


def get(secret_id: str) -> dict[str, Any]:
    for db in ("env", "workspace"):
        with _connect(db) as c:
            r = c.execute("select * from secrets where id = ?", (secret_id,)).fetchone()
            if r:
                return _public(c, r)
    raise NotFound("Secret not found")


def find(scope: str, key: str, owner_id: str | None = None) -> dict[str, Any] | None:
    """The secret named `key` in `scope` (a `user` secret belongs to `owner_id`), or None."""
    with _connect(_db_scope(scope)) as c:
        r = c.execute("select * from secrets where scope = ? and lower(key) = lower(?) and coalesce(owner_id, '') = ? order by key = ? desc limit 1", (scope, key, owner_id or "", key)).fetchone()
        return _public(c, r) if r else None


def versions(secret_id: str) -> list[dict[str, Any]]:
    """Version history, newest first: who wrote it, when, why, and which older version a rollback restored. No values."""
    s = get(secret_id)
    with _connect(_db_scope(s["scope"])) as c:
        rows = c.execute("select version, hint, created_at, created_by, comment, source, restored_from from versions where secret_id = ? order by version desc",
                         (secret_id,)).fetchall()
    return [{**dict(r), "current": r["version"] == s["current_version"]} for r in rows]


def read_value(secret_id: str, version: int | None = None) -> tuple[str, int]:
    """(clear value, version) of the current or a named version. Only the resolver and the audited admin reveal call this."""
    s = get(secret_id)
    with _connect(_db_scope(s["scope"])) as c:
        r = c.execute("select version, sealed from versions where secret_id = ? and version = ?", (secret_id, version or s["current_version"])).fetchone()
    if r is None:
        raise NotFound("That version does not exist")
    return _unseal(s["scope"], r["sealed"]), r["version"]


# ---------------------------------------------------------------- writes

def create(scope: str, key: str, value: str, description: str, actor: str, actor_id: str | None, owner_id: str | None = None) -> dict[str, Any]:
    if scope not in SCOPES:
        raise Invalid(f"scope must be one of {', '.join(SCOPES)}")
    check_key(key)
    check_value(value)
    if scope == "user" and not owner_id:
        raise Invalid("A user secret needs an owner")
    sid, now = uuid.uuid4().hex[:12], _now()
    owner = owner_id if scope == "user" else None
    try:
        with _connect(_db_scope(scope)) as c:
            c.execute("begin immediate")  # the two checks and the insert are one step, so two writers cannot both pass them
            if c.execute("select 1 from secrets where scope = ? and lower(key) = lower(?) and coalesce(owner_id, '') = ?", (scope, key, owner or "")).fetchone():
                raise Conflict(f"A {scope} secret named '{key}' already exists (names are not case sensitive)")
            if c.execute("select count(*) from secrets where scope = ? and coalesce(owner_id, '') = ?", (scope, owner or "")).fetchone()[0] >= MAX_SECRETS:
                raise LimitExceeded(f"A scope holds at most {MAX_SECRETS} secrets. Delete one that is no longer used first")
            c.execute("insert into secrets (id, scope, key, description, owner_id, current_version, created_at, created_by, created_by_id, updated_at, updated_by)"
                      " values (?,?,?,?,?,?,?,?,?,?,?)",
                      (sid, scope, key, (description or "").strip()[:1000], owner, 1, now, actor, actor_id, now, actor))
            c.execute("insert into versions (secret_id, version, sealed, hint, created_at, created_by, comment, source) values (?,?,?,?,?,?,?,?)",
                      (sid, 1, _seal(scope, value), hint(value), now, actor, "", "create"))
    except sqlite3.IntegrityError as e:
        raise Conflict(f"A {scope} secret named '{key}' already exists") from e
    return get(sid)


def _next_version(c: sqlite3.Connection, secret_id: str) -> int:
    return c.execute("select coalesce(max(version), 0) + 1 from versions where secret_id = ?", (secret_id,)).fetchone()[0]


def add_version(secret_id: str, value: str, actor: str, comment: str | None = None) -> dict[str, Any]:
    """Write a new current version. The previous versions stay."""
    s = get(secret_id)
    check_value(value)
    note, now = _comment(comment), _now()
    with _connect(_db_scope(s["scope"])) as c:
        c.execute("begin immediate")
        n = _next_version(c, secret_id)
        c.execute("insert into versions (secret_id, version, sealed, hint, created_at, created_by, comment, source) values (?,?,?,?,?,?,?,?)",
                  (secret_id, n, _seal(s["scope"], value), hint(value), now, actor, note, "update"))
        c.execute("update secrets set current_version = ?, updated_at = ?, updated_by = ? where id = ?", (n, now, actor, secret_id))
    return get(secret_id)


def rollback(secret_id: str, version: int, actor: str, comment: str | None = None) -> dict[str, Any]:
    """Make an older value current again by writing a new version that carries it. Nothing is deleted."""
    s = get(secret_id)
    note, now = _comment(comment), _now()
    with _connect(_db_scope(s["scope"])) as c:
        c.execute("begin immediate")
        old = c.execute("select sealed, hint from versions where secret_id = ? and version = ?", (secret_id, version)).fetchone()
        if old is None:
            raise NotFound("That version does not exist")
        n = _next_version(c, secret_id)
        c.execute("insert into versions (secret_id, version, sealed, hint, created_at, created_by, comment, source, restored_from) values (?,?,?,?,?,?,?,?,?)",
                  (secret_id, n, old["sealed"], old["hint"], now, actor, note, "rollback", version))
        c.execute("update secrets set current_version = ?, updated_at = ?, updated_by = ? where id = ?", (n, now, actor, secret_id))
    return get(secret_id)


def update_description(secret_id: str, description: str, actor: str) -> dict[str, Any]:
    s = get(secret_id)
    with _connect(_db_scope(s["scope"])) as c:
        c.execute("update secrets set description = ?, updated_at = ?, updated_by = ? where id = ?", ((description or "").strip()[:1000], _now(), actor, secret_id))
    return get(secret_id)


def delete(secret_id: str) -> dict[str, Any]:
    s = get(secret_id)
    with _connect(_db_scope(s["scope"])) as c:
        c.execute("delete from secrets where id = ?", (secret_id,))  # versions go with it (on delete cascade)
    return s


def record_use(secret_id: str, by: str, context: str) -> None:
    """Stamp the secret's last use (who and in which run, notebook or app). The audit row is written by the caller."""
    s = get(secret_id)
    with _connect(_db_scope(s["scope"])) as c:
        c.execute("update secrets set last_used_at = ?, last_used_by = ?, last_used_context = ? where id = ?", (_now(), by, context[:300], secret_id))
