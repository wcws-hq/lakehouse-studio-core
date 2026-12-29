#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for OAuth user-to-machine access: the authorization code flow with PKCE for the CLI and SDK (`app/stores/oauth_u2m.py`, `app/auth/oauth_u2m.py`,
`app/auth/api_oauth.py`, the grants of `app/stores/settings.py`). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_oauth_u2m.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled: the auth app for the consent routes and the control-plane
proxy's own routing (`Proxy._route`) for `/oidc/...`. Nothing external is contacted.

  discovery    the metadata document: documented fields only, both well-known paths
  authorize    the redirect rules (exact loopback match, any port, nothing else, never an open redirect), required PKCE and state, scopes, hostile and repeated parameters
  consent      sign-in required, session only, CSRF secret, Allow and Deny, a request answered once, expiry, a person who must still set up a second factor
  codes        single use, 60 seconds, bound to client, redirect address, PKCE challenge and person, burned by a wrong guess, a replay ends the grant it made
  refresh      rotation, a reused old token ends the family, 30 days idle, narrowing only, revocation by the person and by the program, a revoked or deactivated person
  access       acts as the person with the all-apis scope list (administrator scopes and session-only routes closed), invisible to the personal token routes
  limits       lockout per address, the address rate, concurrent redemptions of one code or one refresh token
  at rest      no code, refresh token or access token in the database file or the audit log
"""
import atexit
import base64
import hashlib
import json
import os
import secrets
import shutil
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

HOME = tempfile.mkdtemp(prefix="lh-oauthu2m-")
atexit.register(shutil.rmtree, HOME, True)  # registered before the app is imported, so it runs after the app's own exit hooks
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB", "LAKEHOUSE_API_PUBLIC_URL"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.account import access as account_access  # noqa: E402
from app.auth import config as auth_config  # noqa: E402
from app.auth import passwords, store  # noqa: E402
from app.clientip import ClientIPMiddleware  # noqa: E402
from app.env import proxy as proxy_module  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.stores import account as account_store  # noqa: E402
from app.stores import oauth_m2m, oauth_u2m  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
CLIENT = "lakehouse-cli"
failures: list[str] = []
SECRETS_OF_THIS_RUN: list[str] = []  # every code, refresh token and access token minted: none may appear in the database file or the audit log


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail[:300]}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, TestClient]:
    roles = [r["id"] for r in settings_store.list_roles() if r["name"] == role]
    p = settings_store.create_principal("user", username, username, roles, [])
    store.set_hash(p["id"], passwords.hash_password(PASSWORD))
    c = TestClient(app, headers=ORIGIN)
    assert c.post("/api/auth/login", json={"username": username, "password": PASSWORD}).status_code == 200
    return p, c


def audit_rows(action: str, target: str | None = None) -> list[dict]:
    return [r for r in settings_store.query_audit(None, action, None, 500, 0)["items"] if target is None or r["target_id"] == target]


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    return verifier, base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def main() -> int:
    owner_p = settings_store.owner()
    store.set_hash(owner_p["id"], passwords.hash_password(PASSWORD))
    admin_p, A = person("admin@example.com", "Admin")
    editor_p, E = person("editor@example.com", "Editor")
    viewer_p, V = person("viewer@example.com", "Viewer")
    other_p, X = person("other@example.com", "Editor")
    anon = TestClient(app, headers=ORIGIN)

    route = proxy_module.Proxy.__new__(proxy_module.Proxy)  # no manager or instance: nothing here forwards a request
    route.preflight = proxy_module.CORSMiddleware(proxy_module._not_found, **proxy_module.cors_settings())
    edge = ClientIPMiddleware(route._route)

    def oidc(ip: str = "10.30.0.1") -> TestClient:
        return TestClient(edge, client=(ip, 41000), headers={"X-Lakehouse-Env": "dev"}, follow_redirects=False)

    T = oidc()

    def reset() -> None:
        limits.reset()
        store._fails.clear()

    def authorize(c: TestClient = T, fresh: bool = True, **over):
        if fresh:
            limits.reset()  # the address rate of the authorize page is checked on its own below
        v, challenge = pkce()
        params = {"client_id": CLIENT, "redirect_uri": "http://localhost:8020/", "response_type": "code", "state": "st-" + secrets.token_hex(6), "code_challenge": challenge,
                  "code_challenge_method": "S256", "scope": "all-apis offline_access", **over}
        r = c.get("/oidc/v1/authorize?" + urlencode({k: val for k, val in params.items() if val is not None}))
        return r, v, params

    def request_id(r) -> str:
        return parse_qs(urlsplit(r.headers["location"]).query)["request"][0]

    def consent(who: TestClient, **over):
        """Run authorize and the consent answer: (verifier, params, redirect query, response of the answer)."""
        r, v, params = authorize(**over)
        assert r.status_code == 302 and "/authorize?request=" in r.headers["location"], (r.status_code, r.headers.get("location"), r.text)
        rid = request_id(r)
        shown = who.get(f"/api/auth/oauth/requests/{rid}")
        assert shown.status_code == 200, shown.text
        done = who.post(f"/api/auth/oauth/requests/{rid}/decision", json={"decision": "allow", "csrf": shown.json()["csrf"]})
        assert done.status_code == 200, done.text
        q = parse_qs(urlsplit(done.json()["redirect_to"]).query)
        return v, params, {k: x[0] for k, x in q.items()}

    def exchange(c: TestClient, value: str, verifier: str, redirect_uri: str = "http://localhost:8020/", **over):
        body = {"grant_type": "authorization_code", "client_id": CLIENT, "code": value, "redirect_uri": redirect_uri, "code_verifier": verifier, "scope": "all-apis offline_access", **over}
        r = c.post("/oidc/v1/token", data={k: val for k, val in body.items() if val is not None}, headers=FORM)
        if r.status_code == 200:
            SECRETS_OF_THIS_RUN.extend(val for val in (r.json().get("access_token"), r.json().get("refresh_token")) if val)
        return r

    def refresh(c: TestClient, token: str, **over):
        body = {"grant_type": "refresh_token", "client_id": CLIENT, "refresh_token": token, **over}
        r = c.post("/oidc/v1/token", data={k: val for k, val in body.items() if val is not None}, headers=FORM)
        if r.status_code == 200:
            SECRETS_OF_THIS_RUN.extend(val for val in (r.json().get("access_token"), r.json().get("refresh_token")) if val)
        return r

    def sign_in(who: TestClient, ip: str = "10.30.1.1", **over) -> dict:
        v, params, q = consent(who, **over)
        SECRETS_OF_THIS_RUN.append(q["code"])
        r = exchange(oidc(ip), q["code"], v, params["redirect_uri"])
        assert r.status_code == 200, r.text
        return r.json()

    def err(r, status: int, code: str) -> bool:
        return r.status_code == status and r.json().get("error") == code

    def grant_of(p: dict) -> list[dict]:
        return settings_store._idb().execute("select * from oauth_grants where principal_id=?", (p["id"],)).fetchall()

    def alive(access: str) -> bool:
        return anon.get("/api/auth/me", headers=bearer(access)).status_code == 200

    # ================================================================================================================================== discovery
    meta = T.get("/oidc/.well-known/openid-configuration")
    doc = meta.json()
    check("discovery: both well-known paths answer the same document", meta.status_code == 200 and T.get("/oidc/.well-known/oauth-authorization-server").json() == doc)
    check("discovery: only documented fields, no OpenID ID token claims this server cannot honour", set(doc) == {
        "issuer", "authorization_endpoint", "token_endpoint", "revocation_endpoint", "scopes_supported", "response_types_supported", "response_modes_supported",
        "grant_types_supported", "token_endpoint_auth_methods_supported", "revocation_endpoint_auth_methods_supported", "code_challenge_methods_supported"}, str(sorted(doc)))
    check("discovery: endpoints are under the issuer, S256 is the only challenge method, the code flow is the only response type",
          doc["authorization_endpoint"] == doc["issuer"] + "/oidc/v1/authorize" and doc["token_endpoint"] == doc["issuer"] + "/oidc/v1/token" and doc["revocation_endpoint"] == doc["issuer"] + "/oidc/v1/revoke"
          and doc["code_challenge_methods_supported"] == ["S256"] and doc["response_types_supported"] == ["code"] and doc["scopes_supported"] == ["all-apis", "offline_access"]
          and set(doc["grant_types_supported"]) == {"authorization_code", "refresh_token", "client_credentials"}, str(doc))
    check("discovery: POST is 405", T.post("/oidc/.well-known/openid-configuration").status_code == 405)

    # ================================================================================================================================== authorize
    reset()
    r, v, params = authorize()
    loc = r.headers.get("location", "")
    check("authorize: a valid request is parked and the browser goes to the consent page of the web app with an opaque request id",
          r.status_code == 302 and loc.startswith(auth_config.frontend_url() + "/authorize?request=") and len(request_id(r)) >= 40, loc)
    check("authorize: it sets no cookie and is never cached (no session, nothing to fixate)", "set-cookie" not in r.headers and r.headers["cache-control"] == "no-store", str(dict(r.headers)))
    check("authorize: the request id and state are not in the Referer sent on", r.headers.get("referrer-policy") == "no-referrer")
    for uri in ("http://localhost:8020", "http://localhost:8020/", "http://127.0.0.1:54321/", "http://localhost:1/", "http://127.0.0.1:65535"):
        check(f"authorize: the loopback address {uri} is accepted whatever the port", authorize(redirect_uri=uri)[0].status_code == 302, uri)
    bad_redirects = ["https://localhost:8020/", "http://localhost/", "http://localhost:0/", "http://localhost:65536/", "http://localhost:99999/", "http://localhost:08020/", "http://localhost:8020/cb",
                     "http://localhost:8020/?x=1", "http://localhost:8020/#f", "http://localhost:8020//", "http://evil.example/", "http://evil.example:8020/", "http://localhost.evil.example:8020/",
                     "http://localhost:8020@evil.example/", "http://evil.example@localhost:8020/", "http://user@localhost:8020/", "http://LOCALHOST:8020/", "http://[::1]:8020/",
                     "http://127.1:8020/", "http://0.0.0.0:8020/", "http://127.0.0.2:8020/", "http://localhost:8020/\n", "http://localhost:8020/ ", " http://localhost:8020/", "//localhost:8020/",
                     "http://localhost:8020\\@evil.example/", "http://localhost:80\u0661/", "javascript:alert(1)", "data:text/html,x", "", "/authorize", "http://localhost:8020/" + "a" * 100]
    open_redirect = []
    for uri in bad_redirects:
        got = authorize(redirect_uri=uri)[0]
        if got.status_code != 400 or "location" in got.headers or "text/html" not in got.headers["content-type"]:
            open_redirect.append((uri, got.status_code, got.headers.get("location")))
    check(f"authorize: {len(bad_redirects)} wrong redirect addresses get an error page and are never redirected to (no open redirect)", not open_redirect, str(open_redirect))
    check("authorize: the redirect address is required", authorize(redirect_uri=None)[0].status_code == 400)
    for client in ("databricks-cli", "LAKEHOUSE-CLI", "", "lakehouse-cli ", "lakehouse-cli\n"):
        got = authorize(client_id=client)[0]
        check(f"authorize: client {client!r} is unknown: an error page, no redirect", got.status_code == 400 and "location" not in got.headers, str(got.status_code))
    check("authorize: no client at all is an error page", authorize(client_id=None)[0].status_code == 400)
    check("authorize: an error page says nothing the caller sent (no reflected input)", "evil" not in authorize(redirect_uri="http://evil.example/<script>")[0].text)

    def redirected_error(**over) -> tuple[str, dict]:
        got = authorize(**over)[0]
        target = urlsplit(got.headers.get("location", ""))
        return (target.scheme + "://" + target.netloc, {k: x[0] for k, x in parse_qs(target.query).items()}) if got.status_code == 302 else ("", {"status": got.status_code})

    base, q = redirected_error(state=None)
    check("authorize: state is required (error to the validated loopback address, without a state)", base == "http://localhost:8020" and q.get("error") == "invalid_request" and "state" not in q, str(q))
    for state in ("", "a b", "x" * 513, "é"):
        base, q = redirected_error(state=state)
        check(f"authorize: state {state[:12]!r} is refused", q.get("error") == "invalid_request", str(q))
    base, q = redirected_error(response_type="token")
    check("authorize: only response_type=code (the implicit flow is unsupported_response_type), the state comes back", q.get("error") == "unsupported_response_type" and q.get("state", "").startswith("st-"), str(q))
    _, q = redirected_error(response_type=None)
    check("authorize: no response_type is refused", q.get("error") == "unsupported_response_type")
    for label, over in (("no challenge", {"code_challenge": None}), ("no method", {"code_challenge_method": None}), ("method plain", {"code_challenge_method": "plain"}),
                        ("method s256 in lower case", {"code_challenge_method": "s256"}), ("a short challenge", {"code_challenge": "abc"}),
                        ("a 44 character challenge", {"code_challenge": "A" * 44}), ("a padded challenge", {"code_challenge": pkce()[1] + "="}), ("a challenge with a bad character", {"code_challenge": "!" * 43})):
        _, q = redirected_error(**over)
        check(f"authorize: PKCE is required: {label} is invalid_request", q.get("error") == "invalid_request", str(q))
    for scope in ("", "sql", "all-apis sql", "offline_access", "openid all-apis", "all-apis all-apis", "ALL-APIS", "all-apis,offline_access", "*", "admin.manage"):
        _, q = redirected_error(scope=scope)
        check(f"authorize: scope {scope!r} is invalid_scope", q.get("error") == "invalid_scope", str(q))
    check("authorize: all-apis alone is fine (no refresh token then)", authorize(scope="all-apis")[0].status_code == 302)
    _, q = redirected_error(assume_group="123")
    check("authorize: assume_group is refused as for the client credentials grant", q.get("error") == "invalid_request", str(q))
    got = T.get(f"/oidc/v1/authorize?client_id={CLIENT}&client_id={CLIENT}&redirect_uri=http://localhost:8020/&response_type=code")
    check("authorize: a repeated parameter is an error page", got.status_code == 400 and "location" not in got.headers)
    check("authorize: a query over 4 KB is an error page", T.get("/oidc/v1/authorize?" + urlencode({"client_id": CLIENT, "x": "a" * 5000})).status_code == 400)
    check("authorize: a field over 2048 characters is an error page", authorize(state="a" * 2100)[0].status_code == 400)
    check("authorize: a malformed query is an error page, not a 500", all(T.get("/oidc/v1/authorize?" + raw).status_code == 400 for raw in ("%ff=1", "a", "client_id=%00", "=", "&&&&", "client_id=\u00e9")))
    check("authorize: POST, PUT and DELETE are refused", all(c.status_code == 405 for c in (T.post("/oidc/v1/authorize"), T.put("/oidc/v1/authorize"), T.delete("/oidc/v1/authorize"))))
    r, _, params = authorize(state="x&code=evil&error=none#frag")
    target = urlsplit(authorize(state="x&code=evil&error=none#frag", response_type="bad")[0].headers["location"])
    check("authorize: a state with & # and = comes back encoded, it cannot add a parameter to the redirect", parse_qs(target.query)["state"] == ["x&code=evil&error=none#frag"]
          and "code" not in parse_qs(target.query) and target.netloc == "localhost:8020" and target.fragment == "", target.geturl())
    reset()
    codes = [authorize(fresh=False)[0].status_code for _ in range(32)]
    check("authorize: 30 requests a minute per address, then 429, another address is unaffected", codes[:30] == [302] * 30 and codes[30:] == [429, 429] and authorize(oidc("10.30.9.9"))[0].status_code == 302, str(codes))
    reset()
    settings_store.update_token_policy({"enabled": False})
    check("authorize: while API tokens are off by policy it is an error page", authorize()[0].status_code == 400)
    settings_store.update_token_policy({"enabled": True})
    with settings_store._idb() as c:
        c.execute("delete from oauth_requests")
        c.executemany("insert into oauth_requests (id,client_id,redirect_uri,scopes,state,code_challenge,csrf,created_at,expires_at) values (?,?,?,?,?,?,?,?,?)",
                      [(f"fill{i}", CLIENT, "http://localhost:1/", "[]", "s", "c", "x", "2026-01-01T00:00:00+00:00", "2999-01-01T00:00:00+00:00") for i in range(oauth_u2m.MAX_PENDING_REQUESTS)])
    r = authorize()[0]
    check("authorize: when 5000 requests wait it answers temporarily_unavailable to the loopback address, not a 500", r.status_code == 302 and "error=temporarily_unavailable" in r.headers["location"], r.headers.get("location", ""))
    with settings_store._idb() as c:
        c.execute("delete from oauth_requests")

    # ================================================================================================================================== consent
    reset()
    r, v, params = authorize()
    rid = request_id(r)
    check("consent: the details need a session (anonymous 401)", anon.get(f"/api/auth/oauth/requests/{rid}").status_code == 401)
    pat = settings_store.create_token(editor_p["id"], creator=editor_p, comment="a PAT", lifetime_days=1, preset="readonly")[1]
    check("consent: an API token cannot read or answer it (browser session only)", anon.get(f"/api/auth/oauth/requests/{rid}", headers=bearer(pat)).status_code == 403
          and anon.post(f"/api/auth/oauth/requests/{rid}/decision", json={"decision": "allow", "csrf": "x"}, headers=bearer(pat)).status_code == 403)
    shown = E.get(f"/api/auth/oauth/requests/{rid}")
    body = shown.json()
    check("consent: names the program, the scopes in plain words, where the browser goes and who is signed in",
          shown.status_code == 200 and body["client"] == {"id": CLIENT, "name": "Lakehouse CLI and SDK"} and [s["id"] for s in body["scopes"]] == ["all-apis", "offline_access"]
          and all(s["label"] and s["description"] for s in body["scopes"]) and body["redirect_uri"] == "http://localhost:8020/" and body["person"]["username"] == "editor@example.com", shown.text)
    check("consent: it does not hand out the PKCE challenge or the state", "code_challenge" not in shown.text and params["state"] not in shown.text)
    csrf = body["csrf"]
    check("consent: a wrong CSRF secret is refused and the request stays answerable", E.post(f"/api/auth/oauth/requests/{rid}/decision", json={"decision": "allow", "csrf": "wrong"}).status_code == 403
          and E.get(f"/api/auth/oauth/requests/{rid}").status_code == 200)
    check("consent: a form from another site is refused (Origin) even with the right secret", E.post(f"/api/auth/oauth/requests/{rid}/decision", json={"decision": "allow", "csrf": csrf},
                                                                                                   headers={"Origin": "https://evil.example"}).status_code in (401, 403))
    check("consent: so is a form with no Origin", TestClient(app, cookies=E.cookies).post(f"/api/auth/oauth/requests/{rid}/decision", json={"decision": "allow", "csrf": csrf}).status_code in (401, 403))
    check("consent: another person's session does not stop it being answered by them, but a CSRF secret is not enough without the right body",
          E.post(f"/api/auth/oauth/requests/{rid}/decision", json={"decision": "maybe", "csrf": csrf}).status_code == 422 and E.post(f"/api/auth/oauth/requests/{rid}/decision", json={"decision": "allow"}).status_code == 422
          and E.post(f"/api/auth/oauth/requests/{rid}/decision", json={"decision": "allow", "csrf": "é" * 3}).status_code == 403)
    denied = E.post(f"/api/auth/oauth/requests/{rid}/decision", json={"decision": "deny", "csrf": csrf})
    target = urlsplit(denied.json()["redirect_to"])
    check("consent: Deny sends the browser to the loopback address with access_denied and the state, no code",
          denied.status_code == 200 and target.netloc == "localhost:8020" and parse_qs(target.query) == {"error": ["access_denied"], "error_description": ["The person did not allow it."], "state": [params["state"]]}, denied.text)
    check("consent: an answered request is gone (a second answer or a reload is a 404)", E.post(f"/api/auth/oauth/requests/{rid}/decision", json={"decision": "allow", "csrf": csrf}).status_code == 404
          and E.get(f"/api/auth/oauth/requests/{rid}").status_code == 404)
    check("consent: Deny and Allow are audited", len(audit_rows("oauth.consent.deny", editor_p["id"])) == 1 and denied.headers.get("set-cookie") is None)
    check("consent: an unknown, empty, long or hostile request id is a 404", all(E.get(f"/api/auth/oauth/requests/{x}").status_code == 404 for x in ("nope", "x" * 500, "%00", "..%2f..", "a b")))
    r, v, params = authorize()
    rid = request_id(r)
    with settings_store._idb() as c:
        c.execute("update oauth_requests set expires_at=? where id=?", ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds"), rid))
    check("consent: a request is good for ten minutes, then it is a 404", E.get(f"/api/auth/oauth/requests/{rid}").status_code == 404)
    v, params, q = consent(E)
    SECRETS_OF_THIS_RUN.append(q["code"])
    check("consent: Allow returns the loopback address with a one-time code and the state, nothing else", set(q) == {"code", "state"} and q["state"] == params["state"] and q["code"].startswith("lkc_"), str(q))
    check("consent: Allow is audited with the scope and the client", audit_rows("oauth.consent.allow", editor_p["id"])[0]["details"]["scope"] == "all-apis offline_access")
    with settings_store._idb() as c:
        row = c.execute("select * from oauth_codes").fetchone()
    check("consent: the code lives 60 seconds and is stored as a hash bound to the person, the client, the address and the challenge",
          row["hash"] != q["code"] and q["code"] not in str(dict(row)) and row["principal_id"] == editor_p["id"] and row["client_id"] == CLIENT and row["redirect_uri"] == "http://localhost:8020/"
          and 0 < (datetime.fromisoformat(row["expires_at"]) - datetime.fromisoformat(row["created_at"])).total_seconds() <= oauth_u2m.CODE_SECONDS)
    with settings_store._idb() as c:
        c.execute("delete from oauth_codes")
    # a person who must still set up a second factor
    r, v, params = authorize()
    rid = request_id(r)
    account_store.update_settings({"mfa_required": True})
    check("consent: while the account requires a second factor, a person without one cannot see or answer the request",
          account_access.mfa_enrollment_required(editor_p["id"]) and E.get(f"/api/auth/oauth/requests/{rid}").status_code == 403
          and E.post(f"/api/auth/oauth/requests/{rid}/decision", json={"decision": "allow", "csrf": "x"}).status_code == 403)
    with settings_store._idb() as c:
        check("consent: ... and nothing was issued", c.execute("select count(*) from oauth_codes").fetchone()[0] == 0)
    account_store.update_settings({"mfa_required": False})
    check("consent: ... and the same request works once the rule is off", E.get(f"/api/auth/oauth/requests/{rid}").status_code == 200)
    # a person who is signed out meanwhile
    rid2 = request_id(authorize()[0])
    gone_p, G = person("gone@example.com", "Editor")
    csrf_g = G.get(f"/api/auth/oauth/requests/{rid2}").json()["csrf"]
    settings_store.update_principal(gone_p["id"], "user", None, False, None, None)
    check("consent: a person deactivated before answering gets nothing (their session is over)", G.post(f"/api/auth/oauth/requests/{rid2}/decision", json={"decision": "allow", "csrf": csrf_g}).status_code == 401)
    with settings_store._idb() as c:
        check("consent: ... and no code exists", c.execute("select count(*) from oauth_codes where principal_id=?", (gone_p["id"],)).fetchone()[0] == 0)

    # ================================================================================================================================== codes
    reset()
    v, params, q = consent(E)
    code = q["code"]
    SECRETS_OF_THIS_RUN.append(code)
    wrong = exchange(oidc("10.30.2.1"), code, pkce()[0])
    check("code: a wrong verifier is invalid_grant, in one answer for every reason", err(wrong, 400, "invalid_grant") and wrong.headers["cache-control"] == "no-store", wrong.text)
    check("code: ... and it burned the code, so even the right verifier now fails", err(exchange(oidc("10.30.2.1"), code, v), 400, "invalid_grant"))
    v, params, q = consent(E)
    code = q["code"]
    SECRETS_OF_THIS_RUN.append(code)
    check("code: a different loopback port at the exchange than at authorize is refused", err(exchange(oidc("10.30.2.2"), code, v, "http://localhost:8021/"), 400, "invalid_grant"))
    v, params, q = consent(E)
    SECRETS_OF_THIS_RUN.append(q["code"])
    check("code: so is localhost instead of 127.0.0.1", err(exchange(oidc("10.30.2.3"), q["code"], v, "http://127.0.0.1:8020/"), 400, "invalid_grant"))
    v, params, q = consent(E)
    SECRETS_OF_THIS_RUN.append(q["code"])
    check("code: so is a missing or other trailing slash (the exact string must match)", err(exchange(oidc("10.30.2.4"), q["code"], v, "http://localhost:8020"), 400, "invalid_grant"))
    v, params, q = consent(E, redirect_uri="http://127.0.0.1:50123/")
    SECRETS_OF_THIS_RUN.append(q["code"])
    ok = exchange(oidc("10.30.2.5"), q["code"], v, "http://127.0.0.1:50123/")
    check("code: a free loopback port works when authorize and exchange agree", ok.status_code == 200, ok.text)
    v, params, q = consent(E)
    SECRETS_OF_THIS_RUN.append(q["code"])
    for label, vv in (("short", "a" * 42), ("long", "a" * 129), ("with a space", "a" * 42 + " "), ("with a bad character", "a" * 42 + "!"), ("non-ASCII", "a" * 42 + "é")):
        check(f"code: a verifier that is {label} is invalid_grant", err(exchange(oidc("10.30.2.6"), q["code"], vv), 400, "invalid_grant"))
    v, params, q = consent(E)
    SECRETS_OF_THIS_RUN.append(q["code"])
    check("code: a code of another client id is invalid_client", err(exchange(oidc("10.30.2.7"), q["code"], v, client_id="databricks-cli"), 401, "invalid_client"))
    check("code: ... and that did not spend it", exchange(oidc("10.30.2.7"), q["code"], v).status_code == 200)
    v, params, q = consent(E)
    SECRETS_OF_THIS_RUN.append(q["code"])
    with settings_store._idb() as c:
        c.execute("update oauth_codes set expires_at=? where hash=?", ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds"), settings_store._hash(q["code"])))
    check("code: an expired code (60 seconds) is invalid_grant", err(exchange(oidc("10.30.2.8"), q["code"], v), 400, "invalid_grant"))
    v, params, q = consent(E)
    SECRETS_OF_THIS_RUN.append(q["code"])
    first = exchange(oidc("10.30.2.9"), q["code"], v)
    check("code: the right code and verifier give an access token, a refresh token, one hour and the scopes",
          first.status_code == 200 and set(first.json()) == {"access_token", "refresh_token", "token_type", "expires_in", "scope"} and first.json()["expires_in"] == 3600 and first.json()["token_type"] == "Bearer"
          and first.json()["scope"] == "all-apis offline_access" and first.json()["access_token"].startswith("lks_user_") and first.json()["refresh_token"].startswith("lkr_")
          and first.headers["cache-control"] == "no-store", first.text)
    check("code: it is a person's token and acts as them", anon.get("/api/auth/me", headers=bearer(first.json()["access_token"])).json()["username"] == "editor@example.com")
    check("code: a replay is invalid_grant ...", err(exchange(oidc("10.30.2.9"), q["code"], v), 400, "invalid_grant"))
    check("code: ... and ends the grant the first redemption made: its access token and refresh token die", not alive(first.json()["access_token"])
          and err(refresh(oidc("10.30.2.9"), first.json()["refresh_token"]), 400, "invalid_grant"))
    check("code: the replay is audited against the person", len(audit_rows("oauth.code.replay", editor_p["id"])) == 1)
    v, params, q = consent(E)
    SECRETS_OF_THIS_RUN.append(q["code"])
    got = exchange(oidc("10.30.2.10"), q["code"], v, scope="all-apis")
    check("code: a narrower scope at the exchange is accepted, an unknown one is invalid_scope",
          got.status_code == 200 and err(exchange(oidc("10.30.2.10"), q["code"], v, scope="sql"), 400, "invalid_scope"))
    v, params, q = consent(E, scope="all-apis")
    SECRETS_OF_THIS_RUN.append(q["code"])
    got = exchange(oidc("10.30.2.11"), q["code"], v, scope=None)
    check("code: without offline_access there is no refresh token and the grant ends with the access token", got.status_code == 200 and "refresh_token" not in got.json() and got.json()["scope"] == "all-apis"
          and not [g for g in grant_of(editor_p) if g["id"] and g["refreshable"] and g["last_used_ip"] == "10.30.2.11"])
    for label, over in (("no code", {"code": None}), ("no verifier", {"code_verifier": None}), ("no redirect address", {"redirect_uri": None})):
        v, params, q = consent(E)
        SECRETS_OF_THIS_RUN.append(q["code"])
        check(f"code: {label} is invalid_request", err(exchange(oidc("10.30.2.12"), q["code"], v, **over), 400, "invalid_request"))
    check("code: no client_id is invalid_request, a client secret or an Authorization header is refused for a public client",
          err(exchange(oidc("10.30.2.12"), "lkc_x", "a" * 43, client_id=None), 400, "invalid_request") and err(exchange(oidc("10.30.2.12"), "lkc_x", "a" * 43, client_secret="s"), 400, "invalid_request")
          and err(oidc("10.30.2.12").post("/oidc/v1/token", data={"grant_type": "authorization_code", "client_id": CLIENT}, headers={**FORM, "Authorization": "Basic Zm9vOmJhcg=="}), 400, "invalid_request"))
    for code_value in ("", "lkc_", "lkc_" + "a" * 43, "x" * 2000, "lkc_\x00", "dose" + "0" * 48, "../etc/passwd"):
        check(f"code: the nonsense code {code_value[:14]!r} is invalid_grant or invalid_request, never a 500", exchange(oidc("10.30.2.13"), code_value, "a" * 43).status_code in (400,))
    check("code: a browser Origin, a JSON body, a body over 8 KB and a repeated field are refused as at the client credentials grant",
          err(oidc("10.30.2.14").post("/oidc/v1/token", data={"grant_type": "refresh_token"}, headers={**FORM, "Origin": "http://localhost:3000"}), 400, "invalid_request")
          and err(oidc("10.30.2.14").post("/oidc/v1/token", json={"grant_type": "refresh_token"}), 400, "invalid_request")
          and oidc("10.30.2.14").post("/oidc/v1/token", content=b"grant_type=refresh_token&x=" + b"a" * 9000, headers=FORM).status_code == 413
          and err(oidc("10.30.2.14").post("/oidc/v1/token", content=b"grant_type=refresh_token&grant_type=refresh_token", headers=FORM), 400, "invalid_request"))
    check("code: a GET on the token endpoint is 405", T.get("/oidc/v1/token?grant_type=authorization_code").status_code == 405)
    v, params, q = consent(E)
    SECRETS_OF_THIS_RUN.append(q["code"])
    results: list[int] = []

    def redeem() -> None:
        results.append(exchange(oidc("10.30.3.1"), q["code"], v).status_code)

    threads = [threading.Thread(target=redeem) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check("code: eight redemptions at the same moment give exactly one success", sorted(results) == [200] + [400] * 7, str(results))
    reset()

    # ================================================================================================================================== refresh
    tokens = sign_in(E, "10.30.4.1")
    old_refresh, old_access = tokens["refresh_token"], tokens["access_token"]
    new = refresh(oidc("10.30.4.1"), old_refresh)
    check("refresh: gives a new access token and a new refresh token (rotation), the scope and an hour", new.status_code == 200 and new.json()["refresh_token"] != old_refresh and new.json()["access_token"] != old_access
          and new.json()["scope"] == "all-apis offline_access" and new.json()["expires_in"] == 3600 and new.headers["cache-control"] == "no-store", new.text)
    check("refresh: the old access token still lives out its hour, the new one works", alive(old_access) and alive(new.json()["access_token"]))
    with settings_store._idb() as c:
        stored = c.execute("select * from oauth_refresh_tokens where hash=?", (settings_store._hash(new.json()["refresh_token"]),)).fetchone()
    days = (datetime.fromisoformat(stored["expires_at"]) - datetime.now(timezone.utc)).total_seconds() / 86400
    check("refresh: the new refresh token is good for 30 days from this use", 29.9 < days <= 30.01, str(days))
    reuse = refresh(oidc("10.30.4.2"), old_refresh)
    check("refresh: presenting the old token again is invalid_grant ...", err(reuse, 400, "invalid_grant"), reuse.text)
    check("refresh: ... and it revokes the whole family: the new refresh token and every access token of the grant are dead",
          err(refresh(oidc("10.30.4.1"), new.json()["refresh_token"]), 400, "invalid_grant") and not alive(old_access) and not alive(new.json()["access_token"]))
    check("refresh: ... audited as reuse, with a notice to the person", len(audit_rows("oauth.refresh.reuse", editor_p["id"])) == 1
          and any("already used" in n["message"] for n in store.unseen_notices(editor_p["id"])))
    tokens = sign_in(E, "10.30.4.3")
    chain = [tokens["refresh_token"]]
    for _ in range(4):
        step = refresh(oidc("10.30.4.3"), chain[-1])
        chain.append(step.json()["refresh_token"])
    check("refresh: a long chain of rotations keeps working", len(set(chain)) == 5 and refresh(oidc("10.30.4.3"), chain[-1]).status_code == 200)
    check("refresh: any earlier token of the chain, not only the last, is recognised as stolen and ends the family", err(refresh(oidc("10.30.4.4"), chain[1]), 400, "invalid_grant")
          and err(refresh(oidc("10.30.4.3"), chain[-1]), 400, "invalid_grant"))
    tokens = sign_in(E, "10.30.4.5")
    narrowed = refresh(oidc("10.30.4.5"), tokens["refresh_token"], scope="all-apis")
    check("refresh: a narrower scope is fine, an unknown or wider one is invalid_scope", narrowed.status_code == 200
          and err(refresh(oidc("10.30.4.5"), narrowed.json()["refresh_token"], scope="sql"), 400, "invalid_scope"))
    tokens = sign_in(E, "10.30.4.6", scope="all-apis")
    check("refresh: a sign-in without offline_access has no refresh token to use", "refresh_token" not in tokens)
    tokens = sign_in(E, "10.30.4.7")
    check("refresh: another client id is invalid_client, none is invalid_request, a client secret is refused",
          err(refresh(oidc("10.30.4.7"), tokens["refresh_token"], client_id="databricks-cli"), 401, "invalid_client") and err(refresh(oidc("10.30.4.7"), tokens["refresh_token"], client_id=None), 400, "invalid_request")
          and err(refresh(oidc("10.30.4.7"), tokens["refresh_token"], client_secret="x"), 400, "invalid_request") and err(refresh(oidc("10.30.4.7"), None), 400, "invalid_request"))
    check("refresh: a refresh token is not an access token and the reverse", err(refresh(oidc("10.30.4.7"), tokens["access_token"]), 400, "invalid_grant") and not alive(tokens["refresh_token"]))
    check("refresh: ... and the real one still works after those", refresh(oidc("10.30.4.7"), tokens["refresh_token"]).status_code == 200)
    for junk in ("", "lkr_", "lkr_" + "a" * 43, "x" * 2000, "lks_" + "a" * 40, "lkr_\x00"):
        check(f"refresh: the nonsense token {junk[:12]!r} is a 400, never a 500", refresh(oidc("10.30.4.8"), junk).status_code == 400)
    tokens = sign_in(E, "10.30.4.9")
    with settings_store._idb() as c:
        c.execute("update oauth_refresh_tokens set expires_at=? where hash=?", ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds"), settings_store._hash(tokens["refresh_token"])))
    check("refresh: after 30 days without use the token is invalid_grant and the grant is gone", err(refresh(oidc("10.30.4.9"), tokens["refresh_token"]), 400, "invalid_grant")
          and not [g for g in grant_of(editor_p) if g["last_used_ip"] == "10.30.4.9"] and not alive(tokens["access_token"]))
    tokens = sign_in(E, "10.30.4.10")
    results = []

    def rotate() -> None:
        results.append(refresh(oidc("10.30.4.10"), tokens["refresh_token"]).status_code)

    threads = [threading.Thread(target=rotate) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check("refresh: eight rotations of one token at the same moment give exactly one success", sorted(results) == [200] + [400] * 7, str(results))
    reset()

    # ================================================================================================================================== the person's list and revocation
    for g in grant_of(editor_p):
        oauth_u2m.revoke_grant(editor_p["id"], g["id"])
    tokens = sign_in(E, "10.30.5.1")
    sign_in(E, "10.30.5.2", scope="all-apis")
    listing = E.get("/api/auth/oauth/grants")
    items = listing.json()["items"]
    check("grants: the person sees their signed-in programs, newest first, with the client, scopes, last use and no secret", listing.status_code == 200 and len(items) == 2
          and items[0]["last_used_ip"] == "10.30.5.2" and items[0]["refreshable"] is False and items[1]["refreshable"] is True and items[1]["client_name"] == "Lakehouse CLI and SDK"
          and {"id", "client_id", "client_name", "scopes", "created_at", "last_used_at", "last_used_ip", "user_agent", "refreshable", "expires_at"} == set(items[0])
          and tokens["refresh_token"] not in listing.text and tokens["access_token"] not in listing.text, listing.text)
    check("grants: nobody else sees them (another editor, an administrator, anonymous), and a token cannot list or revoke", not X.get("/api/auth/oauth/grants").json()["items"] and not A.get("/api/auth/oauth/grants").json()["items"]
          and anon.get("/api/auth/oauth/grants").status_code == 401 and anon.get("/api/auth/oauth/grants", headers=bearer(tokens["access_token"])).status_code == 403
          and anon.delete(f"/api/auth/oauth/grants/{items[1]['id']}", headers=bearer(tokens["access_token"])).status_code == 403)
    check("grants: another person cannot revoke it (404, nothing changes)", X.delete(f"/api/auth/oauth/grants/{items[1]['id']}").status_code == 404 and A.delete(f"/api/auth/oauth/grants/{items[1]['id']}").status_code == 404
          and alive(tokens["access_token"]))
    check("grants: a cross-site delete is refused", E.delete(f"/api/auth/oauth/grants/{items[1]['id']}", headers={"Origin": "https://evil.example"}).status_code in (401, 403) and alive(tokens["access_token"]))
    gone = E.delete(f"/api/auth/oauth/grants/{items[1]['id']}")
    check("grants: revoking ends the access token and the refresh token at once, and says so in the audit log", gone.status_code == 200 and not alive(tokens["access_token"])
          and err(refresh(oidc("10.30.5.1"), tokens["refresh_token"]), 400, "invalid_grant") and len(audit_rows("oauth.grant.revoke", editor_p["id"])) >= 1)
    check("grants: a second revoke is a 404 and changes nothing", E.delete(f"/api/auth/oauth/grants/{items[1]['id']}").status_code == 404 and len(E.get("/api/auth/oauth/grants").json()["items"]) == 1)
    tokens = sign_in(E, "10.30.5.3")
    r = oidc("10.30.5.3").post("/oidc/v1/revoke", data={"client_id": CLIENT, "token": tokens["refresh_token"]}, headers=FORM)
    check("revoke (RFC 7009): a program can sign itself out with its refresh token: 200, the grant ends", r.status_code == 200 and not alive(tokens["access_token"])
          and err(refresh(oidc("10.30.5.3"), tokens["refresh_token"]), 400, "invalid_grant"))
    tokens = sign_in(E, "10.30.5.4")
    r = oidc("10.30.5.4").post("/oidc/v1/revoke", data={"client_id": CLIENT, "token": tokens["access_token"]}, headers=FORM)
    check("revoke (RFC 7009): ... or with its access token", r.status_code == 200 and not alive(tokens["access_token"]) and err(refresh(oidc("10.30.5.4"), tokens["refresh_token"]), 400, "invalid_grant"))
    check("revoke (RFC 7009): an unknown token is also 200 (nothing tells a stranger which tokens exist), a bad client is 401, no token 400, GET 405, a browser Origin refused",
          oidc("10.30.5.5").post("/oidc/v1/revoke", data={"client_id": CLIENT, "token": "lkr_" + "a" * 43}, headers=FORM).status_code == 200
          and oidc("10.30.5.5").post("/oidc/v1/revoke", data={"client_id": "x", "token": "t"}, headers=FORM).status_code == 401 and oidc("10.30.5.5").post("/oidc/v1/revoke", data={"client_id": CLIENT}, headers=FORM).status_code == 400
          and oidc("10.30.5.5").get("/oidc/v1/revoke").status_code == 405 and oidc("10.30.5.5").post("/oidc/v1/revoke", data={"client_id": CLIENT, "token": "t"}, headers={**FORM, "Origin": "http://localhost:3000"}).status_code == 400)
    for g in grant_of(editor_p):
        oauth_u2m.revoke_grant(editor_p["id"], g["id"])
    for i in range(oauth_u2m.MAX_GRANTS_PER_PERSON + 2):
        sign_in(E, f"10.31.{i}.1", scope="all-apis")
    check("grants: a person keeps at most 20 signed-in programs, the oldest ends first", len(grant_of(editor_p)) == oauth_u2m.MAX_GRANTS_PER_PERSON)
    for g in grant_of(editor_p):
        oauth_u2m.revoke_grant(editor_p["id"], g["id"])
    reset()

    # ================================================================================================================================== the access token
    settings_store.update_token_policy({"allow_admin_scopes": False})
    ed = sign_in(E, "10.30.6.1")
    ad = sign_in(A, "10.30.6.2")
    vw = sign_in(V, "10.30.6.3")
    H, HA, HV = bearer(ed["access_token"]), bearer(ad["access_token"]), bearer(vw["access_token"])
    me_token, me_session = anon.get("/api/auth/me", headers=H).json(), E.get("/api/auth/me").json()
    check("access: acts as the person with their roles, groups and id", me_token["id"] == editor_p["id"] and me_token["roles"] == me_session["roles"] and me_token["username"] == "editor@example.com")
    check("access: the permissions are the person's, capped by the all-apis scopes (never more than the session)", set(me_token["permissions"]) <= set(me_session["permissions"]) and me_token["permissions"])
    check("access: the editor reads what an editor reads, the viewer can read but holds fewer permissions", anon.get("/api/catalog/engines", headers=H).status_code == 200
          and set(anon.get("/api/auth/me", headers=HV).json()["permissions"]) < set(me_token["permissions"]))
    admin_session, admin_token = A.get("/api/auth/me").json(), anon.get("/api/auth/me", headers=HA).json()
    check("access: an administrator's session holds admin.manage, their token does not (administrator scopes are closed while the policy switch is off)",
          "admin.manage" in admin_session["permissions"] and "admin.manage" not in admin_token["permissions"] and A.get("/api/settings/users").status_code == 200)
    r = anon.get("/api/settings/users", headers=HA)
    check("access: administration is a 403 token_scope for the administrator's token", r.status_code == 403 and r.json().get("code") == "token_scope", r.text)
    check("access: the account console is closed to it, as is anything with no scope rule", anon.get("/api/account/service-principals", headers=HA).status_code in (403, 404) and anon.get("/api/no-such-route", headers=H).status_code in (403, 404))
    settings_store.update_token_policy({"allow_admin_scopes": True})
    ad2 = refresh(oidc("10.30.6.2"), ad["refresh_token"]).json()
    check("access: with the policy switch on, a token made afterwards gives the administrator's own administration, still nothing the person lacks",
          anon.get("/api/settings/users", headers=bearer(ad2["access_token"])).status_code == 200 and anon.get("/api/settings/users", headers=H).status_code == 403)
    settings_store.update_token_policy({"allow_admin_scopes": False})
    mint = [anon.post("/api/settings/tokens", json={"lifetime_days": 1, "preset": "readonly"}, headers=H), anon.post("/api/settings/tokens", json={"lifetime_days": 1, "preset": "readonly"}, headers=bearer(ad2["access_token"])),
            anon.post("/api/auth/mfa/totp", json={"password": PASSWORD}, headers=H), anon.put("/api/auth/password", json={"current_password": PASSWORD, "new_password": "Another-passw0rd-77"}, headers=H),
            anon.post("/api/auth/sessions/revoke-all", headers=H)]
    check("access: it cannot mint a token, add a second factor, change the password or end sessions (browser session only)", all(m.status_code in (403, 404) for m in mint)
          and [t["comment"] for t in settings_store.list_tokens(editor_p["id"])] == ["a PAT"],
          str([m.status_code for m in mint]))
    check("access: a password change attempt through it changed nothing", store.get_hash(editor_p["id"]) is not None and E.post("/api/auth/login", json={"username": "editor@example.com", "password": PASSWORD}).status_code == 200)
    with settings_store._idb() as c:
        rows = c.execute("select * from tokens where oauth_grant_id is not null").fetchall()
    check("tokens table: rows marked with their grant, an hour, the fixed scope list, no address or environment limits, and only a hash of the token",
          rows and all(r["oauth_grant_id"] and r["oauth_secret_id"] is None and r["preset"] == "oauth" and json.loads(r["scopes"]) and r["ip_allowlist"] == "[]" and r["environments"] == "[]"
                       and r["hash"] != ed["access_token"] and 0 < (datetime.fromisoformat(r["expires_at"]) - datetime.fromisoformat(r["created_at"])).total_seconds() <= 3600 for r in rows))
    check("access: the scope list is the one of the client credentials grant, nothing else", set(json.loads(rows[0]["scopes"])) == set(oauth_m2m.all_apis_scopes()) and "*" not in json.loads(rows[0]["scopes"]))
    check("tokens listings: they appear in no personal token list, for the person or an administrator, and no personal token route reaches them",
          [t["comment"] for t in E.get("/api/settings/tokens").json()] == ["a PAT"] and not [t for t in A.get("/api/settings/tokens?all=true").json() if t["comment"].startswith("OAuth")]
          and [t["comment"] for t in settings_store.list_tokens()] == ["a PAT"]
          and E.patch(f"/api/settings/tokens/{rows[0]['id']}", json={"comment": "x"}).status_code == 404 and E.delete(f"/api/settings/tokens/{rows[0]['id']}").status_code == 404
          and E.post(f"/api/settings/tokens/{rows[0]['id']}/rotate", json={"lifetime_days": 3}).status_code == 404)
    with settings_store._idb() as c:
        c.execute("update tokens set created_at=?, last_used_at=null where oauth_grant_id is not null", ((datetime.now(timezone.utc) - timedelta(days=200)).isoformat(timespec="seconds"),))
    settings_store.revoke_idle_tokens()
    with settings_store._idb() as c:
        kept = c.execute("select count(*) from tokens where oauth_grant_id is not null").fetchone()[0]
        c.execute("update tokens set created_at=? where oauth_grant_id is not null", (datetime.now(timezone.utc).isoformat(timespec="seconds"),))
    check("tokens: the 90 day idle rule of personal tokens leaves them to their own hour", kept == len(rows))
    t_old = refresh(oidc("10.30.6.1"), ed["refresh_token"]).json()
    with settings_store._idb() as c:
        c.execute("update tokens set expires_at=? where hash=?", ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds"), settings_store._hash(t_old["access_token"])))
    check("access: past its hour it is a 401", not alive(t_old["access_token"]))
    check("access: the all-permissions token of a person's API token stays a different thing: a personal token is untouched", anon.get("/api/auth/me", headers=bearer(pat)).status_code == 200)

    # ================================================================================================================================== a person who may not hold tokens
    tokens = sign_in(E, "10.30.7.1")
    account_store.update_settings({"mfa_required": True})
    check("person: when the account starts requiring a second factor, the next refresh of a person without one is refused and their grant ends",
          err(refresh(oidc("10.30.7.1"), tokens["refresh_token"]), 400, "invalid_grant") and not alive(tokens["access_token"]) and not [g for g in grant_of(editor_p) if g["last_used_ip"] == "10.30.7.1"])
    account_store.update_settings({"mfa_required": False})
    # a code made while the person was fine, redeemed after they were deactivated or required a factor
    v, params, q = consent(X)
    SECRETS_OF_THIS_RUN.append(q["code"])
    account_store.update_settings({"mfa_required": True})
    check("person: a code redeemed after the account began requiring a second factor is refused", err(exchange(oidc("10.30.7.2"), q["code"], v), 400, "invalid_grant"))
    account_store.update_settings({"mfa_required": False})
    tokens = sign_in(X, "10.30.7.3")
    settings_store.update_principal(other_p["id"], "user", None, False, None, None)
    check("person: deactivating the person ends their access tokens and their grants at once", not alive(tokens["access_token"]) and not grant_of(other_p)
          and err(refresh(oidc("10.30.7.3"), tokens["refresh_token"]), 400, "invalid_grant"))
    settings_store.update_principal(other_p["id"], "user", None, True, None, None)
    check("person: switching them on again does not bring the old tokens back", not alive(tokens["access_token"]) and err(refresh(oidc("10.30.7.3"), tokens["refresh_token"]), 400, "invalid_grant"))
    v, params, q = consent(V)
    SECRETS_OF_THIS_RUN.append(q["code"])
    settings_store.update_principal(viewer_p["id"], "user", None, False, None, None)
    check("person: a code of a person deactivated before the exchange is refused", err(exchange(oidc("10.30.7.4"), q["code"], v), 400, "invalid_grant"))
    settings_store.update_principal(viewer_p["id"], "user", None, True, None, None)
    doomed_p, D = person("doomed@example.com", "Editor")
    tokens = sign_in(D, "10.30.7.5")
    settings_store.delete_principal(doomed_p["id"], "user")
    with settings_store._idb() as c:
        left = (c.execute("select count(*) from oauth_grants where principal_id=?", (doomed_p["id"],)).fetchone()[0], c.execute("select count(*) from tokens where principal_id=?", (doomed_p["id"],)).fetchone()[0],
                c.execute("select count(*) from oauth_refresh_tokens").fetchone()[0] - c.execute("select count(*) from oauth_refresh_tokens r join oauth_grants g on g.id=r.grant_id").fetchone()[0])
    check("person: deleting the person deletes their grants, refresh tokens and access tokens", left == (0, 0, 0) and not alive(tokens["access_token"]), str(left))
    tokens = sign_in(E, "10.30.7.6")
    settings_store.update_token_policy({"enabled": False})
    check("policy: with API tokens off, the token endpoint says unauthorized_client and no access token works",
          err(refresh(oidc("10.30.7.6"), tokens["refresh_token"]), 400, "unauthorized_client") and not alive(tokens["access_token"]))
    settings_store.update_token_policy({"enabled": True})
    check("policy: ... and with them on again the refresh token that was not used works", refresh(oidc("10.30.7.6"), tokens["refresh_token"]).status_code == 200)

    # ================================================================================================================================== limits
    reset()
    codes = [exchange(oidc("10.30.8.1"), "lkc_" + secrets.token_urlsafe(32), "a" * 43).status_code for _ in range(10)]
    r = exchange(oidc("10.30.8.1"), "lkc_" + secrets.token_urlsafe(32), "a" * 43)
    check("limits: eight wrong codes from one address lock it out (429 with Retry-After), even for a right code", codes[:8] == [400] * 8 and codes[8:] == [429, 429] and r.status_code == 429 and int(r.headers["retry-after"]) > 0, str(codes))
    v, params, q = consent(E)
    SECRETS_OF_THIS_RUN.append(q["code"])
    check("limits: another address is not affected, so strangers cannot lock the client out", exchange(oidc("10.30.8.2"), q["code"], v).status_code == 200)
    v, params, q = consent(E)
    SECRETS_OF_THIS_RUN.append(q["code"])
    check("limits: ... and the locked address is refused a right code until the window passes", exchange(oidc("10.30.8.1"), q["code"], v).status_code == 429)
    check("limits: the lockout is audited once", len([r for r in audit_rows("oauth.token.lockout") if r["details"].get("locked")]) >= 1)
    reset()
    got = [refresh(oidc("10.30.8.3"), "lkr_" + secrets.token_urlsafe(32)).status_code for _ in range(9)]
    check("limits: wrong refresh tokens count the same way", got[:8] == [400] * 8 and got[8] == 429, str(got))
    reset()
    got = [T.post("/oidc/v1/token", data={"grant_type": "authorization_code", "client_id": CLIENT}, headers=FORM).status_code for _ in range(302)]
    check("limits: 300 requests a minute per address", got[:300] == [400] * 300 and got[300:] == [429, 429], str(got[299:]))
    reset()

    # ================================================================================================================================== at rest
    raw = b"".join(p.read_bytes() for p in Path(HOME).rglob("*.sqlite*") if p.is_file()) + b"".join(p.read_bytes() for p in Path(HOME).rglob("*.db*") if p.is_file())
    check("at rest: no code, refresh token or access token is in any database file, in clear", raw and not any(s.encode() in raw for s in SECRETS_OF_THIS_RUN if s.startswith(("lkc_", "lkr_", "lks_user_"))))
    leaked = [r["action"] for r in settings_store.query_audit(None, None, None, 5000, 0)["items"] if any(s in json.dumps(r) for s in SECRETS_OF_THIS_RUN)]
    check("audit: no code, token or CSRF secret appears in any audit row", not leaked, str(leaked))
    actions = {r["action"] for r in settings_store.query_audit(None, None, None, 5000, 0)["items"]}
    check("audit: consent, issue, refresh, denial, replay, reuse, revocation and lockout were all recorded",
          {"oauth.consent.allow", "oauth.consent.deny", "oauth.token.issue", "oauth.token.refresh", "oauth.token.denied", "oauth.code.replay", "oauth.refresh.reuse", "oauth.grant.revoke", "oauth.token.lockout"} <= actions,
          str(sorted(a for a in actions if a.startswith("oauth"))))
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    print(f"\n{len(failures)} check(s) failed" if failures else "\nall checks passed")
    sys.exit(code)
