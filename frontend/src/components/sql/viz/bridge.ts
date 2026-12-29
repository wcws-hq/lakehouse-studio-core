// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { BoxSpec, CartesianSpec, FunnelSpec, SankeySpec } from "@/components/charts";
import { emptyViz, fieldRef } from "@/components/dashboards/charts/defaults";
import { vizToSpec } from "@/components/dashboards/charts/spec";
import type { Agg as DashAgg, DataResult, FieldRef, Viz as DashViz } from "@/components/dashboards/types";
import type { Agg, ExecResult, VizConfig } from "../types";
import { cappedNotice, drawn, note, type Built } from "./built";
import { LIMITS } from "./limits";
import { aggTitle, bound, num, xLabel } from "./model";

/**
 * Box, combo, funnel and sankey draw through the dashboard chart loaders (quartiles, whiskers, the right axis rule,
 * the acyclic sankey), so a query visualization and a dashboard chart of the same type give the same picture.
 * This file only maps a saved SQL VizConfig onto the dashboard model and trims what a very large result would draw.
 */
type Result = Pick<ExecResult, "columns" | "rows">;

const dashAgg = (agg: Agg): DashAgg => (agg === "first" ? "none" : agg);

export function dashboardData(result: Result): DataResult {
  return { columns: result.columns.map((c) => c.name), rows: result.rows, truncated: false };
}

const field = (name: string, agg: DashAgg = "none", label = ""): FieldRef => fieldRef(name, { agg, label });

/** The dashboard model of the parts every chart shares: axis titles and bounds, legend, data labels and fixed colors. */
function base(chart: DashViz["chart"], cfg: VizConfig): DashViz {
  return {
    ...emptyViz(chart),
    x_title: cfg.xAxis.name,
    y_title: cfg.yAxis.name,
    y_min: bound(cfg.yAxis.min),
    y_max: bound(cfg.yAxis.max),
    y_log: cfg.yAxis.scale === "log",
    legend: cfg.legend,
    labels: cfg.labels,
    series_colors: { ...cfg.colors },
  };
}

const NO_PALETTE = { palette: [] as string[] };

export function boxSpec(cfg: VizConfig, result: Result): Built {
  const y = cfg.ys[0];
  if (!y) return note("Pick a numeric value column to draw the box plot.");
  const viz = { ...base("box", cfg), x: cfg.x ? field(cfg.x) : null, y: [field(y.column)] };
  const spec = vizToSpec(viz, dashboardData(result), NO_PALETTE) as BoxSpec | null;
  if (!spec) return note("The value column has no numbers to summarize.");
  const total = spec.categories.length;
  const kept = Math.min(total, LIMITS.boxGroups);
  const keep = new Set(Array.from({ length: kept }, (_, i) => i));
  return drawn({
    ...spec,
    categories: spec.categories.slice(0, kept),
    boxes: spec.boxes.slice(0, kept),
    outliers: cfg.outliers === false ? [] : spec.outliers?.filter(([i]) => keep.has(i)),
  }, total > kept ? cappedNotice(kept, total, "groups", "first") : undefined);
}

export function comboSpec(cfg: VizConfig, result: Result): Built {
  if (!cfg.x || cfg.ys.length === 0) return note("Pick an X column and at least one Y column to draw the chart.");
  const keys = cfg.ys.map((y) => aggTitle(y.agg, y.column));
  const viz: DashViz = {
    ...base("combo", cfg),
    x: field(cfg.x),
    y: cfg.ys.map((y, i) => field(y.column, dashAgg(y.agg), keys[i])),
    series_kind: Object.fromEntries(cfg.ys.flatMap((y, i) => (cfg.seriesKind?.[keys[i]] ? [[y.column, cfg.seriesKind[keys[i]]]] : []))),
  };
  const spec = vizToSpec(viz, dashboardData(result), NO_PALETTE) as CartesianSpec | null;
  if (!spec) return note("Pick an X column and at least one Y column to draw the chart.");

  // Explicit choices win over the dashboard's automatic placement of a line whose scale is far from the bars.
  const series = spec.series.map((s) => ({
    ...s,
    kind: cfg.seriesKind?.[s.name] ?? s.kind,
    axis: cfg.seriesAxis?.[s.name] ?? s.axis,
    name: cfg.series[s.name] || s.name,
  }));
  const rightNames = series.filter((s) => s.axis === "right").map((s) => s.name);
  const total = spec.categories?.length ?? 0;
  const kept = Math.min(total, LIMITS.categories);
  const cut = <T>(list: T[] | undefined) => list?.slice(0, kept);
  return drawn({
    ...spec,
    categories: cut(spec.categories),
    series: series.map((s) => ({ ...s, values: cut(s.values) })),
    extras: cut(spec.extras),
    yRight: rightNames.length > 0 ? { ...(spec.yRight ?? spec.y), title: rightNames.join(", "), min: undefined, max: undefined } : undefined,
  }, total > kept ? cappedNotice(kept, total, "values on the X axis", "first") : undefined);
}

export function funnelSpec(cfg: VizConfig, result: Result): Built {
  const y = cfg.ys[0];
  if (!cfg.x || !y) return note("Pick a step column and a value column to draw the funnel.");
  const viz = { ...base("funnel", cfg), x: field(cfg.x), y: [field(y.column, "sum")] };
  const spec = vizToSpec(viz, dashboardData(result), NO_PALETTE) as FunnelSpec | null;
  if (!spec) return note("The value column has no positive numbers to draw.");
  const total = spec.stages.length;
  const kept = Math.min(total, LIMITS.funnelStages);
  return drawn({
    ...spec,
    stages: spec.stages.slice(0, kept).map((s) => ({ ...s, name: cfg.series[s.name] || s.name })),
    valueTitle: y.column,
  }, total > kept ? cappedNotice(kept, total, "steps", "first") : undefined);
}

/** The flows between source and target, added up per pair, as the rows a dashboard sankey reads. Only the largest are kept. */
function flows(cfg: VizConfig, result: Result): { rows: unknown[][]; total: number } {
  const si = result.columns.findIndex((c) => c.name === cfg.x);
  const ti = result.columns.findIndex((c) => c.name === cfg.group);
  const vi = result.columns.findIndex((c) => c.name === cfg.ys[0]?.column);
  const pairs = new Map<string, { source: unknown; target: unknown; value: number }>();
  for (const row of result.rows) {
    const value = num(row[vi]);
    if (value === null || value <= 0) continue;
    const key = `${xLabel(row[si])}\u0002${xLabel(row[ti])}`;
    if (xLabel(row[si]) === xLabel(row[ti])) continue;
    const hit = pairs.get(key);
    if (hit) hit.value += value;
    else pairs.set(key, { source: row[si], target: row[ti], value });
  }
  const largest = [...pairs.values()].sort((a, b) => b.value - a.value).slice(0, LIMITS.sankeyLinks);
  return { rows: largest.map((p) => [p.source, p.target, p.value]), total: pairs.size };
}

export function sankeySpec(cfg: VizConfig, result: Result): Built {
  const y = cfg.ys[0];
  if (!cfg.x || !cfg.group || !y) return note("Pick a source column, a target column and a value column to draw the sankey.");
  const { rows, total } = flows(cfg, result);
  const viz = { ...base("sankey", cfg), x: field("source"), color: field("target"), y: [field("value", "sum")] };
  const spec = vizToSpec(viz, { columns: ["source", "target", "value"], rows, truncated: false }, NO_PALETTE) as SankeySpec | null;
  if (!spec) return note("No flows with a positive value between different steps to draw.");
  const looped = rows.length - spec.links.length;
  const parts = [
    total > rows.length ? cappedNotice(rows.length, total, "flows") : "",
    looped > 0 ? `${looped.toLocaleString()} ${looped === 1 ? "flow that loops" : "flows that loop"} back to an earlier step ${looped === 1 ? "was" : "were"} left out, because a sankey cannot draw a cycle.` : "",
  ].filter(Boolean);
  return drawn({ ...spec, valueTitle: y.column }, parts.length > 0 ? parts.join(" ") : undefined);
}

/** The dashboard model of a pivot table: the row and column columns and the one aggregated cell value. */
export function pivotViz(cfg: VizConfig): DashViz {
  const y = cfg.ys[0];
  return {
    ...emptyViz("pivot"),
    pivot_rows: (cfg.pivotRows ?? []).map((name) => field(name)),
    pivot_cols: (cfg.pivotCols ?? []).map((name) => field(name)),
    pivot_values: y ? [field(y.column, dashAgg(y.agg), aggTitle(y.agg, y.column))] : [],
    pivot_totals: cfg.pivotTotals ?? false,
  };
}
