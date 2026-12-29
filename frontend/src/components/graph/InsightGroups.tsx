// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Boxes, Copy } from "lucide-react";
import { Badge } from "@/components/shell";
import { InsightCard, NodeLink } from "./InsightLists";
import type { Insights } from "./types";

const METHOD_LABEL: Record<string, string> = { embedding: "Semantic similarity", token: "Shared words" };

export function Duplicates({ items }: { items: Insights["duplicates"] }) {
  return (
    <InsightCard title="Possible duplicates" icon={<Copy />} hue="violet" description="Pairs of tables with overlapping columns or similar meaning." count={items.length} empty="No possible duplicates found.">
      <ul className="divide-y divide-[var(--divider)]">
        {items.map((d) => (
          <li key={`${d.a.id}|${d.b.id}`} className="space-y-1.5 px-4 py-2.5">
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <NodeLink node={d.a} className="text-[13px] font-medium hover:underline" />
              <span className="text-[12px] text-[var(--muted)]">and</span>
              <NodeLink node={d.b} className="text-[13px] font-medium hover:underline" />
              <Badge tone="info">{Math.round(d.column_overlap * 100)}% column overlap</Badge>
              {d.method && <Badge>{METHOD_LABEL[d.method] ?? d.method}</Badge>}
              {d.lineage_related && <Badge tone="warn">derived from each other</Badge>}
            </div>
            {d.shared_columns.length > 0 && (
              <div className="flex flex-wrap items-center gap-1">
                {d.shared_columns.slice(0, 6).map((c) => <Badge key={c}>{c}</Badge>)}
                {d.shared_columns.length > 6 && <span className="text-[12px] text-[var(--muted)]">+{d.shared_columns.length - 6} more</span>}
              </div>
            )}
          </li>
        ))}
      </ul>
    </InsightCard>
  );
}

export function Communities({ data }: { data: Insights["communities"] }) {
  return (
    <InsightCard title="Communities" icon={<Boxes />} hue="emerald" description="Groups of assets that are tightly connected to each other." count={data.items.length} empty="No communities found.">
      <div className="grid grid-cols-1 gap-3 p-4 md:grid-cols-2 xl:grid-cols-3">
        {data.items.map((c) => (
          <div key={c.id} className="rounded-lg border border-[var(--divider)] p-3">
            <div className="flex items-center gap-2">
              <span className="min-w-0 flex-1 truncate text-[13px] font-medium">{c.label}</span>
              <Badge>{c.size} assets</Badge>
            </div>
            {c.schema && <p className="text-[12px] text-[var(--muted)]">{c.schema}</p>}
            <div className="mt-2 flex flex-wrap gap-x-2 gap-y-1 text-[12px]">
              {c.members.slice(0, 5).map((m) => <NodeLink key={m.id} node={m} className="text-[12px] hover:underline" />)}
              {c.size > 5 && <span className="text-[var(--muted)]">+{c.size - 5} more</span>}
            </div>
          </div>
        ))}
      </div>
    </InsightCard>
  );
}
