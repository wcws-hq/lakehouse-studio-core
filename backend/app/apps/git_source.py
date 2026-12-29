# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fetch app source code from a Git repository into an app directory.

The repository URL is typed by whoever creates the app, so its host is judged like every other outbound address (app.netsafe) and git runs
with the hardened environment of app.git.credentials: no prompts, no credential helpers, no hooks, and only the http, https and ssh
transports. A password written into an http(s) URL still works but is never shown again: views and error messages carry `redact_url`.
"""
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from app import netsafe
from app.git.credentials import base_env
from app.subprocess_env import scrubbed

TIMEOUT_SECONDS = 180
MAX_SOURCE_BYTES = 200 * 1024 * 1024
MAX_SOURCE_FILES = 10_000
URL_RE = re.compile(r"^(https?://[^\s]+|ssh://[^\s]+|git@[A-Za-z0-9][A-Za-z0-9.\-]*:[^\s]+)$")
SCP_HOST_RE = re.compile(r"^git@([^:]+):")
REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,199}$")
SHA_RE = re.compile(r"^[0-9a-fA-F]{4,40}$")
CREDENTIALS_RE = re.compile(r"(://[^/@\s:]+):[^/@\s]+@")
PROVIDERS = ("github", "gitlab", "bitbucket", "azure", "other")
REF_TYPES = ("branch", "tag", "commit")
# BatchMode: a missing key or an unknown host fails at once instead of waiting for a prompt nobody can answer.
SSH_COMMAND = "ssh -o BatchMode=yes -o ConnectTimeout=20"


class GitError(Exception):
    pass


def redact_url(text: str) -> str:
    """`text` with the password of any user:password@ part replaced, for views and messages."""
    return CREDENTIALS_RE.sub(r"\1:***@", text)


def _judge(url: str) -> None:
    """Refuse a host the server must not connect to (loopback and private ranges unless LAKEHOUSE_FETCH_ALLOW_HOSTS lists them, and never the
    link-local and cloud metadata addresses). git opens its own sockets, so this is a check before use and not a pin; see SECURITY.md."""
    scp = SCP_HOST_RE.match(url)
    try:
        if scp:
            netsafe.check_host(scp.group(1), 22, allow_private=True)
        else:
            ssh = url.lower().startswith("ssh://")
            netsafe.check_url(url, schemes=("ssh",) if ssh else ("http", "https"), allow_private=ssh, allow_credentials=True)
    except netsafe.Unresolvable:
        return  # git reports a name that does not resolve with its own message
    except netsafe.UnsafeTarget as e:
        raise GitError(f"Git repository URL: {e}") from None


def validate(url: str, ref: str | None, ref_type: str | None, path: str | None) -> None:
    if not URL_RE.match(url):
        raise GitError("Git repository URL must start with https://, http://, ssh:// or git@")
    _judge(url)
    if ref:
        ok = SHA_RE.match(ref) if ref_type == "commit" else REF_RE.match(ref)
        if not ok:
            raise GitError(f"'{ref}' is not a valid Git {ref_type or 'reference'}")
    if ref_type is not None and ref_type not in REF_TYPES:
        raise GitError("Reference type must be branch, tag or commit")
    if path:
        p = PurePosixPath(path)
        if p.is_absolute() or ".." in p.parts:
            raise GitError("Source code path must be a relative folder inside the repository")


def _git(args: list[str], cwd: Path | None = None) -> str:
    env = scrubbed(base_env(), {"GIT_ALLOW_PROTOCOL": "http:https:ssh", "GIT_SSH_COMMAND": SSH_COMMAND})
    try:
        out = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        raise GitError(f"git {args[0]} timed out after {TIMEOUT_SECONDS}s") from None
    except FileNotFoundError:
        raise GitError("git is not installed on the server") from None
    if out.returncode != 0:
        detail = (out.stderr or out.stdout).strip().splitlines()
        raise GitError(redact_url(f"git {args[0]} failed: {detail[-1] if detail else 'unknown error'}"))
    return out.stdout.strip()


def _check_size(source: Path) -> None:
    """Refuse a source folder that would fill the disk of the server: too many files or too many bytes."""
    files = total = 0
    for dirpath, dirnames, filenames in os.walk(source):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in filenames:
            files += 1
            total += os.lstat(os.path.join(dirpath, name)).st_size
            if files > MAX_SOURCE_FILES or total > MAX_SOURCE_BYTES:
                raise GitError(f"The source is larger than {MAX_SOURCE_FILES:,} files or {MAX_SOURCE_BYTES // 2**20} MB. Point the source code path at the app's folder.")


def fetch(url: str, ref: str | None, ref_type: str | None, path: str | None, dest: Path) -> str:
    """Clone the repository, copy `path` (or the whole repository) into `dest`, and return the commit that was checked out."""
    validate(url, ref, ref_type, path)
    with tempfile.TemporaryDirectory(prefix="app-git-") as tmp:
        repo = Path(tmp) / "repo"
        if ref and ref_type == "commit":
            _git(["clone", "--quiet", "--", url, str(repo)])
            _git(["checkout", "--quiet", ref], cwd=repo)
        else:
            args = ["clone", "--quiet", "--depth", "1"]
            if ref:
                args += ["--branch", ref]
            _git([*args, "--", url, str(repo)])
        commit = _git(["rev-parse", "HEAD"], cwd=repo)
        source = (repo / path.strip("/")) if path and path.strip("/") else repo
        if not source.is_dir() or repo.resolve() not in (source.resolve(), *source.resolve().parents):
            raise GitError(f"The folder '{path}' does not exist in the repository")
        _check_size(source)
        dest.mkdir(parents=True, exist_ok=True)
        for item in source.iterdir():
            if item.name == ".git":
                continue
            target = dest / item.name
            # Symlinks are copied as links, never followed: a repository must not be able to pull files from outside itself into the app,
            # and a link left by an earlier deployment must not carry this deployment's file to where it points.
            if item.is_symlink() or target.is_symlink():
                target.unlink(missing_ok=True)
            if item.is_symlink():
                shutil.copy2(item, target, follow_symlinks=False)
            elif item.is_dir():
                shutil.copytree(item, target, symlinks=True, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git"))
            else:
                shutil.copy2(item, target)
        return commit
