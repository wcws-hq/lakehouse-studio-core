// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Agg, ExecResult, VizConfig, VizType } from "../types";

export const VIZ_TYPES: { type: VizType; label: string }[] = [
  { type: "line", label: "Line" },
  { type: "bar", label: "Bar" },
  { type: "area", label: "Area" },
  { type: "combo", label: "Combo" },
  { type: "pie", label: "Pie" },
  { type: "histogram", label: "Histogram" },
  { type: "heatmap", label: "Heatmap" },
  { type: "scatter", label: "Scatter" },
  { type: "bubble", label: "Bubble" },
  { type: "box", label: "Box" },
  { type: "cohort", label: "Cohort" },
  { type: "funnel", label: "Funnel" },
  { type: "map", label: "Map" },
  { type: "pivot", label: "Pivot table" },
  { type: "sankey", label: "Sankey" },
  { type: "sunburst", label: "Sunburst" },
  { type: "wordcloud", label: "Word cloud" },
  { type: "counter", label: "Counter" },
];

export const AGGS: { value: Agg; label: string }[] = [
  { value: "sum", label: "Sum" },
  { value: "avg", label: "Average" },
  { value: "count", label: "Count" },
  { value: "min", label: "Min" },
  { value: "max", label: "Max" },
  { value: "first", label: "First value" },
];

type Column = ExecResult["columns"][number];
export type ColumnKind = "number" | "date" | "boolean" | "text";

export function columnKind(c: Column): ColumnKind {
  const t = c.type.toUpperCase();
  if (["INTEGER", "BIGINT", "DOUBLE", "DECIMAL", "FLOAT", "SMALLINT", "TINYINT", "HUGEINT", "REAL", "NUMERIC"].includes(t)) return "number";
  if (t.startsWith("DATE") || t.startsWith("TIMESTAMP")) return "date";
  if (t === "BOOLEAN") return "boolean";
  return "text";
}

const LAT = /^(lat|latitude)$/i;
const LON = /^(lon|lng|long|longitude)$/i;

/** Which of the numeric columns not yet `taken` reads like a role (stage, population, frequency): the first whose name matches, else the first left. */
function numberLike(numbers: Column[], pattern: RegExp, taken: string[]): Column | undefined {
  const free = numbers.filter((c) => !taken.includes(c.name));
  return free.find((c) => pattern.test(c.name)) ?? free[0];
}

export function defaultConfig(type: VizType, columns: Column[]): VizConfig {
  const numbers = columns.filter((c) => columnKind(c) === "number");
  const firstText = columns.find((c) => columnKind(c) !== "number") ?? columns[0];
  const categories = columns.filter((c) => columnKind(c) === "text");
  const x = type === "scatter" || type === "bubble" || type === "histogram" ? (numbers[0] ?? columns[0])?.name ?? null : (type === "pie" || type === "heatmap" ? categories[0] ?? firstText : firstText)?.name ?? null;
  const yPool = numbers.filter((c) => c.name !== x);
  const y = (type === "histogram" ? [] : (yPool.length > 0 ? yPool : numbers.length > 0 ? numbers : columns.slice(1, 2))).slice(0, type === "line" || type === "area" || type === "bar" ? 1 : 1);
  const base: VizConfig = {
    x,
    ys: y.map((c) => ({ column: c.name, agg: type === "scatter" || type === "bubble" ? "first" : type === "counter" ? "first" : "sum" })),
    group: type === "heatmap" ? categories.find((c) => c.name !== x)?.name ?? null : null,
    size: type === "bubble" ? (yPool[1] ?? null)?.name ?? null : null,
    horizontal: false,
    legend: "auto",
    legendOrder: "normal",
    stacking: "stack",
    normalize: false,
    missing: "zero",
    xAxis: { scale: "auto", name: "", hideLabels: false, hide: false },
    yAxis: { scale: "auto", name: "", min: "", max: "", hide: false },
    series: {},
    colors: {},
    labels: false,
    bins: 10,
    counterLabel: "",
  };
  return { ...base, ...typeDefaults(type, columns, numbers, categories, firstText?.name ?? null) };
}

/** What the types added after the first nine start with: the columns each role reads best from. Older types add nothing, so their stored configs read back unchanged. */
function typeDefaults(type: VizType, columns: Column[], numbers: Column[], categories: Column[], firstText: string | null): Partial<VizConfig> {
  const sum = (c: Column | undefined) => (c ? [{ column: c.name, agg: "sum" as const }] : []);
  switch (type) {
    case "box": return { x: categories[0]?.name ?? null, ys: numbers[0] ? [{ column: numbers[0].name, agg: "first" }] : [], outliers: true };
    case "combo": return { ys: numbers.slice(0, 2).map((c) => ({ column: c.name, agg: "sum" })), legend: "auto" };
    case "funnel": return { ys: sum(numbers[0]), x: categories[0]?.name ?? firstText };
    case "cohort": {
      const date = columns.find((c) => columnKind(c) === "date") ?? categories[0] ?? columns[0];
      const stage = numberLike(numbers, /stage|period|month|week|day|age|step/i, []);
      const size = numberLike(numbers, /size|population|total|cohort/i, stage ? [stage.name] : []);
      const value = numberLike(numbers, /active|value|retained|count|users|customers/i, [stage?.name, size?.name].filter((n): n is string => !!n));
      return { x: date?.name ?? null, group: stage?.name ?? null, size: size?.name ?? null, ys: sum(value), normalize: true, missing: "zero", interval: "month" };
    }
    case "map": {
      const lat = columns.find((c) => columnKind(c) === "number" && LAT.test(c.name));
      const lon = columns.find((c) => columnKind(c) === "number" && LON.test(c.name));
      const value = numbers.find((c) => c !== lat && c !== lon);
      return { mapMode: lat && lon ? "points" : "choropleth", geometry: "world", lat: lat?.name ?? null, lon: lon?.name ?? null, x: categories[0]?.name ?? null, ys: sum(value) };
    }
    case "pivot": return { x: null, pivotRows: categories[0] ? [categories[0].name] : [], pivotCols: categories[1] ? [categories[1].name] : [], ys: sum(numbers[0]), pivotTotals: true };
    case "sankey": {
      const [source, target] = categories.length >= 2 ? categories : columns.filter((c) => columnKind(c) !== "number");
      return { x: source?.name ?? null, group: target?.name ?? null, ys: sum(numbers[0]) };
    }
    case "sunburst": return { x: null, levels: categories.slice(0, 2).map((c) => c.name), ys: sum(numbers[0]) };
    case "wordcloud": {
      const freq = numbers.find((c) => /count|freq|total|weight|score|cnt|^n$/i.test(c.name));
      return { x: categories[0]?.name ?? null, ys: sum(freq), minLength: 1, minFrequency: 1 };
    }
    default: return {};
  }
}

const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((s): s is string => typeof s === "string") : []);

/** A stored config filled in with defaults, so one saved through the API (or by an older version) with missing fields still renders. */
export function normalizeConfig(type: VizType, config: Partial<VizConfig> | null | undefined, columns: Column[]): VizConfig {
  const base = defaultConfig(type, columns);
  const c = config ?? {};
  const out: VizConfig = {
    ...base, ...c,
    ys: Array.isArray(c.ys) ? c.ys : base.ys,
    xAxis: { ...base.xAxis, ...c.xAxis },
    yAxis: { ...base.yAxis, ...c.yAxis },
    series: { ...base.series, ...c.series },
    colors: { ...base.colors, ...c.colors },
  };
  // The list fields only exist for the types that use them, so an older config never gains a key.
  if (base.levels || c.levels) out.levels = Array.isArray(c.levels) ? strings(c.levels) : base.levels;
  if (base.pivotRows || c.pivotRows) out.pivotRows = Array.isArray(c.pivotRows) ? strings(c.pivotRows) : base.pivotRows;
  if (base.pivotCols || c.pivotCols) out.pivotCols = Array.isArray(c.pivotCols) ? strings(c.pivotCols) : base.pivotCols;
  return out;
}

/** Drops references to columns that the current result no longer has, so a saved chart never crashes on new data. */
export function validConfig(cfg: VizConfig, columns: Column[]): { ok: boolean; missing: string[] } {
  const names = new Set(columns.map((c) => c.name));
  const used = [cfg.x, cfg.group, cfg.size, cfg.lat, cfg.lon, ...(cfg.levels ?? []), ...(cfg.pivotRows ?? []), ...(cfg.pivotCols ?? []), ...cfg.ys.map((y) => y.column)].filter((v): v is string => !!v);
  const missing = [...new Set(used.filter((n) => !names.has(n)))];
  return { ok: missing.length === 0, missing };
}

type SeriesDef = { key: string; label: string; color?: string };
export type ChartData = {
  rows: Record<string, number | string | null>[];
  series: SeriesDef[];
  xNumeric: boolean;
  yTitle: string;
};

export const num = (v: unknown): number | null => {
  if (v === null || v === undefined || v === "") return null;
  if (typeof v === "boolean") return v ? 1 : 0;
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
};

export const xLabel = (v: unknown): string => (v === null || v === undefined ? "null" : typeof v === "object" ? JSON.stringify(v) : String(v));

export function aggregate(values: unknown[], agg: Agg): number | null {
  if (agg === "count") return values.filter((v) => v !== null && v !== undefined).length;
  if (agg === "first") return num(values[0]);
  const ns = values.map(num).filter((n): n is number => n !== null);
  if (ns.length === 0) return null;
  switch (agg) {
    case "sum": return ns.reduce((a, b) => a + b, 0);
    case "avg": return ns.reduce((a, b) => a + b, 0) / ns.length;
    case "min": return ns.reduce((a, b) => Math.min(a, b));
    case "max": return ns.reduce((a, b) => Math.max(a, b));
  }
}

export const aggTitle = (agg: Agg, column: string) => (agg === "first" ? column : `${agg.toUpperCase()}(${column})`);

/** An axis bound typed as text: a number, or null when empty or not a number. */
export function bound(text: string): number | null {
  const n = text.trim() === "" ? Number.NaN : Number(text);
  return Number.isFinite(n) ? n : null;
}

/** Category/value table for bar, line and area charts: one row per x value, one column per series. */
export function buildCategoryData(cfg: VizConfig, result: Pick<ExecResult, "columns" | "rows">): ChartData {
  const col = (name: string | null) => (name ? result.columns.findIndex((c) => c.name === name) : -1);
  const xi = col(cfg.x), gi = col(cfg.group);
  const ys = cfg.ys.map((y) => ({ ...y, i: col(y.column) })).filter((y) => y.i >= 0);
  const xKind = xi >= 0 ? columnKind(result.columns[xi]) : "text";
  const xNumeric = xKind === "number" && cfg.xAxis.scale !== "categorical";

  type Bucket = { x: unknown; cells: Map<string, unknown[]> };
  const buckets = new Map<string, Bucket>();
  const seriesKeys: { key: string; y: (typeof ys)[number]; group: string | null }[] = [];
  const seen = new Set<string>();
  result.rows.forEach((r, rowIndex) => {
    const xv = xi >= 0 ? r[xi] : rowIndex + 1;
    const xk = xLabel(xv);
    let b = buckets.get(xk);
    if (!b) { b = { x: xv, cells: new Map() }; buckets.set(xk, b); }
    const g = gi >= 0 ? xLabel(r[gi]) : null;
    for (const y of ys) {
      const key = g !== null ? (ys.length > 1 ? `${g} - ${y.column}` : g) : aggTitle(y.agg, y.column);
      if (!seen.has(key)) { seen.add(key); seriesKeys.push({ key, y, group: g }); }
      const arr = b.cells.get(key) ?? [];
      arr.push(r[y.i]);
      b.cells.set(key, arr);
    }
  });

  const ordered = [...buckets.values()];
  if (xNumeric) ordered.sort((a, b) => (num(a.x) ?? 0) - (num(b.x) ?? 0));
  else if (xKind === "date") ordered.sort((a, b) => xLabel(a.x).localeCompare(xLabel(b.x)));

  const rows = ordered.map((b) => {
    const row: Record<string, number | string | null> = { x: xNumeric ? (num(b.x) ?? 0) : xLabel(b.x) };
    for (const s of seriesKeys) {
      const vals = b.cells.get(s.key);
      const v = vals ? aggregate(vals, s.y.agg) : null;
      row[s.key] = v === null && cfg.missing === "zero" ? 0 : v;
    }
    return row;
  });

  if (cfg.normalize) {
    for (const row of rows) {
      const total = seriesKeys.reduce((a, s) => a + (typeof row[s.key] === "number" ? (row[s.key] as number) : 0), 0);
      for (const s of seriesKeys) if (typeof row[s.key] === "number") row[s.key] = total === 0 ? 0 : ((row[s.key] as number) / total) * 100;
    }
  }

  const series = seriesKeys.map((s) => ({ key: s.key, label: cfg.series[s.key] || s.key, color: cfg.colors[s.key] || undefined }));
  if (cfg.legendOrder === "reverse") series.reverse();
  const yTitle = cfg.yAxis.name || (cfg.normalize ? "Percent" : ys.length === 1 && gi < 0 ? aggTitle(ys[0].agg, ys[0].column) : ys.length === 1 ? aggTitle(ys[0].agg, ys[0].column) : "Value");
  return { rows, series, xNumeric, yTitle };
}

export type ScatterGroup = { key: string; label: string; color?: string; points: { x: number; y: number; z: number }[] };

export function buildScatterData(cfg: VizConfig, result: Pick<ExecResult, "columns" | "rows">): ScatterGroup[] {
  const col = (name: string | null) => (name ? result.columns.findIndex((c) => c.name === name) : -1);
  const xi = col(cfg.x), yi = col(cfg.ys[0]?.column ?? null), gi = col(cfg.group), zi = col(cfg.size);
  if (xi < 0 || yi < 0) return [];
  const groups = new Map<string, ScatterGroup["points"]>();
  for (const r of result.rows) {
    const x = num(r[xi]), y = num(r[yi]);
    if (x === null || y === null) continue;
    const key = gi >= 0 ? xLabel(r[gi]) : (cfg.ys[0]?.column ?? "series");
    const arr = groups.get(key) ?? [];
    arr.push({ x, y, z: zi >= 0 ? (num(r[zi]) ?? 1) : 1 });
    groups.set(key, arr);
  }
  return [...groups.entries()].map(([key, points]) => ({ key, label: cfg.series[key] || key, color: cfg.colors[key] || undefined, points }));
}

export function buildHistogram(cfg: VizConfig, result: Pick<ExecResult, "columns" | "rows">): { rows: { x: string; count: number }[] } {
  const xi = result.columns.findIndex((c) => c.name === cfg.x);
  const values = xi < 0 ? [] : result.rows.map((r) => num(r[xi])).filter((n): n is number => n !== null);
  if (values.length === 0) return { rows: [] };
  const min = values.reduce((a, b) => Math.min(a, b)), max = values.reduce((a, b) => Math.max(a, b));
  const bins = Math.max(1, Math.min(200, Math.floor(cfg.bins) || 10));
  const width = (max - min) / bins || 1;
  const counts = new Array<number>(bins).fill(0);
  for (const v of values) counts[Math.min(bins - 1, Math.floor((v - min) / width))] += 1;
  const fmt = (n: number) => (Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/\.?0+$/, ""));
  return { rows: counts.map((count, i) => ({ x: `${fmt(min + i * width)} - ${fmt(min + (i + 1) * width)}`, count })) };
}

export type PieData = { name: string; value: number; color?: string }[];

export function buildPie(cfg: VizConfig, result: Pick<ExecResult, "columns" | "rows">): PieData {
  const xi = result.columns.findIndex((c) => c.name === cfg.x);
  const y = cfg.ys[0];
  const yi = y ? result.columns.findIndex((c) => c.name === y.column) : -1;
  if (xi < 0 || yi < 0) return [];
  const buckets = new Map<string, unknown[]>();
  for (const r of result.rows) {
    const k = xLabel(r[xi]);
    const arr = buckets.get(k) ?? [];
    arr.push(r[yi]);
    buckets.set(k, arr);
  }
  return [...buckets.entries()]
    .map(([name, vals]) => ({ name: cfg.series[name] || name, value: aggregate(vals, y.agg) ?? 0, color: cfg.colors[name] || undefined }))
    .filter((d) => d.value > 0);
}

export type HeatmapData = { xs: string[]; ys: string[]; cells: Map<string, number>; min: number; max: number };

export function buildHeatmap(cfg: VizConfig, result: Pick<ExecResult, "columns" | "rows">): HeatmapData {
  const xi = result.columns.findIndex((c) => c.name === cfg.x);
  const yi = result.columns.findIndex((c) => c.name === cfg.group);
  const y = cfg.ys[0];
  const vi = y ? result.columns.findIndex((c) => c.name === y.column) : -1;
  const xs: string[] = [], ysList: string[] = [];
  const raw = new Map<string, unknown[]>();
  if (xi >= 0 && yi >= 0 && vi >= 0) {
    for (const r of result.rows) {
      const xk = xLabel(r[xi]), yk = xLabel(r[yi]);
      if (!xs.includes(xk)) xs.push(xk);
      if (!ysList.includes(yk)) ysList.push(yk);
      const key = `${xk}\u0000${yk}`;
      const arr = raw.get(key) ?? [];
      arr.push(r[vi]);
      raw.set(key, arr);
    }
  }
  const cells = new Map<string, number>();
  let min = Infinity, max = -Infinity;
  for (const [k, vals] of raw) {
    const v = aggregate(vals, y.agg);
    if (v === null) continue;
    cells.set(k, v);
    min = Math.min(min, v);
    max = Math.max(max, v);
  }
  return { xs, ys: ysList, cells, min: Number.isFinite(min) ? min : 0, max: Number.isFinite(max) ? max : 0 };
}

export function counterValue(cfg: VizConfig, result: Pick<ExecResult, "columns" | "rows">): { value: number | string | null; label: string } {
  const y = cfg.ys[0];
  const yi = y ? result.columns.findIndex((c) => c.name === y.column) : -1;
  if (yi < 0) return { value: null, label: "" };
  const label = cfg.counterLabel || (y.agg === "first" ? y.column : aggTitle(y.agg, y.column));
  if (y.agg === "first") {
    const v = result.rows[0]?.[yi];
    return { value: v === undefined ? null : typeof v === "object" && v !== null ? JSON.stringify(v) : (v as string | number | null), label };
  }
  return { value: aggregate(result.rows.map((r) => r[yi]), y.agg), label };
}

export function formatNumber(n: number): string {
  if (Math.abs(n) >= 1e15 || (n !== 0 && Math.abs(n) < 1e-6)) return n.toExponential(3);
  return n.toLocaleString(undefined, { maximumFractionDigits: 5 });
}
