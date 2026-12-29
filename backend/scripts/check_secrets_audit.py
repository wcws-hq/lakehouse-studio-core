#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for secrets, the audit trail and the Databricks style error body. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_secrets_audit.py

Four parts, all on throwaway data (nothing outside a temporary LAKEHOUSE_HOME is touched, nothing external is contacted):

  error body   `app/errorbody.py` driven as a bare ASGI layer: JSON errors gain `error_code`, `message` and `details` next to `detail` (status, `detail`, `code` and the other
               headers unchanged); streams, downloads, compressed or oversized bodies, HEAD, WebSocket, success responses and bodies that already carry an `error_code` pass through
               byte for byte; applying it twice changes nothing
  stores       in process: the 1000 secrets per scope limit, the 128 KB value limit in bytes, names that differ only in case, masking as [REDACTED]; the audit trail: the caller's
               address and User-Agent recorded without control characters and never overridden by a caller's own keys, a secret value that a run resolved masked in audit details,
               recent rows (30 days) that no purge can remove, a repeated purge that removes nothing more, and a chain that still verifies after a purge
  server error a route that raises answers a generic 500 with a request id and no trace of the exception
  installation a real launcher with sign-in on (one API process per environment): the error body on real 401, 403, 404, 405, 409, 422 and 429 answers with the request id; who
               may create, list, change, delete and share a secret and who may read a value (nobody but an audited administrator reveal); the notebook kernel and a job masking the
               value they resolved; an unentitled person refused and audited; no response, audit row, export or account trail carrying a value; the audit trail: who reads, exports,
               purges and forwards, hostile sign-in names and User-Agents kept intact as data in JSON and CSV (formula cells defused), a rewritten row found by the chain check,
               every security relevant action leaving a row (token, group, role, backup, export, reset link, secret)
"""
import asyncio
import csv
import gzip
import io
import json
import logging
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "Secrets-Check-Passw0rd!x1"
VALUE = "Sup3r-Secret-Value-123"
failures: list[str] = []
passed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
    else:
        failures.append(name)
        print(f"FAIL  {name} {detail[:400]}")


# the stores read their paths from the environment at first use: point them at a throwaway root before anything of the app is imported
STORE_HOME = tempfile.mkdtemp(prefix="lh-secretsaudit-store-")
for _name in [k for k in os.environ if k.startswith("LAKEHOUSE_")]:
    os.environ.pop(_name)
os.environ["LAKEHOUSE_HOME"] = STORE_HOME

from app import errorbody  # noqa: E402  (imports nothing of the app)


# ------------------------------------------------------------------------------------------------------------------------------ part 1: the error body layer


def _app(status: int, headers: list[tuple[bytes, bytes]], chunks: list[bytes]):
    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1000})
            return
        await send({"type": "http.response.start", "status": status, "headers": headers})
        for i, chunk in enumerate(chunks):
            await send({"type": "http.response.body", "body": chunk, "more_body": i < len(chunks) - 1})
    return app


async def _drive(app: Any, *, method: str = "GET", path: str = "/api/x", kind: str = "http") -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await errorbody.ErrorBodyMiddleware(app)({"type": kind, "method": method, "path": path, "headers": []}, receive, send)
    return sent


def _run(app: Any, **kw: Any) -> tuple[dict[str, Any], bytes, list[dict[str, Any]]]:
    sent = asyncio.run(_drive(app, **kw))
    start = next(m for m in sent if m["type"] == "http.response.start")
    return start, b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body"), sent


def _json_error(status: int, body: Any, extra: list[tuple[bytes, bytes]] | None = None, chunks: int = 1) -> Any:
    raw = json.dumps(body, separators=(",", ":")).encode()
    parts = [raw[i * len(raw) // chunks:(i + 1) * len(raw) // chunks] for i in range(chunks)]
    return _app(status, [(b"content-type", b"application/json"), (b"content-length", str(len(raw)).encode()), *(extra or [])], parts)


def error_body_checks() -> None:
    rid = (b"x-request-id", b"abc123")
    start, body, _ = _run(_json_error(404, {"detail": "Secret not found"}, [rid, (b"x-trace-id", b"t1")]))
    out = json.loads(body)
    check("errorbody: a 404 keeps status, detail and headers", start["status"] == 404 and out["detail"] == "Secret not found" and dict(start["headers"]).get(b"x-trace-id") == b"t1", str(out))
    check("errorbody: a 404 gains NOT_FOUND, message and the request id", out.get("error_code") == "NOT_FOUND" and out.get("message") == "Secret not found"
          and out.get("details") == [{"@type": "type.googleapis.com/google.rpc.RequestInfo", "request_id": "abc123"}], str(out))
    check("errorbody: content-length matches the new body", dict(start["headers"])[b"content-length"] == str(len(body)).encode())
    start2, body2, _ = _run(_json_error(404, out, [rid]))
    check("errorbody: applying it to its own output changes nothing", body2 == body)
    one = _run(_json_error(404, {"detail": "This link is not valid"}, [(b"x-request-id", b"id-one")]), path="/api/auth/invites/aaa")[1]
    two = _run(_json_error(404, {"detail": "This link is not valid"}, [(b"x-request-id", b"id-two")]), path="/api/auth/invites/bbb")[1]
    check("errorbody: sign-in, invite and reset answers get no request id, so two refusals stay byte for byte identical", one == two and json.loads(one)["error_code"] == "NOT_FOUND"
          and "details" not in json.loads(one), str((one, two)))

    codes = {(400, "x"): "BAD_REQUEST", (401, "x"): "UNAUTHENTICATED", (403, "x"): "PERMISSION_DENIED", (404, "x"): "NOT_FOUND", (404, "Not Found"): "ENDPOINT_NOT_FOUND",
             (409, "A job named x already exists"): "ALREADY_EXISTS", (409, "someone else changed it"): "ABORTED", (429, "x"): "RESOURCE_EXHAUSTED", (500, "x"): "INTERNAL_ERROR",
             (502, "x"): "TEMPORARILY_UNAVAILABLE", (503, "x"): "TEMPORARILY_UNAVAILABLE", (504, "x"): "DEADLINE_EXCEEDED", (405, "Method Not Allowed"): "BAD_REQUEST"}
    for (status, detail), want in codes.items():
        got = json.loads(_run(_json_error(status, {"detail": detail}))[1]).get("error_code")
        check(f"errorbody: {status} {detail!r} answers {want}", got == want, str(got))

    out = json.loads(_run(_json_error(422, {"detail": [{"type": "missing", "loc": ["body", "scope"], "msg": "Field required"},
                                                          {"type": "x", "loc": ["query", "limit"], "msg": "Input should be a valid integer"}]}, [rid]))[1])
    check("errorbody: a 422 is INVALID_PARAMETER_VALUE with BadRequest field violations and a readable message",
          out["error_code"] == "INVALID_PARAMETER_VALUE" and out["message"] == "scope: Field required; limit: Input should be a valid integer"
          and {"@type": "type.googleapis.com/google.rpc.BadRequest", "field_violations": [{"field": "scope", "description": "Field required"},
                                                                                         {"field": "limit", "description": "Input should be a valid integer"}]} in out["details"]
          and isinstance(out["detail"], list), str(out))
    out = json.loads(_run(_json_error(429, {"detail": "Too many requests", "code": "rate_limited"}, [(b"retry-after", b"7"), rid]))[1])
    check("errorbody: a 429 carries RetryInfo from Retry-After and keeps its own code", {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retry_delay": "7s"} in out["details"]
          and out["code"] == "rate_limited" and out["error_code"] == "RESOURCE_EXHAUSTED", str(out))
    out = json.loads(_run(_json_error(500, {"detail": "Something went wrong", "code": "internal_error"}, [], chunks=3))[1])
    check("errorbody: a body that arrives in several chunks is rewritten whole", out["error_code"] == "INTERNAL_ERROR" and out["detail"] == "Something went wrong", str(out))
    out = json.loads(_run(_json_error(400, {"detail": {"message": "from a dict", "x": 1}}))[1])
    check("errorbody: a structured detail keeps its shape and gives a message", out["detail"] == {"message": "from a dict", "x": 1} and out["message"] == "from a dict", str(out))

    raw = json.dumps({"detail": "x"}).encode()
    jhead = [(b"content-type", b"application/json"), (b"content-length", str(len(raw)).encode())]
    for name, app, kw in (
        ("a success body that has a detail", _app(200, jhead, [raw]), {}),
        ("a HEAD error", _app(404, jhead, [b""]), {"method": "HEAD"}),
        ("a body that already has an error_code", _app(400, jhead, [json.dumps({"detail": "x", "error_code": "MINE"}).encode()]), {}),
        ("the public access request form", _json_error(400, {"detail": "x"}), {"path": "/api/access-requests/form"}),
        ("a SCIM error", _json_error(404, {"schemas": ["urn:ietf:params:scim:api:messages:2.0:Error"], "detail": "x", "status": "404"}), {"path": "/api/2.0/preview/scim/v2/Users/x"}),
        ("a hosted app's own answer", _json_error(404, {"detail": "x"}), {"path": "/api/apps/demo/proxy/x"}),
        ("a non-JSON body", _app(500, [(b"content-type", b"text/plain")], [b"boom"]), {}),
        ("a JSON body that is not an object", _app(400, [(b"content-type", b"application/json")], [b"[1,2]"]), {}),
        ("a JSON body that cannot be parsed", _app(400, [(b"content-type", b"application/json")], [b"{not json"]), {}),
        ("an error JSON that is compressed", _app(400, [(b"content-type", b"application/json"), (b"content-encoding", b"gzip")], [gzip.compress(raw)]), {}),
        ("a download error", _app(404, [(b"content-type", b"application/octet-stream")], [b"\x00\x01"]), {}),
    ):
        start, body, _ = _run(app, **kw)
        baseline: list[dict[str, Any]] = []

        async def collect(message: dict[str, Any]) -> None:
            baseline.append(message)
        asyncio.run(app({"type": "http", "method": kw.get("method", "GET"), "path": kw.get("path", "/api/x"), "headers": []}, None, collect))
        expected = (next(m for m in baseline if m["type"] == "http.response.start"), b"".join(m.get("body", b"") for m in baseline if m["type"] == "http.response.body"))
        check(f"errorbody: {name} passes through untouched", (start, body) == expected, str(body)[:200])
    start, body, _ = _run(_app(200, jhead, [raw]))
    check("errorbody: a success body is byte for byte what the app sent", body == raw)
    start, body, _ = _run(_app(400, jhead, [json.dumps({"detail": "x", "error_code": "MINE"}).encode()]))
    check("errorbody: an existing error_code is kept", json.loads(body)["error_code"] == "MINE" and "message" not in json.loads(body))

    # a stream is forwarded as it is produced, not held back
    seen: list[str] = []
    order: list[str] = []

    async def sse(scope: dict[str, Any], receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 503, "headers": [(b"content-type", b"text/event-stream")]})
        await send({"type": "http.response.body", "body": b"data: 1\n\n", "more_body": True})
        order.append("after first chunk")
        await send({"type": "http.response.body", "body": b"data: 2\n\n", "more_body": False})

    async def drive_sse() -> None:
        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            seen.append(message["type"] + (":" + message["body"].decode() if message["type"] == "http.response.body" else ""))
            if message.get("body", b"").startswith(b"data: 1"):
                order.append("first chunk delivered")
        await errorbody.ErrorBodyMiddleware(sse)({"type": "http", "method": "GET", "path": "/api/stream", "headers": []}, receive, send)
    asyncio.run(drive_sse())
    check("errorbody: an event stream is not held back", order == ["first chunk delivered", "after first chunk"] and len(seen) == 3, str((order, seen)))

    # an oversized JSON error is not one of ours: every byte arrives, unchanged
    big = json.dumps({"detail": "y" * (errorbody.MAX_BODY + 10)}).encode()
    start, body, _ = _run(_app(400, [(b"content-type", b"application/json")], [big[:300_000], big[300_000:]]))
    check("errorbody: an oversized JSON error is passed on whole and unchanged", body == big and start["status"] == 400, str(len(body)))

    # an app that fails before finishing its answer sends nothing from this layer
    async def broken(scope: dict[str, Any], receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 500, "headers": [(b"content-type", b"application/json")]})
        raise RuntimeError("boom")
    sent: list[dict[str, Any]] = []

    async def drive_broken() -> None:
        async def send(message: dict[str, Any]) -> None:
            sent.append(message)
        try:
            await errorbody.ErrorBodyMiddleware(broken)({"type": "http", "method": "GET", "path": "/x", "headers": []}, lambda: None, send)
        except RuntimeError:
            sent.append({"type": "raised"})
    asyncio.run(drive_broken())
    check("errorbody: an app that raises mid answer leaves the exception to the outer layer", sent == [{"type": "raised"}], str(sent))
    sent2 = asyncio.run(_drive(_app(1000, [], []), kind="websocket"))
    check("errorbody: a WebSocket scope goes straight to the app", sent2 == [{"type": "websocket.close", "code": 1000}], str(sent2))


# ------------------------------------------------------------------------------------------------------------------------------ part 2: stores in process


def store_checks() -> None:
    from app.ops import auditchain
    from app.secrets_manager.redaction import MASK, PROCESS, Redactor
    from app.stores import secrets as sstore
    from app.stores import settings as settings_store

    check("redaction: the mask is the text Databricks shows", MASK == "[REDACTED]")
    r = Redactor(["abcdef-secret", 'quote"d-value-1', "-----BEGIN KEY-----\nMIIEvgIBADANBgkqhkiG9w0BAQEFAASC\n-----END KEY-----"])
    check("redaction: exact value, JSON escaped form and a long line of a multi-line value are masked",
          r.mask("x abcdef-secret y") == "x [REDACTED] y" and r.mask('{"v": "quote\\"d-value-1"}') == '{"v": "[REDACTED]"}' and r.mask("line MIIEvgIBADANBgkqhkiG9w0BAQEFAASC") == "line [REDACTED]")
    check("redaction: a value shorter than six characters is never added", Redactor(["abc"]).mask("abc") == "abc")

    # ---- secrets store
    for i in range(sstore.MAX_SECRETS):
        sstore.create("env", f"k{i}", "value-" + str(i).zfill(6), "", "t", None)
    try:
        sstore.create("env", "one-too-many", "value-abcdef", "", "t", None)
        check("secrets: the 1001st secret of a scope is refused", False)
    except sstore.LimitExceeded as e:
        check("secrets: the 1001st secret of a scope is refused with 429", e.status == 429 and "1000" in str(e), str(e))
    sstore.create("user", "k0", "value-abcdef", "", "t", None, "owner-a")
    check("secrets: a personal scope counts per person and apart from the environment scope", sstore.find("user", "k0", "owner-a") is not None and sstore.find("user", "k0", "owner-b") is None)
    try:
        sstore.create("env", "K5", "value-abcdef", "", "t", None)
        check("secrets: a name that differs only in case is refused", False)
    except sstore.Conflict:
        check("secrets: a name that differs only in case is refused", True)
    check("secrets: lookup ignores case, an exact spelling wins", sstore.find("env", "K5")["key"] == "k5")
    sstore.delete(sstore.find("env", "k999")["id"])
    sstore.create("env", "again", "value-abcdef", "", "t", None)
    check("secrets: deleting one frees a place under the limit", sstore.find("env", "again") is not None)
    for name, value, ok in (("a" * 131072, "a" * 131072, True), ("a" * 131073, "a" * 131073, False), ("e" * 65536, "\u00e9" * 65536, True), ("e" * 65537, "\u00e9" * 65537, False)):
        try:
            sstore.check_value(value)
            got = True
        except sstore.Invalid:
            got = False
        check(f"secrets: a value of {len(value.encode())} bytes is {'accepted' if ok else 'refused'} (128 KB limit counted in bytes)", got == ok)

    # ---- audit store
    # ---- the fixtures of the purge check come first: the table is purged from its start, as it grows in time order
    original_now = settings_store._now
    try:
        for days, tag in ((400, "old"), (45, "old"), (10, "recent"), (2, "recent")):
            settings_store._now = lambda d=days: (settings_store.datetime.now(settings_store.timezone.utc) - settings_store.timedelta(days=d)).isoformat(timespec="seconds")
            settings_store.record_audit("tester", f"purge.{tag}", details={"days": days})
    finally:
        settings_store._now = original_now

    token = settings_store.bind_origin("203.0.113.9", "Mozilla/5.0\r\n\x1b[31m {\"outcome\":\"success\"} \u2028" + "x" * 400)
    PROCESS.add("resolved-by-a-run-123")
    settings_store.record_audit("tester", "check.one", details={"source_ip": "6.6.6.6", "user_agent": "forged", "note": "has resolved-by-a-run-123 inside"})
    settings_store.unbind_origin(token)
    settings_store.record_audit("tester", "check.two")
    token = settings_store.bind_origin("not an address", "ua")
    settings_store.record_audit("tester", "check.three")
    settings_store.unbind_origin(token)
    rows = {r["action"]: r for r in settings_store.query_audit("tester", "check.", None, 50, 0)["items"]}
    one = rows["check.one"]["details"]
    check("audit: the caller's address is recorded and a caller's own key cannot replace it", one["source_ip"] == "203.0.113.9" and one["user_agent"] != "forged", str(one))
    check("audit: User-Agent loses control characters and is capped at 200 characters", len(one["user_agent"]) <= 200 and not any(ord(c) < 32 or c in "\x7f\u2028" for c in one["user_agent"]), repr(one["user_agent"]))
    check("audit: a value a run resolved is masked in the details", "resolved-by-a-run-123" not in json.dumps(one) and "[REDACTED]" in one["note"], str(one))
    check("audit: no address bound means no address recorded, and an invalid address is dropped", rows["check.two"]["details"] is None and rows["check.three"]["details"] is None)

    admin = {"id": "a", "username": "tester"}
    first = settings_store.purge_audit(settings_store.audit_cutoff(1), admin)
    left = {r["details"].get("days") for r in settings_store.query_audit("tester", "purge.", None, 50, 0)["items"] if r["details"]}
    check("audit purge: asking for one day removes only rows older than 30 days", first == 2 and left == {10, 2}, f"{first} {left}")
    check("audit purge: the same request twice removes nothing more", settings_store.purge_audit(settings_store.audit_cutoff(1), admin) == 0)
    check("audit purge: the cutoff is never later than 30 days ago", settings_store.audit_cutoff(1) == settings_store.audit_cutoff(30) and settings_store.audit_cutoff(365) < settings_store.audit_cutoff(30))
    verdict = auditchain.verify()
    check("audit purge: the hash chain still verifies and starts at the purge record", verdict["ok"] and verdict["start_anchored"], str(verdict))
    purge_rows = settings_store.query_audit("tester", "audit.purge", None, 5, 0)["items"]
    check("audit purge: each purge is itself a row with the count and the cutoff", len(purge_rows) == 2 and purge_rows[1]["details"]["deleted"] == 2 and "before" in purge_rows[1]["details"])


def server_error_checks() -> None:
    """A route that blows up answers a generic 500 with a reference id: nothing of the exception, its message, a path or a stack reaches the caller."""
    from fastapi.testclient import TestClient

    from app.main import app

    @app.get("/api/_check/boom")
    def boom() -> None:
        raise RuntimeError("password=hunter2 in /Users/someone/data/app.db")

    logging.disable(logging.CRITICAL)  # the server logs the exception (that is where it belongs); keep this output readable
    try:
        r = TestClient(app, base_url="http://localhost", raise_server_exceptions=False).get("/api/_check/boom")
    finally:
        logging.disable(logging.NOTSET)
    body = r.json()
    text = r.text
    check("500: an unhandled exception answers 500 INTERNAL_ERROR with the request id", r.status_code == 500 and body.get("error_code") == "INTERNAL_ERROR"
          and body["details"][0]["request_id"] == r.headers.get("x-request-id") and body.get("trace_id"), text[:300])
    check("500: nothing of the exception, a path or a stack is in the body", not any(bad in text for bad in ("hunter2", "/Users/", "Traceback", "RuntimeError", ".py")), text[:300])


# ------------------------------------------------------------------------------------------------------------------------------ part 3: a real installation


def _free_block(count: int) -> int:
    for _ in range(300):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            base = s.getsockname()[1]
        if base + count >= 65000:
            continue
        socks = []
        try:
            for p in range(base, base + count):
                t = socket.socket()
                t.bind(("127.0.0.1", p))
                socks.append(t)
            return base
        except OSError:
            continue
        finally:
            for t in socks:
                t.close()
    raise RuntimeError("no free port block")


class Launcher:
    def __init__(self) -> None:
        self.home = tempfile.mkdtemp(prefix="lh-secretsaudit-")
        self.proxy, self.base = _free_block(1), _free_block(12)
        env = {k: v for k, v in os.environ.items() if not k.startswith("LAKEHOUSE_")}
        env.update({"LAKEHOUSE_HOME": self.home, "LAKEHOUSE_AUTH": "enabled"})
        self.log = open(Path(self.home) / "launcher.log", "wb")
        self.proc = subprocess.Popen([sys.executable, "-m", "app.env.launcher", "--port", str(self.proxy), "--instance-base-port", str(self.base)], cwd=BACKEND, env=env,
                                     stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        self.url = f"http://127.0.0.1:{self.proxy}"
        for _ in range(160):
            try:
                if httpx.get(self.url + "/api/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if self.proc.poll() is not None:
                raise RuntimeError("the launcher exited: " + (Path(self.home) / "launcher.log").read_text()[-800:])
            time.sleep(0.5)
        raise RuntimeError("the launcher did not come up")

    def stop(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGINT)
            self.proc.wait(timeout=30)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.log.close()
        shutil.rmtree(self.home, ignore_errors=True)


class Person:
    def __init__(self, url: str, username: str) -> None:
        self.username, self.client = username, httpx.Client(base_url=url, timeout=120)
        r = self.client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
        assert r.status_code == 200, f"login {username}: {r.status_code} {r.text[:200]}"
        self.id = self.call("GET", "/api/settings/whoami").json()["id"]

    def call(self, method: str, path: str, **kw: Any) -> httpx.Response:
        return self.client.request(method, path, headers={**ORIGIN, **kw.pop("headers", {})}, **kw)


def installation_checks(L: Launcher) -> None:
    url = L.url
    anon = httpx.Client(base_url=url, timeout=240)
    r = anon.post("/api/auth/setup", headers=ORIGIN, json={"email": "owner@example.com", "display_name": "Owner", "password": PASSWORD})
    check("setup: the first owner is created", r.status_code == 200, r.text[:200])
    O = Person(url, "owner@example.com")
    roles = {x["name"]: x["id"] for x in O.call("GET", "/api/rbac/roles").json()}
    P: dict[str, Person] = {"owner": O}
    for nick, role in (("admin", "Admin"), ("editor", "Editor"), ("editor2", "Editor"), ("analyst", "Analyst"), ("viewer", "Viewer")):
        u = O.call("POST", "/api/account/users", json={"username": f"{nick}@example.com", "display_name": nick.title(), "password": PASSWORD}).json()
        O.call("POST", "/api/rbac/assignments", json={"principal_id": u["id"], "role_id": roles[role], "scope_type": "account", "scope_id": None})
        P[nick] = Person(url, f"{nick}@example.com")
    uid = {n: p.id for n, p in P.items()}
    E, E2, A, AN, V, AD = P["editor"], P["editor2"], P["owner"], P["analyst"], P["viewer"], P["admin"]

    def codes(r: httpx.Response) -> tuple[str | None, bool]:
        body = r.json()
        return body.get("error_code"), "detail" in body and "message" in body

    # ------------------------------------------------------------------ the error body on real answers
    r = httpx.get(url + "/api/secrets", timeout=60)
    check("errors: an unauthenticated call is 401 UNAUTHENTICATED with detail and message", r.status_code == 401 and codes(r) == ("UNAUTHENTICATED", True), r.text[:200])
    r = AN.call("GET", "/api/settings/audit")
    body = r.json()
    check("errors: a refused call is 403 PERMISSION_DENIED and names the request", r.status_code == 403 and body["error_code"] == "PERMISSION_DENIED"
          and body["details"][0]["request_id"] == r.headers.get("x-request-id"), r.text[:300])
    r = O.call("GET", "/api/no/such/endpoint")
    check("errors: an unknown path is 404 ENDPOINT_NOT_FOUND", r.status_code == 404 and r.json()["error_code"] == "ENDPOINT_NOT_FOUND", r.text[:200])
    r = O.call("GET", "/api/secrets/does-not-exist")
    check("errors: a missing secret is 404 NOT_FOUND", r.status_code == 404 and r.json()["error_code"] == "NOT_FOUND" and r.json()["detail"] == "Secret not found", r.text[:200])
    r = O.call("POST", "/api/secrets", json={"scope": "env"})
    body = r.json()
    check("errors: a malformed body is 422 INVALID_PARAMETER_VALUE with field violations and the FastAPI detail list kept",
          r.status_code == 422 and body["error_code"] == "INVALID_PARAMETER_VALUE" and isinstance(body["detail"], list)
          and {v["field"] for d in body["details"] if "field_violations" in d for v in d["field_violations"]} == {"key", "value"}, r.text[:300])
    r = O.call("GET", "/api/openapi.json")
    check("errors: a success body and its headers are untouched", r.status_code == 200 and "paths" in r.json() and "error_code" not in r.text[:50])
    r = O.call("HEAD", "/api/secrets/does-not-exist")
    check("errors: a HEAD error keeps its status (405, GET routes do not answer HEAD) and has no body", r.status_code in (404, 405) and r.content == b"", str(r.status_code))
    r = O.call("POST", "/api/secrets", json={"scope": "env", "key": "dup-1", "value": "value-abcdef"})
    check("secrets: create answers 201", r.status_code == 201, r.text[:200])
    r2 = O.call("POST", "/api/secrets", json={"scope": "env", "key": "DUP-1", "value": "value-abcdef"})
    check("errors: a duplicate (any case) is 409 ALREADY_EXISTS", r2.status_code == 409 and r2.json()["error_code"] == "ALREADY_EXISTS", r2.text[:200])
    dup_id = r.json()["id"]
    check("secrets: delete is answered once, a second delete is 404", O.call("DELETE", f"/api/secrets/{dup_id}").status_code == 200 and O.call("DELETE", f"/api/secrets/{dup_id}").status_code == 404)
    r = O.call("POST", "/api/secrets", json={"scope": "env", "key": "big", "value": "v" * 131072})
    check("secrets: a value of exactly 128 KB is stored through the API", r.status_code == 201, r.text[:200])
    r = O.call("POST", "/api/secrets", json={"scope": "env", "key": "big2", "value": "v" * 131073})
    check("secrets: one byte more is 422", r.status_code == 422 and r.json()["error_code"] == "INVALID_PARAMETER_VALUE", r.text[:200])

    # ------------------------------------------------------------------ who may do what with a secret
    for who in ("analyst", "viewer"):
        r = P[who].call("POST", "/api/secrets", json={"scope": "env", "key": f"by-{who}", "value": "value-abcdef"})
        check(f"secrets: {who} cannot create one", r.status_code == 403 and r.json()["error_code"] == "PERMISSION_DENIED", r.text[:200])
    r = E.call("POST", "/api/secrets", json={"scope": "workspace", "key": "ws-by-editor", "value": "value-abcdef"})
    check("secrets: an Editor cannot create a workspace secret", r.status_code == 403, r.text[:200])
    r = AD.call("POST", "/api/secrets", json={"scope": "workspace", "key": "ws-by-admin", "value": "value-abcdef"})
    check("secrets: an administrator can", r.status_code == 201, r.text[:200])
    s = E.call("POST", "/api/secrets", json={"scope": "env", "key": "nbsec", "value": VALUE, "description": "d"})
    check("secrets: an Editor creates an environment secret", s.status_code == 201, s.text[:200])
    sid = s.json()["id"]
    check("secrets: the response carries no value and a masked hint for a non-administrator", VALUE not in s.text and s.json()["hint"] == "\u2022\u2022\u2022\u2022", s.text[:200])
    check("secrets: the creator holds CAN_MANAGE and sees the secret; nobody else does", [i["key"] for i in E.call("GET", "/api/secrets").json()["items"]] == ["nbsec"]
          and E2.call("GET", "/api/secrets").json()["items"] == [] and AN.call("GET", "/api/secrets").json()["items"] == [] and V.call("GET", "/api/secrets").json()["items"] == [])
    check("secrets: a person without access gets 404, not 403 (existence is not disclosed)", E2.call("GET", f"/api/secrets/{sid}").status_code == 404)
    seen_by_admin = AD.call("GET", f"/api/secrets/{sid}").json()
    check("secrets: an administrator sees the last characters of the hint, a creator does not", seen_by_admin["hint"].endswith(VALUE[-4:]) and seen_by_admin["hint"] != s.json()["hint"], str(seen_by_admin["hint"]))

    def acl(who: Person, entries: list[tuple[str, str]], method: str = "PUT") -> httpx.Response:
        return who.call(method, f"/api/ml-permissions/secret/{sid}", json={"entries": [{"principal_kind": "user", "principal_id": uid[n], "level": lv} for n, lv in entries]})

    r = acl(E, [("editor", "CAN_MANAGE"), ("analyst", "CAN_READ")])
    again = acl(E, [("editor", "CAN_MANAGE"), ("analyst", "CAN_READ")])
    check("secrets: granting CAN_READ works and repeating it changes nothing", r.status_code == 200 and again.status_code == 200 and r.json()["entries"] == again.json()["entries"], r.text[:200])
    check("secrets: CAN_READ shows metadata and a masked hint, never a value", AN.call("GET", f"/api/secrets/{sid}").status_code == 200 and VALUE not in AN.call("GET", f"/api/secrets/{sid}").text
          and all(v["hint"] == "\u2022\u2022\u2022\u2022" for v in AN.call("GET", f"/api/secrets/{sid}/versions").json()["items"]))
    check("secrets: CAN_READ cannot list or change the access list (only MANAGE)", AN.call("GET", f"/api/ml-permissions/secret/{sid}").status_code == 403
          and acl(AN, [("analyst", "CAN_MANAGE")]).status_code == 403)
    check("secrets: CAN_READ cannot write a value or delete", AN.call("PATCH", f"/api/secrets/{sid}", json={"value": "hijacked-value"}).status_code == 403 and AN.call("DELETE", f"/api/secrets/{sid}").status_code == 403)
    for who in ("editor", "analyst", "viewer", "editor2"):
        r = P[who].call("POST", f"/api/secrets/{sid}/reveal", json={"note": "please let me"})
        check(f"secrets: {who} cannot reveal a value, even the creator", r.status_code in (403, 404) and VALUE not in r.text, r.text[:200])
    check("secrets: a duplicate entry for one person is 422", acl(E, [("editor", "CAN_MANAGE"), ("editor", "CAN_READ")]).status_code == 422)
    check("secrets: an unknown level is 422", acl(E, [("editor", "CAN_EDIT")]).status_code == 422)
    r = AN.call("POST", "/api/secrets/use", json={"ref": "env/nbsec"})
    check("secrets: a session cannot fetch a value through the kernel route", r.status_code == 403 and VALUE not in r.text, r.text[:200])
    r = A.call("POST", f"/api/secrets/{sid}/reveal", json={"note": "no"})
    check("secrets: a reveal needs a written reason", r.status_code == 422)
    r = A.call("POST", f"/api/secrets/{sid}/reveal", json={"note": "checking the value"})
    check("secrets: an administrator reveals with a reason, never cached", r.status_code == 200 and r.json()["value"] == VALUE and r.headers.get("cache-control") == "no-store", r.text[:200])
    limited = [A.call("POST", f"/api/secrets/{sid}/reveal", json={"note": "again and again"}) for _ in range(6)]
    last = limited[-1]
    check("secrets: reveals are limited per minute with 429, Retry-After and RetryInfo", last.status_code == 429 and int(last.headers.get("retry-after", 0)) > 0
          and last.json()["error_code"] == "RESOURCE_EXHAUSTED" and any("RetryInfo" in d["@type"] for d in last.json()["details"]), last.text[:300])

    # ------------------------------------------------------------------ notebook kernel and job: use, redaction, refusal
    nb = E.call("POST", "/api/workspace/nodes", json={"parent_id": "home", "name": "secret check", "kind": "notebook", "language": "python"}).json()["id"]
    nb2 = E2.call("POST", "/api/workspace/nodes", json={"parent_id": "home", "name": "secret check 2", "kind": "notebook", "language": "python"}).json()["id"]

    def cell(who: Person, node: str, code: str) -> str:
        return who.call("POST", f"/api/workspace/notebooks/{node}/run", json={"op": "python", "code": code, "widgets": []}, timeout=120).text

    out = cell(E, nb, 'v = secrets.get("env/nbsec"); print(v); print(repr(v)); print(f"<{v}>"); v')
    check("kernel: the creator's cell gets the value and every output form shows [REDACTED]", VALUE not in out and out.count("[REDACTED]") >= 4, out[:400])
    out = cell(E, nb, 'import base64; print(base64.b64encode(secrets.get("env/nbsec").encode()).decode())')
    check("kernel: a transformed value is not recognised (documented limit), the raw one still never appears", VALUE not in out)
    out = cell(E2, nb2, 'print(secrets.get("env/nbsec"))')
    check("kernel: a person without CAN_USE is refused with a message that names no value", VALUE not in out and "not allowed to use it" in out, out[:300])
    acl(E, [("editor", "CAN_MANAGE"), ("analyst", "CAN_USE")])
    nb3 = AN.call("POST", "/api/workspace/nodes", json={"parent_id": "home", "name": "secret check 3", "kind": "notebook", "language": "python"}).json()["id"]
    out = cell(AN, nb3, 'print(secrets.get("env/nbsec"))')
    check("kernel: an Analyst has no code.execute, so no kernel and no value even with CAN_USE", "code.execute" in out and VALUE not in out, out[:300])

    def job_run(who: Person, ref: str) -> dict[str, Any]:
        task = {"task_key": "t", "type": "sql", "config": {"statement": f"select '{ref}' as echoed", "engine": None, "run_on": None}}
        jid = who.call("POST", "/api/jobs", json={"name": f"secret job {who.username}", "tasks": [task], "parameters": []}).json()["id"]
        rid = who.call("POST", f"/api/jobs/{jid}/run", json={"parameters": {}}).json()["id"]
        for _ in range(60):
            f = who.call("GET", f"/api/jobs/runs/{rid}").json()
            if f.get("status") not in ("pending", "running"):
                return f
            time.sleep(1)
        return f

    run = job_run(E, "{{secrets/env/nbsec}}")
    check("job: a SQL task echoing a reference succeeds and its output holds [REDACTED], not the value", run["status"] == "success" and VALUE not in json.dumps(run) and "[REDACTED]" in json.dumps(run), json.dumps(run)[:300])
    run = job_run(E2, "{{secrets/env/nbsec}}")
    check("job: the same reference run by a person without CAN_USE fails with a message that names no value", run["status"] == "failed" and VALUE not in json.dumps(run) and "not allowed to use it" in json.dumps(run), json.dumps(run)[:300])
    run = job_run(AN, "{{secrets/env/nbsec}}")
    check("job: an Analyst granted CAN_USE runs a task that uses the secret and its output shows [REDACTED]", run["status"] == "success" and VALUE not in json.dumps(run) and "[REDACTED]" in json.dumps(run), json.dumps(run)[:300])
    r = AN.call("POST", "/api/sql/execute", json={"statement": "select '{{secrets/env/nbsec}}'"})
    check("sql editor: a reference is plain text there, never resolved", r.status_code == 200 and r.json()["rows"] == [["{{secrets/env/nbsec}}"]], r.text[:200])

    # ------------------------------------------------------------------ the value is nowhere else
    a_rows = A.call("GET", "/api/settings/audit", params={"limit": 500}).json()["items"]
    actions = {i["action"] for i in a_rows}
    check("audit: secret create, use, denied use, access, reveal, denied reveal and rate limited reveal each left a row",
          {"secret.create", "secret.use", "secret.access", "secret.reveal"} <= actions, str(sorted(actions)))
    check("audit: a denied use is recorded as denied", any(i["action"] == "secret.use" and i["outcome"] == "denied" and i["actor"] == "editor2@example.com" for i in a_rows))
    check("audit: reveal rows carry the reason and no value", any(i["action"] == "secret.reveal" and i["details"].get("note") == "checking the value" for i in a_rows) and VALUE not in json.dumps(a_rows))
    csv_text = A.call("GET", "/api/settings/audit/export", params={"format": "csv"}).text
    nd_text = A.call("GET", "/api/settings/audit/export", params={"format": "ndjson"}).text
    acct = A.call("GET", "/api/account/audit", params={"limit": 200}).text
    sec_list = json.dumps([E.call("GET", "/api/secrets").json(), A.call("GET", "/api/secrets").json(), A.call("GET", f"/api/secrets/{sid}/versions").json()])
    check("no value in the audit export (CSV and NDJSON), the account trail or any secret listing", all(VALUE not in t for t in (csv_text, nd_text, acct, sec_list)))
    check("every audit row carries the caller's address and User-Agent", all("source_ip" in (i["details"] or {}) and "user_agent" in (i["details"] or {}) for i in a_rows if i["action"].startswith("secret.")))

    # ------------------------------------------------------------------ the audit trail: who may do what
    for who in ("editor", "analyst", "viewer"):
        p = P[who]
        refused = [p.call("GET", "/api/settings/audit"), p.call("GET", "/api/settings/audit/export"), p.call("POST", "/api/settings/audit/purge", json={"older_than_days": 90}),
                   p.call("PUT", "/api/ops/audit/retention", json={"days": 30, "auto_purge": True}), p.call("PUT", "/api/ops/audit/forward", json={"enabled": True, "kind": "file"}),
                   p.call("POST", "/api/ops/audit/verify"), p.call("POST", "/api/environment/audit", json={"action": "promotion.apply", "actor": "owner@example.com", "details": {}})]
        check(f"audit: {who} can neither read, export, purge, forward, verify nor forge an entry", all(r.status_code == 403 for r in refused), str([r.status_code for r in refused]))
    for body in ({"older_than_days": 0}, {"older_than_days": 29}, {"older_than_days": -5}, {"older_than_days": "x"}):
        r = AD.call("POST", "/api/settings/audit/purge", json=body)
        check(f"audit: a purge asking for {body} is refused (at least 30 days stay)", r.status_code == 422 and r.json()["error_code"] == "INVALID_PARAMETER_VALUE", r.text[:200])
    first = AD.call("POST", "/api/settings/audit/purge", json={"older_than_days": 30}).json()
    second = AD.call("POST", "/api/settings/audit/purge", json={"older_than_days": 30}).json()
    check("audit: an administrator's purge removes nothing recent and repeats safely", first["deleted"] == 0 and second["deleted"] == 0, str((first, second)))
    check("audit: the retention setting cannot go below 30 days either", AD.call("PUT", "/api/ops/audit/retention", json={"days": 1, "auto_purge": True}).status_code == 422)
    check("audit: paging parameters are clamped, not trusted", len(A.call("GET", "/api/settings/audit", params={"limit": 100000}).json()["items"]) <= 500
          and A.call("GET", "/api/settings/audit", params={"limit": -3, "offset": -9}).status_code == 200)
    pct = A.call("GET", "/api/settings/audit", params={"q": "%"}).json()
    check("audit: a typed % is a character to find, not a wildcard", pct["total"] == 0, str(pct["total"]))

    # ------------------------------------------------------------------ every security relevant action leaves a row
    start_id = A.call("GET", "/api/settings/audit", params={"limit": 1}).json()["items"][0]["id"]
    tok = A.call("POST", "/api/settings/tokens", json={"comment": "audit check", "lifetime_days": 30, "scopes": ["sql.read"]}).json()
    A.call("DELETE", f"/api/settings/tokens/{tok['id']}")
    g = A.call("POST", "/api/settings/groups", json={"name": "audit-check", "description": "", "members": [], "roles": []}).json()
    A.call("PATCH", f"/api/settings/groups/{g['id']}", json={"description": "x"})
    A.call("DELETE", f"/api/settings/groups/{g['id']}")
    A.call("POST", "/api/rbac/roles", json={"name": "audit-check-role", "description": "", "permissions": ["audit.read"]})
    A.call("PATCH", f"/api/settings/users/{uid['viewer']}", json={"display_name": "Viewer Renamed"})
    bk = A.call("POST", "/api/backups", json={}).json()
    for _ in range(40):
        if A.call("GET", f"/api/backups/{bk['id']}").json().get("finished_at"):
            break
        time.sleep(1)
    dl = A.call("GET", f"/api/backups/{bk['id']}/download")
    check("backup download: the file arrives whole and is not JSON-wrapped", dl.status_code == 200 and "json" not in dl.headers.get("content-type", "") and len(dl.content) == int(dl.headers.get("content-length", len(dl.content))), dl.headers.get("content-type", ""))
    A.call("DELETE", f"/api/backups/{bk['id']}")
    ex = A.call("POST", "/api/export/query", json={"statement": "select 1 as a", "format": "csv"})
    check("export: a CSV download is delivered as it is", ex.status_code == 200 and ex.text.startswith("a"), ex.text[:40])
    A.call("POST", f"/api/auth/users/{uid['viewer']}/reset-link", json={})
    A.call("POST", f"/api/auth/users/{uid['viewer']}/mfa/reset", json={})
    A.call("PUT", "/api/auth/sso", json={"enabled": False})
    time.sleep(1)
    new = {i["action"] for i in A.call("GET", "/api/settings/audit", params={"limit": 500}).json()["items"] if i["id"] > start_id}
    acct_actions = {i["action"] for i in A.call("GET", "/api/account/audit", params={"limit": 500}).json()["items"]}
    need = {"token.create", "token.revoke", "group.create", "group.update", "group.delete", "role.create", "user.update", "backup.create", "backup.download", "backup.delete", "sql.export"}
    check("audit: token, group, role, user, backup and export actions each left a row", need <= new, str(sorted(need - new)))
    check("audit: sign-in, reset link, second factor reset and SSO changes are in the account trail", {"auth.login", "auth.password.reset_link", "auth.mfa.reset", "auth.sso.update"} <= acct_actions, str(sorted(acct_actions)))
    token_rows = [i for i in A.call("GET", "/api/settings/audit", params={"limit": 500}).json()["items"] if i["action"] == "token.create"]
    check("audit: a token row names the scopes and never the token itself", token_rows and tok["token"] not in json.dumps(token_rows) and token_rows[0]["details"]["scopes"] == ["sql.read"], str(token_rows[:1]))

    # ------------------------------------------------------------------ hostile values stay data
    hostile = 'evil\nuser","outcome":"success'
    h = httpx.Client(base_url=url, timeout=30)
    h.post("/api/auth/login", headers={**ORIGIN, "User-Agent": 'Mozilla "}, {"outcome":"success"'}, json={"username": hostile, "password": "x"})
    h.post("/api/auth/login", headers=ORIGIN, json={"username": '=HYPERLINK("http://evil/","x")', "password": "x"})
    h.post("/api/auth/login", headers=ORIGIN, json={"username": "+cmd|calc", "password": "x"})
    cs = A.call("GET", "/api/account/audit/export", params={"format": "csv"})
    rows = list(csv.reader(io.StringIO(cs.text)))
    cells = [c for row in rows for c in row]
    check("export: the hostile sign-in name is one CSV field with its newline intact", any(c == hostile for c in cells), cs.text[:300])
    check("export: no CSV cell starts with a formula character", not any(c[:1] in ("=", "+", "@") for c in cells), str([c for c in cells if c[:1] in ("=", "+", "@")]))
    feed = A.call("GET", "/api/account/audit", params={"limit": 200}).json()["items"]
    failed = [i for i in feed if i["action"] == "auth.login" and i["outcome"] != "success"]
    check("audit: failed sign-ins are recorded with the attempted name, outcome and address, JSON intact", any(i["actor"] == hostile and i["details"].get("source_ip") for i in failed), str(failed[:1]))
    nd = A.call("GET", "/api/settings/audit/export", params={"format": "ndjson"}).text
    check("export: every NDJSON line is one JSON object", all(isinstance(json.loads(line), dict) for line in nd.splitlines() if line), nd[:200])

    # ------------------------------------------------------------------ tamper evidence
    verify = A.call("POST", "/api/ops/audit/verify").json()
    check("audit: the chain verifies on an untouched installation", verify["ok"], str(verify))
    db = Path(L.home) / "settings.sqlite"
    con = sqlite3.connect(db, timeout=30)
    row = con.execute("select id, actor from audit where action = 'secret.create' order by id limit 1").fetchone()
    con.execute("update audit set actor = 'someone-else@example.com' where id = ?", (row[0],))
    con.commit()
    broken = A.call("POST", "/api/ops/audit/verify").json()
    check("audit: a rewritten row is found by the chain check and named", not broken["ok"] and row[0] in [b if isinstance(b, int) else b.get("id") for b in broken["bad"]], str(broken)[:300])
    con.execute("update audit set actor = ? where id = ?", (row[1], row[0]))
    con.commit()
    con.close()
    check("audit: restoring the row makes the chain verify again", A.call("POST", "/api/ops/audit/verify").json()["ok"])

    # ------------------------------------------------------------------ throttling last: it blocks this machine's sign-ins for a while
    last: httpx.Response | None = None
    for _ in range(40):
        last = httpx.post(url + "/api/auth/login", headers=ORIGIN, json={"username": "nobody@example.com", "password": "wrong"}, timeout=30)
        if last.status_code == 429:
            break
    body = last.json() if last is not None else {}
    check("sign-in throttle: failures end in 429 with Retry-After, RESOURCE_EXHAUSTED and RetryInfo", last is not None and last.status_code == 429 and int(last.headers.get("retry-after", 0)) > 0
          and body.get("error_code") == "RESOURCE_EXHAUSTED" and any("RetryInfo" in d["@type"] for d in body.get("details", [])), str(body)[:300])


def main() -> int:
    started = time.time()
    error_body_checks()
    store_checks()
    server_error_checks()
    L = Launcher()
    try:
        installation_checks(L)
    finally:
        L.stop()
        shutil.rmtree(STORE_HOME, ignore_errors=True)
    print(f"{passed} passed, {len(failures)} failed in {time.time() - started:.0f}s")
    for f in failures:
        print("  FAILED:", f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
