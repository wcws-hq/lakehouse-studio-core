// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ChatSummary, EditorResult, PanelMessage, RunOutcome, TurnMode } from "./types";

const MAX_ROWS_SENT = 25;
const HISTORY_TURNS = 8;
export const DEFAULT_MAX_ATTEMPTS = 5;
export const ATTEMPT_CHOICES = [1, 2, 3, 5, 8, 10];

/** How a command runs: `turn` asks the model, `local` edits the editor itself, `search` looks through tables or saved queries, `side` asks a read-only question. */
type CommandKind = "turn" | "local" | "search" | "side";
export type Command = { name: string; kind: CommandKind; mode: TurnMode; description: string; usage?: string; fallback: string };

/** Slash commands. `fallback` is the request sent when the user types the command without text. */
export const COMMANDS: Command[] = [
  { name: "explain", kind: "turn", mode: "explain", description: "Explain the query in the editor", fallback: "Explain the query in the editor." },
  { name: "findTables", kind: "search", mode: "explain", usage: "<search term>", description: "Find relevant tables", fallback: "" },
  { name: "findQueries", kind: "search", mode: "explain", usage: "<search term>", description: "Find relevant saved queries", fallback: "" },
  { name: "fix", kind: "turn", mode: "fix", description: "Fix the error of the last run", fallback: "Fix the error in the query in the editor." },
  { name: "optimize", kind: "turn", mode: "optimize", description: "Rewrite the query to run faster", fallback: "Optimize the query in the editor." },
  { name: "doc", kind: "turn", mode: "comment", description: "Add comments to the query", fallback: "Add comments to the query in the editor." },
  { name: "prettify", kind: "local", mode: "explain", description: "Reformat the query in the editor", fallback: "" },
  { name: "fixQueryParameters", kind: "local", mode: "explain", description: "Replace {{param}} with :param syntax", fallback: "" },
  { name: "tests", kind: "turn", mode: "explain", description: "Write SQL checks for the query", fallback: "Write SQL checks that test the query in the editor: its row counts, nulls in key columns, duplicate keys and value ranges. Give each check as its own SQL block." },
  { name: "generate", kind: "turn", mode: "sql", description: "Write a new query from a description", fallback: "" },
  { name: "btw", kind: "side", mode: "explain", usage: "<question>", description: "Ask a read-only side question without interrupting the current run", fallback: "" },
];

/** Splits "/fix the join" into its command and the remaining text. Returns null when the text does not start with a known command. */
export function parseCommand(text: string): { command: Command; rest: string } | null {
  const m = /^\/([a-z]+)(?:\s+([\s\S]*))?$/i.exec(text.trimStart());
  if (!m) return null;
  const command = COMMANDS.find((c) => c.name.toLowerCase() === m[1].toLowerCase());
  return command ? { command, rest: (m[2] ?? "").trim() } : null;
}

export type Token = { kind: "@" | "/"; query: string; start: number; end: number };

/** The "@table", `@"saved query"` or leading "/command" word the caret is inside of, if any. */
export function activeToken(text: string, caret: number): Token | null {
  const before = text.slice(0, caret);
  const quoted = /(^|\s)@"([^"\n]*)$/.exec(before);
  if (quoted) return { kind: "@", query: quoted[2], start: caret - quoted[2].length - 2, end: caret };
  const at = /(^|\s)@([\w.]*)$/.exec(before);
  if (at) return { kind: "@", query: at[2], start: caret - at[2].length - 1, end: caret };
  const slash = /^\s*\/([a-z]*)$/i.exec(before);
  if (slash) return { kind: "/", query: slash[1], start: before.indexOf("/"), end: caret };
  return null;
}

/** Tables named as "@schema.table" in the text, as the qualified names the backend expects. */
export function mentionsIn(text: string, tables: { qualified: string }[]): string[] {
  const found: string[] = [];
  for (const t of tables) {
    const re = new RegExp(`(^|\\s)@${t.qualified.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?![\\w.])`);
    if (re.test(text)) found.push(t.qualified);
  }
  return found;
}

/** Saved queries named as `@"name"` in the text. */
export function queryMentionsIn<Q extends { name: string }>(text: string, queries: Q[]): Q[] {
  const names = new Set([...text.matchAll(/(^|\s)@"([^"\n]+)"/g)].map((m) => m[2]));
  return queries.filter((q) => names.has(q.name));
}

/** Replaces {{name}} markers outside strings and comments with :name, the parameter syntax of the editor. */
export function fixQueryParameters(sql: string): { sql: string; count: number } {
  let count = 0;
  const out = sql.replace(/'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|\/\*[\s\S]*?\*\/|\{\{\s*([A-Za-z_]\w*)\s*\}\}/g, (m, name: string | undefined) => {
    if (!name) return m;
    count += 1;
    return `:${name}`;
  });
  return { sql: out, count };
}

/** SQL with comments, case, spacing and the trailing semicolon removed: two attempts with the same key are the same attempt. */
export function sqlKey(sql: string): string {
  return sql.replace(/\/\*[\s\S]*?\*\//g, " ").replace(/--[^\n]*/g, " ").replace(/\s+/g, " ").trim().replace(/;+$/, "").trim().toLowerCase();
}

/** Last result as /api/vyx/editor/turn takes it: at most 25 rows. */
export type ResultPayload = { columns: string[]; rows: unknown[][]; row_count: number; truncated: boolean; error: string | null };

export function lastResultPayload(r: EditorResult | null): ResultPayload | null {
  if (!r) return null;
  return { columns: r.columns, rows: r.rows.slice(0, MAX_ROWS_SENT), row_count: r.rowCount, truncated: r.truncated || r.rows.length > MAX_ROWS_SENT, error: r.error };
}

/** The last few chat turns as the backend wants them. Only what the user and the assistant said, not cards. */
export function historyPayload(messages: PanelMessage[]): { role: "user" | "assistant"; content: string }[] {
  const out: { role: "user" | "assistant"; content: string }[] = [];
  for (const m of messages) {
    if (m.type === "user") out.push({ role: "user", content: m.text });
    else if (m.type === "assistant" && m.text.trim()) out.push({ role: "assistant", content: m.text });
  }
  return out.slice(-HISTORY_TURNS);
}

function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.max(0, Math.round(ms))} ms`;
  const s = ms / 1000;
  return s < 60 ? `${s.toFixed(s < 10 ? 2 : 1)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
}

const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

export function runSummary(r: Extract<RunOutcome, { ok: true }>): string {
  const rows = r.rowCount === 0 ? "returned no rows" : `returned ${plural(r.rowCount, "row")} across ${plural(r.columns.length, "column")}`;
  return `The query ${rows} in ${formatDuration(r.durationMs)}.${r.truncated ? " The row limit was reached, so the output shows only part of the result." : ""} The full output is in the Output panel.`;
}

/** Epoch milliseconds from a server timestamp: ISO text, epoch seconds or epoch milliseconds. */
function toMs(v: number | string): number {
  if (typeof v === "number") return v < 1e12 ? v * 1000 : v;
  const n = Date.parse(v);
  return Number.isNaN(n) ? 0 : n;
}

export function relativeTime(v: number | string, now = Date.now()): string {
  const s = Math.max(0, Math.round((now - toMs(v)) / 1000));
  if (s < 60) return "just now";
  const units: [number, string][] = [[60, "minute"], [3600, "hour"], [86400, "day"], [604800, "week"], [2592000, "month"], [31536000, "year"]];
  let size = 60, label = "minute";
  for (const [n, name] of units) if (s >= n) { size = n; label = name; }
  const k = Math.floor(s / size);
  return `${k} ${label}${k === 1 ? "" : "s"} ago`;
}

type ChatGroup = { label: "Today" | "Yesterday" | "Previous 7 days" | "Older"; items: ChatSummary[] };

/** Buckets chats by calendar day, newest first inside each bucket. Empty buckets are dropped. */
export function groupChats(items: ChatSummary[], now = Date.now()): ChatGroup[] {
  const day = new Date(now);
  day.setHours(0, 0, 0, 0);
  const today = day.getTime();
  const DAY = 86400000;
  const groups: ChatGroup[] = [
    { label: "Today", items: [] }, { label: "Yesterday", items: [] }, { label: "Previous 7 days", items: [] }, { label: "Older", items: [] },
  ];
  for (const c of [...items].sort((a, b) => toMs(b.updated_at) - toMs(a.updated_at))) {
    const t = toMs(c.updated_at);
    const i = t >= today ? 0 : t >= today - DAY ? 1 : t >= today - 7 * DAY ? 2 : 3;
    groups[i].items.push(c);
  }
  return groups.filter((g) => g.items.length);
}

/** True for the language tags models put on SQL fences. */
export function isSqlLanguage(lang: string | null): boolean {
  return !!lang && /^(sql|postgresql|duckdb|spark|sparksql|databricks|mysql|tsql|trino|sqlite)$/i.test(lang);
}

let counter = 0;
export function newId(): string {
  counter += 1;
  return `${Date.now().toString(36)}${counter.toString(36)}${Math.random().toString(36).slice(2, 6)}`;
}
