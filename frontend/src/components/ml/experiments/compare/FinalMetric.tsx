// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { VizChart } from "@/components/charts";
import { Select } from "@/components/shell";
import { ChartPanel } from "../charts/ChartPanel";
import { runBarSpec } from "../charts/loaders";
import type { RunRow } from "../types";

/** Final value of one metric for every compared run, in the run colors. */
export function FinalMetric({ runs, colors, labels, metricKeys, metric, onMetric }: {
  runs: RunRow[]; colors: Record<string, string>; labels: Record<string, string>; metricKeys: string[]; metric: string; onMetric: (m: string) => void;
}) {
  const spec = useMemo(() => runBarSpec([metric], runs, labels, (id) => colors[id]), [metric, runs, labels, colors]);
  return (
    <ChartPanel title="Final metric values" spec={spec} height={300}
      controls={<Select aria-label="Metric" value={metric} onChange={onMetric} options={metricKeys.map((k) => ({ value: k, label: k }))} className="max-w-[260px]" />}
      render={(handle) => <VizChart ref={handle} spec={spec} ariaLabel={`Final ${metric}`} empty="None of the selected runs logged this metric." />} />
  );
}
