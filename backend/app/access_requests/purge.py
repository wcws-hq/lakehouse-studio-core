# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Retention of access requests: decided requests are deleted `access_requests_retention_days` after the decision, pending ones that long after they were made, with
their history. The control plane runs one scheduler thread (the same daemon-thread pattern as the AI content purge in `app.ai.governance.purge`); it starts a minute after the
proxy and then runs every few hours, so a changed retention setting applies the same day. A run that deletes something writes an `access_request.purged` audit row with
the count (never the people)."""
import logging
import threading
import time

from app.access_requests import store
from app.account import policies
from app.stores import account as account_store

log = logging.getLogger("uvicorn.error")

START_DELAY_S = 60
INTERVAL_S = 6 * 3600
_thread: threading.Thread | None = None
_lock = threading.Lock()


def run() -> int:
    """Delete what is past retention now. Returns the number of requests removed."""
    days = policies.access_requests()["retention_days"]
    removed = store.purge(days)
    if removed:
        account_store.audit("system", "access_request.purged", "access_request", None, {"count": removed, "retention_days": days})
    return removed


def _loop() -> None:
    time.sleep(START_DELAY_S)
    while True:
        try:
            run()
        except Exception:  # noqa: BLE001 - the scheduler must outlive any single failure
            log.exception("access request retention")
        time.sleep(INTERVAL_S)


def start_scheduler() -> None:
    """Start the daemon thread (idempotent)."""
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        _thread = threading.Thread(target=_loop, name="access-request-retention", daemon=True)
        _thread.start()
