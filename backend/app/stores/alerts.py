# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Alerts and their evaluation history (SQLite, backend/data/alerts.sqlite)."""
import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator
from app.paths import data_file
from app.stores.destinations import SEALED, vault  # alert-owned destination URLs are sealed with the same notify vault as workspace destinations
from app.stores.workspace import PLACEHOLDER_OWNERS

DB_PATH = data_file("alerts.sqlite")
MAX_EVALUATIONS_PER_ALERT = 500
NAME_MAX = 200

_SCHEMA = """
create table if not exists alerts (
    id text primary key,
    name text not null,
    query_id text not null,
    column_name text,
    operator text not null,
    threshold text,
    empty_state text not null,
    paused integer not null default 0,
    owner text not null,
    state text not null default 'UNKNOWN',
    last_value text,
    last_error text,
    last_evaluated_at text,
    created_at text not null,
    updated_at text not null
);
create table if not exists evaluations (
    id integer primary key autoincrement,
    alert_id text not null references alerts(id) on delete cascade,
    evaluated_at text not null,
    state text not null,
    value text,
    error text,
    duration_ms integer not null,
    trigger text not null
);
create index if not exists evaluations_alert on evaluations (alert_id, id desc);
create table if not exists destinations (
    id text primary key,
    alert_id text not null references alerts(id) on delete cascade,
    label text not null,
    url text not null,
    created_at text not null,
    last_status text,
    last_attempt_at text,
    last_error text
);
create index if not exists destinations_alert on destinations (alert_id);
create table if not exists workspace_links (
    alert_id text not null references alerts(id) on delete cascade,
    destination_id text not null,
    primary key (alert_id, destination_id)
);
create table if not exists alert_user (
    username text not null,
    alert_id text not null references alerts(id) on delete cascade,
    starred integer not null default 0,
    primary key (username, alert_id)
);
"""

# Columns added after the first release; applied to existing databases on start.
_MIGRATIONS = {
    "alerts": {"notify_subject": "text", "notify_body": "text",
               "notify_frequency": "text not null default 'once'", "trashed_at": "text",
               "aggregation": "text not null default 'first'", "notify_on_ok": "integer not null default 0", "retrigger_seconds": "integer",
               "scheduled_state": "text not null default 'UNKNOWN'", "last_notified_at": "text", "subscribers": "text not null default '[]'",
               "schedule_cron": "text", "schedule_timezone": "text not null default 'UTC'", "last_scheduled_at": "text", "warehouse_id": "text",
               "threshold_column": "text", "threshold_aggregation": "text not null default 'first'", "last_threshold": "text"},
    "evaluations": {"notified": "text not null default '[]'", "failed": "text not null default '[]'", "notify_pending": "integer not null default 0",
                    "pending_data": "text", "threshold": "text"},
}


def _cron_for_interval(seconds: int) -> str:
    """The Quartz expression that fires about as often as an interval of `seconds` did (alerts used to run every N seconds; they now run on a cron schedule with a time zone).
    Whole minutes, hours and days map exactly; under a minute the step is the divisor of 60 seconds nearest to the interval (a step that does not divide the minute leaves a gap
    of a second or two at the turn of the minute, which a schedule refuses); an odd interval above a minute is rounded to the nearest minute."""
    if seconds < 60:
        step = min((10, 12, 15, 20, 30, 60), key=lambda d: abs(d - seconds))
        return "0 * * * * ?" if step == 60 else f"0/{step} * * * * ?"
    minutes = max(round(seconds / 60), 1)
    if minutes < 60:
        return f"0 0/{minutes} * * * ?"
    hours = round(minutes / 60)
    if hours < 24:
        return f"0 0 0/{hours} * * ?"
    return f"0 0 0 1/{round(hours / 24)} * ?"

# The message variables as Databricks names them; templates saved with the earlier lower-case names are rewritten once when the store opens.
_VARIABLE_RENAMES = {"alert_name": "ALERT_NAME", "state": "ALERT_STATUS", "previous_state": "ALERT_PREVIOUS_STATUS", "condition": "ALERT_CONDITION_TEXT",
                     "value": "QUERY_RESULT_VALUE", "threshold": "ALERT_THRESHOLD", "operator": "ALERT_CONDITION", "column": "ALERT_COLUMN",
                     "query_name": "QUERY_NAME", "error": "ALERT_ERROR", "evaluated_at": "ALERT_EVALUATED_AT", "alert_url": "ALERT_URL"}
_OLD_VARIABLE = re.compile(r"\{\{\s*(" + "|".join(_VARIABLE_RENAMES) + r")\s*\}\}")

_init_lock = threading.Lock()
_initialized = False

_UPDATABLE = {"name", "query_id", "column_name", "operator", "threshold", "threshold_column", "threshold_aggregation", "empty_state", "schedule_cron", "schedule_timezone",
              "warehouse_id", "paused", "notify_subject", "notify_body", "notify_frequency", "aggregation", "notify_on_ok", "retrigger_seconds", "subscribers"}
_BOOLEAN = {"paused", "notify_on_ok"}


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma foreign_keys = on")
    try:
        if not _initialized:
            with _init_lock:
                conn.executescript(_SCHEMA)
                for table, columns in _MIGRATIONS.items():
                    have = {r["name"] for r in conn.execute(f"pragma table_info({table})")}
                    for col, typ in columns.items():
                        if col not in have:
                            conn.execute(f"alter table {table} add column {col} {typ}")
                            if col == "scheduled_state":  # alerts that existed keep their state as the point the next scheduled run compares with: no notification at upgrade
                                conn.execute("update alerts set scheduled_state = state")
                for row in conn.execute("select id, notify_subject, notify_body from alerts where notify_subject like '%{{%' or notify_body like '%{{%'").fetchall():
                    renamed = [None if t is None else _OLD_VARIABLE.sub(lambda m: "{{" + _VARIABLE_RENAMES[m.group(1)] + "}}", t) for t in (row["notify_subject"], row["notify_body"])]
                    if renamed != [row["notify_subject"], row["notify_body"]]:
                        conn.execute("update alerts set notify_subject = ?, notify_body = ? where id = ?", (*renamed, row["id"]))
                have_alerts = {r["name"] for r in conn.execute("pragma table_info(alerts)")}
                if "interval_seconds" in have_alerts:  # alerts from before cron schedules: keep their cadence, then drop the column
                    for row in conn.execute("select id, interval_seconds from alerts where interval_seconds is not null and schedule_cron is null").fetchall():
                        conn.execute("update alerts set schedule_cron = ? where id = ?", (_cron_for_interval(row["interval_seconds"]), row["id"]))
                    conn.execute("alter table alerts drop column interval_seconds")
                if "favorite" in have_alerts:  # a favorite used to be one flag shared by everyone: the creator keeps the star (none for an alert no person created), then the flag goes
                    marks = ",".join("?" * len(PLACEHOLDER_OWNERS))
                    conn.execute(f"insert or ignore into alert_user (username, alert_id, starred) select owner, id, 1 from alerts where favorite = 1 and owner not in ({marks})", tuple(PLACEHOLDER_OWNERS))
                    conn.execute("alter table alerts drop column favorite")
                conn.commit()
                DB_PATH.chmod(0o600)  # destination URLs carry credentials
                legacy = conn.execute("select id, url from destinations where url not like ?", (SEALED + "%",)).fetchall()
                if legacy:
                    conn.execute("pragma secure_delete = on")  # the rows being sealed leave no readable pages behind
                    for row in legacy:
                        conn.execute("update destinations set url = ? where id = ?", (_seal(row["url"]), row["id"]))
                    conn.commit()
                _initialized = True
        yield conn
        conn.commit()
    finally:
        conn.close()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["paused"] = bool(d["paused"])
    d["notify_on_ok"] = bool(d["notify_on_ok"])
    d["subscribers"] = json.loads(d["subscribers"])
    return d


def create(*, name: str, query_id: str, column_name: str | None, operator: str, threshold: str | None,
           empty_state: str, schedule_cron: str | None, schedule_timezone: str = "UTC", paused: bool, owner: str,
           notify_subject: str | None = None, notify_body: str | None = None,
           notify_frequency: str = "once", aggregation: str = "first", notify_on_ok: bool = False,
           retrigger_seconds: int | None = None, subscribers: list[str] | None = None, warehouse_id: str | None = None,
           threshold_column: str | None = None, threshold_aggregation: str = "first") -> dict[str, Any]:
    now = now_iso()
    aid = str(uuid.uuid4())
    with _connect() as c:
        c.execute(
            "insert into alerts (id, name, query_id, column_name, operator, threshold, empty_state, schedule_cron, schedule_timezone, last_scheduled_at, "
            "paused, owner, created_at, updated_at, notify_subject, notify_body, notify_frequency, aggregation, notify_on_ok, retrigger_seconds, subscribers, warehouse_id, "
            "threshold_column, threshold_aggregation) "
            "values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (aid, name, query_id, column_name, operator, threshold, empty_state, schedule_cron, schedule_timezone, now, int(paused), owner,
             now, now, notify_subject, notify_body, notify_frequency, aggregation, int(notify_on_ok), retrigger_seconds, json.dumps(subscribers or []), warehouse_id,
             threshold_column, threshold_aggregation))
    return get(aid)  # type: ignore[return-value]


def get(alert_id: str) -> dict[str, Any] | None:
    """A live alert; trashed alerts do not resolve (see get_any)."""
    with _connect() as c:
        r = c.execute("select * from alerts where id = ? and trashed_at is null", (alert_id,)).fetchone()
    return _row(r) if r else None


def get_any(alert_id: str) -> dict[str, Any] | None:
    """An alert whether or not it is in the trash."""
    with _connect() as c:
        r = c.execute("select * from alerts where id = ?", (alert_id,)).fetchone()
    return _row(r) if r else None


def owner_of(alert_id: str) -> str | None:
    """The recorded creator of an alert, trashed or not; None when there is no such alert (the resolver asks this)."""
    with _connect() as c:
        r = c.execute("select owner from alerts where id = ?", (alert_id,)).fetchone()
    return r["owner"] if r else None


def owner_index() -> dict[str, str]:
    """Every alert id, trashed ones too, with its creator, in one query (the resolver's bulk mode)."""
    with _connect() as c:
        return {r["id"]: r["owner"] for r in c.execute("select id, owner from alerts")}


def set_owner(alert_id: str, owner: str) -> bool:
    """Makes `owner` the alert's owner. False when there is no such alert. Idempotent: naming the current owner changes nothing, and `updated_at` is left alone."""
    with _connect() as c:
        return c.execute("update alerts set owner = ? where id = ?", (owner, alert_id)).rowcount > 0


def list_all(*, text: str | None, state: str | None, owner: str | None, favorite_of: str | None = None, modified_since: str | None = None) -> list[dict[str, Any]]:
    """Live alerts, newest change first. `favorite_of` keeps only the alerts that person starred."""
    where, args = ["trashed_at is null"], []
    if favorite_of is not None:
        where.append("id in (select alert_id from alert_user where username = ? and starred = 1)")
        args.append(favorite_of)
    if modified_since:
        where.append("updated_at >= ?")
        args.append(modified_since)
    if text:
        where.append("name like ? escape '\\'")
        args.append("%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    if state:
        where.append("state = ?")
        args.append(state)
    if owner:
        where.append("owner = ?")
        args.append(owner)
    clause = " where " + " and ".join(where)
    with _connect() as c:
        rows = c.execute("select * from alerts" + clause + " order by updated_at desc, id desc", args).fetchall()
    return [_row(r) for r in rows]


def list_trashed() -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute("select * from alerts where trashed_at is not null order by trashed_at desc").fetchall()
    return [_row(r) for r in rows]


def starred(user: str) -> set[str]:
    """The ids of the alerts `user` has as favorites (a favorite belongs to one person, not to the alert)."""
    with _connect() as c:
        return {r[0] for r in c.execute("select alert_id from alert_user where username = ? and starred = 1", (user,))}


def set_starred(user: str, alert_id: str, value: bool) -> None:
    """Makes the alert a favorite of `user` or not. Idempotent."""
    with _connect() as c:
        c.execute("insert into alert_user (username, alert_id, starred) values (?,?,?) on conflict(username, alert_id) do update set starred = excluded.starred", (user, alert_id, int(value)))


def scheduled() -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute("select * from alerts where schedule_cron is not null and paused = 0 and trashed_at is null").fetchall()
    return [_row(r) for r in rows]


def claim_schedule(alert_id: str, seen: str | None, now: str) -> bool:
    """Takes the scheduled slot of an alert: true for exactly one caller among those that saw the same `last_scheduled_at` (`seen`), so two scheduler ticks, or two server
    processes on the same data, never run the same slot twice."""
    with _connect() as c:
        return c.execute("update alerts set last_scheduled_at = ? where id = ? and last_scheduled_at is ? and paused = 0 and trashed_at is null and schedule_cron is not null",
                         (now, alert_id, seen)).rowcount > 0


def update(alert_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
    sets, args = [], []
    for k, v in fields.items():
        if k not in _UPDATABLE:
            raise KeyError(k)
        sets.append(f"{k} = ?")
        args.append(int(v) if k in _BOOLEAN else json.dumps(v) if k == "subscribers" else v)
    if not sets:
        return get(alert_id)
    sets.append("updated_at = ?")
    args.append(now_iso())
    with _connect() as c:
        before = c.execute("select schedule_cron, schedule_timezone, paused from alerts where id = ? and trashed_at is null", (alert_id,)).fetchone()
        if before is None:
            return None
        if any(k in fields and (int(fields[k]) if k == "paused" else fields[k]) != before[k] for k in ("schedule_cron", "schedule_timezone", "paused")):
            sets.append("last_scheduled_at = ?")  # a changed or resumed schedule counts from now: no catch-up run for the time it was off
            args.append(now_iso())
        c.execute(f"update alerts set {', '.join(sets)} where id = ? and trashed_at is null", [*args, alert_id])
    return get(alert_id)


def trash(alert_id: str) -> bool:
    """Soft delete: the alert stops running and disappears from lists until restored. False when it is gone or already trashed."""
    with _connect() as c:
        return c.execute("update alerts set trashed_at = ? where id = ? and trashed_at is null", (now_iso(), alert_id)).rowcount > 0


def restore(alert_id: str) -> bool:
    with _connect() as c:
        return c.execute("update alerts set trashed_at = null, last_scheduled_at = ? where id = ? and trashed_at is not null", (now_iso(), alert_id)).rowcount > 0


def delete(alert_id: str) -> bool:
    """Permanent delete, trashed or not. Its access list goes with it, so a later alert never inherits it."""
    from app.stores import ml  # local: the access lists live in the ML store
    with _connect() as c:
        gone = c.execute("delete from alerts where id = ?", (alert_id,)).rowcount > 0
    ml.delete_acl("alert", alert_id)
    return gone


def record_evaluation(alert_id: str, *, evaluated_at: str, state: str, value: str | None, error: str | None, duration_ms: int, trigger: str,
                      decide: Callable[[dict[str, Any], str], bool] | None = None, pending: dict[str, Any] | None = None, threshold: str | None = None) -> dict[str, Any] | None:
    """Append an evaluation and update the alert's current state. Returns {"id", "notify", "previous"} (None when the alert is gone).

    A scheduled evaluation (`decide` given) also asks `decide(alert row as it was, new state)` whether the subscribers are told, inside the same write transaction that stores
    the evaluation and moves `scheduled_state`/`last_notified_at`. Two evaluations of one alert (a second scheduler tick, a run racing the schedule) therefore never both read the
    same previous state and both send. A manual run records the evaluation and the displayed state but never moves the point the schedule compares with, so Run now cannot
    swallow the notification of the next scheduled run. `previous` is the state of the last scheduled evaluation.

    An evaluation that is to notify is stored as pending, with `pending` (what the message needs later: the previous state and the result rows it shows), until `record_evaluation_delivery` says the sending is over: a server that stops
    in between does not lose the one notification of a change (`pending_notifications` hands it out again at the next start)."""
    with _connect() as c:
        c.execute("begin immediate")
        row = c.execute("select * from alerts where id = ?", (alert_id,)).fetchone()
        if row is None:
            return None
        notify = decide is not None and decide(_row(row), state)
        cur = c.execute(
            "insert into evaluations (alert_id, evaluated_at, state, value, error, duration_ms, trigger, notify_pending, pending_data, threshold) "
            "values (?,?,?,?,?,?,?,?,?,?)", (alert_id, evaluated_at, state, value, error, duration_ms, trigger, int(notify),
                                             json.dumps({**(pending or {}), "previous": row["scheduled_state"]}, default=str) if notify else None, threshold))
        c.execute("update alerts set state = ?, last_value = ?, last_error = ?, last_evaluated_at = ?, last_threshold = ? where id = ?",
                  (state, value, error, evaluated_at, threshold, alert_id))
        if decide is not None:
            c.execute("update alerts set scheduled_state = ?, last_notified_at = coalesce(?, last_notified_at) where id = ?",
                      (state, evaluated_at if notify else None, alert_id))
        c.execute(
            "delete from evaluations where alert_id = ? and id not in "
            "(select id from evaluations where alert_id = ? order by id desc limit ?)",
            (alert_id, alert_id, MAX_EVALUATIONS_PER_ALERT))
    return {"id": cur.lastrowid, "notify": notify, "previous": row["scheduled_state"]}


def pending_notifications(older_than: str) -> list[dict[str, Any]]:
    """Evaluations whose notification was decided before `older_than` (an ISO time) and never reported as sent: the server stopped while sending."""
    with _connect() as c:
        rows = c.execute("select * from evaluations where notify_pending = 1 and evaluated_at < ? order by id", (older_than,)).fetchall()
    return [{**dict(r), "pending_data": json.loads(r["pending_data"]) if r["pending_data"] else None} for r in rows]


def record_evaluation_delivery(evaluation_id: int, notified: list[str], failed: list[str]) -> None:
    with _connect() as c:
        c.execute("update evaluations set notified = ?, failed = ?, notify_pending = 0, pending_data = null where id = ?",
                  (json.dumps(notified), json.dumps(failed), evaluation_id))


def evaluations(alert_id: str, limit: int, *, state: list[str] | None = None, since: str | None = None,
                until: str | None = None, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    where, args = ["alert_id = ?"], [alert_id]
    if state:
        where.append(f"state in ({','.join('?' * len(state))})")
        args += state
    if since:
        where.append("evaluated_at >= ?")
        args.append(since)
    if until:
        where.append("evaluated_at <= ?")
        args.append(until)
    if after and after[0]:  # keyset resume clause of a paged call: (id) < (?)
        where.append(after[0])
        args += after[1]
    with _connect() as c:
        rows = c.execute("select id, alert_id, evaluated_at, state, value, threshold, error, duration_ms, trigger, notified, failed, notify_pending from evaluations where "
                         + " and ".join(where) + " order by id desc limit ?", [*args, limit]).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["notified"] = json.loads(d["notified"])
        d["failed"] = json.loads(d["failed"])
        d["sending"] = bool(d.pop("notify_pending"))
        out.append(d)
    return out


def last_triggered_at(alert_id: str) -> str | None:
    """When the alert last evaluated to TRIGGERED (within the history that is kept), or None."""
    with _connect() as c:
        r = c.execute("select max(evaluated_at) from evaluations where alert_id = ? and state = 'TRIGGERED'", (alert_id,)).fetchone()
    return r[0] if r else None


# ---------------------------------------------------------------- notification destinations

_DEST_PUBLIC = "id, alert_id, label, created_at, last_status, last_attempt_at, last_error"


def _seal(url: str) -> str:
    return SEALED + vault.encrypt({"url": url})


def _unseal(stored: str) -> str:
    return vault.decrypt(stored.removeprefix(SEALED))["url"] if stored.startswith(SEALED) else stored


def add_destination(alert_id: str, label: str, url: str) -> str:
    did = uuid.uuid4().hex[:12]
    with _connect() as c:
        c.execute("insert into destinations (id, alert_id, label, url, created_at) values (?,?,?,?,?)",
                  (did, alert_id, label, _seal(url), now_iso()))
    return did


def destinations(alert_id: str, *, with_url: bool = False) -> list[dict[str, Any]]:
    cols = f"{_DEST_PUBLIC}, url" if with_url else _DEST_PUBLIC
    with _connect() as c:
        rows = c.execute(f"select {cols} from destinations where alert_id = ? order by created_at, id", (alert_id,)).fetchall()
    return [{**dict(r), "url": _unseal(r["url"])} if with_url else dict(r) for r in rows]


def get_destination(alert_id: str, destination_id: str) -> dict[str, Any] | None:
    """One destination with its clear URL; only for sending and masking, never for a response."""
    with _connect() as c:
        r = c.execute("select * from destinations where id = ? and alert_id = ?", (destination_id, alert_id)).fetchone()
    return {**dict(r), "url": _unseal(r["url"])} if r else None


def delete_destination(alert_id: str, destination_id: str) -> bool:
    with _connect() as c:
        return c.execute("delete from destinations where id = ? and alert_id = ?", (destination_id, alert_id)).rowcount > 0


def record_delivery(destination_id: str, ok: bool, error: str | None) -> None:
    with _connect() as c:
        c.execute("update destinations set last_status = ?, last_attempt_at = ?, last_error = ? where id = ?",
                  ("SENT" if ok else "FAILED", now_iso(), error, destination_id))


# ---------------------------------------------------------------- workspace destinations linked to an alert

def linked_destination_ids(alert_id: str) -> list[str]:
    with _connect() as c:
        return [r[0] for r in c.execute("select destination_id from workspace_links where alert_id = ? order by rowid", (alert_id,))]


def set_linked_destinations(alert_id: str, destination_ids: list[str]) -> None:
    with _connect() as c:
        c.execute("delete from workspace_links where alert_id = ?", (alert_id,))
        c.executemany("insert or ignore into workspace_links (alert_id, destination_id) values (?,?)",
                      [(alert_id, d) for d in destination_ids])
