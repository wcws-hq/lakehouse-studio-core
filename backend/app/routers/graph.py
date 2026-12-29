# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Knowledge graph API: explore, search, paths, impact analysis, insights, business glossary, refresh.

Everything a person reads is projected through `app.kg.access.view_for`, so hidden assets and masked column names never leave the server. Reading needs
`catalog.read`; changing the glossary or refreshing needs `catalog.write` (read-only roles are also stopped by the auth middleware); the refresh schedule
is an administrator setting.
"""
from typing import Any

import networkx as nx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app import pagination as pg
from app.auth import rbac
from app.kg import access, build, glossary
from app.kg.collect import edge, node
from app.kg.graph import Graph, edge_out, node_out
from app.kg.kinds import EDGES, KINDS, column_id, split_column_id
from app.pagination_routes import bounded, paged
from app.routers.settings import audit, require
from app.stores import discover as discover_store
from app.stores import kg as store

router = APIRouter(prefix="/api/graph", tags=["graph"])

read = require("catalog.read")
write = require("catalog.write")
admin = require("admin.manage")
Principal = dict[str, Any]

CONTEXT_KINDS = ("user", "group", "domain", "tag", "term", "column", "dbt_test", "model_version", "dataset")
# What the explorer shows before any filter is chosen: the assets themselves, with dbt resources folded into the tables they build.
DEFAULT_KINDS = [k for k in KINDS if (k not in CONTEXT_KINDS and not k.startswith("dbt_")) or k == "dataset"]


def _graph(p: Principal) -> Graph:
    return Graph(access.view_for(p))


def _node_id(g: Graph, ref: str) -> str:
    nid = g.resolve(ref)
    if nid is None:
        raise HTTPException(status_code=404, detail=f"{ref} is not in the knowledge graph, or you may not see it. Refresh the graph if it was just created.")
    return nid


def _csv(value: str) -> set[str] | None:
    return {v for v in value.split(",") if v} or None


def _check_kinds(kinds: set[str] | None, allowed: dict[str, Any], what: str) -> None:
    bad = sorted(k for k in kinds or () if k not in allowed)
    if bad:
        raise HTTPException(status_code=400, detail=f"unknown {what}: {', '.join(bad)}")


@router.get("/meta")
def meta(_p: Principal = Depends(read)):
    return {"kinds": [{"value": k, "label": v} for k, v in KINDS.items()],
            "edge_kinds": [{"value": k, "label": v["label"], "help": v["help"], "dependence": v["depends"] is not None} for k, v in EDGES.items()],
            "context_kinds": list(CONTEXT_KINDS), "default_kinds": DEFAULT_KINDS, "changes": [{"value": "drop", "label": "Drop"}, {"value": "rename", "label": "Rename"}, {"value": "type", "label": "Change type"}]}


# ---------------------------------------------------------------- build and refresh

@router.get("/status")
def status(p: Principal = Depends(read)):
    """The build state. The size of the last build is the size of what the caller sees, not of the whole graph, and the collectors' error texts (which can name objects)
    are for administrators."""
    out = build.status()
    last = out["last"]
    if last is not None and not rbac.has_permission(p["id"], "admin.manage"):
        g = _graph(p)
        out = {**out, "last": {**last, "nodes": len(g.nodes), "edges": len(g.edges), "added": 0, "updated": 0, "removed": 0,
                               "errors": [f"{len(last['errors'])} source(s) had problems. A workspace administrator can see the details."] if last["errors"] else []}}
    return out


@router.post("/refresh", status_code=202)
def refresh(p: Principal = Depends(write)):
    try:
        res = build.start("manual", p["username"])
    except build.Busy as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    audit(p, "graph.refresh", "knowledge_graph")
    return res


class ScheduleBody(BaseModel):
    interval_minutes: int


@router.put("/schedule")
def set_schedule(body: ScheduleBody, p: Principal = Depends(admin)):
    try:
        build.set_interval(body.interval_minutes)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    audit(p, "graph.schedule", "knowledge_graph", details={"interval_minutes": body.interval_minutes})
    return build.status()


def _impact_page(request: Request, out: dict[str, Any]) -> dict[str, Any]:
    """Page `affected` (slice, at most 1000 per response) and keep the edges consistent: an edge travels with the page that holds its later affected endpoint."""
    affected = out["affected"]
    pager = pg.from_request(request)
    page, token = pg.slice_list(pager, affected, lambda a: f"id:{a['node']['id']}")
    if token is None and len(page) == len(affected):
        return out
    pos = {a["node"]["id"]: i for i, a in enumerate(affected)}
    lo, hi = pos[page[0]["node"]["id"]], pos[page[-1]["node"]["id"]]
    edges = []
    for e in out["edges"]:
        at = [pos[x] for x in (e["source"], e["target"]) if x in pos]
        if (lo <= max(at) <= hi) if at else lo == 0:
            edges.append(e)
    return {**out, "affected": page, "edges": edges, **({pg.NEXT_TOKEN: token} if token else {})}


# ---------------------------------------------------------------- search and exploration

@router.get("/search", **paged("items", mode="offset", default=30, maximum=99))
def search(q: str = "", kinds: str = "", domain: str | None = None, tag: str | None = None, certified: bool | None = None,
           limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0, le=100000), p: Principal = Depends(read)):
    """Ranked by relevance (ties by name, then id). `offset` skips that many ranked results; `page_size` / `page_token` page the same ranking."""
    wanted = _csv(kinds)
    _check_kinds(wanted, KINDS, "entity kind")
    g = _graph(p)
    return {"items": g.search(q, wanted, domain, tag, certified, offset + limit)[offset:], "facets": g.facets()}


@router.get("/landscape", **bounded("nodes are cut to the top `limit` (Query le=400) by importance in code, edges are only those between the shown nodes: the page is one consistent graph"))
def landscape(kinds: str = "", domain: str | None = None, tag: str | None = None, certified: bool | None = None, limit: int = Query(200, ge=10, le=400),
              p: Principal = Depends(read)):
    """The assets that make up the workspace's data flow, most important first, with the edges between them and their community."""
    wanted = _csv(kinds)
    _check_kinds(wanted, KINDS, "entity kind")
    g = _graph(p)
    allowed = wanted or set(DEFAULT_KINDS)
    ranked = [r["node"]["id"] for r in g.importance(len(g.nodes), allowed)]
    chosen = []
    for nid in ranked:
        n = g.nodes[nid]
        p_ = n["props"]
        if (domain and p_.get("domain") != domain) or (tag and tag not in (p_.get("tags") or [])) or (certified is not None and bool(p_.get("certified")) != certified):
            continue
        chosen.append(nid)
    shown = set(chosen[:limit])
    connected = {e["source"] for e in g.edges if e["target"] in shown} | {e["target"] for e in g.edges if e["source"] in shown}
    comm = g.communities()
    edges = [e for e in g.edges if e["source"] in shown and e["target"] in shown and e["kind"] not in ("owned_by", "member_of", "tagged_with", "in_domain", "certified", "has_column")]
    return {"nodes": [{**node_out(g.nodes[i]), "community": comm["membership"].get(i)} for i in chosen[:limit]], "edges": [edge_out(e) for e in edges],
            "total": len(chosen), "truncated": len(chosen) > limit, "connected": len(connected & shown), "communities": comm["count"]}


@router.get("/node")
def node_detail(id: str, p: Principal = Depends(read)):
    g = _graph(p)
    virtual = None if g.resolve(id) else g.virtual_column(id)
    if virtual:
        t = g.nodes[virtual[0]]
        c = next(c for c in t["props"]["columns"] if c["name"] == virtual[1])
        n = {"id": column_id(t["fqn"], virtual[1]), "kind": "column", "name": virtual[1], "fqn": f"{t['fqn']}.{virtual[1]}", "owner": t["owner"], "description": c.get("comment", ""),
             "href": t["href"], "updated_at": None, "source": "warehouse", "props": {"table": t["id"], "type": c["type"]}}
        nid = n["id"]
    else:
        nid = _node_id(g, id)
        n = g.nodes[nid]
    up = len(nx.ancestors(g.flow, nid)) if nid in g.flow else 0
    down = len(nx.descendants(g.flow, nid)) if nid in g.flow else 0
    usage = None
    if n["kind"] in ("table", "view"):
        usage = discover_store.usage_for(f"{n['kind']}:{n['fqn']}")
    return {"node": node_out(n, detail=True), "related": g.related(nid) if nid in g.nodes else {}, "terms": glossary.terms_of(nid), "usage": usage,
            "counts": {"upstream": up, "downstream": down}}


@router.get("/related", **bounded("every bucket is cut to `limit` (Query le=30) in Graph.related"))
def related(node: str, limit: int = Query(8, ge=1, le=30), p: Principal = Depends(read)):
    """Related assets of a table, view or dashboard for catalog and Discover pages: what uses it, what it is built from, usual joins, similar tables, terms."""
    g = _graph(p)
    nid = g.resolve(node)
    if nid is None:
        return {"node": None, "related": {}}
    return {"node": node_out(g.nodes[nid]), "related": g.related(nid, limit)}


@router.get("/neighborhood", **bounded("Graph.neighborhood stops at MAX_NODES (400) nodes and returns only the edges between them"))
def neighborhood(node: str, depth: int = Query(1, ge=1, le=4), direction: str = "both", kinds: str = "", edge_kinds: str = "", p: Principal = Depends(read)):
    if direction not in ("both", "up", "down"):
        raise HTTPException(status_code=400, detail="direction must be both, up or down")
    node_kinds, e_kinds = _csv(kinds), _csv(edge_kinds)
    _check_kinds(node_kinds, KINDS, "entity kind")
    _check_kinds(e_kinds, EDGES, "relationship kind")
    g = _graph(p)
    return g.neighborhood(_node_id(g, node), depth, direction, node_kinds, e_kinds)


@router.get("/path", **bounded("at most `k` paths (Query le=5), taken by _take in Graph.paths"))
def path(source: str, target: str, k: int = Query(3, ge=1, le=5), p: Principal = Depends(read)):
    g = _graph(p)
    return g.paths(_node_id(g, source), _node_id(g, target), k)


@router.get("/impact", **paged("affected", mode="native"))
def impact(request: Request, node: str, column: str | None = None, direction: str = "down", change: str = "drop", p: Principal = Depends(read)):
    """Upstream or downstream dependence of an asset. With `column` (or a `column:` node) it simulates dropping or renaming that column. `affected` is paged (at most
    1000 per response, a `next_page_token` when there are more); each edge is delivered with the page that holds its later endpoint, so the pages together carry every edge."""
    if direction not in ("up", "down"):
        raise HTTPException(status_code=400, detail="direction must be up or down")
    if change not in ("drop", "rename", "type"):
        raise HTTPException(status_code=400, detail="change must be drop, rename or type")
    g = _graph(p)
    parts = split_column_id(node)
    if parts and not column:
        node, column = f"table:{parts[0]}", parts[1]
    nid = _node_id(g, node)
    if column:
        n = g.nodes[nid]
        match = next((c["name"] for c in n["props"].get("columns", []) if c["name"].lower() == column.lower()), None) if n["kind"] in ("table", "view") else None
        if match is None:
            raise HTTPException(status_code=404, detail=f"{n['name']} has no column {column} that you can see")
        return _impact_page(request, g.column_impact(nid, match, change))
    return _impact_page(request, g.impact(nid, direction, change))


@router.get("/insights", **bounded("every list is cut to `limit` (Query le=50; orphans and stale to 3x that) in code"))
def insights(days: int = Query(90, ge=7, le=3650), limit: int = Query(15, ge=1, le=50), p: Principal = Depends(read)):
    g = _graph(p)
    comm = g.communities()
    return {"important": g.importance(limit), "orphans": g.orphans(limit * 3), "stale": g.stale(days, limit * 3), "duplicates": g.duplicates(limit),
            "communities": {"count": comm["count"], "items": comm["communities"][:limit]}, "facets": g.facets(), "stale_days": days}


# ---------------------------------------------------------------- glossary

class TermBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    definition: str = Field("", max_length=4000)
    synonyms: list[str] = Field(default_factory=list, max_length=30)
    owner: str = Field("", max_length=120)
    status: str = "draft"
    parent_id: str | None = None


class TermPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    definition: str | None = Field(None, max_length=4000)
    synonyms: list[str] | None = Field(None, max_length=30)
    owner: str | None = Field(None, max_length=120)
    status: str | None = None
    parent_id: str | None = None


class LinkBody(BaseModel):
    asset_ids: list[str] = Field(min_length=1, max_length=100)


class DismissBody(BaseModel):
    asset_id: str


def _glossary_errors(fn):
    try:
        return fn()
    except store.GlossaryError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e


@router.get("/glossary", **paged("items", ident=("id",)))
def list_glossary(q: str = "", status: str | None = None, p: Principal = Depends(read)):
    g = _graph(p)
    counts: dict[str, int] = {}
    for link in store.all_links():
        if link["asset_id"] in g.nodes:
            counts[link["term_id"]] = counts.get(link["term_id"], 0) + 1
    terms = store.list_terms()
    names = {t["id"]: t["name"] for t in terms}
    out = []
    for t in glossary.hierarchy(terms):
        if status and t["status"] != status:
            continue
        if q and q.lower() not in f"{t['name']} {t['definition']} {' '.join(t['synonyms'])}".lower():
            continue
        out.append({**t, "asset_count": counts.get(t["id"], 0), "parent_name": names.get(t["parent_id"] or "")})
    return {"items": out, "total": len(terms)}


@router.get("/glossary/lookup", **bounded("top `limit` matches (Query le=20) in glossary.lookup"))
def glossary_lookup(q: str, limit: int = Query(5, ge=1, le=20), p: Principal = Depends(read)):
    """Terms matching a search text, with the assets they describe. Discover shows these next to its asset results."""
    return {"items": glossary.lookup(_graph(p).view, q, limit)}


@router.post("/glossary", status_code=201)
def create_term(body: TermBody, p: Principal = Depends(write)):
    t = _glossary_errors(lambda: store.create_term(name=body.name, definition=body.definition, synonyms=body.synonyms, owner=body.owner or p["username"], status=body.status,
                                                   parent_id=body.parent_id, actor=p["username"]))
    audit(p, "graph.term.create", "glossary_term", t["id"], t["name"], {"status": t["status"]})
    return t


def _term_out(g: Graph, t: dict[str, Any]) -> dict[str, Any]:
    """A term as one person may see it. The stored link list names every linked asset, hidden ones included, so only the visible assets leave here."""
    visible = glossary.visible_links(g.view, t["id"])
    children = [{"id": c["id"], "name": c["name"], "status": c["status"]} for c in store.list_terms() if c["parent_id"] == t["id"]]
    parent = store.get_term(t["parent_id"]) if t["parent_id"] else None
    return {**{k: v for k, v in t.items() if k != "links"}, "parent_name": parent["name"] if parent else None, "children": children,
            "assets": visible, "asset_count": len(visible)}


@router.get("/glossary/{term_id}")
def get_term(term_id: str, p: Principal = Depends(read)):
    t = store.get_term(term_id)
    if t is None:
        raise HTTPException(status_code=404, detail="Term not found")
    return _term_out(_graph(p), t)


@router.patch("/glossary/{term_id}")
def update_term(term_id: str, body: TermPatch, p: Principal = Depends(write)):
    t = _glossary_errors(lambda: store.update_term(term_id, body.model_dump(exclude_unset=True), p["username"]))
    audit(p, "graph.term.update", "glossary_term", term_id, t["name"], {"fields": sorted(body.model_dump(exclude_unset=True)), "status": t["status"]})
    return _term_out(_graph(p), t)


@router.delete("/glossary/{term_id}", status_code=204)
def delete_term(term_id: str, p: Principal = Depends(write)):
    t = store.get_term(term_id)
    if t is None or not store.delete_term(term_id):
        raise HTTPException(status_code=404, detail="Term not found")
    audit(p, "graph.term.delete", "glossary_term", term_id, t["name"], {"links": t["asset_count"]})


def _linkable(g: Graph, asset_id: str) -> str:
    """The asset id to store for `asset_id`, creating the column node of a column that has none yet (a term may be linked to any column of a table you can see)."""
    if asset_id in g.nodes:
        if g.nodes[asset_id]["kind"] not in glossary.LINKABLE:
            raise HTTPException(status_code=400, detail=f"{g.nodes[asset_id]['name']} cannot be linked to a term")
        return asset_id
    virtual = g.virtual_column(asset_id)
    if virtual is None:
        raise HTTPException(status_code=404, detail=f"{asset_id} is not in the knowledge graph, or you may not see it")
    t = g.nodes[virtual[0]]
    cid = column_id(t["fqn"], virtual[1])
    comment = next((c.get("comment", "") for c in t["props"]["columns"] if c["name"] == virtual[1]), "")
    ctype = next(c["type"] for c in t["props"]["columns"] if c["name"] == virtual[1])
    store.put_nodes([node(cid, "column", virtual[1], "warehouse", fqn=f"{t['fqn']}.{virtual[1]}", owner=t["owner"], description=comment, href=t["href"],
                          props={"table": t["id"], "type": ctype})], [edge(t["id"], cid, "has_column", "warehouse")])
    return cid


@router.put("/glossary/{term_id}/links")
def link_assets(term_id: str, body: LinkBody, p: Principal = Depends(write)):
    g = _graph(p)
    ids = [_linkable(g, a) for a in body.asset_ids]
    added = _glossary_errors(lambda: store.link_term(term_id, ids, p["username"]))
    t = store.get_term(term_id)
    audit(p, "graph.term.link", "glossary_term", term_id, t["name"] if t else None, {"assets": ids})
    return {"linked": added}


@router.delete("/glossary/{term_id}/links", status_code=204)
def unlink_asset(term_id: str, asset_id: str, p: Principal = Depends(write)):
    t = store.get_term(term_id)
    if t is None or asset_id not in _graph(p).nodes or not store.unlink_term(term_id, asset_id):  # a link to an asset the caller cannot see "does not exist" too
        raise HTTPException(status_code=404, detail="That link does not exist")
    audit(p, "graph.term.unlink", "glossary_term", term_id, t["name"], {"asset": asset_id})


@router.get("/glossary/{term_id}/suggestions", **bounded("glossary.suggestions cuts to SUGGEST_LIMIT (12)"))
def term_suggestions(term_id: str, p: Principal = Depends(read)):
    t = store.get_term(term_id)
    if t is None:
        raise HTTPException(status_code=404, detail="Term not found")
    return {"items": glossary.suggestions(_graph(p).view, t)}


@router.post("/glossary/{term_id}/dismiss", status_code=204)
def dismiss_suggestion(term_id: str, body: DismissBody, p: Principal = Depends(write)):
    if store.get_term(term_id) is None:
        raise HTTPException(status_code=404, detail="Term not found")
    if body.asset_id not in _graph(p).nodes:
        raise HTTPException(status_code=404, detail=f"{body.asset_id} is not in the knowledge graph, or you may not see it")
    store.dismiss_suggestion(term_id, body.asset_id)


build.start_scheduler()
