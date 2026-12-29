// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { RunAxis } from "../charts/loaders";
import type { RunRow } from "../types";

/** A plottable quantity of a run: a parameter or a metric, addressed as `p:name` or `m:name`. */
export type AxisId = string;

export const paramAxis = (name: string): AxisId => `p:${name}`;
export const metricAxis = (name: string): AxisId => `m:${name}`;
export const axisName = (id: AxisId) => id.slice(2);

function rawValue(run: RunRow, id: AxisId): string | number | undefined {
  return id.startsWith("p:") ? run.params[axisName(id)] : run.metrics[axisName(id)];
}

/** Axes shared by the plots: every parameter and metric any of the runs has. */
export function axisCatalog(runs: RunRow[]) {
  const params = [...new Set(runs.flatMap((r) => Object.keys(r.params)))].sort();
  const metrics = [...new Set(runs.flatMap((r) => Object.keys(r.metrics)))].sort();
  return { params, metrics };
}

/** True when every logged value of the axis is a finite number (parameters are strings in MLflow, so they are parsed). */
export function isNumericAxis(runs: RunRow[], id: AxisId): boolean {
  return runs.every((r) => {
    const v = rawValue(r, id);
    return v === undefined || (v !== "" && Number.isFinite(Number(v)));
  });
}

/** The axis as a chart loader wants it: numbers for numeric axes (parameters are strings in MLflow, so they are parsed), strings otherwise. */
export function runAxis(runs: RunRow[], id: AxisId): RunAxis {
  const numeric = isNumericAxis(runs, id);
  return {
    key: id,
    name: axisName(id),
    get: (run) => {
      const v = rawValue(run, id);
      return v === undefined ? undefined : numeric ? Number(v) : String(v);
    },
  };
}

const has = (run: RunRow, id: AxisId) => rawValue(run, id) !== undefined;
const userAxes = (ids: AxisId[]) => (ids.some((id) => !id.startsWith("m:system/")) ? ids.filter((id) => !id.startsWith("m:system/")) : ids);
const varies = (runs: RunRow[], id: AxisId) => new Set(runs.map((r) => rawValue(r, id)).filter((v) => v !== undefined).map(Number)).size > 1;

/** Parallel-coordinates default: well-covered axes (parameters before metrics on ties), added while at least two runs still have every axis. */
export function defaultAxes(runs: RunRow[], numeric: AxisId[], max = 5): AxisId[] {
  const coverage = (id: AxisId) => runs.filter((r) => has(r, id)).length;
  const informative = userAxes(numeric).filter((id) => varies(runs, id));
  const ranked = [...(informative.length >= 2 ? informative : userAxes(numeric))].sort((a, b) => coverage(b) - coverage(a) || Number(b.startsWith("p:")) - Number(a.startsWith("p:")));
  const floor = Math.min(2, runs.length);
  const chosen: AxisId[] = [];
  for (const id of ranked) {
    if (chosen.length === max) break;
    if (runs.filter((r) => [...chosen, id].every((a) => has(r, a))).length >= floor) chosen.push(id);
  }
  return chosen;
}

/** Scatter default: the parameter and metric pair that the most runs have both values for. */
export function defaultScatter(runs: RunRow[], all: AxisId[]): [AxisId, AxisId] | null {
  const informative = userAxes(all).filter((id) => varies(runs, id));
  const numeric = informative.length >= 2 ? informative : userAxes(all);
  let best: [AxisId, AxisId] | null = null;
  let bestCount = -1;
  for (const x of numeric) {
    for (const y of numeric) {
      if (x === y) continue;
      const count = runs.filter((r) => has(r, x) && has(r, y)).length + (x.startsWith("p:") && y.startsWith("m:") ? 0.5 : 0);
      if (count > bestCount) { best = [x, y]; bestCount = count; }
    }
  }
  return best;
}

/** Display name per run; runs that share a name get the start of their id appended so charts and legends stay unambiguous. */
export function uniqueLabels(runs: RunRow[]): Record<string, string> {
  const name = (r: RunRow) => r.name || r.run_id.slice(0, 8);
  const counts: Record<string, number> = {};
  for (const r of runs) counts[name(r)] = (counts[name(r)] ?? 0) + 1;
  return Object.fromEntries(runs.map((r) => [r.run_id, counts[name(r)] > 1 ? `${name(r)} (${r.run_id.slice(0, 4)})` : name(r)]));
}
