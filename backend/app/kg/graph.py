# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Graph algorithms over one person's view of the knowledge graph (NetworkX).

`Graph(view)` builds two projections lazily: a directed *flow* graph that holds only dependence edges, oriented from what is depended on to what depends
on it (so descendants of a table are what breaks when it changes), and an undirected graph with every edge, costed so that structural links are preferred
over loose associations when searching for a path. Results are plain dicts: nodes as `node_out`, edges as `edge_out` (source/target in flow order).
"""
import difflib
import re
import time
from functools import cached_property
from typing import Any, Iterable

import networkx as nx

from app.kg.access import View, flow
from app.kg.kinds import EDGES, KINDS, META_KINDS, PATH_COST, column_id, split_column_id, table_id

MAX_NODES = 400
STALE_DAYS = 90
DAY_MS = 86_400_000
# Kinds a person would call "an asset"; users, labels and columns are context, not assets (orphan, importance and community results skip them).
CONTEXT_KINDS = set(META_KINDS) | {"dbt_test", "model_version", "dataset"}
HUB_KINDS = {"user", "group", "tag", "domain"}
HIDDEN_PROPS = {"acl", "sql"}


def node_out(n: dict[str, Any], detail: bool = False) -> dict[str, Any]:
    props = {k: v for k, v in n["props"].items() if k not in HIDDEN_PROPS and (detail or k != "columns")}
    return {"id": n["id"], "kind": n["kind"], "kind_label": KINDS.get(n["kind"], n["kind"]), "name": n["name"], "fqn": n["fqn"], "owner": n["owner"],
            "description": n["description"], "href": n["href"], "updated_at": n["updated_at"], "props": props}


def edge_out(e: dict[str, Any]) -> dict[str, Any]:
    src, tgt = flow(e)
    return {"id": f"{e['source']}|{e['kind']}|{e['target']}", "source": src, "target": tgt, "kind": e["kind"], "label": EDGES[e["kind"]]["label"],
            "subject": e["source"], "object": e["target"], "weight": e["weight"], "last_activity": e["last_activity"], "props": e["props"]}


class Graph:
    def __init__(self, view: View) -> None:
        self.view = view
        self.nodes = view.nodes
        self.edges = view.edges

    # ------------------------------------------------------------ projections

    @cached_property
    def flow(self) -> nx.DiGraph:
        g = nx.DiGraph()
        g.add_nodes_from(self.nodes)
        for e in self.edges:
            if EDGES[e["kind"]]["depends"] is None:
                continue
            a, b = flow(e)
            if g.has_edge(a, b):
                g[a][b]["kinds"].add(e["kind"])
            else:
                g.add_edge(a, b, kinds={e["kind"]})
        return g

    @cached_property
    def undirected(self) -> nx.Graph:
        g = nx.Graph()
        g.add_nodes_from(self.nodes)
        for e in self.edges:
            cost = PATH_COST[e["kind"]]
            a, b = e["source"], e["target"]
            if g.has_edge(a, b):
                g[a][b]["kinds"].add(e["kind"])
                g[a][b]["cost"] = min(g[a][b]["cost"], cost)
            else:
                g.add_edge(a, b, kinds={e["kind"]}, cost=cost)
        return g

    @cached_property
    def structural(self) -> nx.Graph:
        """The undirected graph without people and labels: two assets are not "connected" because the same person owns both."""
        hubs = {i for i, n in self.nodes.items() if n["kind"] in HUB_KINDS}
        return self.undirected.subgraph(set(self.nodes) - hubs)

    @cached_property
    def by_pair(self) -> dict[frozenset[str], list[dict[str, Any]]]:
        out: dict[frozenset[str], list[dict[str, Any]]] = {}
        for e in self.edges:
            out.setdefault(frozenset((e["source"], e["target"])), []).append(e)
        return out

    def edges_between(self, a: str, b: str) -> list[dict[str, Any]]:
        return sorted(self.by_pair.get(frozenset((a, b)), []), key=lambda e: PATH_COST[e["kind"]])

    # ------------------------------------------------------------ lookup

    def resolve(self, ref: str) -> str | None:
        """A node id from an id, a table name (`catalog.schema.table`, `schema.table`, `table`), a column (`schema.table.column`) or an unambiguous name."""
        ref = (ref or "").strip()
        if ref in self.nodes:
            return ref
        for prefix in ("table:", "column:"):
            if f"{prefix}{ref}" in self.nodes:
                return f"{prefix}{ref}"
        low = ref.lower()
        hits = [i for i, n in self.nodes.items() if n["kind"] in ("table", "view") and (n["fqn"].lower() == low or n["fqn"].lower().endswith("." + low))]
        if len(hits) == 1:
            return hits[0]
        hits = [i for i, n in self.nodes.items() if n["name"].lower() == low or (n["fqn"] or "").lower() == low]
        return hits[0] if len(hits) == 1 else None

    def virtual_column(self, ref: str) -> tuple[str, str] | None:
        """(table node id, column) for a column that has no node of its own but exists in its table, from `column:<fqn>.<col>`."""
        parts = split_column_id(ref)
        if not parts:
            return None
        t = self.nodes.get(table_id(parts[0]))
        if t and any(c["name"] == parts[1] for c in t["props"].get("columns", [])):
            return t["id"], parts[1]
        return None

    # ------------------------------------------------------------ search and facets

    def search(self, q: str, kinds: set[str] | None, domain: str | None, tag: str | None, certified: bool | None, limit: int) -> list[dict[str, Any]]:
        needle = q.strip().lower()
        words = needle.split()
        scored: list[tuple[float, str]] = []
        for nid, n in self.nodes.items():
            if kinds and n["kind"] not in kinds:
                continue
            p = n["props"]
            if domain and p.get("domain") != domain:
                continue
            if tag and tag not in (p.get("tags") or []):
                continue
            if certified is not None and bool(p.get("certified")) != certified:
                continue
            name, fqn = n["name"].lower(), (n["fqn"] or "").lower()
            hay = f"{name} {fqn} {(n['description'] or '').lower()} {' '.join(p.get('synonyms') or []).lower()}"
            if words and not all(w in hay for w in words):
                continue
            score = 0.0
            if needle:
                score = 100 if name == needle else 60 if name.startswith(needle) else 40 if needle in name else 25 if needle in fqn else 5
            score += 3 * (len(self.flow[nid]) + len(self.flow.pred[nid])) ** 0.5 if nid in self.flow else 0
            score -= 20 if n["kind"] == "column" else 0
            scored.append((score, nid))
        scored.sort(key=lambda x: (-x[0], self.nodes[x[1]]["name"].lower(), x[1]))
        return [node_out(self.nodes[i]) for _, i in scored[:limit]]

    def facets(self) -> dict[str, Any]:
        kinds: dict[str, int] = {}
        domains: dict[str, int] = {}
        tags: dict[str, int] = {}
        certified = 0
        for n in self.nodes.values():
            kinds[n["kind"]] = kinds.get(n["kind"], 0) + 1
            p = n["props"]
            if p.get("domain"):
                domains[p["domain"]] = domains.get(p["domain"], 0) + 1
            for t in p.get("tags") or []:
                tags[t] = tags.get(t, 0) + 1
            certified += bool(p.get("certified"))
        edge_kinds: dict[str, int] = {}
        for e in self.edges:
            edge_kinds[e["kind"]] = edge_kinds.get(e["kind"], 0) + 1
        top = lambda d: [{"value": k, "count": v} for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))]  # noqa: E731
        return {"kinds": top(kinds), "domains": top(domains), "tags": top(tags)[:60], "certified": certified, "edge_kinds": top(edge_kinds),
                "nodes": len(self.nodes), "edges": len(self.edges)}

    # ------------------------------------------------------------ neighbourhood

    def neighborhood(self, center: str, depth: int, direction: str = "both", kinds: set[str] | None = None, edge_kinds: set[str] | None = None,
                     limit: int = MAX_NODES) -> dict[str, Any]:
        """Nodes within `depth` hops. `direction` up and down follow dependence only (what it depends on, what depends on it); both follows every edge."""
        def neighbours(nid: str) -> Iterable[str]:
            if direction == "both":
                return self.undirected[nid]
            return self.flow.pred[nid] if direction == "up" else self.flow.succ[nid]

        def passes(a: str, b: str) -> bool:
            if kinds and self.nodes[b]["kind"] not in kinds:
                return False
            return not edge_kinds or any(e["kind"] in edge_kinds for e in self.by_pair.get(frozenset((a, b)), []))

        dist = {center: 0}
        frontier = [center]
        truncated = False
        for d in range(1, depth + 1):
            nxt: list[str] = []
            for cur in frontier:
                for other in sorted(neighbours(cur), key=lambda i: (self.nodes[i]["kind"], self.nodes[i]["name"].lower())):
                    if other in dist or not passes(cur, other):
                        continue
                    if len(dist) >= limit:
                        truncated = True
                        break
                    dist[other] = d
                    nxt.append(other)
            frontier = nxt
        ids = set(dist)
        edges = [e for e in self.edges if e["source"] in ids and e["target"] in ids and (not edge_kinds or e["kind"] in edge_kinds)]
        more: dict[str, int] = {}
        for nid in ids:
            more[nid] = sum(1 for o in self.undirected[nid] if o not in ids and passes(nid, o))
        return {"center": center, "truncated": truncated, "nodes": [{**node_out(self.nodes[i]), "distance": dist[i], "more": more[i]} for i in sorted(ids, key=dist.get)],
                "edges": [edge_out(e) for e in edges]}

    # ------------------------------------------------------------ paths

    def _path_out(self, ids: list[str], mode: str) -> dict[str, Any]:
        edges = []
        for a, b in zip(ids, ids[1:]):
            es = self.edges_between(a, b)
            edges.append(edge_out(es[0]))
        return {"mode": mode, "length": len(ids) - 1, "nodes": [node_out(self.nodes[i]) for i in ids], "edges": edges}

    def paths(self, src: str, dst: str, k: int = 3) -> dict[str, Any]:
        """Up to `k` shortest paths. Data flow is tried first (src to dst, then dst to src); otherwise any relationship, preferring structural links."""
        out: list[dict[str, Any]] = []
        for a, b, label in ((src, dst, "flows from the first to the second"), (dst, src, "flows from the second to the first")):
            if nx.has_path(self.flow, a, b):
                for p in _take(nx.shortest_simple_paths(self.flow, a, b), k):
                    out.append(self._path_out(p, "lineage") | {"direction": label})
                break
        loose = self.undirected if HUB_KINDS & {self.nodes[src]["kind"], self.nodes[dst]["kind"]} else self.structural
        if not out and nx.has_path(loose, src, dst):
            for p in _take(nx.shortest_simple_paths(loose, src, dst, weight="cost"), k):
                out.append(self._path_out(p, "association"))
        return {"from": src, "to": dst, "paths": out}

    # ------------------------------------------------------------ impact

    def impact(self, node_id: str, direction: str = "down", change: str = "drop") -> dict[str, Any]:
        """Everything that depends on `node_id` (down) or that it depends on (up), with hop distance. A change to the node breaks its direct dependents."""
        g = self.flow if direction == "down" else self.flow.reverse(copy=False)
        dist = nx.single_source_shortest_path_length(g, node_id)
        affected = []
        for nid, d in sorted(dist.items(), key=lambda kv: (kv[1], self.nodes[kv[0]]["name"].lower(), kv[0])):
            if nid == node_id or self.nodes[nid]["kind"] == "column":
                continue
            affected.append({"node": node_out(self.nodes[nid]), "distance": d, "severity": "breaks" if d == 1 else "cascades",
                             "reason": f"{'depends on' if direction == 'down' else 'is depended on by'} {self.nodes[node_id]['name']} {'directly' if d == 1 else f'through {d - 1} other asset' + ('s' if d > 2 else '')}"})
        return self._impact_result(node_id, direction, change, affected, {node_id})

    def column_impact(self, table: str, column: str, change: str = "drop_column") -> dict[str, Any]:
        """What breaks when `column` of `table` is dropped or renamed: derived columns, readers that name it (or select *), dbt tests, and what depends on those."""
        t = self.nodes[table]
        col_id = column_id(t["fqn"], column)
        affected: dict[str, dict[str, Any]] = {}

        def add(nid: str, severity: str, reason: str, distance: int) -> None:
            if nid == table or nid not in self.nodes:
                return
            old = affected.get(nid)
            rank = {"breaks": 0, "may_break": 1, "unverified": 2}
            if old is None or rank[severity] < rank[old["severity"]] or (severity == old["severity"] and distance < old["distance"]):
                affected[nid] = {"node": node_out(self.nodes[nid]), "distance": distance, "severity": severity, "reason": reason}

        derived: dict[tuple[str, str], int] = {(t["fqn"], column): 0}
        if col_id in self.flow:
            for nid, d in nx.single_source_shortest_path_length(self.flow, col_id).items():
                n = self.nodes[nid]
                if n["kind"] == "column" and nid != col_id:
                    derived[(self.nodes[n["props"]["table"]]["fqn"], n["name"])] = d
                    add(nid, "breaks", f"derived from {t['fqn']}.{column}", d)
        tables: dict[str, set[str]] = {}  # table fqn -> affected column names, lower-cased
        names: dict[str, set[str]] = {}  # table fqn -> affected column names as written
        for (fqn, c), d in derived.items():
            tables.setdefault(fqn, set()).add(c.lower())
            names.setdefault(fqn, set()).add(c)
            if d:
                add(table_id(fqn), "breaks", f"holds column {c}, derived from {t['fqn']}.{column}", d)
        for fqn, cols in tables.items():
            tid = table_id(fqn)
            base = min(d for (f, _c), d in derived.items() if f == fqn)
            for e in self.edges:
                if e["kind"] == "reads" and e["target"] == tid:
                    named = cols & {c.lower() for c in e["props"].get("columns", [])}
                    if named:
                        sev, why = "breaks", f"reads {', '.join(sorted(named))} from {self.nodes[tid]['name']}"
                    elif e["props"].get("star"):
                        sev, why = "may_break", f"selects every column of {self.nodes[tid]['name']}"
                    else:
                        continue
                    add(e["source"], sev, why, base + 1)
                    for nid, d in nx.single_source_shortest_path_length(self.flow, e["source"]).items():
                        if nid != e["source"] and self.nodes[nid]["kind"] != "column":
                            add(nid, "may_break" if sev == "may_break" else "breaks", f"depends on {self.nodes[e['source']]['name']}, which {why}", base + 1 + d)
                elif e["kind"] == "tests" and e["target"] in {column_id(fqn, c) for c in names[fqn]}:
                    add(e["source"], "breaks", f"dbt test on {self.nodes[e['target']]['name']}", base + 1)
                elif e["kind"] == "tests" and e["target"] == tid and (self.nodes[e["source"]]["props"].get("column") or "").lower() in cols:
                    add(e["source"], "breaks", f"dbt test on column {self.nodes[e['source']]['props'].get('column')}", base + 1)
        # Tables derived from an affected table that column lineage did not connect: they may use the column through SQL sqlglot could not resolve.
        for fqn in tables:
            tid = table_id(fqn)
            if tid in self.flow:
                for succ in self.flow.succ[tid]:
                    if "derives_from" in self.flow[tid][succ]["kinds"] and self.nodes[succ]["kind"] in ("table", "view") and self.nodes[succ]["fqn"] not in tables:
                        add(succ, "unverified", f"derived from {self.nodes[tid]['name']}; column lineage does not show whether it uses {column}", 1)
        result = self._impact_result(table, "down", change, sorted(affected.values(), key=lambda a: ({"breaks": 0, "may_break": 1, "unverified": 2}[a["severity"]], a["distance"],
                                                                                                    a["node"]["name"].lower(), a["node"]["id"])), {table, *affected})
        result["column"] = column
        result["columns"] = sorted(f"{f}.{c}" for (f, c) in derived)
        return result

    def _impact_result(self, node_id: str, direction: str, change: str, affected: list[dict[str, Any]], ids: set[str]) -> dict[str, Any]:
        by_kind: dict[str, int] = {}
        for a in affected:
            by_kind[a["node"]["kind"]] = by_kind.get(a["node"]["kind"], 0) + 1
        severity: dict[str, int] = {}
        for a in affected:
            severity[a["severity"]] = severity.get(a["severity"], 0) + 1
        keep = ids | {a["node"]["id"] for a in affected}
        edges = [edge_out(e) for e in self.edges if e["source"] in keep and e["target"] in keep and EDGES[e["kind"]]["depends"] is not None]
        return {"target": node_out(self.nodes[node_id]), "direction": direction, "change": change, "affected": affected, "edges": edges,
                "summary": {"total": len(affected), "by_kind": by_kind, "by_severity": severity}}

    # ------------------------------------------------------------ ranking and structure

    def _asset_ids(self, kinds: set[str] | None = None) -> list[str]:
        """Assets for rankings: the kinds asked for, else everything but context kinds and dbt resources (the tables they build already stand for them)."""
        if kinds:
            return [i for i, n in self.nodes.items() if n["kind"] in kinds]
        return [i for i, n in self.nodes.items() if n["kind"] not in CONTEXT_KINDS and not n["kind"].startswith("dbt_")]

    def importance(self, limit: int = 20, kinds: set[str] | None = None) -> list[dict[str, Any]]:
        """Assets ranked by PageRank on the reversed flow graph: what many things, directly or not, depend on ranks high."""
        assets = self._asset_ids(kinds)
        if not assets:
            return []
        sub = self.flow.subgraph(assets).reverse(copy=True)
        pr = nx.pagerank(sub, alpha=0.85) if sub.number_of_edges() else {i: 0.0 for i in assets}
        top = max(pr.values()) or 1.0
        asset_set = set(assets)
        out = []
        for nid in sorted(assets, key=lambda i: (-pr[i], self.nodes[i]["name"].lower(), i)):
            n = self.nodes[nid]
            dependents = len(nx.descendants(self.flow, nid) & asset_set)
            out.append({"node": node_out(n), "score": round(100 * pr[nid] / top, 1), "dependents": dependents,
                        "readers": sum(1 for _ in self.flow.succ[nid]), "popularity": n["props"].get("popularity", 0), "certified": bool(n["props"].get("certified"))})
            if len(out) >= limit:
                break
        return out

    def communities(self) -> dict[str, Any]:
        """Clusters of assets that are wired together (lineage, reads, joins), by greedy modularity. Singletons are left out."""
        g = nx.Graph()
        assets = set(self._asset_ids())
        for e in self.edges:
            if e["source"] in assets and e["target"] in assets and (EDGES[e["kind"]]["depends"] is not None or e["kind"] == "joins_with"):
                w = e["weight"] if e["kind"] == "joins_with" else 1.0
                g.add_edge(e["source"], e["target"], weight=g[e["source"]][e["target"]]["weight"] + w if g.has_edge(e["source"], e["target"]) else w)
        if g.number_of_edges() == 0:
            return {"count": 0, "communities": [], "membership": {}}
        parts = [p for p in nx.community.greedy_modularity_communities(g, weight="weight") if len(p) > 1]
        degree = dict(g.degree())
        out, membership = [], {}
        for i, p in enumerate(sorted(parts, key=len, reverse=True)):
            members = sorted(p, key=lambda m: (-degree[m], self.nodes[m]["name"].lower()))
            schemas: dict[str, int] = {}
            for m in members:
                s = self.nodes[m]["props"].get("schema") or self.nodes[m]["props"].get("domain")
                if s:
                    schemas[s] = schemas.get(s, 0) + 1
            hub = self.nodes[members[0]]["name"]
            label = f"{hub} and {len(members) - 1} related" if len(members) > 1 else hub
            out.append({"id": i, "size": len(members), "label": label, "hub": members[0], "schema": max(schemas, key=schemas.get) if schemas else None,
                        "members": [node_out(self.nodes[m]) for m in members[:12]]})
            membership.update({m: i for m in members})
        return {"count": len(out), "communities": out, "membership": membership}

    def orphans(self, limit: int = 100) -> list[dict[str, Any]]:
        """Assets nothing depends on and that depend on nothing: no lineage, no readers, no consumers."""
        out = []
        for nid in self._asset_ids():
            n = self.nodes[nid]
            if n["kind"] in ("agent",) or self.flow.degree(nid):
                continue
            out.append({"node": node_out(n), "reason": "Not connected to any lineage, reader or consumer"})
        return sorted(out, key=lambda o: (o["node"]["kind"], o["node"]["name"].lower()))[:limit]

    def stale(self, days: int = STALE_DAYS, limit: int = 100) -> list[dict[str, Any]]:
        """Data assets last changed more than `days` ago that nobody has used in that time (no recent read edge, no recorded use)."""
        cutoff = time.time() * 1000 - days * DAY_MS
        out = []
        for nid in self._asset_ids():
            n = self.nodes[nid]
            if n["kind"] not in ("table", "view", "dbt_model", "dbt_seed", "notebook", "query", "dashboard"):
                continue
            if n["updated_at"] is None or n["updated_at"] >= cutoff:
                continue
            recent = [e for e in self.edges if e["target"] == nid and e["kind"] in ("reads", "writes", "uses") and (e["last_activity"] or 0) >= cutoff]
            if recent or n["props"].get("popularity"):
                continue
            out.append({"node": node_out(n), "reason": f"Last changed {int((time.time() * 1000 - n['updated_at']) // DAY_MS)} days ago and not used since"})
        return sorted(out, key=lambda o: o["node"]["updated_at"] or 0)[:limit]

    def duplicates(self, limit: int = 50) -> list[dict[str, Any]]:
        """Pairs of tables that look like copies: `similar_to` neighbours whose column lists overlap heavily or whose words match closely."""
        out = []
        for e in self.edges:
            if e["kind"] != "similar_to":
                continue
            a, b = self.nodes[e["source"]], self.nodes[e["target"]]
            ca = {c["name"].lower() for c in a["props"].get("columns", [])}
            cb = {c["name"].lower() for c in b["props"].get("columns", [])}
            overlap = len(ca & cb) / len(ca | cb) if ca and cb else 0.0
            name_ratio = difflib.SequenceMatcher(None, re.sub(r"^(raw|stg|dim|fct)_", "", a["name"].lower()), re.sub(r"^(raw|stg|dim|fct)_", "", b["name"].lower())).ratio()
            if overlap < 0.5 or not ((overlap >= 0.8 and len(ca & cb) >= 3) or e["props"].get("score", 0) >= 0.85 or name_ratio >= 0.9):
                continue
            related = nx.has_path(self.flow, a["id"], b["id"]) or nx.has_path(self.flow, b["id"], a["id"])
            out.append({"a": node_out(a), "b": node_out(b), "column_overlap": round(overlap, 2), "name_similarity": round(name_ratio, 2), "score": e["props"].get("score"),
                        "method": e["props"].get("method"), "lineage_related": related, "shared_columns": sorted(ca & cb)[:10],
                        "reason": ("Same columns" if overlap >= 0.95 else "Nearly the same columns" if overlap >= 0.8 else "Many shared columns") + (", one is derived from the other" if related else ", not connected by lineage")})
        return sorted(out, key=lambda d: (-d["column_overlap"], -d["name_similarity"]))[:limit]

    def related(self, node_id: str, limit: int = 8) -> dict[str, list[dict[str, Any]]]:
        """Compact neighbours for a catalog or Discover page: assets that use it, assets it is built from, joined and similar tables, linked terms."""
        def pick(ids: Iterable[str]) -> list[dict[str, Any]]:
            ordered = sorted(set(ids), key=lambda i: (-(self.nodes[i]["props"].get("popularity") or 0), self.nodes[i]["name"].lower()))
            return [node_out(self.nodes[i]) for i in ordered[:limit]]

        used_by = [e for e in self.edges if e["target"] == node_id and e["kind"] in ("reads", "uses", "trained_on", "indexes", "tests")]
        sources = [e["target"] for e in self.edges if e["source"] == node_id and e["kind"] == "derives_from"]
        derived = [e["source"] for e in self.edges if e["target"] == node_id and e["kind"] == "derives_from"]
        joined, similar = [], []
        for e in self.edges:
            other = e["target"] if e["source"] == node_id else e["source"] if e["target"] == node_id else None
            if other and e["kind"] == "joins_with":
                joined.append((e["weight"], other))
            elif other and e["kind"] == "similar_to":
                similar.append((e["weight"], other))
        terms = [e["target"] for e in self.edges if e["source"] == node_id and e["kind"] == "documented_by"]
        return {"used_by": pick(e["source"] for e in used_by if self.nodes[e["source"]]["kind"] not in ("user", "dbt_test")), "built_from": pick(sources), "feeds": pick(derived),
                "joined_with": [node_out(self.nodes[i]) | {"joins": int(w)} for w, i in sorted(joined, reverse=True)[:limit]],
                "similar": [node_out(self.nodes[i]) | {"score": w} for w, i in sorted(similar, reverse=True)[:limit]], "terms": pick(terms),
                "readers": [node_out(self.nodes[e["source"]]) | {"count": int(e["weight"])} for e in sorted((e for e in used_by if self.nodes[e["source"]]["kind"] == "user"),
                                                                                                           key=lambda e: -e["weight"])[:limit]]}


def _take(it: Iterable[list[str]], k: int) -> list[list[str]]:
    out = []
    for p in it:
        out.append(p)
        if len(out) >= k:
            break
    return out
