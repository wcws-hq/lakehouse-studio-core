# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Phase 0: tell the workspace who you are, then review what is recommended for it."""
from __future__ import annotations

import uuid
from typing import Any

from app.onboarding import presets, profile as profile_mod, registry, store
from app.onboarding.model import Action, ActionResult, Check, Ctx, Doc, Field, Step, Where, check, item, plural

MANAGE = "onboarding.manage"
DOCS = (Doc("getting-started", "Guided setup", "guided-setup"),)


def _profile_check() -> Check:
    p = store.get_profile() or {}
    wanted = (("industry", "Industry"), ("company_size", "Company size"), ("goals", "Goals"), ("sensitivity", "Data sensitivity"), ("region", "Region"))
    return check(*(item(k, label, bool(p.get(k)), "Set." if p.get(k) else "Not set yet.") for k, label in wanted),
                 note="Team size, compliance rules, deployment and organization name sharpen the recommendations but are optional.")


def _save_profile(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(MANAGE)
    values = {k: params[k] for k in profile_mod.WORKSPACE_FIELDS if k in params and params[k] not in (None, "")}
    if not values:
        raise ProfileEmpty
    clean = profile_mod.validate(values)
    saved, changed = profile_mod.save(clean, ctx.username)
    if changed:
        ctx.audit("onboarding.profile.update", "workspace", None, None, {"fields": sorted(clean)})
    return ActionResult(True, changed, "Profile saved." if changed else "The profile already says this.", {"profile_complete": profile_mod.complete(saved)})


class ProfileEmpty(Exception):
    pass


def _save_profile_action(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.onboarding.model import StepError

    try:
        return _save_profile(ctx, params)
    except ProfileEmpty:
        raise StepError(422, "Choose at least one answer to save.", "invalid") from None


def _clear_profile(ctx: Ctx, params: dict[str, Any]) -> None:
    store.save_profile(None)


def _recommendations_check() -> Check:
    p = store.get_profile()
    if not profile_mod.complete(p):
        return check(item("profile", "Your profile is saved", False, "Answer the profile questions first."))
    bundle = presets.bundle_for(None, None, None)
    rows = []
    for it in registry.items():
        rec = it.recommend(bundle)
        if rec is None:
            continue
        try:
            ok = presets.matches(it.current(), rec)
            detail = "Matches." if ok else "Differs from the recommendation."
        except Exception:  # noqa: BLE001 - an unreadable setting is simply not verified
            ok, detail = False, "Could not be read."
        rows.append(item(it.id, it.label, ok, detail))
    if not rows:
        return check(item("bundle", "Recommended settings", True, "Nothing to change for this profile."))
    differing = sum(1 for r in rows if not r.ok)
    return check(*rows, note=f"{plural(differing, 'setting')} differ from the recommendation." if differing else "Everything recommended is already set.")


def _apply_recommended(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(MANAGE)
    out = presets.apply(ctx, {"idempotency_key": uuid.uuid4().hex})
    n = len(out["applied"])
    skipped = len(out["skipped"])
    msg = (f"Applied {plural(n, 'recommended setting')}." if n else "Everything recommended was already set.") + (f" {plural(skipped, 'setting')} could not be changed here." if skipped else "")
    return ActionResult(True, n > 0, msg, {"applied": n, "skipped": skipped, "apply_id": out["apply_id"]})


def _undo_recommended(ctx: Ctx, params: dict[str, Any]) -> None:
    presets.undo(ctx, None)


STEPS: tuple[Step, ...] = (
    Step(
        id="welcome.profile", phase="welcome", title="Tell us about your organization",
        why="Your industry, the sensitivity of your data and the rules you work under decide which settings are recommended for security, AI and governance.",
        how=("Choose your industry, company size and team size.", "Pick the goals you have for the platform. Steps for goals you skip are hidden until you want them.",
             "Say how sensitive your data is and which compliance rules apply.", "Choose your region and where it runs, then save."),
        check=_profile_check, where=Where("/get-started", "phase:welcome"), permissions=(MANAGE,), docs=DOCS, minutes=2,
        actions=(Action("save_profile", "Save profile", "form", _save_profile_action, (MANAGE,),
                        fields=(Field("industry", "Industry", "select", tuple(profile_mod.INDUSTRIES), True), Field("company_size", "Company size", "select", tuple(profile_mod.COMPANY_SIZES), True),
                                Field("team_size", "Team size", "select", tuple(profile_mod.TEAM_SIZES)), Field("goals", "Goals", "multiselect", tuple(profile_mod.GOALS), True),
                                Field("sensitivity", "Data sensitivity", "select", tuple(profile_mod.SENSITIVITIES), True),
                                Field("compliance", "Compliance rules", "multiselect", tuple(profile_mod.COMPLIANCE)), Field("region", "Region", "select", tuple(profile_mod.REGIONS), True),
                                Field("deployment", "Where it runs", "select", tuple(profile_mod.DEPLOYMENTS)), Field("organization", "Organization name", "text")),
                        description="Saves your answers for the whole workspace. You can change them later.",
                        example={"industry": "healthcare", "company_size": "51-200", "team_size": "6-20", "goals": ["bi", "etl", "governance"], "sensitivity": "regulated", "compliance": ["hipaa"],
                                 "region": "us", "deployment": "cloud_vm", "organization": "Check Org"}, undo=_clear_profile),),
    ),
    Step(
        id="welcome.recommendations", phase="welcome", title="Review the recommended settings",
        why="Each recommendation is a real setting that is checked against the system. Applying them gives you a sensible starting point for your industry in one step, and you can undo them.",
        how=("Open the preview to see each setting, what it is now and what is recommended.", "Read the notes: they say which rule a setting supports and when a number is only guidance.",
             "Choose Apply recommended, or apply them one by one. Anything you skip stays as it is.", "Use Undo to put the previous values back."),
        check=_recommendations_check, where=Where("/get-started", "phase:welcome"), permissions=(MANAGE,), depends_on=("welcome.profile",), docs=DOCS, minutes=3,
        actions=(Action("apply_recommended", "Apply recommended", "apply", _apply_recommended, (MANAGE,), confirm="This changes real security, AI and governance settings. You can undo it afterwards.",
                        description="Applies every recommended setting you are allowed to change. Settings that already match are left alone.", example={}, undo=_undo_recommended),),
    ),
)
