# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQL that runs code on the server needs the `code.execute` permission.

`sql.execute` lets a person run queries. Some engines can also run programs from a statement: Spark SQL starts any command with `SELECT TRANSFORM(...) USING 'cmd'`,
calls any static Java method with `reflect()` and `java_method()` (`System.load` loads a native library), loads jars and runs a class or Python body named in
`CREATE FUNCTION`; ClickHouse starts a command with `executable()`; DuckDB loads native extensions with `INSTALL` and `LOAD`. That is what a notebook cell or a job's
Python task does, so it needs the same permission, whatever the engine and whatever the workspace's table access mode (which decides what an engine may read, not what it may run).

`check` is called for every statement a person runs (`governance/engine_hook.py plan_statement`), after `fileguard`, so the text is known to be readable. PostgreSQL has no entry
here: it runs as a role without file or program privileges (`fileguard`), and no untrusted language is installed in it.
"""
from sqlglot import tokenize
from sqlglot.tokens import Token, TokenType

from app.auth import rbac
from app.governance.context import Identity
from app.governance.rewrite import DataPolicyDenied

PERMISSION = "code.execute"
_DIALECTS = {"duckdb": "duckdb", "uc": "duckdb", "spark": "spark", "chdb": "clickhouse"}  # engine name -> sqlglot dialect, as in fileguard
_TEXT = {TokenType.STRING, TokenType.NATIONAL_STRING, TokenType.RAW_STRING, TokenType.BYTE_STRING, TokenType.HEREDOC_STRING}
_SPARK_RESOURCES = {"JAR", "JARS", "FILE", "FILES", "ARCHIVE", "ARCHIVES"}
_SPARK_JVM_CALLS = {"REFLECT", "JAVA_METHOD", "TRY_REFLECT"}
_CLICKHOUSE_PROGRAMS = {"EXECUTABLE", "EXECUTABLE_POOL"}  # table functions and table engines
_FUNCTION_LANGUAGES = {"PYTHON", "JVM", "SCALA", "JAVA"}


def _statements(sql: str, dialect: str) -> list[list[Token]]:
    out: list[list[Token]] = [[]]
    for t in tokenize(sql, read=dialect):
        if t.token_type == TokenType.SEMICOLON:
            out.append([])
        else:
            out[-1].append(t)
    return [s for s in out if s]


def _spark(tokens: list[Token], words: list[str]) -> str | None:
    head = words[0].split()  # sqlglot reads `ADD JAR path` as one command token, "ADD JAR"
    if head[0] == "ADD" and (len(head) > 1 and head[1] in _SPARK_RESOURCES or len(words) > 1 and words[1] in _SPARK_RESOURCES):
        return "ADD JAR, FILE and ARCHIVE load code into the Spark session"
    creating_function = words[0] == "CREATE" and "FUNCTION" in words[:6]
    for i, word in enumerate(words):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if word == "USING" and nxt is not None and (nxt.token_type in _TEXT or words[i + 1] in _SPARK_RESOURCES):
            return "USING 'command' (script transformation) starts a program, and USING JAR loads code"
        if word in _SPARK_JVM_CALLS and nxt is not None and nxt.token_type == TokenType.L_PAREN:
            return f"{word.lower()}() calls any Java method on the server"
        if creating_function and word == "AS" and nxt is not None and nxt.token_type in _TEXT:
            return "CREATE FUNCTION ... AS 'class or Python body' runs code"
        if creating_function and word == "LANGUAGE" and nxt is not None and words[i + 1] in _FUNCTION_LANGUAGES:
            return "a function written in Python or Java runs code"
    return None


def _clickhouse(tokens: list[Token], words: list[str]) -> str | None:
    for i, word in enumerate(words):
        if word in _CLICKHOUSE_PROGRAMS and i + 1 < len(tokens) and tokens[i + 1].token_type == TokenType.L_PAREN:
            return f"{word.lower()}() starts a program"
    return None


def _duckdb(tokens: list[Token], words: list[str]) -> str | None:
    if words[0] in ("INSTALL", "LOAD"):
        return "INSTALL and LOAD bring native extensions into the engine"
    return None


_RULES = {"spark": _spark, "clickhouse": _clickhouse, "duckdb": _duckdb}


def refusal(sql: str, engine_name: str) -> str | None:
    """Why `sql` runs code on the server (what it does), or None when it does not. Engines this does not know are not checked."""
    dialect = _DIALECTS.get(engine_name)
    if dialect is None:
        return None
    rule = _RULES[dialect]
    for tokens in _statements(sql, dialect):
        found = rule(tokens, [t.text.upper() for t in tokens])
        if found:
            return found
    return None


def check(sql: str, engine_name: str, ident: Identity) -> None:
    """Raises DataPolicyDenied (403, audited) when `sql` runs code on the server and the person does not hold `code.execute`."""
    found = refusal(sql, engine_name)
    if found and not (ident.principal_id and rbac.has_permission(ident.principal_id, PERMISSION)):
        raise DataPolicyDenied(f"This statement runs code on the server ({found}), so it needs the {PERMISSION} permission. A workspace administrator can grant it.")
