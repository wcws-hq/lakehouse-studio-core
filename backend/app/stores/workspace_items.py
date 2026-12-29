# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workspace items of every kind behind one interface.

Folders, notebooks and queries are workspace nodes (stores/workspace.py). Alerts, dashboards and visual data prep flows are
owned by their own stores and listed next to the nodes; the folder one is filed in is kept in the workspace `placements`
table (no placement, or a placement whose folder is gone, means Home).
Errors are plain builtins: LookupError (404), FileExistsError (409), ValueError (400).
"""
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Callable, Iterator

from app.ingest.errors import Conflict, NotFound
from app import dashboard_lifecycle
from app.stores import alerts, dashboards, prep, query_assets, workspace

EXTERNAL = workspace.EXTERNAL_KINDS
_ITEM_SORT: dict[str, Callable[[dict[str, Any]], Any]] = {
    "name": lambda i: i["name"].lower(), "kind": lambda i: i["kind"], "owner": lambda i: i["owner"],
    "created_at": lambda i: i["created_at"], "updated_at": lambda i: i["updated_at"], "trashed_at": lambda i: i["trashed_at"] or 0,
    "size": lambda i: i.get("size") or 0,
}


@contextmanager
def _prep_errors() -> Iterator[None]:
    try:
        yield
    except NotFound as e:
        raise LookupError(str(e)) from e
    except Conflict as e:
        raise FileExistsError(str(e)) from e


def _ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp() * 1000)


def _flow_id(ref_id: str) -> int:
    try:
        return int(ref_id)
    except ValueError:
        raise LookupError("not found") from None


# ---------------------------------------------------------------- items owned by other stores

def _parent(kind: str, ref_id: str, trashed: bool, index: dict[str, dict[str, Any]], places: dict[tuple[str, str], str], owner: str) -> str:
    """The folder an item is listed in: where it was filed, else the home folder of its owner (Unassigned when no person is recorded)."""
    pid = places.get((kind, ref_id))
    if pid is None or pid not in index:
        return workspace.default_parent(owner)
    if trashed and index[pid]["trashed_at"] is not None:
        return workspace.default_parent(owner)  # restoring puts it back in the owner's home when its folder is itself in the trash
    return pid


def _external(kind: str, record: dict[str, Any], index: dict[str, dict[str, Any]], places: dict[tuple[str, str], str]) -> dict[str, Any]:
    """The listing item of an alert, dashboard or prep flow (`record` is the owning store's row)."""
    if kind == "alert":
        ref, starred = record["id"], record.get("favorite", False)  # the asking person's star, set by the callers below (none in the trash listing)
        created, updated = _ms(record["created_at"]), _ms(record["updated_at"])
        trashed = _ms(record["trashed_at"]) if record.get("trashed_at") else None
    elif kind == "dashboard":
        ref, starred, created, updated, trashed = record["id"], record["starred"], record["created_at"], record["updated_at"], record["trashed_at"]
    else:
        ref, starred, created, updated, trashed = str(record["id"]), record["favorite"], record["created_at"], record["updated_at"], None
    pid = _parent(kind, ref, trashed is not None, index, places, record["owner"])
    folder = workspace.folder_path(index, pid) if pid in index else f"/{workspace.ROOTS[workspace.USERS_ID]}/{record['owner']}"  # a home folder nobody opened yet has no row
    item = {"id": ref, "parent_id": pid, "name": record["name"], "kind": kind, "language": None, "owner": record["owner"],
            "created_at": created, "updated_at": updated, "opened_at": record.get("opened_at"), "open_count": record.get("open_count", 0),
            "starred": starred, "trashed_at": trashed, "path": f"{folder}/{record['name']}", "is_root": False}
    if trashed is not None:
        item["origin_path"] = folder
    return item


def _all_externals(user: str | None = None) -> list[dict[str, Any]]:
    index, places = workspace.folder_index(), workspace.placements()
    stars = alerts.starred(user) if user else set()
    out = [_external("alert", {**a, "favorite": a["id"] in stars}, index, places) for a in [*alerts.list_all(text=None, state=None, owner=None), *alerts.list_trashed()]]
    out += [_external("dashboard", d, index, places) for d in [*dashboards.list_dashboards(user=user), *dashboards.list_trashed()]]
    out += [_external("prep", f, index, places) for f in prep.list_flows()]
    return [i for i in out if i["trashed_at"] is not None or index[i["parent_id"]]["trashed_at"] is None]


def _one_external(kind: str, ref_id: str, user: str | None = None) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    index, places = workspace.folder_index(), workspace.placements()
    if kind == "alert":
        record = alerts.get_any(ref_id)
        if record is None:
            raise LookupError("alert not found")
        record = {**record, "favorite": bool(user) and ref_id in alerts.starred(user)}  # type: ignore[arg-type]
    elif kind == "dashboard":
        record = dashboards.summary(ref_id, user, trashed=True)
    else:
        with _prep_errors():
            record = prep.get_flow(_flow_id(ref_id))
    return _external(kind, record, index, places), index


def _chain(index: dict[str, dict[str, Any]], folder_id: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    cur: str | None = folder_id
    while cur is not None and cur in index:
        out.append({"id": cur, "name": index[cur]["name"]})
        cur = index[cur]["parent_id"]
    return out[::-1]


def require_folder(folder_id: str) -> None:
    folder = workspace.item(folder_id)
    if folder["kind"] != "folder" or folder["trashed_at"] is not None or folder_id == workspace.ROOT_ID:
        raise ValueError("target is not a folder")
    if folder_id == workspace.GIT_ID:
        raise ValueError("Git folders are added by cloning a repository: Create > Git folder")
    if folder_id == workspace.USERS_ID:
        raise ValueError("The Users folder only holds home folders: put this in your Home or in Shared")


# ---------------------------------------------------------------- listing

def _gate(i: dict[str, Any]) -> tuple[str, str]:
    """What decides whether a listed item is shown: a dashboard or alert its own access, a prep flow (no access list) the folder it is filed in."""
    return (i["kind"], i["id"]) if i["kind"] in ("dashboard", "alert") else ("folder", i["parent_id"])


def list_nodes(*, view: str = "folder", parent_id: str | None = None, q: str = "", kind: str = "", owner: str = "",
               sort: str = "name", order: str = "asc", recursive: bool = False, keep: workspace.Keep | None = None, user: str | None = None) -> dict[str, Any]:
    """workspace.list_nodes plus the alerts, dashboards and prep flows that belong in the same listing. `keep` (kind, id) drops what the caller may not see, and the
    `owners` facet is the creators of what is left in the scope (before the `owner` filter)."""
    listing = workspace.list_nodes(view=view, parent_id=parent_id, q=q, kind=kind, owner=owner, sort=sort, order=order, recursive=recursive, keep=keep, user=user)
    if kind not in ("", *EXTERNAL):
        return listing
    if view == "folder":
        folder = parent_id or workspace.ROOT_ID
        scope = workspace.folder_scope(folder) if recursive else ({folder} if folder != workspace.ROOT_ID else set())
        found = [i for i in _all_externals(user) if i["trashed_at"] is None and i["parent_id"] in scope]
    elif view == "favorites":
        found = [i for i in _all_externals(user) if i["trashed_at"] is None and i["starred"]]
    elif view == "all":
        found = [i for i in _all_externals(user) if i["trashed_at"] is None]
    else:
        found = [i for i in _all_externals(user) if i["trashed_at"] is not None]
    needle = q.strip().lower()
    wanted = [o for o in owner.split(",") if o]
    in_scope = [i for i in found if (not kind or i["kind"] == kind) and (not needle or needle in i["name"].lower()) and (keep is None or keep(*_gate(i)))]
    found = [i for i in in_scope if not wanted or i["owner"] in wanted]
    owners = sorted(set(listing["owners"]) | {i["owner"] for i in in_scope})
    if not found:
        return {**listing, "owners": owners}
    items = listing["items"] + found
    items.sort(key=lambda i: i["id"])  # unique tiebreaker: a page boundary must fall the same way on every request
    items.sort(key=lambda i: i["name"].lower())
    items.sort(key=_ITEM_SORT[sort], reverse=order == "desc")
    items.sort(key=lambda i: i["kind"] != "folder")
    return {**listing, "items": items, "owners": owners}


def get_item(kind: str, ref_id: str, user: str | None = None) -> dict[str, Any]:
    """Any item (trashed ones too) with its breadcrumb; with `user`, a node's star and last-opened time are that person's."""
    if kind in workspace.KINDS:
        return workspace.item(ref_id, kind, user)
    if kind not in EXTERNAL:
        raise ValueError(f"unknown kind: {kind}")
    item, index = _one_external(kind, ref_id, user)
    return {**item, "breadcrumb": [*_chain(index, item["parent_id"]), {"id": item["id"], "name": item["name"]}]}


# ---------------------------------------------------------------- change

def _node_kind_is(ref_id: str, kind: str) -> None:
    if workspace.kind_of(ref_id) != kind:
        raise LookupError("not found")


def update_item(kind: str, ref_id: str, *, name: str | None = None, parent_id: str | None = None,
                starred: bool | None = None, user: str | None = None) -> dict[str, Any]:
    if kind in workspace.KINDS:
        _node_kind_is(ref_id, kind)
        workspace.update(ref_id, name=name, parent_id=parent_id, starred=starred, user=user)
        return get_item(kind, ref_id, user)
    if kind not in EXTERNAL:
        raise ValueError(f"unknown kind: {kind}")
    if name is not None:
        name = workspace.clean_name(name)
    if parent_id is not None:
        require_folder(parent_id)
    if kind == "alert":
        if alerts.get(ref_id) is None:
            raise LookupError("alert not found")
        fields: dict[str, Any] = {}
        if name is not None:
            if len(name) > alerts.NAME_MAX:
                raise ValueError(f"alert names are at most {alerts.NAME_MAX} characters")
            fields["name"] = name
        if fields:
            alerts.update(ref_id, fields)
        if starred is not None:
            if user is None:
                raise ValueError("a favorite belongs to a person")
            alerts.set_starred(user, ref_id, starred)
    elif kind == "dashboard":
        dashboards.update(ref_id, name=name, starred=starred, user=user)
    else:
        fid = _flow_id(ref_id)
        with _prep_errors():
            if name is not None:
                prep.rename_flow(fid, name)
            if starred is not None:
                prep.set_favorite(fid, starred)
            if name is None and starred is None:
                prep.get_flow(fid)
    if parent_id is not None:
        workspace.place(kind, ref_id, parent_id)
    return get_item(kind, ref_id, user)


def clone_item(kind: str, ref_id: str, *, owner: str, name: str | None = None, parent_id: str | None = None, keep: workspace.Keep | None = None,
               with_secrets: bool = False) -> dict[str, Any]:
    """Copies an item into `parent_id` (default: the folder of the original) as `name` (default: "<name> (copy)"). The copy belongs to `owner`, the person who made it.
    A folder is copied with what `keep` (kind, id) accepts below it, so a copy never carries items its maker may not view. An alert copy carries the destination URLs
    the original's creator typed in (they hold secrets) only when `with_secrets` says the maker may manage the original."""
    src = get_item(kind, ref_id)
    if src["trashed_at"] is not None:
        raise LookupError("not found")
    explicit = name is not None
    name = workspace.clean_name(name) if name is not None else f"{src['name']} (copy)"
    folder = parent_id or src["parent_id"]
    if folder is None:
        raise ValueError("this item cannot be copied")
    require_folder(folder)
    if kind in workspace.KINDS:
        copy, queries = workspace.clone(ref_id, name, folder, owner, keep)
        for old_id, new_id in queries:
            for viz in query_assets.list_visualizations(old_id):
                query_assets.create_visualization(new_id, viz["name"], viz["type"], viz["config"])
        return get_item(kind, copy["id"])
    if kind == "alert":
        a = alerts.get(ref_id)
        if a is None:
            raise LookupError("alert not found")
        if len(name) > alerts.NAME_MAX:
            if explicit:
                raise ValueError(f"alert names are at most {alerts.NAME_MAX} characters")
            name = name[:alerts.NAME_MAX]
        created = alerts.create(
            name=name, query_id=a["query_id"], column_name=a["column_name"], aggregation=a["aggregation"], operator=a["operator"],
            threshold=a["threshold"], empty_state=a["empty_state"], schedule_cron=a["schedule_cron"], schedule_timezone=a["schedule_timezone"], paused=True,
            owner=owner, notify_subject=a["notify_subject"], notify_body=a["notify_body"], notify_frequency=a["notify_frequency"],
            retrigger_seconds=a["retrigger_seconds"], notify_on_ok=a["notify_on_ok"], subscribers=a["subscribers"], warehouse_id=a["warehouse_id"],
            threshold_column=a["threshold_column"], threshold_aggregation=a["threshold_aggregation"])
        alerts.set_linked_destinations(created["id"], alerts.linked_destination_ids(ref_id))
        if with_secrets:
            for d in alerts.destinations(ref_id, with_url=True):
                alerts.add_destination(created["id"], d["label"], d["url"])
        new_id = created["id"]
    elif kind == "dashboard":
        new_id = dashboards.update(dashboards.duplicate(ref_id, owner=owner)["id"], name=name)["id"]
    else:
        with _prep_errors():
            flow = prep.get_flow(_flow_id(ref_id))
            new_id = str(prep.create_flow(name, flow["engine"], flow["graph"], owner=owner)["id"])
    workspace.place(kind, new_id, folder)
    return get_item(kind, new_id)


def duplicate(node_id: str, owner: str, keep: workspace.Keep | None = None) -> dict[str, Any]:
    """Copy of a folder, notebook or query next to the original, named "<name> (copy)" (numbered when taken), belonging to `owner`. A folder is copied with what `keep` accepts."""
    if workspace.is_fixed(node_id):
        raise ValueError("root and home folders cannot be duplicated")
    src = workspace.item(node_id)
    if src["trashed_at"] is not None:
        raise LookupError("not found")
    name = workspace.unique_name(src["parent_id"], f"{src['name']} (copy)")
    return clone_item(src["kind"], node_id, name=name, parent_id=src["parent_id"], owner=owner, keep=keep)


def trash_item(kind: str, ref_id: str, by: str = "") -> tuple[dict[str, Any], list[str]]:
    """Moves an item to the trash. `by` is who did it (a dashboard keeps it). Returns the item and the ids of every workspace node affected (to stop their kernels)."""
    if kind in workspace.KINDS:
        _node_kind_is(ref_id, kind)
        ids = workspace.trash(ref_id)
        return get_item(kind, ref_id), ids
    if kind not in EXTERNAL:
        raise ValueError(f"unknown kind: {kind}")
    if kind == "dashboard":
        dashboard_lifecycle.trash(ref_id, by)
        return get_item(kind, ref_id), []
    if kind != "alert":
        raise ValueError(f"not supported for {kind}")
    if not alerts.trash(ref_id):
        raise LookupError("alert not found")
    return get_item(kind, ref_id), []


def restore_item(kind: str, ref_id: str) -> dict[str, Any]:
    if kind in workspace.KINDS:
        if workspace.item(ref_id)["kind"] != kind:
            raise LookupError("not found")
        workspace.restore(ref_id)
        return get_item(kind, ref_id)
    if kind not in EXTERNAL:
        raise ValueError(f"unknown kind: {kind}")
    if kind == "dashboard":
        return _restore_dashboard(ref_id)
    if kind != "alert":
        raise ValueError(f"not supported for {kind}")
    return _restore_alert(ref_id)


def _restore_dashboard(dash_id: str) -> dict[str, Any]:
    if not dashboards.is_trashed(dash_id):
        raise LookupError("dashboard not found in the trash")
    index, places = workspace.folder_index(), workspace.placements()
    pid = places.get(("dashboard", dash_id))
    if pid is not None and (pid not in index or index[pid]["trashed_at"] is not None):
        workspace.unplace("dashboard", dash_id)  # its folder is gone or trashed: back to Home
    dashboard_lifecycle.restore(dash_id)
    return get_item("dashboard", dash_id)


def _restore_alert(alert_id: str) -> dict[str, Any]:
    alert = alerts.get_any(alert_id)
    if alert is None or not alert["trashed_at"]:
        raise LookupError("alert not found in the trash")
    index, places = workspace.folder_index(), workspace.placements()
    pid = places.get(("alert", alert_id))
    if pid is not None and (pid not in index or index[pid]["trashed_at"] is not None):
        workspace.unplace("alert", alert_id)  # its folder is gone or trashed: back to Home
    alerts.restore(alert_id)
    return get_item("alert", alert_id)


def delete_permanently(item_id: str) -> tuple[list[str], int]:
    """Deletes a trashed node (with its subtree and query assets), a trashed alert or a trashed dashboard. Returns (node ids, number deleted)."""
    try:
        ids = workspace.delete_permanently(item_id)
        return ids, len(ids)
    except LookupError:
        if dashboards.is_trashed(item_id):
            dashboard_lifecycle.purge(item_id)
            return [], 1
        alert = alerts.get_any(item_id)
        if alert is None or not alert["trashed_at"]:
            raise
        alerts.delete(item_id)
        workspace.unplace("alert", item_id)
        return [], 1


def empty_trash(keep: workspace.Keep | None = None, keep_alert: Callable[[dict[str, Any]], bool] | None = None) -> tuple[list[str], int]:
    """Deletes for good what is in the trash. `keep` (kind, id) picks the trashed nodes and dashboards, `keep_alert` (the alert record) the trashed alerts; None takes all."""
    ids = workspace.empty_trash(keep)
    trashed = [a for a in alerts.list_trashed() if keep_alert is None or keep_alert(a)]
    for a in trashed:
        alerts.delete(a["id"])
        workspace.unplace("alert", a["id"])
    gone = [d for d in dashboards.list_trashed() if keep is None or keep("dashboard", d["id"])]
    for d in gone:
        dashboard_lifecycle.purge(d["id"])
    return ids, len(ids) + len(trashed) + len(gone)


TRASH_DAYS = 30  # Databricks deletes the contents of the Trash for good after 30 days


def purge_expired(now_ms: int | None = None) -> int:
    """Deletes for good every trashed item older than `TRASH_DAYS` (nodes with what is below them, alerts and dashboards). Returns the number deleted; running it again finds nothing."""
    now = now_ms if now_ms is not None else int(datetime.now().timestamp() * 1000)
    cutoff = now - TRASH_DAYS * 24 * 3600 * 1000
    ids = workspace.purge_trashed_before(cutoff)
    workspace.sweep_blobs()  # content that no file row points at any more (an upload that died, a save that was replaced)
    old = [a for a in alerts.list_trashed() if _ms(a["trashed_at"]) < cutoff]
    for a in old:
        alerts.delete(a["id"])
        workspace.unplace("alert", a["id"])
    stale = [d for d in dashboards.list_trashed() if d["trashed_at"] < cutoff]
    for d in stale:
        dashboard_lifecycle.purge(d["id"])
    return len(ids) + len(old) + len(stale)
