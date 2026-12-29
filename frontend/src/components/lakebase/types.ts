// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** One external program a feature needs (GET /api/lakebase/{instance}/overview, `tooling`). */
export type Tool = {
  name: string;
  label: string;
  purpose: string;
  found: boolean;
  path: string | null;
  version: string | null;
  install: { macos: string; ubuntu: string; note: string };
};

export type Overview = {
  id: string;
  kind: "primary" | "clone" | "remote";
  label: string;
  status: string;
  detail: string;
  version: string | null;
  managed: boolean;
  can_lifecycle: boolean;
  latency_ms: number | null;
  host: string | null;
  port: number | null;
  database: string | null;
  user: string | null;
  data_directory: string | null;
  started_at: string | null;
  tooling: Tool[];
  databases: { name: string; size_bytes: number }[];
  connections: number | null;
  max_connections: number | null;
  size_bytes: number | null;
};

export type DatabaseRow = {
  name: string;
  size_bytes: number;
  owner: string;
  encoding: string;
  connection_limit: number;
  connections: number;
};

export type SchemaRow = { name: string; owner: string; tables: number; size_bytes: number };

/** What each feature tab reports to the Overview (GET /api/lakebase/{instance}/<area>/summary). */
type Summary = { available: boolean; detail: string };
export type ExtensionsSummary = Summary & { installed: number; available_count: number; restart_required: boolean };
export type DataApiSummary = Summary & { enabled: boolean; state: string; exposed_schemas: string[] };
export type BackupsSummary = Summary & { enabled: boolean; archiving: boolean; last_ok_at: string | null; age_hours: number | null; wal_lag_bytes: number | null; repo_bytes: number | null; next_run_at: string | null };
export type ConnectSummary = Summary & { enabled: boolean; state: string; bind: string | null; port: number | null; tls_required: boolean; credentials: number };
