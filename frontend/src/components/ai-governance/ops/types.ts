// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Shapes of the AI governance operations API: /api/ai-governance (activity, review, retention) and /api/ai-protection (encryption, legal access). */

export const PAGE_SIZE = 25;

/* ---------------- activity ---------------- */

export const DECISIONS = ["allowed", "warned", "redacted", "blocked", "refused_model", "leak_flagged"] as const;
export type Decision = (typeof DECISIONS)[number];

export type Keyed = { key: string; calls: number; tokens_in: number; tokens_out: number };
export type Counted = { key: string; count: number };
export type QuotaUse = { used: number; limit: number | null; utilisation: number | null };

export type ActivitySummary = {
  days: number;
  since: string;
  calls: number;
  tokens_in: number;
  tokens_out: number;
  preflight_ms: { avg: number | null; p95: number | null };
  by_decision: Record<Decision, number>;
  by_model: Keyed[];
  by_template: Keyed[];
  by_source: Keyed[];
  blocked_reasons: Counted[];
  entities: Counted[];
  truncated: boolean;
  review_open: number;
  quota: { day: string; resets_at: string; ai_tokens_per_day: QuotaUse; ai_spend_per_day: QuotaUse };
  guard: { queue_depth: number; queue_max: number; dropped: number; written: number; failed: number };
};

export type SeriesPoint = { t: string; calls: number; tokens: number } & Record<Decision, number>;
export type ActivitySeries = { bucket: "hour" | "day"; points: SeriesPoint[] };

export type DecisionRow = {
  id: string;
  ts: string;
  user_id: string | null;
  username: string | null;
  source: string | null;
  purpose: string | null;
  model: string | null;
  model_class: string | null;
  template_id: string | null;
  template_name: string | null;
  template_version: number | null;
  scope: Record<string, string | null>;
  decision: Decision;
  reasons: string[];
  entity_counts: Record<string, number>;
  latency_ms: number | null;
  preflight_ms: number | null;
  tokens_in: number | null;
  tokens_out: number | null;
  prompt_hash: string | null;
  has_content: boolean;
};
export type DecisionDetail = DecisionRow & { content: { prompt: unknown; response: unknown } | null; content_locked: boolean; content_erased?: boolean };
export type DecisionPage = { items: DecisionRow[]; next_cursor: string | null };

/* ---------------- review ---------------- */

export const REVIEW_STATUSES = ["open", "approved", "rejected", "escalated"] as const;
export type ReviewStatus = (typeof REVIEW_STATUSES)[number];
export type ReviewItem = {
  id: string;
  decision_id: string;
  user: string;
  username: string;
  template: string;
  decision: Decision;
  reasons: string[];
  status: ReviewStatus;
  reviewer: string | null;
  comment: string | null;
  created_at: string;
  decided_at: string | null;
  prompt_hash: string | null;
};
export type ReviewPage = { items: ReviewItem[]; counts: Record<ReviewStatus, number>; next_cursor: string | null };
export type ReviewDecided = ReviewItem & { exception_granted: boolean; changed: boolean };

/* ---------------- retention ---------------- */

export type RetentionScope = {
  kind: "workspace" | "space" | "agent";
  id: string;
  name: string;
  template_id: string;
  template_name: string;
  template_version: number;
  source: string;
  chat_days: number | null;
  run_days: number | null;
  trace_days: number | null;
  legal_hold: boolean;
};
export type PurgeRun = {
  id: string;
  ts: string;
  finished_at: string | null;
  dry_run: boolean;
  trigger: "scheduled" | "manual";
  status: "running" | "done" | "failed";
  actor: string;
  deleted: Record<string, number>;
  skipped_by_hold: Record<string, number>;
  by_policy: Record<string, Record<string, number>>;
  errors: Record<string, string>;
  duration_ms: number | null;
  error: string | null;
  deleted_total: number;
  skipped_total: number;
};
export type RetentionOverview = {
  scopes: RetentionScope[];
  legal_hold: boolean;
  workspace_hold: boolean;
  stores: { name: string; label: string; days: "chat_days" | "run_days" | "trace_days" }[];
  interval_hours: number;
  batch_rows: number;
  last_run: PurgeRun | null;
  running: PurgeRun | null;
  next_run_at: string | null;
};
export type PurgeRuns = { items: PurgeRun[]; total: number; limit: number; offset: number };
export type PurgeStarted = { run: PurgeRun; started: boolean };

/* ---------------- encryption ---------------- */

export type KeyState = "active" | "retiring" | "retired" | string;
export type DataKey = { version: number; state: KeyState; provider: string; key_ref: string; created_at: string; retired_at: string | null; rows: number | null };
export type ProviderHealth = { ok: boolean; detail: string; latency_ms: number };
export type StoreCoverage = { name: string; label: string; sealed: number; plaintext: number };
export type RotationInfo = {
  data_key: { current: number | null; in_flight: boolean; last: unknown };
  master: { key_ref: string; unwrapped_keys_on_older_master: number; last: unknown };
  job: Job;
};
export type ProtectionStatus = {
  enabled: boolean;
  seal_query_history: boolean;
  workspace: string;
  provider: { kind: string; label: string; health: ProviderHealth; switching: boolean };
  master_key_ref: string;
  data_keys: DataKey[];
  current_version: number | null;
  search_key: { present: boolean; key_ref: string | null };
  subjects: number;
  erased_subjects: number;
  stores: StoreCoverage[];
  rotation: RotationInfo;
};

export type JobState = "none" | "queued" | "running" | "done" | "failed" | "cancelled" | "cancelling" | string;
export const JOB_ACTIVE: readonly string[] = ["queued", "running"];
export type JobTarget = { state: string; done: number; total: number; percent: number; plaintext: number; sealed: number };
export type Job = {
  id: string | null;
  kind: "migrate" | "reseal" | null;
  state: JobState;
  dry_run: boolean;
  done: number;
  total: number;
  percent: number;
  rows_per_second: number;
  eta_seconds: number | null;
  targets: Record<string, JobTarget>;
  error: string | null;
  actor: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  retired_key_versions: number[];
};

export type VerifyResult = {
  ok: boolean;
  plaintext_rows_by_target: Record<string, number>;
  marker_hits: string[];
  scanned_files: number;
  scanned_bytes: number;
  incomplete: boolean;
  errors: string[];
};

export type ProviderField = { key: string; label: string; secret?: boolean; required?: boolean; help?: string };
export type ProviderKind = { kind: string; label: string; available: boolean; fields: ProviderField[] };
export type ProviderView = {
  provider: { kind: string; config: Record<string, unknown>; secrets: Record<string, { set: boolean }>; switching: boolean };
  health: ProviderHealth;
  kinds: ProviderKind[];
};

export type RotateDataResult = { version: number; created: boolean; job: Job };
export type RotateMasterResult = { key_ref: string; rewrapped: number; already: boolean; retired: unknown[] };
export type EraseResult = { erased: boolean; already: boolean };
export type BundleExport = { bundle: string; filename: string };
export type BundleImport = { added: Record<string, number>; already: boolean; workspace: string | null };

export const CONFIRM_ROTATE_DATA = "rotate_data_key";
export const CONFIRM_ROTATE_MASTER = "rotate_master_key";
export const CONFIRM_PROVIDER = "change_provider";
export const CONFIRM_EXPORT = "export_recovery_bundle";
export const CONFIRM_IMPORT = "import_recovery_bundle";
export const CONFIRM_PURGE = "purge";
export const MIN_PASSPHRASE_CHARS = 12;
export const MIN_MARKER_CHARS = 4;
export const MAX_MARKER_CHARS = 200;
export const JOB_POLL_MS = 1500;

/* ---------------- legal access ---------------- */

export const REASON_MIN_CHARS = 20;
export const REASON_MAX_CHARS = 500;
export const TTL_CHOICES_MINUTES = [5, 15, 30, 60] as const;
export const TTL_DEFAULT_MINUTES = 15;
export type GrantState = "active" | "expired" | "revoked";
export type Grant = {
  id: string;
  admin_id: string;
  admin_name: string;
  owner_id: string;
  owner_name: string;
  reason: string;
  created_at: string;
  expires_at: string;
  revoked_at: string | null;
  revoked_by: string | null;
  notify_owner: boolean;
  notified: boolean;
  reads: number;
  state: GrantState;
  kinds: string[];
};
export type GrantCreated = Grant & { reused: boolean };
export type GrantPage = { items: Grant[]; next_cursor: string | null };
export type GrantItem = { id: string; title?: string | null; [k: string]: unknown };
export type GrantItems = { kind: string; items: GrantItem[]; next_cursor: string | null };
export type GrantItemRead = { kind: string; id: string; item: unknown };
export type AccessLogRow = {
  id: number;
  ts: string;
  actor: string;
  action: string;
  target_name: string | null;
  details: Record<string, unknown> | null;
  outcome: string;
};
export type AccessLog = { items: AccessLogRow[]; total: number };

export type GuardStatus = {
  queue_depth: number;
  queue_max: number;
  dropped: number;
  written: number;
  failed: number;
  analyzer: { state: "cold" | "warming" | "warm" | "failed" | string; error: string | null; warm_ms: number | null };
};
