// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { Background, BackgroundVariant, Handle, Panel, Position, ReactFlow, ReactFlowProvider, useNodesInitialized, useReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { Graph, layout } from "@dagrejs/dagre";
import { Copy, Database, Maximize2, TriangleAlert, X, ZoomIn, ZoomOut } from "lucide-react";
import { Badge, Button, IconButton, Tabs, Tooltip, cx, copyText, type BadgeTone } from "@/components/shell";
import type { Advice, ExplainResult, PlanNode } from "./types";

const NODE_W = 212;
const NODE_H = 104;
const FIT = { padding: 0.08, maxZoom: 1 } as const;
const HANDLE = "!size-1.5 !border-0 !bg-[var(--muted)] !opacity-60";
const SEVERITY_TONE: Record<Advice["severity"], BadgeTone> = { high: "err", warn: "warn", info: "info" };

const count = (n: number | null) => (n === null ? "-" : n.toLocaleString("en-US"));
const COMPACT = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
const millis = (ms: number | null) => (ms === null ? "-" : ms < 1 ? `${ms.toFixed(3)} ms` : ms < 1000 ? `${ms.toFixed(ms < 10 ? 2 : 1)} ms` : `${(ms / 1000).toFixed(2)} s`);
const size = (bytes: number | null) => {
  if (bytes === null) return "-";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = bytes, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
  return `${v.toFixed(v < 10 && i > 0 ? 1 : 0)} ${units[i]}`;
};

type NodeData = { node: PlanNode; bottleneck: boolean };
type OpNode = Node<NodeData, "op">;

function flatten(root: PlanNode): PlanNode[] {
  const out: PlanNode[] = [];
  const visit = (n: PlanNode) => { out.push(n); n.children.forEach(visit); };
  visit(root);
  return out;
}

/** Left-to-right layout: the root operator on the left, its inputs to the right (plans are deep chains, which suit a wide dialog). */
function layoutPlan(root: PlanNode, bottleneckId: string | null): { nodes: OpNode[]; edges: Edge[] } {
  const g = new Graph();
  g.setGraph({ rankdir: "LR", nodesep: 20, ranksep: 64, marginx: 0, marginy: 0 });
  g.setDefaultEdgeLabel(() => ({}));
  const all = flatten(root);
  for (const n of all) g.setNode(n.id, { width: NODE_W, height: NODE_H });
  const edges: Edge[] = [];
  for (const n of all) {
    for (const c of n.children) {
      g.setEdge(n.id, c.id);
      const rows = c.actual_rows ?? c.est_rows;
      edges.push({
        id: `${n.id}-${c.id}`, source: n.id, target: c.id, type: "default", selectable: false, focusable: false,
        label: rows === null ? undefined : `${c.actual_rows === null ? "~" : ""}${COMPACT.format(rows)} rows`,
        labelStyle: { fill: "var(--muted)", fontSize: 11 }, labelBgStyle: { fill: "var(--bg)" },
        style: { stroke: "var(--muted)", strokeWidth: 1.5 },
      });
    }
  }
  layout(g);
  const nodes = all.map((n): OpNode => {
    const p = g.node(n.id);
    return { id: n.id, type: "op", position: { x: Math.round(p.x - NODE_W / 2), y: Math.round(p.y - NODE_H / 2) }, draggable: false, data: { node: n, bottleneck: n.id === bottleneckId } };
  });
  return { nodes, edges };
}

function OpNodeView({ data, selected }: NodeProps<OpNode>) {
  const { node: n, bottleneck } = data;
  const border = selected ? "var(--accent)" : bottleneck ? "var(--err)" : n.spill ? "var(--warn)" : "var(--border)";
  const rows = [n.est_rows !== null ? `est ${count(n.est_rows)}` : null, n.actual_rows !== null ? `actual ${count(n.actual_rows)}` : null].filter(Boolean).join(" · ");
  const timing = n.time_ms !== null ? `${millis(n.time_ms)}${n.percent_of_total !== null ? ` · ${n.percent_of_total.toFixed(1)}%` : ""}` : "";
  return (
    <Tooltip side="top" label={
      <span className="block whitespace-pre-wrap break-words">
        <span className="font-semibold">{n.name}</span>
        {n.detail && <>{"\n"}{n.detail}</>}
        {n.scan && n.scan.filters.length > 0 && <>{"\n"}Filters: {n.scan.filters.join(" AND ")}</>}
      </span>
    }>
      <div
        className={cx("relative flex flex-col justify-center gap-1 rounded-lg border px-3 py-2", n.scan ? "bg-[var(--info-bg)]" : "bg-[var(--panel)]")}
        style={{
          width: NODE_W, height: NODE_H, borderColor: border, borderWidth: bottleneck || selected ? 2 : 1,
          boxShadow: selected ? "0 0 12px 0 color-mix(in srgb, var(--accent) 35%, transparent)" : bottleneck ? "0 0 12px 0 color-mix(in srgb, var(--err) 35%, transparent)" : "var(--shadow-card)",
        }}>
        <Handle type="target" position={Position.Left} isConnectable={false} className={HANDLE} />
        <div className="flex items-center gap-1.5">
          {n.scan && <Database size={14} className="shrink-0 text-[var(--accent-text)]" aria-label="Scan" />}
          <span className="min-w-0 flex-1 truncate text-[13px] font-semibold leading-5">{n.name}</span>
          {n.spill && <TriangleAlert size={14} className="shrink-0 text-[var(--warn)]" aria-label="Spills to disk" />}
          {bottleneck && <span className="shrink-0 rounded bg-[var(--err-bg)] px-1 text-[10px] font-semibold leading-4 text-[var(--err)]">bottleneck</span>}
        </div>
        <div className="truncate text-[12px] leading-4 text-[var(--muted)]">{n.detail || "\u00a0"}</div>
        <div className="truncate text-[11px] leading-4">{rows || "\u00a0"}</div>
        <div className="flex items-center gap-2 text-[11px] leading-4">
          <span className="min-w-0 flex-1 truncate">{timing || "\u00a0"}</span>
          {n.percent_of_total !== null && (
            <span className="h-1.5 w-20 shrink-0 overflow-hidden rounded-full bg-[var(--tag-bg)]" aria-hidden>
              <span className="block h-full rounded-full" style={{ width: `${Math.max(2, Math.min(100, n.percent_of_total))}%`, background: bottleneck ? "var(--err)" : "var(--accent)" }} />
            </span>
          )}
        </div>
        <Handle type="source" position={Position.Right} isConnectable={false} className={HANDLE} />
      </div>
    </Tooltip>
  );
}

const nodeTypes = { op: OpNodeView };

function Canvas({ root, bottleneckId, selected, onSelect, focusTick }: {
  root: PlanNode; bottleneckId: string | null; selected: string | null; onSelect: (id: string | null) => void; focusTick: number;
}) {
  const flow = useReactFlow();
  const laid = useMemo(() => layoutPlan(root, bottleneckId), [root, bottleneckId]);
  const nodes = useMemo(() => laid.nodes.map((n) => ({ ...n, selected: n.id === selected })), [laid, selected]);

  // nodes are measured after the first paint: fit once they are, and again whenever a new plan is laid out
  const measured = useNodesInitialized();
  useEffect(() => {
    if (measured) void flow.fitView({ ...FIT, duration: 200 });
  }, [measured, laid, flow]);

  // the dialog animates in and the side panel opens and closes: keep the plan in view until the user focuses a node
  const wrap = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const ro = new ResizeObserver(() => { clearTimeout(timer); timer = setTimeout(() => flow.fitView({ ...FIT, duration: 150 }), 120); });
    ro.observe(el);
    return () => { ro.disconnect(); clearTimeout(timer); };
  }, [flow]);

  useEffect(() => {
    if (focusTick === 0 || !selected) return;
    const id = setTimeout(() => flow.fitView({ nodes: [{ id: selected }], maxZoom: 1, padding: 1.2, duration: 250 }), 200);
    return () => clearTimeout(id);
  }, [focusTick]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div ref={wrap} className="h-full w-full" style={{ "--xy-background-color": "var(--bg)", "--xy-node-border-radius": "8px" } as React.CSSProperties}>
      <ReactFlow<OpNode>
        nodes={nodes} edges={laid.edges} nodeTypes={nodeTypes} colorMode="dark" proOptions={{ hideAttribution: true }}
        minZoom={0.1} maxZoom={1.5} fitView fitViewOptions={FIT} nodesDraggable={false} nodesConnectable={false} elementsSelectable zoomOnDoubleClick={false}
        onNodeClick={(_, n) => onSelect(n.id)} onPaneClick={() => onSelect(null)}>
        <Background variant={BackgroundVariant.Dots} gap={12} size={1} color="var(--faint)" />
        <Panel position="bottom-right" className="!m-3">
          <div className="flex flex-col overflow-hidden rounded border border-[var(--border)] bg-[var(--panel)]">
            <IconButton label="Zoom in" icon={<ZoomIn />} onClick={() => flow.zoomIn({ duration: 150 })} className="rounded-none" />
            <IconButton label="Zoom out" icon={<ZoomOut />} onClick={() => flow.zoomOut({ duration: 150 })} className="rounded-none" />
            <IconButton label="Fit to view" icon={<Maximize2 />} onClick={() => flow.fitView({ ...FIT, duration: 200 })} className="rounded-none" />
          </div>
        </Panel>
      </ReactFlow>
    </div>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-0.5">
      <span className="shrink-0 text-[var(--muted)]">{label}</span>
      <span className="min-w-0 text-right [overflow-wrap:anywhere]">{children}</span>
    </div>
  );
}

function NodePanel({ node, advice, onClose }: { node: PlanNode; advice: Advice[]; onClose: () => void }) {
  const extra = Object.entries(node.extra);
  return (
    <aside aria-label="Operator details" className="flex w-[320px] shrink-0 flex-col border-l border-[var(--divider)] bg-[var(--surface-1)]">
      <div className="flex items-center gap-2 border-b border-[var(--divider)] px-3 py-2">
        <h3 className="min-w-0 flex-1 truncate font-semibold">{node.name}</h3>
        <IconButton label="Close details" icon={<X />} size="sm" onClick={onClose} />
      </div>
      <div className="min-h-0 flex-1 overflow-auto px-3 py-2 text-[12px]">
        {node.detail && <p className="mono mb-2 whitespace-pre-wrap [overflow-wrap:anywhere]">{node.detail}</p>}
        <Field label="Estimated rows">{count(node.est_rows)}</Field>
        <Field label="Actual rows">{count(node.actual_rows)}</Field>
        <Field label="Time">{millis(node.time_ms)}</Field>
        <Field label="Share of total">{node.percent_of_total === null ? "-" : `${node.percent_of_total.toFixed(1)}%`}</Field>
        <Field label="Bytes">{size(node.bytes)}</Field>
        <Field label="Spills to disk">{node.spill ? "Yes" : "No"}</Field>
        {node.scan && (
          <div className="mt-3 border-t border-[var(--divider)] pt-2">
            <div className="mb-1 font-semibold">Scan</div>
            <Field label="Table">{node.scan.table}</Field>
            {node.scan.rows_scanned != null && <Field label="Rows scanned">{count(node.scan.rows_scanned)}</Field>}
            <Field label="Filters">{node.scan.filters.length ? node.scan.filters.join(" AND ") : "none"}</Field>
            <Field label="Columns">{node.scan.columns?.length ? node.scan.columns.join(", ") : "-"}</Field>
          </div>
        )}
        {advice.length > 0 && (
          <div className="mt-3 border-t border-[var(--divider)] pt-2">
            <div className="mb-1 font-semibold">Advice</div>
            {advice.map((a, i) => <p key={i} className="mb-1 text-[var(--muted)]"><Badge tone={SEVERITY_TONE[a.severity]}>{a.severity}</Badge> {a.title}</p>)}
          </div>
        )}
        {extra.length > 0 && (
          <div className="mt-3 border-t border-[var(--divider)] pt-2">
            <div className="mb-1 font-semibold">Engine details</div>
            {extra.map(([k, v]) => <Field key={k} label={k}>{typeof v === "string" ? v : JSON.stringify(v)}</Field>)}
          </div>
        )}
      </div>
    </aside>
  );
}

type Tab = "plan" | "text" | "advice";

/** The plan of one query as a graph (Plan), the engine's text (Text) and what to improve (Advice). */
export default function PlanViewer({ result }: { result: ExplainResult }) {
  const [tab, setTab] = useState<Tab>("plan");
  const [selected, setSelected] = useState<string | null>(null);
  const [focusTick, setFocusTick] = useState(0);

  const nodes = useMemo(() => flatten(result.plan.root), [result]);
  const bottleneckId = result.advice.find((a) => a.code === "bottleneck")?.node_id ?? null;
  const current = nodes.find((n) => n.id === selected) ?? null;

  function focus(id: string | null) {
    if (!id) return;
    setSelected(id);
    setTab("plan");
    setFocusTick((t) => t + 1);
  }

  return (
    <div className="flex h-full min-h-[420px] flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2 text-[12px] text-[var(--muted)]">
        <Badge tone="neutral">{result.engine}</Badge>
        <Badge tone={result.analyze ? "info" : "neutral"}>{result.analyze ? "Ran the query (EXPLAIN ANALYZE)" : "Estimated plan, not run"}</Badge>
        {result.total_ms !== null && <span>Total {millis(result.total_ms)}</span>}
        <span>{nodes.length} operators</span>
        {result.governed && <Tooltip label="A row filter or column mask applies to you, so the plan is for the query as rewritten by those policies."><span><Badge tone="warn">Data policies applied</Badge></span></Tooltip>}
      </div>
      {result.warnings.map((w, i) => (
        <div key={i} role="note" className="rounded border border-[var(--warn)] px-3 py-1.5 text-[12px] text-[var(--warn)]">{w}</div>
      ))}
      <Tabs<Tab> value={tab} onChange={setTab} tabs={[
        { value: "plan", label: "Plan" }, { value: "text", label: "Text" }, { value: "advice", label: "Advice", count: result.advice.length },
      ]} />
      <div className="min-h-0 flex-1 overflow-hidden rounded-lg border border-[var(--divider)]">
        {tab === "plan" && (
          <div className="flex h-full min-h-[360px]">
            <div className="min-w-0 flex-1">
              <ReactFlowProvider>
                <Canvas root={result.plan.root} bottleneckId={bottleneckId} selected={selected} onSelect={setSelected} focusTick={focusTick} />
              </ReactFlowProvider>
            </div>
            {current && <NodePanel node={current} advice={result.advice.filter((a) => a.node_id === current.id)} onClose={() => setSelected(null)} />}
          </div>
        )}
        {tab === "text" && (
          <div className="relative h-full min-h-[360px] overflow-auto bg-[var(--surface-1)]">
            <Button size="sm" icon={<Copy />} className="absolute right-3 top-3" onClick={() => void copyText(result.text, "Plan")}>Copy</Button>
            <pre className="mono p-3 pr-24 text-[12px] leading-4 whitespace-pre">{result.text}</pre>
          </div>
        )}
        {tab === "advice" && (
          <div className="h-full min-h-[360px] overflow-auto">
            {result.advice.length === 0 && <p className="p-4 text-[var(--muted)]">Nothing stands out in this plan.</p>}
            {result.advice.map((a, i) => (
              <button key={i} type="button" disabled={!a.node_id} onClick={() => focus(a.node_id)}
                className="block w-full cursor-pointer border-b border-[var(--divider)] px-4 py-3 text-left hover:bg-[var(--hover)] disabled:cursor-default">
                <div className="flex items-center gap-2">
                  <Badge tone={SEVERITY_TONE[a.severity]}>{a.severity}</Badge>
                  <span className="font-semibold">{a.title}</span>
                </div>
                <p className="mt-1 text-[var(--muted)]">{a.detail}</p>
                {a.node_id && <p className="mt-1 text-[12px] text-[var(--link)]">Show in plan</p>}
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
