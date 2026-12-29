# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Administration surface for engines: health, connection config, lifecycle, dbt profile.

Engines that need configuration (postgres, spark) implement these methods themselves. Any other registered
engine, including duckdb, is wrapped by PlainAdmin, which only knows how to check health.
"""
import time
from typing import Any, TypedDict

from app.engines import EngineError, default_engine_name, engine_names, get_engine


class Health(TypedDict):
    status: str  # ready | stopped | unreachable | unavailable
    detail: str
    version: str | None
    latency_ms: int | None


class PlainAdmin:
    can_lifecycle = False
    fields: list[dict[str, Any]] = []

    _KNOWN = {"duckdb": ("DuckDB", "Embedded analytical database stored in a single file.")}

    def __init__(self, engine: Any):
        self.engine = engine
        self.kind = engine.name
        self.label, self.description = self._KNOWN.get(engine.name, (engine.name, "Registered engine."))

    def get_config(self) -> dict[str, Any]:
        if self.kind == "duckdb":
            from app.engines.duckdb_engine import DB_PATH
            return {"database_file": str(DB_PATH)}
        return {}

    def configure(self, cfg: dict[str, Any]) -> None:
        raise EngineError(f"{self.label} has no editable connection settings")

    def test(self, cfg: dict[str, Any]) -> Health:
        return self.health()

    def health(self) -> Health:
        t0 = time.perf_counter()
        try:
            res = self.engine.execute("select 1", 1)
            version = None
            try:
                version = str(self.engine.execute("select version()", 1).rows[0][0])
            except EngineError:
                pass
        except EngineError as e:
            return {"status": "unreachable", "detail": str(e), "version": None, "latency_ms": None}
        ok = res.rows == [[1]]
        return {"status": "ready" if ok else "unreachable", "detail": "Accepting queries" if ok else "Unexpected result from probe query",
                "version": version, "latency_ms": round((time.perf_counter() - t0) * 1000)}

    def start(self) -> None:
        raise EngineError(f"{self.label} runs in process and has no lifecycle to manage")

    def stop(self) -> None:
        raise EngineError(f"{self.label} runs in process and has no lifecycle to manage")

    def is_ready(self) -> bool:
        return self.health()["status"] == "ready"

    def dbt_profile(self) -> str:
        if self.kind == "duckdb":
            from app.engines.duckdb_engine import DB_PATH
            return f"lakehouse:\n  outputs:\n    duckdb:\n      type: duckdb\n      path: {DB_PATH}\n      schema: main\n      threads: 4\n"
        return ""


def admin_for(name: str) -> Any:
    engine = get_engine(name)
    return engine if hasattr(engine, "health") and hasattr(engine, "fields") else PlainAdmin(engine)


def describe(name: str) -> dict[str, Any]:
    from app.stores.compute import warehouses_for_engine
    adm = admin_for(name)
    h = adm.health()
    return {
        "name": name, "kind": adm.kind, "label": adm.label, "description": adm.description,
        "status": h["status"], "detail": h["detail"], "version": h["version"], "latency_ms": h["latency_ms"],
        "can_lifecycle": adm.can_lifecycle, "fields": adm.fields, "config": adm.get_config(),
        "is_default": name == default_engine_name(), "warehouses": len(warehouses_for_engine(name)),
        "dbt_profile": adm.dbt_profile(),
    }


def describe_all() -> list[dict[str, Any]]:
    return [describe(n) for n in engine_names()]
