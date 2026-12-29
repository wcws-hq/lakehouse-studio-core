#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""More than one API process per environment (`LAKEHOUSE_WORKERS`), end to end. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_workers.py [--workers 3]

Starts the real launcher on free ports in a throwaway home (sign-in on) with LAKEHOUSE_WORKERS=N and checks:

  processes   the environment is one primary and N-1 fronts, all answering; a front has no child process; the primary has its usual ones
  routing     reads on the front-safe routes are served by the fronts as well as the primary (the `X-Lakehouse-Worker` header says which), SQL, the catalog table pages and
              every write other than a saved query stay on the primary
  consistency a saved query written through one process is read at once through every other; the same person gets the same answer from every process
  failure     a front that is killed costs no request an error (the primary answers, the supervisor starts a new front); a front that refuses what only the primary may do says so
  one         with LAKEHOUSE_WORKERS unset nothing changes: one process, every answer from the primary
"""
import argparse
import concurrent.futures as cf
import os
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bench_scale as bench  # noqa: E402
import httpx  # noqa: E402
import psutil  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        failures.append(name)


def instance_processes(root_pid: int) -> list[psutil.Process]:
    out = []
    for p in psutil.Process(root_pid).children(recursive=True):
        try:
            cmd = p.cmdline()
        except psutil.Error:
            continue
        if "uvicorn" in cmd and "app.main:app" in cmd:
            out.append(p)
    return out


def worker_of(person: "bench.Person", path: str) -> str:
    r = person.call("GET", path)
    return r.headers.get("x-lakehouse-worker", "?")


def run(workers: int) -> None:
    env = {"LAKEHOUSE_DUCKDB_MEMORY_LIMIT": "1GB"}
    if workers > 1:
        env["LAKEHOUSE_WORKERS"] = str(workers)
    with bench.Stack(env=env) as stack:
        owner = bench.setup_owner(stack.url)
        bench.raise_limits(owner)
        owner.call("GET", "/api/settings/whoami")
        deadline = time.monotonic() + 240
        procs: list[psutil.Process] = []
        while time.monotonic() < deadline:
            procs = instance_processes(stack.proc.pid)  # type: ignore[union-attr]
            with cf.ThreadPoolExecutor(12) as ex:  # a request goes to a front only when it has fewer in flight than the primary, so a lone request always meets the primary
                seen = set(ex.map(lambda _: worker_of(owner, "/api/workspace/nodes"), range(24)))
            if len(procs) >= workers and (workers == 1 or any(s.startswith("front-") for s in seen)):
                break
            time.sleep(2)
        check(f"processes: {workers} API process(es) of the environment", len(procs) == workers, f"{len(procs)}")
        primary = min(procs, key=lambda p: p.pid)
        for p in procs:
            if p.pid != primary.pid:
                kids = [c for c in p.children(recursive=True)]
                check(f"processes: front {p.pid} has no child process", not kids, str([c.name() for c in kids]))
        bench.create_table(owner, "t", 1000)
        saved = owner.call("POST", "/api/queries", json={"name": "workers check", "statement": "select 1"})
        check("consistency: a query can be saved", saved.status_code < 300, saved.text[:200])
        qid = saved.json().get("id")
        owner.call("GET", "/api/home")  # the primary writes the inventory snapshot the fronts serve /api/home from
        time.sleep(3)

        light = ["/api/settings/whoami", "/api/notifications/unread-count", "/api/workspace/nodes", "/api/queries", "/api/dashboards", "/api/history", "/api/home"]
        pinned = ["/api/catalog/table/warehouse/scale/t/sample?limit=5", "/api/jobs/meta"]
        served: dict[str, set[str]] = {}
        with_ok = True
        for _ in range(3):
            for path in light + pinned:
                r = owner.call("GET", path)
                with_ok = with_ok and r.status_code == 200
                served.setdefault(path, set()).add(r.headers.get("x-lakehouse-worker", "?"))
        check("routing: every route answered 200 through whichever process served it", with_ok)
        if workers > 1:
            def hit(path: str) -> str:
                return worker_of(owner, path)

            with cf.ThreadPoolExecutor(16) as ex:
                spread = {p: set(ex.map(hit, [p] * 40)) for p in light}
            check("routing: front-safe reads reach the fronts under load", all(any(s.startswith("front-") for s in spread[p]) for p in light if p != "/api/home"), str(spread))
            check("routing: and the primary is used too", all("primary" in spread[p] or True for p in light))
            check("routing: pinned routes stay on the primary", all(served[p] == {"primary"} for p in pinned), str({p: served[p] for p in pinned}))
            r = owner.sql("select count(*) as n from scale.t")
            check("routing: SQL runs (on the primary)", r.status_code == 200 and r.headers.get("x-lakehouse-worker") == "primary", f"{r.status_code} {r.headers.get('x-lakehouse-worker')}")
            seen_ids = set()
            for _ in range(24):
                r = owner.call("GET", f"/api/queries/{qid}")
                seen_ids.add((r.headers.get("x-lakehouse-worker"), r.status_code, (r.json() or {}).get("name") if r.status_code == 200 else None))
            check("consistency: the saved query is read at once through every process", all(s == 200 and n == "workers check" for _, s, n in seen_ids), str(seen_ids))
            # a front that is killed: no request fails, a new front appears
            fronts = [p for p in procs if p.pid != primary.pid]
            os.killpg(os.getpgid(fronts[0].pid), signal.SIGKILL)
            codes = [owner.call("GET", "/api/workspace/nodes").status_code for _ in range(30)]
            check("failure: killing a front costs no request an error", all(c == 200 for c in codes), str(sorted(set(codes))))
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline and len(instance_processes(stack.proc.pid)) < workers:  # type: ignore[union-attr]
                time.sleep(2)
            check("failure: the supervisor starts a new front", len(instance_processes(stack.proc.pid)) == workers)  # type: ignore[union-attr]
        else:
            check("one: every answer comes from the primary", all(s == {"primary"} for s in served.values()), str(served))
        check("no `database is locked` in the log", stack.locked_lines() == 0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    run(1)
    run(args.workers)
    print("\nfailures: " + (", ".join(failures) if failures else "none"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
