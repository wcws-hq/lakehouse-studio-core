// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Graph, layout } from "@dagrejs/dagre";
import type { ColumnEdge, LineageEdge, LineageNode } from "./types";

export const NODE_W = 300;
export const HEADER_H = 76;
export const BODY_PAD = 8;
export const SEARCH_H = 24;
export const GAP = 8;
export const COUNT_H = 18;
export const ROW_H = 29;
export const PAGE_ROWS = 8;
export const PAGER_H = 36;
const LABEL_H = 20;

/** Y offset of the first column row inside a node card (below the header, search box and count line). */
export const ROWS_TOP = HEADER_H + BODY_PAD + SEARCH_H + GAP + COUNT_H + GAP;

export type CardState = { page: number; search: string; showAll: boolean };

/** Columns a node card lists: when a column is selected, only those that take part in its lineage unless the card shows all. */
export function visibleColumns(node: LineageNode, state: CardState, focusCols: Set<string> | null): { rows: string[]; total: number; filtered: boolean } {
  const q = state.search.trim().toLowerCase();
  let names = node.columns.map((c) => c.name);
  const filtered = !!focusCols && !state.showAll;
  if (filtered) names = names.filter((n) => focusCols!.has(n));
  if (q) names = names.filter((n) => n.toLowerCase().includes(q));
  return { rows: names, total: node.columns.length, filtered };
}

export function cardHeight(node: LineageNode, state: CardState, focusCols: Set<string> | null): number {
  if (!node.columns.length) return HEADER_H;
  const { rows } = visibleColumns(node, state, focusCols);
  const shown = Math.min(PAGE_ROWS, Math.max(0, rows.length - state.page * PAGE_ROWS));
  const pager = rows.length > PAGE_ROWS ? PAGER_H : 0;
  return ROWS_TOP + Math.max(shown, 1) * ROW_H + pager + BODY_PAD;
}

export type Placed = { node: LineageNode; x: number; y: number; w: number; h: number };

export function computeLayout(nodes: LineageNode[], edges: LineageEdge[], heights: Map<string, number>): { placed: Map<string, Placed>; width: number; height: number } {
  const g = new Graph({ multigraph: false });
  g.setGraph({ rankdir: "LR", nodesep: 56, ranksep: 110, marginx: 40, marginy: 40 });
  g.setDefaultEdgeLabel(() => ({}));
  for (const n of nodes) g.setNode(n.id, { width: NODE_W, height: (heights.get(n.id) ?? HEADER_H) + LABEL_H });
  for (const e of edges) if (g.hasNode(e.source) && g.hasNode(e.target)) g.setEdge(e.source, e.target);
  layout(g);
  const placed = new Map<string, Placed>();
  for (const n of nodes) {
    const p = g.node(n.id);
    const h = heights.get(n.id) ?? HEADER_H;
    placed.set(n.id, { node: n, x: p.x - NODE_W / 2, y: p.y - (h + LABEL_H) / 2 + LABEL_H, w: NODE_W, h });
  }
  const gg = g.graph();
  return { placed, width: gg.width ?? 0, height: gg.height ?? 0 };
}

/** Transitive column lineage of one column, following column edges both ways. Returns node id -> column names. */
export function columnLineage(colEdges: ColumnEdge[], start: { node: string; column: string }): { cols: Map<string, Set<string>>; links: ColumnEdge[] } {
  const cols = new Map<string, Set<string>>();
  const add = (n: string, c: string) => { if (!cols.has(n)) cols.set(n, new Set()); cols.get(n)!.add(c); };
  add(start.node, start.column);
  const links: ColumnEdge[] = [];
  for (const dir of ["up", "down"] as const) {
    const seen = new Set<string>([`${start.node}\u0000${start.column}`]);
    let frontier = [start];
    while (frontier.length) {
      const next: { node: string; column: string }[] = [];
      for (const cur of frontier) {
        for (const e of colEdges) {
          const hit = dir === "up" ? e.target === cur.node && e.target_column === cur.column : e.source === cur.node && e.source_column === cur.column;
          if (!hit) continue;
          links.push(e);
          const other = dir === "up" ? { node: e.source, column: e.source_column } : { node: e.target, column: e.target_column };
          add(other.node, other.column);
          const key = `${other.node}\u0000${other.column}`;
          if (!seen.has(key)) { seen.add(key); next.push(other); }
        }
      }
      frontier = next;
    }
  }
  return { cols, links };
}

export function edgePath(sx: number, sy: number, tx: number, ty: number): string {
  const dx = Math.max(48, (tx - sx) / 2);
  return `M ${sx} ${sy} C ${sx + dx} ${sy}, ${tx - dx} ${ty}, ${tx} ${ty}`;
}
