# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Outbound webhooks: subscriptions, signing, a persistent delivery queue with retries, and the delivery log.

Events come from two places: `app.notify.service.emit` (every event in `app.notify.events.EVENTS`) and the audit trail
(`audit.<action>`, through `settings.add_audit_listener`). Both end in `enqueue_event`, which writes one delivery row per matching
subscription. A daemon worker takes due rows, POSTs them through `app.netsafe.fetch` (address-pinned, no redirects) and either marks
them succeeded, schedules a retry with exponential backoff and jitter, or moves them to the dead-letter view. State lives in
`<data root>/ops/ops.sqlite`; signing secrets are sealed with `Vault("ops")` and never leave the process except once, at creation or rotation.
See README.md, section Outbound webhooks.
"""
import hashlib
import hmac
import json
import logging
import random
import re
import secrets
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator
from urllib.parse import urlsplit

import httpx

from app import netsafe, workers
from app.git.vault import Vault, VaultError, hint
from app.notify.events import EVENTS
from app.paths import env_slug
from app.stores import ops as store
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")

SCHEMA = """
create table if not exists webhook_subscriptions (
    id text primary key,
    name text not null,
    url text not null,
    enabled integer not null default 1,
    events text not null,
    description text,
    secret text not null,
    secret_hint text not null,
    max_attempts integer not null default 6,
    created_by text not null,
    created_at text not null,
    updated_at text not null,
    last_status text,
    last_status_code integer,
    last_error text,
    last_attempt_at text,
    last_success_at text
);
create table if not exists webhook_deliveries (
    seq integer primary key autoincrement,
    id text not null unique,
    subscription_id text not null references webhook_subscriptions(id) on delete cascade,
    event_id text not null,
    event text not null,
    payload text not null,
    status text not null,
    attempts integer not null default 0,
    next_attempt_at text,
    created_at text not null,
    updated_at text not null,
    last_status_code integer,
    last_error text,
    last_duration_ms integer,
    test integer not null default 0
);
create index if not exists webhook_deliveries_due on webhook_deliveries (status, next_attempt_at);
create index if not exists webhook_deliveries_sub on webhook_deliveries (subscription_id, seq);
create table if not exists webhook_attempts (
    id integer primary key autoincrement,
    delivery_id text not null references webhook_deliveries(id) on delete cascade,
    n integer not null,
    started_at text not null,
    duration_ms integer not null,
    status_code integer,
    error text,
    response text,
    request_headers text not null
);
create index if not exists webhook_attempts_delivery on webhook_attempts (delivery_id, n);
"""

USER_AGENT = "LakehouseStudio-Webhooks/1"
SIGNATURE_VERSION = "v1"
REQUEST_TIMEOUT = 10.0
RESPONSE_CAP = 2048
RESPONSE_READ_CAP = 1024 * 1024
BACKOFF_SECONDS = (10, 30, 120, 600, 3600, 21600)
DEFAULT_MAX_ATTEMPTS = 6
MAX_ATTEMPTS_LIMIT = 10
POOL_SIZE = 4
LEASE_SECONDS = 60  # a claimed delivery that is not finished by then (the process died) becomes due again
KEEP_DELIVERIES = 5000
MAX_BODY_BYTES = 256 * 1024
STATUSES = ("pending", "retrying", "succeeded", "dead", "failed")  # `failed` only ever marks a test send that did not get a 2xx

_vault = Vault("ops")
_PATTERN = re.compile(r"^[a-z0-9_]+(?:\.[a-z0-9_\-]+)*(?:\.\*)?$")
_AUDIT_WILDCARDS = ("auth", "token", "settings", "permission", "role", "group", "job", "model", "gateway", "git", "data_policy", "sharing",
                    "environment", "app", "warehouse", "serverless", "skill", "agent", "mcp", "vyx", "delta", "metastore", "dashboard", "notifications", "docintel")
_GROUPS = {"job": "Jobs", "alert": "Alerts", "dashboard": "Dashboards", "model_endpoint": "Model serving", "ingestion": "Ingestion", "dbt": "dbt",
           "index": "Search indexes", "serverless": "Compute", "git": "Git", "quality": "Data quality", "contract": "Data quality",
           "anomaly": "Data quality", "pii": "Data quality", "maintenance": "Delta maintenance", "platform": "Operations", "backup": "Operations",
           "quota": "Operations", "docintel": "Document Intelligence"}


class WebhookError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    with closing(store.connect(SCHEMA)) as c, c:
        c.execute("pragma foreign_keys = on")
        yield c


# ---------------------------------------------------------------- catalogue and matching

def catalogue() -> list[dict[str, str]]:
    """Every event a subscription can name: the notification events plus audit patterns."""
    out = [{"name": k, "label": v["label"], "description": v["description"], "group": _GROUPS.get(k.split(".")[0], k.split(".")[0].replace("_", " ").capitalize())}
           for k, v in EVENTS.items()]
    out.append({"name": "audit.*", "label": "Every audit event", "description": "Every row of the audit trail, as audit.<action>.", "group": "Audit"})
    for prefix in _AUDIT_WILDCARDS:
        out.append({"name": f"audit.{prefix}.*", "label": f"Audit: {prefix.replace('_', ' ')}", "description": f"Audit rows whose action starts with {prefix}.", "group": "Audit"})
    out.append({"name": "audit.permission.denied", "label": "Audit: permission denied", "description": "Someone was refused an action.", "group": "Audit"})
    return out


def validate_patterns(patterns: list[str]) -> list[str]:
    seen: list[str] = []
    for raw in patterns:
        p = raw.strip().lower()
        if not _PATTERN.match(p):
            raise WebhookError(f"'{raw}' is not an event name. Use a name such as job.failed or a prefix such as audit.token.*")
        if p.endswith(".*"):
            prefix = p[:-1]
            if not (prefix.startswith("audit.") or any(k.startswith(prefix) for k in EVENTS)):
                raise WebhookError(f"'{raw}' matches no known event")
        elif not (p in EVENTS or p.startswith("audit.")):
            raise WebhookError(f"'{raw}' is not a known event. Call GET /api/outbound-webhooks/events for the list")
        if p not in seen:
            seen.append(p)
    if not seen:
        raise WebhookError("Choose at least one event")
    return seen


def matches(patterns: list[str], event: str) -> bool:
    return any(event == p or (p.endswith(".*") and event.startswith(p[:-1])) for p in patterns)


# ---------------------------------------------------------------- subscriptions

def _public(r: sqlite3.Row) -> dict[str, Any]:
    return {"id": r["id"], "name": r["name"], "url": r["url"], "host": urlsplit(r["url"]).netloc, "enabled": bool(r["enabled"]),
            "events": json.loads(r["events"]), "description": r["description"], "max_attempts": r["max_attempts"], "secret_hint": r["secret_hint"],
            "created_by": r["created_by"], "created_at": r["created_at"], "updated_at": r["updated_at"], "last_status": r["last_status"],
            "last_status_code": r["last_status_code"], "last_error": r["last_error"], "last_attempt_at": r["last_attempt_at"],
            "last_success_at": r["last_success_at"]}


_SUB_COUNTS = ("select s.*, (select count(*) from webhook_deliveries d where d.subscription_id = s.id and d.status in ('pending','retrying')) as queued, "
               "(select count(*) from webhook_deliveries d where d.subscription_id = s.id and d.status = 'dead') as dead from webhook_subscriptions s")


def _with_counts(r: sqlite3.Row) -> dict[str, Any]:
    return {**_public(r), "queued": r["queued"], "dead": r["dead"]}


def list_subscriptions() -> list[dict[str, Any]]:
    with _db() as c:
        return [_with_counts(r) for r in c.execute(_SUB_COUNTS + " order by lower(s.name), s.id")]


def get_subscription(sub_id: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute(_SUB_COUNTS + " where s.id = ?", (sub_id,)).fetchone()
    if not r:
        raise WebhookError("Webhook not found", 404)
    return _with_counts(r)


def _check_url(url: str) -> str:
    url = url.strip()
    try:
        netsafe.check_url(url)
    except netsafe.UnsafeTarget as e:
        raise WebhookError(str(e)) from e
    return url


def _new_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def _clean_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise WebhookError("Give the webhook a name")
    return name


def _clean_attempts(n: int) -> int:
    if not 1 <= n <= MAX_ATTEMPTS_LIMIT:
        raise WebhookError(f"Attempts must be between 1 and {MAX_ATTEMPTS_LIMIT}")
    return n


def create_subscription(name: str, url: str, events: list[str], enabled: bool, description: str | None, max_attempts: int, actor: str) -> tuple[dict[str, Any], str]:
    """The new subscription and its signing secret (the only time the secret is readable)."""
    name, url, patterns, max_attempts = _clean_name(name), _check_url(url), validate_patterns(events), _clean_attempts(max_attempts)
    secret, sub_id, stamp = _new_secret(), "wh_" + secrets.token_hex(6), iso(now())
    with _db() as c:
        if c.execute("select 1 from webhook_subscriptions where lower(name) = lower(?)", (name,)).fetchone():
            raise WebhookError(f"A webhook named {name} already exists", 409)
        c.execute("insert into webhook_subscriptions (id,name,url,enabled,events,description,secret,secret_hint,max_attempts,created_by,created_at,updated_at) values (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (sub_id, name, url, int(enabled), json.dumps(patterns), (description or "").strip() or None, _vault.encrypt({"secret": secret}), hint(secret),
                   max_attempts, actor, stamp, stamp))
    _invalidate()
    return get_subscription(sub_id), secret


def update_subscription(sub_id: str, changes: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Apply the given fields; returns the subscription and the names of the fields that changed."""
    current = get_subscription(sub_id)
    sets: dict[str, Any] = {}
    if "name" in changes:
        sets["name"] = _clean_name(changes["name"])
    if "url" in changes:
        sets["url"] = _check_url(changes["url"])
    if "events" in changes:
        sets["events"] = json.dumps(validate_patterns(changes["events"]))
    if "enabled" in changes:
        sets["enabled"] = int(changes["enabled"])
    if "description" in changes:
        sets["description"] = (changes["description"] or "").strip() or None
    if "max_attempts" in changes:
        sets["max_attempts"] = _clean_attempts(changes["max_attempts"])
    def before(key: str) -> Any:
        return json.dumps(current["events"]) if key == "events" else int(current["enabled"]) if key == "enabled" else current[key]

    changed = [k for k, v in sets.items() if before(k) != v]
    if changed:
        sets["updated_at"] = iso(now())
        with _db() as c:
            if "name" in sets and c.execute("select 1 from webhook_subscriptions where lower(name) = lower(?) and id <> ?", (sets["name"], sub_id)).fetchone():
                raise WebhookError(f"A webhook named {sets['name']} already exists", 409)
            c.execute(f"update webhook_subscriptions set {', '.join(f'{k} = ?' for k in sets)} where id = ?", (*sets.values(), sub_id))
        _invalidate()
        if "enabled" in changed and sets["enabled"]:
            wake()
    return get_subscription(sub_id), changed


def delete_subscription(sub_id: str) -> dict[str, Any]:
    sub = get_subscription(sub_id)
    with _db() as c:
        c.execute("delete from webhook_subscriptions where id = ?", (sub_id,))  # deliveries and attempts go with it (foreign keys)
    _invalidate()
    return sub


def rotate_secret(sub_id: str) -> tuple[dict[str, Any], str]:
    get_subscription(sub_id)
    secret = _new_secret()
    with _db() as c:
        c.execute("update webhook_subscriptions set secret = ?, secret_hint = ?, updated_at = ? where id = ?", (_vault.encrypt({"secret": secret}), hint(secret), iso(now()), sub_id))
    return get_subscription(sub_id), secret


# ---------------------------------------------------------------- queue: intake

_cache_lock = threading.Lock()
_cache: tuple[float, list[tuple[str, list[str]]]] | None = None
_CACHE_SECONDS = 30.0
_intake = ThreadPoolExecutor(max_workers=1, thread_name_prefix="webhook-intake")


def _invalidate() -> None:
    global _cache
    with _cache_lock:
        _cache = None


def _enabled_patterns() -> list[tuple[str, list[str]]]:
    global _cache
    with _cache_lock:
        if _cache and time.monotonic() - _cache[0] < _CACHE_SECONDS:
            return _cache[1]
    with _db() as c:
        rows = [(r["id"], json.loads(r["events"])) for r in c.execute("select id, events from webhook_subscriptions where enabled = 1")]
    with _cache_lock:
        _cache = (time.monotonic(), rows)
    return rows


def _body(event_id: str, event: str, created_at: str, data: dict[str, Any]) -> str:
    return json.dumps({"id": event_id, "event": event, "created_at": created_at, "environment": env_slug(), "data": data}, default=str, separators=(",", ":"), ensure_ascii=False)


def enqueue_event(event: str, data: dict[str, Any]) -> int:
    """Queue `event` for every enabled subscription that matches it; returns how many deliveries were queued. Never raises."""
    try:
        targets = [sid for sid, patterns in _enabled_patterns() if matches(patterns, event)]
        if not targets:
            return 0
        event_id, created = "evt_" + secrets.token_hex(8), iso(now())
        body = _body(event_id, event, created, data)
        if len(body.encode()) > MAX_BODY_BYTES:
            body = _body(event_id, event, created, {"truncated": True, "note": f"The event data was larger than {MAX_BODY_BYTES // 1024} KB and was left out."})
        with _db() as c:
            for sid in targets:
                c.execute("insert into webhook_deliveries (id,subscription_id,event_id,event,payload,status,attempts,next_attempt_at,created_at,updated_at) values (?,?,?,?,?,?,?,?,?,?)",
                          ("dl_" + secrets.token_hex(8), sid, event_id, event, body, "pending", 0, created, created, created))
            _prune(c)
        ensure_worker()
        wake()
        return len(targets)
    except Exception:  # noqa: BLE001 - an event must never break the code that raised it
        log.exception("webhooks: could not queue %s", event)
        return 0


def on_audit(row: dict[str, Any]) -> None:
    """Audit listener: `audit.<action>` for every audit row except our own (`webhook.*`), so a delivery can never trigger another."""
    action = row.get("action") or ""
    if action.startswith("webhook."):
        return
    event = f"audit.{action}"
    try:
        if not any(matches(p, event) for _sid, p in _enabled_patterns()):
            return
        data = {k: row.get(k) for k in ("id", "ts", "actor", "action", "target_type", "target_id", "target_name", "outcome", "trace_id")}
        _intake.submit(enqueue_event, event, data)
    except Exception:  # noqa: BLE001
        log.exception("webhooks: audit hook failed")


def _prune(c: sqlite3.Connection) -> None:
    """Keep the newest KEEP_DELIVERIES rows that are not dead letters; queued and dead rows are never pruned."""
    c.execute("delete from webhook_deliveries where status in ('succeeded','failed') and seq not in "
              "(select seq from webhook_deliveries where status <> 'dead' order by seq desc limit ?)", (KEEP_DELIVERIES,))


# ---------------------------------------------------------------- sending

def sign(secret: str, timestamp: str, body: bytes) -> str:
    return f"{SIGNATURE_VERSION}=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def _send(url: str, secret: str, event: str, delivery_id: str, body: bytes) -> dict[str, Any]:
    ts = str(int(time.time()))
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT, "X-Lakehouse-Event": event, "X-Lakehouse-Delivery": delivery_id, "X-Lakehouse-Timestamp": ts}
    started = time.monotonic()
    code: int | None = None
    error: str | None = None
    snippet: str | None = None
    try:
        r = netsafe.fetch(url, method="POST", headers={**headers, "X-Lakehouse-Signature": sign(secret, ts, body)}, body=body, timeout=REQUEST_TIMEOUT,
                          total_seconds=REQUEST_TIMEOUT, max_bytes=RESPONSE_READ_CAP, max_redirects=0)
        code = r.status
        snippet = r.body[:RESPONSE_CAP].decode("utf-8", "replace").replace("\x00", "") or None
        if not 200 <= code < 300:
            error = f"The endpoint answered {code}"
            if code == 410:
                error += " (Gone). The receiver says this address no longer exists; consider disabling the webhook"
    except httpx.TimeoutException:
        error = f"The endpoint did not answer within {REQUEST_TIMEOUT:g} seconds"
    except netsafe.UnsafeTarget as e:
        error = "The endpoint answered with a redirect. Redirects are not followed, so use the final address" if "redirected too many" in str(e) else str(e)
    except Exception as e:  # noqa: BLE001 - connection refused, TLS failure and the like all count as a failed attempt
        error = str(e) or type(e).__name__
    return {"status_code": code, "error": error, "response": snippet, "duration_ms": int((time.monotonic() - started) * 1000), "request_headers": headers,
            "ok": error is None and code is not None}


def _secret_of(sealed: str) -> str | None:
    try:
        return _vault.decrypt(sealed).get("secret")
    except VaultError:
        return None


def _backoff(attempt: int) -> float:
    return BACKOFF_SECONDS[min(attempt - 1, len(BACKOFF_SECONDS) - 1)] * random.uniform(0.8, 1.2)


def _attempt(delivery_id: str, *, test: bool = False) -> dict[str, Any] | None:
    """One delivery attempt; records the outcome and decides what happens next. Returns the attempt result (None when the row vanished)."""
    with _db() as c:
        d = c.execute("select d.*, s.url, s.secret, s.max_attempts from webhook_deliveries d join webhook_subscriptions s on s.id = d.subscription_id where d.id = ?", (delivery_id,)).fetchone()
    if not d:
        return None
    secret = _secret_of(d["secret"])
    started = iso(now())
    if secret is None:
        res = {"status_code": None, "error": "The signing secret cannot be read (the ops secret key changed). Rotate the secret to fix this", "response": None,
               "duration_ms": 0, "request_headers": {}, "ok": False}
    else:
        res = _send(d["url"], secret, d["event"], d["id"], d["payload"].encode())
    stamp = iso(now())
    attempts = d["attempts"] + 1
    if res["ok"]:
        status, nxt = "succeeded", None
    elif test:
        status, nxt = "failed", None
    elif attempts >= d["max_attempts"]:
        status, nxt = "dead", None
    else:
        status, nxt = "retrying", iso(now() + timedelta(seconds=_backoff(attempts)))
    with _db() as c:
        n = c.execute("select count(*) from webhook_attempts where delivery_id = ?", (delivery_id,)).fetchone()[0] + 1
        c.execute("insert into webhook_attempts (delivery_id,n,started_at,duration_ms,status_code,error,response,request_headers) values (?,?,?,?,?,?,?,?)",
                  (delivery_id, n, started, res["duration_ms"], res["status_code"], res["error"], res["response"], json.dumps(res["request_headers"])))
        c.execute("update webhook_deliveries set status=?, attempts=?, next_attempt_at=?, updated_at=?, last_status_code=?, last_error=?, last_duration_ms=? where id=?",
                  (status, attempts, nxt, stamp, res["status_code"], res["error"], res["duration_ms"], delivery_id))
        c.execute("update webhook_subscriptions set last_status=?, last_status_code=?, last_error=?, last_attempt_at=?, last_success_at=coalesce(?, last_success_at) where id=?",
                  ("succeeded" if res["ok"] else "failed", res["status_code"], res["error"], stamp, stamp if res["ok"] else None, d["subscription_id"]))
        _prune(c)
    return {**res, "delivery_id": delivery_id, "delivery_status": status, "attempt": n}


def send_test(sub_id: str, actor: str) -> dict[str, Any]:
    """A synchronous `webhook.test` delivery: one attempt, no retries, logged like any other delivery."""
    sub = get_subscription(sub_id)
    event_id, stamp, delivery_id = "evt_" + secrets.token_hex(8), iso(now()), "dl_" + secrets.token_hex(8)
    data = {"message": "This is a test event from Lakehouse Studio.", "webhook_id": sub["id"], "webhook_name": sub["name"], "sent_by": actor}
    with _db() as c:
        c.execute("insert into webhook_deliveries (id,subscription_id,event_id,event,payload,status,attempts,next_attempt_at,created_at,updated_at,test) values (?,?,?,?,?,?,?,?,?,?,1)",
                  (delivery_id, sub_id, event_id, "webhook.test", _body(event_id, "webhook.test", stamp, data), "failed", 0, None, stamp, stamp))
    result = _attempt(delivery_id, test=True) or {}
    return {"ok": bool(result.get("ok")), "status_code": result.get("status_code"), "error": result.get("error"), "duration_ms": result.get("duration_ms"),
            "response": result.get("response"), "delivery_id": delivery_id}


# ---------------------------------------------------------------- worker

_wake = threading.Event()
_worker_lock = threading.Lock()
_worker: threading.Thread | None = None
_pool: ThreadPoolExecutor | None = None
_inflight: set[str] = set()
_inflight_lock = threading.Lock()


def wake() -> None:
    _wake.set()


def ensure_worker() -> None:
    """Start the delivery thread (idempotent): from `start()` and on the first queued event."""
    global _worker, _pool
    if not workers.is_primary():
        return  # the primary delivers the queue (a front only enqueues)
    with _worker_lock:
        if _worker and _worker.is_alive():
            return
        _pool = _pool or ThreadPoolExecutor(max_workers=POOL_SIZE, thread_name_prefix="webhook-send")
        _worker = threading.Thread(target=_run, name="ops-webhooks", daemon=True)
        _worker.start()


def _claim(limit: int) -> list[str]:
    stamp = iso(now())
    lease = iso(now() + timedelta(seconds=LEASE_SECONDS))
    with _db() as c:
        c.execute("begin immediate")
        rows = c.execute("select d.id from webhook_deliveries d join webhook_subscriptions s on s.id = d.subscription_id "
                         "where d.status in ('pending','retrying') and d.test = 0 and s.enabled = 1 and d.next_attempt_at <= ? order by d.next_attempt_at limit ?", (stamp, limit)).fetchall()
        ids = [r["id"] for r in rows]
        c.executemany("update webhook_deliveries set next_attempt_at = ? where id = ?", [(lease, i) for i in ids])
    return ids


def _next_due() -> float | None:
    with _db() as c:
        r = c.execute("select min(d.next_attempt_at) m from webhook_deliveries d join webhook_subscriptions s on s.id = d.subscription_id "
                      "where d.status in ('pending','retrying') and d.test = 0 and s.enabled = 1").fetchone()
    if not r or not r["m"]:
        return None
    return (datetime.fromisoformat(r["m"].replace("Z", "+00:00")) - now()).total_seconds()


def _deliver(delivery_id: str) -> None:
    try:
        _attempt(delivery_id)
    except Exception:  # noqa: BLE001
        log.exception("webhooks: delivery %s failed unexpectedly", delivery_id)
    finally:
        with _inflight_lock:
            _inflight.discard(delivery_id)
        wake()


def _run() -> None:
    while True:
        try:
            with _inflight_lock:
                free = POOL_SIZE - len(_inflight)
            if free > 0:
                for delivery_id in _claim(free):
                    with _inflight_lock:
                        _inflight.add(delivery_id)
                    assert _pool is not None
                    _pool.submit(_deliver, delivery_id)
            due = _next_due()
            with _inflight_lock:
                busy = len(_inflight) >= POOL_SIZE
            wait = 1.0 if busy else 30.0 if due is None else min(30.0, max(0.2, due))
        except Exception:  # noqa: BLE001
            log.exception("webhooks: worker loop error")
            wait = 5.0
        _wake.wait(wait)
        _wake.clear()



# ---------------------------------------------------------------- delivery log

def _delivery_public(r: sqlite3.Row) -> dict[str, Any]:
    return {"id": r["id"], "subscription_id": r["subscription_id"], "subscription_name": r["subscription_name"], "event": r["event"], "event_id": r["event_id"],
            "status": r["status"], "attempts": r["attempts"], "next_attempt_at": r["next_attempt_at"] if r["status"] in ("pending", "retrying") else None,
            "created_at": r["created_at"], "updated_at": r["updated_at"], "last_status_code": r["last_status_code"], "last_error": r["last_error"],
            "last_duration_ms": r["last_duration_ms"], "test": bool(r["test"])}


_DELIVERY_SELECT = "select d.*, s.name as subscription_name from webhook_deliveries d join webhook_subscriptions s on s.id = d.subscription_id"


def list_deliveries(subscription_id: str | None, status: str | None, event: str | None, limit: int, offset: int, after_seq: int | None = None) -> dict[str, Any]:
    """Newest first. `seqs` runs parallel to `items` (the unique, ever-growing row key): the keyset a page token resumes from. `after_seq` keeps only older rows."""
    if status and status not in STATUSES:
        raise WebhookError(f"status must be one of {', '.join(STATUSES)}")
    where, args = [], []
    if subscription_id:
        where.append("d.subscription_id = ?")
        args.append(subscription_id)
    if status:
        where.append("d.status = ?")
        args.append(status)
    if event:
        if event.endswith(".*"):
            where.append("d.event like ?")
            args.append(event[:-1].replace("%", "").replace("_", "\\_") + "%")
            where[-1] += " escape '\\'"
        else:
            where.append("d.event = ?")
            args.append(event)
    clause = f" where {' and '.join(where)}" if where else ""
    rows_clause = clause + ((" and " if clause else " where ") + "d.seq < ?" if after_seq is not None else "")
    with _db() as c:
        total = c.execute(f"select count(*) from webhook_deliveries d{clause}", args).fetchone()[0]
        rows = c.execute(f"{_DELIVERY_SELECT}{rows_clause} order by d.seq desc limit ? offset ?", [*args, *([after_seq] if after_seq is not None else []), limit, offset]).fetchall()
    return {"items": [_delivery_public(r) for r in rows], "total": total, "seqs": [r["seq"] for r in rows]}


def get_delivery(delivery_id: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute(f"{_DELIVERY_SELECT} where d.id = ?", (delivery_id,)).fetchone()
        if not r:
            raise WebhookError("Delivery not found", 404)
        attempts = c.execute("select * from webhook_attempts where delivery_id = ? order by n", (delivery_id,)).fetchall()
    try:
        payload: Any = json.loads(r["payload"])
    except ValueError:
        payload = None
    return {**_delivery_public(r), "payload": payload, "payload_raw": r["payload"],
            "attempt_log": [{"n": a["n"], "started_at": a["started_at"], "duration_ms": a["duration_ms"], "status_code": a["status_code"], "error": a["error"],
                             "response": a["response"], "request_headers": json.loads(a["request_headers"])} for a in attempts]}


def redeliver(ids: list[str] | None, subscription_id: str | None) -> tuple[list[dict[str, Any]], int]:
    """Put dead letters back on the queue with a fresh attempt budget. `ids` limits the set; `subscription_id` narrows an unfiltered call.
    Returns (the requeued deliveries as {id, subscription_id, subscription_name, event}, how many were skipped because their webhook is disabled)."""
    where, args = ["d.status = 'dead'", "d.test = 0"], []
    if ids is not None:
        where.append(f"d.id in ({','.join('?' * len(ids))})")
        args += ids
    if subscription_id:
        where.append("d.subscription_id = ?")
        args.append(subscription_id)
    with _db() as c:
        rows = c.execute(f"select d.id, d.event, d.subscription_id, s.name as subscription_name, s.enabled from webhook_deliveries d join webhook_subscriptions s on s.id = d.subscription_id where {' and '.join(where)}", args).fetchall()
        ready = [r for r in rows if r["enabled"]]
        stamp = iso(now())
        c.executemany("update webhook_deliveries set status = 'pending', attempts = 0, next_attempt_at = ?, updated_at = ? where id = ?", [(stamp, stamp, r["id"]) for r in ready])
    if ready:
        ensure_worker()
        wake()
    return ([{"id": r["id"], "subscription_id": r["subscription_id"], "subscription_name": r["subscription_name"], "event": r["event"]} for r in ready], len(rows) - len(ready))


def discard(delivery_id: str) -> dict[str, Any]:
    d = get_delivery(delivery_id)
    if d["status"] != "dead":
        raise WebhookError("Only dead letters can be discarded", 409)
    with _db() as c:
        c.execute("delete from webhook_deliveries where id = ?", (delivery_id,))
    return d


# ---------------------------------------------------------------- stats

def queue_stats() -> dict[str, Any]:
    """Counts for the health snapshot: queued, retrying and dead deliveries and how long the oldest waiting one has waited."""
    with _db() as c:
        counts = {r["status"]: r["n"] for r in c.execute("select status, count(*) n from webhook_deliveries where test = 0 and status in ('pending','retrying','dead') group by status")}
        oldest = c.execute("select min(created_at) m from webhook_deliveries where status in ('pending','retrying') and test = 0").fetchone()["m"]
    age = max(0.0, (now() - datetime.fromisoformat(oldest.replace("Z", "+00:00"))).total_seconds()) if oldest else None
    return {"pending": counts.get("pending", 0), "retrying": counts.get("retrying", 0), "dead": counts.get("dead", 0), "oldest_pending_age_seconds": age}


def stats() -> dict[str, Any]:
    with _db() as c:
        subs = [{"id": r["id"], "name": r["name"], "enabled": bool(r["enabled"]), "last_status": r["last_status"], "last_attempt_at": r["last_attempt_at"],
                 "last_success_at": r["last_success_at"], "queued": r["queued"], "dead": r["dead"]} for r in c.execute(_SUB_COUNTS + " order by lower(s.name)")]
    return {**queue_stats(), "subscriptions": subs, "worker_running": bool(_worker and _worker.is_alive())}


def register_hooks() -> None:
    """Subscribe to the audit trail (idempotent, touches no database). The notify hook is a direct call in `app.notify.service`."""
    settings_store.add_audit_listener(on_audit)


def start() -> None:
    """Register the hooks and start the delivery worker (idempotent). Called from the app lifespan so a queue left by a restart resumes;
    the hooks and the worker also start lazily, on the first import of the router and the first queued event."""
    register_hooks()
    ensure_worker()
