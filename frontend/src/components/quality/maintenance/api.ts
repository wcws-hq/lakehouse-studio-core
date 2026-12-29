// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { fmtBytes } from "@/components/catalog/api";

export type Operation = "optimize" | "vacuum" | "checkpoint";
export const OPERATIONS: Operation[] = ["optimize", "vacuum", "checkpoint"];
export const LABEL: Record<Operation, string> = { optimize: "OPTIMIZE", vacuum: "VACUUM", checkpoint: "Checkpoint" };

export type Schedule = { enabled: boolean; cron: string; timezone: string };
type OptimizeCfg = Schedule & { z_order: string[] };
type VacuumCfg = Schedule & { retention_hours: number; dry_run_first: boolean; dry_run_days: number };
export type Settings = { optimize: OptimizeCfg; vacuum: VacuumCfg; checkpoint: Schedule; notify_on_failure: boolean; notify_on_success: boolean };

export type Policy = Settings & {
  fqn: string; engine: string; owner: string; vacuum_epoch: number; created_at: number; updated_at: number; updated_by: string;
  next: Record<Operation, number | null>;
};

export type RunMetrics = {
  files_added?: number; files_removed?: number; files_before?: number; files_after?: number; bytes_before?: number; bytes_after?: number; bytes_saved?: number;
  files?: number; bytes?: number; retention_hours?: number; downgraded?: boolean; version?: number;
};
export type Run = {
  id: number; fqn: string; engine: string; operation: Operation; trigger: "manual" | "schedule"; dry_run: boolean;
  status: "running" | "success" | "failed" | "skipped"; actor: string; started_at: number; finished_at: number | null; error: string | null; metrics: RunMetrics;
};

export type Limits = { min_retention_hours: number; default_dry_run_days: number; max_dry_run_days: number; small_file_bytes: number; small_file_min_files: number; max_z_order: number };

/** Whether a VACUUM that deletes is allowed right now, by the dry-run-first rule. */
type VacuumState = { required: boolean; unlocked: boolean; dry_run_at: number | null; expires_at: number | null; next_scheduled: "dry_run" | "delete" };

export type TableState = {
  delta: boolean; error: string | null; num_files: number | null; size_bytes: number | null; avg_file_size: number | null; version: number | null;
  recommend_optimize: boolean; partition_columns: string[]; columns: string[];
};

export type PolicyView = {
  fqn: string; engine: string; policy: Policy | null; defaults: Settings; table: TableState; limits: Limits; running: boolean; vacuum: VacuumState;
};

export type FleetRow = Omit<TableState, "columns"> & {
  fqn: string; engine: string; policy: Policy | null; running: boolean; vacuum: VacuumState; last_dry_run: Run | null; last: Record<Operation, Run | null>;
};
export type Fleet = { limits: Limits; tables: FleetRow[] };

export const policyUrl = (fqn: string) => `/api/maintenance/policies/${fqn.split(".").map(encodeURIComponent).join("/")}`;

/** `?engine=` for a catalog engine other than the default one. */
export const engineQuery = (engine: string | null | undefined) => (engine ? `?engine=${encodeURIComponent(engine)}` : "");

export const catalogHref = (fqn: string) => `/catalog?obj=${fqn.split(".").map(encodeURIComponent).join("/")}`;

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** One line that says what a run did, from counts and byte totals only. */
export function runSummary(r: Run): string {
  const m = r.metrics;
  if (r.status === "failed" || r.status === "skipped") return r.error ?? r.status;
  if (r.status === "running") return "Running";
  if (r.operation === "optimize") {
    const saved = m.bytes_saved ?? 0;
    const bytes = saved >= 0 ? `saved ${fmtBytes(saved)}` : `grew by ${fmtBytes(-saved)}`;
    return `${plural(m.files_removed ?? 0, "file")} compacted into ${m.files_added ?? 0}, ${bytes}`;
  }
  if (r.operation === "vacuum") {
    if (!r.dry_run) return `${plural(m.files ?? 0, "file")} deleted, ${fmtBytes(m.bytes ?? 0)} freed`;
    const base = `${plural(m.files ?? 0, "file")} would be deleted, ${fmtBytes(m.bytes ?? 0)} reclaimable`;
    return m.downgraded ? `${base} (dry run first: nothing deleted)` : base;
  }
  return `Checkpoint written at version ${m.version ?? "?"}`;
}

export function duration(r: Run): string {
  if (r.finished_at === null) return "-";
  const ms = r.finished_at - r.started_at;
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

export function ago(ms: number | null | undefined): string {
  if (!ms) return "never";
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}
