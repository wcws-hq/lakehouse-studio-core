# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Empties the workspace Trash of what has been in it for more than 30 days, as Databricks does. Started once from the app's lifespan (app/ops/lifecycle.py)."""
import logging
import threading
import time

from app import workers
from app.stores import workspace_items

log = logging.getLogger("uvicorn.error")

INTERVAL_S = 3600
_thread: threading.Thread | None = None
_lock = threading.Lock()


def _loop() -> None:
    while True:
        try:
            deleted = workspace_items.purge_expired()
            if deleted:
                log.info("workspace trash: deleted %d items older than %d days", deleted, workspace_items.TRASH_DAYS)
        except Exception:  # noqa: BLE001 - the sweeper must outlive any single failure
            log.exception("workspace trash retention")
        time.sleep(INTERVAL_S)


def start() -> None:
    """Starts the hourly sweeper (idempotent); only the primary process of the environment runs it."""
    global _thread
    if not workers.is_primary():
        return
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        _thread = threading.Thread(target=_loop, name="workspace-trash-retention", daemon=True)
        _thread.start()
