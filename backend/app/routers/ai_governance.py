# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""AI governance templates and where they apply: /api/ai-governance/templates, /assignments, /effective, /plain-summary.

Reading needs `ai.governance.manage` or `ai.activity.read`, changing needs `ai.governance.manage`. The permission checks are dependencies, so they answer
before the body of a request is looked at. Activity, test prompt and review live in `ai_governance_guard.py`, retention in `ai_governance_retention.py`,
under the same prefix. The templates and assignments are in `app/ai/governance/templates.py`; this file validates scopes, audits changes and maps errors."""
import re
from contextlib import contextmanager
from typing import Any, Iterator, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from app import pagination as pg
from app.ai.governance import effective, plain, templates
from app.ai.governance.scope import AiScope
from app.pagination_routes import paged
from app.routers.settings import audit, require
from app.stores import agents as agent_store
from app.stores import ai as ai_store
from app.stores import vyx as vyx_store

router = APIRouter(prefix="/api/ai-governance", tags=["ai-governance"])

PAGE_DEFAULT, PAGE_MAX = 50, 200
manage = require("ai.governance.manage")
read = require("ai.governance.manage", "ai.activity.read")
EXPORT_TYPES = {"yaml": "application/yaml", "json": "application/json"}


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except templates.TemplateError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e


def _page(limit: int = Query(PAGE_DEFAULT, ge=1, le=PAGE_MAX), offset: int = Query(0, ge=0)) -> tuple[int, int]:
    return limit, offset


def _target(out: dict[str, Any]) -> dict[str, Any]:
    return {"target_type": "ai_governance_template", "target_id": out["id"], "target_name": out["name"]}


def _check_scope_exists(kind: str, scope_id: str) -> None:
    """A space, agent or endpoint a policy is attached to must exist (404 otherwise). The workspace scope is always there."""
    found = {"space": lambda: vyx_store.get_space(scope_id), "agent": lambda: agent_store.get_agent(scope_id),
             "endpoint": lambda: ai_store.get_model_by_alias(scope_id), "workspace": lambda: True}
    if kind not in found:
        raise HTTPException(status_code=422, detail=f"scope_kind is one of {', '.join(templates.SCOPE_KINDS)}.")
    if not found[kind]():
        raise HTTPException(status_code=404, detail=f"There is no {kind} '{scope_id}'.")


# ---------------------------------------------------------------------- templates

class TemplateIn(BaseModel):
    name: str
    description: str = ""
    body: dict[str, Any] | None = None
    base: str | None = Field(default=None, description="id of a template to start from when no body is given")


class TemplateEdit(BaseModel):
    body: dict[str, Any] | None = None
    description: str | None = None
    note: str | None = None
    expected_version: int | None = Field(default=None, ge=1)


class RollbackIn(BaseModel):
    to_version: int = Field(ge=1)
    expected_version: int | None = Field(default=None, ge=1)


class CloneIn(BaseModel):
    name: str | None = None
    description: str | None = None


class ImportIn(BaseModel):
    text: str
    dry_run: bool = False


class SummaryIn(BaseModel):
    body: dict[str, Any]


@router.get("/templates", **paged("items", mode="offset", default=PAGE_DEFAULT, maximum=PAGE_MAX - 1))
def list_templates(include_archived: bool = False, page: tuple[int, int] = Depends(_page), _p: dict[str, Any] = Depends(read)):
    limit, offset = page
    with _errors():
        items, total = templates.list_templates(limit=limit, offset=offset, include_archived=include_archived)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.post("/templates")
def create_template(body: TemplateIn, response: Response, p: dict[str, Any] = Depends(manage)):
    with _errors():
        out, created = templates.create_template(name=body.name, description=body.description, body=body.body, base_id=body.base, actor=p["username"])
    response.status_code = 201 if created else 200
    if created:
        audit(p, "ai.governance.template.create", details={"version": 1, "base": body.base}, **_target(out))
    return out


# Registered before /templates/{template_id}/... so `import` is never read as an id.
@router.post("/templates/import")
def import_template(body: ImportIn, p: dict[str, Any] = Depends(manage)):
    with _errors():
        out = templates.import_text(body.text, dry_run=body.dry_run, actor=p["username"])
    if out["status"] != "unchanged" and not body.dry_run:
        audit(p, "ai.governance.template.import", details={"status": out["status"], "version": out["version"], "changes": len(out["diff"])}, **_target(out["template"]))
    return out


@router.post("/plain-summary")
def plain_summary(body: SummaryIn, _p: dict[str, Any] = Depends(manage)):
    """The plain sentences of a policy that is being edited, for the live preview. A body that does not validate answers 422 with the field paths."""
    with _errors():
        canon = templates.canonical(body.body)
    return {"summary": plain.summarize(canon), "body": canon}


@router.get("/templates/{template_id}")
def get_template(template_id: str, _p: dict[str, Any] = Depends(read)):
    with _errors():
        return templates.get_template(template_id)


@router.put("/templates/{template_id}")
def edit_template(template_id: str, body: TemplateEdit, p: dict[str, Any] = Depends(manage)):
    """A body that differs from the current one adds a version; the same body changes nothing and returns the current version."""
    with _errors():
        out, changed = templates.update_template(template_id, body=body.body, description=body.description, note=body.note,
                                                 expected_version=body.expected_version, actor=p["username"])
    if changed:
        audit(p, "ai.governance.template.version", details={"version": out["current_version"], "note": body.note or ""}, **_target(out))
    return out


@router.delete("/templates/{template_id}")
def archive_template(template_id: str, p: dict[str, Any] = Depends(manage)):
    with _errors():
        out, done = templates.archive(template_id)
    if done:
        audit(p, "ai.governance.template.archive", **_target(out))
    return out


@router.get("/templates/{template_id}/versions", **paged("items", mode="native", default=PAGE_DEFAULT, maximum=PAGE_MAX - 1, ident=("version",)))
def list_versions(request: Request, template_id: str, page: tuple[int, int] = Depends(_page), _p: dict[str, Any] = Depends(read)):
    limit, offset = page
    pager = pg.from_request(request, default=PAGE_DEFAULT, maximum=PAGE_MAX - 1, exclusive=("offset",))
    if pager.active:  # page_size / page_token: newest version first by the version number, which is unique within the template and only grows, so a version saved while someone pages never shifts a page
        with _errors():
            rows, current = templates.list_versions(template_id, limit=pager.size + 1, offset=0, after=pg.sql_after(["version"], pager))
        items, token = pg.keyset_finish(pager, rows, lambda v: [v["version"]])
        return {"items": items, "total": current, "limit": pager.size, "offset": 0, **({pg.NEXT_TOKEN: token} if token else {})}
    with _errors():
        items, total = templates.list_versions(template_id, limit=limit, offset=offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/templates/{template_id}/versions/{version}")
def get_version(template_id: str, version: int, _p: dict[str, Any] = Depends(read)):
    with _errors():
        return templates.get_version(template_id, version)


@router.get("/templates/{template_id}/diff")
def diff_versions(template_id: str, from_: int = Query(alias="from", ge=1), to: int = Query(ge=1), _p: dict[str, Any] = Depends(read)):
    with _errors():
        return {"from": from_, "to": to, "changes": templates.diff_versions(template_id, from_, to)}


@router.post("/templates/{template_id}/rollback")
def rollback_template(template_id: str, body: RollbackIn, p: dict[str, Any] = Depends(manage)):
    """A new version with the body of an old one; nothing is rewritten. Rolling back to what is already current changes nothing."""
    with _errors():
        out, done = templates.rollback(template_id, body.to_version, expected_version=body.expected_version, actor=p["username"])
    if done:
        audit(p, "ai.governance.template.rollback", details={"to_version": body.to_version, "version": out["current_version"]}, **_target(out))
    return out


@router.post("/templates/{template_id}/clone")
def clone_template(template_id: str, response: Response, body: CloneIn | None = None, p: dict[str, Any] = Depends(manage)):
    body = body or CloneIn()
    with _errors():
        out, created = templates.clone(template_id, name=body.name, description=body.description, actor=p["username"])
    response.status_code = 201 if created else 200
    if created:
        audit(p, "ai.governance.template.create", details={"version": 1, "cloned_from": template_id}, **_target(out))
    return out


@router.get("/templates/{template_id}/export")
def export_template(template_id: str, format: Literal["yaml", "json"] = "yaml", version: int | None = Query(default=None, ge=1), _p: dict[str, Any] = Depends(read)):
    with _errors():
        filename, document = templates.export_text(template_id, format, version)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", filename).strip("_") or f"template.{format}"
    return Response(document, media_type=EXPORT_TYPES[format], headers={"Content-Disposition": f'attachment; filename="{safe}"'})


# ---------------------------------------------------------------------- assignments

class AssignIn(BaseModel):
    scope_kind: Literal["workspace", "space", "agent", "endpoint"]
    scope_id: str
    template_id: str
    pinned_version: int | None = Field(default=None, ge=1, description="null follows the latest version of the template")


@router.get("/assignments", **paged("items", mode="offset", default=PAGE_DEFAULT, maximum=PAGE_MAX - 1))
def list_assignments(page: tuple[int, int] = Depends(_page), _p: dict[str, Any] = Depends(read)):
    limit, offset = page
    with _errors():
        items, total = templates.list_assignments(limit=limit, offset=offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.put("/assignments")
def set_assignment(body: AssignIn, p: dict[str, Any] = Depends(manage)):
    """Point the workspace (`scope_id` `*`), a Vyx space, an agent or a gateway endpoint at a template. Setting what is already set changes nothing."""
    with _errors():
        scope_id = body.scope_id.strip()
        _check_scope_exists(body.scope_kind, scope_id)
        out, done = templates.set_assignment(scope_kind=body.scope_kind, scope_id=scope_id, template_id=body.template_id, pinned_version=body.pinned_version, actor=p["username"])
    if done:
        audit(p, "ai.governance.assign", "ai_governance_scope", f"{out['scope_kind']}:{out['scope_id']}", out["template_name"],
              {"scope_kind": out["scope_kind"], "scope_id": out["scope_id"], "template_id": out["template_id"], "pinned_version": out["pinned_version"]})
    return out


@router.delete("/assignments/{scope_kind}/{scope_id:path}")
def delete_assignment(scope_kind: str, scope_id: str, p: dict[str, Any] = Depends(manage)):
    """Remove a scope's own assignment; the scope then follows the next one up. Removing what is not there answers `removed: false`."""
    with _errors():
        removed = templates.delete_assignment(scope_kind, scope_id)
    if removed:
        audit(p, "ai.governance.assign", "ai_governance_scope", f"{scope_kind}:{scope_id}", None, {"scope_kind": scope_kind, "scope_id": scope_id, "removed": True})
    return {"removed": removed}


# ---------------------------------------------------------------------- effective policy

@router.get("/effective")
def get_effective(space: str | None = None, agent: str | None = None, endpoint: str | None = None, _p: dict[str, Any] = Depends(read)):
    """The policy that applies to a call for this space, agent and endpoint (all optional), where it comes from and which scopes were looked at."""
    for kind, value in (("space", space), ("agent", agent), ("endpoint", endpoint)):
        if value:
            _check_scope_exists(kind, value)
    return effective.describe(AiScope(space or None, agent or None, endpoint or None))
