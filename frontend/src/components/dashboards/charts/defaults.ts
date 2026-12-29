// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ChartType, FieldRef, ValueFormat, Viz } from "../types";

export const CHART_LABELS: Record<ChartType, string> = {
  area: "Area",
  bar: "Bar",
  box: "Box plot",
  cohort: "Cohort",
  combo: "Combo",
  counter: "Counter",
  funnel: "Funnel",
  heatmap: "Heatmap",
  histogram: "Histogram",
  line: "Line",
  map: "Map",
  pie: "Pie",
  pivot: "Pivot",
  sankey: "Sankey",
  scatter: "Scatter",
  sunburst: "Sunburst",
  table: "Table",
  treemap: "Treemap",
  wordcloud: "Word cloud",
};

export function defaultFormat(): ValueFormat {
  return { type: "auto", decimals: null, thousands: true, prefix: "", suffix: "" };
}

export function fieldRef(field: string, patch: Partial<FieldRef> = {}): FieldRef {
  return { field, agg: "none", label: "", sort: "none", bin: "none", format: defaultFormat(), ...patch };
}

export function emptyViz(chart: ChartType): Viz {
  return {
    chart,
    x: null,
    y: [],
    series_kind: {},
    color: null,
    size: null,
    tooltip: [],
    facet: null,
    labels: false,
    stacking: "grouped",
    swap_axes: false,
    color_scheme: "blues",
    series_colors: {},
    x_title: "",
    y_title: "",
    y_min: null,
    y_max: null,
    y_log: false,
    legend: "auto",
    bins: 10,
    counter_row: "first",
    counter_compare: null,
    columns: [],
    page_size: 25,
    pivot_rows: [],
    pivot_cols: [],
    pivot_values: [],
    pivot_totals: false,
    levels: [],
    map_mode: "choropleth",
    map_geometry: "world",
    region: null,
    lat: null,
    lon: null,
  };
}

export type EncodingSpec = { x: boolean; y: "none" | "one" | "many"; color: "none" | "optional" | "required"; size: boolean };

/** Which encoding slots the config panel shows for a chart type. Counter, table, pivot, sunburst and map use their own dedicated settings. */
export function requiredEncodings(chart: ChartType): EncodingSpec {
  switch (chart) {
    case "bar":
    case "line":
    case "area":
      return { x: true, y: "many", color: "optional", size: false };
    case "combo":
      return { x: true, y: "many", color: "none", size: false };
    case "scatter":
      return { x: true, y: "one", color: "optional", size: true };
    case "pie":
    case "funnel":
      return { x: true, y: "one", color: "none", size: false };
    case "histogram":
      return { x: true, y: "none", color: "none", size: false };
    case "box":
      return { x: true, y: "one", color: "none", size: false };
    case "treemap":
      return { x: true, y: "one", color: "optional", size: false };
    case "sankey":
      return { x: true, y: "one", color: "required", size: false };
    case "heatmap":
      return { x: true, y: "one", color: "required", size: false };
    case "cohort":
      return { x: true, y: "one", color: "required", size: true };
    case "wordcloud":
      return { x: true, y: "one", color: "none", size: false };
    case "sunburst":
    case "map":
    case "counter":
      return { x: false, y: "one", color: "none", size: false };
    case "table":
    case "pivot":
      return { x: false, y: "none", color: "none", size: false };
  }
}
