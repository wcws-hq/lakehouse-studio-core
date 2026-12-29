// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Shapes of `GET /api/ops/audit` and the calls that change it. */

export type BadRow = { id: number; reason: string };

/** The last stored verification. Before the first one only `ok: null` and `checked_at: null` are present. */
export type Chain = {
  /** true = every chained row checks out, false = at least one row was changed or removed, null = never verified. */
  ok: boolean | null;
  rows: number | null;
  chained?: number;
  legacy?: number;
  first_id?: number | null;
  last_id?: number | null;
  head_hash?: string | null;
  start_anchored?: boolean;
  /** The first 20 entries that do not match. */
  bad?: BadRow[];
  bad_count?: number;
  checked_at: string | null;
  duration_ms?: number | null;
};

export type Retention = { days: number; auto_purge: boolean; last_purge_at: string | null; last_deleted: number | null };

export type ForwardKind = "file" | "webhook";
export type ForwardFormat = "ndjson" | "syslog";

export type Forward = {
  enabled: boolean;
  kind: ForwardKind;
  format: ForwardFormat;
  file_name: string;
  url: string;
  cursor: number;
  sent: number;
  last_ok_at: string | null;
  last_error: string | null;
  secret_set: boolean;
  directory: string;
  head_id: number;
  /** Present only in the answer to the change that generated or rotated the signing secret. Shown once. */
  new_secret?: string;
};

export type AuditOps = { chain: Chain; retention: Retention; forward: Forward };

export type ExportFormat = "csv" | "ndjson";

/** The filters of the audit page, passed to an export unchanged. */
export type AuditFilters = { actor: string; action: string; q: string };
