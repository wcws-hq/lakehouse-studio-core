// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type McpTransport = "http" | "sse" | "stdio";
export type McpAuthType = "none" | "bearer" | "header";
export type McpStatus = "connected" | "error" | "disabled" | "unknown";

export type McpTool = { name: string; description: string; input_schema: Record<string, unknown>; allowed: boolean };

export type McpServer = {
  id: string; name: string; description: string;
  transport: McpTransport;
  url: string | null; command: string | null; args: string[]; env_keys: string[];
  auth_type: McpAuthType; auth_header_name: string | null; has_secret: boolean;
  enabled: boolean;
  allowed_tools: string[] | null;
  status: McpStatus; error: string | null; last_checked: string | null; latency_ms: number | null;
  tools: McpTool[];
  created_at: string; updated_at: string;
};

export type McpCallResult = {
  ok: boolean; is_error: boolean;
  content: ({ type: "text"; text: string } | { type: string; [k: string]: unknown })[];
  structured: unknown; duration_ms: number; error: string | null;
};

export type HostedMcp = {
  url: string; transport: string; auth: string; token_page: string;
  tools: { name: string; description: string; input_schema: Record<string, unknown> }[];
  prompts: { name: string; description: string }[];
  snippets: { claude_code: string; cursor: string; python: string };
};

export const TRANSPORT_LABEL: Record<McpTransport, string> = { http: "Streamable HTTP", sse: "SSE", stdio: "stdio" };
export const TRANSPORT_TONE: Record<McpTransport, "cyan" | "violet" | "neutral"> = { http: "cyan", sse: "violet", stdio: "neutral" };

export const mcpHref = (id: string) => `/ai-gateway/mcps/${encodeURIComponent(id)}`;
