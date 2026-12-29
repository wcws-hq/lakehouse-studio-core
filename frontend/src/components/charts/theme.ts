// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Chart theme derived from the app's CSS variables at runtime. Nothing here hardcodes a color. */

export type ChartTokens = {
  text: string;
  muted: string;
  faint: string;
  border: string;
  divider: string;
  panel: string;
  bg: string;
  /** Luminous edge of floating layers (tooltips), brighter than `border`. */
  edge: string;
  /** Translucent fill of floating layers. */
  popover: string;
  accent: string;
  ok: string;
  warn: string;
  err: string;
  font: string;
  /** Categorical series palette (--chart-1 ...). */
  palette: string[];
  dark: boolean;
};

let probe: CanvasRenderingContext2D | null | undefined;
const normalized = new Map<string, string>();

/** Turns any CSS color (hex, rgb, hsl, oklch, color-mix) into a form zrender can parse. */
function normalizeColor(value: string): string {
  if (value === "") return "";
  const hit = normalized.get(value);
  if (hit !== undefined) return hit;
  if (probe === undefined) probe = document.createElement("canvas").getContext("2d");
  let out = value;
  if (probe) {
    probe.fillStyle = "#000000";
    probe.fillStyle = value;
    out = String(probe.fillStyle);
  }
  normalized.set(value, out);
  return out;
}

function luminance(color: string): number {
  const m = /rgba?\((\d+),\s*(\d+),\s*(\d+)/.exec(color);
  if (m) return (0.299 * Number(m[1]) + 0.587 * Number(m[2]) + 0.114 * Number(m[3])) / 255;
  const h = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})/i.exec(color);
  return h ? (0.299 * parseInt(h[1], 16) + 0.587 * parseInt(h[2], 16) + 0.114 * parseInt(h[3], 16)) / 255 : 0;
}

const PALETTE_SIZE = 10;

/** Reads the design tokens as seen by `el`, so a scoped override (data-chart-surface) is honored. */
export function readTokens(el: Element): ChartTokens {
  const cs = getComputedStyle(el);
  const raw = (name: string, fallback: string) => cs.getPropertyValue(name).trim() || fallback;
  const color = (name: string, fallback: string) => normalizeColor(raw(name, fallback));
  const text = color("--text", "canvastext");
  const bg = color("--bg", "canvas");
  const palette = Array.from({ length: PALETTE_SIZE }, (_, i) => color(`--chart-${i + 1}`, "")).filter((c) => c !== "");
  return {
    text,
    muted: color("--muted", "graytext"),
    faint: color("--faint", "gray"),
    border: color("--border", "gray"),
    divider: color("--divider", "lightgray"),
    panel: color("--panel", "canvas"),
    bg,
    edge: color("--line-strong", "gray"),
    popover: color("--pop", "canvas"),
    accent: color("--accent", "royalblue"),
    ok: color("--ok", "green"),
    warn: color("--warn", "orange"),
    err: color("--err", "crimson"),
    font: cs.fontFamily || "sans-serif",
    palette: palette.length > 0 ? palette : [color("--accent", "royalblue")],
    dark: luminance(bg) < 0.5,
  };
}

export function withAlpha(color: string, alpha: number): string {
  const m = /rgba?\((\d+),\s*(\d+),\s*(\d+)/.exec(color);
  if (m) return `rgba(${m[1]}, ${m[2]}, ${m[3]}, ${alpha})`;
  const h = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})/i.exec(color);
  return h ? `rgba(${parseInt(h[1], 16)}, ${parseInt(h[2], 16)}, ${parseInt(h[3], 16)}, ${alpha})` : color;
}

/** The ECharts theme object for a set of tokens. */
export function buildTheme(t: ChartTokens, palette: readonly string[]): Record<string, unknown> {
  const axis = {
    axisLine: { show: true, lineStyle: { color: t.border } },
    axisTick: { show: false },
    axisLabel: { color: t.muted, fontSize: 11 },
    nameTextStyle: { color: t.muted, fontSize: 11 },
    splitLine: { show: true, lineStyle: { color: t.divider } },
    splitArea: { show: false },
  };
  return {
    color: [...palette],
    backgroundColor: "transparent",
    textStyle: { color: t.muted, fontFamily: t.font, fontSize: 11 },
    animationDuration: 250,
    animationDurationUpdate: 200,
    legend: {
      textStyle: { color: t.muted, fontSize: 11 },
      pageTextStyle: { color: t.muted },
      pageIconColor: t.muted,
      pageIconInactiveColor: t.faint,
      inactiveColor: t.faint,
      itemWidth: 10,
      itemHeight: 10,
      itemGap: 12,
      icon: "roundRect",
    },
    tooltip: {
      backgroundColor: t.popover,
      borderColor: t.edge,
      borderWidth: 1,
      padding: [8, 12],
      textStyle: { color: t.text, fontSize: 12 },
      extraCssText: [
        "border-radius: 10px",
        "backdrop-filter: blur(14px) saturate(1.3)",
        "-webkit-backdrop-filter: blur(14px) saturate(1.3)",
        t.dark
          ? `box-shadow: 0 14px 36px -8px rgba(0, 0, 0, 0.75), 0 0 30px -10px ${withAlpha(t.accent, 0.6)}`
          : "box-shadow: 0 14px 36px -10px rgba(15, 23, 42, 0.3)",
      ].join("; "),
      axisPointer: { lineStyle: { color: t.edge, width: 1 }, crossStyle: { color: t.edge }, shadowStyle: { color: withAlpha(t.text, 0.06) } },
    },
    axisPointer: { lineStyle: { color: t.edge }, label: { backgroundColor: t.popover, color: t.text, borderColor: t.edge } },
    categoryAxis: { ...axis, splitLine: { show: false } },
    valueAxis: { ...axis, axisLine: { show: false } },
    logAxis: { ...axis, axisLine: { show: false } },
    timeAxis: { ...axis, splitLine: { show: false } },
    dataZoom: {
      textStyle: { color: t.muted },
      borderColor: t.border,
      backgroundColor: "transparent",
      fillerColor: withAlpha(t.accent, 0.18),
      handleStyle: { color: t.panel, borderColor: t.muted },
      moveHandleStyle: { color: t.muted },
      dataBackground: { lineStyle: { color: t.faint }, areaStyle: { color: withAlpha(t.faint, 0.25) } },
      selectedDataBackground: { lineStyle: { color: t.accent }, areaStyle: { color: withAlpha(t.accent, 0.3) } },
    },
    visualMap: { textStyle: { color: t.muted } },
    toolbox: { iconStyle: { borderColor: t.muted }, emphasis: { iconStyle: { borderColor: t.text } } },
    line: { symbol: "circle", symbolSize: 5, smooth: false, lineStyle: { width: 2.25, cap: "round", join: "round" }, emphasis: { lineStyle: { width: 3 } } },
    bar: { itemStyle: { borderRadius: [4, 4, 0, 0] } },
    pie: { itemStyle: { borderColor: t.panel, borderWidth: 1 } },
    funnel: { itemStyle: { borderColor: t.panel, borderWidth: 1 } },
    treemap: { itemStyle: { borderColor: t.panel }, breadcrumb: { itemStyle: { color: t.panel, borderColor: t.border, textStyle: { color: t.muted } } } },
    parallel: { lineStyle: { width: 1.5 } },
    parallelAxis: {
      axisLine: { lineStyle: { color: t.muted } },
      axisTick: { lineStyle: { color: t.muted } },
      axisLabel: { color: t.muted },
      nameTextStyle: { color: t.text, fontWeight: 600 },
      areaSelectStyle: { color: withAlpha(t.accent, 0.3), borderColor: t.accent, borderWidth: 1 },
    },
  };
}

/** Stable name for a theme so identical tokens register once. */
export function themeName(t: ChartTokens, palette: readonly string[]): string {
  const key = [t.text, t.muted, t.faint, t.border, t.divider, t.panel, t.edge, t.popover, t.accent, t.font, ...palette].join("|");
  let h = 5381;
  for (let i = 0; i < key.length; i++) h = ((h << 5) + h + key.charCodeAt(i)) | 0;
  return `ls${(h >>> 0).toString(36)}`;
}
