# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Helpers the AI content stores (Vyx chats, Vyx spaces, Playground, query history) share to keep text sealed at rest with `app.aiprotect`.

Write paths call `seal_text` / `seal_json` (they seal when workspace sealing is on and leave the value in clear otherwise); read paths call `open_text` /
`open_json`, which pass legacy plaintext through. A value is "plaintext" when it is non-empty and not a sealed token: that is what the migration target
of each store looks for.
"""
import json
import sqlite3
from typing import Any, Callable

from app import aiprotect as ap
from app.aiprotect import authz

LOCKED_TITLE = "Locked"
ERASED_TITLE = "Erased chat"
UNREADABLE_TITLE = "Unreadable (key missing)"  # the key of the subject is not in this workspace's keyring (a restore without the recovery bundle) or the token is damaged
# Stored values that carry no content: schema defaults and empty JSON containers are never sealed.
EMPTY = ("", "[]", "{}", "null")
UNREADABLE = (ap.Locked, ap.Erased)
DEGRADE = (ap.AiProtectError,)  # every refusal a LIST turns into a placeholder or metadata (never a failed page); opening one item still raises the structured error
KEY_MISSING_STATUS = 409
SEALED_LIKE = ap.SEALED_PREFIX + "%"
ROWID_CEILING = 2**62  # above every real rowid: a listing that pages downwards starts here


def encode_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def page_after(cursor: str | None) -> int:
    """The rowid bound of the next page of a listing that pages downwards (the legal-access readers): the cursor, or the ceiling for the first page."""
    return int(cursor) if cursor else ROWID_CEILING


def seal_text(value: str | None, subject: str, label: str) -> str | None:
    """`value` sealed under `subject` when sealing is on; None and empty text stay as they are."""
    if value is None or value in EMPTY or not ap.sealing_enabled():
        return value
    return ap.seal(value, subject=subject, label=label)


def seal_json(value: Any, subject: str, label: str) -> str | None:
    """The JSON text of `value` (None stays None), sealed like `seal_text`."""
    return None if value is None else seal_text(encode_json(value), subject, label)


def open_text(token: str | None, subject: str, label: str) -> str | None:
    """The text behind `token`; legacy plaintext is returned as is. Raises `Locked` / `Erased` for sealed content the caller may not read."""
    if token is None or token == "":
        return token
    return ap.open(token, subject=subject, label=label)


def open_json(token: str | None, subject: str, label: str) -> Any:
    text = open_text(token, subject, label)
    return json.loads(text) if text else None


def open_or(token: str | None, subject: str, label: str, locked: str, erased: str, unreadable: str | None = None) -> str | None:
    """Like `open_text`, but content that cannot be read becomes a placeholder, whatever the reason (a list never answers 403/410/409 for one unreadable item).
    `unreadable` (default: the key-missing title) is shown for a missing key or a damaged token."""
    try:
        return open_text(token, subject, label)
    except ap.Erased:
        return erased
    except ap.Locked:
        return locked
    except ap.AiProtectError:
        return UNREADABLE_TITLE if unreadable is None else unreadable


class TitleCache:
    """Decrypted titles for the length of one request: a dict held by the caller, never shared between requests."""

    def __init__(self) -> None:
        self._values: dict[tuple[str, str], str | None] = {}

    def get(self, token: str | None, subject: str, label: str, locked: str = LOCKED_TITLE, erased: str = ERASED_TITLE) -> str | None:
        key = (subject, token or "")
        if key not in self._values:
            self._values[key] = open_or(token, subject, label, locked, erased)
        return self._values[key]


def needs_seal(value: str | None) -> bool:
    """True for plaintext content and for a token that is not on the current data key version (the migration seals or re-seals it)."""
    if value is None or value in EMPTY:
        return False
    return not ap.is_sealed(value) or ap.token_version(value) != ap.current_version()


def skippable(error: ap.AiProtectError) -> bool:
    """Whether a migration may leave the row as it is: its subject was erased, its key is missing here or the token is damaged. Other errors (a key provider
    that cannot be reached) are retried by failing the job."""
    return isinstance(error, (ap.Erased, ap.Corrupt)) or (isinstance(error, ap.KeyringError) and error.status == KEY_MISSING_STATUS)


def reseal_text(value: str | None, subject: str, label: str) -> tuple[str | None, bool]:
    """(new stored value, changed). Runs inside `authz.system`. Content that can never be read again (erased subject, missing key, damaged token) is left as it is."""
    if not needs_seal(value):
        return value, False
    try:
        plain = ap.open(value, subject=subject, label=label)  # type: ignore[arg-type]
    except ap.AiProtectError as e:
        if not skippable(e):
            raise
        return value, False
    return ap.seal(plain, subject=subject, label=label), True


def plain_condition(columns: list[str]) -> str:
    """SQL that is true for a row holding plaintext in any of `columns`."""
    parts = [f"({c} is not null and {c} not in ('', '[]', '{{}}', 'null') and {c} not like '{SEALED_LIKE}')" for c in columns]
    return "(" + " or ".join(parts) + ")"


def sealed_condition(columns: list[str]) -> str:
    return "(" + " or ".join(f"{c} like '{SEALED_LIKE}'" for c in columns) + ")"


def count_rows(conn: sqlite3.Connection, table: str, columns: list[str], extra_plain: str | None = None, where: str = "1") -> tuple[int, int]:
    """(rows whose content is all sealed, rows holding plaintext) for `table`; `extra_plain` adds a row-level plaintext condition."""
    plain = plain_condition(columns) if extra_plain is None else f"({plain_condition(columns)} or {extra_plain})"
    plain_n = conn.execute(f"select count(*) from {table} where {where} and {plain}").fetchone()[0]
    sealed_n = conn.execute(f"select count(*) from {table} where {where} and not {plain} and {sealed_condition(columns)}").fetchone()[0]
    return sealed_n, plain_n


def version_counts(conn: sqlite3.Connection, table: str, columns: list[str], where: str = "1") -> dict[int, int]:
    """Sealed values of `columns` per data key version (the retirement of an old key and the status page need to know what still depends on it)."""
    out: dict[int, int] = {}
    start = len(ap.SEALED_PREFIX) + 1  # the version follows "ai1." and ends at the next dot
    for column in columns:
        for version, n in conn.execute(f"select cast(substr({column}, {start}, instr(substr({column}, {start}), '.') - 1) as integer), count(*) from {table}"
                                       f" where {where} and {column} like '{SEALED_LIKE}' group by 1"):
            out[version] = out.get(version, 0) + n
    return out


def version_counts_all(conn: sqlite3.Connection, spec: dict[str, list[str]]) -> dict[int, int]:
    """`version_counts` summed over every table of `spec` ({table: [sealed columns]})."""
    out: dict[int, int] = {}
    for table, columns in spec.items():
        for version, n in version_counts(conn, table, columns).items():
            out[version] = out.get(version, 0) + n
    return out


def scan_columns(conn: sqlite3.Connection, spec: dict[str, list[str]], marker: str) -> list[str]:
    """"table.column" of every column of `spec` that still holds `marker` in clear."""
    found: list[str] = []
    for table, columns in spec.items():
        for column in columns:
            if conn.execute(f"select 1 from {table} where instr({column}, ?) > 0 limit 1", (marker,)).fetchone():
                found.append(f"{table}.{column}")
    return found


def harden(conn: sqlite3.Connection) -> None:
    """Zero freed pages and cells of this connection, so replaced plaintext does not stay in the file (`pragma secure_delete` is per connection)."""
    conn.execute("pragma secure_delete=on")


def checkpoint(conn: sqlite3.Connection) -> None:
    """Fold the write-ahead log into the database and truncate it, so plaintext frames of replaced pages leave the disk. Needs a committed connection."""
    conn.commit()
    conn.execute("pragma wal_checkpoint(TRUNCATE)")


def batch(conn: sqlite3.Connection, table: str, limit: int, cursor: str | None, where: str = "1") -> list[sqlite3.Row]:
    """The next `limit` rows of `table` after rowid `cursor`, oldest rowid first (`select rowid as _rowid, *`)."""
    return conn.execute(f"select rowid as _rowid, * from {table} where {where} and rowid > ? order by rowid limit ?", (int(cursor or 0), limit)).fetchall()


def next_cursor(rows: list[sqlite3.Row], limit: int) -> str | None:
    """The cursor for the following batch, None when this one was the last."""
    return str(rows[-1]["_rowid"]) if len(rows) >= limit else None


def run_batch(connect: Callable[[], Any], table: str, limit: int, cursor: str | None, rebuild: Callable[[sqlite3.Connection, sqlite3.Row], bool],
              where: str = "1") -> tuple[int, str | None]:
    """One migration batch: `rebuild(conn, row)` re-seals one row and returns whether it changed anything. All rows of the batch commit together (one
    transaction) under `authz.system`, then the log is checkpointed. Returns (rows changed, next cursor)."""
    changed = 0
    with authz.system("ai data protection migration"), connect() as conn:
        rows = batch(conn, table, limit, cursor, where)
        for r in rows:
            changed += bool(rebuild(conn, r))
        conn.commit()
        checkpoint(conn)
        return changed, next_cursor(rows, limit)

