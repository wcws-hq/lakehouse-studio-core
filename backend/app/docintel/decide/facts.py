# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Facts: what a decision policy sees of one processed document, and the `{{placeholder}}` text that action parameters are filled from.

`build` and `from_run` turn classification, extraction and personal-data results into `models.Facts`. Placeholders are deliberately not expressions: `{{label}}`,
`{{fields.total}}`, `{{labels[0]}}` name a fact variable and walk plain keys and positions, nothing else. An unknown or missing value renders as empty text.
"""
import json
import re
from typing import Any

from app.docintel.decide import expr
from app.docintel.document import Document
from app.docintel.models import ClassificationResult, ExtractionResult, Facts, PiiReport, Policy
from app.stores import docintel as store

PII_VARIABLES = ("pii", "pii_count")
MAX_RENDERED = 2000  # characters of one rendered text parameter
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+|\[\d+\])*)\s*\}\}")
_STEP = re.compile(r"\.([A-Za-z0-9_]+)|\[(\d+)\]")


# ====================================================================== building facts

def build(doc: Document | None, document_row: dict[str, Any], classification: ClassificationResult | None, extraction: ExtractionResult | None,
          pii_report: PiiReport | None) -> Facts:
    row = document_row or {}
    label: str | None = None
    labels: list[str] = []
    label_confidence = 0.0
    scores: dict[str, float] = {}
    extra: dict[str, Any] = {"metadata": row.get("metadata") or {}, "tags": row.get("labels") or [],
                             "prompt_injection": bool((extraction and extraction.injections) or (classification and classification.injections))}
    if classification:
        scores = {k: float(v) for k, v in classification.scores.items()}
        if classification.labels:
            label_confidence = float(classification.labels[0].confidence)
            if not classification.unknown:
                labels = [x.label for x in classification.labels]
                label = labels[0]
        if classification.engine:
            extra["classification_engine"] = classification.engine
    fields: dict[str, Any] = {}
    field_confidence: dict[str, float] = {}
    field_status: dict[str, str] = {}
    missing: list[str] = []
    confidence = label_confidence
    if extraction:
        for name, fr in extraction.fields.items():
            field_status[name] = fr.status
            field_confidence[name] = float(fr.confidence)
        for name, value in extraction.values.items():
            if value is not None:
                fields[name] = value
        missing = list(extraction.missing_required)
        confidence = float(extraction.overall_confidence)
        if extraction.engine:
            extra["extraction_engine"] = extraction.engine
    entities = [f.entity for f in pii_report.entities if f.count > 0] if pii_report else []
    return Facts(
        document_id=row.get("id"), filename=row.get("filename") or "", pages=len(doc.pages) if doc else int(row.get("pages") or 0),
        language=(doc.language if doc else None) or row.get("language"), label=label, labels=labels, label_confidence=label_confidence, scores=scores,
        fields=fields, field_confidence=field_confidence, field_status=field_status, missing=missing, confidence=confidence,
        needs_review=bool((extraction and extraction.needs_review) or (classification and classification.needs_review)),
        pii=sorted(set(entities)), pii_count=int(pii_report.total) if pii_report else 0, extra=extra)


def from_run(run_row: dict[str, Any], pii_report: PiiReport | None = None) -> Facts:
    """Facts of a stored run (the dict `store.get_run` returns). A run does not keep a personal-data scan: pass `pii_report` when the policy reads `pii`."""
    document = store.get_document(run_row["document_id"]) if run_row.get("document_id") else None
    classification = ClassificationResult.model_validate(run_row["classification"]) if run_row.get("classification") else None
    extraction = ExtractionResult.model_validate(run_row["extraction"]) if run_row.get("extraction") else None
    facts = build(None, document or {}, classification, extraction, pii_report)
    if not facts.document_id:
        facts.document_id = run_row.get("document_id")
    return facts


def policy_reads_pii(policy: Policy) -> bool:
    """Whether any enabled rule, or any action parameter, reads `pii` or `pii_count`, so the pipeline knows whether a personal-data scan is needed."""
    for rule in policy.rules:
        if not rule.enabled:
            continue
        try:
            if any(v in PII_VARIABLES for v in expr.compile_expr(rule.when).variables):
                return True
        except Exception:  # noqa: BLE001 - an invalid expression is reported by `policy.check`; here only be careful
            if re.search(r"\bpii(_count)?\b", rule.when):
                return True
        for action in rule.then:
            if _params_read_pii(action.params):
                return True
    return any(_params_read_pii(a.params) for a in policy.default)


def _params_read_pii(value: Any) -> bool:
    if isinstance(value, str):
        return any(p.split(".")[0].split("[")[0] in PII_VARIABLES for p in placeholders(value))
    if isinstance(value, dict):
        return any(_params_read_pii(v) for v in value.values())
    if isinstance(value, list):
        return any(_params_read_pii(v) for v in value)
    return False


# ====================================================================== placeholders

def placeholders(text: str) -> list[str]:
    """The paths named by `{{...}}` in a text, in order."""
    return _PLACEHOLDER.findall(text)


def check_placeholder(path: str) -> str | None:
    """None when `path` is a placeholder this module can resolve, else a plain reason."""
    root = re.match(r"[A-Za-z][A-Za-z0-9_]*", path)
    if not root or root.group(0) not in expr.VARIABLES:
        return f"'{root.group(0) if root else path}' is not a fact variable. Available: {', '.join(expr.VARIABLES)}"
    for key, _ in _STEP.findall(path[root.end():]):
        if key.startswith("_"):
            return "names that start with an underscore are not available"
    return None


def resolve(variables: dict[str, Any], path: str) -> Any:
    """The value `path` points at in the facts (as `Facts.model_dump(mode="json")`), or None."""
    root = re.match(r"[A-Za-z][A-Za-z0-9_]*", path)
    if not root or root.group(0) not in variables:
        return None
    value = variables[root.group(0)]
    for key, index in _STEP.findall(path[root.end():]):
        if value is None:
            return None
        if index:
            i = int(index)
            value = value[i] if isinstance(value, list) and i < len(value) else None
        elif key.startswith("_") or not isinstance(value, dict):
            return None
        else:
            value = value.get(key)
    return value


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return expr._fmt_num(value)
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(not isinstance(v, (list, dict)) for v in value):
        return ", ".join(_text(v) for v in value)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def render_text(text: str, variables: dict[str, Any]) -> Any:
    """A text with its placeholders filled. A text that is exactly one placeholder keeps the type of a number, true/false or null (so `sla_hours: "{{extra.sla}}"` is a
    number); lists and maps always become text. Everything else is text, cut at 2000 characters."""
    whole = _PLACEHOLDER.fullmatch(text.strip())
    if whole:
        value = resolve(variables, whole.group(1))
        if value is None or isinstance(value, (bool, int, float)):
            return value
        return _text(value)[:MAX_RENDERED]
    return _PLACEHOLDER.sub(lambda m: _text(resolve(variables, m.group(1))), text)[:MAX_RENDERED]


def render_params(params: Any, variables: dict[str, Any]) -> Any:
    """`params` with every text value rendered; keys and non-text values are kept as they are."""
    if isinstance(params, str):
        return render_text(params, variables) if "{{" in params else params
    if isinstance(params, dict):
        return {k: render_params(v, variables) for k, v in params.items()}
    if isinstance(params, list):
        return [render_params(v, variables) for v in params]
    return params


def dump(facts: Facts) -> dict[str, Any]:
    return facts.model_dump(mode="json")
