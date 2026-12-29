// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useContext, useMemo } from "react";
import { Copy, Settings2, Trash2 } from "lucide-react";
import { VizChart, type ScaleId, type VizSpec } from "@/components/charts";
import { IconButton } from "@/components/shell";
import type { MetricHistory, RunRow } from "../types";
import type { Brush } from "./brush";
import { ChartPanel } from "./ChartPanel";
import { ParallelColorControls, ParallelPlot } from "./ParallelPlot";
import { RunColorContext } from "./colors";
import { axisLabel, axisValue, chartTitle, type ChartCfg } from "./config";
import { curveSpec, parallelSpec, runBarSpec, scatterSpec, type Curve, type RunAxis } from "./loaders";

const refAxis = (ref: string): RunAxis => ({ key: ref, name: axisLabel(ref), get: (run) => axisValue(run, ref) });

/** What a chart shows when it has nothing to draw. */
function emptyText(cfg: ChartCfg): string {
  switch (cfg.kind) {
    case "line": return cfg.metrics.length === 0 ? "Choose a metric in the chart settings." : "No logged history for this metric in the visible runs.";
    case "bar": return cfg.metrics.length === 0 ? "Choose a metric in the chart settings." : "None of the visible runs logged this metric.";
    case "scatter": return !cfg.x || !cfg.y ? "Choose both axes in the chart settings." : `None of the visible runs has both ${axisLabel(cfg.x)} and ${axisLabel(cfg.y)}.`;
    case "parallel": return cfg.axes.length < 2 ? "Choose at least two axes in the chart settings." : "None of the visible runs has a value on every axis.";
  }
}

/**
 * One configurable chart of the runs tab. `runs` are the runs the other charts show; parallel coordinates take `allRuns`
 * (every visible run) so that brushing there never removes the lines it brushes from.
 */
export function ChartCard({ cfg, runs, allRuns, history, loading, labels, brush, onBrush, onOpenRun, onEdit, onUpdate, onDuplicate, onDelete }: {
  cfg: ChartCfg; runs: RunRow[]; allRuns: RunRow[]; history: MetricHistory; loading: boolean; labels: Record<string, string>;
  brush: Brush | null; onBrush: (brush: Brush | null) => void; onOpenRun: (runId: string) => void;
  onEdit: () => void; onUpdate: (patch: Partial<ChartCfg>) => void; onDuplicate: () => void; onDelete: () => void;
}) {
  const colors = useContext(RunColorContext);
  // The parallel spec must not change while the user brushes, so it ignores `runs` (which a brush narrows).
  const chartRuns = cfg.kind === "parallel" ? allRuns : runs;
  const parallel = useMemo(() => {
    if (cfg.kind !== "parallel") return null;
    return parallelSpec(chartRuns, cfg.axes.map(refAxis), labels, (id) => colors.get(id), cfg.colorBy, cfg.colorScale ?? "viridis");
  }, [cfg, chartRuns, labels, colors]);
  const other = useMemo<VizSpec | null>(() => {
    const colorOf = (id: string) => colors.get(id);
    switch (cfg.kind) {
      case "line": {
        const curves: Curve[] = cfg.metrics.flatMap((metric, mi) => chartRuns.flatMap((run) => {
          const points = history[metric]?.[run.run_id];
          if (!points || points.length === 0) return [];
          return [{ name: cfg.metrics.length > 1 ? `${labels[run.run_id]} / ${metric}` : labels[run.run_id], color: colorOf(run.run_id), dashed: mi % 2 === 1, start: run.start_time, points }];
        }));
        return curveSpec(curves, { x: cfg.xAxis === "time" ? "relative" : cfg.xAxis, smoothing: cfg.smoothing, log: cfg.logY });
      }
      case "bar": return runBarSpec(cfg.metrics, chartRuns, labels, colorOf);
      case "scatter": return cfg.x && cfg.y ? scatterSpec(chartRuns, refAxis(cfg.x), refAxis(cfg.y), labels, colorOf) : null;
      case "parallel": return null;
    }
  }, [cfg, chartRuns, history, labels, colors]);
  const spec: VizSpec | null = parallel ?? other;

  const title = chartTitle(cfg);
  const empty = <span>{emptyText(cfg)}</span>;
  const numericAxes = spec?.type === "parallel" ? spec.axes.flatMap((a, i) => (a.kind === "value" ? [{ value: cfg.axes[i], label: a.name }] : [])) : [];
  const controls = spec?.type === "parallel" && (
    <ParallelColorControls options={numericAxes} colorBy={cfg.colorBy ?? ""} scale={cfg.colorScale ?? "viridis"}
      onColorBy={(colorBy) => onUpdate({ colorBy })} onScale={(colorScale: ScaleId) => onUpdate({ colorScale })} />
  );

  return (
    <ChartPanel title={title} spec={spec} controls={controls || undefined} height={cfg.kind === "parallel" ? 360 : 280}
      tools={<IconButton size="sm" label="Configure chart" icon={<Settings2 />} onClick={onEdit} />}
      extra={[{ label: "Duplicate", icon: <Copy />, onSelect: onDuplicate }, { label: "Delete", icon: <Trash2 />, danger: true, onSelect: onDelete }]}
      render={(handle) => cfg.kind === "parallel"
        ? <ParallelPlot spec={spec?.type === "parallel" ? spec : null} handle={handle} brush={brush} onBrush={onBrush} onOpenRun={onOpenRun} empty={empty} />
        : <VizChart ref={handle} spec={spec} loading={loading && cfg.kind === "line"} empty={empty} ariaLabel={title} onPointClick={onOpenRun} />} />
  );
}
