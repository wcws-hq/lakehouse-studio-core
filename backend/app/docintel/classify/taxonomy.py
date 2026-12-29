# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Semantic checks and flattening of a classification taxonomy.

A taxonomy is a tree of labels. Only leaves are classes: a label with children is a grouping and never a result by itself. A leaf is addressed by its path,
the names from the top joined with "/" (`finance/invoice`); that path is the label everywhere (scores, results, training examples, review corrections).
The data model (`app.docintel.models.Taxonomy`) checks types and ranges; `check` here adds the rules that need the whole tree.
"""
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from typing import Iterable

from app.docintel.errors import DocIntelError
from app.docintel.models import UNKNOWN_LABEL, LabelSpec, Taxonomy

SEP = "/"
MAX_DEPTH = 4
MAX_LEAVES = 500
MAX_EXAMPLE_CHARS = 600
MAX_NAME_CHARS = 120
_ENGINE_KEY = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")  # control characters and the text-direction overrides that make a name read backwards


@dataclass
class LeafLabel:
    path: str  # "finance/invoice"
    parts: list[str]  # ["finance", "invoice"]
    description: str  # the ancestors' descriptions followed by the label's own, so a leaf is understood in context
    examples: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)


def _bad(message: str, label: str | None = None) -> DocIntelError:
    return DocIntelError("taxonomy_invalid", message, details={"label": label} if label else {})


def _where(path: str) -> str:
    return f"'{path}'"


def _check_name(name: str, parent: str) -> None:
    where = _where(parent) if parent else "the top level"
    if not name.strip():
        raise _bad(f"A label under {where} has no name", parent or None)
    if name != name.strip():
        raise _bad(f"The label name '{name}' under {where} starts or ends with a space", parent or None)
    if SEP in name:
        raise _bad(f"The label name '{name}' contains '/', which separates the levels of a path. Nest the label under its parent instead", f"{parent}{SEP}{name}" if parent else name)
    if _CONTROL.search(name):
        raise _bad(f"The label name '{name}' contains a control character or a text-direction override", parent or None)
    if len(name) > MAX_NAME_CHARS:
        raise _bad(f"The label name '{name[:30]}...' is longer than {MAX_NAME_CHARS} characters", parent or None)


def _check_texts(path: str, kind: str, values: list[str], limit: int | None) -> None:
    for v in values:
        if not v.strip():
            raise _bad(f"The label {_where(path)} has an empty {kind}", path)
        if limit is not None and len(v) > limit:
            raise _bad(f"An example of {_where(path)} has {len(v)} characters; examples may have at most {limit}. Use a short, typical excerpt", path)


def _walk(labels: list[LabelSpec], parent: str, depth: int, leaves: list[LabelSpec], paths: dict[str, bool]) -> None:
    """Checks one level and recurses; `paths` maps every path (casefolded) to whether it is a leaf."""
    seen: dict[str, str] = {}
    for spec in labels:
        _check_name(spec.name, parent)
        path = f"{parent}{SEP}{spec.name}" if parent else spec.name
        if depth > MAX_DEPTH:
            raise _bad(f"The label {_where(path)} is nested {depth} levels deep; the most allowed is {MAX_DEPTH}", path)
        key = spec.name.casefold()
        if key in seen:
            raise _bad(f"Two labels under {_where(parent) if parent else 'the top level'} are called '{seen[key]}' and '{spec.name}'. Names must differ, ignoring letter case", path)
        seen[key] = spec.name
        _check_texts(path, "example", spec.examples, MAX_EXAMPLE_CHARS)
        _check_texts(path, "alias", spec.aliases, MAX_NAME_CHARS)
        paths[path.casefold()] = not spec.children
        if spec.children:
            _walk(spec.children, path, depth + 1, leaves, paths)
        else:
            leaves.append(spec)
            if len(leaves) > MAX_LEAVES:
                raise _bad(f"The taxonomy has more than {MAX_LEAVES} labels that can be assigned; split it into several taxonomies", path)


def check(t: Taxonomy) -> Taxonomy:
    """Raises `taxonomy_invalid` (with the label path in `details`) for a taxonomy that cannot work, and returns it unchanged otherwise."""
    if not t.labels:
        raise _bad("The taxonomy needs at least one label")
    leaves: list[LabelSpec] = []
    paths: dict[str, bool] = {}
    _walk(t.labels, "", 1, leaves, paths)
    flat = flatten(t)
    _check_aliases(flat)
    _check_unknown(t, paths)
    _check_weights(t)
    return t


def _check_unknown(t: Taxonomy, paths: dict[str, bool]) -> None:
    if t.unknown.mode != "label":
        return
    label = t.unknown.label
    if not label.strip() or label != label.strip():
        raise _bad("The label for unknown documents must not be empty or start or end with a space")
    if label.casefold() in paths:
        raise _bad(f"The label for unknown documents, '{label}', is reserved for documents that fit none of the labels, so no label of the taxonomy may have that name (ignoring letter case). "
                   f"Rename that label, or give the unknown label another name; its default is '{UNKNOWN_LABEL}'", label)


def _label_paths(labels: list[dict]) -> set[str]:
    return {p for spec in labels for p in (spec["name"].casefold(), *(f"{spec['name']}{SEP}{c}".casefold() for c in _label_paths(spec.get("children") or [])))}


def reserve_unknown_label(body: dict) -> dict | None:
    """The stored body of a taxonomy saved while its unknown label could also be one of its own labels (a catch-all `other` that was both), with the unknown label renamed to a
    free name, or None when the body needs nothing. The label of the taxonomy stays an ordinary label; only the fallback for documents that fit none gets the reserved name."""
    unknown = body.get("unknown") or {}
    taken = _label_paths(body.get("labels") or [])
    if unknown.get("mode") != "label" or str(unknown.get("label", "")).casefold() not in taken:
        return None
    renamed = UNKNOWN_LABEL
    while renamed.casefold() in taken:
        renamed += "_"
    return {**body, "unknown": {**unknown, "label": renamed}}


def _check_weights(t: Taxonomy) -> None:
    weights = t.engine.weights
    for key, w in weights.items():
        if not _ENGINE_KEY.match(key):
            raise _bad(f"The engine weight name '{key}' is not an engine id (lowercase letters, digits, '-' and '_')")
        if not math.isfinite(w) or w < 0:
            raise _bad(f"The weight of '{key}' must be a number that is zero or more")
    if t.engine.mode == "ensemble" and not any(w > 0 for w in weights.values()):
        raise _bad("The ensemble needs at least one engine with a weight above zero")


def flatten(t: Taxonomy) -> list[LeafLabel]:
    """The leaves of the hierarchy in the order they are written, each with its full path and context."""
    out: list[LeafLabel] = []

    def walk(labels: Iterable[LabelSpec], parts: list[str], inherited: list[str]) -> None:
        for spec in labels:
            here = [*parts, spec.name]
            desc = [*inherited, spec.description.strip()]
            if spec.children:
                walk(spec.children, here, [d for d in desc if d])
            else:
                out.append(LeafLabel(path=SEP.join(here), parts=here, description=" ".join(d for d in desc if d), examples=list(spec.examples), aliases=list(spec.aliases)))

    walk(t.labels, [], [])
    return out


def ancestors(path: str) -> list[str]:
    """The groupings above a path, top first: `a/b/c` gives `["a", "a/b"]`."""
    parts = path.split(SEP)
    return [SEP.join(parts[:i]) for i in range(1, len(parts))]


def _squash(s: str) -> str:
    """The form labels are compared in: case, spaces, '_', '-' and '/' do not matter."""
    return re.sub(r"[\s_\-/]+", " ", s).strip().casefold()


def _check_aliases(flat: list[LeafLabel]) -> None:
    """An alias must name exactly one label (it is how a model's answer is mapped back), so it may not equal another label's path, last name or alias."""
    plain: dict[str, set[str]] = {}
    for leaf in flat:
        for term in (leaf.path, leaf.parts[-1]):
            plain.setdefault(_squash(term), set()).add(leaf.path)
    owner: dict[str, str] = {}
    for leaf in flat:
        for alias in leaf.aliases:
            key = _squash(alias)
            others = (plain.get(key, set()) | ({owner[key]} if key in owner else set())) - {leaf.path}
            if others:
                raise _bad(f"The alias '{alias}' of {_where(leaf.path)} is also used by {_where(sorted(others)[0])}. Each alias may name one label", leaf.path)
            owner[key] = leaf.path


def resolve_label(text: str, leaves: list[LeafLabel]) -> str | None:
    """Maps a label as a person or a model wrote it to a leaf path. Tries the exact path, then the path ignoring case, spaces, '_', '-' and '/', an alias, and finally a
    last name that is unique among the leaves. Returns None when nothing matches or the text is ambiguous."""
    wanted = text.strip().strip("`'\"")
    if not wanted:
        return None
    if any(leaf.path == wanted for leaf in leaves):
        return wanted
    key = _squash(wanted)
    for leaf in leaves:
        if _squash(leaf.path) == key:
            return leaf.path
    alias_hits = {leaf.path for leaf in leaves if any(_squash(a) == key for a in leaf.aliases)}
    if len(alias_hits) == 1:
        return next(iter(alias_hits))
    last_hits = {leaf.path for leaf in leaves if _squash(leaf.parts[-1]) == key}
    if len(last_hits) == 1:
        return next(iter(last_hits))
    return None


def fingerprint(t: Taxonomy) -> str:
    """sha256 of everything about the labels that changes what they mean (names, descriptions, examples, aliases), not of settings such as the engine policy.
    Caches of label embeddings are keyed by it."""
    def node(spec: LabelSpec) -> dict:
        return {"n": spec.name, "d": spec.description, "e": spec.examples, "a": spec.aliases, "c": [node(c) for c in spec.children]}

    return hashlib.sha256(json.dumps([node(s) for s in t.labels], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
