# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQL helpers for the AI features: extract SQL from a model reply, validate it with sqlglot, suggest a chart."""
import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

DIALECTS = {"duckdb": "duckdb", "postgres": "postgres", "spark": "spark"}
# Tried in order when a statement does not parse in the engine's own dialect; the result is transpiled to the engine dialect.
FALLBACK_READ_DIALECTS = [None, "postgres", "mysql", "bigquery", "snowflake", "tsql"]

_FENCE = re.compile(r"```(?:sql|SQL|postgresql|duckdb|spark|sparksql)?[ \t]*\n(.*?)```", re.S)
_OPEN_FENCE = re.compile(r"```(?:sql|SQL)?[ \t]*\n(.*)$", re.S)
_STARTS = re.compile(r"^\s*(with|select|from|insert|update|delete|create|explain|describe|show|values|\()\b", re.I)

# Statements that are only reachable when a space explicitly allows data changes.
_WRITE_TYPES = (exp.Insert, exp.Update, exp.Delete)
_FORBIDDEN_TYPES = tuple(t for t in (
    exp.Command, exp.Drop, exp.Alter, exp.Copy, exp.Set, exp.Use, exp.Attach, exp.Detach, exp.Pragma, exp.TruncateTable,
    exp.Grant, exp.Transaction, exp.Commit, exp.Rollback, exp.LoadData, exp.Export, exp.Install, exp.Kill, exp.Analyze,
) if t is not None)

_DENY_FUNCTIONS = {"glob", "getenv", "current_setting", "set_config", "query", "query_table", "load_extension", "system", "lo_import", "lo_export",
                   "dblink", "copy_to", "read_csv", "read_text", "read_blob", "read_json", "read_parquet", "read_ndjson", "sniff_csv", "st_read", "st_read_meta"}
_DENY_PREFIXES = ("read_", "duckdb_", "pragma_", "pg_", "parquet_", "sqlite_", "postgres_", "mysql_", "iceberg_", "delta_", "json_read", "csv_")
_DENY_SUFFIXES = ("_scan",)


@dataclass
class Validation:
    ok: bool
    sql: str = ""  # SQL to execute: the original when it parses in the engine dialect, otherwise the transpiled form
    error: str | None = None
    transpiled_from: str | None = None
    statement_kind: str = ""
    tables: list[str] = field(default_factory=list)


def extract_sql(reply: str) -> str | None:
    """The last fenced SQL block of a reply, or an unfenced reply that already looks like SQL."""
    blocks = [b.strip() for b in _FENCE.findall(reply) if b.strip()]
    if blocks:
        return blocks[-1]
    m = _OPEN_FENCE.search(reply)  # model hit the token limit before closing the fence
    if m and m.group(1).strip():
        return m.group(1).strip()
    text = reply.strip()
    if _STARTS.match(text):
        return text
    return None


def explanation_of(reply: str) -> str:
    """Prose around the SQL block, trimmed."""
    text = _FENCE.sub("", reply)
    text = _OPEN_FENCE.sub("", text)
    return " ".join(text.split()).strip()


def _parse(sql: str, engine: str) -> tuple[list[exp.Expression], str | None, str | None]:
    """Returns (statements, error, transpiled_from). Prefers the engine's own dialect."""
    dialect = DIALECTS.get(engine)
    first_error: str | None = None
    for read in [dialect, *[d for d in FALLBACK_READ_DIALECTS if d != dialect]]:
        try:
            stmts = [s for s in sqlglot.parse(sql, read=read) if s is not None]
        except SqlglotError as e:
            first_error = first_error or str(e).splitlines()[0][:300]
            continue
        if stmts:
            return stmts, None, None if read == dialect else (read or "generic")
    return [], first_error or "Empty statement", None


def _function_names(tree: exp.Expression) -> set[str]:
    names = set()
    for f in tree.find_all(exp.Func):
        names.add((f.name if isinstance(f, exp.Anonymous) else f.sql_name()).lower())
    return names


def _denied(name: str) -> bool:
    return name in _DENY_FUNCTIONS or name.startswith(_DENY_PREFIXES) or name.endswith(_DENY_SUFFIXES)


_PATH_LIKE = re.compile(r"[/\\*?:]|\.(parquet|csv|tsv|json|jsonl|ndjson|db|duckdb|sqlite|arrow|xlsx?|txt|gz|zst)$", re.I)


def _is_path_like(name: str) -> bool:
    """sqlglot parses FROM '/data/*.parquet' as a quoted identifier, and DuckDB opens it as a file or URL (replacement scan)."""
    return bool(name) and bool(_PATH_LIKE.search(name))


def validate(sql: str, engine: str, *, allowed: set[tuple[str, str]] | None, catalogs: set[str] | None = None, allow_writes: bool = False) -> Validation:
    """Parse, check, and normalise a model-written statement.

    allowed: lowercase (schema, table) pairs the statement may reference; None skips the table check (used for the editor assistant).
    """
    original = sql.strip().rstrip(";").strip()
    if not original:
        return Validation(False, error="The model did not return any SQL")
    stmts, err, transpiled_from = _parse(original, engine)
    if err:
        return Validation(False, error=f"SQL does not parse: {err}")
    if len(stmts) != 1:
        return Validation(False, error="Exactly one SQL statement is allowed per question")
    stmt = stmts[0]
    kind = type(stmt).__name__.upper()

    if stmt.find(*_FORBIDDEN_TYPES) is not None:
        return Validation(False, error=f"{kind} statements are not allowed", statement_kind=kind)
    is_query = isinstance(stmt, exp.Query)
    if is_query and isinstance(stmt, exp.Select) and stmt.args.get("into"):
        return Validation(False, error="SELECT ... INTO is not allowed", statement_kind=kind)
    if not is_query:
        creates_relation = isinstance(stmt, exp.Create) and str(stmt.args.get("kind") or "").upper() in ("TABLE", "VIEW")
        if not (allow_writes and (isinstance(stmt, _WRITE_TYPES) or creates_relation)):
            hint = " This space does not permit changing data." if isinstance(stmt, _WRITE_TYPES + (exp.Create,)) else ""
            return Validation(False, error=f"Only SELECT queries are allowed here, got {kind}.{hint}", statement_kind=kind)
    if stmt.find(*_WRITE_TYPES) is not None and is_query:  # data-modifying CTE
        return Validation(False, error="Data-modifying statements inside a query are not allowed", statement_kind=kind)

    for name in _function_names(stmt):
        if _denied(name):
            return Validation(False, error=f"Function {name}() is not allowed because it can read files or server settings", statement_kind=kind)

    ctes = {c.alias_or_name.lower() for c in stmt.find_all(exp.CTE)}
    found: list[str] = []
    created = {id(t) for t in stmt.this.find_all(exp.Table)} if isinstance(stmt, exp.Create) else set()
    if isinstance(stmt, exp.Create) and allowed is not None:
        target = stmt.this.find(exp.Table)
        if target is not None and target.db and target.db.lower() not in {s for s, _ in allowed}:
            return Validation(False, error=f"New relations may only be created in the schemas of this space, not '{target.db}'", statement_kind=kind)
    for t in stmt.find_all(exp.Table):
        if any(_is_path_like(part) for part in (t.catalog, t.db, t.name)) or isinstance(t.this, exp.Literal):
            return Validation(False, error="Reading a file path or URL as a table is not allowed", statement_kind=kind)
        if not isinstance(t.this, exp.Identifier):
            continue  # table function such as UNNEST or generate_series; dangerous ones were rejected above
        name, schema, catalog = t.name.lower(), t.db.lower(), t.catalog.lower()
        if not schema and not catalog and name in ctes:
            continue
        if id(t) in created:
            continue
        found.append(f"{schema}.{name}" if schema else name)
        if allowed is None:
            continue
        if catalog and catalogs is not None and catalog not in catalogs:
            return Validation(False, error=f"Catalog '{t.catalog}' is not part of this space", statement_kind=kind, tables=found)
        ok = (schema, name) in allowed if schema else any(n == name for _, n in allowed)
        if not ok:
            listing = ", ".join(sorted(f"{s}.{n}" for s, n in allowed))
            return Validation(False, error=f"Table '{t.sql()}' is not part of this space. Use only: {listing}", statement_kind=kind, tables=found)

    executable = original
    if transpiled_from is not None:
        try:
            executable = stmt.sql(dialect=DIALECTS.get(engine), pretty=True)
        except SqlglotError as e:
            return Validation(False, error=f"Could not translate the SQL to {engine}: {e}", statement_kind=kind)
    return Validation(True, sql=executable, transpiled_from=transpiled_from, statement_kind=kind, tables=sorted(set(found)))

# ---------- statement classification ----------

_READ_WORDS = {"select", "with", "show", "describe", "desc", "explain", "values", "from"}
_WRITE_WORD = re.compile(r"\b(insert|update|delete|merge|drop|truncate|alter|create|grant|revoke|copy|attach|detach|into|replace|call|set|use|pragma|install|load|export|import)\b", re.I)
_EXPLAIN_OPTIONS = re.compile(r"^\s*(?:analy[sz]e|verbose|format\s+\w+|\([^)]*\))\s*", re.I)
_DOLLAR_TAG = re.compile(r"\$(?:\w*)\$")
_KIND_LABELS = {"TRUNCATETABLE": "TRUNCATE", "ALTERTABLE": "ALTER", "ALTER": "ALTER", "QUERY": "SELECT", "UNION": "SELECT", "SUBQUERY": "SELECT",
                "INTERSECT": "SELECT", "EXCEPT": "SELECT", "VALUES": "SELECT"}


@dataclass
class Statement:
    text: str
    kind: str  # SELECT, INSERT, DROP, EXPLAIN, ...
    write: bool


@dataclass
class Classification:
    statements: list[Statement]
    parse_ok: bool

    @property
    def write(self) -> bool:
        return any(s.write for s in self.statements)

    @property
    def kind(self) -> str:
        return "write" if self.write else "read"


def split_statements(sql: str) -> list[tuple[str, str]]:
    """Splits SQL text on top-level semicolons as [(statement text, the same text without string literals and comments)].
    Quotes, comments and dollar-quoted bodies never split; an unterminated quote simply runs to the end of the text."""
    out: list[tuple[str, str]] = []
    raw: list[str] = []
    code: list[str] = []
    i, n = 0, len(sql)

    def flush() -> None:
        text = "".join(raw).strip()
        if text:
            out.append((text, " ".join("".join(code).split())))
        raw.clear()
        code.clear()

    while i < n:
        ch = sql[i]
        if ch == ";":
            flush()
            i += 1
            continue
        if ch in "'\"`":
            j = i + 1
            while j < n:
                if sql[j] == ch:
                    if j + 1 < n and sql[j + 1] == ch:  # doubled quote is an escape
                        j += 2
                        continue
                    break
                j += 1
            end = min(j + 1, n)
            raw.append(sql[i:end])
            code.append('""' if ch == '"' or ch == "`" else "''")
            i = end
            continue
        if sql.startswith("--", i) or sql.startswith("/*", i):
            end = (sql.find("\n", i) if sql[i + 1] == "-" else sql.find("*/", i))
            end = n if end == -1 else end + (0 if sql[i + 1] == "-" else 2)
            raw.append(sql[i:end])
            code.append(" ")
            i = end
            continue
        if ch == "$":
            m = _DOLLAR_TAG.match(sql, i)
            if m:
                close = sql.find(m.group(0), m.end())
                end = n if close == -1 else close + len(m.group(0))
                raw.append(sql[i:end])
                code.append("''")
                i = end
                continue
        raw.append(ch)
        code.append(ch)
        i += 1
    flush()
    return out


def _label(stmt: exp.Expression) -> str:
    if isinstance(stmt, exp.Command):
        return str(stmt.this).upper()
    name = type(stmt).__name__.upper()
    return _KIND_LABELS.get(name, "SELECT" if isinstance(stmt, exp.Query) else name)


def _is_write(stmt: exp.Expression) -> bool:
    """True unless the statement is provably a read: a query that changes nothing, SHOW, DESCRIBE or EXPLAIN of a read."""
    if isinstance(stmt, exp.Query):
        if stmt.find(*_WRITE_TYPES, exp.Merge) is not None:
            return True
        return isinstance(stmt, exp.Select) and bool(stmt.args.get("into"))  # SELECT ... INTO creates a table
    if isinstance(stmt, (exp.Show, exp.Describe)):
        return False
    if isinstance(stmt, exp.Command):
        word = str(stmt.this).upper()
        rest = stmt.expression.name if stmt.expression is not None else ""
        if word in ("SHOW", "DESCRIBE", "DESC"):
            return False
        if word == "EXPLAIN":
            while (m := _EXPLAIN_OPTIONS.match(rest)) and m.end() > 0:
                rest = rest[m.end():]
            return classify(rest, None).write if rest.strip() else True
    return True


def classify(sql: str, engine: str | None) -> Classification:
    """Read or write, per statement. Read is SELECT, WITH, SHOW, DESCRIBE and EXPLAIN of a read. Everything else is a write, including
    text that cannot be parsed and holds more than one statement, because nothing can prove it only reads."""
    parts = split_statements(sql)
    stmts, err, _ = _parse(sql.strip().rstrip(";"), engine or "")
    if not err and stmts:
        texts = [t for t, _ in parts] if len(parts) == len(stmts) else [s.sql(dialect=DIALECTS.get(engine or "")) for s in stmts]
        return Classification([Statement(t, _label(s), _is_write(s)) for t, s in zip(texts, stmts)], True)
    out = []
    for text, code in parts:
        word = (re.match(r"[A-Za-z]+", code) or re.match(r"", code)).group(0).lower()
        reads = len(parts) == 1 and word in _READ_WORDS and not _WRITE_WORD.search(code)
        out.append(Statement(text, word.upper() or "UNKNOWN", not reads))
    return Classification(out or [Statement(sql.strip(), "UNKNOWN", True)], False)



# ---------- chart suggestion ----------

_NUMERIC = ("INT", "DOUBLE", "DECIMAL", "FLOAT", "REAL", "NUMERIC", "BIGINT", "HUGEINT")
_ISO_DATE = re.compile(r"\d{4}-\d{2}(-\d{2})?")
_ID_NAME = re.compile(r"(^|_)id$", re.I)


def _kind(col: dict, values: list) -> str:
    t = col["type"].upper()
    if t in ("DATE", "TIMESTAMP"):
        return "time"
    if t == "BOOLEAN":
        return "text"
    if any(n in t for n in _NUMERIC):
        return "number"
    sample = [v for v in values if v is not None][:20]
    if sample and all(isinstance(v, str) and _ISO_DATE.match(v) for v in sample):
        return "time"
    return "text"


def suggest_chart(columns: list[dict], rows: list[list]) -> dict | None:
    """Pick a bar, line or pie chart for a small result, or None when a table is the better view."""
    if len(rows) < 2 or len(rows) > 500 or len(columns) < 2:
        return None
    kinds = [_kind(c, [r[i] for r in rows]) for i, c in enumerate(columns)]
    measures = [c["name"] for c, k in zip(columns, kinds) if k == "number" and not _ID_NAME.search(c["name"])]
    if not measures:
        return None
    time_cols = [c["name"] for c, k in zip(columns, kinds) if k == "time"]
    text_cols = [c["name"] for c, k in zip(columns, kinds) if k == "text"]
    if time_cols:
        return {"type": "line", "x": time_cols[0], "y": measures[:3], "reason": "A date column with numeric measures"}
    if text_cols:
        x = text_cols[0]
        idx = [c["name"] for c in columns].index(x)
        distinct = len({r[idx] for r in rows})
        if distinct > 40:
            return None
        y = measures[:3]
        if len(y) == 1 and len(rows) <= 6 and distinct == len(rows) and all(float(r[[c["name"] for c in columns].index(y[0])] or 0) >= 0 for r in rows):  # DECIMAL cells arrive as strings
            return {"type": "pie", "x": x, "y": y, "reason": "A few categories that make up a whole"}
        return {"type": "bar", "x": x, "y": y, "reason": "Categories compared by a numeric measure"}
    return None
