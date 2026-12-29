// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown, ChevronUp } from "lucide-react";
import { useState } from "react";
import { cx, hueBg, hueColor } from "@/components/shell";
import { edgeColor } from "./edgeStyle";
import { styleOf } from "./kinds";
import type { GraphEdge, Meta } from "./types";
import type { ExNode } from "./viewTypes";

/** Relationship and entity legend of what is on the canvas. Pressing a relationship kind hides or shows those edges. */
export default function Legend({ meta, nodes, edges, hidden, onToggle }: { meta: Meta; nodes: ExNode[]; edges: GraphEdge[]; hidden: Set<string>; onToggle: (kind: string) => void }) {
  const [open, setOpen] = useState(false);
  const edgeCounts = new Map<string, number>();
  for (const e of edges) edgeCounts.set(e.kind, (edgeCounts.get(e.kind) ?? 0) + 1);
  const kinds = [...new Set(nodes.map((n) => n.kind))];
  const defs = meta.edge_kinds.filter((k) => edgeCounts.has(k.value) || hidden.has(k.value));
  return (
    <div className="pointer-events-auto absolute bottom-3 left-3 z-10 w-[230px] rounded-xl border border-[var(--divider)] bg-[var(--panel)] text-[12px] shadow-[var(--shadow-card)] backdrop-blur">
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex w-full cursor-pointer items-center justify-between rounded-xl px-3 py-2 font-medium hover:bg-[var(--hover)]">
        Legend {open ? <ChevronDown size={14} /> : <ChevronUp size={14} />}
      </button>
      {open && (
        <div className="max-h-[300px] overflow-auto border-t border-[var(--divider)] px-3 py-2">
          <div className="mb-1 text-[11px] uppercase tracking-wide text-[var(--muted)]">Relationships</div>
          {defs.length === 0 && <div className="pb-1 text-[var(--muted)]">No relationships in view</div>}
          {defs.map((k) => (
            <button key={k.value} type="button" aria-pressed={!hidden.has(k.value)} title={k.help} onClick={() => onToggle(k.value)}
              className={cx("flex w-full cursor-pointer items-center gap-2 rounded px-1 py-0.5 text-left hover:bg-[var(--hover)]", hidden.has(k.value) && "opacity-45")}>
              <svg width="26" height="8" aria-hidden><line x1="0" y1="4" x2="26" y2="4" stroke={edgeColor(k.value)} strokeWidth="2" strokeDasharray={k.dependence ? undefined : "4 3"} /></svg>
              <span className="min-w-0 flex-1 truncate">{k.label}</span>
              <span className="text-[var(--muted)]">{edgeCounts.get(k.value) ?? 0}</span>
            </button>
          ))}
          <div className="mb-1 mt-2 text-[11px] uppercase tracking-wide text-[var(--muted)]">Entities</div>
          <div className="flex flex-wrap gap-x-3 gap-y-1">
            {kinds.map((k) => {
              const { icon: Icon, hue } = styleOf(k);
              return <span key={k} className="inline-flex items-center gap-1.5"><span className="grid size-4 place-items-center rounded" style={{ background: hueBg(hue), color: hueColor(hue) }}><Icon size={11} /></span>{meta.kinds.find((m) => m.value === k)?.label ?? k}</span>;
            })}
          </div>
          <div className="mt-2 text-[var(--muted)]">Solid lines carry dependence, dashed lines are associations.</div>
        </div>
      )}
    </div>
  );
}
