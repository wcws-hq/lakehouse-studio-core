# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Database ingestion at scale: many tables, a bounded number of source connections that follows the adaptive level, one broken table named without hiding the rest, a transient
failure retried.

Drives a database pipeline run (`runner._run_pipeline`) with a real dlt, a real SQLite source and a real DuckDB target in a temporary LAKEHOUSE_HOME.
Run: `uv run python scripts/check_ingest_database_scale.py`.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-ingest-scale-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "disabled"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import sqlalchemy as sa  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402

from app.engines import get_engine  # noqa: E402
from app.ingest import database, models, runner, sources  # noqa: E402
from app.ingest.database import Options  # noqa: E402
from app.ingest.errors import IngestError  # noqa: E402
from app.stores import ingest as store  # noqa: E402

PASS = FAIL = 0
SCHEMA = "scale"


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{'' if ok else '  ' + detail}")


def make_source(directory: Path, tables: int, rows: int) -> str:
    db = str(directory / "source.db")
    c = sqlite3.connect(db)
    for i in range(tables):
        c.execute(f"create table t{i} (id integer primary key, v text)")
        c.executemany(f"insert into t{i} values (?, ?)", [(n, "x" * 20) for n in range(rows)])
    c.commit()
    c.close()
    return db


def pipeline(db: str, name: str, names: list[str], **source) -> dict:
    src = models.parse_source("database", {"dialect": "sqlite", "database": db, "tables": [{"name": n, "schema_name": None, "cursor": None, "primary_key": ["id"]} for n in names], **source})
    tgt = models.parse_target({"engine": "duckdb", "schema_name": SCHEMA, "prefix": f"{name}_", "mode": "replace"}, "database")
    return store.create_pipeline(name, "database", src, tgt, None, None, models.parse_retry(None), False, created_by="check")


def run(p: dict, log: list[str]) -> dict:
    return runner._run_pipeline(store.get_pipeline(p["id"]), store.start_run(p["id"], "manual")["id"], log, threading.Event(), Options())


def loaded(prefix: str) -> set[str]:
    return {r[0] for r in get_engine("duckdb").inner.execute(f"select table_name from information_schema.tables where table_schema = '{SCHEMA}'", 100_000).rows if r[0].startswith(prefix)}


def main() -> int:
    source_dir = Path(tempfile.mkdtemp(prefix="lh-ingest-scale-src-"))  # outside LAKEHOUSE_HOME: a source inside the workspace's own storage is refused
    db = make_source(source_dir, 60, 200)

    # concurrent source connections, measured at the pool
    held, peak, lock = [0], [0], threading.Lock()

    @event.listens_for(Engine, "checkout")
    def _out(*_a):
        with lock:
            held[0] += 1
            peak[0] = max(peak[0], held[0])

    @event.listens_for(Engine, "checkin")
    def _in(*_a):
        with lock:
            held[0] -= 1

    log: list[str] = []
    many = pipeline(db, "many", [f"t{i}" for i in range(60)], max_parallel=3)
    run(many, log)
    state = store.task_state(many["id"])
    check("60 tables (more than the old pool of 15) are all loaded", len(loaded("many_")) == 60, f"{len(loaded('many_'))} loaded; log tail: {log[-2:]}")
    check("the source never sees more than ceiling + 1 connections at once", peak[0] <= 3 + 1, f"peak {peak[0]}")
    check("reads really run in parallel (more than one chunk at once)", peak[0] >= 3, f"peak {peak[0]}")
    check("the level grew from 2 to the ceiling and the API reports current, peak and ceiling", state["concurrency"]["peak"] == 3 and state["concurrency"]["ceiling"] == 3
          and 1 <= state["concurrency"]["current"] <= 3, str(state["concurrency"]))
    check("progress is logged and ends at the total", any("read 60 of 60 tables" in line for line in log), str(log[-3:]))
    check("the run log shows the concurrency", any("concurrency" in line and "ceiling 3" in line for line in log), str(log[-3:]))
    check("a run closes the connections it opened", held[0] == 0, f"{held[0]} still checked out")
    default = pipeline(db, "dflt", [f"t{i}" for i in range(20)])
    peak[0] = 0
    run(default, [])
    check("the default ceiling is 5 (peak connections at most 6)", store.task_state(default["id"])["concurrency"]["ceiling"] == 5 and peak[0] <= 6, f"peak {peak[0]}")

    # one broken table: the others are still loaded, the run fails naming exactly it
    log2: list[str] = []
    bad = pipeline(db, "bad", ["t0", "t1", "no_such_table", "t2", "t3", "t4", "t5"])
    try:
        run(bad, log2)
        check("a missing table fails the run", False, "no error raised")
    except IngestError as e:
        msg = str(e)
        check("a missing table fails the run and is named", "no_such_table" in msg and "1 of 7" in msg, msg)
        check("the other tables were still loaded (one bad table does not hide the rest)", {f"bad_t{i}" for i in range(6)} <= loaded("bad_"), str(loaded("bad_")))
        check("the failed table is recorded with its error", [t["table"] for t in store.list_tasks(bad["id"], "failed", 10, 0)[0]] == ["bad_no_such_table"])

    # a transient failure of a read is retried and the run succeeds; the concurrency is halved
    real_extract, calls = sources.extract_chunks, [0]

    def flaky(*a, **kw):
        calls[0] += 1
        if calls[0] == 1:
            raise sa.exc.OperationalError("select", {}, Exception("connection reset by peer"))
        return real_extract(*a, **kw)

    sources.extract_chunks = flaky  # type: ignore[assignment]
    database.time.sleep = lambda _s: None  # no real pause in a check
    try:
        log3: list[str] = []
        run(pipeline(db, "flaky", ["t0", "t1", "t2"]), log3)
        check("a transient failure is retried and the run succeeds", calls[0] >= 2 and any("retrying in" in line for line in log3) and len(loaded("flaky_")) == 3, f"calls {calls[0]} log {log3}")
    except IngestError as e:
        check("a transient failure is retried and the run succeeds", False, str(e))
    finally:
        sources.extract_chunks = real_extract  # type: ignore[assignment]

    # 10,000 table configuration: the task list is streamed from the configuration, one task per table
    big = {"tables": [{"name": f"t{i}", "schema_name": None, "cursor": None, "primary_key": ["id"]} for i in range(10_000)]}
    specs = list(database._specs(big, "p_"))
    check("10,000 tables become 10,000 tasks, none lost or doubled", len(specs) == 10_000 and len({s["table"] for s in specs}) == 10_000)

    # a source is only ever read: the connection itself refuses a write (SQLite here; PostgreSQL and MySQL sessions are set read-only in sources._connect_args)
    eng = sources.database_engine(pipeline(db, "ro", ["t0"])["source"], 2)
    try:
        with eng.connect() as c:
            try:
                c.execute(sa.text("insert into t0 values (999999, 'must not be written')"))
                c.commit()
                check("a write through a source connection is refused", False, "the insert succeeded")
            except sa.exc.OperationalError as e:
                check("a write through a source connection is refused", "readonly" in str(e).lower() or "read-only" in str(e).lower(), str(e)[:120])
        with eng.connect() as c:
            check("a read through it still works", c.execute(sa.text("select count(*) from t0")).scalar() == 200)
    finally:
        eng.dispose()

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # worker threads of the app may outlive the checks
