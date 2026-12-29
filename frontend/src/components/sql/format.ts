// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { AiUsage, Alert, ParamMap, ParamValue } from "./types";

/** One line for what the document functions spent in a statement: "200 calls, 12 cached, 188 pages, 31,200 tokens, 3 errors". */
export function aiSummary(ai: AiUsage): string {
  const n = (v: number | undefined) => (v ?? 0).toLocaleString();
  const parts = [`${n(ai.calls)} ${ai.calls === 1 ? "call" : "calls"}`];
  if (ai.cache_hits) parts.push(`${n(ai.cache_hits)} cached`);
  if (ai.pages) parts.push(`${n(ai.pages)} ${ai.pages === 1 ? "page" : "pages"}`);
  if (ai.tokens_in || ai.tokens_out) parts.push(`${n((ai.tokens_in ?? 0) + (ai.tokens_out ?? 0))} tokens`);
  if (ai.errors) parts.push(`${n(ai.errors)} ${ai.errors === 1 ? "error" : "errors"}`);
  return parts.join(", ");
}

export function timeAgo(iso: string | null): string {
  if (!iso) return "Never";
  const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (s < 5) return "just now";
  if (s < 60) return `${s} seconds ago`;
  const units: [number, string][] = [[60, "minute"], [3600, "hour"], [86400, "day"], [86400 * 30, "month"], [86400 * 365, "year"]];
  let label = "minute", size = 60;
  for (const [n, name] of units) if (s >= n) { size = n; label = name; }
  const v = Math.floor(s / size);
  return `${v} ${label}${v === 1 ? "" : "s"} ago`;
}

export function fullDate(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" });
}

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${ms} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)} s`;
  return `${Math.floor(ms / 60_000)} m ${Math.round((ms % 60_000) / 1000)} s`;
}

/** An id the editor gives a statement it sends, so it can stop that statement with POST /api/sql/cancel. 32 hex characters; works outside secure contexts (no crypto.randomUUID). */
export function newRunId(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export function newQueryName(): string {
  const d = new Date();
  const p = (n: number) => String(n).padStart(2, "0");
  return `New Query ${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

// Mirrors the server's parameter scanner: :name markers outside quotes and comments, not part of :: casts.
const PARAM_TOKENS = /'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|\/\*[\s\S]*?\*\/|(?<![:\w)\]]):([A-Za-z_]\w*)/g;

export function detectParams(statement: string): string[] {
  const names: string[] = [];
  for (const m of statement.matchAll(PARAM_TOKENS)) if (m[1] && !names.includes(m[1])) names.push(m[1]);
  return names;
}

/** True while the widget has nothing the query could be run with. */
export function paramIsEmpty(p: ParamValue | undefined): boolean {
  if (!p) return true;
  if (p.type === "daterange") return !p.value.trim() || !(p.end ?? "").trim();
  if ((p.type === "dropdown" || p.type === "query") && p.multiple) return (p.values ?? []).length === 0;
  return !p.value.trim();
}

export function paramsFor(statement: string, all: ParamMap): ParamMap {
  const out: ParamMap = {};
  for (const n of detectParams(statement)) out[n] = all[n] ?? { type: "text", value: "" };
  return out;
}

/** The condition of an alert in one line: `sum(amount) > 4000`, or against a column of the result, `amount > column max(limit)`. */
export function describeCondition(a: Pick<Alert, "operator" | "column_name" | "aggregation" | "threshold" | "threshold_column" | "threshold_aggregation">): string {
  const named = (column: string, aggregation: string) => (aggregation === "first" ? column : `${aggregation}(${column})`);
  const col = named(a.column_name || "first column", a.aggregation);
  const symbol: Record<string, string> = { ">": ">", ">=": ">=", "<": "<", "<=": "<=", "==": "=", "!=": "!=" };
  if (a.operator === "is_null") return `${col} is null`;
  if (a.operator === "is_not_null") return `${col} is not null`;
  return `${col} ${symbol[a.operator]} ${a.threshold_column ? `column ${named(a.threshold_column, a.threshold_aggregation)}` : a.threshold}`;
}

/** The single workspace user; mirrors CURRENT_USER in the backend. */
export const CURRENT_USER = "me";
