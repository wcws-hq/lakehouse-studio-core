// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Payloads of /api/graph/* (backend/app/routers/graph.py). Edge `source`/`target` are in flow order: from what is depended on to what depends on it. */

export type GraphNode = {
  id: string;
  kind: string;
  kind_label: string;
  name: string;
  fqn: string | null;
  owner: string | null;
  description: string;
  href: string | null;
  updated_at: number | null;
  /** Kind specific details. Tables carry `columns` (only in /node), `schema`, `dbt`, `tags`, `domain`, `certified`, `popularity`, `restricted`. */
  props: Record<string, unknown>;
};

export type GraphEdge = {
  id: string;
  source: string;
  target: string;
  kind: string;
  label: string;
  /** The stored sentence order: `subject <kind> object` ("dashboard reads table"). */
  subject: string;
  object: string;
  weight: number;
  last_activity: number | null;
  props: Record<string, unknown>;
};

export type ColumnInfo = { name: string; type: string; comment: string };

export type Meta = {
  kinds: { value: string; label: string }[];
  edge_kinds: { value: string; label: string; help: string; dependence: boolean }[];
  context_kinds: string[];
  default_kinds: string[];
  changes: { value: string; label: string }[];
};

export type FacetCount = { value: string; count: number };
export type Facets = { kinds: FacetCount[]; domains: FacetCount[]; tags: FacetCount[]; certified: number; edge_kinds: FacetCount[]; nodes: number; edges: number };

export type BuildRun = {
  id: number;
  started_at: number;
  finished_at: number | null;
  trigger: string;
  actor: string;
  status: "running" | "success" | "partial" | "failed";
  added: number;
  updated: number;
  removed: number;
  nodes: number;
  edges: number;
  errors: string[];
  sources: { read?: string[]; kept?: string[]; similarity?: { method: string; detail: string } };
};

export type GraphStatus = {
  running: boolean;
  step: string | null;
  started_at: number | null;
  build_id: number | null;
  last: BuildRun | null;
  interval_minutes: number;
  intervals: number[];
  generation: number;
  similarity: { method: string; detail: string } | null;
};

export type SearchResult = { items: GraphNode[]; facets: Facets };

export type Landscape = { nodes: (GraphNode & { community: number | null })[]; edges: GraphEdge[]; total: number; truncated: boolean; connected: number; communities: number };

export type Neighborhood = { center: string; truncated: boolean; nodes: (GraphNode & { distance: number; more: number })[]; edges: GraphEdge[] };

export type PathResult = {
  from: string;
  to: string;
  paths: { mode: "lineage" | "association"; direction?: string; length: number; nodes: GraphNode[]; edges: GraphEdge[] }[];
};

export type Severity = "breaks" | "may_break" | "unverified" | "cascades";

export type Impact = {
  target: GraphNode;
  direction: "up" | "down";
  change: string;
  column?: string;
  columns?: string[];
  affected: { node: GraphNode; distance: number; severity: Severity; reason: string }[];
  edges: GraphEdge[];
  summary: { total: number; by_kind: Record<string, number>; by_severity: Record<string, number> };
};

export type Related = {
  used_by: GraphNode[];
  built_from: GraphNode[];
  feeds: GraphNode[];
  joined_with: (GraphNode & { joins: number })[];
  similar: (GraphNode & { score: number })[];
  terms: GraphNode[];
  readers: (GraphNode & { count: number })[];
};

export type TermRef = { id: string; name: string; definition: string; status: "draft" | "approved"; owner: string; synonyms: string[] };

export type NodeDetail = {
  node: GraphNode;
  related: Related | Record<string, never>;
  terms: TermRef[];
  usage: { queries_total: number; users: number; last_queried: number | null; queries_30d: number; daily: { day: string; count: number }[]; top_users: { user: string; count: number }[] } | null;
  counts: { upstream: number; downstream: number };
};

export type Insights = {
  important: { node: GraphNode; score: number; dependents: number; readers: number; popularity: number; certified: boolean }[];
  orphans: { node: GraphNode; reason: string }[];
  stale: { node: GraphNode; reason: string }[];
  duplicates: {
    a: GraphNode; b: GraphNode; column_overlap: number; name_similarity: number; score: number | null; method: string | null; lineage_related: boolean;
    shared_columns: string[]; reason: string;
  }[];
  communities: { count: number; items: { id: number; size: number; label: string; hub: string; schema: string | null; members: GraphNode[] }[] };
  facets: Facets;
  stale_days: number;
};

export type Term = {
  id: string;
  name: string;
  definition: string;
  synonyms: string[];
  owner: string;
  status: "draft" | "approved";
  parent_id: string | null;
  parent_name?: string | null;
  path?: string[];
  depth?: number;
  created_by: string;
  created_at: number;
  updated_by: string;
  updated_at: number;
  approved_by: string | null;
  approved_at: number | null;
  asset_count: number;
};

export type TermDetail = Term & { children: { id: string; name: string; status: string }[]; assets: { node: GraphNode; linked_by: string; linked_at: number }[] };
export type TermSuggestion = { node: GraphNode; score: number; reason: string };
export type TermMatch = { id: string; name: string; definition: string; status: string; owner: string; synonyms: string[]; assets: { id: string; kind: string; name: string; fqn: string | null }[] };
