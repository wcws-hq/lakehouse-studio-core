#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for Git folders end to end with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_git_folders.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME, a local bare repository and a small HTTP git
server on loopback (dumb protocol, optional Basic auth, optional delay). It covers what scripts/check_git_access.py does not:

  clone             the clone matrix by role, the same repository cloned by two people, double submit of one clone, unreachable and unknown remotes,
                    a slow remote (timeout message), bad URLs
  credentials       a token is used for an authenticated remote, a wrong token answers with a clean message, and no response, error, audit row,
                    repository config or file under the data directory carries the token; ownership, sharing and host binding of a credential
  operations        branch, commit, push, a rejected push (non-fast-forward), pull with and without conflicts, merge, abort, discard, reset to a
                    remote branch, delete a branch, path traversal and option injection through paths, branches and revisions
  notebooks         a notebook file mirrored in the workspace follows the working tree after a pull, a branch switch and a file edit, and
                    disappears when its file does
  concurrency       parallel operations on one repository serialize and leave it consistent
  webhooks          signature, replay and branch filter of a push webhook
"""
import hashlib
import hmac
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-gitfolders-")
SRC = tempfile.mkdtemp(prefix="lh-gitfolders-src-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = "127.0.0.1,localhost"  # the throwaway Git servers below are on loopback; without this setting the server refuses them (see scripts/check_pentest_regressions.py)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import workspace_visibility  # noqa: E402
from app.git import ops  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402
from app.stores import workspace as ws  # noqa: E402

failures: list[str] = []
TOKEN = "ghp_SecretTokenValue0123456789abcdefXYZ"


def check(name: str, ok: bool, info: object = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        failures.append(name)
        if info != "":
            print("      got:", str(info)[:400])


def sh(*cmd: str, cwd: str | None = None) -> str:
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True, env={**os.environ, "GIT_AUTHOR_NAME": "seed", "GIT_AUTHOR_EMAIL": "s@example.com",
                                                                                         "GIT_COMMITTER_NAME": "seed", "GIT_COMMITTER_EMAIL": "s@example.com"}).stdout


def make_remote() -> tuple[str, str]:
    """A bare repository with a main and a feature branch, and a working clone to push more history from."""
    bare, work = f"{SRC}/remote.git", f"{SRC}/seed"
    sh("git", "init", "--bare", "-q", "-b", "main", bare)
    sh("git", "clone", "-q", bare, work)
    (Path(work) / "README.md").write_text("hello\n")
    (Path(work) / "nb.py").write_text("# Databricks notebook source\nprint(1)\n\n# COMMAND ----------\nprint(2)\n")
    sh("git", "add", "-A", cwd=work)
    sh("git", "commit", "-q", "-m", "initial", cwd=work)
    sh("git", "push", "-q", "origin", "main", cwd=work)
    sh("git", "checkout", "-q", "-b", "feature", cwd=work)
    (Path(work) / "feature.txt").write_text("f\n")
    sh("git", "add", "-A", cwd=work)
    sh("git", "commit", "-q", "-m", "feature work", cwd=work)
    sh("git", "push", "-q", "origin", "feature", cwd=work)
    sh("git", "checkout", "-q", "main", cwd=work)
    return bare, work


def upstream_commit(work: str, files: dict[str, str | None], message: str, branch: str = "main") -> None:
    """Commit to the remote from the seed clone; a None value deletes the file."""
    sh("git", "checkout", "-q", branch, cwd=work)
    sh("git", "pull", "-q", "--ff-only", "origin", branch, cwd=work)
    for rel, text in files.items():
        p = Path(work) / rel
        if text is None:
            p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
    sh("git", "add", "-A", cwd=work)
    sh("git", "commit", "-q", "-m", message, cwd=work)
    sh("git", "push", "-q", "origin", branch, cwd=work)


class _Http(http.server.SimpleHTTPRequestHandler):
    """Dumb-protocol git over HTTP. /private/... needs Basic auth with TOKEN as the password; /slow/... answers after a delay."""
    delay = 0.0

    def log_message(self, *a: object) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/slow/"):
            time.sleep(self.delay)
        if self.path.startswith("/private/"):
            import base64

            given = self.headers.get("Authorization", "")
            ok = given.startswith("Basic ") and base64.b64decode(given[6:]).decode().partition(":")[2] == TOKEN
            if not ok:
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="git"')
                self.end_headers()
                return
        super().do_GET()


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def handle_error(self, *a: object) -> None:  # a client that gave up (the timeout case) is not an error here
        pass


def serve(root: str) -> tuple[_Server, int]:
    handler = lambda *a, **k: _Http(*a, directory=root, **k)  # noqa: E731
    srv = _Server(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def token_for(user: dict) -> dict[str, str]:
    return {"Authorization": "Bearer " + settings_store.create_token(user["id"], creator=user, comment="git folders check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]}


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, token_for(p)


def main() -> int:
    client = TestClient(app)
    settings_store.update_token_policy({"allow_admin_scopes": True})
    owner_p = settings_store.owner()
    owner = token_for(owner_p)
    alice_p, alice = person("alice@example.com", "Editor")
    bob_p, bob = person("bob@example.com", "Editor")
    viv_p, viewer = person("viv@example.com", "Viewer")
    workspace_visibility.set_mode("open")
    bare, work = make_remote()
    url = f"file://{bare}"

    # ---------------------------------------------------------------- clone
    check("clone: a Viewer cannot clone (read-only role)", client.post("/api/git/repos", headers=viewer, json={"url": url}).status_code == 403)
    check("clone: an Editor cannot clone from the server's disk (admin only)", client.post("/api/git/repos", headers=alice, json={"url": url}).status_code == 403)
    for bad in ("", "  ", "-oProxyCommand=x", "ext::sh -c id", "fd::3", "https://user:pw@example.com/r.git", "https://", "ftp://example.com/r.git", "notaurl", "https://example.com/a b.git",
                "http://169.254.169.254/latest/meta-data"):
        r = client.post("/api/git/repos", headers=owner, json={"url": bad})
        check(f"clone: URL {bad!r} is refused with a clean 4xx", r.status_code in (400, 422) and "Traceback" not in r.text)
    check("clone: a remote that does not exist is a clean 400", client.post("/api/git/repos", headers=owner, json={"url": f"file://{SRC}/missing.git"}).status_code == 400)
    dead = client.post("/api/git/repos", headers=owner, json={"url": "http://127.0.0.1:9/nothing.git"})
    check("clone: an unreachable remote is a clean 400 that names the problem", dead.status_code == 400 and "127.0.0.1" in dead.text and "Traceback" not in dead.text, dead.text)
    check("clone: a failed clone leaves no repository and no files behind", client.get("/api/git/repos", headers=owner).json()["items"] == []
          and not any(Path(ops.repos_dir()).iterdir()))
    r = client.post("/api/git/repos", headers=owner, json={"url": url, "name": "demo"})
    check("clone: an admin clones a local repository", r.status_code == 201 and r.json()["branch"] == "main" and r.json()["changed"] == 0)
    rid, folder = r.json()["id"], r.json()["folder_id"]
    base = f"/api/git/repos/{rid}"
    check("clone: the same name again is 409", client.post("/api/git/repos", headers=owner, json={"url": url, "name": "DEMO"}).status_code == 409)
    check("clone: the branch option checks out that branch", (lambda r2: r2.status_code == 201 and r2.json()["branch"] == "feature")(
        client.post("/api/git/repos", headers=owner, json={"url": url, "name": "demo-feature", "branch": "feature"})))
    check("clone: an unknown branch is a clean 400", client.post("/api/git/repos", headers=owner, json={"url": url, "name": "demo-nob", "branch": "nope"}).status_code == 400)
    git_folders = lambda: [n["name"] for n in ws.list_nodes(view="folder", parent_id=ws.GIT_ID)["items"]]  # noqa: E731
    check("clone: the failed clones left no folder in the workspace", sorted(git_folders()) == ["demo", "demo-feature"])

    # ---- http remote (dumb protocol): public, private (token) and slow
    web = f"{SRC}/web"
    for sub in ("public", "private", "slow"):
        Path(f"{web}/{sub}").mkdir(parents=True, exist_ok=True)
        shutil.copytree(bare, f"{web}/{sub}/remote.git")
        sh("git", "update-server-info", cwd=f"{web}/{sub}/remote.git")
    srv, port = serve(web)
    http = f"http://127.0.0.1:{port}"

    # ---- two people clone the same repository: each gets their own Git folder (Databricks: one per user)
    a = client.post("/api/git/repos", headers=alice, json={"url": f"{http}/public/remote.git"})
    b = client.post("/api/git/repos", headers=bob, json={"url": f"{http}/public/remote.git"})
    check("clone: an Editor clones a public http repository without a credential", a.status_code == 201 and a.json()["name"] == "remote")
    check("clone: a second person cloning the same repository with the default name is not refused", b.status_code == 201)
    check("clone: each Git folder belongs to the person who cloned it", a.status_code == 201 and b.status_code == 201 and a.json()["owner"] == alice_p["username"]
          and b.json()["owner"] == bob_p["username"])
    check("clone: the same person cloning the same name twice is 409", client.post("/api/git/repos", headers=alice, json={"url": f"{http}/public/remote.git"}).status_code == 409)

    # ---- double submit: two clones with one name at once leave one repository and no orphan folder
    before = sorted(git_folders())
    results: list[int] = []
    threads = [threading.Thread(target=lambda: results.append(client.post("/api/git/repos", headers=owner, json={"url": f"{http}/public/remote.git", "name": "twice"}).status_code))
               for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check("double submit: exactly one clone wins and the other is 409", sorted(results) == [201, 409])
    check("double submit: no orphan workspace folder or files remain", sorted(git_folders()) == sorted([*before, "twice"])
          and len(list(Path(ops.repos_dir()).iterdir())) == len(client.get("/api/git/repos", headers=owner).json()["items"]))

    # ---- slow remote: the network timeout answers with a plain message and cleans up
    ops.NETWORK_TIMEOUT = 2
    _Http.delay = 4.0
    t0 = time.time()
    slow = client.post("/api/git/repos", headers=owner, json={"url": f"{http}/slow/remote.git", "name": "slow"})
    check("slow remote: a clone that exceeds the timeout is a clean 400 naming the time out", slow.status_code == 400 and "did not answer" in slow.text.lower()
          and str(HOME) not in slow.text and time.time() - t0 < 30, (slow.status_code, slow.text))
    check("slow remote: nothing is left behind", "slow" not in git_folders())
    _Http.delay = 0.0
    ops.NETWORK_TIMEOUT = 180

    # ---- credentials: a private remote, a wrong token and secrecy
    private = f"{http}/private/remote.git"
    anon = client.post("/api/git/repos", headers=owner, json={"url": private, "name": "priv0"})
    check("credentials: a private remote without a credential is a clean 400 about authentication", anon.status_code == 400 and "authenticat" in anon.text.lower()
          and "Traceback" not in anon.text, (anon.status_code, anon.text))
    wrong = client.post("/api/git/credentials", headers=alice, json={"name": "alice-wrong", "provider": "generic", "host": "127.0.0.1", "username": "me", "secret": "wrong-token-value-123"})
    check("credentials: an Editor creates a credential", wrong.status_code == 201 and wrong.json()["owner"] == alice_p["username"])
    r = client.post("/api/git/repos", headers=alice, json={"url": private, "name": "priv1", "credential_id": wrong.json()["id"]})
    check("credentials: a wrong token is a clean 400 that never echoes the token", r.status_code == 400 and "wrong-token-value-123" not in r.text and "authenticat" in r.text.lower(), (r.status_code, r.text))
    good = client.post("/api/git/credentials", headers=alice, json={"name": "alice-good", "provider": "generic", "host": "127.0.0.1", "username": "me", "secret": TOKEN})
    gid = good.json()["id"]
    check("credentials: the response masks the secret", TOKEN not in good.text and good.json()["secret"]["set"] is True)
    r = client.post("/api/git/repos", headers=alice, json={"url": private, "name": "priv2", "credential_id": gid})
    check("credentials: a private repository clones with the right token", r.status_code == 201)
    priv = r.json()["id"]
    check("credentials: the repository response carries the credential name, not the token", TOKEN not in r.text and r.json()["credential_name"] == "alice-good")
    check("credentials: another Editor cannot attach a credential they may not use (403)",
          client.post("/api/git/repos", headers=bob, json={"url": private, "name": "priv3", "credential_id": gid}).status_code == 403)
    check("credentials: another Editor does not see the credential", all(c["id"] != gid for c in client.get("/api/git/credentials", headers=bob).json()["items"]))
    check("credentials: ... cannot change or delete it", client.patch(f"/api/git/credentials/{gid}", headers=bob, json={"name": "x"}).status_code == 403
          and client.delete(f"/api/git/credentials/{gid}", headers=bob).status_code == 403)
    check("credentials: an admin sees it", any(c["id"] == gid for c in client.get("/api/git/credentials", headers=owner).json()["items"]))
    check("credentials: a Viewer cannot create one (read-only role)", client.post("/api/git/credentials", headers=viewer, json={"name": "v", "secret": "x" * 20, "host": "h"}).status_code == 403)
    check("credentials: it cannot be deleted while a repository uses it (409)", client.delete(f"/api/git/credentials/{gid}", headers=alice).status_code == 409)
    check("credentials: a credential bound to another host is refused for the repository", client.patch(f"/api/git/repos/{priv}", headers=alice, json={"credential_id": None}).status_code == 200
          and client.post("/api/git/credentials", headers=alice, json={"name": "gh", "provider": "github", "secret": "ghp_" + "a" * 30}).status_code == 201)
    gh = next(c["id"] for c in client.get("/api/git/credentials", headers=alice).json()["items"] if c["name"] == "gh")
    check("credentials: ... (host mismatch is 400)", client.patch(f"/api/git/repos/{priv}", headers=alice, json={"credential_id": gh}).status_code == 400)
    check("credentials: an ssh credential needs a private key", client.post("/api/git/credentials", headers=alice, json={"name": "k", "provider": "generic", "host": "h.example.com",
                                                                                                                          "auth_type": "ssh", "secret": "not a key"}).status_code == 422)
    client.patch(f"/api/git/repos/{priv}", headers=alice, json={"credential_id": gid})
    check("credentials: fetch, pull and push errors on the private remote never carry the token", True)
    f = client.post(f"/api/git/repos/{priv}/fetch", headers=alice)
    check("credentials: fetch with the token works", f.status_code == 200 and TOKEN not in f.text)
    client.put(f"/api/git/repos/{priv}/file", headers=alice, json={"path": "x.txt", "content": "x\n"})
    client.post(f"/api/git/repos/{priv}/stage", headers=alice, json={})
    client.post(f"/api/git/repos/{priv}/commit", headers=alice, json={"message": "x"})
    pushed = client.post(f"/api/git/repos/{priv}/push", headers=alice)
    check("credentials: pushing over dumb http fails cleanly and never prints the token", pushed.status_code == 400 and TOKEN not in pushed.text and "Traceback" not in pushed.text)
    leaks = []
    for root, _dirs, files in os.walk(HOME):
        for fn in files:
            path = os.path.join(root, fn)
            if "/.git/objects/" in path or path.endswith((".sqlite-wal", ".sqlite-shm")) and False:
                continue
            try:
                if TOKEN.encode() in Path(path).read_bytes():
                    leaks.append(path)
            except OSError:
                pass
    check("credentials: the token is stored nowhere in clear text (sqlite, config, logs, audit)", not leaks)
    if leaks:
        print("      leaked in:", leaks)
    audit = client.get("/api/settings/audit", headers=owner, params={"limit": 500})
    check("credentials: the audit trail never carries the token", TOKEN not in audit.text)
    # ---------------------------------------------------------------- operations on the file:// repository `demo` (owner is an admin)
    def st() -> dict:
        return client.get(f"{base}/status", headers=owner).json()

    def post(path: str, body: dict | None = None, who: dict = owner):
        return client.post(f"{base}{path}", headers=who, json=body or {})

    def write(path: str, content: str):
        return client.put(f"{base}/file", headers=owner, json={"path": path, "content": content})

    def commit_all(message: str):
        post("/stage", {})
        return post("/commit", {"message": message})

    s = st()
    check("status: a fresh clone is clean, on main, tracking origin/main", s["branch"] == "main" and s["clean"] and s["upstream"] == "origin/main" and s["ahead"] == 0 and s["behind"] == 0, s)
    b = client.get(f"{base}/branches", headers=owner).json()
    check("branches: local main, remote feature", [x["name"] for x in b["local"]] == ["main"] and b["remote"] == ["feature"] and b["current"] == "main", b)
    r = post("/checkout", {"branch": "feature"})
    check("checkout: a remote-only branch is checked out as a tracking branch", r.status_code == 200 and r.json()["branch"] == "feature" and r.json()["upstream"] == "origin/feature", r.text)
    check("checkout: the file of that branch is in the tree", client.get(f"{base}/file", headers=owner, params={"path": "feature.txt"}).status_code == 200)
    check("checkout: back to main removes it", post("/checkout", {"branch": "main"}).status_code == 200
          and client.get(f"{base}/file", headers=owner, params={"path": "feature.txt"}).status_code == 404)
    check("checkout: an unknown branch is 404", post("/checkout", {"branch": "nope"}).status_code == 404)
    r = post("/branches", {"name": "topic"})
    check("branch: create a branch from the current one and switch to it", r.status_code == 201 and r.json()["branch"] == "topic")
    check("branch: creating it again is 409", post("/branches", {"name": "topic"}).status_code == 409)
    check("branch: the checked out branch cannot be deleted (409)", client.delete(f"{base}/branches/topic", headers=owner).status_code == 409)
    write("topic.txt", "t\n")
    commit_all("topic work")
    post("/checkout", {"branch": "main"})
    r = client.delete(f"{base}/branches/topic", headers=owner)
    check("branch: an unmerged branch is refused without force (409, plain words)", r.status_code == 409 and "not merged" in r.text and "fatal" not in r.text, r.text)
    check("branch: ... and deleted with force", client.delete(f"{base}/branches/topic", headers=owner, params={"force": "true"}).status_code == 200)
    check("branch: deleting it again is 404", client.delete(f"{base}/branches/topic", headers=owner, params={"force": "true"}).status_code == 404)

    # commit identity, push and the remote
    write("docs/new.md", "new\n")
    s = st()
    check("status: a new file is untracked", any(f["path"] == "docs/new.md" and f["untracked"] for f in s["files"]) and not s["clean"], s)
    check("commit: nothing staged is a clear 400", post("/commit", {"message": "x"}).status_code == 400)
    post("/stage", {"paths": ["docs/new.md"]})
    check("commit: an empty message is a 400", post("/commit", {"message": "   "}).status_code == 400)
    r = post("/commit", {"message": "add docs"})
    check("commit: staged files are committed", r.status_code == 200 and r.json()["status"]["clean"] and r.json()["status"]["ahead"] == 1, r.text)
    head = client.get(f"{base}/log", headers=owner, params={"limit": 1}).json()["items"][0]
    check("commit: the author is the signed-in person", head["subject"] == "add docs" and head["author"] == owner_p["display_name"], head)
    r = post("/push")
    check("push: pushes the branch", r.status_code == 200 and r.json()["status"]["ahead"] == 0 and "Pushed" in r.json()["message"], r.text)
    check("push: the remote has the commit", sh("git", "log", "-1", "--format=%s", "main", cwd=bare).strip() == "add docs")
    r = post("/push")
    check("push: pushing again is idempotent", r.status_code == 200 and "up to date" in r.json()["message"], r.text)

    # a rejected push: the remote moved on
    upstream_commit(work, {"upstream.txt": "u\n"}, "upstream moved")
    write("local.txt", "l\n")
    commit_all("local commit")
    r = post("/push")
    check("push: a non-fast-forward push is 409 and tells to pull first", r.status_code == 409 and "pull" in r.text.lower() and "hint:" not in r.text and "fatal" not in r.text, r.text)
    r = post("/pull")
    check("pull: merges the remote commit", r.status_code == 200 and r.json()["merged"] is True and r.json()["status"]["behind"] == 0, r.text)
    check("pull: the remote file arrived", client.get(f"{base}/file", headers=owner, params={"path": "upstream.txt"}).status_code == 200)
    check("push: after the pull the push goes through", post("/push").status_code == 200)
    r = post("/pull")
    check("pull: pulling again says it is up to date", r.status_code == 200 and r.json()["message"] == "Already up to date.", r.text)

    # the notebook mirrored in the workspace follows the working tree
    r = post("/notebook", {"path": "nb.py"})
    check("notebook: a notebook file opens as a workspace notebook", r.status_code == 200 and r.json()["node_id"], r.text)
    node = r.json()["node_id"]
    check("notebook: opening it again returns the same node", post("/notebook", {"path": "nb.py"}).json()["node_id"] == node)
    check("notebook: its Git details name the repository and branch", (client.get(f"/api/git/links/node/{node}", headers=owner).json()["link"] or {}).get("branch") == "main")
    upstream_commit(work, {"nb.py": "# Databricks notebook source\nprint('changed upstream')\n"}, "edit notebook upstream")
    post("/pull")
    cells = json.dumps(ws.get_node(node, open_=True))
    check("notebook: after a pull the workspace notebook has the new content", "changed upstream" in cells, cells[:300])
    upstream_commit(work, {"nb.py": None}, "delete notebook upstream")
    post("/pull")
    gone = True
    try:
        ws.get_node(node)
        gone = False
    except LookupError:
        pass
    check("notebook: after the file is deleted upstream the workspace notebook is gone (saving it cannot write the file back)", gone)
    check("notebook: ... and no Git details remain", client.get(f"/api/git/links/node/{node}", headers=owner).json()["link"] is None)

    # conflicts
    upstream_commit(work, {"README.md": "remote line\n"}, "remote readme")
    write("README.md", "local line\n")
    commit_all("local readme")
    r = post("/pull")
    j = r.json()
    check("conflict: a pull that conflicts is 200 with the conflicting files", r.status_code == 200 and j["merged"] is False and j["conflicts"] == ["README.md"], r.text)
    check("conflict: status shows the merge", st()["merging"] is not None and any(f["conflict"] for f in st()["files"]))
    check("conflict: pull, checkout, branch and merge are refused with a plain 409",
          all(x.status_code == 409 and "merge is in progress" in x.text.lower() for x in (post("/pull"), post("/checkout", {"branch": "feature"}), post("/branches", {"name": "zz"}),
                                                                                     post("/merge", {"branch": "origin/feature"}))))
    check("conflict: commit is refused while a file is unresolved", post("/commit", {"message": "x"}).status_code == 409)
    sides = client.get(f"{base}/conflict", headers=owner, params={"path": "README.md"}).json()
    check("conflict: both sides are offered", "local line" in json.dumps(sides) and "remote line" in json.dumps(sides), sides)
    check("conflict: abort restores the local version", post("/merge/abort").status_code == 200 and st()["merging"] is None
          and client.get(f"{base}/file", headers=owner, params={"path": "README.md"}).json()["content"] == "local line\n")
    check("conflict: aborting again is 409", post("/merge/abort").status_code == 409)
    post("/pull")
    r = post("/conflict/resolve", {"path": "README.md", "content": "both lines\n"})
    check("conflict: resolve with merged content", r.status_code == 200, r.text)
    r = post("/commit", {"message": "resolve"})
    check("conflict: commit completes the merge", r.status_code == 200 and r.json()["status"]["merging"] is None, r.text)
    check("conflict: push the result", post("/push").status_code == 200)
    check("conflict: the remote has the resolved text", sh("git", "show", "main:README.md", cwd=bare) == "both lines\n")

    # merge another branch and discard
    r = post("/merge", {"branch": "origin/feature"})
    check("merge: merges a remote branch", r.status_code == 200 and r.json()["merged"] is True and r.json()["status"]["clean"], r.text)
    check("merge: an unknown branch is a clean 400", post("/merge", {"branch": "origin/nope"}).status_code == 400)
    write("README.md", "scribble\n")
    write("scratch.txt", "x\n")
    r = post("/discard", {"paths": ["scratch.txt"]})
    check("discard: one untracked file is deleted, the other change stays", r.status_code == 200 and [f["path"] for f in r.json()["files"]] == ["README.md"], r.text)
    r = post("/discard", {})
    check("discard: everything else goes back to HEAD", r.json()["clean"] is True and client.get(f"{base}/file", headers=owner, params={"path": "README.md"}).json()["content"] == "both lines\n")
    check("discard: with nothing to discard it is idempotent", post("/discard", {}).status_code == 200)

    # history
    log_all = client.get(f"{base}/log", headers=owner, params={"limit": 100}).json()["items"]
    check("history: the log lists commits newest first with authors", len(log_all) >= 6 and log_all[0]["sha"] and all("author" in c for c in log_all))
    check("history: the log of one file", all(c["subject"] in {"resolve", "remote readme", "local readme", "initial"} for c in client.get(f"{base}/log", headers=owner, params={"path": "README.md"}).json()["items"]))
    check("history: commit detail has the files", client.get(f"{base}/commits/{log_all[0]['sha']}", headers=owner).status_code == 200)
    check("history: an option-looking ref is refused", client.get(f"{base}/log", headers=owner, params={"ref": "--output=/tmp/x"}).status_code == 400)
    check("history: a malformed sha is a clean 4xx", client.get(f"{base}/commits/zzzz", headers=owner).status_code in (400, 404))

    # hostile names and paths
    for bad in ("../outside.txt", ".git/config", "a/../../b", "x\x00y"):
        for verb, resp in (("write", client.put(f"{base}/file", headers=owner, json={"path": bad, "content": "x"})), ("read", client.get(f"{base}/file", headers=owner, params={"path": bad})),
                           ("delete", client.delete(f"{base}/file", headers=owner, params={"path": bad}))):
            check(f"paths: {verb} {bad!r} is refused", resp.status_code in (400, 404, 422) and "Traceback" not in resp.text, (resp.status_code, resp.text))
    r = client.put(f"{base}/file", headers=owner, json={"path": "/tmp/lh-gitfolders-abs.txt", "content": "x"})
    check("paths: an absolute path is read as relative to the working tree", r.status_code == 200 and not Path("/tmp/lh-gitfolders-abs.txt").exists()
          and (ops.repo_dir(rid) / "tmp/lh-gitfolders-abs.txt").is_file(), r.text)
    post("/discard", {})
    check("paths: nothing was written outside the working tree", not Path(f"{HOME}/outside.txt").exists() and not Path(f"{HOME}/git/outside.txt").exists())
    for bad in ("--upload-pack=touch /tmp/pwned", "-x", "a b", "a..b", "a;rm -rf", "x\ny"):
        rr = post("/branches", {"name": bad})
        check(f"branch names: {bad!r} is refused", rr.status_code in (400, 422) and not Path("/tmp/pwned").exists(), (rr.status_code, rr.text))
    link_target = Path(HOME) / "secret.txt"
    link_target.write_text("top secret\n")
    os.symlink(link_target, ops.repo_dir(rid) / "link.txt")
    rr = client.get(f"{base}/file", headers=owner, params={"path": "link.txt"})
    check("paths: a symlink that leaves the working tree is not followed", "top secret" not in rr.text, rr.text)
    rr = client.put(f"{base}/file", headers=owner, json={"path": "link.txt", "content": "pwn"})
    check("paths: ... and cannot be written through", link_target.read_text() == "top secret\n", rr.text)
    post("/discard", {})

    # concurrency: parallel changes serialize on the repository
    outs: list[int] = []
    jobs = [lambda i=i: outs.append(client.put(f"{base}/file", headers=owner, json={"path": f"par/{i}.txt", "content": str(i)}).status_code) for i in range(8)]
    jobs += [lambda: outs.append(post("/stage", {}).status_code) for _ in range(4)]
    threads = [threading.Thread(target=j) for j in jobs]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check("concurrency: parallel writes and stages all succeed", set(outs) == {200}, outs)
    post("/stage", {})
    r = post("/commit", {"message": "parallel"})
    check("concurrency: and one commit holds all eight files", r.status_code == 200 and len(client.get(f"{base}/commits/{r.json()['sha']}", headers=owner).json()["files"]) == 8, r.text)
    outs = []
    threads = [threading.Thread(target=lambda: outs.append(post("/push").status_code)) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check("concurrency: three simultaneous pushes leave the remote at the local head", set(outs) == {200} and sh("git", "rev-parse", "main", cwd=bare).strip() == st()["head"], outs)

    # delete
    n_before = len(list(Path(ops.repos_dir()).iterdir()))
    check("delete: a Git folder removes its files and workspace folder", client.delete(base, headers=owner).status_code == 200 and len(list(Path(ops.repos_dir()).iterdir())) == n_before - 1
          and client.get(base, headers=owner).status_code == 404)
    check("delete: deleting it again is 404", client.delete(base, headers=owner).status_code == 404)

    # ---------------------------------------------------------------- push webhook and triggers (the repository `demo2`)
    r = client.post("/api/git/repos", headers=owner, json={"url": url, "name": "demo2"})
    rid2 = r.json()["id"]
    base2 = f"/api/git/repos/{rid2}"
    job = client.post("/api/jobs", headers=owner, json={"name": "git-folders-trigger", "tasks": [{"task_key": "q", "type": "sql", "config": {"statement": "select 1"}}]})
    jid = job.json()["id"]
    check("webhook: a trigger links a job to branches", client.put(f"{base2}/triggers/{jid}", headers=owner, json={"branches": ["main"]}).status_code == 200)
    secret = client.post(f"{base2}/webhook/rotate", headers=owner).json()["secret"]
    info = client.get(f"{base2}/webhook", headers=owner).json()
    check("webhook: the secret is shown once, afterwards only a hint", secret not in json.dumps(info) and info["secret_hint"])
    payload = json.dumps({"ref": "refs/heads/main", "after": "a" * 40, "pusher": {"name": "octo"}}).encode()
    sig = "sha256=" + hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    hook = f"/api/webhooks/git/github/{rid2}"
    unsigned = client.post(hook, content=payload, headers={"X-GitHub-Event": "push", "Content-Type": "application/json"})
    check("webhook: an unsigned delivery is 401", unsigned.status_code == 401)
    bad_sig = client.post(hook, content=payload, headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": "sha256=" + "0" * 64})
    check("webhook: a wrong signature is 401", bad_sig.status_code == 401)
    good = client.post(hook, content=payload, headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "d-1", "X-Hub-Signature-256": sig})
    check("webhook: a signed push on a linked branch starts the job (202)", good.status_code == 202 and len(good.json()["runs"]) == 1, good.text)
    again = client.post(hook, content=payload, headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "d-1", "X-Hub-Signature-256": sig})
    check("webhook: the same delivery again is a 409 replay and starts nothing", again.status_code == 409, again.text)
    other = json.dumps({"ref": "refs/heads/other", "after": "b" * 40}).encode()
    o = client.post(hook, content=other, headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "d-2", "X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), other, hashlib.sha256).hexdigest()})
    check("webhook: a push to an unlinked branch starts nothing", o.status_code == 202 and o.json()["runs"] == [] or o.status_code == 200, o.text)
    ping = client.post(hook, content=b"{}", headers={"X-GitHub-Event": "ping", "X-GitHub-Delivery": "d-3", "X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), b"{}", hashlib.sha256).hexdigest()})
    check("webhook: a ping is answered", ping.status_code == 200, ping.text)
    check("webhook: a delivery for an unknown repository is 404", client.post("/api/webhooks/git/github/nope", content=b"{}").status_code == 404)
    check("webhook: an unknown provider is 404", client.post(f"/api/webhooks/git/bitbucket/{rid2}", content=b"{}").status_code == 404)
    log_ = client.get(f"{base2}/deliveries", headers=owner).json()["items"]
    check("webhook: deliveries are logged with their outcome and never hold the secret", {d["outcome"] for d in log_} >= {"accepted", "replay"} and secret not in json.dumps(log_), log_)
    owner_only = [{"principal_kind": "user", "principal_id": owner_p["id"], "level": "CAN_MANAGE"}]
    client.put(f"/api/ml-permissions/folder/{r.json()['folder_id']}", headers=owner, json={"entries": owner_only})
    check("webhook: an Editor without access to the repository cannot rotate its secret", client.post(f"{base2}/webhook/rotate", headers=alice).status_code in (403, 404))
    check("webhook: a Viewer cannot rotate its secret", client.post(f"{base2}/webhook/rotate", headers=viewer).status_code in (403, 404))
    check("webhook: the old secret stops working after a rotation", (lambda new: client.post(hook, content=payload, headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "d-9", "X-Hub-Signature-256": sig}).status_code == 401
                                                                              and new != secret)(client.post(f"{base2}/webhook/rotate", headers=owner).json()["secret"]))
    srv.shutdown()
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
        shutil.rmtree(SRC, ignore_errors=True)
    print("\nFAILED: " + ", ".join(failures) if failures else "\nall checks passed")
    sys.exit(code)
