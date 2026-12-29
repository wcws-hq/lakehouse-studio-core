# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Alerts: the worker thread that turns marked issues and error rates into notifications, and runs retention.

The writer only marks an issue (`alert_kind`: new, regressed, sidecar_crash, streak); this worker, which lives in the environment's API process where the
notification stores and the mail server are, decides whether to send. A `notify.emit` goes to everyone who holds `diagnostics.manage` plus the recipients named in
the settings, on the channels each person chose (bell, toast, e-mail, Apprise destinations) and to outbound webhooks subscribed to the event. Cooldown: the same
alert key (kind and issue) is sent at most once per `cooldown_minutes`. Digest: with `digest_minutes` above zero alerts are collected and sent as one message.
"""
import json
import logging
import threading
import time
from contextlib import closing
from typing import Any

from app import workers
from app.diagnostics import db
from app.diagnostics import settings as cfg
from app.diagnostics import store
from app.diagnostics.store import now_ms

log = logging.getLogger(__name__)
THREAD_NAME = "ops-diagnostics"
TICK_SECONDS = 10.0
RETENTION_EVERY_MS = 3_600_000
_thread: threading.Thread | None = None
_lock = threading.Lock()
_last_retention = 0
EVENTS = {"new": "diagnostics.issue.new", "regressed": "diagnostics.issue.regressed", "sidecar_crash": "diagnostics.sidecar_crash", "streak": "diagnostics.background_streak"}


def recipients() -> list[dict[str, Any]]:
    """Active people who should receive diagnostics alerts: holders of `diagnostics.manage`, plus the usernames listed in the settings."""
    from app.auth import rbac
    from app.stores import settings as identity

    out: dict[str, dict[str, Any]] = {}
    for pid in rbac.holders("diagnostics.manage", kinds=("user",)):
        try:
            out[pid] = identity.get_principal(pid, "user")
        except identity.NotFound:
            continue
    for name in cfg.get().alerts.recipients:
        p = identity.principal_by_username(name)
        if p and p["kind"] == "user":
            out[p["id"]] = p
    return list(out.values())


def _emit(event: str, title: str, body: str, url: str, kind: str) -> None:
    from app.notify import emit

    emit(event, {"title": title, "body": body, "url": url, "kind": kind})


def _cooldown_ok(c: Any, key: str, now: int, minutes: int) -> bool:
    row = c.execute("select last_at from alert_state where key=?", (key,)).fetchone()
    if row and now - row["last_at"] < minutes * 60_000:
        return False
    c.execute("insert into alert_state (key, last_at, n) values (?,?,1) on conflict(key) do update set last_at=excluded.last_at, n=n+1", (key, now))
    return True


def _send(c: Any, event: str, title: str, body: str, url: str, kind: str, now: int) -> None:
    digest = cfg.get().alerts.digest_minutes
    if digest > 0:
        c.execute("insert into digest (ts, event, title, body, url) values (?,?,?,?,?)", (now, event, title, body, url))
    else:
        _emit(event, title, body, url, kind)


def _issue_alert(c: Any, row: Any, now: int) -> None:
    a = cfg.get().alerts
    kind = row["alert_kind"]
    info = json.loads(row["alert_info"] or "{}")
    c.execute("update issues set alert_kind=null, alert_info=null where id=? and alert_kind=?", (row["id"], kind))
    enabled = {"new": a.new_issue, "regressed": a.regression, "sidecar_crash": a.sidecar_crash, "streak": a.background_streak.enabled}.get(kind, False)
    if not enabled or row["status"] == "ignored" or not _cooldown_ok(c, f"{kind}:{row['id']}", now, a.cooldown_minutes):
        return
    url = f"/ops/diagnostics/issues/{row['id']}"
    tail = f"LH-{row['id']}: {row['title']}. Seen {row['count']} time(s) by {row['users']} user(s)."
    if kind == "new":
        _send(c, EVENTS[kind], f"New error: {row['title'][:80]}", f"{tail} Where: {row['culprit']}.", url, "failure", now)
    elif kind == "regressed":
        _send(c, EVENTS[kind], f"Error came back: {row['title'][:80]}", f"{tail} It was resolved earlier and has happened again.", url, "failure", now)
    elif kind == "sidecar_crash":
        _send(c, EVENTS[kind], f"Managed service failed: {info.get('source', row['source']).removeprefix('sidecar:')}", f"{tail}", url, "failure", now)
    elif kind == "streak":
        _send(c, EVENTS[kind], f"Background failures in a row: {info.get('source', row['source'])}", f"{info.get('count', '?')} failures in a row for {info.get('group', 'one item')}. {tail}", url,
              "failure", now)
    c.execute("insert into history (issue_id, ts, actor, event, from_v, to_v) values (?,?,?,?,?,?)", (row["id"], now, "system", "alert", None, kind))


def _spike(c: Any, now: int) -> None:
    a = cfg.get().alerts
    if not a.error_spike.enabled:
        return
    window = a.error_spike.window_minutes
    total = c.execute("select coalesce(sum(n),0) n from event_minute where minute > ?", (now // 60000 - window,)).fetchone()["n"]
    rate = total / window
    if rate >= a.error_spike.per_minute and _cooldown_ok(c, "spike", now, a.cooldown_minutes):
        _send(c, "diagnostics.error_spike", "Error rate spike", f"{total} errors in the last {window} minutes ({rate:.1f} per minute, limit {a.error_spike.per_minute}).",
              "/ops/diagnostics", "failure", now)


def _flush_digest(c: Any, now: int) -> None:
    minutes = cfg.get().alerts.digest_minutes
    if minutes <= 0:
        return
    oldest = c.execute("select min(ts) t from digest").fetchone()["t"]
    if oldest is None or now - oldest < minutes * 60_000:
        return
    rows = c.execute("select * from digest order by id limit 50").fetchall()
    total = c.execute("select count(*) n from digest").fetchone()["n"]
    lines = [f"- {r['title']}" for r in rows]
    if total > len(rows):
        lines.append(f"- and {total - len(rows)} more")
    c.execute("delete from digest")
    _emit("diagnostics.digest", f"Diagnostics digest: {total} alert(s)", "\n".join(lines), "/ops/diagnostics", "warning")


def tick() -> None:
    global _last_retention
    now = now_ms()
    with closing(db.connect()) as c:
        c.execute("begin immediate")
        try:
            for row in c.execute("select * from issues where alert_kind is not null limit 100").fetchall():
                _issue_alert(c, row, now)
            _spike(c, now)
            _flush_digest(c, now)
            c.execute("commit")
        except BaseException:
            c.execute("rollback")
            raise
    if now - _last_retention >= RETENTION_EVERY_MS:
        _last_retention = now
        from app.diagnostics import retention

        result = retention.purge()
        deleted = sum(result["deleted"].values()) + result["evicted"]
        if deleted:
            audit_purge("system", result)


def audit_purge(actor: str, result: dict[str, Any], actor_id: str | None = None) -> None:
    from app.stores import settings as identity

    identity.record_audit(actor, "diagnostics.purge", "diagnostics", details={"deleted": result["deleted"], "evicted": result["evicted"], "db_bytes": result["db_bytes"]}, actor_id=actor_id)


def send_test(principal: dict[str, Any]) -> bool:
    from app.notify import service

    results = service.deliver(principal, "diagnostics.issue.new", "Test alert from Diagnostics", "This is a test. Alerts for new and returning errors reach you like this.", "/ops/diagnostics",
                              "warning", None)
    return any(r["ok"] for r in results)


def _loop() -> None:
    store.load_cache()
    while True:
        time.sleep(TICK_SECONDS)
        try:
            if cfg.stale():
                store.load_cache()
            tick()
        except Exception:  # noqa: BLE001 - the worker must outlive any single failure
            log.exception("diagnostics worker failed")


def start() -> None:
    """Start the alert and retention thread (idempotent). Called from the lifespan hook."""
    global _thread
    store.load_cache()
    if not workers.is_primary():
        return
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        _thread = threading.Thread(target=_loop, name=THREAD_NAME, daemon=True)
        _thread.start()
