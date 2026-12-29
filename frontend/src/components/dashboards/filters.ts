// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { binKey, catLabel } from "./charts/aggregate";
import type { CrossFilters, DataResult, DataStates, Dataset, DatasetParam, Definition, FilterConfig, FilterValue, FilterValues, Widget } from "./types";

export type ParamValue = string | number | boolean | null | string[];

export function pageFilters(def: Definition, pageId: string): Widget[] {
  const page = def.pages.find((p) => p.id === pageId) ?? def.pages[0];
  return [...def.global_filters, ...(page?.widgets.filter((w) => w.type === "filter" && w.filter) ?? [])];
}

export function allFilters(def: Definition): Widget[] {
  return [...def.global_filters, ...def.pages.flatMap((p) => p.widgets.filter((w) => w.type === "filter" && w.filter))];
}

/** Parses a stored default into the runtime value of a filter. */
function defaultValue(f: FilterConfig): FilterValue {
  if (f.kind === "multiple" || f.kind === "date_range" || f.kind === "range") {
    if (!f.default) return f.kind === "multiple" ? [] : ["", ""];
    try {
      const v = JSON.parse(f.default);
      return Array.isArray(v) ? v.map(String) : [];
    } catch {
      return f.kind === "multiple" ? [] : ["", ""];
    }
  }
  return f.default;
}

export function valueOf(w: Widget, values: FilterValues): FilterValue {
  return w.id in values ? values[w.id] : defaultValue(w.filter!);
}

function isEmptyValue(v: FilterValue): boolean {
  if (v === null || v === "") return true;
  if (Array.isArray(v)) return v.every((x) => x === "");
  return false;
}

function cell(row: unknown[], columns: string[], field: string): unknown {
  const i = columns.indexOf(field);
  return i < 0 ? undefined : row[i];
}

function matches(f: FilterConfig, v: FilterValue, raw: unknown): boolean {
  if (isEmptyValue(v)) return true;
  const s = raw === null || raw === undefined ? "" : String(raw);
  switch (f.kind) {
    case "single": return s === v;
    case "multiple": return (v as string[]).includes(s);
    case "text": return s.toLowerCase().includes(String(v).toLowerCase());
    case "date": return s.slice(0, 10) === String(v).slice(0, 10);
    case "date_range": {
      const [lo, hi] = v as string[];
      const d = s.slice(0, 10);
      return (!lo || d >= lo) && (!hi || d <= hi);
    }
    case "range": {
      const [lo, hi] = v as string[];
      const n = Number(raw);
      if (!Number.isFinite(n)) return false;
      return (lo === "" || n >= Number(lo)) && (hi === "" || n <= Number(hi));
    }
  }
}

/** Rows of a dataset that pass every field-bound filter (optionally leaving one filter out, for cascading options). */
export function filterRows(data: DataResult, datasetId: string, filters: Widget[], values: FilterValues, skipId?: string): DataResult {
  const active = filters.flatMap((w) => {
    if (w.id === skipId || !w.filter) return [];
    const v = valueOf(w, values);
    if (isEmptyValue(v)) return [];
    return w.filter.bindings.flatMap((b) => (b.kind === "field" && b.dataset_id === datasetId ? [{ f: w.filter!, v, field: b.field }] : []));
  });
  if (active.length === 0) return data;
  const rows = data.rows.filter((r) => active.every((a) => matches(a.f, a.v, cell(r, data.columns, a.field))));
  return { ...data, rows };
}

/** Rows of a dataset left by the chart selections made in widgets other than `widgetId`. */
export function applyCross(data: DataResult, datasetId: string, cross: CrossFilters, widgetId: string): DataResult {
  const active = Object.entries(cross).filter(([id, c]) => id !== widgetId && c.dataset_id === datasetId && data.columns.includes(c.ref.field));
  if (active.length === 0) return data;
  const rows = data.rows.filter((r) => active.every(([, c]) => {
    const raw = cell(r, data.columns, c.ref.field);
    return catLabel(binKey(raw, c.ref.bin), raw, c.ref) === c.label;
  }));
  return { ...data, rows };
}

/** Distinct values a field-bound filter offers, narrowed by the other filters when it cascades. */
export function filterOptions(w: Widget, states: DataStates, filters: Widget[], values: FilterValues): string[] {
  const f = w.filter;
  if (!f) return [];
  const out = new Set<string>();
  for (const b of f.bindings) {
    if (b.kind !== "field") continue;
    const s = states[b.dataset_id];
    if (!s || s.status !== "ok") continue;
    const data = f.cascade ? filterRows(s.data, b.dataset_id, filters, values, w.id) : s.data;
    const i = data.columns.indexOf(b.field);
    if (i < 0) continue;
    for (const r of data.rows) if (r[i] !== null && r[i] !== undefined && r[i] !== "") out.add(String(r[i]));
  }
  return [...out].sort((a, b) => (Number.isFinite(Number(a)) && Number.isFinite(Number(b)) ? Number(a) - Number(b) : a.localeCompare(b)));
}

function coerce(p: DatasetParam, raw: string): string | number | boolean | null {
  if (p.type === "number") return raw.trim() === "" ? null : Number(raw);
  if (p.type === "boolean") return raw === "true";
  return raw;
}

function defaultParam(p: DatasetParam): ParamValue {
  if (p.multiple) {
    try {
      const v = JSON.parse(p.default || "[]");
      return Array.isArray(v) ? v.map(String) : [String(v)];
    } catch {
      return p.default ? p.default.split(",").map((s) => s.trim()) : [];
    }
  }
  return coerce(p, p.default);
}

/** Final parameter values for one dataset: parameter defaults overridden by non-empty parameter-bound filters. */
export function datasetParams(ds: Dataset, filters: Widget[], values: FilterValues): Record<string, ParamValue> {
  const out: Record<string, ParamValue> = {};
  for (const p of ds.params) out[p.name] = defaultParam(p);
  for (const w of filters) {
    const f = w.filter;
    if (!f) continue;
    const v = valueOf(w, values);
    if (v === null || isEmptyValue(v)) continue;
    for (const b of f.bindings) {
      if (b.kind !== "param" || b.dataset_id !== ds.id) continue;
      const p = ds.params.find((q) => q.name === b.param);
      if (!p) continue;
      if (Array.isArray(v)) out[p.name] = p.multiple ? v : v[0] ?? null;
      else out[p.name] = p.multiple ? [v] : coerce(p, v);
    }
  }
  return out;
}

/** Serializes the current selection for subscriptions and links. */
export function serializeValues(filters: Widget[], values: FilterValues): FilterValues {
  return Object.fromEntries(filters.map((w) => [w.id, valueOf(w, values)]));
}
