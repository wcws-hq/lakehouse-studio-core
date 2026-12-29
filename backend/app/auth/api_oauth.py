# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The consent step of the OAuth authorization code flow and the person's list of authorized applications (`/api/auth/oauth/...`, mounted by `routers/auth.py`).

`/oidc/v1/authorize` (`oauth_u2m.py`) only parks the program's request and sends the browser to the consent page of the web app. The page asks `GET /requests/{id}` who is asking
for what and answers with `POST /requests/{id}/decision`. Both need a browser session, so the sign-in the person already has (password, second factor, single sign-on or passkey)
is what stands behind an Allow: an API token, an OAuth access token or a kernel cannot approve a program, and a person who is not signed in is sent to the sign-in page first. The
form is protected three ways: the session cookie is SameSite=Lax and a change needs an allowed Origin (middleware), the request carries a secret that only this signed-in
read returns, and the answer consumes the request. An Allow returns the loopback address to open with the one-time code; it never creates a session, so there is nothing to fix.
"""
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import oauth_u2m
from app.auth.api_sessions import session_user
from app.pagination_routes import paged
from app.routers.settings import audit
from app.stores import oauth_u2m as store
from app.stores import settings as settings_store

router = APIRouter(prefix="/oauth")


def _eligible(p: dict[str, Any]) -> None:
    reason = oauth_u2m.person_reason(p["id"])
    if reason == "mfa_enrollment_required":
        raise HTTPException(status_code=403, detail="Your account administrator requires a second factor. Add an authenticator app or a passkey in your profile, then start again.")
    if reason:
        raise HTTPException(status_code=403, detail="This account cannot sign programs in.")
    if not settings_store.token_policy()["enabled"]:
        raise HTTPException(status_code=403, detail="An administrator turned off API tokens, so programs cannot sign in as you.")


def _scope_view(scope: str) -> dict[str, str]:
    label, description = store.SCOPE_LABELS[scope]
    return {"id": scope, "label": label, "description": description}


@router.get("/requests/{rid}")
def get_request(rid: str, p: dict[str, Any] = Depends(session_user)):
    """What the consent page shows: the program, what it asks for, where the browser goes afterwards and who is signed in. `csrf` goes back with the answer."""
    _eligible(p)
    try:
        r = store.get_request(rid)
    except settings_store.NotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return {"client": {"id": r["client_id"], "name": r["client_name"]}, "scopes": [_scope_view(s) for s in r["scopes"]], "redirect_uri": r["redirect_uri"],
            "person": {"username": p["username"], "display_name": p["display_name"] or p["username"]}, "expires_at": r["expires_at"], "csrf": r["csrf"]}


class Answer(BaseModel):
    decision: Literal["allow", "deny"]
    csrf: str = Field(min_length=1, max_length=200)


@router.post("/requests/{rid}/decision")
def answer(rid: str, body: Answer, p: dict[str, Any] = Depends(session_user)):
    """Allow or Deny. The answer is `{"redirect_to": "http://localhost:<port>/?code=...&state=..."}` (or `error=access_denied`); the page opens it. The request is consumed."""
    allow = body.decision == "allow"
    if allow:
        _eligible(p)
    try:
        d = store.decide(rid, body.csrf, p["id"], allow)
    except settings_store.NotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except settings_store.Invalid as e:
        raise HTTPException(status_code=403 if "not valid" in str(e) else 400, detail=str(e)) from e
    audit(p, "oauth.consent.allow" if allow else "oauth.consent.deny", "user", p["id"], p["username"], {"client_id": d.client_id, "scope": store.scope_text(d.scopes)},
          "success" if allow else "denied")
    if d.code is None:
        return {"redirect_to": oauth_u2m.landing_url(d.redirect_uri, {"error": "access_denied", "error_description": "The person did not allow it.", "state": d.state})}
    return {"redirect_to": oauth_u2m.landing_url(d.redirect_uri, {"code": d.code, "state": d.state})}


@router.get("/grants", **paged("items"))
def list_grants(p: dict[str, Any] = Depends(session_user)):
    """The programs signed in as you, newest first: what Settings shows under Authorized applications."""
    return {"items": store.list_grants(p["id"])}


@router.delete("/grants/{gid}")
def revoke_grant(gid: str, p: dict[str, Any] = Depends(session_user)):
    """Sign a program out: its refresh tokens and access tokens stop working at once."""
    try:
        view = store.revoke_grant(p["id"], gid)
    except settings_store.NotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    audit(p, "oauth.grant.revoke", "user", p["id"], p["username"], {"client_id": view["client_id"], "grant_id": gid, "by": "the person"})
    return {"ok": True}
