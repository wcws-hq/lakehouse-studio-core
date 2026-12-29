# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`system.access.table_lineage` and `system.access.column_lineage` as relations (Databricks: docs.databricks.com/gcp/en/admin/system-tables/lineage).

The rows are the lineage events `governance/lineage_capture.py` recorded (`stores/lineage_events.py`), in Databricks' columns and types, inside the rolling one-year window.
`system_tables.substitute` binds a statement's snapshot of one of them as an Arrow relation, as it does for `system.access.audit`; this module builds that snapshot for the
person the statement runs as.

Who sees which rows (Databricks: lineage "shares the same permission model as Unity Catalog", a table is visible with BROWSE or SELECT and a table the person cannot see
appears as a masked node)
    The person needs `catalog.read`, the permission the Lineage page needs. Workspace administrators (`admin.manage`) see every row. Everyone else sees a row when they may see
    its source table or its target table, decided by the single resolver (`kg.access.Gate.sees_table`, which asks `rbac.decide_object` for CAN_VIEW: a grant, the owner, a data
    steward or an open table). In a row they see through only one end, the other end is masked: its full name, catalog, schema, name, path (and column) are NULL and its type stays,
    so a read and a write can still be told apart. A source or target column a data policy masks for the person is NULL too. A row with neither end visible is not in their table.
"""
import json
from datetime import date, datetime
from typing import Any

import pyarrow as pa

from app.governance.context import Identity, current_principal
from app.stores import lineage_events as store

TABLE_LINEAGE, COLUMN_LINEAGE = store.TABLES
SHARED = ("account_id", "metastore_id", "workspace_id")  # the ids every row of an environment shares: added when the table is read
PERMISSION = "catalog.read"

_ENTITY_METADATA = ("STRUCT(job_info STRUCT(job_id VARCHAR, job_run_id VARCHAR), dashboard_id VARCHAR, legacy_dashboard_id VARCHAR, notebook_id VARCHAR, sql_query_id VARCHAR, "
                    "dlt_pipeline_info STRUCT(dlt_pipeline_id VARCHAR, dlt_update_id VARCHAR), genie_space_id VARCHAR, alert_id VARCHAR)")
_STR = pa.string()
_ARROW_METADATA = pa.struct([("job_info", pa.struct([("job_id", _STR), ("job_run_id", _STR)])), ("dashboard_id", _STR), ("legacy_dashboard_id", _STR), ("notebook_id", _STR),
                             ("sql_query_id", _STR), ("dlt_pipeline_info", pa.struct([("dlt_pipeline_id", _STR), ("dlt_update_id", _STR)])), ("genie_space_id", _STR),
                             ("alert_id", _STR)])
_SQL_TYPES = {"event_time": "TIMESTAMP", "event_date": "DATE", "entity_metadata": _ENTITY_METADATA, "direct_access": "BOOLEAN"}
_ARROW_TYPES = {"event_time": pa.timestamp("us"), "event_date": pa.date32(), "entity_metadata": _ARROW_METADATA, "direct_access": pa.bool_()}

# Databricks' columns in its order, with the type DuckDB spells (which `information_schema.columns` shows).
COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    table: tuple((name, _SQL_TYPES.get(name, "VARCHAR")) for name in (*SHARED, *store.COLUMNS[table])) for table in store.TABLES}
_SCHEMAS = {table: pa.schema([(name, _ARROW_TYPES.get(name, _STR)) for name in (*SHARED, *store.COLUMNS[table])]) for table in store.TABLES}


def _unseen(row: dict[str, Any], side: str, column: bool) -> None:
    for part in ("table_full_name", "table_catalog", "table_schema", "table_name", "path"):
        row[f"{side}_{part}"] = None
    if column:
        row[f"{side}_column_name"] = None


def _visible(row: dict[str, Any], table: str, gate: Any) -> dict[str, Any] | None:
    """The row as this person may see it, or None. `gate` is a `kg.access.Gate` (None for someone with no signed-in identity)."""
    if gate is None or not gate.readable:
        return None
    if gate.admin:
        return row
    seen = {}
    for side in ("source", "target"):
        name = row[f"{side}_table_full_name"]
        seen[side] = name is not None and name.count(".") == 2 and gate.sees_table(name.lower())  # a name that holds a dot cannot be told from a three part name: fail closed
    if not any(seen.values()):
        return None
    for side in ("source", "target"):
        name = row[f"{side}_table_full_name"]
        if name is None:
            continue
        if not seen[side]:
            _unseen(row, side, table == COLUMN_LINEAGE)
        elif table == COLUMN_LINEAGE and (column := row[f"{side}_column_name"]) is not None and column.lower() in gate.hidden_columns(name):
            row[f"{side}_column_name"] = None  # a column a data policy masks for this person
    return row


def _metadata(text: str | None) -> dict[str, Any]:
    flat = json.loads(text) if text else {}
    job = {"job_id": flat.get("job_id"), "job_run_id": flat.get("job_run_id")}
    pipeline = {"dlt_pipeline_id": flat.get("dlt_pipeline_id"), "dlt_update_id": flat.get("dlt_update_id")}
    return {"job_info": job if any(job.values()) else None, "dashboard_id": flat.get("dashboard_id"), "legacy_dashboard_id": flat.get("legacy_dashboard_id"),
            "notebook_id": flat.get("notebook_id"), "sql_query_id": flat.get("sql_query_id"), "dlt_pipeline_info": pipeline if any(pipeline.values()) else None,
            "genie_space_id": flat.get("genie_space_id"), "alert_id": flat.get("alert_id")}


def _arrow(table: str, rows: list[dict[str, Any]], account_id: str, workspace_id: str) -> pa.Table:
    schema = _SCHEMAS[table]
    values: dict[str, Any] = {}
    for name in schema.names:
        if name == "account_id":
            values[name] = [account_id] * len(rows)
        elif name == "workspace_id":
            values[name] = [workspace_id] * len(rows)
        elif name == "metastore_id":
            values[name] = [None] * len(rows)
        elif name == "event_time":
            values[name] = [datetime.fromisoformat(r[name]) for r in rows]
        elif name == "event_date":
            values[name] = [date.fromisoformat(r[name]) for r in rows]
        elif name == "entity_metadata":
            values[name] = [_metadata(r[name]) for r in rows]
        elif name == "direct_access":
            values[name] = [bool(r[name]) for r in rows]
        else:
            values[name] = [r[name] for r in rows]
    return pa.table({name: pa.array(values[name], type=schema.field(name).type) for name in schema.names}, schema=schema)


def snapshot(table: str, ident: Identity, since: datetime | None, until: datetime | None, max_rows: int, account_id: str, workspace_id: str) -> pa.Table | None:
    """The rows of `table` that `ident` may see, newest first, as one Arrow table; None when more than `max_rows` of them are inside the window (a caller never gets a table cut
    short). `since` and `until` narrow what is read (the statement's own WHERE still applies on top)."""
    from app.kg.access import Gate  # local: the knowledge graph package imports the stores and the governance package

    principal = current_principal()
    gate = Gate(principal) if principal.get("id") and principal["id"] == ident.principal_id else None
    shown: list[dict[str, Any]] = []
    for stored in store.rows(table, since, until):
        row = _visible(dict(stored), table, gate)
        if row is None:
            continue
        if len(shown) >= max_rows:
            return None
        shown.append(row)
    return _arrow(table, shown, account_id, workspace_id)
