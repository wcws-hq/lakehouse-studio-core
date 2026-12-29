// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ScaleId } from "@/components/charts";
import type { MetricHistory, RunRow } from "../types";

export type ChartKind = "line" | "bar" | "scatter" | "parallel";
/** A run value used as an axis: `metric:<key>` or `param:<key>`. */
export type AxisRef = string;

export type ChartCfg = {
  id: string; kind: ChartKind; title: string;
  /** line and bar: metrics plotted. */
  metrics: string[];
  /** scatter axes. */
  x: AxisRef; y: AxisRef;
  /** parallel coordinates axes. */
  axes: AxisRef[];
  /** line x axis: training step, seconds since the run started, or wall-clock time. */
  xAxis: "step" | "time" | "wall";
  /** line: exponential smoothing, 0 (off) to 0.99. */
  smoothing: number;
  logY: boolean;
  /** parallel coordinates: axis whose values color the lines, or unset to use run colors. Older saved charts lack it. */
  colorBy?: AxisRef;
  colorScale?: ScaleId;
};

export const KIND_LABEL: Record<ChartKind, string> = { line: "Line chart", bar: "Bar chart", scatter: "Scatter chart", parallel: "Parallel coordinates" };
export const X_AXIS_LABEL: Record<ChartCfg["xAxis"], string> = { step: "Step", time: "Time (relative)", wall: "Time (wall)" };

export const chartsKey = (experimentId: string) => `ml.experiment.${experimentId}.charts.v1`;

export function newChart(kind: ChartKind, patch: Partial<ChartCfg> = {}): ChartCfg {
  return { id: `c${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`, kind, title: "", metrics: [], x: "", y: "", axes: [], xAxis: "step", smoothing: 0, logY: false, ...patch };
}

export const axisLabel = (ref: AxisRef) => ref.slice(ref.indexOf(":") + 1);

export function chartTitle(c: ChartCfg): string {
  if (c.title.trim()) return c.title.trim();
  switch (c.kind) {
    case "line":
    case "bar": return c.metrics.length === 0 ? KIND_LABEL[c.kind] : c.metrics.map((m) => m).join(", ");
    case "scatter": return c.x && c.y ? `${axisLabel(c.y)} vs ${axisLabel(c.x)}` : KIND_LABEL.scatter;
    case "parallel": return c.axes.length ? c.axes.map(axisLabel).join(", ") : KIND_LABEL.parallel;
  }
}

export const isSystem = (key: string) => key.startsWith("system/");

/** Charts shown until the user edits them: a line chart per metric that was logged over steps, a bar chart per single-valued metric. */
export function autoCharts(metricKeys: string[], history: MetricHistory): ChartCfg[] {
  const keys = metricKeys.filter((k) => !isSystem(k));
  const stepped = (k: string) => Object.values(history[k] ?? {}).some((pts) => pts.length > 1);
  return [
    ...keys.filter(stepped).map((k) => newChart("line", { id: `auto-line-${k}`, metrics: [k] })),
    ...keys.filter((k) => !stepped(k)).map((k) => newChart("bar", { id: `auto-bar-${k}`, metrics: [k] })),
  ].slice(0, 12);
}

/** Numeric value of a run on an axis, or the category label for non-numeric parameters. */
export function axisValue(run: RunRow, ref: AxisRef): number | string | undefined {
  const key = axisLabel(ref);
  if (ref.startsWith("metric:")) return run.metrics[key];
  const raw = run.params[key];
  if (raw === undefined) return undefined;
  return raw.trim() !== "" && Number.isFinite(Number(raw)) ? Number(raw) : raw;
}
