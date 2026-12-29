# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Evaluates expectation definitions against a table with Great Expectations.

Design: Great Expectations' own SQL datasource would open a second connection to the database and skip row filters and column masks, so the
data is read through the governed engine instead (`common.engine`), as the principal that is running:

* Row level checks (not_null, unique, between, in_set, regex, length_between, mean_between) run on a pandas DataFrame of one governed
  `select <needed columns>` sample (default 100 000 rows, at most 500 000) with GE's pandas execution engine.
* Table level checks (row_count_between, freshness, custom_sql) are measured with governed aggregate SQL over the whole table (count(*),
  max(column), count of the rows the custom SELECT returns). The single measured number goes into a one row DataFrame and GE
  (ExpectColumnValuesToBeBetween) still gives the verdict, so they are exact even when the column checks ran on a sample.

Results hold counts, percents and aggregate observed values only: no unexpected value lists, no cell values. GE analytics is switched off
before the import (it would otherwise phone home) and the import is lazy because it takes seconds.
"""
import os
import re
import sys
import threading
import time
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from app.engines import EngineError
from app.quality import common, expectations
from app.quality.common import QualityError

DEFAULT_SAMPLE = 100_000
MAX_SAMPLE = 500_000
MIN_SAMPLE = 1_000
_ge: Any = None
_ge_lock = threading.Lock()  # one validation at a time: GE contexts hold global state and the metric engine is CPU heavy
_QUOTED = re.compile(r"'[^']*'")


def _gx() -> tuple[Any, Any]:
    global _ge
    if _ge is None:
        os.environ["GX_ANALYTICS_ENABLED"] = "false"
        # Under the reloading server `__main__` has neither a spec nor a file, which makes pyspark (imported by Great Expectations'
        # compatibility layer) believe it runs doctests and call sys.exit(0). Give `__main__` a file name for the length of the import.
        main = sys.modules["__main__"]
        shim = getattr(main, "__spec__", None) is None and not hasattr(main, "__file__")
        if shim:
            main.__file__ = "<server>"
        try:
            import great_expectations as gx
            import great_expectations.expectations as gxe
        finally:
            if shim:
                del main.__file__
        _ge = (gx, gxe)
    return _ge


def safe_message(e: BaseException, limit: int = 300) -> str:
    """First line of an error with quoted literals removed: database errors such as failed casts quote the offending cell value."""
    line = (str(e).strip().splitlines() or [type(e).__name__])[0]
    return _QUOTED.sub("'...'", line)[:limit]


def sample_size(requested: int | None) -> int:
    if requested is None:
        return DEFAULT_SAMPLE
    return max(MIN_SAMPLE, min(int(requested), MAX_SAMPLE))


def _number(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _round(v: float | None) -> float | None:
    return None if v is None else round(v, 6)


def _raised(info: Any) -> bool:
    if not isinstance(info, dict):
        return False
    if info.get("raised_exception"):
        return True
    return any(isinstance(v, dict) and v.get("raised_exception") for v in info.values())


def _age_hours(latest: Any) -> float:
    """Hours since `latest` (inf when there is no value, so the freshness check fails)."""
    if latest is None:
        return float("inf")
    if isinstance(latest, datetime):
        moment = latest if latest.tzinfo else latest.replace(tzinfo=timezone.utc)
    elif isinstance(latest, date):
        moment = datetime(latest.year, latest.month, latest.day, tzinfo=timezone.utc)
    else:
        try:
            moment = datetime.fromisoformat(str(latest))
        except ValueError as e:
            raise QualityError("the freshness column could not be read as a date or timestamp") from e
        moment = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return max((datetime.now(timezone.utc) - moment).total_seconds() / 3600, 0.0)


def _ge_expectation(gxe: Any, defn: dict[str, Any]) -> Any:
    p, col, mostly = defn.get("params") or {}, defn.get("column"), defn.get("mostly")
    extra = {"mostly": mostly} if mostly is not None else {}
    kind = defn["type"]
    if kind == "not_null":
        return gxe.ExpectColumnValuesToNotBeNull(column=col, **extra)
    if kind == "unique":
        return gxe.ExpectColumnValuesToBeUnique(column=col, **extra)
    if kind == "between":
        return gxe.ExpectColumnValuesToBeBetween(column=col, min_value=p.get("min"), max_value=p.get("max"),
                                                 strict_min=bool(p.get("strict_min")), strict_max=bool(p.get("strict_max")), **extra)
    if kind == "in_set":
        return gxe.ExpectColumnValuesToBeInSet(column=col, value_set=list(p["values"]), **extra)
    if kind == "regex":  # judged on the frame of RE2 matches (see `regex_matches`), so the check is that every non-null value matched
        return gxe.ExpectColumnValuesToBeInSet(column=col, value_set=[True], **extra)
    if kind == "length_between":
        return gxe.ExpectColumnValueLengthsToBeBetween(column=col, min_value=p.get("min"), max_value=p.get("max"), **extra)
    if kind == "mean_between":
        return gxe.ExpectColumnMeanToBeBetween(column=col, min_value=p.get("min"), max_value=p.get("max"))
    raise QualityError(f"{kind} is measured with SQL, not on the sample")


_RESULT_FORMAT = {"result_format": "BASIC", "partial_unexpected_count": 0, "include_unexpected_rows": False}


def _validate(batch: Any, expectation: Any) -> Any:
    return batch.validate(expectation, result_format=_RESULT_FORMAT)


def _entry(defn: dict[str, Any], success: bool, *, count: int | None = None, percent: float | None = None, observed: Any = None, error: str | None = None) -> dict[str, Any]:
    return {"id": defn["id"], "type": defn["type"], "column": defn.get("column"), "severity": defn.get("severity", "error"), "success": bool(success) and error is None,
            "unexpected_count": count, "unexpected_percent": _round(percent), "observed_value": observed, "error": error}


def _sample_sql(eng: Any, fqn: str, cols: list[str], n: int, sampled: bool) -> list[str]:
    """Statements to try, best first: a random sample where the engine supports one, else the first n rows."""
    select = ", ".join(common.quote(c) for c in cols)
    table = common.table_ref(fqn)
    plain = f"select {select} from {table} limit {n}"
    if not sampled:
        return [f"select {select} from {table}"]
    if eng.name == "duckdb":
        return [f"select {select} from {table} using sample {n} rows", plain]
    return [plain]


def _read_sample(eng: Any, fqn: str, cols: list[str], numeric: set[str], n: int, sampled: bool) -> tuple[Any, bool]:
    import pandas as pd

    last: EngineError | None = None
    for sql in _sample_sql(eng, fqn, cols, n, sampled):
        try:
            res = eng.execute(sql, n)
        except EngineError as e:
            last = e
            continue
        df = pd.DataFrame(res.rows, columns=res.columns)
        for c in numeric:
            df[c] = pd.to_numeric(df[c].map(lambda v: float(v) if isinstance(v, Decimal) else v), errors="coerce")
        return df, bool(res.governed)
    raise last or EngineError("could not read a sample")


def _frame_batch(ctx: Any, name: str, df: Any) -> Any:
    asset = ctx.data_sources.add_pandas(name).add_dataframe_asset("t")
    return asset.add_batch_definition_whole_dataframe("w").get_batch(batch_parameters={"dataframe": df})


def _aggregate_batch(ctx: Any, name: str, value: float) -> Any:
    import pandas as pd

    return _frame_batch(ctx, f"agg_{name}", pd.DataFrame({"measured": [value]}))


def regex_matches(df: Any, column: str, pattern: str) -> Any:
    """A one-column frame with True or False per value of `column` (null stays null): does the value contain a match of `pattern`.
    Matching is done by DuckDB's RE2, which cannot backtrack, so no pattern can stall a run the way Python's `re` can on (a+)+$ and the like."""
    import duckdb
    import pandas as pd

    values = pd.DataFrame({"v": df[column].map(lambda v: None if v is None or v != v else str(v))})
    con = duckdb.connect()
    try:
        con.register("t", values)
        matched = [r[0] for r in con.execute("select case when v is null then null else regexp_matches(v, ?) end from t", [pattern]).fetchall()]
    finally:
        con.close()
    return pd.DataFrame({column: pd.Series(matched, dtype="object")})


def _between(gxe: Any, ctx: Any, name: str, value: float, lo: float | None, hi: float | None) -> bool:
    batch = _aggregate_batch(ctx, name, value)
    res = _validate(batch, gxe.ExpectColumnValuesToBeBetween(column="measured", min_value=lo, max_value=hi))
    if _raised(res.exception_info):
        raise QualityError("Great Expectations could not evaluate the measured value")
    return bool(res.success)


def run_expectations(fqn: str, expectations_: list[dict[str, Any]], *, engine: str | None = None, sample_rows: int | None = None) -> dict[str, Any]:
    """Evaluate `expectations_` (stored definitions) against table `fqn` as the current principal. QualityError when the table does not exist."""
    started = time.time()
    eng = common.engine(engine)
    cols = common.require_columns(eng, fqn)
    types = {c["name"]: str(c["type"]) for c in cols}
    results: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    defs: list[dict[str, Any]] = []
    for i, raw in enumerate(expectations_):
        rid = str((raw or {}).get("id") or f"check-{i + 1}") if isinstance(raw, dict) else f"check-{i + 1}"
        order.append(rid)
        try:
            defs.append(expectations.validate(raw, cols, eng.name))
            if defs[-1]["id"] != rid:
                order[-1] = defs[-1]["id"]
        except QualityError as e:
            base = raw if isinstance(raw, dict) else {}
            results[rid] = _entry({"id": rid, "type": str(base.get("type")), "column": base.get("column"), "severity": base.get("severity") or "error"},
                                  False, error=safe_message(e))
    total_rows: int | None = None
    sampled = False
    governed = False
    rows_checked = 0
    row_defs = [d for d in defs if d["type"] in expectations.ROW_LEVEL or d["type"] == "mean_between"]
    with _ge_lock:
        gx, gxe = _gx()
        ctx = gx.get_context(mode="ephemeral")
        from great_expectations.data_context.types.base import ProgressBarsConfig

        ctx.variables.progress_bars = ProgressBarsConfig(globally=False, metric_calculations=False)
        try:
            total_rows = int(common.scalar(eng, f"select count(*) from {common.table_ref(fqn)}") or 0)
        except EngineError as e:
            raise QualityError(f"could not count the rows: {safe_message(e)}") from e
        if row_defs:
            needed = list(dict.fromkeys(d["column"] for d in row_defs))
            n = sample_size(sample_rows)
            sampled = total_rows > n
            numeric = {c for c in needed if expectations.is_numeric(types[c])}
            try:
                df, governed = _read_sample(eng, fqn, needed, numeric, n, sampled)
            except EngineError as e:
                msg = safe_message(e)
                for d in row_defs:
                    results[d["id"]] = _entry(d, False, error=f"could not read the sample: {msg}")
                df = None
            if df is not None:
                rows_checked = len(df)
                batch = _frame_batch(ctx, "sample", df)
                for d in row_defs:
                    results[d["id"]] = _row_result(gxe, ctx, batch, d, df)
        for d in defs:
            if d["id"] in results:
                continue
            try:
                results[d["id"]] = _table_result(gxe, ctx, eng, fqn, d, total_rows)
            except (EngineError, QualityError) as e:
                results[d["id"]] = _entry(d, False, error=safe_message(e))
            except Exception as e:  # noqa: BLE001 - a bad check must not stop the others
                results[d["id"]] = _entry(d, False, error=f"{type(e).__name__} while evaluating this check")
    ordered = [results[i] for i in order if i in results]
    failed = [r for r in ordered if not r["success"]]
    return {
        "success": not any(r["severity"] == "error" for r in failed), "rows_checked": rows_checked, "sampled": sampled, "total_rows": total_rows,
        "results": ordered, "evaluated": len(ordered), "failed": len(failed), "error_failed": sum(1 for r in failed if r["severity"] == "error"),
        "duration_ms": int((time.time() - started) * 1000), "governed": governed,
    }


def _row_result(gxe: Any, ctx: Any, batch: Any, d: dict[str, Any], df: Any) -> dict[str, Any]:
    try:
        if d["type"] == "regex":
            batch = _frame_batch(ctx, f"re_{d['id']}", regex_matches(df, d["column"], d["params"]["pattern"]))
        res = _validate(batch, _ge_expectation(gxe, d))
    except Exception as e:  # noqa: BLE001
        return _entry(d, False, error=f"{type(e).__name__} while evaluating this check")
    if _raised(res.exception_info):
        return _entry(d, False, error="Great Expectations could not evaluate this check on the column")
    r = res.result or {}
    if d["type"] == "mean_between":
        return _entry(d, res.success, observed=_round(_number(r.get("observed_value"))))
    percent = r.get("unexpected_percent_total", r.get("unexpected_percent"))
    observed = None
    if d["type"] == "between":
        series = df[d["column"]].dropna()
        if len(series):
            observed = f"{_number(series.min())} to {_number(series.max())}"
    return _entry(d, res.success, count=r.get("unexpected_count"), percent=percent, observed=observed)


def _table_result(gxe: Any, ctx: Any, eng: Any, fqn: str, d: dict[str, Any], total_rows: int) -> dict[str, Any]:
    p, kind = d.get("params") or {}, d["type"]
    if kind == "row_count_between":
        ok = _between(gxe, ctx, d["id"], total_rows, p.get("min"), p.get("max"))
        return _entry(d, ok, observed=total_rows)
    if kind == "freshness":
        col = common.quote(d["column"])
        age = _age_hours(common.scalar(eng, f"select max({col}) from {common.table_ref(fqn)}"))
        ok = _between(gxe, ctx, d["id"], age, 0.0, float(p["max_age_hours"]))
        return _entry(d, ok, observed=None if age == float("inf") else round(age, 2),
                      error=None if age != float("inf") else "the column has no values")
    if kind == "custom_sql":
        sql = expectations.check_sql(p["sql"], eng.name)
        violating = int(common.scalar(eng, f"select count(*) from ({sql}) as violations") or 0)
        ok = _between(gxe, ctx, d["id"], violating, 0, 0)
        return _entry(d, ok, count=violating)
    raise QualityError(f"unsupported check {kind}")
