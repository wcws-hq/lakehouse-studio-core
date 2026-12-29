# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Prometheus metrics of one environment instance, and the aggregation the control-plane proxy offers across environments.

* HTTP request counters and latency histograms come from `prometheus-fastapi-instrumentator` (`instrument`), grouped by route template.
* Counters and histograms below are fed by `app/ops/hooks.py` and the lock/limit code.
* Gauges that describe state (job runs, warehouses, gateway spend, managed services, SQLite sizes, queues, backup and quota figures) are produced at
  scrape time by `StateCollector`, from the same local sources the operations page reads, so they are always current and cost nothing between scrapes.
The scrape endpoint is `GET /api/metrics` (routers/metrics.py); the proxy serves `GET /api/metrics?environment=all` by asking every running instance.
"""
import logging
from typing import Any, Iterable

from prometheus_client import REGISTRY, Counter, Gauge, Histogram
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

log = logging.getLogger("uvicorn.error")
_SECONDS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 600, 1800)

QUERY_SECONDS = Histogram("lakehouse_query_duration_seconds", "Wall time of governed engine statements", ["engine", "outcome"], buckets=_SECONDS)
QUERIES_RUNNING = Gauge("lakehouse_queries_running", "Engine statements running now", ["engine"])
LOCK_WAIT = Histogram("lakehouse_duckdb_lock_wait_seconds", "Time a caller waited for the DuckDB warehouse lock", buckets=(0.001, 0.005, 0.025, 0.1, 0.5, 1, 5, 15, 60, 120))
LOCK_TIMEOUTS = Counter("lakehouse_duckdb_lock_timeouts_total", "Callers that gave up waiting for the DuckDB warehouse lock")
EXPORT_BYTES = Histogram("lakehouse_export_size_bytes", "Size of result downloads", ["format"], buckets=(1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9, 1e10))
EXPORT_ROWS = Histogram("lakehouse_export_rows", "Rows in result downloads", ["format"], buckets=(10, 100, 1e3, 1e4, 1e5, 1e6, 1e7))
JOB_TASK_SECONDS = Histogram("lakehouse_job_task_duration_seconds", "Wall time of job task runs", ["type", "outcome"], buckets=_SECONDS)
GATEWAY_SECONDS = Histogram("lakehouse_gateway_call_duration_seconds", "Wall time of AI gateway requests made by the platform", ["kind", "outcome"], buckets=_SECONDS)
GATEWAY_TOKENS = Counter("lakehouse_gateway_tokens_total", "Tokens used by platform AI gateway requests", ["kind", "direction"])
MCP_SECONDS = Histogram("lakehouse_mcp_call_duration_seconds", "Wall time of MCP tool calls", ["outcome"], buckets=_SECONDS)
RATE_LIMITED = Counter("lakehouse_rate_limited_total", "Requests refused with 429", ["route_class"])
QUOTA_REFUSED = Counter("lakehouse_quota_refused_total", "Requests refused because a quota was reached", ["quota"])


def _family(name: str, doc: str, labels: list[str], rows: Iterable[tuple[list[str], float]]) -> GaugeMetricFamily:
    g = GaugeMetricFamily(name, doc, labels=labels)
    for values, v in rows:
        g.add_metric(values, v)
    return g


class StateCollector(Collector):
    """Gauges computed when Prometheus scrapes. A source that fails is skipped (and logged once), never failing the scrape."""

    def collect(self) -> Iterable[GaugeMetricFamily]:
        from app.ops import health

        for build in (self._runs, self._warehouses, self._gateway, self._services, self._sqlite, self._queues, self._backup, self._quotas, self._process):
            try:
                yield from build(health)
            except Exception:  # noqa: BLE001
                log.warning("metrics source %s failed", build.__name__, exc_info=True)

    @staticmethod
    def _runs(h: Any) -> Iterable[GaugeMetricFamily]:
        q = h.queues()
        yield _family("lakehouse_job_runs", "Job runs by state", ["state"], [(["queued"], q["jobs_queued"]), (["running"], q["jobs_running"])])

    @staticmethod
    def _warehouses(h: Any) -> Iterable[GaugeMetricFamily]:
        yield _family("lakehouse_warehouses", "SQL warehouses by state", ["state"], [([w["state"]], w["count"]) for w in h.warehouses()])

    @staticmethod
    def _gateway(h: Any) -> Iterable[GaugeMetricFamily]:
        g = h.gateway_today()
        yield _family("lakehouse_gateway_tokens_today", "AI gateway tokens used today (UTC), all callers", [], [([], g["tokens"])])
        yield _family("lakehouse_gateway_spend_usd_today", "AI gateway spend today (UTC), all callers", [], [([], g["spend"])])
        yield _family("lakehouse_gateway_requests_today", "AI gateway requests today (UTC)", ["status"], [(["ok"], g["requests"] - g["errors"]), (["error"], g["errors"])])

    @staticmethod
    def _services(h: Any) -> Iterable[GaugeMetricFamily]:
        yield _family("lakehouse_managed_service_up", "Managed services (1 running, 0 otherwise)", ["service", "state"], [([s["id"], s["state"]], 1.0 if s["state"] == "running" else 0.0) for s in h.sidecars()])
        yield _family("lakehouse_scheduler_alive", "Background scheduler threads (1 alive)", ["scheduler"], [([s["id"]], 1.0 if s["alive"] else 0.0) for s in h.schedulers()])

    @staticmethod
    def _sqlite(h: Any) -> Iterable[GaugeMetricFamily]:
        d = h.disk()
        yield _family("lakehouse_sqlite_bytes", "Size of the SQLite stores", ["store"], [([s["name"]], s["bytes"]) for s in d["sqlite"]])
        yield _family("lakehouse_warehouse_file_bytes", "Size of the DuckDB warehouse file", [], [([], d["warehouse_bytes"])])
        yield _family("lakehouse_data_volume_free_bytes", "Free bytes on the volume holding the data root", [], [([], d["free_bytes"])])
        yield _family("lakehouse_data_root_bytes", "Size of the data root (refreshed every 5 minutes)", [], [([], h.data_root_bytes())])

    @staticmethod
    def _queues(h: Any) -> Iterable[GaugeMetricFamily]:
        q = h.queues()
        yield _family("lakehouse_notifications_queued", "Notification deliveries waiting for a worker", [], [([], q["notifications_queued"])])
        yield _family("lakehouse_webhook_deliveries", "Outbound webhook deliveries by state", ["state"],
                      [(["pending"], q["webhook_pending"]), (["retrying"], q["webhook_retrying"]), (["dead"], q["webhook_dead"])])

    @staticmethod
    def _backup(h: Any) -> Iterable[GaugeMetricFamily]:
        b = h.backup_health()
        if b and isinstance(b.get("age_hours"), (int, float)):
            yield _family("lakehouse_backup_age_hours", "Hours since the last successful backup", [], [([], b["age_hours"])])

    @staticmethod
    def _quotas(h: Any) -> Iterable[GaugeMetricFamily]:
        s = h.quota_summary()
        if s:
            rows = [([k], v["used"]) for k, v in (s.get("workspace") or {}).items() if isinstance(v, dict) and isinstance(v.get("used"), (int, float))]
            yield _family("lakehouse_quota_used", "Workspace usage per quota kind today", ["quota"], rows)

    @staticmethod
    def _process(h: Any) -> Iterable[GaugeMetricFamily]:
        p = h.process()
        yield _family("lakehouse_process_threads", "Threads in the instance process", [], [([], p["threads"])])
        yield _family("lakehouse_process_peak_rss_megabytes", "Peak resident memory of the instance process", [], [([], p["peak_rss_mb"])])


_collector: StateCollector | None = None


def instrument(app: Any) -> None:
    """Add the HTTP instrumentation to `app` and register the state collector (once per process)."""
    global _collector
    from prometheus_fastapi_instrumentator import Instrumentator

    if _collector is None:
        _collector = StateCollector()
        REGISTRY.register(_collector)
    Instrumentator(should_group_status_codes=True, should_ignore_untemplated=False, excluded_handlers=["/api/metrics", "/api/health", "/api/notifications/stream"],
                   should_instrument_requests_inprogress=True, inprogress_name="lakehouse_http_requests_inprogress", inprogress_labels=False).instrument(app)


def render() -> bytes:
    from prometheus_client import generate_latest

    return generate_latest(REGISTRY)


def relabel(text: str, environment: str) -> list[Any]:
    """Metric families of one instance's exposition text with `environment="<slug>"` added to every sample (for the proxy's aggregate)."""
    from prometheus_client.metrics_core import Metric
    from prometheus_client.parser import text_string_to_metric_families

    out = []
    for fam in text_string_to_metric_families(text):
        m = Metric(fam.name, fam.documentation, fam.type, fam.unit)
        for s in fam.samples:
            m.add_sample(s.name, {**s.labels, "environment": environment}, s.value, s.timestamp, s.exemplar)
        out.append(m)
    return out


def merge(parts: dict[str, str], states: dict[str, str]) -> bytes:
    """One exposition document from per-environment texts: families of the same name are merged, every sample tagged with its environment.
    `states` (environment slug to instance status, as the proxy knows it) becomes `lakehouse_environment_up`."""
    from prometheus_client.registry import CollectorRegistry
    from prometheus_client import generate_latest

    merged: dict[str, Any] = {}
    for slug, text in parts.items():
        for fam in relabel(text, slug):
            target = merged.setdefault(fam.name, fam)
            if target is not fam:
                target.samples.extend(fam.samples)

    up = _family("lakehouse_environment_up", "Environment instances (1 running)", ["environment", "status"], [([slug, st], 1.0 if st == "running" else 0.0) for slug, st in states.items()])

    class _Fixed(Collector):
        def collect(self) -> Iterable[Any]:
            return [*merged.values(), up]

    reg = CollectorRegistry()
    reg.register(_Fixed())
    return generate_latest(reg)
