# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which requests an environment's front processes may serve (`LAKEHOUSE_WORKERS` > 1, app/workers.py). Everything else goes to the primary.

A route is on the list only when its handler reads and writes SQLite stores and nothing else: no DuckDB warehouse (one process may open that file), no registry of running work in
memory (a cancel, a kernel, an app, a serving endpoint), no process or thread it starts, no cache that only the process that wrote it can invalidate. The list is an allowlist on purpose: a new
route is served by the primary until somebody has read its handler and added it here, and a front refuses by itself (`workers.PrimaryRequired`) anything that reaches the engine, a child process
or a startup task. Each pattern was checked by reading the handler; docs/scale.md "More than one process" says how, and `scripts/check_workers.py` calls each of them on a front.
"""
import re

_GET = frozenset({"GET", "HEAD"})
_GET_POST = frozenset({"GET", "HEAD", "POST"})
_GET_DELETE = frozenset({"GET", "HEAD", "DELETE"})

FRONT_SAFE: tuple[tuple[frozenset[str], re.Pattern[str]], ...] = tuple((methods, re.compile(pattern)) for methods, pattern in (
    (_GET, r"/api/settings/(whoami|workspace)"),
    (_GET, r"/api/notifications(/unread-count)?"),  # the live stream (`/stream`) stays with the primary: it is woken in-process by the notifications the primary stores
    (_GET, r"/api/home(/recents)?"),  # from the inventory snapshot the primary keeps in SQLite (app/routers/catalog.py); a front with no fresh snapshot answers 421 and the primary is asked
    (_GET, r"/api/catalog/(tree|favorites|recents)"),
    (_GET, r"/api/workspace/(tree|nodes)"),
    (_GET, r"/api/workspace/nodes/[^/]+"),
    (_GET_POST, r"/api/queries"),
    (_GET_DELETE, r"/api/queries/[^/]+"),
    (_GET, r"/api/dashboards"),
    (_GET, r"/api/dashboards/[^/]+"),  # opening one; running a dataset or exporting it has more path or another method
    (_GET, r"/api/history(/[^/]+)?"),
    (_GET, r"/api/jobs"),
    (_GET, r"/api/jobs/[0-9]+"),
    (_GET, r"/api/jobs/runs(/[0-9]+)?"),
))


def front_safe(method: str, path: str) -> bool:
    return any(method in methods and pattern.fullmatch(path) for methods, pattern in FRONT_SAFE)
