# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Encryption at rest of the Playground's conversations (ai.sqlite): the migration/verification target and the legal-access reader.

The sealing itself happens in `app.stores.ai` (title and config of a conversation, content and tool calls of a message, under the subject of the conversation's
owner). Model and provider rows, virtual keys and the spend log hold no prompts or answers and stay as they are. This module is separate because the LiteLLM
proxy process imports `app.stores.ai` and must not load the protection package; the Playground router registers it.
"""
import sqlite3
from typing import Any

from app import aiprotect as ap
from app.aiprotect import legal
from app.stores import ai as store
from app.stores import sealing
from app.stores import settings as settings_store

_TABLE_COLUMNS = {"conversations": ["title", "config"], "chat_messages": ["content", "tool_calls"]}
_TABLES = tuple(_TABLE_COLUMNS)


def _count() -> tuple[int, int]:
    sealed = plain = 0
    with store._connect() as c:
        for table, columns in _TABLE_COLUMNS.items():
            s, p = sealing.count_rows(c, table, columns)
            sealed, plain = sealed + s, plain + p
    return sealed, plain


def _reseal_batch(limit: int, cursor: str | None) -> tuple[int, str | None]:
    """The cursor is "<table>:<rowid>": conversations first, then messages."""
    table, _, rowid = (cursor or f"{_TABLES[0]}:0").partition(":")
    subjects: dict[str, str] = {}

    def rebuild(c: sqlite3.Connection, r: sqlite3.Row) -> bool:
        if table == "conversations":
            subject = store._subject_of(r["owner"])
        else:
            key = r["conversation_id"]
            subject = subjects[key] = subjects.get(key) or store._conversation_subject(c, key)
        new: dict[str, Any] = {}
        for column in _TABLE_COLUMNS[table]:
            value, changed = sealing.reseal_text(r[column], subject, f"{table}.{column}")
            if changed:
                new[column] = value
        if new:
            c.execute(f"update {table} set {', '.join(f'{k} = ?' for k in new)} where rowid = ?", [*new.values(), r["_rowid"]])
        return bool(new)

    changed, nxt = sealing.run_batch(store._connect, table, limit, rowid, rebuild)
    if nxt is not None:
        return changed, f"{table}:{nxt}"
    following = _TABLES.index(table) + 1
    return changed, f"{_TABLES[following]}:0" if following < len(_TABLES) else None


def _plaintext_scan(marker: str) -> list[str]:
    with store._connect() as c:
        return sealing.scan_columns(c, _TABLE_COLUMNS, marker)


def _version_counts() -> dict[int, int]:
    with store._connect() as c:
        return sealing.version_counts_all(c, _TABLE_COLUMNS)


def _owner_condition(owner_id: str) -> tuple[str, list[Any]]:
    """Conversations of `owner_id`; those saved before ownership was recorded belong to the workspace owner."""
    try:
        legacy = settings_store.owner()["id"] == owner_id
    except settings_store.StoreError:
        legacy = False
    return "(owner = ? or (owner is null and ?))", [owner_id, int(legacy)]


def _legal_list(owner_id: str, limit: int, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
    where, args = _owner_condition(owner_id)
    with store._connect() as c:
        rows = c.execute(f"select rowid as _rowid, * from conversations where {where} and rowid < ? order by rowid desc limit ?",
                         [*args, sealing.page_after(cursor), limit]).fetchall()
    titles = sealing.TitleCache()
    items = [{"id": r["id"], "title": titles.get(r["title"], ap.user_subject(owner_id), "conversations.title"), "updated_at": r["updated_at"]} for r in rows]
    return items, str(rows[-1]["_rowid"]) if len(rows) >= limit else None


def _legal_get(owner_id: str, conv_id: str) -> dict[str, Any] | None:
    where, args = _owner_condition(owner_id)
    with store._connect() as c:
        if c.execute(f"select 1 from conversations where id = ? and {where}", [conv_id, *args]).fetchone() is None:
            return None
    conv = store.get_conversation(conv_id)
    return {**conv, "messages": store.conversation_messages(conv_id)} if conv else None


def register() -> None:
    """Registers the target and the legal-access reader (replacing earlier registrations of the same name: safe to call again)."""
    ap.register_target(ap.Target(name="playground", label="Playground conversations", count=_count, reseal_batch=_reseal_batch, plaintext_scan=_plaintext_scan,
                                 version_counts=_version_counts))
    legal.register_reader("playground", _legal_list, _legal_get)
