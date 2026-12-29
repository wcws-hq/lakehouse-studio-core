# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Your sessions: the timing the page watches (idle and absolute limits, heartbeat), the list of your signed-in devices with sign out of one or all,
trusted devices and in-app sign-in notices. Browser sessions only: an API token cannot list or end sessions. Mounted by `routers/auth.py`."""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.auth import common, config, store, useragent
from app.auth.middleware import session_id_from
from app.pagination_routes import paged
from app.routers.settings import audit, current_principal

router = APIRouter()

WARN_SECONDS = 120


def session_user(request: Request, p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
    """Security settings change only through a browser session: a leaked API token must not be able to add or remove factors or end sessions."""
    common.enabled_or_400()
    if getattr(request.state, "auth_via", None) != "session":
        raise HTTPException(status_code=403, detail="Sign in with your password to change security settings. API tokens cannot.")
    return p


def _sid(request: Request) -> str:
    sid = session_id_from(common.headers(request))
    if not sid:
        raise HTTPException(status_code=401, detail="Authentication required")
    return sid


def _timing(request: Request, p: dict[str, Any], *, touch: bool) -> dict[str, Any]:
    sid = _sid(request)
    timing = store.touch_session(sid) if touch else store.session_timing(sid)
    if timing is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    mine = next((s for s in store.list_sessions(p["id"]) if s["sid"] == sid), None)
    return {**timing, "id": store.session_ref(sid), "method": mine["method"] if mine else "", "warn_seconds": WARN_SECONDS,
            "notices": store.unseen_notices(p["id"])}


@router.get("/session")
def session_info(request: Request, p: dict[str, Any] = Depends(session_user)):
    """Timing of this session and unseen security notices. Reading it does not extend the idle clock."""
    return _timing(request, p, touch=False)


@router.post("/session/activity")
def session_activity(request: Request, p: dict[str, Any] = Depends(session_user)):
    """The page's heartbeat while the person is using it: restarts the idle clock (the absolute limit never moves)."""
    return _timing(request, p, touch=True)


class NoticeIds(BaseModel):
    ids: list[int] = Field(max_length=50)


@router.post("/notices/seen")
def notices_seen(body: NoticeIds, p: dict[str, Any] = Depends(session_user)):
    store.mark_notices_seen(p["id"], body.ids)
    return {"ok": True}


@router.get("/sessions", **paged("items"))
def list_sessions(request: Request, p: dict[str, Any] = Depends(session_user)):
    current = _sid(request)
    mine_trust = common.current_trusted_device(request, p["id"])
    sessions = []
    for s in store.list_sessions(p["id"]):
        ua = useragent.summarize(s["user_agent"])
        sessions.append({"id": s["ref"], "current": s["sid"] == current, "device": ua, "ip": s["ip"], "method": s["method"], "created_at": s["created_at"],
                         "last_active_at": s["last_active_at"], "expires_at": s["expires_at"]})
    sessions.sort(key=lambda s: (not s["current"], -s["last_active_at"], s["id"]))
    trusted = [{"id": d["id"], "label": d["label"], "created_at": d["created_at"], "expires_at": d["expires_at"], "last_used_at": d["last_used_at"],
                "current": d["id"] == mine_trust} for d in store.list_trusted_devices(p["id"])]
    recent = [{"at": e["at"], "label": e["label"], "ip": e["ip"], "method": e["method"], "outcome": e["outcome"]} for e in store.recent_logins(p["id"])]
    return {"items": sessions, "trusted_devices": trusted, "recent_signins": recent}


@router.delete("/sessions/{ref}")
def revoke_session(ref: str, request: Request, response: Response, p: dict[str, Any] = Depends(session_user)):
    if store.session_ref(_sid(request)) == ref:
        raise HTTPException(status_code=409, detail="This is the session you are using. Sign out instead.")
    if not store.revoke_session_ref(p["id"], ref):
        raise HTTPException(status_code=404, detail="That session is already over")
    audit(p, "auth.session.revoke", "user", p["id"], p["username"])
    return {"ok": True}


@router.post("/sessions/revoke-others")
def revoke_others(request: Request, p: dict[str, Any] = Depends(session_user)):
    store.revoke_principal_sessions(p["id"], keep=_sid(request))
    audit(p, "auth.session.revoke_others", "user", p["id"], p["username"])
    return {"ok": True}


@router.post("/sessions/revoke-all")
def revoke_all(request: Request, response: Response, p: dict[str, Any] = Depends(session_user)):
    """Sign out everywhere, this browser included, and forget every trusted device."""
    store.revoke_principal_sessions(p["id"])
    store.revoke_trusted_devices(p["id"])
    response.delete_cookie(config.SESSION_COOKIE, path="/", httponly=True, samesite="lax", secure=common.secure(request))
    response.delete_cookie(common.TRUST_COOKIE, path=common.TRUST_PATH, httponly=True, samesite="lax", secure=common.secure(request))
    audit(p, "auth.session.revoke_all", "user", p["id"], p["username"])
    return {"ok": True}


@router.delete("/trusted-devices/{device_id}")
def revoke_trusted(device_id: str, p: dict[str, Any] = Depends(session_user)):
    if not store.revoke_trusted_device(p["id"], device_id):
        raise HTTPException(status_code=404, detail="That device is not trusted any more")
    audit(p, "auth.trusted_device.revoke", "user", p["id"], p["username"])
    return {"ok": True}


@router.post("/trusted-devices/revoke-all")
def revoke_all_trusted(p: dict[str, Any] = Depends(session_user)):
    store.revoke_trusted_devices(p["id"])
    audit(p, "auth.trusted_device.revoke_all", "user", p["id"], p["username"])
    return {"ok": True}

