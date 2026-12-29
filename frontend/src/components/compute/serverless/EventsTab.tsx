// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Badge, EmptyState, Skeleton, type BadgeTone } from "@/components/shell";
import { stamp } from "./format";
import type { Pool, PoolEvent } from "./types";
import { useLoad } from "./useLoad";

function toneOf(kind: string): BadgeTone {
  if (kind === "cluster.ready" || kind === "cluster.warm_reuse") return "ok";
  if (kind === "cluster.failed" || kind.startsWith("guard.")) return "err";
  if (["cluster.idle_stop", "cluster.idle_down", "cluster.stopped", "cluster.stop", "cluster.down"].includes(kind)) return "warn";
  if (["cluster.cold_start", "cluster.restart", "run.started", "run.finished"].includes(kind)) return "info";
  return "neutral";
}

export default function EventsTab({ pool, interval }: { pool: Pool; interval: number }) {
  const events = useLoad<PoolEvent[]>(`/api/serverless/pools/${pool.id}/events?limit=100`, interval);
  if (events.error) return <div className="pt-4 text-[var(--err)]">{events.error}</div>;
  if (!events.data) return <div role="status" aria-label="Loading" className="flex flex-col gap-3 pt-4">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-5 w-full" />)}</div>;
  if (events.data.length === 0) return <EmptyState compact title="No events yet" description="Cluster starts, idle stops, runs and cost guard decisions are recorded here." />;
  return (
    <ol className="flex flex-col pt-2">
      {events.data.map((e) => (
        <li key={e.id} className="flex items-baseline gap-3 border-b border-[var(--divider)] py-2">
          <time dateTime={e.ts} className="w-[150px] shrink-0 text-[var(--muted)]">{stamp(e.ts)}</time>
          <span className="w-[150px] shrink-0"><Badge tone={toneOf(e.kind)}>{e.kind}</Badge></span>
          <span className="min-w-0 flex-1 break-words">{e.message}</span>
        </li>
      ))}
    </ol>
  );
}
