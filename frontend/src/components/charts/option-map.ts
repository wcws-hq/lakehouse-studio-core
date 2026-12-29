// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { exactNumber, tipHtml, TOOLTIP_BASE, type BuildContext, type Opt } from "./option-common";
import { placeRows } from "./geo/regions";
import { scaleColors } from "./palettes";
import type { MapSpec } from "./spec";
import { withAlpha } from "./theme";

const MARKER_PX: [number, number] = [6, 26];
/** Number of points up to which markers keep their full size; beyond it they shrink so a dense map stays readable. */
const FULL_SIZE_POINTS = 100;

function tooltip(ctx: BuildContext): Opt {
  return { ...TOOLTIP_BASE, show: true, trigger: "item", backgroundColor: ctx.tokens.popover, borderColor: ctx.tokens.edge, textStyle: { color: ctx.tokens.text, fontSize: 12 } };
}

function finite(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

/** Land and outline colors that read on the light, dark and OLED surfaces alike. */
function landStyle(ctx: BuildContext): Opt {
  return { areaColor: withAlpha(ctx.tokens.faint, 0.28), borderColor: ctx.tokens.border, borderWidth: 0.6 };
}

/**
 * Placement of the geometry in its tile without stretching it. Giving left, right, top and bottom together would stretch the map to fill a tall
 * or wide tile, so one dimension is given and ECharts derives the other from the aspect: the width in a tile narrower than the map (the
 * default), the height in a tile that is at least as wide as the map (`wide`, applied by a media query on the tile's own aspect ratio).
 * `legend` leaves room below for the color bar.
 */
function placement(legend: boolean): { base: Opt; wide: Opt } {
  return { base: { left: "center", top: "middle", width: "96%" }, wide: { width: null, height: legend ? "80%" : "92%", top: "4%" } };
}

function choropleth(spec: MapSpec, ctx: BuildContext): Opt {
  const t = ctx.tokens;
  const place = placement(spec.legend);
  const fmt = spec.format ?? exactNumber;
  const placed = placeRows(spec, ctx.geo ?? null).regions.filter((r): r is { name: string; value: number } => finite(r.value));
  let lo = Infinity;
  let hi = -Infinity;
  for (const r of placed) {
    if (r.value < lo) lo = r.value;
    if (r.value > hi) hi = r.value;
  }
  if (placed.length === 0) {
    lo = 0;
    hi = 1;
  } else if (lo === hi) {
    lo = Math.min(0, lo);
    hi = Math.max(0, hi) || 1;
  }
  const baseOption = {
    animation: false,
    tooltip: {
      ...tooltip(ctx),
      formatter: (p: { name: string; value?: number }) => tipHtml(t, p.name, [{ name: spec.valueTitle ?? "Value", value: finite(p.value) ? fmt(p.value) : "No data" }]),
    },
    visualMap: {
      type: "continuous",
      show: spec.legend,
      min: lo,
      max: hi,
      orient: "horizontal",
      left: "center",
      bottom: 4,
      itemWidth: 12,
      itemHeight: 130,
      text: [fmt(hi), fmt(lo)],
      calculable: false,
      inRange: { color: scaleColors(spec.scale, 9, t.dark) },
      textStyle: { color: t.muted, fontSize: 11 },
    },
    series: [
      {
        type: "map",
        map: ctx.geo?.mapName,
        roam: false,
        selectedMode: false,
        ...place.base,
        itemStyle: landStyle(ctx),
        emphasis: { label: { show: false }, itemStyle: { borderColor: t.text, borderWidth: 1.4 } },
        label: { show: false },
        data: placed.map((r) => ({ name: r.name, value: r.value })),
      },
    ],
  };
  // The legend bar of a narrow tile is shorter so that it and its end labels fit.
  return { baseOption, media: [{ query: { minAspectRatio: ctx.geo?.aspect ?? 2 }, option: { series: [place.wide] } }, { query: { maxWidth: 300 }, option: { visualMap: { itemHeight: 64 } } }] };
}

function pointMap(spec: MapSpec, ctx: BuildContext): Opt {
  const t = ctx.tokens;
  const place = placement(false);
  const fmt = spec.format ?? exactNumber;
  const points = (spec.points ?? []).filter((p) => finite(p.lat) && finite(p.lon) && Math.abs(p.lat) <= 90 && Math.abs(p.lon) <= 180);
  let lo = Infinity;
  let hi = -Infinity;
  for (const p of points) {
    if (!finite(p.value)) continue;
    if (p.value < lo) lo = p.value;
    if (p.value > hi) hi = p.value;
  }
  const shrink = Math.min(1, Math.sqrt(FULL_SIZE_POINTS / Math.max(points.length, 1)));
  const minPx = Math.max(3, MARKER_PX[0] * shrink);
  const maxPx = Math.max(6, MARKER_PX[1] * shrink);
  // Area is proportional to the value, so the radius follows its square root.
  const size = (value: unknown): number => {
    if (!finite(value) || hi <= lo) return (minPx + maxPx) / 3;
    return minPx + Math.sqrt((value - lo) / (hi - lo)) * (maxPx - minPx);
  };
  const color = ctx.palette[0] ?? t.accent;
  const baseOption = {
    animation: false,
    tooltip: {
      ...tooltip(ctx),
      formatter: (p: { name: string; value: [number, number, number | null] }) => {
        const rows = [{ name: "Latitude, longitude", value: `${p.value[1].toFixed(3)}, ${p.value[0].toFixed(3)}` }];
        if (finite(p.value[2])) rows.unshift({ name: spec.valueTitle ?? "Value", value: fmt(p.value[2]) });
        return tipHtml(t, p.name || undefined, rows);
      },
    },
    geo: { map: ctx.geo?.mapName, roam: false, silent: true, ...place.base, itemStyle: landStyle(ctx), emphasis: { disabled: true } },
    series: [
      {
        type: "scatter",
        coordinateSystem: "geo",
        symbolSize: (v: (number | null)[]) => size(v[2]),
        itemStyle: { color: withAlpha(color, points.length > 500 ? 0.55 : 0.72), borderColor: t.panel, borderWidth: shrink < 1 ? 0 : 0.8 },
        emphasis: { scale: 1.2, itemStyle: { color, borderColor: t.text, borderWidth: 1.4 } },
        data: points.map((p) => ({ name: p.name ?? "", value: [p.lon, p.lat, finite(p.value) ? p.value : null] })),
      },
    ],
  };
  return { baseOption, media: [{ query: { minAspectRatio: ctx.geo?.aspect ?? 2 }, option: { geo: place.wide } }] };
}

/** Choropleth of world countries or US states, or lat/lon points on the world map. Geometry is built in; ctx.geo must hold it. */
export function buildMap(spec: MapSpec, ctx: BuildContext): Opt {
  return spec.mode === "points" ? pointMap(spec, ctx) : choropleth(spec, ctx);
}
