#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for who may use a Git folder with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_git_access.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME and a local bare repository. A Git folder is a
workspace folder, so its access list decides who may use the repository. The workspace owner (an administrator) and two Editors (alice, bob) check that:

  private folder    in the default private mode a folder with no access list belongs to the person who cloned the repository: an Editor cannot list or read it, and
                    the person who cloned it can; the rest of this check runs with workspace items open
  open folder       with workspace items open a folder with no access list stays open: an Editor reads, edits, commits and pushes; a file
                    name longer than the file system allows answers 400, not 500
  restricted folder once the folder lists only the owner, an Editor not on it gets 403 on every read (status, branches, log, tree, file, diff, webhook,
                    deliveries), every change (file write, stage, discard, commit, push, branch, checkout, notebook), a credential change and a delete,
                    the repository leaves the list, and a notebook link to it reads null; a person the list names gets in at the level it names
  push triggers     setting a trigger needs CAN_MANAGE on the job (it runs the job as its owner, like a schedule), and a trigger on a job the caller may
                    not view is not listed
  branch names      a name git would refuse (HEAD, a leading or trailing dot, a component that starts with a dot, DEL, a .lock component) is our own 400, not git's
                    stderr with its hint lines
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-gitaccess-")
SRC = tempfile.mkdtemp(prefix="lh-gitaccess-src-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import workspace_visibility  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        failures.append(name)


def sh(*cmd: str, cwd: str | None = None) -> None:
    subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, env={**os.environ, "GIT_AUTHOR_NAME": "seed", "GIT_AUTHOR_EMAIL": "s@example.com",
                                                                       "GIT_COMMITTER_NAME": "seed", "GIT_COMMITTER_EMAIL": "s@example.com"})


def bare_repo() -> str:
    bare, work = f"{SRC}/remote.git", f"{SRC}/seed"
    sh("git", "init", "--bare", "-q", "-b", "main", bare)
    sh("git", "clone", "-q", bare, work)
    (Path(work) / "README.md").write_text("hello\n")
    sh("git", "add", "-A", cwd=work)
    sh("git", "commit", "-q", "-m", "initial", cwd=work)
    sh("git", "push", "-q", "origin", "main", cwd=work)
    return f"file://{bare}"


def person(username: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == "Editor")
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, {"Authorization": "Bearer " + settings_store.create_token(p["id"], creator=p, comment="git access check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]}


def main() -> int:
    client = TestClient(app)
    settings_store.update_token_policy({"allow_admin_scopes": True})
    owner_p = settings_store.owner()
    owner = {"Authorization": "Bearer " + settings_store.create_token(owner_p["id"], creator=owner_p, comment="git access check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]}
    alice_p, alice = person("alice@example.com")
    bob_p, bob = person("bob@example.com")

    repo = client.post("/api/git/repos", headers=owner, json={"url": bare_repo(), "name": "demo"})
    check("setup: the owner cloned a local repository", repo.status_code == 201)
    rid, folder = repo.json()["id"], repo.json()["folder_id"]
    path = {"path": "README.md"}

    # ---- private by default: the folder is the cloner's
    check("private folder: an Editor does not see the repository in the list", not any(r["id"] == rid for r in client.get("/api/git/repos", headers=alice).json()["items"]))
    check("private folder: ... and cannot read a file (403)", client.get(f"/api/git/repos/{rid}/file", headers=alice, params=path).status_code == 403)
    check("private folder: the person who cloned it can", any(r["id"] == rid for r in client.get("/api/git/repos", headers=owner).json()["items"])
          and client.get(f"/api/git/repos/{rid}/file", headers=owner, params=path).status_code == 200)
    check("private folder: a person who cloned a repository owns its folder", client.get(f"/api/workspace/nodes/{folder}", headers=owner).json()["owner"] == owner_p["username"])
    workspace_visibility.set_mode("open")

    # ---- an open folder stays open
    check("open folder: an Editor lists the repository", any(r["id"] == rid for r in client.get("/api/git/repos", headers=alice).json()["items"]))
    check("open folder: ... reads a file", client.get(f"/api/git/repos/{rid}/file", headers=alice, params=path).status_code == 200)
    check("open folder: ... edits it", client.put(f"/api/git/repos/{rid}/file", headers=alice, json={"path": "README.md", "content": "changed\n"}).status_code == 200)
    check("open folder: ... commits and pushes", client.post(f"/api/git/repos/{rid}/stage", headers=alice, json={"paths": None}).status_code == 200
          and client.post(f"/api/git/repos/{rid}/commit", headers=alice, json={"message": "edit"}).status_code == 200
          and client.post(f"/api/git/repos/{rid}/push", headers=alice).status_code == 200)
    long_name = {"path": "a" * 300 + ".txt"}
    check("open folder: a file name longer than the file system allows is 400, not a 500 (write, read, delete)",
          client.put(f"/api/git/repos/{rid}/file", headers=alice, json={**long_name, "content": "x"}).status_code == 400
          and client.get(f"/api/git/repos/{rid}/file", headers=alice, params=long_name).status_code == 400
          and client.delete(f"/api/git/repos/{rid}/file", headers=alice, params=long_name).status_code == 400)

    # ---- a folder that lists only the owner
    entries = [{"principal_kind": "user", "principal_id": owner_p["id"], "level": "CAN_MANAGE"}]
    check("setup: the folder's access list names only the owner", client.put(f"/api/ml-permissions/folder/{folder}", headers=owner, json={"entries": entries}).status_code == 200)
    base = f"/api/git/repos/{rid}"
    reads = {
        "repository": client.get(base, headers=alice), "status": client.get(f"{base}/status", headers=alice), "branches": client.get(f"{base}/branches", headers=alice),
        "log": client.get(f"{base}/log", headers=alice), "tree": client.get(f"{base}/tree", headers=alice), "file": client.get(f"{base}/file", headers=alice, params=path),
        "diff": client.get(f"{base}/diff", headers=alice, params=path), "conflict": client.get(f"{base}/conflict", headers=alice, params=path),
        "webhook": client.get(f"{base}/webhook", headers=alice), "deliveries": client.get(f"{base}/deliveries", headers=alice),
    }
    for what, r in reads.items():
        check(f"restricted folder: reading the {what} is refused (403)", r.status_code == 403)
    writes = {
        "write a file": client.put(f"{base}/file", headers=alice, json={"path": "README.md", "content": "pwn\n"}),
        "create a file": client.post(f"{base}/file", headers=alice, json={"path": "new.txt", "content": "x"}),
        "delete a file": client.delete(f"{base}/file", headers=alice, params=path),
        "move a file": client.post(f"{base}/file/move", headers=alice, json={"source": "README.md", "dest": "moved.md"}),
        "stage": client.post(f"{base}/stage", headers=alice, json={"paths": None}),
        "unstage": client.post(f"{base}/unstage", headers=alice, json={"paths": None}),
        "discard": client.post(f"{base}/discard", headers=alice, json={"paths": None}),
        "commit": client.post(f"{base}/commit", headers=alice, json={"message": "m"}),
        "push": client.post(f"{base}/push", headers=alice),
        "pull": client.post(f"{base}/pull", headers=alice),
        "fetch": client.post(f"{base}/fetch", headers=alice),
        "checkout": client.post(f"{base}/checkout", headers=alice, json={"branch": "main"}),
        "create a branch": client.post(f"{base}/branches", headers=alice, json={"name": "x"}),
        "merge": client.post(f"{base}/merge", headers=alice, json={"branch": "main"}),
        "open a notebook": client.post(f"{base}/notebook", headers=alice, json={"path": "README.md"}),
        "rename it": client.patch(base, headers=alice, json={"name": "renamed"}),
        "rotate the webhook secret": client.post(f"{base}/webhook/rotate", headers=alice),
        "delete it": client.delete(base, headers=alice),
    }
    for what, r in writes.items():
        check(f"restricted folder: an Editor not on the list cannot {what} (403)", r.status_code == 403)
    check("restricted folder: the repository leaves their list", all(r["id"] != rid for r in client.get("/api/git/repos", headers=alice).json()["items"]))
    check("restricted folder: ... and is still in the owner's", any(r["id"] == rid for r in client.get("/api/git/repos", headers=owner).json()["items"]))
    check("restricted folder: nothing was changed (the working tree is clean)", client.get(f"{base}/status", headers=owner).json()["files"] == [])
    check("restricted folder: the owner still reads and edits", client.get(f"{base}/file", headers=owner, params=path).status_code == 200
          and client.put(f"{base}/file", headers=owner, json={"path": "README.md", "content": "owner\n"}).status_code == 200)
    check("restricted folder: an unknown repository is still 404", client.get("/api/git/repos/nope/status", headers=alice).status_code == 404)

    entries.append({"principal_kind": "user", "principal_id": bob_p["id"], "level": "CAN_VIEW"})
    client.put(f"/api/ml-permissions/folder/{folder}", headers=owner, json={"entries": entries})
    check("list entry: a viewer on the list reads", client.get(f"{base}/file", headers=bob, params=path).status_code == 200)
    check("list entry: ... but cannot change (CAN_EDIT is needed)", client.put(f"{base}/file", headers=bob, json={"path": "README.md", "content": "x"}).status_code == 403
          and client.post(f"{base}/push", headers=bob).status_code == 403)
    entries[1]["level"] = "CAN_EDIT"
    client.put(f"/api/ml-permissions/folder/{folder}", headers=owner, json={"entries": entries})
    check("list entry: an editor on the list changes files", client.put(f"{base}/file", headers=bob, json={"path": "README.md", "content": "bob\n"}).status_code == 200)
    check("list entry: ... but cannot delete the repository or rotate its secret (CAN_MANAGE is needed)",
          client.delete(base, headers=bob).status_code == 403 and client.post(f"{base}/webhook/rotate", headers=bob).status_code == 403)

    # ---- a notebook that mirrors a file
    client.put(f"{base}/file", headers=owner, json={"path": "nb.py", "content": "# %%\nprint(1)\n"})
    node = client.post(f"{base}/notebook", headers=owner, json={"path": "nb.py"}).json()["node_id"]
    check("notebook link: the person with access sees the link", client.get(f"/api/git/links/node/{node}", headers=bob).json()["link"] is not None)
    entries.pop(1)
    client.put(f"/api/ml-permissions/folder/{folder}", headers=owner, json={"entries": entries})
    check("notebook link: a person not on the list gets null", client.get(f"/api/git/links/node/{node}", headers=bob).json()["link"] is None)

    # ---- push triggers
    job = client.post("/api/jobs", headers=owner, json={"name": "git-trigger-check", "tasks": [{"task_key": "q", "type": "sql", "config": {"statement": "select 1"}}]})
    check("setup: the owner created a SQL job", job.status_code in (200, 201))
    jid = job.json()["id"]
    client.put(f"/api/ml-permissions/folder/{folder}", headers=owner, json={"entries": []})
    check("trigger: an Editor without CAN_MANAGE on the job cannot attach it to a repository (403)",
          client.put(f"{base}/triggers/{jid}", headers=alice, json={"branches": ["main"]}).status_code == 403)
    check("trigger: the owner can", client.put(f"{base}/triggers/{jid}", headers=owner, json={"branches": ["main"]}).status_code == 200)
    check("trigger: a missing job is 404", client.put(f"{base}/triggers/99999", headers=alice, json={"branches": ["main"]}).status_code == 404)
    client.put(f"/api/ml-permissions/job/{jid}", headers=owner, json={"entries": [{"principal_kind": "user", "principal_id": owner_p["id"], "level": "CAN_MANAGE"}]})
    check("trigger: a trigger on a job the caller may not view is not listed", all(t["job_id"] != jid for t in client.get("/api/git/triggers", headers=alice).json()["items"]))
    check("trigger: ... and is listed to the owner", any(t["job_id"] == jid for t in client.get("/api/git/triggers", headers=owner).json()["items"]))
    for bad in ("HEAD", ".hidden", "ends.", "a/.b", "a\x7fb", "x.lock/y"):
        refused = client.post(f"{base}/branches", headers=owner, json={"name": bad})
        check(f"branch name {bad!r} is refused with our own 400, not git's hint text", refused.status_code == 400 and "hint:" not in refused.text and "fatal" not in refused.text)
    check("branch name with letters outside ASCII is accepted", client.post(f"{base}/branches", headers=owner, json={"name": "feat/ünï-日本"}).status_code in (200, 201))
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
        shutil.rmtree(SRC, ignore_errors=True)
    print("\nFAILED: " + ", ".join(failures) if failures else "\nall checks passed")
    sys.exit(code)
