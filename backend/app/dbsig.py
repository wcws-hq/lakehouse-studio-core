# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A cheap answer to "did anyone write to this SQLite file since I last read it?": the file's stat signature (two `stat` calls, a few microseconds), for reads that are
repeated on every request and change rarely (the environment table, the workspace state of the account, the sessions policy).

A write-ahead-log database changes its `-wal` file with every commit and its main file at every checkpoint, so either one moving means a change. A log with no frames in it is
only what an open connection leaves behind (it appears and disappears with every connection a process opens, carries no data and must not look like a change; app/auth/rbac.py `_sig`
met the same thing). Callers add two guards: they drop their copy at once when THIS process commits a change (`Connection.total_changes`), and they keep it at most a few seconds,
so a change that leaves both files' timestamp and size as they were (two commits inside one clock tick) is still seen.
"""
import os
from pathlib import Path
from typing import Any


def signature(path: Path) -> tuple[Any, ...]:
    out: list[Any] = []
    for suffix in ("", "-wal"):
        try:
            st = os.stat(f"{path}{suffix}")
            out.append(None if suffix and st.st_size == 0 else (st.st_mtime_ns, st.st_size, st.st_ino))
        except OSError:
            out.append(None)
    return tuple(out)
