# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Versioned configuration objects: extraction schemas, classification taxonomies and decision policies.

A configuration is a named object (`configs` row) with immutable semver versions (`config_versions`). A version is never edited: a change is a new version,
and a rollback is also a new version that carries an old body (the history stays complete, like the secrets manager). Every result records the exact
version and the sha256 of its body (`ResolvedRef`), so any result can be reproduced and compared.

Semver rule used by `bump="auto"` (see `diff`): a change that can alter or break existing results (a removed or retyped schema field, a field that became
required, a removed label, a changed rule condition or action) is a MAJOR version; an addition (a new optional field, label or rule, new enum values,
new extraction rules) is MINOR; wording only (descriptions, examples, names of rules) is PATCH.
"""
import hashlib
import json
import re
from typing import Any

from pydantic import ValidationError

from app.docintel.errors import DocIntelError
from app.docintel.models import (SEMVER, ConfigDiff, ConfigKind, ConfigRecord, ConfigVersion, ExtractionSchema, Policy, ResolvedRef, Taxonomy)
from app.stores import docintel as store

_BODY: dict[str, Any] = {"schema": ExtractionSchema, "taxonomy": Taxonomy, "policy": Policy}
_CODE = {"schema": "schema_invalid", "taxonomy": "taxonomy_invalid", "policy": "policy_invalid"}


def canonical(body: dict[str, Any]) -> str:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_hash(body: dict[str, Any]) -> str:
    return hashlib.sha256(canonical(body).encode()).hexdigest()


def _errors(e: ValidationError) -> str:
    parts = []
    for err in e.errors()[:6]:
        loc = ".".join(str(x) for x in err["loc"])
        parts.append(f"{loc}: {err['msg']}" if loc else err["msg"])
    return "; ".join(parts)


def validate_body(kind: ConfigKind, body: dict[str, Any]) -> dict[str, Any]:
    """Validates and normalizes a configuration body (defaults filled in), raising `schema_invalid`, `taxonomy_invalid` or `policy_invalid` with a plain message.
    Semantic checks beyond the data model (regular expressions compile, expressions parse, label names are unique among siblings) are made by the engines."""
    if not isinstance(body, dict):
        raise DocIntelError(_CODE[kind], "The body must be a JSON object")
    try:
        model = _BODY[kind].model_validate(body)
    except ValidationError as e:
        raise DocIntelError(_CODE[kind], _errors(e), details={"errors": e.errors(include_url=False, include_context=False, include_input=False)[:20]}) from e
    if kind == "schema":
        from app.docintel.extract import schema as extract_schema
        model = extract_schema.check(model)
    elif kind == "taxonomy":
        from app.docintel.classify import taxonomy as classify_taxonomy
        model = classify_taxonomy.check(model)
    else:
        from app.docintel.decide import policy as decide_policy
        model = decide_policy.check(model)
    return json.loads(model.model_dump_json())


def parse_body(kind: ConfigKind, body: dict[str, Any]) -> Any:
    """The typed model of a stored body (`ExtractionSchema`, `Taxonomy` or `Policy`)."""
    return _BODY[kind].model_validate(body)


# ---------------------------------------------------------------- versions

def _bump(version: str, how: str) -> str:
    major, minor, patch = (int(x) for x in version.split("."))
    if how == "major":
        return f"{major + 1}.0.0"
    if how == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def _semver_key(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


def next_version(latest: str, how: str, explicit: str | None, suggested: str) -> str:
    if explicit:
        if not SEMVER.match(explicit):
            raise DocIntelError("invalid_input", "version must be semver, for example 1.2.0")
        if _semver_key(explicit) <= _semver_key(latest):
            raise DocIntelError("version_conflict", f"The version must be greater than the latest ({latest})")
        return explicit
    return _bump(latest, suggested if how == "auto" else how)


def create(kind: ConfigKind, name: str, description: str, project_id: str | None, user: str, body: dict[str, Any], changelog: str) -> dict[str, Any]:
    clean = validate_body(kind, body)
    if project_id and not store.get_project(project_id):
        raise DocIntelError("not_found", f"Project {project_id} does not exist")
    try:
        return store.create_config(kind, name, description, project_id, user, clean, content_hash(clean), changelog)
    except store.Conflict as e:
        raise DocIntelError("conflict", str(e)) from e


def add_version(config_id: str, body: dict[str, Any], changelog: str, bump: str, explicit: str | None, user: str, rolled_back_from: str | None = None) -> dict[str, Any]:
    cfg = store.get_config(config_id)
    if not cfg:
        raise DocIntelError("not_found", f"Configuration {config_id} does not exist")
    clean = validate_body(cfg["kind"], body)
    latest = store.get_version(config_id)
    assert latest is not None
    if content_hash(clean) == latest["content_hash"] and not rolled_back_from:
        raise DocIntelError("conflict", f"The body is identical to version {latest['version']}; nothing to save")
    d = diff(cfg["kind"], latest["body"], clean, latest["version"], "next")
    version = next_version(latest["version"], bump, explicit, d.suggested_bump)
    try:
        return store.add_version(config_id, version, clean, content_hash(clean), changelog or auto_changelog(d), user, rolled_back_from)
    except store.Conflict as e:
        raise DocIntelError("version_conflict", str(e)) from e


def rollback(config_id: str, to_version: str, user: str, changelog: str = "") -> dict[str, Any]:
    old = store.get_version(config_id, to_version)
    if not old:
        raise DocIntelError("not_found", f"Version {to_version} does not exist")
    latest = store.get_version(config_id)
    assert latest is not None
    if old["content_hash"] == latest["content_hash"]:
        raise DocIntelError("conflict", f"Version {to_version} is already the latest content")
    version = _bump(latest["version"], "major" if diff(store.get_config(config_id)["kind"], latest["body"], old["body"], latest["version"], to_version).breaking else "minor")  # type: ignore[index]
    return store.add_version(config_id, version, old["body"], old["content_hash"], changelog or f"Rolled back to {to_version}", user, rolled_back_from=to_version)


def migrate_unknown_labels() -> int:
    """Startup data migration (idempotent): a taxonomy version saved while its unknown label could also be one of its own labels (a catch-all `other` used both ways) gets its
    unknown label renamed to the reserved name, so `other` is an ordinary label. The body, its hash and the changelog of that version are rewritten; returns how many versions."""
    from app.docintel.classify import taxonomy as classify_taxonomy
    done = 0
    for v in store.taxonomy_versions():
        body = classify_taxonomy.reserve_unknown_label(v["body"])
        if body is None:
            continue
        note = f"The unknown label '{v['body']['unknown']['label']}' is also a label of this taxonomy, so the unknown label was renamed to '{body['unknown']['label']}'."
        store.rewrite_version(v["config_id"], v["version"], body, content_hash(body), f"{v['changelog']} {note}".strip())
        done += 1
    return done


def resolve(config_id: str, version: str | None = None) -> tuple[ResolvedRef, Any, dict[str, Any]]:
    """(ref with the exact version and hash, typed model, config row). `version` None or "latest" is the newest version."""
    cfg = store.get_config(config_id)
    if not cfg:
        raise DocIntelError("not_found", f"Configuration {config_id} does not exist")
    v = store.get_version(config_id, version)
    if not v:
        raise DocIntelError("not_found", f"Version {version} of '{cfg['name']}' does not exist")
    return ResolvedRef(id=config_id, name=cfg["name"], version=v["version"], content_hash=v["content_hash"]), parse_body(cfg["kind"], v["body"]), cfg


def inline_ref(kind: ConfigKind, body: dict[str, Any]) -> tuple[ResolvedRef, Any]:
    """A body given inline in a call (not stored): validated, with a synthetic ref `inline:<hash prefix>` so results still say exactly what was used."""
    clean = validate_body(kind, body)
    h = content_hash(clean)
    model = parse_body(kind, clean)
    return ResolvedRef(id=f"inline:{h[:12]}", name=getattr(model, "name", "inline"), version="0.0.0-inline", content_hash=h), model


def record(cfg: dict[str, Any]) -> ConfigRecord:
    return ConfigRecord(id=cfg["id"], kind=cfg["kind"], name=cfg["name"], description=cfg["description"], project_id=cfg["project_id"],
                        latest=ConfigVersion(**cfg["latest"]) if cfg.get("latest") else None, version_count=cfg.get("version_count", 0), created_by=cfg["created_by"],
                        created_at=cfg["created_at"], updated_at=cfg["updated_at"])


# ---------------------------------------------------------------- diff

def _change(op: str, path: str, a: Any, b: Any, breaking: bool, level: str) -> dict[str, Any]:
    return {"op": op, "path": path, "from": a, "to": b, "breaking": breaking, "level": level}


def _walk_fields(prefix: str, old: list[dict[str, Any]], new: list[dict[str, Any]], out: list[dict[str, Any]]) -> None:
    o, n = {f["name"]: f for f in old}, {f["name"]: f for f in new}
    for name in o.keys() - n.keys():
        out.append(_change("remove", f"{prefix}{name}", o[name]["type"], None, True, "major"))
    for name in n.keys() - o.keys():
        required = bool(n[name].get("required"))
        out.append(_change("add", f"{prefix}{name}", None, n[name]["type"], required, "major" if required else "minor"))
    for name in o.keys() & n.keys():
        a, b = o[name], n[name]
        path = f"{prefix}{name}"
        if a["type"] != b["type"]:
            out.append(_change("change", f"{path}.type", a["type"], b["type"], True, "major"))
        if not a.get("required") and b.get("required"):
            out.append(_change("change", f"{path}.required", False, True, True, "major"))
        elif a.get("required") and not b.get("required"):
            out.append(_change("change", f"{path}.required", True, False, False, "minor"))
        ea, eb = set(a.get("enum") or []), set(b.get("enum") or [])
        if ea - eb:
            out.append(_change("change", f"{path}.enum", sorted(ea - eb), None, True, "major"))
        if eb - ea:
            out.append(_change("change", f"{path}.enum", None, sorted(eb - ea), False, "minor"))
        for key in ("pattern", "min_length", "max_length", "minimum", "maximum", "date_order", "currency", "engine", "item_type"):
            if a.get(key) != b.get(key):
                out.append(_change("change", f"{path}.{key}", a.get(key), b.get(key), key in ("pattern", "minimum", "maximum", "min_length", "max_length") and b.get(key) is not None, "major" if key in ("pattern", "minimum", "maximum", "min_length", "max_length") else "minor"))
        if a.get("rules") != b.get("rules"):
            out.append(_change("change", f"{path}.rules", len(a.get("rules") or []), len(b.get("rules") or []), False, "minor"))
        for key in ("description", "instructions", "examples", "aliases"):
            if a.get(key) != b.get(key):
                out.append(_change("change", f"{path}.{key}", a.get(key), b.get(key), False, "patch"))
        _walk_fields(path + ".", a.get("fields") or [], b.get("fields") or [], out)


def _labels(prefix: str, labels: list[dict[str, Any]], into: dict[str, dict[str, Any]]) -> None:
    for lab in labels:
        path = f"{prefix}{lab['name']}"
        into[path] = lab
        _labels(path + "/", lab.get("children") or [], into)


def _diff_taxonomy(old: dict[str, Any], new: dict[str, Any], out: list[dict[str, Any]]) -> None:
    o: dict[str, dict[str, Any]] = {}
    n: dict[str, dict[str, Any]] = {}
    _labels("", old.get("labels") or [], o)
    _labels("", new.get("labels") or [], n)
    for p in sorted(o.keys() - n.keys()):
        out.append(_change("remove", f"labels.{p}", p, None, True, "major"))
    for p in sorted(n.keys() - o.keys()):
        out.append(_change("add", f"labels.{p}", None, p, False, "minor"))
    for p in sorted(o.keys() & n.keys()):
        for key in ("description", "examples", "aliases"):
            if o[p].get(key) != n[p].get(key):
                out.append(_change("change", f"labels.{p}.{key}", o[p].get(key), n[p].get(key), False, "patch"))
    for key, level in (("multi_label", "major"), ("scope", "major"), ("unknown", "minor"), ("engine", "minor"), ("instructions", "patch"), ("few_shot", "patch")):
        if old.get(key) != new.get(key):
            out.append(_change("change", key, old.get(key), new.get(key), level == "major", level))


def _diff_policy(old: dict[str, Any], new: dict[str, Any], out: list[dict[str, Any]]) -> None:
    o = {r["id"]: r for r in old.get("rules") or []}
    n = {r["id"]: r for r in new.get("rules") or []}
    for rid in sorted(o.keys() - n.keys()):
        out.append(_change("remove", f"rules.{rid}", o[rid]["when"], None, True, "major"))
    for rid in sorted(n.keys() - o.keys()):
        out.append(_change("add", f"rules.{rid}", None, n[rid]["when"], False, "minor"))
    for rid in sorted(o.keys() & n.keys()):
        for key, level in (("when", "major"), ("then", "major"), ("stop", "major"), ("enabled", "major"), ("name", "patch"), ("description", "patch")):
            if o[rid].get(key) != n[rid].get(key):
                out.append(_change("change", f"rules.{rid}.{key}", o[rid].get(key), n[rid].get(key), level == "major", level))
    order_old, order_new = [r["id"] for r in old.get("rules") or [] if r["id"] in n], [r["id"] for r in new.get("rules") or [] if r["id"] in o]
    if order_old != order_new:
        out.append(_change("change", "rules.order", order_old, order_new, True, "major"))
    for key, level in (("default", "major"), ("llm", "minor"), ("first_match", "major"), ("description", "patch")):
        if old.get(key) != new.get(key):
            out.append(_change("change", key, old.get(key), new.get(key), level == "major", level))


def diff(kind: ConfigKind, old: dict[str, Any], new: dict[str, Any], from_version: str = "", to_version: str = "") -> ConfigDiff:
    changes: list[dict[str, Any]] = []
    if kind == "schema":
        _walk_fields("fields.", old.get("fields") or [], new.get("fields") or [], changes)
        for key, level in (("instructions", "patch"), ("description", "patch"), ("strict", "major")):
            if old.get(key) != new.get(key):
                changes.append(_change("change", key, old.get(key), new.get(key), level == "major", level))
    elif kind == "taxonomy":
        _diff_taxonomy(old, new, changes)
    else:
        _diff_policy(old, new, changes)
    order = {"patch": 0, "minor": 1, "major": 2}
    top = max((c["level"] for c in changes), key=order.__getitem__, default="patch")
    return ConfigDiff(kind=kind, from_version=from_version, to_version=to_version, breaking=any(c["breaking"] for c in changes), suggested_bump=top, changes=changes)  # type: ignore[arg-type]


def diff_versions(config_id: str, a: str, b: str) -> ConfigDiff:
    cfg = store.get_config(config_id)
    va, vb = store.get_version(config_id, a), store.get_version(config_id, b)
    if not cfg or not va or not vb:
        raise DocIntelError("not_found", "Configuration or version does not exist")
    return diff(cfg["kind"], va["body"], vb["body"], a, b)


def auto_changelog(d: ConfigDiff) -> str:
    if not d.changes:
        return "No functional change"
    parts = []
    for c in d.changes[:8]:
        verb = {"add": "Added", "remove": "Removed", "change": "Changed"}[c["op"]]
        parts.append(f"{verb} {c['path']}")
    more = f" and {len(d.changes) - 8} more" if len(d.changes) > 8 else ""
    return "; ".join(parts) + more


_REF = re.compile(r"^(?P<id>[^@\s]+)(?:@(?P<version>\d+\.\d+\.\d+|latest))?$")


def parse_ref(text: str) -> tuple[str, str | None]:
    """`cfg_abc123@1.2.0` or `cfg_abc123` (latest) as (id, version)."""
    m = _REF.match(text.strip())
    if not m:
        raise DocIntelError("invalid_input", f"'{text}' is not a configuration reference. Use <id> or <id>@<version>")
    v = m.group("version")
    return m.group("id"), None if v in (None, "latest") else v
