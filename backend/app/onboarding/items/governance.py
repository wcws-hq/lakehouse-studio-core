# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Governance preset items: business glossary terms, domains and tag based masks for personal data.

All three are list like. `recommend()` returns only what the bundle wants that is not there yet (dict elements, same shape as `current()`), so an item counts as
applied when nothing is missing, `apply()` adds exactly the missing entries and returns the ids it created, and `undo()` removes only those ids.

* Glossary and domains go through the stores the routers call (`app/stores/kg.py` for the glossary, `app/stores/discover.py` for domains). The bundle's glossary `domain`
  key cannot be applied: a glossary term has no domain field, so it is left out.
* Masks are tag based column masks named `onboarding-mask-<category>` on the tag `pii.<category>` (the tag the personal data scan writes). A tag based mask can exist
  before any column carries the tag: the policy store only keeps the rule, and the engine applies it to every column that gets the tag later.
* The bundle's `masking.style` maps one to one to a real mask kind of `app/governance/data_policy.py`: `partial`, `hash`, `redact` and `nullify`.
"""
from __future__ import annotations

from typing import Any

from app.engines import DEFAULT_ENGINE
from app.governance import data_policy as dp
from app.governance import rewrite
from app.onboarding.model import Ctx, PresetItem, StepError
from app.quality import pii as pii_scan
from app.stores import discover as discover_store
from app.stores import kg as kg_store
from app.stores import policies as policy_store
from app.stores.settings import NotFound

MASK_PREFIX = "onboarding-mask-"
STYLE_KIND = {"partial": "partial", "hash": "hash", "redact": "redact", "nullify": "nullify"}
MASK_CONDITION = {"mode": "exempt", "groups": [], "roles": [], "users": [], "admins_exempt": True}  # everyone except administrators
MAX_TERM_NAME, MAX_TERM_TEXT = 120, 4000
MAX_DOMAIN_NAME, MAX_DOMAIN_TEXT = 80, 500
DOMAIN_COLOR, DOMAIN_ICON = "#4f9dff", "briefcase"

# Short names a bundle may use for a scanner tag (`pii.person_name`), besides the tag suffix and the entity id (`PERSON`).
_ALIASES = {"name": "person_name", "names": "person_name", "person": "person_name", "creditcard": "credit_card", "card": "credit_card",
            "payment_card": "credit_card", "social_security": "ssn", "social_security_number": "ssn", "email_address": "email",
            "phone_number": "phone", "ip_address": "ip", "nhs_number": "nhs"}


# ------------------------------------------------------------------------------------------------------------------------------ personal data categories


def category_key(raw: Any) -> str | None:
    """The scanner tag suffix (`email`) a category name stands for, or None when the scanner has no such category."""
    text = str(raw or "").strip().lower().replace(" ", "_").replace("-", "_")
    if text.startswith("pii."):
        text = text[4:]
    for e in pii_scan.ENTITIES.values():
        suffix = e["tag"][4:]
        if text in (suffix, e["id"].lower()):
            return suffix
    return _ALIASES.get(text)


def tag_of(category: str) -> str:
    return "pii." + category


def category_options() -> tuple[tuple[str, str], ...]:
    """(category, label) for every personal data category the scanner can tag."""
    return tuple((e["tag"][4:], e["label"]) for e in pii_scan.ENTITIES.values())


def _covered_tags() -> set[str]:
    """Tag keys that an enabled tag mask on any value already covers (made here or by hand)."""
    return {m["tag_key"] for m in policy_store.list_column_masks() if m["target"] == "tag" and m["enabled"] and not m["tag_value"]}


def masks_made_here() -> list[dict[str, Any]]:
    """[{category, mask}] of the masks this companion made (name `onboarding-mask-<category>` on the tag `pii.<category>`)."""
    out = []
    for m in policy_store.list_column_masks():
        key = m["tag_key"]
        if m["target"] == "tag" and key.startswith("pii.") and m["name"] == MASK_PREFIX + key[4:]:
            out.append({"category": key[4:], "mask": m["mask"]["kind"]})
    return out


def create_tag_masks(pairs: list[tuple[str, str]], by: str) -> list[str]:
    """Create one tag based mask per (category, mask kind) that no enabled tag mask covers yet; returns the ids created."""
    dialect = rewrite.dialect_for(DEFAULT_ENGINE)
    covered = _covered_tags()
    ids: list[str] = []
    for category, kind in pairs:
        if tag_of(category) in covered:
            continue
        try:
            mask = dp.normalize_mask({"kind": kind})
            dp.validate_mask_sql(mask, dialect)
            condition = dp.normalize_condition(MASK_CONDITION)
        except (dp.PolicyDefinitionError, ValueError) as e:
            raise StepError(422, str(e)) from e
        saved = policy_store.save_column_mask(None, {
            "name": MASK_PREFIX + category, "target": "tag", "tag_key": tag_of(category), "tag_value": "", "mask": mask, "condition": condition,
            "description": f"Made by the setup companion: masks every column tagged {tag_of(category)}. Administrators are exempt.", "enabled": True}, by)
        ids.append(saved["id"])
        covered.add(tag_of(category))
    return ids


def delete_masks(ids: list[str]) -> None:
    for mask_id in ids:
        try:
            policy_store.delete_column_mask(mask_id)
        except NotFound:
            pass  # already gone: nothing to put back


# ------------------------------------------------------------------------------------------------------------------------------ masking item


def _masking_recommend(bundle: dict[str, Any]) -> list[dict[str, str]] | None:
    m = bundle.get("masking")
    if not isinstance(m, dict) or not m.get("categories"):
        return None
    kind = STYLE_KIND.get(m.get("style") or "partial")
    if kind is None:
        return None  # a style the platform has no mask kind for: nothing to recommend, never a substitute
    covered = _covered_tags()
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in m["categories"]:
        category = category_key(raw)
        if category is None or category in seen:
            continue  # a category the scanner never tags would give a mask that nothing triggers
        seen.add(category)
        if tag_of(category) not in covered:
            out.append({"category": category, "mask": kind})
    return out


def _masking_apply(ctx: Ctx, value: Any) -> list[str]:
    ctx.require("admin.manage")
    pairs = []
    for e in value or []:
        category = category_key(e.get("category")) if isinstance(e, dict) else None
        kind = e.get("mask") if isinstance(e, dict) else None
        if category is None or kind not in STYLE_KIND.values():
            raise StepError(422, "Each masking entry needs a known personal data category and a mask of partial, hash, redact or nullify.")
        pairs.append((category, kind))
    return create_tag_masks(pairs, ctx.username)


def _masking_undo(ctx: Ctx, token: Any) -> None:
    ctx.require("admin.manage")
    delete_masks(list(token or []))


# ------------------------------------------------------------------------------------------------------------------------------ glossary item


def _glossary_current() -> list[dict[str, str]]:
    return [{"term": t["name"], "definition": t["definition"]} for t in kg_store.list_terms()]


def _glossary_recommend(bundle: dict[str, Any]) -> list[dict[str, str]] | None:
    raw = bundle.get("glossary")
    if not isinstance(raw, list) or not raw:
        return None
    have = {t["name"].lower() for t in kg_store.list_terms()}
    out: list[dict[str, str]] = []
    for e in raw:
        term = str(e.get("term") or "").strip()[:MAX_TERM_NAME]
        if not term or term.lower() in have:
            continue
        have.add(term.lower())
        out.append({"term": term, "definition": str(e.get("definition") or "").strip()[:MAX_TERM_TEXT]})
    return out


def _glossary_apply(ctx: Ctx, value: Any) -> list[str]:
    ctx.require("catalog.write")
    ids: list[str] = []
    for e in value or []:
        if not isinstance(e, dict) or not str(e.get("term") or "").strip():
            raise StepError(422, "Each glossary entry needs a term.")
        try:
            term = kg_store.create_term(name=str(e["term"]), definition=str(e.get("definition") or ""), synonyms=[], owner=ctx.username, status="draft",
                                        parent_id=None, actor=ctx.username)
        except kg_store.GlossaryError as err:
            if err.status == 409:
                continue  # added by someone meanwhile: not ours, so not in the token
            raise StepError(err.status, str(err)) from err
        ids.append(term["id"])
    return ids


def _glossary_undo(ctx: Ctx, token: Any) -> None:
    ctx.require("catalog.write")
    for term_id in token or []:
        kg_store.delete_term(term_id)  # False when it is already gone


# ------------------------------------------------------------------------------------------------------------------------------ domains item


def domain_name(raw: Any) -> str:
    """A domain name as the Discover router accepts it: no double quotes (names are written into search queries), at most 80 characters."""
    return str(raw or "").replace('"', "").strip()[:MAX_DOMAIN_NAME]


def _domains_current() -> list[dict[str, str]]:
    return [{"name": d["name"], "description": d["description"]} for d in discover_store.list_domains()]


def _domains_recommend(bundle: dict[str, Any]) -> list[dict[str, str]] | None:
    raw = bundle.get("domains")
    if not isinstance(raw, list) or not raw:
        return None
    have = {d["name"].lower() for d in discover_store.list_domains()}
    out: list[dict[str, str]] = []
    for e in raw:
        name = domain_name(e.get("name"))
        if not name or name.lower() in have:
            continue
        have.add(name.lower())
        out.append({"name": name, "description": str(e.get("description") or "").strip()[:MAX_DOMAIN_TEXT]})
    return out


def create_domain(name: str, description: str, actor: str) -> dict[str, Any]:
    return discover_store.create_domain({"name": name, "description": description, "subtitle": "", "color": DOMAIN_COLOR, "icon": DOMAIN_ICON, "tag": None,
                                         "technical_contacts": [], "business_contacts": []}, actor)


def _domains_apply(ctx: Ctx, value: Any) -> list[str]:
    ctx.require("catalog.write", "sql.execute")
    ids: list[str] = []
    for e in value or []:
        name = domain_name(e.get("name")) if isinstance(e, dict) else ""
        if not name:
            raise StepError(422, "Each domain needs a name.")
        try:
            ids.append(create_domain(name, str(e.get("description") or "").strip()[:MAX_DOMAIN_TEXT], ctx.username)["id"])
        except FileExistsError:
            continue  # added by someone meanwhile: not ours
    return ids


def _domains_undo(ctx: Ctx, token: Any) -> None:
    ctx.require("catalog.write", "sql.execute")
    for domain_id in token or []:
        try:
            discover_store.delete_domain(domain_id)
        except LookupError:
            pass


# ------------------------------------------------------------------------------------------------------------------------------ the items

ITEMS: tuple[PresetItem, ...] = (
    PresetItem(
        id="governance.glossary", area="governance", label="Business glossary terms",
        why="Shared definitions of the words your business uses, so a report and its readers mean the same thing. New terms start as drafts for a steward to approve.",
        permissions=("catalog.write",), current=_glossary_current, recommend=_glossary_recommend, apply=_glossary_apply, undo=_glossary_undo,
        show=lambda v: ", ".join(e["term"] for e in v) if v else "Nothing missing"),
    PresetItem(
        id="governance.domains", area="governance", label="Data domains",
        why="Domains group data by business area in Discover, so people find the right tables by area and know who owns what.",
        permissions=("catalog.write", "sql.execute"), current=_domains_current, recommend=_domains_recommend, apply=_domains_apply, undo=_domains_undo,
        show=lambda v: ", ".join(e["name"] for e in v) if v else "Nothing missing"),
    PresetItem(
        id="governance.masking", area="governance", label="Masks for personal data columns",
        why="A mask on a tag hides personal data for everyone except administrators, in every table, as soon as a column carries the tag (the personal data scan writes it).",
        permissions=("admin.manage",), current=masks_made_here, recommend=_masking_recommend, apply=_masking_apply, undo=_masking_undo,
        show=lambda v: ", ".join(f"{e['category']} ({e['mask']})" for e in v) if v else "Nothing missing"),
)
