# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""chDB: the ClickHouse engine running inside this process, with its data under data_dir("lake", "chdb").

ClickHouse has no catalog level (a database is the top level) and its information_schema reports the database as
catalog. The explorer expects catalog.schema.table, so the engine presents every ClickHouse database as a schema of one
catalog named `chdb` and removes that catalog part again before a statement reaches ClickHouse. New tables get
`ENGINE = MergeTree ORDER BY tuple()` when the statement names no engine.
"""
import json
import re
import threading
import time
from typing import Any

import sqlglot
from sqlglot import exp

from app import diagnostics, workers
from app.engines import EngineError, QueryResult, register
from app.engines.admin import Health
from app.engines.base import quote_string
from app.paths import data_dir

CATALOG = "chdb"
_HIDDEN_SCHEMAS = "('INFORMATION_SCHEMA', 'system')"

# information_schema views as the catalog expects them: one catalog, boolean nullability as YES/NO.
_INFO = {
    "schemata": f"(select '{CATALOG}' as catalog_name, schema_name from information_schema.schemata where schema_name not in {_HIDDEN_SCHEMAS})",
    "tables": f"(select '{CATALOG}' as table_catalog, table_schema, table_name, table_type from information_schema.tables where table_schema not in {_HIDDEN_SCHEMAS})",
    "columns": (f"(select '{CATALOG}' as table_catalog, table_schema, table_name, column_name, data_type, "
                f"if(toString(nullable_flag) in ('1', 'YES'), 'YES', 'NO') as is_nullable, ordinal_position from "
                f"(select table_schema, table_name, column_name, data_type, is_nullable as nullable_flag, ordinal_position "
                f"from information_schema.columns where table_schema not in {_HIDDEN_SCHEMAS}))"),
}
_TOKENS = re.compile(r"'(?:[^'\\]|\\.|'')*'|--[^\n]*|/\*.*?\*/|\binformation_schema\s*\.\s*(schemata|tables|columns)\b", re.S | re.I)
_IDENT = r"(?:\"(?:[^\"]|\"\")+\"|`[^`]+`|[A-Za-z_]\w*)"
_CREATE_SCHEMA = re.compile(rf"^\s*create\s+schema\s+(?P<ine>if\s+not\s+exists\s+)?(?:{_IDENT}\s*\.\s*)?(?P<name>{_IDENT})\s*$", re.I)
_DROP_SCHEMA = re.compile(rf"^\s*drop\s+schema\s+(?P<ie>if\s+exists\s+)?(?:{_IDENT}\s*\.\s*)?(?P<name>{_IDENT})\s*(?:restrict)?\s*$", re.I)
_RENAME = re.compile(rf"^\s*alter\s+(?:table|view)\s+(?P<src>{_IDENT}(?:\s*\.\s*{_IDENT}){{0,2}})\s+rename\s+to\s+(?P<new>{_IDENT})\s*$", re.I)

_lock = threading.RLock()
_session: Any = None


def _unquote(ident: str) -> str:
    ident = ident.strip()
    if ident[:1] in ('"', "`") and ident[-1:] == ident[:1]:
        return ident[1:-1].replace(ident[0] * 2, ident[0])
    return ident


def _q(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def split_statements(sql: str) -> list[str]:
    parts, buf, i, quote = [], [], 0, ""
    while i < len(sql):
        ch = sql[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == "'" and i + 1 < len(sql):
                buf.append(sql[i + 1])
                i += 1
            elif ch == quote:
                if i + 1 < len(sql) and sql[i + 1] == quote:
                    buf.append(sql[i + 1])
                    i += 1
                else:
                    quote = ""
        elif ch in ("'", '"', "`"):
            quote = ch
            buf.append(ch)
        elif ch == "-" and sql[i:i + 2] == "--":
            j = sql.find("\n", i)
            j = len(sql) if j < 0 else j
            buf.append(sql[i:j])
            i = j - 1
        elif ch == ";":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _info_views(stmt: str) -> str:
    return _TOKENS.sub(lambda m: _INFO[m.group(1).lower()] if m.group(1) else m.group(0), stmt)


_ENGINE = " ENGINE = MergeTree ORDER BY tuple()"


def _strip_catalog(stmt: str) -> str:
    """Drop the synthetic `chdb` catalog part; the statement is untouched when sqlglot cannot parse it."""
    if not re.search(rf"(\"{CATALOG}\"|`{CATALOG}`|\b{CATALOG}\b)\s*\.", stmt, re.I):
        return stmt
    try:
        tree = sqlglot.parse_one(stmt, read="clickhouse")
    except sqlglot.errors.SqlglotError:
        return stmt
    changed = False
    for t in tree.find_all(exp.Table):
        if t.args.get("catalog") is not None and t.catalog.lower() == CATALOG:
            t.set("catalog", None)
            changed = True
    return tree.sql("clickhouse") if changed else stmt


def _with_engine(stmt: str) -> str:
    """CREATE TABLE without an ENGINE clause gets a MergeTree, so the explorer's plain column-list dialog works."""
    if not re.match(r"^\s*create\s+(or\s+replace\s+)?table\b", stmt, re.I) or re.search(r"\bengine\s*=?\s*\w", stmt, re.I):
        return stmt
    m = re.search(r"\s+as\s+(?=select\b|with\b|\()", stmt, re.I)
    if m:
        return stmt[:m.start()] + _ENGINE + stmt[m.start():]
    return stmt.rstrip() + _ENGINE


def _normalize(stmt: str) -> str:
    m = _CREATE_SCHEMA.match(stmt)
    if m:
        return f"create database {m.group('ine') or ''}{_q(_unquote(m.group('name')))}"
    m = _RENAME.match(stmt)
    if m:
        parts = [_unquote(p) for p in re.split(r"\s*\.\s*", m.group("src").strip()) if p]
        if parts and parts[0].lower() == CATALOG and len(parts) == 3:
            parts = parts[1:]
        old = ".".join(_q(p) for p in parts)
        db = _q(parts[-2]) + "." if len(parts) == 2 else ""
        return f"rename table {old} to {db}{_q(_unquote(m.group('new')))}"
    return _with_engine(_strip_catalog(_info_views(stmt)))


def _clean(msg: str) -> str:
    msg = re.sub(r"\s*\(version [^)]*\)\s*$", "", msg.strip())
    return re.sub(r"^Code: \d+\. DB::Exception: ", "", msg)


def _session_for_query() -> Any:
    global _session
    with _lock:
        if _session is None:
            workers.require_primary("the chDB session")
            from chdb import session
            try:
                _session = session.Session(str(data_dir("lake", "chdb")))
                _session.query("SET output_format_json_quote_64bit_integers = 0")
                _session.query("SET output_format_json_quote_decimals = 0")
                _session.query("SET result_overflow_mode = 'break'")
                diagnostics.succeeded("sidecar:chdb", "sidecar:chdb")
            except Exception as e:  # noqa: BLE001 - chdb raises its own ChdbError plus OSError for a locked data path
                diagnostics.capture("background", e, source="sidecar:chdb", group="sidecar:chdb", context={"stage": "open"})
                _session = None
                raise EngineError(f"could not open the chDB data directory: {_clean(str(e))}") from e
        return _session


class ChdbEngine:
    name = "chdb"
    kind = "chdb"
    label = "chDB (ClickHouse)"
    description = "ClickHouse running inside the API process, with its data under the lake directory."
    can_lifecycle = True
    fields: list[dict[str, Any]] = []

    # ----- Engine protocol -----

    def _run(self, session: Any, stmt: str, row_limit: int) -> QueryResult:
        from chdb import ChdbError
        try:
            session.query(f"SET max_result_rows = {row_limit + 1}")
            raw = session.query(stmt, "JSONCompact")
        except ChdbError as e:
            raise EngineError(_clean(str(e))) from e
        text = str(raw).strip()
        if not text:
            return QueryResult([], [], False)
        try:
            doc = json.loads(text)
        except ValueError:
            return QueryResult([], [], False)
        cols = [m["name"] for m in doc.get("meta", [])]
        rows = doc.get("data", [])
        return QueryResult(cols, [list(r) for r in rows[:row_limit]], len(rows) > row_limit)

    def execute(self, statement: str, row_limit: int = 1000) -> QueryResult:
        statements = split_statements(statement)
        if not statements:
            return QueryResult([], [], False)
        with _lock:
            session = _session_for_query()
            result = QueryResult([], [], False)
            for stmt in statements:
                drop = _DROP_SCHEMA.match(stmt)
                if drop:
                    db = _unquote(drop.group("name"))
                    left = self._run(session, f"select count() from system.tables where database = '{db.replace(chr(39), chr(39) * 2)}'", 1).rows
                    if left and left[0][0]:
                        raise EngineError(f"schema {db} is not empty: it holds {left[0][0]} table(s); drop them first")
                    stmt = f"drop database {drop.group('ie') or ''}{_q(db)}"
                    result = self._run(session, stmt, row_limit)
                    continue
                result = self._run(session, _normalize(stmt), row_limit)
            return result

    def schemas(self) -> list[dict[str, str]]:
        r = self.execute("select catalog_name, schema_name from information_schema.schemata order by 2")
        return [{"catalog": c, "schema": s} for c, s in r.rows]

    def tables(self, schema: str) -> list[dict[str, str]]:
        r = self.execute(f"select table_name, table_type from information_schema.tables where table_schema = {quote_string(schema, 'chdb')} order by 1")
        return [{"name": n, "type": t} for n, t in r.rows]

    def columns(self, schema: str, table: str) -> list[dict[str, str]]:
        r = self.execute(f"select column_name, data_type from information_schema.columns where table_schema = {quote_string(schema, 'chdb')} and table_name = {quote_string(table, 'chdb')} order by ordinal_position")
        return [{"name": n, "type": ty} for n, ty in r.rows]

    # ----- admin -----

    def get_config(self) -> dict[str, Any]:
        return {"data_path": str(data_dir("lake", "chdb"))}

    def configure(self, patch: dict[str, Any]) -> None:
        raise EngineError("chDB has no editable connection settings")

    def test(self, patch: dict[str, Any]) -> Health:
        return self.health()

    def health(self) -> Health:
        if _session is None:
            return {"status": "stopped", "version": None, "latency_ms": None,
                    "detail": "Session not opened yet. It opens on the first query."}
        t0 = time.perf_counter()
        try:
            res = self.execute("select version()", 1)
        except EngineError as e:
            return {"status": "unreachable", "detail": str(e), "version": None, "latency_ms": None}
        return {"status": "ready", "detail": "In-process ClickHouse", "version": f"ClickHouse {res.rows[0][0]}",
                "latency_ms": round((time.perf_counter() - t0) * 1000)}

    def is_ready(self) -> bool:
        return _session is not None

    def start(self) -> None:
        with _lock:
            _session_for_query()

    def stop(self) -> None:
        global _session
        with _lock:
            if _session is not None:
                try:
                    _session.close()
                finally:
                    _session = None

    def dbt_profile(self) -> str:
        return ""


register("chdb", ChdbEngine())
