# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What an anomaly monitor measures: the metric catalog of a table and one collection of the chosen metrics.

Metric keys: `row_count`, `size_bytes`, `file_count`, `freshness_seconds` and `<kind>:<column>` with kind null_rate (fraction 0..1),
distinct, min, max or mean. All table statistics come from ONE aggregate statement through the governed engine, as the monitor owner for schedules and for "collect now".
A collection refuses (403) when a row filter or column mask applies to that owner: the series is shown to everyone who may read the table, so it must be measured on
the whole table. Delta file statistics and the last commit time are table metadata, read through `app.lake.delta`. Nothing but aggregates leaves this module.

Freshness (seconds since the table last changed), first source that answers:
  1. the monitor's chosen date/timestamp column: `max(column)` through the governed engine;
  2. Delta tables: the timestamp of the latest commit in the table history;
  3. fallback for everything else: the newest change event the catalog recorded for the table (dbt runs, DDL, loads made through the app).
Timestamps without a time zone are read as UTC.
"""
import math
import re
from datetime import date, datetime, time as dtime, timezone
from typing import Any

from app.engines import default_engine_name  # first: app.lake.delta and app.engines import each other
from app.lake import delta
from app.quality import common
from app.quality.common import QualityError
from app.stores import catalog as catalog_store

MAX_COLUMNS = 20          # a monitor measures at most this many distinct columns
DEFAULT_NULL_COLUMNS = 10
DEFAULT_MEAN_COLUMNS = 5

_NUMERIC = re.compile(r"^(u?(tiny|small|big|huge)?int(eger)?\d*|decimal|numeric|double|float\d*|real|number|money)\b", re.I)
_TIME = re.compile(r"^(timestamp|datetime|date)\b", re.I)
_RECENT_NAME = re.compile(r"updated|modified|loaded|ingest|event|created|_ts$|time", re.I)

LABELS = {
    "row_count": ("Row count", "count"),
    "size_bytes": ("Table size", "bytes"),
    "file_count": ("File count", "count"),
    "freshness_seconds": ("Freshness (time since last change)", "seconds"),
}
COLUMN_LABELS = {
    "null_rate": ("Null rate", "fraction"),
    "distinct": ("Distinct values", "count"),
    "min": ("Minimum", "value"),
    "max": ("Maximum", "value"),
    "mean": ("Mean", "value"),
}


def is_numeric(type_name: str) -> bool:
    return bool(_NUMERIC.match(type_name.strip()))


def is_time(type_name: str) -> bool:
    return bool(_TIME.match(type_name.strip()))


def parse_key(key: str) -> tuple[str, str | None]:
    kind, _, column = key.partition(":")
    return kind, (column or None)


def describe(key: str) -> dict[str, str | None]:
    """{label, unit, kind, column} for a metric key (also for keys of columns that no longer exist)."""
    kind, column = parse_key(key)
    if kind in LABELS:
        return {"label": LABELS[kind][0], "unit": LABELS[kind][1], "kind": kind, "column": None}
    label, unit = COLUMN_LABELS.get(kind, (kind, "value"))
    return {"label": f"{label}: {column}", "unit": unit, "kind": kind, "column": column}


def engine_name(engine: str | None) -> str:
    return engine or default_engine_name()


def _is_delta(fqn: str, engine: str | None) -> bool:
    c, s, t = common.split_fqn(fqn)
    try:
        return delta.is_delta(c, s, t, engine_name(engine))
    except Exception:  # noqa: BLE001 - a registry that cannot answer means "not a Delta table"
        return False


def _has_events(fqn: str) -> bool:
    return catalog_store.event_span(fqn)[1] is not None


def catalog(engine: str | None, fqn: str) -> dict[str, Any]:
    """The metrics a table offers: `[{key, kind, column, label, unit, group, available, reason, default}]`, its columns and the suggested freshness column."""
    eng = common.engine(engine)
    cols = common.require_columns(eng, fqn)
    is_delta = _is_delta(fqn, engine)
    time_cols = [c["name"] for c in cols if is_time(c["type"])]
    suggested = next((n for n in time_cols if _RECENT_NAME.search(n)), time_cols[0] if time_cols else None)
    fresh_ok = is_delta or bool(time_cols) or _has_events(fqn)
    metrics: list[dict[str, Any]] = []

    def add(key: str, group: str, available: bool = True, reason: str | None = None, default: bool = False) -> None:
        metrics.append({"key": key, **describe(key), "group": group, "available": available, "reason": reason, "default": default and available})

    add("row_count", "Table", default=True)
    add("freshness_seconds", "Table", fresh_ok, None if fresh_ok else "needs a Delta table, a date or timestamp column, or recorded change events",
        default=is_delta or bool(time_cols))
    add("size_bytes", "Table", is_delta, None if is_delta else "only Delta tables report file sizes", default=True)
    add("file_count", "Table", is_delta, None if is_delta else "only Delta tables report file counts", default=True)
    numeric_seen = 0
    for i, c in enumerate(cols):
        numeric = is_numeric(c["type"])
        add(f"null_rate:{c['name']}", c["name"], default=i < DEFAULT_NULL_COLUMNS)
        add(f"distinct:{c['name']}", c["name"])
        for kind in ("min", "max", "mean"):
            add(f"{kind}:{c['name']}", c["name"], numeric, None if numeric else "numeric columns only", default=kind == "mean" and numeric and numeric_seen < DEFAULT_MEAN_COLUMNS)
        numeric_seen += numeric
    return {"columns": cols, "delta": is_delta, "metrics": metrics, "freshness_columns": time_cols, "suggested_freshness_column": suggested}


def validate_metrics(engine: str | None, fqn: str, metrics: list[str] | None, freshness_column: str | None) -> tuple[list[str], str | None]:
    """The metric list and freshness column a monitor may store: known and available for this table, in a stable order, using at most
    MAX_COLUMNS columns. `metrics` None means the catalog's defaults; a non-Delta table with a date column measures freshness on it."""
    offered = catalog(engine, fqn)
    by_key = {m["key"]: m for m in offered["metrics"]}
    chosen = [m["key"] for m in offered["metrics"] if m["default"]] if metrics is None else list(dict.fromkeys(metrics))
    if not chosen:
        raise QualityError("choose at least one metric")
    for key in chosen:
        m = by_key.get(key)
        if m is None:
            raise QualityError(f"{fqn} has no metric '{key}'")
        if not m["available"]:
            raise QualityError(f"{m['label']} is not available for {fqn}: {m['reason']}")
    used = {m["column"] for k in chosen if (m := by_key[k])["column"]}
    if len(used) > MAX_COLUMNS:
        raise QualityError(f"a monitor can measure at most {MAX_COLUMNS} columns; {len(used)} were chosen")
    if freshness_column and freshness_column not in offered["freshness_columns"]:
        raise QualityError(f"'{freshness_column}' is not a date or timestamp column of {fqn}")
    order = {m["key"]: i for i, m in enumerate(offered["metrics"])}
    if "freshness_seconds" not in chosen:
        return sorted(chosen, key=order.__getitem__), None
    if not freshness_column and not offered["delta"]:
        freshness_column = offered["suggested_freshness_column"]
    return sorted(chosen, key=order.__getitem__), freshness_column or None


# ---------------------------------------------------------------- collection

def _number(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _aware(v: Any) -> datetime | None:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, date):
        return datetime.combine(v, dtime.min, timezone.utc)
    if isinstance(v, str):
        try:
            return _aware(datetime.fromisoformat(v.replace("Z", "+00:00")))
        except ValueError:
            return None
    return None


def measure(monitor: dict[str, Any]) -> tuple[dict[str, float], dict[str, str], dict[str, str]]:
    """Collect the monitor's metrics now as the current identity: (values, skipped {metric: reason}, sources {metric: where it came from}). QualityError (403) when a
    data policy limits that identity on the table: the series is shown to everyone who may read the table, so it must be measured on the whole table."""
    fqn, engine, wanted = monitor["fqn"], monitor["engine"], monitor["metrics"]
    common.require_whole_table(fqn, "a collection")
    eng = common.engine(engine)
    cols = {c["name"]: c for c in common.require_columns(eng, fqn)}
    ref = common.table_ref(fqn)
    values: dict[str, float] = {}
    skipped: dict[str, str] = {}
    sources: dict[str, str] = {}

    parts, slots = ["count(*)"], {}
    for key in wanted:
        kind, column = parse_key(key)
        if column is None:
            continue
        col = cols.get(column)
        if col is None:
            skipped[key] = f"column {column} no longer exists"
            continue
        q = common.quote(column)
        if kind == "null_rate":
            expr = f"count({q})"
        elif kind == "distinct":
            expr = f"count(distinct {q})"
        elif kind in ("min", "max", "mean") and is_numeric(col["type"]):
            expr = {"min": f"min({q})", "max": f"max({q})", "mean": f"avg({q})"}[kind]
        else:
            skipped[key] = "numeric columns only"
            continue
        slots[key] = len(parts)
        parts.append(expr)
    row = eng.execute(f"select {', '.join(parts)} from {ref}", 1).rows[0]
    n = int(row[0] or 0)
    if "row_count" in wanted:
        values["row_count"] = float(n)
    for key, i in slots.items():
        kind = parse_key(key)[0]
        v = _number(row[i])
        if kind == "null_rate":
            v = None if n == 0 or v is None else 1.0 - v / n
        if v is None:
            skipped[key] = "no values to aggregate"
        else:
            values[key] = v

    delta_keys = [k for k in wanted if k in ("size_bytes", "file_count")]
    needs_delta_commit = "freshness_seconds" in wanted
    stat: dict[str, float] = {}
    commit_ms: int | None = None
    if (delta_keys or needs_delta_commit) and _is_delta(fqn, engine):
        stat, commit_ms = _delta_metadata(fqn, engine)
    for k in delta_keys:
        if k in stat:
            values[k] = stat[k]
            sources[k] = "Delta table metadata"
        elif k not in skipped:
            skipped[k] = "not a Delta table"
    if needs_delta_commit:
        age, source = _freshness(eng, fqn, monitor, cols, ref, commit_ms)
        if age is None:
            skipped["freshness_seconds"] = source
        else:
            values["freshness_seconds"], sources["freshness_seconds"] = age, source
    return values, skipped, sources


def _delta_metadata(fqn: str, engine: str | None) -> tuple[dict[str, float], int | None]:
    """File count, bytes and the last commit time (ms) from the Delta log; nothing is read from the data files."""
    import pyarrow as pa

    c, s, t = common.split_fqn(fqn)
    with delta.using(engine_name(engine)):
        dt = delta.open_table(c, s, t)
    adds = pa.table(dt.get_add_actions(flatten=True))
    sizes = adds.column("size_bytes").to_pylist() if adds.num_rows else []
    history = dt.history(1)
    ts = history[0].get("timestamp") if history else None
    return {"size_bytes": float(sum(sizes)), "file_count": float(len(sizes))}, (int(ts) if ts is not None else None)


def _freshness(eng: Any, fqn: str, monitor: dict[str, Any], cols: dict[str, dict[str, Any]], ref: str, commit_ms: int | None) -> tuple[float | None, str]:
    """(seconds since the last change, source) or (None, reason)."""
    now = datetime.now(timezone.utc)
    column = monitor.get("freshness_column")
    if column:
        if column not in cols:
            return None, f"freshness column {column} no longer exists"
        latest = _aware(common.scalar(eng, f"select max({common.quote(column)}) from {ref}"))
        if latest is None:
            return None, f"{column} has no values"
        return max(0.0, (now - latest).total_seconds()), f"latest {column}"
    if commit_ms is not None:
        return max(0.0, now.timestamp() - commit_ms / 1000), "latest Delta commit"
    last = _aware(catalog_store.event_span(fqn)[1])
    if last is not None:
        return max(0.0, (now - last).total_seconds()), "latest recorded change event"
    return None, "no freshness source: choose a date or timestamp column"
