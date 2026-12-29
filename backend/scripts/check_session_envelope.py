#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the browser-facing security envelope. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_session_envelope.py

Starts two isolated launchers on throwaway data roots with sign-in on: one the way a developer runs it (web app on http://localhost:3000) and one that mimics
production (LAKEHOUSE_PUBLIC_URL and LAKEHOUSE_ORIGINS on https, LAKEHOUSE_COOKIE_SECURE=1, TLS ended by a proxy that sends X-Forwarded-Proto). It plays an anonymous
visitor and signed-in people over HTTP and checks:

  cookies          flags of the session, logout and trusted-device cookies on http and https, a new session id at every sign-in (a cookie set before sign-in is ignored),
                   forged cookies, logout ends the session on the server (twice is fine), anonymous routes never set a cookie
  sessions         another person's session reference is a 404, ending sessions is idempotent, a password change, an administrator reset and a reset link end the other
                   sessions, a deactivated account is out at once, a role change applies to the running session, a reset link works once and only the newest does
  second factor    a trusted device skips the second factor until a factor is removed
  throttle         8 failures per address and person (Retry-After), spelling variants share a counter, many addresses cannot lock a person out of the addresses they
                   signed in from (and a password change forgets those), the caller's address is never taken from a header sent by anyone but a trusted proxy
  CSRF and CORS    sign-in, logout and every state-changing route refuse a cookie request without an allowed Origin (missing, null, look-alike, sibling, Referer only),
                   form-encoded and text/plain bodies, preflight and credentialed reflection, WebSocket handshakes
  redirects        no redirect leaves the web app's origin, whatever `next` and the provider's error say; links in reset and invitation answers use the public URL, not Host
  logs             invitation and reset tokens stay out of the access log
  headers          every kind of API answer (401, 404, 405, 422, redirect, JSON, CSV, 500, SSE) carries the security headers; HSTS only for https requests; the production
                   headers of the web app (frontend/next.config.ts evaluated with NODE_ENV=production) and the nginx example's forwarded address
"""
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlparse

import httpx

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
PASSWORD = "Envelope-Check-Passw0rd!x1"
failures: list[str] = []
passed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
    else:
        failures.append(name)
        print(f"FAIL  {name} {detail}")


def free_block(count: int) -> int:
    for _ in range(200):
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
    """An isolated launcher on a fresh data root (the real thing: control-plane proxy and one API process)."""

    def __init__(self, extra: dict[str, str] | None = None) -> None:
        self.home = tempfile.mkdtemp(prefix="lh-envelope-")
        self.proxy, base = free_block(1), free_block(12)
        env = {k: v for k, v in os.environ.items() if not k.startswith("LAKEHOUSE_")}
        env.update({"LAKEHOUSE_HOME": self.home, "LAKEHOUSE_AUTH": "enabled", **(extra or {})})
        self.log_path = Path(self.home) / "launcher.log"
        self.log = open(self.log_path, "wb")
        self.proc = subprocess.Popen([sys.executable, "-m", "app.env.launcher", "--port", str(self.proxy), "--instance-base-port", str(base)], cwd=BACKEND, env=env,
                                     stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        self.url = f"http://127.0.0.1:{self.proxy}"
        for _ in range(160):
            try:
                if httpx.get(self.url + "/api/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if self.proc.poll() is not None:
                raise RuntimeError("the launcher exited: " + self.log_path.read_text()[-800:])
            time.sleep(0.5)
        raise RuntimeError("the launcher did not come up")

    def logged(self) -> str:
        self.log.flush()
        return self.log_path.read_text(errors="replace")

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


def morsel(response: httpx.Response, name: str):
    for header in response.headers.get_list("set-cookie"):
        jar: SimpleCookie = SimpleCookie()
        jar.load(header)
        if name in jar:
            return jar[name]
    return None


class Browser:
    """One browser: sends its cookies by hand (httpx would not replay a Secure cookie over http), with the Origin header a page of the web app would send."""

    def __init__(self, url: str, origin: str, forwarded_proto: str | None = None) -> None:
        self.url, self.origin, self.proto, self.http = url, origin, forwarded_proto, httpx.Client(base_url=url, timeout=120)
        self.cookies: dict[str, str] = {}

    def request(self, method: str, path: str, *, origin: str | None | bool = True, headers: dict[str, str] | None = None, addr: str | None = None, cookies: bool = True, **kw) -> httpx.Response:
        h: dict[str, str] = {}
        if origin:
            h["Origin"] = self.origin if origin is True else str(origin)
        if self.proto:
            h["X-Forwarded-Proto"] = self.proto
        if addr:
            h["X-Forwarded-For"] = addr  # the launcher sits behind "a proxy on loopback": it believes this header
        if cookies and self.cookies:
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        h.update(headers or {})
        r = self.http.request(method, path, headers=h, **kw)
        if cookies:
            for name in ("lh_session", "lh_td"):
                m = morsel(r, name)
                if m is not None:
                    if m.value:
                        self.cookies[name] = m.value
                    else:
                        self.cookies.pop(name, None)
        return r

    def get(self, path: str, **kw) -> httpx.Response:
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw) -> httpx.Response:
        return self.request("POST", path, **kw)

    def sign_in(self, who: str, password: str = PASSWORD, **kw) -> httpx.Response:
        return self.post("/api/auth/login", json={"username": who, "password": password}, **kw)


def totp(secret: str, offset: int = 0) -> str:
    import base64
    import hashlib
    import hmac
    import struct

    padded = secret.replace(" ", "").upper()
    key = base64.b32decode(padded + "=" * ((8 - len(padded) % 8) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(time.time() // 30) + offset), hashlib.sha1).digest()
    cut = digest[-1] & 15
    return str((struct.unpack(">I", digest[cut:cut + 4])[0] & 0x7FFFFFFF) % 1_000_000).zfill(6)


def seed(launcher: Launcher, origin: str, proto: str | None = None, extra_users: tuple[str, ...] = ()) -> Browser:
    """First-run setup and the owner's browser. Users named in `extra_users` are created as Viewers; `admin` as Admin."""
    anon = Browser(launcher.url, origin, proto)
    r = anon.post("/api/auth/setup", json={"email": "owner@example.com", "display_name": "Owner", "password": PASSWORD})
    assert r.status_code == 200, r.text
    owner = Browser(launcher.url, origin, proto)
    r = owner.sign_in("owner@example.com")
    assert r.status_code == 200, r.text
    r = owner.request("PUT", "/api/ops/limits", json={"enabled": False, "auth": 100000})  # the request rate limit would answer 429 to a sweep from one address
    assert r.status_code == 200, r.text
    roles = {x["name"]: x["id"] for x in owner.get("/api/rbac/roles").json()}
    for name in extra_users:
        u = owner.post("/api/account/users", json={"username": f"{name}@example.com", "display_name": name, "password": PASSWORD})
        assert u.status_code in (200, 201), u.text
        a = owner.post("/api/rbac/assignments", json={"principal_id": u.json()["id"], "role_id": roles["Admin" if name.startswith("admin") else "Viewer"], "scope_type": "account", "scope_id": None})
        assert a.status_code in (200, 201), a.text
    return owner


def listing(r: httpx.Response) -> list[dict]:
    body = r.json()
    return body if isinstance(body, list) else body.get("items", [])


def whoami(b: Browser) -> int:
    return b.get("/api/settings/whoami").status_code


def uid(owner: Browser, name: str) -> str:
    return next(u["id"] for u in owner.get("/api/auth/users").json() if u["username"] == f"{name}@example.com")


# ------------------------------------------------------------------------------------------------------------------------------ the http installation

PUBLIC_AUTH = {"/api/auth/setup", "/api/auth/login", "/api/auth/logout", "/api/auth/login/mfa", "/api/auth/login/passkey", "/api/auth/login/passkey/options",
               "/api/auth/passkey/signin", "/api/auth/passkey/signin/options", "/api/auth/password/forgot", "/api/auth/password/reset", "/api/auth/password/reset/check",
               "/api/auth/password/check"}
PUBLIC_OTHER = ("/api/auth/invites/", "/api/auth/saml/", "/api/webhooks/git/", "/api/sharing/delta/", "/api/sql/function-callback", "/api/access-requests",
                "/api/diagnostics/client-events")


def may_pass_through(path: str) -> bool:
    """Routes that answer without a session on purpose (each proves itself another way): they may see a request whose Origin was not checked."""
    return path in PUBLIC_AUTH or path.startswith(PUBLIC_OTHER)


def run_http(L: Launcher) -> None:
    origin = "http://localhost:3000"
    owner = seed(L, origin, extra_users=("viewer", "viewer2", "reader", "victim", "lockee", "case", "tuser", "demoted", "gone", "admin"))
    anon = Browser(L.url, origin)

    # ---------------------------------------------------------------------------------------------------------------- cookies
    for path in ("/api/auth/status", "/api/health", "/api/auth/discover?email=a@b.c", "/api/auth/scopes", "/api/nothing", "/"):
        check(f"cookies: {path} sets no cookie to an anonymous visitor", not anon.get(path, cookies=False).headers.get_list("set-cookie"))
    r = Browser(L.url, origin).sign_in("viewer@example.com")
    m = morsel(r, "lh_session")
    check("cookies: sign-in sets lh_session HttpOnly, SameSite=lax, Path=/, no Domain, not Secure on plain http",
          r.status_code == 200 and m is not None and bool(m["httponly"]) and m["samesite"].lower() == "lax" and m["path"] == "/" and not m["domain"] and not m["secure"] and int(m["max-age"]) > 0,
          str(r.headers.get_list("set-cookie")))
    a, b = Browser(L.url, origin), Browser(L.url, origin)
    a.sign_in("viewer@example.com")
    b.sign_in("viewer@example.com")
    check("fixation: every sign-in mints a new session id", a.cookies["lh_session"] != b.cookies["lh_session"])
    attacker = Browser(L.url, origin)
    attacker.sign_in("reader@example.com")
    planted = attacker.cookies["lh_session"]
    victim = Browser(L.url, origin)
    victim.cookies["lh_session"] = planted  # the attacker planted its own session cookie in the victim's browser
    r = victim.sign_in("victim@example.com")
    fresh = victim.cookies["lh_session"]
    check("fixation: a cookie planted before sign-in is replaced, and the planted session stays the attacker's",
          r.status_code == 200 and fresh != planted and attacker.get("/api/settings/whoami").json()["username"] == "reader@example.com"
          and victim.get("/api/settings/whoami").json()["username"] == "victim@example.com")
    for value in ("x", "a.b.c", fresh[:-3] + "AAA", fresh + "x", ""):
        check(f"cookies: forged cookie {value[:12]!r} is not a session", httpx.get(L.url + "/api/settings/whoami", headers={"Cookie": f"lh_session={value}"}).status_code == 401)
    raw_sid = json.loads(__import__("base64").urlsafe_b64decode(fresh.split(".")[0] + "==").decode())["sid"]
    check("cookies: the bare session id without the signature is not a session", httpx.get(L.url + "/api/settings/whoami", headers={"Cookie": f"lh_session={raw_sid}"}).status_code == 401)
    saved = dict(victim.cookies)
    r1 = victim.post("/api/auth/logout")
    gone = morsel(r1, "lh_session")
    check("logout: the cookie is cleared with the same flags", r1.status_code == 200 and gone is not None and gone.value == "" and bool(gone["httponly"]) and gone["samesite"].lower() == "lax")
    check("logout: the session is over on the server (the saved cookie is dead)", httpx.get(L.url + "/api/settings/whoami", headers={"Cookie": f"lh_session={saved['lh_session']}"}).status_code == 401)
    check("logout: twice is fine (idempotent)", victim.post("/api/auth/logout").status_code == 200)

    # ---------------------------------------------------------------------------------------------------------------- sessions
    one, two = Browser(L.url, origin), Browser(L.url, origin)
    one.sign_in("viewer2@example.com")
    two.sign_in("reader@example.com")
    refs = [s["id"] for s in two.get("/api/auth/sessions").json()["items"]]
    check("sessions: another person's session reference is 404 and the session lives on", one.request("DELETE", f"/api/auth/sessions/{refs[0]}").status_code == 404 and whoami(two) == 200)
    check("sessions: an invented reference and a traversal are refused", one.request("DELETE", "/api/auth/sessions/" + "0" * 24).status_code == 404
          and one.request("DELETE", "/api/auth/sessions/..%2fhealth").status_code in (400, 404))
    own = one.get("/api/auth/sessions").json()["items"][0]["id"]
    check("sessions: ending the session you use is refused (409)", one.request("DELETE", f"/api/auth/sessions/{own}").status_code == 409)
    other = Browser(L.url, origin)
    other.sign_in("viewer2@example.com")
    other_ref = next(s["id"] for s in one.get("/api/auth/sessions").json()["items"] if not s["current"])
    check("sessions: ending one's own other session works once and then says it is over (idempotent)",
          one.request("DELETE", f"/api/auth/sessions/{other_ref}").status_code == 200 and one.request("DELETE", f"/api/auth/sessions/{other_ref}").status_code == 404 and whoami(other) == 401)
    third = Browser(L.url, origin)
    third.sign_in("viewer2@example.com")
    check("sessions: end others twice keeps this one", one.post("/api/auth/sessions/revoke-others").status_code == 200 and one.post("/api/auth/sessions/revoke-others").status_code == 200
          and whoami(one) == 200 and whoami(third) == 401)
    cur, rest = Browser(L.url, origin), Browser(L.url, origin)
    cur.sign_in("viewer2@example.com")
    rest.sign_in("viewer2@example.com")
    new_pw = "Another-Strong-Pass-93!zQ"
    r = cur.request("PUT", "/api/auth/password", json={"current_password": PASSWORD, "new_password": new_pw})
    check("sessions: a password change ends the other sessions and keeps this one", r.status_code == 200 and whoami(cur) == 200 and whoami(rest) == 401, r.text[:120])
    check("sessions: the new password signs in and the old one does not", Browser(L.url, origin).sign_in("viewer2@example.com", new_pw).status_code == 200
          and Browser(L.url, origin).sign_in("viewer2@example.com").status_code == 401)
    t = Browser(L.url, origin)
    t.sign_in("reader@example.com")
    r = owner.post(f"/api/auth/users/{uid(owner, 'reader')}/password", json={"password": "Reset-By-Admin-77!pQz"})
    check("sessions: an administrator's password reset signs the person out everywhere", r.status_code == 200 and whoami(t) == 401, r.text[:120])
    # reset link: single use, newest wins, weak password keeps it, the whole session set ends
    pid = uid(owner, "victim")
    link1 = owner.post(f"/api/auth/users/{pid}/reset-link").json()["link"]
    link2 = owner.post(f"/api/auth/users/{pid}/reset-link").json()["link"]
    tok1, tok2 = link1.rsplit("/", 1)[1], link2.rsplit("/", 1)[1]
    sess = Browser(L.url, origin)
    sess.sign_in("victim@example.com")
    check("reset: only the newest link works", anon.post("/api/auth/password/reset/check", json={"token": tok1}).status_code == 410
          and anon.post("/api/auth/password/reset/check", json={"token": tok2}).status_code == 200)
    check("reset: a weak password is refused and keeps the link", anon.post("/api/auth/password/reset", json={"token": tok2, "password": "password1234"}).status_code == 400
          and anon.post("/api/auth/password/reset/check", json={"token": tok2}).status_code == 200)
    check("reset: the link is for the web app's public address, not X-Forwarded-Host", link1.startswith("http://localhost:3000/reset-password/")
          and owner.post(f"/api/auth/users/{pid}/reset-link", headers={"X-Forwarded-Host": "evil.example"}).json()["link"].startswith("http://localhost:3000/reset-password/"))
    forged = [owner.post(f"/api/auth/users/{pid}/reset-link", headers={"Host": "evil.example", "X-Forwarded-Host": "evil.example"}) for _ in range(2)]
    check("reset: a forged Host is refused with 400 naming LAKEHOUSE_ALLOWED_HOSTS, twice, and makes no link", all(r.status_code == 400 and "LAKEHOUSE_ALLOWED_HOSTS" in r.text and "link" not in r.json() for r in forged))
    link3 = owner.post(f"/api/auth/users/{pid}/reset-link").json()["link"]
    tok3 = link3.rsplit("/", 1)[1]
    fresh_pw = "Fresh-Reset-Pass-4471!kd"
    check("reset: no Origin, no reset (a form on another site)", httpx.post(L.url + "/api/auth/password/reset", json={"token": tok3, "password": fresh_pw}).status_code == 403)
    check("reset: the link works, signs every session out, and works once", anon.post("/api/auth/password/reset", json={"token": tok3, "password": fresh_pw}).status_code == 200 and whoami(sess) == 401
          and anon.post("/api/auth/password/reset", json={"token": tok3, "password": "Another-Fresh-Pass-1122!ab"}).status_code == 410
          and anon.post("/api/auth/password/reset", json={"token": tok3, "password": "Another-Fresh-Pass-1122!ab"}).status_code == 410)
    check("reset: garbage tokens all answer 410", all(anon.post("/api/auth/password/reset/check", json={"token": x}).status_code == 410 for x in ("", "a", "A" * 199, "../../etc/passwd", "' or 1=1 --")))
    check("forgot: the same answer for a known and an unknown address, twice", all(anon.post("/api/auth/password/forgot", json={"email": e}, headers={"X-Forwarded-Host": "evil.example"}).json() == {"ok": True}
                                                                              for e in ("owner@example.com", "ghost@example.com", "owner@example.com")))
    check("forgot: a forged Host is refused with 400, so no mail is built for it", anon.post("/api/auth/password/forgot", json={"email": "owner@example.com"}, headers={"Host": "evil.example"}).status_code == 400)
    # role change and deactivation reach the running session
    adm = Browser(L.url, origin)
    adm.sign_in("admin@example.com")
    check("roles: an administrator reads the user directory", adm.get("/api/settings/users").status_code == 200)
    roles = {x["name"]: x["id"] for x in owner.get("/api/rbac/roles").json()}
    assigned = [x for x in listing(owner.get("/api/rbac/assignments")) if x.get("principal_id") == uid(owner, "admin")]
    for x in assigned:
        owner.request("DELETE", f"/api/rbac/assignments/{x['id']}")
    owner.post("/api/rbac/assignments", json={"principal_id": uid(owner, "admin"), "role_id": roles["Viewer"], "scope_type": "account", "scope_id": None})
    check("roles: after a demotion the running session loses the permission at once", adm.get("/api/settings/users").status_code == 403)
    g = Browser(L.url, origin)
    g.sign_in("gone@example.com")
    pid = uid(owner, "gone")
    check("deactivate: the session ends at once and sign-in is refused, twice", owner.request("PATCH", f"/api/account/users/{pid}", json={"active": False}).status_code == 200
          and owner.request("PATCH", f"/api/account/users/{pid}", json={"active": False}).status_code == 200 and whoami(g) == 401
          and Browser(L.url, origin).sign_in("gone@example.com").status_code == 401)
    owner.request("PATCH", f"/api/account/users/{pid}", json={"active": True})

    # ---------------------------------------------------------------------------------------------------------------- second factor and trusted device
    u = Browser(L.url, origin)
    u.sign_in("tuser@example.com")
    secret = u.post("/api/auth/mfa/totp", json={"password": PASSWORD}).json()["secret"]
    check("mfa: enrolment works", u.post("/api/auth/mfa/totp/confirm", json={"code": totp(secret)}).status_code == 200)
    trusting = Browser(L.url, origin)
    step = trusting.sign_in("tuser@example.com").json()
    r = trusting.post("/api/auth/login/mfa", json={"mfa_token": step["mfa_token"], "code": totp(secret, 1), "trust_device": True})
    td = morsel(r, "lh_td")
    check("mfa: the trusted-device cookie is HttpOnly, SameSite=lax, Path=/api/auth/ (not Secure on http)",
          r.status_code == 200 and td is not None and bool(td["httponly"]) and td["samesite"].lower() == "lax" and td["path"] == "/api/auth/" and not td["secure"], str(r.headers.get_list("set-cookie")))
    old_td = trusting.cookies["lh_td"]
    skip = Browser(L.url, origin)
    skip.cookies["lh_td"] = old_td
    check("mfa: a trusted device skips the second factor", skip.sign_in("tuser@example.com").json().get("mfa_required") is None)
    check("mfa: removing the factor forgets the trusted device (twice is fine)", u.request("DELETE", "/api/auth/mfa/totp", json={"password": PASSWORD}).status_code == 200
          and u.request("DELETE", "/api/auth/mfa/totp", json={"password": PASSWORD}).status_code == 200 and u.get("/api/auth/sessions").json()["trusted_devices"] == [])
    secret2 = u.post("/api/auth/mfa/totp", json={"password": PASSWORD}).json()["secret"]
    u.post("/api/auth/mfa/totp/confirm", json={"code": totp(secret2)})
    again = Browser(L.url, origin)
    again.cookies["lh_td"] = old_td
    check("mfa: after a new factor the old trusted device no longer skips it", again.sign_in("tuser@example.com").json().get("mfa_required") is True)

    # ---------------------------------------------------------------------------------------------------------------- throttle
    v = "victim@example.com"
    codes = [Browser(L.url, origin).sign_in(v, f"wrong-{i}", addr="10.9.0.1").status_code for i in range(8)]
    r = Browser(L.url, origin).sign_in(v, fresh_pw, addr="10.9.0.1")
    check("throttle: 8 failures from one address, then 429 with Retry-After even for the right password", set(codes) == {401} and r.status_code == 429 and int(r.headers["retry-after"]) > 0, str(codes))
    check("throttle: another address is not affected", Browser(L.url, origin).sign_in(v, fresh_pw, addr="10.9.0.2").status_code == 200)
    variants = ["CASE@example.com", " case@example.com ", "Case@Example.com", "case@EXAMPLE.com", "case@example.com", "CASE@EXAMPLE.COM", " Case@example.com", "case@example.com ", "cAsE@example.com"]
    codes = [Browser(L.url, origin).sign_in(x, "bad", addr="10.9.1.1").status_code for x in variants]
    check("throttle: case and whitespace variants of one name share a counter", codes[:8] == [401] * 8 and codes[8] == 429, str(codes))
    # many addresses against one person
    lock = "lockee@example.com"
    home = Browser(L.url, origin)
    check("throttle: the person signs in from their usual address", home.sign_in(lock, addr="10.20.0.1").status_code == 200)
    with ThreadPoolExecutor(8) as pool:  # a wrong password costs a full scrypt derivation: 40 of them one after the other would take a minute
        list(pool.map(lambda n: Browser(L.url, origin).sign_in(lock, f"bad{n % 8}", addr=f"10.20.1.{n // 8 + 1}"), range(40)))
    stranger = Browser(L.url, origin).sign_in(lock, addr="10.20.9.9")
    check("throttle: 40 failures from 5 addresses stop an unknown address (even with the right password)", stranger.status_code == 429, str(stranger.status_code))
    check("throttle: ... but not the address the person signed in from (no remote lockout)", Browser(L.url, origin).sign_in(lock, addr="10.20.0.1").status_code == 200)
    check("throttle: ... and a wrong password from that address is still a plain 401", Browser(L.url, origin).sign_in(lock, "bad", addr="10.20.0.1").status_code == 401)
    owner.post(f"/api/auth/users/{uid(owner, 'lockee')}/password", json={"password": "Reset-By-Admin-88!qWz"})
    check("throttle: a password change makes every address unfamiliar again", Browser(L.url, origin).sign_in(lock, "Reset-By-Admin-88!qWz", addr="10.20.0.1").status_code == 429)
    from app import clientip  # noqa: E402 - the resolver itself, with the launcher's default trust (loopback)

    hdr = lambda v: [(b"x-forwarded-for", v.encode())]  # noqa: E731
    check("address: a header from an untrusted peer is ignored", clientip.resolve("203.0.113.9", hdr("1.2.3.4")) == "203.0.113.9")
    check("address: a trusted proxy names the last untrusted entry, never one the visitor added", clientip.resolve("127.0.0.1", hdr("6.6.6.6, 198.51.100.7")) == "198.51.100.7")
    check("address: a malformed header leaves the proxy's address", clientip.resolve("127.0.0.1", hdr("junk, 198.51.100.7")) == "127.0.0.1")

    # ---------------------------------------------------------------------------------------------------------------- CSRF and CORS
    creds = {"username": "viewer@example.com", "password": PASSWORD}
    hostile = {"no Origin": {"origin": False}, "null": {"origin": "null"}, "look-alike suffix": {"origin": origin + ".evil.example"}, "look-alike prefix": {"origin": "http://evil-localhost:3000"},
               "sibling subdomain": {"origin": "http://evil.localhost:3000"}, "other port": {"origin": "http://localhost:3001"}, "other scheme": {"origin": "https://localhost:3000"},
               "Referer only": {"origin": False, "headers": {"Referer": origin + "/login"}}, "userinfo": {"origin": origin + "@evil.example"}}
    for label, kw in hostile.items():
        r = Browser(L.url, origin).post("/api/auth/login", json=creds, **kw)
        check(f"csrf: sign-in with {label} is refused and sets no cookie", r.status_code == 403 and not r.headers.get_list("set-cookie"), str(r.status_code))
    for ctype in ("application/x-www-form-urlencoded", "text/plain"):
        r = Browser(L.url, origin).post("/api/auth/login", content=json.dumps(creds), headers={"Content-Type": ctype})
        check(f"csrf: a {ctype} sign-in body is not processed", r.status_code in (403, 415, 422) and not r.headers.get_list("set-cookie"), str(r.status_code))
    lo = Browser(L.url, origin)
    lo.sign_in("viewer@example.com")
    check("csrf: logout without or from another Origin leaves the session", lo.post("/api/auth/logout", origin=False).status_code == 403 and lo.post("/api/auth/logout", origin="https://evil.example").status_code == 403 and whoami(lo) == 200)
    check("csrf: logout by GET is not a thing", lo.get("/api/auth/logout").status_code == 405 and whoami(lo) == 200)
    spec = owner.get("/api/openapi.json").json()
    routes = [(meth.upper(), re.sub(r"\{[^}]+\}", "x", p)) for p, ops in spec["paths"].items() for meth in ops if meth.upper() in ("POST", "PUT", "PATCH", "DELETE")]
    leaks: list[str] = []
    sweeps = {"no Origin": {"origin": False}, "null": {"origin": "null"}, "look-alike": {"origin": origin + ".evil.example"}, "sibling": {"origin": "http://evil.localhost:3000"},
              "Referer only": {"origin": False, "headers": {"Referer": origin + "/"}}}
    for meth, path in routes:
        if path == "/api/auth/setup":
            continue
        for label, kw in sweeps.items():
            r = owner.request(meth, path, content=b"{}", cookies=True, **{**kw, "headers": {"Content-Type": "application/json", **kw.get("headers", {})}})
            if r.status_code not in (401, 403) and not may_pass_through(path):
                leaks.append(f"{meth} {path} {label} {r.status_code}")
    check(f"csrf: {len(routes)} state-changing routes x {len(sweeps)} hostile Origins: none runs for a cookie without an allowed Origin", not leaks, "; ".join(leaks[:6]))
    check("csrf: the owner session survived the sweep", whoami(owner) == 200)
    for o, allowed in ((origin, True), ("https://evil.example", False), ("null", False), (origin + ".evil.example", False), ("http://evil.localhost:3000", False)):
        r = httpx.options(L.url + "/api/auth/login", headers={"Origin": o, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"})
        reflected = r.headers.get("access-control-allow-origin")
        check(f"cors: preflight from {o} {'is answered' if allowed else 'gets no allow-origin'}", (reflected == o and r.status_code == 200) if allowed else (reflected is None and r.status_code == 400))
        r = httpx.get(L.url + "/api/auth/status", headers={"Origin": o})
        check(f"cors: a simple request from {o} {'reflects the origin with credentials' if allowed else 'gets no allow-origin'}",
              (r.headers.get("access-control-allow-origin") == o and r.headers.get("access-control-allow-credentials") == "true") if allowed else r.headers.get("access-control-allow-origin") is None)
    try:
        import asyncio

        import websockets

        async def handshake(o: str) -> int | None:
            try:
                async with websockets.connect(L.url.replace("http", "ws") + "/api/apps/nope/proxy/ws", origin=o, additional_headers={"Cookie": f"lh_session={owner.cookies['lh_session']}"}, open_timeout=10):
                    return 101
            except websockets.exceptions.InvalidStatus as e:
                return e.response.status_code
            except Exception:  # noqa: BLE001
                return None

        results = {o: asyncio.run(handshake(o)) for o in ("https://evil.example", "null", origin + ".evil.example")}
        check("csrf: a WebSocket handshake from another site is refused", all(c == 403 for c in results.values()), str(results))
    except ImportError:
        print("note: websockets is not installed, the WebSocket Origin check was skipped")

    # ---------------------------------------------------------------------------------------------------------------- redirects
    targets = ["https://evil.example", "//evil.example", "/\\evil.example", "javascript:alert(1)", "/\t/evil.example"]
    codes = []
    for t in targets:
        r = httpx.get(L.url + "/api/auth/oidc/login", params={"next": t})
        codes.append((r.status_code, r.headers.get("location", "")))
        r = httpx.get(L.url + "/api/auth/saml/nope/login", params={"next": t})
        codes.append((r.status_code, r.headers.get("location", "")))
    for p in ("/api/auth/oidc/callback?error=x", "/api/auth/oidc/callback?error=http://evil.example&error_description=https://evil.example", "/api/auth/oidc/callback?code=a&state=b"):
        r = httpx.get(L.url + p)
        codes.append((r.status_code, r.headers.get("location", "")))
    check("redirects: every single sign-in redirect stays on the web app's origin", all(c == 303 and urlparse(loc).netloc == "localhost:3000" for c, loc in codes), str(codes[:4]))
    inv = owner.post("/api/auth/invites", json={"emails": ["newbie@example.com"], "role_ids": [roles["Viewer"]], "group_ids": [], "workspaces": []}, headers={"X-Forwarded-Host": "evil.example"})
    ilink = inv.json()["items"][0]["link"]
    check("redirects: the invitation link is for the public address, not X-Forwarded-Host", ilink.startswith("http://localhost:3000/"), str(ilink))
    itok = ilink.rsplit("/", 1)[1]
    check("invite: the link shows the invitation, accepting creates the account and signs in once", anon.get(f"/api/auth/invites/{itok}").status_code == 200
          and anon.post(f"/api/auth/invites/{itok}/accept", json={"password": "Invite-Accepted-Pass-55!rt"}).status_code == 200
          and anon.post(f"/api/auth/invites/{itok}/accept", json={"password": "Invite-Accepted-Pass-55!rt"}).status_code == 404)

    # ---------------------------------------------------------------------------------------------------------------- logs
    time.sleep(1)
    log = L.logged()
    check("logs: the access log is on (the invitation line is there, redacted)", "/api/auth/invites/redacted" in log)
    check("logs: no invitation or reset token reached the log", itok not in log and tok1 not in log and tok2 not in log and tok3 not in log)

    # ---------------------------------------------------------------------------------------------------------------- headers
    kinds = {"401": httpx.get(L.url + "/api/settings/whoami"), "404 (anonymous)": httpx.get(L.url + "/"), "404 (signed in)": owner.get("/api/nope"), "405": owner.request("PATCH", "/api/auth/status"),
             "422": owner.post("/api/auth/password/check", json={}), "303 redirect": httpx.get(L.url + "/api/auth/oidc/login"), "JSON": owner.get("/api/settings/whoami"),
             "CSV download": owner.get("/api/settings/audit/export"), "health": httpx.get(L.url + "/api/health"), "OpenAPI": owner.get("/api/openapi.json")}
    for kind, r in kinds.items():
        h = r.headers
        check(f"headers: {kind} carries nosniff, DENY, no-referrer, CSP default-src none and no-store",
              h.get("x-content-type-options") == "nosniff" and h.get("x-frame-options") == "DENY" and h.get("referrer-policy") == "no-referrer"
              and h.get("content-security-policy") == "default-src 'none'; frame-ancestors 'none'" and "no-store" in h.get("cache-control", "") and "server" not in h, str(dict(h)))
    check("headers: no HSTS over plain http, HSTS when the proxy says https", "strict-transport-security" not in kinds["JSON"].headers
          and httpx.get(L.url + "/api/auth/status", headers={"X-Forwarded-Proto": "https"}).headers.get("strict-transport-security") == "max-age=31536000"
          and "strict-transport-security" not in httpx.get(L.url + "/api/auth/status", headers={"X-Forwarded-Proto": "javascript"}).headers)
    check("headers: Swagger UI and ReDoc are not served", all(httpx.get(L.url + p).status_code in (401, 404) for p in ("/docs", "/redoc")))


def run_https(L: Launcher) -> None:
    origin = "https://lakehouse.example.test"
    owner = seed(L, origin, extra_users=("secure",))
    check("https: sign-in works from the configured origin only", Browser(L.url, origin).sign_in("secure@example.com").status_code == 200
          and Browser(L.url, "http://localhost:3000").sign_in("secure@example.com").status_code == 403
          and Browser(L.url, "http://lakehouse.example.test").sign_in("secure@example.com").status_code == 403)
    b = Browser(L.url, origin)
    r = b.sign_in("secure@example.com")
    m = morsel(r, "lh_session")
    check("https: the session cookie is Secure, HttpOnly, SameSite=lax", m is not None and bool(m["secure"]) and bool(m["httponly"]) and m["samesite"].lower() == "lax", str(r.headers.get_list("set-cookie")))
    r = b.post("/api/auth/logout")
    gone = morsel(r, "lh_session")
    check("https: the cleared cookie is Secure too", gone is not None and bool(gone["secure"]) and gone.value == "")
    # trusted-device cookie
    u = Browser(L.url, origin)
    u.sign_in("secure@example.com")
    secret = u.post("/api/auth/mfa/totp", json={"password": PASSWORD}).json()["secret"]
    u.post("/api/auth/mfa/totp/confirm", json={"code": totp(secret)})
    step = Browser(L.url, origin).sign_in("secure@example.com").json()
    t = Browser(L.url, origin)
    r = t.post("/api/auth/login/mfa", json={"mfa_token": step["mfa_token"], "code": totp(secret, 1), "trust_device": True})
    td = morsel(r, "lh_td")
    check("https: the trusted-device cookie is Secure, HttpOnly, SameSite=lax, Path=/api/auth/", td is not None and bool(td["secure"]) and bool(td["httponly"]) and td["path"] == "/api/auth/", str(r.headers.get_list("set-cookie")))
    r = httpx.options(L.url + "/api/auth/login", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    check("https: CORS reflects the production origin only", httpx.get(L.url + "/api/auth/status", headers={"Origin": origin}).headers.get("access-control-allow-origin") == origin
          and r.headers.get("access-control-allow-origin") is None and httpx.get(L.url + "/api/auth/status", headers={"Origin": "https://sub.lakehouse.example.test"}).headers.get("access-control-allow-origin") is None)
    p = Browser(L.url, origin, forwarded_proto="https")
    r = p.get("/api/auth/status")
    check("https: behind a TLS-ending proxy the answers carry HSTS", r.headers.get("strict-transport-security") == "max-age=31536000")
    link = owner.post(f"/api/auth/users/{u.get('/api/settings/whoami').json()['id']}/reset-link", headers={"X-Forwarded-Host": "evil.example"})
    check("https: reset links use the public https address", link.status_code == 200 and link.json()["link"].startswith("https://lakehouse.example.test/reset-password/"), link.text[:120])
    caddy = Browser(L.url, origin, forwarded_proto="https")  # what Caddy sends: the public Host passed on, X-Forwarded-Proto https, from loopback
    public = {"Host": "lakehouse.example.test"}
    check("https: behind Caddy, sign-in with the public Host works, twice", all(caddy.sign_in("secure@example.com", headers=public).status_code == 200 for _ in range(2)))
    caddy.cookies = dict(u.cookies)  # the signed-in session of the user above (a second sign-in would stop at the second factor)
    forged = {"Host": "evil.example"}
    check("https: behind Caddy, a state-changing request from another site is refused (403) and a forged Host is refused (400), twice",
          all(caddy.post("/api/settings/tokens", json={"comment": "csrf", "lifetime_days": 1, "preset": "readonly"}, headers=h, origin=o).status_code == code
              for _ in range(2) for h, o, code in ((public, "https://evil.example", 403), (forged, "https://evil.example", 400), (forged, True, 400))))
    same = [caddy.post("/api/settings/tokens", json={"comment": "csrf", "lifetime_days": 1, "preset": "readonly"}, headers=public) for _ in range(2)]
    check("https: behind Caddy, the same request from the configured origin gets past the Origin check, twice", all(r.status_code != 400 and "Cross-site" not in r.text for r in same), str([r.status_code for r in same]))


# ------------------------------------------------------------------------------------------------------------------------------ in process and static


def run_error_pages() -> None:
    """A route that raises and a Server-Sent Events stream, through the whole middleware stack (the installation above cannot be made to fail on purpose)."""
    code = r'''
import json, os
os.environ.update(LAKEHOUSE_AUTH="disabled", LAKEHOUSE_ALLOWED_HOSTS="testserver")
from fastapi.testclient import TestClient
from starlette.responses import StreamingResponse
from app.main import app

@app.get("/api/__boom")
def boom():
    raise RuntimeError("secret internals")

@app.get("/api/__sse")
def sse():
    return StreamingResponse(iter(["data: hi\n\n"]), media_type="text/event-stream")

out = {}
with TestClient(app, raise_server_exceptions=False) as c:
    for path in ("/api/__boom", "/api/__sse"):
        r = c.get(path)
        out[path] = {"status": r.status_code, "body": r.text[:200], "headers": {k: v for k, v in r.headers.items()}}
print("RESULT" + json.dumps(out))
'''
    home = tempfile.mkdtemp(prefix="lh-envelope-app-")
    try:
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("LAKEHOUSE_")}, "LAKEHOUSE_HOME": home}
        done = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=600, env=env)
    finally:
        shutil.rmtree(home, ignore_errors=True)
    line = next((x for x in done.stdout.splitlines() if x.startswith("RESULT")), None)
    if line is None:
        check("headers: the in-process app started", False, (done.stdout + done.stderr)[-600:])
        return
    out = json.loads(line[6:])
    boom, sse = out["/api/__boom"], out["/api/__sse"]
    for label, r in (("500 (an unhandled error)", boom), ("a Server-Sent Events stream", sse)):
        h = r["headers"]
        check(f"headers: {label} carries nosniff, DENY, no-referrer and CSP default-src none",
              h.get("x-content-type-options") == "nosniff" and h.get("x-frame-options") == "DENY" and h.get("referrer-policy") == "no-referrer"
              and h.get("content-security-policy") == "default-src 'none'; frame-ancestors 'none'", str(h))
    check("headers: the 500 body does not show the exception", boom["status"] == 500 and "secret internals" not in boom["body"], boom["body"])
    check("headers: the stream is delivered", sse["status"] == 200 and "data: hi" in sse["body"])


def run_frontend_headers() -> None:
    bun = shutil.which("bun")
    if bun is None:
        print("note: bun is not installed, the production headers of the web app were not evaluated")
        return
    env = {**os.environ, "NODE_ENV": "production", "NEXT_PUBLIC_API_URL": "https://studio.example.org"}
    script = 'console.log(JSON.stringify(await (await import("./next.config.ts")).default.headers()))'
    done = subprocess.run([bun, "-e", script], cwd=ROOT / "frontend", env=env, capture_output=True, text=True, timeout=120)
    try:
        rules = json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        check("frontend: next.config.ts headers() evaluates", False, (done.stdout + done.stderr)[-400:])
        return
    for rule in rules:
        h = {x["key"]: x["value"] for x in rule["headers"]}
        csp = {d.split(" ", 1)[0]: d.split(" ", 1)[1] if " " in d else "" for d in h["Content-Security-Policy"].split("; ")}
        label = "embeddable dashboard page" if csp["frame-ancestors"] == "*" else "every other page"  # the one page the Embed snippet frames, wherever the web app routes it
        api = "https://studio.example.org"
        check(f"frontend ({label}): connect-src is self and the production API only", csp["connect-src"] == f"'self' {api} wss://studio.example.org", csp["connect-src"])
        check(f"frontend ({label}): no unsafe-eval, objects off, base-uri self, frame-src the API only", "unsafe-eval" not in h["Content-Security-Policy"] and csp["object-src"] == "'none'"
              and csp["base-uri"] == "'self'" and csp["frame-src"] == api and csp["default-src"] == "'self'")
        check(f"frontend ({label}): the only https: wildcards are img-src and form-action (documented in next.config.ts)", {k for k, v in csp.items() if re.search(r"(^| )https:( |$)", v)} == {"img-src", "form-action"})
        check(f"frontend ({label}): nosniff, HSTS, COOP, Referrer-Policy and Permissions-Policy", h.get("X-Content-Type-Options") == "nosniff" and h.get("Strict-Transport-Security", "").startswith("max-age=")
              and h.get("Cross-Origin-Opener-Policy") == "same-origin" and h.get("Referrer-Policy") == "strict-origin-when-cross-origin"
              and all(x in h.get("Permissions-Policy", "") for x in ("camera=()", "microphone=()", "geolocation=()")))
        if label == "every other page":
            check("frontend (every other page): framing is refused", h.get("X-Frame-Options") == "DENY" and csp["frame-ancestors"] == "'none'")
    check("frontend: exactly one embeddable page, and it is a dashboard route", sum(1 for r in rules if "frame-ancestors *" in next(x["value"] for x in r["headers"] if x["key"] == "Content-Security-Policy")) == 1
          and any("dashboards" in r["source"] and "?!" not in r["source"] for r in rules))


def run_proxy_examples() -> None:
    nginx = (ROOT / "deploy" / "nginx.conf.example").read_text()
    sets = re.findall(r"^\s*proxy_set_header\s+X-Forwarded-For\s+(\S+);", nginx, re.M)
    check("deploy: the nginx example overwrites X-Forwarded-For with $remote_addr everywhere (a visitor-supplied value must not survive)", len(sets) >= 3 and set(sets) == {"$remote_addr"}, str(sets))
    caddy = (ROOT / "deploy" / "Caddyfile.example").read_text()
    check("deploy: the Caddy example only rewrites X-Forwarded-For from the verified client address", all("{client_ip}" in line for line in caddy.splitlines() if re.match(r"^\s*header_up\s+X-Forwarded-For", line)))


def run_log_redaction() -> None:
    from app.ops import accesslog

    check("logs: an invitation token is redacted from a logged target, the rest of the path stays", accesslog.redact_target("/api/auth/invites/SECRETTOKEN123/accept") == "/api/auth/invites/redacted/accept"
          and accesslog.redact_target("/api/auth/invites/SECRETTOKEN123") == "/api/auth/invites/redacted" and accesslog.redact_target("/api/auth/invites/SECRETTOKEN123?x=1") == "/api/auth/invites/redacted?x=1")
    check("logs: the authorization code and state of the OIDC callback are redacted, other parameters stay",
          accesslog.redact_target("/api/auth/oidc/callback?code=abc&state=def&x=1") == "/api/auth/oidc/callback?code=redacted&state=redacted&x=1")
    check("logs: the invitation list and unrelated targets are untouched", accesslog.redact_target("/api/auth/invites") == "/api/auth/invites" and accesslog.redact_target("/api/auth/invites/") == "/api/auth/invites/"
          and accesslog.redact_target("/api/jobs?code=1") == "/api/jobs?code=1")


def main() -> int:
    launchers: list[Launcher] = []
    try:
        http = Launcher()
        launchers.append(http)
        run_http(http)
        prod = Launcher({"LAKEHOUSE_PUBLIC_URL": "https://lakehouse.example.test", "LAKEHOUSE_COOKIE_SECURE": "1", "LAKEHOUSE_ORIGINS": "https://lakehouse.example.test",
                         "LAKEHOUSE_ALLOWED_HOSTS": "lakehouse.example.test"})
        launchers.append(prod)
        run_https(prod)
        run_error_pages()
        run_frontend_headers()
        run_proxy_examples()
        run_log_redaction()
    finally:
        for launcher in launchers:
            launcher.stop()
    print(f"\n{passed} checks passed, {len(failures)} failed")
    for name in failures:
        print(f"  FAILED: {name}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.path.insert(0, str(BACKEND))
    sys.exit(main())
