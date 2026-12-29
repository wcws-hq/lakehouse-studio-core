// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { VizSpec } from "@/components/charts";

type ChartKind = "bar" | "line" | "area" | "pie";

function num(v: unknown): number | null {
  const n = typeof v === "number" ? v : typeof v === "string" && v.trim() !== "" ? Number(v) : NaN;
  return Number.isFinite(n) ? n : null;
}

/** The chart Vyx suggests for a result: `x` holds the category (or pie slice name), each `ys` column a numeric series. Null when there is nothing to draw. */
export function vyxChartSpec(kind: ChartKind, points: Record<string, unknown>[], x: string, ys: string[]): VizSpec | null {
  if (points.length === 0 || ys.length === 0) return null;
  if (kind === "pie") {
    const slices = points.flatMap((p) => {
      const value = num(p[ys[0]]);
      return value === null ? [] : [{ name: String(p[x] ?? ""), value }];
    });
    return slices.length === 0 ? null : { type: "pie", slices, valueTitle: ys[0], legend: "auto", labels: false };
  }
  return {
    type: "cartesian",
    categories: points.map((p) => String(p[x] ?? "")),
    series: ys.map((y) => ({ name: y, kind, values: points.map((p) => num(p[y])) })),
    stack: "none",
    legend: "auto",
    smooth: kind !== "bar",
  };
}
