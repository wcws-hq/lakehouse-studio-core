// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState, type ReactNode, type Ref } from "react";
import type { ECharts } from "echarts/core";
import { Chart, type ChartEvents, type ChartHandle } from "./Chart";
import { buildOption, legendNames, parallelRows } from "./build";
import { useChartEnv } from "./context";
import { describeSpec, statusNote, viewTable } from "./describe";
import { placeRows } from "./geo/regions";
import { useGeo } from "./geo/useGeo";
import type { VizSpec } from "./spec";
import { ViewAsTable } from "./ViewAsTable";

type ParallelModel = {
  getSeries(): { getRawIndicesByActiveState(state: "active" | "inactive"): number[] }[];
  findComponents(q: { mainType: string }): { activeIntervals?: unknown[] }[];
};

export type VizChartProps = {
  /** Memoize it: the chart rebuilds whenever the spec object changes. */
  spec: VizSpec | null;
  palette?: string[];
  loading?: boolean;
  error?: string | null;
  empty?: ReactNode;
  ariaLabel?: string;
  className?: string;
  renderer?: "canvas" | "svg";
  /** Scatter: a point with an `id` was clicked. */
  onPointClick?: (id: string) => void;
  /** Cartesian charts with a category axis and pie charts: a mark was clicked; receives its category (or slice) label. */
  onCategoryClick?: (label: string) => void;
  /** Parallel: a run line was clicked. */
  onRowClick?: (id: string) => void;
  /** Parallel: the set of runs inside every brushed axis range, or null when no brush is active. */
  onBrush?: (ids: ReadonlySet<string> | null) => void;
  onReady?: (chart: ECharts | null) => void;
  ref?: Ref<ChartHandle>;
};

/** A VizSpec drawn with the app theme and palette. Legend toggles recompute stacked percentages. */
export function VizChart({ spec, palette, loading, error, empty, ariaLabel, className, renderer, onPointClick, onCategoryClick, onRowClick, onBrush, onReady, ref }: VizChartProps) {
  const env = useChartEnv();
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const [asTable, setAsTable] = useState(false);
  const [wordsPlaced, setWordsPlaced] = useState<number | null>(null);
  const names = useMemo(() => (spec ? legendNames(spec) : []), [spec]);
  const geometry = spec?.type === "map" ? spec.geometry : null;
  const geoState = useGeo(geometry);
  const geo = geoState.geo;

  const option = useMemo(() => {
    if (!spec || !env) return null;
    if (spec.type === "map" && !geo) return null;
    return buildOption(spec, { tokens: env.tokens, palette: palette ?? env.palette, hidden, geo, onWordsPlaced: setWordsPlaced });
  }, [spec, env, palette, hidden, geo]);

  const events: ChartEvents = {};
  if (names.length > 1) {
    events.legendselectchanged = ((p: { selected: Record<string, boolean> }) => {
      const off = names.filter((n) => p.selected[n] === false);
      // Keep at least one series visible.
      setHidden(new Set(off.length >= names.length ? [] : off));
    }) as ChartEvents[string];
  }
  if (onPointClick && spec?.type === "scatter") {
    events.click = ((p: { data?: { id?: string } }) => {
      if (p.data?.id) onPointClick(p.data.id);
    }) as ChartEvents[string];
  }
  if (onCategoryClick && ((spec?.type === "cartesian" && (spec.xKind ?? "category") === "category") || spec?.type === "pie")) {
    events.click = ((p: { name?: string; componentType?: string }) => {
      if (p.componentType === "series" && typeof p.name === "string") onCategoryClick(p.name);
    }) as ChartEvents[string];
  }
  if (spec?.type === "parallel") {
    const rows = parallelRows(spec);
    if (onRowClick) {
      events.click = ((p: { dataIndex?: number; componentType?: string }) => {
        const row = p.dataIndex === undefined ? undefined : rows[p.dataIndex];
        if (row && p.componentType === "series") onRowClick(row.id);
      }) as ChartEvents[string];
    }
    if (onBrush) {
      events.axisareaselected = ((_: unknown, chart: ECharts) => {
        const model = (chart as unknown as { getModel(): ParallelModel }).getModel();
        const braced = model.findComponents({ mainType: "parallelAxis" }).some((a) => (a.activeIntervals?.length ?? 0) > 0);
        if (!braced) return onBrush(null);
        const active = model.getSeries()[0]?.getRawIndicesByActiveState("active") ?? [];
        onBrush(new Set(active.flatMap((i) => (rows[i] ? [rows[i].id] : []))));
      }) as ChartEvents[string];
    }
  }

  const summary = spec ? describeSpec(spec) : null;
  const label = summary ? `${ariaLabel ?? summary.kind}. ${summary.detail}` : ariaLabel;
  const chart = <Chart ref={ref} option={option} palette={palette} loading={loading || geoState.loading} error={error} empty={empty} ariaLabel={label} className={className} renderer={renderer} onEvents={events} onReady={onReady} />;
  if (!spec || !summary) return chart;

  const placement = spec.type === "map" ? placeRows(spec, geo) : null;
  const note = statusNote(spec, placement, wordsPlaced);
  const body = geoState.failed ? (
    <div className="flex size-full flex-col items-center justify-center gap-2 px-3 text-center text-[12px] text-[var(--muted)]">
      <span>The map could not be loaded.</span>
      <button type="button" onClick={geoState.retry} className="h-7 cursor-pointer rounded-md border border-[var(--border)] px-2.5 text-[var(--text)] hover:bg-[var(--hover)]">Retry</button>
    </div>
  ) : chart;
  return <ViewAsTable chart={body} table={() => viewTable(spec, placement)} caption={label ?? summary.kind} note={note.text} noteTitle={note.full} asTable={asTable} onToggle={() => setAsTable((v) => !v)} />;
}
