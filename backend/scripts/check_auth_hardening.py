#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the authentication hardening. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_auth_hardening.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled. It checks that:

  tokens           an API token cannot create further tokens; a signed-in session can
  login throttle   one address and user is stopped after 8 failures, one user across addresses after 40, one address across users after 60
  throttle table   the failure table stays bounded when every attempt uses a new username
  origins          "*" and "null" never become allowed CORS origins; the cookie Secure flag follows an https public URL
  host and origin  a Host header that is not a configured name is refused with 400 at the edge, and a forged Host never makes an attacker's Origin the API's own (CSRF
                   check); X-Forwarded-Host is never believed, X-Forwarded-Proto only from a trusted proxy; a matrix of Host, Origin, configured origins and peers
  proxy claim      a signed claim with non-ASCII bytes is refused instead of raising; claims for another environment are refused
  app token        a hosted-app token is bound to its environment
  passwords        scrypt N=2^15 r=8 p=3; a hash made with the old parameters still verifies and is upgraded at the next sign-in; a lone surrogate fails like a
                   wrong password instead of raising
  webhook          a chunked git webhook body above the cap is refused with 413
  client address   the caller's address behind a reverse proxy (app/clientip.py): believed only from a trusted proxy, X-Forwarded-For or CF-Connecting-IP, per-visitor
                   throttles behind a proxy, no way to rotate the address with a header from anyone else
  websocket        the hosted-app WebSocket bridge refuses a person who is not assigned to a restricted workspace or still has to enrol a second factor
  validation       a rejected request body answers 422 with type, loc and msg only: a lone surrogate in a JSON string no longer turns the answer into a 500, a value that
                   was refused (a password of the wrong length) is never echoed back, on the instance app and on the sign-in app the control-plane proxy serves
"""
import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-authhard-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import config, passwords, store, tokens  # noqa: E402
from app.clientip import ClientIPMiddleware  # noqa: E402
from app.env import signing  # noqa: E402
from app.main import app  # noqa: E402
from app.routers import webhooks as webhook_router  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
ORIGIN = {"Origin": "http://localhost:3000"}


def check(name: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        failures.append(name)


def main() -> int:
    client = TestClient(app)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})  # the owner is an administrator: an all-permissions token needs this switch
    _, owner_token = settings_store.create_token(owner["id"], creator=owner, comment="hardening check", lifetime_days=1, all_permissions=True, allow_admin=True)
    bearer = {"Authorization": f"Bearer {owner_token}"}

    # ---- tokens cannot mint tokens
    r = client.post("/api/settings/tokens", headers=bearer, json={"comment": "child", "lifetime_days": 1})
    check("tokens: a token cannot create another token (403)", r.status_code == 403)

    # ---- login throttle (the failure counters are under test here, not the per-address request limit of the sign-in class, so that one is off meanwhile)
    from app.ops import limits  # noqa: E402
    limits.save({"enabled": False})
    def attempt(username: str, host: str) -> int:
        return TestClient(app, client=(host, 50000)).post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": "wrong-password-1"}).status_code

    codes = [attempt("victim@example.com", "10.0.0.1") for _ in range(9)]
    check("throttle: 8 failures from one address for one user, then 429", codes[:8] == [401] * 8 and codes[8] == 429)
    check("throttle: another address can still try that user", attempt("victim@example.com", "10.0.0.2") == 401)
    store._fails.clear()
    codes = [attempt("rotating@example.com", f"10.1.0.{i}") for i in range(41)]
    check("throttle: 40 failures against one user from many addresses, then 429", codes[:40] == [401] * 40 and codes[40] == 429)
    store._fails.clear()
    codes = [attempt(f"user{i}@example.com", "10.2.0.1") for i in range(61)]
    check("throttle: 60 failures from one address against many users, then 429", codes[:60] == [401] * 60 and codes[60] == 429)
    limits.save({"enabled": True})
    store._fails.clear()
    before = store.THROTTLE_MAX_KEYS
    store.THROTTLE_MAX_KEYS = 50
    for i in range(500):
        store.record_failure(f"login|flood{i}")
    check("throttle table: stays bounded when every attempt uses a new key", len(store._fails) <= 50)
    store.THROTTLE_MAX_KEYS = before
    store._fails.clear()

    # ---- origins and cookie flags
    os.environ["LAKEHOUSE_ORIGINS"] = "*, null, https://*.evil.example, http://localhost:3000/"
    check("origins: wildcard and null entries are dropped", config.allowed_origins() == ["http://localhost:3000"])
    os.environ["LAKEHOUSE_ORIGINS"] = "*"
    check("origins: a wildcard-only setting falls back to the default origin", config.allowed_origins() == ["http://localhost:3000"])
    os.environ.pop("LAKEHOUSE_ORIGINS")
    check("cookies: not Secure on plain http by default", config.cookie_secure("http") is False)
    os.environ["LAKEHOUSE_PUBLIC_URL"] = "https://studio.example.com"
    check("cookies: Secure when the public URL is https, even behind a TLS-terminating proxy", config.cookie_secure("http") is True)
    os.environ.pop("LAKEHOUSE_PUBLIC_URL")

    # ---- the Host header and the CSRF Origin check (vuln-0004: a forged Host made an attacker's Origin the API's own). Each row: environment, TCP peer, headers, expected
    # status at the edge and, when the request got through, what origin_ok said.
    from starlette.applications import Starlette  # noqa: E402
    from starlette.responses import JSONResponse  # noqa: E402
    from starlette.routing import Route, WebSocketRoute  # noqa: E402
    from starlette.websockets import WebSocketDisconnect  # noqa: E402

    from app.auth import middleware as auth_middleware  # noqa: E402

    async def verdict(request):
        return JSONResponse({"origin_ok": auth_middleware.origin_ok({k.decode().lower(): v.decode() for k, v in request.scope["headers"]}, request.scope)})

    async def socket(ws):
        await ws.accept()
        await ws.close()

    edge = ClientIPMiddleware(auth_middleware.HostGuardMiddleware(Starlette(routes=[Route("/p", verdict, methods=["GET", "POST"]), WebSocketRoute("/ws", socket)]), edge=True))

    def edge_call(peer: str, **headers: str) -> tuple[int, bool | None]:
        r = TestClient(edge, client=(peer, 50000)).post("/p", headers={k.replace("_", "-"): v for k, v in headers.items()})
        return r.status_code, r.json().get("origin_ok") if r.status_code == 200 else None

    def with_env(env: dict[str, str], rows: list[tuple[str, str, dict[str, str], tuple[int, bool | None]]]) -> None:
        for key, value in env.items():
            os.environ[key] = value
        try:
            for label, peer, headers, expected in rows:
                got = edge_call(peer, **headers)
                if got != expected:
                    print(f"      {label}: got {got}, wanted {expected}")
                check(f"host and origin: {label}", got == expected)
        finally:
            for key in env:
                os.environ.pop(key, None)

    L, X = "127.0.0.1", "10.9.9.9"
    with_env({}, [  # nothing configured: loopback names only
        ("default, the web app at localhost:3000 calls the API at localhost:8000", L, {"Host": "localhost:8000", "Origin": "http://localhost:3000"}, (200, True)),
        ("default, a page of the API itself on 127.0.0.1 is same-origin", L, {"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:8000"}, (200, True)),
        ("default, a page of the API itself on [::1] is same-origin", L, {"Host": "[::1]:8000", "Origin": "http://[::1]:8000"}, (200, True)),
        ("default, the PoC: a forged Host equal to the attacker's Origin is refused with 400 before anything runs", L, {"Host": "evil.example", "Origin": "http://evil.example"}, (400, None)),
        ("default, the control: a foreign Origin with the real Host", L, {"Host": "localhost:8000", "Origin": "http://evil.example"}, (200, False)),
        ("default, X-Forwarded-Host never makes an Origin ours", L, {"Host": "localhost:8000", "X-Forwarded-Host": "evil.example", "Origin": "http://evil.example"}, (200, False)),
        ("default, a forged Host is refused even when X-Forwarded-Host names a good one", L, {"Host": "evil.example", "X-Forwarded-Host": "localhost", "Origin": "http://localhost"}, (400, None)),
        ("default, the opaque origin null is not ours", L, {"Host": "localhost:8000", "Origin": "null"}, (200, False)),
        ("default, a look-alike port on the loopback name is not ours", L, {"Host": "localhost:8000", "Origin": "http://localhost:8001"}, (200, False)),
        ("default, userinfo in the Host is not a name", L, {"Host": "localhost:8000@evil.example", "Origin": "http://localhost:8000@evil.example"}, (400, None)),
        ("default, a LAN address nobody configured is refused", L, {"Host": "192.168.1.5:8000", "Origin": "http://192.168.1.5:8000"}, (400, None)),
        ("default, an unknown Host is refused without an Origin too (GET, health probes from an unlisted name)", X, {"Host": "evil.example"}, (400, None)),
    ])
    with_env({"LAKEHOUSE_ORIGINS": "https://studio.example.com"}, [  # production behind Caddy: the public Host, X-Forwarded-Proto from loopback
        ("production, the web app's own origin", L, {"Host": "studio.example.com", "X-Forwarded-Proto": "https", "Origin": "https://studio.example.com"}, (200, True)),
        ("production, the PoC against the public name is refused", L, {"Host": "evil.example", "Origin": "https://evil.example", "X-Forwarded-Proto": "https"}, (400, None)),
        ("production, a foreign Origin on the public Host", L, {"Host": "studio.example.com", "X-Forwarded-Proto": "https", "Origin": "https://evil.example", "X-Forwarded-Host": "evil.example"}, (200, False)),
        ("production, the loopback name still works for the platform's own calls", L, {"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:8000"}, (200, True)),
    ])
    with_env({"LAKEHOUSE_ALLOWED_HOSTS": "intranet.example"}, [  # an allowed name without LAKEHOUSE_ORIGINS: the own origin counts, over the scheme a trusted proxy reports
        ("allowed host, same-origin over http", L, {"Host": "intranet.example:8000", "Origin": "http://intranet.example:8000"}, (200, True)),
        ("allowed host, a https Origin on a plain http request is not ours", L, {"Host": "intranet.example", "Origin": "https://intranet.example"}, (200, False)),
        ("allowed host, X-Forwarded-Proto from a trusted proxy sets the scheme", L, {"Host": "intranet.example", "X-Forwarded-Proto": "https", "Origin": "https://intranet.example"}, (200, True)),
        ("allowed host, X-Forwarded-Proto from anyone else is ignored", X, {"Host": "intranet.example", "X-Forwarded-Proto": "https", "Origin": "https://intranet.example"}, (200, False)),
    ])
    with_env({"LAKEHOUSE_ORIGINS": "http://192.168.1.5:3000"}, [  # first run on a LAN address, set up the supported way
        ("LAN, the web app at the configured LAN origin calls the API at the same address", X, {"Host": "192.168.1.5:8000", "Origin": "http://192.168.1.5:3000"}, (200, True)),
        ("LAN, another address is still refused", X, {"Host": "192.168.1.6:8000", "Origin": "http://192.168.1.6:3000"}, (400, None)),
    ])
    refused = TestClient(edge).post("/p", headers={"Host": "192.168.1.5:8000"})
    check("host and origin: the 400 names the problem and the setting to change",
          refused.status_code == 400 and refused.json()["code"] == "host_not_allowed" and refused.json()["setting"] == "LAKEHOUSE_ALLOWED_HOSTS" and "LAKEHOUSE_ORIGINS" in refused.json()["detail"])
    try:
        with TestClient(edge).websocket_connect("/ws", headers={"Host": "evil.example", "Origin": "http://evil.example"}):
            ws_refused = False
    except WebSocketDisconnect as e:
        ws_refused = e.code == 4403
    check("host and origin: a WebSocket with a forged Host is closed with 4403", ws_refused)
    forged = TestClient(app).post("/api/auth/login", headers={"Host": "evil.example", "Origin": "http://evil.example"}, json={"username": "who@example.com", "password": "wrong-password-1"})
    check("host and origin: the sign-in routes of the API itself no longer accept an Origin equal to a forged Host (403)", forged.status_code == 403)

    # ---- signed proxy claim
    good = signing.sign({"env": "dev", "principal": None})
    check("claim: valid claim is accepted", signing.verify(good, "dev") is not None)
    check("claim: a claim for another environment is refused", signing.verify(good, "prod") is None)
    try:
        refused = signing.verify("e30=.\u00e9\u00e9\u00e9", "dev") is None
    except Exception:  # noqa: BLE001
        refused = False
    check("claim: non-ASCII signature is refused without raising", refused)

    # ---- hosted app token
    check("app token: verifies in its own environment", tokens.verify_app_token("app1", tokens.app_token("app1", "dev"), "dev"))
    check("app token: refused in another environment", not tokens.verify_app_token("app1", tokens.app_token("app1", "dev"), "prod"))
    check("app token: non-ASCII value is refused without raising", tokens.verify_app_token("app1", "\u00e9", "dev") is False)

    # ---- a rejected body is answered without the values that were sent
    from app.env.proxy import _auth_app  # noqa: E402
    lone_surrogate = b'{"username": "a\\ud800", "password": "x"}'  # legal JSON, not writable as UTF-8
    too_long = "Z" * 1001
    for label, served in (("instance", app), ("sign-in app", _auth_app())):
        lenient = TestClient(served, client=("10.7.0.1", 50000), raise_server_exceptions=False)
        r = lenient.post("/api/auth/login", headers={**ORIGIN, "content-type": "application/json"}, content=lone_surrogate)
        check(f"validation ({label}): a lone surrogate in a JSON string is a 422, not a 500", r.status_code == 422 and isinstance(r.json().get("detail"), list))
        r = lenient.post("/api/auth/login", headers=ORIGIN, json={"username": "who@example.com", "password": too_long})
        check(f"validation ({label}): a refused value is not echoed back, only type, loc and msg", r.status_code == 422 and too_long not in r.text
              and all(set(e) == {"type", "loc", "msg"} for e in r.json()["detail"]))

    # ---- a JSON body that cannot be stored (unpaired surrogate) is refused at the door; an integer beyond 64 bits is a 422, not SQLite's overflow as a 500
    import asyncio  # noqa: E402
    import json as _json  # noqa: E402

    from fastapi import FastAPI  # noqa: E402

    from app import validation  # noqa: E402

    def through_guard(method: str, content_type: str, chunks: list[bytes]) -> tuple[int, bytes | None]:
        """Send one request through SurrogateGuardMiddleware in front of an app that echoes what it read; returns (status, body the app saw or None when it was not reached)."""
        seen: dict[str, bytes] = {}
        out: dict[str, int] = {}

        async def inner(scope, receive, send):
            body = b""
            while True:
                m = await receive()
                body += m.get("body", b"")
                if not m.get("more_body", False):
                    break
            seen["body"] = body
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        async def run() -> None:
            queue = [{"type": "http.request", "body": c, "more_body": i < len(chunks) - 1} for i, c in enumerate(chunks)]

            async def receive():
                return queue.pop(0) if queue else {"type": "http.disconnect"}

            async def send(m):
                if m["type"] == "http.response.start":
                    out["status"] = m["status"]

            await validation.SurrogateGuardMiddleware(inner)({"type": "http", "method": method, "headers": [(b"content-type", content_type.encode())]}, receive, send)

        asyncio.run(run())
        return out.get("status", 0), seen.get("body")

    for label, raw in (("a lone high surrogate", b'{"a": "x\\ud800y"}'), ("a lone low surrogate", b'{"a": "\\udfff"}'), ("one in a key", b'{"\\ud800": 1}'),
                       ("one nested in a list", b'{"a": [{"b": ["\\uD83D"]}]}'), ("one split across body chunks", b'{"a": "\\ud800"}')):
        parts = [raw[:10], raw[10:]] if "split" in label else [raw]  # the escape is cut in two chunks
        status, reached = through_guard("POST", "application/json; charset=utf-8", parts)
        check(f"surrogate guard: {label} is a 422 and the route is never reached", status == 422 and reached is None)
    for label, raw in (("a valid pair (an emoji written as two escapes)", b'{"a": "\\ud83d\\ude00"}'), ("an escaped backslash before the text ud800", b'{"a": "\\\\ud800"}'),
                       ("text that is not JSON", b'\\ud800 not json')):
        status, reached = through_guard("PUT", "application/json", [raw])
        check(f"surrogate guard: {label} passes through unchanged", status == 200 and reached == raw)
    status, reached = through_guard("POST", "text/plain", [b'{"a": "\\ud800"}'])
    check("surrogate guard: only JSON bodies are inspected", status == 200 and reached == b'{"a": "\\ud800"}')
    status, reached = through_guard("GET", "application/json", [b'{"a": "\\ud800"}'])
    check("surrogate guard: only POST, PUT and PATCH are inspected", status == 200)
    status, reached = through_guard("POST", "application/json", [b'{"a": 1}'[:4], b'{"a": 1}'[4:]])
    check("surrogate guard: a chunked body is replayed in one piece", status == 200 and reached == b'{"a": 1}')

    overflow_app = FastAPI()
    overflow_app.add_exception_handler(OverflowError, validation.overflow_handler)

    @overflow_app.get("/n")
    def _overflow() -> None:
        raise OverflowError("Python int too large to convert to SQLite INTEGER")

    r = TestClient(overflow_app, raise_server_exceptions=False).get("/n")
    check("overflow: a number beyond 64 bits answers 422 with a readable message", r.status_code == 422 and r.json()["detail"][0]["type"] == "int_out_of_range" and "Python int" not in r.text)
    lenient = TestClient(_auth_app(), client=("10.7.0.2", 50000), raise_server_exceptions=False)
    r = lenient.post("/api/auth/invites/%s/accept" % ("9" * 40), headers={**ORIGIN, "content-type": "application/json"}, content=_json.dumps({"password": "x"}).encode())
    check("overflow: a sign-in route given a 40-digit path value never answers 5xx", r.status_code < 500)

    # ---- password hashing parameters
    new = passwords.hash_password("correct horse battery")
    check("passwords: new hashes use p=3", new.split("$")[1:4] == ["32768", "8", "3"] and not passwords.needs_rehash(new))
    legacy = "$".join(["scrypt", "32768", "8", "1", new.split("$")[4], __import__("base64").b64encode(
        passwords._derive("correct horse battery", __import__("base64").b64decode(new.split("$")[4]), 2**15, 8, 1)).decode()])
    check("passwords: a hash with the old parameters verifies and is flagged for upgrade", passwords.verify_password("correct horse battery", legacy) and passwords.needs_rehash(legacy))
    check("passwords: a lone surrogate is a wrong password, not an error", passwords.verify_password("\ud800", None) is False and passwords.verify_password("\ud800", new) is False)
    store.set_hash(owner["id"], legacy)
    ok = TestClient(app).post("/api/auth/login", headers=ORIGIN, json={"username": owner["username"], "password": "correct horse battery"})
    check("passwords: sign-in succeeds with the old hash and upgrades it", ok.status_code == 200 and not passwords.needs_rehash(store.get_hash(owner["id"])))

    # ---- webhook body cap while streaming
    def chunks():
        for _ in range(3):
            yield b"x" * (webhook_router.webhooks.MAX_BODY // 2)

    r = client.post("/api/webhooks/git/github/anyrepo", content=chunks())
    check("webhook: chunked body above the cap is refused (413)", r.status_code == 413)

    # ---- the caller's address behind a reverse proxy: one resolver, believed only from a trusted proxy
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    from app import clientip
    from app.env.proxy import _auth_app

    def raw(*pairs: tuple[str, str]) -> list[tuple[bytes, bytes]]:
        return [(k.encode(), v.encode()) for k, v in pairs]

    for var in (clientip.HEADER_ENV, clientip.PROXIES_ENV):
        os.environ.pop(var, None)
    check("client address: a request straight from a browser keeps its own address", clientip.resolve("203.0.113.9", []) == "203.0.113.9")
    check("client address: a proxy on loopback names the caller in X-Forwarded-For", clientip.resolve("127.0.0.1", raw(("x-forwarded-for", "198.51.100.7"))) == "198.51.100.7")
    check("client address: ... also from ::1 and with a port", clientip.resolve("::1", raw(("x-forwarded-for", "198.51.100.7:4411"))) == "198.51.100.7")
    check("client address: an untrusted peer cannot choose its own address", clientip.resolve("203.0.113.9", raw(("x-forwarded-for", "10.0.0.1"), ("cf-connecting-ip", "10.0.0.1"))) == "203.0.113.9")
    check("client address: the last entry that is not itself a trusted proxy is the caller",
          clientip.resolve("127.0.0.1", raw(("x-forwarded-for", "1.1.1.1, 198.51.100.7, 127.0.0.1"))) == "198.51.100.7")
    check("client address: a malformed entry leaves the peer in place", clientip.resolve("127.0.0.1", raw(("x-forwarded-for", "198.51.100.7, not-an-address"))) == "127.0.0.1")
    os.environ[clientip.HEADER_ENV] = "CF-Connecting-IP"
    check("client address: Cloudflare mode reads CF-Connecting-IP and ignores X-Forwarded-For",
          clientip.resolve("127.0.0.1", raw(("cf-connecting-ip", "198.51.100.8"), ("x-forwarded-for", "1.1.1.1"))) == "198.51.100.8")
    check("client address: ... but only from a trusted proxy", clientip.resolve("203.0.113.9", raw(("cf-connecting-ip", "198.51.100.8"))) == "203.0.113.9")
    check("client address: ... and two of them are not believed", clientip.resolve("127.0.0.1", raw(("cf-connecting-ip", "198.51.100.8"), ("cf-connecting-ip", "198.51.100.9"))) == "127.0.0.1")
    os.environ[clientip.PROXIES_ENV] = "10.0.0.0/8"
    check("client address: only the listed proxies are trusted", clientip.resolve("10.1.2.3", raw(("cf-connecting-ip", "198.51.100.8"))) == "198.51.100.8"
          and clientip.resolve("127.0.0.1", raw(("cf-connecting-ip", "198.51.100.8"))) == "127.0.0.1")
    os.environ[clientip.HEADER_ENV] = "X-Real-IP"
    try:
        clientip.config()
        refused = False
    except ValueError:
        refused = True
    os.environ[clientip.HEADER_ENV] = "X-Forwarded-For"
    os.environ[clientip.PROXIES_ENV] = "not-a-network"
    try:
        clientip.config()
        refused = False
    except ValueError:
        pass
    check("client address: an unknown header name or an invalid proxy list is a start-up error, not a silent default", refused)
    for var in (clientip.HEADER_ENV, clientip.PROXIES_ENV):
        os.environ.pop(var, None)

    async def who(request):
        return JSONResponse({"client": request.client.host, "scheme": request.url.scheme})

    probe = ClientIPMiddleware(Starlette(routes=[Route("/who", who)]))

    def seen(peer: str, **headers: str) -> dict:
        return TestClient(probe, client=(peer, 50000)).get("/who", headers=headers).json()

    check("client address: the middleware gives the app the caller's address and scheme from a trusted proxy",
          seen("127.0.0.1", **{"X-Forwarded-For": "198.51.100.7", "X-Forwarded-Proto": "https"}) == {"client": "198.51.100.7", "scheme": "https"})
    check("client address: ... and ignores both from anyone else", seen("203.0.113.9", **{"X-Forwarded-For": "198.51.100.7", "X-Forwarded-Proto": "https"}) == {"client": "203.0.113.9", "scheme": "http"})

    limits.save({"enabled": False})  # the failure counters are under test, not the per-address request limit
    front = ClientIPMiddleware(_auth_app())  # what the launcher serves: the sign-in routes behind the resolver

    def via(peer: str, visitor: str) -> int:
        return TestClient(front, client=(peer, 50000)).post("/api/auth/login", headers={**ORIGIN, "X-Forwarded-For": visitor},
                                                           json={"username": "proxied@example.com", "password": "wrong-password-1"}).status_code

    store._fails.clear()
    codes = [via("127.0.0.1", "198.51.100.1") for _ in range(9)]
    check("client address: behind a proxy one visitor is stopped after 8 failures", codes[:8] == [401] * 8 and codes[8] == 429)
    check("client address: ... and another visitor behind the same proxy is not", via("127.0.0.1", "198.51.100.2") == 401)
    store._fails.clear()
    codes = [via("203.0.113.9", f"198.51.100.{i}") for i in range(9)]
    check("client address: a direct caller cannot rotate its address with a header to dodge the throttle", codes[:8] == [401] * 8 and codes[8] == 429)
    limits.save({"enabled": True})
    store._fails.clear()

    # ---- the WebSocket bridge applies the account rules of the HTTP path before it connects
    from app.auth.middleware import Resolved
    from app.env import proxy as proxy_module
    from app.stores import account as account_store

    stranger = settings_store.create_principal("user", "stranger@example.com", "stranger", [], [])
    account_store.set_workspace_state("walled", restrict_access=True)
    gate = proxy_module.Proxy.__new__(proxy_module.Proxy)  # no manager or instance: a refused caller never gets that far

    async def authenticate(scope, headers, slug, path):
        return Resolved(stranger, "session")

    async def not_reached(slug):
        raise AssertionError("the instance was contacted for a refused caller")

    gate._authenticate, gate._ready = authenticate, not_reached

    def websocket(slug: str) -> list[dict]:
        sent: list[dict] = []

        async def send(message):
            sent.append(message)

        async def receive():
            return {"type": "websocket.connect"}

        scope = {"type": "websocket", "path": "/api/apps/x/proxy/", "headers": [], "client": ("127.0.0.1", 1)}
        asyncio.run(gate._websocket(scope, receive, send, {}, slug, scope["path"]))
        return sent

    check("websocket: a person who is not assigned to a restricted workspace is refused before the instance is contacted", websocket("walled") == [{"type": "websocket.close", "code": 4403}])
    store.set_hash(stranger["id"], passwords.hash_password("Websocket-Check-Passw0rd!x1"))
    account_store.update_settings({"mfa_required": True})
    check("websocket: so is a person who must still enrol a second factor", websocket("open-workspace") == [{"type": "websocket.close", "code": 4403}])
    account_store.update_settings({"mfa_required": False})
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
    print("\nFAILED: " + ", ".join(failures) if failures else "\nall checks passed")
    sys.exit(code)
