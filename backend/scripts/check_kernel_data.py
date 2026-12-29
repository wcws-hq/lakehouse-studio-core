# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check of the governed data routes a sandboxed notebook or job uses (app/routers/kernel_data.py) and of the worker's helpers (app/kernel/fsapi.py).

Runs the real app in-process (FastAPI TestClient, sign-in on) against a throwaway LAKEHOUSE_HOME. Exits non-zero when any check fails:

  matrix       owner, an Editor with READ and WRITE VOLUME, an Analyst with READ VOLUME only, an Analyst with no grant and a Viewer on list, read, stat, write, delete and
               mkdir; a missing volume; the answers equal the catalog router's own for the same person (the same 403 and 404)
  paths        `..` anywhere, absolute and foreign paths, `dbfs:`, encoded dots, NUL, backslash and over-long names; nothing is created or read outside the volume
  links        a link to a file and to a folder planted in the volume: never read, listed as its target, written through, created under or followed; a FIFO does not block
  writes       a new file, the same bytes again (nothing changes), different bytes without and with overwrite, a directory in the way, mkdir twice, delete, recursive delete
  caps         one call over 8 MiB is 413, a chunked upload of 20 MiB arrives whole, an incomplete or mismatching one writes nothing, stale uploads are removed, a listing stops at 10,000
  audit        writes and deletes leave a volume event and an audit row that names the person
  credential   the kernel credential works on POST to exactly the listed paths, nowhere else, with no cookie; wrong, expired and tampered ones are 401; a token's scopes still apply
  tables       table() applies grants, a row filter and a column mask, and returns what sql() returns for the same person
  fsapi        dbutils.fs, read_volume, write_volume, open_volume and table() against the real app, and against a stub HTTP server (wire shape, chunking, errors, timeouts)
  worker       fsapi loads by path in a clean interpreter without importing the app, and worker.py wires it in
"""
import atexit
import base64
import hashlib
import http.server
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import uuid
import warnings
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-kerneldata-")
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import pandas as pd  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.auth import middleware, passwords, scopes, store, tokens  # noqa: E402
from app.engines import default_engine_name  # noqa: E402
from app.env import protection  # noqa: E402
from app.kernel import magics, manager  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.stores import catalog as catalog_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
MIB = 1024 * 1024
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


class Person:
    def __init__(self, username: str, role: str | None, owner: dict[str, Any] | None = None) -> None:
        if owner is None:
            role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
            self.principal = settings_store.create_principal("user", username, username, [role_id], [])
        else:
            self.principal = owner
        store.set_hash(self.principal["id"], passwords.hash_password(PASSWORD))
        self.name, self.id = username, self.principal["id"]
        self.client = TestClient(app, raise_server_exceptions=False)
        r = self.client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
        assert r.status_code == 200, r.text

    def call(self, method: str, path: str, **kw: Any) -> Any:
        return self.client.request(method, path, headers=ORIGIN, follow_redirects=False, **kw)

    def sql(self, statement: str) -> Any:
        return self.call("POST", "/api/sql/execute", json={"statement": statement})

    def credential(self) -> dict[str, str]:
        return {"x-lakehouse-kernel": tokens.mint_kernel_credential(self.id)}


# A client with no cookie: what a sandboxed kernel is. It sends the cell's credential and nothing else.
KERNEL = TestClient(app, raise_server_exceptions=False)


def say(r: Any) -> str:
    try:
        return str(r.json().get("detail", r.text))
    except Exception:  # noqa: BLE001 - a body that is not JSON is reported as it is
        return r.text[:200]


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class Calls:
    """The kernel routes as one person's kernel would call them."""

    def __init__(self, person: Person) -> None:
        self.person = person

    def post(self, route: str, **body: Any) -> Any:
        return KERNEL.post(f"/api/kernel/{route}", headers=self.person.credential(), json=body)

    def write(self, path: str, data: bytes, **extra: Any) -> Any:
        return self.post("volumes/write", path=path, data=b64(data), **extra)

    def read(self, path: str) -> bytes:
        r = self.post("volumes/read", path=path)
        assert r.status_code == 200, r.text
        return base64.b64decode(r.json()["data"])


def api_post(person: Person) -> Any:
    """`post(path, payload, timeout)` of the worker, answered by the app in-process: raises RuntimeError carrying the status like worker._post_json."""
    def post(path: str, payload: dict, timeout: float) -> dict:
        r = KERNEL.post(path, headers=person.credential(), json=payload)
        if r.status_code >= 400:
            error = RuntimeError(say(r))
            error.status = r.status_code
            raise error
        return r.json()
    return post


def load_fsapi() -> Any:
    spec = importlib.util.spec_from_file_location("lakehouse_fsapi_check", BACKEND / "app" / "kernel" / "fsapi.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Alarm:
    """A check that would hang (a FIFO read) fails after `seconds` instead of stalling the run."""

    def __init__(self, seconds: int) -> None:
        self.seconds = seconds

    def __enter__(self) -> None:
        def hung(*_: Any) -> None:
            raise TimeoutError("hung")
        signal.signal(signal.SIGALRM, hung)
        signal.alarm(self.seconds)

    def __exit__(self, *_: Any) -> None:
        signal.alarm(0)


def tree(*roots: Path) -> list[str]:
    return sorted(str(p) for r in roots for p in r.rglob("*"))


def main() -> int:
    limits.save({"enabled": False})
    owner_row = settings_store.owner()
    owner = Person(owner_row["username"], None, owner_row)
    eng = Person("eng@example.com", "Editor")
    reader = Person("reader@example.com", "Analyst")
    nobody = Person("nobody@example.com", "Analyst")
    viewer = Person("viewer@example.com", "Viewer")
    cat = owner.sql("select current_database()").json()["rows"][0][0]
    SC, T = f"{cat}.sales", f"{cat}.sales.orders"
    P = f"/Volumes/{cat}/sales/docs"
    for statement in (f"create schema {SC}",
                      f"create table {T} as select 1 id, 'a' cust, 'a@example.com' email union all select 2, 'b', 'b@example.com'"):
        assert owner.sql(statement).status_code == 200, statement
    assert owner.call("POST", "/api/catalog/volumes", json={"catalog": cat, "schema_name": "sales", "name": "docs"}).status_code == 200
    root = catalog_store.volume_dir(default_engine_name(), cat, "sales", "docs")
    outside = Path(HOME) / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("top secret")
    assert owner.call("POST", f"/api/catalog/volumes/{cat}/sales/docs/files", files=[("files", ("a.txt", b"hello", "text/plain"))]).status_code == 200

    def grant(fqn: str, who: Person, *privileges: str) -> None:
        r = owner.call("POST", "/api/catalog/grants", json={"fqn": fqn, "principals": [who.name], "privileges": list(privileges)})
        assert r.status_code == 200, r.text

    for person in (eng, reader, nobody):
        grant(cat, person, "USE CATALOG")
        grant(SC, person, "USE SCHEMA")
    grant(f"{SC}.docs", eng, "READ VOLUME", "WRITE VOLUME")
    grant(f"{SC}.docs", reader, "READ VOLUME")
    grant(T, eng, "SELECT")
    grant(T, reader, "SELECT")
    people = {"owner": owner, "eng": eng, "reader": reader, "nobody": nobody, "viewer": viewer}
    K = {k: Calls(v) for k, v in people.items()}
    e = K["eng"]

    # ----------------------------------------------------------------------------------------------------- matrix
    reads = [("volumes/list", {"path": P}), ("volumes/stat", {"path": f"{P}/a.txt"}), ("volumes/read", {"path": f"{P}/a.txt"})]
    allowed = {"owner": 200, "eng": 200, "reader": 200, "nobody": 403, "viewer": 403}
    for who, expected in allowed.items():
        got = [K[who].post(route, **body).status_code for route, body in reads]
        check(f"matrix: {who} gets {expected} from list, stat and read", got == [expected] * 3, str(got))
    r = K["reader"].write(f"{P}/denied.txt", b"x")
    check("matrix: READ VOLUME does not write, and the answer names WRITE VOLUME", r.status_code == 403 and "WRITE VOLUME" in say(r), say(r))
    r = K["nobody"].post("volumes/list", path=P)
    check("matrix: no grant at all is 403 and says READ VOLUME", r.status_code == 403 and "READ VOLUME" in say(r), say(r))
    for who in ("reader", "nobody", "viewer"):
        results = [K[who].write(f"{P}/denied.txt", b"x").status_code, K[who].post("volumes/mkdir", path=f"{P}/denied").status_code,
                   K[who].post("volumes/delete", path=f"{P}/a.txt").status_code]
        check(f"matrix: {who} cannot write, mkdir or delete", results == [403] * 3, str(results))
    check("matrix: nothing the refused callers sent exists", not (root / "denied.txt").exists() and not (root / "denied").exists() and (root / "a.txt").exists())
    check("matrix: a Viewer is stopped by the role gate even for a read (a kernel is only ever an Editor's)", "read-only" in say(K["viewer"].post("volumes/list", path=P)))
    for who in ("owner", "eng"):
        r = K[who].write(f"{P}/by_{who}.txt", who.encode())
        check(f"matrix: {who} writes", r.status_code == 200 and r.json()["changed"] is True, r.text)
    mirror = {"existing": (P, f"/api/catalog/volumes/{cat}/sales/docs/files"), "missing": (f"/Volumes/{cat}/sales/nope", f"/api/catalog/volumes/{cat}/sales/nope/files")}
    for who in ("owner", "eng", "reader", "nobody"):
        for label, (kernel_path, route) in mirror.items():
            theirs = people[who].call("GET", route).status_code
            ours = K[who].post("volumes/list", path=kernel_path).status_code
            check(f"matrix: {who} on the {label} volume gets the catalog route's answer ({theirs})", ours == theirs, f"{ours} != {theirs}")
    r = K["owner"].post("volumes/list", path=f"/Volumes/{cat}/sales/nope")
    check("matrix: a volume that is not there is a 404 that says so", r.status_code == 404 and "does not exist" in say(r), say(r))

    # ----------------------------------------------------------------------------------------------------- paths
    before = tree(root.parent, outside)
    bad = {
        "dot-dot in the middle": f"{P}/a/../b.txt", "dot-dot out of the volume": f"{P}/../../../etc/passwd", "dot-dot at the end": f"{P}/a/..",
        "dot-dot as the volume": f"/Volumes/{cat}/sales/../docs/a.txt", "dot-dot as the catalog": "/Volumes/../sales/docs/a.txt",
        "absolute path": "/etc/passwd", "relative path": f"Volumes/{cat}/sales/docs/a.txt", "the platform's own directory": str(root / "a.txt"),
        "no volume": f"/Volumes/{cat}/sales", "backslash": f"{P}/a\\..\\b", "NUL byte": f"{P}/a\x00b", "control character": f"{P}/a\nb", "long name": f"{P}/{'x' * 300}",
        "empty": "",
    }
    for label, path in bad.items():
        codes = {route: e.post(route, path=path).status_code for route in ("volumes/list", "volumes/read", "volumes/stat", "volumes/mkdir", "volumes/delete")}
        codes["write"] = e.write(path, b"escape").status_code
        check(f"paths: {label} is refused by every route", all(c in (400, 422) for c in codes.values()), str(codes))
    check("paths: nothing was created inside or outside the volume", tree(root.parent, outside) == before)
    check("paths: the file outside the volume is untouched", (outside / "secret.txt").read_text() == "top secret")
    r = e.write(f"{P}//sub///b.txt", b"slashes")
    check("paths: doubled slashes collapse inside the volume", r.status_code == 200 and (root / "sub" / "b.txt").read_bytes() == b"slashes", r.text)
    r = e.write(f"{P}/./c.txt", b"dot")
    check("paths: a single dot is the folder itself", r.status_code == 200 and (root / "c.txt").read_bytes() == b"dot", r.text)
    r = e.write(f"{P}/%2e%2e/enc.txt", b"literal")
    check("paths: an encoded dot-dot is a plain folder name, not a traversal", r.status_code == 200 and (root / "%2e%2e" / "enc.txt").exists() and not (root.parent / "enc.txt").exists(), r.text)
    r = e.post("volumes/read", path="/etc/passwd")
    check("paths: a path that is not under /Volumes is refused with the expected form", r.status_code == 400 and "/Volumes/<catalog>/<schema>/<volume>" in say(r), say(r))
    check("paths: dbfs:/Volumes works", e.post("volumes/stat", path=f"dbfs:{P}/a.txt").json()["size"] == 5)
    check("paths: stat gives size, modified time and kind", {"size", "modified_ms", "is_dir"} <= set(e.post("volumes/stat", path=f"{P}/a.txt").json()))
    check("paths: stat of the volume root is a folder", e.post("volumes/stat", path=P).json()["is_dir"] is True)
    listing = e.post("volumes/list", path=P).json()
    check("paths: list shows folders first, then files by name, with sizes", [x["name"] for x in listing["entries"]][:2] == ["%2e%2e", "sub"] and not listing["truncated"], str(listing)[:300])

    # ----------------------------------------------------------------------------------------------------- links
    (root / "linkdir").symlink_to(outside, target_is_directory=True)
    (root / "linkfile").symlink_to(outside / "secret.txt")
    (root / "inside_link").symlink_to(root / "a.txt")
    results = {
        "read through a file link": e.post("volumes/read", path=f"{P}/linkfile").status_code,
        "read through a link to a file in the volume": e.post("volumes/read", path=f"{P}/inside_link").status_code,
        "stat a link": e.post("volumes/stat", path=f"{P}/linkfile").status_code,
        "read below a folder link": e.post("volumes/read", path=f"{P}/linkdir/secret.txt").status_code,
        "list a folder link": e.post("volumes/list", path=f"{P}/linkdir").status_code,
        "stat below a folder link": e.post("volumes/stat", path=f"{P}/linkdir/secret.txt").status_code,
        "write below a folder link": e.write(f"{P}/linkdir/planted.txt", b"x").status_code,
        "mkdir below a folder link": e.post("volumes/mkdir", path=f"{P}/linkdir/sub").status_code,
        "write onto a file link": e.write(f"{P}/linkfile", b"overwritten", overwrite=True).status_code,
        "write onto a file link, no overwrite": e.write(f"{P}/linkfile", b"overwritten").status_code,
        "delete below a folder link": e.post("volumes/delete", path=f"{P}/linkdir/secret.txt").status_code,
    }
    check("links: every route refuses to follow a link", all(code == 400 for code in results.values()), str(results))
    check("links: nothing outside the volume changed", (outside / "secret.txt").read_text() == "top secret" and sorted(p.name for p in outside.iterdir()) == ["secret.txt"])
    names = {x["name"]: x for x in e.post("volumes/list", path=P).json()["entries"]}
    check("links: a link is listed as a link, with no size and not as a folder", names["linkfile"]["is_link"] and names["linkfile"]["size"] is None and not names["linkdir"]["is_dir"])
    r = e.post("volumes/delete", path=f"{P}/linkdir", recursive=True)
    check("links: deleting a folder link removes the link and leaves what it pointed at", r.status_code == 200 and not (root / "linkdir").is_symlink() and (outside / "secret.txt").exists(), r.text)
    e.post("volumes/delete", path=f"{P}/linkfile")
    e.post("volumes/delete", path=f"{P}/inside_link")
    (root / "sub" / "swap").symlink_to(outside, target_is_directory=True)
    r = e.write(f"{P}/sub/swap/late.txt", b"x")
    check("links: a link planted inside a folder the volume already had is refused too", r.status_code == 400 and not (outside / "late.txt").exists(), say(r))
    (root / "sub" / "swap").unlink()
    os.mkfifo(root / "pipe")
    try:
        with Alarm(20):
            r = e.post("volumes/read", path=f"{P}/pipe")
        check("links: a FIFO in a volume is refused, not waited on", r.status_code == 400 and "not a regular file" in say(r), say(r))
    except TimeoutError:
        check("links: a FIFO in a volume is refused, not waited on", False, "the read hung")
    (root / "pipe").unlink()

    # ----------------------------------------------------------------------------------------------------- writes
    path = f"{P}/data/one.bin"
    first = e.write(path, b"first")
    st = os.stat(root / "data" / "one.bin")
    inode, stamp = st.st_ino, st.st_mtime_ns
    check("writes: a new file creates its folders and says it changed", first.status_code == 200 and first.json() == {"path": path, "size": 5, "committed": True, "changed": True}, first.text)
    again = e.write(path, b"first")
    st = os.stat(root / "data" / "one.bin")
    check("writes: the same bytes again succeed and change nothing (inode and time kept)", again.status_code == 200 and again.json()["changed"] is False and (st.st_ino, st.st_mtime_ns) == (inode, stamp), again.text)
    r = e.write(path, b"second")
    check("writes: different bytes without overwrite are 409 and the file keeps its content", r.status_code == 409 and "overwrite" in say(r) and e.read(path) == b"first", say(r))
    r = e.write(path, b"second", overwrite=True)
    check("writes: with overwrite the content is replaced", r.status_code == 200 and r.json()["changed"] is True and e.read(path) == b"second", r.text)
    check("writes: and asking twice is still a no-op", e.write(path, b"second", overwrite=True).json()["changed"] is False)
    check("writes: an empty file can be written", e.write(f"{P}/data/empty", b"").status_code == 200 and (root / "data" / "empty").stat().st_size == 0)
    r = e.write(f"{P}/data", b"x", overwrite=True)
    check("writes: a folder where the file should go is 409", r.status_code == 409 and "directory" in say(r), say(r))
    r = e.write(f"{P}/data/one.bin/below", b"x")
    check("writes: a file where a folder should go is 409", r.status_code == 409, say(r))
    check("writes: no staging file is left next to the target", not [p for p in (root / "data").iterdir() if p.name.startswith(".kernel-upload-")])
    r = e.write(path, b"!!!", overwrite="yes-please")
    check("writes: a malformed flag is 422, not a write", r.status_code == 422 and e.read(path) == b"second")
    check("writes: invalid base64 is 400", e.post("volumes/write", path=f"{P}/bad", data="not base64!").status_code == 400 and not (root / "bad").exists())
    mk = e.post("volumes/mkdir", path=f"{P}/made/deeper")
    check("writes: mkdir creates parents", mk.status_code == 200 and mk.json()["created"] is True and (root / "made" / "deeper").is_dir(), mk.text)
    check("writes: mkdir twice is fine and says it created nothing", e.post("volumes/mkdir", path=f"{P}/made/deeper").json() == {"path": f"{P}/made/deeper", "created": False})
    check("writes: mkdir over a file is 409", e.post("volumes/mkdir", path=path).status_code == 409)
    e.post("volumes/mkdir", path=f"{P}/made/deeper/x")
    r = e.post("volumes/delete", path=f"{P}/made/deeper")
    check("writes: deleting a folder that has something in it needs recursive", r.status_code == 409 and "recurse" in say(r) and (root / "made" / "deeper" / "x").exists(), say(r))
    check("writes: recursive removes the tree", e.post("volumes/delete", path=f"{P}/made", recursive=True).status_code == 200 and not (root / "made").exists())
    e.post("volumes/mkdir", path=f"{P}/emptydir")
    check("writes: an empty folder deletes without recursive", e.post("volumes/delete", path=f"{P}/emptydir").status_code == 200 and not (root / "emptydir").exists())
    check("writes: deleting what is not there is 404", e.post("volumes/delete", path=f"{P}/made").status_code == 404)
    check("writes: a file deletes", e.post("volumes/delete", path=path).status_code == 200 and not (root / "data" / "one.bin").exists())
    r = e.post("volumes/delete", path=P)
    check("writes: the volume itself is not deleted as a path", r.status_code == 400 and "DROP VOLUME" in say(r) and root.exists(), say(r))
    check("writes: reading a folder or a missing file is refused", e.post("volumes/read", path=f"{P}/data").status_code == 400 and e.post("volumes/read", path=f"{P}/data/none").status_code == 404)

    # ----------------------------------------------------------------------------------------------------- caps
    big = os.urandom(8 * MIB)
    r = e.write(f"{P}/caps/eight.bin", big)
    check("caps: exactly 8 MiB goes in one call", r.status_code == 200 and (root / "caps" / "eight.bin").read_bytes() == big, r.text[:200])
    r = e.write(f"{P}/caps/over.bin", big + b"x")
    check("caps: one byte more in one call is 413 and writes nothing", r.status_code == 413 and not (root / "caps" / "over.bin").exists(), r.text[:200])
    check("caps: a read of more than 8 MiB in one call is refused", e.post("volumes/read", path=f"{P}/caps/eight.bin", length=8 * MIB + 1).status_code == 422)
    r = e.post("volumes/read", path=f"{P}/caps/eight.bin", offset=7 * MIB, length=MIB)
    check("caps: a ranged read returns that range and says it is the end", r.status_code == 200 and base64.b64decode(r.json()["data"]) == big[7 * MIB:] and r.json()["eof"] is True)
    chunks = os.urandom(20 * MIB)
    digest, uid = hashlib.sha256(chunks).hexdigest(), uuid.uuid4().hex
    steps = []
    for o in range(0, len(chunks), 8 * MIB):
        last = o + 8 * MIB >= len(chunks)
        steps.append(e.write(f"{P}/caps/chunked.bin", chunks[o:o + 8 * MIB], upload_id=uid, offset=o, total=len(chunks), commit=last, sha256=digest if last else None))
    check("caps: a 20 MiB file goes in three chunks and arrives whole", [s.status_code for s in steps] == [200] * 3 and (root / "caps" / "chunked.bin").read_bytes() == chunks, str([s.text[:120] for s in steps]))
    check("caps: before the last chunk nothing is committed", steps[0].json()["committed"] is False and steps[2].json()["committed"] is True)
    check("caps: the stage is gone", not [p for p in (root / "caps").iterdir() if p.name.startswith(".kernel-upload-")])
    uid = uuid.uuid4().hex
    e.write(f"{P}/caps/short.bin", b"12345", upload_id=uid, offset=0, total=10, commit=False)
    r = e.write(f"{P}/caps/short.bin", b"67", upload_id=uid, offset=5, total=10, commit=True)
    check("caps: a commit before all bytes arrived is 409 and writes nothing", r.status_code == 409 and "incomplete" in say(r) and not (root / "caps" / "short.bin").exists(), say(r))
    check("caps: ... and cleans up its stage", not [p for p in (root / "caps").iterdir() if p.name.startswith(".kernel-upload-")])
    r = e.write(f"{P}/caps/sum.bin", b"abc", upload_id=uuid.uuid4().hex, offset=0, total=3, commit=True, sha256="0" * 64)
    check("caps: a checksum that does not match is 400 and writes nothing", r.status_code == 400 and "checksum" in say(r) and not (root / "caps" / "sum.bin").exists(), say(r))
    r = e.write(f"{P}/caps/past.bin", b"abcdef", upload_id=uuid.uuid4().hex, offset=0, total=3, commit=False)
    check("caps: a chunk past the announced size is 400", r.status_code == 400, say(r))
    check("caps: a file announced as larger than 64 MiB is refused", e.write(f"{P}/caps/huge.bin", b"x", upload_id=uuid.uuid4().hex, offset=0, total=64 * MIB + 1, commit=False).status_code == 422)
    check("caps: chunk fields without an upload id are refused", e.write(f"{P}/caps/loose.bin", b"x", offset=3).status_code == 422 and e.write(f"{P}/caps/loose.bin", b"x", total=1).status_code == 422)
    r = e.write(f"{P}/caps/badid.bin", b"x", upload_id="../../escape", offset=0, total=1)
    check("caps: an upload id must be 32 hex characters (it names a file)", r.status_code == 422 and not list(root.rglob("*escape*")))
    old = root / "caps" / f".kernel-upload-{uuid.uuid4().hex}"
    old.write_bytes(b"abandoned")
    os.utime(old, (1, 1))
    fresh = root / "caps" / f".kernel-upload-{uuid.uuid4().hex}"
    fresh.write_bytes(b"in progress")
    e.write(f"{P}/caps/sweep.txt", b"x")
    check("caps: the next write in a folder removes an upload abandoned for an hour, and keeps a fresh one", not old.exists() and fresh.exists())
    names_here = [x["name"] for x in e.post("volumes/list", path=f"{P}/caps").json()["entries"]]
    check("caps: staged uploads never show in a listing", not [n for n in names_here if n.startswith(".kernel-upload-")])
    fresh.unlink()
    check("caps: a listing under the cap is not marked truncated", e.post("volumes/list", path=f"{P}/caps").json()["truncated"] is False)
    (root / "many").mkdir()
    for i in range(10_001):
        (root / "many" / f"f{i:05}").touch()
    listed = e.post("volumes/list", path=f"{P}/many").json()
    check("caps: a listing stops at 10,000 entries and says so", len(listed["entries"]) == 10_000 and listed["truncated"] is True)
    shutil.rmtree(root / "many")

    # ----------------------------------------------------------------------------------------------------- audit
    events = catalog_store.events_for(f"{cat}.sales.docs")
    check("audit: an upload by the kernel is a volume event under the person's name", any(v["operation"] == "UPLOAD FILE" and v["actor"] == eng.name and v["detail"] == "data/one.bin" for v in events), str(events[:3]))
    check("audit: and so is a delete", any(v["operation"] == "DELETE FILE" and v["actor"] == eng.name for v in events))
    rows = settings_store.query_audit(None, "volume.file.write", None, 100, 0)
    rows = rows["items"] if isinstance(rows, dict) else rows
    mine = [r for r in rows if r["actor"] == eng.name]
    check("audit: the audit log has the write with who, which volume and that it came from a kernel",
          bool(mine) and all((json.loads(r["details"]) if isinstance(r["details"], str) else r["details"]).get("via") == "kernel" for r in mine) and mine[0]["target_id"] == f"{SC}.docs", str(mine[:1]))
    check("audit: a write that changed nothing leaves no new event", sum(1 for v in events if v["detail"] == "data/one.bin" and v["operation"] == "UPLOAD FILE") == 2)
    rows = settings_store.query_audit(None, "volume.file.delete", None, 100, 0)
    check("audit: a delete is in the audit log", bool(rows["items"] if isinstance(rows, dict) else rows))

    # ----------------------------------------------------------------------------------------------------- credential
    kernel_paths = {"volumes/list", "volumes/read", "volumes/stat", "volumes/write", "volumes/delete", "volumes/mkdir", "tables/read"}
    check("credential: KERNEL_POSTS lists the sql, secrets and run-child paths and exactly these data paths",
          {p for p in middleware.KERNEL_POSTS if p.startswith("/api/kernel/")} == {f"/api/kernel/{p}" for p in kernel_paths}
          and {"/api/sql/execute", "/api/secrets/use", "/api/workspace/notebooks/run-child"} <= middleware.KERNEL_POSTS)
    anon = TestClient(app, raise_server_exceptions=False)
    check("credential: without a credential or a cookie every one is 401", all(anon.post(f"/api/kernel/{p}", json={}).status_code == 401 for p in kernel_paths))
    kh = eng.credential()
    check("credential: with eng's credential and no cookie they all reach the route (never 401)", all(KERNEL.post(f"/api/kernel/{p}", headers=kh, json={}).status_code not in (401, 403) for p in kernel_paths))
    methods = [KERNEL.request(m, "/api/kernel/volumes/list", headers=kh, json={"path": P}).status_code for m in ("GET", "PUT", "PATCH", "DELETE")]
    check("credential: only POST is accepted: GET, PUT, PATCH and DELETE on the same path are 401", methods == [401] * 4, str(methods))
    others = ["/api/catalog/volumes", f"/api/catalog/volumes/{cat}/sales/docs/files", f"/api/catalog/volumes/{cat}/sales/docs/directories", "/api/settings/tokens", "/api/kernel/volumes",
              "/api/kernel/volumes/list/", "/api/kernel/volumes/List", "/api/kernel/volumes/copy", "/api/kernel/tables/write", "/api/sql/cancel", "/api/jobs"]
    got = {p: KERNEL.post(p, headers=kh, json={"path": P}).status_code for p in others}
    check("credential: on any other path it is 401", all(c == 401 for c in got.values()), str(got))
    check("credential: a credential in a bearer header is not one", KERNEL.post("/api/kernel/volumes/list", headers={"Authorization": f"Bearer {kh['x-lakehouse-kernel']}"}, json={"path": P}).status_code == 401)
    check("credential: a wrong credential is 401", all(KERNEL.post(f"/api/kernel/{p}", headers={"x-lakehouse-kernel": "nonsense"}, json={}).status_code == 401 for p in kernel_paths))
    raw = kh["x-lakehouse-kernel"]
    tampered = raw[:-3] + ("AAA" if not raw.endswith("AAA") else "BBB")
    check("credential: a tampered credential is 401", KERNEL.post("/api/kernel/volumes/list", headers={"x-lakehouse-kernel": tampered}, json={"path": P}).status_code == 401)
    kept = manager.RUN_TIMEOUT
    manager.RUN_TIMEOUT = -1000
    try:
        expired = KERNEL.post("/api/kernel/volumes/list", headers=kh, json={"path": P}).status_code
    finally:
        manager.RUN_TIMEOUT = kept
    check("credential: an expired credential is 401", expired == 401, str(expired))
    check("credential: the person is the credential's: nobody's credential gets nobody's 403 on the same route", K["nobody"].post("volumes/list", path=P).status_code == 403)

    # a credential minted for a cell that was started with a token keeps the token's scopes
    def scoped(*granted: str) -> tuple[dict, dict[str, str]]:
        record = settings_store.create_token(eng.id, creator=eng.principal, comment="kernel data " + ",".join(granted), lifetime_days=1, scopes=list(granted))[0]
        with scopes.granted(scopes.make_grant(record["id"], eng.id, list(granted))):
            return record, {"x-lakehouse-kernel": tokens.mint_kernel_credential(eng.id)}

    def call(route: str, headers: dict[str, str], **body: Any) -> Any:
        return KERNEL.post(f"/api/kernel/{route}", headers=headers, json=body)

    rec, reading = scoped("workspace.run", "catalog.read", "sql.read")
    check("scopes: catalog.read lists, stats and reads", [call("volumes/list", reading, path=P).status_code, call("volumes/stat", reading, path=f"{P}/a.txt").status_code,
                                                         call("volumes/read", reading, path=f"{P}/a.txt").status_code] == [200, 200, 200])
    denied = [call("volumes/write", reading, path=f"{P}/scoped.txt", data=b64(b"x")), call("volumes/delete", reading, path=f"{P}/a.txt"), call("volumes/mkdir", reading, path=f"{P}/scoped")]
    check("scopes: without catalog.write a write, delete and mkdir are 403 token_scope", all(r.status_code == 403 and r.json().get("code") == "token_scope" for r in denied), str([r.text[:120] for r in denied]))
    check("scopes: ... and nothing was written", not (root / "scoped.txt").exists() and (root / "a.txt").exists())
    only_run = scoped("workspace.run")[1]
    r = call("volumes/list", only_run, path=P)
    check("scopes: a token without catalog.read cannot list or read volumes, nor read tables without sql.read",
          r.status_code == 403 and r.json().get("code") == "token_scope" and call("tables/read", only_run, name=T).status_code == 403)
    browse_only = scoped("workspace.run", "catalog.read")[1]
    check("scopes: reads through the kernel are POSTs and need sql.read as well as catalog.read (the Read-only preset never reaches them)",
          call("volumes/read", browse_only, path=f"{P}/a.txt").json().get("code") == "token_scope" and call("volumes/list", reading, path=P).status_code == 200)
    writing = scoped("workspace.run", "catalog.write")[1]
    check("scopes: catalog.write writes", call("volumes/write", writing, path=f"{P}/scoped.txt", data=b64(b"ok")).status_code == 200 and (root / "scoped.txt").read_bytes() == b"ok")
    r = call("tables/read", reading, name=T, limit=1)
    check("scopes: sql.read reads tables", r.status_code == 200, r.text[:200])
    eng.call("DELETE", f"/api/settings/tokens/{rec['id']}")
    check("scopes: a revoked token stops its kernel's credential", call("volumes/list", reading, path=P).status_code == 401)
    e.post("volumes/delete", path=f"{P}/scoped.txt")

    # ----------------------------------------------------------------------------------------------------- environments
    def allowed_when_read_only(route: str) -> bool:
        return any(p.match(f"/api/kernel/{route}") for p in protection.READ_ONLY_ALLOWED)

    check("environments: a read-only environment still serves reads", all(allowed_when_read_only(r_) for r_ in ("volumes/list", "volumes/read", "volumes/stat", "tables/read")))
    check("environments: ... and refuses writes, deletes and mkdirs", not any(allowed_when_read_only(r_) for r_ in ("volumes/write", "volumes/delete", "volumes/mkdir")))

    # ----------------------------------------------------------------------------------------------------- tables
    cond = {"mode": "apply_to", "users": [eng.name], "groups": [], "roles": [], "admins_exempt": True}
    for route, body in (("column-masks", {"name": "kd mask email", "fqn": T, "column": "email", "mask": {"kind": "redact", "text": "MASKED"}, "condition": cond}),
                        ("row-filters", {"name": "kd only a", "fqn": T, "predicate": "cust = 'a'", "condition": cond})):
        r = owner.call("POST", f"/api/policies/data/{route}", json=body)
        assert r.status_code == 201, r.text
    r = K["eng"].post("tables/read", name=T)
    body = r.json() if r.status_code == 200 else {}
    check("tables: a person with a row filter and a mask gets the filtered, masked rows", r.status_code == 200 and body["rows"] == [[1, "a", "MASKED"]] and [c["name"] for c in body["columns"]] == ["id", "cust", "email"], r.text[:300])
    same = eng.sql(f"select * from {T}").json()
    check("tables: ... exactly what sql() returns for them", body.get("rows") == same["rows"] and body.get("columns") == same["columns"])
    check("tables: the owner is exempt and sees both rows unmasked", K["owner"].post("tables/read", name=T).json()["rows"] == [[1, "a", "a@example.com"], [2, "b", "b@example.com"]])
    check("tables: a person with SELECT and no policy sees everything", K["reader"].post("tables/read", name=T).json()["row_count"] == 2)
    r = K["nobody"].post("tables/read", name=T)
    check("tables: no SELECT is 403 with the usual reason", r.status_code == 403 and "SELECT" in say(r), say(r))
    check("tables: columns and limit apply", K["owner"].post("tables/read", name=T, columns=["id"], limit=1).json()["rows"] == [[1]] and K["owner"].post("tables/read", name=T, limit=1).json()["truncated"] is True)
    check("tables: a table that is not there is a 400 from the engine", K["owner"].post("tables/read", name=f"{SC}.missing").status_code == 400)
    for label, request in (("limit 0", {"name": T, "limit": 0}), ("limit above 100,000", {"name": T, "limit": 100_001}), ("no name", {"name": ""}), ("four parts", {"name": "a.b.c.d"}),
                           ("empty part", {"name": f"{SC}."}), ("control character", {"name": f"{SC}.o\nrders"}), ("no columns named", {"name": T, "columns": []}),
                           ("empty column", {"name": T, "columns": [""]})):
        check(f"tables: {label} is refused", K["owner"].post("tables/read", **request).status_code in (400, 422), label)
    r = K["owner"].post("tables/read", name=f"{SC}.orders; drop table {T}")
    check("tables: a name with SQL in it is only a name", r.status_code in (400, 404) and K["owner"].post("tables/read", name=T).status_code == 200, say(r))
    r = K["owner"].post("tables/read", name=T, columns=['id" from x --'])
    check("tables: a column name is quoted, never run", r.status_code == 400 and K["owner"].post("tables/read", name=T).status_code == 200, say(r))
    hist = owner.call("GET", "/api/history")
    check("tables: the read is in query history like any statement", hist.status_code == 200 and "Notebook table()" in hist.text, hist.text[:200])

    # ----------------------------------------------------------------------------------------------------- fsapi against the app
    fsapi = load_fsapi()
    fsapi.configure(api_post(eng))
    fs = fsapi.fs
    D = f"{P}/fs"
    check("fsapi: mkdirs returns True and is repeatable", fs.mkdirs(D) is True and fs.mkdirs(D) is True and (root / "fs").is_dir())
    check("fsapi: put writes text and returns True", fs.put(f"{D}/hello.txt", "Hello, volumes", False) is True and (root / "fs" / "hello.txt").read_text() == "Hello, volumes")
    check("fsapi: put of the same text again is fine", fs.put(f"{D}/hello.txt", "Hello, volumes") is True)
    try:
        fs.put(f"{D}/hello.txt", "different")
        check("fsapi: put of different text without overwrite raises FileExistsError", False)
    except FileExistsError as err:
        check("fsapi: put of different text without overwrite raises FileExistsError with the API's sentence", "overwrite" in str(err), str(err))
    check("fsapi: put with overwrite replaces", fs.put(f"{D}/hello.txt", "different", True) is True and fs.head(f"{D}/hello.txt") == "different")
    infos = fs.ls(D)
    check("fsapi: ls gives FileInfo with dbfs: path, name, size and modificationTime in ms", len(infos) == 1 and infos[0].path == f"dbfs:{D}/hello.txt" and infos[0].name == "hello.txt"
          and infos[0].size == 9 and infos[0].modificationTime > 10**12, str(infos))
    fs.mkdirs(f"{D}/sub")
    check("fsapi: a folder is listed with a trailing slash and size 0", [(i.name, i.size) for i in fs.ls(D)] == [("sub/", 0), ("hello.txt", 9)], str(fs.ls(D)))
    check("fsapi: ls of a file lists the file", [i.name for i in fs.ls(f"{D}/hello.txt")] == ["hello.txt"])
    check("fsapi: head returns the first bytes", fs.head(f"{D}/hello.txt", 4) == "diff")
    check("fsapi: cp file to a new name", fs.cp(f"{D}/hello.txt", f"{D}/copy.txt") is True and (root / "fs" / "copy.txt").read_text() == "different")
    check("fsapi: cp replaces an existing file as Databricks does", fs.cp(f"{D}/hello.txt", f"{D}/copy.txt") is True)
    check("fsapi: cp into a folder keeps the name", fs.cp(f"{D}/hello.txt", f"{D}/sub/") is True and (root / "fs" / "sub" / "hello.txt").exists())
    try:
        fs.cp(D, f"{P}/fs_copy")
        check("fsapi: cp of a folder without recurse raises and says recurse=True", False)
    except ValueError as err:
        check("fsapi: cp of a folder without recurse raises and says recurse=True", "recurse" in str(err), str(err))
    check("fsapi: cp of a folder with recurse copies the tree", fs.cp(D, f"{P}/fs_copy", True) is True and (root / "fs_copy" / "sub" / "hello.txt").read_text() == "different")
    scratch = Path(tempfile.mkdtemp(prefix="lh-scratch-"))
    check("fsapi: cp from a volume to a local folder", fs.cp(f"{D}/hello.txt", f"file:{scratch}/out/hello.txt") is True and (scratch / "out" / "hello.txt").read_text() == "different")
    (scratch / "up.txt").write_text("from scratch")
    check("fsapi: cp from a local file to a volume", fs.cp(f"file:{scratch}/up.txt", f"{D}/up.txt") is True and (root / "fs" / "up.txt").read_text() == "from scratch")
    check("fsapi: cp of a plain local path works the same", fs.cp(str(scratch / "up.txt"), f"{D}/up2.txt") is True and (root / "fs" / "up2.txt").exists())
    check("fsapi: mv moves a file (copy then delete)", fs.mv(f"{D}/up2.txt", f"{D}/sub/") is True and not (root / "fs" / "up2.txt").exists() and (root / "fs" / "sub" / "up2.txt").exists())
    check("fsapi: mv of a file onto itself keeps it", fs.mv(f"{D}/up.txt", f"{D}/up.txt") is True and (root / "fs" / "up.txt").exists())
    try:
        fs.mv(D, f"{D}/sub/inside", True)
        check("fsapi: mv of a folder into itself raises and deletes nothing", False)
    except ValueError:
        check("fsapi: mv of a folder into itself raises and deletes nothing", (root / "fs" / "hello.txt").exists())
    check("fsapi: mv of a folder with recurse", fs.mv(f"{P}/fs_copy", f"{P}/fs_moved", True) is True and not (root / "fs_copy").exists() and (root / "fs_moved" / "sub" / "hello.txt").exists())
    try:
        fs.rm(f"{P}/fs_moved")
        check("fsapi: rm of a folder with content and no recurse raises with the API's sentence", False)
    except FileExistsError as err:
        check("fsapi: rm of a folder with content and no recurse raises with the API's sentence", "recurse" in str(err), str(err))
    check("fsapi: rm with recurse removes it", fs.rm(f"{P}/fs_moved", True) is True and not (root / "fs_moved").exists())
    check("fsapi: rm of a file", fs.rm(f"{D}/copy.txt") is True and not (root / "fs" / "copy.txt").exists())
    check("fsapi: rm of a path that is not there is False, not an error", fs.rm(f"{D}/copy.txt") is False)
    for label, call_ in (("ls", lambda: fs.ls(f"{P}/none")), ("head", lambda: fs.head(f"{P}/none.txt")), ("cp", lambda: fs.cp(f"{P}/none", f"{D}/x"))):
        try:
            call_()
            check(f"fsapi: {label} of a missing path raises FileNotFoundError", False)
        except FileNotFoundError:
            check(f"fsapi: {label} of a missing path raises FileNotFoundError", True)
    for text, call_ in (("a local path", lambda: fs.ls("/tmp")), ("a bare name", lambda: fs.rm("x.txt")), ("a dbfs path", lambda: fs.mkdirs("dbfs:/tmp/x"))):
        try:
            call_()
            check(f"fsapi: {text} is not a volume path and the error says what is", False)
        except ValueError as err:
            check(f"fsapi: {text} is not a volume path and the error says what is", "/Volumes/<catalog>/<schema>/<volume>" in str(err), str(err))
    fsapi.configure(api_post(reader))
    try:
        fs.put(f"{D}/reader.txt", "no")
        check("fsapi: a person with READ VOLUME only gets PermissionError on put, with WRITE VOLUME in it", False)
    except PermissionError as err:
        check("fsapi: a person with READ VOLUME only gets PermissionError on put, with WRITE VOLUME in it", "WRITE VOLUME" in str(err), str(err))
    check("fsapi: ... and can still read", fs.head(f"{D}/hello.txt") == "different" and bool(fs.ls(D)))
    fsapi.configure(api_post(eng))
    for name_ in ("mount", "mounts", "unmount", "refreshMounts", "updateMount"):
        try:
            getattr(fs, name_)
            check(f"fsapi: dbutils.fs.{name_} says there are no mounts", False)
        except NotImplementedError as err:
            check(f"fsapi: dbutils.fs.{name_} says there are no mounts and where to go", "volumes" in str(err), str(err))
    check("fsapi: dbutils.fs.help lists the commands", bool(fs.help) and (fs.help("cp") is None))

    data = os.urandom(20 * MIB)
    fsapi.write_volume(f"{D}/big.bin", data)
    st = os.stat(root / "fs" / "big.bin")
    check("fsapi: write_volume of 20 MiB arrives whole and read_volume returns it", (root / "fs" / "big.bin").read_bytes() == data and fsapi.read_volume(f"{D}/big.bin") == data)
    fsapi.write_volume(f"{D}/big.bin", data)
    check("fsapi: writing the same 20 MiB again changes nothing", os.stat(root / "fs" / "big.bin").st_ino == st.st_ino and os.stat(root / "fs" / "big.bin").st_mtime_ns == st.st_mtime_ns)
    try:
        fsapi.write_volume(f"{D}/big.bin", data[:-1])
        check("fsapi: write_volume of different bytes without overwrite raises FileExistsError", False)
    except FileExistsError:
        check("fsapi: write_volume of different bytes without overwrite raises FileExistsError", (root / "fs" / "big.bin").read_bytes() == data)
    fsapi.write_volume(f"{D}/big.bin", data[:-1], overwrite=True)
    check("fsapi: ... and overwrite=True replaces it", (root / "fs" / "big.bin").stat().st_size == len(data) - 1)
    for label, call_ in (("text", lambda: fsapi.write_volume(f"{D}/t.txt", "text")), ("65 MiB", lambda: fsapi.write_volume(f"{D}/h.bin", b"x" * (64 * MIB + 1)))):
        try:
            call_()
            check(f"fsapi: write_volume of {label} raises before sending", False)
        except (TypeError, ValueError):
            check(f"fsapi: write_volume of {label} raises before sending", not (root / "fs" / "t.txt").exists() and not (root / "fs" / "h.bin").exists())
    with open(root / "fs" / "sparse.bin", "wb") as f:
        f.truncate(64 * MIB + 1)
    try:
        fsapi.read_volume(f"{D}/sparse.bin")
        check("fsapi: read_volume of a file over 64 MiB raises and points at sql() and table()", False)
    except ValueError as err:
        check("fsapi: read_volume of a file over 64 MiB raises and points at sql() and table()", "sql()" in str(err) and "table()" in str(err), str(err))
    (root / "fs" / "sparse.bin").unlink()
    with fsapi.open_volume(f"{D}/pd.csv", "w") as f:
        f.write("a,b\n1,2\n3,4\n")
    check("fsapi: open_volume 'w' writes on close", (root / "fs" / "pd.csv").read_text() == "a,b\n1,2\n3,4\n")
    frame = pd.read_csv(fsapi.open_volume(f"{D}/pd.csv"))
    check("fsapi: pd.read_csv(open_volume(path)) reads it", frame.to_dict("list") == {"a": [1, 3], "b": [2, 4]})
    frame.to_parquet(fsapi.open_volume(f"{D}/pd.parquet", "wb"))
    check("fsapi: df.to_parquet(open_volume(path, 'wb')) writes a file pandas reads back",
          pd.read_parquet(root / "fs" / "pd.parquet").to_dict("list") == frame.to_dict("list") and pd.read_parquet(fsapi.open_volume(f"{D}/pd.parquet", "rb")).equals(frame))
    try:
        with fsapi.open_volume(f"{D}/aborted.txt", "w") as f:
            f.write("half")
            raise KeyError("boom")
    except KeyError:
        pass
    check("fsapi: an exception inside the with block sends nothing", not (root / "fs" / "aborted.txt").exists())
    with fsapi.open_volume(f"{D}/pd.csv", "a") as f:
        f.write("5,6\n")
    check("fsapi: open_volume 'a' appends", (root / "fs" / "pd.csv").read_text() == "a,b\n1,2\n3,4\n5,6\n")
    try:
        with fsapi.open_volume(f"{D}/pd.csv", "x") as f:
            f.write("other")
        check("fsapi: open_volume 'x' on an existing file raises", False)
    except FileExistsError:
        check("fsapi: open_volume 'x' on an existing file raises and keeps the file", (root / "fs" / "pd.csv").read_text().endswith("5,6\n"))
    check("fsapi: open_volume 'rb' gives bytes", fsapi.open_volume(f"{D}/hello.txt", "rb").read() == b"different")
    try:
        fsapi.open_volume(f"{D}/pd.csv", "r+")
        check("fsapi: an unsupported open mode raises", False)
    except ValueError:
        check("fsapi: an unsupported open mode raises", True)
    try:
        fsapi.open_volume(f"{D}/missing.csv")
        check("fsapi: open_volume of a missing file raises FileNotFoundError", False)
    except FileNotFoundError:
        check("fsapi: open_volume of a missing file raises FileNotFoundError", True)
    v = fsapi.volumes
    v.write(f"{D}/v.txt", b"via volumes")
    check("fsapi: the volumes helper reads, writes and tests for a file", v.read(f"{D}/v.txt") == b"via volumes" and v.exists(f"{D}/v.txt") and not v.exists(f"{D}/nothing"))
    df = fsapi.table(T)
    check("fsapi: table() returns a DataFrame with the person's mask and filter", df.to_dict("list") == {"id": [1], "cust": ["a"], "email": ["MASKED"]} and df.attrs["truncated"] is False, str(df))
    check("fsapi: table() takes columns and a limit", list(fsapi.table(T, 1, ["id"]).columns) == ["id"])
    fsapi.configure(api_post(nobody))
    try:
        fsapi.table(T)
        check("fsapi: table() without SELECT raises PermissionError", False)
    except PermissionError as err:
        check("fsapi: table() without SELECT raises PermissionError", "SELECT" in str(err), str(err))
    fsapi.configure(api_post(eng))
    try:
        open(f"{P}/a.txt")
        check("fsapi: open('/Volumes/...') fails as Python does", False)
    except OSError as err:
        hint = fsapi.hint(err)
        check("fsapi: open('/Volumes/...') fails as Python does, and the cell's error gets a sentence that names open_volume and read_volume",
              isinstance(err, FileNotFoundError) and hint is not None and "open_volume" in hint and "read_volume" in hint, str(hint))
    try:
        pd.read_csv(f"{P}/a.txt")
    except OSError as err:
        check("fsapi: pd.read_csv('/Volumes/...') gets the same sentence", fsapi.hint(err) is not None, str(err))
    try:
        os.listdir(P)
    except OSError as err:
        check("fsapi: os.listdir('/Volumes/...') gets it too", fsapi.hint(err) is not None, str(err))
    try:
        fsapi.read_volume(f"{P}/none.txt")
    except FileNotFoundError as err:
        check("fsapi: the helpers' own errors do not get the hint (it would mislead)", fsapi.hint(err) is None)
    check("fsapi: an unrelated OSError or a non-OSError gets no hint", fsapi.hint(FileNotFoundError(2, "No such file", "/tmp/x")) is None and fsapi.hint(ValueError("/Volumes/")) is None)
    try:
        load_fsapi().read_volume(f"{P}/a.txt")
        check("fsapi: a helper that was never connected says so", False)
    except RuntimeError as err:
        check("fsapi: a helper that was never connected says so", "not connected" in str(err))

    # ----------------------------------------------------------------------------------------------------- fsapi against a stub HTTP server
    seen: list[dict] = []
    script: dict[str, Any] = {}

    class Stub(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server's name
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            seen.append({"path": self.path, "body": body, "credential": self.headers.get("x-lakehouse-kernel")})
            answer = script.get(self.path, (500, {"detail": "unscripted"}))
            status, content = answer(body) if callable(answer) else answer
            payload = json.dumps(content).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_: Any) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    timeouts: list[float] = []

    def wire(path: str, payload: dict, timeout: float) -> dict:
        """worker._post_json without the unix socket: the same headers and error shape."""
        timeouts.append(timeout)
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(payload).encode(),
                                     headers={"content-type": "application/json", "x-lakehouse-kernel": "cell-credential"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as exc:
            error = RuntimeError(str(json.loads(exc.read() or b"{}").get("detail", exc.reason)))
            error.status = exc.code
            raise error from None
        except urllib.error.URLError as exc:
            raise RuntimeError(f"cannot reach the API: {exc.reason}") from None

    stub = load_fsapi()
    stub.configure(wire)
    for status, exception in ((404, FileNotFoundError), (403, PermissionError), (409, FileExistsError), (400, ValueError), (413, ValueError), (500, RuntimeError), (429, RuntimeError)):
        script["/api/kernel/volumes/stat"] = (status, {"detail": f"sentence {status}"})
        try:
            stub._call("/api/kernel/volumes/stat", {"path": "p"}, 5)
            check(f"stub: HTTP {status} raises {exception.__name__}", False)
        except Exception as err:  # noqa: BLE001 - the exact type is what is checked
            check(f"stub: HTTP {status} raises {exception.__name__} carrying the API's sentence", type(err) is exception and str(err) == f"sentence {status}", f"{type(err).__name__}: {err}")
    server.shutdown()
    server.server_close()
    try:
        stub._call("/api/kernel/volumes/stat", {"path": "p"}, 2)
        check("stub: a server that is not there raises RuntimeError with the reason", False)
    except RuntimeError as err:
        check("stub: a server that is not there raises RuntimeError with the reason", "cannot reach" in str(err), str(err))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    seen.clear()
    payload = os.urandom(20 * MIB + 7)
    script["/api/kernel/volumes/write"] = (200, {"path": "x", "size": 0, "committed": True, "changed": True})
    stub.write_volume(f"{P}/stub.bin", payload)
    sent = [s["body"] for s in seen]
    check("stub: a 20 MiB write is three requests with one upload id, rising offsets and one commit", len(sent) == 3 and len({s["upload_id"] for s in sent}) == 1 and [s["offset"] for s in sent] == [0, 8 * MIB, 16 * MIB]
          and [s["commit"] for s in sent] == [False, False, True] and all(s["total"] == len(payload) for s in sent), str([{k: v for k, v in s.items() if k != "data"} for s in sent]))
    check("stub: the chunks are the data in order, only the last carries the checksum, none is over 8 MiB",
          b"".join(base64.b64decode(s["data"]) for s in sent) == payload and [("sha256" in s) for s in sent] == [False, False, True] and sent[2]["sha256"] == hashlib.sha256(payload).hexdigest()
          and all(len(base64.b64decode(s["data"])) <= 8 * MIB for s in sent))
    check("stub: every request carries the cell's credential and nothing is retried", all(s["credential"] == "cell-credential" for s in seen) and len(seen) == 3)
    seen.clear()
    stub.write_volume(f"{P}/small.bin", b"abc", overwrite=True)
    check("stub: a small write is one request without upload fields", len(seen) == 1 and set(seen[0]["body"]) == {"path", "data", "overwrite"} and seen[0]["body"]["overwrite"] is True)
    seen.clear()
    script["/api/kernel/volumes/write"] = lambda body: (409, {"detail": "already exists"}) if body.get("offset", 0) >= 8 * MIB else (200, {"committed": False})
    try:
        stub.write_volume(f"{P}/stub2.bin", payload)
        check("stub: a chunk refused part-way stops the upload at once", False)
    except FileExistsError:
        check("stub: a chunk refused part-way stops the upload at once", len(seen) == 2)
    blob = os.urandom(19 * MIB)

    def served(body: dict) -> tuple[int, dict]:
        part = blob[body["offset"]:body["offset"] + body["length"]]
        return 200, {"path": body["path"], "size": len(blob), "offset": body["offset"], "data": b64(part), "eof": body["offset"] + len(part) >= len(blob)}

    script["/api/kernel/volumes/read"] = served
    seen.clear()
    got = stub.read_volume(f"{P}/blob")
    check("stub: a 19 MiB read is three ranged requests of at most 8 MiB and returns the bytes", got == blob and [s["body"]["offset"] for s in seen] == [0, 8 * MIB, 16 * MIB]
          and all(s["body"]["length"] <= 8 * MIB for s in seen))
    script["/api/kernel/volumes/read"] = (200, {"size": 100 * MIB, "offset": 0, "data": "", "eof": False})
    seen.clear()
    try:
        stub.read_volume(f"{P}/huge")
        check("stub: a file the API reports as over 64 MiB is refused after one request", False)
    except ValueError:
        check("stub: a file the API reports as over 64 MiB is refused after one request", len(seen) == 1)
    script["/api/kernel/volumes/read"] = (200, {"size": 10, "offset": 0, "data": "", "eof": False})
    try:
        stub.read_volume(f"{P}/shrunk")
        check("stub: a file that changes under a read raises instead of looping", False)
    except RuntimeError as err:
        check("stub: a file that changes under a read raises instead of looping", "changed while" in str(err))
    script["/api/kernel/volumes/delete"] = (404, {"detail": "nothing there"})
    check("stub: rm of a 404 is False", stub.fs.rm(f"{P}/gone") is False)
    script["/api/kernel/volumes/delete"] = (403, {"detail": "no"})
    try:
        stub.fs.rm(f"{P}/gone")
        check("stub: rm of a 403 raises PermissionError", False)
    except PermissionError:
        check("stub: rm of a 403 raises PermissionError", True)
    script["/api/kernel/tables/read"] = (200, {"columns": [{"name": "a", "type": "INTEGER"}], "rows": [[1], [2]], "truncated": True})
    seen.clear()
    df = stub.table("c.s.t", limit=5, columns=["a"])
    check("stub: table() sends name, limit and columns and returns a frame marked truncated", seen[0]["body"] == {"name": "c.s.t", "limit": 5, "columns": ["a"]} and df["a"].tolist() == [1, 2] and df.attrs["truncated"] is True)
    script["/api/kernel/volumes/list"] = (200, {"path": P, "entries": [{"name": "f", "is_dir": False, "is_link": False, "size": 1, "modified_ms": 1}], "truncated": True})
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        stub.fs.ls(P)
    check("stub: a truncated listing warns that it stopped at 10,000", any("10,000" in str(w.message) for w in caught))
    check("stub: every call has an explicit, finite timeout", bool(timeouts) and all(isinstance(t, (int, float)) and 0 < t <= 300 for t in timeouts), str(sorted(set(timeouts))))
    server.shutdown()
    server.server_close()

    # ----------------------------------------------------------------------------------------------------- the worker
    source = (BACKEND / "app" / "kernel" / "fsapi.py").read_text()
    check("worker: fsapi.py imports nothing from the app", "from app" not in source and "import app" not in source)
    probe = subprocess.run([sys.executable, "-I", "-c", "import importlib.util, sys\n"
                            f"s = importlib.util.spec_from_file_location('lakehouse_fsapi', {str(BACKEND / 'app' / 'kernel' / 'fsapi.py')!r})\n"
                            "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
                            "print('app' in sys.modules, callable(m.table), hasattr(m.fs, 'cp'))"], capture_output=True, text=True, cwd=tempfile.gettempdir(), timeout=60)
    check("worker: it loads by path in a clean interpreter that cannot import the app", probe.returncode == 0 and probe.stdout.split() == ["False", "True", "True"], probe.stdout + probe.stderr[-300:])
    wsrc = (BACKEND / "app" / "kernel" / "worker.py").read_text()
    check("worker: worker.py loads fsapi by path, connects it to its API call and puts the helpers in the namespace",
          "lakehouse_fsapi" in wsrc and "_fsapi.configure(_post_json)" in wsrc and "fs = _fsapi.fs" in wsrc
          and all(f"_fsapi.{n}" in wsrc for n in ("table", "volumes", "read_volume", "write_volume", "open_volume")))
    check("worker: a cell's error gets the volume sentence", "_fsapi.hint(e)" in wsrc)
    check("worker: the kernel manager ships fsapi.py with the worker", "fsapi.py" in (BACKEND / "app" / "kernel" / "manager.py").read_text(), "SandboxCore adds fsapi.py to WORKER_FILES")
    check("worker: the %fs message points at dbutils.fs and open_volume", "dbutils.fs" in magics.UNSUPPORTED["%fs"] and "open_volume" in magics.UNSUPPORTED["%fs"])

    shutil.rmtree(scratch, ignore_errors=True)
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
