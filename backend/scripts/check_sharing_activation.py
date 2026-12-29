#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check of Delta Sharing activation links (Databricks: opensharing/create-recipient-token, "Send the recipient their connection information" and
"Manage recipient tokens"; API `GET /api/2.1/unity-catalog/public/data_sharing_activation/{activation_url}`). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_sharing_activation.py

Runs the real app in-process (FastAPI TestClient, API tokens, LAKEHOUSE_AUTH=enabled) against a throwaway LAKEHOUSE_HOME. People: the workspace owner, an administrator
(ada), an Editor (eve), an Analyst (ann) and a Viewer (vic). What it pins:

  sealed           creating or rotating a recipient returns an activation link and no token; no list, detail, activity, audit row or database page holds the token or the
                   link's secret; the recipient shows `pending` until the link is opened
  one time         the public route (no sign-in) returns the profile file once; the second open is 410 "already used"; simultaneous opens give the file to exactly one caller;
                   unknown and malformed secrets are 404 with one message; opening is rate limited per address
  expiry           the link has its own lifetime (7 days by default, 1 to 30); an expired link is 410, shown as `expired`, noted once in the audit trail; a token that ran out
                   cannot be fetched either
  rotation         a rotation invalidates an unused older link and honours the grace period of a token that was downloaded; revoking ends a pending link
  re-issue         an unused link can be replaced (twice in a row is two audited replacements, only the latest works) without touching other tokens; after the download it is 409
  who              owner of the recipient or administrator; an Editor only on their own; an Analyst and a Viewer cannot act and see nothing
  audit            issue, download, expire, re-issue and the replay of a used link are audited, each once, and never carry a secret
  profile          the downloaded profile works against the Delta Sharing endpoints it names
  existing         a recipient whose token was issued before activation links works as before, shows as `legacy`, and is rotated into the new flow
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-shareact-")
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.ops import accesslog  # noqa: E402
from app.paths import data_file  # noqa: E402
from app.sharing import activation  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402
from app.stores import sharing as store  # noqa: E402

failures: list[str] = []
LINK_PATH = "/api/sharing/delta/activation/"
ISO_PAST = "2020-01-01T00:00:00+00:00"
secrets_seen: list[str] = []  # every link secret and token the check ever held: none may show up in a store, a list or an audit row


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def headers_for(p: dict) -> dict[str, str]:
    return {"Authorization": "Bearer " + settings_store.create_token(p["id"], creator=p, comment="sharing activation check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]}


def person(username: str, role: str) -> tuple[dict[str, str], dict]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    principal = settings_store.create_principal("user", username, username, [role_id], [])
    return headers_for(principal), principal


class World:
    def __init__(self, client: TestClient) -> None:
        self.c = client
        settings_store.update_token_policy({"allow_admin_scopes": True})  # the owner is an administrator: an all-permissions token needs this switch
        self.owner = headers_for(settings_store.owner())
        self.ada, _ = person("ada@example.com", "Admin")
        self.eve, _ = person("eve@example.com", "Editor")
        self.ann, _ = person("ann@example.com", "Analyst")
        self.vic, _ = person("vic@example.com", "Viewer")

    def create(self, who: dict[str, str], name: str, **body):
        r = self.c.post("/api/sharing/recipients", headers=who, json={"name": name, **body})
        if r.status_code == 201:
            secrets_seen.append(secret_of(r.json()))
        return r

    def rotate(self, who: dict[str, str], rid: str, **body):
        r = self.c.post(f"/api/sharing/recipients/{rid}/token", headers=who, json=body)
        if r.status_code == 200:
            secrets_seen.append(secret_of(r.json()))
        return r

    def reissue(self, who: dict[str, str], rid: str, **body):
        r = self.c.post(f"/api/sharing/recipients/{rid}/activation", headers=who, json=body)
        if r.status_code == 200:
            secrets_seen.append(secret_of(r.json()))
        return r

    def open(self, issued: dict):
        """Open the link of an answer like a recipient's browser does: no sign-in. The per-address counter is cleared first, so only the rate limit check meets it."""
        limits.reset()
        return self.c.get(issued["activation_url"])

    def token_of(self, issued: dict) -> str:
        r = self.open(issued)
        assert r.status_code == 200, r.text
        token = r.json()["bearerToken"]
        secrets_seen.append(token)
        return token

    def state(self, who: dict[str, str], rid: str) -> dict:
        return self.c.get(f"/api/sharing/recipients/{rid}", headers=who).json()["recipient"]["token"]

    def read_as(self, token: str, path: str = "/shares", method: str = "GET", **kw):
        return self.c.request(method, f"/api/sharing/delta{path}", headers={"Authorization": f"Bearer {token}"}, **kw)


def secret_of(issued: dict) -> str:
    return issued["activation_url"].rsplit("/", 1)[1]


def sql(statement: str, *args):
    with store._db() as c:
        return c.execute(statement, args).fetchall()


def audit_rows(action: str, target_id: str | None = None) -> list[dict]:
    return [dict(r) for r in settings_store.iter_audit(action=action) if target_id is None or r["target_id"] == target_id]


def database_bytes() -> bytes:
    path = data_file("sharing.sqlite")
    return b"".join(p.read_bytes() for p in (path, path.with_name(path.name + "-wal")) if p.exists())


def sealed_checks(w: World) -> None:
    c = w.c
    over = [w.create(w.owner, f"bad_days_{n}", activation_days=n).status_code for n in (0, 31)]
    check("a link lifetime of 0 or 31 days is refused (422)", over == [422, 422], str(over))
    made = w.create(w.owner, "sealed_partner")
    check("creating a recipient answers 201", made.status_code == 201, made.text[:160])
    issued = made.json()
    rid = issued["recipient"]["id"]
    check("the answer holds the activation link on the public route and no token", issued["activation_url"].startswith("http://testserver" + LINK_PATH + activation.SECRET_PREFIX)
          and "token" not in issued and "bearerToken" not in issued and "lhs_" not in json.dumps(issued), str(issued)[:200])
    days = (datetime.fromisoformat(issued["activation_expires_at"]) - datetime.fromisoformat(issued["recipient"]["created_at"])).days
    check("the link lives 7 days by default", days in (6, 7), str(days))
    state = issued["recipient"]["token"]
    check("the recipient shows its credential as pending and shows no token characters", state["activation"]["state"] == "pending" and state["hint"] is None and state["activation"]["activated_at"] is None,
          str(state))
    secret = secret_of(issued)
    row = sql("select * from activations where recipient_id = ?", rid)[0]
    check("only a hash of the secret is stored, and the token is sealed", secret not in row["secret_hash"] and row["secret_hash"] == activation.secret_hash(secret) and row["sealed"]
          and secret.encode() not in database_bytes())
    check("... the sealed copy opens only with the secret", activation.unseal(secret, row["sealed"]) is not None and activation.unseal(activation.new_secret(), row["sealed"]) is None)
    token = activation.unseal(secret, row["sealed"]) or ""
    check("... and the token is not in the database in clear", token.encode() not in database_bytes())
    pages = [c.get("/api/sharing/recipients", headers=w.owner).text, c.get(f"/api/sharing/recipients/{rid}", headers=w.owner).text, c.get("/api/sharing/activity", headers=w.owner).text,
             c.get("/api/sharing/info", headers=w.owner).text]
    check("no list, detail, activity or info answer holds a token or the secret", all("lhs_" not in p and secret not in p and "bearerToken" not in p for p in pages))
    info = json.loads(pages[3])
    check("/info names the link lifetimes and the profile window is gone", info["activation_days"] == 7 and info["activation_max_days"] == 30 and "profile_window_seconds" not in info, str(info))
    check("the old profile download route is gone", c.get(f"/api/sharing/recipients/{rid}/profile", headers=w.owner).status_code in (404, 405))
    check("creating the same name again is 409 and issues no second link", w.create(w.owner, "sealed_partner").status_code == 409
          and len(sql("select id from activations where recipient_id = ?", rid)) == 1)


def onetime_checks(w: World) -> None:
    c = w.c
    issued = w.create(w.owner, "onetime_partner").json()
    rid = issued["recipient"]["id"]
    first = w.open(issued)
    profile = first.json()
    check("the link answers 200 without a sign-in, with the profile file as an attachment",
          first.status_code == 200 and "attachment" in first.headers.get("content-disposition", "") and ".share" in first.headers.get("content-disposition", "")
          and first.headers.get("cache-control") == "no-store", f"{first.status_code} {first.text[:120]}")
    check("... in the profile shape: version, endpoint, bearer token and expiry", profile["shareCredentialsVersion"] == 1 and profile["endpoint"] == "http://testserver/api/sharing/delta"
          and profile["bearerToken"].startswith("lhs_") and profile["expirationTime"].endswith(".000Z"), str(profile)[:160])
    secrets_seen.append(profile["bearerToken"])
    second = w.open(issued)
    check("the second open is 410 and says the link was already used", second.status_code == 410 and second.json()["errorCode"] == "ACTIVATION_USED" and "already used" in second.json()["message"]
          and "bearerToken" not in second.text, f"{second.status_code} {second.text[:160]}")
    check("... and so is the third", w.open(issued).status_code == 410)
    state = w.state(w.owner, rid)
    check("the owner sees it as activated with the time, and the token characters", state["activation"]["state"] == "activated" and state["activation"]["activated_at"] and state["hint"] == profile["bearerToken"][-4:], str(state))
    check("the sealed copy is wiped once used", sql("select sealed from activations where recipient_id = ?", rid)[0]["sealed"] == "")
    check("the token reads shares", w.read_as(profile["bearerToken"]).status_code == 200)

    other = w.create(w.owner, "race_partner").json()
    found = store.find_activation(activation.secret_hash(secret_of(other)))["activation"]
    wins: list[bool] = []
    threads = [threading.Thread(target=lambda: wins.append(store.claim_activation(found["id"]))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("eight simultaneous claims of one link: exactly one wins", wins.count(True) == 1 and len(wins) == 8, str(wins))
    for prefix in ("", "/__env/dev"):
        logged = accesslog.redact_target(f"{prefix}{LINK_PATH}{secret_of(other)}?x=1")
        check(f"the access log line of an activation link holds no secret{' (behind the proxy prefix)' if prefix else ''}", secret_of(other) not in logged and logged.endswith("/redacted?x=1"), logged)

    bad = [c.get(LINK_PATH + s).status_code for s in ("nope", activation.new_secret(), "lhsa_" + "x" * 43, "lhsa_" + "é" * 43)]
    texts = {c.get(LINK_PATH + s).text for s in ("nope", activation.new_secret())}
    check("unknown and malformed secrets are 404 with one message", bad == [404, 404, 404, 404] and len(texts) == 1, f"{bad} {texts}")
    limits.reset()
    codes = [c.get(LINK_PATH + activation.new_secret()).status_code for _ in range(25)]
    check("opening is rate limited per address (429 with Retry-After)", 429 in codes and codes.index(429) <= 21, str(codes))
    limited = c.get(LINK_PATH + activation.new_secret())
    check("... the refusal carries Retry-After and no credential", limited.status_code == 429 and limited.headers.get("retry-after", "").isdigit() and "bearerToken" not in limited.text)
    limits.reset()

    replays = audit_rows("sharing.activation.replay", rid)
    check("a replay of a used link is audited once, however often it is tried", len(replays) == 1 and replays[0]["outcome"] == "denied", str(len(replays)))
    downloads = audit_rows("sharing.activation.download", rid)
    check("the download is audited once, by the recipient, with the address and no secret", len(downloads) == 1 and downloads[0]["actor"] == "recipient:onetime_partner"
          and secret_of(issued) not in json.dumps(downloads[0]) and "lhs_" not in json.dumps(downloads[0]), str(downloads))
    check("deleting the recipient removes its links (404)", c.delete(f"/api/sharing/recipients/{rid}", headers=w.owner).status_code == 204 and w.open(issued).status_code == 404
          and not sql("select 1 from activations where recipient_id = ?", rid))


def expiry_checks(w: World) -> None:
    c = w.c
    issued = w.create(w.owner, "expiry_partner", activation_days=1).json()
    rid = issued["recipient"]["id"]
    days = (datetime.fromisoformat(issued["activation_expires_at"]) - datetime.now(timezone.utc)).total_seconds() / 3600
    check("a link can be made to live 1 day", 22 <= days <= 25, str(days))
    sql("update activations set expires_at = ? where recipient_id = ?", ISO_PAST, rid)
    late = w.open(issued)
    check("an expired link is 410 with its own code and no credential", late.status_code == 410 and late.json()["errorCode"] == "ACTIVATION_EXPIRED" and "bearerToken" not in late.text, late.text[:160])
    listed = [r for r in c.get("/api/sharing/recipients", headers=w.owner).json() if r["id"] == rid][0]
    c.get("/api/sharing/recipients", headers=w.owner)
    w.open(issued)
    check("the owner sees it as expired", listed["token"]["activation"]["state"] == "expired" and listed["token"]["hint"] is None, str(listed["token"]))
    check("... and the expiry is audited once, however often it is looked at", len(audit_rows("sharing.activation.expire", rid)) == 1)
    check("the sealed copy is wiped when expiry is noted", sql("select sealed from activations where recipient_id = ?", rid)[0]["sealed"] == "")
    fresh = w.reissue(w.owner, rid)
    check("an expired link can be re-issued", fresh.status_code == 200, fresh.text[:160])
    check("... the old link stays dead and the new one works once", w.open(issued).status_code == 410 and w.open(fresh.json()).status_code == 200 and w.open(fresh.json()).status_code == 410)

    ended = w.create(w.owner, "token_ends_partner").json()
    sql("update tokens set expires_at = ? where recipient_id = ?", ISO_PAST, ended["recipient"]["id"])
    gone = w.open(ended)
    check("a link whose token already ran out gives nothing (410)", gone.status_code == 410 and "bearerToken" not in gone.text, gone.text[:160])
    check("... and that link is still unused, not consumed", sql("select used_at from activations where recipient_id = ?", ended["recipient"]["id"])[0]["used_at"] is None)


def rotation_checks(w: World) -> None:
    c = w.c
    a = w.create(w.owner, "rotation_partner").json()
    rid = a["recipient"]["id"]
    b = w.rotate(w.owner, rid).json()
    check("rotating before the first link was opened replaces that link (410, replaced)", w.open(a).status_code == 410 and w.open(a).json()["errorCode"] == "ACTIVATION_REPLACED")
    check("... and only one link is open at a time", len(sql("select id from activations where recipient_id = ? and used_at is null and superseded_at is null", rid)) == 1)
    check("... the audit trail has the rotation and the new link", len(audit_rows("sharing.token.rotate", rid)) == 1 and len(audit_rows("sharing.activation.issue", rid)) == 2)
    t_b = w.token_of(b)
    r1 = w.rotate(w.owner, rid, existing_token_expire_in_seconds=3600)
    check("rotating with a grace period answers 200", r1.status_code == 200, r1.text[:160])
    state = r1.json()["recipient"]["token"]
    check("... the earlier token is reported with its end while the new link is pending", state["rotated"] is not None and state["rotated"]["expires_at"] and state["activation"]["state"] == "pending", str(state))
    check("... and still works", w.read_as(t_b).status_code == 200)
    t_c = w.token_of(r1.json())
    check("both tokens work after the new link is opened", w.read_as(t_b).status_code == 200 and w.read_as(t_c).status_code == 200)
    again = w.rotate(w.owner, rid, existing_token_expire_in_seconds=600)
    check("a second graceful rotation while the rotated token works is 409 and changes nothing", again.status_code == 409 and w.read_as(t_b).status_code == 200 and w.read_as(t_c).status_code == 200,
          again.text[:160])

    d1 = w.rotate(w.owner, rid).json()
    check("a rotation with no grace ends every token at once", w.read_as(t_b).status_code == 401 and w.read_as(t_c).status_code == 401)
    d2 = w.rotate(w.owner, rid, existing_token_expire_in_seconds=600)
    check("rotating over a credential nobody downloaded is allowed with a grace period (nothing to keep working)", d2.status_code == 200, d2.text[:160])
    check("... the unused link of the earlier rotation is dead, the new one works", w.open(d1).status_code == 410 and w.token_of(d2.json()).startswith("lhs_"))
    live = sql("select count(*) as n from tokens where recipient_id = ? and revoked_at is null", rid)[0]["n"]
    check("a recipient never holds more than two live tokens", live <= 2, str(live))
    calls = [w.rotate(w.owner, rid).status_code for _ in range(2)]
    check("rotating twice in a row is 200 twice and leaves one pending link and one live token", calls == [200, 200]
          and len(sql("select id from activations where recipient_id = ? and used_at is null and superseded_at is null", rid)) == 1
          and sql("select count(*) as n from tokens where recipient_id = ? and revoked_at is null", rid)[0]["n"] == 1)

    pend = w.create(w.owner, "revoke_partner").json()
    revoked = [c.delete(f"/api/sharing/recipients/{pend['recipient']['id']}/token", headers=w.owner).status_code for _ in range(2)]
    check("revoking a pending credential is 204 twice and audited once", revoked == [204, 204] and len(audit_rows("sharing.token.revoke", pend["recipient"]["id"])) == 1)
    check("... its link is dead (410) and it cannot be re-issued (409)", w.open(pend).status_code == 410 and w.reissue(w.owner, pend["recipient"]["id"]).status_code == 409)
    check("... the owner sees the state as cancelled", w.state(w.owner, pend["recipient"]["id"])["activation"]["state"] == "cancelled")


def reissue_checks(w: World) -> None:
    first = w.create(w.owner, "reissue_partner").json()
    rid = first["recipient"]["id"]
    second = w.reissue(w.owner, rid)
    third = w.reissue(w.owner, rid, activation_days=3)
    check("re-issuing an unused link twice is 200 twice", second.status_code == 200 and third.status_code == 200, f"{second.text[:100]} {third.text[:100]}")
    check("... only the latest link works, the earlier two are dead (410)", w.open(first).status_code == 410 and w.open(second.json()).status_code == 410)
    check("... and the answer carries a link and no token", "activation_url" in third.json() and "token" not in third.json() and "lhs_" not in third.text)
    check("... each is audited and none carries a secret", len(audit_rows("sharing.activation.reissue", rid)) == 2
          and not any(s in json.dumps(audit_rows("sharing.activation.reissue", rid)) for s in secrets_seen))
    check("... the new link has the lifetime asked for", 2 <= (datetime.fromisoformat(third.json()["activation_expires_at"]) - datetime.now(timezone.utc)).days + 1 <= 3)
    token = w.token_of(third.json())
    check("the latest link gives a working token once", w.read_as(token).status_code == 200 and w.open(third.json()).status_code == 410)
    check("after the download a re-issue is 409 (rotate instead) and the token still works", w.reissue(w.owner, rid).status_code == 409 and w.read_as(token).status_code == 200)

    r = w.rotate(w.owner, rid, existing_token_expire_in_seconds=3600)
    pending_2 = r.json()
    t1_works = w.read_as(token).status_code == 200
    again = w.reissue(w.owner, rid)
    check("re-issuing a pending link after a graceful rotation leaves the earlier token alone", again.status_code == 200 and t1_works and w.read_as(token).status_code == 200)
    check("... the replaced link is dead and the new one works", w.open(pending_2).status_code == 410 and w.token_of(again.json()).startswith("lhs_"))
    check("an unknown recipient is 404", w.reissue(w.owner, "nope").status_code == 404)
    check("the answer's endpoint is the protocol endpoint", again.json()["endpoint"] == "http://testserver/api/sharing/delta")


def permission_checks(w: World) -> None:
    c = w.c
    owned = w.create(w.owner, "perm_owner_partner").json()
    mine = w.create(w.eve, "perm_eve_partner")
    check("an Editor can create a recipient and gets its link", mine.status_code == 201 and "activation_url" in mine.json(), mine.text[:160])
    eid, oid = mine.json()["recipient"]["id"], owned["recipient"]["id"]
    check("an Editor can re-issue and rotate their own", w.reissue(w.eve, eid).status_code == 200 and w.rotate(w.eve, eid).status_code == 200)
    check("an Editor cannot re-issue, rotate or open the detail of another person's recipient (403)", w.reissue(w.eve, oid).status_code == 403 and w.rotate(w.eve, oid).status_code == 403
          and c.get(f"/api/sharing/recipients/{oid}", headers=w.eve).status_code == 403)
    check("... and the owner's link is untouched by the refusal", w.open(owned).status_code == 200)
    check("an administrator can re-issue and rotate anyone's", w.reissue(w.ada, eid).status_code == 200 and w.rotate(w.ada, oid).status_code == 200 and w.reissue(w.ada, oid).status_code == 200)
    names = lambda who: sorted(r["name"] for r in c.get("/api/sharing/recipients", headers=who).json())  # noqa: E731
    check("an Editor lists only theirs, an administrator all", names(w.eve) == ["perm_eve_partner"] and {"perm_owner_partner", "perm_eve_partner"} <= set(names(w.ada)))
    for who, label in ((w.ann, "an Analyst"), (w.vic, "a Viewer")):
        check(f"{label} cannot create, re-issue or rotate (403) and sees no recipient",
              c.post("/api/sharing/recipients", headers=who, json={"name": "nobody"}).status_code == 403 and w.reissue(who, eid).status_code == 403 and w.rotate(who, eid).status_code == 403
              and names(who) == [] and c.get(f"/api/sharing/recipients/{eid}", headers=who).status_code == 403)
    check("a recipient without a sign-in cannot manage anything (401)", c.post(f"/api/sharing/recipients/{eid}/activation").status_code == 401
          and c.post(f"/api/sharing/recipients/{eid}/token").status_code == 401 and c.get("/api/sharing/recipients").status_code == 401)


def audit_checks(w: World) -> None:
    every = json.dumps([dict(r) for r in settings_store.iter_audit()])
    leaked = [s[:12] for s in secrets_seen if s and s in every]
    check("no audit row holds a link secret or a token", not leaked, str(leaked))
    check("issue, download, expire and re-issue each have rows", all(audit_rows(a) for a in ("sharing.activation.issue", "sharing.activation.download", "sharing.activation.expire", "sharing.activation.reissue")))
    check("the sharing database holds no link secret and no token in clear", not [s[:12] for s in secrets_seen if s and s.encode() in database_bytes()])
    check("no list of recipients holds one", not [s[:12] for s in secrets_seen if s and s in w.c.get("/api/sharing/recipients", headers=w.ada).text])


def profile_checks(w: World) -> None:
    c = w.c
    made = c.post("/api/delta/tables", headers=w.owner, json={"schema_name": "main", "name": "act_orders", "query": "select 1 as id, 'a' as v union all select 2, 'b'"})
    check("setup: a Delta table", made.status_code == 201, made.text[:160])
    fqn = made.json()["fqn"]
    share = c.post("/api/sharing/shares", headers=w.owner, json={"name": "act_share"}).json()
    check("setup: shared", c.post(f"/api/sharing/shares/{share['id']}/tables", headers=w.owner, json={"table": fqn}).status_code == 201)
    issued = w.create(w.owner, "profile_partner").json()
    check("setup: granted", c.put(f"/api/sharing/shares/{share['id']}/recipients/{issued['recipient']['id']}", headers=w.owner).status_code == 204)
    profile = w.open(issued).json()
    secrets_seen.append(profile["bearerToken"])
    wire = {"Authorization": f"Bearer {profile['bearerToken']}"}
    listed = c.get(profile["endpoint"] + "/shares", headers=wire)
    check("the profile's endpoint and token list the share", listed.status_code == 200 and [s["name"] for s in listed.json()["items"]] == ["act_share"], listed.text[:160])
    meta = c.get(profile["endpoint"] + "/shares/act_share/schemas/main/tables/act_orders/metadata", headers=wire)
    check("... read the table metadata", meta.status_code == 200 and "metaData" in meta.text, meta.text[:120])
    query = c.post(profile["endpoint"] + "/shares/act_share/schemas/main/tables/act_orders/query", headers=wire, json={})
    lines = [json.loads(line) for line in query.text.splitlines() if line.strip()]
    files = [line for line in lines if "file" in line]
    check("... and query it, with signed file links that download", query.status_code == 200 and files and c.get(files[0]["file"]["url"], headers=wire).status_code == 200, query.text[:160])
    check("the same profile after the link was used cannot be fetched again", w.open(issued).status_code == 410)
    rotated = w.rotate(w.owner, issued["recipient"]["id"])
    check("a rotation gives a fresh profile through a fresh link, and the old token stops", w.read_as(profile["bearerToken"], "/shares").status_code == 401
          and w.read_as(w.token_of(rotated.json()), "/shares").status_code == 200)


def legacy_checks(w: World) -> None:
    c = w.c
    rec = store.create_recipient("legacy_partner", "", 365, [], "owner")
    token = "lhs_legacy_token_issued_before_activation_links_0000"
    now = datetime.now(timezone.utc)
    with store._db() as conn:
        store._insert_token(conn, rec["id"], token, "recipient", now, (now + timedelta(days=30)).isoformat(timespec="seconds"), None)
    secrets_seen.append(token)
    state = c.get(f"/api/sharing/recipients/{rec['id']}", headers=w.owner).json()["recipient"]["token"]
    check("a recipient whose token predates activation links shows as legacy, active, with its hint", state["activation"]["state"] == "legacy" and state["status"] == "active"
          and state["hint"] == token[-4:], str(state))
    check("... and its token keeps working", w.read_as(token).status_code == 200)
    check("... other recipients' activations leave it alone", w.create(w.owner, "legacy_neighbour").status_code == 201 and w.read_as(token).status_code == 200)
    check("... it has no unused link to re-issue (409)", w.reissue(w.owner, rec["id"]).status_code == 409)
    check("... revoking it twice is 204 twice", [c.delete(f"/api/sharing/recipients/{rec['id']}/token", headers=w.owner).status_code for _ in range(2)] == [204, 204] and w.read_as(token).status_code == 401)
    again = store.create_recipient("legacy_rotated", "", 365, [], "owner")
    with store._db() as conn:
        store._insert_token(conn, again["id"], token + "1", "recipient", now, None, None)
    rotated = w.rotate(w.owner, again["id"])
    check("rotating a legacy recipient moves it to the new flow and ends the old token", rotated.status_code == 200 and rotated.json()["recipient"]["token"]["activation"]["state"] == "pending"
          and w.read_as(token + "1").status_code == 401)
    rotated_grace = store.create_recipient("legacy_grace", "", 365, [], "owner")
    with store._db() as conn:
        store._insert_token(conn, rotated_grace["id"], token + "2", "recipient", now, None, None)
    graced = w.rotate(w.owner, rotated_grace["id"], existing_token_expire_in_seconds=3600)
    check("... with a grace period the legacy token keeps working until it ends", graced.status_code == 200 and w.read_as(token + "2").status_code == 200
          and graced.json()["recipient"]["token"]["rotated"] is not None)


def main() -> int:
    client = TestClient(app)
    w = World(client)
    for section in (sealed_checks, onetime_checks, expiry_checks, rotation_checks, reissue_checks, permission_checks, profile_checks, legacy_checks, audit_checks):
        print(f"\n== {section.__name__}")
        section(w)
    return 1 if failures else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
    print("\nFAILED: " + ", ".join(failures) if failures else "\nall checks passed")
    sys.exit(code)
