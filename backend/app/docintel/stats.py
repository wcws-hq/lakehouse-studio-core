# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Statistics for `GET /api/docintel/stats`: what ran, what it cost, how well it went, and what waits for a person.

`stats(project_id, days)` reads the run rows of the last `days` calendar days (UTC, today included; all projects when `project_id` is None) and returns plain
JSON. Rates are fractions from 0 to 1, or None when nothing was measured. Keys:

    project_id, days, since (ISO time the window starts), generated_at
    totals              {runs, succeeded, failed, needs_review, cancelled, active (queued or running), pages, tokens_in, tokens_out, model_calls,
                         cost_usd (None unless a run reported a price), success_rate (succeeded and needs_review over those and failed; None without any)}
    by_status           {status: runs}
    by_kind             {kind: {status: runs}}              kinds: parse, extract, classify, decide, process
    latency_ms          {kind: {count, p50, p95}}           `usage.total_ms` of runs that finished well
    failures_by_code    {error code: runs}                  failed runs, by `error.code`
    daily               [{day "YYYY-MM-DD", runs, failed, pages, tokens, review}]   one entry per day of the window, oldest first, zeros included
    top_models          [{model, runs, tokens}]             up to 10; `tokens` counts only runs that used that model alone
    cache               {parse_hit_rate, parse_hits, parse_lookups, result_hit_rate, result_hits, result_lookups, entries, bytes, hits_total}
                        rates from the runs' `cache` flags; entries, bytes and hits_total describe the whole parse cache now
    quota               {pages_today, tokens_today, pages_limit, tokens_limit, mine: {same four keys for the caller}}   workspace totals and limits of
                        today (None: no limit, or not measurable); `mine` is the caller's own use and own per-person limit
    review              {open, overdue, resolved (in the window), median_resolution_minutes (None without any)}
    storage             {bytes}                              the whole Document Intelligence directory, cached for a minute

From the `process` runs of the window (the newest 5000 at most; `process_runs` says how many were read and `process_truncated` whether more existed):

    labels              {label: runs}                       the best label of each run; "unknown" when no label was confident enough
    fields              {name: {fill_rate (found over runs that had the field), mean_confidence (of found values), missing, ambiguous}}
    confidence_histogram {buckets [0, 0.1, ..., 1.0] (edges), counts [10 numbers]}   `overall_confidence` of the extraction of each run; 1.0 counts in the last bin
    outcomes            {approved, review, rejected, routed, none}   the decision outcome of each finished run; a run with no decision counts as review when
                        it needs review, else none
    auto_approved_rate, review_rate                         outcomes approved and review over all finished runs
"""
import logging
import statistics
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from app.agents.db import now_iso
from app.docintel import access, blobs
from app.stores import docintel as store

log = logging.getLogger("uvicorn.error")

PROCESS_RUN_CAP = 5000
PAGE = 500
STORAGE_TTL_SECONDS = 60.0
_OK = ("succeeded", "needs_review")
_FINISHED = ("succeeded", "needs_review", "failed", "cancelled")
_BUCKETS = [round(i / 10, 1) for i in range(11)]

_storage_lock = threading.Lock()
_storage: tuple[float, int] | None = None


def _rate(n: int, of: int) -> float | None:
    return round(n / of, 4) if of else None


def _percentile(sorted_values: list[float], q: float) -> float:
    k = (len(sorted_values) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo)


def _storage_bytes() -> int:
    global _storage
    with _storage_lock:
        if _storage is None or time.monotonic() - _storage[0] > STORAGE_TTL_SECONDS:
            _storage = (time.monotonic(), blobs.total_bytes())
        return _storage[1]


def _quota() -> dict[str, Any]:
    empty = {"pages_today": None, "tokens_today": None, "pages_limit": None, "tokens_limit": None}
    out: dict[str, Any] = {**empty, "mine": dict(empty)}
    try:
        from app.ops import quotas

        pid = access.principal().get("id") or quotas.ANONYMOUS
        for key, kind in (("pages", "docintel_pages_per_day"), ("tokens", "docintel_tokens_per_day")):
            limits = dict(quotas.limits_for(kind, pid))
            for target, scope in ((out, quotas.WORKSPACE), (out["mine"], quotas.USER)):
                used = quotas.usage_of(kind, scope, pid)
                target[f"{key}_today"] = None if used is None else int(used)
                limit = limits.get(scope)
                target[f"{key}_limit"] = None if limit is None else int(limit)
    except Exception:  # noqa: BLE001 - the dashboard is useful without the quota figures
        log.warning("docintel stats: quota figures are not available", exc_info=True)
    return out


def _review(project_id: str | None, since: str) -> dict[str, Any]:
    backlog = store.review_backlog(project_id)
    seconds = store.review_resolution_seconds(project_id, since)
    return {"open": backlog["open"], "overdue": backlog["overdue"], "resolved": len(seconds),
            "median_resolution_minutes": round(statistics.median(seconds) / 60, 1) if seconds else None}


def _runs(days: int, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts, usage, latency, errors, cache flags, models and the daily series from the light run rows."""
    by_status: Counter[str] = Counter()
    by_kind: dict[str, Counter[str]] = {}
    failures: Counter[str] = Counter()
    latency: dict[str, list[float]] = {}
    models: dict[str, dict[str, int]] = {}
    cache = {"parse": [0, 0], "result": [0, 0]}  # lookups, hits
    totals = {"pages": 0, "tokens_in": 0, "tokens_out": 0, "model_calls": 0}
    cost: float | None = None
    daily: dict[str, dict[str, int]] = {}
    for r in rows:
        status, usage = r["status"], r.get("usage") or {}
        by_status[status] += 1
        by_kind.setdefault(r["kind"], Counter())[status] += 1
        for k in totals:
            totals[k] += int(usage.get(k) or 0)
        if usage.get("cost_usd") is not None:
            cost = (cost or 0.0) + float(usage["cost_usd"])
        if status == "failed":
            failures[((r.get("error") or {}).get("code")) or "unknown"] += 1
        if status in _OK and usage.get("total_ms") is not None:
            latency.setdefault(r["kind"], []).append(float(usage["total_ms"]))
        for key, (lookups, hits) in cache.items():
            if key in (r.get("cache") or {}):
                cache[key] = [lookups + 1, hits + bool(r["cache"][key])]
        v = r.get("versions") or {}
        used = [m for m in dict.fromkeys(v.get("models") or ([v["model"]] if v.get("model") else [])) if m]
        for m in used:
            e = models.setdefault(m, {"runs": 0, "tokens": 0})
            e["runs"] += 1
            if len(used) == 1:
                e["tokens"] += int(usage.get("tokens_in") or 0) + int(usage.get("tokens_out") or 0)
        d = daily.setdefault((r.get("created_at") or "")[:10], {"runs": 0, "failed": 0, "pages": 0, "tokens": 0, "review": 0})
        d["runs"] += 1
        d["failed"] += status == "failed"
        d["review"] += status == "needs_review"
        d["pages"] += int(usage.get("pages") or 0)
        d["tokens"] += int(usage.get("tokens_in") or 0) + int(usage.get("tokens_out") or 0)
    ok, failed = by_status["succeeded"] + by_status["needs_review"], by_status["failed"]
    today = datetime.now(timezone.utc).date()
    series = []
    for i in range(days):
        day = (today - timedelta(days=days - 1 - i)).isoformat()
        series.append({"day": day, **daily.get(day, {"runs": 0, "failed": 0, "pages": 0, "tokens": 0, "review": 0})})
    pc = store.parse_cache_stats()
    return {
        "totals": {"runs": len(rows), "succeeded": by_status["succeeded"], "failed": failed, "needs_review": by_status["needs_review"], "cancelled": by_status["cancelled"],
                   "active": by_status["queued"] + by_status["running"], **totals, "cost_usd": None if cost is None else round(cost, 6), "success_rate": _rate(ok, ok + failed)},
        "by_status": dict(by_status),
        "by_kind": {k: dict(v) for k, v in sorted(by_kind.items())},
        "latency_ms": {k: {"count": len(v), "p50": round(_percentile(sorted(v), 0.5)), "p95": round(_percentile(sorted(v), 0.95))} for k, v in sorted(latency.items())},
        "failures_by_code": dict(failures.most_common()),
        "daily": series,
        "top_models": [{"model": m, **e} for m, e in sorted(models.items(), key=lambda kv: (-kv[1]["runs"], kv[0]))[:10]],
        "cache": {"parse_hit_rate": _rate(cache["parse"][1], cache["parse"][0]), "parse_hits": cache["parse"][1], "parse_lookups": cache["parse"][0],
                  "result_hit_rate": _rate(cache["result"][1], cache["result"][0]), "result_hits": cache["result"][1], "result_lookups": cache["result"][0],
                  "entries": pc["entries"], "bytes": pc["bytes"], "hits_total": pc["hits"]},
    }


def _processes(project_id: str | None, since: str) -> dict[str, Any]:
    """Labels, field fill rates, confidence and outcomes from the full `process` run rows (paged, newest first, capped)."""
    labels: Counter[str] = Counter()
    outcomes = {"approved": 0, "review": 0, "rejected": 0, "routed": 0, "none": 0}
    fields: dict[str, dict[str, float]] = {}
    histogram = [0] * 10
    read = finished = 0
    truncated = False
    while read < PROCESS_RUN_CAP:
        page, total = store.list_runs(project_id, kind="process", since=since, light=False, limit=min(PAGE, PROCESS_RUN_CAP - read), offset=read)
        for r in page:
            if r["status"] not in _OK:
                continue
            finished += 1
            cls, ext, dec = r.get("classification"), r.get("extraction"), r.get("decision")
            if cls:
                top = (cls.get("labels") or [None])[0]
                labels["unknown" if cls.get("unknown") or not top else top["label"]] += 1
            if ext:
                histogram[min(int(float(ext.get("overall_confidence") or 0.0) * 10), 9)] += 1
                for name, f in (ext.get("fields") or {}).items():
                    e = fields.setdefault(name, {"total": 0, "found": 0, "missing": 0, "ambiguous": 0, "confidence": 0.0})
                    e["total"] += 1
                    status = f.get("status", "missing")
                    if status in e:
                        e[status] += 1
                    if status == "found":
                        e["confidence"] += float(f.get("confidence") or 0.0)
            outcome = dec.get("outcome") if dec else None
            outcomes[outcome if outcome in outcomes else "review" if r["status"] == "needs_review" else "none"] += 1
        read += len(page)
        truncated = read < total
        if len(page) < PAGE:
            break
    return {
        "labels": dict(labels.most_common()),
        "fields": {n: {"fill_rate": _rate(int(e["found"]), int(e["total"])), "mean_confidence": round(e["confidence"] / e["found"], 4) if e["found"] else None,
                       "missing": int(e["missing"]), "ambiguous": int(e["ambiguous"])} for n, e in sorted(fields.items())},
        "confidence_histogram": {"buckets": _BUCKETS, "counts": histogram},
        "outcomes": outcomes,
        "auto_approved_rate": _rate(outcomes["approved"], finished),
        "review_rate": _rate(outcomes["review"], finished),
        "process_runs": read,
        "process_truncated": truncated,
    }


def stats(project_id: str | None, days: int = 30) -> dict[str, Any]:
    days = max(1, min(int(days), 366))
    first = datetime.now(timezone.utc).date() - timedelta(days=days - 1)
    since = datetime(first.year, first.month, first.day, tzinfo=timezone.utc).isoformat(timespec="milliseconds")
    return {
        "project_id": project_id, "days": days, "since": since, "generated_at": now_iso(),
        **_runs(days, store.run_rows_for_stats(project_id, since)),
        **_processes(project_id, since),
        "quota": _quota(),
        "review": _review(project_id, since),
        "storage": {"bytes": _storage_bytes()},
    }
