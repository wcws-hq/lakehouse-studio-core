# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Process-level behaviour of an environment instance."""
import logging
import os
import signal
import threading
import time

from app.paths import env_slug

log = logging.getLogger("uvicorn.error")
_started = False


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def start_parent_watch() -> None:
    """An instance never outlives the launcher that started it: when the proxy process is gone (even killed with SIGKILL) it exits."""
    global _started
    parent = int(os.environ.get("LAKEHOUSE_PROXY_PID") or 0)
    if env_slug() is None or not parent or _started:
        return
    _started = True

    def watch() -> None:
        while _alive(parent):
            time.sleep(2)
        log.warning("the Lakehouse proxy (pid %s) is gone; shutting down environment %s", parent, env_slug())
        try:
            os.killpg(os.getpgrp(), signal.SIGTERM)  # the instance leads its own process group (uvicorn and its reloader, if any)
        finally:
            time.sleep(10)
            os._exit(0)

    threading.Thread(target=watch, name="proxy-watch", daemon=True).start()
