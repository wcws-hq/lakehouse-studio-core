# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Removes lineage events older than the retention window (a rolling year, as Databricks keeps `system.access.table_lineage` and `column_lineage`) and trims each table to its
row cap. Started once from the app's lifespan (app/ops/lifecycle.py): a daemon thread that runs a minute after start and then every six hours, the same pattern as the
workspace Trash and access request retention. A run that removes something writes a `lineage.purge` audit row with the counts, never a name. Readers apply the window
themselves (`stores/lineage_events.py::rows`), so a late purge never shows an expired row."""
import logging
import threading
import time

from app import workers
from app.stores import lineage_events as store
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")

START_DELAY_S = 60
INTERVAL_S = 6 * 3600
_thread: threading.Thread | None = None
_lock = threading.Lock()


def run() -> dict[str, int]:
    """Purge now. Returns the rows removed per table; a repeat removes nothing more."""
    removed = store.purge()
    if any(removed.values()):
        settings_store.record_audit("system", "lineage.purge", "lineage", None, None, {"removed": removed, "retention_days": store.RETENTION_DAYS})
    return removed


def _loop() -> None:
    time.sleep(START_DELAY_S)
    while True:
        try:
            removed = run()
            if any(removed.values()):
                log.info("lineage retention: removed %s", removed)
        except Exception:  # noqa: BLE001 - the sweeper must outlive any single failure
            log.exception("lineage retention")
        time.sleep(INTERVAL_S)


def start() -> None:
    """Starts the sweeper (idempotent); only the primary process of the environment runs it."""
    global _thread
    if not workers.is_primary():
        return
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        _thread = threading.Thread(target=_loop, name="lineage-retention", daemon=True)
        _thread.start()
