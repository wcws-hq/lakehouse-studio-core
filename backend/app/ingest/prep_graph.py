# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Compiles a Visual Data Prep graph into one SQL statement: a chain of CTEs, one per node.

Column names are tracked in Python while compiling, so every node knows its input columns without asking the engine.
After a node is built the engine describes it (DESCRIBE on DuckDB, a LIMIT 0 query elsewhere). That fills in column types
and reports bad expressions or missing columns against the node that caused them.
SQL is built and printed with sqlglot in the engine's dialect, so quoting and function syntax suit the target.
"""
import re
from dataclasses import dataclass, field
from typing import Any, Callable

import sqlglot
from sqlglot import exp

from app.engines import EngineError, get_engine
from app.governance import write_access
from app.governance.rewrite import DataPolicyDenied
from app.ingest.errors import IngestError

DIALECTS = {"duckdb": "duckdb", "postgres": "postgres", "spark": "spark"}
NUMERIC = re.compile(r"^(U?(TINY|SMALL|BIG|HUGE)?INT(EGER)?\d*|DECIMAL|NUMERIC|DOUBLE|FLOAT\d*|REAL|NUMBER)\b", re.I)
_NUM_LITERAL = re.compile(r"^-?\d+(\.\d+)?([eE][+-]?\d+)?$")
AGG_FUNCS = ("count", "count_distinct", "sum", "avg", "min", "max")
PIVOT_FUNCS = ("sum", "avg", "min", "max", "count")
JOIN_TYPES = ("inner", "left", "right", "full", "cross")
COMPARE = {"=": exp.EQ, "!=": exp.NEQ, ">": exp.GT, ">=": exp.GTE, "<": exp.LT, "<=": exp.LTE}
SQL_PRED_OPS = {**COMPARE, "contains": None, "starts_with": None, "ends_with": None, "in": None, "is_null": None, "is_not_null": None, "custom": None}
NODE_TYPES = ("source", "filter", "select", "join", "aggregate", "sort", "limit", "derive", "union", "dedupe", "pivot", "output")
MAX_NODES = 200
_FORBIDDEN_EXPR = tuple(getattr(exp, n) for n in ("Query", "DDL", "DML", "Command", "Use", "Set", "Describe", "Pragma", "Transaction",
                                                   "Commit", "Rollback", "Copy", "Alter") if hasattr(exp, n))


class NodeError(Exception):
    """A problem with one node's configuration or SQL. Shown on that node."""


@dataclass
class Col:
    name: str
    type: str = ""


@dataclass
class Frame:
    cte: str
    cols: list[Col]
    order: list[exp.Ordered] = field(default_factory=list)  # ORDER BY that still describes the rows (set by Sort, kept by row-preserving nodes)


@dataclass
class Compiled:
    ctes: list[tuple[str, exp.Expression, str | None]]  # (cte name, select, source node id)
    frames: dict[str, Frame]
    errors: dict[str, str]
    inputs: dict[str, list[dict[str, Any]]]
    labels: dict[str, str]
    refused: dict[str, str] = field(default_factory=dict)  # node id -> why table access refused the person compiling it (their errors are in `errors` too)


def _ident(name: str) -> exp.Identifier:
    return exp.to_identifier(name, quoted=True)


def _col(name: str, table: str | None = None) -> exp.Column:
    return exp.column(name, table=table, quoted=True)


def _tbl(cte: str, alias: str | None = None) -> exp.Table:
    t = exp.Table(this=_ident(cte))
    if alias:
        t.set("alias", exp.TableAlias(this=_ident(alias)))
    return t


def _alias(e: exp.Expression, name: str) -> exp.Alias:
    return exp.Alias(this=e, alias=_ident(name))


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return s[:40] or "node"


def _need(cfg: dict[str, Any], key: str, what: str) -> Any:
    v = cfg.get(key)
    if v in (None, "", []):
        raise NodeError(f"{what} is required")
    return v


def _check_cols(frame: Frame, names: list[str], what: str) -> None:
    have = {c.name for c in frame.cols}
    missing = [n for n in names if n not in have]
    if missing:
        raise NodeError(f"{what}: column {', '.join(repr(m) for m in missing)} is not in the input. Available: {', '.join(c.name for c in frame.cols) or 'none'}")


def parse_expression(text: str, dialect: str, what: str) -> exp.Expression:
    """Parse a user's SQL expression, refusing statements."""
    if not text or not text.strip():
        raise NodeError(f"{what} is empty")
    if re.search(r"\{\{|\{%|\{#", text):
        raise NodeError(f"{what} cannot contain Jinja markers such as '{{{{'")
    try:
        parsed = sqlglot.parse_one(text, read=dialect)
    except sqlglot.errors.SqlglotError as e:
        raise NodeError(f"{what} is not valid SQL: {str(e).splitlines()[0]}") from e
    if parsed is None or isinstance(parsed, _FORBIDDEN_EXPR):
        raise NodeError(f"{what} must be an expression such as amount * 2, not a statement")
    return parsed


def _literal(value: str, col_type: str) -> exp.Expression:
    v = value.strip()
    if NUMERIC.match(col_type or "") and _NUM_LITERAL.match(v):
        return exp.Literal.number(v)
    if (col_type or "").upper().startswith("BOOL") and v.lower() in ("true", "false"):
        return exp.Boolean(this=v.lower() == "true")
    return exp.Literal.string(value)


def _like_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _predicate(cond: dict[str, Any], frame: Frame, dialect: str, n: int) -> exp.Expression:
    op = cond.get("op", "=")
    if op not in SQL_PRED_OPS:
        raise NodeError(f"Condition {n}: unknown operator '{op}'")
    if op == "custom":
        return exp.Paren(this=parse_expression(str(cond.get("value", "")), dialect, f"Condition {n}"))
    name = cond.get("column")
    if not name:
        raise NodeError(f"Condition {n}: choose a column")
    _check_cols(frame, [name], f"Condition {n}")
    ctype = next(c.type for c in frame.cols if c.name == name)
    c = _col(name)
    value = str(cond.get("value", ""))
    if op == "is_null":
        return exp.Is(this=c, expression=exp.Null())
    if op == "is_not_null":
        return exp.Not(this=exp.Is(this=c, expression=exp.Null()))
    if value == "" and op != "=" and op != "!=":
        raise NodeError(f"Condition {n}: enter a value")
    numeric = bool(NUMERIC.match(ctype or ""))
    for item in ([value] if op in COMPARE else [x.strip() for x in value.split(",") if x.strip()] if op == "in" else []):
        if numeric and not _NUM_LITERAL.match(item.strip()):
            raise NodeError(f"Condition {n}: enter a number" if not item.strip() else f"Condition {n}: '{item}' is not a number, but {name} holds numbers. Enter a number such as 50 or 12.5.")
    if op in COMPARE:
        return COMPARE[op](this=c, expression=_literal(value, ctype))
    if op == "in":
        items = [x.strip() for x in value.split(",") if x.strip()]
        if not items:
            raise NodeError(f"Condition {n}: enter one or more comma separated values")
        return exp.In(this=c, expressions=[_literal(i, ctype) for i in items])
    pattern = {"contains": f"%{_like_value(value)}%", "starts_with": f"{_like_value(value)}%", "ends_with": f"%{_like_value(value)}"}[op]
    return exp.Escape(this=exp.Like(this=exp.Cast(this=c, to=exp.DataType.build("TEXT")), expression=exp.Literal.string(pattern)),
                      expression=exp.Literal.string("\\"))


def _passthrough(frame: Frame) -> exp.Select:
    return exp.select(*[_col(c.name) for c in frame.cols]).from_(_tbl(frame.cte))


def _ordered(cfg_orders: list[dict[str, Any]], frame: Frame, what: str) -> list[exp.Ordered]:
    out = []
    for i, o in enumerate(cfg_orders, 1):
        name = o.get("column")
        if not name:
            raise NodeError(f"{what} {i}: choose a column")
        _check_cols(frame, [name], f"{what} {i}")
        out.append(exp.Ordered(this=_col(name), desc=o.get("direction", "asc") == "desc"))
    return out


# ---------- node builders: each returns (select, output columns, carried order) ----------

BuildResult = tuple[exp.Select, list[Col], list[exp.Ordered]]


def _b_filter(cfg: dict[str, Any], ins: list[Frame], dialect: str) -> BuildResult:
    f = ins[0]
    conds = cfg.get("conditions") or []
    if not conds:
        raise NodeError("Add at least one condition")
    preds = [_predicate(c, f, dialect, i) for i, c in enumerate(conds, 1)]
    combined = preds[0]
    for p in preds[1:]:
        combined = exp.Or(this=combined, expression=p) if cfg.get("combinator") == "or" else exp.And(this=combined, expression=p)
    return _passthrough(f).where(combined), list(f.cols), f.order


def _b_select(cfg: dict[str, Any], ins: list[Frame], dialect: str) -> BuildResult:
    f = ins[0]
    spec = cfg.get("columns") or []
    by_name = {c.name: c for c in f.cols}
    listed = [s for s in spec if s.get("name") in by_name]
    stale = [s["name"] for s in spec if s.get("name") and s["name"] not in by_name]
    if stale:
        raise NodeError(f"Column {', '.join(repr(s) for s in stale)} no longer exists upstream. Remove it from the list.")
    entries = [(s["name"], (s.get("alias") or "").strip() or s["name"], s.get("keep", True)) for s in listed]
    listed_names = {n for n, _, _ in entries}
    entries += [(c.name, c.name, True) for c in f.cols if c.name not in listed_names]
    kept = [(n, a) for n, a, keep in entries if keep]
    if not kept:
        raise NodeError("Keep at least one column")
    aliases = [a for _, a in kept]
    dup = sorted({a for a in aliases if aliases.count(a) > 1})
    if dup:
        raise NodeError(f"Output column name '{dup[0]}' is used more than once")
    sel = exp.select(*[(_col(n) if n == a else _alias(_col(n), a)) for n, a in kept]).from_(_tbl(f.cte))
    renamed = {n: a for n, a in kept}
    order = [o for o in f.order if o.this.name in renamed and renamed[o.this.name] == o.this.name]
    return sel, [Col(a, by_name[n].type) for n, a in kept], order if len(order) == len(f.order) else []


def _b_derive(cfg: dict[str, Any], ins: list[Frame], dialect: str) -> BuildResult:
    f = ins[0]
    defs = [d for d in (cfg.get("columns") or [])]
    if not defs:
        raise NodeError("Add at least one derived column")
    exprs: dict[str, exp.Expression] = {}
    for i, d in enumerate(defs, 1):
        name = (d.get("name") or "").strip()
        if not name:
            raise NodeError(f"Derived column {i} needs a name")
        if name in exprs:
            raise NodeError(f"Derived column '{name}' is defined twice")
        exprs[name] = parse_expression(str(d.get("expression", "")), dialect, f"Expression for '{name}'")
    items: list[exp.Expression] = []
    cols: list[Col] = []
    for c in f.cols:
        if c.name in exprs:
            items.append(_alias(exprs.pop(c.name), c.name))
            cols.append(Col(c.name))
        else:
            items.append(_col(c.name))
            cols.append(c)
    for name, e in exprs.items():
        items.append(_alias(e, name))
        cols.append(Col(name))
    order = [] if any(o.this.name in {d.get("name", "").strip() for d in defs} for o in f.order) else f.order
    return exp.select(*items).from_(_tbl(f.cte)), cols, order


def _b_aggregate(cfg: dict[str, Any], ins: list[Frame], dialect: str) -> BuildResult:
    f = ins[0]
    group = cfg.get("group_by") or []
    aggs = cfg.get("aggregations") or []
    if not group and not aggs:
        raise NodeError("Choose columns to group by or add an aggregation")
    _check_cols(f, group, "Group by")
    items: list[exp.Expression] = [_col(g) for g in group]
    cols = [Col(g, next(c.type for c in f.cols if c.name == g)) for g in group]
    used = set(group)
    for i, a in enumerate(aggs, 1):
        func = a.get("func", "count")
        if func not in AGG_FUNCS:
            raise NodeError(f"Aggregation {i}: unknown function '{func}'")
        column = a.get("column") or ""
        if column:
            _check_cols(f, [column], f"Aggregation {i}")
        elif func != "count":
            raise NodeError(f"Aggregation {i}: choose a column for {func}")
        alias = (a.get("alias") or "").strip() or (f"{func}_{column}" if column else "row_count")
        if alias in used:
            raise NodeError(f"Aggregation {i}: output name '{alias}' is already used")
        used.add(alias)
        c = _col(column) if column else exp.Star()
        e: exp.Expression = {
            "count": lambda: exp.Count(this=c), "count_distinct": lambda: exp.Count(this=exp.Distinct(expressions=[c])),
            "sum": lambda: exp.Sum(this=c), "avg": lambda: exp.Avg(this=c), "min": lambda: exp.Min(this=c), "max": lambda: exp.Max(this=c),
        }[func]()
        items.append(_alias(e, alias))
        cols.append(Col(alias))
    sel = exp.select(*items).from_(_tbl(f.cte))
    if group:
        sel = sel.group_by(*[_col(g) for g in group])
    return sel, cols, []


def _b_sort(cfg: dict[str, Any], ins: list[Frame], dialect: str) -> BuildResult:
    f = ins[0]
    orders = _ordered(cfg.get("orders") or [], f, "Sort key")
    if not orders:
        raise NodeError("Add at least one sort column")
    return _passthrough(f).order_by(*orders), list(f.cols), orders


def _b_limit(cfg: dict[str, Any], ins: list[Frame], dialect: str) -> BuildResult:
    f = ins[0]
    try:
        n = int(cfg.get("count"))
    except (TypeError, ValueError):
        raise NodeError("Enter the number of rows to keep") from None
    if n < 0:
        raise NodeError("Row count cannot be negative")
    sel = _passthrough(f)
    if f.order:
        sel = sel.order_by(*[o.copy() for o in f.order])
    return sel.limit(n), list(f.cols), f.order


def _b_dedupe(cfg: dict[str, Any], ins: list[Frame], dialect: str) -> BuildResult:
    f = ins[0]
    keys = cfg.get("columns") or []
    _check_cols(f, keys, "Key column")
    if not keys:
        return _passthrough(f).distinct(), list(f.cols), []
    order_col = cfg.get("order_by") or keys[0]
    _check_cols(f, [order_col], "Order by")
    rn = "_prep_row_number"
    window = exp.Window(this=exp.RowNumber(), partition_by=[_col(k) for k in keys],
                        order=exp.Order(expressions=[exp.Ordered(this=_col(order_col), desc=cfg.get("order_dir", "asc") == "desc")]))
    inner = exp.select(*[_col(c.name) for c in f.cols], _alias(window, rn)).from_(_tbl(f.cte))
    sel = exp.select(*[_col(c.name) for c in f.cols]).from_(inner.subquery("ranked")).where(exp.EQ(this=_col(rn), expression=exp.Literal.number(1)))
    return sel, list(f.cols), []


def _b_union(cfg: dict[str, Any], ins: list[Frame], dialect: str) -> BuildResult:
    if len(ins) < 2:
        raise NodeError("Connect at least two inputs")
    distinct = cfg.get("mode", "all") == "distinct"
    if cfg.get("by", "position") == "name":
        names: list[str] = []
        for f in ins:
            names += [c.name for c in f.cols if c.name not in names]
        types = {c.name: c.type for f in reversed(ins) for c in f.cols}
        branches = []
        for f in ins:
            have = {c.name for c in f.cols}
            branches.append(exp.select(*[_col(n) if n in have else _alias(exp.Null(), n) for n in names]).from_(_tbl(f.cte)))
        cols = [Col(n, types.get(n, "")) for n in names]
    else:
        width = len(ins[0].cols)
        for i, f in enumerate(ins[1:], 2):
            if len(f.cols) != width:
                raise NodeError(f"Input {i} has {len(f.cols)} columns but input 1 has {width}. Union by position needs the same number of columns, or switch to union by name.")
        first = [c.name for c in ins[0].cols]
        branches = []
        for f in ins:
            branches.append(exp.select(*[_col(c.name) if c.name == first[j] else _alias(_col(c.name), first[j]) for j, c in enumerate(f.cols)]).from_(_tbl(f.cte)))
        cols = list(ins[0].cols)
    combined: exp.Expression = branches[0]
    for b in branches[1:]:
        combined = exp.Union(this=combined, expression=b, distinct=distinct)
    sel = exp.select("*").from_(combined.subquery("unioned"))
    return sel, cols, []


def _b_join(cfg: dict[str, Any], ins: list[Frame], dialect: str) -> BuildResult:
    left, right = ins
    jt = cfg.get("type", "inner")
    if jt not in JOIN_TYPES:
        raise NodeError(f"Unknown join type '{jt}'")
    conds = cfg.get("conditions") or []
    if jt != "cross" and not conds:
        raise NodeError("Add at least one join condition")
    preds = []
    for i, c in enumerate(conds, 1):
        op = c.get("op", "=")
        if op not in COMPARE:
            raise NodeError(f"Condition {i}: unknown operator '{op}'")
        if not c.get("left") or not c.get("right"):
            raise NodeError(f"Condition {i}: choose a column on each side")
        _check_cols(left, [c["left"]], f"Condition {i} (left input)")
        _check_cols(right, [c["right"]], f"Condition {i} (right input)")
        preds.append(COMPARE[op](this=_col(c["left"], "l"), expression=_col(c["right"], "r")))
    taken = {c.name for c in left.cols}
    items: list[exp.Expression] = [_col(c.name, "l") for c in left.cols]
    cols = list(left.cols)
    suffix = (cfg.get("right_suffix") or "_right").strip() or "_right"
    for c in right.cols:
        out = c.name if c.name not in taken else f"{c.name}{suffix}"
        if out in taken:
            raise NodeError(f"Column '{out}' exists on both sides even after adding the suffix. Pick another suffix.")
        taken.add(out)
        items.append(_col(c.name, "r") if out == c.name else _alias(_col(c.name, "r"), out))
        cols.append(Col(out, c.type))
    sel = exp.select(*items).from_(_tbl(left.cte, "l"))
    if jt == "cross":
        sel = sel.join(_tbl(right.cte, "r"), join_type="cross")
    else:
        cond = preds[0]
        for p in preds[1:]:
            cond = exp.And(this=cond, expression=p)
        sel = sel.join(_tbl(right.cte, "r"), on=cond, join_type=jt)
    return sel, cols, []


def _b_pivot(cfg: dict[str, Any], ins: list[Frame], dialect: str) -> BuildResult:
    f = ins[0]
    pcol, vcol = _need(cfg, "pivot_column", "Pivot column"), cfg.get("value_column") or ""
    func = cfg.get("func", "sum")
    if func not in PIVOT_FUNCS:
        raise NodeError(f"Unknown aggregation '{func}'")
    values = [str(v) for v in (cfg.get("values") or [])]
    if not values:
        raise NodeError("Choose the values to turn into columns (use Load values)")
    if len(set(values)) != len(values):
        raise NodeError("Pivot values must be unique")
    if not vcol and func != "count":
        raise NodeError("Choose the value column")
    group = cfg.get("group_by")
    if group is None:
        group = [c.name for c in f.cols if c.name not in (pcol, vcol)]
    _check_cols(f, [pcol, *([vcol] if vcol else []), *group], "Pivot")
    ptype = next(c.type for c in f.cols if c.name == pcol)
    clash = sorted(set(values) & set(group))
    if clash:
        raise NodeError(f"Pivot value '{clash[0]}' has the same name as a group column")
    items: list[exp.Expression] = [_col(g) for g in group]
    cols = [Col(g, next(c.type for c in f.cols if c.name == g)) for g in group]
    for v in values:
        test = exp.EQ(this=_col(pcol), expression=_literal(v, ptype))
        branch = _col(vcol) if vcol else exp.Literal.number(1)
        case = exp.Case(ifs=[exp.If(this=test, true=branch)])
        fn = {"sum": exp.Sum, "avg": exp.Avg, "min": exp.Min, "max": exp.Max, "count": exp.Count}[func](this=case)
        items.append(_alias(fn, v))
        cols.append(Col(v))
    sel = exp.select(*items).from_(_tbl(f.cte))
    if group:
        sel = sel.group_by(*[_col(g) for g in group])
    return sel, cols, []


def _b_output(cfg: dict[str, Any], ins: list[Frame], dialect: str) -> BuildResult:
    f = ins[0]
    return _passthrough(f), list(f.cols), f.order


BUILDERS: dict[str, Callable[[dict[str, Any], list[Frame], str], BuildResult]] = {
    "filter": _b_filter, "select": _b_select, "derive": _b_derive, "aggregate": _b_aggregate, "sort": _b_sort, "limit": _b_limit,
    "dedupe": _b_dedupe, "union": _b_union, "join": _b_join, "pivot": _b_pivot, "output": _b_output,
}


# ---------- graph handling ----------

def normalize_graph(graph: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    raw_nodes, raw_edges = graph.get("nodes") or [], graph.get("edges") or []
    if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
        raise IngestError("A flow graph needs a list of nodes and a list of edges")
    nodes = {}
    for n in raw_nodes:
        if not isinstance(n, dict):
            raise IngestError("Every node of a flow must be an object")
        if n.get("type") not in NODE_TYPES:
            raise IngestError(f"Unknown node type '{n.get('type')}'")
        nid = n.get("id")
        if not isinstance(nid, str) or not nid:
            raise IngestError("Every node of a flow needs a text id")
        if nid in nodes:
            raise IngestError(f"Node id '{nid}' is used twice")
        nodes[nid] = n
    if len(nodes) > MAX_NODES:
        raise IngestError(f"A flow can have at most {MAX_NODES} nodes")
    edges = []
    for e in raw_edges:
        if not isinstance(e, dict) or not isinstance(e.get("source"), str) or not isinstance(e.get("target"), str):
            raise IngestError("Every edge of a flow needs a source step and a target step")
        for end in (e["source"], e["target"]):
            if end not in nodes:
                raise IngestError(f"An edge points to the step '{end}', which does not exist in this flow")
        edges.append(e)
    return nodes, edges


def _label(n: dict[str, Any]) -> str:
    return (n.get("label") or "").strip() or n["type"].capitalize()


def _inputs_of(node_id: str, node: dict[str, Any], edges: list[dict[str, Any]]) -> list[str]:
    incoming = [e for e in edges if e["target"] == node_id]
    if node["type"] == "join":
        by = {e.get("handle") or "": e["source"] for e in incoming}
        return [by[h] for h in ("left", "right") if h in by]
    return [e["source"] for e in incoming]


def cone(nodes: dict[str, dict[str, Any]], edges: list[dict[str, Any]], target: str | None) -> list[str]:
    """Node ids feeding `target` (or every node), upstream first. Raises on cycles."""
    order: list[str] = []
    state: dict[str, int] = {}

    def visit(nid: str) -> None:
        if state.get(nid) == 2:
            return
        if state.get(nid) == 1:
            raise IngestError("The flow has a cycle. Remove an edge that points back upstream.")
        state[nid] = 1
        for src in _inputs_of(nid, nodes[nid], edges):
            visit(src)
        state[nid] = 2
        order.append(nid)

    for nid in ([target] if target else sorted(nodes)):
        if nid not in nodes:
            raise IngestError(f"Node '{nid}' does not exist")
        visit(nid)
    return order


def _describe(engine_name: str, dialect: str, sql: str) -> list[Col]:
    eng = get_engine(engine_name)
    if engine_name == "duckdb":
        r = eng.execute(f"DESCRIBE {sql}", 10_000)
        return [Col(row[0], str(row[1])) for row in r.rows]
    r = eng.execute(f"SELECT * FROM ({sql}) AS _prep_probe LIMIT 0", 1)
    return [Col(c) for c in r.columns]


def _clean_engine_error(msg: str) -> str:
    lines = [ln for ln in msg.splitlines() if ln.strip() and not ln.lstrip().startswith(("LINE ", "^"))]
    return " ".join(lines[:3])[:400]


def assemble(ctes: list[tuple[str, exp.Expression, str | None]], upto: str, dialect: str, order: list[exp.Ordered] | None = None,
             limit: int | None = None, overrides: dict[str, exp.Expression] | None = None, pretty: bool = True) -> str:
    """CTE chain ending in SELECT * FROM `upto`. `overrides` swaps a source node's FROM for another table expression (dbt ref/source)."""
    final = exp.select("*").from_(_tbl(upto))
    for name, sel, src in ctes:
        sel = sel.copy()
        if overrides and src in overrides:
            sel.set("from_", exp.From(this=overrides[src].copy()))
        final = final.with_(_ident(name), as_=sel)
        if name == upto:
            break
    if order:
        final = final.order_by(*[o.copy() for o in order])
    if limit is not None:
        final = final.limit(limit)
    return final.sql(dialect=dialect, pretty=pretty)


def compile_graph(graph: dict[str, Any], engine_name: str, target: str | None = None, describe: bool = True) -> Compiled:
    if engine_name not in DIALECTS:
        raise IngestError(f"Visual Data Prep supports the engines {', '.join(DIALECTS)}, not '{engine_name}'")
    dialect = DIALECTS[engine_name]
    nodes, edges = normalize_graph(graph)
    order = cone(nodes, edges, target)
    result = Compiled([], {}, {}, {}, {n: _label(nodes[n]) for n in nodes})
    names_used: set[str] = set()
    counters: dict[str, int] = {}
    for nid in order:
        node, cfg = nodes[nid], nodes[nid].get("config") or {}
        ntype = node["type"]
        src_ids = _inputs_of(nid, node, edges)
        result.inputs[nid] = [{"node_id": s, "label": result.labels[s], "columns": [{"name": c.name, "type": c.type} for c in result.frames[s].cols] if s in result.frames else []}
                              for s in src_ids]
        try:
            bad = [s for s in src_ids if s in result.errors or s not in result.frames]
            if bad:
                raise NodeError(f"Fix the error in '{result.labels[bad[0]]}' first")
            frames_in = [result.frames[s] for s in src_ids]
            if ntype == "source":
                sel, cols, ordering = _b_source(cfg, engine_name)
            else:
                want = {"join": 2, "union": None}.get(ntype, 1)
                if want is not None and len(frames_in) != want:
                    raise NodeError("Connect the left and right inputs" if ntype == "join" else "Connect one input")
                if want is None and len(frames_in) < 2:
                    raise NodeError("Connect at least two inputs")
                sel, cols, ordering = BUILDERS[ntype](cfg, frames_in, dialect)
            counters[ntype] = counters.get(ntype, 0) + 1
            cte = f"src_{_slug(cfg.get('table', ''))}" if ntype == "source" else f"{ntype}_{counters[ntype]}"
            k = 2
            while cte in names_used:
                cte, k = f"{cte}_{k}", k + 1
            names_used.add(cte)
            entry = (cte, sel, nid if ntype == "source" else None)
            if describe:
                described = _describe(engine_name, dialect, assemble([*result.ctes, entry], cte, dialect, pretty=False))
                cols = described  # the engine's names and types win over the ones tracked while building
                ordering = [o for o in ordering if o.this.name in {c.name for c in cols}]
            result.ctes.append(entry)
            result.frames[nid] = Frame(cte, cols, ordering)
        except NodeError as e:
            result.errors[nid] = str(e)
        except DataPolicyDenied as e:
            result.errors[nid] = _clean_engine_error(str(e))
            result.refused[nid] = str(e)
        except EngineError as e:
            result.errors[nid] = _clean_engine_error(str(e))
    return result


def _b_source(cfg: dict[str, Any], engine_name: str) -> BuildResult:
    schema, table = _need(cfg, "schema", "Schema"), _need(cfg, "table", "Table")
    cols = get_engine(engine_name).columns(schema, table)
    if not cols:
        if write_access.is_limited():  # the governed engine lists nothing of a table the person may not browse: say so rather than call it missing, and refuse the same way
            raise DataPolicyDenied(f"Blocked by table access: {schema}.{table} does not exist or you need SELECT on it")
        raise NodeError(f"Table {schema}.{table} was not found or has no columns")
    sel = exp.select("*").from_(exp.Table(this=_ident(table), db=_ident(schema)))
    return sel, [Col(c["name"], c["type"]) for c in cols], []


def refusal(compiled: Compiled, node_id: str) -> str | None:
    """Why table access refused the person compiling a step the node depends on (the node itself or anything upstream), or None when its error has another cause."""
    seen: set[str] = set()
    todo = [node_id]
    while todo:
        nid = todo.pop()
        if nid in seen:
            continue
        seen.add(nid)
        if nid in compiled.refused:
            return compiled.refused[nid]
        todo += [i["node_id"] for i in compiled.inputs.get(nid, [])]
    return None


def render(compiled: Compiled, target: str, engine_name: str, limit: int | None = None, overrides: dict[str, exp.Expression] | None = None,
           pretty: bool = True) -> str:
    if target in compiled.errors:
        refused = refusal(compiled, target)
        if refused:
            raise DataPolicyDenied(refused)
        raise IngestError(f"'{compiled.labels[target]}' has an error: {compiled.errors[target]}")
    if target not in compiled.frames:
        raise IngestError("Nothing to run for this node")
    f = compiled.frames[target]
    return assemble(compiled.ctes, f.cte, DIALECTS[engine_name], f.order, limit, overrides, pretty)


def analysis(compiled: Compiled) -> dict[str, Any]:
    out = {}
    for nid, label in compiled.labels.items():
        f = compiled.frames.get(nid)
        out[nid] = {"columns": [{"name": c.name, "type": c.type} for c in f.cols] if f else [], "error": compiled.errors.get(nid),
                    "inputs": compiled.inputs.get(nid, [])}
    return out
