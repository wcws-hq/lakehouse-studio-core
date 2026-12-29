// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Check } from "lucide-react";
import type { ScaleId } from "@/components/charts";
import { Popover, SearchBox, cx } from "@/components/ml/ui";
import type { Brush } from "../charts/brush";
import { ChartPanel } from "../charts/ChartPanel";
import { ParallelColorControls, ParallelPlot } from "../charts/ParallelPlot";
import { parallelSpec } from "../charts/loaders";
import type { RunRow } from "../types";
import { axisName, metricAxis, paramAxis, runAxis, type AxisId } from "./axes";

function AxisChooser({ params, metrics, value, onChange }: { params: string[]; metrics: string[]; value: AxisId[]; onChange: (v: AxisId[]) => void }) {
  const [q, setQ] = useState("");
  const match = (n: string) => n.toLowerCase().includes(q.trim().toLowerCase());
  const group = (title: string, ids: AxisId[]) => ids.length > 0 && (
    <div>
      <div className="px-3 pb-1 pt-2 text-xs font-semibold uppercase tracking-wide text-[var(--muted)]">{title}</div>
      {ids.filter((id) => match(axisName(id))).map((id) => {
        const on = value.includes(id);
        return (
          <button key={id} type="button" onClick={() => onChange(on ? value.filter((v) => v !== id) : [...value, id])} className="flex w-full items-center gap-2 px-3 py-1.5 text-left hover:bg-[var(--nav-active)]">
            <span className={cx("flex h-4 w-4 shrink-0 items-center justify-center rounded-[3px] border", on ? "border-[var(--accent)] bg-[var(--accent)] text-[var(--bg)]" : "border-[var(--border)]")}>{on && <Check size={12} strokeWidth={3} />}</span>
            <span className="truncate">{axisName(id)}</span>
          </button>
        );
      })}
    </div>
  );
  return (
    <Popover label={`Axes (${value.length})`} width={300}>
      {() => (
        <div>
          <div className="px-2 pb-1"><SearchBox value={q} onChange={setQ} placeholder="Search parameters and metrics" className="h-7" /></div>
          <div className="max-h-[340px] overflow-auto">
            {group("Parameters", params.map(paramAxis))}
            {group("Metrics", metrics.map(metricAxis))}
          </div>
        </div>
      )}
    </Popover>
  );
}

/**
 * Parallel coordinates of the compared runs, colored by run or by the values of a numeric axis. Drag on an axis to brush
 * the runs inside a range; brushes on several axes combine and the page filters its run list and details by them.
 */
export function ParallelCoordinates({ runs, colors, labels, catalog, axes, onAxes, brush, onBrush, onOpenRun }: {
  runs: RunRow[]; colors: Record<string, string>; labels: Record<string, string>; catalog: { params: string[]; metrics: string[] };
  axes: AxisId[]; onAxes: (v: AxisId[]) => void; brush: Brush | null; onBrush: (b: Brush | null) => void; onOpenRun: (runId: string) => void;
}) {
  const [colorBy, setColorBy] = useState("");
  const [scale, setScale] = useState<ScaleId>("viridis");
  const spec = useMemo(() => parallelSpec(runs, axes.map((a) => runAxis(runs, a)), labels, (id) => colors[id], colorBy, scale), [runs, axes, labels, colors, colorBy, scale]);
  const numeric = spec?.axes.flatMap((a, i) => (a.kind === "value" ? [{ value: axes[i], label: a.name }] : [])) ?? [];
  const missing = runs.length - (spec?.rows.length ?? 0);
  const empty = axes.length < 2 ? "Pick at least two axes with the Axes menu to draw the plot." : "None of the runs has a value for every axis.";

  return (
    <ChartPanel title="Parallel coordinates plot" spec={spec} height={380}
      controls={
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <AxisChooser params={catalog.params} metrics={catalog.metrics} value={axes} onChange={onAxes} />
          <ParallelColorControls options={numeric} colorBy={colorBy} scale={scale} onColorBy={setColorBy} onScale={setScale} />
          {spec && missing > 0 && <span className="text-[var(--muted)]">{missing} {missing === 1 ? "run is" : "runs are"} hidden because {missing === 1 ? "it has" : "they have"} no value for every axis.</span>}
          {spec && <span className="text-[var(--muted)]">Drag on an axis to select a range of values.</span>}
        </div>
      }
      render={(handle) => <ParallelPlot spec={spec} handle={handle} brush={brush} onBrush={onBrush} onOpenRun={onOpenRun} empty={empty} />} />
  );
}
