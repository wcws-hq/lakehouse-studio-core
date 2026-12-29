// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Graph as Dagre, layout as dagreLayout } from "@dagrejs/dagre";

export const NODE_W = 220;
export const NODE_H = 56;

/** flow: layered left to right by dependence (dagre). force: spring layout, nodes of one community pulled together. clusters: one flow layout per community, packed in boxes. */
export type LayoutKind = "flow" | "force" | "clusters";

export type LayoutNode = { id: string; kind: string; community?: number | null };
export type LayoutEdge = { source: string; target: string };
export type Pos = { x: number; y: number };
export type ClusterBox = { key: string; label: string; x: number; y: number; w: number; h: number };

/** Width over height of the packed clusters: a little wider than the canvas, so a fitted view keeps the nodes legible. */
const PACK_ASPECT = 3.2;
const PAD = 36;
const LABEL_H = 28;

function dagrePositions(nodes: LayoutNode[], edges: LayoutEdge[]): { pos: Map<string, Pos>; w: number; h: number } {
  const g = new Dagre();
  g.setGraph({ rankdir: "LR", nodesep: 22, ranksep: 90, marginx: 0, marginy: 0 });
  g.setDefaultEdgeLabel(() => ({}));
  for (const n of nodes) g.setNode(n.id, { width: NODE_W, height: NODE_H });
  for (const e of edges) if (g.hasNode(e.source) && g.hasNode(e.target) && e.source !== e.target) g.setEdge(e.source, e.target);
  dagreLayout(g);
  const pos = new Map<string, Pos>();
  for (const n of nodes) { const p = g.node(n.id); pos.set(n.id, { x: p.x - NODE_W / 2, y: p.y - NODE_H / 2 }); }
  const gg = g.graph();
  return { pos, w: gg.width ?? NODE_W, h: gg.height ?? NODE_H };
}

/** Fruchterman-Reingold on a few hundred nodes: deterministic start on a circle so a reload draws the same picture. */
function forcePositions(nodes: LayoutNode[], edges: LayoutEdge[]): Map<string, Pos> {
  const n = nodes.length;
  const k = Math.sqrt((NODE_W * 1.6 * NODE_H * 3.2 * Math.max(n, 4)) / Math.max(n, 1)) * 1.1;
  const radius = k * Math.sqrt(n) * 0.5;
  const p = nodes.map((_, i) => ({ x: Math.cos((2 * Math.PI * i) / n) * radius, y: Math.sin((2 * Math.PI * i) / n) * radius, dx: 0, dy: 0 }));
  const index = new Map(nodes.map((x, i) => [x.id, i]));
  const links = edges.flatMap((e) => (index.has(e.source) && index.has(e.target) && e.source !== e.target ? [[index.get(e.source)!, index.get(e.target)!] as const] : []));
  const comm = nodes.map((x) => x.community ?? null);
  let temp = k * 3;
  for (let it = 0; it < 220; it++) {
    for (const a of p) { a.dx = 0; a.dy = 0; }
    for (let i = 0; i < n; i++) {
      for (let j = i + 1; j < n; j++) {
        let dx = p[i].x - p[j].x, dy = p[i].y - p[j].y;
        const d2 = Math.max(dx * dx + dy * dy, 0.01);
        const f = (k * k) / d2;
        dx *= f; dy *= f;
        p[i].dx += dx; p[i].dy += dy; p[j].dx -= dx; p[j].dy -= dy;
      }
    }
    for (const [i, j] of links) {
      const dx = p[i].x - p[j].x, dy = p[i].y - p[j].y;
      const d = Math.max(Math.hypot(dx, dy), 0.01);
      const f = d / k;
      p[i].dx -= dx * f; p[i].dy -= dy * f; p[j].dx += dx * f; p[j].dy += dy * f;
    }
    const centroid = new Map<number, { x: number; y: number; c: number }>();
    comm.forEach((c, i) => { if (c !== null) { const m = centroid.get(c) ?? { x: 0, y: 0, c: 0 }; m.x += p[i].x; m.y += p[i].y; m.c += 1; centroid.set(c, m); } });
    comm.forEach((c, i) => { if (c !== null) { const m = centroid.get(c)!; p[i].dx += (m.x / m.c - p[i].x) * 0.35; p[i].dy += (m.y / m.c - p[i].y) * 0.35; } });
    for (const a of p) {
      const d = Math.max(Math.hypot(a.dx, a.dy), 0.01);
      a.x += (a.dx / d) * Math.min(d, temp);
      a.y += (a.dy / d) * Math.min(d, temp);
    }
    temp = Math.max(temp * 0.97, 2);
  }
  const minX = Math.min(...p.map((a) => a.x)), minY = Math.min(...p.map((a) => a.y));
  return new Map(nodes.map((x, i) => [x.id, { x: p[i].x - minX, y: p[i].y - minY }]));
}

export function layoutGraph(nodes: LayoutNode[], edges: LayoutEdge[], kind: LayoutKind, label: (key: string) => string): { pos: Map<string, Pos>; boxes: ClusterBox[] } {
  if (nodes.length === 0) return { pos: new Map(), boxes: [] };
  if (kind === "flow") return { pos: dagrePositions(nodes, edges).pos, boxes: [] };
  if (kind === "force") return { pos: forcePositions(nodes, edges), boxes: [] };
  const groups = new Map<string, LayoutNode[]>();
  for (const n of nodes) {
    const key = n.community !== null && n.community !== undefined ? `c${n.community}` : `k${n.kind}`;
    groups.set(key, [...(groups.get(key) ?? []), n]);
  }
  const ordered = [...groups.entries()].sort((x, y) => y[1].length - x[1].length).map(([key, members]) => {
    const ids = new Set(members.map((m) => m.id));
    const inner = dagrePositions(members, edges.filter((e) => ids.has(e.source) && ids.has(e.target)));
    return { key, inner, w: inner.w + PAD * 2, h: inner.h + PAD * 2 + LABEL_H };
  });
  const area = ordered.reduce((sum, c) => sum + (c.w + PAD) * (c.h + PAD), 0);
  const packWidth = Math.max(Math.sqrt(area * PACK_ASPECT), ...ordered.map((c) => c.w));
  const pos = new Map<string, Pos>();
  const boxes: ClusterBox[] = [];
  let x = 0, y = 0, rowH = 0;
  for (const { key, inner, w, h } of ordered) {
    if (x > 0 && x + w > packWidth) { x = 0; y += rowH + PAD; rowH = 0; }
    for (const [id, p] of inner.pos) pos.set(id, { x: x + PAD + p.x, y: y + PAD + LABEL_H + p.y });
    boxes.push({ key, label: label(key), x, y, w, h });
    x += w + PAD;
    rowH = Math.max(rowH, h);
  }
  return { pos, boxes };
}
