# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workspace files API (/api/workspace/files): arbitrary files next to notebooks in the workspace tree.

A file is a workspace node of kind `file`. Who may do what is the notebook vocabulary through the one resolver (`rbac.can_object`, kind `file`, inherited from the folder):
CAN_VIEW reads and downloads, CAN_EDIT saves, CAN_MANAGE renames, moves, deletes and shares (those go through the generic item routes in routers/workspace.py, which
also trash, restore and copy files). A person who cannot see a file gets the same 404 as for one that does not exist. Every request is also capped by the token's scopes
(`/api/workspace/**`: workspace.read for GET, workspace.write for the rest).

Bytes are never rendered as a page from this origin: a download is an attachment, text is sent as text/plain and everything else as application/octet-stream, both with
`X-Content-Type-Options: nosniff` and a CSP that allows nothing.
"""
from contextlib import contextmanager
from typing import Any, Iterator

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from app.auth import rbac
from app.git import ops as git_ops
from app.git import service as git_service
from app.routers.ml_permissions import require_level
from app.routers.settings import current_principal
from app.routers.workspace import require_into
from app.stores import workspace as store
from app.stores import workspace_items as items
from app.workspace_files import blobs, limits, sniff

router = APIRouter(prefix="/api/workspace/files", tags=["workspace-files"])

_HIDDEN = "File not found"


@contextmanager
def _errors() -> Iterator[None]:
    """The store's plain exceptions as HTTP answers; a body over the limit is 413."""
    try:
        yield
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e.args[0]) if e.args else _HIDDEN) from e
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except blobs.FileTooLarge as e:
        raise HTTPException(status_code=413, detail=str(e)) from e
    except git_ops.GitError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


def _need(principal: dict[str, Any], node_id: str, level: str = "CAN_VIEW") -> None:
    """A file the caller cannot view is a 404, exactly like a missing one, so names cannot be probed; one they can view but not `level` is a 403 that says what is missing."""
    if not rbac.can_object(principal["id"], "file", node_id, "CAN_VIEW"):
        raise HTTPException(status_code=404, detail=_HIDDEN)
    if level != "CAN_VIEW":
        require_level(principal, "file", node_id, level)


def _git_after(node: dict[str, Any], *, created: bool) -> None:
    """A file inside a Git folder is also a file of the working tree: write it there. A new file that could not be written there is removed again, so the
    workspace never shows a file the repository does not have."""
    try:
        git_service.write_through(node)
    except git_ops.GitError:
        if created:
            store.purge(node["id"])
        raise


class NewFile(BaseModel):
    parent_id: str
    name: str
    content: str = ""


class SaveText(BaseModel):
    content: str
    base_sha256: str | None = None  # the content the editor loaded; a file that has other content now answers 409
    base_updated_at: int | None = None


@router.get("/limits")
def get_limits(principal: dict[str, Any] = Depends(current_principal)) -> dict[str, int]:
    """The size and count ceilings the file screens and uploads apply (see app.workspace_files.limits)."""
    return limits.as_dict()


@router.post("", status_code=201)
def create_file(req: NewFile, principal: dict[str, Any] = Depends(current_principal)):
    """An empty file, or one with `content` (text, at most the editor limit). A name that is taken is 409 and nothing changes."""
    with _errors():
        parent = store.resolve_home(principal["username"], req.parent_id)
        items.require_folder(parent)
        require_into(principal, parent)
        data = req.content.encode("utf-8")
        node = store.create_file(parent, req.name, blobs.stage(data, limits.EDITOR_MAX_BYTES), owner=principal["username"])
        _git_after(node, created=True)
        return node


def _upload_one(principal: dict[str, Any], parent: str, up: UploadFile, overwrite: bool, remaining: int) -> tuple[dict[str, Any], int]:
    """One file of an upload as {name, status, node | error, code} and the bytes it counted against the request. A failure belongs to this file only."""
    name = up.filename or ""
    cap = min(limits.WORKSPACE_FILE_MAX_BYTES, remaining)
    try:
        clean = store.clean_name(name)
        staged = blobs.stage(up.file, cap)
    except blobs.FileTooLarge:
        what = (f"a file can be at most {limits.WORKSPACE_FILE_MAX_BYTES // limits.MIB} MiB" if cap == limits.WORKSPACE_FILE_MAX_BYTES
                else f"one upload can carry at most {limits.UPLOAD_REQUEST_MAX_BYTES // limits.MIB} MiB")
        return {"name": name, "status": "error", "code": 413, "error": what}, cap
    except ValueError as e:
        return {"name": name, "status": "error", "code": 400, "error": str(e)}, 0
    try:
        existing = store.child_named(parent, clean)
        replace_id = None
        if overwrite and existing and existing["kind"] == "file" and existing["sha256"] != staged.sha256:
            if not rbac.can_object(principal["id"], "file", existing["id"], "CAN_EDIT"):
                raise HTTPException(status_code=403, detail=f"You cannot replace '{clean}': it needs CAN_EDIT on the file")
            replace_id = existing["id"]
        status, node = store.upload_file(parent, clean, staged, owner=principal["username"], replace_id=replace_id)
        if status != "unchanged":
            _git_after(node, created=status == "created")
        return {"name": clean, "status": status, "node": node}, staged.size
    except HTTPException as e:
        return {"name": clean, "status": "error", "code": e.status_code, "error": str(e.detail)}, staged.size
    except FileExistsError as e:
        return {"name": clean, "status": "error", "code": 409, "error": str(e)}, staged.size
    except git_ops.GitError as e:
        return {"name": clean, "status": "error", "code": e.status, "error": str(e)}, staged.size
    except (ValueError, LookupError) as e:
        return {"name": clean, "status": "error", "code": 400 if isinstance(e, ValueError) else 404, "error": str(e)}, staged.size


@router.post("/upload")
def upload(parent_id: str = Form(...), overwrite: bool = Form(False), files: list[UploadFile] = File(...), principal: dict[str, Any] = Depends(current_principal)):
    """Puts files into a folder (CAN_MANAGE on it). Each file answers on its own: `created`, `unchanged` (a file of that name already holds exactly these bytes, so
    sending the same upload twice changes nothing), `updated` (other bytes, `overwrite` was set and the caller may edit the file) or `error` with a code and a sentence."""
    if len(files) > limits.UPLOAD_REQUEST_MAX_FILES:
        raise HTTPException(status_code=413, detail=f"upload at most {limits.UPLOAD_REQUEST_MAX_FILES} files at a time")
    with _errors():
        parent = store.resolve_home(principal["username"], parent_id)
        items.require_folder(parent)
        require_into(principal, parent)
    budget = limits.UPLOAD_REQUEST_MAX_BYTES
    results: list[dict[str, Any]] = []
    for up in files:
        result, used = _upload_one(principal, parent, up, overwrite, max(budget, 0))
        budget -= used
        results.append(result)
    tally = {s: sum(1 for r in results if r["status"] == s) for s in ("created", "unchanged", "updated", "error")}
    return {"results": results, **tally}


@router.get("/{node_id}")
def get_file(node_id: str, principal: dict[str, Any] = Depends(current_principal)):
    """The file's details (size, hash, language), its breadcrumb, what this caller may do with it and its Git folder link; counts as opening it (Recents)."""
    _need(principal, node_id)
    with _errors():
        store.item(node_id, "file")  # a notebook or folder id is no file
        node = store.get_node(node_id, open_=True, user=principal["username"])
    pid = principal["id"]
    node.pop("content", None)
    node["editable"] = bool(node["text"]) and (node["size"] or 0) <= limits.EDITOR_MAX_BYTES
    node["access"] = {"can_edit": rbac.can_object(pid, "file", node_id, "CAN_EDIT") and rbac.authorize_request(pid, "PUT", f"/api/workspace/files/{node_id}/text") is None,
                      "can_manage": rbac.can_object(pid, "file", node_id, "CAN_MANAGE")}
    node["git"] = git_service.file_link_info(node_id)
    return node


@router.get("/{node_id}/text")
def read_text(node_id: str, principal: dict[str, Any] = Depends(current_principal)):
    """The content as text for the editor: UTF-8 files up to the editor limit. Anything else is 415 (binary) or 413 (too large) and is downloaded instead."""
    _need(principal, node_id)
    with _errors():
        node, path = store.file_blob(node_id)
        if not node["text"]:
            raise HTTPException(status_code=415, detail="This file is not UTF-8 text: download it instead")
        if (node["size"] or 0) > limits.EDITOR_MAX_BYTES:
            raise HTTPException(status_code=413, detail=f"Files over {limits.EDITOR_MAX_BYTES // limits.MIB} MiB are not opened in the editor: download it instead")
        try:
            data = blobs.read(node_id, node["sha256"], limits.EDITOR_MAX_BYTES)
        except FileNotFoundError:
            raise LookupError("The content of this file changed while it was read: try again") from None
        return {"id": node_id, "name": node["name"], "language": node["language"], "size": node["size"], "sha256": node["sha256"],
                "updated_at": node["updated_at"], "content": data.decode("utf-8")}


@router.put("/{node_id}/text")
def save_text(node_id: str, req: SaveText, principal: dict[str, Any] = Depends(current_principal)):
    """Saves the editor's text (CAN_EDIT). `base_sha256` (or `base_updated_at`) is the version the editor loaded: when someone saved since, nothing is written and the
    answer is 409. Saving what the file already holds changes nothing (`changed` false)."""
    _need(principal, node_id, "CAN_EDIT")
    with _errors():
        try:
            data = req.content.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("the text contains characters that cannot be saved as UTF-8") from None
        node, changed = store.save_file(node_id, blobs.stage(data, limits.EDITOR_MAX_BYTES), base_sha256=req.base_sha256, base_updated_at=req.base_updated_at)
        if changed:
            try:
                _git_after(node, created=False)
            except git_ops.GitError as e:
                raise HTTPException(status_code=e.status, detail=f"Saved in the workspace, but the file in the Git folder could not be updated: {e}") from e
        return {"node": node, "changed": changed, "sha256": node["sha256"], "updated_at": node["updated_at"]}


@router.get("/{node_id}/download")
def download(node_id: str, request: Request, principal: dict[str, Any] = Depends(current_principal)):
    """The bytes, as an attachment with a type no browser renders as a page (see the module docstring). The ETag is the content hash."""
    _need(principal, node_id)
    with _errors():
        node, path = store.file_blob(node_id)
    etag = f'"{node["sha256"]}"'
    headers = {"ETag": etag, "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox", "Cache-Control": "private, no-cache"}
    if etag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
        return Response(status_code=304, headers=headers)
    return FileResponse(path, media_type=sniff.download_type(node["text"]), filename=node["name"], content_disposition_type="attachment", headers=headers)
