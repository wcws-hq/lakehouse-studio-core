// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type ParamType = "text" | "number" | "dropdown" | "query" | "date" | "datetime" | "daterange";
/**
 * One parameter widget and its value. `value` is the text, number, date or chosen option (the range start for a date range);
 * `end` is the range end; `values` holds the choices of a dropdown that allows several; `options` (static) and `query_id`
 * (query based) say where a dropdown gets its choices. The server binds the markers: :name, or :name.min and :name.max for a date range.
 */
export type ParamValue = { type: ParamType; value: string; end?: string; values?: string[]; multiple?: boolean; options?: string[]; query_id?: string | null };
export type ParamMap = Record<string, ParamValue>;

/** What the document functions (ai_extract, ai_classify, ...) spent in one statement: `rows` they saw, `calls` computed (identical rows are computed once), cache hits, pages parsed, tokens, rows that came back with an error field. */
export type AiUsage = {
  rows?: number; calls?: number; deduped?: number; cache_hits?: number; pages?: number; tokens_in?: number; tokens_out?: number; model_calls?: number; errors?: number; cost_usd?: number;
  functions: Record<string, number>;
  first_error?: string;
};

type ResultColumn = { name: string; type: string };
export type ExecResult = {
  statement_id: string;
  columns: ResultColumn[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
  duration_ms: number;
  /** A data policy (row filter or column mask) applied to this principal's statement, so the rows are not kept in the browser. */
  governed?: boolean;
  /** What the document functions (ai_extract, ...) spent in this statement. Absent when it called none. */
  ai?: AiUsage;
};

export type SavedQuery = {
  id: string;
  name: string;
  statement: string;
  engine: string | null;
  schema_name: string | null;
  parameters: ParamMap;
  owner: string;
  favorite: boolean;
  created_at: string;
  updated_at: string;
};

export type HistoryItem = {
  id: string;
  /** Null when `content_locked`: the statement belongs to someone else and is sealed. */
  statement: string | null;
  content_locked?: boolean;
  status: "FINISHED" | "FAILED" | "CANCELED";
  error: string | null;
  duration_ms: number;
  row_count: number;
  truncated: boolean;
  engine: string;
  schema_name: string | null;
  source: string;
  user: string;
  started_at: string;
  /** What the document functions spent in this statement, or null when it called none. */
  ai: AiUsage | null;
};

export type AlertOperator = ">" | ">=" | "<" | "<=" | "==" | "!=" | "is_null" | "is_not_null";
export type AlertState = "UNKNOWN" | "OK" | "TRIGGERED" | "ERROR";
export type EmptyState = "UNKNOWN" | "OK" | "TRIGGERED" | "ERROR";
export type AlertAggregation = "first" | "sum" | "avg" | "count" | "count_distinct" | "min" | "max" | "median" | "stddev";

export type Alert = {
  id: string;
  name: string;
  query_id: string;
  query_name: string | null;
  column_name: string | null;
  aggregation: AlertAggregation;
  operator: AlertOperator;
  threshold: string | null;
  /** A column of the query result to compare with instead of the static `threshold` (never both). */
  threshold_column: string | null;
  threshold_aggregation: AlertAggregation;
  /** What the last evaluation compared the value with: the static value, or what the column held. */
  last_threshold: string | null;
  empty_state: EmptyState;
  schedule_cron: string | null;
  schedule_timezone: string;
  next_run_at: string | null;
  warehouse_id: string | null;
  warehouse_name: string | null;
  notify_on_ok: boolean;
  retrigger_seconds: number | null;
  subscribers: string[];
  paused: boolean;
  owner: string;
  state: AlertState;
  last_value: string | null;
  last_error: string | null;
  last_evaluated_at: string | null;
  notify_subject: string | null;
  notify_body: string | null;
  destination_count: number;
  created_at: string;
  updated_at: string;
};

export type Evaluation = {
  id: number;
  alert_id: string;
  evaluated_at: string;
  state: AlertState;
  value: string | null;
  threshold: string | null;
  error: string | null;
  duration_ms: number;
  trigger: "manual" | "schedule";
};

export type VizType =
  | "bar" | "line" | "area" | "pie" | "scatter" | "bubble" | "histogram" | "heatmap" | "counter"
  | "box" | "cohort" | "combo" | "funnel" | "map" | "pivot" | "sankey" | "sunburst" | "wordcloud";
export type Agg = "sum" | "avg" | "count" | "min" | "max" | "first";

export type VizConfig = {
  x: string | null;
  ys: { column: string; agg: Agg }[];
  /** Series split column. For heatmaps this is the Y category column, for sankeys the target and for cohorts the stage. */
  group: string | null;
  /** Bubble size column. For cohorts the bucket population size. */
  size: string | null;
  horizontal: boolean;
  legend: "auto" | "right" | "bottom" | "hidden";
  legendOrder: "normal" | "reverse";
  stacking: "stack" | "group";
  normalize: boolean;
  missing: "zero" | "gap";
  xAxis: { scale: "auto" | "categorical" | "linear"; name: string; hideLabels: boolean; hide: boolean };
  yAxis: { scale: "auto" | "linear" | "log"; name: string; min: string; max: string; hide: boolean };
  /** Series key to display label. */
  series: Record<string, string>;
  /** Series key to hex color. */
  colors: Record<string, string>;
  labels: boolean;
  bins: number;
  counterLabel: string;
  /** Palette id of a named chart palette; absent or "default" follows the theme. */
  palette?: string;
  /** Heatmap color scale id. Absent means blues. */
  scale?: string;
  /** Heatmap cell values. Absent means shown. */
  heatLabels?: boolean;
  /** Box: draw the points beyond the whiskers. Absent means shown. */
  outliers?: boolean;
  /** Cohort: how wide a cohort bucket is. Absent means monthly. */
  interval?: "day" | "week" | "month";
  /** Combo: bar, line or area per series, keyed like `series`. Absent follows the order (first bar, then lines). */
  seriesKind?: Record<string, "bar" | "line" | "area">;
  /** Combo: left or right axis per series, keyed like `series`. Absent picks the right axis when scales are ten times apart. */
  seriesAxis?: Record<string, "left" | "right">;
  /** Map: coordinates of markers, or regions colored by value. Absent means markers when the result has latitude and longitude columns. */
  mapMode?: "points" | "choropleth";
  /** Map: built-in geometry for regions. Absent means the world. */
  geometry?: "world" | "us-states";
  lat?: string | null;
  lon?: string | null;
  /** Sunburst: hierarchy columns from the center out, one to three. */
  levels?: string[];
  /** Pivot: columns that label the rows and the columns of the table. */
  pivotRows?: string[];
  pivotCols?: string[];
  pivotTotals?: boolean;
  /** Word cloud: words shorter than this, or seen fewer times than this, are left out. */
  minLength?: number;
  minFrequency?: number;
};

export type Viz = { id: string; name: string; type: VizType; config: VizConfig };

export type QueryComment = { id: string; query_id: string; author: string; body: string; created_at: string };
export type QueryVersion = { id: number; query_id: string; author: string; created_at: string; statement?: string };

/** Where and with what values a statement ran, so Download full result can run it again unchanged. */
type RanOn = { engine: string; warehouseId?: string; schema: string | null; params: ParamMap };

export type StatementOutcome =
  | { ok: true; statement: string; result: ExecResult; finishedAt: number; ran?: RanOn }
  /** `skipped`: the statement never reached the engine (nothing to run, missing parameter values, no compute chosen). */
  | { ok: false; statement: string; error: string; durationMs: number; finishedAt: number; status?: number; cancelled?: boolean; skipped?: boolean };

export type RunState =
  | { status: "running"; startedAt: number }
  | { status: "done"; outcomes: StatementOutcome[] };
