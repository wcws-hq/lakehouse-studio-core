// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type ReactNode, type RefObject } from "react";
import { ChartActions, FullscreenView, type ChartHandle, type VizSpec } from "@/components/charts";
import { cx, type MenuEntry } from "@/components/shell";

/**
 * A titled chart card with the shared actions (full screen, PNG, CSV, reset zoom). `render` draws the chart body and is
 * called again for the full screen view, which remounts it at viewport size.
 */
export function ChartPanel({ title, spec, render, controls, tools, extra, height = 280, className = "" }: {
  title: string; spec: VizSpec | null;
  render: (handle: RefObject<ChartHandle | null>) => ReactNode;
  /** Pickers shown in the full screen header as well as under the card title. */
  controls?: ReactNode;
  /** Buttons left of the actions menu (configure, ...). */
  tools?: ReactNode;
  extra?: MenuEntry[];
  height?: number;
  className?: string;
}) {
  const handle = useRef<ChartHandle>(null);
  const fullHandle = useRef<ChartHandle>(null);
  const [full, setFull] = useState(false);
  return (
    <section className={cx("overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]", className)}>
      <header className="flex min-h-10 items-center gap-1 border-b border-[var(--divider)] bg-[var(--raised)] pl-4 pr-1.5">
        <span className="min-w-0 flex-1 truncate font-semibold" title={title}>{title}</span>
        <span className="flex shrink-0 items-center">
          {tools}
          <ChartActions handle={handle} spec={spec} name={title} onFullscreen={() => setFull(true)} extra={extra} />
        </span>
      </header>
      {controls && <div className="border-b border-[var(--divider)] px-4 py-2.5">{controls}</div>}
      <div className="p-2" style={{ height }}>{render(handle)}</div>
      {full && (
        <FullscreenView title={title} onClose={() => setFull(false)}
          actions={<>{controls}<ChartActions handle={fullHandle} spec={spec} name={title} /></>}>
          <div className="h-full">{render(fullHandle)}</div>
        </FullscreenView>
      )}
    </section>
  );
}
