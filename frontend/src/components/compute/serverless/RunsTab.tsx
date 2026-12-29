// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Badge, EmptyState, Table, type Column } from "@/components/shell";
import { duration, stamp } from "./format";
import { RunStatusBadge } from "./StateBadge";
import type { Pool, Run } from "./types";
import { useLoad } from "./useLoad";

export default function RunsTab({ pool, interval, onOpenRun }: { pool: Pool; interval: number; onOpenRun: (id: number) => void }) {
  const runs = useLoad<Run[]>(`/api/serverless/pools/${pool.id}/runs?limit=50`, interval);

  const columns: Column<Run>[] = [
    { key: "id", header: "Run", width: "6%", cell: (r) => `#${r.id}` },
    { key: "status", header: "Status", width: "11%", cell: (r) => <RunStatusBadge status={r.status} /> },
    { key: "kind", header: "Type", width: "8%", cell: (r) => r.kind },
    { key: "label", header: "Label", cell: (r) => <span title={r.error ?? undefined}>{r.label}</span> },
    { key: "cold", header: "Cold start", width: "11%", cell: (r) => r.cold_start ? <Badge tone="info">Cold start</Badge> : <span className="text-[var(--muted)]">{r.started_at ? "Warm" : ""}</span> },
    { key: "queued", header: "Queued", width: "14%", cell: (r) => stamp(r.queued_at) },
    { key: "started", header: "Started", width: "14%", cell: (r) => stamp(r.started_at) },
    { key: "duration", header: "Duration", width: "9%", cell: (r) => duration(r.started_at, r.ended_at) },
    { key: "actor", header: "Actor", width: "14%", cell: (r) => r.actor },
  ];

  return (
    <div className="pt-3">
      <Table columns={columns} rows={runs.data ?? []} rowKey={(r) => String(r.id)} onRowClick={(r) => onOpenRun(r.id)}
        loading={!runs.data && !runs.error} error={runs.error}
        empty={<EmptyState compact title="No runs yet" description="Runs from this page, jobs and SQL warehouses that use this pool appear here with their log." />} />
    </div>
  );
}
