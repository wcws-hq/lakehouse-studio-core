// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";

/** Small label shown on hover or keyboard focus of the wrapped control. */
export function Tooltip({ label, children, side = "bottom", delay = 400 }: { label: ReactNode; children: ReactNode; side?: "bottom" | "top" | "right"; delay?: number }) {
  const id = useId();
  const ref = useRef<HTMLSpanElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const [pos, setPos] = useState<{ x: number; y: number } | null>(null);

  useEffect(() => () => clearTimeout(timer.current), []);
  if (!label) return <>{children}</>;

  const show = () => {
    clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      const r = ref.current?.getBoundingClientRect();
      if (!r) return;
      setPos(side === "right" ? { x: r.right + 6, y: r.top + r.height / 2 } : { x: r.left + r.width / 2, y: side === "top" ? r.top - 6 : r.bottom + 6 });
    }, delay);
  };
  const hide = () => { clearTimeout(timer.current); setPos(null); };
  const transform = side === "right" ? "translateY(-50%)" : side === "top" ? "translate(-50%, -100%)" : "translateX(-50%)";

  return (
    <span ref={ref} className="inline-flex" aria-describedby={pos ? id : undefined} onMouseEnter={show} onMouseLeave={hide} onFocus={show} onBlur={hide} onMouseDown={hide}>
      {children}
      {pos && createPortal(
        <div id={id} role="tooltip" ref={(el) => {
          // keep centered tooltips inside the window
          if (el && side !== "right") {
            const w = el.offsetWidth;
            el.style.left = `${Math.max(w / 2 + 8, Math.min(window.innerWidth - w / 2 - 8, pos.x))}px`;
          }
        }} className="ls-fade pointer-events-none fixed z-[80] max-w-[280px] rounded-md border border-[var(--line-strong)] bg-[var(--tooltip-bg)] px-2 py-1 text-[12px] font-medium leading-4 text-[var(--tooltip-fg)] shadow-[var(--shadow-menu)]"
          style={{ left: pos.x, top: pos.y, transform }}>
          {label}
        </div>,
        document.body,
      )}
    </span>
  );
}
