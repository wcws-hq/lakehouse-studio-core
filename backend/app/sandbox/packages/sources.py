# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workspace files as package sources, read as the person asking.

A requirements file (`%pip install -r`, a job's `requirements` library) or a wheel (`{"whl": ...}`, `%pip install /path/x.whl`) is a workspace file. It is found with the
workspace path resolver (absolute, or relative to the notebook's folder) and read only when the person holds CAN_VIEW on it, the same rule that decides what a run's file
snapshot contains. A file the person may not see answers exactly like one that is not there.
"""
from pathlib import Path

from app.auth import rbac
from app.sandbox.packages.requirements import Context, RequirementError
from app.stores import workspace as ws

MAX_WHEEL_BYTES = 500 * 1024 * 1024


def _find(path: str, ctx: Context) -> dict:
    missing = RequirementError(f"No file found at '{path[:120]}' in the workspace (or you cannot view it).")
    if not ctx.base_folder_id and not path.strip().startswith("/"):
        raise RequirementError(f"'{path[:120]}' is a relative path and this run has no folder to start from. Write the full workspace path, for example /Workspace/Users/you/requirements.txt")
    try:
        home = ws.home_for(ctx.username) if ctx.username else None
        node = ws.find_by_path(path.strip(), ctx.base_folder_id, home)
    except LookupError:
        raise missing from None
    if node["kind"] != "file" or (ctx.principal_id and not rbac.can_object(ctx.principal_id, "file", node["id"], "CAN_VIEW")):
        raise missing
    return node


def resolve_file(path: str, ctx: Context) -> tuple[str, str]:
    """(file id, file name) of the workspace file at `path`."""
    node = _find(path, ctx)
    return node["id"], node["name"]


def read_text(path: str, ctx: Context) -> str:
    """The text of a requirements file."""
    node = _find(path, ctx)
    try:
        _node, blob = ws.file_blob(node["id"])
        data = blob.read_bytes()
    except (LookupError, OSError):
        raise RequirementError(f"The content of '{path[:120]}' could not be read.") from None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise RequirementError(f"'{path[:120]}' is not a text file.") from None


def file_path(file_id: str, principal_id: str) -> tuple[Path, str]:
    """(path of the stored content, file name) of a workspace file for a build, checked again for `principal_id`: the set was made earlier and access may have changed."""
    try:
        if principal_id and not rbac.can_object(principal_id, "file", file_id, "CAN_VIEW"):
            raise LookupError("not visible")
        node, blob = ws.file_blob(file_id)
    except LookupError:
        raise RequirementError("A wheel file in your requirements was deleted or you can no longer view it.") from None
    if node["size"] and node["size"] > MAX_WHEEL_BYTES:
        raise RequirementError("A wheel file is larger than 500 MB.")
    return blob, node["name"]


def context(policy: dict, principal: dict | None, base_folder_id: str = "") -> Context:
    """A parsing context that reads workspace files as `principal` (a dict with id and username; None when there is no signed-in person)."""
    return Context(policy=policy, username=(principal or {}).get("username", ""), principal_id=(principal or {}).get("id", ""), base_folder_id=base_folder_id,
                   resolve_file=resolve_file, read_text=read_text)
