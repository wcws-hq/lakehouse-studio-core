// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { VizChart } from "@/components/charts";
import { Select } from "@/components/shell";
import { ChartPanel } from "../charts/ChartPanel";
import { scatterSpec } from "../charts/loaders";
import type { RunRow } from "../types";
import { axisName, runAxis, type AxisId } from "./axes";

/** One dot per run for any two numeric parameters or metrics. Clicking a dot opens the run. */
export function ScatterPlot({ runs, colors, labels, numeric, xAxis, yAxis, onX, onY, onOpenRun }: {
  runs: RunRow[]; colors: Record<string, string>; labels: Record<string, string>; numeric: AxisId[];
  xAxis: AxisId; yAxis: AxisId; onX: (a: AxisId) => void; onY: (a: AxisId) => void; onOpenRun: (runId: string) => void;
}) {
  const spec = useMemo(() => scatterSpec(runs, runAxis(runs, xAxis), runAxis(runs, yAxis), labels, (id) => colors[id]), [runs, xAxis, yAxis, labels, colors]);
  const missing = runs.length - (spec?.groups.length ?? 0);
  const options = numeric.map((a) => ({ value: a, label: `${a.startsWith("p:") ? "Param" : "Metric"}: ${axisName(a)}` }));
  return (
    <ChartPanel title="Scatter plot" spec={spec} height={360}
      controls={
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[var(--muted)]">X</span><Select aria-label="X axis" value={xAxis} onChange={onX} options={options} className="max-w-[220px]" />
          <span className="text-[var(--muted)]">Y</span><Select aria-label="Y axis" value={yAxis} onChange={onY} options={options} className="max-w-[220px]" />
          {spec && missing > 0 && <span className="text-[var(--muted)]">{missing} {missing === 1 ? "run has" : "runs have"} no value for both axes and {missing === 1 ? "is" : "are"} not shown.</span>}
        </div>
      }
      render={(handle) => <VizChart ref={handle} spec={spec} ariaLabel="Scatter plot" onPointClick={onOpenRun} empty="None of the selected runs has a value for both axes." />} />
  );
}
