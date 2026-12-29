# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Saved queries, as a facade over workspace nodes of kind "query" (stores/workspace.py).

A query is a workspace node whose content JSON is {"sql", "engine", "schema_name", "parameters", "tags"}; the favorite flag
is the node's star. Queries are created in the home folder of their owner unless a folder is given. Deleting a query moves it to the
workspace Trash (its visualizations, comments and versions are removed when it is deleted from there).
Errors are the workspace store's builtins: LookupError, FileExistsError (name taken in the folder), ValueError.
"""
from datetime import datetime, timezone
from typing import Any

from app.stores import workspace

_CONTENT_FIELDS = {"statement": "sql", "engine": "engine", "schema_name": "schema_name", "parameters": "parameters", "tags": "tags"}
_METADATA_ONLY = {"favorite", "tags"}  # favoriting and tagging are not edits of the query, so they leave the modified time alone


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds")


def _title(name: str) -> str:
    return name.strip().replace("/", "-")


def _facade(node: dict[str, Any]) -> dict[str, Any]:
    content = node["content"] or {}
    return {
        "id": node["id"], "name": node["name"], "statement": content.get("sql", ""), "engine": content.get("engine"),
        "schema_name": content.get("schema_name"), "parameters": content.get("parameters") or {}, "owner": node["owner"],
        "favorite": node["starred"], "created_at": _iso(node["created_at"]), "updated_at": _iso(node["updated_at"]),
        "tags": content.get("tags") or [], "parent_id": node["parent_id"], "path": node["path"],
    }


def create(*, name: str, statement: str, engine: str | None, schema_name: str | None, parameters: dict[str, Any],
           owner: str, tags: list[str] | None = None, parent_id: str | None = None) -> dict[str, Any]:
    """Creates the query in `parent_id` (default: the home folder of `owner`). A name already used in the folder gets a number appended."""
    folder = parent_id or workspace.home_for(owner)
    title = _title(name)
    if not title:
        raise ValueError("name is required")
    node = workspace.create(
        folder, workspace.unique_name(folder, title), "query", owner=owner,
        content={"sql": statement, "engine": engine, "schema_name": schema_name, "parameters": parameters, "tags": tags or []})
    return get(node["id"])  # type: ignore[return-value]


def get(query_id: str, user: str | None = None, *, opened: bool = False) -> dict[str, Any] | None:
    """The query; `favorite` is `user`'s own star (False without a user). `opened` counts it as `user` opening it in the editor (their Recents, the workspace Popular count)."""
    try:
        node = workspace.get_node(query_id, user=user)
        if opened and node["kind"] == "query":
            node = workspace.get_node(query_id, open_=True, user=user)
    except LookupError:
        return None
    return _facade(node) if node["kind"] == "query" else None


def list_all(*, text: str | None, owner: "str | list[str] | None", favorite: bool, modified_since: str | None,
             tags: list[str] | None = None, sort: str = "relevance", descending: bool = True, keep: workspace.Keep | None = None,
             user: str | None = None) -> list[dict[str, Any]]:
    """Saved queries (the ones `keep` accepts, when given). `sort` is relevance (name matches of `text` first, then newest edit), name, modified or created."""
    owners = [owner] if isinstance(owner, str) else list(owner or [])
    since = int(datetime.fromisoformat(modified_since).timestamp() * 1000) if modified_since else None
    nodes = workspace.list_queries(text=text, owners=owners, starred=favorite, modified_since=since, tags=tags or [],
                                   sort=sort, descending=descending, keep=keep, user=user)
    return [_facade(n) for n in nodes]


def all_tags(keep: workspace.Keep | None = None) -> list[str]:
    return workspace.query_tags(keep)


def owners(keep: workspace.Keep | None = None) -> list[str]:
    return workspace.query_owners(keep)


def update(query_id: str, fields: dict[str, Any], user: str | None = None) -> dict[str, Any] | None:
    unknown = set(fields) - {"name", "favorite", *_CONTENT_FIELDS}
    if unknown:
        raise KeyError(sorted(unknown)[0])
    if get(query_id) is None:
        return None
    if "name" in fields or "favorite" in fields:
        workspace.update(query_id, name=_title(fields["name"]) if "name" in fields else None,
                         starred=fields["favorite"] if "favorite" in fields else None, user=user)
    patch = {_CONTENT_FIELDS[k]: v for k, v in fields.items() if k in _CONTENT_FIELDS}
    if patch:
        workspace.patch_content(query_id, patch, touch=not set(fields) <= _METADATA_ONLY)
    return get(query_id, user)


def delete(query_id: str) -> bool:
    """Moves the query to the workspace Trash. False when there is no such query."""
    if get(query_id) is None:
        return False
    workspace.trash(query_id)
    return True
