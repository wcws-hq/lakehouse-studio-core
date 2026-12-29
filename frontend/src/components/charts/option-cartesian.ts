// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { truncateLabel } from "./format";
import { bottomAxisSpace, fmtAxis, maxLength, planLegend, tipHtml, TOOLTIP_BASE, valueAxis, valueAxisSpace, exactNumber, type BuildContext, type Opt, type TipRow } from "./option-common";
import { paletteColor, readableOn } from "./palettes";
import type { CartesianSeries, CartesianSpec } from "./spec";
import { withAlpha } from "./theme";

const SYMBOL_AUTO_LIMIT = 30;

function pointCount(s: CartesianSeries): number {
  return s.points?.length ?? s.values?.length ?? 0;
}

/** Area fill: the series color fading toward the axis. Colors that cannot take an alpha (named colors) fall back to flat opacity. */
function areaFill(color: string, stacked: boolean): Opt {
  const top = withAlpha(color, stacked ? 0.55 : 0.4);
  if (top === color) return { opacity: 0.25 };
  return { color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: top }, { offset: 1, color: withAlpha(color, stacked ? 0.1 : 0) }] } };
}

function isStackable(s: CartesianSeries): boolean {
  return (s.kind === "bar" || s.kind === "area") && !s.unstacked;
}

/** Percent stacking: values become each series' share of the visible stack per category. Returns raw values alongside. */
function percentData(spec: CartesianSpec, hidden?: ReadonlySet<string>): { value: number | null; raw: number | null }[][] {
  const n = spec.categories?.length ?? 0;
  return spec.series.map((s) => {
    const out: { value: number | null; raw: number | null }[] = [];
    for (let i = 0; i < n; i++) {
      const raw = s.values?.[i] ?? null;
      let total = 0;
      spec.series.forEach((o, oi) => {
        if (!isStackable(o) || hidden?.has(o.name) === true) return;
        total += Math.abs(spec.series[oi].values?.[i] ?? 0);
      });
      out.push({ raw, value: raw === null ? null : total > 0 ? (Math.abs(raw) / total) * 100 : 0 });
    }
    return out;
  });
}

export function buildCartesian(spec: CartesianSpec, ctx: BuildContext): Opt {
  const { tokens: t } = ctx;
  const valueKind = spec.xKind ?? (spec.series.some((s) => s.points) ? "value" : "category");
  const categoryX = valueKind === "category";
  const horizontal = spec.horizontal === true && categoryX && spec.series.every((s) => s.kind === "bar");
  const percent = spec.stack === "percent" && categoryX;
  const stacked = spec.stack !== "none" && categoryX;
  const names = spec.series.filter((s) => !s.quiet).map((s) => s.name);
  const legend = planLegend(spec.legend, names, "bottom", ctx.hidden);
  const hasRight = spec.series.some((s) => s.axis === "right");
  const cats = spec.categories ?? [];
  const pct = percent ? percentData(spec, ctx.hidden) : null;

  // ---- series ----
  const series = spec.series.map((s, si) => {
    const count = pointCount(s);
    const showSymbol = s.symbols === "always" || (s.symbols !== "never" && count <= SYMBOL_AUTO_LIMIT);
    const stackName = stacked && isStackable(s) ? "stack" : undefined;
    const hue = s.color ?? paletteColor(ctx.palette, si);
    const glow = t.dark && count <= 400 ? withAlpha(hue, 0.55) : undefined;
    const base: Opt = {
      name: s.name,
      yAxisIndex: s.axis === "right" ? 1 : 0,
      emphasis: { focus: "none" },
      animation: count < 400,
    };
    if (s.color) base.color = s.color;
    if (categoryX) {
      base.data = pct ? pct[si].map((d) => (d.value === null ? null : { value: d.value, raw: d.raw })) : (s.values ?? []).map((v) => (spec.y?.log && v !== null && v <= 0 ? null : v));
    } else {
      base.data = s.points ?? [];
    }
    const labelFmt = s.format ?? fmtAxis;
    const labelOn = spec.labels === true;
    if (s.kind === "bar") {
      Object.assign(base, {
        type: "bar",
        stack: stackName,
        // Histogram bins (a small gap) fill their slot; other bars stay slim.
        barMaxWidth: spec.categoryGap && parseFloat(spec.categoryGap) <= 10 ? undefined : 48,
        barCategoryGap: spec.categoryGap ?? "20%",
        itemStyle: { borderRadius: stackName ? 0 : horizontal ? [0, 4, 4, 0] : [4, 4, 0, 0], opacity: s.opacity },
        emphasis: { focus: "none", itemStyle: glow ? { shadowBlur: 14, shadowColor: glow } : {} },
        label: {
          show: labelOn,
          position: stackName ? "inside" : horizontal ? "right" : "top",
          color: stackName ? readableOn(hue) : t.muted,
          fontSize: 11,
          formatter: (p: { value: unknown }) => labelText(p.value, percent, labelFmt),
        },
      });
    } else {
      Object.assign(base, {
        type: "line",
        smooth: s.step ? false : (spec.smooth ?? false),
        step: s.step,
        stack: s.kind === "area" ? stackName : undefined,
        showSymbol,
        symbolSize: 5,
        connectNulls: spec.connectNulls ?? false,
        lineStyle: { width: s.width ?? 2.25, type: s.dashed ? "dashed" : "solid", opacity: s.opacity, ...(glow ? { shadowBlur: 10, shadowColor: glow } : {}) },
        areaStyle: s.kind === "area" ? areaFill(hue, stackName !== undefined) : undefined,
        sampling: count > 2000 ? "lttb" : undefined,
        label: { show: labelOn, position: "top", color: t.muted, fontSize: 11, formatter: (p: { value: unknown }) => labelText(p.value, percent, labelFmt) },
      });
    }
    return base;
  });

  // ---- axes ----
  const leftVals: number[] = [];
  const rightVals: number[] = [];
  spec.series.forEach((s) => {
    const into = s.axis === "right" ? rightVals : leftVals;
    if (s.values) for (const v of s.values) if (v !== null) into.push(v);
    if (s.points) for (const p of s.points) if (p[1] !== null) into.push(p[1]);
  });
  const xTitle = spec.x?.title;
  const maxCat = maxLength(cats, 0, 18);

  const categoryAxis: Opt = {
    type: "category",
    data: cats,
    show: !spec.x?.hide,
    boundaryGap: spec.series.some((s) => s.kind === "bar"),
    inverse: horizontal,
    name: xTitle,
    nameLocation: "middle",
    nameGap: horizontal ? Math.min(130, maxCat * 6.2 + 8) + 10 : 28,
    nameRotate: horizontal ? 90 : 0,
    axisLabel: {
      hideOverlap: true,
      interval: "auto",
      show: !spec.x?.hideLabels,
      formatter: (v: string) => truncateLabel(String(v), horizontal ? 18 : 16),
    },
    axisTick: { show: false },
  };
  const numericX: Opt = {
    type: valueKind === "time" ? "time" : "value",
    show: !spec.x?.hide,
    scale: true,
    name: xTitle,
    nameLocation: "middle",
    nameGap: 28,
    axisLabel: { hideOverlap: true, show: !spec.x?.hideLabels, formatter: spec.x?.format ? (v: number) => spec.x!.format!(v) : undefined },
    splitLine: { show: false },
  };

  const yLeft = valueAxis(percent ? { ...spec.y, format: (v) => `${v}%`, title: spec.y?.title ?? "Share" } : spec.y, {
    position: horizontal ? "bottom" : "left",
    values: percent ? [0, 100.5] : leftVals,
    forceMin: percent ? (spec.y?.min ?? 0) : undefined,
    forceMax: percent ? (spec.y?.max ?? 100) : undefined,
  });
  const yRight = hasRight ? valueAxis(spec.yRight, { position: "right", values: rightVals, split: false }) : null;

  const zoom = spec.zoom;
  const catSpace = Math.min(130, maxCat * 6.2 + 8) + (xTitle ? 22 : 0) + 6;
  const leftSpace = horizontal ? catSpace : valueAxisSpace(percent ? { ...spec.y, format: (v) => `${v}%`, title: spec.y?.title ?? "Share" } : spec.y, percent ? [0, 100.5] : leftVals);
  const rightSpace = hasRight ? valueAxisSpace(spec.yRight, rightVals) : 14;
  const bottomSpace = horizontal ? bottomAxisSpace(spec.y?.title) : bottomAxisSpace(xTitle);
  const grid = {
    left: leftSpace,
    right: Math.max(14, rightSpace) + legend.rightPx + (spec.labels && horizontal ? 36 : 0),
    top: spec.labels ? 24 : 14,
    bottom: bottomSpace + legend.bottomPx + (zoom ? 34 : 0),
    containLabel: false,
  };

  // ---- tooltip ----
  const extras = spec.extras;
  const tooltip: Opt = {
    ...TOOLTIP_BASE,
    trigger: "axis",
    axisPointer: { type: spec.series.some((s) => s.kind === "bar") && categoryX ? "shadow" : "line", animation: false },
    show: true,
    backgroundColor: t.popover,
    borderColor: t.edge,
    textStyle: { color: t.text, fontSize: 12 },
    formatter: (raw: unknown) => {
      const params = (Array.isArray(raw) ? raw : [raw]) as { seriesName: string; seriesIndex: number; dataIndex: number; value: unknown; color: string; axisValue: string | number; data: unknown }[];
      const rows: TipRow[] = [];
      const order: number[] = [];
      for (const p of params) {
        const s = spec.series[p.seriesIndex];
        if (!s || s.quiet) continue;
        const d = p.data as { value?: number; raw?: number | null } | unknown[] | number | null;
        const fmt = s.format ?? exactNumber;
        if (percent && d && typeof d === "object" && !Array.isArray(d)) {
          if (d.raw === null || d.raw === undefined) continue;
          rows.push({ color: p.color, name: p.seriesName, value: `${s.format ? s.format(d.raw) : exactNumber(d.raw)} (${Math.round(d.value ?? 0)}%)` });
          order.push(d.raw);
          continue;
        }
        const v = Array.isArray(p.value) ? p.value[p.value.length - 1] : p.value;
        if (typeof v !== "number") continue;
        rows.push({ color: p.color, name: p.seriesName, value: fmt(v) });
        order.push(v);
      }
      if (spec.tipSort) {
        const sign = spec.tipSort === "desc" ? -1 : 1;
        const sorted = rows.map((row, i) => ({ row, n: order[i] })).sort((a, b) => sign * (a.n - b.n));
        rows.splice(0, rows.length, ...sorted.map((e) => e.row));
      }
      const first = params[0];
      let title = categoryX ? cats[first?.dataIndex ?? 0] : undefined;
      if (!categoryX && first) {
        const x = Array.isArray(first.value) ? Number(first.value[0]) : Number(first.axisValue);
        title = spec.tipTitle ? spec.tipTitle(x) : valueKind === "time" ? new Date(x).toISOString().replace("T", " ").slice(0, 19) : (spec.x?.format ?? exactNumber)(x);
      }
      return tipHtml(t, title, rows, categoryX ? extras?.[first?.dataIndex ?? 0] : undefined);
    },
  };

  const option: Opt = {
    grid,
    legend: legend.option ?? { show: false },
    tooltip,
    xAxis: horizontal ? yLeft : categoryX ? categoryAxis : numericX,
    yAxis: horizontal ? categoryAxis : yRight ? [yLeft, yRight] : yLeft,
    series,
  };
  if (zoom) {
    option.dataZoom = [
      { type: "inside", xAxisIndex: 0, filterMode: "none" },
      { type: "slider", xAxisIndex: 0, height: 18, bottom: legend.position === "bottom" ? 32 : 6, filterMode: "none", brushSelect: false },
    ];
  }
  return option;
}

function labelText(v: unknown, percent: boolean, fmt: (n: number) => string): string {
  const n = Array.isArray(v) ? v[v.length - 1] : v && typeof v === "object" ? (v as { value?: number }).value : v;
  if (typeof n !== "number") return "";
  return percent ? `${Math.round(n)}%` : fmt(n);
}
