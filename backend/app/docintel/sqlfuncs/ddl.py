# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The DDL type strings of `ai_query` (`returnType`, and `responseFormat` in its DDL style): `INT`, `ARRAY<STRING>`, `STRUCT<title: STRING, tags: ARRAY<STRING>>`, `a INT, b STRING`.

`parse` reads a type, `json_schema` renders it as the JSON Schema a chat model is asked to follow, `coerce` checks a decoded answer against it and `render` writes the checked
value as the text `ai_query` returns (a scalar as its text, a struct, array or map as compact JSON). Pure functions: standard library only.
"""
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

_TOKEN = re.compile(r"\s*(?:(`[^`]+`)|([A-Za-z_][\w$]*)|(\d+)|([<>(),:]))")
_SCALARS = {
    "string": "string", "varchar": "string", "char": "string", "text": "string",
    "int": "integer", "integer": "integer", "bigint": "integer", "long": "integer", "smallint": "integer", "short": "integer", "tinyint": "integer", "byte": "integer",
    "float": "number", "double": "number", "real": "number", "decimal": "number", "numeric": "number", "dec": "number",
    "boolean": "boolean", "bool": "boolean", "date": "date", "timestamp": "timestamp", "timestamp_ntz": "timestamp", "timestamp_ltz": "timestamp",
}
MAX_DEPTH = 12


class DdlError(ValueError):
    """The type text is not a type this module reads; the message says where."""


@dataclass(frozen=True)
class Type:
    kind: str  # string integer number boolean date timestamp array struct map
    item: "Type | None" = None  # array element, map value
    fields: tuple[tuple[str, "Type"], ...] = ()  # struct


class _Reader:
    def __init__(self, text: str) -> None:
        self.text = text
        self.tokens: list[str] = []
        pos = 0
        while pos < len(text):
            m = _TOKEN.match(text, pos)
            if m is None:
                if text[pos:].strip():
                    raise DdlError(f"Cannot read the type at '{text[pos:pos + 12].strip()}'")
                break
            self.tokens.append(m.group(1)[1:-1] if m.group(1) else (m.group(2) or m.group(3) or m.group(4)))
            pos = m.end()
        self.i = 0

    def peek(self) -> str | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def take(self, want: str | None = None) -> str:
        tok = self.peek()
        if tok is None or (want is not None and tok.lower() != want):
            raise DdlError(f"Expected '{want}' but found {repr(tok) if tok else 'the end of the type'}" if want else "The type ends too early")
        self.i += 1
        return tok

    def fields(self, depth: int) -> tuple[tuple[str, Type], ...]:
        out: list[tuple[str, Type]] = []
        while True:
            name = self.take()
            if self.peek() == ":":
                self.take(":")
            out.append((name, self.type(depth + 1)))
            if self.peek() == ",":
                self.take(",")
                continue
            break
        names = [n.lower() for n, _ in out]
        if len(set(names)) != len(names):
            raise DdlError("A struct cannot have two fields of the same name")
        return tuple(out)

    def type(self, depth: int) -> Type:
        if depth > MAX_DEPTH:
            raise DdlError(f"The type nests more than {MAX_DEPTH} levels")
        name = self.take().lower()
        if name == "array":
            self.take("<")
            item = self.type(depth + 1)
            self.take(">")
            return Type("array", item)
        if name == "map":
            self.take("<")
            key = self.type(depth + 1)
            self.take(",")
            value = self.type(depth + 1)
            self.take(">")
            if key.kind != "string":
                raise DdlError("A MAP needs STRING keys (a JSON object has no other)")
            return Type("map", value)
        if name == "struct":
            self.take("<")
            fields = self.fields(depth)
            self.take(">")
            return Type("struct", fields=fields)
        kind = _SCALARS.get(name)
        if kind is None:
            raise DdlError(f"The type '{name}' is not supported. Use STRING, INT, BIGINT, DOUBLE, DECIMAL, BOOLEAN, DATE, TIMESTAMP, ARRAY<...>, MAP<STRING, ...> or STRUCT<...>")
        if self.peek() == "(":  # VARCHAR(20), DECIMAL(10, 2)
            self.take("(")
            while self.peek() != ")":
                self.take()
            self.take(")")
        return Type(kind)


def parse(text: str) -> Type:
    """The type of a DDL string. A list of fields (`a INT, b STRING`) is a struct."""
    if not text or not text.strip():
        raise DdlError("The type is empty")
    reader = _Reader(text.strip())
    first = reader.peek()
    if first and first.lower() not in _SCALARS and first.lower() not in ("array", "map", "struct") and len(reader.tokens) > 1:
        t = Type("struct", fields=reader.fields(0))
    else:
        t = reader.type(0)
    if reader.peek() is not None:
        raise DdlError(f"Unexpected '{reader.peek()}' after the type")
    return t


def json_schema(t: Type) -> dict[str, Any]:
    if t.kind == "struct":
        return {"type": "object", "properties": {n: json_schema(ft) for n, ft in t.fields}, "required": [n for n, _ in t.fields], "additionalProperties": False}
    if t.kind == "array":
        return {"type": "array", "items": json_schema(t.item)}  # type: ignore[arg-type]
    if t.kind == "map":
        return {"type": "object", "additionalProperties": json_schema(t.item)}  # type: ignore[arg-type]
    if t.kind == "date":
        return {"type": "string", "format": "date"}
    if t.kind == "timestamp":
        return {"type": "string", "format": "date-time"}
    return {"type": t.kind}


def coerce(value: Any, t: Type, path: str = "$") -> Any:
    """`value` (decoded JSON) as the type, or ValueError that names the place. A null stays null (an answer may leave a field empty)."""
    if value is None:
        return None
    k = t.kind
    if k == "struct":
        if not isinstance(value, dict):
            raise ValueError(f"{path} should be an object")
        known = {n.lower(): n for n, _ in t.fields}
        extra = [key for key in value if str(key).lower() not in known]
        if extra:
            raise ValueError(f"{path} has the unexpected field '{extra[0]}'")
        got = {str(key).lower(): v for key, v in value.items()}
        return {n: coerce(got.get(n.lower()), ft, f"{path}.{n}") for n, ft in t.fields}
    if k == "array":
        if not isinstance(value, list):
            raise ValueError(f"{path} should be an array")
        return [coerce(v, t.item, f"{path}[{i}]") for i, v in enumerate(value)]  # type: ignore[arg-type]
    if k == "map":
        if not isinstance(value, dict):
            raise ValueError(f"{path} should be an object")
        return {str(key): coerce(v, t.item, f"{path}.{key}") for key, v in value.items()}  # type: ignore[arg-type]
    if k == "string":
        if not isinstance(value, str):
            raise ValueError(f"{path} should be text")
        return value
    if k == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return value.strip().lower() == "true"
        raise ValueError(f"{path} should be true or false")
    if k == "integer":
        if isinstance(value, bool):
            raise ValueError(f"{path} should be a whole number")
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value == int(value):
            return int(value)
        if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
            return int(value)
        raise ValueError(f"{path} should be a whole number")
    if k == "number":
        if isinstance(value, bool):
            raise ValueError(f"{path} should be a number")
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                pass
        raise ValueError(f"{path} should be a number")
    if k in ("date", "timestamp"):
        if not isinstance(value, str):
            raise ValueError(f"{path} should be a {k} as text")
        try:
            (date if k == "date" else datetime).fromisoformat(value.strip().replace("Z", "+00:00") if k == "timestamp" else value.strip())
        except ValueError as e:
            raise ValueError(f"{path} is not an ISO {k}") from e
        return value.strip()
    raise ValueError(f"{path} has an unknown type")


def render(value: Any, t: Type) -> str | None:
    """The text `ai_query` returns for a checked value."""
    if value is None:
        return None
    if t.kind in ("struct", "array", "map"):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if t.kind == "boolean":
        return "true" if value else "false"
    return str(value)
