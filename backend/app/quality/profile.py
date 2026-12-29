# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Proposes expectations for a table from governed aggregate SQL, so a person can tick the ones that describe what the data should be.

Everything is computed through the governed engine as the caller: counts, distinct counts, min/max, pattern match counts, and a bounded
`select distinct` for columns with at most 20 values. Proposals are returned to the caller only; nothing is stored until the person saves
the ones they chose (a saved set is a rule they wrote, which is why its values may be kept). Because masked columns are profiled as the
caller sees them, a restricted principal gets proposals that fit the masked data.
"""
import math
import re
from datetime import date, datetime, timezone
from typing import Any

from app.engines import EngineError
from app.quality import common, expectations, runner
from app.quality.common import QualityError

MAX_COLUMNS = 100
SET_LIMIT = 20
EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
UUID = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
_ID_LIKE = re.compile(r"(^id$|_id$|^id_|uuid|guid|_key$|^key$|_pk$)", re.I)
_FRESHNESS_STEPS = (1, 3, 6, 12, 24, 48, 72, 168, 336, 720, 2160, 4320, 8760)


def _number(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _nice(v: float, integer: bool, up: bool) -> float | int:
    """Round outward to a short number so a proposed bound reads like a rule a person would write."""
    if v == 0:
        return 0
    magnitude = 10 ** max(math.floor(math.log10(abs(v))) - 1, 0 if integer else -3)
    rounded = (math.ceil if up else math.floor)(v / magnitude) * magnitude
    return int(rounded) if integer or rounded == int(rounded) else round(rounded, 6)


def _freshness_hours(age_hours: float) -> int:
    need = max(age_hours * 2, 1)
    return next((s for s in _FRESHNESS_STEPS if s >= need), _FRESHNESS_STEPS[-1])


def _age_hours(latest: Any) -> float | None:
    if isinstance(latest, datetime):
        moment = latest if latest.tzinfo else latest.replace(tzinfo=timezone.utc)
    elif isinstance(latest, date):
        moment = datetime(latest.year, latest.month, latest.day, tzinfo=timezone.utc)
    else:
        return None
    return max((datetime.now(timezone.utc) - moment).total_seconds() / 3600, 0.0)


def _source(eng: Any, fqn: str, total: int, n: int) -> str:
    table = common.table_ref(fqn)
    if total <= n:
        return table
    if eng.name == "duckdb":
        return f"(select * from {table} using sample {n} rows) as s"
    return f"(select * from {table} limit {n}) as s"


def _plan(eng: Any, cols: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str, list[str]]]:
    """(column, kind, select expressions after count/distinct) for the columns worth profiling."""
    plan = []
    for c in cols[:MAX_COLUMNS]:
        q, t = common.quote(c["name"]), str(c["type"])
        if expectations.is_numeric(t):
            plan.append((c, "numeric", [f"min({q})", f"max({q})"]))
        elif expectations.is_time(t):
            plan.append((c, "time", [f"max({q})"]))
        elif expectations.is_text(t):
            exprs = []
            try:
                for pat in (EMAIL, UUID):
                    exprs.append(f"sum(case when {expectations.regex_predicate(eng.name, q, pat)} then 1 else 0 end)")
            except QualityError:
                exprs = []
            plan.append((c, "text", exprs))
        elif "bool" in t.lower():
            plan.append((c, "other", []))
    return plan


def _measure(eng: Any, src: str, plan: list[tuple[dict[str, Any], str, list[str]]]) -> dict[str, list[Any]]:
    """{column: [non-null count, distinct count, *extras]}; a column whose aggregates the engine rejects is left out."""
    def exprs(c: dict[str, Any], extra: list[str]) -> list[str]:
        q = common.quote(c["name"])
        return [f"count({q})", f"count(distinct {q})", *extra]

    try:
        flat = [e for c, _, extra in plan for e in exprs(c, extra)]
        row = eng.execute(f"select {', '.join(flat)} from {src}", 1).rows[0]
        out, at = {}, 0
        for c, _, extra in plan:
            size = 2 + len(extra)
            out[c["name"]] = list(row[at:at + size])
            at += size
        return out
    except EngineError:
        pass
    out = {}
    for c, _, extra in plan:
        try:
            out[c["name"]] = list(eng.execute(f"select {', '.join(exprs(c, extra))} from {src}", 1).rows[0])
        except EngineError:
            continue
    return out


def _proposal(c: dict[str, Any], defn: dict[str, Any], why: str) -> dict[str, Any]:
    return {"column": c["name"] if c else None, "type": defn["type"], "rationale": why, "expectation": defn}


def propose(fqn: str, engine: str | None = None, sample_rows: int | None = None) -> dict[str, Any]:
    eng = common.engine(engine)
    cols = common.require_columns(eng, fqn)
    total = int(common.scalar(eng, f"select count(*) from {common.table_ref(fqn)}") or 0)
    n = runner.sample_size(sample_rows)
    src = _source(eng, fqn, total, n)
    sampled = total > n
    of = f"in a sample of {n:,} rows" if sampled else f"across {total:,} rows"
    proposals: list[dict[str, Any]] = []

    def add(c: dict[str, Any] | None, defn: dict[str, Any], why: str) -> None:
        proposals.append(_proposal(c or {}, expectations.validate(defn, cols, eng.name), why))

    if total:
        add(None, {"type": "row_count_between", "params": {"min": 1}, "description": "The table is not empty"}, f"The table has {total:,} rows now; it should never be empty.")
    if total == 0:
        return {"table": fqn, "engine": eng.name, "row_count": 0, "sampled": False, "profiled_rows": 0, "proposals": [], "note": "The table is empty, so there is nothing to learn from yet."}
    plan = _plan(eng, cols)
    stats = _measure(eng, src, plan)
    profiled = int(common.scalar(eng, f"select count(*) from {src}") or 0) if sampled else total
    freshness = 0
    for c, kind, _ in plan:
        s = stats.get(c["name"])
        if not s or profiled == 0:
            continue
        name, nn, distinct = c["name"], int(s[0] or 0), int(s[1] or 0)
        idlike = bool(_ID_LIKE.search(name))
        if nn == profiled:
            add(c, {"type": "not_null", "column": name}, f"No nulls {of}.")
        if nn and distinct == nn and (idlike or kind == "text" and len(s) > 3 and int(s[3] or 0) == nn) and nn >= 2:
            add(c, {"type": "unique", "column": name}, f"Every non-null value is distinct {of}" + (", and the name looks like an identifier." if idlike else ", and the values look like UUIDs."))
        if kind == "numeric" and not idlike and nn:
            lo, hi = _number(s[2]), _number(s[3])
            if lo is not None and hi is not None:
                integer = bool(re.search(r"int|serial", str(c["type"]), re.I))
                margin = max((hi - lo) * 0.1, abs(hi) * 0.01, 1.0 if integer else 0.0)
                floor = 0 if lo >= 0 else _nice(lo - margin, integer, False)
                ceiling = _nice(hi + margin, integer, True)
                add(c, {"type": "between", "column": name, "params": {"min": floor, "max": ceiling}},
                    f"Values run from {lo:g} to {hi:g} {of}; the bounds add a margin of about 10 percent.")
        if kind == "time" and freshness < 3 and nn:
            age = _age_hours(s[2])
            if age is not None:
                hours = _freshness_hours(age)
                add(c, {"type": "freshness", "column": name, "params": {"max_age_hours": hours}, "severity": "warn"},
                    f"The latest value is about {age:.1f} hours old; allowing {hours} hours leaves room for the usual delay.")
                freshness += 1
        if kind == "text" and nn and len(s) > 2:
            emails, uuids = int(s[2] or 0), int(s[3] or 0)
            for count, label, pattern in ((emails, "email addresses", EMAIL), (uuids, "UUIDs", UUID)):
                if count == nn:
                    add(c, {"type": "regex", "column": name, "params": {"pattern": pattern}}, f"Every non-null value looks like one of the {label} {of}.")
                    break
        if kind == "text" and nn and 1 < distinct <= SET_LIMIT and nn >= 2 * distinct and not any(p["column"] == name and p["type"] == "regex" for p in proposals):
            try:
                q = common.quote(name)
                values = [r[0] for r in eng.execute(f"select distinct {q} from {src} where {q} is not null order by 1 limit {SET_LIMIT + 1}", SET_LIMIT + 1).rows]
            except EngineError:
                values = []
            if 1 < len(values) <= SET_LIMIT:
                add(c, {"type": "in_set", "column": name, "params": {"values": [str(v) for v in values]}}, f"Only {len(values)} distinct values {of}; new values would be worth a look.")
    return {"table": fqn, "engine": eng.name, "row_count": total, "sampled": sampled, "profiled_rows": profiled, "proposals": proposals,
            "note": f"Proposals come from a sample of {profiled:,} of {total:,} rows." if sampled else None}
