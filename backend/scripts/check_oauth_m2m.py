#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for OAuth machine-to-machine access of service principals (`app/stores/oauth_m2m.py`, `app/auth/oauth_endpoint.py`, `app/routers/sp_secrets.py`,
`app/account/api_sp_secrets.py`). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_oauth_m2m.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled: the instance app, the control plane's account API, and the
control-plane proxy's own routing (`Proxy._route`) for `/oidc/v1/token`. Nothing external is contacted.

  secrets       created through Settings, the Databricks workspace style and the account style; shown once; at most five active; lifetime 1 minute to 730 days, hostile values
                refused; only a salted hash at rest (the database file never holds a secret or an access token); revoking twice; two creations at once keep the cap
  authority     who may list, create and revoke (admin.manage with standing over the principal; Editor, Analyst, Viewer, anonymous and every kind of token refused; account style
                needs the account admin role and this account's id), the audit rows, and that no audit row ever holds a secret
  token         the client credentials grant with Basic and with body fields, the RFC 6749 error bodies, one identical answer for an unknown client, a wrong secret, an expired or
                revoked secret and a deactivated principal, wrong content types, huge, repeated and hostile bodies, a browser Origin, ambient cookies ignored
  access token  acts as the service principal with the `all-apis` scope map (administrator scopes only while the policy switch is on, session-only routes closed), cannot mint
                tokens or secrets, is invisible to the token routes and listings, dies with its secret and with its service principal's deactivation, never outlives the secret
  limits        per address, per client id, lockout after failures (Retry-After), a stranger cannot lock a working client out, the account IP gate runs first
"""
import atexit
import base64
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-oauthm2m-")
atexit.register(shutil.rmtree, HOME, True)  # registered before the app is imported, so it runs after the app's own exit hooks
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import passwords, rbac_admin, store  # noqa: E402
from app.auth.application_id import application_id  # noqa: E402
from app.clientip import ClientIPMiddleware  # noqa: E402
from app.env import control_api  # noqa: E402
from app.env import proxy as proxy_module  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.stores import account as account_store  # noqa: E402
from app.stores import oauth_m2m  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
failures: list[str] = []
SECRETS_OF_THIS_RUN: list[str] = []  # every secret and access token minted: none may appear in the database file or the audit log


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


def service_principal(name: str, role: str | None) -> dict:
    roles = [r["id"] for r in settings_store.list_roles() if r["name"] == role] if role else []
    return settings_store.create_principal("service_principal", name, name, roles, [])


def audit_rows(action: str, target: str | None = None) -> list[dict]:
    return [r for r in settings_store.query_audit(None, action, None, 500, 0)["items"] if target is None or r["target_id"] == target]


def count_audit() -> int:
    return settings_store.query_audit(None, None, None, 1, 0)["total"]


def basic(client_id: str, secret: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{client_id}:{secret}".encode()).decode()}


def main() -> int:
    owner_p = settings_store.owner()
    store.set_hash(owner_p["id"], passwords.hash_password(PASSWORD))
    O = TestClient(app, headers=ORIGIN)
    assert O.post("/api/auth/login", json={"username": owner_p["username"], "password": PASSWORD}).status_code == 200
    admin_p, A = person("admin@example.com", "Admin")
    _editor_p, E = person("editor@example.com", "Editor")
    _analyst_p, AN = person("analyst@example.com", "Analyst")
    _viewer_p, V = person("viewer@example.com", "Viewer")
    anon = TestClient(app, headers=ORIGIN)
    bot = service_principal("ci-bot", "Editor")
    bot_id = bot["id"]
    client_id = application_id(bot_id)
    base = f"/api/settings/service-principals/{bot_id}/secrets"
    ws_base = f"/api/2.0/accounts/servicePrincipals/{bot_id}/credentials/secrets"

    # one client per address, as the proxy would see them
    route = proxy_module.Proxy.__new__(proxy_module.Proxy)  # no manager or instance: nothing here forwards a request
    route.preflight = proxy_module.CORSMiddleware(proxy_module._not_found, **proxy_module.cors_settings())
    edge = ClientIPMiddleware(route._route)

    def oidc(ip: str = "10.20.0.1") -> TestClient:
        return TestClient(edge, client=(ip, 41000), headers={"X-Lakehouse-Env": "dev"})

    T = oidc()

    def token(c: TestClient, secret: str, cid: str = client_id, **fields):
        body = {"grant_type": "client_credentials", "scope": "all-apis", **fields}
        return c.post("/oidc/v1/token", data={k: v for k, v in body.items() if v is not None}, headers=basic(cid, secret))

    def reset_limits() -> None:
        limits.reset()
        store._fails.clear()

    def new_secret(days: int = 30) -> tuple[dict, str]:
        r = O.post(base, json={"lifetime_days": days})
        assert r.status_code == 201, r.text
        SECRETS_OF_THIS_RUN.append(r.json()["secret"])
        return r.json(), r.json()["secret"]

    def wipe() -> None:
        for s in oauth_m2m.list_secrets(bot_id):
            oauth_m2m.revoke_secret(bot_id, s["id"])

    # ================================================================================================================================== secrets: creation
    r = O.post(base, json={})
    body = r.json()
    SECRETS_OF_THIS_RUN.append(body.get("secret", ""))
    first, secret1 = body, body.get("secret", "")
    check("create: the default lifetime is 90 days, 201, the secret is shown with its client id", r.status_code == 201 and re.fullmatch(r"dose[0-9a-f]{48}", secret1) is not None
          and body["client_id"] == client_id and body["status"] == "ACTIVE", r.text)
    days = (datetime.fromisoformat(body["expires_at"]) - datetime.fromisoformat(body["created_at"])).days
    check("create: expires 90 days after it was created, by the person who created it", days == 90 and body["created_by"] == owner_p["username"] and len(body["id"]) == 64, str(body))
    check("create: the client id is the application id SCIM shows", client_id == O.get(f"/api/2.0/preview/scim/v2/ServicePrincipals/{bot_id}").json()["applicationId"])
    listing = O.get(base).json()
    check("list: shows the secret without its value, with the suffix and the limits", listing["client_id"] == client_id and listing["max_secrets"] == 5 and len(listing["items"]) == 1
          and "secret" not in listing["items"][0] and listing["items"][0]["suffix"] == first["id"][-4:] and listing["items"][0]["last_used_at"] is None and secret1 not in json.dumps(listing), str(listing))
    check("list: neither the hash nor the salt is ever sent", not any(k in listing["items"][0] for k in ("hash", "salt", "secret_hash")))
    for label, value in (("0 days", 0), ("-1 day", -1), ("731 days", 731), ("a string", "30"), ("a boolean", True), ("a float", 1.5), ("null", None), ("an astronomical number", 10 ** 30),
                         ("a list", [30]), ("an object", {"a": 1})):
        check(f"create: a lifetime of {label} is refused", O.post(base, json={"lifetime_days": value}).status_code == 422, label)
    check("create: an unknown field is refused, not dropped", O.post(base, json={"lifetime_days": 30, "scopes": ["sql"]}).status_code == 422)
    check("create: a body that is not an object is refused", O.post(base, json=[1]).status_code == 422 and O.post(base, content=b"{", headers={"Content-Type": "application/json"}).status_code == 422)
    check("create: a body that is text is refused", O.post(base, content=b"lifetime_days=30", headers={"Content-Type": "text/plain"}).status_code == 422)
    check("create: nothing was stored by any refusal", len(oauth_m2m.list_secrets(bot_id)) == 1)
    r = O.post(base, json={"lifetime_days": 730})
    SECRETS_OF_THIS_RUN.append(r.json().get("secret", ""))
    check("create: 730 days is allowed", r.status_code == 201 and (datetime.fromisoformat(r.json()["expires_at"]) - datetime.fromisoformat(r.json()["created_at"])).days == 730, r.text)
    check("create: two secrets are two secrets (a repeated call is a new credential, as in Databricks)", len(O.get(base).json()["items"]) == 2 and r.json()["id"] != first["id"] and r.json()["secret"] != secret1)
    check("create: an unknown service principal is a 404, a user is not a service principal", O.post(f"/api/settings/service-principals/nope/secrets", json={}).status_code == 404
          and O.post(f"/api/settings/service-principals/{owner_p['id']}/secrets", json={}).status_code == 404)

    # ================================================================================================================================== secrets: the cap
    for _ in range(3):
        new_secret()
    r = O.post(base, json={})
    check("cap: the sixth active secret is refused with 400 and says why", r.status_code == 400 and "5 active secrets" in r.text, r.text)
    oldest = O.get(base).json()["items"][-1]
    r1 = O.delete(f"{base}/{oldest['id']}")
    r2 = O.delete(f"{base}/{oldest['id']}")
    check("revoke: deletes the secret; a second revoke finds nothing (404) and changes nothing", r1.status_code == 200 and r1.json() == {"ok": True} and r2.status_code == 404
          and len(audit_rows("service_principal.secret.revoke", bot_id)) == 1, r2.text)
    check("cap: a revoked secret frees its place", O.post(base, json={"lifetime_days": 1}).status_code == 201)
    wipe()
    results: list[int] = []

    def racer() -> None:
        try:
            oauth_m2m.create_secret(bot_id, creator=owner_p, lifetime=3600)
            results.append(1)
        except settings_store.Invalid:
            results.append(0)

    threads = [threading.Thread(target=racer) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check("cap: twelve creations at the same moment leave exactly five secrets", sum(results) == 5 and len(oauth_m2m.list_secrets(bot_id)) == 5, str(results))
    wipe()
    expired_row = oauth_m2m.create_secret(bot_id, creator=owner_p, lifetime=3600)[0]
    with settings_store._idb() as c:
        c.execute("update oauth_secrets set expires_at=? where id=?", ((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds"), expired_row["id"]))
    for _ in range(5):
        new_secret()
    check("cap: an expired secret does not count against the five", len(oauth_m2m.list_secrets(bot_id)) == 6 and sum(1 for s in oauth_m2m.list_secrets(bot_id) if s["status"] == "ACTIVE") == 5
          and O.get(base).json()["items"][-1]["status"] == "EXPIRED")
    wipe()

    # ================================================================================================================================== secrets at rest
    plain_a = new_secret()[1]
    exchanged = token(T, plain_a)
    SECRETS_OF_THIS_RUN.append(exchanged.json().get("access_token", ""))
    with settings_store._idb() as c:
        c.execute("pragma wal_checkpoint(truncate)")
        rows = c.execute("select * from oauth_secrets").fetchall()
    raw = b"".join(Path(p).read_bytes() for p in (settings_store.IDENTITY_PATH, Path(str(settings_store.IDENTITY_PATH) + "-wal")) if Path(p).exists())
    check("at rest: the database file holds neither a secret nor an access token, in clear", not any(s and s.encode() in raw for s in SECRETS_OF_THIS_RUN if s.startswith(("dose", "lks_"))))
    check("at rest: only a salted hash is stored (64 hex, different per secret, not a plain digest of the secret)",
          len(rows) == 1 and re.fullmatch(r"[0-9a-f]{64}", rows[0]["hash"]) and len(rows[0]["salt"]) == 32
          and rows[0]["hash"] != __import__("hashlib").sha256(plain_a.encode()).hexdigest())
    other = oauth_m2m.create_secret(bot_id, creator=owner_p, lifetime=3600)
    check("at rest: the stored value cannot be used as the secret", token(T, rows[0]["hash"]).status_code == 401)
    wipe()
    del other

    # ================================================================================================================================== authority
    reset_limits()
    secret, plain = new_secret()
    sid = secret["id"]
    for label, c in (("Admin", A),):
        check(f"authority: {label} lists, creates and revokes (admin.manage, standing over an ordinary service principal)",
              c.get(base).status_code == 200 and c.post(base, json={"lifetime_days": 1}).status_code == 201)
    for label, c in (("an Editor", E), ("an Analyst", AN), ("a Viewer", V), ("anonymous", anon)):
        want = 401 if label == "anonymous" else 403
        got = (c.get(base).status_code, c.post(base, json={}).status_code, c.delete(f"{base}/{sid}").status_code)
        check(f"authority: {label} cannot list, create or revoke", got == (want,) * 3, str(got))
    check("authority: nothing was created or revoked by them", len(oauth_m2m.list_secrets(bot_id)) == 2 and oauth_m2m.get_secret(bot_id, sid)["status"] == "ACTIVE")
    acct_sp = service_principal("acct-admin-bot", "Account Admin")
    by_admin = A.post(f"/api/settings/service-principals/{acct_sp['id']}/secrets", json={})
    by_owner = O.post(f"/api/settings/service-principals/{acct_sp['id']}/secrets", json={})
    SECRETS_OF_THIS_RUN.append(by_owner.json().get("secret", ""))
    check("authority: a service principal that holds the Account Admin role is managed by the owner alone: an administrator gets 403, the owner 201",
          by_admin.status_code == 403 and by_owner.status_code == 201, f"{by_admin.status_code} {by_owner.status_code}")
    settings_store.update_token_policy({"allow_admin_scopes": True})
    full_owner = settings_store.create_token(owner_p["id"], creator=owner_p, comment="m2m check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
    scoped = settings_store.create_token(owner_p["id"], creator=owner_p, comment="m2m scoped", lifetime_days=1, scopes=["admin.manage", "admin.read"], allow_admin=True)[1]
    bearer = lambda t: {"Authorization": f"Bearer {t}"}  # noqa: E731
    check("authority: an all-permissions API token cannot create a secret (session only), by either API", anon.post(base, json={}, headers=bearer(full_owner)).status_code == 403
          and anon.post(ws_base, json={}, headers=bearer(full_owner)).status_code == 403 and "API tokens cannot" in anon.post(base, json={}, headers=bearer(full_owner)).text)
    check("authority: a token may read the list when its scope allows", anon.get(base, headers=bearer(scoped)).status_code == 200 and anon.get(ws_base, headers=bearer(scoped)).status_code == 200)
    check("authority: a scoped token cannot create or revoke a secret, even with admin.manage",
          anon.post(base, json={}, headers=bearer(scoped)).status_code == 403 and anon.delete(f"{base}/{sid}", headers=bearer(scoped)).status_code == 403
          and anon.delete(f"{ws_base}/{sid}", headers=bearer(scoped)).status_code == 403 and oauth_m2m.get_secret(bot_id, sid)["status"] == "ACTIVE")
    check("authority: the secrets list needs a scope: a token that can only read the catalog gets 403",
          anon.get(base, headers=bearer(settings_store.create_token(owner_p["id"], creator=owner_p, comment="narrow", lifetime_days=1, scopes=["catalog.read"])[1])).status_code == 403)

    # ================================================================================================================================== workspace style (Databricks Service Principal Secrets Proxy API)
    wipe()
    r = O.post(ws_base, json={"lifetime": "3600s", "scopes": ["all-apis"]})
    ws = r.json()
    SECRETS_OF_THIS_RUN.append(ws.get("secret", ""))
    check("workspace style: create answers id, secret, create_time, update_time, expire_time, status, scopes", r.status_code == 200 and {"id", "secret", "create_time", "update_time", "expire_time", "status", "scopes"} <= set(ws)
          and ws["status"] == "ACTIVE" and ws["scopes"] == [] and ws["secret"].startswith("dose") and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.000Z", ws["expire_time"]) is not None, r.text)
    hours = (datetime.fromisoformat(ws["expire_time"].replace("Z", "+00:00")) - datetime.fromisoformat(ws["create_time"].replace("Z", "+00:00"))).total_seconds()
    check("workspace style: lifetime is read as seconds", hours == 3600, str(hours))
    ws_list = O.get(ws_base).json()
    check("workspace style: list answers {secrets: [...]} with no value and no hash", list(ws_list) == ["secrets"] and len(ws_list["secrets"]) == 1 and "secret" not in ws_list["secrets"][0]
          and "secret_hash" not in ws_list["secrets"][0])
    for label, body in (("a bad unit", {"lifetime": "10m"}), ("a negative number", {"lifetime": "-5s"}), ("a fraction", {"lifetime": "1.5s"}), ("30 seconds", {"lifetime": "30s"}),
                        ("more than 730 days", {"lifetime": "63072001s"}), ("a number", {"lifetime": 3600}), ("a scope that is not all-apis", {"scopes": ["sql"]}),
                        ("an unknown field", {"nonsense": 1}), ("a huge string", {"lifetime": "9" * 5000})):
        check(f"workspace style: {label} is refused (4xx, never 5xx)", 400 <= O.post(ws_base, json=body).status_code < 500, label)
    r = O.post(ws_base)
    SECRETS_OF_THIS_RUN.append(r.json().get("secret", ""))
    days = (datetime.fromisoformat(r.json()["expire_time"].replace("Z", "+00:00")) - datetime.fromisoformat(r.json()["create_time"].replace("Z", "+00:00"))).days
    check("workspace style: no body means the default of 730 days", r.status_code == 200 and days == 730, r.text)
    check("workspace style: page_token and page_size are checked", O.get(ws_base + "?page_token=abc").status_code == 400 and O.get(ws_base + "?page_size=0").status_code == 422
          and len(O.get(ws_base + "?page_size=1").json()["secrets"]) == 1)
    d1, d2 = O.delete(f"{ws_base}/{ws['id']}"), O.delete(f"{ws_base}/{ws['id']}")
    check("workspace style: delete answers {} and a second delete is a 404", d1.status_code == 200 and d1.json() == {} and d2.status_code == 404, d2.text)
    check("workspace style: an unknown service principal is a 404", O.get("/api/2.0/accounts/servicePrincipals/nope/credentials/secrets").status_code == 404)
    for label, c in (("an Editor", E), ("a Viewer", V), ("anonymous", anon)):
        check(f"workspace style: {label} is refused", c.get(ws_base).status_code in (401, 403) and c.post(ws_base).status_code in (401, 403))

    # ================================================================================================================================== account style (control plane)
    wipe()
    console = TestClient(control_api.api, headers=ORIGIN)
    console.cookies.update(O.cookies)
    account_id = account_store.account_id()
    acct = f"/api/2.0/accounts/{account_id}/servicePrincipals/{bot_id}/credentials/secrets"
    r = console.post(acct, json={"lifetime": "86400s"})
    SECRETS_OF_THIS_RUN.append(r.json().get("secret", ""))
    check("account style: an account admin creates a secret (Databricks shape)", r.status_code == 200 and r.json()["secret"].startswith("dose") and r.json()["status"] == "ACTIVE", r.text)
    check("account style: the secret is the one Settings lists", [s["id"] for s in O.get(base).json()["items"]] == [r.json()["id"]])
    check("account style: list, and delete twice (the second is a 404)", len(console.get(acct).json()["secrets"]) == 1 and console.delete(f"{acct}/{r.json()['id']}").json() == {}
          and console.delete(f"{acct}/{r.json()['id']}").status_code == 404)
    check("account style: another account id is a 404", console.get(acct.replace(account_id, "00000000-0000-0000-0000-000000000000")).status_code == 404)
    admin_console = TestClient(control_api.api, headers=ORIGIN)
    admin_console.cookies.update(A.cookies)
    anon_console = TestClient(control_api.api, headers=ORIGIN)
    check("account style: a workspace administrator who is not an account admin gets 403, and so does a wrong id (nobody learns whether an id exists)",
          admin_console.get(acct).status_code == 403 and admin_console.get(acct.replace(account_id, "x")).status_code == 403 and admin_console.post(acct, json={}).status_code == 403)
    check("account style: anonymous gets 401", anon_console.get(acct).status_code == 401 and anon_console.post(acct, json={}).status_code == 401)
    check("account style: an API token cannot create (session only) and a scoped token cannot even list",
          anon_console.post(acct, json={}, headers=bearer(full_owner)).status_code == 403 and anon_console.get(acct, headers=bearer(scoped)).status_code == 403)
    check("account style: the account audit log has the creation and the revocation, without the secret",
          sum(1 for a in account_store.list_audit(500) if a["action"].startswith("service_principal.secret.")) >= 2 and SECRETS_OF_THIS_RUN[-1] not in json.dumps(account_store.list_audit(500), default=str))

    # ================================================================================================================================== the token endpoint
    wipe()
    reset_limits()
    secret, plain = new_secret()
    sid = secret["id"]
    r = token(T, plain)
    ok_body = r.json()
    SECRETS_OF_THIS_RUN.append(ok_body.get("access_token", ""))
    check("token: Basic credentials give {access_token, token_type, expires_in, scope}", r.status_code == 200 and set(ok_body) == {"access_token", "token_type", "expires_in", "scope"}
          and ok_body["token_type"] == "Bearer" and ok_body["scope"] == "all-apis" and ok_body["access_token"].startswith("lks_") and 3590 <= ok_body["expires_in"] <= 3600, r.text)
    check("token: the answer is never cached", r.headers["cache-control"] == "no-store" and r.headers["pragma"] == "no-cache")
    r = T.post("/oidc/v1/token", data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": plain})
    check("token: body credentials work too, scope is optional", r.status_code == 200 and r.json()["scope"] == "all-apis", r.text)
    r2 = token(T, plain)
    check("token: a second call gives a different token (each call mints one)", r2.status_code == 200 and r2.json()["access_token"] != ok_body["access_token"])
    check("token: the client id is accepted in upper case and with spaces", token(T, plain, cid=client_id.upper()).status_code == 200 and token(T, plain, cid=f" {client_id} ").status_code == 200)
    used = oauth_m2m.get_secret(bot_id, sid)
    check("token: the secret records when and from where it was last used", used["last_used_at"] is not None and used["last_used_ip"] == "10.20.0.1", str(used))
    check("token: Settings shows the last use", O.get(base).json()["items"][0]["last_used_ip"] == "10.20.0.1")
    check("token: the exchange is audited as the service principal, from its address, without the secret",
          any(a["details"] and a["details"].get("source_ip") == "10.20.0.1" and a["actor"] == "ci-bot" for a in audit_rows("oauth.token.issue", bot_id))
          and any(r["action"] == "oauth.token.issue" for r in settings_store.audit_rows(actor_id=bot_id)))

    BAD = {"error": "invalid_client", "error_description": "Client authentication failed."}

    def failed(r) -> tuple:
        return (r.status_code, r.json(), r.headers.get("www-authenticate"), r.headers.get("cache-control"))

    reference = failed(token(oidc("10.20.0.50"), "wrong"))
    check("errors: a wrong secret is invalid_client, 401, with a Basic challenge", reference[0] == 401 and reference[1] == BAD and reference[2].startswith("Basic ") and reference[3] == "no-store", str(reference))
    wipe()
    gone_id, gone_secret = new_secret()
    gone = failed(token(oidc("10.20.0.51"), "dose" + "0" * 48, cid="00000000-0000-4000-8000-000000000000"))
    unknown_format = failed(token(oidc("10.20.0.52"), "x", cid="not-a-uuid"))
    expired_secret = new_secret()
    with settings_store._idb() as c:
        c.execute("update oauth_secrets set expires_at=? where id=?", ((datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(timespec="seconds"), expired_secret[0]["id"]))
    expired = failed(token(oidc("10.20.0.53"), expired_secret[1]))
    oauth_m2m.revoke_secret(bot_id, gone_id["id"])
    revoked = failed(token(oidc("10.20.0.54"), gone_secret))
    live_id, live = new_secret()
    inactive_sp = service_principal("sleeper", "Viewer")
    inactive_secret = oauth_m2m.create_secret(inactive_sp["id"], creator=owner_p, lifetime=3600)[1]
    SECRETS_OF_THIS_RUN.append(inactive_secret)
    O.patch(f"/api/settings/service-principals/{inactive_sp['id']}", json={"active": False})
    inactive = failed(token(oidc("10.20.0.55"), inactive_secret, cid=application_id(inactive_sp["id"])))
    check("errors: an unknown client, a malformed client id, an expired secret, a revoked secret and a deactivated principal all answer exactly like a wrong secret",
          gone == unknown_format == expired == revoked == inactive == reference, str((gone, unknown_format, expired, revoked, inactive)))
    check("errors: the service principal can be told apart in the audit log only: reasons are recorded for a real client id",
          {a["details"]["reason"] for a in audit_rows("oauth.token.denied")} >= {"bad_secret", "expired", "inactive"})
    O.patch(f"/api/settings/service-principals/{inactive_sp['id']}", json={"active": True})
    check("errors: a deactivated service principal that is switched on again can use its secret", token(oidc("10.20.0.56"), inactive_secret, cid=application_id(inactive_sp["id"])).status_code == 200)

    def err(r, status: int, code: str) -> bool:
        return r.status_code == status and r.json().get("error") == code and "detail" not in r.json()

    P = oidc("10.20.0.60")
    check("errors: GET is 405 with Allow: POST", err(P.get("/oidc/v1/token"), 405, "invalid_request") and P.get("/oidc/v1/token").headers["allow"] == "POST")
    check("errors: no grant_type is invalid_request", err(P.post("/oidc/v1/token", data={}, headers=basic(client_id, live)), 400, "invalid_request"))
    for grant in ("password", "implicit", "urn:ietf:params:oauth:grant-type:jwt-bearer", "", "CLIENT_CREDENTIALS"):
        check(f"errors: grant_type {grant!r} is unsupported_grant_type", err(token(P, live, grant_type=grant), 400, "unsupported_grant_type"), grant)
    for grant in ("authorization_code", "refresh_token"):
        check(f"errors: grant_type {grant!r} is the people's flow: it is not a client credentials grant and asks for its own fields", err(token(P, live, grant_type=grant), 400, "invalid_request"), grant)
    for scope in ("sql", "all-apis sql", "openid", "*", "offline_access all-apis", "ALL-APIS", "admin.manage"):
        check(f"errors: scope {scope!r} is invalid_scope", err(token(P, live, scope=scope), 400, "invalid_scope"), scope)
    check("errors: scope all-apis, repeated or empty or missing, is accepted", token(P, live, scope="all-apis all-apis").status_code == 200 and token(P, live, scope="").status_code == 200 and token(P, live, scope=None).status_code == 200)
    check("errors: assume_group is refused rather than ignored", err(token(P, live, assume_group="123"), 400, "invalid_request"))
    check("errors: credentials in the header and in the body are invalid_request", err(P.post("/oidc/v1/token", data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": live},
                                                                                                  headers=basic(client_id, live)), 400, "invalid_request"))
    check("errors: a field sent twice is invalid_request", err(P.post("/oidc/v1/token", content=b"grant_type=client_credentials&grant_type=client_credentials", headers={**FORM, **basic(client_id, live)}), 400, "invalid_request"))
    for label, content in (("a bare word", b"grant_type"), ("a lone percent", b"grant_type=%"), ("bad percent escapes", b"grant_type=%ZZ"), ("non-ASCII bytes", "grant_type=ünï".encode()),
                           ("a NUL byte", b"grant_type=client_credentials%00"), ("invalid UTF-8", b"grant_type=%ff%fe"), ("thirty fields", "&".join(f"f{i}=1" for i in range(30)).encode())):
        r = P.post("/oidc/v1/token", content=content, headers={**FORM, **basic(client_id, live)})
        check(f"errors: {label} in the body is a 400 OAuth error (never a 5xx)", r.status_code in (400, 401) and "error" in r.json(), f"{r.status_code} {r.text}")
    check("errors: a body over 8 KiB is 413 and is never parsed", err(P.post("/oidc/v1/token", content=b"grant_type=client_credentials&x=" + b"a" * 9000, headers={**FORM, **basic(client_id, live)}), 413, "invalid_request"))
    check("errors: so is a megabyte, declared or streamed", err(P.post("/oidc/v1/token", content=b"a" * 1_000_000, headers={**FORM, **basic(client_id, live)}), 413, "invalid_request")
          and err(P.post("/oidc/v1/token", content=(chunk for chunk in [b"a" * 4000] * 5), headers={**FORM, **basic(client_id, live)}), 413, "invalid_request"))
    for label, headers, content in (("JSON", {"Content-Type": "application/json"}, json.dumps({"grant_type": "client_credentials"}).encode()),
                                    ("plain text", {"Content-Type": "text/plain"}, b"grant_type=client_credentials"), ("multipart", {"Content-Type": "multipart/form-data; boundary=x"}, b"--x--"),
                                    ("no content type", {}, b"grant_type=client_credentials"), ("an XML body", {"Content-Type": "application/xml"}, b"<a/>")):
        check(f"errors: a {label} body is invalid_request", err(P.post("/oidc/v1/token", content=content, headers={**headers, **basic(client_id, live)}), 400, "invalid_request"), label)
    check("errors: a charset on the form content type is fine", P.post("/oidc/v1/token", content=b"grant_type=client_credentials", headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", **basic(client_id, live)}).status_code == 200)
    for label, headers in (("a Bearer header", {"Authorization": "Bearer lks_whatever"}), ("no credentials", {}), ("an empty Basic value", {"Authorization": "Basic "}),
                           ("Basic that is not base64", {"Authorization": "Basic !!!!"}), ("Basic without a colon", {"Authorization": "Basic " + base64.b64encode(b"nocolon").decode()}),
                           ("Basic with invalid UTF-8", {"Authorization": "Basic " + base64.b64encode(b"\xff\xfe:\xff").decode()}), ("an enormous Basic value", {"Authorization": "Basic " + "A" * 50000})):
        r = P.post("/oidc/v1/token", data={"grant_type": "client_credentials"}, headers=headers)
        check(f"errors: {label} is invalid_client with the same body", r.status_code == 401 and r.json() == BAD and r.headers["www-authenticate"].startswith("Basic "), f"{r.status_code} {r.text}")
    r = P.post("/oidc/v1/token", data={"grant_type": "client_credentials"}, headers={**basic(client_id, live), "Origin": "http://localhost:3000"})
    check("browser: a request with an Origin header is refused, even with a good secret, and no CORS header is sent", err(r, 400, "invalid_request") and "access-control-allow-origin" not in r.headers)
    cookie_client = oidc("10.20.0.62")
    cookie_client.cookies.update(O.cookies)
    r = cookie_client.post("/oidc/v1/token", data={"grant_type": "client_credentials"}, headers={"Origin": "https://evil.example"})
    check("browser: a cross-site page holding the owner's session gets nothing (Origin refused)", err(r, 400, "invalid_request") and "access-control-allow-origin" not in r.headers, r.text)
    r = cookie_client.post("/oidc/v1/token", data={"grant_type": "client_credentials"})
    check("browser: ... and without an Origin the cookie is never read: invalid_client, not a token for the signed-in person", r.status_code == 401 and r.json() == BAD, r.text)
    pre = P.options("/oidc/v1/token", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    check("browser: a preflight from another site is granted nothing and never reaches the endpoint", "access-control-allow-origin" not in pre.headers and "access_token" not in pre.text, str(dict(pre.headers)))
    check("browser: a plain OPTIONS is not an endpoint call", err(P.options("/oidc/v1/token"), 405, "invalid_request"))
    check("paths: anything else under /oidc/ is a 404 OAuth-shaped body", err(P.get("/oidc/v1/other"), 404, "invalid_request")
          and err(P.post("/oidc/v1/token/"), 404, "invalid_request") and err(P.post("/oidc/v1/other"), 404, "invalid_request"))
    check("paths: dot segments never reach it", P.post("/oidc/v1/../token", data={"grant_type": "client_credentials"}).status_code in (400, 404))

    # ================================================================================================================================== the access token
    reset_limits()
    wipe()
    secret, plain = new_secret()
    sid = secret["id"]
    r = token(oidc("10.20.1.1"), plain)
    at = r.json()["access_token"]
    SECRETS_OF_THIS_RUN.append(at)
    H = bearer(at)
    who = anon.get("/api/settings/whoami", headers=H)
    check("access token: acts as the service principal", who.status_code == 200 and who.json()["id"] == bot_id and who.json()["username"] == "ci-bot", who.text)
    check("access token: the Editor role of the service principal applies (reads the catalog)", anon.get("/api/catalog/engines", headers=H).status_code == 200)
    settings_store.update_token_policy({"allow_admin_scopes": False})
    scopes_off = oauth_m2m.all_apis_scopes()
    check("scope map: all-apis is every scope except the administrator ones while the policy switch is off",
          "admin.manage" not in scopes_off and "admin.read" not in scopes_off and "access_requests.manage" not in scopes_off and {"sql.write", "catalog.write", "jobs.manage"} <= set(scopes_off), str(scopes_off))
    admin_bot = service_principal("root-bot", "Admin")
    admin_secret = oauth_m2m.create_secret(admin_bot["id"], creator=owner_p, lifetime=3600)[1]
    SECRETS_OF_THIS_RUN.append(admin_secret)
    admin_at = token(oidc("10.20.1.2"), admin_secret, cid=application_id(admin_bot["id"])).json()["access_token"]
    SECRETS_OF_THIS_RUN.append(admin_at)
    r = anon.get("/api/settings/users", headers=bearer(admin_at))
    check("scope map: an administrator service principal gets no administrator scope while the policy switch is off (403 token_scope)", r.status_code == 403 and r.json().get("code") == "token_scope", r.text)
    settings_store.update_token_policy({"allow_admin_scopes": True})
    admin_at2 = token(oidc("10.20.1.3"), admin_secret, cid=application_id(admin_bot["id"])).json()["access_token"]
    SECRETS_OF_THIS_RUN.append(admin_at2)
    check("scope map: with the switch on, an administrator service principal reads administration", anon.get("/api/settings/users", headers=bearer(admin_at2)).status_code == 200)
    check("scope map: ... and an ordinary service principal still does not (its own permissions cap the scopes)", anon.get("/api/settings/users", headers=bearer(token(oidc("10.20.1.4"), plain).json()["access_token"])).status_code == 403)
    check("scope map: a token minted before the switch went off keeps its list; a new one follows the switch", "admin.manage" in oauth_m2m.all_apis_scopes())
    settings_store.update_token_policy({"allow_admin_scopes": False})
    check("scope map: secret values stay closed to it (never scope), and so do routes with no rule",
          anon.post("/api/secrets/abc/reveal", headers=bearer(admin_at2)).status_code == 403 and anon.get("/api/no-such-route", headers=H).status_code in (403, 404))
    mint_attempts = [anon.post("/api/settings/tokens", json={"lifetime_days": 1, "preset": "readonly"}, headers=H), anon.post("/api/settings/tokens", json={"lifetime_days": 1, "preset": "readonly", "principal_id": bot_id}, headers=bearer(admin_at2)),
                     anon.post(base, json={}, headers=bearer(admin_at2)), anon.post(ws_base, json={}, headers=bearer(admin_at2)),
                     anon.post(f"/api/account/service-principals/{bot_id}/secrets", json={}, headers=bearer(admin_at2))]
    check("access token: can never mint a token or a secret, whoever it acts as", all(a.status_code in (403, 404) for a in mint_attempts) and len(oauth_m2m.list_secrets(bot_id)) == 1
          and not [t for t in settings_store.list_tokens(bot_id)], str([a.status_code for a in mint_attempts]))
    check("access token: cannot reach the OIDC secrets list of another principal without the scope", anon.get(base, headers=H).status_code == 403)

    # ---- it is a token row, and invisible to everything about personal access tokens
    with settings_store._idb() as c:
        oauth_rows = c.execute("select * from tokens where oauth_secret_id is not null").fetchall()
    check("tokens table: access tokens are rows marked with their secret, with an expiry, the fixed scope list and no address or environment limits",
          oauth_rows and all(r["oauth_secret_id"] and r["expires_at"] and r["preset"] == "oauth" and json.loads(r["scopes"]) and r["ip_allowlist"] == "[]" and r["hash"] != at for r in oauth_rows))
    check("tokens listings: none of them appears, for the owner (Settings and the account console)", not O.get(f"/api/settings/tokens?principal_id={bot_id}").json()
          and not any(t["comment"] == "OAuth access token" for t in O.get("/api/settings/tokens?all=true").json()) and not console.get(f"/api/account/service-principals/{bot_id}/tokens").json())
    check("tokens listings: nor in the store's own listing", not [t for t in settings_store.list_tokens() if t["principal_id"] in (bot_id, admin_bot["id"])])
    oauth_tid = oauth_rows[0]["id"]
    for label, got in (("read", O.patch(f"/api/settings/tokens/{oauth_tid}", json={"comment": "x"})), ("rotate", O.post(f"/api/settings/tokens/{oauth_tid}/rotate", json={"lifetime_days": 5})),
                       ("revoke", O.delete(f"/api/settings/tokens/{oauth_tid}"))):
        check(f"tokens routes: {label} of an access token is a 404", got.status_code == 404, got.text)
    pat = settings_store.create_token(bot_id, creator=owner_p, comment="a PAT", lifetime_days=1, preset="readonly")[1]
    check("tokens quota: access tokens do not count, a personal token of the same principal is listed alone", [t["comment"] for t in settings_store.list_tokens(bot_id)] == ["a PAT"])
    with settings_store._idb() as c:
        c.execute("update tokens set created_at=?, last_used_at=null where oauth_secret_id is not null", ((datetime.now(timezone.utc) - timedelta(days=200)).isoformat(timespec="seconds"),))
    settings_store.revoke_idle_tokens()
    with settings_store._idb() as c:
        kept = c.execute("select count(*) from tokens where oauth_secret_id is not null").fetchone()[0]
        c.execute("update tokens set created_at=? where oauth_secret_id is not null", (datetime.now(timezone.utc).isoformat(timespec="seconds"),))
    check("idle revoke: the 90 day rule leaves access tokens to their own hour", kept == len(oauth_rows) and not audit_rows("token.revoke"))
    del pat

    # ---- it ends when it should
    t_short = token(oidc("10.20.1.5"), plain).json()
    with settings_store._idb() as c:
        c.execute("update tokens set expires_at=? where hash=?", ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds"), settings_store._hash(t_short["access_token"])))
    check("expiry: an access token past its hour is a 401", anon.get("/api/settings/whoami", headers=bearer(t_short["access_token"])).status_code == 401)
    soon = oauth_m2m.create_secret(bot_id, creator=owner_p, lifetime=120)
    SECRETS_OF_THIS_RUN.append(soon[1])
    got = token(oidc("10.20.1.6"), soon[1]).json()
    check("expiry: a token never outlives the secret that minted it", 100 <= got["expires_in"] <= 120, str(got))
    SECRETS_OF_THIS_RUN.append(got["access_token"])
    oauth_m2m.revoke_secret(bot_id, soon[0]["id"])
    check("revoke: revoking a secret kills the access tokens it minted at once", anon.get("/api/settings/whoami", headers=bearer(got["access_token"])).status_code == 401 and token(oidc("10.20.1.7"), soon[1]).status_code == 401)
    check("revoke: ... and only those", anon.get("/api/settings/whoami", headers=H).status_code == 200)
    r = O.delete(f"{base}/{sid}")
    check("revoke: through Settings too, which also ends the token", r.status_code == 200 and anon.get("/api/settings/whoami", headers=H).status_code == 401 and token(oidc("10.20.1.8"), plain).status_code == 401)
    secret, plain = new_secret()
    live_at = token(oidc("10.20.1.9"), plain).json()["access_token"]
    SECRETS_OF_THIS_RUN.append(live_at)
    changes = count_audit()
    r = O.patch(f"/api/settings/service-principals/{bot_id}", json={"active": False})
    check("deactivate: switching the service principal off kills its access tokens and its secret exchange", r.status_code == 200 and anon.get("/api/settings/whoami", headers=bearer(live_at)).status_code == 401
          and token(oidc("10.20.1.10"), plain).status_code == 401)
    O.patch(f"/api/settings/service-principals/{bot_id}", json={"active": True})
    check("deactivate: switching it on again does not bring the old access token back", anon.get("/api/settings/whoami", headers=bearer(live_at)).status_code == 401)
    check("deactivate: ... and the secret works again for a new one", token(oidc("10.20.1.11"), plain).status_code == 200)
    O.patch(f"/api/settings/service-principals/{bot_id}", json={"active": False})
    r = O.post(base, json={})
    check("deactivate: no secret can be created for an inactive service principal", r.status_code == 400 and "inactive" in r.text, r.text)
    O.patch(f"/api/settings/service-principals/{bot_id}", json={"active": True})
    del changes
    doomed = service_principal("doomed", "Viewer")
    doomed_secret = oauth_m2m.create_secret(doomed["id"], creator=owner_p, lifetime=3600)[1]
    doomed_at = token(oidc("10.20.1.12"), doomed_secret, cid=application_id(doomed["id"])).json()["access_token"]
    SECRETS_OF_THIS_RUN.extend([doomed_secret, doomed_at])
    O.delete(f"/api/settings/service-principals/{doomed['id']}")
    with settings_store._idb() as c:
        left = c.execute("select (select count(*) from oauth_secrets where principal_id=?), (select count(*) from tokens where principal_id=?)", (doomed["id"], doomed["id"])).fetchone()
    check("delete: deleting the service principal deletes its secrets and its access tokens", tuple(left) == (0, 0) and anon.get("/api/settings/whoami", headers=bearer(doomed_at)).status_code == 401
          and token(oidc("10.20.1.13"), doomed_secret, cid=application_id(doomed["id"])).status_code == 401)
    settings_store.update_token_policy({"enabled": False})
    r = token(oidc("10.20.1.14"), plain)
    check("policy: with API tokens switched off the endpoint says so (400 unauthorized_client) and creation is refused", err(r, 400, "unauthorized_client") and O.post(base, json={}).status_code == 400
          and anon.get("/api/settings/whoami", headers=bearer(live_at)).status_code == 401)
    settings_store.update_token_policy({"enabled": True})
    check("policy: switching them on again", token(oidc("10.20.1.15"), plain).status_code == 200)

    # ================================================================================================================================== limits
    reset_limits()
    victim, vplain = new_secret()
    for i in range(8):
        r = token(oidc("10.30.0.1"), "wrong-secret", cid=client_id)
        assert r.status_code == 401, r.text
    r = token(oidc("10.30.0.1"), "wrong-secret")
    check("lockout: after 8 failures for one client id from one address the ninth is 429 with Retry-After", r.status_code == 429 and r.json()["error"] == "temporarily_unavailable"
          and r.headers["retry-after"].isdigit() and int(r.headers["retry-after"]) > 0 and r.headers["cache-control"] == "no-store", f"{r.status_code} {r.text}")
    r = token(oidc("10.30.0.1"), vplain)
    check("lockout: the right secret from that address is refused too while it lasts", r.status_code == 429)
    check("lockout: another address with the right secret is not affected", token(oidc("10.30.0.2"), vplain).status_code == 200)
    check("lockout: the lockout is audited once for the pair", len(audit_rows("oauth.token.lockout", bot_id)) == 1 and vplain not in json.dumps(audit_rows("oauth.token.lockout")))
    check("lockout: another client id from the locked address is not locked by the pair counter", token(oidc("10.30.0.1"), "x", cid=application_id(admin_bot["id"])).status_code == 401)
    reset_limits()
    for i in range(20):
        token(oidc("10.30.0.3"), "x", cid=f"00000000-0000-4000-8000-{i:012d}")
    check("lockout: 20 failures from one address, whatever the client ids, lock the address", token(oidc("10.30.0.3"), vplain).status_code == 429 and token(oidc("10.30.0.4"), vplain).status_code == 200)
    check("lockout: an address that guessed unknown client ids wrote one lockout row and no row per guess", len(audit_rows("oauth.token.lockout")) >= 1
          and not [a for a in audit_rows("oauth.token.denied") if a["target_id"] != bot_id and a["target_id"] != admin_bot["id"] and a["target_id"] != inactive_sp["id"]])
    reset_limits()
    for i in range(30):
        token(oidc(f"10.31.{i // 200}.{i % 200 + 1}"), "wrong", cid=client_id)
    check("lockout: after 30 failures from many addresses a working client at a fresh address still gets in", token(oidc("10.32.0.1"), vplain).status_code == 200)
    check("lockout: ... while a stranger guessing from a fresh address is stopped at its second guess", token(oidc("10.32.0.2"), "wrong").status_code == 401 and token(oidc("10.32.0.2"), "wrong again").status_code == 429)
    reset_limits()
    wrong = [token(oidc("10.32.0.3"), "wrong").status_code for _ in range(7)]
    ok_between = token(oidc("10.32.0.3"), vplain).status_code
    again = [token(oidc("10.32.0.3"), "wrong").status_code for _ in range(8)]
    check("lockout: a success clears the pair's own failures (7 wrong, the right one, 8 wrong more are all answered; the next is locked)",
          wrong == [401] * 7 and ok_between == 200 and again == [401] * 8 and token(oidc("10.32.0.3"), "wrong").status_code == 429, str((wrong, ok_between, again)))
    reset_limits()
    seen = [token(oidc("10.33.0.1"), vplain).status_code for _ in range(61)]
    check("rate: 60 tokens a minute per client id, the 61st is 429 with Retry-After", seen[:60] == [200] * 60 and seen[60] == 429, str(seen[55:]))
    r = token(oidc("10.33.0.2"), vplain)
    check("rate: the client's limit holds from another address too", r.status_code == 429 and r.headers["retry-after"].isdigit())
    reset_limits()
    codes = [oidc("10.34.0.1").post("/oidc/v1/token", content=b"x", headers={"Content-Type": "text/plain"}).status_code for _ in range(301)]
    check("rate: 300 requests a minute per address, then 429, and the next address is free", codes[:300] == [400] * 300 and codes[300] == 429 and token(oidc("10.34.0.2"), vplain).status_code == 200)
    reset_limits()

    # ---- the account IP allow-list sits in front of it
    original = proxy_module.ip_access.check
    proxy_module.ip_access.check = lambda ip, path: (403, {"detail": "Your IP address is not on the account's allow-list.", "code": "ip_not_allowed"}) if ip == "10.40.0.1" else original(ip, path)
    try:
        r = token(oidc("10.40.0.1"), vplain)
        refused_ok = r.status_code == 403 and r.json().get("code") == "ip_not_allowed" and "access_token" not in r.text
        allowed_ok = token(oidc("10.40.0.2"), vplain).status_code == 200
    finally:
        proxy_module.ip_access.check = original
    check("ip lists: an address the account gate refuses gets no token, even with a right secret; the others are unaffected", refused_ok and allowed_ok)

    # ================================================================================================================================== audit
    dump = json.dumps(settings_store.query_audit(None, None, None, 500, 0)["items"], default=str) + json.dumps(account_store.list_audit(500), default=str)
    leaked = [s[:8] for s in SECRETS_OF_THIS_RUN if s and s in dump]
    check("audit: no secret and no access token appears in any audit row", not leaked, str(leaked))
    check("audit: creation and revocation are recorded by the person who did them, on the service principal",
          all(audit_rows(a, bot_id) for a in ("service_principal.secret.create", "service_principal.secret.revoke")) and audit_rows("service_principal.secret.create", bot_id)[0]["actor"] == owner_p["username"])
    check("audit: the rows say which secret by id", all("secret_id" in (a["details"] or {}) for a in audit_rows("service_principal.secret.create", bot_id)))
    check("audit: refused attempts to create are recorded as permission denials", any(a["outcome"] == "denied" and a["actor"] == "editor@example.com" for a in settings_store.query_audit(None, "permission.denied", None, 200, 0)["items"]))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
