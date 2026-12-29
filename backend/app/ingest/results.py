# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a run records about the tables it wrote: the run's table list and schema changes, the catalog events, and the lineage."""
from datetime import datetime, timezone
from typing import Any

from app.engines import get_engine
from app.governance import context as governance
from app.governance import lineage_capture
from app.ingest import sink
from app.stores import catalog as catalog_store
from app.stores.lineage_events import Ref

LOGGED_TABLES = 200  # a pipeline of 10,000 tables does not write 10,000 lines about them; the tables view lists them all


def stamp() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def record(p: dict[str, Any], run_id: int, results: list[sink.TableResult], log: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Writes the catalog events and the lineage of the tables a run loaded, and returns (the run's table list, its schema changes)."""
    tgt = p["target"]
    at = stamp()
    changes: list[dict[str, Any]] = []
    tables_out = []
    cat = sink.catalog_of(get_engine(tgt["engine"]), tgt["schema_name"])
    for n, r in enumerate(results):
        tables_out.append({"name": r.name, "schema": tgt["schema_name"], "catalog": cat, "rows": r.rows, "action": r.action})
        if r.action == "created":
            changes.append({"table": r.name, "kind": "table_created", "columns": len(r.columns)})
        changes += [{"table": r.name, "kind": "column_added", "column": c["name"], "type": c["type"]} for c in r.added_columns]
        changes += [{"table": r.name, "kind": "column_dropped", "column": c} for c in r.dropped_columns]
        if n < LOGGED_TABLES:
            log.append(f"[{at}] {r.action} {tgt['schema_name']}.{r.name}: {r.rows:,} rows")
        elif n == LOGGED_TABLES:
            log.append(f"[{at}] and {len(results) - LOGGED_TABLES} more tables (see the tables view)")
        if cat:
            catalog_store.add_event(f"{cat}.{tgt['schema_name']}.{r.name}", "dlt ingest", "ingestion",
                                    f"{r.action}, {r.rows:,} rows, pipeline '{p['name']}' run {run_id}", None, f"ingest:{run_id}:{r.name}", "success")
    if cat and results:  # ingestion runs no statement through the governed engine: it names what it wrote (`system.access.table_lineage`, a write with no source table)
        with lineage_capture.entity("PIPELINE", p["id"], run_id, dlt_pipeline_id=p["id"], dlt_update_id=run_id):
            lineage_capture.record_writes([Ref(cat, tgt["schema_name"], r.name) for r in results], governance.current_principal()["username"])
    return tables_out, changes
