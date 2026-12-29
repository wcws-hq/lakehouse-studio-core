# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workspace file tree store (SQLite, backend/data/workspace.sqlite).

Nodes are folders, notebooks, queries and files (the bytes of a file are on disk, see app.workspace_files.blobs). `home` and `shared` are fixed root folders. Alerts, dashboards and prep flows
live in their own stores; `placements` records which folder they are listed in (none means Home).
Errors are plain builtins: LookupError (404), FileExistsError (409), ValueError (400).
"""
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator
from app.paths import data_file
from app.stores import query_assets
from app.stores import settings as settings_store
from app.workspace_files import blobs, sniff

DB_PATH = data_file("workspace.sqlite")
SYSTEM_OWNER = "workspace"  # recorded owner of the fixed roots and anything no person created
UNASSIGNED_OWNER = "unassigned"  # recorded owner of the Unassigned folder
PLACEHOLDER_OWNERS = frozenset({"", "me", SYSTEM_OWNER, UNASSIGNED_OWNER})  # an owner that is not a person: nobody holds the creator right through it
USERS_ID = "users"  # holds one home folder per person (Users/<username>), private to that person and to administrators while workspace items are private
SHARED_ID = "shared"  # every signed-in person has full permission on what is filed here
GIT_ID = "git-folders"  # holds one folder per cloned repository (see app.git.service)
UNASSIGNED_ID = "unassigned"  # under Users: what had no recoverable creator when homes were introduced; administrators only while workspace items are private
HOME_ALIAS = "home"  # in a request, the id of the caller's own home folder (the routers resolve it with `ensure_home`); no row has this id
ROOTS = {USERS_ID: "Users", SHARED_ID: "Shared", GIT_ID: "Git folders"}
KINDS = ("folder", "notebook", "query", "file")
LANGUAGES = ("python", "sql")
AUTO_VERSION_SECONDS = 300
MAX_VERSIONS = 100
MAX_CONTENT_BYTES = 20_000_000
MAX_COMMENT_CHARS = 4000
MAX_CELL_INPUT_BYTES = 6_000_000  # Databricks: each notebook cell input up to 6 MB
EXTERNAL_KINDS = ("alert", "dashboard", "prep")  # items owned by other stores that are listed next to nodes
LEGACY_QUERIES_DB = DB_PATH.with_name("queries.sqlite")

_SCHEMA = """
create table if not exists nodes (
    id text primary key,
    parent_id text,
    name text not null,
    kind text not null,
    language text,
    content text,
    owner text not null,
    created_at integer not null,
    updated_at integer not null,
    opened_at integer,
    open_count integer not null default 0,
    starred integer not null default 0,
    trashed_at integer,
    trash_root integer not null default 0,
    trash_origin text,
    size integer,
    sha256 text,
    mime text,
    is_text integer
);
create index if not exists nodes_parent on nodes(parent_id);
create table if not exists versions (
    id integer primary key autoincrement,
    node_id text not null,
    created_at integer not null,
    label text,
    content text not null
);
create index if not exists versions_node on versions(node_id);
create table if not exists placements (
    kind text not null,
    ref_id text not null,
    parent_id text not null,
    primary key (kind, ref_id)
);
create table if not exists node_user (
    username text not null,
    node_id text not null,
    starred integer not null default 0,
    opened_at integer,
    primary key (username, node_id)
);
create index if not exists node_user_node on node_user(node_id);
create table if not exists notebook_comments (
    id text primary key,
    node_id text not null,
    cell_id text not null,
    author text not null,
    text text not null,
    created_at integer not null,
    resolved integer not null default 0
);
create index if not exists notebook_comments_node on notebook_comments(node_id);
"""

_init_lock = threading.Lock()
_initialized = False


def _now() -> int:
    return int(time.time() * 1000)


def home_id(username: str) -> str:
    """The id of a person's home folder: derived from the username, so it is known without a lookup and never changes."""
    return "home-" + hashlib.sha256(username.lower().encode()).hexdigest()[:12]


def is_fixed(node_id: str) -> bool:
    """A folder the workspace itself keeps (a root, a person's home, Unassigned): it cannot be renamed, moved, copied or deleted."""
    return node_id in ROOTS or node_id == UNASSIGNED_ID or node_id.startswith("home-")


def _ensure_home_row(conn: sqlite3.Connection, username: str) -> str:
    hid = home_id(username)
    if conn.execute("select 1 from nodes where id = ?", (hid,)).fetchone() is not None:
        return hid
    now = _now()
    conn.execute("insert or ignore into nodes (id, parent_id, name, kind, owner, created_at, updated_at) values (?, ?, ?, 'folder', ?, ?, ?)", (hid, USERS_ID, username, username, now, now))
    return hid


def ensure_home(username: str) -> str:
    """The id of the person's home folder (Users/<username>), created when it does not exist yet. Idempotent; a home is kept when the person is deactivated."""
    with _connect() as c:
        return _ensure_home_row(c, username)


def resolve_home(username: str, folder_id: str | None) -> str | None:
    """`home` in a request is the caller's own home folder; any other id is returned as it is."""
    return ensure_home(username) if folder_id == HOME_ALIAS else folder_id


def default_parent(owner: str) -> str:
    """Where an item of `owner` is filed when nobody filed it anywhere: their home folder (Unassigned when no person is recorded). Pure: the folder may not exist yet."""
    return UNASSIGNED_ID if owner in PLACEHOLDER_OWNERS else home_id(owner)


def signature() -> tuple[Any, ...]:
    """A value that changes whenever the workspace tree (placement, creators, names) or the dashboards' placement is written, in this or another process. A cache of what a person may
    see, built from the tree, is rebuilt when it moves."""
    from app.stores import dashboards
    out: list[Any] = []
    for base in (DB_PATH, dashboards.DB_PATH):
        for suffix in ("", "-wal"):
            try:
                st = os.stat(f"{base}{suffix}")
                out.append((st.st_mtime_ns, st.st_size))
            except OSError:
                out.append(None)
    return tuple(out)


def home_for(owner: str) -> str:
    """Where an item of `owner` is filed by default: their home, or Unassigned when no person is recorded as its creator."""
    if owner in PLACEHOLDER_OWNERS:
        return UNASSIGNED_ID
    return ensure_home(owner)


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if not _initialized:
            with _init_lock:
                if not _initialized:
                    conn.execute("pragma journal_mode=wal")  # readers do not wait for a commit, and a commit is one sync instead of two; every request reads this file and many write to it (opened_at)
                    conn.executescript(_SCHEMA)
                    _migrate_file_columns(conn)
                    now = _now()
                    for rid, name in ROOTS.items():
                        conn.execute(
                            "insert or ignore into nodes (id, parent_id, name, kind, owner, created_at, updated_at) "
                            "values (?, null, ?, 'folder', ?, ?, ?)", (rid, name, SYSTEM_OWNER, now, now))
                    conn.commit()
                    _migrate_legacy_queries(conn)
                    _migrate_stars(conn)
                    _migrate_comments(conn)
                    _migrate_homes(conn)
                    conn.commit()
                    _initialized = True
                    from app.auth import workspace_visibility  # local: that module reads this one
                    workspace_visibility.seed_shared()
        yield conn
        conn.commit()
    finally:
        conn.close()


def default_content(kind: str, language: str) -> dict[str, Any] | None:
    if kind == "notebook":
        return {"language": language, "cells": [new_cell(language)]}
    if kind == "query":
        return {"sql": ""}
    return None


def new_cell(language: str) -> dict[str, Any]:
    return {"id": uuid.uuid4().hex[:8], "language": language, "source": "", "output": None}


def _row(conn: sqlite3.Connection, node_id: str, *, alive: bool = True) -> sqlite3.Row:
    row = conn.execute("select * from nodes where id = ?", (node_id,)).fetchone()
    if row is None or (alive and row["trashed_at"] is not None):
        raise LookupError("not found")
    return row


def _breadcrumb(conn: sqlite3.Connection, row: sqlite3.Row) -> list[dict[str, str]]:
    chain: list[dict[str, str]] = []
    cur: sqlite3.Row | None = row
    while cur is not None:
        chain.append({"id": cur["id"], "name": cur["name"]})
        cur = conn.execute("select * from nodes where id = ?", (cur["parent_id"],)).fetchone() if cur["parent_id"] else None
    chain.reverse()
    return chain


def _path(conn: sqlite3.Connection, row: sqlite3.Row) -> str:
    return "/" + "/".join(c["name"] for c in _breadcrumb(conn, row))


def _states(conn: sqlite3.Connection, user: str | None) -> dict[str, tuple[bool, int | None]] | None:
    """What `user` starred and when they last opened each node: node id -> (starred, opened_at). None without a user (the global open time then applies)."""
    if user is None:
        return None
    return {r["node_id"]: (bool(r["starred"]), r["opened_at"])
            for r in conn.execute("select node_id, starred, opened_at from node_user where username = ?", (user,))}


def _dict(conn: sqlite3.Connection, row: sqlite3.Row, path: str | None = None, states: dict[str, tuple[bool, int | None]] | None = None) -> dict[str, Any]:
    """`states` (see `_states`) makes star and last-opened those of one person: favorites and Recents are per user. `open_count` stays the workspace-wide total (Popular)."""
    starred, opened = states.get(row["id"], (False, None)) if states is not None else (False, row["opened_at"])
    out = {
        "id": row["id"], "parent_id": row["parent_id"], "name": row["name"], "kind": row["kind"],
        "language": row["language"], "owner": row["owner"], "created_at": row["created_at"],
        "updated_at": row["updated_at"], "opened_at": opened, "open_count": row["open_count"],
        "starred": starred, "trashed_at": row["trashed_at"],
        "path": path if path is not None else _path(conn, row),
        "is_root": is_fixed(row["id"]),
    }
    if row["kind"] == "file":
        out.update(size=row["size"], sha256=row["sha256"], mime=row["mime"], text=bool(row["is_text"]))
    return out


def _set_user_state(conn: sqlite3.Connection, user: str, node_id: str, *, starred: bool | None = None, opened_at: int | None = None) -> None:
    conn.execute("insert or ignore into node_user (username, node_id) values (?, ?)", (user, node_id))
    if starred is not None:
        conn.execute("update node_user set starred = ? where username = ? and node_id = ?", (int(starred), user, node_id))
    if opened_at is not None:
        conn.execute("update node_user set opened_at = ? where username = ? and node_id = ?", (opened_at, user, node_id))


def _migrate_comments(conn: sqlite3.Connection) -> None:
    """Comments used to live in the notebook content, where only someone who may edit could add one. They move to `notebook_comments` (a comment that is already
    there is kept) and the key leaves the content. Running it again finds nothing to move."""
    for row in conn.execute("select id, content from nodes where kind = 'notebook' and content like '%\"comments\"%'").fetchall():
        content = json.loads(row["content"])
        for m in content.pop("comments", None) or []:
            if isinstance(m, dict) and isinstance(m.get("text"), str) and isinstance(m.get("cell_id"), str):
                conn.execute("insert or ignore into notebook_comments (id, node_id, cell_id, author, text, created_at, resolved) values (?,?,?,?,?,?,?)",
                             (f"{row['id']}:{m.get('id') or uuid.uuid4().hex[:8]}", row["id"], m["cell_id"], str(m.get("author") or "unknown"), m["text"],
                              int(m.get("created_at") or 0), int(bool(m.get("resolved")))))
        conn.execute("update nodes set content = ? where id = ?", (json.dumps(content), row["id"]))


def _migrate_stars(conn: sqlite3.Connection) -> None:
    """Stars used to be one flag on the node, shared by everyone. The creator keeps the star (a star on something no person created is dropped); the flag is then cleared."""
    conn.execute("insert or ignore into node_user (username, node_id, starred) select owner, id, 1 from nodes where starred = 1 and owner not in ('', 'me', ?, ?)",
                 (SYSTEM_OWNER, UNASSIGNED_OWNER))
    conn.execute("update nodes set starred = 0 where starred = 1")


NAME_MAX = 255
# Bidirectional overrides and isolates make a name read differently from what it is (and from how it sorts), so they are refused.
_BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def clean_name(name: str) -> str:
    """A trimmed item name: 1 to 255 characters, no '/' or '\\', no control or bidirectional override characters, not '.' or '..' (names become zip paths on export)."""
    name = name.strip()
    if not name:
        raise ValueError("name is required")
    if "/" in name or "\\" in name:
        raise ValueError("name must not contain '/' or '\\'")
    if name in (".", ".."):
        raise ValueError(f"'{name}' is not a valid name")
    if len(name) > NAME_MAX:
        raise ValueError(f"name must be at most {NAME_MAX} characters")
    if any(ord(ch) < 32 or ord(ch) == 127 or ch in _BIDI_CONTROLS for ch in name):
        raise ValueError("name must not contain control characters")
    return name


def _name_taken(conn: sqlite3.Connection, parent_id: str, name: str, exclude: str | None = None) -> bool:
    row = conn.execute(
        "select 1 from nodes where parent_id = ? and lower(name) = lower(?) and trashed_at is null and id != ?",
        (parent_id, name, exclude or "")).fetchone()
    return row is not None


def _unique_name(conn: sqlite3.Connection, parent_id: str, base: str) -> str:
    name, n = base, 1
    while _name_taken(conn, parent_id, name):
        n += 1
        name = f"{base} ({n})"
    return name


def _subtree_ids(conn: sqlite3.Connection, node_id: str) -> list[str]:
    rows = conn.execute(
        "with recursive sub(id) as (select id from nodes where id = ? "
        "union all select n.id from nodes n join sub on n.parent_id = sub.id) select id from sub", (node_id,)).fetchall()
    return [r["id"] for r in rows]


def _live_folder(conn: sqlite3.Connection, folder_id: str) -> sqlite3.Row:
    row = _row(conn, folder_id)
    if row["kind"] != "folder":
        raise ValueError("target is not a folder")
    return row


def _user_folder(conn: sqlite3.Connection, folder_id: str) -> sqlite3.Row:
    """A live folder that items may be moved, copied or filed into. The Git folders root only holds repositories (see app.git.service) and Users only holds home folders."""
    if folder_id == GIT_ID:
        raise ValueError("Git folders are added by cloning a repository: Create > Git folder")
    if folder_id == USERS_ID:
        raise ValueError("The Users folder only holds home folders: put this in your Home or in Shared")
    return _live_folder(conn, folder_id)


def _exclusive(conn: sqlite3.Connection) -> None:
    """Takes the write lock before a name check, so two requests creating or moving the same name cannot both pass it."""
    conn.execute("begin immediate")


def tree() -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute("select id, parent_id, name from nodes where kind = 'folder' and trashed_at is null order by lower(name), id").fetchall()
        return [dict(r) for r in rows]


_SORTS = {"name": "lower(name)", "kind": "kind", "owner": "owner", "created_at": "created_at", "updated_at": "updated_at", "trashed_at": "trashed_at", "size": "coalesce(size, -1)"}
ROOT_ID = "root"  # virtual "Workspace" folder that lists the fixed roots (Home, Shared); it has no row

_DESCENDANTS = ("with recursive sub(id) as (select id from nodes where parent_id = ? and trashed_at is null "
                "union all select n.id from nodes n join sub on n.parent_id = sub.id where n.trashed_at is null) ")


def _virtual_root(c: sqlite3.Connection) -> dict[str, Any]:
    created = c.execute("select min(created_at) as t from nodes where id in ('users', 'shared')").fetchone()["t"] or _now()
    return {"id": ROOT_ID, "parent_id": None, "name": "Workspace", "kind": "folder", "language": None, "owner": SYSTEM_OWNER,
            "created_at": created, "updated_at": created, "opened_at": None, "open_count": 0, "starred": False,
            "trashed_at": None, "path": "/", "is_root": True, "breadcrumb": []}


_LIST_COLS = "id, parent_id, name, kind, language, owner, created_at, updated_at, opened_at, open_count, starred, trashed_at, trash_root, trash_origin, size, sha256, mime, is_text"
Keep = Callable[[str, str], bool]  # (kind, id) -> whether the caller may see the item: the one resolver, handed in by the router


def _path_index(c: sqlite3.Connection) -> dict[str, tuple[str | None, str]]:
    return {r["id"]: (r["parent_id"], r["name"]) for r in c.execute("select id, parent_id, name from nodes")}


def _indexed_path(index: dict[str, tuple[str | None, str]], node_id: str) -> str:
    parts: list[str] = []
    cur: str | None = node_id
    while cur is not None and cur in index and len(parts) < 100:
        parent, name = index[cur]
        parts.append(name)
        cur = parent
    return "/" + "/".join(reversed(parts))


def list_nodes(*, view: str = "folder", parent_id: str | None = None, q: str = "", kind: str = "",
               owner: str = "", sort: str = "name", order: str = "asc", recursive: bool = False, keep: Keep | None = None, user: str | None = None) -> dict[str, Any]:
    """`owner` may hold several comma-separated owners. `recursive` lists everything below the folder (folder view only); view `all` lists every live node outside the
    fixed roots. `keep` drops what the caller may not see before anything else is computed from the rows; `owners` is the creators of the kept items in the scope of
    the listing, ignoring the `owner` filter (the choices of that filter). With `user`, starred and opened_at are that person's; the favorites view needs one."""
    col = _SORTS.get(sort)
    if col is None:
        raise ValueError(f"unknown sort: {sort}")
    direction = "desc" if order == "desc" else "asc"
    where, args = [], []
    prefix, prefix_args = "", []
    folder: dict[str, Any] | None = None
    with _connect() as c:
        states = _states(c, user)
        if view == "folder":
            if (parent_id or ROOT_ID) == ROOT_ID:
                folder = _virtual_root(c)
                if recursive:
                    prefix, prefix_args = _DESCENDANTS.replace("parent_id = ?", "parent_id is null"), []
                    where.append("id in (select id from sub)")
                else:
                    where += ["parent_id is null", "trashed_at is null"]
            else:
                parent = _live_folder(c, parent_id or ROOT_ID)
                crumbs = _breadcrumb(c, parent)
                path = "/" + "/".join(x["name"] for x in crumbs)
                folder = {**_dict(c, parent, path, states), "breadcrumb": crumbs}
                if recursive:
                    prefix, prefix_args = _DESCENDANTS, [parent["id"]]
                    where += ["id in (select id from sub)"]
                else:
                    where += ["parent_id = ?", "trashed_at is null"]
                    args.append(parent["id"])
        elif view == "favorites":
            if user is None:
                raise ValueError("favorites belong to a person")
            where += ["id in (select node_id from node_user where username = ? and starred = 1)", "trashed_at is null"]
            args.append(user)
        elif view == "trash":
            where += ["trash_root = 1", "trashed_at is not null"]
        elif view == "all":
            where += ["trashed_at is null", f"id not in ({','.join('?' * len(ROOTS))})"]
            args += ROOTS
        else:
            raise ValueError(f"unknown view: {view}")
        if q.strip():
            where.append("lower(name) like ? escape '\\'")
            args.append("%" + q.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        if kind:
            where.append("kind = ?")
            args.append(kind)
        # folders first when sorting by name, matching file browsers
        rows = c.execute(
            f"{prefix}select {_LIST_COLS} from nodes where {' and '.join(where)} order by (kind = 'folder') desc, {col} {direction}, lower(name), id",
            [*prefix_args, *args]).fetchall()
        if keep is not None:
            rows = [r for r in rows if keep(r["kind"], r["id"])]
        owners = sorted({r["owner"] for r in rows})
        wanted = {o for o in owner.split(",") if o}
        if wanted:
            rows = [r for r in rows if r["owner"] in wanted]
        if view == "folder" and folder and not recursive:
            base = folder["path"].rstrip("/")
            items = [_dict(c, r, base + "/" + r["name"], states) for r in rows]
        else:
            index = _path_index(c)
            items = [_dict(c, r, _indexed_path(index, r["id"]), states) for r in rows]
        if view == "trash":
            for item, r in zip(items, rows):
                item["origin_path"] = _origin_path(c, r)
    return {"folder": folder, "items": items, "owners": owners}


def get_node(node_id: str, *, open_: bool = False, alive: bool = True, user: str | None = None) -> dict[str, Any]:
    """`open_` counts as `user` opening it (Recents is per person); without a user only the workspace-wide count moves."""
    with _connect() as c:
        row = _row(c, node_id, alive=alive)
        if open_ and row["kind"] != "folder":
            now = _now()
            c.execute("update nodes set opened_at = ?, open_count = open_count + 1 where id = ?", (now, node_id))
            if user is not None:
                _set_user_state(c, user, node_id, opened_at=now)
            row = _row(c, node_id, alive=alive)
        crumbs = _breadcrumb(c, row)
        out = _dict(c, row, "/" + "/".join(x["name"] for x in crumbs), _states(c, user))
        out["breadcrumb"] = crumbs
        out["content"] = json.loads(row["content"]) if row["content"] else None
        return out


def create(parent_id: str, name: str, kind: str, language: str = "python", *, content: dict[str, Any] | None = None,
           owner: str) -> dict[str, Any]:
    """`owner` is the username of the person the node is made for: the creator always manages it (see `auth/rbac.py`). Pass SYSTEM_OWNER only for what no person made."""
    if kind == "file":
        raise ValueError("a file is made with its content: use the files API")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if language not in LANGUAGES:
        raise ValueError(f"language must be one of {', '.join(LANGUAGES)}")
    name = clean_name(name)
    with _connect() as c:
        _exclusive(c)
        _live_folder(c, parent_id)
        if _name_taken(c, parent_id, name):
            raise FileExistsError(f"'{name}' already exists in this folder")
        node_id, now = uuid.uuid4().hex[:12], _now()
        body = content if content is not None else default_content(kind, language)
        c.execute(
            "insert into nodes (id, parent_id, name, kind, language, content, owner, created_at, updated_at) values (?,?,?,?,?,?,?,?,?)",
            (node_id, parent_id, name, kind, language if kind == "notebook" else None,
             json.dumps(body) if body else None, owner, now, now))
        return _dict(c, _row(c, node_id))


def update(node_id: str, *, name: str | None = None, parent_id: str | None = None, starred: bool | None = None, git_owner: bool = False,
           user: str | None = None) -> dict[str, Any]:
    """`git_owner` is passed by app.git.service, the only caller allowed to rename a Git folder. `starred` is `user`'s own favorite flag."""
    if starred is not None and user is None:
        raise ValueError("favorites belong to a person")
    with _connect() as c:
        _exclusive(c)
        row = _row(c, node_id)
        if is_fixed(node_id) and (name is not None or parent_id is not None):
            raise ValueError("root and home folders cannot be renamed or moved")
        if row["parent_id"] == GIT_ID and not git_owner and (name is not None or parent_id is not None):
            raise ValueError("A Git folder is renamed on its own page: Workspace > Git folders > open it > More actions > Rename")
        new_name = clean_name(name) if name is not None else row["name"]
        new_parent = parent_id if parent_id is not None else row["parent_id"]
        if parent_id is not None and parent_id != row["parent_id"]:
            _user_folder(c, parent_id)
            if parent_id in _subtree_ids(c, node_id):
                raise ValueError("cannot move a folder into itself")
        if (new_name != row["name"] or new_parent != row["parent_id"]) and _name_taken(c, new_parent, new_name, node_id):
            raise FileExistsError(f"'{new_name}' already exists in the destination folder")
        c.execute("update nodes set name = ?, parent_id = ?, updated_at = ? where id = ?",
                  (new_name, new_parent, _now() if (name is not None or parent_id is not None) else row["updated_at"], node_id))
        if row["kind"] == "file" and new_name != row["name"]:
            c.execute("update nodes set language = ?, mime = ? where id = ?", (_file_language(new_name, bool(row["is_text"])), sniff.mime_hint(new_name, bool(row["is_text"])), node_id))
        if starred is not None and user is not None:
            _set_user_state(c, user, node_id, starred=starred)
        return _dict(c, _row(c, node_id), states=_states(c, user))


def _snapshot(c: sqlite3.Connection, node_id: str, content: str, label: str | None) -> None:
    c.execute("insert into versions (node_id, created_at, label, content) values (?,?,?,?)", (node_id, _now(), label, content))
    c.execute("delete from versions where node_id = ? and id not in "
              "(select id from versions where node_id = ? order by id desc limit ?)", (node_id, node_id, MAX_VERSIONS))


def _write_content(c: sqlite3.Connection, row: sqlite3.Row, raw: str, *, touch: bool) -> int:
    """Stores `raw` as the node's content. `touch` False keeps the modified time (metadata edits such as tags)."""
    now = _now()
    stamp = now if touch else row["updated_at"]
    c.execute("update nodes set content = ?, updated_at = ? where id = ?", (raw, stamp, row["id"]))
    if touch:
        last = c.execute("select max(created_at) as t from versions where node_id = ?", (row["id"],)).fetchone()["t"]
        if last is None or now - last >= AUTO_VERSION_SECONDS * 1000:
            _snapshot(c, row["id"], raw, None)
    return stamp


def save_content(node_id: str, content: dict[str, Any], base_updated_at: int | None = None) -> dict[str, Any]:
    """`base_updated_at` is the modified time the caller last saw: when someone else saved since, nothing is written (FileExistsError, 409)."""
    raw = json.dumps(content)
    if len(raw) > MAX_CONTENT_BYTES:
        raise ValueError("content too large")
    with _connect() as c:
        row = _row(c, node_id)
        if row["kind"] == "folder":
            raise ValueError("folders have no content")
        if row["kind"] == "file":
            raise ValueError("a file is saved through the files API")
        if row["kind"] == "notebook" and not (isinstance(content.get("cells"), list) and all(isinstance(x, dict) for x in content["cells"])):
            raise ValueError("notebook content needs a cells list")
        if row["kind"] == "notebook":
            content = {k: v for k, v in content.items() if k != "comments"}  # comments have their own store and endpoints (see add_comment)
            raw = json.dumps(content)
        if row["kind"] == "notebook" and any(isinstance(x.get("source"), str) and len(x["source"].encode("utf-8")) > MAX_CELL_INPUT_BYTES for x in content["cells"]):
            raise ValueError("a cell input can be at most 6 MB")
        if row["kind"] == "query" and not isinstance(content.get("sql"), str):
            raise ValueError("query content needs a sql string")
        if base_updated_at is not None and row["updated_at"] != base_updated_at:
            raise FileExistsError("This notebook was changed by someone else since you opened it. Reload to get their version, or save yours to replace it")
        stamp = _write_content(c, row, raw, touch=True)
        if row["kind"] == "notebook":
            keep = [x.get("id") for x in content["cells"] if isinstance(x.get("id"), str)]
            c.execute(f"delete from notebook_comments where node_id = ? and cell_id not in ({','.join('?' * len(keep))})", [node_id, *keep])  # a deleted cell takes its comments along
        return {"updated_at": stamp}


def patch_content(node_id: str, patch: dict[str, Any], *, touch: bool = True) -> dict[str, Any]:
    """Merges `patch` into a query's content JSON in one transaction."""
    with _connect() as c:
        row = _row(c, node_id)
        if row["kind"] != "query":
            raise ValueError("only queries have patchable content")
        content = {**(json.loads(row["content"]) if row["content"] else {"sql": ""}), **patch}
        raw = json.dumps(content)
        if len(raw) > MAX_CONTENT_BYTES:
            raise ValueError("content too large")
        return {"updated_at": _write_content(c, row, raw, touch=touch)}


def list_versions(node_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        _row(c, node_id)
        rows = c.execute("select id, created_at, label, length(content) as size from versions where node_id = ? order by id desc", (node_id,)).fetchall()
        return [dict(r) for r in rows]


def create_version(node_id: str, label: str | None) -> dict[str, Any]:
    with _connect() as c:
        row = _row(c, node_id)
        if row["content"] is None:
            raise ValueError("folders and files have no versions")
        _snapshot(c, node_id, row["content"], (label or "").strip()[:200] or "Saved version")  # a null label marks an autosave
        v = c.execute("select id, created_at, label, length(content) as size from versions where node_id = ? order by id desc limit 1", (node_id,)).fetchone()
        return dict(v)


def get_version(node_id: str, version_id: int) -> dict[str, Any]:
    with _connect() as c:
        _row(c, node_id)
        v = c.execute("select * from versions where id = ? and node_id = ?", (version_id, node_id)).fetchone()
        if v is None:
            raise LookupError("version not found")
        return {"id": v["id"], "created_at": v["created_at"], "label": v["label"], "content": json.loads(v["content"])}


def _comment(r: sqlite3.Row) -> dict[str, Any]:
    return {"id": r["id"], "cell_id": r["cell_id"], "author": r["author"], "text": r["text"], "created_at": r["created_at"], "resolved": bool(r["resolved"])}


def list_comments(node_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        _row(c, node_id)
        return [_comment(r) for r in c.execute("select * from notebook_comments where node_id = ? order by created_at, rowid", (node_id,))]


def add_comment(node_id: str, cell_id: str, text: str, author: str) -> dict[str, Any]:
    text = text.strip()
    if not text or len(text) > MAX_COMMENT_CHARS:
        raise ValueError(f"a comment needs 1 to {MAX_COMMENT_CHARS} characters")
    with _connect() as c:
        row = _row(c, node_id)
        cells = json.loads(row["content"] or "{}").get("cells") or []
        if row["kind"] != "notebook" or not any(isinstance(x, dict) and x.get("id") == cell_id for x in cells):
            raise ValueError("the cell is not in this notebook")
        cid = uuid.uuid4().hex[:12]
        c.execute("insert into notebook_comments (id, node_id, cell_id, author, text, created_at) values (?,?,?,?,?,?)", (cid, node_id, cell_id, author, text, _now()))
        return _comment(c.execute("select * from notebook_comments where id = ?", (cid,)).fetchone())


def _comment_row(c: sqlite3.Connection, node_id: str, comment_id: str) -> sqlite3.Row:
    r = c.execute("select * from notebook_comments where id = ? and node_id = ?", (comment_id, node_id)).fetchone()
    if r is None:
        raise LookupError("comment not found")
    return r


def comment_author(node_id: str, comment_id: str) -> str:
    with _connect() as c:
        return _comment_row(c, node_id, comment_id)["author"]


def resolve_comment(node_id: str, comment_id: str, resolved: bool) -> dict[str, Any]:
    with _connect() as c:
        _comment_row(c, node_id, comment_id)
        c.execute("update notebook_comments set resolved = ? where id = ?", (int(resolved), comment_id))
        return _comment(_comment_row(c, node_id, comment_id))


def delete_comment(node_id: str, comment_id: str) -> None:
    with _connect() as c:
        _comment_row(c, node_id, comment_id)
        c.execute("delete from notebook_comments where id = ?", (comment_id,))


def delete_version(node_id: str, version_id: int) -> None:
    """Removes one entry of the history; a version that is not there (already deleted) is a 404."""
    with _connect() as c:
        _row(c, node_id)
        if c.execute("delete from versions where id = ? and node_id = ?", (version_id, node_id)).rowcount == 0:
            raise LookupError("version not found")


def clear_versions(node_id: str) -> int:
    """Empties the history (the content itself stays); returns how many versions went. Clearing an empty history is fine."""
    with _connect() as c:
        _row(c, node_id)
        return c.execute("delete from versions where node_id = ?", (node_id,)).rowcount


def restore_version(node_id: str, version_id: int) -> dict[str, Any]:
    with _connect() as c:
        row = _row(c, node_id)
        v = c.execute("select * from versions where id = ? and node_id = ?", (version_id, node_id)).fetchone()
        if v is None:
            raise LookupError("version not found")
        if row["content"] is not None:
            _snapshot(c, node_id, row["content"], "Before restore")
        now = _now()
        restored = {k: x for k, x in json.loads(v["content"]).items() if k != "comments"}  # old versions may still carry comments
        c.execute("update nodes set content = ?, updated_at = ? where id = ?", (json.dumps(restored), now, node_id))
        return {"content": restored, "updated_at": now}


def _clone(c: sqlite3.Connection, row: sqlite3.Row, parent_id: str, name: str, now: int, queries: list[tuple[str, str]], owner: str, keep: Keep | None,
           files: list[str]) -> str:
    new_id = uuid.uuid4().hex[:12]
    if row["kind"] == "file":
        blobs.copy(row["id"], row["sha256"], new_id)  # the content is shared on disk (blobs are never written to); `files` lets a failed copy remove what it made
        files.append(new_id)
    c.execute(
        "insert into nodes (id, parent_id, name, kind, language, content, owner, created_at, updated_at, size, sha256, mime, is_text) values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (new_id, parent_id, name, row["kind"], row["language"], row["content"], owner, now, now, row["size"], row["sha256"], row["mime"], row["is_text"]))
    if row["kind"] == "query":
        queries.append((row["id"], new_id))
    if row["kind"] == "folder":
        for child in c.execute("select * from nodes where parent_id = ? and trashed_at is null", (row["id"],)).fetchall():
            if keep is None or keep(child["kind"], child["id"]):
                _clone(c, child, new_id, child["name"], now, queries, owner, keep, files)
    return new_id


def clone(node_id: str, name: str, parent_id: str, owner: str, keep: Keep | None = None) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """Copies a notebook, query or file into `parent_id` as `name`; a folder is copied with everything inside it that `keep` (kind, id) accepts. The copies belong to `owner`, the person who made them.
    Returns the copy and every (original id, copy id) pair of queries created, so their assets can be copied too."""
    name = clean_name(name)
    files: list[str] = []
    try:
        with _connect() as c:
            _exclusive(c)
            row = _row(c, node_id)
            if is_fixed(node_id):
                raise ValueError("root and home folders cannot be copied")
            _user_folder(c, parent_id)
            if row["kind"] == "folder" and parent_id in _subtree_ids(c, node_id):
                raise ValueError("cannot copy a folder into itself")
            if _name_taken(c, parent_id, name):
                raise FileExistsError(f"'{name}' already exists in the destination folder")
            queries: list[tuple[str, str]] = []
            new_id = _clone(c, row, parent_id, name, _now(), queries, owner, keep, files)
            return _dict(c, _row(c, new_id)), queries
    except BaseException:
        blobs.drop(files)
        raise


def notebooks_under(node_id: str, keep: Keep | None = None) -> tuple[str, list[dict[str, Any]]]:
    """A folder's name and every live notebook below it (the ones `keep` accepts) as {path (relative to the folder), content}."""
    with _connect() as c:
        top = _live_folder(c, node_id)
        out: list[dict[str, Any]] = []

        def walk(folder_id: str, prefix: str) -> None:
            for r in c.execute("select * from nodes where parent_id = ? and trashed_at is null order by lower(name)", (folder_id,)).fetchall():
                if r["kind"] == "folder":
                    walk(r["id"], f"{prefix}{r['name']}/")
                elif r["kind"] == "notebook" and r["content"] and (keep is None or keep("notebook", r["id"])):
                    out.append({"path": prefix + r["name"], "content": json.loads(r["content"])})

        walk(top["id"], "")
        return top["name"], out


def trash(node_id: str) -> list[str]:
    """Moves the node and its subtree to trash. Returns every affected node id."""
    if is_fixed(node_id):
        raise ValueError("root and home folders cannot be deleted")
    with _connect() as c:
        row = _row(c, node_id)
        if row["parent_id"] == GIT_ID:
            raise ValueError("A Git folder is deleted on its own page: Workspace > Git folders > open it > More actions > Delete Git folder")
        ids = _subtree_ids(c, node_id)
        now = _now()
        c.execute(f"update nodes set trashed_at = ? where trashed_at is null and id in ({','.join('?' * len(ids))})", [now, *ids])
        c.execute("update nodes set trash_root = 1, trash_origin = ? where id = ?", (row["parent_id"], node_id))
        return ids


def restore(node_id: str) -> dict[str, Any]:
    with _connect() as c:
        _exclusive(c)
        row = _row(c, node_id, alive=False)
        if not row["trash_root"]:
            raise ValueError("only top-level trashed items can be restored")
        origin = c.execute("select * from nodes where id = ?", (row["trash_origin"],)).fetchone()
        parent_id = origin["id"] if origin is not None and origin["trashed_at"] is None else home_for(row["owner"])
        name = _unique_name(c, parent_id, row["name"])
        ids = _subtree_ids(c, node_id)
        c.execute(f"update nodes set trashed_at = null where trashed_at = ? and id in ({','.join('?' * len(ids))})", [row["trashed_at"], *ids])
        c.execute("update nodes set trash_root = 0, trash_origin = null, parent_id = ?, name = ?, updated_at = ? where id = ?",
                  (parent_id, name, _now(), node_id))
        return _dict(c, _row(c, node_id))


def _purge(c: sqlite3.Connection, ids: list[str]) -> list[str]:
    """Deletes the rows. Returns the ids of the files among them: the caller removes their content (`blobs.drop`) after the transaction committed."""
    marks = ",".join("?" * len(ids))
    for r in c.execute(f"select id from nodes where kind = 'query' and id in ({marks})", ids).fetchall():
        query_assets.delete_for_query(r["id"])
    files = [r["id"] for r in c.execute(f"select id from nodes where kind = 'file' and id in ({marks})", ids)]
    c.execute(f"delete from versions where node_id in ({marks})", ids)
    c.execute(f"delete from nodes where id in ({marks})", ids)
    c.execute(f"delete from node_user where node_id in ({marks})", ids)
    c.execute(f"delete from notebook_comments where node_id in ({marks})", ids)
    c.execute(f"delete from placements where parent_id in ({marks})", ids)  # what was filed in a purged folder falls back to Home
    return files


def delete_permanently(node_id: str) -> list[str]:
    with _connect() as c:
        row = _row(c, node_id, alive=False)
        if not row["trash_root"]:
            raise ValueError("only items in the trash can be deleted permanently")
        ids = _subtree_ids(c, node_id)
        files = _purge(c, ids)
    blobs.drop(files)
    return ids


def purge(node_id: str) -> list[str]:
    """Delete a node and everything below it without going through the trash. Used when the owner of a node goes away (a Git folder)."""
    if is_fixed(node_id):
        raise ValueError("root and home folders cannot be deleted")
    with _connect() as c:
        _row(c, node_id, alive=False)
        ids = _subtree_ids(c, node_id)
        files = _purge(c, ids)
    blobs.drop(files)
    return ids


def empty_trash(keep: Keep | None = None) -> list[str]:
    """Deletes for good what is in the trash; with `keep`, only the top-level trashed items it accepts (with what is below them)."""
    with _connect() as c:
        roots = [r["id"] for r in c.execute("select id, kind from nodes where trash_root = 1").fetchall() if keep is None or keep(r["kind"], r["id"])]
        ids: list[str] = []
        for r in roots:
            ids += _subtree_ids(c, r)
        files = _purge(c, ids) if ids else []
    blobs.drop(files)
    return ids


def purge_trashed_before(cutoff_ms: int) -> list[str]:
    """Deletes for good the top-level trashed items that went to the trash before `cutoff_ms` (with what is below them): Databricks empties the trash after 30 days."""
    with _connect() as c:
        roots = [r["id"] for r in c.execute("select id from nodes where trash_root = 1 and trashed_at < ?", (cutoff_ms,)).fetchall()]
        ids: list[str] = []
        for r in roots:
            ids += _subtree_ids(c, r)
        files = _purge(c, ids) if ids else []
    blobs.drop(files)
    return ids


def counts(keep: Keep | None = None) -> dict[str, int]:
    """Live nodes per kind outside the fixed folders; with `keep`, only those the caller may see."""
    with _connect() as c:
        out = {k: 0 for k in KINDS}
        for r in c.execute("select id, kind from nodes where trashed_at is null"):
            if not is_fixed(r["id"]) and (keep is None or keep(r["kind"], r["id"])):
                out[r["kind"]] += 1
        return out


def resources(order: str, limit: int, starred_only: bool = False, keep: Keep | None = None, user: str | None = None) -> list[dict[str, Any]]:
    """Notebooks and queries ordered by 'recent' (opened or modified), 'modified', 'popular' (open count). `keep` is applied before `limit`, so the caller gets up to
    `limit` items they may see. With `user`, starred and the opened time are that person's (a `starred_only` list needs one)."""
    orders = {
        "recent": "coalesce(opened_at, updated_at) desc",
        "modified": "updated_at desc",
        "popular": "open_count desc, updated_at desc",
    }
    if order not in orders:
        raise ValueError(f"unknown order: {order}")
    if starred_only and user is None:
        raise ValueError("favorites belong to a person")
    cond = " and open_count > 0" if order == "popular" else ""
    with _connect() as c:
        states = _states(c, user)
        index = _path_index(c)
        out: list[dict[str, Any]] = []
        for r in c.execute(f"select {_LIST_COLS} from nodes where kind in ('notebook', 'query') and trashed_at is null{cond} order by {orders[order]}"):
            if starred_only and not (states or {}).get(r["id"], (False, None))[0]:
                continue
            if keep is None or keep(r["kind"], r["id"]):
                out.append(_dict(c, r, _indexed_path(index, r["id"]), states))
        if order == "recent" and user is not None:
            out.sort(key=lambda n: n["opened_at"] or n["updated_at"], reverse=True)
        return out[:limit]


def index() -> dict[str, tuple[str, str | None, str]]:
    """Every node (trashed ones too) as id -> (kind, parent_id, owner), in one query: the resolver's bulk mode answers parent and creator questions from it."""
    with _connect() as c:
        return {r["id"]: (r["kind"], r["parent_id"], r["owner"]) for r in c.execute("select id, kind, parent_id, owner from nodes")}


def owner_counts() -> dict[str, int]:
    """Live nodes outside the fixed folders: per kind, and `placeholder` for those whose recorded creator is not a person."""
    with _connect() as c:
        out = {k: 0 for k in KINDS}
        out["placeholder"] = 0
        for r in c.execute("select id, kind, owner from nodes where trashed_at is null"):
            if not is_fixed(r["id"]):
                out[r["kind"]] += 1
                out["placeholder"] += r["owner"] in PLACEHOLDER_OWNERS
        return out


def fix_owners() -> None:
    """The fixed roots belong to the workspace, not to the placeholder `me` older versions recorded. Everything else keeps the creator it has; a node whose creator was
    never recorded stays with the placeholder and is for administrators only while workspace items are private. Idempotent."""
    with _connect() as c:
        c.execute(f"update nodes set owner = ? where owner = 'me' and id in ({','.join('?' * len(ROOTS))})", (SYSTEM_OWNER, *ROOTS))


# ---------------------------------------------------------------- workspace files (the bytes live in app.workspace_files.blobs)

_CONFLICT = "This file was changed by someone else since you opened it. Reload to get their version, or save yours to replace it"


def _migrate_file_columns(conn: sqlite3.Connection) -> None:
    """Databases made before workspace files have no size, sha256, mime or is_text column on nodes. Running it again finds nothing to add."""
    have = {r["name"] for r in conn.execute("pragma table_info(nodes)")}
    for col, ddl in (("size", "integer"), ("sha256", "text"), ("mime", "text"), ("is_text", "integer")):
        if col not in have:
            conn.execute(f"alter table nodes add column {col} {ddl}")


def _file_language(name: str, text: bool) -> str | None:
    return sniff.language_for(name) or ("text" if text else None)


def _insert_file(c: sqlite3.Connection, node_id: str, parent_id: str, name: str, staged: blobs.Staged, owner: str) -> None:
    now = _now()
    c.execute("insert into nodes (id, parent_id, name, kind, language, owner, created_at, updated_at, size, sha256, mime, is_text) values (?,?,?,'file',?,?,?,?,?,?,?,?)",
              (node_id, parent_id, name, _file_language(name, staged.text), owner, now, now, staged.size, staged.sha256, sniff.mime_hint(name, staged.text), int(staged.text)))


def _replace_file(c: sqlite3.Connection, row: sqlite3.Row, staged: blobs.Staged) -> None:
    """Points the row at the staged content. The stamp always moves forward, so `updated_at` is a safe version tag even for two saves in the same millisecond."""
    stamp = max(_now(), row["updated_at"] + 1)
    c.execute("update nodes set size = ?, sha256 = ?, is_text = ?, mime = ?, language = ?, updated_at = ? where id = ?",
              (staged.size, staged.sha256, int(staged.text), sniff.mime_hint(row["name"], staged.text), _file_language(row["name"], staged.text), stamp, row["id"]))


def create_file(parent_id: str, name: str, staged: blobs.Staged, *, owner: str) -> dict[str, Any]:
    """A new file `name` in a live folder, holding the staged content. FileExistsError when the folder already has an item of that name (in any letter case)."""
    node_id = uuid.uuid4().hex[:12]
    try:
        name = clean_name(name)
        with _connect() as c:
            _exclusive(c)
            _user_folder(c, parent_id)
            if _name_taken(c, parent_id, name):
                raise FileExistsError(f"'{name}' already exists in this folder")
            blobs.place(staged, node_id)
            _insert_file(c, node_id, parent_id, name, staged, owner)
            return _dict(c, _row(c, node_id))
    except BaseException:
        blobs.discard(staged)
        blobs.drop([node_id])
        raise


def child_named(parent_id: str, name: str) -> dict[str, Any] | None:
    """The live item called `name` (any letter case) in a folder, or None."""
    with _connect() as c:
        row = c.execute("select * from nodes where parent_id = ? and lower(name) = lower(?) and trashed_at is null", (parent_id, clean_name(name))).fetchone()
        return _dict(c, row) if row else None


def upload_file(parent_id: str, name: str, staged: blobs.Staged, *, owner: str, replace_id: str | None = None) -> tuple[str, dict[str, Any]]:
    """Puts `name` in a folder: ("created", node) when it is new, ("unchanged", node) when a file of that name already holds exactly these bytes (uploading twice is
    harmless), ("updated", node) when it holds other bytes and `replace_id` is that file's id (the caller checked it may edit it). Any other clash is FileExistsError."""
    node_id = uuid.uuid4().hex[:12]
    try:
        name = clean_name(name)
        with _connect() as c:
            _exclusive(c)
            _user_folder(c, parent_id)
            row = c.execute("select * from nodes where parent_id = ? and lower(name) = lower(?) and trashed_at is null", (parent_id, name)).fetchone()
            if row is None:
                blobs.place(staged, node_id)
                _insert_file(c, node_id, parent_id, name, staged, owner)
                return "created", _dict(c, _row(c, node_id))
            if row["kind"] != "file":
                raise FileExistsError(f"'{name}' already exists in this folder and is a {'folder' if row['kind'] == 'folder' else row['kind']}")
            if row["sha256"] == staged.sha256:
                blobs.discard(staged)
                return "unchanged", _dict(c, row)
            if replace_id != row["id"]:
                raise FileExistsError(f"'{name}' already exists in this folder with different content")
            blobs.place(staged, row["id"])
            _replace_file(c, row, staged)
            out = _dict(c, _row(c, row["id"]))
        blobs.prune(row["id"], staged.sha256)
        return "updated", out
    except BaseException:
        blobs.discard(staged)
        blobs.drop([node_id])
        raise


def save_file(node_id: str, staged: blobs.Staged, *, base_sha256: str | None = None, base_updated_at: int | None = None) -> tuple[dict[str, Any], bool]:
    """Replaces a file's content. `base_sha256` / `base_updated_at` name the version the editor started from: when the file is not at that version any more, nothing is
    written and the answer is FileExistsError (409). Saving the content the file already holds changes nothing (the second element is False)."""
    placed = False
    try:
        with _connect() as c:
            _exclusive(c)
            row = _row(c, node_id)
            if row["kind"] != "file":
                raise ValueError("not a file")
            if (base_sha256 is not None and row["sha256"] != base_sha256) or (base_updated_at is not None and row["updated_at"] != base_updated_at):
                raise FileExistsError(_CONFLICT)
            if row["sha256"] == staged.sha256:
                blobs.discard(staged)
                return _dict(c, row), False
            blobs.place(staged, node_id)
            placed = True
            _replace_file(c, row, staged)
            out = _dict(c, _row(c, node_id))
        blobs.prune(node_id, staged.sha256)
        return out, True
    except BaseException:
        blobs.discard(staged)
        if placed:
            blobs.blob_path(node_id, staged.sha256).unlink(missing_ok=True)
        raise


def file_blob(node_id: str) -> tuple[dict[str, Any], Path]:
    """A live file's node and the path of its content. The path is read again when a save replaced the blob between the two steps."""
    for _ in range(3):
        with _connect() as c:
            row = _row(c, node_id)
            if row["kind"] != "file":
                raise LookupError("not found")
            node = _dict(c, row)
        try:
            return node, blobs.open_blob(node_id, row["sha256"])
        except FileNotFoundError:
            continue
    raise LookupError("The content of this file is missing on disk")


def files_below(folder_id: str) -> tuple[str, list[dict[str, Any]]]:
    """A folder's name and every live file below it as {id, path (relative to the folder), name, size, sha256}, ordered by path. No access check: the callers filter."""
    with _connect() as c:
        top = _live_folder(c, folder_id)
        rows = c.execute(_DESCENDANTS + "select id, parent_id, name, kind, size, sha256 from nodes where id in (select id from sub)", (folder_id,)).fetchall()
    children: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        children.setdefault(r["parent_id"], []).append(r)
    out: list[dict[str, Any]] = []
    stack = [(folder_id, "")]
    while stack:
        fid, prefix = stack.pop()
        for r in children.get(fid, []):
            if r["kind"] == "folder":
                stack.append((r["id"], f"{prefix}{r['name']}/"))
            elif r["kind"] == "file":
                out.append({"id": r["id"], "path": prefix + r["name"], "name": r["name"], "size": r["size"], "sha256": r["sha256"]})
    out.sort(key=lambda f: f["path"])
    return top["name"], out


def sweep_blobs() -> int:
    """Removes file content nothing points at any more (see `blobs.sweep`). Part of the daily trash sweep; running it again removes nothing."""
    with _connect() as c:
        live = {r["id"]: r["sha256"] for r in c.execute("select id, sha256 from nodes where kind = 'file' and sha256 is not null")}
    return blobs.sweep(live)


def kind_of(node_id: str) -> str:
    with _connect() as c:
        return _row(c, node_id)["kind"]


def find_by_path(path: str, base_folder_id: str, home_folder_id: str | None = None) -> dict[str, Any]:
    """The live node at a workspace path: absolute (`/Users/alice@example.com/etl/load`, `/Shared/etl/load`, `/Home/etl/load` for the caller's own home when
    `home_folder_id` is given; a leading `/Workspace` is ignored) or relative to
    `base_folder_id` (`./load`, `../shared/load`, `load`). Raises LookupError when nothing is there."""
    segments = [s for s in path.strip().split("/") if s != ""]
    absolute = path.strip().startswith("/")
    if absolute and segments and segments[0].lower() == "workspace":
        segments = segments[1:]
    if not segments:
        raise LookupError(f"no notebook at '{path}'")
    with _connect() as c:
        cur: sqlite3.Row | None = None if absolute else _row(c, base_folder_id)
        if absolute and home_folder_id and segments[0].lower() == "home":
            cur, segments = _row(c, home_folder_id), segments[1:]
        for seg in segments:
            if seg == ".":
                continue
            if seg == "..":
                if cur is None or cur["parent_id"] is None:
                    raise LookupError(f"no notebook at '{path}'")
                cur = _row(c, cur["parent_id"])
                continue
            parent = cur["id"] if cur is not None else None
            row = c.execute(
                "select * from nodes where parent_id is ? and lower(name) = lower(?) and trashed_at is null", (parent, seg)).fetchone()
            if row is None:
                raise LookupError(f"no notebook at '{path}'")
            cur = row
        if cur is None:
            raise LookupError(f"no notebook at '{path}'")
        return _dict(c, cur)


def unique_name(parent_id: str, base: str) -> str:
    """`base`, or `base (2)`, `base (3)`... when the folder already holds a live node with that name."""
    with _connect() as c:
        _live_folder(c, parent_id)
        return _unique_name(c, parent_id, base)


def _origin_path(c: sqlite3.Connection, row: sqlite3.Row) -> str:
    origin = c.execute("select * from nodes where id = ?", (row["trash_origin"],)).fetchone() if row["trash_origin"] else None
    return _path(c, origin) if origin else "/Users"


def item(node_id: str, kind: str | None = None, user: str | None = None) -> dict[str, Any]:
    """Any node (folder, notebook, query, the virtual root) as a listing item plus its breadcrumb; trashed nodes included. `user` makes star and opened_at theirs."""
    with _connect() as c:
        if node_id == ROOT_ID and kind in (None, "folder"):
            return _virtual_root(c)
        row = _row(c, node_id, alive=False)
        if kind is not None and row["kind"] != kind:
            raise LookupError("not found")
        crumbs = _breadcrumb(c, row)
        out = _dict(c, row, "/" + "/".join(x["name"] for x in crumbs), _states(c, user))
        out["breadcrumb"] = crumbs
        if row["trash_root"] and row["trashed_at"] is not None:
            out["origin_path"] = _origin_path(c, row)
        return out


# ---------------------------------------------------------------- placement of items owned by other stores

def folder_index() -> dict[str, dict[str, Any]]:
    """Every folder (trashed ones too) as id -> {parent_id, name, trashed_at}."""
    with _connect() as c:
        return {r["id"]: {"parent_id": r["parent_id"], "name": r["name"], "trashed_at": r["trashed_at"]}
                for r in c.execute("select id, parent_id, name, trashed_at from nodes where kind = 'folder'")}


def folder_path(index: dict[str, dict[str, Any]], folder_id: str) -> str:
    parts: list[str] = []
    cur: str | None = folder_id
    while cur is not None and cur in index:
        parts.append(index[cur]["name"])
        cur = index[cur]["parent_id"]
    return "/" + "/".join(reversed(parts))


def folder_scope(parent_id: str) -> set[str]:
    """Ids of the live folder `parent_id` and every live folder below it (all live folders for the virtual root)."""
    index = folder_index()
    live = {i for i, f in index.items() if f["trashed_at"] is None}
    if parent_id == ROOT_ID:
        return live
    scope = {parent_id} & live
    grew = True
    while grew:
        grew = False
        for i in live - scope:
            if index[i]["parent_id"] in scope:
                scope.add(i)
                grew = True
    return scope


def placements() -> dict[tuple[str, str], str]:
    with _connect() as c:
        return {(r["kind"], r["ref_id"]): r["parent_id"] for r in c.execute("select kind, ref_id, parent_id from placements")}


def place(kind: str, ref_id: str, parent_id: str) -> None:
    """Files an item owned by another store (alert, dashboard, prep flow) in a live folder."""
    if kind not in EXTERNAL_KINDS:
        raise ValueError(f"cannot place a {kind}")
    with _connect() as c:
        _user_folder(c, parent_id)
        c.execute("insert into placements (kind, ref_id, parent_id) values (?,?,?) "
                  "on conflict(kind, ref_id) do update set parent_id = excluded.parent_id", (kind, ref_id, parent_id))


def unplace(kind: str, ref_id: str) -> None:
    with _connect() as c:
        c.execute("delete from placements where kind = ? and ref_id = ?", (kind, ref_id))


# ---------------------------------------------------------------- saved queries (the /api/queries facade is built on these)

_QUERY_SORTS = {"name": "name collate nocase", "modified": "updated_at", "created": "created_at"}


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def list_queries(*, text: str | None, owners: list[str], starred: bool, modified_since: int | None, tags: list[str],
                 sort: str, descending: bool, keep: Keep | None = None, user: str | None = None) -> list[dict[str, Any]]:
    """Live query nodes with their parsed content (the ones `keep` accepts). `sort` is relevance (name matches of `text` first, then newest edit), name, modified or created."""
    where, args = ["kind = 'query'", "trashed_at is null"], []
    if text:
        where.append("(name like ? escape '\\' or json_extract(content, '$.sql') like ? escape '\\')")
        args += [_like(text), _like(text)]
    if owners:
        where.append(f"owner in ({','.join('?' * len(owners))})")
        args += owners
    if starred:
        if user is None:
            raise ValueError("favorites belong to a person")
        where.append("id in (select node_id from node_user where username = ? and starred = 1)")
        args.append(user)
    if modified_since is not None:
        where.append("updated_at >= ?")
        args.append(modified_since)
    for tag in tags:
        where.append("exists (select 1 from json_each(nodes.content, '$.tags') where value = ?)")
        args.append(tag)
    direction = "desc" if descending else "asc"
    order_args: list[Any] = []
    if sort in _QUERY_SORTS:
        order = f"{_QUERY_SORTS[sort]} {direction}, id"
    else:
        order = "updated_at desc, id"
        if text:
            order = "(case when name like ? escape '\\' then 0 else 1 end), " + order
            order_args.append(_like(text))
    with _connect() as c:
        rows = c.execute(f"select * from nodes where {' and '.join(where)} order by {order}", [*args, *order_args]).fetchall()
        if keep is not None:
            rows = [r for r in rows if keep("query", r["id"])]
        index = {r["id"]: {"parent_id": r["parent_id"], "name": r["name"], "trashed_at": r["trashed_at"]}
                 for r in c.execute("select id, parent_id, name, trashed_at from nodes where kind = 'folder'")}
        states = _states(c, user)
        out = []
        for r in rows:
            parent = folder_path(index, r["parent_id"]) if r["parent_id"] else ""
            out.append({**_dict(c, r, f"{parent}/{r['name']}", states), "content": json.loads(r["content"]) if r["content"] else None})
        return out


def query_owners(keep: Keep | None = None) -> list[str]:
    """Creators of the live queries (the ones `keep` accepts)."""
    with _connect() as c:
        return sorted({r["owner"] for r in c.execute("select id, owner from nodes where kind = 'query' and trashed_at is null") if keep is None or keep("query", r["id"])})


def query_tags(keep: Keep | None = None) -> list[str]:
    """Tags of the live queries (the ones `keep` accepts), case-insensitively sorted."""
    with _connect() as c:
        tags = {r["value"] for r in c.execute(
            "select nodes.id as id, value from nodes, json_each(nodes.content, '$.tags') where nodes.kind = 'query' and nodes.trashed_at is null")
            if keep is None or keep("query", r["id"])}
        return sorted(tags, key=lambda t: (t.lower(), t))


# ---------------------------------------------------------------- one-time import of the old saved-queries table

def _iso_ms(value: Any) -> int:
    try:
        return int(datetime.fromisoformat(str(value)).timestamp() * 1000)
    except ValueError:
        return _now()


def _migrate_legacy_queries(conn: sqlite3.Connection) -> None:
    """Moves rows of the old queries.sqlite into workspace nodes (same ids, placed in the home of their owner), then empties the old table.
    Re-running is harmless: ids already present are skipped."""
    if not LEGACY_QUERIES_DB.exists():
        return
    legacy = sqlite3.connect(LEGACY_QUERIES_DB, timeout=30)
    legacy.row_factory = sqlite3.Row
    try:
        if legacy.execute("select 1 from sqlite_master where type = 'table' and name = 'queries'").fetchone() is None:
            return
        have = {r["name"] for r in legacy.execute("pragma table_info(queries)")}
        for r in legacy.execute("select * from queries order by created_at, id").fetchall():
            if conn.execute("select 1 from nodes where id = ?", (r["id"],)).fetchone() is not None:
                continue
            base = (r["name"] or "").replace("/", "-").strip() or "Untitled query"
            content = {"sql": r["statement"], "engine": r["engine"], "schema_name": r["schema_name"],
                       "parameters": json.loads(r["parameters"] or "{}"),
                       "tags": json.loads(r["tags"]) if "tags" in have and r["tags"] else []}
            parent = _unassigned_row(conn) if r["owner"] in PLACEHOLDER_OWNERS else _ensure_home_row(conn, r["owner"])
            conn.execute(
                "insert into nodes (id, parent_id, name, kind, content, owner, created_at, updated_at, starred) "
                "values (?,?,?,'query',?,?,?,?,?)",
                (r["id"], parent, _unique_name(conn, parent, base), json.dumps(content), r["owner"],
                 _iso_ms(r["created_at"]), _iso_ms(r["updated_at"]), int(r["favorite"])))
        conn.commit()
        legacy.execute("delete from queries")
        legacy.commit()
    finally:
        legacy.close()


def _unassigned_row(conn: sqlite3.Connection) -> str:
    now = _now()
    conn.execute("insert or ignore into nodes (id, parent_id, name, kind, owner, created_at, updated_at) values (?, ?, 'Unassigned', 'folder', ?, ?, ?)", (UNASSIGNED_ID, USERS_ID, UNASSIGNED_OWNER, now, now))
    return UNASSIGNED_ID


def _migrate_homes(conn: sqlite3.Connection) -> None:
    """Once, when this workspace still has the single Home folder of earlier versions: every person gets a home folder, what was filed in the old Home moves into the home of
    its recorded creator (the old Drafts folder is dissolved the same way, item by item), what has no recoverable creator goes to Unassigned, and the old folder goes away.
    A workspace that never had the old Home (a new one) only gets the homes of the people it knows. Idempotent: a second run finds no old Home and changes nothing."""
    people = {p["username"] for kind in ("user", "service_principal") for p in settings_store.list_principals(kind)}
    for person in settings_store.list_principals("user"):
        _ensure_home_row(conn, person["username"])
    if conn.execute("select 1 from nodes where id = 'home'").fetchone() is None:
        return

    def target(owner: str) -> str:
        return _ensure_home_row(conn, owner) if owner in people else _unassigned_row(conn)

    def move(row: sqlite3.Row) -> None:
        dest = target(row["owner"])
        name = _unique_name(conn, dest, row["name"])
        conn.execute("update nodes set parent_id = ?, name = ?, trash_origin = case when trash_origin = 'home' then null else trash_origin end where id = ?", (dest, name, row["id"]))

    for r in conn.execute("select * from nodes where parent_id = 'home'").fetchall():
        if r["kind"] == "folder" and r["name"].lower() == "drafts" and r["owner"] in PLACEHOLDER_OWNERS:
            for child in conn.execute("select * from nodes where parent_id = ?", (r["id"],)).fetchall():
                move(child)
            conn.execute("delete from nodes where id = ?", (r["id"],))
        else:
            move(r)
    conn.execute("update nodes set trash_origin = null where trash_origin = 'home'")
    conn.execute("delete from placements where parent_id = 'home'")
    conn.execute("delete from nodes where id = 'home'")
    from app.stores import ml  # local: the access lists live in their own file
    ml.delete_acl("folder", "home")
