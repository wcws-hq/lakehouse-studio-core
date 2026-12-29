# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What table data may go into a prompt, as the active policy's `data` rules say (see `model.DataRules`).

Every place that puts table data in front of a model calls this module: the schema context (`ai/context.py`), the result summaries of the Vyx pipeline and
the editor panel, the Playground's SQL tools and the agent tools that return rows. Three rules:

* `exclude_pii_columns`: a column tagged `pii.*` in the catalog never enters a prompt. It is left out of the schema description and its values in result rows
  are replaced by the marker `[excluded: pii]`.
* `exclude_masked_columns`: the same for a column that a data policy masks for the calling principal. The mask itself is applied by the engine, as the
  caller (`governance/rewrite.py`); this module only reuses that resolution (`rewrite.Index`), it does not re-implement it. Row filters need nothing here:
  the SQL that produced the rows already ran under them.
* `max_rows` and `max_cells` (0 = no cap) cut the rows a model sees, with the note `[truncated: N rows omitted by policy]`.

Columns are matched by their lower-cased name against the tables the statement reads (a column aliased in the statement is no longer recognised: the engine
mask still applied to its value, and `exclude_masked_columns` only adds the marker on top).
"""
from typing import Any, Collection, Iterable, Mapping, Sequence

from app.ai.governance import effective

PII_TAG_PREFIX = "pii."
FLAG_PII = "pii"
FLAG_MASKED = "masked"
MARKERS = {FLAG_PII: "[excluded: pii]", FLAG_MASKED: "[excluded: masked]"}

ColumnMeta = Mapping[str, Collection[str]]  # lower-cased column name -> flags (FLAG_PII, FLAG_MASKED)


def _name(column: Any) -> str:
    """Result columns arrive as plain names (engine results) or as {"name": ...} dicts (Vyx payloads)."""
    return str(column["name"] if isinstance(column, Mapping) else column)


def _suffix(table: str | Sequence[str]) -> str:
    """`.schema.table` of 'schema.table', ('schema', 'table') or 'catalog.schema.table'; a table without a schema is just `.table`."""
    parts = [str(p) for p in table] if not isinstance(table, str) else table.split(".")
    return "." + ".".join(parts[-2:]).lower()


def column_meta(tables: Iterable[str | Sequence[str]]) -> dict[str, set[str]]:
    """Flags of the columns of `tables` (names 'schema.table' or (schema, table) pairs, in any catalog): `pii` for a catalog column tag `pii.*`, `masked` for
    a data policy mask that applies to the current principal (column masks and tag masks, from `rewrite.Index`)."""
    from app.governance import context as gov_context
    from app.governance import data_policy, rewrite
    from app.stores import policies as policy_store

    wanted = {_suffix(t) for t in tables}
    if not wanted:
        return {}
    out: dict[str, set[str]] = {}

    def hit(fqn: str) -> bool:
        return any(("." + fqn).endswith(s) for s in wanted)

    for fqn, cols in data_policy.tagged_columns().items():
        if hit(fqn):
            for col, tags in cols.items():
                if any(k.lower().startswith(PII_TAG_PREFIX) for k, _v in tags):
                    out.setdefault(col, set()).add(FLAG_PII)
    index = rewrite.Index(gov_context.current_identity(), policy_store.snapshot())
    for fqn in index.restricted():
        if hit(fqn):
            for col in index.masks_for(fqn):
                out.setdefault(col, set()).add(FLAG_MASKED)
    return out


def _marker_for(flags: Collection[str], rules: Any) -> str | None:
    if rules.exclude_pii_columns and FLAG_PII in flags:
        return MARKERS[FLAG_PII]
    if rules.exclude_masked_columns and FLAG_MASKED in flags:
        return MARKERS[FLAG_MASKED]
    return None


def excluded(policy: effective.Effective, meta: ColumnMeta) -> dict[str, str]:
    """{lower-cased column name: marker} of the columns the policy keeps out of prompts."""
    rules = policy.body.data
    return {c: m for c, flags in meta.items() if (m := _marker_for(flags, rules)) is not None}


def apply_data_rules(policy: effective.Effective, columns: Sequence[Any], rows: Sequence[Sequence[Any]], column_meta: ColumnMeta | None
                     ) -> tuple[list[Any], list[list[Any]], dict[str, Any]]:
    """Result data as it may go into a prompt: (columns, rows, report). `columns` come back unchanged; the values of an excluded column are replaced by its
    marker in every row, and the rows are cut to the policy's `max_rows` and `max_cells`.

    The report is `{"dropped_columns": [names], "truncated_rows": n, "note": "[truncated: n rows omitted by policy]" | None}`; callers add it to the
    step record so the UI can show why the model saw less than the person did."""
    rules = policy.body.data
    names = [_name(c) for c in columns]
    skip = excluded(policy, {k.lower(): v for k, v in (column_meta or {}).items()})
    marks = {i: skip[n.lower()] for i, n in enumerate(names) if n.lower() in skip}
    limit: int | None = rules.max_rows or None
    if rules.max_cells:
        per_row = max(1, len(names))
        by_cells = rules.max_cells // per_row
        limit = by_cells if limit is None else min(limit, by_cells)
    kept = list(rows) if limit is None else list(rows[:limit])
    cut = len(rows) - len(kept)
    out = [[marks[i] if i in marks else v for i, v in enumerate(r)] for r in kept] if marks else [list(r) for r in kept]
    report = {"dropped_columns": [names[i] for i in sorted(marks)], "truncated_rows": cut,
              "note": f"[truncated: {cut} rows omitted by policy]" if cut else None}
    return list(columns), out, report


def prepare(columns: Sequence[Any], rows: Sequence[Sequence[Any]], tables: Iterable[str | Sequence[str]], *, policy: effective.Effective | None = None
            ) -> tuple[list[Any], list[list[Any]], dict[str, Any]]:
    """`apply_data_rules` for the policy in force and the flags of the tables the statement read."""
    return apply_data_rules(policy or effective.resolve(), columns, rows, column_meta(tables))


def schema_columns(schema: str, table: str, columns: list[dict[str, Any]], *, policy: effective.Effective | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """(columns that may be described to a model, names left out) for one table of the schema context."""
    skip = excluded(policy or effective.resolve(), column_meta([(schema, table)]))
    kept = [c for c in columns if _name(c).lower() not in skip]
    return kept, [_name(c) for c in columns if _name(c).lower() in skip]


def fingerprint(policy: effective.Effective | None = None) -> tuple[bool, bool, int, int]:
    """The part of the policy that changes what the schema context contains; part of its cache key."""
    rules = (policy or effective.resolve()).body.data
    return rules.exclude_pii_columns, rules.exclude_masked_columns, rules.max_rows, rules.max_cells


def describe(report: dict[str, Any]) -> str | None:
    """One line for a step label ('Policy kept 2 columns and 40 rows out of the prompt'), or None when the policy changed nothing."""
    cols, rows = len(report.get("dropped_columns") or []), report.get("truncated_rows") or 0
    parts = [f"{cols} column{'' if cols == 1 else 's'}" if cols else "", f"{rows} row{'' if rows == 1 else 's'}" if rows else ""]
    text = " and ".join(p for p in parts if p)
    return f"Policy kept {text} out of the prompt" if text else None
