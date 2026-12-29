// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ColumnKind } from "./kinds";

const MAX_DISPLAY = 400;
const NUMBER_FORMAT = new Intl.NumberFormat("en-US", { maximumFractionDigits: 20 });
const DECIMAL_STRING = /^(-?)(\d+)(\.\d+)?$/;
const TIMESTAMP = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}(?::?\d{2})?)?$/;

/** Text of a value as copied, exported, searched and filtered: no grouping or padding, null is empty. */
export function plainText(v: unknown): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

/** Numeric value of a cell: JS numbers as is, decimal strings parsed, everything else NaN. */
export function numberOf(v: unknown): number {
  if (typeof v === "number") return v;
  if (typeof v === "string" && v.trim() !== "") return Number(v);
  return Number.NaN;
}

function groupInteger(digits: string): string {
  let out = "";
  for (let i = digits.length; i > 0; i -= 3) out = digits.slice(Math.max(0, i - 3), i) + (out ? "," + out : "");
  return out;
}

function displayNumber(v: unknown): string {
  if (typeof v === "number") {
    if (!Number.isFinite(v)) return String(v);
    return NUMBER_FORMAT.format(Number.isInteger(v) ? v : Number(v.toPrecision(12)));
  }
  if (typeof v === "string") {
    const m = DECIMAL_STRING.exec(v);
    // DECIMAL and BIGINT arrive as strings to stay exact: group the digits without parsing them
    if (m) return `${m[1]}${groupInteger(m[2])}${m[3] ?? ""}`;
  }
  return String(v);
}

function displayDate(v: unknown): string {
  if (typeof v === "number") {
    const d = new Date(v);
    return Number.isNaN(d.getTime()) ? String(v) : d.toISOString().replace("T", " ").replace(/\.000Z$/, "Z");
  }
  const s = String(v);
  const m = TIMESTAMP.exec(s);
  if (!m) return s;
  const frac = m[3] ? m[3].replace(/0+$/, "") : "";
  return `${m[1]} ${m[2]}${frac ? "." + frac : ""}${m[4] ?? ""}`;
}

function displayBinary(v: unknown): string {
  const s = String(v);
  if (s.startsWith("0x") && s.length > 34) return `${s.slice(0, 34)}... (${Math.floor((s.length - 2) / 2).toLocaleString()} bytes)`;
  return s;
}

/** Text shown in a cell for a non-null value of the given kind. Long strings are cut, the full value lives in the viewer. */
export function displayText(v: unknown, kind: ColumnKind): string {
  let s: string;
  switch (kind) {
    case "number": s = displayNumber(v); break;
    case "date": s = displayDate(v); break;
    case "binary": s = displayBinary(v); break;
    case "boolean": s = String(v); break;
    default: s = typeof v === "object" ? JSON.stringify(v) : String(v);
  }
  return s.length > MAX_DISPLAY ? s.slice(0, MAX_DISPLAY) + "..." : s;
}

/** Whether the viewer has more to show than the cell: nested values and text that does not fit in a cell. */
export function isExpandable(v: unknown, kind: ColumnKind): boolean {
  if (v === null || v === undefined) return false;
  if (kind === "nested" || typeof v === "object") return true;
  return typeof v === "string" && v.length > 40;
}

/** Full text for the viewer: nested values and JSON strings are indented. */
export function prettyText(v: unknown): string {
  if (typeof v === "object" && v !== null) return JSON.stringify(v, null, 2);
  if (typeof v === "string" && /^\s*[[{]/.test(v)) {
    try {
      return JSON.stringify(JSON.parse(v), null, 2);
    } catch {
      return v;
    }
  }
  return plainText(v);
}

/** "1,234 rows" or "12 of 1,234 rows" once filters narrow the data. */
export function rowCountLabel({ shown, total }: { shown: number; total: number }): string {
  const noun = total === 1 ? "row" : "rows";
  return shown === total ? `${total.toLocaleString()} ${noun}` : `${shown.toLocaleString()} of ${total.toLocaleString()} ${noun}`;
}
