// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState, type CSSProperties } from "react";
import { Graph as Dagre, layout as dagreLayout } from "@dagrejs/dagre";
import { Background, BackgroundVariant, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { Box, Camera, Database, Sprout, type LucideIcon } from "lucide-react";
import { EmptyState, IconTile, Select, Skeleton, StatusDot, cx, hueColor, hueLine } from "@/components/shell";
import { statusOf, useFetch } from "@/components/jobs/ui";
import { TYPE_HUE, type GraphNode, type GraphPayload, type ResourceType } from "./types";

const W = 224;
const H = 56;
const ICON: Partial<Record<ResourceType, LucideIcon>> = { model: Box, seed: Sprout, snapshot: Camera, source: Database };
const LEGEND: ResourceType[] = ["source", "seed", "model", "snapshot"];

type LNode = Node<{ n: GraphNode; selected: boolean }, "res">;

function ResNode({ data }: NodeProps<LNode>) {
  const { n, selected } = data;
  const Icon = ICON[n.resource_type] ?? Box;
  const hue = TYPE_HUE[n.resource_type];
  const status = n.last_result?.status;
  return (
    <div className={cx("flex items-center gap-2.5 rounded-xl border bg-[var(--panel)] px-2.5 transition-shadow hover:shadow-[0_0_0_1px_var(--line-strong),0_8px_24px_-12px_rgba(0,0,0,0.8)]", selected ? "shadow-[0_0_22px_-6px_var(--node-hue)]" : "border-[var(--line-strong)]")}
      style={{ width: W, height: H, "--node-hue": hueColor(hue), ...(selected ? { borderColor: hueColor(hue) } : null) } as CSSProperties}>
      <Handle type="target" position={Position.Left} className="!size-1.5 !border-0 !bg-[var(--control-border)]" />
      <IconTile icon={<Icon />} hue={hue} size="md" glow={selected} />
      <div className="min-w-0 flex-1">
        <div className="mono truncate text-[13px] font-semibold leading-[18px]" title={n.name}>{n.name}</div>
        <div className="truncate text-[12px] leading-4 text-[var(--muted)]">
          {n.resource_type}{n.materialized ? `, ${n.materialized}` : ""}{n.tests.total ? `, ${n.tests.total} test${n.tests.total === 1 ? "" : "s"}` : ""}
        </div>
      </div>
      {status && <StatusDot tone={n.tests.failed ? "err" : statusOf(status).tone} title={status} />}
      <Handle type="source" position={Position.Right} className="!size-1.5 !border-0 !bg-[var(--control-border)]" />
    </div>
  );
}

const nodeTypes = { res: ResNode };

/** React Flow reads these variables, so the canvas follows the active theme instead of its built-in dark mode palette. */
const CANVAS: CSSProperties = {
  "--xy-background-color": "var(--bg)",
  "--xy-edge-stroke": "var(--control-border)",
  "--xy-attribution-background-color": "transparent",
  "--xy-controls-button-background-color": "var(--surface-2)",
  "--xy-controls-button-background-color-hover": "var(--surface-4)",
  "--xy-controls-button-color": "var(--text)",
  "--xy-controls-button-color-hover": "var(--text)",
  "--xy-controls-button-border-color": "var(--line)",
  "--xy-controls-box-shadow": "var(--shadow-card)",
} as CSSProperties;

type Scope = "node" | "project";
type Direction = "both" | "upstream" | "downstream";

function layout(p: GraphPayload, selected: string | null): { nodes: LNode[]; edges: Edge[] } {
  const d = new Dagre();
  d.setGraph({ rankdir: "LR", nodesep: 24, ranksep: 70, marginx: 20, marginy: 20 });
  d.setDefaultEdgeLabel(() => ({}));
  for (const n of p.nodes) d.setNode(n.unique_id, { width: W, height: H });
  for (const e of p.edges) d.setEdge(e.source, e.target);
  dagreLayout(d);
  return {
    nodes: p.nodes.map((n) => { const pos = d.node(n.unique_id); return { id: n.unique_id, type: "res" as const, position: { x: pos.x - W / 2, y: pos.y - H / 2 }, data: { n, selected: n.unique_id === selected }, draggable: false }; }),
    edges: p.edges.map((e) => {
      const hot = selected !== null && (e.source === selected || e.target === selected);
      const color = hot ? "var(--accent)" : "var(--control-border)";
      return { id: `${e.source}>${e.target}`, source: e.source, target: e.target, markerEnd: { type: MarkerType.ArrowClosed, color }, style: { stroke: color, strokeWidth: hot ? 2 : 1.5 } };
    }),
  };
}

/** Lineage of the selected resource (its transitive parents and children), or of the whole project. Click a node to open it. */
export default function Lineage({ uid, onSelect }: { uid: string | null; onSelect: (uid: string) => void }) {
  const [scope, setScope] = useState<Scope>(uid ? "node" : "project");
  const [direction, setDirection] = useState<Direction>("both");
  const path = scope === "node" && uid ? `/api/dbt/graph?unique_id=${encodeURIComponent(uid)}&direction=${direction}` : "/api/dbt/graph";
  const { data, error } = useFetch<GraphPayload>(path);
  const laid = useMemo(() => (data ? layout(data, uid) : null), [data, uid]);
  const stale = !data || (scope === "node" && uid && !data.nodes.some((n) => n.unique_id === uid));

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-[var(--divider)] px-3 py-2">
        <Select<Scope> className="min-w-[180px]" value={scope} onChange={setScope} aria-label="Lineage scope"
          options={[{ value: "node", label: "Selected resource", disabled: !uid }, { value: "project", label: "Whole project" }]} />
        {scope === "node" && (
          <Select<Direction> className="min-w-[200px]" value={direction} onChange={setDirection} aria-label="Lineage direction"
            options={[{ value: "both", label: "Upstream and downstream" }, { value: "upstream", label: "Upstream only" }, { value: "downstream", label: "Downstream only" }]} />
        )}
        <ul className="ml-2 hidden items-center gap-3 text-[12px] text-[var(--muted)] xl:flex" aria-label="Legend">
          {LEGEND.map((t) => (
            <li key={t} className="inline-flex items-center gap-1.5">
              <span className="size-2.5 rounded-[3px]" style={{ background: hueColor(TYPE_HUE[t]), boxShadow: `0 0 0 1px ${hueLine(TYPE_HUE[t])}` }} />{t}
            </li>
          ))}
        </ul>
        {data && <span className="ml-auto text-[var(--muted)]">{data.nodes.length} resources, {data.edges.length} dependencies</span>}
      </div>
      <div className="min-h-0 flex-1" style={CANVAS}>
        {error ? <div role="alert" className="m-4 rounded-lg border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2">{error}</div>
          : !laid || stale ? <div role="status" aria-label="Loading lineage" className="flex h-full items-center justify-center gap-6">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-14 w-56 rounded-xl" style={{ marginTop: i === 1 ? 72 : 0 }} />)}</div>
          : laid.nodes.length === 0 ? <EmptyState art="data" title="Nothing to draw yet" description="Add models, seeds or sources to the dbt project and their dependencies appear here." />
          : (
            <ReactFlow key={`${path}|${uid}`} nodes={laid.nodes} edges={laid.edges} nodeTypes={nodeTypes} colorMode="dark" fitView fitViewOptions={{ padding: 0.2, maxZoom: 1 }} minZoom={0.2} maxZoom={1.5}
              nodesConnectable={false} nodesDraggable={false} elementsSelectable={false} onNodeClick={(_, n) => onSelect(n.id)}>
              <Background variant={BackgroundVariant.Dots} gap={18} size={1.2} color="var(--line-strong)" />
              <Controls showInteractive={false} />
            </ReactFlow>
          )}
      </div>
    </div>
  );
}
