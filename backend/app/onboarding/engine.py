# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Turns the registry plus the real system state into what the web app shows: step states, phase progress, the readiness score, the role-aware step list.

Nothing is stored as done. Every read runs the steps' `check()` functions (side effect free, caller independent) in worker threads with a time limit each and caches the
outcomes for a few seconds; any action clears the cache. A check that raises or times out is shown as "could not verify" and is never green.
"""
from __future__ import annotations

import contextvars
import logging
import queue
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.onboarding import phases, profile as profile_mod, registry, store, tour
from app.onboarding.model import Check, Ctx, Step, plural

log = logging.getLogger("lakehouse.onboarding")

CACHE_TTL = 5.0  # seconds a check outcome is reused
ERROR_TTL = 1.5
CHECK_TIMEOUT = 3.0  # seconds one check may take once it started
BATCH_DEADLINE = 12.0  # seconds for a whole evaluation
WORKERS = 8
UNVERIFIED = "Could not verify right now. Try again in a moment."
TIMED_OUT = "Checking took too long. Try again in a moment."

# Permissions that only administrators of the platform hold. A step whose permissions are all of these is not part of the short tour of a person in role mode.
ADMIN_CLASS = frozenset({"admin.manage", "identity.manage", "identity.read", "account.admin", "engines.manage", "warehouses.manage", "ai.governance.manage", "diagnostics.manage",
                         "diagnostics.read", "audit.read", "onboarding.manage", "pii.erase", "metrics.read"})
ROLE_PHASES = frozenset({"data", "governance", "ai", "analytics", "ml", "automation"})


@dataclass(frozen=True)
class Outcome:
    check: Check | None
    error: str | None
    at: float


_cache: dict[str, Outcome] = {}
_cache_lock = threading.Lock()
_batch_lock = threading.Lock()


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _run_batch(batch: list[Step]) -> dict[str, Outcome]:
    """Run the checks of `batch` in at most WORKERS daemon threads, each in an empty context (no signed-in person, no token cap: the answer is the workspace's, not the caller's)."""
    todo: queue.SimpleQueue[Step] = queue.SimpleQueue()
    for s in batch:
        todo.put(s)
    results: dict[str, Outcome] = {}
    started: dict[str, float] = {}
    finished: dict[str, threading.Event] = {s.id: threading.Event() for s in batch}

    def worker() -> None:
        while True:
            try:
                step = todo.get_nowait()
            except queue.Empty:
                return
            started[step.id] = time.monotonic()
            try:
                results[step.id] = Outcome(contextvars.Context().run(step.check), None, time.monotonic())
            except Exception:  # noqa: BLE001 - a check that fails is "could not verify", never green; the traceback goes to the log, not to the person
                log.exception("onboarding check %s failed", step.id)
                results[step.id] = Outcome(None, UNVERIFIED, time.monotonic())
            finished[step.id].set()

    for n in range(min(WORKERS, len(batch))):
        threading.Thread(target=worker, name=f"onboarding-check-{n}", daemon=True).start()
    deadline = time.monotonic() + BATCH_DEADLINE
    out: dict[str, Outcome] = {}
    for s in batch:
        while True:
            now = time.monotonic()
            if finished[s.id].wait(0.02):
                out[s.id] = results[s.id]
                break
            began = started.get(s.id)
            if now >= deadline or (began is not None and now - began > CHECK_TIMEOUT):
                out[s.id] = Outcome(None, TIMED_OUT, time.monotonic())
                log.warning("onboarding check %s timed out", s.id)
                break
    return out


def outcomes(fresh: set[str] | None = None) -> dict[str, Outcome]:
    """The outcome of every step: from the cache when it is younger than CACHE_TTL, else computed now. Steps named in `fresh` are always computed."""
    fresh = fresh or set()
    with _batch_lock:
        now = time.monotonic()
        with _cache_lock:
            need = [s for s in registry.steps() if s.id in fresh or (o := _cache.get(s.id)) is None
                    or now - o.at > (ERROR_TTL if o.error else CACHE_TTL)]
        if need:
            got = _run_batch(need)
            with _cache_lock:
                _cache.update(got)
        with _cache_lock:
            return {s.id: _cache[s.id] for s in registry.steps()}


# ------------------------------------------------------------------------------------------------------------------------------------------- state


def applies(step: Step, prof: dict[str, Any]) -> bool:
    """Goal gating: a workspace that has not chosen goals yet sees every step (nothing is hidden before the person says what they want)."""
    goals = set(prof.get("goals") or [])
    if step.goals and goals and not goals & set(step.goals):
        return False
    return step.applies is None or bool(step.applies(prof))


def _state(step: Step, out: Outcome, ok_ids: set[str], marks: dict[str, dict[str, Any]], applicable_ids: set[str]) -> tuple[str, str]:
    mark = marks.get(step.id)
    if step.id not in applicable_ids:
        return "not_applicable", "Not part of your goals. Turn it on if you want it."
    check = out.check
    if check is not None and check.ok:
        return "done", f"All {plural(len(check.items), 'check')} pass."
    if mark and mark["status"] == "skipped":
        return "skipped", "Skipped." + (f" {mark['reason']}" if mark["reason"] else "")
    waiting = [d for d in step.depends_on if d in applicable_ids and d not in ok_ids]
    if waiting:
        titles = [registry.by_id()[d].title for d in waiting]
        return "blocked", "Do this first: " + ", ".join(titles) + "."
    if out.error or check is None:
        return ("in_progress" if mark else "not_started"), out.error or UNVERIFIED
    ok_n = sum(1 for i in check.items if i.ok)
    if check.needs_input:
        first = next((i.detail for i in check.items if not i.ok and i.detail), "")
        return "needs_input", "Needs something from you." + (f" {first}" if first else "")
    if ok_n or mark:
        return "in_progress", f"{ok_n} of {plural(len(check.items), 'check')} pass."
    return "not_started", f"{plural(len(check.items), 'check')} to go."


def _actions(step: Step, ctx: Ctx) -> list[dict[str, Any]]:
    out = []
    for a in step.actions:
        allowed = a.kind == "link" or ctx.holds(*(a.permissions or step.permissions))
        out.append({"id": a.id, "label": a.label, "kind": a.kind, "href": a.href, "description": a.description, "confirm": a.confirm, "external": a.external, "allowed": allowed,
                    "fields": [{"name": f.name, "label": f.label, "type": f.type, "options": [list(o) for o in f.options], "required": f.required, "default": f.default,
                                "help": f.help} for f in a.fields]})
    return out


def _view(step: Step, out: Outcome, state: str, detail: str, ctx: Ctx, marks: dict[str, dict[str, Any]], applicable_ids: set[str], ok_ids: set[str]) -> dict[str, Any]:
    mark = marks.get(step.id) or {}
    check = out.check
    return {
        "id": step.id, "phase": step.phase, "title": step.title, "why": step.why, "how": list(step.how), "state": state, "state_detail": detail,
        "checks": [{"id": i.id, "label": i.label, "ok": i.ok, "detail": i.detail} for i in (check.items if check else ())], "note": check.note if check else "",
        "actions": _actions(step, ctx), "can_act": ctx.holds(*step.permissions), "permissions": list(step.permissions),
        "where": {"route": step.where.route, "target": step.where.target},
        "docs": [{"doc": d.slug, "anchor": d.anchor, "label": d.label} for d in step.docs], "learn": list(step.learn),
        "depends_on": list(step.depends_on), "blocked_by": [d for d in step.depends_on if d in applicable_ids and d not in ok_ids] if state == "blocked" else [],
        "optional": step.optional, "external": step.external, "minutes": step.minutes,
        "skipped_reason": (mark.get("reason") or None) if state == "skipped" else None, "skipped_by": mark.get("by") if state == "skipped" else None,
        "skipped_at": mark.get("at") if state == "skipped" else None,
        "error": out.error, "ask_admin_sent": store.ask_recent(ctx.pid, step.id, ASK_WINDOW_SECONDS),
    }


ASK_WINDOW_SECONDS = 3600


@dataclass(frozen=True)
class Snapshot:
    """Everything computed once for one request."""
    profile: dict[str, Any]
    outcomes: dict[str, Outcome]
    marks: dict[str, dict[str, Any]]
    applicable: set[str]
    ok: set[str]
    states: dict[str, tuple[str, str]]


def snapshot(fresh: set[str] | None = None) -> Snapshot:
    prof = profile_mod.effective()
    outs = outcomes(fresh)
    marks = store.step_states()
    applicable = {s.id for s in registry.steps() if applies(s, prof)}
    ok = {sid for sid, o in outs.items() if o.check is not None and o.check.ok}
    states = {s.id: _state(s, outs[s.id], ok, marks, applicable) for s in registry.steps()}
    return Snapshot(prof, outs, marks, applicable, ok, states)


# ------------------------------------------------------------------------------------------------------------------------------------------- readiness


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def readiness(snap: Snapshot, *, detail: bool = True) -> dict[str, Any]:
    """The share (0 to 100) of applicable, non-optional steps that pass right now. Skipped, needs-input, blocked and not-started steps count as not done and are listed."""
    counted = [s for s in registry.steps() if s.id in snap.applicable and not s.optional]
    done = [s for s in counted if s.id in snap.ok]
    score = round(100 * len(done) / len(counted)) if counted else 100
    remaining = []
    for s in counted:
        if s.id in snap.ok:
            continue
        state, _ = snap.states[s.id]
        remaining.append({"step_id": s.id, "title": s.title, "why": s.why, "state": state, "phase": s.phase,
                          "skipped_reason": (snap.marks.get(s.id) or {}).get("reason") or None if state == "skipped" else None})
    by_phase = []
    for p in phases.PHASES:
        mine = [s for s in counted if s.phase == p.id]
        by_phase.append({"id": p.id, "score": round(100 * sum(1 for s in mine if s.id in snap.ok) / len(mine)) if mine else 100})
    return {"score": score, "computed_at": _now(), "remaining": remaining if detail else [], "by_phase": by_phase if detail else []}


# ------------------------------------------------------------------------------------------------------------------------------------------- views


def _role_visible(step: Step, snap: Snapshot, ctx: Ctx) -> bool:
    """In role mode a person sees the steps of the "use the platform" phases they can complete themselves; steps meant for administrators stay out of their way."""
    if step.id not in snap.applicable or step.phase not in ROLE_PHASES or step.external:
        return False
    if not step.permissions:
        return True
    if all(p in ADMIN_CLASS for p in step.permissions):
        return False
    return ctx.holds(*step.permissions)


def step_view(step: Step, ctx: Ctx, snap: Snapshot) -> dict[str, Any]:
    state, detail = snap.states[step.id]
    return _view(step, snap.outcomes[step.id], state, detail, ctx, snap.marks, snap.applicable, snap.ok)


def visible_steps(ctx: Ctx, snap: Snapshot, admin: bool) -> list[Step]:
    return [s for s in registry.steps() if admin or _role_visible(s, snap, ctx)]


def phase_summary(shown: list[Step], snap: Snapshot, admin: bool) -> list[dict[str, Any]]:
    out = []
    for p in phases.PHASES:
        mine = [s for s in shown if s.phase == p.id and s.id in snap.applicable]
        if not admin and not any(s.phase == p.id for s in shown):
            continue
        done = sum(1 for s in mine if s.id in snap.ok)
        total = len(mine)
        state = "done" if total == done else ("in_progress" if done or any(snap.states[s.id][0] in ("in_progress", "needs_input", "skipped") for s in mine) else "not_started")
        out.append({"id": p.id, "number": p.number, "title": p.title, "summary": p.summary, "total": total, "done": done, "percent": round(100 * done / total) if total else 100,
                    "state": state})
    return out


def next_step(shown: list[Step], snap: Snapshot, ctx: Ctx) -> str | None:
    for s in shown:
        state = snap.states[s.id][0]
        if state in ("not_started", "in_progress") and not s.optional and ctx.holds(*s.permissions):
            return s.id
    for s in shown:
        if snap.states[s.id][0] == "needs_input" and ctx.holds(*s.permissions):
            return s.id
    return None


def state_for(ctx: Ctx) -> dict[str, Any]:
    from app.env import runtime  # local: the environment package imports the stores

    admin = tour.can_manage(ctx.pid)
    snap = snapshot()
    shown = visible_steps(ctx, snap, admin)
    prof = store.get_profile()
    env = runtime.current()
    mine = store.get_tour(ctx.pid)
    from app.onboarding import sample  # local: the sample loader imports most stores

    body: dict[str, Any] = {
        "mode": "admin" if admin else "role", "can_manage": admin, "read_only": bool(env and env["read_only"]), "disclaimer": DISCLAIMER,
        "person": {"id": ctx.pid, "display_name": ctx.principal.get("display_name") or ctx.username, "job_title": mine["job_title"], "theme": mine["theme"] or None,
                   "roles": [r["name"] for r in ctx.principal.get("roles", [])]},
        "profile": profile_mod.public(prof), "profile_complete": profile_mod.complete(prof), "options": profile_mod.options(),
        "phases": phase_summary(shown, snap, admin), "steps": [step_view(s, ctx, snap) for s in shown],
        "hidden_steps": sum(1 for s in registry.steps() if s.id in snap.applicable and s not in shown),
        "next_step": next_step(shown, snap, ctx), "readiness": readiness(snap, detail=admin), "presets": preset_summary(),
        "sample": sample.status() if admin else {"loaded": False, "items": []}, "tour": tour.view(ctx),
    }
    if admin:
        body["settings"] = store.get_settings()
    return body


DISCLAIMER = ("Presets are starting points chosen to be a sensible first setup for your industry. They are not legal advice and do not make you compliant on their own. "
              "Ask your compliance or legal team to review the final configuration.")


def preset_summary() -> dict[str, Any]:
    batches = store.list_batches()
    live = next((b for b in batches if not b["undone_at"] and b["items"]), None)
    return {"undoable": live is not None, "last_applied_at": live["at"] if live else None, "last_applied_by": live["by"] if live else None}


def summary(ctx: Ctx) -> dict[str, Any]:
    from app.onboarding import sample  # local: see state_for

    snap = snapshot()
    prof = store.get_profile()
    groups = []
    for p in phases.PHASES:
        mine = [s for s in registry.steps() if s.phase == p.id]
        groups.append({"id": p.id, "title": p.title, "steps": [
            {"id": s.id, "title": s.title, "state": snap.states[s.id][0], "state_detail": snap.states[s.id][1],
             "skipped_reason": (snap.marks.get(s.id) or {}).get("reason") or None if snap.states[s.id][0] == "skipped" else None} for s in mine]})
    batches = [{"apply_id": b["apply_id"], "at": b["at"], "by": b["by"], "items": [i["label"] for i in b["items"]], "undone": bool(b["undone_at"])} for b in store.list_batches()]
    from app.stores import settings as settings_store

    return {"generated_at": _now(), "workspace": settings_store.get_setting("workspace_name"), "profile": profile_mod.public(prof), "readiness": readiness(snap), "phases": groups,
            "presets": {"applied": batches}, "sample": sample.status(), "selftest": store.selftest_last(), "signoff": store.signoff(),
            "next": [{"label": "Open the Learn courses", "href": "/learn"}, {"label": "Read the documentation", "href": "/help"}, {"label": "Open the setup companion", "href": "/get-started"}]}
