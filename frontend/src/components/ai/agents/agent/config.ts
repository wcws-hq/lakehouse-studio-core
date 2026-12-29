// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { scriptApi } from "@/components/env/envStore";
import type { Agent, AgentConfig, AgentTools, Catalog, ModelInfo, RunStatus } from "./types";

export const agentPath = (name: string) => `/api/agents/${encodeURIComponent(name)}`;
export const agentHref = (name: string) => `/ai-gateway/agents/${encodeURIComponent(name)}`;
export const AGENTS_TAB_HREF = "/ai-gateway?tab=agents";
export const traceHref = (experimentId: string) => `/experiments/${encodeURIComponent(experimentId)}?tab=traces`;

const EMPTY_TOOLS: AgentTools = { sql: null, mcp: [], vyx: [], vector: [], skills: [] };

export function emptyConfig(engine: string | null): AgentConfig {
  return {
    name: "", description: "", instructions: "", model: "auto",
    tools: { ...EMPTY_TOOLS, sql: engine ? { engine } : null },
    output: { type: "text", schema: null }, memory: false, max_steps: 10, temperature: null, speed: "balanced", share_groups: false,
  };
}

/** The editable part of an agent as returned by the API. */
export function agentConfig(a: Agent): AgentConfig {
  return {
    name: a.name, description: a.description, instructions: a.instructions, model: a.model, tools: a.tools,
    output: a.output, memory: a.memory, max_steps: a.max_steps, temperature: a.temperature, speed: a.speed ?? "balanced", share_groups: a.share_groups ?? false,
  };
}

/** How many tool sources an agent has switched on: SQL, each MCP server, Vyx space, vector index and skill. */
export function toolCount(t: AgentTools): number {
  return (t.sql ? 1 : 0) + t.mcp.length + t.vyx.length + t.vector.length + t.skills.length;
}

export const modelLabel = (model: string) => (model === "auto" ? "Routed (auto)" : model);

/** True when the chosen model is known not to support function calling. Routed models are decided by the gateway, so they are not checked. */
export function lacksToolSupport(model: string, tools: AgentTools, models: ModelInfo[]): boolean {
  if (model === "auto" || toolCount(tools) === 0) return false;
  return models.find((m) => m.alias === model)?.tools === false;
}

export const TOOLS_WARNING = "This model does not support tools, so the agent cannot call the tools it has. Pick a model with tool support or remove the tools.";

/** Parse the JSON schema text. Empty text means "any JSON object" and is stored as null. */
export function parseSchema(text: string): { schema: Record<string, unknown> | null } | { error: string } {
  if (!text.trim()) return { schema: null };
  let v: unknown;
  try { v = JSON.parse(text); } catch (e) { return { error: `Not valid JSON: ${(e as Error).message}` }; }
  if (!v || typeof v !== "object" || Array.isArray(v)) return { error: "A JSON schema must be a JSON object." };
  return { schema: v as Record<string, unknown> };
}

export const schemaText = (c: { output: AgentConfig["output"] }) => (c.output.schema ? JSON.stringify(c.output.schema, null, 2) : "");

/** Names of catalog entries a saved config still points at but that no longer exist. */
export function missingRefs(t: AgentTools, c: Catalog) {
  return {
    mcp: t.mcp.filter((m) => !c.mcp.some((s) => s.server_id === m.server_id)).map((m) => m.server_id),
    vyx: t.vyx.filter((id) => !c.vyx.some((g) => g.id === id)),
    vector: t.vector.filter((n) => !c.vector.some((v) => v.name === n)),
    skills: t.skills.filter((s) => !c.skills.some((k) => k.name === s.name)).map((s) => s.name),
  };
}

export const statusTone = (s: RunStatus) => (s === "ok" ? "ok" : s === "error" ? "err" : "warn") as "ok" | "err" | "warn";
export const statusLabel = (s: RunStatus) => (s === "ok" ? "Succeeded" : s === "error" ? "Failed" : "Stopped");

export const fmtCost = (c: number | null | undefined) => (c == null ? "-" : `$${c > 0 && c < 0.01 ? c.toFixed(4) : c.toFixed(2)}`);
export const fmtTokens = (n: number) => n.toLocaleString("en-US");

export const jsonText = (v: unknown) => (typeof v === "string" ? v : JSON.stringify(v, null, 2));

export function invokeSnippets(name: string, endpoint: string): { curl: string; python: string } {
  const url = `${scriptApi()}${endpoint}`;
  return {
    curl: `curl -X POST "${url}" \\\n  -H "Authorization: Bearer <YOUR_TOKEN>" \\\n  -H "Content-Type: application/json" \\\n  -d '{"input": "Your question here"}'`,
    python: `import requests\n\nresp = requests.post(\n    "${url}",\n    headers={"Authorization": "Bearer <YOUR_TOKEN>"},\n    json={"input": "Your question here"},\n)\nresp.raise_for_status()\nprint(resp.json()["text"])  # agent: ${name}`,
  };
}

/** JSON with sorted keys, so two configs compare equal whatever order the server and the editor built their objects in. */
export function canon(v: unknown): string {
  return JSON.stringify(v, (_, x) => (x && typeof x === "object" && !Array.isArray(x) ? Object.fromEntries(Object.entries(x).sort(([a], [b]) => a.localeCompare(b))) : x));
}

/** The body of a PUT or of an unsaved draft sent to the run endpoint: the config without its name. */
export function withoutName(c: AgentConfig): Omit<AgentConfig, "name"> {
  return { description: c.description, instructions: c.instructions, model: c.model, tools: c.tools, output: c.output, memory: c.memory, max_steps: c.max_steps, temperature: c.temperature, speed: c.speed, share_groups: c.share_groups };
}
