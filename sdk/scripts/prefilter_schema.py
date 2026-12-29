#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Prepare the Lakehouse Studio OpenAPI document for openapi-python-client.

Two repairs, both documented here and nowhere else. Neither changes a path, a parameter, a type or a component name.

1. Titles. FastAPI writes a `title` on every inline schema ("Tags", "Params", "Graph", "Config", ...). openapi-python-client turns
   each titled inline object into a model named after the title, so two unrelated `Params` objects collide and the generator drops
   the whole request model that holds them (SqlRequest, TaskIn, QueryCreate, ...) together with every endpoint that needs it. The
   cosmetic `title` strings of schemas are removed, and the generator names inline models after the model and property that own
   them, which never collide. A property that is itself called `title` is a mapping, not a string, and is kept.

2. Older saved schemas (--file) can have identical operation IDs on multi-method proxy paths. Normalize method order
   and suffixes so regeneration from those documents does not drop operations. Current servers register each method separately.

    python prefilter_schema.py openapi.json filtered.json
"""
import json
import sys
from typing import Any

_VERBATIM = {"default", "example", "examples", "enum", "const"}  # data, not schemas: never rewritten
_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


def strip_titles(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: (v if k in _VERBATIM else strip_titles(v)) for k, v in node.items() if not (k == "title" and isinstance(v, str))}
    if isinstance(node, list):
        return [strip_titles(v) for v in node]
    return node


def _own_operation_id(operation_id: str, method: str) -> str:
    if operation_id.endswith(f"_{method}"):
        return operation_id
    for other in _METHODS:
        if operation_id.endswith(f"_{other}"):
            return operation_id[: -len(other)] + method
    return operation_id


def fix_paths(paths: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for path in sorted(paths):
        item = paths[path]
        fixed = {k: v for k, v in item.items() if k not in _METHODS}
        for method in _METHODS:
            if method in item:
                op = dict(item[method])
                if isinstance(op.get("operationId"), str):
                    op["operationId"] = _own_operation_id(op["operationId"], method)
                fixed[method] = op
        out[path] = fixed
    return out


def prefilter(doc: dict[str, Any]) -> dict[str, Any]:
    """Every part except `info`, whose `title` is the document's own name and is required."""
    out = {k: (v if k == "info" else strip_titles(v)) for k, v in doc.items()}
    if "paths" in out:
        out["paths"] = fix_paths(out["paths"])
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8") as f:
        doc = json.load(f)
    with open(argv[2], "w", encoding="utf-8") as f:
        json.dump(prefilter(doc), f)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
