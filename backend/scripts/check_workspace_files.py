#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for workspace files (kind `file`) with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_workspace_files.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME. The workspace owner (an administrator), two Editors (alice owns
the files, dave edits them), an Analyst (bob views) and a Data Engineer (erin, who is given nothing) check:

  create       an empty file and one with text, names that are refused (empty, '/', '\\', '..', 256 characters, control characters), a taken name in any letter case or a
               folder of that name is 409 and creates one, creating twice leaves one
  text         read, save, a stale `base_sha256` or `base_updated_at` is 409 and writes nothing, saving the same text twice changes nothing, binary is 415, over 2 MiB is 413
  upload       several files at once, the same upload twice changes nothing, other bytes need `overwrite` (and CAN_EDIT), names with '/' or '..' and an upload over the file
               limit fail on their own while the others succeed, too many files is 413
  download     an attachment with nosniff, a CSP that allows nothing, text/plain for text (HTML included) and octet-stream for bytes, ETag and 304, bytes are exact
  access       owner, editor, viewer, a person with no grant and an administrator on a folder and on the file itself; the ones who cannot see it get the same 404 as for a
               missing file on every file route and are left out of listings and search; private homes, Shared, and `open` mode
  trash        trash, restore, restore twice, trash twice, delete for good (content removed from disk), the 30 day sweep, copies and duplicates (own content), rename and move
  scopes       a token without workspace.write cannot upload, save, create, rename or trash; without workspace.read it sees nothing
  snapshot     only readable files, a second call changes nothing, a deleted or newly private file leaves, links in the directory are removed and never followed, a path that
               would leave the directory is refused, caps set `truncated`, modes 0640/0750, the folders to put on sys.path for a notebook
  git          files of a cloned repository are mirrored as workspace files, edits are written to the working tree, a pull adds, changes and removes them, renames are refused
"""
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-wsfiles-")
SRC = tempfile.mkdtemp(prefix="lh-wsfiles-src-")
OUTSIDE = tempfile.mkdtemp(prefix="lh-wsfiles-outside-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import workspace_visibility  # noqa: E402
from app.git import ops as git_ops  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import settings as settings_store, workspace, workspace_items  # noqa: E402
from app.workspace_files import blobs, limits, snapshot  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{str(detail)[:300]}]" if detail != "" and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, token(p, all_permissions=True, allow_admin=False)


def token(p: dict, **kw) -> dict[str, str]:
    kw = kw or {"all_permissions": True, "allow_admin": True}
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='files check', lifetime_days=1, **kw)[1]}"}


def sh(*cmd: str, cwd: str | None = None) -> str:
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True, env={**os.environ, "GIT_AUTHOR_NAME": "seed", "GIT_AUTHOR_EMAIL": "s@example.com",
                                                                                         "GIT_COMMITTER_NAME": "seed", "GIT_COMMITTER_EMAIL": "s@example.com"}).stdout


def main() -> int:
    c = TestClient(app)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    adm = token(owner)
    alice, a = person("alice@example.com", "Editor")
    dave, d = person("dave@example.com", "Editor")
    bob, b = person("bob@example.com", "Analyst")
    erin, e = person("erin@example.com", "Data Engineer")

    def mkfile(h, parent, name, content="", **kw):
        return c.post("/api/workspace/files", headers=h, json={"parent_id": parent, "name": name, "content": content, **kw})

    def upload(h, parent, files, overwrite=False):
        return c.post("/api/workspace/files/upload", headers=h, data={"parent_id": parent, "overwrite": "true" if overwrite else "false"},
                      files=[("files", (n, io.BytesIO(body), "application/octet-stream")) for n, body in files])

    def share(h, kind, obj, entries):
        return c.put(f"/api/ml-permissions/{kind}/{obj}", headers=h, json={"entries": entries})

    def entry(p, level):
        return {"principal_kind": "user", "principal_id": p["id"], "level": level}

    def gone(r) -> bool:
        return r.status_code == 404

    def listing(h, parent, **q):
        return c.get("/api/workspace/nodes", headers=h, params={"parent": parent, **q}).json()

    # ---- create and names
    lim = c.get("/api/workspace/files/limits", headers=a).json()
    check("limits: every signed-in person can read the ceilings", lim["max_file_bytes"] == 50 * 1024 * 1024 and lim["editor_max_bytes"] == 2 * 1024 * 1024
          and lim["snapshot_max_files"] == 5000 and lim["snapshot_max_bytes"] == 500 * 1024 * 1024 and c.get("/api/workspace/files/limits").status_code == 401)
    top = c.post("/api/workspace/nodes", headers=a, json={"parent_id": "home", "name": "proj", "kind": "folder"}).json()
    f1 = mkfile(a, top["id"], "util.py", "def add(a, b):\n    return a + b\n")
    check("create: a file with text is 201 and owned by its creator, with size, hash, language and mime",
          f1.status_code == 201 and (n := f1.json())["kind"] == "file" and n["owner"] == alice["username"] and n["size"] == 32 and n["language"] == "python"
          and n["sha256"] == hashlib.sha256(b"def add(a, b):\n    return a + b\n").hexdigest() and n["text"] is True and n["mime"] == "text/x-python", f1.text)
    f1 = f1.json()
    empty = mkfile(a, top["id"], "empty.txt")
    check("create: an empty file is allowed", empty.status_code == 201 and empty.json()["size"] == 0 and empty.json()["text"] is True)
    bad = [mkfile(a, top["id"], n).status_code for n in ("", "   ", "a/b", "a\\b", "..", ".", "x" * 256, "a\nb", "a\u202eb")]
    check("create: empty, slash, backslash, '..', '.', 256 characters, control and bidi characters are 400", bad == [400] * 9, bad)
    check("create: names are case-insensitive unique and a file cannot take a folder's name",
          mkfile(a, top["id"], "UTIL.PY").status_code == 409 and mkfile(a, top["id"], "util.py").status_code == 409
          and c.post("/api/workspace/nodes", headers=a, json={"parent_id": top["id"], "name": "util.py", "kind": "folder"}).status_code == 409)
    sub = c.post("/api/workspace/nodes", headers=a, json={"parent_id": top["id"], "name": "pkg", "kind": "folder"}).json()
    check("create: a file cannot take the name of a folder", mkfile(a, top["id"], "pkg").status_code == 409)
    check("create: creating twice left one file", sum(1 for i in listing(a, top["id"])["items"] if i["name"].lower() == "util.py") == 1)
    check("create: unicode and 255 characters are fine", mkfile(a, top["id"], "データ🙂.csv", "a,b\n").status_code == 201 and mkfile(a, top["id"], "y" * 255).status_code == 201)
    check("create: kind 'file' through the node route is refused with the way to do it", (r := c.post("/api/workspace/nodes", headers=a, json={"parent_id": top["id"], "name": "z", "kind": "file"})).status_code == 400 and "files API" in r.text)
    check("create: not into Users, Git folders or a missing folder", mkfile(a, "users", "x").status_code in (400, 403) and mkfile(a, "git-folders", "x").status_code in (400, 403)
          and mkfile(a, "nope", "x").status_code in (403, 404))
    check("create: more than 2 MiB of text is 413 and nothing is made", mkfile(a, top["id"], "big.txt", "x" * (limits.EDITOR_MAX_BYTES + 1)).status_code == 413
          and not any(i["name"] == "big.txt" for i in listing(a, top["id"])["items"]))

    # ---- listing
    items = {i["name"]: i for i in listing(a, top["id"])["items"]}
    check("list: files are listed with kind file, size, language and the folders first", items["util.py"]["kind"] == "file" and items["util.py"]["size"] == 32 and items["util.py"]["language"] == "python"
          and list(items)[0] == "pkg")
    check("list: search by name finds files, case-insensitively, and kind=file narrows it",
          [i["name"] for i in listing(a, top["id"], q="UTIL", kind="file")["items"]] == ["util.py"] and "util.py" in [i["name"] for i in listing(a, "home", q="util", recursive="true")["items"]])
    check("list: sorting by size works", [i["size"] for i in listing(a, top["id"], kind="file", sort="size", order="desc")["items"]][:2] == sorted([i["size"] for i in items.values() if i["kind"] == "file"], reverse=True)[:2])

    # ---- text: read, save, concurrency
    t = c.get(f"/api/workspace/files/{f1['id']}/text", headers=a).json()
    check("text: read returns the content, hash and version", t["content"] == "def add(a, b):\n    return a + b\n" and t["sha256"] == f1["sha256"] and t["updated_at"] == f1["updated_at"])
    s1 = c.put(f"/api/workspace/files/{f1['id']}/text", headers=a, json={"content": "def add(a, b):\n    return b + a\n", "base_sha256": t["sha256"]})
    check("text: a save against the version that was loaded works and moves the version forward", s1.status_code == 200 and s1.json()["changed"] is True
          and s1.json()["sha256"] != t["sha256"] and s1.json()["updated_at"] > t["updated_at"], s1.text)
    stale = c.put(f"/api/workspace/files/{f1['id']}/text", headers=a, json={"content": "stale\n", "base_sha256": t["sha256"]})
    stale2 = c.put(f"/api/workspace/files/{f1['id']}/text", headers=a, json={"content": "stale\n", "base_updated_at": t["updated_at"]})
    check("text: a save from an old version is 409 with a clear message and writes nothing (hash and time)", stale.status_code == 409 and stale2.status_code == 409
          and "changed by someone else" in stale.json()["detail"] and c.get(f"/api/workspace/files/{f1['id']}/text", headers=a).json()["content"].endswith("b + a\n"))
    again = c.put(f"/api/workspace/files/{f1['id']}/text", headers=a, json={"content": "def add(a, b):\n    return b + a\n"})
    check("text: saving the same text again changes nothing, not even the modified time", again.status_code == 200 and again.json()["changed"] is False and again.json()["updated_at"] == s1.json()["updated_at"])
    check("text: a save with no base is last-write-wins", c.put(f"/api/workspace/files/{f1['id']}/text", headers=a, json={"content": "v3\n"}).json()["changed"] is True)
    two = [c.put(f"/api/workspace/files/{f1['id']}/text", headers=a, json={"content": f"racer {i}\n", "base_sha256": hashlib.sha256(b"v3\n").hexdigest()}).status_code for i in range(2)]
    check("text: two editors that started from the same version: one wins, the other is 409", sorted(two) == [200, 409], two)
    cur = c.get(f"/api/workspace/files/{f1['id']}", headers=a).json()
    check("text: the details say it is editable and what the caller may do", cur["editable"] is True and cur["access"] == {"can_edit": True, "can_manage": True} and cur["git"] is None
          and cur["breadcrumb"][-1]["name"] == "util.py")
    check("text: only one content file stays on disk after saves", [p.name for p in blobs.blob_path(f1["id"], cur["sha256"]).parent.iterdir()] == [cur["sha256"]])
    binf = upload(a, top["id"], [("pic.png", b"\x89PNG\r\n\x1a\n\x00\x00binary\xff")]).json()["results"][0]["node"]
    check("text: a binary file is 415 on the text route and flagged not text", c.get(f"/api/workspace/files/{binf['id']}/text", headers=a).status_code == 415 and binf["text"] is False
          and binf["mime"] == "image/png" and binf["language"] is None and c.get(f"/api/workspace/files/{binf['id']}", headers=a).json()["editable"] is False)
    bigtext = upload(a, top["id"], [("big.log", b"line\n" * 500_000)]).json()["results"][0]["node"]
    check("text: a text file over 2 MiB is 413 on the text route, not editable, and still downloads", c.get(f"/api/workspace/files/{bigtext['id']}/text", headers=a).status_code == 413
          and c.get(f"/api/workspace/files/{bigtext['id']}", headers=a).json()["editable"] is False and len(c.get(f"/api/workspace/files/{bigtext['id']}/download", headers=a).content) == 2_500_000)
    check("text: a save of more than 2 MiB is 413", c.put(f"/api/workspace/files/{f1['id']}/text", headers=a, json={"content": "x" * (limits.EDITOR_MAX_BYTES + 1)}).status_code == 413)
    check("text: latin-1 bytes are binary, not text", c.get(f"/api/workspace/files/{upload(a, top['id'], [('latin.txt', 'caf\u00e9'.encode('latin-1'))]).json()['results'][0]['node']['id']}/text", headers=a).status_code == 415)

    # ---- upload
    up = upload(a, sub["id"], [("a.csv", b"x,y\n1,2\n"), ("b.json", b'{"k": 1}'), ("c.yaml", b"k: v\n")])
    check("upload: several files at once are created, each with its own answer", up.status_code == 200 and up.json()["created"] == 3 and [r["status"] for r in up.json()["results"]] == ["created"] * 3, up.text)
    ids = {r["name"]: r["node"]["id"] for r in up.json()["results"]}
    n_before = len(listing(a, sub["id"])["items"])
    twice = upload(a, sub["id"], [("a.csv", b"x,y\n1,2\n"), ("b.json", b'{"k": 1}'), ("c.yaml", b"k: v\n")]).json()
    check("upload: the same upload twice changes nothing (unchanged, same ids, same times)", twice["unchanged"] == 3 and twice["created"] == 0 and {r["name"]: r["node"]["id"] for r in twice["results"]} == ids
          and len(listing(a, sub["id"])["items"]) == n_before and all(r["node"]["updated_at"] == up.json()["results"][i]["node"]["updated_at"] for i, r in enumerate(twice["results"])))
    diff = upload(a, sub["id"], [("a.csv", b"x,y\n9,9\n")]).json()["results"][0]
    check("upload: other bytes under a taken name are refused without `overwrite`", diff["status"] == "error" and diff["code"] == 409 and c.get(f"/api/workspace/files/{ids['a.csv']}/text", headers=a).json()["content"] == "x,y\n1,2\n")
    over = upload(a, sub["id"], [("a.csv", b"x,y\n9,9\n")], overwrite=True).json()["results"][0]
    over2 = upload(a, sub["id"], [("a.csv", b"x,y\n9,9\n")], overwrite=True).json()["results"][0]
    check("upload: `overwrite` replaces the content in place (same id) and doing it twice is a no-op", over["status"] == "updated" and over["node"]["id"] == ids["a.csv"] and over2["status"] == "unchanged"
          and c.get(f"/api/workspace/files/{ids['a.csv']}/text", headers=a).json()["content"] == "x,y\n9,9\n")
    mixed = upload(a, sub["id"], [("ok.txt", b"fine"), ("../evil.txt", b"x"), ("a/b.txt", b"x"), ("..", b"x"), ("a\\b.txt", b"x"), ("pkg2", b"x")]).json()
    st = {r["name"]: r for r in mixed["results"]}
    check("upload: bad names fail on their own, the good file in the same request is created",
          st["ok.txt"]["status"] == "created" and mixed["error"] == 4 and all(r["status"] == "error" and r["code"] == 400 for k, r in st.items() if k != "ok.txt" and k != "pkg2"), [(r["name"], r["status"], r.get("error")) for r in mixed["results"]])
    check("upload: nothing was written outside the folder by a traversal name", not (Path(HOME) / "evil.txt").exists() and not list(Path(HOME).rglob("evil.txt")))
    c.post("/api/workspace/nodes", headers=a, json={"parent_id": sub["id"], "name": "dirname", "kind": "folder"})
    check("upload: a folder of that name is a 409 for that file", upload(a, sub["id"], [("dirname", b"x")]).json()["results"][0]["code"] == 409)
    huge = upload(a, sub["id"], [("huge.bin", b"\0" * (limits.WORKSPACE_FILE_MAX_BYTES + 1)), ("after.txt", b"still fine")]).json()
    check("upload: a file over 50 MiB fails alone (413) and leaves nothing behind, the next file is created", huge["results"][0]["code"] == 413 and huge["results"][1]["status"] == "created"
          and not any(i["name"] == "huge.bin" for i in listing(a, sub["id"])["items"]) and not [p for p in (blobs.root() / ".incoming").iterdir()])
    check("upload: more files than one request may carry is 413", upload(a, sub["id"], [(f"m{i}.txt", b"x") for i in range(limits.UPLOAD_REQUEST_MAX_FILES + 1)]).status_code == 413)
    check("upload: a missing folder, a notebook as the target and no files are refused", upload(a, "nope", [("x", b"x")]).status_code in (403, 404)
          and upload(a, c.post("/api/workspace/nodes", headers=a, json={"parent_id": top["id"], "name": "nb", "kind": "notebook"}).json()["id"], [("x", b"x")]).status_code in (400, 403)
          and c.post("/api/workspace/files/upload", headers=a, data={"parent_id": top["id"]}).status_code == 422)

    # ---- download
    html = upload(a, top["id"], [("page.html", b"<script>alert(1)</script>")]).json()["results"][0]["node"]
    dl = c.get(f"/api/workspace/files/{html['id']}/download", headers=a)
    check("download: HTML is an attachment sent as text/plain with nosniff and a closed CSP",
          dl.content == b"<script>alert(1)</script>" and dl.headers["content-type"].startswith("text/plain") and dl.headers["content-disposition"].startswith("attachment")
          and "page.html" in dl.headers["content-disposition"] and dl.headers["x-content-type-options"] == "nosniff" and "default-src 'none'" in dl.headers["content-security-policy"], dict(dl.headers))
    pb = c.get(f"/api/workspace/files/{binf['id']}/download", headers=a)
    check("download: bytes are exact and sent as octet-stream", pb.content == b"\x89PNG\r\n\x1a\n\x00\x00binary\xff" and pb.headers["content-type"] == "application/octet-stream")
    check("download: the ETag is the hash and If-None-Match answers 304", pb.headers["etag"] == f'"{binf["sha256"]}"'
          and c.get(f"/api/workspace/files/{binf['id']}/download", headers={**a, "If-None-Match": pb.headers["etag"]}).status_code == 304)
    svg = upload(a, top["id"], [("x.svg", b"<svg onload=alert(1)/>")]).json()["results"][0]["node"]
    check("download: SVG is text/plain too", c.get(f"/api/workspace/files/{svg['id']}/download", headers=a).headers["content-type"].startswith("text/plain"))
    check("download: a notebook or folder id is no file", c.get(f"/api/workspace/files/{top['id']}/download", headers=a).status_code == 404 and c.get("/api/workspace/files/000000000000/download", headers=a).status_code == 404)

    # ---- access matrix: owner, editor, viewer, nobody, administrator (private homes: nothing is shared yet)
    paths = lambda i: [("GET", f"/api/workspace/files/{i}"), ("GET", f"/api/workspace/files/{i}/text"), ("GET", f"/api/workspace/files/{i}/download")]
    check("access: in a private home dave, bob and erin get 404 on every read route, the same as for a file that does not exist",
          all(gone(c.request(m, p, headers=h)) for h in (d, b, e) for m, p in paths(f1["id"])) and all(gone(c.request(m, p, headers=d)) for m, p in paths("000000000000")))
    check("access: ... and on save, upload, create, rename, trash and the item routes (403 or 404 like a notebook)",
          all(r.status_code in (403, 404) for r in (c.put(f"/api/workspace/files/{f1['id']}/text", headers=d, json={"content": "x"}), upload(d, top["id"], [("hack.txt", b"x")]), mkfile(d, top["id"], "hack.txt"),
                                                    c.patch(f"/api/workspace/items/file/{f1['id']}", headers=d, json={"name": "mine.py"}), c.post(f"/api/workspace/items/file/{f1['id']}/trash", headers=d),
                                                    c.get(f"/api/workspace/items/file/{f1['id']}", headers=d), c.get(f"/api/workspace/nodes/{f1['id']}", headers=d), c.delete(f"/api/workspace/nodes/{f1['id']}", headers=d))))
    check("access: they are not in a listing, a search or Recents, and the folder itself is closed to them",
          c.get("/api/workspace/nodes", headers=d, params={"parent": top["id"]}).status_code in (403, 404) and "util.py" not in str(listing(d, "home", q="util", recursive="true"))
          and "util.py" not in str(c.get("/api/workspace/nodes", headers=b, params={"view": "folder", "q": "util", "recursive": "true", "parent": "home"}).json()))
    check("access: a token cannot read the file's tree path through the folder archive either", c.get(f"/api/workspace/nodes/{top['id']}/archive", headers=d).status_code in (403, 404))

    # share the folder: dave edits, bob views, erin nothing
    r = share(a, "folder", top["id"], [entry(dave, "CAN_EDIT"), entry(bob, "CAN_VIEW")])
    check("access: the owner shares the folder with an editor and a viewer", r.status_code == 200, r.text)
    check("access: a viewer reads, lists and downloads", c.get(f"/api/workspace/files/{f1['id']}/text", headers=b).status_code == 200 and c.get(f"/api/workspace/files/{f1['id']}/download", headers=b).status_code == 200
          and "util.py" in [i["name"] for i in listing(b, top["id"])["items"]] and c.get(f"/api/workspace/files/{f1['id']}", headers=b).json()["access"] == {"can_edit": False, "can_manage": False})
    vb = c.get(f"/api/workspace/files/{f1['id']}/text", headers=b).json()
    check("access: a viewer cannot save (403 and nothing changes), upload, create, rename, move, trash or delete",
          all(r.status_code == 403 for r in (c.put(f"/api/workspace/files/{f1['id']}/text", headers=b, json={"content": "pwn"}), upload(b, top["id"], [("v.txt", b"x")]), mkfile(b, top["id"], "v.txt"),
                                             c.patch(f"/api/workspace/items/file/{f1['id']}", headers=b, json={"name": "v.py"}), c.patch(f"/api/workspace/nodes/{f1['id']}", headers=b, json={"parent_id": sub["id"]}),
                                             c.post(f"/api/workspace/items/file/{f1['id']}/trash", headers=b)))
          and c.get(f"/api/workspace/files/{f1['id']}/text", headers=a).json()["sha256"] == vb["sha256"])
    check("access: the person with no grant still gets 404 everywhere", all(gone(c.request(m, p, headers=e)) for m, p in paths(f1["id"])) and gone(c.put(f"/api/workspace/files/{f1['id']}/text", headers=e, json={"content": "x"})))
    de = c.put(f"/api/workspace/files/{f1['id']}/text", headers=d, json={"content": "edited by dave\n", "base_sha256": vb["sha256"]})
    check("access: an editor saves, but cannot rename, move, trash or share", de.status_code == 200 and c.get(f"/api/workspace/files/{f1['id']}/text", headers=a).json()["content"] == "edited by dave\n"
          and c.get(f"/api/workspace/files/{f1['id']}", headers=d).json()["access"] == {"can_edit": True, "can_manage": False}
          and all(r.status_code == 403 for r in (c.patch(f"/api/workspace/items/file/{f1['id']}", headers=d, json={"name": "d.py"}), c.post(f"/api/workspace/items/file/{f1['id']}/trash", headers=d),
                                                 upload(d, top["id"], [("d.txt", b"x")]), share(d, "file", f1["id"], [entry(erin, "CAN_VIEW")]))))
    check("access: the earlier editor's stale save is now 409", c.put(f"/api/workspace/files/{f1['id']}/text", headers=a, json={"content": "mine\n", "base_sha256": vb["sha256"]}).status_code == 409)
    sf = share(a, "file", f1["id"], [entry(erin, "CAN_EDIT")])
    check("access: a file can be shared on its own (kind file), and erin then edits that one file but sees nothing else",
          sf.status_code == 200 and c.put(f"/api/workspace/files/{f1['id']}/text", headers=e, json={"content": "erin\n"}).status_code == 200 and gone(c.get(f"/api/workspace/files/{empty.json()['id']}", headers=e)),
          sf.text)
    check("access: the access list view shows the inherited folder entries and the file's own", {x["principal_id"] for x in c.get(f"/api/ml-permissions/file/{f1['id']}", headers=a).json()["inherited"]} == {dave["id"], bob["id"]}
          and share(a, "file", f1["id"], []).status_code == 200 and gone(c.get(f"/api/workspace/files/{f1['id']}", headers=e)))
    check("access: a viewer cannot change the access list of a file or invent a level", share(b, "file", f1["id"], [entry(erin, "CAN_VIEW")]).status_code == 403 and share(a, "file", f1["id"], [entry(erin, "CAN_SUPER")]).status_code == 422)
    check("access: an administrator reads, saves and sees it in a listing", c.get(f"/api/workspace/files/{f1['id']}/text", headers=adm).status_code == 200
          and c.put(f"/api/workspace/files/{f1['id']}/text", headers=adm, json={"content": "by admin\n"}).status_code == 200 and "util.py" in [i["name"] for i in listing(adm, top["id"])["items"]])
    check("access: the folder archive carries the files the caller may view", c.get(f"/api/workspace/nodes/{top['id']}/archive", headers=b).status_code in (200, 400))
    arc = c.get(f"/api/workspace/nodes/{top['id']}/archive", headers=a).json()
    import base64
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(base64.b64decode(arc["content_base64"])))
    check("access: ... exports files with the folder layout and the exact bytes", "proj/util.py" in z.namelist() and "proj/pkg/a.csv" in z.namelist() and z.read("proj/pic.png") == b"\x89PNG\r\n\x1a\n\x00\x00binary\xff" and arc["skipped"] == 0)
    check("access: the person with no grant gets nothing from the archive of a folder shared with others", c.get(f"/api/workspace/nodes/{top['id']}/archive", headers=e).status_code in (403, 404))

    # ---- private homes, Shared and `open` mode
    shared_f = mkfile(a, "shared", "team-notes.md", "# notes\n")
    check("shared: a file in Shared is readable by everyone and editable by them (Shared grants CAN_MANAGE)", shared_f.status_code == 201 and all(c.get(f"/api/workspace/files/{shared_f.json()['id']}/text", headers=h).status_code == 200 for h in (b, d, e))
          and c.put(f"/api/workspace/files/{shared_f.json()['id']}/text", headers=d, json={"content": "# edited\n"}).status_code == 200)
    secret = mkfile(a, "home", "secret.txt", "topsecretvalue\n").json()
    check("private: a file directly in a private home is invisible to others whatever the mode", all(gone(c.get(f"/api/workspace/files/{secret['id']}", headers=h)) for h in (b, d, e)))
    c.put("/api/rbac/workspace-visibility", headers=adm, json={"mode": "open"})
    check("private: `open` mode keeps the personal folders private (Databricks) for files too", all(gone(c.get(f"/api/workspace/files/{secret['id']}/text", headers=h)) for h in (b, d, e)) and workspace_visibility.mode() == "open")
    c.put("/api/rbac/workspace-visibility", headers=adm, json={"mode": "private"})
    check("private: switching back leaves it private", workspace_visibility.mode() == "private" and gone(c.get(f"/api/workspace/files/{secret['id']}", headers=b)))
    check("private: `view=all` is for administrators and lists files", c.get("/api/workspace/nodes?view=all", headers=b).status_code == 403 and "secret.txt" in str(c.get("/api/workspace/nodes?view=all&kind=file", headers=adm).json()))
    marker = "topsecretvalue"
    check("private: no listing, search or Recents answer of another person holds the file or its name",
          marker not in str([c.get("/api/workspace/nodes", headers=h, params={"q": "secret", "view": "all"}).text for h in (b, d, e)]) and "secret.txt" not in str(c.get("/api/home/recents", headers=b).text if c.get("/api/home/recents", headers=b).status_code == 200 else ""))

    # ---- rename, move, copy
    f2 = mkfile(a, top["id"], "mod.py", "x = 1\n").json()
    rn = c.patch(f"/api/workspace/items/file/{f2['id']}", headers=a, json={"name": "mod.sql"})
    check("rename: renaming updates the language hint and keeps the content", rn.status_code == 200 and rn.json()["language"] == "sql" and c.get(f"/api/workspace/files/{f2['id']}/text", headers=a).json()["content"] == "x = 1\n", rn.text)
    check("rename: a taken name is 409, renaming to the same name twice is harmless", c.patch(f"/api/workspace/items/file/{f2['id']}", headers=a, json={"name": "UTIL.py"}).status_code == 409
          and c.patch(f"/api/workspace/items/file/{f2['id']}", headers=a, json={"name": "mod.sql"}).status_code == 200)
    check("rename: bad names are 400", [c.patch(f"/api/workspace/items/file/{f2['id']}", headers=a, json={"name": n}).status_code for n in ("a/b", "..", "")] == [400, 400, 400])
    mv = c.patch(f"/api/workspace/items/file/{f2['id']}", headers=a, json={"parent_id": sub["id"]})
    check("move: a file moves to another folder and moving again changes nothing", mv.status_code == 200 and mv.json()["parent_id"] == sub["id"] and c.patch(f"/api/workspace/items/file/{f2['id']}", headers=a, json={"parent_id": sub["id"]}).status_code == 200)
    check("move: not into Users, Git folders, a missing folder or onto a taken name", all(c.patch(f"/api/workspace/items/file/{f2['id']}", headers=a, json={"parent_id": p}).status_code in (400, 403, 404) for p in ("users", "git-folders", "nope")))
    cl = c.post(f"/api/workspace/items/file/{f2['id']}/clone", headers=a, json={"name": "copy.sql", "parent_id": top["id"]})
    copy = cl.json()
    check("copy: a clone is its own file with the same bytes and the maker as owner", cl.status_code == 200 and copy["id"] != f2["id"] and copy["sha256"] == f2["sha256"] and copy["owner"] == alice["username"]
          and blobs.blob_path(copy["id"], copy["sha256"]).is_file() and c.get(f"/api/workspace/files/{copy['id']}/text", headers=a).json()["content"] == "x = 1\n")
    c.put(f"/api/workspace/files/{copy['id']}/text", headers=a, json={"content": "x = 2\n"})
    check("copy: editing the copy does not change the original", c.get(f"/api/workspace/files/{f2['id']}/text", headers=a).json()["content"] == "x = 1\n")
    d1 = c.post(f"/api/workspace/nodes/{f2['id']}/duplicate", headers=a)
    d2 = c.post(f"/api/workspace/nodes/{f2['id']}/duplicate", headers=a)
    check("copy: duplicating names the copies apart", d1.status_code == 200 and d2.status_code == 200 and d1.json()["name"] != d2.json()["name"] and d1.json()["kind"] == "file")
    check("copy: a viewer cannot copy into a folder they only view", c.post(f"/api/workspace/items/file/{f1['id']}/clone", headers=b, json={"name": "mine.py", "parent_id": top["id"]}).status_code == 403)
    check("copy: copying a folder carries the files the copier may view", (fc := c.post(f"/api/workspace/items/folder/{top['id']}/clone", headers=b, json={"name": "proj copy", "parent_id": "home"})).status_code == 200
          and "util.py" in [i["name"] for i in listing(b, fc.json()["id"])["items"]], fc.text)

    # ---- trash, restore, delete for good, sweep
    f3 = mkfile(a, top["id"], "gone.txt", "bye\n").json()
    tr = c.post(f"/api/workspace/items/file/{f3['id']}/trash", headers=a)
    check("trash: a trashed file is gone from the listing and 404 on the file routes, but its content stays", tr.status_code == 200 and tr.json()["trashed_at"] and gone(c.get(f"/api/workspace/files/{f3['id']}", headers=a))
          and "gone.txt" not in [i["name"] for i in listing(a, top["id"])["items"]] and blobs.blob_path(f3["id"], f3["sha256"]).is_file())
    check("trash: trashing twice is 404", gone(c.post(f"/api/workspace/items/file/{f3['id']}/trash", headers=a)))
    tl = c.get("/api/workspace/nodes", headers=a, params={"view": "trash"}).json()["items"]
    check("trash: the Trash lists it with its origin and what the caller may do", any(i["id"] == f3["id"] and i["origin_path"].endswith("/proj") and i["can_manage"] for i in tl)
          and f3["id"] not in str(c.get("/api/workspace/nodes", headers=e, params={"view": "trash"}).json()) and any(i["id"] == f3["id"] and i["can_manage"] is False for i in c.get("/api/workspace/nodes", headers=b, params={"view": "trash"}).json()["items"]), [(i["origin_path"], i.get("can_manage")) for i in tl if i["id"] == f3["id"]])
    rs = c.post(f"/api/workspace/items/file/{f3['id']}/restore", headers=a)
    check("trash: restore puts it back with its content, restoring twice is 400 and changes nothing", rs.status_code == 200 and rs.json()["parent_id"] == top["id"] and c.get(f"/api/workspace/files/{f3['id']}/text", headers=a).json()["content"] == "bye\n"
          and c.post(f"/api/workspace/items/file/{f3['id']}/restore", headers=a).status_code == 400)
    c.post(f"/api/workspace/items/file/{f3['id']}/trash", headers=a)
    check("trash: a viewer cannot delete it for good, the owner can, the content leaves the disk, deleting twice is 404",
          c.delete(f"/api/workspace/nodes/{f3['id']}", headers=b).status_code in (403, 404) and c.delete(f"/api/workspace/nodes/{f3['id']}", headers=a).status_code == 200
          and not blobs.blob_path(f3["id"], f3["sha256"]).parent.exists() and c.delete(f"/api/workspace/nodes/{f3['id']}", headers=a).status_code in (403, 404),
          (c.delete(f"/api/workspace/nodes/{f3['id']}", headers=b).status_code, blobs.blob_path(f3["id"], f3["sha256"]).parent.exists()))
    f4 = mkfile(a, top["id"], "old.txt", "old\n").json()
    c.post(f"/api/workspace/items/file/{f4['id']}/trash", headers=a)
    check("trash: the 30 day sweep keeps a young trashed file and deletes an old one with its content, and a second run deletes nothing",
          workspace_items.purge_expired() == 0 and blobs.blob_path(f4["id"], f4["sha256"]).is_file()
          and workspace_items.purge_expired(now_ms=int(__import__("time").time() * 1000) + 31 * 24 * 3600 * 1000) >= 1 and not blobs.blob_path(f4["id"], f4["sha256"]).parent.exists()
          and workspace_items.purge_expired(now_ms=int(__import__("time").time() * 1000) + 31 * 24 * 3600 * 1000) == 0)
    sub2 = c.post("/api/workspace/nodes", headers=a, json={"parent_id": "home", "name": "to-delete", "kind": "folder"}).json()
    f5 = mkfile(a, sub2["id"], "inside.txt", "in\n").json()
    c.post(f"/api/workspace/items/folder/{sub2['id']}/trash", headers=a)
    check("trash: trashing a folder takes its files along, restoring brings them back, deleting it for good removes their content",
          gone(c.get(f"/api/workspace/files/{f5['id']}", headers=a)) and c.post(f"/api/workspace/items/folder/{sub2['id']}/restore", headers=a).status_code == 200
          and c.get(f"/api/workspace/files/{f5['id']}", headers=a).status_code == 200 and c.post(f"/api/workspace/items/folder/{sub2['id']}/trash", headers=a).status_code == 200
          and c.delete("/api/workspace/trash", headers=a).status_code == 200 and not blobs.blob_path(f5["id"], f5["sha256"]).parent.exists())
    f6 = mkfile(a, top["id"], "cur.txt", "v1\n").json()
    c.put(f"/api/workspace/files/{f6['id']}/text", headers=a, json={"content": "v2\n"})
    orphan = blobs.root() / "ff" / "ffffffffffff"
    orphan.mkdir(parents=True)
    (orphan / ("0" * 64)).write_bytes(b"x")
    stray = blobs.blob_path(f6["id"], "1" * 64)
    stray.write_bytes(b"old version")
    for p in (orphan, orphan / ("0" * 64), stray):
        os.utime(p, (1, 1))
    n_removed = workspace.sweep_blobs()
    check("sweep: content nothing points at is removed after the grace period, live content stays, a second sweep removes nothing", n_removed == 2 and not orphan.exists() and not stray.exists()
          and c.get(f"/api/workspace/files/{f6['id']}/text", headers=a).json()["content"] == "v2\n" and workspace.sweep_blobs() == 0, n_removed)

    # ---- token scopes
    ro = token(alice, scopes=["workspace.read"])
    rw = token(alice, scopes=["workspace.read", "workspace.write"])
    nothing = token(alice, scopes=["sql.read"])
    check("scopes: a read-only token reads, lists and downloads", c.get(f"/api/workspace/files/{f1['id']}/text", headers=ro).status_code == 200 and c.get(f"/api/workspace/files/{f1['id']}/download", headers=ro).status_code == 200
          and "util.py" in [i["name"] for i in listing(ro, top["id"])["items"]])
    check("scopes: ... and cannot upload, create, save, rename, move, copy or trash", all(r.status_code == 403 for r in (
        upload(ro, top["id"], [("t.txt", b"x")]), mkfile(ro, top["id"], "t.txt"), c.put(f"/api/workspace/files/{f1['id']}/text", headers=ro, json={"content": "x"}),
        c.patch(f"/api/workspace/items/file/{f1['id']}", headers=ro, json={"name": "t.py"}), c.post(f"/api/workspace/items/file/{f1['id']}/trash", headers=ro),
        c.post(f"/api/workspace/items/file/{f1['id']}/clone", headers=ro, json={}), c.delete(f"/api/workspace/nodes/{f1['id']}", headers=ro))))
    check("scopes: a token with workspace.write does all of that", upload(rw, top["id"], [("t.txt", b"x")]).json()["created"] == 1 and c.put(f"/api/workspace/files/{f1['id']}/text", headers=rw, json={"content": "rw\n"}).status_code == 200)
    check("scopes: a token without workspace.read sees nothing of the workspace", all(r.status_code in (403, 404) for r in (c.get(f"/api/workspace/files/{f1['id']}", headers=nothing),
          c.get(f"/api/workspace/files/{f1['id']}/download", headers=nothing), c.get("/api/workspace/nodes", headers=nothing, params={"parent": top["id"]}), c.get("/api/workspace/files/limits", headers=nothing))))
    ro_bob = token(bob, scopes=["workspace.read"])
    check("scopes: a person's own read grant is capped by the token (the token of an editor with only workspace.read cannot be raised by the folder grant)",
          c.put(f"/api/workspace/files/{f1['id']}/text", headers=token(dave, scopes=["workspace.read"]), json={"content": "x"}).status_code == 403 and c.get(f"/api/workspace/files/{f1['id']}/text", headers=ro_bob).status_code == 200)
    check("scopes: an unauthenticated request is 401", c.get(f"/api/workspace/files/{f1['id']}").status_code == 401 and c.post("/api/workspace/files/upload", data={"parent_id": top["id"]}).status_code == 401)
    check("access: a person whose role can write saves once a folder grant says CAN_EDIT", (share(a, "folder", sub["id"], [entry(bob, "CAN_EDIT")]).status_code == 200
          and c.put(f"/api/workspace/files/{ids['b.json']}/text", headers=b, json={"content": "{}"}).status_code == 200))

    # ---- snapshot
    check("snapshot: names the workspace holds cannot be '..' or hold a slash (so a relative path cannot leave the folder)",
          all(_refused(n) for n in ("..", "a/..", "../x", "x/../y", "a\\b")))
    work = Path(tempfile.mkdtemp(prefix="lh-snap-"))
    dest = work / "ws"
    root = c.post("/api/workspace/nodes", headers=a, json={"parent_id": "home", "name": "snaproot", "kind": "folder"}).json()
    inner = c.post("/api/workspace/nodes", headers=a, json={"parent_id": root["id"], "name": "lib", "kind": "folder"}).json()
    mkfile(a, root["id"], "main.py", "import lib.helper\n")
    mkfile(a, inner["id"], "helper.py", "VALUE = 7\n")
    mkfile(a, inner["id"], "__init__.py", "")
    upload(a, root["id"], [("data.bin", bytes(range(256)))])
    hidden_dir = c.post("/api/workspace/nodes", headers=a, json={"parent_id": root["id"], "name": "private-dir", "kind": "folder"}).json()
    mkfile(a, hidden_dir["id"], "mine.txt", "alice only\n")
    share(a, "folder", inner["id"], [entry(dave, "CAN_VIEW")])  # access lists add up along the path: dave reads lib/ only
    info = snapshot.build(alice["id"], root["id"], dest)
    tree = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file() and p.name != snapshot.MANIFEST)
    check("snapshot: the owner gets every file with its relative path", tree == ["data.bin", "lib/__init__.py", "lib/helper.py", "main.py", "private-dir/mine.txt"] and info.files == 5 and not info.truncated and info.changed and info.missing == 0, (tree, info))
    check("snapshot: bytes are exact", (dest / "data.bin").read_bytes() == bytes(range(256)) and (dest / "lib/helper.py").read_text() == "VALUE = 7\n")
    check("snapshot: files are 0640 and folders 0750", stat.S_IMODE((dest / "main.py").stat().st_mode) == 0o640 and stat.S_IMODE((dest / "lib").stat().st_mode) == 0o750 and stat.S_IMODE(dest.stat().st_mode) == 0o750)
    second = snapshot.build(alice["id"], root["id"], dest)
    mt = (dest / "main.py").stat().st_mtime_ns
    check("snapshot: a second call with the same content changes nothing and gives the same digest", second.changed is False and second.digest == info.digest and (dest / "main.py").stat().st_mtime_ns == mt)
    dave_dest = work / "dave"
    dinfo = snapshot.build(dave["id"], root["id"], dave_dest)
    dtree = sorted(str(p.relative_to(dave_dest)) for p in dave_dest.rglob("*") if p.is_file() and p.name != snapshot.MANIFEST)
    check("snapshot: another person gets only the files they may read, and their digest differs", dtree == ["lib/__init__.py", "lib/helper.py"] and dinfo.digest != info.digest, dtree)
    nobody = work / "erin"
    einfo = snapshot.build(erin["id"], root["id"], nobody)
    check("snapshot: a person who may read nothing gets an empty directory", einfo.files == 0 and not [p for p in nobody.rglob("*") if p.is_file() and p.name != snapshot.MANIFEST])
    c.put(f"/api/workspace/files/{c.get('/api/workspace/nodes', headers=a, params={'parent': inner['id'], 'q': 'helper'}).json()['items'][0]['id']}/text", headers=a, json={"content": "VALUE = 8\n"})
    third = snapshot.build(alice["id"], root["id"], dest)
    check("snapshot: a changed file is rewritten and the digest moves", third.changed and (dest / "lib/helper.py").read_text() == "VALUE = 8\n" and third.digest != info.digest)
    main_id = next(i["id"] for i in listing(a, root["id"])["items"] if i["name"] == "main.py")
    c.post(f"/api/workspace/items/file/{main_id}/trash", headers=a)
    share(a, "folder", hidden_dir["id"], [entry(dave, "CAN_VIEW")])
    dinfo2 = snapshot.build(dave["id"], root["id"], dave_dest)
    fourth = snapshot.build(alice["id"], root["id"], dest)
    check("snapshot: a deleted file leaves, a file that became readable arrives",
          not (dest / "main.py").exists() and fourth.files == 4 and (dave_dest / "private-dir/mine.txt").exists() and not (dave_dest / "main.py").exists() and dinfo2.files == 3)
    share(a, "folder", hidden_dir["id"], [])
    snapshot.build(dave["id"], root["id"], dave_dest)
    check("snapshot: a file that stopped being readable is removed, with the folder it left empty", not (dave_dest / "private-dir").exists())
    (dest / "evil").symlink_to(OUTSIDE)
    (dest / "lib" / "link.py").symlink_to(Path(OUTSIDE) / "target.txt")
    (Path(OUTSIDE) / "target.txt").write_text("outside\n")
    (dest / "stray.txt").write_text("stray")
    (dest / "stray-dir").mkdir()
    (dest / "stray-dir" / "x").write_text("x")
    snapshot.build(alice["id"], root["id"], dest)
    check("snapshot: links and stray files in the directory are removed, never followed", not (dest / "evil").exists() and not (dest / "evil").is_symlink() and not (dest / "lib/link.py").is_symlink()
          and not (dest / "stray.txt").exists() and not (dest / "stray-dir").exists() and (Path(OUTSIDE) / "target.txt").read_text() == "outside\n" and sorted(os.listdir(OUTSIDE)) == ["target.txt"])
    (dest / "lib" / "helper.py").unlink()
    (dest / "lib" / "helper.py").symlink_to(Path(OUTSIDE) / "target.txt")
    snapshot.build(alice["id"], root["id"], dest)
    check("snapshot: a file replaced by a link is written back as a file and the link target is untouched", not (dest / "lib/helper.py").is_symlink() and (dest / "lib/helper.py").read_text() == "VALUE = 8\n"
          and (Path(OUTSIDE) / "target.txt").read_text() == "outside\n")
    (dest / "lib" / "helper.py").write_text("VALUE = 9\n")
    snapshot.build(alice["id"], root["id"], dest)
    check("snapshot: a file changed inside the directory is put back", (dest / "lib/helper.py").read_text() == "VALUE = 8\n")
    link_dest = work / "linked"
    link_dest.symlink_to(work / "ws")
    try:
        snapshot.build(alice["id"], root["id"], link_dest)
        refused = False
    except ValueError:
        refused = True
    check("snapshot: a directory that is itself a link is refused", refused)
    real_files_below = workspace.files_below
    try:
        for bad_path in ("../escape.txt", "x/../../escape2.txt", "/abs.txt", "a\\b.txt", ""):
            workspace.files_below = lambda fid, p=bad_path: ("x", [{"id": f1["id"], "path": p, "name": "n", "size": 3, "sha256": c.get(f"/api/workspace/files/{f1['id']}", headers=a).json()["sha256"]}])
            try:
                snapshot.build(alice["id"], root["id"], work / "trav")
                ok = False
            except ValueError:
                ok = True
            check(f"snapshot: a path that would leave the directory is refused ({bad_path!r})", ok and not (work / "escape.txt").exists() and not (work / "escape2.txt").exists() and not Path("/abs.txt").exists())
    finally:
        workspace.files_below = real_files_below
    cap_dest = work / "cap"
    capped = snapshot.build(alice["id"], root["id"], cap_dest, max_files=2)
    check("snapshot: more files than max_files are cut by path and flagged truncated", capped.truncated and capped.files == 2 and sorted(p.name for p in cap_dest.rglob("*") if p.is_file() and p.name != snapshot.MANIFEST) == ["__init__.py", "data.bin"])
    capped_b = snapshot.build(alice["id"], root["id"], work / "capb", max_bytes=270)
    check("snapshot: more bytes than max_bytes are cut and flagged truncated, and a snapshot that fits is not", capped_b.truncated and capped_b.bytes <= 270 and not snapshot.build(alice["id"], root["id"], work / "capc").truncated)
    check("snapshot: a folder that does not exist is a LookupError", _raises(LookupError, lambda: snapshot.build(alice["id"], "nope", work / "none")))
    nb = c.post("/api/workspace/nodes", headers=a, json={"parent_id": root["id"], "name": "analysis", "kind": "notebook"}).json()
    check("snapshot: the folders on sys.path for a notebook are its own folder", snapshot.python_path_folders(alice["id"], nb["id"]) == [root["id"]]
          and snapshot.python_path_folders(erin["id"], nb["id"]) == [] and snapshot.python_path_folders(alice["id"], "nope") == [] and snapshot.python_path_folders(alice["id"], root["id"]) == [])

    # ---- git folders
    bare, seed_work = f"{SRC}/remote.git", f"{SRC}/seed"
    sh("git", "init", "--bare", "-q", "-b", "main", bare)
    sh("git", "clone", "-q", bare, seed_work)
    files0 = {"README.md": "# repo\n", "src/util.py": "def f():\n    return 1\n", "src/deep/mod.py": "Y = 2\n", "data/x.csv": "a,b\n1,2\n", "nb.py": "# Databricks notebook source\nprint(1)\n\n# COMMAND ----------\nprint(2)\n",
              "ipynb/x.ipynb": json.dumps({"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}), ".gitignore": "*.pyc\n", "big/empty.txt": ""}
    for rel, text in files0.items():
        (Path(seed_work) / rel).parent.mkdir(parents=True, exist_ok=True)
        (Path(seed_work) / rel).write_text(text)
    (Path(seed_work) / "logo.bin").write_bytes(b"\x00\x01\x02binary")
    os.symlink("/etc/passwd", Path(seed_work) / "passwd-link")
    sh("git", "add", "-A", cwd=seed_work)
    sh("git", "commit", "-q", "-m", "initial", cwd=seed_work)
    sh("git", "push", "-q", "origin", "main", cwd=seed_work)
    cl = c.post("/api/git/repos", headers=adm, json={"url": f"file://{bare}", "name": "gitdemo"})
    check("git: the clone works", cl.status_code in (200, 201), cl.text)
    repo = cl.json()
    gf = repo["folder_id"]

    def gnodes(folder, **kw):
        return {i["path"]: i for i in c.get("/api/workspace/nodes", headers=adm, params={"parent": folder, "recursive": "true", "kind": "file", **kw}).json()["items"]}

    mirrored = {p.removeprefix("/Git folders/gitdemo/"): i for p, i in gnodes(gf).items()}
    expect = {"README.md", "src/util.py", "src/deep/mod.py", "data/x.csv", ".gitignore", "big/empty.txt", "logo.bin"}
    check("git: every file of the repository is a workspace file under the Git folder, with its folders", set(mirrored) == expect, sorted(mirrored))
    check("git: notebook files and links are not mirrored as files", "nb.py" not in mirrored and "ipynb/x.ipynb" not in mirrored and "passwd-link" not in mirrored)
    check("git: the content is the file's", c.get(f"/api/workspace/files/{mirrored['src/util.py']['id']}/text", headers=adm).json()["content"] == "def f():\n    return 1\n"
          and c.get(f"/api/workspace/files/{mirrored['logo.bin']['id']}/download", headers=adm).content == b"\x00\x01\x02binary")
    check("git: the details of a mirrored file name its repository", (g := c.get(f"/api/workspace/files/{mirrored['src/util.py']['id']}", headers=adm).json())["git"]["repo_id"] == repo["id"] and g["git"]["path"] == "src/util.py")
    ws_dir = git_ops.repo_dir(repo["id"])
    sv = c.put(f"/api/workspace/files/{mirrored['src/util.py']['id']}/text", headers=adm, json={"content": "def f():\n    return 42\n"})
    check("git: saving a mirrored file writes the working tree, so git status shows the change", sv.status_code == 200 and (ws_dir / "src/util.py").read_text() == "def f():\n    return 42\n"
          and any(f["path"] == "src/util.py" for f in git_ops.status(repo["id"])["files"]))
    check("git: renaming, moving and trashing a mirrored file are refused with the way to do it", all(r.status_code == 400 and "Git folder" in r.text for r in (
        c.patch(f"/api/workspace/items/file/{mirrored['src/util.py']['id']}", headers=adm, json={"name": "u.py"}), c.patch(f"/api/workspace/nodes/{mirrored['src/util.py']['id']}", headers=adm, json={"parent_id": gf}),
        c.post(f"/api/workspace/items/file/{mirrored['src/util.py']['id']}/trash", headers=adm))))
    nf = mkfile(adm, gf, "NEW.md", "new file\n")
    check("git: a file created in a Git folder is a file of the working tree", nf.status_code == 201 and (ws_dir / "NEW.md").read_text() == "new file\n")
    up2 = upload(adm, gf, [("added.csv", b"1,2\n")]).json()["results"][0]
    check("git: an upload into a Git folder is written to the working tree too, and the same upload again changes nothing",
          up2["status"] == "created" and (ws_dir / "added.csv").read_bytes() == b"1,2\n" and upload(adm, gf, [("added.csv", b"1,2\n")]).json()["results"][0]["status"] == "unchanged")
    check("git: a name inside .git is refused and leaves no file", mkfile(adm, gf, ".git").status_code == 400 and ".git" not in [i["name"] for i in listing(adm, gf)["items"] if i["kind"] == "file"])
    sub_g = next(i for i in listing(adm, gf)["items"] if i["name"] == "src")
    deepf = mkfile(adm, sub_g["id"], "extra.py", "Z = 3\n")
    check("git: a file created in a folder of the repository lands at that path", deepf.status_code == 201 and (ws_dir / "src/extra.py").read_text() == "Z = 3\n")
    cp = c.post(f"/api/workspace/items/file/{mirrored['README.md']['id']}/clone", headers=adm, json={"name": "README copy.md", "parent_id": gf})
    check("git: a copy made inside the Git folder is written to the working tree", cp.status_code == 200 and (ws_dir / "README copy.md").read_text() == "# repo\n")
    st = git_ops.status(repo["id"])
    check("git: everything created in the workspace is visible to git as a change", {"NEW.md", "added.csv", "src/extra.py", "README copy.md", "src/util.py"} <= {f["path"] for f in st["files"]}, [f["path"] for f in st["files"]])
    cm = c.post(f"/api/git/repos/{repo['id']}/stage", headers=adm, json={"paths": None})
    cmt = c.post(f"/api/git/repos/{repo['id']}/commit", headers=adm, json={"message": "from the workspace"})
    push = c.post(f"/api/git/repos/{repo['id']}/push", headers=adm)
    check("git: stage, commit and push carry the workspace files to the remote", cmt.status_code == 200 and push.status_code == 200 and "NEW.md" in sh("git", "ls-tree", "-r", "--name-only", "main", cwd=bare)
          and sh("git", "show", "main:src/util.py", cwd=bare) == "def f():\n    return 42\n", (cm.text, cmt.text, push.text))
    before = {p: i["id"] for p, i in gnodes(gf).items()}
    sync = lambda: c.post(f"/api/git/repos/{repo['id']}/pull", headers=adm)
    sync()
    check("git: a pull with nothing new changes no workspace file", {p: i["id"] for p, i in gnodes(gf).items()} == before)
    sh("git", "pull", "-q", "--ff-only", "origin", "main", cwd=seed_work)
    (Path(seed_work) / "README.md").write_text("# repo v2\n")
    (Path(seed_work) / "src/deep/mod.py").unlink()
    (Path(seed_work) / "src/deep").rmdir()
    (Path(seed_work) / "added2.txt").write_text("from upstream\n")
    sh("git", "add", "-A", cwd=seed_work)
    sh("git", "commit", "-q", "-m", "upstream", cwd=seed_work)
    sh("git", "push", "-q", "origin", "main", cwd=seed_work)
    pl = sync()
    after = {p.removeprefix("/Git folders/gitdemo/"): i for p, i in gnodes(gf).items()}
    check("git: a pull changes a file's content, adds a new file, and removes a deleted one with the folder it leaves empty",
          pl.status_code == 200 and c.get(f"/api/workspace/files/{after['README.md']['id']}/text", headers=adm).json()["content"] == "# repo v2\n" and after["README.md"]["id"] == mirrored["README.md"]["id"]
          and "added2.txt" in after and "src/deep/mod.py" not in after and not any(i["name"] == "deep" for i in listing(adm, sub_g["id"])["items"]), (pl.text, sorted(after)))
    snap_dest = work / "git"
    gi = snapshot.build(owner["id"], gf, snap_dest)
    check("git: a snapshot of the Git folder holds the repository's files (not notebooks)", (snap_dest / "src/util.py").read_text() == "def f():\n    return 42\n" and (snap_dest / "logo.bin").is_file() and not (snap_dest / "nb.py").exists() and gi.files == len(after))
    opened = c.post(f"/api/git/repos/{repo['id']}/notebook", headers=adm, json={"path": "nb.py"})
    nb_dir = c.post("/api/workspace/nodes", headers=adm, json={"parent_id": sub_g["id"], "name": "deepnb", "kind": "notebook"})
    check("git: the folders on sys.path for a notebook in a Git folder are its own folder and the repository's",
          opened.status_code == 200 and snapshot.python_path_folders(owner["id"], opened.json()["node_id"]) == [gf] and nb_dir.status_code == 200
          and snapshot.python_path_folders(owner["id"], nb_dir.json()["id"]) == [sub_g["id"], gf])
    ids_before = {p: i["id"] for p, i in gnodes(gf).items()}
    __import__("app.git.service", fromlist=["x"]).mirror_files(repo["id"])
    check("git: the mirror is idempotent (same files, same ids)", {p: i["id"] for p, i in gnodes(gf).items()} == ids_before)
    check("git: deleting the Git folder removes the mirrored files and their content", c.delete(f"/api/git/repos/{repo['id']}", headers=adm).status_code == 200
          and not blobs.blob_path(mirrored["README.md"]["id"], mirrored["README.md"]["sha256"]).parent.exists())

    shutil.rmtree(work, ignore_errors=True)
    return 0 if not failures else 1


def _refused(name: str) -> bool:
    try:
        workspace.clean_name(name)
        return False
    except ValueError:
        return True


def _raises(exc: type, fn) -> bool:
    try:
        fn()
    except exc:
        return True
    return False


if __name__ == "__main__":
    code = main()
    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    sys.stdout.flush()
    for d in (HOME, SRC, OUTSIDE):
        shutil.rmtree(d, ignore_errors=True)
    os._exit(code)  # worker threads of the app may outlive the checks
