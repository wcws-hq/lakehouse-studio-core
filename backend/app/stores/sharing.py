# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Delta Sharing provider store: shares, shared tables, recipients, their tokens and grants, and the recipient activity log.

Per environment (`sharing.sqlite` in the state directory). Bearer tokens are never stored: only the SHA-256 of the token, a
short display hint (its last four characters, shown once the credential was downloaded), the expiry and the revocation time. Until
the recipient opens its activation link the token exists only sealed under the link's secret (see app.sharing.activation); the table
`activations` keeps that sealed copy, a hash of the secret and the link's own expiry. Names are unique ignoring case because the
protocol treats share, schema and table names as case-insensitive.
"""
import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Collection, Iterator

from app.paths import data_file

ACTIVITY_KEEP = 100_000
TEST_TOKEN_MINUTES = 5

_SCHEMA = """
create table if not exists shares (
  id text primary key, name text not null unique collate nocase, comment text not null default '',
  created_at text not null, created_by text not null, updated_at text not null
);
create table if not exists share_tables (
  id text primary key, share_id text not null references shares(id) on delete cascade,
  schema_name text not null collate nocase, name text not null collate nocase,
  catalog text not null, source_schema text not null, source_table text not null, engine text not null default 'duckdb',
  history integer not null default 0, added_at text not null, added_by text not null, table_uid text,
  unique (share_id, schema_name, name)
);
create table if not exists recipients (
  id text primary key, name text not null unique collate nocase, comment text not null default '',
  token_days integer, ip_allow text not null default '[]',
  created_at text not null, created_by text not null, updated_at text not null
);
create table if not exists tokens (
  id text primary key, recipient_id text not null references recipients(id) on delete cascade,
  hash text not null unique, hint text not null, purpose text not null default 'recipient',
  created_at text not null, expires_at text, revoked_at text
);
create index if not exists tokens_recipient on tokens(recipient_id);
create table if not exists activations (
  id text primary key, recipient_id text not null references recipients(id) on delete cascade,
  token_id text not null unique references tokens(id) on delete cascade,
  secret_hash text not null unique, sealed text not null,
  created_at text not null, created_by text not null, expires_at text not null,
  used_at text, superseded_at text, expired_noted_at text, replay_noted_at text
);
create index if not exists activations_recipient on activations(recipient_id);
create table if not exists grants (
  share_id text not null references shares(id) on delete cascade,
  recipient_id text not null references recipients(id) on delete cascade,
  granted_at text not null, granted_by text not null,
  primary key (share_id, recipient_id)
);
create index if not exists grants_recipient on grants(recipient_id);
create table if not exists activity (
  id integer primary key autoincrement, ts text not null, recipient_id text, recipient text not null,
  share text, schema_name text, table_name text, operation text not null, status integer not null,
  rows integer not null default 0, files integer not null default 0, bytes integer not null default 0,
  ip text, note text not null default ''
);
create index if not exists activity_ts on activity(ts);
create index if not exists activity_recipient on activity(recipient_id, ts);
"""


class StoreError(Exception):
    """A rule of the sharing model was broken; `status` is the HTTP status the API answers with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    c = sqlite3.connect(data_file("sharing.sqlite"), timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("pragma foreign_keys = on")
    c.executescript(_SCHEMA)
    if "table_uid" not in {r[1] for r in c.execute("pragma table_info(share_tables)")}:  # a database made before shared tables were bound to the table they were made of
        try:
            c.execute("alter table share_tables add column table_uid text")
        except sqlite3.OperationalError:  # another connection added it first
            pass
    try:
        yield c
        c.commit()
    finally:
        c.close()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def _uid() -> str:
    return str(uuid.uuid4())


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def expired(expires_at: str | None) -> bool:
    return bool(expires_at) and datetime.fromisoformat(expires_at) <= _now()  # type: ignore[arg-type]


def iso_z(value: str) -> str:
    """A stored timestamp as the profile file writes it (UTC, milliseconds, `Z`)."""
    return datetime.fromisoformat(value).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


# ---------- shares ----------

def list_shares() -> list[dict[str, Any]]:
    with _db() as c:
        return [dict(r) for r in c.execute(
            "select s.*, (select count(*) from share_tables t where t.share_id = s.id) as tables, "
            "(select count(*) from grants g where g.share_id = s.id) as recipients from shares s order by s.name, s.id")]


def get_share(share_id: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from shares where id = ?", (share_id,)).fetchone()
    if r is None:
        raise StoreError("share not found", 404)
    return dict(r)


def share_by_name(name: str) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from shares where name = ?", (name,)).fetchone()
    return dict(r) if r else None


def create_share(name: str, comment: str, by: str) -> dict[str, Any]:
    now = _iso(_now())
    sid = _uid()
    try:
        with _db() as c:
            c.execute("insert into shares (id, name, comment, created_at, created_by, updated_at) values (?,?,?,?,?,?)", (sid, name, comment, now, by, now))
    except sqlite3.IntegrityError:
        raise StoreError(f"a share named {name} already exists", 409) from None
    return get_share(sid)


def update_share(share_id: str, name: str | None, comment: str | None) -> dict[str, Any]:
    cur = get_share(share_id)
    try:
        with _db() as c:
            c.execute("update shares set name = ?, comment = ?, updated_at = ? where id = ?",
                      (cur["name"] if name is None else name, cur["comment"] if comment is None else comment, _iso(_now()), share_id))
    except sqlite3.IntegrityError:
        raise StoreError(f"a share named {name} already exists", 409) from None
    return get_share(share_id)


def delete_share(share_id: str) -> dict[str, Any]:
    cur = get_share(share_id)
    with _db() as c:
        c.execute("delete from shares where id = ?", (share_id,))
    return cur


# ---------- shared tables ----------

def share_tables(share_id: str) -> list[dict[str, Any]]:
    with _db() as c:
        return [{**dict(r), "history": bool(r["history"])} for r in c.execute("select * from share_tables where share_id = ? order by schema_name, name, id", (share_id,))]


def get_share_table(share_id: str, table_id: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from share_tables where share_id = ? and id = ?", (share_id, table_id)).fetchone()
    if r is None:
        raise StoreError("table is not in this share", 404)
    return {**dict(r), "history": bool(r["history"])}


def share_table_by_id(table_id: str) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from share_tables where id = ?", (table_id,)).fetchone()
    return {**dict(r), "history": bool(r["history"])} if r else None


def find_share_table(share_id: str, schema: str, name: str) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from share_tables where share_id = ? and schema_name = ? and name = ?", (share_id, schema, name)).fetchone()
    return {**dict(r), "history": bool(r["history"])} if r else None


def add_share_table(share_id: str, *, schema_name: str, name: str, catalog: str, source_schema: str, source_table: str, engine: str,
                    history: bool, by: str, table_uid: str | None = None) -> dict[str, Any]:
    get_share(share_id)
    tid = _uid()
    try:
        with _db() as c:
            c.execute("insert into share_tables (id, share_id, schema_name, name, catalog, source_schema, source_table, engine, history, added_at, added_by, table_uid) "
                      "values (?,?,?,?,?,?,?,?,?,?,?,?)", (tid, share_id, schema_name, name, catalog, source_schema, source_table, engine, int(history), _iso(_now()), by, table_uid))
            c.execute("update shares set updated_at = ? where id = ?", (_iso(_now()), share_id))
    except sqlite3.IntegrityError:
        raise StoreError(f"this share already has a table {schema_name}.{name}", 409) from None
    return get_share_table(share_id, tid)


def bind_table_uid(table_id: str, table_uid: str) -> None:
    """Remember which table a shared name stands for when that is not yet known (rows made before the binding existed): the first one served."""
    with _db() as c:
        c.execute("update share_tables set table_uid = ? where id = ? and table_uid is null", (table_uid, table_id))


def set_history(share_id: str, table_id: str, history: bool) -> dict[str, Any]:
    get_share_table(share_id, table_id)
    with _db() as c:
        c.execute("update share_tables set history = ? where id = ?", (int(history), table_id))
    return get_share_table(share_id, table_id)


def remove_share_table(share_id: str, table_id: str) -> dict[str, Any]:
    cur = get_share_table(share_id, table_id)
    with _db() as c:
        if not c.execute("delete from share_tables where id = ?", (table_id,)).rowcount:  # a second request that raced this one
            raise StoreError("that table is not in this share", 404)
        c.execute("update shares set updated_at = ? where id = ?", (_iso(_now()), share_id))
    return cur


# ---------- recipients ----------

def _recipient(r: sqlite3.Row) -> dict[str, Any]:
    return {**dict(r), "ip_allow": json.loads(r["ip_allow"])}


def _activation_state(a: sqlite3.Row | None) -> dict[str, Any]:
    """Where the credential of a token stands: `pending` (link not yet opened), `activated` (downloaded), `expired` (link ran out unused), `cancelled` (token revoked or replaced
    before download) or `legacy` (a token made before activation links existed: it was handed out directly and works as before)."""
    if a is None:
        return {"state": "legacy", "created_at": None, "expires_at": None, "activated_at": None}
    state = "activated" if a["used_at"] else "cancelled" if a["superseded_at"] else "expired" if expired(a["expires_at"]) else "pending"
    return {"state": state, "created_at": a["created_at"], "expires_at": a["expires_at"], "activated_at": a["used_at"]}


def _token_state(t: sqlite3.Row | None, a: sqlite3.Row | None = None) -> dict[str, Any]:
    if t is None:
        return {"status": "none", "hint": None, "created_at": None, "expires_at": None, "activation": None}
    status = "revoked" if t["revoked_at"] else "expired" if expired(t["expires_at"]) else "active"
    activation = _activation_state(a)
    # The last characters of a token nobody downloaded yet are part of a secret nobody holds, so they are not shown.
    hint = t["hint"] if activation["state"] in ("activated", "legacy") else None
    return {"status": status, "hint": hint, "created_at": t["created_at"], "expires_at": t["expires_at"], "revoked_at": t["revoked_at"], "activation": activation}


def _latest_token(c: sqlite3.Connection, recipient_id: str) -> sqlite3.Row | None:
    return c.execute("select * from tokens where recipient_id = ? and purpose = 'recipient' order by created_at desc, rowid desc limit 1", (recipient_id,)).fetchone()


_RECIPIENT_SQL = ("select r.*, (select count(*) from grants g where g.recipient_id = r.id) as shares, "
                  "(select max(ts) from activity a where a.recipient_id = r.id) as last_active from recipients r")


def _live_tokens(c: sqlite3.Connection, recipient_id: str) -> list[sqlite3.Row]:
    """The recipient's tokens that work right now, oldest first (two at most: the active one and a rotated one that has not yet expired)."""
    rows = c.execute("select id, expires_at from tokens where recipient_id = ? and purpose = 'recipient' and revoked_at is null order by created_at, rowid", (recipient_id,)).fetchall()
    return [t for t in rows if not expired(t["expires_at"])]


def _full(c: sqlite3.Connection, r: sqlite3.Row) -> dict[str, Any]:
    latest = _latest_token(c, r["id"])
    token = _token_state(latest, c.execute("select * from activations where token_id = ?", (latest["id"],)).fetchone() if latest is not None else None)
    rotated = [t for t in _live_tokens(c, r["id"]) if latest is None or t["id"] != latest["id"]]
    token["rotated"] = {"expires_at": rotated[0]["expires_at"]} if rotated else None  # an earlier token that still works after a rotation with a grace period
    return {**_recipient(r), "shares": r["shares"], "last_active": r["last_active"], "token": token}


def list_recipients() -> list[dict[str, Any]]:
    with _db() as c:
        return [_full(c, r) for r in c.execute(f"{_RECIPIENT_SQL} order by r.name, r.id").fetchall()]


def get_recipient(recipient_id: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute(f"{_RECIPIENT_SQL} where r.id = ?", (recipient_id,)).fetchone()
        if r is None:
            raise StoreError("recipient not found", 404)
        return _full(c, r)


def create_recipient(name: str, comment: str, token_days: int | None, ip_allow: list[str], by: str) -> dict[str, Any]:
    now = _iso(_now())
    rid = _uid()
    try:
        with _db() as c:
            c.execute("insert into recipients (id, name, comment, token_days, ip_allow, created_at, created_by, updated_at) values (?,?,?,?,?,?,?,?)",
                      (rid, name, comment, token_days, json.dumps(ip_allow), now, by, now))
    except sqlite3.IntegrityError:
        raise StoreError(f"a recipient named {name} already exists", 409) from None
    return get_recipient(rid)


def update_recipient(recipient_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    cur = get_recipient(recipient_id)
    merged = {**cur, **fields}
    try:
        with _db() as c:
            c.execute("update recipients set name = ?, comment = ?, token_days = ?, ip_allow = ?, updated_at = ? where id = ?",
                      (merged["name"], merged["comment"], merged["token_days"], json.dumps(merged["ip_allow"]), _iso(_now()), recipient_id))
    except sqlite3.IntegrityError:
        raise StoreError(f"a recipient named {merged['name']} already exists", 409) from None
    return get_recipient(recipient_id)


def delete_recipient(recipient_id: str) -> dict[str, Any]:
    cur = get_recipient(recipient_id)
    with _db() as c:
        c.execute("delete from recipients where id = ?", (recipient_id,))
    return cur


# ---------- tokens ----------

def _drop_undelivered(c: sqlite3.Connection, recipient_id: str, now: datetime) -> None:
    """End the recipient's tokens whose credential was never downloaded (the link is unused, expired or not): nobody knows them, so a newer one replaces them at once and they never count
    as a second live token. Their links stop working and their sealed copies are wiped."""
    stamp = _iso(now)
    c.execute("update tokens set revoked_at = ? where revoked_at is null and id in (select token_id from activations where recipient_id = ? and used_at is null and superseded_at is null)",
              (stamp, recipient_id))
    c.execute("update activations set superseded_at = ?, sealed = '' where recipient_id = ? and used_at is null and superseded_at is null", (stamp, recipient_id))


def _insert_token(c: sqlite3.Connection, recipient_id: str, token: str, purpose: str, now: datetime, expires: str | None, activation: dict[str, Any] | None) -> str:
    tid = _uid()
    c.execute("insert into tokens (id, recipient_id, hash, hint, purpose, created_at, expires_at) values (?,?,?,?,?,?,?)",
              (tid, recipient_id, hash_token(token), token[-4:], purpose, _iso(now), expires))
    if activation is not None:
        c.execute("insert into activations (id, recipient_id, token_id, secret_hash, sealed, created_at, created_by, expires_at) values (?,?,?,?,?,?,?,?)",
                  (_uid(), recipient_id, tid, activation["secret_hash"], activation["sealed"], _iso(now), activation["by"], _iso(now + timedelta(days=activation["days"]))))
    return tid


def issue_token(recipient_id: str, token: str, days: int | None, *, purpose: str = "recipient", previous_expire_seconds: int = 0, activation: dict[str, Any] | None = None) -> dict[str, Any]:
    """Store the hash of `token`. A recipient token comes with an `activation` (`secret_hash`, `sealed` token, `days` the link lives, `by`): nobody sees the token until the link is
    opened. It replaces the recipient's earlier tokens in the same transaction: they are revoked, or with `previous_expire_seconds` they keep working until then (a rotation with a
    grace period; at most one earlier token may be alive, so a second rotation waits for the first to end or ends it at once). A token whose link was never used is replaced
    at once whatever the grace period. A test token has no activation."""
    get_recipient(recipient_id)
    if (purpose == "recipient") != (activation is not None):
        raise ValueError("a recipient token is issued with an activation link and a test token without one")
    now = _now()
    expires = _iso(now + timedelta(days=days)) if days else None
    if purpose == "test":
        expires = _iso(now + timedelta(minutes=TEST_TOKEN_MINUTES))
    with _db() as c:
        if purpose == "recipient":
            _drop_undelivered(c, recipient_id, now)
            live = _live_tokens(c, recipient_id)
            if previous_expire_seconds > 0 and len(live) > 1:
                raise StoreError(f"This recipient still has a rotated token that works until {live[0]['expires_at'] or 'it is revoked'}. Wait for it to expire, "
                                 "or rotate again with the current token expiring at once.", 409)
            if previous_expire_seconds > 0:
                grace = _iso(now + timedelta(seconds=previous_expire_seconds))
                for t in live:
                    if t["expires_at"] is None or t["expires_at"] > grace:
                        c.execute("update tokens set expires_at = ? where id = ?", (grace, t["id"]))
            else:
                c.execute("update tokens set revoked_at = ? where recipient_id = ? and purpose = 'recipient' and revoked_at is null", (_iso(now), recipient_id))
        tid = _insert_token(c, recipient_id, token, purpose, now, expires, activation)
    return {"id": tid, "expires_at": expires}


def reissue_activation(recipient_id: str, token: str, days: int | None, activation: dict[str, Any]) -> dict[str, Any]:
    """A new token and link in place of a link nobody used (still pending, or expired). The recipient's other tokens are not touched. 409 when the credential was already
    downloaded or revoked: rotate the token instead."""
    get_recipient(recipient_id)
    now = _now()
    with _db() as c:
        if not c.execute("select 1 from activations where recipient_id = ? and used_at is null and superseded_at is null", (recipient_id,)).fetchone():
            raise StoreError("This recipient has no unused activation link to re-issue: its credential was already downloaded or its token revoked. Rotate the token to issue a new link.", 409)
        _drop_undelivered(c, recipient_id, now)
        tid = _insert_token(c, recipient_id, token, "recipient", now, _iso(now + timedelta(days=days)) if days else None, activation)
        expires = c.execute("select expires_at from tokens where id = ?", (tid,)).fetchone()["expires_at"]
    return {"id": tid, "expires_at": expires}


def revoke_tokens(recipient_id: str, purpose: str | None = "recipient") -> int:
    get_recipient(recipient_id)
    now = _iso(_now())
    with _db() as c:
        if purpose is None:
            n = c.execute("update tokens set revoked_at = ? where recipient_id = ? and revoked_at is null", (now, recipient_id)).rowcount
        else:
            n = c.execute("update tokens set revoked_at = ? where recipient_id = ? and purpose = ? and revoked_at is null", (now, recipient_id, purpose)).rowcount
        if purpose in (None, "recipient"):
            c.execute("update activations set superseded_at = ?, sealed = '' where recipient_id = ? and used_at is null and superseded_at is null", (now, recipient_id))
    return n


# ---------- activation links ----------

def find_activation(secret_hash: str) -> dict[str, Any] | None:
    """{"activation", "token", "recipient"} for the link whose secret has this hash, in any state (the caller decides), else None."""
    with _db() as c:
        a = c.execute("select * from activations where secret_hash = ?", (secret_hash,)).fetchone()
        if a is None:
            return None
        t = c.execute("select * from tokens where id = ?", (a["token_id"],)).fetchone()
        r = c.execute("select * from recipients where id = ?", (a["recipient_id"],)).fetchone()
        return {"activation": dict(a), "token": dict(t), "recipient": _recipient(r)} if t and r else None


def claim_activation(activation_id: str) -> bool:
    """Mark the link used and wipe its sealed credential. True for exactly one caller, whatever the number of simultaneous requests."""
    with _db() as c:
        return bool(c.execute("update activations set used_at = ?, sealed = '' where id = ? and used_at is null and superseded_at is null", (_iso(_now()), activation_id)).rowcount)


def note_replay(activation_id: str) -> bool:
    """True the first time a used link is opened again, so only that one is audited."""
    with _db() as c:
        return bool(c.execute("update activations set replay_noted_at = ? where id = ? and used_at is not null and replay_noted_at is null", (_iso(_now()), activation_id)).rowcount)


def expire_stale() -> list[dict[str, Any]]:
    """The links that ran out unused and were not reported before, each reported once; their sealed credentials are wiped (they can never be opened again)."""
    stamp = _iso(_now())
    out: list[dict[str, Any]] = []
    with _db() as c:
        for a in c.execute("select a.id, a.recipient_id, a.expires_at, r.name from activations a join recipients r on r.id = a.recipient_id "
                           "where a.used_at is null and a.superseded_at is null and a.expired_noted_at is null and a.expires_at <= ?", (stamp,)).fetchall():
            if c.execute("update activations set expired_noted_at = ?, sealed = '' where id = ? and expired_noted_at is null", (stamp, a["id"])).rowcount:
                out.append(dict(a))
    return out


def authenticate(token: str) -> dict[str, Any] | None:
    """{"token": row, "recipient": row} for a token hash on file (any state: the caller decides on revoked and expired), else None."""
    with _db() as c:
        t = c.execute("select * from tokens where hash = ?", (hash_token(token),)).fetchone()
        if t is None:
            return None
        r = c.execute("select * from recipients where id = ?", (t["recipient_id"],)).fetchone()
        return {"token": dict(t), "recipient": _recipient(r)} if r else None


def token_by_id(token_id: str) -> dict[str, Any] | None:
    with _db() as c:
        t = c.execute("select * from tokens where id = ?", (token_id,)).fetchone()
        if t is None:
            return None
        r = c.execute("select * from recipients where id = ?", (t["recipient_id"],)).fetchone()
        return {"token": dict(t), "recipient": _recipient(r)} if r else None


# ---------- grants ----------

def grant(share_id: str, recipient_id: str, by: str) -> bool:
    """True when the recipient did not have access before: granting twice is not an error, and not a second change."""
    get_share(share_id)
    get_recipient(recipient_id)
    with _db() as c:
        return bool(c.execute("insert or ignore into grants (share_id, recipient_id, granted_at, granted_by) values (?,?,?,?)", (share_id, recipient_id, _iso(_now()), by)).rowcount)


def revoke(share_id: str, recipient_id: str) -> None:
    with _db() as c:
        if not c.execute("delete from grants where share_id = ? and recipient_id = ?", (share_id, recipient_id)).rowcount:
            raise StoreError("that recipient has no access to this share", 404)


def share_recipients(share_id: str) -> list[dict[str, Any]]:
    with _db() as c:
        return [dict(r) for r in c.execute(
            "select r.id, r.name, g.granted_at, g.granted_by from grants g join recipients r on r.id = g.recipient_id where g.share_id = ? order by r.name, r.id", (share_id,))]


def recipient_shares(recipient_id: str) -> list[dict[str, Any]]:
    with _db() as c:
        return [dict(r) for r in c.execute(
            "select s.id, s.name, s.comment, g.granted_at from grants g join shares s on s.id = g.share_id where g.recipient_id = ? order by s.name, s.id", (recipient_id,))]


# ---------- activity ----------

def log_activity(*, recipient_id: str | None, recipient: str, share: str | None, schema: str | None, table: str | None, operation: str,
                 status: int, rows: int = 0, files: int = 0, bytes_: int = 0, ip: str | None, note: str = "") -> None:
    with _db() as c:
        cur = c.execute("insert into activity (ts, recipient_id, recipient, share, schema_name, table_name, operation, status, rows, files, bytes, ip, note) "
                        "values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (_now().isoformat(timespec="milliseconds"), recipient_id, recipient, share, schema, table, operation, status, rows, files, bytes_, ip, note))
        c.execute("delete from activity where id <= ?", (cur.lastrowid - ACTIVITY_KEEP,))


def list_activity(*, recipient: str | None = None, share: str | None = None, table: str | None = None, operation: str | None = None,
                  outcome: str | None = None, limit: int = 100, offset: int = 0, hidden: Collection[tuple[str, str, str]] = (),
                  owner: str | None = None, after: tuple[str, list[Any]] | None = None) -> dict[str, Any]:
    """Newest first. `hidden` is (share, schema, table) as recipients know them: activity on those shared tables is left out (and not counted).
    `owner` limits it to the recipients that person created (requests no recipient could be matched to are left out). `after` is a keyset resume clause
    (app.pagination.sql_after over id): the total never counts it."""
    where, args = [], []
    if owner is not None:
        where.append("recipient_id in (select id from recipients where created_by = ?)")
        args.append(owner)
    for column, value in (("recipient", recipient), ("share", share), ("table_name", table), ("operation", operation)):
        if value:
            where.append(f"{column} = ? collate nocase")
            args.append(value)
    if outcome == "ok":
        where.append("status < 400")
    elif outcome == "denied":
        where.append("status in (401, 403)")
    elif outcome == "error":
        where.append("status >= 400 and status not in (401, 403)")
    for s, sc, t in hidden:
        where.append("not (coalesce(share, '') = ? collate nocase and coalesce(schema_name, '') = ? collate nocase and coalesce(table_name, '') = ? collate nocase)")
        args.extend((s, sc, t))
    clause = f" where {' and '.join(where)}" if where else ""
    page_clause = clause if after is None or not after[0] else (clause + " and " if clause else " where ") + after[0]
    page_args = args if after is None else [*args, *after[1]]
    with _db() as c:
        total = c.execute(f"select count(*) from activity{clause}", args).fetchone()[0]
        rows = [dict(r) for r in c.execute(f"select * from activity{page_clause} order by id desc limit ? offset ?", [*page_args, limit, offset])]
    return {"total": total, "items": rows}
