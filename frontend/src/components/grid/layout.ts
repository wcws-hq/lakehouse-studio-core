// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import {
  columnFilteringFeature,
  columnPinningFeature,
  columnResizingFeature,
  columnSizingFeature,
  columnVisibilityFeature,
  rowSortingFeature,
  tableFeatures,
  type Column,
  type ReactTable,
} from "@tanstack/react-table";
import type { ColumnKind } from "./kinds";

/**
 * The table owns column state only: sizes, pinning, visibility, sort order and filter values.
 * Rows never enter it. At 100k rows a row object per record costs more than the grid is worth,
 * so filtering and sorting run in model.ts on index arrays and the table is given no data.
 */
export const gridFeatures = tableFeatures({ columnSizingFeature, columnResizingFeature, columnPinningFeature, columnVisibilityFeature, rowSortingFeature, columnFilteringFeature });
export type GridFeatures = typeof gridFeatures;
/** The table is never given rows, so its row type is a placeholder. */
export type TableRow = unknown[];
export type GridTable = ReactTable<GridFeatures, TableRow>;

export const ROW_H = 28;
export const HEAD_H = 34;
export const MIN_COL = 48;
export const MAX_COL = 1200;

export type LayoutColumn = {
  /** Position in display order, which is also the column index of a selection. */
  visual: number;
  /** Index into the columns passed to the grid. */
  src: number;
  id: string;
  width: number;
  kind: ColumnKind;
  pin: "start" | "end" | null;
  /** `left` for start-pinned columns, `right` for end-pinned ones, in px. */
  offset: number;
  /** First column of its pinned group that touches the scrolling area. */
  edge: boolean;
};

export type Layout = {
  start: LayoutColumn[];
  center: LayoutColumn[];
  end: LayoutColumn[];
  all: LayoutColumn[];
  gutter: number;
  startWidth: number;
  endWidth: number;
  /** Width of the scrolling columns only. */
  centerWidth: number;
  total: number;
};

/** Columns in display order: pinned left, scrolling, pinned right. Call after the state it depends on changed. */
export function buildLayout(table: GridTable, kinds: readonly ColumnKind[], gutter: number): Layout {
  const make = (cols: Column<GridFeatures, TableRow, unknown>[], pin: LayoutColumn["pin"]): LayoutColumn[] =>
    cols.map((c) => ({ visual: 0, src: Number(c.id), id: c.id, width: c.getSize(), kind: kinds[Number(c.id)], pin, offset: 0, edge: false }));
  const start = make(table.getStartVisibleLeafColumns(), "start");
  const center = make(table.getCenterVisibleLeafColumns(), null);
  const end = make(table.getEndVisibleLeafColumns(), "end");
  let left = gutter;
  for (const c of start) { c.offset = left; left += c.width; }
  let right = 0;
  for (let i = end.length - 1; i >= 0; i--) { end[i].offset = right; right += end[i].width; }
  if (start.length > 0) start[start.length - 1].edge = true;
  if (end.length > 0) end[0].edge = true;
  const all = [...start, ...center, ...end];
  all.forEach((c, i) => { c.visual = i; });
  const startWidth = left - gutter;
  const centerWidth = center.reduce((a, c) => a + c.width, 0);
  return { start, center, end, all, gutter, startWidth, endWidth: right, centerWidth, total: gutter + startWidth + centerWidth + right };
}
