// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ArrowDown, ArrowUp, GitBranch, List, RefreshCw, Search, Share2, X } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, Chip, EmptyState, HUES, IconTile, Input, PageHeader, Select, Skeleton, Table, cx, hueColor, type Column } from "@/components/shell";
import { errorMessage, timeAgo } from "@/components/workspace/ui";
import { LearnMore } from "@/components/help/LearnMore";
import { TYPE_HUE } from "../bits";
import Canvas, { type MiniNode } from "./Canvas";
import { cardHeight, columnLineage, computeLayout, edgePath, NODE_W, PAGE_ROWS, ROW_H, ROWS_TOP, visibleColumns, type CardState } from "./layout";
import NodeCard, { HANDLE_Y } from "./NodeCard";
import SidePanel from "./SidePanel";
import { KIND_ICON } from "./TypeIcon";
import {
  DIRECTION_OPTIONS, KIND_FILTERS, KIND_LABEL, RANGE_OPTIONS,
  type Direction, type LineageGraph, type LineageKind, type LineageNode, type LineageSearchItem, type Range,
} from "./types";

const FETCH_DEPTH = 5;
const EMPTY_CARD: CardState = { page: 0, search: "", showAll: false };
const DEPTHS = [1, 2, 3, 4, 5].map((n) => ({ value: String(n), label: `Depth: ${n}` }));

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => { const t = setTimeout(() => setV(value), ms); return () => clearTimeout(t); }, [value, ms]);
  return v;
}

export default function LineageExplorer() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const focus = params.get("node");

  const [direction, setDirection] = useState<Direction>("both");
  const [depth, setDepth] = useState(2);
  const [range, setRange] = useState<Range>("year");
  const [kind, setKind] = useState("all");
  const [view, setView] = useState<"graph" | "list">("graph");
  const [loaded, setGraph] = useState<LineageGraph | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [doneKey, setDoneKey] = useState<string | null>(null);
  const reqKey = `${focus}|${direction}|${range}|${reload}`;
  const loading = !!focus && doneKey !== reqKey;
  const [revealed, setRevealed] = useState<Set<string>>(new Set());
  const [cards, setCards] = useState<Map<string, CardState>>(new Map());
  const [panel, setPanel] = useState<string | null>(null);
  const [selCol, setSelCol] = useState<{ node: string; column: string } | null>(null);
  const forceRefresh = useRef(false);

  const select = useCallback((id: string | null) => router.push(id ? `${pathname}?node=${encodeURIComponent(id)}` : pathname), [router, pathname]);

  useEffect(() => {
    if (!focus) return;
    let live = true;
    const q = new URLSearchParams({ node: focus, direction, depth: String(FETCH_DEPTH), range });
    if (forceRefresh.current) { q.set("refresh", "true"); forceRefresh.current = false; }
    api<LineageGraph>(`/api/lineage/explore?${q}`)
      .then((g) => { if (live) { setGraph(g); setError(null); setRevealed(new Set()); setCards(new Map()); setSelCol(null); setPanel(null); } })
      .catch((e) => { if (live) { setGraph(null); setError(errorMessage(e)); } })
      .finally(() => { if (live) setDoneKey(reqKey); });
    return () => { live = false; };
  }, [focus, direction, range, reload, reqKey]);

  const graph = focus ? loaded : null;

  // ---- which nodes are on screen
  const shown = useMemo(() => {
    if (!graph) return null;
    const ids = new Set(graph.nodes.filter((n) => Math.abs(n.distance) <= depth || revealed.has(n.id)).map((n) => n.id));
    for (const n of graph.nodes) if (n.id !== graph.focus && kind !== "all" && n.kind !== kind) ids.delete(n.id);
    const nodes = graph.nodes.filter((n) => ids.has(n.id));
    return { ids, nodes, edges: graph.edges.filter((e) => ids.has(e.source) && ids.has(e.target)), colEdges: graph.column_edges.filter((e) => ids.has(e.source) && ids.has(e.target)) };
  }, [graph, depth, revealed, kind]);

  const colFocus = useMemo(() => (shown && selCol && shown.ids.has(selCol.node) ? columnLineage(shown.colEdges, selCol) : null), [shown, selCol]);

  const geometry = useMemo(() => {
    if (!shown) return null;
    const heights = new Map<string, number>();
    for (const n of shown.nodes) heights.set(n.id, cardHeight(n, cards.get(n.id) ?? EMPTY_CARD, colFocus?.cols.get(n.id) ?? null));
    return computeLayout(shown.nodes, shown.edges, heights);
  }, [shown, cards, colFocus]);

  const hidden = useMemo(() => {
    const out = new Map<string, { up: string[]; down: string[] }>();
    if (!graph || !shown) return out;
    for (const n of shown.nodes) out.set(n.id, { up: [], down: [] });
    for (const e of graph.edges) {
      if (shown.ids.has(e.target) && !shown.ids.has(e.source) && out.has(e.target) && (kind === "all" || graph.nodes.find((n) => n.id === e.source)?.kind === kind)) out.get(e.target)!.up.push(e.source);
      if (shown.ids.has(e.source) && !shown.ids.has(e.target) && out.has(e.source) && (kind === "all" || graph.nodes.find((n) => n.id === e.target)?.kind === kind)) out.get(e.source)!.down.push(e.target);
    }
    return out;
  }, [graph, shown, kind]);

  const nodeOf = (id: string) => graph?.nodes.find((n) => n.id === id);
  const focusNode = graph ? nodeOf(graph.focus) : undefined;
  const panelNode = panel ? nodeOf(panel) : undefined;
  const setCard = (id: string, s: CardState) => setCards((m) => new Map(m).set(id, s));

  function rowAnchor(id: string, column: string, side: "left" | "right"): [number, number] {
    const p = geometry!.placed.get(id)!;
    const x = side === "right" ? p.x + NODE_W : p.x;
    const st = cards.get(id) ?? EMPTY_CARD;
    const { rows } = visibleColumns(p.node, st, colFocus?.cols.get(id) ?? null);
    const idx = rows.indexOf(column) - st.page * PAGE_ROWS;
    return idx >= 0 && idx < PAGE_ROWS ? [x, p.y + ROWS_TOP + idx * ROW_H + ROW_H / 2] : [x, p.y + HANDLE_Y];
  }

  const nodeById = useMemo(() => new Map((graph?.nodes ?? []).map((n) => [n.id, n])), [graph]);
  const legend = useMemo(() => {
    const counts: Partial<Record<LineageKind, number>> = {};
    for (const n of shown?.nodes ?? []) counts[n.kind] = (counts[n.kind] ?? 0) + 1;
    return KIND_FILTERS.slice(1).map((k) => ({ kind: k.value as LineageKind, count: counts[k.value as LineageKind] ?? 0 })).filter((l) => l.count > 0);
  }, [shown]);
  const minimap: MiniNode[] = useMemo(() => (geometry ? [...geometry.placed.values()].map((p) => ({ id: p.node.id, x: p.x, y: p.y, w: p.w, h: p.h, color: hueColor(TYPE_HUE[p.node.kind]), focus: p.node.id === graph?.focus })) : []), [geometry, graph]);

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="shrink-0 px-6 pt-5">
        <PageHeader className="mb-3" icon={<GitBranch />} iconHue="emerald" title="Lineage"
          description={focusNode
            ? <span className="flex min-w-0 items-center gap-2"><Badge>{KIND_LABEL[focusNode.kind]}</Badge><span className="truncate" title={focusNode.fqn ?? focusNode.name}>{focusNode.fqn ?? focusNode.name}</span></span>
            : "Trace where data comes from and where it goes."}
          actions={<><LearnMore doc="knowledge-graph" anchor="lineage" /><AssetSearch onPick={select} /></>} />
        {focus && (
          <div className="flex flex-wrap items-center gap-2 pb-3">
            <Select<Range> value={range} onChange={setRange} options={RANGE_OPTIONS} aria-label="Time range" className="min-w-[128px]" />
            <Select<Direction> value={direction} onChange={setDirection} options={DIRECTION_OPTIONS} aria-label="Lineage direction" className="min-w-[168px]" />
            <Select value={String(depth)} onChange={(v) => setDepth(Number(v))} options={DEPTHS} aria-label="Depth" className="min-w-[100px]" />
            <Select value={kind} onChange={setKind} options={KIND_FILTERS} aria-label="Filter by asset type" className="min-w-[120px]" />
            <Button icon={<RefreshCw className={cx(loading && "animate-spin")} />} aria-label="Refresh lineage" onClick={() => { forceRefresh.current = true; setReload((n) => n + 1); }}>Refresh</Button>
            <div className="ml-auto inline-flex overflow-hidden rounded border border-[var(--control-border)] bg-[var(--surface-2)]" role="group" aria-label="View">
              {([["graph", "Graph", <Share2 key="g" size={14} />], ["list", "List", <List key="l" size={14} />]] as const).map(([v, label, icon]) => (
                <button key={v} type="button" aria-pressed={view === v} onClick={() => setView(v)}
                  className={cx("inline-flex h-[30px] cursor-pointer items-center gap-1.5 px-3 text-[13px] font-medium transition-colors", view === v ? "bg-[var(--accent-bg)] text-[var(--accent-text)] shadow-[inset_0_0_0_1px_var(--accent-line)]" : "text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]")}>{icon}{label}</button>
              ))}
            </div>
          </div>
        )}
      </div>
      <div className={cx("relative flex min-h-0 flex-1", focus && view === "graph" && graph ? "mx-6 mb-4 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)]" : "border-t border-[var(--divider)]")}>
        {!focus && <Landing onPick={select} />}
        {focus && loading && !graph && <GraphSkeleton />}
        {focus && error && (
          <div className="flex-1 p-4">
            <EmptyState art="data" title="Could not load lineage" description={error}
              action={<div className="flex gap-2"><Button icon={<RefreshCw />} onClick={() => { forceRefresh.current = true; setReload((n) => n + 1); }}>Try again</Button><Button onClick={() => select(null)}>Browse assets with lineage</Button></div>} />
          </div>
        )}
        {focus && graph && shown && geometry && view === "graph" && (
          <>
            <div className="relative min-w-0 flex-1">
              {loading && <div className="absolute inset-x-0 top-0 z-20 h-0.5 overflow-hidden"><Skeleton className="h-0.5 w-full rounded-none" /></div>}
              {graph.errors.length > 0 && <div role="alert" className="absolute left-3 top-3 z-10 max-w-[60%] rounded border border-[var(--warn)] bg-[var(--warn-bg)] px-3 py-1 text-[12px]">Some lineage sources failed to load: {graph.errors.join("; ")}</div>}
              {legend.length > 0 && (
                <ul aria-label="Legend" className="ls-glass absolute right-3 top-3 z-10 flex max-w-[60%] flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-[var(--line)] px-3 py-1.5 text-[12px]">
                  {legend.map((l) => (
                    <li key={l.kind} className="flex items-center gap-1.5">
                      <span aria-hidden className="size-2 rounded-full" style={{ background: hueColor(TYPE_HUE[l.kind]), boxShadow: `0 0 8px ${hueColor(TYPE_HUE[l.kind])}` }} />
                      <span>{KIND_LABEL[l.kind]}</span><span className="tabular-nums text-[var(--muted)]">{l.count}</span>
                    </li>
                  ))}
                </ul>
              )}
              {shown.nodes.length === 1 && shown.edges.length === 0 && !loading && (
                <div className="ls-glass pointer-events-none absolute inset-x-0 top-16 z-10 mx-auto flex w-fit max-w-[560px] items-start gap-3 rounded-xl border border-[var(--line-strong)] px-4 py-3 text-[13px] text-[var(--muted)]">
                  <IconTile icon={<GitBranch />} hue="amber" size="sm" />
                  <span>No lineage found for this asset in the selected time range. Lineage appears when a dbt model, view or CREATE TABLE AS SELECT builds it from other tables, or when a notebook, query, dashboard or Vyx space reads it.</span>
                </div>
              )}
              <Canvas width={geometry.width} height={geometry.height} minimap={minimap} fitKey={`${graph.focus}|${shown.nodes.map((n) => n.id).sort().join(",")}`} onBackgroundClick={() => { setPanel(null); setSelCol(null); }}>
                <svg width={geometry.width} height={geometry.height} className="pointer-events-none absolute left-0 top-0 overflow-visible" aria-hidden>
                  <defs>
                    {HUES.map((h) => <marker key={h} id={`lin-arrow-${h}`} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 1 L10 5 L0 9 z" fill={hueColor(h)} /></marker>)}
                    <marker id="lin-arrow-col" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 1 L10 5 L0 9 z" fill="var(--accent)" /></marker>
                  </defs>
                  {shown.edges.map((e) => {
                    const a = geometry.placed.get(e.source)!, b = geometry.placed.get(e.target)!;
                    const hue = TYPE_HUE[nodeById.get(e.source)?.kind ?? "table"];
                    const involved = colFocus ? colFocus.links.some((l) => l.source === e.source && l.target === e.target) : panel ? e.source === panel || e.target === panel : true;
                    const lit = !colFocus && !!panel && involved;
                    return <path key={e.id} d={edgePath(a.x + NODE_W, a.y + HANDLE_Y, b.x, b.y + HANDLE_Y)} fill="none" markerEnd={`url(#lin-arrow-${hue})`}
                      stroke={hueColor(hue)} strokeWidth={lit ? 2 : 1.4} opacity={involved ? (lit ? 1 : 0.65) : 0.15} style={lit ? { filter: `drop-shadow(0 0 4px ${hueColor(hue)})` } : undefined} />;
                  })}
                  {colFocus?.links.map((l, i) => {
                    if (!geometry.placed.has(l.source) || !geometry.placed.has(l.target)) return null;
                    const [sx, sy] = rowAnchor(l.source, l.source_column, "right");
                    const [tx, ty] = rowAnchor(l.target, l.target_column, "left");
                    return <path key={i} d={edgePath(sx, sy, tx, ty)} fill="none" stroke="var(--accent)" strokeWidth={1.8} markerEnd="url(#lin-arrow-col)" style={{ filter: "drop-shadow(0 0 4px var(--accent))" }} />;
                  })}
                </svg>
                {shown.nodes.map((n) => {
                  const p = geometry.placed.get(n.id)!;
                  const h = hidden.get(n.id);
                  const cols = colFocus?.cols.get(n.id) ?? null;
                  return (
                    <NodeCard key={n.id} node={n} x={p.x} y={p.y} state={cards.get(n.id) ?? EMPTY_CARD} onState={(s) => setCard(n.id, s)} focusCols={cols}
                      selectedColumn={selCol?.node === n.id ? selCol.column : null} dimmed={!!colFocus && !cols} selected={panel === n.id} isFocus={n.id === graph.focus}
                      hiddenUp={h?.up.length ?? 0} hiddenDown={h?.down.length ?? 0}
                      onExpand={(side) => setRevealed((r) => new Set([...r, ...(side === "up" ? h!.up : h!.down)]))}
                      onSelectColumn={(c) => { setSelCol(c ? { node: n.id, column: c } : null); setCard(n.id, { ...(cards.get(n.id) ?? EMPTY_CARD), showAll: false }); }}
                      onOpen={() => setPanel(n.id)} />
                  );
                })}
              </Canvas>
            </div>
            {panelNode && (
              <SidePanel key={panelNode.id} node={panelNode} nodes={graph.nodes} edges={graph.edges} isFocus={panelNode.id === graph.focus} selectedColumn={selCol?.node === panelNode.id ? selCol.column : null}
                onSelectColumn={(c) => setSelCol({ node: panelNode.id, column: c })} onClose={() => setPanel(null)} onFocus={(id) => select(id)} />
            )}
          </>
        )}
        {focus && graph && shown && view === "list" && <ListView graph={graph} nodes={shown.nodes} onFocus={select} />}
      </div>
    </div>
  );
}

function GraphSkeleton() {
  return (
    <div role="status" aria-label="Loading lineage" className="mx-6 mb-4 flex flex-1 items-center justify-center gap-24 rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
      {[1, 2, 3].map((n) => (
        <div key={n} className="flex w-[220px] flex-col gap-3 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-3">
          <div className="flex items-center gap-2"><Skeleton className="size-8 rounded-lg" /><div className="flex flex-1 flex-col gap-1.5"><Skeleton className="h-3 w-3/4" /><Skeleton className="h-3 w-1/2" /></div></div>
          {Array.from({ length: n + 1 }, (_, i) => <Skeleton key={i} className="h-5 w-full" />)}
        </div>
      ))}
    </div>
  );
}

function AssetSearch({ onPick }: { onPick: (id: string) => void }) {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<LineageSearchItem[]>([]);
  const [cursor, setCursor] = useState(0);
  const dq = useDebounced(q, 200);
  const wrap = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    let live = true;
    api<{ items: LineageSearchItem[] }>(`/api/lineage/search?q=${encodeURIComponent(dq)}&limit=12`).then((r) => { if (live) { setItems(r.items); setCursor(0); } }).catch(() => { if (live) setItems([]); });
    return () => { live = false; };
  }, [dq, open]);
  useEffect(() => {
    const away = (e: MouseEvent) => { if (!wrap.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, []);
  const choose = (it: LineageSearchItem) => { onPick(it.id); setOpen(false); setQ(""); };
  return (
    <div ref={wrap} className="relative w-[320px] max-w-full shrink-0 max-xl:w-[260px]">
      <Input leading={<Search />} value={q} placeholder="Search an asset to explore" aria-label="Search lineage assets" wrapperClassName="w-full" role="combobox" aria-expanded={open} aria-controls="lineage-search-list"
        onChange={(e) => { setQ(e.target.value); setOpen(true); }} onFocus={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === "Escape") setOpen(false);
          else if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); setCursor((c) => Math.min(items.length - 1, c + 1)); }
          else if (e.key === "ArrowUp") { e.preventDefault(); setCursor((c) => Math.max(0, c - 1)); }
          else if (e.key === "Enter" && items[cursor]) { e.preventDefault(); choose(items[cursor]); }
        }}
        trailing={q ? <button type="button" aria-label="Clear search" onClick={() => setQ("")} className="flex cursor-pointer hover:text-[var(--text)]"><X size={14} /></button> : null} />
      {open && (
        <div id="lineage-search-list" role="listbox" className="ls-pop ls-glass absolute right-0 top-9 z-30 max-h-[360px] w-[380px] max-w-[90vw] overflow-auto rounded-lg border border-[var(--line-strong)] p-1 shadow-[var(--shadow-menu)]">
          {items.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">No matching assets</div>}
          {items.map((it, i) => {
            const Icon = KIND_ICON[it.kind];
            return (
              <button key={it.id} type="button" role="option" aria-selected={i === cursor} onMouseEnter={() => setCursor(i)} onClick={() => choose(it)}
                className={cx("flex w-full cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 text-left", i === cursor && "bg-[var(--hover)]")}>
                <IconTile icon={<Icon />} hue={TYPE_HUE[it.kind]} size="sm" />
                <span className="min-w-0 flex-1"><span className="block truncate">{it.name}</span><span className="block truncate text-[12px] text-[var(--muted)]">{it.fqn}</span></span>
                <span className="shrink-0 text-[12px] text-[var(--muted)]">{it.connected ? KIND_LABEL[it.kind] : `${KIND_LABEL[it.kind]}, no lineage`}</span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

function Landing({ onPick }: { onPick: (id: string) => void }) {
  const [items, setItems] = useState<LineageSearchItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [kind, setKind] = useState<LineageKind | "all">("all");
  const [tries, setTries] = useState(0);
  useEffect(() => {
    let live = true;
    api<{ items: LineageSearchItem[] }>("/api/lineage/search?limit=100").then((r) => { if (live) { setItems(r.items.filter((i) => i.connected)); setError(null); } }).catch((e) => { if (live) setError(errorMessage(e)); });
    return () => { live = false; };
  }, [tries]);
  if (error) return <div className="flex-1 p-4"><EmptyState art="data" title="Could not load assets" description={error} action={<Button icon={<RefreshCw />} onClick={() => { setError(null); setTries((t) => t + 1); }}>Try again</Button>} /></div>;
  if (!items) {
    return (
      <div role="status" aria-label="Loading assets" className="grid flex-1 grid-cols-[repeat(auto-fill,minmax(280px,1fr))] content-start gap-3 p-6">
        {Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-[72px] rounded-xl" />)}
      </div>
    );
  }
  if (items.length === 0) {
    return <EmptyState className="flex-1" art="data" title="No lineage recorded yet" description="Lineage is built from dbt models, views, CREATE TABLE AS SELECT statements, and the notebooks, queries, dashboards and Vyx spaces that read tables. None of those link any assets yet."
      action={<Button href="/sql" variant="primary">Open the SQL editor</Button>} />;
  }
  const kinds = KIND_FILTERS.slice(1).map((k) => k.value as LineageKind).filter((k) => items.some((i) => i.kind === k));
  const shown = kind === "all" ? items : items.filter((i) => i.kind === kind);
  return (
    <div className="flex-1 overflow-auto px-6 py-5">
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <h2 className="mr-2 text-[16px] font-semibold">Assets with lineage</h2>
        <Chip selected={kind === "all"} onClick={() => setKind("all")}>All {items.length}</Chip>
        {kinds.map((k) => <Chip key={k} selected={kind === k} onClick={() => setKind(k)}>{KIND_LABEL[k]} {items.filter((i) => i.kind === k).length}</Chip>)}
      </div>
      <div className="grid grid-cols-[repeat(auto-fill,minmax(280px,1fr))] gap-3">
        {shown.map((it) => {
          const Icon = KIND_ICON[it.kind];
          const color = hueColor(TYPE_HUE[it.kind]);
          return (
            <button key={it.id} type="button" onClick={() => onPick(it.id)}
              className="group relative flex cursor-pointer items-center gap-3 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)] p-3.5 text-left shadow-[var(--shadow-card)] transition-[transform,border-color,background-color] hover:-translate-y-px hover:border-[var(--line-strong)] hover:bg-[var(--raised)]">
              <span aria-hidden className="pointer-events-none absolute inset-x-0 top-0 h-px opacity-80" style={{ background: `linear-gradient(90deg, transparent, ${color}, transparent)` }} />
              <IconTile icon={<Icon />} hue={TYPE_HUE[it.kind]} size="lg" />
              <span className="min-w-0 flex-1"><span className="block truncate font-semibold">{it.name}</span><span className="block truncate text-[12px] text-[var(--muted)]">{it.fqn}</span></span>
              <Badge className="shrink-0">{KIND_LABEL[it.kind]}</Badge>
            </button>
          );
        })}
      </div>
    </div>
  );
}

function ListView({ graph, nodes, onFocus }: { graph: LineageGraph; nodes: LineageNode[]; onFocus: (id: string) => void }) {
  const [filter, setFilter] = useState("");
  const rows = nodes.filter((n) => n.id !== graph.focus && `${n.name} ${n.fqn ?? ""}`.toLowerCase().includes(filter.toLowerCase()))
    .sort((a, b) => Math.abs(a.distance) - Math.abs(b.distance) || a.name.localeCompare(b.name));
  const last = (n: LineageNode) => {
    const ts = graph.edges.filter((e) => (e.source === n.id || e.target === n.id) && e.last_activity).map((e) => e.last_activity!);
    return ts.length ? Math.max(...ts) : n.updated_at;
  };
  const columns: Column<LineageNode>[] = [
    { key: "name", header: "Name", cell: (n) => {
      const Icon = KIND_ICON[n.kind];
      return (
        <span className="flex min-w-0 items-center gap-3">
          <IconTile icon={<Icon />} hue={TYPE_HUE[n.kind]} size="md" />
          <span className="min-w-0"><button type="button" onClick={() => onFocus(n.id)} className="block max-w-full cursor-pointer truncate text-left font-medium hover:text-[var(--accent-text)] hover:underline">{n.name}</button><span className="block truncate text-[12px] text-[var(--muted)]">{n.schema ?? n.fqn}</span></span>
        </span>
      );
    } },
    { key: "rel", header: "Relationship", width: "150px", cell: (n) => <Badge tone={n.distance < 0 ? "info" : "violet"} icon={n.distance < 0 ? <ArrowUp /> : <ArrowDown />}>{n.distance < 0 ? "Upstream" : "Downstream"}</Badge> },
    { key: "type", header: "Type", width: "130px", cell: (n) => <Badge>{KIND_LABEL[n.kind]}</Badge> },
    { key: "hops", header: "Hops", width: "80px", align: "right", cell: (n) => <span className="tabular-nums">{Math.abs(n.distance)}</span> },
    { key: "last", header: "Last activity", width: "160px", className: "text-[var(--muted)]", cell: (n) => (last(n) ? timeAgo(last(n)) : "-") },
  ];
  return (
    <div className="min-w-0 flex-1 overflow-auto px-6 py-4">
      <Input leading={<Search />} value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Filter lineage" aria-label="Filter lineage" wrapperClassName="mb-3 w-[260px]" />
      <Table columns={columns} rows={rows} rowKey={(n) => n.id}
        empty={<EmptyState compact art="data" title={filter ? "No matches" : "No related assets"} description={filter ? "No related asset matches the filter." : "Nothing is upstream or downstream of this asset in the selected time range."} />} />
    </div>
  );
}
