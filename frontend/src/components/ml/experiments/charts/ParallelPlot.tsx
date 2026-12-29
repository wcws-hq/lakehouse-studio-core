// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import type { ECharts } from "echarts/core";
import { SCALES, VizChart, parallelRows, scaleColors, type ChartHandle, type ParallelSpec, type ScaleId } from "@/components/charts";
import { Button, Select } from "@/components/shell";
import type { Brush } from "./brush";
import { COLOR_BY_RUN } from "./loaders";

/** The parts of the ECharts model that hold the brush state; they are not in the public typings. */
type ParallelModel = {
  getSeries(): { getRawIndicesByActiveState(state: "active" | "inactive"): number[] }[];
  findComponents(q: { mainType: string }): { activeIntervals?: number[][]; axis?: object }[];
};
type ParallelHost = { getModel(): ParallelModel };

/** The brush the chart currently shows (ranges per axis name and the runs inside them), or null when no axis is brushed. */
function readBrush(chart: ECharts, spec: ParallelSpec): Brush | null {
  const host = chart as unknown as ParallelHost;
  const model = host.getModel();
  const intervals: Record<string, number[][]> = {};
  model.findComponents({ mainType: "parallelAxis" }).forEach((axis, i) => {
    if (spec.axes[i] && axis.activeIntervals && axis.activeIntervals.length > 0) intervals[spec.axes[i].name] = axis.activeIntervals.map((r) => [...r]);
  });
  if (Object.keys(intervals).length === 0) return null;
  const rows = parallelRows(spec);
  const active = model.getSeries()[0]?.getRawIndicesByActiveState("active") ?? [];
  return { ids: new Set(active.flatMap((i) => (rows[i] ? [rows[i].id] : []))), intervals };
}

/** ECharts builds the axes on its next frame after setOption; dispatching a brush before that throws. */
function axesBuilt(chart: ECharts, spec: ParallelSpec): boolean {
  const host = chart as unknown as ParallelHost;
  const axes = host.getModel().findComponents({ mainType: "parallelAxis" });
  return axes.length === spec.axes.length && axes.every((a) => a.axis !== undefined);
}

function sameBrush(a: Brush, b: Brush): boolean {
  if (a.ids.size !== b.ids.size || JSON.stringify(a.intervals) !== JSON.stringify(b.intervals)) return false;
  for (const id of a.ids) if (!b.ids.has(id)) return false;
  return true;
}

/**
 * Parallel coordinates of runs. `brush` is the controlled brush: the chart shows it (again) whenever it was lost because
 * the spec was rebuilt, the chart was remounted or the brush was cleared elsewhere, and `onBrush` reports the user's brushing.
 */
export function ParallelPlot({ spec: latestSpec, brush, onBrush, onOpenRun, empty, handle }: {
  spec: ParallelSpec | null; brush: Brush | null; onBrush: (b: Brush | null) => void; onOpenRun: (runId: string) => void; empty: ReactNode;
  handle: RefObject<ChartHandle | null>;
}) {
  const [chart, setChart] = useState<ECharts | null>(null);
  // The spec in effect when a drag starts stays on screen until the pointer is released: rebuilding the chart would cancel the drag.
  const [frozen, setFrozen] = useState<{ spec: ParallelSpec | null } | null>(null);
  const spec = frozen ? frozen.spec : latestSpec;
  const latest = useRef({ brush, onBrush });
  const emitted = useRef<Brush | null>(null);
  const synced = useRef<ParallelSpec | null>(null);
  // While the pointer is down the brush is only held back: the page reacts (filters, re-layouts) when the drag ends, not under the cursor.
  const dragging = useRef(false);
  const pending = useRef<{ brush: Brush | null } | null>(null);
  const commit = (brush: Brush | null) => {
    emitted.current = brush;
    onBrush(brush);
  };
  useEffect(() => {
    const release = () => {
      dragging.current = false;
      setFrozen(null);
      if (pending.current) {
        const { brush: held } = pending.current;
        pending.current = null;
        emitted.current = held;
        latest.current.onBrush(held);
      }
    };
    window.addEventListener("pointerup", release);
    window.addEventListener("pointercancel", release);
    return () => {
      window.removeEventListener("pointerup", release);
      window.removeEventListener("pointercancel", release);
    };
  }, []);
  useEffect(() => {
    latest.current = { brush, onBrush };
  });

  useEffect(() => {
    if (!chart || !spec) return;
    let frame = 0;
    let waited = 0;
    const apply = () => {
      if (chart.isDisposed()) return;
      if (!axesBuilt(chart, spec)) {
        if (waited++ < 60) frame = requestAnimationFrame(apply);
        return;
      }
      const current = latest.current.brush;
      // The chart already shows what the user just drew.
      if (current !== null && current === emitted.current && synced.current === spec) return;
      synced.current = spec;
      const want = current?.intervals ?? {};
      const have = readBrush(chart, spec)?.intervals ?? {};
      let changed = false;
      spec.axes.forEach((axis, i) => {
        const ranges = want[axis.name] ?? [];
        if (JSON.stringify(ranges) === JSON.stringify(have[axis.name] ?? [])) return;
        chart.dispatchAction({ type: "axisAreaSelect", parallelAxisIndex: i, intervals: ranges }, { silent: true });
        changed = true;
      });
      // The brush action leaves the drawn brush rectangles alone; an empty merge re-renders the axes from the new ranges.
      if (changed) chart.setOption({});
      const now = readBrush(chart, spec);
      if (now === null ? current !== null : current === null || !sameBrush(current, now)) latest.current.onBrush(now);
    };
    frame = requestAnimationFrame(apply);
    return () => cancelAnimationFrame(frame);
  }, [chart, spec, brush]);

  return (
    <div className="h-full w-full" onPointerDownCapture={() => { dragging.current = true; setFrozen({ spec }); }}>
      <VizChart ref={handle} spec={spec} empty={empty} ariaLabel="Parallel coordinates" onReady={setChart} onRowClick={onOpenRun}
        onBrush={(ids) => {
          const now = ids && chart && spec ? readBrush(chart, spec) : null;
          const next = now && ids ? { ids, intervals: now.intervals } : null;
          if (dragging.current) pending.current = { brush: next };
          else commit(next);
        }} />
    </div>
  );
}

/** "Color by" and color scale pickers of a parallel chart. `options` are the numeric axes. */
export function ParallelColorControls({ options, colorBy, scale, onColorBy, onScale }: {
  options: { value: string; label: string }[]; colorBy: string; scale: ScaleId; onColorBy: (v: string) => void; onScale: (v: ScaleId) => void;
}) {
  const active = options.some((o) => o.value === colorBy) ? colorBy : COLOR_BY_RUN;
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-[var(--muted)]">Color by</span>
      <Select aria-label="Color by" value={active} onChange={onColorBy} className="w-[180px] min-w-0"
        options={[{ value: COLOR_BY_RUN, label: "Run color" }, ...options]} />
      {active !== COLOR_BY_RUN && (
        <Select<ScaleId> aria-label="Color scale" value={scale} onChange={onScale} className="w-[150px] min-w-0"
          options={(Object.keys(SCALES) as ScaleId[]).map((id) => ({
            value: id,
            label: (
              <span className="flex items-center gap-2">
                <span className="h-2.5 w-8 shrink-0 rounded-sm" style={{ background: `linear-gradient(90deg, ${scaleColors(id, 6).join(", ")})` }} />
                {SCALES[id].label}
              </span>
            ),
          }))} />
      )}
    </div>
  );
}

/** Shown while a parallel coordinates brush filters the runs. A fixed-height pill, so showing it never moves a chart that is being brushed. */
export function BrushBanner({ count, total, onClear }: { count: number; total: number; onClear: () => void }) {
  return (
    <div role="status" className="inline-flex h-8 items-center gap-3 rounded-full border border-[var(--accent-line)] bg-[var(--accent-bg)] pl-3.5 pr-1.5">
      <span>Filtered by parallel coordinates selection: <b className="font-semibold">{count} of {total}</b> runs</span>
      <Button size="sm" variant="ghost" onClick={onClear}>Clear</Button>
    </div>
  );
}
