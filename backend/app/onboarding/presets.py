# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Industry presets: preview a bundle as a diff against the current settings, apply it only on request, and put back what it replaced.

The bundle (presets_data.py) says what to recommend; the items (items/*.py) know how to read, set and restore one setting through the existing stores' public functions.
This module is the transaction logic around them: permission per item, idempotency, the record of previous values, and the audit rows.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from typing import Any

from app.onboarding import engine, presets_data, profile as profile_mod, registry, store
from app.onboarding.model import Ctx, PresetItem, StepError

log = logging.getLogger("lakehouse.onboarding")
KEY = re.compile(r"^[A-Za-z0-9_.-]{8,64}$")
MAX_ITEMS = 100
_lock = threading.Lock()  # an apply and an undo never interleave: the second one sees what the first one did

NO_PERMISSION = "You do not have permission to change this."


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def matches(current: Any, recommended: Any) -> bool:
    """True when `current` already satisfies `recommended`: equal, or for a recommended list every element is present in the current list."""
    if isinstance(recommended, list):
        if not isinstance(current, list):
            return False
        have = {_canon(c) for c in current}
        return all(_canon(r) in have for r in recommended)
    return _canon(current) == _canon(recommended)


def bundle_for(industry: str | None, sensitivity: str | None, compliance: list[str] | None) -> dict[str, Any]:
    prof = profile_mod.effective()
    return presets_data.bundle(industry or prof["industry"] or "other", sensitivity or prof["sensitivity"] or "internal", compliance if compliance is not None else prof["compliance"])


def _parse_scope(industry: Any, sensitivity: Any, compliance: Any) -> tuple[str | None, str | None, list[str] | None]:
    """Validate the optional bundle selectors (a body or a query string) with the profile's own rules."""
    values: dict[str, Any] = {}
    if industry not in (None, ""):
        values["industry"] = industry
    if sensitivity not in (None, ""):
        values["sensitivity"] = sensitivity
    if compliance is not None:
        values["compliance"] = [c for c in compliance.split(",") if c] if isinstance(compliance, str) else compliance
    clean = profile_mod.validate(values)
    return clean.get("industry"), clean.get("sensitivity"), clean.get("compliance")


def _entry(item: PresetItem, bundle: dict[str, Any], ctx: Ctx) -> dict[str, Any] | None:
    rec = item.recommend(bundle)
    if rec is None:
        return None
    try:
        cur = item.current()
        error = None
    except Exception:  # noqa: BLE001 - one unreadable setting must not hide the rest of the preview
        log.exception("onboarding preset item %s could not read its current value", item.id)
        cur, error = None, "Could not read the current value."
    return {"id": item.id, "area": item.area, "label": item.label, "why": item.why, "current": cur, "recommended": rec, "current_text": item.show(cur), "recommended_text": item.show(rec),
            "applied": error is None and matches(cur, rec), "can_apply": ctx.holds("onboarding.manage") and ctx.holds(*item.permissions), "reversible": item.reversible,
            "external": item.external, "error": error}


def preview(ctx: Ctx, industry: Any = None, sensitivity: Any = None, compliance: Any = None) -> dict[str, Any]:
    ind, sens, comp = _parse_scope(industry, sensitivity, compliance)
    bundle = bundle_for(ind, sens, comp)
    entries = [e for i in registry.items() if (e := _entry(i, bundle, ctx)) is not None]
    return {"bundle": {k: bundle[k] for k in ("id", "name", "text", "industry", "sensitivity", "compliance", "notes", "disclaimer")}, "items": entries,
            "suggestions": presets_data.suggestions(bundle), "undoable": engine.preset_summary()["undoable"]}


def apply(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    ctx.require("onboarding.manage")
    key = body.get("idempotency_key")
    if not isinstance(key, str) or not KEY.match(key):
        raise StepError(422, "idempotency_key must be 8 to 64 letters, digits, dots, dashes or underscores.", "invalid")
    wanted = body.get("items") or []
    if not isinstance(wanted, list) or len(wanted) > MAX_ITEMS or not all(isinstance(w, str) for w in wanted):
        raise StepError(422, f"items must be a list of at most {MAX_ITEMS} item ids.", "invalid")
    known = registry.item_by_id()
    unknown = sorted({w for w in wanted if w not in known})
    if unknown:
        raise StepError(422, "Unknown preset items: " + ", ".join(unknown[:5]) + ".", "invalid")
    ind, sens, comp = _parse_scope(body.get("industry"), body.get("sensitivity"), body.get("compliance"))
    with _lock:
        earlier = store.batch_by_key(key)
        if earlier is not None:
            return {**earlier["answer"], "replayed": True}
        bundle = bundle_for(ind, sens, comp)
        chosen = [known[w] for w in dict.fromkeys(wanted)] if wanted else list(registry.items())
        applied: list[dict[str, Any]] = []
        record: list[dict[str, Any]] = []
        unchanged: list[str] = []
        skipped: list[dict[str, str]] = []
        for it in chosen:
            rec = it.recommend(bundle)
            if rec is None:
                if wanted:
                    skipped.append({"id": it.id, "reason": "This bundle has no recommendation for it."})
                continue
            try:
                cur = it.current()
            except Exception:  # noqa: BLE001
                log.exception("onboarding preset item %s could not read its current value", it.id)
                skipped.append({"id": it.id, "reason": "Could not read the current value."})
                continue
            if matches(cur, rec):
                unchanged.append(it.id)
                continue
            if not ctx.holds(*it.permissions):
                skipped.append({"id": it.id, "reason": NO_PERMISSION})
                continue
            try:
                token = it.apply(ctx, rec)
            except StepError as e:
                skipped.append({"id": it.id, "reason": str(e)})
                continue
            except Exception:  # noqa: BLE001 - the store's refusal or failure is reported per item, the others still go ahead
                log.exception("onboarding preset item %s failed to apply", it.id)
                skipped.append({"id": it.id, "reason": "Could not apply this change. It was left as it was."})
                continue
            ctx.audit("onboarding.preset.apply", "preset_item", it.id, it.label, {"from": cur, "to": rec, "bundle": bundle["id"]})
            applied.append({"id": it.id, "label": it.label, "from": cur, "to": rec})
            record.append({"id": it.id, "label": it.label, "from": cur, "to": rec, "token": token})
        answer = {"replayed": False, "applied": applied, "unchanged": unchanged, "skipped": skipped}
        out = store.add_batch(key, ctx.username, ctx.pid, record, answer)
    engine.clear_cache()
    return out


def undo(ctx: Ctx, apply_id: Any) -> dict[str, Any]:
    ctx.require("onboarding.manage")
    if apply_id is not None and (not isinstance(apply_id, str) or not re.fullmatch(r"[0-9a-f]{12}", apply_id)):
        raise StepError(422, "apply_id is not valid.", "invalid")
    with _lock:
        if apply_id is None:
            batch = next((b for b in store.list_batches() if not b["undone_at"] and b["items"]), None)
        else:
            batch = store.get_batch(apply_id)
            if batch is None:
                raise StepError(404, "That apply was not found.", "not_found")
        if batch is None or batch["undone_at"]:
            return {"apply_id": batch["apply_id"] if batch else None, "undone": [], "skipped": [], "nothing_to_undo": True}
        undone: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        known = registry.item_by_id()
        for rec in reversed(batch["items"]):
            it = known.get(rec["id"])
            if it is None:
                skipped.append({"id": rec["id"], "reason": "This setting is no longer managed here."})
                continue
            if not ctx.holds(*it.permissions):
                skipped.append({"id": it.id, "reason": NO_PERMISSION})
                continue
            try:
                if not matches(it.current(), rec["to"]):
                    skipped.append({"id": it.id, "reason": "Changed since it was applied."})
                    continue
                it.undo(ctx, rec["token"])
            except StepError as e:
                skipped.append({"id": it.id, "reason": str(e)})
                continue
            except Exception:  # noqa: BLE001
                log.exception("onboarding preset item %s failed to undo", it.id)
                skipped.append({"id": it.id, "reason": "Could not restore this setting. It was left as it was."})
                continue
            ctx.audit("onboarding.preset.undo", "preset_item", it.id, it.label, {"from": rec["to"], "to": rec["from"], "apply_id": batch["apply_id"]})
            undone.append({"id": it.id, "label": it.label, "to": rec["from"]})
        store.mark_undone(batch["apply_id"])
    engine.clear_cache()
    return {"apply_id": batch["apply_id"], "undone": undone, "skipped": skipped, "nothing_to_undo": False}
