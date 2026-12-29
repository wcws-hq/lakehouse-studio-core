# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The dbt-duckdb plugin that makes the SQL functions work in dbt models: the document functions and `secret(scope, key)`.

Listed in the profile (`plugins: - module: app.docintel.sqlfuncs.dbt_plugin`; the generated profile of an environment and backend/dbt_project/profiles.yml carry it). It runs inside the
dbt process, so it uses the standard library, DuckDB and Arrow only: it registers the same functions as the API (duckdb_udfs.py) and forwards each vector of rows to the API
(`POST /api/sql/function-callback`, see callbacks.py), which runs Document Intelligence, or looks the secret up (secretfn.py), as the person who started the dbt run. Cancelling the
run closes the connection, which cancels the call on the API side.

Outside Lakehouse Studio (a hand-started `dbt run`) there is no credential, and a model that calls a function fails with a message that says what to do.
"""
import json
import os
import urllib.error
import urllib.request
from typing import Any

from dbt.adapters.duckdb.plugins import BasePlugin

from app.docintel.sqlfuncs import duckdb_udfs, wire

_STATEMENT = "'dbt'"
_TIMEOUT = 3600.0


class SqlFunctionError(Exception):
    """Shown by dbt as the failure of the model: the message is what the API (or this plugin) says."""


class _HttpCaller:
    def __init__(self, url: str, token: str) -> None:
        self._url = url
        self._token = token
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # the API is on this machine: never through a proxy

    def call(self, function: str, columns: list[list[Any]]) -> list[str | None]:
        body = json.dumps({"function": function, "columns": [[wire.encode_cell(v) for v in col] for col in columns]}).encode()
        req = urllib.request.Request(self._url, data=body, method="POST", headers={"content-type": "application/json", wire.HEADER: self._token})
        try:
            with self._opener.open(req, timeout=_TIMEOUT) as r:
                return json.loads(r.read())["results"]
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read()).get("detail")
            except ValueError:
                detail = None
            raise SqlFunctionError(detail if isinstance(detail, str) else f"Lakehouse Studio answered {e.code} to the SQL function call") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise SqlFunctionError(f"Lakehouse Studio did not answer the SQL function call: {getattr(e, 'reason', e)}") from None


class _Unavailable:
    def call(self, function: str, columns: list[list[Any]]) -> list[str | None]:
        raise SqlFunctionError(f"{function}() in dbt needs Lakehouse Studio: start this dbt run from the dbt page or from a job, so it can act as you. "
                               "A dbt command started by hand has no credential for the SQL functions (the document functions and secret()).")


class Plugin(BasePlugin):
    def initialize(self, plugin_config: dict[str, Any]) -> None:
        url, token = os.environ.get(wire.ENV_URL), os.environ.get(wire.ENV_TOKEN)
        self._caller: Any = _HttpCaller(url, token) if url and token else _Unavailable()

    def configure_connection(self, conn: Any) -> None:
        duckdb_udfs.register_functions(conn, lambda _statement: self._caller)  # once for the instance: its cursors share the functions
        duckdb_udfs.install_macros(conn, _STATEMENT)

    def configure_cursor(self, cursor: Any) -> None:
        duckdb_udfs.install_macros(cursor, _STATEMENT)  # macros belong to one connection
