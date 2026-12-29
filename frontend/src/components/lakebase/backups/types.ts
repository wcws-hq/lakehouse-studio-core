// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Shapes of /api/lakebase/{instance}/backups/... answers (see app/routers/lakebase_backups.py). */

export type BackupType = "full" | "diff" | "incr";
export type RepoType = "posix" | "s3" | "azure" | "gcs" | "sftp";
type TabState = "tool_missing" | "stopped" | "not_enabled" | "failing" | "ok";

type Attempt = { attempt: number; status: string; error: string | null; retry_note: string | null };

export type BackupRun = {
  id: number;
  type: BackupType;
  trigger: "manual" | "scheduled" | "pre-restore";
  status: "running" | "ok" | "failed";
  started_at: string;
  finished_at: string | null;
  duration_seconds: number | null;
  size_bytes: number | null;
  error: string | null;
  attempts: number;
  label: string | null;
  actor: string;
  attempt_log: Attempt[];
};

type Schedule = { enabled: boolean; time_utc: string; full_weekday: number; diff_daily: boolean; incr_every_hours: number; next_run_at: string | null };
export type Retention = { full: number; diff: number; archive: number };

export type RestoreStep = { key: string; label: string; status: "pending" | "running" | "done" | "failed"; detail: string | null };
export type RestoreJob = {
  id: string;
  mode: "new_instance" | "in_place";
  status: "running" | "succeeded" | "failed";
  target_type: string;
  target: string | null;
  clone_id: string | null;
  steps: RestoreStep[];
  error: string | null;
  started_at: string;
  finished_at: string | null;
};

export type BackupStatus = {
  instance: string;
  state: TabState;
  message: string | null;
  running: boolean;
  tool: { found: boolean; version: string | null; install: { macos: string; ubuntu: string; note: string } };
  archiving: {
    configured: boolean;
    active: boolean;
    failing: boolean;
    failing_for_seconds: number;
    last_archived_at: string | null;
    last_failed_at: string | null;
    wal_lag_bytes: number | null;
    wal_lag_seconds: number | null;
    restart_required: boolean;
  };
  repo: { type: RepoType; encrypted: boolean; verified: boolean; verification: string | null; bytes: number | null };
  last_ok: BackupRun | null;
  last_failed: BackupRun | null;
  age_hours: number | null;
  running_backup: BackupRun | null;
  restore: RestoreJob | null;
  schedule: Schedule;
  retention: Retention;
};

type RepoTypeInfo = { type: RepoType; fields: string[]; required_fields: string[]; secrets: string[]; required_secrets: string[]; verified: boolean };
type RepoSettings = { type: RepoType; location: string; verified: boolean; verification: string | null } & Partial<Record<string, string | number | boolean>>;

export type BackupSettings = {
  repo: RepoSettings;
  encrypted: boolean;
  retention: Retention;
  schedule: Schedule;
  archive_timeout_seconds: number;
  secrets: Record<string, boolean>;
  repo_types: RepoTypeInfo[];
  limits: { retention: Record<keyof Retention, [number, number]>; archive_timeout_seconds: [number, number]; min_passphrase: number };
};

export type BackupSet = {
  label: string;
  type: BackupType;
  started_at: string | null;
  finished_at: string | null;
  size_bytes: number;
  repo_size_bytes: number;
  wal_start: string;
  wal_stop: string;
  reference: string[];
  error: boolean;
};

export type BackupList = {
  backups: BackupSet[];
  wal: { min: string | null; max: string | null };
  cipher: string;
  window: { earliest: string | null; latest: string | null; latest_note: string | null; backups: string[] };
  repo_bytes: number | null;
};

export type Page<T> = { items: T[]; total: number; limit: number; offset: number };
export type OperationResult = { id: number; kind: "check" | "verify" | "expire"; status: "running" | "ok" | "failed"; started_at: string; finished_at: string | null; output: string; actor: string };
