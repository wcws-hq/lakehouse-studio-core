# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Databricks SQL for Delta tables in the SQL editor: DESCRIBE HISTORY and DETAIL, OPTIMIZE, VACUUM, RESTORE, MERGE INTO, ALTER TABLE, SHOW TBLPROPERTIES, SHOW CREATE
TABLE, CREATE TABLE ... USING DELTA (column list, CTAS, CLONE) and `table_changes(...)`.

DuckDB has no such statements, so `lake.delta.intercept` hands each one here. Every handler runs the same lake function the Delta API calls, so the privilege asked is the one
the API asks (MODIFY for OPTIMIZE, VACUUM, RESTORE and MERGE, MANAGE for ALTER TABLE) and a person a row filter or column mask applies to is refused the statements that read
or rewrite the table's files (`write_access.read_table_exactly`). A statement that names a table that is not a registered Delta table is not handled here (`None`), so DuckDB
answers it as before.
"""
import json
import re
from typing import Any, Callable

import pyarrow as pa
import sqlglot
from sqlglot import exp

from app.engines.base import EngineError, QueryResult
from app.governance import write_access
from app.lake import delta
from app.lake.sqlrewrite import DEFAULT_CATALOG
from app.stores import lake as registry

_NAME = r"(?:\"(?:[^\"]|\"\")+\"|`[^`]+`|[A-Za-z_]\w*)(?:\.(?:\"(?:[^\"]|\"\")+\"|`[^`]+`|[A-Za-z_]\w*)){0,2}"
_END = r"\s*;?\s*$"
_FLAGS = re.I | re.S

_HISTORY = re.compile(rf"^\s*describe\s+history\s+({_NAME})(?:\s+limit\s+(\d+))?{_END}", _FLAGS)
_DETAIL = re.compile(rf"^\s*describe\s+detail\s+({_NAME}){_END}", _FLAGS)
_DESCRIBE = re.compile(rf"^\s*(?:describe|desc)\s+(?:table\s+)?(extended\s+|formatted\s+)?({_NAME}){_END}", _FLAGS)
_SHOW_PROPS = re.compile(rf"^\s*show\s+tblproperties\s+({_NAME})(?:\s*\(\s*'((?:[^']|'')*)'\s*\))?{_END}", _FLAGS)
_SHOW_CREATE = re.compile(rf"^\s*show\s+create\s+table\s+({_NAME}){_END}", _FLAGS)
_OPTIMIZE = re.compile(rf"^\s*optimize\s+({_NAME})(\s+full)?(?:\s+where\s+(.+?))?(?:\s+zorder\s+by\s*\((.*?)\))?{_END}", _FLAGS)
_VACUUM = re.compile(rf"^\s*vacuum\s+({_NAME})((?:\s+(?:retain\s+\d+\s+(?:hours?|days?)|dry\s+run|full|lite))*){_END}", _FLAGS)
_RESTORE = re.compile(rf"^\s*restore\s+(?:table\s+)?({_NAME})\s+(?:to\s+)?(?:version\s+as\s+of\s+(\d+)|timestamp\s+as\s+of\s+(.+?)){_END}", _FLAGS)
_ALTER = re.compile(rf"^\s*alter\s+table\s+({_NAME})\s+(.*?){_END}", _FLAGS)
_MERGE = re.compile(r"^\s*merge\s+into\b", re.I)
_CREATE = re.compile(rf"^\s*create\s+(or\s+replace\s+)?table\s+(if\s+not\s+exists\s+)?({_NAME})\s*", re.I)
_CHANGES = re.compile(r"\btable_changes\s*\(\s*'((?:[^']|'')*)'\s*,\s*(\d+|'(?:[^']|'')*')\s*(?:,\s*(\d+|'(?:[^']|'')*')\s*)?\)", re.I)
_STRING = re.compile(r"^'((?:[^']|'')*)'$", re.S)

Handler = Callable[[], QueryResult]


def _result(columns: list[str], rows: list[list[Any]]) -> QueryResult:
    return QueryResult(columns, rows, False)


def _table(text: str, schema: str) -> tuple[exp.Table, dict | None]:
    """The table a name in a statement points at, and its registry row (None when it is not a registered Delta table)."""
    try:
        t = sqlglot.parse_one(f"select * from {text}", read="databricks").find(exp.Table)
    except sqlglot.errors.SqlglotError as e:
        raise EngineError(f"'{text}' is not a table name") from e
    if t is None:
        raise EngineError(f"'{text}' is not a table name")
    return t, delta._registered(t, schema)


def _delta(text: str, schema: str, what: str) -> dict:
    """The registry row of a table that must be a Delta table, or an error that says how to make it one."""
    t, row = _table(text, schema)
    if row is None:
        raise EngineError(f"{t.sql('duckdb')} is not a Delta table, so {what} does not apply to it. Create it USING DELTA, or convert it (Catalog > Convert to Delta).")
    return row


def _fqn(row: dict) -> str:
    return f"{row['catalog']}.{row['schema']}.{row['name']}"


def _audit(action: str, row: dict, details: dict[str, Any]) -> None:
    from app.governance.context import current_principal
    from app.stores.settings import record_audit

    p = current_principal()
    record_audit(p["username"], action, "table", _fqn(row), _fqn(row), details, actor_id=p.get("id"))


def _view(row: dict) -> None:
    """BROWSE, the right to see that a table and its metadata exist and what they hold (not its rows)."""
    write_access.require("table", _fqn(row), "CAN_VIEW")


def _type(t: pa.DataType) -> str:
    """An Arrow type as the Databricks SQL name of the Delta column type."""
    if pa.types.is_boolean(t):
        return "boolean"
    if pa.types.is_integer(t):
        return {8: "tinyint", 16: "smallint", 32: "int", 64: "bigint"}[t.bit_width]
    if pa.types.is_floating(t):
        return "float" if t.bit_width == 32 else "double"
    if pa.types.is_decimal(t):
        return f"decimal({t.precision},{t.scale})"
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        return "string"
    if pa.types.is_binary(t) or pa.types.is_large_binary(t):
        return "binary"
    if pa.types.is_date(t):
        return "date"
    if pa.types.is_timestamp(t):
        return "timestamp" if t.tz else "timestamp_ntz"
    if pa.types.is_list(t) or pa.types.is_large_list(t):
        return f"array<{_type(t.value_type)}>"
    if pa.types.is_map(t):
        return f"map<{_type(t.key_type)},{_type(t.item_type)}>"
    if pa.types.is_struct(t):
        return "struct<" + ",".join(f"{f.name}:{_type(f.type)}" for f in t) + ">"
    return str(t)


def _columns(dt: Any) -> list[tuple[str, str, bool]]:
    return [(f.name, _type(f.type), f.nullable) for f in pa.schema(dt.schema().to_arrow())]


def _ts_iso(iso: str | None) -> str | None:
    """An ISO timestamp as the text Databricks prints, 2026-10-14 10:00:00.123."""
    return None if iso is None else iso.replace("T", " ").replace("+00:00", "")


# ---------------------------------------------------------------- reads of metadata

def _describe_history(m: re.Match, schema: str) -> Handler:
    row = _delta(m.group(1), schema, "DESCRIBE HISTORY")
    limit = int(m.group(2)) if m.group(2) else None

    def run() -> QueryResult:
        write_access.read_table_exactly(row["catalog"], row["schema"], row["name"], "History")
        versions = delta.history(row["catalog"], row["schema"], row["name"], limit)
        cols = ["version", "timestamp", "userId", "userName", "operation", "operationParameters", "job", "notebook", "clusterId", "readVersion", "isolationLevel",
                "isBlindAppend", "operationMetrics", "userMetadata", "engineInfo"]
        rows = [[v["version"], v["timestamp"], None, v["user"] or None, v["operation"], json.dumps(v["parameters"]), None, None, None, v["read_version"], None,
                 v["blind_append"], json.dumps(v["metrics"]), None, v["engine_info"] or None] for v in versions]
        return _result(cols, rows[:limit] if limit else rows)
    return run


def _describe_detail(m: re.Match, schema: str) -> Handler:
    row = _delta(m.group(1), schema, "DESCRIBE DETAIL")

    def run() -> QueryResult:
        _view(row)
        d = delta.details(row["catalog"], row["schema"], row["name"])
        feats = sorted({*d["protocol"]["reader_features"], *d["protocol"]["writer_features"]})
        cols = ["format", "id", "name", "description", "location", "createdAt", "lastModified", "partitionColumns", "clusteringColumns", "numFiles", "sizeInBytes",
                "properties", "minReaderVersion", "minWriterVersion", "tableFeatures", "statistics"]
        last = delta.history(row["catalog"], row["schema"], row["name"], 1)
        return _result(cols, [["delta", d["id"], _fqn(row), d["description"], d["location"], _ts_iso(d["created"]), last[0]["timestamp"] if last else None,
                               json.dumps(d["partition_columns"]), "[]", d["num_files"], d["size_bytes"], json.dumps(d["properties"]),
                               d["protocol"]["min_reader_version"], d["protocol"]["min_writer_version"], json.dumps(feats), "{}"]])
    return run


def _show_properties(m: re.Match, schema: str) -> Handler | None:
    _, row = _table(m.group(1), schema)
    if row is None:
        return None
    key = m.group(2).replace("''", "'") if m.group(2) is not None else None

    def run() -> QueryResult:
        _view(row)
        dt = delta.open_table(row["catalog"], row["schema"], row["name"])
        props = dict(dt.metadata().configuration or {})
        proto = dt.protocol()
        props.setdefault("delta.minReaderVersion", str(proto.min_reader_version))
        props.setdefault("delta.minWriterVersion", str(proto.min_writer_version))
        if key is not None:
            if key not in props:
                raise EngineError(f"Table {_fqn(row)} does not have property: {key}")
            return _result(["value"], [[props[key]]])
        return _result(["key", "value"], [[k, v] for k, v in sorted(props.items())])
    return run


def _describe_table(m: re.Match, schema: str) -> Handler | None:
    _, row = _table(m.group(2), schema)
    if row is None:
        return None
    extended = bool(m.group(1))

    def run() -> QueryResult:
        _view(row)
        dt = delta.open_table(row["catalog"], row["schema"], row["name"])
        meta = dt.metadata()
        rows: list[list[Any]] = [[n, t, None] for n, t, _ in _columns(dt)]
        if meta.partition_columns:
            rows += [["# Partition Information", "", ""], ["# col_name", "data_type", "comment"]] + [[c, t, None] for c, t, _ in _columns(dt) if c in meta.partition_columns]
        if extended:
            props = ", ".join(f"{k}={v}" for k, v in sorted((meta.configuration or {}).items()))
            rows += [["", "", ""], ["# Detailed Table Information", "", ""], ["Catalog", row["catalog"], ""], ["Database", row["schema"], ""], ["Table", row["name"], ""],
                     ["Created Time", _ts_iso(delta._iso(meta.created_time)), ""], ["Type", "EXTERNAL" if row.get("source") == "external" else "MANAGED", ""], ["Provider", "delta", ""],
                     ["Comment", meta.description or "", ""], ["Location", row["path"], ""], ["Table Properties", f"[{props}]", ""]]
        return _result(["col_name", "data_type", "comment"], rows)
    return run


def _show_create(m: re.Match, schema: str) -> Handler | None:
    _, row = _table(m.group(1), schema)
    if row is None:
        return None

    def run() -> QueryResult:
        _view(row)
        dt = delta.open_table(row["catalog"], row["schema"], row["name"])
        meta = dt.metadata()
        cols = ",\n".join(f"  {n} {t.upper()}{'' if nullable else ' NOT NULL'}" for n, t, nullable in _columns(dt))
        text = f"CREATE TABLE {_fqn(row)} (\n{cols})\nUSING delta"
        if meta.partition_columns:
            text += f"\nPARTITIONED BY ({', '.join(meta.partition_columns)})"
        if meta.description:
            text += f"\nCOMMENT '{meta.description.replace(chr(39), chr(39) * 2)}'"
        if meta.configuration:
            text += "\nTBLPROPERTIES (\n" + ",\n".join(f"  '{k}' = '{v.replace(chr(39), chr(39) * 2)}'" for k, v in sorted(meta.configuration.items())) + ")"
        return _result(["createtab_stmt"], [[text]])
    return run


# ---------------------------------------------------------------- maintenance

_OPS = {exp.EQ: "=", exp.NEQ: "!=", exp.GT: ">", exp.GTE: ">=", exp.LT: "<", exp.LTE: "<="}


def _partition_filters(where: str, partitions: list[str]) -> list[tuple[str, str, Any]]:
    """OPTIMIZE ... WHERE: a conjunction of comparisons of a partition column with a literal, as delta-rs takes them."""
    try:
        tree = sqlglot.parse_one(where, into=exp.Condition, read="databricks")
    except sqlglot.errors.SqlglotError as e:
        raise EngineError(f"cannot read the OPTIMIZE ... WHERE condition: {e}") from e
    found: list[tuple[str, str, Any]] = []

    def walk(node: exp.Expression) -> None:
        if isinstance(node, exp.And):
            walk(node.left)
            walk(node.right)
            return
        op = _OPS.get(type(node))
        if op is None or not isinstance(node.left, exp.Column) or not isinstance(node.right, exp.Literal):
            raise EngineError("OPTIMIZE ... WHERE takes comparisons of a partition column with a value, joined with AND")
        col = node.left.name
        if col.lower() not in {p.lower() for p in partitions}:
            raise EngineError(f"OPTIMIZE ... WHERE can only use partition columns; {col} is not one of this table's ({', '.join(partitions) or 'none'})")
        found.append((next(p for p in partitions if p.lower() == col.lower()), op, node.right.name))
    walk(tree)
    return found


def _optimize(m: re.Match, schema: str) -> Handler:
    row = _delta(m.group(1), schema, "OPTIMIZE")
    if m.group(2):
        raise EngineError("OPTIMIZE FULL is not supported here; run OPTIMIZE (optionally with ZORDER BY) instead")
    z_order = [c.strip().strip('"`') for c in m.group(4).split(",") if c.strip()] if m.group(4) else []
    where = m.group(3)

    def run() -> QueryResult:
        filters = _partition_filters(where, list(delta.open_table(row["catalog"], row["schema"], row["name"]).metadata().partition_columns)) if where else None
        metrics = delta.optimize(row["catalog"], row["schema"], row["name"], z_order or None, filters)
        _audit("delta.optimize", row, {"z_order": z_order, "where": where, "sql": True})
        return _result(["path", "metrics"], [[row["path"], json.dumps(delta.jsonable(metrics))]])
    return run


def _vacuum(m: re.Match, schema: str) -> Handler | None:
    _, row = _table(m.group(1), schema)
    if row is None:
        return None  # DuckDB's own VACUUM on a plain table
    options = m.group(2).lower()
    dry = "dry run" in options
    hours = None
    r = re.search(r"retain\s+(\d+)\s+(hours?|days?)", options)
    if r:
        hours = int(r.group(1)) * (24 if r.group(2).startswith("day") else 1)

    def run() -> QueryResult:
        out = delta.vacuum(row["catalog"], row["schema"], row["name"], hours, dry, True)
        if dry:
            return _result(["path"], [[f] for f in out["files"][:1000]])
        _audit("delta.vacuum", row, {"deleted": out["count"], "retention_hours": out["retention_hours"], "sql": True})
        return _result(["path"], [[row["path"]]])
    return run


def _timestamp_literal(expr: str) -> str:
    lit = _STRING.match(expr.strip())
    if not lit:
        from app.lake.sqlrewrite import timestamp_value
        return timestamp_value(expr.strip())  # an expression such as current_timestamp() - INTERVAL 1 DAY
    return lit.group(1).replace("''", "'")


def _restore(m: re.Match, schema: str) -> Handler:
    row = _delta(m.group(1), schema, "RESTORE")
    version = int(m.group(2)) if m.group(2) else None
    stamp = _timestamp_literal(m.group(3)) if m.group(3) else None

    def run() -> QueryResult:
        write_access.read_table_exactly(row["catalog"], row["schema"], row["name"], "Restore")  # it puts back rows a policy may hide from the caller
        out = delta.restore(row["catalog"], row["schema"], row["name"], version, stamp)
        _audit("delta.restore", row, {"restored_to": out["restored_to"], "version": out["version"], "sql": True})
        met = out["metrics"]
        stats = delta.details(row["catalog"], row["schema"], row["name"])
        return _result(["table_size_after_restore", "num_of_files_after_restore", "num_removed_files", "num_restored_files", "removed_files_size", "restored_files_size"],
                       [[stats["size_bytes"], stats["num_files"], met.get("numRemovedFile", 0), met.get("numRestoredFile", 0), met.get("removedFilesSize", 0),
                         met.get("restoredFilesSize", 0)]])
    return run


# ---------------------------------------------------------------- ALTER TABLE

def _split_top(text: str) -> list[str]:
    """Split on commas outside parentheses and quotes."""
    parts, buf, depth, quote = [], [], 0, ""
    for ch in text:
        if quote:
            quote = "" if ch == quote else quote
        elif ch in ("'", '"', "`"):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    parts.append("".join(buf).strip())
    return [p for p in parts if p]


def _unquote(name: str) -> str:
    name = name.strip()
    if len(name) >= 2 and name[0] == name[-1] and name[0] in "\"`":
        return name[1:-1].replace(name[0] * 2, name[0])
    return name


def _properties(text: str) -> dict[str, str]:
    """('a' = 'b', c = 'd') as a dict."""
    inner = text.strip()
    if not (inner.startswith("(") and inner.endswith(")")):
        raise EngineError("TBLPROPERTIES takes a list in parentheses, for example ('delta.enableChangeDataFeed' = 'true')")
    out: dict[str, str] = {}
    for item in _split_top(inner[1:-1]):
        kv = re.match(r"^(?P<k>'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|[\w.\-]+)\s*(?:=\s*)?(?P<v>'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|[\w.\-]+)$", item, re.S)
        if not kv:
            raise EngineError(f"cannot read the property '{item}'; write 'key' = 'value'")
        out[_unquote_value(kv.group("k"))] = _unquote_value(kv.group("v"))
    return out


def _unquote_value(v: str) -> str:
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        return v[1:-1].replace(v[0] * 2, v[0])
    return v


def _column_def(text: str) -> tuple[str, str, bool, str | None]:
    """`name type [NOT NULL] [COMMENT 'x']` as (name, type, not_null, comment); generated, identity and default columns are refused."""
    m = re.match(rf"^({_NAME})\s+(.+)$", text.strip(), re.S)
    if not m:
        raise EngineError(f"cannot read the column definition '{text.strip()}'; write name type")
    rest = m.group(2)
    if re.search(r"\b(generated|default|identity|masks?|primary\s+key|references|constraint)\b", rest, re.I):
        raise EngineError("generated, identity and default columns, column masks and key constraints are not supported on Delta tables here; add a CHECK constraint or compute the value in the query")
    comment = None
    c = re.search(r"\s+comment\s+'((?:[^']|'')*)'\s*$", rest, re.I | re.S)
    if c:
        comment, rest = c.group(1).replace("''", "'"), rest[:c.start()]
    not_null = bool(re.search(r"\s+not\s+null\s*$", rest, re.I))
    rest = re.sub(r"\s+(?:not\s+)?null\s*$", "", rest, flags=re.I)
    return _unquote(m.group(1)), rest.strip(), not_null, comment


def _alter(m: re.Match, schema: str) -> Handler | None:
    _, row = _table(m.group(1), schema)
    if row is None:
        return None  # a plain DuckDB table: DuckDB answers
    action = m.group(2).strip()
    c, s, n = row["catalog"], row["schema"], row["name"]
    low = action.lower()

    def done(out: dict[str, Any], what: str, extra: dict[str, Any] | None = None) -> QueryResult:
        _audit(f"delta.{what}", row, {**(extra or {}), "version": out.get("version"), "sql": True})
        return _result([], [])

    add = re.match(r"^add\s+columns?\s+(if\s+not\s+exists\s+)?(.+)$", action, _FLAGS)
    if add:
        body = add.group(2).strip()
        items = _split_top(body[1:-1] if body.startswith("(") and body.endswith(")") else body)
        defs = [_column_def(i) for i in items]
        for name, _, not_null, _ in defs:
            if not_null:
                raise EngineError(f"column {name} cannot be added as NOT NULL: the rows already in the table would have no value (DELTA_NOT_NULL_COLUMN_NOT_FOUND_IN_STRUCT)")
        if re.search(r"\b(first|after)\s+\w+\s*$", body, re.I):
            raise EngineError("ADD COLUMN ... FIRST or AFTER is not supported: new columns are added at the end")
        return lambda: done(delta.add_columns(c, s, n, [(d[0], d[1]) for d in defs], bool(add.group(1))), "add_column", {"columns": [d[0] for d in defs]})
    setp = re.match(r"^set\s+tblproperties\s*(\(.*\))$", action, _FLAGS)
    if setp:
        props = _properties(setp.group(1))
        return lambda: done({"version": None, **delta.set_properties(c, s, n, props)}, "properties", {"keys": sorted(props)})
    if re.match(r"^unset\s+tblproperties\b", low):
        raise EngineError("UNSET TBLPROPERTIES is not supported here; set the property to its default value with SET TBLPROPERTIES")
    cons = re.match(r"^add\s+constraint\s+(\w+)\s+check\s*\((.*)\)$", action, _FLAGS)
    if cons:
        return lambda: done(delta.add_constraint(c, s, n, cons.group(1), cons.group(2)), "add_constraint", {"constraint": cons.group(1)})
    drop_cons = re.match(r"^drop\s+constraint\s+(if\s+exists\s+)?(\w+)$", action, _FLAGS)
    if drop_cons:
        return lambda: done(delta.drop_constraint(c, s, n, drop_cons.group(2), bool(drop_cons.group(1))), "drop_constraint", {"constraint": drop_cons.group(2)})
    ren_col = re.match(rf"^rename\s+column\s+({_NAME})\s+to\s+({_NAME})$", action, _FLAGS)
    if ren_col:
        old, new = _unquote(ren_col.group(1)), _unquote(ren_col.group(2))
        return lambda: done(delta.change_columns(c, s, n, rename={old: new}), "rename_column", {"column": old, "new_name": new})
    drop_col = re.match(r"^drop\s+columns?\s+(if\s+exists\s+)?\(?(.+?)\)?$", action, _FLAGS)
    if drop_col:
        names = [_unquote(x) for x in _split_top(drop_col.group(2))]
        return lambda: done(delta.change_columns(c, s, n, drop=names), "drop_column", {"columns": names})
    ren = re.match(rf"^rename\s+to\s+({_NAME})$", action, _FLAGS)
    if ren:
        new = _unquote(ren.group(1).split(".")[-1])

        def rename() -> QueryResult:
            delta.rename(c, s, n, new)
            _audit("delta.rename", row, {"new_name": new, "sql": True})
            return _result([], [])
        return rename
    not_null = re.match(rf"^(?:alter|change)\s+(?:column\s+)?({_NAME})\s+(set|drop)\s+not\s+null$", action, _FLAGS)
    if not_null:
        col, setting = _unquote(not_null.group(1)), not_null.group(2).lower() == "set"
        change = delta.set_not_null if setting else delta.drop_not_null
        return lambda: done(change(c, s, n, col), "set_not_null" if setting else "drop_not_null", {"column": col})
    retype = re.match(rf"^(?:alter|change)\s+column\s+({_NAME})\s+(?:set\s+data\s+)?type\s+(.+)$", action, _FLAGS)
    if retype:
        col, new_type = _unquote(retype.group(1)), retype.group(2).strip()
        return lambda: done(delta.change_columns(c, s, n, retype={col: new_type}), "widen_column", {"column": col, "type": new_type})
    raise EngineError(f"ALTER TABLE {action.split()[0] if action else ''} is not supported on a Delta table here. Supported: ADD COLUMNS, RENAME COLUMN, DROP COLUMN, "
                      "SET TBLPROPERTIES, ADD CONSTRAINT ... CHECK, DROP CONSTRAINT, ALTER COLUMN ... SET NOT NULL, ALTER COLUMN ... DROP NOT NULL, ALTER COLUMN ... TYPE (wider types only), RENAME TO")


# ---------------------------------------------------------------- MERGE INTO

def _assign(clause: exp.Expression) -> dict[str, str]:
    out: dict[str, str] = {}
    for e in clause.expressions:
        if not isinstance(e, exp.EQ) or not isinstance(e.left, exp.Column):
            raise EngineError("SET takes column = expression pairs")
        out[e.left.name] = e.right.sql("duckdb")
    return out


def _merge(text: str, schema: str) -> Handler | None:
    try:
        tree = sqlglot.parse_one(text.strip().rstrip(";"), read="duckdb")
    except sqlglot.errors.SqlglotError:
        return None
    if not isinstance(tree, exp.Merge) or not isinstance(tree.this, exp.Table):
        return None
    row = delta._registered(tree.this, schema)
    if row is None:
        return None  # DuckDB answers
    using = tree.args.get("using")
    if isinstance(using, exp.Table):
        source, source_alias = f"select * from {using.copy().sql('duckdb')}", using.alias or using.name
    elif isinstance(using, exp.Subquery):
        source, source_alias = f"select * from ({using.this.sql('duckdb')}) as __merge_source", using.alias or "s"
    else:
        raise EngineError("MERGE INTO ... USING takes a table or a (SELECT ...) with an alias")
    target_alias = tree.this.alias or tree.this.name
    if source_alias.lower() == target_alias.lower():
        raise EngineError("the target and the source of a MERGE need different names; alias one of them")
    matched: list[dict] = []
    not_matched: list[dict] = []
    by_source: list[dict] = []
    for w in tree.args["whens"].expressions:
        then = w.args["then"]
        cond = w.args["condition"].sql("duckdb") if w.args.get("condition") is not None else None
        if w.args.get("matched"):
            if isinstance(then, exp.Var) and then.name.upper() == "DELETE":
                matched.append({"action": "delete", "condition": cond})
            elif isinstance(then, exp.Update):
                star = bool(then.expressions) and isinstance(then.expressions[0], exp.Star)
                matched.append({"action": "update_all", "condition": cond} if star else {"action": "update", "set": _assign(then), "condition": cond})
            else:
                raise EngineError("WHEN MATCHED takes UPDATE SET or DELETE")
        elif w.args.get("source"):
            if isinstance(then, exp.Var) and then.name.upper() == "DELETE":
                by_source.append({"action": "delete", "condition": cond})
            elif isinstance(then, exp.Update):
                by_source.append({"action": "update", "set": _assign(then), "condition": cond})
            else:
                raise EngineError("WHEN NOT MATCHED BY SOURCE takes UPDATE SET or DELETE")
        else:
            if not isinstance(then, exp.Insert):
                raise EngineError("WHEN NOT MATCHED takes INSERT")
            if isinstance(then.this, exp.Star):
                not_matched.append({"action": "insert_all", "condition": cond})
            else:
                names = [c.name for c in (then.this.expressions if then.this is not None else [])]
                values = [v.sql("duckdb") for v in (then.expression.expressions if then.expression is not None else [])]
                if not names or len(names) != len(values):
                    raise EngineError("INSERT needs a column list and the same number of values, or INSERT *")
                not_matched.append({"action": "insert", "set": dict(zip(names, values)), "condition": cond})
    predicate = tree.args["on"].sql("duckdb")

    def run() -> QueryResult:
        write_access.read_table_exactly(row["catalog"], row["schema"], row["name"], "Merge")  # the rewrite reads and writes whole files
        out = delta.merge(row["catalog"], row["schema"], row["name"], source_query=source, predicate=predicate, when_matched=matched, when_not_matched=not_matched,
                          when_not_matched_by_source=by_source, evolve_schema=False, source_alias=source_alias, target_alias=target_alias)
        met = out["metrics"]
        upd, dele, ins = met.get("num_target_rows_updated", 0), met.get("num_target_rows_deleted", 0), met.get("num_target_rows_inserted", 0)
        return _result(["num_affected_rows", "num_updated_rows", "num_deleted_rows", "num_inserted_rows"], [[upd + dele + ins, upd, dele, ins]])
    return run


# ---------------------------------------------------------------- CREATE TABLE

def _paren(text: str, at: int) -> tuple[str, int]:
    """The text inside the parentheses that open at `at`, and the index after the closing one."""
    depth, quote = 0, ""
    for i in range(at, len(text)):
        ch = text[i]
        if quote:
            quote = "" if ch == quote else quote
        elif ch in ("'", '"', "`"):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[at + 1:i], i + 1
    raise EngineError("a parenthesis is not closed")


def _create(text: str, schema: str) -> Handler | None:
    head = _CREATE.match(text)
    if head is None:
        return None
    rest = text[head.end():].strip().rstrip(";").strip()
    cols: list[tuple[str, str, bool, str | None]] = []
    checks: list[tuple[str, str]] = []
    if rest.startswith("("):
        inner, end = _paren(rest, 0)
        rest = rest[end:].strip()
        for item in _split_top(inner):
            ck = re.match(r"^constraint\s+(\w+)\s+check\s*\((.*)\)$", item, _FLAGS)
            if ck:
                checks.append((ck.group(1), ck.group(2)))
            else:
                cols.append(_column_def(item))
    using = False
    partition_by: list[str] = []
    comment: str | None = None
    props: dict[str, str] = {}
    clone: tuple[str, str | None, str | None] | None = None
    query: str | None = None
    while rest:
        kw = re.match(r"^(using\s+delta\b|partitioned\s+by\b|comment\b|tblproperties\b|(?:shallow\s+|deep\s+)?clone\b|as\b|location\b|cluster\s+by\b|using\b)", rest, re.I)
        if kw is None:
            return None  # not a statement this module knows: DuckDB reports its own syntax error
        word = re.sub(r"\s+", " ", kw.group(1).lower())
        rest = rest[kw.end():].strip()
        if word == "using delta":
            using = True
        elif word == "using":
            return None  # parquet, csv ...: not Delta
        elif word == "partitioned by":
            inner, end = _paren(rest, 0)
            partition_by = [_unquote(p.split()[0]) for p in _split_top(inner)]
            rest = rest[end:].strip()
        elif word == "comment":
            lit = re.match(r"^'((?:[^']|'')*)'", rest, re.S)
            if not lit:
                raise EngineError("COMMENT takes a quoted string")
            comment, rest = lit.group(1).replace("''", "'"), rest[lit.end():].strip()
        elif word == "tblproperties":
            inner, end = _paren(rest, 0)
            props, rest = _properties(f"({inner})"), rest[end:].strip()
        elif word.endswith("clone"):
            src = re.match(rf"^({_NAME})\s*", rest)
            if not src:
                raise EngineError("CLONE needs the name of the table to copy")
            rest = rest[src.end():].strip()
            ver = re.match(r"^(?:version\s+as\s+of\s+(\d+)|timestamp\s+as\s+of\s+('(?:[^']|'')*'))\s*", rest, re.I)
            if ver:
                rest = rest[ver.end():].strip()
            clone = (src.group(1), ver.group(1) if ver else None, _timestamp_literal(ver.group(2)) if ver and ver.group(2) else None)
            using = True
        elif word == "as":
            query = rest
            rest = ""
        else:
            raise EngineError(f"{word.upper()} is not supported when creating a Delta table here; a managed table lives in the workspace lake")
    if not using:
        return None
    name_tbl = sqlglot.parse_one(f"select * from {head.group(3)}", read="databricks").find(exp.Table)
    c, s, n = (name_tbl.catalog or DEFAULT_CATALOG), (name_tbl.db or schema), name_tbl.name
    replace, ine = bool(head.group(1)), bool(head.group(2))
    if not (query or clone or cols):
        raise EngineError("give the table columns, AS SELECT ..., or CLONE")

    def create() -> QueryResult:
        if registry.get(c, s, n) and ine and not replace:
            return _result(["num_affected_rows"], [[0]])
        try:
            if clone is not None:
                return _clone(c, s, n, clone, props, comment, replace, schema)
            if query is not None:
                out = delta.create_from_query(c, s, n, query, partition_by=partition_by or None, description=comment, properties=props or None, source="sql", replace=replace)
            else:
                undeclared = [p for p in partition_by if p.lower() not in {d[0].lower() for d in cols}]
                if undeclared:
                    raise EngineError(f"PARTITIONED BY names a column the table does not have: {', '.join(undeclared)}")
                out = delta.create_empty(c, s, n, [(d[0], d[1]) for d in cols], partition_by=partition_by or None, description=comment,
                                         not_null=[d[0] for d in cols if d[2]], properties=props or None)
            for cname, expr in checks:
                delta.add_constraint(c, s, n, cname, expr)
        except (LookupError, FileExistsError) as e:
            raise EngineError(str(e)) from e
        return _result(["fqn", "version"], [[out["fqn"], out["version"]]])
    return create


def _clone(c: str, s: str, n: str, clone: tuple[str, str | None, str | None], props: dict[str, str], comment: str | None, replace: bool, schema: str) -> QueryResult:
    """CREATE TABLE ... [SHALLOW | DEEP] CLONE: a new, independent Delta table with the source's rows, schema, partitioning and properties. A shallow clone here is a full copy
    (delta-rs cannot reference another table's files), so it also survives a VACUUM of the source."""
    src_name, version, stamp = clone
    row = _delta(src_name, schema, "CLONE")
    write_access.read_table_exactly(row["catalog"], row["schema"], row["name"], "Clone")
    dt = delta.open_table(row["catalog"], row["schema"], row["name"])
    target = delta.resolve_target(dt, int(version) if version is not None else None, stamp)
    at = "" if target is None else f" VERSION AS OF {target}"
    meta = dt.metadata()
    stats = delta.details(row["catalog"], row["schema"], row["name"])
    delta.create_from_query(c, s, n, f"select * from {delta._q(row['catalog'], row['schema'], row['name'])}{at}", partition_by=list(meta.partition_columns) or None,
                                  description=comment if comment is not None else meta.description, properties={**(meta.configuration or {}), **props} or None, source="clone", replace=replace)
    _audit("delta.clone", {"catalog": c, "schema": s, "name": n}, {"source": _fqn(row), "version": target, "sql": True})
    return _result(["source_table_size", "source_num_of_files", "num_removed_files", "num_copied_files", "removed_files_size", "copied_files_size"],
                   [[stats["size_bytes"], stats["num_files"], 0, stats["num_files"], 0, stats["size_bytes"]]])


# ---------------------------------------------------------------- table_changes

def _bound(arg: str) -> int | str:
    """A table_changes version (digits) or timestamp (a quoted string, read as UTC)."""
    return arg[1:-1].replace("''", "'") if arg.startswith("'") else int(arg)


def table_changes(statement: str, schema: str, row_limit: int) -> QueryResult | None:
    """`SELECT ... FROM table_changes('catalog.schema.table', start [, end])`: the change data feed as a relation, with _change_type, _commit_version and _commit_timestamp.
    Each call is read (exactly: no policy may apply to the caller) into an Arrow table that the rest of the statement queries; None when the text has no such call."""
    calls = list(_CHANGES.finditer(statement))
    if not calls:
        return None
    from app.engines.duckdb_engine import DuckDBEngine, duckdb_lock

    frames: dict[str, pa.Table] = {}
    pieces, last = [], 0
    for i, m in enumerate(calls):
        name = f"__table_changes_{i}"
        _, row = _table(m.group(1).replace("''", "'"), schema)
        if row is None:
            raise EngineError(f"{m.group(1)} is not a Delta table, so table_changes does not apply to it")
        write_access.read_table_exactly(row["catalog"], row["schema"], row["name"], "The change feed")
        frames[name] = delta.changes_table(row["catalog"], row["schema"], row["name"], _bound(m.group(2)), _bound(m.group(3)) if m.group(3) else None)
        pieces += [statement[last:m.start()], name]
        last = m.end()
    sql = "".join(pieces) + statement[last:]
    try:
        import duckdb
        with duckdb_lock(), DuckDBEngine._connect() as con, DuckDBEngine._guarded(con):
            for name, tbl in frames.items():
                con.register(name, tbl)
            cur = con.execute(sql)
            if cur.description is None:
                return _result([], [])
            cols = [d[0] for d in cur.description]
            rows = cur.fetchmany(row_limit + 1)
    except duckdb.Error as e:
        raise EngineError(str(e)) from e
    return QueryResult(cols, [list(r) for r in rows[:row_limit]], len(rows) > row_limit)


# ---------------------------------------------------------------- entry

_OWN = (_HISTORY, _DETAIL, _SHOW_PROPS, _SHOW_CREATE, _OPTIMIZE, _VACUUM, _RESTORE)


def owns(text: str) -> bool:
    """True for a statement DuckDB has no form of that `statement` runs itself (DESCRIBE HISTORY and DETAIL, SHOW TBLPROPERTIES, SHOW CREATE TABLE, OPTIMIZE, VACUUM, RESTORE):
    its handler asks the resolver for the privilege it needs on the table (SELECT, MODIFY), so the SQL path's own table access check has nothing to add. Text that is not
    one of these never reaches a handler."""
    return any(p.match(text) for p in _OWN)


def statement(text: str, schema: str) -> Handler | None:
    """A callable that runs `text` as the Databricks Delta statement it is, or None when it is not one (or names a table that is not a Delta table)."""
    head = text.lstrip()[:12].lower()
    if head.startswith("describe") or head.startswith("desc "):
        for pattern, build in ((_HISTORY, _describe_history), (_DETAIL, _describe_detail)):
            m = pattern.match(text)
            if m:
                return build(m, schema)
        m = _DESCRIBE.match(text)
        return _describe_table(m, schema) if m else None
    table = (("show", _SHOW_PROPS, _show_properties), ("show", _SHOW_CREATE, _show_create), ("optimize", _OPTIMIZE, _optimize), ("vacuum", _VACUUM, _vacuum),
             ("restore", _RESTORE, _restore), ("alter", _ALTER, _alter))
    for first, pattern, build in table:
        if head.startswith(first):
            m = pattern.match(text)
            if m:
                return build(m, schema)
    if _MERGE.match(text):
        return _merge(text, schema)
    if head.startswith("create"):
        return _create(text, schema)
    return None
