// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type ExtensionState = "installed" | "available" | "needs_preload" | "not_installed_on_server";

type InstallHint = { macos: string; ubuntu: string; note: string };

/** One row of GET /api/lakebase/{instance}/extensions. */
export type ExtensionItem = {
  name: string;
  label: string;
  category: string;
  curated: boolean;
  description: string;
  risk: string | null;
  state: ExtensionState;
  installed_version: string | null;
  default_version: string | null;
  update_available: boolean;
  schema: string | null;
  requires: string[];
  required_by: string[];
  preload: { library: string; loaded: boolean } | null;
  install_hint: InstallHint | null;
};

export type ExtensionList = {
  database: string;
  server: { major: number; version: string };
  total: number;
  categories: string[];
  items: ExtensionItem[];
};

type Dependent = { kind: "extension" | "object"; description: string };

/** GET /api/lakebase/{instance}/extensions/{name}. */
export type ExtensionDetail = ExtensionItem & {
  database: string;
  versions: { version: string; installed: boolean; requires: string[] }[];
  plan: { name: string; action: "install" | "already_installed"; preload_missing: boolean }[] | null;
  dependents: Dependent[];
};

export type InstallResult = { name: string; already_installed: boolean; created: string[]; steps: { name: string; action: string; version: string | null }[] };

export type PreloadOption = { library: string; extension: string; label: string; loaded: boolean; configured: boolean; source: "lakehouse" | "postgresql.conf" | null };

export type PreloadStatus = {
  editable: boolean;
  running: string[];
  pending: string[];
  restart_required: boolean;
  options: PreloadOption[];
  note: string | null;
  cron_database: string | null;
};

export type Summary = { available: boolean; detail: string; installed: number; available_count: number; restart_required: boolean };

export type Statement = { query_id: string; query: string; calls: number; total_ms: number; mean_ms: number; rows: number; role: string };

export type StatementOrder = "total_time" | "mean_time" | "calls" | "rows";

export type VectorColumn = { schema: string; table: string; column: string; type: string; dimensions: number | null; estimated_rows: number | null; vector_indexes: number };

export type VectorOptions = {
  methods: string[];
  types: Record<string, { operator_classes: Record<string, string>; methods: string[]; max_dimensions: Record<string, number> }>;
  m: { min: number; max: number; default: number };
  ef_construction: { min: number; max: number; default: number };
  lists: { min: number; max: number };
};

export type VectorColumns = { installed: boolean; version: string | null; options: VectorOptions; total: number; columns: VectorColumn[] };

export type VectorIndex = { schema: string; name: string; table: string; column: string | null; method: string; opclass: string | null; size_bytes: number; valid: boolean; options: string[]; definition: string };

type VectorRecommendation = {
  rows: number;
  rows_exact: boolean;
  dimensions: number;
  suggested: { lists: number; m: number; ef_construction: number };
  estimated_build_bytes: number | null;
  maintenance_work_mem_bytes: number;
  notes: string[];
};

export type VectorIndexResult = {
  dry_run: boolean;
  name: string;
  sql: string;
  parameters: Record<string, number>;
  recommendation: VectorRecommendation;
  created: boolean;
  rebuilt: boolean;
  existing: VectorIndex | null;
  same_definition?: boolean;
};

export type DatabaseList = { databases: { name: string }[] };

export type SearchState = "not_enabled" | "enabled" | "upgrade_available";

/** GET /api/lakebase/{instance}/search. */
export type SearchStatus = {
  database: string;
  schema: string;
  state: SearchState;
  installed_version: string | null;
  available_version: string;
  blocked: string | null;
  configs: { name: string; description: string }[];
};

export type SearchEnableResult = SearchStatus & { action: "installed" | "upgraded" | "already_current"; note: string | null };

export type SearchColumn = { schema: string; table: string; column: string; type: string; estimated_rows: number };

/** GET /api/lakebase/{instance}/search/columns. */
export type SearchColumns = { database: string; enabled: boolean; total: number; columns: SearchColumn[] };

/** POST /api/lakebase/{instance}/search/preview. */
export type SearchPreview = {
  tsquery: string;
  truncated: boolean;
  rows: { text: string; rank: number }[];
};
