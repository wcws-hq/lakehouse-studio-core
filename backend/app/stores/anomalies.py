# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQLite persistence for anomaly monitors, their metric history, detected anomalies, mutes and per-metric alert state.

Timestamps are epoch milliseconds. The store holds no engine calls and never table rows: every stored number is an aggregate
(row count, null rate, mean ...) or a score derived from the history of one.
"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from app.paths import data_dir

DB_PATH = data_dir("quality") / "anomalies.sqlite"

HISTORY_LIMIT = 5000        # points kept per (monitor, metric); older ones are pruned
RESOLVED_KEEP_DAYS = 180    # resolved anomalies older than this are deleted
ACTIVE = ("open", "acknowledged", "muted")

_SCHEMA = """
create table if not exists monitors (
    id integer primary key autoincrement,
    fqn text not null,
    engine text not null default '',
    owner text not null,
    enabled integer not null default 1,
    metrics text not null,
    freshness_column text,
    interval_minutes integer not null default 60,
    detector text not null default 'ecod',
    sensitivity text not null default 'medium',
    min_history integer not null default 24,
    cooldown_hours real not null default 6,
    created_at integer not null,
    updated_at integer not null,
    next_run_at integer,
    last_run_at integer,
    last_status text,
    last_error text,
    unique (fqn, engine)
);
create table if not exists points (
    monitor_id integer not null,
    metric text not null,
    ts integer not null,
    value real not null,
    score real,
    z real,
    expected real,
    lower real,
    upper real,
    flagged integer not null default 0,
    excluded integer not null default 0,
    primary key (monitor_id, metric, ts)
) without rowid;
create table if not exists anomalies (
    id integer primary key autoincrement,
    monitor_id integer not null,
    metric text not null,
    fqn text not null,
    first_ts integer not null,
    last_ts integer not null,
    status text not null,
    severity text not null,
    score real,
    z real,
    observed real,
    expected real,
    lower real,
    upper real,
    points integer not null default 1,
    notified_at integer,
    resolved_at integer,
    resolved_reason text,
    acknowledged_by text,
    acknowledged_at integer,
    note text,
    unique (monitor_id, metric, first_ts)
);
create index if not exists anomalies_status on anomalies(status, last_ts);
create index if not exists anomalies_fqn on anomalies(fqn);
create table if not exists mutes (
    monitor_id integer not null,
    metric text not null,
    until_ms integer,
    note text not null default '',
    muted_by text not null,
    created_at integer not null,
    primary key (monitor_id, metric)
);
create table if not exists metric_state (
    monitor_id integer not null,
    metric text not null,
    last_alert_at integer,
    normal_streak integer not null default 0,
    primary key (monitor_id, metric)
);
"""

# Columns added after the first release; applied to databases created before them.
_MIGRATIONS: tuple[tuple[str, str, str], ...] = ()

_lock = threading.RLock()
_ready = False


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    global _ready
    with _lock:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(DB_PATH, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            if not _ready:
                c.execute("pragma journal_mode=wal")
                c.executescript(_SCHEMA)
                for table, column, decl in _MIGRATIONS:
                    if column not in {r[1] for r in c.execute(f"pragma table_info({table})")}:
                        c.execute(f"alter table {table} add column {column} {decl}")
                _ready = True
            yield c
            c.commit()
        finally:
            c.close()


def _monitor(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    d["metrics"] = json.loads(d["metrics"])
    d["enabled"] = bool(d["enabled"])
    d["engine"] = d["engine"] or None
    return d


# ---------------------------------------------------------------- monitors

def create_monitor(fields: dict[str, Any], now: int) -> int:
    with _db() as c:
        try:
            cur = c.execute(
                "insert into monitors (fqn, engine, owner, enabled, metrics, freshness_column, interval_minutes, detector, sensitivity,"
                " min_history, cooldown_hours, created_at, updated_at, next_run_at) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (fields["fqn"], fields["engine"] or "", fields["owner"], int(fields["enabled"]), json.dumps(fields["metrics"]),
                 fields["freshness_column"], fields["interval_minutes"], fields["detector"], fields["sensitivity"],
                 fields["min_history"], fields["cooldown_hours"], now, now, now if fields["enabled"] else None))
        except sqlite3.IntegrityError as e:
            raise ValueError(f"{fields['fqn']} already has a monitor; edit that one") from e
        return int(cur.lastrowid)


def get_monitor(monitor_id: int) -> dict[str, Any] | None:
    with _db() as c:
        return _monitor(c.execute("select * from monitors where id=?", (monitor_id,)).fetchone())


def list_monitors(fqn: str | None = None) -> list[dict[str, Any]]:
    with _db() as c:
        sql, args = "select * from monitors", ()
        if fqn:
            sql, args = sql + " where fqn=?", (fqn,)
        return [_monitor(r) for r in c.execute(sql + " order by fqn, id", args)]  # type: ignore[misc]


def update_monitor(monitor_id: int, fields: dict[str, Any], now: int) -> None:
    cols = {"enabled": lambda v: int(v), "metrics": json.dumps}
    sets, args = ["updated_at=?"], [now]
    for k, v in fields.items():
        sets.append(f"{k}=?")
        args.append(cols[k](v) if k in cols else v)
    with _db() as c:
        c.execute(f"update monitors set {', '.join(sets)} where id=?", (*args, monitor_id))


def delete_monitor(monitor_id: int) -> None:
    with _db() as c:
        for table in ("points", "anomalies", "mutes", "metric_state"):
            c.execute(f"delete from {table} where monitor_id=?", (monitor_id,))
        c.execute("delete from monitors where id=?", (monitor_id,))


def _under(column: str) -> str:
    """SQL that is true for a table name equal to, or below (schema, catalog), the object `?` names; the second `?` is its LIKE pattern."""
    return f"(lower({column}) = lower(?) or lower({column}) like ? escape '\\')"


def _like(fqn: str) -> str:
    return fqn.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"


def forget_object(fqn: str) -> int:
    """A table was dropped (or every table under a dropped schema or catalog): its monitors with their points, anomalies and mutes go with it. Returns the monitors removed."""
    args = (fqn, _like(fqn))
    with _db() as c:
        for table in ("points", "anomalies", "mutes", "metric_state"):
            c.execute(f"delete from {table} where monitor_id in (select id from monitors where {_under('fqn')})", args)
        return c.execute(f"delete from monitors where {_under('fqn')}", args).rowcount


def rename_object(old: str, new: str) -> None:
    """A table was renamed: its monitors keep measuring it under the new name, with their history."""
    with _db() as c:
        for table in ("monitors", "anomalies"):
            c.execute(f"update {table} set fqn = ? || substr(fqn, ?) where {_under('fqn')}", (new, len(old) + 1, old, _like(old)))


def due_monitors(now: int) -> list[dict[str, Any]]:
    with _db() as c:
        return [_monitor(r) for r in c.execute("select * from monitors where enabled=1 and next_run_at is not null and next_run_at<=?", (now,))]  # type: ignore[misc]


def set_next_run(monitor_id: int, next_run_at: int | None) -> None:
    with _db() as c:
        c.execute("update monitors set next_run_at=? where id=?", (next_run_at, monitor_id))


def mark_run(monitor_id: int, now: int, status: str, error: str | None) -> None:
    with _db() as c:
        c.execute("update monitors set last_run_at=?, last_status=?, last_error=? where id=?", (now, status, error, monitor_id))


# ---------------------------------------------------------------- points

def trained_points(monitor_id: int, metric: str, limit: int) -> list[tuple[int, float]]:
    """The newest `limit` points that may train the model (not excluded as anomalous), oldest first."""
    with _db() as c:
        rows = c.execute("select ts, value from points where monitor_id=? and metric=? and excluded=0 order by ts desc limit ?",
                         (monitor_id, metric, limit)).fetchall()
    return [(r["ts"], r["value"]) for r in reversed(rows)]


def add_point(monitor_id: int, metric: str, ts: int, value: float, verdict: dict[str, Any]) -> bool:
    """Store one point with its verdict; False when that (monitor, metric, ts) exists already. Prunes history beyond HISTORY_LIMIT."""
    flagged = int(verdict["flagged"])
    with _db() as c:
        cur = c.execute(
            "insert or ignore into points (monitor_id, metric, ts, value, score, z, expected, lower, upper, flagged, excluded) values (?,?,?,?,?,?,?,?,?,?,?)",
            (monitor_id, metric, ts, value, verdict["score"], verdict["z"], verdict["expected"], verdict["lower"], verdict["upper"], flagged, flagged))
        if cur.rowcount == 0:
            return False
        c.execute("delete from points where monitor_id=? and metric=? and ts <= coalesce("
                  "(select ts from points where monitor_id=? and metric=? order by ts desc limit 1 offset ?), -1)",
                  (monitor_id, metric, monitor_id, metric, HISTORY_LIMIT))
        return True


def readmit_points(monitor_id: int, metric: str, since_ts: int) -> None:
    """Let flagged points from `since_ts` on train the model again (the new level has become the baseline)."""
    with _db() as c:
        c.execute("update points set excluded=0 where monitor_id=? and metric=? and ts>=?", (monitor_id, metric, since_ts))


def series(monitor_id: int, metric: str, since_ts: int) -> list[dict[str, Any]]:
    with _db() as c:
        return [dict(r) for r in c.execute(
            "select ts, value, score, z, expected, lower, upper, flagged from points where monitor_id=? and metric=? and ts>=? order by ts",
            (monitor_id, metric, since_ts))]


# ---------------------------------------------------------------- anomalies

def active_anomaly(monitor_id: int, metric: str) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from anomalies where monitor_id=? and metric=? and status in ('open','acknowledged','muted')",
                      (monitor_id, metric)).fetchone()
        return dict(r) if r else None


def open_anomaly(monitor_id: int, metric: str, fqn: str, status: str, point: dict[str, Any]) -> dict[str, Any]:
    with _db() as c:
        c.execute(
            "insert into anomalies (monitor_id, metric, fqn, first_ts, last_ts, status, severity, score, z, observed, expected, lower, upper)"
            " values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (monitor_id, metric, fqn, point["ts"], point["ts"], status, point["severity"], point["score"], point["z"], point["value"],
             point["expected"], point["lower"], point["upper"]))
        return dict(c.execute("select * from anomalies where monitor_id=? and metric=? and first_ts=?", (monitor_id, metric, point["ts"])).fetchone())


def extend_anomaly(anomaly_id: int, point: dict[str, Any], severity: str, peak: bool) -> None:
    """Another flagged point of the same episode: count it, keep the worst severity, and keep the peak point's numbers."""
    with _db() as c:
        c.execute("update anomalies set last_ts=?, points=points+1, severity=? where id=?", (point["ts"], severity, anomaly_id))
        if peak:
            c.execute("update anomalies set score=?, z=?, observed=?, expected=?, lower=?, upper=? where id=?",
                      (point["score"], point["z"], point["value"], point["expected"], point["lower"], point["upper"], anomaly_id))


def mark_notified(anomaly_id: int, ts: int) -> None:
    with _db() as c:
        c.execute("update anomalies set notified_at=? where id=?", (ts, anomaly_id))


def resolve_anomaly(anomaly_id: int, now: int, reason: str) -> None:
    with _db() as c:
        c.execute("update anomalies set status='resolved', resolved_at=?, resolved_reason=? where id=?", (now, reason, anomaly_id))


def get_anomaly(anomaly_id: int) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from anomalies where id=?", (anomaly_id,)).fetchone()
        return dict(r) if r else None


def acknowledge(anomaly_id: int, user: str, note: str | None, now: int) -> bool:
    """open or muted -> acknowledged; False when the anomaly is not in one of those states."""
    with _db() as c:
        cur = c.execute("update anomalies set status='acknowledged', acknowledged_by=?, acknowledged_at=?, note=coalesce(?, note) "
                        "where id=? and status in ('open','muted')", (user, now, note, anomaly_id))
        return cur.rowcount > 0


def list_anomalies(*, fqn: str | None, status: str | None, severity: str | None, monitor_id: int | None, limit: int, after: tuple[str, list[Any]] = ("", [])) -> list[dict[str, Any]]:
    """Newest first by (last_ts, id). `after` is the keyset clause of `pagination.sql_after(["last_ts", "id"], pager)`: only rows strictly after it."""
    where, args = [], []
    if fqn:
        where.append("fqn=?"); args.append(fqn)
    if status == "active":
        where.append("status in ('open','acknowledged','muted')")
    elif status:
        where.append("status=?"); args.append(status)
    if severity:
        where.append("severity=?"); args.append(severity)
    if monitor_id is not None:
        where.append("monitor_id=?"); args.append(monitor_id)
    if after[0]:
        where.append(after[0]); args.extend(after[1])
    sql = "select * from anomalies" + (" where " + " and ".join(where) if where else "") + " order by last_ts desc, id desc limit ?"
    with _db() as c:
        return [dict(r) for r in c.execute(sql, (*args, limit))]


def active_by_monitor() -> dict[int, dict[str, int]]:
    """{monitor_id: {severity: count}} of anomalies that are open or acknowledged (muted ones are not counted)."""
    out: dict[int, dict[str, int]] = {}
    with _db() as c:
        for r in c.execute("select monitor_id, severity, count(*) as n from anomalies where status in ('open','acknowledged') group by monitor_id, severity"):
            out.setdefault(r["monitor_id"], {})[r["severity"]] = r["n"]
    return out


def prune_resolved(now: int) -> None:
    with _db() as c:
        c.execute("delete from anomalies where status='resolved' and resolved_at < ?", (now - RESOLVED_KEEP_DAYS * 86_400_000,))


# ---------------------------------------------------------------- mutes and alert state

def set_mute(monitor_id: int, metric: str, until_ms: int | None, note: str, user: str, now: int) -> None:
    """Mute a metric and move its active anomaly to muted."""
    with _db() as c:
        c.execute("insert or replace into mutes (monitor_id, metric, until_ms, note, muted_by, created_at) values (?,?,?,?,?,?)",
                  (monitor_id, metric, until_ms, note, user, now))
        c.execute("update anomalies set status='muted' where monitor_id=? and metric=? and status in ('open','acknowledged')", (monitor_id, metric))


def clear_mute(monitor_id: int, metric: str) -> bool:
    """Remove a mute; its muted anomaly becomes open again. False when the metric was not muted."""
    with _db() as c:
        cur = c.execute("delete from mutes where monitor_id=? and metric=?", (monitor_id, metric))
        c.execute("update anomalies set status='open' where monitor_id=? and metric=? and status='muted'", (monitor_id, metric))
        return cur.rowcount > 0


def expire_mutes(now: int) -> None:
    with _db() as c:
        for r in c.execute("select monitor_id, metric from mutes where until_ms is not null and until_ms<=?", (now,)).fetchall():
            c.execute("delete from mutes where monitor_id=? and metric=?", (r["monitor_id"], r["metric"]))
            c.execute("update anomalies set status='open' where monitor_id=? and metric=? and status='muted'", (r["monitor_id"], r["metric"]))


def mutes_of(monitor_id: int | None = None) -> list[dict[str, Any]]:
    with _db() as c:
        sql, args = "select * from mutes", ()
        if monitor_id is not None:
            sql, args = sql + " where monitor_id=?", (monitor_id,)
        return [dict(r) for r in c.execute(sql, args)]


def get_state(monitor_id: int, metric: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from metric_state where monitor_id=? and metric=?", (monitor_id, metric)).fetchone()
        return dict(r) if r else {"monitor_id": monitor_id, "metric": metric, "last_alert_at": None, "normal_streak": 0}


def save_state(monitor_id: int, metric: str, last_alert_at: int | None, normal_streak: int) -> None:
    with _db() as c:
        c.execute("insert or replace into metric_state (monitor_id, metric, last_alert_at, normal_streak) values (?,?,?,?)",
                  (monitor_id, metric, last_alert_at, normal_streak))
