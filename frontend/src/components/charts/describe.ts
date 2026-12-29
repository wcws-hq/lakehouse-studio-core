// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { specToTable } from "./build";
import { exactNumber } from "./format";
import type { MapPlacement } from "./geo/regions";
import { unplacedNote } from "./geo/regions";
import { MAX_WORDS } from "./wordcloud-layout";
import type { SpecTable, VizSpec } from "./spec";

/** Chart types whose picture is not readable by assistive technology and that therefore get a summary and a table view. */
export function hasTableView(spec: VizSpec | null): boolean {
  return spec?.type === "sunburst" || spec?.type === "wordcloud" || spec?.type === "map" || (spec?.type === "heatmap" && spec.tableView === true);
}

/** The row with the highest numeric value in the given column, or null. */
function top(rows: (string | number | null)[][], col: number): (string | number | null)[] | null {
  let best: (string | number | null)[] | null = null;
  for (const r of rows) {
    const v = r[col];
    if (typeof v === "number" && (best === null || v > (best[col] as number))) best = r;
  }
  return best;
}

/** What a screen reader hears for the chart: its kind and, as `detail`, how much it holds and its top value. Null for types without a table view. */
export function describeSpec(spec: VizSpec): { kind: string; detail: string } | null {
  if (!hasTableView(spec)) return null;
  const table = specToTable(spec);
  const fmt = "format" in spec && spec.format ? spec.format : exactNumber;
  const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
  const highest = (col: number, name: (row: (string | number | null)[]) => string | number | null) => {
    const best = top(table.rows, col);
    return best ? ` ${name(best)}, ${fmt(best[col] as number)}.` : "";
  };
  switch (spec.type) {
    case "sunburst":
      return { kind: "Sunburst chart", detail: `${plural(table.rows.length, "segment", "segments")} in ${plural(spec.nodes.length, "top level group", "top level groups")}.${highest(1, (r) => `Largest segment: ${r[0]}`)}` };
    case "heatmap": {
      const best = spec.cells.reduce<(typeof spec.cells)[number] | null>((m, c) => (c.value !== null && (m === null || c.value > (m.value as number)) ? c : m), null);
      return { kind: "Heatmap", detail: `${plural(spec.ys.length, "row", "rows")} by ${plural(spec.xs.length, "column", "columns")}.${best ? ` Highest: ${spec.ys[best.y]}, ${spec.xs[best.x]}, ${fmt(best.value as number)}.` : ""}` };
    }
    case "wordcloud":
      return { kind: "Word cloud", detail: `${plural(table.rows.length, "word", "words")}.${highest(1, (r) => `Most frequent: ${r[0]}`)}` };
    case "map": {
      if (spec.mode === "points") return { kind: "Point map of the world", detail: `${plural(table.rows.length, "point", "points")}.${highest(3, (r) => `Highest: ${r[0] || `${r[1]}, ${r[2]}`}`)}` };
      return { kind: spec.geometry === "us-states" ? "Map of US states" : "Map of world countries", detail: `${plural(table.rows.length, "region", "regions")}.${highest(1, (r) => `Highest: ${r[0]}`)}` };
    }
    default:
      return null;
  }
}

/** The status line under a chart: what the picture leaves out. `full` is the longer text for a tooltip. */
export function statusNote(spec: VizSpec, placement: MapPlacement | null, wordsPlaced: number | null): { text: string | null; full?: string } {
  if (spec.type === "map" && placement) {
    const note = unplacedNote(spec, placement);
    if (!note) return { text: null };
    const list = (n: number) => `${placement.unplaced.slice(0, n).join(", ")}${placement.unplaced.length > n ? ", and more" : ""}`;
    return { text: spec.mode === "choropleth" ? `${note}: ${list(6)}` : note, full: `${note}: ${list(40)}` };
  }
  if (spec.type === "wordcloud" && wordsPlaced !== null && wordsPlaced < spec.words.length) {
    return { text: `Showing ${wordsPlaced} of ${spec.words.length} words${spec.words.length > MAX_WORDS ? ` (at most ${MAX_WORDS})` : ""}. View as table for all of them.` };
  }
  return { text: null };
}

/** The table shown by View as table. A heatmap is a matrix (rows by columns, values as drawn); a choropleth gets a column saying which keys are on the map. */
export function viewTable(spec: VizSpec, placement: MapPlacement | null): SpecTable {
  if (spec.type === "heatmap") {
    const fmt = spec.format ?? exactNumber;
    const grid = new Map(spec.cells.map((c) => [`${c.x}:${c.y}`, c.value]));
    const cell = (x: number, y: number) => {
      const v = grid.get(`${x}:${y}`);
      return v === null || v === undefined ? null : fmt(v);
    };
    return { columns: [spec.y?.title ?? "", ...spec.xs], rows: spec.ys.map((label, y) => [label, ...spec.xs.map((_, x) => cell(x, y))]) };
  }
  const table = specToTable(spec);
  if (spec.type !== "map" || spec.mode !== "choropleth" || !placement || placement.unplaced.length === 0) return table;
  const missing = new Set(placement.unplaced);
  return { columns: [...table.columns, "On the map"], rows: table.rows.map((r) => [...r, missing.has(String(r[0])) ? "No" : "Yes"]) };
}
