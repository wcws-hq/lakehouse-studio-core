// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { exactNumber, tipHtml, TOOLTIP_BASE, type BuildContext, type Opt } from "./option-common";
import { paletteColor } from "./palettes";
import type { WordCloudSpec } from "./spec";
import { layoutWords, MAX_WORDS, type Measure, type WordLayout } from "./wordcloud-layout";

const FONT_WEIGHT = 600;

let canvas: CanvasRenderingContext2D | null | undefined;

/** Text width through the canvas, so the layout uses the real font. Falls back to an average glyph width where there is no canvas. */
function measurer(family: string): Measure {
  if (canvas === undefined) canvas = typeof document === "undefined" ? null : document.createElement("canvas").getContext("2d");
  const c = canvas;
  if (!c) return (text, size) => text.length * size * 0.58;
  return (text, size) => {
    c.font = `${FONT_WEIGHT} ${size}px ${family}`;
    return c.measureText(text).width;
  };
}

/** The words a cloud draws: finite values only, largest first, at most MAX_WORDS. */
export function cloudWords(spec: WordCloudSpec): WordCloudSpec["words"] {
  return spec.words.filter((w) => Number.isFinite(w.value) && w.text !== "").slice(0, MAX_WORDS);
}

/**
 * Word cloud as an ECharts custom series. No package: `layoutWords` computes the picture from the chart's own size on the first draw and on
 * every resize, so the cloud follows the container, the theme and the PNG export like any other chart.
 */
export function buildWordCloud(spec: WordCloudSpec, ctx: BuildContext): Opt {
  const t = ctx.tokens;
  const fmt = spec.format ?? exactNumber;
  const words = cloudWords(spec);
  const measure = measurer(t.font);
  let layoutKey = "";
  let layout: WordLayout = [];
  return {
    animation: false,
    tooltip: {
      ...TOOLTIP_BASE,
      show: true,
      trigger: "item",
      backgroundColor: t.popover,
      borderColor: t.edge,
      textStyle: { color: t.text, fontSize: 12 },
      formatter: (p: { name: string; value: [number, number]; color: string }) => tipHtml(t, p.name, [{ color: p.color, name: spec.valueTitle ?? "Value", value: fmt(p.value[1]) }]),
    },
    series: [
      {
        type: "custom",
        coordinateSystem: "none",
        data: words.map((w, i) => ({ name: w.text, value: [i, w.value], itemStyle: { color: w.color ?? paletteColor(ctx.palette, i) } })),
        renderItem: (params: { dataIndex: number }, api: { getWidth(): number; getHeight(): number; visual(name: "color"): string }) => {
          const key = `${api.getWidth()}x${api.getHeight()}`;
          if (key !== layoutKey) {
            layoutKey = key;
            layout = layoutWords(words.map((w) => w.text), words.map((w) => w.value), api.getWidth(), api.getHeight(), measure);
            ctx.onWordsPlaced?.(layout.filter((b) => b !== null).length);
          }
          const box = layout[params.dataIndex];
          if (!box) return { type: "group", children: [] };
          return {
            type: "text",
            x: box.x,
            y: box.y,
            style: { text: words[params.dataIndex].text, font: `${FONT_WEIGHT} ${box.size}px ${t.font}`, fill: api.visual("color"), textAlign: "center", textVerticalAlign: "middle" },
            emphasis: { style: { fill: t.text } },
          };
        },
      },
    ],
  };
}
