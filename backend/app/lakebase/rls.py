# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Row-level security for the Data API: helper functions, policy listing, policy templates and RLS switches.

PostgREST puts the claims of the verified JWT into the setting `request.jwt.claims` (JSON) for each request. The functions installed in the schema
`lakebase_api` of the served database read it, so a policy can say who may see a row:

    lakebase_api.claims()          all claims as jsonb ({} outside a Data API request)
    lakebase_api.claim(name)       one claim as text
    lakebase_api.uid()             claim `sub`: the id of the workspace person (or service principal) behind the request
    lakebase_api.tenant()          claim `tenant`: the person's group (see restproxy.CLAIMS)
    lakebase_api.workspace_role()  claim `workspace_role`: the person's primary workspace role
    lakebase_api.workspace_roles() claim `roles` as text[]: all their workspace roles

Outside the Data API (an administrator in psql) the claims are empty, so a policy built on them matches no rows.

Templates build `CREATE POLICY` from validated parts with `psycopg.sql` (identifiers quoted, values as literals); only the `custom` template takes raw SQL
expressions, and it refuses a semicolon so one statement cannot become two. Every route here needs `engines.manage`, and `preview` returns the exact SQL.
"""
import hashlib
import re
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql

from app.lakebase.errors import Conflict, LakebaseError, NotFound

HELPER_SCHEMA = "lakebase_api"
HELPER_LOCK_KEY = "lakebase_api_helpers"
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
COMMANDS = ("ALL", "SELECT", "INSERT", "UPDATE", "DELETE")
USING_COMMANDS = ("ALL", "SELECT", "UPDATE", "DELETE")
CHECK_COMMANDS = ("ALL", "INSERT", "UPDATE")
TEMPLATE_IDS = ("owner", "tenant", "role", "custom")
MAX_POLICY_ROLES = 50
MAX_ROLE_VALUES = 50
MAX_ROLE_VALUE_LENGTH = 100
MAX_EXPRESSION_LENGTH = 2000
TEMP_PREFIX = "_lbapi_tmp_"

TEMPLATES: list[dict[str, Any]] = [
    {"id": "owner", "label": "Owner only", "needs": ["column"],
     "description": "A person sees and changes only the rows whose column holds their own workspace id (the claim sub). The column is compared as text."},
    {"id": "tenant", "label": "Same tenant", "needs": ["column"],
     "description": "A person sees and changes only the rows whose column equals their tenant claim (their group). The column is compared as text."},
    {"id": "role", "label": "By workspace role", "needs": ["role_values"],
     "description": "Everyone whose primary workspace role is in the list may see and change the rows; everyone else sees none."},
    {"id": "custom", "label": "Custom expression", "needs": ["using", "check"],
     "description": "Your own SQL expressions for USING and WITH CHECK. The exact statement is shown before it runs."},
]

HELPERS = (
    "create schema if not exists lakebase_api",
    "create or replace function lakebase_api.claims() returns jsonb language sql stable as "
    "$$ select coalesce(nullif(current_setting('request.jwt.claims', true), '')::jsonb, '{}'::jsonb) $$",
    "create or replace function lakebase_api.claim(name text) returns text language sql stable as $$ select lakebase_api.claims() ->> name $$",
    "create or replace function lakebase_api.uid() returns text language sql stable as $$ select lakebase_api.claim('sub') $$",
    "create or replace function lakebase_api.tenant() returns text language sql stable as $$ select lakebase_api.claim('tenant') $$",
    "create or replace function lakebase_api.workspace_role() returns text language sql stable as $$ select lakebase_api.claim('workspace_role') $$",
    "create or replace function lakebase_api.workspace_roles() returns text[] language sql stable as "
    "$$ select coalesce(array(select jsonb_array_elements_text(lakebase_api.claims() -> 'roles')), '{}'::text[]) $$",
    "grant usage on schema lakebase_api to public",
)


def install_helpers(conn: psycopg.Connection) -> None:
    """Create or refresh the helper schema and functions (idempotent; serialised so two callers cannot collide)."""
    with conn.transaction():
        conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (HELPER_LOCK_KEY,))
        for statement in HELPERS:
            conn.execute(statement)  # type: ignore[arg-type]


def _ident(value: str, what: str) -> str:
    if not isinstance(value, str) or not NAME.match(value):
        raise LakebaseError(f"{what} must start with a letter or underscore and use only letters, digits and underscores (63 characters at most).", code="invalid_name")
    return value


def table_state(conn: psycopg.Connection, schema: str, table: str) -> dict[str, Any]:
    """{oid, rls, force, owner, columns} of an ordinary or partitioned table; NotFound otherwise."""
    _ident(schema, "The schema name")
    _ident(table, "The table name")
    row = conn.execute("select c.oid, c.relrowsecurity as rls, c.relforcerowsecurity as force, pg_get_userbyid(c.relowner) as owner from pg_class c "
                       "join pg_namespace n on n.oid = c.relnamespace where n.nspname = %s and c.relname = %s and c.relkind in ('r', 'p')", (schema, table)).fetchone()
    if not row:
        raise NotFound(f"The table {schema}.{table} does not exist.", code="table_not_found")
    columns = conn.execute("select attname as name, format_type(atttypid, atttypmod) as type from pg_attribute where attrelid = %s and attnum > 0 and not attisdropped order by attnum",
                           (row["oid"],)).fetchall()
    return {**row, "columns": columns}


def list_policies(conn: psycopg.Connection, schema: str, table: str) -> list[dict[str, Any]]:
    rows = conn.execute("select policyname as name, permissive, roles::text[] as roles, cmd as command, qual as using, with_check as \"check\" "
                        "from pg_policies where schemaname = %s and tablename = %s order by policyname", (schema, table)).fetchall()
    return [{**r, "permissive": r["permissive"] == "PERMISSIVE"} for r in rows]


@dataclass(frozen=True)
class PolicySpec:
    name: str
    command: str
    permissive: bool
    roles: tuple[str, ...]
    using: sql.Composable | None
    check: sql.Composable | None


def _expression(value: str | None, what: str) -> sql.Composable | None:
    if value is None or not value.strip():
        return None
    if len(value) > MAX_EXPRESSION_LENGTH or "\x00" in value or ";" in value:
        raise LakebaseError(f"The {what} expression must be at most {MAX_EXPRESSION_LENGTH} characters and cannot contain a semicolon.", code="invalid_expression")
    return sql.SQL(value.strip())


def _compare(column: str, function: str) -> sql.Composable:
    return sql.SQL("({})::text = (select lakebase_api.{}())").format(sql.Identifier(column), sql.SQL(function))


def build_policy(template: str, *, name: str, command: str, permissive: bool, roles: list[str], columns: list[str], column: str | None, role_values: list[str] | None,
                 using: str | None, check: str | None) -> PolicySpec:
    """Validate the parts of one policy and assemble its expressions. `columns` are the table's column names."""
    _ident(name, "The policy name")
    if name.startswith(TEMP_PREFIX):
        raise LakebaseError(f"Policy names cannot start with {TEMP_PREFIX}.", code="invalid_name")
    if command not in COMMANDS:
        raise LakebaseError(f"The command must be one of {', '.join(COMMANDS)}.", code="invalid_command")
    if len(roles) > MAX_POLICY_ROLES:
        raise LakebaseError(f"A policy can name at most {MAX_POLICY_ROLES} roles.", code="invalid_roles")
    for r in roles:
        _ident(r, "A role name")
    if template not in TEMPLATE_IDS:
        raise LakebaseError(f"The template must be one of {', '.join(TEMPLATE_IDS)}.", code="invalid_template")
    if template in ("owner", "tenant"):
        if column not in columns:
            raise LakebaseError(f"The table has no column {column!r}. Choose one of its columns.", code="invalid_column")
        assert column is not None
        expr: sql.Composable | None = _compare(column, "uid" if template == "owner" else "tenant")
        u: sql.Composable | None = expr if command in USING_COMMANDS else None
        c: sql.Composable | None = expr if command in CHECK_COMMANDS else None
    elif template == "role":
        values = role_values or []
        if not values or len(values) > MAX_ROLE_VALUES or any(not isinstance(v, str) or not v or len(v) > MAX_ROLE_VALUE_LENGTH or "\x00" in v for v in values):
            raise LakebaseError(f"Give 1 to {MAX_ROLE_VALUES} workspace role names.", code="invalid_role_values")
        literals = sql.SQL(", ").join(sql.Literal(v) for v in sorted(set(values)))
        expr = sql.SQL("(select lakebase_api.workspace_role()) = any (array[{}]::text[])").format(literals)
        u = expr if command in USING_COMMANDS else None
        c = expr if command in CHECK_COMMANDS else None
    else:
        u, c = _expression(using, "USING"), _expression(check, "WITH CHECK")
        if command in ("SELECT", "DELETE") and (u is None or c is not None):
            raise LakebaseError(f"A {command} policy needs a USING expression and no WITH CHECK expression.", code="invalid_expression")
        if command == "INSERT" and (c is None or u is not None):
            raise LakebaseError("An INSERT policy needs a WITH CHECK expression and no USING expression.", code="invalid_expression")
        if command in ("ALL", "UPDATE") and u is None and c is None:
            raise LakebaseError("Give a USING expression, a WITH CHECK expression or both.", code="invalid_expression")
    return PolicySpec(name, command, permissive, tuple(roles), u, c)


def render(schema: str, table: str, spec: PolicySpec, name: str | None = None) -> sql.Composed:
    parts: list[sql.Composable] = [sql.SQL("create policy {} on {}.{} as {} for {} to {}").format(
        sql.Identifier(name or spec.name), sql.Identifier(schema), sql.Identifier(table), sql.SQL("permissive" if spec.permissive else "restrictive"), sql.SQL(spec.command),
        sql.SQL(", ").join(sql.Identifier(r) for r in spec.roles) if spec.roles else sql.SQL("public"))]
    if spec.using is not None:
        parts.append(sql.SQL(" using ({})").format(spec.using))
    if spec.check is not None:
        parts.append(sql.SQL(" with check ({})").format(spec.check))
    return sql.Composed(parts)


def preview(schema: str, table: str, spec: PolicySpec) -> str:
    """The exact CREATE POLICY statement the create route runs."""
    return render(schema, table, spec).as_string(None)


def _definition(conn: psycopg.Connection, schema: str, table: str, name: str) -> dict[str, Any] | None:
    return conn.execute("select permissive, roles::text[] as roles, cmd, qual, with_check from pg_policies where schemaname = %s and tablename = %s and policyname = %s",
                        (schema, table, name)).fetchone()


def create_policy(conn: psycopg.Connection, schema: str, table: str, spec: PolicySpec, replace: bool) -> str:
    """Create the policy. Returns `created`, `unchanged` (the same definition exists) or `replaced`. A different policy of that name is a Conflict unless
    `replace`. The comparison is done by PostgreSQL: the new definition is created under a temporary name and compared with the stored one, all in one transaction."""
    table_state(conn, schema, table)
    with conn.transaction():
        existing = _definition(conn, schema, table, spec.name)
        if existing is None:
            conn.execute(render(schema, table, spec))
            return "created"
        tmp = TEMP_PREFIX + hashlib.sha256(spec.name.encode()).hexdigest()[:16]
        conn.execute(render(schema, table, spec, tmp))
        same = _definition(conn, schema, table, tmp) == existing
        if same:
            conn.execute(sql.SQL("drop policy {} on {}.{}").format(sql.Identifier(tmp), sql.Identifier(schema), sql.Identifier(table)))
            return "unchanged"
        if not replace:
            raise Conflict(f"A different policy named {spec.name} already exists on {schema}.{table}. Choose another name or replace it.", code="policy_exists")
        conn.execute(sql.SQL("drop policy {} on {}.{}").format(sql.Identifier(spec.name), sql.Identifier(schema), sql.Identifier(table)))
        conn.execute(sql.SQL("alter policy {} on {}.{} rename to {}").format(sql.Identifier(tmp), sql.Identifier(schema), sql.Identifier(table), sql.Identifier(spec.name)))
        return "replaced"


def drop_policy(conn: psycopg.Connection, schema: str, table: str, name: str) -> bool:
    """Drop a policy; False when there was none."""
    _ident(name, "The policy name")
    table_state(conn, schema, table)
    if _definition(conn, schema, table, name) is None:
        return False
    conn.execute(sql.SQL("drop policy {} on {}.{}").format(sql.Identifier(name), sql.Identifier(schema), sql.Identifier(table)))
    return True


def set_rls(conn: psycopg.Connection, schema: str, table: str, enabled: bool, force: bool) -> dict[str, Any]:
    """Enable or disable row-level security on the table and, only while it is enabled, make it apply to the table's owner too (FORCE). Idempotent."""
    table_state(conn, schema, table)
    target = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))
    force = force and enabled
    with conn.transaction():
        conn.execute(sql.SQL("alter table {} {} row level security").format(target, sql.SQL("enable" if enabled else "disable")))
        conn.execute(sql.SQL("alter table {} {} row level security").format(target, sql.SQL("force" if force else "no force")))
    state = table_state(conn, schema, table)
    return {"rls": state["rls"], "force": state["force"]}
