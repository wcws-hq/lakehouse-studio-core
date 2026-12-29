// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { emptyViz, fieldRef } from "./charts/defaults";
import { emptyDefinition } from "./normalize";
import type { Dataset, Definition, FilterConfig, Viz, Widget } from "./types";

export type Template = { id: string; name: string; description: string; charts: string[]; build: () => Definition };

const uid = () => crypto.randomUUID().slice(0, 8);

/** Inline generated data, so a template works on any workspace without needing tables. Marked as sample data in the dataset name. */
const SALES_SQL = `SELECT r.region, p.product, m.month,
       (ascii(r.region) * 7 + ascii(p.product) * 3 + m.month * 11) % 90 + 10 AS units,
       ((ascii(r.region) * 7 + ascii(p.product) * 3 + m.month * 11) % 90 + 10) * p.price AS revenue
FROM (VALUES ('North'), ('South'), ('East'), ('West')) AS r(region)
CROSS JOIN (VALUES ('Alpha', 12.5), ('Beta', 20.0), ('Gamma', 8.25)) AS p(product, price)
CROSS JOIN (VALUES (1), (2), (3), (4), (5), (6)) AS m(month)`;

function dataset(name: string, sql: string): Dataset {
  return { id: uid(), name, sql, catalog: "", schema: "", params: [] };
}

function widget(type: Widget["type"], rect: [number, number, number, number], extra: Partial<Widget>): Widget {
  const [x, y, w, h] = rect;
  return { id: uid(), type, title: "", show_title: type === "filter" || type === "visualization", description: "", show_description: false, x, y, w, h, ...extra };
}

const f = fieldRef;
const viz = (chart: Viz["chart"], patch: Partial<Viz>): Viz => ({ ...emptyViz(chart), ...patch });
const filter = (kind: FilterConfig["kind"], dsId: string, field: string): FilterConfig => ({ kind, bindings: [{ kind: "field", dataset_id: dsId, field }], allow_all: true, cascade: true, default: "" });

function salesOverview(): Definition {
  const ds = dataset("Sample sales (generated)", SALES_SQL);
  const def = emptyDefinition();
  def.datasets = [ds];
  def.pages[0].name = "Sales overview";
  def.pages[0].widgets = [
    widget("text", [0, 0, 6, 1], { text: "## Sales overview\nGenerated sample data. Use the filters to narrow every chart.", show_title: false }),
    widget("filter", [0, 1, 2, 2], { title: "Region", filter: filter("multiple", ds.id, "region") }),
    widget("filter", [2, 1, 2, 2], { title: "Product", filter: filter("multiple", ds.id, "product") }),
    widget("visualization", [4, 1, 2, 2], { title: "Total units", dataset_id: ds.id, viz: viz("counter", { y: [f("units", { agg: "sum" })] }) }),
    widget("visualization", [0, 3, 3, 6], { title: "Units by region and product", dataset_id: ds.id, viz: viz("heatmap", { x: f("region"), y: [f("product")], color: f("units", { agg: "sum" }), labels: true, color_scheme: "blues" }) }),
    widget("visualization", [3, 3, 3, 6], { title: "Revenue by month", dataset_id: ds.id, viz: viz("line", { x: f("month"), y: [f("revenue", { agg: "sum" })], color: f("region") }) }),
    widget("visualization", [0, 9, 6, 5], { title: "Details", dataset_id: ds.id, viz: viz("table", {}) }),
  ];
  return def;
}

function pivotAndCombo(): Definition {
  const ds = dataset("Sample sales (generated)", SALES_SQL);
  const def = emptyDefinition();
  def.datasets = [ds];
  def.pages[0].name = "Product mix";
  def.pages[0].widgets = [
    widget("filter", [0, 0, 2, 2], { title: "Region", filter: { ...filter("single", ds.id, "region"), cascade: true } }),
    widget("filter", [2, 0, 2, 2], { title: "Months", filter: filter("range", ds.id, "month") }),
    widget("visualization", [0, 2, 3, 6], { title: "Units and revenue by month", dataset_id: ds.id, viz: viz("combo", { x: f("month"), y: [f("units", { agg: "sum" }), f("revenue", { agg: "sum" })], series_kind: { units: "bar", revenue: "line" } }) }),
    widget("visualization", [3, 2, 3, 6], { title: "Units by product", dataset_id: ds.id, viz: viz("pie", { x: f("product"), y: [f("units", { agg: "sum" })] }) }),
    widget("visualization", [0, 8, 6, 5], { title: "Region by product", dataset_id: ds.id, viz: viz("pivot", { pivot_rows: [f("region")], pivot_cols: [f("product")], pivot_values: [f("units", { agg: "sum" })], pivot_totals: true }) }),
  ];
  return def;
}

export const TEMPLATES: Template[] = [
  { id: "sales", name: "Sales overview", description: "Heatmap, line chart, counter and table over generated sales data, with multi-select filters that narrow each other.", charts: ["Heatmap", "Line", "Counter", "Table", "Filters"], build: salesOverview },
  { id: "mix", name: "Product mix", description: "Combo chart, pie and pivot table with a single-value filter and a range slider.", charts: ["Combo", "Pie", "Pivot", "Range slider"], build: pivotAndCombo },
  { id: "blank", name: "Blank dashboard", description: "An empty dashboard with one page.", charts: [], build: emptyDefinition },
];
