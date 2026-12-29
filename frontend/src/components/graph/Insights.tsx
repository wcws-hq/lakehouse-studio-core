// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Boxes, Network, Waypoints } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";
import { EmptyState, IconTile, Select, Skeleton } from "@/components/shell";
import { Communities, Duplicates } from "./InsightGroups";
import { AssetIssues, ImportantAssets } from "./InsightLists";
import type { Insights as InsightsData } from "./types";
import { useGraphVersion } from "./useGraph";

const DAY_OPTIONS = [30, 90, 180, 365].map((d) => ({ value: String(d), label: `Stale after ${d} days` }));

export default function Insights() {
  const version = useGraphVersion();
  const [days, setDays] = useState("90");
  const [data, setData] = useState<InsightsData | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let live = true;
    api<InsightsData>(`/api/graph/insights?days=${days}`).then((r) => { if (live) { setData(r); setFailed(false); } }).catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [days, version]);

  if (failed && !data) return <EmptyState title="Insights are unavailable" description="They could not be loaded. Press Refresh at the top of the page and try again." />;
  if (!data) return <div className="space-y-4 p-4"><Skeleton className="h-14 w-full" /><Skeleton className="h-64 w-full" /><Skeleton className="h-64 w-full" /></div>;
  if (data.facets.nodes === 0) return <EmptyState icon={<Network />} title="The graph has not been built yet" description="Press Refresh at the top of the page to read your tables, queries, dashboards and jobs into the graph." />;

  const stats = [{ label: "Entities", value: data.facets.nodes, icon: <Network />, hue: "blue" as const }, { label: "Relationships", value: data.facets.edges, icon: <Waypoints />, hue: "violet" as const },
    { label: "Communities", value: data.communities.count, icon: <Boxes />, hue: "emerald" as const }];
  return (
    <div className="space-y-4 p-4">
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex flex-1 flex-wrap gap-3">
          {stats.map((s) => (
            <div key={s.label} className="flex min-w-[170px] items-center gap-3 rounded-xl border border-[var(--divider)] bg-[var(--panel)] px-4 py-2.5 shadow-[var(--panel-glow)]">
              <IconTile icon={s.icon} hue={s.hue} size="md" />
              <div>
                <div className="text-[20px] font-semibold leading-6 tabular-nums">{s.value.toLocaleString()}</div>
                <div className="text-[12px] text-[var(--muted)]">{s.label}</div>
              </div>
            </div>
          ))}
        </div>
        <Select aria-label="Staleness window" value={days} onChange={setDays} options={DAY_OPTIONS} className="!min-w-[190px]" />
      </div>
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <ImportantAssets items={data.important} />
        <AssetIssues title="Orphaned assets" description="Assets not connected to any lineage, reader or consumer." empty="No orphaned assets. Everything is connected." items={data.orphans} />
        <AssetIssues title="Stale assets" description={`Changed more than ${data.stale_days} days ago and not used since.`} empty="No stale assets." items={data.stale} showChanged />
        <Duplicates items={data.duplicates} />
      </div>
      <Communities data={data.communities} />
    </div>
  );
}
