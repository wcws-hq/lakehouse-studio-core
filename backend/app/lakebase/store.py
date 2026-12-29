# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Managed PostgreSQL SQLite file (`<data root>/lakebase/lakebase.sqlite`) and the sealed secrets in it.

Every capability declares its tables as a `SCHEMA` string (`create table if not exists ...`, additive only) and opens the file with `connect(SCHEMA)`; the
schema is applied once per process and file. `kv_*` hold small JSON settings per instance and key. Secrets (repository passphrases, cloud keys, JWT
secrets, certificate keys, issued credentials' hashes are NOT secrets and stay in their own tables) are sealed with the `lakebase` vault (Fernet, key in
`data/lakebase/secret.key`, mode 600), never stored or returned in clear text: `secret_set` / `secret_get` / `secret_delete` / `secret_names`.
"""
import hashlib
import json
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.git.vault import Vault, VaultError
from app.paths import data_dir

_lock = threading.Lock()
_applied: set[tuple[str, str]] = set()
_vault = Vault("lakebase")
_CORE = """
create table if not exists kv (instance text not null, key text not null, value text not null, updated_at text not null, primary key (instance, key));
create table if not exists secrets (instance text not null, name text not null, sealed text not null, updated_at text not null, primary key (instance, name));
"""


class SecretUnreadable(Exception):
    """The stored ciphertext cannot be opened with the current key file (the key was lost or replaced)."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def path() -> Path:
    return data_dir("lakebase") / "lakebase.sqlite"


def connect(schema: str | None = None) -> sqlite3.Connection:
    """A new connection (rows as `sqlite3.Row`, WAL, 10 s busy timeout). Use it as `with closing(connect(SCHEMA)) as c, c:` (commit on success, close always)."""
    p = path()
    c = sqlite3.connect(p, timeout=10)
    c.row_factory = sqlite3.Row
    for sql in (_CORE, schema):
        if not sql:
            continue
        key = (str(p), hashlib.sha1(sql.encode()).hexdigest())
        if key not in _applied:
            with _lock:
                if key not in _applied:
                    c.execute("pragma journal_mode=wal")
                    c.executescript(sql)
                    c.commit()
                    p.chmod(0o600)
                    _applied.add(key)
    return c


def kv_get(instance: str, key: str, default: Any = None) -> Any:
    with closing(connect()) as c:
        row = c.execute("select value from kv where instance=? and key=?", (instance, key)).fetchone()
    return json.loads(row["value"]) if row else default


def kv_set(instance: str, key: str, value: Any) -> None:
    with closing(connect()) as c, c:
        c.execute("insert into kv (instance,key,value,updated_at) values (?,?,?,?) on conflict(instance,key) do update set value=excluded.value, updated_at=excluded.updated_at",
                  (instance, key, json.dumps(value), now()))


def kv_delete(instance: str, key: str) -> None:
    with closing(connect()) as c, c:
        c.execute("delete from kv where instance=? and key=?", (instance, key))


def secret_set(instance: str, name: str, value: str) -> None:
    """Seal and store `value`; replaces the previous value of the same name."""
    sealed = _vault.encrypt({"v": value})
    with closing(connect()) as c, c:
        c.execute("insert into secrets (instance,name,sealed,updated_at) values (?,?,?,?) on conflict(instance,name) do update set sealed=excluded.sealed, updated_at=excluded.updated_at",
                  (instance, name, sealed, now()))


def secret_get(instance: str, name: str) -> str | None:
    with closing(connect()) as c:
        row = c.execute("select sealed from secrets where instance=? and name=?", (instance, name)).fetchone()
    if not row:
        return None
    try:
        return _vault.decrypt(row["sealed"])["v"]
    except VaultError as e:
        raise SecretUnreadable(f"the stored secret {name!r} cannot be decrypted; data/lakebase/secret.key changed or is damaged") from e


def secret_delete(instance: str, name: str) -> None:
    with closing(connect()) as c, c:
        c.execute("delete from secrets where instance=? and name=?", (instance, name))


def secret_names(instance: str) -> list[str]:
    with closing(connect()) as c:
        return [r["name"] for r in c.execute("select name from secrets where instance=? order by name", (instance,))]


def forget_instance(instance: str) -> None:
    """Remove the instance's settings and secrets (a deleted clone)."""
    with closing(connect()) as c, c:
        c.execute("delete from kv where instance=?", (instance,))
        c.execute("delete from secrets where instance=?", (instance,))
