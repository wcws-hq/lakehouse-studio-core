# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Access requests in the account console: the queue of people who asked for access through the public form, and the decisions on them. Control plane, prefix
`/api/account`.

Reading needs the `access_requests.read` permission, deciding needs `access_requests.manage` (both account-scope: the Account Admin role and the owner hold them, and a custom
role can be given them). An API token reaches these routes only with the scope of the same name (`app.auth.scopes`, the one exception in the console's fail-closed rules), and
only for an owner who holds the permission. Approving creates a real invitation (`app.access_requests.decisions`), so the approving admin must be allowed to hand out the
account's default role for access requests.
"""
from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.access_requests import decisions, service, store
from app.auth import rbac
from app.routers.settings import current_principal

router = APIRouter()


def _holds(permission: str) -> Callable[..., dict[str, Any]]:
    def dependency(p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
        if not rbac.has_permission(p["id"], permission):
            raise HTTPException(status_code=403, detail=f"This needs the {permission} permission.", headers={"X-Account-Code": "account_admin_required"})
        return p
    return dependency


reader = _holds("access_requests.read")
manager = _holds("access_requests.manage")


class DecisionBody(BaseModel):
    message: str = Field("", max_length=500)


class BulkBody(BaseModel):
    action: Literal["approve", "decline"]
    ids: list[str] = Field(min_length=1, max_length=100)
    message: str = Field("", max_length=500)


def _message(text: str) -> str:
    return service.clean_text(text, 500, multiline=True)[:500]


def _run(call: Callable[[], Any]) -> Any:
    try:
        return call()
    except decisions.Refused as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e


@router.get("/access-requests")
def list_requests(status: str | None = None, q: str | None = Query(None, max_length=200), limit: int = Query(50, ge=1, le=store.MAX_LIMIT), offset: int = Query(0, ge=0),
                  _p: dict[str, Any] = Depends(reader)):
    if status not in (None, *store.STATUSES):
        raise HTTPException(status_code=400, detail=f"status must be one of {', '.join(store.STATUSES)}")
    rows, total = store.listing(status, (q or "").strip() or None, limit, offset)
    return {"items": [decisions.view(r) for r in rows], "total": total, "counts": store.counts()}


@router.post("/access-requests/bulk")
def bulk(body: BulkBody, p: dict[str, Any] = Depends(manager)):
    return {"results": decisions.bulk(p, body.action, list(dict.fromkeys(body.ids)), _message(body.message))}


@router.get("/access-requests/{rid}")
def get_request(rid: str, _p: dict[str, Any] = Depends(reader)):
    return decisions.view(_run(lambda: decisions.require(rid)), with_history=True)


@router.post("/access-requests/{rid}/approve")
def approve(rid: str, body: DecisionBody, p: dict[str, Any] = Depends(manager)):
    return _run(lambda: decisions.approve(p, rid, _message(body.message)))


@router.post("/access-requests/{rid}/decline")
def decline(rid: str, body: DecisionBody, p: dict[str, Any] = Depends(manager)):
    return _run(lambda: decisions.decline(p, rid, _message(body.message)))


@router.delete("/access-requests/{rid}")
def delete(rid: str, p: dict[str, Any] = Depends(manager)):
    _run(lambda: decisions.delete(p, rid))
    return {"ok": True}
