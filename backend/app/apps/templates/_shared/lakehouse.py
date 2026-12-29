# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Lakehouse Studio helper for this app. Standard library only (urllib).

The warehouse file can only be opened by one process, so apps never open it themselves. They send SQL to the
Lakehouse Studio API, which runs it on the default engine and records it in Query history as source "App".

    import lakehouse
    result = lakehouse.query("select * from sales_by_franchise", row_limit=100)
    result.columns, result.rows            # plain lists
    result.to_records()                    # list of dicts
    result.to_dataframe()                  # pandas DataFrame (pandas is installed in the backend environment)
    lakehouse.tables()                     # table and view names in the main schema
    lakehouse.table_rows("customer_orders", limit=50)

Environment set by Lakehouse Studio when the app starts: LAKEHOUSE_API_URL, LAKEHOUSE_APP_ID,
LAKEHOUSE_APP_NAME, LAKEHOUSE_APP_PORT and LAKEHOUSE_BASE_PATH, plus the variables on the Environment tab.
Each resource on the Resources tab adds LAKEHOUSE_RESOURCE_<KEY> (the id of the chosen object) and
LAKEHOUSE_RESOURCE_<KEY>_PERMISSION. With a SQL warehouse resource, query() runs on that warehouse's engine.
"""
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

API_URL = os.environ.get("LAKEHOUSE_API_URL", "http://127.0.0.1:8000").rstrip("/")
APP_ID = os.environ.get("LAKEHOUSE_APP_ID", "")
TIMEOUT_SECONDS = 120


class LakehouseError(Exception):
    """The SQL failed, or the Lakehouse Studio API could not be reached."""


@dataclass
class Result:
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool = False
    duration_ms: int = 0
    statement_id: str = ""
    types: list[str] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.rows)

    def to_records(self) -> list[dict[str, Any]]:
        return [dict(zip(self.columns, row)) for row in self.rows]

    def to_dataframe(self):
        import pandas as pd

        df = pd.DataFrame(self.rows, columns=self.columns)
        # The API sends DECIMAL, DATE and TIMESTAMP values as strings; give those columns real dtypes.
        for i, kind in enumerate(self.types):
            if kind == "DECIMAL":
                df.isetitem(i, pd.to_numeric(df.iloc[:, i], errors="coerce"))
            elif kind in ("DATE", "TIMESTAMP"):
                df.isetitem(i, pd.to_datetime(df.iloc[:, i], errors="coerce"))
        return df


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def query(statement: str, row_limit: int = 1000) -> Result:
    """Run one SQL statement through the Lakehouse Studio API."""
    body = json.dumps({"statement": statement, "row_limit": row_limit}).encode()
    req = urllib.request.Request(
        f"{API_URL}/api/apps/sql", data=body, method="POST",
        headers={"content-type": "application/json", "x-lakehouse-app-id": APP_ID, "x-lakehouse-app-token": os.environ.get("LAKEHOUSE_APP_TOKEN", "")})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            detail = json.load(e).get("detail", e.reason)
        except ValueError:
            detail = e.reason
        raise LakehouseError(str(detail)) from None
    except OSError as e:
        raise LakehouseError(f"Cannot reach Lakehouse Studio at {API_URL}: {e}") from None
    return Result(
        columns=[c["name"] for c in data["columns"]], rows=data["rows"], truncated=data["truncated"],
        duration_ms=data["duration_ms"], statement_id=data["statement_id"], types=[c["type"] for c in data["columns"]])


def tables(schema: str = "main") -> list[str]:
    """Names of the tables and views in a schema of the warehouse."""
    result = query(
        "select table_name from information_schema.tables where table_schema = '"
        + schema.replace("'", "''") + "' order by table_name", row_limit=10000)
    return [r[0] for r in result.rows]


def table_rows(table: str, limit: int = 100) -> Result:
    """First rows of a table in the main schema. The name must be an existing table or view."""
    if table not in tables():
        raise LakehouseError(f"Unknown table '{table}'")
    return query(f"select * from {quote_identifier(table)}", row_limit=limit)
