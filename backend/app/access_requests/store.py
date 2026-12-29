# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Access requests (SQLite, `control/access_requests.sqlite` under app.paths.control_dir(), mode 600): who asked for access through the public form, what an
administrator decided, and a per-day tally of what the public form did.

What is stored about a stranger, and why it is stored the way it is:

* The name, work email, company, role, team size and the note are exactly what the person typed (control characters removed, lengths capped). The email is the
  normalized address in plain text, like the `email` of an invitation (`app.auth.store`) and the username of a user: administrators read, search and invite by it, and
  the dedupe lookup needs it. Sealing it with the repository's Fernet vault would protect nothing here (that key lives on the same disk as this file and the
  identity database that already hold every user's address) and would break search; the controls that matter are the file mode, the retention purge and not
  keeping more than the form asks for. No IP address, user agent or token is stored with a request.
* `outcomes` keeps counts only (per UTC day: created, duplicate, existing_user, blocked, honeypot), never an address. It is what the daily cap reads, and it is written
  by every accepted-looking submission, so the same work happens whatever the outcome.
* Rows are purged `access_requests_retention_days` after the decision (pending ones after the same time from creation); see `app.access_requests.purge`.

Like the account store, the control plane is the only writer. Writes use `begin immediate`, so two clicks never interleave.
"""
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.paths import control_dir

STATUSES = ("pending", "approved", "declined", "invited")
DEDUPE_SECONDS = 24 * 3600
KEEP_OUTCOME_DAYS = 90
MAX_LIMIT = 200

_SCHEMA = """
create table if not exists requests (
  id text primary key, name text not null, email text not null, company text not null default '', role text not null default '', team_size text not null default '',
  intent text not null default '', status text not null default 'pending', created_at integer not null, updated_at integer not null,
  decided_by_id text, decided_by_name text, decided_at integer, decision_message text not null default '', invite_id text);
create index if not exists requests_email on requests (email, created_at);
create index if not exists requests_status on requests (status, created_at desc);
create table if not exists history (id integer primary key autoincrement, request_id text not null, at integer not null, actor text not null, action text not null,
  note text not null default '');
create index if not exists history_request on history (request_id, id);
create table if not exists outcomes (day text not null, outcome text not null, n integer not null default 0, primary key (day, outcome));
"""

_lock = threading.Lock()
_ready: set[Path] = set()


class DailyCapReached(Exception):
    """The form has accepted as many new requests today (UTC) as the administrators allow."""


def _path() -> Path:
    return control_dir() / "access_requests.sqlite"


@contextmanager
def _db(write: bool = False) -> Iterator[sqlite3.Connection]:
    path = _path()
    conn = sqlite3.connect(path, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        if path not in _ready:
            with _lock:
                if path not in _ready:
                    conn.execute("pragma journal_mode=wal")
                    conn.executescript(_SCHEMA)
                    path.chmod(0o600)
                    _ready.add(path)
        if write:
            conn.execute("begin immediate")
        try:
            yield conn
        except BaseException:
            if write and conn.in_transaction:
                conn.execute("rollback")
            raise
        if write and conn.in_transaction:
            conn.execute("commit")
    finally:
        conn.close()


def _day(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def _note(c: sqlite3.Connection, rid: str, at: int, actor: str, action: str, note: str = "") -> None:
    c.execute("insert into history (request_id, at, actor, action, note) values (?,?,?,?,?)", (rid, at, actor, action, note[:500]))


def _view(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["decided_by"] = {"id": d["decided_by_id"], "name": d["decided_by_name"]} if d["decided_by_id"] else None
    del d["decided_by_id"], d["decided_by_name"]
    return d


# ---------------------------------------------------------------- the public form

def submit(*, email: str, name: str, company: str, role: str, team_size: str, intent: str, honeypot: bool, blocked: bool, user_exists: bool,
           daily_cap: int) -> tuple[str, str | None]:
    """Record one submission and decide what it was: (outcome, request id when a request was created). Every branch runs the same reads and one counter write, so
    the time taken does not tell them apart. Raises DailyCapReached before anything is written when today's quota of new requests is used up."""
    now = int(time.time())
    day = _day(now)
    with _db(write=True) as c:
        made = c.execute("select n from outcomes where day=? and outcome='created'", (day,)).fetchone()
        if made is not None and made["n"] >= daily_cap:
            raise DailyCapReached
        duplicate = c.execute("select 1 from requests where email=? and (created_at>=? or status in ('pending','approved')) limit 1", (email, now - DEDUPE_SECONDS)).fetchone() is not None
        outcome = "honeypot" if honeypot else "blocked" if blocked else "existing_user" if user_exists else "duplicate" if duplicate else "created"
        rid = None
        if outcome == "created":
            rid = secrets.token_hex(6)
            c.execute("insert into requests (id, name, email, company, role, team_size, intent, status, created_at, updated_at) values (?,?,?,?,?,?,?,'pending',?,?)",
                      (rid, name, email, company, role, team_size, intent, now, now))
            _note(c, rid, now, "system", "created")
        c.execute("insert into outcomes (day, outcome, n) values (?,?,1) on conflict(day, outcome) do update set n = n + 1", (day, outcome))
    return outcome, rid


# ---------------------------------------------------------------- reading

def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def get(rid: str) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from requests where id=?", (rid,)).fetchone()
    return _view(r) if r else None


def history(rid: str) -> list[dict[str, Any]]:
    with _db() as c:
        return [{"at": r["at"], "actor": r["actor"], "action": r["action"], "note": r["note"]} for r in c.execute("select at, actor, action, note from history where request_id=? order by id", (rid,))]


def listing(status: str | None, q: str | None, limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
    """(newest first page, total matching). `q` matches name, email and company, ignoring case."""
    where, args = [], []
    if status:
        where.append("status=?")
        args.append(status)
    if q:
        where.append("(name like ? escape '\\' or email like ? escape '\\' or company like ? escape '\\')")
        args += [_like(q)] * 3
    clause = ("where " + " and ".join(where)) if where else ""
    with _db() as c:
        total = c.execute(f"select count(*) from requests {clause}", args).fetchone()[0]
        rows = c.execute(f"select * from requests {clause} order by created_at desc, rowid desc limit ? offset ?", [*args, max(1, min(limit, MAX_LIMIT)), max(0, offset)]).fetchall()
    return [_view(r) for r in rows], total


def counts() -> dict[str, int]:
    with _db() as c:
        found = {r["status"]: r["n"] for r in c.execute("select status, count(*) as n from requests group by status")}
    return {s: found.get(s, 0) for s in STATUSES}


# ---------------------------------------------------------------- decisions

def begin_approval(rid: str, actor_id: str, actor_name: str, message: str) -> str | None:
    """Claim a request for an invitation (status `approved`, who and when). Returns the status it had, or None when the request does not exist."""
    now = int(time.time())
    with _db(write=True) as c:
        r = c.execute("select status from requests where id=?", (rid,)).fetchone()
        if r is None:
            return None
        if r["status"] != "invited":
            c.execute("update requests set status='approved', updated_at=?, decided_by_id=?, decided_by_name=?, decided_at=?, decision_message=? where id=?",
                      (now, actor_id, actor_name, now, message, rid))
            _note(c, rid, now, actor_name, "approved", message)
        return r["status"]


def finish_invited(rid: str, invite_id: str, actor_name: str) -> dict[str, Any]:
    now = int(time.time())
    with _db(write=True) as c:
        c.execute("update requests set status='invited', invite_id=?, updated_at=? where id=?", (invite_id, now, rid))
        _note(c, rid, now, actor_name, "invited", f"invitation {invite_id}")
    return get(rid) or {}


def revert_approval(rid: str, previous: str, actor_name: str, reason: str) -> None:
    """The invitation could not be made: the request goes back to what it was (`approved` is only ever left behind by a process that died in between)."""
    now = int(time.time())
    with _db(write=True) as c:
        c.execute("update requests set status=?, updated_at=? where id=?", (previous, now, rid))
        if previous == "pending":
            c.execute("update requests set decided_by_id=null, decided_by_name=null, decided_at=null, decision_message='' where id=?", (rid,))
        _note(c, rid, now, actor_name, "approval_failed", reason)


def note(rid: str, actor: str, action: str, text: str = "") -> None:
    with _db(write=True) as c:
        _note(c, rid, int(time.time()), actor, action, text)


def decline(rid: str, actor_id: str, actor_name: str, message: str) -> tuple[dict[str, Any] | None, bool]:
    """Mark a request declined. (the request, changed): `changed` is False when it was already declined. A request that has an invitation is not touched."""
    now = int(time.time())
    with _db(write=True) as c:
        r = c.execute("select status from requests where id=?", (rid,)).fetchone()
        if r is None or r["status"] in ("declined", "invited"):
            changed = False
        else:
            c.execute("update requests set status='declined', updated_at=?, decided_by_id=?, decided_by_name=?, decided_at=?, decision_message=? where id=?",
                      (now, actor_id, actor_name, now, message, rid))
            _note(c, rid, now, actor_name, "declined", message)
            changed = True
    return get(rid), changed


def delete_declined(rid: str) -> str:
    """'deleted', 'missing' or 'refused' (the request is not declined)."""
    with _db(write=True) as c:
        r = c.execute("select status from requests where id=?", (rid,)).fetchone()
        if r is None:
            return "missing"
        if r["status"] != "declined":
            return "refused"
        c.execute("delete from history where request_id=?", (rid,))
        c.execute("delete from requests where id=?", (rid,))
    return "deleted"


# ---------------------------------------------------------------- retention

def purge(retention_days: int) -> int:
    """Delete decided requests whose decision is older than `retention_days`, and pending ones created that long ago, with their history; old counters go too. Returns the
    number of requests removed."""
    now = int(time.time())
    cutoff = now - retention_days * 86400
    with _db(write=True) as c:
        ids = [r["id"] for r in c.execute("select id from requests where (status='pending' and created_at<?) or (status!='pending' and coalesce(decided_at, updated_at)<?)", (cutoff, cutoff))]
        for rid in ids:
            c.execute("delete from history where request_id=?", (rid,))
            c.execute("delete from requests where id=?", (rid,))
        c.execute("delete from outcomes where day < ?", (_day(now - KEEP_OUTCOME_DAYS * 86400),))
    return len(ids)
