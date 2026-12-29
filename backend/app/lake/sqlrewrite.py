# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQL rewriting shared by the engines that read Delta tables.

* `rewrite_time_travel` turns `FROM t VERSION AS OF 3`, `FROM t TIMESTAMP AS OF '2026-10-14 10:00:00'` and the
  shorthand `t@v3` into `delta_scan('<path>', version = 3)` for tables registered in the lake registry.
* `replace_tables` swaps table references for `delta_scan(...)` calls through a caller supplied resolver; the
  Unity Catalog engine uses it to read external Delta tables by their storage location.

Timestamps without a zone are read as UTC.
"""
import re
from datetime import datetime, timezone
from typing import Callable

import sqlglot
from sqlglot import exp

from app.engines.base import EngineError
from app.stores import lake as registry

DEFAULT_CATALOG = "warehouse"
_HINT = re.compile(r"\bAS\s+OF\b|@v\d|@\d{17}\b", re.I)
# Strings and comments are copied through; `name@v3` outside them becomes `name VERSION AS OF 3` and `name@20190101000000000` (yyyyMMddHHmmssSSS, UTC)
# becomes `name TIMESTAMP AS OF '2019-01-01 00:00:00.000'`.
_AT = re.compile(
    r"('(?:[^']|'')*'|--[^\n]*|/\*.*?\*/)|((?:\"(?:[^\"]|\"\")+\"|[A-Za-z_]\w*)(?:\.(?:\"(?:[^\"]|\"\")+\"|[A-Za-z_]\w*))*)@(?:v(\d+)|(\d{17}))\b", re.S)

# A resolver maps (catalog, schema, table) to a Delta path, or (reader function, path) for other formats, or None.
Resolution = str | tuple[str, str]
Resolver = Callable[[str | None, str | None, str], Resolution | None]


def _at(m: re.Match) -> str:
    if m.group(1):
        return m.group(1)
    if m.group(3):
        return f"{m.group(2)} VERSION AS OF {m.group(3)}"
    t = m.group(4)
    return f"{m.group(2)} TIMESTAMP AS OF '{t[0:4]}-{t[4:6]}-{t[6:8]} {t[8:10]}:{t[10:12]}:{t[12:14]}.{t[14:17]}'"


def expand_at_syntax(sql: str) -> str:
    return _AT.sub(_at, sql) if "@" in sql else sql


def parse_timestamp(value: str) -> datetime:
    text = value.strip().replace("Z", "+00:00")
    try:
        ts = datetime.fromisoformat(text)
    except ValueError as e:
        raise EngineError(f"'{value}' is not a timestamp; use a form such as 2026-10-14 10:00:00") from e
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


_AS_OF = re.compile(r"('(?:[^']|'')*'|--[^\n]*|/\*.*?\*/)|(\btimestamp\s+as\s+of\s+)", re.I | re.S)
_CLAUSE_END = re.compile(r"\s+(?:where|group|order|limit|join|inner|left|right|full|cross|natural|on|using|union|except|intersect|having|qualify|window|offset|fetch|as|tablesample)\b", re.I)


def timestamp_value(expression: str) -> str:
    """The instant a TIMESTAMP AS OF expression such as `current_timestamp() - INTERVAL 12 HOURS` or `date_sub(current_date(), 1)` names, as a UTC timestamp text. It is
    read with no tables and no files: a subquery is refused, as Databricks refuses one."""
    if re.search(r"\b(?:select|from)\b", expression, re.I):
        raise EngineError("TIMESTAMP AS OF takes a timestamp or an expression that is not a subquery")
    import duckdb
    try:
        duck = sqlglot.transpile(f"select {expression}", read="databricks", write="duckdb")[0].replace("SELECT ", "", 1)
        with duckdb.connect(":memory:", config={"enable_external_access": False}) as con:
            con.execute("set TimeZone = 'UTC'")
            value = con.execute(f"select cast(({duck}) as timestamp)").fetchone()[0]
    except (sqlglot.errors.SqlglotError, duckdb.Error) as e:
        raise EngineError(f"'{expression}' is not a timestamp expression; use a quoted timestamp such as '2026-10-14 10:00:00', or current_timestamp() - INTERVAL 12 HOURS") from e
    if value is None:
        raise EngineError(f"'{expression}' is NULL, so it names no point in time")
    return value.isoformat(sep=" ")


def evaluate_timestamp_expressions(sql: str) -> str:
    """Replace each `TIMESTAMP AS OF <expression>` that is not a quoted timestamp by the quoted timestamp the expression evaluates to now."""
    out, last, pos = [], 0, 0
    while (m := _AS_OF.search(sql, pos)):
        pos = m.end()
        if m.group(1) or sql[pos:pos + 1] == "'":
            continue
        depth, i = 0, pos
        while i < len(sql):
            ch = sql[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    break
                depth -= 1
            elif depth == 0 and (ch in ",;" or (ch.isspace() and _CLAUSE_END.match(sql, i))):
                break
            elif ch == "'":
                i = sql.index("'", i + 1) if "'" in sql[i + 1:] else len(sql) - 1
            i += 1
        expression = sql[pos:i].strip()
        if not expression:
            continue
        out += [sql[last:pos], f"'{timestamp_value(expression)}'"]
        last = pos = i
    return "".join(out) + sql[last:] if out else sql


def version_at(history: list[dict], ts: datetime) -> int:
    """Newest version committed at or before `ts`."""
    ms = ts.timestamp() * 1000
    best = None
    for h in history:
        if h["timestamp"] <= ms and (best is None or h["version"] > best):
            best = h["version"]
    if best is None:
        first = min(history, key=lambda h: h["version"])
        raise EngineError(f"the table did not exist at {ts.isoformat()}; its first version was committed at "
                          f"{datetime.fromtimestamp(first['timestamp'] / 1000, timezone.utc).isoformat(timespec='seconds')}")
    return best


def scan_call(path: str, version: int | None = None, fn: str = "delta_scan") -> exp.Expression:
    args: list[exp.Expression] = [exp.Literal.string(path)]
    if version is not None:
        args.append(exp.EQ(this=exp.column("version"), expression=exp.Literal.number(version)))
    return exp.Anonymous(this=fn, expressions=args)


def _alias_for(t: exp.Table):
    return t.args.get("alias") or exp.TableAlias(this=exp.to_identifier(t.name))


def default_resolver(catalog: str | None, schema: str | None, name: str) -> Resolution | None:
    if catalog and schema:
        row = registry.get(catalog, schema, name)
        return row["path"] if row else None
    rows = registry.find_by_schema(schema or "main", name)
    if catalog:
        rows = [r for r in rows if r["catalog"] == catalog]
    if len(rows) > 1:
        rows = [r for r in rows if r["catalog"] == DEFAULT_CATALOG] or rows
    return rows[0]["path"] if rows else None


def _version_of(path: str, spec: exp.Version, label: str) -> int:
    if spec.args.get("kind") != "AS OF":
        raise EngineError(f"only VERSION AS OF and TIMESTAMP AS OF are supported for {label}")
    expr = spec.args["expression"]
    kind = str(spec.this.name if hasattr(spec.this, "name") else spec.this).upper()
    if kind == "VERSION":
        if not (isinstance(expr, exp.Literal) and not expr.is_string):
            raise EngineError("VERSION AS OF needs a whole number, for example VERSION AS OF 3")
        version = int(expr.name)
        from deltalake import DeltaTable
        try:
            latest = DeltaTable(path).version()
        except Exception as e:  # noqa: BLE001 - delta-rs raises plain exceptions for unreadable logs
            raise EngineError(f"cannot read the log of {label}: {e}") from e
        if version > latest:
            raise EngineError(f"{label} has no version {version}; its versions are 0 to {latest}")
        return version
    if not (isinstance(expr, exp.Literal) and expr.is_string):
        raise EngineError("TIMESTAMP AS OF needs a quoted timestamp, for example TIMESTAMP AS OF '2026-10-14 10:00:00'")
    from deltalake import DeltaTable
    try:
        return version_at(DeltaTable(path).history(), parse_timestamp(expr.name))
    except EngineError:
        raise
    except Exception as e:  # noqa: BLE001 - delta-rs raises plain exceptions for unreadable logs
        raise EngineError(f"cannot read the history of {label}: {e}") from e


def rewrite_time_travel(sql: str, resolver: Resolver = default_resolver) -> str:
    """Return `sql` with every `AS OF` table replaced by a delta_scan call; unchanged when there is none."""
    if not _HINT.search(sql):
        return sql
    expanded = evaluate_timestamp_expressions(expand_at_syntax(sql))
    try:
        statements = sqlglot.parse(expanded, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return sql  # the engine reports its own syntax error
    changed = False
    schema: str | None = None
    out: list[str] = []
    for st in statements:
        if st is None:
            continue
        if isinstance(st, exp.Use):
            schema = st.this.name if st.this is not None else schema
        for t in list(st.find_all(exp.Table)):
            spec = t.args.get("version")
            if spec is None:
                continue
            label = ".".join(p for p in (t.catalog, t.db, t.name) if p)
            path = resolver(t.catalog or None, t.db or schema, t.name)
            if path is None:
                raise EngineError(f"{label} is not a Delta table, so it cannot be read AS OF a version. "
                                  "Create it as a Delta table first (Catalog > Create > Delta table, or Convert to Delta).")
            t.replace(exp.Table(this=scan_call(path, _version_of(path, spec, label)), alias=_alias_for(t)))
            changed = True
        out.append(st.sql("duckdb"))
    return "; ".join(out) if changed else sql


def replace_tables(sql: str, resolver: Resolver, dialect: str = "duckdb") -> str:
    """Replace every table the resolver knows with a delta_scan call (honouring AS OF); other tables are left alone."""
    expanded = evaluate_timestamp_expressions(expand_at_syntax(sql))
    try:
        statements = sqlglot.parse(expanded, read=dialect)
    except sqlglot.errors.SqlglotError as e:
        raise EngineError(str(e)) from e
    out: list[str] = []
    schema: str | None = None
    for st in statements:
        if st is None:
            continue
        if isinstance(st, exp.Use):
            schema = st.this.name if st.this is not None else schema
            continue
        ctes = {c.alias for c in st.find_all(exp.CTE)}
        for t in list(st.find_all(exp.Table)):
            if not isinstance(t.this, exp.Identifier) or (not t.db and t.name in ctes):
                continue
            found = resolver(t.catalog or None, t.db or schema, t.name)
            if found is None:
                if t.args.get("version") is not None:
                    raise EngineError(f"{t.name} is not a Delta table known to this catalog, so it cannot be read AS OF a version")
                continue
            fn, path = ("delta_scan", found) if isinstance(found, str) else found
            spec = t.args.get("version")
            if spec is not None and fn != "delta_scan":
                raise EngineError(f"{t.name} is not a Delta table, so it cannot be read AS OF a version")
            version = _version_of(path, spec, t.name) if spec is not None else None
            t.replace(exp.Table(this=scan_call(path, version, fn), alias=_alias_for(t)))
        out.append(st.sql("duckdb"))
    return "; ".join(out)
