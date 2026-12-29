# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Discover metadata as graph structure: domains, tags, certifications and usage counts.

Reads the Discover asset index (the same one the Discover page searches, refreshed first) so the graph and Discover agree on tags, domains and
certification by construction.
"""
from typing import Any
from urllib.parse import quote

from app.kg.collect import edge, node
from app.kg.kinds import table_id
from app.stores import discover as discover_store

ASSET_TYPES = ("table", "view", "column", "dbt_model", "notebook", "query", "dashboard", "vyx", "job")


def discover(known: dict[str, dict[str, Any]], users: set[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(domain and tag nodes, in_domain / tagged_with / certified edges). Properties (certified, domain, tags, popularity) are written onto `known` in place."""
    from app.routers import discover as discover_router
    discover_router.reindex()
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    domains = {d["id"]: d for d in discover_store.list_domains()}
    for d in domains.values():
        nodes.append(node(f"domain:{d['id']}", "domain", d["name"], "discover", description=d.get("description") or "", href="/discover?q=" + quote(f'domain:"{d["name"]}"'),
                          props={"color": d.get("color"), "icon": d.get("icon")}))
    tag_counts: dict[str, int] = {}
    for a in discover_store.list_assets(ASSET_TYPES):
        nid = table_id(a["fqn"]) if a["type"] in ("table", "view") else a["asset_id"]
        target = known.get(nid)
        if target is None:
            continue
        target["props"].update({"popularity": a["popularity"], "trending": a["trending"], "certified": bool(a["certification"]),
                                "domain": a["domain"]["name"] if a["domain"] else None, "tags": a["tags"]})
        if a["domain"] and a["domain"]["id"] in domains:
            edges.append(edge(nid, f"domain:{a['domain']['id']}", "in_domain", "discover"))
        cert = a["certification"]
        if cert:
            target["props"]["certified_by"] = cert["by"]
            if cert["by"] in users:
                edges.append(edge(nid, f"user:{cert['by']}", "certified", "discover", last=cert["at"], props={"note": cert["note"]}))
        for tag in a["tags"]:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
            edges.append(edge(nid, f"tag:{tag}", "tagged_with", "discover"))
    nodes += [node(f"tag:{t}", "tag", t, "discover", props={"count": n}) for t, n in sorted(tag_counts.items())]
    return nodes, edges
