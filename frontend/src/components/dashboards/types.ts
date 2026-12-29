// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ChartTheme } from "@/components/charts";

/** Dashboard definition model (version 2). The canvas is a 6 column grid; see backend/app/stores/dashboards.py for validation. */

export type ParamType = "string" | "number" | "date" | "datetime" | "boolean";
export type DatasetParam = { name: string; type: ParamType; default: string; multiple: boolean };
export type Dataset = {
  id: string;
  name: string;
  sql: string;
  /** Default catalog and schema chosen in the dataset editor, used to qualify bare table names. */
  catalog: string;
  schema: string;
  params: DatasetParam[];
};

export type Agg = "none" | "sum" | "avg" | "count" | "countdistinct" | "min" | "max" | "median";
export type Sort = "none" | "asc" | "desc";
export type DateBin = "none" | "year" | "quarter" | "month" | "week" | "day" | "hour";

export type ValueFormat = {
  type: "auto" | "number" | "percent" | "currency" | "date" | "datetime" | "text";
  decimals: number | null;
  thousands: boolean;
  prefix: string;
  suffix: string;
};

/** A dataset column used as an encoding, with how to aggregate and display it. */
export type FieldRef = {
  field: string;
  agg: Agg;
  label: string;
  sort: Sort;
  bin: DateBin;
  format: ValueFormat;
};

export type ChartType = "bar" | "line" | "area" | "combo" | "scatter" | "pie" | "heatmap" | "histogram" | "funnel" | "box" | "treemap" | "sankey" | "cohort" | "sunburst" | "wordcloud" | "map" | "counter" | "table" | "pivot";
type Stacking = "grouped" | "stacked" | "percent";
export type ColorScheme = "blues" | "greens" | "heat" | "viridis" | "diverging";
export type SeriesKind = "bar" | "line" | "area";

export type TableColumn = {
  field: string;
  title: string;
  visible: boolean;
  align: "left" | "center" | "right";
  format: ValueFormat;
  /** Cell display: plain text, a data bar scaled to the column, a colored heat cell or a link. */
  display: "text" | "bar" | "heat" | "link" | "boolean";
};

export type Viz = {
  chart: ChartType;
  x: FieldRef | null;
  y: FieldRef[];
  /** Combo only: per y field, how the series is drawn. Keyed by FieldRef.field. */
  series_kind: Record<string, SeriesKind>;
  color: FieldRef | null;
  size: FieldRef | null;
  tooltip: FieldRef[];
  facet: FieldRef | null;
  labels: boolean;
  stacking: Stacking;
  swap_axes: boolean;
  color_scheme: ColorScheme;
  /** Fixed series colors keyed by the series name; unset series take the palette in order. */
  series_colors: Record<string, string>;
  x_title: string;
  y_title: string;
  y_min: number | null;
  y_max: number | null;
  y_log: boolean;
  legend: "auto" | "right" | "bottom" | "hidden";
  bins: number;
  /** Counter: the value field, an optional comparison field and which row supplies them. */
  counter_row: "first" | "last";
  counter_compare: FieldRef | null;
  /** Table */
  columns: TableColumn[];
  page_size: number;
  /** Pivot */
  pivot_rows: FieldRef[];
  pivot_cols: FieldRef[];
  pivot_values: FieldRef[];
  pivot_totals: boolean;
  /** Sunburst: hierarchy fields, center ring first (one to three). */
  levels: FieldRef[];
  /** Map: points at latitude and longitude, or regions shaded by a value. `region` is the region key of a choropleth and the optional label of a point. */
  map_mode: "choropleth" | "points";
  map_geometry: "world" | "us-states";
  region: FieldRef | null;
  lat: FieldRef | null;
  lon: FieldRef | null;
};

export type FilterKind = "single" | "multiple" | "date" | "date_range" | "text" | "range";
export type FilterBinding =
  | { kind: "field"; dataset_id: string; field: string }
  | { kind: "param"; dataset_id: string; param: string };
export type FilterConfig = {
  kind: FilterKind;
  bindings: FilterBinding[];
  allow_all: boolean;
  /** Offer only values that remain after the other filters on the same datasets are applied. */
  cascade: boolean;
  /** Default selection serialized: "" (All), a value, JSON array for multiple, "from..to" for ranges. */
  default: string;
};

export type WidgetType = "visualization" | "text" | "filter" | "image";

export type Widget = {
  id: string;
  type: WidgetType;
  title: string;
  show_title: boolean;
  description: string;
  show_description: boolean;
  x: number;
  y: number;
  w: number;
  h: number;
  dataset_id?: string;
  viz?: Viz;
  text?: string;
  image?: { url: string; alt: string; fit: "contain" | "cover" };
  filter?: FilterConfig;
};

export type Page = { id: string; name: string; widgets: Widget[] };

export type Definition = {
  version: 2;
  datasets: Dataset[];
  pages: Page[];
  /** Filter widgets that apply to every page. */
  global_filters: Widget[];
  /** `theme` is the dashboard chart theme (palette and, for Light and Dark, the surface); missing means Default. */
  settings: { canvas_width: "fluid" | "fixed"; theme?: ChartTheme };
};

type Certification = "certified" | "deprecated" | null;

export type DashboardSummary = {
  id: string;
  name: string;
  owner: string;
  starred: boolean;
  published: boolean;
  published_at: number | null;
  created_at: number;
  updated_at: number;
  opened_at: number | null;
  open_count: number;
  /** Discover metadata merged in by the list endpoint. */
  certification: Certification;
  tags: Record<string, string>;
  domain: string | null;
  schedules: number;
  credentials: "publisher" | "viewer";
  /** The highest level the caller may use (the buttons follow it; the server decides). Sent by the list and detail endpoints. */
  my_level?: "CAN_VIEW" | "CAN_EDIT" | "CAN_MANAGE";
};

/** What a dashboard file import could not map: `not_imported` was left out, `adjusted` was kept but changed. */
export type ImportReport = { not_imported: { item: string; reason: string }[]; adjusted: { item: string; reason: string }[] };

/** `editable` is false for principals who may only view: their `draft` is the published definition. */
export type DashboardFull = DashboardSummary & { draft: Definition; draft_rev: number; published_definition: Definition | null; refreshed_at: number | null; editable: boolean };

export type DataResult = { columns: string[]; rows: unknown[][]; truncated: boolean; ms?: number };
export type DataState = { status: "loading" } | { status: "ok"; data: DataResult } | { status: "error"; message: string };
export type DataStates = Record<string, DataState>;

/** Selected value of a filter widget, keyed by widget id. Strings for single/text/date, arrays for multiple, [lo, hi] for ranges. */
export type FilterValue = string | string[] | null;
export type FilterValues = Record<string, FilterValue>;

/** A selection made by clicking a chart mark: the other widgets on the same dataset keep only rows whose `ref` field shows `label`. */
export type CrossFilter = { dataset_id: string; ref: FieldRef; label: string };
/** Active cross filters keyed by the widget the click happened in (that widget itself stays unfiltered). */
export type CrossFilters = Record<string, CrossFilter>;

export type Schedule = {
  id: number;
  name: string;
  cron: string;
  timezone: string;
  paused: boolean;
  next_run_at: number | null;
  /** Destination ids and email addresses; only people who can edit the dashboard receive the list. */
  subscribers: string[];
  /** Whether the signed-in person's own email is on the list. */
  subscribed: boolean;
  subject: string;
  use_filters: boolean;
  filter_values: FilterValues;
  /** Email subscribers get a PDF snapshot; `pdf_pages` are the dashboard page ids in it, in order (none means every page). */
  attach_pdf: boolean;
  pdf_pages: string[];
  last_run: { id: number; status: string; start_time: number | null; end_time: number | null; error: string | null } | null;
};

/** Dashboard Insights (`POST /api/dashboards/{id}/insights`): the findings the AI model wrote for a page or one chart of the published dashboard. */
type InsightKind = "trend" | "outlier" | "comparison" | "note";
export type InsightCard = { title: string; kind: InsightKind; text: string; widget_id: string | null; evidence: string[] };
export type Insights = { cards: InsightCard[]; model: string; notes: string[]; charts: number };
/** What the person asked about, taken when they chose Insights: a page or one chart, with the filter selections at that moment. */
export type InsightsRequest = { pageId: string; pageName: string; widget: { id: string; title: string } | null; filters: FilterValues; charts: Record<string, string> };
