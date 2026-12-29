# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The tables the Learn courses query (`warehouse.main.sales_transactions`, `raw_orders`, `customer_orders` and the rest of the tutorial project).

A fresh workspace has none of them, so a lesson's Run answered "Table ... does not exist". `status` says which are missing and `load` makes them, the way the catalog
router makes a table: as the person who asked (CAN_EDIT on the schema, the owner recorded, an audit row), only the ones that are missing, never over a table that is
already there. Calling it again changes nothing. The three seed tables are filled from the CSV files of the repository's dbt project (`backend/dbt_project/seeds`), the
other five from the same SQL as the dbt models, so a later `dbt seed` and `dbt run` rebuild exactly these names.
"""
from __future__ import annotations

import csv
import threading
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from app.engines import EngineError, get_engine
from app.governance.rewrite import DataPolicyDenied
from app.paths import BACKEND_ROOT

SCHEMA = "main"
ENGINE = "duckdb"
SEEDS = BACKEND_ROOT / "dbt_project" / "seeds"
_LOCK = threading.Lock()


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[tuple[str, str], ...]
    sql: str | None = None  # the select that fills a table built from other tables; None for a table filled from its CSV file


TABLES: tuple[Table, ...] = (
    Table("sales_transactions", (("id", "INTEGER"), ("franchise", "VARCHAR"), ("product", "VARCHAR"), ("quantity", "INTEGER"), ("unit_price", "DOUBLE"))),
    Table("raw_customers", (("customer_id", "INTEGER"), ("full_name", "VARCHAR"), ("region", "VARCHAR"), ("signed_up_at", "TIMESTAMP"))),
    Table("raw_orders", (("order_id", "INTEGER"), ("customer_id", "INTEGER"), ("status", "VARCHAR"), ("amount", "DOUBLE"), ("ordered_at", "TIMESTAMP"))),
    Table("sales_by_franchise", (("franchise", "VARCHAR"), ("revenue", "DOUBLE")),
          "select franchise, sum(quantity * unit_price) from {sales_transactions} group by franchise"),
    Table("stg_customers", (("customer_id", "INTEGER"), ("customer_name", "VARCHAR"), ("region", "VARCHAR"), ("signed_up_at", "TIMESTAMP")),
          "select customer_id, full_name, region, signed_up_at from {raw_customers}"),
    Table("stg_orders", (("order_id", "INTEGER"), ("customer_id", "INTEGER"), ("status", "VARCHAR"), ("amount", "DECIMAL(18,2)"), ("ordered_at", "TIMESTAMP")),
          "select order_id, customer_id, status, round(cast(amount as decimal(18, 2)), 2), ordered_at from {raw_orders} where amount >= 0"),
    Table("customer_orders", (("customer_id", "INTEGER"), ("customer_name", "VARCHAR"), ("region", "VARCHAR"), ("completed_orders", "BIGINT"),
                              ("lifetime_value", "DECIMAL(38,2)"), ("first_order_at", "TIMESTAMP"), ("last_order_at", "TIMESTAMP")),
          "select c.customer_id, c.customer_name, c.region, coalesce(p.completed_orders, 0), coalesce(p.lifetime_value, 0), p.first_order_at, p.last_order_at "
          "from {stg_customers} as c left join (select customer_id, count(*) as completed_orders, sum(amount) as lifetime_value, min(ordered_at) as first_order_at, "
          "max(ordered_at) as last_order_at from {stg_orders} where status = 'completed' group by customer_id) as p using (customer_id)"),
    Table("revenue_by_region", (("region", "VARCHAR"), ("customers", "BIGINT"), ("completed_orders", "BIGINT"), ("revenue", "DECIMAL(38,2)")),
          "select region, count(distinct customer_id), sum(completed_orders), sum(lifetime_value) from {customer_orders} group by region"),
)


def table_names() -> list[str]:
    return [t.name for t in TABLES]


def _q(*parts: str) -> str:
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


def _lit(v: str, sql_type: str) -> str:
    if v == "":
        return "NULL"
    if sql_type in ("INTEGER", "DOUBLE"):
        return str(int(v) if sql_type == "INTEGER" else float(v))
    return "'" + v.replace("'", "''") + "'"


def _catalog(eng: Any) -> str:
    from app.routers import catalog as cr

    return str(cr._scalar(eng, "select current_database()"))


def _have(eng: Any, cat: str) -> set[str]:
    from app.routers import catalog as cr

    return {t["name"] for t in cr._inventory(eng, True).get(cat, {}).get(SCHEMA, [])}


def status() -> dict[str, Any]:
    """`missing` are the tutorial tables that do not exist yet (by name: a table of that name made by someone else counts as present and is never touched)."""
    eng = get_engine(ENGINE)
    have = _have(eng, _catalog(eng))
    missing = [t.name for t in TABLES if t.name not in have]
    return {"loaded": not missing, "missing": missing, "tables": [t.name for t in TABLES]}


def load(principal: dict[str, Any]) -> dict[str, Any]:
    """Create the missing tables as `principal`; the 403 of the catalog router (no CAN_EDIT on the schema) leaves nothing behind. Returns the names made."""
    from app.routers import catalog as cr

    eng = get_engine(ENGINE)
    cat = _catalog(eng)
    with _LOCK:
        todo = [t for t in TABLES if t.name not in _have(eng, cat)]
        if todo and not SEEDS.is_dir():
            raise HTTPException(status_code=409, detail="The tutorial files are missing from this installation.")
        created: list[str] = []
        try:
            for t in todo:
                cr.table_create(cr.NewTable(catalog=cat, schema=SCHEMA, name=t.name, columns=[cr.NewColumn(name=n, type=ty) for n, ty in t.columns]), ENGINE, principal)
                created.append(t.name)
                if t.sql is None:
                    with open(SEEDS / f"{t.name}.csv", newline="", encoding="utf-8") as f:
                        reader = csv.reader(f)
                        next(reader)  # the header
                        rows = [[_lit(v, ty if ty in ("INTEGER", "DOUBLE") else "VARCHAR") for v, (_, ty) in zip(r, t.columns)] for r in reader]
                    values = ", ".join("(" + ", ".join(r) + ")" for r in rows)
                    sql = f"insert into {_q(cat, SCHEMA, t.name)} values {values}"
                else:
                    sql = f"insert into {_q(cat, SCHEMA, t.name)} " + t.sql.format(**{x.name: _q(cat, SCHEMA, x.name) for x in TABLES})
                eng.execute(sql, 100000)
        except (DataPolicyDenied, EngineError, HTTPException, OSError, ValueError, StopIteration) as e:
            for name in created:  # a failed load leaves no half filled table behind: the next call starts again
                try:
                    eng.execute(f"drop table if exists {_q(cat, SCHEMA, name)}", 1)
                except EngineError:
                    pass
            if isinstance(e, HTTPException):
                raise
            code = 403 if isinstance(e, DataPolicyDenied) else 400 if isinstance(e, EngineError) else 409
            raise HTTPException(status_code=code, detail=str(e) or "The tutorial files cannot be read.") from e
    return {"created": created, **status()}
