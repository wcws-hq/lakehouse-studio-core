// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { WarehouseDetail, Warehouse } from "../types";

export type Wh = Warehouse & { tags: Record<string, string> };
export type WhDetail = WarehouseDetail & { tags: Record<string, string> };

type MonitorPoint = { t: number; peak_running: number; completed_per_min: number; clusters: number };
export type Monitoring = {
  start: number; end: number; bucket_seconds: number; points: MonitorPoint[]; totals: { queries: number; failed: number };
};

export const RANGES: { minutes: number; label: string }[] = [
  { minutes: 60, label: "Last hour" },
  { minutes: 480, label: "Last 8 hours" },
  { minutes: 1440, label: "Last 24 hours" },
  { minutes: 4320, label: "Last 3 days" },
  { minutes: 10080, label: "Last 7 days" },
];

export function fmtDuration(ms: number | null | undefined): string {
  if (ms == null) return "-";
  if (ms < 1000) return `${ms} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(2).replace(/\.?0+$/, "")} s`;
  return `${Math.floor(ms / 60_000)} min ${Math.round((ms % 60_000) / 1000)} s`;
}

export function fmtStamp(iso: string | null | undefined): string {
  if (!iso) return "-";
  return new Date(iso).toLocaleString(undefined, { year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function fmtAgo(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 5) return "just now";
  if (s < 60) return `${s} seconds ago`;
  const m = Math.floor(s / 60);
  return m === 1 ? "1 minute ago" : `${m} minutes ago`;
}
