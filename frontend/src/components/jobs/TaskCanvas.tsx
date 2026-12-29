// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Background, BackgroundVariant, Handle, MarkerType, NodeToolbar, Panel, Position, ReactFlow, ReactFlowProvider, applyNodeChanges, useNodesInitialized, useReactFlow,
  type Connection, type Edge, type Node, type NodeChange, type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { Graph, layout } from "@dagrejs/dagre";
import { Ban, CircleCheck, CircleX, Copy, Link2Off, LayoutGrid, Loader, Maximize2, MinusCircle, Plus, Trash2, ZoomIn, ZoomOut } from "lucide-react";
import { Button, EmptyArt, IconButton, IconTile, Popover, SearchInput, cx, hueColor, toast } from "@/components/shell";
import { TASK_TYPES, taskTypeInfo } from "./taskTypes";
import { statusOf } from "./ui";
import { descendants } from "./draft";
import type { Position as Pos, Task, TaskType } from "./types";

/** What the canvas needs to draw one task. */
export type CanvasTask = {
  key: string;
  type: TaskType;
  title: string;
  subtitle: string;
  depends_on: string[];
  outcomes: Task["outcomes"];
  position?: Pos;
  /** Run status; set on the read-only run graph. */
  status?: string;
  /** A task that is being created and not saved yet. */
  draft?: boolean;
  /** A for each node: drawn as a container with the task it repeats inside. `inner` is null when the server withheld that task's settings. */
  forEach?: { inner: { type: TaskType; title: string; subtitle: string; status?: string } | null };
};

type NodeData = { task: CanvasTask; readOnly: boolean; innerSelected: boolean; onClone?: () => void; onDelete?: () => void; onSelectInner?: () => void };
type TaskNode = Node<NodeData, "task" | "for_each">;

/** Room kept around the graph; the top is larger so the Add task button never covers a node. */
const FIT_PADDING = { top: "64px", right: "32px", bottom: "32px", left: "32px" } as const;
const NODE_W = 280;
const NODE_H = 76;
const FOR_EACH_W = 300;
const FOR_EACH_H = 164;
export const NEW_KEY = "__new__";

/** Layered left-to-right layout of the whole graph. */
function autoLayout(tasks: Pick<CanvasTask, "key" | "depends_on" | "forEach">[]): Record<string, Pos> {
  const g = new Graph();
  g.setGraph({ rankdir: "LR", nodesep: 28, ranksep: 64, marginx: 0, marginy: 0 });
  g.setDefaultEdgeLabel(() => ({}));
  const sizeOf = (t: { forEach?: unknown }) => (t.forEach ? { w: FOR_EACH_W, h: FOR_EACH_H } : { w: NODE_W, h: NODE_H });
  for (const t of tasks) { const { w, h } = sizeOf(t); g.setNode(t.key, { width: w, height: h }); }
  for (const t of tasks) for (const d of t.depends_on) if (g.hasNode(d)) g.setEdge(d, t.key);
  layout(g);
  return Object.fromEntries(tasks.map((t) => {
    const p = g.node(t.key);
    const { w, h } = sizeOf(t);
    return [t.key, { x: Math.round(p.x - w / 2), y: Math.round(p.y - h / 2) }];
  }));
}

const STATUS_ICON: Record<string, React.ReactNode> = {
  success: <CircleCheck />,
  failed: <CircleX />,
  running: <Loader className="animate-spin" />,
  cancelled: <Ban />,
  skipped: <MinusCircle />,
  excluded: <MinusCircle />,
  pending: <Loader />,
};

const HANDLE = "!size-2.5 !border-2 !bg-[var(--bg)]";

function TaskNodeView({ data, selected }: NodeProps<TaskNode>) {
  const { task, readOnly } = data;
  const info = taskTypeInfo(task.type);
  const hue = hueColor(info.hue);
  const st = task.status ? statusOf(task.status) : null;
  const faded = task.status === "skipped" || task.status === "excluded" || task.status === "pending";
  const running = task.status === "running";
  const border = st && !faded ? st.color : "var(--line-strong)";
  return (
    <div className={cx("relative flex items-center gap-3 rounded-xl border bg-[var(--panel)] pl-3 pr-3 transition-shadow", faded && "opacity-60")}
      style={{
        width: NODE_W, height: NODE_H, borderColor: border, borderStyle: task.draft ? "dashed" : "solid",
        boxShadow: selected ? `0 0 0 1px var(--accent), 0 0 24px -4px var(--accent)` : st?.tone === "err" ? "0 0 18px -8px var(--err)" : "var(--shadow-card)",
      }}>
      {running && <span aria-hidden className="pointer-events-none absolute -inset-px rounded-xl" style={{ boxShadow: "0 0 20px -2px var(--accent)", animation: "ls-pulse 1.6s ease-in-out infinite" }} />}
      <span aria-hidden className="pointer-events-none absolute inset-x-6 -top-px h-px opacity-70" style={{ background: `linear-gradient(90deg, transparent, ${hue}, transparent)` }} />
      {!readOnly && <NodeActions data={data} selected={selected} />}
      <Handle type="target" id="in" position={Position.Left} isConnectable={!readOnly} className={HANDLE} style={{ borderColor: hue }} />
      <IconTile icon={info.icon} hue={info.hue} size="lg" glow={selected} />
      <div className="min-w-0 flex-1">
        <div className="text-[10px] font-semibold uppercase leading-3 tracking-[0.08em]" style={{ color: hue }}>{info.label}</div>
        <div className={cx("truncate text-[14px] font-semibold leading-5", !task.title && "text-[var(--muted)]")} title={task.title}>{task.title || "Unnamed task"}</div>
        <div className="truncate text-[12px] leading-4 text-[var(--muted)]" title={task.subtitle}>{task.subtitle}</div>
      </div>
      {st && <span className="flex shrink-0 [&_svg]:size-[18px]" style={{ color: st.color }} aria-label={task.status}>{STATUS_ICON[task.status ?? ""] ?? STATUS_ICON.pending}</span>}
      {task.type === "if_else" ? (
        <>
          <Handle type="source" id="true" position={Position.Right} isConnectable={!readOnly} style={{ top: "30%", borderColor: "var(--ok)" }} className={HANDLE} />
          <Handle type="source" id="false" position={Position.Right} isConnectable={!readOnly} style={{ top: "70%", borderColor: "var(--warn)" }} className={HANDLE} />
          <span className="pointer-events-none absolute right-3 top-[14%] text-[10px] font-medium leading-3 text-[var(--ok)]">true</span>
          <span className="pointer-events-none absolute bottom-[14%] right-3 text-[10px] font-medium leading-3 text-[var(--warn)]">false</span>
        </>
      ) : (
        <Handle type="source" id="out" position={Position.Right} isConnectable={!readOnly} className={HANDLE} style={{ borderColor: hue }} />
      )}
    </div>
  );
}

/** Clone and delete buttons over the selected node. */
function NodeActions({ data, selected }: { data: NodeData; selected: boolean }) {
  return (
    <NodeToolbar isVisible={selected && !data.task.draft} position={Position.Top} offset={8}>
      <div className="ls-glass flex items-center gap-0.5 rounded-lg border border-[var(--line-strong)] p-0.5 shadow-[var(--shadow-menu)]">
        <IconButton label="Clone task" size="sm" icon={<Copy />} onClick={data.onClone} />
        <IconButton label="Delete task" size="sm" icon={<Trash2 />} onClick={data.onDelete} />
      </div>
    </NodeToolbar>
  );
}

/** A for each task: a container with the task it repeats drawn inside. Dependencies attach to the container; the inner task has its own click target. */
function ForEachNodeView({ data, selected }: NodeProps<TaskNode>) {
  const { task, readOnly, innerSelected } = data;
  const info = taskTypeInfo("for_each");
  const hue = hueColor(info.hue);
  const st = task.status ? statusOf(task.status) : null;
  const faded = task.status === "skipped" || task.status === "excluded" || task.status === "pending";
  const running = task.status === "running";
  const border = st && !faded ? st.color : "var(--line-strong)";
  const inner = task.forEach?.inner ?? null;
  const innerInfo = inner ? taskTypeInfo(inner.type) : null;
  const innerSt = inner?.status ? statusOf(inner.status) : null;
  return (
    <div className={cx("relative rounded-xl border bg-[var(--panel)] transition-shadow", faded && "opacity-60")}
      style={{
        width: FOR_EACH_W, height: FOR_EACH_H, borderColor: border, borderStyle: task.draft ? "dashed" : "solid",
        boxShadow: selected && !innerSelected ? `0 0 0 1px var(--accent), 0 0 24px -4px var(--accent)` : st?.tone === "err" ? "0 0 18px -8px var(--err)" : "var(--shadow-card)",
      }}>
      {running && <span aria-hidden className="pointer-events-none absolute -inset-px rounded-xl" style={{ boxShadow: "0 0 20px -2px var(--accent)", animation: "ls-pulse 1.6s ease-in-out infinite" }} />}
      <span aria-hidden className="pointer-events-none absolute inset-x-6 -top-px h-px opacity-70" style={{ background: `linear-gradient(90deg, transparent, ${hue}, transparent)` }} />
      {!readOnly && <NodeActions data={data} selected={selected} />}
      <Handle type="target" id="in" position={Position.Left} isConnectable={!readOnly} className={HANDLE} style={{ borderColor: hue }} />
      <div className="flex h-[80px] items-center gap-3 px-3">
        <IconTile icon={info.icon} hue={info.hue} size="lg" glow={selected && !innerSelected} />
        <div className="min-w-0 flex-1">
          <div className="text-[10px] font-semibold uppercase leading-3 tracking-[0.08em]" style={{ color: hue }}>{info.label}</div>
          <div className={cx("truncate text-[14px] font-semibold leading-5", !task.title && "text-[var(--muted)]")} title={task.title}>{task.title || "Unnamed task"}</div>
          <div className="truncate text-[12px] leading-4 text-[var(--muted)]" title={task.subtitle}>{task.subtitle}</div>
        </div>
        {st && <span className="flex shrink-0 [&_svg]:size-[18px]" style={{ color: st.color }} aria-label={task.status}>{STATUS_ICON[task.status ?? ""] ?? STATUS_ICON.pending}</span>}
      </div>
      {inner && innerInfo ? (
        <button type="button" aria-label={`Task in the loop: ${inner.title || "Unnamed task"}`} aria-pressed={innerSelected}
          onClick={(e) => { if (!data.onSelectInner) return; e.stopPropagation(); data.onSelectInner(); }}
          className={cx("absolute inset-x-3 bottom-3 flex h-[64px] items-center gap-2.5 rounded-lg border bg-[var(--surface-1)] px-2.5 text-left", !readOnly && "cursor-pointer", innerSelected ? "border-[var(--accent)]" : "border-[var(--line-strong)] hover:border-[var(--muted)]")}
          style={innerSelected ? { boxShadow: "0 0 0 1px var(--accent), 0 0 18px -4px var(--accent)" } : undefined}>
          <IconTile icon={innerInfo.icon} hue={innerInfo.hue} size="md" glow={innerSelected} />
          <span className="min-w-0 flex-1">
            <span className="block text-[10px] font-semibold uppercase leading-3 tracking-[0.08em]" style={{ color: hueColor(innerInfo.hue) }}>{innerInfo.label}</span>
            <span className={cx("block truncate text-[13px] font-semibold leading-5", !inner.title && "text-[var(--muted)]")} title={inner.title}>{inner.title || "Unnamed task"}</span>
            <span className="block truncate text-[12px] leading-4 text-[var(--muted)]" title={inner.subtitle}>{inner.subtitle}</span>
          </span>
          {innerSt && <span className="flex shrink-0 [&_svg]:size-4" style={{ color: innerSt.color }} aria-label={inner.status}>{STATUS_ICON[inner.status ?? ""] ?? STATUS_ICON.pending}</span>}
        </button>
      ) : (
        <div className="absolute inset-x-3 bottom-3 grid h-[64px] place-items-center rounded-lg border border-dashed border-[var(--line-strong)] text-[12px] text-[var(--muted)]">Settings hidden</div>
      )}
      <Handle type="source" id="out" position={Position.Right} isConnectable={!readOnly} className={HANDLE} style={{ borderColor: hue }} />
    </div>
  );
}

const nodeTypes = { task: TaskNodeView, for_each: ForEachNodeView };

/** Search box plus grouped list of the task types the backend can run. */
function AddTaskMenu({ anchorRef, open, onClose, onPick }: {
  anchorRef: React.RefObject<HTMLElement | null>; open: boolean; onClose: () => void; onPick: (t: TaskType) => void;
}) {
  const [q, setQ] = useState("");
  const shown = TASK_TYPES.filter((t) => `${t.label} ${t.description}`.toLowerCase().includes(q.trim().toLowerCase()));
  const groups = [...new Set(shown.map((t) => t.group))];
  return (
    <Popover anchorRef={anchorRef} open={open} onClose={() => { setQ(""); onClose(); }} className="max-h-[460px] w-[400px] overflow-auto">
      <div className="sticky top-0 z-[1] border-b border-[var(--divider)] bg-[var(--raised)] p-3">
        <div className="mb-3 flex items-center font-semibold">Add task</div>
        <SearchInput autoFocus value={q} onValueChange={setQ} placeholder="Search task types" aria-label="Search task types" wrapperClassName="w-full" />
      </div>
      <div className="p-1">
        {groups.map((g) => (
          <div key={g}>
            <div className="px-2.5 pb-1 pt-3 text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--muted)]">{g}</div>
            {shown.filter((t) => t.group === g).map((t) => (
              <button key={t.type} type="button" onClick={() => { setQ(""); onPick(t.type); onClose(); }}
                className="flex w-full cursor-pointer items-center gap-3 rounded-md px-2.5 py-2 text-left hover:bg-[var(--hover)] focus-visible:bg-[var(--hover)] focus-visible:outline-none">
                <IconTile icon={t.icon} hue={t.hue} />
                <span className="min-w-0">
                  <span className="block font-semibold">{t.label}</span>
                  <span className="block text-[12px] text-[var(--muted)]">{t.description}</span>
                </span>
              </button>
            ))}
          </div>
        ))}
        {shown.length === 0 && <div className="p-4 text-[var(--muted)]">No task type matches.</div>}
      </div>
    </Popover>
  );
}

/** Task types offered on the empty canvas before the full menu. */
const QUICK_START: TaskType[] = ["sql", "notebook", "python", "dbt"];

type Props = {
  tasks: CanvasTask[];
  selected: string | null;
  /** The task a for each node repeats is selected rather than the node itself. */
  selectedInner?: boolean;
  /** `inner` is true when the click landed on the task inside a for each node. */
  onSelect: (key: string | null, inner?: boolean) => void;
  /** Run graph: no editing, tasks are colored by status. */
  readOnly?: boolean;
  onMove?: (positions: Record<string, Pos>) => void;
  onConnect?: (source: string, target: string, outcome: "true" | "false" | null) => void;
  onDisconnect?: (source: string, target: string) => void;
  onDeleteTask?: (key: string) => void;
  onCloneTask?: (key: string) => void;
  onAddTask?: (type: TaskType) => void;
  onAutoLayout?: (positions: Record<string, Pos>) => void;
};

function Canvas({ tasks, selected, selectedInner = false, onSelect, readOnly = false, onMove, onConnect, onDisconnect, onDeleteTask, onCloneTask, onAddTask, onAutoLayout }: Props) {
  const flow = useReactFlow();
  const [menu, setMenu] = useState(false);
  const [edgeSel, setEdgeSel] = useState<string | null>(null);
  const addRef = useRef<HTMLDivElement>(null);
  const emptyAddRef = useRef<HTMLDivElement>(null);
  const structure = tasks.map((t) => `${t.key}:${t.depends_on.join(",")}:${t.forEach ? "loop" : ""}`).join("|");
  const laid = useMemo(() => autoLayout(tasks), [structure]); // eslint-disable-line react-hooks/exhaustive-deps

  const build = (): TaskNode[] => tasks.map((t) => ({
    id: t.key, type: t.forEach ? "for_each" : "task", position: t.position ?? laid[t.key], selected: t.key === selected, draggable: !readOnly,
    data: {
      task: t, readOnly, innerSelected: selectedInner && t.key === selected, onClone: () => onCloneTask?.(t.key), onDelete: () => onDeleteTask?.(t.key),
      onSelectInner: readOnly ? undefined : () => { setEdgeSel(null); onSelect(t.key, true); },
    },
  }));
  const [nodes, setNodes] = useState<TaskNode[]>(build);
  const dragging = useRef(false);
  const signature = JSON.stringify([tasks, selected, selectedInner]);
  useEffect(() => {
    if (!dragging.current) setNodes(build());
  }, [signature, laid]); // eslint-disable-line react-hooks/exhaustive-deps

  // Fit the view when the set of tasks changes (first load, add, delete); nodes need a moment to be measured.
  const keys = tasks.map((t) => t.key).join("|");
  const measured = useNodesInitialized();
  useEffect(() => {
    if (!measured) return;
    const id = setTimeout(() => flow.fitView({ padding: FIT_PADDING, maxZoom: 1, duration: 200 }), 100);
    return () => clearTimeout(id);
  }, [keys, flow, measured]);

  // The panel under the graph opens and closes, which resizes the canvas: keep the graph in view.
  const wrapRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const ro = new ResizeObserver(() => { clearTimeout(timer); timer = setTimeout(() => flow.fitView({ padding: FIT_PADDING, maxZoom: 1, duration: 150 }), 120); });
    ro.observe(el);
    return () => { ro.disconnect(); clearTimeout(timer); };
  }, [flow]);

  const edges: Edge[] = useMemo(() => tasks.flatMap((t) => t.depends_on.filter((d) => tasks.some((o) => o.key === d)).map((d) => {
    const outcome = t.outcomes[d];
    const id = `${d}->${t.key}`;
    const from = tasks.find((o) => o.key === d);
    const on = id === edgeSel;
    const color = on ? "var(--accent)" : from?.status ? statusOf(from.status).color : outcome === "false" ? "var(--warn)" : outcome === "true" ? "var(--ok)" : "var(--muted)";
    return {
      id, source: d, target: t.key, sourceHandle: outcome ?? (from?.type === "if_else" ? "true" : "out"), targetHandle: "in",
      type: "default", label: outcome, selectable: !readOnly, focusable: !readOnly, selected: on, animated: from?.status === "running" || t.status === "running",
      labelStyle: { fill: outcome === "false" ? "var(--warn)" : "var(--ok)", fontSize: 11, fontWeight: 600 }, labelBgStyle: { fill: "var(--bg)" },
      style: { stroke: color, strokeWidth: on ? 2.5 : 1.75, opacity: on || !from?.status || from.status === "success" || from.status === "failed" || from.status === "running" ? 1 : 0.5 },
      markerEnd: { type: MarkerType.ArrowClosed, color },
    };
  })), [tasks, readOnly, edgeSel]);

  const valid = useCallback((c: Connection | Edge) => {
    if (!c.source || !c.target || c.source === c.target) return false;
    if (tasks.some((t) => t.key === c.target && t.depends_on.includes(c.source as string))) return false;
    // A cycle would form when the new upstream task already depends on the new downstream one.
    return !descendants(tasks.map((t) => ({ task_key: t.key, depends_on: t.depends_on }) as Task), c.target).includes(c.source);
  }, [tasks]);

  const onNodesChange = useCallback((changes: NodeChange<TaskNode>[]) => {
    for (const c of changes) if (c.type === "position") dragging.current = c.dragging === true;
    setNodes((ns) => applyNodeChanges(changes, ns));
  }, []);

  const addLabel = tasks.length === 0 ? "More task types" : "Add task";
  const chosenEdge = edgeSel ? edges.find((e) => e.id === edgeSel) : undefined;

  return (
    <div ref={wrapRef} className="relative h-full w-full" style={{ "--xy-background-color": "var(--bg)", "--xy-node-border-radius": "12px", "--xy-edge-stroke": "var(--muted)", "--xy-attribution-background-color": "transparent" } as React.CSSProperties}>
      <ReactFlow<TaskNode>
        nodes={nodes} edges={edges} nodeTypes={nodeTypes} proOptions={{ hideAttribution: true }}
        minZoom={0.2} maxZoom={1.5} fitView fitViewOptions={{ padding: FIT_PADDING, maxZoom: 1 }}
        nodesDraggable={!readOnly} nodesConnectable={!readOnly} elementsSelectable
        deleteKeyCode={readOnly ? null : ["Backspace", "Delete"]} zoomOnDoubleClick={false}
        onNodesChange={onNodesChange} isValidConnection={valid}
        onNodeClick={(_, n) => { setEdgeSel(null); onSelect(n.id); }} onPaneClick={() => { setEdgeSel(null); onSelect(null); }}
        onEdgeClick={(_, e) => { if (!readOnly) setEdgeSel(e.id); }}
        onNodeDragStop={(_, n) => { dragging.current = false; onMove?.({ [n.id]: { x: Math.round(n.position.x), y: Math.round(n.position.y) } }); }}
        onConnect={(c) => onConnect?.(c.source, c.target, c.sourceHandle === "true" || c.sourceHandle === "false" ? c.sourceHandle : null)}
        onConnectEnd={(_, s) => { if (s.toNode && s.isValid === false && s.fromNode && s.toNode.id !== s.fromNode.id) toast.error(descendantsMsg(tasks, s.fromNode.id, s.toNode.id)); }}
        onBeforeDelete={async ({ nodes: ns, edges: es }) => {
          if (ns.length) { onDeleteTask?.(ns[0].id); return { nodes: [], edges: [] }; }
          return { nodes: [], edges: es };
        }}
        onEdgesDelete={(es) => { setEdgeSel(null); es.forEach((e) => onDisconnect?.(e.source, e.target)); }}>
        <Background variant={BackgroundVariant.Dots} gap={16} size={1.2} color="var(--line-strong)" />
        {!readOnly && onAddTask && (
          <Panel position="top-left">
            <div ref={addRef} className={cx(tasks.length === 0 && "invisible")}>
              <Button variant="primary" icon={<Plus />} onClick={() => setMenu((m) => !m)}>{addLabel}</Button>
            </div>
          </Panel>
        )}
        {chosenEdge && (
          <Panel position="top-right">
            <div className="ls-glass flex items-center gap-3 rounded-lg border border-[var(--line-strong)] py-1 pl-3 pr-1 shadow-[var(--shadow-menu)]">
              <span className="text-[12px] text-[var(--muted)]">Dependency {chosenEdge.source} to {chosenEdge.target}</span>
              <Button size="sm" variant="danger" icon={<Link2Off />} onClick={() => { setEdgeSel(null); onDisconnect?.(chosenEdge.source, chosenEdge.target); }}>Remove</Button>
            </div>
          </Panel>
        )}
        <Panel position="bottom-right" className="!m-3">
          <div className="ls-glass flex flex-col overflow-hidden rounded-lg border border-[var(--line-strong)] shadow-[var(--shadow-card)]">
            <IconButton label="Zoom in" icon={<ZoomIn />} onClick={() => flow.zoomIn({ duration: 150 })} className="rounded-none" />
            <IconButton label="Zoom out" icon={<ZoomOut />} onClick={() => flow.zoomOut({ duration: 150 })} className="rounded-none" />
            <IconButton label="Fit to view" icon={<Maximize2 />} onClick={() => flow.fitView({ padding: FIT_PADDING, maxZoom: 1, duration: 200 })} className="rounded-none" />
            {!readOnly && <IconButton label="Auto-layout" icon={<LayoutGrid />} disabled={tasks.length < 2}
              onClick={() => { onAutoLayout?.(autoLayout(tasks)); setTimeout(() => flow.fitView({ padding: FIT_PADDING, maxZoom: 1, duration: 200 }), 120); }} className="rounded-none" />}
          </div>
        </Panel>
      </ReactFlow>
      {!readOnly && onAddTask && tasks.length === 0 && (
        <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center gap-4 px-6">
          <EmptyArt kind="list" size={72} />
          <div className="text-center">
            <h2 className="text-[18px] font-semibold leading-6">Add your first task</h2>
            <p className="mt-1 text-[var(--muted)]">Tasks run in the order you connect them. Pick a type to start.</p>
          </div>
          <div className="pointer-events-auto grid w-[460px] max-w-full grid-cols-2 gap-2">
            {QUICK_START.map((type) => {
              const t = taskTypeInfo(type);
              return (
                <button key={type} type="button" onClick={() => onAddTask?.(type)}
                  className="flex cursor-pointer items-center gap-3 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-2.5 text-left transition-colors hover:border-[var(--line-strong)] hover:bg-[var(--surface-3)]">
                  <IconTile icon={t.icon} hue={t.hue} />
                  <span className="min-w-0"><span className="block font-semibold">{t.label}</span><span className="block truncate text-[12px] text-[var(--muted)]">{t.description}</span></span>
                </button>
              );
            })}
          </div>
          <div ref={emptyAddRef} className="pointer-events-auto">
            <Button icon={<Plus />} onClick={() => setMenu((m) => !m)}>{addLabel}</Button>
          </div>
        </div>
      )}
      <AddTaskMenu anchorRef={tasks.length === 0 ? emptyAddRef : addRef} open={menu} onClose={() => setMenu(false)} onPick={(t) => onAddTask?.(t)} />
    </div>
  );
}

function descendantsMsg(tasks: CanvasTask[], from: string, to: string) {
  const dup = tasks.find((t) => t.key === to)?.depends_on.includes(from);
  return dup ? `'${to}' already depends on '${from}'.` : `Cannot connect '${from}' to '${to}': that would create a dependency cycle.`;
}

export function TaskCanvas(props: Props) {
  return (
    <ReactFlowProvider>
      <Canvas {...props} />
    </ReactFlowProvider>
  );
}
