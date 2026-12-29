// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import PivotView from "@/components/dashboards/charts/PivotView";
import type { ExecResult, VizConfig } from "../types";
import { dashboardData, pivotViz } from "./bridge";
import { cappedNotice } from "./built";
import { LIMITS } from "./limits";
import { aggTitle, xLabel } from "./model";

type Result = Pick<ExecResult, "columns" | "rows">;

/** Rows whose key (the values of `columns` joined) is one of the `limit` most common keys, or all of them when there are no more keys than that. */
function largestGroups(rows: unknown[][], columns: number[], limit: number): { rows: unknown[][]; total: number } {
  if (columns.length === 0) return { rows, total: 1 };
  const keyOf = (row: unknown[]) => columns.map((i) => xLabel(row[i])).join("\u0001");
  const counts = new Map<string, number>();
  for (const row of rows) {
    const key = keyOf(row);
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  if (counts.size <= limit) return { rows, total: counts.size };
  const keep = new Set([...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, limit).map(([key]) => key));
  return { rows: rows.filter((row) => keep.has(keyOf(row))), total: counts.size };
}

/**
 * A pivot table: the row columns down the side, the column columns across the top, one aggregated value in every cell.
 * A result with more row or column groups than a table can show keeps the largest and says so; totals then count what is shown.
 */
export default function PivotChart({ config, result, name }: { config: VizConfig; result: Result; name: string }) {
  const view = useMemo(() => {
    const index = (names: string[] | undefined) => (names ?? []).map((n) => result.columns.findIndex((c) => c.name === n));
    const byRow = largestGroups(result.rows, index(config.pivotRows), LIMITS.pivotRows);
    const byCol = largestGroups(byRow.rows, index(config.pivotCols), LIMITS.pivotCols);
    const parts = [
      byRow.total > LIMITS.pivotRows ? cappedNotice(LIMITS.pivotRows, byRow.total, "row groups") : "",
      byCol.total > LIMITS.pivotCols ? cappedNotice(LIMITS.pivotCols, byCol.total, "column groups") : "",
    ].filter(Boolean);
    return {
      data: dashboardData({ columns: result.columns, rows: byCol.rows }),
      notice: parts.length > 0 ? `${parts.join(" ")} Totals count only what is shown.` : undefined,
    };
  }, [config.pivotRows, config.pivotCols, result]);
  const viz = useMemo(() => pivotViz(config), [config]);
  const y = config.ys[0];
  const label = `${name}: pivot table of ${y ? aggTitle(y.agg, y.column) : "values"} by ${(config.pivotRows ?? []).join(", ")}${(config.pivotCols ?? []).length > 0 ? ` and ${(config.pivotCols ?? []).join(", ")}` : ""}`;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1"><PivotView viz={viz} data={view.data} label={label} /></div>
      {view.notice && <p className="shrink-0 px-2 pt-1 text-[12px] text-[var(--muted)]">{view.notice}</p>}
    </div>
  );
}
