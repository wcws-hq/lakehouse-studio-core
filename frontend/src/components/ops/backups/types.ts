// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type Contents = { files: number; bytes: number; sqlite_databases: number; warehouse: boolean; dbt_files: number; left_out: string[] };
export type Verified = { at: string; by: string; checksum_ok: boolean; readable: boolean | null; error: string | null };

export type Backup = {
  id: string;
  created_at: string;
  finished_at: string | null;
  created_by: string;
  environment: string;
  kind: "manual" | "scheduled" | "pre-restore";
  note: string;
  options: { include_delta: boolean; include_secrets: boolean; skip_prefixes: string[] };
  encrypted: boolean;
  size_bytes: number | null;
  sha256: string | null;
  contents: Contents | null;
  status: "running" | "ok" | "failed";
  stage: string | null;
  error: string | null;
  duration_s: number | null;
  last_verified: Verified | null;
};

export type Status = {
  healthy: boolean | null;
  age_hours: number | null;
  last_ok_at: string | null;
  last_failed_at: string | null;
  last_error: string | null;
  next_run_at: string | null;
  count: number;
  total_bytes: number;
  schedule_enabled: boolean;
  running: Backup | null;
  retention_count: number;
};

export type Schedule = {
  enabled: boolean;
  mode: "interval" | "daily";
  interval_hours: number;
  daily_time: string;
  retention_count: number;
  include_delta: boolean;
  encrypt: boolean;
  passphrase_set: boolean;
  updated_at: string;
  updated_by: string | null;
  next_run_at: string | null;
};

export type VerifyResult = { ok: boolean; checksum_ok: boolean; readable: boolean | null; members: number | null; error: string | null };

export type RestoreJob = {
  id: string;
  mode: "new-environment" | "in-place";
  environment: string;
  source_environment: string;
  backup_id: string;
  state: "running" | "ok" | "failed";
  steps: { key: string; label: string; state: "pending" | "running" | "done" | "failed" }[];
  detail: string | null;
  error: string | null;
  pre_restore_backup_id: string | null;
};

export type CurrentEnv = { managed: boolean; slug?: string; name?: string; permissions?: string[] };

export const KIND_LABEL: Record<Backup["kind"], string> = { manual: "Manual", scheduled: "Scheduled", "pre-restore": "Before a restore" };

export function ago(hours: number | null): string {
  if (hours === null) return "never";
  if (hours < 1) return `${Math.max(1, Math.round(hours * 60))} min ago`;
  if (hours < 48) return `${Math.round(hours)} h ago`;
  return `${Math.round(hours / 24)} days ago`;
}
