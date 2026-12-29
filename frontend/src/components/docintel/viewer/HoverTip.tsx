// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useLayoutEffect, useRef } from "react";
import { createPortal } from "react-dom";
import type { Overlay } from "./model";

const GAP = 14;

/** Puts the card beside a point, flipping it to the other side of the point when it would leave the window. */
function place(el: HTMLElement, x: number, y: number) {
  const w = el.offsetWidth;
  const h = el.offsetHeight;
  el.style.left = `${x + GAP + w > window.innerWidth - 8 ? Math.max(8, x - GAP - w) : x + GAP}px`;
  el.style.top = `${y + GAP + h > window.innerHeight - 8 ? Math.max(8, y - GAP - h) : y + GAP}px`;
}

/**
 * The card shown while a box on the page is hovered or focused: what it is, its text and the facts the box carries. With `follow` it moves with
 * the pointer (written straight to the element, so moving does not render anything); a focused box keeps it at the box.
 */
export function HoverTip({ overlay, x, y, follow }: { overlay: Overlay; x: number; y: number; follow: boolean }) {
  const el = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => { if (el.current) place(el.current, x, y); }, [x, y, overlay]);
  useEffect(() => {
    if (!follow) return;
    const move = (e: PointerEvent) => { if (el.current) place(el.current, e.clientX, e.clientY); };
    window.addEventListener("pointermove", move, { passive: true });
    return () => window.removeEventListener("pointermove", move);
  }, [follow]);
  return createPortal(
    <div ref={el} role="tooltip" style={{ left: x, top: y }}
      className="ls-fade pointer-events-none fixed z-[80] w-max max-w-[320px] rounded-lg border border-[var(--line-strong)] bg-[var(--tooltip-bg)] px-3 py-2 text-[12px] leading-4 text-[var(--tooltip-fg)] shadow-[var(--shadow-menu)]">
      <div className="flex items-center gap-1.5 font-semibold">
        <span aria-hidden className="size-2 shrink-0 rounded-sm" style={{ background: overlay.color }} />
        <span className="truncate">{overlay.title}</span>
      </div>
      {overlay.text && <p className="mt-1 line-clamp-4 break-words opacity-90">{overlay.text}</p>}
      {overlay.rows.length > 0 && (
        <dl className="mt-1.5 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-0.5">
          {overlay.rows.map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="opacity-70">{k}</dt>
              <dd className="min-w-0 break-words">{v}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>,
    document.body,
  );
}
