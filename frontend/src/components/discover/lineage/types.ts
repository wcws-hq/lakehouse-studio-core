// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type LineageKind = "table" | "view" | "notebook" | "query" | "dashboard" | "vyx";

type LineageColumn = { name: string; type: string };

export type LineageNode = {
  id: string;
  kind: LineageKind;
  name: string;
  fqn: string | null;
  schema: string | null;
  owner: string | null;
  columns: LineageColumn[];
  updated_at: number | null;
  description: string;
  dbt: { resource_type: string; materialized: string | null; id: string } | null;
  href: string;
  distance: number;
  direction: "focus" | "upstream" | "downstream";
};

export type LineageEdge = { id: string; source: string; target: string; kinds: string[]; last_activity: number | null };
export type ColumnEdge = { source: string; source_column: string; target: string; target_column: string };

export type LineageGraph = {
  focus: string;
  generated_at: number;
  nodes: LineageNode[];
  edges: LineageEdge[];
  column_edges: ColumnEdge[];
  errors: string[];
};

export type LineageSearchItem = { id: string; kind: LineageKind; name: string; fqn: string | null; owner: string | null; connected: boolean };

export type Direction = "both" | "up" | "down";
export type Range = "day" | "week" | "month" | "quarter" | "year" | "all";

export const KIND_LABEL: Record<LineageKind, string> = {
  table: "Table", view: "View", notebook: "Notebook", query: "Query", dashboard: "Dashboard", vyx: "Vyx space",
};

export const DIRECTION_OPTIONS: { value: Direction; label: string }[] = [
  { value: "both", label: "Up and Downstream" }, { value: "up", label: "Upstream" }, { value: "down", label: "Downstream" },
];

export const RANGE_OPTIONS: { value: Range; label: string }[] = [
  { value: "day", label: "Last 24 hours" }, { value: "week", label: "Last 7 days" }, { value: "month", label: "Last 30 days" },
  { value: "quarter", label: "Last 90 days" }, { value: "year", label: "Last year" }, { value: "all", label: "All time" },
];

export const KIND_FILTERS: { value: string; label: string }[] = [
  { value: "all", label: "All assets" }, { value: "table", label: "Tables" }, { value: "view", label: "Views" }, { value: "notebook", label: "Notebooks" },
  { value: "query", label: "Queries" }, { value: "dashboard", label: "Dashboards" }, { value: "vyx", label: "Vyx spaces" },
];
