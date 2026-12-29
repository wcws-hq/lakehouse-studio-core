# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`system.lakeflow.jobs` and `system.lakeflow.job_tasks` as relations (Databricks: docs.databricks.com/aws/en/admin/system-tables/jobs).

Both are slowly changing dimension tables: a row is one version of a job (or of one task of a job), a save that changes nothing adds no row so `change_time` stays at the last
change, and a deletion is a row with `delete_time` set. The versions are written by `stores/jobs.py` in the transaction of the change that made them (`job_versions` and
`job_task_versions` in `jobs.sqlite`, 365 days, the newest row of every job and task kept longer); `system_tables.substitute` binds a statement's snapshot of one of them as an
Arrow relation, as it does for `system.access.audit`, and this module builds that snapshot for the person the statement runs as.

Columns are Databricks' in its order. Ours differ in four places: `creator_id` and `run_as` are principal ids (NULL once the account is gone; the `*_user_name` columns keep the
name), `paused` is NULL for a job without a schedule or continuous trigger, `health_rules` and `deployment` are always NULL (the Jobs API refuses both), and `job_tasks` has one
more column after Databricks' last, `task_type`. A job has at most one trigger, so `triggers` holds that trigger (an empty array when there is none) and `trigger_type` is
CRON, CONTINUOUS or FILE_ARRIVAL. `change_time` of a job moves when anything it holds changes (settings, a task, owner, Run as); a task's place on the canvas is not a change.

Who sees which rows: reading either table needs `catalog.read` (the resolver, `system_tables.PERMISSIONS`). Then the rows follow the job itself, as the Jobs page does: a job's
rows in `jobs` are for people who hold CAN_VIEW on it, its rows in `job_tasks` for people who hold CAN_MANAGE on it (the page shows tasks to those people only), and the rows of
a job that no longer exists for administrators and for the person who owned it when it was deleted."""
import json
from datetime import datetime, timedelta
from typing import Any

import pyarrow as pa

from app.governance.context import Identity
from app.stores import jobs as store

SCHEMA = "lakeflow"
JOBS, JOB_TASKS = "jobs", "job_tasks"
PERMISSION = "catalog.read"

_STR, _TS, _LONG, _BOOL = pa.string(), pa.timestamp("us"), pa.int64(), pa.bool_()
_TRIGGER = pa.struct([("type", _STR), ("cron_expression", _STR), ("timezone", _STR), ("path", _STR), ("min_interval_seconds", _LONG), ("wait_seconds", _LONG), ("paused", _BOOL)])
_RULES = pa.list_(pa.struct([("metric", _STR), ("op", _STR), ("value", _LONG)]))
_DEPLOYMENT = pa.struct([("kind", _STR), ("metadata_file_path", _STR)])
_SQL_TRIGGER = ("STRUCT(type VARCHAR, cron_expression VARCHAR, timezone VARCHAR, path VARCHAR, min_interval_seconds BIGINT, wait_seconds BIGINT, paused BOOLEAN)")
_SQL_RULES = "STRUCT(metric VARCHAR, op VARCHAR, value BIGINT)[]"

# (name, the type DuckDB spells, which `information_schema.columns` shows, the Arrow type of the relation)
_DEFINITION: dict[str, tuple[tuple[str, str, pa.DataType], ...]] = {
    JOBS: (("account_id", "VARCHAR", _STR), ("workspace_id", "VARCHAR", _STR), ("job_id", "VARCHAR", _STR), ("name", "VARCHAR", _STR), ("description", "VARCHAR", _STR),
           ("creator_id", "VARCHAR", _STR), ("tags", "MAP(VARCHAR, VARCHAR)", pa.map_(_STR, _STR)), ("change_time", "TIMESTAMP", _TS), ("delete_time", "TIMESTAMP", _TS),
           ("run_as", "VARCHAR", _STR), ("trigger", _SQL_TRIGGER, _TRIGGER), ("trigger_type", "VARCHAR", _STR), ("triggers", _SQL_TRIGGER + "[]", pa.list_(_TRIGGER)),
           ("run_as_user_name", "VARCHAR", _STR), ("creator_user_name", "VARCHAR", _STR), ("paused", "BOOLEAN", _BOOL), ("timeout_seconds", "BIGINT", _LONG),
           ("health_rules", _SQL_RULES, _RULES), ("deployment", "STRUCT(kind VARCHAR, metadata_file_path VARCHAR)", _DEPLOYMENT), ("create_time", "TIMESTAMP", _TS)),
    JOB_TASKS: (("account_id", "VARCHAR", _STR), ("workspace_id", "VARCHAR", _STR), ("job_id", "VARCHAR", _STR), ("task_key", "VARCHAR", _STR),
                ("depends_on_keys", "VARCHAR[]", pa.list_(_STR)), ("change_time", "TIMESTAMP", _TS), ("delete_time", "TIMESTAMP", _TS), ("timeout_seconds", "BIGINT", _LONG),
                ("health_rules", _SQL_RULES, _RULES), ("task_type", "VARCHAR", _STR)),
}
COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {table: tuple((n, s) for n, s, _ in cols) for table, cols in _DEFINITION.items()}
_SCHEMAS = {table: pa.schema([(n, a) for n, _, a in cols]) for table, cols in _DEFINITION.items()}
_HISTORY = {JOBS: "job_versions", JOB_TASKS: "job_task_versions"}
_LEVEL = {JOBS: "CAN_VIEW", JOB_TASKS: "CAN_MANAGE"}
_EPOCH = datetime(1970, 1, 1)


def _time(ms: int | None) -> datetime | None:
    return None if ms is None else _EPOCH + timedelta(milliseconds=ms)


def _account_ids(names: set[str]) -> dict[str, str]:
    """The principal id of each (active) account name, case-insensitive; a name with no active account is left out."""
    from app.stores import settings as settings_store

    if not names:
        return {}
    found = settings_store.directory_lookup(("user", "service_principal"), usernames=sorted(names), limit=len(names) + 1)
    return {p["username"].casefold(): p["id"] for p in found}


def _shown(stored: list[dict[str, Any]], table: str, ident: Identity) -> list[dict[str, Any]]:
    """The stored rows this person may see, in the order given."""
    from app.auth import rbac

    pid = ident.principal_id
    if not pid:
        return []
    alive = store.owner_index()
    ids = {str(r["job_id"]) for r in stored if str(r["job_id"]) in alive}
    allowed = rbac.visible(pid, "job", sorted(ids), _LEVEL[table])
    gone = {str(r["job_id"]) for r in stored} - alive.keys()
    owned: set[str] = set()
    if gone and not ident.admin:  # the newest row of a deleted job is its deletion row, and it names the owner at that time
        newest = {str(r["job_id"]): r["owner"] for r in reversed(store.versions("job_versions")) if str(r["job_id"]) in gone}
        owned = {jid for jid, owner in newest.items() if owner.casefold() == ident.username.casefold()}
    return [r for r in stored if (str(r["job_id"]) in allowed if str(r["job_id"]) in alive else ident.admin or str(r["job_id"]) in owned)]


def _jobs(rows: list[dict[str, Any]], account_id: str, workspace_id: str) -> dict[str, list[Any]]:
    ids = _account_ids({n for r in rows for n in (r["owner"], r["run_as"] or r["owner"])})
    out: dict[str, list[Any]] = {name: [] for name, _, _ in _DEFINITION[JOBS]}
    for r in rows:
        trigger = json.loads(r["trigger"]) if r["trigger"] else None
        runner = r["run_as"] or r["owner"]  # a job with no Run as identity acts as its owner
        values = {"account_id": account_id, "workspace_id": workspace_id, "job_id": str(r["job_id"]), "name": r["name"], "description": r["description"],
                  "creator_id": ids.get(r["owner"].casefold()), "tags": [(str(k), str(v)) for k, v in json.loads(r["tags"]).items()], "change_time": _time(r["change_time"]),
                  "delete_time": _time(r["delete_time"]), "run_as": ids.get(runner.casefold()), "trigger": trigger, "trigger_type": r["trigger_type"],
                  "triggers": [trigger] if trigger else [], "run_as_user_name": runner, "creator_user_name": r["owner"], "paused": None if r["paused"] is None else bool(r["paused"]),
                  "timeout_seconds": r["timeout_seconds"], "health_rules": None, "deployment": None, "create_time": _time(r["create_time"])}
        for name in out:
            out[name].append(values[name])
    return out


def _tasks(rows: list[dict[str, Any]], account_id: str, workspace_id: str) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {name: [] for name, _, _ in _DEFINITION[JOB_TASKS]}
    for r in rows:
        values = {"account_id": account_id, "workspace_id": workspace_id, "job_id": str(r["job_id"]), "task_key": r["task_key"], "depends_on_keys": json.loads(r["depends_on"]),
                  "change_time": _time(r["change_time"]), "delete_time": _time(r["delete_time"]), "timeout_seconds": r["timeout_seconds"], "health_rules": None,
                  "task_type": r["task_type"]}
        for name in out:
            out[name].append(values[name])
    return out


def snapshot(table: str, ident: Identity, max_rows: int, account_id: str, workspace_id: str) -> pa.Table | None:
    """The rows of `table` that `ident` may see, newest change first, as one Arrow table; None when more than `max_rows` of them exist (a caller never gets a table cut short)."""
    shown = _shown(store.versions(_HISTORY[table]), table, ident)
    if len(shown) > max_rows:
        return None
    schema = _SCHEMAS[table]
    values = (_jobs if table == JOBS else _tasks)(shown, account_id, workspace_id)
    return pa.table({name: pa.array(values[name], type=schema.field(name).type) for name in schema.names}, schema=schema)
