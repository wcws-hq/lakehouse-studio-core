// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { VyxMessage as BaseMessage, VyxSpace as BaseSpace } from "../types";

export type { VyxColumn, VyxExample, VyxConversation, ExampleParam, SqlExpression, JoinSpec } from "../types";

export type Certification = "" | "certified" | "deprecated";

/** A Vyx space as the Vyx endpoints return it, with sharing, tagging and activity fields. */
export type VyxSpace = BaseSpace & {
  tags: string[];
  certification: Certification;
  domain: string;
  conversation_count: number;
  viewed_at: string | null;
  /** The signed-in user's permission level, or null when they have none. */
  access: "CAN_VIEW" | "CAN_RUN" | "CAN_EDIT" | "CAN_MANAGE" | null;
  shared_with_me: boolean;
};

export type VyxMessage = BaseMessage & {
  review: "requested" | "reviewed" | null;
  /** A clarification is the model asking the user something instead of answering; the user's reply continues the same chat. A confirmation is a statement that
   *  changes data, saved unrun because the AI governance policy asks a person to confirm it. */
  kind: "answer" | "clarification" | "confirmation";
  suggestions: string[] | null;
  /** The answer came straight from a certified example query. */
  trusted: boolean;
  trusted_example: { index: number; question: string } | null;
};

export type TableDetail = {
  schema: string; name: string; engine: string;
  columns: { name: string; type: string }[];
  sample: { columns: string[]; rows: unknown[][] };
};

export type MonitorRow = {
  id: string | null; conversation_id: string; question: string; type: "normal" | "benchmark";
  rating: "positive" | "negative" | null; review: "requested" | "reviewed" | null; comment: string | null; user: string;
  status: "pending" | "failed" | "completed"; created_at: string; updated_at: string; content_locked?: boolean;
};
export type MonitorCounts = { total: number; users: number; up: number; down: number };
export type Monitoring = { start: string; end: string; summary: MonitorCounts; previous: MonitorCounts; users: string[]; items: MonitorRow[]; truncated: boolean };

export type Benchmark = { id: string; space_id: string; question: string; sql: string | null; note: string; created_at: string };
export type ResultPreview = { columns: string[]; rows: unknown[][]; row_count: number };
export type BenchResult = {
  id: string; run_id: string; benchmark_id: string | null; question: string; expected_sql: string | null; generated_sql: string | null;
  verdict: "correct" | "incorrect" | "manual" | "error"; detail: string; message_id: string | null;
  expected_preview: ResultPreview | null; generated_preview: ResultPreview | null;
};
export type BenchRun = {
  id: string; space_id: string; name: string; status: "running" | "completed" | "failed"; total: number; done: number; created_by: string;
  created_at: string; updated_at: string; results: BenchResult[]; correct: number; graded: number; accuracy: number | null;
};

/** Relative time such as "4 months ago". */
export function ago(iso: string | null | undefined): string {
  if (!iso) return "";
  const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (s < 60) return "just now";
  const units: [number, string][] = [[60, "minute"], [3600, "hour"], [86400, "day"], [2592000, "month"], [31536000, "year"]];
  let size = 60, label = "minute";
  for (const [n, name] of units) if (s >= n) { size = n; label = name; }
  const v = Math.floor(s / size);
  return `${v} ${label}${v === 1 ? "" : "s"} ago`;
}

export const tableKey = (schema: string, name: string) => `${schema}.${name}`;
