// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, type ReactNode } from "react";
import { ChartActions, VizChart, paletteColor, useChartPalette, type ChartHandle } from "@/components/charts";
import type { ChartType, DataResult, Viz } from "../types";
import { hasField, splitFacets } from "./aggregate";
import CounterView from "./CounterView";
import PivotView from "./PivotView";
import { CHART_LABELS } from "./defaults";
import { Message } from "./shared";
import { facetOrder, vizToSpec } from "./spec";
import TableView from "./TableView";

const FACETABLE: ChartType[] = ["bar", "line", "area", "combo", "scatter", "pie", "funnel", "histogram", "heatmap", "box", "treemap", "sankey", "cohort", "wordcloud"];
const MAX_FACETS = 16;

function isConfigured(viz: Viz, data: DataResult): boolean {
  const y = viz.y[0] ?? null;
  switch (viz.chart) {
    case "table":
      return true;
    case "counter":
      return hasField(data, y);
    case "pivot":
      return viz.pivot_rows.some((r) => hasField(data, r)) && viz.pivot_values.some((r) => hasField(data, r));
    case "histogram":
      return hasField(data, viz.x);
    case "heatmap":
    case "sankey":
    case "cohort":
      return hasField(data, viz.x) && hasField(data, y) && hasField(data, viz.color);
    case "sunburst":
      return viz.levels.some((l) => hasField(data, l)) && hasField(data, y);
    case "map":
      if (viz.map_mode === "points") return hasField(data, viz.lat) && hasField(data, viz.lon);
      return hasField(data, viz.region) && hasField(data, y);
    default:
      return hasField(data, viz.x) && hasField(data, y);
  }
}

/** Hooks the widget frame attaches to a single chart: its handle (PNG export) and the click on a category (cross-filtering). */
type ChartHooks = { chartRef?: (handle: ChartHandle | null) => void; onCategoryClick?: (label: string) => void };

/** Whether the visualization is drawn by the chart engine as one image, so it can be downloaded as PNG. */
export function exportsPng(viz: Viz): boolean {
  return viz.chart !== "counter" && viz.chart !== "table" && viz.chart !== "pivot" && !(viz.facet && FACETABLE.includes(viz.chart));
}

/** One engine chart. With `exportName` it also carries the chart actions (PNG and CSV) in its corner. */
function SingleChart({ viz, data, order, hideLegend, exportName, chartRef, onCategoryClick }: { viz: Viz; data: DataResult; order?: string[]; hideLegend?: boolean; exportName?: string } & ChartHooks) {
  const palette = useChartPalette();
  const handle = useRef<ChartHandle>(null);
  const spec = useMemo(() => vizToSpec(viz, data, { palette, order, hideLegend }), [viz, data, palette, order, hideLegend]);
  return (
    <div className="relative size-full min-h-0 min-w-0">
      <VizChart ref={chartRef ?? handle} spec={spec} ariaLabel={exportName ?? `${CHART_LABELS[viz.chart]} chart`} empty={<Message>No data</Message>} onCategoryClick={onCategoryClick} />
      {exportName && spec && (
        <div className="absolute right-0 top-0 z-10">
          <ChartActions handle={handle} spec={spec} name={exportName} />
        </div>
      )}
    </div>
  );
}

function ChartBody({ viz, data, order, hideLegend, exportName, chartRef, onCategoryClick }: { viz: Viz; data: DataResult; order?: string[]; hideLegend?: boolean; exportName?: string } & ChartHooks) {
  switch (viz.chart) {
    case "counter":
      return <CounterView viz={viz} data={data} />;
    case "table":
      return <TableView viz={viz} data={data} />;
    case "pivot":
      return <PivotView viz={viz} data={data} />;
    default:
      return <SingleChart viz={viz} data={data} order={order} hideLegend={hideLegend} exportName={exportName} chartRef={chartRef} onCategoryClick={onCategoryClick} />;
  }
}

/** Legend shared by all facets: one swatch per series name. Hidden or empty gives nothing. */
function FacetLegend({ items, legend }: { items: { name: string; color: string }[]; legend: Viz["legend"] }) {
  const position = legend === "hidden" ? "none" : legend === "auto" ? (items.length > 1 ? "bottom" : "none") : legend;
  if (position === "none" || items.length === 0) return null;
  return (
    <div
      className={
        position === "right"
          ? "flex max-w-[40%] shrink-0 flex-col gap-1 overflow-y-auto py-1 pl-2 text-[11px]"
          : "flex max-h-[30%] shrink-0 flex-wrap justify-center gap-x-3 gap-y-1 overflow-y-auto pb-1 pt-1 text-[11px]"
      }
    >
      {items.map((it) => (
        <div key={it.name} className="flex min-w-0 items-center gap-1.5" title={it.name}>
          <span className="inline-block size-2 shrink-0 rounded-[2px]" style={{ background: it.color }} />
          <span className="truncate text-[var(--muted)]">{it.name}</span>
        </div>
      ))}
    </div>
  );
}

/** Small multiples: one chart per facet value with a shared legend and consistent series colors. */
function FacetGrid({ viz, data }: { viz: Viz; data: DataResult }) {
  const palette = useChartPalette();
  const facets = useMemo(() => (viz.facet ? splitFacets(data, viz.facet) : []), [data, viz.facet]);
  const order = useMemo(() => facetOrder(viz, data), [viz, data]);
  const items = useMemo(
    () => (viz.chart === "funnel" || palette.length === 0 ? [] : order.map((name, i) => ({ name, color: viz.series_colors[name] ?? paletteColor(palette, i) }))),
    [order, palette, viz.chart, viz.series_colors],
  );

  const shown = facets.slice(0, MAX_FACETS);
  const sub = useMemo<Viz>(() => ({ ...viz, facet: null }), [viz]);
  const columns = Math.max(1, Math.ceil(Math.sqrt(shown.length)));

  return (
    <div className={`flex size-full min-h-0 min-w-0 ${viz.legend === "right" ? "flex-row" : "flex-col"}`}>
      <div className="relative min-h-0 min-w-0 flex-1">
        <div className="absolute inset-0 grid gap-3 overflow-auto" style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`, gridAutoRows: "minmax(160px, 1fr)" }}>
          {shown.map((f) => (
            <div key={f.key} className="flex min-h-0 min-w-0 flex-col">
              <div className="truncate text-center text-[11px] font-medium text-[var(--muted)]" title={f.label}>
                {f.label}
              </div>
              <div className="relative min-h-0 flex-1">
                <div className="absolute inset-0">
                  <ChartBody viz={sub} data={f.data} order={order} hideLegend />
                </div>
              </div>
            </div>
          ))}
        </div>
      </div>
      <FacetLegend items={items} legend={viz.legend} />
    </div>
  );
}

/** Renders a widget's visualization. `exportName` adds the chart actions (PNG, CSV) to single charts. */
export default function VizView({ viz, data, exportName, chartRef, onCategoryClick }: { viz: Viz; data: DataResult; exportName?: string } & ChartHooks) {
  let body: ReactNode;
  if (!isConfigured(viz, data)) body = <Message>Select fields to visualize.</Message>;
  else if (data.rows.length === 0 || data.columns.length === 0) body = <Message>No data</Message>;
  else if (viz.facet && hasField(data, viz.facet) && FACETABLE.includes(viz.chart)) body = <FacetGrid viz={viz} data={data} />;
  else body = <ChartBody viz={viz} data={data} exportName={exportName} chartRef={chartRef} onCategoryClick={onCategoryClick} />;
  return <div className="h-full w-full min-h-0 min-w-0 flex-1">{body}</div>;
}
