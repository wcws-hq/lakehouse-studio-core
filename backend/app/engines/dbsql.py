# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Databricks SQL on the DuckDB engine.

A person writes the SQL editor's statements as they would for a Databricks SQL warehouse; DuckDB is not Spark SQL. `translate` turns one script of Databricks SQL
into the DuckDB SQL that gives the Databricks answer, before governance parses it (so policies and grants see exactly what runs):

* statements Databricks has and DuckDB does not (`SHOW CATALOGS`, `SHOW TABLES IN schema`, `SHOW SCHEMAS`, `SHOW COLUMNS`, `SHOW FUNCTIONS`, `USE CATALOG`, `USE SCHEMA`,
  `CREATE DATABASE`, `SET TIME ZONE`) become queries over `information_schema` (which governance filters to what the person may see) or the DuckDB statement;
* queries are parsed with sqlglot's Databricks dialect (backtick names, `\\` escapes in strings, `<=>`, `div`, `LATERAL VIEW`, `:` JSON paths, `*` `EXCEPT`) and written as DuckDB SQL;
* the functions in `dbsql_functions.py` get the Databricks result (`date_add`, `datediff`, `collect_list`, `regexp_replace`, ...) and the ANSI errors of a SQL warehouse are raised
  (`1/0` is a DIVIDE_BY_ZERO error, not `inf`).

Only what changes is rewritten: a statement DuckDB already reads the same way is passed on as the person typed it (so DuckDB specific syntax keeps working and error positions stay
right), and a statement this module cannot parse is left to DuckDB, which reports its own error. Double quotes name identifiers, as in DuckDB and ANSI SQL.
"""
import re

import sqlglot
from sqlglot import exp, tokens
from sqlglot.dialects.databricks import Databricks
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import ErrorLevel, SqlglotError

from app.engines import dbsql_errors
from app.engines import dbsql_functions as functions
from app.engines.dbsql_functions import Context, Unsupported


def _plain_vector_search() -> None:
    """sqlglot reads `vector_search(...)` in every dialect as BigQuery's VECTOR_SEARCH, which needs a base table and a query table, so the Databricks call
    `vector_search(index => ..., query_text => ...)` does not parse (and a statement that does not parse cannot be checked against table access). Here it is a plain function call."""
    for dialect in Dialect.classes.values():
        dialect.parser_class.FUNCTIONS.pop("VECTOR_SEARCH", None)


_plain_vector_search()

MAX_CHARS = 400_000  # a longer script (a bulk INSERT ... VALUES) is passed on as written: parsing it twice would cost more than it can gain
DIVIDE_BY_ZERO = "[DIVIDE_BY_ZERO] Division by zero. Use `try_divide` to tolerate divisor being 0 and return NULL instead. SQLSTATE: 22012"


class Dbsql(Databricks):
    """Databricks SQL as the editor reads it: double quotes name identifiers and a backslash or a second quote escapes a quote inside a string."""

    class Tokenizer(Databricks.Tokenizer):
        QUOTES = ["'"]
        IDENTIFIERS = ["`", '"']
        STRING_ESCAPES = ["\\", "'"]

    class Parser(Databricks.Parser):
        FUNCTIONS = {k: v for k, v in Databricks.Parser.FUNCTIONS.items() if k.lower() not in functions.REGISTRY}


class _Native(Dbsql):
    """The same dialect read the way DuckDB reads strings: only a second quote escapes a quote. This is how the translated SQL, and every statement the app builds, is read."""

    class Tokenizer(Dbsql.Tokenizer):
        STRING_ESCAPES = ["'"]


def split(script: str, native: bool = False) -> list[str]:
    """The statements of a script, split at the semicolons outside strings, quoted names and comments (comments between statements go to the one that follows). `native` reads
    strings the way DuckDB does (text that is already DuckDB SQL); a script a tokenizer cannot read raises `SqlglotError`."""
    toks = (_Native() if native else Dbsql()).tokenize(script)  # a tokenizer keeps state while it runs: one per call, as this runs in many request threads
    out: list[str] = []
    begin = 0
    for t in toks:
        if t.token_type == tokens.TokenType.SEMICOLON:
            out.append(script[begin:t.end + 1])
            begin = t.end + 1
    if script[begin:].strip():
        out.append(script[begin:])
    return [s for s in out if s.strip() and s.strip() != ";"]


def databricks_reading(script: str) -> bool:
    """Whether `script` may be read as Databricks SQL. A string is read two ways, DuckDB's (`'a\\'` is a string ending in a backslash) and Databricks' (`'a\\'` escapes the quote).
    Text the app builds around a value (a parameter, a name) is quoted for DuckDB's reading; if the two readings find the same strings and quotes the Databricks one is safe
    to use, and the translated SQL then holds each string correctly escaped. If they disagree, the text is not translated and DuckDB reads it as it always did, so a value
    can never end its own string early. A script that DuckDB's reading cannot tokenize but the Databricks one can (`'it\\'s'`) is Databricks SQL. DuckDB-only braces
    (`{'a': 1}`, `map {...}`) have no Databricks meaning and are left alone."""
    try:
        theirs = Dbsql().tokenize(script)
    except SqlglotError:
        return False
    if any(t.token_type == tokens.TokenType.L_BRACE for t in theirs):
        return False
    try:
        native = _Native().tokenize(script)
    except SqlglotError:
        return True
    return [(t.token_type, t.start, t.end) for t in theirs] == [(t.token_type, t.start, t.end) for t in native]


# ---------- statements Databricks has and DuckDB does not ----------

_NAME = r'(?:"(?:[^"]|"")+"|`[^`]+`|[\w$]+)'
_QUALIFIED = rf"{_NAME}(?:\s*\.\s*{_NAME})*"
_LIKE = r"(?:\s+(?:like\s+)?('(?:[^']|'')*'))?"
_END = r"\s*;?\s*$"
_F = re.I | re.S


def _parts(name: str) -> list[str]:
    out = []
    for m in re.finditer(rf'"((?:[^"]|"")+)"|`([^`]+)`|([\w$]+)', name):
        out.append((m.group(1) or "").replace('""', '"') or m.group(2) or m.group(3))
    return out


def _lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _ident(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _pattern(column: str, quoted: str | None) -> str:
    """The WHERE condition for `LIKE 'pat'` of the SHOW statements: `*` is any text, `|` separates alternatives, the rest is a case insensitive regular expression."""
    if quoted is None:
        return ""
    raw = quoted[1:-1].replace("''", "'").strip()
    alts = [a.replace("*", ".*") for a in raw.split("|")]
    return " AND (" + " OR ".join(f"regexp_full_match({column}, {_lit('(?i)' + a)})" for a in alts) + ")"


_SHOW_CATALOGS = re.compile(rf"^\s*show\s+catalogs{_LIKE}{_END}", _F)
_SHOW_SCHEMAS = re.compile(rf"^\s*show\s+(?:schemas|databases)(?:\s+(?:from|in)\s+({_NAME}))?{_LIKE}{_END}", _F)
_SHOW_TABLES = re.compile(rf"^\s*show\s+tables(?:\s+(?:from|in)\s+({_QUALIFIED}))?{_LIKE}{_END}", _F)
_SHOW_VIEWS = re.compile(rf"^\s*show\s+views(?:\s+(?:from|in)\s+({_QUALIFIED}))?{_LIKE}{_END}", _F)
_SHOW_COLUMNS = re.compile(rf"^\s*show\s+columns\s+(?:from|in)\s+({_QUALIFIED})(?:\s+(?:from|in)\s+({_QUALIFIED}))?{_END}", _F)
_SHOW_FUNCTIONS = re.compile(rf"^\s*show\s+(?:user\s+|system\s+|all\s+)?functions{_LIKE}{_END}", _F)
_USE = re.compile(rf"^\s*use\s+(catalog|schema|database)\s+({_QUALIFIED}){_END}", _F)
_CREATE_DB = re.compile(r"^(\s*create\s+(?:or\s+replace\s+)?)database(\b.*)$", _F)
_DROP_DB = re.compile(r"^(\s*drop\s+)database(\b.*)$", _F)
_SET_TZ = re.compile(rf"^\s*set\s+time\s+zone\s+(local|'(?:[^']|'')*'|[\w/+:-]+){_END}", _F)
_SET_TZ_KEY = re.compile(rf"^\s*set\s+(?:spark\.sql\.session\.)?timezone\s*=\s*('(?:[^']|'')*'|[\w/+:-]+){_END}", _F)


def _scope(qualified: str | None, level: str) -> tuple[str, str]:
    """(catalog SQL, schema SQL) of an optional `[catalog.]schema` name: the current ones when it is absent."""
    parts = _parts(qualified) if qualified else []
    if level == "schema" and len(parts) == 2:
        return _lit(parts[0]), _lit(parts[1])
    if level == "schema" and len(parts) == 1:
        return "current_database()", _lit(parts[0])
    return "current_database()", "current_schema()"


def command(text: str) -> str | None:
    """The DuckDB statement for a Databricks command, or None when `text` is not one."""
    head = text.lstrip()[:12].lower()
    if head.startswith("show"):
        if m := _SHOW_CATALOGS.match(text):
            return ("SELECT catalog FROM (SELECT DISTINCT catalog_name AS catalog FROM information_schema.schemata WHERE catalog_name <> 'temp' "  # `system` only where system.access or system.lakeflow is listed
                    "AND NOT (catalog_name = 'system' AND schema_name NOT IN ('access', 'lakeflow'))) "
                    f"WHERE true{_pattern('catalog', m.group(1))} ORDER BY catalog")
        if m := _SHOW_SCHEMAS.match(text):
            catalog = _lit(_parts(m.group(1))[0]) if m.group(1) else "current_database()"
            return (f"SELECT schema_name AS databaseName FROM information_schema.schemata WHERE catalog_name = {catalog} AND schema_name <> 'pg_catalog'"
                    f"{_pattern('schema_name', m.group(2))} ORDER BY schema_name")
        if m := _SHOW_TABLES.match(text):
            catalog, schema = _scope(m.group(1), "schema")
            return (f"SELECT table_schema AS database, table_name AS tableName, false AS isTemporary FROM information_schema.tables WHERE table_catalog = {catalog} "
                    f"AND table_schema = {schema}{_pattern('table_name', m.group(2))} ORDER BY table_name")
        if m := _SHOW_VIEWS.match(text):
            catalog, schema = _scope(m.group(1), "schema")
            return (f"SELECT table_schema AS namespace, table_name AS viewName, false AS isTemporary, false AS isMaterialized FROM information_schema.views "
                    f"WHERE table_catalog = {catalog} AND table_schema = {schema}{_pattern('table_name', m.group(2))} ORDER BY table_name")
        if m := _SHOW_COLUMNS.match(text):
            table = _parts(m.group(1))
            catalog, schema = _scope(m.group(2), "schema") if m.group(2) else (
                (_lit(table[-3]) if len(table) == 3 else "current_database()"), (_lit(table[-2]) if len(table) >= 2 else "current_schema()"))
            return (f"SELECT column_name AS col_name FROM information_schema.columns WHERE table_catalog = {catalog} AND table_schema = {schema} "
                    f"AND table_name = {_lit(table[-1])} ORDER BY ordinal_position")
        if m := _SHOW_FUNCTIONS.match(text):
            names = ", ".join(f"({_lit(n)})" for n in sorted(functions.REGISTRY))
            return (f"SELECT function FROM (SELECT DISTINCT lower(function_name) AS function FROM duckdb_functions() WHERE NOT internal "
                    f"UNION SELECT col0 FROM (VALUES {names})) WHERE true{_pattern('function', m.group(1))} ORDER BY function")
        return None
    if head.startswith("explain"):
        if m := _EXPLAIN.match(text):  # EXPLAIN EXTENDED | CODEGEN | COST | FORMATTED: DuckDB has one plan
            return text[:m.end(1)] + text[m.end():]
        return None
    if head.startswith("use"):
        if m := _USE.match(text):
            return "USE " + ".".join(_ident(p) for p in _parts(m.group(2)))
        return None
    if head.startswith(("create", "drop")):
        for rx in (_CREATE_DB, _DROP_DB):
            if m := rx.match(text):
                return f"{m.group(1)}SCHEMA{m.group(2)}"
        return None
    if head.startswith("set"):
        m = _SET_TZ.match(text) or _SET_TZ_KEY.match(text)
        if m:
            zone = m.group(1)
            if zone.lower() == "local":
                zone = "'UTC'"
            elif not zone.startswith("'"):
                zone = _lit(zone)
            return f"SET TimeZone = {zone}"
    return None


# ---------- queries ----------

_LIKE_ESCAPES = re.compile(r"\\")
_ANSI_DIVIDE = (exp.Div, exp.IntDiv, exp.Mod)


def _nonzero_literal(e: exp.Expression) -> bool:
    return isinstance(e, exp.Literal) and not e.is_string and float(e.name) != 0


def _is_guard(e: exp.Expression) -> bool:
    """The divisor `(CASE WHEN b = 0 THEN ERROR('[DIVIDE_BY_ZERO] ...') ELSE b END)` an earlier pass wrote."""
    case = e.this if isinstance(e, exp.Paren) else e
    if not isinstance(case, exp.Case) or not case.args.get("ifs"):
        return False
    then = case.args["ifs"][0].args.get("true")
    return isinstance(then, exp.Anonymous) and then.name.lower() == "error" and "[DIVIDE_BY_ZERO]" in then.sql()


def _guard_divisor(node: exp.Expression) -> exp.Expression:
    """`a / b`, `a div b` and `a % b` fail with DIVIDE_BY_ZERO when b is 0 (a SQL warehouse runs in ANSI mode); DuckDB answers infinity or NULL. `div` is a BIGINT."""
    divisor = node.expression
    if not (_nonzero_literal(divisor) or isinstance(divisor, exp.Interval) or _is_guard(divisor)):
        guarded = exp.Case(ifs=[exp.If(this=exp.EQ(this=divisor.copy(), expression=exp.Literal.number(0)),
                                       true=exp.Anonymous(this="error", expressions=[exp.Literal.string(DIVIDE_BY_ZERO)]))], default=divisor.copy())
        node.set("expression", exp.Paren(this=guarded))
    return exp.Cast(this=exp.Paren(this=node), to=exp.DataType.build("BIGINT")) if isinstance(node, exp.IntDiv) else node


def _like_escape(node: exp.Expression) -> exp.Expression:
    """LIKE has `\\` as its escape character in Databricks; DuckDB has none unless told."""
    pattern = node.expression
    if isinstance(pattern, exp.Escape):
        return node
    if isinstance(pattern, exp.Literal) and pattern.is_string and "\\" not in pattern.name:
        return node
    return type(node)(this=node.this, expression=exp.Escape(this=pattern, expression=exp.Literal.string("\\")))


def _generators(select: exp.Select) -> exp.Select:
    """`SELECT explode(x)` names its column `col`; `posexplode(x)` gives `pos` and `col`; `json_tuple(j, 'a', 'b')` gives `c0`, `c1`. An empty or NULL array gives no row, except
    for the `_outer` forms, which give one row of NULL."""
    out: list[exp.Expression] = []
    for item in select.expressions:
        inner = item.this if isinstance(item, exp.Alias) else item
        alias = item.alias if isinstance(item, exp.Alias) else None
        name = inner.name.lower() if isinstance(inner, exp.Anonymous) else None
        if isinstance(inner, exp.Posexplode):
            arr = inner.this
            out.append(exp.alias_(exp.Sub(this=exp.Anonymous(this="generate_subscripts", expressions=[arr.copy(), exp.Literal.number(1)]), expression=exp.Literal.number(1)), "pos"))
            out.append(exp.alias_(exp.Unnest(expressions=[arr.copy()]), "col"))
        elif isinstance(inner, exp.Explode) and not alias:
            outer = type(inner).__name__.lower().endswith("outer")
            arr = functions.tpl("CASE WHEN _a0 IS NULL OR len(_a0) = 0 THEN [NULL] ELSE _a0 END", inner.this) if outer else inner.this
            out.append(exp.alias_(exp.Unnest(expressions=[arr]), "col"))
        elif name == "json_tuple":
            args = inner.expressions
            out.extend(exp.alias_(exp.Anonymous(this="json_extract_string", expressions=[args[0].copy(), exp.Literal.string("$." + (functions.text(k) or ""))]), f"c{i}")
                       for i, k in enumerate(args[1:]))
        else:
            out.append(item)
    if out != list(select.expressions):
        select.set("expressions", out)
    return select


def _ordering(select: exp.Select) -> exp.Select:
    """`CLUSTER BY a` and `SORT BY b` order the result; `DISTRIBUTE BY` only moves rows between partitions, which a single engine does not have. DuckDB has none of the three."""
    for key in ("cluster", "sort"):
        clause = select.args.get(key)
        if clause is not None:
            select.set(key, None)
            if select.args.get("order") is None:
                select.set("order", exp.Order(expressions=[e if isinstance(e, exp.Ordered) else exp.Ordered(this=e) for e in clause.expressions]))
    select.set("distribute", None)
    return select


def _extract(node: exp.Extract) -> exp.Expression:
    """DAYOFWEEK counts 1 (Sunday) to 7 in Databricks and 0 (Sunday) to 6 in DuckDB; DAYOFWEEK_ISO is DuckDB's ISODOW."""
    field = node.this.name.upper() if isinstance(node.this, (exp.Var, exp.Identifier, exp.Column)) else ""
    if field in ("DOW", "DAYOFWEEK"):
        return functions.tpl("(isodow(_a0) % 7 + 1)", node.expression)
    if field in ("DOW_ISO", "DAYOFWEEK_ISO"):
        return functions.call("isodow", node.expression)
    return node


def _bracket(node: exp.Bracket) -> exp.Expression:
    """`arr[i]` counts from 0 in Databricks and `m['key']` reads a map; DuckDB lists count from 1. Written as list_extract, which a second pass leaves alone."""
    if len(node.expressions) != 1:
        return node
    index = node.expressions[0]
    if isinstance(index, exp.Slice) or (isinstance(index, exp.Literal) and index.is_string):
        return node
    n = functions.num(index)
    return functions.call("list_extract", node.this, exp.Literal.number(n + 1) if n is not None else exp.Paren(this=exp.Add(this=index, expression=exp.Literal.number(1))))


def _table_argument(call: exp.Anonymous) -> None:
    """`ai_forecast(TABLE(name), ...)` and `ai_forecast(TABLE(SELECT ...), ...)` (Databricks) read as `ai_forecast((SELECT * FROM name), ...)`: a subquery is a place where table access
    and data policies already look, so the rows the function reads are the rows the person may read."""
    first = call.expressions[0] if call.expressions else None
    if not (isinstance(first, exp.Anonymous) and first.name.lower() == "table" and len(first.expressions) == 1):
        return
    arg = first.expressions[0]
    if isinstance(arg, exp.Column) and isinstance(arg.this, exp.Identifier):
        source: exp.Expression = exp.select("*").from_(exp.Table(this=arg.this, db=arg.args.get("table"), catalog=arg.args.get("db")))
    elif isinstance(arg, (exp.Select, exp.SetOperation, exp.Subquery)):
        source = arg.this if isinstance(arg, exp.Subquery) else arg
    else:
        return
    first.replace(exp.Subquery(this=source))


def _range_table(node: exp.Table) -> exp.Expression:
    """`FROM range(n)` has the column `id` in Databricks and `range` in DuckDB."""
    src = node.this
    if not (isinstance(src, exp.Anonymous) and src.name.lower() == "range" and 1 <= len(src.expressions) <= 3):
        return node
    alias = node.args.get("alias")
    if alias is None:
        node.set("alias", exp.TableAlias(this=exp.to_identifier("range"), columns=[exp.to_identifier("id")]))
    elif isinstance(alias, exp.TableAlias) and not alias.columns:
        alias.set("columns", [exp.to_identifier("id")])
    return node


def _typed(node: exp.Expression, ctx: Context) -> exp.Expression | None:
    """Functions sqlglot parses into its own nodes (they have a special syntax, so the call parser cannot be bypassed): the same handlers, fed from the node's parts."""
    if isinstance(node, exp.Substring):
        args = [node.this, node.args["start"]] + ([node.args["length"]] if node.args.get("length") is not None else [])
        return functions.REGISTRY["substring"](ctx, args)
    if isinstance(node, exp.Overlay):
        return functions.REGISTRY["overlay"](ctx, [node.this, node.args["expression"], node.args["from_"]] + ([node.args["for_"]] if node.args.get("for_") is not None else []))
    if isinstance(node, exp.DecodeCase):
        return functions.REGISTRY["decode"](ctx, list(node.expressions))
    if isinstance(node, exp.Initcap):
        return functions.REGISTRY["initcap"](ctx, [node.this])
    if isinstance(node, exp.Quantile):
        return functions.REGISTRY["percentile"](ctx, [node.this, node.args["quantile"]])
    if isinstance(node, exp.Transform):
        node.set("expression", functions.zero_based(node.expression))
        return node
    if isinstance(node, exp.Any) and not isinstance(node.parent, (exp.Binary, exp.Predicate)):
        return functions.call("bool_or", node.this)  # any(x) is the aggregate, `x = ANY (subquery)` the comparison
    return None


def _node(node: exp.Expression, ctx: Context) -> exp.Expression:
    if isinstance(node, exp.Anonymous):
        handler = functions.REGISTRY.get(node.name.lower())
        if handler is not None:
            return handler(ctx, list(node.expressions)) or node
        return node
    if isinstance(node, _ANSI_DIVIDE):
        return _guard_divisor(node)
    if isinstance(node, (exp.Like, exp.ILike)):
        return _like_escape(node)
    if isinstance(node, exp.JSONExtract) and node.args.get("variant_extract"):
        return exp.JSONExtractScalar(this=node.this, expression=node.expression)  # `col:a.b` is text, not JSON with its quotes
    if isinstance(node, exp.Extract):
        return _extract(node)
    if isinstance(node, exp.Bracket):
        return _bracket(node)
    if isinstance(node, exp.Table):
        if isinstance(node.this, exp.Anonymous) and node.this.name.lower() == "ai_forecast":
            _table_argument(node.this)
        return _range_table(node)
    if isinstance(node, exp.WithinGroup) and isinstance(node.this, exp.Anonymous) and node.this.name.lower() == "string_agg":
        value, *rest = node.this.expressions
        return exp.GroupConcat(this=exp.Order(this=value, expressions=node.expression.expressions), separator=rest[0] if rest else None)  # string_agg(x, sep ORDER BY ...)
    if isinstance(node, exp.Select):
        return _ordering(_generators(node))
    return _typed(node, ctx) or node


_FUNCTION_NAME = re.compile(r"\b([A-Z][A-Z0-9_]*)\(")


def _column_name(item: exp.Expression) -> str:
    """The name Databricks gives a column that is an expression with no alias: the call as written with lower case function names (`date_add(d, 1)`, `(a + b)`)."""
    if isinstance(item, exp.Count) and isinstance(item.this, exp.Star):
        return "count(1)"
    name = _FUNCTION_NAME.sub(lambda m: m.group(1).lower() + "(", item.sql("databricks", unsupported_level=ErrorLevel.IGNORE))
    return f"({name})" if isinstance(item, exp.Binary) else name


def _unnamed(select: exp.Select) -> list[tuple[str, str] | None]:
    """For each item of a SELECT list that is a bare expression: (its DuckDB text, the name Databricks would give it), taken before the items are translated."""
    return [None if isinstance(e, (exp.Alias, exp.Column, exp.Star, exp.Literal)) else (e.sql("duckdb", unsupported_level=ErrorLevel.IGNORE), _column_name(e)) for e in select.expressions]


def _walk(node: exp.Expression, ctx: Context) -> exp.Expression:
    before = _unnamed(node) if isinstance(node, exp.Select) else None
    for key, child in list(node.args.items()):
        if isinstance(child, exp.Expression):
            new = _walk(child, ctx)
            if new is not child:
                node.set(key, new)
        elif isinstance(child, list):
            replaced = [_walk(c, ctx) if isinstance(c, exp.Expression) else c for c in child]
            if any(a is not b for a, b in zip(replaced, child)):
                node.set(key, replaced)
    if before:
        # an item the translation rewrote would be named after the DuckDB text it became; it keeps the name its Databricks text gives
        node.set("expressions", [exp.alias_(e, b[1], quoted=True) if b and e.sql("duckdb", unsupported_level=ErrorLevel.IGNORE) != b[0] else e
                                 for e, b in zip(node.expressions, before)])
    return _node(node, ctx)


_QUERIES = (exp.Select, exp.SetOperation, exp.Subquery, exp.Values, exp.With, exp.Insert, exp.Update, exp.Delete)


def _plain_create(stmt: exp.Expression) -> bool:
    """CREATE [OR REPLACE] [TEMPORARY] VIEW or TABLE ... AS query, with no Databricks table properties (USING, PARTITIONED BY, LOCATION, TBLPROPERTIES): Delta DDL is handled in lake/delta."""
    if not isinstance(stmt, exp.Create):
        return False
    props = stmt.args.get("properties")
    if props is not None and any(not isinstance(p, exp.TemporaryProperty) for p in props.expressions):
        return False
    return isinstance(stmt.expression, (exp.Select, exp.SetOperation, exp.Subquery, exp.With)) or (
        str(stmt.args.get("kind") or "").upper() == "TABLE" and stmt.expression is None and isinstance(stmt.this, exp.Schema))


def _create_as(text: str, ctx: Context) -> str:
    """`CREATE TABLE t USING DELTA AS SELECT ...` (and the other forms with Databricks table properties) are read by lake/delta_sql as written; only the query after AS is translated."""
    toks = Dbsql().tokenize(text)
    depth = 0
    for i, t in enumerate(toks[:-1]):
        if t.token_type == tokens.TokenType.L_PAREN:
            depth += 1
        elif t.token_type == tokens.TokenType.R_PAREN:
            depth -= 1
        elif depth == 0 and t.token_type == tokens.TokenType.ALIAS and toks[i + 1].token_type in (tokens.TokenType.SELECT, tokens.TokenType.WITH, tokens.TokenType.L_PAREN):
            return f"{text[:t.end + 1]} {_statement(text[toks[i + 1].start:], ctx)}"
    return text


def _statement(text: str, ctx: Context) -> str:
    try:
        tree = sqlglot.parse_one(text, read=Dbsql)
    except SqlglotError:
        return text  # DuckDB reports its own error
    if isinstance(tree, exp.Create) and not _plain_create(tree) and isinstance(tree.expression, (exp.Select, exp.SetOperation, exp.Subquery, exp.With)):
        return _create_as(text, ctx)
    if tree is None or not (isinstance(tree, _QUERIES) or _plain_create(tree)):
        return text
    return _walk(tree, ctx).sql("duckdb", unsupported_level=ErrorLevel.IGNORE)


def translate(script: str, ctx: Context) -> str:
    """`script` as DuckDB SQL with the Databricks result. Raises `Unsupported` (an EngineError) for a function or form this engine cannot run."""
    if len(script) > MAX_CHARS or not script.strip() or not databricks_reading(script):
        return script
    if "@" in script:  # Delta's shorthand t@v3 and t@yyyyMMddHHmmssSSS: spelled out here as VERSION AS OF and TIMESTAMP AS OF, as the table access check does
        from app.lake.sqlrewrite import expand_at_syntax  # local: the lake package imports the engines
        script = expand_at_syntax(script)
    try:
        parts = split(script)
    except SqlglotError:
        return script
    out: list[str] = []
    changed = False
    for part in parts:
        replaced = command(part)
        if replaced is None:
            replaced = _statement(part, ctx)
        changed = changed or replaced is not part
        out.append(replaced)
    return "; ".join(p.strip().rstrip(";") for p in out) if changed else script


_UNRESOLVED_WORD = re.compile(r'Binder Error: Referenced column "([^"]+)" (?:not found in FROM clause|was not found because the FROM clause is missing)')


def quoted_word_as_string(statement: str, error: str) -> str | None:
    """`statement` with the double-quoted word DuckDB reports as an unknown column read as a string, as Databricks reads it; None when the error is another one, the text
    is more than one statement (an earlier one may already have run) or the word is not a double-quoted name."""
    found = _UNRESOLVED_WORD.search(error)
    if found is None:
        return None
    try:
        trees = [t for t in sqlglot.parse(statement, read="duckdb") if t is not None]
    except SqlglotError:
        return None
    if len(trees) != 1:
        return None
    word = found.group(1)
    hits = [c for c in trees[0].find_all(exp.Column) if not c.table and c.name == word and isinstance(c.this, exp.Identifier) and c.this.args.get("quoted")]
    for column in hits:
        column.replace(exp.Literal.string(word))
    return trees[0].sql("duckdb", unsupported_level=ErrorLevel.IGNORE) if hits else None


_DESCRIBE = re.compile(rf"^\s*(?:describe|desc)\s+(?:table\s+)?(extended\s+|formatted\s+)?({_QUALIFIED}){_END}", _F)
_EXPLAIN = re.compile(r"^(\s*explain)\s+(?:extended|codegen|cost|formatted)\b", _F)


def engine_statement(statement: str) -> str:
    """Databricks statements that need DuckDB's own tables and so run after the Delta statements were handled (lake/delta_sql): DESCRIBE with the Databricks columns, the
    EXPLAIN modes, INSERT OVERWRITE on a table that is not Delta."""
    if m := _DESCRIBE.match(statement):
        parts = _parts(m.group(2))
        catalog = _lit(parts[-3]) if len(parts) == 3 else "current_database()"
        schema = _lit(parts[-2]) if len(parts) >= 2 else "current_schema()"
        table = ".".join(_ident(p) for p in parts)
        sql = (f"SELECT column_name AS col_name, {functions.spark_type_sql('column_type')} AS data_type, CAST(NULL AS VARCHAR) AS comment FROM (DESCRIBE {table})")
        if m.group(1):
            where = f"table_catalog = {catalog} AND table_schema = {schema} AND table_name = {_lit(parts[-1])}"
            sql += (" UNION ALL SELECT '', '', NULL UNION ALL SELECT '# Detailed Table Information', '', NULL"
                    f" UNION ALL SELECT 'Catalog', table_catalog, NULL FROM information_schema.tables WHERE {where}"
                    f" UNION ALL SELECT 'Database', table_schema, NULL FROM information_schema.tables WHERE {where}"
                    f" UNION ALL SELECT 'Table', table_name, NULL FROM information_schema.tables WHERE {where}"
                    f" UNION ALL SELECT 'Type', CASE table_type WHEN 'VIEW' THEN 'VIEW' ELSE 'MANAGED' END, NULL FROM information_schema.tables WHERE {where}")
        return sql
    return _insert_overwrite(statement) or statement


def engine_statements(script: str) -> str:
    """`engine_statement` for each statement of `script` (DuckDB SQL by now, so strings are read DuckDB's way); the script itself when none of them changes."""
    try:
        parts = split(script, native=True)
    except SqlglotError:
        return script  # DuckDB reports its own error
    done = [engine_statement(p) for p in parts]
    return "; ".join(d.strip().rstrip(";") for d in done) if any(d is not p for d, p in zip(done, parts)) else script


def _insert_overwrite(statement: str) -> str | None:
    """`INSERT OVERWRITE [TABLE] t query` replaces the rows of t: the query runs first (it may read t), then the table is emptied and filled, in one transaction."""
    if not re.match(r"^\s*insert\s+overwrite\b", statement, re.I):
        return None
    try:
        trees = [t for t in sqlglot.parse(statement, read="duckdb") if t is not None]
    except SqlglotError:
        return None
    if len(trees) != 1 or not isinstance(trees[0], exp.Insert) or not trees[0].args.get("overwrite") or trees[0].expression is None:
        return None
    insert = trees[0]
    target = insert.this.this if isinstance(insert.this, exp.Schema) else insert.this
    columns = insert.this.expressions if isinstance(insert.this, exp.Schema) else []
    staged = exp.Table(this=exp.to_identifier("__overwrite_source"))
    load = exp.Insert(this=exp.Schema(this=target.copy(), expressions=[c.copy() for c in columns]) if columns else target.copy(),
                      expression=exp.select("*").from_(staged.copy()))
    steps = [f"CREATE TEMP TABLE __overwrite_source AS {insert.expression.sql('duckdb', unsupported_level=ErrorLevel.IGNORE)}",
             exp.Delete(this=target.copy()).sql("duckdb"), load.sql("duckdb"), "DROP TABLE __overwrite_source"]
    return "BEGIN TRANSACTION; " + "; ".join(steps) + "; COMMIT"


def reshape_explain(columns: list[str], rows: list[list]) -> tuple[list[str], list[list]]:
    """Databricks returns the plan as one text column named `plan`; DuckDB returns (explain_key, explain_value) rows."""
    if columns == ["explain_key", "explain_value"]:
        return ["plan"], [["\n".join(str(r[1]) for r in rows)]]
    return columns, rows


def syntax_error(sql: str) -> str | None:
    """DuckDB's own verdict on the syntax of `sql` (a parse only, nothing runs and no table is read), as an error message in the Databricks shape; None when it parses."""
    import duckdb

    with duckdb.connect(":memory:") as c:
        try:
            c.extract_statements(sql)
        except duckdb.ParserException as e:
            return dbsql_errors.shape(str(e))
    return None


__all__ = ["Context", "Dbsql", "Unsupported", "command", "engine_statements", "quoted_word_as_string", "reshape_explain", "split", "syntax_error", "translate"]
