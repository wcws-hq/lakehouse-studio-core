// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { BarChart3, Eye, EyeOff, LineChart as LineIcon, Plus, RefreshCw, ScatterChart as ScatterIcon, Spline } from "lucide-react";
import { Button, EmptyState, IconButton, Menu, Skeleton, Spinner } from "@/components/shell";
import { SearchBox, linkCls } from "@/components/ml/ui";
import { uniqueLabels } from "../compare/axes";
import { RunDot } from "../parts";
import { useStored } from "../storage";
import type { RunRow } from "../types";
import type { Brush } from "./brush";
import { ChartCard } from "./ChartCard";
import { BrushBanner } from "./ParallelPlot";
import { ChartDialog } from "./ChartDialog";
import { useRunColor } from "./colors";
import { KIND_LABEL, autoCharts, chartsKey, isSystem, newChart, type ChartCfg, type ChartKind } from "./config";
import { useMetricHistory } from "./useHistory";

const KIND_ICON: Record<ChartKind, React.ReactNode> = { line: <LineIcon />, bar: <BarChart3 />, scatter: <ScatterIcon />, parallel: <Spline /> };
const MAX_AUTO_KEYS = 30;

/**
 * Left run list (eye toggles = legend) next to a grid of configurable charts, persisted per experiment in localStorage.
 * A parallel coordinates brush (`brushedRunIds`) restricts the other charts to the brushed runs and dims the others in the list.
 */
export function ChartsView({ experimentId, runs, keys, brushes, brushedRunIds, onBrush, onClearBrushes }: {
  experimentId: string; runs: RunRow[]; keys: { metric: string[]; param: string[] };
  brushes: Record<string, Brush>; brushedRunIds: ReadonlySet<string> | null; onBrush: (chartId: string, brush: Brush | null) => void; onClearBrushes: () => void;
}) {
  const router = useRouter();
  const runColor = useRunColor();
  const [saved, saveCharts] = useStored<ChartCfg[]>(chartsKey(experimentId));
  const [hiddenIds, saveHidden] = useStored<string[]>(`${chartsKey(experimentId)}.hidden`);
  const [runQuery, setRunQuery] = useState("");
  const [editing, setEditing] = useState<{ cfg: ChartCfg; isNew: boolean } | null>(null);
  const hidden = useMemo(() => new Set(hiddenIds ?? []), [hiddenIds]);

  const visible = useMemo(() => runs.filter((r) => !hidden.has(r.run_id)), [runs, hidden]);
  const scoped = useMemo(() => (brushedRunIds ? visible.filter((r) => brushedRunIds.has(r.run_id)) : visible), [visible, brushedRunIds]);
  const labels = useMemo(() => uniqueLabels(runs), [runs]);
  const runIds = useMemo(() => runs.map((r) => r.run_id), [runs]);
  const wantKeys = useMemo(() => {
    if (saved === null) return keys.metric.filter((k) => !isSystem(k)).slice(0, MAX_AUTO_KEYS);
    return [...new Set(saved.filter((c) => c.kind === "line").flatMap((c) => c.metrics))];
  }, [saved, keys.metric]);
  const history = useMetricHistory(experimentId, runIds, wantKeys);
  const charts = useMemo(() => saved ?? autoCharts(keys.metric, history.data), [saved, keys.metric, history.data]);
  const waiting = saved === null && history.loading && Object.keys(history.data).length === 0;

  const commit = (next: ChartCfg[]) => saveCharts(next);
  const upsert = (cfg: ChartCfg) => commit(charts.some((c) => c.id === cfg.id) ? charts.map((c) => (c.id === cfg.id ? cfg : c)) : [...charts, cfg]);
  const toggle = (id: string) => saveHidden(hidden.has(id) ? [...hidden].filter((h) => h !== id) : [...hidden, id]);
  const shown = runs.filter((r) => r.name.toLowerCase().includes(runQuery.toLowerCase()) || r.run_id.startsWith(runQuery));
  const openRun = (id: string) => router.push(`/experiments/${experimentId}/runs/${id}`);
  const remove = (id: string) => { commit(charts.filter((c) => c.id !== id)); onBrush(id, null); };

  const dialog = editing && (
    <ChartDialog key={editing.cfg.id} initial={editing.cfg} isNew={editing.isNew} metricKeys={keys.metric} paramKeys={keys.param}
      onClose={() => setEditing(null)} onSave={(cfg) => { upsert(cfg); setEditing(null); }} />
  );

  return (
    <div className="flex gap-4" style={{ minHeight: 420 }}>
      <aside className="sticky top-4 flex w-[260px] shrink-0 flex-col self-start overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]" style={{ maxHeight: "calc(100vh - 120px)" }}>
        <div className="flex items-center justify-between bg-[var(--raised)] px-3 pb-1 pt-2.5">
          <span className="font-semibold">Runs</span>
          <span className="text-[12px] text-[var(--muted)]">{scoped.length} of {runs.length} shown</span>
        </div>
        <div className="px-2 pb-2"><SearchBox value={runQuery} onChange={setRunQuery} placeholder="Search runs" className="h-7" /></div>
        <div className="flex gap-3 px-3 pb-2 text-[12px]">
          <button type="button" className={linkCls} onClick={() => saveHidden(null)}>Show all</button>
          <button type="button" className={linkCls} onClick={() => saveHidden(runs.map((r) => r.run_id))}>Hide all</button>
        </div>
        <ul className="min-h-0 flex-1 overflow-auto border-t border-[var(--divider)]">
          {shown.map((r) => {
            const off = hidden.has(r.run_id);
            const outside = brushedRunIds !== null && !brushedRunIds.has(r.run_id);
            return (
              <li key={r.run_id} className={`flex h-8 items-center gap-1 px-1 hover:bg-[var(--hover)] ${outside ? "opacity-40" : ""}`}>
                <IconButton size="sm" label={off ? "Show run in charts" : "Hide run from charts"} icon={off ? <EyeOff /> : <Eye />} onClick={() => toggle(r.run_id)} />
                <RunDot color={off ? "var(--border)" : runColor(r.run_id)} />
                <Link href={`/experiments/${experimentId}/runs/${r.run_id}`} className={`${off ? "text-[var(--muted)]" : ""} min-w-0 flex-1 truncate hover:underline`} title={r.name}>{r.name || r.run_id.slice(0, 8)}</Link>
              </li>
            );
          })}
          {shown.length === 0 && <li className="px-3 py-3 text-[var(--muted)]">No runs match</li>}
        </ul>
      </aside>

      <div className="min-w-0 flex-1">
        <div className="mb-3 flex items-center gap-2">
          <Menu trigger={<Button icon={<Plus />}>Add chart</Button>}
            items={(Object.keys(KIND_LABEL) as ChartKind[]).map((k) => ({ label: KIND_LABEL[k], icon: KIND_ICON[k], onSelect: () => setEditing({ cfg: newChart(k, k === "line" || k === "bar" ? { metrics: keys.metric.filter((m) => !isSystem(m)).slice(0, 1) } : {}), isNew: true }) }))} />
          {saved !== null && <Button variant="ghost" onClick={() => { saveCharts(null); Object.keys(brushes).forEach((id) => onBrush(id, null)); }}>Reset charts</Button>}
          <IconButton label="Refresh chart data" icon={<RefreshCw />} onClick={history.reload} />
          {history.loading && <Spinner size={16} />}
          {history.error && <span className="truncate text-[var(--err)]" title={history.error}>{history.error}</span>}
          {brushedRunIds !== null && <span className="ml-auto"><BrushBanner count={runs.filter((r) => brushedRunIds.has(r.run_id)).length} total={runs.length} onClear={onClearBrushes} /></span>}
        </div>

        {waiting && <div role="status" aria-label="Loading metric history" className="grid gap-4" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(420px, 1fr))" }}><Skeleton className="h-[330px]" /><Skeleton className="h-[330px]" /></div>}
        {!waiting && charts.length === 0 && (
          <EmptyState art="chart" title="No charts yet"
            description={keys.metric.length === 0 ? "The loaded runs have no logged metrics yet. Add a scatter or parallel coordinates chart to compare parameters." : "Use Add chart to create one."} />
        )}
        <div className="grid gap-4" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(420px, 1fr))" }}>
          {!waiting && charts.map((cfg) => (
            <ChartCard key={cfg.id} cfg={cfg} runs={scoped} allRuns={visible} history={history.data} loading={history.loading} labels={labels}
              brush={brushes[cfg.id] ?? null} onBrush={(b) => onBrush(cfg.id, b)} onOpenRun={openRun}
              onEdit={() => setEditing({ cfg, isNew: false })} onUpdate={(patch) => upsert({ ...cfg, ...patch })}
              onDuplicate={() => commit([...charts, { ...cfg, id: newChart(cfg.kind).id }])} onDelete={() => remove(cfg.id)} />
          ))}
        </div>
      </div>
      {dialog}
    </div>
  );
}
