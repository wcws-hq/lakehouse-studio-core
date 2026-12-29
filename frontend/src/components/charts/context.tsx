// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { createContext, useContext, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import "./charts.css";
import { DEFAULT_CHART_THEME, themePalette, themeSurface, type ChartTheme } from "./palettes";
import { readTokens, type ChartTokens } from "./theme";

/** What a chart needs to style itself: the tokens as seen from its place in the tree and the series palette. */
type ChartEnv = { tokens: ChartTokens; palette: string[]; /** Changes whenever the look changes, so charts rebuild. */ key: string };

/* ---- app theme changes: html[data-theme], class and style attributes ---- */

let version = 0;
const listeners = new Set<() => void>();
let observer: MutationObserver | null = null;

function subscribe(cb: () => void) {
  if (!observer) {
    observer = new MutationObserver(() => {
      version++;
      listeners.forEach((l) => l());
    });
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "class", "style"] });
  }
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
    if (listeners.size === 0) {
      observer?.disconnect();
      observer = null;
    }
  };
}

/** -1 on the server and during hydration, then the number of theme changes seen so far. */
function useThemeVersion(): number {
  return useSyncExternalStore(subscribe, () => version, () => -1);
}

function makeEnv(el: Element, palette: string[] | null, v: number): ChartEnv {
  const tokens = readTokens(el);
  const colors = palette ?? tokens.palette;
  return { tokens, palette: colors, key: `${v}|${colors.join(",")}|${tokens.text}|${tokens.panel}` };
}

/** `env` is null until the provider has measured its tokens; charts wait instead of flashing the app look. */
const ChartEnvContext = createContext<{ env: ChartEnv | null } | null>(null);

let rootEnv: { v: number; env: ChartEnv } | null = null;

/** Tokens of the document root, measured once per theme change and shared by every chart. */
function rootEnvFor(v: number): ChartEnv {
  if (rootEnv?.v === v) return rootEnv.env;
  const env = makeEnv(document.documentElement, null, v);
  // charts.css can still be loading (dev); an env measured before it applied has no palette tokens and must not be kept
  if (getComputedStyle(document.documentElement).getPropertyValue("--chart-1").trim() !== "") rootEnv = { v, env };
  return env;
}

/** Theme and palette for charts below this point, or null until the browser has measured the tokens. */
export function useChartEnv(): ChartEnv | null {
  const scoped = useContext(ChartEnvContext);
  const v = useThemeVersion();
  if (scoped) return scoped.env;
  if (v < 0) return null;
  return rootEnvFor(v);
}

/** Series colors in effect here (dashboard theme, else the app palette). Empty until measured. */
export function useChartPalette(): string[] {
  return useChartEnv()?.palette ?? [];
}

/**
 * Applies a dashboard chart theme to every chart below it: the palette, and for the Light and Dark themes a forced surface.
 * Wrap the dashboard editor canvas, the viewer and the print view in the same provider so they always agree.
 */
export function ChartThemeProvider({ theme = DEFAULT_CHART_THEME, className, children }: { theme?: ChartTheme; className?: string; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const v = useThemeVersion();
  const surface = themeSurface(theme);
  const palette = themePalette(theme);
  const paletteKey = palette?.join(",") ?? "";
  const [env, setEnv] = useState<ChartEnv | null>(null);

  useLayoutEffect(() => {
    if (ref.current && v >= 0) setEnv(makeEnv(ref.current, paletteKey ? paletteKey.split(",") : null, v));
  }, [v, surface, paletteKey]);

  const ctx = useMemo(() => ({ env }), [env]);

  return (
    <div ref={ref} data-chart-surface={surface === "auto" ? undefined : surface} className={className ?? (surface === "auto" ? "contents" : "min-h-full")}>
      <ChartEnvContext.Provider value={ctx}>{children}</ChartEnvContext.Provider>
    </div>
  );
}
