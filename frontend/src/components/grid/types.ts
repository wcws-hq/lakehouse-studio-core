// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Ref } from "react";
import type { FullSource } from "@/components/export";

export type GridColumn = { name: string; /** SQL type such as INTEGER or TIMESTAMP; guessed from the values when absent. */ type?: string };

/** Rows in the data and rows after filters. */
export type GridCounts = { total: number; shown: number };

/** Imperative access for a parent that owns the surrounding chrome (download buttons, counts). */
export type GridHandle = {
  /** What is on screen: filtered and sorted rows, visible columns in display order. */
  view(): { columns: GridColumn[]; rows: unknown[][] };
  resetView(): void;
};

export type DataGridProps = {
  columns: readonly GridColumn[];
  /** One array of cell values per row, in the order of `columns`. */
  rows: readonly (readonly unknown[])[];
  /** Cap on the grid height. Without it the grid fills its parent, which needs a height. */
  maxHeight?: number | string;
  /** True, or a message, when the data is a cut-off of a longer result. */
  truncated?: boolean | string;
  /** Search box, filters, column list, the Download menu and reset above the grid. Default true. */
  toolbar?: boolean;
  /** The Download menu: base file name, and the statement to run again for "Download full result" when it is known. `false` leaves the menu
   * out for a parent that shows its own. */
  download?: false | { fileName?: string; full?: FullSource | null };
  /** Row counts below the grid. Turn off when the parent renders its own footer from onViewChange. Default true. */
  footer?: boolean;
  onViewChange?: (counts: GridCounts) => void;
  ref?: Ref<GridHandle>;
};
