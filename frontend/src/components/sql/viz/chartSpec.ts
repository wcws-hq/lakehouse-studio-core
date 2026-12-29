// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { isScaleId, type AxisSpec, type HeatCell, type LegendMode } from "@/components/charts";
import type { ExecResult, VizConfig, VizType } from "../types";
import { boxSpec, comboSpec, funnelSpec, sankeySpec } from "./bridge";
import { missingColumnsNote, note, type Built } from "./built";
import { cohortSpec, mapSpec, sunburstSpec, wordCloudSpec } from "./extraSpec";
import { bound, buildCategoryData, buildHeatmap, buildHistogram, buildPie, buildScatterData, validConfig, xLabel } from "./model";

type Result = Pick<ExecResult, "columns" | "rows">;

/** The saved "auto" legend shows on the right once there is more than one series. */
function legendMode(cfg: VizConfig, seriesCount: number): LegendMode {
  return cfg.legend === "auto" ? (seriesCount > 1 ? "right" : "hidden") : cfg.legend;
}

function yAxis(cfg: VizConfig, title: string | undefined): AxisSpec {
  return { title, min: bound(cfg.yAxis.min), max: bound(cfg.yAxis.max), log: cfg.yAxis.scale === "log", hide: cfg.yAxis.hide };
}

function cartesian(type: "bar" | "line" | "area", cfg: VizConfig, result: Result): Built {
  // Bars and areas are normalized by the engine stack so legend toggles recompute shares; lines keep per-row percentages.
  const stackedType = type !== "line";
  const data = buildCategoryData({ ...cfg, normalize: cfg.normalize && !stackedType }, result);
  if (data.series.length === 0) return note("Pick an X column and at least one Y column to draw the chart.");
  const stack = !stackedType ? "none" : cfg.normalize ? "percent" : cfg.stacking === "stack" ? "stacked" : "none";
  // A value axis cannot stack, so stacked areas use one category per x value.
  const valueX = data.xNumeric && (type === "line" || (type === "area" && stack === "none"));
  const title = cfg.normalize && stackedType ? cfg.yAxis.name || "Percent" : data.yTitle;
  const series = data.series.map((s) => ({
    name: s.label,
    kind: type,
    color: s.color,
    ...(valueX
      ? { points: data.rows.map((r): [number, number | null] => [r.x as number, r[s.key] as number | null]) }
      : { values: data.rows.map((r) => r[s.key] as number | null) }),
  }));
  return {
    spec: {
      type: "cartesian",
      xKind: valueX ? "value" : "category",
      categories: valueX ? undefined : data.rows.map((r) => xLabel(r.x)),
      series,
      stack,
      horizontal: type === "bar" && cfg.horizontal,
      x: { title: cfg.xAxis.name || cfg.x || undefined, hide: cfg.xAxis.hide, hideLabels: cfg.xAxis.hideLabels },
      y: yAxis(cfg, title),
      legend: legendMode(cfg, series.length),
      labels: cfg.labels,
      smooth: type !== "bar",
    },
  };
}

function scatter(type: "scatter" | "bubble", cfg: VizConfig, result: Result): Built {
  const groups = buildScatterData(cfg, result);
  if (groups.length === 0) return note("Pick numeric X and Y columns to draw the scatter plot.");
  return {
    spec: {
      type: "scatter",
      groups: groups.map((g) => ({ name: g.label, color: g.color, points: g.points.map((p) => ({ x: p.x, y: p.y, size: type === "bubble" ? p.z : undefined })) })),
      x: { title: cfg.xAxis.name || cfg.x || undefined, hide: cfg.xAxis.hide },
      y: yAxis(cfg, cfg.yAxis.name || cfg.ys[0]?.column),
      legend: legendMode(cfg, groups.length),
      sizeRange: type === "bubble" ? [8, 36] : undefined,
    },
  };
}

function histogram(cfg: VizConfig, result: Result): Built {
  const h = buildHistogram(cfg, result);
  if (h.rows.length === 0) return note("Pick a numeric column to draw the histogram.");
  return {
    spec: {
      type: "cartesian",
      categories: h.rows.map((r) => r.x),
      series: [{ name: cfg.series.count || "Count", kind: "bar", color: cfg.colors.count || undefined, values: h.rows.map((r) => r.count) }],
      stack: "none",
      x: { title: cfg.xAxis.name || undefined, hide: cfg.xAxis.hide, hideLabels: cfg.xAxis.hideLabels },
      y: yAxis(cfg, cfg.yAxis.name || undefined),
      legend: "hidden",
      labels: cfg.labels,
      categoryGap: "4%",
    },
  };
}

function pie(cfg: VizConfig, result: Result): Built {
  const slices = buildPie(cfg, result);
  if (slices.length === 0) return note("Pick an X column and a Y column with positive values to draw the pie.");
  return { spec: { type: "pie", slices, legend: legendMode(cfg, 2), labels: cfg.labels } };
}

function heatmap(cfg: VizConfig, result: Result): Built {
  const h = buildHeatmap(cfg, result);
  if (h.xs.length === 0) return note("Pick an X column, a Y column and a color column to draw the heatmap.");
  const cells: HeatCell[] = [];
  h.ys.forEach((y, yi) => h.xs.forEach((x, xi) => {
    const value = h.cells.get(`${x}\u0000${y}`);
    if (value !== undefined) cells.push({ x: xi, y: yi, value });
  }));
  return {
    spec: {
      type: "heatmap",
      xs: h.xs,
      ys: h.ys,
      cells,
      min: h.min,
      max: h.max,
      scale: isScaleId(cfg.scale) ? cfg.scale : "blues",
      legend: true,
      labels: cfg.heatLabels !== false,
      valueTitle: cfg.ys[0]?.column,
      x: { title: cfg.x ?? undefined },
      y: { title: cfg.group ?? undefined },
    },
  };
}

/** Loads a saved SQL visualization (type + config) over a result set into the engine's VizSpec. Counters and pivot tables are drawn by the caller. */
export function buildSpec(type: Exclude<VizType, "counter" | "pivot">, cfg: VizConfig, result: Result): Built {
  const check = validConfig(cfg, result.columns);
  if (!check.ok) return note(missingColumnsNote(check.missing), "Columns are missing");
  if (result.rows.length === 0) return note("The query returned no rows to draw.");
  switch (type) {
    case "bar":
    case "line":
    case "area": return cartesian(type, cfg, result);
    case "scatter":
    case "bubble": return scatter(type, cfg, result);
    case "histogram": return histogram(cfg, result);
    case "pie": return pie(cfg, result);
    case "heatmap": return heatmap(cfg, result);
    case "box": return boxSpec(cfg, result);
    case "combo": return comboSpec(cfg, result);
    case "funnel": return funnelSpec(cfg, result);
    case "sankey": return sankeySpec(cfg, result);
    case "cohort": return cohortSpec(cfg, result);
    case "sunburst": return sunburstSpec(cfg, result);
    case "wordcloud": return wordCloudSpec(cfg, result);
    case "map": return mapSpec(cfg, result);
  }
}
