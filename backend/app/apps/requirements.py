# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""An app's `requirements.txt`: installed when the app starts, into a cached environment that the app gets on its PYTHONPATH, read-only.

The file is read from the app's own directory (never through a symlink, at most 256 KB) and parsed with the package policy (app/sandbox/packages): the administrator's
allow and block lists, hash pinning, no URLs, no custom indexes unless the administrator allowed them. `-r other.txt` works for files inside the app's directory. The same
requirements are installed once: the environment is cached by content, so every start after the first (and every other app with the same file) is a cache hit and runs no pip.
pip's output goes to the app's log. A requirement that cannot be installed raises a `PackageError` or `RequirementError` with a plain sentence, and the deployment fails with it.
"""
import os
from pathlib import Path
from typing import Any, Callable

from app.sandbox import packages, workspace
from app.sandbox.packages import Context, requirements
from app.sandbox.packages import policy as pkg_policy

FILE = "requirements.txt"
MAX_BYTES = 256 * 1024


def _read(directory: Path, name: str) -> str:
    target = Path(name)
    if target.is_absolute() or ".." in target.parts:
        raise requirements.RequirementError(f"'{name[:80]}' is outside the app's directory; only files inside the app can be included with -r.")
    try:
        fd = workspace.open_regular(directory / target, os.O_RDONLY)
    except FileNotFoundError:
        raise requirements.RequirementError(f"The file '{name[:80]}' named in the app's requirements was not found in the app's directory.") from None
    except OSError:
        raise requirements.RequirementError(f"'{name[:80]}' is not a regular file inside the app's directory.") from None
    with os.fdopen(fd, "rb") as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise requirements.RequirementError(f"'{name[:80]}' is larger than {MAX_BYTES // 1024} KB.")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise requirements.RequirementError(f"'{name[:80]}' is not a text file.") from None


def prepare(app_id: str, directory: Path, principal: dict[str, Any], log: Callable[[str], None]) -> packages.Env | None:
    """The environment for the app's requirements.txt (built when it is not cached; `log` receives pip's output), or None when the app has no such file (or it lists
    nothing). The environment is held for the app until `release`."""
    if not (directory / FILE).exists() and not (directory / FILE).is_symlink():
        return None
    policy = pkg_policy.get()
    ctx = Context(policy=policy, username=principal.get("username", ""), principal_id=principal.get("id", ""), read_text=lambda path, _ctx: _read(directory, path))
    try:
        reqset = requirements.parse_requirements_text(_read(directory, FILE), ctx)
    except requirements.RequirementError as e:
        packages.audit_refusal(principal, f"app {app_id}", str(e))
        raise
    if not reqset:
        return None
    log(f"--- installing {FILE} ({len(reqset.reqs)} package{'' if len(reqset.reqs) == 1 else 's'}) ---\n")
    env = packages.ensure_env(reqset, principal=principal, source=f"app {app_id}", emit=lambda _stream, text: log(text), holder=holder(app_id), policy=policy)
    log(f"--- {FILE} installed ---\n")
    return env


def holder(app_id: str) -> str:
    return f"app-{app_id}"
