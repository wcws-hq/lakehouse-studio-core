// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { truncateLabel } from "./format";
import { exactNumber, tipHtml, TOOLTIP_BASE, type BuildContext, type Opt } from "./option-common";
import { paletteColor, readableOn } from "./palettes";
import type { SunburstSpec, TreeNode } from "./spec";
import { withAlpha } from "./theme";

/** Rings beyond this depth are too thin to read; the data stays in the table view. */
const MAX_DEPTH = 4;

/** Alpha of each ring below the first, so a group and its parts read as one family on a light and on a dark surface. */
/** Below this chart size (width or height in px) the labels are left out. */
const SMALL_PX = 260;

const RING_ALPHA = [1, 0.62, 0.46, 0.34];

type Drawn = { name: string; value?: number; children?: Drawn[]; itemStyle: { color: string }; label?: { color: string } };

export function treeDepth(nodes: TreeNode[]): number {
  let d = 0;
  for (const n of nodes) d = Math.max(d, 1 + treeDepth(n.children ?? []));
  return d;
}

export function treeTotal(nodes: TreeNode[]): number {
  let sum = 0;
  for (const n of nodes) sum += n.children && n.children.length > 0 ? treeTotal(n.children) : (n.value ?? 0);
  return sum;
}

function draw(nodes: TreeNode[], depth: number, base: string | null, ctx: BuildContext): Drawn[] {
  return nodes.map((n, i) => {
    const color = base ?? n.color ?? paletteColor(ctx.palette, i);
    const kids = depth + 1 < MAX_DEPTH && n.children ? draw(n.children, depth + 1, color, ctx) : undefined;
    const alpha = RING_ALPHA[Math.min(depth, RING_ALPHA.length - 1)];
    const fill = alpha === 1 ? color : withAlpha(color, ctx.tokens.dark ? alpha : alpha * 0.9);
    return {
      name: n.name,
      value: kids && kids.length > 0 ? undefined : n.children && n.children.length > 0 ? treeTotal(n.children) : (n.value ?? 0),
      children: kids && kids.length > 0 ? kids : undefined,
      itemStyle: { color: fill },
      // The first ring is a solid palette color, so its text follows that color; the tinted rings sit on the surface and use its text color.
      label: { color: depth === 0 ? readableOn(color) : ctx.tokens.text },
    };
  });
}

/** Sunburst with drill down: click a slice to make it the center, click the center to go back. */
export function buildSunburst(spec: SunburstSpec, ctx: BuildContext): Opt {
  const t = ctx.tokens;
  const fmt = spec.format ?? exactNumber;
  const total = treeTotal(spec.nodes);
  const rings = Math.min(MAX_DEPTH, Math.max(1, treeDepth(spec.nodes)));
  const hole = 14;
  const step = (96 - hole) / rings;
  const baseOption = {
    animation: true,
    tooltip: {
      ...TOOLTIP_BASE,
      show: true,
      trigger: "item",
      backgroundColor: t.popover,
      borderColor: t.edge,
      textStyle: { color: t.text, fontSize: 12 },
      formatter: (p: { value: number; treePathInfo: { name: string }[] }) => {
        const rows = [{ name: spec.valueTitle ?? "Value", value: fmt(p.value) }];
        if (total > 0) rows.push({ name: "Share of total", value: `${((p.value / total) * 100).toFixed(1)}%` });
        return tipHtml(t, p.treePathInfo.map((n) => n.name).filter(Boolean).join(" / "), rows);
      },
    },
    series: [
      {
        type: "sunburst",
        data: draw(spec.nodes, 0, null, ctx),
        radius: [`${hole}%`, "96%"],
        center: ["50%", "50%"],
        nodeClick: "rootToNode",
        emphasis: { focus: "ancestor" },
        itemStyle: { borderColor: t.panel, borderWidth: 1.5, borderRadius: 3 },
        label: { fontSize: 11, minAngle: 9, overflow: "truncate", formatter: (p: { name: string }) => truncateLabel(p.name, 18) },
        levels: [
          {},
          ...Array.from({ length: rings }, (_, i) => ({
            r0: `${hole + step * i}%`,
            r: `${hole + step * (i + 1) - 0.5}%`,
            label: { rotate: i === 0 ? "tangential" : "radial", align: "center" },
          })),
        ],
      },
    ],
  };
  // A small tile has no room for labels: they would pile up on each other, so it keeps the tooltip and the table view only.
  return { baseOption, media: [{ query: { maxWidth: SMALL_PX }, option: { series: [{ label: { show: false } }] } }, { query: { maxHeight: SMALL_PX }, option: { series: [{ label: { show: false } }] } }] };
}
