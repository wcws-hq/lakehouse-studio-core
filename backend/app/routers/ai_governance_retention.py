# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""AI content retention and the names tool allow-lists match: /api/ai-governance/tool-catalog, /retention (what the policies keep, legal hold, schedule), /retention/runs (history) and POST /retention/run.

Reading needs `ai.governance.manage` or `ai.activity.read`; starting a run needs `ai.governance.manage`. A real run (not a dry run) must be confirmed by
sending `confirm: "purge"`. Starting a run while one is going returns the one in progress (`started: false`) instead of starting another. The job itself
(what is purged, which policy applies, legal hold) is `app/ai/governance/purge.py`; legal hold is a flag of the policy template, so it has no endpoint here."""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from app import pagination as pg
from app.ai.governance import enforce, purge
from app.pagination_routes import paged
from app.routers.settings import require

router = APIRouter(prefix="/api/ai-governance", tags=["ai-governance"])

PAGE_DEFAULT, PAGE_MAX = 50, 200
manage = require("ai.governance.manage")
read = require("ai.governance.manage", "ai.activity.read")


class RunIn(BaseModel):
    dry_run: bool = True
    confirm: str | None = None


TOOL_KINDS = ("sql", "vyx", "vector", "skill", "builtin", "agent")  # the order `enforce.tool_catalog` builds the list in


@router.get("/tool-catalog", **paged("tools"))
def tool_catalog(_p: dict[str, Any] = Depends(read)):
    """The tool and MCP server names the policy allow-lists (`tools.allowed_tools`, `tools.allowed_mcp_servers`) match against, for the template editor."""
    out = enforce.tool_catalog()
    out["tools"].sort(key=lambda t: (TOOL_KINDS.index(t["kind"]), t["name"], t["source"]))  # deterministic for paging; kinds keep their order
    return out


@router.get("/retention")
def retention(_p: dict[str, Any] = Depends(read)):
    return purge.overview()


@router.get("/retention/runs", **paged("items", mode="native", default=PAGE_DEFAULT, maximum=PAGE_MAX))
def retention_runs(request: Request, limit: int = Query(PAGE_DEFAULT, ge=1, le=PAGE_MAX), offset: int = Query(0, ge=0), _p: dict[str, Any] = Depends(read)):
    pager = pg.from_request(request, default=PAGE_DEFAULT, maximum=PAGE_MAX, exclusive=("offset",))
    if pager.active:  # page_size / page_token: a run is added at the head while the history is read, so a page resumes after the last (ts, rowid) seen
        rows, total = purge.list_runs_after(pager.size + 1, pg.sql_after(["ts", "rowid"], pager))
        page, token = pg.keyset_finish(pager, rows, lambda r: [r["ts"], r["rid"]])
        return {"items": [{k: v for k, v in r.items() if k != "rid"} for r in page], "total": total, "limit": pager.size, "offset": 0, **({pg.NEXT_TOKEN: token} if token else {})}
    items, total = purge.list_runs(limit, offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.post("/retention/run")
def run_retention(body: RunIn, p: dict[str, Any] = Depends(manage)):
    """Start a purge (a dry run unless `dry_run` is false) and return its row, which finishes in the background; read it from /retention/runs."""
    if not body.dry_run and body.confirm != purge.CONFIRM_WORD:
        raise HTTPException(status_code=400, detail=f"A real purge deletes content for good. Send confirm: \"{purge.CONFIRM_WORD}\" to run it, or dry_run: true to only count.")
    try:
        run = purge.run_purge(body.dry_run, trigger="manual", actor=p, background=True)
    except purge.PurgeBusy as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    joined = run.pop("joined")
    return {"run": run, "started": not joined}
