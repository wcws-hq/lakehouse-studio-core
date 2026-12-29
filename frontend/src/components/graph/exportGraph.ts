// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { hueColor } from "@/components/shell";
import { cssColor } from "./cssColor";
import { edgeColor } from "./edgeStyle";
import { styleOf } from "./kinds";
import { NODE_H, NODE_W, type ClusterBox, type Pos } from "./layout";
import type { GraphEdge } from "./types";
import type { ExNode } from "./viewTypes";

function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** The nodes and edges on screen as JSON (edges in flow order, with their relationship kind). */
export function exportJson(nodes: ExNode[], edges: GraphEdge[], name: string) {
  const body = {
    exported_at: new Date().toISOString(),
    nodes: nodes.map((n) => ({ id: n.id, kind: n.kind, name: n.name, fqn: n.fqn, owner: n.owner, description: n.description, href: n.href })),
    edges: edges.map((e) => ({ source: e.source, target: e.target, kind: e.kind, subject: e.subject, object: e.object, weight: e.weight })),
  };
  download(new Blob([JSON.stringify(body, null, 2)], { type: "application/json" }), `${name}.json`);
}

const MAX_SIDE = 16000;
const esc = (s: string) => s.replace(/[<>&"']/g, (c) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;", "'": "&#39;" })[c] ?? c);
const clip = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1)}...` : s);

/** Draws the laid-out graph as an SVG with the app's resolved colors and saves it as a PNG (2x), without a screenshot library. */
export async function exportPng(nodes: ExNode[], edges: GraphEdge[], pos: Map<string, Pos>, boxes: ClusterBox[], dependence: Set<string>, name: string) {
  const c = { bg: cssColor("--bg"), panel: cssColor("--panel"), border: cssColor("--divider"), text: cssColor("--text"), muted: cssColor("--muted") };
  const pad = 40;
  const xs = [...pos.values()];
  const w = Math.max(...xs.map((p) => p.x + NODE_W), ...boxes.map((b) => b.x + b.w)) + pad * 2;
  const h = Math.max(...xs.map((p) => p.y + NODE_H), ...boxes.map((b) => b.y + b.h)) + pad * 2;
  const parts: string[] = [`<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" font-family="Inter, -apple-system, Segoe UI, sans-serif">`,
    `<rect width="100%" height="100%" fill="${c.bg}"/>`, `<g transform="translate(${pad} ${pad})">`];
  for (const b of boxes) parts.push(`<rect x="${b.x}" y="${b.y}" width="${b.w}" height="${b.h}" rx="12" fill="none" stroke="${c.border}" stroke-dasharray="6 4"/><text x="${b.x + 12}" y="${b.y + 20}" font-size="12" fill="${c.muted}">${esc(b.label)}</text>`);
  for (const e of edges) {
    const a = pos.get(e.source), b = pos.get(e.target);
    if (!a || !b) continue;
    const x1 = a.x + NODE_W, y1 = a.y + NODE_H / 2, x2 = b.x, y2 = b.y + NODE_H / 2;
    const dx = Math.max(40, Math.abs(x2 - x1) / 2);
    parts.push(`<path d="M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}" fill="none" stroke="${cssColor(edgeColor(e.kind))}" stroke-width="1.4" opacity="0.8"${dependence.has(e.kind) ? "" : ' stroke-dasharray="5 4"'}/>`);
  }
  for (const n of nodes) {
    const p = pos.get(n.id);
    if (!p) continue;
    parts.push(`<rect x="${p.x}" y="${p.y}" width="${NODE_W}" height="${NODE_H}" rx="8" fill="${c.panel}" stroke="${c.border}"/>`,
      `<rect x="${p.x}" y="${p.y + 8}" width="3" height="${NODE_H - 16}" rx="1.5" fill="${cssColor(hueColor(styleOf(n.kind).hue))}"/>`,
      `<text x="${p.x + 12}" y="${p.y + 23}" font-size="13" font-weight="600" fill="${c.text}">${esc(clip(n.name, 28))}</text>`,
      `<text x="${p.x + 12}" y="${p.y + 40}" font-size="11" fill="${c.muted}">${esc(clip(n.kind_label, 28))}</text>`);
  }
  parts.push("</g></svg>");
  const img = new Image();
  const loaded = new Promise<void>((resolve, reject) => { img.onload = () => resolve(); img.onerror = () => reject(new Error("Could not draw the graph image")); });
  img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(parts.join(""))}`;
  await loaded;
  const scale = Math.min(2, MAX_SIDE / Math.max(w, h));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(w * scale);
  canvas.height = Math.round(h * scale);
  canvas.getContext("2d")!.drawImage(img, 0, 0, canvas.width, canvas.height);
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/png"));
  if (!blob) throw new Error("Could not create the PNG");
  download(blob, `${name}.png`);
}
