#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Scale benchmark: measures how Lakehouse Studio behaves with big tables, many people and many concurrent requests. NOT part of the checks list (it takes
minutes to hours and wants a quiet machine); `scripts/check_scale_smoke.py` is the small, fast, deterministic version that does belong to the checks.

    cd backend
    uv run python scripts/bench_scale.py load [--people 200 --duration 60 --think 2 --streams --heavy 20 --heavy-people 1 --exports 5 --table-rows 2000000]
    uv run python scripts/bench_scale.py data [--rows 1000000,10000000]

`load` starts its own stack (the real launcher: control-plane proxy plus one API process, sign-in on) on free ports (never 28800-28999) in a throwaway home, builds a
table, creates the people through the app's own routes, signs them in and runs the crowd (`light_person`: home, catalog browse, open a notebook, small query, save a
query, dashboards; `--streams` adds the notifications stream every browser tab holds) with `--heavy` loops of heavy queries and `--exports` loops of CSV exports beside it.
`data` builds tables of the given sizes through the SQL route and prints time and peak memory of CREATE TABLE AS and of a count, group-by, join and window query.
`--home DIR` chooses where the data goes (the disk needs room: 50,000,000 rows of the generated mix are 3.5 GB on disk, plus the spill and export spool); `--keep` leaves the
home in place; `--url http://127.0.0.1:PORT --instance-port N` points `load` at a stack that is already running (`--owner`, `--password`, `--prefix` and `--table` say who and
what: people are `<prefix>0000@example.com` ...).

What `load` measures per request: wall time (p50, p95, p99), status (any 5xx or a connection error counts as an error, a 429 is counted apart because it is a limit doing its
job), and for the API and proxy processes the peak CPU, resident memory, open files and threads (psutil), plus the number of `database is locked` lines the API process
logged and the activity writer's dropped counter (`GET /api/diagnostics/overview`). Numbers describe the machine that ran them; docs/scale.md says what that was and what is
extrapolation. The helpers (`Stack`, `Person`, `create_people`, `generated_rows`, `run_load`) are what `check_scale_smoke.py` imports.
"""
import argparse
import asyncio
import concurrent.futures as cf
import http.cookiejar
import json
import os
import random
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx
import psutil

BACKEND = Path(__file__).resolve().parents[1]
ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
OWNER = "owner@example.com"
RESERVED = range(28800, 29000)  # ports other work on this machine uses: never picked
MIN_FREE_GB = 8


# ================================================================================================================================ stack

def _free_block(count: int) -> int:
    for _ in range(500):
        base = random.randint(30000, 60000)
        if any(p in RESERVED for p in range(base, base + count)):
            continue
        socks: list[socket.socket] = []
        try:
            for p in range(base, base + count):
                s = socket.socket()
                s.bind(("127.0.0.1", p))
                socks.append(s)
            return base
        except OSError:
            continue
        finally:
            for s in socks:
                s.close()
    raise RuntimeError("no free port block")


class Stack:
    """The real launcher on free ports in a throwaway home. `env` adds LAKEHOUSE_* settings (memory limits, rate limits ...). Managed services such as MLflow
    would use the default ports shifted by an environment offset; the development environment's offset is moved to 5000 so none can meet a stack running next to it."""

    def __init__(self, home: str | None = None, env: dict[str, str] | None = None, keep: bool = False) -> None:
        base = Path(home) if home else Path(tempfile.mkdtemp(prefix="lh-scale-"))
        base.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(base).free / 1e9
        if free < MIN_FREE_GB:
            raise SystemExit(f"{base} has {free:.1f} GB free; the benchmark wants at least {MIN_FREE_GB} GB (use --home on a bigger disk)")
        self.home, self.keep = base, keep
        self.proxy_port, self.base_port = _free_block(1), _free_block(40)
        self.url = f"http://127.0.0.1:{self.proxy_port}"
        self.instance_port = self.base_port + 1
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("LAKEHOUSE_")}
        self.env.update({"LAKEHOUSE_HOME": str(base), "LAKEHOUSE_AUTH": "enabled", **(env or {})})
        self.proc: subprocess.Popen | None = None
        self.log = None

    def _launch(self) -> None:
        self.log = open(self.home / "launcher.log", "ab")
        self.proc = subprocess.Popen([sys.executable, "-m", "app.env.launcher", "--port", str(self.proxy_port), "--instance-base-port", str(self.base_port)], cwd=BACKEND,
                                     env=self.env, stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(240):
            try:
                if httpx.get(self.url + "/api/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if self.proc.poll() is not None:
                raise RuntimeError("the launcher exited: " + (self.home / "launcher.log").read_text()[-800:])
            time.sleep(0.5)
        raise RuntimeError("the launcher did not come up")

    def start(self) -> "Stack":
        self._launch()
        control = self.home / "control" / "control.sqlite"
        if control.exists():  # the first start made the development environment: move its managed-service ports away from the defaults, then restart once
            import sqlite3

            with sqlite3.connect(control) as c:
                changed = c.execute("update environments set port_offset = 5000 where port_offset = 0").rowcount
            if changed:
                self.stop(remove=False)
                self._launch()
        return self

    def stop(self, remove: bool = True) -> None:
        if self.proc is not None:
            try:
                os.killpg(self.proc.pid, signal.SIGINT)
                self.proc.wait(timeout=40)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            self.proc = None
        if self.log is not None:
            self.log.close()
            self.log = None
        if remove and not self.keep:
            shutil.rmtree(self.home, ignore_errors=True)

    def __enter__(self) -> "Stack":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    def pids(self) -> tuple[int | None, int | None]:
        return listener_pid(self.proxy_port), listener_pid(self.instance_port)

    def locked_lines(self) -> int:
        """`database is locked` lines in the API process log so far."""
        log = self.home / "logs" / "dev.log"
        return len(re.findall(rb"database is locked", log.read_bytes())) if log.exists() else 0


def listener_pid(port: int) -> int | None:
    out = subprocess.run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else None


# ================================================================================================================================ a signed-in person (blocking)

class Person:
    def __init__(self, url: str, username: str = OWNER, password: str = PASSWORD, timeout: float = 900) -> None:
        self.url, self.username = url, username
        self.c = httpx.Client(base_url=url, timeout=timeout)
        r = self.c.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": password})
        assert r.status_code == 200, f"login {username}: {r.status_code} {r.text[:200]}"

    def call(self, method: str, path: str, **kw: Any) -> httpx.Response:
        return self.c.request(method, path, headers={**ORIGIN, **kw.pop("headers", {})}, **kw)

    def sql(self, statement: str, limit: int = 1000, **kw: Any) -> httpx.Response:
        return self.call("POST", "/api/sql/execute", json={"statement": statement, "row_limit": limit, **kw})


def setup_owner(url: str) -> Person:
    r = httpx.post(url + "/api/auth/setup", headers=ORIGIN, json={"email": OWNER, "display_name": "Owner", "password": PASSWORD}, timeout=60)
    assert r.status_code == 200, r.text[:200]
    return Person(url)


def raise_limits(owner: Person) -> None:
    """Rate limits high enough that a single test machine, one address for everyone, is not what the benchmark measures."""
    r = owner.call("PUT", "/api/ops/limits", json={"auth": 1_000_000, "write": 1_000_000, "read": 1_000_000, "heavy": 1_000_000})
    assert r.status_code == 200, r.text[:200]


def create_people(owner: Person, count: int, prefix: str = "user", workers: int = 8) -> list[str]:
    """`count` people through POST /api/account/users (each costs one scrypt hash), the first 40% Editors, the next 25% Analysts, the rest Viewers. Returns their ids."""
    def make(i: int) -> str | None:
        c = httpx.Client(base_url=owner.url, timeout=300)
        c.cookies.update(owner.c.cookies)
        r = c.post("/api/account/users", headers=ORIGIN, json={"username": f"{prefix}{i:04d}@example.com", "display_name": f"{prefix} {i:04d}", "password": PASSWORD})
        return r.json()["id"] if r.status_code < 300 else None

    with cf.ThreadPoolExecutor(workers) as ex:
        ids = [x for x in ex.map(make, range(count)) if x]
    roles = {x["name"]: x["id"] for x in owner.call("GET", "/api/rbac/roles?page_size=200").json()}
    editors, analysts = int(count * 0.4), int(count * 0.25)
    for role, part in (("Editor", ids[:editors]), ("Analyst", ids[editors:editors + analysts]), ("Viewer", ids[editors + analysts:])):
        for i in range(0, len(part), 500):  # the bulk route takes at most 500 people
            r = owner.call("POST", "/api/rbac/assignments/bulk", json={"principal_ids": part[i:i + 500], "role_id": roles[role], "scope_type": "account", "scope_id": None})
            assert r.status_code == 200, r.text[:200]
    return ids


# ================================================================================================================================ data helpers

def generated_rows(n: int) -> str:
    """A SELECT over `range(n)` with a wide mix of integers, doubles, strings, timestamps, dates and a flag (14 columns)."""
    return (f"select i::BIGINT as id, (i % 1000)::INTEGER as customer_id, (i % 50)::SMALLINT as category_id, random()*1000 as amount, (random()*100)::DOUBLE as score, "
            f"'cust_' || (i % 100000) as customer_name, md5(i::VARCHAR) as hash, ['red','green','blue','amber'][1 + (i % 4)] as color, "
            f"TIMESTAMP '2024-01-01' + to_seconds((i % 31536000)::BIGINT) as ts, DATE '2020-01-01' + (i % 2000)::INTEGER as d, (i % 7 = 0) as flag, "
            f"'region_' || (i % 20) as region, (random()*1e6)::BIGINT as qty, repeat('x', 20 + (i % 30)) as note from range({n}) t(i)")


def create_table(owner: Person, name: str, rows: int, schema: str = "scale") -> float:
    """`schema.name` with `rows` rows, readable by every signed-in person (table access is grants: without USE SCHEMA and SELECT the crowd's queries would all be refused)."""
    owner.sql(f"create schema if not exists {schema}", 1)
    r = owner.sql(f"create table {schema}.{name} using delta as {generated_rows(rows)}", 1)
    assert r.status_code == 200, r.text[:300]
    g = owner.call("POST", "/api/catalog/grants", json={"fqn": f"warehouse.{schema}", "principals": ["account users"], "privileges": ["USE SCHEMA", "SELECT"]})
    assert g.status_code == 200, g.text[:300]
    return r.json()["duration_ms"] / 1000


# ================================================================================================================================ measuring

class ProcSampler:
    """Peak CPU percent, resident memory, open files and threads of some processes (and their children), sampled every `every` seconds."""

    def __init__(self, pids: dict[str, int | None], every: float = 0.5) -> None:
        self.procs = {name: psutil.Process(pid) for name, pid in pids.items() if pid}
        self.every, self.peak, self.cpu, self.base = every, {}, {name: [] for name in self.procs}, {}
        self.stop_flag = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        for name, p in self.procs.items():
            p.cpu_percent(None)
            self.base[name] = p.memory_info().rss

    def _run(self) -> None:
        while not self.stop_flag.is_set():
            for name, p in self.procs.items():
                try:
                    family = [p, *p.children(recursive=True)]
                    rss = sum(x.memory_info().rss for x in family)
                    cur = self.peak.setdefault(name, {"rss": 0, "fds": 0, "threads": 0})
                    cur["rss"], cur["fds"], cur["threads"] = max(cur["rss"], rss), max(cur["fds"], p.num_fds()), max(cur["threads"], p.num_threads())
                    self.cpu[name].append(p.cpu_percent(None))
                except psutil.Error:
                    pass
            self.stop_flag.wait(self.every)

    def __enter__(self) -> "ProcSampler":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop_flag.set()
        self.thread.join()

    def report(self) -> dict[str, dict[str, int]]:
        out = {}
        for name, peak in self.peak.items():
            cpu = self.cpu[name] or [0]
            out[name] = {"rss_start_mb": round(self.base[name] / 1e6), "rss_peak_mb": round(peak["rss"] / 1e6), "cpu_avg_pct": round(statistics.mean(cpu)), "cpu_peak_pct": round(max(cpu)),
                         "fds_peak": peak["fds"], "threads_peak": peak["threads"]}
        return out


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * q))]


def summarize(samples: list[tuple[str, int, float]]) -> dict[str, dict[str, Any]]:
    """{operation: {n, ok, limited (429), errors (5xx or no answer), p50_ms, p95_ms, p99_ms}} for (operation, status, seconds) samples; `all` sums them."""
    by: dict[str, list[tuple[int, float]]] = {}
    for op, status, secs in samples:
        by.setdefault(op, []).append((status, secs))
        by.setdefault("all", []).append((status, secs))
    out = {}
    for op, rows in sorted(by.items()):
        lat = [s for st, s in rows if st < 500 and st != 429]
        out[op] = {"n": len(rows), "ok": sum(1 for st, _ in rows if st < 400), "limited": sum(1 for st, _ in rows if st == 429), "errors": sum(1 for st, _ in rows if st >= 500 or st == 0),
                   "p50_ms": round(pct(lat, .5) * 1000), "p95_ms": round(pct(lat, .95) * 1000), "p99_ms": round(pct(lat, .99) * 1000)}
    return out


def table(rows: list[list[Any]], head: list[str]) -> str:
    lines = ["| " + " | ".join(head) + " |", "| " + " | ".join("---" for _ in head) + " |"]
    lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


# ================================================================================================================================ load generator

LIGHT_SQL = "select count(*) as n, round(avg(amount), 2) as avg_amount from scale.{table} where customer_id = {k}"
HEAVY_SQL = ("select region, color, count(*) n, sum(amount) s, avg(score) a, count(distinct customer_name) d from scale.{table} group by 1, 2 order by 1, 2",
             "select region, max(rn) from (select region, row_number() over (partition by region order by ts) rn from scale.{table}) group by 1 order by 1",
             "select customer_name, sum(amount) s from scale.{table} group by 1 order by 2 desc limit 10")


@dataclass
class Crowd:
    """The people of a load run: an httpx client that keeps no cookies of its own (each person sends their own session cookie), and the answers it collected."""
    url: str
    samples: list[tuple[str, int, float]] = field(default_factory=list)
    logins: list[float] = field(default_factory=list)
    login_errors: int = 0
    sessions: dict[str, str] = field(default_factory=dict)
    homes: dict[str, str] = field(default_factory=dict)
    client: httpx.AsyncClient | None = None

    def open(self, connections: int = 2000) -> None:
        jar = http.cookiejar.CookieJar(policy=http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))  # accepts no cookie: each request carries its own
        self.client = httpx.AsyncClient(base_url=self.url, timeout=httpx.Timeout(300, connect=60), cookies=httpx.Cookies(jar),
                                        limits=httpx.Limits(max_connections=connections, max_keepalive_connections=connections))

    async def login(self, username: str) -> None:
        assert self.client is not None
        t0 = time.perf_counter()
        try:
            r = await self.client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
        except httpx.HTTPError:
            self.login_errors += 1
            return
        self.logins.append(time.perf_counter() - t0)
        if r.status_code != 200:
            self.login_errors += 1
            return
        self.sessions[username] = "; ".join(f"{c.split('=', 1)[0]}={c.split('=', 1)[1].split(';', 1)[0]}" for c in r.headers.get_list("set-cookie"))

    async def call(self, who: str, op: str, method: str, path: str, **kw: Any) -> httpx.Response | None:
        assert self.client is not None
        t0 = time.perf_counter()
        try:
            r = await self.client.request(method, path, headers={**ORIGIN, "Cookie": self.sessions[who]}, **kw)
            self.samples.append((op, r.status_code, time.perf_counter() - t0))
            return r
        except httpx.HTTPError:
            self.samples.append((op, 0, time.perf_counter() - t0))
            return None


async def light_person(crowd: Crowd, who: str, deadline: float, think: float, table_name: str, rnd: random.Random) -> None:
    """One person doing what the web app does: land on the home page, browse the catalog, open a notebook, run a small query, save one, look at a dashboard."""
    r = await crowd.call(who, "home", "GET", "/api/workspace/nodes")
    folder = (r.json().get("folder") or {}).get("id") if r is not None and r.status_code == 200 else None
    notebooks: list[str] = []
    while time.monotonic() < deadline:
        roll = rnd.random()
        if roll < 0.20:
            await crowd.call(who, "home", "GET", "/api/home")
            await crowd.call(who, "home", "GET", "/api/notifications/unread-count")
        elif roll < 0.40:
            await crowd.call(who, "catalog", "GET", "/api/catalog/tree")
            await crowd.call(who, "catalog", "GET", f"/api/catalog/table/warehouse/scale/{table_name}")
            await crowd.call(who, "catalog", "GET", f"/api/catalog/table/warehouse/scale/{table_name}/sample?limit=50")
        elif roll < 0.55:
            r = await crowd.call(who, "notebook", "GET", "/api/workspace/nodes" + (f"?parent_id={folder}" if folder else ""))
            if r is not None and r.status_code == 200:
                notebooks = [i["id"] for i in r.json().get("items", []) if i.get("kind") == "notebook"] or notebooks
            if notebooks:
                await crowd.call(who, "notebook", "GET", f"/api/workspace/nodes/{rnd.choice(notebooks)}")
        elif roll < 0.75:
            await crowd.call(who, "sql", "POST", "/api/sql/execute", json={"statement": LIGHT_SQL.format(table=table_name, k=rnd.randrange(1000)), "row_limit": 100})
        elif roll < 0.83:
            r = await crowd.call(who, "save_query", "POST", "/api/queries", json={"name": f"bench {who} {rnd.randrange(10**9)}", "statement": "select 1 as one"})
            if r is not None and r.status_code < 300 and rnd.random() < 0.5:
                await crowd.call(who, "save_query", "DELETE", f"/api/queries/{r.json()['id']}")
        else:
            r = await crowd.call(who, "dashboards", "GET", "/api/dashboards?page_size=20")
            items = (r.json().get("dashboards") or []) if r is not None and r.status_code == 200 else []
            if items:
                await crowd.call(who, "dashboards", "GET", f"/api/dashboards/{rnd.choice(items)['id']}")
        await asyncio.sleep(rnd.expovariate(1 / think) if think > 0 else 0)


async def heavy_worker(crowd: Crowd, who: str, deadline: float, table_name: str, rnd: random.Random) -> None:
    while time.monotonic() < deadline:
        await crowd.call(who, "heavy_sql", "POST", "/api/sql/execute", json={"statement": rnd.choice(HEAVY_SQL).format(table=table_name), "row_limit": 1000})


async def export_worker(crowd: Crowd, who: str, deadline: float, table_name: str, rows: int) -> None:
    assert crowd.client is not None
    while time.monotonic() < deadline:
        t0 = time.perf_counter()
        status = 0
        try:
            async with crowd.client.stream("POST", "/api/export/query", headers={**ORIGIN, "Cookie": crowd.sessions[who]},
                                           json={"statement": f"select * from scale.{table_name}", "format": "csv", "max_rows": rows}) as r:
                status = r.status_code
                async for _ in r.aiter_bytes(1 << 20):
                    pass
        except httpx.HTTPError:
            status = 0
        crowd.samples.append(("export", status, time.perf_counter() - t0))


async def stream_worker(crowd: Crowd, who: str, deadline: float) -> None:
    """What every open browser tab does: hold GET /api/notifications/stream (Server-Sent Events) for as long as the person is signed in; the server ends it every half minute
    and the tab reconnects at once. One sample per connection: how long it took to get the first frame (the status and the wait, not the length of the stream)."""
    assert crowd.client is not None
    while time.monotonic() < deadline:
        t0 = time.perf_counter()
        status = 0
        try:
            async with crowd.client.stream("GET", "/api/notifications/stream", headers={**ORIGIN, "Cookie": crowd.sessions[who], "Accept": "text/event-stream"}) as r:
                status = r.status_code
                first = True
                async for _ in r.aiter_bytes():
                    if first:
                        crowd.samples.append(("sse_connect", status, time.perf_counter() - t0))
                        first = False
                    if time.monotonic() >= deadline:
                        break
            if first:
                crowd.samples.append(("sse_connect", status, time.perf_counter() - t0))
        except httpx.HTTPError:
            crowd.samples.append(("sse_connect", 0, time.perf_counter() - t0))
            await asyncio.sleep(1)


async def probe(crowd: Crowd, who: str, deadline: float, every: float = 0.25) -> list[float]:
    """A light authenticated call every `every` seconds, on its own: how long the API takes to answer something trivial while everything else runs."""
    lat: list[float] = []
    while time.monotonic() < deadline:
        t0 = time.perf_counter()
        r = await crowd.call(who, "probe", "GET", "/api/settings/whoami")
        if r is not None and r.status_code == 200:
            lat.append(time.perf_counter() - t0)
        await asyncio.sleep(every)
    return lat


async def run_load(url: str, people: list[str], duration: float, think: float, table_name: str, heavy: int = 0, heavy_people: list[str] | None = None, exports: int = 0,
                   export_people: list[str] | None = None, export_rows: int = 1_000_000, ramp: float = 0.0, seed: int = 7, heavy_table: str | None = None, streams: bool = False) -> dict[str, Any]:
    """`people` browse for `duration` seconds; `heavy` loops of heavy queries (spread over `heavy_people`, on `heavy_table` when given) and `exports` loops of CSV exports run beside them."""
    crowd = Crowd(url)
    crowd.open()
    rnd = random.Random(seed)
    heavy_people = heavy_people or people[:1]
    export_people = export_people or people[:1]
    everyone = list(dict.fromkeys([*people, *heavy_people, *export_people]))
    gate = asyncio.Semaphore(60)  # sign-in is the one thing a crowd does at once; 60 at a time keeps the proxy's thread pool from being the whole test

    async def one_login(name: str) -> None:
        async with gate:
            await crowd.login(name)

    await asyncio.gather(*(one_login(n) for n in everyone))
    ready = [n for n in everyone if n in crowd.sessions]
    if ready:  # the API process may still be starting (the control plane starts it on the first request): that is not what the crowd measures
        await crowd.call(ready[0], "warmup", "GET", "/api/settings/whoami")
    crowd.samples.clear()
    deadline = time.monotonic() + duration
    tasks = []
    for i, who in enumerate(p for p in people if p in crowd.sessions):
        delay = ramp * i / max(1, len(people))  # people arrive over `ramp` seconds
        tasks.append(asyncio.create_task(_later(delay, light_person(crowd, who, deadline, think, table_name, random.Random(rnd.random())))))
        if streams:
            tasks.append(asyncio.create_task(_later(delay, stream_worker(crowd, who, deadline))))
    for i in range(heavy):
        who = heavy_people[i % len(heavy_people)]
        if who in crowd.sessions:
            tasks.append(asyncio.create_task(heavy_worker(crowd, who, deadline, heavy_table or table_name, random.Random(rnd.random()))))
    for i in range(exports):
        who = export_people[i % len(export_people)]
        if who in crowd.sessions:
            tasks.append(asyncio.create_task(export_worker(crowd, who, deadline, heavy_table or table_name, export_rows)))
    probe_lat = asyncio.create_task(probe(crowd, ready[0], deadline)) if ready else None
    await asyncio.gather(*tasks)
    probes = await probe_lat if probe_lat else []
    assert crowd.client is not None
    await crowd.client.aclose()
    return {"people": len(people), "logged_in": len(crowd.sessions), "login_errors": crowd.login_errors,
            "login_p50_ms": round(pct(crowd.logins, .5) * 1000), "login_p95_ms": round(pct(crowd.logins, .95) * 1000), "login_max_ms": round(max(crowd.logins, default=0) * 1000),
            "requests": len(crowd.samples), "rps": round(len(crowd.samples) / duration, 1), "by_operation": summarize(crowd.samples),
            "probe_p50_ms": round(pct(probes, .5) * 1000), "probe_p95_ms": round(pct(probes, .95) * 1000), "probe_max_ms": round(max(probes, default=0) * 1000)}


async def _later(delay: float, coro: Any) -> None:
    await asyncio.sleep(delay)
    await coro


def diagnostics_drops(owner: Person) -> dict[str, Any]:
    r = owner.call("GET", "/api/diagnostics/overview")
    if r.status_code != 200:
        return {}
    body = r.json()
    health = body.get("health") or body
    return {k: health.get(k) for k in ("queue_depth", "dropped_total", "dropped", "write_errors") if k in health}


def print_load(result: dict[str, Any], resources: dict[str, Any], locked: int, drops: dict[str, Any], title: str) -> None:
    print(f"\n### {title}\n")
    print(f"people {result['people']} (signed in {result['logged_in']}, login errors {result['login_errors']}), {result['requests']} requests, {result['rps']} req/s; "
          f"sign-in p50/p95/max {result['login_p50_ms']}/{result['login_p95_ms']}/{result['login_max_ms']} ms; "
          f"probe (light call every 250 ms) p50/p95/max {result['probe_p50_ms']}/{result['probe_p95_ms']}/{result['probe_max_ms']} ms")
    rows = [[op, v["n"], v["ok"], v["limited"], v["errors"], v["p50_ms"], v["p95_ms"], v["p99_ms"]] for op, v in result["by_operation"].items()]
    print(table(rows, ["operation", "requests", "ok", "429", "errors", "p50 ms", "p95 ms", "p99 ms"]))
    print("\nresources:", json.dumps(resources), "| `database is locked` log lines:", locked, "| diagnostics writer:", json.dumps(drops))


# ================================================================================================================================ workspace seeding

SEED_KINDS = (("notebook", 26), ("query", 24), ("dashboard", 24), ("job", 26))  # kind, percent of the objects
SEED_LEVELS = {"notebook": ("CAN_VIEW", "CAN_RUN", "CAN_EDIT"), "query": ("CAN_VIEW", "CAN_RUN", "CAN_EDIT"), "dashboard": ("CAN_VIEW", "CAN_RUN", "CAN_EDIT"),
               "job": ("CAN_VIEW", "CAN_MANAGE_RUN")}  # what an access-list entry may hold (CAN_MANAGE is left to creators and administrators)
SEED_CREATE: dict[str, Callable[[str], tuple[str, dict[str, Any]]]] = {
    "notebook": lambda name: ("/api/workspace/nodes", {"parent_id": "home", "name": name, "kind": "notebook"}),
    "query": lambda name: ("/api/queries", {"name": name, "statement": "select 1 as one"}),
    "dashboard": lambda name: ("/api/dashboards", {"name": name}),
    "job": lambda name: ("/api/jobs", {"name": name, "tasks": [{"task_key": "t", "type": "sql", "config": {"statement": "select 1"}}]}),
}
SEED_LISTS = {"notebook": ("/api/workspace/nodes", "items", {"view": "all", "kind": "notebook"}), "query": ("/api/queries", "items", {}),
              "dashboard": ("/api/dashboards", "dashboards", {}), "job": ("/api/jobs", None, {})}
SEED_PREFIX = "seed-"


def _fork(owner: Person) -> Person:
    """Another client with the owner's session for a worker thread (as `create_people` does), without a second sign-in."""
    who = object.__new__(Person)
    who.url, who.username, who.c = owner.url, owner.username, httpx.Client(base_url=owner.url, timeout=300, cookies=owner.c.cookies)
    return who


def _worker(owner: Person, local: threading.local) -> Person:
    """The calling thread's own client with the owner's session, made on first use."""
    if not hasattr(local, "who"):
        local.who = _fork(owner)
    return local.who


def _pages(who: Person, path: str, key: str | None, **params: Any) -> list[Any]:
    """Every item of a paged list: `key` names the list inside the body, None when the body is the list (the next token then travels in a header)."""
    out: list[Any] = []
    token = None
    while True:
        r = who.call("GET", path, params={**params, "page_size": 1000, **({"page_token": token} if token else {})})
        assert r.status_code == 200, f"GET {path}: {r.status_code} {r.text[:200]}"
        out += r.json()[key] if key else r.json()
        token = r.json().get("next_page_token") if key else r.headers.get("X-Next-Page-Token")
        if not token:
            return out


def _seed_groups(owner: Person, people: list[str], groups: int, rnd: random.Random, workers: int) -> list[dict[str, Any]]:
    """`groups` groups of 20 to 100 people (as many as there are, when fewer) through POST /api/settings/groups."""
    local = threading.local()

    def make(g: int) -> dict[str, Any]:
        r = _worker(owner, local).call("POST", "/api/settings/groups", json={"name": f"{SEED_PREFIX}group-{g:03d}", "members": rnd.sample(people, min(len(people), rnd.randint(20, 100)))})
        assert r.status_code == 201, f"group {g}: {r.status_code} {r.text[:200]}"
        return r.json()

    with cf.ThreadPoolExecutor(workers) as ex:
        return list(ex.map(make, range(groups)))


def _seed_grants(owner: Person, names: list[str], grants: int, rnd: random.Random, workers: int) -> int:
    """About `grants` table and schema grants: schemas `seed_sNNN` of two tables each, USE SCHEMA and SELECT on the schema and SELECT on each table, every grant to 20 people
    and groups (by name). Returns the grant rows made."""
    per_unit = min(20, len(names))
    local = threading.local()

    def make(s: int) -> int:
        who, schema = _worker(owner, local), f"seed_s{s:03d}"
        for statement in (f"create schema if not exists {schema}", *(f"create table {schema}.t{t} using delta as select 1 as id" for t in range(2))):
            r = who.sql(statement, 1)
            assert r.status_code == 200, f"{statement}: {r.status_code} {r.text[:200]}"
        done = 0
        for fqn, privileges in ((f"warehouse.{schema}", ["USE SCHEMA", "SELECT"]), (f"warehouse.{schema}.t0", ["SELECT"]), (f"warehouse.{schema}.t1", ["SELECT"])):
            g = who.call("POST", "/api/catalog/grants", json={"fqn": fqn, "principals": rnd.sample(names, per_unit), "privileges": privileges})
            assert g.status_code == 200, f"grant {fqn}: {g.status_code} {g.text[:200]}"
            done += per_unit * len(privileges)
        return done

    with cf.ThreadPoolExecutor(workers) as ex:
        return sum(ex.map(make, range(-(-grants // (4 * per_unit)))))


def seed_workspace(owner: Person, people: list[str], groups: int, objects: int, acl_per_object: int, workers: int = 16, prefix: str = "user", grants: int | None = None) -> dict[str, Any]:
    """The workspace the people tests ran on, built through the app's routes: `groups` groups, `objects` notebooks, saved queries, dashboards and jobs (26/24/24/26 %)
    created by the Editors among `people` (the ids `create_people` returned, in its order, so person i signs in as `<prefix>NNNN@example.com`), each object with an access
    list of `acl_per_object` people and groups (about one in five a group) put by the owner in one PUT, and `grants` (default 2 per object) table and schema grants.
    Returns the seconds each phase took, per-kind request timings and the numbers asked for."""
    rnd = random.Random(7)
    editors = list(range(int(len(people) * 0.4)))
    assert editors, "seeding needs people to create the objects: at least 3"
    t0 = time.perf_counter()
    gs = _seed_groups(owner, people, groups, rnd, workers) if groups else []
    t_groups = time.perf_counter() - t0
    kinds = [k for k, share_ in SEED_KINDS for _ in range(int(objects * share_ / 100))]
    kinds += [SEED_KINDS[-1][0]] * (objects - len(kinds))
    rnd.shuffle(kinds)
    mine: dict[int, list[int]] = {e: [] for e in editors}
    for n in range(objects):
        mine[editors[n % len(editors)]].append(n)
    samples: list[tuple[str, int, float]] = []

    def create(e: int) -> list[tuple[str, str]]:
        who = Person(owner.url, f"{prefix}{e:04d}@example.com")
        made = []
        for n in mine[e]:
            path, body = SEED_CREATE[kinds[n]](f"{SEED_PREFIX}{kinds[n]}-{n:05d}")
            t = time.perf_counter()
            r = who.call("POST", path, json=body)
            samples.append((f"create {kinds[n]}", r.status_code, time.perf_counter() - t))
            assert r.status_code < 300, f"create {kinds[n]} as {who.username}: {r.status_code} {r.text[:200]}"
            made.append((kinds[n], str(r.json()["id"])))
        return made

    t0 = time.perf_counter()
    with cf.ThreadPoolExecutor(workers) as ex:
        objs = [o for part in ex.map(create, [e for e in editors if mine[e]]) for o in part]
    t_create = time.perf_counter() - t0
    local = threading.local()
    n_groups = min(len(gs), acl_per_object // 5)
    n_people = min(len(people), acl_per_object - n_groups)
    n_groups = min(len(gs), acl_per_object - n_people)

    def share(item: tuple[str, str]) -> int:
        kind, obj = item
        who = _worker(owner, local)
        entries = [{"principal_kind": k, "principal_id": i, "level": rnd.choice(SEED_LEVELS[kind])}
                   for k, ids in (("user", rnd.sample(people, n_people)), ("group", [g["id"] for g in rnd.sample(gs, n_groups)])) for i in ids]
        t = time.perf_counter()
        r = who.call("PUT", f"/api/ml-permissions/{kind}/{obj}", json={"entries": entries})
        samples.append((f"share {kind}", r.status_code, time.perf_counter() - t))
        assert r.status_code == 200, f"share {kind} {obj}: {r.status_code} {r.text[:200]}"
        return len(entries)

    t0 = time.perf_counter()
    with cf.ThreadPoolExecutor(workers) as ex:
        acl_rows = sum(ex.map(share, objs))
    t_share = time.perf_counter() - t0
    t0 = time.perf_counter()
    want = 2 * objects if grants is None else grants
    granted = _seed_grants(owner, [f"{prefix}{i:04d}@example.com" for i in range(len(people))] + [g["name"] for g in gs], want, rnd, workers) if want else 0
    t_grants = time.perf_counter() - t0
    return {"seconds": {"groups": round(t_groups, 1), "create": round(t_create, 1), "share": round(t_share, 1), "grants": round(t_grants, 1)},
            "requests": summarize(samples), "asked": {"groups": len(gs), "objects": len(objs), "acl_rows": acl_rows, "grants": granted}}


def seed_counts(owner: Person, workers: int = 16) -> dict[str, Any]:
    """What the API shows the owner: objects per kind (notebooks of every person, saved queries, dashboards, jobs), the access-list rows of each (GET /api/ml-permissions, one
    per object), the groups and their members, and the table and schema grants of the `seed_sNNN` schemas."""
    found = {kind: [str(o["id"]) for o in _pages(owner, path, key, **params)] for kind, (path, key, params) in SEED_LISTS.items()}
    local = threading.local()

    def rows(item: tuple[str, str]) -> tuple[str, int]:
        who = _worker(owner, local)
        r = who.call("GET", f"/api/ml-permissions/{item[0]}/{item[1]}")
        assert r.status_code == 200, f"GET access list {item}: {r.status_code} {r.text[:200]}"
        return item[0], len(r.json()["entries"])

    acl = {kind: 0 for kind in found}
    with cf.ThreadPoolExecutor(workers) as ex:
        for kind, n in ex.map(rows, [(k, i) for k, ids in found.items() for i in ids]):
            acl[kind] += n
    gs = [g for g in _pages(owner, "/api/settings/groups", None) if g["name"].startswith(SEED_PREFIX)]
    schemas = [s["schema"] for s in _pages(owner, "/api/catalog/schemas", None) if s["schema"].startswith("seed_s")]
    fqns = [f"warehouse.{s}" for s in schemas] + [f"warehouse.{s}.{t['name']}" for s in schemas for t in _pages(owner, "/api/catalog/tables", None, schema=s)]
    with cf.ThreadPoolExecutor(workers) as ex:
        grant_rows = sum(ex.map(lambda f: sum(1 for g in _pages(_worker(owner, local), "/api/catalog/grants", "grants", fqn=f) if not g["inherited"]), fqns))
    return {"objects": {k: len(v) for k, v in found.items()}, "acl_rows": acl, "groups": len(gs), "group_members": sum(len(g["members"]) for g in gs), "grant_rows": grant_rows}


def print_seed(seeded: dict[str, Any], counts: dict[str, Any]) -> None:
    print(f"workspace seeded: {json.dumps(seeded['seconds'])} s | made: {json.dumps(seeded['asked'])}")
    print(table([[op, s["n"], s["ok"], s["errors"], s["p50_ms"], s["p95_ms"]] for op, s in seeded["requests"].items()], ["request", "n", "ok", "errors", "p50 ms", "p95 ms"]))
    print("read back through the API:", json.dumps(counts), flush=True)


# ================================================================================================================================ subcommands

@dataclass
class Target:
    """The stack a subcommand measures: one this script started, or one that already runs (`--url`)."""
    url: str
    owner: Person
    proxy_pid: int | None
    api_pid: int | None
    locked_lines: Callable[[], int]
    table: str
    people: list[str]


def attach(a: argparse.Namespace, stack: "Stack | None", need_people: int, rows: int) -> Target:
    """An owner, a table `scale.<name>` of about `rows` rows and `need_people` signed-in-able people, on `stack` (built here) or on the stack `--url` names."""
    if stack is None:
        owner = Person(a.url, a.owner, a.password)
        names = [f"{a.prefix}{i:04d}@example.com" for i in range(need_people)]
        log = Path(a.api_log) if a.api_log else None
        return Target(a.url, owner, listener_pid(int(re.search(r":(\d+)$", a.url).group(1))), listener_pid(a.instance_port) if a.instance_port else None,  # type: ignore[union-attr]
                      (lambda: len(re.findall(rb"database is locked", log.read_bytes())) if log and log.exists() else 0), a.table, names)
    owner = setup_owner(stack.url)
    raise_limits(owner)
    print(f"stack {stack.url} home {stack.home}; creating scale.t with {rows:,} rows ...", flush=True)
    create_table(owner, "t", rows)
    t0 = time.perf_counter()
    ids = create_people(owner, need_people)
    print(f"{len(ids)} people created in {time.perf_counter() - t0:.0f} s", flush=True)
    if a.objects:
        t0 = time.perf_counter()
        seeded = seed_workspace(owner, ids, a.groups, a.objects, a.acl_per_object)
        print(f"workspace seeded in {time.perf_counter() - t0:.0f} s", flush=True)
        print_seed(seeded, seed_counts(owner))
    proxy_pid, api_pid = stack.pids()
    return Target(stack.url, owner, proxy_pid, api_pid, stack.locked_lines, "t", [f"user{i:04d}@example.com" for i in range(len(ids))])


def cmd_load(a: argparse.Namespace) -> int:
    env = {"LAKEHOUSE_DUCKDB_MEMORY_LIMIT": a.memory_limit} if a.memory_limit else {}
    stack = None if a.url else Stack(a.home, env, a.keep)
    try:
        if stack:
            stack.start()
        t = attach(a, stack, a.people + a.heavy_people, a.table_rows)
        crowd_names, heavy_names = t.people[:a.people], t.people[a.people:a.people + a.heavy_people] or t.people[:1]
        locked0 = t.locked_lines()
        with ProcSampler({"proxy": t.proxy_pid, "api": t.api_pid}) as sampler:
            result = asyncio.run(run_load(t.url, crowd_names, a.duration, a.think, t.table, a.heavy, heavy_names, a.exports, heavy_names[:1], a.export_rows, a.ramp, heavy_table=a.heavy_table,
                                          streams=a.streams))
        print_load(result, sampler.report(), t.locked_lines() - locked0, diagnostics_drops(t.owner), f"load: {a.people} people, {a.heavy} heavy, {a.exports} exports, {a.duration:.0f} s")
    finally:
        if stack:
            stack.stop()
    return 0


DATA_QUERIES = {
    "count": "select count(*) from scale.{t}",
    "group by (2 columns)": "select region, color, count(*) n, sum(amount) s, avg(score) a from scale.{t} group by 1, 2 order by 1, 2",
    "group by (100k groups)": "select customer_name, sum(amount) s from scale.{t} group by 1 order by 2 desc limit 10",
    "join (1,000-row dimension)": "select d.tier, count(*) n, sum(a.amount) s from scale.{t} a join scale.dim d on a.customer_id = d.customer_id group by 1 order by 1",
    "window (row_number per region)": "select region, max(rn) from (select region, row_number() over (partition by region order by ts) rn from scale.{t}) group by 1 order by 1",
}


def cmd_data(a: argparse.Namespace) -> int:
    """Tables of the given sizes through the SQL route: time and peak memory of the CREATE TABLE AS and of each query, plus the size on disk."""
    env = {"LAKEHOUSE_DUCKDB_MEMORY_LIMIT": a.memory_limit} if a.memory_limit else {}
    with Stack(a.home, env, a.keep) as stack:
        owner = setup_owner(stack.url)
        raise_limits(owner)
        owner.sql("create schema if not exists scale", 1)
        owner.sql("create table scale.dim using delta as select i::INTEGER as customer_id, 'name_' || i as cname, i % 10 as tier from range(1000) t(i)", 1)
        owner.call("GET", "/api/settings/whoami")  # starts the API process
        rows: list[list[Any]] = []
        for n in (int(x) for x in a.rows.split(",")):
            name = f"t{n}"
            _, api_pid = stack.pids()
            for label, statement in (("create table as", None), *DATA_QUERIES.items()):
                with ProcSampler({"api": api_pid}, 0.2) as sampler:
                    t0 = time.perf_counter()
                    r = owner.sql(f"create table scale.{name} using delta as {generated_rows(n)}", 1) if statement is None else owner.sql(statement.format(t=name), 1000)
                    secs = time.perf_counter() - t0
                peak = sampler.report()["api"]
                rows.append([f"{n:,}", label, r.status_code, f"{secs:.1f}", peak["rss_peak_mb"], peak["rss_peak_mb"] - peak["rss_start_mb"]])
            print(f"{n:,} rows: {sum(f.stat().st_size for f in (stack.home / 'lake').rglob('*') if f.is_file() and name in f.parts) / 1e9:.2f} GB on disk", flush=True)
        print(table(rows, ["rows", "statement", "status", "seconds", "API peak RSS MB", "growth MB"]))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--home", help="directory for the throwaway workspace (default: a temp directory); needs room for the data")
    common.add_argument("--keep", action="store_true", help="leave the home in place at the end")
    common.add_argument("--memory-limit", help="LAKEHOUSE_DUCKDB_MEMORY_LIMIT for the stack, for example 16GB")
    common.add_argument("--url", help="measure a stack that is already running instead of starting one")
    common.add_argument("--instance-port", type=int, help="with --url: the API process port (for its CPU and memory)")
    common.add_argument("--owner", default=OWNER)
    common.add_argument("--password", default=PASSWORD)
    common.add_argument("--prefix", default="user", help="with --url: people are <prefix>0000@example.com, <prefix>0001@example.com ...")
    common.add_argument("--table", default="t", help="with --url: the table scale.<name> the crowd queries")
    common.add_argument("--api-log", help="with --url: the API process log, searched for `database is locked`")
    load = sub.add_parser("load", parents=[common])
    load.add_argument("--people", type=int, default=200)
    load.add_argument("--duration", type=float, default=60)
    load.add_argument("--think", type=float, default=2.0, help="mean seconds between a person's actions")
    load.add_argument("--ramp", type=float, default=0.0, help="people arrive over this many seconds")
    load.add_argument("--streams", action="store_true", help="every person also holds the notifications stream open, as a browser tab does")
    load.add_argument("--heavy", type=int, default=0, help="loops of heavy queries running beside the crowd")
    load.add_argument("--heavy-people", type=int, default=1, help="how many distinct people run those heavy loops")
    load.add_argument("--exports", type=int, default=0, help="loops of CSV exports")
    load.add_argument("--export-rows", type=int, default=1_000_000)
    load.add_argument("--table-rows", type=int, default=2_000_000, help="rows of the table the crowd queries")
    load.add_argument("--heavy-table", help="with --url: the table scale.<name> the heavy queries and exports read (default: the crowd's table)")
    load.add_argument("--objects", type=int, default=0, help="seed this many notebooks, saved queries, dashboards and jobs (26/24/24/26 %%) made by the Editors, each with an access list; 0: none")
    load.add_argument("--groups", type=int, default=0, help="with --objects: groups of 20 to 100 people to seed (they are on the access lists)")
    load.add_argument("--acl-per-object", type=int, default=38, help="with --objects: entries (people and groups) on each object's access list")
    load.set_defaults(fn=cmd_load)
    data = sub.add_parser("data", parents=[common])
    data.add_argument("--rows", default="1000000,10000000", help="comma separated table sizes")
    data.set_defaults(fn=cmd_data)
    args = parser.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
