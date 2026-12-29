# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""How much a data profile moved between two runs: the deltas of a column's figures and a distance between its two distributions.

Databricks computes drift per column between a window and the one before it (the drift metrics table: `percent_null_delta`, `avg_delta`, `population_stability_index`,
`js_distance`, ...; https://docs.databricks.com/gcp/en/data-governance/unity-catalog/data-quality-monitoring/data-profiling/monitor-output). This module does the same
from what a run stores, with two distributions per column and no raw data:

* `values`: a column with few distinct values keeps the count of each value, so the two runs are compared value by value (a value that one run lacks counts as 0).
* `bins`: a numeric column keeps a 10 bin histogram over its own range. The two histograms are spread onto 10 equal bins over the union of the two ranges (each source bin
  is taken as uniform inside itself) and compared there. This is an approximation by construction; it is exact for a column whose values sit on the bin edges.

The score is the population stability index (PSI), with the bands Databricks documents: under 0.1 no significant change, under 0.2 moderate, 0.2 and above significant.
The Jensen-Shannon distance (base 2, 0 to 1) is stored beside it. Zero shares are floored at PSI_FLOOR for PSI only, the usual smoothing.
"""
import math
from typing import Any, Sequence

BINS = 10
PSI_FLOOR = 1e-4
MODERATE = 0.1
SIGNIFICANT = 0.2


def level(psi: float | None) -> str | None:
    """none, moderate or significant for a PSI (Databricks' bands), None without a score."""
    if psi is None:
        return None
    return "significant" if psi >= SIGNIFICANT else "moderate" if psi >= MODERATE else "none"


def psi(p: Sequence[float], q: Sequence[float]) -> float:
    """Population stability index of two share vectors of equal length: sum of (p - q) * ln(p / q), shares floored at PSI_FLOOR."""
    total = 0.0
    for a, b in zip(p, q):
        a, b = max(a, PSI_FLOOR), max(b, PSI_FLOOR)
        total += (a - b) * math.log(a / b)
    return max(total, 0.0)


def js_distance(p: Sequence[float], q: Sequence[float]) -> float:
    """Jensen-Shannon distance in base 2 (the square root of the divergence): 0 for equal shares, 1 for shares that share no value."""
    def kl(a: Sequence[float], m: Sequence[float]) -> float:
        return sum(x * math.log2(x / y) for x, y in zip(a, m) if x > 0)

    mid = [(a + b) / 2 for a, b in zip(p, q)]
    return math.sqrt(max(0.0, (kl(p, mid) + kl(q, mid)) / 2))


def _shares(counts: Sequence[float]) -> list[float] | None:
    total = sum(counts)
    return [c / total for c in counts] if total > 0 else None


def value_shares(a: Sequence[Sequence[Any]], b: Sequence[Sequence[Any]]) -> tuple[list[float], list[float]] | None:
    """Shares of two [[value, count], ...] lists over the union of their values, or None when either is empty."""
    left, right = {str(v): float(n) for v, n in a}, {str(v): float(n) for v, n in b}
    keys = sorted(left.keys() | right.keys())
    p, q = _shares([left.get(k, 0.0) for k in keys]), _shares([right.get(k, 0.0) for k in keys])
    return (p, q) if p and q else None


def _edges(lo: float, hi: float, bins: int) -> list[float]:
    return [lo + (hi - lo) * i / bins for i in range(bins + 1)]


def _spread(hist: dict[str, Any], lo: float, hi: float) -> list[float]:
    """The counts of `hist` ({lo, hi, counts}) on BINS equal bins over [lo, hi], which must contain the histogram's own range."""
    target = _edges(lo, hi, BINS)
    out = [0.0] * BINS
    src_lo, src_hi, counts = float(hist["lo"]), float(hist["hi"]), hist["counts"]
    if src_hi <= src_lo:  # one value: all the mass sits in the bin that holds it
        j = BINS - 1 if hi <= lo else min(BINS - 1, int((src_lo - lo) / (hi - lo) * BINS))
        out[j] = float(sum(counts))
        return out
    edges = _edges(src_lo, src_hi, len(counts))
    for i, n in enumerate(counts):
        if not n:
            continue
        s0, s1 = edges[i], edges[i + 1]
        for j in range(BINS):
            overlap = min(s1, target[j + 1]) - max(s0, target[j])
            if overlap > 0:
                out[j] += n * overlap / (s1 - s0)
    return out


def bin_shares(a: dict[str, Any], b: dict[str, Any]) -> tuple[list[float], list[float]] | None:
    """Shares of two histograms ({lo, hi, counts}) on the same BINS bins over the union of their ranges, or None when either holds no value."""
    lo, hi = min(float(a["lo"]), float(b["lo"])), max(float(a["hi"]), float(b["hi"]))
    p, q = _shares(_spread(a, lo, hi)), _shares(_spread(b, lo, hi))
    return (p, q) if p and q else None


def _delta(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a - b


def column_drift(cur: dict[str, Any], prev: dict[str, Any], row_count_delta: int | None) -> dict[str, Any] | None:
    """The drift of one column between two runs, or None when it cannot be compared (a column that was not measured in both, or whose type changed).
    A column that is `sensitive` (tagged `pii.*`) keeps counts only, so it has deltas of its counts and no distribution."""
    if cur["type"] != prev["type"] or any(m["status"] not in ("ok", "sensitive") for m in (cur, prev)):
        return None
    shares, basis = None, None
    if cur["status"] == "ok" and prev["status"] == "ok":
        if cur.get("distribution") and prev.get("distribution"):
            shares, basis = value_shares(cur["distribution"], prev["distribution"]), "values"
        elif cur.get("histogram") and prev.get("histogram"):
            shares, basis = bin_shares(cur["histogram"], prev["histogram"]), "bins"
    score = psi(*shares) if shares else None
    return {
        "column": cur["column"], "type": cur["type"], "row_count_delta": row_count_delta, "percent_null_delta": _delta(cur["percent_null"], prev["percent_null"]),
        "avg_delta": _delta(cur["avg"], prev["avg"]),
        "distinct_delta": None if cur["distinct_count"] is None or prev["distinct_count"] is None else cur["distinct_count"] - prev["distinct_count"],
        "psi": score, "js_distance": js_distance(*shares) if shares else None, "basis": basis if shares else None, "level": level(score),
    }


def run_drift(cur: list[dict[str, Any]], prev: list[dict[str, Any]], row_count_delta: int | None) -> list[dict[str, Any]]:
    """The drift of every column of a run that the previous run measured too, in the order of the current run."""
    before = {m["column"]: m for m in prev}
    out = []
    for m in cur:
        other = before.get(m["column"])
        d = column_drift(m, other, row_count_delta) if other is not None else None
        if d is not None:
            out.append(d)
    return out
