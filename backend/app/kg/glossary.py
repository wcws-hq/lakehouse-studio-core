# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Business glossary on top of the graph: term presentation, hierarchy and auto-link suggestions.

Terms and their links live in `stores/kg.py`; this module only reads them together with one person's view of the graph, so a term never lists an asset
that person may not see.
"""
import re
from typing import Any

from app.kg.access import View
from app.kg.graph import node_out
from app.stores import kg as store

SUGGEST_MIN = 0.55
SUGGEST_LIMIT = 12
LINKABLE = ("table", "view", "column", "dbt_model", "dbt_seed", "dbt_source", "dashboard", "dataset", "notebook", "query", "vyx", "feature_view", "model", "vector_index")
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")


def words(text: str) -> list[str]:
    """Lower-cased words of snake_case, camelCase and prose; a trailing plural s is dropped so `orders` meets `order`."""
    out = []
    for w in _WORD.findall(text or ""):
        w = w.lower()
        out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return out


def hierarchy(terms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Terms with `path` (ancestor names, root first) and `depth`, in tree order."""
    by_parent: dict[str | None, list[dict[str, Any]]] = {}
    ids = {t["id"] for t in terms}
    for t in terms:
        by_parent.setdefault(t["parent_id"] if t["parent_id"] in ids else None, []).append(t)
    out: list[dict[str, Any]] = []

    def walk(parent: str | None, path: list[str]) -> None:
        for t in sorted(by_parent.get(parent, []), key=lambda x: x["name"].lower()):
            out.append({**t, "path": path, "depth": len(path)})
            walk(t["id"], [*path, t["name"]])

    walk(None, [])
    return out


def visible_links(view: View, term_id: str) -> list[dict[str, Any]]:
    """The assets linked to a term that this person may see."""
    links = [x for x in store.all_links() if x["term_id"] == term_id]
    return [{"node": node_out(view.nodes[x["asset_id"]]), "linked_by": x["linked_by"], "linked_at": x["linked_at"]} for x in links if x["asset_id"] in view.nodes]


def terms_of(asset_id: str) -> list[dict[str, Any]]:
    return [{"id": t["id"], "name": t["name"], "definition": t["definition"], "status": t["status"], "owner": t["owner"], "synonyms": t["synonyms"]}
            for t in store.terms_for_asset(asset_id)]


def suggestions(view: View, term: dict[str, Any], limit: int = SUGGEST_LIMIT) -> list[dict[str, Any]]:
    """Assets whose name or description speaks of the term, best first. Already linked and dismissed assets are left out.

    1.0 the term (or a synonym) is the asset's name; 0.8 all its words are in the name; 0.6 the phrase is in the description or comment."""
    phrases = [[w for w in words(p)] for p in [term["name"], *term["synonyms"]]]
    phrases = [p for p in phrases if p]
    if not phrases:
        return []
    taken = {x["asset_id"] for x in store.all_links() if x["term_id"] == term["id"]} | {a for t, a in store.dismissed() if t == term["id"]}
    out = []
    for nid, n in view.nodes.items():
        if n["kind"] not in LINKABLE or nid in taken:
            continue
        name_words = words(n["name"])
        text = " ".join(words(n["description"] or ""))
        best, why = 0.0, ""
        for p in phrases:
            if name_words == p:
                best, why = 1.0, "The name is the term"
            elif len(p) <= len(name_words) and all(w in name_words for w in p) and best < 0.8:
                best, why = 0.8, "The name contains the term"
            elif " ".join(p) in text and best < 0.6:
                best, why = 0.6, "The description mentions the term"
        if best >= SUGGEST_MIN:
            out.append({"node": node_out(n), "score": best, "reason": why})
    out.sort(key=lambda s: (-s["score"], s["node"]["kind"] != "table", s["node"]["name"].lower()))
    return out[:limit]


def lookup(view: View, query: str, limit: int = 5) -> list[dict[str, Any]]:
    """Terms whose name or synonym matches the query best, with their definitions and the visible assets they describe."""
    q = " ".join(words(query))
    if not q:
        return []
    scored = []
    for t in store.list_terms():
        names = [" ".join(words(x)) for x in [t["name"], *t["synonyms"]]]
        if q in names:
            score = 3
        elif any(q in n or n in q for n in names if n):
            score = 2
        elif q in " ".join(words(t["definition"])):
            score = 1
        else:
            continue
        scored.append((score, t))
    scored.sort(key=lambda x: (-x[0], x[1]["name"].lower()))
    return [{"id": t["id"], "name": t["name"], "definition": t["definition"], "status": t["status"], "owner": t["owner"], "synonyms": t["synonyms"],
             "assets": [{"id": link["node"]["id"], "kind": link["node"]["kind"], "name": link["node"]["name"], "fqn": link["node"]["fqn"]} for link in visible_links(view, t["id"])]}
            for _, t in scored[:limit]]
