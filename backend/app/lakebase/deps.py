# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What every /api/lakebase route shares: the instance of the path, the permission, the audit row and the structured error body.

    inst: Instance = Depends(instance)      the `{instance}` path segment resolved (404 for anything that is not a PostgreSQL engine)
    p = Depends(manage)                     the caller holds `engines.manage`; reads of connection details and secrets-adjacent data need it too
    audit(p, "lakebase.extension.install", inst, {...})
    errors: `LakebaseError` (any module) becomes `{detail, code, request_id}` through `handler` (registered in main.py); wrap engine calls in `engine_errors()`
            so a failed statement or a stopped server answers the same way
"""
from contextlib import contextmanager
from typing import Any, Iterator

from fastapi import Depends, HTTPException, Request
from starlette.responses import JSONResponse

from app.engines import EngineError
from app.lakebase import instances
from app.lakebase.errors import LakebaseError
from app.ops import tracing
from app.routers.settings import audit as _audit
from app.routers.settings import current_principal, require

manage = require("engines.manage")
TARGET_TYPE = "lakebase"


def instance(instance: str) -> instances.Instance:
    """Path dependency: `{instance}` is the engine name (`postgres`, `postgres-<slug>`, `postgres:<host>`)."""
    try:
        return instances.get(instance)
    except LakebaseError as e:
        raise HTTPException(status_code=e.status, detail=e.message) from e


def audit(p: dict[str, Any], action: str, inst: instances.Instance, details: dict[str, Any] | None = None, outcome: str = "success") -> None:
    """One audit row: who did what to which instance. Never put a secret in `details`."""
    _audit(p, action, TARGET_TYPE, inst.id, inst.label, details, outcome)


@contextmanager
def audited(p: dict[str, Any], action: str, inst: instances.Instance, details: dict[str, Any]) -> Iterator[None]:
    """Audit a change as it happens: a failure after validation is recorded as failed, and the error still reaches the caller."""
    try:
        yield
    except LakebaseError as e:
        audit(p, action, inst, {**details, "error": e.message}, outcome="failed")
        raise


def body(message: str, code: str) -> dict[str, Any]:
    return {"detail": message, "code": code, "request_id": tracing.request_id()}


@contextmanager
def engine_errors(status: int = 400) -> Iterator[None]:
    """Turn the engine's own failure (bad SQL, server stopped, permission denied) into a LakebaseError with `code: engine_error`."""
    try:
        yield
    except EngineError as e:
        raise LakebaseError(str(e), status=status, code="engine_error") from e


async def handler(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, LakebaseError)
    return JSONResponse(body(exc.message, exc.code), status_code=exc.status)


def register(app: Any) -> None:
    app.add_exception_handler(LakebaseError, handler)


__all__ = ["Depends", "audit", "audited", "current_principal", "engine_errors", "handler", "instance", "manage", "register"]
