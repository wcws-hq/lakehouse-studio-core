// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { displayText, numberOf, plainText } from "./format";
import type { ColumnKind } from "./kinds";

type FilterOp = "contains" | "notContains" | "startsWith" | "eq" | "ne" | "gt" | "gte" | "lt" | "lte" | "between" | "null" | "notNull" | "true" | "false";
export type ColumnFilterValue = { op: FilterOp; value: string; value2: string };
export type SortSpec = { col: number; desc: boolean };
/** Value of one cell by source row and source column index. */
export type CellAt = (row: number, col: number) => unknown;

type OpInfo = { op: FilterOp; label: string; inputs: 0 | 1 | 2 };

const TEXT_OPS: OpInfo[] = [
  { op: "contains", label: "contains", inputs: 1 }, { op: "notContains", label: "does not contain", inputs: 1 },
  { op: "eq", label: "equals", inputs: 1 }, { op: "ne", label: "does not equal", inputs: 1 }, { op: "startsWith", label: "starts with", inputs: 1 },
  { op: "null", label: "is null", inputs: 0 }, { op: "notNull", label: "is not null", inputs: 0 },
];
const NUMBER_OPS: OpInfo[] = [
  { op: "eq", label: "equals", inputs: 1 }, { op: "ne", label: "does not equal", inputs: 1 },
  { op: "gt", label: "greater than", inputs: 1 }, { op: "gte", label: "greater or equal", inputs: 1 },
  { op: "lt", label: "less than", inputs: 1 }, { op: "lte", label: "less or equal", inputs: 1 }, { op: "between", label: "between", inputs: 2 },
  { op: "null", label: "is null", inputs: 0 }, { op: "notNull", label: "is not null", inputs: 0 },
];
const DATE_OPS: OpInfo[] = [
  { op: "eq", label: "is on", inputs: 1 }, { op: "lt", label: "is before", inputs: 1 }, { op: "gt", label: "is after", inputs: 1 }, { op: "between", label: "is between", inputs: 2 },
  { op: "contains", label: "contains", inputs: 1 },
  { op: "null", label: "is null", inputs: 0 }, { op: "notNull", label: "is not null", inputs: 0 },
];
const BOOLEAN_OPS: OpInfo[] = [
  { op: "true", label: "is true", inputs: 0 }, { op: "false", label: "is false", inputs: 0 },
  { op: "null", label: "is null", inputs: 0 }, { op: "notNull", label: "is not null", inputs: 0 },
];

/** The comparisons offered for a kind of column. */
export function opsFor(kind: ColumnKind): OpInfo[] {
  switch (kind) {
    case "number": return NUMBER_OPS;
    case "date": return DATE_OPS;
    case "boolean": return BOOLEAN_OPS;
    default: return TEXT_OPS;
  }
}

export function defaultFilter(kind: ColumnKind): ColumnFilterValue {
  return { op: opsFor(kind)[0].op, value: "", value2: "" };
}

/** A filter with its operands filled in; incomplete filters stay visible in the editor but do not hide rows. */
function filterReady(f: ColumnFilterValue, kind: ColumnKind): boolean {
  const info = opsFor(kind).find((o) => o.op === f.op);
  if (!info) return false;
  if (info.inputs === 0) return true;
  if (kind === "number") return !Number.isNaN(numberOf(f.value)) && (info.inputs === 1 || !Number.isNaN(numberOf(f.value2)));
  return f.value !== "" && (info.inputs === 1 || f.value2 !== "");
}

/** Predicate on a raw cell value, or null when the filter is not ready. */
export function compileFilter(f: ColumnFilterValue, kind: ColumnKind): ((v: unknown) => boolean) | null {
  if (!filterReady(f, kind)) return null;
  switch (f.op) {
    case "null": return (v) => v === null || v === undefined;
    case "notNull": return (v) => v !== null && v !== undefined;
    case "true": return (v) => v === true || v === "true";
    case "false": return (v) => v === false || v === "false";
  }
  if (kind === "number") {
    const a = numberOf(f.value), b = numberOf(f.value2);
    return (v) => {
      const n = numberOf(v);
      if (Number.isNaN(n)) return f.op === "ne" && v !== null && v !== undefined;
      switch (f.op) {
        case "eq": return n === a;
        case "ne": return n !== a;
        case "gt": return n > a;
        case "gte": return n >= a;
        case "lt": return n < a;
        case "lte": return n <= a;
        default: return n >= Math.min(a, b) && n <= Math.max(a, b);
      }
    };
  }
  const needle = kind === "date" ? f.value : f.value.toLowerCase();
  const needle2 = f.value2;
  return (v) => {
    if (v === null || v === undefined) return false;
    const text = kind === "date" ? displayText(v, "date") : plainText(v).toLowerCase();
    switch (f.op) {
      case "contains": return text.includes(needle);
      case "notContains": return !text.includes(needle);
      case "startsWith": return text.startsWith(needle);
      case "eq": return kind === "date" ? text.startsWith(needle) : text === needle;
      case "ne": return text !== needle;
      case "gt": return text > needle;
      case "gte": return text >= needle;
      case "lt": return text < needle;
      case "lte": return text <= needle;
      default: return text >= needle && (text <= needle2 || text.startsWith(needle2));
    }
  };
}

export type FilterPlan = { col: number; test: (v: unknown) => boolean }[];

/** Source row numbers (ascending) that pass every column filter and the search text; null when nothing filters. */
export function filterRows(count: number, at: CellAt, plan: FilterPlan, search: string, searchCols: readonly number[]): Uint32Array | null {
  const needle = search.trim().toLowerCase();
  if (plan.length === 0 && !needle) return null;
  const keep = new Uint32Array(count);
  let n = 0;
  rows: for (let r = 0; r < count; r++) {
    for (const f of plan) if (!f.test(at(r, f.col))) continue rows;
    if (needle) {
      let hit = false;
      for (const c of searchCols) {
        const v = at(r, c);
        if (v !== null && v !== undefined && plainText(v).toLowerCase().includes(needle)) { hit = true; break; }
      }
      if (!hit) continue;
    }
    keep[n++] = r;
  }
  return keep.slice(0, n);
}

type Keys = { num: Float64Array } | { str: (string | null)[] };

function keysFor(spec: SortSpec, kind: ColumnKind, rows: Uint32Array, at: CellAt): Keys {
  if (kind === "number" || kind === "boolean") {
    const num = new Float64Array(rows.length);
    for (let i = 0; i < rows.length; i++) {
      const v = at(rows[i], spec.col);
      const n = kind === "boolean" ? (v === null || v === undefined ? Number.NaN : v === true || v === "true" ? 1 : 0) : numberOf(v);
      // flipping the sign for descending keeps nulls (+Infinity) last in both directions
      num[i] = Number.isNaN(n) ? Number.POSITIVE_INFINITY : spec.desc ? -n : n;
    }
    return { num };
  }
  const str: (string | null)[] = new Array(rows.length);
  for (let i = 0; i < rows.length; i++) {
    const v = at(rows[i], spec.col);
    // ISO date strings already sort as text, so only non-string dates (epoch numbers) need formatting
    str[i] = v === null || v === undefined ? null : kind === "date" ? (typeof v === "string" ? v : displayText(v, "date")) : plainText(v).toLowerCase();
  }
  return { str };
}

type Compare = (a: number, b: number) => number;

function strCompare(keys: (string | null)[], dir: number): Compare {
  return (a, b) => {
    const x = keys[a], y = keys[b];
    if (x === y) return a - b;
    if (x === null) return 1;
    if (y === null) return -1;
    return x < y ? -dir : dir;
  };
}

function comparator(keys: Keys[], dirs: number[]): Compare {
  // the common single column sorts get a closure of their own so the engine can keep it monomorphic
  if (keys.length === 1) {
    const only = keys[0];
    if ("num" in only) {
      const k = only.num;
      return (a, b) => {
        const x = k[a], y = k[b];
        return x !== y ? (x < y ? -1 : 1) : a - b;
      };
    }
    return strCompare(only.str, dirs[0]);
  }
  return (a, b) => {
    for (let i = 0; i < keys.length; i++) {
      const key = keys[i];
      if ("num" in key) {
        const x = key.num[a], y = key.num[b];
        if (x !== y) return x < y ? -1 : 1;
      } else {
        const x = key.str[a], y = key.str[b];
        if (x === y) continue;
        if (x === null) return 1;
        if (y === null) return -1;
        return x < y ? -dirs[i] : dirs[i];
      }
    }
    return a - b;
  };
}

/** Orders source row numbers by the sort specs, nulls last. Sorts an index array against pre-extracted keys, never the rows themselves. */
export function sortRows(rows: Uint32Array, at: CellAt, specs: readonly SortSpec[], kinds: readonly ColumnKind[]): Uint32Array {
  if (specs.length === 0 || rows.length < 2) return rows;
  const keys = specs.map((s) => keysFor(s, kinds[s.col], rows, at));
  // positions into `rows`, so the keys line up
  const order = new Uint32Array(rows.length);
  for (let i = 0; i < order.length; i++) order[i] = i;
  order.sort(comparator(keys, specs.map((s) => (s.desc ? -1 : 1))));
  const out = new Uint32Array(rows.length);
  for (let i = 0; i < out.length; i++) out[i] = rows[order[i]];
  return out;
}
