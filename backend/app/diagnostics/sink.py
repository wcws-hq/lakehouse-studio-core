# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The write path: bounded in-memory queues drained by one writer thread into batched SQLite transactions.

Callers (the request middleware, `capture`, the client-event endpoint) only append a small dictionary to a deque under a lock: no database work, no I/O,
so the cost per request is a few microseconds. When a queue is full the OLDEST entry is dropped and counted (`dropped`), never the caller blocked. The
writer wakes every `FLUSH_SECONDS` (or when a batch is large), writes everything pending in one `begin immediate` transaction with a savepoint per
record (one bad record cannot lose its batch), keeps the hourly roll-ups the charts read, groups error occurrences into issues and marks issues that need an
alert (`alert_kind`); the alert worker in `alerts.py` sends them. A `Sink` exists per database file: one for this environment, and in the control-plane
proxy one per environment it writes to.
"""
import json
import logging
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from app.diagnostics import db
from app.diagnostics import settings as cfg

log = logging.getLogger(__name__)

ERRORS_CAP = 5000
ACTIVITY_CAP = 50000
UX_CAP = 20000
FLUSH_SECONDS = 0.25
BATCH_MAX = 500  # records per transaction: building the rows holds the interpreter lock, so batches stay small enough not to delay a request thread
HOUR_MS = 3_600_000
DAY_MS = 86_400_000
RING = 25  # occurrences kept per issue besides the first
STREAK_MAX_KEYS = 2000
SEEN_EVENTS_KEEP_MS = DAY_MS


def _bucket(ms: float) -> int:
    for i, bound in enumerate(db.BUCKET_BOUNDS_MS):
        if ms < bound:
            return i
    return len(db.BUCKET_BOUNDS_MS)


class Sink:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._errors: deque[dict[str, Any]] = deque()
        self._activity: deque[dict[str, Any]] = deque()
        self._ux: deque[dict[str, Any]] = deque()
        self._wake = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._thread: threading.Thread | None = None
        self._stop = False
        self.dropped = {"errors": 0, "activity": 0, "ux": 0}
        self.written = {"errors": 0, "activity": 0, "ux": 0}
        self.write_errors = 0
        self.last_error: str | None = None
        self._streaks: dict[tuple[str, str], int] = {}
        self._conn: Any = None

    # ------------------------------------------------------------ producers (hot path)

    def _push(self, queue: "deque[dict[str, Any]]", cap: int, name: str, rec: dict[str, Any]) -> None:
        with self._lock:
            if len(queue) >= cap:
                queue.popleft()
                self.dropped[name] += 1
            queue.append(rec)
            self._idle.clear()
        if len(queue) >= BATCH_MAX:
            self._wake.set()
        t = self._thread
        if t is None or not t.is_alive():
            self.ensure_running()

    def occurrence(self, rec: dict[str, Any]) -> None:
        self._push(self._errors, ERRORS_CAP, "errors", rec)

    def activity(self, rec: dict[str, Any]) -> None:
        self._push(self._activity, ACTIVITY_CAP, "activity", rec)

    def ux(self, rec: dict[str, Any]) -> None:
        self._push(self._ux, UX_CAP, "ux", rec)

    def succeeded(self, source: str, group: str) -> None:
        with self._lock:
            self._streaks.pop((source, group), None)

    def succeeded_later(self, source: str, group: str) -> None:
        """A background unit finished well: its streak ends once the failures queued before this call have been counted."""
        if (source, group) in self._streaks or self._errors:
            self._push(self._errors, ERRORS_CAP, "errors", {"_succeeded": (source, group)})

    def streak(self, source: str, group: str) -> int:
        with self._lock:
            if len(self._streaks) >= STREAK_MAX_KEYS and (source, group) not in self._streaks:
                self._streaks.pop(next(iter(self._streaks)))
            n = self._streaks.get((source, group), 0) + 1
            self._streaks[(source, group)] = n
            return n

    def depth(self) -> int:
        return len(self._errors) + len(self._activity) + len(self._ux)

    # ------------------------------------------------------------ lifecycle

    def ensure_running(self) -> None:
        t = self._thread
        if t is not None and t.is_alive():
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop = False
            self._thread = threading.Thread(target=self._loop, name="diagnostics-writer", daemon=True)
            self._thread.start()

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def drain(self, timeout: float = 10.0) -> bool:
        """Wait until everything queued so far is written (tests, scripts, shutdown). True when the queues emptied in time."""
        self.ensure_running()
        self._wake.set()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._idle.wait(0.05) and self.depth() == 0:
                return True
            self._wake.set()
        return False

    def stop(self) -> None:
        self._stop = True
        self._wake.set()

    # ------------------------------------------------------------ writer

    def _loop(self) -> None:
        last_cfg = 0.0
        while not self._stop:
            self._wake.wait(FLUSH_SECONDS)
            self._wake.clear()
            try:
                if time.monotonic() - last_cfg > cfg.CACHE_SECONDS:
                    last_cfg = time.monotonic()
                    self._load_settings()
                self._flush()
            except Exception as e:  # noqa: BLE001 - the writer must outlive any single failure
                self.write_errors += 1
                self.last_error = f"{type(e).__name__}: {e}"[:300]
                log.exception("diagnostics writer failed")
                self._close()
                time.sleep(1.0)

    def _connection(self) -> Any:
        if self._conn is None:
            self._conn = db.connect(self.path)
        return self._conn

    def _close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._conn = None

    def _load_settings(self) -> None:
        from app.diagnostics import store

        c = self._connection()
        cfg.install(store.read_settings(c), int(db.kv_get(c, "settings_version", 0)))

    def _take(self, queue: "deque[dict[str, Any]]") -> list[dict[str, Any]]:
        with self._lock:
            n = min(len(queue), BATCH_MAX)
            return [queue.popleft() for _ in range(n)]

    def _flush(self) -> None:
        errors, activity, ux = self._take(self._errors), self._take(self._activity), self._take(self._ux)
        if not (errors or activity or ux):
            if self.depth() == 0:
                self._idle.set()
            return
        try:
            self._write(errors, activity, ux)
        except Exception:
            self._close()  # a broken connection is replaced on the next flush
            raise
        finally:
            with self._lock:
                if not (self._errors or self._activity or self._ux):
                    self._idle.set()
        if self.depth() >= BATCH_MAX:
            time.sleep(0.005)  # a backlog is drained in short bursts, leaving the interpreter to request threads in between
            self._wake.set()

    def _write(self, errors: list[dict[str, Any]], activity: list[dict[str, Any]], ux: list[dict[str, Any]]) -> None:
        c = self._connection()
        db.ip_key(self.path)  # created before the write transaction opens: it needs its own connection and the writer holds the write lock from here on
        c.execute("begin immediate")
        ok = {"errors": 0, "activity": 0, "ux": 0}
        try:
            for rec in errors:
                if self._guarded(c, self._ingest_occurrence, rec):
                    ok["errors"] += 1
            roll: dict[tuple[int, str, str, int], list[float]] = {}
            rows = []
            for a in activity:
                rows.append((a["ts"], a.get("kind", "request"), a.get("user_id"), a.get("username"), a.get("method"), a.get("route"), a.get("status"), a.get("latency_ms"),
                             a.get("trace_id"), a.get("request_id"), a.get("size"), a.get("ip_hash") or db.hash_ip(a.get("ip"), self.path),
                             a.get("ip") if a.get("raw_ip") else None, a.get("environment"), a.get("token_id"),
                             a.get("scope_denied"), a.get("session_id")))
                if a.get("kind", "request") == "request" and a.get("status") is not None:
                    k = (a["ts"] // HOUR_MS * HOUR_MS, a.get("method") or "", a.get("route") or "", int(a["status"]) // 100)
                    agg = roll.setdefault(k, [0, 0.0, 0.0] + [0] * 9)
                    ms = float(a.get("latency_ms") or 0.0)
                    agg[0] += 1
                    agg[1] += ms
                    agg[2] = max(agg[2], ms)
                    agg[3 + _bucket(ms)] += 1
            if rows:
                c.executemany("insert into activity (ts,kind,user_id,username,method,route,status,latency_ms,trace_id,request_id,size,ip_hash,ip_raw,environment,token_id,scope_denied,session_id)"
                              " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                ok["activity"] = len(rows)
            for (hour, method, route, cls), agg in roll.items():
                c.execute("insert into rollup (hour,method,route,status_class,n,sum_ms,max_ms,b0,b1,b2,b3,b4,b5,b6,b7,b8) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                          " on conflict(hour,method,route,status_class) do update set n=n+excluded.n, sum_ms=sum_ms+excluded.sum_ms, max_ms=max(max_ms,excluded.max_ms),"
                          " b0=b0+excluded.b0,b1=b1+excluded.b1,b2=b2+excluded.b2,b3=b3+excluded.b3,b4=b4+excluded.b4,b5=b5+excluded.b5,b6=b6+excluded.b6,"
                          " b7=b7+excluded.b7,b8=b8+excluded.b8", (hour, method, route, cls, int(agg[0]), agg[1], agg[2], *[int(x) for x in agg[3:]]))
            if ux:
                c.executemany("insert into ux_trail (ts,user_id,username,session_id,route,label,trace_id) values (?,?,?,?,?,?,?)",
                              [(u["ts"], u["user_id"], u.get("username"), u.get("session_id"), u.get("route"), u.get("label"), u.get("trace_id")) for u in ux])
                ok["ux"] = len(ux)
            c.execute("commit")
        except BaseException:
            try:
                c.execute("rollback")
            except Exception:  # noqa: BLE001
                pass
            raise
        for k, v in ok.items():
            self.written[k] += v
        forward = [r for r in errors if r.get("_forward")]
        if forward:
            from app.diagnostics import forward as fwd

            for r in forward:
                fwd.enqueue(self.path, r)

    def _guarded(self, c: Any, fn: Any, rec: dict[str, Any]) -> bool:
        c.execute("savepoint rec")
        try:
            fn(c, rec)
            c.execute("release rec")
            return True
        except Exception as e:  # noqa: BLE001 - one malformed record must not cost the batch
            c.execute("rollback to rec")
            c.execute("release rec")
            self.write_errors += 1
            self.last_error = f"{type(e).__name__}: {e}"[:300]
            log.warning("diagnostics record skipped: %s", self.last_error)
            return False

    # ------------------------------------------------------------ one occurrence into its issue

    def _ingest_occurrence(self, c: Any, rec: dict[str, Any]) -> None:
        if rec.get("_succeeded"):
            self.succeeded(*rec["_succeeded"])  # applied in queue order, so it cannot overtake failures recorded before it
            return
        now = int(rec["ts"])
        if rec.get("event_id") and c.execute("insert or ignore into seen_events (event_id, ts) values (?,?)", (rec["event_id"], now)).rowcount == 0:
            return  # the browser sent this event before (a retry after a lost response)
        release, env, uid = rec.get("release"), rec.get("environment"), rec.get("user_id")
        if release:
            c.execute("insert or ignore into releases (release, first_seen) values (?,?)", (release, now))
        settings = cfg.get()
        level = rec.get("level") or "error"
        alert_kind: str | None = None
        alert_info: dict[str, Any] | None = None
        row = c.execute("select * from issues where fingerprint=?", (rec["fingerprint"],)).fetchone()
        if row is None:
            cur = c.execute("insert into issues (fingerprint,type,source,title,culprit,level,status,first_seen,last_seen,count,users,environments,releases,first_release,last_release)"
                            " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (rec["fingerprint"], rec["type"], rec["source"], rec["title"], rec["culprit"], level, "new", now, now, 0, 0,
                             json.dumps([env] if env else []), json.dumps([release] if release else []), release, release))
            issue_id, status, is_first, resolved_at, resolved_release = cur.lastrowid, "new", 1, None, None
            envs: list[str] = [env] if env else []
            rels: list[str] = [release] if release else []
            regressions = 0
            if level == "error":
                alert_kind = "new"
        else:
            issue_id, status, is_first = row["id"], row["status"], 0
            resolved_at, resolved_release, regressions = row["resolved_at"], row["resolved_release"], row["regressions"]
            envs, rels = json.loads(row["environments"]), json.loads(row["releases"])
            if env and env not in envs:
                envs = (envs + [env])[-20:]
            if release and release not in rels:
                rels = (rels + [release])[-20:]
            if status == "resolved" and now > (resolved_at or 0) and self._newer_or_same(c, release, resolved_release):
                status, regressions = "regressed", regressions + 1
                alert_kind = "regressed"
            elif status == "new" and now - row["first_seen"] >= DAY_MS:
                status = "ongoing"
        new_user = False
        if uid:
            seen = c.execute("select 1 from issue_users where issue_id=? and user_id=?", (issue_id, uid)).fetchone()
            new_user = seen is None
            c.execute("insert into issue_users (issue_id,user_id,username,first_seen,last_seen,n) values (?,?,?,?,?,?)"
                      " on conflict(issue_id,user_id) do update set n=n+excluded.n, last_seen=max(last_seen,excluded.last_seen), username=coalesce(excluded.username, username)",
                      (issue_id, uid, rec.get("username"), now, now, int(rec.get("repeat") or 1)))
        if level == "error" and alert_kind != "regressed":
            if rec["source"].startswith("sidecar:"):
                alert_kind, alert_info = "sidecar_crash", {"source": rec["source"]}
            elif rec.get("group") and rec["type"] == "background":
                n = self.streak(rec["source"], rec["group"])
                every = settings.alerts.background_streak.count
                if settings.alerts.background_streak.enabled and n >= every and n % every == 0:
                    alert_kind, alert_info = "streak", {"source": rec["source"], "group": rec["group"], "count": n}
        if status in ("ignored",) or (row is not None and row["status"] == "ignored"):
            alert_kind, alert_info = None, None
        repeat = int(rec.get("repeat") or 1)
        c.execute("update issues set status=?, last_seen=max(last_seen,?), count=count+?, users=users+?, environments=?, releases=?, last_release=coalesce(?,last_release),"
                  " level=case when ?='error' then 'error' else level end, regressions=?, alert_kind=coalesce(?,alert_kind), alert_info=coalesce(?,alert_info) where id=?",
                  (status, now, repeat, 1 if new_user else 0, json.dumps(envs), json.dumps(rels), release, level, regressions, alert_kind,
                   json.dumps(alert_info) if alert_info else None, issue_id))
        c.execute("insert into occurrences (issue_id,ts,is_first,trace_id,request_id,user_id,username,role,environment,release,route,method,status,duration_ms,session_id,message,"
                  "stack,breadcrumbs,request,client,context,type_detail,ip_hash) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (issue_id, now, is_first, rec.get("trace_id"), rec.get("request_id"), uid, rec.get("username"), rec.get("role"), env, release, rec.get("route"), rec.get("method"),
                   rec.get("status"), rec.get("duration_ms"), rec.get("session_id"), rec.get("message"), json.dumps(rec.get("stack") or []),
                   json.dumps(rec.get("breadcrumbs") or []), json.dumps(rec.get("request") or {}), json.dumps(rec["client"]) if rec.get("client") else None,
                   json.dumps(rec.get("context") or {}), rec.get("type_detail"), rec.get("ip_hash")))
        c.execute("delete from occurrences where issue_id=? and is_first=0 and id <= coalesce((select id from occurrences where issue_id=? and is_first=0 order by id desc limit 1 offset ?), 0)",
                  (issue_id, issue_id, RING))
        hour = now // HOUR_MS * HOUR_MS
        c.execute("insert into issue_hourly (issue_id,hour,n) values (?,?,?) on conflict(issue_id,hour) do update set n=n+excluded.n", (issue_id, hour, repeat))
        c.execute("insert into event_hourly (hour,type,n) values (?,?,?) on conflict(hour,type) do update set n=n+excluded.n", (hour, rec["type"], repeat))
        if level == "error":
            c.execute("insert into event_minute (minute,n) values (?,?) on conflict(minute) do update set n=n+excluded.n", (now // 60000, repeat))

    @staticmethod
    def _newer_or_same(c: Any, release: str | None, resolved_release: str | None) -> bool:
        """An event of an older release than the one the issue was resolved in (a stale browser tab) does not reopen it."""
        if not release or not resolved_release or release == resolved_release:
            return True
        a = c.execute("select first_seen from releases where release=?", (release,)).fetchone()
        b = c.execute("select first_seen from releases where release=?", (resolved_release,)).fetchone()
        return a is None or b is None or a["first_seen"] >= b["first_seen"]


_sinks: dict[str, Sink] = {}
_sinks_lock = threading.Lock()


def sink(path: Path | None = None) -> Sink:
    """The process's sink for a diagnostics database (this environment's by default)."""
    p = path or db.default_path()
    key = str(p)
    s = _sinks.get(key)
    if s is None:
        with _sinks_lock:
            s = _sinks.get(key)
            if s is None:
                s = _sinks[key] = Sink(p)
    return s


def all_sinks() -> list[Sink]:
    return list(_sinks.values())
