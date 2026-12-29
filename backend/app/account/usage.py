# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Usage and cost figures for the account console, read from each environment's own state directory.

Nothing here asks an environment's API process: the stores are opened read-only (`file:...?mode=ro`), so the numbers are available
while an environment is stopped and the account console never writes into a workspace. How every figure is derived, and which ones
cannot be, is written up in `app/account/README.md` (section "Usage and audit").

Window: the last N UTC calendar days including today. Daily series are bucketed by UTC date.
Sources (paths below `environments.data_root`):
    history.sqlite                     one row per SQL statement (queries run, failed, users)
    compute.sqlite                     warehouses and `warehouse_clusters`, the running cluster count over time (warehouse uptime and DBU)
    serverless/serverless.sqlite       `segments`, billed uptime of pool workers with the hourly price recorded when they started
    jobs.sqlite                        `job_runs`, with start and end times
    ops/ops.sqlite                     `usage_daily`, the quota ledger (workspace-wide export rows, SQL seconds and AI tokens per day)
"""
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from app.paths import DEFAULT_DATA_ROOT
from app.stores.compute import CLUSTER_LOG_DAYS
from app.stores.settings import WAREHOUSE_SIZES

# Assumption, not a recorded price: the workspace has no billing. A warehouse's estimated cost is DBU-hours times this rate.
DBU_USD = 0.55
DBU_PER_CLUSTER = dict(WAREHOUSE_SIZES)
CONVENIENCE_DAYS = 30  # `queries_30d` and `compute_hours_30d` on every item, whatever period was asked for


class Unavailable(Exception):
    """A store exists but cannot be read; the figures that come from it are reported as null."""


def open_ro(path: Path) -> sqlite3.Connection | None:
    """A read-only connection, or None when the store was never created (the environment never used that feature)."""
    if not path.is_file():
        return None
    try:
        c = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=5)
        c.row_factory = sqlite3.Row
        c.execute("select 1 from sqlite_master limit 1").fetchone()
        return c
    except sqlite3.Error as e:
        raise Unavailable(f"{path.name}: {e}") from e


def rows(c: sqlite3.Connection, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    try:
        return c.execute(sql, args).fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return []  # the feature was never used in this environment
        raise Unavailable(str(e)) from e
    except sqlite3.Error as e:
        raise Unavailable(str(e)) from e


def parse_ts(iso: str) -> float:
    d = datetime.fromisoformat(iso)
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def _day(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).date().isoformat()


def _spread(a: float, b: float, lo: float, hi: float, add: Callable[[str, float], None]) -> None:
    """Calls `add(date, hours)` for the part of [a, b] inside [lo, hi], split at UTC midnights."""
    a, b = max(a, lo), min(b, hi)
    while a < b:
        nxt = (datetime.fromtimestamp(a, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp()
        end = min(b, nxt)
        add(_day(a), (end - a) / 3600)
        a = end


_FIELDS = ("queries", "failed_queries", "wh_hours", "dbu_hours", "sl_hours", "sl_cost", "job_runs", "failed_job_runs", "job_hours", "export_rows", "sql_seconds", "ai_tokens")
# which store each daily field comes from: a store that cannot be read turns its fields into null
_STORE_OF = {"queries": "history", "failed_queries": "history", "wh_hours": "compute", "dbu_hours": "compute", "sl_hours": "serverless",
             "sl_cost": "serverless", "job_runs": "jobs", "failed_job_runs": "jobs", "job_hours": "jobs",
             "export_rows": "ops", "sql_seconds": "ops", "ai_tokens": "ops"}


def _history(root: Path, start: datetime, cut: datetime, daily: dict[str, dict[str, float]]) -> int:
    c = open_ro(root / "history.sqlite")
    if c is None:
        return 0
    with closing(c):
        for r in rows(c, "select substr(started_at,1,10) d, count(*) n, coalesce(sum(status='FAILED'),0) f from history where started_at >= ? group by d",
                       (start.isoformat(),)):
            if r["d"] in daily:
                daily[r["d"]]["queries"] += r["n"]
                daily[r["d"]]["failed_queries"] += r["f"]
        return rows(c, "select count(distinct user) n from history where started_at >= ?", (cut.isoformat(),))[0]["n"]


def instance_last_seen(slug: str) -> float | None:
    """When the environment's process last wrote its log (its shutdown, for a stopped environment); None when it never ran under the launcher."""
    log = DEFAULT_DATA_ROOT / "logs" / f"{slug}.log"
    return log.stat().st_mtime if log.is_file() else None


def _open_end(start: float, now: float, running: bool, last_seen: float | None, fallback: float) -> float:
    """Where a window that is still open in the records ends: now for a running environment, otherwise when the environment was last seen
    (`fallback`, the record's own last activity, when it never logged)."""
    if running:
        return now
    return max(start, min(last_seen if last_seen is not None else fallback, now))


def _warehouses(root: Path, start: datetime, cut: datetime, now: datetime, running: bool, last_seen: float | None, daily: dict[str, dict[str, float]]) -> list[dict[str, Any]]:
    """Uptime windows from `warehouse_clusters` (cluster count at each change). One window per run of a constant, non-zero count."""
    c = open_ro(root / "compute.sqlite")
    if c is None:
        return []
    out = []
    lo, hi, cut_lo = start.timestamp(), now.timestamp(), cut.timestamp()
    with closing(c):
        for w in rows(c, "select id, name, size, type, state, last_active_at, auto_stop_minutes from warehouses order by name collate nocase"):
            per_dbu = DBU_PER_CLUSTER.get(w["size"])
            if per_dbu is None:
                raise Unavailable(f"warehouse {w['name']} has the unknown size {w['size']}")
            events = [(parse_ts(r["ts"]), r["clusters"]) for r in rows(c, "select ts, clusters from warehouse_clusters where warehouse_id=? order by id", (w["id"],))]
            hours = dbu_hours = 0.0
            for i, (t, n) in enumerate(events):
                if n <= 0:
                    continue
                if i + 1 < len(events):
                    end = events[i + 1][0]
                else:
                    active = parse_ts(w["last_active_at"]) if w["last_active_at"] else t
                    end = _open_end(t, hi, running, last_seen, active)
                    if not running and w["auto_stop_minutes"]:  # the idle reaper would have stopped it by then, had the environment been up
                        end = max(t, min(end, active + w["auto_stop_minutes"] * 60))

                def add(d: str, h: float, n: int = n) -> None:
                    if d in daily:
                        daily[d]["wh_hours"] += h
                        daily[d]["dbu_hours"] += h * n * per_dbu
                _spread(t, end, lo, hi, add)
                inside = max(0.0, min(end, hi) - max(t, cut_lo)) / 3600
                hours += inside
                dbu_hours += inside * n * per_dbu
            out.append({"id": w["id"], "name": w["name"], "size": w["size"], "type": w["type"], "state": w["state"],
                        "hours": round(hours, 4), "dbu_hours": round(dbu_hours, 4), "estimated_cost": round(dbu_hours * DBU_USD, 4)})
    return out


def _serverless(root: Path, start: datetime, cut: datetime, now: datetime, running: bool, last_seen: float | None, daily: dict[str, dict[str, float]]) -> list[dict[str, Any]]:
    c = open_ro(root / "serverless" / "serverless.sqlite")
    if c is None:
        return []
    lo, hi, cut_lo = start.timestamp(), now.timestamp(), cut.timestamp()
    pools: dict[str, dict[str, Any]] = {}
    with closing(c):
        for p in rows(c, "select id, name, kind from pools"):
            pools[p["id"]] = {"id": p["id"], "name": p["name"], "provider": p["kind"], "hours": 0.0, "estimated_cost": 0.0, "hourly_cost": None, "workers": set()}
        segs = rows(c, "select s.cluster_id, s.pool_id, s.started_at, s.ended_at, s.hourly_cost, k.last_activity_at "
                        "from segments s left join clusters k on k.id = s.cluster_id where s.ended_at is null or s.ended_at >= ?", (start.isoformat(),))
        for s in segs:
            pool = pools.get(s["pool_id"])
            if pool is None:
                continue
            a = parse_ts(s["started_at"])
            if s["ended_at"]:
                b = parse_ts(s["ended_at"])
            else:
                b = _open_end(a, hi, running, last_seen, parse_ts(s["last_activity_at"]) if s["last_activity_at"] else a)
            rate = s["hourly_cost"]

            def add(d: str, h: float, rate: float = rate) -> None:
                if d in daily:
                    daily[d]["sl_hours"] += h
                    daily[d]["sl_cost"] += h * rate
            _spread(a, b, lo, hi, add)
            inside = max(0.0, min(b, hi) - max(a, cut_lo)) / 3600
            if inside > 0:
                pool["hours"] += inside
                pool["estimated_cost"] += inside * rate
                pool["hourly_cost"] = rate
                pool["workers"].add(s["cluster_id"])
    return [{**{k: v for k, v in p.items() if k != "workers"}, "workers": len(p["workers"]), "hours": round(p["hours"], 4),
             "estimated_cost": round(p["estimated_cost"], 4)} for p in pools.values()]


def _jobs(root: Path, start: datetime, now: datetime, daily: dict[str, dict[str, float]]) -> None:
    c = open_ro(root / "jobs.sqlite")
    if c is None:
        return
    lo, hi = start.timestamp(), now.timestamp()
    with closing(c):
        for r in rows(c, "select status, created_at, start_time, end_time from job_runs where coalesce(start_time, created_at) >= ?", (int(lo * 1000),)):
            began = (r["start_time"] or r["created_at"]) / 1000
            d = _day(began)
            if d not in daily:
                continue
            daily[d]["job_runs"] += 1
            daily[d]["failed_job_runs"] += r["status"] == "failed"
            if r["start_time"] and r["end_time"] and r["end_time"] >= r["start_time"]:
                def add(day: str, h: float) -> None:
                    if day in daily:
                        daily[day]["job_hours"] += h
                _spread(r["start_time"] / 1000, r["end_time"] / 1000, lo, hi, add)


def _ops(root: Path, start: datetime, daily: dict[str, dict[str, float]]) -> None:
    """The quota ledger (`ops/ops.sqlite`, table `usage_daily`, written by the workspace itself): its workspace-wide rows per UTC day."""
    c = open_ro(root / "ops" / "ops.sqlite")
    if c is None:
        return
    with closing(c):
        for r in rows(c, "select day, metric, amount from usage_daily where scope = 'workspace' and day >= ? and metric in ('export_rows', 'sql_seconds', 'ai_tokens')",
                      (start.date().isoformat(),)):
            if r["day"] in daily:
                daily[r["day"]][r["metric"]] += r["amount"]


def collect(env: dict[str, Any], days: int, *, running: bool, now: datetime | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Usage of one environment over the last `days` UTC days: (summary item, {"daily": [...], "warehouses": [...], "pools": [...]})."""
    now = now or datetime.now(timezone.utc)
    horizon = max(days, CONVENIENCE_DAYS)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = midnight - timedelta(days=horizon - 1)
    cut = midnight - timedelta(days=days - 1)
    dates = [(start + timedelta(days=i)).date().isoformat() for i in range(horizon)]
    daily: dict[str, dict[str, float]] = {d: dict.fromkeys(_FIELDS, 0.0) for d in dates}
    root = Path(env["data_root"])
    last_seen = None if running else instance_last_seen(env["slug"])
    unavailable: dict[str, str] = {}

    def run(store: str, fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except Unavailable as e:
            unavailable[store] = str(e)
            return None

    users = run("history", lambda: _history(root, start, cut, daily))
    warehouses = run("compute", lambda: _warehouses(root, start, cut, now, running, last_seen, daily)) or []
    pools = run("serverless", lambda: _serverless(root, start, cut, now, running, last_seen, daily)) or []
    run("jobs", lambda: _jobs(root, start, now, daily))
    run("ops", lambda: _ops(root, start, daily))

    def total(field: str, since: str) -> float | None:
        if _STORE_OF[field] in unavailable:
            return None
        return sum(v[field] for d, v in daily.items() if d >= since)

    def both(a: float | None, b: float | None) -> float | None:
        return None if a is None or b is None else a + b

    def hours(v: float | None) -> float | None:
        return None if v is None else round(v, 4)

    def count(v: float | None) -> int | None:
        return None if v is None else round(v)

    cut_day, cut30 = cut.date().isoformat(), dates[horizon - CONVENIENCE_DAYS]
    dbu = total("dbu_hours", cut_day)
    wh_cost = None if dbu is None else dbu * DBU_USD
    cloud_cost = total("sl_cost", cut_day)
    notes = []
    if "compute" not in unavailable and warehouses and horizon > CLUSTER_LOG_DAYS:
        notes.append(f"Warehouse uptime is only recorded for the last {CLUSTER_LOG_DAYS} days, so warehouse hours before that are not included in any figure.")
    if not running and (warehouses or pools):
        notes.append("The environment is not running: a warehouse or worker that was still up when it stopped counts until the environment's process last wrote its log.")
    item: dict[str, Any] = {
        "slug": env["slug"], "name": env["name"], "color": env.get("color"),
        "queries": count(total("queries", cut_day)), "failed_queries": count(total("failed_queries", cut_day)), "users": users,
        "job_runs": count(total("job_runs", cut_day)), "failed_job_runs": count(total("failed_job_runs", cut_day)), "job_hours": hours(total("job_hours", cut_day)),
        "warehouse_hours": hours(total("wh_hours", cut_day)), "serverless_hours": hours(total("sl_hours", cut_day)),
        "compute_hours": hours(both(total("wh_hours", cut_day), total("sl_hours", cut_day))),
        "dbu_hours": hours(dbu), "warehouse_cost": hours(wh_cost), "cloud_cost": hours(cloud_cost), "estimated_cost": hours(both(wh_cost, cloud_cost)),
        "queries_30d": count(total("queries", cut30)), "compute_hours_30d": hours(both(total("wh_hours", cut30), total("sl_hours", cut30))),
        "export_rows": count(total("export_rows", cut_day)), "sql_seconds": hours(total("sql_seconds", cut_day)), "ai_tokens": count(total("ai_tokens", cut_day)),
        "unavailable": sorted(unavailable), "notes": notes,
    }

    def day_row(d: str) -> dict[str, Any]:
        v = {f: (None if _STORE_OF[f] in unavailable else daily[d][f]) for f in _FIELDS}
        cost = None if v["dbu_hours"] is None or v["sl_cost"] is None else v["dbu_hours"] * DBU_USD + v["sl_cost"]
        return {"date": d, "slug": env["slug"], "queries": count(v["queries"]), "failed_queries": count(v["failed_queries"]),
                "compute_hours": hours(both(v["wh_hours"], v["sl_hours"])), "warehouse_hours": hours(v["wh_hours"]), "serverless_hours": hours(v["sl_hours"]),
                "job_runs": count(v["job_runs"]), "job_hours": hours(v["job_hours"]), "estimated_cost": hours(cost),
                "export_rows": count(v["export_rows"]), "sql_seconds": hours(v["sql_seconds"]), "ai_tokens": count(v["ai_tokens"])}

    return item, {"daily": [day_row(d) for d in dates if d >= cut_day], "warehouses": warehouses, "pools": pools}


def cloud_rows(env: dict[str, Any], pools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pool estimates per provider for one environment (a pool's provider is its kind: local, host, aws, gcp, azure, digitalocean)."""
    by: dict[str, dict[str, Any]] = {}
    for p in pools:
        if p["hours"] <= 0:
            continue
        r = by.setdefault(p["provider"], {"slug": env["slug"], "name": env["name"], "provider": p["provider"], "pools": 0, "hours": 0.0, "estimated_cost": 0.0})
        r["pools"] += 1
        r["hours"] += p["hours"]
        r["estimated_cost"] += p["estimated_cost"]
    return [{**r, "hours": round(r["hours"], 4), "estimated_cost": round(r["estimated_cost"], 4)} for r in by.values()]


def sum_known(items: list[dict[str, Any]], field: str) -> float | None:
    """Sum of a field over the items that have it; null when none does."""
    vals = [i[field] for i in items if i[field] is not None]
    return round(sum(vals), 4) if vals else None
