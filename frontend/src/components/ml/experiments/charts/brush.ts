// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useMemo, useState } from "react";

/**
 * A brush on a parallel coordinates chart: the runs inside every brushed axis range, plus the ranges themselves
 * (keyed by axis name) so a rebuilt or remounted chart can show the same brush again.
 */
export type Brush = { ids: ReadonlySet<string>; intervals: Record<string, number[][]> };

function sameBrush(a: Brush, b: Brush): boolean {
  if (a.ids.size !== b.ids.size || JSON.stringify(a.intervals) !== JSON.stringify(b.intervals)) return false;
  for (const id of a.ids) if (!b.ids.has(id)) return false;
  return true;
}

/**
 * Brushes by chart id. `brushedRunIds` is the intersection of all of them, or null when nothing is brushed;
 * pages use it to filter their run tables and the other charts.
 */
export function useRunBrushes() {
  const [brushes, setBrushes] = useState<Record<string, Brush>>({});
  const set = useCallback((chartId: string, brush: Brush | null) => {
    setBrushes((prev) => {
      if (brush === null) return chartId in prev ? Object.fromEntries(Object.entries(prev).filter(([k]) => k !== chartId)) : prev;
      return prev[chartId] && sameBrush(prev[chartId], brush) ? prev : { ...prev, [chartId]: brush };
    });
  }, []);
  const clear = useCallback(() => setBrushes({}), []);
  const brushedRunIds = useMemo<ReadonlySet<string> | null>(() => {
    const all = Object.values(brushes);
    if (all.length === 0) return null;
    return new Set([...all[0].ids].filter((id) => all.every((b) => b.ids.has(id))));
  }, [brushes]);
  return { brushes, set, clear, brushedRunIds };
}
