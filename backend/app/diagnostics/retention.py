# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Retention and the storage cap.

Each class has its own age limit (activity, errors with their issues, UX trail, user reports). On top of that the store has a size cap: when the bytes in use
pass it, the oldest activity (then UX trail, then the oldest stale issues) are evicted until the store is back under 90 percent of the cap. Deletes run in chunks,
each in its own short transaction, so a purge never holds the writer off for long; free pages are given back with an incremental vacuum.
"""
import json
import logging
from contextlib import closing
from typing import Any

from app.diagnostics import db
from app.diagnostics import settings as cfg
from app.diagnostics import store
from app.diagnostics.store import DAY_MS, HOUR_MS, now_ms

log = logging.getLogger(__name__)
CHUNK = 20000
MAX_CHUNKS = 500
EVICT_TARGET = 0.9


def _delete_chunked(table: str, where: str, args: list[Any], key: str = "id") -> int:
    total = 0
    for _ in range(MAX_CHUNKS):
        with store._Tx() as c:
            n = c.execute(f"delete from {table} where {key} in (select {key} from {table} where {where} limit {CHUNK})", args).rowcount
        total += n
        if n < CHUNK:
            break
    return total


def _shrink() -> None:
    with closing(db.connect()) as c:
        for _ in range(200):
            free = c.execute("pragma freelist_count").fetchone()[0]
            if free < 256:
                break
            c.execute("pragma incremental_vacuum(2000)").fetchall()


def purge() -> dict[str, Any]:
    """Apply the retention settings now. Returns the counts that were deleted and evicted."""
    r = cfg.get().retention
    now = now_ms()
    deleted = {"activity": 0, "errors": 0, "ux_trail": 0, "reports": 0}
    deleted["activity"] = _delete_chunked("activity", "ts < ?", [now - r.activity_days * DAY_MS])
    deleted["ux_trail"] = _delete_chunked("ux_trail", "ts < ?", [now - r.ux_trail_days * DAY_MS])
    deleted["reports"] = _delete_chunked("reports", "ts < ?", [now - r.reports_days * DAY_MS])
    cut = now - r.errors_days * DAY_MS
    deleted["errors"] = _delete_chunked("occurrences", "ts < ?", [cut])
    with store._Tx() as c:
        stale = [x["id"] for x in c.execute("select id from issues where last_seen < ? limit 5000", (cut,))]
        for i in stale:
            for table in ("issue_users", "issue_hourly", "comments", "history"):
                c.execute(f"delete from {table} where issue_id=?", (i,))
            c.execute("delete from occurrences where issue_id=?", (i,))
            c.execute("delete from issues where id=?", (i,))
        deleted["errors"] += len(stale)
        c.execute("delete from issue_hourly where hour < ?", (cut // HOUR_MS * HOUR_MS,))
        c.execute("delete from event_hourly where hour < ?", (cut // HOUR_MS * HOUR_MS,))
        c.execute("delete from rollup where hour < ?", (cut // HOUR_MS * HOUR_MS,))
        c.execute("delete from event_minute where minute < ?", ((now - 2 * DAY_MS) // 60000,))
        c.execute("delete from seen_events where ts < ?", (now - DAY_MS,))
        c.execute("delete from digest where ts < ?", (now - 7 * DAY_MS,))
        c.execute("delete from alert_state where last_at < ?", (now - 30 * DAY_MS,))
    evicted = _evict()
    _shrink()
    with store._Tx() as c:
        c.execute("insert into purges (ts, actor, detail) values (?,?,?)", (now, "system", json.dumps({"deleted": deleted, "evicted": evicted})))
        c.execute("delete from purges where id not in (select id from purges order by id desc limit 100)")
        used = db.used_bytes(c)
    return {"deleted": deleted, "evicted": evicted, "db_bytes": used}


def _evict() -> int:
    cap = cfg.get().retention.max_storage_mb * 1024 * 1024
    with closing(db.connect(readonly=True)) as c:
        used = db.used_bytes(c)
    if used <= cap:
        return 0
    evicted = 0
    for table, col in (("activity", "id"), ("ux_trail", "id"), ("occurrences", "id")):
        for _ in range(MAX_CHUNKS):
            with store._Tx() as c:
                if table == "occurrences":
                    n = c.execute("delete from occurrences where id in (select id from occurrences where is_first=0 order by id limit 5000)").rowcount
                else:
                    n = c.execute(f"delete from {table} where {col} in (select {col} from {table} order by {col} limit {CHUNK})").rowcount
                used = db.used_bytes(c)
            evicted += n
            if used <= cap * EVICT_TARGET or n == 0:
                break
        if used <= cap * EVICT_TARGET:
            break
    return evicted
