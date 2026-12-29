#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the Delta Sharing provider (management API, recipient address lists, public endpoint). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_sharing.py

Runs the real app in-process (FastAPI TestClient, API tokens, LAKEHOUSE_AUTH=enabled) against a throwaway LAKEHOUSE_HOME. The workspace owner
shares a Delta table; two Editors (alice, bob) who hold no grant on it check that:

  who may change what   renaming or deleting a share, and changing, deleting, re-issuing the token or the activation link of a recipient
                        that reaches a table need CAN_MANAGE on every table behind it (an Editor used to rotate the owner's recipient token and
                        read a table that SQL refused them); the owner can, and an Editor can work on a share and recipient of their own
  idempotent writes     granting a share twice or removing a table twice is one audited change, and a removal that lost a race is 404
  test access           the token that Test access mints is not held to the recipient's address list (its one read comes from this server's own address),
                        the recipient's own token still is
  address lists         an IPv4-mapped IPv6 entry (::ffff:10.0.0.1) is saved as the IPv4 address and admits that client, in a stored list too
  proxy                 a request header that carries bytes above 127 (a non-ASCII bearer token) is forwarded byte for byte; it used to raise
                        UnicodeEncodeError and answer 500 on every path, so a recipient with a garbled token got a plain 500 instead of 401
"""
import asyncio
import contextlib
import os
import shutil
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-sharing-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.sharing import access, signing  # noqa: E402
from app.stores import settings as settings_store, sharing as sharing_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        failures.append(name)


def headers_for(p: dict) -> dict[str, str]:
    return {"Authorization": "Bearer " + settings_store.create_token(p["id"], creator=p, comment="sharing check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]}


def activate(client: TestClient, issued: dict) -> str:
    """The bearer token behind an activation link (a token is sealed until its link is opened, once)."""
    r = client.get(issued["activation_url"])
    assert r.status_code == 200, r.text
    return r.json()["bearerToken"]


def person(username: str) -> dict[str, str]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == "Editor")
    return headers_for(settings_store.create_principal("user", username, username, [role_id], []))


def management_checks(client: TestClient) -> None:
    settings_store.update_token_policy({"allow_admin_scopes": True})  # the owner is an administrator: an all-permissions token needs this switch
    owner = headers_for(settings_store.owner())
    alice, bob = person("alice@example.com"), person("bob@example.com")
    made = client.post("/api/delta/tables", headers=owner, json={"schema_name": "main", "name": "shared_orders", "query": "select 1 as id, 'a' as v"})
    check("setup: the owner created a Delta table", made.status_code == 201)
    fqn = made.json()["fqn"]
    share = client.post("/api/sharing/shares", headers=owner, json={"name": "orders"}).json()
    check("setup: the owner shared the table", client.post(f"/api/sharing/shares/{share['id']}/tables", headers=owner, json={"table": fqn}).status_code == 201)
    issued = client.post("/api/sharing/recipients", headers=owner, json={"name": "partner"}).json()
    recipient, token = issued["recipient"], activate(client, issued)
    check("setup: ... and granted it to a recipient", client.put(f"/api/sharing/shares/{share['id']}/recipients/{recipient['id']}", headers=owner).status_code == 204)
    wire = {"Authorization": f"Bearer {token}"}
    check("setup: the recipient reads the share", client.get("/api/sharing/delta/shares", headers=wire).status_code == 200)
    check("setup: an Editor without a grant cannot read the table through SQL",
          client.post("/api/sql/execute", headers=alice, json={"statement": f"select count(*) from {fqn}"}).status_code == 403)

    sid, rid = share["id"], recipient["id"]
    refused = {
        "rename a share": client.patch(f"/api/sharing/shares/{sid}", headers=alice, json={"name": "renamed"}),
        "delete a share": client.delete(f"/api/sharing/shares/{sid}", headers=alice),
        "change a recipient": client.patch(f"/api/sharing/recipients/{rid}", headers=alice, json={"ip_allow": []}),
        "delete a recipient": client.delete(f"/api/sharing/recipients/{rid}", headers=alice),
        "re-issue its token": client.post(f"/api/sharing/recipients/{rid}/token", headers=alice),
        "re-issue its activation link": client.post(f"/api/sharing/recipients/{rid}/activation", headers=alice),
    }
    for what, r in refused.items():
        check(f"an Editor without CAN_MANAGE on the table cannot {what} (403)", r.status_code == 403)
    check("... and nothing changed: the recipient's token still works", client.get("/api/sharing/delta/shares", headers=wire).status_code == 200)
    check("... the share keeps its name", client.get(f"/api/sharing/shares/{sid}", headers=owner).json()["share"]["name"] == "orders")

    own_share = client.post("/api/sharing/shares", headers=bob, json={"name": "bobs"}).json()
    own = client.post("/api/sharing/recipients", headers=bob, json={"name": "bobs-partner"}).json()
    check("an Editor can rename and delete a share of their own",
          client.patch(f"/api/sharing/shares/{own_share['id']}", headers=bob, json={"comment": "mine"}).status_code == 200
          and client.delete(f"/api/sharing/shares/{own_share['id']}", headers=bob).status_code == 204)
    check("an Editor can re-issue the token of, change and delete a recipient that reaches nothing",
          client.post(f"/api/sharing/recipients/{own['recipient']['id']}/token", headers=bob).status_code == 200
          and client.patch(f"/api/sharing/recipients/{own['recipient']['id']}", headers=bob, json={"comment": "mine"}).status_code == 200
          and client.delete(f"/api/sharing/recipients/{own['recipient']['id']}", headers=bob).status_code == 204)

    check("the owner can re-issue the token, change the recipient and rename the share",
          client.post(f"/api/sharing/recipients/{rid}/token", headers=owner).status_code == 200
          and client.patch(f"/api/sharing/recipients/{rid}", headers=owner, json={"comment": "ok"}).status_code == 200
          and client.patch(f"/api/sharing/shares/{sid}", headers=owner, json={"comment": "ok"}).status_code == 200)
    check("an unknown recipient or share is still 404, not 403 (nothing to reach)",
          client.post("/api/sharing/recipients/nope/token", headers=alice).status_code == 404 and client.delete("/api/sharing/shares/nope", headers=alice).status_code == 404)

    twice = client.post("/api/sharing/recipients", headers=owner, json={"name": "twice"}).json()["recipient"]["id"]
    grants = [client.put(f"/api/sharing/shares/{sid}/recipients/{twice}", headers=owner).status_code for _ in range(2)]
    check("granting twice is 204 both times and audited once", grants == [204, 204]
          and len([r for r in settings_store.iter_audit(action="sharing.share.grant") if r["target_id"] == sid and "twice" in (r["details"] or "")]) == 1)
    second = client.post(f"/api/sharing/shares/{sid}/tables", headers=owner, json={"table": fqn, "schema_name": "copy", "name": "again"}).json()
    removed = [client.delete(f"/api/sharing/shares/{sid}/tables/{second['id']}", headers=owner).status_code for _ in range(2)]
    check("removing a table twice is 204 then 404, audited once", removed == [204, 404]
          and len([r for r in settings_store.iter_audit(action="sharing.table.remove") if r["target_id"] == sid]) == 1)
    try:
        sharing_store.remove_share_table(sid, second["id"])
        raced = False
    except sharing_store.StoreError as e:
        raced = e.status == 404
    check("a removal that finds the table already gone is 404, not a second removal", raced)
    client.patch(f"/api/sharing/recipients/{rid}", headers=owner, json={"ip_allow": ["203.0.113.7"]})
    test_token = signing.new_token()
    sharing_store.issue_token(rid, test_token, None, purpose="test")
    live = {"Authorization": f"Bearer {activate(client, client.post(f'/api/sharing/recipients/{rid}/token', headers=owner).json())}"}
    check("an address list refuses the recipient's own token from another address", client.get("/api/sharing/delta/shares", headers=live).status_code == 403)
    check("... but not the token that Test access mints for one read from the server's own address",
          client.get("/api/sharing/delta/shares", headers={"Authorization": f"Bearer {test_token}"}).status_code == 200)
    client.patch(f"/api/sharing/recipients/{rid}", headers=owner, json={"ip_allow": []})


def address_checks() -> None:
    check("address list: an IPv4-mapped IPv6 entry is saved as the IPv4 address", access.normalize_allow_list(["::ffff:10.0.0.1"]) == ["10.0.0.1"])
    check("address list: ... a mapped range keeps its width", access.normalize_allow_list(["::ffff:10.0.0.0/104"]) == ["10.0.0.0/8"])
    check("address list: ... and a list saved before this rule still admits the IPv4 client", access.ip_allowed("10.0.0.1", ["::ffff:10.0.0.1"]))
    check("address list: ... and a dual-stack client address", access.ip_allowed("::ffff:10.0.0.1", ["10.0.0.1"]))
    check("address list: ... but not another address", not access.ip_allowed("10.0.0.2", ["::ffff:10.0.0.1"]))
    check("address list: plain IPv6 entries are unchanged", access.normalize_allow_list(["2001:db8::/32", "::1"]) == ["2001:db8::/32", "::1"])


def proxy_checks() -> None:
    from app.auth.middleware import Resolved
    from app.env import proxy as proxy_module

    seen: list[list[tuple[bytes, bytes]]] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.raw)
        return httpx.Response(200, stream=httpx.ByteStream(b"ok"))

    class Manager:
        inflight = staticmethod(lambda *args: contextlib.nullcontext())

        @staticmethod
        def url(slug: str) -> str:
            return "http://127.0.0.1:1"

        @staticmethod
        def route(slug: str, method: str, path: str) -> tuple[int, str, None]:
            return 1, "primary", None

    gate = proxy_module.Proxy.__new__(proxy_module.Proxy)  # no launcher: only the forwarding of one request is exercised
    gate.client, gate.manager, gate._gates = httpx.AsyncClient(transport=httpx.MockTransport(upstream)), Manager(), {}
    proxy_module.control.get_env = lambda slug: {"instance_port": 1}

    async def authenticate(scope, headers, slug, path):
        return Resolved(None, "session")

    async def ready(slug):
        return None

    gate._authenticate, gate._ready, gate._principal_gate, gate._claim = authenticate, ready, lambda *a: None, lambda *a: "claim"
    bearer = "Bearer ключ caf\u00e9"
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    async def receive():
        await asyncio.sleep(0.3)  # the caller stays connected while the answer streams
        return {"type": "http.disconnect"}

    scope = {"type": "http", "method": "GET", "path": "/api/sharing/delta/shares", "headers": [], "client": ("127.0.0.1", 1), "scheme": "http"}
    asyncio.run(gate._forward(scope, receive, send, {"authorization": bearer.encode("utf-8").decode("latin-1"), "accept": "*/*"}, "dev", scope["path"]))
    forwarded = dict(seen[0]) if seen else {}
    check("proxy: a non-ASCII bearer token is forwarded, not a 500", bool(sent) and sent[0].get("status") == 200)
    check("proxy: ... byte for byte", forwarded.get(b"authorization") == bearer.encode("utf-8") and forwarded.get(b"accept") == b"*/*")


def main() -> int:
    client = TestClient(app)
    management_checks(client)
    address_checks()
    proxy_checks()
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
    print("\nFAILED: " + ", ".join(failures) if failures else "\nall checks passed")
    sys.exit(code)
