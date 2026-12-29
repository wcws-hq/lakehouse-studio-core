#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for robustness defects found by a static pass over the backend. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_static_robustness.py

Runs in-process against a throwaway LAKEHOUSE_HOME (no workspace data is touched, no server is started). It checks that:

  indexes       the stores' schemas run twice on the same file without error, and the list and lookup queries of growing tables (agent conversation
                messages and runs, eval runs, review items by project, Vyx conversations and benchmarks, sharing grants and activity, job runs by
                start, serverless segments, the audit trail by actor and action) are answered from an index (`explain query plan`), not a table scan
  kg build      a build whose first step fails (the store cannot record it) releases the build lock: the next build fails the same way instead of
                answering "already running" until the process restarts
  schedulers    a tick of the ingestion and knowledge graph schedulers that fails is logged, and the loop goes on
  sharing       a shared table whose catalog cannot be asked (the Unity Catalog server is stopped) is reported as "not available" with the reason,
                not as an HTTP 500 for the whole share
  logo          an uploaded logo above the documented pixel cap is refused before it is decoded (Pillow only warns up to twice the cap)
  restore       an in-place restore that fails after the environment was stopped says in its result when the environment could not be started again, and
                deleting folders at the end of a restore does not block the event loop of the control process
  rules         a health rule whose threshold is NaN or infinite is refused (a NaN stored in the rules made every response that lists them fail)
  timeout       a fetch from a peer that accepts the connection and never answers fails within its timeout
"""
import io
import logging
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-static-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "disabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

failures: list[str] = []


def check(name: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        failures.append(name)


def plan(db: sqlite3.Connection, sql: str, *args: object) -> str:
    return " | ".join(r[3] for r in db.execute("explain query plan " + sql, args))


def uses_index(db: sqlite3.Connection, name: str, sql: str, index: str, *args: object) -> None:
    text = plan(db, sql, *args)
    check(f"index    {name} uses {index}", f"INDEX {index}" in text and "TEMP B-TREE" not in text)


def index_checks() -> None:
    from app.stores import agents, docintel, jobs, serverless, settings, sharing, vyx

    def fresh(schema: str) -> sqlite3.Connection:
        db = sqlite3.connect(":memory:")
        db.executescript(schema)
        before = sorted(r[1] for t in [r[0] for r in db.execute("select name from sqlite_master where type = 'table'")] for r in db.execute(f"pragma index_list({t})"))
        try:
            db.executescript(schema)
            again = sorted(r[1] for t in [r[0] for r in db.execute("select name from sqlite_master where type = 'table'")] for r in db.execute(f"pragma index_list({t})"))
            check(f"twice    {len(before)} indexes survive a second run of the schema", before == again)
        except sqlite3.Error as e:
            check(f"twice    schema runs twice ({e})", False)
        return db

    a = fresh(agents._SCHEMA)
    uses_index(a, "conversation message count", "select count(*) from conv_messages where conversation_id = ?", "conv_messages_conversation", "x")
    uses_index(a, "conversation messages in order", "select role from conv_messages where conversation_id = ? order by id", "conv_messages_conversation", "x")
    uses_index(a, "last eval run of a set", "select max(started_at) from eval_runs where set_id = ?", "eval_runs_set", "x")
    uses_index(a, "run retention scan", "select run_id from runs where status != 'running' and started_at < ? order by started_at limit 10", "runs_started", "2000")

    d = fresh(docintel._SCHEMA)
    uses_index(d, "review items of a project", "select * from review_items where project_id = ? and status = ?", "review_items_project", "p", "open")

    v = fresh(vyx._SCHEMA)
    uses_index(v, "conversations of a space", "select * from conversations where space_id = ? order by updated_at desc", "conversations_space", "s")
    uses_index(v, "benchmarks of a space", "select * from benchmarks where space_id = ? order by created_at", "benchmarks_space", "s")
    uses_index(v, "benchmark runs of a space", "select id from bench_runs where space_id = ? order by created_at desc", "bench_runs_space", "s")
    uses_index(v, "results of a benchmark run", "select * from bench_results where run_id = ? order by created_at", "bench_results_run", "r")

    s = fresh(sharing._SCHEMA)
    uses_index(s, "shares of a recipient", "select share_id from grants where recipient_id = ?", "grants_recipient", "r")
    uses_index(s, "last activity of a recipient", "select max(ts) from activity where recipient_id = ?", "activity_recipient", "r")

    j = fresh(jobs._SCHEMA)
    uses_index(j, "job runs newest first", "select * from job_runs order by coalesce(start_time, created_at) desc, id desc limit 50", "job_runs_started")

    sv = fresh(serverless._SCHEMA)
    uses_index(sv, "open segment of a cluster", "select 1 from segments where cluster_id = ? and ended_at is null", "segments_cluster", "c")

    st = fresh(settings.SCHEMA)
    uses_index(st, "audit actors", "select distinct actor from audit order by actor", "audit_actor")
    uses_index(st, "audit actions", "select distinct action from audit", "audit_action")
    uses_index(st, "audit rows of an actor", "select * from audit where actor = ? order by id desc limit 25", "audit_actor", "a")

    # the real bootstrap of a store that migrates: a second process start finds everything in place
    for _ in range(2):
        agents._db._ready = None
        with agents._db.connect() as c:
            have = {r[1] for r in c.execute("pragma index_list(conv_messages)")}
    check("twice    the agents store opens twice on one file and has its message index", "conv_messages_conversation" in have)


class _Stop(Exception):
    """Ends a scheduler loop under test."""


def _capture() -> tuple[logging.Handler, list[logging.LogRecord]]:
    records: list[logging.LogRecord] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    return Collect(level=logging.DEBUG), records


def kg_checks() -> None:
    from app.kg import build
    from app.stores import kg as kg_store

    handler, records = _capture()
    log = logging.getLogger("uvicorn.error")
    log.addHandler(handler)
    log.propagate = False  # the failures below are the point of the check: keep them out of its output
    original = kg_store.start_build

    def broken(*_a: object, **_k: object) -> int:
        raise RuntimeError("the store is locked")

    kg_store.start_build = broken
    outcomes: list[str] = []
    try:
        for _ in range(2):
            try:
                build.run("manual", "check")
            except build.Busy:
                outcomes.append("busy")
            except RuntimeError:
                outcomes.append("error")
    finally:
        kg_store.start_build = original
    check("kg       a build that cannot start fails the same way every time, never 'already running'", outcomes == ["error", "error"])
    check("kg       the build lock and state are free after the failure", not build._lock.locked() and not build._state["running"])
    check("kg       a build that cannot start is logged", sum("could not start" in r.getMessage() for r in records) == 2)

    records.clear()
    me = threading.current_thread()
    real_sleep = time.sleep
    calls = {"n": 0}

    def sleep(seconds: float) -> None:
        if threading.current_thread() is not me:
            return real_sleep(seconds)
        calls["n"] += 1
        if calls["n"] >= 2:  # the first sleep is the start-up delay; the second ends the loop after one tick
            raise _Stop()

    def due() -> bool:
        raise RuntimeError("the store is unreadable")

    original_due = build._due
    build._due, time.sleep = due, sleep
    try:
        build._loop()
    except _Stop:
        pass
    finally:
        build._due, time.sleep = original_due, real_sleep
        log.removeHandler(handler)
        log.propagate = True
    check("sched    a failing knowledge graph schedule check is logged", any("schedule check failed" in r.getMessage() for r in records))


def ingest_scheduler_checks() -> None:
    from app.ingest import scheduler
    from app.stores import ingest as ingest_store

    handler, records = _capture()
    log = logging.getLogger("uvicorn.error")
    log.addHandler(handler)
    log.propagate = False
    me = threading.current_thread()
    real_sleep = time.sleep
    calls = {"n": 0}

    def sleep(seconds: float) -> None:
        if threading.current_thread() is not me:
            return real_sleep(seconds)
        calls["n"] += 1
        if calls["n"] >= 2:  # the first sleep opens the tick, the second follows the failure
            raise _Stop()

    def broken(_now: int) -> list:
        raise RuntimeError("the store is unreadable")

    original = ingest_store.due_pipelines
    ingest_store.due_pipelines, time.sleep = broken, sleep
    try:
        scheduler._loop()
    except _Stop:
        pass
    finally:
        ingest_store.due_pipelines, time.sleep = original, real_sleep
        log.removeHandler(handler)
        log.propagate = True
    check("sched    a failing ingestion scheduler tick is logged", any("scheduler tick failed" in r.getMessage() for r in records))


def sharing_checks() -> None:
    from app.lake import delta
    from app.lake.uc_client import UCError
    from app.routers import sharing as router
    from app.sharing import protocol
    from app.sharing.errors import SharingError

    row = {"catalog": "c", "source_schema": "s", "source_table": "t", "engine": "uc", "schema_name": "s", "name": "t"}
    original = delta.location

    def down(*_a: object, **_k: object) -> str:
        raise UCError("The Unity Catalog server is not running.", 503)

    delta.location = down
    try:
        try:
            protocol.open_delta(row)
            status, message = 0, ""
        except SharingError as e:
            status, message = e.status, e.message
        try:
            view = router._live(row)
        except Exception as e:  # noqa: BLE001 - the point of the check is that nothing escapes
            view = {"raised": type(e).__name__}
    finally:
        delta.location = original
    check("sharing  a stopped catalog is a protocol error that names the table and the cause", status == 500 and "not running" in message and "s.t" in message)
    check("sharing  the share page marks that table not available instead of failing", view.get("available") is False and "not running" in str(view.get("error")))


def logo_checks() -> None:
    from PIL import Image

    from app.auth import branding

    def png(width: int, height: int) -> bytes:
        buf = io.BytesIO()
        Image.new("L", (width, height), 0).save(buf, "PNG")
        return buf.getvalue()

    try:
        branding.save_logo(png(5000, 5000))  # 25 million pixels: tiny as a PNG, above the cap of 24 million
        refused = False
    except branding.LogoError:
        refused = True
    check("logo     25 megapixels is refused before decoding", refused)
    try:
        view = branding.save_logo(png(600, 300))
        accepted = view["set"] is True and view["bytes"] > 0
    except branding.LogoError:
        accepted = False
    check("logo     a normal image is still accepted", accepted)


def restore_checks() -> None:
    import asyncio

    from app.ops import backups, restore
    from app.stores import environments as control

    root = Path(HOME) / "restore-env"
    env = {"slug": "restorecheck", "data_root": str(root), "duckdb_file": str(root / "warehouse.duckdb"), "dbt_dir": str(root / "dbt"), "port_offset": 0}

    class Manager:
        async def stop(self, slug: str) -> None:
            return None

        async def start(self, slug: str) -> None:
            raise RuntimeError("port 8000 is in use")

    def fail(*_a: object, **_k: object) -> None:
        raise RuntimeError("the disk is full")

    saved = {name: getattr(restore, name) for name in ("verify_checksum", "extract", "_copy_in", "replace_state")}, backups.run, control.audit
    restore.verify_checksum = lambda *_a, **_k: None
    restore.extract = lambda *_a, **_k: {"port_offset": 0, "options": {"skip_prefixes": []}}
    restore._copy_in = lambda *_a, **_k: {}
    restore.replace_state = fail
    backups.run = lambda *_a, **_k: {"id": "20260101T000000Z-aaaaaa"}
    control.audit = lambda *_a, **_k: None
    try:
        job = restore.new_job("in-place", environment=env["slug"], source_environment=env["slug"], backup_id="20260101T000000Z-bbbbbb", actor="check")
        restore.claim(env["slug"])
        asyncio.run(restore.run_in_place(Manager(), job, env, {"id": "20260101T000000Z-bbbbbb"}, None, "check"))  # type: ignore[arg-type]
        result = restore.get_job(job["id"])
    finally:
        for name, value in saved[0].items():
            setattr(restore, name, value)
        backups.run, control.audit = saved[1], saved[2]
    error = result.get("error") or ""
    check("restore  a failed in-place restore reports why it failed, that the previous state was kept and that the environment is still stopped",
          result["state"] == "failed" and "the disk is full" in error and "previous state was kept" in error and "could not be started again" in error and "port 8000 is in use" in error)
    check("restore  the environment is released for the next restore", restore.claim(env["slug"]) is None)
    restore.release(env["slug"])

    async def beats() -> int:
        """Heartbeats the loop gets while a slow delete runs."""
        count = 0
        done = False

        async def beat() -> None:
            nonlocal count
            while not done:
                await asyncio.sleep(0.01)
                count += 1

        task = asyncio.get_running_loop().create_task(beat())
        real = restore.shutil.rmtree
        restore.shutil.rmtree = lambda *_a, **_k: time.sleep(0.4)  # type: ignore[assignment]
        try:
            await restore._remove(Path(HOME) / "does-not-exist")
        finally:
            restore.shutil.rmtree = real
            done = True
            await task
        return count

    check("restore  folders are deleted off the event loop", asyncio.run(beats()) >= 10)


def rules_checks() -> None:
    from app.ops import health

    def rule(threshold: float) -> dict:
        return {"name": "x", "metric": "error_rate", "operator": ">", "threshold": threshold, "enabled": True}

    refused = []
    for value in (float("nan"), float("inf"), float("-inf")):
        try:
            health.validate_rules([rule(value)])
            refused.append(False)
        except ValueError:
            refused.append(True)
    check("rules    NaN and infinite thresholds are refused", all(refused))
    check("rules    a finite threshold is kept", health.validate_rules([rule(0.25)])[0]["threshold"] == 0.25)


def timeout_checks() -> None:
    import httpx

    from app import netsafe

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    held: list[socket.socket] = []
    threading.Thread(target=lambda: held.append(server.accept()[0]), daemon=True).start()  # accepts and never answers
    started = time.monotonic()
    try:
        netsafe.fetch(f"http://127.0.0.1:{server.getsockname()[1]}/", timeout=0.5, total_seconds=2, allow_private=True)
        outcome = "answered"
    except httpx.TimeoutException:
        outcome = "timeout"
    except netsafe.UnsafeTarget:
        outcome = "unsafe"
    elapsed = time.monotonic() - started
    server.close()
    for s in held:
        s.close()
    check("timeout  a peer that never answers ends the fetch within its timeout", outcome == "timeout" and elapsed < 5)


def main() -> int:
    try:
        index_checks()
        kg_checks()
        ingest_scheduler_checks()
        sharing_checks()
        logo_checks()
        restore_checks()
        rules_checks()
        timeout_checks()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
    print()
    if failures:
        print(f"{len(failures)} check(s) failed:")
        for f in failures:
            print("  " + f)
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
