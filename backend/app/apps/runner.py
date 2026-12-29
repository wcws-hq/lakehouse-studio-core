# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Supervisor that wraps one hosted app process. Standard library only; run as a script:

    python runner.py <owner_pid> -- <command> [args...]

The manager starts this in a new session, so the runner is the leader of its own process group and the app
(plus anything it spawns) shares that group. The runner exists to make cleanup reliable: when the owner process
(the API server) disappears, even through SIGKILL, the runner terminates the whole group, so hosted apps never
outlive the server. SIGTERM on the group (sent by the manager's stop) is a graceful shutdown for both.

Only the unsandboxed (local) path uses this file. An app in a sandbox unit has no runner: the helper owns the unit and stops it when the API's
connection to it closes, which is the same guarantee.
"""
import os
import signal
import subprocess
import sys
import threading
import time

GRACE_SECONDS = 5.0


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def main() -> int:
    owner = int(sys.argv[1])
    cmd = sys.argv[sys.argv.index("--") + 1:]
    group = os.getpgrp()
    stop = threading.Event()

    # The group-wide SIGTERM from the manager also reaches the child directly; this handler only records it.
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    child = subprocess.Popen(cmd)

    def watch_owner() -> None:
        while not stop.is_set():
            if not _alive(owner):
                stop.set()
                return
            time.sleep(0.5)

    threading.Thread(target=watch_owner, daemon=True).start()

    while child.poll() is None and not stop.is_set():
        time.sleep(0.2)

    if child.poll() is None:
        try:
            child.terminate()
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + GRACE_SECONDS
        while child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.1)
        if child.poll() is None:
            child.kill()
            child.wait()

    # Ask whatever the app left behind to exit, then report the app's own exit status.
    try:
        os.killpg(group, signal.SIGTERM)
    except ProcessLookupError:
        pass
    return child.returncode if child.returncode is not None and child.returncode >= 0 else 128 - child.returncode


if __name__ == "__main__":
    sys.exit(main())
