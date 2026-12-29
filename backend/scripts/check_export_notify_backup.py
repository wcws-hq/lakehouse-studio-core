#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for downloads, notifications, workspace backups and the Help center links. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_export_notify_backup.py

Runs the real app in-process (FastAPI TestClient, API tokens, LAKEHOUSE_AUTH=enabled) against a throwaway LAKEHOUSE_HOME.

  export          content types and file names of the five formats, a file name that tries to leave the download folder or split the header, the formula guard
                  for CSV and Excel cells (and its Document Intelligence CSV twins, which used to write parsed text unguarded), an empty result, the row cap,
                  a write statement, and a read-only role
  notifications   one person never sees, reads or deletes another's notification, the per-person cap, unread counts and the stream's first event
  backups         create, list, verify, download, delete (twice), a path in the id, a restore refused for lack of disk space, a malicious archive (parent
                  path, absolute path, symlink out of the folder, a link written through, a hard link out, setuid bits) and revoking Delta Sharing tokens in a
                  restored copy (twice: the second call changes nothing)
  help links      every link of docs/*.md that points at another document, a heading or an app page resolves
"""
import asyncio
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-export-notify-backup-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

from app import helpdocs  # noqa: E402
from app.docintel import service as docintel_service  # noqa: E402
from app.env import clone  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import backups, restore  # noqa: E402
from app.routers import export  # noqa: E402
from app.sharing import signing  # noqa: E402
from app.stores import notify as notify_store, settings as settings_store, sharing as sharing_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        failures.append(name)


def headers_for(p: dict) -> dict[str, str]:
    return {"Authorization": "Bearer " + settings_store.create_token(p["id"], creator=p, comment="export check", lifetime_days=1, all_permissions=True, allow_admin=True)[1],
            "Origin": "http://testserver"}


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, headers_for(p)


def export_checks(client: TestClient, owner: dict[str, str], viewer: dict[str, str]) -> None:
    def post(statement: str, fmt: str = "csv", **extra):
        return client.post("/api/export/query", headers=owner, json={"statement": statement, "format": fmt, **extra})

    guarded = "select '=1+1' a, '+cmd' b, '-5' c, '@x' d, 'é中文' e, 'a,b\"c' f"
    r = post(guarded)
    check("export csv: 200, text/csv, attachment named export.csv", r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
          and 'filename="export.csv"' in r.headers["content-disposition"])
    check("export csv: formulas get a leading quote, a plain negative number stays a number",
          "'=1+1,'+cmd,-5,'@x,é中文," in r.text and '"a,b""c"' in r.text)
    types = {"tsv": "text/tab-separated-values", "json": "application/json", "parquet": "application/vnd.apache.parquet",
             "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
    for fmt, media in types.items():
        r = post("select 1 as a", fmt)
        check(f"export {fmt}: 200 and {media}", r.status_code == 200 and r.headers["content-type"].startswith(media) and r.headers["content-disposition"].count(f".{fmt}") >= 1)
    r = post(guarded, "xlsx")
    sheet = zipfile.ZipFile(io.BytesIO(r.content)).read("xl/worksheets/sheet1.xml").decode()
    check("export xlsx: formula text is stored as text, never as a formula cell", "<f>" not in sheet and "'=1+1" in sheet)
    check("export json: the formula guard is not added to JSON", post(guarded, "json").json()[0]["a"] == "=1+1")
    for name, expected in (("../../etc/passwd", "_.._etc_passwd.csv"), ("a\r\nb.csv", "a_b.csv"), ("", "export.csv"), (" .. ", "export.csv")):
        r = post("select 1 a", filename=name)
        disposition = r.headers["content-disposition"]
        check(f"export file name {name!r} is made safe ({expected})", f'filename="{expected}"' in disposition and "\n" not in disposition and "/" not in disposition.split("filename=")[1].split(";")[0])
    r = post("select 1 a where false")
    check("export of an empty result is a 200 with the header only", r.status_code == 200 and r.text == "a\r\n")
    r = post("select i from range(10) t(i)", max_rows=3)
    check("export row cap: 3 rows and X-Export-Truncated true", r.headers["x-export-truncated"] == "true" and r.text.count("\n") == 4)
    check("export of a write statement is refused with 400", post("drop table nothing").status_code == 400)
    check("export without a statement is refused with 400", post("   ").status_code == 400)
    check("export: a read-only role gets 403, not a file", client.post("/api/export/query", headers=viewer, json={"statement": "select 1", "format": "csv"}).status_code == 403)
    check("export: unauthenticated is 401", client.post("/api/export/query", json={"statement": "select 1"}).status_code == 401)
    check("export formats lists the five formats", [f["id"] for f in client.get("/api/export/formats", headers=viewer).json()["formats"]] == ["csv", "tsv", "xlsx", "json", "parquet"])

    evil = [{"=A": "=HYPERLINK(\"http://x\")", "B": "+1+1"}]

    async def rows(document_id, index, header=True):
        return evil

    async def results(project_id, limit, offset):
        return {"columns": ["@col", "n"], "rows": [["=cmd|' /C calc'!A0", 3]], "row_count": 1}

    real_rows, real_results = docintel_service.table_rows, docintel_service.read_results
    docintel_service.table_rows, docintel_service.read_results = rows, results
    try:
        r = client.get("/api/docintel/documents/d1/tables/0?format=csv", headers=owner)
        check("docintel table csv: parsed document text is formula guarded", r.status_code == 200 and "'=A,B" in r.text and "'=HYPERLINK" in r.text and "'+1+1" in r.text)
        r = client.get("/api/docintel/projects/p1/results?format=csv", headers=owner)
        check("docintel results csv: header and cells are formula guarded", r.status_code == 200 and r.text.startswith("'@col,n") and "'=cmd" in r.text and ",3" in r.text)
    finally:
        docintel_service.table_rows, docintel_service.read_results = real_rows, real_results
    check("export guard: plain numbers, empty text and ordinary words are untouched", [export.guard(x) for x in ("-1.5e3", "", "word", "1+1")] == ["-1.5e3", "", "word", "1+1"])


def notification_checks(client: TestClient, owner: dict[str, str], alice_h: dict[str, str], alice: dict, bob_h: dict[str, str], bob: dict, vera: dict, viewer: dict[str, str]) -> None:
    a1 = notify_store.add_notification(alice["id"], "job.failed", "alice one", "body", None, "failure")
    notify_store.add_notification(bob["id"], "job.failed", "bob one", "body", None, "failure")
    mine = client.get("/api/notifications", headers=alice_h).json()["items"]
    check("notifications: a person lists only their own", [n["title"] for n in mine] == ["alice one"] and all(n["principal_id"] == alice["id"] for n in mine))
    check("notifications: unread counts are per person", client.get("/api/notifications/unread-count", headers=alice_h).json() == {"unread": 1}
          and client.get("/api/notifications/unread-count", headers=bob_h).json() == {"unread": 1})
    check("notifications: someone else's notification cannot be deleted (404) and is still there", client.delete(f"/api/notifications/{a1}", headers=bob_h).status_code == 404
          and len(client.get("/api/notifications", headers=alice_h).json()["items"]) == 1)
    client.post(f"/api/notifications/{a1}/read", headers=bob_h)
    check("notifications: someone else's read mark changes nothing", client.get("/api/notifications/unread-count", headers=alice_h).json()["unread"] == 1)
    check("notifications: mark read twice leaves 0 unread both times", [client.post(f"/api/notifications/{a1}/read", headers=alice_h).json()["unread"] for _ in range(2)] == [0, 0])
    check("notifications: unauthenticated is 401", client.get("/api/notifications").status_code == 401)
    check("notifications: limit 0 is rejected with 422", client.get("/api/notifications?limit=0", headers=alice_h).status_code == 422)
    real_cap, notify_store.MAX_NOTIFICATIONS_PER_USER = notify_store.MAX_NOTIFICATIONS_PER_USER, 5
    try:
        for i in range(9):
            notify_store.add_notification(bob["id"], "job.failed", f"n{i}", "body", None, "info")
    finally:
        notify_store.MAX_NOTIFICATIONS_PER_USER = real_cap
    kept = client.get("/api/notifications?limit=50", headers=bob_h).json()["items"]
    check("notifications: the cap keeps the newest 5 of a person's notifications", [n["title"] for n in kept] == ["n8", "n7", "n6", "n5", "n4"])
    check("notifications: another person's list is not trimmed by the cap", len(client.get("/api/notifications?limit=50", headers=alice_h).json()["items"]) == 1)
    sent = client.post("/api/notifications/test", headers=alice_h, json={"channels": ["in_app"]})
    check("notifications: a test message reaches the caller only", sent.status_code == 200 and sent.json()["results"][0]["ok"] and sent.json()["results"][0]["target"].startswith("alice")
          and len(client.get("/api/notifications?limit=50", headers=alice_h).json()["items"]) == 2)
    with client.stream("GET", "/api/notifications/stream", headers=bob_h) as stream:
        first = next(stream.iter_lines())
        check("notifications stream: 200 as text/event-stream", stream.status_code == 200 and stream.headers["content-type"].startswith("text/event-stream") and first.startswith("retry:"))
    v1 = notify_store.add_notification(vera["id"], "dashboard.published", "vera one", "body", None, "info")
    check("notifications: a read-only Viewer sees their own and may mark it read", client.get("/api/notifications/unread-count", headers=viewer).json() == {"unread": 1}
          and client.post(f"/api/notifications/{v1}/read", headers=viewer).json() == {"unread": 0})
    notify_store.add_notification(vera["id"], "dashboard.published", "vera two", "body", None, "info")
    check("notifications: ... mark all read, clear read ones", client.post("/api/notifications/read-all", headers=viewer).json()["unread"] == 0
          and client.delete("/api/notifications", headers=viewer).json()["deleted"] == 2)
    saved = client.put("/api/notifications/settings", headers=viewer, json={"email": "", "prefs": {"dashboard.published": ["in_app"]}})
    check("notifications: ... and change their own preferences (200)", saved.status_code == 200 and saved.json()["prefs"]["dashboard.published"] == ["in_app"])
    check("notifications: ... but not the workspace mail server (403) or a dashboard's viewer list (403)",
          client.put("/api/notifications/mail-server", headers=viewer, json={"url": "mailto://u:p@example.com"}).status_code == 403
          and client.put("/api/notifications/dashboards/d1/viewers", headers=viewer, json={"users": []}).status_code == 403)
    check("learn: a read-only Viewer keeps their own feedback and quiz progress (not 403)",
          client.post("/api/learn/feedback", headers=viewer, json={"page": "learn", "rating": "up"}).status_code == 200
          and client.post("/api/learn/courses/sql-basics/lessons/your-first-query/quiz", headers=viewer, json={"answers": {}}).status_code != 403)


def archive(members: list[tuple[str, str, str]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name, kind, extra in members:
            info = tarfile.TarInfo(name)
            if kind == "file":
                info.size = 1
                t.addfile(info, io.BytesIO(b"x"))
            elif kind == "suid":
                info.size, info.mode = 1, 0o4777
                t.addfile(info, io.BytesIO(b"x"))
            elif kind in ("sym", "hard"):
                info.type, info.linkname = (tarfile.SYMTYPE if kind == "sym" else tarfile.LNKTYPE), extra
                t.addfile(info)
            else:
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                t.addfile(info)
    return buf.getvalue()


def unpack(members: list[tuple[str, str, str]]) -> tuple[str, Path]:
    dest = Path(tempfile.mkdtemp(prefix="unpack-", dir=HOME))
    try:
        with tarfile.open(fileobj=io.BytesIO(archive(members)), mode="r|") as t:
            t.extractall(dest, filter=lambda m, to: restore._safe(m, to))
        return "extracted", dest
    except backups.Invalid as e:
        return "refused: " + str(e), dest


def backup_checks(client: TestClient, owner: dict[str, str], editor: dict[str, str]) -> None:
    lake = Path(HOME) / "lakebase"
    for rel in ("postgres/pgbouncer/server.key", "postgres/backrest/repo/full.bin", "clones/xx/PG_VERSION"):
        (lake / rel).parent.mkdir(parents=True, exist_ok=True)
        (lake / rel).write_bytes(b"x")
    made = client.post("/api/backups", headers=owner, json={"note": "check"})
    check("backup: create answers 202 with a running manifest", made.status_code == 202 and made.json()["status"] == "running")
    bid = made.json()["id"]
    state = {}
    for _ in range(120):
        state = client.get(f"/api/backups/{bid}", headers=owner).json()
        if state["status"] != "running":
            break
        time.sleep(0.5)
    check("backup: finishes ok with a checksum and a content summary", state.get("status") == "ok" and len(state.get("sha256") or "") == 64 and state["contents"]["files"] > 0)
    check("backup: the manifest says what was left out", "compute/secret.key" in state["contents"]["left_out"] and "control" in state["contents"]["left_out"])
    check("backup: listed once", [m["id"] for m in client.get("/api/backups", headers=owner).json()["items"]].count(bid) == 1)
    check("backup: an Editor cannot create or download one (403)", client.post("/api/backups", headers=editor, json={}).status_code == 403
          and client.get(f"/api/backups/{bid}/download", headers=editor).status_code == 403)
    verified = client.post(f"/api/backups/{bid}/verify", headers=owner, json={})
    check("backup: verify reports checksum_ok and readable", verified.status_code == 200 and verified.json()["ok"] is True)
    got = client.get(f"/api/backups/{bid}/download", headers=owner)
    check("backup: download streams the stored archive", got.status_code == 200 and len(got.content) == state["size_bytes"] and "attachment" in got.headers["content-disposition"])
    members = tarfile.open(fileobj=io.BytesIO(got.content), mode="r:gz").getnames()
    check("backup: the archive holds the manifest, root/ and warehouse/", "lakehouse-backup.json" in members and any(n.startswith("root/") for n in members)
          and any(n.startswith("warehouse/") for n in members))
    check("backup: the archive holds no key file", not [n for n in members if n.endswith(("secret.key", "master.key", "vapid_private.pem"))])
    check("backup: Managed PostgreSQL live clusters, the pgBackRest repository and the pooler's TLS key are not in the archive",
          not [n for n in members if "lakebase/clones" in n or "/backrest" in n or "/pgbouncer" in n or n.endswith("server.key")])
    check("restore: not_captured expands a wildcard against the live root and leaves unmatched ones out",
          "lakebase/postgres/backrest" in clone.not_captured(Path(HOME), True) and "lakebase/*/backrest" not in clone.not_captured(Path(HOME), True)
          and clone.prefix_matches("lakebase/x/pgbouncer/server.key", "lakebase/*/pgbouncer") and not clone.prefix_matches("lakebase/x/other", "lakebase/*/pgbouncer"))
    check("backup: an id with a path is refused", client.get("/api/backups/..%2f..%2fetc/download", headers=owner).status_code in (400, 404)
          and client.post("/api/backups/nope/verify", headers=owner, json={}).status_code == 404)
    check("backup: delete twice is 200 then 404", [client.delete(f"/api/backups/{bid}", headers=owner).status_code for _ in range(2)] == [200, 404])

    real_usage = shutil.disk_usage
    restore.shutil.disk_usage = lambda path: type("U", (), {"free": 1024, "total": 1, "used": 1})()
    try:
        m = {"id": "x", "status": "ok", "encrypted": False, "contents": {"bytes": 10_000_000}, "app": {"duckdb": "0"}}
        real_get, real_path = backups.get_manifest, backups.archive_path
        backups.get_manifest, backups.archive_path = (lambda slug, i: m), (lambda slug, i: Path(__file__))
        try:
            restore.preflight("dev", "x", None)
            refused = ""
        except backups.Invalid as e:
            refused = str(e)
        finally:
            backups.get_manifest, backups.archive_path = real_get, real_path
    finally:
        restore.shutil.disk_usage = real_usage
    check("restore: refused before any work when the disk cannot hold twice the unpacked size", "not enough free disk space" in refused)

    for name, members_, wanted in (
        ("a parent path", [("root/../../escape", "file", "")], "refused"),
        ("an absolute path", [("/tmp/escape", "file", "")], "refused"),
        ("a symlink to an absolute path", [("root/leak", "sym", "/etc/hostname")], "refused"),
        ("a symlink out of the folder", [("root/leak", "sym", "../../../../etc/hostname")], "refused"),
        ("a file written through a symlink", [("root/d", "sym", "/tmp"), ("root/d/pwn", "file", "")], "refused"),
        ("a hard link out of the folder", [("root/h", "hard", "../../etc/hostname")], "refused"),
        ("a normal tree", [("root", "dir", ""), ("root/a.sqlite", "file", ""), ("root/link", "sym", "a.sqlite")], "extracted"),
    ):
        outcome, dest = unpack(members_)
        check(f"restore archive with {name}: {wanted}", outcome.startswith(wanted))
        if wanted == "refused":
            check(f"restore archive with {name}: nothing was written", not any(p.is_symlink() or p.is_file() for p in dest.rglob("*")))
    outcome, dest = unpack([("root/f", "suid", "")])
    check("restore archive with a setuid file: extracted without the setuid bit", outcome == "extracted" and not (dest / "root" / "f").stat().st_mode & 0o6000)


def share_token_checks() -> None:
    recipient = sharing_store.create_recipient("restored-partner", "", 30, [], "owner@example.com")
    from app.sharing import activation  # local: a recipient token comes with an activation link (the token is sealed until the link is opened)

    token, secret = signing.new_token(), activation.new_secret()
    sharing_store.issue_token(recipient["id"], token, 30, activation={"secret_hash": activation.secret_hash(secret), "sealed": activation.seal(secret, token), "days": 7, "by": "owner@example.com"})
    root = Path(tempfile.mkdtemp(prefix="restored-", dir=HOME))
    live = sqlite3.connect(Path(HOME) / "sharing.sqlite")
    target = sqlite3.connect(root / "sharing.sqlite")
    live.backup(target)
    live.close()
    target.close()

    def active() -> int:
        with sqlite3.connect(root / "sharing.sqlite") as c:
            return c.execute("select count(*) from tokens where revoked_at is null").fetchone()[0]

    check("restored copy: the source's Delta Sharing token starts out active", active() == 1)
    check("restored copy: revoke_share_tokens revokes it", clone.revoke_share_tokens(root) == 1 and active() == 0)
    check("restored copy: ... a second call changes nothing", clone.revoke_share_tokens(root) == 0 and active() == 0)
    check("restored copy: ... and a root without a sharing store is left alone", clone.revoke_share_tokens(Path(tempfile.mkdtemp(dir=HOME))) == 0)
    check("the live store keeps its token (only the copy is changed)", sharing_store.get_recipient(recipient["id"])["token"]["status"] == "active")


def help_checks() -> None:
    docs = {d.slug: d for d in helpdocs.all_docs()}
    check("help: every document named in the display order is on disk", helpdocs.missing() == [])
    pages = Path(BACKEND.parent / "frontend" / "src" / "app")
    routes = set()
    for p in pages.rglob("page.tsx"):
        rel = re.sub(r"/\([^/]+\)", "", "/" + p.parent.relative_to(pages).as_posix())
        routes.add(rel.replace("/.", "") or "/")

    def route_ok(path: str) -> bool:
        parts = [s for s in path.strip("/").split("/") if s]
        for r in routes:
            rp = [s for s in r.strip("/").split("/") if s]
            if len(rp) == len(parts) and all(a.startswith("[") or a == b for a, b in zip(rp, parts)):
                return True
        return False

    link = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")
    bad: list[str] = []
    for slug, doc in docs.items():
        fenced = False
        for n, line in enumerate(doc.markdown.splitlines(), 1):
            if re.match(r"^\s{0,3}(```|~~~)", line):
                fenced = not fenced
                continue
            if fenced:
                continue
            for m in link.finditer(re.sub(r"`[^`]*`", "", line)):
                url = m.group(1)
                if url.startswith(("http://", "https://", "mailto:")):
                    continue
                path, _, frag = url.partition("#")
                anchors = lambda s: {x.anchor for x in docs[s].sections}  # noqa: E731
                if path == "":
                    ok = not frag or frag in anchors(slug)
                elif path == "/help" or path.startswith("/help/"):
                    target = path[6:]
                    ok = (not target or target in docs) and (not frag or not target or frag in anchors(target))
                elif path.startswith("/"):
                    ok = route_ok(path)
                else:
                    ok = False
                if not ok:
                    bad.append(f"{slug}.md:{n} {url}")
    check("help: every link in docs/*.md resolves" + (": " + ", ".join(bad[:8]) if bad else ""), not bad)
    terms, hits = helpdocs.search("delta sharing")
    check("help search: 'delta sharing' finds the catalog document", terms == ["delta", "sharing"] and any(h["slug"] == "catalog" for h in hits))


def main() -> int:
    settings_store.update_token_policy({"allow_admin_scopes": True})
    client = TestClient(app)
    owner = headers_for(settings_store.owner())
    vera, viewer = person("vera@example.com", "Viewer")
    _, editor = person("ed@example.com", "Editor")
    alice, alice_h = person("alice@example.com", "Editor")
    bob, bob_h = person("bob@example.com", "Editor")
    export_checks(client, owner, viewer)
    notification_checks(client, owner, alice_h, alice, bob_h, bob, vera, viewer)
    backup_checks(client, owner, editor)
    share_token_checks()
    help_checks()
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
    print("\nFAILED: " + ", ".join(failures) if failures else "\nall checks passed")
    sys.exit(code)
