# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Promotion (deploy dev -> prod, in the style of Databricks bundle targets). Control-plane side.

The source environment exports the chosen asset kinds, `assets.apply_mapping` rewrites environment-specific references (engine,
warehouse, catalog and schema names, free text), and the target environment imports them as an idempotent upsert by name. The same
import in dry-run mode produces the preview: new, changed or unchanged per asset, with the target's previous content for a diff.
Everything an apply overwrites is stored as a rollback bundle, so a promotion can be undone. Both environments get an audit entry.
Instances do the actual reading and writing through their own HTTP API as the acting user, so the target's role assignments,
read-only mode and deploy freeze apply to a promotion exactly as to any other change. Role assignments are promoted too (roles are account-wide, so they are not),
but never escalate: see the access section of `app.env.assets`.
"""
from typing import Any

from fastapi import HTTPException

from app.auth import rbac
from app.env import assets
from app.env.manager import Manager
from app.stores import environments as control

WRITE_PERMISSIONS = rbac.WRITE_PERMISSIONS | {"admin.manage"}  # what the resolver counts as write access, plus the administrator
_MAPPING_KEYS = ("engine", "warehouse", "catalog", "schema")


def kinds() -> list[dict[str, Any]]:
    return assets.KINDS


def _clean_kinds(requested: list[str]) -> list[str]:
    known = {k["id"] for k in assets.KINDS}
    unknown = [k for k in requested if k not in known]
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown asset kinds: {', '.join(unknown)}")
    if not requested:
        raise HTTPException(status_code=422, detail="choose at least one asset kind")
    return requested


def _clean_mapping(mapping: dict[str, Any] | None) -> dict[str, Any]:
    mapping = mapping or {}
    unknown = set(mapping) - set(_MAPPING_KEYS) - {"text"}
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown mapping sections: {', '.join(sorted(unknown))}")
    return mapping


def target_rules(target: dict[str, Any]) -> dict[str, Any]:
    reason = None
    if target["read_only"]:
        reason = f"{target['name']} is read-only. Turn off read-only mode in its settings before promoting into it."
    elif target["deploy_freeze"]:
        reason = f"{target['name']} is under a deploy freeze. Lift the freeze in its settings before promoting into it."
    return {"protected": target["protected"], "read_only": target["read_only"], "deploy_freeze": target["deploy_freeze"],
            "require_confirm": target["require_confirm"], "blocked_reason": reason}


def require_confirmation(target: dict[str, Any], confirm: str | None) -> None:
    if target["protected"] and target["require_confirm"] and (confirm or "").strip().lower() not in (target["name"].lower(), target["slug"]):
        raise HTTPException(status_code=428, detail=f"Promoting into {target['name']} needs confirmation: type the environment name to continue.",
                            headers={"X-Confirm-Required": target["name"]})


async def _call(manager: Manager, slug: str, method: str, path: str, principal: str | None, body: Any = None, via: str = "session") -> Any:
    try:
        r = await manager.call(slug, method, path, principal=principal, body=body, via=via)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        raise HTTPException(status_code=r.status_code, detail=f"{slug}: {detail}")
    return r.json()


async def _mapped_source(manager: Manager, principal: str | None, source: str, kind_ids: list[str], mapping: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """(the source's assets with the mapping applied, what the source leaves out on purpose and why)."""
    exported = await _call(manager, source, "POST", "/api/environment/assets/export", principal, {"kinds": kind_ids})
    return assets.apply_mapping(exported["items"], mapping), exported["excluded"]


async def preview(manager: Manager, principal: str | None, source: str, target: str, kind_ids: list[str], mapping: dict[str, Any] | None) -> dict[str, Any]:
    if source == target:
        raise HTTPException(status_code=422, detail="source and target must be different environments")
    kind_ids, mapping = _clean_kinds(kind_ids), _clean_mapping(mapping)
    target_env = control.get_env(target)
    control.get_env(source)
    items, excluded = await _mapped_source(manager, principal, source, kind_ids, mapping)
    existing = {(a["kind"], a["name"]): a["hash"] for a in (await _call(manager, target, "GET", f"/api/environment/assets?kinds={','.join(kind_ids)}", principal))["items"]}
    trial = (await _call(manager, target, "POST", "/api/environment/assets/import",
                         principal, {"items": [{"kind": i["kind"], "name": i["name"], "payload": i["payload"]} for i in items], "mapping": None, "dry_run": True}))["items"]
    by_key = {(t["kind"], t["name"]): t for t in trial}
    out: list[dict[str, Any]] = []
    counts = {"new": 0, "changed": 0, "unchanged": 0}
    for i in items:
        t = by_key[(i["kind"], i["name"])]
        status = {"created": "new", "unchanged": "unchanged"}.get(t["status"], "changed")
        counts[status] += 1
        out.append({"kind": i["kind"], "name": i["name"], "status": status, "source_hash": i["hash"], "target_hash": existing.get((i["kind"], i["name"])),
                    "before": t.get("previous"), "after": i["payload"], "error": t.get("error")})
    return {"items": out, "counts": counts, "excluded": excluded, "target_rules": target_rules(target_env)}


def _check_may_promote(target: dict[str, Any], permissions: set[str]) -> None:
    rules = target_rules(target)
    if rules["blocked_reason"]:
        raise HTTPException(status_code=403, detail=rules["blocked_reason"],
                            headers={"X-Environment-Code": "deploy_freeze" if target["deploy_freeze"] else "environment_read_only"})
    if not permissions & WRITE_PERMISSIONS:
        raise HTTPException(status_code=403, detail=f"Your role in {target['name']} is read-only, so you cannot promote into it.")


async def _audit_both(manager: Manager, principal: str | None, source: str, target: str, action: str, details: dict[str, Any]) -> None:
    for slug in (source, target):
        await _call(manager, slug, "POST", "/api/environment/audit", principal, {"action": action, "details": details}, via="control-plane")


def _counts(results: list[dict[str, Any]]) -> dict[str, int]:
    out = {"created": 0, "updated": 0, "unchanged": 0, "failed": 0}
    for r in results:
        out[r["status"]] += 1
    return out


async def apply(manager: Manager, principal: str | None, actor: str, target_permissions: set[str], *, source: str, target: str, kind_ids: list[str],
                selected: list[dict[str, str]] | None, mapping: dict[str, Any] | None, dry_run: bool, confirm: str | None, note: str) -> dict[str, Any]:
    if source == target:
        raise HTTPException(status_code=422, detail="source and target must be different environments")
    kind_ids, mapping = _clean_kinds(kind_ids), _clean_mapping(mapping)
    target_env = control.get_env(target)
    control.get_env(source)
    _check_may_promote(target_env, target_permissions)
    if not dry_run:
        require_confirmation(target_env, confirm)
    items, _ = await _mapped_source(manager, principal, source, kind_ids, mapping)
    if selected is not None:
        wanted = {(s["kind"], s["name"]) for s in selected}
        items = [i for i in items if (i["kind"], i["name"]) in wanted]
        if len(items) != len(wanted):
            raise HTTPException(status_code=422, detail="some selected assets no longer exist in the source environment")
    payload = [{"kind": i["kind"], "name": i["name"], "payload": i["payload"]} for i in items]
    results = (await _call(manager, target, "POST", "/api/environment/assets/import", principal,
                           {"items": payload, "mapping": None, "dry_run": dry_run}))["items"]
    counts = _counts(results)
    bundle = [{"kind": r["kind"], "name": r["name"], "previous": r.get("previous")} for r in results if r["status"] in ("created", "updated")]
    if dry_run:
        status = "dry_run"
    elif counts["failed"] and not (counts["created"] or counts["updated"] or counts["unchanged"]):
        status = "failed"
    else:
        status = "partial" if counts["failed"] else "applied"
    record = control.create_promotion(actor=actor, source=source, target=target, kinds=kind_ids, counts=counts, status=status, dry_run=dry_run, note=note,
                                      results=[{k: r.get(k) for k in ("kind", "name", "status", "error")} for r in results],
                                      bundle=None if dry_run else bundle)
    details = {"promotion": record["id"], "source": source, "target": target, "counts": counts, "dry_run": dry_run, "note": note}
    control.audit(actor, "promotion.dry_run" if dry_run else "promotion.apply", target, details, "success" if status != "failed" else "failed")
    await _audit_both(manager, principal, source, target, "promotion.dry_run" if dry_run else "promotion.apply", details)
    return {"id": record["id"], "status": status, "results": record["results"], "counts": counts, "rollback_available": record["rollback_available"]}


async def rollback(manager: Manager, principal: str | None, actor: str, target_permissions: set[str], promotion_id: str, confirm: str | None) -> dict[str, Any]:
    record = control.get_promotion(promotion_id)
    if record["rolled_back_at"]:
        raise HTTPException(status_code=409, detail="this promotion was already rolled back")
    target_env = control.get_env(record["target"])
    _check_may_promote(target_env, target_permissions)
    require_confirmation(target_env, confirm)
    try:
        bundle = control.promotion_bundle(promotion_id)
    except control.NotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    results = (await _call(manager, record["target"], "POST", "/api/environment/assets/restore", principal, {"items": bundle}))["items"]
    counts = _counts(results)
    if not counts["failed"]:
        control.mark_rolled_back(promotion_id)
    details = {"promotion": promotion_id, "source": record["source"], "target": record["target"], "counts": counts}
    control.audit(actor, "promotion.rollback", record["target"], details, "failed" if counts["failed"] else "success")
    await _audit_both(manager, principal, record["source"], record["target"], "promotion.rollback", details)
    return {"id": promotion_id, "status": "partial" if counts["failed"] else "rolled_back",
            "results": [{k: r.get(k) for k in ("kind", "name", "status", "error")} for r in results]}
