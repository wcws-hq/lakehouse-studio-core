# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Databricks shape of `ai_extract` and `ai_classify` (version 2.1): the option keys of Databricks, and the result keys `response`, `error_message` and `metadata`.

https://docs.databricks.com/gcp/en/sql/language-manual/functions/ai_extract and .../ai_classify. A query written for Databricks reads `->'$.response.total.value'` or
`->>'$.response[0].value'`; the Document Intelligence result (`values`, `fields`, `labels`, `error`, ...) stays in the same JSON for the callers that were written first, so
nothing that read it breaks. Pure functions: no imports from the rest of the app except the error type of the statement.

Differences from Databricks, all documented in docs/ai-functions.md: only version 2.1 is produced (1.0 and 2.0 have other shapes and are refused); `confidence_score` is the
calibrated confidence of Document Intelligence; citations of a document (not text) carry page fractions (0 to 1) in `coord` instead of pixels; an array of scalars is a list of
`{"value": ...}`.
"""
from dataclasses import dataclass
from typing import Any

from app.engines.statement import FunctionError

VERSION = "2.1"
KEYS = {"extract": ("version", "instructions", "mode", "enableCitations", "enableConfidenceScores"),
        "classify": ("version", "instructions", "multilabel", "enableConfidenceScores", "enableRationales")}
MAX_INSTRUCTIONS = 20000


@dataclass(frozen=True)
class Dbx:
    instructions: str | None = None
    precision: bool = False
    citations: bool = False
    confidence: bool = False
    multilabel: bool = False
    rationales: bool = False


def _flag(key: str, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise FunctionError(f"The option '{key}' must be 'true' or 'false'")


def pop(kind: str, raw: dict[str, Any]) -> Dbx:
    """Removes the Databricks option keys of `kind` ("extract" or "classify") from `raw` and returns them, checked."""
    got = {k: raw.pop(k) for k in KEYS[kind] if k in raw}
    version = got.get("version")
    if version is not None and str(version) != VERSION:
        raise FunctionError(f"The option 'version' is '{version}'. Only version '{VERSION}' is produced here (it is the recommended one); 1.0 and 2.0 have other result shapes")
    instructions = got.get("instructions")
    if instructions is not None:
        if not isinstance(instructions, str) or len(instructions) >= MAX_INSTRUCTIONS:
            raise FunctionError(f"The option 'instructions' must be text of fewer than {MAX_INSTRUCTIONS} characters")
    mode = got.get("mode")
    if mode is not None and mode != "precision":
        raise FunctionError("The option 'mode' can only be 'precision'")
    return Dbx(instructions=instructions, precision=mode == "precision",
               citations=_flag("enableCitations", got["enableCitations"]) if "enableCitations" in got else False,
               confidence=_flag("enableConfidenceScores", got["enableConfidenceScores"]) if "enableConfidenceScores" in got else False,
               multilabel=_flag("multilabel", got["multilabel"]) if "multilabel" in got else False,
               rationales=_flag("enableRationales", got["enableRationales"]) if "enableRationales" in got else False)


# ---------------------------------------------------------------------------- results

def _wrap(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _wrap(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_wrap(v) for v in value]
    return {"value": value}


class _Citations:
    def __init__(self, text: str | None) -> None:
        self.text = text
        self.items: list[dict[str, Any]] = []

    def ids(self, citations: list[dict[str, Any]]) -> list[int]:
        out: list[int] = []
        for c in citations:
            entry = self._entry(len(self.items), c)
            if entry is None:
                continue
            self.items.append(entry)
            out.append(entry["id"])
        return out

    def _entry(self, n: int, c: dict[str, Any]) -> dict[str, Any] | None:
        if self.text is not None:
            quote = c.get("quote") or ""
            start = self.text.find(quote) if quote else -1
            return {"id": n, "start": start, "stop": start + len(quote)} if start >= 0 else None
        box = c.get("bbox")
        if not box or c.get("page") is None:
            return None
        return {"id": n, "bbox": [{"coord": [box["x0"], box["y0"], box["x1"], box["y1"]], "page_id": int(c["page"]) - 1}]}


def _leaf(field: dict[str, Any], dbx: Dbx, cites: _Citations) -> Any:
    kind = field.get("type")
    confidence = {"confidence_score": round(float(field.get("confidence") or 0.0), 4)} if dbx.confidence else {}
    if kind == "object" and isinstance(field.get("normalized_value"), dict):
        return _wrap(field["normalized_value"])
    if kind == "array":
        if field.get("items") is not None:
            return [{col: {"value": v, **confidence} for col, v in (item.get("values") or {}).items()} for item in field["items"]]
        if isinstance(field.get("normalized_value"), list):
            return [{"value": v} for v in field["normalized_value"]]
    value = field.get("normalized_value")
    if value is None and field.get("status") != "missing":
        value = field.get("value")
    out: dict[str, Any] = {"value": value if field.get("status") != "missing" else None}
    if dbx.citations:
        ids = cites.ids(field.get("citations") or [])
        if ids:
            out["citation_ids"] = ids
    out.update(confidence)
    return out


def extract(body: dict[str, Any], dbx: Dbx, text: str | None) -> dict[str, Any]:
    """The Databricks keys of one successful extraction (`text`: the input when it was plain text, so citations are character spans)."""
    cites = _Citations(text)
    response = {name: _leaf(field, dbx, cites) for name, field in (body.get("fields") or {}).items()}
    metadata: dict[str, Any] = {"version": VERSION}
    if dbx.precision:
        metadata["mode"] = "precision"
    if dbx.citations:
        metadata["chunk_type"] = "span" if text is not None else "bbox"
        metadata["citations"] = cites.items
    return {"response": response, "error_message": None, "metadata": metadata, **body}


def classify(body: dict[str, Any], dbx: Dbx) -> dict[str, Any]:
    labels = body.get("labels") or []
    if not dbx.multilabel:
        labels = labels[:1]
    response = []
    for item in labels:
        entry: dict[str, Any] = {"value": item["label"]}
        if dbx.confidence:
            entry["confidence_score"] = round(float(item.get("confidence") or 0.0), 4)
        if dbx.rationales and body.get("rationale"):
            entry["rationale"] = body["rationale"]
        response.append(entry)
    return {"response": response, "error_message": None, "metadata": {"version": VERSION}, **body}


def failed(error: dict[str, Any]) -> dict[str, Any]:
    """A row that could not be processed: the Document Intelligence `error` object, and the Databricks `error_message` next to a null `response`."""
    return {"response": None, "error_message": error["message"], "metadata": {"version": VERSION}, "error": error}
