// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { createContext, useContext, useMemo, useRef, useState } from "react";
import { ChartActions, FullscreenView, VizChart as Chart, exactNumber, vizPalette, type ChartHandle, type VizSpec } from "@/components/charts";
import type { Table, Viz } from "../types";
import { CellFullscreenContext } from "./fullscreen";
import { buildSpec } from "./viz";

/** The palette every chart of the open notebook uses unless the chart sets its own. `setPalette` persists it with the notebook. */
export type NotebookPalette = { palette: string; setPalette: (id: string) => void };
export const NotebookPaletteContext = createContext<NotebookPalette | null>(null);

function Fullscreen({ spec, palette, name, onClose }: { spec: VizSpec; palette: string[] | undefined; name: string; onClose: () => void }) {
  const handle = useRef<ChartHandle>(null);
  return (
    <FullscreenView title={name} onClose={onClose} actions={<ChartActions handle={handle} spec={spec} name={name} />}>
      <div className="h-full"><Chart ref={handle} spec={spec} palette={palette} /></div>
    </FullscreenView>
  );
}

/** One saved chart of a table output. `actions` adds the hover menu (full screen, PNG, CSV). */
export default function VizChart({ viz, table, height: baseHeight = 340, actions = true }: { viz: Viz; table: Table; height?: number | string; actions?: boolean }) {
  const built = useMemo(() => buildSpec(viz, table), [viz, table]);
  const notebookPalette = useContext(NotebookPaletteContext)?.palette;
  const cellFullscreen = useContext(CellFullscreenContext);
  const height = cellFullscreen && typeof baseHeight === "number" ? "max(340px, 60vh)" : baseHeight;
  const palette = useMemo(() => vizPalette(viz.palette) ?? vizPalette(notebookPalette) ?? undefined, [viz.palette, notebookPalette]);
  const handle = useRef<ChartHandle>(null);
  const [full, setFull] = useState(false);

  if ("message" in built) {
    return <div className="flex items-center justify-center text-[var(--muted)]" style={{ height }}>{built.message}</div>;
  }
  if ("counter" in built) {
    const { value, label } = built.counter;
    return (
      <div style={{ height }} data-viz={viz.type}>
        <div className="flex h-full flex-col items-center justify-center gap-1">
          <div className="text-[44px] font-semibold leading-none tabular-nums">{value === null ? "null" : exactNumber(value)}</div>
          <div className="text-[13px] text-[var(--muted)]">{label}</div>
        </div>
      </div>
    );
  }
  return (
    <div className="group/viz relative" style={{ height }} data-viz={viz.type}>
      <Chart ref={handle} spec={built.spec} palette={palette} />
      {actions && (
        <div className="absolute right-1 top-1 z-[1] opacity-0 transition-opacity focus-within:opacity-100 group-hover/viz:opacity-100 has-[[aria-expanded=true]]:opacity-100">
          <ChartActions handle={handle} spec={built.spec} name={viz.name} onFullscreen={() => setFull(true)} />
        </div>
      )}
      {full && <Fullscreen spec={built.spec} palette={palette} name={viz.name} onClose={() => setFull(false)} />}
    </div>
  );
}
