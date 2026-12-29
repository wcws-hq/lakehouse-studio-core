// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "@/app/lib";
import { errorMessage } from "@/components/workspace/ui";
import type { GraphEdge, Impact, Landscape, Neighborhood, PathResult } from "./types";
import type { ExNode, Mode, ViewData } from "./viewTypes";

export type ExplorerQuery = {
  mode: Mode;
  node: string | null;
  to: string | null;
  column: string | null;
  change: string;
  direction: "both" | "up" | "down";
  depth: number;
  kinds: string[];
  domain: string;
  tag: string;
  certified: string;
};

const EMPTY: ViewData = { nodes: [], edges: [], paths: null, impact: null, truncated: false, total: null };

function merge(nodes: ExNode[], more: ExNode[]): ExNode[] {
  const seen = new Set(nodes.map((n) => n.id));
  return [...nodes, ...more.filter((n) => !seen.has(n.id))];
}

/** Loads what the explorer shows for the chosen mode (landscape, neighborhood, path or impact) and lets a node pull in its own neighborhood on demand. */
export function useExplorerData(q: ExplorerQuery | null, version: number) {
  const key = JSON.stringify([q, version]);
  const [loaded, setLoaded] = useState<{ key: string; data: ViewData; error: string | null } | null>(null);
  const [extra, setExtra] = useState<{ key: string; nodes: ExNode[]; edges: GraphEdge[]; expanded: string[] } | null>(null);

  useEffect(() => {
    if (!q) return; // the graph's metadata has not loaded (or was refused): nothing to ask for yet
    let live = true;
    const kinds = q.kinds.join(",");
    let req: Promise<ViewData>;
    if (q.mode === "path" && q.node && q.to) {
      req = api<PathResult>(`/api/graph/path?${new URLSearchParams({ source: q.node, target: q.to, k: "3" })}`).then((r) => ({
        ...EMPTY, paths: r, nodes: r.paths.flatMap((p) => p.nodes).reduce<ExNode[]>((acc, n) => merge(acc, [n]), []),
        edges: [...new Map(r.paths.flatMap((p) => p.edges).map((e) => [e.id, e])).values()],
      }));
    } else if (q.mode === "impact" && q.node) {
      const p = new URLSearchParams({ node: q.node, change: q.change, direction: q.direction === "up" ? "up" : "down" });
      if (q.column) p.set("column", q.column);
      req = api<Impact>(`/api/graph/impact?${p}`).then((r) => {
        const nodes = merge([r.target], r.affected.map((a) => a.node)).filter((n) => n.kind !== "column");
        const ids = new Set(nodes.map((n) => n.id));
        return { ...EMPTY, impact: r, nodes, edges: r.edges.filter((e) => ids.has(e.source) && ids.has(e.target)) };
      });
    } else if (q.node) {
      const p = new URLSearchParams({ node: q.node, depth: String(q.depth), direction: q.direction });
      if (kinds) p.set("kinds", kinds);
      req = api<Neighborhood>(`/api/graph/neighborhood?${p}`).then((r) => ({ ...EMPTY, nodes: r.nodes, edges: r.edges, truncated: r.truncated }));
    } else {
      const p = new URLSearchParams();
      if (kinds) p.set("kinds", kinds);
      if (q.domain) p.set("domain", q.domain);
      if (q.tag) p.set("tag", q.tag);
      if (q.certified) p.set("certified", q.certified === "yes" ? "true" : "false");
      req = api<Landscape>(`/api/graph/landscape?${p}`).then((r) => ({ ...EMPTY, nodes: r.nodes, edges: r.edges, truncated: r.truncated, total: r.total }));
    }
    req.then((data) => { if (live) setLoaded({ key, data, error: null }); })
      .catch((e) => { if (live) setLoaded({ key, data: EMPTY, error: errorMessage(e) }); });
    return () => { live = false; };
  }, [key, q]);

  const expand = useCallback((id: string) => {
    if (!q) return;
    const p = new URLSearchParams({ node: id, depth: "1", direction: "both" });
    if (q.kinds.length) p.set("kinds", q.kinds.join(","));
    api<Neighborhood>(`/api/graph/neighborhood?${p}`, { quiet: true }).then((r) => {
      setExtra((cur) => {
        const base = cur?.key === key ? cur : { key, nodes: [], edges: [], expanded: [] };
        const have = new Set(base.edges.map((e) => e.id));
        return { key, nodes: merge(base.nodes, r.nodes), edges: [...base.edges, ...r.edges.filter((e) => !have.has(e.id))], expanded: [...base.expanded, id] };
      });
    }).catch((e) => setLoaded((cur) => (cur ? { ...cur, error: errorMessage(e) } : cur)));
  }, [q, key]);

  const current = loaded?.key === key ? loaded : null;
  const data = useMemo<ViewData | null>(() => {
    if (!current) return null;
    if (extra?.key !== key) return current.data;
    const edgeIds = new Set(current.data.edges.map((e) => e.id));
    const done = new Set(extra.expanded);
    // A node that was expanded shows everything it has, so its "more" badge goes away.
    return {
      ...current.data, nodes: merge(current.data.nodes, extra.nodes).map((n) => (done.has(n.id) ? { ...n, more: 0 } : n)),
      edges: [...current.data.edges, ...extra.edges.filter((e) => !edgeIds.has(e.id))],
    };
  }, [current, extra, key]);

  return { data, loading: current === null, error: current?.error ?? null, expand };
}
