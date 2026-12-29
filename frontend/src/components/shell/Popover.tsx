// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";
import { cx } from "./cx";

export type PopoverProps = {
  anchorRef: RefObject<HTMLElement | null>;
  open: boolean;
  onClose: () => void;
  /** Horizontal alignment against the anchor for bottom/top placement. */
  align?: "start" | "end";
  /** "right" opens beside the anchor (submenus); "bottom" flips to the top when there is no room. */
  side?: "bottom" | "right";
  offset?: number;
  /** For side="right": how far above the anchor top the layer starts. */
  sideTop?: number;
  /** For side="right": horizontal gap to the anchor. */
  sideGap?: number;
  matchWidth?: boolean;
  className?: string;
  style?: CSSProperties;
  children: ReactNode;
  /** Clicks on these elements do not count as outside clicks (the trigger toggles itself). */
  ignore?: RefObject<HTMLElement | null>[];
  role?: string;
  label?: string;
};

/** Anchored layer rendered in a portal. Closes on outside press, Escape, resize and scrolling outside of it. */
export function Popover({ anchorRef, open, onClose, align = "start", side = "bottom", offset = 4, sideTop = 4, sideGap = 2, matchWidth, className, style, children, ignore, role, label }: PopoverProps) {
  const panel = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ top: number; left: number; width?: number; maxHeight?: number } | null>(null);

  useLayoutEffect(() => {
    if (!open) return;
    const a = anchorRef.current;
    const p = panel.current;
    if (!a || !p) return;
    const r = a.getBoundingClientRect();
    const w = p.offsetWidth;
    const h = p.offsetHeight;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    let left: number;
    let top: number;
    if (side === "right") {
      left = r.right + sideGap + w > vw - 8 ? Math.max(8, r.left - w - sideGap) : r.right + sideGap;
      top = Math.max(8, Math.min(vh - h - 8, r.top - sideTop));
    } else {
      left = align === "end" ? r.right - w : r.left;
      left = Math.max(8, Math.min(vw - w - 8, left));
      top = r.bottom + offset + h > vh - 8 && r.top - offset - h > 8 ? r.top - offset - h : r.bottom + offset;
      top = Math.max(8, Math.min(top, vh - h - 8)); // taller than the window: the layer scrolls (max-h below) from the top edge
    }
    setPos({ top, left, width: matchWidth ? r.width : undefined, maxHeight: h >= vh - 16 ? vh - 16 : undefined });
  }, [open, anchorRef, align, side, offset, sideTop, sideGap, matchWidth, children]);

  useEffect(() => {
    if (!open) return;
    const down = (e: MouseEvent) => {
      const t = e.target as Node;
      if (panel.current?.contains(t) || anchorRef.current?.contains(t) || ignore?.some((r) => r.current?.contains(t))) return;
      // nested popovers (submenus) are portaled siblings; they mark themselves
      if ((t as HTMLElement).closest?.("[data-ls-popover]")) return;
      onClose();
    };
    const key = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.stopPropagation();
      // The panel disappears with focus inside it: hand focus back to the control that opened it.
      if (panel.current?.contains(document.activeElement)) anchorRef.current?.querySelector<HTMLElement>("button, a[href], [tabindex]")?.focus();
      onClose();
    };
    const scroll = (e: Event) => { if (!panel.current?.contains(e.target as Node)) onClose(); };
    document.addEventListener("mousedown", down);
    document.addEventListener("keydown", key);
    window.addEventListener("resize", onClose);
    window.addEventListener("scroll", scroll, true);
    return () => {
      document.removeEventListener("mousedown", down);
      document.removeEventListener("keydown", key);
      window.removeEventListener("resize", onClose);
      window.removeEventListener("scroll", scroll, true);
    };
  }, [open, onClose, anchorRef, ignore]);

  if (!open || typeof document === "undefined") return null;
  return createPortal(
    <div ref={panel} data-ls-popover role={role} aria-label={label}
      className={cx("ls-glass ls-pop fixed z-[75] max-w-[calc(100vw-16px)] rounded-lg border border-[var(--line-strong)] shadow-[var(--shadow-menu)]", className)}
      style={{ top: pos?.top ?? 0, left: pos?.left ?? 0, width: pos?.width, maxHeight: pos?.maxHeight, overflowY: pos?.maxHeight ? "auto" : undefined, opacity: pos ? 1 : 0, ...style }}>
      {children}
    </div>,
    document.body,
  );
}
