# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The setup companion API (contract: docs/onboarding-contract.md).

Browser sessions only (`/api/onboarding/**` is `NEVER` in `scopes.RULES`). The prefix is self-gated in `rbac.SELF_GATED_PREFIXES`: reading and the personal tour are open to every
signed-in person, and every action re-checks the permission of the feature it touches through the single RBAC resolver (`Ctx.require`), whatever the registry says. Setup state is
the workspace's; the tour is the person's. Nothing here says a step is done: the engine re-computes it from the real system.
"""
from __future__ import annotations

import functools
import logging
import re
import threading
from typing import Any, Callable

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.auth import rbac
from app.notify import service as notify_service
from app.onboarding import engine, presets, profile as profile_mod, registry, sample, selftest, store, tour
from app.onboarding.model import Ctx, Step, StepError
from app.pagination_routes import bounded
from app.routers.settings import current_principal

router = APIRouter(prefix="/api/onboarding", tags=["onboarding"])
log = logging.getLogger("lakehouse.onboarding")

MANAGE = "onboarding.manage"
REASON_MAX = 300
NOTE_MAX = 300
PARAMS_MAX_KEYS = 64
HINT = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")
_selftest_lock = threading.Lock()


def _err(status: int, message: str, code: str | None = None, **extra: Any) -> JSONResponse:
    return JSONResponse({"detail": message, **({"code": code} if code else {}), **extra}, status_code=status)


def guarded(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Answer a StepError, or any store error that carries an HTTP status, as {detail, code} with that status; anything else is a real fault and propagates."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except StepError as e:
            return _err(e.status, str(e), e.code)
        except Exception as e:  # noqa: BLE001
            status = getattr(e, "status", None) or getattr(e, "status_code", None)
            if isinstance(status, int) and 400 <= status < 500 and not isinstance(e, KeyError):
                detail = getattr(e, "detail", None)
                return _err(status, detail if isinstance(detail, str) else str(e))
            raise

    return wrapper


def ctx_of(p: dict[str, Any]) -> Ctx:
    return Ctx(principal=p)


def _clean_note(value: Any, field: str, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise StepError(422, f"{field} must be text.", "invalid")
    text = " ".join(value.split())
    if len(text) > limit:
        raise StepError(422, f"{field} can be at most {limit} characters.", "invalid")
    if any(ord(ch) < 32 or ch in "\u202e\u202d\u200b\u2066\u2067\u2068\u2069" for ch in text):
        raise StepError(422, f"{field} has characters that cannot be shown.", "invalid")
    return text


def _step_or_404(step_id: str, ctx: Ctx, snap: engine.Snapshot) -> Step:
    """The step, or 404 when it does not exist or is not part of this person's view (a person in role mode cannot see steps meant for administrators)."""
    step = registry.by_id().get(step_id)
    if step is None:
        raise StepError(404, "That step does not exist.", "not_found")
    if step.id not in {s.id for s in engine.visible_steps(ctx, snap, tour.can_manage(ctx.pid))}:
        raise StepError(404, "That step does not exist.", "not_found")
    return step


def _answer(step: Step, ctx: Ctx, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    engine.clear_cache()
    snap = engine.snapshot({step.id})
    admin = tour.can_manage(ctx.pid)
    return {**(extra or {}), "step": engine.step_view(step, ctx, snap), "readiness": engine.readiness(snap, detail=admin)}


def _need_manage(ctx: Ctx) -> None:
    ctx.require(MANAGE)


# ------------------------------------------------------------------------------------------------------------------------------------------- state


@router.get("/state", **bounded("one onboarding document; its steps, phases and sample items come from the fixed step registry and the fixed sample dataset"))
@guarded
def get_state(p: dict[str, Any] = Depends(current_principal)):
    return engine.state_for(ctx_of(p))


@router.get("/steps/{step_id}")
@guarded
def get_step(step_id: str, p: dict[str, Any] = Depends(current_principal)):
    ctx = ctx_of(p)
    snap = engine.snapshot({step_id})
    return engine.step_view(_step_or_404(step_id, ctx, snap), ctx, snap)


class ActionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)


@router.post("/steps/{step_id}/action")
@guarded
def run_action(step_id: str, body: ActionBody, p: dict[str, Any] = Depends(current_principal)):
    ctx = ctx_of(p)
    snap = engine.snapshot()
    step = _step_or_404(step_id, ctx, snap)
    action = next((a for a in step.actions if a.id == body.action), None)
    if action is None:
        raise StepError(404, "That action does not exist.", "not_found")
    if action.kind == "link" or action.run is None:
        raise StepError(422, "This action only opens a page. Use the link.", "invalid")
    if len(body.params) > PARAMS_MAX_KEYS:
        raise StepError(422, f"At most {PARAMS_MAX_KEYS} values can be sent.", "invalid")
    ctx.require(*(action.permissions or step.permissions))
    state = snap.states[step.id][0]
    if state == "blocked":
        return _err(409, snap.states[step.id][1], "blocked", blocked_by=[d for d in step.depends_on if d in snap.applicable and d not in snap.ok])
    result = action.run(ctx, body.params)
    if action.writes and result.changed:
        ctx.audit("onboarding.step.action", "onboarding_step", step.id, step.title, {"action": action.id, "ok": result.ok})
        store.mark_step(step.id, "started", "", ctx.username)
    return _answer(step, ctx, {"result": {"ok": result.ok, "changed": result.changed, "message": result.message, "data": result.data}})


class SkipBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = None


def _may_mark(ctx: Ctx, step: Step) -> None:
    if not (ctx.holds(MANAGE) or ctx.holds(*step.permissions)):
        raise StepError(403, "You cannot change this step. Ask an admin.", "forbidden")


@router.post("/steps/{step_id}/skip")
@guarded
def skip_step(step_id: str, body: SkipBody, p: dict[str, Any] = Depends(current_principal)):
    ctx = ctx_of(p)
    snap = engine.snapshot()
    step = _step_or_404(step_id, ctx, snap)
    _may_mark(ctx, step)
    reason = _clean_note(body.reason, "reason", REASON_MAX)
    if step.id in snap.ok:
        raise StepError(409, "This step is already done.", "already_done")
    if store.mark_step(step.id, "skipped", reason, ctx.username):
        ctx.audit("onboarding.step.skip", "onboarding_step", step.id, step.title, {"reason": reason})
    return _answer(step, ctx)


@router.post("/steps/{step_id}/resume")
@guarded
def resume_step(step_id: str, p: dict[str, Any] = Depends(current_principal)):
    ctx = ctx_of(p)
    snap = engine.snapshot()
    step = _step_or_404(step_id, ctx, snap)
    _may_mark(ctx, step)
    if store.clear_step(step.id, only="skipped"):
        ctx.audit("onboarding.step.resume", "onboarding_step", step.id, step.title)
    return _answer(step, ctx)


# ------------------------------------------------------------------------------------------------------------------------------------------- profile


class ProfileBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    industry: str | None = None
    company_size: str | None = None
    team_size: str | None = None
    goals: list[str] | None = None
    sensitivity: str | None = None
    compliance: list[str] | None = None
    region: str | None = None
    deployment: str | None = None
    organization: str | None = None
    job_title: str | None = None


@router.put("/profile")
@guarded
def put_profile(body: ProfileBody, p: dict[str, Any] = Depends(current_principal)):
    ctx = ctx_of(p)
    sent = body.model_dump(exclude_unset=True)
    if not sent:
        raise StepError(422, "Send at least one field to save.", "invalid")
    title = sent.pop("job_title", None) if "job_title" in sent else None
    changed = False
    if "job_title" in body.model_fields_set:
        changed = store.set_tour(ctx.pid, job_title=profile_mod.clean_job_title(title if title is not None else ""))
    saved = store.get_profile()
    if sent:
        ctx.require(MANAGE)
        clean = profile_mod.validate(sent)
        saved, did = profile_mod.save(clean, ctx.username)
        if did:
            ctx.audit("onboarding.profile.update", "workspace", None, None, {"fields": sorted(clean)})
            engine.clear_cache()
        changed = changed or did
    return {"profile": profile_mod.public(saved), "profile_complete": profile_mod.complete(saved), "changed": changed}


# ------------------------------------------------------------------------------------------------------------------------------------------- presets


@router.get("/presets", **bounded("one preview document; its items are the fixed preset registry (at most presets.MAX_ITEMS)"))
@guarded
def get_presets(industry: str | None = Query(default=None, max_length=32), sensitivity: str | None = Query(default=None, max_length=32),
                compliance: str | None = Query(default=None, max_length=120), p: dict[str, Any] = Depends(current_principal)):
    ctx = ctx_of(p)
    _need_manage(ctx)
    return presets.preview(ctx, industry, sensitivity, compliance)


class ApplyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[str] = Field(default_factory=list, max_length=presets.MAX_ITEMS)
    industry: str | None = None
    sensitivity: str | None = None
    compliance: list[str] | None = None
    idempotency_key: str


@router.post("/presets/apply")
@guarded
def apply_presets(body: ApplyBody, p: dict[str, Any] = Depends(current_principal)):
    return presets.apply(ctx_of(p), body.model_dump())


class UndoBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    apply_id: str | None = None


@router.post("/presets/undo")
@guarded
def undo_presets(body: UndoBody | None = None, p: dict[str, Any] = Depends(current_principal)):
    return presets.undo(ctx_of(p), body.apply_id if body else None)


# ------------------------------------------------------------------------------------------------------------------------------------------- sample content


class SampleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset: str | None = None


@router.post("/sample-content")
@guarded
def load_sample(body: SampleBody | None = None, p: dict[str, Any] = Depends(current_principal)):
    ctx = ctx_of(p)
    _need_manage(ctx)
    dataset = body.dataset if body else None
    if dataset is not None and dataset not in sample.DATASETS:
        raise StepError(422, "dataset must be one of: " + ", ".join(sample.DATASETS) + ".", "invalid")
    out = sample.load(ctx, dataset)
    engine.clear_cache()
    return out


@router.delete("/sample-content")
@guarded
def remove_sample(p: dict[str, Any] = Depends(current_principal)):
    ctx = ctx_of(p)
    _need_manage(ctx)
    out = sample.remove(ctx)
    engine.clear_cache()
    return out


# ------------------------------------------------------------------------------------------------------------------------------------------- self-test, readiness, summary


@router.post("/selftest")
@guarded
def run_selftest(p: dict[str, Any] = Depends(current_principal)):
    if not _selftest_lock.acquire(blocking=False):
        return _err(409, "A self-test is already running. Wait for it to finish.", "busy")
    try:
        result = selftest.run(ctx_of(p))
    finally:
        _selftest_lock.release()
    engine.clear_cache()
    return result


@router.get("/readiness", **bounded("one readiness score; remaining steps and phases come from the fixed step registry"))
@guarded
def get_readiness(p: dict[str, Any] = Depends(current_principal)):
    ctx = ctx_of(p)
    admin = tour.can_manage(ctx.pid)
    return {**engine.readiness(engine.snapshot(), detail=admin), "selftest": store.selftest_last() if admin else None}


@router.get("/summary", **bounded("one report document; phases and steps are the fixed registry and applied presets are cut at 50 by store.list_batches"))
@guarded
def get_summary(p: dict[str, Any] = Depends(current_principal)):
    ctx = ctx_of(p)
    _need_manage(ctx)
    return engine.summary(ctx)


# ------------------------------------------------------------------------------------------------------------------------------------------- ask an admin


class AskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step: str = Field(min_length=1, max_length=96)
    note: str | None = None


@router.post("/ask-admin")
@guarded
def ask_admin(body: AskBody, p: dict[str, Any] = Depends(current_principal)):
    ctx = ctx_of(p)
    step = registry.by_id().get(body.step)
    if step is None:
        raise StepError(404, "That step does not exist.", "not_found")
    note = _clean_note(body.note, "note", NOTE_MAX)
    event = "onboarding.help"
    who = ctx.principal.get("display_name") or ctx.username
    payload = {"title": f"{who} asked for help with: {step.title}", "body": note or f"{who} cannot do this step with their role and asks an admin to do it or to give them access.",
               "url": f"/get-started/{step.id}", "kind": "info", "except_id": ctx.pid}
    people, _ = notify_service.audience(event, payload)
    if not people:
        return {"notified": 0, "already": False}
    if store.ask_seen(ctx.pid, step.id, engine.ASK_WINDOW_SECONDS):
        return {"notified": 0, "already": True}
    notify_service.dispatch(event, payload)
    ctx.audit("onboarding.ask_admin", "onboarding_step", step.id, step.title, {"recipients": len(people)})
    return {"notified": len(people), "already": False}


# ------------------------------------------------------------------------------------------------------------------------------------------- tour and settings


class TourBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    completed: StrictBool | None = None
    dismissed: StrictBool | None = None
    reopen: StrictBool | None = None
    hint: str | None = None
    reset_user: str | None = None


@router.put("/tour")
@guarded
def put_tour(body: TourBody, p: dict[str, Any] = Depends(current_principal)):
    ctx = ctx_of(p)
    sent = body.model_fields_set
    if body.hint is not None:
        if sent - {"hint", "dismissed"} or not HINT.match(body.hint):
            raise StepError(422, "Send a hint id (letters, digits, dots, dashes, colons) with dismissed true or false.", "invalid")
        store.set_tour(ctx.pid, hint=(body.hint, True if body.dismissed is None else body.dismissed))
    elif len(sent) != 1:
        raise StepError(422, "Send exactly one of: completed, dismissed, reopen, hint, reset_user.", "invalid")
    elif "completed" in sent:
        store.set_tour(ctx.pid, completed=bool(body.completed))
    elif "dismissed" in sent:
        store.set_tour(ctx.pid, dismissed=bool(body.dismissed))
    elif "reopen" in sent:
        if body.reopen:
            store.set_tour(ctx.pid, completed=False, dismissed=False)
    elif "reset_user" in sent:
        _need_manage(ctx)
        target = body.reset_user or ""
        if not rbac.principal_exists(target):
            raise StepError(404, "That person does not exist.", "not_found")
        if store.reset_tour(target):
            ctx.audit("onboarding.tour.reset", "principal", target)
    else:
        raise StepError(422, "Send exactly one of: completed, dismissed, reopen, hint, reset_user.", "invalid")
    return {"tour": tour.view(ctx)}


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invited_tour_enabled: StrictBool


@router.put("/settings")
@guarded
def put_settings(body: SettingsBody, p: dict[str, Any] = Depends(current_principal)):
    ctx = ctx_of(p)
    _need_manage(ctx)
    before = store.get_settings()
    after = store.save_settings({"invited_tour_enabled": body.invited_tour_enabled}) if before["invited_tour_enabled"] != body.invited_tour_enabled else before
    changed = before != after
    if changed:
        ctx.audit("onboarding.settings.update", "workspace", None, None, {"invited_tour_enabled": body.invited_tour_enabled})
    return {"settings": after, "changed": changed}
