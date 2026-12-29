// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { compactNumber } from "@/components/charts";
import type { ValueFormat } from "../types";

export const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export type IsoParts = { y: number; mo: number; d: number; h: number; mi: number; s: number; hasTime: boolean };

const ISO_RE = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?$/;

/** Parses an ISO date or datetime string into its components without any timezone conversion. */
export function parseIso(v: unknown): IsoParts | null {
  if (typeof v !== "string") return null;
  const m = ISO_RE.exec(v.trim());
  if (!m) return null;
  const parts: IsoParts = {
    y: Number(m[1]),
    mo: Number(m[2]),
    d: Number(m[3]),
    h: m[4] ? Number(m[4]) : 0,
    mi: m[5] ? Number(m[5]) : 0,
    s: m[6] ? Number(m[6]) : 0,
    hasTime: m[4] !== undefined,
  };
  if (parts.mo < 1 || parts.mo > 12 || parts.d < 1 || parts.d > 31) return null;
  return parts;
}

const pad = (n: number) => String(n).padStart(2, "0");

export function formatDateParts(p: IsoParts, withTime: boolean): string {
  const date = `${MONTHS[p.mo - 1]} ${p.d}, ${p.y}`;
  return withTime ? `${date} ${pad(p.h)}:${pad(p.mi)}` : date;
}

/** Decimals typed into the settings panel can be negative or huge, which `Intl.NumberFormat` rejects; keep them in its range. */
const MAX_DECIMALS = 20;

function numberString(n: number, decimals: number | null, thousands: boolean, minDecimals = 0): string {
  const fixed = decimals !== null && Number.isFinite(decimals) ? Math.min(MAX_DECIMALS, Math.max(0, Math.trunc(decimals))) : null;
  return new Intl.NumberFormat("en-US", {
    useGrouping: thousands,
    minimumFractionDigits: fixed ?? minDecimals,
    maximumFractionDigits: fixed ?? Math.max(2, minDecimals),
  }).format(n);
}

function numeric(v: unknown): number | null {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v === "string" && v.trim() !== "") {
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

function epochToParts(n: number): IsoParts | null {
  const ms = Math.abs(n) < 1e11 ? n * 1000 : n;
  const d = new Date(ms);
  if (Number.isNaN(d.getTime())) return null;
  return { y: d.getUTCFullYear(), mo: d.getUTCMonth() + 1, d: d.getUTCDate(), h: d.getUTCHours(), mi: d.getUTCMinutes(), s: d.getUTCSeconds(), hasTime: true };
}

function dateString(v: unknown, withTime: boolean): string {
  const iso = parseIso(v);
  if (iso) return formatDateParts(iso, withTime && iso.hasTime);
  const n = typeof v === "number" ? v : null;
  const parts = n === null ? null : epochToParts(n);
  return parts ? formatDateParts(parts, withTime) : String(v);
}

/** Formats a cell value per a ValueFormat. Null and undefined render as an empty string. */
export function formatValue(v: unknown, fmt: ValueFormat): string {
  if (v === null || v === undefined) return "";
  let body: string;
  const n = numeric(v);
  switch (fmt.type) {
    case "number":
      body = n === null ? String(v) : numberString(n, fmt.decimals, fmt.thousands);
      break;
    case "percent":
      body = n === null ? String(v) : `${numberString(n * 100, fmt.decimals, fmt.thousands)}%`;
      break;
    case "currency":
      body = n === null ? String(v) : `${n < 0 ? "-" : ""}$${numberString(Math.abs(n), fmt.decimals, fmt.thousands, 2)}`;
      break;
    case "date":
      body = dateString(v, false);
      break;
    case "datetime":
      body = dateString(v, true);
      break;
    case "text":
      body = String(v);
      break;
    default:
      if (typeof v === "number") {
        if (!Number.isFinite(v)) body = String(v);
        else if (fmt.decimals === null && Math.abs(v) >= 1e6) body = compactNumber(v);
        else body = numberString(v, fmt.decimals, fmt.thousands);
      } else if (typeof v === "boolean") body = v ? "true" : "false";
      else if (typeof v === "object") body = JSON.stringify(v);
      else body = String(v);
  }
  return `${fmt.prefix}${body}${fmt.suffix}`;
}
