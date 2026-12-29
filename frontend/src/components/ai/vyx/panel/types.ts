// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** What the SQL editor gives the Vyx panel. Implemented by the editor shell in components/sql. */
export type VyxEditorBridge = {
  /** Changes when the active tab changes. */
  tabId: string;
  queryId: string | null;
  queryName: string;
  engine: string;
  schema: string;
  limit: number;
  /** Selected text, or the whole editor. */
  getSql(): string;
  /** True while text is selected in the editor. */
  hasSelection(): boolean;
  getFullSql(): string;
  /**
   * Replaces the active editor text (diff highlight against the previous text unless highlight is false).
   * With `target`, only that exact text is replaced (the selection or statement the model was given), so the rest of the editor survives.
   */
  writeSql(sql: string, opts?: { highlight?: boolean; target?: string }): void;
  /** Inserts at the cursor. */
  insertSql(sql: string): void;
  /** Runs on the tab's engine through the editor's execute path; results land in the Output panel. Source "Vyx". */
  run(sql?: string): Promise<RunOutcome>;
  lastResult(): EditorResult | null;
  tables(): { qualified: string; columns: string[] }[];
  /** Saved queries of the workspace, for @mentions and /findQueries. */
  queries(): { id: string; name: string; statement: string }[];
  openQuery(id: string): void;
};

export type RunOutcome =
  | { ok: true; columns: string[]; rows: unknown[][]; rowCount: number; truncated: boolean; durationMs: number }
  /** `notRun`: the statement never reached the engine (missing parameter values, no compute chosen), so asking the model for a fix cannot help. */
  | { ok: false; error: string; status?: number; notRun?: boolean };

export type EditorResult = { columns: string[]; rows: unknown[][]; rowCount: number; truncated: boolean; error: string | null };

export type TurnMode = "auto" | "sql" | "explain" | "fix" | "optimize" | "comment" | "diagnose";

type Statement = { text: string; kind: string; write: boolean };

/** How a permission request ended. "pending" only exists while the card waits for the user. */
export type Decision =
  | "pending"
  | "allow_once"
  | "allow_chat"
  | "allow_readonly"
  | "auto_chat"
  | "auto_readonly"
  | "auto_turn"
  | "declined"
  | "refused"
  | "cancelled"
  | "expired";

export type StopReason = "user" | "max_attempts" | "repeated" | "governance" | "refused" | "declined" | "error" | "tab_changed" | "no_sql";

/**
 * Persisted chat transcript. The server stores these objects as opaque JSON; this file is the schema.
 * Every message has an id and `ts` (epoch milliseconds).
 */
export type PanelMessage = { id: string; ts: number } & (
  | { type: "user"; text: string; mode: TurnMode; mentions: string[]; attached: ("query" | "results")[]; side?: boolean }
  | { type: "assistant"; text: string; sql: string | null; model: string | null; tables: string[]; side?: boolean }
  | { type: "error"; text: string; setup: boolean }
  | { type: "editor_write"; sql: string; previous: string; /** The whole editor text right after the write; chats saved before this field existed lack it. */ after?: string; undone: boolean }
  | { type: "permission_request"; sql: string; kind: "read" | "write"; statements: Statement[]; decision: Decision; note: string | null }
  | { type: "run_result"; sql: string; columns: string[]; rowCount: number; truncated: boolean; durationMs: number; text: string }
  | { type: "run_error"; sql: string; error: string; status: number | null }
  | { type: "fix_attempt"; attempt: number; max: number; sql: string; error: string; reason: string | null; explanation: string }
  | { type: "done"; text: string }
  | { type: "stopped"; reason: StopReason; text: string }
  | { type: "search_results"; kind: "tables" | "queries"; term: string; items: SearchItem[] }
);

/** One hit of /findTables or /findQueries. `id` is the saved query id (null for tables, whose label is the qualified name). */
type SearchItem = { label: string; hint: string; id: string | null };

/** A request from the editor (a quick action, Diagnose error) for the panel to send. */
export type PanelRequest = { id: number; text: string; mode: TurnMode; attached: Attachments };


export type PanelSettings = { allow_all?: boolean };

export type ChatContext = { query_id: string | null; tab_name: string };

export type ChatSummary = {
  id: string;
  title: string;
  created_at: number | string;
  updated_at: number | string;
  context: ChatContext | null;
  message_count: number;
  last_snippet: string | null;
};

export type Chat = {
  id: string;
  title: string;
  created_at: number | string;
  updated_at: number | string;
  context: ChatContext | null;
  messages: PanelMessage[];
  settings: PanelSettings;
};

export type TurnFinal = {
  type: "final";
  language: "sql" | "python";
  text: string;
  sql: string | null;
  code: string | null;
  explanation: string;
  reason: string | null;
  valid: boolean;
  validation_error: string | null;
  kind: "read" | "write" | null;
  statements: Statement[];
  refused: boolean;
  refusal: string | null;
  model: string;
  tables: string[];
};

export type TurnEvent =
  | { type: "token"; text: string }
  | { type: "status"; message: string }
  | TurnFinal
  | { type: "error"; status: number; message: string; setup: boolean };

export type ClassifyResult = {
  kind: "read" | "write";
  statements: Statement[];
  parse_ok: boolean;
  refused: boolean;
  refusal: string | null;
};

export type Attachments = { query: boolean; results: boolean };
