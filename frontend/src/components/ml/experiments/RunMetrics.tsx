// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { paletteColor, useChartPalette } from "@/components/charts";
import { EmptyState, Skeleton } from "@/components/shell";
import { CodeBlock, linkCls } from "@/components/ml/ui";
import { ErrorState } from "./parts";
import { MetricGrid, type MetricChart } from "./run/MetricGrid";
import { SYSTEM_PREFIX, type History } from "./run/types";

const ENABLE_SNIPPET = `import mlflow

# Log CPU, memory, disk and network metrics for the whole run
mlflow.enable_system_metrics_logging()
mlflow.set_system_metrics_sampling_interval(5)  # seconds between samples

with mlflow.start_run():
    ...  # your training code

# or per run: mlflow.start_run(log_system_metrics=True)
# GPU metrics need: pip install psutil pynvml`;

/** One chart per metric: `kind` picks model metrics or the `system/` ones the MLflow system monitor writes. */
export function RunMetrics({ kind, history, error, running }: { kind: "model" | "system"; history: History | null; error: string | null; running: boolean }) {
  const system = kind === "system";
  const palette = useChartPalette();
  const charts = useMemo<MetricChart[]>(() => {
    if (!history) return [];
    return Object.keys(history)
      .filter((k) => k.startsWith(SYSTEM_PREFIX) === system)
      .sort()
      .map((k, i) => ({ key: k, title: system ? k.slice(SYSTEM_PREFIX.length) : k, series: [{ label: k, color: palette.length > 0 ? paletteColor(palette, i) : undefined, points: history[k] }] }));
  }, [history, system, palette]);

  if (error) return <ErrorState title="Could not load metrics" message={error} />;
  if (!history) return <div role="status" aria-label="Loading metrics" className="grid gap-3" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(380px, 1fr))" }}><Skeleton className="h-[290px]" /><Skeleton className="h-[290px]" /></div>;
  if (charts.length === 0) {
    return system ? (
      <EmptyState art="chart" title="No system metrics for this run"
        description={<>{running ? "System metrics appear here while the run is logging them. " : ""}MLflow writes CPU, memory, disk and network metrics to the <span className="mono">system/</span> namespace when system metrics logging is on for the run.</>}
        action={<div className="w-[560px] max-w-full text-left"><CodeBlock maxHeight={260}>{ENABLE_SNIPPET}</CodeBlock>
          <a className={`${linkCls} mt-2 inline-block`} href="https://mlflow.org/docs/latest/ml/tracking/system-metrics/" target="_blank" rel="noreferrer">System metrics in MLflow</a></div>} />
    ) : (
      <EmptyState art="chart" title="No model metrics for this run" description={<>Log metrics from your code with <span className="mono">mlflow.log_metric(&quot;name&quot;, value, step=n)</span> and they will be charted here.</>} />
    );
  }
  return <MetricGrid charts={charts} defaultMode={system ? "relative" : "step"} searchPlaceholder={system ? "Search system metrics" : "Search metric charts"} />;
}
