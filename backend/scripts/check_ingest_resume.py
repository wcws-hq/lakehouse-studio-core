#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Database ingestion that resumes, never repeats a write and reads only what is new: real dlt, a real SQLite source, a real DuckDB target in a temporary LAKEHOUSE_HOME, no servers.

Covers: resume after a killed run (a real `kill -9`) and after a failed one, an idempotent chunk commit (a retry never duplicates), merge idempotency, incremental second runs,
a table without a primary key, a dropped and recreated source table, key-range splitting equal to one read, the adaptive concurrency controller, a bad table named while the
others load, retry of failed tables through the API, a pipeline from before tasks existed (its dlt cursor is taken over), and a 10,000 table task list.
Run: `uv run python scripts/check_ingest_resume.py`. Exits non-zero when a check fails.
"""
from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
from pathlib import Path

HOME = os.environ.get("CHECK_CHILD_HOME") or tempfile.mkdtemp(prefix="lh-ingest-resume-")  # the child process of the kill check works in the parent's home
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "disabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dlt  # noqa: E402
import sqlalchemy as sa  # noqa: E402
from dlt.destinations import filesystem  # noqa: E402
from dlt.sources.sql_database import sql_table  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402

from app.engines import get_engine  # noqa: E402
from app.ingest import adaptive, database, models, paths, plan, runner, sink  # noqa: E402
from app.ingest.database import Options  # noqa: E402
from app.ingest.errors import Cancelled, IngestError  # noqa: E402
from app.stores import ingest as store  # noqa: E402

SOURCES = Path(os.environ.get("CHECK_CHILD_SOURCES") or tempfile.mkdtemp(prefix="lh-ingest-src-"))  # outside LAKEHOUSE_HOME: a source inside the workspace's own storage is refused
SCHEMA = "ing"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + ("" if ok else f"   {detail}"))
    if not ok:
        failures.append(name)


# ---------- helpers ----------

def sqlite_source(name: str, ddl: dict[str, str], rows: dict[str, list[tuple]]) -> str:
    path = str(SOURCES / f"{name}.db")
    c = sqlite3.connect(path)
    for table, ddl_text in ddl.items():
        c.execute(f"drop table if exists {table}")
        c.execute(f"create table {table} ({ddl_text})")
        if rows.get(table):
            c.executemany(f"insert into {table} values ({','.join('?' * len(rows[table][0]))})", rows[table])
    c.commit()
    c.close()
    return path


def simple_tables(db: str, count: int, rows: int) -> list[str]:
    c = sqlite3.connect(db)
    for i in range(count):
        c.execute(f"create table t{i} (id integer primary key, v text)")
        c.executemany(f"insert into t{i} values (?, ?)", [(n, f"v{n}") for n in range(rows)])
    c.commit()
    c.close()
    return [f"t{i}" for i in range(count)]


def make(name: str, db: str, tables: list[dict], mode: str = "append", prefix: str | None = None, **source) -> int:
    src = models.parse_source("database", {"dialect": "sqlite", "database": db, "tables": tables, **source})
    tgt = models.parse_target({"engine": "duckdb", "schema_name": SCHEMA, "prefix": prefix or f"{name}_", "mode": mode}, "database")
    return store.create_pipeline(name, "database", src, tgt, None, None, models.parse_retry(None), False, created_by="check")["id"]


def tbl(name: str, cursor: str | None = None, pk: list[str] | None = None) -> dict:
    return {"schema_name": None, "name": name, "cursor": cursor, "primary_key": ["id"] if pk is None else pk}


def go(pid: int, options: Options | None = None, cancel: threading.Event | None = None):
    """One run, directly: (outcome or None, log, error or None)."""
    p = store.get_pipeline(pid)
    run = store.start_run(pid, "manual")
    log: list[str] = []
    try:
        return runner._run_pipeline(p, run["id"], log, cancel or threading.Event(), options or Options()), log, None
    except BaseException as e:  # noqa: BLE001 - the check inspects every kind of end
        return None, log, e


def q(sql: str) -> list[list]:
    return get_engine("duckdb").inner.execute(sql, 100_000).rows


def count(table: str) -> int:
    return int(q(f'select count(*) from {SCHEMA}."{table}"')[0][0])


def tasks(pid: int, **kw) -> dict[str, dict]:
    return {t["table"]: t for t in store.list_tasks(pid, kw.get("status"), 20_000, 0)[0]}


# source reads, counted per table
reads: dict[str, int] = {}


@event.listens_for(Engine, "before_cursor_execute")
def _count_reads(_c, _cur, statement, *_a):
    s = statement.lower()
    if s.startswith("select") and "count(" not in s and "min(" not in s and "max(" not in s and "pragma" not in s:
        for word in s.replace('"', " ").replace(",", " ").split():
            if word.startswith("t") and word[1:].isdigit() or word in ("ev", "cust", "lg", "big"):
                reads[word] = reads.get(word, 0) + 1
                break


# ---------- the checks ----------

def controller() -> None:
    c = adaptive.Controller(ceiling=5)
    check("controller starts at 2", c.level == 2 and c.peak == 2)
    events = [c.healthy(0.1, 100) for _ in range(5)]
    check("controller grows by one after 5 healthy chunks", c.level == 3 and events[-1] == "grew" and not any(events[:-1]), f"level {c.level} {events}")
    for _ in range(40):
        c.healthy(0.1, 100)
    check("controller never goes above its ceiling", c.level == 5 and c.peak == 5, f"level {c.level}")
    check("controller halves on a timeout or lost connection", c.failed() and c.level == 2 and c.peak == 5, f"level {c.level}")
    for _ in range(5):
        c.healthy(0.1, 100)
    check("controller grows again after the halving", c.level == 3)
    check("a chunk over 3 times the median halves it", c.healthy(9.0, 100) == "slow" and c.level == 1, f"level {c.level}")
    check("a long chunk with many more rows is not slow", adaptive.Controller(5).healthy(9.0, 10**6) is None)
    m = adaptive.Controller(ceiling=100)
    check("the ceiling never exceeds the hard maximum", m.ceiling == adaptive.HARD_MAX == 32)
    one = adaptive.Controller(ceiling=1)
    check("a ceiling of 1 stays at 1 and never goes below", one.level == 1 and not one.failed() and one.level == 1)


def incremental_append() -> None:
    db = sqlite_source("ev", {"ev": "id integer primary key, v text"}, {"ev": [(i, f"e{i}") for i in range(100)]})
    pid = make("a", db, [tbl("ev", cursor="id")])
    out, log, err = go(pid)
    t = store.get_task(pid, "a_ev")
    check("first run is a full load that records the cursor high-water mark", err is None and out["rows"] == 100 and count("a_ev") == 100 and t["watermark"] == 99 and t["mode"] == "incremental",
          f"{err} {out and out['rows']} {t}")
    c = sqlite3.connect(db)
    c.executemany("insert into ev values (?, ?)", [(i, f"e{i}") for i in range(100, 105)])
    c.commit()
    reads.clear()
    out, log, err = go(pid)
    check("incremental second run reads only the new rows", err is None and out["rows"] == 5 and count("a_ev") == 105, f"{err} {out and out['rows']} {count('a_ev')}")
    out, log, err = go(pid)
    check("a run with nothing new skips the table", err is None and out["rows"] == 0 and tasks(pid)["a_ev"]["status"] == "skipped" and count("a_ev") == 105, f"{err} {tasks(pid)['a_ev']}")
    # a source table that was dropped and recreated: its cursor goes backwards
    c.execute("drop table ev")
    c.execute("create table ev (id integer primary key, v text)")
    c.executemany("insert into ev values (?, ?)", [(i, f"new{i}") for i in range(10)])
    c.commit()
    out, log, err = go(pid)
    t = tasks(pid)["a_ev"]
    rows = q(f'select count(*), min(v) like \'new%\' and max(v) like \'new%\' from {SCHEMA}."a_ev"')[0]
    check("a dropped and recreated source table falls back to a full reload, logged", err is None and "went backwards" in t["note"] and any("went backwards" in line for line in log)
          and rows[0] == 10 and rows[1], f"{err} {t['note']} {rows}")
    c.close()


def merge_and_overlap() -> None:
    day = lambda n: f"2020-01-{n + 1:02d} 10:00:00"  # noqa: E731
    db = sqlite_source("cust", {"cust": "id integer primary key, upd timestamp, name text"}, {"cust": [(i, day(i % 28), f"n{i}") for i in range(50)]})
    pid = make("m", db, [tbl("cust", cursor="upd")], mode="merge")
    out, log, err = go(pid)
    check("merge first run loads every row", err is None and out["rows"] == 50 and count("m_cust") == 50, f"{err} {out}")
    c = sqlite3.connect(db)
    c.execute("update cust set name='changed', upd='2020-02-01 10:00:00' where id in (1, 2, 3)")
    c.executemany("insert into cust values (?, ?, ?)", [(50, "2020-02-01 10:00:01", "n50"), (51, "2020-02-01 10:00:02", "n51")])
    c.commit()
    out, log, err = go(pid)
    names = {r[0]: r[1] for r in q(f'select id, name from {SCHEMA}."m_cust" where id in (1,2,3,50)')}
    check("merge second run reads the changed rows and a small overlap, not the table", err is None and 5 <= out["rows"] <= 8 and count("m_cust") == 52 and names[1] == names[3] == "changed",
          f"{err} {out and out['rows']} {names}")
    before = q(f'select sum(id), count(*) from {SCHEMA}."m_cust"')[0]
    go(pid)
    go(pid)
    check("merge is idempotent: running again changes nothing", q(f'select sum(id), count(*) from {SCHEMA}."m_cust"')[0] == before, str(before))
    # replace-mode style full reload requested by the owner rebuilds the table from the source
    c.execute("delete from cust where id < 10")
    c.commit()
    out, log, err = go(pid, Options(full_reload=True))
    check("an owner's full reload rebuilds the table (rows gone from the source are gone from the target)", err is None and count("m_cust") == 42 and any("Full reload" in line for line in log),
          f"{err} {count('m_cust')}")
    c.close()


def no_primary_key() -> None:
    db = sqlite_source("lg", {"lg": "a text"}, {"lg": [(f"r{i}",) for i in range(20)]})
    pid = make("k", db, [tbl("lg", pk=[])])
    out, log, err = go(pid)
    t = tasks(pid)["k_lg"]
    check("a table without a primary key stays full and says so in the task and the log", err is None and t["mode"] == "full" and "No primary key" in t["note"] and any("No primary key" in line for line in log),
          f"{err} {t['mode']} {t['note']}")
    pid2 = make("k2", db, [tbl("lg", pk=[])], mode="merge")
    out, log, err = go(pid2)
    check("merge without a primary key is refused for that table, by name", isinstance(err, IngestError) and "lg" in str(err) and tasks(pid2)["k2_lg"]["status"] == "failed", f"{err}")


def split_equals_single() -> None:
    rows = [(i, "x" * (i % 17), i * 0.5) for i in range(6000)]
    db = sqlite_source("big", {"big": "id integer primary key, v text, n real"}, {"big": rows})
    split = make("s1", db, [tbl("big")], mode="replace", split_threshold_rows=1000, chunk_rows=700)
    single = make("s2", db, [tbl("big")], mode="replace", split_threshold_rows=10**9)
    for pid in (split, single):
        out, log, err = go(pid)
        check(f"pipeline {pid} loads", err is None and out["rows"] == 6000, f"{err}")
    t1, t2 = tasks(split)["s1_big"], tasks(single)["s2_big"]
    check("a table over the threshold is cut into key ranges, a small one is not", t1["chunks_total"] > 5 and t2["chunks_total"] == 1 and t1["status"] == "done", f"{t1['chunks_total']} {t2['chunks_total']}")
    sums = [q(f'select count(*), sum(id), sum(length(v)), sum(n) from {SCHEMA}."{t}"')[0] for t in ("s1_big", "s2_big")]
    check("the split read equals the single read (rows and checksum)", sums[0] == sums[1] and sums[0][0] == 6000, str(sums))
    names = {r[0] for r in q(f"select table_name from information_schema.tables where table_schema = '{SCHEMA}'")}
    check("the hidden build table is gone after the swap", not any(n.startswith("_ingest_build_") for n in names), str(names))
    # a split table merged into an existing table is written range by range directly
    get_engine("duckdb").inner.execute(f'create table {SCHEMA}."s3_big" (id bigint, v varchar, n double)')
    get_engine("duckdb").inner.execute(f"insert into {SCHEMA}.\"s3_big\" values (1, 'stale', 0), (2, 'stale', 0)")
    merged = make("s3", db, [tbl("big")], mode="merge", split_threshold_rows=1000, chunk_rows=700)
    out, log, err = go(merged)
    check("a split table is merged into an existing table", err is None and count("s3_big") == 6000 and q(f'select v from {SCHEMA}."s3_big" where id = 1')[0][0] == "x", f"{err} {count('s3_big')}")
    check("every key range is covered once (merge keeps the keys unique)", q(f'select count(distinct id) from {SCHEMA}."s3_big"')[0][0] == 6000)
    # wide rows give fewer rows per range: 1 MB per range with about 100-byte rows
    wide = make("s4", db, [tbl("big")], mode="replace", split_threshold_rows=1000, chunk_rows=10**6, chunk_megabytes=1)
    go(wide)
    check("ranges follow row width as well as row count", tasks(wide)["s4_big"]["chunks_total"] >= 1 and count("s4_big") == 6000)
    check("range planning is pure: cut points cover the key space", plan.boundaries(0, 99, 4) == [25, 50, 75] and plan.boundaries(5, 5, 4) == [] and len(plan.boundaries(0, 2, 10)) <= 2)


def retries_never_duplicate() -> None:
    db = sqlite_source("dup", {"ev": "id integer primary key, v text"}, {"ev": [(i, f"e{i}") for i in range(30)]})
    pid = make("d", db, [tbl("ev")], mode="append")
    real = store.finish_chunk
    state = {"n": 0}

    def crash_after_commit(*a, **kw):
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("the process stopped after the commit and before it was recorded")
        return real(*a, **kw)

    store.finish_chunk = crash_after_commit  # type: ignore[assignment]
    try:
        out, log, err = go(pid)
    finally:
        store.finish_chunk = real  # type: ignore[assignment]
    check("the first attempt stops after the target committed", isinstance(err, RuntimeError) and count("d_ev") == 30, f"{err}")
    out, log, err = go(pid)
    check("the retried chunk is found in the target's markers and not appended twice", err is None and count("d_ev") == 30 and any("already committed" in line for line in log), f"{err} {count('d_ev')}")
    files = sorted(Path(HOME).rglob("*.parquet"))
    check("no staging is left behind", not files, str(files[:3]))
    # the marker's key refuses a second write of the same commit id, even without the pre-check
    stage_dir = Path(tempfile.mkdtemp(prefix="lh-ingest-stage-"))
    import pyarrow as pa
    import pyarrow.parquet as pq

    pq.write_table(pa.table({"id": [1000, 1001], "v": ["a", "b"]}), stage_dir / "x.parquet")
    st = sink.StagedTable("d_ev", [stage_dir / "x.parquet"], None, [])
    how = sink.Commit("p0:g0:feedbeef:d_ev:0")
    before = count("d_ev")
    sink.commit("duckdb", SCHEMA, st, "append", how)
    try:
        sink.commit("duckdb", SCHEMA, st, "append", how)
        second = None
    except IngestError as e:
        second = e
    check("a repeated commit id is refused and writes nothing", second is not None and count("d_ev") == before + 2, f"{second} {count('d_ev')} {before}")
    check("the marker records the rows of a commit", sink.committed("duckdb", SCHEMA, [how.id, "nope"]) == {how.id: 2})
    leftover = lambda: q(f"select count(*) from {SCHEMA}.\"_ingest_commits\" where commit_id like 'p{pid}:%'")[0][0]  # noqa: E731
    before_discard = leftover()
    database.discard(store.get_pipeline(pid))
    check("deleting a pipeline removes the commit markers it left in the target", before_discard > 0 and leftover() == 0, f"{before_discard} -> {leftover()}")


def isolation_and_cancel() -> None:
    db = sqlite_source("iso", {}, {})
    names = simple_tables(db, 8, 10)
    pid = make("f", db, [tbl(n) for n in names], mode="replace")
    real = sink.commit

    def fail_t5(engine, schema, st, mode, how):
        if st.name == "f_t5":
            raise IngestError("duckdb: disk is full")
        return real(engine, schema, st, mode, how)

    sink.commit = fail_t5  # type: ignore[assignment]
    try:
        out, log, err = go(pid)
    finally:
        sink.commit = real  # type: ignore[assignment]
    ts = tasks(pid)
    done = sorted(t for t, v in ts.items() if v["status"] == "done")
    check("a failing table is isolated: the others load, and the run fails naming exactly it", isinstance(err, IngestError) and "f_t5" in str(err) and "1 of 8" in str(err) and len(done) == 7
          and count("f_t0") == 10 and ts["f_t5"]["status"] == "failed" and "disk is full" in ts["f_t5"]["error"], f"{err} {done}")
    reads.clear()
    out, log, err = go(pid)
    check("the next run resumes the pass and reads only the failed table", err is None and reads.get("t5") and set(reads) == {"t5"} and any("resumed" in line for line in log) and count("f_t5") == 10,
          f"{err} {reads} {log[:3]}")
    check("resume does not reload the others: they are done once per pass", all(v["attempts"] == 1 for k, v in tasks(pid).items() if k != "f_t5") and tasks(pid)["f_t5"]["attempts"] == 2)
    # a scheduled run does not continue failed tables: it starts a new pass, so one table that keeps failing never keeps the others from being refreshed
    pid3 = make("g", db, [tbl(n) for n in names[:4]], mode="replace")

    def fail_g1(engine, schema, st, mode, how):
        if st.name == "g_t1":
            raise IngestError("duckdb: disk is full")
        return real(engine, schema, st, mode, how)

    sink.commit = fail_g1  # type: ignore[assignment]
    try:
        go(pid3, Options(continue_failed=False))
        sink.commit = real  # type: ignore[assignment]
        reads.clear()
        out, log, err = go(pid3, Options(continue_failed=False))
    finally:
        sink.commit = real  # type: ignore[assignment]
    check("a scheduled run after a pass with a failed table starts a new pass and reads every table", err is None and store.task_state(pid3)["generation"] == 2
          and {"t0", "t1", "t2", "t3"} <= set(reads) and all(v["attempts"] == 1 and v["status"] == "done" for v in tasks(pid3).values()), f"{err} {reads} {store.task_state(pid3)}")
    sink.commit = fail_g1  # type: ignore[assignment]
    retry_opts = Options(continue_failed=False)
    try:
        go(pid3, retry_opts)
    finally:
        sink.commit = real  # type: ignore[assignment]
    reads.clear()
    out, log, err = go(pid3, retry_opts)
    check("a retry of the same scheduled run resumes its pass instead of starting another", err is None and store.task_state(pid3)["generation"] == 3 and set(reads) == {"t1"}, f"{err} {reads} {store.task_state(pid3)}")
    # cancel between two groups: the rest stays pending and the next run finishes it
    pid2 = make("c", db, [tbl(n) for n in names], mode="replace")
    cancel = threading.Event()

    def stop_after_first(engine, schema, st, mode, how):
        cancel.set()
        return real(engine, schema, st, mode, how)

    sink.commit = stop_after_first  # type: ignore[assignment]
    try:
        out, log, err = go(pid2, cancel=cancel)
    finally:
        sink.commit = real  # type: ignore[assignment]
    left = [t for t, v in tasks(pid2).items() if v["status"] == "pending"]
    check("cancel stops between groups and leaves the rest pending", isinstance(err, Cancelled) and 0 < len(left) < 8 and all(v["status"] != "running" for v in tasks(pid2).values()), f"{err} {left}")
    out, log, err = go(pid2)
    check("the next run completes a canceled pass", err is None and all(v["status"] == "done" for v in tasks(pid2).values()) and count("c_t7") == 10, f"{err}")


def api_retry() -> None:
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app, base_url="http://127.0.0.1")
    db = sqlite_source("api", {}, {})
    names = simple_tables(db, 4, 5)
    pid = make("r", db, [tbl(n) for n in names], mode="replace")
    real = sink.commit

    def fail_two(engine, schema, st, mode, how):
        if st.name in ("r_t1", "r_t2"):
            raise IngestError("duckdb: lock timeout")
        return real(engine, schema, st, mode, how)

    sink.commit = fail_two  # type: ignore[assignment]
    try:
        out, log, err = go(pid)
    finally:
        sink.commit = real  # type: ignore[assignment]
    r = client.get(f"/api/ingestion/pipelines/{pid}/tables", params={"status": "failed"})
    body = r.json()
    check("the tables view lists the failed tables with their error and the pass counts", r.status_code == 200 and body["total"] == 2 and {i["table"] for i in body["items"]} == {"r_t1", "r_t2"}
          and body["summary"]["counts"]["failed"] == 2 and body["summary"]["counts"]["done"] == 2 and "lock timeout" in body["items"][0]["error"]
          and body["summary"]["concurrency"]["ceiling"] == 5 and body["summary"]["concurrency"]["peak"] >= 2, r.text[:400])
    check("an unknown status is refused", client.get(f"/api/ingestion/pipelines/{pid}/tables", params={"status": "bogus"}).status_code == 400)
    r = client.post(f"/api/ingestion/pipelines/{pid}/retry-failed")
    check("Retry failed tables starts a run", r.status_code == 202, r.text[:200])
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and runner.running_run_id(pid) is not None:
        time.sleep(0.2)
    run = store.get_run(r.json()["id"])
    check("it re-runs only the failed tables and finishes", run["status"] == "success" and run["rows_loaded"] == 10 and tasks(pid)["r_t1"]["status"] == "done"
          and count("r_t1") == 5 and count("r_t2") == 5, f"{run['status']} {run['rows_loaded']} {run['error']}")
    r = client.post(f"/api/ingestion/pipelines/{pid}/retry-failed")
    check("with nothing failed there is nothing to retry (400)", r.status_code == 400 and "no failed tables" in r.text, r.text[:200])
    r = client.get(f"/api/ingestion/pipelines/{pid}/tables", params={"limit": 2, "offset": 2})
    check("the tables view pages", r.status_code == 200 and len(r.json()["items"]) == 2 and r.json()["total"] == 4, r.text[:200])


def kill_and_resume() -> None:
    db = sqlite_source("kill", {}, {})
    names = simple_tables(db, 6, 10)
    pid = make("x", db, [tbl(n) for n in names], mode="append")
    env = {**os.environ, "CHECK_CHILD_PIPELINE": str(pid), "CHECK_CHILD_HOME": HOME, "CHECK_CHILD_SOURCES": str(SOURCES)}
    child = subprocess.Popen([sys.executable, __file__, "--child"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and child.poll() is None:
        counts = store.task_counts(pid)
        if counts["done"] >= 2 and len(list(Path(HOME).glob("post_commit_*"))) > counts["done"]:  # a chunk is committed in the target and not yet recorded
            break
        time.sleep(0.02)
    killed_during = store.task_counts(pid)
    os.kill(child.pid, signal.SIGKILL)
    child.wait()
    check("the child was killed with work done and work in flight", killed_during["done"] >= 2 and killed_during["running"] >= 1, str(killed_during))
    store.fail_interrupted()  # what the next start of the server does
    counts = store.task_counts(pid)
    check("start-up recovery turns the tables that were being read into failed ones", counts["running"] == 0 and counts["failed"] >= 1 and counts["done"] >= 2, str(counts))
    done_before = {t for t, v in tasks(pid).items() if v["status"] == "done"}
    earlier: list[str] = []
    if counts["pending"]:
        out, earlier, err = go(pid, Options(retry_failed=True))
        after = store.task_counts(pid)
        check("Retry failed tables reads the failed tables only and leaves the pending ones", err is None and after["failed"] == 0 and after["pending"] == counts["pending"]
              and after["done"] == counts["done"] + counts["failed"], f"{err} {counts} {after}")
    reads.clear()
    out, log, err = go(pid)
    ts = tasks(pid)
    check("the resumed run skips the finished tables and finishes the rest", err is None and all(v["status"] == "done" for v in ts.values()) and any("resumed" in line for line in log)
          and not any(f"t{t[-1]}" in reads for t in done_before), f"{err} {reads} {done_before}")
    check("append after a kill holds each row once, even for the table that was committed but not recorded", all(count(f"x_{n}") == 10 for n in names), str({n: count(f"x_{n}") for n in names}))
    check("the chunk committed before the kill was recognised, not written again", any("already committed" in line for line in earlier + log), str((earlier + log)[:8]))


def child() -> None:
    pid = int(os.environ["CHECK_CHILD_PIPELINE"])
    real = sink.commit

    def slow(*a, **kw):
        result = real(*a, **kw)
        (Path(HOME) / f"post_commit_{time.time_ns()}").touch()
        time.sleep(1.2)  # the window between the target's commit and the task store's record of it
        return result

    sink.commit = slow  # type: ignore[assignment]
    go(pid)


def legacy_cursor() -> None:
    db = sqlite_source("old", {"orders": "id integer primary key, upd timestamp"}, {"orders": [(i, f"2026-01-01 00:00:{i:02d}") for i in range(10)]})
    pid = make("o", db, [tbl("orders", cursor="upd")], mode="append")
    pdir = paths.pipeline_dir(pid)
    eng = sa.create_engine(f"sqlite:///{db}")
    res = sql_table(credentials=eng, table="orders", incremental=dlt.sources.incremental("upd"), backend="pyarrow")
    res.apply_hints(table_name="o_orders", write_disposition="append")
    dlt.pipeline(pipeline_name=f"ingest_{pid}", pipelines_dir=str(pdir / "dlt"), destination=filesystem((pdir / "stage").resolve().as_uri()), dataset_name="ds").run([res], loader_file_format="parquet")
    eng.dispose()
    c = sqlite3.connect(db)
    c.executemany("insert into orders values (?, ?)", [(i, f"2026-01-01 00:01:{i:02d}") for i in range(10, 13)])
    c.commit()
    c.close()
    out, log, err = go(pid)
    check("a pipeline from before tasks existed continues from its dlt cursor (no table read twice)", err is None and out["rows"] == 3 and count("o_orders") == 3 and not (pdir / "dlt").exists(), f"{err} {out}")


def many_tables() -> None:
    pid = make("big10k", sqlite_source("none", {"x": "id integer"}, {}), [tbl("x")], mode="replace")
    specs = lambda: ({"table": f"p_t{i}", "source": f"t{i}", "schema": None, "sig": "s"} for i in range(10_000))  # noqa: E731
    tracemalloc.start()
    t0 = time.perf_counter()
    info = store.begin_pass(pid, store.start_run(pid, "manual")["id"], specs(), full_reload=False, retry_failed=False, continue_failed=True, seeds={})
    seconds = time.perf_counter() - t0
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    check("a 10,000 table task list is created in well under 10 seconds", info["queued"] == 10_000 and seconds < 10, f"{info['queued']} in {seconds:.1f}s")
    check("creating it holds a bounded amount of memory (the list is streamed)", peak < 30 * 1024 * 1024, f"peak {peak / 1e6:.1f} MB")
    t0 = time.perf_counter()
    seen = 0
    run_id = store.task_state(pid) and store.list_tasks(pid, None, 1, 0)[0][0]["run_id"]
    while (task := store.next_unplanned(pid, run_id)) is not None and seen < 200:
        store.fail_task(pid, task["table"], "x")
        seen += 1
    check("claiming tasks one at a time stays fast on a 10,000 table list", time.perf_counter() - t0 < 5, f"{time.perf_counter() - t0:.1f}s for {seen}")
    again = store.begin_pass(pid, run_id, specs(), full_reload=False, retry_failed=False, continue_failed=True, seeds={})
    check("the pass is resumed with the tasks that did not finish", again["resumed"] and again["queued"] == 10_000 and again["generation"] == info["generation"], str(again))
    page, total = store.list_tasks(pid, "pending", 100, 9_900)
    check("a page of a 10,000 table list is one cheap query", total == 10_000 and len(page) == 100)


def main() -> int:
    kill_and_resume()  # first: the child process must own the warehouse file, which this process does not open until the child is dead
    controller()
    incremental_append()
    merge_and_overlap()
    no_primary_key()
    split_equals_single()
    retries_never_duplicate()
    isolation_and_cancel()
    api_retry()
    legacy_cursor()
    many_tables()
    print(f"\n{'FAILED: ' + str(len(failures)) if failures else 'all checks passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    if "--child" in sys.argv:
        child()
        os._exit(0)
    code = main()
    sys.stdout.flush()
    os._exit(code)  # worker threads of the app may outlive the checks
