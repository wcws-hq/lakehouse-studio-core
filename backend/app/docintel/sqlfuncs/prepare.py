# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What the engines that cannot host the functions (PostgreSQL, Spark, chDB, Unity Catalog OSS) do with a statement that calls them.

Only the DuckDB engine registers the document functions: a function that runs once per row, calls a model and returns JSON needs a UDF in the engine's process, and these engines have
none. `GovernedEngine.execute` calls `for_engine` for them, which

* leaves a statement that does not call a document function untouched (the common case costs one regular expression),
* computes a call whose arguments are all constants, innermost first, before the statement is sent (`SELECT ai_classify('some text', '{...}')`, or `ai_decide(ai_extract(...), ...)`
  over constants), and puts the JSON text in its place as a string literal. The computation is the one DuckDB would make: same permissions, quotas and caches. Under EXPLAIN
  (without ANALYZE) nothing is computed: each call becomes NULL, so a plan never calls a model.
* refuses a call that depends on a column, with a message that says what to do. The error is raised before anything reaches the engine.

The literal replaces exactly the call's characters (token offsets), so the rest of the statement is not reformatted.
"""
import re
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.tokens import TokenType

from app.docintel.sqlfuncs import catalog
from app.engines.base import EngineError, quote_string

_SCALAR = frozenset(f.name for f in catalog.FUNCTIONS if not f.table)
_MENTIONS = re.compile(r"\bai_(?:" + "|".join(sorted((n[3:] for n in _SCALAR), key=len, reverse=True)) + r")[\"`]?\s*\(", re.I)  # the name may be a quoted identifier
_TABLE_NAMES = sorted((f.name for f in catalog.FUNCTIONS if f.table), key=len, reverse=True)
_TABLE_FUNCTIONS = re.compile(r"\b(" + "|".join(_TABLE_NAMES or ["(?!)"]) + r")[\"`]?\s*\(", re.I)
_ANALYZE = re.compile(r"\s*analy[sz]e\b", re.I)
_DIALECT = {"postgres": "postgres", "spark": "spark", "chdb": "clickhouse", "duckdb": "duckdb"}
_NAME_TOKENS = (TokenType.VAR, TokenType.IDENTIFIER)


def dialect_of(engine: str) -> str | None:
    return _DIALECT.get(engine.split(":", 1)[0])


def _constant(node: exp.Expression) -> bool:
    if isinstance(node, (exp.Literal, exp.Null, exp.Boolean)):
        return True
    if isinstance(node, (exp.Paren, exp.Neg, exp.Cast, exp.TryCast)):
        return _constant(node.this)
    return False


def _value(node: exp.Expression) -> Any:
    if isinstance(node, exp.Null):
        return None
    if isinstance(node, exp.Boolean):
        return str(node.this).lower()
    if isinstance(node, exp.Literal):
        return node.this
    if isinstance(node, exp.Neg):
        return f"-{_value(node.this)}"
    return _value(node.this)  # Paren, Cast: the value of what they wrap


def scan(sql: str, dialect: str | None) -> tuple[list[Any], list[tuple[int, int]]]:
    """The tokens of `sql`, and the character ranges of its EXPLAIN statements that only plan (not EXPLAIN ANALYZE, which runs the query). sqlglot reads the rest of a
    command statement (EXPLAIN, CALL, PREPARE, ...) as one string token, so the keyword is blanked out and the statement is tokenized again."""
    tokens = sqlglot.tokenize(sql, read=dialect)
    plans: list[tuple[int, int]] = []
    blanked = sql
    for i, t in enumerate(tokens):
        if t.token_type != TokenType.COMMAND:
            continue
        blanked = blanked[:t.start] + " " * (t.end - t.start + 1) + blanked[t.end + 1:]
        rest = tokens[i + 1] if i + 1 < len(tokens) and tokens[i + 1].token_type == TokenType.STRING else None
        if t.text.lower() == "explain" and not (rest is not None and _ANALYZE.match(rest.text)):
            plans.append((t.start, next((u.start for u in tokens[i + 1:] if u.token_type == TokenType.SEMICOLON), len(sql))))
    return (sqlglot.tokenize(blanked, read=dialect) if blanked != sql else tokens), plans


def _calls(sql: str, dialect: str | None) -> list[tuple[str, int, int, int, int, bool]]:
    """(name, start of the name, end of the closing parenthesis, start and end of the argument text, whether it is in an EXPLAIN that only plans) of every call of a document
    function, in order of appearance."""
    tokens, plans = scan(sql, dialect)
    found = []
    for i, t in enumerate(tokens):
        if t.token_type not in _NAME_TOKENS or t.text.lower() not in _SCALAR or i + 1 >= len(tokens) or tokens[i + 1].token_type != TokenType.L_PAREN:
            continue
        depth = 0
        for u in tokens[i + 1:]:
            if u.token_type == TokenType.L_PAREN:
                depth += 1
            elif u.token_type == TokenType.R_PAREN:
                depth -= 1
                if depth == 0:
                    found.append((t.text.lower(), t.start, u.end + 1, tokens[i + 1].end + 1, u.start, any(a <= t.start < b for a, b in plans)))
                    break
    return found


def _refusal(name: str, why: str) -> EngineError:
    return EngineError(f"{name}() {why}")


def _fold(name: str, args_text: str, dialect: str | None, engine: str) -> str | None:
    """The JSON (or text) a call with constant arguments returns; None when the call returns NULL."""
    fn = catalog.BY_NAME[name]
    try:
        select = sqlglot.parse_one(f"SELECT {args_text}" if args_text.strip() else "SELECT", read=dialect)
        args = select.expressions if isinstance(select, exp.Select) else []
    except SqlglotError:
        hint = " Named arguments (name => value) work on the DuckDB engine; on this engine pass the arguments by position." if "=>" in args_text else ""
        raise _refusal(name, f"could not be read.{hint}") from None
    required = sum(1 for p in fn.params if not p.optional)
    if not required <= len(args) <= len(fn.params):
        raise _refusal(name, f"takes {required} to {len(fn.params)} arguments.")
    if not all(_constant(a) for a in args):
        raise _refusal(name, f"depends on a column or an expression. The {engine} engine cannot call it once per row. Run the statement on the DuckDB engine, or copy the document paths "
                             "into a DuckDB table first. A call with constant arguments, for example ai_classify('some text', '{...}'), is computed before the statement is sent and works on every engine.")
    from app.docintel.sqlfuncs.batch import Executor
    from app.engines import statement as stmt

    values = [_value(a) for a in args] + [None] * (len(fn.params) - len(args))
    return Executor(stmt.current() or stmt.Statement()).run(name, [[v] for v in values])[0]


def for_engine(statement: str, engine: Any) -> str:
    """`statement` as `engine` can run it. Engines that host the functions return it unchanged."""
    if getattr(engine, "hosts_sql_functions", False):
        return statement
    name = getattr(engine, "name", "this")
    table = _TABLE_FUNCTIONS.search(statement)
    if table:
        raise _refusal(table.group(1).lower(), f"is a table function: it returns rows, so it runs on the DuckDB engine only. Run the statement on DuckDB (the {name} engine cannot call it).")
    if not _MENTIONS.search(statement):
        return statement
    dialect = dialect_of(name)
    try:
        for _ in range(64):  # innermost calls first: a call whose argument holds another call is folded after it
            calls = _calls(statement, dialect)
            if not calls:
                return statement
            inner = [c for c in calls if not any(o is not c and c[3] <= o[1] and o[2] <= c[4] for o in calls)]
            fn_name, start, end, a0, a1, plan_only = inner[0]
            if plan_only:  # a plan never calls a model: the call is shown as NULL
                text = "NULL"
            else:
                value = _fold(fn_name, statement[a0:a1], dialect, name)
                text = "NULL" if value is None else quote_string(value, name)
            statement = statement[:start] + text + statement[end:]
    except SqlglotError:
        return statement  # not parseable by sqlglot: the engine reports its own error
    raise EngineError("A statement can nest at most 64 document function calls")
