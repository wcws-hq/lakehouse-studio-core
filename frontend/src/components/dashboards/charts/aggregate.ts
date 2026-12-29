// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Agg, DataResult, DateBin, FieldRef, Sort, Viz } from "../types";
import { MONTHS, formatDateParts, formatValue, parseIso, type IsoParts } from "./format";

/** Category key used for null values so they sort last and never collide with data. */
const NULL_KEY = "\u0000";
const SEP = "\u0001";

export type ValueKind = "time" | "num" | "text";
type Cat = { key: string; label: string };
export type Extra = { label: string; value: string };

export function toNumber(v: unknown): number | null {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v === "bigint") return Number(v);
  if (typeof v === "string") {
    const t = v.trim();
    if (t === "") return null;
    const n = Number(t);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

export function refLabel(ref: FieldRef): string {
  return ref.label || ref.field;
}

export function fieldIndex(data: DataResult, field: string): number {
  return data.columns.indexOf(field);
}

export function fieldValues(data: DataResult, field: string): unknown[] {
  const i = fieldIndex(data, field);
  return i < 0 ? [] : data.rows.map((r) => r[i]);
}

export function hasField(data: DataResult, ref: FieldRef | null): ref is FieldRef {
  return ref !== null && fieldIndex(data, ref.field) >= 0;
}

const isNil = (v: unknown) => v === null || v === undefined;

/** Applies an aggregate. "none" sums numeric values, so rows that land on the same group still produce one number. */
export function applyAgg(values: unknown[], agg: Agg): number | null {
  if (agg === "count") return values.reduce<number>((n, v) => (isNil(v) ? n : n + 1), 0);
  if (agg === "countdistinct") return new Set(values.filter((v) => !isNil(v)).map((v) => (typeof v === "object" ? JSON.stringify(v) : String(v)))).size;
  const nums: number[] = [];
  for (const v of values) {
    const n = toNumber(v);
    if (n !== null) nums.push(n);
  }
  if (nums.length === 0) return null;
  switch (agg) {
    case "avg":
      return nums.reduce((a, b) => a + b, 0) / nums.length;
    case "min":
      return nums.reduce((a, b) => Math.min(a, b));
    case "max":
      return nums.reduce((a, b) => Math.max(a, b));
    case "median": {
      nums.sort((a, b) => a - b);
      const mid = nums.length >> 1;
      return nums.length % 2 ? nums[mid] : (nums[mid - 1] + nums[mid]) / 2;
    }
    default:
      return nums.reduce((a, b) => a + b, 0);
  }
}

/** Like applyAgg, but "none" returns the first non-null raw value so text fields survive. */
export function aggRaw(values: unknown[], agg: Agg): unknown {
  if (agg === "none") return values.find((v) => !isNil(v)) ?? null;
  return applyAgg(values, agg);
}

export function valueKind(values: unknown[]): ValueKind {
  let seen = false;
  let time = true;
  let num = true;
  for (const v of values) {
    if (isNil(v)) continue;
    seen = true;
    if (time && parseIso(v) === null) time = false;
    if (num && (typeof v !== "number" || !Number.isFinite(v))) num = false;
    if (!time && !num) return "text";
  }
  if (!seen) return "text";
  return time ? "time" : num ? "num" : "text";
}

const pad = (n: number) => String(n).padStart(2, "0");

function binParts(p: IsoParts, bin: Exclude<DateBin, "none">): string {
  switch (bin) {
    case "year":
      return String(p.y);
    case "quarter":
      return `${p.y}-Q${Math.ceil(p.mo / 3)}`;
    case "month":
      return `${p.y}-${pad(p.mo)}`;
    case "week": {
      const t = Date.UTC(p.y, p.mo - 1, p.d);
      const monday = new Date(t - ((new Date(t).getUTCDay() + 6) % 7) * 86400000);
      return `${monday.getUTCFullYear()}-${pad(monday.getUTCMonth() + 1)}-${pad(monday.getUTCDate())}`;
    }
    case "day":
      return `${p.y}-${pad(p.mo)}-${pad(p.d)}`;
    case "hour":
      return `${p.y}-${pad(p.mo)}-${pad(p.d)} ${pad(p.h)}:00`;
  }
}

/** Group key for a value, applying date binning to ISO strings. Keys of the same bin sort chronologically as text. */
export function binKey(raw: unknown, bin: DateBin): string {
  if (isNil(raw)) return NULL_KEY;
  if (bin !== "none") {
    const p = parseIso(raw);
    if (p) return binParts(p, bin);
  }
  return typeof raw === "object" ? JSON.stringify(raw) : String(raw);
}

function binLabel(key: string, bin: Exclude<DateBin, "none">): string {
  if (bin === "year") return key;
  if (bin === "quarter") {
    const [y, q] = key.split("-");
    return `${q} ${y}`;
  }
  if (bin === "month") {
    const [y, m] = key.split("-");
    return `${MONTHS[Number(m) - 1] ?? m} ${y}`;
  }
  const p = parseIso(key);
  return p ? formatDateParts(p, bin === "hour") : key;
}

/** Display label for a category key, honoring bin and explicit formats. */
export function catLabel(key: string, raw: unknown, ref: FieldRef): string {
  if (key === NULL_KEY) return "Null";
  const p = parseIso(raw);
  if (ref.bin !== "none" && p) return binLabel(key, ref.bin);
  if (ref.format.type !== "auto") return formatValue(raw, ref.format);
  if (p) return formatDateParts(p, p.hasTime && (p.h !== 0 || p.mi !== 0));
  return key;
}

function compareText(a: string, b: string): number {
  return a.localeCompare(b, undefined, { numeric: true });
}

/** General comparison for table sorting. Callers handle nulls. */
export function compareValues(a: unknown, b: unknown): number {
  if (typeof a === "number" && typeof b === "number") return a - b;
  const na = toNumber(a);
  const nb = toNumber(b);
  if (na !== null && nb !== null) return na - nb;
  return compareText(String(a), String(b));
}

/** Orders category keys. With sort "none", temporal and numeric keys ascend and text keeps its first-seen order. */
export function orderKeys(keys: string[], kind: ValueKind, sort: Sort): string[] {
  const out = keys.filter((k) => k !== NULL_KEY);
  const mode = sort === "none" ? (kind === "text" ? "none" : "asc") : sort;
  if (mode !== "none") {
    out.sort(kind === "num" ? (a, b) => Number(a) - Number(b) : compareText);
    if (mode === "desc") out.reverse();
  }
  if (out.length !== keys.length) out.push(NULL_KEY);
  return out;
}

export type Group = { key: string; raw: unknown; rows: number[] };

/** Groups row indexes by the (binned) value of one column, in first-seen order. */
export function groupRows(data: DataResult, colIdx: number, bin: DateBin, subset?: number[]): Map<string, Group> {
  const groups = new Map<string, Group>();
  const visit = (r: number) => {
    const raw = data.rows[r][colIdx];
    const key = binKey(raw, bin);
    const g = groups.get(key);
    if (g) g.rows.push(r);
    else groups.set(key, { key, raw, rows: [r] });
  };
  if (subset) subset.forEach(visit);
  else for (let r = 0; r < data.rows.length; r++) visit(r);
  return groups;
}

export function tooltipExtras(data: DataResult, refs: FieldRef[], rows: number[]): Extra[] {
  const out: Extra[] = [];
  for (const t of refs) {
    const i = fieldIndex(data, t.field);
    if (i < 0) continue;
    out.push({ label: refLabel(t), value: formatValue(aggRaw(rows.map((r) => data.rows[r][i]), t.agg), t.format) });
  }
  return out;
}

function orderedGroups(groups: Map<string, Group>, kind: ValueKind, sort: Sort): Group[] {
  return orderKeys([...groups.keys()], kind, sort).map((k) => groups.get(k)!);
}

export type SeriesData = { name: string; field: string; ref: FieldRef; values: (number | null)[] };
export type Cartesian = { cats: Cat[]; series: SeriesData[]; extras: Extra[][]; kind: ValueKind };

const EMPTY_CARTESIAN: Cartesian = { cats: [], series: [], extras: [], kind: "text" };

/** Aggregates rows into x categories by series (one per y field, or per color value when a color field is set). */
export function buildCartesian(data: DataResult, viz: Viz): Cartesian {
  const x = viz.x;
  if (!hasField(data, x)) return EMPTY_CARTESIAN;
  const yRefs = viz.y.filter((r) => hasField(data, r));
  if (yRefs.length === 0) return EMPTY_CARTESIAN;
  const xi = fieldIndex(data, x.field);
  const kind = valueKind(fieldValues(data, x.field));
  const xGroups = [...groupRows(data, xi, x.bin).values()];

  const color = hasField(data, viz.color) ? viz.color : null;
  const colorOf: string[] = [];
  let colorKeys: string[] = [""];
  const colorLabels = new Map<string, string>();
  if (color) {
    const groups = groupRows(data, fieldIndex(data, color.field), color.bin);
    for (const g of groups.values()) {
      colorLabels.set(g.key, catLabel(g.key, g.raw, color));
      for (const r of g.rows) colorOf[r] = g.key;
    }
    colorKeys = orderKeys([...groups.keys()], valueKind(fieldValues(data, color.field)), color.sort);
  }

  type Spec = { name: string; ref: FieldRef; color: string | null };
  const specs: Spec[] = [];
  const used = new Map<string, number>();
  const unique = (name: string) => {
    const n = (used.get(name) ?? 0) + 1;
    used.set(name, n);
    return n === 1 ? name : `${name} (${n})`;
  };
  if (color) {
    for (const ck of colorKeys) {
      for (const ref of yRefs) {
        const cl = colorLabels.get(ck) ?? ck;
        specs.push({ name: unique(yRefs.length === 1 ? cl : `${cl} - ${refLabel(ref)}`), ref, color: ck });
      }
    }
  } else {
    for (const ref of yRefs) specs.push({ name: unique(refLabel(ref)), ref, color: null });
  }

  const yIdx = specs.map((s) => fieldIndex(data, s.ref.field));
  const matrix: (number | null)[][] = specs.map(() => []);
  xGroups.forEach((g) => {
    const byColor = new Map<string, number[]>();
    if (color) {
      for (const r of g.rows) {
        const ck = colorOf[r];
        const list = byColor.get(ck);
        if (list) list.push(r);
        else byColor.set(ck, [r]);
      }
    }
    specs.forEach((s, si) => {
      const rows = s.color === null ? g.rows : (byColor.get(s.color) ?? []);
      matrix[si].push(rows.length === 0 ? null : applyAgg(rows.map((r) => data.rows[r][yIdx[si]]), s.ref.agg));
    });
  });

  let order = xGroups.map((_, i) => i);
  const sortRef = yRefs.find((r) => r.sort !== "none");
  if (sortRef) {
    const total = (ci: number) => specs.reduce((sum, s, si) => (s.ref === sortRef ? sum + (matrix[si][ci] ?? 0) : sum), 0);
    const dir = sortRef.sort === "desc" ? -1 : 1;
    order.sort((a, b) => dir * (total(a) - total(b)));
  } else {
    const keyToIdx = new Map(xGroups.map((g, i) => [g.key, i]));
    order = orderKeys(xGroups.map((g) => g.key), kind, x.sort).map((k) => keyToIdx.get(k)!);
  }

  return {
    kind,
    cats: order.map((i) => ({ key: xGroups[i].key, label: catLabel(xGroups[i].key, xGroups[i].raw, x) })),
    series: specs.map((s, si) => ({ name: s.name, field: s.ref.field, ref: s.ref, values: order.map((i) => matrix[si][i]) })),
    extras: order.map((i) => tooltipExtras(data, viz.tooltip, xGroups[i].rows)),
  };
}

export type HistBin = { lo: number; hi: number; count: number };

/** Equal width bins over a numeric field. */
export function buildHistogram(data: DataResult, viz: Viz): HistBin[] {
  if (!hasField(data, viz.x)) return [];
  const nums: number[] = [];
  for (const v of fieldValues(data, viz.x.field)) {
    const n = toNumber(v);
    if (n !== null) nums.push(n);
  }
  if (nums.length === 0) return [];
  let lo = nums[0];
  let hi = nums[0];
  for (const n of nums) {
    if (n < lo) lo = n;
    if (n > hi) hi = n;
  }
  const count = hi === lo ? 1 : Math.max(1, Math.min(200, Math.round(viz.bins) || 10));
  const width = hi === lo ? 1 : (hi - lo) / count;
  const bins: HistBin[] = Array.from({ length: count }, (_, i) => ({ lo: lo + i * width, hi: lo + (i + 1) * width, count: 0 }));
  for (const n of nums) bins[Math.min(count - 1, Math.floor((n - lo) / width))].count++;
  return bins;
}

type ScatterPoint = { x: number; y: number; z: number | null; extras: Extra[] };
type ScatterGroup = { name: string | null; points: ScatterPoint[] };
export type ScatterResult = { groups: ScatterGroup[]; temporalX: boolean };

const MAX_POINTS = 5000;

function pointNumber(v: unknown, temporal: boolean): number | null {
  if (!temporal) return toNumber(v);
  const p = parseIso(v);
  return p ? Date.UTC(p.y, p.mo - 1, p.d, p.h, p.mi, p.s) : null;
}

/** Raw (unaggregated) points, split into one group per color value. */
export function buildScatter(data: DataResult, viz: Viz): ScatterResult {
  const out: ScatterResult = { groups: [], temporalX: false };
  const y = viz.y[0];
  if (!hasField(data, viz.x) || !hasField(data, y ?? null)) return out;
  const xi = fieldIndex(data, viz.x.field);
  const yi = fieldIndex(data, y.field);
  const color = hasField(data, viz.color) ? viz.color : null;
  const size = hasField(data, viz.size) ? viz.size : null;
  const ci = color ? fieldIndex(data, color.field) : -1;
  const si = size ? fieldIndex(data, size.field) : -1;
  const temporalX = valueKind(fieldValues(data, viz.x.field)) === "time";
  out.temporalX = temporalX;
  const groups = new Map<string, { raw: unknown; points: ScatterPoint[] }>();
  let count = 0;
  for (let r = 0; r < data.rows.length && count < MAX_POINTS; r++) {
    const row = data.rows[r];
    const px = pointNumber(row[xi], temporalX);
    const py = toNumber(row[yi]);
    if (px === null || py === null) continue;
    const extras: Extra[] = [];
    if (color) extras.push({ label: refLabel(color), value: formatValue(row[ci], color.format) });
    if (size) extras.push({ label: refLabel(size), value: formatValue(row[si], size.format) });
    extras.push(...tooltipExtras(data, viz.tooltip, [r]));
    const key = color ? binKey(row[ci], color.bin) : "";
    let g = groups.get(key);
    if (!g) {
      g = { raw: row[ci], points: [] };
      groups.set(key, g);
    }
    g.points.push({ x: px, y: py, z: si >= 0 ? toNumber(row[si]) : null, extras });
    count++;
  }
  const keys = color ? orderKeys([...groups.keys()], valueKind(fieldValues(data, color.field)), color.sort) : [...groups.keys()];
  out.groups = keys.map((k) => ({ name: color ? catLabel(k, groups.get(k)!.raw, color) : null, points: groups.get(k)!.points }));
  return out;
}

type HeatCell = { value: number | null; rows: number[] };
export type Heatmap = { xs: Cat[]; ys: Cat[]; cells: (HeatCell | null)[][]; min: number; max: number };

/** x categories by y categories, each cell aggregating the color field. */
export function buildHeatmap(data: DataResult, viz: Viz): Heatmap {
  const empty: Heatmap = { xs: [], ys: [], cells: [], min: 0, max: 0 };
  const y = viz.y[0];
  if (!hasField(data, viz.x) || !hasField(data, y ?? null)) return empty;
  const color = hasField(data, viz.color) ? viz.color : null;
  const xi = fieldIndex(data, viz.x.field);
  const yi = fieldIndex(data, y.field);
  const ci = color ? fieldIndex(data, color.field) : -1;
  const xg = orderedGroups(groupRows(data, xi, viz.x.bin), valueKind(fieldValues(data, viz.x.field)), viz.x.sort);
  const yg = orderedGroups(groupRows(data, yi, y.bin), valueKind(fieldValues(data, y.field)), y.sort);
  const yPos = new Map(yg.map((g, i) => [g.key, i]));
  const cells: (HeatCell | null)[][] = yg.map(() => xg.map(() => null));
  xg.forEach((g, xPos) => {
    for (const r of g.rows) {
      const cell = (cells[yPos.get(binKey(data.rows[r][yi], y.bin))!][xPos] ??= { value: null, rows: [] });
      cell.rows.push(r);
    }
  });
  let min = Infinity;
  let max = -Infinity;
  for (const row of cells) {
    for (const cell of row) {
      if (!cell || !color) continue;
      cell.value = applyAgg(cell.rows.map((r) => data.rows[r][ci]), color.agg);
      if (cell.value !== null) {
        min = Math.min(min, cell.value);
        max = Math.max(max, cell.value);
      }
    }
  }
  if (min > max) {
    min = 0;
    max = 0;
  }
  return {
    xs: xg.map((g) => ({ key: g.key, label: catLabel(g.key, g.raw, viz.x!) })),
    ys: yg.map((g) => ({ key: g.key, label: catLabel(g.key, g.raw, y) })),
    cells,
    min,
    max,
  };
}

export type PivotResult = {
  rowHeads: string[][];
  colHeads: string[][];
  /** [row][col][value] */
  cells: unknown[][][];
  rowTotals: unknown[][];
  colTotals: unknown[][];
  grand: unknown[];
};

type PivotAxis = { keys: string[]; raws: unknown[]; rows: number[] };

function pivotAxes(data: DataResult, refs: FieldRef[]): { axes: PivotAxis[]; rowAxis: number[] } {
  const idx = refs.map((r) => fieldIndex(data, r.field));
  const byKey = new Map<string, number>();
  const axes: PivotAxis[] = [];
  const rowAxis: number[] = [];
  for (let r = 0; r < data.rows.length; r++) {
    const keys = refs.map((ref, i) => binKey(data.rows[r][idx[i]], ref.bin));
    const joined = keys.join(SEP);
    let a = byKey.get(joined);
    if (a === undefined) {
      a = axes.length;
      byKey.set(joined, a);
      axes.push({ keys, raws: idx.map((i) => (i < 0 ? null : data.rows[r][i])), rows: [] });
    }
    axes[a].rows.push(r);
    rowAxis.push(a);
  }
  const ranks = refs.map((ref, level) => {
    const keys = [...new Set(axes.map((a) => a.keys[level]))];
    const kind = valueKind(fieldValues(data, ref.field));
    return new Map(orderKeys(keys, kind, ref.sort === "none" ? "asc" : ref.sort).map((k, i) => [k, i]));
  });
  const order = axes.map((_, i) => i).sort((a, b) => {
    for (let level = 0; level < refs.length; level++) {
      const d = ranks[level].get(axes[a].keys[level])! - ranks[level].get(axes[b].keys[level])!;
      if (d !== 0) return d;
    }
    return 0;
  });
  const remap = new Map(order.map((from, to) => [from, to]));
  return { axes: order.map((i) => axes[i]), rowAxis: rowAxis.map((a) => remap.get(a)!) };
}

/** Pivots rows by pivot_rows and pivot_cols, aggregating every pivot_values field (totals aggregate the underlying rows). */
export function buildPivot(data: DataResult, viz: Viz): PivotResult {
  const rowRefs = viz.pivot_rows.filter((r) => hasField(data, r));
  const colRefs = viz.pivot_cols.filter((r) => hasField(data, r));
  const valRefs = viz.pivot_values.filter((r) => hasField(data, r));
  const rowSide = pivotAxes(data, rowRefs);
  const colSide = pivotAxes(data, colRefs);
  const vIdx = valRefs.map((r) => fieldIndex(data, r.field));
  const aggRows = (rows: number[]) => valRefs.map((ref, v) => (rows.length === 0 ? null : aggRaw(rows.map((r) => data.rows[r][vIdx[v]]), ref.agg)));

  const cellRows = rowSide.axes.map(() => colSide.axes.map((): number[] => []));
  for (let r = 0; r < data.rows.length; r++) cellRows[rowSide.rowAxis[r]][colSide.rowAxis[r]].push(r);

  const head = (axis: PivotAxis, refs: FieldRef[]) => axis.keys.map((k, i) => catLabel(k, axis.raws[i], refs[i]));
  return {
    rowHeads: rowSide.axes.map((a) => head(a, rowRefs)),
    colHeads: colSide.axes.map((a) => head(a, colRefs)),
    cells: cellRows.map((cols) => cols.map(aggRows)),
    rowTotals: rowSide.axes.map((a) => aggRows(a.rows)),
    colTotals: colSide.axes.map((a) => aggRows(a.rows)),
    grand: aggRows(data.rows.map((_, i) => i)),
  };
}

export type Facet = { key: string; label: string; data: DataResult };

/** Splits a dataset into small multiples by a facet field. */
export function splitFacets(data: DataResult, facet: FieldRef): Facet[] {
  const i = fieldIndex(data, facet.field);
  if (i < 0) return [];
  const groups = groupRows(data, i, facet.bin);
  return orderedGroups(groups, valueKind(fieldValues(data, facet.field)), facet.sort).map((g) => ({
    key: g.key,
    label: catLabel(g.key, g.raw, facet),
    data: { ...data, rows: g.rows.map((r) => data.rows[r]) },
  }));
}
