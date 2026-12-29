// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent as ReactPointerEvent, type ReactNode, type RefObject } from "react";
import { cx } from "../ui";
import { readStored, writeStored } from "./model";

const STORAGE_KEY = "ls-docintel-split";
const DEFAULT_WIDTH = 440;
const MIN_PANE = 340;
const MIN_CANVAS = 380;
const STEP = 16;

/** Width of an element, kept current while it resizes. 0 until the first measurement. */
export function useElementWidth<T extends HTMLElement>(): [RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setWidth(el.clientWidth));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, width];
}

/**
 * The canvas on the left and the tabs on the right, with a draggable divider whose position is remembered (localStorage `ls-docintel-split`,
 * the width of the right pane). The divider also moves with the arrow keys; a double click restores the default. `stacked` puts the pane
 * under the canvas (no divider).
 */
export function SplitLayout({ left, right, stacked, mode }: { left: ReactNode; right: ReactNode; stacked: boolean; mode: "page" | "inline" }) {
  const box = useRef<HTMLDivElement>(null);
  const [stored, setStored] = useState<number>(() => readStored(STORAGE_KEY, DEFAULT_WIDTH));
  const [boxWidth, setBoxWidth] = useState(0);
  const [dragging, setDragging] = useState(false);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setBoxWidth(el.clientWidth));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const max = Math.max(MIN_PANE, boxWidth - MIN_CANVAS);
  const width = Math.min(max, Math.max(MIN_PANE, Number.isFinite(stored) ? stored : DEFAULT_WIDTH));
  const set = (w: number, persist: boolean) => {
    const next = Math.min(max, Math.max(MIN_PANE, Math.round(w)));
    setStored(next);
    if (persist) writeStored(STORAGE_KEY, next);
  };

  const down = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    setDragging(true);
  };
  const move = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!dragging || !box.current) return;
    set(box.current.getBoundingClientRect().right - e.clientX, false);
  };
  const up = () => {
    if (!dragging) return;
    setDragging(false);
    writeStored(STORAGE_KEY, width);
  };
  const keys = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "ArrowLeft") set(width + STEP, true);
    else if (e.key === "ArrowRight") set(width - STEP, true);
    else if (e.key === "Home") set(MIN_PANE, true);
    else if (e.key === "End") set(max, true);
    else return;
    e.preventDefault();
  };

  if (stacked) {
    const page = mode === "page";
    return (
      <div ref={box} className={cx("flex min-h-0 min-w-0 flex-col gap-3", !page && "flex-1")}>
        <div className={cx("min-h-0 min-w-0", page ? "h-[70vh] min-h-[420px]" : "flex-[11_1_0%]")}>{left}</div>
        <div className={cx("min-h-0 min-w-0", page ? "h-[75vh] min-h-[420px]" : "flex-[9_1_0%]")}>{right}</div>
      </div>
    );
  }
  return (
    <div ref={box} className="flex min-h-0 min-w-0 flex-1 flex-row">
      <div className="min-h-0 min-w-0 flex-1">{left}</div>
      <div role="separator" aria-orientation="vertical" aria-label="Resize the details panel" aria-valuenow={width} aria-valuemin={MIN_PANE} aria-valuemax={max} tabIndex={0}
        onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up} onKeyDown={keys} onDoubleClick={() => set(DEFAULT_WIDTH, true)} title="Drag to resize, double click to reset"
        className={cx("group relative w-3 shrink-0 cursor-col-resize touch-none outline-none before:absolute before:inset-y-2 before:left-1/2 before:w-0.5 before:-translate-x-1/2 before:rounded-full before:bg-[var(--divider)] before:transition-colors",
          "hover:before:bg-[var(--accent)] focus-visible:before:bg-[var(--focus)]", dragging && "before:bg-[var(--accent)]")} />
      <div className="min-h-0 shrink-0" style={{ width }}>{right}</div>
    </div>
  );
}
