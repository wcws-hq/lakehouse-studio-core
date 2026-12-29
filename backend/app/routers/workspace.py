# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import base64
import io
import json
import re
import time
import zipfile
from typing import Any, Callable, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app import notebookio, workspace_settings
from app.auth import data_access, prep_access, rbac, tokens, workspace_visibility
from app.git import ops as git_ops
from app.git import service as git_service
from app.kernel import magics, manager, notebook_run
from app.pagination_routes import bounded, paged
from app.paths import internal_api_url
from app.routers.ml_permissions import require_level
from app.routers.settings import current_principal, require
from app.ingest.errors import NotFound
from app.stores import alerts, dashboards
from app.stores import prep as prep_store
from app.stores import workspace as store
from app.stores import workspace_items as items

router = APIRouter(prefix="/api/workspace", tags=["workspace"])

ARCHIVE_MAX_BYTES = 64 * 1024 * 1024  # the folder zip is returned as one base64 JSON body

T = TypeVar("T")


def _guard(fn: Callable[[], T]) -> T:
    try:
        return fn()
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e.args[0]) if e.args else "not found")
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class CreateNode(BaseModel):
    parent_id: str
    name: str
    kind: str
    language: str = "python"


class UpdateNode(BaseModel):
    name: str | None = None
    parent_id: str | None = None
    starred: bool | None = None


class CloneItem(BaseModel):
    name: str | None = None
    parent_id: str | None = None


class Content(BaseModel):
    content: dict[str, Any]
    base_updated_at: int | None = None  # the modified time the editor last saw; a newer save by someone else answers 409


class NewComment(BaseModel):
    cell_id: str
    text: str


class CommentState(BaseModel):
    resolved: bool


class VersionLabel(BaseModel):
    label: str | None = None


class Widget(BaseModel):
    name: str
    type: str = "text"
    default: str = ""
    choices: list[str] | None = None
    label: str | None = None
    value: str | None = None


class CellRun(BaseModel):
    op: str = "python"  # "python" runs code in the kernel; "sql" runs a statement (widgets bind to :name markers)
    code: str
    widgets: list[Widget] = []


class ImportNotebook(BaseModel):
    parent_id: str
    filename: str
    content: str
    format: str = "auto"
    name: str | None = None


# Kinds with an access list. A notebook, query, dashboard or alert inherits the list of the folder it is filed in, and a folder that of its parent.
_ACL_KINDS = frozenset({"folder", "notebook", "file", "query", "dashboard", "alert"})


def _level_for(kind: str, level: str) -> str:
    """The routes below ask in the folder vocabulary (CAN_VIEW, CAN_EDIT, CAN_MANAGE). An alert has two levels, as in Databricks: seeing it is CAN_RUN, anything stronger CAN_MANAGE."""
    return level if kind != "alert" else "CAN_RUN" if level == "CAN_VIEW" else "CAN_MANAGE"


def _resolve(principal: dict[str, Any], folder_id: str | None) -> str | None:
    """`home` in a request means the caller's own home folder (Users/<username>), created on first use."""
    return store.resolve_home(principal["username"], folder_id)


def _acl_access(principal: dict[str, Any], kind: str, item_id: str, level: str) -> None:
    """Kinds with an access list (the folder one inherits): one decision, `rbac.can_object`, as on `/api/dashboards`, `/api/queries` and `/api/alerts`. The workspace root has none."""
    if not (kind == "folder" and item_id == store.ROOT_ID):
        require_level(principal, kind, item_id, _level_for(kind, level))


def _prep_writer(principal: dict[str, Any]) -> None:
    """Creating, changing or deleting a prep flow needs catalog.write, which is what the `/api/prep` routes ask."""
    if not rbac.has_permission(principal["id"], "catalog.write"):
        raise HTTPException(status_code=403, detail="You cannot change Visual Data Prep flows: the catalog.write permission is missing from your role. A workspace administrator can grant it.")


def _prep_access(principal: dict[str, Any], kind: str, item_id: str, level: str) -> None:
    """A prep flow has no access list of its own: `prep_access` decides, as on `/api/prep` (its creator, a workspace administrator, or the folder it is filed in), and changing
    one also needs catalog.write. A flow that does not exist answers like a private one (403, 404 for an administrator)."""
    try:
        flow = prep_store.get_flow(int(item_id))
    except (ValueError, NotFound):
        if rbac.has_permission(principal["id"], "admin.manage"):
            raise HTTPException(status_code=404, detail="Flow not found") from None
        raise HTTPException(status_code=403, detail=prep_access.PRIVATE) from None
    prep_access.require(principal, flow, level)
    if level != "CAN_VIEW":
        _prep_writer(principal)


# Who decides each kind the generic item routes serve (store.KINDS and store.EXTERNAL_KINDS together). A kind that is not listed here is refused: a new kind starts closed and
# opens only when someone writes its authorizer.
_AUTHORIZERS: dict[str, Callable[[dict[str, Any], str, str, str], None]] = {**dict.fromkeys(_ACL_KINDS, _acl_access), "prep": _prep_access}


def _access(principal: dict[str, Any], kind: str, item_id: str, level: str) -> None:
    """Every generic item route asks this before it reads or changes anything: the kind's authorizer from `_AUTHORIZERS`, and a refusal (404) for a kind without one."""
    authorize = _AUTHORIZERS.get(kind)
    if authorize is None:
        raise HTTPException(status_code=404, detail=f"Unknown workspace item kind: {kind}")
    authorize(principal, kind, item_id, level)


def _node_access(principal: dict[str, Any], node_id: str, level: str) -> None:
    """`_access` for a workspace node of whatever kind it is. A node that does not exist answers like a private one (403 unless the caller administers the workspace),
    then the route's own 404, so a hidden item cannot be told from a missing one."""
    try:
        kind = store.item(node_id)["kind"]
    except LookupError:
        kind = "notebook"
    _access(principal, kind, node_id, level)


def require_into(principal: dict[str, Any], folder_id: str | None, level: str = "CAN_MANAGE") -> None:
    """Putting something in a folder needs `level` on it: creating, importing and moving need CAN_MANAGE, a clone only CAN_EDIT (Databricks folder ACLs). The one exception
    is a container the workspace owns that has no access list (Users, Git folders, a Shared whose list an administrator emptied): there everyone holds CAN_EDIT (see
    `rbac._private_item`) and files their own work."""
    if folder_id:
        try:
            workspace_owned = store.item(folder_id)["owner"] == store.SYSTEM_OWNER and not rbac.acl_restricted("folder", folder_id)
        except LookupError:
            workspace_owned = False  # an unknown folder is refused (or 404) by the access check below
        _access(principal, "folder", folder_id, "CAN_EDIT" if level == "CAN_MANAGE" and workspace_owned else level)


def _out_of(principal: dict[str, Any], kind: str, item_id: str, new_parent: str | None) -> None:
    """Moving an item to another folder also needs CAN_MANAGE on the folder it leaves."""
    old = rbac.parent_of(kind, item_id) if kind in _ACL_KINDS else None
    if new_parent is not None and old is not None and old[1] != new_parent:
        require_level(principal, "folder", old[1], "CAN_MANAGE")


def _beside(principal: dict[str, Any], kind: str, item_id: str) -> None:
    """A copy made without a destination lands next to the original, which needs CAN_EDIT on that folder (for a prep flow, the folder it is filed in)."""
    if kind == "prep":
        try:
            folder: str | None = prep_access.folder_of(prep_store.get_flow(int(item_id)))
        except (ValueError, NotFound):
            raise HTTPException(status_code=404, detail="Flow not found") from None
    else:
        parent = rbac.parent_of(kind, item_id) if kind in _ACL_KINDS else None
        folder = parent[1] if parent else None
    if folder is not None:
        require_level(principal, "folder", folder, "CAN_EDIT")


def _not_mirrored(kind: str, item_id: str) -> None:
    """A file that mirrors a file of a Git folder is renamed, moved and deleted on the Git folder page, where the working tree changes too: done here, the next pull would
    bring it back (see app.git.service)."""
    if kind == "file" and git_service.file_link_info(item_id) is not None:
        raise HTTPException(status_code=400, detail="This file belongs to a Git folder: rename, move or delete it on the Git folder page (Files)")


def _copy_into_git(copy: dict[str, Any]) -> dict[str, Any]:
    """A copy of a file made inside a Git folder is written to the working tree too, so that it is a file of the repository. When that fails, the copy is removed."""
    if copy["kind"] == "file":
        try:
            git_service.write_through(copy)
        except git_ops.GitError as e:
            store.purge(copy["id"])
            raise HTTPException(status_code=e.status, detail=str(e)) from e
    return copy


def _alert_manageable(principal: dict[str, Any], alert: dict[str, Any]) -> bool:
    """Deleting a trashed alert for good needs CAN_MANAGE on it: its creator, an administrator, or someone it was shared with at that level."""
    return rbac.can_object(principal["id"], "alert", alert["id"], "CAN_MANAGE")


def _holds(principal: dict[str, Any], level: str = "CAN_VIEW") -> store.Keep:
    """The (kind, id) filter of lists: governed kinds (alerts included) need `level` through the resolver; prep flows keep their own rules. Use it inside `rbac.bulk()`."""
    pid = principal["id"]

    def keep(kind: str, item_id: str) -> bool:
        return kind not in _ACL_KINDS or rbac.can_object(pid, kind, item_id, _level_for(kind, level))
    return keep


def _is_private(item: dict[str, Any]) -> bool:
    """True when the workspace is private and nothing shares the item: no access list of its own or from a folder it is in. The workspace's own folders are not 'private'."""
    return (item["kind"] in _ACL_KINDS and workspace_visibility.private() and not store.is_fixed(item["id"])
            and not rbac.acl_restricted(item["kind"], item["id"]))


@router.get("/tree", **paged("folders"))
def tree(principal: dict[str, Any] = Depends(current_principal)):
    with rbac.bulk():
        return {"folders": [f for f in store.tree() if rbac.can_object(principal["id"], "folder", f["id"], "CAN_VIEW")]}


@router.get("/nodes", **paged("items"))
def list_nodes(view: str = "folder", parent: str | None = None, q: str = "", kind: str = "", owner: str = "",
               sort: str = "name", order: str = "asc", recursive: bool = False, principal: dict[str, Any] = Depends(current_principal)):
    """Nodes plus the alerts, dashboards and prep flows filed in the same folder (kind alert, dashboard, prep). Items the caller may not view are left out, and so are
    their creators from `owners`. `home` as the parent is the caller's own home folder. `view=all` (administrators) lists every live item."""
    if view == "all" and not rbac.has_permission(principal["id"], "admin.manage"):
        raise HTTPException(status_code=403, detail="Listing every workspace item needs the admin.manage permission")
    store.ensure_home(principal["username"])  # alerts and prep flows are shown by the folder they are filed in: the caller's own home must exist
    if view == "folder":
        parent = _resolve(principal, parent or store.HOME_ALIAS)
        require_into(principal, parent, "CAN_VIEW")
    with rbac.bulk():
        listing = _guard(lambda: items.list_nodes(view=view, parent_id=parent, q=q, kind=kind, owner=owner, sort=sort, order=order, recursive=recursive, keep=_holds(principal), user=principal["username"]))
        manage = _holds(principal, "CAN_MANAGE") if view == "trash" else None  # what the Trash offers a person to restore or delete for good follows what they manage
        return {**listing, "items": [{**i, "private": _is_private(i), **({"can_manage": manage(i["kind"], i["id"])} if manage else {})} for i in listing["items"]]}


@router.get("/items/{kind}/{item_id}")
def get_item(kind: str, item_id: str, principal: dict[str, Any] = Depends(current_principal)):
    """Any item (folder, query, notebook, alert, dashboard, prep flow) with its breadcrumb; does not count as opening it."""
    item_id = (_resolve(principal, item_id) if kind == "folder" else item_id) or item_id
    _access(principal, kind, item_id, "CAN_VIEW")
    return _guard(lambda: items.get_item(kind, item_id, principal["username"]))


@router.patch("/items/{kind}/{item_id}")
def update_item(kind: str, item_id: str, req: UpdateNode, principal: dict[str, Any] = Depends(current_principal)):
    parent = _resolve(principal, req.parent_id)
    # A prep flow keeps its favorite on the flow itself, not per person, so starring one changes the flow.
    _access(principal, kind, item_id, "CAN_MANAGE" if req.name is not None or parent is not None else "CAN_EDIT" if kind == "prep" and req.starred is not None else "CAN_VIEW")
    if req.name is not None or parent is not None:
        _not_mirrored(kind, item_id)
    require_into(principal, parent)
    _out_of(principal, kind, item_id, parent)
    return _guard(lambda: items.update_item(kind, item_id, name=req.name, parent_id=parent, starred=req.starred, user=principal["username"]))


@router.post("/items/{kind}/{item_id}/clone")
def clone_item(kind: str, item_id: str, req: CloneItem, principal: dict[str, Any] = Depends(current_principal)):
    """The copy goes to `parent_id` or next to the original (CAN_EDIT on that folder) and holds what the caller may view of it."""
    _access(principal, kind, item_id, "CAN_EDIT" if kind == "dashboard" else "CAN_VIEW")
    if kind == "prep":
        _prep_writer(principal)  # the copy is a new flow of the caller's
    parent = _resolve(principal, req.parent_id)
    if parent:
        require_into(principal, parent, "CAN_EDIT")
    else:
        _beside(principal, kind, item_id)
    with rbac.bulk():
        copy = _guard(lambda: items.clone_item(kind, item_id, name=req.name, parent_id=parent, owner=principal["username"], keep=_holds(principal),
                                               with_secrets=kind == "alert" and rbac.can_object(principal["id"], "alert", item_id, "CAN_MANAGE")))
    return _copy_into_git(copy)


@router.post("/items/{kind}/{item_id}/trash")
def trash_item(kind: str, item_id: str, principal: dict[str, Any] = Depends(current_principal)):
    _access(principal, kind, item_id, "CAN_MANAGE")
    _not_mirrored(kind, item_id)
    item, ids = _guard(lambda: items.trash_item(kind, item_id, principal["username"]))
    for i in ids:
        manager.shutdown(i)
    return item


@router.post("/items/{kind}/{item_id}/restore")
def restore_item(kind: str, item_id: str, principal: dict[str, Any] = Depends(current_principal)):
    """Restoring puts the item back where it was trashed from, which needs CAN_MANAGE on that folder while it still exists (otherwise it returns to Home)."""
    _access(principal, kind, item_id, "CAN_MANAGE")
    origin = rbac.parent_of(kind, item_id) if kind in _ACL_KINDS and kind != "alert" else None  # an alert keeps its folder when it is trashed and restored
    if origin is not None:
        try:
            live = store.item(origin[1])["trashed_at"] is None
        except LookupError:
            live = False  # the folder is gone: the item comes back in Home
        if live:
            require_level(principal, "folder", origin[1], "CAN_MANAGE")
    return _guard(lambda: items.restore_item(kind, item_id))


@router.post("/nodes")
def create_node(req: CreateNode, principal: dict[str, Any] = Depends(current_principal)):
    def make() -> dict[str, Any]:
        parent = _resolve(principal, req.parent_id)
        items.require_folder(parent)  # also keeps user items out of the root folders
        require_into(principal, parent)
        return store.create(parent, req.name, req.kind, req.language, owner=principal["username"])
    return _guard(make)


@router.get("/nodes/{node_id}")
def get_node(node_id: str, principal: dict[str, Any] = Depends(current_principal)):
    """Fetching a notebook or query counts as opening it (feeds Recents and Popular)."""
    _node_access(principal, node_id, "CAN_VIEW")
    node = _guard(lambda: store.get_node(node_id, open_=True, user=principal["username"]))
    if node["kind"] == "notebook":  # what the editor may offer this person: edit needs CAN_EDIT and a role that writes, run needs CAN_RUN and a role that runs code
        pid = principal["id"]
        node["access"] = {"can_edit": rbac.can_object(pid, "notebook", node_id, "CAN_EDIT") and rbac.authorize_request(pid, "PUT", f"/api/workspace/nodes/{node_id}/content") is None,
                          "can_run": rbac.can_object(pid, "notebook", node_id, "CAN_RUN") and rbac.authorize_request(pid, "POST", f"/api/workspace/notebooks/{node_id}/run") is None}
    return node


@router.patch("/nodes/{node_id}")
def update_node(node_id: str, req: UpdateNode, principal: dict[str, Any] = Depends(current_principal)):
    parent = _resolve(principal, req.parent_id)
    _node_access(principal, node_id, "CAN_VIEW" if req.name is None and parent is None else "CAN_MANAGE")
    if req.name is not None or parent is not None:
        _not_mirrored(_guard(lambda: store.kind_of(node_id)), node_id)
    require_into(principal, parent)
    if parent is not None:
        _out_of(principal, _guard(lambda: store.kind_of(node_id)), node_id, parent)
    return _guard(lambda: store.update(node_id, name=req.name, parent_id=parent, starred=req.starred, user=principal["username"]))


@router.put("/nodes/{node_id}/content")
def save_content(node_id: str, req: Content, principal: dict[str, Any] = Depends(current_principal)):
    _node_access(principal, node_id, "CAN_EDIT")
    saved = _guard(lambda: store.save_content(node_id, req.content, req.base_updated_at))
    try:
        git_service.write_back(node_id, req.content)  # a notebook that lives in a Git folder is also written to its file
    except git_ops.GitError as e:
        raise HTTPException(status_code=e.status, detail=f"Saved in the workspace, but the file in the Git folder could not be updated: {e}") from e
    return saved


@router.post("/nodes/{node_id}/duplicate")
def duplicate(node_id: str, principal: dict[str, Any] = Depends(current_principal)):
    """The copy lands next to the original (CAN_EDIT on that folder) and holds what the caller may view of it."""
    _node_access(principal, node_id, "CAN_VIEW")
    kind = _guard(lambda: store.kind_of(node_id))
    _beside(principal, kind, node_id)
    with rbac.bulk():
        copy = _guard(lambda: items.duplicate(node_id, principal["username"], _holds(principal)))
    return _copy_into_git(copy)


@router.get("/nodes/{node_id}/archive")
def archive_folder(node_id: str, format: str = "ipynb", principal: dict[str, Any] = Depends(current_principal)):
    """Every notebook below a folder rendered in `format` and every file below it, zipped with the folder layout, as {filename, mime, content_base64, skipped}. Only what the
    caller may view is included. The zip travels as JSON, so the files are capped at `ARCHIVE_MAX_BYTES` together; `skipped` counts the files left out (over the cap or
    sharing a name with an exported notebook): download those one by one."""
    workspace_settings.require_enabled(workspace_settings.NOTEBOOK_EXPORT)
    _node_access(principal, node_id, "CAN_VIEW")
    with rbac.bulk():
        keep = _holds(principal)
        name, notebooks = _guard(lambda: store.notebooks_under(node_id, keep))  # only the notebooks the caller may view
        files = [f for f in _guard(lambda: store.files_below(node_id))[1] if keep("file", f["id"])]
    if not notebooks and not files:
        raise HTTPException(status_code=400, detail="this folder has no notebooks or files to download")
    buf = io.BytesIO()
    skipped, used, written = 0, 0, set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for nb in notebooks:
            try:
                text, _mime, ext = notebookio.export(nb["content"], format)
            except notebookio.NotebookFormatError as e:
                raise HTTPException(status_code=400, detail=str(e))
            written.add(f"{nb['path']}.{ext}")
            z.writestr(f"{name}/{nb['path']}.{ext}", text)
        for f in files:
            if f["path"] in written or used + (f["size"] or 0) > ARCHIVE_MAX_BYTES:
                skipped += 1
                continue
            try:
                _node, blob = store.file_blob(f["id"])
            except LookupError:
                skipped += 1
                continue
            used += f["size"] or 0
            z.write(blob, f"{name}/{f['path']}")
    return {"filename": f"{name}.zip", "mime": "application/zip", "content_base64": base64.b64encode(buf.getvalue()).decode("ascii"), "skipped": skipped}


@router.delete("/nodes/{node_id}")
def delete_permanently(node_id: str, principal: dict[str, Any] = Depends(current_principal)):
    """Deletes a trashed node for good, a trashed dashboard or a trashed alert; a query's visualizations, comments and versions go with it."""
    alert = alerts.get_any(node_id)
    if alert is not None and not _alert_manageable(principal, alert):
        raise HTTPException(status_code=403, detail="Only someone who can manage an alert can delete it for good")
    if alert is None:
        if dashboards.is_trashed(node_id):
            _access(principal, "dashboard", node_id, "CAN_MANAGE")
        else:
            _node_access(principal, node_id, "CAN_MANAGE")
    ids, deleted = _guard(lambda: items.delete_permanently(node_id))
    for i in ids:
        manager.shutdown(i)
    return {"deleted": deleted}


@router.delete("/trash")
def empty_trash(principal: dict[str, Any] = Depends(current_principal)):
    """Deletes for good the trashed items the caller manages (dashboards included) and the trashed alerts they created (administrators: every alert)."""
    with rbac.bulk():
        ids, deleted = items.empty_trash(_holds(principal, "CAN_MANAGE"), lambda alert: _alert_manageable(principal, alert))
    for i in ids:
        manager.shutdown(i)
    return {"deleted": deleted}


@router.get("/nodes/{node_id}/versions", **bounded("at most MAX_VERSIONS (100) versions per notebook: store._snapshot deletes the oldest on every insert"))
def versions(node_id: str, principal: dict[str, Any] = Depends(current_principal)):
    _node_access(principal, node_id, "CAN_VIEW")
    return {"versions": _guard(lambda: store.list_versions(node_id))}


@router.post("/nodes/{node_id}/versions")
def create_version(node_id: str, req: VersionLabel, principal: dict[str, Any] = Depends(current_principal)):
    _node_access(principal, node_id, "CAN_EDIT")
    return _guard(lambda: store.create_version(node_id, req.label))


@router.get("/nodes/{node_id}/versions/{version_id}")
def get_version(node_id: str, version_id: int, principal: dict[str, Any] = Depends(current_principal)):
    _node_access(principal, node_id, "CAN_VIEW")
    return _guard(lambda: store.get_version(node_id, version_id))


@router.delete("/nodes/{node_id}/versions/{version_id}")
def delete_version(node_id: str, version_id: int, principal: dict[str, Any] = Depends(current_principal)):
    _node_access(principal, node_id, "CAN_EDIT")
    _guard(lambda: store.delete_version(node_id, version_id))
    return {"deleted": True}


@router.delete("/nodes/{node_id}/versions")
def clear_versions(node_id: str, principal: dict[str, Any] = Depends(current_principal)):
    """Clears the whole version history (it cannot be recovered); the notebook or query itself is untouched."""
    _node_access(principal, node_id, "CAN_EDIT")
    return {"cleared": _guard(lambda: store.clear_versions(node_id))}


@router.post("/nodes/{node_id}/versions/{version_id}/restore")
def restore_version(node_id: str, version_id: int, principal: dict[str, Any] = Depends(current_principal)):
    _node_access(principal, node_id, "CAN_EDIT")
    restored = _guard(lambda: store.restore_version(node_id, version_id))
    try:
        git_service.write_back(node_id, restored["content"])  # a notebook that lives in a Git folder is also written to its file
    except git_ops.GitError as e:
        raise HTTPException(status_code=e.status, detail=f"Restored in the workspace, but the file in the Git folder could not be updated: {e}") from e
    return restored


def _notebook(principal: dict[str, Any], node_id: str, level: str) -> None:
    """The caller needs `level` on the notebook (a hidden or unknown id answers 403 before anything is said about its kind), and the node must be a notebook."""
    _node_access(principal, node_id, level)
    if _guard(lambda: store.kind_of(node_id)) != "notebook":
        raise HTTPException(status_code=400, detail="not a notebook")


@router.get("/notebooks/{node_id}/export")
def export_notebook(node_id: str, format: str = "ipynb", principal: dict[str, Any] = Depends(current_principal)):
    """The notebook rendered in `format` (ipynb, py, sql or databricks) as {filename, mime, content}."""
    workspace_settings.require_enabled(workspace_settings.NOTEBOOK_EXPORT)
    _notebook(principal, node_id, "CAN_VIEW")
    node = _guard(lambda: store.get_node(node_id))
    try:
        text, mime, ext = notebookio.export(node["content"], format)
    except notebookio.NotebookFormatError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"filename": f"{node['name']}.{ext}", "mime": mime, "content": text}


@router.post("/notebooks/import", status_code=201)
def import_notebook(req: ImportNotebook, principal: dict[str, Any] = Depends(current_principal)):
    """Creates a notebook from an .ipynb, jupytext percent .py, percent .sql or Databricks source file."""
    try:
        content, warnings, fmt = notebookio.parse(req.content, req.filename, req.format)
    except notebookio.NotebookFormatError as e:
        raise HTTPException(status_code=400, detail=str(e))
    base = (req.name or notebookio.stem(req.filename)).strip() or "Imported notebook"

    def create() -> dict[str, Any]:
        parent = _resolve(principal, req.parent_id)
        items.require_folder(parent)  # also keeps user items out of the root folders
        require_into(principal, parent)
        for n in range(1, 100):
            try:
                return store.create(parent, base if n == 1 else f"{base} ({n})", "notebook", content["language"], content=content, owner=principal["username"])
            except FileExistsError:
                continue
        raise FileExistsError(f"too many notebooks named '{base}' in this folder")

    node = _guard(create)
    return {"node": node, "warnings": warnings, "format": fmt, "cells": len(content["cells"])}


@router.post("/notebooks/{node_id}/run", dependencies=[Depends(require("code.execute"))])
def run_cell(node_id: str, req: CellRun, request: Request, principal: dict[str, Any] = Depends(current_principal)):
    """Runs one cell in the caller's kernel for this notebook and streams newline-delimited JSON events (see kernel/worker.py).
    Every user gets their own kernel, and the cell runs as the server's OS user (see kernel/README.md), hence `code.execute`."""
    _notebook(principal, node_id, "CAN_RUN")
    if req.op not in ("python", "sql"):
        raise HTTPException(status_code=400, detail="op must be python or sql")
    who = getattr(request.state, "principal", None)  # set by the auth middleware when authentication is enabled
    credential = tokens.mint_kernel_credential(who["id"]) if who else None
    try:
        pip = magics.pip_line(req.code) if req.op == "python" else None  # a %pip cell is run by the platform, not sent to the kernel as code
        code = req.code if pip is not None else magics.python_source(req.code, node_id, principal["id"]) if req.op == "python" else req.code
    except magics.ShellRefused as e:  # an ordinary failed cell, answered before a kernel exists for it
        refusal = {"event": "done", "result": None, "duration_ms": 0, "widget_defs": [], "widgets_removed": [],
                   "error": {"ename": "PermissionError", "evalue": str(e), "traceback": f"PermissionError: {e}"}}
        return StreamingResponse([json.dumps(refusal) + "\n"], media_type="application/x-ndjson")
    except magics.MagicError as e:  # a %pip cell that shares its cell with other code
        refusal = {"event": "done", "result": None, "duration_ms": 0, "widget_defs": [], "widgets_removed": [],
                   "error": {"ename": "PipError", "evalue": str(e), "traceback": f"PipError: {e}"}}
        return StreamingResponse([json.dumps(refusal) + "\n"], media_type="application/x-ndjson")
    payload = {"op": "pip" if pip is not None else req.op, "code": code, "credential": credential, "context": f"notebook {node_id}",
               "widgets": [w.model_dump() for w in req.widgets]}
    if pip is not None:
        payload["principal"] = {"id": principal["id"], "username": principal["username"]}
        payload["folder_id"] = _guard(lambda: store.get_node(node_id))["parent_id"] or ""
    events = manager.execute_stream(node_id, payload, internal_api_url(request.scope.get("server")), owner=_kernel_owner(request))
    return StreamingResponse((json.dumps(e) + "\n" for e in events), media_type="application/x-ndjson")


class ChildRun(BaseModel):
    path: str
    timeout_seconds: int = 0
    arguments: dict[str, str] = {}
    context: str = ""


MAX_CHILD_DEPTH = 5


@router.get("/notebooks/{node_id}/comments", **paged("comments"))
def list_comments(node_id: str, principal: dict[str, Any] = Depends(current_principal)):
    _notebook(principal, node_id, "CAN_VIEW")
    return {"comments": _guard(lambda: store.list_comments(node_id))}


@router.post("/notebooks/{node_id}/comments", status_code=201)
def add_comment(node_id: str, req: NewComment, principal: dict[str, Any] = Depends(current_principal)):
    """Anyone who can read the notebook may comment (Databricks: CAN READ); the author is the caller."""
    _notebook(principal, node_id, "CAN_VIEW")
    return _guard(lambda: store.add_comment(node_id, req.cell_id, req.text, principal["username"]))


@router.post("/notebooks/{node_id}/comments/{comment_id}/resolve")
def resolve_comment(node_id: str, comment_id: str, req: CommentState, principal: dict[str, Any] = Depends(current_principal)):
    _notebook(principal, node_id, "CAN_VIEW")
    return _guard(lambda: store.resolve_comment(node_id, comment_id, req.resolved))


@router.delete("/notebooks/{node_id}/comments/{comment_id}")
def delete_comment(node_id: str, comment_id: str, principal: dict[str, Any] = Depends(current_principal)):
    """The author deletes their own comment; CAN_MANAGE (administrators hold it everywhere) deletes anyone's."""
    _notebook(principal, node_id, "CAN_VIEW")
    if _guard(lambda: store.comment_author(node_id, comment_id)) != principal["username"] and not rbac.can_object(principal["id"], "notebook", node_id, "CAN_MANAGE"):
        raise HTTPException(status_code=403, detail="Only the author of a comment or someone who can manage the notebook can delete it")
    _guard(lambda: store.delete_comment(node_id, comment_id))
    return {"deleted": True}


@router.post("/notebooks/run-child", dependencies=[Depends(require("code.execute"))])
def run_child(req: ChildRun, principal: dict[str, Any] = Depends(current_principal)):
    """`dbutils.notebook.run(path, timeout_seconds, arguments)`: runs another notebook to the end in its own fresh kernel as the caller and returns the
    value it handed to `dbutils.notebook.exit` (empty when it did not). Only a kernel cell calls this; `context` names the calling notebook."""
    depth_found = re.search(r"run-child:(\d+)$", req.context)
    depth = int(depth_found.group(1)) if depth_found else 0
    if depth >= MAX_CHILD_DEPTH:
        raise HTTPException(status_code=400, detail=f"dbutils.notebook.run is nested more than {MAX_CHILD_DEPTH} levels deep")
    if req.timeout_seconds < 0:
        raise HTTPException(status_code=400, detail="timeout_seconds must be 0 (no limit) or more")
    caller = re.match(r"^notebook ([A-Za-z0-9_-]+)", req.context)

    def find() -> dict[str, Any]:
        base = store.home_for(principal["username"])
        if caller:
            try:
                base = store.get_node(caller.group(1))["parent_id"]
            except LookupError:
                pass
        return store.find_by_path(req.path, base, store.home_for(principal["username"]))

    try:
        node = find()
    except LookupError:
        raise HTTPException(status_code=404, detail=f"No notebook found at '{req.path}'")
    if node["kind"] != "notebook" or not rbac.can_object(principal["id"], "notebook", node["id"], "CAN_VIEW"):
        raise HTTPException(status_code=404, detail=f"No notebook found at '{req.path}'")  # CAN READ is enough to run via notebook workflows; an item the caller cannot see answers like a missing one
    content = _guard(lambda: store.get_node(node["id"]))["content"] or {"cells": []}
    deadline = time.monotonic() + req.timeout_seconds if req.timeout_seconds else None
    out: dict[str, Any] = {}
    ok, error = notebook_run.run_content(node["name"], content, lambda _line: None, lambda: deadline is not None and time.monotonic() > deadline,
                                         req.arguments, node["id"], principal["id"], f"notebook {node['id']} run-child:{depth + 1}", out)
    if not ok:
        if error == "Cancelled":
            raise HTTPException(status_code=408, detail=f"The notebook run timed out after {req.timeout_seconds} seconds")
        raise HTTPException(status_code=400, detail=f"The notebook run failed: {error}")
    return {"exit": out.get("exit", "")}


def _kernel_owner(request: Request) -> str:
    who = getattr(request.state, "principal", None)
    return who["id"] if who else ""


@router.get("/notebooks/{node_id}/kernel")
def kernel_status(node_id: str, request: Request, principal: dict[str, Any] = Depends(current_principal)):
    _notebook(principal, node_id, "CAN_VIEW")
    return manager.status(node_id, _kernel_owner(request))


@router.get("/notebooks/{node_id}/kernel/variables", **paged("variables", ident=("name",)), dependencies=[Depends(require("code.execute"))])
def kernel_variables(node_id: str, request: Request, principal: dict[str, Any] = Depends(current_principal)):
    """The caller's own kernel only (kernels are per notebook and user), and only for roles that may run code."""
    _notebook(principal, node_id, "CAN_RUN")
    return manager.variables(node_id, _kernel_owner(request))


@router.post("/notebooks/{node_id}/kernel/interrupt", dependencies=[Depends(require("code.execute"))])
def kernel_interrupt(node_id: str, request: Request, principal: dict[str, Any] = Depends(current_principal)):
    _notebook(principal, node_id, "CAN_RUN")
    return {"interrupted": manager.interrupt(node_id, _kernel_owner(request))}


@router.post("/notebooks/{node_id}/kernel/restart")
def kernel_restart(node_id: str, request: Request, principal: dict[str, Any] = Depends(current_principal)):
    _notebook(principal, node_id, "CAN_RUN")
    owner = _kernel_owner(request)
    manager.shutdown(node_id, owner)
    return manager.status(node_id, owner)
