#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for request access (the public form of the Forewarden site and the account console queue). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_access_requests.py                       # starts its own ISOLATED launcher (temp LAKEHOUSE_HOME, free ports, sign-in on)
    uv run python scripts/check_access_requests.py --url http://127.0.0.1:8770 --home /tmp/lh-x   # an isolated launcher you started with LAKEHOUSE_AUTH=enabled on a fresh data root

Everything runs over HTTP against the real control-plane proxy, so the whole path is exercised: the proxy routing, the auth middleware's public paths, the rate limiter's class, the
request body cap, the Origin check, RBAC and token scopes. It checks:

  static            the two public paths are exact `PUBLIC_PATHS`, the limiter classifies them, token scopes fail closed for the console and open only for the two scopes
  closed            the form is closed by default (form says so, POST is 403 `closed`), settings validate (cap, retention, domains, role that must be ordinary)
  uniform answer    new, duplicate, existing-user, throwaway-domain, outside-the-allow-list and honeypot submissions all get the identical 202 body, headers and `no-store`
  idempotency       the same email twice is one row; a call twice never makes two requests
  validation        missing and bad fields, control characters stripped, links and angle brackets, bad JSON, token missing, forged, wrong salt, expired, too fast, used up
  abuse protection  per-address, per-email and daily limits answer 429 `rate_limited` with Retry-After; a body above 8 KB is 413 (declared and chunked); a foreign Origin is 403
  timing            the median time of a submission for an existing user, a blocked domain and a honeypot is within noise of a new request (no enumeration)
  queue             list, filter, search (case-insensitive), pagination, counts, one request with its history, 404
  approve           a real invitation (default role, no workspace, creator is the admin) whose link opens and is accepted, the new account can sign in; approving twice or two
                    clicks at once make one invitation; an address that already has an account is 409 and stays pending; the hand-out rules apply (someone who may decide requests
                    but not hand out roles is refused, an Account Admin may); the default role changes the invitation
  decline / delete  with and without a message, twice, an invited request is 409; only declined requests are deleted, a missing one is fine
  bulk              approve and decline with partial failure, 1 to 100 ids
  rbac and tokens   Viewer, Editor and anonymous are refused; a custom role with only `access_requests.read` reads and cannot decide; token scopes read, manage, others, `admin.manage`
  retention         old requests are purged by the scheduler's job, with an `access_request.purged` audit row
  audit             created, approved, invited, declined, deleted and purged rows exist
"""
import argparse
import itertools
import json
import os
import shutil
import signal
import socket
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "Yonder-Falcon-Basalt-518"
UNIFORM = {"ok": True, "message": "Thanks. If your request fits, an administrator will email you."}
failures: list[str] = []
passed = 0
_visitors = itertools.count(1)


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
        print("ok    " + name)
    else:
        failures.append(name)
        print(f"FAIL  {name}  [{detail[:300]}]")


def visitor() -> dict[str, str]:
    """A distinct caller address, the way a reverse proxy tells the launcher who the visitor is (X-Forwarded-For from loopback, app/clientip.py)."""
    n = next(_visitors)
    return {"X-Forwarded-For": f"10.{(n >> 16) & 255}.{(n >> 8) & 255}.{n & 255}"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_launcher(home: str, public_site: str | None = None) -> tuple[subprocess.Popen, str, Path]:
    port = free_port()
    base = 0
    while not base:
        candidate = free_port()
        if candidate < 60000:
            with socket.socket() as probe:
                if all(probe.connect_ex(("127.0.0.1", candidate + i)) != 0 for i in range(1, 6)):
                    base = candidate
    env = {k: v for k, v in os.environ.items() if not k.startswith("LAKEHOUSE_")}
    env.update({"LAKEHOUSE_HOME": home, "LAKEHOUSE_AUTH": "enabled"})
    if public_site is not None:
        env["LAKEHOUSE_PUBLIC_SITE"] = public_site
    log = Path(home) / "launcher.log"
    proc = subprocess.Popen([sys.executable, "-m", "app.env.launcher", "--port", str(port), "--instance-base-port", str(base)], cwd=BACKEND, env=env,
                            stdout=log.open("w"), stderr=subprocess.STDOUT, start_new_session=True)
    return proc, f"http://127.0.0.1:{port}", log


def stop_launcher(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=40)
    except Exception:  # noqa: BLE001
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", help="base URL of an isolated launcher with sign-in on and a fresh data root")
    ap.add_argument("--home", help="LAKEHOUSE_HOME of that launcher (needed for the secret-dependent token checks and the retention check)")
    args = ap.parse_args()
    own_home = None
    proc = None
    if args.url is None:
        own_home = tempfile.mkdtemp(prefix="lh-accessreq-")
        home = own_home
        proc, url, log = start_launcher(home)
    else:
        home, url, log = args.home, args.url.rstrip("/"), None
    try:
        if home:
            os.environ.update({"LAKEHOUSE_HOME": home, "LAKEHOUSE_AUTH_DIR": str(Path(home) / "control"), "LAKEHOUSE_CONTROL_DIR": str(Path(home) / "control")})
            for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_IDENTITY_DB"):
                os.environ.pop(name, None)
        run(url, home)
        if args.url is None:
            run_public_site_off()
    except Exception as e:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        failures.append(f"crashed: {e!r}")
        if log is not None and log.exists():
            print("---- launcher log (tail) ----\n" + "\n".join(log.read_text().splitlines()[-25:]))
    finally:
        if proc is not None:
            stop_launcher(proc)
        if own_home:
            shutil.rmtree(own_home, ignore_errors=True)
    print(f"\n{passed} checks passed" + (f", {len(failures)} FAILED: " + "; ".join(failures) if failures else ""))
    return 1 if failures else 0


# ================================================================================================================================ the checks

def run_public_site_off() -> None:
    """LAKEHOUSE_PUBLIC_SITE: the parser (call time, so no restart in-process), then a second isolated launcher that runs with `off` and must answer both public
    routes 404 like an unknown route while the rest of the API is untouched. The launcher the main run used had the variable unset, which is the default `on`."""
    import httpx

    from app.auth import config

    saved = os.environ.get("LAKEHOUSE_PUBLIC_SITE")
    try:
        os.environ.pop("LAKEHOUSE_PUBLIC_SITE", None)
        check("public site: unset means on", config.public_site_enabled() is True)
        for value, want in (("on", True), ("ON", True), ("", True), ("off", False), ("OFF", False), ("  Off \n", False), ("false", True), ("0", True), ("no", True), ("nonsense", True), ("offf", True), ("o ff", True)):
            os.environ["LAKEHOUSE_PUBLIC_SITE"] = value
            check(f"public site: {value!r} means {'on' if want else 'off'}", config.public_site_enabled() is want)
    finally:
        if saved is None:
            os.environ.pop("LAKEHOUSE_PUBLIC_SITE", None)
        else:
            os.environ["LAKEHOUSE_PUBLIC_SITE"] = saved

    home = tempfile.mkdtemp(prefix="lh-accessreq-off-")
    proc, url, log = start_launcher(home, public_site=" OFF ")
    try:
        with httpx.Client(base_url=url, timeout=60) as c:
            for _ in range(240):
                try:
                    if c.get("/api/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("the launcher with LAKEHOUSE_PUBLIC_SITE=off did not come up")
            r = c.get("/api/access-requests/form", headers=visitor())
            gone = r.json() if r.status_code == 404 else {}
            check("public site off: GET /form is 404 with the body of an unknown route (`Not Found`)", gone == {"detail": "Not Found"}, f"{r.status_code} {r.text}")
            payload = {"name": "Ada Lovelace", "email": "ada@forewarden-check.io", "company": "Acme", "role": "", "team_size": "", "intent": "", "consent": True, "website": "", "token": "x"}
            r = c.post("/api/access-requests", json=payload, headers=visitor())
            check("public site off: POST is 404 with the same body", r.status_code == 404 and r.json() == gone, f"{r.status_code} {r.text}")
            r = c.post("/api/access-requests", json=payload, headers={**visitor(), **ORIGIN})
            check("public site off: POST is 404 even with a browser Origin", r.status_code == 404, f"{r.status_code} {r.text}")
            st = c.get("/api/auth/status").json()
            check("public site off: the auth status says so, sign-in itself is untouched", st.get("public_site") is False and st["mode"] == "enabled" and st["authenticated"] is False, str(st)[:200])
    finally:
        stop_launcher(proc)
        shutil.rmtree(home, ignore_errors=True)


def run(url: str, home: str | None) -> None:
    import httpx

    def new_client() -> "httpx.Client":
        return httpx.Client(base_url=url, timeout=60)

    anon = new_client()
    for _ in range(240):
        try:
            if anon.get("/api/health").status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(1)
    else:
        raise RuntimeError("the launcher did not come up")

    health = anon.get("/api/health").json()
    inst = health.get("instances") or {}
    check("health: with sign-in on it reports environment instance counts (the installer's rollback reads them) and no environment names",
          set(inst) == {"running", "starting", "stopped", "error"} and all(isinstance(v, int) for v in inst.values()) and "environments" not in health, str(health))

    st = anon.get("/api/auth/status").json()
    check("public site (unset, the default): the auth status says the site is on, and the form is served", st.get("public_site") is True and anon.get("/api/access-requests/form", headers=visitor()).status_code == 200, str(st)[:200])

    # ------------------------------------------------------------------ static
    from app.auth import middleware, scopes
    from app.ops import limits

    check("static: the form and the post are public paths, nothing else under /api/access-requests is",
          middleware.is_public("/api/access-requests") and middleware.is_public("/api/access-requests/form") and not middleware.is_public("/api/access-requests/x")
          and not middleware.is_public("/api/account/access-requests"))
    check("static: the limiter counts both in the strict sign-in class", limits.classify("GET", "/api/access-requests/form") == "auth" and limits.classify("POST", "/api/access-requests") == "auth")
    check("static: token scopes: the queue needs its own scopes, the rest of the console stays closed",
          scopes.route_needs("GET", "/api/account/access-requests") == ("access_requests.read",) and scopes.route_needs("GET", "/api/account/access-requests/abc") == ("access_requests.read",)
          and scopes.route_needs("POST", "/api/account/access-requests/abc/approve") == ("access_requests.manage",) and scopes.route_needs("DELETE", "/api/account/access-requests/abc") == ("access_requests.manage",)
          and scopes.route_needs("POST", "/api/account/access-requests/bulk") == ("access_requests.manage",) and scopes.route_needs("GET", "/api/account/users") == (scopes.NEVER,))
    check("static: the admin.manage scope does not imply the queue scopes", not {"access_requests.read", "access_requests.manage"} & set(scopes.BY_ID["admin.manage"].implies))

    # ------------------------------------------------------------------ setup: owner, people
    r = anon.post("/api/auth/setup", headers=ORIGIN, json={"email": "owner@forewarden-check.io", "display_name": "Owner", "password": PASSWORD})  # from this machine, so no setup code
    check("setup: the owner is created", r.status_code == 200, r.text)
    anon.cookies.clear()  # the setup signed this client in; from here on it is the anonymous visitor

    class Person:
        def __init__(self, name: str, client: "httpx.Client") -> None:
            self.name, self.c = name, client

        def call(self, method: str, path: str, **kw):
            return self.c.request(method, path, headers={**ORIGIN, **kw.pop("headers", {})}, **kw)

    def login(name: str) -> Person:
        c = new_client()
        r = c.post("/api/auth/login", headers={**ORIGIN, **visitor()}, json={"username": name, "password": PASSWORD})
        assert r.status_code == 200, f"login {name}: {r.status_code} {r.text}"
        return Person(name, c)

    owner = login("owner@forewarden-check.io")
    owner.call("GET", "/api/notifications/unread-count")  # the environment creates its notification center on first use; the control plane delivers into the ones that exist
    roles = {r["name"]: r["id"] for r in owner.call("GET", "/api/rbac/roles").json()}
    r = owner.call("POST", "/api/rbac/roles", json={"name": "Request Reader", "description": "reads the access request queue", "permissions": ["access_requests.read"]})
    check("rbac: a custom role may hold access_requests.read (an account permission)", r.status_code == 201, r.text)
    roles["Request Reader"] = r.json()["id"]
    r = owner.call("POST", "/api/rbac/roles", json={"name": "Request Manager", "description": "decides access requests, nothing else", "permissions": ["access_requests.read", "access_requests.manage"]})
    assert r.status_code == 201, r.text
    roles["Request Manager"] = r.json()["id"]
    reg = owner.call("GET", "/api/rbac/registry").json()
    check("rbac: the registry lists both permissions as account permissions", {p["key"] for p in reg["permissions"] if p["account"]} >= {"access_requests.read", "access_requests.manage"})
    admin_role = next(r for r in owner.call("GET", "/api/rbac/roles").json() if r["name"] == "Account Admin")
    check("rbac: the Account Admin role holds both", {"access_requests.read", "access_requests.manage"} <= set(admin_role["permissions"]))

    def make_user(name: str, role: str | None = None, account_admin: bool = False) -> Person:
        body = {"username": f"{name}@forewarden-check.io", "display_name": name, "password": PASSWORD, "roles": [roles[role]] if role else []}
        r = owner.call("POST", "/api/account/users", json=body)
        assert r.status_code == 201, r.text
        if account_admin:
            r = owner.call("PATCH", f"/api/account/users/{r.json()['id']}", json={"account_admin": True})
            assert r.status_code == 200, r.text
        return login(f"{name}@forewarden-check.io")

    viewer, editor = make_user("viewer", "Viewer"), make_user("editor", "Editor")
    acct = make_user("acct", account_admin=True)
    reader = make_user("reader", "Request Reader")
    manager = make_user("manager", "Request Manager")

    def settings(**patch):
        return owner.call("PUT", "/api/account/settings", json=patch)

    # ------------------------------------------------------------------ closed by default, settings
    r = anon.get("/api/access-requests/form", headers=visitor())
    check("closed: the form is closed by default", r.status_code == 200 and r.json() == {"open": False, "token": None, "min_seconds": 3, "message": "Requests are closed. Contact your administrator."}, r.text)
    check("closed: ... with no-store", r.headers.get("cache-control") == "no-store")
    r = anon.post("/api/access-requests", headers=visitor(), json={"name": "x"})
    check("closed: a post is 403 `closed`", r.status_code == 403 and r.json()["code"] == "closed", r.text)
    s = owner.call("GET", "/api/account/settings").json()["settings"]
    check("settings: defaults", s["access_requests_enabled"] is False and s["access_requests_default_role"] == roles["Viewer"] and s["access_requests_allowed_domains"] == []
          and s["access_requests_daily_cap"] == 100 and s["access_requests_retention_days"] == 180, str({k: v for k, v in s.items() if k.startswith("access")}))
    for label, patch in (("a cap of 0", {"access_requests_daily_cap": 0}), ("a cap of 10001", {"access_requests_daily_cap": 10001}), ("retention 6 days", {"access_requests_retention_days": 6}),
                         ("retention 3651 days", {"access_requests_retention_days": 3651}), ("a text for enabled", {"access_requests_enabled": "yes"}),
                         ("a domain with spaces", {"access_requests_allowed_domains": ["not a domain"]}), ("51 domains", {"access_requests_allowed_domains": [f"d{i}.example.io" for i in range(51)]}),
                         ("an unknown role", {"access_requests_default_role": "nope"}), ("the Owner role", {"access_requests_default_role": roles["Owner"]}),
                         ("the Admin role", {"access_requests_default_role": roles["Admin"]}), ("the Account Admin role", {"access_requests_default_role": roles["Account Admin"]})):
        check(f"settings: {label} is refused (422)", settings(**patch).status_code == 422)
    r = settings(access_requests_enabled=True, access_requests_daily_cap=10000, access_requests_allowed_domains=["Forewarden-Check.io", "@allowed-corp.io", "allowed-corp.io"])
    check("settings: the form opens; domains are lower-cased, de-duplicated and sorted", r.status_code == 200 and r.json()["settings"]["access_requests_allowed_domains"] == ["allowed-corp.io", "forewarden-check.io"], r.text)
    check("settings: a change is audited", any(a["action"] == "account.settings.update" and "access_requests_enabled" in json.dumps(a.get("details")) for a in
                                                owner.call("GET", "/api/account/audit", params={"action": "account.settings.update", "limit": 20}).json()["items"]))
    r = settings(access_requests_allowed_domains=[])
    check("settings: the allow-list is emptied", r.status_code == 200 and r.json()["settings"]["access_requests_allowed_domains"] == [])

    # ------------------------------------------------------------------ token pool
    pool: list[tuple[str, float]] = []

    def refill(n: int) -> None:
        for _ in range(n):
            r = anon.get("/api/access-requests/form", headers=visitor())
            assert r.status_code == 200 and r.json()["open"] and r.json()["token"], r.text
            pool.append((r.json()["token"], time.time()))

    def token() -> str:
        if not pool:
            refill(30)
        tok, issued = pool.pop()
        wait = issued + 3.3 - time.time()
        if wait > 0:
            time.sleep(wait)
        return tok

    refill(60)

    def body(email: str, **extra) -> dict:
        return {"name": "Ada Lovelace", "email": email, "company": "Acme Analytical", "role": "", "team_size": "", "intent": "", "consent": True, "website": "", **extra}

    def post(payload: dict, *, with_token: bool = True, ip: dict | None = None, headers: dict | None = None, raw: bytes | None = None):
        if with_token and "token" not in payload:
            payload = {**payload, "token": token()}
        kw = {"content": raw, "headers": {"content-type": "application/json"}} if raw is not None else {"json": payload}
        h = {**(ip or visitor()), **(headers or {}), **kw.pop("headers", {})}
        return anon.post("/api/access-requests", headers=h, **kw)

    def queue(**params):
        r = owner.call("GET", "/api/account/access-requests", params={"limit": 200, **params})
        assert r.status_code == 200, r.text
        return r.json()

    def by_email(email: str) -> list[dict]:
        return [i for i in queue(q=email)["items"] if i["email"] == email]

    # ------------------------------------------------------------------ the uniform answer
    r = anon.get("/api/access-requests/form", headers=visitor())
    check("form: open, with a signed token and the minimum fill time", r.status_code == 200 and r.json()["open"] is True and len(r.json()["token"]) > 40 and r.json()["min_seconds"] == 3 and r.json()["message"] is None, r.text)
    new_email = "ada@forewarden-check.io"
    r_new = post(body(new_email))
    check("submit: a new request is 202 with the one uniform body", r_new.status_code == 202 and r_new.json() == UNIFORM and r_new.headers["cache-control"] == "no-store", r_new.text)
    rows = by_email(new_email)
    check("submit: it is stored once, pending, with what was typed", len(rows) == 1 and rows[0]["status"] == "pending" and rows[0]["name"] == "Ada Lovelace" and rows[0]["company"] == "Acme Analytical"
          and rows[0]["decided_by"] is None and rows[0]["invite_id"] is None and rows[0]["invite_status"] is None, str(rows))
    r_dup = post(body(new_email))
    check("idempotent: the same email again is the same 202", (r_dup.status_code, r_dup.json()) == (r_new.status_code, r_new.json()))
    r_dup2 = post(body(new_email.upper(), name="Someone Else"))
    check("idempotent: ... however it is written, and nothing is overwritten", r_dup2.status_code == 202 and len(by_email(new_email)) == 1 and by_email(new_email)[0]["name"] == "Ada Lovelace")
    r_user = post(body("owner@forewarden-check.io"))
    check("uniform: an email that already belongs to a user gets the same 202", (r_user.status_code, r_user.json()) == (202, UNIFORM) and r_user.headers["cache-control"] == "no-store")
    check("uniform: ... and no request is stored for it", not by_email("owner@forewarden-check.io"))
    r_blocked = post(body("someone@mailinator.com"))
    check("uniform: a throwaway domain gets the same 202", (r_blocked.status_code, r_blocked.json()) == (202, UNIFORM))
    r_sub = post(body("someone@eu.mailinator.com"))
    check("uniform: ... also a subdomain of one", (r_sub.status_code, r_sub.json()) == (202, UNIFORM) and not by_email("someone@mailinator.com") and not by_email("someone@eu.mailinator.com"))
    r_hp = post(body("bot@forewarden-check.io", website="http://spam.example"), with_token=False)
    check("uniform: a honeypot hit gets the same 202, even without a token", (r_hp.status_code, r_hp.json()) == (202, UNIFORM) and not by_email("bot@forewarden-check.io"))
    settings(access_requests_allowed_domains=["allowed-corp.io"])
    r_out = post(body("grace@elsewhere.io"))
    r_in = post(body("grace@allowed-corp.io"))
    r_insub = post(body("sam@eu.allowed-corp.io"))
    check("uniform: a domain outside the allow-list gets the same 202 and is not stored", (r_out.status_code, r_out.json()) == (202, UNIFORM) and not by_email("grace@elsewhere.io"))
    check("allow-list: a listed domain (and its subdomains) is stored", (r_in.status_code, r_insub.status_code) == (202, 202) and len(by_email("grace@allowed-corp.io")) == 1 and len(by_email("sam@eu.allowed-corp.io")) == 1)
    settings(access_requests_allowed_domains=[])
    check("uniform: every outcome has the same headers that matter", {r.headers.get("content-type") for r in (r_new, r_dup, r_user, r_blocked, r_hp, r_out)} == {"application/json"})

    # ------------------------------------------------------------------ validation
    def invalid(payload_changes: dict, field: str | None, label: str) -> None:
        base = body(f"v{next(_visitors)}@forewarden-check.io")
        r = post({**base, **payload_changes})
        ok = r.status_code == 400 and r.json().get("code") == "invalid" and (field is None or field in r.json().get("fields", {}))
        check(f"validation: {label} is 400 invalid" + (f" on {field}" if field else ""), ok, r.text)

    invalid({"name": ""}, "name", "a missing name")
    invalid({"name": "x" * 101}, "name", "a name over 100 characters")
    invalid({"company": ""}, "company", "a missing company")
    invalid({"email": "not-an-email"}, "email", "a bad email")
    invalid({"email": "a@localhost"}, "email", "a reserved email name")
    invalid({"email": "a b@forewarden-check.io"}, "email", "an email with a space")
    invalid({"email": None}, "email", "no email")
    invalid({"role": "r" * 81}, "role", "a role over 80 characters")
    invalid({"intent": "i" * 1001}, "intent", "a note over 1000 characters")
    invalid({"team_size": "7"}, "team_size", "an unknown team size")
    invalid({"consent": False}, "consent", "no consent")
    invalid({"consent": "true"}, "consent", "a consent that is not a boolean")
    invalid({"name": "<b>Ada</b>"}, "name", "angle brackets in a name")
    invalid({"company": "see https://spam.example"}, "company", "a link in a company")
    invalid({"intent": "http://a.example http://b.example http://c.example"}, "intent", "three links in a note")
    invalid({"name": 12}, "name", "a name that is not text")
    r = post(body(f"ok{next(_visitors)}@forewarden-check.io", team_size="11-50", role="CTO", intent="We want to try the lakehouse on our own data."))
    check("validation: the optional fields are accepted", r.status_code == 202)
    r = anon.post("/api/access-requests", headers={**visitor(), "content-type": "application/json"}, content=b"{not json")
    check("validation: invalid JSON is 400 invalid", r.status_code == 400 and r.json()["code"] == "invalid", r.text)
    r = anon.post("/api/access-requests", headers={**visitor(), "content-type": "application/json"}, content=b"[1,2]")
    check("validation: a JSON array is 400 invalid", r.status_code == 400 and r.json()["code"] == "invalid", r.text)
    dirty = f"dirty{next(_visitors)}@forewarden-check.io"
    r = post(body(dirty, name="Ada\x00 \u202eLove\nlace\t", company="Acme\x07  Co", intent="line one\r\n\r\n\r\n\r\nline two\x1b"))
    row = by_email(dirty)
    check("validation: control and direction characters are stripped", r.status_code == 202 and len(row) == 1 and row[0]["name"] == "Ada Love lace" and row[0]["company"] == "Acme Co"
          and row[0]["intent"] == "line one\n\nline two", str(row))

    # ------------------------------------------------------------------ the token
    def token_error(label: str, tok: object | None, **kw) -> None:
        p = body(f"t{next(_visitors)}@forewarden-check.io")
        if tok is not None:
            p["token"] = tok
        r = post(p, with_token=False, **kw)
        check(f"token: {label} is 400 token", r.status_code == 400 and r.json().get("code") == "token", r.text)

    token_error("a missing token", None)
    token_error("an empty token", "")
    token_error("a number", 12345)
    good = token()
    token_error("garbage", "garbage.garbage.garbage")
    token_error("a forged signature", good[:-3] + ("AAA" if not good.endswith("AAA") else "BBB"))
    token_error("a token of one character", "x")
    fresh = anon.get("/api/access-requests/form", headers=visitor()).json()["token"]
    p = body(f"fast{next(_visitors)}@forewarden-check.io", token=fresh)
    r = post(p, with_token=False)
    check("token: one used at once (a bot) is 400 token", r.status_code == 400 and r.json().get("code") == "token", r.text)
    if home:
        from itsdangerous import TimestampSigner, URLSafeTimedSerializer

        from app.auth import config

        class OldSigner(TimestampSigner):
            age = 0

            def get_timestamp(self) -> int:
                return int(time.time()) - self.age

        def forge(salt: str, issued: float, age: int = 0) -> str:
            """A token signed with the server's own secret, `age` seconds ago by the signature's clock and `issued` by the token's own."""
            signer = type("Signer", (OldSigner,), {"age": age})
            return URLSafeTimedSerializer(config.secret(), salt=salt, signer=signer).dumps({"n": "forged", "t": issued})

        salt = "lakehouse-access-request-form"
        token_error("a token signed for something else", forge("lakehouse-session", time.time() - 60))
        token_error("an expired token (3 hours old)", forge(salt, time.time() - 3 * 3600, age=3 * 3600))
        token_error("a token with an issue time in the future", forge(salt, time.time() + 3600))
        r = post(body(f"forged{next(_visitors)}@forewarden-check.io", token=forge(salt, time.time() - 60)), with_token=False)
        check("token: a token we sign ourselves with the server secret is accepted (control)", r.status_code == 202, r.text)
    else:
        print("skip  token: the forged, expired and wrong-salt checks need --home")
    shared = token()
    codes = [post(body(f"share{next(_visitors)}@forewarden-check.io", token=shared), with_token=False).status_code for _ in range(8)]
    check("token: one token is good for a few submissions, then 400 token", codes[:6] == [202] * 6 and codes[6:] == [400, 400], str(codes))

    # ------------------------------------------------------------------ abuse protection
    ip = visitor()
    codes = [post({"name": "x"}, with_token=False, ip=ip) for _ in range(12)]
    shape = codes[-1]
    check("limit: one address is stopped after 10 submissions in ten minutes (429 `rate_limited`)", [c.status_code for c in codes[:10]] == [400] * 10 and shape.status_code == 429, str([c.status_code for c in codes]))
    check("limit: ... with Retry-After, the stable body and no-store", shape.json() == {"detail": "Too many requests. Try again later.", "code": "rate_limited"} and 1 <= int(shape.headers["retry-after"]) <= 600
          and shape.headers["cache-control"] == "no-store", f"{shape.text} {dict(shape.headers)}")
    other = post(body(f"fresh{next(_visitors)}@forewarden-check.io"))
    check("limit: another address is not affected", other.status_code == 202)
    ip_form = visitor()
    codes = [anon.get("/api/access-requests/form", headers=ip_form).status_code for _ in range(22)]
    check("limit: the form token endpoint is counted too (sign-in class, 20 a minute per address, 429 by the proxy)", codes[:20] == [200] * 20 and 429 in codes[20:], str(codes))
    hot = f"hot{next(_visitors)}@forewarden-check.io"
    codes = [post(body(hot)).status_code for _ in range(5)]
    r_hot = post(body(hot))
    check("limit: one email is stopped after 3 submissions an hour, whoever sends them (429)", codes[:3] == [202] * 3 and codes[3] == 429 and r_hot.status_code == 429 and int(r_hot.headers["retry-after"]) > 1,
          f"{codes} {r_hot.status_code}")
    count_now = queue()["counts"]
    made_today = sum(count_now.values())
    check("limit: ... and it never makes a second request", len(by_email(hot)) == 1)
    settings(access_requests_daily_cap=max(1, made_today))
    time.sleep(2.5)
    r_cap = post(body(f"cap{next(_visitors)}@forewarden-check.io"))
    r_cap_dup = post(body(new_email))
    r_cap_user = post(body("owner@forewarden-check.io"))
    r_cap_hp = post(body("x@forewarden-check.io", website="y"), with_token=False)
    check("daily cap: past it every submission is 429 `rate_limited` with Retry-After (never the 202, which would give an existing address away)",
          all(x.status_code == 429 and x.json()["code"] == "rate_limited" and int(x.headers["retry-after"]) >= 1 for x in (r_cap, r_cap_dup, r_cap_user, r_cap_hp)), f"{r_cap.status_code} {r_cap_dup.status_code} {r_cap_user.status_code} {r_cap_hp.status_code}")
    settings(access_requests_daily_cap=10000)
    check("daily cap: raising it lets requests in again", post(body(f"cap{next(_visitors)}@forewarden-check.io")).status_code == 202)

    big = body(f"big{next(_visitors)}@forewarden-check.io", intent="x" * 9000)
    r = post(big)
    check("body cap: more than 8 KB is 413", r.status_code == 413 and r.json().get("code") == "too_large", r.text[:200])

    def chunks():
        payload = json.dumps({**body("c@forewarden-check.io"), "intent": "y" * 9000}).encode()
        for i in range(0, len(payload), 1024):
            yield payload[i:i + 1024]

    r = anon.post("/api/access-requests", headers={**visitor(), "content-type": "application/json"}, content=chunks())
    check("body cap: a chunked body with no Content-Length is 413 too", r.status_code == 413, f"{r.status_code} {r.text[:120]}")
    r = post(body(f"origin{next(_visitors)}@forewarden-check.io"), headers={"Origin": "https://evil.example"})
    check("origin: a foreign Origin is 403 `origin`", r.status_code == 403 and r.json().get("code") == "origin", r.text)
    r = post(body(f"origin{next(_visitors)}@forewarden-check.io"), headers={"Origin": "null"})
    check("origin: Origin `null` is 403 too", r.status_code == 403 and r.json().get("code") == "origin", r.text)
    r = post(body(f"origin{next(_visitors)}@forewarden-check.io"), headers=ORIGIN)
    check("origin: the site's own Origin is accepted", r.status_code == 202, r.text)
    r = post(body(f"origin{next(_visitors)}@forewarden-check.io"))
    check("origin: no Origin (curl, the SDK) is accepted", r.status_code == 202, r.text)
    r = anon.get("/api/access-requests/nothing", headers=visitor())
    check("public: any other path under it needs a session (401)", r.status_code == 401, str(r.status_code))
    r = anon.get("/api/account/access-requests", headers=visitor())
    check("public: the admin list needs a session (401)", r.status_code == 401, str(r.status_code))

    # ------------------------------------------------------------------ the queue
    stamp = f"q{int(time.time())}"
    people = [("Zed Zebra", f"zed.{stamp}@forewarden-check.io", "Zebra Works"), ("Amy Alpha", f"amy.{stamp}@forewarden-check.io", "Alpha Labs"),
              ("Bob Beta", f"bob.{stamp}@forewarden-check.io", "Beta Retail"), ("Cy Gamma", f"cy.{stamp}@forewarden-check.io", "Gamma Freight"), ("Di Delta", f"di.{stamp}@forewarden-check.io", "Alpha Labs")]
    for name, email, company in people:
        assert post(body(email, name=name, company=company)).status_code == 202
        time.sleep(1.1)  # distinct created_at seconds, so "newest first" has an answer
    listed = queue(q=stamp)
    check("queue: newest first, with a total and counts", [i["email"] for i in listed["items"]] == [p[1] for p in reversed(people)] and listed["total"] == 5
          and set(listed["counts"]) == {"pending", "approved", "declined", "invited"} and listed["counts"]["pending"] >= 5, str([i["email"] for i in listed["items"]]))
    one = listed["items"][0]
    check("queue: an item has the documented fields and no history", {"id", "name", "email", "company", "role", "team_size", "intent", "status", "created_at", "updated_at", "decided_by", "decided_at",
                                                                        "decision_message", "invite_id", "invite_status"} <= set(one) and "history" not in one and isinstance(one["created_at"], int))
    check("queue: search finds a name, an email and a company, ignoring case", {i["name"] for i in queue(q="ZEBRA")["items"]} >= {"Zed Zebra"} and queue(q=f"AMY.{stamp.upper()}")["total"] == 1
          and {i["email"] for i in queue(q="alpha labs")["items"] if stamp in i["email"]} == {people[1][1], people[4][1]})
    check("queue: search treats % and _ as text", queue(q="%")["total"] == 0 and queue(q="_")["total"] == 0)
    page1 = owner.call("GET", "/api/account/access-requests", params={"q": stamp, "limit": 2, "offset": 0}).json()
    page2 = owner.call("GET", "/api/account/access-requests", params={"q": stamp, "limit": 2, "offset": 2}).json()
    page3 = owner.call("GET", "/api/account/access-requests", params={"q": stamp, "limit": 2, "offset": 4}).json()
    check("queue: pagination", [len(page1["items"]), len(page2["items"]), len(page3["items"])] == [2, 2, 1] and page1["total"] == page2["total"] == page3["total"] == 5
          and {i["id"] for i in page1["items"]} | {i["id"] for i in page2["items"]} | {i["id"] for i in page3["items"]} == {i["id"] for i in listed["items"]})
    check("queue: status filter", queue(status="pending", q=stamp)["total"] == 5 and queue(status="declined", q=stamp)["total"] == 0)
    check("queue: a limit above 200 and a bad status are refused", owner.call("GET", "/api/account/access-requests", params={"limit": 201}).status_code == 422
          and owner.call("GET", "/api/account/access-requests", params={"status": "bogus"}).status_code == 400)
    detail = owner.call("GET", f"/api/account/access-requests/{one['id']}").json()
    check("queue: one request carries its history", detail["id"] == one["id"] and detail["history"] and detail["history"][0]["action"] == "created" and detail["history"][0]["actor"] == "system", str(detail))
    check("queue: an unknown id is 404", owner.call("GET", "/api/account/access-requests/doesnotexist").status_code == 404)

    # ------------------------------------------------------------------ approve
    zed, amy, bob, cy, di = (by_email(p[1])[0] for p in people)
    inv_before = len(owner.call("GET", "/api/auth/invites").json()["items"])
    r = owner.call("POST", f"/api/account/access-requests/{amy['id']}/approve", json={"message": "Welcome aboard"})
    j = r.json() if r.status_code == 200 else {}
    check("approve: 200 with the request, the invitation and the link (no mail server)", r.status_code == 200 and j["request"]["status"] == "invited" and j["invite"]["id"] and j["invite"]["expires_at"] > time.time()
          and j["link"] and "/invite/" in j["link"] and j["emailed"] is False and j["email_error"], r.text)
    check("approve: the request records who decided and the invitation", j["request"]["decided_by"]["name"] == "Owner" and j["request"]["invite_id"] == j["invite"]["id"] and j["request"]["invite_status"] == "pending"
          and j["request"]["decision_message"] == "Welcome aboard", str(j.get("request")))
    invites = owner.call("GET", "/api/auth/invites").json()["items"]
    mine = [i for i in invites if i["email"] == amy["email"]]
    check("approve: it is a real invitation with the Viewer role, no group, no workspace, created by the admin",
          len(mine) == 1 and mine[0]["status"] == "pending" and [r_["name"] for r_ in mine[0]["roles"]] == ["Viewer"] and mine[0]["groups"] == [] and mine[0]["workspaces"] == [] and mine[0]["created_by"] == "Owner", str(mine))
    link_token = j["link"].rsplit("/invite/", 1)[1]
    d = anon.get(f"/api/auth/invites/{link_token}", headers=visitor())
    check("approve: the link opens the existing invitation page API", d.status_code == 200 and d.json()["email"] == amy["email"] and d.json()["roles"] == ["Viewer"], d.text)
    again = owner.call("POST", f"/api/account/access-requests/{amy['id']}/approve", json={})
    ja = again.json() if again.status_code == 200 else {}
    check("approve twice: 200, the same invitation, no link, nothing sent, nothing made", again.status_code == 200 and ja["invite"]["id"] == j["invite"]["id"] and ja["link"] is None and ja["emailed"] is False
          and len([i for i in owner.call("GET", "/api/auth/invites").json()["items"] if i["email"] == amy["email"]]) == 1, again.text)
    results: list = []

    def click() -> None:
        results.append(owner.call("POST", f"/api/account/access-requests/{bob['id']}/approve", json={}))

    threads = [threading.Thread(target=click) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    ids = {r_.json()["invite"]["id"] for r_ in results if r_.status_code == 200}
    check("approve: four clicks at once make one invitation", all(r_.status_code == 200 for r_ in results) and len(ids) == 1
          and len([i for i in owner.call("GET", "/api/auth/invites").json()["items"] if i["email"] == bob["email"] and i["status"] == "pending"]) == 1, str([r_.status_code for r_ in results]))
    acc = new_client().post(f"/api/auth/invites/{link_token}/accept", headers={**ORIGIN, **visitor()}, json={"password": PASSWORD, "display_name": "Amy Alpha"})
    check("approve: the invitation is accepted and the account has the Viewer role", acc.status_code == 200, acc.text)
    amy_session = login(amy["email"])
    who = amy_session.call("GET", "/api/settings/whoami").json()
    check("approve: the new person signs in with exactly the default role", "catalog.read" in who["permissions"] and "sql.execute" not in who["permissions"] and "admin.manage" not in who["permissions"], str(who.get("permissions")))
    check("approve: the request shows the invitation as accepted", owner.call("GET", f"/api/account/access-requests/{amy['id']}").json()["invite_status"] == "accepted")
    hist = [h["action"] for h in owner.call("GET", f"/api/account/access-requests/{amy['id']}").json()["history"]]
    check("approve: the history says created, approved, invited and the email outcome", hist[:3] == ["created", "approved", "invited"] and "email_failed" in hist, str(hist))
    # an address that became a user while its request waited
    userized = by_email(people[3][1])[0]
    assert owner.call("POST", "/api/account/users", json={"username": userized["email"], "display_name": "Cy", "password": PASSWORD, "roles": []}).status_code == 201
    r = owner.call("POST", f"/api/account/access-requests/{userized['id']}/approve", json={})
    check("approve: an address that already has an account is 409 and the request stays pending", r.status_code == 409 and "already has an account" in r.json()["detail"]
          and owner.call("GET", f"/api/account/access-requests/{userized['id']}").json()["status"] == "pending", r.text)
    # the hand-out rules: whoever approves is the creator of the invitation and must be allowed to give its role
    r = manager.call("POST", f"/api/account/access-requests/{zed['id']}/approve", json={})
    check("hand-out rules: someone with access_requests.manage who may not hand out roles is refused (403) and nothing is made", r.status_code == 403
          and owner.call("GET", f"/api/account/access-requests/{zed['id']}").json()["status"] == "pending"
          and not [i for i in owner.call("GET", "/api/auth/invites").json()["items"] if i["email"] == zed["email"]], r.text)
    r = acct.call("POST", f"/api/account/access-requests/{zed['id']}/approve", json={})
    zed_invite = [i for i in owner.call("GET", "/api/auth/invites").json()["items"] if i["email"] == zed["email"]]
    check("hand-out rules: an Account Admin may, and is the creator of the invitation", r.status_code == 200 and len(zed_invite) == 1 and zed_invite[0]["created_by"] == "acct"
          and r.json()["request"]["decided_by"]["name"] == "acct", r.text)
    # the default role changes the invitation
    r = settings(access_requests_default_role=roles["Editor"])
    assert r.status_code == 200, r.text
    ed_email = f"ed.{stamp}@forewarden-check.io"
    assert post(body(ed_email)).status_code == 202
    r = owner.call("POST", f"/api/account/access-requests/{by_email(ed_email)[0]['id']}/approve", json={})
    ed_invite = [i for i in owner.call("GET", "/api/auth/invites").json()["items"] if i["email"] == ed_email]
    check("settings: the default role is the one invited with (Editor)", r.status_code == 200 and len(ed_invite) == 1 and [x["name"] for x in ed_invite[0]["roles"]] == ["Editor"], r.text)
    settings(access_requests_default_role="")
    check("settings: an empty role means Viewer again", owner.call("GET", "/api/account/settings").json()["settings"]["access_requests_default_role"] == roles["Viewer"])

    # ------------------------------------------------------------------ decline and delete
    for label, email, message in (("without a message", f"dec1.{stamp}@forewarden-check.io", ""), ("with a message (no mail server)", f"dec2.{stamp}@forewarden-check.io", "Not a fit right now.")):
        assert post(body(email)).status_code == 202
        row = by_email(email)[0]
        r = owner.call("POST", f"/api/account/access-requests/{row['id']}/decline", json={"message": message})
        j = r.json() if r.status_code == 200 else {}
        check(f"decline: {label}", r.status_code == 200 and j["request"]["status"] == "declined" and j["emailed"] is False and j["request"]["decision_message"] == message
              and j["request"]["decided_by"]["name"] == "Owner", r.text)
    dec = by_email(f"dec2.{stamp}@forewarden-check.io")[0]
    r = owner.call("POST", f"/api/account/access-requests/{dec['id']}/decline", json={"message": "again"})
    check("decline twice: a 200 no-op that keeps the first decision", r.status_code == 200 and r.json()["request"]["decision_message"] == "Not a fit right now." and r.json()["emailed"] is False, r.text)
    r = owner.call("POST", f"/api/account/access-requests/{amy['id']}/decline", json={})
    check("decline: a request that has an invitation is 409", r.status_code == 409 and owner.call("GET", f"/api/account/access-requests/{amy['id']}").json()["status"] == "invited", r.text)
    check("decline: an unknown id is 404 and a message over 500 characters is 422", owner.call("POST", "/api/account/access-requests/nope/decline", json={}).status_code == 404
          and owner.call("POST", f"/api/account/access-requests/{dec['id']}/decline", json={"message": "m" * 501}).status_code == 422)
    check("decline: it stays out of the declined count of nobody else", queue(status="declined")["counts"]["declined"] >= 2)
    r = owner.call("DELETE", f"/api/account/access-requests/{amy['id']}")
    check("delete: an invited request is 409", r.status_code == 409, r.text)
    r = owner.call("DELETE", f"/api/account/access-requests/{dec['id']}")
    check("delete: a declined request is deleted (200)", r.status_code == 200 and r.json() == {"ok": True} and not by_email(dec["email"]) and owner.call("GET", f"/api/account/access-requests/{dec['id']}").status_code == 404, r.text)
    check("delete: deleting it again, or an unknown id, is 200", owner.call("DELETE", f"/api/account/access-requests/{dec['id']}").status_code == 200 and owner.call("DELETE", "/api/account/access-requests/nope").status_code == 200)
    check("delete: a pending request is 409", owner.call("DELETE", f"/api/account/access-requests/{di['id']}").status_code == 409)
    r = owner.call("POST", f"/api/account/access-requests/{by_email(f'dec1.{stamp}@forewarden-check.io')[0]['id']}/approve", json={})
    check("approve: a declined request can still be approved (the administrator changed their mind)", r.status_code == 200 and r.json()["request"]["status"] == "invited", r.text)

    # ------------------------------------------------------------------ bulk
    bulk_emails = [f"bulk{i}.{stamp}@forewarden-check.io" for i in range(5)]
    for e in bulk_emails:
        assert post(body(e)).status_code == 202
    ids = [by_email(e)[0]["id"] for e in bulk_emails]
    r = owner.call("POST", "/api/account/access-requests/bulk", json={"action": "approve", "ids": [ids[0], ids[1], "unknown-id", amy["id"], userized["id"]], "message": "bulk welcome"})
    res = {x["id"]: x for x in r.json()["results"]} if r.status_code == 200 else {}
    check("bulk approve: one result per id, partial failure does not stop the rest", r.status_code == 200 and len(r.json()["results"]) == 5 and res[ids[0]]["ok"] and res[ids[1]]["ok"]
          and res[ids[0]]["status"] == "invited" and res[ids[0]]["link"] and res[ids[0]]["emailed"] is False and res["unknown-id"]["ok"] is False and res["unknown-id"]["error"]
          and res[amy["id"]]["ok"] and res[amy["id"]]["link"] is None and res[userized["id"]]["ok"] is False and "already has an account" in res[userized["id"]]["error"], r.text)
    r = owner.call("POST", "/api/account/access-requests/bulk", json={"action": "decline", "ids": [ids[2], ids[3], amy["id"], "unknown-id"], "message": ""})
    res = {x["id"]: x for x in r.json()["results"]} if r.status_code == 200 else {}
    check("bulk decline: partial failure (an invited request, an unknown id)", r.status_code == 200 and res[ids[2]]["ok"] and res[ids[2]]["status"] == "declined" and res[ids[3]]["ok"]
          and not res[amy["id"]]["ok"] and not res["unknown-id"]["ok"], r.text)
    check("bulk: 0 and 101 ids and an unknown action are 422", all(owner.call("POST", "/api/account/access-requests/bulk", json=b).status_code == 422 for b in
                                                                 ({"action": "approve", "ids": []}, {"action": "approve", "ids": [f"i{i}" for i in range(101)]}, {"action": "delete", "ids": ["a"]})))
    r = owner.call("POST", "/api/account/access-requests/bulk", json={"action": "approve", "ids": [f"i{i}" for i in range(100)]})
    check("bulk: 100 ids is allowed", r.status_code == 200 and len(r.json()["results"]) == 100)

    # ------------------------------------------------------------------ rbac and tokens
    probe = by_email(bulk_emails[4])[0]["id"]
    for who_, person in (("a Viewer", viewer), ("an Editor", editor)):
        codes = [person.call("GET", "/api/account/access-requests").status_code, person.call("GET", f"/api/account/access-requests/{probe}").status_code,
                 person.call("POST", f"/api/account/access-requests/{probe}/approve", json={}).status_code, person.call("POST", f"/api/account/access-requests/{probe}/decline", json={}).status_code,
                 person.call("POST", "/api/account/access-requests/bulk", json={"action": "decline", "ids": [probe]}).status_code, person.call("DELETE", f"/api/account/access-requests/{probe}").status_code]
        check(f"rbac: {who_} is refused everywhere (403)", codes == [403] * 6, str(codes))
    check("rbac: the request is untouched by those attempts", owner.call("GET", f"/api/account/access-requests/{probe}").json()["status"] == "pending")
    anon_resp = [anon.get("/api/account/access-requests"), anon.post(f"/api/account/access-requests/{probe}/approve", json={})]
    check("rbac: anonymous is 401", [x.status_code for x in anon_resp] == [401, 401], str([(x.status_code, x.text[:80]) for x in anon_resp]))
    codes = [reader.call("GET", "/api/account/access-requests").status_code, reader.call("GET", f"/api/account/access-requests/{probe}").status_code,
             reader.call("POST", f"/api/account/access-requests/{probe}/approve", json={}).status_code, reader.call("POST", f"/api/account/access-requests/{probe}/decline", json={}).status_code,
             reader.call("DELETE", f"/api/account/access-requests/{probe}").status_code, reader.call("GET", "/api/account/users").status_code]
    check("rbac: a custom role with only access_requests.read reads and cannot decide or see the rest of the console", codes == [200, 200, 403, 403, 403, 403], str(codes))
    owner.call("PUT", "/api/settings/token-policy", json={"allow_admin_scopes": True, "allow_no_expiry": False})

    def mint(*scope_ids: str):
        r = owner.call("POST", "/api/settings/tokens", json={"comment": "check", "lifetime_days": 30, "scopes": list(scope_ids), "allow_admin_scopes": True})
        assert r.status_code == 201, r.text
        return {"Authorization": f"Bearer {r.json()['token']}"}

    t_read, t_manage, t_sql, t_admin = mint("access_requests.read"), mint("access_requests.manage"), mint("sql.read"), mint("admin.manage")
    got = lambda h, m, p, **kw: anon.request(m, p, headers=h, **kw)  # noqa: E731
    check("token: access_requests.read lists and opens requests", got(t_read, "GET", "/api/account/access-requests").status_code == 200 and got(t_read, "GET", f"/api/account/access-requests/{probe}").status_code == 200)
    r = got(t_read, "POST", f"/api/account/access-requests/{probe}/decline", json={})
    check("token: ... and is refused every change, naming the scope it needs", r.status_code == 403 and r.json().get("code") == "token_scope" and r.json().get("needs") == ["access_requests.manage"], r.text)
    check("token: ... and the rest of the console stays closed", got(t_read, "GET", "/api/account/users").status_code == 403 and got(t_manage, "GET", "/api/account/settings").status_code == 403)
    check("token: access_requests.manage (which includes read) lists", got(t_manage, "GET", "/api/account/access-requests").status_code == 200)
    check("token: sql.read and admin.manage tokens are refused (admin.manage does not imply the queue)", got(t_sql, "GET", "/api/account/access-requests").status_code == 403 and got(t_admin, "GET", "/api/account/access-requests").status_code == 403)
    r = got(t_manage, "POST", f"/api/account/access-requests/{probe}/decline", json={"message": ""})
    check("token: access_requests.manage declines", r.status_code == 200 and r.json()["request"]["status"] == "declined", r.text)
    check("token: ... and deletes", got(t_manage, "DELETE", f"/api/account/access-requests/{probe}").status_code == 200 and got(t_manage, "GET", f"/api/account/access-requests/{probe}").status_code == 404)
    check("token: an unscoped route of the public pair is unaffected by a token", anon.get("/api/access-requests/form", headers={**t_sql, **visitor()}).status_code == 200)
    r = viewer.call("POST", "/api/settings/tokens", json={"comment": "nope", "lifetime_days": 30, "scopes": ["access_requests.read"], "allow_admin_scopes": True})
    check("token: a Viewer cannot put the scope on a token", r.status_code in (400, 403), r.text)

    # ------------------------------------------------------------------ notification event
    check("notify: the event `access_request.created` is in the notification catalogue", "access_request.created" in json.dumps(owner.call("GET", "/api/notifications/settings").json()))
    bell: list = []
    for _ in range(20):  # delivered on a worker thread of the control plane, straight into the environment's own notification center
        bell = [n for n in owner.call("GET", "/api/notifications", params={"limit": 200}).json()["items"] if n["event"] == "access_request.created"]
        if bell:
            break
        time.sleep(0.5)
    mine = [n for n in bell if "Zed Zebra" in n["body"]]
    check("notify: an admin's bell shows the new request once (name and company, a link to the queue, never the email address)",
          len(mine) == 1 and "Zebra Works" in mine[0]["body"] and mine[0]["url"] == "/account/access-requests" and not any("@" in (n["body"] + n["title"]) for n in bell), str(bell[:1]))
    check("notify: ... and a person without access_requests.read gets none", not [n for n in viewer.call("GET", "/api/notifications", params={"limit": 200}).json()["items"] if n["event"] == "access_request.created"])

    # ------------------------------------------------------------------ timing
    known_emails = [f"{n}@forewarden-check.io" for n in ("viewer", "editor", "acct", "reader", "manager")]  # an address takes 3 submissions an hour
    refill(80)
    time.sleep(3.4)
    for _ in range(3):  # warm up the connection and the caches
        post(body(f"warm{next(_visitors)}@forewarden-check.io"))

    def sample(emails: list[str]) -> list[float]:
        out = []
        for e in emails:
            p = {**body(e), "token": pool.pop()[0]}
            t0 = time.perf_counter()
            r = anon.post("/api/access-requests", headers=visitor(), json=p)
            out.append(time.perf_counter() - t0)
            assert r.status_code == 202, r.text
        return out

    known_times = sample([e for e in known_emails for _ in range(3)] + [e for e in (amy["email"], userized["email"]) for _ in range(2)])  # these two were submitted once each already
    unknown_times = sample([f"fresh{next(_visitors)}.{stamp}@forewarden-check.io" for _ in range(19)])
    blocked_times = sample([f"b{next(_visitors)}@mailinator.com" for _ in range(19)])
    mk, mu, mb = statistics.median(known_times), statistics.median(unknown_times), statistics.median(blocked_times)
    check(f"timing: an existing user vs an unknown email: medians {mk * 1000:.0f} ms vs {mu * 1000:.0f} ms (ratio < 1.5, difference < 60 ms)",
          max(mk, mu) / min(mk, mu) < 1.5 and abs(mk - mu) < 0.06)
    check(f"timing: a blocked domain vs an unknown email: medians {mb * 1000:.0f} ms vs {mu * 1000:.0f} ms", max(mb, mu) / min(mb, mu) < 1.5 and abs(mb - mu) < 0.06)
    hp_times = []
    for _ in range(12):
        t0 = time.perf_counter()
        anon.post("/api/access-requests", headers=visitor(), json={**body(f"h{next(_visitors)}@forewarden-check.io"), "website": "spam"})
        hp_times.append(time.perf_counter() - t0)
    mh = statistics.median(hp_times)
    check(f"timing: a honeypot hit vs an unknown email: medians {mh * 1000:.0f} ms vs {mu * 1000:.0f} ms", max(mh, mu) / min(mh, mu) < 1.5 and abs(mh - mu) < 0.06)

    # ------------------------------------------------------------------ retention (the scheduler's job, run in this process on the same state directory)
    if home:
        from app.access_requests import purge, store
        from app.stores import account as account_store

        db = Path(home) / "control" / "access_requests.sqlite"
        old = int(time.time()) - 40 * 86400
        with sqlite3.connect(db) as c:
            for rid, status, created, decided in (("old-pending", "pending", old, None), ("old-declined", "declined", old, old), ("old-invited", "invited", old, old), ("recent-declined", "declined", old, int(time.time()) - 86400),
                                                   ("fresh-pending", "pending", int(time.time()), None)):
                c.execute("insert into requests (id, name, email, company, status, created_at, updated_at, decided_at) values (?,?,?,?,?,?,?,?)",
                          (rid, "N", f"{rid}@forewarden-check.io", "C", status, created, created, decided))
                c.execute("insert into history (request_id, at, actor, action) values (?,?,?,?)", (rid, created, "system", "created"))
        settings(access_requests_retention_days=30)
        from app.account import policies as _policies

        for _ in range(60):  # the setting was written by the launcher process: wait until this process reads it (a fixed sleep raced on a loaded machine)
            if _policies.access_requests()["retention_days"] == 30:
                break
            time.sleep(0.5)
        removed = purge.run()
        left = {i["id"] for i in store.listing(None, None, 200, 0)[0]}
        check("retention: decided requests 30 days after the decision and pending ones 30 days after they were made are purged, nothing else",
              removed == 3 and {"old-pending", "old-declined", "old-invited"}.isdisjoint(left) and {"recent-declined", "fresh-pending"} <= left, f"{removed} {sorted(left)[:8]}")
        with sqlite3.connect(db) as c:
            orphans = c.execute("select count(*) from history where request_id in ('old-pending','old-declined','old-invited')").fetchone()[0]
        check("retention: their history goes with them", orphans == 0)
        check("retention: a second run removes nothing", purge.run() == 0)
        settings(access_requests_retention_days=180)
        rows = account_store.list_audit(limit=2000)
        purged = [a for a in rows if a["action"] == "access_request.purged"]
        check("retention: an `access_request.purged` audit row carries the count", len(purged) == 1 and purged[0]["details"]["count"] == 3 and purged[0]["actor"] == "system", str(purged))
    else:
        print("skip  retention: needs --home")

    # ------------------------------------------------------------------ audit
    audit = owner.call("GET", "/api/account/audit", params={"limit": 500}).json()["items"]
    actions = {}
    for a in audit:
        actions.setdefault(a["action"], []).append(a)
    for action in ("access_request.created", "access_request.approved", "access_request.invited", "access_request.declined", "access_request.deleted"):
        check(f"audit: {action} rows exist", action in actions, str(sorted(actions))[:200])
    created = actions.get("access_request.created", [])
    check("audit: a created row names the public form as actor and masks the email", created and created[0]["actor"] == "public form" and "@" in json.dumps(created[0].get("details")) and new_email not in json.dumps(created[0]), str(created[:1]))
    approved = actions.get("access_request.approved", [])
    check("audit: an approval names the admin and the target request, with the masked email", any(a["actor"] == "owner@forewarden-check.io" and "***" in json.dumps(a.get("details")) and a["target"] for a in approved), str(approved[:1]))
    if home:
        with sqlite3.connect(Path(home) / "control" / "settings.sqlite") as c:  # the identity trail the existing invite routes write to (not listed by the account audit, which reads each workspace's own file)
            invite_rows = c.execute("select actor, details from audit where action='invite.create' and details like '%access request%'").fetchall()
        check("audit: each invitation is also an `invite.create` row of the identity audit, marked as coming from an access request", len(invite_rows) >= 3 and all("***" not in r[1] for r in invite_rows), str(invite_rows[:2]))
    check("audit: no audit row carries a full request email", not any(e in json.dumps(a) for a in created for e in (new_email, dirty)))

    # ------------------------------------------------------------------ closed again
    settings(access_requests_enabled=False)
    time.sleep(2.5)
    r = post(body(f"late{next(_visitors)}@forewarden-check.io"))
    form_closed = anon.get("/api/access-requests/form", headers=visitor()).json()
    check("disabled: turning the setting off closes the form and the post (403 `closed`)", r.status_code == 403 and r.json()["code"] == "closed" and form_closed["open"] is False and form_closed["token"] is None, r.text)


if __name__ == "__main__":
    sys.exit(main())
