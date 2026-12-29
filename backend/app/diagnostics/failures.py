# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Server-side capture: turns an exception (or a message) and the request it happened in into an occurrence and hands it to the sink.

`capture(kind, error, source=..., ...)` is the one call every failure point makes. It never raises and never blocks. What is stored: the exception type, a
scrubbed message (never the text of SQL, documents or AI content: see `safe_message`), the stack as file, function and line of each frame (local variable
values are never read), the route TEMPLATE, status, duration, the user id, name and role, the trace and request ids, the environment and release.
"""
import hashlib
import logging
import re
import time
import traceback
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.diagnostics import context as context_mod
from app.diagnostics import db, scrub
from app.diagnostics import settings as cfg
from app.diagnostics.sink import sink as sink_for
from app.paths import BACKEND_ROOT, env_slug

log = logging.getLogger(__name__)

APP_ROOT = BACKEND_ROOT / "app"
MAX_FRAMES = 40
KINDS = ("server", "background", "client")
LEVELS = ("error", "warning")
MARK = "_lh_diag"
_WITHHELD_PREFIXES = ("app.ai", "app.aiprotect", "litellm", "openai", "anthropic", "app.docintel", "app.vector")
_DB_MODULES = ("sqlite3", "duckdb", "psycopg", "psycopg2", "sqlglot", "sqlalchemy", "pyarrow", "deltalake", "app.engines", "app.lake", "chdb")


@lru_cache(maxsize=1)
def release() -> str:
    """`LAKEHOUSE_RELEASE` when set, else the version of backend/pyproject.toml, else `dev`."""
    import os

    value = os.environ.get("LAKEHOUSE_RELEASE", "").strip()
    if value:
        return scrub.text(value, 64)
    try:
        m = re.search(r'^version\s*=\s*"([^"]+)"', (BACKEND_ROOT / "pyproject.toml").read_text(), re.M)
        return m.group(1) if m else "dev"
    except OSError:
        return "dev"


def environment_name() -> str:
    return env_slug() or "default"


def _relative(filename: str) -> tuple[str, bool]:
    p = filename.replace("\\", "/")
    if "/site-packages/" in p:
        return p.split("/site-packages/", 1)[1], False
    try:
        return str(Path(filename).resolve().relative_to(BACKEND_ROOT)), True
    except (ValueError, OSError):
        parts = p.split("/")
        return "/".join(parts[-3:]), False


def frames_of(exc: BaseException) -> list[dict[str, Any]]:
    """The stack of `exc` from outermost to innermost call: file (relative to backend/ or to site-packages), function, line and whether it is the application's own code."""
    out = []
    for f in traceback.extract_tb(exc.__traceback__)[-MAX_FRAMES:]:
        file, app = _relative(f.filename)
        out.append({"file": file[:200], "function": f.name[:100], "line": f.lineno, "col": None, "app": app and not file.startswith("app/diagnostics/")})  # the catching layer is not where the failure is
    return out


def safe_message(exc: BaseException) -> str:
    """The exception message without anything that could be content: AI messages are withheld, database messages keep only their first line with quoted values and
    numbers removed, everything else is scrubbed and cut to 500 characters."""
    module = type(exc).__module__ or ""
    text = str(exc)
    if module.startswith(_WITHHELD_PREFIXES) or any(c.__module__.startswith(_WITHHELD_PREFIXES) for c in type(exc).__mro__[:-1]):
        return "[message withheld: may contain AI or document content]"
    if module.startswith(_DB_MODULES) or any(c.__module__.startswith(_DB_MODULES) for c in type(exc).__mro__[:-1]):
        return scrub.template(text.split("\n", 1)[0])[:160]
    return scrub.text(text, 500)


def type_name(exc: BaseException) -> str:
    cls = type(exc)
    return cls.__qualname__ if cls.__module__ in ("builtins", "app", "__main__") else f"{cls.__module__}.{cls.__qualname__}"


def _frame_key(frames: list[dict[str, Any]]) -> str:
    app = [f for f in frames if f["app"]] or frames
    return ";".join(f"{f['file']}:{f['function']}" for f in app[-3:])


def _sha(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8", "replace")).hexdigest()


def _roles(user_id: str | None) -> str | None:
    if not user_id:
        return None
    try:
        from app.auth import rbac

        return ", ".join(r["name"] for r in rbac.roles_of(user_id))[:120] or None
    except Exception:  # noqa: BLE001 - a role lookup must never hide the error being recorded
        return None


def now_ms() -> int:
    return int(time.time() * 1000)


def should_forward(level: str) -> bool:
    f = cfg.get().forwarder
    return bool(f.enabled and f.dsn_set and (level == "error" or f.min_level == "warning"))


def build(kind: str, error: BaseException | str, *, source: str, route: str | None, method: str | None, status: int | None, user_id: str | None, username: str | None,
          role: str | None, trace_id: str | None, request_id: str | None, environment_name: str, duration_ms: float | None, group: str | None, level: str,
          extra: dict[str, Any] | None, ip: str | None, token_id: str | None) -> dict[str, Any]:
    """The occurrence record for one failure (see `capture`)."""
    kind = kind if kind in KINDS else "server"
    if isinstance(error, BaseException):
        frames = frames_of(error)
        tname = type_name(error)
        message = safe_message(error)
        fp = _sha(kind, source, tname, _frame_key(frames), route or "") if kind == "server" else _sha(kind, source, tname, _frame_key(frames))
        title = f"{tname.rsplit('.', 1)[-1]}: {message.split(chr(10), 1)[0][:140]}".rstrip(": ")
        detail = tname
    else:
        frames = []
        message = scrub.text(error, 500)
        fp = _sha(kind, source, scrub.template(message))
        title = message.split("\n", 1)[0][:160] or source
        detail = "message"
    top = next((f for f in reversed(frames) if f["app"]), None)
    culprit = f"{method} {route}" if kind == "server" and route else (f"{source} in {top['function']}" if top else source)
    ip_hash = db.hash_ip(ip) if ip else None
    rec = {"ts": now_ms(), "type": kind, "source": source[:80], "level": level if level in LEVELS else "error", "fingerprint": fp, "title": scrub.text(title, 200),
           "culprit": scrub.text(culprit, 200), "trace_id": trace_id, "request_id": request_id, "user_id": user_id, "username": username,
           "role": role or _roles(user_id), "environment": environment_name, "release": release(), "route": route, "method": method, "status": status,
           "duration_ms": duration_ms, "message": message, "stack": frames,
           "request": {"method": method, "route": route, "status": status, "duration_ms": duration_ms, "client_ip_hash": ip_hash, "token_id": token_id,
                       "ip": ip if cfg.get().activity.store_raw_ip else None},
           "context": scrub.obj(extra or {}), "type_detail": detail, "group": group, "ip_hash": ip_hash}
    if should_forward(rec["level"]):
        rec["_forward"] = True
    return rec


def capture(kind: str, error: BaseException | str, *, source: str, route: str | None = None, method: str | None = None, status: int | None = None,
            principal: dict[str, Any] | None = None, user_id: str | None = None, username: str | None = None, role: str | None = None,
            trace_id: str | None = None, request_id: str | None = None, environment: str | None = None, duration_ms: float | None = None,
            group: str | None = None, level: str = "error", context: dict[str, Any] | None = None) -> None:
    """Record one failure. Never raises, never blocks (see the module docstring). `context` holds small ids and names only, never content."""
    try:
        if not cfg.get().enabled:
            return
        info = context_mod.current()
        if principal is not None:
            user_id, username = user_id or principal.get("id"), username or principal.get("username")
        ip = token_id = None
        if info is not None:
            info.captured = True
            user_id, username = user_id or info.user_id, username or info.username
            route = route or info.route or context_mod.normalize_path(info.path)
            method = method or info.method
            trace_id, request_id = trace_id or info.trace_id, request_id or info.request_id
            ip, token_id = info.ip, info.token_id
        if trace_id is None or request_id is None:
            from app.ops import tracing

            trace_id = trace_id or tracing.current_trace_id()
            request_id = request_id or tracing.request_id()
        rec = build(kind, error, source=source, route=route, method=method, status=status, user_id=user_id, username=username, role=role, trace_id=trace_id,
                    request_id=request_id, environment_name=environment or environment_name(), duration_ms=duration_ms, group=group, level=level, extra=context,
                    ip=ip, token_id=token_id)
        if isinstance(error, BaseException):
            try:
                setattr(error, MARK, True)  # the logging hook and the exception hooks skip an exception that was recorded here
            except Exception:  # noqa: BLE001 - some exception types refuse new attributes
                pass
        sink_for().occurrence(rec)
    except Exception:  # noqa: BLE001 - diagnostics must never become a new failure
        log.debug("diagnostics capture failed", exc_info=True)


def capture_to(path: Path, kind: str, error: BaseException | str, *, source: str, environment: str, route: str | None = None, method: str | None = None,
               status: int | None = None, trace_id: str | None = None, request_id: str | None = None, duration_ms: float | None = None, ip: str | None = None,
               user_id: str | None = None, username: str | None = None) -> None:
    """Capture into another environment's database (the control-plane proxy writes to the environment it was serving). Never raises."""
    try:
        rec = build(kind, error, source=source, route=route, method=method, status=status, user_id=user_id, username=username, role=None, trace_id=trace_id,
                    request_id=request_id, environment_name=environment, duration_ms=duration_ms, group=None, level="error", extra=None, ip=ip, token_id=None)
        rec.pop("_forward", None)
        sink_for(path).occurrence(rec)
    except Exception:  # noqa: BLE001
        log.debug("diagnostics capture_to failed", exc_info=True)


def unhandled(exc: BaseException, info: "context_mod.RequestInfo | None") -> None:
    """The one hook for an exception that escaped a route: logged with its traceback (the instance log is what trace lookup reads) and captured, once."""
    if getattr(exc, MARK, False):
        return
    capture("server", exc, source="api", status=500, duration_ms=(time.perf_counter() - info.started) * 1000 if info else None)
    log.error("unhandled exception in %s %s (trace %s, request %s)", info.method if info else "?", info.path if info else "?", info.trace_id if info else None,
              info.request_id if info else None, exc_info=(type(exc), exc, exc.__traceback__))


def succeeded(source: str, group: str) -> None:
    """A background unit (a job, a pipeline) finished well: its failure streak starts over."""
    try:
        sink_for().succeeded_later(source, group)
    except Exception:  # noqa: BLE001
        pass


def stack_text(frames: list[dict[str, Any]]) -> str:
    return "\n".join(f"  {'*' if f.get('app') else ' '} {f.get('file')}:{f.get('line')} in {f.get('function')}" for f in frames)
