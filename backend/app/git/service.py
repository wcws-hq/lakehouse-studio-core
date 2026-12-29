# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Repository lifecycle, notebook files and workspace files: add, clone, describe and remove repos; open a notebook file in the
notebook editor through a linked workspace node and write edits made there back to the file; mirror every other file of the working tree as a workspace file.

A notebook that lives in a repo is shown in the editor through an ordinary workspace notebook node placed under
Workspace > Git folders > <repo>. The node holds the editor's JSON; `write_back` re-exports it into the file's own format
(ipynb, percent .py, percent .sql or Databricks source) whenever the editor saves, so the working tree is always current
and `git diff` shows the change.

The other files of the working tree (Python modules, CSV, YAML, Markdown...) are mirrored as workspace files (kind `file`) under the repository's folder, like Databricks, which
syncs every file of a cloned repository as a workspace file (docs.databricks.com/gcp/en/files/workspace-basics). `mirror_files` runs after the clone and after everything
that changes the working tree; saving such a file in the workspace writes it back (`write_through`). The working tree stays the source of truth, so renaming, moving
and deleting a mirrored file is done on the Git folder page, never in the workspace tree (a pull would bring it back).
"""
import hashlib
import logging
import os
import re
import secrets
from typing import Any

from app import notebookio
from app.git import credentials, ops
from app.git.vault import hint
from app.stores import git as store
from app.stores import workspace as ws
from app.workspace_files import blobs, limits

log = logging.getLogger("uvicorn.error")

_PERCENT = re.compile(r"^(#|--) %%", re.M)
_DBX_HEADERS = ("# Databricks notebook source", "-- Databricks notebook source")


def default_name(url: str) -> str:
    tail = re.split(r"[/:]", url.rstrip("/"))[-1]
    return re.sub(r"\.git$", "", tail) or "repository"


def identity_for(principal: dict[str, Any]) -> ops.Identity:
    """Commit author: the signed-in user. The email comes from their notification settings when they set one."""
    from app.stores import notify as notify_store

    name = principal.get("display_name") or principal["username"]
    email = notify_store.user_email(principal["id"]) or f"{principal['username'].split('@')[0]}@lakehouse.local"
    return ops.Identity(name=name, email=email)


# ---------------------------------------------------------------- repositories

def _folder_for(name: str, owner: str) -> str | None:
    base, n = name, 1
    while True:
        try:
            return ws.create(ws.GIT_ID, name, "folder", owner=owner)["id"]
        except FileExistsError:
            n += 1
            name = f"{base} ({n})"
        except ValueError:
            return None


def add_repo(name: str | None, url: str, credential_id: str | None, branch: str | None, owner: str) -> dict[str, Any]:  # the repository folder belongs to `owner`, who cloned it
    url = credentials.check_url(url)
    if credential_id:
        store.get_credential(credential_id)
    name = (name or default_name(url)).strip()
    if not name or len(name) > 120 or "/" in name:
        raise ops.GitError("A repository name of up to 120 characters without '/' is required")
    if any(r["owner"] == owner and r["name"].lower() == name.lower() for r in store.list_repos()):
        raise ops.Conflict(f"You already have a Git folder named {name!r}. Give this one another name.")
    rid = store.new_repo_id()
    ops.clone(rid, url, credential_id, (branch or "").strip() or None)
    default_branch = ops.current_branch(rid)
    secret_enc = credentials.vault.encrypt({"secret": secrets.token_urlsafe(32)})
    folder = _folder_for(name, owner)
    try:
        row = store.create_repo(rid, name, url, credential_id, default_branch, folder, secret_enc, owner)
    except Exception:
        ops.remove_repo_files(rid)
        if folder:
            try:
                ws.purge(folder)
            except LookupError:
                pass
        raise
    mirror_files(rid)
    return describe(row)


def webhook_secret(row: dict[str, Any]) -> str:
    return credentials.vault.decrypt(row["webhook_secret"])["secret"]


def rotate_webhook_secret(repo_id: str) -> str:
    secret = secrets.token_urlsafe(32)
    store.update_repo(repo_id, webhook_secret=credentials.vault.encrypt({"secret": secret}))
    return secret


def describe(row: dict[str, Any], with_status: bool = True) -> dict[str, Any]:
    out = {k: row[k] for k in ("id", "name", "url", "credential_id", "default_branch", "folder_id", "owner", "created_at", "last_fetch_at")}
    out["credential_name"] = None
    if row["credential_id"]:
        try:
            out["credential_name"] = store.get_credential(row["credential_id"])["name"]
        except store.NotFound:
            out["credential_name"] = None
    out["webhook_secret_hint"] = hint(webhook_secret(row))
    if with_status:
        try:
            st = ops.status(row["id"])
            out.update(branch=st["branch"], detached=st["detached"], changed=len(st["files"]), ahead=st["ahead"], behind=st["behind"],
                       upstream=st["upstream"], conflicts=sum(1 for f in st["files"] if f["conflict"]), missing=False)
        except (ops.GitError, store.GitStoreError):
            out.update(branch="", detached=False, changed=0, ahead=0, behind=0, upstream=None, conflicts=0, missing=True)
    return out


def update_repo(repo_id: str, name: str | None, credential_id: str | None, set_credential: bool) -> dict[str, Any]:
    row = store.get_repo(repo_id)
    fields: dict[str, Any] = {}
    if name is not None and name.strip() != row["name"]:
        name = name.strip()
        if not name or len(name) > 120 or "/" in name:
            raise ops.GitError("A repository name of up to 120 characters without '/' is required")
        fields["name"] = name
        if row["folder_id"]:
            try:
                ws.update(row["folder_id"], name=name, git_owner=True)
            except (LookupError, FileExistsError, ValueError):
                pass
    if set_credential:
        if credential_id:
            cred = store.get_credential(credential_id)
            if cred["host"] != credentials.host_of(row["url"]):
                raise ops.GitError(f"Credential {cred['name']!r} is for {cred['host']}, not {credentials.host_of(row['url']) or 'this remote'}")
        fields["credential_id"] = credential_id or None
    return describe(store.update_repo(repo_id, **fields))


def remove_repo(repo_id: str) -> None:
    row = store.get_repo(repo_id)
    with ops.repo_lock(repo_id):
        for link in store.links_for_repo(repo_id):
            try:
                ws.purge(link["node_id"])
            except LookupError:
                pass
        if row["folder_id"]:
            try:
                ws.purge(row["folder_id"])
            except LookupError:
                pass
        store.delete_repo(repo_id)
        ops.remove_repo_files(repo_id)


# ---------------------------------------------------------------- notebooks in repos

def looks_like_notebook(path: str, text: str) -> bool:
    low = path.lower()
    if low.endswith(".ipynb"):
        return True
    if not low.endswith((".py", ".sql")):
        return False
    return text.lstrip().startswith(_DBX_HEADERS) or bool(_PERCENT.search(text))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _subfolder(parent: str, name: str, owner: str) -> str:
    for item in ws.list_nodes(view="folder", parent_id=parent)["items"]:
        if item["kind"] == "folder" and item["name"].lower() == name.lower():
            return item["id"]
    try:
        return ws.create(parent, name, "folder", owner=owner)["id"]
    except FileExistsError:
        return next(i["id"] for i in ws.list_nodes(view="folder", parent_id=parent)["items"] if i["name"].lower() == name.lower())


def _alive(node_id: str) -> bool:
    try:
        return ws.get_node(node_id)["kind"] == "notebook"
    except LookupError:
        return False


def open_notebook(repo_id: str, path: str, owner: str) -> dict[str, Any]:
    """Parse the notebook file in the working tree into the linked workspace node (created on first use, owned by `owner`) and return its id."""
    row = ops.get_row(repo_id)
    rel = ops.safe_rel(path)
    data = ops.read_file(repo_id, rel, None)
    if data["binary"] or data["too_large"]:
        raise ops.GitError("This file is too large or binary to open as a notebook")
    text = data["content"]
    try:
        content, notes, fmt = notebookio.parse(text, rel.rsplit("/", 1)[-1])
    except notebookio.NotebookFormatError as e:
        raise ops.GitError(str(e)) from e
    digest = _digest(text)
    link = store.link_for_path(repo_id, rel)
    if link and _alive(link["node_id"]):
        if link["hash"] != digest:
            ws.save_content(link["node_id"], content)
            store.set_link_hash(link["node_id"], digest)
        return {"node_id": link["node_id"], "format": link["format"], "warnings": notes}
    if row["folder_id"] is None or not _folder_alive(row["folder_id"]):
        folder = _folder_for(row["name"], row["owner"])
        store.update_repo(repo_id, folder_id=folder)
        row["folder_id"] = folder
    parent = row["folder_id"]
    *dirs, filename = rel.split("/")
    for d in dirs:
        parent = _subfolder(parent, d, owner)
    stem = notebookio.stem(filename)
    node = None
    for name in (stem, filename):
        try:
            node = ws.create(parent, name, "notebook", content.get("language") if content.get("language") in ws.LANGUAGES else "python", owner=owner)
            break
        except FileExistsError:
            continue
    if node is None:
        raise ops.Conflict(f"A notebook named {stem!r} already exists in this Git folder")
    ws.save_content(node["id"], content)
    store.save_link(node["id"], repo_id, rel, fmt, digest)
    return {"node_id": node["id"], "format": fmt, "warnings": notes}


def sync_links(repo_id: str) -> None:
    """Make the workspace notebooks of a repository follow its working tree after anything that changes files (pull, merge, branch switch, discard, delete,
    move, conflict resolution, a file edit): a notebook whose file is gone is dropped, so that saving it cannot write the file back, and one whose file
    changed takes the file's content, so that saving it cannot overwrite the new version with an old one (Databricks: incoming changes replace the notebook state)."""
    for link in store.links_for_repo(repo_id):
        if not (ops.repo_dir(repo_id) / link["path"]).is_file():
            try:
                ws.purge(link["node_id"])
            except LookupError:
                pass
            store.delete_link(link["node_id"])
            continue
        try:
            data = ops.read_file(repo_id, link["path"], None)
            if data["binary"] or data["too_large"] or _digest(data["content"]) == link["hash"]:
                continue
            content, _notes, _fmt = notebookio.parse(data["content"], link["path"].rsplit("/", 1)[-1])
            ws.save_content(link["node_id"], content)
            store.set_link_hash(link["node_id"], _digest(data["content"]))
        except (ops.GitError, notebookio.NotebookFormatError, LookupError):
            continue  # a file that no longer parses keeps the notebook as it was; opening it from the Git folder reports why
    mirror_files(repo_id)


def _folder_alive(folder_id: str) -> bool:
    try:
        return ws.get_node(folder_id)["kind"] == "folder"
    except LookupError:
        return False


def write_back(node_id: str, content: dict[str, Any]) -> bool:
    """Called after the editor saved a workspace node: when it is a repo notebook, write the file. True when a file was written."""
    link = store.link_for_node(node_id)
    if link is None:
        return False
    try:
        text, _mime, _ext = notebookio.export(content, link["format"])
    except notebookio.NotebookFormatError as e:
        raise ops.GitError(str(e)) from e
    if link["format"] == "py":
        text = _match_front_matter(text, link["repo_id"], link["path"])
    if _digest(text) == link["hash"]:
        return False
    ops.write_file(link["repo_id"], link["path"], text)
    store.set_link_hash(node_id, _digest(text))
    return True


def _match_front_matter(text: str, repo_id: str, path: str) -> str:
    """jupytext writes a YAML header (kernelspec, tool version) that repos usually do not carry; keep the file's own convention."""
    try:
        current = ops.read_file(repo_id, path, None)["content"]
    except ops.GitError:
        current = ""
    if current.startswith("# ---") or not text.startswith("# ---"):
        return text
    end = text.find("\n# ---\n", 5)
    return text[end + len("\n# ---\n"):].lstrip("\n") if end != -1 else text


def link_info(node_id: str) -> dict[str, Any] | None:
    link = store.link_for_node(node_id)
    if link is None:
        return None
    try:
        row = store.get_repo(link["repo_id"])
        st = ops.status(link["repo_id"])
    except (store.GitStoreError, ops.GitError):
        return None
    mine = next((f for f in st["files"] if f["path"] == link["path"]), None)
    return {"repo_id": row["id"], "repo_name": row["name"], "path": link["path"], "format": link["format"], "branch": st["branch"],
            "changed": mine is not None, "staged": bool(mine and mine["staged"]), "conflict": bool(mine and mine["conflict"]),
            "ahead": st["ahead"], "behind": st["behind"], "total_changed": len(st["files"])}


# ---------------------------------------------------------------- workspace files that mirror the working tree

MAX_MIRRORED_FILES = limits.SNAPSHOT_MAX_FILES
MAX_MIRRORED_BYTES = limits.SNAPSHOT_MAX_BYTES


def file_link_info(node_id: str) -> dict[str, Any] | None:
    """{repo_id, repo_name, path} when a workspace file mirrors a file of a repository; None for an ordinary file."""
    link = store.file_link_for_node(node_id)
    if link is None:
        return None
    try:
        return {"repo_id": link["repo_id"], "repo_name": store.get_repo(link["repo_id"])["name"], "path": link["path"]}
    except store.GitStoreError:
        return None


def locate(folder_id: str) -> tuple[dict[str, Any], str] | None:
    """The repository whose Git folder holds `folder_id` (or is it) and the folder's path inside the working tree; None for a folder outside every Git folder."""
    try:
        crumbs = ws.item(folder_id)["breadcrumb"]
    except LookupError:
        return None
    repos = {r["folder_id"]: r for r in store.list_repos() if r["folder_id"]}
    for i, c in enumerate(crumbs):
        if c["id"] in repos:
            return repos[c["id"]], "/".join(x["name"] for x in crumbs[i + 1:])
    return None


def write_through(node: dict[str, Any]) -> bool:
    """Called after a workspace file was created or saved: when it lives in a Git folder, write its content to the working tree (a new file creates it there and links
    it). True when a file was written. Raises ops.GitError when the working tree refuses (a path that exists, a name git cannot hold)."""
    link = store.file_link_for_node(node["id"])
    if link is not None:
        repo_id, rel, create = link["repo_id"], link["path"], False
    else:
        where = locate(node["parent_id"])
        if where is None:
            return False
        repo, rel_dir = where
        repo_id, rel, create = repo["id"], f"{rel_dir}/{node['name']}" if rel_dir else node["name"], True
    ops.get_row(repo_id)  # the working tree must exist: a write would otherwise create it
    current, blob = ws.file_blob(node["id"])
    st = ops.write_blob(repo_id, rel, blob, create=create)
    store.save_file_link(node["id"], repo_id, ops.safe_rel(rel), current["sha256"], current["size"], st.st_mtime_ns)
    return True


def _is_notebook_file(rel: str, path: Any, size: int) -> bool:
    """Notebook files are opened through `open_notebook` (a notebook node), not mirrored as files."""
    low = rel.lower()
    if low.endswith(".ipynb"):
        return True
    if not low.endswith((".py", ".sql")) or size > ops.MAX_FILE_BYTES:
        return False
    try:
        return looks_like_notebook(rel, path.read_text("utf-8"))
    except (OSError, UnicodeDecodeError):
        return False


def _walk(root: Any) -> list[tuple[str, Any, os.stat_result]]:
    """Every regular file of the working tree as (relative path, path, stat), sorted; `.git` and symbolic links are left out (a link could lead out of the tree)."""
    out: list[tuple[str, Any, os.stat_result]] = []
    stack = [(root, "")]
    while stack:
        base, prefix = stack.pop()
        with os.scandir(base) as it:
            for e in it:
                if e.name == ".git" or e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    stack.append((base / e.name, f"{prefix}{e.name}/"))
                elif e.is_file(follow_symlinks=False):
                    out.append((prefix + e.name, base / e.name, e.stat(follow_symlinks=False)))
    out.sort(key=lambda f: f[0])
    return out


def mirror_files(repo_id: str) -> None:
    """Makes the workspace files under the repository's folder follow the working tree: new files appear, changed files take the file's content, files that are gone
    leave (with folders that were left empty). A file over the workspace file limit, a name the workspace cannot hold and a notebook file are not mirrored, and
    only the first 5,000 files (500 MB) are, like a run snapshot. Running it twice in a row changes nothing. A failure is logged and never fails the git operation that
    called it."""
    try:
        _mirror(repo_id)
    except (ops.GitError, store.GitStoreError, LookupError, OSError, ValueError, FileExistsError) as e:
        log.warning("Git folder %s: the workspace files could not be updated from the working tree: %s", repo_id, e)


def _mirror(repo_id: str) -> None:
    row = store.get_repo(repo_id)
    if not row["folder_id"] or not _folder_alive(row["folder_id"]):
        return
    root = ops.repo_dir(repo_id)
    if not (root / ".git").exists():
        return
    owner = row["owner"]
    links = {l["path"]: l for l in store.file_links_for_repo(repo_id)}
    live = {f["id"] for f in ws.files_below(row["folder_id"])[1]}
    dirs: dict[str, str] = {"": row["folder_id"]}
    seen: set[str] = set()
    count = total = 0

    def folder_for(rel_dir: str) -> str:
        if rel_dir not in dirs:
            parent, _, name = rel_dir.rpartition("/")
            dirs[rel_dir] = _subfolder(folder_for(parent), name, owner)
        return dirs[rel_dir]

    for rel, path, st in _walk(root):
        if st.st_size > limits.WORKSPACE_FILE_MAX_BYTES or count >= MAX_MIRRORED_FILES or total + st.st_size > MAX_MIRRORED_BYTES:
            continue
        link = links.get(rel)
        if link is not None and link["node_id"] in live and link["size"] == st.st_size and link["mtime_ns"] == st.st_mtime_ns:
            seen.add(rel)
            count, total = count + 1, total + st.st_size
            continue
        name = rel.rpartition("/")[2]
        try:
            ws.clean_name(name)
        except ValueError:
            continue
        if link is None and _is_notebook_file(rel, path, st.st_size):
            continue
        with open(path, "rb") as f:
            staged = blobs.stage(f, limits.WORKSPACE_FILE_MAX_BYTES)
        if link is not None and link["node_id"] in live:
            node, _changed = ws.save_file(link["node_id"], staged)
        else:
            try:
                node = ws.create_file(folder_for(rel.rpartition("/")[0]), name, staged, owner=owner)
            except FileExistsError:
                continue  # a notebook or another item of that name is in the way
        store.save_file_link(node["id"], repo_id, rel, node["sha256"], node["size"], st.st_mtime_ns)
        seen.add(rel)
        count, total = count + 1, total + st.st_size
    gone = [l for l in links.values() if l["path"] not in seen]
    parents: set[str] = set()
    for l in gone:
        try:
            parents.add(ws.item(l["node_id"])["parent_id"])
            ws.purge(l["node_id"])
        except LookupError:
            pass
        store.delete_file_link(l["node_id"])
    for folder_id in parents:
        _prune_empty(folder_id, row["folder_id"])


def _prune_empty(folder_id: str | None, top: str) -> None:
    """Removes the folders a vanished file left empty, from `folder_id` up to (not including) the repository's folder: git does not track folders, so they would stay for good."""
    try:
        base = ws.item(top)["path"] + "/"
        while folder_id and folder_id != top:
            node = ws.item(folder_id)
            if node["kind"] != "folder" or not node["path"].startswith(base) or ws.list_nodes(view="folder", parent_id=folder_id)["items"]:
                return
            ws.purge(folder_id)
            folder_id = node["parent_id"]
    except LookupError:
        return
