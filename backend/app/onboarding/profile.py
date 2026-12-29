# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The workspace profile: what the organization told the setup companion. Enums, validation and the saved record."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.onboarding import store
from app.onboarding.model import GOALS, StepError

INDUSTRIES: tuple[tuple[str, str], ...] = (
    ("finance", "Finance and banking"), ("insurance", "Insurance"), ("healthcare", "Healthcare and life sciences"), ("retail", "Retail and e-commerce"),
    ("manufacturing", "Manufacturing"), ("telecom", "Telecom"), ("energy", "Energy and utilities"), ("public_sector", "Public sector"),
    ("education", "Education"), ("media", "Media"), ("logistics", "Logistics"), ("saas", "SaaS and tech"), ("other", "Other"),
)
COMPANY_SIZES = (("1-10", "1 to 10 people"), ("11-50", "11 to 50"), ("51-200", "51 to 200"), ("201-1000", "201 to 1,000"), ("1000+", "More than 1,000"))
TEAM_SIZES = (("1", "Just me"), ("2-5", "2 to 5"), ("6-20", "6 to 20"), ("21-100", "21 to 100"), ("100+", "More than 100"))
SENSITIVITIES = (("public", "Public"), ("internal", "Internal"), ("confidential", "Confidential"), ("regulated", "Regulated"))
COMPLIANCE = (("gdpr", "GDPR"), ("hipaa", "HIPAA"), ("soc2", "SOC 2"), ("pci", "PCI DSS"), ("iso27001", "ISO 27001"), ("ccpa", "CCPA"), ("none", "None"))
REGIONS = (("us", "United States"), ("eu", "European Union"), ("uk", "United Kingdom"), ("canada", "Canada"), ("apac", "Asia Pacific"), ("latam", "Latin America"),
           ("mea", "Middle East and Africa"), ("other", "Other"))
DEPLOYMENTS = (("on_prem", "On premises"), ("cloud_vm", "Cloud virtual machine"))

ORGANIZATION_MAX = 120
JOB_TITLE_MAX = 80
WORKSPACE_FIELDS = ("industry", "company_size", "team_size", "goals", "sensitivity", "compliance", "region", "deployment", "organization")
_SINGLE = {"industry": INDUSTRIES, "company_size": COMPANY_SIZES, "team_size": TEAM_SIZES, "sensitivity": SENSITIVITIES, "region": REGIONS, "deployment": DEPLOYMENTS}
REQUIRED_FOR_COMPLETE = ("industry", "company_size", "goals", "sensitivity", "region")


def options() -> dict[str, Any]:
    def listing(pairs: tuple[tuple[str, str], ...]) -> list[dict[str, str]]:
        return [{"id": i, "label": label} for i, label in pairs]

    return {"industries": listing(INDUSTRIES), "company_sizes": listing(COMPANY_SIZES), "team_sizes": listing(TEAM_SIZES), "goals": listing(GOALS),
            "sensitivities": listing(SENSITIVITIES), "compliance": listing(COMPLIANCE), "regions": listing(REGIONS), "deployments": listing(DEPLOYMENTS)}


def _clean_text(value: Any, field: str, limit: int) -> str:
    if not isinstance(value, str):
        raise StepError(422, f"{field} must be text.", "invalid")
    text = " ".join(value.split())
    if len(text) > limit:
        raise StepError(422, f"{field} can be at most {limit} characters.", "invalid")
    if any(ord(ch) < 32 or ch in "\u202e\u202d\u200b\u2066\u2067\u2068\u2069" for ch in text):
        raise StepError(422, f"{field} has characters that cannot be shown.", "invalid")
    return text


def _clean_list(value: Any, field: str, allowed: tuple[tuple[str, str], ...]) -> list[str]:
    ids = [i for i, _ in allowed]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise StepError(422, f"{field} must be a list of: {', '.join(ids)}.", "invalid")
    bad = sorted({v for v in value if v not in ids})
    if bad:
        raise StepError(422, f"{field} has unknown values ({', '.join(bad[:5])}). Allowed: {', '.join(ids)}.", "invalid")
    return [i for i in ids if i in value]


def validate(values: dict[str, Any]) -> dict[str, Any]:
    """The cleaned workspace fields of `values` (only the keys present). Raises StepError 422 naming the field and the allowed values."""
    out: dict[str, Any] = {}
    for key, pairs in _SINGLE.items():
        if key in values:
            v = values[key]
            ids = [i for i, _ in pairs]
            if not isinstance(v, str) or v not in ids:
                raise StepError(422, f"{key} must be one of: {', '.join(ids)}.", "invalid")
            out[key] = v
    if "goals" in values:
        out["goals"] = _clean_list(values["goals"], "goals", GOALS)
    if "compliance" in values:
        comp = _clean_list(values["compliance"], "compliance", COMPLIANCE)
        if "none" in comp and len(comp) > 1:
            raise StepError(422, "compliance: none cannot be combined with other regimes.", "invalid")
        out["compliance"] = comp
    if "organization" in values:
        out["organization"] = _clean_text(values["organization"], "organization", ORGANIZATION_MAX)
    return out


def clean_job_title(value: Any) -> str:
    return _clean_text(value, "job_title", JOB_TITLE_MAX)


def get() -> dict[str, Any] | None:
    return store.get_profile()


def _filled(p: dict[str, Any]) -> dict[str, Any]:
    return {"industry": p.get("industry"), "company_size": p.get("company_size"), "team_size": p.get("team_size"), "goals": list(p.get("goals") or []),
            "sensitivity": p.get("sensitivity"), "compliance": list(p.get("compliance") or []), "region": p.get("region"), "deployment": p.get("deployment"),
            "organization": p.get("organization", "")}


def effective() -> dict[str, Any]:
    """The profile with defaults filled in for anything unset, for applicability rules and bundles: never None."""
    return _filled(store.get_profile() or {})


def public(saved: dict[str, Any] | None) -> dict[str, Any] | None:
    """The saved profile as the API documents it: every field present (lists empty, other answers null until given), None before the first save.
    The store keeps only the answers given so far, and the welcome saves one step at a time."""
    if saved is None:
        return None
    return {**_filled(saved), "updated_at": saved.get("updated_at"), "updated_by": saved.get("updated_by")}


def complete(profile: dict[str, Any] | None) -> bool:
    p = profile or {}
    return all(bool(p.get(k)) for k in REQUIRED_FOR_COMPLETE)


def save(values: dict[str, Any], by: str) -> tuple[dict[str, Any], bool]:
    """Merge the cleaned `values` into the saved profile. Returns (profile, changed); nothing is written and `changed` is False when no value differs."""
    cur = store.get_profile() or {}
    new = {**cur, **values}
    if all(cur.get(k) == v for k, v in values.items()) and cur:
        return cur, False
    new["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    new["updated_by"] = by
    store.save_profile(new)
    return new, True
