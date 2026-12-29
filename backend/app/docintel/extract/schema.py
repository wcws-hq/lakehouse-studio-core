# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What an extraction schema means: semantic checks, JSON Schema renderings, and turning raw text into typed values.

`check` validates an authored schema beyond the data model. `to_json_schema` renders the shape of the NORMALIZED output as standard JSON Schema
(draft 2020-12) for people and other tools. `llm_output_schema` is the much plainer shape a model is asked to return: every value as the document
writes it, wrapped with its quote and a confidence, strict-mode compatible (every property required, no extra properties, no `pattern` or `format`).
`normalize` reads a raw value into its type (numbers in any separator style, dates in seven languages, currencies, yes/no words, enum labels) and
`validate_value` checks the typed value against the field's own rules afterwards, so a model is never trusted with formats or limits.

Arrays of simple values (`item_type`) apply `pattern`, `enum`, `minimum`, `maximum`, `min_length` and `max_length` to each element.
`pattern` is matched anywhere in the value (JSON Schema semantics: anchor it with ^ and $) using the `regex` module under a time limit.
"""
from functools import lru_cache
from typing import Any

import regex

from app.docintel.errors import DocIntelError
from app.docintel.extract import values as V
from app.docintel.models import ExtractionSchema, FieldSpec, RuleSpec

SCALARS: tuple[str, ...] = ("string", "number", "integer", "boolean", "date", "enum", "currency")
MAX_DEPTH = 3
MAX_FIELDS = 200
REGEX_TIMEOUT = 0.5  # seconds a user pattern may run over one document or value
PROBE_BUDGET = 0.05  # seconds a pattern may take on each backtracking probe when a schema is checked
_PROBE_LENGTH = 40
_FLAGS = {"i": regex.IGNORECASE, "m": regex.MULTILINE, "s": regex.DOTALL}
_MAX_PROBLEMS = 20


# ====================================================================== safe regular expressions

@lru_cache(maxsize=512)
def compile_pattern(pattern: str, flags: str = "") -> "regex.Pattern[str]":
    """A user pattern (Python syntax) with the flags `i`, `m`, `s`. Raises `regex.error` or `ValueError` for a bad pattern or flag."""
    bits = 0
    for ch in flags:
        if ch not in _FLAGS:
            raise ValueError(f"unknown flag '{ch}'")
        bits |= _FLAGS[ch]
    return regex.compile(pattern, bits | regex.VERSION0)


_GROUP_OPEN = regex.compile(r"\?(?:#[^)]*\)|[aiLmsux-]+\)|P?<(?![=!])[^>]*>|<[=!]|[:=!>|]|[aiLmsux-]+:)")
_QUANTIFIER = regex.compile(r"\{(\d*)(,(\d*))?\}")
_ZERO_WIDTH = "bBAZ"


def _nested_repeat(pattern: str) -> bool:
    """True for a repeated group whose body is made only of optional or repeated parts with at least one unbounded repeat: `(a+)+`, `(a*)*`, `(\\w+\\s?)*`.
    Those backtrack exponentially in most engines (the `regex` module copes, but the same pattern is exported in the JSON Schema and run elsewhere). A group
    with a mandatory part such as `(\\d+\\.)+`, or with alternatives, is left to the probe."""
    n, i = len(pattern), 0
    stack: list[list[dict[str, Any]]] = []
    alts: list[bool] = []
    cur: list[dict[str, Any]] = []

    def quantifier(at: int) -> tuple[int, bool, int]:
        """(minimum, unbounded, next index) of the quantifier at `at`, or (1, False, at) when there is none."""
        lo, unbounded, end = 1, False, at
        if at < n and pattern[at] in "*+?":
            lo, unbounded, end = (1 if pattern[at] == "+" else 0), pattern[at] != "?", at + 1
        elif at < n and pattern[at] == "{":
            m = _QUANTIFIER.match(pattern, at)
            if m and (m.group(1) or m.group(3)):
                lo, unbounded, end = int(m.group(1) or 0), bool(m.group(2)) and m.group(3) == "", m.end()
        if end > at and end < n and pattern[end] in "?+":  # lazy or possessive suffix
            end += 1
        return lo, unbounded, end

    while i < n:
        c = pattern[i]
        if c == "(":
            m = _GROUP_OPEN.match(pattern, i + 1) if pattern.startswith("?", i + 1) else None
            if pattern.startswith("?", i + 1) and not m:
                return False  # a construct this scan does not model (conditionals, recursion): leave it to the probe
            if m and m.group(0).endswith(")"):  # inline flags or a comment: no group, no atom
                i = m.end()
                continue
            stack.append(cur)
            alts.append(False)
            cur = []
            i = m.end() if m else i + 1
            continue
        if c == ")":
            if not stack:
                return False
            body, had_alt, cur = cur, alts.pop(), stack.pop()
            lo, unbounded, i = quantifier(i + 1)
            inner = any(a["unbounded"] or a["inner"] for a in body)
            flexible = not had_alt and bool(body) and all(a["min"] == 0 or a["unbounded"] for a in body)
            if unbounded and inner and flexible:
                return True
            cur.append({"min": lo * (1 if any(a["min"] for a in body) else 0), "unbounded": unbounded, "inner": inner})
            continue
        if c == "|":
            if alts:
                alts[-1] = True
            i += 1
            continue
        if c == "\\":
            zero = i + 1 < n and pattern[i + 1] in _ZERO_WIDTH
            i += 2
            if zero:
                continue
        elif c == "[":
            j = i + 1
            if j < n and pattern[j] == "^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 2 if pattern[j] == "\\" else 1
            i = j + 1
        elif c in "^$":
            i += 1
            continue
        else:
            i += 1
        lo, unbounded, i = quantifier(i)
        cur.append({"min": lo, "unbounded": unbounded, "inner": False})
    return False


def redos_suspect(pattern: str, flags: str = "") -> bool:
    """True when the pattern is likely to backtrack catastrophically: a repeat inside a repeat (`_nested_repeat`), or a timeout on a handful of 40 character
    probes (letters, digits, spaces and the literals the pattern itself uses, each followed by a character that forces failure), each allowed 50 ms."""
    compiled = compile_pattern(pattern, flags)
    if _nested_repeat(pattern):
        return True
    literals = sorted({c for c in pattern if c.isalnum() and c.isascii()})[:6]
    probes = [c * _PROBE_LENGTH + "\x00" for c in ("a", "A", "1", " ", "-", ".", "_", "x", *literals)]
    probes += ["ab" * (_PROBE_LENGTH // 2) + "\x00", "a1 " * (_PROBE_LENGTH // 3) + "\x00", "a." * (_PROBE_LENGTH // 2) + "\x00"]
    for probe in probes:
        for attempt in (0, 1):  # a slow moment on a busy machine must not condemn a harmless pattern: only a repeated timeout counts
            try:
                compiled.search(probe, timeout=PROBE_BUDGET)
                break
            except TimeoutError:
                if attempt == 1:
                    return True
    return False


# ====================================================================== field helpers

def field_specs(schema: ExtractionSchema) -> dict[str, FieldSpec]:
    return {f.name: f for f in schema.fields}


def is_object_array(spec: FieldSpec) -> bool:
    return spec.type == "array" and bool(spec.fields)


def item_spec(spec: FieldSpec) -> FieldSpec:
    """The spec of one element of an array of simple values: the same field with the element type and without the list."""
    return spec.model_copy(update={"type": spec.item_type or "string", "item_type": None, "fields": [], "rules": [], "required": False})


def effective_type(spec: FieldSpec) -> str:
    """The type constraints apply to: the element type for an array of simple values, else the type itself."""
    return (spec.item_type or "string") if spec.type == "array" and not spec.fields else spec.type


def _fmt(x: float) -> str:
    return f"{x:g}"


# ====================================================================== check

def _count(fields: list[FieldSpec]) -> int:
    return sum(1 + _count(f.fields) for f in fields)


def check(schema: ExtractionSchema) -> ExtractionSchema:
    """Semantic validation of a schema the data model already accepted. Raises `schema_invalid` naming every problem with its field path
    (for example `fields.line_items.fields.quantity`); returns the schema unchanged when it is sound."""
    problems: list[tuple[str, str]] = []
    total = _count(schema.fields)
    if total > MAX_FIELDS:
        problems.append(("fields", f"a schema may have at most {MAX_FIELDS} fields, this one has {total}"))
    _check_fields(schema.fields, "fields", 1, "top", problems)
    if problems:
        shown = problems[:_MAX_PROBLEMS]
        raise DocIntelError("schema_invalid", "; ".join(f"{p}: {m}" for p, m in shown), details={"errors": [{"path": p, "message": m} for p, m in shown]})
    return schema


def _check_fields(fields: list[FieldSpec], path: str, depth: int, container: str, problems: list[tuple[str, str]]) -> None:
    seen: set[str] = set()
    for f in fields:
        p = f"{path}.{f.name}"
        if f.name in seen:
            problems.append((p, "the field name is used twice at this level"))
        seen.add(f.name)
        if depth > MAX_DEPTH:
            problems.append((p, f"fields may be nested at most {MAX_DEPTH} levels deep"))
            continue
        _check_field(f, p, depth, container, problems)


def _check_field(f: FieldSpec, p: str, depth: int, container: str, problems: list[tuple[str, str]]) -> None:
    bad = lambda where, msg: problems.append((f"{p}.{where}" if where else p, msg))  # noqa: E731
    structure_ok = True
    if f.type in SCALARS:
        if f.fields:
            bad("fields", f"a {f.type} field cannot have nested fields")
            structure_ok = False
        if f.item_type:
            bad("item_type", f"a {f.type} field cannot have an item type")
            structure_ok = False
    elif f.type == "array":
        if f.item_type and f.fields:
            bad("", 'an array field takes either "item_type" (a list of simple values) or "fields" (a list of objects), not both')
            structure_ok = False
        elif not f.item_type and not f.fields:
            bad("", 'an array field needs "item_type" (a list of simple values) or "fields" (a list of objects)')
            structure_ok = False
        elif f.item_type in ("array", "object"):
            bad("item_type", 'the item type must be a simple type; use "fields" for a list of objects')
            structure_ok = False
    elif f.type == "object":
        if not f.fields:
            bad("fields", "an object field needs at least one nested field")
            structure_ok = False
        if f.item_type:
            bad("item_type", "an object field cannot have an item type")
            structure_ok = False
    eff = effective_type(f) if structure_ok else f.type

    if eff == "enum" and not f.enum:
        bad("enum", 'an enum field needs a non-empty list of allowed values in "enum"')
    elif f.enum is not None:
        if eff not in ("enum", "string"):
            bad("enum", f"allowed values only apply to enum and string fields, not {eff}")
        else:
            keys = [V.fold(x) for x in f.enum]
            if any(not k for k in keys):
                bad("enum", "allowed values cannot be empty")
            elif len(set(keys)) != len(keys):
                bad("enum", "allowed values must be different once case, accents and spacing are ignored")
    if f.pattern is not None:
        if eff != "string":
            bad("pattern", f"a pattern only applies to string fields, not {eff}")
        else:
            _check_regex(f.pattern, "", f"{p}.pattern", problems)
    if f.minimum is not None or f.maximum is not None:
        if eff not in ("number", "integer", "currency"):
            bad("minimum" if f.minimum is not None else "maximum", f"minimum and maximum only apply to number, integer and currency fields, not {eff}")
        elif f.minimum is not None and f.maximum is not None and f.minimum > f.maximum:
            bad("minimum", f'"minimum" ({_fmt(f.minimum)}) is greater than "maximum" ({_fmt(f.maximum)})')
    for name in ("min_length", "max_length"):
        n = getattr(f, name)
        if n is None:
            continue
        if eff != "string":
            bad(name, f"{name} only applies to string fields, not {eff}")
        elif n < 0:
            bad(name, f"{name} cannot be negative")
    if f.min_length is not None and f.max_length is not None and eff == "string" and f.min_length > f.max_length:
        bad("min_length", f'"min_length" ({f.min_length}) is greater than "max_length" ({f.max_length})')
    if f.date_order != "auto" and eff != "date":
        bad("date_order", f"date_order only applies to date fields, not {eff}")
    if f.currency is not None:
        if eff != "currency":
            bad("currency", f"a default currency only applies to currency fields, not {eff}")
        elif f.currency.upper() not in V.CURRENCY_CODES:
            bad("currency", f"'{f.currency}' is not an ISO 4217 currency code such as EUR or USD")

    if f.rules and container == "row":
        bad("rules", 'rules on a column of a list of objects are not used; put a "table_column" rule on the list field instead')
    else:
        for i, rule in enumerate(f.rules):
            _check_rule(f, rule, f"{p}.rules[{i}]", problems)
    if f.fields and structure_ok:
        _check_fields(f.fields, f"{p}.fields", depth + 1, "row" if f.type == "array" else "object", problems)


def _check_regex(pattern: str, flags: str, path: str, problems: list[tuple[str, str]]) -> "regex.Pattern[str] | None":
    try:
        compiled = compile_pattern(pattern, flags)
    except (regex.error, ValueError, OverflowError, RecursionError) as e:
        problems.append((path, f"the regular expression does not compile: {e}"))
        return None
    if redos_suspect(pattern, flags):
        problems.append((path, "the regular expression is too slow: it backtracks catastrophically on short input (avoid repeats inside repeats such as (a+)+)"))
        return None
    return compiled


_RULE_KINDS_FOR = {
    "scalar": ("regex", "anchor", "key_value", "table_cell"),
    "scalar_list": ("regex",),
    "object_list": ("table_column",),
}


def _check_rule(f: FieldSpec, r: RuleSpec, p: str, problems: list[tuple[str, str]]) -> None:
    def bad(where: str, msg: str) -> None:
        problems.append((f"{p}.{where}" if where else p, msg))

    if f.type == "object":
        bad("", "an object field takes no rules of its own; put the rules on its nested fields")
        return
    shape = "object_list" if is_object_array(f) else "scalar_list" if f.type == "array" else "scalar"
    if r.kind not in _RULE_KINDS_FOR[shape]:
        what = {"object_list": "a list of objects takes only table_column rules", "scalar_list": "a list of simple values takes only regex rules (every match is one element)",
                "scalar": "a simple field takes regex, anchor, key_value and table_cell rules"}[shape]
        bad("kind", f"a {r.kind} rule does not fit this field: {what}")
        return
    if r.page is not None and r.page < 1:
        bad("page", "pages start at 1")
    if isinstance(r.occurrence, int) and r.occurrence < 1:
        bad("occurrence", 'occurrence starts at 1 (or use "last")')
    if r.kind == "regex":
        if not r.pattern:
            bad("", 'a regex rule needs a "pattern"')
            return
        extra = sorted(set(r.flags) - set(_FLAGS))
        if extra:
            bad("flags", f"flags may only contain i, m and s, not {''.join(extra)}")
            return
        compiled = _check_regex(r.pattern, r.flags, f"{p}.pattern", problems)
        if compiled is not None and r.group is not None:
            if isinstance(r.group, int) and not 0 <= r.group <= compiled.groups:
                bad("group", f"the pattern has {compiled.groups} group{'' if compiled.groups == 1 else 's'}, there is no group {r.group}")
            elif isinstance(r.group, str) and r.group not in compiled.groupindex:
                bad("group", f"the pattern has no group named '{r.group}'")
    elif r.kind in ("anchor", "key_value"):
        if not r.labels or any(not x.strip() for x in r.labels):
            bad("labels", f'an {r.kind} rule needs "labels", a list of the texts that label the value')
    elif r.kind == "table_cell":
        if not (r.row_label and r.row_label.strip()) or not (r.column and r.column.strip()):
            bad("", 'a table_cell rule needs both "row_label" and "column"')
    elif r.kind == "table_column":
        names = {c.name for c in f.fields}
        if not r.columns:
            bad("columns", 'a table_column rule needs "columns", the table header text for each field of the list')
            return
        for key, headers in r.columns.items():
            texts = [headers] if isinstance(headers, str) else list(headers)
            if key not in names:
                bad(f"columns.{key}", f"'{key}' is not a field of this list (fields: {', '.join(sorted(names))})")
            elif not texts or any(not t.strip() for t in texts):
                bad(f"columns.{key}", "a column needs at least one header text")


# ====================================================================== JSON Schema of the normalized output

def _nullable(s: dict[str, Any]) -> dict[str, Any]:
    out = dict(s)
    t = out.get("type")
    if t is not None and "null" not in (t if isinstance(t, list) else [t]):
        out["type"] = [*(t if isinstance(t, list) else [t]), "null"]
    if "enum" in out and None not in out["enum"]:
        out["enum"] = [*out["enum"], None]
    return out


def _scalar_schema(f: FieldSpec) -> dict[str, Any]:
    t = f.type
    s: dict[str, Any]
    if t == "string":
        s = {"type": "string"}
        if f.enum:
            s["enum"] = list(f.enum)
        if f.pattern:
            s["pattern"] = f.pattern
        if f.min_length is not None:
            s["minLength"] = f.min_length
        if f.max_length is not None:
            s["maxLength"] = f.max_length
    elif t == "enum":
        s = {"type": "string", "enum": list(f.enum or [])}
    elif t in ("number", "integer"):
        s = {"type": t}
        if f.minimum is not None:
            s["minimum"] = f.minimum
        if f.maximum is not None:
            s["maximum"] = f.maximum
    elif t == "boolean":
        s = {"type": "boolean"}
    elif t == "date":
        s = {"type": "string", "format": "date"}
    else:  # currency
        amount: dict[str, Any] = {"type": "number"}
        if f.minimum is not None:
            amount["minimum"] = f.minimum
        if f.maximum is not None:
            amount["maximum"] = f.maximum
        s = {"type": "object", "properties": {"amount": amount, "currency": {"type": ["string", "null"], "pattern": "^[A-Z]{3}$"}},
             "required": ["amount", "currency"], "additionalProperties": False}
    return s


def _object_schema(fields: list[FieldSpec], strict: bool = True) -> dict[str, Any]:
    props = {f.name: _field_schema(f, nullable=not f.required) for f in fields}
    out: dict[str, Any] = {"type": "object", "properties": props, "additionalProperties": not strict}
    required = [f.name for f in fields if f.required]
    if required:
        out["required"] = required
    return out


def _field_schema(f: FieldSpec, nullable: bool) -> dict[str, Any]:
    if f.type == "array":
        s: dict[str, Any] = {"type": "array", "items": _object_schema(f.fields) if f.fields else _scalar_schema(item_spec(f))}
    elif f.type == "object":
        s = _object_schema(f.fields)
    else:
        s = _scalar_schema(f)
    if f.description:
        s["description"] = f.description
    if f.examples:
        s["examples"] = list(f.examples)
    return _nullable(s) if nullable else s


def to_json_schema(schema: ExtractionSchema) -> dict[str, Any]:
    """The normalized output of an extraction as a JSON Schema (draft 2020-12): `values` of a result validates against it. Dates are strings with
    format `date`, a currency is `{amount, currency}`, optional fields may be null, and extra properties are refused when the schema is strict.
    `pattern` keeps the author's Python syntax, which matches ECMA 262 for everything but the most exotic constructs."""
    out = _object_schema(schema.fields, schema.strict)
    out = {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": schema.name, **({"description": schema.description} if schema.description else {}), **out}
    return out


# ====================================================================== JSON Schema of what the model returns

_QUOTE = {"type": ["string", "null"]}
_CONFIDENCE = {"type": "number"}


def _strict_object(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


def _model_value(f: FieldSpec, nullable: bool = True) -> dict[str, Any]:
    t = f.type
    if t == "array":
        items = _strict_object({c.name: _model_value(c) for c in f.fields}) if f.fields else _model_value(item_spec(f), nullable=False)
        s: dict[str, Any] = {"type": "array", "items": items}
    elif t == "object":
        s = _strict_object({c.name: _model_value(c) for c in f.fields})
    elif t in ("number", "integer", "boolean"):
        s = {"type": t}
    elif t == "enum" or (t == "string" and f.enum):
        s = {"type": "string", "enum": list(f.enum or [])}
    else:  # string, date and currency are returned as text exactly as the document writes them
        s = {"type": "string"}
    return _nullable(s) if nullable else s


def llm_output_schema(schema: ExtractionSchema, fields: list[str]) -> dict[str, Any]:
    """The JSON Schema of the model's answer for the named top-level fields, shaped for constrained decoding (strict mode): an object with one property
    per field. Simple and object fields return `{value, quote, confidence}`; lists return `{items: [{values, quote, confidence}]}`, where `values` maps
    each nested field (or the single key `value` for a list of simple values) to its text. Validation, limits and typing happen afterwards."""
    specs = field_specs(schema)
    props: dict[str, Any] = {}
    for name in fields:
        f = specs.get(name)
        if f is None:
            raise DocIntelError("invalid_input", f"The schema has no field named '{name}'")
        if f.type == "array":
            columns = {c.name: _model_value(c) for c in f.fields} if f.fields else {"value": _model_value(item_spec(f))}
            row = _strict_object({"values": _strict_object(columns), "quote": _QUOTE, "confidence": _CONFIDENCE})
            props[name] = _strict_object({"items": {"type": "array", "items": row}})
        else:
            props[name] = _strict_object({"value": _model_value(f), "quote": _QUOTE, "confidence": _CONFIDENCE})
    return _strict_object(props)


# ====================================================================== normalization

def _num_text(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else repr(x)


def _text(raw: Any) -> str | None:
    """The text of a scalar the model or a rule handed over (None when it is not a scalar)."""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, bool):
        return "true" if raw else "false"
    if isinstance(raw, (int, float)):
        return _num_text(raw)
    if hasattr(raw, "isoformat"):
        return raw.isoformat()
    return None


def _lookup(row: dict[str, Any], f: FieldSpec) -> Any:
    """The value of nested field `f` in `row`, matching the key ignoring case, spacing, underscores and the field's aliases."""
    if f.name in row:
        return row[f.name]
    wanted = {V._enum_key(x) for x in (f.name, *f.aliases)}
    for k, v in row.items():
        if V._enum_key(str(k)) in wanted:
            return v
    return None


def _as_row(raw: Any, fields: list[FieldSpec]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    inner = raw.get("values")
    if isinstance(inner, dict) and not any(f.name == "values" for f in fields):
        return inner
    return raw


def _normalize_row(fields: list[FieldSpec], row: dict[str, Any], lang: str | None, prefix: str) -> tuple[dict[str, Any], list[str]]:
    out: dict[str, Any] = {}
    errors: list[str] = []
    for f in fields:
        value, errs = _normalize(f, _lookup(row, f), lang)
        out[f.name] = value
        errors.extend(f"{prefix}{f.name}: {e}" for e in errs)
    return out, errors


def _normalize(spec: FieldSpec, raw: Any, lang: str | None) -> tuple[Any, list[str]]:
    if raw is None:
        return None, []
    t = spec.type
    if t == "array":
        return _normalize_array(spec, raw, lang)
    if t == "object":
        row = _as_row(raw, spec.fields)
        if row is None:
            return None, [f"expected an object, got '{V.truncate(str(raw))}'"]
        values, errors = _normalize_row(spec.fields, row, lang, "")
        return (values if any(v is not None for v in values.values()) else None), errors
    if isinstance(raw, dict) and t != "currency":
        raw = raw.get("value", raw.get("amount")) if len(raw) <= 3 else None
        if raw is None:
            return None, ["expected a single value"]
    text = _text(raw) if t != "currency" else raw
    if isinstance(text, str) and V.is_absent(text):
        return None, []
    if t == "string":
        return _normalize_string(spec, raw)
    if t in ("number", "integer"):
        return _normalize_number(spec, raw, lang)
    if t == "boolean":
        return _normalize_bool(raw)
    if t == "date":
        return _normalize_date(spec, raw)
    if t == "enum":
        return _normalize_enum(spec, raw)
    return _normalize_currency(spec, raw, lang)


def _normalize_string(spec: FieldSpec, raw: Any) -> tuple[Any, list[str]]:
    text = _text(raw)
    if text is None:
        return None, [f"expected text, got '{V.truncate(str(raw))}'"]
    cleaned = V.clean_text(text)
    if not cleaned:
        return None, []
    if spec.enum:
        cleaned = V.match_enum(cleaned, spec.enum) or cleaned
    return cleaned, []


def _normalize_number(spec: FieldSpec, raw: Any, lang: str | None) -> tuple[Any, list[str]]:
    value: float | None
    if isinstance(raw, bool):
        return None, [f"not a number: '{raw}'"]
    if isinstance(raw, (int, float)):
        value, problem = (float(raw), None) if raw == raw and abs(raw) != float("inf") else (None, "not a finite number")
    elif isinstance(raw, str):
        value, problem = V.parse_number(raw, lang)
    else:
        text = _text(raw)
        value, problem = V.parse_number(text, lang) if text else (None, f"not a number: '{V.truncate(str(raw))}'")
    if value is None:
        return None, [problem or "not a number"]
    value = round(value, 10)
    if spec.type == "integer":
        if abs(value - round(value)) > 1e-9:
            return None, [f"not a whole number: '{V.truncate(str(raw))}'"]
        return int(round(value)), []
    return value, []


def _normalize_bool(raw: Any) -> tuple[Any, list[str]]:
    if isinstance(raw, bool):
        return raw, []
    text = _text(raw)
    parsed = V.parse_bool(text) if text is not None else None
    if parsed is None:
        return None, [f"not a yes or no value: '{V.truncate(str(raw))}'"]
    return parsed, []


def _normalize_date(spec: FieldSpec, raw: Any) -> tuple[Any, list[str]]:
    text = _text(raw)
    if text is None:
        return None, [f"not a date: '{V.truncate(str(raw))}'"]
    iso, messages = V.parse_date(text, spec.date_order)
    if iso is None and not messages:
        messages = [f"not a valid date: '{V.truncate(text)}'"]
    return iso, messages


def _normalize_enum(spec: FieldSpec, raw: Any) -> tuple[Any, list[str]]:
    text = _text(raw)
    choices = spec.enum or []
    found = V.match_enum(text, choices) if text is not None else None
    if found is None:
        return None, [f"not one of the allowed values ({', '.join(choices)}): '{V.truncate(str(raw))}'"]
    return found, []


def _normalize_currency(spec: FieldSpec, raw: Any, lang: str | None) -> tuple[Any, list[str]]:
    default = spec.currency.upper() if spec.currency else None
    if isinstance(raw, dict):
        amount_raw = raw.get("amount", raw.get("value"))
        if amount_raw is None:
            return None, ["a currency value needs an amount"]
        if isinstance(amount_raw, (int, float)) and not isinstance(amount_raw, bool):
            amount, problem = float(amount_raw), None
            code = None
        else:
            amount, code, problem = V.parse_amount(str(amount_raw), default, lang)
        if amount is None:
            return None, [problem or "no amount found"]
        cur_raw = raw.get("currency")
        errors: list[str] = []
        if isinstance(cur_raw, str) and cur_raw.strip():
            resolved = V.detect_currency(cur_raw.strip(), default)
            if resolved is None:
                errors.append(f"unknown currency '{V.truncate(cur_raw)}'")
            code = resolved or code
        return {"amount": round(amount, 10), "currency": code or default}, errors
    if isinstance(raw, bool):
        return None, [f"no amount found in '{raw}'"]
    if isinstance(raw, (int, float)):
        return {"amount": round(float(raw), 10), "currency": default}, []
    text = _text(raw)
    if text is None:
        return None, [f"no amount found in '{V.truncate(str(raw))}'"]
    amount, code, problem = V.parse_amount(text, default, lang)
    if amount is None:
        return None, [problem or "no amount found"]
    return {"amount": round(amount, 10), "currency": code}, []


def _normalize_array(spec: FieldSpec, raw: Any, lang: str | None) -> tuple[Any, list[str]]:
    if isinstance(raw, dict) and isinstance(raw.get("items"), list):
        raw = raw["items"]
    if isinstance(raw, tuple):
        raw = list(raw)
    if not isinstance(raw, list):
        if spec.fields or _text(raw) is None:
            return None, [f"expected a list, got '{V.truncate(str(raw))}'"]
        raw = [raw]
    out: list[Any] = []
    errors: list[str] = []
    if spec.fields:
        for i, el in enumerate(raw, 1):
            row = _as_row(el, spec.fields)
            if row is None:
                errors.append(f"item {i}: expected an object, got '{V.truncate(str(el))}'")
                continue
            values, errs = _normalize_row(spec.fields, row, lang, f"item {i}, ")
            errors.extend(errs)
            if any(v is not None for v in values.values()):
                out.append(values)
        return out, errors
    ispec = item_spec(spec)
    for i, el in enumerate(raw, 1):
        if isinstance(el, dict) and "value" in el and len(el) <= 3:
            el = el["value"]
        value, errs = _normalize(ispec, el, lang)
        errors.extend(f"item {i}: {e}" for e in errs)
        if value is not None:
            out.append(value)
    return out, errors


def normalize(spec: FieldSpec, raw: Any, *, lang: str | None = None) -> tuple[Any, list[str]]:
    """Reads a raw value (text as the document writes it, or what a model returned) into the field's type. Returns `(value, messages)`: `value` is None
    when nothing usable was found (a missing value gives no message, an unreadable one does), and a value may come with a message of its own, such as
    `ambiguous date order`. Never raises on bad input. `lang` (ISO 639-1) settles whether `1.234` is a thousand or a decimal.

    Typed forms: number as float, integer as int, boolean as bool, date as `YYYY-MM-DD`, enum as the declared spelling, string cleaned of entities and
    stray spacing, currency as `{"amount": float, "currency": "EUR" | None}` (the field's default currency fills in when the text shows none),
    arrays as lists and objects as dicts of the same kinds."""
    return _normalize(spec, raw, lang)


# ====================================================================== validation of normalized values

_ISO_DATE = regex.compile(r"^\d{4}-\d{2}-\d{2}$")


def _is_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _bounds(spec: FieldSpec, x: float, errors: list[str]) -> None:
    if spec.minimum is not None and x < spec.minimum:
        errors.append(f"{_fmt(x)} is below the minimum of {_fmt(spec.minimum)}")
    if spec.maximum is not None and x > spec.maximum:
        errors.append(f"{_fmt(x)} is above the maximum of {_fmt(spec.maximum)}")


def _validate_scalar(spec: FieldSpec, v: Any) -> list[str]:
    errors: list[str] = []
    t = spec.type
    if t in ("string", "enum"):
        if not isinstance(v, str):
            return ["expected text"]
        if t == "string":
            if spec.min_length is not None and len(v) < spec.min_length:
                errors.append(f"shorter than {spec.min_length} characters")
            if spec.max_length is not None and len(v) > spec.max_length:
                errors.append(f"longer than {spec.max_length} characters")
            if spec.pattern:
                try:
                    if compile_pattern(spec.pattern).search(v, timeout=REGEX_TIMEOUT) is None:
                        errors.append(f"does not match the pattern {spec.pattern}")
                except TimeoutError:
                    errors.append("the pattern took too long to check")
                except (regex.error, ValueError) as e:
                    errors.append(f"the pattern is invalid: {e}")
        if spec.enum and v not in spec.enum:
            errors.append(f"not one of the allowed values ({', '.join(spec.enum)})")
    elif t in ("number", "integer"):
        if not _is_number(v) or (t == "integer" and isinstance(v, float) and not v.is_integer()):
            return ["expected a whole number" if t == "integer" else "expected a number"]
        _bounds(spec, float(v), errors)
    elif t == "boolean":
        if not isinstance(v, bool):
            errors.append("expected true or false")
    elif t == "date":
        if not isinstance(v, str) or not _ISO_DATE.match(v) or V.parse_date(v, "YMD")[0] != v:
            errors.append("expected a date written YYYY-MM-DD")
    elif t == "currency":
        if not isinstance(v, dict) or not _is_number(v.get("amount")):
            return ["expected an amount"]
        _bounds(spec, float(v["amount"]), errors)
        code = v.get("currency")
        if code is not None and code not in V.CURRENCY_CODES:
            errors.append(f"unknown currency '{code}'")
    return errors


def _validate_row(fields: list[FieldSpec], row: Any, prefix: str) -> list[str]:
    if not isinstance(row, dict):
        return [f"{prefix}expected an object"]
    errors: list[str] = []
    for f in fields:
        v = row.get(f.name)
        if v is None:
            if f.required:
                errors.append(f"{prefix}{f.name}: a required value is missing")
            continue
        errors.extend(f"{prefix}{f.name}: {e}" for e in validate_value(f, v))
    return errors


def validate_value(spec: FieldSpec, normalized: Any) -> list[str]:
    """Checks a normalized value against the field's own limits: type, pattern, allowed values, minimum and maximum, length, and for lists and objects
    each nested value (a nested field marked `required` must be present). Returns plain messages, none when the value is fine. A missing top-level
    value is not an error here: the engine decides what a missing required field means."""
    if normalized is None:
        return []
    if spec.type == "array":
        if not isinstance(normalized, list):
            return ["expected a list"]
        errors: list[str] = []
        if spec.fields:
            for i, row in enumerate(normalized, 1):
                errors.extend(_validate_row(spec.fields, row, f"item {i}, "))
        else:
            ispec = item_spec(spec)
            for i, el in enumerate(normalized, 1):
                errors.extend(f"item {i}: {e}" for e in _validate_scalar(ispec, el))
        return errors
    if spec.type == "object":
        return _validate_row(spec.fields, normalized, "")
    return _validate_scalar(spec, normalized)
