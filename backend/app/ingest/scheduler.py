# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""In-process scheduler: one daemon thread that starts due pipelines. Started lazily when the ingestion router is imported."""
import logging
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo

from app import diagnostics, workers
from app.stores import ingest as store

TICK_SECONDS = 5
log = logging.getLogger("uvicorn.error")

_started = False
_guard = threading.Lock()


def next_fire(schedule: dict[str, Any] | None, after_ms: int) -> int | None:
    """Next run time in epoch ms after `after_ms`, or None when there is no active schedule."""
    if not schedule or not schedule["enabled"]:
        return None
    if schedule["type"] == "interval":
        return after_ms + schedule["seconds"] * 1000
    from app.cron import parse_cron

    return parse_cron(schedule["cron"]).next_after(after_ms, ZoneInfo(schedule["timezone"]))


def _loop() -> None:
    from app.ingest import runner
    from app.ingest.errors import Conflict, IngestError

    while True:
        time.sleep(TICK_SECONDS)
        try:
            now = store.now_ms()
            for p in store.due_pipelines(now):
                # Advance first so a slow or failing run is never started twice for the same tick.
                store.set_next_run(p["id"], next_fire(p["schedule"], now))
                try:
                    runner.start(p["id"], "schedule")
                except Conflict:
                    pass  # the previous run is still going; the next tick will try again
                except IngestError as e:
                    diagnostics.capture("background", e, source="scheduler:ingest-scheduler", level="warning", context={"pipeline_id": p["id"], "reason": "scheduled run refused"})
        except Exception as e:  # noqa: BLE001 - the scheduler thread must outlive any single failure
            diagnostics.capture("background", e, source="scheduler:ingest-scheduler")
            log.exception("ingestion scheduler tick failed")
            time.sleep(TICK_SECONDS)


def start() -> None:
    global _started
    if not workers.is_primary():
        return
    with _guard:
        if _started:
            return
        _started = True
        store.fail_interrupted()
        threading.Thread(target=_loop, daemon=True, name="ingest-scheduler").start()
