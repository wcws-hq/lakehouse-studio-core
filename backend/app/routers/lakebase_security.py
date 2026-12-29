# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Managed PostgreSQL security: `/api/lakebase/{instance}/security/**`. The role user SQL runs as and the one-time replacement of secrets that user SQL could have read
(`app/engines/pg_sandbox.py`, `app/lakebase/rotation.py`). Administrators (`engines.manage`) only."""
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.engines import EngineError
from app.lakebase import deps, rotation
from app.lakebase.errors import LakebaseError, Unavailable, Unsupported
from app.lakebase.instances import Instance

router = APIRouter(prefix="/api/lakebase", tags=["lakebase"])

MAX_CONFIRM = 80


def _sandbox_login(inst: Instance) -> tuple[str, str] | None:
    try:
        return inst.engine._sandbox_login(inst.engine._admin_settings())
    except EngineError as e:
        raise Unavailable(str(e)) from e


@router.get("/{instance}/security")
def security_state(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Which role runs user SQL on this instance and where the secret rotation stands. No secret is returned."""
    login = _sandbox_login(inst)
    done = rotation.state(inst)
    return {"instance": inst.id, "sql_role": login[0] if login else None, "isolated": login is not None,
            "detail": None if login else "This instance is an external server: statements run as the role configured for it, so give it a role that is not a superuser.",
            "rotation": {"current": rotation.is_current(inst), "generation": rotation.GENERATION, "rotated_at": done.get("rotated_at"), "summary": done.get("summary")}}


@router.post("/{instance}/security/sandbox")
def prepare_sandbox(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Bring the role user SQL runs as to its defined state (role, privileges, guards). Calling it again changes nothing that is already right."""
    if _sandbox_login(inst) is None:
        raise Unsupported(f"{inst.label} is an external server: the application does not create roles there.", code="external_unsupported")
    try:
        done = inst.engine.ensure_sandbox(force=True)
    except EngineError as e:
        deps.audit(p, "lakebase.security.sandbox", inst, {"error": str(e)}, outcome="failed")
        raise Unavailable(str(e), code="sandbox_failed") from e
    deps.audit(p, "lakebase.security.sandbox", inst, done)
    return {"instance": inst.id, "prepared": done}


class RotateIn(BaseModel):
    force: bool = False
    lock_unmanaged: bool = False
    confirm: str = Field(default="", max_length=MAX_CONFIRM)


@router.post("/{instance}/security/rotate")
def rotate(body: RotateIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Replace the secrets user SQL could have read: the platform role's password, the Data API's, and every issued Connect login (which becomes pending until its
    owner rotates it). An instance that already had it answers `rotated: false` and changes nothing, unless `force`; `lock_unmanaged` alone (no `force`) only
    removes the password of roles the application does not manage. Anything that changes a login needs the instance name in `confirm`."""
    if inst.kind != "remote" and _sandbox_login(inst) is None:
        raise Unsupported(f"{inst.label} is an external server: its passwords are not held here.", code="external_unsupported")
    if (body.force or body.lock_unmanaged or not rotation.is_current(inst)) and body.confirm != inst.id:
        raise LakebaseError(f"Type the instance name ({inst.id}) to confirm that logins of this instance stop working.", code="confirmation_required")
    try:
        result = rotation.rotate_exposed_secrets(inst, force=body.force, lock_unmanaged=body.lock_unmanaged)
    except LakebaseError as e:
        deps.audit(p, "lakebase.security.rotate", inst, {"force": body.force, "error": e.message}, outcome="failed")
        raise
    if result["rotated"] or result.get("unmanaged_locked"):
        deps.audit(p, "lakebase.security.rotate", inst, {"force": body.force, "rotated": result["rotated"], "credentials_locked": result.get("credentials_locked"),
                                                         "data_api": result.get("data_api"), "unmanaged_roles": result["unmanaged_roles"], "unmanaged_locked": result["unmanaged_locked"]})
    return result

