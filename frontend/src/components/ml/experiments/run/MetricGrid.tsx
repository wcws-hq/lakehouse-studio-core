// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { VizChart } from "@/components/charts";
import { EmptyState } from "@/components/shell";
import { ButtonGroup, SearchBox } from "@/components/ml/ui";
import { ChartPanel } from "../charts/ChartPanel";
import { X_MODE_LABEL, curveSpec, singlePointBarSpec, type XMode } from "../charts/loaders";
import type { MetricPoint } from "../types";

type MetricSeries = { label: string; color?: string; points: MetricPoint[] };
export type MetricChart = { key: string; title: string; series: MetricSeries[] };

const X_OPTIONS = (Object.keys(X_MODE_LABEL) as XMode[]).map((value) => ({ value, label: X_MODE_LABEL[value] }));

/** One metric: curves over step or time (with smoothing and zoom), or bars when every series logged a single value. */
function MetricCard({ chart, mode, weight }: { chart: MetricChart; mode: XMode; weight: number }) {
  const spec = useMemo(() => {
    if (chart.series.every((s) => s.points.length <= 1)) {
      const single = chart.series.filter((s) => s.points.length === 1).map((s) => ({ name: s.label, color: s.color, point: s.points[0] }));
      return single.length > 0 ? singlePointBarSpec(chart.title, single) : null;
    }
    return curveSpec(chart.series.map((s) => ({ name: s.label, color: s.color, start: null, points: s.points })), { x: mode, smoothing: weight, log: false });
  }, [chart, mode, weight]);
  return (
    <ChartPanel title={chart.title} spec={spec} height={250}
      render={(handle) => <VizChart ref={handle} spec={spec} ariaLabel={chart.title} empty="No logged values." />} />
  );
}

/** Toolbar (search, x axis, smoothing) plus a responsive grid with one chart per metric. */
export function MetricGrid({ charts, defaultMode = "step", searchPlaceholder = "Search metric charts" }: {
  charts: MetricChart[]; defaultMode?: XMode; searchPlaceholder?: string;
}) {
  const [q, setQ] = useState("");
  const [mode, setMode] = useState<XMode>(defaultMode);
  const [weight, setWeight] = useState(0);
  const shown = charts.filter((c) => c.title.toLowerCase().includes(q.trim().toLowerCase()));
  const multiPoint = charts.some((c) => c.series.some((s) => s.points.length > 1));
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <SearchBox value={q} onChange={setQ} placeholder={searchPlaceholder} className="w-[280px]" />
        <div className="flex items-center gap-2"><span className="text-[var(--muted)]">X-axis</span><ButtonGroup options={X_OPTIONS} value={mode} onChange={setMode} /></div>
        <label className="flex items-center gap-2">
          <span className="text-[var(--muted)]">Smoothing</span>
          <input type="range" min={0} max={0.99} step={0.01} value={weight} disabled={!multiPoint} onChange={(e) => setWeight(Number(e.target.value))} aria-label="Smoothing" className="w-32 accent-[var(--accent)] disabled:opacity-40" />
          <span className="w-8 tabular-nums">{weight.toFixed(2)}</span>
        </label>
        <span className="ml-auto text-[var(--muted)]">{shown.length} of {charts.length} charts</span>
      </div>
      {shown.length === 0 && <EmptyState art="search" compact title="No matching metrics" description="No chart name contains your search text." />}
      <div className="grid gap-3" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(380px, 1fr))" }}>
        {shown.map((c) => <MetricCard key={c.key} chart={c} mode={mode} weight={weight} />)}
      </div>
    </div>
  );
}
