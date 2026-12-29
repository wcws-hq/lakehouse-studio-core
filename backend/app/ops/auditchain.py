# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Audit trail integrity, export, forwarding and retention.

Integrity: every audit row stores `prev_hash` (the previous row's `row_hash`) and `row_hash` = SHA-256 over `prev_hash` and the row's own fields
(`stores/settings.py::audit_hash`). `verify()` walks the table in id order and reports the first rows that were edited (their hash no longer
matches), the places where rows were removed or inserted (a row's `prev_hash` is not its predecessor's `row_hash`), and rows without a hash after
the chain started. Rows written before the chain existed have no hash and are counted as `legacy`. After a retention purge the oldest remaining
row links to a row that no longer exists; that start is accepted when it matches the `last_hash` of an `audit.purge` entry. The chain is
tamper-EVIDENT, not tamper-proof: someone who can rewrite the whole database file can rebuild every hash, so ship rows to storage you cannot edit
(forwarding below) and compare `head_hash`.

Forwarding (`kv` key `audit_forward`): a background thread sends new rows (cursor = last forwarded id, survives restarts) to a file under
`<data root>/ops/audit-export/` (one file per day, owner-only) or to an HTTPS endpoint (NDJSON batches signed with HMAC-SHA256 like outbound
webhooks, delivered through `app.netsafe`), as NDJSON or as syslog (RFC 5424) lines.
The same thread re-verifies the chain once a day and applies the automatic retention purge when it is switched on.
"""
import hashlib
import hmac
import json
import logging
import os
import socket
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app import diagnostics, netsafe, workers
from app.git.vault import Vault
from app.paths import data_dir, env_slug
from app.stores import ops as store
from app.stores import settings

log = logging.getLogger("uvicorn.error")
vault = Vault("ops")
EXPORT_COLUMNS = ["id", "ts", "actor", "actor_id", "action", "target_type", "target_id", "target_name", "outcome", "trace_id", "details", "prev_hash", "row_hash"]
VERIFY_INTERVAL = 24 * 3600
FORWARD_TICK = 5.0
FORWARD_BATCH = 200
FORMATS = ("ndjson", "syslog")
SYSTEM = {"username": "system", "id": None}
_lock = threading.Lock()


# ---------------------------------------------------------------- verification

def verify() -> dict[str, Any]:
    """Walk the whole table and check the chain. Stores the result (`kv` key `audit_verify`) so the operations page can show it."""
    started = time.time()
    rows = chained = legacy = 0
    bad: list[dict[str, Any]] = []
    prev_row_hash: str | None = None
    first_id = last_id = None
    purge_anchors = set()
    head = first_prev = None
    for r in settings.iter_audit():
        rows += 1
        first_id = first_id if first_id is not None else r["id"]
        last_id = r["id"]
        if r["action"] == "audit.purge" and r["details"]:
            try:
                anchor = json.loads(r["details"]).get("last_hash")
            except ValueError:
                anchor = None
            if anchor:
                purge_anchors.add(anchor)
        if r["row_hash"] is None:
            if chained:
                bad.append({"id": r["id"], "reason": "no hash after the chain started"})
            else:
                legacy += 1
            continue
        expected = settings.audit_hash(r["prev_hash"] or "", r["ts"], r["actor"], r["actor_id"], r["action"], r["target_type"], r["target_id"], r["target_name"],
                                       r["details"], r["outcome"], r["trace_id"])
        if expected != r["row_hash"]:
            bad.append({"id": r["id"], "reason": "row content does not match its hash (edited)"})
        if not chained:
            first_prev = r["prev_hash"] or ""
        elif (r["prev_hash"] or "") != (prev_row_hash or ""):
            bad.append({"id": r["id"], "reason": "link to the previous row is broken (rows removed or inserted before this one)"})
        chained += 1
        prev_row_hash = r["row_hash"]
        head = r["row_hash"]
    start_anchored = first_prev in (None, "") or first_prev in purge_anchors  # a purge entry comes after the rows it removed, so this is judged at the end
    result = {"ok": not bad and start_anchored, "rows": rows, "chained": chained, "legacy": legacy, "first_id": first_id, "last_id": last_id, "head_hash": head,
              "start_anchored": start_anchored, "bad": bad[:20], "bad_count": len(bad), "checked_at": _now(), "duration_ms": round((time.time() - started) * 1000)}
    store.kv_set("audit_verify", result)
    return result


def status() -> dict[str, Any]:
    """The last stored verification, or ok=None when the chain was never verified."""
    saved = store.kv_get("audit_verify")
    return saved or {"ok": None, "rows": None, "checked_at": None}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- export

def row_values(r: Any) -> list[Any]:
    return [r[c] for c in EXPORT_COLUMNS]


def row_json(r: Any) -> dict[str, Any]:
    out = {c: r[c] for c in EXPORT_COLUMNS}
    out["details"] = json.loads(r["details"]) if r["details"] else None
    return out


def export_rows(filters: dict[str, Any], limit: int) -> Iterator[Any]:
    """Rows matching `filters` (actor, action, q, outcome, since, until), oldest first, at most `limit`."""
    n = 0
    for r in settings.iter_audit(**{k: v for k, v in filters.items() if v}):
        if n >= limit:
            return
        n += 1
        yield r


# ---------------------------------------------------------------- forwarding

def forward_config() -> dict[str, Any]:
    cfg = {"enabled": False, "kind": "file", "format": "ndjson", "file_name": "audit", "url": "", "cursor": 0, "sent": 0, "last_ok_at": None, "last_error": None}
    cfg.update(store.kv_get("audit_forward", {}) or {})
    return cfg


def public_forward(cfg: dict[str, Any]) -> dict[str, Any]:
    cfg = {k: v for k, v in cfg.items() if k != "secret"}
    return {**cfg, "secret_set": bool(store.kv_get("audit_forward_secret")), "directory": str(_dir()), "head_id": _head_id()}


def _head_id() -> int:
    with settings._db() as c:  # noqa: SLF001 - the newest id needs a direct query
        return c.execute("select coalesce(max(id), 0) m from audit").fetchone()["m"]


def set_forward(values: dict[str, Any], by: dict[str, Any]) -> dict[str, Any]:
    cur = forward_config()
    new = dict(cur)
    for key in ("enabled", "kind", "format", "file_name", "url"):
        if key in values and values[key] is not None:
            new[key] = values[key]
    if new["kind"] not in ("file", "webhook"):
        raise ValueError("Forward to a file or a webhook")
    if new["format"] not in FORMATS:
        raise ValueError("Format must be ndjson or syslog")
    name = str(new["file_name"]).strip()
    if not name or len(name) > 60 or not all(ch.isalnum() or ch in "-_" for ch in name):
        raise ValueError("The file name prefix may hold letters, digits, dashes and underscores (up to 60)")
    new["file_name"] = name
    if new["kind"] == "webhook":
        if not str(new["url"]).strip():
            raise ValueError("Enter the address to send audit rows to")
        try:
            netsafe.check_url(str(new["url"]))
        except netsafe.UnsafeTarget as e:
            raise ValueError(str(e)) from e
        new["url"] = str(new["url"]).strip()
    if new["enabled"] and not cur["enabled"]:
        new["cursor"] = _head_id() if values.get("from_now", True) else 0  # a sink starts at the present unless the admin asks for the whole history
    if values.get("rotate_secret") or (new["kind"] == "webhook" and not store.kv_get("audit_forward_secret")):
        secret = uuid.uuid4().hex + uuid.uuid4().hex
        store.kv_set("audit_forward_secret", vault.encrypt({"secret": secret}))
        new["new_secret"] = secret
    stored = {k: v for k, v in new.items() if k != "new_secret"}
    store.kv_set("audit_forward", stored)
    settings.record_audit(by["username"], "audit.forward.update", "audit", details={"enabled": new["enabled"], "kind": new["kind"], "format": new["format"],
                                                                                    "url_host": _host(new["url"]), "rotated_secret": "new_secret" in new}, actor_id=by["id"])
    return {**public_forward(stored), **({"new_secret": new["new_secret"]} if "new_secret" in new else {})}


def _host(url: str) -> str | None:
    from urllib.parse import urlsplit

    return urlsplit(url).hostname if url else None


def _dir() -> Path:
    d = data_dir("ops") / "audit-export"
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o700)
    return d


def _line(r: Any, fmt: str) -> str:
    body = json.dumps(row_json(r), separators=(",", ":"), ensure_ascii=True)  # U+2028, U+2029 and U+0085 would split a line for readers that treat them as breaks
    if fmt == "ndjson":
        return body
    severity = 4 if r["outcome"] != "success" else 5  # warning for denied or failed, notice otherwise; facility 13 (log audit)
    return f"<{13 * 8 + severity}>1 {r['ts']} {socket.gethostname()} lakehouse-studio {os.getpid()} AUDIT [env@lakehouse slug=\"{env_slug() or 'default'}\"] {body}"


def _send_file(cfg: dict[str, Any], rows: list[Any]) -> None:
    path = _dir() / f"{cfg['file_name']}-{datetime.now(timezone.utc).strftime('%Y%m%d')}.{'log' if cfg['format'] == 'syslog' else 'ndjson'}"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(_line(r, cfg["format"]) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _send_webhook(cfg: dict[str, Any], rows: list[Any]) -> None:
    secret = vault.decrypt(store.kv_get("audit_forward_secret") or "").get("secret", "")
    body = ("\n".join(_line(r, cfg["format"]) for r in rows) + "\n").encode()
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    res = netsafe.fetch(cfg["url"], method="POST", body=body, timeout=10.0, total_seconds=20.0, max_bytes=64 * 1024, max_redirects=0,
                        headers={"Content-Type": "application/x-ndjson" if cfg["format"] == "ndjson" else "text/plain", "User-Agent": "LakehouseStudio-Audit/1",
                                 "X-Lakehouse-Timestamp": ts, "X-Lakehouse-Signature": f"v1={sig}", "X-Lakehouse-Rows": str(len(rows))})
    if not 200 <= res.status < 300:
        raise RuntimeError(f"the receiver answered {res.status}")


def forward_once() -> int:
    """Send one batch of rows after the cursor. Returns how many were sent (0 when idle, disabled or failing)."""
    with _lock:
        cfg = forward_config()
        if not cfg["enabled"]:
            return 0
        rows = []
        for r in settings.iter_audit(after_id=cfg["cursor"], batch=FORWARD_BATCH):
            rows.append(r)
            if len(rows) >= FORWARD_BATCH:
                break
        if not rows:
            return 0
        try:
            (_send_file if cfg["kind"] == "file" else _send_webhook)(cfg, rows)
        except Exception as e:  # noqa: BLE001 - keep the cursor; the next tick retries the same rows
            diagnostics.capture("background", e, source="scheduler:ops-audit-forward", group="audit-forward", context={"kind": cfg["kind"]})
            cfg.update(last_error=str(e)[:300])
            store.kv_set("audit_forward", cfg)
            log.warning("audit forwarding failed: %s", e)
            return 0
        cfg.update(cursor=rows[-1]["id"], sent=cfg["sent"] + len(rows), last_ok_at=_now(), last_error=None)
        diagnostics.succeeded("scheduler:ops-audit-forward", "audit-forward")
        store.kv_set("audit_forward", cfg)
        return len(rows)


# ---------------------------------------------------------------- retention

def retention() -> dict[str, Any]:
    saved = store.kv_get("audit_retention", {}) or {}
    return {"days": settings.get_setting("audit_retention_days"), "auto_purge": bool(saved.get("auto_purge")), "last_purge_at": saved.get("last_purge_at"),
            "last_deleted": saved.get("last_deleted")}


def set_retention(days: int, auto_purge: bool, by: dict[str, Any]) -> dict[str, Any]:
    before = retention()
    _values, _changes = settings.update_settings({"audit_retention_days": days})
    saved = store.kv_get("audit_retention", {}) or {}
    store.kv_set("audit_retention", {**saved, "auto_purge": auto_purge})
    settings.record_audit(by["username"], "audit.retention.update", "audit", details={"days": {"from": before["days"], "to": days},
                                                                                       "auto_purge": {"from": before["auto_purge"], "to": auto_purge}}, actor_id=by["id"])
    return retention()


def auto_purge() -> int | None:
    saved = store.kv_get("audit_retention", {}) or {}
    if not saved.get("auto_purge"):
        return None
    last = saved.get("last_purge_at")
    if last and time.time() - datetime.fromisoformat(last).timestamp() < VERIFY_INTERVAL:
        return None
    cutoff = settings.audit_cutoff(settings.get_setting("audit_retention_days"))
    deleted = settings.purge_audit(cutoff, SYSTEM)
    store.kv_set("audit_retention", {**saved, "last_purge_at": _now(), "last_deleted": deleted})
    return deleted


# ---------------------------------------------------------------- worker

_started = False


def _loop() -> None:
    last_verify = 0.0
    saved = store.kv_get("audit_verify")
    if saved and saved.get("checked_at"):
        last_verify = datetime.fromisoformat(saved["checked_at"]).timestamp()
    while True:
        time.sleep(FORWARD_TICK)
        try:
            while forward_once() == FORWARD_BATCH:  # catch up quickly after downtime
                pass
            if time.time() - last_verify >= VERIFY_INTERVAL:
                last_verify = time.time()
                auto_purge()
                verify()
        except Exception:  # noqa: BLE001
            log.exception("audit worker pass failed")


def start() -> None:
    """Start the forwarding, daily verification and retention thread (idempotent). Called from the app's lifespan."""
    global _started
    if _started or not workers.is_primary():
        return
    _started = True
    threading.Thread(target=_loop, name="ops-audit-forward", daemon=True).start()
