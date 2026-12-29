# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`/api/account/metastores`: shared Unity Catalog metastores and their workspace attachments (account admins only, control plane).

See `app/account/metastores.py`. A workspace uses at most one metastore; attaching or detaching changes which Unity Catalog server the
workspace's `uc` engine and `/api/uc/*` talk to, within a couple of seconds and without restarting the workspace.
"""
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.account import metastores as service
from app.account.deps import account_admin

router = APIRouter()


@router.get("/metastores")
def list_metastores(_p: dict[str, Any] = Depends(account_admin)):
    return {"items": service.list_all()}


class MetastoreCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=63)
    region: str = Field("local", max_length=80)
    comment: str = Field("", max_length=500)


@router.post("/metastores", status_code=201)
def create_metastore(body: MetastoreCreate, p: dict[str, Any] = Depends(account_admin)):
    return service.create(p["username"], name=body.name, region=body.region, comment=body.comment)


@router.get("/metastores/{metastore_id}")
def get_metastore(metastore_id: str, _p: dict[str, Any] = Depends(account_admin)):
    return service.get(metastore_id)


class MetastorePatch(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=63)
    region: str | None = Field(None, min_length=1, max_length=80)
    comment: str | None = Field(None, max_length=500)
    owner: str | None = Field(None, min_length=1, max_length=80)


@router.patch("/metastores/{metastore_id}")
def update_metastore(metastore_id: str, body: MetastorePatch, p: dict[str, Any] = Depends(account_admin)):
    return service.update(p["username"], metastore_id, body.model_dump(exclude_none=True))


@router.delete("/metastores/{metastore_id}", status_code=204)
def delete_metastore(metastore_id: str, confirm: str = "", p: dict[str, Any] = Depends(account_admin)):
    service.delete(p["username"], metastore_id, confirm)


@router.post("/metastores/{metastore_id}/start", status_code=202)
def start_metastore(metastore_id: str, p: dict[str, Any] = Depends(account_admin)):
    return service.start(p["username"], metastore_id)


@router.post("/metastores/{metastore_id}/stop")
def stop_metastore(metastore_id: str, p: dict[str, Any] = Depends(account_admin)):
    return service.stop(p["username"], metastore_id)


@router.post("/metastores/{metastore_id}/attachments/{slug}")
def attach_workspace(metastore_id: str, slug: str, p: dict[str, Any] = Depends(account_admin)):
    return service.attach(p["username"], metastore_id, slug)


@router.delete("/metastores/{metastore_id}/attachments/{slug}")
def detach_workspace(metastore_id: str, slug: str, p: dict[str, Any] = Depends(account_admin)):
    return service.detach(p["username"], metastore_id, slug)
