// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import {
  interpolateBlues,
  interpolateBrBG,
  interpolateCividis,
  interpolateGreens,
  interpolateGreys,
  interpolateMagma,
  interpolateOranges,
  interpolatePiYG,
  interpolatePlasma,
  interpolatePurples,
  interpolateRdBu,
  interpolateRdYlBu,
  interpolateSpectral,
  interpolateViridis,
  interpolateYlOrRd,
  schemeCategory10,
  schemePastel1,
  schemePastel2,
  schemeSet2,
  schemeTableau10,
} from "d3-scale-chromatic";

/* ---------- Categorical palettes ---------- */

const OKABE_ITO = ["#0072b2", "#e69f00", "#009e73", "#cc79a7", "#56b4e9", "#d55e00", "#f0e442", "#8a8f94"];
const VIBRANT = ["#ff3b6b", "#ff9500", "#ffd60a", "#34c759", "#00c7be", "#0a84ff", "#5e5ce6", "#bf5af2", "#ff2d92", "#64d2ff"];

function ramp(interpolate: (t: number) => string, count: number, from: number, to: number): string[] {
  return Array.from({ length: count }, (_, i) => interpolate(from + ((to - from) * i) / Math.max(1, count - 1)));
}

type CategoricalPaletteId = "tableau" | "category10" | "set2" | "pastel" | "vibrant" | "colorblind" | "mono";

const CATEGORICAL_PALETTES: Record<CategoricalPaletteId, { label: string; colors: string[] }> = {
  tableau: { label: "Tableau", colors: [...schemeTableau10] },
  category10: { label: "Category", colors: [...schemeCategory10] },
  set2: { label: "Soft", colors: [...schemeSet2] },
  pastel: { label: "Pastel", colors: [...schemePastel2, schemePastel1[0], schemePastel1[1]] },
  vibrant: { label: "Vibrant", colors: VIBRANT },
  colorblind: { label: "Colorblind safe", colors: OKABE_ITO },
  mono: { label: "Monochrome", colors: ramp(interpolateBlues, 8, 0.8, 0.4) },
};

/* ---------- Sequential and diverging scales ---------- */

export type ScaleId =
  | "blues" | "greens" | "heat" | "viridis" | "diverging"
  | "purples" | "oranges" | "greys" | "cividis" | "plasma" | "magma"
  | "rdylbu" | "piyg" | "spectral" | "brbg";

type ScaleDef = { label: string; kind: "sequential" | "diverging"; at: (t: number) => string };

/** "blues", "greens", "heat", "viridis" and "diverging" are the names saved in existing dashboards and visualizations. */
export const SCALES: Record<ScaleId, ScaleDef> = {
  blues: { label: "Blues", kind: "sequential", at: (t) => interpolateBlues(0.15 + 0.85 * t) },
  greens: { label: "Greens", kind: "sequential", at: (t) => interpolateGreens(0.15 + 0.85 * t) },
  heat: { label: "Heat", kind: "sequential", at: (t) => interpolateYlOrRd(0.1 + 0.9 * t) },
  viridis: { label: "Viridis", kind: "sequential", at: interpolateViridis },
  purples: { label: "Purples", kind: "sequential", at: (t) => interpolatePurples(0.15 + 0.85 * t) },
  oranges: { label: "Oranges", kind: "sequential", at: (t) => interpolateOranges(0.15 + 0.85 * t) },
  greys: { label: "Greys", kind: "sequential", at: (t) => interpolateGreys(0.15 + 0.85 * t) },
  cividis: { label: "Cividis", kind: "sequential", at: interpolateCividis },
  plasma: { label: "Plasma", kind: "sequential", at: interpolatePlasma },
  magma: { label: "Magma", kind: "sequential", at: interpolateMagma },
  diverging: { label: "Red to blue", kind: "diverging", at: interpolateRdBu },
  rdylbu: { label: "Red, yellow, blue", kind: "diverging", at: interpolateRdYlBu },
  piyg: { label: "Pink to green", kind: "diverging", at: interpolatePiYG },
  spectral: { label: "Spectral", kind: "diverging", at: interpolateSpectral },
  brbg: { label: "Brown to teal", kind: "diverging", at: interpolateBrBG },
};

export function isScaleId(v: unknown): v is ScaleId {
  return typeof v === "string" && Object.prototype.hasOwnProperty.call(SCALES, v);
}

/**
 * Sequential ramps are drawn for white paper: light for small values, dark for large. On a dark surface the same ramp would make the
 * largest values vanish into the background, so a dark `surface` flips the single hue ramps (large values glow), lifts the perceptual
 * ramps off pure black and keeps both ends of a diverging scale visible.
 */
const ON_DARK: Partial<Record<ScaleId, "flip" | "lift">> = {
  blues: "flip", greens: "flip", heat: "flip", purples: "flip", oranges: "flip", greys: "flip",
  viridis: "lift", plasma: "lift", magma: "lift", cividis: "lift",
};

function onDark(id: ScaleId, t: number): number {
  const how = ON_DARK[id];
  if (how === "flip") return 0.8 * (1 - t);
  if (how === "lift") return 0.15 + 0.85 * t;
  return SCALES[id].kind === "diverging" ? 0.1 + 0.8 * t : t;
}

/** Color at t in 0..1 as a CSS color string. Unknown ids fall back to blues. `dark` adapts the scale to a dark chart surface. */
export function scaleColor(id: string, t: number, dark = false): string {
  const key: ScaleId = isScaleId(id) ? id : "blues";
  const x = Number.isFinite(t) ? Math.min(1, Math.max(0, t)) : 0;
  return SCALES[key].at(dark ? onDark(key, x) : x);
}

/** Evenly spaced colors along a scale, for visual maps and gradients. */
export function scaleColors(id: string, steps = 9, dark = false): string[] {
  return Array.from({ length: steps }, (_, i) => scaleColor(id, i / Math.max(1, steps - 1), dark));
}

/* ---------- Chart themes (per dashboard) ---------- */

export type ChartThemeId = "default" | "light" | "dark" | "vibrant" | "pastel" | "mono" | "colorblind" | "custom";

/** What a dashboard persists: the theme id plus the palette when the id is "custom". */
export type ChartTheme = { id: ChartThemeId; colors?: string[] };

export const DEFAULT_CHART_THEME: ChartTheme = { id: "default" };

/** `surface` forces the chart surface (text, grid and panel colors) to light or dark regardless of the app theme. */
export const CHART_THEMES: { id: ChartThemeId; label: string; description: string; colors: string[] | null; surface: "auto" | "light" | "dark" }[] = [
  { id: "default", label: "Default", description: "Follows the app theme", colors: null, surface: "auto" },
  { id: "light", label: "Light", description: "Light surface, classic palette", colors: CATEGORICAL_PALETTES.tableau.colors, surface: "light" },
  { id: "dark", label: "Dark", description: "Dark surface, bright palette", colors: CATEGORICAL_PALETTES.set2.colors.concat(["#ffd92f", "#e5c494"]), surface: "dark" },
  { id: "vibrant", label: "Vibrant", description: "Saturated colors", colors: CATEGORICAL_PALETTES.vibrant.colors, surface: "auto" },
  { id: "pastel", label: "Pastel", description: "Soft colors", colors: CATEGORICAL_PALETTES.pastel.colors, surface: "auto" },
  { id: "mono", label: "Monochrome", description: "One hue in steps", colors: CATEGORICAL_PALETTES.mono.colors, surface: "auto" },
  { id: "colorblind", label: "Colorblind safe", description: "Okabe and Ito palette", colors: CATEGORICAL_PALETTES.colorblind.colors, surface: "auto" },
  { id: "custom", label: "Custom", description: "Your own colors", colors: null, surface: "auto" },
];

export const MAX_CUSTOM_COLORS = 12;
const HEX = /^#[0-9a-f]{6}$/i;

/** Accepts anything read from a saved definition and returns a valid theme. */
export function normalizeChartTheme(raw: unknown): ChartTheme {
  if (!raw || typeof raw !== "object") return DEFAULT_CHART_THEME;
  const r = raw as { id?: unknown; colors?: unknown };
  const id = CHART_THEMES.some((t) => t.id === r.id) ? (r.id as ChartThemeId) : "default";
  if (id !== "custom") return { id };
  const colors = Array.isArray(r.colors) ? r.colors.filter((c): c is string => typeof c === "string" && HEX.test(c)).slice(0, MAX_CUSTOM_COLORS) : [];
  return colors.length > 0 ? { id, colors } : DEFAULT_CHART_THEME;
}

/** The series palette of a theme, or null when the theme uses the app's own palette. */
export function themePalette(theme: ChartTheme): string[] | null {
  if (theme.id === "custom") return theme.colors && theme.colors.length > 0 ? theme.colors : null;
  return CHART_THEMES.find((t) => t.id === theme.id)?.colors ?? null;
}

export function themeSurface(theme: ChartTheme): "auto" | "light" | "dark" {
  return CHART_THEMES.find((t) => t.id === theme.id)?.surface ?? "auto";
}

/** Named palettes a single notebook or SQL visualization can pick, on top of "default" (the theme palette). */
export const VIZ_PALETTE_CHOICES: { id: string; label: string; colors: string[] }[] = [
  { id: "warm", label: "Warm", colors: ["#e65b77", "#e0a030", "#c9753d", "#f2c14e", "#d1495b", "#edae49", "#b5532f", "#f4845f"] },
  { id: "cool", label: "Cool", colors: ["#2eaeef", "#4299e0", "#3ba65e", "#7fc8a9", "#8a7be0", "#5b8def", "#26a69a", "#6d9eeb"] },
  { id: "pastel", label: "Pastel", colors: CATEGORICAL_PALETTES.pastel.colors },
  { id: "vibrant", label: "Vibrant", colors: CATEGORICAL_PALETTES.vibrant.colors },
  { id: "colorblind", label: "Colorblind safe", colors: CATEGORICAL_PALETTES.colorblind.colors },
  { id: "mono", label: "Monochrome", colors: CATEGORICAL_PALETTES.mono.colors },
  { id: "tableau", label: "Tableau", colors: CATEGORICAL_PALETTES.tableau.colors },
];

/** Colors for a saved per-visualization palette id; null for "default" or unknown ids (use the theme palette). */
export function vizPalette(id: string | undefined | null): string[] | null {
  return VIZ_PALETTE_CHOICES.find((p) => p.id === id)?.colors ?? null;
}

/** Color for the nth series, cycling. */
export function paletteColor(palette: readonly string[], index: number): string {
  return palette[((index % palette.length) + palette.length) % palette.length];
}

/** Black or white text color that stays legible on a #rrggbb or rgb() background. */
export function readableOn(color: string): string {
  let r = 0;
  let g = 0;
  let b = 0;
  const rgb = /rgba?\((\d+),\s*(\d+),\s*(\d+)/.exec(color);
  if (rgb) {
    r = Number(rgb[1]);
    g = Number(rgb[2]);
    b = Number(rgb[3]);
  } else if (HEX.test(color)) {
    r = parseInt(color.slice(1, 3), 16);
    g = parseInt(color.slice(3, 5), 16);
    b = parseInt(color.slice(5, 7), 16);
  }
  return (0.299 * r + 0.587 * g + 0.114 * b) / 255 > 0.58 ? "#0b1620" : "#ffffff";
}
