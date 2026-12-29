// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { Columns3, Info, RefreshCw, Rows3, Timer, TriangleAlert, Activity, Layers } from "lucide-react";
import { ChartActions, VizChart, paletteColor, useChartEnv, useChartPalette, type CartesianSpec, type ChartHandle } from "@/components/charts";
import { api } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import { Button, Dialog, EmptyState, IconButton, Select, Table, type Column } from "@/components/shell";
import { ButtonGroup } from "@/components/ml/ui";
import Notice from "../Notice";
import type { WarehouseQuery } from "../types";
import { Pagination, Panel, Person, QueryStatus, StatCard, usePaging, WarehouseState } from "../ui";
import { fmtAgo, fmtDuration, fmtStamp, RANGES, type Monitoring, type WhDetail } from "./model";

function ChartCard({ title, info, color, label, line, spec, loadedAt, now }: {
  title: string; info?: string; color: string | undefined; label: string; line?: boolean; spec: CartesianSpec | null; loadedAt: number | null; now: number;
}) {
  const handle = useRef<ChartHandle>(null);
  return (
    <Panel title={<span className="flex items-center gap-1.5">{title}{info && <span title={info} className="inline-flex text-[var(--muted)]"><Info size={14} aria-label={info} /></span>}</span>}
      actions={<ChartActions handle={handle} spec={spec} name={title} />}>
      <section aria-label={title}>
        <div className="flex items-center gap-2 text-[12px] text-[var(--muted)]">
          {line ? <span className="inline-block h-0.5 w-4 rounded-full" style={{ background: color }} /> : <span className="inline-block size-2.5 rounded-[3px]" style={{ background: color }} />}{label}
        </div>
        <div className="mt-2 h-[226px]"><VizChart ref={handle} spec={spec} ariaLabel={title} empty="No data in this time range." /></div>
        <div className="mt-1 flex items-center gap-1 text-[12px] text-[var(--muted)]"><RefreshCw size={11} aria-hidden />{loadedAt ? fmtAgo(now - loadedAt) : "Loading"}</div>
      </section>
    </Panel>
  );
}

/** Like useFetch, but also reports when the data last arrived so the cards can say "2 minutes ago". */
function usePolled<T>(path: string, ms: number) {
  const [state, setState] = useState<{ data: T | null; error: string | null; at: number | null }>({ data: null, error: null, at: null });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let alive = true;
    const load = () => api<T>(path)
      .then((data) => { if (alive) setState({ data, error: null, at: Date.now() }); })
      .catch((e: Error) => { if (alive) setState((s) => ({ ...s, error: e.message })); });
    load();
    const id = setInterval(load, ms);
    return () => { alive = false; clearInterval(id); };
  }, [path, ms, tick]);
  return { ...state, reload: () => setTick((t) => t + 1) };
}

export default function MonitoringTab({ w, reloadWarehouse }: { w: WhDetail; reloadWarehouse: () => void }) {
  const [minutes, setMinutes] = useState(480);
  const [stacked, setStacked] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const mon = usePolled<Monitoring>(`/api/warehouses/${w.id}/monitoring?minutes=${minutes}`, 15000);
  const loadedAt = mon.at;
  const queries = useFetch<WarehouseQuery[]>(`/api/warehouses/${w.id}/queries?limit=200`, 15000);
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 10000); return () => clearInterval(id); }, []);
  useEffect(() => { if (window.location.hash === "#history") document.getElementById("history")?.scrollIntoView(); }, []);

  const data = mon.data;
  const inRange = (queries.data ?? []).filter((q) => !data || new Date(q.started_at).getTime() >= data.start);
  const paging = usePaging(inRange.length);
  const [open, setOpen] = useState<WarehouseQuery | null>(null);

  const tokens = useChartEnv()?.tokens;
  const palette = useChartPalette();
  const colors = { running: tokens?.accent, rate: tokens?.ok, clusters: paletteColor(palette, 1) };
  const maxClusters = w.max_clusters;
  const specs = useMemo(() => {
    if (!data || data.points.length === 0) return null;
    const pts = data.points;
    const clock = (t: number) => {
      const d = new Date(t);
      const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
      return d.getHours() === 0 && d.getMinutes() === 0 ? `${time}\n${d.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" })}` : time;
    };
    const whole = (v: number) => (Number.isInteger(v) ? String(v) : "");
    const base = { type: "cartesian" as const, xKind: "time" as const, stack: "none" as const, legend: "hidden" as const, x: { format: clock }, tipTitle: (t: number) => new Date(t).toLocaleString() };
    const peakMax = Math.max(1, ...pts.map((p) => p.peak_running));
    const rateMax = Math.max(1, Math.ceil(Math.max(0, ...pts.map((p) => p.completed_per_min))));
    const clusterMax = Math.max(1, maxClusters, ...pts.map((p) => p.clusters));
    return {
      peak: { ...base, y: { format: whole, min: 0, max: peakMax }, series: [{ name: "Peak running", kind: "bar", points: pts.map((p) => [p.t, p.peak_running]), color: colors.running }] } satisfies CartesianSpec,
      rate: { ...base, y: { format: whole, min: 0, max: rateMax }, smooth: true, series: [{ name: "Queries/min", kind: "line", points: pts.map((p) => [p.t, p.completed_per_min]), color: colors.rate, width: 1.5, symbols: "never" }] } satisfies CartesianSpec,
      clusters: { ...base, y: { format: whole, min: 0, max: clusterMax }, series: [{ name: "Cluster count", kind: "line", step: "end", points: pts.map((p) => [p.t, p.clusters]), color: colors.clusters, width: 1.5, symbols: "never" }] } satisfies CartesianSpec,
    };
  }, [data, maxClusters, colors.running, colors.rate, colors.clusters]);

  const history: Column<WarehouseQuery>[] = [
    { key: "query", header: "Query", cell: (q) => (
      <span className="flex items-center gap-2"><QueryStatus status={q.status} /><span className="mono truncate text-[12px] text-[var(--accent-text)]" title={q.statement}>{q.statement.replace(/\s+/g, " ")}</span></span>
    ) },
    { key: "started", header: "Started at", width: "190px", cell: (q) => fmtStamp(q.started_at) },
    { key: "duration", header: "Duration", width: "110px", align: "right", cell: (q) => fmtDuration(q.duration_ms) },
    { key: "rows", header: "Rows", width: "80px", align: "right", cell: (q) => q.row_count ?? <span className="text-[var(--faint)]">None</span> },
    { key: "user", header: "User", width: "190px", cell: (q) => <Person name={q.user} /> },
  ];

  return (
    <div className="flex flex-col gap-4 pb-8 pt-4">
      {(mon.error || queries.error) && <Notice>{mon.error ?? queries.error}</Notice>}
      <div className="grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-3">
        <StatCard icon={<Activity />} hue="emerald" label="Status" value={<WarehouseState state={w.state} />} />
        <StatCard icon={<Timer />} hue="cyan" label="Running queries" value={`${w.active_queries} / ${w.max_queries}`} />
        <StatCard icon={<Layers />} hue="violet" label="Clusters" value={`${w.active_clusters} of ${w.max_clusters}`} />
        <StatCard icon={<TriangleAlert />} hue={data && data.totals.failed > 0 ? "rose" : "amber"} label="Failed queries" value={data ? data.totals.failed : "-"} />
      </div>
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Select aria-label="Time range" value={String(minutes)} onChange={(v) => setMinutes(Number(v))} className="w-[170px]"
            options={RANGES.map((r) => ({ value: String(r.minutes), label: r.label }))} />
          <IconButton label="Refresh" icon={<RefreshCw />} className="border border-[var(--control-border)]" onClick={() => { mon.reload(); queries.reload(); reloadWarehouse(); }} />
        </div>
        <ButtonGroup value={stacked ? "stacked" : "side"} onChange={(v) => setStacked(v === "stacked")}
          options={[{ value: "side", label: <span title="Charts side by side" aria-label="Charts side by side"><Columns3 size={16} /></span> }, { value: "stacked", label: <span title="Charts stacked" aria-label="Charts stacked"><Rows3 size={16} /></span> }]} />
      </div>
      <div className={stacked ? "grid grid-cols-1 gap-4" : "grid grid-cols-1 gap-4 xl:grid-cols-3"}>
        <ChartCard title="Peak query count" label="Peak running" color={colors.running} spec={specs?.peak ?? null} loadedAt={loadedAt} now={now} />
        <ChartCard title="Completed query count" info="Queries that finished in each time bucket, per minute." label="Queries/min" line color={colors.rate} spec={specs?.rate ?? null} loadedAt={loadedAt} now={now} />
        <ChartCard title="Running clusters" info="Cluster count is recorded whenever it changes. Time before tracking began shows no clusters." label="Cluster count" line color={colors.clusters} spec={specs?.clusters ?? null} loadedAt={loadedAt} now={now} />
      </div>

      <Panel title="Query history" description="Only queries run through this warehouse are listed. The most recent 500 are kept." bodyClassName="p-0">
        <section id="history" aria-label="Query history">
          <Table columns={history} rows={inRange.slice(paging.start, paging.start + paging.size)} rowKey={(q) => String(q.id)} onRowClick={setOpen} loading={!queries.data && !queries.error}
            empty={<EmptyState compact art="list" title={queries.data?.length === 0 ? "No queries have run on this warehouse yet" : "No queries ran in the selected time range"}
              description={queries.data?.length === 0 ? "Statements run through this warehouse show up here with their duration and result." : "Choose a longer time range to see older queries."} />} />
          <div className="px-4 pb-3"><Pagination paging={paging} total={inRange.length} noun="queries" /></div>
        </section>
      </Panel>
      {open && (
        <Dialog title="Query details" width={720} onClose={() => setOpen(null)} footer={<Button onClick={() => setOpen(null)}>Close</Button>}
          description={`${open.status} at ${fmtStamp(open.started_at)}, ${fmtDuration(open.duration_ms)}, ${open.row_count ?? "no"} rows, by ${open.user}`}>
          <pre className="mono max-h-[320px] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 text-[12px] leading-[18px]">{open.statement}</pre>
          {open.error && <Notice className="mt-3">{open.error}</Notice>}
        </Dialog>
      )}
    </div>
  );
}
