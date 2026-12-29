# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Running job tasks from a git repository: each task run gets its own clean worktree of the requested ref.

A task `source` is {"type": "git", "repo_id", "branch", "path"}. `checkout` fetches the remote, resolves the branch to a
commit (or uses the commit a push webhook delivered for that branch), adds a detached `git worktree` for that commit, hands
back its path and removes it afterwards, so tasks never see local edits, other runs' files or each other's build output.
The resolved commit is recorded on the job run.
"""
import shutil
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from app.git import ops
from app.paths import data_dir
from app.stores import git as store

_cleaned = False
_clean_lock = threading.Lock()


@dataclass
class Checkout:
    root: Path  # the worktree
    path: Path  # root joined with the task's path
    sha: str
    repo_id: str
    repo_name: str
    branch: str


def normalize(source: Any, where: str) -> dict[str, str]:
    """Validated source or ValueError with a user message."""
    if not isinstance(source, dict) or source.get("type") != "git":
        raise ValueError(f"{where}: source must be {{type: 'git', repo_id, branch, path}}")
    try:
        row = store.get_repo(str(source.get("repo_id", "")))
    except store.NotFound as e:
        raise ValueError(f"{where}: choose an existing Git folder") from e
    try:
        branch = ops.check_ref(str(source.get("branch") or row["default_branch"] or ""), "branch")
        path = ops.safe_rel(str(source.get("path") or ""))
    except ops.GitError as e:
        raise ValueError(f"{where}: {e}") from e
    return {"type": "git", "repo_id": row["id"], "branch": branch, "path": path}


def _worktrees() -> Path:
    return data_dir("git", "worktrees")


def _clean_leftovers() -> None:
    """Worktrees of runs that died with the server are removed once per process."""
    global _cleaned
    with _clean_lock:
        if _cleaned:
            return
        _cleaned = True
        shutil.rmtree(_worktrees(), ignore_errors=True)
        _worktrees()
        for row in store.list_repos():
            try:
                ops.git(row["id"], "worktree", "prune")
            except ops.GitError:
                pass


def resolve_sha(row: dict[str, Any], branch: str, push: dict[str, Any] | None) -> str:
    """Commit to run: the pushed commit when a webhook delivered one for this branch, else the branch head after a fetch."""
    ops.fetch(row)
    if push and push.get("repo_id") == row["id"] and push.get("branch") == branch and push.get("sha"):
        sha = ops.git(row["id"], "rev-parse", "--verify", "--quiet", f"{push['sha']}^{{commit}}", ok_codes=(0, 1)).strip()
        if not sha:
            raise ops.GitError(f"Commit {push['sha'][:8]} from the push is not available after fetching")
        return sha
    for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}", f"refs/tags/{branch}"):
        sha = ops.git(row["id"], "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", ok_codes=(0, 1)).strip()
        if sha:
            return sha
    raise ops.GitError(f"Branch {branch!r} does not exist in {row['name']}")


@contextmanager
def checkout(source: dict[str, str], run_id: int, task_key: str, push: dict[str, Any] | None = None) -> Iterator[Checkout]:
    _clean_leftovers()
    row = ops.get_row(source["repo_id"])
    sha = resolve_sha(row, source["branch"], push)
    safe_key = "".join(c if c.isalnum() or c in "-_" else "_" for c in task_key)[:40]
    dest = _worktrees() / f"run{run_id}-{safe_key}-{uuid.uuid4().hex[:6]}"
    with ops.repo_lock(row["id"]):
        ops.git(row["id"], "worktree", "add", "--detach", "--force", str(dest), sha)
    try:
        target = (dest / source["path"]).resolve() if source["path"] else dest.resolve()
        if not str(target).startswith(str(dest.resolve())):
            raise ops.GitError("The task path leaves the repository")
        if not target.exists():
            raise ops.GitError(f"{source['path'] or '/'} does not exist in {row['name']} at {sha[:8]}")
        yield Checkout(root=dest, path=target, sha=sha, repo_id=row["id"], repo_name=row["name"], branch=source["branch"])
    finally:
        with ops.repo_lock(row["id"]):
            try:
                ops.git(row["id"], "worktree", "remove", "--force", str(dest))
            except ops.GitError:
                shutil.rmtree(dest, ignore_errors=True)
                try:
                    ops.git(row["id"], "worktree", "prune")
                except ops.GitError:
                    pass
