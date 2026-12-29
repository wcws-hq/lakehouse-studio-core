// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo } from "react";
import {
  Background, BackgroundVariant, Handle, MarkerType, Position, ReactFlow, applyNodeChanges, useReactFlow,
  type Connection, type Edge, type EdgeChange, type Node, type NodeChange, type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { CircleAlert, CircleCheck } from "lucide-react";
import { IconTile } from "@/components/shell/IconTile";
import { Spinner } from "@/components/shell/Spinner";
import { DEF, NODE_DEFS, type Analysis, type Cfg, type Graph, type NodeType, type PEdge, type PNode } from "./types";

type PrepData = { type: NodeType; label: string; summary: string; error: string | null; cols: number | null; checking: boolean };
type PrepNode = Node<PrepData, "prep">;

/** What a palette item or a catalog table carries when it is dragged onto the canvas. */
export type NodeSeed = { type: NodeType; config?: Cfg; label?: string };
export const SEED_MIME = "application/x-prep-node";

function summarize(n: PNode): string {
  const c = n.config;
  const arr = (v: unknown) => (Array.isArray(v) ? v : []);
  switch (n.type) {
    case "source": return c.table ? `${c.schema}.${c.table}` : "Choose a table";
    case "filter": return `${arr(c.conditions).length} condition${arr(c.conditions).length === 1 ? "" : "s"}, ${c.combinator === "or" ? "any" : "all"}`;
    case "select": return `${arr(c.columns).filter((x: { keep?: boolean }) => x.keep !== false).length || "All"} columns`;
    case "derive": return arr(c.columns).map((x: { name?: string }) => x.name).filter(Boolean).join(", ") || "Add a column";
    case "join": return `${c.type ?? "inner"} join`;
    case "union": return `Union ${c.by === "name" ? "by name" : "by position"}${c.mode === "distinct" ? ", distinct" : ""}`;
    case "aggregate": return arr(c.group_by).length ? `By ${arr(c.group_by).join(", ")}` : `${arr(c.aggregations).length} aggregation${arr(c.aggregations).length === 1 ? "" : "s"}`;
    case "pivot": return c.pivot_column ? `On ${c.pivot_column}` : "Choose a column";
    case "sort": return arr(c.orders).map((o: { column?: string }) => o.column).filter(Boolean).join(", ") || "Choose columns";
    case "limit": return `${c.count ?? ""} rows`;
    case "dedupe": return arr(c.columns).length ? `By ${arr(c.columns).join(", ")}` : "Whole rows";
    case "output": return c.table ? `${c.schema}.${c.table} (${c.materialization ?? "table"})` : "Name the table";
  }
}

const HANDLE: React.CSSProperties = { width: 10, height: 10, background: "var(--accent)", border: "2px solid var(--panel)" };

function PrepNodeView({ data, selected }: NodeProps<PrepNode>) {
  const def = DEF[data.type];
  const Icon = def.icon;
  return (
    <div className="flex w-[224px] items-center gap-2.5 rounded-xl border bg-[var(--panel)] px-2.5 py-2 shadow-[var(--shadow-card)] transition-[border-color,box-shadow]"
      style={{ borderColor: data.error ? "var(--err)" : selected ? "var(--accent)" : "var(--line-strong)", boxShadow: selected ? "0 0 0 3px var(--ring), 0 0 22px -6px var(--accent)" : data.error ? "0 0 0 3px var(--ring-err)" : undefined }}>
      {def.inputs === "two" ? (
        <>
          <Handle type="target" id="left" position={Position.Left} style={{ ...HANDLE, top: "30%" }} />
          <Handle type="target" id="right" position={Position.Left} style={{ ...HANDLE, top: "70%" }} />
        </>
      ) : def.inputs !== "none" && <Handle type="target" position={Position.Left} style={HANDLE} />}
      <IconTile icon={<Icon />} hue={def.hue} size="md" glow={selected} />
      <div className="min-w-0 flex-1">
        <div className="truncate text-[13px] font-semibold leading-[18px]" title={data.label}>{data.label}</div>
        <div className="truncate text-[12px] leading-4 text-[var(--muted)]" title={data.error ?? data.summary}>
          {data.error ? "Needs attention" : data.summary}{!data.error && data.cols !== null ? `, ${data.cols} cols` : ""}
        </div>
      </div>
      {data.error ? <CircleAlert size={16} className="shrink-0 text-[var(--err)]" aria-label="Has an error" />
        : data.checking ? <Spinner size={14} />
        : data.cols !== null ? <CircleCheck size={16} className="shrink-0 text-[var(--ok)]" aria-label="Valid" /> : null}
      {data.type !== "output" && <Handle type="source" position={Position.Right} style={HANDLE} />}
    </div>
  );
}

const nodeTypes = { prep: PrepNodeView };

export function wouldCycle(edges: PEdge[], source: string, target: string): boolean {
  const next = new Map<string, string[]>();
  for (const e of edges) next.set(e.source, [...(next.get(e.source) ?? []), e.target]);
  const stack = [target];
  const seen = new Set<string>();
  while (stack.length) {
    const cur = stack.pop()!;
    if (cur === source) return true;
    if (seen.has(cur)) continue;
    seen.add(cur);
    stack.push(...(next.get(cur) ?? []));
  }
  return false;
}

export default function FlowCanvas({ graph, analysis, checking, selectedId, onSelect, onChange, onDragStart, onConnect, onDropNode, fitSignal }: {
  graph: Graph; analysis: Analysis; checking: boolean; selectedId: string | null; onSelect: (id: string | null) => void;
  onChange: (update: (g: Graph) => Graph, history: boolean) => void; onDragStart: () => void;
  onConnect: (source: string, target: string, handle: "left" | "right" | undefined) => void; onDropNode: (seed: NodeSeed, at: { x: number; y: number }) => void; fitSignal: number;
}) {
  const rf = useReactFlow();

  const nodes = useMemo<PrepNode[]>(() => graph.nodes.map((n) => ({
    id: n.id, type: "prep", position: n.position, measured: n.measured, selected: n.id === selectedId,
    data: { type: n.type, label: n.label, summary: summarize(n), error: analysis[n.id]?.error ?? null, cols: analysis[n.id] && !analysis[n.id].error ? analysis[n.id].columns.length : null, checking },
  })), [graph.nodes, analysis, selectedId, checking]);

  const edges = useMemo<Edge[]>(() => graph.edges.map((e) => ({
    id: e.id, source: e.source, target: e.target, targetHandle: e.handle ?? null, markerEnd: { type: MarkerType.ArrowClosed, color: analysis[e.source]?.error ? "var(--err)" : "var(--accent)" },
    style: { stroke: analysis[e.source]?.error ? "var(--err)" : "var(--accent)", strokeWidth: 1.6, opacity: 0.8 },
  })), [graph.edges, analysis]);

  const onNodesChange = useCallback((changes: NodeChange<PrepNode>[]) => {
    const relevant = changes.filter((c) => c.type === "position" || c.type === "dimensions" || c.type === "remove");
    if (relevant.length === 0) return;
    onChange((g) => {
      const next = applyNodeChanges(relevant, g.nodes.map((n) => ({ id: n.id, type: "prep" as const, position: n.position, measured: n.measured, data: {} as PrepData })));
      const byId = new Map(next.map((n) => [n.id, n]));
      const kept = g.nodes.filter((n) => byId.has(n.id)).map((n) => {
        const r = byId.get(n.id)!;
        return r.position === n.position && r.measured === n.measured ? n : { ...n, position: r.position, measured: r.measured };
      });
      if (kept.length === g.nodes.length && kept.every((n, i) => n === g.nodes[i])) return g;
      const gone = new Set(g.nodes.filter((n) => !byId.has(n.id)).map((n) => n.id));
      return { nodes: kept, edges: gone.size ? g.edges.filter((e) => !gone.has(e.source) && !gone.has(e.target)) : g.edges };
    }, relevant.some((c) => c.type === "remove"));
  }, [onChange]);

  const onEdgesChange = useCallback((changes: EdgeChange[]) => {
    const removes = changes.filter((c) => c.type === "remove");
    if (removes.length === 0) return;
    const ids = new Set(removes.map((c) => c.id));
    onChange((g) => ({ ...g, edges: g.edges.filter((e) => !ids.has(e.id)) }), true);
  }, [onChange]);

  const isValid = useCallback((c: Connection | Edge) => !!c.source && !!c.target && c.source !== c.target && !wouldCycle(graph.edges, c.source, c.target), [graph.edges]);

  useEffect(() => {
    // React Flow adopts new node positions one tick after state changes, so fit after that.
    if (fitSignal === 0) return;
    const t = setTimeout(() => rf.fitView({ duration: 250, padding: 0.2, maxZoom: 1 }), 80);
    return () => clearTimeout(t);
  }, [fitSignal, rf]);

  return (
    <div className="min-h-0 flex-1" style={{ "--xy-background-color": "var(--bg)", "--xy-node-border-radius": "12px" } as React.CSSProperties}
      onDragOver={(e) => { if (e.dataTransfer.types.includes(SEED_MIME)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } }}
      onDrop={(e) => {
        let seed: NodeSeed;
        try { seed = JSON.parse(e.dataTransfer.getData(SEED_MIME)) as NodeSeed; } catch { return; }
        if (!NODE_DEFS.some((d) => d.type === seed.type)) return;
        e.preventDefault();
        onDropNode(seed, rf.screenToFlowPosition({ x: e.clientX, y: e.clientY }));
      }}>
      <ReactFlow<PrepNode> nodes={nodes} edges={edges} nodeTypes={nodeTypes} colorMode={document.documentElement.dataset.theme === "light" ? "light" : "dark"} fitView fitViewOptions={{ padding: 0.2, maxZoom: 1 }} minZoom={0.2} maxZoom={1.5} deleteKeyCode={["Backspace", "Delete"]}
        onNodesChange={onNodesChange} onEdgesChange={onEdgesChange} isValidConnection={isValid}
        onConnect={(c) => c.source && c.target && onConnect(c.source, c.target, c.targetHandle === "left" || c.targetHandle === "right" ? c.targetHandle : undefined)}
        onNodeClick={(_, n) => onSelect(n.id)} onPaneClick={() => onSelect(null)} onNodeDragStart={onDragStart}>
        <Background variant={BackgroundVariant.Dots} gap={16} size={1.4} color="var(--faint)" />
      </ReactFlow>
    </div>
  );
}
