# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Optional forwarding of error occurrences to a Sentry or GlitchTip compatible server (the "store" API with a project DSN).

Off by default. The DSN is sealed with the ops vault and never returned by the API. Events are the already scrubbed occurrence (no request bodies, no user
e-mail: only the user id), sent from one daemon thread through `app.netsafe.fetch`, so a DSN that points at a private or loopback address is refused unless
`LAKEHOUSE_FETCH_ALLOW_HOSTS` allows it. A bounded queue drops the oldest event when the server is slow or down; nothing here can slow capture.
"""
import json
import logging
import threading
import uuid
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app import netsafe

log = logging.getLogger(__name__)
QUEUE_CAP = 200
TIMEOUT = 5.0
_queue: "deque[tuple[Path, dict[str, Any]]]" = deque()
_wake = threading.Event()
_thread: threading.Thread | None = None
_lock = threading.Lock()
state: dict[str, Any] = {"sent": 0, "failed": 0, "dropped": 0, "last_error": None}


def parse_dsn(dsn: str) -> tuple[str, str]:
    """(store URL, public key) of a DSN like `https://KEY@host[:port]/[path/]PROJECT`; ValueError for anything else."""
    p = urlsplit(dsn.strip())
    project = p.path.rstrip("/").rsplit("/", 1)[-1]
    if p.scheme not in ("http", "https") or not p.hostname or not p.username or not project.isdigit():
        raise ValueError("The DSN must look like https://publickey@host/projectid")
    prefix = p.path.rstrip("/").rsplit("/", 1)[0]
    port = f":{p.port}" if p.port else ""
    return f"{p.scheme}://{p.hostname}{port}{prefix}/api/{project}/store/", p.username


def validate(dsn: str) -> None:
    url, _ = parse_dsn(dsn)
    netsafe.check_url(url)


def _payload(rec: dict[str, Any]) -> dict[str, Any]:
    frames = [{"filename": f["file"], "function": f["function"], "lineno": f.get("line"), "in_app": bool(f.get("app"))} for f in rec.get("stack") or []]
    out: dict[str, Any] = {"event_id": uuid.uuid4().hex, "timestamp": rec["ts"] / 1000.0, "platform": "javascript" if rec["type"] == "client" else "python",
                           "level": rec["level"], "logger": rec["source"], "release": rec.get("release"), "environment": rec.get("environment"),
                           "message": rec.get("title"), "fingerprint": [rec["fingerprint"]], "tags": {"type": rec["type"], "source": rec["source"], "route": rec.get("route") or ""},
                           "extra": {"trace_id": rec.get("trace_id"), "request_id": rec.get("request_id"), "status": rec.get("status")}}
    if rec.get("user_id"):
        out["user"] = {"id": rec["user_id"]}
    if frames:
        out["exception"] = {"values": [{"type": rec.get("type_detail") or "Error", "value": rec.get("message"), "stacktrace": {"frames": frames}}]}
    return out


def send(dsn: str, payload: dict[str, Any]) -> None:
    url, key = parse_dsn(dsn)
    res = netsafe.fetch(url, method="POST", body=json.dumps(payload).encode(), max_redirects=0, timeout=TIMEOUT, total_seconds=10.0, max_bytes=64 * 1024,
                        headers={"content-type": "application/json", "x-sentry-auth": f"Sentry sentry_version=7, sentry_key={key}, sentry_client=lakehouse-diagnostics/1"})
    if res.status >= 300:
        raise RuntimeError(f"the server answered HTTP {res.status}")


def test(dsn: str) -> tuple[bool, str]:
    try:
        send(dsn, {"event_id": uuid.uuid4().hex, "level": "info", "message": "Lakehouse Studio diagnostics forwarder test", "platform": "python", "tags": {"test": "true"}})
        return True, "The server accepted the test event."
    except (ValueError, netsafe.UnsafeTarget, RuntimeError, OSError) as e:
        return False, str(e)[:300]
    except Exception as e:  # noqa: BLE001 - httpx errors and anything else: report, never raise
        return False, f"{type(e).__name__}: {e}"[:300]


def enqueue(path: Path, rec: dict[str, Any]) -> None:
    global _thread
    with _lock:
        if len(_queue) >= QUEUE_CAP:
            _queue.popleft()
            state["dropped"] += 1
        _queue.append((path, rec))
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_loop, name="diagnostics-forwarder", daemon=True)
            _thread.start()
    _wake.set()


def _loop() -> None:
    from app.diagnostics import store

    while True:
        _wake.wait(5.0)
        _wake.clear()
        while True:
            with _lock:
                item = _queue.popleft() if _queue else None
            if item is None:
                break
            try:
                dsn = store.forwarder_dsn()
                if dsn:
                    send(dsn, _payload(item[1]))
                    state["sent"] += 1
            except Exception as e:  # noqa: BLE001
                state["failed"] += 1
                state["last_error"] = str(e)[:200]
                log.warning("diagnostics forwarder: %s", state["last_error"])
