# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The information_schema views DuckDB does not have: catalogs, catalog_privileges, schema_privileges, table_privileges, volumes, volume_privileges and routines.

Column names and order are Databricks' (docs.databricks.com/gcp/en/sql/language-manual/information-schema/<view>). Each reference to one of these views
(`information_schema.x`, `system.information_schema.x`, `<catalog>.information_schema.x`) becomes a derived table of literal rows computed for the person running
the statement, so aliases, joins, WHERE and every other clause work on it as on a stored view, and nothing reads another person's rows.

Visibility is the one of `information_schema.tables` and `schemata` (`catalog_views`): a catalog, schema or table the person may see (`table_access.Guard.can_view`);
everybody is shown everything the engine lists when table access does not limit them. Volumes and functions follow their schema, as in the explorer tree.
Privilege rows follow the Permissions tab (`routers/catalog.grants_get`): the owner, an owner of a container, a holder of MANAGE or READ METADATA and an administrator
see every grant on an object they can see, anyone else only grants made to them, to a group of theirs or to `account users`. A grant on a catalog or schema is also a
row of every object below it with `inherited_from` naming where it was made (a catalog's `inherited_from` is NULL for a direct grant).

What is not recorded here is NULL: nobody is recorded as the grantor of a grant, the creator of an object or the person who last altered it. `is_grantable` is always
'NO' (Databricks: reserved for future use).
"""
from datetime import datetime
from typing import Any, NamedTuple

import sqlglot
from sqlglot import exp

from app.auth import data_access, rbac
from app.engines.base import EngineError
from app.governance import table_access
from app.governance.context import Identity
from app.stores import catalog as store

MAX_ROWS = 20_000  # one statement builds at most this many rows of a view: inherited grants multiply by the objects below them
_SYSTEM_CATALOGS = ("system", "temp")
_SYSTEM_SCHEMAS = ("information_schema", "pg_catalog")
_LEVEL_KINDS = ("catalog", "schema", "table")


class View(NamedTuple):
    columns: tuple[tuple[str, str], ...]  # (name, DuckDB type), in Databricks' order
    catalog_column: str  # the column a `<catalog>.information_schema.x` reference filters on


_S, _T, _I = "varchar", "timestamp", "integer"
_PRIV = (("grantor", _S), ("grantee", _S))
_TAIL = (("privilege_type", _S), ("is_grantable", _S), ("inherited_from", _S))

VIEWS: dict[str, View] = {
    "catalogs": View((("catalog_name", _S), ("catalog_owner", _S), ("comment", _S), ("created", _T), ("created_by", _S), ("last_altered", _T), ("last_altered_by", _S)), "catalog_name"),
    "catalog_privileges": View((*_PRIV, ("catalog_name", _S), *_TAIL), "catalog_name"),
    "schema_privileges": View((*_PRIV, ("catalog_name", _S), ("schema_name", _S), *_TAIL), "catalog_name"),
    "table_privileges": View((*_PRIV, ("table_catalog", _S), ("table_schema", _S), ("table_name", _S), *_TAIL), "table_catalog"),
    "volumes": View((("volume_catalog", _S), ("volume_schema", _S), ("volume_name", _S), ("volume_type", _S), ("volume_owner", _S), ("comment", _S), ("created", _T), ("created_by", _S),
                     ("last_altered", _T), ("last_altered_by", _S), ("storage_location", _S)), "volume_catalog"),
    "volume_privileges": View((*_PRIV, ("volume_catalog", _S), ("volume_schema", _S), ("volume_name", _S), *_TAIL), "volume_catalog"),
    "routines": View((("specific_catalog", _S), ("specific_schema", _S), ("specific_name", _S), ("routine_catalog", _S), ("routine_schema", _S), ("routine_name", _S), ("routine_type", _S),
                      ("data_type", _S), ("full_data_type", _S), ("character_maximum_length", _I), ("character_octet_length", _S), ("numeric_precision", _I),
                      ("numeric_precision_radix", _I), ("numeric_scale", _I), ("datetime_precision", _I), ("interval_type", _S), ("interval_precision", _I),
                      ("maximum_cardinality", _I), ("routine_body", _S), ("routine_definition", _S), ("external_name", _S), ("external_language", _S), ("parameter_style", _S),
                      ("is_deterministic", _S), ("sql_data_access", _S), ("is_null_call", _S), ("sql_path", _S), ("security_type", _S), ("as_locator", _S), ("comment", _S),
                      ("created", _T), ("created_by", _S), ("last_altered", _T), ("last_altered_by", _S)), "specific_catalog"),
}


def mentions(sql: str) -> bool:
    low = sql.lower()
    return "information_schema" in low and any(name in low for name in VIEWS)


def substitute(sql: str, inner: Any, engine_name: str, ident: Identity) -> tuple[str, bool]:
    """`sql` with every reference to one of the views replaced by the rows `ident` may see, and whether anything was replaced. Text sqlglot cannot parse is left to the
    engine, which reports DuckDB's own error."""
    if not mentions(sql):
        return sql, False
    try:
        stmts = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except sqlglot.errors.SqlglotError:
        return sql, False
    found = [(t, VIEWS[t.name.lower()]) for s in stmts for t in s.find_all(exp.Table) if _is_view(t)]
    if not found:
        return sql, False
    world = _World(inner, engine_name, ident)
    for t, view in found:
        rows = world.rows(t.name.lower())
        catalog = (t.catalog or "").lower()
        if catalog and catalog not in _SYSTEM_CATALOGS:  # a catalog's own information_schema describes that catalog only
            at = [name for name, _ in view.columns].index(view.catalog_column)
            rows = [r for r in rows if str(r[at]).lower() == catalog]
        alias = t.args.get("alias") or exp.TableAlias(this=exp.to_identifier(t.name))
        t.replace(exp.Subquery(this=_derived(view, rows), alias=alias.copy()))
    return ";\n".join(s.sql(dialect="duckdb") for s in stmts), True


def _is_view(t: exp.Table) -> bool:
    return isinstance(t.this, exp.Identifier) and t.name.lower() in VIEWS and (t.db or "").lower() == "information_schema"


def _lit(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, datetime):
        return f"'{value.isoformat(sep=' ')}'"
    return "'" + str(value).replace("'", "''") + "'"


def _derived(view: View, rows: list[tuple[Any, ...]]) -> exp.Expression:
    names = [n for n, _ in view.columns]
    if not rows:
        text = "select " + ", ".join(f"cast(null as {t}) as {n}" for n, t in view.columns) + " where false"
    else:
        body = ", ".join("(" + ", ".join(_lit(v) for v in r) + ")" for r in rows)
        text = ("select " + ", ".join(f"try_cast(c{i} as {t}) as {n}" for i, (n, t) in enumerate(view.columns)) + " from (values " + body
                + ") as v(" + ", ".join(f"c{i}" for i in range(len(names))) + ")")
    return sqlglot.parse_one(text, read="duckdb")


class _World:
    """Everything the views are built from, read at most once per statement."""

    def __init__(self, inner: Any, engine_name: str, ident: Identity) -> None:
        if engine_name == "uc":
            from app.lake import uc_access
            if uc_access.metastore():
                raise EngineError("information_schema.catalogs, volumes, routines and the privilege views are not available on a shared Unity Catalog metastore: use SHOW GRANTS ON an object")
        self.inner, self.engine, self.ident = inner, engine_name, ident
        self.guard = table_access.Guard.for_identity(ident, engine_name)
        self._cache: dict[str, list[tuple[Any, ...]]] = {}
        self._inventory: tuple[list[str], list[tuple[str, str]], list[tuple[str, str, str]]] | None = None
        self._grants: dict[str, list[dict[str, str]]] | None = None
        self._manage: dict[str, bool] = {}
        self._owners: dict[str, str] | None = None
        self._mine: set[str] | None = None

    # -- what exists and what the person sees --

    def _read(self, sql: str) -> list[tuple[Any, ...]]:
        try:
            return [tuple(r) for r in self.inner.execute(sql, 1_000_000).rows]
        except EngineError as e:
            raise EngineError(f"the catalog could not be listed: {e}") from e

    def _can_view(self, kind: str, fqn: str) -> bool:
        return self.guard is None or self.guard.can_view(kind, fqn)

    def inventory(self) -> tuple[list[str], list[tuple[str, str]], list[tuple[str, str, str]]]:
        """(catalogs, schemas, tables) the person may see, user objects only."""
        if self._inventory is None:
            skip_c, skip_s = ", ".join(map(_lit, _SYSTEM_CATALOGS)), ", ".join(map(_lit, _SYSTEM_SCHEMAS))
            schemas = [(str(c), str(s)) for c, s in self._read(f"select catalog_name, schema_name from information_schema.schemata where catalog_name not in ({skip_c}) and schema_name not in ({skip_s})")]
            tables = [(str(c), str(s), str(t)) for c, s, t in self._read(
                f"select table_catalog, table_schema, table_name from information_schema.tables where table_catalog not in ({skip_c}) and table_schema not in ({skip_s})")]
            catalogs = sorted({c for c, _ in schemas if self._can_view("catalog", c)})
            schemas = sorted(s for s in schemas if s[0] in catalogs and self._can_view("schema", ".".join(s)))
            seen = set(schemas)
            tables = sorted(t for t in tables if t[:2] in seen and self._can_view("table", ".".join(t)))
            self._inventory = (catalogs, schemas, tables)
        return self._inventory

    def owner(self, fqn: str) -> str:
        if self._owners is None:
            self._owners = store.all_owners()
        return self._owners.get(fqn, store.DEFAULT_OWNER)

    def sees_every_grant(self, fqn: str) -> bool:
        """Owner, owner of a container, MANAGE, READ METADATA or administrator: every grant on the object; anyone else only their own (`routers/catalog._sees_every_grant`)."""
        if fqn not in self._manage:
            pid = self.ident.principal_id
            kind = _LEVEL_KINDS[min(fqn.count("."), 2)]
            self._manage[fqn] = bool(pid) and (rbac.decide_object(pid, kind, fqn, "CAN_MANAGE").allowed or rbac.holds_privilege(pid, kind, fqn, "READ METADATA"))
        return self._manage[fqn]

    def mine(self) -> set[str]:
        if self._mine is None:
            pid = self.ident.principal_id
            self._mine = {self.ident.username.lower(), data_access.ALL_USERS, *(g.lower() for g in (rbac.group_names(pid) if pid else []))}
        return self._mine

    def grants(self) -> dict[str, list[dict[str, str]]]:
        if self._grants is None:
            by: dict[str, list[dict[str, str]]] = {}
            for g in store.all_grants():
                by.setdefault(g["fqn"], []).append(g)
            self._grants = by
        return self._grants

    def privileges(self, kind: str, fqn: str) -> list[tuple[str, str, str | None]]:
        """(grantee, privilege, where it was granted if above the object) of the grants on the catalog, schema, table or volume `fqn` and its containers that the person may see
        (a container's grant counts only when it is a privilege of this kind of object, as in Databricks); nothing for a person with no account."""
        if not self.ident.principal_id:
            return []
        from app.routers.catalog import PRIVILEGES  # local: the router imports this package
        out: list[tuple[str, str, str | None]] = []
        mine, every = self.mine(), self.sees_every_grant(fqn)
        parts = fqn.split(".")
        for obj in (".".join(parts[:i]) for i in range(1, len(parts) + 1)):
            for g in self.grants().get(obj, []):
                if (every or g["principal"].lower() in mine) and (obj == fqn or g["privilege"] in PRIVILEGES[kind]):
                    out.append((g["principal"], g["privilege"], None if obj == fqn else obj))
        return out

    def _check(self, n: int, extra: int) -> None:
        if n + extra > MAX_ROWS:
            raise EngineError(f"this view would return more than {MAX_ROWS} rows for you: grants on catalogs and schemas count once for every object below them, so grant on narrower objects")

    # -- the views --

    def rows(self, name: str) -> list[tuple[Any, ...]]:
        if name not in self._cache:
            self._cache[name] = getattr(self, f"_{name}")()
        return self._cache[name]

    def _catalogs(self) -> list[tuple[Any, ...]]:
        catalogs = self.inventory()[0]
        comments, last = store.comments_under(catalogs), store.last_modified(catalogs)
        return [(c, self.owner(c), comments.get(c), store.created_of(c), None, last.get(c), None) for c in catalogs]

    def _catalog_privileges(self) -> list[tuple[Any, ...]]:
        return [(None, who, c, priv, "NO", above) for c in self.inventory()[0] for who, priv, above in self.privileges("catalog", c)]

    def _schema_privileges(self) -> list[tuple[Any, ...]]:
        return [(None, who, c, s, priv, "NO", above) for c, s in self.inventory()[1] for who, priv, above in self.privileges("schema", f"{c}.{s}")]

    def _table_privileges(self) -> list[tuple[Any, ...]]:
        out: list[tuple[Any, ...]] = []
        for c, s, t in self.inventory()[2]:
            for who, priv, above in self.privileges("table", f"{c}.{s}.{t}"):
                self._check(len(out), 1)
                out.append((None, who, c, s, t, priv, "NO", above or "NONE"))
        return out

    def _volume_list(self) -> list[dict[str, str]]:
        schemas = set(self.inventory()[1])
        return [v for v in store.volumes_of(self.engine) if (v["catalog"], v["schema"]) in schemas]

    def _volumes(self) -> list[tuple[Any, ...]]:
        vols = self._volume_list()
        comments = store.comments_under([f"{v['catalog']}.{v['schema']}.{v['name']}" for v in vols])
        out = []
        for v in vols:
            fqn = f"{v['catalog']}.{v['schema']}.{v['name']}"
            out.append((v["catalog"], v["schema"], v["name"], "MANAGED", self.owner(fqn), comments.get(fqn), v["created_at"], None, None, None, f"/Volumes/{v['catalog']}/{v['schema']}/{v['name']}"))
        return out

    def _volume_privileges(self) -> list[tuple[Any, ...]]:
        out: list[tuple[Any, ...]] = []
        for v in self._volume_list():
            c, s, n = v["catalog"], v["schema"], v["name"]
            for who, priv, above in self.privileges("volume", f"{c}.{s}.{n}"):
                self._check(len(out), 1)
                out.append((None, who, c, s, n, priv, "NO", above))
        return out

    def _routines(self) -> list[tuple[Any, ...]]:
        if self.engine != "duckdb":
            return []
        schemas = set(self.inventory()[1])
        found = self._read("select database_name, schema_name, function_name, function_type, return_type, macro_definition, description from duckdb_functions() "
                           "where not internal and database_name not in ('system', 'temp')")
        keep = sorted(r for r in found if (str(r[0]), str(r[1])) in schemas)
        out, pid, groups = [], self.ident.principal_id, {g.lower() for g in (rbac.group_names(self.ident.principal_id) if self.ident.principal_id else [])}
        for c, s, name, kind, rtype, definition, desc in keep:
            fqn = f"{c}.{s}.{name}"
            owner = self.owner(fqn).lower()
            owned = bool(pid) and (owner in groups or owner == self.ident.username.lower() or self.sees_every_grant(f"{c}.{s}"))  # the definition is for the owner only
            table = str(kind).lower() == "table_macro"
            out.append((c, s, name, c, s, name, "FUNCTION", "TABLE" if table else rtype, "TABLE" if table else rtype, None, None, None, None, None, None, None, None, None,
                        "SQL", definition if owned else None, None, None, "SQL", "NO", "READS SQL DATA" if table else "CONTAINS SQL", "YES", None, "INVOKER", "NO", desc,
                        store.created_of(fqn), None, None, None))
        return out
