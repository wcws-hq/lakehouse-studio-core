# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Best-effort file pruning for `predicateHints` (SQL) and `jsonPredicateHints` (JSON tree), on partition values only.

A file is dropped only when a predicate is certainly false for its partition values. Anything that cannot be evaluated (a column that
is not a partition column, a null partition value, a value that does not parse, an unsupported expression) keeps the file, which the
protocol allows: clients always re-apply their predicates to the rows they read.
"""
import json
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

_SCHEMA_KINDS = {"byte": "int", "short": "int", "integer": "int", "long": "int", "float": "float", "double": "float", "boolean": "bool",
                 "string": "string", "date": "date", "timestamp": "timestamp", "timestamp_ntz": "timestamp"}
_JSON_KINDS = {"bool": "bool", "int": "int", "long": "int", "string": "string", "date": "date", "float": "float", "double": "float", "timestamp": "timestamp"}
# Hints are recipient input: how much of them is read.
MAX_DEPTH = 24
MAX_SQL_HINTS = 8
MAX_SQL_HINT_CHARS = 4096
MAX_JSON_CHARS = 32768
_COMPARE: dict[str, Callable[[Any, Any], bool]] = {
    "eq": lambda a, b: a == b, "neq": lambda a, b: a != b, "gt": lambda a, b: a > b, "gte": lambda a, b: a >= b,
    "lt": lambda a, b: a < b, "lte": lambda a, b: a <= b,
}
_FLIP = {"gt": "lt", "gte": "lte", "lt": "gt", "lte": "gte", "eq": "eq", "neq": "neq"}
_JSON_OPS = {"equal": "eq", "lessThan": "lt", "lessThanOrEqual": "lte", "greaterThan": "gt", "greaterThanOrEqual": "gte"}
_SQL_OPS: dict[type, str] = {exp.EQ: "eq", exp.NEQ: "neq", exp.GT: "gt", exp.GTE: "gte", exp.LT: "lt", exp.LTE: "lte"}


def column_kind(schema_type: Any) -> str | None:
    """The comparison kind of a Delta column type, None for types that cannot be a partition column (or decimals, handled below)."""
    if isinstance(schema_type, str):
        return "decimal" if schema_type.startswith("decimal") else _SCHEMA_KINDS.get(schema_type)
    return None


def _coerce(kind: str, raw: Any) -> Any:
    """`raw` as a comparable Python value of `kind`; ValueError when it does not parse."""
    try:
        if kind == "int":
            if isinstance(raw, float) and not raw.is_integer():
                raise ValueError("not an integer")
            return int(raw)
        if kind == "float":
            return float(raw)
        if kind == "decimal":
            return Decimal(str(raw))
        if kind == "bool":
            text = str(raw).strip().lower()
            if text not in ("true", "false"):
                raise ValueError("not a boolean")
            return text == "true"
        if kind == "string":
            return str(raw)
        if kind == "date":
            return date.fromisoformat(str(raw).strip()[:10])
        if kind == "timestamp":
            parsed = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (ArithmeticError, InvalidOperation, TypeError) as e:
        raise ValueError(str(e)) from e
    raise ValueError(f"unknown kind {kind}")


def _and(results: list[bool | None]) -> bool | None:
    return False if any(r is False for r in results) else None if any(r is None for r in results) else True


def _or(results: list[bool | None]) -> bool | None:
    return True if any(r is True for r in results) else None if any(r is None for r in results) else False


def _not(result: bool | None) -> bool | None:
    return None if result is None else not result


class _Partitions:
    """Partition values of one file with the column kinds of the table; lookups ignore case like the protocol's names do."""

    def __init__(self, values: dict[str, str | None], kinds: dict[str, str]):
        self.values = {k.lower(): v for k, v in values.items()}
        self.kinds = {k.lower(): v for k, v in kinds.items()}

    def knows(self, column: str) -> bool:
        return column.lower() in self.kinds

    def raw(self, column: str) -> Any:
        return self.values.get(column.lower())

    def compare(self, column: str, op: str, literal: Any, kind: str | None = None) -> bool | None:
        k = kind or self.kinds.get(column.lower())
        raw = self.raw(column)
        if k is None or raw is None or raw == "":
            return None
        try:
            return _COMPARE[op](_coerce(k, raw), _coerce(k, literal))
        except (ValueError, TypeError):
            return None

    def is_null(self, column: str) -> bool | None:
        if not self.knows(column):
            return None
        return self.raw(column) in (None, "")


# ---------- SQL predicateHints ----------

def _literal(node: exp.Expression) -> Any:
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal) and not node.this.is_string:
        return "-" + node.this.name
    if isinstance(node, exp.Literal):
        return node.name
    if isinstance(node, exp.Boolean):
        return "true" if node.this else "false"
    raise ValueError("not a literal")


def _sql(node: exp.Expression, p: _Partitions, depth: int = 0) -> bool | None:
    if depth > MAX_DEPTH:
        return None
    if isinstance(node, exp.Paren):
        return _sql(node.this, p, depth + 1)
    if isinstance(node, exp.And):
        return _and([_sql(node.left, p, depth + 1), _sql(node.right, p, depth + 1)])
    if isinstance(node, exp.Or):
        return _or([_sql(node.left, p, depth + 1), _sql(node.right, p, depth + 1)])
    if isinstance(node, exp.Not):
        return _not(_sql(node.this, p, depth + 1))
    if isinstance(node, exp.Is) and isinstance(node.this, exp.Column) and isinstance(node.expression, exp.Null):
        return p.is_null(node.this.name)
    op = _SQL_OPS.get(type(node))
    if op is not None:
        left, right = node.left, node.right
        if isinstance(right, exp.Column) and not isinstance(left, exp.Column):
            left, right, op = right, left, _FLIP[op]
        if isinstance(left, exp.Column) and p.knows(left.name):
            try:
                return p.compare(left.name, op, _literal(right))
            except ValueError:
                return None
    if isinstance(node, exp.In) and isinstance(node.this, exp.Column) and p.knows(node.this.name) and not node.args.get("query"):
        try:
            return _or([p.compare(node.this.name, "eq", _literal(v)) for v in node.expressions])
        except ValueError:
            return None
    if isinstance(node, exp.Between) and isinstance(node.this, exp.Column) and p.knows(node.this.name):
        try:
            return _and([p.compare(node.this.name, "gte", _literal(node.args["low"])), p.compare(node.this.name, "lte", _literal(node.args["high"]))])
        except ValueError:
            return None
    return None


def _parse_sql(hint: str) -> exp.Expression | None:
    if len(hint) > MAX_SQL_HINT_CHARS:
        return None
    try:
        return sqlglot.parse_one(hint, read="spark")
    except (SqlglotError, RecursionError):
        return None


# ---------- jsonPredicateHints ----------

def _json_value(node: dict[str, Any]) -> tuple[str, str, Any]:
    """(kind, 'column'|'literal', value or column name) of a leaf op."""
    kind = _JSON_KINDS.get(str(node.get("valueType")))
    if kind is None:
        raise ValueError("unknown valueType")
    if node.get("op") == "column":
        return kind, "column", str(node["name"])
    if node.get("op") == "literal":
        return kind, "literal", node["value"]
    raise ValueError("not a leaf")


def _json(node: Any, p: _Partitions, depth: int = 0) -> bool | None:
    if not isinstance(node, dict) or depth > MAX_DEPTH:
        return None
    op, children = node.get("op"), node.get("children") or []
    if not isinstance(children, list):
        return None
    if op == "and":
        return _and([_json(c, p, depth + 1) for c in children])
    if op == "or":
        return _or([_json(c, p, depth + 1) for c in children])
    if op == "not" and len(children) == 1:
        return _not(_json(children[0], p, depth + 1))
    if op == "isNull" and len(children) == 1 and isinstance(children[0], dict) and children[0].get("op") == "column":
        return p.is_null(str(children[0].get("name")))
    if op in _JSON_OPS and len(children) == 2 and all(isinstance(c, dict) for c in children):
        try:
            a, b = _json_value(children[0]), _json_value(children[1])
        except (ValueError, KeyError):
            return None
        compare = _JSON_OPS[op]
        if a[1] == "column" and b[1] == "literal" and p.knows(a[2]):
            return p.compare(a[2], compare, b[2], a[0])
        if b[1] == "column" and a[1] == "literal" and p.knows(b[2]):
            return p.compare(b[2], _FLIP[compare], a[2], b[0])
    return None


def prune(files: list[Any], column_kinds: dict[str, str], sql_hints: list[str] | None, json_hint: str | dict | None) -> list[Any]:
    """The files whose partition values do not contradict a predicate. `files` need a `partition_values` dict. The hints come from the
    recipient, so they are bounded: too many, too long or too deeply nested ones are ignored (pruning is optional; every file is kept)."""
    if not column_kinds or not (sql_hints or json_hint):
        return files
    hints = sql_hints[:MAX_SQL_HINTS] if isinstance(sql_hints, list) else []
    parsed = [t for t in (_parse_sql(h) for h in hints if isinstance(h, str)) if t is not None]
    tree: dict[str, Any] | None = None
    if json_hint:
        try:
            if isinstance(json_hint, str):
                tree = json.loads(json_hint) if len(json_hint) <= MAX_JSON_CHARS else None
            else:
                tree = json_hint
        except (ValueError, RecursionError):
            tree = None
        if not isinstance(tree, dict):
            tree = None
    if not parsed and tree is None:
        return files
    kept = []
    for f in files:
        p = _Partitions(f.partition_values, column_kinds)
        try:
            verdicts = [_sql(t, p) for t in parsed] + ([_json(tree, p)] if tree is not None else [])
        except RecursionError:
            verdicts = [None]
        if all(v is not False for v in verdicts):
            kept.append(f)
    return kept
