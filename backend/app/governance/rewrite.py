# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Row filters and column masks as a SQL rewrite (sqlglot).

`plan()` takes the statement text an engine is about to run and the identity running it and returns SQL that is safe
to run: every read of a restricted table becomes a derived table that applies the principal's masks in its projection and
the principal's row filters in its WHERE clause,

    FROM sales.customers c   ->   FROM (SELECT id, MD5(CAST(email AS TEXT)) AS email, ... FROM sales.customers WHERE region = 'EU') AS c

so joins, CTEs, subqueries, set operations and INSERT/CTAS sources are covered by one mechanism and a user's own
predicates only ever see masked values. The guarantees and the deliberate limits are listed in governance/README.md.

Fail closed: anything that cannot be proved safe for a restricted principal (unparseable text that names a restricted table,
a restricted table referenced where the rewrite cannot reach, table functions that read files or run dynamic SQL, ATTACH, COPY)
raises DataPolicyDenied. The exceptions are the file readers and COPY (SELECT ...) TO on a literal path inside a catalog volume: they run when the person holds
READ VOLUME (readers) or WRITE VOLUME (COPY) on that volume (`volume_paths.py` traces the path to its volume). Principals no policy applies to (administrators by default)
get their SQL back untouched.
"""
import re
import time
from dataclasses import dataclass, field
from typing import Any, NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from app.engines import dbsql
from app.engines.base import EngineError, quote_string
from app.governance import data_policy as dp
from app.governance import catalog_views, info_views, system_tables
from app.governance import table_access, volume_paths
from app.governance.context import Identity
from app.stores import catalog as catalog_store
from app.stores import policies as store

MAX_VIEW_DEPTH = 4
_TTL = 10.0
# Functions that run dynamic SQL or read arbitrary server files; table functions that read files are allowed only inside volumes.
_DENIED_FUNCS = {"query", "query_table", "read_text", "read_blob", "glob", "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "lo_import",
                 "lo_export", "dblink", "dblink_exec", "dblink_connect", "query_to_xml", "table_to_xml", "database_to_xml", "xpath_table"}
_FILE_READERS = (exp.ReadCSV, exp.ReadParquet)
_FILE_READER_NAMES = re.compile(r"^(read_\w+|\w+_scan|parquet_\w+|iceberg_\w+|delta_\w+|sniff_csv|sqlite_\w+|postgres_\w+|mysql_\w+)$")
# Readers that follow references stored in what they open (a Delta log or an Iceberg manifest names data files, a database file attaches other ones): the files they
# end up reading cannot be traced to the volume the path names, so READ VOLUME on that volume would say nothing about them.
_FOLLOWING_READERS = re.compile(r"^(iceberg_\w+|delta_\w+|sqlite_\w+|postgres_\w+|mysql_\w+)$")
# What COPY ... TO a volume may set. The options that name files (FILENAME_PATTERN, FILE_EXTENSION) or write several of them (PER_THREAD_OUTPUT, FILE_SIZE_BYTES,
# PARTITION_BY) can leave the folder the path names, so they are refused.
_COPY_OPTIONS = {"format", "delimiter", "delim", "sep", "header", "quote", "escape", "null", "nullstr", "compression", "codec", "row_group_size", "dateformat", "timestampformat",
                 "force_quote", "array"}
_ALLOWED_TABLE_FUNCS = re.compile(r"^(range|generate_series|unnest|generate_subscripts|json_each|jsonb_each|json_array_elements|jsonb_array_elements|"
                                  r"string_to_table|regexp_split_to_table|duckdb_\w+|pragma_\w+|information_schema\w*|"
                                  r"table_changes|ai_forecast|vector_search)$")  # table_changes: the lake handler reads the table as the person (SELECT, and no row filter or mask) before the rest of the statement runs; ai_forecast and vector_search: the AI SQL functions (docintel/sqlfuncs/tablefns.py) read the subquery they are given (checked here like any subquery) or an AI Search index (checked by the function)
_STAT_TABLES = {"pg_stats", "pg_statistic", "pg_stats_ext", "pg_stat_statements"}
_FILE_FORMAT_SCHEMES = {"delta", "parquet", "csv", "json", "orc", "avro", "text", "binaryfile"}
_COMMAND_DENIED = {"attach", "detach", "install", "load", "export", "import", "copy", "call", "do", "execute", "prepare", "force"}
_CREATE_KINDS_OK = {"TABLE", "VIEW", "SCHEMA", "DATABASE", "INDEX", "SEQUENCE", "TEMPORARY TABLE"}
_PASS_THROUGH = (exp.Use, exp.Set, exp.Describe, exp.Show, exp.Drop, exp.Alter, exp.Transaction, exp.Commit, exp.Rollback, exp.Comment, exp.Pragma, exp.TruncateTable)


class DataPolicyDenied(EngineError):
    """The statement is blocked by a data policy. Subclasses EngineError so every caller already reports it."""


@dataclass
class Effect:
    fqn: str
    filters: list[dict[str, Any]] = field(default_factory=list)
    masks: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Plan:
    sql: str
    changed: bool
    effects: list[Effect] = field(default_factory=list)
    relations: dict[str, Any] = field(default_factory=dict)  # {name: Arrow table} the statement reads (system tables, `app/engines/relations.py`): bound while the engine runs it


def dialect_for(engine_name: str) -> str | None:
    """The SQL dialect policies are rewritten in, or None for engines that cannot enforce them (ClickHouse via chDB)."""
    if engine_name.startswith("postgres"):
        return "postgres"
    if engine_name == "spark":
        return "spark"
    if engine_name in ("duckdb", "uc") or engine_name.startswith("serverless:"):
        return "duckdb"
    return None


# ---------- engine facts (cached briefly) ----------

_facts: dict[tuple, tuple[float, Any]] = {}


def _cached(key: tuple, fn) -> Any:
    hit = _facts.get(key)
    now = time.monotonic()
    if hit and now - hit[0] < _TTL:
        return hit[1]
    value = fn()
    _facts[key] = (now, value)
    return value


def _lit(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


@dataclass
class Defaults:
    catalog: str | None
    schemas: list[str]
    catalogs: set[str]


def _defaults(inner: Any, dialect: str) -> Defaults:
    def load() -> Defaults:
        try:
            if dialect == "spark":
                return Defaults("spark_catalog", ["default"], {"spark_catalog"})
            row = inner.execute("select current_database(), current_schema()", 1).rows[0]
            catalogs = {str(r[0]).lower() for r in inner.execute("select database_name from duckdb_databases()", 1000).rows} if dialect == "duckdb" else {str(row[0]).lower()}
            return Defaults(str(row[0]).lower(), [str(row[1]).lower()], catalogs)
        except EngineError:
            return Defaults(None, [], set())
    return _cached(("defaults", inner.name), load)


def table_columns(inner: Any, dialect: str, fqn: str) -> list[tuple[str, str]]:
    """[(column, type)] of a table, in order. Empty when the table is unknown to the engine."""
    cat, schema, table = fqn.split(".", 2)

    def load() -> list[tuple[str, str]]:
        try:
            if dialect == "spark":
                return [(c["name"], c["type"]) for c in inner.columns(schema, table)]
            lit = lambda s: quote_string(s, inner.name)  # chDB reads a backslash in a literal as an escape, so `_lit` is not enough there
            res = inner.execute("select column_name, data_type from information_schema.columns where lower(table_catalog) = " + lit(cat) +
                                " and lower(table_schema) = " + lit(schema) + " and lower(table_name) = " + lit(table) + " order by ordinal_position", 100000)
            return [(str(r[0]), str(r[1])) for r in res.rows]
        except EngineError:
            return []
    return _cached(("cols", inner.name, fqn), load)


def view_sql(inner: Any, dialect: str, fqn: str) -> str | None:
    """Definition of a view as stored by the engine, or None for tables and unknown objects."""
    cat, schema, name = fqn.split(".", 2)

    def load() -> str | None:
        try:
            if dialect == "duckdb":
                rows = inner.execute("select sql from duckdb_views() where not internal and lower(database_name) = " + _lit(cat) + " and lower(schema_name) = " + _lit(schema) +
                                     " and lower(view_name) = " + _lit(name), 1).rows
            elif dialect == "postgres":
                rows = inner.execute("select view_definition from information_schema.views where lower(table_catalog) = " + _lit(cat) +
                                     " and lower(table_schema) = " + _lit(schema) + " and lower(table_name) = " + _lit(name), 1).rows
            else:
                return None
        except EngineError:
            return None
        return str(rows[0][0]) if rows and rows[0][0] else None
    return _cached(("view", inner.name, fqn), load)


# ---------- the policy index for one principal ----------

class Index:
    """The policies that restrict one principal, keyed by lower-cased table fqn."""

    def __init__(self, ident: Identity, snap: dict[str, Any]) -> None:
        self.ident = ident
        self.filters: dict[str, list[dict[str, Any]]] = {}
        self.col_masks: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self.tag_masks: list[dict[str, Any]] = []
        for f in snap["filters"]:
            if dp.subject_to(f["condition"], ident):
                self.filters.setdefault(f["fqn"].lower(), []).append(f)
        for m in snap["masks"]:
            if not dp.subject_to(m["condition"], ident):
                continue
            if m["target"] == "column":
                self.col_masks.setdefault(m["fqn"].lower(), {}).setdefault(m["column"].lower(), []).append(m)
            else:
                self.tag_masks.append(m)
        self.tagged: dict[str, dict[str, list[dict[str, Any]]]] = {}
        if self.tag_masks:
            for fqn, cols in dp.tagged_columns().items():
                for col, tags in cols.items():
                    hit = [m for m in self.tag_masks if dp.tag_matches(m, tags)]
                    if hit:
                        self.tagged.setdefault(fqn, {})[col] = hit

    @property
    def active(self) -> bool:
        return bool(self.filters or self.col_masks or self.tag_masks)

    def restricted(self) -> set[str]:
        return set(self.filters) | set(self.col_masks) | set(self.tagged)

    def masks_for(self, fqn: str) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {c: list(ms) for c, ms in self.col_masks.get(fqn, {}).items()}
        for c, ms in self.tagged.get(fqn, {}).items():
            out.setdefault(c, []).extend(ms)
        return out


# ---------- name resolution ----------

@dataclass
class Resolver:
    dialect: str
    defaults: Defaults
    catalog: str | None
    schemas: list[str]
    unknown: bool = False  # a statement changed the search path in a way we could not follow

    def triples(self, t: exp.Table) -> list[tuple[str, ...]] | None:
        """The (catalog, schema, name) lower-cased names the reference `t` may stand for, or None when the search path is unknown (see `unknown`)."""
        parts = tuple(p.lower() for p in (t.catalog, t.db, t.name) if p)
        if self.unknown or (self.catalog is None) or not self.schemas:
            return None
        if len(parts) == 3:
            return [parts]
        if len(parts) == 2:
            out = [(self.catalog, parts[0], parts[1])]
            if self.dialect == "duckdb" and parts[0] in self.defaults.catalogs:
                out.append((parts[0], "main", parts[1]))
            return out
        return [(self.catalog, s, parts[0]) for s in self.schemas]

    def candidates(self, t: exp.Table, restricted: set[str]) -> list[str]:
        found = self.triples(t)
        if found is None:
            parts = [p.lower() for p in (t.catalog, t.db, t.name) if p]
            return [r for r in restricted if r.split(".")[-len(parts):] == parts]
        return [".".join(f) for f in found]


def _apply_context(stmt: exp.Expression, res: Resolver) -> None:
    """Follow USE and SET search_path/schema so later unqualified names resolve the way the engine will."""
    if isinstance(stmt, exp.Use):
        target = stmt.this
        if isinstance(target, exp.Table):
            parts = [p.lower() for p in (target.db, target.name) if p]
        else:
            parts = [str(stmt.this.name).lower()] if stmt.this is not None else []
        if len(parts) == 2:
            res.catalog, res.schemas = parts[0], [parts[1]]
        elif len(parts) == 1:
            if res.dialect == "duckdb" and parts[0] in res.defaults.catalogs and not (res.catalog == parts[0]):
                res.catalog, res.schemas = parts[0], ["main"]
            else:
                res.schemas = [parts[0]]
        else:
            res.unknown = True
        return
    text = stmt.sql(dialect=res.dialect).lower() if isinstance(stmt, (exp.Set, exp.Command)) else ""
    if "search_path" in text or re.match(r"\s*set\s+(local\s+)?schema\b", text) or "default_schema" in text:
        m = re.search(r"(?:search_path|schema|default_schema)\s*(?:to|=)\s*(.+)$", text)
        if m:
            names = [n.strip().strip("'\"` ") for n in m.group(1).split(",")]
            names = [n for n in names if n and not n.startswith("$")]
            if names:
                res.schemas = names
                return
        res.unknown = True


# ---------- rewriting ----------

def _is_cte_ref(t: exp.Table, scope: Scope) -> bool:
    return not t.db and not t.catalog and isinstance(scope.sources.get(t.name), Scope)


def _query_root(stmt: exp.Expression) -> exp.Expression | None:
    if isinstance(stmt, exp.Query):
        return stmt
    inner = stmt.args.get("expression")
    return inner if isinstance(inner, exp.Query) else None


def _mentions(sql: str, dialect: str, names: set[str]) -> bool:
    words: set[str] = set()
    try:
        for tok in sqlglot.tokenize(sql, read=dialect):
            words.update(re.split(r"[^\w$]+", tok.text.lower()))
    except sqlglot.errors.SqlglotError:
        words.update(re.split(r"[^\w$]+", sql.lower()))
    return bool(words & names)


def _deny(reason: str) -> DataPolicyDenied:
    return DataPolicyDenied(f"Blocked by data policy: {reason.replace('while data policies apply to you', 'while data policies or table access limit you')}")


def _refuse(reason: str) -> DataPolicyDenied:
    return DataPolicyDenied(f"Blocked by table access: {reason}")


class _Rewriter:
    def __init__(self, inner: Any, dialect: str, index: Index, depth: int = 0, guard: table_access.Guard | None = None) -> None:
        self.inner, self.dialect, self.index, self.depth, self.guard = inner, dialect, index, depth, guard
        self.restricted = index.restricted()
        self.names = {r.split(".")[-1] for r in self.restricted}
        self.effects: dict[str, Effect] = {}
        self.safe: set[int] = set()
        self.defaults = _defaults(inner, dialect)
        self.visited: set[int] = set()
        self.visible = catalog_views.Visible(guard, inner) if guard is not None else None

    # -- statement level --

    def run(self, sql: str) -> Plan:
        raw = sql.strip()
        try:
            stmts = [s for s in sqlglot.parse(sql, read=self.dialect) if s is not None]
        except sqlglot.errors.SqlglotError:
            invalid = dbsql.syntax_error(sql) if self.dialect == "duckdb" else None
            if invalid:
                raise EngineError(invalid)  # DuckDB rejects it as well: a typo is a syntax error, not a question of table access
            if self.guard is not None:
                raise _refuse("this statement could not be analysed, so it cannot be checked against table access")
            if _mentions(sql, self.dialect, self.names | {"query_table", "query"}):
                raise _deny("this statement could not be analysed and it refers to a restricted table or a dynamic SQL function")
            return Plan(sql, False)
        res = Resolver(self.dialect, self.defaults, self.defaults.catalog, list(self.defaults.schemas))
        changed = False
        out: list[exp.Expression] = []
        for stmt in stmts:
            _apply_context(stmt, res)
            if self.guard is not None:
                why = self.guard.refusal(stmt, res, lambda fqn: bool(table_columns(self.inner, self.dialect, fqn)))
                if why:
                    raise _refuse(why)
                if self.dialect == "duckdb":
                    swapped = catalog_views.statement(stmt, res, self.guard, lambda fqn: bool(table_columns(self.inner, self.dialect, fqn)))
                    if swapped is not None:  # SHOW and PRAGMA forms that list tables run as the filtered query
                        stmt, changed = swapped, True
            new, did = self.statement(stmt, res)
            changed = changed or did
            out.append(new)
        if not changed:
            return Plan(raw, False, list(self.effects.values()))
        return Plan(";\n".join(s.sql(dialect=self.dialect) for s in out), True, list(self.effects.values()))

    def statement(self, stmt: exp.Expression, res: Resolver) -> tuple[exp.Expression, bool]:
        self.hardening(stmt)
        if isinstance(stmt, exp.Alter) and re.search(r"\brename\b", stmt.sql(dialect=self.dialect), re.I):
            for t in stmt.find_all(exp.Table):
                if self.restricted_match(t, res):
                    raise _deny(f"renaming {self.pretty(t)} or its columns is not allowed because a data policy that applies to you is attached to it by name")
        if isinstance(stmt, (exp.Update, exp.Delete, exp.Merge)):
            for t in stmt.find_all(exp.Table):
                if self.restricted_match(t, res):
                    raise _deny(f"{type(stmt).__name__.upper()} on {self.pretty(t)} is not allowed because the table has a row filter or column mask that applies to you")
            return stmt, False
        if isinstance(stmt, exp.Command):
            return self.command(stmt, res)
        if isinstance(stmt, exp.Create):
            kind = (stmt.args.get("kind") or "").upper()
            if kind not in _CREATE_KINDS_OK and self.index.active:
                raise _deny(f"CREATE {kind} is not allowed while data policies apply to you")
        root = _query_root(stmt)
        if root is None:
            if isinstance(stmt, _PASS_THROUGH) or isinstance(stmt, (exp.Insert, exp.Create)):
                return self.unreached(stmt, res, set()), False
            if self.mentions_restricted(stmt):
                raise _deny("this statement could not be checked against data policies and it refers to a restricted table")
            return stmt, False
        changed = self.rewrite_query(root, res)
        self.unreached(stmt, res, self.visited)
        return stmt, changed

    def command(self, stmt: exp.Command, res: Resolver) -> tuple[exp.Expression, bool]:
        text = str(stmt.this or "").lower()
        expr_text = stmt.sql(dialect=self.dialect)
        first = text.split()[0] if text.split() else ""
        if first in _COMMAND_DENIED:
            raise _deny(f"{first.upper()} is not allowed while data policies apply to you")
        m = re.match(r"\s*explain\s+(analyze\s+|verbose\s+)?(.*)$", expr_text, re.I | re.S)
        if m:
            inner = _Rewriter(self.inner, self.dialect, self.index, self.depth, self.guard).run(m.group(2))
            for e in inner.effects:
                self.effects.setdefault(e.fqn, e)
            if not inner.changed:
                return stmt, False
            return exp.Command(this="EXPLAIN", expression=exp.Literal.string(inner.sql)), True
        if first in ("set", "use", "show", "describe", "pragma", "reset", "begin", "commit", "rollback"):
            return stmt, False
        if self.mentions_restricted(stmt):
            raise _deny("this statement could not be checked against data policies and it refers to a restricted table")
        return stmt, False

    def mentions_restricted(self, stmt: exp.Expression) -> bool:
        return _mentions(stmt.sql(dialect=self.dialect), self.dialect, self.names)

    # -- hardening: constructs that read outside the table abstraction --

    def hardening(self, stmt: exp.Expression) -> None:
        if not (self.index.active or self.guard):
            return
        for node in stmt.walk():
            if isinstance(node, (exp.Attach, exp.Detach, exp.Install)):
                raise _deny(f"{type(node).__name__.upper()} is not allowed while data policies apply to you")
            if isinstance(node, exp.Copy):
                self.check_copy(node)
            if isinstance(node, exp.Table):
                self.check_table_source(node)
            elif isinstance(node, exp.Func):
                name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
                if name in _DENIED_FUNCS:
                    raise _deny(f"function {name}() reads data outside the catalog and is not allowed while data policies apply to you")
                if _FILE_READER_NAMES.match(name) and not (isinstance(node.parent, exp.Table) and node.parent.this is node):  # a table source is checked with its Table
                    self.check_file_reader(node, name)

    def check_table_source(self, t: exp.Table) -> None:
        if self.guard is not None and self.dialect == "duckdb":
            why = catalog_views.is_denied(t)
            if why:
                raise _refuse(why)
        src = t.this
        if isinstance(src, exp.Identifier):
            name = src.name
            if "/" in name or re.search(r"\.(parquet|csv|json|jsonl|ndjson|db|duckdb|sqlite|arrow|xlsx?)$", name, re.I):
                raise _deny("querying files by path is not allowed while data policies apply to you")
            if name.lower() in _STAT_TABLES:
                raise _deny(f"{name} exposes column statistics and is not allowed while data policies apply to you")
            if self.dialect == "spark" and (t.db or "").lower() in _FILE_FORMAT_SCHEMES:
                raise _deny("querying files by path is not allowed while data policies apply to you")
            return
        if isinstance(src, exp.Func):
            name = (src.name if isinstance(src, exp.Anonymous) else src.sql_name()).lower()
            if name in _DENIED_FUNCS:
                raise _deny(f"table function {name}() reads data outside the catalog and is not allowed while data policies apply to you")
            if isinstance(src, _FILE_READERS) or _FILE_READER_NAMES.match(name):
                self.check_file_reader(src, name)
                return
            if not (isinstance(src, (exp.GenerateSeries, exp.ExplodingGenerateSeries, exp.Unnest, exp.Explode)) or _ALLOWED_TABLE_FUNCS.match(name)):
                raise _deny(f"table function {name}() is not allowed while data policies apply to you")

    def check_file_reader(self, fn: exp.Func, name: str) -> None:
        """A file reader reads inside catalog volumes only, and only where the person holds READ VOLUME on the volume the path lies in. The file name must be a literal."""
        arg = fn.args.get("this") if isinstance(fn.args.get("this"), exp.Expression) else next(iter(fn.args.get("expressions") or []), None)  # `this` for read_csv, the list for the others
        path = arg.name if isinstance(arg, exp.Literal) and arg.is_string else ""
        if not path or _FOLLOWING_READERS.match(name):
            raise _deny(f"{name}() may only read files inside catalog volumes while data policies apply to you")
        self.volume_access(f"{name}()", path, write=False, what="read")

    def check_copy(self, node: exp.Copy) -> None:
        """COPY (query) TO 'file': allowed for DuckDB when the file is inside a volume the person holds WRITE VOLUME on. Everything else COPY does (a table as the source,
        loading a file, a list of files, options that name files) is refused: it reads or writes where the path alone does not say."""
        files, params, creds = node.args.get("files") or [], node.args.get("params") or [], node.args.get("credentials")
        target = files[0] if len(files) == 1 else None
        if (self.dialect != "duckdb" or node.args.get("kind") or not isinstance(node.this, exp.Subquery) or not (isinstance(target, exp.Literal) and target.is_string)
                or (isinstance(creds, exp.Expression) and any(creds.args.values()))
                or any(not (isinstance(p, exp.CopyParameter) and p.name.lower() in _COPY_OPTIONS) for p in params)):
            raise _deny("COPY is not allowed while data policies apply to you, except COPY (SELECT ...) TO 'file' into a volume you may write, with plain format options")
        self.volume_access("COPY", target.name, write=True, what="write")

    def volume_access(self, label: str, path: str, *, write: bool, what: str) -> None:
        """The volume `path` lies in must be one the person may read (READ VOLUME) or write (WRITE VOLUME): the question the volume routes ask the resolver."""
        try:
            fqn = volume_paths.locate(path, write=write)
        except volume_paths.NotInVolume as e:
            raise _deny(f"{label} may only {what} files inside catalog volumes while data policies apply to you: {e}") from None
        level, privilege = ("CAN_EDIT", "WRITE VOLUME") if write else ("CAN_READ", "READ VOLUME")
        why = (self.guard or table_access.Guard(self.index.ident)).refusal_for("table", fqn, level, privilege, "volume")
        if why:
            raise _refuse(why)

    # -- queries --

    def catalog_listing(self, t: exp.Table) -> bool:
        """A reference to information_schema or a DuckDB catalog function, for a person table access limits, becomes the rows they may see (governance/catalog_views.py)."""
        if self.guard is None or self.dialect != "duckdb":
            return False
        source = catalog_views.source_of(t)
        if source is None:
            return False
        t.replace(catalog_views.filtered(t, source, self.visible))
        return True

    def rewrite_query(self, root: exp.Expression, res: Resolver) -> bool:
        self.visited = set()
        changed = False
        try:
            scopes = list(traverse_scope(root))
        except Exception:  # noqa: BLE001 - sqlglot raises several unrelated types on constructs it cannot scope
            if self.mentions_restricted(root):
                raise _deny("this query could not be analysed and it refers to a restricted table")
            return False
        for scope in scopes:
            for t in list(scope.tables):
                self.visited.add(id(t))
                if id(t) in self.safe or _is_cte_ref(t, scope):
                    continue
                if self.catalog_listing(t):
                    changed = True
                    continue
                if not isinstance(t.this, exp.Identifier):
                    continue
                if self.restrict(t, res):
                    changed = True
        return changed

    def unreached(self, stmt: exp.Expression, res: Resolver, visited: set[int]) -> exp.Expression:
        """Fail closed on any restricted table reference the scope walk did not cover (macro bodies, exotic statements)."""
        target = stmt.args.get("this") if isinstance(stmt, (exp.Insert, exp.Create)) else None
        skip = {id(n) for n in target.find_all(exp.Table)} if target is not None and not isinstance(target, exp.Query) else set()
        if isinstance(stmt, _PASS_THROUGH):
            return stmt
        for t in stmt.find_all(exp.Table):
            if id(t) in visited or id(t) in self.safe or id(t) in skip or not isinstance(t.this, exp.Identifier):
                continue
            if self.restricted_match(t, res):
                raise _deny(f"{self.pretty(t)} is referenced in a place data policies cannot rewrite")
        return stmt

    def restricted_match(self, t: exp.Table, res: Resolver) -> str | None:
        hits = [c for c in res.candidates(t, self.restricted) if c in self.restricted]
        if len(hits) > 1:
            raise _deny(f"{self.pretty(t)} is ambiguous between {', '.join(sorted(hits))}; qualify it with catalog and schema")
        return hits[0] if hits else None

    @staticmethod
    def pretty(t: exp.Table) -> str:
        return ".".join(p for p in (t.catalog, t.db, t.name) if p)

    def restrict(self, t: exp.Table, res: Resolver) -> bool:
        fqn = self.restricted_match(t, res)
        if fqn is None:
            return self.expand_view(t, res)
        filters = self.index.filters.get(fqn, [])
        masks = self.index.masks_for(fqn)
        cols = table_columns(self.inner, self.dialect, fqn)
        if masks and not cols:
            raise _deny(f"the columns of {fqn} could not be read, so its column masks cannot be applied")
        inner_t = t.copy()
        inner_t.set("alias", None)
        pivots = inner_t.args.pop("pivots", None)
        self.safe.add(id(inner_t))
        projection: list[exp.Expression] = []
        effect = self.effects.setdefault(fqn, Effect(fqn))
        for name, ctype in cols:
            chain = masks.get(name.lower())
            if not chain:
                projection.append(exp.column(name, quoted=True))
                continue
            node: exp.Expression = exp.column(name, quoted=True)
            for m in chain:
                node = self.apply_mask(m, name, ctype, node)
                effect.masks.append({"column": name, "policy": m["name"], "kind": m["mask"]["kind"], "id": m["id"]})
            projection.append(exp.alias_(node, name, quoted=True))
        select = exp.select(*projection or [exp.Star()]).from_(inner_t)
        for f in filters:
            pred = dp.bind_identity(dp.parse_condition_sql(f["predicate"], self.dialect), self.index.ident)
            select = select.where(exp.paren(pred), copy=False)
            effect.filters.append({"policy": f["name"], "predicate": f["predicate"], "id": f["id"]})
        alias = t.args.get("alias") or exp.TableAlias(this=exp.to_identifier(t.name))
        sub = exp.Subquery(this=select, alias=alias.copy())
        if pivots:
            sub.set("pivots", pivots)
        t.replace(sub)
        return True

    def apply_mask(self, mask: dict[str, Any], column: str, ctype: str, current: exp.Expression) -> exp.Expression:
        expr = dp.mask_expression(mask["mask"], column, ctype, self.dialect, self.index.ident)
        # Chained masks (a column mask plus a tag mask) compose: each sees the previous output as the column.
        return expr.transform(lambda n: current.copy() if isinstance(n, exp.Column) and n.name == column and not n.table else n)

    def expand_view(self, t: exp.Table, res: Resolver) -> bool:
        """A view built over restricted tables would otherwise run with its definer's rights. Inline it so its tables are rewritten too."""
        if self.depth >= MAX_VIEW_DEPTH or self.defaults.catalog is None:
            return False
        parts = [p.lower() for p in (t.catalog, t.db, t.name) if p]
        if len(parts) == 3:
            cands = [".".join(parts)]
        elif len(parts) == 2:
            cands = [f"{res.catalog}.{parts[0]}.{parts[1]}"]
        else:
            cands = [f"{res.catalog}.{s}.{parts[0]}" for s in res.schemas]
        for fqn in cands:
            body = view_sql(self.inner, self.dialect, fqn)
            if not body:
                continue
            try:
                parsed = sqlglot.parse_one(body, read=self.dialect)
            except sqlglot.errors.SqlglotError:
                if _mentions(body, self.dialect, self.names):
                    raise _deny(f"view {fqn} refers to a restricted table and its definition could not be analysed")
                return False
            query = _query_root(parsed)
            if query is None:
                return False
            vres = Resolver(self.dialect, self.defaults, fqn.split(".")[0], [fqn.split(".")[1]])
            sub = _Rewriter(self.inner, self.dialect, self.index, self.depth + 1)
            if not sub.rewrite_query(query, vres):
                return False
            for e in sub.effects.values():
                self.effects.setdefault(e.fqn, e)
            self.safe |= sub.safe
            self.visited |= sub.visited
            alias = t.args.get("alias") or exp.TableAlias(this=exp.to_identifier(t.name))
            t.replace(exp.Subquery(this=query, alias=alias.copy()))
            return True
        return False


def plan(sql: str, inner: Any, engine_name: str, ident: Identity, snap: dict[str, Any] | None = None) -> Plan:
    """Rewrite `sql` for `ident`. Returns it unchanged when no policy restricts the principal."""
    if "@" in sql:  # Delta's shorthand t@v3 is only a name suffix to the SQL parser: spell it out so the table is found and its policies and grants apply
        from app.lake.sqlrewrite import expand_at_syntax
        sql = expand_at_syntax(sql)
    from app.lake import delta_sql  # local: it imports pyarrow and the lake registry
    if engine_name in ("duckdb", "uc") and delta_sql.owns(sql):  # DESCRIBE HISTORY and DETAIL, SHOW TBLPROPERTIES, SHOW CREATE TABLE, OPTIMIZE, VACUUM, RESTORE: the handler asks the resolver for SELECT or MODIFY and refuses a table a policy applies to
        return Plan(sql, False)
    original = sql
    sql, relations = system_tables.substitute(sql, engine_name, ident)  # system.access.audit: the caller's snapshot as a relation (audit.read), a clear error for anyone else or any other engine
    swapped = sql != original
    if dialect_for(engine_name) == "duckdb":  # information_schema views DuckDB lacks (catalogs, table_privileges, volumes, routines ...): literal rows for this person
        sql, replaced = info_views.substitute(sql, inner, engine_name, ident)
        swapped = swapped or replaced
    index = Index(ident, snap or store.snapshot())
    guard = table_access.Guard.for_identity(ident, engine_name)
    if not index.active and guard is None:
        return Plan(sql, swapped, relations=relations)
    dialect = dialect_for(engine_name)
    if dialect is None:
        # No rewrite exists for this engine (ClickHouse via chDB), and its file(), url() and s3() functions reach files by wildcard path
        # without naming any table, so a name check cannot make it safe: a principal that any policy or table grant restricts may not use the engine.
        raise _deny(f"engine {engine_name} cannot enforce data policies or table grants, so it is not available to you while data policies apply to you")
    planned = _Rewriter(inner, dialect, index, guard=guard).run(sql)
    planned.relations = relations
    return Plan(planned.sql, True, planned.effects, relations) if swapped and not planned.changed else planned


def is_restricted(fqn: str, ident: Identity) -> bool:
    """True when a row filter or column mask (by column or by tag) applies to `ident` on the table `catalog.schema.name`.
    For code that reads a table's files or metadata directly (Delta change feed, history, merge) and so cannot be rewritten."""
    return fqn.lower() in Index(ident, store.snapshot()).restricted()


_CREATED = re.compile(r"(?:^|;)\s*create\s+(?:or\s+replace\s+)?(table|view|schema)\s+(?:if\s+not\s+exists\s+)?((?:\"[^\"]+\"|`[^`]+`|[\w\-]+)(?:\.(?:\"[^\"]+\"|`[^`]+`|[\w\-]+)){0,2})", re.I)


_NAME = r"(?:\"[^\"]+\"|`[^`]+`|[\w\-]+)(?:\.(?:\"[^\"]+\"|`[^`]+`|[\w\-]+)){0,2}"
_DROPPED = re.compile(rf"(?:^|;)\s*drop\s+(table|view|schema|database|catalog|volume|function)\s+(if\s+exists\s+)?({_NAME}(?:\s*,\s*{_NAME})*)", re.I)


class Dropped(NamedTuple):
    """An object a DROP statement names: its kind (`table`, `view`, `schema`, `catalog`, `volume`, `function`), its lower-cased full name and whether it said IF EXISTS."""
    kind: str
    fqn: str
    if_exists: bool


def dropped_objects(sql: str, inner: Any, engine_name: str) -> list[Dropped]:
    """The objects the DROP statements of `sql` name, with names completed from the session defaults (the way `record_creations` completes them). Statements the parser cannot place
    are left out. Nothing is decided here: `governance.drop_cleanup` checks that an object existed and is gone before it removes what was stored about it."""
    if "drop" not in sql.lower() or (dialect := dialect_for(engine_name)) is None:
        return []
    defaults = _defaults(inner, dialect)
    out: list[Dropped] = []
    for kind, if_exists, names in _DROPPED.findall(sql):
        kind = "schema" if kind.lower() == "database" else kind.lower()
        for name in re.findall(_NAME, names):
            parts = [p.strip('"`').lower() for p in re.findall(r"\"[^\"]+\"|`[^`]+`|[^.]+", name)]
            if kind == "catalog":
                fqn = parts[0] if len(parts) == 1 else None
            elif kind == "schema":
                parts = ([defaults.catalog] if len(parts) == 1 and defaults.catalog else []) + parts
                fqn = ".".join(parts) if len(parts) == 2 else None
            elif len(parts) == 3:
                fqn = ".".join(parts)
            elif defaults.catalog and defaults.schemas:
                fqn = ".".join([defaults.catalog, *(parts if len(parts) == 2 else [defaults.schemas[0], *parts])])
            else:
                fqn = None
            if fqn:
                out.append(Dropped(kind, fqn, bool(if_exists)))
    return out


def record_creations(sql: str, inner: Any, engine_name: str, ident: Identity) -> None:
    """The person who ran a CREATE TABLE, VIEW or SCHEMA statement owns what it made (an existing owner is kept), so table access lets them read their own tables.
    Temporary tables are not stored objects and are left out by the pattern."""
    if ident.anonymous or not ident.principal_id or "create" not in sql.lower():
        return
    dialect = dialect_for(engine_name)
    if dialect is None:
        return
    defaults = _defaults(inner, dialect)
    for kind, name in _CREATED.findall(sql):
        parts = [p.strip('"`').lower() for p in re.findall(r"\"[^\"]+\"|`[^`]+`|[^.]+", name)]
        if kind.lower() == "schema":
            parts = ([defaults.catalog] if len(parts) == 1 and defaults.catalog else []) + parts
            fqn = ".".join(parts[:2]) if len(parts) == 2 else None
        elif len(parts) == 3:
            fqn = ".".join(parts)
        elif defaults.catalog and defaults.schemas:
            fqn = ".".join([defaults.catalog, *(parts if len(parts) == 2 else [defaults.schemas[0], *parts])])
        else:
            fqn = None
        if fqn:
            catalog_store.set_owner_if_new(fqn, ident.username)
