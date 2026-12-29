# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Catalog metadata on the SQL path: a person sees only the objects they may see.

Databricks filters `information_schema` by the caller's Unity Catalog privileges ("you see only the objects you have privileges to
access", sql-ref-information-schema). DuckDB's own catalog views and functions list everything in the file, so for a person that table
access limits (`table_access.Guard`) `rewrite` swaps each of them for a derived table that keeps the rows the person holds CAN_VIEW on
(the answer the catalog explorer gives) plus the engine's own system rows, and turns SHOW and PRAGMA forms that list tables into the same
filtered queries. Forms that cannot be filtered (`pg_catalog` tables, `pragma database_list`) are refused. Administrators, holders of
`catalog.admin` and workspaces whose table access limits nobody are never rewritten here (`Guard.for_identity` returns None for them).
"""
from typing import Any, NamedTuple

import sqlglot
from sqlglot import exp

from app.engines.base import EngineError
from app.governance import table_access

SYSTEM_CATALOGS = ("system", "temp")
SYSTEM_SCHEMAS = ("information_schema", "pg_catalog")


class Source(NamedTuple):
    scope: str  # what the row names: "table", "schema" or "catalog"
    columns: tuple[str, ...]  # the columns that name it, catalog first


_TABLE_COLUMNS = ("table_catalog", "table_schema", "table_name")
_CONSTRAINT_SCHEMA = ("constraint_catalog", "constraint_schema")
_DB_TABLE = ("database_name", "schema_name", "table_name")
_DB_SCHEMA = ("database_name", "schema_name")

# information_schema.<name>
INFORMATION_SCHEMA = {
    "tables": Source("table", _TABLE_COLUMNS), "columns": Source("table", _TABLE_COLUMNS), "views": Source("table", _TABLE_COLUMNS),
    "table_constraints": Source("table", _TABLE_COLUMNS), "key_column_usage": Source("table", _TABLE_COLUMNS),
    "constraint_column_usage": Source("table", _TABLE_COLUMNS), "constraint_table_usage": Source("table", _TABLE_COLUMNS),
    "schemata": Source("schema", ("catalog_name", "schema_name")),
    "referential_constraints": Source("schema", _CONSTRAINT_SCHEMA), "check_constraints": Source("schema", _CONSTRAINT_SCHEMA),
}
# DuckDB table functions that list catalog objects
FUNCTIONS = {
    "duckdb_tables": Source("table", _DB_TABLE), "duckdb_columns": Source("table", _DB_TABLE), "duckdb_constraints": Source("table", _DB_TABLE),
    "duckdb_indexes": Source("table", _DB_TABLE), "duckdb_views": Source("table", ("database_name", "schema_name", "view_name")),
    "duckdb_schemas": Source("schema", _DB_SCHEMA), "duckdb_sequences": Source("schema", _DB_SCHEMA), "duckdb_types": Source("schema", _DB_SCHEMA),
    "duckdb_functions": Source("schema", _DB_SCHEMA), "duckdb_databases": Source("catalog", ("database_name",)),
}
# Table functions that name a table by argument or list files and paths: refused for a limited person (use DESCRIBE or information_schema)
DENIED_FUNCTIONS = {"duckdb_dependencies", "pragma_table_info", "pragma_table_xinfo", "pragma_storage_info", "pragma_show", "pragma_database_list",
                    "pragma_database_size", "pragma_show_tables", "pragma_show_tables_expanded"}
# Relations of pg_catalog that list the objects of the file; a name with no schema resolves to them too
PG_CATALOG_LISTS = {"pg_tables", "pg_views", "pg_matviews", "pg_class", "pg_namespace", "pg_attribute", "pg_attrdef", "pg_database", "pg_index", "pg_indexes",
                    "pg_constraint", "pg_description", "pg_depend", "pg_sequences", "pg_type", "pg_proc", "pg_enum", "pg_roles", "pg_user", "pg_authid"}
# DuckDB's SQLite-compatibility views (main schema of the system catalog): one row per table and view of the whole file with its CREATE statement, file paths included
SQLITE_LISTS = {"sqlite_master", "sqlite_schema", "sqlite_temp_master", "sqlite_temp_schema"}
# Pragmas that name a table: allowed when the person may DESCRIBE it
_PRAGMA_NAMING_TABLE = {"table_info", "table_xinfo", "storage_info"}
_PRAGMA_DENIED = {"database_list", "database_size"}


def _lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


class Visible:
    """What one person may see, read from the engine once per statement."""

    def __init__(self, guard: table_access.Guard, inner: Any) -> None:
        self.guard, self.inner = guard, inner
        self._rows: dict[str, list[tuple[str, ...]]] = {}

    def _read(self, sql: str) -> list[tuple[str, ...]]:
        try:
            return [tuple(str(v) for v in r) for r in self.inner.execute(sql, 1_000_000).rows]
        except EngineError as e:
            raise table_access_error(f"the catalog could not be listed for you: {e}") from e

    def rows(self, scope: str) -> list[tuple[str, ...]]:
        if scope not in self._rows:
            skip_c, skip_s = ", ".join(map(_lit, SYSTEM_CATALOGS)), ", ".join(map(_lit, SYSTEM_SCHEMAS))
            if scope == "table":
                found = self._read(f"select table_catalog, table_schema, table_name from information_schema.tables where table_catalog not in ({skip_c}) and table_schema not in ({skip_s})")
                self._rows[scope] = [r for r in found if self.guard.can_view("table", ".".join(r))]
            else:
                found = self._read(f"select catalog_name, schema_name from information_schema.schemata where catalog_name not in ({skip_c}) and schema_name not in ({skip_s})")
                if scope == "schema":
                    self._rows[scope] = [r for r in found if self.guard.can_view("schema", ".".join(r))]
                else:
                    self._rows[scope] = [(c,) for c in sorted({r[0] for r in found}) if self.guard.can_view("catalog", c)]
        return self._rows[scope]


def table_access_error(reason: str) -> EngineError:
    from app.governance.rewrite import _refuse  # local: rewrite imports this module
    return _refuse(reason)


def _function_name(src: exp.Expression) -> str:
    return (src.name if isinstance(src, exp.Anonymous) else src.sql_name()).lower()


def source_of(t: exp.Table) -> Source | None:
    """The catalog listing a table reference names, or None for any other table."""
    src = t.this
    if isinstance(src, exp.Identifier):
        if (t.db or "").lower() == "information_schema" and (t.catalog or "").lower() in ("", *SYSTEM_CATALOGS):
            return INFORMATION_SCHEMA.get(src.name.lower())
        return None
    if isinstance(src, exp.Func):
        return FUNCTIONS.get(_function_name(src))
    return None


def is_denied(t: exp.Table) -> str | None:
    """Why a reference to a catalog listing that cannot be filtered is refused for a limited person, else None."""
    src = t.this
    if isinstance(src, exp.Identifier):
        name, db = src.name.lower(), (t.db or "").lower()
        if db == "pg_catalog" or (not db and name in PG_CATALOG_LISTS):
            return f"{name} lists every table in the file, so it is not available to you; use information_schema.tables and information_schema.columns, which show only what you may see"
        if name in SQLITE_LISTS and db in ("", "main"):
            return f"{name} lists every table and its definition in the file, so it is not available to you; use information_schema.tables and information_schema.columns, which show only what you may see"
    elif isinstance(src, exp.Func):
        name = _function_name(src)
        if name in DENIED_FUNCTIONS:
            return f"{name}() lists objects you may not be allowed to see, so it is not available to you; use DESCRIBE or information_schema.columns"
    return None


def filtered(t: exp.Table, source: Source, visible: Visible) -> exp.Subquery:
    """`t` as a derived table that keeps the rows of objects the person may see and the engine's own system rows."""
    cols = source.columns
    clauses = [f"lower({cols[0]}) in ({', '.join(map(_lit, SYSTEM_CATALOGS))})"]
    if len(cols) > 1:
        clauses.append(f"lower({cols[1]}) in ({', '.join(map(_lit, SYSTEM_SCHEMAS))})")
    rows = visible.rows(source.scope)
    if rows:
        values = ", ".join("(" + ", ".join(_lit(v) for v in r) + ")" for r in rows)
        key = cols[0] if len(cols) == 1 else "(" + ", ".join(cols) + ")"
        clauses.append(f"{key} in (select * from (values {values}))")
    inner_t = t.copy()
    inner_t.set("alias", None)
    pivots = inner_t.args.pop("pivots", None)
    select = exp.select("*").from_(inner_t).where(sqlglot.parse_one(" or ".join(clauses), read="duckdb"))
    alias = t.args.get("alias") or exp.TableAlias(this=exp.to_identifier(t.name or _function_name(t.this)))
    sub = exp.Subquery(this=select, alias=alias.copy())
    if pivots:
        sub.set("pivots", pivots)
    return sub


# ---------- SHOW and PRAGMA ----------

def _words(stmt: exp.Expression) -> list[str]:
    if isinstance(stmt, exp.Command):
        return f"{stmt.this or ''} {stmt.text('expression')}".lower().split()
    return []


def _current(res: Any) -> tuple[str, str]:
    if res.unknown or not res.catalog or not res.schemas:
        raise table_access_error("the current schema could not be followed after a change of search path, so SHOW TABLES cannot be checked against table access")
    return res.catalog, res.schemas[0]


_SHOW_TABLES = "select table_name as name from information_schema.tables where table_catalog = {c} and table_schema = {s} order by 1"
_SHOW_ALL_TABLES = ("select database_name as database, schema_name as schema, table_name as name, list(column_name order by column_index) as column_names, "
                    "list(data_type order by column_index) as column_types, (database_name = 'temp') as temporary from duckdb_columns() where not internal "
                    "group by database_name, schema_name, table_name order by 1, 2, 3")
_SHOW_SCHEMAS = ("select database_name, schema_name, (database_name = current_database() and schema_name = current_schema()) as \"current\" "
                 "from duckdb_schemas() where not internal order by 1, 2")
_SHOW_DATABASES = "select database_name from duckdb_databases() where not internal order by 1"


def statement(stmt: exp.Expression, res: Any, guard: table_access.Guard, exists: Any) -> exp.Expression | None:
    """For a SHOW or PRAGMA statement of a limited person: the filtered query that stands in for it, or None when it is unchanged.
    Raises a table access refusal for a form that lists what the person may not see."""
    def describe(name: str) -> None:
        try:
            target = sqlglot.parse_one(f"describe {name}", read="duckdb")
        except sqlglot.errors.SqlglotError:
            raise table_access_error(f"{name} is not a table name that can be checked against table access") from None
        why = guard.refusal(target, res, exists)
        if why:
            raise table_access_error(why)

    def replace(sql: str) -> exp.Expression:
        return sqlglot.parse_one(sql, read="duckdb")

    if isinstance(stmt, exp.Show):
        what = str(stmt.this or "").lower()
        if what == "tables":
            source = stmt.args.get("from_")
            if isinstance(source, exp.Table):
                catalog, schema = (source.db, source.name) if source.db else (_current(res)[0], source.name)
            else:
                catalog, schema = _current(res)
            return replace(_SHOW_TABLES.format(c=_lit(catalog), s=_lit(schema)))
        if what == "all tables":
            return replace(_SHOW_ALL_TABLES)
        raise table_access_error(f"SHOW {what.upper()} cannot be checked against table access; use information_schema")
    if isinstance(stmt, exp.Command):
        words = _words(stmt)
        if words and words[0] == "show":
            rest = words[1:]
            if rest == ["schemas"] or rest == ["databases"]:
                return replace(_SHOW_SCHEMAS if rest == ["schemas"] else _SHOW_DATABASES)
            if len(rest) == 1 and rest[0] not in ("tables", "all"):
                describe(stmt.text("expression").strip())  # SHOW <table> is DESCRIBE
                return None
            raise table_access_error("this SHOW statement cannot be checked against table access; use information_schema")
        return None
    if isinstance(stmt, exp.Pragma):
        target = stmt.this
        name = (target.name if isinstance(target, (exp.Anonymous, exp.Column)) else "").lower()  # `pragma name(args)` and `pragma name`; `pragma name = value` sets an option
        args = target.expressions if isinstance(target, exp.Anonymous) else []
        if name == "show_tables":
            return replace(_SHOW_TABLES.format(c=_lit(_current(res)[0]), s=_lit(_current(res)[1])))
        if name == "show_tables_expanded":
            return replace(_SHOW_ALL_TABLES)
        if name in _PRAGMA_DENIED:
            raise table_access_error(f"PRAGMA {name} lists the files and catalogs of the server, so it is not available to you")
        if name in _PRAGMA_NAMING_TABLE:
            if not args or not isinstance(args[0], exp.Literal):
                raise table_access_error(f"PRAGMA {name} needs the table name as a quoted string so it can be checked against table access")
            describe(args[0].name)
    return None
