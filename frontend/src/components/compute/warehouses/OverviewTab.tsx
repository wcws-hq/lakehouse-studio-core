// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Activity, Layers, Timer, Zap } from "lucide-react";
import { Badge } from "@/components/shell";
import Notice from "../Notice";
import { Panel, Person, Rows, StatCard, WarehouseType } from "../ui";
import { fmtStamp, type WhDetail } from "./model";

export default function OverviewTab({ w }: { w: WhDetail }) {
  const tags = Object.entries(w.tags);
  return (
    <div className="flex flex-col gap-4 pt-4">
      {w.last_error && <Notice>Last start failed: {w.last_error}</Notice>}
      <div className="grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-3">
        <StatCard icon={<Activity />} hue="emerald" label="Running queries" value={`${w.active_queries} / ${w.max_queries}`} hint={w.queued_queries > 0 ? `${w.queued_queries} queued` : undefined} />
        <StatCard icon={<Layers />} hue="violet" label="Active clusters" value={`${w.active_clusters} of ${w.max_clusters}`} />
        <StatCard icon={<Zap />} hue="amber" label="Cluster size" value={w.size} hint={`${w.dbu || 0} DBU running`} />
        <StatCard icon={<Timer />} hue="cyan" label="Auto stop" value={w.auto_stop_minutes ? `${w.auto_stop_minutes} min` : "Off"} hint={w.auto_stop_minutes ? "of inactivity" : "Runs until stopped"} />
      </div>
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Panel title="Configuration">
          <Rows rows={[
            ["Name", <span key="n">{w.name} <span className="mono text-[12px] text-[var(--muted)]">{w.id}</span></span>],
            ["Engine", <Link key="e" href="/engines" className="text-[var(--link)] hover:underline">{w.engine}</Link>],
            ["Type", <WarehouseType key="t" type={w.type} />],
            ["Scaling", <span key="s" className="tnum">Min {w.min_clusters}, max {w.max_clusters}, active {w.active_clusters}</span>],
            ["Tags", tags.length ? <span key="g" className="flex flex-wrap gap-1.5">{tags.map(([k, v]) => <Badge key={k}>{k}{v && `: ${v}`}</Badge>)}</span> : <span key="g" className="text-[var(--muted)]">None</span>],
          ]} />
        </Panel>
        <Panel title="Activity">
          <Rows rows={[
            ["Created by", <Person key="p" name={w.created_by} />],
            ["Created", fmtStamp(w.created_at)],
            ["Last started", fmtStamp(w.started_at)],
            ["Last query", fmtStamp(w.last_active_at)],
            ["Queries run", `${w.stats.total} (${w.stats.failed} failed)`],
          ]} />
        </Panel>
      </div>
    </div>
  );
}
