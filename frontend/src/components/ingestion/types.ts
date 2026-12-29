// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { RetryPolicy } from "@/components/retry/RetryPolicyEditor";

export type Kind = "upload" | "database" | "rest" | "cloud" | "folder";
export type Mode = "create" | "append" | "replace" | "merge";

export type Schedule = { type: "interval" | "cron"; seconds: number | null; cron: string | null; timezone: string; enabled: boolean };

export type Target = { engine: string; schema_name: string; table: string | null; prefix: string; mode: Mode; keys: string[] };

export type Attempt = {
  attempt: number; started_at: number; ended_at: number | null; status: "running" | "success" | "failed" | "cancelled";
  error: string | null; delay_ms: number; retry_at: number | null; retry_note: string | null;
};

export type Run = {
  id: number; pipeline_id: number; trigger: string; status: "running" | "success" | "failed" | "cancelled";
  started_at: number; finished_at: number | null; duration_ms: number | null; rows_loaded: number;
  tables: { name: string; schema: string; catalog: string | null; rows: number; action: string }[];
  schema_changes: { table: string; kind: "table_created" | "column_added" | "column_dropped"; column?: string; type?: string; columns?: number }[];
  files: string[]; error: string | null; log: string; attempts: Attempt[];
};

export type PipelineSummary = {
  /** The creator owns the pipeline. Scheduled runs act as the last person to save it. */
  created_by: string | null; run_as: string | null;
  id: number; name: string; kind: Kind; mode: Mode; engine: string; schema_name: string; table: string | null;
  schedule: Schedule | null; next_run_at: number | null; created_at: number; running: boolean;
  last_run: Pick<Run, "id" | "status" | "started_at" | "finished_at" | "duration_ms" | "rows_loaded" | "error" | "trigger"> | null;
  can_run: boolean; can_manage: boolean;
};

export type ColumnSpec = { source: string; name: string; type: string; include: boolean };

type DbTable = { schema_name: string | null; name: string; cursor: string | null; primary_key: string[] };
export type DatabaseSource = {
  dialect: "postgresql" | "mysql" | "sqlite"; host: string; port: number | null; database: string; username: string; password: string; tables: DbTable[];
  max_parallel: number; split_threshold_rows: number; chunk_rows: number; chunk_megabytes: number;
};

export type TableStatus = "pending" | "running" | "done" | "failed" | "skipped";

/** What the current pass over a database pipeline did for one table (GET /pipelines/{id}/tables). */
export type TableTask = {
  table: string; source: string; schema_name: string | null; generation: number; mode: "incremental" | "full"; note: string; status: TableStatus; attempts: number;
  rows_read: number; chunks_total: number; chunks_done: number; last_cursor: string | null; error: string | null; started_at: number | null; finished_at: number | null;
  duration_ms: number | null; run_id: number | null;
};

export type TaskSummary = {
  generation: number; counts: Record<TableStatus, number>; total: number; rows: number; rows_per_second: number;
  concurrency: { current: number; peak: number; ceiling: number };
};

export type TablesPage = { items: TableTask[]; total: number; summary: TaskSummary | null };

export type RestSource = {
  base_url: string; path: string; method: "GET" | "POST";
  auth: { type: "none" | "bearer" | "api_key" | "basic"; token: string; name: string; api_key: string; location: "header" | "query"; username: string; password: string };
  headers: Record<string, string>; params: Record<string, string>; data_selector: string;
  paginator: {
    type: "auto" | "none" | "json_link" | "header_link" | "offset" | "page_number" | "cursor"; next_url_path: string; cursor_path: string; cursor_param: string;
    limit: number; limit_param: string; offset_param: string; page_param: string; base_page: number; total_path: string;
  };
  incremental: { cursor_path: string; start_param: string; initial_value: string } | null;
  max_pages: number | null;
};

export type FilesSource = {
  location: string; glob: string; format: "csv" | "tsv" | "json" | "jsonl" | "parquet" | "xlsx"; delimiter: string | null; header: boolean; sheet: string | null;
  incremental: boolean; credentials: { aws_access_key_id: string; aws_secret_access_key: string; endpoint_url: string; region_name: string };
};

export type PipelineDetail = {
  id: number; name: string; kind: Kind; source: Record<string, unknown>; target: Target; schedule: Schedule | null; next_run_at: number | null;
  retry: RetryPolicy; notify_on_retry: boolean;
  created_at: number; updated_at: number; secrets_set: string[]; running_run_id: number | null; runs: Run[];
  can_run: boolean; can_manage: boolean;
};

export type Capabilities = {
  dialects: { value: string; label: string; default_port: number | null; available: boolean; hint: string }[];
  cloud_providers: { value: string; label: string; scheme: string; available: boolean; hint: string }[];
  formats: string[];
};

export type Sample = { columns: string[]; rows: unknown[][] };

export type UploadInfo = {
  token: string; files: { name: string; size: number }[]; size: number; format: UploadFormat; options: { delimiter: string | null; header: boolean; sheet: string | null };
  columns: (ColumnSpec & { inferred_type: string })[]; sample: Sample; row_count: number;
};

export type TargetCheck = { valid: boolean; message: string | null; schema_exists: boolean; table_exists: boolean; columns: { name: string; type: string }[] };
export type UploadFormat = "csv" | "tsv" | "json" | "jsonl" | "parquet" | "xlsx";

export type EngineInfo = { name: string; label: string; status: string; detail: string };

export const KIND_LABEL: Record<Kind, string> = {
  upload: "File upload", database: "Database", rest: "REST API", cloud: "Cloud storage", folder: "Watched folder",
};

export const TARGET_ENGINES = ["duckdb", "postgres", "spark"];

export function describeSchedule(s: Schedule | null): string {
  if (!s) return "Manual";
  const paused = s.enabled ? "" : " (paused)";
  if (s.type === "cron") return `Cron ${s.cron} ${s.timezone}${paused}`;
  const sec = s.seconds ?? 0;
  const label = sec % 86400 === 0 ? `${sec / 86400} day${sec === 86400 ? "" : "s"}` : sec % 3600 === 0 ? `${sec / 3600} hour${sec === 3600 ? "" : "s"}`
    : sec % 60 === 0 ? `${sec / 60} minute${sec === 60 ? "" : "s"}` : `${sec} seconds`;
  return `Every ${label}${paused}`;
}
