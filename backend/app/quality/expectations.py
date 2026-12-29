# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Expectation definitions: the JSON shape suites and contracts store, how it is validated against a table's columns, and the SQL
predicates that find the rows that break one (failure drill-down, profile pattern checks).

A definition is `{"id", "type", "column", "params", "severity", "mostly", "description"}`; `validate` returns the normalized form or
raises QualityError. Nothing here touches data: `runner.py` evaluates definitions, `suites.py` stores them.
"""
import math
import re
import threading
import uuid
from typing import Any

import duckdb

from app.ai import sqlkit
from app.env import sqlguard
from app.quality import common
from app.quality.common import QualityError

TYPES = ("not_null", "unique", "between", "in_set", "regex", "length_between", "mean_between", "row_count_between", "freshness", "custom_sql")
SEVERITIES = ("error", "warn")
# Checks that judge each row (they accept `mostly` and can show failing rows) and checks that judge the table as a whole.
ROW_LEVEL = ("not_null", "unique", "between", "in_set", "regex", "length_between")
NO_COLUMN = ("row_count_between", "custom_sql")
MAX_SET_VALUES = 200
MAX_PATTERN = 300
MAX_SQL = 20_000

_re2: Any = None
_re2_lock = threading.Lock()

_NUMERIC = re.compile(r"int|float|double|decimal|numeric|real|number|serial|money", re.I)
_TEXT = re.compile(r"char|text|string|varchar|uuid|^name$|enum", re.I)
_TIME = re.compile(r"timestamp|datetime|^date$|^date\b", re.I)


def is_numeric(type_name: str) -> bool:
    return bool(_NUMERIC.search(type_name)) and "interval" not in type_name.lower()


def is_text(type_name: str) -> bool:
    return bool(_TEXT.search(type_name))


def is_time(type_name: str) -> bool:
    return bool(_TIME.search(type_name))


# ---------------------------------------------------------------- validation

def check_pattern(pattern: str) -> None:
    """QualityError unless `pattern` is RE2 syntax. Patterns are always matched with RE2 (DuckDB's engine, see `runner.regex_matches`): it runs in
    linear time and has no lookaround or backreferences. Python's `re` backtracks, so a pattern such as (a+)+$ could stall a run, and every other run
    waiting for the evaluation lock, for hours."""
    global _re2
    with _re2_lock:
        if _re2 is None:
            _re2 = duckdb.connect()
        try:
            _re2.execute("select regexp_matches('', ?)", [pattern]).fetchall()
        except (duckdb.Error, ValueError) as e:
            detail = (str(e).splitlines() or ["not accepted"])[0].removeprefix("Invalid Input Error: ")[:120]
            hint = "; lookahead, lookbehind and backreferences are not supported" if "perl operator" in detail or "escape sequence" in detail else ""
            raise QualityError(f"the pattern is not a valid RE2 regular expression ({detail}){hint}") from e


def _number(v: Any, what: str) -> float | int:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or (isinstance(v, float) and not math.isfinite(v)):
        raise QualityError(f"{what} must be a number")
    return v


def _bounds(params: dict[str, Any], what: str, *, strict: bool = False, minimum: float | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("min", "max"):
        if params.get(key) is not None and params.get(key) != "":
            out[key] = _number(params[key], f"{what} {key}")
            if minimum is not None and out[key] < minimum:
                raise QualityError(f"{what} {key} must be at least {minimum:g}")
    if not out:
        raise QualityError(f"{what}: set a min, a max or both")
    if "min" in out and "max" in out and out["min"] > out["max"]:
        raise QualityError(f"{what}: min must not exceed max")
    if strict:
        for key in ("strict_min", "strict_max"):
            if params.get(key):
                out[key] = True
    return out


def _column(defn: dict[str, Any], columns: list[dict[str, Any]]) -> dict[str, Any]:
    name = str(defn.get("column") or "").strip()
    if not name:
        raise QualityError(f"{defn['type']} needs a column")
    by_name = {c["name"]: c for c in columns}
    if name in by_name:
        return by_name[name]
    folded = [c for c in columns if c["name"].lower() == name.lower()]
    if len(folded) == 1:
        return folded[0]
    raise QualityError(f"column '{name}' does not exist in this table")


def _set_value(v: Any, numeric: bool) -> Any:
    if isinstance(v, bool) or v is None or isinstance(v, (dict, list)):
        raise QualityError("set values must be text or numbers")
    if numeric:
        try:
            n = float(v)
        except (TypeError, ValueError) as e:
            raise QualityError(f"'{v}' is not a number, and this column is numeric") from e
        if not math.isfinite(n):
            raise QualityError("set values must be finite numbers")
        return int(n) if n == int(n) and abs(n) < 2**53 else n
    return str(v)


def validate(defn: dict[str, Any], columns: list[dict[str, Any]], engine: str | None = None) -> dict[str, Any]:
    """The normalized definition (an `id` is assigned when missing). With `engine` a custom_sql check is also parsed as one read-only SELECT."""
    if not isinstance(defn, dict):
        raise QualityError("an expectation must be an object")
    kind = defn.get("type")
    if kind not in TYPES:
        raise QualityError(f"unknown check type '{kind}'; use one of {', '.join(TYPES)}")
    params = defn.get("params") or {}
    if not isinstance(params, dict):
        raise QualityError("params must be an object")
    severity = defn.get("severity") or "error"
    if severity not in SEVERITIES:
        raise QualityError("severity must be 'error' or 'warn'")
    mostly = defn.get("mostly")
    if mostly is not None:
        if kind not in ROW_LEVEL:
            raise QualityError(f"'mostly' applies only to row level checks, not {kind}")
        mostly = float(_number(mostly, "mostly"))
        if not 0 <= mostly <= 1:
            raise QualityError("mostly must be between 0 and 1")
        if mostly == 1:
            mostly = None
    description = str(defn.get("description") or "").strip()
    if len(description) > 300:
        raise QualityError("the description is limited to 300 characters")
    eid = str(defn.get("id") or "").strip() or uuid.uuid4().hex[:12]
    if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", eid):
        raise QualityError("the check id may only contain letters, digits and _ . -")

    column: str | None = None
    out: dict[str, Any] = {}
    if kind in NO_COLUMN:
        if defn.get("column"):
            raise QualityError(f"{kind} is a table level check and takes no column")
    else:
        col = _column(defn, columns)
        column, ctype = col["name"], str(col["type"])
        if kind in ("between", "mean_between") and not is_numeric(ctype):
            raise QualityError(f"{kind} needs a numeric column; '{column}' is {ctype}")
        if kind in ("regex", "length_between") and not is_text(ctype):
            raise QualityError(f"{kind} needs a text column; '{column}' is {ctype}")
        if kind == "freshness" and not is_time(ctype):
            raise QualityError(f"freshness needs a date or timestamp column; '{column}' is {ctype}")

    if kind in ("not_null", "unique"):
        out = {}
    elif kind == "between":
        out = _bounds(params, "between", strict=True)
    elif kind == "mean_between":
        out = _bounds(params, "mean_between")
    elif kind == "length_between":
        out = _bounds(params, "length_between", minimum=0)
    elif kind == "row_count_between":
        out = _bounds(params, "row_count_between", minimum=0)
    elif kind == "in_set":
        values = params.get("values")
        if not isinstance(values, list) or not values:
            raise QualityError("in_set needs a list of allowed values")
        if len(values) > MAX_SET_VALUES:
            raise QualityError(f"in_set is limited to {MAX_SET_VALUES} values")
        numeric = is_numeric(str(_column(defn, columns)["type"]))
        out = {"values": list(dict.fromkeys(_set_value(v, numeric) for v in values))}
    elif kind == "regex":
        pattern = params.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise QualityError("regex needs a pattern")
        if len(pattern) > MAX_PATTERN:
            raise QualityError(f"the pattern is limited to {MAX_PATTERN} characters")
        check_pattern(pattern)
        out = {"pattern": pattern}
    elif kind == "freshness":
        hours = _number(params.get("max_age_hours"), "max_age_hours")
        if hours <= 0:
            raise QualityError("max_age_hours must be greater than 0")
        out = {"max_age_hours": hours}
    elif kind == "custom_sql":
        sql = params.get("sql")
        if not isinstance(sql, str) or not sql.strip():
            raise QualityError("custom_sql needs a SELECT statement that returns the violating rows")
        if len(sql) > MAX_SQL:
            raise QualityError(f"the SQL is limited to {MAX_SQL} characters")
        out = {"sql": check_sql(sql, engine) if engine else sql.strip().rstrip(";").strip()}
    return {"id": eid, "type": kind, "column": column, "params": out, "severity": severity, "mostly": mostly, "description": description}


def check_sql(sql: str, engine: str) -> str:
    """The statement to run for a custom_sql check: exactly one read-only SELECT (parsed with sqlglot, file readers and server settings denied).
    QualityError when it is anything else. The statement still runs through the governed engine."""
    text = sql.strip().rstrip(";").strip()
    verdict = sqlkit.validate(text, engine, allowed=None)
    if not verdict.ok:
        raise QualityError(f"custom SQL: {verdict.error}")
    written = sqlguard.write_kind(text)
    if written:
        raise QualityError(f"custom SQL must only read data (found {written})")
    return verdict.sql


def adds_custom_sql(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> bool:
    """True when `new` holds a custom_sql statement that `old` did not: whoever saves it becomes the run-as identity of the stored object."""
    before = {d["params"].get("sql") for d in old if d["type"] == "custom_sql"}
    return any(d["type"] == "custom_sql" and d["params"].get("sql") not in before for d in new)


def describe(defn: dict[str, Any]) -> str:
    """One readable line for a definition (logs, notifications): never contains data."""
    p, col = defn.get("params") or {}, defn.get("column")
    kind = defn["type"]
    rng = ""
    if kind in ("between", "mean_between", "length_between", "row_count_between"):
        lo, hi = p.get("min"), p.get("max")
        rng = f"{'>' if p.get('strict_min') else '>='} {lo}" if lo is not None else ""
        if hi is not None:
            rng += (" and " if rng else "") + f"{'<' if p.get('strict_max') else '<='} {hi}"
    text = {
        "not_null": f"{col} has no nulls", "unique": f"{col} is unique", "between": f"{col} {rng}", "mean_between": f"mean of {col} {rng}",
        "length_between": f"length of {col} {rng}", "row_count_between": f"row count {rng}", "in_set": f"{col} is one of {len(p.get('values') or [])} values",
        "regex": f"{col} matches a pattern", "freshness": f"{col} is newer than {p.get('max_age_hours')} h", "custom_sql": "custom SQL returns no rows",
    }[kind]
    return text


def outline(defs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The checks without their parameters (allowed values, patterns, SQL: all of which can hold data), for a person who may see the table but not read its rows."""
    return [{**d, "params": {}} for d in defs]


# ---------------------------------------------------------------- SQL predicates

def _q(name: str) -> str:
    return common.quote(name)


def regex_predicate(engine: str, expr: str, pattern: str) -> str:
    """SQL that is true when `expr` contains a match of `pattern` (the engine's own regular expression flavour)."""
    lit = common.literal(pattern, engine)
    if engine == "duckdb":
        return f"regexp_matches({expr}, {lit})"
    if engine.startswith("postgres"):
        return f"({expr} ~ {lit})"
    if engine == "spark":
        return f"({expr} rlike {lit})"
    if engine == "chdb":
        return f"match({expr}, {lit})"
    raise QualityError(f"pattern checks are not available on the {engine} engine")


def _num(v: Any) -> str:
    return repr(float(v)) if isinstance(v, float) else str(int(v))


def _bound_violation(col: str, p: dict[str, Any], expr: str | None = None) -> str:
    expr = expr or col
    parts = []
    if p.get("min") is not None:
        parts.append(f"{expr} {'<=' if p.get('strict_min') else '<'} {_num(p['min'])}")
    if p.get("max") is not None:
        parts.append(f"{expr} {'>=' if p.get('strict_max') else '>'} {_num(p['max'])}")
    return "(" + " or ".join(parts) + ")"


def failing_sql(fqn: str, defn: dict[str, Any], engine: str, limit: int) -> str:
    """A SELECT returning rows of the table that break a row level check. QualityError for checks that judge the table as a whole."""
    table, kind, p = common.table_ref(fqn), defn["type"], defn.get("params") or {}
    col = _q(defn["column"]) if defn.get("column") else ""
    if kind == "custom_sql":
        return f"select * from ({check_sql(p['sql'], engine)}) as violations limit {int(limit)}"
    if kind == "not_null":
        where = f"{col} is null"
    elif kind == "unique":
        where = f"{col} in (select {col} from {table} where {col} is not null group by {col} having count(*) > 1)"
    elif kind == "between":
        where = f"{col} is not null and {_bound_violation(col, p)}"
    elif kind == "in_set":
        lits = ", ".join(_num(v) if isinstance(v, (int, float)) else common.literal(str(v), engine) for v in p["values"])
        where = f"{col} is not null and {col} not in ({lits})"
    elif kind == "regex":
        where = f"{col} is not null and not {regex_predicate(engine, col, p['pattern'])}"
    elif kind == "length_between":
        where = f"{col} is not null and {_bound_violation(col, p, f'length({col})')}"
    else:
        raise QualityError(f"{kind.replace('_', ' ')} is measured on the whole table or column, so there are no individual failing rows to show")
    order = f" order by {col}" if kind == "unique" else ""
    return f"select * from {table} where {where}{order} limit {int(limit)}"
