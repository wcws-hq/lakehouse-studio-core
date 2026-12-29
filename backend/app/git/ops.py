# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Git operations on cloned repositories, through GitPython's command runner and the system git.

Every command runs with `credentials.base_env()` (no prompts, no system or global config, no credential helpers, no hooks, no redirects, no submodule work, restricted transports);
commands that reach a remote also get that repository's credential, and the validated address of its host, through `credentials.auth_env`. Paths coming from the
API are validated to stay inside the working tree and out of `.git`. Mutating operations hold a per-repository lock. Every remote command has a time limit, and a clone
also a size limit (`LAKEHOUSE_GIT_MAX_CLONE_MB`, default 1024).
"""
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections import defaultdict
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from git import Git
from git.exc import GitCommandError

from app.git import credentials
from app.git.vault import redact
from app.paths import data_dir
from app.stores import git as store

MAX_FILE_BYTES = 2_000_000
MAX_TREE_ENTRIES = 2000
NETWORK_TIMEOUT = 180
LOCAL_TIMEOUT = 60
CLONE_MB_ENV = "LAKEHOUSE_GIT_MAX_CLONE_MB"
DEFAULT_CLONE_MB = 1024
MAX_CLONE_FILES = 200_000


def max_clone_bytes() -> int:
    """The most a clone may write (objects and working tree together): LAKEHOUSE_GIT_MAX_CLONE_MB megabytes, 1024 when unset or not a positive number."""
    raw = os.environ.get(CLONE_MB_ENV, "")
    return (int(raw) if raw.isdigit() and int(raw) > 0 else DEFAULT_CLONE_MB) * 2**20


_REF_BAD = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{|//|\.lock(/|$)|^/|/$|^\.|/\.|\.$|^HEAD$")  # what `git check-ref-format --branch` refuses, so the refusal is ours and not git's hint text
_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")
ZERO_SHA = "0" * 40


class GitError(Exception):
    status = 400


class NotFound(GitError):
    status = 404


class Conflict(GitError):
    status = 409


@dataclass(frozen=True)
class Identity:
    name: str
    email: str

    def env(self) -> dict[str, str]:
        return {"GIT_AUTHOR_NAME": self.name, "GIT_AUTHOR_EMAIL": self.email, "GIT_COMMITTER_NAME": self.name, "GIT_COMMITTER_EMAIL": self.email}


_locks: dict[str, threading.RLock] = defaultdict(threading.RLock)


@contextmanager
def repo_lock(repo_id: str) -> Iterator[None]:
    with _locks[repo_id]:
        yield


def repos_dir() -> Path:
    return data_dir("git", "repos")


def repo_dir(repo_id: str) -> Path:
    return repos_dir() / repo_id


_UNKNOWN_HOST = re.compile(r"could not resolve host:? ?(\S*)", re.I)
_NO_CONNECT = re.compile(r"(?:failed to connect to|could not connect to server|connect to host) ?(\S*)", re.I)


def _explain(stderr: str, timeout: int) -> str | None:
    """A sentence for the failures people meet with a remote (no answer, refused login, unknown or unreachable host, missing repository, a changed SSH host key),
    in place of git's own text, which can carry server paths. None for anything else, which is shown as git wrote it."""
    low = stderr.lower()
    if low.startswith("timeout:"):
        return f"The remote did not answer within {timeout} seconds. Check that it is reachable, then try again."
    if any(k in low for k in ("could not read username", "could not read password", "authentication failed", "permission denied (publickey", "access denied",
                              "returned error: 401", "returned error: 403", "invalid username or password", "http 401", "http 403")):
        return "Authentication failed. The remote needs a valid credential with access to this repository: choose one that can read it, and write to it to push."
    if "host key verification failed" in low or "remote host identification has changed" in low:
        return "The server's SSH host key does not match the one on record. Check the host key of the credential."
    if (m := _UNKNOWN_HOST.search(stderr)):
        return f"Could not resolve the host name {m.group(1) or 'of the remote'}. Check the repository URL."
    if any(k in low for k in ("connection refused", "failed to connect", "connection timed out", "could not connect", "network is unreachable")):
        host = (m.group(1) if (m := _NO_CONNECT.search(stderr)) else "").strip(":.,'\"")
        return f"Could not connect to {host or 'the remote'}. Check the repository URL and that the server is reachable from here."
    if "repository not found" in low or "returned error: 404" in low or "http 404" in low:
        return "Repository not found. Check the URL, and that the credential can see this repository."
    if "redirect" in low or re.search(r"returned error: 30[12378]", low):
        return "The remote answered with a redirect, which Git folders do not follow. Use the repository's final URL (the address your Git host shows for cloning)."
    return None


def _message(stderr: str, args: list[str], status: Any, timeout: int, secrets: dict[str, Any] | None) -> str:
    """What the person is told when `git <args>` fails: a sentence for the usual remote failures, else git's own last lines with secrets removed."""
    stderr = stderr.strip().removeprefix("stderr:").strip()
    if len(stderr) > 1 and stderr[0] == stderr[-1] == "'":  # GitPython wraps the text in one pair of quotes
        stderr = stderr[1:-1]
    stderr = stderr.strip()
    return _explain(stderr, timeout) or redact("\n".join(ln for ln in stderr.splitlines() if ln.strip())[-900:] or f"git {args[0]} failed (exit {status})", secrets or {})


def _run(cwd: Path | None, args: list[str], *, env: dict[str, str] | None = None, text: bool = True, timeout: int = LOCAL_TIMEOUT,
         ok_codes: tuple[int, ...] = (0,), secrets: dict[str, Any] | None = None) -> Any:
    """Run `git <args>`. Returns stdout (str, or bytes when text=False). Raises GitError with a scrubbed message."""
    merged = {**credentials.base_env(), **(env or {})}
    try:
        g = Git(str(cwd)) if cwd is not None else Git()
        out = g.execute(["git", *args], env=merged, stdout_as_string=text, strip_newline_in_stdout=False, kill_after_timeout=timeout,
                        with_exceptions=True)
        return out
    except GitCommandError as e:
        if e.status in ok_codes:
            return (e.stdout or "") if text else (e.stdout or b"")
        stderr = e.stderr if isinstance(e.stderr, str) else (e.stderr or b"").decode("utf-8", "replace")
        raise GitError(_message(stderr, args, e.status, timeout, secrets)) from None


def _tree_exceeds(root: Path, max_bytes: int, max_files: int) -> bool:
    """True once the files under `root` (the .git directory included, links counted as links) pass `max_bytes` or `max_files`. Stops walking at the first excess."""
    files = total = 0
    stack = [str(root)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                        continue
                    files += 1
                    total += e.stat(follow_symlinks=False).st_size
                    if files > max_files or total > max_bytes:
                        return True
        except OSError:
            continue  # a directory that vanished or cannot be read counts as empty
    return False


def _run_clone(args: list[str], env: dict[str, str], dest: Path, secrets: dict[str, Any] | None) -> None:
    """`git clone` with a time limit and a size limit. git runs in its own process group; a watchdog loop (every second) kills the group when it has run for
    NETWORK_TIMEOUT seconds or when `dest` holds more than max_clone_bytes() or MAX_CLONE_FILES files, so a huge or endless repository cannot fill the disk. Raises GitError."""
    max_bytes = max_clone_bytes()
    full_env = {**os.environ, **credentials.base_env(), **env}
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(["git", *args], env=full_env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err, start_new_session=True)
        deadline, stopped = time.monotonic() + NETWORK_TIMEOUT, ""
        while True:
            try:
                proc.wait(timeout=1.0)
                break
            except subprocess.TimeoutExpired:
                pass
            if time.monotonic() > deadline:
                stopped = "timeout"
            elif _tree_exceeds(dest, max_bytes, MAX_CLONE_FILES):
                stopped = "size"
            if stopped:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                break
        if not stopped and proc.returncode == 0 and _tree_exceeds(dest, max_bytes, MAX_CLONE_FILES):
            stopped = "size"  # a clone that finished between two checks of the watchdog is judged once it is done
        err.seek(0)
        stderr = err.read(65536).decode("utf-8", "replace")
    if stopped == "size":
        raise GitError(f"The repository is larger than a Git folder may be here ({max_bytes // 2**20} MB or {MAX_CLONE_FILES:,} files). Nothing was cloned.")
    if stopped == "timeout":
        raise GitError(_message("timeout:", args, None, NETWORK_TIMEOUT, secrets))
    if proc.returncode != 0:
        raise GitError(_message(stderr, args, proc.returncode, NETWORK_TIMEOUT, secrets))


def git(repo_id: str, *args: str, text: bool = True, ok_codes: tuple[int, ...] = (0,), env: dict[str, str] | None = None) -> Any:
    return _run(repo_dir(repo_id), list(args), text=text, ok_codes=ok_codes, env=env)


def git_remote(row: dict[str, Any], *args: str, identity: Identity | None = None) -> str:
    """A command that talks to the repository's remote, with its credential."""
    try:
        with credentials.auth_env(row["url"], row["credential_id"]) as env:
            if identity:
                env.update(identity.env())
            secrets = credentials.secrets_of(store.get_credential(row["credential_id"])) if row["credential_id"] else {}
            return _run(repo_dir(row["id"]), list(args), env=env, timeout=NETWORK_TIMEOUT, secrets=secrets)
    except credentials.CredentialError as e:
        raise GitError(str(e)) from e


def check_ref(name: str, what: str = "branch") -> str:
    name = name.strip()
    if not name or name.startswith("-") or _REF_BAD.search(name) or len(name) > 200:
        raise GitError(f"{name!r} is not a valid {what} name")
    return name


def check_rev(rev: str) -> str:
    rev = rev.strip()
    if not rev or rev.startswith("-") or any(c in rev for c in "\x00\n\r ") or len(rev) > 200:
        raise GitError("Invalid revision")
    return rev


def safe_rel(path: str | None) -> str:
    """A repo-relative POSIX path with no `..`, no absolute prefix and nothing inside `.git`. Empty string is the root."""
    p = (path or "").replace("\\", "/").strip("/")
    parts = [s for s in p.split("/") if s not in ("", ".")]
    if any(s == ".." or s.lower() == ".git" or "\x00" in s for s in parts):
        raise GitError("Invalid path")
    return "/".join(parts)


def _abs(repo_id: str, rel: str, must_exist: bool = False, follow: bool = True) -> Path:
    """Absolute path of `rel` inside the working tree. Reading or writing follows symlinks, so the real location must stay
    inside the tree; with follow=False (delete, move) the link itself is the target and only its parent is resolved."""
    root = repo_dir(repo_id).resolve()
    target = (root / rel) if rel else root
    # resolve the deepest existing parent so a symlink cannot lead out of the working tree
    try:
        probe = target.parent if (not follow and rel) else target
        while not (probe.exists() or probe.is_symlink()) and probe != root:
            probe = probe.parent
        if not probe.resolve().is_relative_to(root):
            raise GitError("Path leaves the repository")
        if must_exist and not (target.exists() or target.is_symlink()):
            raise NotFound(f"{rel} does not exist")
    except OSError as e:  # a name or path longer than the file system allows (ENAMETOOLONG)
        raise GitError(f"{rel[:80]}... cannot be used: {e.strerror or 'the file system refuses this path'}") from e
    return target


def get_row(repo_id: str) -> dict[str, Any]:
    row = store.get_repo(repo_id)
    if not (repo_dir(repo_id) / ".git").exists():
        raise NotFound("The repository's files are missing on disk")
    return row


# ---------------------------------------------------------------- clone and sync

def clone(repo_id: str, url: str, credential_id: str | None, branch: str | None) -> str:
    """Clone into data_dir('git','repos', repo_id). Returns the checked out branch name ('' for an empty remote). The clone is made in a scratch directory next to the
    final one, under a time limit and a size limit (`_run_clone`), and moved into place only when it finished; a failed or stopped clone leaves nothing behind."""
    dest = repo_dir(repo_id)
    scratch = repos_dir() / f".clone-{repo_id}"
    args = ["clone", "--quiet", "--no-recurse-submodules"]
    if branch:
        args += ["--branch", check_ref(branch)]
    args += ["--", url, str(scratch)]
    try:
        with credentials.auth_env(url, credential_id) as env:
            secrets = credentials.secrets_of(store.get_credential(credential_id)) if credential_id else {}
            try:
                _run_clone(args, env, scratch, secrets)
                os.replace(scratch, dest)
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
    except GitError:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    except credentials.CredentialError as e:
        raise GitError(str(e)) from e
    # never persist anything but the plain URL, and never rely on the host's global identity
    _run(dest, ["remote", "set-url", "origin", url])
    return current_branch(repo_id)


def current_branch(repo_id: str) -> str:
    return _run(repo_dir(repo_id), ["symbolic-ref", "--quiet", "--short", "HEAD"], ok_codes=(0, 1)).strip()


def has_commits(repo_id: str) -> bool:
    try:
        _run(repo_dir(repo_id), ["rev-parse", "--verify", "--quiet", "HEAD"])
        return True
    except GitError:
        return False


def fetch(row: dict[str, Any]) -> None:
    with repo_lock(row["id"]):
        git_remote(row, "fetch", "--prune", "--tags", "--no-recurse-submodules", "origin")
        store.update_repo(row["id"], last_fetch_at=store.now_ms())


def _no_merge_in_progress(repo_id: str) -> None:
    """Pull, merge, checkout and branch creation would stack on an unfinished merge (git refuses some of them with a bare index error, and a second merge would report the old conflicts)."""
    if merge_state(repo_id) is not None:
        raise Conflict("A merge is in progress. Resolve its conflicts and commit, or abort the merge, first.")


def _merged_message(out: str, what: str) -> str:
    if "already up to date" in out.lower():
        return "Already up to date."
    return f"{what} (fast-forward)." if "fast-forward" in out.lower() else f"{what}."


def pull(row: dict[str, Any], identity: Identity) -> dict[str, Any]:
    """Fetch and merge the upstream branch. A merge that stops on conflicts is reported, not raised."""
    with repo_lock(row["id"]):
        _no_merge_in_progress(row["id"])
        if not status(row["id"])["upstream"]:
            raise GitError("This branch has no upstream branch to pull from. Push it first.")
        try:
            out = git_remote(row, "pull", "--no-rebase", "--no-edit", "--no-recurse-submodules", identity=identity)
        except GitError as e:
            files = conflicted_paths(row["id"])
            if files:
                return {"merged": False, "conflicts": files, "message": "Merge stopped on conflicts. Resolve them, then commit."}
            raise e
        store.update_repo(row["id"], last_fetch_at=store.now_ms())
        return {"merged": True, "conflicts": [], "message": _merged_message(out, "Pulled the remote changes")}


def push(row: dict[str, Any]) -> str:
    with repo_lock(row["id"]):
        branch = current_branch(row["id"])
        if not branch:
            raise GitError("Check out a branch before pushing")
        args = ["push", "--porcelain"]
        if not status(row["id"])["upstream"]:
            args.append("--set-upstream")
        try:
            out = git_remote(row, *args, "origin", f"refs/heads/{branch}:refs/heads/{branch}")
        except GitError as e:
            if any(k in str(e) for k in ("non-fast-forward", "fetch first", "Updates were rejected")):
                raise Conflict(f"The remote has commits that {branch!r} does not have. Pull them first, then push again.") from None
            raise
        flag = next((ln[0] for ln in out.splitlines() if "\t" in ln), "=")
        return {"*": f"Pushed {branch} as a new branch on the remote.", "=": f"Nothing to push: {branch} is up to date on the remote."}.get(flag, f"Pushed {branch} to the remote.")


# ---------------------------------------------------------------- status

def conflicted_paths(repo_id: str) -> list[str]:
    out = git(repo_id, "ls-files", "-u", "-z")
    return sorted({rec.split("\t", 1)[1] for rec in out.split("\0") if "\t" in rec})


def merge_state(repo_id: str) -> dict[str, Any] | None:
    head = repo_dir(repo_id) / ".git" / "MERGE_HEAD"
    if not head.exists():
        return None
    sha = head.read_text().strip()
    refs = git(repo_id, "for-each-ref", "--points-at", sha, "--format=%(refname)", "refs/heads", "refs/remotes").split()
    full = next((r for r in refs if not r.endswith("/HEAD")), "")
    name = full.removeprefix("refs/heads/").removeprefix("refs/remotes/") or sha[:8]
    msg_file = repo_dir(repo_id) / ".git" / "MERGE_MSG"
    message = next((ln for ln in msg_file.read_text().splitlines() if ln.strip() and not ln.startswith("#")), "") if msg_file.exists() else ""
    return {"sha": sha, "name": name, "message": message}


def status(repo_id: str) -> dict[str, Any]:
    out = git(repo_id, "status", "--porcelain=v2", "--branch", "-z", "--untracked-files=all")
    info: dict[str, Any] = {"branch": "", "head": None, "upstream": None, "ahead": 0, "behind": 0, "detached": False}
    files: list[dict[str, Any]] = []
    records = out.split("\0")
    i = 0
    while i < len(records):
        rec = records[i]
        i += 1
        if not rec:
            continue
        if rec.startswith("# branch.oid "):
            v = rec.split(" ", 2)[2]
            info["head"] = None if v == "(initial)" else v
        elif rec.startswith("# branch.head "):
            v = rec.split(" ", 2)[2]
            info["detached"] = v == "(detached)"
            info["branch"] = "" if v == "(detached)" else v
        elif rec.startswith("# branch.upstream "):
            info["upstream"] = rec.split(" ", 2)[2]
        elif rec.startswith("# branch.ab "):
            a, b = rec.split(" ")[2:4]
            info["ahead"], info["behind"] = int(a[1:]), abs(int(b))
        elif rec.startswith("1 "):
            parts = rec.split(" ", 8)
            files.append(_entry(parts[8], parts[1]))
        elif rec.startswith("2 "):
            parts = rec.split(" ", 9)
            e = _entry(parts[9], parts[1])
            e["orig_path"] = records[i]
            i += 1
            files.append(e)
        elif rec.startswith("u "):
            parts = rec.split(" ", 10)
            e = _entry(parts[10], parts[1])
            e.update(conflict=True, staged=False, unstaged=False)
            files.append(e)
        elif rec.startswith("? "):
            files.append({"path": rec[2:], "index": ".", "worktree": "?", "staged": False, "unstaged": True, "untracked": True, "conflict": False})
    files.sort(key=lambda f: f["path"].lower())
    if not info["branch"] and not info["detached"]:
        info["branch"] = current_branch(repo_id)
    return {**info, "files": files, "merging": merge_state(repo_id), "clean": not files}


def _entry(path: str, xy: str) -> dict[str, Any]:
    x, y = xy[0], xy[1]
    return {"path": path, "index": x, "worktree": y, "staged": x != ".", "unstaged": y != ".", "untracked": False, "conflict": False}


def branches(repo_id: str) -> dict[str, Any]:
    out = git(repo_id, "for-each-ref", "--format=%(refname)%1f%(objectname)%1f%(upstream:short)%1f%(HEAD)", "refs/heads", "refs/remotes")
    local: list[dict[str, Any]] = []
    remote: list[str] = []
    for ln in out.splitlines():
        ref, sha, upstream, head = ln.split("\x1f")
        if ref.startswith("refs/heads/"):
            local.append({"name": ref[len("refs/heads/"):], "sha": sha, "upstream": upstream or None, "current": head == "*"})
        elif ref.startswith("refs/remotes/origin/") and not ref.endswith("/HEAD"):
            remote.append(ref[len("refs/remotes/origin/"):])
    return {"current": current_branch(repo_id), "local": local, "remote": [r for r in remote if r not in {b["name"] for b in local}]}


def checkout(repo_id: str, branch: str) -> None:
    branch = check_ref(branch)
    with repo_lock(repo_id):
        _no_merge_in_progress(repo_id)
        if _ref_exists(repo_id, f"refs/heads/{branch}"):
            git(repo_id, "checkout", "--quiet", branch, "--")
        elif _ref_exists(repo_id, f"refs/remotes/origin/{branch}"):
            git(repo_id, "checkout", "--quiet", "--track", "-b", branch, f"origin/{branch}", "--")
        else:
            raise NotFound(f"Branch {branch!r} does not exist")


def create_branch(repo_id: str, name: str, start: str | None) -> None:
    name = check_ref(name)
    with repo_lock(repo_id):
        _no_merge_in_progress(repo_id)
        if _ref_exists(repo_id, f"refs/heads/{name}"):
            raise Conflict(f"Branch {name!r} already exists")
        args = ["checkout", "--quiet", "--no-track", "-b", name]
        if start:
            rev = check_rev(start)
            if not _ref_exists(repo_id, f"refs/heads/{rev}") and _ref_exists(repo_id, f"refs/remotes/origin/{rev}"):
                rev = f"origin/{rev}"  # a branch that only exists on the remote
            args.append(rev)
        git(repo_id, *args, "--")


def delete_branch(repo_id: str, name: str, force: bool = False) -> None:
    """Delete a local branch. Without `force` git refuses a branch whose commits are not merged anywhere else."""
    name = check_ref(name)
    with repo_lock(repo_id):
        if name == current_branch(repo_id):
            raise Conflict("Cannot delete the checked out branch")
        if not _ref_exists(repo_id, f"refs/heads/{name}"):
            raise NotFound(f"Branch {name!r} does not exist")
        try:
            git(repo_id, "branch", "-D" if force else "-d", name)
        except GitError as e:
            if "not fully merged" in str(e):
                raise Conflict(f"Branch {name!r} has commits that are not merged. Delete it anyway to discard them.") from None
            raise


def _ref_exists(repo_id: str, ref: str) -> bool:
    try:
        _run(repo_dir(repo_id), ["show-ref", "--verify", "--quiet", ref])
        return True
    except GitError:
        return False


# ---------------------------------------------------------------- staging and committing

def _paths(repo_id: str, paths: list[str]) -> list[str]:
    out = []
    for p in paths:
        rel = safe_rel(p)
        if not rel:
            raise GitError("A file path is required")
        out.append(rel)
    return out


def stage(repo_id: str, paths: list[str] | None) -> None:
    with repo_lock(repo_id):
        git(repo_id, "add", "--all", "--", *(_paths(repo_id, paths) if paths else ["."]))


def unstage(repo_id: str, paths: list[str] | None) -> None:
    with repo_lock(repo_id):
        targets = _paths(repo_id, paths) if paths else ["."]
        if has_commits(repo_id):
            git(repo_id, "restore", "--staged", "--", *targets)
        else:
            git(repo_id, "rm", "--cached", "-r", "-q", "--ignore-unmatch", "--", *targets)


def discard(repo_id: str, paths: list[str] | None) -> None:
    """Throw away local changes: tracked files go back to HEAD, untracked files are deleted."""
    with repo_lock(repo_id):
        st = status(repo_id)
        wanted = set(_paths(repo_id, paths)) if paths else None
        for f in st["files"]:
            if f["conflict"] or (wanted is not None and f["path"] not in wanted):
                continue
            if f["untracked"]:
                gone = _abs(repo_id, f["path"], follow=False)
                gone.unlink(missing_ok=True)
                _prune_empty_parents(repo_id, gone)
            elif has_commits(repo_id) and f["index"] != "A":
                git(repo_id, "restore", "--source=HEAD", "--staged", "--worktree", "--", f["path"])
            else:  # newly added file with no committed version: forget it and remove it
                git(repo_id, "rm", "-f", "-q", "--", f["path"])


def commit(repo_id: str, message: str, identity: Identity) -> dict[str, Any]:
    message = message.strip()
    if not message:
        raise GitError("A commit message is required")
    with repo_lock(repo_id):
        st = status(repo_id)
        if any(f["conflict"] for f in st["files"]):
            raise Conflict("Resolve the conflicts first: mark each conflicted file as resolved")
        if not st["merging"] and not any(f["staged"] for f in st["files"]):
            raise GitError("Nothing is staged. Stage the files to commit first.")
        git(repo_id, "commit", "--quiet", "-m", message, env=identity.env())
        return {"sha": git(repo_id, "rev-parse", "HEAD").strip(), "branch": current_branch(repo_id)}


def merge(repo_id: str, branch: str, identity: Identity) -> dict[str, Any]:
    rev = check_rev(branch)
    with repo_lock(repo_id):
        _no_merge_in_progress(repo_id)
        try:
            out = git(repo_id, "merge", "--no-edit", rev, env=identity.env())
        except GitError as e:
            files = conflicted_paths(repo_id)
            if files:
                return {"merged": False, "conflicts": files, "message": "Merge stopped on conflicts. Resolve them, then commit."}
            raise e
        return {"merged": True, "conflicts": [], "message": _merged_message(out, f"Merged {rev}")}


def merge_abort(repo_id: str) -> None:
    with repo_lock(repo_id):
        if merge_state(repo_id) is None:
            raise Conflict("No merge is in progress")
        git(repo_id, "merge", "--abort")


# ---------------------------------------------------------------- history

_LOG_FORMAT = "%H%x1f%h%x1f%an%x1f%ae%x1f%aI%x1f%s%x1f%P%x1f%D%x1e"


def _commit(rec: str) -> dict[str, Any]:
    sha, short, name, email, date, subject, parents, refs = rec.strip("\n").split("\x1f")
    return {"sha": sha, "short": short, "author": name, "email": email, "date": date, "subject": subject,
            "parents": parents.split(), "refs": [r.strip() for r in refs.split(",") if r.strip()]}


def _pushed_flags(repo_id: str, commits: list[dict[str, Any]], ref: str | None) -> list[dict[str, Any]]:
    unpushed: set[str] = set()
    up = status(repo_id)["upstream"] if not ref else None
    if up:
        unpushed = set(git(repo_id, "rev-list", f"{up}..HEAD").split())
    for c in commits:
        c["pushed"] = c["sha"] not in unpushed if up else None
    return commits


def log(repo_id: str, ref: str | None, limit: int, skip: int, path: str | None) -> list[dict[str, Any]]:
    if not has_commits(repo_id):
        return []
    args = ["log", f"--max-count={max(1, min(limit, 500))}", f"--skip={max(0, skip)}", f"--format={_LOG_FORMAT}", check_rev(ref) if ref else "HEAD", "--"]
    if path:
        args.append(safe_rel(path))
    out = git(repo_id, *args)
    return _pushed_flags(repo_id, [_commit(r) for r in out.split("\x1e") if r.strip()], ref)


def log_resumed(repo_id: str, ref: str | None, size: int, path: str | None, after: tuple[str, str] | None) -> tuple[str, list[dict[str, Any]]]:
    """One more than `size` commits of the history of `ref` (HEAD when none), for a keyset page: the walk is pinned to the commit the first page started from (`after` carries
    that tip and the last commit shown), so commits that arrive at the head or move the branch while someone pages never shift a page, and the next page continues strictly
    after the last commit shown in the very same walk, merges included. Returns the pinned tip and the commits."""
    if not has_commits(repo_id):
        return "", []
    rest = ["--", safe_rel(path)] if path else ["--"]
    skip = 0
    if after is None:
        tip = git(repo_id, "rev-parse", "--verify", f"{check_rev(ref) if ref else 'HEAD'}^{{commit}}").strip()
    else:
        tip, last = after
        walk = git(repo_id, "log", "--format=%H", check_rev(tip), *rest).split()
        if last not in walk:
            raise GitError("page_token is not valid for this request")
        skip = walk.index(last) + 1
    out = git(repo_id, "log", f"--max-count={size + 1}", f"--skip={skip}", f"--format={_LOG_FORMAT}", tip, *rest)
    return tip, _pushed_flags(repo_id, [_commit(r) for r in out.split("\x1e") if r.strip()], ref)


def commit_detail(repo_id: str, sha: str) -> dict[str, Any]:
    sha = check_rev(sha)
    head = git(repo_id, "log", "-1", f"--format={_LOG_FORMAT}", sha, "--")
    meta = _commit(head.split("\x1e")[0])
    body = git(repo_id, "show", "-s", "--format=%b", sha).strip()
    # a merge is compared with its first parent only
    revs = [meta["parents"][0], meta["sha"]] if meta["parents"] else ["--root", meta["sha"]]
    names = git(repo_id, "diff-tree", "-r", "-M", "--name-status", "--no-commit-id", "-z", *revs)
    nums = git(repo_id, "diff-tree", "-r", "-M", "--numstat", "--no-commit-id", "-z", *revs)
    counts: dict[str, tuple[int | None, int | None]] = {}
    toks = nums.split("\0")
    i = 0
    while i < len(toks):
        t = toks[i]
        i += 1
        if not t:
            continue
        a, d, p = t.split("\t", 2)
        if p == "":  # rename: old and new path follow as separate records
            i += 1
            p = toks[i]
            i += 1
        counts[p] = (None if a == "-" else int(a), None if d == "-" else int(d))
    files: list[dict[str, Any]] = []
    toks = names.split("\0")
    i = 0
    while i < len(toks):
        st = toks[i]
        i += 1
        if not st:
            continue
        if st[0] in "RC":
            old, new = toks[i], toks[i + 1]
            i += 2
            files.append({"path": new, "old_path": old, "status": st[0]})
        else:
            files.append({"path": toks[i], "old_path": None, "status": st[0]})
            i += 1
    for f in files:
        f["additions"], f["deletions"] = counts.get(f["path"], (None, None))
    return {**meta, "body": body, "files": files}


# ---------------------------------------------------------------- files

def _looks_binary(data: bytes) -> bool:
    return b"\0" in data[:8000]


def _show(repo_id: str, spec: str) -> bytes | None:
    """Content of `rev:path` or `:path` (index) as bytes; None when it does not exist there."""
    try:
        return _run(repo_dir(repo_id), ["cat-file", "blob", spec], text=False)
    except GitError:
        return None


def list_tree(repo_id: str, ref: str | None, path: str) -> list[dict[str, Any]]:
    rel = safe_rel(path)
    entries: list[dict[str, Any]] = []
    if ref:
        spec = f"{check_rev(ref)}:{rel}" if rel else check_rev(ref)
        out = _run(repo_dir(repo_id), ["ls-tree", "-z", "-l", spec])
        for rec in out.split("\0"):
            if not rec:
                continue
            meta, name = rec.split("\t", 1)
            mode, typ, _sha, size = meta.split()
            entries.append({"name": name, "path": f"{rel}/{name}" if rel else name, "type": "dir" if typ == "tree" else "file",
                            "size": None if size == "-" else int(size)})
    else:
        base = _abs(repo_id, rel, must_exist=True)
        if not base.is_dir():
            raise GitError("Not a folder")
        with os.scandir(base) as it:
            for e in it:
                if e.name == ".git":
                    continue
                is_dir = e.is_dir(follow_symlinks=False)
                entries.append({"name": e.name, "path": f"{rel}/{e.name}" if rel else e.name, "type": "dir" if is_dir else "file",
                                "size": None if is_dir else e.stat(follow_symlinks=False).st_size})
    entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
    return entries[:MAX_TREE_ENTRIES]


def read_file(repo_id: str, path: str, ref: str | None) -> dict[str, Any]:
    rel = safe_rel(path)
    if not rel:
        raise GitError("A file path is required")
    if ref:
        data = _show(repo_id, f"{check_rev(ref)}:{rel}")
        if data is None:
            raise NotFound(f"{rel} does not exist at {ref}")
    else:
        target = _abs(repo_id, rel, must_exist=True)
        if target.is_dir():
            raise GitError("This is a folder")
        if target.stat().st_size > MAX_FILE_BYTES * 5:
            return {"path": rel, "binary": False, "too_large": True, "size": target.stat().st_size, "content": ""}
        data = target.read_bytes()
    if len(data) > MAX_FILE_BYTES or _looks_binary(data):
        return {"path": rel, "binary": _looks_binary(data), "too_large": len(data) > MAX_FILE_BYTES, "size": len(data), "content": ""}
    return {"path": rel, "binary": False, "too_large": False, "size": len(data), "content": data.decode("utf-8", "replace")}


def _ensure_parent(repo_id: str, target: Path) -> None:
    """Create the parent folders of `target`; a file standing where a folder is needed is a user error, not an OS error."""
    root = repo_dir(repo_id).resolve()
    for parent in target.parents:
        if parent == root:
            break
        if parent.exists() and not parent.is_dir():
            raise GitError(f"{parent.relative_to(root).as_posix()} is a file, not a folder")
    target.parent.mkdir(parents=True, exist_ok=True)


def write_file(repo_id: str, path: str, content: str, create: bool = False) -> None:
    rel = safe_rel(path)
    if not rel:
        raise GitError("A file path is required")
    if len(content.encode()) > MAX_FILE_BYTES * 5:
        raise GitError("File is too large to save here")
    with repo_lock(repo_id):
        target = _abs(repo_id, rel)
        if create and target.exists():
            raise Conflict(f"{rel} already exists")
        if target.is_dir():
            raise GitError("This is a folder")
        _ensure_parent(repo_id, target)
        _abs(repo_id, rel)  # re-check after creating parents
        target.write_text(content, encoding="utf-8", newline="")


def write_blob(repo_id: str, path: str, source: Path, create: bool = False) -> os.stat_result:
    """Puts the bytes of `source` (a workspace file's content) into the working tree at `path`, through a temporary file so a reader never sees half a file. Returns the
    new file's stat. `create` refuses a path that already exists. The file is written under the repository lock, like every other change of the working tree."""
    rel = safe_rel(path)
    if not rel:
        raise GitError("A file path is required")
    with repo_lock(repo_id):
        target = _abs(repo_id, rel)
        if create and (target.exists() or target.is_symlink()):
            raise Conflict(f"{rel} already exists in the repository")
        if target.is_dir():
            raise GitError("This is a folder")
        _ensure_parent(repo_id, target)
        _abs(repo_id, rel)  # re-check after creating parents
        tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            shutil.copyfile(source, tmp)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
        return target.stat()


def _prune_empty_parents(repo_id: str, path: Path) -> None:
    """Git does not track folders: after the last file of a folder is deleted or moved away the empty folders are removed too."""
    root = repo_dir(repo_id).resolve()
    for parent in path.parents:
        if parent == root or not parent.is_relative_to(root):
            break
        try:
            parent.rmdir()
        except OSError:  # not empty (or already gone)
            break


def delete_file(repo_id: str, path: str) -> None:
    rel = safe_rel(path)
    if not rel:
        raise GitError("A file path is required")
    with repo_lock(repo_id):
        target = _abs(repo_id, rel, must_exist=True, follow=False)
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        else:
            target.unlink()
        _prune_empty_parents(repo_id, target)


def move_file(repo_id: str, src: str, dest: str) -> None:
    a, b = safe_rel(src), safe_rel(dest)
    if not a or not b:
        raise GitError("A file path is required")
    if b == a or b.startswith(a + "/"):
        raise GitError("A folder cannot be moved into itself")
    with repo_lock(repo_id):
        source = _abs(repo_id, a, must_exist=True, follow=False)
        target = _abs(repo_id, b, follow=False)
        if target.exists() or target.is_symlink():
            raise Conflict(f"{b} already exists")
        _ensure_parent(repo_id, target)
        source.rename(target)
        _prune_empty_parents(repo_id, source)


def diff_sides(repo_id: str, mode: str, path: str, sha: str | None) -> dict[str, Any]:
    """Both sides of a diff as text for the diff viewer. mode: worktree (HEAD vs files), staged (HEAD vs index), commit (parent vs commit)."""
    rel = safe_rel(path)
    if mode == "commit":
        if not sha:
            raise GitError("A commit is required")
        sha = check_rev(sha)
        parent = _run(repo_dir(repo_id), ["rev-parse", "--verify", "--quiet", f"{sha}^"], ok_codes=(0, 1)).strip()
        before = _show(repo_id, f"{parent}:{rel}") if parent else None
        after = _show(repo_id, f"{sha}:{rel}")
        labels = (f"{parent[:8]}" if parent else "(none)", sha[:8])
    elif mode in ("worktree", "staged"):
        before = _show(repo_id, f"HEAD:{rel}") if has_commits(repo_id) else None
        if mode == "staged":
            after = _show(repo_id, f":{rel}")
            labels = ("HEAD", "Staged")
        else:
            target = _abs(repo_id, rel)
            after = target.read_bytes() if target.is_file() else None
            labels = ("HEAD", "Working tree")
    else:
        raise GitError("mode must be worktree, staged or commit")
    if (before and _looks_binary(before)) or (after and _looks_binary(after)):
        return {"path": rel, "binary": True, "too_large": False, "original": "", "modified": "", "labels": labels}
    if len(before or b"") > MAX_FILE_BYTES or len(after or b"") > MAX_FILE_BYTES:
        return {"path": rel, "binary": False, "too_large": True, "original": "", "modified": "", "labels": labels}
    return {"path": rel, "binary": False, "too_large": False, "original": (before or b"").decode("utf-8", "replace"),
            "modified": (after or b"").decode("utf-8", "replace"), "labels": labels, "added": before is None, "deleted": after is None}


# ---------------------------------------------------------------- conflicts

def conflict_sides(repo_id: str, path: str) -> dict[str, Any]:
    """The three versions of a conflicted file plus the working file (with markers) for the 3-way view."""
    rel = safe_rel(path)
    if rel not in conflicted_paths(repo_id):
        raise NotFound(f"{rel} has no conflict")
    base, ours, theirs = (_show(repo_id, f":{n}:{rel}") for n in (1, 2, 3))
    target = _abs(repo_id, rel)
    result = target.read_bytes() if target.is_file() else b""
    if any(b and _looks_binary(b) for b in (base, ours, theirs, result)):
        raise GitError("This is a binary file; choose which side to keep with `git checkout --ours/--theirs` outside the editor")
    merging = merge_state(repo_id)

    def txt(b: bytes | None) -> str:
        return (b or b"").decode("utf-8", "replace")

    return {"path": rel, "base": txt(base), "ours": txt(ours), "theirs": txt(theirs), "result": txt(result),
            "ours_label": current_branch(repo_id) or "HEAD", "theirs_label": (merging or {}).get("name", "incoming"),
            "ours_missing": ours is None, "theirs_missing": theirs is None}


def resolve(repo_id: str, path: str, content: str | None, remove: bool = False) -> None:
    """Mark a conflicted file resolved. With `remove` the file is deleted (the side that deleted it wins); with `content` the file is
    first rewritten with it; otherwise the current file is kept."""
    rel = safe_rel(path)
    with repo_lock(repo_id):
        if rel not in conflicted_paths(repo_id):
            raise NotFound(f"{rel} has no conflict")
        if remove:
            git(repo_id, "rm", "--quiet", "-f", "--", rel)
            return
        if content is not None:
            _abs(repo_id, rel).write_text(content, encoding="utf-8", newline="")
        elif not _abs(repo_id, rel).exists():
            git(repo_id, "rm", "--quiet", "--", rel)
            return
        git(repo_id, "add", "--", rel)


def remove_repo_files(repo_id: str) -> None:
    shutil.rmtree(repo_dir(repo_id), ignore_errors=True)
