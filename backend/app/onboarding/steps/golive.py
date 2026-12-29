# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Phase 13: prove the platform works end to end, then record that somebody reviewed what is left."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.onboarding import store
from app.onboarding.model import Action, ActionResult, Check, Ctx, Doc, Step, Where, check, item, plural

MANAGE = "onboarding.manage"
DOCS = (Doc("getting-started", "Guided setup", "guided-setup"),)
SELFTEST_FRESH_DAYS = 14


def _selftest_check() -> Check:
    last = store.selftest_last()
    if not last:
        return check(item("ran", "A self-test has run", False, "Run it once everything is set up."), item("no_failures", "No probe failed", False, "No result yet."))
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(last["ran_at"])
        recent = age <= timedelta(days=SELFTEST_FRESH_DAYS)
    except (KeyError, ValueError):
        recent = False
    failed = int(last.get("failed", 0))
    probes = last.get("probes", [])
    bad = [p["label"] for p in probes if not p.get("ok") and not p.get("skipped")]
    return check(item("ran", "A self-test ran in the last 14 days", recent, "Ran recently." if recent else "The last run is old. Run it again."),
                 item("no_failures", "No probe failed", failed == 0, f"{last.get('passed', 0)} passed, {last.get('skipped', 0)} skipped." if failed == 0 else "Failed: " + ", ".join(bad[:4]) + "."))


def _run_selftest(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.onboarding import selftest  # local: the probes import most stores

    result = selftest.run(ctx)
    msg = f"{plural(result['passed'], 'probe')} passed" + (f", {result['failed']} failed" if result["failed"] else "") + (f", {result['skipped']} skipped" if result["skipped"] else "") + "."
    return ActionResult(bool(result["ok"]), True, msg, {"passed": result["passed"], "failed": result["failed"], "skipped": result["skipped"]})


def _forget_selftest(ctx: Ctx, params: dict[str, Any]) -> None:
    store.selftest_save(None)


def _review_check() -> Check:
    s = store.signoff()
    return check(item("signoff", "Someone reviewed the remaining items and signed off", bool(s), f"Signed off by {s['by']} at {s['at']}." if s else "Not signed off yet."))


def _sign_off(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(MANAGE)
    from app.onboarding import engine  # local: the engine imports the step modules

    if store.signoff():
        return ActionResult(True, False, "Already signed off.")
    score = engine.readiness(engine.snapshot(), detail=False)["score"]
    store.save_signoff({"by": ctx.username, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "score": score})
    ctx.audit("onboarding.signoff", "workspace", None, None, {"score": score})
    return ActionResult(True, True, f"Signed off with a readiness score of {score}.", {"score": score})


def _revoke_sign_off(ctx: Ctx, params: dict[str, Any]) -> None:
    store.save_signoff(None)


STEPS: tuple[Step, ...] = (
    Step(
        id="golive.selftest", phase="golive", title="Run the self-test",
        why="The self-test runs real probes: a SQL query, a catalog read, a job run, the AI gateway, an in-app notification and a backup check. It proves the pieces work together, not only that they are configured.",
        how=("Finish the earlier phases you care about first.", "Choose Run self-test and wait a few seconds.", "Open any probe that failed, fix the cause and run it again.",
             "A probe that was skipped says why, for example that no model provider is configured yet."),
        check=_selftest_check, where=Where("/get-started", "phase:golive"), docs=DOCS, minutes=2,
        actions=(Action("run_selftest", "Run self-test", "test", _run_selftest, (), writes=False,
                        description="Runs the probes now. They clean up everything they create.", example={}, undo=_forget_selftest),),
    ),
    Step(
        id="golive.review", phase="golive", title="Review what is left and sign off",
        why="A short written record that somebody looked at the remaining items and chose to go live. It does not change anything in the system.",
        how=("Open the readiness list and read each remaining item and why it matters.", "Skip the ones you do not need, with a short reason.", "Print or save the summary for your records.",
             "Choose Sign off to record the review."),
        check=_review_check, where=Where("/get-started"), permissions=(MANAGE,), depends_on=("golive.selftest",), optional=True, docs=DOCS, minutes=3,
        actions=(Action("sign_off", "Sign off", "apply", _sign_off, (MANAGE,), confirm="This records that you reviewed the remaining items.",
                        description="Records who reviewed the setup, when, and the readiness score at that time.", example={}, undo=_revoke_sign_off),),
    ),
)
