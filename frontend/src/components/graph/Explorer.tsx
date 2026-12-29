// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Network } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "@/app/lib";
import { EmptyState, Spinner, toast } from "@/components/shell";
import { errorMessage } from "@/components/workspace/ui";
import ExplorerToolbar, { type Filters } from "./ExplorerToolbar";
import GraphCanvas from "./GraphCanvas";
import Legend from "./Legend";
import { ImpactPanel, PathPanel } from "./ModePanels";
import SidePanel from "./SidePanel";
import { exportJson, exportPng } from "./exportGraph";
import { layoutGraph, type LayoutKind } from "./layout";
import type { Facets, GraphNode, NodeDetail, SearchResult } from "./types";
import { useExplorerData, type ExplorerQuery } from "./useExplorerData";
import { useGraphVersion, useMeta } from "./useGraph";
import type { ExNode, Mode, Overlay } from "./viewTypes";

const MODES: Mode[] = ["explore", "path", "impact"];
const LAYOUTS: LayoutKind[] = ["flow", "force", "clusters"];
const NO_FILTERS: Filters = { kinds: [], domain: "", tag: "", certified: "" };
const NO_OVERLAY: Overlay = { nodes: null, edges: null, severity: null, target: null };

/** The /graph explorer: landscape of the workspace, or the neighborhood, path or blast radius of one asset, on an interactive canvas with a details panel. */
export default function Explorer({ built }: { built: boolean }) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const { meta, error: metaError } = useMeta();
  const version = useGraphVersion();

  const node = params.get("node");
  const mode: Mode = MODES.find((m) => m === params.get("mode")) ?? "explore";
  const to = params.get("to");
  const column = params.get("column");
  const change = params.get("change") ?? "drop";
  const direction = (["both", "up", "down"].includes(params.get("dir") ?? "") ? params.get("dir") : "both") as "both" | "up" | "down";
  const depth = Math.min(4, Math.max(1, Number(params.get("depth")) || 2));
  const layout: LayoutKind = LAYOUTS.find((l) => l === params.get("layout")) ?? (node ? "flow" : "clusters");

  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [selected, setSelected] = useState<string | null>(null);
  const [hiddenEdges, setHiddenEdges] = useState<Set<string>>(new Set());
  const [pathIndex, setPathIndex] = useState(0);
  const [facets, setFacets] = useState<Facets | null>(null);
  const [focusDetail, setFocusDetail] = useState<{ id: string; detail: NodeDetail } | null>(null);

  const go = useCallback((patch: Record<string, string | null>) => {
    const q = new URLSearchParams(params.toString());
    for (const [k, v] of Object.entries(patch)) { if (v === null || v === "") q.delete(k); else q.set(k, v); }
    router.replace(q.size ? `${pathname}?${q}` : pathname);
  }, [params, pathname, router]);

  const kindsChosen = filters.kinds.length > 0;
  const query = useMemo<ExplorerQuery | null>(() => meta && ({
    mode, node, to, column, change, direction, depth, kinds: kindsChosen ? filters.kinds : meta.default_kinds, domain: filters.domain, tag: filters.tag, certified: filters.certified,
  }), [meta, mode, node, to, column, change, direction, depth, kindsChosen, filters]);
  const { data, loading, error, expand } = useExplorerData(query, version);

  useEffect(() => {
    let live = true;
    api<SearchResult>("/api/graph/search?limit=1", { quiet: true }).then((r) => { if (live) setFacets(r.facets); }).catch(() => undefined);
    return () => { live = false; };
  }, [version]);

  const focusId = data?.impact?.target.id ?? data?.nodes.find((n) => n.distance === 0)?.id ?? (mode === "path" ? data?.paths?.paths[0]?.nodes[0]?.id : null) ?? node;
  useEffect(() => {
    if (mode !== "impact" || !node) return;
    let live = true;
    api<NodeDetail>(`/api/graph/node?id=${encodeURIComponent(node)}`, { quiet: true }).then((d) => { if (live) setFocusDetail({ id: node, detail: d }); }).catch(() => undefined);
    return () => { live = false; };
  }, [mode, node, version]);
  const columns = mode === "impact" && focusDetail?.id === node ? ((focusDetail.detail.node.props.columns as { name: string }[] | undefined) ?? []).map((c) => c.name) : [];

  const dependence = useMemo(() => new Set(meta?.edge_kinds.filter((k) => k.dependence).map((k) => k.value)), [meta]);
  const nodes = useMemo(() => data?.nodes ?? [], [data]);
  const edges = useMemo(() => (data?.edges ?? []).filter((e) => !hiddenEdges.has(e.kind)), [data, hiddenEdges]);

  const laid = useMemo(() => {
    const label = (key: string) => {
      const members = nodes.filter((n) => (key.startsWith("c") ? `c${n.community}` === key : `k${n.kind}` === key));
      if (!key.startsWith("c")) return members[0]?.kind_label ?? key;
      const degree = new Map<string, number>();
      for (const e of edges) { degree.set(e.source, (degree.get(e.source) ?? 0) + 1); degree.set(e.target, (degree.get(e.target) ?? 0) + 1); }
      const hub = [...members].sort((a, b) => (degree.get(b.id) ?? 0) - (degree.get(a.id) ?? 0))[0];
      return hub ? `${hub.name}${members.length > 1 ? ` and ${members.length - 1} related` : ""}` : key;
    };
    return layoutGraph(nodes, edges, layout, label);
  }, [nodes, edges, layout]);

  const overlay = useMemo<Overlay>(() => {
    if (!data) return NO_OVERLAY;
    if (data.impact) return { nodes: null, edges: new Set(data.edges.map((e) => e.id)), severity: new Map(data.impact.affected.map((a) => [a.node.id, a.severity])), target: data.impact.target.id };
    const path = data.paths?.paths[pathIndex];
    if (path) return { nodes: new Set(path.nodes.map((n) => n.id)), edges: new Set(path.edges.map((e) => e.id)), severity: null, target: null };
    if (selected) {
      const near = new Set<string>([selected]);
      const lit = new Set<string>();
      for (const e of edges) if (e.source === selected || e.target === selected) { near.add(e.source); near.add(e.target); lit.add(e.id); }
      return { nodes: near, edges: lit, severity: null, target: selected };
    }
    return NO_OVERLAY;
  }, [data, pathIndex, selected, edges]);

  const pick = (n: GraphNode | null) => { setSelected(null); setPathIndex(0); go({ node: n?.id ?? null, to: null, column: null }); };
  const open = useCallback((n: ExNode) => { if (n.href) router.push(n.href); }, [router]);
  const onFilters = (patch: Partial<Filters> | "reset") => setFilters((f) => (patch === "reset" ? NO_FILTERS : { ...f, ...patch }));
  const toggleEdge = (kind: string) => setHiddenEdges((h) => { const next = new Set(h); if (next.has(kind)) next.delete(kind); else next.add(kind); return next; });
  const exploreFrom = (id: string) => { setSelected(null); go({ node: id, mode: null, to: null, column: null }); };

  async function exportAs(type: "png" | "json") {
    try {
      if (type === "json") exportJson(nodes, edges, "knowledge-graph");
      else await exportPng(nodes, edges, laid.pos, laid.boxes, dependence, "knowledge-graph");
    } catch (e) { toast.error(errorMessage(e)); }
  }

  if (!meta) {
    return metaError
      ? <div className="p-6"><EmptyState icon={<Network />} title="The knowledge graph could not be loaded" description={metaError} /></div>
      : <div className="flex items-center gap-2 p-6 text-[var(--muted)]"><Spinner />Loading</div>;
  }

  const focusName = focusId ? (nodes.find((n) => n.id === focusId)?.name ?? data?.impact?.target.name ?? null) : null;
  const toName = to ? (data?.paths?.paths[0]?.nodes.at(-1)?.name ?? to) : null;
  const panel = selected
    ? <SidePanel nodeId={selected} onClose={() => setSelected(null)} onExplore={exploreFrom} onImpact={(id, c) => { setSelected(null); go({ node: id, mode: "impact", column: c ?? null, to: null }); }}
        onPathFrom={(id) => { setSelected(null); go({ node: id, mode: "path", to: null, column: null }); }} />
    : mode === "impact" ? <ImpactPanel impact={data?.impact ?? null} loading={loading && !!node} onSelect={setSelected} onClose={() => go({ mode: null })} />
    : mode === "path" ? <PathPanel paths={data?.paths ?? null} loading={loading && !!node && !!to} index={pathIndex} onIndex={setPathIndex} onSelect={setSelected} onClose={() => go({ mode: null, to: null })} />
    : null;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <ExplorerToolbar meta={meta} facets={facets} mode={mode} onMode={(m) => { setSelected(null); go({ mode: m === "explore" ? null : m, to: null, column: null }); }}
        focusName={focusName} toName={toName} onFocus={pick} onTo={(n) => { setPathIndex(0); go({ to: n.id }); }} filters={filters} kindsChosen={kindsChosen} onFilters={onFilters}
        depth={depth} onDepth={(d) => go({ depth: String(d) })} direction={direction} onDirection={(d) => go({ dir: d === "both" ? null : d })} layout={layout} onLayout={(l) => go({ layout: l })}
        columns={columns} column={column} onColumn={(c) => go({ column: c })} change={change} onChange={(c) => go({ change: c })} onExport={(t) => void exportAs(t)} canExport={nodes.length > 0} />
      <div className="relative flex min-h-0 flex-1">
        <div className="relative min-w-0 flex-1">
          {error && <div role="alert" className="m-4 rounded border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2">{error}</div>}
          {!error && loading && <div className="flex items-center gap-2 p-6 text-[var(--muted)]"><Spinner />Loading the graph</div>}
          {!error && !loading && nodes.length === 0 && (
            <div className="p-6"><EmptyState icon={<Network />} title={built ? "Nothing to show here" : "The knowledge graph has not been built yet"}
              description={built ? "No assets match this selection, or you may not see them. Reset the filters or pick another asset." : "Press Refresh at the top of the page to read your tables, queries, dashboards, jobs and models into the graph."} /></div>
          )}
          {!error && !loading && nodes.length > 0 && (
            <>
              <GraphCanvas nodes={nodes} edges={edges} pos={laid.pos} boxes={laid.boxes} selected={selected} focus={focusId ?? null} overlay={overlay} dependence={dependence}
                fitKey={`${mode}|${node}|${to}|${column}|${layout}|${version}|${nodes.length}|${filters.domain}|${filters.tag}|${filters.certified}|${filters.kinds.join(",")}`}
                onSelect={setSelected} onOpen={open} onExpand={expand} />
              <Legend meta={meta} nodes={nodes} edges={data?.edges ?? []} hidden={hiddenEdges} onToggle={toggleEdge} />
              {(data?.truncated || (data?.total ?? 0) > nodes.length) && (
                <div className="pointer-events-none absolute right-3 top-3 z-10 rounded border border-[var(--divider)] bg-[var(--panel)] px-3 py-1.5 text-[12px] text-[var(--muted)]">
                  {data?.total ? `Showing the ${nodes.length} most important of ${data.total} assets. Filter, or pick an asset to see its neighborhood.` : "Showing the nearest assets only. Use the plus badges to expand."}
                </div>
              )}
            </>
          )}
        </div>
        {panel}
      </div>
    </div>
  );
}
