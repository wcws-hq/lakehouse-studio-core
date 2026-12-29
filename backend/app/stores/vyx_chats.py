# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Chats of the SQL editor's Vyx panel (SQLite, vyx_chats.sqlite in the active environment's data directory).

Chats belong to the person who started them: every function takes the owner's principal id and never touches another person's chat.
Chats saved before ownership was recorded have no owner and belong to the workspace owner. A chat is one row: its messages are the JSON list the UI
owns (user and assistant text, written SQL, permission decisions, run summaries, fix steps) and are stored as given.
"""
import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from app.paths import data_dir
from app.stores import settings as settings_store
from app import aiprotect as ap
from app.aiprotect import legal
from app.stores import sealing

MAX_MESSAGES = 500
MAX_MESSAGES_BYTES = 2_000_000
MAX_SETTINGS_BYTES = 16_000
MAX_TITLE = 120
TITLE_CHARS = 60
SNIPPET_CHARS = 120
SEARCH_CHARS = 60_000
DEFAULT_TITLE = "New chat"

_SCHEMA = """
create table if not exists chats (
    id text primary key,
    title text not null default '',
    created_at text not null,
    updated_at text not null,
    query_id text,
    tab_name text,
    settings text not null default '{}',
    messages text not null default '[]',
    message_count integer not null default 0,
    last_snippet text not null default '',
    search_text text not null default ''
);
create index if not exists chats_query on chats (query_id, updated_at desc);
create index if not exists chats_updated on chats (updated_at desc);
"""


def _migrate(conn: sqlite3.Connection) -> None:
    if "owner" not in {r["name"] for r in conn.execute("pragma table_info(chats)")}:
        conn.execute("alter table chats add column owner text")
    conn.execute("create index if not exists chats_owner on chats (owner, updated_at desc)")


_init_lock = threading.Lock()
_initialized: set[str] = set()


class ChatError(Exception):
    """A request the store rejects. `status` is the HTTP status the router reports."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    path = data_dir() / "vyx_chats.sqlite"  # resolved per call: the data directory follows the active environment
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    sealing.harden(conn)
    try:
        key = str(path)
        if key not in _initialized:
            with _init_lock:
                conn.execute("pragma journal_mode=wal")
                conn.executescript(_SCHEMA)
                _migrate(conn)
                _initialized.add(key)
        yield conn
        conn.commit()
    finally:
        conn.close()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _message_text(m: dict[str, Any]) -> str:
    for key in ("content", "text", "message"):
        if isinstance(m.get(key), str) and m[key].strip():
            return m[key]
    return ""


def _strings(value: Any, out: list[str], budget: list[int]) -> None:
    """Collects the text anywhere in a JSON value, so search finds written SQL and step cards as well as chat text."""
    if budget[0] <= 0:
        return
    if isinstance(value, str):
        out.append(value[:budget[0]])
        budget[0] -= len(value)
    elif isinstance(value, dict):
        for v in value.values():
            _strings(v, out, budget)
    elif isinstance(value, list):
        for v in value:
            _strings(v, out, budget)


def auto_title(messages: list[dict[str, Any]]) -> str:
    """The first user message, flattened to one line of about TITLE_CHARS characters."""
    for m in messages:
        if "user" not in (m.get("role"), m.get("type")):  # the UI tags messages with `type`; plain chat transcripts use `role`
            continue
        text = re.sub(r"```.*?(```|$)", " ", _message_text(m), flags=re.S)
        text = " ".join(re.sub(r"[`*_#>]+", " ", text).split())
        if not text:
            continue
        if len(text) <= TITLE_CHARS:
            return text
        cut = text[:TITLE_CHARS].rsplit(" ", 1)[0] or text[:TITLE_CHARS]
        return cut.rstrip(".,;:- ") + "..."
    return ""


def _subject(owner: str | None) -> str:
    """The sealing subject of a chat: its owner; chats without one belong to the workspace owner."""
    if owner is None:
        try:
            owner = settings_store.owner()["id"]
        except settings_store.StoreError:
            return ap.WORKSPACE_SUBJECT
    return ap.user_subject(owner)


def _label(column: str) -> str:
    return f"chats.{column}"


def _summary(r: sqlite3.Row, titles: sealing.TitleCache) -> dict[str, Any]:
    """A list entry: it opens the small sealed title and snippet (an unreadable one becomes a placeholder) and never the message bodies."""
    subject = _subject(r["owner"])
    title = titles.get(r["title"], subject, _label("title"))
    snippet = sealing.open_or(r["last_snippet"], subject, _label("last_snippet"), "", "", "")
    return {"id": r["id"], "title": title or DEFAULT_TITLE, "created_at": r["created_at"], "updated_at": r["updated_at"],
            "context": _context(r), "message_count": r["message_count"], "last_snippet": snippet}


def _context(r: sqlite3.Row) -> dict[str, Any] | None:
    if r["query_id"] is None and r["tab_name"] is None:
        return None
    return {"query_id": r["query_id"], "tab_name": r["tab_name"]}


def _full(r: sqlite3.Row) -> dict[str, Any]:
    subject = _subject(r["owner"])
    return {"id": r["id"], "title": sealing.open_text(r["title"], subject, _label("title")) or DEFAULT_TITLE, "created_at": r["created_at"],
            "updated_at": r["updated_at"], "context": _context(r),
            "messages": sealing.open_json(r["messages"], subject, _label("messages")) or [],
            "settings": sealing.open_json(r["settings"], subject, _label("settings")) or {}}


def _clean_title(title: str) -> str:
    return " ".join(title.split())[:MAX_TITLE]


def _owned(owner: str) -> tuple[str, list[Any]]:
    """The condition that selects `owner`'s chats; chats without an owner are the workspace owner's."""
    try:
        legacy = settings_store.owner()["id"] == owner
    except settings_store.StoreError:
        legacy = False
    return "(owner = ? or (owner is null and ?))", [owner, int(legacy)]


def create(owner: str, context: dict[str, Any] | None, title: str | None) -> dict[str, Any]:
    ctx = context or {}
    query_id = str(ctx["query_id"]) if ctx.get("query_id") is not None else None
    tab_name = str(ctx["tab_name"])[:200] if ctx.get("tab_name") is not None else None
    chat_id, now = uuid.uuid4().hex[:12], now_iso()
    sealed_title = sealing.seal_text(_clean_title(title or ""), _subject(owner), _label("title"))
    with _connect() as c:
        c.execute("insert into chats (id, title, created_at, updated_at, query_id, tab_name, owner) values (?,?,?,?,?,?,?)",
                  (chat_id, sealed_title, now, now, query_id, tab_name, owner))
    return get(owner, chat_id)  # type: ignore[return-value]


def get(owner: str, chat_id: str) -> dict[str, Any] | None:
    mine, args = _owned(owner)
    with _connect() as c:
        r = c.execute(f"select * from chats where id = ? and {mine}", (chat_id, *args)).fetchone()
    return _full(r) if r else None


def latest(owner: str, query_id: str) -> dict[str, Any] | None:
    mine, args = _owned(owner)
    with _connect() as c:
        r = c.execute(f"select * from chats where query_id = ? and {mine} order by updated_at desc, rowid desc limit 1", (query_id, *args)).fetchone()
    return _full(r) if r else None


def list_chats(owner: str, q: str | None, query_id: str | None, limit: int = 500, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """`owner`'s newest `limit` chats (default 500) that have messages, newest first by (updated_at, id); `after` is a keyset resume clause from `pagination.sql_after(["updated_at", "id"], pager)`. `q` matches whole words of the title and of any text in the messages through the blind index
    (exact words only: a part of a word finds nothing, and a query without a searchable word finds no chat)."""
    mine, where_args = _owned(owner)
    where, args = ["message_count > 0", mine], list(where_args)
    if query_id:
        where.append("query_id = ?")
        args.append(query_id)
    if q and q.strip():
        terms = ap.blind_query_terms(q)
        if not terms:
            return []
        for term in terms:
            where.append("search_text like ?")
            args.append(f"% {term} %")
    if after and after[0]:
        where.append(after[0])
        args += after[1]
    with _connect() as c:
        rows = c.execute("select id, title, created_at, updated_at, query_id, tab_name, message_count, last_snippet, owner from chats where "
                         + " and ".join(where) + " order by updated_at desc, id desc limit ?", [*args, max(1, limit)]).fetchall()
    titles = sealing.TitleCache()
    return [_summary(r, titles) for r in rows]


def save(owner: str, chat_id: str, messages: list[Any], title: str | None, settings: dict[str, Any] | None) -> dict[str, Any] | None:
    """Replaces the messages (and optionally title and settings). The title becomes the first user message when none was ever set."""
    if len(messages) > MAX_MESSAGES:
        raise ChatError(f"A chat holds at most {MAX_MESSAGES} messages. Start a new chat to continue.", 413)
    if not all(isinstance(m, dict) for m in messages):
        raise ChatError("Every message must be a JSON object")
    blob = json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    if len(blob.encode()) > MAX_MESSAGES_BYTES:
        raise ChatError(f"This chat is larger than {MAX_MESSAGES_BYTES // 1_000_000} MB. Start a new chat to continue.", 413)
    if settings is not None and len(sealing.encode_json(settings).encode()) > MAX_SETTINGS_BYTES:
        raise ChatError("Chat settings are too large", 413)
    pieces: list[str] = []
    _strings(messages, pieces, [SEARCH_CHARS])
    snippet = ""
    for m in reversed(messages):
        snippet = " ".join(_message_text(m).split())[:SNIPPET_CHARS]
        if snippet:
            break
    mine, args = _owned(owner)
    with _connect() as c:
        r = c.execute(f"select title, owner from chats where id = ? and {mine}", (chat_id, *args)).fetchone()
        if r is None:
            return None
        subject = _subject(r["owner"])
        new_title = _clean_title(title) if title is not None and title.strip() else (sealing.open_text(r["title"], subject, _label("title")) or auto_title(messages))
        c.execute("update chats set title = ?, messages = ?, message_count = ?, last_snippet = ?, search_text = ?, settings = coalesce(?, settings), updated_at = ? where id = ?",
                  (sealing.seal_text(new_title, subject, _label("title")), sealing.seal_text(blob, subject, _label("messages")), len(messages),
                   sealing.seal_text(snippet, subject, _label("last_snippet")), ap.blind_tokens("\n".join([new_title, *pieces])),
                   sealing.seal_json(settings, subject, _label("settings")), now_iso(), chat_id))
    return get(owner, chat_id)


def delete(owner: str, chat_id: str) -> bool:
    mine, args = _owned(owner)
    with _connect() as c:
        return c.execute(f"delete from chats where id = ? and {mine}", (chat_id, *args)).rowcount > 0


def delete_all(owner: str) -> int:
    mine, args = _owned(owner)
    with _connect() as c:
        return c.execute(f"delete from chats where {mine}", args).rowcount


def count_expired(cutoff: str) -> int:
    """Chats last changed before `cutoff` (ISO time), for the retention purge dry run."""
    with _connect() as c:
        return c.execute("select count(*) from chats where updated_at < ?", (cutoff,)).fetchone()[0]


def delete_expired(cutoff: str, limit: int) -> int:
    """Delete up to `limit` chats last changed before `cutoff`, oldest first; sealed rows are deleted like any other. Returns how many went."""
    with _connect() as c:
        return c.execute("delete from chats where id in (select id from chats where updated_at < ? order by updated_at limit ?)", (cutoff, limit)).rowcount


# ---------- encryption at rest: migration, verification ----------

_SEALED_COLUMNS = ["title", "messages", "settings", "last_snippet"]
_LEGACY_SEARCH = "(search_text != '' and search_text not like ' %')"  # search text written before the blind index holds plaintext words


def _count() -> tuple[int, int]:
    with _connect() as c:
        return sealing.count_rows(c, "chats", _SEALED_COLUMNS, extra_plain=_LEGACY_SEARCH)


def _reseal_row(c: sqlite3.Connection, r: sqlite3.Row) -> bool:
    """Seals (or moves to the current key version) every sealed column of one chat and rebuilds its blind search text from the plaintext."""
    subject = _subject(r["owner"])
    new: dict[str, Any] = {}
    for column in _SEALED_COLUMNS:
        value, changed = sealing.reseal_text(r[column], subject, _label(column))
        if changed:
            new[column] = value
    if not new and not (r["search_text"] and not r["search_text"].startswith(" ")):
        return False
    try:
        title = sealing.open_text(r["title"], subject, _label("title")) or ""
        messages = sealing.open_json(r["messages"], subject, _label("messages")) or []
    except ap.AiProtectError as e:
        if not sealing.skippable(e):
            raise
        return False
    pieces: list[str] = []
    _strings(messages, pieces, [SEARCH_CHARS])
    new["search_text"] = ap.blind_tokens("\n".join([title, *pieces]))
    c.execute(f"update chats set {', '.join(f'{k} = ?' for k in new)} where id = ?", [*new.values(), r["id"]])
    return True


def _reseal_batch(limit: int, cursor: str | None) -> tuple[int, str | None]:
    return sealing.run_batch(_connect, "chats", limit, cursor, _reseal_row)


def _plaintext_scan(marker: str) -> list[str]:
    with _connect() as c:
        return sealing.scan_columns(c, {"chats": [*_SEALED_COLUMNS, "search_text"]}, marker)


def _version_counts() -> dict[int, int]:
    with _connect() as c:
        return sealing.version_counts(c, "chats", _SEALED_COLUMNS)


ap.register_target(ap.Target(name="vyx_chats", label="Vyx editor chats", count=_count, reseal_batch=_reseal_batch, plaintext_scan=_plaintext_scan,
                             version_counts=_version_counts))


def _legal_list(owner_id: str, limit: int, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
    mine, args = _owned(owner_id)
    with _connect() as c:
        rows = c.execute(f"select rowid as _rowid, * from chats where {mine} and rowid < ? order by rowid desc limit ?",
                         [*args, sealing.page_after(cursor), limit]).fetchall()
    titles = sealing.TitleCache()
    items = [{"id": r["id"], "title": titles.get(r["title"], _subject(r["owner"]), _label("title")) or DEFAULT_TITLE, "updated_at": r["updated_at"],
              "message_count": r["message_count"]} for r in rows]
    return items, str(rows[-1]["_rowid"]) if len(rows) >= limit else None


legal.register_reader("vyx-chat", _legal_list, get)
