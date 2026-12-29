// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ItemUnavailable } from "@/components/workspace/privacy";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Copy, Download, ExternalLink, Info, LayoutDashboard, MoreVertical, Pencil, RefreshCw, Star, Maximize, BadgeCheck } from "lucide-react";
import { api } from "@/app/lib";
import { useCanChange } from "@/components/auth/session";
import { ChartThemeProvider } from "@/components/charts";
import { useAiStatus } from "@/components/ai/useAiStatus";
import { VyxIcon } from "@/components/ai/vyx/VyxIcon";
import { Badge, Button, EmptyState, IconButton, IconTile, Menu, Spinner, Tabs, toast } from "@/components/shell";
import Canvas from "./Canvas";
import { CertifyDialog, DetailsDialog, DashboardAccessDialog } from "./Dialogs";
import FilterControl from "./FilterControl";
import InsightsPanel from "./InsightsPanel";
import SchedulePanel from "./SchedulePanel";
import WidgetFrame from "./WidgetFrame";
import { allFilters, pageFilters, serializeValues } from "./filters";
import { dashboardTheme } from "./normalize";
import { useDashboardDoc } from "./useDashboardDoc";
import { useDatasetData } from "./useDatasetData";
import { usePdfDownload } from "./usePdfDownload";
import { useCapabilities } from "@/components/shell/useCapabilities";
import type { CrossFilter, CrossFilters, DashboardSummary, FilterValue, FilterValues, InsightsRequest, Page } from "./types";

function ago(t: number, now: number): string {
  const m = Math.floor((now - t) / 60000);
  return m < 1 ? "Just now" : m < 60 ? `${m}m ago` : `${Math.floor(m / 60)}h ago`;
}

/** `embedded`: the page is framed by another site (the Embed snippet): no workspace navigation, no actions on the dashboard itself, light unless the framing page asks for another colour scheme. */
export default function DashboardViewer({ id, embedded = false }: { id: string; embedded?: boolean }) {
  const router = useRouter();
  const [cloning, setCloning] = useState(false);
  const canChange = useCanChange(); // a read-only role may view and subscribe but not make a copy
  const { dash, def, loadError, loadStatus, patchDash, setDash } = useDashboardDoc(id, "view");
  useEffect(() => {
    if (!embedded) return;
    const asked = new URLSearchParams(window.location.search).get("colorScheme"); // "light" (the default), "dark" or "light dark" (follow the browser), like Databricks
    document.documentElement.dataset.theme = asked === "dark" ? "dark" : asked === "light dark" && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }, [embedded]);
  const [pageId, setPageId] = useState<string | null>(null);
  const [values, setValues] = useState<FilterValues>({});
  const [cross, setCross] = useState<CrossFilters>({});
  const [refreshKey, setRefreshKey] = useState(0);
  const [refreshedAt, setRefreshedAt] = useState(() => Date.now());
  const [now, setNow] = useState(() => Date.now());
  const [dialog, setDialog] = useState<"share" | "info" | "certify" | null>(null);
  const pdf = usePdfDownload(id);
  const [insights, setInsights] = useState<InsightsRequest | null>(null);
  const ai = useAiStatus();
  const { resultsDownload } = useCapabilities();
  const [scheduleCount, setScheduleCount] = useState(0);

  useEffect(() => { const t = window.setInterval(() => setNow(Date.now()), 30000); return () => window.clearInterval(t); }, []);

  const page: Page | null = def ? def.pages.find((p) => p.id === pageId) ?? def.pages[0] : null;
  const shownPages = useMemo(() => (def && page ? [page] : []), [def, page]);
  const emptyDef = useMemo(() => ({ version: 2 as const, datasets: [], pages: [], global_filters: [], settings: { canvas_width: "fluid" as const } }), []);
  const themeSetting = def?.settings.theme;
  const theme = useMemo(() => dashboardTheme(def), [themeSetting]); // eslint-disable-line react-hooks/exhaustive-deps
  const states = useDatasetData(id, def ?? emptyDef, "view", shownPages.map((p) => p.id), values, refreshKey);
  const globalFilters = def?.global_filters ?? [];
  const filters = useMemo(() => (def && page ? pageFilters(def, page.id) : []), [def, page]);
  const onFilter = useCallback((wid: string, v: FilterValue) => setValues((s) => ({ ...s, [wid]: v })), []);
  const onCross = useCallback((wid: string, f: CrossFilter | null) => setCross((s) => {
    const next = { ...s };
    if (f) next[wid] = f; else delete next[wid];
    return next;
  }), []);
  const filtersByPage = useMemo(() => Object.fromEntries((def?.pages ?? []).map((p) => [p.id, pageFilters(def!, p.id)])), [def]);

  if (embedded && loadStatus === 401) {
    return <EmptyState className="h-full" title="Sign in to see this dashboard" description="This dashboard is only shown to people who have access to it. Sign in to Lakehouse Studio in a new tab, then reload this page."
      action={<Button variant="primary" href={`/dashboards/${id}/published`} target="_blank" rel="noopener noreferrer">Open Lakehouse Studio</Button>} />;
  }
  if (loadError) return <div role="alert" className="flex h-full items-center justify-center p-6"><ItemUnavailable status={loadStatus} what="dashboard" message={loadError} /></div>;
  if (!dash) return <div className="flex items-center gap-2 p-6 text-[var(--muted)]"><Spinner />Loading dashboard</div>;
  if (!def || !page) {
    return <EmptyState title={`${dash.name} is not published`} description="Publish the draft from the editor to view it here." action={<Button variant="primary" href={`/dashboards/${id}`}>Open draft</Button>} className="h-full" />;
  }

  const star = async () => {
    try {
      const r = await api<DashboardSummary>(`/api/dashboards/${id}`, { method: "PATCH", body: JSON.stringify({ starred: !dash.starred }) });
      patchDash(r);
      toast.success(r.starred ? "Added to favorites" : "Removed from favorites");
    } catch (e) { toast.error(e); }
  };
  const clone = async () => {
    if (cloning) return;
    setCloning(true);
    try {
      const copy = await api<DashboardSummary>(`/api/dashboards/${id}/duplicate`, { method: "POST" });
      toast.success("Dashboard cloned");
      router.push(`/dashboards/${copy.id}`);
    } catch (e) { toast.error(e); setCloning(false); }
  };
  const refresh = () => { setRefreshKey((k) => k + 1); setRefreshedAt(Date.now()); setNow(Date.now()); };
  const insightsOff = ai.data && !ai.data.ready ? "Needs an AI model. Ask an administrator to set one up." : undefined;
  const pageCharts = page.widgets.filter((w) => w.type === "visualization" && w.viz && w.dataset_id);
  const openInsights = (widget: { id: string; title: string } | null) => setInsights({
    pageId: page.id, pageName: page.name, widget, filters: serializeValues(allFilters(def), values),
    charts: Object.fromEntries(pageCharts.map((w) => [w.id, w.title || "Untitled chart"])),
  });

  return (
    <ChartThemeProvider theme={theme} className="print-root flex h-full min-h-0 flex-col bg-[var(--bg)]">
      <header className={`no-print shrink-0 px-5 pt-3 ${def.pages.length > 1 ? "" : "border-b border-[var(--divider)] pb-3"}`}>
        <div className="flex min-h-8 flex-wrap items-center gap-x-2 gap-y-1">
          <div className="flex min-w-[200px] flex-1 items-center gap-2">
            {embedded
              ? <span className="shrink-0"><IconTile icon={<LayoutDashboard />} hue="cyan" size="md" glow /></span>
              : <Link href="/dashboards" aria-label="All dashboards" title="All dashboards" className="shrink-0 rounded-lg"><IconTile icon={<LayoutDashboard />} hue="cyan" size="md" glow /></Link>}
            <h1 className="min-w-0 truncate text-[20px] font-semibold leading-7 tracking-[-0.02em]" title={dash.name}>{dash.name}</h1>
            {dash.certification === "certified" && <Badge tone="info" icon={<BadgeCheck />}>Certified</Badge>}
            {!embedded && <IconButton label={dash.starred ? "Remove from favorites" : "Add to favorites"} icon={<Star className={dash.starred ? "fill-[var(--warn)] text-[var(--warn)]" : ""} />} onClick={star} />}
            {!embedded && dash.editable && <Button size="sm" icon={<Pencil />} href={`/dashboards/${id}`} className="h-6 px-2">Edit draft</Button>}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            <Menu align="end" trigger={<IconButton label="More actions" icon={<MoreVertical />} />} items={[
              { label: "Fullscreen", icon: <Maximize />, onSelect: () => { document.documentElement.requestFullscreen?.().catch(() => undefined); } },
              ...(!embedded ? [{ label: "Insights", icon: <VyxIcon />, description: insightsOff ?? (pageCharts.length === 0 ? "This page has no charts" : undefined), disabled: !!insightsOff || pageCharts.length === 0, onSelect: () => openInsights(null) }] : []),
              ...(resultsDownload ? [{ label: "Download PDF", icon: <Download />, disabled: pdf.busy, onSelect: () => { void pdf.download({ filters: serializeValues(allFilters(def), values) }); } }] : []),
              ...(resultsDownload && def.pages.length > 1 ? [{ label: "Download PDF of this page", icon: <Download />, disabled: pdf.busy, onSelect: () => { void pdf.download({ pageId: page.id, filters: serializeValues(allFilters(def), values) }); } }] : []),
              ...(embedded ? [{ label: "Open in Lakehouse Studio", icon: <ExternalLink />, onSelect: () => { window.open(`/dashboards/${id}/published`, "_blank", "noopener,noreferrer"); } }] : [{ label: "Clone", icon: <Copy />, disabled: cloning || !canChange, onSelect: clone }]),
              ...(!embedded && dash.editable ? [{ label: "Assign certification", icon: <BadgeCheck />, onSelect: () => setDialog("certify") }] : []),
              { label: "Info", icon: <Info />, onSelect: () => setDialog("info") },
            ]} />
            {pdf.busy && <span role="status" className="inline-flex items-center gap-1.5 px-1 text-[12px] text-[var(--muted)]"><Spinner size={14} />Preparing PDF</span>}
            <Button variant="ghost" className="text-[var(--accent-text)]" icon={<RefreshCw />} onClick={refresh}>{ago(refreshedAt, now)}</Button>
            {!embedded && <SchedulePanel dashId={id} currentValues={serializeValues(allFilters(def), values)} pages={def.pages.map((p) => ({ id: p.id, name: p.name }))} onCount={setScheduleCount} readOnly={!dash.editable} />}
            {!embedded && <Button variant="primary" onClick={() => setDialog("share")}>Share</Button>}
          </div>
        </div>
        {def.pages.length > 1 && (
          <Tabs className="mt-2" tabs={def.pages.map((p) => ({ value: p.id, label: p.name }))} value={page.id} onChange={(v) => { setPageId(v); setCross({}); }} />
        )}
      </header>
      <div className="min-h-0 flex-1 overflow-auto bg-[var(--shell)] px-5 py-4">
        {globalFilters.length > 0 && (
          <div className="ls-widget mx-auto mb-3 flex flex-wrap gap-3 rounded-lg p-3" style={def.settings.canvas_width === "fixed" ? { maxWidth: 1200 } : undefined}>
            {globalFilters.map((w) => (
              <div key={w.id} className="w-[220px]">
                {w.title && <div className="mb-1 truncate text-[13px] font-semibold">{w.title}</div>}
                <div className="[&>div]:px-0 [&>div]:pb-0"><FilterControl widget={w} states={states} filters={filters} values={values} label={w.title} onChange={(v) => onFilter(w.id, v)} /></div>
              </div>
            ))}
          </div>
        )}
        {shownPages.map((p) => (
          <div key={p.id} className="print-page mx-auto" style={def.settings.canvas_width === "fixed" ? { maxWidth: 1200 } : undefined}>
            {p.widgets.length === 0 ? <EmptyState art="chart" compact title="This page has no widgets" /> : (
              <Canvas widgets={p.widgets} edit={false} selectedId={null} armed={null} minRows={1} onLayout={() => undefined} onDraw={() => undefined}>
                {p.widgets.map((w) => (
                  <div key={w.id}><WidgetFrame widget={w} theme={theme} states={states} filters={filtersByPage[p.id]} values={values} onFilter={onFilter} cross={cross} onCross={onCross} edit={false} selected={false} onSelect={() => undefined}
                    onInsights={embedded ? undefined : () => openInsights({ id: w.id, title: w.title })} insightsOff={insightsOff} /></div>
                ))}
              </Canvas>
            )}
          </div>
        ))}
      </div>
      {dialog === "share" && <DashboardAccessDialog dash={dash} onClose={() => setDialog(null)} />}
      {insights && <InsightsPanel dashId={id} request={insights} onClose={() => setInsights(null)} />}
      {dialog === "info" && <DetailsDialog dash={{ ...dash, schedules: scheduleCount }} onClose={() => setDialog(null)} />}
      {dialog === "certify" && <CertifyDialog dash={dash} onClose={() => setDialog(null)} onDone={(c) => { setDash({ ...dash, certification: c ? "certified" : null }); setDialog(null); }} />}
    </ChartThemeProvider>
  );
}
