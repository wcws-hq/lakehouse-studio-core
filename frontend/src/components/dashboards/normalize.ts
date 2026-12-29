// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { normalizeChartTheme, type ChartTheme } from "@/components/charts";
import { emptyViz, fieldRef } from "./charts/defaults";
import type { ChartType, Dataset, DatasetParam, Definition, FilterConfig, Page, Viz, Widget } from "./types";

export const GRID_COLS = 6;
export const ROW_HEIGHT = 52;
export const GRID_GAP = 8;

const uid = () => crypto.randomUUID().slice(0, 8);

export function emptyDefinition(): Definition {
  return { version: 2, datasets: [], pages: [{ id: uid(), name: "Untitled page", widgets: [] }], global_filters: [], settings: { canvas_width: "fluid" } };
}

/** Names used as `:name` parameters in SQL outside of strings, comments and :: casts. */
export function sqlParamNames(sql: string): string[] {
  const stripped = sql.replace(/'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|\/\*[\s\S]*?\*\/|::/g, " ");
  const out = new Set<string>();
  for (const m of stripped.matchAll(/:([A-Za-z_][A-Za-z0-9_]*)/g)) out.add(m[1]);
  return [...out];
}

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const str = (v: unknown, d = "") => (typeof v === "string" ? v : d);
const int = (v: unknown, d: number) => (typeof v === "number" && Number.isFinite(v) ? Math.round(v) : d);

function upgradeViz(raw: Obj | undefined): Viz | undefined {
  if (!raw) return undefined;
  const chart = (str(raw.chart, "bar") as ChartType);
  const base = emptyViz(chart);
  if (typeof raw.x === "string" || (Array.isArray(raw.y) && raw.y.length > 0 && raw.y.every((y) => typeof y === "string"))) {
    // legacy encoding: x and y are column names, agg applies to every y
    const agg = (str(raw.agg, "none") as Viz["y"][number]["agg"]);
    const x = str(raw.x);
    const ys = Array.isArray(raw.y) ? (raw.y as string[]) : [];
    return { ...base, x: x ? fieldRef(x) : null, y: ys.map((y) => fieldRef(y, { agg })) };
  }
  return { ...base, ...(raw as Partial<Viz>) };
}

function upgradeFilter(raw: Obj, datasets: Dataset[]): FilterConfig {
  if (typeof raw.control === "string") {
    const param = str(raw.param);
    const bindings: FilterConfig["bindings"] = [];
    const optDs = str(raw.options_dataset_id);
    const optCol = str(raw.options_column);
    if (raw.control === "dropdown" && optDs && optCol) bindings.push({ kind: "field", dataset_id: optDs, field: optCol });
    if (param) for (const d of datasets) if (sqlParamNames(d.sql).includes(param)) bindings.push({ kind: "param", dataset_id: d.id, param });
    return { kind: raw.control === "dropdown" ? "single" : "text", bindings, allow_all: true, cascade: true, default: str(raw.default) };
  }
  return raw as unknown as FilterConfig;
}

function upgradeWidget(raw: Obj, datasets: Dataset[], legacy: boolean): Widget {
  const type = str(raw.type, "text") as Widget["type"];
  const title = str(raw.title);
  const w: Widget = {
    id: str(raw.id, uid()), type, title, show_title: typeof raw.show_title === "boolean" ? raw.show_title : title.trim() !== "",
    description: str(raw.description), show_description: raw.show_description === true,
    x: int(raw.x, 0), y: int(raw.y, 0), w: int(raw.w, 3), h: int(raw.h, 4),
  };
  if (legacy) {
    w.x = Math.min(GRID_COLS - 1, Math.floor(w.x / 2));
    w.w = Math.max(1, Math.min(GRID_COLS - w.x, Math.round(w.w / 2)));
    w.y = Math.round((w.y * 40) / 60);
    w.h = Math.max(1, Math.round((w.h * 40) / 60));
  }
  w.w = Math.max(1, Math.min(GRID_COLS, w.w));
  w.x = Math.max(0, Math.min(GRID_COLS - w.w, w.x));
  if (typeof raw.dataset_id === "string" && datasets.some((d) => d.id === raw.dataset_id)) w.dataset_id = raw.dataset_id; // a deleted dataset leaves the widget unbound instead of loading forever
  if (type === "visualization") w.viz = upgradeViz(isObj(raw.viz) ? raw.viz : undefined) ?? emptyViz("bar");
  if (type === "text") w.text = str(raw.text);
  if (type === "image") w.image = isObj(raw.image) ? (raw.image as Widget["image"]) : { url: "", alt: "", fit: "contain" };
  if (type === "filter") w.filter = isObj(raw.filter) ? upgradeFilter(raw.filter, datasets) : { kind: "single", bindings: [], allow_all: true, cascade: true, default: "" };
  return w;
}

/** Accepts a stored definition of any version (or garbage) and returns a complete version 2 definition. */
export function normalizeDefinition(raw: unknown): Definition {
  if (!isObj(raw)) return emptyDefinition();
  const legacy = raw.version !== 2;
  const datasets: Dataset[] = (Array.isArray(raw.datasets) ? raw.datasets : []).filter(isObj).map((d) => {
    const sql = str(d.sql);
    let params: DatasetParam[] = Array.isArray(d.params) ? (d.params as DatasetParam[]) : [];
    if (legacy) params = sqlParamNames(sql).map((name) => ({ name, type: "string" as const, default: "", multiple: false }));
    return { id: str(d.id, uid()), name: str(d.name, "Untitled dataset"), sql, catalog: str(d.catalog), schema: str(d.schema), params };
  });
  let pages: Page[];
  if (legacy) {
    const widgets = (Array.isArray(raw.widgets) ? raw.widgets : []).filter(isObj).map((w) => upgradeWidget(w, datasets, true));
    pages = [{ id: uid(), name: "Untitled page", widgets }];
    // legacy filters kept their default on the filter; mirror it into the matching dataset parameters
    for (const w of widgets) {
      if (w.type !== "filter" || !w.filter) continue;
      for (const b of w.filter.bindings) {
        if (b.kind !== "param") continue;
        const p = datasets.find((d) => d.id === b.dataset_id)?.params.find((q) => q.name === b.param);
        if (p) p.default = w.filter.default;
      }
    }
  } else {
    pages = (Array.isArray(raw.pages) ? raw.pages : []).filter(isObj).map((p) => ({
      id: str(p.id, uid()), name: str(p.name, "Untitled page"),
      widgets: (Array.isArray(p.widgets) ? p.widgets : []).filter(isObj).map((w) => upgradeWidget(w, datasets, false)),
    }));
  }
  if (pages.length === 0) pages = [{ id: uid(), name: "Untitled page", widgets: [] }];
  const globals = (Array.isArray(raw.global_filters) ? raw.global_filters : []).filter(isObj).map((w) => upgradeWidget(w, datasets, false));
  const s = isObj(raw.settings) ? raw.settings : {};
  const theme = normalizeChartTheme(s.theme);
  return {
    version: 2, datasets, pages, global_filters: globals,
    settings: { canvas_width: s.canvas_width === "fixed" ? "fixed" : "fluid", ...(theme.id === "default" ? {} : { theme }) },
  };
}

/** The chart theme saved with a dashboard; Default when none is set. */
export function dashboardTheme(def: Definition | null): ChartTheme {
  return normalizeChartTheme(def?.settings.theme);
}
