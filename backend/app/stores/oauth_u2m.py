# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""OAuth user-to-machine access: a person signs in in the browser and a program (the CLI, the SDK) receives tokens that act as that person.

The authorization code flow with PKCE (RFC 6749 section 4.1, RFC 7636, the shape Databricks documents for `databricks-cli`), in four tables of the identity database:

* `oauth_requests`: what `/oidc/v1/authorize` accepted (client, redirect address, scopes, state, PKCE challenge) while the person answers the consent page. Ten minutes, answered
  once, with a CSRF secret that only the signed-in consent page reads.
* `oauth_codes`: the authorization code an Allow produces. Only the SHA-256 of its 256 random bits is stored, never the code. It lives 60 seconds, works once, and is bound to the
  client, the redirect address, the PKCE challenge and the person. Any failed attempt to redeem it burns it, and redeeming a spent code a second time ends the grant the first
  redemption made (RFC 6749 section 4.1.2).
* `oauth_grants`: one row per sign-in of one program: the person, the client, the scopes, when and from where it was last used. It is what the person sees under "Authorized
  applications" and what they revoke. Ending a grant deletes its refresh tokens and every access token it minted.
* `oauth_refresh_tokens`: the refresh tokens of a grant, by SHA-256. Each use rotates: the presented token is marked used and a new one is returned, valid 30 days from now (so
  it expires after 30 days without use). Presenting a token that was already used means two holders exist, one of them a thief: the whole grant ends (RFC 9700 section 4.14).

Access tokens are rows of the `tokens` table with `oauth_grant_id` set (`lks_user_...`, one hour), so the middleware, the scope gate, the audit of token use and the per-token rate
class apply as for any API token. Like the access tokens of a service principal's secret they are not personal access tokens: they are left out of the token listing and quota
and no token route can see or change them. They carry the `all-apis` scope list of `oauth_m2m.all_apis_scopes` (a fixed list, never the all-permissions token), so the account
console, the routes that need a browser session and the administrator scopes (unless the token policy allows them) are closed to them, and the person's own permissions cap what is
left. The client is the single public client `lakehouse-cli`; its redirect addresses are the loopback addresses of the person's own computer, the port free (RFC 8252).
"""
import base64
import hmac
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Any, Callable, NamedTuple

from app.stores import oauth_m2m
from app.stores import settings as store

CLIENT_ID = "lakehouse-cli"
CLIENT_NAME = "Lakehouse CLI and SDK"
SCOPE_API = oauth_m2m.SCOPE
SCOPE_OFFLINE = "offline_access"
SCOPES = (SCOPE_API, SCOPE_OFFLINE)
SCOPE_LABELS = {SCOPE_API: ("Use the API as you", "Run the same requests you could run yourself, with your roles. Account settings, signing in and security changes stay closed."),
                SCOPE_OFFLINE: ("Stay signed in", "Get a refresh token, so the program can sign in again by itself until you stop using it for 30 days or revoke it.")}
CODE_PREFIX = "lkc_"
REFRESH_PREFIX = "lkr_"
ACCESS_TOKEN_PREFIX = store.TOKEN_PREFIX + "user_"
REQUEST_SECONDS = 600
CODE_SECONDS = 60
ACCESS_TOKEN_SECONDS = oauth_m2m.ACCESS_TOKEN_SECONDS
REFRESH_IDLE_DAYS = 30
MAX_PENDING_REQUESTS = 5000
MAX_GRANTS_PER_PERSON = 20  # a new sign-in beyond this ends the person's oldest grant of the client
KEEP_USED_REFRESH = 20  # used refresh tokens kept per grant so that an old one is still recognised as stolen
_LOOPBACK = re.compile(r"http://(?:localhost|127\.0\.0\.1):([1-9][0-9]{0,4})/?")
_VERIFIER = re.compile(r"[A-Za-z0-9\-._~]{43,128}")
_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")


class Refused(Exception):
    """A code or refresh token that cannot be used. `reason` is for the audit log only: callers answer every reason alike."""

    def __init__(self, reason: str, principal_id: str | None = None, grant_id: str | None = None) -> None:
        super().__init__(reason)
        self.reason, self.principal_id, self.grant_id = reason, principal_id, grant_id


class InvalidScope(Exception):
    pass


class Issued(NamedTuple):
    body: dict[str, Any]  # the token response
    grant_id: str
    principal_id: str


class Decision(NamedTuple):
    redirect_uri: str
    state: str
    code: str | None
    scopes: list[str]
    client_id: str


PersonCheck = Callable[[str], str | None]  # person id -> why this person may not hold tokens now, or None


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _after(seconds: float) -> str:
    return _iso(datetime.now(timezone.utc) + timedelta(seconds=seconds))


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode("utf-8", "replace"))


def valid_redirect(uri: str) -> bool:
    """The registered redirect addresses of `lakehouse-cli`: `http://localhost:<port>/` and `http://127.0.0.1:<port>/` (RFC 8252 section 7.3: the port is free, nothing else may
    differ). The path is the root or empty, with no query, fragment or user information; a port is 1 to 65535 with no leading zero."""
    m = _LOOPBACK.fullmatch(uri)
    return bool(m) and int(m.group(1)) <= 65535 and len(uri) <= 40


def valid_challenge(value: str) -> bool:
    """The S256 challenge: the unpadded base64url of a SHA-256 digest, always 43 characters."""
    return _CHALLENGE.fullmatch(value) is not None


def pkce_ok(verifier: str, challenge: str) -> bool:
    if _VERIFIER.fullmatch(verifier) is None:
        return False
    digest = base64.urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    return hmac.compare_digest(digest, challenge)


def scope_text(scopes: list[str]) -> str:
    return " ".join(scopes)


def clean_scopes(raw: str) -> list[str]:
    """The scopes asked for, in registry order, or InvalidScope: only `all-apis` and `offline_access` exist and `all-apis` is required (a token with no API access is useless)."""
    asked = raw.split()
    if not asked or len(asked) != len(set(asked)) or any(s not in SCOPES for s in asked) or SCOPE_API not in asked:
        raise InvalidScope
    return [s for s in SCOPES if s in asked]


def _purge(c: Any, now: str) -> None:
    """Rows that can never be used again."""
    c.execute("delete from oauth_requests where expires_at<?", (now,))
    c.execute("delete from oauth_codes where expires_at<?", (_iso(datetime.now(timezone.utc) - timedelta(days=1)),))
    for r in c.execute("select id from oauth_grants where ends_at is not null and ends_at<?", (now,)).fetchall():
        _end_grant(c, r["id"])
    c.execute("delete from tokens where oauth_grant_id is not null and expires_at<?", (_iso(datetime.now(timezone.utc) - timedelta(days=1)),))


def _end_grant(c: Any, grant_id: str) -> None:
    c.execute("delete from tokens where oauth_grant_id=?", (grant_id,))
    c.execute("delete from oauth_refresh_tokens where grant_id=?", (grant_id,))
    c.execute("delete from oauth_codes where grant_id=?", (grant_id,))
    c.execute("delete from oauth_grants where id=?", (grant_id,))


# ---------------------------------------------------------------- the authorization request and the consent

def create_request(*, redirect_uri: str, scopes: list[str], state: str, code_challenge: str) -> str:
    """Keep a validated authorization request while the person answers; returns its id (the consent page's address). Conflict when too many are waiting."""
    rid, csrf, now = secrets.token_urlsafe(32), secrets.token_urlsafe(24), store._now()
    with store._idb() as c:
        c.execute("begin immediate")
        c.execute("delete from oauth_requests where expires_at<?", (now,))
        if c.execute("select count(*) from oauth_requests").fetchone()[0] >= MAX_PENDING_REQUESTS:
            raise store.Conflict("Too many sign-in requests are waiting. Try again in a few minutes.")
        c.execute("insert into oauth_requests (id,client_id,redirect_uri,scopes,state,code_challenge,csrf,created_at,expires_at) values (?,?,?,?,?,?,?,?,?)",
                  (rid, CLIENT_ID, redirect_uri, json.dumps(scopes), state, code_challenge, csrf, now, _after(REQUEST_SECONDS)))
    return rid


def get_request(rid: str) -> dict[str, Any]:
    """The request the consent page shows. NotFound once it expired or was answered."""
    with store._idb() as c:
        r = c.execute("select * from oauth_requests where id=? and expires_at>=?", (rid[:80], store._now())).fetchone()
    if r is None:
        raise store.NotFound("This sign-in request has expired or was already answered. Start it again from the program.")
    scopes = json.loads(r["scopes"])
    return {"client_id": r["client_id"], "client_name": CLIENT_NAME, "redirect_uri": r["redirect_uri"], "scopes": scopes, "expires_at": r["expires_at"], "csrf": r["csrf"]}


def decide(rid: str, csrf: str, principal_id: str, allow: bool) -> Decision:
    """The person's answer. The request is consumed either way (a second answer finds nothing). An Allow makes the authorization code, returned in clear, bound to this person.
    A wrong CSRF secret changes nothing."""
    code = None
    with store._idb() as c:
        c.execute("begin immediate")
        r = c.execute("select * from oauth_requests where id=? and expires_at>=?", (rid[:80], store._now())).fetchone()
        if r is None:
            raise store.NotFound("This sign-in request has expired or was already answered. Start it again from the program.")
        if not _same(r["csrf"], csrf):
            raise store.Invalid("This form is not valid any more. Reload the page.")
        c.execute("delete from oauth_requests where id=?", (rid,))
        if allow:
            if not c.execute("select 1 from principals where id=? and kind='user' and active=1", (principal_id,)).fetchone():
                raise store.Invalid("This account cannot sign programs in.")
            code = CODE_PREFIX + secrets.token_urlsafe(32)
            c.execute("insert into oauth_codes (hash,principal_id,client_id,redirect_uri,scopes,code_challenge,created_at,expires_at) values (?,?,?,?,?,?,?,?)",
                      (store._hash(code), principal_id, r["client_id"], r["redirect_uri"], r["scopes"], r["code_challenge"], store._now(), _after(CODE_SECONDS)))
    return Decision(r["redirect_uri"], r["state"], code, json.loads(r["scopes"]), r["client_id"])


# ---------------------------------------------------------------- grants, codes and refresh tokens

def _clean_agent(user_agent: str | None) -> str:
    return re.sub(r"[^\x20-\x7e]", "", user_agent or "")[:200]


def _mint_access(c: Any, grant_id: str, principal_id: str, now: datetime) -> str:
    plain = ACCESS_TOKEN_PREFIX + secrets.token_urlsafe(32)
    c.execute("insert into tokens (id,principal_id,comment,prefix,hash,created_at,expires_at,scopes,preset,ip_allowlist,environments,rate_class,created_by,oauth_grant_id) "
              "values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (store._uid(), principal_id, f"OAuth: {CLIENT_NAME}", ACCESS_TOKEN_PREFIX, store._hash(plain), _iso(now), _iso(now + timedelta(seconds=ACCESS_TOKEN_SECONDS)),
               json.dumps(oauth_m2m.all_apis_scopes()), "oauth", "[]", "[]", "standard", "oauth", grant_id))
    return plain


def _new_refresh(c: Any, grant_id: str, now: datetime) -> tuple[str, str]:
    """(token in clear, when it expires). Used tokens beyond `KEEP_USED_REFRESH` are forgotten, oldest first."""
    plain, expires = REFRESH_PREFIX + secrets.token_urlsafe(32), _iso(now + timedelta(days=REFRESH_IDLE_DAYS))
    c.execute("insert into oauth_refresh_tokens (hash,grant_id,created_at,expires_at) values (?,?,?,?)", (store._hash(plain), grant_id, _iso(now), expires))
    c.execute("delete from oauth_refresh_tokens where grant_id=? and used_at is not null and hash not in "
              "(select hash from oauth_refresh_tokens where grant_id=? and used_at is not null order by used_at desc, rowid desc limit ?)", (grant_id, grant_id, KEEP_USED_REFRESH))
    return plain, expires


def _response(access: str, scopes: list[str], refresh: str | None) -> dict[str, Any]:
    body: dict[str, Any] = {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_TOKEN_SECONDS, "scope": scope_text(scopes)}
    if refresh:
        body["refresh_token"] = refresh
    return body


def redeem_code(code: str, *, client_id: str, redirect_uri: str, verifier: str, person_check: PersonCheck, ip: str | None, user_agent: str | None) -> Issued:
    """Exchange an authorization code for tokens. Raises Refused for every way a code can fail; each failure after the code was found burns it, and a
    code presented a second time ends the grant its first redemption made."""
    refused: Refused | None = None
    issued: Issued | None = None
    now = datetime.now(timezone.utc)
    with store._idb() as c:
        c.execute("begin immediate")
        _purge(c, _iso(now))
        r = c.execute("select * from oauth_codes where hash=?", (store._hash(code),)).fetchone() if code.startswith(CODE_PREFIX) and len(code) <= 100 else None
        if r is None:
            refused = Refused("unknown_code")
        elif r["used_at"] is not None and r["grant_id"]:  # redeemed before: whoever presents it now holds a copy, so what the first redemption made ends
            _end_grant(c, r["grant_id"])
            refused = Refused("code_replayed", r["principal_id"], r["grant_id"])
        elif r["used_at"] is not None:  # burned by a failed attempt
            refused = Refused("code_spent", r["principal_id"])
        else:
            c.execute("update oauth_codes set used_at=? where hash=?", (_iso(now), r["hash"]))  # spent whatever follows: a guess at the verifier gets one try
            why = (None if r["expires_at"] >= _iso(now) else "code_expired") or (None if _same(r["client_id"], client_id) else "client_mismatch") \
                or (None if _same(r["redirect_uri"], redirect_uri) else "redirect_uri_mismatch") or (None if pkce_ok(verifier, r["code_challenge"]) else "pkce_failed") \
                or person_check(r["principal_id"])
            if why:
                refused = Refused(why, r["principal_id"])
            else:
                scopes = json.loads(r["scopes"])
                grant_id = secrets.token_hex(16)
                old = c.execute("select id from oauth_grants where principal_id=? and client_id=? order by created_at desc, rowid desc", (r["principal_id"], r["client_id"])).fetchall()
                for g in old[MAX_GRANTS_PER_PERSON - 1:]:
                    _end_grant(c, g["id"])
                c.execute("insert into oauth_grants (id,principal_id,client_id,scopes,created_at,last_used_at,last_used_ip,user_agent,refreshable,ends_at) values (?,?,?,?,?,?,?,?,?,?)",
                          (grant_id, r["principal_id"], r["client_id"], r["scopes"], _iso(now), _iso(now), ip, _clean_agent(user_agent), int(SCOPE_OFFLINE in scopes), None))
                refresh = None
                if SCOPE_OFFLINE in scopes:
                    refresh, ends = _new_refresh(c, grant_id, now)
                else:
                    ends = _iso(now + timedelta(seconds=ACCESS_TOKEN_SECONDS))
                c.execute("update oauth_grants set ends_at=? where id=?", (ends, grant_id))
                c.execute("update oauth_codes set grant_id=? where hash=?", (grant_id, r["hash"]))
                issued = Issued(_response(_mint_access(c, grant_id, r["principal_id"], now), scopes, refresh), grant_id, r["principal_id"])
    if refused is not None or issued is None:
        raise refused or Refused("unknown_code")
    return issued


def refresh(token: str, *, client_id: str, scope: str | None, person_check: PersonCheck, ip: str | None, user_agent: str | None) -> Issued:
    """Exchange a refresh token for a new access token and a new refresh token (rotation). Raises Refused, and InvalidScope for a scope the grant does not hold. A token that was
    used before ends the whole grant: it can only be presented twice when someone other than its holder has a copy."""
    refused: Refused | None = None
    issued: Issued | None = None
    now = datetime.now(timezone.utc)
    with store._idb() as c:
        c.execute("begin immediate")
        _purge(c, _iso(now))
        r = c.execute("select * from oauth_refresh_tokens where hash=?", (store._hash(token),)).fetchone() if token.startswith(REFRESH_PREFIX) and len(token) <= 100 else None
        g = c.execute("select * from oauth_grants where id=?", (r["grant_id"],)).fetchone() if r is not None else None
        if r is None:
            refused = Refused("unknown_refresh_token")
        elif g is None:
            c.execute("delete from oauth_refresh_tokens where hash=?", (r["hash"],))
            refused = Refused("grant_ended")
        elif r["used_at"] is not None:
            _end_grant(c, g["id"])
            refused = Refused("refresh_token_reused", g["principal_id"], g["id"])
        elif r["expires_at"] < _iso(now):
            _end_grant(c, g["id"])
            refused = Refused("refresh_token_expired", g["principal_id"], g["id"])
        elif not _same(g["client_id"], client_id):
            refused = Refused("client_mismatch", g["principal_id"], g["id"])
        else:
            why = person_check(g["principal_id"])
            if why:
                _end_grant(c, g["id"])
                refused = Refused(why, g["principal_id"], g["id"])
            else:
                granted = json.loads(g["scopes"])
                if scope is not None and not set(clean_scopes(scope)) <= set(granted):
                    raise InvalidScope
                c.execute("update oauth_refresh_tokens set used_at=? where hash=?", (_iso(now), r["hash"]))
                new_refresh, ends = _new_refresh(c, g["id"], now)
                c.execute("update oauth_grants set last_used_at=?, last_used_ip=?, user_agent=?, ends_at=? where id=?", (_iso(now), ip, _clean_agent(user_agent) or g["user_agent"], ends, g["id"]))
                issued = Issued(_response(_mint_access(c, g["id"], g["principal_id"], now), granted, new_refresh), g["id"], g["principal_id"])
    if refused is not None or issued is None:
        raise refused or Refused("unknown_refresh_token")
    return issued


def revoke_token(token: str) -> tuple[str, str] | None:
    """RFC 7009: end the grant a refresh token or access token of this flow belongs to, whatever state the token is in. (principal id, grant id), or None for a token that
    belongs to no grant (the caller answers 200 either way, so nothing tells a stranger which tokens exist)."""
    if len(token) > 100:
        return None
    with store._idb() as c:
        c.execute("begin immediate")
        if token.startswith(REFRESH_PREFIX):
            row = c.execute("select g.id, g.principal_id from oauth_refresh_tokens r join oauth_grants g on g.id=r.grant_id where r.hash=?", (store._hash(token),)).fetchone()
        elif token.startswith(ACCESS_TOKEN_PREFIX):
            row = c.execute("select g.id, g.principal_id from tokens t join oauth_grants g on g.id=t.oauth_grant_id where t.hash=?", (store._hash(token),)).fetchone()
        else:
            row = None
        if row is None:
            return None
        _end_grant(c, row["id"])
    return row["principal_id"], row["id"]


def _view(r: Any) -> dict[str, Any]:
    return {"id": r["id"], "client_id": r["client_id"], "client_name": CLIENT_NAME, "scopes": json.loads(r["scopes"]), "created_at": r["created_at"], "last_used_at": r["last_used_at"],
            "last_used_ip": r["last_used_ip"], "user_agent": r["user_agent"] or "", "refreshable": bool(r["refreshable"]), "expires_at": r["ends_at"]}


def list_grants(principal_id: str) -> list[dict[str, Any]]:
    """The person's live sign-ins of programs, newest first."""
    with store._idb() as c:
        c.execute("begin immediate")
        _purge(c, store._now())
        return [_view(r) for r in c.execute("select * from oauth_grants where principal_id=? order by created_at desc, rowid desc", (principal_id,))]


def revoke_grant(principal_id: str, grant_id: str) -> dict[str, Any]:
    """End one of the person's own grants (its refresh tokens and access tokens). NotFound for another person's grant or one already gone."""
    with store._idb() as c:
        c.execute("begin immediate")
        r = c.execute("select * from oauth_grants where id=? and principal_id=?", (grant_id[:80], principal_id)).fetchone()
        if r is None:
            raise store.NotFound("authorized application not found")
        _end_grant(c, grant_id)
    return _view(r)


def revoke_all(principal_id: str) -> int:
    """End every grant of the person. The number ended."""
    with store._idb() as c:
        c.execute("begin immediate")
        ids = [r["id"] for r in c.execute("select id from oauth_grants where principal_id=?", (principal_id,)).fetchall()]
        for gid in ids:
            _end_grant(c, gid)
    return len(ids)
