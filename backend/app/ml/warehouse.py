# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read warehouse tables into pandas for training and feature export, with column types normalised."""
from decimal import Decimal
from typing import Any, Callable

import pandas as pd

from app.engines import EngineError, engine_names, get_engine

_NUMERIC_HINTS = ("decimal", "numeric", "float", "double", "real", "number", "money")
_INT_HINTS = ("int", "serial")


def quote(engine: str, ident: str) -> str:
    q = "`" if engine == "spark" else '"'
    return q + ident.replace(q, q * 2) + q


def kind_of(type_name: str) -> str:
    """Coarse category of a SQL type: int, float, bool, timestamp, date, string or other."""
    t = type_name.lower()
    if t.startswith("bool"):
        return "bool"
    if "timestamp" in t or t.startswith("datetime"):
        return "timestamp"
    if t == "date":
        return "date"
    if any(h in t for h in _INT_HINTS) and "interval" not in t and "point" not in t:
        return "int"
    if any(h in t for h in _NUMERIC_HINTS):
        return "float"
    if any(h in t for h in ("char", "text", "string", "uuid", "enum")):
        return "string"
    return "other"


def catalog(engine: str | None, sees: Callable[[str], bool]) -> dict[str, Any]:
    """Every schema with its tables and typed columns, for pickers. `sees(fqn)` says whether the caller may see a schema (`catalog.schema`) or a table
    (`catalog.schema.table`); only what they may see is listed."""
    eng = get_engine(engine)
    from app.routers.catalog import HIDDEN_CATALOGS  # noqa: PLC0415 - one list of engine-internal catalogs for the whole app

    hidden = HIDDEN_CATALOGS.get(eng.name, set())
    places = [s for s in eng.schemas() if s["catalog"] not in hidden]
    out: list[dict[str, Any]] = []
    for schema in dict.fromkeys(s["schema"] for s in places):
        homes = [s["catalog"] for s in places if s["schema"] == schema and sees(f"{s['catalog']}.{schema}")]
        tables = []
        for t in eng.tables(schema) if homes else []:
            if not any(sees(f"{c}.{schema}.{t['name']}") for c in homes):
                continue
            cols = [{**c, "kind": kind_of(c["type"])} for c in eng.columns(schema, t["name"])]
            tables.append({"name": t["name"], "type": t["type"], "columns": cols})
        if tables:
            out.append({"schema": schema, "tables": tables})
    return {"engine": eng.name, "engines": engine_names(), "schemas": out}


def fetch_frame(engine: str | None, schema: str, table: str, columns: list[str] | None = None, limit: int = 200_000) -> pd.DataFrame:
    eng = get_engine(engine)
    types = {c["name"]: c["type"] for c in eng.columns(schema, table)}
    if not types:
        raise EngineError(f"table {schema}.{table} not found or has no columns")
    wanted = columns or list(types)
    missing = [c for c in wanted if c not in types]
    if missing:
        raise EngineError(f"unknown column(s) in {schema}.{table}: {', '.join(missing)}")
    sel = ", ".join(quote(eng.name, c) for c in wanted)
    res = eng.execute(f"select {sel} from {quote(eng.name, schema)}.{quote(eng.name, table)}", row_limit=limit)
    df = pd.DataFrame(res.rows, columns=res.columns)
    for c in wanted:
        df[c] = _normalise(df[c], kind_of(types[c]))
    return df


def _normalise(s: pd.Series, kind: str) -> pd.Series:
    if kind in ("int", "float"):
        s = s.map(lambda v: float(v) if isinstance(v, Decimal) else v)
        s = pd.to_numeric(s, errors="coerce")
        if kind == "int" and not s.isna().any():
            return s.astype("int64")
        return s.astype("float64")
    if kind in ("timestamp", "date"):
        return pd.to_datetime(s, utc=True, errors="coerce")
    if kind == "bool":
        return s.astype("boolean") if s.isna().any() else s.astype(bool)
    return s.astype("object").where(s.notna(), None).map(lambda v: v if v is None or isinstance(v, str) else str(v))
