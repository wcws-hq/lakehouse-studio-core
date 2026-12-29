// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { compactNumber, paletteColor, type CartesianSeries, type CartesianSpec, type TreeNode, type ValueFmt, type VizSpec } from "@/components/charts";
import type { DataResult, FieldRef, SeriesKind, Viz } from "../types";
import {
  applyAgg,
  binKey,
  buildCartesian,
  buildHeatmap,
  buildHistogram,
  buildScatter,
  catLabel,
  fieldIndex,
  fieldValues,
  groupRows,
  hasField,
  orderKeys,
  refLabel,
  toNumber,
  tooltipExtras,
  valueKind,
  type SeriesData,
} from "./aggregate";
import { defaultFormat } from "./defaults";
import { formatValue } from "./format";

/**
 * Loader from a saved dashboard Viz plus its rows to a VizSpec, the description the chart engine draws.
 * `order` lists the series (or slice) names of the whole dataset so small multiples keep one color per name;
 * it needs the palette in effect. Series with an explicit `series_colors` entry always keep that color.
 */
export type SpecOptions = { palette: readonly string[]; order?: string[]; hideLegend?: boolean };

const DATE_FORMAT = { ...defaultFormat(), type: "date" } as const;

/** Tick and label formatter for a numeric axis: compact in auto mode, otherwise the field's own format. */
function axisFormatter(ref: FieldRef | undefined): ValueFmt {
  if (!ref || ref.format.type === "auto") {
    const prefix = ref?.format.prefix ?? "";
    const suffix = ref?.format.suffix ?? "";
    return (v) => `${prefix}${compactNumber(v)}${suffix}`;
  }
  return (v) => formatValue(v, ref.format);
}

/** Tooltip and label formatter for a field's values. */
function valueFormatter(ref: FieldRef): ValueFmt {
  return (v) => formatValue(v, ref.format);
}

function colorFor(viz: Viz, opts: SpecOptions, name: string, index: number): string | undefined {
  const fixed = viz.series_colors[name];
  if (fixed) return fixed;
  if (!opts.order || opts.palette.length === 0) return undefined;
  return paletteColor(opts.palette, opts.order.includes(name) ? opts.order.indexOf(name) : index);
}

function maxAbs(values: (number | null)[]): number {
  let m = 0;
  for (const v of values) if (v !== null && Math.abs(v) > m) m = Math.abs(v);
  return m;
}

function kindOf(viz: Viz, s: SeriesData): SeriesKind {
  if (viz.chart === "combo") return viz.series_kind[s.field] ?? (viz.y.findIndex((r) => r.field === s.field) === 0 ? "bar" : "line");
  return viz.chart === "line" ? "line" : viz.chart === "area" ? "area" : "bar";
}

function cartesianSpec(viz: Viz, data: DataResult, opts: SpecOptions): CartesianSpec | null {
  const model = buildCartesian(data, viz);
  const { cats, series } = model;
  if (cats.length === 0 || series.length === 0) return null;

  const kinds = series.map((s) => kindOf(viz, s));
  // A combo line whose scale is 10x apart from the bars goes on a right axis.
  const right = series.map(() => false);
  if (viz.chart === "combo") {
    const leftMax = Math.max(0, ...series.map((s, i) => (kinds[i] !== "line" ? maxAbs(s.values) : 0)));
    series.forEach((s, i) => {
      if (kinds[i] !== "line" || leftMax === 0) return;
      const m = maxAbs(s.values);
      right[i] = m > 0 && (m / leftMax > 10 || m / leftMax < 0.1);
    });
  }

  const out: CartesianSeries[] = series.map((s, i) => ({
    name: s.name,
    kind: kinds[i],
    values: s.values,
    axis: right[i] ? "right" : "left",
    format: valueFormatter(s.ref),
    color: colorFor(viz, opts, s.name, i),
    unstacked: viz.chart === "combo" && kinds[i] === "area",
  }));

  const stacked = viz.stacking === "grouped" ? "none" : viz.stacking;
  const stack: CartesianSpec["stack"] = viz.chart === "bar" || viz.chart === "area" ? stacked : viz.chart === "combo" && stacked !== "none" ? "stacked" : "none";
  const yTitle = viz.y_title || (viz.y.length === 1 ? refLabel(viz.y[0]) : "");
  const rightRef = series.find((_, i) => right[i])?.ref;

  return {
    type: "cartesian",
    categories: cats.map((c) => c.label),
    series: out,
    stack,
    horizontal: viz.swap_axes && viz.chart === "bar",
    x: { title: viz.x_title || (viz.x ? refLabel(viz.x) : "") },
    y: { title: yTitle || undefined, format: axisFormatter(series.find((_, i) => !right[i])?.ref), min: viz.y_min, max: viz.y_max, log: viz.y_log },
    yRight: rightRef ? { format: axisFormatter(rightRef), log: viz.y_log } : undefined,
    legend: opts.hideLegend ? "hidden" : viz.legend,
    labels: viz.labels,
    smooth: true,
    extras: viz.tooltip.length > 0 ? model.extras : undefined,
  };
}

function scatterSpec(viz: Viz, data: DataResult, opts: SpecOptions): VizSpec | null {
  const x = viz.x;
  const y = viz.y[0];
  const { groups, temporalX } = buildScatter(data, viz);
  if (!x || !y || groups.length === 0) return null;
  const dateFmt: ValueFmt = (v) => formatValue(new Date(v).toISOString(), DATE_FORMAT);
  const xTip: ValueFmt = temporalX ? dateFmt : (v) => formatValue(v, x.format.type === "auto" ? { ...x.format, decimals: null } : x.format);
  const yTip: ValueFmt = y.format.type === "auto" ? (v) => `${y.format.prefix}${compactNumber(v)}${y.format.suffix}` : (v) => formatValue(v, y.format);
  return {
    type: "scatter",
    groups: groups.map((g, i) => {
      const name = g.name ?? refLabel(y);
      return { name, color: colorFor(viz, opts, name, i), points: g.points.map((p) => ({ x: p.x, y: p.y, size: p.z, extras: p.extras })) };
    }),
    x: { title: viz.x_title || refLabel(x), temporal: temporalX, format: temporalX ? undefined : axisFormatter(x) },
    y: { title: viz.y_title || refLabel(y), format: axisFormatter(y), min: viz.y_min, max: viz.y_max, log: viz.y_log },
    legend: opts.hideLegend ? "hidden" : viz.legend,
    tipFormatX: xTip,
    tipFormatY: yTip,
  };
}

/** One value per category of the first y field, as the pie and funnel need. */
function singleSeries(viz: Viz, data: DataResult) {
  const model = buildCartesian(data, { ...viz, y: viz.y.slice(0, 1), color: null });
  return { cats: model.cats, series: model.series[0] };
}

function pieSpec(viz: Viz, data: DataResult, opts: SpecOptions): VizSpec | null {
  const { cats, series } = singleSeries(viz, data);
  if (!series) return null;
  const slices = cats.flatMap((c, i) => {
    const v = series.values[i];
    return v !== null && v > 0 ? [{ name: c.label, value: v, color: colorFor(viz, opts, c.label, i) }] : [];
  });
  if (slices.length === 0) return null;
  return {
    type: "pie",
    slices,
    format: valueFormatter(series.ref),
    valueTitle: refLabel(series.ref),
    legend: opts.hideLegend ? "hidden" : viz.legend === "auto" ? "right" : viz.legend,
    labels: viz.labels,
  };
}

function funnelSpec(viz: Viz, data: DataResult, opts: SpecOptions): VizSpec | null {
  const { cats, series } = singleSeries(viz, data);
  if (!series || cats.length === 0) return null;
  const values = series.values.map((v) => Math.max(0, v ?? 0));
  if (Math.max(...values) <= 0) return null;
  return {
    type: "funnel",
    stages: cats.map((c, i) => ({ name: c.label, value: values[i], color: colorFor(viz, opts, c.label, i) })),
    format: valueFormatter(series.ref),
    valueTitle: refLabel(series.ref),
    labels: viz.labels,
    // Stage names sit inside the funnel, so a legend only appears when asked for.
    legend: opts.hideLegend || viz.legend === "auto" ? "hidden" : viz.legend,
  };
}

function histogramSpec(viz: Viz, data: DataResult, opts: SpecOptions): VizSpec | null {
  const bins = buildHistogram(data, viz);
  if (bins.length === 0) return null;
  const fmt = axisFormatter(viz.x ?? undefined);
  return {
    type: "cartesian",
    categories: bins.map((b) => `${fmt(b.lo)} - ${fmt(b.hi)}`),
    series: [{ name: "Count", kind: "bar", values: bins.map((b) => b.count), color: colorFor(viz, opts, "Count", 0) }],
    stack: "none",
    categoryGap: "4%",
    x: { title: viz.x_title || (viz.x ? refLabel(viz.x) : "") },
    y: { title: viz.y_title || "Count", min: viz.y_min, max: viz.y_max, log: viz.y_log },
    legend: "hidden",
    labels: viz.labels,
  };
}

function heatmapSpec(viz: Viz, data: DataResult): VizSpec | null {
  const map = buildHeatmap(data, viz);
  const x = viz.x;
  const y = viz.y[0];
  const color = viz.color;
  if (!x || !y || map.xs.length === 0 || map.ys.length === 0) return null;
  const cells = map.cells.flatMap((row, r) =>
    row.flatMap((cell, c) => (cell ? [{ x: c, y: r, value: cell.value, extras: tooltipExtras(data, viz.tooltip, cell.rows) }] : [])),
  );
  return {
    type: "heatmap",
    xs: map.xs.map((c) => c.label),
    ys: map.ys.map((c) => c.label),
    cells,
    min: map.min,
    max: map.max,
    scale: viz.color_scheme,
    legend: color !== null && viz.legend !== "hidden",
    labels: viz.labels,
    format: color ? valueFormatter(color) : undefined,
    valueTitle: color ? refLabel(color) : undefined,
    x: { title: viz.x_title || refLabel(x) },
    y: { title: viz.y_title || refLabel(y) },
  };
}

/** Linear interpolation quantile of an ascending array. */
function quantile(sorted: number[], p: number): number {
  const pos = (sorted.length - 1) * p;
  const lo = Math.floor(pos);
  const hi = Math.ceil(pos);
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo);
}

/** Quartiles per x group; whiskers reach the furthest points within 1.5 IQR and the rest are outliers. */
function boxSpec(viz: Viz, data: DataResult, opts: SpecOptions): VizSpec | null {
  const y = viz.y[0];
  if (!hasField(data, y ?? null)) return null;
  const yi = fieldIndex(data, y.field);
  const x = hasField(data, viz.x) ? viz.x : null;

  const groups: { label: string; rows: number[] }[] = [];
  if (x) {
    const byKey = groupRows(data, fieldIndex(data, x.field), x.bin);
    for (const key of orderKeys([...byKey.keys()], valueKind(fieldValues(data, x.field)), x.sort)) {
      const g = byKey.get(key)!;
      groups.push({ label: catLabel(g.key, g.raw, x), rows: g.rows });
    }
  } else {
    groups.push({ label: refLabel(y), rows: data.rows.map((_, i) => i) });
  }

  const categories: string[] = [];
  const boxes: [number, number, number, number, number][] = [];
  const outliers: [number, number][] = [];
  for (const g of groups) {
    const nums = g.rows.flatMap((r) => {
      const n = toNumber(data.rows[r][yi]);
      return n === null ? [] : [n];
    }).sort((a, b) => a - b);
    if (nums.length === 0) continue;
    const q1 = quantile(nums, 0.25);
    const q3 = quantile(nums, 0.75);
    const fenceLo = q1 - 1.5 * (q3 - q1);
    const fenceHi = q3 + 1.5 * (q3 - q1);
    const inside = nums.filter((n) => n >= fenceLo && n <= fenceHi);
    const idx = categories.length;
    categories.push(g.label);
    boxes.push([inside[0], q1, quantile(nums, 0.5), q3, inside[inside.length - 1]]);
    for (const n of nums) if (n < fenceLo || n > fenceHi) outliers.push([idx, n]);
  }
  if (categories.length === 0) return null;
  return {
    type: "box",
    categories,
    boxes,
    outliers,
    name: refLabel(y),
    color: colorFor(viz, opts, refLabel(y), 0),
    x: { title: viz.x_title || (x ? refLabel(x) : "") },
    y: { title: viz.y_title || refLabel(y), format: axisFormatter(y), min: viz.y_min, max: viz.y_max, log: viz.y_log },
  };
}

/** x categories sized by y; an optional color field becomes the parent group of each category. */
function treemapSpec(viz: Viz, data: DataResult): VizSpec | null {
  const x = viz.x;
  const y = viz.y[0];
  if (!hasField(data, x) || !hasField(data, y ?? null)) return null;
  const yi = fieldIndex(data, y.field);
  const parent = hasField(data, viz.color) ? viz.color : null;

  const leaves = (rows: number[]): TreeNode[] => {
    const byKey = groupRows(data, fieldIndex(data, x.field), x.bin, rows);
    return [...byKey.values()].flatMap((g) => {
      const v = applyAgg(g.rows.map((r) => data.rows[r][yi]), y.agg);
      return v !== null && v > 0 ? [{ name: catLabel(g.key, g.raw, x), value: v }] : [];
    });
  };

  let nodes: TreeNode[];
  if (parent) {
    const byParent = groupRows(data, fieldIndex(data, parent.field), parent.bin);
    nodes = [...byParent.values()].flatMap((g) => {
      const name = catLabel(g.key, g.raw, parent);
      const children = leaves(g.rows);
      return children.length > 0 ? [{ name, children, color: viz.series_colors[name] }] : [];
    });
  } else {
    nodes = leaves(data.rows.map((_, i) => i)).map((n) => ({ ...n, color: viz.series_colors[n.name] }));
  }
  if (nodes.length === 0) return null;
  return { type: "treemap", nodes, format: valueFormatter(y), valueTitle: refLabel(y) };
}

/** x is the source, color the target and y the flow. Links that would close a cycle are dropped because a sankey must be acyclic. */
function sankeySpec(viz: Viz, data: DataResult): VizSpec | null {
  const x = viz.x;
  const y = viz.y[0];
  const target = viz.color;
  if (!hasField(data, x) || !hasField(data, y ?? null) || !hasField(data, target)) return null;
  const xi = fieldIndex(data, x.field);
  const ti = fieldIndex(data, target.field);
  const yi = fieldIndex(data, y.field);

  const pairs = new Map<string, { source: string; target: string; rows: number[] }>();
  data.rows.forEach((row, r) => {
    const sk = binKey(row[xi], x.bin);
    const tk = binKey(row[ti], target.bin);
    const key = `${sk}\u0002${tk}`;
    const hit = pairs.get(key);
    if (hit) hit.rows.push(r);
    else pairs.set(key, { source: catLabel(sk, row[xi], x), target: catLabel(tk, row[ti], target), rows: [r] });
  });

  const flows = [...pairs.values()].flatMap((p) => {
    const value = applyAgg(p.rows.map((r) => data.rows[r][yi]), y.agg);
    return value !== null && value > 0 && p.source !== p.target ? [{ source: p.source, target: p.target, value }] : [];
  }).sort((a, b) => b.value - a.value);

  const next = new Map<string, string[]>();
  const reaches = (from: string, to: string): boolean => {
    const seen = new Set<string>();
    const stack = [from];
    while (stack.length > 0) {
      const n = stack.pop()!;
      if (n === to) return true;
      if (seen.has(n)) continue;
      seen.add(n);
      stack.push(...(next.get(n) ?? []));
    }
    return false;
  };
  const links = flows.filter((l) => {
    if (reaches(l.target, l.source)) return false;
    next.set(l.source, [...(next.get(l.source) ?? []), l.target]);
    return true;
  });
  if (links.length === 0) return null;
  const names = [...new Set(links.flatMap((l) => [l.source, l.target]))];
  return { type: "sankey", nodes: names.map((name) => ({ name })), links, format: valueFormatter(y), valueTitle: refLabel(y) };
}

/** Cohort retention. x is the cohort, color the period (stage) and y the value; cells show the value as a percent of the cohort's size. */
function cohortSpec(viz: Viz, data: DataResult): VizSpec | null {
  const x = viz.x;
  const y = viz.y[0];
  const period = viz.color;
  if (!hasField(data, x) || !hasField(data, y ?? null) || !hasField(data, period)) return null;
  const yi = fieldIndex(data, y.field);
  const pi = fieldIndex(data, period.field);
  const sizeRef = hasField(data, viz.size) ? viz.size : null;
  const known = (g: { raw: unknown }) => g.raw !== null && g.raw !== undefined;

  const cohorts = groupRows(data, fieldIndex(data, x.field), x.bin);
  const periods = groupRows(data, pi, period.bin);
  const periodKeys = orderKeys([...periods.keys()].filter((k) => known(periods.get(k)!)), valueKind(fieldValues(data, period.field)), period.sort === "none" ? "asc" : period.sort);
  const periodIndex = new Map(periodKeys.map((k, i) => [k, i]));
  const cohortKeys = orderKeys([...cohorts.keys()].filter((k) => known(cohorts.get(k)!)), valueKind(fieldValues(data, x.field)), x.sort);
  const fmt = valueFormatter(y);

  const ys: string[] = [];
  const cells: { x: number; y: number; value: number | null; extras: { label: string; value: string }[] }[] = [];
  for (const key of cohortKeys) {
    const cohort = cohorts.get(key)!;
    const byPeriod = groupRows(data, pi, period.bin, cohort.rows);
    const values = new Map<number, { value: number; rows: number[] }>();
    for (const [pk, g] of byPeriod) {
      const idx = periodIndex.get(pk);
      const value = idx === undefined ? null : applyAgg(g.rows.map((r) => data.rows[r][yi]), y.agg);
      if (idx !== undefined && value !== null) values.set(idx, { value, rows: g.rows });
    }
    if (values.size === 0) continue;
    // The cohort size is the largest value of the optional size field, else the value of the cohort's first period.
    const first = values.get(Math.min(...values.keys()))!.value;
    const sizes = sizeRef ? cohort.rows.flatMap((r) => toNumber(data.rows[r][fieldIndex(data, sizeRef.field)]) ?? []) : [];
    const total = sizes.length > 0 ? Math.max(...sizes) : first;
    if (!(total > 0)) continue;
    const row = ys.length;
    ys.push(catLabel(cohort.key, cohort.raw, x));
    for (const [idx, v] of values) cells.push({ x: idx, y: row, value: (v.value / total) * 100, extras: [{ label: refLabel(y), value: fmt(v.value) }, { label: "Cohort size", value: fmt(total) }, ...tooltipExtras(data, viz.tooltip, v.rows)] });
  }
  if (cells.length === 0) return null;
  let max = 100;
  for (const c of cells) if (c.value !== null && c.value > max) max = c.value;
  return {
    type: "heatmap",
    xs: periodKeys.map((k) => catLabel(k, periods.get(k)!.raw, period)),
    ys,
    cells,
    min: 0,
    max,
    scale: viz.color_scheme,
    legend: viz.legend !== "hidden",
    labels: viz.labels,
    tableView: true,
    format: (v) => `${v >= 10 || v === 0 ? Math.round(v) : v.toFixed(1)}%`,
    valueTitle: "Share of the cohort",
    x: { title: viz.x_title || refLabel(period) },
    y: { title: viz.y_title || refLabel(x) },
  };
}

/** Sunburst from up to three hierarchy fields (center ring first), sized by y. Groups without a positive total are left out. */
function sunburstSpec(viz: Viz, data: DataResult): VizSpec | null {
  const levels = viz.levels.filter((r) => hasField(data, r)).slice(0, 3);
  const y = viz.y[0];
  if (levels.length === 0 || !hasField(data, y ?? null)) return null;
  const yi = fieldIndex(data, y.field);
  const build = (rows: number[] | undefined, depth: number): TreeNode[] => {
    const ref = levels[depth];
    return [...groupRows(data, fieldIndex(data, ref.field), ref.bin, rows).values()].flatMap((g): TreeNode[] => {
      const name = catLabel(g.key, g.raw, ref);
      const color = depth === 0 ? viz.series_colors[name] : undefined;
      if (depth + 1 < levels.length) {
        const children = build(g.rows, depth + 1);
        return children.length > 0 ? [{ name, children, color }] : [];
      }
      const value = applyAgg(g.rows.map((r) => data.rows[r][yi]), y.agg);
      return value !== null && value > 0 ? [{ name, value, color }] : [];
    });
  };
  const nodes = build(undefined, 0);
  return nodes.length === 0 ? null : { type: "sunburst", nodes, format: valueFormatter(y), valueTitle: refLabel(y) };
}

/** Word cloud: x is the word, y its frequency. Words with no positive value are left out. */
function wordCloudSpec(viz: Viz, data: DataResult): VizSpec | null {
  const x = viz.x;
  const y = viz.y[0];
  if (!hasField(data, x) || !hasField(data, y ?? null)) return null;
  const yi = fieldIndex(data, y.field);
  const words = [...groupRows(data, fieldIndex(data, x.field), x.bin).values()]
    .flatMap((g) => {
      const value = g.raw === null || g.raw === undefined ? null : applyAgg(g.rows.map((r) => data.rows[r][yi]), y.agg);
      const text = catLabel(g.key, g.raw, x);
      return value !== null && value > 0 ? [{ text, value, color: viz.series_colors[text] }] : [];
    })
    .sort((a, b) => b.value - a.value);
  return words.length === 0 ? null : { type: "wordcloud", words, format: valueFormatter(y), valueTitle: refLabel(y) };
}

/** Point map (latitude and longitude per row, optional value for the marker size) or choropleth (region key and value). Geometry is built in. */
function mapSpec(viz: Viz, data: DataResult): VizSpec | null {
  const y = hasField(data, viz.y[0] ?? null) ? viz.y[0] : null;
  const common = { type: "map" as const, scale: viz.color_scheme, legend: viz.legend !== "hidden", format: y ? valueFormatter(y) : undefined, valueTitle: y ? refLabel(y) : undefined };
  if (viz.map_mode === "points") {
    if (!hasField(data, viz.lat) || !hasField(data, viz.lon)) return null;
    const li = fieldIndex(data, viz.lat.field);
    const oi = fieldIndex(data, viz.lon.field);
    const yi = y ? fieldIndex(data, y.field) : -1;
    const ni = hasField(data, viz.region) ? fieldIndex(data, viz.region.field) : -1;
    const points = data.rows.map((row) => ({
      lat: toNumber(row[li]) ?? NaN,
      lon: toNumber(row[oi]) ?? NaN,
      value: yi >= 0 ? toNumber(row[yi]) : null,
      name: ni >= 0 && row[ni] !== null && row[ni] !== undefined ? String(row[ni]) : undefined,
    }));
    return { ...common, mode: "points", geometry: "world", points };
  }
  const region = viz.region;
  if (!hasField(data, region) || !y) return null;
  const yi = fieldIndex(data, y.field);
  const regions = [...groupRows(data, fieldIndex(data, region.field), "none").values()].map((g) => ({
    key: catLabel(g.key, g.raw, region),
    value: applyAgg(g.rows.map((r) => data.rows[r][yi]), y.agg),
  }));
  return { ...common, mode: "choropleth", geometry: viz.map_geometry, regions };
}

/** The spec for a chart type, or null when there is nothing to draw. Counter, table and pivot are not charts. */
export function vizToSpec(viz: Viz, data: DataResult, opts: SpecOptions): VizSpec | null {
  switch (viz.chart) {
    case "bar":
    case "line":
    case "area":
    case "combo":
      return cartesianSpec(viz, data, opts);
    case "scatter":
      return scatterSpec(viz, data, opts);
    case "pie":
      return pieSpec(viz, data, opts);
    case "funnel":
      return funnelSpec(viz, data, opts);
    case "histogram":
      return histogramSpec(viz, data, opts);
    case "heatmap":
      return heatmapSpec(viz, data);
    case "box":
      return boxSpec(viz, data, opts);
    case "treemap":
      return treemapSpec(viz, data);
    case "sankey":
      return sankeySpec(viz, data);
    case "cohort":
      return cohortSpec(viz, data);
    case "sunburst":
      return sunburstSpec(viz, data);
    case "wordcloud":
      return wordCloudSpec(viz, data);
    case "map":
      return mapSpec(viz, data);
    case "counter":
    case "table":
    case "pivot":
      return null;
  }
}

/** Series or slice names across the whole dataset, so each facet colors the same name the same way. */
export function facetOrder(viz: Viz, data: DataResult): string[] {
  switch (viz.chart) {
    case "scatter":
      return buildScatter(data, viz).groups.flatMap((g) => (g.name === null ? [] : [g.name]));
    case "pie":
    case "funnel":
      return singleSeries(viz, data).cats.map((c) => c.label);
    case "bar":
    case "line":
    case "area":
    case "combo":
      return buildCartesian(data, viz).series.map((s) => s.name);
    default:
      return [];
  }
}
