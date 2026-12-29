# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Lineage events (SQLite, <state>/lineage.sqlite): the rows behind `system.access.table_lineage` and `system.access.column_lineage`.

One row per write event and source: the tables a statement, job task, ingestion or dbt run read, the table it wrote, who did it, which entity (notebook, job, pipeline,
query) it ran in and its statement id. Nothing in here is SQL text: names, entity ids and times only. The columns are Databricks' (docs.databricks.com/gcp/en/admin/
system-tables/lineage) except `account_id`, `metastore_id` and `workspace_id`, which every row of an environment shares and which the SQL table adds when it is read.

Bounded in three ways: a rolling `RETENTION_DAYS` window that `purge` enforces (a daily thread, `app/ops/lineage_retention.py`) and that readers apply even before a
purge has run, a row cap per table that `purge` trims oldest first, and per statement caps that the capture applies (`app/governance/lineage_capture.py`).

Idempotent per statement id: a statement that is captured twice (a retry, a nested call) inserts nothing the second time, because the rows of one statement are unique
over (statement id, source, target[, columns]). A row without a statement id (a job task, ingestion, dbt) has no such key and is always a new event.
"""
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from app.paths import data_file
from app.stores import sealing

DB_PATH = data_file("lineage.sqlite")
RETENTION_DAYS = 365  # Databricks keeps a rolling year; older events are removed
MAX_ROWS = {"table_lineage": 1_000_000, "column_lineage": 5_000_000}  # a purge trims the oldest rows beyond this
TABLES = tuple(MAX_ROWS)

_COMMON = ("entity_type", "entity_id", "entity_run_id")
_TAIL = ("created_by", "event_time", "event_date", "record_id", "event_id", "statement_id", "entity_metadata", "direct_access")


def _side(prefix: str) -> tuple[str, ...]:
    return (f"{prefix}_table_full_name", f"{prefix}_table_catalog", f"{prefix}_table_schema", f"{prefix}_table_name", f"{prefix}_path", f"{prefix}_type")


# Databricks' columns without the three ids every row of an environment shares, in Databricks' order.
COLUMNS = {
    "table_lineage": (*_COMMON, *_side("source"), *_side("target"), *_TAIL),
    "column_lineage": (*_COMMON, *_side("source"), "source_column_name", *_side("target"), "target_column_name", *_TAIL),
}

_SCHEMA = """
create table if not exists table_lineage (
    entity_type text, entity_id text, entity_run_id text,
    source_table_full_name text, source_table_catalog text, source_table_schema text, source_table_name text, source_path text, source_type text,
    target_table_full_name text, target_table_catalog text, target_table_schema text, target_table_name text, target_path text, target_type text,
    created_by text, event_time text not null, event_date text not null, record_id text not null, event_id text not null, statement_id text,
    entity_metadata text, direct_access integer not null
);
create index if not exists table_lineage_time on table_lineage (event_time);
create unique index if not exists table_lineage_once on table_lineage (statement_id, ifnull(source_table_full_name, ''), target_table_full_name, direct_access)
    where statement_id is not null;
create table if not exists column_lineage (
    entity_type text, entity_id text, entity_run_id text,
    source_table_full_name text, source_table_catalog text, source_table_schema text, source_table_name text, source_path text, source_type text,
    source_column_name text,
    target_table_full_name text, target_table_catalog text, target_table_schema text, target_table_name text, target_path text, target_type text,
    target_column_name text,
    created_by text, event_time text not null, event_date text not null, record_id text not null, event_id text not null, statement_id text,
    entity_metadata text, direct_access integer not null
);
create index if not exists column_lineage_time on column_lineage (event_time);
create unique index if not exists column_lineage_once on column_lineage (statement_id, source_table_full_name, source_column_name, target_table_full_name, target_column_name)
    where statement_id is not null;
"""

# What `entity_metadata` may name (the keys of Databricks' struct, flattened): job_info.{job_id, job_run_id}, dlt_pipeline_info.{dlt_pipeline_id, dlt_update_id} and the rest.
METADATA_KEYS = ("job_id", "job_run_id", "notebook_id", "sql_query_id", "dashboard_id", "legacy_dashboard_id", "dlt_pipeline_id", "dlt_update_id", "genie_space_id", "alert_id")
ENTITY_TYPES = ("NOTEBOOK", "JOB", "PIPELINE", "DASHBOARD_V3", "DBSQL_DASHBOARD", "DBSQL_QUERY")
RELATION_TYPES = ("TABLE", "PATH", "VIEW", "MATERIALIZED_VIEW", "METRIC_VIEW", "STREAMING_TABLE")

_init_lock = threading.Lock()
_initialized = False


@dataclass(frozen=True)
class Ref:
    """A table or view: its three names as the catalog holds them, and its type (`RELATION_TYPES`)."""
    catalog: str
    schema: str
    name: str
    type: str = "TABLE"

    @property
    def full_name(self) -> str:
        return f"{self.catalog}.{self.schema}.{self.name}"


@dataclass(frozen=True)
class Edge:
    """`source` was read to write `target`. `source` is None for a write with no table behind it (ingestion, VALUES). `direct` is False for a table reached through a view."""
    source: Ref | None
    target: Ref
    direct: bool = True


@dataclass(frozen=True)
class ColumnEdge:
    source: Ref
    source_column: str
    target: Ref
    target_column: str


@dataclass
class Event:
    """What one capture records: who did it, in which entity, under which statement, and the edges."""
    created_by: str | None
    statement_id: str | None = None
    entity_type: str | None = None
    entity_id: str | None = None
    entity_run_id: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    columns: list[ColumnEdge] = field(default_factory=list)
    when: datetime | None = None  # UTC; now when None


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(tzinfo=None).isoformat(timespec="microseconds") if value.tzinfo else value.isoformat(timespec="microseconds")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    sealing.harden(conn)
    try:
        if not _initialized:
            with _init_lock:
                conn.executescript(_SCHEMA)
                _initialized = True
        yield conn
        conn.commit()
    finally:
        conn.close()


def _side_values(ref: Ref | None) -> tuple[Any, ...]:
    if ref is None:
        return (None,) * 6
    return (ref.full_name, ref.catalog, ref.schema, ref.name, None, ref.type)


def record(event: Event) -> tuple[int, int]:
    """Stores the rows of `event`; returns (table rows, column rows) that were new. A repeat of a statement id inserts nothing."""
    if not event.edges and not event.columns:
        return 0, 0
    when = event.when or _now()
    time_text, date_text = _iso(when), when.date().isoformat()
    event_id = str(uuid.uuid4())
    metadata = json.dumps({k: v for k, v in event.metadata.items() if k in METADATA_KEYS and v is not None}, separators=(",", ":")) if event.metadata else None
    shared = (event.entity_type, event.entity_id, event.entity_run_id)
    tail = (event.created_by, time_text, date_text)
    marks = {t: ",".join("?" * len(COLUMNS[t])) for t in TABLES}
    added = [0, 0]
    with _connect() as c:
        for edge in event.edges:
            cur = c.execute(f"insert or ignore into table_lineage ({','.join(COLUMNS['table_lineage'])}) values ({marks['table_lineage']})",
                            (*shared, *_side_values(edge.source), *_side_values(edge.target), *tail, str(uuid.uuid4()), event_id, event.statement_id, metadata, int(edge.direct)))
            added[0] += cur.rowcount
        for col in event.columns:
            cur = c.execute(f"insert or ignore into column_lineage ({','.join(COLUMNS['column_lineage'])}) values ({marks['column_lineage']})",
                            (*shared, *_side_values(col.source), col.source_column, *_side_values(col.target), col.target_column, *tail, str(uuid.uuid4()), event_id,
                             event.statement_id, metadata, 1))
            added[1] += cur.rowcount
    return added[0], added[1]


def window_start(now: datetime | None = None) -> datetime:
    """The oldest event time a reader may see: one retention period ago."""
    return (now or _now()) - timedelta(days=RETENTION_DAYS)


def rows(table: str, since: datetime | None = None, until: datetime | None = None) -> Iterator[sqlite3.Row]:
    """The events of `table` inside the retention window (and between `since` and `until`, naive UTC, both inclusive when given), newest first. Read-only."""
    if table not in TABLES:
        raise ValueError(f"unknown lineage table: {table}")
    where, args = ["event_time >= ?"], [_iso(window_start())]
    if since is not None:
        where.append("event_time >= ?")
        args.append(_iso(since))
    if until is not None:
        where.append("event_time <= ?")
        args.append(_iso(until))
    with _connect() as c:
        cursor = c.execute(f"select * from {table} where {' and '.join(where)} order by event_time desc, rowid desc", args)
        while batch := cursor.fetchmany(2000):
            yield from batch


def purge(now: datetime | None = None) -> dict[str, int]:
    """Removes the events older than the retention window and, per table, the oldest beyond the row cap. Returns the rows removed per table; a repeat removes nothing more."""
    cutoff = _iso(window_start(now))
    removed = {}
    with _connect() as c:
        for table in TABLES:
            old = c.execute(f"delete from {table} where event_time < ?", (cutoff,)).rowcount
            over = c.execute(f"select count(*) from {table}").fetchone()[0] - MAX_ROWS[table]
            extra = c.execute(f"delete from {table} where rowid in (select rowid from {table} order by event_time, rowid limit ?)", (over,)).rowcount if over > 0 else 0
            removed[table] = old + extra
    return removed
