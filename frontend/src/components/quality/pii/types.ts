// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

type EntityInfo = { id: string; label: string; tag: string; mask: string; mask_note: string; validated: boolean; default: boolean };

export type Options = {
  entities: EntityInfo[];
  defaults: { entities: string[]; threshold: number; sample_size: number; ratio: number; max_columns: number };
  limits: { max_sample_size: number; max_columns: number; value_cap: number; certain_hits: number };
};

type Band = "high" | "medium" | "low";

/** Counts are null for a caller a data policy applies to (`stats_hidden`). */
export type Finding = {
  column: string; entity: string; hit_count: number | null; sample_size: number | null; max_score: number | null; avg_score: number | null; classified: boolean; band: Band;
};

type TagSuggestion = { column: string; entity: string; tag_key: string; tag_value: string; applied: boolean };
type MaskSuggestion = {
  entity: string; tag_key: string; mask_kind: string; why: string; columns: string[];
  existing: { id: string; name: string; enabled: boolean; scope: "tag" | "column"; kind: string } | null;
};

export type ScanSummary = {
  id: number; fqn: string; status: "running" | "success" | "failed"; trigger: "manual" | "schedule"; run_by: string | null; started_at: number; finished_at: number | null;
  entities: string[]; threshold: number; ratio: number; sample_size: number; rows_sampled: number | null; columns_scanned: number; classified: number; error: string | null;
};

export type ScanDetail = ScanSummary & {
  governed: boolean; stats_hidden: boolean; findings: Finding[]; columns: { name: string; type: string; values: number | null }[];
  columns_skipped: { name: string; type: string; reason: string }[];
  diff: { previous_id: number; new: { column: string; entity: string; new_column: boolean }[]; gone: { column: string; entity: string; gone_column: boolean }[] } | null;
  suggestions: { tags: TagSuggestion[]; masks: MaskSuggestion[]; policies_link: string };
};

export type Config = {
  fqn: string; engine: string; entities: string[]; threshold: number; sample_size: number; ratio: number; max_columns: number;
  cron: string | null; timezone: string; enabled: boolean; next_run_at: number | null;
};

export type TableState = {
  table: string; config: Config | null; latest: ScanDetail | null; running: number | null; last_error: string | null; tags: Record<string, Record<string, string>>;
};

export const bandTone = (b: string): "err" | "warn" | "info" => (b === "high" ? "err" : b === "medium" ? "warn" : "info");

export const entityLabel = (opts: Options | null, id: string): string => opts?.entities.find((e) => e.id === id)?.label ?? id;

export const qualityLink = (path: string, table: string): string => `${path}?table=${encodeURIComponent(table)}`;

export type ErasureStep = {
  table: string; kind: string; columns: string[]; action: "null" | "delete"; statements: string[]; status: "erased" | "incomplete" | "failed" | "skipped" | "no_matches";
  reason: string; rows_before: number | null; rows_after: number | null; rows_affected: number | null;
};

type PurgeEntry = { at: number; by: string; expire_log?: boolean; tables: { table: string; files: number | null; log_versions: number | null; error: string }[] };

export type Certificate = {
  id: string; created_at: number; requested_by: string; reason: string; tag_key: string | null; case_insensitive: boolean; tables: ErasureStep[];
  algorithm: string; status: "complete" | "partial"; purges: PurgeEntry[];
};

export type PlanTable = {
  table: string; kind: string; engine: string; columns: string[]; action: "null" | "delete"; eligible: boolean; reason: string; statements: string[]; notes: string[];
  matches?: number | null; by_column?: Record<string, number>;
};
