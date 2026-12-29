# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""How confidence is computed.

Every extracted field carries a confidence between 0 and 1, and the four components it was built from. The number is meant to be read as a probability:
among the values reported at 0.9, about nine in ten are right. It is built in two steps, a fixed formula and then a calibration learned from your reviews.

The components, each between 0 and 1 or unavailable:

* model: the confidence the model stated for the value. Models are over-confident, so it is pulled toward the middle before use: m' = 0.5 + 0.8 * (m - 0.5).
  A value found by a rule has no model confidence; the rule's own prior (`RuleSpec.confidence`, 0.9 unless set) takes its place.
* grounding: how well the quote and the value are found in the parsed document. 1 means the quote is in the text and the value is in the quote; 0 means
  nothing was found. A quote that is not in the document, or a value that is not in its quote, scores low.
* validator: 1 when the normalized value passes the field's type, pattern, allowed values and limits, 0 when it does not.
* agreement: how well independent answers agree (a rule and the model, or the first and the second pass). 1 when they agree, 0 when they differ.

The formula:

    confidence = 0.35 * m' + 0.30 * grounding + 0.15 * validator + 0.20 * agreement

A component that is unavailable is left out and the remaining weights are scaled up to add to 1 (a field read by one model pass has no agreement, so the
weights become 0.4375, 0.375 and 0.1875). Two hard caps apply to the result: a grounding below 0.5 limits the confidence to 0.40, and a failed validator
limits it to 0.30, whatever the other components say, so a value that cannot be found in the document or breaks its own rules never looks safe. The result is
rounded to four decimals.

Calibration: the formula orders values well but its numbers are not yet probabilities. Each time a person accepts or corrects a value in review, the confidence
that was shown and whether it was right are stored. Once a field has at least 30 reviewed values, with both right and wrong ones among them, an isotonic
regression (a non-decreasing step function) is fitted to map the formula's number to the share of values that proved right, and it is applied to that field from
then on. Until then the formula's number is shown as it is. `ece` (expected calibration error: the average gap between stated confidence and observed accuracy,
weighted by how many values fall in each band) tells how far off a set of confidences is; the fit reports it before and after, measured on the same reviews.
"""
import threading
import time
from typing import Any, Iterable

import numpy as np

from app.stores import docintel as store

WEIGHTS: dict[str, float] = {"model": 0.35, "grounding": 0.30, "validator": 0.15, "agreement": 0.20}
SHRINK = 0.8
DEFAULT_RULE_PRIOR = 0.9
GROUNDING_FLOOR = 0.5
GROUNDING_CAP = 0.40
VALIDATOR_CAP = 0.30
MIN_SAMPLES = 30
CACHE_SECONDS = 30.0


def _unit(x: float | None) -> float | None:
    """A component clamped to 0..1; None (and NaN) stay unavailable."""
    if x is None or x != x:
        return None
    return min(1.0, max(0.0, float(x)))


def combine(model: float | None, grounding: float | None, validator: float | None, agreement: float | None, *, source: str,
            rule_prior: float | None = None) -> tuple[float, dict[str, float | None]]:
    """The confidence of one field value from its components, by the formula in the module text. `source` "rule" (or "table") replaces `model` by
    `rule_prior` (default 0.9). Returns `(confidence, components)`; `components` holds each input clamped to 0..1 (the model component as the model or
    rule stated it, before the pull toward 0.5), None where unavailable. With no component at all the confidence is 0."""
    stated = _unit(rule_prior if rule_prior is not None else DEFAULT_RULE_PRIOR) if source in ("rule", "table") else _unit(model)
    comps: dict[str, float | None] = {"model": stated, "grounding": _unit(grounding), "validator": _unit(validator), "agreement": _unit(agreement)}
    used = {k: (0.5 + SHRINK * (v - 0.5) if k == "model" else v) for k, v in comps.items() if v is not None}
    if not used:
        return 0.0, {k: None for k in comps}
    total = sum(WEIGHTS[k] for k in used)
    conf = sum(WEIGHTS[k] * v for k, v in used.items()) / total  # type: ignore[operator]
    g, val = comps["grounding"], comps["validator"]
    if g is not None and g < GROUNDING_FLOOR:
        conf = min(conf, GROUNDING_CAP)
    if val is not None and val <= 0.0:
        conf = min(conf, VALIDATOR_CAP)
    return round(min(1.0, max(0.0, conf)), 4), {k: (None if v is None else round(v, 4)) for k, v in comps.items()}


def calibration_bins(confs: Iterable[float], correct: Iterable[bool | int], bins: int = 10) -> list[dict[str, Any]]:
    """Reliability table: `bins` equal-width bands of confidence, each `{lo, hi, count, mean_confidence, accuracy}` (the two means are None for an empty band).
    A confidence of exactly 1 belongs to the top band."""
    c = np.clip(np.asarray(list(confs), dtype=float), 0.0, 1.0)
    y = np.asarray([1.0 if v else 0.0 for v in correct])
    if c.shape != y.shape:
        raise ValueError("confidences and outcomes must have the same length")
    index = np.minimum((c * bins).astype(int), bins - 1)
    out: list[dict[str, Any]] = []
    for b in range(bins):
        mask = index == b
        n = int(mask.sum())
        out.append({"lo": round(b / bins, 6), "hi": round((b + 1) / bins, 6), "count": n,
                    "mean_confidence": round(float(c[mask].mean()), 4) if n else None, "accuracy": round(float(y[mask].mean()), 4) if n else None})
    return out


def ece(confs: Iterable[float], correct: Iterable[bool | int], bins: int = 10) -> float:
    """Expected calibration error: the count-weighted mean gap between stated confidence and observed accuracy over `bins` bands (0 is perfect)."""
    table = calibration_bins(confs, correct, bins)
    total = sum(b["count"] for b in table)
    if not total:
        return 0.0
    return round(sum(b["count"] * abs(b["accuracy"] - b["mean_confidence"]) for b in table if b["count"]) / total, 4)


class Calibrator:
    """Per-field isotonic calibration learned from review feedback (`store.list_field_feedback`) and applied to confidences from `combine`."""

    _lock = threading.Lock()
    _cache: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}

    @classmethod
    def invalidate(cls, schema_id: str | None = None) -> None:
        with cls._lock:
            if schema_id is None:
                cls._cache.clear()
            else:
                cls._cache.pop(schema_id, None)

    def fit(self, schema_id: str, field: str | None = None) -> dict[str, Any]:
        """Fits and stores a calibrator for `field`, or for every field with feedback. A field is skipped (and reported) with fewer than 30 reviewed values
        or when all of them have the same outcome. Returns `{"schema_id", "fitted": {field: {...}}, "skipped": {field: reason}}`; each fitted entry has the
        sample count `n`, `base_rate` (share right), `ece_before`, `ece_after` (both measured on the reviews it was fitted on) and `steps`."""
        from sklearn.isotonic import IsotonicRegression

        by_field: dict[str, list[tuple[float, bool]]] = {}
        for row in store.list_field_feedback(schema_id, field):
            pairs = by_field.setdefault(row["field"], [])
            if row.get("confidence") is not None:
                pairs.append((float(row["confidence"]), bool(row["correct"])))
        fitted: dict[str, Any] = {}
        skipped: dict[str, str] = {}
        for name in ([field] if field else sorted(by_field)):
            pairs = by_field.get(name, [])
            n = len(pairs)
            if n < MIN_SAMPLES:
                skipped[name] = f"needs at least {MIN_SAMPLES} reviewed values with a confidence, has {n}"
                continue
            x = np.clip(np.asarray([p[0] for p in pairs]), 0.0, 1.0)
            y = np.asarray([1.0 if p[1] else 0.0 for p in pairs])
            if y.min() == y.max():
                skipped[name] = "needs both right and wrong reviewed values, all have the same outcome"
                continue
            iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0, increasing=True).fit(x, y)
            xs = [round(float(v), 6) for v in iso.X_thresholds_]
            ys = [round(float(v), 6) for v in iso.y_thresholds_]
            after = np.interp(x, xs, ys)
            report = {"n": n, "base_rate": round(float(y.mean()), 4), "ece_before": ece(x, y), "ece_after": ece(after, y), "steps": len(xs)}
            store.save_calibrator(schema_id, name, n, {"method": "isotonic", "x": xs, "y": ys, **{k: v for k, v in report.items() if k != "n"}})
            fitted[name] = report
        self.invalidate(schema_id)
        return {"schema_id": schema_id, "fitted": fitted, "skipped": skipped}

    def _load(self, schema_id: str) -> dict[str, dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(schema_id)
            if hit and now - hit[0] < CACHE_SECONDS:
                return hit[1]
        loaded = store.get_calibrators(schema_id)
        with self._lock:
            self._cache[schema_id] = (now, loaded)
        return loaded

    def apply(self, schema_id: str, field: str, conf: float) -> float:
        """The calibrated confidence for `field`, interpolated on its stored step function; `conf` itself when the field has no calibrator."""
        cal = self._load(schema_id).get(field)
        if not cal or not cal.get("x") or len(cal["x"]) != len(cal.get("y", [])):
            return conf
        return round(min(1.0, max(0.0, float(np.interp(conf, cal["x"], cal["y"])))), 4)
