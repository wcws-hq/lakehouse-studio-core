# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The SQL functions on DuckDB.

Two facts about DuckDB decide the shape of this module:

* A Python UDF is registered on the database *instance* (every connection of the process sees it, and it stays callable after the connection that registered it is gone), so it
  is registered once per instance, on the API's anchor connection, and cannot carry the state of one statement. A macro, by contrast, is private to its connection.
* DuckDB cannot overload a function or give it an optional argument, a column may be VARCHAR (a path, text) or BLOB (a file), and the UDFs run on DuckDB's own threads.

So every function is a vectorized Arrow UDF with an internal name (`__ai_extract_b` for a BLOB document, `__ai_extract_t` for VARCHAR) and one extra last argument, the id of the
statement. A TEMP macro per connection carries the public name, the optional last parameter, and passes `getvariable('__ai_statement')`, a session variable set when the statement
starts: `ai_extract(path, 'invoice')` becomes `__ai_extract_t(path, 'invoice', NULL, getvariable('__ai_statement'))`. The id selects the statement's caller (its principal, cancel token
and meter) in a registry, so concurrent statements never see each other's state, whatever thread DuckDB calls from.

The UDFs are marked as having side effects (DuckDB must not fold a call with constant arguments at plan time, so EXPLAIN never calls a model) and handle NULLs themselves
(a NULL document gives NULL; a NULL options argument is the default). DuckDB passes at most 2048 rows per call; every call is one batch run (batch.py).

`register_instance` + `install`/`release` are the API process, with a local caller. `register_functions` + `install_macros` are the parts the dbt plugin reuses with a caller that
forwards the vectors to the API over HTTP. This module imports only DuckDB, Arrow and the catalog.

`secret(scope, key)` is registered here too (`__secret`, and `__secret_h` for a call inside sha2(), md5(), ... of a statement that writes), with a macro each, but it is not a
document function: it has no catalog entry, the caller dispatches it to `secretfn.Lookup` instead of the batch machinery, and `secretgate.py` checks the statement.
"""
import contextvars
import threading
import uuid
from typing import Any, Callable, Protocol

import duckdb
import pyarrow as pa
from duckdb import func
from duckdb.sqltypes import BLOB, FLOAT, VARCHAR

from app.docintel.sqlfuncs import catalog

VARIABLE = "__ai_statement"
# `secret(scope, key)` is not a document function (no catalog entry): the same registration, a macro per connection and a caller dispatch, with its own checks (secretgate.py, secretfn.py)
SECRET = "secret"
SECRET_IN_HASH = "secret_hashed"  # what the caller is asked for when the statement wrote `__secret_hashed(...)`: a secret inside sha2(), md5(), ... of a statement that writes
HASHED_MACRO = "__secret_hashed"
_SECRET_UDFS = ((SECRET, "__secret", SECRET), (SECRET_IN_HASH, "__secret_h", HASHED_MACRO))  # (what the caller is asked for, the UDF, the macro that calls it)


class Caller(Protocol):
    def call(self, function: str, columns: list[list[Any]]) -> list[Any]:
        """One result per row (JSON text, text, a number for ai_similarity, or None). May raise `statement.FunctionError` (refuses the statement) or `StatementCancelled`."""
        ...


_MAX_ARITY = 8  # the longest functions (ai_query with files: seven arguments; vector_search: seven) plus the statement id
_ARROW_TYPE = {"JSON": pa.string(), "VARCHAR": pa.string(), "FLOAT": pa.float32()}


def _udf(resolve: Callable[[str], Caller], name: str, returns: str, arity: int) -> Any:
    """A function of exactly `arity` Arrow arguments, the last being the statement id (DuckDB reads the parameter count from the Python signature, so no *args)."""
    def finish(columns: list[list[Any]], statement: list[str | None]) -> Any:
        values = pa.array(resolve(statement[0] or "").call(name, columns), type=_ARROW_TYPE[returns])
        return pa.ExtensionArray.from_storage(pa.json_(), values) if returns == "JSON" else values

    if not 2 <= arity <= _MAX_ARITY:
        raise ValueError(f"{name} takes {arity - 1} arguments; a SQL function takes 1 to {_MAX_ARITY - 1}")
    names = [f"a{i}" for i in range(arity - 1)]
    return eval(f"lambda {', '.join(names)}, s: finish([{', '.join(n + '.to_pylist()' for n in names)}], s.to_pylist())", {"finish": finish})  # noqa: S307 - names are generated here


def register_functions(conn: duckdb.DuckDBPyConnection, resolve: Callable[[str], Caller]) -> None:
    """Registers the internal UDFs on the database instance of `conn`, once: a second connection to an instance that already has them (dbt can open more than one) keeps
    the first registration. Call it on a connection that lives as long as the instance."""
    last = _SECRET_UDFS[-1][1]  # registered last, so a connection that finds it finds every UDF (a document function has `_b` and `_t` variants, never the bare `__ai_query`)
    if conn.execute("select count(*) from duckdb_functions() where function_name = ?", [last]).fetchone()[0]:  # type: ignore[index]
        return
    json_type = duckdb.sqltype("JSON")
    for fn in catalog.FUNCTIONS:
        if not fn.udf:
            continue
        returns_name = "JSON" if fn.table else fn.returns  # a table function's UDF returns its rows as JSON text; the engine rewrites the call around it (tablefns.py)
        returns = {"JSON": json_type, "VARCHAR": VARCHAR, "FLOAT": FLOAT}[returns_name]
        variants = (("_b", BLOB), ("_t", VARCHAR)) if any(p.document for p in fn.params) else (("", None),)
        for suffix, document_type in variants:
            types = [(document_type if p.document and document_type is not None else VARCHAR) for p in fn.params] + [VARCHAR]
            conn.create_function(f"__{fn.name}{suffix}", _udf(resolve, fn.name, returns_name, len(types)), types, returns, type=func.PythonUDFType.ARROW,
                                 null_handling=func.FunctionNullHandling.SPECIAL, side_effects=True)
    for name, udf, _ in _SECRET_UDFS:
        conn.create_function(udf, _udf(resolve, name, "VARCHAR", 3), [VARCHAR, VARCHAR, VARCHAR], VARCHAR, type=func.PythonUDFType.ARROW,
                             null_handling=func.FunctionNullHandling.SPECIAL, side_effects=True)


_JSON = "__ai_json"


def _macro(fn: catalog.Function, statement_expr: str) -> str:
    """`json` parameters are untyped (a MAP, STRUCT, list or JSON text all arrive) and `scalar` ones too (a boolean, an integer); both reach the UDF as text."""
    def params(first: str | None) -> str:
        parts = []
        for p in fn.params:
            kind = first if p.document and first else "VARCHAR"
            typed = f" {kind}" if p.sql == "text" else ""
            parts.append(f'"{p.name}"{typed}{" := NULL" if p.optional else ""}')
        return ", ".join(parts)

    def argument(p: catalog.Param) -> str:
        name = f'"{p.name}"'
        return {"text": name, "json": f"{_JSON}({name})", "scalar": f"{name}::VARCHAR"}[p.sql]

    def body(suffix: str) -> str:
        return f"__{fn.name}{suffix}({', '.join(argument(p) for p in fn.params)}, {statement_expr})"

    if any(p.document for p in fn.params):
        if fn.params[0].document:
            # BLOB first: a string literal converts to BLOB implicitly, and the BLOB overload reads text bytes as text, so a literal behaves as text either way
            return f"CREATE OR REPLACE TEMP MACRO {fn.name}({params('BLOB')}) AS {body('_b')}, ({params('VARCHAR')}) AS {body('_t')}"
        # a document that is not the first parameter and may be left out (ai_query's `files`): two overloads would both match a call without it, so one macro picks the variant
        # from the type of the argument (known when the statement is bound; NULL takes the BLOB variant)
        doc = f'"{next(p.name for p in fn.params if p.document)}"'
        declared = ", ".join(f'"{p.name}"{" VARCHAR" if p.sql == "text" and not p.document else ""}{" := NULL" if p.optional else ""}' for p in fn.params)

        def variant(suffix: str, cast: str) -> str:
            return f"__{fn.name}{suffix}({', '.join(f'{doc}::{cast}' if p.document else argument(p) for p in fn.params)}, {statement_expr})"

        return f"CREATE OR REPLACE TEMP MACRO {fn.name}({declared}) AS CASE WHEN typeof({doc}) = 'VARCHAR' THEN {variant('_t', 'VARCHAR')} ELSE {variant('_b', 'BLOB')} END"
    return f"CREATE OR REPLACE TEMP MACRO {fn.name}({params(None)}) AS {body('')}"


def install_macros(conn: duckdb.DuckDBPyConnection, statement_expr: str) -> None:
    """The public names on this connection. `statement_expr` is the SQL that yields the statement id the UDFs are called with."""
    conn.execute(f"CREATE OR REPLACE TEMP MACRO {_JSON}(x) AS CASE WHEN typeof(x) IN ('VARCHAR', 'NULL', 'JSON') THEN x::VARCHAR ELSE to_json(x)::VARCHAR END")
    for fn in catalog.FUNCTIONS:
        if not fn.table:
            conn.execute(_macro(fn, statement_expr))
    for _, udf, macro in _SECRET_UDFS:
        conn.execute(f'CREATE OR REPLACE TEMP MACRO {macro}("scope", "key") AS {udf}("scope", "key", {statement_expr})')


class _LocalCaller:
    """Runs the batches in this process. The batch machinery is imported at the first call, so a statement that never calls a function pays only the macros."""

    def __init__(self, statement: Any) -> None:
        self._statement = statement
        self._context = contextvars.copy_context()  # the caller's principal, token grant and environment; DuckDB calls the functions from its own threads
        self._executor: Any = None
        self._secrets: Any = None
        self._lock = threading.Lock()

    def call(self, function: str, columns: list[list[Any]]) -> list[Any]:
        if function in (SECRET, SECRET_IN_HASH):
            return self._secret(function, columns)
        with self._lock:
            if self._executor is None:
                from app.docintel.sqlfuncs.batch import Executor

                self._executor = self._context.copy().run(Executor, self._statement)
        return self._executor.run(function, columns)

    def _secret(self, function: str, columns: list[list[Any]]) -> list[Any]:
        """`secret(scope, key)` for the person this statement acts as, in the statement's own context (its principal, its token's scopes, whether it writes)."""
        with self._lock:
            if self._secrets is None:
                from app.docintel.sqlfuncs.secretfn import Lookup

                self._secrets = self._context.copy().run(Lookup.for_current, self._statement)
        return self._context.copy().run(self._secrets.run, function, columns)


_lock = threading.Lock()
_callers: dict[str, Caller] = {}


def _resolve(statement_id: str) -> Caller:
    with _lock:
        caller = _callers.get(statement_id)
    if caller is None:
        from app.engines.statement import FunctionError

        raise FunctionError("The document functions can only run inside the statement that was opened for them")
    return caller


def register_instance(conn: duckdb.DuckDBPyConnection) -> None:
    """Called by the DuckDB engine on the anchor connection each time the database instance is opened."""
    register_functions(conn, _resolve)


def install(conn: duckdb.DuckDBPyConnection, statement: Any) -> str:
    """Makes the functions callable on `conn` for the statement that is about to run (`app.engines.statement.Statement`: its cancel token and meter).
    Returns the id to pass to `release` when the statement is over."""
    statement_id = uuid.uuid4().hex
    with _lock:
        _callers[statement_id] = _LocalCaller(statement)
    try:
        conn.execute(f"SET VARIABLE {VARIABLE} = '{statement_id}'")
        install_macros(conn, f"getvariable('{VARIABLE}')")
    except BaseException:
        release(statement_id)
        raise
    return statement_id


def release(statement_id: str) -> None:
    with _lock:
        _callers.pop(statement_id, None)
