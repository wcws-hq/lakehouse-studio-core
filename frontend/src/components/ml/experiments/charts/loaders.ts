// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { exactNumber, type CartesianSeries, type CartesianSpec, type ParallelAxis, type ParallelSpec, type ScaleId, type ScatterSpec } from "@/components/charts";
import type { MetricPoint, RunRow } from "../types";

/* Loaders: pure functions from run data (already fetched) to VizSpecs. Memoize their results where they are used. */

export type XMode = "step" | "wall" | "relative";
export const X_MODE_LABEL: Record<XMode, string> = { step: "Step", wall: "Time (wall)", relative: "Time (relative)" };

/** Exponential moving average with the start-up bias removed, so the first points are not dragged to zero. */
function smooth(values: number[], weight: number): number[] {
  if (weight <= 0) return values;
  let last = 0;
  return values.map((v, i) => {
    last = last * weight + (1 - weight) * v;
    return last / (1 - Math.pow(weight, i + 1));
  });
}

function fmtRelative(seconds: number): string {
  if (seconds >= 120) return `${(seconds / 60).toFixed(1)}m`;
  return `${Number.isInteger(seconds) ? seconds : seconds.toFixed(1)}s`;
}

/* ---------------- metric curves ---------------- */

/** One line: a metric of one run. `start` is the run start in ms for relative time (the first logged point when unknown). */
export type Curve = { name: string; color?: string; dashed?: boolean; start: number | null; points: MetricPoint[] };
export type CurveOptions = { x: XMode; smoothing: number; log: boolean };

function xOf(mode: XMode, p: MetricPoint, start: number): number {
  if (mode === "step") return p.step;
  if (mode === "wall") return p.timestamp;
  return (p.timestamp - start) / 1000;
}

/**
 * Metric against step or time, one line per curve. Smoothing draws the smoothed line over a faint quiet ghost of the raw series
 * (the ghost shares the run's legend entry). Returns null when no curve has a point.
 */
export function curveSpec(curves: Curve[], o: CurveOptions): CartesianSpec | null {
  const ghosts: CartesianSeries[] = [];
  const lines: CartesianSeries[] = [];
  for (const c of curves) {
    const usable = o.log ? c.points.filter((p) => p.value > 0) : c.points;
    if (usable.length === 0) continue;
    const start = c.start ?? usable.reduce((m, p) => Math.min(m, p.timestamp), Infinity);
    const raw: [number, number][] = usable.map((p) => [xOf(o.x, p, start), p.value]);
    for (let i = 1; i < raw.length; i++) {
      if (raw[i][0] < raw[i - 1][0]) { raw.sort((a, b) => a[0] - b[0]); break; }
    }
    if (o.smoothing > 0) {
      ghosts.push({ name: c.name, kind: "line", points: raw, color: c.color, width: 1, opacity: 0.25, symbols: "never", quiet: true });
      const ys = smooth(raw.map((p) => p[1]), o.smoothing);
      lines.push({ name: c.name, kind: "line", points: raw.map((p, i) => [p[0], ys[i]]), color: c.color, dashed: c.dashed, symbols: "never" });
    } else {
      lines.push({ name: c.name, kind: "line", points: raw, color: c.color, dashed: c.dashed });
    }
  }
  if (lines.length === 0) return null;
  const tipTitle = o.x === "step" ? (x: number) => `Step ${exactNumber(x)}` : o.x === "wall" ? (ms: number) => new Date(ms).toLocaleString(undefined, { hour: "numeric", minute: "2-digit", second: "2-digit", month: "short", day: "numeric" }) : fmtRelative;
  return {
    type: "cartesian",
    xKind: o.x === "wall" ? "time" : "value",
    series: [...ghosts, ...lines],
    stack: "none",
    legend: "auto",
    zoom: true,
    x: { title: X_MODE_LABEL[o.x], format: o.x === "relative" ? fmtRelative : undefined },
    y: { log: o.log },
    tipTitle,
    tipSort: "desc",
  };
}

/* ---------------- bars ---------------- */

/** Final values of metrics: one group per metric, one bar per run in the run's color. */
export function runBarSpec(metrics: string[], runs: RunRow[], labels: Record<string, string>, colorOf: (runId: string) => string | undefined): CartesianSpec | null {
  const present = runs.filter((r) => metrics.some((m) => r.metrics[m] !== undefined));
  if (present.length === 0) return null;
  return {
    type: "cartesian",
    categories: metrics,
    series: present.map((r) => ({ name: labels[r.run_id] ?? r.name, kind: "bar", color: colorOf(r.run_id), values: metrics.map((m) => r.metrics[m] ?? null) })),
    stack: "none",
    legend: present.length > 1 ? "auto" : "hidden",
    labels: present.length * metrics.length <= 8,
    categoryGap: "30%",
  };
}

/** A metric logged once per run: bars, one per run (or one bar named after its step for a single series). */
export function singlePointBarSpec(title: string, series: { name: string; color?: string; point: MetricPoint }[]): CartesianSpec {
  if (series.length === 1) {
    const [s] = series;
    return {
      type: "cartesian", categories: [`Step ${s.point.step}`], stack: "none", legend: "hidden", labels: true, categoryGap: "60%",
      series: [{ name: s.name, kind: "bar", color: s.color, values: [s.point.value] }],
    };
  }
  return {
    type: "cartesian", categories: [title], stack: "none", legend: "auto", labels: true, categoryGap: "40%",
    series: series.map((s) => ({ name: s.name, kind: "bar", color: s.color, values: [s.point.value] })),
  };
}

/* ---------------- run attributes: scatter and parallel coordinates ---------------- */

/** A run quantity on a chart axis. Parameters that are not numbers come back as strings and become categories. */
export type RunAxis = { key: string; name: string; get: (run: RunRow) => number | string | undefined };

type Domain = { numeric: true } | { numeric: false; categories: string[] };

function domainOf(runs: RunRow[], get: RunAxis["get"]): Domain {
  const values = runs.map(get).filter((v): v is number | string => v !== undefined);
  if (values.every((v) => typeof v === "number")) return { numeric: true };
  return { numeric: false, categories: [...new Set(values.map(String))].sort() };
}

/** One point per run (one group per run, so the run keeps its color). Categorical axes place their values on whole numbers. */
export function scatterSpec(runs: RunRow[], x: RunAxis, y: RunAxis, labels: Record<string, string>, colorOf: (runId: string) => string | undefined): ScatterSpec | null {
  const both = runs.filter((r) => x.get(r) !== undefined && y.get(r) !== undefined);
  if (both.length === 0) return null;
  const axis = (a: RunAxis) => {
    const d = domainOf(both, a.get);
    if (d.numeric) return { value: (r: RunRow) => Number(a.get(r)), title: { title: a.name }, fmt: undefined };
    const at = (v: number) => (Number.isInteger(v) ? d.categories[v] ?? "" : "");
    return { value: (r: RunRow) => d.categories.indexOf(String(a.get(r))), title: { title: a.name, format: at }, fmt: at };
  };
  const ax = axis(x);
  const ay = axis(y);
  return {
    type: "scatter",
    legend: "hidden",
    x: ax.title,
    y: ay.title,
    tipFormatX: ax.fmt,
    tipFormatY: ay.fmt,
    groups: both.map((r) => {
      const name = labels[r.run_id] ?? r.name;
      return { name, color: colorOf(r.run_id), points: [{ x: ax.value(r), y: ay.value(r), id: r.run_id, extras: both.length === 1 ? [{ label: "Run", value: name }] : undefined }] };
    }),
  };
}

export const COLOR_BY_RUN = "";

/**
 * Parallel coordinates over the given axes. `colorBy` is the key of a numeric axis whose values color the lines
 * (viridis-like scale by default); otherwise every line keeps its run color. Axis names are made unique.
 */
export function parallelSpec(runs: RunRow[], axes: RunAxis[], labels: Record<string, string>, colorOf: (runId: string) => string | undefined, colorBy: string | null | undefined, scale: ScaleId): ParallelSpec | null {
  if (axes.length < 2) return null;
  const complete = runs.filter((r) => axes.every((a) => a.get(r) !== undefined));
  if (complete.length === 0) return null;
  const seen = new Map<string, number>();
  const defs: ParallelAxis[] = axes.map((a) => {
    const n = (seen.get(a.name) ?? 0) + 1;
    seen.set(a.name, n);
    const name = n > 1 ? `${a.name} (${n})` : a.name;
    const d = domainOf(complete, a.get);
    return d.numeric ? { name, kind: "value" } : { name, kind: "category", categories: d.categories };
  });
  const colorAxis = colorBy ? axes.findIndex((a) => a.key === colorBy) : -1;
  return {
    type: "parallel",
    axes: defs,
    rows: complete.map((r) => ({ id: r.run_id, name: labels[r.run_id] ?? r.name, color: colorOf(r.run_id), values: axes.map((a) => a.get(r) ?? null) })),
    colorAxis: colorAxis >= 0 && defs[colorAxis].kind === "value" ? colorAxis : null,
    colorScale: scale,
  };
}
