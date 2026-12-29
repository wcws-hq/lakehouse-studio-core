// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { Graph as Dagre, layout as dagreLayout } from "@dagrejs/dagre";
import { ReactFlowProvider, useReactFlow } from "@xyflow/react";
import {
  ChevronDown, ChevronLeft, CircleCheck, Copy, Download, EllipsisVertical, FolderTree, Info, Keyboard, Maximize, Network, Play, Redo2, Save, Settings2, Shapes,
  Star, Table2, Trash2, Undo2, ZoomIn, ZoomOut, History as HistoryIcon, Eye,
} from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, EmptyState, IconButton, Menu, Spinner, toast } from "@/components/shell";
import { ErrorBox } from "@/components/catalog/ui";
import { ShortcutRow } from "@/components/help/ShortcutsHost";
import { SHORTCUT_GROUPS } from "@/components/help/shortcuts";
import { ConfirmDialog } from "@/components/jobs/extra";
import ConfigPanel from "./ConfigPanel";
import BottomPanel, { PANEL_MIN, type PanelState, type PreviewData, type PreviewTab } from "./BottomPanel";
import FlowCanvas, { wouldCycle, type NodeSeed } from "./FlowCanvas";
import LeftPanel, { type LeftTab } from "./LeftPanel";
import { EmptyConfigure, FlowDetails, RightShell, RunResults, type RightTab } from "./RightPanel";
import { useGraph } from "./useGraph";
import {
  DEF, defaultConfig, downloadFlow, newId, semanticKey, stripGraph,
  type Analysis, type Cfg, type Flow, type FlowRun, type Graph, type PNode,
} from "./types";

type SaveResult = { schema: string; table: string; kind: string; row_count: number; catalog: string | null };
type ExportResult = { model: string; files: string[]; sql: string; command: string; declared_sources: string[]; schema_note: string | null };

const NODE_W = 224;
const NODE_H = 48;
const LIMITS = [100, 500, 1000];
/** Narrowest editor row (px) that fits both side panels and still leaves the canvas about 460px; below it one side panel is open at a time. */
const SIDE_BOTH_MIN = 1180;
const PREP_SHORTCUTS = SHORTCUT_GROUPS.find((g) => g.id === "prep");

function autoLayout(g: Graph): Graph {
  const d = new Dagre();
  d.setGraph({ rankdir: "LR", nodesep: 36, ranksep: 90, marginx: 30, marginy: 30 });
  d.setDefaultEdgeLabel(() => ({}));
  for (const n of g.nodes) d.setNode(n.id, { width: n.measured?.width ?? NODE_W, height: n.measured?.height ?? NODE_H });
  for (const e of g.edges) d.setEdge(e.source, e.target);
  dagreLayout(d);
  return { ...g, nodes: g.nodes.map((n) => { const p = d.node(n.id); return { ...n, position: { x: Math.round(p.x - (n.measured?.width ?? NODE_W) / 2), y: Math.round(p.y - (n.measured?.height ?? NODE_H) / 2) } }; }) };
}

/** Flows saved through the API may lack labels, edge ids or node positions, or hold edges to steps that do not exist. Fill them in, drop the dangling edges, and lay nodes out when any position is missing. */
function placed(g: Graph): Graph {
  const ids = new Set(g.nodes.map((n) => n.id));
  const filled: Graph = {
    nodes: g.nodes.map((n) => ({ ...n, label: n.label || DEF[n.type].label, config: n.config ?? {} })),
    edges: g.edges.filter((e) => ids.has(e.source) && ids.has(e.target)).map((e) => ({ ...e, id: e.id || `e_${e.source}_${e.target}_${e.handle ?? "in"}` })),
  };
  return filled.nodes.every((n) => n.position && Number.isFinite(n.position.x) && Number.isFinite(n.position.y)) ? filled : autoLayout(filled);
}

export default function PrepEditor() {
  const id = Number(useParams<{ id: string }>().id);
  const [flow, setFlow] = useState<Flow | null>(null);
  const [error, setError] = useState<string | null>(null);
  const valid = Number.isInteger(id) && id > 0;
  useEffect(() => {
    if (!valid) return;
    let alive = true;
    api<Flow>(`/api/prep/flows/${id}`).then((f) => alive && setFlow(f)).catch((e: Error) => alive && setError(e.message));
    return () => { alive = false; setFlow(null); setError(null); };
  }, [id, valid]);
  if (error || !valid) return (
    <div className="px-8 py-6">
      <EmptyState art="search" title="This flow could not be opened" description={error ?? "There is no flow with that id."} action={<Button href="/prep">Back to flows</Button>} />
    </div>
  );
  if (!flow) return <div className="flex items-center gap-2 px-8 py-6 text-[var(--muted)]"><Spinner />Loading flow</div>;
  return <ReactFlowProvider><Editor key={flow.id} flow={flow} /></ReactFlowProvider>;
}

function Editor({ flow }: { flow: Flow }) {
  const router = useRouter();
  const rf = useReactFlow();
  const { graph, set, checkpoint, undo, redo, canUndo, canRedo } = useGraph(placed(flow.graph));
  const [name, setName] = useState(flow.name);
  const [engine, setEngine] = useState(flow.engine);
  const [favorite, setFavorite] = useState(flow.favorite);
  const [savedKey, setSavedKey] = useState(() => JSON.stringify([flow.name, flow.engine, stripGraph(placed(flow.graph))]));
  const [savedName, setSavedName] = useState(flow.name);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [analysis, setAnalysis] = useState<{ key: string; nodes: Analysis } | null>(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [leftTab, setLeftTab] = useState<LeftTab | null>("operators");
  const [rightTab, setRightTab] = useState<RightTab | null>(null);
  const [panel, setPanel] = useState<PanelState>(flow.graph.nodes.length ? "open" : "collapsed");
  const [panelHeight, setPanelHeight] = useState(300);
  const [tab, setTab] = useState<PreviewTab>("data");
  const [limit, setLimit] = useState(1000);
  const [preview, setPreview] = useState<{ key: string; data?: PreviewData; error?: string } | null>(null);
  const [sqlText, setSqlText] = useState<{ key: string; sql?: string; error?: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [fitSignal, setFitSignal] = useState(0);
  const [busy, setBusy] = useState<null | "save" | "export">(null);
  const [saved, setSaved] = useState<SaveResult | null>(null);
  const [exported, setExported] = useState<ExportResult | null>(null);
  const [lastRun, setLastRun] = useState<FlowRun | null>(flow.last_run);
  const [running, setRunning] = useState(false);
  const [shortcuts, setShortcuts] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const nameInput = useRef<HTMLInputElement>(null);
  const rowRef = useRef<HTMLDivElement>(null);
  const [rowW, setRowW] = useState(0);
  const roomForBoth = rowW === 0 || rowW >= SIDE_BOTH_MIN;
  // Below SIDE_BOTH_MIN the Configure side wins: an open palette stays remembered but is hidden until the right panel closes.
  const leftShown = roomForBoth || rightTab === null ? leftTab : null;
  useEffect(() => {
    const el = rowRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setRowW(e.contentRect.width));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const key = useMemo(() => semanticKey(graph, engine), [graph, engine]);
  const currentKey = JSON.stringify([name, engine, stripGraph(graph)]);
  const dirty = currentKey !== savedKey;
  const nodes: Analysis | null = graph.nodes.length === 0 ? {} : analysis?.key === key ? analysis.nodes : null;
  const stale = analysis?.nodes ?? {};
  const selected = graph.nodes.find((n) => n.id === selectedId) ?? null;
  const errorCount = nodes ? Object.values(nodes).filter((n) => n.error).length : 0;
  const outputCount = graph.nodes.filter((n) => n.type === "output").length;

  // ----- analysis: column lists and per node errors, from the engine -----
  useEffect(() => {
    if (graph.nodes.length === 0) return;
    let alive = true;
    const t = setTimeout(() => {
      setAnalyzing(true);
      api<{ nodes: Analysis }>("/api/prep/analyze", { method: "POST", body: JSON.stringify({ engine, graph: stripGraph(graph) }), quiet: true })
        .then((r) => alive && (setAnalysis({ key, nodes: r.nodes }), setError(null)))
        .catch((e: Error) => alive && setError(e.message))
        .finally(() => alive && setAnalyzing(false));
    }, 450);
    return () => { alive = false; clearTimeout(t); };
    // graph is covered by key
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  // ----- bottom panel: data preview and SQL of the selected step, or of the Output step when nothing is selected -----
  const targetNode = selected ?? graph.nodes.find((n) => n.type === "output") ?? null;
  const targetError = targetNode ? nodes?.[targetNode.id]?.error ?? null : null;
  const panelKey = targetNode ? `${key}|${targetNode.id}|${limit}` : null;
  useEffect(() => {
    if (panel !== "open" || !targetNode || !nodes || tab === "columns" || targetError) return;
    let alive = true;
    const body = JSON.stringify({ engine, graph: stripGraph(graph), node_id: targetNode.id, limit });
    const t = setTimeout(() => {
      if (tab === "data") {
        api<PreviewData>("/api/prep/preview", { method: "POST", body, quiet: true }).then((d) => alive && setPreview({ key: panelKey!, data: d })).catch((e: Error) => alive && setPreview({ key: panelKey!, error: e.message }));
      } else {
        api<{ sql: string }>("/api/prep/sql", { method: "POST", body, quiet: true }).then((d) => alive && setSqlText({ key: panelKey!, sql: d.sql })).catch((e: Error) => alive && setSqlText({ key: panelKey!, error: e.message }));
      }
    }, 150);
    return () => { alive = false; clearTimeout(t); };
    // graph and engine are covered by panelKey
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [panelKey, tab, panel, !!nodes, targetError]);

  // ----- editing -----
  const patchConfig = useCallback((nid: string, patch: Cfg) => {
    set((g) => ({ ...g, nodes: g.nodes.map((n) => (n.id === nid ? { ...n, config: { ...n.config, ...patch } } : n)) }), { key: `cfg:${nid}` });
  }, [set]);
  const setLabel = useCallback((nid: string, label: string) => {
    set((g) => ({ ...g, nodes: g.nodes.map((n) => (n.id === nid ? { ...n, label } : n)) }), { key: `label:${nid}` });
  }, [set]);
  const removeNode = useCallback((nid: string) => {
    set((g) => ({ nodes: g.nodes.filter((n) => n.id !== nid), edges: g.edges.filter((e) => e.source !== nid && e.target !== nid) }));
    setSelectedId(null);
  }, [set]);

  function showLeft(t: LeftTab | null) {
    setLeftTab(t);
    if (t && !roomForBoth) setRightTab(null);
  }

  function select(nid: string | null) {
    setSelectedId(nid);
    if (nid) {
      if (rightTab === null) setRightTab("configure");
      setPanel((p) => (p === "closed" ? "collapsed" : p));
    }
  }

  function connect(source: string, target: string, handle: "left" | "right" | undefined) {
    set((g) => {
      const tNode = g.nodes.find((n) => n.id === target);
      if (!tNode || wouldCycle(g.edges, source, target)) return g;
      const def = DEF[tNode.type];
      let h = handle;
      if (def.inputs === "two" && !h) h = g.edges.some((e) => e.target === target && e.handle === "left") ? "right" : "left";
      const keep = g.edges.filter((e) => !(e.target === target && (def.inputs === "many" ? e.source === source : def.inputs === "two" ? e.handle === h : true)));
      return { ...g, edges: [...keep, { id: `e_${source}_${target}_${h ?? "in"}`, source, target, handle: h }] };
    });
  }

  function addNode(seed: NodeSeed, at?: { x: number; y: number }) {
    const first = graph.nodes.length === 0;
    set((g) => {
      const type = seed.type;
      const def = DEF[type];
      const nid = newId(`${type}_`, g.nodes.map((n) => n.id));
      const same = g.nodes.filter((n) => n.type === type).length;
      const anchor = selected && selected.type !== "output" && def.inputs !== "none" ? selected : null;
      const maxY = g.nodes.reduce((m, n) => Math.max(m, n.position.y), 0);
      const minX = g.nodes.reduce((m, n) => Math.min(m, n.position.x), Infinity);
      const position = at ?? (anchor ? { x: anchor.position.x + 290, y: anchor.position.y + g.edges.filter((e) => e.source === anchor.id).length * 90 }
        : g.nodes.length === 0 ? { x: 80, y: 120 } : { x: Number.isFinite(minX) ? minX : 80, y: maxY + 90 });
      const label = seed.label ?? (same === 0 ? def.label : `${def.label} ${same + 1}`);
      const node: PNode = { id: nid, type, label, position, config: { ...defaultConfig(type), ...seed.config } };
      const edges = anchor && !at ? [...g.edges, { id: `e_${anchor.id}_${nid}_${def.inputs === "two" ? "left" : "in"}`, source: anchor.id, target: nid, handle: def.inputs === "two" ? ("left" as const) : undefined }] : g.edges;
      setSelectedId(nid);
      return { nodes: [...g.nodes, node], edges };
    });
    if (rightTab === null && (roomForBoth || leftTab === null)) setRightTab("configure");
    setPanel((p) => (p === "closed" ? "collapsed" : p === "collapsed" && first ? "open" : p));
    if (first) setFitSignal((n) => n + 1);
  }

  function duplicateNode() {
    if (!selected) return;
    set((g) => {
      const nid = newId(`${selected.type}_`, g.nodes.map((n) => n.id));
      const copy: PNode = { id: nid, type: selected.type, label: `${selected.label} copy`, position: { x: selected.position.x + 40, y: selected.position.y + 70 }, config: structuredClone(selected.config) };
      setSelectedId(nid);
      return { ...g, nodes: [...g.nodes, copy] };
    });
  }

  function doAutoLayout() {
    set((g) => autoLayout(g));
    setFitSignal((n) => n + 1);
  }

  async function save() {
    if (saving) return;
    setSaving(true);
    try {
      const keep = name.trim() || savedName;
      await api(`/api/prep/flows/${flow.id}`, { method: "PUT", body: JSON.stringify({ name: keep, engine, graph: stripGraph(graph) }) });
      if (!name.trim()) setName(savedName);
      setSavedName(keep);
      setSavedKey(JSON.stringify([keep, engine, stripGraph(graph)]));
      toast.success("Flow saved");
    } catch (e) { toast.error(e); }
    finally { setSaving(false); }
  }

  async function toggleFavorite() {
    const next = !favorite;
    setFavorite(next);
    try { await api(`/api/prep/flows/${flow.id}`, { method: "PATCH", body: JSON.stringify({ favorite: next }) }); toast.success(next ? "Added to favorites" : "Removed from favorites"); }
    catch (e) { setFavorite(!next); toast.error(e); }
  }

  async function duplicateFlow() {
    try {
      if (dirty) await save();
      const d = await api<{ id: number }>(`/api/prep/flows/${flow.id}/duplicate`, { method: "POST" });
      toast.success(`Duplicated ${name.trim() || savedName}`);
      router.push(`/prep/${d.id}`);
    } catch (e) { toast.error(e); }
  }

  // ----- run and output actions -----
  async function runAll() {
    if (running) return;
    setRunning(true); setRightTab("runs");
    try {
      const run = await api<FlowRun>("/api/prep/run", { method: "POST", body: JSON.stringify({ engine, graph: stripGraph(graph), flow_id: flow.id }) });
      setLastRun(run);
      if (run.status === "success") toast.success("Flow run finished");
      else toast.error("Flow run failed", { description: "Open Run results for the failing step" });
    }
    catch (e) { toast.error(e); }
    finally { setRunning(false); }
  }
  async function saveOutput(nid: string) {
    setBusy("save");
    try { setSaved(await api<SaveResult>("/api/prep/save", { method: "POST", body: JSON.stringify({ engine, graph: stripGraph(graph), node_id: nid }) })); }
    catch (e) { toast.error(e); }
    finally { setBusy(null); }
  }
  async function exportDbt(nid: string) {
    setBusy("export");
    try { setExported(await api<ExportResult>("/api/prep/export-dbt", { method: "POST", body: JSON.stringify({ engine, graph: stripGraph(graph), node_id: nid, flow_id: flow.id, flow_name: name })})); }
    catch (e) { toast.error(e); }
    finally { setBusy(null); }
  }

  // ----- keyboard and leave guard -----
  const actions = useRef({ save, runAll, duplicateNode, removeNode, selectedId });
  useEffect(() => { actions.current = { save, runAll, duplicateNode, removeNode, selectedId }; });
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.metaKey || e.ctrlKey;
      const el = e.target instanceof HTMLElement ? e.target : null;
      const typing = !!el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable);
      const k = e.key.toLowerCase();
      if (mod && k === "s") { e.preventDefault(); void actions.current.save(); }
      else if (mod && e.key === "Enter") { e.preventDefault(); void actions.current.runAll(); }
      else if (typing) return;
      else if (mod && k === "z") { e.preventDefault(); if (e.shiftKey) redo(); else undo(); }
      else if (mod && k === "d") { e.preventDefault(); actions.current.duplicateNode(); }
      else if (mod && e.key === "0") { e.preventDefault(); setFitSignal((n) => n + 1); }
      else if (e.key === "Escape") setSelectedId(null);
      else if ((e.key === "Delete" || e.key === "Backspace") && actions.current.selectedId && !el?.closest(".react-flow")) { e.preventDefault(); actions.current.removeNode(actions.current.selectedId); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [undo, redo]);
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const selAnalysis = selected ? (nodes ?? stale)[selected.id] : undefined;
  const previewNow = preview && preview.key === panelKey ? preview : null;
  const sqlNow = sqlText && sqlText.key === panelKey ? sqlText : null;
  const target = targetNode ? `${targetNode.label}${selected ? "" : " (output)"}` : null;
  const railBtn = (label: string, icon: React.ReactNode, on: boolean, click: () => void) => <IconButton label={label} icon={icon} active={on} onClick={click} className="size-8" />;
  const toggleLeft = (t: LeftTab) => showLeft(leftShown === t ? null : t);
  const toggleRight = (t: RightTab) => setRightTab(rightTab === t ? null : t);
  const tool = "!size-6 [&_svg]:!size-[15px]";

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-10 shrink-0 items-center gap-2 border-b border-[var(--divider)] px-3">
        <Link href="/prep" className="inline-flex items-center gap-1 text-[var(--muted)] hover:text-[var(--text)]"><ChevronLeft size={16} />Visual Data Prep</Link>
        <span className="text-[var(--faint)]">/</span>
        <input ref={nameInput} aria-label="Flow name" value={name} onChange={(e) => setName(e.target.value)} maxLength={80} size={Math.max(12, Math.min(48, name.length + 2))}
          className="h-7 rounded border border-transparent bg-transparent px-2 font-semibold outline-none hover:border-[var(--control-border)] focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--ring)]" />
        <div className="ml-auto flex items-center gap-3">
          {analyzing ? <span className="flex items-center gap-1.5 text-[var(--muted)]"><Spinner size={14} />Checking</span>
            : errorCount > 0 ? <Badge tone="err" dot>{errorCount} step{errorCount === 1 ? "" : "s"} with errors</Badge>
            : graph.nodes.length > 0 ? <Badge tone="ok" dot>No errors</Badge> : null}
          <span className="text-[12px] text-[var(--muted)]">{saving ? "Saving..." : dirty ? "Unsaved changes" : "Saved"}</span>
          <Button variant="primary" size="sm" icon={<Save />} disabled={!dirty} loading={saving} onClick={() => void save()}>Save</Button>
        </div>
      </div>

      <div className="flex h-10 shrink-0 items-center gap-1 border-b border-[var(--divider)] px-3">
        <Menu trigger={<Button size="sm" iconRight={<ChevronDown />}>Preview: first {limit.toLocaleString()} rows</Button>}
          items={LIMITS.map((n) => ({ label: `First ${n.toLocaleString()} rows`, onSelect: () => setLimit(n), trailing: n === limit ? <CircleCheck size={14} /> : undefined }))} />
        <span className="mx-1 h-4 w-px bg-[var(--divider)]" />
        <IconButton size="sm" className={tool} label="Undo (Cmd+Z)" icon={<Undo2 />} disabled={!canUndo} onClick={undo} />
        <IconButton size="sm" className={tool} label="Redo (Shift+Cmd+Z)" icon={<Redo2 />} disabled={!canRedo} onClick={redo} />
        <span className="mx-1 h-4 w-px bg-[var(--divider)]" />
        <IconButton size="sm" className={tool} label="Fit to window (Cmd+0)" icon={<Maximize />} disabled={graph.nodes.length === 0} onClick={() => setFitSignal((n) => n + 1)} />
        <IconButton size="sm" className={tool} label="Zoom in" icon={<ZoomIn />} onClick={() => void rf.zoomIn({ duration: 150 })} />
        <IconButton size="sm" className={tool} label="Zoom out" icon={<ZoomOut />} onClick={() => void rf.zoomOut({ duration: 150 })} />
        <IconButton size="sm" className={tool} label="Arrange steps" icon={<Network />} disabled={graph.nodes.length === 0} onClick={doAutoLayout} />
        <IconButton size="sm" className={tool} label={favorite ? "Remove from favorites" : "Add to favorites"} icon={<Star className={favorite ? "fill-[var(--warn)] text-[var(--warn)]" : ""} />} onClick={() => void toggleFavorite()} />
        <div className="ml-auto flex items-center gap-2">
          <Menu align="end" trigger={<IconButton size="sm" className={tool} label="More actions" icon={<EllipsisVertical />} />}
            items={[
              { label: "Rename", onSelect: () => nameInput.current?.select() },
              { label: "Duplicate flow", icon: <Copy />, onSelect: () => void duplicateFlow() },
              { label: "Export as file", icon: <Download />, onSelect: () => { downloadFlow({ name, engine, graph: stripGraph(graph) }); toast.success(`Exported ${name}`); } },
              { label: "Show preview", icon: <Eye />, disabled: panel === "open", onSelect: () => setPanel("open") },
              { label: "Keyboard shortcuts", icon: <Keyboard />, onSelect: () => setShortcuts(true) },
              { type: "separator" },
              { label: "Delete flow", icon: <Trash2 />, danger: true, onSelect: () => setDeleting(true) },
            ]} />
          <Button size="sm" icon={running ? undefined : <Play />} loading={running} disabled={outputCount === 0 || errorCount > 0 || analyzing} onClick={() => void runAll()}
            title={outputCount === 0 ? "Add an Output step to run this flow" : errorCount > 0 ? "Fix the steps with errors first" : "Save every Output step as a table or view (Cmd+Enter)"}>Run all</Button>
        </div>
      </div>
      {error && <div className="mx-3 mt-2"><ErrorBox key={error} message={error} /></div>}

      <div ref={rowRef} className="flex min-h-0 flex-1">
        <div className="flex w-10 shrink-0 flex-col items-center gap-1 border-r border-[var(--divider)] py-2">
          {railBtn("Operators", <Shapes />, leftShown === "operators", () => toggleLeft("operators"))}
          {railBtn("Tables", <Table2 />, leftShown === "tables", () => toggleLeft("tables"))}
        </div>
        {leftShown && <LeftPanel tab={leftShown} engine={engine} onAdd={(s) => addNode(s)} onClose={() => setLeftTab(null)} />}

        <div className="flex min-w-0 flex-1 flex-col">
          <div className="relative flex min-h-0 flex-1">
            {graph.nodes.length === 0 && (
              <div className="pointer-events-none absolute inset-0 z-10 flex flex-col items-center justify-center px-6 text-center">
                <EmptyState art="data" title="Getting started" className="py-0"
                  description="Prepare and transform data without code. Pick a table to read from, add steps to shape it, then save the result as a table, a view or a dbt model."
                  action={
                    <div className="pointer-events-auto flex gap-2">
                      <Button icon={<Table2 />} onClick={() => showLeft("tables")}>Browse tables</Button>
                      <Button variant="primary" icon={<FolderTree />} onClick={() => addNode({ type: "source" })}>Add a source</Button>
                    </div>
                  } />
              </div>
            )}
            <FlowCanvas graph={graph} analysis={nodes ?? stale} checking={analyzing} selectedId={selectedId} onSelect={select} fitSignal={fitSignal}
              onChange={(u, history) => set(u, { history })} onDragStart={checkpoint} onConnect={connect} onDropNode={(s, at) => addNode(s, at)} />
          </div>
          <BottomPanel state={panel} height={panelHeight} onHeight={(h) => setPanelHeight(Math.max(PANEL_MIN, h))} onState={setPanel} tab={tab} onTab={setTab} target={target} limit={limit}
            columns={targetNode ? (nodes ?? stale)[targetNode.id]?.columns ?? [] : []} error={targetError} preview={previewNow?.data ?? null} previewError={previewNow?.error ?? null}
            sql={sqlNow?.sql ?? null} sqlError={sqlNow?.error ?? null} engine={engine} onOpenSql={(sql) => router.push(`/sql?query=${encodeURIComponent(sql)}`)} />
        </div>

        {rightTab && (
          <RightShell tab={rightTab} onClose={() => setRightTab(null)}>
            {rightTab === "configure" && (selected ? (
              <ConfigPanel node={selected} analysis={selAnalysis} graph={stripGraph(graph)} engine={engine} onConfig={patchConfig} onLabel={setLabel} onDelete={removeNode}>
                {selected.type === "output" && (
                  <div className="space-y-2 border-t border-[var(--divider)] pt-4">
                    <Button variant="primary" className="w-full" disabled={busy !== null || !!selAnalysis?.error || !selected.config.table} loading={busy === "save"} onClick={() => void saveOutput(selected.id)}>
                      Save as {selected.config.materialization === "view" ? "view" : "table"}
                    </Button>
                    <Button className="w-full" disabled={busy !== null || !!selAnalysis?.error || !selected.config.table} loading={busy === "export"} onClick={() => void exportDbt(selected.id)}>Export as dbt model</Button>
                    <p className="text-[12px] text-[var(--muted)]">Saving replaces an existing table or view with this name. Exporting writes a model under backend/dbt_project/models/prep.</p>
                  </div>
                )}
              </ConfigPanel>
            ) : <EmptyConfigure onClose={() => setRightTab(null)} />)}
            {rightTab === "details" && <FlowDetails flow={flow} engine={engine} onEngine={setEngine} steps={graph.nodes.length} onShortcuts={() => setShortcuts(true)} />}
            {rightTab === "runs" && <RunResults run={lastRun} running={running} />}
          </RightShell>
        )}
        <div className="flex w-10 shrink-0 flex-col items-center gap-1 border-l border-[var(--divider)] py-2">
          {railBtn("Configure", <Settings2 />, rightTab === "configure", () => toggleRight("configure"))}
          {railBtn("Flow details", <Info />, rightTab === "details", () => toggleRight("details"))}
          {railBtn("Run results", <HistoryIcon />, rightTab === "runs", () => toggleRight("runs"))}
        </div>
      </div>

      {saved && (
        <Dialog title={saved.kind === "view" ? "View saved" : "Table saved"} onClose={() => setSaved(null)}
          footer={<>
            {saved.catalog && <Button variant="primary" href={`/catalog?obj=${saved.catalog}/${saved.schema}/${saved.table}`}>Open in Catalog</Button>}
            {engine === "duckdb" && <Button onClick={() => router.push(`/sql?query=${encodeURIComponent(`select * from "${saved.schema}"."${saved.table}" limit 100`)}`)}>Query in SQL Editor</Button>}
            <Button variant="ghost" onClick={() => setSaved(null)}>Close</Button>
          </>}>
          <p><span className="mono">{saved.schema}.{saved.table}</span> now has {saved.row_count.toLocaleString()} rows.</p>
        </Dialog>
      )}
      {exported && (
        <Dialog title="Exported as a dbt model" width={640} onClose={() => setExported(null)} footer={<Button onClick={() => setExported(null)}>Close</Button>}>
          <div className="space-y-3 pb-2">
            <div>Wrote {exported.files.map((f) => <span key={f} className="mono mr-2 block">{f}</span>)}</div>
            {exported.declared_sources.length > 0 && <p>Tables dbt did not know yet were declared as sources: <span className="mono">{exported.declared_sources.join(", ")}</span>.</p>}
            {exported.schema_note && <p className="text-[var(--muted)]">{exported.schema_note}</p>}
            <div>
              <div className="mb-1 font-semibold">Build it</div>
              <pre className="mono overflow-auto rounded border border-[var(--divider)] bg-[var(--bg)] p-2 text-[12px]">{exported.command}</pre>
              <Link href="/dbt" className="mt-1 inline-block text-[var(--link)] hover:underline">Open the dbt Project page</Link>
            </div>
            <details><summary className="cursor-pointer text-[var(--muted)]">Model SQL</summary><pre className="mono mt-1 max-h-64 overflow-auto whitespace-pre-wrap text-[12px]">{exported.sql}</pre></details>
          </div>
        </Dialog>
      )}
      {shortcuts && (
        <Dialog title="Keyboard shortcuts" width={560} onClose={() => setShortcuts(false)} footer={<Button onClick={() => setShortcuts(false)}>Close</Button>}>
          {PREP_SHORTCUTS?.shortcuts.map((s) => <ShortcutRow key={`${s.label}:${s.keys.join()}`} s={s} />)}
        </Dialog>
      )}
      {deleting && (
        <ConfirmDialog title="Delete flow" message={`Delete "${savedName}"? Tables it saved and dbt model files it exported are kept.`} confirmLabel="Delete"
          onConfirm={async () => { await api(`/api/prep/flows/${flow.id}`, { method: "DELETE" }); toast.success(`Deleted ${savedName}`); setSavedKey(currentKey); router.push("/prep"); }} onCancel={() => setDeleting(false)} />
      )}
    </div>
  );
}
