// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef } from "react";
import { DataGrid, type GridHandle } from "@/components/grid";
import { ExportMenu, type FullSource } from "@/components/export";

/**
 * Rows of a small result: a compact DataGrid without the toolbar, and a Download menu above it (`download={false}` leaves it out for a
 * parent that has its own). Columns are names only unless `types` is given; types are otherwise guessed from the values.
 * `full` is the statement behind the rows when it is known, which adds "Download full result".
 */
export default function ResultTable({ columns, types, rows, truncated = false, maxHeight = 360, fileName = "results", full, download = true }:
  { columns: string[]; types?: string[]; rows: unknown[][]; truncated?: boolean; maxHeight?: number | string; fileName?: string; full?: FullSource | null; download?: boolean }) {
  const grid = useRef<GridHandle>(null);
  const cols = useMemo(() => columns.map((name, i) => ({ name, type: types?.[i] })), [columns, types]);
  const view = () => grid.current?.view() ?? { columns: cols, rows };
  return (
    <div className={maxHeight === "100%" ? "flex h-full min-h-0 flex-col" : undefined}>
      {download && columns.length > 0 && (
        <div className="flex h-7 shrink-0 items-center justify-end">
          <ExportMenu frame={view} fileName={fileName} full={full} variant="button" />
        </div>
      )}
      <DataGrid ref={grid} columns={cols} rows={rows} truncated={truncated} maxHeight={maxHeight} toolbar={false} />
    </div>
  );
}
