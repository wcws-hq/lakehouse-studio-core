#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for page_token / next_page_token on every collection route, with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_pagination.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME, so no workspace data is touched. The stack is seeded through the
app's own APIs and stores with more than 25 items of every kind that can be created, then:

  sweep        every GET route marked `paged(...)` in the OpenAPI document (scripts/pagination_inventory.py) is called as the owner with a tiny page_size, its pages are
               followed to the end and compared with the plain list: no duplicate, no gap, same order, the last page has no token, every other page has one, a second
               pass gives the same pages, and a caller that sends no paging parameter still gets what it got before (a prefix of the same list). Routes whose path needs
               an object that is not seeded are listed, not hidden
  tokens       tampering, expiry, replay by another person, replay on another route or query, invalid page_size, hostile token strings
  filtered     lists that depend on who asks (query history, jobs, workspace nodes) page for an analyst without a short page and without a hidden item or a count
               that includes one
  cap          no collection GET is left without a cap: the inventory has no unclassified collection, every `paged` maximum is at most 1000, and a list of 2500 items
               never leaves in one response
  contract     the response header of a bare array, the documented defaults, offset and cursor kept as they were, offset beside page_token refused
"""
import json
import os
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-pagination-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_PORT_OFFSET"] = str(random.randrange(100, 11000))  # the MLflow sidecar and the other helper servers of this stack listen on ports of their own
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import pagination as pg  # noqa: E402
from app import pagination_routes as pr  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits as rate_limits  # noqa: E402
from app.stores import notify as notify_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402
import pagination_inventory as inv  # noqa: E402

failures: list[str] = []
notes: list[str] = []
SIZE = 3  # the tiny page size of the sweep


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"   [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def full_token(p: dict) -> str:
    return settings_store.create_token(p["id"], creator=p, comment="pagination check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, {"Authorization": f"Bearer {full_token(p)}"}


rate_limits.save({"enabled": False})  # the sweep makes thousands of calls as one person
client = TestClient(app)
owner = settings_store.owner()
settings_store.update_token_policy({"allow_admin_scopes": True})
OWNER = {"Authorization": f"Bearer {full_token(owner)}"}
alice, ALICE = person("alice@example.com", "Analyst")
bob, BOB = person("bob@example.com", "Editor")

# ------------------------------------------------------------------------------------------------------------------------------------------------ seeding

BIND: dict[str, str] = {}  # path parameter name -> a seeded value, for routes that live under an object
QUERY: dict[str, dict[str, str]] = {}  # route template -> query parameters the route requires (a table's name, a scope, ...)
VOLATILE: dict[str, str] = {}  # route template -> why its order changes between two calls (live counters): only page sizes and tokens are checked
VOLATILE.update({"/api/settings/audit": "reading the audit log writes a token.use row, so the log grows with every page", "/api/diagnostics/activity": "every request is an activity row, including these"})
SKIP: dict[str, str] = {}  # route template -> why this stack cannot sweep it (needs a live Postgres, a running model server, ...)
ARRIVE: dict = {}  # route template -> a function that adds ONE row at the head of that route's list (the bound object's newest row); see `arrivals`
ANCHORED: dict[str, str] = {"/api/apps/{app_id}/deployments": "a `slice` list whose token anchors on the id of the last deployment shown; nothing deletes a deployment, so the offset is never used"}
KEEP_OFFSET: dict[str, str] = {  # route template -> why it keeps an offset inside the token; every other offset route is a failure (docs/rest-conventions.md lists the same reasons)
    "/api/discover/search": "a ranked full text search over a derived index: the order is a relevance score that changes with the query and every re-index, so no row has a stable key",
    "/api/graph/search": "a ranked search over the derived knowledge graph: ordered by a relevance score, rebuilt with the graph",
    "/api/lineage/search": "a ranked search over the derived lineage model: ordered by a relevance score, rebuilt with the model",
    "/api/lakebase/{instance}/extensions": "the server's fixed extension catalogue in a curated order, installed state read live: no row arrives while paging and the order is not a unique key",
    "/api/lakebase/{instance}/extensions/pg_stat_statements/top": "ordered by a live counter (calls, total time) that changes between two pages: there is no stable key",
    "/api/lakebase/{instance}/search/columns": "the text columns of the live catalogue ordered by schema, table and position: a new table or column lands anywhere in that order, so there is no ever growing key",
    "/api/ai-governance/templates": "built-ins first, then custom templates by name: a new template lands in the middle of the order, so there is no ever growing key",
    "/api/ai-governance/assignments": "ordered by scope kind and scope name: a new assignment lands anywhere in the order, so there is no ever growing key",
    "/api/diagnostics/users": "ordered by a computed aggregate (last activity, errors or requests) that changes with every request: no stable key",
    "/api/ingestion/pipelines/{pipeline_id}/tables": "a pass's fixed list of tables in configured order, optionally filtered by a status that changes while a run is going (pending, running, done): a table leaves one filter and enters another between two pages, so there is no stable key",
}
seeded: dict[str, int] = {}


def seed(kind: str, fn, n: int = 28) -> None:
    made = 0
    for i in range(n):
        try:
            if fn(i) is not False:
                made += 1
        except Exception as e:  # noqa: BLE001 - a kind that cannot be created here is reported, not hidden
            notes.append(f"seed {kind}: {type(e).__name__}: {str(e)[:100]}")
            break
    seeded[kind] = made


def post(path: str, body: dict, headers: dict | None = None, ok: tuple[int, ...] = (200, 201)) -> dict | None:
    r = client.post(path, headers=headers or OWNER, json=body)
    if r.status_code not in ok:
        raise RuntimeError(f"POST {path} -> {r.status_code} {r.text[:120]}")
    return r.json() if r.content else None


class Ctx:
    """What a seed module (scripts/pagination_seed_*.py, one `seed(ctx)` function each) gets: the stack, three people and the places to say what a route needs.

    Create more than 25 of every kind that can be created, through the app's own routes (or its stores when a route needs a live server), with `ctx.seed(kind, fn)`.
    A route under an object (`/api/jobs/{job_id}/...`) is swept once `ctx.bind[<path parameter name>]` holds the object's id; a route that insists on query parameters
    gets them from `ctx.query[<template>]`; a route this stack cannot answer (it needs a live Postgres or a model server) goes in `ctx.skip[<template>]` with the reason."""

    client, OWNER, ALICE, BOB = client, OWNER, ALICE, BOB
    owner, alice, bob = owner, alice, bob
    bind, query, skip, volatile, notes = BIND, QUERY, SKIP, VOLATILE, notes
    arrive, keep_offset = ARRIVE, KEEP_OFFSET  # `ctx.arrive[template] = fn`: fn() adds one row at the head of that route's list, for the "rows arrive while paging" case
    seed = staticmethod(seed)
    post = staticmethod(post)

    @staticmethod
    def get(path: str, headers: dict | None = None, **params):
        return client.get(path, headers=headers or OWNER, params=params or None)


def seed_modules() -> None:
    """Seeds written next to this script, one per area (pagination_seed_<area>.py with `seed(ctx)`); `-k area` runs only those."""
    import importlib
    only = sys.argv[sys.argv.index("-k") + 1].split(",") if "-k" in sys.argv else None
    for path in sorted(Path(__file__).resolve().parent.glob("pagination_seed_*.py")):
        area = path.stem.removeprefix("pagination_seed_")
        if only and area not in only:
            continue
        try:
            importlib.import_module(path.stem).seed(Ctx)
        except Exception as e:  # noqa: BLE001
            notes.append(f"seed module {area}: {type(e).__name__}: {str(e)[:160]}")


def seed_all() -> None:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == "Viewer")
    seed("users", lambda i: settings_store.create_principal("user", f"seed{i:02d}@example.com", f"Seed {i}", [role_id], []))
    seed("service principals", lambda i: settings_store.create_principal("service_principal", f"seed-sp-{i:02d}", f"Seed SP {i}", [role_id], []))
    seed("groups", lambda i: settings_store.create_group(f"seed-group-{i:02d}", "", [], []))
    seed("tokens", lambda i: settings_store.create_token(owner["id"], creator=owner, comment=f"seed {i}", lifetime_days=1, all_permissions=True, allow_admin=True))
    seed("roles", lambda i: post("/api/rbac/roles", {"name": f"seed role {i:02d}", "permissions": ["catalog.read"]}))
    for i in range(30):
        client.post("/api/sql/execute", headers=ALICE if i % 2 else OWNER, json={"statement": f"select {i} as seeded_{i}"})
    seeded["history"] = 30
    seed("notebooks", lambda i: post("/api/workspace/nodes", {"parent_id": "home", "name": f"seed notebook {i:02d}", "kind": "notebook"}, OWNER))
    seed("alice notebooks", lambda i: post("/api/workspace/nodes", {"parent_id": "home", "name": f"alice nb {i:02d}", "kind": "notebook"}, ALICE), 12)
    seed("jobs", lambda i: post("/api/jobs", {"name": f"seed job {i:02d}", "tasks": [{"task_key": "t", "type": "sql", "depends_on": [], "config": {"statement": "select 1", "engine": "duckdb"}}]}))
    jobs = client.get("/api/jobs", headers=OWNER).json()
    if jobs:
        BIND["job_id"] = str(jobs[0]["id"])
        for _ in range(8):
            client.post(f"/api/jobs/{jobs[0]['id']}/run", headers=OWNER, json={"parameters": {}})
    seed("queries", lambda i: post("/api/queries", {"name": f"seed query {i:02d}", "statement": f"select {i}"}))
    seed("notifications", lambda i: notify_store.add_notification(owner["id"], "job.failed", f"seed notification {i:02d}", "body", None))
    seed("alice notifications", lambda i: notify_store.add_notification(alice["id"], "job.failed", f"alice notification {i:02d}", "body", None), 11)
    seed("deliveries", lambda i: notify_store.record_delivery(owner["id"], "job.failed", f"seed delivery {i:02d}", "email", "x@example.com", True, None))
    def chat(headers: dict, tag: str, i: int) -> None:
        made = post("/api/vyx/editor/chats", {"context": {"query_id": f"{tag}{i}"}}, headers)
        r = client.put(f"/api/vyx/editor/chats/{made['id']}", headers=headers, json={"messages": [{"role": "user", "content": f"{tag} question {i}"}]})  # an empty chat is not listed
        assert r.status_code == 200, r.text[:100]

    seed("editor chats", lambda i: chat(OWNER, "o", i))
    seed("alice editor chats", lambda i: chat(ALICE, "a", i), 9)


# ------------------------------------------------------------------------------------------------------------------------------------------------ helpers


def items_of(body, marker: dict):
    key = marker.get("items") if marker else None
    if key is None:
        return body if isinstance(body, list) else None
    node = body
    for part in key.split("."):
        node = node.get(part) if isinstance(node, dict) else None
    return node if isinstance(node, list) else None


def token_of(r, body) -> str | None:
    return (body.get("next_page_token") if isinstance(body, dict) else None) or r.headers.get("x-next-page-token") or None


def get_pages(path: str, marker: dict, size: int, headers: dict | None = None, extra: dict | None = None, max_pages: int = 2000) -> tuple[list[list], list[str | None]] | str:
    pages, tokens, token = [], [], None
    for _ in range(max_pages):
        r = client.get(path, params={**(extra or {}), "page_size": size, **({"page_token": token} if token else {})}, headers=headers or OWNER)
        if r.status_code != 200:
            return f"{r.status_code} {r.text[:100]}"
        body = r.json()
        its = items_of(body, marker)
        if its is None:
            return "no list in the answer"
        pages.append(its)
        token = token_of(r, body)
        tokens.append(token)
        if not token:
            return pages, tokens
    return (pages, tokens) if max_pages < 2000 else "never ended"


def ident(item, marker: dict | None = None) -> str:
    """The identity a token anchors on: the marker's `ident` fields when the route declares them (live counters in the rest of the item may differ between two calls)."""
    if marker and marker.get("ident") and isinstance(item, dict):
        for k in marker["ident"]:
            if item.get(k) is not None:
                return f"{k}:{item[k]}"
    return pg._identity(item)  # noqa: SLF001


def concrete(template: str) -> str | None:
    out = template
    for name in [seg[1:-1] for seg in template.split("/") if seg.startswith("{") and seg.endswith("}")]:
        base = name.split(":")[0]
        value = BIND.get(f"{template}:{base}", BIND.get(base))  # a route can have its own binding: BIND["/api/x/{id}/versions:id"]
        if value is None:
            return None
        out = out.replace("{" + name + "}", value)
    return out


# ------------------------------------------------------------------------------------------------------------------------------------------------ checks


def sweep(rows: list[dict]) -> None:
    print("\n-- sweep")
    exercised = empty = unresolved = 0
    bad = 0
    few: list[str] = []
    un: list[str] = []
    skipped: list[str] = []
    for row in rows:
        marker = row["marker"]
        if not row["after"].startswith("paged:") or not isinstance(marker, dict):
            continue
        if row["path"] in SKIP:
            skipped.append(f"{row['path']} ({SKIP[row['path']]})")
            continue
        path = concrete(row["path"]) if row["params"] else row["path"]
        if path is None:
            unresolved += 1
            un.append(row["path"])
            continue
        maximum = marker["maximum"]
        extra = QUERY.get(row["path"], {})
        base = client.get(path, params={**extra, "page_size": maximum}, headers=OWNER)
        if base.status_code != 200:
            notes.append(f"sweep skipped {row['path']}: {base.status_code}")
            continue
        base_body = base.json()
        full = items_of(base_body, marker)
        if full is None:
            check(f"sweep {row['path']}: the answer carries the list the marker names", False, f"items={marker.get('items')!r}")
            bad += 1
            continue
        cut = len(full) >= maximum  # a log longer than one maximum page (audit, activity) grows while it is read: its first pages are walked and only the shape is compared
        res = get_pages(path, marker, SIZE, extra=extra, max_pages=30 if cut else 2000)  # a log longer than a maximum page: its first 30 pages
        if isinstance(res, str):
            check(f"sweep {row['path']}: pages are served", False, res)
            bad += 1
            continue
        pages, tokens = res
        flat = [i for p in pages for i in p]
        ids = [ident(i, marker) for i in flat]
        problems = []
        if not cut and row["path"] not in VOLATILE:
            if ids != [ident(i, marker) for i in full]:
                problems.append(f"pages differ from the full list ({len(ids)} vs {len(full)})")
        if row["path"] not in VOLATILE and len(set(ids)) != len(ids) and len({ident(i, marker) for i in full}) == len(full):
            problems.append("duplicate item across pages")
        if any(len(p) > SIZE for p in pages):
            problems.append("a page is larger than page_size")
        if (tokens[-1] is not None and not cut) or any(t is None for t in tokens[:-1]):
            problems.append("token present on the last page or missing before it")
        if cut and (tokens[-1] is None or len(pages) < 30):
            problems.append("a log longer than a maximum page ended before 30 pages")
        if len(full) > SIZE and len(pages) < 2:
            problems.append("a list longer than a page came back as one page")
        if not cut and row["path"] not in VOLATILE:
            again = get_pages(path, marker, SIZE, extra=extra)
            if isinstance(again, str) or [[ident(i, marker) for i in p] for p in again[0]] != [[ident(i, marker) for i in p] for p in pages]:
                problems.append("a second pass gave other pages")
        legacy = client.get(path, params=extra or None, headers=OWNER)
        if legacy.status_code == 200 and not cut and row["path"] not in VOLATILE:
            leg = items_of(legacy.json(), marker)
            if leg is None:
                problems.append("a request without paging parameters changed shape")
            elif [ident(i, marker) for i in leg] != [ident(i, marker) for i in full][:len(leg)]:
                problems.append("a request without paging parameters is not the start of the paged list")
        if problems:
            bad += 1
        check(f"sweep {row['path']} ({len(full)} items, {len(pages)} pages)", not problems, "; ".join(problems))
        exercised += len(full) > SIZE
        empty += len(full) <= SIZE
        if len(full) <= SIZE:
            few.append(f"{row['path']}({len(full)})")
    if "-v" in sys.argv:
        print("   few items: " + ", ".join(few))
        print("   unresolved: " + ", ".join(un))
        print("   skipped: " + "; ".join(skipped))
    print(f"   routes with more than {SIZE} items exercised: {exercised}; with {SIZE} or fewer: {empty}; needing an object that is not seeded: {unresolved}; "
          f"skipped on this stack: {len(skipped)}")
    seeded["_exercised"] = exercised


def tokens_and_contract() -> None:
    print("\n-- tokens")
    path = "/api/rbac/roles"  # a bare array: the token travels in the header
    first = client.get(path, params={"page_size": 2}, headers=OWNER)
    tok = first.headers.get("x-next-page-token")
    check("a bare array keeps its shape and carries the token in X-Next-Page-Token", isinstance(first.json(), list) and len(first.json()) == 2 and bool(tok))
    ok = client.get(path, params={"page_size": 2, "page_token": tok}, headers=OWNER)
    check("a token continues the list", ok.status_code == 200 and ok.json()[0]["id"] != first.json()[0]["id"])
    again = client.get(path, params={"page_size": 2, "page_token": tok}, headers=OWNER)
    check("a token can be used twice and gives the same page", again.status_code == 200 and again.json() == ok.json())
    check("a bigger page_size with the same token works", client.get(path, params={"page_size": 5, "page_token": tok}, headers=OWNER).status_code == 200)

    def refused(name: str, r) -> None:
        check(name, r.status_code == 400, f"{r.status_code} {r.text[:100]}")

    version, payload, mac = tok.split(".")
    flipped = payload[:-2] + ("A" if payload[-2] != "A" else "B") + payload[-1]
    refused("tamper: an edited payload is refused", client.get(path, params={"page_size": 2, "page_token": f"{version}.{flipped}.{mac}"}, headers=OWNER))
    refused("tamper: an edited signature is refused", client.get(path, params={"page_size": 2, "page_token": f"{version}.{payload}.{mac[:-2]}AA"}, headers=OWNER))
    refused("tamper: a token without its signature is refused", client.get(path, params={"page_size": 2, "page_token": f"{version}.{payload}."}, headers=OWNER))
    refused("tamper: a forged payload with a made up signature is refused", client.get(path, params={"page_size": 2, "page_token": "1." + pg._b64(json.dumps({"e": 9999999999, "s": {"o": 0, "a": "x"}}).encode()) + "." + pg._b64(b"0" * 16)}, headers=OWNER))  # noqa: SLF001
    refused("tamper: a payload moved to another offset is refused", client.get(path, params={"page_size": 2, "page_token": f"{version}." + pg._b64(json.dumps({"e": 9999999999, "s": {"o": 0, "a": "x"}}).encode()) + f".{mac}"}, headers=OWNER))  # noqa: SLF001

    real_now = pg._now  # noqa: SLF001
    pg._now = lambda: time.time() + pg.ttl_seconds() + 5  # noqa: SLF001
    try:
        r = client.get(path, params={"page_size": 2, "page_token": tok}, headers=OWNER)
    finally:
        pg._now = real_now  # noqa: SLF001
    check("expiry: a token older than its lifetime is refused and says so", r.status_code == 400 and "expired" in r.text, f"{r.status_code} {r.text[:80]}")
    pg._now = lambda: time.time() + pg.ttl_seconds() - 30  # noqa: SLF001
    try:
        check("expiry: a token still inside its lifetime works", client.get(path, params={"page_size": 2, "page_token": tok}, headers=OWNER).status_code == 200)
    finally:
        pg._now = real_now  # noqa: SLF001

    refused("replay: another person cannot use the owner's token", client.get(path, params={"page_size": 2, "page_token": tok}, headers=BOB))
    refused("replay: the same route with another query is refused", client.get(path, params={"page_size": 2, "page_token": tok, "q": "x"}, headers=OWNER))
    refused("replay: another route is refused", client.get("/api/rbac/assignments", params={"page_size": 2, "page_token": tok}, headers=OWNER))
    mine = client.get("/api/history", params={"page_size": 2, "search": "select"}, headers=OWNER).json()
    htok = mine.get("next_page_token")
    check("a native route answers next_page_token in its body", bool(htok))
    refused("replay: a native token on another filter is refused", client.get("/api/history", params={"page_size": 2, "page_token": htok, "search": "other"}, headers=OWNER))
    refused("replay: a native token used by another person is refused", client.get("/api/history", params={"page_size": 2, "page_token": htok, "search": "select"}, headers=ALICE))
    check("replay: the right person with the right filter continues", client.get("/api/history", params={"page_size": 2, "page_token": htok, "search": "select"}, headers=OWNER).status_code == 200)
    refused("page_token beside offset is refused", client.get("/api/history", params={"page_size": 2, "page_token": htok, "search": "select", "offset": 2}, headers=OWNER))

    for bad in ("0", "-1", "abc", "1.5", "1e3", "", " ", "0x10", "+5", "٣", "9" * 19, "1 2", "null", "%00"):
        refused(f"page_size={bad!r} is refused", client.get(path, params={"page_size": bad}, headers=OWNER))
    check("page_size above the maximum is lowered, not refused", client.get(path, params={"page_size": 10 ** 12}, headers=OWNER).status_code == 200)
    check("page_size 1 works", len(client.get(path, params={"page_size": 1}, headers=OWNER).json()) == 1)
    refused("page_size given twice is refused", client.get(path + "?page_size=1&page_size=2", headers=OWNER))
    refused("page_token given twice is refused", client.get(f"{path}?page_size=1&page_token={tok}&page_token={tok}", headers=OWNER))

    hostile = ["", "a", ".", "..", "1.", "1..", "1.a.b", "../../etc/passwd", "<script>alert(1)</script>", "' or 1=1 --", "{\"o\":1}", "null", "%00", "\x00", "1." + "A" * 5000,
               "A" * 30_000, "é.ü.ñ", "🙂", "1.%0d%0aSet-Cookie: x=1.1", "-1", "9" * 400, "1." + pg._b64(b"[]") + "." + pg._b64(b"x"), "1." + pg._b64(b"{}") + "." + pg._b64(b"x" * 16)]  # noqa: SLF001
    for h in hostile:
        r = client.get(path, params={"page_size": 2, "page_token": h}, headers=OWNER)
        check(f"hostile page_token {h[:24]!r} is a clean 400", r.status_code == 400 and "Traceback" not in r.text, f"{r.status_code} {r.text[:80]}")
    for h in hostile[:10]:
        r = client.get("/api/history", params={"page_size": 2, "page_token": h}, headers=OWNER)
        check(f"hostile page_token {h[:24]!r} on a native route is a clean 400", r.status_code == 400, f"{r.status_code}")
    refused("a token that was valid for another person's request is refused on a native route even when the query is the same",
            client.get("/api/history", params={"page_size": 2, "page_token": htok, "search": "select"}, headers=BOB))

    print("\n-- contract")
    pages = get_pages(path, {"items": None}, 4)
    check("a bare array pages to its end", not isinstance(pages, str) and pages[1][-1] is None)
    legacy = client.get("/api/history", params={"limit": 4, "offset": 2}, headers=OWNER).json()
    check("limit and offset keep their meaning and the body shape (items, total, facets)", len(legacy["items"]) == 4 and {"total", "facets"} <= legacy.keys() and "next_page_token" not in legacy)
    n = client.get("/api/history", params={"page_size": 500}, headers=OWNER).json()
    check("a native route clamps page_size to its maximum", len(n["items"]) <= 500 and "next_page_token" not in n)
    check("the default of /api/history without any parameter is unchanged (100)", len(client.get("/api/history", headers=OWNER).json()["items"]) <= 100)
    audit = client.get("/api/settings/audit", params={"page_size": 5}, headers=OWNER).json()
    check("the audit log pages with page_size and says how many rows match (total)", len(audit["items"]) == 5 and audit["total"] > 5 and bool(audit.get("next_page_token")))
    refused("an unknown route parameter does not matter but offset beside page_size is refused",
            client.get("/api/settings/audit", params={"page_size": 5, "offset": 5}, headers=OWNER))
    ids = []
    token = None
    while True:
        r = client.get("/api/settings/audit", params={"page_size": 7, **({"page_token": token} if token else {})}, headers=OWNER).json()
        ids += [x["id"] for x in r["items"]]
        token = r.get("next_page_token")
        if not token:
            break
    check("the audit log pages without a duplicate and newest first", len(ids) == len(set(ids)) and ids == sorted(ids, reverse=True) and len(ids) >= audit["total"])
    # a row written while someone pages does not shift the next page (keyset, not offset)
    r1 = client.get("/api/settings/audit", params={"page_size": 5}, headers=OWNER).json()
    post("/api/rbac/roles", {"name": "written while paging", "permissions": ["catalog.read"]})
    r2 = client.get("/api/settings/audit", params={"page_size": 5, "page_token": r1["next_page_token"]}, headers=OWNER).json()
    check("a row written between two pages does not repeat or skip an audit row", not ({x["id"] for x in r1["items"]} & {x["id"] for x in r2["items"]}) and max(x["id"] for x in r2["items"]) < min(x["id"] for x in r1["items"]))


def growing() -> None:
    """Rows that arrive while someone pages (a keyset, not an offset) neither repeat nor skip a neighbour: history, notifications and job runs."""
    print("\n-- lists that grow while they are read")
    for name, path, headers, key, add in (
        ("query history", "/api/history", OWNER, "items", lambda: client.post("/api/sql/execute", headers=OWNER, json={"statement": "select 'arrived between pages' as x"})),
        ("notifications", "/api/notifications", OWNER, "items", lambda: notify_store.add_notification(owner["id"], "job.failed", "arrived between pages", "body", None)),
        ("job runs", "/api/jobs/runs", OWNER, None, lambda: client.post(f"/api/jobs/{BIND['job_id']}/run", headers=OWNER, json={"parameters": {}})),
    ):
        if name == "job runs" and "job_id" not in BIND:
            continue
        first = client.get(path, params={"page_size": 5}, headers=headers)
        body = first.json()
        its = body[key] if key else body
        token = body.get("next_page_token") if key else first.headers.get("x-next-page-token")
        if not token:
            if name == "job runs":  # one run at a time per job: the compute seed (pagination_seed_compute.py) is what makes more than a page of them
                notes.append("job runs: fewer than 6 runs on this stack (the compute seed makes them), growth check skipped")
            else:
                check(f"{name}: has more than one page to read", False)
            continue
        add()
        for _ in range(3):  # runs are queued before they start: let the new one take its place at the top
            time.sleep(0.2)
        second = client.get(path, params={"page_size": 5, "page_token": token}, headers=headers)
        nxt = second.json()[key] if key else second.json()
        a, b = [ident(i) for i in its], [ident(i) for i in nxt]
        check(f"{name}: a row that arrives between two pages neither repeats nor skips one", second.status_code == 200 and not (set(a) & set(b)) and len(b) > 0, f"{second.status_code}")
        full = client.get(path, params={"page_size": 500}, headers=headers).json()
        full_ids = [ident(i) for i in (full[key] if key else full)]
        check(f"{name}: the page after the break continues where the first page ended", bool(a) and bool(b) and full_ids.index(a[-1]) + 1 == full_ids.index(b[0]), "gap or overlap")


def arrivals(rows: list[dict]) -> None:
    """Rows that arrive while someone pages a list that used to cut pages by offset: the routes switched to keyset tokens (a unique, ever growing key: id, or started_at and id)
    neither repeat nor skip a neighbour, and the old `limit`/`offset` parameters still return the same rows."""
    print("\n-- rows arrive while paging")
    by_path = {r["path"]: r for r in rows}
    for template, add in sorted(ARRIVE.items()):
        row = by_path.get(template)
        marker = row["marker"] if row else None
        if not isinstance(marker, dict):
            check(f"arrival {template}: the route is a paged route of the inventory", False)
            continue
        check(f"arrival {template}: keyset or anchored tokens, not a bare offset ({row['after']})", row["after"] == "paged:native" or (row["after"] == "paged:slice" and template in ANCHORED), row["after"])
        path = concrete(template) if row["params"] else template
        extra = QUERY.get(template, {})
        if path is None:
            check(f"arrival {template}: the object it lives under is seeded", False)
            continue
        base = client.get(path, params={**extra, "page_size": marker["maximum"]}, headers=OWNER)
        full = [ident(i, marker) for i in (items_of(base.json(), marker) or [])] if base.status_code == 200 else []
        if len(full) <= 2 * SIZE or len(full) >= marker["maximum"]:
            check(f"arrival {template}: has more than two pages and fewer than a maximum page to read ({len(full)} rows)", False)
            continue
        if template not in ANCHORED:  # a slice route never had an offset parameter
            legacy = client.get(path, params={**extra, marker["limit_param"]: SIZE, marker["offset_param"]: SIZE}, headers=OWNER)
            leg = [ident(i, marker) for i in (items_of(legacy.json(), marker) or [])] if legacy.status_code == 200 else None
            check(f"arrival {template}: the old {marker['limit_param']}/{marker['offset_param']} parameters return the same rows", leg == full[SIZE:2 * SIZE], f"{legacy.status_code} {leg} != {full[SIZE:2 * SIZE]}")
        first = client.get(path, params={**extra, "page_size": SIZE}, headers=OWNER)
        body = first.json()
        seen = [ident(i, marker) for i in (items_of(body, marker) or [])]
        token = token_of(first, body)
        for _ in range(2):
            add()
        time.sleep(0.3)  # a row that is queued before it starts takes its place at the head
        while token and len(seen) < 3 * len(full):
            r = client.get(path, params={**extra, "page_size": SIZE, "page_token": token}, headers=OWNER)
            if r.status_code != 200:
                seen.append(f"error {r.status_code}")
                break
            nxt = r.json()
            seen += [ident(i, marker) for i in (items_of(nxt, marker) or [])]
            token = token_of(r, nxt)
        problems = []
        if len(set(seen)) != len(seen):
            problems.append("a row repeats")
        if [x for x in seen if x in set(full)] != full:
            problems.append(f"the rows that were there are not each shown once in order ({len([x for x in full if x not in seen])} missing)")
        check(f"arrival {template}: two rows arrive after the first page and the pages neither repeat nor skip", not problems, "; ".join(problems))
    shown = {r["path"] for r in rows if r["after"] == "paged:offset"}
    check("every route that still cuts pages by offset says why (KEEP_OFFSET)", shown == set(KEEP_OFFSET), f"undeclared: {sorted(shown - set(KEEP_OFFSET))}; declared but not offset: {sorted(set(KEEP_OFFSET) - shown)}")


def filtered() -> None:
    print("\n-- filtered by who asks")
    for path, marker, name in (("/api/history", {"items": "items"}, "query history"), ("/api/notifications", {"items": "items"}, "notifications"),
                              ("/api/vyx/editor/chats", {"items": "items"}, "editor chats"), ("/api/workspace/nodes", {"items": "items"}, "workspace nodes")):
        owner_full = get_pages(path, marker, 100, OWNER)
        mine = get_pages(path, marker, SIZE, ALICE)
        mine_all = get_pages(path, marker, 100, ALICE)
        if isinstance(mine, str) or isinstance(mine_all, str) or isinstance(owner_full, str):
            check(f"{name}: pages for an analyst", False, str(mine if isinstance(mine, str) else mine_all if isinstance(mine_all, str) else owner_full))
            continue
        flat = [ident(i) for p in mine[0] for i in p]
        every = [ident(i) for i in owner_full[0][0]]
        hidden = set(every) - set(ident(i) for i in mine_all[0][0])
        check(f"{name}: the analyst's pages are the analyst's list (no gap, no duplicate)", flat == [ident(i) for i in mine_all[0][0]] and len(set(flat)) == len(flat))
        check(f"{name}: no page but the last is short", all(len(p) == SIZE for p in mine[0][:-1]) and (not mine[0] or 0 < len(mine[0][-1]) <= SIZE))
        check(f"{name}: something is hidden from the analyst that the owner sees (the check means something)", bool(hidden), f"owner {len(every)}, analyst {len(mine_all[0][0])}")
        check(f"{name}: no hidden item appears on any analyst page", not (set(flat) & hidden))
    th = client.get("/api/history", params={"page_size": 2}, headers=ALICE).json()
    own = client.get("/api/history", params={"page_size": 100}, headers=ALICE).json()
    owner_total = client.get("/api/history", params={"page_size": 2}, headers=OWNER).json()["total"]
    check("history: an analyst's total counts only the analyst's rows", th["total"] == len(own["items"]) < owner_total, f"{th['total']} {len(own['items'])} {owner_total}")
    check("history: an analyst's facets name nobody else", th["facets"]["users"] == ["alice@example.com"])


def caps(rows: list[dict]) -> None:
    print("\n-- cap")
    cand = [r["path"] for r in rows if r["after"] == "candidate"]
    check("every collection GET is paged, bounded or keeps a documented paging of its own", not cand, ", ".join(cand[:8]))
    check("no paged route has a maximum above 1000", all(r["marker"]["maximum"] <= 1000 for r in rows if r["after"].startswith("paged:")))
    check("every paged route documents page_size and page_token in OpenAPI", all(
        {"page_size", "page_token"} <= {p["name"] for p in app.openapi()["paths"][r["path"]]["get"].get("parameters", [])} for r in rows if r["after"].startswith("paged:")))
    unbounded = [r["path"] for r in rows if r["size"] == "unbounded"]
    check("no collection route is left with an unbounded response", not unbounded, ", ".join(unbounded[:8]))

    synthetic = FastAPI()

    @synthetic.get("/api/big", **pr.paged("items"))
    def big():
        return {"items": [{"id": f"{i:05d}"} for i in range(2500)], "total": 2500}

    @synthetic.get("/api/big-array", **pr.paged(None, default=500, maximum=700))
    def big_array():
        return [{"id": i} for i in range(2500)]

    @synthetic.get("/api/big-offset", **pr.paged("items", mode="offset", default=50, maximum=99))
    def big_offset(limit: int = 10, offset: int = 0):
        return {"items": [{"id": i} for i in range(offset, min(offset + limit, 250))]}

    synthetic.add_middleware(pr.PageMiddleware)
    pr.install(synthetic)
    sc = TestClient(synthetic)
    plain = sc.get("/api/big").json()
    check("a list of 2500 answers at most the default cap of 1000 without parameters, with a token", len(plain["items"]) == 1000 and bool(plain.get("next_page_token")) and plain["total"] == 2500)
    huge = sc.get("/api/big", params={"page_size": 100000}).json()
    check("page_size above the ceiling is lowered to 1000", len(huge["items"]) == 1000)
    seen: list[str] = []
    token = None
    while True:
        r = sc.get("/api/big", params={"page_size": 600, **({"page_token": token} if token else {})}).json()
        seen += [i["id"] for i in r["items"]]
        token = r.get("next_page_token")
        if not token:
            break
    check("2500 items arrive in full, once each, in order", seen == [f"{i:05d}" for i in range(2500)])
    arr = sc.get("/api/big-array")
    check("a bare array is cut at its default and the token is in the header", len(arr.json()) == 500 and bool(arr.headers.get("x-next-page-token")))
    check("a bare array's page_size is clamped to its own maximum", len(sc.get("/api/big-array", params={"page_size": 5000}).json()) == 700)
    off = sc.get("/api/big-offset", params={"page_size": 99}).json()
    check("offset mode: page_size is turned into limit and offset inside the token", len(off["items"]) == 99 and bool(off.get("next_page_token")))
    ids, token = [], None
    while True:
        r = sc.get("/api/big-offset", params={"page_size": 60, **({"page_token": token} if token else {})}).json()
        ids += [i["id"] for i in r["items"]]
        token = r.get("next_page_token")
        if not token:
            break
    check("offset mode pages to the end without a gap or duplicate", ids == list(range(250)))
    check("offset mode: a caller without paging parameters keeps limit and offset", [i["id"] for i in sc.get("/api/big-offset", params={"limit": 3, "offset": 5}).json()["items"]] == [5, 6, 7])
    check("offset mode: offset beside page_size is refused", sc.get("/api/big-offset", params={"page_size": 3, "offset": 5}).status_code == 400)
    pr.install(app)  # the real application's routes again


def stop_servers() -> None:
    """The servers the seeds started (the MLflow sidecar, the local PostgreSQL of the Managed PostgreSQL page, kernels): stop them so nothing outlives the check."""
    from app.lakebase import instances as lakebase_instances
    from app.ml import procs
    for stop in (procs.stop_all, lakebase_instances.run_shutdown):
        try:
            stop()
        except Exception as e:  # noqa: BLE001
            print(f"note: could not stop a server: {type(e).__name__}: {str(e)[:100]}")


def main() -> int:
    try:
        seed_all()
        seed_modules()
        print("seeded:", ", ".join(f"{k} {v}" for k, v in seeded.items()))
        rows = inv.inventory(app)
        sweep(rows)
        tokens_and_contract()
        growing()
        arrivals(rows)
        filtered()
        caps(rows)
    finally:
        stop_servers()
        shutil.rmtree(HOME, ignore_errors=True)
    for n in notes:
        print("note: " + n)
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
