// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";

export type SortState = { key: string; dir: "ASC" | "DESC" } | null;

export type ColumnGroup = "Attributes" | "Metrics" | "Parameters" | "Tags";
export type ColumnDef = { id: string; label: string; group: ColumnGroup };

const ATTRIBUTE_COLUMNS: ColumnDef[] = [
  { id: "attr:created", label: "Created", group: "Attributes" },
  { id: "attr:duration", label: "Duration", group: "Attributes" },
  { id: "attr:user", label: "User", group: "Attributes" },
  { id: "attr:source", label: "Source", group: "Attributes" },
  { id: "attr:models", label: "Models", group: "Attributes" },
];

export const COLUMN_GROUPS: ColumnGroup[] = ["Attributes", "Metrics", "Parameters", "Tags"];

export const columnsKey = (experimentId: string) => `ml.experiment.${experimentId}.columns.v2`;
export const widthsKey = (experimentId: string) => `ml.experiment.${experimentId}.widths`;

/** Every column the run table can show for the loaded runs, grouped the way the chooser lists them. */
export function allColumns(keys: { metric: string[]; param: string[]; tag: string[] }): ColumnDef[] {
  return [
    ...ATTRIBUTE_COLUMNS,
    ...keys.metric.map((k) => ({ id: `metric:${k}`, label: k, group: "Metrics" as const })),
    ...keys.param.map((k) => ({ id: `param:${k}`, label: k, group: "Parameters" as const })),
    ...keys.tag.map((k) => ({ id: `tag:${k}`, label: k, group: "Tags" as const })),
  ];
}

/** Columns shown before the user chooses: the basic attributes plus a few metrics and parameters. */
export function defaultColumns(keys: { metric: string[]; param: string[] }): string[] {
  const userMetrics = keys.metric.filter((k) => !k.startsWith("system/") && !/_by_(stage|trees)$/.test(k));
  return ["attr:created", "attr:duration", "attr:source", "attr:models",
    ...userMetrics.slice(0, 4).map((k) => `metric:${k}`), ...keys.param.slice(0, 4).map((k) => `param:${k}`)];
}

/** MLflow order_by needs backticks around keys that are not plain identifiers. */
function orderKey(kind: "metrics" | "params" | "attributes", key: string): string {
  return `${kind}.${/^\w+$/.test(key) ? key : `\`${key}\``}`;
}

/** The order_by field a column sorts on, or null when the server cannot sort by it. */
export function sortKeyOf(columnId: string): string | null {
  const [kind, ...rest] = columnId.split(":");
  const key = rest.join(":");
  if (kind === "metric") return orderKey("metrics", key);
  if (kind === "param") return orderKey("params", key);
  if (columnId === "attr:created") return "attributes.start_time";
  return null;
}

const FILTER_TERM = /\b(metrics?|params?|tags?|attributes?|attr|run_name|status|start_time|end_time|created|user_id)\b(?:`[^`]*`|[\w."-])*\s*(=|!=|<=|>=|<|>|\blike\b|\bilike\b)/i;

/** True when the text reads like an MLflow filter (`metrics.rmse < 1`) rather than a plain run-name search. */
export function looksLikeFilter(text: string): boolean {
  return FILTER_TERM.test(text);
}

/** Time windows offered by the "Time created" dropdown. */
export const TIME_RANGES = [
  { value: "all", label: "All time", ms: 0 },
  { value: "hour", label: "Last hour", ms: 3_600_000 },
  { value: "day", label: "Last 24 hours", ms: 86_400_000 },
  { value: "week", label: "Last 7 days", ms: 7 * 86_400_000 },
  { value: "month", label: "Last 30 days", ms: 30 * 86_400_000 },
  { value: "year", label: "Last year", ms: 365 * 86_400_000 },
] as const;
export type TimeRange = (typeof TIME_RANGES)[number]["value"];
