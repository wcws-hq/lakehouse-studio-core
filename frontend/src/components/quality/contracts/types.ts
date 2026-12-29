// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { BadgeTone } from "@/components/shell";

export type ContractStatus = "draft" | "active" | "deprecated";
export type CheckStatus = "compatible" | "drift" | "breaking";
export type Severity = "breaking" | "drift" | "info";

export type ContractColumn = { name: string; type: string; nullable: boolean; description: string; pii: boolean };
export type Expectation = {
  id: string;
  type: string;
  column: string | null;
  params: Record<string, unknown>;
  severity: "error" | "warn";
  mostly: number | null;
  description: string;
};
type Sla = { column: string; max_age_hours: number };
export type ManualConsumer = { name: string; contact: string; note: string };
export type Consumer = { id: string; kind: string; name: string; path: string | null; owner: string | null; href: string; distance: number; via: string[] };

export type Violation = { kind: string; column: string | null; expected: unknown; actual: unknown; severity: Severity };
type ExpectationResult = {
  id: string; type: string; column: string | null; severity: string; success: boolean;
  unexpected_count: number | null; unexpected_percent: number | null; observed_value: unknown; error: string | null;
};
export type Report = {
  table: string; engine: string; version: string; checked_at: number; status: CheckStatus; violations: Violation[];
  freshness: { column: string; max_age_hours: number; latest: string | null; age_hours: number | null; stale: boolean; error: string | null } | null;
  expectations: {
    ran: boolean; success: boolean; evaluated: number; failed: number; error_failed: number; rows_checked: number | null; sampled: boolean;
    total_rows: number | null; results: ExpectationResult[]; skipped: { id: string; type: string; column: string | null; reason: string }[]; error: string | null;
  } | null;
  summary?: { breaking: number; drift: number; info: number };
};

export type ContractItem = {
  id: number; table: string; engine: string; version: string; status: ContractStatus; owner: string; description: string; columns: number;
  expectations: number; consumers: number; schedule: string | null; timezone: string; next_check_at: number | null;
  last_status: CheckStatus | null; last_checked_at: number | null; updated_at: number;
};

export type Contract = {
  id: number; table: string; engine: string; version: string; status: ContractStatus; owner: string; description: string; schedule: string | null; timezone: string;
  allow_additional_columns: boolean; schema: ContractColumn[]; expectations: Expectation[]; freshness_sla: Sla | null; consumers_manual: ManualConsumer[];
  consumers: Consumer[]; created_by: string; created_at: number; updated_at: number; next_check_at: number | null; last_status: CheckStatus | null;
  last_checked_at: number | null;
  last_check: { id: number; checked_at: number; trigger: string; actor: string | null; status: CheckStatus; version: string; report: Report } | null;
};

/** The editable part of a contract: what the editor sends to create or save one. */
export type Draft = {
  table: string; engine: string | null; description: string; owner: string; status: ContractStatus; schema: ContractColumn[]; expectations: Expectation[];
  freshness_sla: Sla | null; schedule: string | null; timezone: string; allow_additional_columns: boolean; consumers_manual: ManualConsumer[]; change_note: string;
};

export type VersionChange = { kind: string; severity: "major" | "minor" | "patch"; subject: string; detail: string };
export type VersionRow = { version: string; bump: "major" | "minor" | "patch"; author: string; created_at: number; note: string; changes: VersionChange[] };
export type CheckRow = { id: number; checked_at: number; trigger: string; actor: string | null; status: CheckStatus; version: string; summary: { breaking: number; drift: number; info: number }; violations: Violation[] };

type CiResult = Report & { id: number; summary: { breaking: number; drift: number; info: number }; failed: boolean };
export type CiResponse = {
  ok: boolean; exit_code: 0 | 1; fail_on: string; summary: { contracts: number; failing: number; compatible: number; drift: number; breaking: number };
  results: CiResult[]; text: string;
};

export const SEVERITY_TONE: Record<Severity, BadgeTone> = { breaking: "err", drift: "warn", info: "info" };
export const STATUS_TONE: Record<ContractStatus, BadgeTone> = { draft: "neutral", active: "ok", deprecated: "warn" };
export const BUMP_TONE: Record<string, BadgeTone> = { major: "err", minor: "info", patch: "neutral" };

export const COMMON_TYPES = ["VARCHAR", "INTEGER", "BIGINT", "DOUBLE", "DECIMAL(18,3)", "BOOLEAN", "DATE", "TIMESTAMP", "TIMESTAMP WITH TIME ZONE"];

export const DEFAULT_SCHEDULE = "0 6 * * *";

export function show(v: unknown): string {
  if (v === null || v === undefined || v === "") return "-";
  return typeof v === "string" ? v : JSON.stringify(v);
}

export function contractHref(fqn: string): string {
  return `/quality/contracts?table=${encodeURIComponent(fqn)}`;
}

export function toDraft(c: Contract): Draft {
  return {
    table: c.table, engine: c.engine, description: c.description, owner: c.owner, status: c.status, schema: c.schema, expectations: c.expectations,
    freshness_sla: c.freshness_sla, schedule: c.schedule, timezone: c.timezone, allow_additional_columns: c.allow_additional_columns,
    consumers_manual: c.consumers_manual, change_note: "",
  };
}
