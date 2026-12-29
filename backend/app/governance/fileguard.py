# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Keeps SQL away from the platform's own state files.

The engines that run user SQL in this process (DuckDB, Spark, chDB, and the Unity Catalog engine that queries through DuckDB) can open local files: DuckDB through
`read_csv`, `read_text`, `read_blob`, `sqlite_scan`, `ATTACH` and `COPY`, chDB through `file()`, Spark through `format.`path``. The state directory holds
`settings.sqlite` (settings and the audit log), `identity.sqlite` (people, groups, roles, token hashes, password hashes), the warehouse itself and every environment's
data. Table grants and data policies do not cover that: they decide who may read a table, and none of these is one. So every statement a person sends passes
`check` first, whoever they are (administrators too), and is refused when it can reach the state directory:

* a string or quoted name in the statement that is a path inside the state directory, or a glob that can match one (absolute, `~`, `file:` and relative paths are
  all resolved, symlinks followed), unless it lies inside this environment's volumes or Delta tables, which are meant to be read;
* a file-reading function (`read_*`, `*_scan`, `parquet_*`, `glob`, `query`, chDB's `file()` ...) whose arguments are anything but literals, because a path built at run time
  (`concat`, a variable, a parameter) cannot be checked before the statement runs;
* `SET` or `PRAGMA` of a setting that moves where relative paths, home, extensions or secrets are looked up, or that turns file access on or off.

Everything outside the state directory stays as it was. This is a check on the text of the statement, so it holds for the SQL path (SQL editor, warehouses, notebooks
`%sql`, jobs, alerts, dashboards, apps, the SDK and CLI): code that runs in a notebook cell is bounded by the sandbox instead (`app/sandbox`), and dbt runs the SQL of
its project as the operating system user (see backend/SECURITY.md).
"""
import fnmatch
import glob
import re
import time
from functools import lru_cache
from pathlib import Path

from sqlglot import tokenize
from sqlglot.errors import SqlglotError
from sqlglot.tokens import Token, TokenType

from app.engines.base import EngineError

_DIALECTS = {"duckdb": "duckdb", "uc": "duckdb", "spark": "spark", "chdb": "clickhouse"}  # engine name -> sqlglot dialect; PostgreSQL runs as a role with no file privileges
_STRINGS = {TokenType.STRING, TokenType.NATIONAL_STRING, TokenType.RAW_STRING, TokenType.BYTE_STRING, TokenType.HEREDOC_STRING, TokenType.IDENTIFIER}
_LITERALS = _STRINGS - {TokenType.IDENTIFIER}
# Functions that open files, list them or run SQL given as text. A call is allowed only when every argument is a literal.
_FILE_FUNCTIONS = {
    "duckdb": re.compile(r"^(read_\w+|\w+_scan|\w+_attach|parquet_\w+|iceberg_\w+|delta_\w+|sniff_csv|st_read\w*|sqlite_\w+|glob|query|query_table|load_extension)$", re.I),
    "spark": re.compile(r"^(read_\w+|\w+_scan|input_file_name)$", re.I),
    "clickhouse": re.compile(r"^(file|filecluster|executable|url|urlcluster|s3|s3cluster|hdfs|input|sqlite|mysql|postgresql|remote|remotesecure|dictionary|azureblobstorage)$", re.I),
}
_LITERAL_ARG_TOKENS = {TokenType.STRING, TokenType.NATIONAL_STRING, TokenType.RAW_STRING, TokenType.BYTE_STRING, TokenType.HEREDOC_STRING, TokenType.NUMBER,
                       TokenType.COMMA, TokenType.L_BRACKET, TokenType.R_BRACKET, TokenType.L_BRACE, TokenType.R_BRACE, TokenType.COLON, TokenType.EQ,
                       TokenType.COLON_EQ, TokenType.FARROW, TokenType.DASH, TokenType.TRUE, TokenType.FALSE, TokenType.NULL}
_NAMED = {TokenType.EQ, TokenType.COLON_EQ, TokenType.FARROW, TokenType.COLON}
# Statements whose strings are all file names or settings.
_FILE_STATEMENTS = {"ATTACH", "COPY", "EXPORT", "IMPORT", "LOAD", "INSTALL", "DETACH", "CALL"}
# Settings that decide where DuckDB looks for relative files, extensions, secrets and the home directory, or that switch file access.
_SETTINGS = {"file_search_path", "home_directory", "extension_directory", "secret_directory", "temp_directory", "allowed_directories", "allowed_paths", "enable_external_access",
             "custom_extension_repository", "autoinstall_extension_repository", "disabled_filesystems", "lock_configuration", "allow_unsigned_extensions"}
_DATA_FILE = re.compile(r"\.(sqlite3?|db|duckdb|wal|parquet|csv|tsv|json|jsonl|ndjson|xlsx?|arrow|avro|orc|txt|key|pem|env)$", re.I)
_GLOB = re.compile(r"[*?\[]")
_GLOB_LIMIT, _GLOB_SECONDS = 200_000, 3.0  # files a pattern may match, and seconds spent walking them, while it is checked
_SCHEME = re.compile(r"^[a-z][a-z0-9+.\-]*://", re.I)


def _refusal(what: str) -> EngineError:
    from app.governance.rewrite import DataPolicyDenied  # local: rewrite imports this package

    return DataPolicyDenied(f"{what}. SQL may not read or write the platform's own state files (settings, identity, audit, the warehouse file, other environments); "
                            "files in this environment's volumes and tables stay available")


def _low(parts: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(p.lower() for p in parts)  # a case-insensitive file system (macOS) opens the same file under any spelling


@lru_cache(maxsize=1)
def _roots() -> tuple[list[tuple[str, ...]], list[tuple[str, ...]], list[tuple[str, ...]]]:
    """(protected directories, protected files, allowed directories inside them), as lower-cased path parts."""
    from app import paths
    from app.stores import catalog as catalog_store
    from app.stores import settings as settings_store

    directories = {paths.DEFAULT_DATA_ROOT.resolve(), paths.data_root().resolve(), settings_store.IDENTITY_PATH.resolve().parent, settings_store.DB_PATH.resolve().parent}
    warehouse = paths.duckdb_file().resolve()
    files = {warehouse, warehouse.with_name(warehouse.name + ".wal"), settings_store.IDENTITY_PATH.resolve(), settings_store.DB_PATH.resolve()}
    allowed = {catalog_store.VOLUMES_ROOT.resolve(), (paths.data_root() / "lake" / "delta").resolve()}
    return [_low(d.parts) for d in directories], [_low(f.parts) for f in files], [_low(a.parts) for a in allowed]


def _inside(parts: tuple[str, ...], root: tuple[str, ...]) -> bool:
    return parts[:len(root)] == root


def _reaches(prefix: tuple[str, ...], pattern: list[str], root: tuple[str, ...]) -> bool:
    """Can the glob `prefix/pattern...` match something inside `root`? Conservative: a `**` anywhere past the prefix can."""
    if not _inside(root, prefix):
        return False
    below = root[len(prefix):]
    for i, seg in enumerate(pattern):
        if seg == "**":
            return True
        if i < len(below):
            if not fnmatch.fnmatchcase(below[i], seg.lower()):
                return False
        else:
            return True  # the pattern is deeper than the root and every segment so far matched it
    return False


def _candidate_blocked(text: str, relative_ok: bool) -> bool:
    raw = text.strip()
    if not raw or "\x00" in raw:
        return False
    if raw[:5].lower() == "file:":
        raw = raw[5:]
        if raw.startswith("//"):
            raw = raw[2:]
            if not raw.startswith("/"):
                raw = raw.split("/", 1)[1] if "/" in raw else ""
                raw = "/" + raw
    elif _SCHEME.match(raw):
        return False  # a remote location: not this machine's files
    absolute = raw.startswith(("/", "~"))
    if not (absolute or relative_ok or "/" in raw or "\\" in raw or _DATA_FILE.search(raw)):
        return False
    try:
        expanded = Path(raw).expanduser() if raw.startswith("~") else Path(raw)
        segments = list(expanded.parts)
        fixed: list[str] = []
        for seg in segments:
            if _GLOB.search(seg):
                break
            fixed.append(seg)
        pattern = segments[len(fixed):]
        base = Path(*fixed) if fixed else Path(".")
        base = (base if base.is_absolute() else Path.cwd() / base).resolve()
    except (OSError, RuntimeError, ValueError):
        return True  # a link loop or a name the file system refuses: it cannot be shown to be outside
    parts = _low(base.parts)
    directories, files, allowed = _roots()
    if pattern:
        tail = [s.lower() for s in pattern]
        if any(_inside(parts, a) for a in allowed):
            return False
        if any(_inside(parts, d) for d in directories) or any(_reaches(parts, tail, d) for d in directories) or any(_reaches(parts, tail, f) for f in files):
            return True
        return _expands_into_state(base, pattern, directories, files, allowed)
    return _is_state(parts, directories, files, allowed)


def _is_state(parts: tuple[str, ...], directories: list[tuple[str, ...]], files: list[tuple[str, ...]], allowed: list[tuple[str, ...]]) -> bool:
    if any(_inside(parts, a) for a in allowed):
        return False
    if any(parts == f or (parts[:-1] == f[:-1] and parts[-1].startswith(f[-1] + ".")) for f in files):  # the file and its -wal, -shm and .tmp neighbours
        return True
    return any(_inside(parts, d) for d in directories)


def _expands_into_state(base: Path, pattern: list[str], directories: list[tuple[str, ...]], files: list[tuple[str, ...]], allowed: list[tuple[str, ...]]) -> bool:
    """A glob outside the state directory can still match a link that leads into it, so what it matches is looked at, link by link, within a bound: more than
    _GLOB_LIMIT matches or _GLOB_SECONDS of walking is refused, never passed unchecked."""
    started = time.monotonic()
    for n, match in enumerate(glob.iglob(str(base.joinpath(*pattern)), recursive=True, include_hidden=True)):
        if n >= _GLOB_LIMIT or (n % 512 == 0 and time.monotonic() - started > _GLOB_SECONDS):
            raise _refusal(f"a file pattern here matches more than {_GLOB_LIMIT:,} files or takes too long to check, so it cannot be shown to stay out of the state directory. "
                           "Name a narrower folder")
        try:
            if _is_state(_low(Path(match).resolve().parts), directories, files, allowed):
                return True
        except (OSError, RuntimeError, ValueError):
            return True
    return False


def _tokens(sql: str, dialect: str) -> list[list[Token]]:
    statements: list[list[Token]] = [[]]
    for t in tokenize(sql, read=dialect):
        if t.token_type == TokenType.SEMICOLON:
            statements.append([])
        else:
            statements[-1].append(t)
    return [s for s in statements if s]


def _call_end(tokens: list[Token], open_at: int) -> int:
    depth = 0
    for i in range(open_at, len(tokens)):
        if tokens[i].token_type == TokenType.L_PAREN:
            depth += 1
        elif tokens[i].token_type == TokenType.R_PAREN:
            depth -= 1
            if depth == 0:
                return i
    return len(tokens)


def _check_statement(tokens: list[Token], dialect: str, depth: int) -> None:
    first = tokens[0].text.upper()
    if first in ("SET", "RESET", "PRAGMA"):
        names = [t.text.lower() for t in tokens[1:4]]
        if names and names[0] in ("global", "session", "local"):
            names = names[1:]
        if names and names[0] in _SETTINGS:
            raise _refusal(f"{names[0]} is a setting that decides where files are found, so it cannot be changed")
    file_statement = first in _FILE_STATEMENTS
    in_call: set[int] = set()  # token positions of the first argument of a file function
    for i, t in enumerate(tokens):
        name = t.text
        if i + 1 < len(tokens) and tokens[i + 1].token_type == TokenType.L_PAREN and t.token_type not in _LITERALS and _FILE_FUNCTIONS[dialect].match(name):  # a quoted function name ("read_blob"(...)) is a call as well
            end = _call_end(tokens, i + 1)
            args = tokens[i + 2:end]
            for j, a in enumerate(args):
                named = j + 1 < len(args) and a.token_type not in _STRINGS and args[j + 1].token_type in _NAMED
                if a.token_type not in _LITERAL_ARG_TOKENS and not named:
                    raise _refusal(f"{name.lower()}() must be given its file name as a literal, because a name built at run time cannot be checked")
            if name.lower() == "query" and args and args[0].token_type in _STRINGS and depth < 3:
                _check_text(args[0].text, dialect, depth + 1)  # the text it runs is checked like a statement of its own
            depth, first_end = 0, end
            for j in range(i + 2, end):
                kind = tokens[j].token_type
                depth += kind in (TokenType.L_BRACKET, TokenType.L_BRACE) or -(kind in (TokenType.R_BRACKET, TokenType.R_BRACE))
                if kind == TokenType.COMMA and depth == 0:
                    first_end = j
                    break
            in_call.update(range(i + 2, first_end))  # the first argument is the file name: a relative name there is a path (the others are options such as 'INT' or '|')
    for i, t in enumerate(tokens):
        if t.token_type not in _STRINGS:
            continue
        previous = tokens[i - 1].text.upper() if i else ""
        relative_ok = file_statement or i in in_call or previous in ("FROM", "JOIN")
        if _candidate_blocked(t.text, relative_ok):
            raise _refusal("this statement names a file inside the platform's state directory")


def _check_text(sql: str, dialect: str, depth: int = 0) -> None:
    try:
        statements = _tokens(sql, dialect)
    except SqlglotError:
        raise _refusal("this statement could not be read well enough to check which files it touches") from None
    for tokens in statements:
        _check_statement(tokens, dialect, depth)


def check(sql: str, engine_name: str) -> None:
    """Raises DataPolicyDenied (403, audited) when `sql` can reach the platform's state files. Engines that cannot open local files are not checked."""
    dialect = _DIALECTS.get(engine_name)
    if dialect is not None:
        _check_text(sql, dialect)
