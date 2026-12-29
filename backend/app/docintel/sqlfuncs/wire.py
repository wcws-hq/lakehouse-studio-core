# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The JSON a dbt run sends the API for one vector of rows, and what comes back. Shared by the client (`dbt_plugin.py`, which runs inside the dbt process) and the endpoint
(`app/routers/sql_functions.py`), so it imports nothing but the standard library.

    request   {"function": "ai_extract", "columns": [[cell, ...], ...]}        a cell is null, a string, or {"b64": "<base64>"} for a BLOB
    response  {"results": [text | null, ...], "usage": {...} | null}
    failure   HTTP 4xx/5xx with {"detail": "<message>"}; 409 when the statement was cancelled, 422 when the statement itself is refused (a FunctionError)
"""
import base64
from typing import Any

HEADER = "x-lakehouse-sqlfn-token"
ENV_URL = "LAKEHOUSE_SQL_CALLBACK_URL"
ENV_TOKEN = "LAKEHOUSE_SQL_CALLBACK_TOKEN"
REFUSED = 422
CANCELLED = 409


def encode_cell(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"b64": base64.b64encode(bytes(value)).decode("ascii")}
    return value


def decode_cell(value: Any) -> Any:
    if isinstance(value, dict) and set(value) == {"b64"}:
        return base64.b64decode(value["b64"])
    return value
