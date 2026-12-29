# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Chinese, Japanese and Korean full-text search for a Managed PostgreSQL database: the `lakebase_tokenizer` functions, installed per database, and a search preview.

PostgreSQL's own full-text search cannot split text that has no spaces: `to_tsvector('simple', '现代分布式文件系统')` is one word, and `pg_trgm` finds no trigrams in
CJK text. No OS package fixes that on the servers this application runs (the usual ones, zhparser, PGroonga and pg_bigm, are not in Ubuntu 24.04), so the tokenizer
is plain SQL (`lakebase_tokenizer.sql`) that runs on stock PostgreSQL 13 or later: text is normalised (NFKC, lower case) and every Han, kana or hangul run becomes
single characters and overlapping character pairs. It is bigram segmentation, not a dictionary tokenizer: recall is high, precision is lower than with a word list,
and the index is larger. The functions are IMMUTABLE, so they work in generated columns and expression indexes.

Enabling creates the schema `lakebase_tokenizer` in one database, owned by the administrator role, in one transaction, and calling it again changes nothing (a newer
version replaces the functions in place). The SQL role may use the schema and cannot change it (the schema is one of `pg_sandbox.RESERVED_SCHEMAS`). Disabling drops it
and is refused while a column or index uses it. The preview reads a table as the SQL role (read only, with its time limit), so PostgreSQL's grants apply.
Identifiers go through `psycopg.sql`, text through parameters, and the configuration name is checked against `CONFIGS` before it reaches SQL.
"""
from pathlib import Path
from typing import Any

import psycopg
from psycopg import errors as pgerr
from psycopg import sql
from psycopg.rows import dict_row

from app.engines import EngineError, pg_sandbox
from app.lakebase import extensions, instances
from app.lakebase import sql as lbsql
from app.lakebase.errors import Conflict, LakebaseError, NotFound
from app.lakebase.extensions import database_name

SCHEMA = pg_sandbox.SEARCH_SCHEMA
VERSION = "1.0.0"
SCRIPT = Path(__file__).with_name("lakebase_tokenizer.sql")
MIN_SERVER_VERSION = 130000  # normalize() (Unicode normalisation) arrived in PostgreSQL 13
INSTALL_TIMEOUT_MS = 60_000
PREVIEW_TIMEOUT_MS = 10_000
PREVIEW_TEXT_CHARS = 300
PREVIEW_LIMIT_DEFAULT = 10
PREVIEW_LIMIT_MAX = 50
QUERY_MAX_CHARS = 500
LIST_LIMIT_DEFAULT = 200
LIST_LIMIT_MAX = 500
TEXT_TYPES = ("text", "varchar", "bpchar")
MODES = {"plain": "plainto_tsquery_cjk", "operators": "to_tsquery_cjk"}
CONFIGS: dict[str, str] = {
    "tokenizer_chinese": "Han characters, kana and hangul are kept apart. For Chinese, Simplified or Traditional.",
    "tokenizer_japanese": "Han and kana form one run, so words that mix kanji and kana (食べ物, お問い合わせ) stay together. Hangul is its own run.",
    "tokenizer_korean": "Han (hanja) and hangul form one run (大韓민국). Kana is its own run.",
}
INSTALL_LOCK = "lakebase_tokenizer"  # advisory lock key: two enables at once wait for each other


def _version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in text.split(".") if p.isdigit())


def _installed(conn: psycopg.Connection) -> str | None:
    """The installed version, None when the schema holds no tokenizer. Raises Conflict when a schema of that name exists that this application did not make."""
    row = conn.execute("select exists (select 1 from pg_namespace where nspname = %s) as schema_exists, to_regprocedure(%s) is not null as has_version",
                       (SCHEMA, f"{SCHEMA}.version()")).fetchone()
    if row is None or not row["schema_exists"]:
        return None
    if not row["has_version"]:
        raise Conflict(f"This database already has a schema named {SCHEMA} that this application did not create. Rename or drop it before enabling search.", code="schema_in_use")
    return conn.execute(sql.SQL("select {}.version() as v").format(sql.Identifier(SCHEMA))).fetchone()["v"]  # type: ignore[index]


def _blocked(conn: psycopg.Connection) -> str | None:
    """Why the functions cannot be installed on this server, None when they can."""
    row = conn.execute("select current_setting('server_version_num')::int as num, current_setting('server_version') as version, "
                       "(select pg_encoding_to_char(encoding) from pg_database where datname = current_database()) as encoding").fetchone()
    assert row is not None
    if row["num"] < MIN_SERVER_VERSION:
        return f"This server is PostgreSQL {row['version']}. Unicode normalisation needs version 13 or later."
    if row["encoding"] != "UTF8":
        return f"This database uses the {row['encoding']} encoding. CJK search needs a UTF8 database."
    return None


def status(inst: instances.Instance, database: str | None) -> dict[str, Any]:
    """Whether the tokenizer is installed in one database (the instance's own by default), its version, whether a newer one ships with this application, and the
    configurations it offers. `blocked` carries the reason it cannot be installed here, or null."""
    db = database_name(inst, database)
    with lbsql.connect(inst, db) as conn:
        blocked = _blocked(conn)
        try:
            installed = _installed(conn)
        except Conflict as e:
            return _status(db, None, e.message)
    return _status(db, installed, blocked)


def _status(db: str, installed: str | None, blocked: str | None) -> dict[str, Any]:
    state = "not_enabled" if installed is None else "upgrade_available" if _version_tuple(installed) < _version_tuple(VERSION) else "enabled"
    return {"database": db, "schema": SCHEMA, "state": state, "installed_version": installed, "available_version": VERSION, "blocked": blocked,
            "configs": [{"name": n, "description": d} for n, d in CONFIGS.items()]}


def enable(inst: instances.Instance, database: str | None) -> dict[str, Any]:
    """Install the tokenizer, or replace it by the version that ships with this application. All or nothing; calling it again answers `action: already_current`."""
    db = database_name(inst, database)
    with lbsql.connect(inst, db, timeout_ms=INSTALL_TIMEOUT_MS) as conn:
        blocked = _blocked(conn)
        if blocked:
            raise LakebaseError(blocked, code="search_unsupported")
        with conn.transaction():
            conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (INSTALL_LOCK,))
            before = _installed(conn)
            if before is not None and _version_tuple(before) >= _version_tuple(VERSION):
                return {**_status(db, before, None), "action": "already_current", "note": None}
            conn.execute(SCRIPT.read_text("utf-8").replace("@VERSION@", VERSION))  # type: ignore[arg-type]  # no parameters: several statements in one call
    note = None if before is None else "Indexes built with the earlier version should be rebuilt with REINDEX, because the entries it produced may differ."
    return {**_status(db, VERSION, None), "action": "installed" if before is None else "upgraded", "note": note}


def disable(inst: instances.Instance, database: str | None, confirm: str) -> dict[str, Any]:
    """Drop the schema. `confirm` must equal its name. Raises HasDependents (with the list) while a generated column, index or view uses a function of it;
    answers `dropped: false` when it is not installed."""
    if confirm != SCHEMA:
        raise LakebaseError(f"Type {SCHEMA} to confirm.", code="confirmation_required")
    db = database_name(inst, database)
    with lbsql.connect(inst, db, timeout_ms=INSTALL_TIMEOUT_MS) as conn:
        try:
            if _installed(conn) is None:
                return {"database": db, "schema": SCHEMA, "dropped": False}
        except Conflict:
            raise Conflict(f"The schema {SCHEMA} in {db} was not created by this application, so it is not dropped here.", code="schema_in_use") from None
        try:
            with conn.transaction():
                functions = [r["fn"] for r in conn.execute(
                    "select p.oid::regprocedure::text as fn from pg_proc p join pg_namespace n on n.oid = p.pronamespace where n.nspname = %s order by 1", (SCHEMA,)).fetchall()]
                if functions:
                    conn.execute(sql.SQL("drop function {}").format(sql.SQL(", ").join(sql.SQL(f) for f in functions)))  # type: ignore[arg-type]  # names from regprocedure are quoted
                conn.execute(sql.SQL("drop schema {} restrict").format(sql.Identifier(SCHEMA)))
        except pgerr.DependentObjectsStillExist as e:
            found = extensions.dependents_from(e) or [{"kind": "object", "description": str(e).strip().splitlines()[0]}]
            raise extensions.HasDependents(SCHEMA, found) from e
    return {"database": db, "schema": SCHEMA, "dropped": True}


def columns(inst: instances.Instance, database: str | None, limit: int, offset: int) -> dict[str, Any]:
    """The text columns of the database's own tables (schema, table, column, type, estimated rows), for the preview's pickers. Without the platform's schemas."""
    db = database_name(inst, database)
    where = ("from pg_attribute a join pg_class c on c.oid = a.attrelid join pg_namespace n on n.oid = c.relnamespace join pg_type t on t.oid = a.atttypid "
             "where t.typname = any(%s) and a.attnum > 0 and not a.attisdropped and c.relkind in ('r', 'p', 'm') and n.nspname !~ '^pg_' and n.nspname <> all(%s)")
    args = (list(TEXT_TYPES), list(pg_sandbox.RESERVED_SCHEMAS))
    with lbsql.connect(inst, db) as conn:
        total = conn.execute(f"select count(*) as n {where}", args).fetchone()["n"]  # type: ignore[index]  # noqa: S608 - `where` is a constant
        rows = conn.execute(f"select n.nspname as schema, c.relname as table, a.attname as column, t.typname as type, greatest(c.reltuples, 0)::bigint as estimated_rows {where} "  # noqa: S608
                            "order by 1, 2, a.attnum limit %s offset %s", (*args, limit, offset)).fetchall()
        enabled = _installed_or_none(conn) is not None
    return {"database": db, "enabled": enabled, "total": total, "columns": rows}


def _installed_or_none(conn: psycopg.Connection) -> str | None:
    try:
        return _installed(conn)
    except Conflict:
        return None


def _column_check(conn: psycopg.Connection, schema: str, table: str, column: str) -> None:
    """The column exists, holds text and the tokenizer is installed; raises the plain refusal otherwise."""
    if _installed(conn) is None:
        raise Conflict("Search is not enabled in this database. Enable it first.", code="not_enabled")
    row = conn.execute("select t.typname from pg_attribute a join pg_class c on c.oid = a.attrelid join pg_namespace n on n.oid = c.relnamespace join pg_type t on t.oid = a.atttypid "
                       "where n.nspname = %s and c.relname = %s and a.attname = %s and a.attnum > 0 and not a.attisdropped and c.relkind in ('r', 'p', 'm', 'v')",
                       (schema, table, column)).fetchone()
    if row is None:
        raise NotFound(f"There is no column {schema}.{table}.{column} in this database.", code="column_not_found")
    if row["typname"] not in TEXT_TYPES:
        raise LakebaseError(f"{schema}.{table}.{column} has the type {row['typname']}. Search works on text, varchar and char columns.", code="not_text")


def preview(inst: instances.Instance, database: str | None, schema: str, table: str, column: str, query: str, config: str, mode: str, limit: int) -> dict[str, Any]:
    """The rows of `schema.table` whose `column` matches `query`, best first (ts_rank), at most `limit`. `mode` is `plain` (every word must match) or `operators`
    (& | ! and parentheses). The statement runs as the SQL role in a read-only session, so a table it may not read answers a permission error."""
    if config not in CONFIGS:
        raise LakebaseError(f"Unknown configuration {config}. Choose one of: {', '.join(CONFIGS)}.", code="unknown_config")
    if mode not in MODES:
        raise LakebaseError(f"Unknown mode {mode}. Choose one of: {', '.join(MODES)}.", code="unknown_mode")
    if not query.strip() or len(query) > QUERY_MAX_CHARS:
        raise LakebaseError(f"The search text is 1 to {QUERY_MAX_CHARS} characters long.", code="invalid_query")
    if not 1 <= limit <= PREVIEW_LIMIT_MAX:
        raise LakebaseError(f"The limit is 1 to {PREVIEW_LIMIT_MAX} rows.", code="invalid_limit")
    names = [lbsql.existing_name(v, w) for v, w in ((schema, "A schema name"), (table, "A table name"), (column, "A column name"))]
    db = database_name(inst, database)
    with lbsql.connect(inst, db) as conn:
        _column_check(conn, *names)
    fn = sql.Identifier(SCHEMA, MODES[mode])
    vector = sql.SQL("{}.to_tsvector_cjk({}, t.{})").format(sql.Identifier(SCHEMA), sql.Literal(config), sql.Identifier(names[2]))
    statement = sql.SQL("select left(t.{col}, {chars}) as text, ts_rank({vector}, q.q)::float8 as rank "
                        "from {rel} t cross join (select {fn}({config}, %s) as q) q where {vector} @@ q.q order by rank desc, 1 limit %s").format(
        col=sql.Identifier(names[2]), chars=sql.Literal(PREVIEW_TEXT_CHARS), vector=vector, rel=sql.Identifier(names[0], names[1]), fn=fn, config=sql.Literal(config))
    guard: pg_sandbox.Deadline | None = None
    try:
        with inst.engine._user_connection(True, db) as sandbox, pg_sandbox.deadline(sandbox, PREVIEW_TIMEOUT_MS) as guard:
            sandbox.execute(sql.SQL("set statement_timeout = {}").format(sql.Literal(PREVIEW_TIMEOUT_MS)))
            sandbox.row_factory = dict_row  # type: ignore[assignment]
            rows = sandbox.execute(statement, (query, limit + 1)).fetchall()
            tsquery = sandbox.execute(sql.SQL("select {}({}, %s)::text as q").format(fn, sql.Literal(config)), (query,)).fetchone()["q"]  # type: ignore[index]
    except psycopg.Error as e:
        if guard is not None and guard.fired:
            raise LakebaseError("The search ran past the preview's time limit and was cancelled. Build an index on the column first (see the snippet).", code="preview_timeout") from e
        first = str(e).strip().splitlines()[0] if str(e).strip() else "The database refused the statement."
        denied = isinstance(e, pgerr.InsufficientPrivilege)
        raise LakebaseError(first, status=403 if denied else 400, code="permission_denied" if denied else "sql_error") from e
    except EngineError as e:
        raise LakebaseError(str(e), code="engine_error") from e
    return {"database": db, "schema": names[0], "table": names[1], "column": names[2], "config": config, "mode": mode, "query": query, "tsquery": tsquery,
            "limit": limit, "truncated": len(rows) > limit, "rows": rows[:limit]}
