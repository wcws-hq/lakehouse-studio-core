# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workspace model routing. `resolve_model(purpose)` is the only place that decides which model a feature talks to.

A route is an ordered list of steps. A step is a load-balancing group of one or more models with weights: every call picks the
members of a step in weighted random order, and the caller walks through them and on to the next step when a model errors.
"""
import random
from dataclasses import dataclass
from typing import Any

from app.ai.providers import CHAT, EMBEDDING
from app.brand import AI_NAME, AI_SLUG
from app.stores import ai as store

FAST_PURPOSE = "vyx_fast"
PURPOSES: dict[str, dict[str, str]] = {
    AI_SLUG: {"label": AI_NAME, "kind": CHAT, "help": f"Writes SQL and answers for {AI_NAME} spaces that do not pin their own model, and for the {AI_NAME} assistant in the SQL editor and notebooks."},
    FAST_PURPOSE: {"label": f"{AI_NAME} fast mode", "kind": CHAT, "fallback": AI_SLUG,
                 "help": f"The model for questions asked in Fast mode, and for agents set to the fast speed. Pick a small, quick model. With no route here, {AI_NAME} fast mode uses the {AI_NAME} route and fast agents use the Agents route."},
    "playground": {"label": "Playground", "kind": CHAT, "help": "The model a new Playground chat starts with when you choose Routed default."},
    "sql_assistant": {"label": "SQL helper", "kind": CHAT, "help": "Generates SQL for dashboard datasets and summarizes saved queries."},
    "summarization": {"label": "Summarization", "kind": CHAT, "help": "Plain-language answers written from query results."},
    "agents": {"label": "Agents", "kind": CHAT, "help": "The model agents and evaluation judges use when set to Routed default."},
    "docintel": {"label": "Document Intelligence", "kind": CHAT, "help": "Extracts fields from documents, classifies them and helps decide what happens next. Document text is sent here, so prefer a model you trust with it; cloud models are used only when Document Intelligence is allowed to use external models (Settings)."},
    "embeddings": {"label": "Embeddings", "kind": EMBEDDING, "help": "Vector embeddings for search and retrieval."},
}
AUTO = "auto"


@dataclass(frozen=True)
class Resolved:
    purpose: str
    candidates: list[str]  # models to try, in order
    source: str  # "explicit" | "route" | "default"


def _usable(kind: str) -> dict[str, dict[str, Any]]:
    return {m["alias"]: m for m in store.list_models() if m["enabled"] and m["provider_enabled"] and m["kind"] == kind}


def _weighted_order(members: list[dict[str, Any]]) -> list[str]:
    """Weighted random order without replacement (Efraimidis-Spirakis), so a 3:1 group serves the first member about three times in four."""
    keyed = sorted(members, key=lambda m: random.random() ** (1.0 / max(m["weight"], 1)), reverse=True)
    return [m["model"] for m in keyed]


def configured_route(purpose: str) -> list[list[dict[str, Any]]]:
    return store.get_routing().get(purpose, {}).get("steps", [])


def has_route(purpose: str) -> bool:
    """Whether an administrator configured a route for `purpose` itself (not through its fallback)."""
    return bool(configured_route(purpose))


def resolve_model(purpose: str, model: str | None = None) -> Resolved:
    """Models to try for `purpose`. An explicit `model` (anything but "auto") is used as given, with no substitution. A purpose with a `fallback` and no route of
    its own resolves as the fallback purpose, so that purpose's route and policy constraints apply (the result names the purpose that was used)."""
    from app.ai.gateway import GatewayError  # local import: gateway imports this module

    if purpose not in PURPOSES:
        raise GatewayError(f"Unknown purpose: {purpose}")
    if "fallback" in PURPOSES[purpose] and not has_route(purpose) and not (model and model != AUTO):
        return resolve_model(PURPOSES[purpose]["fallback"], model)
    kind = PURPOSES[purpose]["kind"]
    usable = _usable(kind)
    if model and model != AUTO:
        if model not in usable:
            raise GatewayError(f"Model '{model}' is not available. It is not configured, is disabled, or is not {'an embedding' if kind == EMBEDDING else 'a chat'} model.")
        return Resolved(purpose, [model], "explicit")
    candidates: list[str] = []
    for step in configured_route(purpose):
        for alias in _weighted_order([m for m in step if m["model"] in usable]):
            if alias not in candidates:
                candidates.append(alias)
    if candidates:
        return Resolved(purpose, candidates, "route")
    if kind == CHAT:
        chosen = store.get_kv("default_model")
        if chosen in usable:
            return Resolved(purpose, [chosen], "default")
    if usable:
        return Resolved(purpose, [next(iter(usable))], "default")
    what = "embedding model" if kind == EMBEDDING else "chat model"
    raise GatewayError(f"No {what} is available for {PURPOSES[purpose]['label']}. Add a connection and enable {'an' if kind == EMBEDDING else 'a'} {what} in AI Gateway.")


def validate_steps(purpose: str, steps: Any) -> list[list[dict[str, Any]]]:
    """Check a submitted route against the live model list and return it normalised. Raises ValueError."""
    if purpose not in PURPOSES:
        raise ValueError(f"Unknown purpose: {purpose}")
    kind = PURPOSES[purpose]["kind"]
    known = {m["alias"]: m for m in store.list_models() if m["kind"] == kind}
    if not isinstance(steps, list) or len(steps) > 8:
        raise ValueError("A route has at most 8 steps")
    out: list[list[dict[str, Any]]] = []
    seen: set[str] = set()
    for step in steps:
        if not isinstance(step, list) or not step or len(step) > 8:
            raise ValueError("Each step needs between 1 and 8 models")
        members = []
        for member in step:
            alias, weight = member.get("model"), member.get("weight", 1)
            if alias not in known:
                raise ValueError(f"'{alias}' is not {'an embedding' if kind == EMBEDDING else 'a chat'} model in the gateway")
            if alias in seen:
                raise ValueError(f"'{alias}' appears twice in the route")
            if not isinstance(weight, int) or not 1 <= weight <= 100:
                raise ValueError("Weights are whole numbers from 1 to 100")
            seen.add(alias)
            members.append({"model": alias, "weight": weight})
        out.append(members)
    return out
