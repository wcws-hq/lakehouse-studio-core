// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type Unit = "count" | "seconds" | "rows" | "tokens" | "usd" | "bytes";
export type Scope = "workspace" | "user";

export type KindInfo = { id: string; label: string; description: string; unit: Unit; period: "day" | "now" | "total"; scopes: Scope[] };
export type Limits = Record<string, number | null>;
export type Override = { principal_id: string; username: string; limits: Limits; updated_at: string | null; updated_by: string | null };

export type QuotaConfig = {
  kinds: KindInfo[]; workspace: Limits; user_default: Limits; overrides: Override[]; day: string; resets_at: string;
};

export type MyKind = {
  kind: string; label: string; unit: Unit; period: KindInfo["period"]; description: string;
  user: { limit: number | null; used: number | null; source: "override" | "default" | "none" };
  workspace: { limit: number | null; used: number | null };
};
export type MyUsage = { username: string; day: string; resets_at: string; kinds: MyKind[] };

export type SeriesDay = {
  day: string; sql_seconds: number; queries: number; export_rows: number; ai_tokens: number; refused: number; ai_spend: number; serverless_spend: number;
  storage_bytes: number | null;
};
export type TopUser = { principal_id: string; username: string; amount: number };
export type Summary = {
  day: string; resets_at: string; workspace: Record<string, { used: number; limit: number | null; utilisation: number | null }>; refused_today: number;
  storage: { bytes: number | null; duckdb_bytes: number | null; measured_at: string | null };
};
export type UsageData = {
  days: number; series: SeriesDay[]; top_users: Record<string, TopUser[]>;
  storage: { bytes: number | null; duckdb_bytes: number | null; measured_at: string | null }; summary: Summary;
};

/** The units a limit can be typed in: `factor` is how many base units one of them is. */
export const UNIT_OPTIONS: Record<Unit, { label: string; factor: number }[]> = {
  count: [{ label: "at a time", factor: 1 }],
  seconds: [{ label: "minutes", factor: 60 }, { label: "hours", factor: 3600 }, { label: "seconds", factor: 1 }],
  rows: [{ label: "rows", factor: 1 }, { label: "thousand rows", factor: 1e3 }, { label: "million rows", factor: 1e6 }],
  tokens: [{ label: "tokens", factor: 1 }, { label: "thousand tokens", factor: 1e3 }, { label: "million tokens", factor: 1e6 }],
  usd: [{ label: "USD", factor: 1 }],
  bytes: [{ label: "MB", factor: 1024 ** 2 }, { label: "GB", factor: 1024 ** 3 }, { label: "TB", factor: 1024 ** 4 }],
};

/** Index of the largest unit that shows `value` as a whole number (the first unit when none does). */
export function bestUnit(unit: Unit, value: number | null): number {
  const options = UNIT_OPTIONS[unit];
  let best = -1;
  if (value) options.forEach((o, i) => { if (value % o.factor === 0 && (best < 0 || o.factor > options[best].factor)) best = i; });
  return Math.max(best, 0);
}

export function fmtAmount(unit: Unit, n: number | null | undefined): string {
  if (n === null || n === undefined) return "-";
  if (unit === "usd") return `$${n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  if (unit === "seconds") {
    const s = Math.round(n);
    if (s >= 3600) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
    if (s >= 60) return `${Math.floor(s / 60)} min ${s % 60} s`;
    return `${s} s`;
  }
  if (unit === "bytes") {
    const names = ["bytes", "KB", "MB", "GB", "TB"];
    let v = n;
    let i = 0;
    while (v >= 1024 && i < names.length - 1) { v /= 1024; i++; }
    return `${i === 0 ? Math.round(v) : v.toFixed(v >= 100 ? 0 : 1)} ${names[i]}`;
  }
  return Math.round(n).toLocaleString();
}

/** A limit as a short phrase for tables: "2 queries at a time", "10 GB", "$5.00". */
export function fmtLimit(unit: Unit, n: number | null | undefined, empty = "No limit"): string {
  if (n === null || n === undefined) return empty;
  if (unit === "count") return `${n.toLocaleString()} ${n === 1 ? "query" : "queries"} at a time`;
  if (unit === "rows") return `${n.toLocaleString()} rows`;
  if (unit === "tokens") return `${n.toLocaleString()} tokens`;
  return fmtAmount(unit, n);
}

export function fmtReset(iso: string): string {
  const left = Math.max(0, new Date(iso).getTime() - Date.now());
  const minutes = Math.max(1, Math.round(left / 60000));
  const h = Math.floor(minutes / 60);
  return h > 0 ? `${h} h ${minutes % 60} min` : `${minutes} min`;
}
