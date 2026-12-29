// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Minimize2 } from "lucide-react";
import { IconButton } from "@/components/shell";
import { ChartThemeProvider } from "./context";
import { DEFAULT_CHART_THEME, themeSurface, type ChartTheme } from "./palettes";

/** Calls `onEscape` when Escape is pressed while `active`. Capture phase, so it wins over editors and menus inside. */
function useEscape(active: boolean, onEscape: () => void) {
  const ref = useRef(onEscape);
  useEffect(() => {
    ref.current = onEscape;
  });
  useEffect(() => {
    if (!active) return;
    const key = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      // Leave Escape to an open menu, popover or dialog above the overlay.
      if (document.querySelector("[role=menu], [role=dialog]:not([data-fullscreen])")) return;
      e.stopPropagation();
      ref.current();
    };
    document.addEventListener("keydown", key, true);
    return () => document.removeEventListener("keydown", key, true);
  }, [active]);
}

/**
 * Full viewport overlay for read-only content such as a chart. Mount it while open: `{open && <FullscreenView ...>}`.
 * Escape or the button closes it. Children are mounted fresh, so use it for views that derive everything from props.
 */
export function FullscreenView({ title, actions, theme = DEFAULT_CHART_THEME, onClose, children }: { title: ReactNode; actions?: ReactNode; /** Dashboard theme to keep (palette and forced Light or Dark surface) because the overlay lives outside the dashboard tree. */ theme?: ChartTheme; onClose: () => void; children: ReactNode }) {
  const surface = themeSurface(theme);
  useEscape(true, onClose);
  useEffect(() => {
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prev;
    };
  }, []);
  if (typeof document === "undefined") return null;
  return createPortal(
    <div data-fullscreen data-chart-surface={surface === "auto" ? undefined : surface} role="dialog" aria-modal="true" aria-label={typeof title === "string" ? title : "Full screen"} className="fixed inset-0 z-[55] flex flex-col bg-[var(--bg)] text-[var(--text)]">
      <div className="flex h-11 shrink-0 items-center gap-2 border-b border-[var(--divider)] px-4">
        <div className="min-w-0 flex-1 truncate text-[14px] font-semibold">{title}</div>
        {actions}
        <IconButton label="Exit full screen (Esc)" icon={<Minimize2 />} onClick={onClose} />
      </div>
      <div className="min-h-0 flex-1 p-4">
        <ChartThemeProvider theme={theme} className="h-full">{children}</ChartThemeProvider>
      </div>
    </div>,
    document.body,
  );
}
