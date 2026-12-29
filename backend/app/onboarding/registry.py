# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The one registry of steps and preset items, and the integrity rules the kept check script enforces (`problems()`).

Steps live in `steps/<phase>.py` (one module may hold several phases), preset items in `items/<area>.py`. Adding a step or an item means adding it to its module's tuple: the
API, the readiness score and the web app pick it up with no further change.
"""
from __future__ import annotations

import importlib
import re
from functools import lru_cache

from app import helpdocs
from app.auth import permissions
from app.onboarding import phases
from app.onboarding.model import GOAL_IDS, PresetItem, Step

MODULES = ("welcome", "workspace", "security", "people", "compute", "data", "governance", "ai", "analytics", "ml", "automation", "lakebase", "operations", "golive")
ITEM_MODULES = ("security", "people", "governance", "ai")
EM_DASH = "\u2014"
_STEP_ID = re.compile(r"^[a-z]+\.[a-z0-9_]+$")
_ITEM_ID = re.compile(r"^[a-z]+\.[a-z0-9_]+$")


@lru_cache(maxsize=1)
def steps() -> tuple[Step, ...]:
    """Every step, ordered by phase and then by the order inside its module."""
    found: list[Step] = []
    for name in MODULES:
        found.extend(importlib.import_module(f"app.onboarding.steps.{name}").STEPS)
    order = {p.id: p.number for p in phases.PHASES}
    return tuple(sorted(found, key=lambda s: order.get(s.phase, 99)))  # stable: keeps the module's own order inside a phase


@lru_cache(maxsize=1)
def by_id() -> dict[str, Step]:
    return {s.id: s for s in steps()}


@lru_cache(maxsize=1)
def items() -> tuple[PresetItem, ...]:
    found: list[PresetItem] = []
    for name in ITEM_MODULES:
        found.extend(importlib.import_module(f"app.onboarding.items.{name}").ITEMS)
    return tuple(found)


@lru_cache(maxsize=1)
def item_by_id() -> dict[str, PresetItem]:
    return {i.id: i for i in items()}


def _texts(step: Step) -> list[tuple[str, str]]:
    out = [("title", step.title), ("why", step.why), *((f"how[{n}]", t) for n, t in enumerate(step.how))]
    for a in step.actions:
        out += [(f"action {a.id} label", a.label), (f"action {a.id} description", a.description), (f"action {a.id} confirm", a.confirm or "")]
        for f in a.fields:
            out += [(f"field {a.id}.{f.name} label", f.label), (f"field {a.id}.{f.name} help", f.help), *((f"field {a.id}.{f.name} option", lab) for _v, lab in f.options)]
    out += [(f"doc {d.slug}", d.label) for d in step.docs]
    return out


def _cycle(graph: dict[str, tuple[str, ...]]) -> list[str] | None:
    state: dict[str, int] = {}

    def visit(node: str, path: list[str]) -> list[str] | None:
        state[node] = 1
        for dep in graph.get(node, ()):
            if state.get(dep) == 1:
                return [*path, node, dep]
            if state.get(dep) is None and dep in graph:
                found = visit(dep, [*path, node])
                if found:
                    return found
        state[node] = 2
        return None

    for n in graph:
        if state.get(n) is None:
            found = visit(n, [])
            if found:
                return found
    return None


def problems() -> list[str]:
    """Everything wrong with the registry as a list of sentences; empty when it is sound. Used by scripts/check_onboarding.py."""
    out: list[str] = []
    all_steps = steps()
    ids = [s.id for s in all_steps]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        out.append(f"step id {dup} is defined twice")
    known = set(ids)
    docs = {d.slug: d for d in helpdocs.all_docs()}
    from app.learn_content import loader  # local: loading the courses reads files

    courses = set(loader.load())
    for s in all_steps:
        pre = f"step {s.id}: "
        if not _STEP_ID.match(s.id) or s.id.split(".")[0] != s.phase:
            out.append(pre + "the id must be `<phase>.<name>` with the phase it belongs to")
        if s.phase not in phases.BY_ID:
            out.append(pre + f"unknown phase {s.phase}")
        for field_name in ("title", "why"):
            if not getattr(s, field_name).strip():
                out.append(pre + f"{field_name} is empty")
        if not s.how or not all(h.strip() for h in s.how):
            out.append(pre + "how must have at least one non-empty line")
        if not callable(s.check):
            out.append(pre + "check is not callable")
        if not s.where.route.startswith("/"):
            out.append(pre + "where.route must be an app path")
        for p in s.permissions:
            if p not in permissions.PERMISSIONS:
                out.append(pre + f"unknown permission {p}")
        for dep in s.depends_on:
            if dep not in known:
                out.append(pre + f"depends on unknown step {dep}")
        for g in s.goals:
            if g not in GOAL_IDS:
                out.append(pre + f"unknown goal {g}")
        action_ids = [a.id for a in s.actions]
        if len(action_ids) != len(set(action_ids)):
            out.append(pre + "an action id is used twice")
        for a in s.actions:
            ap = f"{pre}action {a.id}: "
            if a.kind == "link":
                if not (a.href or "").startswith("/"):
                    out.append(ap + "a link action needs an app path in href")
                if a.run is not None:
                    out.append(ap + "a link action has no run")
            else:
                if a.run is None:
                    out.append(ap + "needs run")
                if a.kind == "test" and a.writes:
                    out.append(ap + "a test action must set writes=False")
                if a.kind == "form" and not a.fields:
                    out.append(ap + "a form action needs fields")
            for p in a.permissions:
                if p not in permissions.PERMISSIONS:
                    out.append(ap + f"unknown permission {p}")
            if not a.label.strip():
                out.append(ap + "label is empty")
        for d in s.docs:
            doc = docs.get(d.slug)
            if doc is None:
                out.append(pre + f"doc {d.slug} does not exist in docs/")
            elif d.anchor and d.anchor not in {h["anchor"] for h in doc.headings}:
                out.append(pre + f"doc {d.slug} has no heading with anchor {d.anchor}")
        for c in s.learn:
            if c not in courses:
                out.append(pre + f"learn course {c} does not exist")
        for where, text in _texts(s):
            if EM_DASH in text:
                out.append(pre + f"{where} contains an em dash")
    cyc = _cycle({s.id: s.depends_on for s in all_steps})
    if cyc:
        out.append("dependency cycle: " + " -> ".join(cyc))
    for p in phases.PHASES:
        if not any(s.phase == p.id for s in all_steps):
            out.append(f"phase {p.id} has no steps")
    it_ids = [i.id for i in items()]
    for dup in sorted({i for i in it_ids if it_ids.count(i) > 1}):
        out.append(f"preset item {dup} is defined twice")
    for i in items():
        pre = f"item {i.id}: "
        if not _ITEM_ID.match(i.id):
            out.append(pre + "the id must be `<area>.<name>`")
        if not (i.label.strip() and i.why.strip()):
            out.append(pre + "label and why are required")
        if not i.permissions:
            out.append(pre + "an item needs the permission that allows changing it")
        for p in i.permissions:
            if p not in permissions.PERMISSIONS:
                out.append(pre + f"unknown permission {p}")
        for text in (i.label, i.why):
            if EM_DASH in text:
                out.append(pre + "copy contains an em dash")
    return out
