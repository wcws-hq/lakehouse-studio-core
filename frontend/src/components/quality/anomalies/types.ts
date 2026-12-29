// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type Severity = "low" | "medium" | "high" | "critical";
type AnomalyStatus = "open" | "acknowledged" | "muted" | "resolved";
export type Unit = "count" | "fraction" | "seconds" | "bytes" | "value";

type MetricInfo = { label: string; unit: Unit; kind: string; column: string | null };
export type CatalogMetric = MetricInfo & { key: string; group: string; available: boolean; reason: string | null; default: boolean };
export type MetricCatalog = {
  table: string; delta: boolean; metrics: CatalogMetric[]; freshness_columns: string[]; suggested_freshness_column: string | null;
  columns: { name: string; type: string }[]; max_columns: number; min_history_floor: number;
};

export type Mute = { monitor_id: number; metric: string; until_ms: number | null; note: string; muted_by: string; created_at: number };

export type Monitor = {
  id: number; table: string; fqn: string; engine: string | null; owner: string; enabled: boolean; metrics: string[]; freshness_column: string | null;
  interval_minutes: number; detector: "ecod" | "iforest"; sensitivity: "low" | "medium" | "high"; min_history: number; cooldown_hours: number;
  next_run_at: number | null; last_run_at: number | null; last_status: "ok" | "partial" | "error" | null; last_error: string | null;
  metric_labels: Record<string, MetricInfo>; open: Partial<Record<Severity, number>>; mutes: Mute[]; can_manage: boolean; scheduled: boolean;
};

export type Anomaly = MetricInfo & {
  id: number; monitor_id: number; metric: string; fqn: string; first_ts: number; last_ts: number; status: AnomalyStatus; severity: Severity;
  score: number | null; z: number | null; observed: number | null; expected: number | null; lower: number | null; upper: number | null;
  points: number; notified_at: number | null; resolved_at: number | null; resolved_reason: string | null; acknowledged_by: string | null;
  acknowledged_at: number | null; note: string | null; values_hidden: boolean;
};

export type SeriesPoint = { ts: number; value: number | null; score: number | null; z: number | null; expected: number | null; lower: number | null; upper: number | null; flagged: number };
export type Series = MetricInfo & {
  monitor_id: number; table: string; metric: string; values_hidden: boolean; min_history: number; points: SeriesPoint[]; anomalies: Anomaly[];
};

export type CollectResult = { ts: number; collected: number; skipped: Record<string, string>; sources: Record<string, string>; flagged: string[]; new_anomalies: number; notified: number };

export const SEVERITY_ORDER: Severity[] = ["critical", "high", "medium", "low"];
export const SEVERITY_TONE: Record<Severity, "err" | "warn" | "info" | "neutral"> = { critical: "err", high: "err", medium: "warn", low: "info" };

const BYTE_UNITS = ["B", "KB", "MB", "GB", "TB"];

export function formatValue(v: number | null | undefined, unit: Unit): string {
  if (v === null || v === undefined) return "-";
  if (unit === "fraction") return `${(v * 100).toFixed(2)}%`;
  if (unit === "seconds") {
    if (v < 90) return `${v.toFixed(1)} s`;
    if (v < 5400) return `${(v / 60).toFixed(1)} min`;
    if (v < 129600) return `${(v / 3600).toFixed(1)} h`;
    return `${(v / 86400).toFixed(1)} d`;
  }
  if (unit === "bytes") {
    let n = Math.abs(v), i = 0;
    while (n >= 1024 && i < BYTE_UNITS.length - 1) { n /= 1024; i++; }
    return `${(v < 0 ? -n : n).toFixed(i === 0 ? 0 : 1)} ${BYTE_UNITS[i]}`;
  }
  return Math.abs(v) >= 1000 || Number.isInteger(v) ? v.toLocaleString(undefined, { maximumFractionDigits: 0 }) : v.toLocaleString(undefined, { maximumFractionDigits: 3 });
}

export function schedule(m: Pick<Monitor, "enabled" | "interval_minutes">): string {
  if (!m.enabled) return "Paused";
  const n = m.interval_minutes;
  if (n % 1440 === 0) return `Every ${n / 1440 === 1 ? "day" : `${n / 1440} days`}`;
  if (n % 60 === 0) return `Every ${n / 60 === 1 ? "hour" : `${n / 60} hours`}`;
  return `Every ${n} min`;
}
