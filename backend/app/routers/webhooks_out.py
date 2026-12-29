# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Outbound webhooks API: subscriptions, signing secrets, test sends, the delivery log and dead letters.

Payloads can carry audit data and URLs, so every route needs `admin.manage` (stats also accept `metrics.read`, for the operations page).
Every change is audited as `webhook.<verb>`; those rows are never delivered themselves. Logic lives in `app/ops/webhooks.py`.
"""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from app import pagination as pg
from app.auth import rbac
from app.ops import webhooks
from app.pagination_routes import bounded, paged
from app.routers.settings import admin, audit, current_principal

router = APIRouter(prefix="/api/outbound-webhooks", tags=["outbound-webhooks"])
webhooks.register_hooks()  # the audit trail feeds subscriptions from the moment the app has loaded this router


def _fail(e: webhooks.WebhookError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=str(e))


def _stats_reader(p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
    if not rbac.has_any(p["id"], "admin.manage", "metrics.read"):
        audit(p, "permission.denied", details={"permission": "metrics.read"}, outcome="denied")
        raise HTTPException(status_code=403, detail="requires permission metrics.read")
    return p


class SubscriptionIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=1, max_length=2000)
    events: list[str] = Field(min_length=1, max_length=50)
    enabled: bool = True
    description: str | None = Field(default=None, max_length=300)
    max_attempts: int = webhooks.DEFAULT_MAX_ATTEMPTS


class SubscriptionPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    url: str | None = Field(default=None, min_length=1, max_length=2000)
    events: list[str] | None = Field(default=None, min_length=1, max_length=50)
    enabled: bool | None = None
    description: str | None = Field(default=None, max_length=300)
    max_attempts: int | None = None


class RedeliverIn(BaseModel):
    ids: list[str] | None = Field(default=None, max_length=500)
    subscription_id: str | None = None


@router.get("/events", **bounded("fixed catalogue: the notification events plus a handful of audit patterns, defined in code"))
def list_events(_p: dict[str, Any] = Depends(admin)):
    return {"events": webhooks.catalogue()}


@router.get("/stats")
def get_stats(_p: dict[str, Any] = Depends(_stats_reader)):
    return webhooks.stats()


# ---------------------------------------------------------------- subscriptions

@router.get("/subscriptions", **paged("items"))
def list_subscriptions(_p: dict[str, Any] = Depends(admin)):
    return {"items": webhooks.list_subscriptions()}


@router.post("/subscriptions", status_code=201)
def create_subscription(body: SubscriptionIn, p: dict[str, Any] = Depends(admin)):
    try:
        sub, secret = webhooks.create_subscription(body.name, body.url, body.events, body.enabled, body.description, body.max_attempts, p["username"])
    except webhooks.WebhookError as e:
        raise _fail(e) from e
    audit(p, "webhook.create", "webhook", sub["id"], sub["name"], {"url": sub["url"], "events": sub["events"], "enabled": sub["enabled"]})
    return {**sub, "secret": secret}


@router.get("/subscriptions/{sub_id}")
def get_subscription(sub_id: str, _p: dict[str, Any] = Depends(admin)):
    try:
        return webhooks.get_subscription(sub_id)
    except webhooks.WebhookError as e:
        raise _fail(e) from e


@router.patch("/subscriptions/{sub_id}")
def update_subscription(sub_id: str, body: SubscriptionPatch, p: dict[str, Any] = Depends(admin)):
    try:
        changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None or k == "description"}
        sub, changed = webhooks.update_subscription(sub_id, changes)
    except webhooks.WebhookError as e:
        raise _fail(e) from e
    if changed:
        audit(p, "webhook.update", "webhook", sub["id"], sub["name"], {"changed": changed})
    return sub


@router.delete("/subscriptions/{sub_id}", status_code=204)
def delete_subscription(sub_id: str, p: dict[str, Any] = Depends(admin)):
    try:
        sub = webhooks.delete_subscription(sub_id)
    except webhooks.WebhookError as e:
        raise _fail(e) from e
    audit(p, "webhook.delete", "webhook", sub["id"], sub["name"], {"url": sub["url"]})
    return Response(status_code=204)


@router.post("/subscriptions/{sub_id}/test")
def test_subscription(sub_id: str, p: dict[str, Any] = Depends(admin)):
    try:
        result = webhooks.send_test(sub_id, p["username"])
        sub = webhooks.get_subscription(sub_id)
    except webhooks.WebhookError as e:
        raise _fail(e) from e
    audit(p, "webhook.test", "webhook", sub["id"], sub["name"], {"ok": result["ok"], "status_code": result["status_code"], "error": result["error"]},
          outcome="success" if result["ok"] else "failed")
    return result


@router.post("/subscriptions/{sub_id}/rotate-secret")
def rotate_secret(sub_id: str, p: dict[str, Any] = Depends(admin)):
    try:
        sub, secret = webhooks.rotate_secret(sub_id)
    except webhooks.WebhookError as e:
        raise _fail(e) from e
    audit(p, "webhook.rotate", "webhook", sub["id"], sub["name"])
    return {**sub, "secret": secret}


# ---------------------------------------------------------------- deliveries and dead letters

@router.get("/deliveries", **paged("items", mode="native", default=50, maximum=200))
def list_deliveries(request: Request, subscription_id: str | None = None, status: str | None = None, event: str | None = None,
                    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), _p: dict[str, Any] = Depends(admin)):
    pager = pg.from_request(request, default=50, maximum=200, exclusive=("offset",))
    if pager.active:  # newest first by the row sequence (unique), so deliveries queued while someone pages never shift a page
        after = pg.sql_after(["seq"], pager)[1]
        try:
            out = webhooks.list_deliveries(subscription_id, status, event, pager.size + 1, 0, after_seq=after[0] if after else None)
        except webhooks.WebhookError as e:
            raise _fail(e) from e
        items, token = pg.keyset_finish(pager, list(zip(out["items"], out["seqs"])), lambda row: [row[1]])
        return {"items": [row[0] for row in items], "total": out["total"], **({pg.NEXT_TOKEN: token} if token else {})}
    try:
        out = webhooks.list_deliveries(subscription_id, status, event, limit, offset)
    except webhooks.WebhookError as e:
        raise _fail(e) from e
    return {"items": out["items"], "total": out["total"]}


@router.post("/deliveries/redeliver")
def redeliver_many(body: RedeliverIn, p: dict[str, Any] = Depends(admin)):
    requeued, skipped = webhooks.redeliver(body.ids, body.subscription_id)
    audit(p, "webhook.redeliver", "webhook", body.subscription_id, None, {"count": len(requeued), "skipped_disabled": skipped, "ids": [r["id"] for r in requeued][:50]})
    return {"requeued": len(requeued), "skipped_disabled": skipped}


@router.get("/deliveries/{delivery_id}")
def get_delivery(delivery_id: str, _p: dict[str, Any] = Depends(admin)):
    try:
        return webhooks.get_delivery(delivery_id)
    except webhooks.WebhookError as e:
        raise _fail(e) from e


@router.post("/deliveries/{delivery_id}/redeliver")
def redeliver_one(delivery_id: str, p: dict[str, Any] = Depends(admin)):
    try:
        d = webhooks.get_delivery(delivery_id)
    except webhooks.WebhookError as e:
        raise _fail(e) from e
    if d["status"] != "dead":
        raise HTTPException(status_code=409, detail="Only dead letters can be redelivered")
    requeued, skipped = webhooks.redeliver([delivery_id], None)
    if skipped:
        raise HTTPException(status_code=409, detail="Enable the webhook before redelivering to it")
    audit(p, "webhook.redeliver", "webhook", d["subscription_id"], d["subscription_name"], {"delivery_id": delivery_id, "event": d["event"]})
    return {"requeued": len(requeued)}


@router.delete("/deliveries/{delivery_id}", status_code=204)
def discard_delivery(delivery_id: str, p: dict[str, Any] = Depends(admin)):
    try:
        d = webhooks.discard(delivery_id)
    except webhooks.WebhookError as e:
        raise _fail(e) from e
    audit(p, "webhook.discard", "webhook", d["subscription_id"], d["subscription_name"], {"delivery_id": delivery_id, "event": d["event"]})
    return Response(status_code=204)
