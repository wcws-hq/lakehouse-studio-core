// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Clock, Network, Star, Unplug } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { Badge, IconTile, type Hue } from "@/components/shell";
import { timeAgo } from "@/components/workspace/ui";
import { styleOf } from "./kinds";
import type { GraphNode, Insights } from "./types";

export function InsightCard({ title, description, empty, count, icon, hue, children }: { title: string; description: string; empty: string; count: number; icon: ReactNode; hue: Hue; children: ReactNode }) {
  return (
    <section aria-label={title} className="rounded-xl border border-[var(--divider)] bg-[var(--panel)]">
      <header className="flex items-center gap-3 border-b border-[var(--divider)] px-4 py-3">
        <IconTile icon={icon} hue={hue} />
        <div className="min-w-0">
          <h3 className="text-[14px] font-semibold">{title}</h3>
          <p className="text-[12px] text-[var(--muted)]">{description}</p>
        </div>
      </header>
      {count === 0 ? <p className="px-4 py-6 text-center text-[13px] text-[var(--muted)]">{empty}</p> : children}
    </section>
  );
}

export function NodeLink({ node, className }: { node: GraphNode; className?: string }) {
  return node.href
    ? <Link href={node.href} className={className ?? "truncate text-[13px] hover:underline"}>{node.name}</Link>
    : <span className={className ?? "truncate text-[13px]"}>{node.name}</span>;
}

function GraphLink({ node }: { node: GraphNode }) {
  return (
    <Link href={`/graph?node=${encodeURIComponent(node.id)}`} aria-label={`Open ${node.name} in graph`} className="inline-flex shrink-0 items-center gap-1 text-[12px] text-[var(--link)] hover:underline">
      <Network className="size-3.5" />Open in graph
    </Link>
  );
}

function KindLabel({ node }: { node: GraphNode }) {
  const { icon: Icon } = styleOf(node.kind);
  return <span className="inline-flex items-center gap-1 text-[12px] text-[var(--muted)]"><Icon className="size-3.5" />{node.kind_label}</span>;
}

export function ImportantAssets({ items }: { items: Insights["important"] }) {
  return (
    <InsightCard title="Important assets" icon={<Star />} hue="amber" description="Ranked by how much depends on them, how often they are read and certification." count={items.length} empty="No ranked assets yet.">
      <ol className="divide-y divide-[var(--divider)]">
        {items.map((it, i) => (
          <li key={it.node.id} className="flex items-center gap-3 px-4 py-2.5">
            <span className="w-5 text-right text-[12px] tabular-nums text-[var(--muted)]">{i + 1}</span>
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <Link href={`/graph?node=${encodeURIComponent(it.node.id)}`} className="truncate text-[13px] font-medium hover:underline">{it.node.name}</Link>
                <KindLabel node={it.node} />
                {it.certified && <Badge tone="ok">Certified</Badge>}
              </div>
              <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-3)]" role="img" aria-label={`Score ${Math.round(it.score)} of 100`}>
                <div className="h-full rounded-full bg-[image:var(--grad-primary)]" style={{ width: `${Math.max(2, Math.min(100, it.score))}%` }} />
              </div>
            </div>
            <span className="w-24 shrink-0 text-right text-[12px] text-[var(--muted)]">{it.dependents} {it.dependents === 1 ? "dependent" : "dependents"}</span>
          </li>
        ))}
      </ol>
    </InsightCard>
  );
}

/** Orphaned and stale assets share one row: the asset, why it is listed, and where to open it. */
export function AssetIssues({ title, description, empty, items, showChanged }: {
  title: string; description: string; empty: string; items: { node: GraphNode; reason: string }[]; showChanged?: boolean;
}) {
  return (
    <InsightCard title={title} icon={showChanged ? <Clock /> : <Unplug />} hue={showChanged ? "rose" : "cyan"} description={description} count={items.length} empty={empty}>
      <ul className="divide-y divide-[var(--divider)]">
        {items.map(({ node, reason }) => (
          <li key={node.id} className="flex items-center gap-3 px-4 py-2.5">
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2"><NodeLink node={node} className="truncate text-[13px] font-medium hover:underline" /><KindLabel node={node} /></div>
              <p className="truncate text-[12px] text-[var(--muted)]">{reason}</p>
            </div>
            {showChanged && node.updated_at && <span className="shrink-0 text-[12px] text-[var(--muted)]">Last changed {timeAgo(node.updated_at)}</span>}
            <GraphLink node={node} />
          </li>
        ))}
      </ul>
    </InsightCard>
  );
}
