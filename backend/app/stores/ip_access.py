# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""IP access lists of the account (SQLite, `control/ip_access.sqlite` under app.paths.control_dir(), mode 600).

The lists are account wide, like the account settings: the control-plane proxy checks every request against them and writes them, and each environment's
API process reads them again as a second line of defence (`app/env/gate.py`). The recovery command (`python -m app.auth.recover --disable-ip-access-lists`) is
another process that writes them.

Reading is cheap: each process keeps one read connection per file and asks SQLite for `PRAGMA data_version`, a counter that changes whenever any other
connection (this process's writers included, or another process) commits. The lists are parsed into `ip_rules.Rules` again only when it changed, so a write
applies to the next request in every process with no timer, and a request costs one pragma and a few hash lookups.

Writes run in `BEGIN IMMEDIATE` transactions through `mutate`, so the rules a change is judged against are the ones it replaces (two administrators cannot both
add a list that together would break the quota or lock out the caller).
"""
import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

from app.account import ip_rules
from app.paths import control_dir
from app.stores import account

LEGACY_LABEL = "Account allow list"  # the label of the list made from the single allow list the account had before there were IP access lists

_SCHEMA = """
create table if not exists ip_access_lists (
  list_id text primary key, label text not null, list_type text not null check (list_type in ('ALLOW', 'BLOCK')), enabled integer not null,
  ip_addresses text not null, created_at integer not null, created_by text not null, created_by_name text not null,
  updated_at integer not null, updated_by text not null, updated_by_name text not null);
create unique index if not exists ip_access_lists_label on ip_access_lists (lower(label));
create table if not exists ip_access_meta (key text primary key, value text not null);
"""
_COLUMNS = ("list_id", "label", "list_type", "enabled", "ip_addresses", "created_at", "created_by", "created_by_name", "updated_at", "updated_by", "updated_by_name")

_lock = threading.Lock()
_ready: set[Path] = set()
T = TypeVar("T")


@dataclass(frozen=True)
class State:
    """Every list (oldest first) and the master switch."""
    enabled: bool
    lists: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class Snapshot:
    state: State
    rules: ip_rules.Rules


def now_ms() -> int:
    return int(time.time() * 1000)


def new_id() -> str:
    return str(uuid.uuid4())


def _path() -> Path:
    return control_dir() / "ip_access.sqlite"


def _raw(path: Path, timeout: float) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=timeout, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _row(r: sqlite3.Row) -> dict[str, Any]:
    d = {k: r[k] for k in _COLUMNS}
    d["enabled"] = bool(d["enabled"])
    d["ip_addresses"] = json.loads(d["ip_addresses"])
    return d


def _read(conn: sqlite3.Connection) -> State:
    lists = tuple(_row(r) for r in conn.execute(f"select {', '.join(_COLUMNS)} from ip_access_lists order by created_at, rowid"))
    meta = conn.execute("select value from ip_access_meta where key='enabled'").fetchone()
    return State(bool(meta and meta["value"] == "1"), lists)


def _write_state(conn: sqlite3.Connection, before: State, after: State) -> None:
    old = {x["list_id"]: x for x in before.lists}
    new = {x["list_id"]: x for x in after.lists}
    for list_id in old.keys() - new.keys():
        conn.execute("delete from ip_access_lists where list_id=?", (list_id,))
    for list_id, item in new.items():
        if old.get(list_id) == item:
            continue
        values = [json.dumps(item[k]) if k == "ip_addresses" else int(item[k]) if k == "enabled" else item[k] for k in _COLUMNS]
        if list_id in old:  # never `insert or replace`: it would silently delete a row that collides on the unique label
            conn.execute(f"update ip_access_lists set {', '.join(f'{k}=?' for k in _COLUMNS[1:])} where list_id=?", [*values[1:], list_id])
        else:
            conn.execute(f"insert into ip_access_lists ({', '.join(_COLUMNS)}) values ({', '.join('?' * len(_COLUMNS))})", values)
    if before.enabled != after.enabled:
        conn.execute("insert into ip_access_meta (key, value) values ('enabled', ?) on conflict(key) do update set value=excluded.value", ("1" if after.enabled else "0",))


def _migrate_legacy(conn: sqlite3.Connection) -> None:
    """Once: the account's old single allow list becomes one enabled ALLOW list labelled `Account allow list`, and the lists are switched on, so nobody who was
    kept out stops being kept out. Safe to run again after a crash or from two processes: the list is only made when none carries the label, and the old value is
    dropped last."""
    legacy = account.legacy_ip_allow_list()
    if legacy is None:
        return
    entries: list[str] = []
    dropped: list[str] = []
    for raw in legacy:
        try:
            canonical = ip_rules.parse_entry(raw, "ALLOW")[1]
        except ip_rules.EntryError:
            dropped.append(str(raw)[:60])
            continue
        if canonical not in entries:
            entries.append(canonical)
    created = False
    conn.execute("begin immediate")
    try:
        state = _read(conn)
        if entries and not any(x["label"].lower() == LEGACY_LABEL.lower() for x in state.lists):
            stamp = now_ms()
            item = {"list_id": new_id(), "label": LEGACY_LABEL, "list_type": "ALLOW", "enabled": True, "ip_addresses": entries, "created_at": stamp, "created_by": "migration",
                    "created_by_name": "migration", "updated_at": stamp, "updated_by": "migration", "updated_by_name": "migration"}
            _write_state(conn, state, State(True, (*state.lists, item)))
            created = True
        conn.execute("commit")
    except BaseException:
        conn.execute("rollback")
        raise
    account.drop_legacy_ip_allow_list()
    if created:
        account.audit("migration", "account.ip_access_list.migrate", "ip_access_list", None, {"entries": len(entries), "dropped_invalid": dropped, "label": LEGACY_LABEL})


def _ensure(path: Path) -> None:
    if path in _ready:
        return
    with _lock:
        if path in _ready:
            return
        conn = _raw(path, 15)
        try:
            conn.execute("pragma journal_mode=delete")  # not WAL: the lists are read by several processes through one long-lived connection each, and the WAL index (shared memory) of a file other processes create and close was observed to leave such a reader with SQLITE_IOERR_SHORT_READ
            conn.executescript(_SCHEMA)
            path.chmod(0o600)
            _migrate_legacy(conn)
        finally:
            conn.close()
        _ready.add(path)


class _Reader:
    __slots__ = ("conn", "lock", "version", "snapshot")

    def __init__(self, path: Path) -> None:
        self.conn = _raw(path, 5)
        self.lock = threading.Lock()
        self.version: int | None = None
        self.snapshot: Snapshot | None = None


_readers: dict[Path, _Reader] = {}


def snapshot() -> Snapshot:
    """The lists and their parsed rules as of the latest commit by anyone."""
    path = _path()
    _ensure(path)
    reader = _readers.get(path)
    if reader is None:
        with _lock:
            reader = _readers.get(path)
            if reader is None:
                reader = _readers[path] = _Reader(path)
    with reader.lock:
        version = reader.conn.execute("pragma data_version").fetchone()[0]
        if reader.snapshot is None or version != reader.version:
            state = _read(reader.conn)
            reader.snapshot = Snapshot(state, ip_rules.build(state.lists, state.enabled))
            reader.version = version
        return reader.snapshot


def state() -> State:
    return snapshot().state


@contextmanager
def _transaction() -> Iterator[sqlite3.Connection]:
    path = _path()
    _ensure(path)
    conn = _raw(path, 15)
    try:
        conn.execute("begin immediate")
        try:
            yield conn
        except BaseException:
            conn.execute("rollback")
            raise
        conn.execute("commit")
    finally:
        conn.close()


def mutate(change: Callable[[State], tuple[State, T]]) -> T:
    """Apply `change` to the current state in one write transaction: it returns the new state and a result. Anything it raises rolls the transaction back."""
    with _transaction() as conn:
        before = _read(conn)
        after, result = change(before)
        _write_state(conn, before, after)
        return result
