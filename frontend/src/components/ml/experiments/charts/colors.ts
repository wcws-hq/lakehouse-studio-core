// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { createContext, useContext, useMemo } from "react";
import { paletteColor, useChartPalette } from "@/components/charts";

/**
 * Colors assigned to runs, taken from the chart palette (--chart-1 ... in the active theme), so the marks look right on OLED, dark and light.
 * The same run keeps its color in the run table, the chart legend and every chart. Oldest run gets the first color, the next one the second,
 * and so on, so that visible runs get distinct colors. Before the palette is measured the CSS variables stand in (fine for DOM, charts wait).
 */
export function assignRunColors(runs: { run_id: string; start_time: number | null }[], palette: readonly string[]): Map<string, string> {
  const ordered = [...runs].sort((a, b) => (a.start_time ?? 0) - (b.start_time ?? 0) || a.run_id.localeCompare(b.run_id));
  const color = (i: number) => (palette.length > 0 ? paletteColor(palette, i) : `var(--chart-${(i % 10) + 1})`);
  return new Map(ordered.map((r, i) => [r.run_id, color(i)]));
}

/** Run colors for `runs` in the current theme. `runs` must be a stable reference (memoized or from a fetch). */
export function useRunColors(runs: { run_id: string; start_time: number | null }[]): Map<string, string> {
  const palette = useChartPalette();
  return useMemo(() => assignRunColors(runs, palette), [runs, palette]);
}

export const RunColorContext = createContext<Map<string, string>>(new Map());

/** Color lookup for the runs of the current experiment view; unknown runs get the neutral color. */
export function useRunColor(): (runId: string) => string {
  const colors = useContext(RunColorContext);
  return (runId) => colors.get(runId) ?? "var(--muted)";
}
