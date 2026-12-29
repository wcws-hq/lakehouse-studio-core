# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Managed instances that were running come back when the application starts, for example after the machine rebooted.

An instance is remembered as running each time the server comes up (a Start, a Restart, a restore, or the first SQL statement) and as stopped when an
administrator presses Stop. At start-up every managed instance remembered as running that is not answering is started again in the background, so the
Data API, the connection endpoint and the backup schedule find their database waiting. An instance that was stopped on purpose stays stopped, and one whose
restore was interrupted is left to `restore.recover_interrupted`, which fails the job and removes the unfinished clone.
"""
import logging
import threading

from app import workers
from app.engines import postgres_engine
from app.lakebase import instances, store
from app.lakebase.errors import LakebaseError

log = logging.getLogger("uvicorn.error")

KEY = "autostart"


def wanted(inst: instances.Instance) -> bool:
    return bool(store.kv_get(inst.id, KEY, False))


def mark_stopped(inst: instances.Instance) -> None:
    """An administrator stopped the instance: it stays stopped until someone starts it."""
    store.kv_set(inst.id, KEY, False)


def mark_running(inst: instances.Instance) -> None:
    store.kv_set(inst.id, KEY, True)


def _after_start(engine: postgres_engine.PostgresEngine) -> None:
    try:
        inst = instances.get(engine.name)
    except LakebaseError:
        return
    if inst.kind != "remote" and inst.managed:
        mark_running(inst)


def _start(inst: instances.Instance) -> None:
    try:
        inst.engine.start()
    except Exception as e:  # noqa: BLE001 - the engine raises EngineError, subprocess raises OSError; the next request to the instance starts it again and says why
        log.warning("Managed PostgreSQL: %s was not started with the application: %s", inst.id, e)


def _on_startup() -> None:
    if not workers.is_primary():
        return
    from app.lakebase import restore  # local: the restore module imports this one

    for inst in instances.list_all():
        if inst.kind == "remote" or not inst.managed or restore.interrupted(inst.id):
            continue
        if inst.engine.health()["status"] == "ready":
            mark_running(inst)  # an instance running when this was first deployed is remembered too
        elif wanted(inst):
            threading.Thread(target=_start, args=(inst,), name=f"lakebase-autostart-{inst.id}", daemon=True).start()


postgres_engine.on_ready(_after_start)
instances.on_startup(_on_startup)
