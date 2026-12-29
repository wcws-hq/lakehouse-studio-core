// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ScaleId } from "./palettes";

/**
 * VizSpec: the single description of a chart that every consumer produces and `buildOption` turns into an ECharts option.
 * It holds already aggregated data. Each feature maps its own saved configuration to a VizSpec with a small loader
 * (dashboard Viz, SQL VizConfig, notebook Viz, ML chart config) so saved visualizations keep rendering unchanged.
 */

export type LegendMode = "auto" | "right" | "bottom" | "hidden";
export type ValueFmt = (v: number) => string;
export type TipExtra = { label: string; value: string };

export type AxisSpec = {
  title?: string;
  format?: ValueFmt;
  min?: number | null;
  max?: number | null;
  log?: boolean;
  hide?: boolean;
  hideLabels?: boolean;
  /** Ticks fall on whole numbers only (counts of items). */
  integer?: boolean;
};

type CartesianKind = "bar" | "line" | "area";

export type CartesianSeries = {
  name: string;
  kind: CartesianKind;
  /** One value per category, aligned with `CartesianSpec.categories`. */
  values?: (number | null)[];
  /** Explicit points for value and time x axes. Series may have different x values. */
  points?: [number, number | null][];
  /** Fixed color; unset series take the palette in order. */
  color?: string;
  axis?: "left" | "right";
  /** Formats this series in tooltips and labels. */
  format?: ValueFmt;
  /** Excluded from the stack (a line or area drawn over stacked bars). */
  unstacked?: boolean;
  width?: number;
  opacity?: number;
  dashed?: boolean;
  /** "auto" shows point markers on short series. */
  symbols?: "auto" | "always" | "never";
  /** Left out of the legend and the tooltip (reference or raw ghost lines). */
  quiet?: boolean;
  /** Draws a line or area as steps (a count that changes at moments in time). */
  step?: "start" | "middle" | "end";
};

export type CartesianSpec = {
  type: "cartesian";
  categories?: string[];
  xKind?: "category" | "value" | "time";
  series: CartesianSeries[];
  stack: "none" | "stacked" | "percent";
  horizontal?: boolean;
  x?: AxisSpec;
  y?: AxisSpec;
  yRight?: AxisSpec;
  legend: LegendMode;
  labels?: boolean;
  smooth?: boolean;
  /** Wheel and drag zoom plus a slider. */
  zoom?: boolean;
  /** Gap between category groups, as a percentage string such as "20%". */
  categoryGap?: string;
  /** Extra tooltip rows per category index. */
  extras?: TipExtra[][];
  /** Draws a series across missing values. */
  connectNulls?: boolean;
  /** Tooltip title formatter for value axes. */
  tipTitle?: (x: number) => string;
  /** Orders tooltip rows by value, for charts with many series (run curves). Default is series order. */
  tipSort?: "desc" | "asc";
};

type ScatterPoint = { x: number; y: number; size?: number | null; id?: string; extras?: TipExtra[] };
export type ScatterGroup = { name: string; color?: string; points: ScatterPoint[] };

export type ScatterSpec = {
  type: "scatter";
  groups: ScatterGroup[];
  x?: AxisSpec & { temporal?: boolean };
  y?: AxisSpec;
  legend: LegendMode;
  /** Marker size range in pixels when points carry a size. */
  sizeRange?: [number, number];
  /** Tooltip titles for the two axes (defaults to axis titles). */
  tipFormatX?: ValueFmt;
  tipFormatY?: ValueFmt;
};

type PieSlice = { name: string; value: number; color?: string };
export type PieSpec = {
  type: "pie";
  slices: PieSlice[];
  format?: ValueFmt;
  valueTitle?: string;
  legend: LegendMode;
  labels?: boolean;
  donut?: boolean;
};

export type HeatCell = { x: number; y: number; value: number | null; extras?: TipExtra[] };
export type HeatmapSpec = {
  type: "heatmap";
  xs: string[];
  ys: string[];
  cells: HeatCell[];
  min: number;
  max: number;
  scale: ScaleId;
  /** Show the color legend bar. */
  legend: boolean;
  labels?: boolean;
  format?: ValueFmt;
  valueTitle?: string;
  x?: AxisSpec;
  y?: AxisSpec;
  /** Adds the "View as table" toggle and a screen reader summary (a matrix of the cells). Set by charts whose numbers matter more than the colors, such as cohorts. */
  tableView?: boolean;
};

type FunnelStage = { name: string; value: number; color?: string };
export type FunnelSpec = { type: "funnel"; stages: FunnelStage[]; format?: ValueFmt; valueTitle?: string; labels?: boolean; legend: LegendMode };

export type BoxSpec = {
  type: "box";
  categories: string[];
  /** [min, q1, median, q3, max] per category. */
  boxes: [number, number, number, number, number][];
  /** [category index, value]. */
  outliers?: [number, number][];
  name?: string;
  color?: string;
  x?: AxisSpec;
  y?: AxisSpec;
};

export type TreeNode = { name: string; value?: number; children?: TreeNode[]; color?: string };
export type TreemapSpec = { type: "treemap"; nodes: TreeNode[]; format?: ValueFmt; valueTitle?: string };

export type SankeySpec = {
  type: "sankey";
  nodes: { name: string }[];
  links: { source: string; target: string; value: number }[];
  format?: ValueFmt;
  valueTitle?: string;
};

export type SunburstSpec = { type: "sunburst"; nodes: TreeNode[]; format?: ValueFmt; valueTitle?: string };

export type WordCloudSpec = {
  type: "wordcloud";
  /** Already aggregated and ordered by value, largest first. */
  words: { text: string; value: number; color?: string }[];
  format?: ValueFmt;
  valueTitle?: string;
};

/** Built-in geometry only: no tile service is ever contacted. `regions` keys are ISO 3166 codes (alpha-2, alpha-3, or a US state code / name) or names. */
export type MapSpec = {
  type: "map";
  mode: "choropleth" | "points";
  geometry: "world" | "us-states";
  regions?: { key: string; value: number | null }[];
  points?: { lat: number; lon: number; value?: number | null; name?: string }[];
  scale: ScaleId;
  legend: boolean;
  format?: ValueFmt;
  valueTitle?: string;
};

export type ParallelAxis = {
  name: string;
  kind: "value" | "category";
  categories?: string[];
  min?: number;
  max?: number;
  log?: boolean;
};
export type ParallelRow = { id: string; name: string; values: (number | string | null)[]; color?: string };

export type ParallelSpec = {
  type: "parallel";
  axes: ParallelAxis[];
  rows: ParallelRow[];
  /** Index of a value axis whose numbers color the lines through a visual map; otherwise each row uses its own color. */
  colorAxis?: number | null;
  colorScale?: ScaleId;
  /** Ids of rows drawn dimmed (filtered out elsewhere). */
  mutedIds?: ReadonlySet<string>;
};

export type VizSpec = CartesianSpec | ScatterSpec | PieSpec | HeatmapSpec | FunnelSpec | BoxSpec | TreemapSpec | SankeySpec | SunburstSpec | WordCloudSpec | MapSpec | ParallelSpec;

/** Everything is a plain table when exported. */
export type SpecTable = { columns: string[]; rows: (string | number | null)[][] };
