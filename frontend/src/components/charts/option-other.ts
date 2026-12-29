// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { truncateLabel } from "./format";
import { bottomAxisSpace, fmtAxis, maxLength, planLegend, tipHtml, TOOLTIP_BASE, valueAxis, valueAxisSpace, exactNumber, type BuildContext, type Opt, type TipRow } from "./option-common";
import { paletteColor, readableOn, scaleColor, scaleColors } from "./palettes";
import { parallelRows } from "./rows";
import type { BoxSpec, FunnelSpec, HeatmapSpec, ParallelSpec, PieSpec, SankeySpec, ScatterSpec, TreemapSpec } from "./spec";
import { withAlpha } from "./theme";

function tooltipBase(ctx: BuildContext): Opt {
  return { ...TOOLTIP_BASE, show: true, backgroundColor: ctx.tokens.popover, borderColor: ctx.tokens.edge, textStyle: { color: ctx.tokens.text, fontSize: 12 } };
}

/* ---------------- scatter ---------------- */

const LARGE_SCATTER = 2000;

export function buildScatter(spec: ScatterSpec, ctx: BuildContext): Opt {
  const t = ctx.tokens;
  const names = spec.groups.map((g) => g.name);
  const legend = planLegend(spec.groups.length < 2 ? "hidden" : spec.legend, names, "bottom", ctx.hidden);
  const sizes: number[] = [];
  let sMin = Infinity;
  let sMax = -Infinity;
  for (const g of spec.groups) {
    for (const p of g.points) {
      if (typeof p.size !== "number" || !Number.isFinite(p.size)) continue;
      sizes.push(p.size);
      if (p.size < sMin) sMin = p.size;
      if (p.size > sMax) sMax = p.size;
    }
  }
  const [pxMin, pxMax] = spec.sizeRange ?? [6, 24];
  const sized = sizes.length > 0;
  const yVals = spec.groups.flatMap((g) => g.points.map((p) => p.y));
  const xFmt = spec.tipFormatX ?? spec.x?.format ?? exactNumber;
  const yFmt = spec.tipFormatY ?? spec.y?.format ?? exactNumber;
  const x = spec.x;

  return {
    animation: false,
    grid: { left: valueAxisSpace(spec.y, yVals), right: 18 + legend.rightPx, top: 14, bottom: bottomAxisSpace(x?.title) + legend.bottomPx, containLabel: false },
    legend: legend.option ?? { show: false },
    tooltip: {
      ...tooltipBase(ctx),
      trigger: "item",
      formatter: (p: { data: { value: number[]; extras?: { label: string; value: string }[] }; seriesName: string; color: string }) =>
        tipHtml(t, spec.groups.length > 1 ? p.seriesName : undefined, [
          { name: x?.title ?? "X", value: xFmt(p.data.value[0]) },
          { name: spec.y?.title ?? "Y", value: yFmt(p.data.value[1]) },
        ], p.data.extras),
    },
    xAxis: {
      type: x?.temporal ? "time" : "value",
      scale: true,
      show: !x?.hide,
      name: x?.title,
      nameLocation: "middle",
      nameGap: 28,
      axisLabel: { hideOverlap: true, formatter: x?.temporal || !x?.format ? undefined : (v: number) => x.format!(v) },
      splitLine: { show: true },
    },
    yAxis: valueAxis(spec.y, { position: "left", values: yVals, scale: true }),
    series: spec.groups.map((g) => ({
      type: "scatter",
      name: g.name,
      color: g.color,
      // ECharts' large mode (many points) cannot size points one by one and draws nothing when given a function, so it gets the middle size.
      symbolSize: sized ? (g.points.length > LARGE_SCATTER ? (pxMin + pxMax) / 2 : (v: number[]) => (typeof v[2] === "number" && sMax > sMin ? pxMin + ((v[2] - sMin) / (sMax - sMin)) * (pxMax - pxMin) : (pxMin + pxMax) / 2)) : 8,
      itemStyle: { opacity: 0.8 },
      emphasis: { scale: 1.25, itemStyle: { opacity: 1 } },
      large: g.points.length > LARGE_SCATTER,
      data: g.points.map((p) => ({ value: [p.x, p.y, p.size ?? null], id: p.id, extras: p.extras })),
    })),
  };
}

/* ---------------- pie ---------------- */

export function buildPie(spec: PieSpec, ctx: BuildContext): Opt {
  const t = ctx.tokens;
  const names = spec.slices.map((s) => s.name);
  const legend = planLegend(spec.legend, names, "right", ctx.hidden);
  const fmt = spec.format ?? exactNumber;
  const center = legend.position === "right" ? "38%" : "50%";
  return {
    animation: true,
    legend: legend.option ? { ...legend.option, type: "scroll" } : { show: false },
    tooltip: {
      ...tooltipBase(ctx),
      trigger: "item",
      formatter: (p: { name: string; value: number; percent: number; color: string }) =>
        tipHtml(t, p.name, [{ color: p.color, name: spec.valueTitle ?? "Value", value: fmt(p.value) }, { name: "Share", value: `${p.percent.toFixed(1)}%` }]),
    },
    series: [
      {
        type: "pie",
        radius: spec.donut ? ["42%", "68%"] : "68%",
        center: [center, legend.position === "bottom" ? "44%" : "50%"],
        minAngle: 1,
        data: spec.slices.map((s) => ({ name: s.name, value: s.value, itemStyle: s.color ? { color: s.color } : undefined })),
        label: {
          color: t.muted,
          fontSize: 11,
          formatter: (p: { name: string; value: number; percent: number }) => (spec.labels ? `${truncateLabel(p.name, 18)}: ${fmt(p.value)}` : p.percent >= 3 ? `${Math.round(p.percent)}%` : ""),
        },
        labelLine: { length: 8, length2: 6 },
        itemStyle: { borderColor: t.panel, borderWidth: 2, borderRadius: spec.donut ? 6 : 3 },
        emphasis: { scaleSize: 6 },
      },
    ],
  };
}

/* ---------------- heatmap ---------------- */

export function buildHeatmap(spec: HeatmapSpec, ctx: BuildContext): Opt {
  const t = ctx.tokens;
  const fmt = spec.format ?? fmtAxis;
  const max = spec.max > spec.min ? spec.max : spec.min + 1;
  const min = spec.max > spec.min ? spec.min : spec.max - 1;
  // Labels take black or white depending on the cell color they sit on.
  const data = spec.cells
    .filter((c): c is typeof c & { value: number } => c.value !== null)
    .map((c) => ({ value: [c.x, c.y, c.value], extras: c.extras, label: spec.labels ? { color: readableOn(scaleColor(spec.scale, (c.value - min) / (max - min), t.dark)) } : undefined }));
  const yTitle = spec.y?.title;
  const xTitle = spec.x?.title;
  const yWidth = Math.min(140, maxLength(spec.ys, 3, Infinity) * 6.2 + 10);
  const baseOption = {
    animation: false,
    grid: { left: yWidth + (yTitle ? 22 : 0) + 6, right: 12, top: 8, bottom: bottomAxisSpace(xTitle) + (spec.legend ? 34 : 0), containLabel: false },
    tooltip: {
      ...tooltipBase(ctx),
      trigger: "item",
      formatter: (p: { value: [number, number, number]; data: { extras?: { label: string; value: string }[] } }) =>
        tipHtml(t, `${spec.xs[p.value[0]]} / ${spec.ys[p.value[1]]}`, [
          { name: xTitle ?? "X", value: spec.xs[p.value[0]] },
          { name: yTitle ?? "Y", value: spec.ys[p.value[1]] },
          { name: spec.valueTitle ?? "Value", value: spec.format ? spec.format(p.value[2]) : exactNumber(p.value[2]) },
        ], p.data.extras),
    },
    xAxis: { type: "category", data: spec.xs, name: xTitle, nameLocation: "middle", nameGap: 28, splitArea: { show: false }, axisLabel: { hideOverlap: true, formatter: (v: string) => truncateLabel(v, 14) }, axisLine: { show: false } },
    yAxis: {
      type: "category",
      data: spec.ys,
      inverse: true,
      name: yTitle,
      nameLocation: "middle",
      nameGap: yWidth + 2,
      axisLabel: { formatter: (v: string) => truncateLabel(v, 20) },
      axisLine: { show: false },
      splitLine: { show: false },
    },
    visualMap: {
      type: "continuous",
      show: spec.legend,
      min,
      max,
      dimension: 2,
      calculable: false,
      orient: "horizontal",
      right: 0,
      bottom: 0,
      itemWidth: 10,
      itemHeight: 120,
      text: [fmt(max), fmt(min)],
      inRange: { color: scaleColors(spec.scale, 9, t.dark) },
      textStyle: { color: t.muted },
    },
    series: [
      {
        type: "heatmap",
        data,
        label: {
          show: spec.labels === true,
          fontSize: 11,
          formatter: (p: { value: [number, number, number] }) => fmt(p.value[2]),
          color: t.text,
        },
        itemStyle: { borderColor: t.panel, borderWidth: 1.5, borderRadius: 3 },
        emphasis: { itemStyle: { borderColor: t.text } },
        ...(spec.labels ? { labelLayout: { hideOverlap: true } } : {}),
      },
    ],
  };
  // In a narrow tile the cells are narrower than their labels, which would be cut off: the tooltip and the table carry the numbers there.
  return spec.labels ? { baseOption, media: [{ query: { maxWidth: 280 }, option: { series: [{ label: { show: false } }] } }] } : baseOption;
}

/* ---------------- funnel ---------------- */

export function buildFunnel(spec: FunnelSpec, ctx: BuildContext): Opt {
  const t = ctx.tokens;
  const fmt = spec.format ?? exactNumber;
  const first = spec.stages[0]?.value ?? 0;
  const legend = planLegend(spec.legend, spec.stages.map((s) => s.name), "bottom", ctx.hidden);
  return {
    animation: true,
    legend: legend.option ?? { show: false },
    tooltip: {
      ...tooltipBase(ctx),
      trigger: "item",
      formatter: (p: { name: string; value: number; dataIndex: number; color: string }) => {
        const prev = spec.stages[p.dataIndex - 1]?.value ?? 0;
        const rows: TipRow[] = [{ color: p.color, name: spec.valueTitle ?? "Value", value: fmt(p.value) }];
        if (first > 0) rows.push({ name: "Of first stage", value: `${((p.value / first) * 100).toFixed(1)}%` });
        if (p.dataIndex > 0 && prev > 0) rows.push({ name: "Of previous stage", value: `${((p.value / prev) * 100).toFixed(1)}%` });
        return tipHtml(t, p.name, rows);
      },
    },
    series: [
      {
        type: "funnel",
        sort: "none",
        left: "5%",
        right: "32%",
        top: 8,
        bottom: 8 + legend.bottomPx,
        gap: 3,
        minSize: "6%",
        // Names and values sit beside each stage: a label inside a narrow stage would spill onto the background and vanish.
        label: {
          show: true,
          position: "right",
          color: t.text,
          fontSize: 12,
          lineHeight: 16,
          formatter: (p: { name: string; value: number }) =>
            `${truncateLabel(p.name, 18)}\n${fmt(p.value)}${spec.labels && first > 0 ? `  ${((p.value / first) * 100).toFixed(1)}%` : ""}`,
        },
        labelLine: { show: true, length: 16, lineStyle: { color: t.edge, width: 1 } },
        itemStyle: { borderColor: t.panel, borderWidth: 1.5, borderRadius: 3 },
        emphasis: { itemStyle: { shadowBlur: 14, shadowColor: withAlpha(t.accent, 0.5) } },
        data: spec.stages.map((s, i) => ({ name: s.name, value: s.value, itemStyle: { color: s.color ?? paletteColor(ctx.palette, i) } })),
      },
    ],
  };
}

/* ---------------- box plot ---------------- */

export function buildBox(spec: BoxSpec, ctx: BuildContext): Opt {
  const t = ctx.tokens;
  const vals = spec.boxes.flat();
  const fmt = spec.y?.format ?? exactNumber;
  const color = spec.color ?? ctx.palette[0];
  return {
    animation: false,
    grid: { left: valueAxisSpace(spec.y, vals), right: 14, top: 14, bottom: bottomAxisSpace(spec.x?.title), containLabel: false },
    tooltip: {
      ...tooltipBase(ctx),
      trigger: "item",
      formatter: (p: { seriesType: string; dataIndex: number; value: number[]; name: string }) => {
        if (p.seriesType !== "boxplot") return tipHtml(t, spec.categories[p.value[0]], [{ name: "Outlier", value: fmt(p.value[1]) }]);
        const b = spec.boxes[p.dataIndex];
        return tipHtml(t, p.name, [
          { name: "Max", value: fmt(b[4]) },
          { name: "Q3", value: fmt(b[3]) },
          { name: "Median", value: fmt(b[2]) },
          { name: "Q1", value: fmt(b[1]) },
          { name: "Min", value: fmt(b[0]) },
        ]);
      },
    },
    xAxis: { type: "category", data: spec.categories, name: spec.x?.title, nameLocation: "middle", nameGap: 28, boundaryGap: true, axisLabel: { hideOverlap: true, formatter: (v: string) => truncateLabel(v, 16) } },
    yAxis: valueAxis(spec.y, { position: "left", values: vals, scale: true }),
    series: [
      { type: "boxplot", name: spec.name ?? "Distribution", data: spec.boxes, itemStyle: { color: withAlpha(color, 0.22), borderColor: color, borderWidth: 1.75 }, emphasis: { itemStyle: { color: withAlpha(color, 0.4), borderColor: color, shadowBlur: t.dark ? 12 : 0, shadowColor: withAlpha(color, 0.5) } }, boxWidth: [10, 48] },
      ...(spec.outliers && spec.outliers.length > 0 ? [{ type: "scatter", name: "Outliers", data: spec.outliers, symbolSize: 5, itemStyle: { color } }] : []),
    ],
  };
}

/* ---------------- treemap ---------------- */

export function buildTreemap(spec: TreemapSpec, ctx: BuildContext): Opt {
  const t = ctx.tokens;
  const fmt = spec.format ?? exactNumber;
  const nested = spec.nodes.some((n) => (n.children?.length ?? 0) > 0);
  return {
    animation: false,
    tooltip: {
      ...tooltipBase(ctx),
      trigger: "item",
      formatter: (p: { name: string; value: number; treePathInfo: { name: string }[] }) =>
        tipHtml(t, p.treePathInfo.map((n) => n.name).filter(Boolean).join(" / "), [{ name: spec.valueTitle ?? "Value", value: fmt(p.value) }]),
    },
    series: [
      {
        type: "treemap",
        // Every top level block takes a palette color and says so itself, so the label color follows the block. Blocks inside a group are
        // translucent steps of the group color, which keeps them related on black and on white.
        data: spec.nodes.map((n, i) => {
          const color = n.color ?? paletteColor(ctx.palette, i);
          return { ...n, itemStyle: { color }, label: nested ? undefined : { color: readableOn(color) } };
        }),
        roam: false,
        nodeClick: false,
        breadcrumb: { show: false },
        left: 4,
        right: 4,
        top: 4,
        bottom: 4,
        label: { show: true, fontSize: 12, color: t.text, formatter: (p: { name: string; value: number }) => `${truncateLabel(p.name, 22)}\n${fmt(p.value)}` },
        upperLabel: { show: nested, height: 22, color: t.text, fontWeight: 600 },
        itemStyle: { borderColor: t.panel, borderWidth: 0, gapWidth: 3, borderRadius: 5 },
        // levels[0] is the invisible root. In ECharts the color mapping of a level shapes the children of its nodes, so the groups carry
        // the alpha steps that tint the blocks inside them.
        levels: nested
          ? [
              { itemStyle: { borderWidth: 0, gapWidth: 3 }, upperLabel: { show: false } },
              { colorAlpha: t.dark ? [0.5, 0.85] : [0.3, 0.6], itemStyle: { borderColor: t.panel, borderWidth: 3, gapWidth: 3, borderRadius: 6 } },
              { itemStyle: { gapWidth: 2, borderWidth: 0, borderRadius: 4 } },
            ]
          : [{ itemStyle: { gapWidth: 3, borderWidth: 0 } }],
      },
    ],
  };
}

/* ---------------- sankey ---------------- */

/** ECharts throws on a cyclic or self-referencing flow, which would blank the whole panel: keep every link that does not close a loop. */
function acyclicLinks(links: SankeySpec["links"]): SankeySpec["links"] {
  const out = new Map<string, number[]>();
  links.forEach((l, i) => {
    if (l.source === l.target) return;
    const list = out.get(l.source);
    if (list) list.push(i);
    else out.set(l.source, [i]);
  });
  const dropped = new Set<number>();
  const state = new Map<string, 1 | 2>(); // 1 = on the DFS path, 2 = finished
  for (const root of out.keys()) {
    if (state.has(root)) continue;
    const stack: { node: string; next: number }[] = [{ node: root, next: 0 }];
    state.set(root, 1);
    while (stack.length > 0) {
      const top = stack[stack.length - 1];
      const edges = out.get(top.node) ?? [];
      if (top.next >= edges.length) {
        state.set(top.node, 2);
        stack.pop();
        continue;
      }
      const i = edges[top.next++];
      const to = links[i].target;
      const s = state.get(to);
      if (s === 1) dropped.add(i);
      else if (s === undefined) {
        state.set(to, 1);
        stack.push({ node: to, next: 0 });
      }
    }
  }
  return links.filter((l, i) => l.source !== l.target && !dropped.has(i));
}

export function buildSankey(spec: SankeySpec, ctx: BuildContext): Opt {
  const t = ctx.tokens;
  const fmt = spec.format ?? exactNumber;
  return {
    animation: false,
    tooltip: {
      ...tooltipBase(ctx),
      trigger: "item",
      formatter: (p: { dataType: string; name: string; value: number; data: { source?: string; target?: string } }) =>
        p.dataType === "edge"
          ? tipHtml(t, `${p.data.source} to ${p.data.target}`, [{ name: spec.valueTitle ?? "Value", value: fmt(p.value) }])
          : tipHtml(t, p.name, [{ name: spec.valueTitle ?? "Value", value: fmt(p.value) }]),
    },
    series: [
      {
        type: "sankey",
        data: spec.nodes,
        links: acyclicLinks(spec.links),
        left: 8,
        right: 90,
        top: 8,
        bottom: 8,
        nodeGap: 12,
        nodeWidth: 12,
        emphasis: { focus: "adjacency" },
        itemStyle: { borderWidth: 0, borderRadius: 3 },
        lineStyle: { color: "source", curveness: 0.5, opacity: t.dark ? 0.4 : 0.32 },
        label: { color: t.text, fontSize: 11, formatter: (p: { name: string }) => truncateLabel(p.name, 20) },
      },
    ],
  };
}

/* ---------------- parallel coordinates ---------------- */

export function buildParallel(spec: ParallelSpec, ctx: BuildContext): Opt {
  const t = ctx.tokens;
  const rows = parallelRows(spec);
  const colorAxis = spec.colorAxis !== null && spec.colorAxis !== undefined && spec.axes[spec.colorAxis]?.kind === "value" ? spec.colorAxis : null;
  let lo = Infinity;
  let hi = -Infinity;
  if (colorAxis !== null) {
    for (const r of rows) {
      const v = Number(r.values[colorAxis]);
      if (Number.isFinite(v)) {
        lo = Math.min(lo, v);
        hi = Math.max(hi, v);
      }
    }
    if (!Number.isFinite(lo)) {
      lo = 0;
      hi = 1;
    }
    if (hi === lo) hi = lo + 1;
  }
  const withMap = colorAxis !== null;
  return {
    animation: false,
    tooltip: {
      ...tooltipBase(ctx),
      trigger: "item",
      formatter: (p: { dataIndex: number }) => {
        const r = rows[p.dataIndex];
        if (!r) return "";
        return tipHtml(t, r.name, spec.axes.map((a, i) => ({ name: a.name, value: typeof r.values[i] === "number" ? exactNumber(r.values[i] as number) : String(r.values[i]) })));
      },
    },
    parallel: { left: 56, right: 56, top: 48, bottom: withMap ? 64 : 28, parallelAxisDefault: { nameLocation: "end", nameGap: 16, nameTruncate: { maxWidth: 110, ellipsis: "\u2026" }, realtime: true } },
    parallelAxis: spec.axes.map((a, i) => ({
      dim: i,
      name: a.name,
      type: a.kind === "category" ? "category" : a.log ? "log" : "value",
      data: a.kind === "category" ? a.categories : undefined,
      min: a.kind === "value" ? a.min : undefined,
      max: a.kind === "value" ? a.max : undefined,
      axisLabel: { formatter: a.kind === "value" ? (v: number) => fmtAxis(v) : undefined },
    })),
    ...(withMap
      ? {
          visualMap: {
            type: "continuous",
            dimension: colorAxis,
            seriesIndex: 0,
            min: lo,
            max: hi,
            orient: "horizontal",
            left: "center",
            bottom: 4,
            itemWidth: 12,
            itemHeight: 160,
            calculable: true,
            text: [fmtAxis(hi), fmtAxis(lo)],
            inRange: { color: scaleColors(spec.colorScale ?? "viridis", 9, t.dark) },
            textStyle: { color: t.muted },
          },
        }
      : {}),
    series: [
      {
        type: "parallel",
        smooth: false,
        inactiveOpacity: 0.03,
        activeOpacity: 1,
        lineStyle: { width: 1.6, opacity: 0.85 },
        emphasis: { lineStyle: { width: 3, opacity: 1 } },
        data: rows.map((r) => ({
          value: r.values,
          name: r.name,
          lineStyle: { ...(withMap || !r.color ? {} : { color: r.color }), ...(spec.mutedIds?.has(r.id) ? { opacity: 0.06 } : {}) },
        })),
      },
    ],
  };
}
