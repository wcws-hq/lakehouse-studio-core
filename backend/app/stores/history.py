# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Query history store: one row per executed statement (SQLite, backend/data/history.sqlite)."""
import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator
from app.auth import config as auth_config
from app.auth import rbac
from app import aiprotect as ap
from app.aiprotect import legal
from app.stores import sealing
from app.stores import settings as settings_store
from app.paths import data_file

DB_PATH = data_file("history.sqlite")

# Statements run by the AI assistant or exported from the AI surface are sealed at rest when `ai_protection.seal_query_history` is on (source values written
# by the SQL router: the editor sends "Vyx" for assistant runs, exports record "Export").
AI_SOURCES = ("vyx", "export")
_AI_SOURCE_SQL = "lower(source) in ('vyx', 'export')"
HISTORY_LABEL = "history.statement"
ERROR_LABEL = "history.error"
TITLE_CHARS = 80

_SCHEMA = """
create table if not exists history (
    id text primary key,
    statement text not null,
    status text not null,
    error text,
    duration_ms integer not null,
    row_count integer not null,
    truncated integer not null default 0,
    engine text not null,
    schema_name text,
    source text not null,
    user text not null,
    started_at text not null,
    ai text
);
create index if not exists history_started_at on history (started_at desc);
"""

_FIRST_WORD = re.compile(r"[A-Za-z]+")

_init_lock = threading.Lock()
_initialized = False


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
                conn.executescript(_SCHEMA)
                added = {r[1] for r in conn.execute("pragma table_info(history)")}
                for column, ddl in (("subject", "text"), ("search_text", "text not null default ''"), ("statement_type", "text")):  # sealing of AI statements
                    if column not in added:
                        conn.execute(f"alter table history add column {column} {ddl}")
                if "ai" not in {r[1] for r in conn.execute("pragma table_info(history)")}:  # history written before the document functions existed
                    conn.execute("alter table history add column ai text")
                _initialized = True
        yield conn
        conn.commit()
    finally:
        conn.close()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def is_ai_source(source: str) -> bool:
    return source.strip().lower() in AI_SOURCES


def _subject_of(user: str) -> str:
    """The sealing subject of the person who ran a statement: the current principal when it is them, else the person with that username (the workspace owner
    when authentication is off and the name is unknown)."""
    from app.governance.context import current_principal  # lazy: the governance package imports the stores
    current = current_principal()
    if current.get("username") == user:
        return ap.user_subject(current["id"])
    other = settings_store.principal_by_username(user)
    return ap.user_subject((other or settings_store.owner())["id"])


def _statement_type(statement: str) -> str | None:
    m = _FIRST_WORD.match(statement.lstrip())
    return m.group(0).upper() if m else None


def record(*, statement: str, status: str, error: str | None, duration_ms: int, row_count: int, truncated: bool,
           engine: str, schema_name: str | None, source: str, user: str, started_at: str, ai: dict[str, Any] | None = None, statement_id: str | None = None) -> str:
    """One history row, stored under `statement_id` (made here when the caller did not know it before the run: the lineage a run wrote carries the id, see
    `governance/lineage_capture.py`). `ai` is what the document functions (`ai_extract`, ...) spent in the statement: calls, cache_hits, pages, tokens_in, tokens_out, errors and more
    (`app.engines.statement.Meter.snapshot`); None for a statement that called none. A statement of an AI source is stored sealed (statement and error; the
    blind search text and the statement type stay searchable) when the workspace seals query history."""
    statement_id = statement_id or str(uuid.uuid4())
    stored, stored_error, subject, tokens, kind = statement, error, None, "", None
    if is_ai_source(source) and ap.sealing_enabled() and ap.seal_query_history():
        subject = _subject_of(user)
        stored, stored_error = sealing.seal_text(statement, subject, HISTORY_LABEL), sealing.seal_text(error, subject, ERROR_LABEL)
        tokens, kind = ap.blind_tokens(statement), _statement_type(statement)
    with _connect() as c:
        c.execute(
            "insert into history (id, statement, status, error, duration_ms, row_count, truncated, engine, schema_name, "
            "source, user, started_at, ai, subject, search_text, statement_type) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (statement_id, stored, status, stored_error, duration_ms, row_count, int(truncated), engine, schema_name,
             source, user, started_at, json.dumps(ai) if ai else None, subject, tokens, kind))
    return statement_id


def _row(r: sqlite3.Row, degrade: bool = True) -> dict[str, Any]:
    """A history item as the API returns it. A sealed statement is opened for its owner; for anyone else (an administrator or auditor listing every person's
    history) the statement and error are null and `content_locked` is true: the metadata stays. `degrade` (lists) also turns a missing key or a damaged token into
    that metadata-only form; opening one item (`degrade=False`) lets those errors through as their structured 409."""
    d = dict(r)
    subject, _tokens, _kind = d.pop("subject", None), d.pop("search_text", None), d.pop("statement_type", None)
    d["truncated"] = bool(d["truncated"])
    d["ai"] = json.loads(d["ai"]) if d.get("ai") else None
    if subject is not None:
        try:
            d["statement"] = sealing.open_text(d["statement"], subject, HISTORY_LABEL)
            d["error"] = sealing.open_text(d["error"], subject, ERROR_LABEL)
        except sealing.DEGRADE if degrade else sealing.UNREADABLE:
            d["statement"], d["error"], d["content_locked"] = None, None, True
    return d


def visible_user(principal: dict[str, Any]) -> str | None:
    """The only user whose statements `principal` may read, or None when every statement is visible: authentication is off, or the
    principal administers the workspace or reads its audit log."""
    if not auth_config.enabled() or rbac.has_any(principal["id"], "admin.manage", "audit.read"):
        return None
    return principal["username"]


def get(statement_id: str, only_user: str | None = None) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from history where id = ?" + ("" if only_user is None else " and user = ?"),
                      (statement_id,) if only_user is None else (statement_id, only_user)).fetchone()
    return _row(r, degrade=False) if r else None


def _esc(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _as_list(v: "str | list[str] | None") -> list[str]:
    return [] if v is None or v == "" else [v] if isinstance(v, str) else list(v)


def search(*, text: str | None, status: "str | list[str] | None", engine: "str | list[str] | None",
           source: "str | list[str] | None", user: "str | list[str] | None", statement_id: str | None, min_duration_ms: int | None, max_duration_ms: int | None,
           since: str | None, until: str | None = None, statement_type: "str | list[str] | None" = None,
           limit: int, offset: int, only_user: str | None = None, uses_ai: bool = False,
           after: tuple[str, list[Any]] | None = None) -> tuple[list[dict[str, Any]], int]:
    """One page, newest first with the statement id as the tiebreaker. `after` is a keyset resume clause (app.pagination.sql_after over started_at, id) that cuts the rows
    but not the total, which always counts every match."""
    where, args = [], []
    if only_user is not None:
        where.append("user = ?")
        args.append(only_user)
    if uses_ai:
        where.append("ai is not null")
    if text:
        # Plaintext statements match by substring; sealed ones by whole words through the blind index, and only the caller's own (an administrator cannot
        # probe other people's sealed statements for a word).
        from app.governance.context import current_principal  # lazy: the governance package imports the stores
        plain, terms = "statement like ? escape '\\'", ap.blind_query_terms(text)
        if terms:
            where.append(f"((subject is null and {plain}) or (subject = ? and " + " and ".join("search_text like ?" for _ in terms) + "))")
            args += [_esc(text), ap.user_subject(current_principal()["id"]), *[f"% {t} %" for t in terms]]
        else:
            where.append(f"(subject is null and {plain})")
            args.append(_esc(text))
    for col, vals in (("status", status), ("engine", engine), ("source", source), ("user", user)):
        vals = _as_list(vals)
        if vals:
            where.append(f"{col} in ({','.join('?' * len(vals))})")
            args += vals
    if statement_id:
        where.append("id = ?")
        args.append(statement_id)
    statement_type = _as_list(statement_type)
    if statement_type:
        # The statement type is the first keyword, ignoring leading whitespace.
        where.append("(" + " or ".join("(subject is null and upper(ltrim(statement, ' \t\r\n')) like ?) or (subject is not null and statement_type = ?)"
                                      for _ in statement_type) + ")")
        for t in statement_type:
            args += [t.upper() + "%", t.upper()]
    if min_duration_ms is not None:
        where.append("duration_ms >= ?")
        args.append(min_duration_ms)
    if max_duration_ms is not None:
        where.append("duration_ms <= ?")
        args.append(max_duration_ms)
    if since:
        where.append("started_at >= ?")
        args.append(since)
    if until:
        where.append("started_at <= ?")
        args.append(until)
    clause = (" where " + " and ".join(where)) if where else ""
    page_clause = clause if after is None or not after[0] else (clause + " and " if clause else " where ") + after[0]
    page_args = args if after is None else [*args, *after[1]]
    with _connect() as c:
        total = c.execute("select count(*) from history" + clause, args).fetchone()[0]
        rows = c.execute("select * from history" + page_clause + " order by started_at desc, id desc limit ? offset ?",
                         [*page_args, limit, offset]).fetchall()
    return [_row(r) for r in rows], total


def run_counts(statements: list[str], since: str) -> dict[str, int]:
    """Executions per exact statement text since `since` (used for the saved-query usage badge)."""
    if not statements:
        return {}
    unique = list(dict.fromkeys(statements))
    out: dict[str, int] = {}
    with _connect() as c:
        for i in range(0, len(unique), 500):
            chunk = unique[i:i + 500]
            rows = c.execute(
                f"select statement, count(*) from history where started_at >= ? and statement in ({','.join('?' * len(chunk))}) "
                "group by statement", [since, *chunk]).fetchall()
            out.update({r[0]: r[1] for r in rows})
    return out


def facets(only_user: str | None = None) -> dict[str, list[str]]:
    where, args = ("", []) if only_user is None else (" where user = ?", [only_user])
    plain_where = (where + " and subject is null") if where else " where subject is null"
    with _connect() as c:
        types = {m.group(0).upper() for (head,) in c.execute("select substr(ltrim(statement, ' \t\r\n'), 1, 24) from history" + plain_where, args)
                 if (m := _FIRST_WORD.match(head))}
        types |= {r[0] for r in c.execute("select distinct statement_type from history" + where + (" and" if where else " where") + " subject is not null "
                                          "and statement_type is not null", args)}
        return {
            "engines": [r[0] for r in c.execute("select distinct engine from history" + where + " order by 1", args)],
            "sources": [r[0] for r in c.execute("select distinct source from history" + where + " order by 1", args)],
            "users": [r[0] for r in c.execute("select distinct user from history" + where + " order by 1", args)],
            "statement_types": sorted(types),
        }


# ---------- encryption at rest: migration, verification, legal access ----------

def _seals_ai() -> bool:
    return ap.sealing_enabled() and ap.seal_query_history()


def _count() -> tuple[int, int]:
    """(sealed statements, plaintext statements of AI sources); plaintext AI statements only count while the workspace seals query history."""
    with _connect() as c:
        sealed = c.execute("select count(*) from history where subject is not null").fetchone()[0]
        plain = c.execute(f"select count(*) from history where subject is null and statement != '' and {_AI_SOURCE_SQL}").fetchone()[0] if _seals_ai() else 0
    return sealed, plain


def _reseal_row(c: sqlite3.Connection, r: sqlite3.Row) -> bool:
    """Seals a plaintext AI statement (when query history sealing is on) or moves a sealed one to the current key version, and rebuilds its blind search text."""
    if not r["statement"]:
        return False
    if r["subject"] is None and not _seals_ai():
        return False
    subject = r["subject"] or _subject_of(r["user"])
    statement, changed_statement = sealing.reseal_text(r["statement"], subject, HISTORY_LABEL)
    error, changed_error = sealing.reseal_text(r["error"], subject, ERROR_LABEL)
    if r["subject"] is not None and not (changed_statement or changed_error):
        return False
    try:
        plain = sealing.open_text(r["statement"], subject, HISTORY_LABEL) or ""
    except ap.AiProtectError as e:
        if not sealing.skippable(e):
            raise
        return False
    c.execute("update history set statement = ?, error = ?, subject = ?, search_text = ?, statement_type = ? where rowid = ?",
              (statement, error, subject, ap.blind_tokens(plain), _statement_type(plain), r["_rowid"]))
    return True


def _reseal_batch(limit: int, cursor: str | None) -> tuple[int, str | None]:
    return sealing.run_batch(_connect, "history", limit, cursor, _reseal_row, where=_AI_SOURCE_SQL)


def _plaintext_scan(marker: str) -> list[str]:
    if not _seals_ai():
        return []
    with _connect() as c:
        return [f"history.{column}" for column in ("statement", "error")
                if c.execute(f"select 1 from history where subject is null and {_AI_SOURCE_SQL} and instr({column}, ?) > 0 limit 1", (marker,)).fetchone()]


def _version_counts() -> dict[int, int]:
    with _connect() as c:
        return sealing.version_counts(c, "history", ["statement", "error"], where="subject is not null")


ap.register_target(ap.Target(name="query_history_ai", label="Query history of AI statements", count=_count, reseal_batch=_reseal_batch,
                             plaintext_scan=_plaintext_scan, version_counts=_version_counts))


def _legal_list(owner_id: str, limit: int, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
    with _connect() as c:
        rows = c.execute("select rowid as _rowid, * from history where subject = ? and rowid < ? order by rowid desc limit ?",
                         (ap.user_subject(owner_id), sealing.page_after(cursor), limit)).fetchall()
    items = []
    for r in rows:
        item = _row(r)
        items.append({"id": item["id"], "title": (item["statement"] or "")[:TITLE_CHARS], "status": item["status"], "source": item["source"],
                      "started_at": item["started_at"]})
    return items, str(rows[-1]["_rowid"]) if len(rows) >= limit else None


def _legal_get(owner_id: str, statement_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from history where id = ? and subject = ?", (statement_id, ap.user_subject(owner_id))).fetchone()
    return _row(r) if r else None


legal.register_reader("history-ai", _legal_list, _legal_get)
