# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Help center: the markdown documentation of `docs/` (see app/helpdocs.py). Read-only, for every signed-in user.

The documents are not secret, but like every other /api route they sit behind the normal sign-in.
"""
from fastapi import APIRouter, HTTPException, Query

from app import helpdocs
from app.pagination_routes import bounded

router = APIRouter(prefix="/api/help", tags=["help"])


def _ref(d: helpdocs.Doc | None) -> dict | None:
    return {"slug": d.slug, "title": d.title} if d else None


@router.get("/docs", **bounded("the help documents shipped with the application (files in the docs directory), fixed at build time"))
def list_docs():
    """Documents in display order. `missing` names the documents the display order lists that are not on disk."""
    return {
        "items": [{"slug": d.slug, "title": d.title, "group": d.group, "summary": d.summary} for d in helpdocs.all_docs()],
        "missing": helpdocs.missing(),
    }


@router.get("/docs/{slug}")
def get_doc(slug: str):
    found = helpdocs.get(slug)
    if not found:
        raise HTTPException(404, "No such document")
    doc, prev, nxt = found
    return {"slug": doc.slug, "title": doc.title, "group": doc.group, "markdown": doc.markdown,
            "headings": doc.headings, "prev": _ref(prev), "next": _ref(nxt)}


@router.get("/search", **bounded("at most helpdocs.MAX_RESULTS (30) ranked sections, enforced in helpdocs.search"))
def search(q: str = Query(..., min_length=1, max_length=200)):
    """Ranked sections that contain the query terms. `terms` are the words the page highlights in the snippets."""
    terms, hits = helpdocs.search(q)
    return {"query": q, "terms": terms, "items": hits}
