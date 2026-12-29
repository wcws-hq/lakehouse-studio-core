// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { enc, type TableRef } from "@/components/catalog/api";
import type { BadgeTone } from "@/components/shell";

/** The API path of the profile of one table; the routes of the profile hang off it (`/runs`, `/metrics`, `/drift`, `/trend`, `/run`). */
export function profileUrl(t: TableRef) {
  return `/api/profiling/${enc(t.catalog)}/${enc(t.schema)}/${enc(t.name)}`;
}

export type Mode = "snapshot" | "time_series";
export type RunStatus = "running" | "success" | "failed" | "refused";

/** A run as the server shows it: a person who may only browse the table, or a policy limits, gets the first group of fields only. */
export type Run = {
  id: number; status: RunStatus; trigger: "manual" | "schedule"; started_at: number; finished_at: number | null; mode: Mode; window_start: number | null; window_end: number | null;
  run_by?: string | null; timestamp_column?: string | null; granularity?: string | null; sample_rows?: number; row_count?: number | null; rows_profiled?: number | null;
  sampled?: boolean; columns_profiled?: number; columns_masked?: number; error?: string | null;
};

export type Config = {
  fqn: string; engine: string | null; mode: Mode; timestamp_column: string | null; granularity: string | null; sample_rows: number; cron: string | null; timezone: string;
  enabled: boolean; owner: string; next_run_at: number | null; created_at: number; updated_at: number;
};

export type Options = {
  modes: Mode[]; granularities: { value: string; label: string }[]; time_columns: string[];
  limits: { min_sample_rows: number; max_sample_rows: number; default_sample_rows: number; max_columns: number; min_interval_minutes: number; run_timeout_seconds: number };
};

export type State = {
  table: string; exists: boolean; can_manage: boolean; can_read: boolean; values_hidden: boolean; config: Config | null;
  latest: Run | null; latest_success: Run | null; running: number | null; options: Options | null;
};

export type ColumnStatus = "ok" | "masked" | "sensitive" | "skipped";

export type Metric = {
  column: string; type: string; status: ColumnStatus; reason: string | null; count: number | null; num_nulls: number | null; percent_null: number | null;
  distinct_count: number | null; percent_distinct: number | null; min: number | string | null; max: number | string | null; avg: number | null; stddev: number | null;
  distribution: [string, number][] | null; distribution_rows: number | null; histogram: { lo: number; hi: number; counts: number[] } | null;
  top_values: { value: string; count: number; share: number | null }[];
};

export type Metrics = { table: string; values_hidden: boolean; run: Run | null; columns: Metric[] };
export type Runs = { table: string; values_hidden: boolean; runs: Run[] };

export type Drift = {
  column: string; type: string; row_count_delta: number | null; percent_null_delta: number | null; avg_delta: number | null; distinct_delta: number | null;
  psi: number | null; js_distance: number | null; basis: "values" | "bins" | null; level: "none" | "moderate" | "significant" | null;
};
export type DriftResult = { table: string; values_hidden: boolean; run: Run | null; compared: Run | null; columns: Drift[]; row_count_delta: number | null };

export type Trend = {
  table: string; column: string | null; values_hidden: boolean;
  points: { run_id: number; at: number; window_start: number | null; row_count: number | null; rows_profiled: number | null; sampled: boolean; column_status: string | null;
    percent_null: number | null; distinct_count: number | null; avg: number | null }[];
};

export const RUN_TONE: Record<RunStatus, BadgeTone> = { running: "info", success: "ok", failed: "err", refused: "warn" };
export const RUN_LABEL: Record<RunStatus, string> = { running: "Running", success: "Done", failed: "Failed", refused: "Refused" };
export const LEVEL_TONE: Record<NonNullable<Drift["level"]>, BadgeTone> = { none: "ok", moderate: "warn", significant: "err" };
export const LEVEL_LABEL: Record<NonNullable<Drift["level"]>, string> = { none: "Stable", moderate: "Moderate", significant: "Significant" };

/** A number as it reads in a table cell: grouped thousands, at most 4 significant digits for a fraction, a dash for a missing value. */
export function fmt(v: number | string | null | undefined): string {
  if (v === null || v === undefined) return "-";
  if (typeof v === "string") return v;
  if (Number.isInteger(v)) return v.toLocaleString("en-US");
  return Number(v.toPrecision(4)).toLocaleString("en-US");
}

export function fmtSigned(v: number | null | undefined, suffix = ""): string {
  if (v === null || v === undefined) return "-";
  if (v === 0) return `0${suffix}`;
  return `${v > 0 ? "+" : ""}${fmt(v)}${suffix}`;
}

export function windowText(run: Run | null): string | null {
  if (!run || run.window_start === null || run.window_end === null) return null;
  const a = new Date(run.window_start), b = new Date(run.window_end);
  return `${a.toLocaleString()} to ${b.toLocaleString()}`;
}
