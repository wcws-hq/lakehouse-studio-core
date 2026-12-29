// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ArrowDown, ArrowUp, ExternalLink, GitBranch, PanelRightClose, Waypoints } from "lucide-react";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { Badge, Button, EmptyState, IconButton, IconTile, Tabs, cx } from "@/components/shell";
import { timeAgo } from "@/components/workspace/ui";
import { TYPE_HUE } from "../bits";
import { KIND_ICON, ColumnTypeIcon } from "./TypeIcon";
import { KIND_LABEL, type LineageEdge, type LineageNode } from "./types";

type Linked = { n: LineageNode; e: LineageEdge };

export default function SidePanel({ node, nodes, edges, isFocus, selectedColumn, onSelectColumn, onClose, onFocus }: {
  node: LineageNode; nodes: LineageNode[]; edges: LineageEdge[]; isFocus: boolean; selectedColumn: string | null;
  onSelectColumn: (c: string) => void; onClose: () => void; onFocus: (id: string) => void;
}) {
  const hasColumns = node.columns.length > 0;
  const [tab, setTab] = useState<"columns" | "lineage">(hasColumns ? "columns" : "lineage");
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const upstream = edges.filter((e) => e.target === node.id).map((e) => ({ n: byId.get(e.source), e })).filter((x): x is Linked => !!x.n);
  const downstream = edges.filter((e) => e.source === node.id).map((e) => ({ n: byId.get(e.target), e })).filter((x): x is Linked => !!x.n);
  const source = node.dbt ? `dbt ${node.dbt.resource_type}${node.dbt.materialized ? ` (${node.dbt.materialized})` : ""}` : null;
  const Icon = KIND_ICON[node.kind];

  return (
    <aside aria-label="Asset details" className="flex h-full w-[400px] shrink-0 flex-col overflow-hidden border-l border-[var(--line-strong)] bg-[var(--panel)] max-xl:w-[340px]">
      <div className="flex items-start gap-3 px-4 pb-3 pt-4">
        <IconTile icon={<Icon />} hue={TYPE_HUE[node.kind]} size="lg" glow />
        <div className="min-w-0 flex-1">
          <Link href={node.href} className="break-all text-[16px] font-semibold leading-6 text-[var(--text)] hover:text-[var(--accent-text)] hover:underline">
            {node.fqn ?? node.name}<ExternalLink size={13} className="ml-1.5 inline align-baseline text-[var(--muted)]" />
          </Link>
          <div className="mt-1 flex flex-wrap gap-1.5"><Badge>{KIND_LABEL[node.kind]}</Badge>{isFocus && <Badge tone="info">Focus</Badge>}</div>
        </div>
        <IconButton label="Close details" size="sm" icon={<PanelRightClose />} onClick={onClose} />
      </div>
      <dl className="grid grid-cols-[96px_1fr] gap-x-2 gap-y-2 px-4 pb-3 text-[13px] leading-5">
        <dt className="text-[var(--muted)]">Owner</dt><dd className="break-words">{node.owner ?? "Unknown"}</dd>
        {source && <><dt className="text-[var(--muted)]">Data source</dt><dd><Badge tone="info">{source}</Badge></dd></>}
        {node.updated_at && <><dt className="text-[var(--muted)]">Updated</dt><dd>{timeAgo(node.updated_at)}</dd></>}
        {node.description && <><dt className="text-[var(--muted)]">Description</dt><dd className="break-words">{node.description}</dd></>}
      </dl>
      {!isFocus && <div className="px-4 pb-3"><Button size="sm" icon={<Waypoints />} onClick={() => onFocus(node.id)}>Explore from here</Button></div>}
      <div className="px-4">
        <Tabs value={tab} onChange={(v) => setTab(v as "columns" | "lineage")}
          tabs={[...(hasColumns ? [{ value: "columns", label: "Columns", count: node.columns.length }] : []), { value: "lineage", label: "Lineage", count: upstream.length + downstream.length }]} />
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {tab === "columns" && hasColumns && (
          <table className="w-full border-collapse text-[13px]">
            <thead className="sticky top-0 bg-[var(--panel)]"><tr className="h-9 text-left text-[12px] font-semibold text-[var(--muted)]"><th className="pl-4 font-semibold">Column</th><th className="font-semibold">Type</th><th className="pr-4 text-right font-semibold">Lineage</th></tr></thead>
            <tbody>
              {node.columns.map((c) => (
                <tr key={c.name} className={cx("h-[41px] border-t border-[var(--divider)]", selectedColumn === c.name && "bg-[var(--selected)]")}>
                  <td className="max-w-[170px] pl-4"><span className="flex items-center gap-2"><ColumnTypeIcon type={c.type} /><span className="truncate">{c.name}</span></span></td>
                  <td className="max-w-[110px] truncate text-[var(--muted)]">{c.type}</td>
                  <td className="pr-4 text-right"><IconButton label={`Show lineage of ${c.name}`} size="sm" icon={<GitBranch />} active={selectedColumn === c.name} onClick={() => onSelectColumn(c.name)} className="text-[var(--link)]" /></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {tab === "lineage" && (
          <div className="px-4 py-3">
            {upstream.length + downstream.length === 0 && <EmptyState compact art="data" title="Nothing linked" description="No upstream or downstream assets in the current graph." />}
            {upstream.length + downstream.length > 0 && ([["Upstream", upstream, <ArrowUp key="u" size={14} />], ["Downstream", downstream, <ArrowDown key="d" size={14} />]] as [string, Linked[], ReactNode][]).map(([label, list, icon]) => (
              <div key={label} className="mb-4">
                <div className="flex items-center gap-1.5 pb-1 text-[12px] font-semibold uppercase tracking-wider text-[var(--muted)]">{icon}{label}<span className="font-normal">({list.length})</span></div>
                {list.length === 0 && <div className="py-1 text-[var(--muted)]">None in the current graph</div>}
                {list.map(({ n, e }) => {
                  const NIcon = KIND_ICON[n.kind];
                  return (
                    <button key={e.id} type="button" onClick={() => onFocus(n.id)} className="flex w-full cursor-pointer items-center gap-2.5 rounded-md px-1.5 py-1.5 text-left hover:bg-[var(--hover)]">
                      <IconTile icon={<NIcon />} hue={TYPE_HUE[n.kind]} size="sm" />
                      <span className="min-w-0 flex-1"><span className="block truncate font-medium">{n.name}</span><span className="block truncate text-[12px] text-[var(--muted)]">{n.schema ?? n.fqn}</span></span>
                      <span className="flex shrink-0 gap-1">{e.kinds.map((k) => <Badge key={k}>{k}</Badge>)}</span>
                    </button>
                  );
                })}
              </div>
            ))}
          </div>
        )}
      </div>
    </aside>
  );
}
