#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Scale smoke check: small, fast and deterministic. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_scale_smoke.py

The heavy benchmark is `scripts/bench_scale.py` (not a check). This one starts the real launcher on free ports in a throwaway home (sign-in on, DuckDB held to 2 GB), and checks:

  queue       a warehouse with one cluster runs 10 statements and queues the 11th, which starts when a slot frees up; the queue is bounded (20) and the 31st is refused with a
              clear message (in process, with held statements, so it does not depend on how fast the machine is)
  load        200,000 rows, 50 people signed in and working for 20 seconds (home, catalog, notebook, small query, save a query, dashboards, and the notifications stream a
              browser tab holds): no answer is a 5xx or a dropped connection, the slowest 5% answer within a generous bound, the activity writer dropped nothing
  memory      the API process stays under 3.5 GB resident through all of it
  export      200,000 rows downloaded as CSV through POST /api/export/query come back complete (X-Export-Rows) and the API's memory grows by under 600 MB while they do
  storm       60 sign-ins at the same moment: each is answered 200 (or 503 with Retry-After) and the control plane's own memory grows by under 500 MB (about 1,000 MB before the
              password-hash slots of app/auth/hashgate.py)

The numbers it asserts are bounds for a laptop, not performance claims; docs/scale.md has what was measured and how far it goes.
"""
import asyncio
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bench_scale as bench  # noqa: E402

PEOPLE, SECONDS, ROWS = 50, 20, 200_000
P95_BOUND_MS = 15_000
RSS_BOUND_MB = 3500
EXPORT_GROWTH_BOUND_MB = 600
STORM, STORM_GROWTH_BOUND_MB = 60, 500
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        failures.append(name)


def queue_checks() -> None:
    """The warehouse slot queue (`app/stores/compute.py::query_slot`) with statements that hold their slot until told to let go."""
    home = tempfile.mkdtemp(prefix="lh-scale-queue-")
    for name in [k for k in os.environ if k.startswith("LAKEHOUSE_")]:
        os.environ.pop(name)
    os.environ["LAKEHOUSE_HOME"] = home
    os.environ["LAKEHOUSE_AUTH"] = "disabled"
    from app.stores import compute

    wh = compute.create_warehouse("scale-smoke", "duckdb", "Serverless", "Small", 1, 1, 0, "scale-smoke")
    wid, capacity = wh["id"], compute.capacity(1)
    release, started, refused = threading.Event(), [], []

    def statement(i: int) -> None:
        try:
            with compute.query_slot(wid, f"select {i}", "scale-smoke"):
                started.append(i)
                release.wait(30)
        except Exception as e:  # noqa: BLE001
            refused.append(str(e))

    def settle(until: "callable[[], bool]", seconds: float = 10) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if until():
                return True
            time.sleep(0.02)
        return False

    threads = [threading.Thread(target=statement, args=(i,), daemon=True) for i in range(capacity + 1)]
    for t in threads:
        t.start()
    check("queue: every slot fills and the next statement waits instead of failing",
          settle(lambda: len(started) == capacity and compute.get_warehouse(wid)["queued_queries"] == 1) and not refused, f"{len(started)} running, {refused}")
    more = [threading.Thread(target=statement, args=(100 + i,), daemon=True) for i in range(compute.QUEUE_LIMIT)]  # one more than the queue holds in all
    for t in more:
        t.start()
    check("queue: the queue is bounded and the statement past it is refused with a clear message",
          settle(lambda: len(refused) == 1) and "queue is full" in refused[0], str(refused))
    release.set()
    for t in threads + more:
        t.join(30)
    after = compute.get_warehouse(wid)
    check("queue: the waiting statements start as slots free up and nothing stays active or queued",
          len(started) == capacity + compute.QUEUE_LIMIT and after["active_queries"] == 0 and after["queued_queries"] == 0, f"{len(started)} started, {after['active_queries']} active")


def storm(stack: "bench.Stack", names: list[str], proxy_pid: int) -> None:
    """60 sign-ins at the same moment: the control plane's own memory (not its children) grows by under STORM_GROWTH_BOUND_MB, and each answer is 200 or a 503 with Retry-After."""
    import concurrent.futures as cf

    import httpx
    import psutil

    proc, peak, stop = psutil.Process(proxy_pid), [0], threading.Event()
    base = proc.memory_info().rss

    def watch() -> None:
        while not stop.is_set():
            peak[0] = max(peak[0], proc.memory_info().rss)
            time.sleep(0.02)

    def login(i: int) -> tuple[int, str | None]:
        r = httpx.post(stack.url + "/api/auth/login", headers=bench.ORIGIN, json={"username": names[i % len(names)], "password": bench.PASSWORD}, timeout=120)
        return r.status_code, r.headers.get("retry-after")

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    with cf.ThreadPoolExecutor(STORM) as ex:
        answers = list(ex.map(login, range(STORM)))
    stop.set()
    watcher.join()
    growth = (peak[0] - base) / 1e6
    check(f"sign-in storm: {STORM} sign-ins at once are each answered 200, or 503 with Retry-After", all(c == 200 or (c == 503 and ra) for c, ra in answers), str(sorted({c for c, _ in answers})))
    check(f"sign-in storm: the control plane grows by under {STORM_GROWTH_BOUND_MB} MB (grew {growth:.0f} MB; before the hash slots about 1,000 MB)", growth < STORM_GROWTH_BOUND_MB)


def stack_checks() -> None:
    with bench.Stack(env={"LAKEHOUSE_DUCKDB_MEMORY_LIMIT": "2GB", "LAKEHOUSE_EXPORT_MAX_ROWS": str(ROWS)}) as stack:
        owner = bench.setup_owner(stack.url)
        bench.raise_limits(owner)
        bench.create_table(owner, "t", ROWS)
        ids = bench.create_people(owner, PEOPLE + 1)
        names = [f"user{i:04d}@example.com" for i in range(len(ids))]
        owner.call("GET", "/api/settings/whoami")  # the control plane starts the API process on the first request
        proxy_pid, api_pid = stack.pids()
        with bench.ProcSampler({"proxy": proxy_pid, "api": api_pid}) as sampler:
            result = asyncio.run(bench.run_load(stack.url, names[:PEOPLE], SECONDS, 10.0, "t", streams=True))
            errors = result["by_operation"]["all"]["errors"] + result["login_errors"]
            slowest = result["by_operation"]["all"]["p95_ms"]
            check("load: every person signed in", result["logged_in"] >= PEOPLE, f"{result['logged_in']} of {PEOPLE}")
            check("load: work was done (home, catalog, notebook, query, dashboards, stream all answered)",
                  all(result["by_operation"].get(op, {}).get("ok", 0) > 0 for op in ("home", "catalog", "sql", "dashboards", "sse_connect")), str({k: v["ok"] for k, v in result["by_operation"].items()}))
            check(f"load: no 5xx and no dropped connection in {result['requests']} requests", errors == 0, f"{errors} errors")
            check(f"load: the slowest 5% answer within {P95_BOUND_MS // 1000} s", slowest <= P95_BOUND_MS, f"p95 {slowest} ms")
            drops = bench.diagnostics_drops(owner)
            check("load: the activity writer dropped nothing", drops.get("dropped_total", 0) == 0 and not drops.get("write_errors"), str(drops))
            before = sampler.report()["api"]["rss_peak_mb"]
            rows, t0 = None, time.perf_counter()
            with owner.c.stream("POST", "/api/export/query", headers=bench.ORIGIN, json={"statement": "select * from scale.t", "format": "csv", "max_rows": ROWS}) as r:
                status, rows, size = r.status_code, r.headers.get("x-export-rows"), sum(len(c) for c in r.iter_bytes(1 << 20))
        report = sampler.report()
        check(f"export: {ROWS:,} rows as CSV come back complete ({size / 1e6:.0f} MB in {time.perf_counter() - t0:.1f} s)", status == 200 and rows == str(ROWS) and size > ROWS * 20, f"{status} rows={rows} bytes={size}")
        check(f"export: the API's memory grows by under {EXPORT_GROWTH_BOUND_MB} MB while it streams out", report["api"]["rss_peak_mb"] - before < EXPORT_GROWTH_BOUND_MB,
              f"{report['api']['rss_peak_mb'] - before} MB")
        check(f"memory: the API process peaks under {RSS_BOUND_MB} MB resident (peak {report['api']['rss_peak_mb']} MB)", report["api"]["rss_peak_mb"] < RSS_BOUND_MB)
        storm(stack, names, proxy_pid)


def main() -> int:
    queue_checks()
    stack_checks()
    print()
    print(f"{len(failures)} failed" if failures else "all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
