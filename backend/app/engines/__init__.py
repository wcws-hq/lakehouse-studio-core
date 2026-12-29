# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pluggable compute engines. Every engine implements Engine; routers only use get_engine()."""
from typing import Protocol

from app.engines.base import Engine, EngineError, QueryResult
from app.env import runtime as env_runtime

_registry: dict[str, Engine] = {}
DEFAULT_ENGINE = "duckdb"


def register(name: str, engine: Engine) -> None:
    _registry[name] = engine


def default_engine_name() -> str:
    """The engine used when a request names none: the environment's own default if it set one, else DEFAULT_ENGINE."""
    return env_runtime.default_engine(set(_registry)) or DEFAULT_ENGINE


def get_engine(name: str | None = None) -> Engine:
    """The engine registered under `name`, wrapped so data policies (row filters, column masks) apply to every statement."""
    from app.governance.engine_hook import governed  # local: governance imports engine types from this package

    key = name or default_engine_name()
    if key not in _registry:
        raise EngineError(f"unknown or unconfigured engine: {key}")
    return governed(_registry[key])


def engine_names() -> list[str]:
    return sorted(_registry)


__all__ = ["Engine", "EngineError", "QueryResult", "Protocol", "register", "get_engine", "engine_names", "default_engine_name", "DEFAULT_ENGINE"]


from app.engines import duckdb_engine  # noqa: E402,F401  (registers "duckdb")
from app.engines import postgres_engine  # noqa: E402,F401  (registers "postgres")
from app.engines import spark_engine  # noqa: E402,F401  (registers "spark")
from app.engines import remote_postgres  # noqa: E402,F401  (registers "postgres:<host>" per worker)
from app.engines import chdb_engine  # noqa: E402,F401  (registers "chdb")
from app.engines import uc_engine  # noqa: E402,F401  (registers "uc", the Unity Catalog OSS sidecar)
from app.engines import managed_clones  # noqa: E402,F401  (registers "postgres-<slug>" per Managed PostgreSQL clone)
