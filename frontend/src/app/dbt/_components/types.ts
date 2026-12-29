// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Hue } from "@/components/shell";

export type ResourceType = "model" | "seed" | "snapshot" | "source" | "test" | "macro";

export type NodeResult = {
  unique_id: string;
  name: string;
  resource_type: string;
  status: string;
  execution_time: number | null;
  started_at: number | null;
  completed_at: number | null;
  message: string | null;
  rows_affected?: number | null;
  failures?: number | null;
  timing?: { name: string; started_at: number | null; completed_at: number | null }[];
  max_loaded_at?: string | null;
  snapshotted_at?: string | null;
  age_seconds?: number | null;
  run_id?: number;
  command?: string;
  ended_at?: number | null;
};

export type Ref = { unique_id: string; name: string; resource_type: string };

export type Resource = {
  unique_id: string;
  name: string;
  resource_type: ResourceType;
  package: string;
  path: string | null;
  description: string;
  tags: string[];
  last_result: NodeResult | null;
  materialized?: string;
  relation_name?: string | null;
  column_count?: number;
  test_type?: "generic" | "singular";
  generic_name?: string | null;
  column_name?: string | null;
  attached_node?: Ref | null;
  severity?: string | null;
};

export type TestRef = { unique_id: string; name: string; column_name: string | null; generic_name: string | null; last_result: NodeResult | null };

export type Detail = Resource & {
  code?: string | null;
  compiled_code?: string | null;
  columns?: { name: string; description: string; data_type: string | null; tests: TestRef[] }[];
  tests?: TestRef[];
  parents?: Ref[];
  children?: Ref[];
  depends_on_macros?: string[];
  arguments?: string[];
  catalog?: { type: string; schema: string } | null;
  history: NodeResult[];
  loaded_at_field?: string | null;
  freshness?: { warn_after?: Period | null; error_after?: Period | null } | null;
  source_name?: string;
};

export type Period = { count: number | null; period: string | null };

type RunArgs = { select: string | null; exclude: string | null; full_refresh: boolean; vars: string | null; threads: number | null };

export type DbtRun = {
  id: number;
  command: string;
  args: RunArgs;
  origin: string;
  status: string;
  created_at: number;
  start_time: number | null;
  end_time: number | null;
  returncode: number | null;
  nodes?: NodeResult[];
  summary: { counts?: Record<string, number>; total?: number; elapsed_time?: number; progress?: { done: number; total: number } };
  log?: string;
};

export type Project = {
  name: string;
  dbt_version: string;
  adapter: string | null;
  generated_at: string;
  counts: Record<ResourceType, number>;
  vars: Record<string, unknown>;
  catalog_generated_at: string | null;
  target: { profile: string | null; name: string | null; type: string | null; schema: string | null; path: string | null; project_dir: string };
};

export type GraphNode = {
  unique_id: string; name: string; resource_type: ResourceType; distance: number; materialized: string | null; last_result: NodeResult | null;
  tests: { total: number; failed: number; passed: number };
};
export type GraphPayload = { nodes: GraphNode[]; edges: { source: string; target: string }[] };

/** Defaults applied to every run started from the toolbar and prefilled in the Run dialog. Kept in localStorage. */
export type RunSettings = { threads: string; vars: string; fullRefresh: boolean };
export const DEFAULT_SETTINGS: RunSettings = { threads: "", vars: "", fullRefresh: false };

export type RunPreset = { command: string; select?: string; base?: string };

export const ACTIVE = ["pending", "running"];

export function runLabel(r: DbtRun): string {
  const parts = [`dbt ${r.command}`];
  if (r.args.select) parts.push(`--select ${r.args.select}`);
  if (r.args.exclude) parts.push(`--exclude ${r.args.exclude}`);
  if (r.args.full_refresh) parts.push("--full-refresh");
  return parts.join(" ");
}

/** Accent hue of each dbt resource type, used by the tree, lineage nodes, badges and the docs tables. */
export const TYPE_HUE: Record<ResourceType, Hue> = { model: "violet", seed: "emerald", snapshot: "cyan", source: "amber", test: "rose", macro: "blue" };

/** The dbt command that runs one resource, and the selector for it. */
export function runPreset(r: Pick<Resource, "resource_type" | "name">): { command: string; select: string } | null {
  switch (r.resource_type) {
    case "model": return { command: "run", select: r.name };
    case "seed": return { command: "seed", select: r.name };
    case "snapshot": return { command: "snapshot", select: r.name };
    case "test": return { command: "test", select: r.name };
    case "source": return { command: "source freshness", select: `source:${r.name}` };
    default: return null;
  }
}

/** Why the run actions are off for a person without code.execute: dbt runs project macros and Python models on the server, and the server refuses it (403). */
export const RUN_DENIED = "Your role cannot run dbt. Ask an admin for the Editor role.";

/** Why the editor's write actions are off for a person without code.execute: a model or macro is code that dbt runs on the server. */
export const EDIT_DENIED = "Your role cannot change dbt files. Ask an admin for the Editor role.";

export type FileInfo = { path: string; folder: string; size: number; modified: number };
export type FileRead = FileInfo & { content: string; etag: string };
export type FileWrite = FileInfo & { etag: string; changed: boolean; parse_error: string | null; resources: { unique_id: string; name: string; resource_type: string; path: string | null }[] };
export type Impact = { path: string; known: boolean; removes: { unique_id: string; name: string; resource_type: string; path: string | null }[]; dependants: { unique_id: string; name: string; resource_type: string; path: string | null }[] };
export type Issue = { severity: string; stage: string; message: string; path: string | null; line: number | null };
export type Check = { ok: boolean; stage: string; issues: Issue[]; compiled: string | null; resources: { unique_id: string; name: string; resource_type: string }[] };

/** What the editor is showing: an existing file, a new model, seed or macro, or the guided new source. */
export type EditTarget = { kind: "file"; path: string } | { kind: "new"; type: "model" | "seed" | "macro" } | { kind: "source" };
