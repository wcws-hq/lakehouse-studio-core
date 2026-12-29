// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ChatUsage } from "../types";

/** Generation settings. A missing key is "off": it is not sent and the model's own default applies. */
export type Params = {
  temperature?: number; top_p?: number; top_k?: number; max_tokens?: number; stop?: string[];
  frequency_penalty?: number; presence_penalty?: number; seed?: number;
};
export type ParamKey = keyof Params;

export type FunctionDef = { name: string; description: string; parameters: Record<string, unknown> };
export type ToolRef = { kind: "builtin"; name: string } | { kind: "function"; definition: FunctionDef };
export type ToolCall = { id: string; type: "function"; function: { name: string; arguments: string } };

export type PanelConfig = { model: string; system_prompt: string; params: Params; tools: ToolRef[] };
export type Config = { panels: PanelConfig[]; sync: boolean };

export type PMessage = {
  id: string; turn: number; panel: number; role: "user" | "assistant" | "tool"; content: string; model: string | null; usage: ChatUsage | null;
  error: string | null; tool_calls: ToolCall[] | null; tool_call_id: string | null; created_at: string;
};

export type SavedConversation = { id: string; title: string; models: string[]; created_at: string; updated_at: string };
export type LoadedConversation = { id: string; title: string; config: Config; messages: PMessage[] };

export type ModelEntry = {
  alias: string; provider: string; provider_kind: string; provider_label: string; upstream: string; tools: boolean;
  input_cost_per_million: number | null; output_cost_per_million: number | null;
};
/** `group` is "Built in", "MCP: <server>", "Agents" or "Skills"; tools without one are built in. */
export type BuiltinTool = { name: string; description: string; parameters: Record<string, unknown>; group?: string };
export type ModelCatalog = { items: ModelEntry[]; default_model: string | null; tools: BuiltinTool[] };

export type StreamEvent =
  | { type: "start"; turn: number; title: string }
  | { type: "route"; panel: number; used: string }
  | { type: "delta"; panel: number; text: string }
  | { type: "message"; panel: number; message: PMessage }
  | { type: "done"; panel: number; error: string | null };

export const MAX_PANELS = 5;
export const MAX_TOOLS = 20;
export const DEFAULT_MAX_TOKENS = 5000;

export function newPanel(model: string): PanelConfig {
  return { model, system_prompt: "", params: { max_tokens: DEFAULT_MAX_TOKENS }, tools: [] };
}

export const toolName = (t: ToolRef) => (t.kind === "builtin" ? t.name : t.definition.name);
export const BUILTIN_GROUP = "Built in";
export const toolGroup = (t: BuiltinTool) => t.group ?? BUILTIN_GROUP;

/** Tool calls of the panel's last assistant message that nobody answered yet. */
export function pendingCalls(messages: PMessage[]): ToolCall[] {
  const last = [...messages].reverse().find((m) => m.role === "assistant");
  if (!last?.tool_calls) return [];
  const answered = new Set(messages.filter((m) => m.role === "tool").map((m) => m.tool_call_id));
  return last.tool_calls.filter((c) => !answered.has(c.id));
}
