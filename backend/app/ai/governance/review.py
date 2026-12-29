# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The review queue: with `review: queue` in a policy, every call the guard blocked, refused or flagged becomes a review item an administrator decides.

An item holds metadata and reason codes, never prompt text. Approving an item of a BLOCKED call grants a one-time exception: the next identical prompt of
the same person (same `prompt_hash`) goes through DLP blocking once, within `EXCEPTION_TTL`, and is recorded as an allowed call with the reason
`review exception`. Deciding the same status twice changes nothing (no second exception, no second audit row).
"""
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from app.ai.governance import db

STATUSES = ("open", "approved", "rejected", "escalated")
DECIDABLE = ("approved", "rejected", "escalated")
EXCEPTION_TTL = timedelta(minutes=30)
EXCEPTION_REASON = "review exception"
PAGE_DEFAULT = 50
PAGE_MAX = 200
COMMENT_MAX = 2000

SCHEMA = """
create table if not exists review_items (
  id text primary key, decision_id text not null, user text not null default '', username text not null default '', template text not null default '',
  decision text not null, reasons text not null default '[]', status text not null default 'open' check (status in ('open','approved','rejected','escalated')),
  reviewer text, comment text, created_at text not null, decided_at text, prompt_hash text);
create unique index if not exists review_items_decision on review_items (decision_id);
create index if not exists review_items_status on review_items (status, created_at);
create table if not exists review_exceptions (
  prompt_hash text not null, user text not null, item_id text not null, expires_at text not null, used_at text, primary key (prompt_hash, user));
"""


class ReviewError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="milliseconds")


def create_item(conn: Any, *, decision_id: str, user: str, username: str, template: str, decision: str, reasons: list[str], prompt_hash: str | None) -> None:
    """Inside the caller's transaction (the decision row's). One item per decision, however often the write is retried."""
    conn.execute("insert or ignore into review_items (id, decision_id, user, username, template, decision, reasons, status, created_at, prompt_hash) "
                 "values (?,?,?,?,?,?,?,'open',?,?)", (uuid.uuid4().hex, decision_id, user, username, template, decision, json.dumps(reasons), _iso(_now()), prompt_hash))


def _public(r: Any) -> dict[str, Any]:
    out = {k: r[k] for k in r.keys()}
    out["reasons"] = json.loads(r["reasons"] or "[]")
    return out


def listing(*, status: str | None = None, limit: int = PAGE_DEFAULT, cursor: str | None = None) -> dict[str, Any]:
    if status is not None and status not in STATUSES:
        raise ReviewError(f"status must be one of {', '.join(STATUSES)}")
    limit = max(1, min(limit, PAGE_MAX))
    where, args = [], []
    if status:
        where.append("status = ?")
        args.append(status)
    if cursor:
        ts, _, rid = cursor.partition("|")
        where.append("(created_at < ? or (created_at = ? and id < ?))")
        args += [ts, ts, rid]
    sql = "select * from review_items" + (" where " + " and ".join(where) if where else "") + " order by created_at desc, id desc limit ?"
    with db.connect(SCHEMA) as c:
        rows = c.execute(sql, (*args, limit + 1)).fetchall()
        counts = {r[0]: r[1] for r in c.execute("select status, count(*) from review_items group by status")}
    page = rows[:limit]
    return {"items": [_public(r) for r in page], "counts": {s: counts.get(s, 0) for s in STATUSES},
            "next_cursor": f"{page[-1]['created_at']}|{page[-1]['id']}" if len(rows) > limit else None}


def decide(item_id: str, status: str, comment: str, reviewer: str) -> dict[str, Any]:
    """Set the decision of an item. Same status again returns the item unchanged. Returns the item plus `exception_granted` (a one-time exception was
    created now). Moving an approved item to another status revokes its unused exception."""
    if status not in DECIDABLE:
        raise ReviewError(f"status must be one of {', '.join(DECIDABLE)}")
    comment = (comment or "").strip()
    if len(comment) > COMMENT_MAX:
        raise ReviewError(f"The comment is limited to {COMMENT_MAX} characters.")
    now = _now()
    granted = False
    with db.connect(SCHEMA) as c:
        c.execute("begin immediate")
        row = c.execute("select * from review_items where id = ?", (item_id,)).fetchone()
        if row is None:
            raise ReviewError("That review item does not exist.", 404)
        if row["status"] == status:
            return {**_public(row), "exception_granted": False, "changed": False}
        c.execute("update review_items set status = ?, reviewer = ?, comment = ?, decided_at = ? where id = ?", (status, reviewer, comment, _iso(now), item_id))
        if row["status"] == "approved":
            c.execute("delete from review_exceptions where item_id = ? and used_at is null", (item_id,))
        if status == "approved" and row["decision"] == "blocked" and row["prompt_hash"] and row["user"]:
            c.execute("insert or replace into review_exceptions (prompt_hash, user, item_id, expires_at, used_at) values (?,?,?,?,NULL)",
                      (row["prompt_hash"], row["user"], item_id, _iso(now + EXCEPTION_TTL)))
            granted = True
        out = c.execute("select * from review_items where id = ?", (item_id,)).fetchone()
    return {**_public(out), "exception_granted": granted, "changed": True}


def consume_exception(prompt_hash: str, user: str) -> bool:
    """True once for an approved blocked prompt of `user` inside the TTL; the exception is then spent."""
    with db.connect(SCHEMA) as c:
        return c.execute("update review_exceptions set used_at = ? where prompt_hash = ? and user = ? and used_at is null and expires_at > ?",
                         (_iso(_now()), prompt_hash, user, _iso(_now()))).rowcount == 1

