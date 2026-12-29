# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Building blocks of data governance: who a policy applies to, mask expressions, predicate binding, tag lookups.

A row filter is a boolean SQL predicate over one table. A column mask replaces one column's value with an expression
(built-in or custom SQL), attached to a single column or, for attribute-based control, to every column carrying a
catalog tag. Both are conditioned on the principal:

    condition = {"mode": "apply_to" | "exempt", "groups": [...], "roles": [...], "users": [...], "admins_exempt": bool}

`apply_to` means the policy only restricts the listed principals; `exempt` means it restricts everyone except them.
Workspace administrators are exempt unless `admins_exempt` is false.
"""
import time
from typing import Any

import sqlglot
from fastapi import HTTPException
from sqlglot import exp

from app.governance.context import Identity
from app.stores import catalog as catalog_store
from app.stores import policies as policy_store

MASK_KINDS = {
    "hash": "Replace with an MD5 hash (joins on the column still match)",
    "redact": "Replace with fixed text",
    "partial": "Keep the first and last characters, star the rest",
    "email": "Keep the first letter and the domain of an email address",
    "nullify": "Replace with NULL",
    "custom": "Custom SQL expression using {col} for the column",
}
_PLACEHOLDER = "__lh_col__"


class PolicyDefinitionError(ValueError):
    """A predicate or mask that cannot be parsed or is not allowed."""


# ---------- conditions ----------

def normalize_condition(raw: dict[str, Any] | None) -> dict[str, Any]:
    raw = raw or {}
    mode = raw.get("mode", "apply_to")
    if mode not in ("apply_to", "exempt"):
        raise PolicyDefinitionError("condition.mode must be apply_to or exempt")

    def names(key: str) -> list[str]:
        return sorted({str(v).strip() for v in raw.get(key) or [] if str(v).strip()})

    cond = {"mode": mode, "groups": names("groups"), "roles": names("roles"), "users": names("users"), "admins_exempt": bool(raw.get("admins_exempt", True))}
    if mode == "apply_to" and not (cond["groups"] or cond["roles"] or cond["users"]):
        raise PolicyDefinitionError("choose at least one group, role or user the policy applies to, or switch to 'everyone except'")
    return cond


def subject_to(condition: dict[str, Any], ident: Identity) -> bool:
    """True when the policy restricts this principal. The anonymous caller (a credential-less service hook) is restricted by every policy."""
    if ident.anonymous:
        return True
    if ident.admin and condition.get("admins_exempt", True):
        return False
    listed = (any(g.lower() in ident.groups for g in condition["groups"]) or any(r.lower() in ident.roles for r in condition["roles"])
              or any(u.lower() == ident.username.lower() for u in condition["users"]))
    return listed if condition["mode"] == "apply_to" else not listed


# ---------- parsing and identity binding ----------

def parse_condition_sql(text: str, dialect: str) -> exp.Expression:
    text = (text or "").strip().rstrip(";")
    if not text:
        raise PolicyDefinitionError("the expression is empty")
    try:
        parsed = sqlglot.parse(text, read=dialect)
    except sqlglot.errors.SqlglotError as e:
        raise PolicyDefinitionError(f"not valid {dialect} SQL: {str(e).splitlines()[0]}") from e
    if len(parsed) != 1 or parsed[0] is None:
        raise PolicyDefinitionError("write a single SQL expression")
    node = parsed[0]
    if isinstance(node, (exp.Command, exp.Create, exp.Drop, exp.Insert, exp.Update, exp.Delete, exp.Alter)):
        raise PolicyDefinitionError("write a SQL expression, not a statement")
    return node


def bind_identity(node: exp.Expression, ident: Identity) -> exp.Expression:
    """Resolve is_account_group_member('g'), is_member('g'), has_role('r') and current_user() against the principal, on a copy."""
    def visit(n: exp.Expression) -> exp.Expression:
        if isinstance(n, exp.CurrentUser):
            return exp.Literal.string(ident.username)
        if isinstance(n, exp.Anonymous):
            fn = n.name.lower()
            args = n.expressions
            if fn in ("is_account_group_member", "is_member") and len(args) == 1 and isinstance(args[0], exp.Literal):
                return exp.Boolean(this=ident.is_member(args[0].name))
            if fn == "has_role" and len(args) == 1 and isinstance(args[0], exp.Literal):
                return exp.Boolean(this=ident.has_role(args[0].name))
            if fn in ("current_principal", "session_user"):
                return exp.Literal.string(ident.username)
        return n
    return node.copy().transform(visit)


# ---------- mask expressions ----------

def normalize_mask(raw: dict[str, Any]) -> dict[str, Any]:
    kind = raw.get("kind")
    if kind not in MASK_KINDS:
        raise PolicyDefinitionError(f"mask kind must be one of {', '.join(MASK_KINDS)}")
    out: dict[str, Any] = {"kind": kind}
    if kind == "redact":
        out["text"] = str(raw.get("text") or "****")[:64]
    elif kind == "partial":
        first, last = int(raw.get("keep_first", 1)), int(raw.get("keep_last", 0))
        if not (0 <= first <= 32 and 0 <= last <= 32):
            raise PolicyDefinitionError("keep_first and keep_last must be between 0 and 32")
        out.update(keep_first=first, keep_last=last)
    elif kind == "custom":
        sql_text = str(raw.get("sql") or "").strip()
        if "{col}" not in sql_text:
            raise PolicyDefinitionError("a custom mask must use {col} to refer to the masked column")
        out["sql"] = sql_text
    return out


def _template(mask: dict[str, Any]) -> str | None:
    c = _PLACEHOLDER
    kind = mask["kind"]
    if kind == "hash":
        return f"MD5(CAST({c} AS TEXT))"
    if kind == "redact":
        return f"CASE WHEN {c} IS NULL THEN NULL ELSE '{mask['text'].replace(chr(39), chr(39) * 2)}' END"
    if kind == "partial":
        n, m, t = mask["keep_first"], mask["keep_last"], f"CAST({c} AS TEXT)"
        return (f"CASE WHEN {c} IS NULL THEN NULL WHEN LENGTH({t}) <= {n + m} THEN REPEAT('*', LENGTH({t})) "
                f"ELSE CONCAT(SUBSTRING({t}, 1, {n}), REPEAT('*', LENGTH({t}) - {n + m}), RIGHT({t}, {m})) END")
    if kind == "email":
        t = f"CAST({c} AS TEXT)"
        return (f"CASE WHEN {c} IS NULL THEN NULL WHEN POSITION('@' IN {t}) = 0 THEN '****' "
                f"ELSE CONCAT(SUBSTRING({t}, 1, 1), '***@', SPLIT_PART({t}, '@', 2)) END")
    if kind == "custom":
        return mask["sql"].replace("{col}", c)
    return None  # nullify depends on the column type


def mask_expression(mask: dict[str, Any], column: str, col_type: str | None, dialect: str, ident: Identity) -> exp.Expression:
    """The SQL expression that yields the masked value of `column` for `ident`."""
    col = exp.column(column, quoted=True)
    if mask["kind"] == "nullify":
        if col_type:
            try:
                return exp.Cast(this=exp.Null(), to=exp.DataType.build(col_type, dialect=dialect))
            except (sqlglot.errors.SqlglotError, ValueError):
                pass
        return exp.Null()
    node = parse_condition_sql(_template(mask) or "", dialect)
    node = bind_identity(node, ident)
    return node.transform(lambda n: col.copy() if isinstance(n, exp.Column) and n.name == _PLACEHOLDER else n)


def validate_mask_sql(mask: dict[str, Any], dialect: str) -> None:
    """Parse a mask as written; raises PolicyDefinitionError."""
    if mask["kind"] == "custom":
        parse_condition_sql(_template(mask) or "", dialect)


# ---------- column tags (attribute based control) ----------

_TTL = 3.0
_tag_cache: tuple[float, dict[str, dict[str, list[tuple[str, str]]]]] | None = None


def tagged_columns() -> dict[str, dict[str, list[tuple[str, str]]]]:
    """{table fqn lower-cased: {column lower-cased: [(tag key, tag value)]}} from the catalog's column tags."""
    global _tag_cache
    now = time.monotonic()
    if _tag_cache and now - _tag_cache[0] < _TTL:
        return _tag_cache[1]
    out: dict[str, dict[str, list[tuple[str, str]]]] = {}
    for fqn, col, key, value in catalog_store.all_column_tags():
        out.setdefault(fqn.lower(), {}).setdefault(col.lower(), []).append((key, value))
    _tag_cache = (now, out)
    return out


def forget_tags() -> None:
    global _tag_cache
    _tag_cache = None


def tag_matches(mask: dict[str, Any], tags: list[tuple[str, str]]) -> bool:
    return any(k == mask["tag_key"] and (not mask["tag_value"] or v == mask["tag_value"]) for k, v in tags)


# ---------- governed tags ----------

def check_governed_values(tags: dict[str, str]) -> None:
    """Raise 422 when a governed tag key gets a value outside its allowed list. Called by every tag write, including the catalog's."""
    for key, value in tags.items():
        g = policy_store.governed_tag(key)
        if g and g["allowed_values"] and value not in g["allowed_values"]:
            raise HTTPException(status_code=422, detail=f"tag '{key}' is governed: use one of {', '.join(g['allowed_values'])} (got '{value}')")
