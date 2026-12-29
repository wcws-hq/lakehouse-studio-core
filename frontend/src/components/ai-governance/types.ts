// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Shapes of /api/ai-governance (templates, versions, diff, assignments, effective policy, plain summary, test prompt). The server is the source of truth. */

export const GOV_API = "/api/ai-governance";
export const GOV_BASE = "/settings/ai-governance";
export const PAGE_LIMIT = 200;

export const MODEL_MODES = ["local_only", "approved_providers", "any"] as const;
export const EXTERNAL_GATES = ["allow", "clean_only", "deny"] as const;
export const DLP_MODES = ["off", "warn", "redact", "block"] as const;
export const DLP_APPLIES = ["all", "external"] as const;
export const SQL_WRITES = ["never", "ask", "auto_read"] as const;
export const AUDIT_LEVELS = ["metadata", "full_sealed", "none"] as const;
export const REVIEW_MODES = ["off", "queue"] as const;
export const CLASSIFICATIONS = ["open", "internal", "confidential", "regulated"] as const;
export const PRESIDIO_ENTITIES = ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IBAN_CODE", "US_SSN", "IP_ADDRESS", "LOCATION", "DATE_TIME", "URL",
  "US_PASSPORT", "US_DRIVER_LICENSE", "MEDICAL_LICENSE", "NRP", "CRYPTO", "UK_NHS"] as const;

/** Server limits that the form mirrors (backend/app/ai/governance/model.py). */
export const MAX_ROWS_CEILING = 1_000_000;
export const MAX_CELLS_CEILING = 100_000_000;
export const MAX_PROMPT_CHARS_CEILING = 10_000_000;
export const MAX_RETENTION_DAYS = 3650;
export const MAX_CUSTOM_PATTERNS = 50;
export const MAX_PATTERN_CHARS = 500;
export const MAX_PATTERN_NAME = 60;
export const MAX_RESIDENCY_CHARS = 500;
export const MAX_NAME_CHARS = 120;
export const MAX_DESCRIPTION_CHARS = 1000;
export const MAX_NOTE_CHARS = 500;
export const PATTERN_NAME_RE = /^[A-Za-z][A-Za-z0-9_]*$/;

export type ModelMode = (typeof MODEL_MODES)[number];
export type ExternalGate = (typeof EXTERNAL_GATES)[number];
export type DlpMode = (typeof DLP_MODES)[number];
export type DlpApply = (typeof DLP_APPLIES)[number];
export type SqlWrites = (typeof SQL_WRITES)[number];
export type AuditLevel = (typeof AUDIT_LEVELS)[number];
export type ReviewMode = (typeof REVIEW_MODES)[number];
export type Classification = (typeof CLASSIFICATIONS)[number];

export type CustomPattern = { name: string; pattern: string };
export type RouteConstraint = { allowed_models: string[] | null; local_only: boolean };

export type PolicyBody = {
  classification: Classification;
  models: { mode: ModelMode; approved_providers: string[]; external_gate: ExternalGate };
  dlp: {
    mode: DlpMode; apply_to: DlpApply; presidio_entities: string[]; secrets: boolean; credit_cards: boolean; custom: CustomPattern[];
    restore_placeholders: boolean; scan_responses: boolean;
  };
  data: { exclude_pii_columns: boolean; exclude_masked_columns: boolean; max_rows: number; max_cells: number; max_prompt_chars: number };
  sql_writes: SqlWrites;
  tools: { allowed_tools: string[] | null; allowed_mcp_servers: string[] | null };
  retention: { chat_days: number; run_days: number; trace_days: number; legal_hold: boolean };
  audit_level: AuditLevel;
  review: ReviewMode;
  allow_export: boolean;
  routing: Record<string, RouteConstraint>;
  residency: string;
};

export type TemplateRow = {
  id: string; name: string; description: string; builtin: boolean; base_template_id: string | null; created_at: string; created_by: string;
  archived_at: string | null; current_version: number; in_use: number; classification: Classification; updated_at: string; updated_by: string; summary?: string[];
};

export type VersionRow = { version: number; hash: string; note: string; created_at: string; created_by: string; current: boolean };
export type VersionDetail = VersionRow & { body: PolicyBody; summary: string[] };
export type TemplateDetail = TemplateRow & { current: VersionDetail };

export type Page<T> = { items: T[]; total: number; limit: number; offset: number };

export type DiffChange = { path: string; label: string; before: unknown; after: unknown; plain: string };
export type DiffOut = { from: number; to: number; changes: DiffChange[] };

export type ImportOut = {
  status: "created" | "updated" | "unchanged"; dry_run: boolean; name: string; version: number; diff: DiffChange[]; template: TemplateDetail | null;
};

export type FieldError = { loc: (string | number)[]; path: string; msg: string; type: string };

export type ScopeKind = "workspace" | "space" | "agent" | "endpoint";
export type Assignment = {
  scope_kind: ScopeKind; scope_id: string; template_id: string; template_name: string; pinned_version: number | null; version: number;
  current_version: number; set_by: string; set_at: string;
};

export type ChainStep = {
  scope_kind: ScopeKind | "default"; scope_id: string | null; considered: boolean; assigned: boolean; winner: boolean; template_id: string | null;
  template_name: string | null; version: number | null; pinned_version: number | null;
};
export type EffectiveOut = {
  source: string; template_id: string; template_name: string; version: number; pinned_version: number | null; summary: string[]; body: PolicyBody; chain: ChainStep[];
};

export type PromptDecision = "allow" | "warn" | "redact" | "block";
export type PromptFinding = { text_index: number; entity: string; start: number; end: number; score: number };
export type PromptModelRow = { alias: string; class: "local" | "external"; provider: string; eligible: boolean; reason: string | null };
export type TestPromptOut = {
  decision: PromptDecision; reasons: string[]; messages: string[]; model: string | null; model_class: "local" | "external" | null; findings: PromptFinding[];
  entity_counts: Record<string, number>; redacted_texts: string[] | null; models: PromptModelRow[];
  policy: { template_id: string; template: string; version: number; source: string; classification: Classification; summary: string[] };
};

/** What the Test a prompt tab starts with when the editor hands over its draft. */
export type TestDraft = { name: string; body: PolicyBody };

/** Lists the editor and the assignment tables pick from. */
export type GatewayProvider = { id: string; name: string; kind: string; kind_label: string; enabled: boolean };
export type GatewayModel = { id: string; alias: string; kind: string; enabled: boolean; provider_name: string; provider_enabled: boolean };
export type RoutingPurpose = { id: string; label: string; kind: string; help: string };
export type GatewayOverview = { providers: GatewayProvider[]; models: GatewayModel[]; routing: { purposes: RoutingPurpose[] } };
export type SpaceRow = { id: string; name: string };
export type AgentRow = { name: string; description?: string };
export type ToolEntry = { name: string; kind: string; source: string; description: string };
export type ToolCatalog = { tools: ToolEntry[]; mcp_servers: { name: string; enabled: boolean }[] };

export const SOURCE_LABEL: Record<string, string> = {
  workspace: "Workspace", space: "Vyx space", agent: "Agent", endpoint: "Gateway endpoint", default: "Built-in default", draft: "Draft", template: "Template", failsafe: "Failsafe (policy store unreadable)",
};

export const CLASSIFICATION_LABEL: Record<Classification, string> = { open: "Open", internal: "Internal", confidential: "Confidential", regulated: "Regulated" };
export const CLASSIFICATION_TONE: Record<Classification, "ok" | "info" | "warn" | "err"> = { open: "ok", internal: "info", confidential: "warn", regulated: "err" };

export const DECISION_LABEL: Record<PromptDecision, string> = { allow: "Allowed", warn: "Warned", redact: "Redacted", block: "Blocked" };
export const DECISION_TONE: Record<PromptDecision, "ok" | "warn" | "info" | "err"> = { allow: "ok", warn: "warn", redact: "info", block: "err" };

export const ENTITY_LABEL: Record<string, string> = {
  PERSON: "Person names", EMAIL_ADDRESS: "Email addresses", PHONE_NUMBER: "Phone numbers", CREDIT_CARD: "Credit card numbers", IBAN_CODE: "IBAN bank numbers",
  US_SSN: "US Social Security numbers", IP_ADDRESS: "IP addresses", LOCATION: "Locations", DATE_TIME: "Dates and times", URL: "Web addresses",
  US_PASSPORT: "US passport numbers", US_DRIVER_LICENSE: "US driver license numbers", MEDICAL_LICENSE: "Medical license numbers", NRP: "Nationalities and groups",
  CRYPTO: "Crypto wallet addresses", UK_NHS: "UK NHS numbers",
};

/** The scope id the API uses for the workspace-wide assignment. */
export const WORKSPACE_SCOPE_ID = "*";
export const DEFAULT_TEMPLATE_ID = "builtin-internal";
