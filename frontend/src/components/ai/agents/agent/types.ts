// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Types for the agents API (section 3 of the agents contract) and the pickers that feed the editor. */

export type ModelInfo = { alias: string; provider: string; tools: boolean };

export type AgentsStatus = {
  chat_ready: boolean;
  default_model: string | null;
  models: ModelInfo[];
  embeddings: { ready: boolean; options: { id: string; label: string; source: "gateway" | "ollama"; model: string }[] };
  setup: string[];
  /** The tracking server's address and this server's own MCP address (`url`, `mcp_url`) go only to workspace administrators. */
  mlflow: { running: boolean; url?: string };
  mcp_url?: string;
};

export type Catalog = {
  models: ModelInfo[];
  mcp: { server_id: string; server: string; enabled: boolean; tools: { name: string; description: string }[] }[];
  vyx: { id: string; name: string; description: string }[];
  vector: { name: string; description: string; status: string; row_count: number }[];
  skills: { name: string; description: string; version: number; tools: string[] }[];
  sql: { engines: string[]; default_engine: string };
};

export type McpToolRef = { server_id: string; tools: string[] | null };
export type SkillRef = { name: string; version: number | null };

export type AgentTools = { sql: { engine: string } | null; mcp: McpToolRef[]; vyx: string[]; vector: string[]; skills: SkillRef[] };
type AgentOutput = { type: "text" | "json"; schema: Record<string, unknown> | null };

/** What the editor edits. The same shape without `name` is what the run endpoint accepts as an unsaved draft. */
export type AgentConfig = {
  name: string; description: string; instructions: string; model: string; tools: AgentTools;
  output: AgentOutput; memory: boolean; max_steps: number; temperature: number | null; speed: "balanced" | "fast"; share_groups: boolean;
};

export type Agent = AgentConfig & {
  version: number; deployed: boolean; deployed_version: number | null; endpoint: string | null;
  created_at: string; updated_at: string; updated_by: string | null; last_run_at: string | null; run_count: number;
};

export type AgentVersion = { version: number; created_at: string; updated_by: string | null; summary: string };

type ToolKind = "sql" | "mcp" | "vyx" | "vector" | "skill";
type RunSource = "ui" | "invoke" | "eval";
export type RunStatus = "ok" | "error" | "stopped";
type RunUsage = { input_tokens: number; output_tokens: number; requests: number; cost: number | null };

export type RunRow = {
  run_id: string; agent: string; version: number; source: RunSource; status: RunStatus; input: string | null; output_text: string | null; model: string;
  started_at: string; duration_ms: number; input_tokens: number; output_tokens: number; requests: number; cost: number | null;
  trace_id: string | null; experiment_id: string | null; error: string | null; conversation_id: string | null; content_locked?: boolean;
};

export type Step = {
  index: number; kind: "model" | "tool"; tool?: string; tool_kind?: string; source?: string; args?: Record<string, unknown>; result?: string; error?: boolean;
  text?: string; input_tokens?: number; output_tokens?: number; duration_ms: number; started_at: string; content_locked?: boolean;
};

export type RunDetail = RunRow & { steps: Step[]; output: unknown };

export type ConversationRow = { id: string; title: string; updated_at: string; message_count: number; content_locked?: boolean };
export type Conversation = {
  id: string; agent: string; title: string; content_locked?: boolean;
  messages: { role: "user" | "assistant"; content: string; run_id: string | null; created_at: string }[];
};

export type RunEvent =
  | { type: "start"; run_id: string; conversation_id: string; model: string; agent_version: number }
  | { type: "text"; delta: string }
  | { type: "tool_call"; id: string; tool: string; kind: ToolKind; source: string; args: Record<string, unknown> }
  | { type: "tool_result"; id: string; tool: string; result: string; error: boolean; duration_ms: number }
  | { type: "usage"; input_tokens: number; output_tokens: number; requests: number }
  | { type: "final"; output: unknown; text: string }
  | { type: "done"; run_id: string; status: RunStatus; error: string | null; usage: RunUsage; trace_id: string | null; experiment_id: string | null; duration_ms: number };

/** One tool call in the live trace: the call, and its result once it arrives. */
type TraceTool = {
  id: string; tool: string; kind: ToolKind; source: string; args: Record<string, unknown>;
  result: { text: string; error: boolean; duration_ms: number } | null;
};

/** The items of an assistant turn in arrival order: streamed text and tool calls interleave. */
type TurnPart = { kind: "text"; text: string } | { kind: "tool"; call: TraceTool };

export type ChatTurn =
  | { role: "user"; text: string }
  | {
      role: "assistant"; parts: TurnPart[]; final: { output: unknown; text: string } | null; running: boolean; json: boolean;
      error: string | null; status: RunStatus | null; usage: RunUsage | null; traceExperiment: string | null; runId: string | null; durationMs: number | null;
    };
