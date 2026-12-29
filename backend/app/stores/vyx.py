# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Vyx spaces, conversations and feedback (SQLite, backend/data/vyx.sqlite)."""
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Collection, Iterator
from app.paths import data_file
from app import aiprotect as ap
from app.stores import sealing
from app.aiprotect import legal
from app.stores import retention
from app.stores import settings as settings_store

DB_PATH = data_file("vyx.sqlite")

_SCHEMA = """
create table if not exists spaces (
    id text primary key,
    name text not null,
    description text not null default '',
    engine text not null,
    tables text not null default '[]',
    instructions text not null default '',
    sample_questions text not null default '[]',
    example_sqls text not null default '[]',
    model text,
    allow_writes integer not null default 0,
    summarize integer not null default 1,
    row_limit integer not null default 500,
    owner text not null,
    created_at text not null,
    updated_at text not null
);
create table if not exists space_favorites (
    space_id text not null references spaces(id) on delete cascade,
    username text not null,
    primary key (space_id, username)
);
create table if not exists conversations (
    id text primary key,
    space_id text not null references spaces(id) on delete cascade,
    title text not null,
    created_at text not null,
    updated_at text not null
);
create index if not exists conversations_space on conversations (space_id, updated_at);
create table if not exists messages (
    id text primary key,
    conversation_id text not null references conversations(id) on delete cascade,
    role text not null,
    question text,
    content text not null default '',
    sql text,
    columns text,
    rows text,
    row_count integer,
    truncated integer not null default 0,
    chart text,
    attempts text,
    error text,
    model text,
    duration_ms integer,
    feedback integer,
    feedback_comment text,
    statement_id text,
    created_at text not null
);
create index if not exists messages_conv on messages (conversation_id, created_at);
create table if not exists space_views (
    space_id text not null references spaces(id) on delete cascade,
    username text not null,
    viewed_at text not null,
    primary key (space_id, username)
);
create table if not exists benchmarks (
    id text primary key,
    space_id text not null references spaces(id) on delete cascade,
    question text not null,
    sql text,
    note text not null default '',
    created_at text not null
);
create index if not exists benchmarks_space on benchmarks (space_id, created_at);
create table if not exists bench_runs (
    id text primary key,
    space_id text not null references spaces(id) on delete cascade,
    name text not null,
    status text not null,
    total integer not null,
    done integer not null default 0,
    created_by text not null,
    created_at text not null,
    updated_at text not null
);
create index if not exists bench_runs_space on bench_runs (space_id, created_at);
create table if not exists bench_results (
    id text primary key,
    run_id text not null references bench_runs(id) on delete cascade,
    benchmark_id text,
    question text not null,
    expected_sql text,
    generated_sql text,
    verdict text not null,
    detail text not null default '',
    message_id text,
    created_at text not null
);
create index if not exists bench_results_run on bench_results (run_id, created_at);
"""

# Columns added after the first release: (table, column, ddl).
_ADDED = (
    ("spaces", "tags", "text not null default '[]'"),
    ("spaces", "certification", "text not null default ''"),
    ("spaces", "domain", "text not null default ''"),
    ("conversations", "kind", "text not null default 'chat'"),
    ("conversations", "username", "text not null default ''"),
    ("messages", "review", "text"),
    ("messages", "kind", "text not null default 'answer'"),
    ("messages", "suggestions", "text"),
    ("messages", "trusted", "integer not null default 0"),
    ("messages", "trusted_example", "text"),
    ("spaces", "sql_expressions", "text not null default '[]'"),
    ("spaces", "join_specs", "text not null default '[]'"),
    ("spaces", "share_groups", "integer not null default 0"),
    ("bench_results", "expected_preview", "text"),
    ("bench_results", "generated_preview", "text"),
    ("conversations", "subject", "text"),
    ("bench_runs", "subject", "text"),
)

_init_lock = threading.Lock()
_initialized = False

_SPACE_JSON = ("tables", "sample_questions", "example_sqls", "tags", "sql_expressions", "join_specs")
_SPACE_BOOL = ("allow_writes", "summarize", "share_groups")
_MSG_JSON = ("columns", "rows", "chart", "attempts", "suggestions", "trusted_example")


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    sealing.harden(conn)
    try:
        if not _initialized:
            with _init_lock:
                conn.execute("pragma journal_mode=wal")
                conn.executescript(_SCHEMA)
                for table, column, ddl in _ADDED:
                    if column not in {r["name"] for r in conn.execute(f"pragma table_info({table})")}:
                        conn.execute(f"alter table {table} add column {column} {ddl}")
                if "favorite" in {r["name"] for r in conn.execute("pragma table_info(spaces)")}:
                    # Stars used to be one flag per space; they are per person now, so hand the old ones to each space's owner.
                    conn.execute("insert or ignore into space_favorites (space_id, username) select id, owner from spaces where favorite = 1")
                    conn.execute("alter table spaces drop column favorite")
                _initialized = True
        conn.execute("pragma foreign_keys=on")
        yield conn
        conn.commit()
    finally:
        conn.close()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _space(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    for k in _SPACE_JSON:
        d[k] = json.loads(d[k])
    for k in _SPACE_BOOL:
        d[k] = bool(d[k])
    return d


_MSG_TEXT = ("question", "content", "sql", "feedback_comment")
_RESULT_TEXT = ("question", "expected_sql", "generated_sql", "detail")
_RESULT_JSON = ("expected_preview", "generated_preview")
_CONV_TITLE = "conversations.title"


def _resolve_subject(username: str) -> str:
    """The sealing subject of the person called `username`; a conversation without a username belongs to the workspace owner, one of an unknown person to the workspace."""
    try:
        principal = settings_store.principal_by_username(username) if username else settings_store.owner()
    except settings_store.StoreError:
        principal = None
    return ap.user_subject(principal["id"]) if principal else ap.WORKSPACE_SUBJECT


def _row_subject(subject: str | None, username: str) -> str:
    return subject or _resolve_subject(username)


def _conversation_subject(c: sqlite3.Connection, conv_id: str) -> str:
    r = c.execute("select subject, username from conversations where id = ?", (conv_id,)).fetchone()
    return _row_subject(r["subject"], r["username"]) if r else ap.WORKSPACE_SUBJECT


def _message(r: sqlite3.Row, subject: str, *, locked_ok: bool = False) -> dict[str, Any]:
    """A message with its sealed fields opened. Content the caller may not read raises `Locked` / `Erased`, or with `locked_ok` becomes the metadata-only view."""
    d = dict(r)
    d["truncated"] = bool(d["truncated"])
    d["trusted"] = bool(d["trusted"])
    try:
        for k in _MSG_TEXT:
            d[k] = sealing.open_text(d[k], subject, f"messages.{k}")
        for k in _MSG_JSON:
            d[k] = sealing.open_json(d[k], subject, f"messages.{k}")
    except sealing.DEGRADE:
        if not locked_ok:
            raise
        return locked_view(d)
    return d


def locked_view(message: dict[str, Any]) -> dict[str, Any]:
    """The metadata-only form of a message (ids, role, kind, status, counts, timings, rating): every content field is empty and `content_locked` is true."""
    return {**message, "question": None, "content": "", "sql": None, "feedback_comment": None, **{k: None for k in _MSG_JSON}, "content_locked": True}


# ---------- spaces ----------

def create_space(*, name: str, description: str, engine: str, tables: list[list[str]], instructions: str, sample_questions: list[str],
                 example_sqls: list[dict[str, Any]], model: str | None, allow_writes: bool, summarize: bool, row_limit: int, owner: str,
                 tags: list[str] | None = None, certification: str = "", domain: str = "", sql_expressions: list[dict[str, Any]] | None = None,
                 join_specs: list[dict[str, Any]] | None = None, share_groups: bool = False) -> dict[str, Any]:
    sid, now = uuid.uuid4().hex[:12], now_iso()
    with _connect() as c:
        c.execute(
            "insert into spaces (id, name, description, engine, tables, instructions, sample_questions, example_sqls, model, allow_writes, "
            "summarize, row_limit, owner, tags, certification, domain, sql_expressions, join_specs, share_groups, created_at, updated_at) "
            "values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, name, description, engine, json.dumps(tables), instructions, json.dumps(sample_questions), json.dumps(example_sqls), model,
             int(allow_writes), int(summarize), row_limit, owner, json.dumps(tags or []), certification, domain, json.dumps(sql_expressions or []),
             json.dumps(join_specs or []), int(share_groups), now, now))
    return get_space(sid)  # type: ignore[return-value]


def get_space(space_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from spaces where id = ?", (space_id,)).fetchone()
    return _space(r) if r else None


def list_spaces(search: str | None = None, user: str | None = None) -> list[dict[str, Any]]:
    """Spaces newest first, each with the number of chat conversations and, for `user`, when they last opened it (viewed_at)."""
    with _connect() as c:
        rows = c.execute("select * from spaces order by updated_at desc").fetchall()
        counts = {r["space_id"]: r["n"] for r in c.execute("select space_id, count(*) n from conversations where kind = 'chat' group by space_id")}
        views = {r["space_id"]: r["viewed_at"] for r in c.execute("select space_id, viewed_at from space_views where username = ?", (user or "",))}
    out = [_space(r) for r in rows]
    if search:
        s = search.lower()
        out = [x for x in out if s in x["name"].lower() or s in x["description"].lower() or any(s in t.lower() for t in x["tags"])]
    for x in out:
        x["conversation_count"] = counts.get(x["id"], 0)
        x["viewed_at"] = views.get(x["id"])
    return out


def touch_view(space_id: str, user: str) -> None:
    with _connect() as c:
        c.execute("insert into space_views (space_id, username, viewed_at) values (?,?,?) "
                  "on conflict(space_id, username) do update set viewed_at = excluded.viewed_at", (space_id, user, now_iso()))


_SPACE_FIELDS = {"name", "description", "engine", "tables", "instructions", "sample_questions", "example_sqls", "model", "allow_writes", "summarize",
                 "row_limit", "tags", "certification", "domain", "sql_expressions", "join_specs", "share_groups"}


def update_space(space_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
    sets, args = [], []
    for k, v in fields.items():
        if k not in _SPACE_FIELDS:
            raise KeyError(k)
        sets.append(f"{k} = ?")
        args.append(json.dumps(v) if k in _SPACE_JSON else int(v) if k in _SPACE_BOOL else v)
    if not sets:
        return get_space(space_id)
    sets.append("updated_at = ?")
    args.append(now_iso())
    with _connect() as c:
        if c.execute(f"update spaces set {', '.join(sets)} where id = ?", [*args, space_id]).rowcount == 0:
            return None
    return get_space(space_id)


def favorites(user: str) -> set[str]:
    """Ids of the spaces `user` starred."""
    with _connect() as c:
        return {r["space_id"] for r in c.execute("select space_id from space_favorites where username = ?", (user,))}


def set_favorite(space_id: str, user: str, on: bool) -> None:
    with _connect() as c:
        if on:
            c.execute("insert or ignore into space_favorites (space_id, username) values (?, ?)", (space_id, user))
        else:
            c.execute("delete from space_favorites where space_id = ? and username = ?", (space_id, user))


def find_by_name(name: str) -> dict[str, Any] | None:
    """The space called `name` (case-insensitive), oldest first, or None."""
    with _connect() as c:
        r = c.execute("select * from spaces where lower(name) = lower(?) order by created_at limit 1", (name,)).fetchone()
    return _space(r) if r else None


def rename_model(old: str, new: str | None) -> None:
    """A gateway model was renamed (`new` is its alias) or removed (`new` is None, so the space falls back to the routed default)."""
    with _connect() as c:
        c.execute("update spaces set model = ? where model = ?", (new, old))


def delete_space(space_id: str) -> bool:
    with _connect() as c:
        return c.execute("delete from spaces where id = ?", (space_id,)).rowcount > 0


# ---------- conversations and messages ----------

def create_conversation(space_id: str, title: str, username: str = "", kind: str = "chat") -> dict[str, Any]:
    cid, now = uuid.uuid4().hex[:12], now_iso()
    subject = _resolve_subject(username)
    with _connect() as c:
        c.execute("insert into conversations (id, space_id, title, created_at, updated_at, username, kind, subject) values (?,?,?,?,?,?,?,?)",
                  (cid, space_id, sealing.seal_text(title, subject, _CONV_TITLE), now, now, username, kind, subject))
    return get_conversation(cid)  # type: ignore[return-value]


def _conversation(r: sqlite3.Row, titles: sealing.TitleCache) -> dict[str, Any]:
    """A conversation row without its sealing subject; an unreadable title becomes a placeholder, never an error."""
    d = dict(r)
    subject = _row_subject(d.pop("subject", None), d["username"])
    d["title"] = titles.get(d["title"], subject, _CONV_TITLE)
    return d


def get_conversation(conv_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from conversations where id = ?", (conv_id,)).fetchone()
    return _conversation(r, sealing.TitleCache()) if r else None


def list_conversations(space_id: str, user: str | None = None, limit: int = 500, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """The newest `limit` chat conversations of a space (default 500), newest first by (updated_at, id). With `user`, only that person's own chats. `after` is a
    keyset resume clause from `pagination.sql_after(["updated_at", "id"], pager)`."""
    sql, args = "select * from conversations where space_id = ? and kind = 'chat'", [space_id]
    if user is not None:
        sql += " and (username = ? or username = '')"
        args.append(user)
    if after and after[0]:
        sql += f" and {after[0]}"
        args += after[1]
    with _connect() as c:
        rows = c.execute(sql + " order by updated_at desc, id desc limit ?", [*args, max(1, limit)]).fetchall()
    titles = sealing.TitleCache()
    return [_conversation(r, titles) for r in rows]


def rename_conversation(conv_id: str, title: str) -> dict[str, Any] | None:
    with _connect() as c:
        if c.execute("update conversations set title = ? where id = ?", (sealing.seal_text(title, _conversation_subject(c, conv_id), _CONV_TITLE), conv_id)).rowcount == 0:
            return None
    return get_conversation(conv_id)


def delete_conversation(conv_id: str) -> bool:
    with _connect() as c:
        return c.execute("delete from conversations where id = ?", (conv_id,)).rowcount > 0


def count_expired_conversations(cutoff: str, only: Collection[str] | None = None, skip: Collection[str] = ()) -> int:
    """Conversations (every kind) last changed before `cutoff`, in the spaces `only` (None = all) and not in `skip`: the retention purge dry run."""
    scope, args = retention.scope_clause("space_id", only, skip)
    with _connect() as c:
        return c.execute(f"select count(*) from conversations where updated_at < ?{scope}", [cutoff, *args]).fetchone()[0]


def delete_expired_conversations(cutoff: str, limit: int, only: Collection[str] | None = None, skip: Collection[str] = ()) -> int:
    """Delete up to `limit` conversations with their messages, oldest first, in one transaction. Sealed rows go like any other. Returns how many went."""
    scope, args = retention.scope_clause("space_id", only, skip)
    with _connect() as c:
        ids = [r["id"] for r in c.execute(f"select id from conversations where updated_at < ?{scope} order by updated_at limit ?", [cutoff, *args, limit])]
        if ids:
            marks = retention.placeholders(len(ids))
            c.execute(f"delete from messages where conversation_id in ({marks})", ids)
            c.execute(f"delete from conversations where id in ({marks})", ids)
    return len(ids)


def messages(conv_id: str, *, locked_ok: bool = False) -> list[dict[str, Any]]:
    with _connect() as c:
        subject = _conversation_subject(c, conv_id)
        rows = c.execute("select * from messages where conversation_id = ? order by created_at, rowid", (conv_id,)).fetchall()
    return [_message(r, subject, locked_ok=locked_ok) for r in rows]


def get_message(message_id: str, *, locked_ok: bool = False) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from messages where id = ?", (message_id,)).fetchone()
        return _message(r, _conversation_subject(c, r["conversation_id"]), locked_ok=locked_ok) if r else None


def _message_subject(c: sqlite3.Connection, message_id: str) -> str:
    r = c.execute("select conversation_id from messages where id = ?", (message_id,)).fetchone()
    return _conversation_subject(c, r["conversation_id"]) if r else ap.WORKSPACE_SUBJECT


def add_message(conv_id: str, *, role: str, question: str | None = None, content: str = "", sql: str | None = None, columns: Any = None,
                rows: Any = None, row_count: int | None = None, truncated: bool = False, chart: Any = None, attempts: Any = None,
                error: str | None = None, model: str | None = None, duration_ms: int | None = None, statement_id: str | None = None,
                kind: str = "answer", suggestions: list[str] | None = None, trusted: bool = False, trusted_example: dict[str, Any] | None = None) -> dict[str, Any]:
    mid, now = uuid.uuid4().hex[:12], now_iso()
    with _connect() as c:
        subject = _conversation_subject(c, conv_id)
        text = lambda k, v: sealing.seal_text(v, subject, f"messages.{k}")  # noqa: E731
        blob = lambda k, v: sealing.seal_json(v, subject, f"messages.{k}")  # noqa: E731
        c.execute(
            "insert into messages (id, conversation_id, role, question, content, sql, columns, rows, row_count, truncated, chart, attempts, error, "
            "model, duration_ms, statement_id, kind, suggestions, trusted, trusted_example, created_at) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (mid, conv_id, role, text("question", question), text("content", content), text("sql", sql), blob("columns", columns), blob("rows", rows),
             row_count, int(truncated), blob("chart", chart), blob("attempts", attempts), error, model, duration_ms, statement_id, kind,
             blob("suggestions", suggestions or None), int(trusted), blob("trusted_example", trusted_example), now))
        c.execute("update conversations set updated_at = ? where id = ?", (now, conv_id))
    return get_message(mid, locked_ok=True)  # type: ignore[return-value]


def update_message_result(message_id: str, *, sql: str, content: str, columns: Any, rows: Any, row_count: int, truncated: bool, chart: Any,
                          error: str | None, duration_ms: int | None, statement_id: str | None) -> dict[str, Any] | None:
    """The user ran an edited query for this answer: the result replaces the old one, and the rating, review, trusted mark and suggestions no longer apply."""
    with _connect() as c:
        subject = _message_subject(c, message_id)
        cur = c.execute(
            "update messages set sql = ?, content = ?, columns = ?, rows = ?, row_count = ?, truncated = ?, chart = ?, error = ?, duration_ms = ?, "
            "statement_id = ?, kind = 'answer', suggestions = null, trusted = 0, trusted_example = null, feedback = null, feedback_comment = null, "
            "review = null where id = ?",
            (sealing.seal_text(sql, subject, "messages.sql"), sealing.seal_text(content, subject, "messages.content"),
             sealing.seal_json(columns, subject, "messages.columns"), sealing.seal_json(rows, subject, "messages.rows"), row_count, int(truncated),
             sealing.seal_json(chart, subject, "messages.chart"), error, duration_ms, statement_id, message_id))
        if cur.rowcount == 0:
            return None
    return get_message(message_id, locked_ok=True)


def set_feedback(message_id: str, value: int | None, comment: str | None) -> dict[str, Any] | None:
    with _connect() as c:
        sealed = sealing.seal_text(comment, _message_subject(c, message_id), "messages.feedback_comment")
        if c.execute("update messages set feedback = ?, feedback_comment = ? where id = ?", (value, sealed, message_id)).rowcount == 0:
            return None
    return get_message(message_id, locked_ok=True)


def set_review(message_id: str, state: str | None) -> dict[str, Any] | None:
    with _connect() as c:
        if c.execute("update messages set review = ? where id = ?", (state, message_id)).rowcount == 0:
            return None
    return get_message(message_id, locked_ok=True)


def feedback_examples(space_id: str) -> list[dict[str, Any]]:
    """Rated answers of a space the caller may read, newest first: {question, sql, feedback, comment}. Answers of other people stay sealed and are left out."""
    with _connect() as c:
        rows = c.execute(
            "select m.question, m.sql, m.feedback, m.feedback_comment comment, c.subject, c.username from messages m join conversations c on c.id = m.conversation_id "
            "where c.space_id = ? and c.kind = 'chat' and m.feedback is not null and m.error is null and m.sql is not null and m.question is not null order by m.created_at desc limit 200",
            (space_id,)).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        subject = _row_subject(r["subject"], r["username"])
        try:
            out.append({"question": sealing.open_text(r["question"], subject, "messages.question"), "sql": sealing.open_text(r["sql"], subject, "messages.sql"),
                        "feedback": r["feedback"], "comment": sealing.open_text(r["comment"], subject, "messages.feedback_comment")})
        except sealing.DEGRADE:
            continue
    return out


def own_answers(space_id: str, username: str) -> list[dict[str, Any]]:
    """The successful answers `username` got earlier in this space, newest first: {question, sql}. Only that person's own chat conversations are read (never anyone
    else's, sealed or not), and only the question and SQL, never result rows: the SQL runs again so grants and masks apply to the new result."""
    with _connect() as c:
        rows = c.execute(
            "select m.question, m.sql, c.subject, c.username from messages m join conversations c on c.id = m.conversation_id "
            "where c.space_id = ? and c.kind = 'chat' and c.username = ? and m.role = 'assistant' and m.error is null and m.sql is not null and m.question is not null "
            "order by m.created_at desc limit 100", (space_id, username)).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        subject = _row_subject(r["subject"], r["username"])
        try:
            out.append({"question": sealing.open_text(r["question"], subject, "messages.question"), "sql": sealing.open_text(r["sql"], subject, "messages.sql")})
        except sealing.DEGRADE:
            continue
    return out


# ---------- monitoring ----------

def monitor_rows(space_id: str, viewer: str | None = None) -> list[dict[str, Any]]:
    """One row per question asked in the space (any conversation kind), newest first. A question without an answer yet is `pending`. Text of a conversation that
    belongs to someone other than `viewer` is never returned (question and comment are empty, `content_locked` is true): monitoring shows who asked, when, the
    rating and the status, not what was asked."""
    with _connect() as c:
        rows = c.execute(
            "select m.id, m.role, m.content, m.question, m.error, m.feedback, m.feedback_comment, m.review, m.created_at, "
            "c.id cid, c.title, c.kind, c.username, c.subject from messages m join conversations c on c.id = m.conversation_id "
            "where c.space_id = ? order by c.id, m.created_at, m.rowid", (space_id,)).fetchall()
    out: list[dict[str, Any]] = []
    pending: dict[str, dict[str, Any]] = {}
    for raw in rows:
        r = _monitor_source(raw, viewer)
        if r["role"] == "user":
            if r["cid"] in pending:
                p = pending.pop(r["cid"])
                out.append(_monitor_row(p, None))
            pending[r["cid"]] = r
        else:
            asked = pending.pop(r["cid"], None)
            out.append(_monitor_row(asked, r))
    for p in pending.values():
        out.append(_monitor_row(p, None))
    out.sort(key=lambda x: x["created_at"], reverse=True)
    return out


def _monitor_source(r: sqlite3.Row, viewer: str | None) -> dict[str, Any]:
    """The row with its text opened when `viewer` may read it, else emptied and flagged."""
    d = dict(r)
    subject = _row_subject(d.pop("subject"), d["username"])
    try:
        if viewer is not None and d["username"] not in ("", viewer):
            raise ap.Locked()
        for k in ("content", "question", "feedback_comment"):
            d[k] = sealing.open_text(d[k], subject, f"messages.{k}")
        d["content_locked"] = False
    except sealing.DEGRADE:
        d.update(content="", question=None, feedback_comment=None, content_locked=True)
    return d


def _monitor_row(asked: dict[str, Any] | None, answer: dict[str, Any] | None) -> dict[str, Any]:
    base = asked if asked is not None else answer
    assert base is not None
    row = {
        "id": answer["id"] if answer else None,
        "conversation_id": base["cid"],
        "question": (asked["content"] if asked else answer["question"]) or "",
        "type": "benchmark" if base["kind"] == "benchmark" else "normal",
        "rating": ({1: "positive", -1: "negative"}.get(answer["feedback"]) if answer else None),
        "review": answer["review"] if answer else None,
        "comment": answer["feedback_comment"] if answer else None,
        "user": base["username"],
        "status": "pending" if answer is None else "failed" if answer["error"] else "completed",
        "created_at": base["created_at"],
        "updated_at": answer["created_at"] if answer else base["created_at"],
    }
    if base["content_locked"] or (answer is not None and answer["content_locked"]):
        row["content_locked"] = True
    return row


# ---------- benchmarks ----------

def list_benchmarks(space_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        return [dict(r) for r in c.execute("select * from benchmarks where space_id = ? order by created_at, rowid", (space_id,))]


def get_benchmark(bench_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from benchmarks where id = ?", (bench_id,)).fetchone()
    return dict(r) if r else None


def add_benchmark(space_id: str, question: str, sql: str | None, note: str) -> dict[str, Any]:
    bid = uuid.uuid4().hex[:12]
    with _connect() as c:
        c.execute("insert into benchmarks (id, space_id, question, sql, note, created_at) values (?,?,?,?,?,?)", (bid, space_id, question, sql, note, now_iso()))
    return get_benchmark(bid)  # type: ignore[return-value]


def update_benchmark(bench_id: str, question: str, sql: str | None, note: str) -> dict[str, Any] | None:
    with _connect() as c:
        if c.execute("update benchmarks set question = ?, sql = ?, note = ? where id = ?", (question, sql, note, bench_id)).rowcount == 0:
            return None
    return get_benchmark(bench_id)


def delete_benchmark(bench_id: str) -> bool:
    with _connect() as c:
        return c.execute("delete from benchmarks where id = ?", (bench_id,)).rowcount > 0


def create_run(space_id: str, name: str, total: int, created_by: str) -> dict[str, Any]:
    rid, now = uuid.uuid4().hex[:12], now_iso()
    with _connect() as c:
        c.execute("insert into bench_runs (id, space_id, name, status, total, created_by, created_at, updated_at, subject) values (?,?,?,?,?,?,?,?,?)",
                  (rid, space_id, name, "running", total, created_by, now, now, _resolve_subject(created_by)))
    return get_run(rid)  # type: ignore[return-value]


def _run_subject(c: sqlite3.Connection, run_id: str) -> str:
    r = c.execute("select subject, created_by from bench_runs where id = ?", (run_id,)).fetchone()
    return _row_subject(r["subject"], r["created_by"]) if r else ap.WORKSPACE_SUBJECT


def _result(x: sqlite3.Row, subject: str) -> dict[str, Any]:
    """A benchmark result with its generated text opened; what the caller may not read is emptied and `content_locked` is set (the verdict stays)."""
    d = dict(x)
    try:
        for k in _RESULT_TEXT:
            d[k] = sealing.open_text(d[k], subject, f"bench_results.{k}")
        for k in _RESULT_JSON:
            d[k] = sealing.open_json(d[k], subject, f"bench_results.{k}")
    except sealing.DEGRADE:
        d.update(question="", expected_sql=None, generated_sql=None, detail="", expected_preview=None, generated_preview=None, content_locked=True)
    return d


def get_run(run_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from bench_runs where id = ?", (run_id,)).fetchone()
        if not r:
            return None
        subject = _row_subject(r["subject"], r["created_by"])
        res = [_result(x, subject) for x in c.execute("select * from bench_results where run_id = ? order by created_at, rowid", (run_id,))]
    run = {k: v for k, v in dict(r).items() if k != "subject"}
    run["results"] = res
    run["correct"] = sum(1 for x in res if x["verdict"] == "correct")
    run["graded"] = sum(1 for x in res if x["verdict"] in ("correct", "incorrect", "error"))
    run["accuracy"] = round(100 * run["correct"] / run["graded"]) if run["graded"] else None
    return run


def list_runs(space_id: str, limit: int | None = None, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """The runs of a space, newest first by (created_at, id); `limit` keeps only the newest ones (each run is read with its results). `after` is a keyset resume
    clause from `pagination.sql_after(["created_at", "id"], pager)`."""
    resume = f" and {after[0]}" if after and after[0] else ""
    with _connect() as c:
        ids = [r["id"] for r in c.execute(f"select id from bench_runs where space_id = ?{resume} order by created_at desc, id desc limit ?",
                                          (space_id, *(after[1] if resume else []), -1 if limit is None else max(1, limit)))]
    return [r for r in (get_run(i) for i in ids) if r]


def add_result(run_id: str, *, benchmark_id: str | None, question: str, expected_sql: str | None, generated_sql: str | None, verdict: str,
               detail: str, message_id: str | None, expected_preview: Any = None, generated_preview: Any = None) -> None:
    now = now_iso()
    with _connect() as c:
        subject = _run_subject(c, run_id)
        text = lambda k, v: sealing.seal_text(v, subject, f"bench_results.{k}")  # noqa: E731
        blob = lambda k, v: sealing.seal_json(v, subject, f"bench_results.{k}")  # noqa: E731
        c.execute("insert into bench_results (id, run_id, benchmark_id, question, expected_sql, generated_sql, verdict, detail, message_id, "
                  "expected_preview, generated_preview, created_at) values (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (uuid.uuid4().hex[:12], run_id, benchmark_id, text("question", question), text("expected_sql", expected_sql),
                   text("generated_sql", generated_sql), verdict, text("detail", detail), message_id, blob("expected_preview", expected_preview),
                   blob("generated_preview", generated_preview), now))
        c.execute("update bench_runs set done = done + 1, updated_at = ? where id = ?", (now, run_id))


def finish_run(run_id: str, status: str) -> None:
    with _connect() as c:
        c.execute("update bench_runs set status = ?, updated_at = ? where id = ?", (status, now_iso(), run_id))


def fail_stale_runs() -> None:
    """A server restart interrupts running benchmark runs; mark them failed so the page does not wait on them forever."""
    with _connect() as c:
        c.execute("update bench_runs set status = 'failed', updated_at = ? where status = 'running'", (now_iso(),))


def delete_run(run_id: str) -> bool:
    with _connect() as c:
        return c.execute("delete from bench_runs where id = ?", (run_id,)).rowcount > 0


# ---------- encryption at rest: migration, verification, legal access ----------

_TABLE_COLUMNS = {"conversations": ["title"], "messages": [*_MSG_TEXT, *_MSG_JSON], "bench_results": [*_RESULT_TEXT, *_RESULT_JSON]}
_TABLES = tuple(_TABLE_COLUMNS)


def _count() -> tuple[int, int]:
    sealed = plain = 0
    with _connect() as c:
        for table, columns in _TABLE_COLUMNS.items():
            s, p = sealing.count_rows(c, table, columns)
            sealed, plain = sealed + s, plain + p
    return sealed, plain


def _reseal_columns(c: sqlite3.Connection, table: str, r: sqlite3.Row, subject: str) -> bool:
    new: dict[str, Any] = {}
    for column in _TABLE_COLUMNS[table]:
        value, changed = sealing.reseal_text(r[column], subject, f"{table}.{column}")
        if changed:
            new[column] = value
    if new:
        c.execute(f"update {table} set {', '.join(f'{k} = ?' for k in new)} where rowid = ?", [*new.values(), r["_rowid"]])
    return bool(new)


def _reseal_conversation(c: sqlite3.Connection, r: sqlite3.Row) -> bool:
    """Seals the title and records the sealing subject of a conversation written before it was stored."""
    subject = _row_subject(r["subject"], r["username"])
    title, changed = sealing.reseal_text(r["title"], subject, _CONV_TITLE)
    if not changed and r["subject"]:
        return False
    c.execute("update conversations set title = ?, subject = ? where rowid = ?", (title, subject, r["_rowid"]))
    return True


def _reseal_batch(limit: int, cursor: str | None) -> tuple[int, str | None]:
    """The cursor is "<table>:<rowid>": conversations first (they fix the subject of their messages), then messages, then benchmark results."""
    table, _, rowid = (cursor or f"{_TABLES[0]}:0").partition(":")
    subjects: dict[str, str] = {}

    def rebuild(c: sqlite3.Connection, r: sqlite3.Row) -> bool:
        if table == "conversations":
            return _reseal_conversation(c, r)
        key = r["conversation_id"] if table == "messages" else r["run_id"]
        if key not in subjects:
            subjects[key] = _conversation_subject(c, key) if table == "messages" else _run_subject(c, key)
        return _reseal_columns(c, table, r, subjects[key])

    changed, nxt = sealing.run_batch(_connect, table, limit, rowid, rebuild)
    if nxt is not None:
        return changed, f"{table}:{nxt}"
    following = _TABLES.index(table) + 1
    return changed, f"{_TABLES[following]}:0" if following < len(_TABLES) else None


def _plaintext_scan(marker: str) -> list[str]:
    with _connect() as c:
        return sealing.scan_columns(c, _TABLE_COLUMNS, marker)


def _version_counts() -> dict[int, int]:
    with _connect() as c:
        return sealing.version_counts_all(c, _TABLE_COLUMNS)


ap.register_target(ap.Target(name="vyx_spaces_conversations", label="Vyx space conversations and benchmark results", count=_count,
                             reseal_batch=_reseal_batch, plaintext_scan=_plaintext_scan, version_counts=_version_counts))


def _owner_condition(owner_id: str) -> tuple[str, list[Any]]:
    """Conversations of the person `owner_id`: the ones sealed under their subject and older ones recorded only by username."""
    try:
        principal = settings_store.get_principal(owner_id)
    except settings_store.StoreError:
        return "subject = ?", [ap.user_subject(owner_id)]
    legacy = "username = ''" if settings_store.owner()["id"] == owner_id else "0"
    return f"(subject = ? or (subject is null and (username = ? or {legacy})))", [ap.user_subject(owner_id), principal["username"]]


def _legal_list(owner_id: str, limit: int, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
    where, args = _owner_condition(owner_id)
    with _connect() as c:
        rows = c.execute(f"select rowid as _rowid, * from conversations where {where} and rowid < ? order by rowid desc limit ?",
                         [*args, sealing.page_after(cursor), limit]).fetchall()
    titles = sealing.TitleCache()
    items = [{"id": r["id"], "title": titles.get(r["title"], ap.user_subject(owner_id), _CONV_TITLE), "space_id": r["space_id"], "kind": r["kind"],
              "updated_at": r["updated_at"]} for r in rows]
    return items, str(rows[-1]["_rowid"]) if len(rows) >= limit else None


def _legal_get(owner_id: str, conv_id: str) -> dict[str, Any] | None:
    where, args = _owner_condition(owner_id)
    with _connect() as c:
        r = c.execute(f"select id from conversations where id = ? and {where}", [conv_id, *args]).fetchone()
    if r is None:
        return None
    return {**(get_conversation(conv_id) or {}), "messages": messages(conv_id)}


legal.register_reader("vyx-conversation", _legal_list, _legal_get)
