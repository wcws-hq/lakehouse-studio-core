// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState, type ReactNode } from "react";
import { ChartActions, FullscreenView, VizChart as Chart, vizPalette, type ChartHandle, type VizSpec } from "@/components/charts";
import { EmptyState } from "@/components/shell";
import type { ExecResult, VizConfig, VizType } from "../types";
import { missingColumnsNote } from "./built";
import { buildSpec } from "./chartSpec";
import PivotChart from "./PivotChart";
import { counterValue, formatNumber, normalizeConfig, validConfig } from "./model";

type Result = Pick<ExecResult, "columns" | "rows">;

function Note({ title = "Nothing to draw yet", children }: { title?: string; children: string }) {
  return <div className="grid h-full place-items-center overflow-auto px-6"><EmptyState compact art="chart" title={title} description={children} /></div>;
}

function Counter({ config, result }: { config: VizConfig; result: Result }) {
  const { value, label } = counterValue(config, result);
  return (
    <div className="grid h-full place-items-center overflow-auto p-4 text-center">
      <div className="max-w-full rounded-xl border border-[var(--line-strong)] bg-[var(--surface-1)] px-12 py-8 shadow-[var(--shadow-card),var(--glow-soft)]">
        <div className="tnum break-words bg-[image:var(--grad-brand)] bg-clip-text text-[56px] font-semibold leading-tight tracking-tight text-transparent">{typeof value === "number" ? formatNumber(value) : value === null ? "null" : String(value)}</div>
        <div className="mt-1 text-[var(--muted)]">{label}</div>
      </div>
    </div>
  );
}

function Fullscreen({ spec, palette, name, onClose }: { spec: VizSpec; palette: string[] | undefined; name: string; onClose: () => void }) {
  const handle = useRef<ChartHandle>(null);
  return (
    <FullscreenView title={name} onClose={onClose} actions={<ChartActions handle={handle} spec={spec} name={name} />}>
      <div className="h-full"><Chart ref={handle} spec={spec} palette={palette} /></div>
    </FullscreenView>
  );
}

/** Renders one saved visualization against a result set. Pure: all state lives in the config. `actions` adds the hover menu (full screen, PNG, CSV). */
export default function VizChart({ type, config: stored, result, name = "Visualization", actions = true }: {
  type: VizType; config: VizConfig; result: Result; name?: string; actions?: boolean;
}) {
  const config = useMemo(() => normalizeConfig(type, stored, result.columns), [type, stored, result.columns]);
  const drawable = type !== "counter" && type !== "pivot";
  const built = useMemo(() => (type === "counter" || type === "pivot" ? null : buildSpec(type, config, result)), [type, config, result]);
  const palette = useMemo(() => vizPalette(config.palette) ?? undefined, [config.palette]);
  const handle = useRef<ChartHandle>(null);
  const [full, setFull] = useState(false);

  if (!drawable) {
    const check = validConfig(config, result.columns);
    if (!check.ok) return <Note title="Columns are missing">{missingColumnsNote(check.missing)}</Note>;
    if (result.rows.length === 0) return <Note>The query returned no rows to draw.</Note>;
    if (type === "pivot") {
      return (config.pivotRows ?? []).length + (config.pivotCols ?? []).length === 0 || config.ys.length === 0
        ? <Note>Pick at least one row or column and a value column to build the pivot table.</Note>
        : <PivotChart config={config} result={result} name={name} />;
    }
    return <Counter config={config} result={result} />;
  }
  if (!built?.spec) return <Note title={built?.title}>{built?.note ?? ""}</Note>;

  const toolbar: ReactNode = actions && (
    <div className="absolute right-1 top-1 z-[1] opacity-0 transition-opacity focus-within:opacity-100 group-hover/viz:opacity-100 has-[[aria-expanded=true]]:opacity-100">
      <ChartActions handle={handle} spec={built.spec} name={name} onFullscreen={() => setFull(true)} />
    </div>
  );
  return (
    <div className="flex h-full flex-col">
      <div className="group/viz relative min-h-0 flex-1">
        <Chart ref={handle} spec={built.spec} palette={palette} />
        {toolbar}
        {full && <Fullscreen spec={built.spec} palette={palette} name={name} onClose={() => setFull(false)} />}
      </div>
      {built.notice && <p className="shrink-0 px-2 pt-1 text-[12px] text-[var(--muted)]">{built.notice}</p>}
    </div>
  );
}
