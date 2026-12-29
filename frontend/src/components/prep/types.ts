// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { ArrowUpDown, Columns3, Combine, CopyMinus, FileOutput, Filter, ListEnd, Merge, Rotate3d, Sigma, SquareFunction, Table2, type LucideIcon } from "lucide-react";
import type { Hue } from "@/components/shell";

export type NodeType = "source" | "filter" | "select" | "join" | "aggregate" | "sort" | "limit" | "derive" | "union" | "dedupe" | "pivot" | "output";

export type Cfg = Record<string, unknown>;
type Position = { x: number; y: number };

export type PNode = { id: string; type: NodeType; label: string; position: Position; config: Cfg; measured?: { width: number; height: number } };
export type PEdge = { id: string; source: string; target: string; handle?: "left" | "right" };
export type Graph = { nodes: PNode[]; edges: PEdge[] };

export type Col = { name: string; type: string };
export type NodeAnalysis = { columns: Col[]; error: string | null; inputs: { node_id: string; label: string; columns: Col[] }[] };
export type Analysis = Record<string, NodeAnalysis>;

type OutputRun = { node_id: string; label: string; status: "success" | "failed"; duration_ms: number; error?: string; schema?: string; table?: string; kind?: string; row_count?: number; catalog?: string | null };
export type FlowRun = { started_at: number; engine: string; status: "success" | "failed"; outputs: OutputRun[] };

export type FlowSummary = {
  id: number; name: string; engine: string; node_count: number; dbt_export: { model: string; files: string[] } | null;
  created_at: number; updated_at: number; owner: string; favorite: boolean; last_run: FlowRun | null;
};
export type Flow = FlowSummary & { graph: Graph };

export type NodeGroup = "io" | "transform";
type NodeDef = {
  type: NodeType; label: string; hint: string; group: NodeGroup; inputs: "none" | "one" | "two" | "many"; icon: LucideIcon; hue: Hue;
};

export const GROUP_TITLE: Record<NodeGroup, string> = { io: "Source and output", transform: "Transformations" };

export const NODE_DEFS: NodeDef[] = [
  { type: "source", label: "Source", hint: "Read a table or view", group: "io", inputs: "none", icon: Table2, hue: "cyan" },
  { type: "output", label: "Output", hint: "Save as a table or view", group: "io", inputs: "one", icon: FileOutput, hue: "violet" },
  { type: "aggregate", label: "Aggregate", hint: "Group by and summarize", group: "transform", inputs: "one", icon: Sigma, hue: "amber" },
  { type: "union", label: "Union", hint: "Stack rows from several inputs", group: "transform", inputs: "many", icon: Combine, hue: "rose" },
  { type: "filter", label: "Filter", hint: "Keep rows that match conditions", group: "transform", inputs: "one", icon: Filter, hue: "emerald" },
  { type: "join", label: "Join", hint: "Link two inputs on matching columns", group: "transform", inputs: "two", icon: Merge, hue: "blue" },
  { type: "limit", label: "Limit", hint: "Keep the first rows", group: "transform", inputs: "one", icon: ListEnd, hue: "emerald" },
  { type: "derive", label: "Derive column", hint: "Add a column from an expression", group: "transform", inputs: "one", icon: SquareFunction, hue: "blue" },
  { type: "pivot", label: "Pivot", hint: "Turn values into columns", group: "transform", inputs: "one", icon: Rotate3d, hue: "amber" },
  { type: "sort", label: "Sort", hint: "Order rows on a column", group: "transform", inputs: "one", icon: ArrowUpDown, hue: "emerald" },
  { type: "dedupe", label: "Unique", hint: "Remove duplicate rows", group: "transform", inputs: "one", icon: CopyMinus, hue: "rose" },
  { type: "select", label: "Select", hint: "Pick, rename and reorder columns", group: "transform", inputs: "one", icon: Columns3, hue: "violet" },
];

export const DEF: Record<NodeType, NodeDef> = Object.fromEntries(NODE_DEFS.map((d) => [d.type, d])) as Record<NodeType, NodeDef>;

export function defaultConfig(type: NodeType): Cfg {
  switch (type) {
    case "source": return { schema: "", table: "" };
    case "filter": return { combinator: "and", conditions: [{ column: "", op: "=", value: "" }] };
    case "select": return { columns: [] };
    case "derive": return { columns: [{ name: "", expression: "" }] };
    case "join": return { type: "inner", conditions: [{ left: "", op: "=", right: "" }], right_suffix: "_right" };
    case "union": return { mode: "all", by: "position" };
    case "aggregate": return { group_by: [], aggregations: [{ func: "count", column: "", alias: "" }] };
    case "pivot": return { pivot_column: "", value_column: "", func: "sum", values: [], group_by: null };
    case "sort": return { orders: [{ column: "", direction: "asc" }] };
    case "limit": return { count: 100 };
    case "dedupe": return { columns: [], order_by: "", order_dir: "asc" };
    case "output": return { schema: "main", table: "", materialization: "table" };
  }
}

export const ENGINES = ["duckdb", "postgres", "spark"];

export function newId(prefix: string, taken: string[]): string {
  let n = taken.length + 1;
  while (taken.includes(`${prefix}${n}`)) n++;
  return `${prefix}${n}`;
}

/** What identifies a graph for analysis: everything except positions and measured sizes. */
export function semanticKey(g: Graph, engine: string): string {
  return JSON.stringify([engine, g.nodes.map((n) => [n.id, n.type, n.label, n.config]), g.edges.map((e) => [e.source, e.target, e.handle ?? ""])]);
}

export function stripGraph(g: Graph): Graph {
  return { nodes: g.nodes.map(({ id, type, label, position, config }) => ({ id, type, label, position, config })), edges: g.edges };
}

/** Column types that hold numbers; mirrors the backend's NUMERIC pattern. */
export const NUMERIC_TYPE = /^(U?(TINY|SMALL|BIG|HUGE)?INT(EGER)?\d*|DECIMAL|NUMERIC|DOUBLE|FLOAT\d*|REAL|NUMBER)\b/;

/** The JSON file a flow is exported to and imported from. */
export const FLOW_FILE_TAG = "lakehouse-studio-flow";
export type FlowFile = { format: typeof FLOW_FILE_TAG; name: string; engine: string; graph: Graph };

export function downloadFlow(f: { name: string; engine: string; graph: Graph }): void {
  const file: FlowFile = { format: FLOW_FILE_TAG, name: f.name, engine: f.engine, graph: f.graph };
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify(file, null, 2)], { type: "application/json" }));
  a.download = `${f.name.replace(/[^\w.-]+/g, "_")}.flow.json`;
  a.click();
  URL.revokeObjectURL(a.href);
}
