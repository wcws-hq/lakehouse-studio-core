# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Classifies SQL for environment protection rules.

`write_kind(sql)` answers "does this script change anything?" for read-only environments: it is an allow-list, so a statement the
tokenizer cannot read, or one that does not start with a known read keyword, counts as a write. `destructive_label(sql)` names the
destructive statements (drop, truncate, delete) that protected environments make the user confirm by typing the environment name.
Both work on tokens, so comments, string literals and quoted identifiers never confuse them.
"""
import re

from sqlglot import tokenize
from sqlglot.errors import SqlglotError
from sqlglot.tokens import Token, TokenType

_LITERALS = {TokenType.STRING, TokenType.NATIONAL_STRING, TokenType.RAW_STRING, TokenType.BYTE_STRING, TokenType.HEX_STRING,
             TokenType.BIT_STRING, TokenType.HEREDOC_STRING, TokenType.IDENTIFIER, TokenType.NUMBER}
_READ_START = {"SELECT", "WITH", "VALUES", "FROM", "TABLE", "DESCRIBE", "DESC", "SHOW", "EXPLAIN", "SUMMARIZE", "USE", "SET"}
_READ_PRAGMAS = {"TABLE_INFO", "TABLE_XINFO", "SHOW_TABLES", "DATABASE_LIST", "DATABASE_SIZE", "VERSION", "STORAGE_INFO", "FUNCTIONS"}
# A read statement that contains one of these words (outside literals) writes something: CTE-wrapped DML, SELECT INTO, EXPLAIN ANALYZE of DML...
_WRITE_WORDS = {"INSERT", "UPDATE", "DELETE", "MERGE", "CREATE", "DROP", "ALTER", "TRUNCATE", "ATTACH", "DETACH", "INTO"}
_DESTRUCTIVE = {"DROP": "DROP statement", "TRUNCATE": "TRUNCATE statement", "DELETE": "DELETE statement"}


def _statements(sql: str) -> list[list[Token]]:
    tokens = tokenize(sql, read="duckdb")
    out: list[list[Token]] = [[]]
    for t in tokens:
        if t.token_type == TokenType.SEMICOLON:
            out.append([])
        else:
            out[-1].append(t)
    return [s for s in out if s]


def _word(t: Token) -> str:
    return "" if t.token_type in _LITERALS else t.text.upper()


def _explained_statement(tokens: list[Token]) -> str | None:
    """EXPLAIN only plans, EXPLAIN ANALYZE runs the statement: the text that would run, or None. The tokenizer folds
    everything after EXPLAIN into one string token, so the text is scanned here."""
    rest = " ".join(t.text for t in tokens[1:])
    match = re.search(r"\banalyze\b[\s,)]*(.*)$", rest, re.IGNORECASE | re.DOTALL)
    return match.group(1) if match else None


def write_kind(sql: str) -> str | None:
    """None when every statement only reads; otherwise a short description of the first one that may write."""
    try:
        statements = _statements(sql)
    except SqlglotError:
        return "a statement that could not be checked"
    for tokens in statements:
        first = _word(tokens[0])
        if first not in _READ_START and first != "PRAGMA":
            return first.lower() if first else "a statement that could not be checked"
        if first == "EXPLAIN":
            executed = _explained_statement(tokens)
            if executed:
                return write_kind(executed)
            continue
        if first == "PRAGMA":
            name = _word(tokens[1]) if len(tokens) > 1 else ""
            if name not in _READ_PRAGMAS:
                return "pragma"
            continue
        for t in tokens[1:]:
            if _word(t) in _WRITE_WORDS:
                return _word(t).lower()
    return None


def destructive_label(sql: str) -> str | None:
    """'DROP statement', 'TRUNCATE statement' or 'DELETE statement' for the first destructive statement, else None."""
    try:
        for tokens in _statements(sql):
            label = _DESTRUCTIVE.get(_word(tokens[0]))
            if label:
                return label
    except SqlglotError:
        return None
    return None
