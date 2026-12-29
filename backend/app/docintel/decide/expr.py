# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The expression language of decision policies: a small, safe subset of Python syntax that reads the facts of one processed document.

    label == "invoice" and fields.total > 1000 and not has_label("duplicate")
    conf("total") < 0.8 or len(missing) > 0
    days_between(fields.due_date, today()) > 30

Nothing is ever passed to `eval` or `exec`. The text is parsed with `ast.parse(mode="eval")`, every node is checked against a whitelist BEFORE anything runs, and
evaluation is a walk over those nodes that only knows the operations below. What an expression can do:

* Variables: the fields of `models.Facts` (`VARIABLES`), read only. `true`, `false` and `null` are constants (Python's `True`, `False`, `None` work too).
* Access: `fields.total` or `fields["total"]`, `labels[0]`. A missing key or position gives `null`; names that start with an underscore are refused.
* Operators: `and or not`, `== != < <= > >=` (chains allowed), `in`, `not in`, `+ - * / // %`, and `a if cond else b`. There is no `**`, and `*` only multiplies numbers.
  Ordering comparisons with `null` are false; mixing text and numbers in an ordering comparison is an error.
* Calls: only the pure functions in `FUNCTIONS`. No attribute calls, lambdas, comprehensions, f-strings, assignments or starred values.
* Limits, all checked before evaluation: 2000 characters, 200 nodes, depth 20. During evaluation: 5000 steps, text up to 10000 characters, collections up to 1000 items,
  integers up to 256 bits, and a shared 0.25 s budget for regular expressions (each match is also cut off after 0.05 s).

`compile_expr` raises `DocIntelError("expression_invalid", ...)` with the position and a hint. `Compiled.evaluate` never raises: it returns an `EvalResult` whose `error` is set
when the facts do not fit the expression (comparing text with a number, dividing by zero). `bindings` holds the variables and the results of the functions that read the facts
which the expression actually used, and `explain` turns them into a plain sentence.
"""
import ast
import difflib
import functools
import json
import logging
import math
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Callable, Mapping

import regex

from app.docintel.errors import DocIntelError
from app.docintel.models import Facts

log = logging.getLogger("uvicorn.error")

MAX_LENGTH = 2000
MAX_NODES = 200
MAX_DEPTH = 20
MAX_STEPS = 5000
MAX_TEXT = 10_000
MAX_ITEMS = 1000
MAX_PATTERN = 200
MAX_INT_BITS = 256
REGEX_TIMEOUT = 0.05  # seconds for one match
REGEX_BUDGET = 0.25  # seconds for all matches of one evaluation
BINDING_ITEMS = 20  # list entries and map keys kept in a recorded binding
BINDING_TEXT = 200

CONSTANTS: dict[str, Any] = {"true": True, "false": False, "null": None}

_VARIABLE_DOCS: dict[str, tuple[str, str]] = {
    "document_id": ("text", "The id of the document."),
    "filename": ("text", "The file name the document was uploaded with."),
    "pages": ("number", "How many pages the document has."),
    "language": ("text", "The main language of the document as a two-letter code, such as en."),
    "label": ("text", "The document's class (the full path for a hierarchical taxonomy), or null when it could not be classified."),
    "labels": ("list of text", "Every chosen class, best first. More than one for multi-label taxonomies."),
    "label_confidence": ("number", "How sure the classification is, from 0 to 1."),
    "scores": ("map of numbers", "The probability of every class, for example scores[\"finance/invoice\"]."),
    "fields": ("map", "The extracted values by field name, for example fields.total. A field that was not found is null."),
    "field_confidence": ("map of numbers", "The confidence of each extracted field, from 0 to 1."),
    "field_status": ("map of text", "found, missing or ambiguous, for each field in the schema."),
    "missing": ("list of text", "The required fields that were not found."),
    "confidence": ("number", "The lowest confidence among the required fields that were found (the average when there are none), or the classification confidence without an extraction."),
    "needs_review": ("true or false", "Whether the extraction or the classification asked for a human to look at the document."),
    "pii": ("list of text", "The kinds of personal data found in the document, such as PERSON or EMAIL_ADDRESS. Reading it makes the pipeline scan for personal data."),
    "pii_count": ("number", "How many pieces of personal data were found."),
    "extra": ("map", "Values the caller supplied with the document: extra.metadata (the document's metadata), extra.tags and the engines that ran, and extra.prompt_injection: true when "
              "text in the document reads like an instruction to an AI model (a heuristic flag)."),
}
VARIABLES: dict[str, tuple[str, str]] = {name: _VARIABLE_DOCS.get(name, ("any", "")) for name in Facts.model_fields}


# ====================================================================== functions

class EvalError(Exception):
    """The facts do not fit the expression. The message is shown to the person who wrote it."""


def _kind(x: Any) -> str:
    if x is None:
        return "an empty value"
    if isinstance(x, bool):
        return "true or false"
    if isinstance(x, (int, float)):
        return "a number"
    if isinstance(x, str):
        return "text"
    if isinstance(x, (list, tuple)):
        return "a list"
    if isinstance(x, dict):
        return "a map"
    return "a set"


def _is_num(x: Any) -> bool:
    return isinstance(x, (int, float))


def _number(x: Any, what: str) -> float | int:
    if not _is_num(x):
        raise EvalError(f"{what} needs a number, not {_kind(x)}")
    return x


def _text(x: Any, what: str) -> str:
    """Text for the string functions: null is empty, numbers and booleans are written out, containers are refused."""
    if x is None:
        return ""
    if isinstance(x, str):
        return x
    if isinstance(x, bool):
        return "true" if x else "false"
    if _is_num(x):
        return _fmt_num(x)
    raise EvalError(f"{what} needs text, not {_kind(x)}")


def _checked(x: Any) -> Any:
    if isinstance(x, bool):
        return x
    if isinstance(x, int) and x.bit_length() > MAX_INT_BITS:
        raise EvalError("The number is too large")
    if isinstance(x, float) and not math.isfinite(x):
        raise EvalError("The number is out of range")
    return x


def _is_set(x: Any) -> bool:
    return not (x is None or x == "" or x == [] or x == {})


def _fmt_num(x: float | int) -> str:
    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, int):
        return str(x)
    s = repr(round(x, 4))
    return s[:-2] if s.endswith(".0") else s


_CURRENCY = re.compile(r"^(?:[A-Za-z]{3}\s?)?[\$€£¥₹]?\s?(-?[\d.,\s']+?)\s?(?:[\$€£¥₹]|[A-Za-z]{3})?$")
_US = re.compile(r"^-?\d{1,3}(,\d{3})*(\.\d+)?$")
_EU = re.compile(r"^-?\d{1,3}(\.\d{3})*(,\d+)?$")


def _parse_number(x: Any) -> float | int | None:
    if x is None or isinstance(x, bool):
        return None if x is None else int(x)
    if _is_num(x):
        return x
    if isinstance(x, dict):
        return _parse_number(x.get("amount"))
    if not isinstance(x, str):
        return None
    m = _CURRENCY.match(x.strip())
    s = (m.group(1) if m else x).strip().replace(" ", "").replace("'", "")
    if not s:
        return None
    try:
        if _US.match(s):
            s = s.replace(",", "")
        elif _EU.match(s) and ("," in s):
            s = s.replace(".", "").replace(",", ".")
        elif s.count(",") == 1 and s.count(".") == 0:
            s = s.replace(",", ".")
        n = float(s)
    except ValueError:
        return None
    if not math.isfinite(n):
        return None
    return int(n) if n.is_integer() and "." not in s and "e" not in s.lower() else n


def _parse_date(x: Any, what: str) -> date | None:
    if x is None:
        return None
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    if isinstance(x, str) and re.match(r"^\d{4}-\d{2}-\d{2}(?:[T ].*)?$", x.strip()):
        try:
            return date.fromisoformat(x.strip()[:10])
        except ValueError:
            pass
    raise EvalError(f"{what} needs dates written as YYYY-MM-DD, not {_fmt(x)}")


@functools.lru_cache(maxsize=256)
def _regex(pattern: str) -> "regex.Pattern[str]":
    try:
        return regex.compile(pattern)
    except regex.error as e:
        raise EvalError(f"The pattern {_fmt(pattern)} is not a valid regular expression: {e}") from None


@dataclass(frozen=True)
class Function:
    name: str
    signature: str
    doc: str
    impl: Callable[..., Any]
    min_args: int
    max_args: int | None  # None: any number
    keywords: tuple[str, ...] = ()
    reads_facts: bool = False  # the result depends on the facts: it is recorded in `bindings`


def _f_len(ev: "_Evaluator", x: Any) -> int:
    if x is None:
        return 0
    if isinstance(x, (str, list, tuple, dict, set)):
        return len(x)
    raise EvalError(f"len() needs text or a list, not {_kind(x)}")


def _items(args: tuple[Any, ...], what: str) -> list[Any]:
    vals = list(args[0]) if len(args) == 1 and isinstance(args[0], (list, tuple, set)) else list(args)
    out = [v for v in vals if v is not None]
    if out and not (all(_is_num(v) for v in out) or all(isinstance(v, str) for v in out)):
        raise EvalError(f"{what} needs values of one kind: all numbers or all text")
    return out


def _f_min(ev: "_Evaluator", *args: Any) -> Any:
    vals = _items(args, "min()")
    return min(vals) if vals else None


def _f_max(ev: "_Evaluator", *args: Any) -> Any:
    vals = _items(args, "max()")
    return max(vals) if vals else None


def _f_abs(ev: "_Evaluator", x: Any) -> Any:
    return None if x is None else _checked(abs(_number(x, "abs()")))


def _f_round(ev: "_Evaluator", x: Any, ndigits: Any = None) -> Any:
    if x is None:
        return None
    _number(x, "round()")
    if ndigits is None:
        return round(x)
    if isinstance(ndigits, bool) or not isinstance(ndigits, int) or not 0 <= ndigits <= 10:
        raise EvalError("round() takes a number of decimals between 0 and 10")
    return round(x, ndigits)


def _f_sum(ev: "_Evaluator", x: Any) -> Any:
    if x is None:
        return 0
    if not isinstance(x, (list, tuple, set)):
        raise EvalError(f"sum() needs a list, not {_kind(x)}")
    total: float | int = 0
    for v in x:
        if v is not None:
            total += _number(v, "sum()")
    return _checked(total)


def _f_any(ev: "_Evaluator", x: Any) -> bool:
    if x is None:
        return False
    if not isinstance(x, (list, tuple, set)):
        raise EvalError(f"any() needs a list, not {_kind(x)}")
    return any(bool(v) for v in x)


def _f_all(ev: "_Evaluator", x: Any) -> bool:
    if x is None:
        return True
    if not isinstance(x, (list, tuple, set)):
        raise EvalError(f"all() needs a list, not {_kind(x)}")
    return all(bool(v) for v in x)


def _f_lower(ev: "_Evaluator", x: Any) -> str:
    return _text(x, "lower()").lower()


def _f_upper(ev: "_Evaluator", x: Any) -> str:
    return _text(x, "upper()").upper()


def _f_strip(ev: "_Evaluator", x: Any) -> str:
    return _text(x, "strip()").strip()


def _f_contains(ev: "_Evaluator", a: Any, b: Any) -> bool:
    return _contains(a, b)


def _f_startswith(ev: "_Evaluator", a: Any, b: Any) -> bool:
    return _text(a, "startswith()").startswith(_text(b, "startswith()")) if a is not None and b is not None else False


def _f_endswith(ev: "_Evaluator", a: Any, b: Any) -> bool:
    return _text(a, "endswith()").endswith(_text(b, "endswith()")) if a is not None and b is not None else False


def _f_matches(ev: "_Evaluator", pattern: Any, text: Any) -> bool:
    if not isinstance(pattern, str):
        raise EvalError(f"matches() needs a pattern written as text, not {_kind(pattern)}")
    if len(pattern) > MAX_PATTERN:
        raise EvalError(f"matches() patterns can have up to {MAX_PATTERN} characters")
    if text is None:
        return False
    s = _text(text, "matches()")
    if len(s) > MAX_TEXT:
        raise EvalError(f"matches() checks text of up to {MAX_TEXT} characters")
    left = ev.regex_left
    if left <= 0:
        raise EvalError("The regular expressions in this rule used up their time budget")
    started = time.perf_counter()
    try:
        return _regex(pattern).search(s, timeout=min(REGEX_TIMEOUT, left)) is not None
    except TimeoutError:
        raise EvalError(f"The pattern {_fmt(pattern)} took too long to match and was stopped") from None
    finally:
        ev.regex_left -= time.perf_counter() - started


def _f_has_label(ev: "_Evaluator", name: Any) -> bool:
    if not isinstance(name, str):
        raise EvalError(f"has_label() needs a class name written as text, not {_kind(name)}")
    prefix = name.rstrip("/") + "/"
    found = list(ev.variables["labels"] or [])
    if ev.variables["label"]:
        found.append(ev.variables["label"])
    return any(x == name or x.startswith(prefix) for x in found)


def _name_arg(x: Any, what: str) -> str:
    if not isinstance(x, str):
        raise EvalError(f"{what} needs a field name written as text, not {_kind(x)}")
    return x


def _f_field(ev: "_Evaluator", name: Any, default: Any = None) -> Any:
    v = (ev.variables["fields"] or {}).get(_name_arg(name, "field()"))
    return default if v is None else v


def _f_conf(ev: "_Evaluator", name: Any) -> float:
    return float((ev.variables["field_confidence"] or {}).get(_name_arg(name, "conf()"), 0.0))


def _f_missing(ev: "_Evaluator", name: Any) -> bool:
    return not _is_set((ev.variables["fields"] or {}).get(_name_arg(name, "missing()")))


def _f_is_set(ev: "_Evaluator", name: Any) -> bool:
    return _is_set((ev.variables["fields"] or {}).get(_name_arg(name, "is_set()")))


def _f_to_number(ev: "_Evaluator", x: Any) -> Any:
    return _parse_number(x)


def _f_days_between(ev: "_Evaluator", a: Any, b: Any) -> int | None:
    da, db = _parse_date(a, "days_between()"), _parse_date(b, "days_between()")
    return None if da is None or db is None else (db - da).days


def _f_today(ev: "_Evaluator") -> str:
    return ev.now.date().isoformat()


_FUNCTION_LIST: tuple[Function, ...] = (
    Function("len", "len(x)", "How many characters, items or keys x has. 0 for null.", _f_len, 1, 1),
    Function("min", "min(a, b, ...) or min(list)", "The smallest number (or the first text alphabetically). Nulls are ignored.", _f_min, 1, None),
    Function("max", "max(a, b, ...) or max(list)", "The largest number (or the last text alphabetically). Nulls are ignored.", _f_max, 1, None),
    Function("abs", "abs(x)", "The size of a number without its sign.", _f_abs, 1, 1),
    Function("round", "round(x, ndigits)", "x rounded to a whole number, or to ndigits decimals (0 to 10).", _f_round, 1, 2, ("ndigits",)),
    Function("sum", "sum(list)", "The total of a list of numbers. Nulls are ignored.", _f_sum, 1, 1),
    Function("any", "any(list)", "True when at least one item of the list is true.", _f_any, 1, 1),
    Function("all", "all(list)", "True when every item of the list is true.", _f_all, 1, 1),
    Function("lower", "lower(text)", "The text in lower case. Null gives empty text.", _f_lower, 1, 1),
    Function("upper", "upper(text)", "The text in upper case. Null gives empty text.", _f_upper, 1, 1),
    Function("strip", "strip(text)", "The text without leading and trailing spaces.", _f_strip, 1, 1),
    Function("contains", "contains(a, b)", "True when the text a contains the text b, the list a has the item b, or the map a has the key b. Case matters.", _f_contains, 2, 2),
    Function("startswith", "startswith(text, prefix)", "True when the text begins with prefix.", _f_startswith, 2, 2),
    Function("endswith", "endswith(text, suffix)", "True when the text ends with suffix.", _f_endswith, 2, 2),
    Function("matches", "matches(pattern, text)", "True when the regular expression pattern is found anywhere in the text. Use ^ and $ to match the whole text, (?i) to ignore case.", _f_matches, 2, 2),
    Function("has_label", "has_label(name)", "True when the document has that class, or a class below it in a hierarchical taxonomy (has_label(\"finance\") is true for finance/invoice).", _f_has_label, 1, 1, reads_facts=True),
    Function("field", "field(name, default)", "The extracted value of a field, or default (null when not given) when the field was not found.", _f_field, 1, 2, ("default",), True),
    Function("conf", "conf(name)", "The confidence of an extracted field from 0 to 1. 0 when the field was not found.", _f_conf, 1, 1, reads_facts=True),
    Function("missing", "missing(name)", "True when the field has no value (not found, empty text or an empty list).", _f_missing, 1, 1, reads_facts=True),
    Function("is_set", "is_set(name)", "True when the field has a value.", _f_is_set, 1, 1, reads_facts=True),
    Function("to_number", "to_number(x)", "x as a number: understands 1,344.70 and 1.344,70 and amounts such as $12. Null when it is not a number.", _f_to_number, 1, 1),
    Function("days_between", "days_between(a, b)", "The days from date a to date b (negative when b is earlier). Dates are written YYYY-MM-DD. Null when either is null.", _f_days_between, 2, 2),
    Function("today", "today()", "Today's date as YYYY-MM-DD.", _f_today, 0, 0, reads_facts=True),
)
FUNCTIONS: dict[str, Function] = {f.name: f for f in _FUNCTION_LIST}


# ====================================================================== operations

def _contains(container: Any, item: Any) -> bool:
    if container is None or item is None:
        return False
    if isinstance(container, str):
        if not isinstance(item, str):
            raise EvalError(f"Only text can be looked for inside text, not {_kind(item)}")
        return item in container
    if isinstance(container, (list, tuple, set, dict)):
        try:
            return item in container
        except TypeError:
            raise EvalError("A list or map cannot be looked up in a set or map") from None
    raise EvalError(f"Cannot look inside {_kind(container)}")


def _compare(op: ast.cmpop, a: Any, b: Any) -> bool:
    if isinstance(op, ast.Eq):
        return a == b
    if isinstance(op, ast.NotEq):
        return a != b
    if isinstance(op, ast.In):
        return _contains(b, a)
    if isinstance(op, ast.NotIn):
        return not _contains(b, a)
    if a is None or b is None:
        return False
    if not ((_is_num(a) and _is_num(b)) or (isinstance(a, str) and isinstance(b, str))):
        raise EvalError(f"Cannot compare {_kind(a)} with {_kind(b)}")
    if isinstance(op, ast.Lt):
        return a < b
    if isinstance(op, ast.LtE):
        return a <= b
    if isinstance(op, ast.Gt):
        return a > b
    return a >= b


_SYMBOL = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.FloorDiv: "//", ast.Mod: "%"}


def _arith(op: ast.operator, a: Any, b: Any) -> Any:
    sym = _SYMBOL[type(op)]
    if isinstance(op, ast.Add):
        if isinstance(a, str) and isinstance(b, str):
            if len(a) + len(b) > MAX_TEXT:
                raise EvalError("The text is too long")
            return a + b
        if isinstance(a, (list, tuple)) and type(a) is type(b):
            if len(a) + len(b) > MAX_ITEMS:
                raise EvalError("The list is too long")
            return a + b
    if not (_is_num(a) and _is_num(b)):
        if isinstance(op, ast.Mult) and (isinstance(a, (str, list, tuple)) or isinstance(b, (str, list, tuple))):
            raise EvalError("Repeating text or lists with * is not supported")
        raise EvalError(f"Cannot use {sym} with {_kind(a)} and {_kind(b)}")
    try:
        if isinstance(op, ast.Add):
            return _checked(a + b)
        if isinstance(op, ast.Sub):
            return _checked(a - b)
        if isinstance(op, ast.Mult):
            return _checked(a * b)
        if isinstance(op, ast.Div):
            return _checked(a / b)
        if isinstance(op, ast.FloorDiv):
            return _checked(a // b)
        return _checked(a % b)
    except ZeroDivisionError:
        raise EvalError("Division by zero") from None
    except OverflowError:
        raise EvalError("The number is out of range") from None


def _get(base: Any, key: Any) -> Any:
    """`base.key` or `base[key]`: maps and lists only, nothing else of the host language is reachable. A missing key or position is null."""
    if isinstance(key, str) and key.startswith("_"):
        raise EvalError("Names that start with an underscore are not available")
    if base is None:
        return None
    if isinstance(base, dict):
        try:
            return base.get(key)
        except TypeError:
            raise EvalError("A list or map cannot be used as a key") from None
    if isinstance(base, (list, tuple, str)):
        if isinstance(key, bool) or not isinstance(key, int):
            raise EvalError(f"Positions in a list or text are whole numbers, not {_kind(key)}")
        return base[key] if -len(base) <= key < len(base) else None
    raise EvalError(f"Cannot read {_fmt(key)} from {_kind(base)}")


def _label(base: str | None, key: Any) -> str | None:
    if base is None:
        return None
    if isinstance(key, str):
        return f"{base}.{key}" if re.fullmatch(r"\w+", key) else f"{base}[{json.dumps(key)}]"
    return f"{base}[{key}]"


def _summarize(value: Any, depth: int = 0) -> Any:
    """A recorded binding is kept small: long text is cut, big collections show their first entries."""
    if isinstance(value, str):
        return value if len(value) <= BINDING_TEXT else value[:BINDING_TEXT - 3] + "..."
    if isinstance(value, (list, tuple, set)):
        items = sorted(value, key=str) if isinstance(value, set) else list(value)
        return [_summarize(v, depth + 1) for v in items[:BINDING_ITEMS]] if depth < 3 else f"[{len(items)} items]"
    if isinstance(value, dict):
        return {str(k): _summarize(v, depth + 1) for k, v in list(value.items())[:BINDING_ITEMS]} if depth < 3 else f"{{{len(value)} entries}}"
    return value


def _fmt(value: Any) -> str:
    """A value as it reads in a sentence."""
    if value is None:
        return "not set"
    if isinstance(value, bool):
        return "true" if value else "false"
    if _is_num(value):
        return _fmt_num(value)
    if isinstance(value, str):
        return repr(value if len(value) <= 60 else value[:57] + "...")
    if isinstance(value, (list, tuple, set)):
        items = sorted(value, key=str) if isinstance(value, set) else list(value)
        return "[" + ", ".join(_fmt(v) for v in items[:5]) + (", ..." if len(items) > 5 else "") + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {_fmt(v)}" for k, v in list(value.items())[:3]) + (", ..." if len(value) > 3 else "") + "}"
    return str(value)


# ====================================================================== compile

class _CompileError(Exception):
    def __init__(self, message: str, node: ast.AST | None = None, hint: str | None = None, line: int | None = None, column: int | None = None) -> None:
        super().__init__(message)
        self.message, self.hint = message, hint
        self.line = line if line is not None else getattr(node, "lineno", 1)
        self.column = column if column is not None else getattr(node, "col_offset", 0) + 1


_NOT_ALLOWED: dict[type, tuple[str, str | None]] = {
    ast.Lambda: ("Lambda functions are not allowed", "Write the condition directly instead."),
    ast.NamedExpr: ("Assignments with := are not allowed", "An expression only reads values; it cannot set them."),
    ast.ListComp: ("Comprehensions are not allowed", "Use any(...), all(...), sum(...) or len(...) on a list instead."),
    ast.SetComp: ("Comprehensions are not allowed", "Use any(...), all(...), sum(...) or len(...) on a list instead."),
    ast.DictComp: ("Comprehensions are not allowed", "Use any(...), all(...), sum(...) or len(...) on a list instead."),
    ast.GeneratorExp: ("Comprehensions are not allowed", "Use any(...), all(...), sum(...) or len(...) on a list instead."),
    ast.Starred: ("Starred values are not allowed", None),
    ast.JoinedStr: ("f-strings are not allowed", "Join text with + instead."),
    ast.FormattedValue: ("f-strings are not allowed", "Join text with + instead."),
    ast.Await: ("await is not allowed", None),
    ast.Yield: ("yield is not allowed", None),
    ast.YieldFrom: ("yield is not allowed", None),
    ast.Slice: ("Slices are not allowed", "Read one item with labels[0], or use startswith(...) and endswith(...) on text."),
}
_BIN_OPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod)
_CMP_OPS = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn)
_OP_HINTS: dict[type, tuple[str, str | None]] = {
    ast.Pow: ("The ** operator is not allowed", "Powers are not supported. Use * to multiply."),
    ast.MatMult: ("The @ operator is not allowed", None),
    ast.LShift: ("Bit shifts are not allowed", None), ast.RShift: ("Bit shifts are not allowed", None),
    ast.BitOr: ("The | operator is not allowed", "Use 'or' to combine conditions."),
    ast.BitAnd: ("The & operator is not allowed", "Use 'and' to combine conditions."),
    ast.BitXor: ("The ^ operator is not allowed", None),
    ast.Invert: ("The ~ operator is not allowed", "Use 'not' to negate a condition."),
    ast.Is: ("'is' is not allowed", "Use == to compare, for example fields.total == null."),
    ast.IsNot: ("'is not' is not allowed", "Use != to compare, for example fields.total != null."),
}


class _Validator:
    """Walks the tree once before anything runs, applying the whitelist and the size limits, and collects what the expression uses."""

    def __init__(self) -> None:
        self.nodes = 0
        self.variables: set[str] = set()
        self.functions: set[str] = set()

    def run(self, tree: ast.Expression) -> None:
        self.visit(tree.body, 1)

    def visit(self, node: ast.AST, depth: int) -> None:
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise _CompileError(f"The expression is too long: it has more than {MAX_NODES} parts", node, "Split it into several rules.")
        if depth > MAX_DEPTH:
            raise _CompileError(f"The expression is nested too deeply: more than {MAX_DEPTH} levels", node, "Flatten the parentheses or split it into several rules.")
        method = getattr(self, "v_" + type(node).__name__, None)
        if method is None:
            msg, hint = _NOT_ALLOWED.get(type(node), (f"{type(node).__name__} is not allowed in expressions", None))
            raise _CompileError(msg, node, hint)
        method(node, depth)

    def v_Constant(self, node: ast.Constant, depth: int) -> None:
        v = node.value
        if not (v is None or isinstance(v, (bool, str, int, float))):
            raise _CompileError("Only numbers, text, true, false and null can be written directly", node)
        if isinstance(v, float) and not math.isfinite(v):
            raise _CompileError("That number is out of range", node)
        if isinstance(v, int) and not isinstance(v, bool) and v.bit_length() > MAX_INT_BITS:
            raise _CompileError("That number is too large", node)

    def v_Name(self, node: ast.Name, depth: int) -> None:
        name = node.id
        if name.startswith("_"):
            raise _CompileError("Names that start with an underscore are not available", node)
        if name in CONSTANTS:
            return
        if name in VARIABLES:
            self.variables.add(name)
            return
        if name in FUNCTIONS:
            raise _CompileError(f"'{name}' is a function, so it needs parentheses", node, f"Write {FUNCTIONS[name].signature}.")
        close = difflib.get_close_matches(name, [*VARIABLES, *CONSTANTS], n=1)
        raise _CompileError(f"Unknown name '{name}'", node, f"Did you mean '{close[0]}'?" if close else "Available variables: " + ", ".join(VARIABLES) + ".")

    def v_Attribute(self, node: ast.Attribute, depth: int) -> None:
        if node.attr.startswith("_"):
            raise _CompileError("Names that start with an underscore are not available", node)
        self.visit(node.value, depth + 1)

    def v_Subscript(self, node: ast.Subscript, depth: int) -> None:
        if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str) and node.slice.value.startswith("_"):
            raise _CompileError("Names that start with an underscore are not available", node.slice)
        self.visit(node.value, depth + 1)
        self.visit(node.slice, depth + 1)

    def v_BoolOp(self, node: ast.BoolOp, depth: int) -> None:
        for v in node.values:
            self.visit(v, depth + 1)

    def v_UnaryOp(self, node: ast.UnaryOp, depth: int) -> None:
        if not isinstance(node.op, (ast.Not, ast.USub, ast.UAdd)):
            msg, hint = _OP_HINTS.get(type(node.op), ("That operator is not allowed", None))
            raise _CompileError(msg, node, hint)
        self.visit(node.operand, depth + 1)

    def v_BinOp(self, node: ast.BinOp, depth: int) -> None:
        if not isinstance(node.op, _BIN_OPS):
            msg, hint = _OP_HINTS.get(type(node.op), ("That operator is not allowed", None))
            raise _CompileError(msg, node, hint)
        # a + b + c + d is a chain, not nesting: its left spine does not count towards the depth (the 200 node limit bounds the recursion)
        self.visit(node.left, depth if isinstance(node.left, ast.BinOp) else depth + 1)
        self.visit(node.right, depth + 1)

    def v_Compare(self, node: ast.Compare, depth: int) -> None:
        for op in node.ops:
            if not isinstance(op, _CMP_OPS):
                msg, hint = _OP_HINTS.get(type(op), ("That comparison is not allowed", None))
                raise _CompileError(msg, node, hint)
        self.visit(node.left, depth + 1)
        for c in node.comparators:
            self.visit(c, depth + 1)

    def v_IfExp(self, node: ast.IfExp, depth: int) -> None:
        for n in (node.test, node.body, node.orelse):
            self.visit(n, depth + 1)

    def _collection(self, elts: list[ast.expr], node: ast.AST, depth: int) -> None:
        if len(elts) > MAX_ITEMS:
            raise _CompileError("That list is too long", node)
        for e in elts:
            self.visit(e, depth + 1)

    def v_List(self, node: ast.List, depth: int) -> None:
        self._collection(node.elts, node, depth)

    def v_Tuple(self, node: ast.Tuple, depth: int) -> None:
        self._collection(node.elts, node, depth)

    def v_Set(self, node: ast.Set, depth: int) -> None:
        self._collection(node.elts, node, depth)

    def v_Dict(self, node: ast.Dict, depth: int) -> None:
        for k, v in zip(node.keys, node.values):
            if k is None:
                raise _CompileError("Merging maps with ** is not allowed", v)
            self.visit(k, depth + 1)
            self.visit(v, depth + 1)

    def v_Call(self, node: ast.Call, depth: int) -> None:
        f = node.func
        if not isinstance(f, ast.Name):
            if isinstance(f, ast.Attribute) and f.attr.startswith("_"):
                raise _CompileError("Names that start with an underscore are not available", f)
            self.visit(f, depth + 1)  # a lambda or other disallowed callee reports its own problem
            raise _CompileError("Only the listed functions can be called, and not as methods", node, "Write lower(x) instead of x.lower().")
        if f.id.startswith("_"):
            raise _CompileError("Names that start with an underscore are not available", f)
        fn = FUNCTIONS.get(f.id)
        if fn is None:
            if f.id in VARIABLES:
                raise _CompileError(f"'{f.id}' is a variable, not a function", f, f"Write {f.id} without parentheses.")
            close = difflib.get_close_matches(f.id, list(FUNCTIONS), n=1)
            raise _CompileError(f"Unknown function '{f.id}'", f, f"Did you mean '{close[0]}'?" if close else "Available functions: " + ", ".join(FUNCTIONS) + ".")
        n = len(node.args) + len(node.keywords)
        if n < fn.min_args or (fn.max_args is not None and n > fn.max_args):
            raise _CompileError(f"{fn.name}() takes {self._arity(fn)}, but {n} were given", node, f"Write {fn.signature}.")
        for k in node.keywords:
            if k.arg is None:
                raise _CompileError("Passing ** is not allowed", node)
            if k.arg not in fn.keywords:
                raise _CompileError(f"{fn.name}() has no option named '{k.arg}'", k, f"Write {fn.signature}.")
        self.functions.add(fn.name)
        for a in node.args:
            self.visit(a, depth + 1)
        for k in node.keywords:
            self.visit(k.value, depth + 1)

    @staticmethod
    def _arity(fn: Function) -> str:
        if fn.max_args is None:
            return f"at least {fn.min_args} value" + ("s" if fn.min_args != 1 else "")
        if fn.min_args == fn.max_args:
            return f"{fn.min_args} value" + ("s" if fn.min_args != 1 else "")
        return f"{fn.min_args} to {fn.max_args} values"


@dataclass(frozen=True)
class Compiled:
    """A checked expression. Immutable and safe to share between threads: every evaluation keeps its own state."""
    text: str
    tree: ast.Expression = field(repr=False)
    variables: tuple[str, ...]
    functions: tuple[str, ...]
    nodes: int

    def evaluate(self, facts: Facts | Mapping[str, Any], now: datetime | None = None) -> "EvalResult":
        """Never raises. `error` is set (and `value` None) when the facts do not fit the expression."""
        ev = _Evaluator(_variables(facts), now or datetime.now(timezone.utc))
        try:
            value = ev.eval(self.tree.body)
            return EvalResult(value=value, bindings=ev.bindings, trace=ev.trace)
        except EvalError as e:
            return EvalResult(error=str(e), bindings=ev.bindings, trace=ev.trace)
        except Exception as e:  # noqa: BLE001 - whatever goes wrong, the expression fails closed
            log.warning("decision expression %r failed unexpectedly", self.text, exc_info=True)
            return EvalResult(error=f"The expression could not be evaluated ({type(e).__name__})", bindings=ev.bindings, trace=ev.trace)


@dataclass
class EvalResult:
    value: Any = None
    bindings: dict[str, Any] = field(default_factory=dict)  # what the expression read: {"label": "invoice", "fields.total": 1344.7, 'conf("total")': 0.93}
    error: str | None = None
    trace: dict[int, Any] = field(default_factory=dict, repr=False)  # value of every node that ran, for `explain`

    @property
    def truthy(self) -> bool:
        return self.error is None and bool(self.value)


def _variables(facts: Facts | Mapping[str, Any]) -> dict[str, Any]:
    f = facts if isinstance(facts, Facts) else Facts.model_validate(dict(facts))
    return f.model_dump(mode="json")


def _syntax_hint(text: str) -> str | None:
    if "&&" in text:
        return "Use 'and' instead of &&."
    if "||" in text:
        return "Use 'or' instead of ||."
    if re.search(r"(?<![=!<>])=(?!=)", text):
        return "Use == to compare values; = would assign, which expressions do not do."
    if re.search(r"(?<![\w\"'])!(?!=)", text):
        return "Use 'not' instead of !."
    return None


@functools.lru_cache(maxsize=1024)
def _compile(text: str) -> Compiled:
    if not text.strip():
        raise DocIntelError("expression_invalid", "Write an expression, for example: label == \"invoice\" and fields.total > 1000", details={"line": 1, "column": 1})
    if len(text) > MAX_LENGTH:
        raise DocIntelError("expression_invalid", f"The expression is longer than {MAX_LENGTH} characters", details={"line": 1, "column": MAX_LENGTH, "hint": "Split it into several rules."})
    lead = len(text) - len(text.lstrip(" \t"))
    try:
        try:
            tree = ast.parse(text.strip(), mode="eval")
        except SyntaxError as e:
            col = (e.offset or 1) + (lead if (e.lineno or 1) == 1 else 0)
            raise _CompileError(f"The expression is not valid: {e.msg}", hint=_syntax_hint(text), line=e.lineno or 1, column=col) from None
        except (ValueError, RecursionError, MemoryError, OverflowError) as e:
            raise _CompileError(f"The expression could not be read ({type(e).__name__})") from None
        _shift(tree, lead)
        v = _Validator()
        try:
            v.run(tree)
        except RecursionError:
            raise _CompileError(f"The expression is nested too deeply: more than {MAX_DEPTH} levels") from None
    except _CompileError as e:
        where = f"line {e.line}, column {e.column}" if e.line > 1 else f"column {e.column}"
        msg = f"{e.message} ({where})" + (f". {e.hint}" if e.hint else "")
        raise DocIntelError("expression_invalid", msg, details={"line": e.line, "column": e.column, "hint": e.hint, "expression": text[:200]}) from None
    return Compiled(text=text, tree=tree, variables=tuple(sorted(v.variables)), functions=tuple(sorted(v.functions)), nodes=v.nodes)


def _shift(tree: ast.AST, lead: int) -> None:
    """The text was stripped before parsing; put the first line's columns back where the person typed them."""
    if lead:
        for n in ast.walk(tree):
            if getattr(n, "lineno", None) == 1 and hasattr(n, "col_offset"):
                n.col_offset += lead  # type: ignore[attr-defined]


def compile_expr(text: str) -> Compiled:
    """Parses and checks an expression. Raises `DocIntelError("expression_invalid", ...)` naming the position and, where one helps, a hint."""
    if not isinstance(text, str):
        raise DocIntelError("expression_invalid", "An expression is written as text")
    return _compile(text)


def check(text: str) -> dict[str, Any]:
    """For the editor: whether the text is a valid expression, what it reads, and where and why it is not."""
    try:
        c = compile_expr(text)
    except DocIntelError as e:
        pos = {"line": e.details.get("line", 1), "column": e.details.get("column", 1)} if e.details else None
        return {"ok": False, "error": e.message, "hint": e.details.get("hint"), "position": pos, "variables": [], "functions": []}
    return {"ok": True, "error": None, "hint": None, "position": None, "variables": list(c.variables), "functions": list(c.functions)}


# ====================================================================== evaluate

class _Evaluator:
    def __init__(self, variables: dict[str, Any], now: datetime) -> None:
        self.variables = variables
        self.now = now
        self.steps = 0
        self.bindings: dict[str, Any] = {}
        self.trace: dict[int, Any] = {}
        self.regex_left = REGEX_BUDGET

    def tick(self) -> None:
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise EvalError("The expression needed too many steps to evaluate")

    def record(self, label: str | None, value: Any) -> None:
        if label and label not in self.bindings:
            self.bindings[label] = _summarize(value)

    def eval(self, node: ast.AST) -> Any:
        self.tick()
        method = getattr(self, "e_" + type(node).__name__)  # the validator admitted only these node types
        value = method(node)
        self.trace[id(node)] = value
        return value

    def path(self, node: ast.AST) -> tuple[Any, str | None]:
        """The value of a name or of a chain of `.key` / `[key]` reads on one, with the label it is recorded under (`fields.total`)."""
        self.tick()
        if isinstance(node, ast.Name):
            if node.id in CONSTANTS:
                return CONSTANTS[node.id], None
            return self.variables[node.id], node.id
        if isinstance(node, (ast.Attribute, ast.Subscript)):
            base, label = self.path(node.value)
            key = node.attr if isinstance(node, ast.Attribute) else self.eval(node.slice)
            return _get(base, key), _label(label, key)
        return self.eval(node), None

    def e_Constant(self, node: ast.Constant) -> Any:
        return node.value

    def _read(self, node: ast.AST) -> Any:
        value, label = self.path(node)
        self.record(label, value)
        return value

    e_Name = e_Attribute = e_Subscript = _read

    def e_BoolOp(self, node: ast.BoolOp) -> Any:
        is_and = isinstance(node.op, ast.And)
        value: Any = None
        for v in node.values:
            value = self.eval(v)
            if bool(value) != is_and:
                break
        return value

    def e_UnaryOp(self, node: ast.UnaryOp) -> Any:
        v = self.eval(node.operand)
        if isinstance(node.op, ast.Not):
            return not v
        n = _number(v, "A sign (+ or -)")
        return _checked(-n if isinstance(node.op, ast.USub) else +n)

    def e_BinOp(self, node: ast.BinOp) -> Any:
        return _arith(node.op, self.eval(node.left), self.eval(node.right))

    def e_Compare(self, node: ast.Compare) -> Any:
        left = self.eval(node.left)
        for op, c in zip(node.ops, node.comparators):
            right = self.eval(c)
            if not _compare(op, left, right):
                return False
            left = right
        return True

    def e_IfExp(self, node: ast.IfExp) -> Any:
        return self.eval(node.body if self.eval(node.test) else node.orelse)

    def _items(self, elts: list[ast.expr]) -> list[Any]:
        return [self.eval(e) for e in elts]

    def e_List(self, node: ast.List) -> list[Any]:
        return self._items(node.elts)

    def e_Tuple(self, node: ast.Tuple) -> tuple[Any, ...]:
        return tuple(self._items(node.elts))

    def e_Set(self, node: ast.Set) -> set[Any]:
        try:
            return set(self._items(node.elts))
        except TypeError:
            raise EvalError("A set can only hold text, numbers and true or false") from None

    def e_Dict(self, node: ast.Dict) -> dict[Any, Any]:
        out: dict[Any, Any] = {}
        for k, v in zip(node.keys, node.values):
            key = self.eval(k)  # type: ignore[arg-type]
            if not (key is None or isinstance(key, (str, int, float, bool))):
                raise EvalError("Map keys must be text or numbers")
            out[key] = self.eval(v)
        return out

    def e_Call(self, node: ast.Call) -> Any:
        fn = FUNCTIONS[node.func.id]  # type: ignore[attr-defined]
        args = [self.eval(a) for a in node.args]
        kwargs = {k.arg: self.eval(k.value) for k in node.keywords if k.arg}
        try:
            value = fn.impl(self, *args, **kwargs)
        except EvalError:
            raise
        except (TypeError, ValueError, ArithmeticError) as e:
            raise EvalError(f"{fn.name}() could not use these values: {e}") from None
        if fn.reads_facts:
            self.record(f"{fn.name}({', '.join(json.dumps(a, default=str) for a in args)})", value)
        return value


# ====================================================================== explain

_NEGATE: dict[type, ast.cmpop] = {ast.Eq: ast.NotEq(), ast.NotEq: ast.Eq(), ast.Lt: ast.GtE(), ast.LtE: ast.Gt(), ast.Gt: ast.LtE(), ast.GtE: ast.Lt(), ast.In: ast.NotIn(), ast.NotIn: ast.In()}
_FLIP: dict[type, ast.cmpop] = {ast.Eq: ast.Eq(), ast.NotEq: ast.NotEq(), ast.Lt: ast.Gt(), ast.LtE: ast.GtE(), ast.Gt: ast.Lt(), ast.GtE: ast.LtE()}
_WORDS = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
_ROOT_NAMES = {"fields": "", "field_confidence": "confidence of ", "field_status": "status of ", "scores": "score of "}
_PREDICATES = {"has_label", "missing", "is_set", "matches", "contains", "startswith", "endswith", "any", "all"}
MAX_EXPLANATION = 500


class _Explainer:
    def __init__(self, trace: dict[int, Any], variables: dict[str, Any]) -> None:
        self.trace, self.variables = trace, variables

    def ran(self, node: ast.AST) -> bool:
        return id(node) in self.trace

    def value(self, node: ast.AST) -> Any:
        return self.trace[id(node)]

    def chain(self, node: ast.AST) -> tuple[str, list[Any]] | None:
        keys: list[Any] = []
        while isinstance(node, (ast.Attribute, ast.Subscript)):
            if isinstance(node, ast.Attribute):
                keys.append(node.attr)
            elif isinstance(node.slice, ast.Constant):
                keys.append(node.slice.value)
            else:
                return None
            node = node.value
        return (node.id, keys[::-1]) if isinstance(node, ast.Name) and node.id in VARIABLES else None

    def name(self, node: ast.AST) -> str:
        """What a person calls the thing the node reads: `total` for fields.total, `confidence of total` for conf("total")."""
        if isinstance(node, ast.Name):
            return node.id
        ch = self.chain(node)
        if ch:
            root, keys = ch
            return _ROOT_NAMES.get(root, root + ".") + ".".join(str(k) for k in keys)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            arg = node.args[0].value
            if node.func.id == "field":
                return arg
            if node.func.id == "conf":
                return f"confidence of {arg}"
        return ast.unparse(node)

    def phrase(self, node: ast.AST) -> str:
        """The node with its value: `total 1344.7`; a literal is just its value."""
        if isinstance(node, ast.Constant):
            return _fmt(node.value)
        return f"{self.name(node)} {_fmt(self.value(node))}" if self.ran(node) else self.name(node)

    def suffix(self, node: ast.AST) -> str:
        return f" ({_fmt_num(self.variables['label_confidence'])})" if isinstance(node, ast.Name) and node.id == "label" and self.variables.get("label_confidence") else ""

    def pair(self, a: ast.AST, op: ast.cmpop, b: ast.AST) -> str:
        av, bv = self.value(a), self.value(b)
        if type(op) in _WORDS and (av is None or bv is None):  # an ordering comparison with null is false: say what is missing
            return f"{self.name(a if av is None else b)} is not set"
        if not _compare(op, av, bv):
            op = _NEGATE[type(op)]
        if isinstance(a, ast.Constant) and not isinstance(b, ast.Constant) and type(op) in _FLIP:
            a, op, b, av, bv = b, _FLIP[type(op)], a, bv, av
        if isinstance(op, ast.Eq):
            return f"{self.name(a)} is {_fmt(bv)}{self.suffix(a)}" if not isinstance(a, ast.Constant) else f"{_fmt(av)} equals {_fmt(bv)}"
        if isinstance(op, ast.NotEq):
            return f"{self.name(a)} is {_fmt(av)}{self.suffix(a)}, not {_fmt(bv)}" if not isinstance(a, ast.Constant) else f"{_fmt(av)} differs from {_fmt(bv)}"
        if isinstance(op, (ast.In, ast.NotIn)):
            return f"{self.phrase(a)} is {'in' if isinstance(op, ast.In) else 'not in'} {self.phrase(b)}"
        return f"{self.phrase(a)} {_WORDS[type(op)]} {_fmt(bv)}" if not isinstance(a, ast.Constant) else f"{_fmt(av)} {_WORDS[type(op)]} {self.phrase(b)}"

    def compare(self, node: ast.Compare) -> str:
        parts, left = [], node.left
        for op, right in zip(node.ops, node.comparators):
            if not (self.ran(left) and self.ran(right)):
                break
            parts.append(self.pair(left, op, right))
            left = right
        return " and ".join(parts) if parts else ast.unparse(node)

    def call(self, node: ast.Call, truth: bool) -> str:
        fn = node.func.id  # type: ignore[attr-defined]
        a = node.args
        if fn == "has_label" and self.ran(a[0]):
            return f"the document is {'' if truth else 'not '}labelled {_fmt(self.value(a[0]))}"
        if fn in ("missing", "is_set") and self.ran(a[0]):
            subject = self.name(a[0]) if not isinstance(a[0], ast.Constant) else str(self.value(a[0]))
            return f"{subject} is {'missing' if (fn == 'missing') == truth else 'present'}" if fn == "missing" else f"{subject} is {'set' if truth else 'not set'}"
        if fn == "matches" and len(a) == 2 and self.ran(a[0]) and self.ran(a[1]):
            return f"{self.phrase(a[1])} {'matches' if truth else 'does not match'} {_fmt(self.value(a[0]))}"
        if fn in ("contains", "startswith", "endswith") and len(a) == 2 and self.ran(a[0]) and self.ran(a[1]):
            verb = {"contains": "contains", "startswith": "starts with", "endswith": "ends with"}[fn]
            return f"{self.phrase(a[0])} {verb if truth else 'does not ' + verb.split()[0] + (' with' if fn != 'contains' else '')} {_fmt(self.value(a[1]))}"
        return f"{ast.unparse(node)} is {_fmt(truth)}"

    def render(self, node: ast.AST) -> str:
        if isinstance(node, ast.BoolOp):
            ran = [v for v in node.values if self.ran(v)]
            truthy = bool(self.value(node))
            if isinstance(node.op, ast.And):
                chosen = ran if truthy else [next(v for v in ran if not self.value(v))]
            else:
                chosen = [next(v for v in reversed(ran) if self.value(v))] if truthy else ran
            return " and ".join(self.render(v) for v in chosen)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return self.render(node.operand)
        if isinstance(node, ast.Compare):
            return self.compare(node)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _PREDICATES and self.ran(node):
            return self.call(node, bool(self.value(node)))
        if isinstance(node, ast.Constant):
            return _fmt(node.value)
        if self.ran(node):
            v = self.value(node)
            if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)):
                return f"{self.name(node)} is {_fmt(v)}"
            return f"{ast.unparse(node)} is {_fmt(v)}"
        return ast.unparse(node)


def explain(compiled: Compiled, facts: Facts | Mapping[str, Any], result: EvalResult) -> str:
    """A plain sentence on why the expression came out as it did, for example `label is 'invoice' (0.93) and total 1344.7 > 1000`. Parts that did not need to run
    (the right side of an `and` that was already false) are left out, and a comparison that failed is described by the relation that does hold."""
    if result.error:
        return f"The expression could not be evaluated: {result.error}"
    try:
        text = _Explainer(result.trace, _variables(facts)).render(compiled.tree.body)
    except (KeyError, StopIteration, ValueError):
        text = f"{compiled.text} is {_fmt(result.value)}"
    return text if len(text) <= MAX_EXPLANATION else text[:MAX_EXPLANATION - 3] + "..."
