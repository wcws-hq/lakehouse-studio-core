// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { compactNumber, escapeHtml, exactNumber } from "./format";
import type { GeoIndex } from "./geo/regions";
import type { AxisSpec, LegendMode, TipExtra, ValueFmt } from "./spec";
import type { ChartTokens } from "./theme";

export type Opt = Record<string, unknown>;

export type BuildContext = {
  tokens: ChartTokens;
  /** Series palette in effect (theme palette or per-chart override). */
  palette: readonly string[];
  /** Series or slice names switched off through the legend. */
  hidden?: ReadonlySet<string>;
  /** Map charts: the loaded geometry of the spec. */
  geo?: GeoIndex | null;
  /** Word clouds: called with how many words the layout placed whenever the chart lays out (first draw and every resize). */
  onWordsPlaced?: (placed: number) => void;
};

export const fmtAxis: ValueFmt = compactNumber;

/** Longest string length (at least `floor`), capped at `cap`. A loop, not Math.max(...list): spreading 100k+ items overflows the call stack. */
export function maxLength(list: readonly string[], floor: number, cap: number): number {
  let m = floor;
  for (const s of list) if (s.length > m) m = s.length;
  return Math.min(cap, m);
}

export type TipRow = { color?: string; name: string; value: string };

/** Series colors come from saved configs (editable through the API), so only plain CSS color syntax may reach tooltip HTML. */
const SAFE_COLOR = /^[#\w(),.%\s-]+$/;

/** Tooltip body: optional title, color-keyed rows, extra label/value lines. Names and values are escaped. */
export function tipHtml(t: ChartTokens, title: string | undefined, rows: TipRow[], extras?: TipExtra[]): string {
  const line = (left: string, right: string, color?: string) =>
    `<div style="display:flex;align-items:center;gap:8px;line-height:16px">${
      color && SAFE_COLOR.test(color) ? `<span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:${color}"></span>` : ""
    }<span style="flex:1;min-width:0;color:${t.muted};max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(left)}</span><span style="font-variant-numeric:tabular-nums">${escapeHtml(right)}</span></div>`;
  const shown = rows.slice(0, 14);
  let html = "";
  if (title) html += `<div style="font-weight:600;margin-bottom:4px">${escapeHtml(title)}</div>`;
  html += shown.map((r) => line(r.name, r.value, r.color)).join("");
  if (rows.length > shown.length) html += `<div style="color:${t.muted}">+${rows.length - shown.length} more</div>`;
  if (extras && extras.length > 0) {
    html += `<div style="margin-top:${rows.length > 0 ? 4 : 0}px;padding-top:${rows.length > 0 ? 4 : 0}px;${rows.length > 0 ? `border-top:1px solid ${t.divider}` : ""}">${extras.map((e) => line(e.label, e.value)).join("")}</div>`;
  }
  return html;
}

export const TOOLTIP_BASE = { appendToBody: true, confine: true, transitionDuration: 0, borderWidth: 1 } as const;

/** Names switched off through the legend as the `selected` map ECharts expects. */
function legendSelected(names: string[], hidden?: ReadonlySet<string>): Record<string, boolean> | undefined {
  if (!hidden || hidden.size === 0) return undefined;
  return Object.fromEntries(names.filter((n) => hidden.has(n)).map((n) => [n, false]));
}

type LegendPlan = { position: "none" | "bottom" | "right"; option: Opt | null; rightPx: number; bottomPx: number };

export function planLegend(mode: LegendMode, names: string[], fallback: "bottom" | "right", hidden?: ReadonlySet<string>): LegendPlan {
  const position = mode === "hidden" ? "none" : mode === "auto" ? (names.length > 1 ? fallback : "none") : mode;
  if (position === "none") return { position, option: null, rightPx: 0, bottomPx: 0 };
  const selected = legendSelected(names, hidden);
  if (position === "right") {
    const longest = maxLength(names, 4, 24);
    return {
      position,
      rightPx: Math.round(longest * 6.2 + 34),
      bottomPx: 0,
      option: { type: "scroll", show: true, orient: "vertical", right: 0, top: "middle", data: names, selected, formatter: (n: string) => (n.length > 24 ? `${n.slice(0, 23)}\u2026` : n) },
    };
  }
  return {
    position,
    rightPx: 0,
    bottomPx: 28,
    option: { type: "scroll", show: true, orient: "horizontal", bottom: 0, left: "center", data: names, selected, formatter: (n: string) => (n.length > 28 ? `${n.slice(0, 27)}\u2026` : n) },
  };
}

/** Approximate width in px of the widest tick label, used to place a rotated axis title next to it. */
function labelWidth(fmt: ValueFmt, values: number[]): number {
  let m = 0;
  for (const v of values) m = Math.max(m, Math.abs(v));
  const w = Math.max(fmt(m).length, fmt(-m).length);
  return Math.min(96, Math.max(24, 6.2 * w + 8));
}

function lowerLogBound(values: number[]): number | undefined {
  let min = Infinity;
  for (const v of values) if (v > 0 && v < min) min = v;
  return Number.isFinite(min) ? 10 ** Math.floor(Math.log10(min)) : undefined;
}

/**
 * Tick label formatter of a value axis. A set `axis.format` wins. Otherwise compact notation, except when the data spans a small range
 * (0.97 to 0.99): then every tick shows enough decimals to differ from its neighbours instead of repeating "0.98".
 */
function axisFormat(axis: AxisSpec | undefined, values: number[], includeZero: boolean): ValueFmt {
  if (axis?.format) return axis.format;
  if (axis?.log) return fmtAxis;
  let lo = includeZero ? 0 : Infinity;
  let hi = includeZero ? 0 : -Infinity;
  for (const v of values) {
    if (v < lo) lo = v;
    if (v > hi) hi = v;
  }
  const span = hi - lo;
  if (!Number.isFinite(span) || span <= 0 || span >= 20) return fmtAxis;
  const decimals = Math.min(6, Math.max(0, Math.ceil(-Math.log10(span / 10))));
  return (v) => {
    const rounded = Number(v.toFixed(decimals));
    return rounded === 0 ? "0" : rounded.toLocaleString("en-US", { maximumFractionDigits: decimals });
  };
}

/** Space a left or right value axis needs: tick labels plus the rotated title. The grid reserves it explicitly (no containLabel), so the title never lands outside the chart. */
export function valueAxisSpace(axis: AxisSpec | undefined, values: number[]): number {
  if (axis?.hide) return 4;
  return labelWidth(axisFormat(axis, values, true), values) + (axis?.title ? 22 : 0) + 6;
}

/** Bottom space for category or value tick labels plus an optional title. */
export function bottomAxisSpace(title: string | undefined): number {
  return 24 + (title ? 20 : 0);
}

/** A value axis. `nameGap` is the distance from the axis line to the title. */
export function valueAxis(axis: AxisSpec | undefined, o: { position?: "left" | "right" | "bottom"; values?: number[]; forceMin?: number; forceMax?: number; scale?: boolean; split?: boolean }): Opt {
  const vals = o.values ?? [];
  const fmt = axisFormat(axis, vals, o.scale !== true);
  const log = axis?.log === true;
  const horizontal = o.position === "bottom";
  const hasTitle = !!axis?.title;
  return {
    type: log ? "log" : "value",
    show: !axis?.hide,
    position: o.position === "bottom" ? "bottom" : o.position,
    min: axis?.min ?? o.forceMin ?? (log ? lowerLogBound(vals) : undefined),
    max: axis?.max ?? o.forceMax,
    scale: o.scale,
    minInterval: axis?.integer ? 1 : undefined,
    name: hasTitle ? axis!.title : undefined,
    nameLocation: "middle",
    nameGap: horizontal ? 28 : labelWidth(fmt, vals) + 10,
    nameRotate: horizontal ? 0 : 90,
    axisLabel: { formatter: (v: number) => fmt(v), hideOverlap: true, show: !axis?.hideLabels },
    splitLine: { show: o.split !== false },
    splitNumber: horizontal ? 4 : 5,
  };
}

export { exactNumber };
