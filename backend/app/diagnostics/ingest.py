# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Browser events: validation, rate limiting, scrubbing and conversion into occurrences, page views and UX-trail rows.

Nothing from the body is trusted: the user is the session's (never a field of the body), every string is scrubbed again here, event types, sizes and counts
are capped, and a person who floods the endpoint is limited on their own bucket without touching anyone else's.
"""
import hashlib
import re
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from app.diagnostics import failures as cap
from app.diagnostics import context, db, scrub
from app.diagnostics import settings as cfg
from app.diagnostics import store
from app.diagnostics.sink import sink as sink_for

MAX_EVENTS = 50
MAX_BODY = 128 * 1024
SESSION = re.compile(r"^[A-Za-z0-9_\-]{8,40}$")
EVENT_ID = re.compile(r"^[A-Za-z0-9_\-]{8,40}$")
TRACE_ID = re.compile(r"^[0-9a-fA-F]{32}$")
REQUEST_ID = re.compile(r"^[A-Za-z0-9._\-]{8,64}$")
TYPES = {"error", "unhandledrejection", "boundary", "console", "api_error", "network", "timeout", "csp", "longtask", "slow_api", "webgl", "pageview", "action"}
ANONYMOUS_TYPES = {"error", "unhandledrejection", "boundary", "csp", "webgl"}
WARNING_TYPES = {"longtask", "slow_api"}
CRUMB_TYPES = {"nav", "click", "key", "api", "toast", "dialog", "flag", "console"}
EVENTS_PER_MINUTE = 120
REQUESTS_PER_MINUTE = 30
ANON_EVENTS_PER_MINUTE = 20
ANON_REQUESTS_PER_MINUTE = 10
ANON_GLOBAL_EVENTS_PER_MINUTE = 300
_EXTENSION = re.compile(r"^(?:chrome|moz|safari|safari-web)-extension:", re.I)
_CHROME = re.compile(r"^\s*at (?:(?P<fn>.+?) \()?(?P<url>(?:[a-z][a-z0-9+.\-]*:)?[^\s)]*?):(?P<line>\d+):(?P<col>\d+)\)?\s*$", re.I)
_GECKO = re.compile(r"^(?P<fn>[^@\s]*)@(?P<url>\S+?):(?P<line>\d+):(?P<col>\d+)\s*$")
_HASHED = re.compile(r"[A-Za-z0-9_\-~]{8,}")


class Limiter:
    """Token buckets per key: `take(key, n)` returns how many of `n` units may pass now. Bounded: the oldest keys are forgotten."""

    def __init__(self, per_minute: int, burst: int | None = None, max_keys: int = 20000) -> None:
        self.rate, self.burst, self.max_keys = per_minute / 60.0, float(burst or per_minute), max_keys
        self._buckets: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def take(self, key: str, n: int = 1, per_minute: int | None = None) -> int:
        now = time.monotonic()
        rate, burst = (per_minute / 60.0, float(per_minute)) if per_minute else (self.rate, self.burst)
        with self._lock:
            b = self._buckets.get(key)
            if b is None:
                if len(self._buckets) >= self.max_keys:
                    self._buckets.pop(next(iter(self._buckets)))
                b = self._buckets[key] = [burst, now]
            b[0] = min(burst, b[0] + (now - b[1]) * rate)
            b[1] = now
            allowed = min(n, int(b[0]))
            b[0] -= allowed
            return allowed

    def wait_seconds(self, key: str, per_minute: int | None = None) -> int:
        rate = (per_minute / 60.0) if per_minute else self.rate
        b = self._buckets.get(key)
        return 1 if b is None or rate <= 0 else max(1, int((1.0 - b[0]) / rate) + 1)


user_requests = Limiter(REQUESTS_PER_MINUTE)
user_events = Limiter(EVENTS_PER_MINUTE)
anon_requests = Limiter(ANON_REQUESTS_PER_MINUTE)
anon_events = Limiter(ANON_EVENTS_PER_MINUTE)
anon_global = Limiter(ANON_GLOBAL_EVENTS_PER_MINUTE, max_keys=1)


def _norm_file(path: str) -> str:
    return "/".join(_HASHED.sub(lambda m: "*" if any(c.isdigit() for c in m.group(0)) and len(m.group(0)) >= 8 else m.group(0), seg) for seg in path.split("/"))[:160]


def parse_stack(text: str) -> list[dict[str, Any]]:
    """Frames of a browser stack (Chrome `at fn (url:l:c)` and Firefox or Safari `fn@url:l:c`), without origin, query or bundle hashes; extension frames are dropped."""
    frames: list[dict[str, Any]] = []
    for line in text.splitlines()[:80]:
        m = _CHROME.match(line) or _GECKO.match(line.strip())
        if not m or _EXTENSION.match(m.group("url")):
            continue
        try:
            path = urlsplit(m.group("url")).path or m.group("url")
        except ValueError:
            continue
        frames.append({"file": _norm_file(path), "function": scrub.text(m.groupdict().get("fn") or "<anonymous>", 80), "line": int(m.group("line")), "col": int(m.group("col")),
                       "app": not path.startswith(("/_next/static/chunks/node_modules", "/node_modules"))})
        if len(frames) >= 40:
            break
    return frames


def _s(value: Any, limit: int, allowed: list[str]) -> str:
    return scrub.text(value if isinstance(value, str) else "", limit, allowed) if value else ""


def _num(value: Any, lo: float, hi: float) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and lo <= value <= hi else None


def _breadcrumbs(value: Any, allowed: list[str]) -> list[dict[str, Any]]:
    out = []
    for b in (value if isinstance(value, list) else [])[-50:]:
        if not isinstance(b, dict):
            continue
        kind = b.get("type") if b.get("type") in CRUMB_TYPES else "console"
        crumb: dict[str, Any] = {"ts": _num(b.get("ts"), 0, 4e12) or 0, "type": kind, "message": _s(b.get("message"), 200, allowed)}
        data = b.get("data")
        if isinstance(data, dict):
            d: dict[str, Any] = {}
            if isinstance(data.get("method"), str):
                d["method"] = data["method"][:10].upper()
            if isinstance(data.get("route"), str):
                d["route"] = _s(data["route"], 120, allowed)
            status, dur = _num(data.get("status"), 0, 999), _num(data.get("duration_ms"), 0, 1e7)
            if status is not None:
                d["status"] = int(status)
            if dur is not None:
                d["duration_ms"] = round(dur, 1)
            if isinstance(data.get("trace_id"), str) and TRACE_ID.match(data["trace_id"]):
                d["trace_id"] = data["trace_id"]
            crumb["data"] = d
        out.append(crumb)
    return out


def _extra(value: Any, allowed: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(value, dict):
        for k, v in list(value.items())[:12]:
            if isinstance(k, str) and re.fullmatch(r"[a-z_]{1,30}", k):
                out[k] = _s(v, 160, allowed) if isinstance(v, str) else (v if isinstance(v, (int, float)) and not isinstance(v, bool) else None)
    return {k: v for k, v in out.items() if v is not None}


def _fingerprint(etype: str, message: str, frames: list[dict[str, Any]], api: dict[str, Any] | None, route: str, extra: dict[str, Any]) -> str:
    top = ";".join(f"{f['file']}:{f['function']}" for f in (frames[:3] if frames else []))
    if etype in ("api_error", "network", "timeout", "slow_api") and api:
        key = f"{etype}|{api.get('method')}|{api.get('route')}|{api.get('status') if etype == 'api_error' else ''}"
    elif etype == "csp":
        key = f"csp|{extra.get('directive', '')}|{urlsplit(str(extra.get('blocked', ''))).hostname or extra.get('blocked', '')}"
    elif etype == "longtask":
        key = f"longtask|{route}"
    else:
        key = f"{etype}|{scrub.template(message)}|{top}|{extra.get('component', '') if etype in ('boundary', 'webgl') else ''}"
    return hashlib.sha1(("client|" + key).encode("utf-8", "replace")).hexdigest()


def _title(etype: str, message: str, api: dict[str, Any] | None, route: str) -> str:
    if etype in ("api_error", "network", "timeout", "slow_api") and api:
        what = {"api_error": f"HTTP {api.get('status')}", "network": "network failure", "timeout": "timeout", "slow_api": "slow response"}[etype]
        return f"{what}: {api.get('method')} {api.get('route')}"
    if etype == "longtask":
        return f"Long task on {route}"
    return (message.split("\n", 1)[0] or etype)[:200]


def _event(e: dict[str, Any], *, user: dict[str, Any] | None, session: str, ip_hash: str | None, allowed: list[str], settings: cfg.Settings) -> dict[str, Any] | None:
    etype = e.get("type")
    eid = e.get("id")
    if etype not in TYPES or not isinstance(eid, str) or not EVENT_ID.match(eid):
        return None
    now = cap.now_ms()
    ts = _num(e.get("ts"), 0, 4e12)
    ts = int(ts) if ts is not None and now - 7 * 86_400_000 <= ts <= now + 3_600_000 else now
    route = context.normalize_path(_s(e.get("route"), 160, allowed), ":id") or "/"
    if not route.startswith("/"):
        route = "/"
    base = {"ts": ts, "user_id": user["id"] if user else None, "username": user["username"] if user else None, "session_id": session, "environment": cap.environment_name(),
            "ip_hash": ip_hash, "event_id": f"{user['id'] if user else 'anon'}:{eid}", "route": route}
    if etype in ("pageview", "action"):
        return {**base, "kind": etype}
    message = _s(e.get("message"), scrub.MAX_TEXT, allowed) or etype
    stack_text = e.get("stack") if isinstance(e.get("stack"), str) else ""
    frames = parse_stack(stack_text[:8000]) if stack_text else []
    api = None
    if isinstance(e.get("api"), dict):
        a = e["api"]
        api = {"method": str(a.get("method") or "GET")[:10].upper(), "route": context.normalize_path(_s(a.get("route"), 160, allowed), ":id"), "status": int(_num(a.get("status"), 0, 999) or 0),
               "duration_ms": _num(a.get("duration_ms"), 0, 1e7)}
    extra = _extra(e.get("extra"), allowed)
    level = "warning" if etype in WARNING_TYPES or e.get("level") == "warning" else "error"
    if etype == "api_error" and api and api["status"] and api["status"] < 500:
        level = "warning"
    trace = e.get("trace_id") if isinstance(e.get("trace_id"), str) and TRACE_ID.match(e["trace_id"]) else None
    request_id = e.get("request_id") if isinstance(e.get("request_id"), str) and REQUEST_ID.match(e["request_id"]) else None
    client = {"browser": _s(e.get("browser"), 40, allowed), "os": _s(e.get("os"), 40, allowed), "viewport": _s(e.get("viewport"), 20, allowed),
              "theme": _s(e.get("theme"), 12, allowed), "online": bool(e.get("online", True))}
    crumbs = _breadcrumbs(e.get("breadcrumbs"), allowed) if settings.client.breadcrumbs and user else []
    repeat = int(min(1000, max(1, _num(extra.get("count"), 1, 1e6) or 1) + (_num(extra.get("collapsed"), 0, 1e6) or 0)))  # the browser merged repeats of one error into this event
    return {**base, "kind": "occurrence", "type": "client", "repeat": repeat, "source": "browser", "level": level, "fingerprint": _fingerprint(etype, message, frames, api, route, extra),
            "title": scrub.text(_title(etype, message, api, route), 200), "culprit": scrub.text(api["route"] if api and api.get("route") else route, 200),
            "trace_id": trace, "request_id": request_id, "release": (lambda r: r if r and r != "unknown" else cap.release())(_s(e.get("release"), 64, allowed)), "method": api["method"] if api else None,
            "status": api["status"] if api else None, "duration_ms": (api or {}).get("duration_ms") or _num(extra.get("duration_ms"), 0, 1e7), "message": message,
            "stack": frames, "breadcrumbs": crumbs, "request": api or {}, "client": client, "context": extra, "type_detail": etype}


def process(body: Any, *, user: dict[str, Any] | None, ip: str | None) -> tuple[dict[str, Any], int]:
    """Handle one parsed POST body. Returns (response document, HTTP status). The user comes from the session only."""
    settings = cfg.get()
    ver = cfg.version()
    result: dict[str, Any] = {"accepted": 0, "dropped": 0, "reason": None, "retry_after": None, "config_version": ver}
    if not isinstance(body, dict) or not isinstance(body.get("events"), list):
        return {"detail": [{"type": "value_error", "loc": ["body", "events"], "msg": "events must be a list"}]}, 422
    session = body.get("session_id")
    if not isinstance(session, str) or not SESSION.match(session):
        return {"detail": [{"type": "value_error", "loc": ["body", "session_id"], "msg": "session_id must be 8 to 40 letters, digits, dashes or underscores"}]}, 422
    events = body["events"]
    if len(events) > MAX_EVENTS:
        return {"detail": [{"type": "value_error", "loc": ["body", "events"], "msg": f"send at most {MAX_EVENTS} events per request"}]}, 422
    n = len(events)
    if not settings.enabled or not settings.client.enabled or (user is None and not settings.client.anonymous):
        return {**result, "dropped": n, "reason": "disabled"}, 202
    if user is not None and store.opted_out(user["id"]) and settings.privacy.allow_user_opt_out:
        return {**result, "dropped": n, "reason": "opted_out"}, 202
    key = user["id"] if user else (ip or "unknown")
    req_limit, ev_limit = (user_requests, user_events) if user else (anon_requests, anon_events)
    if req_limit.take(key, 1) < 1:
        return {"detail": "Too many diagnostics requests. Try again shortly.", "code": "rate_limited", "retry_after": req_limit.wait_seconds(key)}, 429
    allowed_n = ev_limit.take(key, n)
    if user is None:
        allowed_n = anon_global.take("all", allowed_n)
    if allowed_n < n:
        result["reason"] = "rate_limited"
        result["retry_after"] = ev_limit.wait_seconds(key)
    ip_hash = db.hash_ip(ip)
    sink = sink_for()
    allowed = list(settings.privacy.query_keys_allowed)
    accepted = 0
    for raw in events[:allowed_n]:
        if not isinstance(raw, dict):
            continue
        if user is None and raw.get("type") not in ANONYMOUS_TYPES:
            continue
        rec = _event(raw, user=user, session=session, ip_hash=ip_hash, allowed=allowed, settings=settings)
        if rec is None:
            continue
        kind = rec.pop("kind")
        if kind == "occurrence":
            if rec["level"] == "warning" and not (settings.client.console_warn or rec["type_detail"] in WARNING_TYPES or rec["type_detail"] == "api_error"):
                continue
            if cap.should_forward(rec["level"]):
                rec["_forward"] = True
            sink.occurrence(rec)
        elif kind == "pageview":
            if not (settings.client.pageviews and user and settings.activity.enabled):
                continue
            sink.activity({"ts": rec["ts"], "kind": "pageview", "user_id": rec["user_id"], "username": rec["username"], "method": "VIEW", "route": rec["route"],
                           "session_id": session, "environment": rec["environment"], "ip_hash": ip_hash})
        elif kind == "action":
            if not (user and cfg.ux_active(user["id"])):
                continue
            sink.ux({"ts": rec["ts"], "user_id": user["id"], "username": user["username"], "session_id": session, "route": rec["route"],
                     "label": _s(raw.get("message"), 120, allowed)})
        accepted += 1
    result["accepted"] = accepted
    result["dropped"] = n - accepted
    return result, 202
