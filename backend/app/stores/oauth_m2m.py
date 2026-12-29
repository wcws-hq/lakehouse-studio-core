# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""OAuth machine-to-machine credentials for service principals: client secrets and the one-hour access tokens they are exchanged for.

A secret belongs to a service principal. Its client id is the principal's application id (`app/auth/application_id.py`), the same value SCIM shows as `applicationId`.
Up to `MAX_SECRETS` secrets are active at once, each valid for 1 minute to `MAX_LIFETIME_SECONDS` (730 days), and each is shown once, at creation. Only a salted HMAC-SHA256 of
the secret is stored, compared in constant time, and a lookup never goes by hash: the rows of one client id (at most five) are loaded and every one of them is compared.

Exchanging a secret (`issue_access_token`) writes a row to the `tokens` table with `oauth_secret_id` set, so the middleware, the scope gate, the idle and expiry rules and the
audit of token use apply to it exactly as to an API token. Such a row is not a personal access token: it is left out of every token listing, of the 600 token quota and of
the idle revocation, and none of the token routes can see, change or rotate it. It ends when it expires (an hour, or sooner when the secret expires first), when its secret
is revoked, and when its service principal is deactivated or deleted (`stores/settings.py`).

What `all-apis` means for the token (the only scope there is): every scope of `auth/scopes.py` except the administrator ones (`restricted`), which are included only while the
token policy switch `allow_admin_scopes` is on, and the owner's own permissions still cap the result in every workspace. It is a fixed list, never the all-permissions token
`*`, so a route with no scope rule, a route that needs a session (`NEVER`) and the account console stay closed to it.
"""
import hmac
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Any, NamedTuple

from app.auth import scopes as token_scopes
from app.auth.application_id import application_id
from app.stores import settings as store

SECRET_PREFIX = "dose"
ACCESS_TOKEN_PREFIX = store.TOKEN_PREFIX + "oauth_"
SCOPE = "all-apis"
MAX_SECRETS = 5
MIN_LIFETIME_SECONDS = 60
MAX_LIFETIME_SECONDS = 730 * 86400
DEFAULT_LIFETIME_DAYS = 90  # what the web app proposes; the Databricks style API defaults to the maximum, as Databricks does
ACCESS_TOKEN_SECONDS = 3600
MAX_SECRET_CHARS = 200  # a presented secret longer than this is not hashed at all
KEEP_EXPIRED_DAYS = 30  # an expired secret stays listed this long, then goes with the next creation
_CLIENT_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DUMMY_SALT = secrets.token_hex(16)  # hashed against when no secret exists for a client id, so an unknown client takes as long as a wrong secret


class Authenticated(NamedTuple):
    reason: str | None  # None on success, else unknown_client, bad_secret, expired or inactive (for the audit log only: callers answer all of them alike)
    secret: dict[str, Any] | None
    principal_id: str | None


def client_id_of(principal_id: str) -> str:
    return application_id(principal_id)


def _digest(salt: str, secret: str) -> str:
    return hmac.new(bytes.fromhex(salt), secret.encode("utf-8", "replace"), sha256).hexdigest()


def _view(r: Any) -> dict[str, Any]:
    return {"id": r["id"], "suffix": r["id"][-4:], "principal_id": r["principal_id"], "client_id": r["client_id"], "created_at": r["created_at"], "created_by": r["created_by"],
            "expires_at": r["expires_at"], "last_used_at": r["last_used_at"], "last_used_ip": r["last_used_ip"],
            "status": "EXPIRED" if r["expires_at"] < store._now() else "ACTIVE"}


def lifetime_seconds(*, days: int | None = None, seconds: int | None = None) -> int:
    """The lifetime asked for, in seconds: `days` (the web app) or `seconds` (the Databricks style API). Neither means the maximum."""
    if days is not None and seconds is not None:
        raise store.Invalid("Give the lifetime in days or in seconds, not both")
    wanted = days * 86400 if days is not None else seconds if seconds is not None else MAX_LIFETIME_SECONDS
    if wanted < MIN_LIFETIME_SECONDS:
        raise store.Invalid("The lifetime must be at least 1 minute" if seconds is not None else "The lifetime must be at least 1 day")
    if wanted > MAX_LIFETIME_SECONDS:
        raise store.Invalid("The lifetime cannot be more than 730 days")
    return wanted


def _service_principal(c: Any, pid: str) -> Any:
    row = c.execute("select id, username, active from principals where id=? and kind='service_principal'", (pid,)).fetchone()
    if row is None:
        raise store.NotFound("service principal not found")
    return row


def list_secrets(pid: str) -> list[dict[str, Any]]:
    with store._idb() as c:
        _service_principal(c, pid)
        return [_view(r) for r in c.execute("select * from oauth_secrets where principal_id=? order by created_at desc, rowid desc", (pid,))]


def get_secret(pid: str, sid: str) -> dict[str, Any]:
    with store._idb() as c:
        _service_principal(c, pid)
        r = c.execute("select * from oauth_secrets where id=? and principal_id=?", (sid, pid)).fetchone()
    if r is None:
        raise store.NotFound("secret not found")
    return _view(r)


def create_secret(pid: str, *, creator: dict[str, Any], lifetime: int) -> tuple[dict[str, Any], str]:
    """A new secret for the service principal; returns (view, the secret in clear, which is never stored). Refused while the token policy is off, for an inactive principal
    and while `MAX_SECRETS` secrets are active (an expired one does not count)."""
    if not store.token_policy()["enabled"]:
        raise store.Invalid("API tokens are disabled in the token policy")
    plain = SECRET_PREFIX + secrets.token_hex(24)
    salt, sid, now = secrets.token_hex(16), secrets.token_hex(32), store._now()
    expires = (datetime.now(timezone.utc) + timedelta(seconds=lifetime)).isoformat(timespec="seconds")
    with store._idb() as c:
        c.execute("begin immediate")  # two creations at once must not both see four active secrets
        p = _service_principal(c, pid)
        if not p["active"]:
            raise store.Invalid("cannot create a secret for an inactive service principal")
        c.execute("delete from oauth_secrets where principal_id=? and expires_at<?", (pid, (datetime.now(timezone.utc) - timedelta(days=KEEP_EXPIRED_DAYS)).isoformat(timespec="seconds")))
        if c.execute("select count(*) from oauth_secrets where principal_id=? and expires_at>=?", (pid, now)).fetchone()[0] >= MAX_SECRETS:
            raise store.Invalid(f"{p['username']} already has {MAX_SECRETS} active secrets. Revoke one first.")
        c.execute("insert into oauth_secrets (id,principal_id,client_id,salt,hash,created_at,created_by,expires_at) values (?,?,?,?,?,?,?,?)",
                  (sid, pid, client_id_of(pid), salt, _digest(salt, plain), now, creator["username"], expires))
        row = c.execute("select * from oauth_secrets where id=?", (sid,)).fetchone()
    return _view(row), plain


def revoke_secret(pid: str, sid: str) -> dict[str, Any]:
    """Delete the secret and every access token it minted. NotFound when it does not exist (a second revoke finds nothing to do)."""
    with store._idb() as c:
        c.execute("begin immediate")
        _service_principal(c, pid)
        r = c.execute("select * from oauth_secrets where id=? and principal_id=?", (sid, pid)).fetchone()
        if r is None:
            raise store.NotFound("secret not found")
        c.execute("delete from tokens where oauth_secret_id=?", (sid,))
        c.execute("delete from oauth_secrets where id=?", (sid,))
    return _view(r)


def authenticate_client(client_id: str, secret: str) -> Authenticated:
    """Check a client id and secret. Every secret of the client id is compared (no early exit, no lookup by hash), and a client id nobody has is hashed against a dummy salt, so
    the time taken says nothing about which part was wrong."""
    normal = client_id.strip().lower()
    if len(secret) > MAX_SECRET_CHARS or not _CLIENT_ID.match(normal):
        _digest(_DUMMY_SALT, secret[:MAX_SECRET_CHARS])
        return Authenticated("unknown_client" if not _CLIENT_ID.match(normal) else "bad_secret", None, None)
    with store._idb() as c:
        rows = c.execute("select * from oauth_secrets where client_id=?", (normal,)).fetchall()
        if not rows:
            _digest(_DUMMY_SALT, secret)
            return Authenticated("unknown_client", None, None)
        match = None
        for r in rows:
            if hmac.compare_digest(_digest(r["salt"], secret), r["hash"]) and match is None:
                match = r
        if match is None:
            return Authenticated("bad_secret", None, rows[0]["principal_id"])
        p = c.execute("select active from principals where id=? and kind='service_principal'", (match["principal_id"],)).fetchone()
    if match["expires_at"] < store._now():
        return Authenticated("expired", _view(match), match["principal_id"])
    if p is None or not p["active"]:
        return Authenticated("inactive", _view(match), match["principal_id"])
    return Authenticated(None, _view(match), match["principal_id"])


def all_apis_scopes() -> list[str]:
    """The scope list an `all-apis` access token carries (see the module docstring)."""
    admin = store.token_policy()["allow_admin_scopes"]
    return [s.id for s in token_scopes.SCOPES if not s.restricted or (admin and s.area == "admin")]


def issue_access_token(secret_id: str, client_ip: str | None) -> dict[str, Any] | None:
    """Mint an access token for the secret that just authenticated: the token response body, or None when the secret was revoked or its principal deactivated in the meantime.
    The checks and the insert share one transaction, so a revoke can never be followed by a token."""
    plain = ACCESS_TOKEN_PREFIX + secrets.token_urlsafe(32)
    scopes = all_apis_scopes()
    now = datetime.now(timezone.utc)
    with store._idb() as c:
        c.execute("begin immediate")
        r = c.execute("select s.*, p.active from oauth_secrets s join principals p on p.id = s.principal_id where s.id=? and p.kind='service_principal'", (secret_id,)).fetchone()
        if r is None or not r["active"] or r["expires_at"] <= now.isoformat(timespec="seconds"):
            return None
        seconds = min(ACCESS_TOKEN_SECONDS, int((datetime.fromisoformat(r["expires_at"]) - now).total_seconds()))
        c.execute("delete from tokens where oauth_secret_id is not null and expires_at<?", ((now - timedelta(days=1)).isoformat(timespec="seconds"),))
        c.execute("insert into tokens (id,principal_id,comment,prefix,hash,created_at,expires_at,scopes,preset,ip_allowlist,environments,rate_class,created_by,oauth_secret_id) "
                  "values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (store._uid(), r["principal_id"], "OAuth access token", ACCESS_TOKEN_PREFIX, store._hash(plain), now.isoformat(timespec="seconds"),
                   (now + timedelta(seconds=seconds)).isoformat(timespec="seconds"), json.dumps(scopes), "oauth", "[]", "[]", "standard", "oauth", secret_id))
        c.execute("update oauth_secrets set last_used_at=?, last_used_ip=? where id=?", (now.isoformat(timespec="seconds"), client_ip, secret_id))
    return {"access_token": plain, "token_type": "Bearer", "expires_in": seconds, "scope": SCOPE}
