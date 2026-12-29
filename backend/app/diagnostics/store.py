# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reads and changes of the diagnostics store: settings, issues, activity, users, reports, export and erasure.

Everything the API shows is computed here from the tables of app/diagnostics/db.py. Callers (routers) own authorization; nothing here trusts a caller-supplied
sort column or filter: sort keys are looked up in a table, filters are bound parameters, LIKE patterns are escaped.
"""
import json
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.diagnostics import db
from app.diagnostics import settings as cfg
from app.stores import settings as identity

HOUR_MS = 3_600_000
DAY_MS = 86_400_000
RANGES = {"24h": DAY_MS, "7d": 7 * DAY_MS, "30d": 30 * DAY_MS}
ISSUE_SORTS = {"last_seen": "last_seen", "first_seen": "first_seen", "count": "count", "users": "users"}
STATUSES = ("new", "ongoing", "resolved", "ignored", "regressed")
SET_STATUSES = ("resolved", "ignored", "ongoing", "new")
TYPES = ("client", "server", "background")
EXPORT_MAX_ROWS = 50000


class NotFound(LookupError):
    pass


class Invalid(ValueError):
    pass


def now_ms() -> int:
    return int(time.time() * 1000)


def iso(ms: int | float | None) -> str | None:
    return None if ms is None else datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="milliseconds")


def parse_time(value: str | None, name: str) -> int | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as e:
        raise Invalid(f"{name} must be an ISO date or time") from e
    return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp() * 1000)


def like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def open_ro() -> sqlite3.Connection:
    return db.connect(readonly=True)


def open_rw() -> sqlite3.Connection:
    return db.connect()


class _Tx:
    """`with _Tx() as c:` a write transaction (begin immediate, commit, rollback on error, close)."""

    def __enter__(self) -> sqlite3.Connection:
        self.c = db.connect()
        self.c.execute("begin immediate")
        return self.c

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            self.c.execute("rollback" if exc_type else "commit")
        finally:
            self.c.close()


# ---------------------------------------------------------------------------------------------------------------------------- settings

def _vault() -> Any:
    from app.git.vault import Vault

    return Vault("ops")


def read_settings(c: sqlite3.Connection) -> cfg.Settings:
    stored = db.kv_get(c, "settings", {}) or {}
    try:
        s = cfg.Settings(**stored)
    except Exception:  # noqa: BLE001 - a document written by another version falls back to defaults rather than stopping capture
        s = cfg.Settings()
    sealed = db.kv_get(c, "forwarder_dsn")
    hint = db.kv_get(c, "forwarder_dsn_hint")
    return s.model_copy(update={"forwarder": s.forwarder.model_copy(update={"dsn": None, "dsn_set": bool(sealed), "dsn_hint": hint})})


def read_ux(c: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    return db.kv_get(c, "ux_trail", {}) or {}


def settings_document(extra: bool = True) -> dict[str, Any]:
    with closing(open_ro()) as c:
        s = read_settings(c)
        ux = read_ux(c)
        doc = s.model_dump()
        doc["forwarder"].pop("dsn", None)
        doc["ux_trail"] = {"users": [{"user_id": uid, "username": v.get("username"), "until": iso(v["until"])} for uid, v in ux.items() if v["until"] > now_ms()]}
        if extra:
            doc["stats"] = stats(c)
    return doc


def update_settings(patch: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Merge `patch` into the stored document and validate the result; returns (new document, dotted names of the keys that changed). Raises pydantic's
    ValidationError for the router to turn into a 422. The forwarder DSN (`forwarder.dsn`) is sealed on its own and never part of the stored document."""
    patch = {k: v for k, v in patch.items() if k not in cfg.READ_ONLY}
    dsn = None
    fwd = patch.get("forwarder")
    if isinstance(fwd, dict):
        dsn = fwd.get("dsn")
        fwd = {k: v for k, v in fwd.items() if k not in ("dsn", "dsn_set", "dsn_hint")}
        patch = {**patch, "forwarder": fwd}
    with _Tx() as c:
        before = read_settings(c)
        base = before.model_dump()
        base["forwarder"] = {k: v for k, v in base["forwarder"].items() if k not in ("dsn", "dsn_set", "dsn_hint")}
        merged = cfg.deep_merge(base, patch)
        valid = cfg.Settings(**merged).model_dump()  # raises ValidationError, which the router answers as 422, before anything is written
        valid["forwarder"] = {k: v for k, v in valid["forwarder"].items() if k not in ("dsn", "dsn_set", "dsn_hint")}
        changed = _diff("", base, valid)
        db.kv_set(c, "settings", valid, now_ms())
        if dsn is not None:
            if dsn:
                db.kv_set(c, "forwarder_dsn", _vault().encrypt({"dsn": dsn}), now_ms())
                db.kv_set(c, "forwarder_dsn_hint", dsn_hint(dsn), now_ms())
            else:
                c.execute("delete from kv where key in ('forwarder_dsn','forwarder_dsn_hint')")
            changed.append("forwarder.dsn")
        if changed:
            db.kv_set(c, "settings_version", int(db.kv_get(c, "settings_version", 0)) + 1, now_ms())

    _refresh_cache()
    return settings_document(), changed


def dsn_hint(dsn: str) -> str:
    from urllib.parse import urlsplit

    p = urlsplit(dsn)
    return f"{p.scheme}://***@{p.hostname}{(':' + str(p.port)) if p.port else ''}{p.path}"


def forwarder_dsn() -> str | None:
    with closing(open_ro()) as c:
        sealed = db.kv_get(c, "forwarder_dsn")
    return _vault().decrypt(sealed).get("dsn") if sealed else None


def _diff(prefix: str, a: dict[str, Any], b: dict[str, Any]) -> list[str]:
    out = []
    for k in sorted(set(a) | set(b)):
        va, vb = a.get(k), b.get(k)
        if isinstance(va, dict) and isinstance(vb, dict):
            out += _diff(f"{prefix}{k}.", va, vb)
        elif va != vb:
            out.append(f"{prefix}{k}")
    return out


def _refresh_cache() -> None:
    with closing(open_ro()) as c:
        cfg.install(read_settings(c), int(db.kv_get(c, "settings_version", 0)), {u: v["until"] for u, v in read_ux(c).items()})
    with _opt_lock:
        _opt_cache.clear()


def load_cache() -> None:
    _refresh_cache()


def set_ux_trail(user_id: str, username: str, days: int | None) -> dict[str, Any]:
    with _Tx() as c:
        ux = read_ux(c)
        if days is None:
            ux.pop(user_id, None)
        else:
            ux[user_id] = {"username": username, "until": now_ms() + days * DAY_MS}
        ux = {u: v for u, v in ux.items() if v["until"] > now_ms()}
        db.kv_set(c, "ux_trail", ux, now_ms())
        db.kv_set(c, "settings_version", int(db.kv_get(c, "settings_version", 0)) + 1, now_ms())
    _refresh_cache()
    return settings_document(extra=False)["ux_trail"]


# ---------------------------------------------------------------------------------------------------------------------------- user preferences

_opt_cache: dict[str, tuple[bool, float]] = {}
_opt_lock = threading.Lock()
OPT_TTL = 30.0


def opted_out(user_id: str) -> bool:
    now = time.monotonic()
    with _opt_lock:
        hit = _opt_cache.get(user_id)
        if hit and now - hit[1] < OPT_TTL:
            return hit[0]
    with closing(open_ro()) as c:
        row = c.execute("select opted_out from user_prefs where user_id=?", (user_id,)).fetchone()
    value = bool(row and row["opted_out"])
    with _opt_lock:
        if len(_opt_cache) > 5000:
            _opt_cache.clear()
        _opt_cache[user_id] = (value, now)
    return value


def set_opted_out(user_id: str, value: bool) -> bool:
    with _Tx() as c:
        c.execute("insert into user_prefs (user_id, opted_out, updated_at) values (?,?,?) on conflict(user_id) do update set opted_out=excluded.opted_out, updated_at=excluded.updated_at",
                  (user_id, int(value), now_ms()))
    with _opt_lock:
        _opt_cache.pop(user_id, None)
    return value


def client_config(user: dict[str, Any] | None) -> dict[str, Any]:
    s = cfg.get()
    out = user is not None and s.privacy.allow_user_opt_out and opted_out(user["id"])
    from app.diagnostics import failures, ingest

    return {"enabled": s.enabled and s.client.enabled and not out, "release": failures.release(), "config_version": cfg.version(),
            "capture": {k: v for k, v in s.client.model_dump().items() if k not in ("enabled", "anonymous")},
            "ux_trail": bool(user and cfg.ux_active(user["id"])), "opt_out_allowed": s.privacy.allow_user_opt_out, "opted_out": bool(out),
            "limits": {"max_events_per_batch": ingest.MAX_EVENTS, "max_events_per_minute": ingest.EVENTS_PER_MINUTE, "batch_interval_ms": 5000, "max_batch_bytes": 60000},
            "notice": cfg.NOTICE}


# ---------------------------------------------------------------------------------------------------------------------------- issues

def _issue(r: sqlite3.Row, trend: list[int] | None = None) -> dict[str, Any]:
    return {"id": r["id"], "short_id": f"LH-{r['id']}", "fingerprint": r["fingerprint"], "type": r["type"], "source": r["source"], "title": r["title"], "culprit": r["culprit"],
            "level": r["level"], "status": r["status"], "first_seen": iso(r["first_seen"]), "last_seen": iso(r["last_seen"]), "count": r["count"], "users": r["users"],
            "environments": json.loads(r["environments"]), "releases": json.loads(r["releases"]), "first_release": r["first_release"], "last_release": r["last_release"],
            "assignee": r["assignee"], "fix_ref": r["fix_ref"], "resolved_at": iso(r["resolved_at"]), "resolved_release": r["resolved_release"], "regressions": r["regressions"],
            "comments": r["comments"], "trend": trend if trend is not None else [0] * 24}


def _trends(c: sqlite3.Connection, ids: list[int]) -> dict[int, list[int]]:
    if not ids:
        return {}
    end = now_ms() // HOUR_MS * HOUR_MS
    start = end - 23 * HOUR_MS
    out = {i: [0] * 24 for i in ids}
    for r in c.execute(f"select issue_id, hour, n from issue_hourly where hour >= ? and issue_id in ({','.join('?' * len(ids))})", [start, *ids]):
        out[r["issue_id"]][min(23, max(0, (r["hour"] - start) // HOUR_MS))] += r["n"]
    return out


def _csv(value: str | None, allowed: tuple[str, ...], name: str) -> list[str]:
    items = [v.strip() for v in (value or "").split(",") if v.strip()]
    for v in items:
        if v not in allowed:
            raise Invalid(f"{name} must be one of {', '.join(allowed)}")
    return items


def list_issues(*, status: str | None, type_: str | None, environment: str | None, release: str | None, user: str | None, route: str | None, q: str | None,
                since: str | None, until: str | None, sort: str, order: str, limit: int, offset: int, after: tuple[int, int] | None = None, keys: bool = False) -> dict[str, Any]:
    """`after` is the [sort value, id] of the last issue of the previous page (keyset paging); with `keys` the answer also carries `keys`, that pair for every item."""
    statuses, types = _csv(status, STATUSES, "status"), _csv(type_, TYPES, "type")
    if sort not in ISSUE_SORTS or order not in ("asc", "desc"):
        raise Invalid("sort must be last_seen, first_seen, count or users; order asc or desc")
    base: list[str] = []
    args: list[Any] = []
    if types:
        base.append(f"type in ({','.join('?' * len(types))})")
        args += types
    if environment:
        base.append("exists (select 1 from json_each(issues.environments) where value=?)")
        args.append(environment)
    if release:
        base.append("exists (select 1 from json_each(issues.releases) where value=?)")
        args.append(release)
    if user:
        base.append("exists (select 1 from issue_users u where u.issue_id=issues.id and (u.user_id=? or u.username=?))")
        args += [user, user]
    if route:
        base.append("culprit like ? escape '\\'")
        args.append(like(route))
    if q:
        base.append("(title like ? escape '\\' or culprit like ? escape '\\' or exists (select 1 from occurrences o where o.issue_id=issues.id and o.message like ? escape '\\'))")
        args += [like(q)] * 3
    s_ms, u_ms = parse_time(since, "since"), parse_time(until, "until")
    if s_ms is not None:
        base.append("last_seen >= ?")
        args.append(s_ms)
    if u_ms is not None:
        base.append("last_seen <= ?")
        args.append(u_ms)
    where = list(base)
    w_args = list(args)
    if statuses:
        where.append(f"status in ({','.join('?' * len(statuses))})")
        w_args += statuses
    clause = f"where {' and '.join(where)}" if where else ""
    base_clause = f"where {' and '.join(base)}" if base else ""
    with closing(open_ro()) as c:
        total = c.execute(f"select count(*) n from issues {clause}", w_args).fetchone()["n"]
        col = ISSUE_SORTS[sort]
        page_clause, page_args = clause, w_args
        if after is not None:
            resume = f"({col} {'>' if order == 'asc' else '<'} ? or ({col} = ? and id < ?))"
            page_clause, page_args = (f"{clause} and {resume}" if clause else f"where {resume}"), [*w_args, after[0], after[0], after[1]]
        rows = c.execute(f"select * from issues {page_clause} order by {col} {order}, id desc limit ? offset ?", [*page_args, limit, offset]).fetchall()
        counts = {s: 0 for s in STATUSES}
        for r in c.execute(f"select status, count(*) n from issues {base_clause} group by status", args):
            counts[r["status"]] = r["n"]
        trends = _trends(c, [r["id"] for r in rows])
    out = {"items": [_issue(r, trends.get(r["id"])) for r in rows], "total": total, "limit": limit, "offset": offset, "counts": counts}
    if keys:
        out["keys"] = [[r[col], r["id"]] for r in rows]
    return out


def _occ_summary(r: sqlite3.Row) -> dict[str, Any]:
    return {"id": r["id"], "ts": iso(r["ts"]), "trace_id": r["trace_id"], "request_id": r["request_id"], "user_id": r["user_id"], "username": r["username"], "role": r["role"],
            "environment": r["environment"], "release": r["release"], "route": r["route"], "method": r["method"], "status": r["status"], "duration_ms": r["duration_ms"],
            "session_id": r["session_id"], "message": r["message"], "is_first": bool(r["is_first"])}


def get_issue(issue_id: int) -> dict[str, Any]:
    with closing(open_ro()) as c:
        row = c.execute("select * from issues where id=?", (issue_id,)).fetchone()
        if row is None:
            raise NotFound("issue not found")
        trend = _trends(c, [issue_id]).get(issue_id)
        occ = c.execute("select * from occurrences where issue_id=? order by id desc limit 26", (issue_id,)).fetchall()
        first = c.execute("select * from occurrences where issue_id=? and is_first=1", (issue_id,)).fetchone()
        users = c.execute("select user_id, username, n, last_seen from issue_users where issue_id=? order by n desc, last_seen desc limit 50", (issue_id,)).fetchall()
        comments = c.execute("select id, ts, author, text from comments where issue_id=? order by id", (issue_id,)).fetchall()
        history = c.execute("select ts, actor, event, from_v, to_v from history where issue_id=? order by id", (issue_id,)).fetchall()
        traces = [r["trace_id"] for r in c.execute("select distinct trace_id from occurrences where issue_id=? and trace_id is not null order by id desc limit 25", (issue_id,))]
    audit = identity.audit_rows(trace_ids=traces, limit=30) if traces else []
    return {**_issue(row, trend), "first_occurrence": _occ_summary(first) if first else None, "occurrences": [_occ_summary(r) for r in occ],
            "affected_users": [{"user_id": u["user_id"], "username": u["username"], "count": u["n"], "last_seen": iso(u["last_seen"])} for u in users],
            "comments": [{"id": r["id"], "ts": iso(r["ts"]), "author": r["author"], "text": r["text"]} for r in comments],
            "history": [{"ts": iso(r["ts"]), "actor": r["actor"], "event": r["event"], "from": r["from_v"], "to": r["to_v"]} for r in history],
            "audit": [_audit(a) for a in audit], "trace_ids": traces}


def _audit(a: dict[str, Any]) -> dict[str, Any]:
    return {"id": a["id"], "ts": a["ts"], "actor": a["actor"], "action": a["action"], "target_type": a["target_type"], "target_id": a["target_id"],
            "target_name": a["target_name"], "outcome": a["outcome"], "trace_id": a["trace_id"]}


def get_occurrence(issue_id: int, occurrence_id: int) -> dict[str, Any]:
    with closing(open_ro()) as c:
        r = c.execute("select * from occurrences where id=? and issue_id=?", (occurrence_id, issue_id)).fetchone()
    if r is None:
        raise NotFound("occurrence not found")
    request = json.loads(r["request"] or "{}")
    ip = None
    if cfg.get().activity.store_raw_ip:
        ip = request.get("ip")
    return {**_occ_summary(r), "stack": json.loads(r["stack"] or "[]"), "breadcrumbs": json.loads(r["breadcrumbs"] or "[]"),
            "request": {"method": r["method"], "route": r["route"], "status": r["status"], "duration_ms": r["duration_ms"], "client_ip_hash": r["ip_hash"], "ip": ip,
                        "token_id": request.get("token_id")},
            "client": json.loads(r["client"]) if r["client"] else None, "context": json.loads(r["context"] or "{}"), "type_detail": r["type_detail"]}


def latest_occurrence_id(issue_id: int) -> int | None:
    with closing(open_ro()) as c:
        r = c.execute("select id from occurrences where issue_id=? order by id desc limit 1", (issue_id,)).fetchone()
    return r["id"] if r else None


def _record_history(c: sqlite3.Connection, issue_id: int, actor: str, event: str, old: Any, new: Any) -> None:
    c.execute("insert into history (issue_id, ts, actor, event, from_v, to_v) values (?,?,?,?,?,?)", (issue_id, now_ms(), actor, event, None if old is None else str(old),
                                                                                                    None if new is None else str(new)))


def update_issue(issue_id: int, actor: str, *, status: str | None = None, assignee: str | None = None, set_assignee: bool = False, fix_ref: str | None = None,
                 set_fix_ref: bool = False) -> dict[str, Any]:
    """Idempotent: asking for the state an issue is already in changes and records nothing."""
    if status is not None and status not in SET_STATUSES:
        raise Invalid("status must be resolved, ignored, ongoing or new")
    with _Tx() as c:
        r = c.execute("select * from issues where id=?", (issue_id,)).fetchone()
        if r is None:
            raise NotFound("issue not found")
        if status is not None and status != r["status"]:
            if status == "resolved":
                rel = c.execute("select release from occurrences where issue_id=? order by id desc limit 1", (issue_id,)).fetchone()
                c.execute("update issues set status='resolved', resolved_at=?, resolved_release=?, alert_kind=null, alert_info=null where id=?",
                          (now_ms(), (rel["release"] if rel else None) or r["last_release"], issue_id))
            else:
                c.execute("update issues set status=?, resolved_at=null, resolved_release=null where id=?", (status, issue_id))
            _record_history(c, issue_id, actor, "status", r["status"], status)
        if set_assignee and assignee != r["assignee"]:
            c.execute("update issues set assignee=? where id=?", (assignee, issue_id))
            _record_history(c, issue_id, actor, "assign", r["assignee"], assignee)
        if set_fix_ref and fix_ref != r["fix_ref"]:
            c.execute("update issues set fix_ref=? where id=?", (fix_ref, issue_id))
            _record_history(c, issue_id, actor, "fix_ref", r["fix_ref"], fix_ref)
    return get_issue(issue_id)


def bulk_update(ids: list[int], action: str, actor: str) -> int:
    status = {"resolve": "resolved", "ignore": "ignored", "reopen": "ongoing"}.get(action)
    if status is None:
        raise Invalid("action must be resolve, ignore or reopen")
    done = 0
    for issue_id in dict.fromkeys(ids):
        try:
            update_issue(issue_id, actor, status=status)
            done += 1
        except NotFound:
            continue
    return done


def add_comment(issue_id: int, author: str, text: str, client_id: str | None) -> dict[str, Any]:
    with _Tx() as c:
        if c.execute("select 1 from issues where id=?", (issue_id,)).fetchone() is None:
            raise NotFound("issue not found")
        if client_id:
            seen = c.execute("select id, ts, author, text from comments where issue_id=? and client_id=?", (issue_id, client_id)).fetchone()
            if seen:
                return {"id": seen["id"], "ts": iso(seen["ts"]), "author": seen["author"], "text": seen["text"]}
        ts = now_ms()
        cur = c.execute("insert into comments (issue_id, ts, author, text, client_id) values (?,?,?,?,?)", (issue_id, ts, author, text, client_id))
        c.execute("update issues set comments=comments+1 where id=?", (issue_id,))
        _record_history(c, issue_id, author, "comment", None, None)
        return {"id": cur.lastrowid, "ts": iso(ts), "author": author, "text": text}


def delete_issue(issue_id: int) -> bool:
    with _Tx() as c:
        if c.execute("select 1 from issues where id=?", (issue_id,)).fetchone() is None:
            return False
        for table in ("occurrences", "issue_users", "issue_hourly", "comments", "history"):
            c.execute(f"delete from {table} where issue_id=?", (issue_id,))
        c.execute("update reports set issue_id=null where issue_id=?", (issue_id,))
        c.execute("delete from issues where id=?", (issue_id,))
    return True


# ---------------------------------------------------------------------------------------------------------------------------- overview

def _p95(buckets: list[int], max_ms: float) -> float:
    total = sum(buckets)
    if not total:
        return 0.0
    run, target = 0, total * 0.95
    for i, n in enumerate(buckets):
        run += n
        if run >= target:
            return float(db.BUCKET_BOUNDS_MS[i]) if i < len(db.BUCKET_BOUNDS_MS) else max_ms
    return max_ms


def overview(range_: str, environment: str | None) -> dict[str, Any]:
    if range_ not in RANGES:
        raise Invalid("range must be 24h, 7d or 30d")
    until = now_ms()
    since = until - RANGES[range_]
    step = DAY_MS if range_ == "30d" else HOUR_MS
    first = since // step * step
    series = {t: {"ts": iso(t), "requests": 0, "errors_5xx": 0, "events_client": 0, "events_server": 0, "events_background": 0} for t in range(first, until + step, step)}
    with closing(open_ro()) as c:
        requests = errors = 0
        for r in c.execute("select hour, status_class, sum(n) n from rollup where hour >= ? group by hour, status_class", (since // HOUR_MS * HOUR_MS,)):
            slot = series.get(r["hour"] // step * step)
            if slot is None:
                continue
            slot["requests"] += r["n"]
            requests += r["n"]
            if r["status_class"] == 5:
                slot["errors_5xx"] += r["n"]
                errors += r["n"]
        by_type = {"client": 0, "server": 0, "background": 0}
        for r in c.execute("select hour, type, n from event_hourly where hour >= ?", (since // HOUR_MS * HOUR_MS,)):
            slot = series.get(r["hour"] // step * step)
            by_type[r["type"]] = by_type.get(r["type"], 0) + r["n"]
            if slot is not None:
                slot[f"events_{r['type']}"] += r["n"]
        top_rows = c.execute("select issue_id, sum(n) n from issue_hourly where hour >= ? group by issue_id order by n desc limit 8", (since // HOUR_MS * HOUR_MS,)).fetchall()
        ids = [r["issue_id"] for r in top_rows]
        issue_rows = {r["id"]: r for r in c.execute(f"select * from issues where id in ({','.join('?' * len(ids))})", ids)} if ids else {}
        trends = _trends(c, ids)
        top = [{**_issue(issue_rows[r["issue_id"]], trends.get(r["issue_id"])), "range_count": r["n"]} for r in top_rows if r["issue_id"] in issue_rows]
        slow = []
        for r in c.execute("select method, route, sum(n) n, sum(sum_ms) s, max(max_ms) m, sum(b0) b0, sum(b1) b1, sum(b2) b2, sum(b3) b3, sum(b4) b4, sum(b5) b5, sum(b6) b6, "
                           "sum(b7) b7, sum(b8) b8, sum(case when status_class=5 then n else 0 end) e from rollup where hour >= ? group by method, route having sum(n) >= 5",
                           (since // HOUR_MS * HOUR_MS,)):
            buckets = [r[f"b{i}"] for i in range(9)]
            slow.append({"method": r["method"], "route": r["route"], "count": r["n"], "avg_ms": round(r["s"] / r["n"], 1), "p95_ms": _p95(buckets, r["m"]),
                         "max_ms": round(r["m"], 1), "errors": r["e"]})
        slow.sort(key=lambda x: (x["p95_ms"], x["avg_ms"]), reverse=True)
        new_issues = c.execute("select count(*) n from issues where first_seen >= ?", (since,)).fetchone()["n"]
        regressed = c.execute("select count(*) n from issues where status='regressed'").fetchone()["n"]
        open_ = c.execute("select count(*) n from issues where status in ('new','ongoing','regressed')").fetchone()["n"]
        affected = c.execute("select count(distinct user_id) n from issue_users where last_seen >= ?", (since,)).fetchone()["n"]
        last_purge = c.execute("select max(ts) t from purges").fetchone()["t"]
        health = _health(c)
    return {"range": range_, "since": iso(since), "until": iso(until), "bucket_seconds": step // 1000, "series": list(series.values()),
            "totals": {"requests": requests, "errors_5xx": errors, "error_rate": round(errors / requests, 4) if requests else 0.0, "events": sum(by_type.values()),
                       "new_issues": new_issues, "regressed_issues": regressed, "affected_users": affected, "open_issues": open_},
            "top_issues": top, "slowest_routes": slow[:10], "by_type": by_type, "health": {**health, "last_purge": iso(last_purge), "environment": environment}}


def _health(c: sqlite3.Connection) -> dict[str, Any]:
    from app.diagnostics import failures
    from app.diagnostics.sink import sink

    s = sink()
    return {"writer_alive": s.alive(), "queue_depth": s.depth(), "dropped_total": sum(s.dropped.values()), "dropped": dict(s.dropped), "write_errors": s.write_errors,
            "db_bytes": db.used_bytes(c), "cap_bytes": cfg.get().retention.max_storage_mb * 1024 * 1024, "release": failures.release()}


def stats(c: sqlite3.Connection) -> dict[str, Any]:
    h = _health(c)
    rows = {t: c.execute(f"select count(*) n from {t}").fetchone()["n"] for t in ("issues", "occurrences", "activity", "ux_trail", "reports")}
    last = c.execute("select max(ts) t from purges").fetchone()["t"]
    return {"db_bytes": h["db_bytes"], "cap_bytes": h["cap_bytes"], "rows": rows, "queue_depth": h["queue_depth"], "dropped_total": h["dropped_total"], "last_purge": iso(last)}


# ---------------------------------------------------------------------------------------------------------------------------- activity

def _activity_row(r: sqlite3.Row, users: bool) -> dict[str, Any]:
    return {"id": r["id"], "ts": iso(r["ts"]), "user_id": r["user_id"] if users else None, "username": r["username"] if users else None, "method": r["method"],
            "route": r["route"], "status": r["status"], "latency_ms": r["latency_ms"], "trace_id": r["trace_id"], "request_id": r["request_id"], "size": r["size"],
            "environment": r["environment"], "token_id": r["token_id"], "scope_denied": r["scope_denied"], "ip_hash": r["ip_hash"]}


def list_activity(*, since: str | None, until: str | None, method: str | None, route: str | None, status: str | None, trace_id: str | None, user: str | None,
                  users_visible: bool, limit: int, offset: int, after: tuple[str, list[Any]] | None = None) -> dict[str, Any]:
    """`after` is a keyset resume clause from `pagination.sql_after(["id"], pager)`: rows older than the last one of the previous page, for the page query only
    (`total` still counts every row the filters match)."""
    where, args = ["kind='request'"], []
    for clause, value in (("ts >= ?", parse_time(since, "since")), ("ts <= ?", parse_time(until, "until"))):
        if value is not None:
            where.append(clause)
            args.append(value)
    if method:
        where.append("method=?")
        args.append(method.upper()[:10])
    if route:
        where.append("route like ? escape '\\'")
        args.append(like(route))
    if status:
        if status in ("2xx", "3xx", "4xx", "5xx"):
            where.append("status >= ? and status < ?")
            args += [int(status[0]) * 100, int(status[0]) * 100 + 100]
        elif status.isdigit() and 100 <= int(status) <= 599:
            where.append("status=?")
            args.append(int(status))
        else:
            raise Invalid("status must be 2xx, 3xx, 4xx, 5xx or a status code")
    if trace_id:
        where.append("(trace_id=? or request_id=?)")
        args += [trace_id, trace_id]
    if user:
        where.append("(user_id=? or username=?)")
        args += [user, user]
    clause = " and ".join(where)
    with closing(open_ro()) as c:
        total = c.execute(f"select count(*) n from activity where {clause}", args).fetchone()["n"]
        page_clause, page_args = (f"{clause} and {after[0]}", [*args, *after[1]]) if after and after[0] else (clause, args)
        rows = c.execute(f"select * from activity where {page_clause} order by id desc limit ? offset ?", [*page_args, limit, offset]).fetchall()
    return {"items": [_activity_row(r, users_visible) for r in rows], "total": total, "limit": limit, "offset": offset}


# ---------------------------------------------------------------------------------------------------------------------------- users

def principal_name(user_id: str) -> dict[str, Any]:
    try:
        p = identity.get_principal(user_id)
        return {"username": p["username"], "display_name": p["display_name"]}
    except identity.NotFound:
        with closing(open_ro()) as c:
            r = c.execute("select username from activity where user_id=? and username is not null order by id desc limit 1", (user_id,)).fetchone()
        if r is None:
            raise NotFound("user not found") from None
        return {"username": r["username"], "display_name": r["username"]}


def list_users(*, q: str | None, since: str | None, sort: str, limit: int, offset: int) -> dict[str, Any]:
    if sort not in ("last_active", "errors", "requests"):
        raise Invalid("sort must be last_active, errors or requests")
    s_ms = parse_time(since, "since") or 0
    where, args = ["user_id is not null", "ts >= ?"], [s_ms]
    if q:
        where.append("username like ? escape '\\'")
        args.append(like(q))
    clause = " and ".join(where)
    order = {"last_active": "last_active", "errors": "errors", "requests": "requests"}[sort]
    with closing(open_ro()) as c:
        total = c.execute(f"select count(distinct user_id) n from activity where {clause}", args).fetchone()["n"]
        rows = c.execute(
            f"select a.user_id, max(a.username) username, max(a.ts) last_active, sum(a.kind='request') requests, sum(a.kind='pageview') page_views, "
            f"count(distinct a.session_id) sessions, coalesce((select sum(n) from issue_users i where i.user_id=a.user_id),0) errors from activity a where {clause} "
            f"group by a.user_id order by {order} desc, a.user_id limit ? offset ?", [*args, limit, offset]).fetchall()
    items = []
    for r in rows:
        try:
            display = identity.get_principal(r["user_id"])["display_name"]
        except identity.NotFound:
            display = r["username"]
        items.append({"user_id": r["user_id"], "username": r["username"], "display_name": display, "last_active": iso(r["last_active"]), "requests": r["requests"],
                      "errors": r["errors"], "page_views": r["page_views"], "sessions": r["sessions"]})
    return {"items": items, "total": total, "limit": limit, "offset": offset}


TIMELINE_TYPES = ("request", "pageview", "error", "audit", "action", "report")
_RANK = {"request": 1, "pageview": 2, "error": 3, "audit": 4, "action": 5, "report": 6}


def _cursor(value: str | None) -> tuple[int, int, int] | None:
    if not value:
        return None
    try:
        ts, rank, ident = (int(x) for x in value.split(":"))
        return ts, rank, ident
    except ValueError as e:
        raise Invalid("before is not a cursor returned by this API") from e


def _older(ts_col: str, id_col: str, rank: int, cur: tuple[int, int, int] | None) -> tuple[str, list[int]]:
    if cur is None:
        return "1=1", []
    t, r, i = cur
    return f"({ts_col} < ? or ({ts_col} = ? and ({rank} < ? or ({rank} = ? and {id_col} < ?))))", [t, t, r, r, i]


def timeline(user_id: str, *, types: str | None, since: str | None, until: str | None, route: str | None, session_id: str | None, before: str | None, limit: int) -> dict[str, Any]:
    wanted = _csv(types, TIMELINE_TYPES, "types") or list(TIMELINE_TYPES)
    s_ms, u_ms, cur = parse_time(since, "since"), parse_time(until, "until"), _cursor(before)
    name = principal_name(user_id)
    items: list[dict[str, Any]] = []

    def base(ts_col: str, id_col: str, rank: int, extra: list[str], extra_args: list[Any]) -> tuple[str, list[Any]]:
        older, oargs = _older(ts_col, id_col, rank, cur)
        where = [older, *extra]
        args = [*oargs, *extra_args]
        if s_ms is not None:
            where.append(f"{ts_col} >= ?")
            args.append(s_ms)
        if u_ms is not None:
            where.append(f"{ts_col} <= ?")
            args.append(u_ms)
        return " and ".join(where), args

    with closing(open_ro()) as c:
        def filters(prefix: str, with_session: bool) -> tuple[list[str], list[Any]]:
            extra, eargs = [f"{prefix}user_id=?"], [user_id]
            if route:
                extra.append(f"{prefix}route like ? escape '\\'")
                eargs.append(like(route))
            if session_id and with_session:
                extra.append(f"{prefix}session_id=?")
                eargs.append(session_id)
            return extra, eargs

        for kind in [k for k in ("request", "pageview") if k in wanted]:
            extra, eargs = filters("", True)
            w, a = base("ts", "id", _RANK[kind], [*extra, "kind=?"], [*eargs, kind])
            for r in c.execute(f"select * from activity where {w} order by ts desc, id desc limit ?", [*a, limit + 1]):
                summary = f"{r['method']} {r['route']} {r['status']} {int(r['latency_ms'] or 0)}ms" if kind == "request" else f"Viewed {r['route']}"
                items.append({"ts": r["ts"], "rank": _RANK[kind], "id": r["id"], "type": kind, "session_id": r["session_id"], "summary": summary, "method": r["method"],
                              "route": r["route"], "status": r["status"], "duration_ms": r["latency_ms"], "trace_id": r["trace_id"]})
        if "error" in wanted:
            extra, eargs = filters("o.", True)
            w, a = base("o.ts", "o.id", _RANK["error"], extra, eargs)
            for r in c.execute(f"select o.*, i.title from occurrences o join issues i on i.id=o.issue_id where {w} order by o.ts desc, o.id desc limit ?", [*a, limit + 1]):
                items.append({"ts": r["ts"], "rank": _RANK["error"], "id": r["id"], "type": "error", "session_id": r["session_id"], "summary": r["title"], "method": r["method"],
                              "route": r["route"], "status": r["status"], "duration_ms": r["duration_ms"], "trace_id": r["trace_id"], "issue_id": r["issue_id"], "occurrence_id": r["id"]})
        if "action" in wanted:
            extra, eargs = filters("", True)
            w, a = base("ts", "id", _RANK["action"], extra, eargs)
            for r in c.execute(f"select * from ux_trail where {w} order by ts desc, id desc limit ?", [*a, limit + 1]):
                items.append({"ts": r["ts"], "rank": _RANK["action"], "id": r["id"], "type": "action", "session_id": r["session_id"], "summary": r["label"] or "action",
                              "route": r["route"], "action": "click", "label": r["label"], "trace_id": r["trace_id"]})
        if "report" in wanted and not session_id:
            w, a = base("ts", "id", _RANK["report"], ["user_id=?"], [user_id])
            for r in c.execute(f"select * from reports where {w} order by ts desc, id desc limit ?", [*a, limit + 1]):
                items.append({"ts": r["ts"], "rank": _RANK["report"], "id": r["id"], "type": "report", "summary": "Reported a problem" + (f": {r['message'][:80]}" if r["message"] else ""),
                              "route": r["route"], "trace_id": r["trace_id"]})
        sessions = [{"session_id": r["session_id"], "first_ts": iso(r["a"]), "last_ts": iso(r["b"]), "items": r["n"], "errors": 0, "routes": r["routes"]}
                    for r in c.execute("select session_id, min(ts) a, max(ts) b, count(*) n, count(distinct route) routes from activity where user_id=? and session_id is not null "
                                       "and ts >= ? group by session_id order by b desc limit 30", (user_id, s_ms or now_ms() - 30 * DAY_MS))]
        for sess in sessions:
            sess["errors"] = c.execute("select count(*) n from occurrences where user_id=? and session_id=?", (user_id, sess["session_id"])).fetchone()["n"]
        errors_total = c.execute("select coalesce(sum(n),0) n from issue_users where user_id=?", (user_id,)).fetchone()["n"]
        requests_total = c.execute("select count(*) n from activity where user_id=? and kind='request'", (user_id,)).fetchone()["n"]
        last = c.execute("select max(ts) t from activity where user_id=?", (user_id,)).fetchone()["t"]
    items.sort(key=lambda i: (i["ts"], i["rank"], i["id"]), reverse=True)
    if "audit" in wanted and not session_id and not route:
        older = None
        if cur is not None:  # the same cut as `_older`, in the audit table's own terms (whole seconds): rows after the cursor must not use up the page's rows
            secs, millis = divmod(cur[0], 1000)
            bound = cur[2] if cur[1] == _RANK["audit"] else (1 << 62 if millis or cur[1] > _RANK["audit"] else None)
            older = (datetime.fromtimestamp(secs, tz=timezone.utc).isoformat(timespec="seconds"), bound)
        audits = identity.audit_rows(actor_id=user_id, since=iso(s_ms) if s_ms else None, until=iso(u_ms) if u_ms else None, limit=limit + 1, older=older)
        for a in audits:
            ts = parse_time(a["ts"], "ts") or 0
            items.append({"ts": ts, "rank": _RANK["audit"], "id": a["id"], "type": "audit", "summary": f"{a['action']} {a['target_name'] or a['target_id'] or ''}".strip(),
                          "trace_id": a["trace_id"]})
        items.sort(key=lambda i: (i["ts"], i["rank"], i["id"]), reverse=True)
    more = len(items) > limit
    items = items[:limit]
    nxt = f"{items[-1]['ts']}:{items[-1]['rank']}:{items[-1]['id']}" if more and items else None
    for i in items:
        i["ts"], _ = iso(i["ts"]), i.pop("rank")
    return {"user": {"user_id": user_id, **name, "last_active": iso(last), "errors": errors_total, "requests": requests_total}, "items": items, "next_before": nxt, "sessions": sessions}


# ---------------------------------------------------------------------------------------------------------------------------- reports

def add_report(user: dict[str, Any], body: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    with _Tx() as c:
        seen = c.execute("select id from reports where client_id=?", (body["client_id"],)).fetchone()
        if seen:
            return {"id": seen["id"], "created": False}, False
        issue = None
        if body.get("trace_id"):
            issue = c.execute("select issue_id from occurrences where trace_id=? order by id desc limit 1", (body["trace_id"],)).fetchone()
        cur = c.execute("insert into reports (ts, user_id, username, client_id, message, trace_id, route, release, status, issue_id, breadcrumbs) values (?,?,?,?,?,?,?,?,'new',?,?)",
                        (now_ms(), user["id"], user["username"], body["client_id"], body.get("message"), body.get("trace_id"), body.get("route"), body.get("release"),
                         issue["issue_id"] if issue else None, json.dumps(body.get("breadcrumbs") or [])))
        return {"id": cur.lastrowid, "created": True}, True


def _report(r: sqlite3.Row) -> dict[str, Any]:
    return {"id": r["id"], "ts": iso(r["ts"]), "user_id": r["user_id"], "username": r["username"], "message": r["message"], "trace_id": r["trace_id"], "route": r["route"],
            "release": r["release"], "status": r["status"], "issue_id": r["issue_id"], "breadcrumbs": json.loads(r["breadcrumbs"] or "[]")}


def list_reports(status: str | None, limit: int, offset: int, after: tuple[str, list[Any]] | None = None) -> dict[str, Any]:
    """`after` is a keyset resume clause from `pagination.sql_after(["id"], pager)`, applied to the page query only."""
    if status and status not in ("new", "closed"):
        raise Invalid("status must be new or closed")
    clause, args = ("where status=?", [status]) if status else ("", [])
    with closing(open_ro()) as c:
        total = c.execute(f"select count(*) n from reports {clause}", args).fetchone()["n"]
        page_clause, page_args = ((f"{clause} and {after[0]}" if clause else f"where {after[0]}"), [*args, *after[1]]) if after and after[0] else (clause, args)
        rows = c.execute(f"select * from reports {page_clause} order by id desc limit ? offset ?", [*page_args, limit, offset]).fetchall()
    return {"items": [_report(r) for r in rows], "total": total, "limit": limit, "offset": offset}


def set_report_status(report_id: int, status: str) -> dict[str, Any]:
    if status not in ("new", "closed"):
        raise Invalid("status must be new or closed")
    with _Tx() as c:
        if c.execute("select 1 from reports where id=?", (report_id,)).fetchone() is None:
            raise NotFound("report not found")
        c.execute("update reports set status=? where id=?", (status, report_id))
        return _report(c.execute("select * from reports where id=?", (report_id,)).fetchone())


# ---------------------------------------------------------------------------------------------------------------------------- export and erasure

_EXPORT_TABLES = (("activity", "user_id"), ("ux_trail", "user_id"), ("occurrences", "user_id"), ("issue_users", "user_id"), ("reports", "user_id"), ("user_prefs", "user_id"))


def export_user(user_id: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """(table, row) for everything diagnostics holds about one person, at most EXPORT_MAX_ROWS rows; the last pair is ("_meta", {"truncated": bool})."""
    emitted = 0
    truncated = False
    with closing(open_ro()) as c:
        for table, col in _EXPORT_TABLES:
            for r in c.execute(f"select * from {table} where {col}=? order by rowid", (user_id,)):
                if emitted >= EXPORT_MAX_ROWS:
                    truncated = True
                    break
                emitted += 1
                row = dict(r)
                if "ts" in row:
                    row["ts"] = iso(row["ts"])
                yield table, row
    yield "_meta", {"truncated": truncated, "rows": emitted}


def erase_user(user_id: str) -> dict[str, int]:
    """Everything diagnostics holds about one person. Idempotent. Occurrences stay (the failure still happened) but lose every field that names the person."""
    from app.diagnostics.sink import sink

    sink().drain(5.0)  # rows queued before the erase belong to it too
    counts: dict[str, int] = {}
    with _Tx() as c:
        for table in ("activity", "ux_trail", "reports", "user_prefs"):
            counts[table] = c.execute(f"delete from {table} where user_id=?", (user_id,)).rowcount
        counts["occurrences"] = c.execute("update occurrences set user_id=null, username=null, role=null, session_id=null, ip_hash=null, breadcrumbs='[]' where user_id=?", (user_id,)).rowcount
        affected = [r["issue_id"] for r in c.execute("select issue_id from issue_users where user_id=?", (user_id,))]
        counts["issue_users"] = c.execute("delete from issue_users where user_id=?", (user_id,)).rowcount
        for issue_id in affected:
            c.execute("update issues set users=(select count(*) from issue_users where issue_id=?) where id=?", (issue_id, issue_id))
        c.execute("delete from seen_events where event_id like ?", (user_id + ":%",))
        ux = read_ux(c)
        if ux.pop(user_id, None) is not None:
            db.kv_set(c, "ux_trail", ux, now_ms())
            db.kv_set(c, "settings_version", int(db.kv_get(c, "settings_version", 0)) + 1, now_ms())
    _refresh_cache()
    return counts


def path() -> Path:
    return db.default_path()
