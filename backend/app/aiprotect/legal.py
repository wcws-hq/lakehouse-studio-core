# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Break-glass "legal access": a named administrator may read one person's sealed AI history for a short time, for a stated reason.

The grant is the only way anyone other than the owner decrypts AI content. It is deliberately narrow:

- the administrator needs both `audit.read` and `ai.governance.manage`, a reason of 20 to 500 characters, and a time to live of 1 to 60 minutes;
- it names one owner (never the administrator themself) and is usable only by the administrator it was issued to, until it expires or is revoked;
- grants are rate limited per administrator and per workspace, and every grant, read and revoke is written to the audit log (ids and reasons, never content);
- the owner can be told in their inbox that an administrator opened their history, with the reason.

Stores register a reader per kind of content (`register_reader`); content is decrypted inside `authz.break_glass` and handed to the caller, never stored.
"""
import logging
import math
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator

from app.auth import rbac
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")

REASON_MIN_CHARS = 20
REASON_MAX_CHARS = 500
TTL_MIN_MINUTES = 1
TTL_MAX_MINUTES = 60
TTL_DEFAULT_MINUTES = 15
MAX_GRANTS_PER_ADMIN_PER_HOUR = 5
MAX_GRANTS_PER_DAY = 20
ITEMS_PAGE_DEFAULT = 50
ITEMS_PAGE_MAX = 200
GRANTS_PAGE_DEFAULT = 50
GRANTS_PAGE_MAX = 200
LOG_PAGE_DEFAULT = 50
LOG_PAGE_MAX = 200
REQUIRED_PERMISSIONS = ("audit.read", "ai.governance.manage")
NOTIFY_EVENT = "ai.legal_access"
AUDIT_PREFIX = "ai.legal_access"

_HOUR = timedelta(hours=1)
_DAY = timedelta(days=1)


class LegalAccessError(Exception):
    def __init__(self, message: str, status: int = 400, retry_after: int | None = None, retry_at: str | None = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after  # seconds until the limit frees up (429)
        self.retry_at = retry_at


# ---------------------------------------------------------------- readers

ListFn = Callable[[str, int, str | None], tuple[list[dict[str, Any]], str | None]]
GetFn = Callable[[str, str], dict[str, Any] | None]
_readers: dict[str, tuple[ListFn, GetFn]] = {}


def register_reader(kind: str, list_fn: ListFn, get_fn: GetFn) -> None:
    """`list_fn(owner_id, limit, cursor) -> (items with "id" and "title", next cursor or None)`; `get_fn(owner_id, resource_id) -> full decrypted content`
    (None or LookupError when it does not exist or belongs to someone else). Both run inside `authz.break_glass`. Registering a kind again replaces it."""
    _readers[kind] = (list_fn, get_fn)


def kinds() -> list[str]:
    return sorted(_readers)


# ---------------------------------------------------------------- storage

_SCHEMA = (
    """create table if not exists legal_access (
        id text primary key, admin_id text not null, admin_name text not null, owner_id text not null, owner_name text not null default '',
        reason text not null, created_at text not null, expires_at text not null, revoked_at text, revoked_by text,
        notify_owner integer not null default 1, notified integer not null default 0, reads integer not null default 0)""",
    "create index if not exists legal_access_admin on legal_access (admin_id, created_at)",
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ts(d: datetime) -> str:
    return d.isoformat(timespec="milliseconds")


@contextmanager
def _read() -> Iterator[Any]:
    from app.aiprotect import keyring
    conn = keyring.connect()
    try:
        for ddl in _SCHEMA:
            conn.execute(ddl)
        yield conn
    finally:
        conn.close()


@contextmanager
def _tx() -> Iterator[Any]:
    """One write transaction on the keyring database. Never call into `keyring` while inside it: that opens a second connection and waits for this one."""
    with _read() as conn:
        conn.execute("begin immediate")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def _public(r: Any) -> dict[str, Any]:
    now = _ts(_now())
    state = "revoked" if r["revoked_at"] else "expired" if r["expires_at"] <= now else "active"
    return {"id": r["id"], "admin_id": r["admin_id"], "admin_name": r["admin_name"], "owner_id": r["owner_id"], "owner_name": r["owner_name"],
            "reason": r["reason"], "created_at": r["created_at"], "expires_at": r["expires_at"], "revoked_at": r["revoked_at"], "revoked_by": r["revoked_by"],
            "notify_owner": bool(r["notify_owner"]), "notified": bool(r["notified"]), "reads": r["reads"], "state": state, "kinds": kinds()}


def _audit(admin: dict[str, Any], action: str, grant: Any, outcome: str = "success", **details: Any) -> None:
    """Never carries content: who, whose, why, which kind and ids."""
    settings_store.record_audit(admin["username"], f"{AUDIT_PREFIX}.{action}", "user", grant["owner_id"], grant["owner_name"] or None,
                                {"grant_id": grant["id"], "owner_id": grant["owner_id"], "owner": grant["owner_name"], "reason": grant["reason"], **details},
                                outcome, actor_id=admin["id"])


def _require_permissions(admin: dict[str, Any]) -> None:
    missing = [p for p in REQUIRED_PERMISSIONS if not rbac.has_permission(admin["id"], p)]
    if missing:
        raise LegalAccessError("legal access needs both " + " and ".join(REQUIRED_PERMISSIONS), 403)


# ---------------------------------------------------------------- grant

def _check_rate(c: Any, admin_id: str, now: datetime) -> None:
    """429 with the moment the limit frees up: when the grant that holds the count at the limit leaves its window."""
    for who, per, window, limit, where, args in (
        ("you", "hour", _HOUR, MAX_GRANTS_PER_ADMIN_PER_HOUR, "admin_id = ? and created_at > ?", (admin_id, _ts(now - _HOUR))),
        ("this workspace", "day", _DAY, MAX_GRANTS_PER_DAY, "created_at > ?", (_ts(now - _DAY),)),
    ):
        stamps = [r["created_at"] for r in c.execute(f"select created_at from legal_access where {where} order by created_at", args)]
        if len(stamps) >= limit:
            frees = datetime.fromisoformat(stamps[len(stamps) - limit]) + window
            wait = max(1, math.ceil((frees - now).total_seconds()))
            raise LegalAccessError(f"Too many legal access grants for {who} in the last {per} (limit {limit}). Try again in {math.ceil(wait / 60)} minutes.",
                                   429, retry_after=wait, retry_at=_ts(frees))


def grant(admin: dict[str, Any], owner_id: str, reason: str, ttl_minutes: int = TTL_DEFAULT_MINUTES, notify_owner: bool = True) -> dict[str, Any]:
    """Issue a grant, or return the active one this administrator already holds for this owner (a retried or double-submitted request issues nothing
    new, counts nothing against the limits and notifies nobody twice). The returned dict has `reused: True` in that case."""
    _require_permissions(admin)
    reason = (reason or "").strip()
    if not REASON_MIN_CHARS <= len(reason) <= REASON_MAX_CHARS:
        raise LegalAccessError(f"reason must be {REASON_MIN_CHARS} to {REASON_MAX_CHARS} characters", 422)
    if not TTL_MIN_MINUTES <= ttl_minutes <= TTL_MAX_MINUTES:
        raise LegalAccessError(f"ttl_minutes must be {TTL_MIN_MINUTES} to {TTL_MAX_MINUTES}", 422)
    if owner_id == admin["id"]:
        raise LegalAccessError("you cannot open your own AI history this way; read it as yourself", 422)
    try:
        owner = settings_store.get_principal(owner_id, "user")
    except settings_store.StoreError as e:
        raise LegalAccessError("no such user", 404) from e
    now = _now()
    with _tx() as c:
        existing = c.execute("select * from legal_access where admin_id = ? and owner_id = ? and revoked_at is null and expires_at > ? order by created_at desc limit 1",
                             (admin["id"], owner_id, _ts(now))).fetchone()
        if existing is not None:
            return {**_public(existing), "reused": True}
        _check_rate(c, admin["id"], now)
        grant_id = uuid.uuid4().hex[:12]
        c.execute("insert into legal_access (id, admin_id, admin_name, owner_id, owner_name, reason, created_at, expires_at, notify_owner) values (?,?,?,?,?,?,?,?,?)",
                  (grant_id, admin["id"], admin["username"], owner_id, owner["username"], reason, _ts(now), _ts(now + timedelta(minutes=ttl_minutes)), int(notify_owner)))
        row = c.execute("select * from legal_access where id = ?", (grant_id,)).fetchone()
    try:
        _audit(admin, "grant", row, ttl_minutes=ttl_minutes, notify_owner=notify_owner, expires_at=row["expires_at"])
    except Exception:
        _revoke_row(grant_id, admin["id"])  # an access nobody can see in the audit log must not exist
        raise
    if notify_owner and _notify(owner, row):
        with _tx() as c:
            c.execute("update legal_access set notified = 1 where id = ?", (grant_id,))
        row = _get(grant_id)
    return {**_public(row), "reused": False}


def _notify(owner: dict[str, Any], row: Any) -> bool:
    """Inbox message to the owner: who has access until when and why, never what was read. Always in-app, whatever the owner's channel preferences."""
    from app.notify import service
    title = "An administrator opened your AI history"
    body = (f"An administrator was given access to your AI history (Vyx chats, conversations and agent runs) for a legal review, until "
            f"{row['expires_at'][:16].replace('T', ' ')} UTC. Reason given: {row['reason']}")
    try:
        results = service.deliver(owner, NOTIFY_EVENT, title, body, None, "warning", channels=["in_app"])
        return any(r["ok"] for r in results)
    except Exception:  # noqa: BLE001 - recorded in the log; the grant stands and the audit row says the owner could not be told
        log.exception("legal access notification failed")
        return False


def _get(grant_id: str) -> Any:
    with _read() as c:
        row = c.execute("select * from legal_access where id = ?", (grant_id,)).fetchone()
    if row is None:
        raise LegalAccessError("no such legal access grant", 404)
    return row


def _revoke_row(grant_id: str, by_id: str) -> bool:
    with _tx() as c:
        return c.execute("update legal_access set revoked_at = ?, revoked_by = ? where id = ? and revoked_at is null",
                         (_ts(_now()), by_id, grant_id)).rowcount == 1


def revoke(admin: dict[str, Any], grant_id: str) -> dict[str, Any]:
    """End a grant now. Revoking a revoked grant changes and audits nothing. Any holder of `ai.governance.manage` may revoke (the caller's router checks it)."""
    row = _get(grant_id)
    if _revoke_row(grant_id, admin["id"]):
        _audit(admin, "revoke", row)
    return _public(_get(grant_id))


# ---------------------------------------------------------------- reading

def _use(admin: dict[str, Any], grant_id: str) -> Any:
    """Validate the grant for this administrator at this moment and count one read (every authorized attempt), atomically."""
    _require_permissions(admin)
    with _tx() as c:
        row = c.execute("select * from legal_access where id = ?", (grant_id,)).fetchone()
        if row is None:
            raise LegalAccessError("no such legal access grant", 404)
        if row["admin_id"] != admin["id"]:
            raise LegalAccessError("this legal access grant was issued to another administrator", 403)
        if row["revoked_at"]:
            raise LegalAccessError("this legal access grant was revoked", 403)
        if row["expires_at"] <= _ts(_now()):
            raise LegalAccessError("this legal access grant has expired; issue a new one with a reason", 403)
        c.execute("update legal_access set reads = reads + 1 where id = ?", (grant_id,))
    return row


def _reader(kind: str) -> tuple[ListFn, GetFn]:
    if kind not in _readers:
        raise LegalAccessError(f"unknown kind {kind!r}; one of {', '.join(kinds()) or 'none registered'}", 422)
    return _readers[kind]


def list_items(admin: dict[str, Any], grant_id: str, kind: str, cursor: str | None = None, limit: int = ITEMS_PAGE_DEFAULT) -> dict[str, Any]:
    """One page of the owner's items of `kind` (ids and titles), decrypted inside break-glass."""
    from app.aiprotect import authz
    list_fn, _ = _reader(kind)
    limit = max(1, min(limit, ITEMS_PAGE_MAX))
    row = _use(admin, grant_id)
    with authz.break_glass(grant_id, row["owner_id"]):
        items, nxt = list_fn(row["owner_id"], limit, cursor)
    _audit(admin, "read", row, access="list", kind=kind, ids=[str(i.get("id")) for i in items])
    return {"kind": kind, "items": items, "next_cursor": nxt}


def read_item(admin: dict[str, Any], grant_id: str, kind: str, resource_id: str) -> dict[str, Any]:
    """One item's full content, decrypted inside break-glass for the grant's owner only."""
    from app.aiprotect import authz
    _, get_fn = _reader(kind)
    row = _use(admin, grant_id)
    with authz.break_glass(grant_id, row["owner_id"]):
        item = get_fn(row["owner_id"], resource_id)
    if item is None:
        _audit(admin, "read", row, outcome="failure", access="item", kind=kind, ids=[resource_id])  # probing for an id is recorded too
        raise LegalAccessError("no such item for this owner", 404)
    _audit(admin, "read", row, access="item", kind=kind, ids=[resource_id])
    return {"kind": kind, "id": resource_id, "item": item}


# ---------------------------------------------------------------- listing

def list_grants(limit: int = GRANTS_PAGE_DEFAULT, cursor: str | None = None, admin_id: str | None = None) -> dict[str, Any]:
    """Newest first. `cursor` is the `next_cursor` of the previous page."""
    limit = max(1, min(limit, GRANTS_PAGE_MAX))
    try:
        after = int(cursor) if cursor else None
    except ValueError as e:
        raise LegalAccessError("invalid cursor", 422) from e
    where, args = [], []
    if after is not None:
        where.append("rowid < ?")
        args.append(after)
    if admin_id:
        where.append("admin_id = ?")
        args.append(admin_id)
    clause = f"where {' and '.join(where)}" if where else ""
    with _read() as c:
        rows = c.execute(f"select rowid as rid, * from legal_access {clause} order by rowid desc limit ?", (*args, limit + 1)).fetchall()
    page = rows[:limit]
    return {"items": [_public(r) for r in page], "next_cursor": str(page[-1]["rid"]) if len(rows) > limit else None}


def access_log(limit: int = LOG_PAGE_DEFAULT, offset: int = 0) -> dict[str, Any]:
    """The audit rows of every grant, read and revoke, newest first."""
    out = settings_store.query_audit(None, AUDIT_PREFIX, None, max(1, min(limit, LOG_PAGE_MAX)), max(0, offset))
    return {"items": out["items"], "total": out["total"]}
