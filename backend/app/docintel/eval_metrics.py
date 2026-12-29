# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Evaluation metrics of Document Intelligence: pure functions over per-example verdicts, no I/O.

Two steps. `judge_field` and `judge_labels` compare ONE expected value (or label set) with ONE prediction and return a verdict dict; `aggregate` turns the
verdicts of a whole evaluation set into the metrics block stored on the evaluation run (`EvalRunRecord.metrics`). `compare` and `gate` read two such
blocks or one block and the set's thresholds. Everything is deterministic, so a stored run can be re-aggregated or compared years later.

Comparison rules (the "normalized" accuracy; the "exact" accuracy is the plain trimmed string equality of the expected value and the predicted text):
numbers match within 0.5 % relative or 0.01 absolute, integers exactly, dates as ISO dates, currency as amount (same tolerance) plus code, enums and strings
case-folded with collapsed whitespace, booleans as booleans, arrays as unordered sets (arrays of objects: rows paired by best matching, a row matches when
every expected cell does).

Precision, recall and F1 treat "the extractor returned a value" (`found`) as a prediction: a correct value is a true positive, a wrong value is a false
positive AND a false negative, a missing expected value is a false negative, a value returned where none was expected is a false positive, and nothing
returned where nothing was expected is a true negative that no ratio uses. A failed example has no predictions, so it lowers recall; it is also counted in `n_errored`.
"""
import calendar
import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable

from app.docintel.models import EvalThresholds, ExtractionSchema, FieldSpec

METRICS_VERSION = "docintel.eval-metrics/v1"
NUMBER_REL_TOL = 0.005
NUMBER_ABS_TOL = 0.01
CALIBRATION_BINS = 10
UNKNOWN = "unknown"  # the label (row and column of the confusion matrix) for "no label was chosen"

# ====================================================================== typed comparison


@dataclass(frozen=True, eq=False)
class TypeInfo:
    """What a field holds, enough to compare it: `kind` is a `FieldSpec.type`; `item` describes array elements, `columns` the keys of an object."""
    kind: str = "string"
    item: "TypeInfo | None" = None
    columns: dict[str, "TypeInfo"] = field(default_factory=dict)


def type_info(spec: FieldSpec) -> TypeInfo:
    if spec.type == "array":
        if spec.fields:
            return TypeInfo("array", item=TypeInfo("object", columns={f.name: type_info(f) for f in spec.fields}))
        return TypeInfo("array", item=TypeInfo(spec.item_type or "string"))
    if spec.type == "object":
        return TypeInfo("object", columns={f.name: type_info(f) for f in spec.fields})
    return TypeInfo(spec.type)


def type_infos(schema: ExtractionSchema) -> dict[str, TypeInfo]:
    return {f.name: type_info(f) for f in schema.fields}


def _fold(value: Any) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value)).casefold().split())


def _decimal(text: str) -> float | None:
    """A number written in any common style ("1,344.70", "1.344,70", "1 344,70", "(12.50)", "-3") as a float."""
    s = text.strip()
    negative = (s.startswith("(") and s.endswith(")")) or s.startswith("-") or s.startswith("\u2212") or s.endswith("-")
    digits = re.sub(r"[^\d.,]", "", s)
    if not re.search(r"\d", digits):
        return None
    dot, comma = digits.rfind("."), digits.rfind(",")
    if dot >= 0 and comma >= 0:
        decimal_sep = "." if dot > comma else ","
        digits = digits.replace("," if decimal_sep == "." else ".", "").replace(decimal_sep, ".")
    elif dot >= 0 or comma >= 0:
        sep = "." if dot >= 0 else ","
        head, _, tail = digits.rpartition(sep)
        if digits.count(sep) > 1 or (sep == "," and len(tail) == 3 and 1 <= len(head) <= 3 and not head.startswith("0")):
            digits = digits.replace(sep, "")  # grouping, not a decimal point
        else:
            digits = f"{head}.{tail}"
    try:
        value = float(digits)
    except ValueError:
        return None
    return -value if negative else value


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        out = float(value)
        return out if math.isfinite(out) else None
    if _is_money(value):
        return _number(value["amount"])
    if isinstance(value, str):
        return _decimal(value)
    return None


def _num_close(a: float, b: float) -> bool:
    diff = abs(a - b)
    return diff <= NUMBER_ABS_TOL or diff <= NUMBER_REL_TOL * max(abs(a), abs(b))


_ISO_DATE = re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$")


def _iso_date(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        m = _ISO_DATE.match(value)
        if m:
            try:
                return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
            except ValueError:
                return None
    return None


_TRUE, _FALSE = {"true", "yes", "y", "1", "t"}, {"false", "no", "n", "0", "f"}


def _boolean(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value) if value in (0, 1) else None
    if isinstance(value, str):
        low = value.strip().lower()
        return True if low in _TRUE else False if low in _FALSE else None
    return None


def _is_money(value: Any) -> bool:
    return isinstance(value, dict) and "amount" in value and set(value) <= {"amount", "currency"}  # a table row with an `amount` column is not money


def _money(value: Any) -> tuple[float | None, str | None]:
    if _is_money(value):
        code = value.get("currency")
        return _number(value["amount"]), (str(code).strip().upper() if code else None)
    return _number(value), None


def _kind_of(value: Any, info: TypeInfo | None) -> str:
    if info is not None:
        return info.kind
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float, Decimal)):
        return "number"
    if _is_money(value):
        return "currency"
    if isinstance(value, str) and _iso_date(value):
        return "date"
    return "string"


def _scalar_equal(expected: Any, predicted: Any, kind: str) -> bool:
    if kind in ("number", "integer"):
        x, y = _number(expected), _number(predicted)
        if x is None or y is None:
            return _fold(expected) == _fold(predicted)
        return x == y if kind == "integer" else _num_close(x, y)
    if kind == "currency":
        (x, xc), (y, yc) = _money(expected), _money(predicted)
        if x is None or y is None:
            return _fold(expected) == _fold(predicted)
        return _num_close(x, y) and (xc is None or xc == yc)
    if kind == "date":
        x, y = _iso_date(expected), _iso_date(predicted)
        return x == y if x and y else _fold(expected) == _fold(predicted)
    if kind == "boolean":
        x, y = _boolean(expected), _boolean(predicted)
        return x == y if x is not None and y is not None else _fold(expected) == _fold(predicted)
    return _fold(expected) == _fold(predicted)


@dataclass
class Match:
    correct: bool
    score: float  # share of the expected parts that matched: 1.0 or 0.0 for a scalar, matched rows over expected rows for an array
    detail: dict[str, Any] | None = None


def _object_score(expected: dict[str, Any], predicted: Any, info: TypeInfo | None) -> float:
    """Share of the expected keys whose value the prediction reproduces. Keys the expectation leaves out are not judged."""
    if not expected:
        return 1.0
    if not isinstance(predicted, dict):
        return 0.0
    hit = sum(1 for k, v in expected.items() if _equal(v, predicted.get(k), info.columns.get(k) if info else None))
    return hit / len(expected)


def _equal(expected: Any, predicted: Any, info: TypeInfo | None) -> bool:
    return compare_value(expected, predicted, info).correct


def _best_matching(scores: list[list[float]]) -> list[tuple[int, int]]:
    import numpy as np
    from scipy.optimize import linear_sum_assignment

    rows, cols = linear_sum_assignment(-np.array(scores, dtype=float))
    return list(zip(rows.tolist(), cols.tolist()))


def _compare_list(expected: list[Any], predicted: Any, info: TypeInfo | None) -> Match:
    pred = predicted if isinstance(predicted, list) else ([] if predicted is None else [predicted])
    item = info.item if info else None
    if not expected and not pred:
        return Match(True, 1.0, {"expected": 0, "predicted": 0, "matched": 0})
    if not expected or not pred:
        return Match(False, 0.0, {"expected": len(expected), "predicted": len(pred), "matched": 0})

    def pair(x: Any, y: Any) -> float:
        if isinstance(x, dict) and not _is_money(x):
            return _object_score(x, y, item)
        return 1.0 if _scalar_equal(x, y, _kind_of(x, item)) else 0.0

    scores = [[pair(x, y) for y in pred] for x in expected]
    matched = sum(1 for i, j in _best_matching(scores) if scores[i][j] == 1.0)
    return Match(matched == len(expected) == len(pred), matched / len(expected), {"expected": len(expected), "predicted": len(pred), "matched": matched})


def compare_value(expected: Any, predicted: Any, info: TypeInfo | None = None) -> Match:
    """Typed comparison of an expected value with a predicted (normalized) one."""
    if isinstance(expected, list) or (info is not None and info.kind == "array"):
        return _compare_list(expected if isinstance(expected, list) else [expected], predicted, info)
    if isinstance(expected, dict) and not _is_money(expected):
        score = _object_score(expected, predicted, info)
        return Match(score == 1.0, score)
    ok = _scalar_equal(expected, predicted, _kind_of(expected, info))
    return Match(ok, 1.0 if ok else 0.0)


def _is_absent(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return str(value).strip()


def judge_field(info: TypeInfo | None, expected: Any, *, found: bool, value: Any, normalized: Any) -> dict[str, Any]:
    """The verdict for one field of one example. `found` says the extractor returned a value; `value` is its raw text, `normalized` its typed form."""
    present = not _is_absent(expected)
    detail: dict[str, Any] | None = None
    if not present:
        correct = exact = not found  # nothing expected: returning something is a mistake
        score = 1.0 if correct else 0.0
    elif not found:
        correct = exact = False
        score = 0.0
    else:
        predicted = normalized if normalized is not None else value
        m = compare_value(expected, predicted, info)
        correct, score, detail = m.correct, m.score, m.detail
        exact = _text(expected) in (_text(normalized), _text(value))
    return {"expected": expected, "predicted": normalized, "raw": value, "present": present, "found": found, "correct": correct, "exact": exact, "score": score,
            "detail": detail}


def judge_labels(expected: list[str], predicted: list[str], *, multi_label: bool) -> dict[str, Any]:
    """The verdict for the labels of one example: top-1 correct for one label per document, set equality (and Jaccard) for several."""
    e, p = set(expected), set(predicted)
    if multi_label:
        union = e | p
        return {"expected": list(expected), "predicted": list(predicted), "correct": e == p, "jaccard": len(e & p) / len(union) if union else 1.0}
    return {"expected": list(expected), "predicted": list(predicted), "correct": bool(predicted) and predicted[0] in e, "jaccard": None}


# ====================================================================== do the citations support the expected value?

_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m} | {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
_NUMBERS = re.compile(r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?|\d[\d.,]*\d|\d")


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold())


def _leaves(value: Any, info: TypeInfo | None) -> Iterable[tuple[Any, str]]:
    if _is_absent(value):
        return
    if _is_money(value):
        yield value["amount"], "number"
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _leaves(v, info.columns.get(k) if info else None)
    elif isinstance(value, list):
        for v in value:
            yield from _leaves(v, info.item if info else None)
    else:
        kind = _kind_of(value, info)
        yield value, "number" if kind in ("number", "integer", "currency") else kind


def _in_quote(value: Any, kind: str, quote: str) -> bool:
    if kind == "boolean":
        return True  # a yes/no answer has no text of its own to look for
    if kind == "number":
        want = _number(value)
        if want is not None:
            return any((n := _decimal(m)) is not None and _num_close(n, want) for m in _NUMBERS.findall(quote))
    if kind == "date":
        iso = _iso_date(value)
        if iso:
            y, m, d = (int(x) for x in iso.split("-"))
            tokens = set(_words(quote))
            has_year = str(y) in tokens or f"{y % 100:02d}" in tokens
            has_day = str(d) in tokens or f"{d:02d}" in tokens
            has_month = (str(m) in tokens or f"{m:02d}" in tokens or any(_MONTHS.get(t) == m for t in tokens) or
                         any(t.isalpha() and len(t) >= 3 for t in tokens))  # a month named in another language
            return has_year and has_day and has_month
    wanted = _words(str(value))
    have = set(_words(quote))
    return all(w in have for w in wanted)


def citation_supports(citations: list[dict[str, Any]], expected: Any, info: TypeInfo | None = None) -> bool:
    """True when at least one citation is grounded in the document AND the grounded quotes together contain every part of the expected value
    (all words of a string, the number in any notation, day, month and year of a date)."""
    quotes = [str(c.get("quote") or "") for c in citations if c.get("grounded") and str(c.get("quote") or "").strip()]
    if not quotes:
        return False
    text = "\n".join(quotes)
    return all(_in_quote(v, k, text) for v, k in _leaves(expected, info))


# ====================================================================== aggregation


def _r(x: float | None, digits: int = 6) -> float | None:
    return None if x is None else round(x, digits)


def _prf(tp: int, fp: int, fn: int) -> tuple[float | None, float | None, float | None]:
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    if tp + fp + fn == 0:
        return precision, recall, None
    if tp == 0:
        return precision, recall, 0.0
    assert precision is not None and recall is not None
    return precision, recall, 2 * precision * recall / (precision + recall)


def _mean(values: Iterable[float | None]) -> float | None:
    xs = [v for v in values if v is not None]
    return sum(xs) / len(xs) if xs else None


@dataclass
class _FieldAcc:
    n: int = 0
    support: int = 0
    correct: int = 0
    exact: int = 0
    tp: int = 0
    fp: int = 0
    fn: int = 0
    tn: int = 0
    answered: int = 0  # found, among the examples that expected a value
    conf_sum: float = 0.0
    conf_n: int = 0
    cite_checked: int = 0
    cite_ok: int = 0
    rows_expected: int = 0
    rows_predicted: int = 0
    rows_matched: int = 0
    rows_seen: bool = False

    def add(self, e: dict[str, Any]) -> None:
        self.n += 1
        self.correct += bool(e["correct"])
        self.exact += bool(e["exact"])
        found, present, correct = bool(e["found"]), bool(e["present"]), bool(e["correct"])
        self.support += present
        self.answered += present and found
        if found and correct:
            self.tp += 1
        elif found:
            self.fp += 1
            self.fn += present
        elif present:
            self.fn += 1
        else:
            self.tn += 1
        if found and e.get("confidence") is not None:
            self.conf_sum += float(e["confidence"])
            self.conf_n += 1
        if found and present and e.get("citation_ok") is not None:
            self.cite_checked += 1
            self.cite_ok += bool(e["citation_ok"])
        d = e.get("detail")
        if d and "matched" in d:
            self.rows_seen = True
            self.rows_expected += d["expected"]
            self.rows_predicted += d["predicted"]
            self.rows_matched += d["matched"]

    def out(self) -> dict[str, Any]:
        p, r, f = _prf(self.tp, self.fp, self.fn)
        out: dict[str, Any] = {
            "n": self.n, "support": self.support, "accuracy": _r(self.correct / self.n), "exact_accuracy": _r(self.exact / self.n), "precision": _r(p), "recall": _r(r), "f1": _r(f),
            "tp": self.tp, "fp": self.fp, "fn": self.fn, "tn": self.tn, "coverage": _r(self.answered / self.support) if self.support else None,
            "mean_confidence": _r(self.conf_sum / self.conf_n) if self.conf_n else None,
            "citation_precision": _r(self.cite_ok / self.cite_checked) if self.cite_checked else None}
        if self.rows_seen:
            rp, rr, rf = _prf(self.rows_matched, self.rows_predicted - self.rows_matched, self.rows_expected - self.rows_matched)
            out["rows"] = {"expected": self.rows_expected, "predicted": self.rows_predicted, "matched": self.rows_matched, "precision": _r(rp), "recall": _r(rr), "f1": _r(rf)}
        return out


def field_metrics(entries: Iterable[tuple[str, dict[str, Any]]]) -> dict[str, Any] | None:
    """Per-field, micro and macro metrics over `(field name, verdict + confidence + citation_ok)` pairs, or None when there are none."""
    per: dict[str, _FieldAcc] = {}
    for name, e in entries:
        per.setdefault(name, _FieldAcc()).add(e)
    if not per:
        return None
    tp, fp, fn = (sum(getattr(a, k) for a in per.values()) for k in ("tp", "fp", "fn"))
    n = sum(a.n for a in per.values())
    p, r, f = _prf(tp, fp, fn)
    per_out = {name: a.out() for name, a in sorted(per.items())}
    micro = {"n": n, "precision": _r(p), "recall": _r(r), "f1": _r(f), "accuracy": _r(sum(a.correct for a in per.values()) / n),
             "exact_accuracy": _r(sum(a.exact for a in per.values()) / n), "tp": tp, "fp": fp, "fn": fn}
    macro = {"fields": len(per_out), **{k: _r(_mean(v[k] for v in per_out.values())) for k in ("precision", "recall", "f1", "accuracy", "exact_accuracy")}}
    return {"n": n, "micro": micro, "macro": macro, "per_field": per_out}


def _single_label(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def truth(r: dict[str, Any]) -> str:
        top = r["predicted"][0] if r["predicted"] else None
        return top if top in r["expected"] else r["expected"][0]

    pairs = [(truth(r), r["predicted"][0] if r["predicted"] else UNKNOWN) for r in rows]
    names = sorted(({x for x, _ in pairs} | {y for _, y in pairs}) - {UNKNOWN})
    labels = names + [UNKNOWN]
    index = {name: i for i, name in enumerate(labels)}
    matrix = [[0] * len(labels) for _ in labels]
    for x, y in pairs:
        matrix[index[x]][index[y]] += 1
    per: dict[str, Any] = {}
    for name in labels:
        i = index[name]
        support, predicted = sum(matrix[i]), sum(row[i] for row in matrix)
        if name == UNKNOWN and not support:
            continue
        tp = matrix[i][i]
        p, rc, f = _prf(tp, 0 if name == UNKNOWN else predicted - tp, support - tp)
        per[name] = {"support": support, "predicted": predicted, "tp": tp, "precision": _r(p), "recall": _r(rc), "f1": _r(f)}
    correct = sum(1 for x, y in pairs if x == y)
    wrong_answered = sum(1 for x, y in pairs if x != y and y != UNKNOWN)
    p, rc, f = _prf(correct, wrong_answered, len(pairs) - correct)
    out: dict[str, Any] = {
        "accuracy": _r(correct / len(pairs)), "micro": {"precision": _r(p), "recall": _r(rc), "f1": _r(f)}, "macro": {"labels": len(per), **{k: _r(_mean(v[k] for v in per.values())) for k in ("precision", "recall", "f1")}},
        "macro_f1": _r(_mean(v["f1"] for v in per.values())), "micro_f1": _r(f), "per_label": per, "confusion": {"labels": labels, "matrix": matrix, "rows": "expected", "columns": "predicted"}}
    depth = max(x.count("/") + 1 for x, _ in pairs)
    if depth > 1:
        out["accuracy_by_level"] = [_r(sum(1 for x, y in pairs if x.split("/")[:d] == y.split("/")[:d]) / len(pairs)) for d in range(1, depth + 1)]
    return out


def _multi_label(rows: list[dict[str, Any]]) -> dict[str, Any]:
    names = sorted({x for r in rows for x in (*r["expected"], *r["predicted"])})
    per: dict[str, Any] = {}
    for name in names:
        tp = sum(1 for r in rows if name in r["expected"] and name in r["predicted"])
        fp = sum(1 for r in rows if name not in r["expected"] and name in r["predicted"])
        fn = sum(1 for r in rows if name in r["expected"] and name not in r["predicted"])
        p, rc, f = _prf(tp, fp, fn)
        per[name] = {"support": tp + fn, "predicted": tp + fp, "tp": tp, "precision": _r(p), "recall": _r(rc), "f1": _r(f)}
    tp, fp, fn = sum(v["tp"] for v in per.values()), sum(v["predicted"] - v["tp"] for v in per.values()), sum(v["support"] - v["tp"] for v in per.values())
    p, rc, f = _prf(tp, fp, fn)
    set_accuracy = sum(1 for r in rows if r["correct"]) / len(rows)
    return {"accuracy": _r(set_accuracy), "set_accuracy": _r(set_accuracy), "jaccard": _r(sum(r["jaccard"] for r in rows) / len(rows)),
            "micro": {"precision": _r(p), "recall": _r(rc), "f1": _r(f)}, "macro": {"labels": len(per), **{k: _r(_mean(v[k] for v in per.values())) for k in ("precision", "recall", "f1")}},
            "macro_f1": _r(_mean(v["f1"] for v in per.values())), "micro_f1": _r(f), "per_label": per, "confusion": None}


def label_metrics(rows: list[dict[str, Any]], *, multi_label: bool = False) -> dict[str, Any] | None:
    """Label metrics over verdicts `{"expected", "predicted", "correct", "jaccard", "confidence"}`; rows without an expected label are not judged. None when no row is."""
    rows = [r for r in rows if r.get("expected")]
    if not rows:
        return None
    out = _multi_label(rows) if multi_label else _single_label(rows)
    answered = [r for r in rows if r["predicted"]]
    confs = [r["confidence"] for r in answered if r.get("confidence") is not None]
    return {"n": len(rows), "multi_label": multi_label, **out, "coverage": _r(len(answered) / len(rows)), "unknown_rate": _r(1 - len(answered) / len(rows)),
            "mean_confidence": _r(sum(confs) / len(confs)) if confs else None}


def calibration(pairs: list[tuple[float, bool]], bins: int = CALIBRATION_BINS) -> dict[str, Any]:
    """Expected calibration error over equal-width bins, the reliability bins, and the Brier score of `(confidence, was correct)` pairs.
    Every bin is listed (empty ones with null statistics) so a chart always has its axis."""
    counts, conf_sum, hit = [0] * bins, [0.0] * bins, [0] * bins
    brier = 0.0
    for c, ok in pairs:
        c = min(1.0, max(0.0, float(c)))
        b = min(int(c * bins), bins - 1)
        counts[b] += 1
        conf_sum[b] += c
        hit[b] += bool(ok)
        brier += (c - bool(ok)) ** 2
    n = len(pairs)
    out_bins = [{"lo": _r(i / bins), "hi": _r((i + 1) / bins), "n": counts[i], "mean_confidence": _r(conf_sum[i] / counts[i]) if counts[i] else None,
                 "accuracy": _r(hit[i] / counts[i]) if counts[i] else None} for i in range(bins)]
    ece = sum(counts[i] / n * abs(hit[i] / counts[i] - conf_sum[i] / counts[i]) for i in range(bins) if counts[i]) if n else None
    return {"n": n, "ece": _r(ece), "brier": _r(brier / n) if n else None, "bins": out_bins,
            "mean_confidence": _r(sum(conf_sum) / n) if n else None, "accuracy": _r(sum(hit) / n) if n else None}


def percentile(values: list[float], q: float) -> float | None:
    """Linear-interpolation percentile (`q` in 0..100), the same definition as numpy's default."""
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q / 100
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _latency(values: list[float]) -> dict[str, Any]:
    return {"n": len(values), "p50": _r(percentile(values, 50), 1), "p95": _r(percentile(values, 95), 1), "p99": _r(percentile(values, 99), 1),
            "mean": _r(sum(values) / len(values), 1) if values else None, "max": _r(max(values), 1) if values else None}


def aggregate(examples: list[dict[str, Any]], *, multi_label: bool = False) -> dict[str, Any]:
    """The metrics block of an evaluation run from its per-example results (`fields`: name -> verdict with `confidence` and `citation_ok`,
    `label`: label verdict with `confidence`, `latency_ms`, `tokens_in`, `tokens_out`, `model_calls`, `cost_usd`, `error`)."""
    entries = [(name, e) for ex in examples for name, e in (ex.get("fields") or {}).items()]
    fields = field_metrics(entries)
    labels = label_metrics([ex["label"] for ex in examples if ex.get("label")], multi_label=multi_label)
    field_pairs = [(float(e["confidence"]), bool(e["correct"])) for _, e in entries if e["found"] and e.get("confidence") is not None]
    label_pairs = [(float(r["confidence"]), bool(r["correct"])) for ex in examples if (r := ex.get("label")) and r.get("expected") and r["predicted"] and r.get("confidence") is not None]
    cal_fields, cal_labels, cal_all = calibration(field_pairs), calibration(label_pairs), calibration(field_pairs + label_pairs)
    cites = [(e.get("citation_ok") is True) for _, e in entries if e["found"] and e["present"] and e.get("citation_ok") is not None]
    citation = {"checked": len(cites), "ok": sum(cites)}
    present = [e for _, e in entries if e["present"]]
    answered_f = sum(1 for e in present if e["found"])
    label_rows = [ex["label"] for ex in examples if ex.get("label") and ex["label"].get("expected")]
    answered_l = sum(1 for r in label_rows if r["predicted"])
    coverage = {"fields": _r(answered_f / len(present)) if present else None, "labels": _r(answered_l / len(label_rows)) if label_rows else None,
                "overall": _r((answered_f + answered_l) / (len(present) + len(label_rows))) if present or label_rows else None}
    ok_examples = [ex for ex in examples if not ex.get("error")]
    latency = _latency([float(ex["latency_ms"]) for ex in ok_examples if ex.get("latency_ms") is not None])
    tokens_in, tokens_out = sum(int(ex.get("tokens_in") or 0) for ex in examples), sum(int(ex.get("tokens_out") or 0) for ex in examples)
    costs = [float(ex["cost_usd"]) for ex in examples if ex.get("cost_usd") is not None]
    summary: dict[str, Any] = {
        "examples": len(examples), "errored": len(examples) - len(ok_examples),
        "field_f1_micro": fields["micro"]["f1"] if fields else None, "field_f1_macro": fields["macro"]["f1"] if fields else None,
        "field_precision_micro": fields["micro"]["precision"] if fields else None, "field_recall_micro": fields["micro"]["recall"] if fields else None,
        "field_accuracy": fields["micro"]["accuracy"] if fields else None, "field_exact_accuracy": fields["micro"]["exact_accuracy"] if fields else None,
        "label_accuracy": labels["accuracy"] if labels else None, "label_macro_f1": labels["macro_f1"] if labels else None, "label_micro_f1": labels["micro_f1"] if labels else None,
        "label_jaccard": labels.get("jaccard") if labels else None, "ece": cal_all["ece"], "ece_fields": cal_fields["ece"], "ece_labels": cal_labels["ece"], "brier": cal_all["brier"],
        "citation_precision": _r(citation["ok"] / citation["checked"]) if citation["checked"] else None, "coverage": coverage["overall"],
        "latency_p50_ms": latency["p50"], "latency_p95_ms": latency["p95"], "latency_mean_ms": latency["mean"],
        "tokens_in": tokens_in, "tokens_out": tokens_out, "tokens_total": tokens_in + tokens_out, "cost_usd": _r(sum(costs)) if costs else None,
        "per_field_f1": {name: v["f1"] for name, v in fields["per_field"].items()} if fields else {}}
    return {"schema_version": METRICS_VERSION, "n_examples": len(examples), "n_evaluated": len(ok_examples), "n_errored": len(examples) - len(ok_examples),
            "fields": fields, "labels": labels, "calibration": {**cal_all, "fields": cal_fields, "labels": cal_labels}, "citation_precision": summary["citation_precision"],
            "citations": citation, "coverage": coverage, "latency_ms": latency, "tokens_in": tokens_in, "tokens_out": tokens_out, "tokens_total": tokens_in + tokens_out,
            "model_calls": sum(int(ex.get("model_calls") or 0) for ex in examples), "cost_usd": summary["cost_usd"], "summary": summary}


# ====================================================================== compare and gate

# Metrics that get better as they go down. Everything else numeric in `summary` is better when higher.
LOWER_IS_BETTER = frozenset({"ece", "ece_fields", "ece_labels", "brier", "latency_p50_ms", "latency_p95_ms", "latency_mean_ms", "tokens_in", "tokens_out", "tokens_total", "cost_usd", "errored"})
_COST_LIKE = frozenset({"latency_p50_ms", "latency_p95_ms", "latency_mean_ms", "tokens_in", "tokens_out", "tokens_total", "cost_usd", "errored"})
_NOT_COMPARED = frozenset({"examples", "per_field_f1"})


def summary_of(metrics: dict[str, Any]) -> dict[str, Any]:
    """The flat headline metrics of a stored metrics block (a flat dict is accepted as is)."""
    return metrics.get("summary", metrics) if metrics else {}


def _change(key: str, a: float | None, b: float | None, min_delta: float, min_relative: float) -> str:
    if a is None or b is None:
        return "n/a"
    delta = b - a
    if key in _COST_LIKE:
        significant = abs(delta) > 0 and (a == 0 or abs(delta) / abs(a) >= min_relative)
    else:
        significant = abs(delta) >= min_delta
    if not significant:
        return "unchanged"
    return "improved" if (delta < 0) == (key in LOWER_IS_BETTER) else "regressed"


def compare(a: dict[str, Any], b: dict[str, Any], *, min_delta: float = 0.005, min_relative: float = 0.05) -> dict[str, Any]:
    """Run `b` against run `a`: the change of every headline metric and of every field's F1, and the lists of what got worse and what got better.
    A quality metric changes when it moves by `min_delta`; latency, tokens, cost and errors when they move by `min_relative` of the old value."""
    sa, sb = summary_of(a), summary_of(b)
    metrics: dict[str, Any] = {}
    regressions: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []

    def row(key: str, x: Any, y: Any) -> dict[str, Any]:
        change = _change(key, x, y, min_delta, min_relative)
        out = {"a": x, "b": y, "delta": _r(y - x) if x is not None and y is not None else None, "change": change}
        if change in ("regressed", "improved"):
            (regressions if change == "regressed" else improvements).append({"metric": key, "a": x, "b": y, "delta": out["delta"]})
        return out

    for key in sorted((set(sa) | set(sb)) - _NOT_COMPARED):
        x, y = sa.get(key), sb.get(key)
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) or v is None for v in (x, y)):
            metrics[key] = row(key, x, y)
    fa, fb = sa.get("per_field_f1") or {}, sb.get("per_field_f1") or {}
    fields = {name: row(f"f1.{name}", fa.get(name), fb.get(name)) for name in sorted(set(fa) | set(fb))}
    return {"metrics": metrics, "fields": fields, "regressions": regressions, "improvements": improvements}


def compare_examples(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> dict[str, Any]:
    """The documents whose result changed between two runs: a field or the label went from right to wrong (regressed) or wrong to right (improved)."""
    by_a = {ex["document_id"]: ex for ex in a}
    by_b = {ex["document_id"]: ex for ex in b}
    changed: list[dict[str, Any]] = []
    for doc_id in sorted(set(by_a) & set(by_b)):
        ea, eb = by_a[doc_id], by_b[doc_id]
        flips: dict[str, Any] = {}
        for name in sorted(set(ea.get("fields") or {}) | set(eb.get("fields") or {})):
            fa, fb = (ea.get("fields") or {}).get(name), (eb.get("fields") or {}).get(name)
            ca, cb = bool(fa and fa["correct"]), bool(fb and fb["correct"])
            if ca != cb:
                flips[name] = {"a": ca, "b": cb, "expected": (fb or fa)["expected"], "a_value": fa["predicted"] if fa else None, "b_value": fb["predicted"] if fb else None}
        la, lb = ea.get("label"), eb.get("label")
        label = None
        if la and lb and bool(la["correct"]) != bool(lb["correct"]):
            label = {"a": bool(la["correct"]), "b": bool(lb["correct"]), "expected": lb["expected"], "a_value": la["predicted"], "b_value": lb["predicted"]}
        if flips or label:
            gained = sum(1 for f in flips.values() if f["b"]) + (1 if label and label["b"] else 0)
            lost = sum(1 for f in flips.values() if f["a"]) + (1 if label and label["a"] else 0)
            changed.append({"document_id": doc_id, "filename": eb.get("filename") or ea.get("filename"), "fields": flips, "label": label,
                            "change": "improved" if lost == 0 else "regressed" if gained == 0 else "mixed"})
    return {"changed": changed, "only_a": sorted(set(by_a) - set(by_b)), "only_b": sorted(set(by_b) - set(by_a)),
            "counts": {"compared": len(set(by_a) & set(by_b)), "changed": len(changed), "regressed": sum(1 for c in changed if c["change"] == "regressed"),
                       "improved": sum(1 for c in changed if c["change"] == "improved")}}


_GATES: tuple[tuple[str, str, str, str], ...] = (
    ("min_field_f1", "field_f1_micro", ">=", "micro F1 over all fields"),
    ("min_field_accuracy", "field_accuracy", ">=", "normalized field accuracy"),
    ("min_label_accuracy", "label_accuracy", ">=", "label accuracy"),
    ("max_ece", "ece", "<=", "expected calibration error"),
    ("min_citation_precision", "citation_precision", ">=", "citation precision"),
    ("max_p95_latency_ms", "latency_p95_ms", "<=", "95th percentile latency in ms"),
)


def gate(metrics: dict[str, Any], thresholds: EvalThresholds) -> dict[str, Any]:
    """`{"passed": bool, "checks": [{"name", "metric", "operator", "value", "threshold", "passed", "label"}]}`. Only configured thresholds are checked;
    a threshold whose metric does not exist in the run (no labels were evaluated, say) fails with a null value."""
    s = summary_of(metrics)
    checks: list[dict[str, Any]] = []

    def check(name: str, metric: str, op: str, threshold: float, label: str) -> None:
        value = s.get(metric) if not metric.startswith("f1.") else (s.get("per_field_f1") or {}).get(metric[3:])
        ok = value is not None and (value >= threshold if op == ">=" else value <= threshold)
        checks.append({"name": name, "metric": metric, "operator": op, "value": value, "threshold": threshold, "passed": bool(ok), "label": label})

    for name, metric, op, label in _GATES:
        threshold = getattr(thresholds, name)
        if threshold is not None:
            check(name, metric, op, threshold, label)
    for field_name, threshold in sorted(thresholds.per_field_min_f1.items()):
        check(f"per_field_min_f1.{field_name}", f"f1.{field_name}", ">=", threshold, f"F1 of {field_name}")
    return {"passed": all(c["passed"] for c in checks), "checks": checks}
