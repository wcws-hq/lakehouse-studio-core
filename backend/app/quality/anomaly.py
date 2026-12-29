# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Anomaly detection on table metrics with PyOD.

A monitor collects its metrics (see `anomaly_collect`), and after every collection each metric with enough history is scored for the NEW
point only. How a point is judged:

* Training data: the metric's trusted history (the newest WINDOW points that were not flagged). Flagged points never train the model, so one
  spike cannot poison it; if a new level lasts ADAPT_AFTER flagged points in a row it becomes the baseline (the points are re-admitted).
* Features per point: the level residual (value minus a Theil-Sen trend line over the collection sequence, so a table that grows steadily is
  not flagged for growing) and the first difference of that residual (the step from the previous trusted point, which catches spikes and
  level shifts). Both are standardised with median and MAD (mean absolute deviation when more than half of the values are equal).
* Detector: PyOD ECOD (default, parameter free) or IForest, fitted on the standardised training matrix. A point is an outlier when its
  decision score is above the model's decision threshold (contamination decides that percentile).
* Gate: ECOD scores saturate at roughly the log of the history length, so a score cannot tell 1.2x from 100x. A point is therefore flagged
  only when it is a PyOD outlier AND its robust z of the level residual reaches the sensitivity's gate (low 7, medium 5, high 4 sigma) AND the
  move is material (at least MIN_RELATIVE_CHANGE of the expected value, so a metric that is nearly constant but never exactly is not flagged
  for noise). Severity grades the z against the gate: under 1.5x low, under 3x medium, under 6x high, above critical.
* Constant series (MAD 0 and no spread): never scored; only a change from the constant is flagged, graded by its relative size.
* Nothing is scored before `min_history` trusted points exist.

Episodes: consecutive flagged points of one metric belong to ONE anomaly (open, then acknowledged or muted, then resolved after
RESOLVE_AFTER normal points in a row). One notification per episode, after the monitor's cooldown since the last alert of that metric.
"""
import logging
import threading
from typing import Any
from urllib.parse import quote as url_quote

import numpy as np

from app.quality import anomaly_collect as collect_mod, common, scheduler
from app.quality.common import QualityError
from app.stores import anomalies as store

log = logging.getLogger("uvicorn.error")

WINDOW = 500            # trusted points that train the model
MIN_HISTORY_FLOOR = 8   # smallest min_history a monitor may set
RESOLVE_AFTER = 3       # normal points in a row that close an anomaly
MIN_RELATIVE_CHANGE = 0.005  # smallest move, relative to the expected value, that can be an anomaly
ADAPT_AFTER = 24        # flagged points in a row after which the new level becomes the baseline
SENSITIVITY = {"low": (0.01, 7.0), "medium": (0.02, 5.0), "high": (0.05, 4.0)}  # (PyOD contamination, robust z gate)
SEVERITIES = ("low", "medium", "high", "critical")
DETECTORS = ("ecod", "iforest")

_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(monitor_id: int) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(monitor_id, threading.Lock())


# ---------------------------------------------------------------- detection

def _robust(a: np.ndarray) -> tuple[float, float]:
    med = float(np.median(a))
    dev = np.abs(a - med)
    mad = 1.4826 * float(np.median(dev))
    return med, (mad if mad > 0 else 1.2533 * float(np.mean(dev)))


def _grade(ratio: float) -> str:
    return SEVERITIES[0] if ratio < 1.5 else SEVERITIES[1] if ratio < 3 else SEVERITIES[2] if ratio < 6 else SEVERITIES[3]


def _model(detector: str, contamination: float):
    from pyod.models.ecod import ECOD
    from pyod.models.iforest import IForest

    return IForest(contamination=contamination, n_estimators=100, random_state=0) if detector == "iforest" else ECOD(contamination=contamination)


def _verdict(**kw: Any) -> dict[str, Any]:
    return {"evaluated": True, "flagged": False, "score": None, "z": None, "expected": None, "lower": None, "upper": None, "severity": None, **kw}


def detect(history: list[tuple[int, float]], value: float, *, detector: str, sensitivity: str, min_history: int) -> dict[str, Any]:
    """Judge `value` against the trusted `history` ([(ts, value)] oldest first): {evaluated, flagged, score, z, expected, lower, upper, severity}."""
    if len(history) < max(min_history, MIN_HISTORY_FLOOR):
        return _verdict(evaluated=False)
    from scipy.stats import theilslopes

    contamination, gate = SENSITIVITY[sensitivity]
    y = np.array([v for _, v in history[-WINDOW:]], dtype=float)
    n = len(y)
    floor = 1e-6 * max(1.0, abs(float(np.median(y))))
    if float(np.ptp(y)) <= floor:
        c = float(np.median(y))
        change = abs(value - c)
        if change <= floor:
            return _verdict(expected=c, lower=c, upper=c)
        rel = change / abs(c) if abs(c) > floor else 1.0
        return _verdict(flagged=True, expected=c, lower=c, upper=c, severity="low" if rel < 0.05 else "medium" if rel < 0.25 else "high" if rel < 1 else "critical")

    idx = np.arange(n, dtype=float)
    slope, intercept, _lo, _hi = theilslopes(y, idx)
    resid = y - (intercept + slope * idx)
    trend_next = float(intercept + slope * n)
    r_new = value - trend_next
    steps = np.diff(resid)
    med_r, s_r = _robust(resid[1:])
    med_d, s_d = _robust(steps)
    s_r, s_d = max(s_r, floor), max(s_d, floor)
    train = np.column_stack([(resid[1:] - med_r) / s_r, (steps - med_d) / s_d])
    new = np.array([[(r_new - med_r) / s_r, ((r_new - float(resid[-1])) - med_d) / s_d]])
    model = _model(detector, contamination)
    model.fit(train)
    score = float(model.decision_function(new)[0])
    z = float(new[0, 0])
    centre = trend_next + med_r
    flagged = score > float(model.threshold_) and abs(z) >= gate and abs(value - centre) >= MIN_RELATIVE_CHANGE * abs(centre)
    return _verdict(flagged=flagged, score=score, z=z, expected=centre, lower=centre - gate * s_r, upper=centre + gate * s_r,
                    severity=_grade(abs(z) / gate) if flagged else None)


# ---------------------------------------------------------------- state machine and alerts

def _alert(monitor: dict[str, Any], metric: str, anomaly: dict[str, Any]) -> None:
    """One notification per anomaly. Metric names only, never numbers: the numbers are shown to people the data policies allow."""
    label = str(collect_mod.describe(metric)["label"])
    fqn = monitor["fqn"]
    common.notify(
        "anomaly.detected", f"Anomaly in {fqn}: {label} ({anomaly['severity']})",
        f"{label} of {fqn} moved outside its usual range. Open Anomalies to see the timeline.",
        f"/quality/anomalies?table={url_quote(fqn)}", common.owner_of(fqn) or monitor["owner"],
        kind="failure" if anomaly["severity"] in ("high", "critical") else "warning")


def _process(monitor: dict[str, Any], metric: str, ts: int, value: float, muted: set[str], tally: dict[str, Any]) -> None:
    mid = monitor["id"]
    verdict = detect(store.trained_points(mid, metric, WINDOW), value, detector=monitor["detector"], sensitivity=monitor["sensitivity"],
                     min_history=monitor["min_history"])
    if not store.add_point(mid, metric, ts, value, verdict):
        return
    state = store.get_state(mid, metric)
    streak, last_alert = state["normal_streak"], state["last_alert_at"]
    episode = store.active_anomaly(mid, metric)
    if verdict["flagged"]:
        streak = 0
        tally["flagged"].append(metric)
        point = {"ts": ts, "value": value, **verdict}
        if episode is None:
            episode = store.open_anomaly(mid, metric, monitor["fqn"], "muted" if metric in muted else "open", point)
            tally["new"] += 1
        else:
            worse = max(episode["severity"], verdict["severity"], key=SEVERITIES.index)
            store.extend_anomaly(episode["id"], point, worse, abs(verdict["z"] or 0) > abs(episode["z"] or 0))
            episode = store.get_anomaly(episode["id"]) or episode
        if episode["status"] == "open" and episode["notified_at"] is None and (
                last_alert is None or ts - last_alert >= monitor["cooldown_hours"] * 3_600_000):
            _alert(monitor, metric, episode)
            store.mark_notified(episode["id"], ts)
            last_alert = ts
            tally["notified"] += 1
        if episode["points"] >= ADAPT_AFTER:
            store.readmit_points(mid, metric, episode["first_ts"])
            store.resolve_anomaly(episode["id"], ts, "new baseline: the level held for too long to be an anomaly")
    elif verdict["evaluated"] and episode is not None:
        streak += 1
        if streak >= RESOLVE_AFTER:
            store.resolve_anomaly(episode["id"], ts, "back to normal")
            streak = 0
    store.save_state(mid, metric, last_alert, streak)


# ---------------------------------------------------------------- collection

def collect(monitor_id: int) -> dict[str, Any]:
    """Measure the monitor's metrics now as the current identity, score the new points and raise alerts. QualityError (404) for an unknown monitor."""
    monitor = store.get_monitor(monitor_id)
    if monitor is None:
        raise QualityError("monitor not found", 404)
    with _lock_for(monitor_id):
        ts = common.now_ms()
        try:
            values, skipped, sources = collect_mod.measure(monitor)
        except Exception as e:  # noqa: BLE001 - record the failure on the monitor, then let the caller map it
            store.mark_run(monitor_id, ts, "error", str(e)[:500])
            raise
        store.expire_mutes(ts)
        muted = {m["metric"] for m in store.mutes_of(monitor_id) if m["until_ms"] is None or m["until_ms"] > ts}
        tally: dict[str, Any] = {"flagged": [], "new": 0, "notified": 0}
        for metric, value in values.items():
            try:
                _process(monitor, metric, ts, value, muted, tally)
            except Exception:  # noqa: BLE001 - one metric must not stop the others
                log.exception("anomaly scoring of %s on monitor %s failed", metric, monitor_id)
                skipped[metric] = "scoring failed, see the server log"
        store.mark_run(monitor_id, ts, "partial" if skipped else "ok", "; ".join(f"{k}: {v}" for k, v in list(skipped.items())[:3])[:500] or None)
        store.prune_resolved(ts)
        return {"ts": ts, "collected": len(values), "skipped": skipped, "sources": sources, "flagged": tally["flagged"],
                "new_anomalies": tally["new"], "notified": tally["notified"]}


def run_scheduled(monitor_id: int) -> None:
    """Scheduler entry point: `collect` without raising for failures that are already recorded on the monitor."""
    try:
        collect(monitor_id)
    except (QualityError, LookupError) as e:
        log.warning("anomaly monitor %s: %s", monitor_id, e)
    except Exception as e:  # noqa: BLE001 - engine errors are recorded on the monitor by collect
        log.warning("anomaly monitor %s collection failed: %s", monitor_id, e)


def interval_ms(monitor: dict[str, Any]) -> int:
    return int(monitor["interval_minutes"]) * 60_000


def tick(now: int) -> None:
    """Scheduler tick: advance the next run of every due monitor first, then collect as the monitor's owner. Missed slots are skipped."""
    for monitor in store.due_monitors(now):
        due = monitor["next_run_at"]
        store.set_next_run(monitor["id"], now + interval_ms(monitor))
        if not scheduler.is_stale(due, now):
            scheduler.submit(monitor["owner"], run_scheduled, monitor["id"],
                             gone=lambda message, mid=monitor["id"]: store.mark_run(mid, common.now_ms(), "error", message[:500]))


def register() -> None:
    scheduler.register("anomalies", tick)
    scheduler.start()
