// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Shapes of the /api/diagnostics routes (the diagnostics contract). Dates are ISO 8601 strings unless a field says epoch milliseconds. */

export type Paged<T> = { items: T[]; total: number; limit: number; offset: number };

/* ---- issues ---- */

export type IssueStatus = "new" | "ongoing" | "resolved" | "ignored" | "regressed";
export type IssueType = "client" | "server" | "background";

export type Issue = {
  id: number; short_id: string; fingerprint: string; type: IssueType; source: string; title: string; culprit: string;
  level: "error" | "warning"; status: IssueStatus; first_seen: string; last_seen: string; count: number; users: number;
  environments: string[]; releases: string[]; first_release: string | null; last_release: string | null;
  assignee: string | null; fix_ref: string | null; resolved_at: string | null; resolved_release: string | null;
  regressions: number; comments: number;
  /** 24 hourly counts, oldest first. */
  trend: number[];
};
export type IssueList = Paged<Issue> & { counts: Record<IssueStatus, number> };

export type OccurrenceSummary = {
  id: number; ts: string; trace_id: string | null; request_id: string | null; user_id: string | null; username: string | null; role: string | null;
  environment: string | null; release: string | null; route: string | null; method: string | null; status: number | null; duration_ms: number | null;
  session_id: string | null; message: string; is_first: boolean;
};

export type BreadcrumbType = "nav" | "click" | "key" | "api" | "toast" | "dialog" | "flag" | "console";
export type Breadcrumb = {
  /** Epoch milliseconds. */
  ts: number; type: BreadcrumbType; message: string;
  data?: { method?: string; route?: string; status?: number; duration_ms?: number; trace_id?: string | null };
};
export type StackFrame = { file: string; function: string; line: number | null; col: number | null; app: boolean };

export type Occurrence = OccurrenceSummary & {
  stack: StackFrame[]; stack_text: string; breadcrumbs: Breadcrumb[];
  request: { method: string | null; route: string | null; status: number | null; duration_ms: number | null; client_ip_hash: string | null; ip: string | null; token_id: string | null };
  client: { browser: string | null; os: string | null; viewport: string | null; theme: string | null; online: boolean | null } | null;
  context: Record<string, unknown>;
  type_detail: string;
};

export type AffectedUser = { user_id: string; username: string; count: number; last_seen: string };
export type IssueComment = { id: number; ts: string; author: string; text: string };
export type HistoryEvent = { ts: string; actor: string | null; event: "status" | "assign" | "fix_ref" | "comment" | "alert"; from: string | null; to: string | null };
export type AuditRow = {
  id: number; ts: string; actor: string | null; action: string; target_type: string | null; target_id: string | null; target_name: string | null;
  outcome: string | null; trace_id: string | null;
};
/** The detail head replaces the `comments` count of the list item with the comment list itself. */
export type IssueDetail = Omit<Issue, "comments"> & {
  first_occurrence: OccurrenceSummary; occurrences: OccurrenceSummary[]; affected_users: AffectedUser[];
  comments: IssueComment[]; history: HistoryEvent[]; audit: AuditRow[]; trace_ids: string[];
};

export type BulkAction = "resolve" | "ignore" | "reopen";
export type IssuePatch = { status?: "resolved" | "ignored" | "ongoing"; assignee?: string | null; fix_ref?: string | null };

/* ---- overview, activity, trace, live ---- */

export type OverviewRange = "24h" | "7d" | "30d";
export type SeriesPoint = { ts: string; requests: number; errors_5xx: number; events_client: number; events_server: number; events_background: number };
export type SlowRoute = { method: string; route: string; count: number; avg_ms: number; p95_ms: number; max_ms: number; errors: number };
export type Overview = {
  range: OverviewRange; since: string; until: string; bucket_seconds: number; series: SeriesPoint[];
  totals: { requests: number; errors_5xx: number; error_rate: number; events: number; new_issues: number; regressed_issues: number; affected_users: number; open_issues: number };
  top_issues: Issue[]; slowest_routes: SlowRoute[]; by_type: Record<IssueType, number>;
  health: { writer_alive: boolean; queue_depth: number; dropped_total: number; db_bytes: number; cap_bytes: number; last_purge: string | null; release: string };
};

export type ActivityRow = {
  id: number; ts: string; user_id: string | null; username: string | null; method: string; route: string; status: number; latency_ms: number;
  trace_id: string | null; request_id: string | null; size: number | null; environment: string | null; token_id: string | null; scope_denied: string | null; ip_hash: string | null;
};
export type TraceOccurrence = OccurrenceSummary & { issue_id: number; title: string };
export type TraceRun = { kind: string; id: string; status: string; started_at: string | null; name: string | null; link: string };
export type Trace = {
  trace_id: string; request_id: string | null; requests: ActivityRow[]; occurrences: TraceOccurrence[]; audit: AuditRow[]; runs: TraceRun[];
  logs: { line: string }[]; truncated: boolean;
};
/** In the live stream `status` is the issue status; the HTTP status of the request is not sent. */
export type LiveOccurrence = Omit<OccurrenceSummary, "status"> & { issue_id: number; title: string; type: IssueType; source: string; status: IssueStatus };

/* ---- users ---- */

export type UserRow = { user_id: string; username: string; display_name: string | null; last_active: string | null; requests: number; errors: number; page_views: number; sessions: number };
export type TimelineType = "request" | "pageview" | "error" | "audit" | "action" | "report";
export type TimelineItem = {
  ts: string; type: TimelineType; session_id: string | null; summary: string; method: string | null; route: string | null; status: number | null; duration_ms: number | null;
  trace_id: string | null; issue_id: number | null; occurrence_id: number | null; action: string | null; label: string | null;
};
export type TimelineSession = { session_id: string; first_ts: string; last_ts: string; items: number; errors: number; routes: number };
export type Timeline = {
  user: { user_id: string; username: string; display_name: string | null; last_active: string | null; errors: number; requests: number };
  items: TimelineItem[]; next_before: string | null; sessions: TimelineSession[];
};
export type EraseResult = { erased: Record<string, number> };

/* ---- reports ---- */

export type ReportStatus = "new" | "closed";
export type Report = {
  id: number; ts: string; user_id: string | null; username: string | null; message: string; trace_id: string | null; route: string | null;
  release: string | null; status: ReportStatus; issue_id: number | null; breadcrumbs: Breadcrumb[];
};

/* ---- settings ---- */

export type NoiseRule = { method: string; route: string; mode: "skip" | "sample"; rate?: number };
export type UxTrailUser = { user_id: string; username: string; until: string };
export type Settings = {
  enabled: boolean;
  client: {
    enabled: boolean; anonymous: boolean; console_error: boolean; console_warn: boolean; api_5xx: boolean; api_4xx: boolean; api_4xx_ignore: number[];
    network: boolean; csp: boolean; longtask: boolean; longtask_ms: number; slow_api: boolean; slow_api_ms: number; webgl: boolean; pageviews: boolean; breadcrumbs: boolean;
  };
  activity: { enabled: boolean; store_raw_ip: boolean; noise_rules: NoiseRule[]; validation_spike_per_minute: number };
  ux_trail: { users: UxTrailUser[] };
  privacy: { allow_user_opt_out: boolean; query_keys_allowed: string[] };
  retention: { activity_days: number; errors_days: number; ux_trail_days: number; reports_days: number; max_storage_mb: number };
  forwarder: { enabled: boolean; dsn_set: boolean; dsn_hint: string | null; min_level: string };
  alerts: {
    new_issue: boolean; regression: boolean; error_spike: { enabled: boolean; per_minute: number; window_minutes: number };
    background_streak: { enabled: boolean; count: number }; sidecar_crash: boolean; cooldown_minutes: number; digest_minutes: number; recipients: string[];
  };
  stats: {
    db_bytes: number; cap_bytes: number; rows: { issues: number; occurrences: number; activity: number; ux_trail: number; reports: number };
    queue_depth: number; dropped_total: number; last_purge: string | null;
  };
};
export type PurgeResult = { deleted: { activity: number; errors: number; ux_trail: number; reports: number }; evicted: number; db_bytes: number };
export type ForwarderTest = { ok: boolean; detail: string };
