# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The server side of the SQL functions of dbt runs: the document functions and `secret(scope, key)` (see app/docintel/sqlfuncs/callbacks.py).

dbt is a separate process, so the dbt plugin forwards each vector of rows of `ai_extract(...)`, `secret(...)` and the others here. The call authenticates with the credential minted for the
dbt run (`/api/sql/function-callback` is a public route of the auth middleware: the credential is the proof, like a Git webhook's signature), is accepted from this machine only,
and runs as the person the dbt run acts as, through the same batch machinery as the SQL editor (a secret goes through the same lookup, access check, audit and limit as in the editor).
When the caller goes away (the run is cancelled and dbt is stopped) the batch is cancelled.
"""
import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.auth import scopes
from app.docintel.sqlfuncs import callbacks, catalog, duckdb_udfs, wire
from app.engines import statement as statement_ctx
from app.engines.statement import FunctionError, StatementCancelled
from app.governance import context as governance
from app.stores import settings as settings_store

router = APIRouter(prefix="/api/sql", tags=["sql"])
_LOOPBACK = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
_MAX_ROWS = 4096
_SECRET = (duckdb_udfs.SECRET, duckdb_udfs.SECRET_IN_HASH)
_WATCH_SECONDS = 0.25


class CallbackIn(BaseModel):
    function: str
    columns: list[list[Any]] = Field(max_length=8)


def _principal(grant: callbacks.Grant) -> dict[str, Any]:
    try:
        principal = settings_store.get_principal(grant.principal_id)
    except settings_store.StoreError as e:
        raise HTTPException(status_code=401, detail="The account this run acts as no longer exists") from e
    if not principal["active"]:
        raise HTTPException(status_code=401, detail="The account this run acts as is disabled")
    return principal


def _arity(function: str) -> int:
    if function in _SECRET:
        return 2
    fn = catalog.BY_NAME.get(function)
    if fn is None:
        raise HTTPException(status_code=400, detail=f"Unknown function {function}")
    return len(fn.params)


@router.post("/function-callback")
async def function_callback(body: CallbackIn, request: Request):
    """One vector of rows of a function called from a dbt model: `{"function", "columns"}` in, `{"results", "usage"}` out (wire format: wire.py). Answers are never cached:
    a `secret()` answer carries the value."""
    if (request.client.host if request.client else "") not in _LOOPBACK:
        raise HTTPException(status_code=403, detail="The document function callback only answers on this machine")
    grant = callbacks.verify(request.headers.get(wire.HEADER))
    if grant is None:
        raise HTTPException(status_code=401, detail="The credential of this dbt run is missing, expired or revoked")
    arity = _arity(body.function)
    columns = [[wire.decode_cell(v) for v in col] for col in body.columns]
    if len(columns) != arity or len({len(c) for c in columns}) != 1 or not 0 < len(columns[0]) <= _MAX_ROWS:
        raise HTTPException(status_code=400, detail=f"{body.function} takes {arity} columns of 1 to {_MAX_ROWS} rows")
    principal = await run_in_threadpool(_principal, grant)
    st = statement_ctx.Statement()

    def work() -> list[str | None]:
        with governance.as_principal(principal), scopes.granted(grant.scope_grant):
            if body.function in _SECRET:
                from app.docintel.sqlfuncs.secretfn import Lookup  # imports the secrets manager, which a dbt run that never calls a secret does not need

                return Lookup(principal, grant.label, grant.redactor, grant.resolved).run(body.function, columns)
            from app.docintel.sqlfuncs.batch import Executor  # the batch machinery is imported at the first call, like the editor path

            return Executor(st).run(body.function, columns)

    async def watch() -> None:
        while not await request.is_disconnected():
            await asyncio.sleep(_WATCH_SECONDS)
        st.token.cancel("The caller went away")

    watcher = asyncio.ensure_future(watch())
    try:
        results = await run_in_threadpool(work)
    except FunctionError as e:
        raise HTTPException(status_code=wire.REFUSED, detail=str(e)) from e
    except StatementCancelled as e:
        raise HTTPException(status_code=wire.CANCELLED, detail=str(e)) from e
    finally:
        watcher.cancel()
    return JSONResponse({"results": results, "usage": st.meter.snapshot()}, headers={"Cache-Control": "no-store"})
