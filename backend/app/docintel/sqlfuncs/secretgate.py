# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a statement may do with `secret(scope, key)`: the checks made on the text DuckDB is about to run (`GovernedEngine`, app/governance/engine_hook.py).

Databricks (docs.databricks.com/gcp/en/sql/language-manual/functions/secret and /gcp/en/security/secrets) takes the scope and the key as constant strings, looks the value up
inside the engine, hides it in query output, and refuses statements that would store it: a SQL write may use a secret only inside a cryptographic function. This module is the
statement half of that (the lookup is `secretfn.py`):

* The arguments must be two string literals. Anything else (a column, a concatenation, a parameter that was not bound) is refused with the Databricks error class
  `INVALID_SECRET_LOOKUP.SECRET_FUNCTION_SCOPE_NOT_CONSTANT` or `..._KEY_NOT_CONSTANT`.
* A statement that writes (INSERT, UPDATE, DELETE, MERGE, CREATE ... AS, COPY, ALTER, CALL, ...) may call `secret` only as an argument of `sha`, `sha1`, `sha2`, `sha256`, `sha512`,
  `md5` or `aes_encrypt`. Those calls are renamed `__secret_hashed`; every other call refuses at run time when the statement writes, which also catches a secret reached through a
  view. `CREATE VIEW` stores the text of the call, not a value, so it is not a write. Like Databricks, this is a best-effort guard against storing a secret by accident, not against
  code that transforms it.
* Only DuckDB can look a secret up inside the engine. On the other engines (PostgreSQL, Spark, chDB, Unity Catalog OSS) the only way would be to put the value into the statement
  text, where the engine may log it, so a call there is refused.
* The internal names (`__secret`, `__secret_hashed`) cannot be written in a statement.

`inspect` reports whether the statement writes; `writes_now` is what the run-time guard (`secretfn.py`) reads, through a context variable the DuckDB engine's caller copies.
"""
import contextvars
import re
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator

import sqlglot
from sqlglot.errors import SqlglotError
from sqlglot.tokens import TokenType

from app.docintel.sqlfuncs import prepare
from app.docintel.sqlfuncs.duckdb_udfs import HASHED_MACRO, SECRET
from app.engines.base import EngineError

INTERNAL_PREFIX = "__secret"
HASH_FUNCTIONS = frozenset({"sha", "sha1", "sha2", "sha256", "sha512", "md5", "aes_encrypt"})
SQLSTATE = "SQLSTATE: 22531"  # the Databricks SQLSTATE of INVALID_SECRET_LOOKUP

_MENTION = re.compile(r"secret", re.I)
# A superset of the statements that write, for text that never mentions `secret` (a view may call it): no tokenizing for the common statement.
_WRITE_WORDS = re.compile(r"\b(?:insert|update|delete|merge|create|copy|alter|drop|truncate|call|export|import|attach|detach|execute|prepare|pragma|load|install|checkpoint|vacuum|comment)\b", re.I)
_WRITE_KEYWORDS = frozenset({"insert", "update", "delete", "merge", "create", "copy", "alter", "drop", "truncate", "call", "export", "import", "attach", "detach", "execute",
                             "prepare", "pragma", "load", "install", "checkpoint", "vacuum", "comment"})
_VIEW_WORDS = frozenset({"or", "replace", "temp", "temporary", "global", "local", "recursive"})
_NAME_TOKENS = (TokenType.VAR, TokenType.IDENTIFIER)

_writes: contextvars.ContextVar[bool] = contextvars.ContextVar("secret_statement_writes", default=False)


@dataclass(frozen=True)
class Inspected:
    sql: str
    writes: bool


def writes_now() -> bool:
    """Whether the statement running in this context writes data (`inspect` said so)."""
    return _writes.get()


@contextmanager
def running(writes: bool) -> Iterator[None]:
    """The body runs a statement that writes or not. A statement the engine runs on behalf of one that writes (Delta statements are handed back as queries) writes too."""
    token = _writes.set(writes or _writes.get())
    try:
        yield
    finally:
        _writes.reset(token)


def message(code: str, text: str, sqlstate: str = SQLSTATE) -> str:
    """An error text in the Databricks shape: `[ERROR_CLASS] text SQLSTATE: xxxxx`."""
    return f"[{code}] {text} {sqlstate}"


def not_constant(which: str) -> str:
    return message(f"INVALID_SECRET_LOOKUP.SECRET_FUNCTION_{which.upper()}_NOT_CONSTANT",
                   f"The `secret` function requires the secret {which} as a constant string expression passed in the {'first' if which == 'scope' else 'second'} argument.")


WRITE_REFUSAL = ("The secret function cannot put a secret value into stored data. In INSERT, UPDATE, DELETE, MERGE, CREATE TABLE AS, COPY and other statements that write, "
                 "call it only inside sha(), sha1(), sha2(), md5() or aes_encrypt().")


def _is_name(tokens: list[Any], i: int, name: str) -> bool:
    t = tokens[i]
    return t.token_type in _NAME_TOKENS and t.text.lower() == name and i + 1 < len(tokens) and tokens[i + 1].token_type == TokenType.L_PAREN


def _tokens(sql: str, dialect: str | None) -> tuple[list[Any], bool]:
    """The tokens of `sql`, and whether a command word that runs or stores something (CALL, PREPARE, ...) starts a statement. sqlglot reads the rest of a command statement as
    one string token, so each command word is blanked out and the text is tokenized again; EXPLAIN is blanked too, so what it explains is judged on its own."""
    tokens = sqlglot.tokenize(sql, read=dialect)
    blanked, command = sql, False
    for t in tokens:
        if t.token_type != TokenType.COMMAND:
            continue
        blanked = blanked[:t.start] + " " * (t.end - t.start + 1) + blanked[t.end + 1:]
        command = command or t.text.lower() in _WRITE_KEYWORDS
    return (sqlglot.tokenize(blanked, read=dialect) if blanked != sql else tokens), command


def _statement_writes(tokens: list[Any], command: bool) -> bool:
    """Whether the statements store data. A write word followed by `(` is a function (`replace(...)`), except COPY (`COPY (SELECT ...) TO ...`)."""
    if command:
        return True
    for i, t in enumerate(tokens):
        word = t.text.lower()
        if t.token_type in (TokenType.STRING, TokenType.IDENTIFIER) or word not in _WRITE_KEYWORDS:
            continue
        if word != "copy" and i + 1 < len(tokens) and tokens[i + 1].token_type == TokenType.L_PAREN:
            continue
        if word == "create":
            rest = next((u.text.lower() for u in tokens[i + 1:] if u.text.lower() not in _VIEW_WORDS), "")
            if rest == "view":
                continue
        return True
    return False


def _arguments(tokens: list[Any], open_at: int) -> tuple[list[list[Any]], int]:
    """The argument token lists of the call whose `(` is at `open_at`, and the index of its `)`."""
    args: list[list[Any]] = [[]]
    depth = 0
    for j in range(open_at, len(tokens)):
        t = tokens[j]
        if t.token_type == TokenType.L_PAREN:
            depth += 1
            if depth == 1:
                continue
        elif t.token_type == TokenType.R_PAREN:
            depth -= 1
            if depth == 0:
                return ([] if args == [[]] else args), j
        elif t.token_type == TokenType.COMMA and depth == 1:
            args.append([])
            continue
        args[-1].append(t)
    raise EngineError(message("PARSE_SYNTAX_ERROR", "The call of the `secret` function is not closed.", "SQLSTATE: 42601"))


def _check_call(tokens: list[Any], i: int) -> None:
    args, _ = _arguments(tokens, i + 1)
    if len(args) != 2:
        raise EngineError(message("WRONG_NUM_ARGS.WITHOUT_SUGGESTION", f"The `secret` requires 2 parameters but the actual number is {len(args)}.", "SQLSTATE: 42605"))
    for which, arg in zip(("scope", "key"), args):
        if len(arg) != 1 or arg[0].token_type != TokenType.STRING:
            raise EngineError(not_constant(which))


def _enclosing(tokens: list[Any], at: int) -> str | None:
    """The name of the function whose argument list holds token `at` (None at the top level or inside a plain parenthesis)."""
    depth = 0
    for j in range(at - 1, -1, -1):
        t = tokens[j]
        if t.token_type == TokenType.R_PAREN:
            depth += 1
        elif t.token_type == TokenType.L_PAREN:
            if depth == 0:
                before = tokens[j - 1] if j else None
                return before.text.lower() if before is not None and before.token_type in _NAME_TOKENS else None
            depth -= 1
    return None


def inspect(sql: str, engine: Any) -> Inspected:
    """`sql` as the engine may run it, and whether it writes data. Raises EngineError for a call the statement may not make (see the module docstring)."""
    hosts = bool(getattr(engine, "hosts_sql_functions", False))
    if not _MENTION.search(sql):
        return Inspected(sql, hosts and bool(_WRITE_WORDS.search(sql)))
    name = getattr(engine, "name", "this")
    try:
        tokens, command = _tokens(sql, prepare.dialect_of(name))
    except SqlglotError:
        raise EngineError("A statement that mentions a secret could not be read, so it was not run. Check its quotes and parentheses.") from None
    calls = [i for i in range(len(tokens)) if _is_name(tokens, i, SECRET)]
    if hosts and any(t.token_type in _NAME_TOKENS and t.text.lower().startswith(INTERNAL_PREFIX) for t in tokens):
        raise EngineError(f"Names that start with {INTERNAL_PREFIX} are reserved for the secret function.")
    if not calls:
        return Inspected(sql, hosts and _statement_writes(tokens, command))
    if not hosts:
        raise EngineError(message("INVALID_SECRET_LOOKUP.SECRET_FUNCTION_NOT_SUPPORTED",
                                  f"The `secret` function is not supported on the {name} engine. Run the statement on the DuckDB engine: the other engines cannot look a secret up inside "
                                  "the engine, and the value would travel in the text of the statement."))
    for i in calls:
        _check_call(tokens, i)
    writes = _statement_writes(tokens, command)
    if not writes:
        return Inspected(sql, False)
    out = sql
    for i in reversed(calls):
        if _enclosing(tokens, i) not in HASH_FUNCTIONS:
            raise EngineError(WRITE_REFUSAL)
        t = tokens[i]
        out = out[:t.start] + HASHED_MACRO + out[t.end + 1:]
    return Inspected(out, True)


def check_stored(sql: str) -> None:
    """dbt stores what a model, seed or test selects, and runs it without `inspect`: refuse a model that calls `secret()` anywhere but inside a hash function (the rule of a
    statement that writes). Raises EngineError."""
    if not _MENTION.search(sql):
        return
    try:
        tokens, _ = _tokens(sql, prepare.dialect_of("duckdb"))
    except SqlglotError:
        raise EngineError("This SQL mentions a secret but could not be read. Check its quotes and parentheses.") from None
    for i in (i for i in range(len(tokens)) if _is_name(tokens, i, SECRET)):
        _check_call(tokens, i)
        if _enclosing(tokens, i) not in HASH_FUNCTIONS:
            raise EngineError(WRITE_REFUSAL)

