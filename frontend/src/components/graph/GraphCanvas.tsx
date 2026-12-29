// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Background, BackgroundVariant, Controls, MarkerType, MiniMap, ReactFlow, type Edge } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import "./graph.css";
import { useMemo } from "react";
import { hueColor } from "@/components/shell";
import { nodeTypes, type AssetFlowNode, type ClusterFlowNode } from "./AssetNode";
import { cssColor } from "./cssColor";
import { edgeColor } from "./edgeStyle";
import { KIND_STYLE } from "./kinds";
import { NODE_H, NODE_W, type ClusterBox, type Pos } from "./layout";
import type { GraphEdge } from "./types";
import type { ExNode, Overlay } from "./viewTypes";

type Props = {
  nodes: ExNode[];
  edges: GraphEdge[];
  pos: Map<string, Pos>;
  boxes: ClusterBox[];
  selected: string | null;
  focus: string | null;
  overlay: Overlay;
  dependence: Set<string>;
  fitKey: string;
  onSelect: (id: string | null) => void;
  onOpen: (node: ExNode) => void;
  onExpand: (id: string) => void;
};

/** The interactive canvas: pan and zoom, minimap, click to select, double click to open the asset, plus-badge to expand a node's relations. */
export default function GraphCanvas({ nodes, edges, pos, boxes, selected, focus, overlay, dependence, fitKey, onSelect, onOpen, onExpand }: Props) {
  const flowNodes = useMemo(() => {
    const clusters: ClusterFlowNode[] = boxes.map((b) => ({
      id: `cluster:${b.key}`, type: "cluster", position: { x: b.x, y: b.y }, data: { label: b.label }, width: b.w, height: b.h, style: { width: b.w, height: b.h }, zIndex: -1,
      selectable: false, draggable: false, focusable: false,
    }));
    const assets: AssetFlowNode[] = nodes.flatMap((n) => {
      const p = pos.get(n.id);
      if (!p) return [];
      const dim = overlay.nodes !== null && !overlay.nodes.has(n.id);
      return [{ id: n.id, type: "asset" as const, position: p, width: NODE_W, height: NODE_H, draggable: false, data: { n, selected: n.id === selected, dim, focus: n.id === focus, severity: overlay.severity?.get(n.id) ?? null, onExpand } }];
    });
    return [...clusters, ...assets];
  }, [nodes, pos, boxes, selected, focus, overlay, onExpand]);

  const flowEdges = useMemo<Edge[]>(() => edges.map((e) => {
    const lit = overlay.edges === null ? false : overlay.edges.has(e.id);
    const dim = overlay.edges !== null && !lit;
    const color = lit ? "var(--accent)" : edgeColor(e.kind);
    const solid = dependence.has(e.kind);
    return {
      id: e.id, source: e.source, target: e.target, label: lit ? e.label : undefined, selectable: false, focusable: false,
      markerEnd: solid ? { type: MarkerType.ArrowClosed, color: lit ? "var(--accent)" : "var(--muted)", width: 14, height: 14 } : undefined,
      style: { stroke: color, strokeWidth: lit ? 2.2 : 1.3, opacity: dim ? 0.15 : solid ? 0.85 : 0.6, strokeDasharray: solid ? undefined : "5 4" },
      labelStyle: { fill: "var(--text)", fontSize: 11 }, labelBgStyle: { fill: "var(--panel)" },
    };
  }), [edges, overlay.edges, dependence]);

  const theme = typeof document === "undefined" ? "" : document.documentElement.dataset.theme;
  // eslint-disable-next-line react-hooks/exhaustive-deps -- the minimap cannot take var(), so the colors are resolved again when the theme changes
  const palette = useMemo(() => Object.fromEntries(Object.entries(KIND_STYLE).map(([kind, st]) => [kind, cssColor(hueColor(st.hue))])), [theme]);
  const minimapColor = (n: { data?: unknown }) => palette[(n.data as { n?: ExNode } | undefined)?.n?.kind ?? ""] ?? "transparent";

  return (
    <div className="lk-graph h-full w-full" onKeyDown={(e) => {
      // React Flow only selects on Enter or Space when its own selection is on, which this canvas keeps off: do it here so a keyboard user can open the side panel.
      const el = (e.target as HTMLElement).closest<HTMLElement>(".react-flow__node-asset");
      if (!el || e.target !== el) return;
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onSelect(el.dataset.id ?? null); }
      else if (e.key === "Escape") onSelect(null);
    }}>
      <ReactFlow key={fitKey} nodes={flowNodes} edges={flowEdges} nodeTypes={nodeTypes} colorMode={theme === "light" ? "light" : "dark"} fitView fitViewOptions={{ padding: 0.15, maxZoom: 1 }} minZoom={0.08} maxZoom={1.6}
        nodesDraggable={false} nodesConnectable={false} elementsSelectable={false} proOptions={{ hideAttribution: true }}
        onNodeClick={(_, n) => { if (n.type === "asset") onSelect(n.id); }}
        onNodeDoubleClick={(_, n) => { const hit = nodes.find((x) => x.id === n.id); if (hit && n.type === "asset") onOpen(hit); }}
        onPaneClick={() => onSelect(null)}>
        <Background variant={BackgroundVariant.Dots} gap={18} size={1.2} color="var(--line)" />
        <Controls showInteractive={false} />
        <MiniMap className="max-sm:hidden" pannable zoomable ariaLabel="Overview of the graph" nodeColor={minimapColor} nodeStrokeColor={minimapColor} nodeStrokeWidth={6} nodeBorderRadius={2} style={{ width: 190, height: 120 }} />
      </ReactFlow>
    </div>
  );
}
