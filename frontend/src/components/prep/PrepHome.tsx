// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState, useTransition } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowDown, ArrowUp, ChevronDown, Columns3, Copy, Download, FileInput, LayoutGrid, List, MoreHorizontal, Pencil, Plus, SlidersHorizontal, Sparkles, Star, Trash2, User, Workflow, X } from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Badge, Button, Chip, EmptyState, IconButton, IconTile, Menu, Page, PageHeader, Popover, SearchInput, Skeleton, Table, cx, toast, type Column } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import { ConfirmDialog } from "@/components/jobs/extra";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { ErrorBox } from "@/components/catalog/ui";
import { timeAgo } from "@/components/workspace/ui";
import { NameDialog } from "./ui";
import { ENGINES, FLOW_FILE_TAG, downloadFlow, type FlowFile, type FlowSummary, type Graph } from "./types";

type SortKey = "updated_at" | "name" | "created_at";
type ViewMode = "list" | "grid";
type ColKey = "modified" | "owner" | "engine" | "steps" | "created" | "dbt";

const SORTS: { value: SortKey; label: string }[] = [{ value: "updated_at", label: "Modified" }, { value: "name", label: "Name" }, { value: "created_at", label: "Created" }];
const COLS: { key: ColKey; label: string; sort?: SortKey }[] = [
  { key: "modified", label: "Modified", sort: "updated_at" }, { key: "owner", label: "Owner" }, { key: "engine", label: "Engine" },
  { key: "steps", label: "Steps" }, { key: "created", label: "Created", sort: "created_at" }, { key: "dbt", label: "dbt model" },
];
const DEFAULT_COLS: ColKey[] = ["modified", "owner"];
const WEEK = 7 * 24 * 3600 * 1000;
const BANNER_KEY = "ls-prep-banner-dismissed";
const COLS_KEY = "ls-prep-columns";

function readStored<T>(key: string, fallback: T): T {
  try { const v = localStorage.getItem(key); return v ? (JSON.parse(v) as T) : fallback; } catch { return fallback; }
}

/** A tiny flow drawn with the design tokens: a source, a filter and an output joined by curves. */
function Illustration() {
  const nodes = [{ x: 18, y: 36, c: "var(--accent-2)", t: "Source" }, { x: 136, y: 76, c: "var(--accent-4)", t: "Filter" }, { x: 254, y: 116, c: "var(--accent-3)", t: "Output" }];
  return (
    <svg viewBox="0 0 360 190" role="img" aria-label="A flow with a source, a filter and an output" className="hidden h-[190px] w-[360px] shrink-0 rounded-xl border border-[var(--line)] bg-[var(--bg)] lg:block">
      <defs><pattern id="prep-dots" width="16" height="16" patternUnits="userSpaceOnUse"><circle cx="1.5" cy="1.5" r="1" fill="var(--line-strong)" /></pattern></defs>
      <rect width="360" height="190" rx="12" fill="url(#prep-dots)" />
      <g stroke="var(--accent)" strokeWidth="1.6" fill="none" opacity="0.8">
        <path d="M106 56 C124 56 118 96 136 96" /><path d="M224 96 C242 96 236 136 254 136" />
      </g>
      {nodes.map((n) => (
        <g key={n.t}>
          <rect x={n.x} y={n.y} width="88" height="40" rx="9" fill="var(--panel)" stroke="var(--line-strong)" />
          <rect x={n.x + 8} y={n.y + 10} width="20" height="20" rx="6" fill={n.c} opacity="0.9" />
          <text x={n.x + 36} y={n.y + 25} fontSize="12" fill="var(--text)">{n.t}</text>
        </g>
      ))}
    </svg>
  );
}

function Banner({ onStart, onDismiss, busy, canWrite }: { onStart: () => void; onDismiss: () => void; busy: boolean; canWrite: boolean }) {
  return (
    <section className="relative mb-4 flex items-center justify-between gap-8 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-6">
      <div aria-hidden className="pointer-events-none absolute inset-0 bg-[radial-gradient(520px_240px_at_85%_0%,color-mix(in_srgb,var(--accent-2)_22%,transparent),transparent_70%),radial-gradient(420px_220px_at_0%_100%,color-mix(in_srgb,var(--accent-4)_16%,transparent),transparent_70%)]" />
      <div className="relative max-w-[560px]">
        <div className="mb-2 flex items-center gap-2"><IconTile icon={<Sparkles />} hue="violet" size="sm" /><h2 className="text-[18px] font-semibold leading-7">No-code data prep</h2></div>
        <p className="mb-4 leading-5 text-[var(--muted)]">Build a data pipeline on a canvas: read tables, filter, join, aggregate and more. Every flow compiles to one SQL statement that you can preview, save as a table or view, open in the SQL Editor, or export as a dbt model.</p>
        <Button variant="primary" icon={<Plus />} onClick={onStart} loading={busy} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON}>Create your first flow</Button>
      </div>
      <div className="relative"><Illustration /></div>
      <IconButton label="Dismiss" icon={<X />} onClick={onDismiss} className="absolute right-2 top-2" />
    </section>
  );
}

function FlowName({ f }: { f: FlowSummary }) {
  return (
    <div className="flex min-w-0 items-center gap-2.5">
      <IconTile icon={<Workflow />} hue="emerald" size="sm" />
      <Link href={`/prep/${f.id}`} onClick={(e) => e.stopPropagation()} className="min-w-0 truncate font-medium hover:text-[var(--link)] hover:underline" title={f.name}>{f.name}</Link>
      {f.favorite && <Star size={14} aria-label="Favorite" className="shrink-0 fill-[var(--warn)] text-[var(--warn)]" />}
    </div>
  );
}

export default function PrepHome() {
  const router = useRouter();
  const canWrite = useHasPermission("catalog.write"); // creating, renaming, favoriting, duplicating and deleting a flow all need it; the server answers 403 otherwise
  const [items, setItems] = useState<FlowSummary[] | null>(null);
  const [me, setMe] = useState("");
  const [loadedAt] = useState(() => Date.now());
  const [error, setError] = useState<string | null>(null);
  const [calling, setCalling] = useState(false);
  // router.push inside a transition: New stays locked until the editor is shown, then unlocks by itself. The page is kept alive between visits, so a flag that only the
  // error path cleared left New spinning the next time Prep was opened.
  const [navigating, startNavigation] = useTransition();
  const creating = calling || navigating;
  const [toDelete, setToDelete] = useState<FlowSummary | null>(null);
  const [toRename, setToRename] = useState<FlowSummary | null>(null);
  const [q, setQ] = useState("");
  const [mine, setMine] = useState(false);
  const [recent, setRecent] = useState(false);
  const [favs, setFavs] = useState(false);
  const [engines, setEngines] = useState<string[]>([]);
  const [sort, setSort] = useState<SortKey>("updated_at");
  const [desc, setDesc] = useState(true);
  const [view, setView] = useState<ViewMode>("list");
  const [cols, setCols] = useState<ColKey[]>(DEFAULT_COLS);
  const [bannerOff, setBannerOff] = useState(true);
  const [filterOpen, setFilterOpen] = useState(false);
  const [colsOpen, setColsOpen] = useState(false);
  const filterBtn = useRef<HTMLButtonElement>(null);
  const colsBtn = useRef<HTMLButtonElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  // Stored UI preferences are read after mount so server and client markup agree.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setBannerOff(readStored(BANNER_KEY, false));
    setCols(readStored(COLS_KEY, DEFAULT_COLS));
    setView(readStored("ls-prep-view", "list"));
  }, []);

  async function load() {
    try { const d = await api<{ items: FlowSummary[]; me: string }>("/api/prep/flows"); setItems(d.items); setMe(d.me); setError(null); } catch (e) { setError((e as Error).message); }
  }
  useEffect(() => {
    let alive = true;
    api<{ items: FlowSummary[]; me: string }>("/api/prep/flows").then((d) => { if (alive) { setItems(d.items); setMe(d.me); } }).catch((e: Error) => alive && setError(e.message));
    return () => { alive = false; };
  }, []);

  function uniqueName(base: string): string {
    const taken = new Set((items ?? []).map((f) => f.name));
    if (!taken.has(base)) return base;
    let n = 2;
    while (taken.has(`${base} ${n}`)) n++;
    return `${base} ${n}`;
  }

  async function create() {
    setCalling(true);
    try {
      const f = await api<{ id: number }>("/api/prep/flows", { method: "POST", body: JSON.stringify({ name: uniqueName("Untitled flow"), engine: "duckdb", graph: { nodes: [], edges: [] } }) });
      toast.success("Flow created");
      startNavigation(() => router.push(`/prep/${f.id}`));
    } catch { /* api() has already shown the failure */ } finally { setCalling(false); }
  }

  async function importFile(file: File) {
    try {
      const data = JSON.parse(await file.text()) as Partial<FlowFile>;
      if (data.format !== FLOW_FILE_TAG || !data.graph || !Array.isArray(data.graph.nodes) || !Array.isArray(data.graph.edges)) throw new Error("That file is not a flow exported from Visual Data Prep");
      const f = await api<{ id: number }>("/api/prep/flows", { method: "POST", body: JSON.stringify({ name: uniqueName(String(data.name || "Imported flow").slice(0, 80)), engine: data.engine && ENGINES.includes(data.engine) ? data.engine : "duckdb", graph: data.graph }) });
      toast.success("Flow imported");
      router.push(`/prep/${f.id}`);
    } catch (e) { toast.error(e instanceof SyntaxError ? "That file is not valid JSON" : e); }
  }

  async function toggleFav(f: FlowSummary) {
    setItems((cur) => cur && cur.map((x) => (x.id === f.id ? { ...x, favorite: !f.favorite } : x)));
    try { await api(`/api/prep/flows/${f.id}`, { method: "PATCH", body: JSON.stringify({ favorite: !f.favorite }) }); toast.success(f.favorite ? "Removed from favorites" : "Added to favorites"); }
    catch { void load(); }
  }

  async function duplicate(f: FlowSummary) {
    try { const d = await api<{ id: number }>(`/api/prep/flows/${f.id}/duplicate`, { method: "POST" }); toast.success(`Duplicated ${f.name}`); router.push(`/prep/${d.id}`); }
    catch { /* api() has already shown the failure */ }
  }

  async function exportFlow(f: FlowSummary) {
    try {
      downloadFlow(await api<FlowSummary & { graph: Graph }>(`/api/prep/flows/${f.id}`));
      toast.success(`Exported ${f.name}`);
    } catch (e) { toast.error(e); }
  }

  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const out = (items ?? []).filter((f) =>
      (!needle || f.name.toLowerCase().includes(needle) || f.owner.toLowerCase().includes(needle) || (f.dbt_export?.model ?? "").toLowerCase().includes(needle)) &&
      (!mine || f.owner === me) && (!recent || loadedAt - f.updated_at < WEEK) && (!favs || f.favorite) && (!engines.length || engines.includes(f.engine)));
    const dir = desc ? -1 : 1;
    return out.sort((a, b) => (sort === "name" ? a.name.localeCompare(b.name) * dir : (a[sort] - b[sort]) * dir));
  }, [items, me, loadedAt, q, mine, recent, favs, engines, sort, desc]);

  function setViewMode(v: ViewMode) { setView(v); localStorage.setItem("ls-prep-view", JSON.stringify(v)); }
  function toggleCol(k: ColKey) {
    const next = cols.includes(k) ? cols.filter((c) => c !== k) : COLS.map((c) => c.key).filter((c) => c === k || cols.includes(c));
    setCols(next); localStorage.setItem(COLS_KEY, JSON.stringify(next));
  }
  const filtered = mine || recent || favs || engines.length > 0 || q.trim() !== "";
  const clearFilters = () => { setQ(""); setMine(false); setRecent(false); setFavs(false); setEngines([]); };

  const cell = (f: FlowSummary, k: ColKey) => {
    switch (k) {
      case "modified": return timeAgo(f.updated_at);
      case "owner": return <span className="inline-flex items-center gap-2"><User size={14} className="text-[var(--muted)]" />{f.owner}</span>;
      case "engine": return <Badge tone="cyan">{f.engine}</Badge>;
      case "steps": return f.node_count;
      case "created": return timeAgo(f.created_at);
      case "dbt": return f.dbt_export ? <span className="mono text-[12px]">{f.dbt_export.model}</span> : <span className="text-[var(--muted)]">None</span>;
    }
  };
  const rowMenu = (f: FlowSummary) => [
    { label: "Open", icon: <Workflow />, href: `/prep/${f.id}` },
    ...(canWrite ? [
      { label: "Rename", icon: <Pencil />, onSelect: () => setToRename(f) },
      { label: "Duplicate", icon: <Copy />, onSelect: () => void duplicate(f) },
      { label: f.favorite ? "Remove from favorites" : "Add to favorites", icon: <Star />, onSelect: () => void toggleFav(f) },
    ] : []),
    { label: "Export as file", icon: <Download />, onSelect: () => void exportFlow(f) },
    ...(canWrite ? [{ type: "separator" as const }, { label: "Delete", icon: <Trash2 />, danger: true, onSelect: () => setToDelete(f) }] : []),
  ];

  const columns: Column<FlowSummary>[] = [
    { key: "name", header: "Name", sortable: true, cell: (f) => <FlowName f={f} /> },
    ...cols.map((k): Column<FlowSummary> => {
      const def = COLS.find((c) => c.key === k)!;
      return { key: def.sort ?? k, header: def.label, width: "170px", sortable: !!def.sort, cell: (f) => cell(f, k) };
    }),
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "84px", align: "right", cell: (f) => (
      <span className="inline-flex items-center justify-end gap-0.5" onClick={(e) => e.stopPropagation()}>
        <IconButton size="sm" label={canWrite ? (f.favorite ? "Remove from favorites" : "Add to favorites") : READ_ONLY_REASON} icon={<Star className={f.favorite ? "fill-[var(--warn)] text-[var(--warn)]" : ""} />} disabled={!canWrite} onClick={() => void toggleFav(f)} />
        <Menu align="end" trigger={<IconButton size="sm" label={`Actions for ${f.name}`} icon={<MoreHorizontal />} />} items={rowMenu(f)} />
      </span>
    ) },
  ];
  const sortLabel = SORTS.find((s) => s.value === sort)?.label;

  return (
    <div className="h-full overflow-auto">
      <Page className="mx-auto max-w-[1280px] px-6 pb-10 pt-6">
        <PageHeader icon={<Workflow />} iconHue="emerald" title="Visual Data Prep"
          description="Build data pipelines on a canvas, preview every step and save the result as a table, a view or a dbt model."
          actions={
            <div className="flex">
              <Button variant="primary" icon={<Plus />} onClick={create} loading={creating} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} className="rounded-r-none">New</Button>
              <Menu align="end" disabled={!canWrite} trigger={<button type="button" aria-label="More ways to create" disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} className="ls-primary inline-flex h-8 w-8 cursor-pointer items-center justify-center rounded-r border border-transparent border-l-[rgba(255,255,255,0.28)] disabled:cursor-not-allowed disabled:opacity-50"><ChevronDown size={16} /></button>}
                items={[{ label: "New flow", icon: <Plus />, onSelect: () => void create() }, { label: "Import file", icon: <FileInput />, onSelect: () => fileInput.current?.click() }]} />
              <input ref={fileInput} type="file" accept=".json,application/json" hidden onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) void importFile(f); }} />
            </div>
          } />

        {!bannerOff && <Banner busy={creating} canWrite={canWrite} onStart={create} onDismiss={() => { setBannerOff(true); localStorage.setItem(BANNER_KEY, "true"); }} />}

        {error && <div className="mb-3"><ErrorBox key={error} message={error} /></div>}

        <div className="mb-4 flex flex-wrap items-center gap-2">
          <SearchInput value={q} onValueChange={setQ} placeholder="Search flows" aria-label="Search visual data prep files" wrapperClassName="w-[300px]" />
          <button ref={filterBtn} type="button" aria-label="More filters" aria-expanded={filterOpen} onClick={() => setFilterOpen((o) => !o)}
            className={cx("inline-flex h-8 w-9 cursor-pointer items-center justify-center rounded-full border hover:bg-[var(--hover)]", engines.length > 0 ? "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)]" : "border-[var(--control-border)]")}><SlidersHorizontal size={16} /></button>
          <Popover anchorRef={filterBtn} open={filterOpen} onClose={() => setFilterOpen(false)} className="w-[220px] p-3">
            <div className="mb-2 font-semibold">Engine</div>
            <div className="flex flex-col gap-1.5">
              {ENGINES.map((e) => <Check key={e} checked={engines.includes(e)} onChange={() => setEngines((cur) => (cur.includes(e) ? cur.filter((x) => x !== e) : [...cur, e]))}>{e}</Check>)}
            </div>
            {engines.length > 0 && <button type="button" className="mt-2 text-[var(--link)] hover:underline" onClick={() => setEngines([])}>Clear</button>}
          </Popover>
          <Chip selected={mine} onClick={() => setMine((v) => !v)}>Owned by me</Chip>
          <Chip selected={recent} onClick={() => setRecent((v) => !v)}>Modified this week</Chip>
          <Chip selected={favs} onClick={() => setFavs((v) => !v)}><Star size={14} className={favs ? "fill-[var(--warn)] text-[var(--warn)]" : "text-[var(--warn)]"} />Favorited</Chip>
          <div className="ml-auto flex items-center gap-1">
            <FeedbackLink area="Visual Data Prep" />
            <Menu align="end" trigger={<Button variant="ghost" iconRight={<ChevronDown />}>{sortLabel}{desc ? <ArrowDown size={13} /> : <ArrowUp size={13} />}</Button>}
              items={SORTS.map((s) => ({ label: s.label, onSelect: () => { if (s.value === sort) setDesc((d) => !d); else { setSort(s.value); setDesc(s.value !== "name"); } }, trailing: s.value === sort ? (desc ? <ArrowDown size={14} /> : <ArrowUp size={14} />) : undefined }))} />
            <Menu align="end" trigger={<Button variant="ghost" icon={view === "list" ? <List /> : <LayoutGrid />} iconRight={<ChevronDown />}>{view === "list" ? "List" : "Grid"}</Button>}
              items={[{ label: "List", icon: <List />, onSelect: () => setViewMode("list") }, { label: "Grid", icon: <LayoutGrid />, onSelect: () => setViewMode("grid") }]} />
            {view === "list" && (
              <>
                <IconButton ref={colsBtn} label="Choose columns" icon={<Columns3 />} aria-expanded={colsOpen} onClick={() => setColsOpen((o) => !o)} />
                <Popover anchorRef={colsBtn} open={colsOpen} onClose={() => setColsOpen(false)} align="end" className="w-[200px] p-3">
                  <div className="mb-1 font-semibold">Columns</div>
                  <div className="flex flex-col gap-1.5">
                    <Check checked disabled onChange={() => undefined}>Name</Check>
                    {COLS.map((c) => <Check key={c.key} checked={cols.includes(c.key)} onChange={() => toggleCol(c.key)}>{c.label}</Check>)}
                  </div>
                </Popover>
              </>
            )}
          </div>
        </div>

        {view === "list" && (
          <div className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
            <Table columns={columns} rows={rows} rowKey={(f) => String(f.id)} loading={items === null && !error} onRowClick={(f) => router.push(`/prep/${f.id}`)}
              sort={{ key: sort, dir: desc ? "desc" : "asc" }} onSort={(s) => { setSort(s.key as SortKey); setDesc(s.dir === "desc"); }}
              empty={items === null ? undefined : (
                <EmptyState art={filtered ? "search" : "folder"} title={filtered ? "No files match your filters" : "No visual data prep files yet"}
                  description={filtered ? "Clear the search or the filters to see every file." : "Create a flow to read tables, transform them and save the result as a table, a view or a dbt model."}
                  action={filtered
                    ? <Button onClick={clearFilters}>Clear filters</Button>
                    : <Button variant="primary" icon={<Plus />} onClick={create} loading={creating} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON}>New flow</Button>} />
              )} />
          </div>
        )}

        {view === "grid" && (
          items === null && !error ? (
            <div className="grid grid-cols-[repeat(auto-fill,minmax(260px,1fr))] gap-3">{Array.from({ length: 4 }, (_, i) => <Skeleton key={i} className="h-[148px] rounded-xl" />)}</div>
          ) : rows.length === 0 ? (
            <EmptyState art={filtered ? "search" : "folder"} title={filtered ? "No files match your filters" : "No visual data prep files yet"}
              description={filtered ? "Clear the search or the filters to see every file." : "Create a flow to read tables, transform them and save the result as a table, a view or a dbt model."}
              action={filtered ? <Button onClick={clearFilters}>Clear filters</Button> : <Button variant="primary" icon={<Plus />} onClick={create} loading={creating} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON}>New flow</Button>} />
          ) : (
            <div className="grid grid-cols-[repeat(auto-fill,minmax(260px,1fr))] gap-3">
              {rows.map((f) => (
                <div key={f.id} className="group relative rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-3 shadow-[var(--shadow-card)] transition-[border-color,box-shadow] hover:border-[var(--accent-line)] hover:shadow-[0_0_24px_-10px_var(--accent)]">
                  <Link href={`/prep/${f.id}`} className="block">
                    <div className="mb-3 flex h-[84px] items-center justify-center rounded-lg bg-[var(--surface-2)]"><IconTile icon={<Workflow />} hue="emerald" size="lg" glow /></div>
                    <div className="flex items-center gap-2"><span className="min-w-0 flex-1 truncate font-semibold" title={f.name}>{f.name}</span>{f.favorite && <Star size={14} className="shrink-0 fill-[var(--warn)] text-[var(--warn)]" />}</div>
                    <div className="mt-0.5 flex items-center gap-2 text-[12px] text-[var(--muted)]"><span className="min-w-0 truncate">{timeAgo(f.updated_at)} by {f.owner}</span><Badge tone="cyan" className="ml-auto">{f.engine}</Badge></div>
                  </Link>
                  <div className="absolute right-2 top-2 opacity-0 focus-within:opacity-100 group-hover:opacity-100">
                    <Menu align="end" trigger={<IconButton size="sm" label={`Actions for ${f.name}`} icon={<MoreHorizontal />} />} items={rowMenu(f)} />
                  </div>
                </div>
              ))}
            </div>
          )
        )}
      </Page>

      {toDelete && (
        <ConfirmDialog title="Delete flow" message={`Delete "${toDelete.name}"? Tables it saved and dbt model files it exported are kept.`} confirmLabel="Delete"
          onConfirm={async () => { await api(`/api/prep/flows/${toDelete.id}`, { method: "DELETE" }); toast.success(`Deleted ${toDelete.name}`); setToDelete(null); await load(); }} onCancel={() => setToDelete(null)} />
      )}
      {toRename && (
        <NameDialog title="Rename flow" label="Name" initial={toRename.name} confirmLabel="Rename" onClose={() => setToRename(null)}
          onConfirm={async (name) => { await api(`/api/prep/flows/${toRename.id}`, { method: "PATCH", body: JSON.stringify({ name }) }); toast.success(`Renamed to ${name}`); setToRename(null); await load(); }} />
      )}
    </div>
  );
}
