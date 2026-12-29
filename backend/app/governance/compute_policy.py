# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Compute policies evaluated by Cedar (cedarpy).

Every governed action (create or start a warehouse, launch a cloud instance, connect a cloud account, configure an
engine or worker, pick a host for a job) builds a Cedar request: the caller is a `User` who is a member of `Group` and
`Role` entities, the resource is a typed entity carrying the attributes below. Policies are validated against the
schema when saved, so a typo in an attribute name is rejected instead of silently never matching.

Cedar semantics hold: an action is allowed when at least one enabled `permit` matches and no enabled `forbid` matches.
The built-in baseline policy `permit (principal, action, resource);` makes the workspace default-allow explicitly; turn it
off to get default-deny. A policy with assignments is only evaluated for the users, groups or roles it is assigned to.
"""
import json
import re
from typing import Any, Callable

import cedarpy
from fastapi import HTTPException

from app.governance.context import Identity, current_identity
from app.stores import policies as store
from app.stores import settings as settings_store
from app.stores.settings import WAREHOUSE_SIZES

SIZE_ORDER = [n for n, _ in WAREHOUSE_SIZES]
DBU_BY_SIZE = dict(WAREHOUSE_SIZES)
USD_PER_DBU_HOUR = 0.55  # list-price style estimate; the UI labels est_cost_per_hour as an estimate

ACTIONS: dict[str, dict[str, str]] = {
    "warehouse.create": {"resource": "Warehouse", "label": "Create a SQL warehouse"},
    "warehouse.update": {"resource": "Warehouse", "label": "Edit a SQL warehouse"},
    "warehouse.start": {"resource": "Warehouse", "label": "Start a SQL warehouse"},
    "instance.launch": {"resource": "Instance", "label": "Launch a cloud instance"},
    "cloud.connect": {"resource": "CloudAccount", "label": "Connect or change a cloud account"},
    "engine.configure": {"resource": "Engine", "label": "Configure an engine or remote worker"},
    "job.run_on": {"resource": "Job", "label": "Choose a host for a job task (Run on)"},
}
RESOURCE_TYPES = sorted({a["resource"] for a in ACTIONS.values()})

# attribute -> (Cedar type, empty value used when the action has no such attribute, help text)
ATTRS: dict[str, tuple[str, Any, str]] = {
    "name": ("String", "", "Name of the object"),
    "size": ("String", "", "Warehouse size, for example Small"),
    "size_rank": ("Long", 0, f"Warehouse size position: {', '.join(f'{n}={i}' for i, n in enumerate(SIZE_ORDER, 1))}"),
    "type": ("String", "", "Warehouse type: Serverless, Pro or Classic"),
    "engine": ("String", "", "Engine the object runs on"),
    "min_clusters": ("Long", 0, "Minimum clusters"),
    "max_clusters": ("Long", 0, "Maximum clusters"),
    "auto_stop_minutes": ("Long", 0, "Idle minutes before stopping; 0 means never"),
    "max_runtime": ("Long", 0, "Longest allowed run in minutes; 0 means unlimited"),
    "est_cost_per_hour": ("decimal", "0.0000", "Estimated USD per hour; compare with .greaterThan(decimal(\"2.5\"))"),
    "provider": ("String", "", "Cloud provider id, for example aws, azure, gcp"),
    "region": ("String", "", "Cloud region"),
    "instance_type": ("String", "", "Machine type"),
    "disk_gb": ("Long", 0, "Disk size in GB"),
    "host": ("String", "", "SSH host name"),
    "task_type": ("String", "", "Job task type"),
    "components": ("Set<String>", [], "Worker components being set up"),
    "tags": ("Set<String>", [], "Tags as key=value strings"),
    "tag_keys": ("Set<String>", [], "Tag keys"),
}


def cedar_schema() -> dict[str, Any]:
    def ctype(t: str) -> dict[str, Any]:
        if t == "decimal":
            return {"type": "Extension", "name": "decimal"}
        if t.startswith("Set<"):
            return {"type": "Set", "element": {"type": "String"}}
        return {"type": t}

    shape = {"type": "Record", "attributes": {k: ctype(v[0]) for k, v in ATTRS.items()}}
    types: dict[str, Any] = {
        "User": {"memberOfTypes": ["Group", "Role"], "shape": {"type": "Record", "attributes": {
            "username": {"type": "String"}, "display_name": {"type": "String"}, "is_admin": {"type": "Boolean"}}}},
        "Group": {}, "Role": {},
    }
    types.update({t: {"shape": shape} for t in RESOURCE_TYPES})
    actions = {a: {"appliesTo": {"principalTypes": ["User"], "resourceTypes": [m["resource"]]}} for a, m in ACTIONS.items()}
    return {"": {"entityTypes": types, "actions": actions}}


_SCHEMA = cedar_schema()


class PolicyError(ValueError):
    """Cedar text that does not parse or does not match the schema."""


def validate(text: str) -> None:
    if not text.strip():
        raise PolicyError("the policy text is empty")
    try:
        res = cedarpy.validate_policies(text, _SCHEMA)
    except Exception as e:  # noqa: BLE001 - the Rust binding raises plain exceptions for malformed input
        raise PolicyError(str(e)) from e
    if not res.validation_passed:
        messages = dict.fromkeys(re.sub(r" on entity type `\w+`", "", e.error).replace("for policy `policy0`, ", "") for e in res.errors)
        raise PolicyError("; ".join(messages))


def split_statements(text: str) -> list[dict[str, Any]]:
    """Each policy statement on its own: {text, effect, annotations}. Raises PolicyError when the text does not parse."""
    try:
        doc = json.loads(cedarpy.policies_to_json_str(text))
    except Exception as e:  # noqa: BLE001
        raise PolicyError(str(e)) from e
    out = []
    for pol in doc["staticPolicies"].values():
        single = json.dumps({"templates": {}, "staticPolicies": {"policy0": pol}, "templateLinks": []})
        out.append({"text": cedarpy.policies_from_json_str(single).strip(), "effect": pol["effect"], "annotations": pol.get("annotations", {})})
    return out


def _entity(kind: str, eid: str, attrs: dict[str, Any] | None = None, parents: list[dict[str, str]] | None = None) -> dict[str, Any]:
    return {"uid": {"type": kind, "id": eid}, "attrs": attrs or {}, "parents": parents or []}


def _value(t: str, v: Any) -> Any:
    if t == "decimal":
        return {"__extn": {"fn": "decimal", "arg": f"{float(v):.4f}"}}
    if t.startswith("Set<"):
        return sorted({str(x) for x in v})
    if t == "Long":
        return int(v)
    return str(v)


def resource_attrs(raw: dict[str, Any]) -> dict[str, Any]:
    """Fill every schema attribute: supplied ones converted to their Cedar type, the rest set to their empty value."""
    attrs: dict[str, Any] = {}
    for k, (t, empty, _) in ATTRS.items():
        v = raw.get(k, empty)
        attrs[k] = _value(t, empty if v is None else v)
    return attrs


def _entities(ident: Identity, resource_type: str, rid: str, attrs: dict[str, Any]) -> list[dict[str, Any]]:
    parents = [{"type": "Group", "id": g} for g in ident.group_names] + [{"type": "Role", "id": r} for r in ident.role_names]
    ents = [_entity("User", ident.username, {"username": ident.username, "display_name": ident.display_name or ident.username, "is_admin": ident.admin}, parents)]
    ents += [_entity("Group", g) for g in ident.group_names] + [_entity("Role", r) for r in ident.role_names]
    ents.append(_entity(resource_type, rid, attrs))
    return ents


def size_attrs(size: str | None) -> dict[str, Any]:
    if size in SIZE_ORDER:
        return {"size": size, "size_rank": SIZE_ORDER.index(size) + 1}
    return {"size": size or "", "size_rank": 0}


def warehouse_cost(size: str | None, clusters: int) -> float:
    return round(DBU_BY_SIZE.get(size or "", 0) * max(clusters, 1) * USD_PER_DBU_HOUR, 4)


def tag_attrs(tags: dict[str, str] | None) -> dict[str, Any]:
    tags = tags or {}
    return {"tags": [f"{k}={v}" for k, v in tags.items()], "tag_keys": list(tags)}


def _applies(policy: dict[str, Any], ident: Identity) -> bool:
    if not policy["assignments"]:
        return True
    for a in policy["assignments"]:
        if a["kind"] == "user" and a["id"] == ident.principal_id:
            return True
        if a["kind"] == "group" and a["name"].lower() in ident.groups:
            return True
        if a["kind"] == "role" and a["name"].lower() in ident.roles:
            return True
    return False


def _statement_id(st: dict[str, Any], index: int) -> str:
    return str(st["annotations"].get("id") or f"rule {index + 1}")


def evaluate(ident: Identity, action: str, raw_attrs: dict[str, Any], resource_id: str = "resource", *,
             policies: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Cedar decision with a per-statement explanation.

    Returns {allowed, forbidding: [...], permitting: [...], trace: [...], errors: [...]}. `policies` overrides the stored
    enabled set (used by the editor to test a draft); each item needs id, name, cedar, assignments.
    """
    if action not in ACTIONS:
        raise PolicyError(f"unknown action {action}; use one of {', '.join(ACTIONS)}")
    rtype = ACTIONS[action]["resource"]
    entities = _entities(ident, rtype, resource_id, resource_attrs(raw_attrs))
    request = {"principal": {"type": "User", "id": ident.username}, "action": {"type": "Action", "id": action},
               "resource": {"type": rtype, "id": resource_id}}
    chosen = store.snapshot()["compute"] if policies is None else policies
    trace: list[dict[str, Any]] = []
    errors: list[str] = []
    for pol in chosen:
        in_scope = _applies(pol, ident)
        try:
            statements = split_statements(pol["cedar"])
        except PolicyError as e:
            errors.append(f"{pol['name']}: {e}")
            continue
        for i, st in enumerate(statements):
            entry = {"policy_id": pol["id"], "policy": pol["name"], "rule": _statement_id(st, i), "effect": st["effect"],
                     "message": st["annotations"].get("message"), "text": st["text"], "matched": False, "assigned": in_scope, "error": None}
            if in_scope:
                res = cedarpy.is_authorized(request, st["text"], entities, _SCHEMA)
                diag = res.diagnostics
                entry["matched"] = bool(diag.reasons)
                if diag.errors:
                    entry["error"] = "; ".join(str(e) for e in diag.errors)
            trace.append(entry)
    forbidding = [t for t in trace if t["matched"] and t["effect"] == "forbid"]
    permitting = [t for t in trace if t["matched"] and t["effect"] == "permit"]
    return {"allowed": bool(permitting) and not forbidding, "forbidding": forbidding, "permitting": permitting, "trace": trace,
            "errors": errors + [f"{t['policy']} / {t['rule']}: {t['error']}" for t in trace if t["error"]]}


def denial_message(action: str, result: dict[str, Any]) -> str:
    label = ACTIONS[action]["label"]
    if result["forbidding"]:
        parts = []
        for t in result["forbidding"]:
            detail = t["message"] or f"the {t['rule']} rule forbids this request"
            parts.append(f'compute policy "{t["policy"]}" ({t["rule"]}): {detail}')
        return f"{label} is blocked by " + "; ".join(parts)
    return (f"{label} is not permitted: no enabled compute policy permits it. "
            "The baseline policy is disabled, so the workspace is default deny.")


def enforce(action: str, attrs: dict[str, Any], *, resource_id: str = "resource", lazy: dict[str, Callable[[], Any]] | None = None,
            ident: Identity | None = None) -> None:
    """Raise HTTP 403 naming the violated policy when the current principal may not perform `action` on a resource with `attrs`.

    `lazy` holds expensive attributes (a cloud price lookup); they are only computed when an enabled policy mentions the attribute.
    """
    ident = ident or current_identity()
    snap = store.snapshot()["compute"]
    attrs = derive(action, attrs)
    if lazy:
        text = "\n".join(p["cedar"] for p in snap)
        for key, fn in lazy.items():
            if key in text:
                attrs[key] = fn()
    result = evaluate(ident, action, attrs, resource_id, policies=snap)
    if result["allowed"]:
        return
    message = denial_message(action, result)
    try:
        settings_store.record_audit(ident.username, "compute_policy.denied", ACTIONS[action]["resource"].lower(), None, attrs.get("name") or resource_id,
                                    {"action": action, "policies": [t["policy"] for t in result["forbidding"]] or ["default deny"],
                                     "attributes": {k: v for k, v in attrs.items() if k in ATTRS and v not in ("", 0, [], None)}},
                                    outcome="denied", actor_id=ident.principal_id)
    except settings_store.StoreError:
        pass
    raise HTTPException(status_code=403, detail=message)


# ---------- form builder ----------

def _q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def _set(values: list[str]) -> str:
    return "[" + ", ".join(_q(v) for v in values) + "]"


def _principal_clause(who: dict[str, Any]) -> str:
    kind, name = who.get("kind", "everyone"), who.get("name", "")
    if kind == "group":
        return f"principal in Group::{_q(name)}"
    if kind == "role":
        return f"principal in Role::{_q(name)}"
    if kind == "user":
        return f"principal == User::{_q(name)}"
    return "principal"


def _slug(s: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in s.lower()).strip("-")


WAREHOUSE_ACTIONS = ["warehouse.create", "warehouse.update", "warehouse.start"]
RULE_KINDS: dict[str, dict[str, Any]] = {
    "max_size": {"label": "Largest warehouse size", "actions": WAREHOUSE_ACTIONS},
    "allowed_sizes": {"label": "Allowed warehouse sizes", "actions": WAREHOUSE_ACTIONS},
    "allowed_instance_types": {"label": "Allowed instance types", "actions": ["instance.launch"]},
    "allowed_regions": {"label": "Allowed regions", "actions": ["instance.launch"]},
    "max_auto_stop": {"label": "Longest auto stop", "actions": WAREHOUSE_ACTIONS},
    "max_cost": {"label": "Highest estimated cost per hour", "actions": [*WAREHOUSE_ACTIONS, "instance.launch"]},
    "required_tags": {"label": "Required tags", "actions": ["warehouse.create", "warehouse.update", "instance.launch"]},
    "forbid_providers": {"label": "Forbidden cloud providers", "actions": ["instance.launch", "cloud.connect", "engine.configure"]},
}


def rule_to_cedar(rule: dict[str, Any]) -> str:
    """One form rule to one Cedar `forbid`. Raises PolicyError for incomplete rules."""
    kind = rule.get("kind")
    if kind not in RULE_KINDS:
        raise PolicyError(f"unknown rule type {kind}")
    actions = [a for a in rule.get("actions") or RULE_KINDS[kind]["actions"] if a in ACTIONS]
    if not actions:
        raise PolicyError("choose at least one action")
    values = [str(v) for v in rule.get("values") or [] if str(v).strip()]
    who = _principal_clause(rule.get("principal") or {})
    scope = f"action in [{', '.join(f'Action::{_q(a)}' for a in actions)}]"
    if kind == "max_size":
        limit = (values or [""])[0]
        if limit not in SIZE_ORDER:
            raise PolicyError("choose the largest allowed size")
        cond, msg = f"resource.size_rank > {SIZE_ORDER.index(limit) + 1}", f"Warehouses larger than {limit} are not allowed."
        ident = f"max-size-{_slug(limit)}"
    elif kind == "allowed_sizes":
        bad = [v for v in values if v not in SIZE_ORDER]
        if not values or bad:
            raise PolicyError("choose the allowed sizes from the list")
        cond, msg, ident = f"!({_set(values)}.contains(resource.size))", f"Only these warehouse sizes are allowed: {', '.join(values)}.", "allowed-sizes"
    elif kind == "allowed_instance_types":
        if not values:
            raise PolicyError("list at least one allowed instance type")
        cond, msg, ident = f"!({_set(values)}.contains(resource.instance_type))", f"Only these instance types are allowed: {', '.join(values)}.", "allowed-instance-types"
    elif kind == "allowed_regions":
        if not values:
            raise PolicyError("list at least one allowed region")
        cond, msg, ident = f"!({_set(values)}.contains(resource.region))", f"Only these regions are allowed: {', '.join(values)}.", "allowed-regions"
    elif kind == "max_auto_stop":
        try:
            minutes = int((values or [""])[0])
        except ValueError as e:
            raise PolicyError("auto stop must be a whole number of minutes") from e
        if minutes < 1:
            raise PolicyError("auto stop must be at least 1 minute")
        cond = f"resource.auto_stop_minutes == 0 || resource.auto_stop_minutes > {minutes}"
        msg, ident = f"Warehouses must auto stop within {minutes} minutes.", f"max-auto-stop-{minutes}"
    elif kind == "max_cost":
        try:
            cost = float((values or [""])[0])
        except ValueError as e:
            raise PolicyError("the cost limit must be a number") from e
        if cost <= 0:
            raise PolicyError("the cost limit must be greater than 0")
        cond = f'resource.est_cost_per_hour.greaterThan(decimal("{cost:.4f}"))'
        msg, ident = f"Estimated cost above {cost:g} USD per hour is not allowed.", f"max-cost-{cost:g}".replace(".", "-")
    elif kind == "required_tags":
        if not values:
            raise PolicyError("list at least one required tag key")
        cond = " || ".join(f"!(resource.tag_keys.contains({_q(v)}))" for v in values)
        msg, ident = f"These tags are required: {', '.join(values)}.", "required-tags"
    else:
        if not values:
            raise PolicyError("list at least one provider")
        cond, msg, ident = f"{_set([v.lower() for v in values])}.contains(resource.provider)", f"These cloud providers are not allowed: {', '.join(values)}.", "forbid-providers"
    custom = (rule.get("message") or "").strip()
    return f"@id({_q(ident)})\n@message({_q(custom or msg)})\nforbid (\n  {who},\n  {scope},\n  resource\n)\nwhen {{ {cond} }};\n"


def build_cedar(rules: list[dict[str, Any]]) -> str:
    if not rules:
        raise PolicyError("add at least one rule")
    return "\n".join(rule_to_cedar(r) for r in rules)


def derive(action: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Plain request fields (size, tags as a dict, clusters) to the full attribute set, adding size rank, tag sets and a warehouse cost estimate."""
    attrs = dict(raw)
    if "size" in raw:
        attrs.update(size_attrs(raw["size"]))
    if isinstance(raw.get("tags"), dict):
        attrs.update(tag_attrs(raw["tags"]))
    if ACTIONS[action]["resource"] == "Warehouse" and raw.get("est_cost_per_hour") is None:
        attrs["est_cost_per_hour"] = warehouse_cost(raw.get("size"), int(raw.get("max_clusters") or 1))
    return attrs


def warehouse_attrs(w: dict[str, Any]) -> dict[str, Any]:
    """Attributes of a warehouse row or a create/update request body."""
    keys = ("name", "engine", "type", "size", "min_clusters", "max_clusters", "auto_stop_minutes", "tags")
    return {k: w[k] for k in keys if w.get(k) is not None}


def host_attrs(conn: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """Attributes of an SSH host connection (and, when it was launched from a cloud account, that account's provider and region)."""
    source = conn.get("source") or {}
    return {"name": conn["name"], "host": conn["name"], "provider": source.get("provider") or "", "region": source.get("region") or "", **extra}
