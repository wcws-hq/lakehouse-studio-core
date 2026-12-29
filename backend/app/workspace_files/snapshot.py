# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A private, read-only copy of the workspace files a person may read, for a sandboxed run.

A kernel or a job task that runs a notebook gets `sys.path` entries and a working directory made of workspace files (Databricks: the notebook's own folder, and the
root of the Git folder it is in, are on the path of the run: docs.databricks.com/gcp/en/files/workspace-modules). The run never sees the platform's data directory, so the
platform copies what the run's person may read into a directory the run is given read-only:

    build(principal_id, folder_id, dest)     materialises every file below `folder_id` the person may read, keeping the relative paths
    python_path_folders(principal_id, nb)    the folders to build for a notebook: its own folder and, inside a Git folder, the repository's folder

Only the resolver decides what goes in (`rbac.can_object(principal, "file", id, "CAN_VIEW")`, folder and file access lists and the workspace visibility setting
included), so a file someone else keeps private never reaches a run started by another person. `dest` belongs to the caller and is made 0750 with 0640 files. Names in the
workspace cannot contain '/' or be '..' (store.clean_name), links are never followed and never created, and a path that would leave `dest` is refused, so nothing is
written outside it.

Calling `build` again for the same folder is cheap: a manifest in `dest` records every file's hash, size and modification time, and a file that still matches is not
written again. Files that were deleted, made unreadable for this person or replaced are removed (and folders left empty), and anything in `dest` the manifest does not
know (a stray file, a link) is deleted too, so the directory always ends up equal to what `SnapshotInfo.digest` describes.
"""
import hashlib
import json
import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

from app.auth import rbac
from app.stores import workspace as ws
from app.workspace_files import blobs, limits

MANIFEST = ".lakehouse-snapshot.json"  # a workspace file cannot have this path in the snapshot
FILE_MODE = 0o640
DIR_MODE = 0o750


@dataclass(frozen=True)
class SnapshotInfo:
    files: int  # files in the snapshot
    bytes: int  # their total size
    truncated: bool  # more readable files existed than max_files / max_bytes allow; the first ones, by path, are in
    digest: str  # sha256 over every (relative path, content hash) pair: the same files with the same content always give the same digest
    changed: bool  # something was written or removed (False: the directory already matched)
    missing: int  # readable files whose content was not on disk (skipped; should be 0)


def _digest(entries: list[tuple[str, str]]) -> str:
    h = hashlib.sha256()
    for rel, sha in entries:
        h.update(f"{rel}\0{sha}\n".encode())
    return h.hexdigest()


def _readable(principal_id: str, folder_id: str) -> list[dict]:
    """The files below the folder that the person may read, ordered by path."""
    _name, found = ws.files_below(folder_id)
    with rbac.bulk():
        return [f for f in found if f["path"] != MANIFEST and rbac.can_object(principal_id, "file", f["id"], "CAN_VIEW")]


def _load_manifest(dest: Path) -> dict[str, dict]:
    try:
        data = json.loads((dest / MANIFEST).read_text("utf-8"))
        files = data["files"]
        return files if isinstance(files, dict) else {}
    except (OSError, ValueError, KeyError):
        return {}


def _check_rel(rel: str) -> None:
    """A relative path is names joined by '/': no empty part, '.', '..', backslash or NUL. The workspace cannot hold such a name, so this refuses a store that went wrong."""
    if any(part in ("", ".", "..") or "\\" in part or "\0" in part for part in rel.split("/")):
        raise ValueError(f"'{rel}' is not a path inside the snapshot directory")


def _inside(dest: Path, path: Path) -> bool:
    try:
        return path.resolve().is_relative_to(dest)
    except OSError:
        return False


def _sweep(dest: Path, keep: set[str]) -> int:
    """Removes whatever under `dest` is not a wanted regular file or a directory on the way to one: links (never followed), stray files, folders left empty."""
    removed = 0
    wanted_dirs = {str(Path(rel).parent) for rel in keep}
    wanted_dirs |= {str(p) for rel in keep for p in Path(rel).parents}
    stack = [dest]
    while stack:
        base = stack.pop()
        with os.scandir(base) as it:
            entries = list(it)
        for e in entries:
            rel = os.path.relpath(e.path, dest)
            if e.is_symlink():
                os.unlink(e.path)
                removed += 1
            elif e.is_dir(follow_symlinks=False):
                if rel in wanted_dirs:
                    stack.append(Path(e.path))
                else:
                    shutil.rmtree(e.path, ignore_errors=True)
                    removed += 1
            elif rel not in keep and rel != MANIFEST:
                os.unlink(e.path)
                removed += 1
    return removed


def _write(dest: Path, rel: str, blob: Path, made: set[Path]) -> os.stat_result:
    target = dest.joinpath(*rel.split("/"))
    parent = target.parent
    if parent not in made:
        parent.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
        if not _inside(dest, parent):
            raise ValueError(f"'{rel}' would leave the snapshot directory")
        d = parent
        while True:  # mkdir applies the umask to the folders it creates on the way
            os.chmod(d, DIR_MODE)
            made.add(d)
            if d == dest:
                break
            d = d.parent
    tmp = parent / f".{uuid.uuid4().hex}.tmp"
    try:
        shutil.copyfile(blob, tmp)
        os.chmod(tmp, FILE_MODE)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return target.stat()


def build(principal_id: str, folder_id: str, dest: Path, *, max_files: int = limits.SNAPSHOT_MAX_FILES, max_bytes: int = limits.SNAPSHOT_MAX_BYTES) -> SnapshotInfo:
    """Makes `dest` hold exactly the files below `folder_id` that `principal_id` may read (see the module docstring). Raises LookupError when the folder does not exist
    and ValueError when `dest` is a link."""
    dest = Path(dest)
    if dest.is_symlink():
        raise ValueError("the snapshot directory must not be a link")
    dest.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    os.chmod(dest, DIR_MODE)
    real = dest.resolve()

    wanted: list[dict] = []
    total, truncated = 0, False
    for f in _readable(principal_id, folder_id):
        if len(wanted) >= max_files or total + (f["size"] or 0) > max_bytes:
            truncated = True
            break
        wanted.append(f)
        total += f["size"] or 0

    for f in wanted:
        _check_rel(f["path"])
    known = _load_manifest(real)
    changed = _sweep(real, {f["path"] for f in wanted}) > 0  # first: no link, stray file or folder is left to write through
    made: set[Path] = set()
    entries: list[tuple[str, str]] = []
    manifest: dict[str, dict] = {}
    missing = 0
    for f in wanted:
        rel = f["path"]
        have = known.get(rel)
        target = real.joinpath(*rel.split("/"))
        if have and have["sha256"] == f["sha256"]:
            try:
                st = target.lstat()
                if st.st_size == f["size"] and st.st_mtime_ns == have["mtime_ns"] and not target.is_symlink():
                    manifest[rel] = have
                    entries.append((rel, f["sha256"]))
                    continue
            except OSError:
                pass
        try:
            blob = blobs.open_blob(f["id"], f["sha256"])
        except FileNotFoundError:
            missing += 1
            continue
        st = _write(real, rel, blob, made)
        manifest[rel] = {"sha256": f["sha256"], "size": f["size"], "mtime_ns": st.st_mtime_ns}
        entries.append((rel, f["sha256"]))
        changed = True

    if missing and _sweep(real, set(manifest)):
        changed = True  # a file whose content was not on disk must not stay behind with an older version
    digest = _digest(entries)
    if changed or not (real / MANIFEST).exists() or _load_manifest(real).keys() != manifest.keys():
        tmp = real / f".{uuid.uuid4().hex}.tmp"
        tmp.write_text(json.dumps({"digest": digest, "files": manifest}, sort_keys=True), "utf-8")
        os.chmod(tmp, FILE_MODE)
        os.replace(tmp, real / MANIFEST)
    return SnapshotInfo(files=len(entries), bytes=sum(m["size"] or 0 for m in manifest.values()), truncated=truncated, digest=digest, changed=changed, missing=missing)


def python_path_folders(principal_id: str, notebook_id: str) -> list[str]:
    """The folders whose snapshot belongs on `sys.path` for a notebook run by `principal_id`: the notebook's own folder first and, when it is inside a Git folder, that
    repository's folder (Databricks adds the notebook's directory, and the repository root for a Git folder). Empty when the person may not even view the notebook or
    it does not exist."""
    from app.git import service as git_service  # local: that module builds on the workspace store as well

    try:
        node = ws.item(notebook_id, "notebook")
    except LookupError:
        return []
    if node["trashed_at"] is not None or not rbac.can_object(principal_id, "notebook", notebook_id, "CAN_VIEW"):
        return []
    out = [node["parent_id"]] if node["parent_id"] else []
    where = git_service.locate(node["parent_id"]) if node["parent_id"] else None
    if where is not None and where[0]["folder_id"] and where[0]["folder_id"] not in out:
        out.append(where[0]["folder_id"])
    return out
