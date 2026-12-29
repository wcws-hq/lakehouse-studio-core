# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Credentials, sessions, SSO settings and SSO identities (SQLite, backend/data/auth.sqlite, mode 600).

Users, groups, roles and API tokens stay in the settings store; this file only adds what login needs.
"""
import hashlib
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

from app.account import policies
from app.auth import config

log = logging.getLogger("uvicorn.error")

DB_PATH = config.DATA_DIR / "auth.sqlite"

_SCHEMA = """
create table if not exists credentials (principal_id text primary key, password_hash text not null, updated_at integer not null);
create table if not exists sessions (
    id text primary key, principal_id text not null, created_at integer not null, last_seen integer not null,
    expires_at integer not null, method text not null, user_agent text);
create index if not exists sessions_principal on sessions (principal_id);
create table if not exists kv (key text primary key, value text not null);
create table if not exists identities (
    issuer text not null, subject text not null, principal_id text not null, created_at integer not null,
    primary key (issuer, subject));
create table if not exists mfa_totp (
    principal_id text primary key, secret text not null, confirmed integer not null default 0, last_step integer not null default 0,
    created_at integer not null);
create table if not exists mfa_recovery (
    principal_id text not null, code_hash text not null, used_at integer, primary key (principal_id, code_hash));
create table if not exists passkeys (
    id text primary key, principal_id text not null, credential_id text not null unique, public_key text not null,
    sign_count integer not null, name text not null, created_at integer not null, last_used_at integer);
create index if not exists passkeys_principal on passkeys (principal_id);
create table if not exists saml_connections (id text primary key, data text not null, created_at integer not null, updated_at integer not null);
create table if not exists saml_requests (id text primary key, connection_id text not null, next text not null, nonce text, expires_at integer not null);
create table if not exists saml_assertions (assertion_id text not null, connection_id text not null, expires_at integer not null, primary key (connection_id, assertion_id));
create table if not exists saml_sessions (
    session_id text primary key, connection_id text not null, name_id text not null, name_id_format text, session_index text, created_at integer not null);
create table if not exists password_history (principal_id text not null, password_hash text not null, created_at integer not null);
create index if not exists password_history_principal on password_history (principal_id, created_at);
create table if not exists reset_tokens (
    token_hash text primary key, principal_id text not null, created_at integer not null, expires_at integer not null, used_at integer, ip text);
create index if not exists reset_tokens_principal on reset_tokens (principal_id);
create table if not exists email_changes (
    token_hash text primary key, principal_id text not null, new_email text not null, created_at integer not null, expires_at integer not null, used_at integer);
create index if not exists email_changes_principal on email_changes (principal_id);
create table if not exists trusted_devices (
    id text primary key, principal_id text not null, secret_hash text not null, label text not null, ip text, created_at integer not null,
    expires_at integer not null, last_used_at integer);
create index if not exists trusted_devices_principal on trusted_devices (principal_id);
create table if not exists login_events (
    id integer primary key autoincrement, principal_id text not null, at integer not null, ip text, label text not null, method text not null,
    outcome text not null);
create index if not exists login_events_principal on login_events (principal_id, at);
create table if not exists notices (
    id integer primary key autoincrement, principal_id text not null, kind text not null, message text not null, created_at integer not null, seen_at integer);
create index if not exists notices_principal on notices (principal_id, seen_at);
create table if not exists workspace_visits (principal_id text not null, slug text not null, visited_at integer not null, primary key (principal_id, slug));
create table if not exists workspace_default (principal_id text primary key, slug text not null);
create table if not exists invites (
    id text primary key, token_hash text not null unique, email text not null, role_ids text not null, group_ids text not null, workspaces text not null,
    note text not null default '', created_by text not null, created_by_name text not null, created_at integer not null, expires_at integer not null,
    status text not null default 'pending', last_sent_at integer, email_sent integer not null default 0, send_error text, accepted_at integer, accepted_principal text);
create index if not exists invites_email on invites (email);
create table if not exists familiar_addresses (principal_id text not null, ip text not null, last_success_at integer not null, primary key (principal_id, ip));
"""

_init_lock = threading.Lock()
_initialized = False
_TOUCH_EVERY = 300  # seconds between last_seen writes
_TOUCH_ACTIVE = 30  # seconds between activity writes for requests that change something


def _now() -> int:
    return int(time.time())


def _add_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    have = {r["name"] for r in conn.execute(f"pragma table_info({table})")}
    for name, decl in columns.items():
        if name not in have:
            conn.execute(f"alter table {table} add column {name} {decl}")


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        with _init_lock:
            if not _initialized:
                conn.execute("pragma journal_mode=wal")  # the control plane reads this file for every request, and instances read it too (see stores/workspace.py)
                conn.executescript(_SCHEMA)
                if "email" not in {r["name"] for r in conn.execute("pragma table_info(identities)")}:
                    conn.execute("alter table identities add column email text")
                _add_columns(conn, "credentials", {"must_change": "integer not null default 0"})
                _add_columns(conn, "sessions", {"ip": "text", "active_at": "integer"})
                DB_PATH.chmod(0o600)  # holds password hashes, TOTP secrets and the SSO client secret
                _initialized = True
        yield conn
        conn.commit()
    finally:
        conn.close()


connect = _connect  # the SAML store (app.auth.saml_store) keeps its tables in this same database


# ---------------------------------------------------------------- credentials

def announce_setup() -> None:
    """With sign-in enforced and no password set yet, say how first-run setup is finished (log lines, once per start)."""
    if config.enabled() and not has_any_credentials():
        where = "LAKEHOUSE_SETUP_CODE" if os.environ.get("LAKEHOUSE_SETUP_CODE", "").strip() else str(config.SETUP_CODE_PATH)
        config.setup_code()
        log.warning("First-run setup is pending: open the web app and create the owner password. From a browser on this machine no code is "
                    "needed; from anywhere else enter the setup code kept in %s.", where)


def has_any_credentials() -> bool:
    with _connect() as c:
        return c.execute("select 1 from credentials limit 1").fetchone() is not None


def get_hash(principal_id: str) -> str | None:
    with _connect() as c:
        r = c.execute("select password_hash from credentials where principal_id = ?", (principal_id,)).fetchone()
    return r["password_hash"] if r else None


def set_hash(principal_id: str, password_hash: str) -> None:
    with _connect() as c:
        c.execute("insert into credentials (principal_id, password_hash, updated_at) values (?,?,?) "
                  "on conflict(principal_id) do update set password_hash = excluded.password_hash, updated_at = excluded.updated_at",
                  (principal_id, password_hash, _now()))


def must_change_password(principal_id: str) -> bool:
    with _connect() as c:
        r = c.execute("select must_change from credentials where principal_id = ?", (principal_id,)).fetchone()
    return bool(r and r["must_change"])


def set_must_change(principal_id: str, required: bool) -> bool:
    """False when the user has no local password (nothing to change)."""
    with _connect() as c:
        return c.execute("update credentials set must_change = ? where principal_id = ?", (1 if required else 0, principal_id)).rowcount > 0


def set_password(principal_id: str, password_hash: str, *, must_change: bool = False, history: int = 0) -> None:
    """Store a new password hash, remember the old one for the history rule (the last `history` hashes are kept) and clear or set the forced-change flag."""
    now = _now()
    with _connect() as c:
        old = c.execute("select password_hash from credentials where principal_id = ?", (principal_id,)).fetchone()
        if old and history > 0:
            c.execute("insert into password_history (principal_id, password_hash, created_at) values (?,?,?)", (principal_id, old["password_hash"], now))
        c.execute("insert into credentials (principal_id, password_hash, updated_at, must_change) values (?,?,?,?) "
                  "on conflict(principal_id) do update set password_hash = excluded.password_hash, updated_at = excluded.updated_at, must_change = excluded.must_change",
                  (principal_id, password_hash, now, 1 if must_change else 0))
        c.execute("delete from password_history where principal_id = ? and rowid not in "
                  "(select rowid from password_history where principal_id = ? order by created_at desc, rowid desc limit ?)", (principal_id, principal_id, max(history, 0)))
        c.execute("delete from familiar_addresses where principal_id = ?", (principal_id,))  # whoever knew the old password no longer counts as a known place


def recent_hashes(principal_id: str, limit: int) -> list[str]:
    """The current hash and up to `limit` earlier ones (what a new password may not repeat)."""
    with _connect() as c:
        rows = c.execute("select password_hash from password_history where principal_id = ? order by created_at desc, rowid desc limit ?", (principal_id, max(limit, 0))).fetchall()
        cur = c.execute("select password_hash from credentials where principal_id = ?", (principal_id,)).fetchone()
    return ([cur["password_hash"]] if cur else []) + [r["password_hash"] for r in rows]


def claim_first_credential(principal_id: str, password_hash: str) -> bool:
    """First-run setup: stores the owner's password only if no credential exists yet. False when someone already did."""
    with _connect() as c:
        c.execute("begin immediate")
        if c.execute("select 1 from credentials limit 1").fetchone():
            return False
        c.execute("insert into credentials (principal_id, password_hash, updated_at) values (?,?,?)", (principal_id, password_hash, _now()))
    return True


def release_first_credential(principal_id: str) -> None:
    """Undo `claim_first_credential` when the rest of setup failed, so the person can try again."""
    with _connect() as c:
        c.execute("delete from credentials where principal_id = ?", (principal_id,))


def credentialed_ids() -> set[str]:
    with _connect() as c:
        return {r["principal_id"] for r in c.execute("select principal_id from credentials")}


# ---------------------------------------------------------------- sessions

def session_ref(sid: str) -> str:
    """The public handle of a session: it names the session in the sessions list without being the cookie value."""
    return hashlib.sha256(sid.encode()).hexdigest()[:24]


def create_session(principal_id: str, method: str, user_agent: str | None, ip: str | None = None) -> tuple[str, int]:
    sid, now = secrets.token_urlsafe(32), _now()
    expires = now + min(policies.session_idle_seconds(), policies.session_absolute_seconds())
    with _connect() as c:
        c.execute("delete from sessions where expires_at < ?", (now,))
        c.execute("insert into sessions (id, principal_id, created_at, last_seen, expires_at, method, user_agent, ip, active_at) values (?,?,?,?,?,?,?,?,?)",
                  (sid, principal_id, now, now, expires, method, (user_agent or "")[:200], (ip or "")[:64], now))
    return sid, expires


def _live(r: sqlite3.Row, now: int, idle: int, absolute: int) -> bool:
    return r["expires_at"] >= now and (r["active_at"] or r["last_seen"]) + idle >= now and r["created_at"] + absolute >= now


def session_principal(sid: str, *, active: bool = False) -> str | None:
    """Principal id for a live session; None if unknown, revoked or expired. The idle clock only moves on activity: a request that changes
    something (`active`) or the page's heartbeat (`touch_session`), not on background reads, so a tab left open on a polling page still times out.
    The account's session policy (idle hours, absolute days) applies to sessions that already exist, so shortening it signs out the sessions beyond the new limits."""
    now = _now()
    idle, absolute = policies.session_idle_seconds(), policies.session_absolute_seconds()
    with _connect() as c:
        r = c.execute("select * from sessions where id = ?", (sid,)).fetchone()
        if r is None or not _live(r, now, idle, absolute):
            return None
        if active and now - (r["active_at"] or 0) > _TOUCH_ACTIVE:
            c.execute("update sessions set active_at = ?, last_seen = ?, expires_at = ? where id = ?", (now, now, min(now + idle, r["created_at"] + absolute), sid))
        elif now - r["last_seen"] > _TOUCH_EVERY:
            c.execute("update sessions set last_seen = ? where id = ?", (now, sid))
        return r["principal_id"]


def touch_session(sid: str) -> dict[str, int] | None:
    """The page's heartbeat: the person is here, so the idle clock restarts. Returns the session's timing, or None when it is no longer live."""
    now = _now()
    idle, absolute = policies.session_idle_seconds(), policies.session_absolute_seconds()
    with _connect() as c:
        r = c.execute("select * from sessions where id = ?", (sid,)).fetchone()
        if r is None or not _live(r, now, idle, absolute):
            return None
        c.execute("update sessions set active_at = ?, last_seen = ?, expires_at = ? where id = ?", (now, now, min(now + idle, r["created_at"] + absolute), sid))
    return session_timing(sid)


def session_timing(sid: str) -> dict[str, int] | None:
    now = _now()
    idle, absolute = policies.session_idle_seconds(), policies.session_absolute_seconds()
    with _connect() as c:
        r = c.execute("select * from sessions where id = ?", (sid,)).fetchone()
    if r is None or not _live(r, now, idle, absolute):
        return None
    idle_at, absolute_at = (r["active_at"] or r["last_seen"]) + idle, r["created_at"] + absolute
    return {"now": now, "created_at": r["created_at"], "idle_expires_at": idle_at, "absolute_expires_at": absolute_at, "expires_at": min(idle_at, absolute_at),
            "idle_seconds": idle, "absolute_seconds": absolute}


def list_sessions(principal_id: str) -> list[dict[str, Any]]:
    now = _now()
    idle, absolute = policies.session_idle_seconds(), policies.session_absolute_seconds()
    with _connect() as c:
        rows = c.execute("select * from sessions where principal_id = ? order by coalesce(active_at, last_seen) desc", (principal_id,)).fetchall()
    return [{"sid": r["id"], "ref": session_ref(r["id"]), "ip": r["ip"] or "", "user_agent": r["user_agent"] or "", "method": r["method"], "created_at": r["created_at"],
             "last_active_at": r["active_at"] or r["last_seen"], "expires_at": min((r["active_at"] or r["last_seen"]) + idle, r["created_at"] + absolute)}
            for r in rows if _live(r, now, idle, absolute)]


def revoke_session(sid: str) -> None:
    with _connect() as c:
        c.execute("delete from sessions where id = ?", (sid,))


def revoke_session_ref(principal_id: str, ref: str) -> bool:
    """End one of the person's own sessions by its public handle. False when they have no such session."""
    with _connect() as c:
        for r in c.execute("select id from sessions where principal_id = ?", (principal_id,)).fetchall():
            if secrets.compare_digest(session_ref(r["id"]), ref):
                c.execute("delete from sessions where id = ?", (r["id"],))
                return True
    return False


def revoke_principal_sessions(principal_id: str, keep: str | None = None) -> None:
    with _connect() as c:
        c.execute("delete from sessions where principal_id = ? and id is not ?", (principal_id, keep))


# ---------------------------------------------------------------- small flags

def kv_get(key: str) -> str | None:
    with _connect() as c:
        r = c.execute("select value from kv where key = ?", (key,)).fetchone()
    return r["value"] if r else None


def kv_set(key: str, value: str) -> None:
    with _connect() as c:
        c.execute("insert into kv (key, value) values (?, ?) on conflict(key) do update set value = excluded.value", (key, value))


# ---------------------------------------------------------------- SSO

SSO_DEFAULTS: dict[str, Any] = {
    "enabled": False, "name": "Single sign-on", "issuer": "", "client_id": "", "client_secret": "",
    "scopes": "openid email profile", "groups_claim": "groups", "default_role": "Viewer",
    "role_mapping": {}, "group_mapping": {}, "allowed_domains": [], "auto_create": True,
}


def get_sso() -> dict[str, Any]:
    with _connect() as c:
        r = c.execute("select value from kv where key = 'sso'").fetchone()
    return {**SSO_DEFAULTS, **(json.loads(r["value"]) if r else {})}


def set_sso(values: dict[str, Any]) -> None:
    with _connect() as c:
        c.execute("insert into kv (key, value) values ('sso', ?) on conflict(key) do update set value = excluded.value", (json.dumps(values),))


def find_identity(issuer: str, subject: str) -> str | None:
    with _connect() as c:
        r = c.execute("select principal_id from identities where issuer = ? and subject = ?", (issuer, subject)).fetchone()
    return r["principal_id"] if r else None


def link_identity(issuer: str, subject: str, principal_id: str, email: str | None = None) -> None:
    with _connect() as c:
        c.execute("insert or replace into identities (issuer, subject, principal_id, created_at, email) values (?,?,?,?,?)",
                  (issuer, subject, principal_id, _now(), email))


def list_identities(principal_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute("select issuer, subject, email, created_at from identities where principal_id = ? order by created_at, issuer, subject", (principal_id,)).fetchall()
    return [dict(r) for r in rows]


def unlink_identity(principal_id: str, issuer: str, subject: str) -> bool:
    with _connect() as c:
        return c.execute("delete from identities where principal_id = ? and issuer = ? and subject = ?", (principal_id, issuer, subject)).rowcount > 0


# ---------------------------------------------------------------- second factors

def get_totp(principal_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from mfa_totp where principal_id = ?", (principal_id,)).fetchone()
    return dict(r) if r else None


def put_totp(principal_id: str, sealed_secret: str) -> None:
    """Start (or restart) enrolment: an unconfirmed secret replaces any earlier unconfirmed one. A confirmed secret is never replaced here."""
    with _connect() as c:
        c.execute("insert into mfa_totp (principal_id, secret, confirmed, last_step, created_at) values (?,?,0,0,?) "
                  "on conflict(principal_id) do update set secret = excluded.secret, created_at = excluded.created_at where confirmed = 0",
                  (principal_id, sealed_secret, _now()))


def confirm_totp(principal_id: str, step: int) -> None:
    with _connect() as c:
        c.execute("update mfa_totp set confirmed = 1, last_step = ? where principal_id = ?", (step, principal_id))


def advance_totp_step(principal_id: str, step: int) -> bool:
    """Remember the time step of an accepted code so the same code cannot be used twice. False if it was already used."""
    with _connect() as c:
        return c.execute("update mfa_totp set last_step = ? where principal_id = ? and confirmed = 1 and last_step < ?", (step, principal_id, step)).rowcount > 0


def delete_totp(principal_id: str) -> None:
    with _connect() as c:
        c.execute("delete from mfa_totp where principal_id = ?", (principal_id,))


def replace_recovery_codes(principal_id: str, hashes: list[str]) -> None:
    with _connect() as c:
        c.execute("delete from mfa_recovery where principal_id = ?", (principal_id,))
        c.executemany("insert into mfa_recovery (principal_id, code_hash, used_at) values (?,?,null)", [(principal_id, h) for h in hashes])


def recovery_remaining(principal_id: str) -> int:
    with _connect() as c:
        return c.execute("select count(*) from mfa_recovery where principal_id = ? and used_at is null", (principal_id,)).fetchone()[0]


def use_recovery_code(principal_id: str, code_hash: str) -> bool:
    with _connect() as c:
        return c.execute("update mfa_recovery set used_at = ? where principal_id = ? and code_hash = ? and used_at is null",
                         (_now(), principal_id, code_hash)).rowcount > 0


def add_passkey(principal_id: str, credential_id: str, public_key: str, sign_count: int, name: str) -> dict[str, Any]:
    pid = secrets.token_hex(6)
    with _connect() as c:
        c.execute("insert into passkeys (id, principal_id, credential_id, public_key, sign_count, name, created_at) values (?,?,?,?,?,?,?)",
                  (pid, principal_id, credential_id, public_key, sign_count, name, _now()))
    return {"id": pid, "name": name}


def list_passkeys(principal_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute("select id, credential_id, public_key, sign_count, name, created_at, last_used_at from passkeys where principal_id = ? order by created_at",
                         (principal_id,)).fetchall()
    return [dict(r) for r in rows]


def find_passkey(credential_id: str) -> dict[str, Any] | None:
    """The registered passkey with this credential id (any person's): what a sign-in without a typed username starts from."""
    with _connect() as c:
        r = c.execute("select id, principal_id, credential_id, public_key, sign_count, name from passkeys where credential_id = ?", (credential_id,)).fetchone()
    return dict(r) if r else None


def touch_passkey(row_id: str, sign_count: int) -> None:
    with _connect() as c:
        c.execute("update passkeys set sign_count = ?, last_used_at = ? where id = ?", (sign_count, _now(), row_id))


def delete_passkey(principal_id: str, row_id: str) -> bool:
    with _connect() as c:
        return c.execute("delete from passkeys where id = ? and principal_id = ?", (row_id, principal_id)).rowcount > 0


def mfa_enabled(principal_id: str) -> bool:
    """True when signing in with a password needs a second step: a confirmed authenticator app or at least one passkey."""
    with _connect() as c:
        return (c.execute("select 1 from mfa_totp where principal_id = ? and confirmed = 1", (principal_id,)).fetchone() is not None
                or c.execute("select 1 from passkeys where principal_id = ? limit 1", (principal_id,)).fetchone() is not None)


def clear_mfa(principal_id: str) -> None:
    with _connect() as c:
        for table in ("mfa_totp", "mfa_recovery", "passkeys", "trusted_devices"):  # a trusted device exists only to skip the factor that is now gone
            c.execute(f"delete from {table} where principal_id = ?", (principal_id,))


def purge_principal(principal_id: str) -> None:
    """Everything sign-in related for a deleted principal."""
    with _connect() as c:
        for table in ("credentials", "sessions", "mfa_totp", "mfa_recovery", "passkeys", "identities", "password_history", "reset_tokens", "email_changes", "trusted_devices",
                      "login_events", "familiar_addresses", "notices", "workspace_visits", "workspace_default"):
            c.execute(f"delete from {table} where principal_id = ?", (principal_id,))


def last_seen_by_principal() -> dict[str, int]:
    """Epoch seconds of each principal's latest successful sign-in or session activity (the access review's "last used")."""
    with _connect() as c:
        out = {r["principal_id"]: r["at"] for r in c.execute("select principal_id, max(coalesce(active_at, last_seen)) at from sessions group by principal_id")}
        for r in c.execute("select principal_id, max(at) at from login_events where outcome = 'success' group by principal_id"):
            out[r["principal_id"]] = max(out.get(r["principal_id"], 0), r["at"])
    return out


# ---------------------------------------------------------------- trusted devices

def add_trusted_device(principal_id: str, secret: str, label: str, ip: str | None, seconds: int) -> str:
    did, now = secrets.token_hex(8), _now()
    with _connect() as c:
        c.execute("delete from trusted_devices where expires_at < ?", (now,))
        c.execute("insert into trusted_devices (id, principal_id, secret_hash, label, ip, created_at, expires_at) values (?,?,?,?,?,?,?)",
                  (did, principal_id, hashlib.sha256(secret.encode()).hexdigest(), label, (ip or "")[:64], now, now + seconds))
    return did


def use_trusted_device(principal_id: str, device_id: str, secret: str) -> bool:
    """True when this device is still trusted for this person; records the use."""
    now = _now()
    with _connect() as c:
        r = c.execute("select * from trusted_devices where id = ? and principal_id = ?", (device_id, principal_id)).fetchone()
        if r is None or r["expires_at"] < now or not secrets.compare_digest(r["secret_hash"], hashlib.sha256(secret.encode()).hexdigest()):
            return False
        c.execute("update trusted_devices set last_used_at = ? where id = ?", (now, device_id))
    return True


def list_trusted_devices(principal_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute("select id, label, ip, created_at, expires_at, last_used_at from trusted_devices where principal_id = ? and expires_at >= ? order by created_at desc",
                         (principal_id, _now())).fetchall()
    return [dict(r) for r in rows]


def revoke_trusted_device(principal_id: str, device_id: str) -> bool:
    with _connect() as c:
        return c.execute("delete from trusted_devices where id = ? and principal_id = ?", (device_id, principal_id)).rowcount > 0


def revoke_trusted_devices(principal_id: str) -> None:
    with _connect() as c:
        c.execute("delete from trusted_devices where principal_id = ?", (principal_id,))


# ---------------------------------------------------------------- sign-in history and notices

LOGIN_EVENTS_KEPT = 50
NOTICES_KEPT = 20


def record_login(principal_id: str, label: str, ip: str | None, method: str, outcome: str) -> bool:
    """Write one sign-in attempt of a known account. For a success, True when this device (browser and system) has not signed in to this account
    before while earlier sign-ins exist: the caller then raises a "new sign-in" notice."""
    now = _now()
    with _connect() as c:
        seen = c.execute("select count(*) from login_events where principal_id = ? and outcome = 'success'", (principal_id,)).fetchone()[0]
        known = c.execute("select 1 from login_events where principal_id = ? and outcome = 'success' and label = ? limit 1", (principal_id, label)).fetchone()
        c.execute("insert into login_events (principal_id, at, ip, label, method, outcome) values (?,?,?,?,?,?)", (principal_id, now, (ip or "")[:64], label, method, outcome))
        c.execute("delete from login_events where principal_id = ? and id not in (select id from login_events where principal_id = ? order by id desc limit ?)",
                  (principal_id, principal_id, LOGIN_EVENTS_KEPT))
    return outcome == "success" and seen > 0 and known is None


def recent_logins(principal_id: str, limit: int = 10) -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute("select at, label, ip, method, outcome from login_events where principal_id = ? order by id desc limit ?", (principal_id, limit)).fetchall()
    return [dict(r) for r in rows]


def last_login_at(principal_id: str) -> int | None:
    with _connect() as c:
        r = c.execute("select max(at) as at from login_events where principal_id = ? and outcome = 'success'", (principal_id,)).fetchone()
    return r["at"] if r else None


def account_status() -> tuple[set[str], set[str], dict[str, int]]:
    """(ids with a second factor, ids who must change their password, last successful sign-in by id) for every account, from three queries: what the admin user list needs,
    instead of `mfa_enabled`, `must_change_password` and `last_login_at` once per person (three connections each)."""
    with _connect() as c:
        mfa = {r[0] for r in c.execute("select principal_id from mfa_totp where confirmed = 1 union select principal_id from passkeys")}
        must = {r[0] for r in c.execute("select principal_id from credentials where must_change")}
        last = {r[0]: r[1] for r in c.execute("select principal_id, max(at) from login_events where outcome = 'success' group by principal_id")}
    return mfa, must, last


FAMILIAR_DAYS = 30
FAMILIAR_KEPT = 20


def remember_address(principal_id: str, ip: str | None) -> None:
    """A successful sign-in came from this address. Kept apart from `login_events` (whose rows failed attempts push out) so someone guessing passwords cannot erase it."""
    if not ip:
        return
    now = _now()
    with _connect() as c:
        c.execute("insert into familiar_addresses (principal_id, ip, last_success_at) values (?,?,?) "
                  "on conflict(principal_id, ip) do update set last_success_at = excluded.last_success_at", (principal_id, ip[:64], now))
        c.execute("delete from familiar_addresses where principal_id = ? and ip not in "
                  "(select ip from familiar_addresses where principal_id = ? order by last_success_at desc limit ?)", (principal_id, principal_id, FAMILIAR_KEPT))


def familiar_address(principal_id: str, ip: str | None) -> bool:
    """True when this person signed in successfully from this address within the last FAMILIAR_DAYS days and has not changed the password since."""
    if not ip:
        return False
    with _connect() as c:
        return c.execute("select 1 from familiar_addresses where principal_id = ? and ip = ? and last_success_at >= ?",
                         (principal_id, ip[:64], _now() - FAMILIAR_DAYS * 86400)).fetchone() is not None


def add_notice(principal_id: str, kind: str, message: str) -> None:
    with _connect() as c:
        c.execute("insert into notices (principal_id, kind, message, created_at) values (?,?,?,?)", (principal_id, kind, message[:300], _now()))
        c.execute("delete from notices where principal_id = ? and id not in (select id from notices where principal_id = ? order by id desc limit ?)",
                  (principal_id, principal_id, NOTICES_KEPT))


def unseen_notices(principal_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute("select id, message, created_at from notices where principal_id = ? and seen_at is null order by id", (principal_id,)).fetchall()
    return [dict(r) for r in rows]


def mark_notices_seen(principal_id: str, ids: list[int]) -> None:
    with _connect() as c:
        c.executemany("update notices set seen_at = ? where id = ? and principal_id = ?", [(_now(), i, principal_id) for i in ids])


# ---------------------------------------------------------------- password reset tokens

def create_reset_token(principal_id: str, token_hash: str, seconds: int, ip: str | None) -> None:
    """Only the newest link of a person works: earlier unused ones are voided."""
    now = _now()
    with _connect() as c:
        c.execute("delete from reset_tokens where expires_at < ? or principal_id = ?", (now - 86400, principal_id))
        c.execute("insert into reset_tokens (token_hash, principal_id, created_at, expires_at, ip) values (?,?,?,?,?)", (token_hash, principal_id, now, now + seconds, (ip or "")[:64]))


def peek_reset_token(token_hash: str) -> str | None:
    """The principal a still-valid reset token belongs to, without using it."""
    with _connect() as c:
        r = c.execute("select principal_id from reset_tokens where token_hash = ? and used_at is null and expires_at >= ?", (token_hash, _now())).fetchone()
    return r["principal_id"] if r else None


def consume_reset_token(token_hash: str) -> str | None:
    """Use the token (once): the principal id, or None when it is unknown, used or expired."""
    now = _now()
    with _connect() as c:
        c.execute("begin immediate")
        r = c.execute("select principal_id from reset_tokens where token_hash = ? and used_at is null and expires_at >= ?", (token_hash, now)).fetchone()
        if r is None:
            return None
        c.execute("update reset_tokens set used_at = ? where token_hash = ?", (now, token_hash))
    return r["principal_id"]


# ---------------------------------------------------------------- email change tokens

def create_email_change(principal_id: str, token_hash: str, new_email: str, seconds: int) -> None:
    """A pending change of sign-in email, confirmed from the new address. Only the newest request of a person counts."""
    now = _now()
    with _connect() as c:
        c.execute("delete from email_changes where expires_at < ? or principal_id = ?", (now - 86400, principal_id))
        c.execute("insert into email_changes (token_hash, principal_id, new_email, created_at, expires_at) values (?,?,?,?,?)", (token_hash, principal_id, new_email, now, now + seconds))


def consume_email_change(token_hash: str, principal_id: str) -> str | None:
    """Use the token (once) for this person: the new email, or None when it is unknown, theirs no longer, used or expired."""
    now = _now()
    with _connect() as c:
        c.execute("begin immediate")
        r = c.execute("select new_email from email_changes where token_hash = ? and principal_id = ? and used_at is null and expires_at >= ?", (token_hash, principal_id, now)).fetchone()
        if r is None:
            return None
        c.execute("update email_changes set used_at = ? where token_hash = ?", (now, token_hash))
    return r["new_email"]


# ---------------------------------------------------------------- workspace choice

def record_visit(principal_id: str, slug: str) -> None:
    with _connect() as c:
        c.execute("insert into workspace_visits (principal_id, slug, visited_at) values (?,?,?) on conflict(principal_id, slug) do update set visited_at = excluded.visited_at",
                  (principal_id, slug, _now()))


def workspace_visits(principal_id: str) -> dict[str, int]:
    with _connect() as c:
        return {r["slug"]: r["visited_at"] for r in c.execute("select slug, visited_at from workspace_visits where principal_id = ?", (principal_id,))}


def get_default_workspace(principal_id: str) -> str | None:
    with _connect() as c:
        r = c.execute("select slug from workspace_default where principal_id = ?", (principal_id,)).fetchone()
    return r["slug"] if r else None


def set_default_workspace(principal_id: str, slug: str | None) -> None:
    with _connect() as c:
        if slug is None:
            c.execute("delete from workspace_default where principal_id = ?", (principal_id,))
        else:
            c.execute("insert into workspace_default (principal_id, slug) values (?,?) on conflict(principal_id) do update set slug = excluded.slug", (principal_id, slug))


# ---------------------------------------------------------------- invitations

def create_invite(row: dict[str, Any]) -> None:
    with _connect() as c:
        c.execute("insert into invites (id, token_hash, email, role_ids, group_ids, workspaces, note, created_by, created_by_name, created_at, expires_at) values (?,?,?,?,?,?,?,?,?,?,?)",
                  (row["id"], row["token_hash"], row["email"], json.dumps(row["role_ids"]), json.dumps(row["group_ids"]), json.dumps(row["workspaces"]), row["note"],
                   row["created_by"], row["created_by_name"], row["created_at"], row["expires_at"]))


def _invite(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    for key in ("role_ids", "group_ids", "workspaces"):
        d[key] = json.loads(d[key])
    d["email_sent"] = bool(d["email_sent"])
    if d["status"] == "pending" and d["expires_at"] < _now():
        d["status"] = "expired"
    return d


def get_invite(invite_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from invites where id = ?", (invite_id,)).fetchone()
    return _invite(r) if r else None


def invite_by_token(token_hash: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from invites where token_hash = ?", (token_hash,)).fetchone()
    return _invite(r) if r else None


def list_invites(status: str | None = None) -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute("select * from invites order by created_at desc, rowid desc limit 1000").fetchall()
    out = [_invite(r) for r in rows]
    return [i for i in out if status is None or i["status"] == status]


def pending_invites_for(email: str) -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute("select * from invites where email = ? and status = 'pending' and expires_at >= ? order by created_at", (email.lower(), _now())).fetchall()
    return [_invite(r) for r in rows]


def rotate_invite(invite_id: str, token_hash: str, expires_at: int) -> bool:
    with _connect() as c:
        return c.execute("update invites set token_hash = ?, expires_at = ?, email_sent = 0, send_error = null where id = ? and status = 'pending'",
                         (token_hash, expires_at, invite_id)).rowcount > 0


def note_invite_sent(invite_id: str, sent: bool, error: str | None) -> None:
    with _connect() as c:
        c.execute("update invites set last_sent_at = ?, email_sent = ?, send_error = ? where id = ?", (_now(), 1 if sent else 0, (error or None) and str(error)[:300], invite_id))


def revoke_invite(invite_id: str) -> bool:
    with _connect() as c:
        return c.execute("update invites set status = 'revoked' where id = ? and status = 'pending'", (invite_id,)).rowcount > 0


def accept_invite(invite_id: str, principal_id: str) -> bool:
    """Mark a pending, unexpired invite accepted (once). False when someone else got there first."""
    with _connect() as c:
        return c.execute("update invites set status = 'accepted', accepted_at = ?, accepted_principal = ? where id = ? and status = 'pending' and expires_at >= ?",
                         (_now(), principal_id, invite_id, _now())).rowcount > 0


# ---------------------------------------------------------------- login throttle (in memory)

_fails: dict[str, list[float]] = {}
_fails_lock = threading.Lock()
THROTTLE_WINDOW = 600
THROTTLE_MAX = 8
THROTTLE_MAX_KEYS = 20000  # attackers choose the usernames in keys, so the table must not grow with them


def throttled(key: str, limit: int = THROTTLE_MAX) -> int:
    """Seconds until another attempt is allowed, or 0."""
    now = time.monotonic()
    with _fails_lock:
        recent = [t for t in _fails.get(key, []) if now - t < THROTTLE_WINDOW]
        return int(THROTTLE_WINDOW - (now - recent[0])) + 1 if len(recent) >= limit else 0


def record_failure(key: str) -> None:
    now = time.monotonic()
    with _fails_lock:
        if key not in _fails and len(_fails) >= THROTTLE_MAX_KEYS:
            for k in [k for k, v in _fails.items() if not v or now - v[-1] >= THROTTLE_WINDOW] or [next(iter(_fails))]:
                del _fails[k]
        _fails[key] = [t for t in _fails.get(key, []) if now - t < THROTTLE_WINDOW] + [now]


def clear_failures(key: str) -> None:
    with _fails_lock:
        _fails.pop(key, None)
