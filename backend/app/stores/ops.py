# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Operations store: one SQLite file (`<data root>/ops/ops.sqlite`) shared by the modules of `app/ops`.

Each module owns its tables and declares them as a `SCHEMA` string (`create table if not exists ...`, additive only), then opens the file
with `connect(SCHEMA)`; the schema is applied once per process and file. `kv_get` / `kv_set` hold small JSON settings (rate limits, telemetry,
audit export and retention, backup schedule, health rules): one row per key, per environment, because the file lives in the environment's
own state directory.
"""
import hashlib
import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

from app.paths import control_dir, data_dir

_lock = threading.Lock()
_applied: set[tuple[str, str]] = set()
_KV_SCHEMA = "create table if not exists kv (key text primary key, value text not null, updated_at text not null default (datetime('now')));"


def path(*, control: bool = False) -> Path:
    """The environment's ops database, or with `control=True` the installation-wide one in the control directory (what the proxy and every
    environment instance share: the sign-in rate limit lives there)."""
    if control:
        folder = control_dir() / "ops"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / "ops.sqlite"
    return data_dir("ops") / "ops.sqlite"


def connect(schema: str | None = None, *, control: bool = False) -> sqlite3.Connection:
    """A new connection (rows as `sqlite3.Row`, WAL, 10 s busy timeout) to the ops database; `schema` is applied the first time it is seen.
    Use it as `with closing(connect(SCHEMA)) as c, c:` (commit on success, close always)."""
    p = path(control=control)
    c = sqlite3.connect(p, timeout=10)
    c.row_factory = sqlite3.Row
    for sql in (_KV_SCHEMA, schema):
        if not sql:
            continue
        key = (str(p), hashlib.sha1(sql.encode()).hexdigest())
        if key not in _applied:
            with _lock:
                if key not in _applied:
                    c.execute("pragma journal_mode=wal")
                    c.executescript(sql)
                    c.commit()
                    _applied.add(key)
    return c


def kv_get(key: str, default: Any = None, *, control: bool = False) -> Any:
    with closing(connect(control=control)) as c:
        row = c.execute("select value from kv where key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def kv_set(key: str, value: Any, *, control: bool = False) -> None:
    with closing(connect(control=control)) as c, c:
        c.execute("insert into kv (key, value, updated_at) values (?,?,datetime('now')) on conflict(key) do update set value=excluded.value, updated_at=excluded.updated_at",
                  (key, json.dumps(value)))


def file_sizes() -> dict[str, int]:
    """Bytes of every SQLite store in this environment's state directory (`*.sqlite`, `*.db`), keyed by path relative to the data root, for the SQLite size gauge."""
    root = data_dir()
    out: dict[str, int] = {}
    for pattern in ("*.sqlite", "*/*.sqlite", "*/*/*.sqlite", "*.db", "ml/*.db"):
        for f in root.glob(pattern):
            try:
                out[str(f.relative_to(root))] = f.stat().st_size
            except OSError:
                continue
    return out
