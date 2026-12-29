# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The graph for models: read-only tools (`graph_*`, `glossary_lookup`, registered in `agents/workspace.py`) and the context block for the Vyx prompt.

Everything runs over the caller's own view (`app/kg/access.py`), so a model acting for a person sees what that person sees and nothing else. Results are
compact on purpose: names, kinds and one-line relations, capped, because they are read by a model.
"""
from typing import Any

from app.kg import access, glossary
from app.kg.graph import Graph
from app.kg.kinds import KINDS
from app.stores import kg as store

LIST_CAP = 40
DESCRIPTION_CAP = 160
CONTEXT_BUDGET = 3000
MAX_JOIN_HINTS = 8
MAX_TERMS = 8


def _graph(principal: dict[str, Any]) -> Graph:
    return Graph(access.view_for(principal))


def _need(g: Graph, ref: str) -> str:
    nid = g.resolve(ref)
    if nid is None:
        close = [h["name"] for h in g.search(ref, None, None, None, None, 3)]
        raise LookupError(f"No asset '{ref}' in the knowledge graph" + (f". Closest matches: {', '.join(close)}" if close else ". Try graph_search first"))
    return nid


def _brief(n: dict[str, Any]) -> dict[str, Any]:
    out = {"id": n["id"], "kind": KINDS.get(n["kind"], n["kind"]), "name": n["name"], "fqn": n["fqn"]}
    if n["owner"]:
        out["owner"] = n["owner"]
    if n["description"]:
        out["description"] = n["description"][:DESCRIPTION_CAP]
    if n["props"].get("certified"):
        out["certified"] = True
    return out


def _check_kinds(kinds: list[str] | None) -> None:
    bad = sorted(k for k in kinds or () if k not in KINDS)
    if bad:
        raise ValueError(f"unknown entity kind: {', '.join(bad)}")


def search(principal: dict[str, Any], query: str, kinds: list[str] | None = None, limit: int = 10) -> dict[str, Any]:
    _check_kinds(kinds)
    g = _graph(principal)
    hits = g.search(query, set(kinds) if kinds else None, None, None, None, min(max(limit, 1), LIST_CAP))
    return {"count": len(hits), "items": [_brief(g.nodes[h["id"]]) for h in hits]}


def neighbors(principal: dict[str, Any], node: str, depth: int = 1, direction: str = "both", kinds: list[str] | None = None) -> dict[str, Any]:
    if direction not in ("both", "up", "down"):
        raise ValueError("direction must be both, up or down")
    _check_kinds(kinds)
    g = _graph(principal)
    nid = _need(g, node)
    res = g.neighborhood(nid, min(max(depth, 1), 3), direction, set(kinds) if kinds else None, None, limit=LIST_CAP)
    names = {n["id"]: n["name"] for n in res["nodes"]}
    return {"node": _brief(g.nodes[nid]), "neighbors": [_brief(g.nodes[n["id"]]) | {"distance": n["distance"]} for n in res["nodes"] if n["id"] != nid],
            "relations": [f"{g.nodes[e['subject']]['name']} {e['kind']} {g.nodes[e['object']]['name']}" for e in res["edges"] if e["subject"] in names and e["object"] in names][:LIST_CAP * 2],
            "truncated": res["truncated"]}


def path(principal: dict[str, Any], source: str, target: str) -> dict[str, Any]:
    g = _graph(principal)
    res = g.paths(_need(g, source), _need(g, target), 1)
    if not res["paths"]:
        return {"found": False, "message": "No connection between these assets in the graph you can see"}
    p = res["paths"][0]
    steps = [f"{g.nodes[e['subject']]['name']} {e['kind']} {g.nodes[e['object']]['name']}" for e in p["edges"]]
    return {"found": True, "mode": p["mode"], "length": p["length"], "nodes": [_brief(g.nodes[n["id"]]) for n in p["nodes"]], "steps": steps}


def impact(principal: dict[str, Any], node: str, column: str | None = None, direction: str = "down", change: str = "drop") -> dict[str, Any]:
    if direction not in ("up", "down"):
        raise ValueError("direction must be up or down")
    if change not in ("drop", "rename", "type"):
        raise ValueError("change must be drop, rename or type")
    g = _graph(principal)
    nid = _need(g, node)
    if column:
        if g.nodes[nid]["kind"] not in ("table", "view"):
            raise ValueError("column impact needs a table or view")
        if not any(c["name"].lower() == column.lower() for c in g.nodes[nid]["props"].get("columns", [])):
            raise LookupError(f"{g.nodes[nid]['name']} has no column '{column}' that you can see")
        real = next(c["name"] for c in g.nodes[nid]["props"]["columns"] if c["name"].lower() == column.lower())
        res = g.column_impact(nid, real, change)
    else:
        res = g.impact(nid, direction, change)
    return {"target": _brief(g.nodes[nid]), "column": column, "summary": res["summary"],
            "affected": [{"name": a["node"]["name"], "kind": a["node"]["kind_label"], "id": a["node"]["id"], "severity": a["severity"], "distance": a["distance"],
                          "reason": a["reason"]} for a in res["affected"][:LIST_CAP]], "truncated": len(res["affected"]) > LIST_CAP}


def glossary_lookup(principal: dict[str, Any], term: str) -> dict[str, Any]:
    g = _graph(principal)
    found = glossary.lookup(g.view, term, 5)
    return {"count": len(found), "terms": [{**t, "assets": t["assets"][:LIST_CAP]} for t in found]}


# ---------------------------------------------------------------- Vyx prompt

def vyx_context(principal: dict[str, Any], tables: list[tuple[str, str]], question: str, budget: int = CONTEXT_BUDGET) -> str:
    """A short block for the Vyx system prompt: how the space's tables relate (lineage, usual joins), who certifies them, and the approved glossary
    definitions that apply to them or to words in the question. Empty when the graph has nothing to add or has never been built."""
    if store.generation() == 0:
        return ""
    g = _graph(principal)
    ids = []
    for schema, name in tables:
        nid = next((i for i, n in g.nodes.items() if n["kind"] in ("table", "view") and n["name"].lower() == name.lower() and n["fqn"].split(".")[1].lower() == schema.lower()), None)
        if nid:
            ids.append(nid)
    if not ids:
        return ""
    lines: list[str] = []
    in_space = set(ids)
    joins = sorted(((e["weight"], e) for e in g.edges if e["kind"] == "joins_with" and e["source"] in in_space and e["target"] in in_space), key=lambda x: -x[0])
    for count, e in joins[:MAX_JOIN_HINTS]:
        lines.append(f"- {g.nodes[e['source']]['name']} and {g.nodes[e['target']]['name']} are joined together in {int(count)} past statement{'s' if count != 1 else ''}.")
    for nid in ids:
        n = g.nodes[nid]
        feeds = [g.nodes[e["target"]]["name"] for e in g.edges if e["source"] == nid and e["kind"] == "derives_from" and e["target"] in in_space]
        if feeds:
            lines.append(f"- {n['name']} is built from {', '.join(sorted(feeds))}.")
        if n["props"].get("certified"):
            lines.append(f"- {n['name']} is certified.")
    out = ["Related tables:", *lines] if lines else []
    terms = _applicable_terms(g, in_space, question)
    if terms:
        out += ["Business glossary (approved definitions):", *(f"- {t['name']}: {t['definition'].strip()[:300]}" for t in terms)]
    text = "\n".join(out)
    return text[:budget].rsplit("\n", 1)[0] if len(text) > budget else text


def _applicable_terms(g: Graph, in_space: set[str], question: str) -> list[dict[str, Any]]:
    scope = in_space | {i for i, n in g.nodes.items() if n["kind"] == "column" and n["props"].get("table") in in_space}
    linked_ids = {e["target"].removeprefix("term:") for e in g.edges if e["kind"] == "documented_by" and e["source"] in scope}
    asked = set(glossary.words(question))
    out = []
    for t in store.list_terms():
        if t["status"] != "approved" or not t["definition"].strip():
            continue
        phrases = [glossary.words(x) for x in [t["name"], *t["synonyms"]]]
        if t["id"] in linked_ids or any(p and all(w in asked for w in p) for p in phrases):
            out.append(t)
    return out[:MAX_TERMS]

