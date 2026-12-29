# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Notifications API: the in-app notification center, the signed-in user's notification settings, personal Apprise
destinations, Web Push subscriptions, the workspace mail server and the viewer lists behind "Notify viewers" on dashboards."""
import re
from contextlib import contextmanager
from typing import Any, Iterator, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app import netsafe, sse
from app import pagination as pg
from app.auth import rbac
from app.notify import push, service, stream
from app.notify.events import CHANNELS, EVENTS, default_prefs
from app.pagination_routes import paged
from app.routers.ml_permissions import require_level
from app.routers.settings import admin, audit, current_principal
from app.stores import notify as store
from app.stores import settings as settings_store

router = APIRouter(prefix="/api/notifications", tags=["notifications"])
_EMAIL = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except store.NotifyStoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


# ---------------------------------------------------------------- notification center

@router.get("", **paged("items", mode="native", default=30, maximum=200))
def list_notifications(request: Request, unread_only: bool = False, limit: int = Query(30, ge=1, le=200), before_id: int | None = None,
                       p: dict[str, Any] = Depends(current_principal)):
    pager = pg.from_request(request, default=30, maximum=200, exclusive=("before_id",))
    if pager.active:  # page_size / page_token: the caller's own notifications only (principal filter is in the SQL), newest first by id
        resume, args = pg.sql_after(["id"], pager)
        out = store.list_notifications(p["id"], unread_only, pager.size + 1, args[0] if resume else None)
        items, token = pg.keyset_finish(pager, out["items"], lambda r: [r["id"]])
        return {**out, "items": items, **({pg.NEXT_TOKEN: token} if token else {})}
    return store.list_notifications(p["id"], unread_only, limit, before_id)


@router.get("/stream")
async def notification_stream(request: Request, last_event_id: int | None = Query(None, ge=0), p: dict[str, Any] = Depends(current_principal),
                              header_id: str | None = Header(default=None, alias="Last-Event-ID")):
    """Server-Sent Events: one `notification` event per new in-app notification of the signed-in user, `ready` once at the start, a
    `ping` heartbeat every 15 seconds. The event id is the notification id; a reconnect sends it back as `Last-Event-ID` and the
    missed ones are replayed."""
    resume = last_event_id if last_event_id is not None else int(header_id) if header_id and header_id.isdigit() else None
    return StreamingResponse(sse.recorded("notifications", stream.events(request, p["id"], resume)), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


@router.get("/unread-count")
def unread_count(p: dict[str, Any] = Depends(current_principal)):
    return {"unread": store.unread_count(p["id"])}


@router.post("/read-all")
def read_all(p: dict[str, Any] = Depends(current_principal)):
    return {"changed": store.mark_read(p["id"], None), "unread": 0}


@router.delete("")
def clear_read(p: dict[str, Any] = Depends(current_principal)):
    """Remove every notification that is already read."""
    return {"deleted": store.delete_notification(p["id"], None), "unread": store.unread_count(p["id"])}


@router.post("/{nid:int}/read")
def read_one(nid: int, p: dict[str, Any] = Depends(current_principal)):
    store.mark_read(p["id"], nid)
    return {"unread": store.unread_count(p["id"])}


@router.delete("/{nid:int}")
def delete_one(nid: int, p: dict[str, Any] = Depends(current_principal)):
    if not store.delete_notification(p["id"], nid):
        raise HTTPException(status_code=404, detail="Notification not found")
    return {"unread": store.unread_count(p["id"])}


# ---------------------------------------------------------------- settings

class ToastPrefsIn(BaseModel):
    """How the browser shows this user's toasts. Stored with the user so it follows them to other browsers."""
    position: Literal["bottom-right", "bottom-left", "bottom-center", "top-right", "top-left", "top-center"] = "bottom-right"
    duration: Literal["short", "normal", "long", "sticky"] = "normal"
    stickyErrors: bool = True
    muted: bool = False
    severities: dict[Literal["success", "info", "warning", "error"], bool] = {}
    mutedEvents: list[str] = Field(default=[], max_length=50)


class SettingsIn(BaseModel):
    email: str = Field(default="", max_length=254)
    prefs: dict[str, list[str]] = {}


def _settings_out(pid: str) -> dict[str, Any]:
    s = store.get_user_settings(pid)
    prefs = {**default_prefs(), **{k: v for k, v in s["prefs"].items() if k in EVENTS}}
    return {
        "email": s["email"], "prefs": prefs,
        "events": [{"id": k, "label": v["label"], "description": v["description"]} for k, v in EVENTS.items()],
        "channels": [{"id": k, "label": v} for k, v in CHANNELS.items()],
        "mail_server": service.mail_server_status(),
        "destinations": len(store.list_destinations(pid)),
        "subscriptions": len(store.list_subscriptions(pid)),
    }


@router.get("/settings")
def get_settings(p: dict[str, Any] = Depends(current_principal)):
    return _settings_out(p["id"])


@router.put("/settings")
def put_settings(body: SettingsIn, p: dict[str, Any] = Depends(current_principal)):
    email = body.email.strip()
    if email and not _EMAIL.match(email):
        raise HTTPException(status_code=422, detail="Enter a valid email address")
    prefs: dict[str, list[str]] = {}
    for event, chans in body.prefs.items():
        if event not in EVENTS:
            raise HTTPException(status_code=422, detail=f"Unknown event {event}")
        bad = [c for c in chans if c not in CHANNELS]
        if bad:
            raise HTTPException(status_code=422, detail=f"Unknown channel {bad[0]}")
        prefs[event] = list(dict.fromkeys(chans))
    store.save_user_settings(p["id"], email, {**default_prefs(), **prefs})
    return _settings_out(p["id"])


@router.get("/toast-prefs")
def get_toast_prefs(p: dict[str, Any] = Depends(current_principal)):
    """The signed-in user's toast preferences; `{}` until they save some (the browser then uses its defaults)."""
    return store.get_user_settings(p["id"])["toast"]


@router.put("/toast-prefs")
def put_toast_prefs(body: ToastPrefsIn, p: dict[str, Any] = Depends(current_principal)):
    unknown = [e for e in body.mutedEvents if e not in EVENTS]
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown event {unknown[0]}")
    saved = body.model_dump()
    store.save_toast_prefs(p["id"], saved)
    return saved


class TestIn(BaseModel):
    channels: list[str] | None = None


@router.post("/test")
def send_test(body: TestIn | None = None, p: dict[str, Any] = Depends(current_principal)):
    """Send a test message to yourself on the given channels (default: the channels chosen for job failures) and report each attempt."""
    channels = (body.channels if body and body.channels is not None else None) or store.get_user_settings(p["id"])["prefs"].get("job.failed") or ["in_app"]
    bad = [c for c in channels if c not in CHANNELS]
    if bad:
        raise HTTPException(status_code=422, detail=f"Unknown channel {bad[0]}")
    results = service.deliver(p, "job.failed", "Test notification", "This is a test from Lakehouse Studio.", "/settings/user/notifications", "test", channels)
    return {"results": results}


@router.get("/deliveries", **paged("items", mode="native", default=30, maximum=200))
def deliveries(request: Request, limit: int = Query(30, ge=1, le=200), p: dict[str, Any] = Depends(current_principal)):
    pager = pg.from_request(request, default=30, maximum=200)
    if pager.active:  # page_size / page_token: the caller's own deliveries only, newest first by id
        resume, args = pg.sql_after(["id"], pager)
        rows = store.list_deliveries(p["id"], pager.size + 1, args[0] if resume else None)
        items, token = pg.keyset_finish(pager, rows, lambda r: [r["id"]])
        return {"items": items, **({pg.NEXT_TOKEN: token} if token else {})}
    return {"items": store.list_deliveries(p["id"], limit)}


# ---------------------------------------------------------------- personal Apprise destinations

class DestinationIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=1, max_length=2000)


def _sqlite_lower(text: str) -> str:
    """SQLite's lower() folds ASCII only; the keyset key must match what `order by lower(name)` compared."""
    return "".join(c.lower() if c < "\x80" else c for c in text)


@router.get("/destinations", **paged("items", mode="native", default=100, maximum=1000))
def list_destinations(request: Request, p: dict[str, Any] = Depends(current_principal)):
    pager = pg.from_request(request, default=100, maximum=1000)
    if pager.active:  # page_size / page_token: the caller's own destinations only, by (lower(name), id)
        rows = store.list_destinations(p["id"], limit=pager.size + 1, after=pg.sql_after(["lower(name)", "id"], pager, desc=False))
        items, token = pg.keyset_finish(pager, rows, lambda r: [_sqlite_lower(r["name"]), r["id"]])
        return {"items": items, **({pg.NEXT_TOKEN: token} if token else {})}
    return {"items": store.list_destinations(p["id"])}


@router.post("/destinations", status_code=201)
def create_destination(body: DestinationIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        info = service.validate_apprise(body.url)
        d = store.create_destination(p["id"], body.name.strip(), info["service"], info["masked"], push.vault.encrypt({"url": body.url.strip()}))
    audit(p, "notifications.destination.create", "notification_destination", d["id"], d["name"])
    return d


@router.delete("/destinations/{did}")
def delete_destination(did: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        store.delete_destination(did, p["id"])
    audit(p, "notifications.destination.delete", "notification_destination", did)
    return {"ok": True}


@router.post("/destinations/{did}/test")
def test_destination(did: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        d = store.get_destination(did, p["id"], with_url=True)
    from app import notifier

    ok, err = notifier.send(push.vault.decrypt(d["url"])["url"], "Test notification", "This is a test from Lakehouse Studio.", "TEST")
    store.record_destination_result(did, ok, err)
    return {"ok": ok, "error": err}


# ---------------------------------------------------------------- Web Push

class SubscriptionIn(BaseModel):
    endpoint: str = Field(min_length=10, max_length=2000)
    keys: dict[str, str]
    user_agent: str = ""


def _sub_out(s: dict[str, Any]) -> dict[str, Any]:
    return {"id": s["id"], "host": s["endpoint"].split("/")[2] if "//" in s["endpoint"] else s["endpoint"], "user_agent": s["user_agent"],
            "created_at": s["created_at"], "last_status": s["last_status"], "last_error": s["last_error"], "last_attempt_at": s["last_attempt_at"],
            "endpoint": s["endpoint"]}


@router.get("/push/public-key")
def push_public_key(_: dict[str, Any] = Depends(current_principal)):
    return {"public_key": push.public_key()}


@router.get("/push/subscriptions", **paged("items", mode="native", default=100, maximum=1000))
def list_subscriptions(request: Request, p: dict[str, Any] = Depends(current_principal)):
    pager = pg.from_request(request, default=100, maximum=1000)
    if pager.active:  # page_size / page_token: the caller's own subscriptions only, oldest first by (created_at, id)
        rows = store.list_subscriptions(p["id"], pager.size + 1, pg.sql_after(["created_at", "id"], pager, desc=False))
        page, token = pg.keyset_finish(pager, rows, lambda r: [r["created_at"], r["id"]])
        return {"items": [_sub_out(s) for s in page], **({pg.NEXT_TOKEN: token} if token else {})}
    return {"items": [_sub_out(s) for s in store.list_subscriptions(p["id"])]}


@router.post("/push/subscriptions", status_code=201)
def subscribe(body: SubscriptionIn, p: dict[str, Any] = Depends(current_principal)):
    if not body.endpoint.startswith("https://"):
        raise HTTPException(status_code=422, detail="A push endpoint must use https")
    try:
        netsafe.check_url(body.endpoint, schemes=("https",))  # the server posts to this address when a notification is sent: never to a private, loopback or metadata host
    except netsafe.Unresolvable:
        pass  # the push service's name is resolved again when the message is sent, through the same checks
    except netsafe.UnsafeTarget as e:
        raise HTTPException(status_code=422, detail=f"A push endpoint cannot point there: {e}") from None
    if not body.keys.get("p256dh") or not body.keys.get("auth"):
        raise HTTPException(status_code=422, detail="keys.p256dh and keys.auth are required")
    s = store.save_subscription(p["id"], body.endpoint, push.vault.encrypt({"p256dh": body.keys["p256dh"], "auth": body.keys["auth"]}), body.user_agent)
    return _sub_out(s)


@router.delete("/push/subscriptions/{sid}")
def unsubscribe(sid: str, p: dict[str, Any] = Depends(current_principal)):
    if not store.delete_subscription(sid, p["id"]):
        raise HTTPException(status_code=404, detail="Subscription not found")
    return {"ok": True}


# ---------------------------------------------------------------- workspace mail server

class MailServerIn(BaseModel):
    url: str = Field(min_length=1, max_length=2000)


@router.get("/mail-server")
def get_mail_server(_: dict[str, Any] = Depends(current_principal)):
    return service.mail_server_status()


@router.put("/mail-server")
def put_mail_server(body: MailServerIn, p: dict[str, Any] = Depends(admin)):
    with _errors():
        out = service.set_mail_server(body.url)
    audit(p, "notifications.mail_server.set")
    return out


@router.delete("/mail-server")
def delete_mail_server(p: dict[str, Any] = Depends(admin)):
    audit(p, "notifications.mail_server.remove")
    return service.set_mail_server(None)


# ---------------------------------------------------------------- dashboard viewers

class ViewersIn(BaseModel):
    users: list[str] = []
    groups: list[str] = []
    emails: list[str] = []
    on_refresh: bool = False


def check_viewers(v: ViewersIn) -> ViewersIn:
    """Validate ids and addresses; raises ValueError with a user message."""
    for uid in v.users:
        try:
            settings_store.get_principal(uid, "user")
        except settings_store.StoreError as e:
            raise ValueError(f"Unknown user {uid}") from e
    for gid in v.groups:
        try:
            settings_store.get_group(gid)
        except settings_store.StoreError as e:
            raise ValueError(f"Unknown group {gid}") from e
    bad = [e for e in v.emails if not _EMAIL.match(e.strip())]
    if bad:
        raise ValueError(f"{bad[0]!r} is not a valid email address")
    if len(v.users) + len(v.groups) + len(v.emails) > 200:
        raise ValueError("At most 200 recipients")
    return ViewersIn(users=list(dict.fromkeys(v.users)), groups=list(dict.fromkeys(v.groups)),
                     emails=list(dict.fromkeys(e.strip().lower() for e in v.emails)), on_refresh=v.on_refresh)


def _dashboard_editor(p: dict[str, Any], dashboard_id: str) -> None:
    """Who is notified about a dashboard is for the people who edit it: a write permission (a dashboard nobody restricted is open at every object level, which alone
    would let a person with no role read the list), CAN_EDIT on it, and the dashboard must exist."""
    from app.stores import dashboards as dashboards_store

    if not rbac.has_any(p["id"], *rbac.WRITE_PERMISSIONS):
        raise HTTPException(status_code=403, detail="Your role is read-only. Ask an admin for the Editor role to manage who a dashboard notifies.")
    require_level(p, "dashboard", dashboard_id, "CAN_EDIT")
    try:
        dashboards_store.summary(dashboard_id)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e.args[0]) if e.args else "Dashboard not found") from e


@router.get("/dashboards/{dashboard_id}/viewers")
def get_viewers(dashboard_id: str, p: dict[str, Any] = Depends(current_principal)):
    _dashboard_editor(p, dashboard_id)
    return store.get_viewers(dashboard_id)


@router.put("/dashboards/{dashboard_id}/viewers")
def put_viewers(dashboard_id: str, body: ViewersIn, p: dict[str, Any] = Depends(current_principal)):
    _dashboard_editor(p, dashboard_id)
    with _errors():
        v = check_viewers(body)
    store.save_viewers(dashboard_id, v.users, v.groups, v.emails, v.on_refresh)
    audit(p, "dashboard.viewers.update", "dashboard", dashboard_id, details={"users": len(v.users), "groups": len(v.groups), "emails": len(v.emails)})
    return store.get_viewers(dashboard_id)

