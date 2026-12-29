# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Process-wide hooks installed once at start: failures that would otherwise only reach a log file.

* A logging handler turns every `log.exception(...)` / `log.error(..., exc_info=True)` of application code into a background (or, inside a request, server)
  occurrence, so scheduler and worker threads that log and carry on are recorded without each one calling `capture`. An exception that `capture` already
  recorded is not recorded twice (it carries a marker).
* `threading.excepthook` records an exception that ends a thread.
Both ignore the diagnostics package's own loggers, so a broken diagnostics store cannot feed itself.
"""
import logging
import threading
from typing import Any

from app.diagnostics import context, failures
from app.diagnostics.failures import MARK

_installed = False
IGNORED_PREFIXES = ("app.diagnostics", "diagnostics")


class _LogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if not record.exc_info or not record.exc_info[1] or record.name.startswith(IGNORED_PREFIXES):
                return
            exc = record.exc_info[1]
            if getattr(exc, MARK, False):
                return
            in_request = context.current() is not None
            failures.capture("server" if in_request else "background", exc, source=f"log:{record.name}")
        except Exception:  # noqa: BLE001 - a logging handler must never raise
            pass


def _thread_hook(previous: Any) -> Any:
    def hook(args: Any) -> None:
        try:
            if args.exc_value is not None and not getattr(args.exc_value, MARK, False):
                failures.capture("background", args.exc_value, source=f"thread:{getattr(args.thread, 'name', 'unknown')}")
        except Exception:  # noqa: BLE001
            pass
        previous(args)

    return hook


async def http_exception_handler(request: Any, exc: Any) -> Any:
    """FastAPI's own answer for an HTTPException, after recording a handled server error (status 500 to 599) with the message the route gave."""
    from fastapi.exception_handlers import http_exception_handler as default

    if exc.status_code >= 500:
        failures.capture("server", f"HTTP {exc.status_code}: {exc.detail}", source="api", status=exc.status_code)
    return await default(request, exc)


def install() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    logging.getLogger().addHandler(_LogHandler())
    threading.excepthook = _thread_hook(threading.excepthook)


def start() -> None:
    """Called from the application's lifespan hook: load settings, start the writer and the alert and retention worker, install the hooks."""
    from app.diagnostics import alerts
    from app.diagnostics.sink import sink

    install()
    sink().ensure_running()
    alerts.start()
