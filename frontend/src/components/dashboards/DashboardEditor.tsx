// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ItemUnavailable } from "@/components/workspace/privacy";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import type { Layout } from "react-grid-layout";
import { ArrowDown, ChartLine, Eye, Filter, ImageIcon, LayoutDashboard, MoreVertical, MousePointer2, Plus, Redo2, RefreshCw, Star, Table2, Type, Undo2 } from "lucide-react";
import { API, ApiError, api } from "@/app/lib";
import { ChartThemeProvider, type ChartTheme } from "@/components/charts";
import { Badge, Button, Chip, Dialog, EmptyState, IconButton, IconTile, Menu, Spinner, StatusDot, Tooltip, cx, toast, type MenuEntry } from "@/components/shell";
import Canvas from "./Canvas";
import ConfigPanel from "./ConfigPanel";
import DataTab from "./DataTab";
import { CertifyDialog, DetailsDialog, PublishDialog, SettingsDialog, DashboardAccessDialog } from "./Dialogs";
import { emptyViz } from "./charts/defaults";
import { allFilters, pageFilters, serializeValues } from "./filters";
import { GRID_COLS, dashboardTheme, normalizeDefinition } from "./normalize";
import SchedulePanel from "./SchedulePanel";
import ThemePicker from "./ThemePicker";
import { useDashboardDoc } from "./useDashboardDoc";
import { useDatasetData } from "./useDatasetData";
import WidgetFrame from "./WidgetFrame";
import { saveFile } from "./exportData";
import { ImportDialog } from "./ImportDialog";
import type { CrossFilter, CrossFilters, DashboardSummary, Dataset, Definition, FilterValues, Page, Widget, WidgetType } from "./types";

const DEFAULT_SIZE: Record<WidgetType, { w: number; h: number }> = { visualization: { w: 3, h: 6 }, text: { w: 3, h: 2 }, filter: { w: 2, h: 2 }, image: { w: 2, h: 3 } };
/** Longest dashboard or page name the editor accepts (the API enforces the same limit). */
const MAX_NAME = 200;
/** Page tab look: the same gradient underline as the shell Tabs, built here because a tab also holds a rename field and a menu. */
const TAB = "relative -mb-px inline-flex h-9 items-center gap-1.5 px-1 text-[13px] font-medium after:absolute after:inset-x-0 after:bottom-0 after:h-0.5 after:rounded-full after:transition-opacity";
const TAB_ON = "text-[var(--text)] after:bg-[image:var(--grad-primary)] after:opacity-100 after:shadow-[0_0_10px_var(--accent)]";
const TAB_OFF = "text-[var(--muted)] after:bg-[var(--muted)] after:opacity-0 hover:text-[var(--text)] hover:after:opacity-40";

function freeSpot(widgets: Widget[], w: number, h: number): { x: number; y: number } {
  for (let y = 0; ; y++) {
    for (let x = 0; x + w <= GRID_COLS; x++) {
      if (!widgets.some((o) => x < o.x + o.w && x + w > o.x && y < o.y + o.h && y + h > o.y)) return { x, y };
    }
  }
}

function newWidget(type: WidgetType, widgets: Widget[], rect?: { x: number; y: number; w: number; h: number }): Widget {
  const size = rect && (rect.w > 1 || rect.h > 1) ? { w: rect.w, h: rect.h } : DEFAULT_SIZE[type];
  const pos = rect && (rect.w > 1 || rect.h > 1) ? { x: rect.x, y: rect.y } : rect ? { x: Math.min(rect.x, GRID_COLS - size.w), y: rect.y } : freeSpot(widgets, size.w, size.h);
  const base: Widget = { id: crypto.randomUUID().slice(0, 8), type, title: "", show_title: type === "filter", description: "", show_description: false, ...pos, ...size };
  if (type === "visualization") return { ...base, viz: emptyViz("bar") };
  if (type === "text") return { ...base, text: "" };
  if (type === "image") return { ...base, image: { url: "", alt: "", fit: "contain" } };
  return { ...base, filter: { kind: "single", bindings: [], allow_all: true, cascade: true, default: "" } };
}

/** Drops references to datasets that no longer exist. */
function sanitize(def: Definition): Definition {
  const ids = new Set(def.datasets.map((d) => d.id));
  const fix = (w: Widget): Widget => ({
    ...w,
    dataset_id: w.dataset_id && ids.has(w.dataset_id) ? w.dataset_id : undefined,
    filter: w.filter && { ...w.filter, bindings: w.filter.bindings.filter((b) => ids.has(b.dataset_id)) },
  });
  return { ...def, global_filters: def.global_filters.map(fix), pages: def.pages.map((p) => ({ ...p, widgets: p.widgets.map(fix) })) };
}

type View = { kind: "data" } | { kind: "page"; id: string } | { kind: "global" };

export default function DashboardEditor({ id }: { id: string }) {
  const router = useRouter();
  const { dash, def, loadError, loadStatus, mutate, undo, redo, canUndo, canRedo, autosave, settle, patchDash, setDash, defRef, revRef, conflict, reportConflict, resolveConflict } = useDashboardDoc(id, "edit");
  const [view, setView] = useState<View>({ kind: "page", id: "" });
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [armed, setArmed] = useState<WidgetType | null>(null);
  const [values, setValues] = useState<FilterValues>({});
  const [cross, setCross] = useState<CrossFilters>({});
  const [refreshKey, setRefreshKey] = useState(0);
  const [refreshedAt, setRefreshedAt] = useState<number | null>(null);
  const [now, setNow] = useState(0);
  const [committed, setCommitted] = useState<Record<string, { sql: string; at: number }> | null>(null);
  const [selectedDataset, setSelectedDataset] = useState<string | null>(null);
  const [dialog, setDialog] = useState<"publish" | "share" | "details" | "settings" | "certify" | "delete" | "replace" | null>(null);
  const [busy, setBusy] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [name, setName] = useState("");
  const [pageRename, setPageRename] = useState<string | null>(null);

  // eslint-disable-next-line react-hooks/set-state-in-effect -- the name input mirrors the saved name when it changes
  useEffect(() => { if (dash) setName(dash.name); }, [dash?.id, dash?.name]); // eslint-disable-line react-hooks/exhaustive-deps

  // first load: run every dataset once and land on the first page
  useEffect(() => {
    if (!def || !dash?.editable || committed !== null) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- one time initialisation once the definition has loaded
    setCommitted(Object.fromEntries(def.datasets.filter((d) => d.sql.trim()).map((d) => [d.id, { sql: d.sql, at: Date.now() }])));
    setView({ kind: "page", id: def.pages[0].id });
  }, [def, dash?.editable, committed]);

  const execDef = useMemo<Definition | null>(() => (def && committed ? { ...def, datasets: def.datasets.filter((d) => committed[d.id]).map((d) => ({ ...d, sql: committed[d.id].sql })) } : null), [def, committed]);
  const emptyDef = useMemo<Definition>(() => ({ version: 2, datasets: [], pages: [], global_filters: [], settings: { canvas_width: "fluid" } }), []);
  const states = useDatasetData(id, execDef ?? emptyDef, "edit", [], values, refreshKey, true);

  const page: Page | null = def ? def.pages.find((p) => view.kind === "page" && p.id === view.id) ?? def.pages[0] : null;
  const pageId = page?.id ?? "";
  const widgets = useMemo(() => (def && page ? (view.kind === "global" ? def.global_filters : page.widgets) : []), [def, page, view.kind]);
  const filters = useMemo(() => (def && page ? pageFilters(def, page.id) : []), [def, page]);
  const selected = widgets.find((w) => w.id === selectedId) ?? null;
  // A selection only counts while the widget that holds it is still on the canvas being edited.
  const crossActive = useMemo(() => Object.fromEntries(Object.entries(cross).filter(([wid]) => widgets.some((w) => w.id === wid))), [cross, widgets]);
  const onCross = useCallback((wid: string, f: CrossFilter | null) => setCross((s) => {
    const next = { ...s };
    if (f) next[wid] = f; else delete next[wid];
    return next;
  }), []);
  const themeSetting = def?.settings.theme;
  const theme = useMemo(() => dashboardTheme(def), [themeSetting]); // eslint-disable-line react-hooks/exhaustive-deps
  const setTheme = (next: ChartTheme, coalesce?: string) => mutate((d) => {
    const rest = { ...d.settings };
    delete rest.theme;
    return { ...d, settings: next.id === "default" ? rest : { ...rest, theme: next } };
  }, coalesce);

  const setWidgets = useCallback((fn: (w: Widget[]) => Widget[], coalesce?: string) => {
    mutate((d) => {
      if (view.kind === "global") return { ...d, global_filters: fn(d.global_filters) };
      return { ...d, pages: d.pages.map((p) => (p.id === pageId ? { ...p, widgets: fn(p.widgets) } : p)) };
    }, coalesce);
  }, [mutate, view.kind, pageId]);

  const patchWidget = (wid: string, patch: Partial<Widget>, coalesce?: string) => setWidgets((ws) => ws.map((w) => (w.id === wid ? { ...w, ...patch } : w)), coalesce);
  const addWidget = (type: WidgetType, rect?: { x: number; y: number; w: number; h: number }) => {
    const w = newWidget(type, widgets, rect);
    setWidgets((ws) => [...ws, w]);
    setSelectedId(w.id);
    setArmed(null);
  };
  const removeWidget = (wid: string) => { setWidgets((ws) => ws.filter((w) => w.id !== wid)); if (selectedId === wid) setSelectedId(null); };
  const duplicateWidget = (w: Widget) => {
    const spot = freeSpot(widgets, w.w, w.h);
    const copy = { ...w, ...spot, id: crypto.randomUUID().slice(0, 8) };
    setWidgets((ws) => [...ws, copy]);
    setSelectedId(copy.id);
  };

  const onLayout = (layout: Layout) => {
    const cur = defRef.current;
    if (!cur) return;
    const list = view.kind === "global" ? cur.global_filters : (cur.pages.find((p) => p.id === pageId) ?? cur.pages[0]).widgets;
    let changed = false;
    const next = list.map((w) => {
      const l = layout.find((x) => x.i === w.id);
      if (!l || (l.x === w.x && l.y === w.y && l.w === w.w && l.h === w.h)) return w;
      changed = true;
      return { ...w, x: l.x, y: l.y, w: l.w, h: l.h };
    });
    if (changed) setWidgets(() => next, "layout");
  };

  useEffect(() => { const t = window.setInterval(() => setNow(Date.now()), 30000); return () => window.clearInterval(t); }, []);

  // Edits are saved 0.9 s after the last change; closing or reloading the tab inside that window (or after a failed save) would lose them.
  const unsaved = autosave.status !== "saved";
  useEffect(() => {
    if (!unsaved) return;
    const guard = (e: BeforeUnloadEvent) => { e.preventDefault(); };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [unsaved]);

  // keyboard: undo/redo, delete, escape
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      const typing = t.matches("input, textarea, select, [contenteditable=true], .monaco-editor *");
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z" && !typing) { e.preventDefault(); if (e.shiftKey) redo(); else undo(); }
      else if ((e.key === "Delete" || e.key === "Backspace") && !typing && selectedId && view.kind !== "data") { e.preventDefault(); removeWidget(selectedId); }
      else if (e.key === "Escape" && !typing) { setArmed(null); setSelectedId(null); }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  });

  const call = async <T,>(fn: () => Promise<T>): Promise<T | null> => {
    try { return await fn(); } catch (e) { toast.error(e); return null; }
  };

  const rename = async () => {
    setRenaming(false);
    if (!dash || !name.trim() || name === dash.name) { setName(dash?.name ?? ""); return; }
    const r = await call(() => api<DashboardSummary>(`/api/dashboards/${id}`, { method: "PATCH", body: JSON.stringify({ name }) }));
    if (r) { patchDash(r); toast.success("Dashboard renamed"); } else setName(dash.name);
  };

  const publish = async (credentials: "publisher" | "viewer", notify: boolean) => {
    if (!dash || !defRef.current) return;
    setBusy(true);
    try {
      const saved = await settle();
      if (saved !== "saved") {
        setDialog(null);
        if (saved === "error") toast.error("Your latest edits could not be saved, so nothing was published. Try again once they are saved.");
        return;
      }
      const r = await api<DashboardSummary>(`/api/dashboards/${id}/publish`, { method: "POST", body: JSON.stringify({ credentials, notify, base_rev: revRef.current }), quiet: true });
      patchDash({ ...r, published_definition: defRef.current });
      setDialog(null);
      toast.success("Dashboard published", { action: { label: "View", href: `/dashboards/${id}/published` } });
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) { setDialog(null); reportConflict(e.message); } else toast.error(e);
    } finally { setBusy(false); }
  };

  const unpublish = async () => { const r = await call(() => api<DashboardSummary>(`/api/dashboards/${id}/publish`, { method: "DELETE" })); if (r) { patchDash({ ...r, published_definition: null }); toast.success("Dashboard unpublished"); } };
  const star = async () => { if (!dash) return; const r = await call(() => api<DashboardSummary>(`/api/dashboards/${id}`, { method: "PATCH", body: JSON.stringify({ starred: !dash.starred }) })); if (r) { patchDash(r); toast.success(r.starred ? "Added to favorites" : "Removed from favorites"); } };
  const changedSincePublish = !!dash?.published_definition && !!def && JSON.stringify(normalizeDefinition(dash.published_definition)) !== JSON.stringify(def);

  const exportFile = async () => {
    const r = await call(async () => {
      const x = await fetch(`${API}/api/dashboards/${id}/export`);
      if (!x.ok) throw new Error(((await x.json().catch(() => null)) as { detail?: string } | null)?.detail ?? "Export failed");
      return { text: await x.text(), notes: JSON.parse(x.headers.get("x-export-notes") ?? "[]") as { item: string; reason: string }[] };
    });
    if (!r) return;
    saveFile(`${dash?.name ?? "dashboard"}.lvdash.json`, r.text, "application/json");
    toast.success("Dashboard exported", r.notes.length === 0 ? undefined : {
      description: `${r.notes.length} setting${r.notes.length === 1 ? " has" : "s have"} no place in a Databricks file and ${r.notes.length === 1 ? "was" : "were"} left out: ${r.notes.slice(0, 3).map((n) => n.item).join("; ")}${r.notes.length > 3 ? "; and more" : ""}.`,
    });
  };
  const clone = async () => { const r = await call(() => api<DashboardSummary>(`/api/dashboards/${id}/duplicate`, { method: "POST" })); if (r) { router.push(`/dashboards/${r.id}`); toast.success("Dashboard cloned"); } };
  const trash = async () => {
    if (busy) return;
    setBusy(true);
    try {
      await api(`/api/dashboards/${id}`, { method: "DELETE" });
      setDialog(null);
      setBusy(false);
      router.push("/dashboards");
      toast.success(`Moved "${dash?.name}" to the Trash`, { action: { label: "Undo", onClick: () => { api(`/api/workspace/items/dashboard/${id}/restore`, { method: "POST" }).then(() => router.push(`/dashboards/${id}`)).catch((e) => toast.error(e)); } } });
    } catch (e) { toast.error(e); setBusy(false); setDialog(null); }
  };
  const discard = () => { if (dash?.published_definition) { mutate(() => dash.published_definition!); setCommitted(null); setSelectedId(null); toast.success("Changes discarded"); } };

  const runDataset = (dsId: string) => { const d = defRef.current?.datasets.find((x) => x.id === dsId); if (d) { setCommitted((c) => ({ ...(c ?? {}), [dsId]: { sql: d.sql, at: Date.now() } })); setRefreshKey((k) => k + 1); } };
  const cancelDataset = (dsId: string) => setCommitted((c) => { const n = { ...(c ?? {}) }; delete n[dsId]; return n; });
  const changeDatasets = (datasets: Dataset[], coalesce?: string) => mutate((d) => sanitize({ ...d, datasets }), coalesce);
  const addTable = (schema: string, table: string) => {
    const d: Dataset = { id: crypto.randomUUID().slice(0, 8), name: table, sql: `SELECT * FROM ${schema}.${table}`, catalog: "", schema: "", params: [] };
    changeDatasets([...(defRef.current?.datasets ?? []), d]);
    setSelectedDataset(d.id);
    setCommitted((c) => ({ ...(c ?? {}), [d.id]: { sql: d.sql, at: Date.now() } }));
    setView({ kind: "data" });
  };

  const addPage = () => {
    const p: Page = { id: crypto.randomUUID().slice(0, 8), name: "Untitled page", widgets: [] };
    mutate((d) => ({ ...d, pages: [...d.pages, p] }));
    setView({ kind: "page", id: p.id });
    setSelectedId(null);
  };

  const setScheduleCount = useCallback((n: number) => patchDash({ schedules: n }), [patchDash]);

  if (loadError) return <div role="alert" className="flex h-full items-center justify-center p-6"><ItemUnavailable status={loadStatus} what="dashboard" message={loadError} /></div>;
  if (!dash || !def || !page) return <div className="flex items-center gap-2 p-6 text-[var(--muted)]"><Spinner />Loading dashboard</div>;
  if (!dash.editable) {
    return <EmptyState className="h-full" title={`You can view ${dash.name} but not edit it`} description={dash.published ? "Ask the owner for edit access to change the draft." : "It has not been published yet, and only people who can edit it see the draft."}
      action={dash.published ? <Button variant="primary" href={`/dashboards/${id}/published`}>Open published dashboard</Button> : undefined} />;
  }

  const ranAt = Object.fromEntries(Object.entries(committed ?? {}).map(([k, v]) => [k, v.at]));
  const canvasView = view.kind !== "data";
  const kebab: MenuEntry[] = [
    { label: "Assign certification", icon: <Star />, onSelect: () => setDialog("certify") },
    { label: "Discard changes", disabled: !changedSincePublish, onSelect: discard },
    { label: "File actions", items: [
      { label: "Clone", onSelect: clone }, { label: "Export", onSelect: exportFile },
      { label: "Replace", onSelect: () => setDialog("replace") },
      { label: "Unpublish", disabled: !dash.published, onSelect: unpublish },
      ...(dash.my_level === "CAN_MANAGE" ? [{ label: "Move to trash", danger: true, onSelect: () => setDialog("delete") }] : []),
    ] },
    { label: "Settings", onSelect: () => setDialog("settings") },
    { label: "Dashboard details", onSelect: () => setDialog("details") },
  ];

  const tool = (type: WidgetType, label: string, icon: React.ReactNode) => <IconButton key={type} label={label} icon={icon} active={armed === type} onClick={() => setArmed(armed === type ? null : type)} />;

  return (
    <>
    <EmptyState className="h-full md:hidden" title="Open the editor on a wider screen" description="The canvas and its settings panel need more room than this window has. Widen the window, or view the dashboard here."
      action={dash.published ? <Button variant="primary" href={`/dashboards/${id}/published`}>View dashboard</Button> : undefined} />
    <div className="flex h-full min-h-0 flex-col bg-[var(--bg)] max-md:hidden">
      <header className="shrink-0 px-5 pt-3">
        <div className="flex min-h-8 items-center gap-2">
          <div className="flex min-w-0 flex-1 items-center gap-2">
            <Link href="/dashboards" aria-label="All dashboards" title="All dashboards" className="shrink-0 rounded-lg"><IconTile icon={<LayoutDashboard />} hue="cyan" size="md" glow /></Link>
            {renaming ? (
              <input autoFocus value={name} maxLength={MAX_NAME} aria-label="Dashboard name" onChange={(e) => setName(e.target.value)} onBlur={rename} onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); if (e.key === "Escape") { setName(dash.name); setRenaming(false); } }}
                className="h-8 min-w-[200px] rounded-md border border-[var(--accent)] bg-[var(--surface-2)] px-2 text-[20px] font-semibold leading-7 tracking-[-0.02em] shadow-[0_0_0_3px_var(--ring)] outline-none" />
            ) : (
              <button type="button" onClick={() => setRenaming(true)} title="Rename" className="min-w-0 cursor-pointer truncate rounded-md border border-transparent px-2 text-[20px] font-semibold leading-7 tracking-[-0.02em] hover:border-[var(--control-border)] hover:bg-[var(--hover)]">{dash.name}</button>
            )}
            <IconButton label={dash.starred ? "Remove from favorites" : "Add to favorites"} icon={<Star className={dash.starred ? "fill-[var(--warn)] text-[var(--warn)]" : ""} />} onClick={star} />
            {!dash.published ? <Badge dot>Draft</Badge> : changedSincePublish ? <Badge tone="warn" dot>Unpublished changes</Badge> : <Badge tone="ok" dot>Published</Badge>}
            {dash.published && <Button size="sm" icon={<Eye />} href={`/dashboards/${id}/published`} className="hidden h-6 px-2 lg:inline-flex">View published</Button>}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            <span className="mr-1 inline-flex items-center gap-1.5 text-[12px] text-[var(--muted)]" aria-live="polite">
              {autosave.status === "saving" && <><Spinner size={12} />Saving</>}
              {autosave.status === "error" && <span className="text-[var(--err)]" title={autosave.error ?? undefined}>Save failed</span>}
              {autosave.status === "dirty" && "Unsaved changes"}
            </span>
            <Menu align="end" trigger={<IconButton label="More actions" icon={<MoreVertical />} />} items={kebab} />
            {canvasView && (
              <Button variant="ghost" className="text-[var(--accent-text)]" icon={<RefreshCw />} onClick={() => { setRefreshKey((k) => k + 1); setRefreshedAt(Date.now()); setNow(Date.now()); }}>
                {refreshedAt ? `${Math.max(0, Math.floor((now - refreshedAt) / 60000))}m ago` : "Refresh"}
              </Button>
            )}
            <span className="hidden h-8 items-center gap-2 px-3 text-[var(--muted)] xl:inline-flex"><StatusDot tone="ok" title="Warehouse engine" />DuckDB</span>
            {canvasView && <ThemePicker theme={theme} onChange={setTheme} />}
            <SchedulePanel dashId={id} currentValues={serializeValues(allFilters(def), values)} pages={def.pages.map((p) => ({ id: p.id, name: p.name }))} onCount={setScheduleCount} />
            <Button onClick={() => setDialog("publish")}>Publish</Button>
            <Button variant="primary" onClick={() => setDialog("share")}>Share</Button>
          </div>
        </div>
        <div className="mt-2 flex h-9 items-end gap-5 border-b border-[var(--divider)]">
          <button type="button" role="tab" aria-selected={view.kind === "data"} onClick={() => setView({ kind: "data" })} className={cx(TAB, view.kind === "data" ? TAB_ON : TAB_OFF)}><Table2 size={16} />Data</button>
          <span className="mb-2 h-4 w-px bg-[var(--divider)]" />
          {def.pages.map((p) => {
            const active = view.kind !== "data" && p.id === page.id && view.kind !== "global";
            return (
              <div key={p.id} className={cx("group flex items-center", TAB, active ? TAB_ON : TAB_OFF)}>
                {pageRename === p.id ? (
                  <input autoFocus value={p.name} maxLength={MAX_NAME} aria-label="Page name" onChange={(e) => mutate((d) => ({ ...d, pages: d.pages.map((q) => (q.id === p.id ? { ...q, name: e.target.value } : q)) }), `page-${p.id}`)} onBlur={() => setPageRename(null)}
                    onKeyDown={(e) => { if (e.key === "Enter" || e.key === "Escape") e.currentTarget.blur(); }} className="h-6 w-[120px] rounded border border-[var(--accent)] bg-[var(--surface-2)] px-1.5 outline-none" />
                ) : (
                  <button type="button" role="tab" aria-selected={active} onClick={() => { setView({ kind: "page", id: p.id }); setSelectedId(null); setCross({}); }} onDoubleClick={() => setPageRename(p.id)} className="max-w-[180px] cursor-pointer truncate">{p.name}</button>
                )}
                <span className={cx("ml-1", active ? "" : "opacity-0 focus-within:opacity-100 group-hover:opacity-100")}>
                  <Menu trigger={<IconButton label="Page actions" icon={<MoreVertical />} size="sm" tooltip={false} />} items={[
                    { label: "Rename", onSelect: () => setPageRename(p.id) },
                    { label: "Duplicate", onSelect: () => { const c: Page = { id: crypto.randomUUID().slice(0, 8), name: `${p.name} copy`, widgets: p.widgets.map((w) => ({ ...w, id: crypto.randomUUID().slice(0, 8) })) }; mutate((d) => ({ ...d, pages: [...d.pages, c] })); setView({ kind: "page", id: c.id }); } },
                    { type: "separator" },
                    { label: "Delete", danger: true, disabled: def.pages.length < 2, onSelect: () => { mutate((d) => ({ ...d, pages: d.pages.filter((q) => q.id !== p.id) })); setView({ kind: "page", id: def.pages.find((q) => q.id !== p.id)!.id }); } },
                  ]} />
                </span>
              </div>
            );
          })}
          <IconButton label="Create new page" icon={<Plus />} onClick={addPage} className="mb-1" />
        </div>
      </header>
      {conflict && (
        <div role="alert" className="mx-5 mt-2 flex shrink-0 flex-wrap items-center gap-3 rounded-lg border border-[var(--err)] bg-[var(--surface-2)] px-4 py-3 text-[13px]">
          <span className="min-w-0 flex-1">{conflict}</span>
          <Button onClick={() => resolveConflict("theirs")}>Load their version</Button>
          <Button variant="primary" onClick={() => resolveConflict("mine")}>Keep mine</Button>
        </div>
      )}

      {view.kind === "data" ? (
        <div className="min-h-0 flex-1">
          <DataTab datasets={def.datasets} states={states} ranAt={ranAt} selectedId={selectedDataset} onSelect={setSelectedDataset} onChange={changeDatasets} onRun={runDataset} onCancel={cancelDataset} onAddTable={addTable} />
        </div>
      ) : (
        <div className="flex min-h-0 flex-1">
          <ChartThemeProvider theme={theme} className="flex min-h-0 min-w-0 flex-1">
          <div className="relative min-w-0 flex-1 overflow-auto bg-[var(--shell)]" onMouseDown={(e) => { if (e.target === e.currentTarget) setSelectedId(null); }}>
            <div className="sticky top-0 z-10 flex h-11 items-center gap-3 bg-[var(--shell)] px-5 pt-2">
              <Chip selected={view.kind === "global"} icon={<Filter />} onClick={() => { setView(view.kind === "global" ? { kind: "page", id: page.id } : { kind: "global" }); setSelectedId(null); }}>Global filters</Chip>
              {view.kind === "global" && <span className="text-[var(--muted)]">Filters added here apply to every page.</span>}
            </div>
            <div className="px-5 pb-28 pt-2" onMouseDown={(e) => { if (e.target === e.currentTarget) setSelectedId(null); }}>
              <div className="mx-auto" style={def.settings.canvas_width === "fixed" ? { maxWidth: 1200 } : undefined}>
                <Canvas widgets={widgets} edit selectedId={selectedId} armed={armed} onLayout={onLayout} onDraw={(r) => addWidget(armed ?? "visualization", r)}>
                  {widgets.map((w) => (
                    <div key={w.id} className={cx(selectedId === w.id && "is-selected")}>
                      <WidgetFrame widget={w} theme={theme} states={states} filters={filters} values={values} onFilter={(wid, v) => setValues((s) => ({ ...s, [wid]: v }))} cross={crossActive} onCross={onCross}
                        edit selected={selectedId === w.id} onSelect={() => setSelectedId(w.id)} onDuplicate={() => duplicateWidget(w)} onDelete={() => removeWidget(w.id)} onEditText={() => setSelectedId(w.id)} />
                    </div>
                  ))}
                </Canvas>
              </div>
              {widgets.length === 0 && (
                <div className="pointer-events-none absolute inset-x-0 top-[16%]">
                  <EmptyState art="chart" title={view.kind === "global" ? "Add a global filter" : def.datasets.length === 0 ? "Start with your data" : "Add your first widget"}
                    description={view.kind === "global" ? "Choose the filter tool below, then draw a filter on the canvas." : def.datasets.length === 0 ? "Open the Data tab and add a table or write a SQL dataset, then come back to build charts." : "Pick a tool below and draw on the canvas to add a visualization, text, filter or image."}
                    action={def.datasets.length === 0 ? <Button className="pointer-events-auto" variant="primary" onClick={() => setView({ kind: "data" })}>Open the Data tab</Button> : undefined} />
                </div>
              )}
            </div>
            <div className="pointer-events-none sticky bottom-4 z-30 flex flex-col items-center gap-1">
              {widgets.length === 0 && <div className="flex flex-col items-center text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Create manually<ArrowDown size={16} /></div>}
              <div className="ls-glass pointer-events-auto flex items-center gap-1 rounded-xl border border-[var(--line-strong)] p-1 shadow-[var(--shadow-menu)]">
                <IconButton label="Select" icon={<MousePointer2 />} active={armed === null} onClick={() => setArmed(null)} />
                {tool("visualization", "Add a visualization", <ChartLine />)}
                {view.kind !== "global" && tool("text", "Add a text box", <Type />)}
                {tool("filter", "Add a filter (field/parameter)", <Filter />)}
                {view.kind !== "global" && tool("image", "Add an image", <ImageIcon />)}
                <span className="mx-1 h-5 w-px bg-[var(--divider)]" />
                <Tooltip label="Undo (⌘Z)"><IconButton label="Undo" icon={<Undo2 />} tooltip={false} disabled={!canUndo} onClick={undo} /></Tooltip>
                <Tooltip label="Redo (Shift+⌘Z)"><IconButton label="Redo" icon={<Redo2 />} tooltip={false} disabled={!canRedo} onClick={redo} /></Tooltip>
              </div>
            </div>
          </div>
          </ChartThemeProvider>
          <ConfigPanel widget={selected} datasets={def.datasets} states={states} onChange={(p, c) => selected && patchWidget(selected.id, p, c)} onDuplicate={() => selected && duplicateWidget(selected)} onDelete={() => selected && removeWidget(selected.id)} onSettings={() => setDialog("settings")} />
        </div>
      )}

      {dialog === "publish" && <PublishDialog dash={dash} busy={busy} onPublish={publish} onClose={() => setDialog(null)} />}
      {dialog === "share" && <DashboardAccessDialog dash={dash} onClose={() => setDialog(null)} />}
      {dialog === "details" && <DetailsDialog dash={dash} onClose={() => setDialog(null)} />}
      {dialog === "settings" && <SettingsDialog def={def} onChange={(settings) => mutate((d) => ({ ...d, settings }))} onClose={() => setDialog(null)} />}
      {dialog === "certify" && <CertifyDialog dash={dash} onClose={() => setDialog(null)} onDone={(c) => { setDash({ ...dash, certification: c ? "certified" : null }); setDialog(null); }} />}
      {dialog === "delete" && (
        <Dialog title="Move dashboard to trash" onClose={() => !busy && setDialog(null)} footer={<><Button onClick={() => setDialog(null)} disabled={busy}>Cancel</Button>
          <Button variant="danger" loading={busy} onClick={() => void trash()}>Move to trash</Button></>}>
          <p><span className="break-words font-semibold">{dash.name}</span> moves to the Trash. It stays there for 30 days, and you can restore it from the workspace Trash until then.</p>
          <p className="mt-2 text-[var(--muted)]">While it is in the Trash nobody can open it, its published version is not shown, and its refresh schedules are paused.</p>
        </Dialog>
      )}
      {dialog === "replace" && (
        <ImportDialog mode="replace" onClose={() => setDialog(null)}
          onReplace={(definition) => { mutate(() => normalizeDefinition(definition)); setCommitted(null); setSelectedId(null); setDialog(null); toast.success("Draft replaced from file"); }} />
      )}
    </div>
    </>
  );
}
