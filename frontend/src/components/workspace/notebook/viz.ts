// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ScatterGroup, VizSpec } from "@/components/charts";
import type { Aggregation, Table, Viz, VizType } from "../types";
import { typeKind } from "@/components/grid";

export const VIZ_TYPES: { value: VizType; label: string }[] = [
  { value: "bar", label: "Bar" },
  { value: "line", label: "Line" },
  { value: "area", label: "Area" },
  { value: "pie", label: "Pie" },
  { value: "scatter", label: "Scatter" },
  { value: "counter", label: "Counter" },
];

export const AGGREGATIONS: { value: Aggregation; label: string }[] = [
  { value: "sum", label: "Sum" },
  { value: "avg", label: "Average" },
  { value: "count", label: "Count" },
  { value: "min", label: "Min" },
  { value: "max", label: "Max" },
  { value: "none", label: "No aggregation" },
];

export function newViz(table: number, type: VizType, columns: string[], types: string[] | undefined): Viz {
  const kinds = columns.map((_, i) => typeKind(types?.[i]));
  const numeric = columns.filter((_, i) => kinds[i] === "number");
  const firstCategory = columns.find((_, i) => kinds[i] !== "number") ?? columns[0] ?? null;
  const x = type === "scatter" ? numeric[0] ?? columns[0] ?? null : firstCategory;
  const y = (type === "scatter" ? numeric.filter((c) => c !== x).slice(0, 1) : numeric.filter((c) => c !== x).slice(0, 3));
  return {
    id: crypto.randomUUID().slice(0, 8),
    name: VIZ_TYPES.find((t) => t.value === type)?.label ?? "Chart",
    table,
    type,
    x,
    y: (y.length > 0 ? y : columns.filter((c) => c !== x).slice(0, 1)).map((column) => ({ column, agg: type === "scatter" ? "none" : "sum" })),
    group: null,
    horizontal: false,
    stacking: "",
    palette: "default",
    labels: false,
    xTitle: "",
    yTitle: "",
    nullAs: "zero",
  };
}

type ChartData = {
  kind: "cartesian" | "pie" | "scatter" | "counter";
  rows: Record<string, number | string | null>[];
  series: string[];
  xLabel: string;
  yLabel: string;
  counter?: { label: string; value: number | null };
};

function num(v: unknown): number | null {
  if (v === null || v === undefined || v === "") return null;
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
}

function aggregate(values: unknown[], agg: Aggregation): number | null {
  if (agg === "count") return values.filter((v) => v !== null && v !== undefined).length;
  const nums = values.map(num).filter((n): n is number => n !== null);
  if (nums.length === 0) return null;
  if (agg === "sum") return nums.reduce((a, b) => a + b, 0);
  if (agg === "avg") return nums.reduce((a, b) => a + b, 0) / nums.length;
  if (agg === "min") return Math.min(...nums);
  if (agg === "max") return Math.max(...nums);
  return nums[0];
}

/** Aggregates a table following the viz configuration. Returns an error message when it is not drawable. */
function buildChart(viz: Viz, table: Table): ChartData | string {
  const col = (name: string | null) => (name === null ? -1 : table.columns.indexOf(name));
  const xi = col(viz.x);
  const ys = viz.y.map((y) => ({ ...y, i: col(y.column) })).filter((y) => y.i >= 0);
  const gi = col(viz.group);
  const fill = (v: number | null) => (v === null && viz.nullAs === "zero" ? 0 : v);

  if (viz.type === "counter") {
    const y = ys[0];
    if (!y) return "Choose a value column";
    const values = table.rows.map((r) => r[y.i]);
    return { kind: "counter", rows: [], series: [], xLabel: "", yLabel: "", counter: { label: y.column, value: y.agg === "none" ? num(values[0]) : aggregate(values, y.agg) } };
  }
  if (xi < 0) return "Choose an X column";
  if (ys.length === 0) return "Choose a Y column";

  if (viz.type === "scatter") {
    const y = ys[0];
    const groups = new Map<string, Record<string, number | string | null>[]>();
    for (const r of table.rows) {
      const px = num(r[xi]);
      const py = num(r[y.i]);
      if (px === null || py === null) continue;
      const key = gi >= 0 ? String(r[gi] ?? "null") : y.column;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key)!.push({ x: px, y: py });
    }
    if (groups.size === 0) return "Scatter needs numeric X and Y columns";
    const series = [...groups.keys()];
    return { kind: "scatter", rows: series.flatMap((s) => groups.get(s)!.map((p) => ({ ...p, series: s }))), series, xLabel: viz.x ?? "", yLabel: y.column };
  }

  if (viz.type === "pie") {
    const y = ys[0];
    const buckets = new Map<string, unknown[]>();
    for (const r of table.rows) {
      const key = String(r[xi] ?? "null");
      if (!buckets.has(key)) buckets.set(key, []);
      buckets.get(key)!.push(r[y.i]);
    }
    const rows = [...buckets.entries()].map(([name, v]) => ({ name, value: fill(aggregate(v, y.agg === "none" ? "sum" : y.agg)) })).filter((r) => r.value !== null && (r.value as number) >= 0);
    if (rows.length === 0) return "Pie needs at least one non-negative value";
    return { kind: "pie", rows, series: [], xLabel: viz.x ?? "", yLabel: y.column };
  }

  // bar, line, area
  const order: string[] = [];
  const xs = new Map<string, Record<string, unknown[]>>();
  const seriesNames: string[] = [];
  const grouped = gi >= 0;
  const sources = grouped ? [ys[0]] : ys;
  for (const r of table.rows) {
    const xk = String(r[xi] ?? "null");
    if (!xs.has(xk)) { xs.set(xk, {}); order.push(xk); }
    const bucket = xs.get(xk)!;
    for (const y of sources) {
      const name = grouped ? String(r[gi] ?? "null") : y.column;
      if (!seriesNames.includes(name)) seriesNames.push(name);
      (bucket[name] ??= []).push(r[y.i]);
    }
  }
  const agg = (name: string) => sources.find((y) => (grouped ? true : y.column === name))!.agg;
  const rows = order.map((xk) => {
    const row: Record<string, number | string | null> = { x: xk };
    for (const s of seriesNames) row[s] = fill(xs.get(xk)![s] ? aggregate(xs.get(xk)![s], agg(s) === "none" ? "sum" : agg(s)) : null);
    return row;
  });
  if (viz.stacking === "percent" && viz.type === "line") {
    for (const row of rows) {
      const total = seriesNames.reduce((t, s) => t + ((row[s] as number | null) ?? 0), 0);
      for (const s of seriesNames) row[s] = total === 0 ? 0 : (((row[s] as number | null) ?? 0) / total) * 100;
    }
  }
  return { kind: "cartesian", rows, series: seriesNames, xLabel: viz.x ?? "", yLabel: grouped ? ys[0].column : ys.map((y) => y.column).join(", ") };
}

export type Built = { spec: VizSpec } | { counter: NonNullable<ChartData["counter"]> } | { message: string };

/** Loads a saved notebook visualization over a table output into the engine's VizSpec (counters are drawn by the caller). */
export function buildSpec(viz: Viz, table: Table): Built {
  const data = buildChart(viz, table);
  if (typeof data === "string") return { message: data };
  if (data.kind === "counter") return { counter: data.counter! };
  if (data.kind === "pie") {
    return { spec: { type: "pie", slices: data.rows.map((r) => ({ name: String(r.name), value: r.value as number })), legend: "bottom", labels: viz.labels } };
  }
  if (data.kind === "scatter") {
    const groups = new Map<string, ScatterGroup>(data.series.map((s) => [s, { name: s, points: [] }]));
    for (const r of data.rows) groups.get(r.series as string)!.points.push({ x: r.x as number, y: r.y as number });
    return { spec: { type: "scatter", groups: [...groups.values()], x: { title: viz.xTitle || data.xLabel }, y: { title: viz.yTitle || data.yLabel }, legend: "bottom" } };
  }
  const horizontal = viz.horizontal && viz.type === "bar";
  const yTitle = viz.yTitle || data.yLabel;
  return {
    spec: {
      type: "cartesian",
      categories: data.rows.map((r) => r.x as string),
      series: data.series.map((s) => ({ name: s, kind: viz.type as "bar" | "line" | "area", values: data.rows.map((r) => r[s] as number | null) })),
      stack: viz.type === "line" ? "none" : viz.stacking === "percent" ? "percent" : viz.stacking === "stack" ? "stacked" : "none",
      horizontal,
      x: { title: viz.xTitle || data.xLabel },
      y: { title: viz.stacking === "percent" && !horizontal ? `${yTitle} (%)` : yTitle },
      legend: data.series.length > 1 ? "bottom" : "hidden",
      labels: viz.labels,
      connectNulls: viz.nullAs === "skip",
    },
  };
}
