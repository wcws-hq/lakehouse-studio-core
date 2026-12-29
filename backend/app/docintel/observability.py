# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Metrics and tracing of Document Intelligence, in the pattern of `app/ops/hooks.py`: every operation is one OpenTelemetry span plus Prometheus series
on the existing `GET /api/metrics` endpoint.

    with observability.operation("parse", strategy="layout") as o:   # span docintel.parse + docintel_operation_seconds
        ...
        o["pages"] = 4                                                # recorded as docintel_pages_total

Series: docintel_operations_total{op,outcome}, docintel_operation_seconds{op}, docintel_pages_total{strategy}, docintel_parse_cache_total{result},
docintel_tokens_total{direction}, docintel_review_events_total{event}, docintel_open_reviews and docintel_batches_running (gauges computed at scrape).
"""
import logging
import time
from contextlib import contextmanager
from typing import Any, Iterable, Iterator

from prometheus_client import REGISTRY, Counter, Histogram
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from app.ops import tracing

log = logging.getLogger("uvicorn.error")
_SECONDS = (0.01, 0.05, 0.25, 1, 2.5, 5, 10, 30, 60, 120, 300, 900)

OPERATIONS = Counter("docintel_operations_total", "Document Intelligence operations", ["op", "outcome"])
OPERATION_SECONDS = Histogram("docintel_operation_seconds", "Wall time of Document Intelligence operations", ["op"], buckets=_SECONDS)
PAGES = Counter("docintel_pages_total", "Pages parsed (cache hits excluded)", ["strategy"])
PARSE_CACHE = Counter("docintel_parse_cache_total", "Parse cache lookups", ["result"])
TOKENS = Counter("docintel_tokens_total", "Tokens used by Document Intelligence model calls", ["direction"])
REVIEW_EVENTS = Counter("docintel_review_events_total", "Review queue events", ["event"])


def _outcome(e: BaseException | None) -> str:
    if e is None:
        return "ok"
    name = type(e).__name__
    if name == "Cancelled":
        return "cancelled"
    code = getattr(e, "code", None)
    return code if isinstance(code, str) else "error"


@contextmanager
def operation(op: str, **attributes: Any) -> Iterator[dict[str, Any]]:
    """Span `docintel.<op>`, counter and duration histogram. The yielded dict may receive `pages`, `strategy`, `tokens_in`, `tokens_out`, `cache_hit`."""
    result: dict[str, Any] = {}
    t0 = time.perf_counter()
    failure: BaseException | None = None
    try:
        with tracing.span(f"docintel.{op}", **{f"docintel.{k}": v for k, v in attributes.items()}):
            yield result
    except BaseException as e:
        failure = e
        raise
    finally:
        OPERATIONS.labels(op, _outcome(failure)).inc()
        OPERATION_SECONDS.labels(op).observe(time.perf_counter() - t0)
        if result.get("pages"):
            PAGES.labels(str(result.get("strategy") or attributes.get("strategy") or "unknown")).inc(int(result["pages"]))
        if "cache_hit" in result:
            PARSE_CACHE.labels("hit" if result["cache_hit"] else "miss").inc()
        for key, direction in (("tokens_in", "prompt"), ("tokens_out", "completion")):
            if result.get(key):
                TOKENS.labels(direction).inc(int(result[key]))


def review_event(event: str) -> None:
    REVIEW_EVENTS.labels(event).inc()


class _State(Collector):
    """Gauges computed when Prometheus scrapes, from the store."""

    def collect(self) -> Iterable[GaugeMetricFamily]:
        try:
            from app.stores import docintel as store

            backlog = store.review_backlog(None)
            g = GaugeMetricFamily("docintel_open_reviews", "Review items waiting for a person", labels=["state"])
            g.add_metric(["open"], backlog["open"])
            g.add_metric(["overdue"], backlog["overdue"])
            yield g
            b = GaugeMetricFamily("docintel_batches_running", "Batches that are running now")
            b.add_metric([], len([x for x in store.unfinished_batches() if x["status"] == "running"]))
            yield b
            c = store.parse_cache_stats()
            e = GaugeMetricFamily("docintel_parse_cache_entries", "Parsed documents in the cache")
            e.add_metric([], c["entries"])
            yield e
        except Exception:  # noqa: BLE001 - a scrape never fails because of this feature
            log.warning("docintel metrics source failed", exc_info=True)


def install() -> None:
    """Registers the scrape-time gauges once."""
    try:
        REGISTRY.register(_State())
    except ValueError:  # already registered (module reloaded in tests)
        pass


install()
