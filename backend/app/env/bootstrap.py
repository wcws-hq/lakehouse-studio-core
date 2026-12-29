# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""First start under the launcher: carry the existing single workspace over to the shared control plane without moving any of its data.

The identity tables (users, groups, roles, tokens) and the sign-in files (passwords, sessions, SSO settings, the cookie signing key)
used to live in the workspace's own data directory. They are copied (never moved: the original files stay as they were) into the
control directory, where every environment reads them. This runs once; afterwards the control copy is the source of truth.
"""
import logging
import shutil
import sqlite3
from pathlib import Path

from app.paths import DEFAULT_DATA_ROOT, control_dir

log = logging.getLogger("uvicorn.error")


def _backup(src: Path, dst: Path) -> None:
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
    target = sqlite3.connect(dst)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()
    dst.chmod(0o600)


def migrate_identity() -> list[str]:
    """Returns the names of the files copied this time (empty on every later start)."""
    control = control_dir()
    copied: list[str] = []
    settings, identity = DEFAULT_DATA_ROOT / "settings.sqlite", control / "identity.sqlite"
    if settings.exists() and not identity.exists():
        _backup(settings, identity)
        conn = sqlite3.connect(identity)
        try:
            conn.execute("delete from audit")  # the audit log and workspace settings stay with the environment that wrote them
            conn.execute("delete from settings")
            conn.commit()
        finally:
            conn.close()
        copied.append("identity.sqlite")
    auth = DEFAULT_DATA_ROOT / "auth.sqlite"
    if auth.exists() and not (control / "auth.sqlite").exists():
        _backup(auth, control / "auth.sqlite")
        copied.append("auth.sqlite")
    secret = DEFAULT_DATA_ROOT / "auth_secret"
    if secret.exists() and not (control / "auth_secret").exists():
        shutil.copy2(secret, control / "auth_secret")
        (control / "auth_secret").chmod(0o600)
        copied.append("auth_secret")
    if copied:
        log.info("copied %s from %s to the control directory %s", ", ".join(copied), DEFAULT_DATA_ROOT, control)
    return copied
