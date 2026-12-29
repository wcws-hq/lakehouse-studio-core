# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Engines "serverless:<pool name>": a pool as a SQL engine, so SQL warehouses and the SQL editor can run on serverless compute.

A query is a `sql` task on the pool: it reuses a warm worker or cold starts one, runs on the worker's DuckDB and the pool scales
to zero afterwards. A SQL warehouse bound to this engine starts and stops the pool's cluster with the warehouse.
Pools are registered when the API starts and whenever a pool is created, renamed or deleted (sync()).
"""
import time
from typing import Any

from app.engines import EngineError, QueryResult, _registry, register
from app.engines.admin import Health
from app.serverless import service
from app.serverless.base import cfg
from app.stores import serverless as store
from app.stores.settings import NotFound

PREFIX = "serverless:"
START_WAIT = 30 * 60


def engine_name(pool_name: str) -> str:
    return PREFIX + pool_name


class ServerlessEngine:
    kind = "serverless"
    can_lifecycle = True
    fields: list[dict[str, Any]] = []

    def __init__(self, pool_id: str, pool_name: str):
        self.pool_id = pool_id
        self.name = engine_name(pool_name)
        self.label = f"Serverless pool {pool_name}"
        self.description = "A serverless compute pool: workers start on demand and scale to zero when idle."

    def _pool(self) -> dict[str, Any]:
        try:
            return store.get_pool(self.pool_id)
        except NotFound as e:
            raise EngineError("this serverless pool no longer exists") from e

    def execute(self, statement: str, row_limit: int = 1000) -> QueryResult:
        result = service.run_on_pool(self.pool_id, "sql", {"statement": statement}, {}, actor="sql", label="SQL query", row_limit=row_limit)
        out = result.sql_result
        if out is None or "error" in out:
            raise EngineError((out or {}).get("error") or result.error or "The worker returned no result")
        return QueryResult(out["columns"], out["rows"], out["truncated"])

    def _catalog(self, statement: str) -> list[list[Any]]:
        if not self.is_ready():
            raise EngineError(f"{self.name} is scaled to zero. Start it to browse its catalog; browsing never starts a worker by itself.")
        return self.execute(statement, 5000).rows

    def schemas(self) -> list[dict[str, str]]:
        rows = self._catalog("select catalog_name, schema_name from information_schema.schemata where schema_name not in ('information_schema','pg_catalog') order by 2")
        return [{"catalog": r[0], "schema": r[1]} for r in rows]

    def tables(self, schema: str) -> list[dict[str, str]]:
        safe = schema.replace("'", "''")
        rows = self._catalog(f"select table_name, table_type from information_schema.tables where table_schema='{safe}' order by 1")
        return [{"name": r[0], "type": "view" if "VIEW" in str(r[1]).upper() else "table"} for r in rows]

    def columns(self, schema: str, table: str) -> list[dict[str, str]]:
        s, t = schema.replace("'", "''"), table.replace("'", "''")
        rows = self._catalog(f"select column_name, data_type from information_schema.columns where table_schema='{s}' and table_name='{t}' order by ordinal_position")
        return [{"name": r[0], "type": r[1]} for r in rows]

    # ----- admin surface -----

    def get_config(self) -> dict[str, Any]:
        pool = self._pool()
        return {"managed_by": "serverless pool", "pool": pool["name"], "pool_kind": pool["kind"], "idle_minutes": cfg(pool)["idle_minutes"]}

    def configure(self, patch: dict[str, Any]) -> None:
        raise EngineError("This engine is managed by its serverless pool. Edit the pool under Compute > Serverless.")

    def test(self, cfg: dict[str, Any]) -> Health:
        return self.health()

    def _up(self) -> list[dict[str, Any]]:
        return [c for c in store.list_clusters(self.pool_id) if c["state"] == "UP"]

    def health(self) -> Health:
        try:
            self._pool()
        except EngineError as e:
            return {"status": "unavailable", "detail": str(e), "version": None, "latency_ms": None}
        up = self._up()
        if up:
            return {"status": "ready", "detail": f"Warm: {len(up)} worker(s) up", "version": None, "latency_ms": None}
        return {"status": "stopped", "detail": "Scaled to zero. The first query cold starts a worker.", "version": None, "latency_ms": None}

    def is_ready(self) -> bool:
        return bool(self._up())

    def start(self) -> None:
        if self._up():
            return
        clusters = store.list_clusters(self.pool_id)
        starting = next((c for c in clusters if c["state"] == "INIT"), None)
        try:
            cluster = starting or service.start_pool(self.pool_id, "warehouse")
        except Exception as e:  # noqa: BLE001 - Conflict and Invalid from the service carry the user-facing reason
            raise EngineError(str(e)) from e
        deadline = time.monotonic() + START_WAIT
        while time.monotonic() < deadline:
            now = store.get_cluster(cluster["id"])
            if now["state"] == "UP":
                return
            if now["state"] in ("FAILED", "DOWN", "STOPPED"):
                raise EngineError(now["detail"] or f"cluster {now['name']} did not start")
            time.sleep(0.5)
        raise EngineError("the serverless pool did not start in time")

    def stop(self) -> None:
        for c in self._up():
            try:
                service.stop_cluster(c["id"], "down" if cfg(self._pool())["spot"] else "stop", "warehouse")  # spot instances cannot be stopped
            except Exception as e:  # noqa: BLE001 - Conflict from the service says why (a run is using the cluster)
                raise EngineError(str(e)) from e

    def dbt_profile(self) -> str:
        return ""


def sync() -> None:
    """Make the engine registry match the pools: add new ones, drop engines of deleted pools."""
    wanted = {engine_name(p["name"]): p for p in store.list_pools()}
    for name in [n for n in _registry if n.startswith(PREFIX) and n not in wanted]:
        del _registry[name]
    for name, pool in wanted.items():
        existing = _registry.get(name)
        if not isinstance(existing, ServerlessEngine) or existing.pool_id != pool["id"]:
            register(name, ServerlessEngine(pool["id"], pool["name"]))
