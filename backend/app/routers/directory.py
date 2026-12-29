# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The people and group picker: what a share, access or owner dialog needs to find someone, and nothing more.

Everyone signed in may use it, because sharing something with a person needs no directory rights. It is NOT a directory listing: a search needs at least
`MIN_QUERY` characters, returns at most `MAX_LIMIT` rows (default `DEFAULT_LIMIT`), covers active principals only, and every row is reduced to an id, a display
name and a username (a group: an id and a name). Roles, group memberships, members, owners and activity come only from the full endpoints under `/api/settings`
and `/api/rbac`, which need `identity.read`, `identity.manage` or `admin.manage`. `ids` (or `usernames`, for pages that hold a username and show a name) resolves
principals a screen already holds, at most `MAX_LOOKUP` at a time.
"""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.pagination_routes import bounded
from app.routers.settings import current_principal
from app.stores import settings as store

router = APIRouter(prefix="/api/directory", tags=["directory"])

MIN_QUERY = 2
DEFAULT_LIMIT = 10
MAX_LIMIT = 20
MAX_LOOKUP = 50
KINDS = ("user", "group", "service_principal")


def _kinds(raw: str) -> tuple[str, ...]:
    wanted = tuple(dict.fromkeys(k.strip() for k in raw.split(",") if k.strip()))
    if not wanted or any(k not in KINDS for k in wanted):
        raise HTTPException(status_code=422, detail=f"kinds must be a comma separated list of {', '.join(KINDS)}")
    return wanted


def _list(raw: str, what: str) -> list[str]:
    given = list(dict.fromkeys(i.strip() for i in raw.split(",") if i.strip()))
    if len(given) > MAX_LOOKUP:
        raise HTTPException(status_code=422, detail=f"Look up at most {MAX_LOOKUP} {what} at a time.")
    if any(len(i) > 254 for i in given):
        raise HTTPException(status_code=422, detail=f"A value in {what} is too long.")
    return given


@router.get("/principals", **bounded("a picker, not a listing: search returns at most MAX_LIMIT (20) rows (limit le=20), a lookup at most MAX_LOOKUP (50) ids or usernames"))
def principals(response: Response, q: str | None = Query(None, max_length=100), ids: str | None = Query(None, max_length=4000),
               usernames: str | None = Query(None, max_length=16000), kinds: str = Query("user,group", max_length=60),
               limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT), _p: dict[str, Any] = Depends(current_principal)):
    """Search by `q` (at least 2 characters), or resolve `ids` or `usernames` (comma separated, at most 50). Give exactly one of the three."""
    response.headers["Cache-Control"] = "no-store"
    wanted_kinds = _kinds(kinds)
    if sum(v is not None for v in (q, ids, usernames)) > 1:
        raise HTTPException(status_code=422, detail="Give one of q, ids or usernames.")
    if ids is not None:
        return store.directory_lookup(wanted_kinds, ids=_list(ids, "ids"), limit=MAX_LOOKUP)
    if usernames is not None:
        return store.directory_lookup(wanted_kinds, usernames=_list(usernames, "usernames"), limit=MAX_LOOKUP)
    text = (q or "").strip()
    if len(text) < MIN_QUERY:
        raise HTTPException(status_code=422, detail=f"Type at least {MIN_QUERY} characters to search.")
    return store.directory_lookup(wanted_kinds, query=text, limit=limit)
