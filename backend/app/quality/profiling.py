# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Data profiling: summary statistics of a table, measured again and again so that a change shows (Databricks: data profiling, snapshot and time series profiles).

A table has one profile with a mode, a schedule and a sample cap. Each run measures every column once and stores one row per column (`stores/profiling.py`):
non-null count, null count and share, distinct count, and for numbers min, max, mean and standard deviation, for dates min and max, for a column whose values repeat
(at most 50 distinct values, each used about twice or more) the count of each value, and for numbers a 10 bin histogram. The drift of a run is its difference from the
run before it (`profile_drift.py`).

* Snapshot: the whole table at the time of the run.
* Time series: the last complete window of the timestamp column (5 or 30 minutes, 1 hour, 1 day, 1 week, 1 month or 1 year, in UTC), so a daily profile measures yesterday.
  Databricks computes every window of the last 30 days on the first refresh and slices by expressions; this measures one window per run and does not slice.

What a run measures is shown to everyone who may read the table, so it is measured on the whole table, as the table's owner (a schedule and "run now" alike):

* A row filter that applies to that account refuses the run: the counts would be those of the rows that person may see.
* A column mask that applies to that account marks the column `masked`: it keeps no count and no value, because they would describe the masked values. The other columns,
  and the row count, are not touched by a mask.
* A column tagged `pii.*` is `sensitive`: counts and the distinct count only, never a minimum, maximum, mean, histogram or value.
* A view over a table a policy limits for the account is refused too (the engine reports that a policy rewrote the statement).

Runs are bounded: at most `sample_rows` rows are read (a random sample on DuckDB, the first rows elsewhere; the run records that it sampled and how many rows), every
statement shares one wall-clock budget (`scheduler.bounded`) and a statement that outlives it is interrupted. One run of a table at a time (409), and one run per schedule slot.
"""
import logging
import math
import re
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.engines import EngineError
from app.governance.rewrite import DataPolicyDenied
from app.quality import common, expectations, profile, profile_drift, runner, scheduler
from app.quality.common import QualityError
from app.quality.scheduler import RunTimeout
from app.stores import catalog as catalog_store
from app.stores import profiling as store

log = logging.getLogger("uvicorn.error")

MODES = ("snapshot", "time_series")
GRANULARITIES: dict[str, str] = {
    "5_minutes": "5 minutes", "30_minutes": "30 minutes", "1_hour": "1 hour", "1_day": "1 day", "1_week": "1 week", "1_month": "1 month", "1_year": "1 year",
}
_STEP_SECONDS = {"5_minutes": 300, "30_minutes": 1800, "1_hour": 3600, "1_day": 86_400, "1_week": 7 * 86_400}
DEFAULT_SAMPLE = runner.DEFAULT_SAMPLE
MIN_SAMPLE = runner.MIN_SAMPLE
MAX_SAMPLE = runner.MAX_SAMPLE
MAX_COLUMNS = profile.MAX_COLUMNS
TOP_VALUES = 5            # the values a column view shows
DISTRIBUTION_LIMIT = 50   # a column keeps the count of each value when it has at most this many
DISTRIBUTION_COLUMNS = 20  # columns per run that keep value counts
CHUNK = 25                # numeric columns per histogram statement
VALUE_CHARS = 80
_TZ_TYPE = re.compile(r"with time zone|timestamptz|\btz\b", re.I)


# ---------------------------------------------------------------- windows

def window(granularity: str, now_ms: int) -> tuple[int, int]:
    """The last complete window of `granularity` before `now_ms` as (start, end) in epoch ms, aligned in UTC: a day starts at midnight, a week on Monday, a month on the 1st."""
    now = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
    if granularity in _STEP_SECONDS:
        step = _STEP_SECONDS[granularity]
        if granularity == "1_week":  # the Monday of this week
            end = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
            return int((end - timedelta(days=7)).timestamp() * 1000), int(end.timestamp() * 1000)
        end_s = int(now_ms // 1000 // step * step)
        return (end_s - step) * 1000, end_s * 1000
    if granularity == "1_month":
        end = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        start = (end - timedelta(days=1)).replace(day=1)
    elif granularity == "1_year":
        end = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        start = end.replace(year=end.year - 1)
    else:
        raise QualityError(f"granularity must be one of {', '.join(GRANULARITIES)}")
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


def _literal(engine: str, column_type: str, ms: int) -> str:
    """A timestamp literal in UTC that compares with a column of this type: with a time zone for a column that has one."""
    text = datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if _TZ_TYPE.search(column_type):
        return f"TIMESTAMP '{text}+00:00'" if engine == "spark" else f"TIMESTAMPTZ '{text}+00'"
    return f"TIMESTAMP '{text}'"


# ---------------------------------------------------------------- configuration

def options() -> dict[str, Any]:
    return {"modes": list(MODES), "granularities": [{"value": k, "label": v} for k, v in GRANULARITIES.items()],
            "limits": {"min_sample_rows": MIN_SAMPLE, "max_sample_rows": MAX_SAMPLE, "default_sample_rows": DEFAULT_SAMPLE, "max_columns": MAX_COLUMNS,
                       "min_interval_minutes": scheduler.MIN_INTERVAL_SECONDS // 60, "run_timeout_seconds": int(scheduler.RUN_TIMEOUT_SECONDS)}}


def time_columns(engine: str | None, fqn: str) -> list[str]:
    """Names of the date and timestamp columns of the table, empty when it cannot be read."""
    try:
        return [c["name"] for c in common.columns(common.engine(engine), fqn) if expectations.is_time(c["type"])]
    except (QualityError, EngineError):
        return []


def normalize(body: dict[str, Any], fqn: str, existing: dict[str, Any] | None, owner: str, now: int) -> dict[str, Any]:
    """The configuration to store from request fields, validated; QualityError says what to fix. A schedule that is unchanged keeps its next run, so saving the same
    configuration twice changes nothing."""
    mode = body.get("mode")
    if mode not in MODES:
        raise QualityError(f"mode must be one of {', '.join(MODES)}")
    engine = body.get("engine") or None
    eng = common.engine(engine)
    common.table_kind(eng, fqn)
    ts_column, granularity = None, None
    if mode == "time_series":
        if eng.name == "chdb":
            raise QualityError("time series profiles are not available on chDB: use a snapshot profile")
        ts_column, granularity = (body.get("timestamp_column") or "").strip(), body.get("granularity")
        if not ts_column:
            raise QualityError("choose the timestamp column of a time series profile")
        if granularity not in GRANULARITIES:
            raise QualityError(f"granularity must be one of {', '.join(GRANULARITIES)}")
        column = next((c for c in common.require_columns(eng, fqn) if c["name"] == ts_column), None)
        if column is None or not expectations.is_time(column["type"]):
            raise QualityError(f"'{ts_column}' is not a date or timestamp column of {fqn}")
    sample = body.get("sample_rows")
    sample = DEFAULT_SAMPLE if sample is None else sample
    if isinstance(sample, bool) or not isinstance(sample, int) or not MIN_SAMPLE <= sample <= MAX_SAMPLE:
        raise QualityError(f"sample_rows must be a whole number between {MIN_SAMPLE:,} and {MAX_SAMPLE:,}")
    cron = " ".join((body.get("cron") or "").split()) or None
    zone = (body.get("timezone") or "UTC").strip() or "UTC"
    enabled = bool(body.get("enabled", True))
    try:
        if cron:
            scheduler.validate(cron, zone, firing=enabled)
        else:
            ZoneInfo(zone)
    except ZoneInfoNotFoundError as e:
        raise QualityError(f"schedule: unknown time zone '{zone}'") from e
    except ValueError as e:
        raise QualityError(f"schedule: {e}") from e
    scheduled = bool(cron) and enabled
    unchanged = existing is not None and existing["cron"] == cron and existing["timezone"] == zone and existing["enabled"] == enabled and existing["next_run_at"] is not None
    return {"engine": engine, "mode": mode, "timestamp_column": ts_column, "granularity": granularity, "sample_rows": sample, "cron": cron, "timezone": zone,
            "enabled": enabled, "owner": owner, "next_run_at": (existing["next_run_at"] if unchanged else scheduler.next_fire(cron, zone, now)) if scheduled else None}


# ---------------------------------------------------------------- starting a run

def _values(cfg: dict[str, Any], trigger: str, run_by: str | None, slot: int | None) -> dict[str, Any]:
    start, end = window(cfg["granularity"], common.now_ms()) if cfg["mode"] == "time_series" else (None, None)
    return {"engine": cfg["engine"], "trigger": trigger, "run_by": run_by, "slot": slot, "mode": cfg["mode"], "timestamp_column": cfg["timestamp_column"],
            "granularity": cfg["granularity"], "window_start": start, "window_end": end, "sample_rows": cfg["sample_rows"]}


def begin(cfg: dict[str, Any], trigger: str, run_by: str | None, slot: int | None = None) -> int | None:
    """Check the table and the data policies for the current identity and record a running run. QualityError: the table does not exist (404), a row filter applies (403),
    a manual run finds one running (409). A scheduled run that finds its slot taken or the table busy returns None: someone else is doing it."""
    fqn = cfg["fqn"]
    common.table_kind(common.engine(cfg["engine"]), fqn)
    row_filter, _masked = common.policies_on(fqn)
    if row_filter:
        raise QualityError(f"A row filter applies to the account that runs this profile on {fqn}, so the counts would cover only the rows it may see, and everyone who reads the "
                           "profile would take them for the whole table. Ask someone the policy does not cover to own this profile.", 403)
    run_id = store.start_run(fqn, _values(cfg, trigger, run_by, slot), common.now_ms())
    if run_id is None and slot is None:
        raise QualityError("a profile of this table is already running", 409)
    return run_id


# ---------------------------------------------------------------- measuring

def _num(v: Any) -> int | float | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    try:
        f = float(v) if isinstance(v, (float, Decimal)) else None
    except (TypeError, ValueError):
        return None
    return f if f is not None and math.isfinite(f) else None


def _kind(column_type: str) -> str:
    if expectations.is_numeric(column_type):
        return "numeric"
    if expectations.is_time(column_type):
        return "time"
    if expectations.is_text(column_type):
        return "text"
    return "bool" if "bool" in column_type.lower() else "other"


def _sensitive(fqn: str) -> set[str]:
    return {col.lower() for col, tags in catalog_store.column_tags(fqn).items() if any(t["key"].startswith("pii.") for t in tags)}


def _plan(cols: list[dict[str, Any]], masked: set[str], sensitive: set[str]) -> list[dict[str, Any]]:
    """One entry per column of the table: what to measure, or why it is not measured."""
    plan = []
    for i, c in enumerate(cols):
        name, ctype = c["name"], str(c["type"])
        entry = {"column": name, "type": ctype, "kind": _kind(ctype), "status": "ok", "reason": None}
        if name.lower() in masked:
            entry.update(status="masked", reason="a column mask applies to the account that ran this profile, so its values are not measured")
        elif i >= MAX_COLUMNS:
            entry.update(status="skipped", reason=f"the profile measures the first {MAX_COLUMNS} columns")
        elif entry["kind"] == "other":
            entry.update(status="skipped", reason=f"{ctype} columns are not profiled")
        elif name.lower() in sensitive:
            entry.update(status="sensitive", reason="tagged pii: counts only, no value, range or histogram is stored")
        plan.append(entry)
    return plan


def _columns_sql(entry: dict[str, Any]) -> list[str]:
    q = common.quote(entry["column"])
    out = [f"count({q})", f"count(distinct {q})"]
    if entry["status"] == "sensitive":
        return out
    if entry["kind"] == "numeric":
        out += [f"min({q})", f"max({q})", f"avg({q})", f"stddev_samp({q})"]
    elif entry["kind"] == "time":
        out += [f"min({q})", f"max({q})"]
    return out


def _fill(entry: dict[str, Any], values: list[Any], rows: int) -> None:
    count, distinct = int(values[0] or 0), int(values[1] or 0)
    entry.update(count=count, num_nulls=rows - count, percent_null=(rows - count) / rows * 100 if rows else None, distinct_count=distinct,
                 percent_distinct=distinct / count * 100 if count else None)
    if entry["status"] == "sensitive":
        return
    if entry["kind"] == "numeric":
        entry.update(min=_num(values[2]), max=_num(values[3]), avg=_num(values[4]), stddev=_num(values[5]))
    elif entry["kind"] == "time":
        entry.update(min=common.jsonable(values[2]), max=common.jsonable(values[3]))


def _aggregate(eng: Any, src: str, entries: list[dict[str, Any]]) -> int:
    """Measure the counts and ranges of `entries` with one statement over `src` (one per column when the engine rejects the combined one) and return the rows profiled."""
    parts, slots = ["count(*)"], []
    for e in entries:
        exprs = _columns_sql(e)
        slots.append((e, len(parts), len(exprs)))
        parts += exprs
    try:
        row = eng.execute(f"select {', '.join(parts)} from {src}", 1).rows[0]
        rows = int(row[0] or 0)
        for e, at, size in slots:
            _fill(e, list(row[at:at + size]), rows)
        return rows
    except (RunTimeout, DataPolicyDenied):
        raise
    except EngineError:
        pass
    rows = None
    for e, _at, _size in slots:
        try:
            row = eng.execute(f"select count(*), {', '.join(_columns_sql(e))} from {src}", 1).rows[0]
        except (RunTimeout, DataPolicyDenied):
            raise
        except EngineError:
            e.update(status="skipped", reason="the engine could not aggregate this column")
            continue
        rows = int(row[0] or 0)
        _fill(e, list(row[1:]), rows)
    if rows is None:
        raise QualityError("the engine could not aggregate any column of this table")
    return rows


def _distributions(eng: Any, src: str, entries: list[dict[str, Any]]) -> None:
    """The count of each value of the columns whose values repeat. A column keeps them only when it has at most DISTRIBUTION_LIMIT distinct values and each value is used
    about twice or more, so a key or an identifier never lands in the profile; dates and sensitive columns never do."""
    eligible = [e for e in entries if e["status"] == "ok" and e["kind"] in ("text", "bool", "numeric") and e.get("count")
                and 0 < e["distinct_count"] <= DISTRIBUTION_LIMIT and e["distinct_count"] * 2 <= e["count"]]
    eligible.sort(key=lambda e: e["kind"] == "numeric")  # categorical columns first, the order of the table within each kind
    for e in eligible[:DISTRIBUTION_COLUMNS]:
        q = common.quote(e["column"])
        try:
            rows = eng.execute(f"select {q}, count(*) from {src} where {q} is not null group by {q} order by 2 desc, 1 limit {DISTRIBUTION_LIMIT + 1}", DISTRIBUTION_LIMIT + 1).rows
        except (RunTimeout, DataPolicyDenied):
            raise
        except EngineError:
            continue
        if 0 < len(rows) <= DISTRIBUTION_LIMIT:
            e["distribution"] = [[str(common.jsonable(v))[:VALUE_CHARS], int(n)] for v, n in rows]
            e["distribution_rows"] = sum(int(n) for _v, n in rows)


def _histograms(eng: Any, src: str, entries: list[dict[str, Any]]) -> None:
    """A 10 bin histogram of each numeric column over its own range: the first bin takes everything below its upper edge and the last everything from its lower edge up, so a
    value a later sample adds outside the range of the first statement is still counted."""
    numeric = [e for e in entries if e["status"] == "ok" and e["kind"] == "numeric" and e.get("min") is not None and e.get("max") is not None and e.get("count")]
    for e in numeric:
        if e["min"] == e["max"]:
            e["histogram"] = {"lo": e["min"], "hi": e["max"], "counts": [e["count"]]}
    ranged = [e for e in numeric if e["min"] < e["max"]]
    for at in range(0, len(ranged), CHUNK):
        chunk = ranged[at:at + CHUNK]
        parts = []
        for e in chunk:
            q, lo, hi = common.quote(e["column"]), float(e["min"]), float(e["max"])
            edges = [repr(lo + (hi - lo) * i / profile_drift.BINS) for i in range(1, profile_drift.BINS)]
            bounds = [f"{q} < {edges[0]}", *[f"{q} >= {a} and {q} < {b}" for a, b in zip(edges, edges[1:])], f"{q} >= {edges[-1]}"]
            parts += [f"sum(case when {b} then 1 else 0 end)" for b in bounds]
        try:
            row = eng.execute(f"select {', '.join(parts)} from {src}", 1).rows[0]
        except (RunTimeout, DataPolicyDenied):
            raise
        except EngineError:
            continue
        for i, e in enumerate(chunk):
            e["histogram"] = {"lo": float(e["min"]), "hi": float(e["max"]), "counts": [int(n or 0) for n in row[i * profile_drift.BINS:(i + 1) * profile_drift.BINS]]}


def _source(engine: str, table: str, where: str | None, total: int, cap: int) -> str:
    """What the statements read: the table (or its window) when it fits in the cap, else a sample of it: random on DuckDB, the first rows elsewhere."""
    inner = f"select * from {table}" + (f" where {where}" if where else "")
    if total <= cap:
        return f"({inner}) as s" if where else table
    return f"(select * from ({inner}) using sample {cap} rows) as s" if engine == "duckdb" else f"({inner} limit {cap}) as s"


def _measure(eng: Any, run: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Profile the table as the current identity through `eng` (the run's budgeted engine): {row_count, rows_profiled, sampled, metrics}."""
    fqn = run["fqn"]
    cols = common.require_columns(eng, fqn)
    row_filter, masked = common.policies_on(fqn)
    if row_filter:
        raise QualityError(f"A row filter applies to the account that runs this profile on {fqn}, so the counts would cover only part of the table.", 403)
    where = None
    if run["mode"] == "time_series":
        ts = next((c for c in cols if c["name"] == run["timestamp_column"]), None)
        if ts is None or not expectations.is_time(ts["type"]):
            raise QualityError(f"'{run['timestamp_column']}' is no longer a date or timestamp column of {fqn}")
        if ts["name"].lower() in masked:
            raise QualityError(f"A column mask applies to the timestamp column {ts['name']} for the account that runs this profile, so the window cannot be cut from real values.", 403)
        q = common.quote(ts["name"])
        where = f"{q} >= {_literal(eng.name, ts['type'], run['window_start'])} and {q} < {_literal(eng.name, ts['type'], run['window_end'])}"
    table = common.table_ref(fqn)
    counted = eng.execute(f"select count(*) from {table}" + (f" where {where}" if where else ""), 1)
    if counted.governed and not masked:
        raise QualityError(f"A data policy limits the account that runs this profile on a table that {fqn} reads, so the counts would cover only part of the data.", 403)
    total = int(counted.rows[0][0] or 0)
    cap = cfg["sample_rows"]
    src = _source(eng.name, table, where, total, cap)
    entries = _plan(cols, masked, _sensitive(fqn))
    measured = [e for e in entries if e["status"] in ("ok", "sensitive")]
    rows_profiled = _aggregate(eng, src, measured) if measured else min(total, cap)
    if total:
        _distributions(eng, src, measured)
        _histograms(eng, src, measured)
    metrics = [{**{k: e.get(k) for k in ("count", "num_nulls", "percent_null", "distinct_count", "percent_distinct", "min", "max", "avg", "stddev", "distribution",
                                         "distribution_rows", "histogram")}, "column": e["column"], "type": e["type"], "status": e["status"], "reason": e["reason"]}
               for e in entries]
    return {"row_count": total, "rows_profiled": rows_profiled, "sampled": total > cap, "metrics": metrics}


def execute(run_id: int, cfg: dict[str, Any]) -> None:
    """Profile the table as the current identity and store the run with its drift. Never raises: the outcome is the status of the run."""
    run = store.get_run(run_id)
    if run is None:
        return
    done = False
    try:
        with scheduler.bounded(common.engine(cfg["engine"])) as eng:
            out = _measure(eng, run, cfg)
        previous = store.previous_comparable(run)
        drift = []
        if previous is not None:
            before = int(previous["row_count"]) if previous["row_count"] is not None else None
            drift = profile_drift.run_drift(out["metrics"], store.metrics_of(previous["id"]), None if before is None else out["row_count"] - before)
        store.finish_run(run_id, status="success", now=common.now_ms(), row_count=out["row_count"], rows_profiled=out["rows_profiled"], sampled=out["sampled"],
                         metrics=out["metrics"], drift=drift, compared_run_id=previous["id"] if previous else None)
        done = True
    except (QualityError, DataPolicyDenied) as e:
        status = "refused" if isinstance(e, DataPolicyDenied) or e.status == 403 else "failed"  # type: ignore[union-attr]
        store.finish_run(run_id, status=status, now=common.now_ms(), error=str(e)[:300])
        done = True
    except EngineError as e:
        store.finish_run(run_id, status="failed", now=common.now_ms(), error=str(e)[:300])
        done = True
    except Exception as e:  # noqa: BLE001 - the run must end, and the message of a library error could quote a value, so only its type is kept
        log.warning("data profile %s of %s failed: %s", run_id, cfg["fqn"], type(e).__name__)
        store.finish_run(run_id, status="failed", now=common.now_ms(), error=f"the profile failed ({type(e).__name__})")
        done = True
    finally:
        if not done:  # a BaseException (the process is stopping): do not leave the table looking busy
            store.finish_run(run_id, status="failed", now=common.now_ms(), error="interrupted")


# ---------------------------------------------------------------- schedule

def run_scheduled(fqn: str, slot: int) -> None:
    """One scheduled run, on the scheduler pool as the owner of the profile. A slot that has a run already, or a table that is busy, does nothing; a run that cannot start
    (a row filter limits the owner, the table is gone) is recorded with its reason, so the Profile tab shows why nothing was measured."""
    cfg = store.get_config(fqn)
    if cfg is None or not cfg["enabled"]:
        return
    try:
        run_id = begin(cfg, "schedule", cfg["owner"], slot)
    except QualityError as e:
        if e.status != 409:
            store.record_finished(fqn, _values(cfg, "schedule", cfg["owner"], slot), common.now_ms(), "refused" if e.status == 403 else "failed", str(e)[:300])
        return
    if run_id is not None:
        execute(run_id, cfg)


def _gone(cfg: dict[str, Any], slot: int, message: str) -> None:
    store.record_finished(cfg["fqn"], _values(cfg, "schedule", cfg["owner"], slot), common.now_ms(), "failed", message[:300])


_BOOT = common.now_ms()
_recovered = False
_guard = threading.Lock()


def tick(now: int) -> None:
    """Scheduler tick: advance the next run of every due profile first, then run it as the profile's owner. Missed slots are skipped."""
    global _recovered
    with _guard:
        first, _recovered = not _recovered, True
    if first:
        store.fail_interrupted(_BOOT)  # runs left running by a previous process can never finish and would block the table for good
    for cfg in store.due_configs(now):
        slot = cfg["next_run_at"]
        store.set_next_run(cfg["fqn"], scheduler.next_fire(cfg["cron"], cfg["timezone"], now))
        if not scheduler.is_stale(slot, now):
            scheduler.submit(cfg["owner"], run_scheduled, cfg["fqn"], slot, gone=lambda message, c=cfg, s=slot: _gone(c, s, message))


def register() -> None:
    scheduler.register("profiling", tick)
    scheduler.start()
