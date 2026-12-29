// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Shapes of GET /api/ops/overview, GET /api/ops/health-rules, GET /api/ops/telemetry and GET /api/environments. */

export type SeriesPoint = { t: number; rps: number; error_rate: number; p50_ms: number | null; p95_ms: number | null; lock_wait_p95_ms: number | null; requests: number };
export type Sidecar = { id: string; label: string; state: "running" | "stopped" | "error" | "unavailable" | "starting"; detail: string | null; port: number | null };
export type Scheduler = { id: string; label: string; alive: boolean; required: boolean };
export type Queues = {
  jobs_queued: number; jobs_running: number; queries_running: number; notifications_queued: number;
  webhook_pending: number; webhook_retrying: number; webhook_dead: number;
};
export type Disk = {
  path: string; total_bytes: number; free_bytes: number; free_percent: number | null; data_root_bytes: number | null; warehouse_bytes: number | null;
  sqlite: { name: string; bytes: number }[]; sqlite_total_bytes: number;
};
export type SlowQuery = { id: string; statement: string; duration_ms: number; user: string | null; started_at: string; engine: string | null; status: string; source: string | null };
export type RecentError = { ts: string; kind: "http" | "query" | "job"; message: string; status?: number; trace_id?: string; request_id?: string; user?: string };
export type Backup = {
  healthy: boolean | null; age_hours: number | null; last_ok_at: string | null; last_failed_at: string | null; last_error: string | null;
  next_run_at: string | null; count: number; total_bytes: number; schedule_enabled: boolean;
};
export type LakebaseBackup = {
  instances: {
    id: string; enabled: boolean; last_ok_at: string | null; age_hours: number | null; last_failed_at: string | null; last_error: string | null; next_run_at: string | null;
    wal_lag_bytes: number | null; wal_lag_seconds: number | null; archive_failing: boolean; repo_bytes: number | null; healthy: boolean;
  }[];
  age_hours: number | null;
  failing: number;
};
export type QuotaUse = { used: number; limit: number | null; utilisation: number | null };
export type AuditChain = { ok: boolean | null; rows: number; chained: number; legacy: number; checked_at: string | null; bad_count?: number };
export type FiringRule = { rule: string; name: string; value: number | null; since: string | null };

export type Overview = {
  generated_at: string;
  environment: string;
  uptime_seconds: number;
  process: { pid: number; threads: number; peak_rss_mb: number; cpu_seconds: number };
  requests: { window_seconds: number; total: number; errors: number; error_rate: number; rps: number; p50_ms: number | null; p95_ms: number | null };
  series: { interval_seconds: number; points: SeriesPoint[] };
  sidecars: Sidecar[];
  schedulers: Scheduler[];
  queues: Queues;
  warehouses: { state: string; count: number }[];
  disk: Disk;
  duckdb: { lock_wait_p50_ms: number | null; lock_wait_p95_ms: number | null; waits_5m: number; timeouts_total: number };
  slow_queries: SlowQuery[];
  recent_errors: RecentError[];
  gateway: { requests: number; tokens: number; spend: number; errors: number };
  backup: Backup | null;
  lakebase: LakebaseBackup | null;
  quotas: { day: string; workspace: Record<string, QuotaUse> } | null;
  audit_chain: AuditChain;
  alerts: { rules: number; firing: FiringRule[] };
};

export type Rule = {
  id: string | null; name: string; metric: string; operator: string; threshold: number; for_seconds: number;
  enabled: boolean; repeat_minutes: number; owner: string | null;
};
export type RuleState = { rule: string; firing: boolean; since: number | null; value: number | null; name: string; last_notified: number };
export type HealthRules = {
  rules: Rule[]; metrics: Record<string, { label: string; unit: string }>; operators: string[]; state: RuleState[]; values: Record<string, number | null>;
};

export type Telemetry = {
  endpoint: string; source: "setting" | "env" | "none"; sample_ratio: number; enabled: boolean; env_endpoint: string;
  last_error: string | null; log_format: "json" | "text"; header: string; trace_id: string | null;
};

export type Environment = { slug: string; name: string; color: string; status: "running" | "starting" | "stopped" | "error"; pid: number | null; started_at: number | null; last_error: string | null; suspended?: boolean | null };
export type Environments = { items: Environment[]; current: string; managed: boolean };

/** The route the audit log page lives on (components/admin/AuditPage.tsx). */
export const AUDIT_HREF = "/settings/workspace/security/audit-log";
