// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Lock, LockOpen, Maximize, Minus, Plus } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { IconButton, cx } from "@/components/shell";

type View = { x: number; y: number; k: number };
export type MiniNode = { id: string; x: number; y: number; w: number; h: number; color: string; focus: boolean };
const MIN_K = 0.2;
const MAX_K = 2;
const MAP_W = 184;
const MAP_H = 116;
const MAP_MIN_CANVAS = 560;

const GRID = "radial-gradient(circle, color-mix(in srgb, var(--text) 16%, transparent) 1px, transparent 1.2px)";
const AURORA = "radial-gradient(640px 320px at 50% 0%, var(--accent-bg), transparent 72%), radial-gradient(420px 260px at 100% 100%, var(--accent-2-bg), transparent 70%)";

/** Pannable, zoomable surface with a dotted grid, zoom controls and a minimap. Content is laid out in a `width` x `height` box. */
export default function Canvas({ width, height, fitKey, minimap, children, onBackgroundClick }: {
  width: number; height: number; fitKey: string; minimap: MiniNode[]; children: ReactNode; onBackgroundClick?: () => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<View>({ x: 0, y: 0, k: 1 });
  const [size, setSize] = useState({ w: 0, h: 0 });
  const [locked, setLocked] = useState(false);
  const drag = useRef<{ x: number; y: number; view: View; moved: boolean } | null>(null);
  const touched = useRef(false);
  const viewRef = useRef(view);
  useEffect(() => { viewRef.current = view; });

  const fit = useCallback(() => {
    const el = box.current;
    if (!el || !width || !height) return;
    const { clientWidth: cw, clientHeight: ch } = el;
    const k = Math.min(1, Math.max(MIN_K, Math.min((cw - 80) / width, (ch - 80) / height)));
    setView({ k, x: (cw - width * k) / 2, y: Math.max(24, (ch - height * k) / 2) });
  }, [width, height]);

  useLayoutEffect(() => { touched.current = false; fit(); }, [fit, fitKey]);

  // Keep the whole graph in view while the surface resizes (side panel opening) until the user pans or zooms.
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(() => { setSize({ w: el.clientWidth, h: el.clientHeight }); if (!touched.current) fit(); });
    ro.observe(el);
    return () => ro.disconnect();
  }, [fit]);

  const zoomAt = useCallback((px: number, py: number, factor: number) => {
    const v = viewRef.current;
    touched.current = true;
    const k = Math.min(MAX_K, Math.max(MIN_K, v.k * factor));
    setView({ k, x: px - ((px - v.x) / v.k) * k, y: py - ((py - v.y) / v.k) * k });
  }, []);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      if (locked) return;
      e.preventDefault();
      const r = el.getBoundingClientRect();
      if (e.ctrlKey || e.metaKey) zoomAt(e.clientX - r.left, e.clientY - r.top, Math.exp(-e.deltaY * 0.01));
      else { touched.current = true; setView((v) => ({ ...v, x: v.x - e.deltaX, y: v.y - e.deltaY })); }
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, [locked, zoomAt]);

  const center = (factor: number) => { const el = box.current; if (el) zoomAt(el.clientWidth / 2, el.clientHeight / 2, factor); };

  /** Move the viewport so the clicked point of the minimap is at the middle of the surface. */
  const jump = (e: React.MouseEvent<HTMLDivElement>) => {
    const el = box.current;
    if (!el || locked) return;
    const r = e.currentTarget.getBoundingClientRect();
    const s = Math.min(r.width / width, r.height / height);
    const cx0 = (e.clientX - r.left - (r.width - width * s) / 2) / s;
    const cy0 = (e.clientY - r.top - (r.height - height * s) / 2) / s;
    touched.current = true;
    setView((v) => ({ ...v, x: el.clientWidth / 2 - cx0 * v.k, y: el.clientHeight / 2 - cy0 * v.k }));
  };

  const showMap = size.w >= MAP_MIN_CANVAS && width > 0 && height > 0;

  return (
    <div ref={box} className={cx("relative h-full w-full overflow-hidden select-none", locked ? "cursor-default" : "cursor-grab active:cursor-grabbing")}
      style={{ backgroundImage: `${GRID}, ${AURORA}`, backgroundSize: `${16 * view.k}px ${16 * view.k}px, 100% 100%, 100% 100%`, backgroundPosition: `${view.x}px ${view.y}px, 0 0, 0 0` }}
      onMouseDown={(e) => { if (locked || e.button !== 0) return; drag.current = { x: e.clientX, y: e.clientY, view: viewRef.current, moved: false }; }}
      onMouseMove={(e) => {
        const d = drag.current;
        if (!d) return;
        const dx = e.clientX - d.x, dy = e.clientY - d.y;
        if (Math.abs(dx) + Math.abs(dy) > 3) { d.moved = true; touched.current = true; }
        setView({ ...d.view, x: d.view.x + dx, y: d.view.y + dy });
      }}
      onMouseUp={() => { const d = drag.current; drag.current = null; if (d && !d.moved) onBackgroundClick?.(); }}
      onMouseLeave={() => { drag.current = null; }}>
      <div style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.k})`, transformOrigin: "0 0", width, height, position: "absolute", left: 0, top: 0 }}>
        {children}
      </div>
      <div className="ls-glass absolute bottom-4 left-4 flex flex-col items-center overflow-hidden rounded-lg border border-[var(--line-strong)] shadow-[var(--shadow-card)]" onMouseDown={(e) => e.stopPropagation()}>
        <IconButton label="Zoom in" icon={<Plus />} onClick={() => center(1.25)} className="rounded-none" />
        <span className="w-full border-y border-[var(--divider)] py-0.5 text-center text-[11px] tabular-nums text-[var(--muted)]" aria-label="Zoom level">{Math.round(view.k * 100)}%</span>
        <IconButton label="Zoom out" icon={<Minus />} onClick={() => center(0.8)} className="rounded-none" />
        <IconButton label="Fit view" icon={<Maximize />} onClick={() => { touched.current = false; fit(); }} className="rounded-none border-t border-[var(--divider)]" />
        <IconButton label={locked ? "Unlock canvas" : "Lock canvas"} icon={locked ? <Lock /> : <LockOpen />} active={locked} onClick={() => setLocked((l) => !l)} className="rounded-none border-t border-[var(--divider)]" />
      </div>
      {showMap && (
        <div role="img" aria-label="Minimap of the lineage graph" className="ls-glass absolute bottom-4 right-4 cursor-crosshair overflow-hidden rounded-lg border border-[var(--line-strong)] shadow-[var(--shadow-card)]"
          style={{ width: MAP_W, height: MAP_H }} onMouseDown={(e) => { e.stopPropagation(); jump(e); }}>
          <svg width={MAP_W} height={MAP_H} viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="xMidYMid meet" className="block" aria-hidden>
            {minimap.map((n) => <rect key={n.id} x={n.x} y={n.y} width={n.w} height={n.h} rx={10} fill={n.color} fillOpacity={n.focus ? 0.9 : 0.5} />)}
            <rect x={-view.x / view.k} y={-view.y / view.k} width={size.w / view.k} height={size.h / view.k} fill="var(--accent-bg)" stroke="var(--accent)" strokeWidth={Math.max(width, height) / 90} rx={8} />
          </svg>
        </div>
      )}
    </div>
  );
}
