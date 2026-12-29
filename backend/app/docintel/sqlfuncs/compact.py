# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The compact schema and label forms of the Databricks AI functions, expanded into the full configuration bodies of Document Intelligence.

`ai_extract(text, '["invoice_id", "total"]')` and `ai_extract(text, '{"total": {"type": "number", "description": "..."}}')` name fields the way Databricks does, and
`ai_classify(text, '["urgent", "not_urgent"]')` or `ai_classify(text, '{"billing": "Payment or refund issues"}')` name labels. Anything that already is a full body (it has `fields`
or `labels`) passes through untouched. Pure functions: no imports from the rest of the app.
"""
from typing import Any

_SCALARS = ("string", "integer", "number", "boolean", "date", "currency")
_MAX_LABELS = 500


class CompactError(ValueError):
    """The compact form is malformed; the message says how."""


def _field(name: str, spec: Any) -> dict[str, Any]:
    if isinstance(spec, str):
        spec = {"type": spec}
    if not isinstance(spec, dict):
        raise CompactError(f"Field '{name}' must be described by an object such as {{\"type\": \"string\"}}")
    kind = spec.get("type", "string")
    out: dict[str, Any] = {"name": name, "type": kind, "description": str(spec.get("description") or "")}
    if kind == "enum":
        values = spec.get("values", spec.get("enum", spec.get("labels")))  # Databricks writes the allowed values of an enum under "labels"
        if not isinstance(values, list) or not values:
            raise CompactError(f"Field '{name}' is an enum and needs its allowed values as a list under \"values\"")
        out["enum"] = [str(v) for v in values]
    elif kind == "object":
        out["fields"] = [_field(n, s) for n, s in (spec.get("properties") or {}).items()]
        if not out["fields"]:
            raise CompactError(f"Field '{name}' is an object and needs \"properties\"")
    elif kind == "array":
        items = spec.get("items")
        if isinstance(items, dict) and items.get("type") == "object":
            out["fields"] = [_field(n, s) for n, s in (items.get("properties") or {}).items()]
            if not out["fields"]:
                raise CompactError(f"Field '{name}' is an array of objects and needs \"properties\" in \"items\"")
        else:
            item = items.get("type") if isinstance(items, dict) else items
            if item not in _SCALARS:
                raise CompactError(f"Field '{name}' is an array and needs \"items\" of one of: {', '.join(_SCALARS)}, or an object with \"properties\"")
            out["item_type"] = item
    elif kind not in _SCALARS:
        raise CompactError(f"Field '{name}' has the unknown type '{kind}'. Use one of: {', '.join((*_SCALARS, 'enum', 'object', 'array'))}")
    if spec.get("required"):
        out["required"] = True
    return out


def schema(parsed: Any) -> dict[str, Any]:
    """An extraction schema body from a JSON array of field names or a JSON object of field name to description object; a full body is returned as it is."""
    if isinstance(parsed, dict) and "fields" in parsed:
        return parsed
    if isinstance(parsed, list):
        if not parsed or not all(isinstance(n, str) and n for n in parsed):
            raise CompactError("A list of fields holds field names, for example [\"invoice_id\", \"total\"]")
        return {"name": "fields", "fields": [{"name": n, "type": "string"} for n in parsed]}
    if isinstance(parsed, dict) and parsed:
        return {"name": "fields", "fields": [_field(n, s) for n, s in parsed.items()]}
    raise CompactError("The schema is a JSON array of field names, a JSON object of fields with their types, or a full schema with \"fields\"")


def taxonomy(parsed: Any) -> dict[str, Any]:
    """A taxonomy body from a JSON array of label names or a JSON object of label name to description; a full body is returned as it is."""
    if isinstance(parsed, dict) and "labels" in parsed:
        return parsed
    if isinstance(parsed, list):
        names = parsed
        described = {n: "" for n in names if isinstance(n, str)}
        if len(described) != len(names):
            raise CompactError("A list of labels holds label names, for example [\"urgent\", \"not_urgent\"]")
    elif isinstance(parsed, dict) and parsed and all(isinstance(v, str) for v in parsed.values()):
        described = parsed
    else:
        raise CompactError("The labels are a JSON array of names, a JSON object of label name to description, or a full taxonomy with \"labels\"")
    if len(described) < 2:
        raise CompactError("Give at least 2 labels")
    if len(described) > _MAX_LABELS:
        raise CompactError(f"Give at most {_MAX_LABELS} labels")
    return {"name": "labels", "labels": [{"name": n, "description": d} for n, d in described.items()]}
