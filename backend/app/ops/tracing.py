# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""OpenTelemetry tracing, request ids and structured logging.

* A `TracerProvider` is always installed so every request has a trace id (returned as `X-Trace-Id`, stored in audit rows, shown in error toasts).
  Without an OTLP endpoint no span is exported: nothing leaves the process and no collector is needed.
* OTLP/HTTP export is switched on by `OTEL_EXPORTER_OTLP_ENDPOINT` (or `LAKEHOUSE_OTLP_ENDPOINT`) or by the telemetry setting of the operations page
  (`kv` key `telemetry`, per environment). The setting wins when it is set; changes apply at once, no restart.
* `span(name, **attributes)` wraps the interesting inner operations (engine statements, job tasks, gateway and MCP calls); the FastAPI
  instrumentor makes the request span they hang under.
* `LAKEHOUSE_LOG_FORMAT=json` writes one JSON object per log line with `request_id`, `trace_id` and the environment slug.
"""
import json
import logging
import os
import re
import secrets
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.trace import Status, StatusCode  # noqa: F401  (re-exported for hooks.py)

from app import netsafe
from app.paths import env_slug

log = logging.getLogger("uvicorn.error")
TRACE_HEADER = b"x-trace-id"
REQUEST_HEADER = b"x-request-id"
_REQUEST_ID_OK = re.compile(r"^[A-Za-z0-9._\-]{8,64}$")
_request_id: ContextVar[str | None] = ContextVar("ops_request_id", default=None)
_lock = threading.Lock()


# ---------------------------------------------------------------- provider and exporter

class _Switch(SpanProcessor):
    """The one processor the provider owns: forwards to the current OTLP batch processor, which the telemetry setting can replace at runtime."""

    def __init__(self) -> None:
        self.target: SpanProcessor | None = None

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        if self.target is not None:
            self.target.on_start(span, parent_context)

    def on_end(self, span: ReadableSpan) -> None:
        if self.target is not None:
            self.target.on_end(span)

    def shutdown(self) -> None:
        if self.target is not None:
            self.target.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self.target.force_flush(timeout_millis) if self.target is not None else True


_switch = _Switch()
_provider: TracerProvider | None = None
_state: dict[str, Any] = {"endpoint": None, "sample": 1.0, "last_error": None}


def _resource() -> Resource:
    return Resource.create({"service.name": "lakehouse-studio", "deployment.environment": env_slug() or "default"})


def provider() -> TracerProvider:
    global _provider
    with _lock:
        if _provider is None:
            _provider = TracerProvider(resource=_resource(), sampler=ParentBased(TraceIdRatioBased(1.0)))
            _provider.add_span_processor(_switch)
            trace.set_tracer_provider(_provider)
    return _provider


def tracer() -> trace.Tracer:
    return provider().get_tracer("lakehouse.ops")


def configured() -> dict[str, Any]:
    """The effective telemetry configuration: {endpoint, source (setting|env|none), sample_ratio, enabled}. The setting wins over the environment."""
    from app.stores import ops as store

    saved = store.kv_get("telemetry", {}) or {}
    env_endpoint = os.environ.get("LAKEHOUSE_OTLP_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or ""
    if "endpoint" in saved:
        endpoint, source = (saved["endpoint"] or ""), "setting"
    else:
        endpoint, source = env_endpoint, ("env" if env_endpoint else "none")
    return {"endpoint": endpoint, "source": source, "sample_ratio": float(saved.get("sample_ratio", 1.0)), "enabled": bool(endpoint),
            "env_endpoint": env_endpoint}


def apply_config() -> dict[str, Any]:
    """(Re)build the exporter from the effective configuration. Safe to call at start and after the setting changes."""
    cfg = configured()
    prov = provider()
    with _lock:
        if cfg["endpoint"] != _state["endpoint"] or cfg["sample_ratio"] != _state["sample"]:
            old, _switch.target = _switch.target, None
            if old is not None:
                try:
                    old.shutdown()
                except Exception:  # noqa: BLE001
                    log.exception("closing the previous OTLP exporter failed")
            _state.update(endpoint=cfg["endpoint"], sample=cfg["sample_ratio"], last_error=None)
            prov.sampler = ParentBased(TraceIdRatioBased(cfg["sample_ratio"]))
            if cfg["endpoint"]:
                try:
                    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

                    _switch.target = BatchSpanProcessor(OTLPSpanExporter(endpoint=_traces_url(cfg["endpoint"]), session=netsafe.requests_session(allow_private=True)))
                except Exception as e:  # noqa: BLE001 - a bad endpoint must not stop the API
                    _state["last_error"] = str(e)[:300]
                    log.warning("OTLP exporter not started: %s", e)
    return {**cfg, "last_error": _state["last_error"]}


def _traces_url(endpoint: str) -> str:
    base = endpoint.rstrip("/")
    return base if base.endswith("/v1/traces") else base + "/v1/traces"


def validate_endpoint(endpoint: str) -> str:
    """Normalised OTLP/HTTP base URL, or ValueError. A collector is usually on a private address, so private and loopback hosts pass; link-local, cloud metadata and other
    addresses `app.netsafe` never connects to are refused, here and on every connection the exporter makes."""
    from urllib.parse import urlsplit

    value = endpoint.strip()
    if not value:
        return ""
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Use an http:// or https:// address, for example http://localhost:4318")
    if parts.username or parts.password:
        raise ValueError("The address must not contain a user name or password; pass credentials with OTEL_EXPORTER_OTLP_HEADERS")
    try:
        netsafe.check_url(value, allow_private=True)
    except netsafe.Unresolvable:
        pass  # a name that does not resolve yet (a collector that starts later) is judged again at every connection
    except netsafe.UnsafeTarget as e:
        raise ValueError(str(e)) from None
    return value


def instrument(app: Any) -> None:
    """Install the FastAPI instrumentor. Call it last, after every `add_middleware`, so each other middleware runs inside the request span."""
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    apply_config()
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider(), excluded_urls="api/health,api/metrics")


# ---------------------------------------------------------------- spans

def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[trace.Span]:
    """A child span of the current one (a new trace outside a request, which is how a scheduled job task gets its id). Exceptions mark it as an error."""
    with tracer().start_as_current_span(name, attributes={k: v for k, v in attributes.items() if v is not None}) as s:
        try:
            yield s
        except BaseException as e:
            s.set_status(Status(StatusCode.ERROR, str(e)[:200]))
            s.record_exception(e)
            raise


# ---------------------------------------------------------------- request ids and the X-Trace-Id header

def request_id() -> str | None:
    return _request_id.get()


class RequestContextMiddleware:
    """Sets the request id (a valid inbound `X-Request-Id`, else a new one) and adds `X-Request-Id` and `X-Trace-Id` to every HTTP response.
    Must sit inside the OpenTelemetry middleware (add it before `instrument`), which is what makes the trace id available here."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        inbound = next((v.decode("latin-1") for k, v in scope["headers"] if k == REQUEST_HEADER), "")
        rid = inbound if _REQUEST_ID_OK.match(inbound) else secrets.token_hex(8)
        token = _request_id.set(rid)
        trace_id = current_trace_id()
        started, status = time.perf_counter(), [500]

        async def stamped(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                status[0] = message["status"]
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in (TRACE_HEADER, REQUEST_HEADER)]
                headers.append((REQUEST_HEADER, rid.encode()))
                if trace_id:
                    headers.append((TRACE_HEADER, trace_id.encode()))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, stamped)
        finally:
            _request_id.reset(token)
            from app.ops import health  # local: health imports the metrics module, which must not load while this one is being imported

            health.record_http(scope["method"], scope["path"], status[0], time.perf_counter() - started, trace_id, rid)


# ---------------------------------------------------------------- structured logging

class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
                                 "level": record.levelname, "logger": record.name, "message": record.getMessage(), "env": env_slug()}
        rid, tid = request_id(), current_trace_id()
        if rid:
            entry["request_id"] = rid
        if tid:
            entry["trace_id"] = tid
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False, default=str)


def log_format() -> str:
    return "json" if os.environ.get("LAKEHOUSE_LOG_FORMAT", "").lower() == "json" else "text"


def configure_logging() -> None:
    """With LAKEHOUSE_LOG_FORMAT=json, every handler of the root and uvicorn loggers writes JSON lines; otherwise logging is left as it is."""
    if log_format() != "json":
        return
    formatter = JsonFormatter()
    root = logging.getLogger()
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            handler.setFormatter(formatter)
