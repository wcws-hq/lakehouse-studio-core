#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for Databricks SQL on the default (DuckDB) engine with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_sql_dialect.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME. A statement a person writes for a Databricks SQL warehouse must give the
result Databricks gives (https://docs.databricks.com/gcp/en/sql/language-manual/), whatever DuckDB's own dialect does:

  corpus       about 240 statements (dates, strings, numbers, aggregates, arrays, maps, structs, JSON, windows, joins, PIVOT, LATERAL VIEW, ...) with the Databricks answer, run as an
               administrator through POST /api/sql/execute; the ones with no Databricks answer on this engine are listed in GAPS and must fail with the Databricks error shape
  identity     current_user(), session_user(), is_member() answer for the signed-in person
  commands     SHOW CATALOGS / SCHEMAS / TABLES / VIEWS / COLUMNS / FUNCTIONS, USE CATALOG / SCHEMA, CREATE DATABASE, SET TIME ZONE, DESCRIBE, EXPLAIN, INSERT OVERWRITE (twice:
               the same rows), shown to an Editor only what table access lets them see
  errors       the 15 most common errors with their Databricks class and SQLSTATE, a typo from a limited person is a syntax error (400) and not a table access refusal (403)
  time travel  VERSION AS OF, TIMESTAMP AS OF, `t@v1` and `t@yyyyMMddHHmmssSSS` on a Delta table
  strings      a value with a backslash or a quote is one string (the engine reads strings as DuckDB and as Databricks do, and never lets text built around a value end it early)
  native       statements written for DuckDB (lists, structs, FROM-first, UNNEST) still run
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-sqldialect-")
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.engines import dbsql, get_engine  # noqa: E402
from app.engines.base import quote_string  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
client = TestClient(app)
ORIGIN = {"Origin": "http://localhost:3000"}


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> dict[str, str]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    token = settings_store.create_token(p["id"], creator=p, comment="sql dialect check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
    return {"Authorization": f"Bearer {token}", **ORIGIN}


def sql(who: dict[str, str], statement: str, **extra: Any) -> tuple[int, Any]:
    r = client.post("/api/sql/execute", headers=who, json={"statement": statement, **extra})
    body = r.json()
    return r.status_code, (body["rows"] if r.status_code == 200 else str(body.get("detail")))


def same(got: Any, want: Any) -> bool:
    """Rows as the API returns them against the Databricks answer: numbers to 1e-6, a timestamp with +00:00 is the same instant as one without (the session is UTC)."""
    if isinstance(want, float) or isinstance(got, float):
        try:
            return abs(float(got) - float(want)) <= 1e-6 * max(1.0, abs(float(want)))
        except (TypeError, ValueError):
            return False
    if isinstance(got, str) and isinstance(want, str):
        if got.endswith("+00:00") and got[:-6] == want:
            return True
        try:
            return float(got) == float(want)
        except ValueError:
            return got == want
    if isinstance(got, list) and isinstance(want, list):
        return len(got) == len(want) and all(same(a, b) for a, b in zip(got, want))
    if isinstance(got, dict) and isinstance(want, dict):
        return got.keys() == want.keys() and all(same(got[k], want[k]) for k in got)
    return got == want


# Statements with no Databricks answer on this engine: each fails with the error class Databricks would use for a function it does not have.
GAPS = {
    "select crc32('a')": "UNRESOLVED_ROUTINE",
    "select soundex('Miller')": "UNRESOLVED_ROUTINE",
    "select conv('ff', 16, 10)": "UNRESOLVED_ROUTINE",
    "select stack(2, 'a', 1, 'b', 2)": "UNRESOLVED_ROUTINE",
    "select schema_of_json('{\"a\":1}')": "UNRESOLVED_ROUTINE",
}


CASES: list[tuple[str, str, Any]] = [
    ('date', 'select current_date()', None),
    ('date', 'select current_date', None),
    ('date', 'select current_timestamp()', None),
    ('date', 'select current_timestamp', None),
    ('date', 'select now()', None),
    ('date', 'select curdate()', None),
    ('date', 'select current_timezone()', [['UTC']]),
    ('date', "select date_add('2026-10-17', 3)", [['2026-10-20']]),
    ('date', "select date_add(date'2026-10-17', -3)", [['2026-10-14']]),
    ('date', "select date_sub('2026-10-17', 3)", [['2026-10-14']]),
    ('date', "select datediff('2026-10-20','2026-10-17')", [[3]]),
    ('date', "select datediff(DAY, '2026-10-17', '2026-10-20')", [[3]]),
    ('date', "select datediff(MONTH, timestamp'2021-02-28 12:00:00', timestamp'2021-03-28 11:59:59')", [[0]]),
    ('date', "select datediff(MONTH, timestamp'2021-02-28 12:00:00', timestamp'2021-03-28 12:00:00')", [[1]]),
    ('date', "select date_diff('2026-10-20','2026-10-17')", [[3]]),
    ('date', "select dateadd(DAY, 3, timestamp'2026-10-17 10:00:00')", [['2026-10-20T10:00:00']]),
    ('date', "select dateadd(date'2026-10-17', 3)", [['2026-10-20']]),
    ('date', "select date_add(MONTH, -1, timestamp'2022-03-31 00:00:00')", [['2022-02-28T00:00:00']]),
    ('date', "select date_trunc('MONTH', timestamp'2026-10-17 12:34:56')", [['2026-10-01T00:00:00']]),
    ('date', "select date_trunc('week', timestamp'2026-10-17 12:34:56')", [['2026-10-12T00:00:00']]),
    ('date', "select trunc(date'2026-10-17','MM')", [['2026-10-01']]),
    ('date', "select trunc('2019-08-04', 'week')", [['2019-07-29']]),
    ('date', "select trunc('2015-10-27', 'JAHR')", [[None]]),
    ('date', "select date_format(timestamp'2026-10-17 12:34:56','yyyy-MM-dd HH:mm:ss')", [['2026-10-17 12:34:56']]),
    ('date', "select date_format(date'2026-10-17','EEEE')", [['Saturday']]),
    ('date', "select date_format(date'2026-10-17','E, d MMM yyyy')", [['Sat, 17 Oct 2026']]),
    ('date', "select date_format(timestamp'2026-10-17 15:04:05.123','hh:mm:ss a')", [['03:04:05 PM']]),
    ('date', "select date_format(date'1970-01-01', 'M')", [['1']]),
    ('date', "select to_date('2026-10-17')", [['2026-10-17']]),
    ('date', "select to_date('17/10/2026','dd/MM/yyyy')", [['2026-10-17']]),
    ('date', "select to_date(timestamp'2026-10-17 23:59:59')", [['2026-10-17']]),
    ('date', "select to_timestamp('2026-10-17 12:34:56')", [['2026-10-17T12:34:56']]),
    ('date', "select to_timestamp('17/10/2026 12:34','dd/MM/yyyy HH:mm')", [['2026-10-17T12:34:00']]),
    ('date', "select months_between('2026-10-17','2026-08-17')", [[2.0]]),
    ('date', "select months_between('1997-02-28 10:30:00', '1996-10-30')", [[3.94959677]]),
    ('date', "select add_months('2026-10-17', 2)", [['2026-12-17']]),
    ('date', "select last_day('2026-02-10')", [['2026-02-28']]),
    ('date', "select next_day('2026-10-17','Monday')", [['2026-10-19']]),
    ('date', "select extract(YEAR FROM date'2026-10-17')", [[2026]]),
    ('date', "select extract(dayofweek FROM date'2026-10-17')", [[7]]),
    ('date', "select year(date'2026-10-17'), month(date'2026-10-17'), day(date'2026-10-17'), dayofmonth(date'2026-10-17'), dayofyear(date'2026-10-17'), weekofyear(date'2026-10-17'), quarter(date'2026-10-17')", [[2026, 10, 17, 17, 290, 42, 4]]),
    ('date', "select dayofweek(date'2026-10-17')", [[7]]),
    ('date', "select weekday(date'2026-10-17')", [[5]]),
    ('date', "select dayname(date'2026-10-17')", [['Sat']]),
    ('date', "select hour(timestamp'2026-10-17 12:34:56'), minute(timestamp'2026-10-17 12:34:56'), second(timestamp'2026-10-17 12:34:56')", [[12, 34, 56]]),
    ('date', "select unix_timestamp('2026-10-17 00:00:00')", [[1792195200]]),
    ('date', "select unix_timestamp('17-10-2026', 'dd-MM-yyyy')", [[1792195200]]),
    ('date', "select to_unix_timestamp('2026-10-17','yyyy-MM-dd')", [[1792195200]]),
    ('date', 'select unix_timestamp()', None),
    ('date', 'select from_unixtime(1792195200)', [['2026-10-17 00:00:00']]),
    ('date', "select from_unixtime(1792195200,'yyyy-MM-dd')", [['2026-10-17']]),
    ('date', 'select make_date(2026,10,17)', [['2026-10-17']]),
    ('date', 'select make_timestamp(2026,10,17,12,34,56)', [['2026-10-17T12:34:56']]),
    ('date', "select timestampadd(DAY, 3, timestamp'2026-10-17 00:00:00')", [['2026-10-20T00:00:00']]),
    ('date', "select timestampdiff(DAY, timestamp'2026-10-17 00:00:00', timestamp'2026-10-20 00:00:00')", [[3]]),
    ('date', "select date_part('year', date'2026-10-17')", [[2026]]),
    ('date', "select timestamp'2026-10-17 00:00:00' - interval 1 day", [['2026-10-16T00:00:00']]),
    ('date', "select date_from_unix_date(10), unix_date(date'1970-01-11')", [['1970-01-11', 10]]),
    ('string', "select concat('a', 'b', 'c')", [['abc']]),
    ('string', "select concat('a', null)", [[None]]),
    ('string', "select concat_ws(',', 'a', null, 'b')", [['a,b']]),
    ('string', "select 'a' || null", [[None]]),
    ('string', "select substring('Spark SQL', 5), substring('Spark SQL', 5, 1), substr('Spark SQL', -3), substring('Spark SQL', 0, 2)", [['k SQL', 'k', 'SQL', 'Sp']]),
    ('string', "select substring('Spark SQL' from 2 for 3)", [['par']]),
    ('string', "select split('oneAtwoBthreeC', '[ABC]')", [[['one', 'two', 'three', '']]]),
    ('string', "select split('oneAtwoBthreeC', '[ABC]', 2)", ("ERR", 'UNSUPPORTED_FEATURE')),
    ('string', "select split('the   quick  brown', r'\\s+')", [[['the', 'quick', 'brown']]]),
    ('string', "select split('a.b.c', '\\\\.')", [[['a', 'b', 'c']]]),
    ('string', "select split_part('a,b,c', ',', 2), split_part('a,b,c', ',', -1)", [['b', 'c']]),
    ('string', "select regexp_extract('100-200', '(\\\\d+)-(\\\\d+)', 1)", [['100']]),
    ('string', "select regexp_extract('100-200', '(\\\\d+)-(\\\\d+)', 2)", [['200']]),
    ('string', "select regexp_extract('foo', '(\\\\d+)', 1)", [['']]),
    ('string', "select regexp_replace('100-200', '(\\\\d+)', 'num')", [['num-num']]),
    ('string', "select regexp_replace('a1b22', '(\\\\d+)', '<$1>')", [['a<1>b<22>']]),
    ('string', "select regexp_extract_all('a1b22', '(\\\\d+)', 1)", [[['1', '22']]]),
    ('string', "select regexp_count('a1b22', '\\\\d+')", [[2]]),
    ('string', "select regexp_like('Spark', 'S.*k'), 'Spark' rlike 'S.*k', 'Spark' regexp 'x'", [[True, True, False]]),
    ('string', "select 'ab12' rlike '^[a-z]+\\\\d+$'", [[True]]),
    ('string', "select initcap('sPark sql')", [['Spark Sql']]),
    ('string', "select lpad('hi', 5, '??'), rpad('hi', 5, '??'), lpad('hello', 3)", [['???hi', 'hi???', 'hel']]),
    ('string', "select format_string('Hello %s, %d', 'x', 5)", [['Hello x, 5']]),
    ('string', "select printf('%05.1f|%s', 3.14159, 'a')", [['003.1|a']]),
    ('string', 'select format_number(1234.5678, 2)', [['1,234.57']]),
    ('string', "select replace('abc','b','x'), translate('AaBbCc', 'abc', '123')", [['axc', 'A1B2C3']]),
    ('string', "select trim('  a  '), ltrim('  a'), rtrim('a  '), trim(BOTH 'x' FROM 'xxaxx'), trim(LEADING 'x' FROM 'xxaxx'), trim(TRAILING 'x' FROM 'xxaxx')", [['a', 'a', 'a', 'a', 'axx', 'xxa']]),
    ('string', "select ltrim('abc', 'acbabSparkSQL')", [['SparkSQL']]),
    ('string', "select btrim('xxaxx', 'x')", [['a']]),
    ('string', "select left('abc', 2), right('abc', 2)", [['ab', 'bc']]),
    ('string', "select instr('SparkSQL','SQL'), locate('SQL', 'SparkSQL'), locate('SQL', 'SQLSQL', 2), position('SQL' in 'SparkSQL')", [[6, 6, 4, 6]]),
    ('string', "select contains('Spark','ar'), startswith('Spark','Sp'), endswith('Spark','rk')", [[True, True, True]]),
    ('string', "select 'Spark' ilike 'SP%', 'Spark' like 'Sp%', 'Spark' not like 'x%'", [[True, True, True]]),
    ('string', "select 'a_b' like 'a\\\\_b', 'axb' like 'a\\\\_b'", [[True, False]]),
    ('string', "select 'a_b' like 'a/_b' escape '/', 'axb' like 'a/_b' escape '/'", [[True, False]]),
    ('string', "select length('abc'), char_length('abc'), len('abc'), upper('a'), lower('A'), ucase('a'), lcase('A'), reverse('abc'), repeat('ab', 3), space(3)", [[3, 3, 3, 'A', 'a', 'A', 'a', 'cba', 'ababab', '   ']]),
    ('string', "select substring_index('a.b.c', '.', 2), substring_index('a.b.c', '.', -1)", [['a.b', 'c']]),
    ('string', "select overlay('Spark SQL' PLACING '_' FROM 6)", [['Spark_SQL']]),
    ('string', "select elt(2, 'a', 'b'), find_in_set('b', 'a,b,c')", [['b', 2]]),
    ('string', "select 'a\\nb', 'it\\'s', 'back\\\\slash', r'raw\\n'", [['a\nb', "it's", 'back\\slash', 'raw\\n']]),
    ('string', "select length('a\\tb'), length(r'a\\tb')", [[3, 4]]),
    ('string', 'select "double quoted"', [['double quoted']]),
    ('string', "select 'a' 'b'", None),
    ('string', "select url_encode('a b&c'), url_decode('a%20b')", [['a%20b%26c', 'a b']]),
    ('string', "select typeof(1), typeof('a'), typeof(1.5), typeof(true), typeof(array(1)), typeof(cast(1 as bigint))", [['int', 'string', 'decimal(2,1)', 'boolean', 'array<int>', 'bigint']]),
    ('math', 'select round(2.5), round(-2.5), round(2.567, 2), round(1234.567, -2)', [['3', '-3', '2.57', '1200']]),
    ('math', 'select round(2.5D), round(3.5D)', [[3.0, 4.0]]),
    ('math', 'select bround(2.5), bround(3.5), bround(2.55, 1)', [['2', '4', '2.6']]),
    ('math', 'select 7 div 2, -7 div 2', [[3, -3]]),
    ('math', 'select 7 / 2', [[3.5]]),
    ('math', 'select 6 / 2', [[3.0]]),
    ('math', 'select 7 % 3, -7 % 3, mod(-7, 3), pmod(-7, 3)', [[1, -1, -1, 2]]),
    ('math', 'select try_divide(1, 0), try_divide(6, 3)', [[None, 2.0]]),
    ('math', 'select try_add(2147483647, 1), try_subtract(cast(-2147483648 as int), 1), try_multiply(2147483647, 2), try_mod(5, 0)', [[None, None, None, None]]),
    ('math', 'select 1/0', ("ERR", 'DIVIDE_BY_ZERO')),
    ('math', 'select 1 div 0', ("ERR", 'DIVIDE_BY_ZERO')),
    ('math', 'select 5 % 0', ("ERR", 'DIVIDE_BY_ZERO')),
    ('math', 'select 2147483647 + 1', ("ERR", 'overflow')),
    ('math', "select cast('a' as int)", ("ERR", 'CAST_INVALID_INPUT')),
    ('math', "select try_cast('a' as int), try_cast('12' as int)", [[None, 12]]),
    ('math', 'select cast(2147483648 as int)', ("ERR", 'CAST_OVERFLOW')),
    ('math', 'select log(100), log(10, 100), ln(1), log10(100), log2(8), exp(0), sqrt(16), pow(2, 10), power(2, 3), cbrt(27), abs(-3)', [[4.605170185988092, 2.0, 0.0, 2.0, 3.0, 1.0, 4.0, 1024.0, 8.0, 3.0, 3]]),
    ('math', 'select ceil(2.1), floor(2.9), ceiling(2.1), sign(-5), signum(5), positive(3), negative(3), factorial(5), pi() > 3, e() > 2', None),
    ('math', "select greatest(1, 2, null), least(1, 2, null), greatest('a','b')", [[2, 1, 'b']]),
    ('math', 'select width_bucket(5.3, 0.2, 10.6, 5)', [[3]]),
    ('math', 'select hypot(3, 4), degrees(pi()), radians(180) > 3, sin(0), cos(0), tan(0), atan2(1, 1) > 0', None),
    ('math', 'select rand() between 0 and 1, random() between 0 and 1, uuid() is not null', [[True, True, True]]),
    ('math', 'select rand(42)', ("ERR", 'UNSUPPORTED_FEATURE')),
    ('math', "select isnan(cast('NaN' as double)), nanvl(cast('NaN' as double), 1.0), isnull(null), isnotnull(1)", [[True, 1.0, True, True]]),
    ('math', 'select nullifzero(0), zeroifnull(null)', [[None, 0]]),
    ('cond', 'select 5 <=> null, null <=> null, 1 <=> 1, null = null', [[False, True, True, None]]),
    ('cond', 'select 1 == 1, 1 != 2, 1 <> 2, not true, !true', [[True, True, True, False, False]]),
    ('cond', "select nvl(null, 1), nvl2(1, 'a', 'b'), nvl2(null, 'a', 'b'), ifnull(null, 2), if(true, 1, 2), iff(false, 1, 2), coalesce(null, 3), nullif(1, 1)", [[1, 'a', 'b', 2, 1, 2, 3, None]]),
    ('cond', "select decode(2, 1, 'a', 2, 'b', 'z'), decode(9, 1, 'a', 'z'), decode(null, null, 'n', 'z')", [['b', 'z', 'n']]),
    ('cond', "select case when 1 > 2 then 'a' when 2 > 1 then 'b' else 'c' end, case 2 when 1 then 'x' when 2 then 'y' end", [['b', 'y']]),
    ('cond', 'select 1 is distinct from 2, 1 is not distinct from 1, null is distinct from null', [[True, True, False]]),
    ('cond', 'select 1 between 0 and 2, 3 in (1, 2, 3), 3 not in (1, 2)', [[True, True, True]]),
    ('cond', "select cast(1 as string), cast('1' as int), cast(1 as bigint), cast(1.5 as decimal(10,2)), cast('2026-10-17' as date), cast(1 as boolean), cast(1 as double), 1::string, '3'::int", [['1', 1, 1, '1.50', '2026-10-17', True, 1.0, '1', 3]]),
    ('cond', "select cast('2026-10-17 01:02:03' as timestamp), cast('2026-10-17 01:02:03' as timestamp_ntz)", [['2026-10-17T01:02:03', '2026-10-17T01:02:03']]),
    ('cond', "select cast(1 as tinyint), cast(1 as smallint), cast(1 as long), cast(1 as float), cast('a' as binary) is not null, cast(1 as decimal(5,2))", None),
    ('cond', 'select `a b`, `c``d` from (select 1 as `a b`, 2 as `c``d`)', [[1, 2]]),
    ('cond', 'select T.`x y` from (select 1 as `x y`) as T', [[1]]),
    ('cond', 'select a from (select 1 as A)', [[1]]),
    ('cond', 'select 1 as `weird name`', None),
    ('agg', 'select count(*), count(1), count(x), count(distinct x), sum(x), avg(x), min(x), max(x) from values (1),(2),(2),(null) t(x)', [[4, 4, 3, 2, 5, 1.6666666666666667, 1, 2]]),
    ('agg', 'select count_if(x > 1), any_value(x) is not null, first(x), last(x), first(x, true), last(x, true) from values (null),(2),(3),(null) t(x)', [[2, True, None, None, 2, 3]]),
    ('agg', 'select percentile(x, 0.5), percentile(x, array(0.25, 0.75)) from values (1),(2),(3),(4) t(x)', [[2.5, [1.75, 3.25]]]),
    ('agg', 'select percentile_approx(x, 0.5) from values (1),(2),(3) t(x)', [[2]]),
    ('agg', 'select approx_count_distinct(x) from values (1),(2),(2) t(x)', [[2]]),
    ('agg', 'select sort_array(collect_list(x)), sort_array(collect_set(x)) from values (1),(2),(2),(null) t(x)', [[[1, 2, 2], [1, 2]]]),
    ('agg', 'select array_agg(x) from values (1),(2) t(x)', [[[1, 2]]]),
    ('agg', 'select mode(x), median(x) from values (1),(2),(2),(4) t(x)', [[2, 2.0]]),
    ('agg', 'select round(stddev(x), 4), round(stddev_samp(x), 4), round(stddev_pop(x), 4), round(variance(x), 4), round(var_samp(x), 4), round(var_pop(x), 4) from values (1),(2),(3),(4) t(x)', [[1.291, 1.291, 1.118, 1.6667, 1.6667, 1.25]]),
    ('agg', "select max_by(a, b), min_by(a, b) from values ('x', 1),('y', 2) t(a, b)", [['y', 'x']]),
    ('agg', "select string_agg(a, ',' ) , listagg(a, '|') from values ('x'),('y') t(a)", [['x,y', 'x|y']]),
    ('agg', "select listagg(a, '|') within group (order by a desc) from values ('x'),('y') t(a)", [['y|x']]),
    ('agg', 'select bool_and(x), bool_or(x), every(x), some(x), any(x) from values (true),(false) t(x)', [[False, True, False, True, True]]),
    ('agg', 'select sum(x) filter (where x > 1), count(*) filter (where x < 3) from values (1),(2),(3) t(x)', [[5, 2]]),
    ('agg', 'select kurtosis(x) is not null, skewness(x) is not null, corr(x, y) is not null, covar_pop(x, y) is not null from values (1, 2),(2, 4),(3, 7) t(x, y)', [[True, True, True, True]]),
    ('agg', 'select try_sum(x), try_avg(x) from values (1),(2) t(x)', [[3, 1.5]]),
    ('agg', 'select count(distinct a, b) from values (1, 1),(1, 2),(1, 2),(null, 1) t(a, b)', [[2]]),
    ('complex', "select array(1,2,3), array(), array('a', null)", [[[1, 2, 3], [], ['a', None]]]),
    ('complex', "select array_contains(array(1,2,3), 2), size(array(1,2)), size(map('a', 1)), cardinality(array(1)), array_size(array(1,2,3))", [[True, 2, 1, 1, 3]]),
    ('complex', 'select size(cast(null as array<int>))', [[None]]),
    ('complex', 'select explode(array(1,2))', [[1], [2]]),
    ('complex', "select posexplode(array('a','b'))", [[0, 'a'], [1, 'b']]),
    ('complex', 'select explode_outer(cast(null as array<int>))', [[None]]),
    ('complex', 'select flatten(array(array(1,2),array(3)))', [[[1, 2, 3]]]),
    ('complex', 'select sort_array(array(3,1,2)), sort_array(array(3,1,2), false), array_sort(array(3,1,2))', [[[1, 2, 3], [3, 2, 1], [1, 2, 3]]]),
    ('complex', 'select array_distinct(array(1,1,2)), array_union(array(1,2), array(2,3)), array_intersect(array(1,2), array(2,3)), array_except(array(1,2), array(2,3))', [[[1, 2], [1, 2, 3], [2], [1]]]),
    ('complex', "select array_max(array(1,3,2)), array_min(array(1,3,2)), array_position(array(3,2,1), 1), array_remove(array(1,2,1), 1), array_repeat('a', 2), array_join(array('a','b'), ','), slice(array(1,2,3,4), 2, 2)", [[3, 1, 3, [2], ['a', 'a'], 'a,b', [2, 3]]]),
    ('complex', 'select arrays_overlap(array(1,2), array(2,3)), array_compact(array(1, null, 2)), reverse(array(1,2,3)), concat(array(1), array(2)), element_at(array(1,2,3), 2), element_at(array(1,2,3), -1)', [[True, [1, 2], [3, 2, 1], [1, 2], 2, 3]]),
    ('complex', 'select array(10,20,30)[0], array(10,20,30)[2]', [[10, 30]]),
    ('complex', 'select transform(array(1,2,3), x -> x + 1), filter(array(1,2,3), x -> x > 1), aggregate(array(1,2,3), 0, (acc, x) -> acc + x), exists(array(1,2,3), x -> x > 2), forall(array(1,2,3), x -> x > 0), reduce(array(1,2,3), 0, (acc, x) -> acc + x)', [[[2, 3, 4], [2, 3], 6, True, True, 6]]),
    ('complex', 'select transform(array(1,2,3), (x, i) -> x * i)', [[[0, 2, 6]]]),
    ('complex', "select map('a', 1, 'b', 2), map_keys(map('a', 1)), map_values(map('a', 1)), map('a', 1)['a'], element_at(map('a', 1), 'a'), map_contains_key(map('a', 1), 'a')", [[{'a': 1, 'b': 2}, ['a'], [1], 1, 1, True]]),
    ('complex', "select map_from_arrays(array('a','b'), array(1,2)), map_concat(map('a',1), map('b',2)), map_entries(map('a',1)), str_to_map('a:1,b:2', ',', ':')", None),
    ('complex', "select named_struct('a', 1, 'b', 'x'), struct(1, 'a').col1, named_struct('a', 1).a", [[{'a': 1, 'b': 'x'}, 1, 1]]),
    ('complex', 'select from_json(\'{"a":1,"b":"x"}\', \'a INT, b STRING\').a', [[1]]),
    ('complex', "select to_json(named_struct('a', 1, 'b', 'x')), to_json(array(1,2))", [['{"a":1,"b":"x"}', '[1,2]']]),
    ('complex', 'select get_json_object(\'{"a":{"b":2}}\', \'$.a.b\'), get_json_object(\'{"a":[1,2]}\', \'$.a[1]\')', [['2', '2']]),
    ('complex', 'select json_tuple(\'{"a":1,"b":"x"}\', \'a\', \'b\')', [['1', 'x']]),
    ('complex', 'select json_array_length(\'[1,2,3]\'), json_object_keys(\'{"a":1,"b":2}\')', [[3, ['a', 'b']]]),
    ('complex', 'select parse_json(\'{"a":{"b":5}}\'):a.b::int, parse_json(\'{"a":1}\'):a', None),
    ('complex', 'select j:a.b::int, j:c from (select \'{"a":{"b":7},"c":"z"}\' as j)', [[7, 'z']]),
    ('complex', 'select variant_get(parse_json(\'{"a":1}\'), \'$.a\', \'int\')', [[1]]),
    ('complex', "select sequence(1, 5), sequence(date'2026-01-01', date'2026-01-03', interval 1 day)", None),
    ('complex', 'select array_append(array(1), 2), array_prepend(array(2), 1), array_insert(array(1,3), 2, 2)', None),
    ('query', 'select x, row_number() over (order by x), rank() over (order by x), dense_rank() over (order by x), lag(x) over (order by x), lead(x, 1, 0) over (order by x), first_value(x) over (order by x), ntile(2) over (order by x) from values (1),(2),(2),(3) t(x) order by x', None),
    ('query', 'select x, sum(x) over (order by x rows between unbounded preceding and current row), sum(x) over w from values (1),(2),(3) t(x) window w as (order by x range between 1 preceding and current row) order by x', [[1, 1, 1], [2, 3, 3], [3, 6, 5]]),
    ('query', 'select x from values (2),(null),(1) t(x) order by x', [[None], [1], [2]]),
    ('query', 'select x from values (2),(null),(1) t(x) order by x desc', [[2], [1], [None]]),
    ('query', 'select x, sum(1) over (order by x) from values (2),(null),(1) t(x) order by 1 nulls last', None),
    ('query', 'select min(x), max(x) from values (2),(null),(1) t(x)', [[1, 2]]),
    ('query', "select a, count(*) from values (1, 'x'),(2, 'x'),(3, 'y') t(i, a) group by all order by all", [['x', 2], ['y', 1]]),
    ('query', "select a, count(*) c from values (1, 'x'),(2, 'x'),(3, 'y') t(i, a) group by 1 having count(*) > 1", [['x', 2]]),
    ('query', "select * from values (1, 'x'),(2, 'y') t(i, a) qualify row_number() over (order by i desc) = 1", [[2, 'y']]),
    ('query', 'select * except (b) from (select 1 a, 2 b, 3 c)', [[1, 3]]),
    ('query', 'select * exclude (b) from (select 1 a, 2 b, 3 c)', [[1, 3]]),
    ('query', 'select t.* except (b) from (select 1 a, 2 b) t', [[1]]),
    ('query', "select * from values (1,'a'),(2,'b') as t(id, v)", [[1, 'a'], [2, 'b']]),
    ('query', "select * from (values (1,'a'),(2,'b')) as t(id, v)", [[1, 'a'], [2, 'b']]),
    ('query', 'select 1 union select 1', [[1]]),
    ('query', 'select 1 union all select 1', [[1], [1]]),
    ('query', 'select 1 minus select 2', [[1]]),
    ('query', 'select 1 except select 2 intersect select 2', None),
    ('query', 'with a as (select 1 x), b as (select x + 1 y from a) select * from a, b', [[1, 2]]),
    ('query', 'select * from (select 1 id, array(1,2) arr) t lateral view explode(arr) e as v', [[1, [1, 2], 1], [1, [1, 2], 2]]),
    ('query', 'select * from (select 1 id, array(1,2) arr) t lateral view outer explode(arr) e as v', None),
    ('query', "select * from (select 'a' k, 1 v union all select 'a', 2 union all select 'b', 3) pivot (sum(v) for k in ('a', 'b'))", [[3, 3]]),
    ('query', "select * from (select 'a' k, 1 v, 'g' g union all select 'b', 3, 'g') pivot (sum(v) as s for k in ('a' as a, 'b' as b))", None),
    ('query', 'select * from (select 1 a, 2 b) unpivot (val for name in (a, b))', [['a', 1], ['b', 2]]),
    ('query', 'select * from (select 1 a, 2 b) unpivot include nulls (val for name in (a, b))', None),
    ('query', 'select * from range(3)', [[0], [1], [2]]),
    ('query', 'select id from range(1, 4, 2)', [[1], [3]]),
    ('query', 'select count(*) from range(1000) tablesample (10 percent) repeatable (1)', None),
    ('query', 'select count(*) from range(100) tablesample (5 rows)', [[5]]),
    ('query', 'select * from values (1),(2),(3) t(x) limit 2 offset 1', [[2], [3]]),
    ('query', 'select x from values (1),(2) t(x) where x in (select 2)', [[2]]),
    ('query', 'select a.x, b.y from values (1),(2) a(x) left join values (2),(3) b(y) on a.x = b.y order by a.x', [[1, None], [2, 2]]),
    ('query', 'select a.x from values (1) a(x) left semi join values (1) b(y) on a.x = b.y', [[1]]),
    ('query', 'select a.x from values (1),(2) a(x) left anti join values (1) b(y) on a.x = b.y', [[2]]),
    ('query', 'select a.x from values (1),(2) a(x) natural join values (1) b(x)', [[1]]),
    ('query', 'select distinct x from values (1),(1) t(x)', [[1]]),
    ('query', 'select 1 as x, x + 1 as y', [[1, 2]]),
    ('query', 'select x from (select 1 x) t where x = 1 and x > 0 or false', [[1]]),
    ('query', 'select * from values (1, 2) as t(a, b) cluster by a', None),
    ('query', 'select a, b from values (1, 2) as t(a, b) distribute by a sort by b', None),
    ('query', 'select /*+ BROADCAST(t) */ * from values (1) t(x)', [[1]]),
    ('query', 'select 1 -- trailing comment', [[1]]),
    ('query', '/* leading */ select 1', [[1]]),
    ('query', 'select 1; select 2', [[2]]),
    ('query', "select ';' as s; select 3", [[3]]),
    ('query', 'select 1;', [[1]]),
    ('query', 'select * from values (1) t(x) -- c1\n;\n-- c2', [[1]]),
    ('query', 'select 0x1F, 1e3, 1.5e-1, 10L, 5S, 3Y, 2.5BD, 1.5F, 2.5D', None),
    ('query', "select date'2026-10-17', timestamp'2026-10-17 01:02:03', timestamp_ntz'2026-10-17 01:02:03', X'4A', true, null", None),
    ('query', 'select current_catalog(), current_schema(), current_database()', None),
    ('query', "select current_user(), session_user(), user(), is_member('admins'), is_account_group_member('admins')", None),
    ('query', "select assert_true(true), raise_error('boom')", ("ERR", 'boom')),
    ('query', 'select typeof(1 / 2), typeof(1 div 2), typeof(1 + 1L)', [['double', 'bigint', 'bigint']]),
]


def corpus(admin: dict[str, str]) -> None:
    bad: list[str] = []
    for area, statement, want in CASES:
        status, rows = sql(admin, statement)
        if isinstance(want, tuple):  # ("ERR", class)
            if status != 400 or want[1] not in str(rows):
                bad.append(f"[{area}] {statement[:70]} -> {status} {str(rows)[:80]}")
        elif status != 200 or (want is not None and not same(rows, want)):
            bad.append(f"[{area}] {statement[:70]} -> {status} {str(rows)[:100]}")
    check(f"corpus: {len(CASES)} Databricks statements give the Databricks result", not bad, "; ".join(bad[:5]) + (f" ... {len(bad)} in all" if len(bad) > 5 else ""))
    gaps = []
    for statement, error_class in GAPS.items():
        status, rows = sql(admin, statement)
        if status != 400 or f"[{error_class}" not in str(rows):
            gaps.append(f"{statement} -> {status} {str(rows)[:80]}")
    check("corpus: functions this engine does not have fail with the Databricks error class", not gaps, "; ".join(gaps))


def identity(admin: dict[str, str], editor: dict[str, str]) -> None:
    status, rows = sql(editor, "select current_user(), session_user(), user(), is_member('no such group'), is_account_group_member('no such group')")
    check("identity: current_user(), session_user() and user() are the signed-in person", status == 200 and rows == [["editor@example.com"] * 3 + [False, False]], str(rows))
    status, rows = sql(admin, "select current_user()")
    check("identity: another person gets their own name", status == 200 and rows == [["admin@example.com"]], str(rows))
    status, rows = sql(editor, "select is_member(cast(null as string))")
    check("identity: is_member needs the group name as a literal", status == 400 and "INVALID_PARAMETER_VALUE" in str(rows), str(rows))


def commands(admin: dict[str, str], editor: dict[str, str]) -> None:
    for statement in ("create schema if not exists dlect", "create schema if not exists dlect_secret",
                      "create or replace table dlect.t (id int, name string, amt double, ts timestamp)",
                      "insert into dlect.t values (1, 'a', 10.5, '2026-01-01 10:00:00'), (2, 'b', null, '2026-01-02 11:00:00')",
                      "create or replace table dlect_secret.hidden (ssn string)", "create or replace view dlect.v as select id, nvl(name, 'none') as n from dlect.t"):
        status, rows = sql(admin, statement)
        check(f"setup: {statement[:60]}", status == 200, str(rows))
    for fqn, privileges in (("warehouse", ["USE CATALOG"]), ("warehouse.dlect", ["USE SCHEMA", "SELECT"])):
        r = client.post("/api/catalog/grants", headers=admin, json={"fqn": fqn, "principals": ["editor@example.com"], "privileges": privileges})
        check(f"setup: grant {privileges} on {fqn}", r.status_code == 200, r.text[:100])

    def rows_of(who: dict[str, str], statement: str) -> list[Any]:
        status, rows = sql(who, statement)
        return rows if status == 200 else [f"{status} {rows}"]

    check("SHOW CATALOGS lists the catalog (column `catalog`) and `system`, which holds the lineage tables every catalog reader may select from", rows_of(editor, "show catalogs") == [["system"], ["warehouse"]], str(rows_of(editor, "show catalogs")))
    check("SHOW CATALOGS LIKE takes a pattern with * and |, any case", rows_of(editor, "show catalogs like 'WARE*|nothing'") == [["warehouse"]] and rows_of(editor, "show catalogs like 'zz*'") == [])
    check("SHOW SCHEMAS (column databaseName) shows an Editor only the schemas they may see", rows_of(editor, "show schemas") == [["dlect"], ["main"]] or rows_of(editor, "show schemas") == [["dlect"]],
          str(rows_of(editor, "show schemas")))
    check("SHOW SCHEMAS IN catalog, SHOW DATABASES LIKE", ["dlect"] in rows_of(editor, "show schemas in warehouse") and rows_of(editor, "show databases like 'dl*'") == [["dlect"]])
    check("an Administrator sees every schema", ["dlect_secret"] in rows_of(admin, "show schemas"))
    check("SHOW TABLES IN schema: database, tableName, isTemporary", rows_of(editor, "show tables in dlect") == [["dlect", "t", False], ["dlect", "v", False]], str(rows_of(editor, "show tables in dlect")))
    check("SHOW TABLES FROM catalog.schema LIKE", rows_of(editor, "show tables from warehouse.dlect like 't*'") == [["dlect", "t", False]])
    check("SHOW TABLES of a schema the person may not see is empty", rows_of(editor, "show tables in dlect_secret") == [])
    check("SHOW VIEWS", rows_of(editor, "show views in dlect") == [["dlect", "v", False, False]], str(rows_of(editor, "show views in dlect")))
    check("SHOW COLUMNS IN table IN schema", rows_of(editor, "show columns in t in dlect") == [["id"], ["name"], ["amt"], ["ts"]] == rows_of(editor, "show columns in dlect.t"))
    check("SHOW FUNCTIONS LIKE", rows_of(admin, "show functions like 'date_a*'") == [["date_add"]], str(rows_of(admin, "show functions like 'date_a*'")))
    check("USE CATALOG, USE SCHEMA and an unqualified name in one script",
          rows_of(editor, "use catalog warehouse; use schema dlect; select count(*) from t") == [[2]], str(rows_of(editor, "use catalog warehouse; use schema dlect; select count(*) from t")))
    check("DESCRIBE gives col_name, data_type, comment with Databricks type names",
          rows_of(editor, "describe table dlect.t") == [["id", "int", None], ["name", "string", None], ["amt", "double", None], ["ts", "timestamp", None]], str(rows_of(editor, "describe table dlect.t")))
    extended = rows_of(editor, "describe extended dlect.t")
    check("DESCRIBE EXTENDED adds the table information", ["Table", "t", None] in extended and ["Catalog", "warehouse", None] in extended, str(extended)[:150])
    status, plan = sql(editor, "explain extended select * from dlect.t")
    check("EXPLAIN [EXTENDED] returns one text column `plan`", status == 200 and len(plan) == 1 and isinstance(plan[0][0], str), str(plan)[:100])
    r = client.post("/api/sql/execute", headers=editor, json={"statement": "show catalogs"})
    check("SHOW CATALOGS column is named catalog", r.json()["columns"][0]["name"] == "catalog")
    check("CREATE DATABASE is CREATE SCHEMA: a person without CREATE SCHEMA is refused", sql(editor, "create database if not exists dlect_new")[0] == 403)
    status, rows = sql(admin, "create database if not exists dlect_db")
    check("CREATE DATABASE IF NOT EXISTS by an Administrator, and again (idempotent)", status == 200 and sql(admin, "create database if not exists dlect_db")[0] == 200)
    check("DROP DATABASE", sql(admin, "drop database if exists dlect_db")[0] == 200 and sql(admin, "drop database if exists dlect_db")[0] == 200)
    status, rows = sql(admin, "set time zone 'America/New_York'; select current_timezone(), cast('2026-01-01 00:00:00' as timestamp)")
    check("SET TIME ZONE changes the zone of the script", status == 200 and rows[0][0] == "America/New_York" and rows[0][1].endswith("-05:00"), str(rows))
    status, rows = sql(admin, "select current_timezone()")
    check("the next statement runs in UTC again (a session lasts one statement)", status == 200 and rows == [["UTC"]], str(rows))

    # INSERT OVERWRITE: needs MODIFY, replaces the rows, reads the table it overwrites, twice the same
    status, rows = sql(editor, "insert overwrite dlect.t select id + 100, name, amt, ts from dlect.t")
    check("INSERT OVERWRITE needs MODIFY", status == 403, f"{status} {rows}")
    r = client.post("/api/catalog/grants", headers=admin, json={"fqn": "warehouse.dlect", "principals": ["editor@example.com"], "privileges": ["MODIFY"]})
    check("setup: grant MODIFY", r.status_code == 200, r.text[:100])
    statement = "insert overwrite table dlect.t select id + 100 as id, name, amt, ts from dlect.t where id < 100"
    first = sql(editor, statement)
    after_first = rows_of(admin, "select id from dlect.t order by id")
    second = sql(editor, statement)
    check("INSERT OVERWRITE replaces the rows with a query over the table itself", first[0] == 200 and after_first == [[101], [102]], f"{first} {after_first}")
    check("INSERT OVERWRITE again changes nothing more than the filter says (idempotent write)", second[0] == 200 and rows_of(admin, "select id from dlect.t order by id") == [], str(second))
    sql(admin, "insert into dlect.t values (1, 'a', 10.5, '2026-01-01 10:00:00')")
    sql(editor, "insert overwrite dlect.t values (7, 'q', 1.5, null)")
    sql(editor, "insert overwrite dlect.t values (7, 'q', 1.5, null)")
    check("INSERT OVERWRITE ... VALUES twice leaves one row", rows_of(admin, "select id, name from dlect.t") == [[7, "q"]], str(rows_of(admin, "select id, name from dlect.t")))
    for statement in ("create table if not exists dlect.once (id int)", "create table if not exists dlect.once (id int)", "drop table if exists dlect.once", "drop table if exists dlect.once"):
        check(f"idempotent DDL: {statement} twice", sql(admin, statement)[0] == 200)
    status, rows = sql(admin, "create table dlect.once (id int)")
    status2, rows2 = sql(admin, "create table dlect.once (id int)")
    check("CREATE TABLE of an existing table is TABLE_OR_VIEW_ALREADY_EXISTS (SQLSTATE 42P07)", status == 200 and status2 == 400 and "[TABLE_OR_VIEW_ALREADY_EXISTS]" in rows2 and "42P07" in rows2, str(rows2))


def errors(admin: dict[str, str], editor: dict[str, str]) -> None:
    cases = [
        ("select * frm dlect.t", "PARSE_SYNTAX_ERROR", "42601", "(line 1, pos"),
        ("selec 1", "PARSE_SYNTAX_ERROR", "42601", ""),
        ("select * from nope", "TABLE_OR_VIEW_NOT_FOUND", "42P01", "`nope`"),
        ("select zz from dlect.t", "UNRESOLVED_COLUMN.WITH_SUGGESTION", "42703", "`zz`"),
        ("select a from (select 1 a) x, (select 2 a) y", "AMBIGUOUS_REFERENCE", "42704", ""),
        ("select cast('abc' as int)", "CAST_INVALID_INPUT", "22018", "try_cast"),
        ("select cast(2147483648 as int)", "CAST_OVERFLOW", "22003", ""),
        ("select 2147483647 + 1", "ARITHMETIC_OVERFLOW", "22003", "try_add"),
        ("select 1/0", "DIVIDE_BY_ZERO", "22012", "try_divide"),
        ("select 1 % 0", "DIVIDE_BY_ZERO", "22012", ""),
        ("select not_a_function(1)", "UNRESOLVED_ROUTINE", "42883", "`not_a_function`"),
        ("select id, max(amt) from dlect.t", "MISSING_AGGREGATION", "42803", ""),
        ("select 1 union select 1, 2", "NUM_COLUMNS_MISMATCH", "42826", ""),
        ("select raise_error('boom')", "boom", "", ""),
    ]
    sql(admin, "create or replace table dlect.t (id int, name string, amt double, ts timestamp)")
    for statement, error_class, state in (("select * from warehouse.nope_schema.t", "SCHEMA_NOT_FOUND", "42704"), ("select * from nocatalog.main.t", "CATALOG_NOT_FOUND", "42P08")):
        status, text = sql(admin, statement)  # a person with table access limits is refused before the engine can tell a missing name from one they may not see
        check(f"error: {statement[:48]} -> [{error_class}] {state}", status == 400 and f"[{error_class}]" in text and f"SQLSTATE: {state}" in text, f"{status} {str(text)[:150]}")
    for statement, error_class, state, extra in cases:
        status, text = sql(editor, statement)
        ok = status == 400 and error_class in text and (not state or f"SQLSTATE: {state}" in text) and extra in text
        check(f"error: {statement[:48]} -> [{error_class}] {state}", ok, f"{status} {str(text)[:150]}")
    status, text = sql(editor, "select * from dlect_secret.hidden")
    check("a table the person may not read is a table access refusal (403), as before", status == 403 and "Blocked by table access" in text, f"{status} {str(text)[:100]}")
    status, text = sql(editor, "select * frm dlect_secret.hidden")
    check("a typo in a statement about a table the person may not read is a syntax error, not a refusal", status == 400 and "PARSE_SYNTAX_ERROR" in text, f"{status} {str(text)[:100]}")
    status, text = sql(admin, "select \"abc\", \"it's\"")
    check("a double quoted word that is no column is a string, as in Databricks", status == 200 and text == [["abc", "it's"]], f"{status} {text}")
    status, text = sql(admin, "select \"id\" from (select 5 as id)")
    check("a double quoted word that is a column stays the column", status == 200 and text == [[5]], f"{status} {text}")
    r = client.post("/api/sql/execute", headers=admin, json={"statement": "select date_add(date'2026-10-17', 1), nvl(null, 1), current_user(), year(date'2026-10-17')"})
    names = [c["name"] for c in r.json()["columns"]]
    check("result columns of translated expressions are named as Databricks names them", names[1:3] == ["nvl(NULL, 1)", "current_user()"] and names[0].startswith("date_add("), str(names))


def time_travel(admin: dict[str, str]) -> None:
    from app.lake import sqlrewrite

    check("t@v3 is VERSION AS OF 3", sqlrewrite.expand_at_syntax("select * from main.t@v3") == "select * from main.t VERSION AS OF 3")
    check("t@yyyyMMddHHmmssSSS is TIMESTAMP AS OF in UTC", sqlrewrite.expand_at_syntax("select * from s.t@20190101123456789") == "select * from s.t TIMESTAMP AS OF '2019-01-01 12:34:56.789'")
    check("strings and comments keep their @", sqlrewrite.expand_at_syntax("select 'a@v1', 'b@20190101123456789' -- c@v2") == "select 'a@v1', 'b@20190101123456789' -- c@v2")
    for statement in ("create schema if not exists tt", "drop table if exists tt.d",
                      "create table tt.d using delta as select id, nvl(null, 'x') as s from range(3)"):
        status, rows = sql(admin, statement)
        check(f"time travel setup: {statement[:60]}", status == 200, str(rows))
    time.sleep(0.05)
    status, rows = sql(admin, "insert into tt.d select id + 10, 'y' from range(2)")
    check("time travel setup: a second version", status == 200, str(rows))
    status, history = sql(admin, "describe history tt.d")
    stamps = {row[0]: row[1] for row in history} if status == 200 else {}
    check("DESCRIBE HISTORY lists both versions", set(stamps) == {0, 1}, str(history)[:100])

    def count(statement: str) -> Any:
        status, rows = sql(admin, statement)
        return rows[0][0] if status == 200 else f"{status} {rows}"

    check("VERSION AS OF 0", count("select count(*) from tt.d version as of 0") == 3)
    check("t@v0 and t@v1", count("select count(*) from tt.d@v0") == 3 and count("select count(*) from tt.d@v1") == 5)
    check("joined with an alias: tt.d@v0 as old", count("select count(*) from tt.d@v0 as old join tt.d@v1 as new on old.id = new.id") == 3)
    at_v0 = stamps[0][:4] + stamps[0][5:7] + stamps[0][8:10] + stamps[0][11:13] + stamps[0][14:16] + stamps[0][17:19] + stamps[0][20:23]  # 2026-10-17T17:13:26.954+00:00 as yyyyMMddHHmmssSSS
    check("t@yyyyMMddHHmmssSSS at the first commit is version 0", count(f"select count(*) from tt.d@{at_v0}") == 3, at_v0)
    check("t@yyyyMMddHHmmssSSS after the last commit is the latest version", count("select count(*) from tt.d@" + time.strftime("%Y%m%d%H%M%S", time.gmtime(time.time() + 60)) + "000") == 5)
    check("TIMESTAMP AS OF 'literal' (UTC) after the last commit", count("select count(*) from tt.d timestamp as of '" + time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 60)) + "'") == 5)
    status, text = sql(admin, "select count(*) from tt.d@20190101000000000")
    check("t@timestamp before the table existed says so", status == 400 and "did not exist" in text, f"{status} {text}")
    status, text = sql(admin, "select count(*) from tt.d@v9")
    check("t@v9 names the versions that exist", status == 400 and "0 to 1" in text, f"{status} {text}")
    status, text = sql(admin, "select count(*) from main.not_delta@v1")
    check("a name that is not a Delta table cannot be read AS OF", status == 400, f"{status} {text}")


def strings(admin: dict[str, str]) -> None:
    hostile = ["x\\", "x\\' or 1=1 --", "a\\b", "C:\\dir\\", "'; drop table t; --", "\\'\\'", "it's", "tab\t", "\\n", "%\\_", "\"q\""]
    engine = get_engine("duckdb")
    bad = []
    for value in hostile:
        literal = quote_string(value, "duckdb")
        got = engine.execute(f"select {literal} as v, nvl(null, {literal}) as w").rows[0]
        if got != [value, value]:
            bad.append(repr(value))
    check("strings: quote_string(value) is that value on the DuckDB engine, translated or not", not bad, ", ".join(bad))
    # text that doubles only the quote (a builder that does not know the Databricks reading) must stay one string: no translation, the same text DuckDB always read
    for builder_text, want in (("select 'x\\'' or 1=1 --'", "x\\' or 1=1 --"), ("select 'x\\'", "x\\")):
        status, rows = sql(admin, builder_text)
        check(f"strings: {builder_text!r} is one string", status == 200 and rows == [[want]], f"{status} {rows}")
    check("strings: the Databricks reading is used only when both readings agree", not dbsql.databricks_reading("select 'x\\' or 1=1 --'") and dbsql.databricks_reading("select 'a\\\\d+'"))
    status, rows = sql(admin, "select 'it\\'s', 'a\\nb', 'back\\\\slash', r'raw\\n', length('a\\tb'), 'it''s'")
    check("strings: Databricks escapes (\\' \\n \\\\ and r'...') read as Databricks reads them", status == 200 and rows == [["it's", "a\nb", "back\\slash", "raw\\n", 3, "it's"]], f"{status} {rows}")
    status, rows = sql(admin, "select regexp_extract('100-200', '(\\\\d+)-(\\\\d+)', 2), 'a_b' like 'a\\\\_b', 'axb' like 'a\\\\_b'")
    check("strings: a regular expression and a LIKE pattern with \\\\ work as in Databricks", status == 200 and rows == [["200", True, False]], f"{status} {rows}")
    script_split = dbsql.engine_statements("select 'x\\'")
    check("strings: engine statements of DuckDB text with a trailing backslash do not raise", script_split == "select 'x\\'", script_split)
    status, rows = sql(admin, "select 'a;b' as s; select ';' as t")
    check("strings: a semicolon in a string does not split a script", status == 200 and rows == [[";"]], f"{status} {rows}")


def native(admin: dict[str, str]) -> None:
    for statement, want in (("select [1, 2, 3]", [[[1, 2, 3]]]), ("select {'a': 1, 'b': 2}.b", [[2]]), ("from range(3) select count(*)", [[3]]), ("select list_value(1, 2)", [[[1, 2]]]),
                            ("select unnest([1, 2]) as u order by u", [[1], [2]]), ("select * exclude (a) from (select 1 a, 2 b)", [[2]]), ("select 'a' || 'b'", [["ab"]]),
                            ("select x::int from (select '1' x)", [[1]]), ("select map {'a': 1}", [[{"a": 1}]]), ("select list_transform([1, 2], x -> x + 1)", [[[2, 3]]]),
                            ("select date_diff('day', date '2020-01-01', date '2020-01-05')", [[4]])):
        status, rows = sql(admin, statement)
        check(f"native DuckDB: {statement}", status == 200 and same(rows, want), f"{status} {rows}")
    translated = dbsql.translate("select a from t where b = 1", dbsql.Context("x"))
    check("a statement with nothing to translate keeps its meaning (written out as DuckDB SQL)", translated.lower() == "select a from t where b = 1", translated)
    check("a statement DuckDB's parser rejects is passed on (DuckDB reports it)", dbsql.translate("select * frm t", dbsql.Context("x")) == "select * frm t")


def main() -> int:
    settings_store.update_token_policy({"allow_admin_scopes": True})
    limits.save({"enabled": False})  # about 600 requests in a minute
    admin = person("admin@example.com", "Admin")
    editor = person("editor@example.com", "Editor")
    corpus(admin)
    identity(admin, editor)
    commands(admin, editor)
    errors(admin, editor)
    time_travel(admin)
    strings(admin)
    native(admin)
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
