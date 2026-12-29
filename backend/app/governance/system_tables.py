# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The `system` catalog: `system.access.audit`, the audit log as a SQL table (Databricks: docs.databricks.com/gcp/en/admin/system-tables/audit-logs), the lineage tables
`system.access.table_lineage` and `system.access.column_lineage` (docs.databricks.com/gcp/en/admin/system-tables/lineage; rows and who sees which: `lineage_tables.py`) and the
job tables `system.lakeflow.jobs` and `system.lakeflow.job_tasks` (docs.databricks.com/aws/en/admin/system-tables/jobs; `job_tables.py`).

Who and what
    The audit table is for people who hold `audit.read` in this workspace (administrators and the Owner hold it through their roles, a custom role may be given it); the lineage
    and job tables are for people who hold `catalog.read`, and show each of them only the rows of what they may see. Decided by the resolver (`auth/rbac.py`, `decide_object` for
    catalog `system`, which asks `permissions_for`) and, for an API token, capped by the token's scopes. Everyone else gets a permission error from the SQL path and does not see
    the table in `information_schema` or the catalog browser (nor the schema or the catalog, when they may read none of its tables). The audit rows are the ones the Audit log page
    reads (`stores.settings.audit_window`): the environment's own `audit` table, inside the retention window (`audit_retention_days`, at least 30 days). Nothing else
    reaches the rows: the tables are not in the warehouse and no file or table function of any engine can name them.

How it runs
    A reference to a system table in a statement is replaced, in the statement the governed engine is about to run (`rewrite.plan`), by a relation holding the rows
    of the caller's own snapshot, taken when the statement is planned and registered on the one DuckDB connection that runs it (`app/engines/relations.py`), so the
    snapshot lives for that statement only. The engine is `duckdb` only; any other engine (PostgreSQL, Spark, chDB, Unity Catalog OSS) answers with a clear "not available"
    message, never an empty table. Filters on `event_date` and `event_time` in the statement's WHERE (literals, or constant expressions such as
    `current_date() - INTERVAL 7 DAY`) are also applied while reading, which is how a workspace with a very large log stays queryable: more than MAX_ROWS rows in the
    window is an error that says so, never a table cut short.

Read-only
    INSERT, UPDATE, DELETE, MERGE, CREATE, DROP, ALTER, TRUNCATE and COMMENT aimed at `system.access` or `system.lakeflow` are refused with a clear message (as are GRANT, REVOKE and ALTER ...
    OWNER TO through the object-level resolver: nobody may manage a system table). Reading one into another table (`CREATE TABLE x AS SELECT ... FROM system.access.audit`) is a
    read and needs the table's permission like any other.

Mapping of an audit row (`stores.settings.record_audit`) to a row of the table
    event_time/event_date  the row's `ts` (UTC); event_id  the first 32 hex digits of the row's chain hash (md5 of its id for rows older than the chain); request_id  the
                           trace id of the request that wrote it
    user_identity.email    the row's `actor` (a user name, which is an email address for people; `system` for the platform itself); subject_name is NULL
    service_name           `SERVICES[<first part of the action>]`, a Databricks service name where one fits, else the first part of the action itself
    action_name            `ACTION_NAMES[<action>]` where Databricks has the event, else the action as a verb first name: `token.rotate` is `rotateToken`
    source_ip_address, user_agent  `details.source_ip` and `details.user_agent` (the recorded request origin); session_id is NULL (no session is recorded)
    request_params         `details` flattened to strings (nested values as compact JSON, at most 100 keys and 2000 characters each) plus `target_type`, `target_id`,
                           `target_name` and `audit_action` (the action as recorded)
    response               success is 200, denied 403, a failure the `status_code` the details name or 500, with `error_message` from the details when there is one
    audit_level            WORKSPACE_LEVEL for every row (account-level events are written by the control plane to its own audit log)
    identity_metadata      run_by is the actor, run_as is `details.run_as` when present else the actor; the other fields are NULL
"""
import hashlib
import json
import re
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

import pyarrow as pa
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.tokens import TokenType

from app.engines.base import EngineError
from app.governance import job_tables, lineage_tables
from app.governance.context import Identity

CATALOG, SCHEMA, AUDIT = "system", "access", "audit"
TABLE_LINEAGE, COLUMN_LINEAGE = lineage_tables.TABLE_LINEAGE, lineage_tables.COLUMN_LINEAGE
JOBS, JOB_TASKS = job_tables.JOBS, job_tables.JOB_TASKS
LAKEFLOW = job_tables.SCHEMA
MAX_ROWS = 250_000  # rows of the table one statement reads; more is an error that asks for a narrower window
MAX_PARAMS, MAX_VALUE_CHARS = 100, 2000
VERSION = "2.0"
LEVEL = "WORKSPACE_LEVEL"

_STRUCT_IDENTITY = "STRUCT(email VARCHAR, subject_name VARCHAR)"
_STRUCT_RESPONSE = "STRUCT(status_code INTEGER, error_message VARCHAR, result VARCHAR)"
_STRUCT_META = ("STRUCT(run_by VARCHAR, run_as VARCHAR, run_by_display_name VARCHAR, run_as_display_name VARCHAR, acting_resource VARCHAR, acting_resource_type VARCHAR, "
                "acting_resource_display_name VARCHAR)")
# Databricks' columns in its order. The type is the DuckDB spelling, which `information_schema.columns` shows.
AUDIT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("account_id", "VARCHAR"), ("workspace_id", "VARCHAR"), ("version", "VARCHAR"), ("event_time", "TIMESTAMP"), ("event_date", "DATE"),
    ("source_ip_address", "VARCHAR"), ("user_agent", "VARCHAR"), ("session_id", "VARCHAR"), ("user_identity", _STRUCT_IDENTITY), ("service_name", "VARCHAR"),
    ("action_name", "VARCHAR"), ("request_id", "VARCHAR"), ("request_params", "MAP(VARCHAR, VARCHAR)"), ("response", _STRUCT_RESPONSE), ("audit_level", "VARCHAR"),
    ("event_id", "VARCHAR"), ("identity_metadata", _STRUCT_META))
TABLES = {AUDIT: AUDIT_COLUMNS, TABLE_LINEAGE: lineage_tables.COLUMNS[TABLE_LINEAGE], COLUMN_LINEAGE: lineage_tables.COLUMNS[COLUMN_LINEAGE],
          JOBS: job_tables.COLUMNS[JOBS], JOB_TASKS: job_tables.COLUMNS[JOB_TASKS]}
# The schema of each table (names are unique across schemas): `system.access` holds the audit and lineage tables, `system.lakeflow` the job tables.
SCHEMAS = {AUDIT: SCHEMA, TABLE_LINEAGE: SCHEMA, COLUMN_LINEAGE: SCHEMA, JOBS: LAKEFLOW, JOB_TASKS: LAKEFLOW}
SCHEMA_NAMES = (SCHEMA, LAKEFLOW)
# What reads each table: the audit log needs audit.read; the lineage tables and the job tables need catalog.read and show each person the rows they may see (`lineage_tables.py`,
# `job_tables.py`).
PERMISSIONS = {AUDIT: "audit.read", TABLE_LINEAGE: lineage_tables.PERMISSION, COLUMN_LINEAGE: lineage_tables.PERMISSION, JOBS: job_tables.PERMISSION, JOB_TASKS: job_tables.PERMISSION}

_STR = pa.string()
_ARROW = pa.schema([
    ("account_id", _STR), ("workspace_id", _STR), ("version", _STR), ("event_time", pa.timestamp("us")), ("event_date", pa.date32()), ("source_ip_address", _STR),
    ("user_agent", _STR), ("session_id", _STR), ("user_identity", pa.struct([("email", _STR), ("subject_name", _STR)])), ("service_name", _STR), ("action_name", _STR),
    ("request_id", _STR), ("request_params", pa.map_(_STR, _STR)),
    ("response", pa.struct([("status_code", pa.int32()), ("error_message", _STR), ("result", _STR)])), ("audit_level", _STR), ("event_id", _STR),
    ("identity_metadata", pa.struct([(n, _STR) for n in ("run_by", "run_as", "run_by_display_name", "run_as_display_name", "acting_resource", "acting_resource_type",
                                                          "acting_resource_display_name")]))])

# The first part of an action names the area; Databricks' service names (docs.databricks.com/gcp/en/admin/account-settings/audit-logs) where one fits. An area not listed
# keeps its own first part as the service name.
SERVICES = {
    "auth": "accounts", "user": "accounts", "service_principal": "accounts", "group": "accounts", "invite": "accounts", "token": "accounts", "role": "accounts",
    "rbac": "accounts", "permissions": "accounts", "permission": "accounts", "assignment": "accounts", "scim": "accounts", "account": "accounts",
    "settings": "workspace", "workspace": "workspace", "notebook": "notebook", "secret": "secrets", "job": "jobs", "run": "jobs", "trigger": "jobs",
    "warehouse": "databrickssql", "sql": "databrickssql", "query": "databrickssql", "alert": "alerts", "dashboard": "dashboards", "compute_policy": "clusterPolicies",
    "engine": "clusters", "catalog": "unityCatalog", "schema": "unityCatalog", "table": "unityCatalog", "volume": "unityCatalog", "metastore": "unityCatalog",
    "connection": "unityCatalog", "sharing": "unityCatalog", "delta": "unityCatalog", "data_policy": "unityCatalog", "uc": "unityCatalog",
    "access_request": "request-for-access", "git": "repos", "model": "modelRegistry", "experiment": "mlflowExperiment", "feature": "featureStore",
    "vector": "vectorSearch", "app": "apps", "webhook": "webhookNotifications", "destination": "webhookNotifications", "ingestion": "ingestion"}
# Events Databricks names, by the action recorded here (action names verified against the audit log reference).
ACTION_NAMES = {
    "auth.login": "login", "auth.logout": "logout", "token.create": "generateDbToken", "token.revoke": "revokeDbToken", "token.update": "updateDbToken",
    "group.create": "createGroup", "group.update": "updateGroup", "group.delete": "removeGroup", "user.create": "add", "user.update": "updateUser", "user.delete": "delete"}

_SUCCESS = {"success", "ok", "created", "deleted", "updated"}
_DENIED = {"denied", "refused", "honeypot", "forbidden"}
_BAD_REQUEST = {"rejected", "invalid"}
_STATUS_KEYS = ("status_code", "status")
_MESSAGE_KEYS = ("error_message", "error", "message", "reason", "detail")


def is_table(catalog: str, schema: str, table: str) -> bool:
    return catalog.lower() == CATALOG and SCHEMAS.get(table.lower()) == schema.lower()


def inventory() -> dict[str, dict[str, list[dict[str, str]]]]:
    """The catalog browser's raw inventory entry for `system`: who may see it is decided by the resolver (`rbac.decide_object`)."""
    return {CATALOG: {schema: [{"name": name, "type": "TABLE"} for name in TABLES if SCHEMAS[name] == schema] for schema in SCHEMA_NAMES}}


def columns_of(table: str) -> list[dict[str, Any]]:
    return [{"name": n, "type": t, "nullable": True} for n, t in TABLES[table.lower()]]


def may_read(ident: Identity, table: str) -> bool:
    """Holds the permission `table` is read with (`PERMISSIONS`) in this workspace: administrators and the Owner hold audit.read through their roles, a custom role may be given
    it, and catalog.read is the permission of the Lineage page. Capped by the API token of the request."""
    from app.auth import rbac

    return bool(ident.principal_id) and rbac.has_permission(ident.principal_id, PERMISSIONS[table])


def readable_tables(ident: Identity) -> list[str]:
    return [name for name in TABLES if may_read(ident, name)]


def permissions_for(obj: str) -> tuple[str, ...]:
    """The permissions that let someone see the object `obj` of the `system` catalog (a name of one, two or three parts): those of one table, of the tables of one schema, or any
    of them for the catalog and a name that is none of those. For `rbac.decide_object`."""
    parts = obj.lower().split(".")
    if len(parts) == 3 and SCHEMAS.get(parts[2]) == parts[1]:
        return (PERMISSIONS[parts[2]],)
    if len(parts) == 2 and parts[1] in SCHEMA_NAMES:
        return tuple(sorted({PERMISSIONS[t] for t in TABLES if SCHEMAS[t] == parts[1]}))
    return tuple(sorted(set(PERMISSIONS.values())))


# ---------------------------------------------------------------------------------------------------------------- the rows


def action_name(action: str) -> str:
    """Databricks' name where the event exists there, else the verb first camel case name of the action (`lakebase.extension.install` is `installLakebaseExtension`)."""
    if action in ACTION_NAMES:
        return ACTION_NAMES[action]
    words = [w for w in re.split(r"[^A-Za-z0-9]+", action) if w]
    if not words:
        return "unknown"
    verb, rest = (words[-1], words[:-1]) if len(words) > 1 else (words[0], [])
    return verb.lower() + "".join(w[:1].upper() + w[1:] for w in rest)


def service_name(action: str) -> str:
    area = action.split(".", 1)[0]
    return SERVICES.get(area, area)


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return (value if isinstance(value, str) else json.dumps(value, default=str, separators=(",", ":")))[:MAX_VALUE_CHARS]


def _response(outcome: str, details: dict[str, Any]) -> tuple[int, str | None]:
    low = (outcome or "").lower()
    if low in _SUCCESS:
        return 200, None
    message = next((str(details[k])[:MAX_VALUE_CHARS] for k in _MESSAGE_KEYS if isinstance(details.get(k), (str, int, float)) and str(details[k]).strip()), None)
    if message is None and low in _DENIED and isinstance(details.get("permission"), str):
        message = f"requires permission {details['permission']}"[:MAX_VALUE_CHARS]  # what the refused request answered
    if low in _DENIED:
        return 403, message
    if low in _BAD_REQUEST:
        return 400, message
    if low == "cancelled":
        return 499, message
    hinted = next((details[k] for k in _STATUS_KEYS if isinstance(details.get(k), int) and not isinstance(details.get(k), bool) and 400 <= details[k] <= 599), None)
    return hinted or 500, message or (None if low in ("failed", "failure", "error") else f"outcome: {outcome}")


def _instant(ts: str) -> datetime:
    value = datetime.fromisoformat(ts)
    return (value.astimezone(timezone.utc) if value.tzinfo else value).replace(tzinfo=None)


def _row(r: Any, account_id: str, workspace_id: str) -> dict[str, Any]:
    try:
        details = json.loads(r["details"]) if r["details"] else {}
    except ValueError:
        details = {}
    if not isinstance(details, dict):
        details = {"value": details}
    when = _instant(r["ts"])
    status, error = _response(r["outcome"], details)
    params = {str(k)[:200]: _text(v) for k, v in list(details.items())[:MAX_PARAMS] if k not in ("source_ip", "user_agent") and v is not None}
    for key, value in (("target_type", r["target_type"]), ("target_id", r["target_id"]), ("target_name", r["target_name"]), ("audit_action", r["action"])):
        if value is not None:
            params[key] = _text(value)
    actor = r["actor"]
    run_as = details.get("run_as") if isinstance(details.get("run_as"), str) else None
    event = (r["row_hash"] or hashlib.md5(f"{workspace_id}:{r['id']}".encode()).hexdigest())[:32]  # noqa: S324 - an identifier, not a secret
    return {"account_id": account_id, "workspace_id": workspace_id, "version": VERSION, "event_time": when, "event_date": when.date(),
            "source_ip_address": _text(details.get("source_ip")), "user_agent": _text(details.get("user_agent")), "session_id": None,
            "user_identity": {"email": actor, "subject_name": None}, "service_name": service_name(r["action"]), "action_name": action_name(r["action"]),
            "request_id": r["trace_id"], "request_params": list(params.items()), "response": {"status_code": status, "error_message": error, "result": None},
            "audit_level": LEVEL, "event_id": event,
            "identity_metadata": {"run_by": actor, "run_as": run_as or actor, "run_by_display_name": None, "run_as_display_name": None, "acting_resource": None,
                                  "acting_resource_type": None, "acting_resource_display_name": None}}


def audit_table(rows: list[Any], account_id: str, workspace_id: str) -> pa.Table:
    """The Arrow table of `rows` (`stores.settings.audit_window`), in the order given (newest first)."""
    if not rows:
        return _ARROW.empty_table()
    built = [_row(r, account_id, workspace_id) for r in rows]
    return pa.table({name: pa.array([b[name] for b in built], type=_ARROW.field(name).type) for name in _ARROW.names}, schema=_ARROW)


def snapshot(table: str, ident: Identity, since: datetime | None, until: datetime | None) -> pa.Table:
    """The Arrow table a statement reads for `table`, as `ident` may see it, inside the retention window and (when given) between `since` and `until`. More than MAX_ROWS rows
    is an error that asks for a narrower window, never a table cut short."""
    from app.paths import env_slug
    from app.stores import account as account_store

    if table == AUDIT:
        from app.stores import settings as settings_store

        stamp = lambda v: v and v.replace(tzinfo=timezone.utc).isoformat(timespec="seconds")  # noqa: E731
        rows = settings_store.audit_window(stamp(since), stamp(until), MAX_ROWS)
        result = None if rows is None else audit_table(rows, account_store.account_id(), env_slug() or "default")
    else:
        account, workspace = account_store.account_id(), env_slug() or "default"
        if table in (JOBS, JOB_TASKS):
            result = job_tables.snapshot(table, ident, MAX_ROWS, account, workspace)
        else:
            result = lineage_tables.snapshot(table, ident, since, until, MAX_ROWS, account, workspace)
    if result is None:
        advice = ("Filter on event_date or event_time in the WHERE clause of the statement (for example WHERE event_date >= current_date() - INTERVAL 7 DAY) so that fewer rows are read"
                  if SCHEMAS[table] == SCHEMA else "Delete the jobs that are no longer needed so that fewer rows are kept")
        raise EngineError(f"system.{SCHEMAS[table]}.{table} holds more than {MAX_ROWS:,} rows" + (" you can see" if table != AUDIT else "") + f" in its retention window. {advice}")
    return result


# ---------------------------------------------------------------------------------------------- reading the WHERE clause

_COMPARE = {exp.GT: "lower", exp.GTE: "lower", exp.LT: "upper", exp.LTE: "upper", exp.EQ: "both"}
_FLIPPED = {exp.GT: exp.LT, exp.GTE: exp.LTE, exp.LT: exp.GT, exp.LTE: exp.GTE, exp.EQ: exp.EQ}
_CONSTANT_FUNCTIONS = {"current_date", "current_timestamp", "current_time", "now", "localtimestamp", "today", "date_sub", "date_add", "date_trunc", "trunc", "timestamp",
                       "date", "make_date", "to_date", "to_timestamp", "cast", "try_cast", "ts_or_ds_add", "date_diff", "dateadd", "datesub", "timestamp_add", "timestamp_sub"}
_NOT_CONSTANT = (exp.Column, exp.Subquery, exp.Select, exp.Star, exp.Window, exp.Placeholder, exp.Parameter, exp.Lambda)


def _constant(node: exp.Expression) -> datetime | None:
    """The instant (UTC) a literal or constant expression of dates and times stands for, or None when it is anything else. Evaluated with no tables and no file access."""
    if node.find(*_NOT_CONSTANT) is not None:
        return None
    for f in node.find_all(exp.Func):
        if (f.name if isinstance(f, exp.Anonymous) else f.sql_name()).lower() not in _CONSTANT_FUNCTIONS:
            return None
    import duckdb

    try:
        with duckdb.connect(":memory:", config={"enable_external_access": False}) as con:
            con.execute("set TimeZone = 'UTC'")
            value = con.execute(f"select cast(({node.sql(dialect='duckdb')}) as timestamp)").fetchone()[0]
    except (duckdb.Error, SqlglotError):
        return None
    return value if isinstance(value, datetime) else None


def _own_column(c: exp.Expression, names: set[str], alone: bool) -> str | None:
    if not isinstance(c, exp.Column) or c.name.lower() not in ("event_time", "event_date"):
        return None
    qualifier = c.table.lower() if c.table else ""
    if qualifier and qualifier not in names:
        return None
    return c.name.lower() if qualifier or alone else None


def _window(column: str, op: str, value: datetime) -> tuple[datetime | None, datetime | None]:
    """The rows a comparison can keep, widened to whole seconds (the log's resolution) and, for event_date, whole days: only ever a superset, because the statement's own WHERE
    still decides."""
    if column == "event_date":
        start = datetime.combine(value.date(), time.min)
        end = datetime.combine(value.date(), time.max.replace(microsecond=0))
    else:
        start = value.replace(microsecond=0)
        end = start + timedelta(seconds=1) if value.microsecond else start
    return (start if op in ("lower", "both") else None, end if op in ("upper", "both") else None)


def _bounds(t: exp.Table) -> tuple[datetime | None, datetime | None]:
    """Lower and upper bound on event_time that the top-level AND conditions of the WHERE clause around `t` impose on it, from comparisons with constants."""
    select = t.find_ancestor(exp.Select)
    where = select.args.get("where") if select is not None else None
    if where is None:
        return None, None
    source = select.args.get("from_") or select.args.get("from")
    alone = not select.args.get("joins") and source is not None and source.this is t
    names = {t.alias.lower() if t.alias else AUDIT}
    since: datetime | None = None
    until: datetime | None = None

    def take(column: str, op: str, other: exp.Expression) -> None:
        nonlocal since, until
        value = _constant(other)
        if value is None:
            return
        low, high = _window(column, op, value)
        since = low if low is not None and (since is None or low > since) else since
        until = high if high is not None and (until is None or high < until) else until

    pending = [where.this]
    while pending:
        node = pending.pop()
        if isinstance(node, exp.Paren):
            pending.append(node.this)
        elif isinstance(node, exp.And):
            pending += [node.this, node.expression]
        elif isinstance(node, exp.Between):
            column = _own_column(node.this, names, alone)
            if column:
                take(column, "lower", node.args["low"])
                take(column, "upper", node.args["high"])
        elif type(node) in _COMPARE:
            if (column := _own_column(node.this, names, alone)):
                take(column, _COMPARE[type(node)], node.expression)
            elif (column := _own_column(node.expression, names, alone)):
                take(column, _COMPARE[_FLIPPED[type(node)]], node.this)
    return since, until


# ---------------------------------------------------------------------------------------------------- the statement


def _is_system(t: exp.Table) -> bool:
    return (t.catalog or "").lower() == CATALOG and (t.db or "").lower() in SCHEMA_NAMES


def _read_only(name: str = "") -> EngineError:
    return EngineError(f"{name or 'system.access or system.lakeflow'} is a system table and cannot be changed: nothing can be inserted into, updated in, deleted from, created in, altered, "
                       "dropped from or granted on it")


_WRITE_VERBS = re.compile(r"^\s*(insert|update|delete|merge|create|drop|alter|truncate|comment|grant|revoke)\b", re.I)
_WRITES = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Alter, exp.Comment, exp.Create, exp.Drop, exp.TruncateTable)


def _refuse_writes(stmt: exp.Expression, found: list[exp.Table]) -> None:
    """Raises for any statement that would change the `system` catalog or a table in it. A reference inside a query (the SELECT of a CREATE TABLE ... AS, a subquery of a
    DELETE, the USING of a MERGE) is a read; one anywhere else in a statement that writes is its target."""
    if isinstance(stmt, (exp.Create, exp.Drop, exp.Alter)) and str(stmt.args.get("kind") or "").upper() in ("SCHEMA", "DATABASE"):
        if any((t.db or "").lower() == CATALOG and t.name.lower() in SCHEMA_NAMES and not t.catalog for t in stmt.find_all(exp.Table)):
            raise _read_only()
    if isinstance(stmt, _WRITES):
        using = stmt.args.get("using") if isinstance(stmt, exp.Merge) else None
        for t in found:
            if t.find_ancestor(exp.Query) is None and t is not using:
                raise _read_only(".".join(p for p in (t.catalog, t.db, t.name) if p))
    if isinstance(stmt, exp.Command):
        text = stmt.sql(dialect="duckdb")
        if _WRITE_VERBS.match(text) and re.search(rf"\b{CATALOG}\s*\.\s*({'|'.join(SCHEMA_NAMES)})\b", text, re.I):
            raise _read_only()
    if found and isinstance(stmt, exp.Create) and str(stmt.args.get("kind") or "").upper() == "VIEW":
        raise EngineError(f"a view over system.{found[0].db.lower()}.{found[0].name.lower()} cannot be created: the table exists only for the statement that reads it. Create a table from it with "
                          "CREATE TABLE ... AS SELECT, or save the query")


def _denied(name: str, table: str) -> EngineError:
    from app.governance.rewrite import DataPolicyDenied  # local: rewrite imports this module

    needs = PERMISSIONS.get(table) or " or ".join(sorted(set(PERMISSIONS.values())))
    return DataPolicyDenied(f"you need the {needs} permission to query {name}. Ask a workspace administrator to give it to you or to a role of yours")


def _mentions(sql: str, dialect: str) -> bool:
    """True when the tokens of `sql` hold `system.access.` or `system.lakeflow.` (so a string literal or comment that spells it does not count)."""
    try:
        tokens = sqlglot.tokenize(sql, read=dialect)
    except SqlglotError:
        return False
    names = [t.text.lower() if t.token_type != TokenType.DOT else "." for t in tokens]
    return any(names[i] == CATALOG and names[i + 1] == "." and names[i + 2] in SCHEMA_NAMES and names[i + 3] == "." for i in range(len(names) - 3))


_INFO_VIEWS = {"schemata", "tables", "columns", "catalogs"}
_EXPLAIN = re.compile(r"^\s*explain(?:\s+analyze)?(?:\s*\([^)]*\))?\s+", re.I)


def _info_rows(view: str, tables: list[str]) -> str:
    """The rows `system` adds to one information_schema view for someone who may read `tables` of it, as a SELECT that `UNION ALL BY NAME` can append."""
    if view == "catalogs":
        return f"select '{CATALOG}' as catalog_name, 'System tables: read-only views of this workspace''s own activity' as comment"
    if view == "schemata":
        body = ", ".join(f"('{CATALOG}', '{schema}')" for schema in SCHEMA_NAMES if any(SCHEMAS[t] == schema for t in tables))
        return "select * from (values " + body + ") as v(catalog_name, schema_name)"
    if view == "tables":
        body = ", ".join(f"('{CATALOG}', '{SCHEMAS[t]}', '{t}', 'BASE TABLE', 'NO')" for t in tables)
        return "select * from (values " + body + ") as v(table_catalog, table_schema, table_name, table_type, is_insertable_into)"
    body = ", ".join(f"('{CATALOG}', '{SCHEMAS[t]}', '{t}', '{n}', {i}, 'YES', '{ty}')" for t in tables for i, (n, ty) in enumerate(TABLES[t], 1))
    return "select * from (values " + body + ") as v(table_catalog, table_schema, table_name, column_name, ordinal_position, is_nullable, data_type)"


def substitute(sql: str, engine_name: str, ident: Identity) -> tuple[str, dict[str, pa.Table]]:
    """`sql` with every reference to a system table replaced by a relation of the caller's snapshot of it, and the relations ({name: Arrow table}) to bind while it runs.
    Raises the permission error for someone who may not read a table (`PERMISSIONS`), and a clear message where the engine cannot host the table or the statement would change
    it. The `information_schema` views list the `system` catalog, and in it the tables the caller may read."""
    low = sql.lower()
    wants_system = CATALOG in low and any(s in low for s in SCHEMA_NAMES)
    wants_info = "information_schema" in low
    if not (wants_system or wants_info):
        return sql, {}
    if (explained := _EXPLAIN.match(sql)) is not None:  # the parser reads EXPLAIN as one opaque command: its statement is rewritten on its own
        rest, relations = substitute(sql[explained.end():], engine_name, ident)
        return sql[:explained.end()] + rest, relations
    if engine_name != "duckdb":
        if wants_system and any(_mentions(sql, d) for d in ("duckdb", "spark", "postgres", "clickhouse")):
            raise EngineError(f"system.access and system.lakeflow tables can be queried on the duckdb engine only; this statement runs on {engine_name}. Run it on duckdb "
                              "(system.access.audit needs the audit.read permission, the other tables catalog.read), or export the audit log from the Audit log page")
        return sql, {}
    try:
        statements = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except SqlglotError:
        return sql, {}
    listed: list[str] | None = None
    relations: dict[str, pa.Table] = {}
    changed = False
    refs: list[exp.Table] = []
    for stmt in statements:
        found = [t for t in stmt.find_all(exp.Table) if _is_system(t)]
        if wants_system:
            _refuse_writes(stmt, found)
        refs += found
    if refs:
        listed = readable_tables(ident)
        for t in refs:
            name, schema = t.name.lower(), (t.db or "").lower()
            if SCHEMAS.get(name) == schema and name not in listed:
                raise _denied(f"system.{schema}.{name}", name)
            if SCHEMAS.get(name) != schema:
                if not listed:
                    raise _denied(f"system.{schema}.{name}", name)
                raise EngineError(f"system.{schema}.{name} does not exist here. The tables are: " + ", ".join(f"system.{SCHEMAS[n]}.{n}" for n in TABLES))
        by_table: dict[str, list[exp.Table]] = {}
        for t in refs:
            by_table.setdefault(t.name.lower(), []).append(t)
        for table, tables in by_table.items():
            bounds = [_bounds(t) for t in tables]
            since = None if any(b[0] is None for b in bounds) else min(b[0] for b in bounds)
            until = None if any(b[1] is None for b in bounds) else max(b[1] for b in bounds)
            relation = f"__lh_system_{table}_" + uuid.uuid4().hex[:12]
            relations[relation] = snapshot(table, ident, since, until)
            for t in tables:
                alias = t.args.get("alias") or (exp.TableAlias(this=exp.to_identifier(table)) if isinstance(t.parent, (exp.From, exp.Join)) else None)  # `audit.event_time` keeps working
                t.replace(exp.Table(this=exp.to_identifier(relation), db=exp.to_identifier("main"), catalog=exp.to_identifier("temp"), alias=alias.copy() if alias else None))
        changed = True
    if wants_info:
        for stmt in statements:
            views = [t for t in stmt.find_all(exp.Table) if t.name.lower() in _INFO_VIEWS and (t.db or "").lower() == "information_schema"
                     and (t.catalog or "").lower() in ("", CATALOG)]
            if not views:
                continue
            if listed is None:
                listed = readable_tables(ident)
            if not listed:
                break
            for t in views:
                inner = t.copy()
                inner.set("alias", None)
                union = sqlglot.parse_one(f"select * from {inner.sql(dialect='duckdb')} union all by name {_info_rows(t.name.lower(), listed)}", read="duckdb")
                alias = t.args.get("alias") or exp.TableAlias(this=exp.to_identifier(t.name))
                t.replace(exp.Subquery(this=union, alias=alias.copy()))
                changed = True
    return (";\n".join(s.sql(dialect="duckdb") for s in statements), relations) if changed else (sql, relations)
