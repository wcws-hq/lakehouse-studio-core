# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Builds the schema context a model needs to write SQL: columns and types, sample values, dbt descriptions."""
import re
import threading
import time
from typing import Any, Callable

from app import dbtmeta
from app.auth import rbac
from app.engines import EngineError, get_engine
from app.engines.base import quote_ident, quote_string
from app.ai.governance import datarules, effective
from app.governance import write_access
from app.governance.context import cache_scope, current_principal

HIDDEN_CATALOGS = {"duckdb": {"system", "temp"}}
INTERNAL_SCHEMAS = {"information_schema", "pg_catalog"}
_TTL = 120
_cache: dict[tuple, tuple[float, str]] = {}
_lock = threading.Lock()
_WORD = re.compile(r"[a-z0-9]+")


def quote(engine: str, ident: str) -> str:
    return quote_ident(ident, engine)


def _may(level: str) -> Callable[[str, str], bool]:
    """`(kind, fqn) -> bool`: does the person this runs for (the request's, the agent's) hold `level` on the catalog, schema or table. Memoized by the resolver."""
    pid = current_principal().get("id")
    return lambda kind, fqn: bool(pid) and rbac.can_object(pid, kind, fqn, level)


def _located(engine: str, schema: str | None = None, table: str | None = None) -> list[tuple[str, str, str, str]]:
    """(catalog, schema, table, type) of every user table and view, or of the tables named `table` in `schema`: the catalog is what table grants are made on.
    An engine with no information_schema lists each schema's tables under every catalog that has the schema."""
    eng = get_engine(engine)
    hidden = HIDDEN_CATALOGS.get(engine, set())
    lit = lambda s: quote_string(s, engine)
    where = "".join([f" and table_schema = {lit(schema)}" if schema is not None else "", f" and table_name = {lit(table)}" if table is not None else ""])
    try:
        rows = eng.execute("select table_catalog, table_schema, table_name, table_type from information_schema.tables "
                           f"where table_schema not in ('information_schema','pg_catalog'){where} order by 2, 3, 1", 1_000_000).rows
        return [(c, s, t, ty) for c, s, t, ty in rows if c not in hidden]
    except EngineError:
        catalogs: dict[str, list[str]] = {}
        for s in eng.schemas():
            if s["schema"] not in INTERNAL_SCHEMAS and s.get("catalog") not in hidden and schema in (None, s["schema"]):
                catalogs.setdefault(s["schema"], []).append(s["catalog"])
        return [(c, sch, t["name"], t["type"]) for sch, cs in sorted(catalogs.items()) for t in eng.tables(sch) if table in (None, t["name"]) for c in cs]


def may_see(engine: str, schema: str, table: str, level: str = "CAN_VIEW") -> bool:
    """Whether the person holds `level` on the table `schema.table`, in every catalog that has one by that name (a name without a catalog can mean any of them)."""
    may = _may(level)
    found = _located(engine, schema, table)
    return bool(found) and all(may("table", f"{c}.{s}.{t}") for c, s, t, _ in found)


def require_unrestricted(engine: str, schema: str, table: str, what: str) -> None:
    """Raises `DataPolicyDenied` unless the person may SELECT the table in every catalog that has one by that name and no row filter or column mask applies to them: for code that
    keeps the rows of the table in shared content (a search index) and so cannot apply a person's policy when someone else reads it."""
    for catalog, sch, name, _ in _located(engine, schema, table):
        write_access.read_table_exactly(catalog, sch, name, what, engine=engine)


def visible_schemas(engine: str) -> list[dict[str, str]]:
    """Every user schema as {catalog, schema} that the person may see (BROWSE, or a grant inside it)."""
    hidden = HIDDEN_CATALOGS.get(engine, set())
    may = _may("CAN_VIEW")
    return [s for s in get_engine(engine).schemas()
            if s["schema"] not in INTERNAL_SCHEMAS and s.get("catalog") not in hidden and may("schema", f"{s['catalog']}.{s['schema']}")]


def visible_columns(engine: str, schema: str, table: str) -> list[dict[str, str]]:
    """The columns of one table, or none when it does not exist or the person may not see it (the two look alike)."""
    return get_engine(engine).columns(schema, table) if may_see(engine, schema, table) else []


def list_tables(engine: str) -> list[dict[str, str]]:
    """Every user table and view the person may see, as {schema, name, type}."""
    may = _may("CAN_VIEW")
    allowed: dict[tuple[str, str], bool] = {}
    types: dict[tuple[str, str], str] = {}
    for cat, schema, name, ttype in _located(engine):
        allowed[(schema, name)] = allowed.get((schema, name), True) and may("table", f"{cat}.{schema}.{name}")
        types[(schema, name)] = "VIEW" if "VIEW" in ttype.upper() else "TABLE"
    return [{"schema": s, "name": n, "type": types[(s, n)]} for (s, n), ok in allowed.items() if ok]


def catalogs_for(engine: str, schemas: set[str]) -> set[str]:
    hidden = HIDDEN_CATALOGS.get(engine, set())
    return {s["catalog"].lower() for s in get_engine(engine).schemas() if s["schema"] in schemas and s.get("catalog") not in hidden}


def _dbt_descriptions(engine: str, schema: str, table: str) -> tuple[str, dict[str, str]]:
    try:
        g = dbtmeta.load_graph()
    except dbtmeta.ManifestError:
        return "", {}
    suffix = f".{schema}.{table}".lower()
    for fqn, uid in g.by_fqn.items():
        if fqn.lower().endswith(suffix):
            cols = {name: (c.get("description") or "") for name, c in g.columns_of(uid).items() if c.get("description")}
            return g.nodes[uid]["description"], cols
    return "", {}


def _is_text(sql_type: str) -> bool:
    return any(k in sql_type.upper() for k in ("CHAR", "TEXT", "STRING"))


def _fmt(v: Any) -> str:
    s = str(v)
    return s if len(s) <= 40 else s[:37] + "..."


def table_block(engine: str, schema: str, table: str, *, samples: bool = True) -> str:
    eng = get_engine(engine)
    cols = visible_columns(engine, schema, table)
    if not cols:
        raise EngineError(f"{schema}.{table} does not exist or has no columns")
    policy = effective.resolve()
    skip = datarules.excluded(policy, datarules.column_meta([(schema, table)]))  # columns tagged pii.* or masked for this person stay out of the prompt
    cols = [c for c in cols if c["name"].lower() not in skip]
    desc, col_desc = _dbt_descriptions(engine, schema, table)
    lines = [f"TABLE {schema}.{table}" + (f"  -- {desc}" if desc else "")]
    sample_values: dict[str, list[str]] = {}
    rows: list[list[Any]] = []
    if samples and may_see(engine, schema, table, "CAN_READ"):  # a table the person may only browse is described without its values
        target = f"{quote(engine, schema)}.{quote(engine, table)}"
        try:
            res = eng.execute(f"select * from {target} limit 3", 3)
            keep = [i for i, n in enumerate(res.columns) if str(n).lower() not in skip]
            _, rows, _ = datarules.apply_data_rules(policy, [res.columns[i] for i in keep], [[r[i] for i in keep] for r in res.rows], {})
            for c in [c for c in cols if _is_text(c["type"])][:4]:
                r = eng.execute(f"select distinct {quote(engine, c['name'])} from {target} where {quote(engine, c['name'])} is not null limit 6", 6)
                sample_values[c["name"]] = [_fmt(x[0]) for x in r.rows]
        except EngineError:
            pass  # samples are a hint; the columns alone are enough to write SQL
    for c in cols:
        extra = []
        if col_desc.get(c["name"]):
            extra.append(col_desc[c["name"]])
        if sample_values.get(c["name"]):
            extra.append("e.g. " + ", ".join(repr(v) for v in sample_values[c["name"]]))
        lines.append(f"  - {c['name']} {c['type']}" + (f"  -- {'; '.join(extra)}" if extra else ""))
    if rows:
        lines.append("  sample rows: " + " | ".join("(" + ", ".join(_fmt(v) for v in r) + ")" for r in rows))
    return "\n".join(lines)


def schema_context(engine: str, tables: list[tuple[str, str]], *, samples: bool = True) -> str:
    """Text description of the given (schema, table) pairs, cached briefly because it needs several queries."""
    flags = tuple(sorted((c, tuple(sorted(f))) for c, f in datarules.column_meta(tables).items()))  # a pii.* tag or a mask added after this was cached takes effect at once
    key = (engine, tuple(tables), samples, cache_scope(), datarules.fingerprint(), flags)  # sample rows are masked per principal and per policy, so entries must not be shared
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _TTL:
            return hit[1]
    text = "\n\n".join(table_block(engine, s, t, samples=samples) for s, t in tables)
    with _lock:
        _cache[key] = (now, text)
    return text


def rank_tables(engine: str, prompt: str, limit: int = 12) -> list[tuple[str, str]]:
    """Pick the tables most related to a prompt by word overlap with table and column names."""
    every = list_tables(engine)
    if len(every) <= limit:
        return [(t["schema"], t["name"]) for t in every]
    words = set(_WORD.findall(prompt.lower()))
    scored = []
    for t in every:
        names = set(_WORD.findall(t["name"].lower()))
        try:
            names |= {w for c in get_engine(engine).columns(t["schema"], t["name"]) for w in _WORD.findall(c["name"].lower())}
        except EngineError:
            pass
        scored.append((len(words & names), t))
    scored.sort(key=lambda x: -x[0])
    return [(t["schema"], t["name"]) for _, t in scored[:limit]]
