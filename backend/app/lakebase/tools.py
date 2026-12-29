# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The external programs the Managed PostgreSQL features run, found and described truthfully.

Nothing is installed by the application. Each tool is looked up on PATH and in the usual install locations; the result says whether it was found, where, its
version and, when it was not, exactly what to install on macOS and on Ubuntu (the same list `docs/deploy.md` and `deploy/postgres-packages.md` give).
A feature whose tool is missing shows that text instead of a button that cannot work.
"""
import functools
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

VERSION_TIMEOUT_SECONDS = 5
_EXTRA_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/usr/sbin", "/usr/local/sbin", "/opt/homebrew/opt/pgbouncer/bin", "/opt/homebrew/opt/pgbackrest/bin")


@dataclass(frozen=True)
class Tool:
    name: str  # also the binary
    label: str
    purpose: str
    brew: str
    apt: str
    note: str = ""


TOOLS: dict[str, Tool] = {t.name: t for t in (
    Tool("pgbackrest", "pgBackRest", "backups, WAL archiving and point-in-time recovery", "brew install pgbackrest", "sudo apt install pgbackrest"),
    Tool("pgbouncer", "PgBouncer", "the connection endpoint (pooling and TLS) in front of PostgreSQL", "brew install pgbouncer", "sudo apt install pgbouncer",
         "Install the package only. The application runs its own PgBouncer per instance; the packaged service stays disabled (sudo systemctl disable --now pgbouncer)."),
    Tool("postgrest", "PostgREST", "the Data API (REST over your tables)", "brew install postgrest",
         "download the static Linux release from https://github.com/PostgREST/postgrest/releases, verify its sha256, and put the postgrest binary in /usr/local/bin",
         "PostgREST has no Ubuntu package. One binary, no service to enable."),
)}


def _search(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for d in _EXTRA_DIRS:
        p = os.path.join(d, name)
        if os.access(p, os.X_OK):
            return p
    return None


@functools.lru_cache(maxsize=16)
def _version(path: str) -> str | None:
    for flag in ("--version", "version"):
        try:
            out = subprocess.run([path, flag], capture_output=True, text=True, timeout=VERSION_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            return None
        m = re.search(r"\d+(?:\.\d+)+", out.stdout or out.stderr)
        if out.returncode == 0 and m:
            return m.group(0)
    return None


def find(name: str) -> str | None:
    """Absolute path of the binary, or None."""
    return _search(name)


def status(name: str) -> dict[str, Any]:
    """{name, label, purpose, found, path, version, install: {macos, ubuntu, note}} for one tool of TOOLS."""
    tool = TOOLS[name]
    path = _search(name)
    return {"name": name, "label": tool.label, "purpose": tool.purpose, "found": path is not None, "path": path, "version": _version(path) if path else None,
            "install": {"macos": tool.brew, "ubuntu": tool.apt, "note": tool.note}}


def missing_message(name: str) -> str:
    """One sentence for a banner or an error: what is missing and how to get it."""
    tool = TOOLS[name]
    return f"{tool.label} was not found on this machine. It is needed for {tool.purpose}. Install it ({tool.brew} on macOS, {tool.apt} on Ubuntu) and reload this page."
