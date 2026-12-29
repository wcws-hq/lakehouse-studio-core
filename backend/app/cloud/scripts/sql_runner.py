# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Runs one SQL file against a DuckDB database file on a worker host and prints the result as one JSON line.

Usage (worker venv python): sql_runner.py <database.duckdb> <statement.sql> <row_limit>
Output: a line "@@RESULT {json}" where json is {"columns": [...], "rows": [[...]], "truncated": bool}
or {"error": "message"}. Values that JSON cannot express are rendered as strings.
"""
import json
import math
import sys
from decimal import Decimal


def safe(v):
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "0x" + bytes(v).hex()
    if isinstance(v, dict):
        return {str(k): safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [safe(x) for x in v]
    return str(v)


def main() -> int:
    db, sql_path, limit_text = sys.argv[1], sys.argv[2], sys.argv[3]
    limit = int(limit_text)
    with open(sql_path, encoding="utf-8") as f:
        statement = f.read()
    try:
        import duckdb

        con = duckdb.connect(db)
        try:
            cur = con.execute(statement)
            if cur.description is None:
                out = {"columns": [], "rows": [], "truncated": False}
            else:
                cols = [d[0] for d in cur.description]
                rows = cur.fetchmany(limit + 1)
                out = {"columns": cols, "rows": [[safe(v) for v in r] for r in rows[:limit]], "truncated": len(rows) > limit}
        finally:
            con.close()
    except Exception as e:  # noqa: BLE001 - every DuckDB failure is reported to the caller as text
        out = {"error": str(e).strip()}
    print("@@RESULT " + json.dumps(out, default=str), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
