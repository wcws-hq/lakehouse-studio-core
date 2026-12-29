// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Shapes and small helpers shared by the expectation suite components (the /quality page and the catalog Quality tab). */

export type ExpType = "not_null" | "unique" | "between" | "in_set" | "regex" | "length_between" | "mean_between" | "row_count_between" | "freshness" | "custom_sql";
export type Severity = "error" | "warn";

export type Expectation = {
  id: string;
  type: ExpType;
  column: string | null;
  params: Record<string, unknown>;
  severity: Severity;
  mostly: number | null;
  description: string;
};

export type Result = {
  id: string;
  type: ExpType;
  column: string | null;
  severity: Severity;
  success: boolean;
  unexpected_count: number | null;
  unexpected_percent: number | null;
  observed_value: string | number | null;
  observed_hidden?: boolean;
  error: string | null;
};

export type RunStatus = "passed" | "warning" | "failed" | "error";

export type Run = {
  id: string;
  suite_id: string;
  trigger: "manual" | "schedule" | "job";
  actor: string;
  status: RunStatus;
  success: boolean;
  started_at: number;
  finished_at: number;
  duration_ms: number;
  evaluated: number;
  failed: number;
  error_failed: number;
  rows_checked: number;
  total_rows: number | null;
  sampled: boolean;
  governed: boolean;
  results: Result[];
  error: string | null;
  pass_rate: number | null;
  values_hidden: boolean;
};

export type Suite = {
  id: string;
  name: string;
  description: string;
  engine: string;
  table_fqn: string;
  expectations: Expectation[];
  sample_rows: number | null;
  cron: string | null;
  timezone: string;
  paused: boolean;
  notify: boolean;
  owner: string;
  created_at: number;
  updated_at: number;
  next_run_at: number | null;
  latest: Run | null;
  restricted: boolean;
  can_manage: boolean;
};

export type SuiteBody = {
  name: string;
  description: string;
  expectations: Expectation[];
  sample_rows: number | null;
  cron: string | null;
  timezone: string;
  paused: boolean;
  notify: boolean;
};

export type Proposal = { column: string | null; type: ExpType; rationale: string; expectation: Expectation };

export const TYPE_LABEL: Record<ExpType, string> = {
  not_null: "Not null",
  unique: "Unique",
  between: "Between",
  in_set: "In set",
  regex: "Matches pattern",
  length_between: "Length between",
  mean_between: "Mean between",
  row_count_between: "Row count between",
  freshness: "Freshness",
  custom_sql: "Custom SQL",
};

export const TYPE_HINT: Record<ExpType, string> = {
  not_null: "No row has a null in the column.",
  unique: "No value appears more than once.",
  between: "Every value lies between a minimum and a maximum.",
  in_set: "Every value is one of the listed values.",
  regex: "Every value contains a match of a regular expression.",
  length_between: "Every text value has a length within bounds.",
  mean_between: "The average of the column lies within bounds.",
  row_count_between: "The table has a number of rows within bounds.",
  freshness: "The newest value of a date or timestamp column is recent enough.",
  custom_sql: "A SELECT that returns the violating rows; the check passes when it returns none.",
};

/** Checks that judge individual rows: they accept `mostly` and can show failing rows. */
export const ROW_LEVEL: ExpType[] = ["not_null", "unique", "between", "in_set", "regex", "length_between"];
export const NO_COLUMN: ExpType[] = ["row_count_between", "custom_sql"];
export function describe(e: Pick<Expectation, "type" | "column" | "params">): string {
  const p = e.params;
  const lo = p.min as number | undefined, hi = p.max as number | undefined;
  const range = [lo !== undefined && lo !== null ? `${p.strict_min ? ">" : ">="} ${lo}` : "", hi !== undefined && hi !== null ? `${p.strict_max ? "<" : "<="} ${hi}` : ""].filter(Boolean).join(" and ");
  switch (e.type) {
    case "not_null": return `${e.column} has no nulls`;
    case "unique": return `${e.column} is unique`;
    case "between": return `${e.column} ${range}`;
    case "mean_between": return `Mean of ${e.column} ${range}`;
    case "length_between": return `Length of ${e.column} ${range}`;
    case "row_count_between": return `Row count ${range}`;
    case "in_set": return `${e.column} is one of ${(p.values as unknown[] | undefined)?.length ?? 0} values`;
    case "regex": return `${e.column} matches ${String(p.pattern ?? "")}`;
    case "freshness": return `${e.column} is newer than ${typeof p.max_age_hours === "number" ? p.max_age_hours : ""} hours`;
    case "custom_sql": return "Custom SQL returns no rows";
  }
}

/** Short explanation of a result for the results table (never contains cell values). */
export function resultNote(r: Result, sampled: boolean): string {
  if (r.error) return r.error;
  if (r.success) return r.observed_value !== null && r.observed_value !== undefined ? `Observed ${r.observed_value}` : "";
  const bits: string[] = [];
  if (r.unexpected_count !== null && r.unexpected_count !== undefined) bits.push(`${r.unexpected_count.toLocaleString()} ${r.type === "custom_sql" ? "violating rows" : sampled ? "unexpected in the sample" : "unexpected"}`);
  if (r.unexpected_percent !== null && r.unexpected_percent !== undefined) bits.push(`${r.unexpected_percent.toFixed(1)}%`);
  if (r.observed_value !== null && r.observed_value !== undefined) bits.push(`observed ${r.observed_value}`);
  return bits.join(", ");
}

export const CRON_PRESETS: { value: string; label: string }[] = [
  { value: "", label: "No schedule" },
  { value: "0 * * * *", label: "Every hour" },
  { value: "0 6 * * *", label: "Every day at 06:00" },
  { value: "0 6 * * 1", label: "Every Monday at 06:00" },
  { value: "custom", label: "Custom cron expression" },
];

/** "1 check", "11 checks". */
export function checksLabel(n: number): string {
  return `${n} ${n === 1 ? "check" : "checks"}`;
}

export function statusLabel(s: string): string {
  return s === "passed" ? "Passing" : s === "failed" ? "Failing" : s === "warning" ? "Warnings" : s === "error" ? "Could not run" : s === "not run" ? "Not run" : s;
}
