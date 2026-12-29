# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""DuckDB engine plus the warehouse lock that lets this API and dbt share warehouse.duckdb.

DuckDB lets exactly one process hold warehouse.duckdb open for writing, and dbt runs as a separate process.
`duckdb_lock()` is a cross-process advisory lock (flock on data/duckdb.lock) with two modes:

* shared: taken around every API statement. Any number of threads in this process hold it together and
  share one DuckDB instance, kept alive by an anchor connection while at least one holder is active (this
  also avoids DuckDB's open/close race when threads connect and disconnect concurrently).
* exclusive: taken by dbt runs for their whole duration. Waits for in-flight statements to drain, and
  new statements queue behind it (writer preference, so a stream of queries cannot starve a dbt run).

Both modes are re-entrant per thread, wait up to a timeout, and report who holds the warehouse when
the wait runs out.
"""
import atexit
import fcntl
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

import duckdb

from app import workers
from app.engines import register
from app.engines import dbsql, dbsql_errors, readonly, relations
from app.engines import statement as stmt
from app.engines.base import EngineError, QueryResult
from app.ops import hooks
from app.paths import data_file, duckdb_file

log = logging.getLogger("uvicorn.error")
DB_PATH = duckdb_file()
LOCK_PATH = data_file("duckdb.lock")
DEFAULT_TIMEOUT = float(os.environ.get("LAKEHOUSE_WAREHOUSE_LOCK_TIMEOUT", "120"))
LINGER_SECONDS = float(os.environ.get("LAKEHOUSE_WAREHOUSE_LINGER_SECONDS", "20"))  # how long the warehouse stays open after its last statement: 0 closes it at once (opening it again re-registers the SQL functions, about 40 ms of CPU)
_MEMORY_LIMIT = re.compile(r"\d+(\.\d+)? ?(KB|MB|GB|TB|KiB|MiB|GiB|TiB|%)", re.IGNORECASE)


def duckdb_config() -> dict[str, str]:
    """Engine settings an operator may fix for this process: LAKEHOUSE_DUCKDB_MEMORY_LIMIT (for example 8GB or 60%), LAKEHOUSE_DUCKDB_THREADS and
    LAKEHOUSE_DUCKDB_TEMP_DIR (an absolute path where DuckDB spills what does not fit in memory, ideally on the data disk). Unset means DuckDB's own defaults (80% of the
    machine's memory, every core, a temp folder next to the database file). A value that does not parse is ignored and logged. Each environment's API process applies
    them to its own engine, so the total a server can use is the value times the number of busy environments, capped by the service's MemoryMax."""
    config: dict[str, str] = {}
    memory = os.environ.get("LAKEHOUSE_DUCKDB_MEMORY_LIMIT", "").strip()
    threads = os.environ.get("LAKEHOUSE_DUCKDB_THREADS", "").strip()
    temp = os.environ.get("LAKEHOUSE_DUCKDB_TEMP_DIR", "").strip()
    if memory:
        if _MEMORY_LIMIT.fullmatch(memory):
            config["memory_limit"] = memory
        else:
            log.warning("LAKEHOUSE_DUCKDB_MEMORY_LIMIT=%r is not a size such as 8GB or 60%%; ignored", memory)
    if threads:
        if threads.isdigit() and 1 <= int(threads) <= 1024:
            config["threads"] = threads
        else:
            log.warning("LAKEHOUSE_DUCKDB_THREADS=%r is not a number between 1 and 1024; ignored", threads)
    if temp:
        if os.path.isabs(temp):
            config["temp_directory"] = temp
        else:
            log.warning("LAKEHOUSE_DUCKDB_TEMP_DIR=%r is not an absolute path; ignored", temp)
    return config
STATEMENT_TIMEOUT = float(os.environ.get("LAKEHOUSE_SQL_TIMEOUT_SECONDS", "1800"))  # wall clock per statement while holding the warehouse lock; 0 disables
SESSION_TIME_ZONE = "UTC"  # the time zone of a Databricks SQL warehouse session
_POLL = 0.05


class WarehouseBusy(EngineError):
    """The warehouse lock was not available within the timeout."""


class LockCancelled(Exception):
    """The caller's cancel callback fired while waiting for the warehouse lock."""


class _WarehouseLock:
    def __init__(self, path: Path, on_first_shared: Callable[[], None], on_last_shared: Callable[[], None], linger: float = 0.0) -> None:
        self._path = path
        self._on_first_shared = on_first_shared
        self._on_last_shared = on_last_shared
        self._linger = linger
        self._cv = threading.Condition()
        self._readers = 0
        self._open = False  # the warehouse is open and this process holds the shared OS lock: while statements run, and for `linger` seconds after the last one
        self._idle_since = 0.0
        self._reaper: threading.Timer | None = None
        self._writers_waiting = 0
        self._writer: str | None = None  # label of the exclusive holder
        self._acquiring = False  # a thread is polling the OS lock; everyone else queues
        self._fd: int | None = None
        self._tls = threading.local()

    # -- helpers (all called with self._cv held) --
    def _busy(self, waited: float) -> WarehouseBusy:
        if self._writer:
            who = f"{self._writer} is in progress and holds the warehouse"
        elif self._writers_waiting:
            who = "a dbt run is queued for the warehouse"
        else:
            who = "another process holds the warehouse lock"
        hooks.lock_timed_out(waited)
        return WarehouseBusy(f"Warehouse busy: {who}. Waited {waited:.0f}s; try again when it finishes.")

    def _wait(self, start: float, deadline: float | None, cancel: Callable[[], bool] | None) -> None:
        if cancel and cancel():
            raise LockCancelled
        now = time.monotonic()
        if deadline is not None and now >= deadline:
            raise self._busy(now - start)
        self._cv.wait(_POLL * 4 if deadline is None else min(_POLL * 4, deadline - now))

    def _os_lock(self, op: int, start: float, deadline: float | None, cancel: Callable[[], bool] | None) -> None:
        if self._fd is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        self._acquiring = True
        try:
            while True:
                try:
                    fcntl.flock(self._fd, op | fcntl.LOCK_NB)
                    return
                except BlockingIOError:
                    self._wait(start, deadline, cancel)
        finally:
            self._acquiring = False
            self._cv.notify_all()

    def _os_unlock(self) -> None:
        assert self._fd is not None
        fcntl.flock(self._fd, fcntl.LOCK_UN)

    # -- public --
    @contextmanager
    def hold(self, exclusive: bool, timeout: float | None, what: str, cancel: Callable[[], bool] | None) -> Iterator[None]:
        depth, mode = getattr(self._tls, "depth", 0), getattr(self._tls, "exclusive", False)
        if depth:
            if exclusive and not mode:
                raise RuntimeError("cannot upgrade a shared warehouse lock to exclusive")
            self._tls.depth = depth + 1
            try:
                yield
            finally:
                self._tls.depth -= 1
            return
        start = time.monotonic()
        deadline = None if timeout is None else start + timeout
        with self._cv:
            if exclusive:
                self._writers_waiting += 1
                try:
                    while self._writer or self._readers or self._acquiring:
                        self._wait(start, deadline, cancel)
                    self._close_open()  # a warehouse kept open for the next statement is closed now: dbt needs the file to itself
                    self._os_lock(fcntl.LOCK_EX, start, deadline, cancel)
                    self._writer = what
                finally:
                    self._writers_waiting -= 1
                    self._cv.notify_all()
            else:
                while True:
                    if self._writer or self._writers_waiting or self._acquiring:
                        self._wait(start, deadline, cancel)
                    elif self._open:
                        break
                    else:
                        self._os_lock(fcntl.LOCK_SH, start, deadline, cancel)
                        try:
                            self._on_first_shared()
                        except BaseException:
                            self._os_unlock()
                            raise
                        self._open = True
                        break
                self._readers += 1
        hooks.lock_waited(time.monotonic() - start)  # wait histogram of the operations page and /api/metrics
        self._tls.depth, self._tls.exclusive = 1, exclusive
        try:
            yield
        finally:
            self._tls.depth = 0
            with self._cv:
                if exclusive:
                    self._os_unlock()
                    self._writer = None
                else:
                    self._readers -= 1
                    if not self._readers:
                        if self._linger > 0:
                            self._idle_since = time.monotonic()
                            if self._reaper is None:
                                self._start_reaper(self._linger)
                        else:
                            self._close_open()
                self._cv.notify_all()

    def holder(self) -> str | None:
        return self._writer

    def _close_open(self) -> None:
        """Closes the warehouse and gives the shared OS lock back (called with `_cv` held and no statement running)."""
        if self._open:
            self._open = False
            try:
                self._on_last_shared()
            finally:
                self._os_unlock()

    def _start_reaper(self, delay: float) -> None:
        self._reaper = threading.Timer(delay, self._reap)
        self._reaper.daemon = True
        self._reaper.start()

    def _reap(self) -> None:
        with self._cv:
            self._reaper = None
            if self._readers or self._writer or not self._open:
                return  # in use (the last statement to finish starts the clock again) or already closed
            idle = time.monotonic() - self._idle_since
            if idle < self._linger:
                self._start_reaper(self._linger - idle)  # used since the clock started: wait out the rest
                return
            self._close_open()
            self._cv.notify_all()

    def release_idle(self) -> None:
        """Closes a warehouse that is only being kept open for the next statement (process exit)."""
        with self._cv:
            if not self._readers and not self._writer:
                self._close_open()


_anchor: duckdb.DuckDBPyConnection | None = None


def _open_anchor() -> None:
    workers.require_primary("the warehouse")
    global _anchor
    try:
        _anchor = duckdb.connect(str(DB_PATH), config=duckdb_config())
    except duckdb.Error as e:
        raise EngineError(str(e)) from e
    try:
        from app.docintel.sqlfuncs import duckdb_udfs

        duckdb_udfs.register_instance(_anchor)  # a UDF belongs to the database instance, which lives exactly as long as this anchor
    except Exception:  # noqa: BLE001
        log.exception("registering the SQL functions failed; statements run without them")


def _close_anchor() -> None:
    global _anchor
    if _anchor is not None:
        _anchor.close()
        _anchor = None


_lock = _WarehouseLock(LOCK_PATH, _open_anchor, _close_anchor, LINGER_SECONDS)
atexit.register(_lock.release_idle)


def duckdb_lock(exclusive: bool = False, timeout: float | None = DEFAULT_TIMEOUT, what: str = "a statement",
                cancel: Callable[[], bool] | None = None):
    """Context manager guarding warehouse.duckdb across threads and processes (see module docstring).

    timeout=None waits indefinitely. `cancel` is polled while waiting; when it returns True LockCancelled is raised.
    Raises WarehouseBusy (an EngineError) when the wait times out.
    """
    return _lock.hold(exclusive, timeout, what, cancel)


_UDF_ERROR = re.compile(rf"while executing the UDF: {stmt.FunctionError.__name__}: (.*?)(?:\n\s*\nAt:|\Z)", re.S)


def _message(e: duckdb.Error) -> str:
    """The text of a DuckDB error. A SQL function that refuses the statement (`statement.FunctionError`) reaches DuckDB as a wrapped Python exception with
    a traceback; the person is shown the function's own message. Other errors are given the Databricks error class and wording (`dbsql_errors`)."""
    text = str(e)
    found = _UDF_ERROR.search(text)
    return found.group(1).strip() if found else dbsql_errors.shape(text)


def _quoted_words_as_text(statement: str, run: Callable[[str], Any]) -> Any:
    """`run(statement)`. Databricks reads "abc" as a string and DuckDB as a column name, so when DuckDB finds no column of that name the statement runs again with that word
    as a string (the failed attempt changed nothing: it stopped while binding). Any other failure is the person's error, in the Databricks shape (`dbsql_errors`)."""
    attempts = 0
    while True:
        try:
            return run(statement)
        except duckdb.Error as e:
            attempts += 1
            retry = dbsql.quoted_word_as_string(statement, str(e)) if attempts < 8 else None
            if retry is None:
                raise EngineError(_message(e)) from e
            statement = retry


def run_statement(c: duckdb.DuckDBPyConnection, sql: str) -> duckdb.DuckDBPyConnection:
    """`c.execute(sql)`, with the table functions of the AI SQL functions (vector_search, ai_forecast: app/docintel/sqlfuncs/tablefns.py) expanded first. A statement that does not
    mention them costs one regular expression."""
    from app.docintel.sqlfuncs import tablefns

    return tablefns.execute(c, sql)


def _install_sql_functions(c: duckdb.DuckDBPyConnection, st: "stmt.Statement") -> str | None:
    """Makes the AI functions (ai_parse_document, ai_extract, ai_classify, ai_decide, ai_query, ai_gen, ... see app/docintel/sqlfuncs/catalog.py) callable on this connection for this statement (app/docintel/sqlfuncs). Returns
    the id to release afterwards. Never blocks plain SQL: a failure here is logged and the statement runs without the functions."""
    try:
        from app.docintel.sqlfuncs import duckdb_udfs

        return duckdb_udfs.install(c, st)
    except Exception:  # noqa: BLE001
        log.exception("installing the SQL functions failed; the statement runs without them")
        return None


def _release_sql_functions(statement_id: str | None) -> None:
    if statement_id is not None:
        from app.docintel.sqlfuncs import duckdb_udfs

        duckdb_udfs.release(statement_id)


class DuckDBEngine:
    name = "duckdb"
    hosts_sql_functions = True  # the document functions (ai_extract, ...) are registered here; the other engines go through app.docintel.sqlfuncs.prepare
    reads_databricks_sql = True  # statements are translated from Databricks SQL by the governed engine (app/engines/dbsql.py) before they reach `execute`

    @staticmethod
    def _connect() -> duckdb.DuckDBPyConnection:
        workers.require_primary("the warehouse")
        # One config for every connection: DuckDB rejects mixing read-only and read-write
        # connections to the same file inside one process.
        return duckdb.connect(str(DB_PATH), config=duckdb_config())

    @staticmethod
    @contextmanager
    def _guarded(c: duckdb.DuckDBPyConnection) -> Iterator[None]:
        """Limits around one statement: it is interrupted after STATEMENT_TIMEOUT seconds (a runaway query must not hold the single
        warehouse lock forever) or when its cancel token fires (a client's Cancel), the Document Intelligence SQL functions are
        installed on the connection, and in a read-only environment it runs in a READ ONLY transaction, so a SELECT that calls a
        side-effecting function fails inside DuckDB instead of passing the keyword check."""
        st = stmt.current() or stmt.Statement()
        withdraw = st.token.on_cancel(c.interrupt)
        timer = None
        if STATEMENT_TIMEOUT > 0:
            timer = threading.Timer(STATEMENT_TIMEOUT, st.token.cancel,
                                    (f"The statement ran longer than {STATEMENT_TIMEOUT:g} seconds and was stopped", stmt.TIMEOUT))
            timer.daemon = True
            timer.start()
        read_only = False
        sql_functions = None
        try:
            c.execute(f"SET TimeZone = '{SESSION_TIME_ZONE}'")  # a SQL warehouse session runs in UTC; the machine's own zone would shift every TIMESTAMP
            for name, table in relations.current().items():  # the rows this statement was planned over (system tables): visible to this connection only
                c.register(name, table)
            sql_functions = _install_sql_functions(c, st)
            read_only = readonly.active()
            if read_only:
                c.execute("BEGIN TRANSACTION READ ONLY")
            yield
        except duckdb.Error as e:
            if st.token.cancelled:
                raise st.token.failure() from e
            raise
        finally:
            _release_sql_functions(sql_functions)
            withdraw()
            if timer is not None:
                timer.cancel()
            if read_only:
                try:
                    c.execute("ROLLBACK")
                except duckdb.Error:
                    pass

    def execute(self, statement: str, row_limit: int = 1000) -> QueryResult:
        from app.lake import delta, sqlrewrite

        handled = delta.intercept(statement, row_limit)  # CREATE TABLE ... USING DELTA AS, INSERT/UPDATE/DELETE on Delta tables
        if handled is not None:
            return handled
        statement = dbsql.engine_statements(sqlrewrite.rewrite_time_travel(statement))  # VERSION AS OF / TIMESTAMP AS OF / t@vN; DESCRIBE, EXPLAIN modes, INSERT OVERWRITE

        def run(sql: str) -> QueryResult:
            with duckdb_lock(), self._connect() as c, self._guarded(c):
                cur = run_statement(c, sql)
                if cur.description is None:
                    return QueryResult([], [], False)
                cols = [d[0] for d in cur.description]
                rows = cur.fetchmany(row_limit + 1)
            shown = [list(r) for r in rows[:row_limit]]
            if not re.search(r"(?:^|;)\s*explain\s*\(", sql, re.I):  # EXPLAIN (FORMAT JSON ...) is the plan viewer's own call and keeps DuckDB's shape
                cols, shown = dbsql.reshape_explain(cols, shown)
            return QueryResult(cols, shown, len(rows) > row_limit)

        return _quoted_words_as_text(statement, run)

    def execute_batches(self, statement: str, max_rows: int, on_batch: Callable[[list[str], list[list[Any]]], None],
                        batch_size: int = 5000) -> tuple[list[str], int, bool]:
        """`execute` for exports: fetches in `batch_size` batches and passes each to `on_batch(columns, rows)` while the cursor is
        open, so the result is never held in memory. The warehouse lock is held for the query and the fetch only; the caller streams
        what `on_batch` stored after it is released. Returns (columns, rows delivered, more than `max_rows` rows existed)."""
        from app.lake import delta, sqlrewrite

        handled = delta.intercept(statement, max_rows)
        if handled is not None:
            for i in range(0, len(handled.rows), batch_size):
                on_batch(handled.columns, handled.rows[i:i + batch_size])
            return handled.columns, len(handled.rows), handled.truncated
        statement = dbsql.engine_statements(sqlrewrite.rewrite_time_travel(statement))
        delivered, truncated = 0, False

        def run(sql: str) -> tuple[list[str], int, bool]:
            nonlocal delivered, truncated
            with duckdb_lock(), self._connect() as c, self._guarded(c):
                cur = run_statement(c, sql)
                if cur.description is None:
                    return [], 0, False
                cols = [d[0] for d in cur.description]
                while True:
                    chunk = cur.fetchmany(min(batch_size, max_rows + 1 - delivered))  # one row past the cap tells whether the result was cut
                    if not chunk:
                        break
                    if delivered + len(chunk) > max_rows:
                        chunk, truncated = chunk[:max_rows - delivered], True
                    if chunk:
                        on_batch(cols, [list(r) for r in chunk])
                        delivered += len(chunk)
                    if truncated:
                        break
            return cols, delivered, truncated

        return _quoted_words_as_text(statement, run)

    def _query(self, sql: str, params: list[str]) -> list[tuple]:
        try:
            with duckdb_lock(), self._connect() as c:
                return c.execute(sql, params).fetchall()
        except duckdb.Error as e:
            raise EngineError(str(e)) from e

    def schemas(self) -> list[dict[str, str]]:
        rows = self._query(
            "select catalog_name, schema_name from information_schema.schemata "
            "where schema_name not in ('information_schema','pg_catalog')", [])
        return [{"catalog": r[0], "schema": r[1]} for r in rows]

    def tables(self, schema: str) -> list[dict[str, str]]:
        rows = self._query(
            "select table_name, table_type from information_schema.tables where table_schema = ? order by 1", [schema])
        return [{"name": r[0], "type": r[1]} for r in rows]

    def columns(self, schema: str, table: str) -> list[dict[str, str]]:
        rows = self._query(
            "select column_name, data_type from information_schema.columns "
            "where table_schema = ? and table_name = ? order by ordinal_position", [schema, table])
        return [{"name": r[0], "type": r[1]} for r in rows]


register("duckdb", DuckDBEngine())
