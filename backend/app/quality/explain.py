# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""EXPLAIN plans through the governed engine, normalised to one tree shape for the plan viewer.

The statement is judged first (one read-only SELECT or WITH query: EXPLAIN ANALYZE runs it). The text that is explained is the one
the data policies produce for the caller (`GovernedEngine.governed_plan`, the same rewrite `execute` applies), so row filters and
column masks show up in the plan exactly as they would at run time. The `EXPLAIN` itself then runs on the inner engine, inside
`readonly.enforced()`, which takes the warehouse lock, statement timeout and read-only transaction the engine applies to every
statement. Nothing is stored.

Engines: DuckDB and PostgreSQL (local and `postgres:<worker>`) give JSON plans with runtime numbers under ANALYZE. Spark and
chDB give estimated plans only (Spark's `EXPLAIN FORMATTED` text is parsed, chDB's `EXPLAIN json = 1`); ANALYZE falls back to the
plain plan there and says so in `warnings`. Other engines are refused.
"""
import json
import re
from typing import Any

import sqlglot
from sqlglot import exp

from app.ai import sqlkit
from app.engines import default_engine_name, get_engine, readonly, relations
from app.env import sqlguard
from app.quality.common import QualityError

MAX_NODES = 500  # a bigger plan is cut here and the response says so
_ROWS = 20000  # text plans arrive one row per line
_BIG_SCAN = 1_000_000
_SCAN_FLOOR = 100_000
_BOTTLENECK = 40.0
_QUICK_MS = 50.0
_DIALECT = {"duckdb": "duckdb", "postgres": "postgres", "spark": "spark", "chdb": "clickhouse"}
_SEVERITY = {"high": 0, "warn": 1, "info": 2}


# ---------------------------------------------------------------- request checks

def _family(engine: str) -> str:
    if engine == "duckdb":
        return "duckdb"
    if engine == "postgres" or engine.startswith("postgres:"):
        return "postgres"
    if engine in ("spark", "chdb"):
        return engine
    raise QualityError(f"Plans are not available for the {engine} engine. Use DuckDB, PostgreSQL, Spark or chDB.")


def _one_select(statement: str, engine: str) -> str:
    """The statement as one read-only query, else QualityError. EXPLAIN ANALYZE executes what it explains."""
    text = statement.strip().rstrip(";").strip()
    if not text:
        raise QualityError("Statement is empty")
    parsed = sqlkit.classify(text, engine)
    if len(parsed.statements) != 1:
        raise QualityError("Explain takes exactly one statement")
    stmt = parsed.statements[0]
    if stmt.write or stmt.kind != "SELECT":
        raise QualityError(f"Only a single SELECT or WITH query can be explained, not {stmt.kind.lower()}")
    blocked = sqlguard.write_kind(text)
    if blocked:
        raise QualityError(f"Only a single SELECT or WITH query can be explained, not {blocked}")
    return text


def _scope(engine: str, schema: str | None) -> str:
    """The schema switch `/api/sql/execute` puts in front of a statement (postgres has no USE; every other engine accepts it)."""
    if not schema:
        return ""
    name = '"' + schema.replace('"', '""') + '"'
    return f"SET search_path TO {name}" if engine.startswith("postgres") else f"USE {name}"


def _has_star(statement: str, family: str) -> bool:
    """True when a SELECT list holds a bare * (count(*) does not count)."""
    try:
        tree = sqlglot.parse_one(statement, read=_DIALECT[family])
    except sqlglot.errors.SqlglotError:
        return False
    return any(not isinstance(star.parent, exp.Count) for star in tree.find_all(exp.Star))


# ---------------------------------------------------------------- nodes

class _Tree:
    """Hands out node ids and enforces MAX_NODES."""

    def __init__(self) -> None:
        self.count = 0
        self.truncated = False

    def node(self, name: str, detail: str = "", **fields: Any) -> dict[str, Any] | None:
        if self.count >= MAX_NODES:
            self.truncated = True
            return None
        self.count += 1
        node = {"id": f"n{self.count}", "name": name, "detail": _short(detail), "est_rows": None, "actual_rows": None, "time_ms": None,
                "percent_of_total": None, "bytes": None, "spill": False, "scan": None, "children": [], "extra": {}}
        node.update(fields)
        return node


def _short(text: str, limit: int = 160) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _int(v: Any) -> int | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(v))
    return int(float(m.group(0).replace(",", ""))) if m else None


def _list(v: Any) -> list[str]:
    if v is None or v == "":
        return []
    return [str(x) for x in v] if isinstance(v, list) else [str(v)]


def _walk(node: dict[str, Any], parent: dict[str, Any] | None = None):
    yield node, parent
    for c in node["children"]:
        yield from _walk(c, node)


# ---------------------------------------------------------------- DuckDB

_DUCK_SCANS = {"SEQ_SCAN", "TABLE_SCAN", "INDEX_SCAN", "PARQUET_SCAN", "DELTA_SCAN", "ICEBERG_SCAN"}


def _duck_detail(name: str, ei: dict[str, Any]) -> str:
    parts: list[str] = []
    if "Table" in ei:
        parts.append(str(ei["Table"]))
    if "Function" in ei and "Table" not in ei:
        parts.append(str(ei["Function"]))
    if "Join Type" in ei:
        parts.append(f"{ei['Join Type']} {ei.get('Conditions', '')}".strip())
    for key in ("Groups", "Aggregates", "Order By", "Top", "Expression"):
        if key in ei:
            parts.append(f"{key}: {', '.join(_list(ei[key]))}")
    if "Filters" in ei:
        parts.append(f"filter {', '.join(_list(ei['Filters']))}")
    if not parts and "Projections" in ei:
        parts.append(", ".join(_list(ei["Projections"])))
    return "; ".join(parts)


def _duck_node(tree: _Tree, raw: dict[str, Any], analyze: bool) -> dict[str, Any] | None:
    name = str(raw.get("operator_name") or raw.get("name") or "OPERATOR")
    ei = raw.get("extra_info") or {}
    if not isinstance(ei, dict):
        ei = {"info": ei}
    scan = None
    if "Table" in ei or "Function" in ei or name in _DUCK_SCANS or name.startswith("READ_"):
        scan = {"table": str(ei.get("Table") or ei.get("Function") or name), "filters": _list(ei.get("Filters")),
                "columns": _list(ei.get("Projections")) or None}
        if analyze:
            scan["rows_scanned"] = _int(raw.get("operator_rows_scanned"))
    node = tree.node(name, _duck_detail(name, ei), est_rows=_int(ei.get("Estimated Cardinality")), scan=scan, extra=dict(ei))
    if node is None:
        return None
    if analyze:
        node["actual_rows"] = _int(raw.get("operator_cardinality"))
        node["time_ms"] = float(raw.get("operator_timing") or 0) * 1000
        node["bytes"] = _int(raw.get("result_set_size"))
        node["spill"] = bool(_int(raw.get("system_peak_temp_dir_size")))
    for child in raw.get("children") or []:
        converted = _duck_node(tree, child, analyze)
        if converted is not None:
            node["children"].append(converted)
    return node


def _duckdb(doc: Any, analyze: bool, tree: _Tree) -> tuple[dict[str, Any], float | None]:
    total = None
    if analyze:
        if not isinstance(doc, dict):
            raise QualityError("DuckDB returned a profile this viewer cannot read")
        total = float(doc.get("latency") or 0) * 1000
        tops = doc.get("children") or []
        if tops and tops[0].get("operator_name") == "EXPLAIN_ANALYZE":
            tops = tops[0].get("children") or []
    else:
        tops = doc if isinstance(doc, list) else [doc]
    root = _duck_node(tree, tops[0], analyze) if tops else None
    if root is None:
        raise QualityError("DuckDB returned an empty plan")
    return root, total


# ---------------------------------------------------------------- PostgreSQL

def _pg_node(tree: _Tree, raw: dict[str, Any], analyze: bool) -> dict[str, Any] | None:
    kind = str(raw.get("Node Type", "Node"))
    loops = max(_int(raw.get("Actual Loops")) or 1, 1) if analyze else 1
    relation = raw.get("Relation Name")
    bits: list[str] = []
    if relation:
        bits.append(f"{raw.get('Schema') + '.' if raw.get('Schema') else ''}{relation}" + (f" as {raw['Alias']}" if raw.get("Alias") not in (None, relation) else ""))
    for key in ("Index Name", "Join Type", "Strategy", "Hash Cond", "Merge Cond", "Join Filter", "Sort Key", "Group Key", "Index Cond", "Recheck Cond", "Filter"):
        if raw.get(key):
            bits.append(f"{key.lower()}: {', '.join(_list(raw[key]))}")
    scan = None
    if relation and "Scan" in kind:
        removed = (_int(raw.get("Rows Removed by Filter")) or 0) + (_int(raw.get("Rows Removed by Index Recheck")) or 0)
        scan = {"table": f"{raw['Schema']}.{relation}" if raw.get("Schema") else str(relation),
                "filters": [str(raw[k]) for k in ("Index Cond", "Recheck Cond", "Filter") if raw.get(k)], "columns": _list(raw.get("Output")) or None}
        if analyze:
            scan["rows_scanned"] = ((_int(raw.get("Actual Rows")) or 0) * loops) + removed * loops
    node = tree.node(kind, "; ".join(bits), est_rows=(_int(raw.get("Plan Rows")) or 0) * loops, scan=scan,
                     extra={k: v for k, v in raw.items() if k != "Plans"})
    if node is None:
        return None
    if analyze:
        node["actual_rows"] = (_int(raw.get("Actual Rows")) or 0) * loops
        node["_inclusive_ms"] = float(raw.get("Actual Total Time") or 0) * loops
        node["_blocks"] = (_int(raw.get("Shared Hit Blocks")) or 0) + (_int(raw.get("Shared Read Blocks")) or 0)
        method = str(raw.get("Sort Method") or "")
        node["spill"] = ("external" in method.lower() or raw.get("Sort Space Type") == "Disk" or (_int(raw.get("Hash Batches")) or 1) > 1
                         or (_int(raw.get("Temp Written Blocks")) or 0) > 0 or (_int(raw.get("Disk Usage")) or 0) > 0)
    for child in raw.get("Plans") or []:
        converted = _pg_node(tree, child, analyze)
        if converted is not None:
            node["children"].append(converted)
    return node


def _postgres(doc: Any, analyze: bool, tree: _Tree) -> tuple[dict[str, Any], float | None]:
    if isinstance(doc, str):
        doc = json.loads(doc)
    top = doc[0] if isinstance(doc, list) else doc
    root = _pg_node(tree, top["Plan"], analyze)
    if root is None:
        raise QualityError("PostgreSQL returned an empty plan")
    total = None
    if analyze:
        # Actual Total Time is inclusive of children (and per loop): own time is what is left after them.
        for n, _ in _walk(root):
            n["time_ms"] = max(n["_inclusive_ms"] - sum(c["_inclusive_ms"] for c in n["children"]), 0.0)
            blocks = max(n["_blocks"] - sum(c["_blocks"] for c in n["children"]), 0)
            n["bytes"] = blocks * 8192 if blocks else None
        total = float(top.get("Execution Time") or root["_inclusive_ms"])
        for n, _ in _walk(root):
            n.pop("_inclusive_ms")
            n.pop("_blocks")
    return root, total


# ---------------------------------------------------------------- chDB (ClickHouse)

def _ch_node(tree: _Tree, raw: dict[str, Any], rows: dict[str, int]) -> dict[str, Any] | None:
    kind = str(raw.get("Node Type", "Step"))
    description = str(raw.get("Description") or "")
    scan, est = None, None
    extra = {k: v for k, v in raw.items() if k != "Plans"}
    if kind.startswith("ReadFrom") and description:
        conditions = [str(i["Condition"]) for i in raw.get("Indexes") or [] if i.get("Condition") not in (None, "true")]
        est = rows.get(description)
        scan = {"table": description, "filters": conditions, "columns": None}
    node = tree.node(kind, description, est_rows=est, scan=scan, extra=extra)
    if node is None:
        return None
    for child in raw.get("Plans") or []:
        converted = _ch_node(tree, child, rows)
        if converted is not None:
            node["children"].append(converted)
    return node


def _chdb(doc: Any, rows: dict[str, int], tree: _Tree) -> dict[str, Any]:
    top = doc[0] if isinstance(doc, list) else doc
    root = _ch_node(tree, top["Plan"], rows)
    if root is None:
        raise QualityError("chDB returned an empty plan")
    return root


# ---------------------------------------------------------------- Spark (text)

_SPARK_TREE = re.compile(r"^(?P<prefix>[\s:|+\-]*)(?:\*\s+)?(?P<name>[A-Za-z][^\n]*?)\s*\((?P<id>\d+)\)\s*$")
_SPARK_BLOCK = re.compile(r"^\((\d+)\)\s+(.*)$")


def _spark_fields(schema: str) -> list[str]:
    """Column names of `struct<a:int,b:struct<c:int>>` (top level only)."""
    body = schema.strip()
    if body.lower().startswith("struct<") and body.endswith(">"):
        body = body[7:-1]
    out, depth, cur = [], 0, ""
    for ch in body:
        if ch in "<(":
            depth += 1
        elif ch in ">)":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return [f.split(":", 1)[0] for f in out if f.strip()]


def _spark(text: str, tree: _Tree) -> dict[str, Any] | None:
    """The physical plan of `EXPLAIN FORMATTED` as a tree, or None when the text does not look like it."""
    lines = text.splitlines()
    if not any(line.strip() == "== Physical Plan ==" for line in lines):
        return None
    start = next(i for i, line in enumerate(lines) if line.strip() == "== Physical Plan ==") + 1
    entries: list[tuple[int, str, str]] = []  # depth, name, id
    i = start
    while i < len(lines) and lines[i].strip():
        m = _SPARK_TREE.match(lines[i])
        if m and "==" not in lines[i]:
            entries.append((len(m.group("prefix")) // 3, m.group("name").strip(), m.group("id")))
        i += 1
    if not entries:
        return None
    blocks: dict[str, dict[str, str]] = {}
    current: dict[str, str] | None = None
    for line in lines[i:]:
        head = _SPARK_BLOCK.match(line)
        if head:
            current = blocks.setdefault(head.group(1), {})
        elif line.strip() == "" or line.startswith("=="):
            current = None
        elif current is not None and ":" in line:
            key, _, value = line.partition(":")
            current[re.sub(r"\s*\[\d+\]$", "", key.strip())] = value.strip()  # "Left keys [1]" is "Left keys"

    def make(depth: int, name: str, node_id: str) -> dict[str, Any] | None:
        props = blocks.get(node_id, {})
        scan = None
        if re.match(r"(Batch|File)?Scan\b", name):
            pushed = props.get("PushedFilters", "[]").strip("[]").strip()
            partition = props.get("PartitionFilters", "[]").strip("[]").strip()
            table = name.split()[-1] if len(name.split()) > 1 else name
            scan = {"table": table, "filters": [f for f in (pushed, partition) if f],
                    "columns": _spark_fields(props["ReadSchema"]) if "ReadSchema" in props else None}
        detail = "; ".join(f"{k}: {props[k]}" for k in ("Condition", "Join type", "Join condition", "Left keys", "Right keys", "Arguments", "Keys", "Functions", "Location")
                           if k in props and props[k]) or name
        return tree.node(name, detail, scan=scan, extra=dict(props))

    root: dict[str, Any] | None = None
    stack: list[tuple[int, dict[str, Any]]] = []
    for depth, name, node_id in entries:
        node = make(depth, name, node_id)
        if node is None:
            break
        while stack and stack[-1][0] >= depth:
            stack.pop()
        if stack:
            stack[-1][1]["children"].append(node)
        elif root is None:
            root = node
        else:
            return None  # a second root: the layout is not the one this parser knows
        stack.append((depth, node))
    return root


def _linear(text: str, tree: _Tree) -> dict[str, Any]:
    """Fallback for plan text that cannot be parsed: one node per non-empty line chained in order."""
    root, tail = None, None
    for line in text.splitlines():
        if not line.strip():
            continue
        node = tree.node(_short(line.strip(), 60), line.strip())
        if node is None:
            break
        if root is None:
            root = node
        else:
            tail["children"].append(node)
        tail = node
    if root is None:
        raise QualityError("The engine returned no plan")
    return root


# ---------------------------------------------------------------- rendering and advice

def _fmt(n: int | float | None) -> str:
    return "?" if n is None else f"{int(n):,}"


def render_text(root: dict[str, Any]) -> str:
    """An indented plain-text tree (used when the engine's own text is not available, as under ANALYZE)."""
    lines: list[str] = []

    def line(node: dict[str, Any], depth: int) -> None:
        bits = [f"est {_fmt(node['est_rows'])}"] if node["est_rows"] is not None else []
        if node["actual_rows"] is not None:
            bits.append(f"actual {_fmt(node['actual_rows'])}")
        if node["time_ms"] is not None:
            bits.append(f"{node['time_ms']:.2f} ms")
        if node["percent_of_total"] is not None:
            bits.append(f"{node['percent_of_total']:.1f}%")
        head = ("  " * depth) + ("-> " if depth else "") + node["name"]
        lines.append(head + (f"  [{node['detail']}]" if node["detail"] else "") + (f"  ({', '.join(bits)})" if bits else ""))
        for c in node["children"]:
            line(c, depth + 1)

    line(root, 0)
    return "\n".join(lines)


def _is_cross(node: dict[str, Any], family: str) -> bool:
    name, extra = node["name"], node["extra"]
    if family == "duckdb":
        return name == "CROSS_PRODUCT" or (name in ("NESTED_LOOP_JOIN", "BLOCKWISE_NL_JOIN") and not extra.get("Conditions"))
    if family == "postgres":
        return name == "Nested Loop" and not extra.get("Join Filter") and not any(
            d["extra"].get("Index Cond") for c in node["children"] for d, _ in _walk(c))
    if family == "spark":
        return name.startswith("CartesianProduct") or (name.startswith("BroadcastNestedLoopJoin") and extra.get("Join condition", "None") == "None")
    return False


def _rows_of(node: dict[str, Any]) -> int | None:
    return node["actual_rows"] if node["actual_rows"] is not None else node["est_rows"]


def advise(root: dict[str, Any], *, analyze: bool, family: str, star: bool, total_ms: float | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def add(code: str, severity: str, title: str, detail: str, node: dict[str, Any] | None) -> None:
        out.append({"code": code, "severity": severity, "title": title, "detail": detail, "node_id": node["id"] if node else None})

    nodes = list(_walk(root))
    if analyze:
        timed = [n for n, _ in nodes if n["percent_of_total"] is not None]
        if timed:
            top = max(timed, key=lambda n: n["percent_of_total"])
            if top["percent_of_total"] >= _BOTTLENECK:
                quick = total_ms is not None and total_ms < _QUICK_MS  # a share of a query that finishes this fast is not a problem to fix
                add("bottleneck", "info" if quick else "high" if top["percent_of_total"] >= 70 else "warn", f"{top['name']} takes {top['percent_of_total']:.0f}% of the time",
                    f"Most of the run time is spent in {top['name']}{' (' + top['detail'] + ')' if top['detail'] else ''}. Start tuning here.", top)

    for n, _ in nodes:
        scan = n["scan"]
        if scan and not scan["filters"]:
            seen = scan.get("rows_scanned") or n["actual_rows"] or n["est_rows"]
            heavy = analyze and (n["percent_of_total"] or 0) >= _BOTTLENECK
            if seen is not None and seen >= _SCAN_FLOOR or heavy:
                big = seen is not None and seen >= _BIG_SCAN
                add("large-scan", "high" if seen is not None and seen >= 10 * _BIG_SCAN else "warn" if big or heavy else "info",
                    f"Full scan of {scan['table']}" + (f" ({_fmt(seen)} rows)" if seen is not None else ""),
                    "The scan reads the whole table because no filter reaches it. Filter early, read fewer columns or partition the table.", n)
        if n["name"].upper() == "FILTER":
            for d, _ in _walk(n):
                if d["scan"] and not d["scan"]["filters"]:
                    add("filter-not-pushed", "warn", f"Filter runs above the scan of {d['scan']['table']}",
                        "The filter is evaluated after rows are read instead of inside the scan, so every row is read first. "
                        "Compare the filter with the table's columns and types (a function around a column prevents pushdown).", n)
                    break
        if _is_cross(n, family):
            sizes = [_rows_of(c) for c in n["children"]]
            add("cross-join", "high", f"{n['name']} without a join condition",
                "Every row of one input is paired with every row of the other"
                + (f" ({' x '.join(_fmt(s) for s in sizes)} input rows)" if all(s is not None for s in sizes) and sizes else "")
                + ". Add a join condition or use a smaller input.", n)
        elif n["children"]:
            rows = _rows_of(n)
            inputs = [r for r in (_rows_of(c) for c in n["children"]) if r is not None]
            if rows is not None and inputs and rows >= _SCAN_FLOOR and rows > 10 * max(max(inputs), 1):
                add("cardinality-blowup", "warn", f"{n['name']} produces {_fmt(rows)} rows from at most {_fmt(max(inputs))}",
                    "The output is more than ten times larger than any input. Check the join keys for duplicates or a missing condition.", n)
        if n["spill"]:
            add("spill", "warn", f"{n['name']} spills to disk", "The operator did not fit in memory. Reduce the rows it handles, add filters before it, or raise the memory limit.", n)

    if analyze:
        ratios: dict[str, float] = {}
        for n, _ in nodes:
            est, actual = n["est_rows"], n["actual_rows"]
            if est is not None and actual is not None and max(est, actual) >= 1000:
                ratios[n["id"]] = max(est, actual, 1) / max(min(est, actual), 1)
        # an operator that only inherits a wrong estimate from its input is not reported again
        off = [(r, n) for n, _ in nodes if (r := ratios.get(n["id"], 0)) >= 10 and not any(ratios.get(c["id"], 0) >= 10 for c in n["children"])]
        for ratio, n in sorted(off, key=lambda t: -t[0])[:3]:
            add("estimate-off", "warn" if ratio >= 100 else "info", f"{n['name']} estimate is off {ratio:,.0f}x",
                f"The planner expected {_fmt(n['est_rows'])} rows and got {_fmt(n['actual_rows'])}. Stale statistics lead to poor join orders: refresh them.", n)

    if star:
        for n, _ in nodes:
            if n["scan"] and n["scan"]["columns"] and len(n["scan"]["columns"]) >= 6:
                add("select-star", "info", f"SELECT * reads {len(n['scan']['columns'])} columns of {n['scan']['table']}",
                    "Name only the columns the result needs: columnar storage then skips the rest.", n)
                break

    out.sort(key=lambda a: _SEVERITY[a["severity"]])
    return out


def _percentages(root: dict[str, Any]) -> None:
    total = sum(n["time_ms"] or 0 for n, _ in _walk(root))
    for n, _ in _walk(root):
        n["percent_of_total"] = round(100 * n["time_ms"] / total, 1) if n["time_ms"] is not None and total > 0 else None


# ---------------------------------------------------------------- orchestration

def _text_of(rows: list[list[Any]], column: int = 0) -> str:
    return "\n".join(str(r[column]) for r in rows)


def explain(statement: str, *, engine: str | None, analyze: bool, schema: str | None) -> dict[str, Any]:
    """Plan (or run and profile) one read-only query for the current principal. Raises QualityError, DataPolicyDenied or EngineError."""
    name = engine or default_engine_name()
    family = _family(name)
    text = _one_select(statement, name)
    warnings: list[str] = []
    if analyze and family in ("spark", "chdb"):
        analyze = False
        warnings.append(f"{'Spark' if family == 'spark' else 'chDB'} cannot report runtime numbers through SQL, so this is the estimated plan and the query was not run.")

    governed = get_engine(name)
    prefix = _scope(name, schema)
    planned = governed.governed_plan(f"{prefix}; {text}" if prefix else text)
    parts = sqlkit.split_statements(planned.sql)
    if len(parts) != (2 if prefix else 1):
        raise QualityError("The statement could not be prepared for EXPLAIN")
    body = parts[-1][0]
    inner = governed.inner

    def run(sql: str) -> list[list[Any]]:
        with readonly.enforced(), relations.bound(planned.relations):  # a statement over a system table carries its rows (app/engines/relations.py)
            return inner.execute(f"{prefix}; {sql}" if prefix else sql, _ROWS).rows

    tree = _Tree()
    total_ms: float | None = None
    plain = ""
    if family == "duckdb":
        rows = run(f"EXPLAIN ({'ANALYZE, ' if analyze else ''}FORMAT JSON) {body}")
        root, total_ms = _duckdb(json.loads(rows[0][1]), analyze, tree)
        if not analyze:
            plain = _text_of(run(f"EXPLAIN {body}"), -1)  # the plan text is the last column (explain_value, or `plan` where the engine answers Databricks shaped)
    elif family == "postgres":
        rows = run(f"EXPLAIN ({'ANALYZE, BUFFERS, ' if analyze else ''}FORMAT JSON) {body}")
        root, total_ms = _postgres(rows[0][0], analyze, tree)
        if not analyze:
            plain = _text_of(run(f"EXPLAIN {body}"))
    elif family == "chdb":
        doc = json.loads(_text_of(run(f"EXPLAIN json = 1, indexes = 1 {body}")))
        try:
            estimate = {f"{r[0]}.{r[1]}": int(r[3]) for r in run(f"EXPLAIN ESTIMATE {body}")}
        except Exception:  # noqa: BLE001 - row estimates are decoration; the plan stands without them
            estimate = {}
        root = _chdb(doc, estimate, tree)
        plain = _text_of(run(f"EXPLAIN PLAN indexes = 1 {body}"))
    else:
        plain = _text_of(run(f"EXPLAIN FORMATTED {body}"))
        root = _spark(plain, tree)
        if root is None:
            root = _linear(plain, tree)
            warnings.append("This Spark plan could not be read as a tree, so its lines are shown in order. The text tab has the full plan.")
        else:
            warnings.append("Spark's plan text carries no row counts or timings, so only the structure is shown.")

    if analyze:
        _percentages(root)
    if tree.truncated:
        warnings.append(f"The plan has more than {MAX_NODES} operators, so only the first {MAX_NODES} are shown. The text tab has the full plan.")
    return {
        "engine": name, "analyze": analyze, "governed": bool(planned.effects), "plan": {"root": root},
        "text": plain or render_text(root), "advice": advise(root, analyze=analyze, family=family, star=_has_star(text, family), total_ms=total_ms),
        "total_ms": round(total_ms, 3) if total_ms is not None else None, "warnings": warnings,
    }
