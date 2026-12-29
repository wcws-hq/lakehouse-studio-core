# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Databricks built-in functions whose DuckDB equivalent has a different name, arguments or result.

`dbsql.py` parses a statement as Databricks SQL, and every function named here is parsed as a plain call (`exp.Anonymous`) so its handler sees
the arguments in the order the Databricks documentation lists them. A handler returns the DuckDB expression with the Databricks result, or
raises `Unsupported` with what to write instead. Functions that are not here are left to sqlglot's own Databricks to DuckDB mapping (which
is right for most of the common ones) or, when DuckDB has the same function, run as written.

Each entry cites the behaviour it reproduces: https://docs.databricks.com/gcp/en/sql/language-manual/functions/<name>.
"""
import re
from functools import lru_cache
from typing import Callable

import sqlglot
from sqlglot import exp

from app.engines.base import EngineError

Args = list[exp.Expression]
Handler = Callable[["Context", Args], exp.Expression]


class Unsupported(EngineError):
    """A Databricks function or form the DuckDB engine cannot run; the message says what to write instead."""


class Context:
    """What a handler may need besides its arguments: the person running the statement."""

    def __init__(self, username: str | None, is_member: Callable[[str], bool] | None = None) -> None:
        self.username, self.is_member = username, is_member


REGISTRY: dict[str, Handler] = {}


def fn(*names: str) -> Callable[[Handler], Handler]:
    def register(handler: Handler) -> Handler:
        for n in names:
            REGISTRY[n] = handler
        return handler
    return register


# ---------- helpers ----------

@lru_cache(maxsize=512)
def _parsed(template: str) -> exp.Expression:
    return sqlglot.parse_one(template, read="duckdb")


_SLOT = re.compile(r"^_a(\d+)$")


def tpl(template: str, *args: exp.Expression) -> exp.Expression:
    """A DuckDB expression written as SQL text where `_a0`, `_a1`, ... stand for the arguments (copied in, so an argument may appear twice)."""
    tree = _parsed(template).copy()

    def fill(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.Column) and not node.table:
            m = _SLOT.match(node.name)
            if m:
                return args[int(m.group(1))].copy()
        return node
    out = tree.transform(fill)
    return exp.Paren(this=out) if isinstance(out, (exp.Binary, exp.Case, exp.If)) else out


def text(e: exp.Expression) -> str | None:
    """The value of a string literal, else None."""
    return e.name if isinstance(e, exp.Literal) and e.is_string else None


def num(e: exp.Expression) -> int | None:
    """The value of a whole number literal (a leading minus included), else None."""
    if isinstance(e, exp.Neg):
        v = num(e.this)
        return None if v is None else -v
    if isinstance(e, exp.Literal) and not e.is_string:
        try:
            return int(e.name)
        except ValueError:
            return None
    return None


def call(name: str, *args: exp.Expression) -> exp.Expression:
    return exp.Anonymous(this=name, expressions=list(args))


def string(value: str) -> exp.Expression:
    return exp.Literal.string(value)


def want(name: str, args: Args, low: int, high: int | None = None) -> None:
    high = low if high is None else high
    if not low <= len(args) <= high:
        raise Unsupported(f"[WRONG_NUM_ARGS] The `{name}` requires {low if low == high else f'{low} to {high}'} parameters but the actual number is {len(args)}. SQLSTATE: 42605")


def unit_of(e: exp.Expression, name: str) -> str:
    """The unit named by a DATEADD or DATEDIFF first argument, as DuckDB spells it (`day`, `month`, ...)."""
    raw = (text(e) or (e.name if isinstance(e, (exp.Column, exp.Var, exp.Identifier)) else "")).lower().rstrip("s") if isinstance(e, exp.Expression) else ""
    units = {"year": "year", "yyyy": "year", "yy": "year", "quarter": "quarter", "month": "month", "mon": "month", "mm": "month", "week": "week", "day": "day",
             "dd": "day", "dayofyear": "day", "hour": "hour", "minute": "minute", "second": "second", "millisecond": "millisecond",
             "microsecond": "microsecond"}
    if raw not in units:
        raise Unsupported(f"[INVALID_PARAMETER_VALUE.DATETIME_UNIT] The value of parameter(s) `unit` in `{name}` is invalid: {raw or 'it must be a unit name such as DAY'}. SQLSTATE: 22023")
    return units[raw]


_INTERVAL = {"year": "to_years", "quarter": "to_months", "month": "to_months", "week": "to_weeks", "day": "to_days", "hour": "to_hours",
             "minute": "to_minutes", "second": "to_seconds", "millisecond": "to_milliseconds", "microsecond": "to_microseconds"}


def timestamp_of(e: exp.Expression) -> exp.Expression:
    """The argument as a TIMESTAMP (an instant, shown in the UTC session time zone); a string or a date is converted."""
    return tpl("CAST(_a0 AS TIMESTAMPTZ)", e)


def date_of(e: exp.Expression) -> exp.Expression:
    return tpl("CAST(_a0 AS DATE)", e)


# ---------- Java date and time patterns (DateTimeFormatter) as DuckDB strftime and strptime formats ----------

_PATTERN_RUNS = {
    "yyyy": "%Y", "yyy": "%Y", "yy": "%y", "y": "%Y", "MMMM": "%B", "MMM": "%b", "MM": "%m", "M": "%-m", "dd": "%d", "d": "%-d", "DDD": "%j", "D": "%-j",
    "EEEE": "%A", "EEE": "%a", "EE": "%a", "E": "%a", "HH": "%H", "H": "%-H", "hh": "%I", "h": "%-I", "mm": "%M", "m": "%-M", "ss": "%S", "s": "%-S",
    "SSS": "%g", "SSSSSS": "%f", "a": "%p", "zzz": "%Z", "z": "%Z", "Z": "%z", "XXX": "%z", "XX": "%z", "X": "%z",
}


def java_pattern(pattern: str, what: str) -> str:
    """A Databricks datetime pattern such as `yyyy-MM-dd HH:mm:ss` as a strftime format; a letter this engine cannot print raises `Unsupported`."""
    out: list[str] = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "'":
            end = pattern.find("'", i + 1)
            while end != -1 and pattern[end + 1:end + 2] == "'":
                end = pattern.find("'", end + 2)
            if end == -1:
                raise Unsupported(f"[INVALID_PARAMETER_VALUE.PATTERN] The value of parameter(s) `format` in `{what}` is invalid: unterminated quote in '{pattern}'. SQLSTATE: 22023")
            out.append(pattern[i + 1:end].replace("''", "'").replace("%", "%%") or "'")
            i = end + 1
        elif c.isalpha():
            j = i
            while j < len(pattern) and pattern[j] == c:
                j += 1
            run = pattern[i:j]
            mapped = _PATTERN_RUNS.get(run) or (_PATTERN_RUNS.get(c * min(len(run), 4)) if c in "yMEhHdsmZzX" else None)
            if mapped is None:
                raise Unsupported(f"[INVALID_PARAMETER_VALUE.PATTERN] The value of parameter(s) `format` in `{what}` is invalid: the pattern letter '{run}' is not supported on this engine. SQLSTATE: 22023")
            out.append(mapped)
            i = j
        else:
            out.append("%%" if c == "%" else c)
            i += 1
    return "".join(out)


def pattern_arg(e: exp.Expression, what: str) -> exp.Expression:
    value = text(e)
    if value is None:
        raise Unsupported(f"[INVALID_PARAMETER_VALUE.PATTERN] The pattern of `{what}` must be a string literal such as 'yyyy-MM-dd' on this engine. SQLSTATE: 22023")
    return string(java_pattern(value, what))


# ---------- clock and identity ----------

@fn("current_date", "curdate")
def _current_date(ctx: Context, a: Args) -> exp.Expression:
    return exp.CurrentDate()


@fn("current_timestamp", "now", "getdate")
def _current_timestamp(ctx: Context, a: Args) -> exp.Expression:
    return exp.CurrentTimestamp()


@fn("current_timezone")
def _current_timezone(ctx: Context, a: Args) -> exp.Expression:
    return tpl("current_setting('TimeZone')")


@fn("current_user", "session_user", "user")
def _current_user(ctx: Context, a: Args) -> exp.Expression:
    if ctx.username is None:
        raise Unsupported("[INTERNAL_ERROR] The signed-in user is unknown, so current_user() cannot be answered")
    return string(ctx.username)


@fn("current_catalog")
def _current_catalog(ctx: Context, a: Args) -> exp.Expression:
    return call("current_catalog")  # the same value; written as a call so the column keeps the name current_catalog()


@fn("is_member", "is_account_group_member")
def _is_member(ctx: Context, a: Args) -> exp.Expression:
    want("is_member", a, 1)
    group = text(a[0])
    if group is None or ctx.is_member is None:
        raise Unsupported("[INVALID_PARAMETER_VALUE] is_member() takes the group name as a string literal. SQLSTATE: 22023")
    return exp.Boolean(this=ctx.is_member(group))


# ---------- dates ----------

@fn("date_add", "dateadd", "timestampadd")
def _date_add(ctx: Context, a: Args) -> exp.Expression | None:
    if len(a) == 2 and isinstance(a[1], exp.Interval):
        return None  # DuckDB's date_add(date, interval)
    if len(a) == 2:  # date_add(start, days): a DATE
        return tpl("CAST(CAST(_a0 AS DATE) + CAST(_a1 AS INTEGER) AS DATE)", a[0], a[1])
    want("dateadd", a, 3)
    unit = unit_of(a[0], "dateadd")
    value = tpl("CAST(_a0 AS BIGINT) * 3", a[1]) if unit == "quarter" else tpl("CAST(_a0 AS BIGINT)", a[1])
    return exp.Add(this=timestamp_of(a[2]), expression=call(_INTERVAL[unit], value))


@fn("date_sub")
def _date_sub(ctx: Context, a: Args) -> exp.Expression | None:
    if len(a) == 3:
        return None  # DuckDB's date_sub(part, start, end), which datediff writes
    want("date_sub", a, 2)
    return tpl("CAST(CAST(_a0 AS DATE) - CAST(_a1 AS INTEGER) AS DATE)", a[0], a[1])


@fn("datediff", "date_diff", "timestampdiff")
def _datediff(ctx: Context, a: Args) -> exp.Expression:
    if len(a) == 2:  # datediff(end, start): whole days between the two dates
        return tpl("CAST(CAST(_a0 AS DATE) - CAST(_a1 AS DATE) AS INTEGER)", a[0], a[1])
    want("datediff", a, 3)
    return call("date_sub", string(unit_of(a[0], "datediff")), timestamp_of(a[1]), timestamp_of(a[2]))  # whole units elapsed, like Databricks (date_diff counts boundaries)


_TRUNC_UNITS = {"year": "year", "yyyy": "year", "yy": "year", "quarter": "quarter", "month": "month", "mon": "month", "mm": "month", "week": "week",
                "day": "day", "dd": "day", "hour": "hour", "minute": "minute", "second": "second", "millisecond": "millisecond", "microsecond": "microsecond"}


@fn("date_trunc")
def _date_trunc(ctx: Context, a: Args) -> exp.Expression:
    want("date_trunc", a, 2)
    unit = text(a[0])
    if unit is None:
        raise Unsupported("[INVALID_PARAMETER_VALUE] The unit of date_trunc must be a string literal such as 'MONTH' on this engine. SQLSTATE: 22023")
    part = _TRUNC_UNITS.get(unit.lower())
    if part is None:
        return exp.Null()  # an unknown unit gives NULL
    return tpl("CAST(date_trunc(" + repr(part) + ", CAST(_a0 AS TIMESTAMPTZ)) AS TIMESTAMPTZ)", a[1])


@fn("trunc")
def _trunc(ctx: Context, a: Args) -> exp.Expression | None:
    if len(a) == 1:
        return None  # trunc(number) of DuckDB
    want("trunc", a, 2)
    unit = text(a[1])
    if unit is None:
        raise Unsupported("[INVALID_PARAMETER_VALUE] The unit of trunc must be a string literal such as 'MM' on this engine. SQLSTATE: 22023")
    part = {"year": "year", "yyyy": "year", "yy": "year", "quarter": "quarter", "month": "month", "mon": "month", "mm": "month", "week": "week"}.get(unit.lower())
    if part is None:
        return exp.Null()
    return tpl("CAST(date_trunc(" + repr(part) + ", CAST(_a0 AS DATE)) AS DATE)", a[0])


@fn("date_format")
def _date_format(ctx: Context, a: Args) -> exp.Expression:
    want("date_format", a, 2)
    return call("strftime", timestamp_of(a[0]), pattern_arg(a[1], "date_format"))


@fn("to_date", "try_to_date")
def _to_date(ctx: Context, a: Args) -> exp.Expression:
    want("to_date", a, 1, 2)
    if len(a) == 1:
        return tpl("CAST(_a0 AS DATE)", a[0])
    return tpl("CAST(strptime(_a0, _a1) AS DATE)", a[0], pattern_arg(a[1], "to_date"))


@fn("to_timestamp", "try_to_timestamp")
def _to_timestamp(ctx: Context, a: Args) -> exp.Expression:
    want("to_timestamp", a, 1, 2)
    if len(a) == 1:
        return timestamp_of(a[0])
    return tpl("CAST(strptime(_a0, _a1) AS TIMESTAMPTZ)", a[0], pattern_arg(a[1], "to_timestamp"))


@fn("unix_timestamp", "to_unix_timestamp")
def _unix_timestamp(ctx: Context, a: Args) -> exp.Expression:
    want("unix_timestamp", a, 0, 2)
    if not a:
        return tpl("CAST(epoch(current_timestamp) AS BIGINT)")
    if len(a) == 1:
        return tpl("CAST(epoch(CAST(_a0 AS TIMESTAMPTZ)) AS BIGINT)", a[0])
    return tpl("CAST(epoch(CAST(strptime(_a0, _a1) AS TIMESTAMPTZ)) AS BIGINT)", a[0], pattern_arg(a[1], "unix_timestamp"))


@fn("from_unixtime")
def _from_unixtime(ctx: Context, a: Args) -> exp.Expression:
    want("from_unixtime", a, 1, 2)
    pattern = pattern_arg(a[1], "from_unixtime") if len(a) == 2 else string("%Y-%m-%d %H:%M:%S")
    return call("strftime", tpl("CAST(epoch_ms(CAST(_a0 AS BIGINT) * 1000) AS TIMESTAMPTZ)", a[0]), pattern)


@fn("timestamp_seconds")
def _timestamp_seconds(ctx: Context, a: Args) -> exp.Expression:
    return tpl("CAST(epoch_ms(CAST(_a0 AS BIGINT) * 1000) AS TIMESTAMPTZ)", a[0])


@fn("timestamp_millis")
def _timestamp_millis(ctx: Context, a: Args) -> exp.Expression:
    return tpl("CAST(epoch_ms(CAST(_a0 AS BIGINT)) AS TIMESTAMPTZ)", a[0])


@fn("timestamp_micros")
def _timestamp_micros(ctx: Context, a: Args) -> exp.Expression:
    return tpl("CAST(epoch_ms(CAST(_a0 / 1000 AS BIGINT)) AS TIMESTAMPTZ)", a[0])


@fn("unix_seconds")
def _unix_seconds(ctx: Context, a: Args) -> exp.Expression:
    return tpl("CAST(epoch(CAST(_a0 AS TIMESTAMPTZ)) AS BIGINT)", a[0])


@fn("unix_millis")
def _unix_millis(ctx: Context, a: Args) -> exp.Expression:
    return tpl("epoch_ms(CAST(_a0 AS TIMESTAMPTZ))", a[0])


@fn("unix_micros")
def _unix_micros(ctx: Context, a: Args) -> exp.Expression:
    return tpl("epoch_us(CAST(_a0 AS TIMESTAMPTZ))", a[0])


@fn("unix_date")
def _unix_date(ctx: Context, a: Args) -> exp.Expression:
    return tpl("CAST(CAST(_a0 AS DATE) - DATE '1970-01-01' AS INTEGER)", a[0])


@fn("date_from_unix_date")
def _date_from_unix_date(ctx: Context, a: Args) -> exp.Expression:
    return tpl("CAST(DATE '1970-01-01' + CAST(_a0 AS INTEGER) AS DATE)", a[0])


@fn("make_timestamp")
def _make_timestamp(ctx: Context, a: Args) -> exp.Expression:
    want("make_timestamp", a, 6, 7)
    return tpl("CAST(make_timestamp(CAST(_a0 AS BIGINT), CAST(_a1 AS BIGINT), CAST(_a2 AS BIGINT), CAST(_a3 AS BIGINT), CAST(_a4 AS BIGINT), CAST(_a5 AS DOUBLE)) AS TIMESTAMPTZ)", *a[:6])


@fn("add_months")
def _add_months(ctx: Context, a: Args) -> exp.Expression:
    want("add_months", a, 2)
    return tpl("CAST(CAST(_a0 AS DATE) + to_months(CAST(_a1 AS INTEGER)) AS DATE)", a[0], a[1])


@fn("months_between")
def _months_between(ctx: Context, a: Args) -> exp.Expression:
    want("months_between", a, 2, 3)
    round_off = a[2] if len(a) == 3 else exp.true()
    x, y = timestamp_of(a[0]), timestamp_of(a[1])
    months = "((year(_a0) - year(_a1)) * 12 + (month(_a0) - month(_a1)))"
    same = "(day(_a0) = day(_a1) OR (day(_a0) = day(last_day(_a0)) AND day(_a1) = day(last_day(_a1))))"
    secs = "((hour(_a0) * 3600 + minute(_a0) * 60 + second(_a0)) - (hour(_a1) * 3600 + minute(_a1) * 60 + second(_a1)))"
    frac = f"(CAST({months} AS DOUBLE) + ((day(_a0) - day(_a1)) * 86400 + {secs}) / (31 * 86400.0))"
    return tpl(f"CASE WHEN {same} THEN CAST({months} AS DOUBLE) WHEN _a2 THEN round({frac}, 8) ELSE {frac} END", x, y, round_off)


@fn("last_day")
def _last_day(ctx: Context, a: Args) -> exp.Expression:
    return tpl("last_day(CAST(_a0 AS DATE))", a[0])


@fn("next_day")
def _next_day(ctx: Context, a: Args) -> exp.Expression:
    want("next_day", a, 2)
    weekday = "list_position(['mo','tu','we','th','fr','sa','su'], lower(left(_a1, 2)))"
    return tpl(f"CAST(CAST(_a0 AS DATE) + CAST((({weekday} - isodow(CAST(_a0 AS DATE)) + 6) % 7) + 1 AS INTEGER) AS DATE)", a[0], a[1])


@fn("date_part", "datepart")
def _date_part(ctx: Context, a: Args) -> exp.Expression:
    want("date_part", a, 2)
    field = (text(a[0]) or (a[0].name if isinstance(a[0], exp.Column) else "")).lower()
    if field in ("dow", "dayofweek"):
        return tpl("(isodow(CAST(_a0 AS TIMESTAMPTZ)) % 7 + 1)", a[1])
    if field in ("dow_iso", "dayofweek_iso", "isodow"):
        return tpl("isodow(CAST(_a0 AS TIMESTAMPTZ))", a[1])
    return call("date_part", string(field), a[1])


@fn("dayofweek")
def _dayofweek(ctx: Context, a: Args) -> exp.Expression:
    return tpl("(isodow(CAST(_a0 AS TIMESTAMPTZ)) % 7 + 1)", a[0])  # 1 = Sunday to 7 = Saturday


@fn("weekday")
def _weekday(ctx: Context, a: Args) -> exp.Expression:
    return tpl("(isodow(CAST(_a0 AS TIMESTAMPTZ)) - 1)", a[0])  # 0 = Monday


def _date_part_of(part: str) -> Handler:
    def handler(ctx: Context, a: Args) -> exp.Expression:
        want(part, a, 1)
        return tpl(f"{part}(CAST(_a0 AS TIMESTAMPTZ))", a[0])  # a date, a timestamp or text such as '2026-10-17'
    return handler


for _part in ("year", "month", "day", "dayofmonth", "dayofyear", "weekofyear", "quarter", "hour", "minute", "second"):
    fn(_part)(_date_part_of(_part))


@fn("dayname")
def _dayname(ctx: Context, a: Args) -> exp.Expression:
    return tpl("strftime(CAST(_a0 AS TIMESTAMPTZ), '%a')", a[0])


@fn("monthname")
def _monthname(ctx: Context, a: Args) -> exp.Expression:
    return tpl("strftime(CAST(_a0 AS TIMESTAMPTZ), '%b')", a[0])


@fn("from_utc_timestamp")
def _from_utc_timestamp(ctx: Context, a: Args) -> exp.Expression:
    return tpl("CAST(timezone(_a1, CAST(_a0 AS TIMESTAMPTZ)) AS TIMESTAMPTZ)", a[0], a[1])


@fn("to_utc_timestamp")
def _to_utc_timestamp(ctx: Context, a: Args) -> exp.Expression:
    return tpl("timezone(_a1, CAST(CAST(_a0 AS TIMESTAMPTZ) AS TIMESTAMP))", a[0], a[1])


# ---------- strings ----------

@fn("concat")
def _concat(ctx: Context, a: Args) -> exp.Expression:
    if not a:
        return string("")
    out = a[0]
    for nxt in a[1:]:
        out = exp.DPipe(this=out, expression=nxt)  # NULL when any argument is NULL, as in Databricks (DuckDB's concat skips NULLs)
    return exp.Paren(this=out)


@fn("substring", "substr")
def _substring(ctx: Context, a: Args) -> exp.Expression:
    want("substring", a, 2, 3)
    pos = a[1]
    if num(pos) == 0:
        start: exp.Expression = exp.Literal.number(1)
    elif num(pos) is None and not isinstance(pos, (exp.Case, exp.Paren)):
        start = tpl("CASE WHEN _a0 = 0 THEN 1 ELSE _a0 END", pos)  # position 0 means 1 in Databricks
    else:
        start = pos
    return call("substring", a[0], start, *a[2:])


@fn("split")
def _split(ctx: Context, a: Args) -> exp.Expression:
    want("split", a, 2, 3)
    if len(a) == 3 and (num(a[2]) is None or num(a[2]) > 0):
        raise Unsupported("[UNSUPPORTED_FEATURE] split(str, regex, limit) with a positive limit is not available on this engine; use split(str, regex) and array slicing")
    return call("string_split_regex", a[0], a[1])


@fn("regexp_extract")
def _regexp_extract(ctx: Context, a: Args) -> exp.Expression:
    want("regexp_extract", a, 2, 3)
    return call("regexp_extract", a[0], a[1], a[2] if len(a) == 3 else exp.Literal.number(1))


@fn("regexp_extract_all")
def _regexp_extract_all(ctx: Context, a: Args) -> exp.Expression:
    want("regexp_extract_all", a, 2, 3)
    return call("regexp_extract_all", a[0], a[1], a[2] if len(a) == 3 else exp.Literal.number(1))


def replacement(value: str) -> str:
    """A Databricks (Java) regexp replacement, where $1 is a group and a backslash escapes the next character, as an RE2 rewrite string."""
    out, i = [], 0
    while i < len(value):
        c = value[i]
        if c == "\\" and i + 1 < len(value):
            out.append("\\\\" if value[i + 1] == "\\" else value[i + 1])
            i += 2
        elif c == "$" and i + 1 < len(value) and value[i + 1].isdigit():
            out.append("\\" + value[i + 1])
            i += 2
        else:
            out.append("\\\\" if c == "\\" else c)
            i += 1
    return "".join(out)


@fn("regexp_replace")
def _regexp_replace(ctx: Context, a: Args) -> exp.Expression | None:
    want("regexp_replace", a, 3, 4)
    if len(a) == 4:
        return None  # DuckDB's own form with options, as an earlier pass wrote it
    value = text(a[2])
    rep = string(replacement(value)) if value is not None else a[2]
    return call("regexp_replace", a[0], a[1], rep, string("g"))  # every match is replaced; DuckDB replaces the first unless told 'g'


@fn("regexp_count")
def _regexp_count(ctx: Context, a: Args) -> exp.Expression:
    return tpl("CAST(len(regexp_extract_all(_a0, _a1)) AS INTEGER)", a[0], a[1])


@fn("regexp_substr")
def _regexp_substr(ctx: Context, a: Args) -> exp.Expression:
    return tpl("nullif(regexp_extract(_a0, _a1), '')", a[0], a[1])


@fn("initcap")
def _initcap(ctx: Context, a: Args) -> exp.Expression:
    return tpl("array_to_string(list_transform(string_split(lower(_a0), ' '), w -> upper(w[1:1]) || w[2:]), ' ')", a[0])


def _padding(name: str) -> Handler:
    def handler(ctx: Context, a: Args) -> exp.Expression:
        want(name, a, 2, 3)
        return call(name, a[0], a[1], a[2] if len(a) == 3 else string(" "))
    return handler


fn("lpad")(_padding("lpad"))
fn("rpad")(_padding("rpad"))


@fn("format_string", "printf")
def _format_string(ctx: Context, a: Args) -> exp.Expression:
    return call("printf", *a)


@fn("format_number")
def _format_number(ctx: Context, a: Args) -> exp.Expression:
    want("format_number", a, 2)
    places = num(a[1])
    if places is None or places < 0:
        raise Unsupported("[INVALID_PARAMETER_VALUE] The number of decimal places of format_number must be a non-negative integer literal on this engine. SQLSTATE: 22023")
    return call("format", string("{:,." + str(places) + "f}"), a[0])


def _trimmer(name: str) -> Handler:
    leading = name == "ltrim"

    def handler(ctx: Context, a: Args) -> exp.Expression:
        want(name, a, 1, 2)
        if len(a) == 1:
            return call(name, a[0])
        chars = text(a[0])  # Databricks writes the characters first, ltrim(trimStr, str); DuckDB writes them last, so the call is spelled out as a regular expression
        if chars is None:
            raise Unsupported(f"[INVALID_PARAMETER_VALUE] The characters to trim in {name}(trimStr, str) must be a string literal on this engine. SQLSTATE: 22023")
        group = "[" + "".join("\\" + c if c in "\\^-]" else c for c in chars) + "]+"
        return call("regexp_replace", a[1], string(("^" + group) if leading else (group + "$")), string(""), string("g"))
    return handler


fn("ltrim")(_trimmer("ltrim"))
fn("rtrim")(_trimmer("rtrim"))


@fn("btrim")
def _btrim(ctx: Context, a: Args) -> exp.Expression:
    want("btrim", a, 1, 2)
    return call("trim", *a)


@fn("startswith")
def _startswith(ctx: Context, a: Args) -> exp.Expression:
    return call("starts_with", *a)


@fn("endswith")
def _endswith(ctx: Context, a: Args) -> exp.Expression:
    return call("ends_with", *a)


@fn("locate")
def _locate(ctx: Context, a: Args) -> exp.Expression:
    want("locate", a, 2, 3)
    if len(a) == 2:
        return call("instr", a[1], a[0])
    return tpl("CASE WHEN _a2 < 1 THEN 0 WHEN instr(substr(_a1, _a2), _a0) = 0 THEN 0 ELSE instr(substr(_a1, _a2), _a0) + _a2 - 1 END", a[0], a[1], a[2])


@fn("space")
def _space(ctx: Context, a: Args) -> exp.Expression:
    return tpl("repeat(' ', _a0)", a[0])


@fn("substring_index")
def _substring_index(ctx: Context, a: Args) -> exp.Expression:
    want("substring_index", a, 3)
    n = num(a[2])
    if n is None:
        raise Unsupported("[INVALID_PARAMETER_VALUE] The count of substring_index must be an integer literal on this engine. SQLSTATE: 22023")
    if n == 0:
        return string("")
    window = f"list_slice(string_split(_a0, _a1), 1, {n})" if n > 0 else f"list_slice(string_split(_a0, _a1), {n}, -1)"
    return tpl(f"array_to_string({window}, _a1)", a[0], a[1])


@fn("elt")
def _elt(ctx: Context, a: Args) -> exp.Expression:
    return call("list_extract", exp.Array(expressions=a[1:]), a[0])


@fn("find_in_set")
def _find_in_set(ctx: Context, a: Args) -> exp.Expression:
    return tpl("coalesce(list_position(string_split(_a1, ','), _a0), 0)", a[0], a[1])


@fn("sha2")
def _sha2(ctx: Context, a: Args) -> exp.Expression:
    want("sha2", a, 2)
    if num(a[1]) not in (0, 256):
        raise Unsupported("[UNSUPPORTED_FEATURE] sha2 supports the bit length 256 on this engine")
    return call("sha256", a[0])


@fn("base64")
def _base64(ctx: Context, a: Args) -> exp.Expression:
    return call("to_base64", a[0])


@fn("unbase64")
def _unbase64(ctx: Context, a: Args) -> exp.Expression:
    return call("from_base64", a[0])


@fn("overlay")
def _overlay(ctx: Context, a: Args) -> exp.Expression:
    want("overlay", a, 3, 4)
    length = a[3] if len(a) == 4 else call("length", a[1])
    return tpl("substring(_a0, 1, _a2 - 1) || _a1 || substring(_a0, _a2 + _a3)", a[0], a[1], a[2], length)


def spark_type_sql(type_text: str) -> str:
    """SQL that turns the DuckDB type name `type_text` (an expression, such as `pg_typeof(x)`) into the name Databricks uses: INTEGER[] is array<int>, VARCHAR is string."""
    plain = f"regexp_replace(replace(replace(lower({type_text}), 'varchar', 'string'), 'integer', 'int'), '([a-z_]+)\\[\\]', 'array<\\1>', 'g')"
    return f"CASE {type_text} WHEN 'TIMESTAMP WITH TIME ZONE' THEN 'timestamp' WHEN 'TIMESTAMP' THEN 'timestamp_ntz' WHEN 'BLOB' THEN 'binary' ELSE {plain} END"


@fn("typeof")
def _typeof(ctx: Context, a: Args) -> exp.Expression:
    return tpl(spark_type_sql("pg_typeof(_a0)"), a[0])


# ---------- numbers ----------

@fn("bround")
def _bround(ctx: Context, a: Args) -> exp.Expression:
    want("bround", a, 1, 2)
    return call("round_even", a[0], a[1] if len(a) == 2 else exp.Literal.number(0))


@fn("log")
def _log(ctx: Context, a: Args) -> exp.Expression:
    want("log", a, 1, 2)
    return call("ln", a[0]) if len(a) == 1 else call("log", a[0], a[1])  # log(expr) is the natural logarithm, log(base, expr) takes a base


@fn("log1p")
def _log1p(ctx: Context, a: Args) -> exp.Expression:
    return tpl("ln(1 + _a0)", a[0])


@fn("expm1")
def _expm1(ctx: Context, a: Args) -> exp.Expression:
    return tpl("exp(_a0) - 1", a[0])


@fn("signum", "sign")
def _signum(ctx: Context, a: Args) -> exp.Expression:
    return call("sign", a[0])


@fn("positive")
def _positive(ctx: Context, a: Args) -> exp.Expression:
    return a[0]


@fn("negative")
def _negative(ctx: Context, a: Args) -> exp.Expression:
    return exp.Neg(this=a[0])


@fn("e")
def _e(ctx: Context, a: Args) -> exp.Expression:
    return tpl("exp(1)")


@fn("rint")
def _rint(ctx: Context, a: Args) -> exp.Expression:
    return call("round_even", a[0], exp.Literal.number(0))


@fn("hypot")
def _hypot(ctx: Context, a: Args) -> exp.Expression:
    return tpl("sqrt(_a0 * _a0 + _a1 * _a1)", a[0], a[1])


@fn("pmod")
def _pmod(ctx: Context, a: Args) -> exp.Expression:
    want("pmod", a, 2)
    return tpl("((_a0 % _a1 + _a1) % _a1)", a[0], a[1])


@fn("width_bucket")
def _width_bucket(ctx: Context, a: Args) -> exp.Expression:
    want("width_bucket", a, 4)
    return tpl("CASE WHEN _a0 < _a1 THEN 0 WHEN _a0 >= _a2 THEN _a3 + 1 ELSE CAST(floor((_a0 - _a1) / (_a2 - _a1) * _a3) AS BIGINT) + 1 END", *a)


@fn("shiftleft")
def _shiftleft(ctx: Context, a: Args) -> exp.Expression:
    return exp.Paren(this=exp.BitwiseLeftShift(this=a[0], expression=a[1]))


@fn("shiftright")
def _shiftright(ctx: Context, a: Args) -> exp.Expression:
    return exp.Paren(this=exp.BitwiseRightShift(this=a[0], expression=a[1]))


@fn("rand", "random", "randn")
def _rand(ctx: Context, a: Args) -> exp.Expression:
    if a:
        raise Unsupported("[UNSUPPORTED_FEATURE] rand(seed) cannot repeat its values on this engine; use rand() or pick rows with a hash such as hash(id) % 10")
    return call("random")


@fn("nanvl")
def _nanvl(ctx: Context, a: Args) -> exp.Expression:
    return tpl("CASE WHEN isnan(_a0) THEN _a1 ELSE _a0 END", a[0], a[1])


@fn("isnull")
def _isnull(ctx: Context, a: Args) -> exp.Expression:
    return tpl("(_a0 IS NULL)", a[0])


@fn("isnotnull")
def _isnotnull(ctx: Context, a: Args) -> exp.Expression:
    return tpl("(_a0 IS NOT NULL)", a[0])


@fn("nullifzero")
def _nullifzero(ctx: Context, a: Args) -> exp.Expression:
    return tpl("nullif(_a0, 0)", a[0])


@fn("zeroifnull")
def _zeroifnull(ctx: Context, a: Args) -> exp.Expression:
    return tpl("coalesce(_a0, 0)", a[0])


@fn("equal_null")
def _equal_null(ctx: Context, a: Args) -> exp.Expression:
    return tpl("(_a0 IS NOT DISTINCT FROM _a1)", a[0], a[1])


@fn("try_divide")
def _try_divide(ctx: Context, a: Args) -> exp.Expression:
    want("try_divide", a, 2)
    return tpl("(_a0 / nullif(_a1, 0))", a[0], a[1])


@fn("try_mod")
def _try_mod(ctx: Context, a: Args) -> exp.Expression:
    return tpl("(_a0 % nullif(_a1, 0))", a[0], a[1])


@fn("try_add")
def _try_add(ctx: Context, a: Args) -> exp.Expression:
    return exp.Try(this=exp.Add(this=a[0], expression=a[1]))


@fn("try_subtract")
def _try_subtract(ctx: Context, a: Args) -> exp.Expression:
    return exp.Try(this=exp.Sub(this=a[0], expression=a[1]))


@fn("try_multiply")
def _try_multiply(ctx: Context, a: Args) -> exp.Expression:
    return exp.Try(this=exp.Mul(this=a[0], expression=a[1]))


@fn("try_sum")
def _try_sum(ctx: Context, a: Args) -> exp.Expression:
    return call("sum", *a)


@fn("try_avg")
def _try_avg(ctx: Context, a: Args) -> exp.Expression:
    return call("avg", *a)


@fn("nvl")
def _nvl(ctx: Context, a: Args) -> exp.Expression:
    want("nvl", a, 2)
    return call("coalesce", *a)


@fn("nvl2")
def _nvl2(ctx: Context, a: Args) -> exp.Expression:
    want("nvl2", a, 3)
    return tpl("(CASE WHEN _a0 IS NOT NULL THEN _a1 ELSE _a2 END)", *a)


@fn("iff")
def _iff(ctx: Context, a: Args) -> exp.Expression:
    want("iff", a, 3)
    return tpl("(CASE WHEN _a0 THEN _a1 ELSE _a2 END)", *a)


@fn("decode")
def _decode(ctx: Context, a: Args) -> exp.Expression:
    if len(a) == 2:  # decode(binary, charset)
        return call("decode", a[0])
    want("decode", a, 3, 255)
    key, rest = a[0], a[1:]
    ifs = [exp.If(this=exp.NullSafeEQ(this=key.copy(), expression=rest[i]), true=rest[i + 1]) for i in range(0, len(rest) - 1, 2)]
    default = rest[-1] if len(rest) % 2 == 1 else None
    return exp.Paren(this=exp.Case(ifs=ifs, default=default))


@fn("assert_true")
def _assert_true(ctx: Context, a: Args) -> exp.Expression:
    return tpl("CASE WHEN _a0 THEN NULL ELSE error('[USER_RAISED_EXCEPTION] the assertion failed') END", a[0])


@fn("raise_error")
def _raise_error(ctx: Context, a: Args) -> exp.Expression:
    return call("error", a[0])


# ---------- aggregates ----------

def filtered(agg: exp.Expression, value: exp.Expression) -> exp.Expression:
    return exp.Filter(this=agg, expression=exp.Where(this=exp.Not(this=exp.Is(this=value.copy(), expression=exp.Null()))))


@fn("first", "first_value")
def _first(ctx: Context, a: Args) -> exp.Expression:
    want("first", a, 1, 2)
    ignore_nulls = len(a) == 2 and isinstance(a[1], exp.Boolean) and bool(a[1].this)
    return filtered(call("first", a[0]), a[0]) if ignore_nulls else call("first", a[0])


@fn("last", "last_value")
def _last(ctx: Context, a: Args) -> exp.Expression:
    want("last", a, 1, 2)
    ignore_nulls = len(a) == 2 and isinstance(a[1], exp.Boolean) and bool(a[1].this)
    return filtered(call("last", a[0]), a[0]) if ignore_nulls else call("last", a[0])


@fn("collect_list", "array_agg")
def _collect_list(ctx: Context, a: Args) -> exp.Expression:
    return filtered(call("list", a[0]), a[0])  # NULL values are skipped


@fn("collect_set")
def _collect_set(ctx: Context, a: Args) -> exp.Expression:
    return filtered(exp.Anonymous(this="list", expressions=[exp.Distinct(expressions=[a[0]])]), a[0])


@fn("percentile")
def _percentile(ctx: Context, a: Args) -> exp.Expression:
    want("percentile", a, 2, 3)
    return call("quantile_cont", a[0], a[1])


@fn("percentile_approx", "approx_percentile")
def _percentile_approx(ctx: Context, a: Args) -> exp.Expression:
    want("percentile_approx", a, 2, 3)
    return call("approx_quantile", a[0], a[1])


@fn("approx_count_distinct")
def _approx_count_distinct(ctx: Context, a: Args) -> exp.Expression:
    return call("approx_count_distinct", a[0])  # the optional accuracy argument has no DuckDB counterpart


@fn("every")
def _every(ctx: Context, a: Args) -> exp.Expression:
    return call("bool_and", a[0])


@fn("some", "any")
def _some(ctx: Context, a: Args) -> exp.Expression:
    return call("bool_or", a[0])


@fn("kurtosis")
def _kurtosis(ctx: Context, a: Args) -> exp.Expression:
    return call("kurtosis_pop", a[0])  # Databricks reports the population value, DuckDB's kurtosis the bias corrected sample value


@fn("skewness")
def _skewness(ctx: Context, a: Args) -> exp.Expression:
    x = "CAST(_a0 AS DOUBLE)"  # the population skewness (m3 / m2^1.5); DuckDB's skewness is the sample estimate
    return tpl(f"((avg({x} * {x} * {x}) - 3 * avg({x}) * avg({x} * {x}) + 2 * avg({x}) * avg({x}) * avg({x})) / power(var_pop({x}), 1.5))", a[0])


@fn("std")
def _std(ctx: Context, a: Args) -> exp.Expression:
    return call("stddev", a[0])


@fn("listagg")
def _listagg(ctx: Context, a: Args) -> exp.Expression:
    want("listagg", a, 1, 2)
    return call("string_agg", a[0], a[1] if len(a) == 2 else string(""))


# ---------- arrays, maps, structs ----------

@fn("size", "cardinality", "array_size")
def _size(ctx: Context, a: Args) -> exp.Expression:
    want("size", a, 1)
    if isinstance(a[0], exp.Anonymous) and a[0].name.lower() in ("map", "map_from_arrays", "map_concat", "str_to_map") or isinstance(a[0], (exp.Map, exp.VarMap)):
        return call("cardinality", a[0])
    return call("len", a[0])


@fn("array_contains")
def _array_contains(ctx: Context, a: Args) -> exp.Expression:
    return call("list_contains", *a)


@fn("sort_array")
def _sort_array(ctx: Context, a: Args) -> exp.Expression:
    want("sort_array", a, 1, 2)
    descending = len(a) == 2 and isinstance(a[1], exp.Boolean) and not a[1].this
    return call("list_reverse_sort" if descending else "list_sort", a[0])


@fn("array_sort")
def _array_sort(ctx: Context, a: Args) -> exp.Expression:
    want("array_sort", a, 1)
    return call("list_sort", a[0], string("ASC"), string("NULLS LAST"))


@fn("array_distinct")
def _array_distinct(ctx: Context, a: Args) -> exp.Expression:
    return tpl("list_filter(_a0, (x, i) -> list_position(_a0, x) = i)", a[0])  # keeps the first occurrences in their order (list_distinct does not)


@fn("array_union")
def _array_union(ctx: Context, a: Args) -> exp.Expression:
    return tpl("list_filter(list_concat(_a0, _a1), (x, i) -> list_position(list_concat(_a0, _a1), x) = i)", a[0], a[1])


@fn("array_intersect")
def _array_intersect(ctx: Context, a: Args) -> exp.Expression:
    return call("list_intersect", call("list_distinct", a[0]), a[1])


@fn("array_except")
def _array_except(ctx: Context, a: Args) -> exp.Expression:
    return tpl("list_filter(list_distinct(_a0), x -> NOT list_contains(_a1, x))", a[0], a[1])


@fn("arrays_overlap")
def _arrays_overlap(ctx: Context, a: Args) -> exp.Expression:
    return call("list_has_any", a[0], a[1])


@fn("array_max")
def _array_max(ctx: Context, a: Args) -> exp.Expression:
    return call("list_max", a[0])


@fn("array_min")
def _array_min(ctx: Context, a: Args) -> exp.Expression:
    return call("list_min", a[0])


@fn("array_position")
def _array_position(ctx: Context, a: Args) -> exp.Expression:
    return tpl("coalesce(list_position(_a0, _a1), 0)", a[0], a[1])


@fn("array_remove")
def _array_remove(ctx: Context, a: Args) -> exp.Expression:
    return tpl("list_filter(_a0, x -> x IS DISTINCT FROM _a1)", a[0], a[1])


@fn("array_repeat")
def _array_repeat(ctx: Context, a: Args) -> exp.Expression:
    return tpl("repeat([_a0], _a1)", a[0], a[1])


@fn("array_join")
def _array_join(ctx: Context, a: Args) -> exp.Expression:
    want("array_join", a, 2, 3)
    if len(a) == 3:
        return tpl("array_to_string(list_transform(_a0, x -> coalesce(x, _a2)), _a1)", *a)
    return call("array_to_string", a[0], a[1])


@fn("array_compact")
def _array_compact(ctx: Context, a: Args) -> exp.Expression:
    return tpl("list_filter(_a0, x -> x IS NOT NULL)", a[0])


@fn("array_append")
def _array_append(ctx: Context, a: Args) -> exp.Expression:
    return call("list_append", a[0], a[1])


@fn("array_prepend")
def _array_prepend(ctx: Context, a: Args) -> exp.Expression:
    return call("list_prepend", a[1], a[0])


@fn("array_insert")
def _array_insert(ctx: Context, a: Args) -> exp.Expression:
    want("array_insert", a, 3)
    pos = num(a[1])
    if pos is None or pos < 1:
        raise Unsupported("[UNSUPPORTED_FEATURE] array_insert needs a positive integer literal position on this engine")
    return tpl(f"list_concat(list_slice(_a0, 1, {pos - 1}), [_a2], list_slice(_a0, {pos}, -1))" if pos > 1 else "list_prepend(_a2, _a0)", a[0], a[1], a[2])


@fn("slice")
def _slice(ctx: Context, a: Args) -> exp.Expression:
    want("slice", a, 3)
    return tpl("list_slice(_a0, _a1, CASE WHEN _a1 < 0 AND _a1 + _a2 - 1 >= 0 THEN -1 ELSE _a1 + _a2 - 1 END)", *a)


@fn("flatten")
def _flatten(ctx: Context, a: Args) -> exp.Expression:
    return call("flatten", a[0])


@fn("reverse")
def _reverse(ctx: Context, a: Args) -> exp.Expression:
    return call("list_reverse" if isinstance(a[0], exp.Array) else "reverse", a[0])  # DuckDB reverses text with reverse and lists with list_reverse; the type of a column is not known here


@fn("sequence")
def _sequence(ctx: Context, a: Args) -> exp.Expression:
    want("sequence", a, 2, 3)
    return call("generate_series", *a)


@fn("map_contains_key")
def _map_contains_key(ctx: Context, a: Args) -> exp.Expression:
    return call("map_contains", a[0], a[1])


@fn("map_from_arrays")
def _map_from_arrays(ctx: Context, a: Args) -> exp.Expression:
    return call("map", a[0], a[1])


@fn("str_to_map")
def _str_to_map(ctx: Context, a: Args) -> exp.Expression:
    want("str_to_map", a, 1, 3)
    pair = a[1] if len(a) > 1 else string(",")
    kv = a[2] if len(a) > 2 else string(":")
    return tpl("map(list_transform(string_split(_a0, _a1), p -> string_split(p, _a2)[1]), list_transform(string_split(_a0, _a1), p -> string_split(p, _a2)[2]))", a[0], pair, kv)


@fn("named_struct")
def _named_struct(ctx: Context, a: Args) -> exp.Expression:
    if len(a) % 2:
        raise Unsupported("[WRONG_NUM_ARGS] named_struct needs an even number of arguments: name1, value1, name2, value2. SQLSTATE: 42605")
    fields = []
    for i in range(0, len(a), 2):
        name = text(a[i])
        if name is None:
            raise Unsupported("[INVALID_PARAMETER_VALUE] The field names of named_struct must be string literals. SQLSTATE: 22023")
        fields.append(exp.PropertyEQ(this=exp.to_identifier(name), expression=a[i + 1]))
    return exp.Struct(expressions=fields)


@fn("struct")
def _struct(ctx: Context, a: Args) -> exp.Expression:
    fields = []
    for i, v in enumerate(a, 1):
        if isinstance(v, exp.Alias):
            name, v = v.alias, v.this
        elif isinstance(v, exp.Column):
            name = v.name
        else:
            name = f"col{i}"
        fields.append(exp.PropertyEQ(this=exp.to_identifier(name), expression=v))
    return exp.Struct(expressions=fields)


@fn("get_json_object")
def _get_json_object(ctx: Context, a: Args) -> exp.Expression:
    return call("json_extract_string", a[0], a[1])


@fn("json_array_length")
def _json_array_length(ctx: Context, a: Args) -> exp.Expression:
    return call("json_array_length", a[0])


@fn("json_object_keys")
def _json_object_keys(ctx: Context, a: Args) -> exp.Expression:
    return call("json_keys", a[0])


@fn("to_json")
def _to_json(ctx: Context, a: Args) -> exp.Expression:
    return tpl("CAST(to_json(_a0) AS VARCHAR)", a[0])


@fn("parse_json", "try_parse_json")
def _parse_json(ctx: Context, a: Args) -> exp.Expression:
    return tpl("CAST(_a0 AS JSON)", a[0])


@fn("variant_get", "try_variant_get")
def _variant_get(ctx: Context, a: Args) -> exp.Expression:
    want("variant_get", a, 2, 3)
    value = call("json_extract_string", a[0], a[1])
    kind = text(a[2]) if len(a) == 3 else None
    return exp.Cast(this=value, to=exp.DataType.build(kind.upper())) if kind else value


@fn("from_json")
def _from_json(ctx: Context, a: Args) -> exp.Expression | None:
    want("from_json", a, 2, 3)
    schema = text(a[1])
    if schema is None:
        raise Unsupported("[INVALID_PARAMETER_VALUE] The schema of from_json must be a string literal such as 'a INT, b STRING' on this engine. SQLSTATE: 22023")
    if schema.lstrip().startswith(("{", "[")):
        return None  # already DuckDB's structure text, as an earlier pass wrote it
    return call("from_json", a[0], string(json_structure(schema)))


def json_structure(ddl: str) -> str:
    """A Databricks schema string (`a INT, b ARRAY<STRING>`) as the structure text DuckDB's from_json takes."""
    import json

    def split(s: str) -> list[str]:
        parts, depth, cur = [], 0, ""
        for ch in s:
            depth += ch in "<(" 
            depth -= ch in ">)"
            if ch == "," and depth == 0:
                parts.append(cur)
                cur = ""
            else:
                cur += ch
        return [p for p in parts + [cur] if p.strip()]

    scalar = {"int": "INTEGER", "integer": "INTEGER", "bigint": "BIGINT", "long": "BIGINT", "smallint": "SMALLINT", "short": "SMALLINT", "tinyint": "TINYINT",
              "byte": "TINYINT", "string": "VARCHAR", "double": "DOUBLE", "float": "FLOAT", "boolean": "BOOLEAN", "date": "DATE", "timestamp": "TIMESTAMP",
              "binary": "BLOB"}

    def kind(t: str):
        t = t.strip()
        low = t.lower()
        if low.startswith("array<") and t.endswith(">"):
            return [kind(t[6:-1])]
        if low.startswith("struct<") and t.endswith(">"):
            return {k: v for k, v in (field(p) for p in split(t[7:-1]))}
        if low.startswith("decimal"):
            return t.upper()
        if low in scalar:
            return scalar[low]
        raise Unsupported(f"[INVALID_PARAMETER_VALUE] The type '{t}' in the from_json schema is not supported on this engine. SQLSTATE: 22023")

    def field(p: str):
        m = re.match(r"\s*`?(\w+)`?\s*:?\s+(.+)$", p, re.S)
        if not m:
            raise Unsupported(f"[INVALID_PARAMETER_VALUE] The from_json schema field '{p.strip()}' must read name TYPE. SQLSTATE: 22023")
        return m.group(1), kind(m.group(2))

    return json.dumps({k: v for k, v in (field(p) for p in split(ddl))}, separators=(",", ":"))


@fn("element_at", "try_element_at")
def _element_at(ctx: Context, a: Args) -> exp.Expression:
    want("element_at", a, 2)
    if text(a[1]) is not None:  # a map key
        return tpl("map_extract(_a0, _a1)[1]", a[0], a[1])
    return call("list_extract", a[0], a[1])  # 1-based, negative counts from the end


@fn("transform")
def _transform(ctx: Context, a: Args) -> exp.Expression:
    want("transform", a, 2)
    return call("list_transform", a[0], zero_based(a[1]))


@fn("filter")
def _filter(ctx: Context, a: Args) -> exp.Expression:
    want("filter", a, 2)
    return call("list_filter", a[0], zero_based(a[1]))


@fn("exists")
def _exists(ctx: Context, a: Args) -> exp.Expression:
    want("exists", a, 2)
    return tpl("(len(list_filter(_a0, _a1)) > 0)", a[0], a[1])


@fn("forall")
def _forall(ctx: Context, a: Args) -> exp.Expression:
    want("forall", a, 2)
    return tpl("(len(list_filter(_a0, _a1)) = len(_a0))", a[0], a[1])


@fn("aggregate", "reduce")
def _aggregate(ctx: Context, a: Args) -> exp.Expression:
    want("aggregate", a, 3, 4)
    folded = call("list_reduce", a[0], a[2], a[1])
    if len(a) == 4:
        return exp.Bracket(this=call("list_transform", exp.Array(expressions=[folded]), a[3]), expressions=[exp.Literal.number(1)], offset=1)
    return folded


def zero_based(lam: exp.Expression) -> exp.Expression:
    """transform(arr, (x, i) -> ...) numbers elements from 0; DuckDB's list lambdas count from 1."""
    if isinstance(lam, exp.Lambda) and len(lam.expressions) == 2:
        index = lam.expressions[1].name
        holder = exp.Paren(this=lam.this.copy())  # so that a body that is just the index has a parent to be replaced in
        for use in [n for n in holder.find_all(exp.Identifier) if n.name == index and not isinstance(n.parent, (exp.Lambda, exp.Column))]:
            use.replace(exp.Paren(this=exp.Sub(this=use.copy(), expression=exp.Literal.number(1))))
        return exp.Lambda(this=holder.this, expressions=lam.expressions)
    return lam
