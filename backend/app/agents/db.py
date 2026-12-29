# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Small SQLite helper shared by the agents, MCP and vector stores: one file per slice under `data_dir`, WAL mode, schema applied once."""
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from app.paths import data_dir


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def dumps(value: Any) -> str:
    return json.dumps(value, default=str)


def loads(text: str | None, default: Any = None) -> Any:
    if text is None or text == "":
        return default
    return json.loads(text)


class Db:
    """`Db("agents", "agents.sqlite", SCHEMA)`; `with db.connect() as c:` commits on success. The path is resolved on first use so it follows `data_dir`."""

    def __init__(self, slice_name: str, filename: str, schema: str, migrate: Callable[[sqlite3.Connection], None] | None = None) -> None:
        self._slice, self._filename, self._schema, self._migrate = slice_name, filename, schema, migrate
        self._lock = threading.Lock()
        self._ready: Path | None = None

    @property
    def path(self) -> Path:
        return data_dir(self._slice) / self._filename

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        path = self.path
        conn = sqlite3.connect(path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            if self._ready != path:
                with self._lock:
                    conn.execute("pragma journal_mode=wal")
                    conn.executescript(self._schema)
                    if self._migrate is not None:
                        self._migrate(conn)
                    path.chmod(0o600)
                    self._ready = path
            conn.execute("pragma foreign_keys=on")
            yield conn
            conn.commit()
        finally:
            conn.close()


def pid_alive(pid: int | None) -> bool:
    """Whether a process with this id exists (used to tell a job another API process still owns from one a restart orphaned)."""
    import os
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
