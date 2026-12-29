// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type ReactNode } from "react";
import ReactGridLayout, { useContainerWidth, type Layout } from "react-grid-layout";
import "react-grid-layout/css/styles.css";
import "./grid.css";
import { GRID_COLS, GRID_GAP, ROW_HEIGHT } from "./normalize";
import type { Widget, WidgetType } from "./types";

type Rect = { x: number; y: number; w: number; h: number };

/**
 * The 6 column grid. In edit mode widgets drag and resize with snapping, and an armed tool lets the user draw a new widget
 * (drag a rectangle, or click for the default size). `minRows` keeps the drawing area tall enough to reach below the last widget.
 */
export default function Canvas({ widgets, edit, selectedId, armed, minRows = 12, onLayout, onDraw, children }: {
  widgets: Widget[];
  edit: boolean;
  selectedId: string | null;
  armed: WidgetType | null;
  minRows?: number;
  onLayout: (items: Layout) => void;
  onDraw: (rect: Rect) => void;
  children: ReactNode;
}) {
  const { width, containerRef, mounted } = useContainerWidth({ measureBeforeMount: true });
  const [drag, setDrag] = useState<{ a: { c: number; r: number }; b: { c: number; r: number } } | null>(null);
  const overlay = useRef<HTMLDivElement>(null);

  const layout: Layout = widgets.map((w) => ({ i: w.id, x: w.x, y: w.y, w: w.w, h: w.h, minW: 1, minH: 1 }));
  const bottom = widgets.reduce((m, w) => Math.max(m, w.y + w.h), 0);
  const rows = Math.max(minRows, bottom + 4);
  const unitX = (width + GRID_GAP) / GRID_COLS;
  const unitY = ROW_HEIGHT + GRID_GAP;

  const cellAt = (e: React.PointerEvent) => {
    const r = overlay.current!.getBoundingClientRect();
    return { c: Math.max(0, Math.min(GRID_COLS - 1, Math.floor((e.clientX - r.left) / unitX))), r: Math.max(0, Math.floor((e.clientY - r.top) / unitY)) };
  };
  const rect = drag && { x: Math.min(drag.a.c, drag.b.c), y: Math.min(drag.a.r, drag.b.r), w: Math.abs(drag.a.c - drag.b.c) + 1, h: Math.abs(drag.a.r - drag.b.r) + 1 };

  return (
    <div ref={containerRef} className={edit ? "canvas-edit relative" : "relative"} style={{ minHeight: rows * unitY }} data-selected={selectedId ?? ""}>
      {edit && <div aria-hidden className="canvas-grid pointer-events-none absolute inset-0" style={{ backgroundSize: `${unitX}px ${unitY}px`, backgroundPosition: `-${GRID_GAP / 2}px -${GRID_GAP / 2}px` }} />}
      {mounted && (
        <ReactGridLayout layout={layout} width={width} gridConfig={{ cols: GRID_COLS, rowHeight: ROW_HEIGHT, margin: [GRID_GAP, GRID_GAP], containerPadding: [0, 0], maxRows: 1000 }}
          dragConfig={{ enabled: edit && !armed, handle: ".widget-handle", cancel: ".no-drag" }} resizeConfig={{ enabled: edit && !armed, handles: ["se", "e", "s", "sw", "w", "n", "ne", "nw"] }}
          onLayoutChange={onLayout}>
          {children}
        </ReactGridLayout>
      )}
      {edit && armed && (
        <div ref={overlay} className="absolute inset-0 z-20 cursor-crosshair touch-none"
          onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); const c = cellAt(e); setDrag({ a: c, b: c }); }}
          onPointerMove={(e) => drag && setDrag({ ...drag, b: cellAt(e) })}
          onPointerUp={() => { if (rect) onDraw(rect); setDrag(null); }}>
          {rect && (
            <div className="absolute rounded-lg border border-[var(--focus)] bg-[var(--accent-bg)] shadow-[0_0_24px_-8px_var(--accent)]"
              style={{ left: rect.x * unitX, top: rect.y * unitY, width: rect.w * unitX - GRID_GAP, height: rect.h * unitY - GRID_GAP }} />
          )}
        </div>
      )}
    </div>
  );
}
