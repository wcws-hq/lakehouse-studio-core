# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Drift of a taxonomy's live predictions against what its active local model was trained on.

The prediction log (one row per classified document: top label, its probability, engine) of the last `days` days is compared with the reference stored with the model
(`local.fit`): the reviewed label mix, the mean out-of-fold confidence, the share of low-confidence predictions and the vocabulary coverage of held-out texts. Reviewed
examples added after the model was trained add two more signals: how well the model's vocabulary covers them, and how often the model is right on them.

Status is the worst of these signals (`THRESHOLDS`):
  * label mix, population stability index (see below): under 0.1 ok, under 0.25 watch, otherwise drifted
  * mean confidence now minus at training: down 0.1 watch, down 0.2 drifted
  * share of predictions below the taxonomy's minimum confidence, now minus at training: up 0.15 watch, up 0.3 drifted
  * vocabulary coverage of new reviewed texts, now minus at training: down 0.1 watch, down 0.2 drifted
With fewer than `min_predictions` predictions in the window the status is `insufficient_data`.

The index reported as `psi` is corrected for sampling noise: n predictions over k labels score about (k-1)/n even when nothing has changed, so that amount is subtracted
(never going below 0). The uncorrected value is `psi_raw`. The correction fades as n grows, and without it a small window would raise false alarms.
"""
import math
from collections import Counter
from typing import Any

import numpy as np

from app.docintel.classify import local
from app.docintel.errors import DocIntelError
from app.stores import docintel as store

THRESHOLDS = {"psi_watch": 0.1, "psi_drifted": 0.25, "confidence_drop_watch": 0.1, "confidence_drop_drifted": 0.2, "low_confidence_rise_watch": 0.15,
              "low_confidence_rise_drifted": 0.3, "coverage_drop_watch": 0.1, "coverage_drop_drifted": 0.2, "min_predictions": 30}
EPSILON = 1e-4  # a label absent from one side counts as this share, so the index stays finite
MIN_REVIEWED = 5  # new reviewed examples needed before their coverage and accuracy are reported
MAX_REVIEWED = 200
NO_LABEL = "(no label)"
_STATUS = ("ok", "watch", "drifted")


def psi(reference: dict[str, float], recent: dict[str, float]) -> float:
    """Population stability index between two label distributions (shares that add up to 1)."""
    total = 0.0
    for label in reference.keys() | recent.keys():
        e, a = max(reference.get(label, 0.0), EPSILON), max(recent.get(label, 0.0), EPSILON)
        total += (a - e) * math.log(a / e)
    return total


def js_distance(reference: dict[str, float], recent: dict[str, float]) -> float:
    """Jensen-Shannon distance in base 2: 0 for identical distributions, 1 for disjoint ones."""
    labels = sorted(reference.keys() | recent.keys())
    p, q = np.array([reference.get(x, 0.0) for x in labels]), np.array([recent.get(x, 0.0) for x in labels])
    m = (p + q) / 2

    def kl(a: np.ndarray, b: np.ndarray) -> float:
        mask = a > 0
        return float(np.sum(a[mask] * np.log2(a[mask] / b[mask])))

    return math.sqrt(max(0.0, 0.5 * kl(p, m) + 0.5 * kl(q, m)))


def _level(value: float, watch: float, drifted: float, *, falling: bool) -> int:
    v = -value if falling else value
    return 2 if v >= drifted else 1 if v >= watch else 0


def _reviewed_since(taxonomy_id: str, since: str) -> list[dict[str, Any]]:
    count = store.count_training_examples(taxonomy_id)
    take = min(count, 2000)
    rows = store.list_training_examples(taxonomy_id, limit=take, offset=count - take) if take else []
    return [r for r in rows if r["created_at"] >= since][-MAX_REVIEWED:]


def _recent_reviewed(record: dict[str, Any], taxonomy_id: str, since: str) -> tuple[float | None, dict[str, Any] | None]:
    """(vocabulary coverage, {"accuracy", "n"}) of reviewed examples that were added after the model was trained."""
    rows = _reviewed_since(taxonomy_id, max(record["created_at"], since))
    if len(rows) < MIN_REVIEWED:
        return None, None
    try:
        model = local.load(record)
    except DocIntelError:
        return None, None
    coverage = local.coverage(model, [r["text"] for r in rows])
    singles = [r for r in rows if len(r["labels"]) == 1] if not model.multi_label else []
    if not singles:
        return round(coverage, 4), None
    hits = 0
    for r in singles:
        by_class, _ = local.predict(model, r["text"])
        hits += max(by_class, key=lambda k: by_class[k]) == r["labels"][0]
    return round(coverage, 4), {"accuracy": round(hits / len(singles), 4), "n": len(singles)}


def drift_report(taxonomy_id: str, days: int = 30) -> dict[str, Any]:
    """Compares the prediction log of the last `days` days with the active model's reference. Blocking (reads the store and may load the model)."""
    days = max(1, min(int(days), 365))
    since = store.day_floor(days)
    log = store.prediction_log(taxonomy_id, since=since)
    record = store.active_classifier_model(taxonomy_id)
    reference = record["reference"] if record else None
    n = len(log)
    counts = Counter(row["top_label"] or NO_LABEL for row in log)
    recent_dist = {k: v / n for k, v in counts.items()} if n else {}
    report: dict[str, Any] = {"taxonomy_id": taxonomy_id, "window_days": days, "status": "insufficient_data", "psi": None, "psi_raw": None, "js_distance": None, "confidence_shift": None,
                              "low_confidence_share": None, "n_recent": n, "vocabulary_coverage": None, "recent_accuracy": None,
                              "model_version": record["version"] if record else None, "distribution": [], "reference": reference, "thresholds": THRESHOLDS,
                              "recommendation": ""}
    confidences = np.array([row["confidence"] for row in log if row["confidence"] is not None], dtype=float)
    if not reference:
        report["recommendation"] = "No local classifier is active for this taxonomy, so there is nothing to compare against. Review some documents and train one."
        return report
    ref_dist = reference["label_distribution"]
    report["distribution"] = sorted(({"label": x, "reference": round(ref_dist.get(x, 0.0), 4), "recent": round(recent_dist.get(x, 0.0), 4),
                                      "delta": round(recent_dist.get(x, 0.0) - ref_dist.get(x, 0.0), 4)} for x in ref_dist.keys() | recent_dist.keys()), key=lambda d: -abs(d["delta"]))
    if n == 0:
        report["recommendation"] = f"No documents were classified in the last {days} days, so there is nothing to compare."
        return report
    low_conf = float((confidences < reference.get("min_confidence", 0.5)).mean()) if confidences.size else None
    shift = float(confidences.mean() - reference["mean_top_confidence"]) if confidences.size else None
    raw_psi = psi(ref_dist, recent_dist)
    value = max(0.0, raw_psi - (len(ref_dist) - 1) / n)  # n predictions over k labels score about (k-1)/n even when nothing changed
    coverage, accuracy = _recent_reviewed(record, taxonomy_id, since)  # type: ignore[arg-type]
    report.update({"psi": round(value, 4), "psi_raw": round(raw_psi, 4), "js_distance": round(js_distance(ref_dist, recent_dist), 4), "confidence_shift": None if shift is None else round(shift, 4),
                   "low_confidence_share": None if low_conf is None else round(low_conf, 4), "vocabulary_coverage": coverage, "recent_accuracy": accuracy})
    t = THRESHOLDS
    signals = {"label mix": _level(value, t["psi_watch"], t["psi_drifted"], falling=False)}
    if shift is not None:
        signals["confidence"] = _level(shift, t["confidence_drop_watch"], t["confidence_drop_drifted"], falling=True)
    if low_conf is not None:
        signals["low-confidence share"] = _level(low_conf - reference.get("low_confidence_share", 0.0), t["low_confidence_rise_watch"], t["low_confidence_rise_drifted"], falling=False)
    if coverage is not None:
        signals["vocabulary"] = _level(coverage - reference.get("vocabulary_coverage", coverage), t["coverage_drop_watch"], t["coverage_drop_drifted"], falling=True)
    if n < t["min_predictions"]:
        report["recommendation"] = f"Only {n} documents were classified in the last {days} days. At least {t['min_predictions']} are needed for a reliable comparison."
        return report
    level = max(signals.values())
    report["status"] = _STATUS[level]
    report["recommendation"] = _recommendation(report, signals, accuracy)
    return report


def _recommendation(report: dict[str, Any], signals: dict[str, int], accuracy: dict[str, Any] | None) -> str:
    if not any(signals.values()):
        return "Live predictions look like the data the model was trained on. No action needed."
    reasons = []
    if signals["label mix"]:
        top = next((d for d in report["distribution"] if d["delta"]), None)
        reasons.append(f"the label mix moved (index {report['psi']:.2f}" + (f", most of all '{top['label']}' at {top['recent']:.0%} instead of {top['reference']:.0%}" if top else "") + ")")
    if signals.get("confidence"):
        reasons.append(f"average confidence changed by {report['confidence_shift']:+.2f}")
    if signals.get("low-confidence share"):
        reasons.append(f"{report['low_confidence_share']:.0%} of predictions are below the minimum confidence")
    if signals.get("vocabulary"):
        reasons.append(f"the model knows only {report['vocabulary_coverage']:.0%} of the words in newly reviewed documents")
    text = "Compared with training, " + "; ".join(reasons) + ". "
    if accuracy:
        text += f"On {accuracy['n']} newly reviewed documents the model is right {accuracy['accuracy']:.0%} of the time. "
    return text + ("Keep watching it and look at recent low-confidence documents." if max(signals.values()) == 1 else
                   "Review recent documents, add reviewed examples for the labels that grew, and train a new version.")
