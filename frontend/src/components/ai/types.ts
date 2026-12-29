// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type GatewayStatus = {
  state: "stopped" | "starting" | "running" | "error";
  error: string | null;
  pid: number | null;
  host: string;
  port: number;
  base_url: string;
  started_at: number | null;
  stale_config: boolean;
  config_path: string;
  version: string;
};

type OllamaModel = { name: string; size: number | null; parameter_size: string | null; family: string | null; embedding_only: boolean };
type OllamaStatus = { running: boolean; url: string; models: OllamaModel[] };

export type RegistryField = {
  name: string; label: string; type: "text" | "password" | "textarea" | "select" | "url"; required: boolean; secret: boolean; default: string | null;
  help: string; placeholder: string; choices: { value: string; label: string }[]; advanced: boolean; show_if: { field: string; values: string[] } | null;
};
export type RegistryProvider = {
  id: string; label: string; group: string; description: string; manual_models: boolean; discovery: string; test_hint: string; fields: RegistryField[];
};
type SecretMask = { set: boolean; hint: string | null };
export type Provider = {
  id: string; name: string; kind: string; kind_label: string; enabled: boolean; config: Record<string, string>; secrets: Record<string, SecretMask>; created_at: string;
};
export type ModelKind = "chat" | "embedding";
export type Limit = { rpm?: number; tpm?: number };
type RateLimits = { endpoint?: Limit; default_user?: Limit; users?: Record<string, Limit> };
export type ModelRow = {
  id: string; alias: string; provider_id: string; upstream: string; kind: ModelKind; base_model: string | null; enabled: boolean; provider_enabled: boolean;
  input_cost_per_million: number | null; output_cost_per_million: number | null; created_at: string; updated_at: string; created_by: string | null;
  provider_name: string; provider_kind: string; description: string | null; tags: Record<string, string>; rate_limits: RateLimits; fallbacks: string[];
  num_retries: number; timeout_s: number | null; tokens_7d: number; requests_7d: number; has_rate_limits: boolean; has_fallbacks: boolean;
  routes: { id: string; label: string; step: number }[]; can_manage: boolean;
};
export type DiscoveredModel = { id: string; kind: ModelKind; source: "api" | "curated" };
export type RouteMember = { model: string; weight: number };
export type Purpose = { id: string; label: string; kind: ModelKind; help: string; steps: RouteMember[][] };
export type FailedAttempt = { model: string; error: string; latency_ms?: number };
export type TestResult = { ok: boolean; stage?: string; code?: string; message?: string; latency_ms?: number; models?: number };

export type Overview = {
  gateway: GatewayStatus;
  ollama: OllamaStatus;
  default_model: string | null;
  me: string;
  providers: Provider[];
  models: ModelRow[];
  registry: RegistryProvider[];
  routing: { purposes: Purpose[] };
  direct_access: boolean;
};

export type AiStatus = {
  ready: boolean;
  gateway: GatewayStatus;
  default_model: string | null;
  models: { alias: string; provider: string; kind: string; upstream: string }[];
  ollama: OllamaStatus;
  setup: string[];
};

export type VirtualKey = {
  id: string; name: string; owner: string; key_prefix: string; models: string[]; max_budget: number | null; rpm_limit: number | null; tpm_limit: number | null;
  expires_at: string | null; created_at: string; revoked_at: string | null; spend: number; requests: number; tokens: number;
};

export type Usage = {
  since: string;
  totals: { requests: number; cost: number; prompt_tokens: number; completion_tokens: number; total_tokens: number; errors: number; avg_latency_ms: number | null };
  by_day: { day: string; model: string; requests: number; tokens: number; cost: number }[];
  by_model: { model: string; requests: number; prompt_tokens: number; completion_tokens: number; tokens: number; cost: number; avg_latency_ms: number | null; errors: number }[];
  by_key: { key_name: string; requests: number; tokens: number; cost: number }[];
  by_source: { source: string; requests: number; tokens: number; cost: number }[];
};

type SpendLog = {
  id: number; ts: string; model: string; provider: string | null; key_name: string; source: string | null; status: string;
  prompt_tokens: number; completion_tokens: number; total_tokens: number; cost: number; latency_ms: number | null; error: string | null;
};
export type LogPage = { items: SpendLog[]; total: number; filters: { keys: string[]; sources: string[] } };
type MetricPoint = {
  t: string; requests: number; errors: number; throttled: number; prompt_tokens: number; completion_tokens: number; cost: number;
  avg_latency_ms: number | null; p95_latency_ms: number | null;
};
export type Metrics = {
  since: string; hours: number; range: string; series: MetricPoint[];
  totals: { requests: number; errors: number; throttled: number; prompt_tokens: number; completion_tokens: number; total_tokens: number; cost: number };
  latency: { avg: number | null; p50: number | null; p95: number | null };
};
export type RateLimitState = {
  limits: Required<RateLimits>;
  usage: { endpoint: { requests: number; tokens: number }; users: Record<string, { requests: number; tokens: number }> };
  keys: { id: string; name: string; owner: string; rpm_limit: number | null; tpm_limit: number | null; usage: { requests: number; tokens: number } }[];
};

export type ChatUsage = { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number; latency_ms?: number; fell_back_from?: string[] };


type ChartSuggestion = { type: "bar" | "line" | "pie"; x: string; y: string[]; reason: string };
export type VyxColumn = { name: string; type: string };
export type VyxMessage = {
  id: string; conversation_id: string; role: "user" | "assistant"; question: string | null; content: string; sql: string | null;
  columns: VyxColumn[] | null; rows: unknown[][] | null; row_count: number | null; truncated: boolean; chart: ChartSuggestion | null;
  attempts: { sql: string; error: string }[] | null; error: string | null; model: string | null; duration_ms: number | null;
  feedback: number | null; feedback_comment: string | null; created_at: string; content_locked?: boolean;
};
export type ExampleParam = { name: string; type: "string" | "number" | "date"; default: string; description: string };
export type VyxExample = { question: string; sql: string; parameters?: ExampleParam[]; usage_guidance?: string };
export type SqlExpression = { id?: string; kind: "measure" | "filter" | "dimension"; name: string; sql: string; synonyms: string[]; description: string };
export type JoinSpec = { id?: string; left: string; right: string; condition: string; note: string };
export type VyxSpace = {
  id: string; name: string; description: string; engine: string; tables: [string, string][]; instructions: string; sample_questions: string[];
  example_sqls: VyxExample[]; sql_expressions: SqlExpression[]; join_specs: JoinSpec[]; model: string | null; allow_writes: boolean; summarize: boolean; share_groups: boolean;
  row_limit: number; owner: string; favorite: boolean; created_at: string; updated_at: string; conversation_count?: number;
};
export type VyxConversation = { id: string; space_id: string; title: string; created_at: string; updated_at: string };
