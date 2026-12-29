// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { EChartsCoreOption } from "echarts/core";
import { buildCartesian } from "./option-cartesian";
import type { BuildContext } from "./option-common";
import { buildMap } from "./option-map";
import { buildBox, buildFunnel, buildHeatmap, buildPie, buildParallel, buildSankey, buildScatter, buildTreemap } from "./option-other";
import { buildSunburst } from "./option-sunburst";
import { buildWordCloud } from "./option-wordcloud";
import type { SpecTable, TreeNode, VizSpec } from "./spec";

export { parallelRows } from "./rows";

export type { BuildContext } from "./option-common";

/** The one place that turns a VizSpec into an ECharts option. Pure: same spec and context give the same option. */
export function buildOption(spec: VizSpec, ctx: BuildContext): EChartsCoreOption {
  switch (spec.type) {
    case "cartesian": return buildCartesian(spec, ctx);
    case "scatter": return buildScatter(spec, ctx);
    case "pie": return buildPie(spec, ctx);
    case "heatmap": return buildHeatmap(spec, ctx);
    case "funnel": return buildFunnel(spec, ctx);
    case "box": return buildBox(spec, ctx);
    case "treemap": return buildTreemap(spec, ctx);
    case "sankey": return buildSankey(spec, ctx);
    case "sunburst": return buildSunburst(spec, ctx);
    case "wordcloud": return buildWordCloud(spec, ctx);
    case "map": return buildMap(spec, ctx);
    case "parallel": return buildParallel(spec, ctx);
  }
}

/** Series and slice names that the legend can switch off. */
export function legendNames(spec: VizSpec): string[] {
  switch (spec.type) {
    case "cartesian": return spec.series.filter((s) => !s.quiet).map((s) => s.name);
    case "scatter": return spec.groups.map((g) => g.name);
    case "pie": return spec.slices.map((s) => s.name);
    case "funnel": return spec.stages.map((s) => s.name);
    default: return [];
  }
}

function flatten(nodes: TreeNode[], path: string[], out: (string | number | null)[][]) {
  for (const n of nodes) {
    const here = [...path, n.name];
    if (n.children && n.children.length > 0) flatten(n.children, here, out);
    else out.push([here.join(" / "), n.value ?? null]);
  }
}

/** The data behind a chart as a table, for CSV export. */
export function specToTable(spec: VizSpec): SpecTable {
  switch (spec.type) {
    case "cartesian": {
      if (spec.series.some((s) => s.points)) {
        const rows: (string | number | null)[][] = [];
        for (const s of spec.series) for (const [x, y] of s.points ?? []) rows.push([s.name, x, y]);
        return { columns: ["series", "x", "value"], rows };
      }
      const cats = spec.categories ?? [];
      return { columns: ["category", ...spec.series.map((s) => s.name)], rows: cats.map((c, i) => [c, ...spec.series.map((s) => s.values?.[i] ?? null)]) };
    }
    case "scatter":
      return { columns: ["group", "x", "y", "size"], rows: spec.groups.flatMap((g) => g.points.map((p) => [g.name, p.x, p.y, p.size ?? null])) };
    case "pie":
      return { columns: ["name", "value"], rows: spec.slices.map((s) => [s.name, s.value]) };
    case "heatmap":
      return { columns: ["x", "y", "value"], rows: spec.cells.map((c) => [spec.xs[c.x], spec.ys[c.y], c.value]) };
    case "funnel":
      return { columns: ["stage", "value"], rows: spec.stages.map((s) => [s.name, s.value]) };
    case "box":
      return { columns: ["category", "min", "q1", "median", "q3", "max"], rows: spec.categories.map((c, i) => [c, ...spec.boxes[i]]) };
    case "treemap": {
      const rows: (string | number | null)[][] = [];
      flatten(spec.nodes, [], rows);
      return { columns: ["path", "value"], rows };
    }
    case "sankey":
      return { columns: ["source", "target", "value"], rows: spec.links.map((l) => [l.source, l.target, l.value]) };
    case "sunburst": {
      const rows: (string | number | null)[][] = [];
      flatten(spec.nodes, [], rows);
      return { columns: ["path", "value"], rows };
    }
    case "wordcloud":
      return { columns: ["word", "value"], rows: spec.words.map((w) => [w.text, w.value]) };
    case "map":
      return spec.mode === "points"
        ? { columns: ["name", "latitude", "longitude", "value"], rows: (spec.points ?? []).map((p) => [p.name ?? null, Number.isFinite(p.lat) ? p.lat : null, Number.isFinite(p.lon) ? p.lon : null, p.value ?? null]) }
        : { columns: ["region", "value"], rows: (spec.regions ?? []).map((r) => [r.key, r.value]) };
    case "parallel":
      return { columns: ["id", "name", ...spec.axes.map((a) => a.name)], rows: spec.rows.map((r) => [r.id, r.name, ...r.values]) };
  }
}

function csvCell(v: string | number | null): string {
  if (v === null) return "";
  const s = typeof v === "string" && /^[=+\-@\t\r]/.test(v) ? `'${v}` : String(v); // a spreadsheet would run it as a formula otherwise
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function tableToCsv(t: SpecTable): string {
  return [t.columns, ...t.rows].map((r) => r.map(csvCell).join(",")).join("\n");
}

export function downloadCsv(t: SpecTable, filename: string) {
  const url = URL.createObjectURL(new Blob([tableToCsv(t)], { type: "text/csv" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = `${filename.replace(/[^\w.-]+/g, "_") || "chart"}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}
