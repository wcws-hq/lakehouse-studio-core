// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CircleAlert, CircleDollarSign, Cpu, ListChecks, Search, Users } from "lucide-react";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import { Badge, EmptyState, Table, type Column } from "@/components/shell";
import { StatCard } from "./StatCard";
import type { Workspace, WorkspaceUsageDetail } from "./WorkspaceApi";
import { figure } from "./WorkspaceBits";

const money = (v: number | null | undefined) => (v == null ? "Not recorded" : `$${v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);

type Warehouse = WorkspaceUsageDetail["warehouses"][number];

const columns: Column<Warehouse>[] = [
  { key: "name", header: "Warehouse", width: "32%", cell: (w) => <span className="font-medium" title={w.name}>{w.name}</span> },
  { key: "size", header: "Size", width: "14%", cell: (w) => w.size ?? "-" },
  { key: "state", header: "State", width: "16%", cell: (w) => (w.state ? <Badge tone={w.state.toLowerCase() === "running" ? "ok" : "neutral"} dot>{w.state}</Badge> : "-") },
  { key: "hours", header: "Hours", width: "16%", align: "right", cell: (w) => <span className="tabular-nums">{figure(w.hours, 1)}</span> },
  { key: "cost", header: "Estimated cost", align: "right", cell: (w) => <span className="tabular-nums">{money(w.estimated_cost)}</span> },
];

/** Usage tab: what this workspace used over the last 30 days, from the account usage report. */
export function WorkspaceUsage({ workspace }: { workspace: Workspace }) {
  const { data, error, reload } = useFetch<WorkspaceUsageDetail>(`/api/account/usage/workspaces/${encodeURIComponent(workspace.slug)}?days=30`);
  if (error) return <ErrorBanner onRetry={reload}>{error}</ErrorBanner>;
  return (
    <div className="max-w-[1000px]">
      <p className="mb-4 text-[var(--muted)]">Last 30 days. Costs are estimates in US dollars from the account&apos;s rates; see Usage and cost for the full report.</p>
      <div className="grid grid-cols-2 gap-3 xl:grid-cols-3">
        <StatCard label="Queries" icon={<Search />} hue="blue" value={data ? figure(data.queries) : null} />
        <StatCard label="Failed queries" icon={<CircleAlert />} hue="rose" value={data ? figure(data.failed_queries) : null} />
        <StatCard label="Active users" icon={<Users />} hue="violet" value={data ? figure(data.users) : null} />
        <StatCard label="Job runs" icon={<ListChecks />} hue="amber" value={data ? figure(data.job_runs) : null} />
        <StatCard label="Compute hours" icon={<Cpu />} hue="cyan" value={data ? figure(data.compute_hours_30d, 1) : null} />
        <StatCard label="Estimated cost" icon={<CircleDollarSign />} hue="emerald" value={data ? money(data.estimated_cost) : null} />
      </div>
      {data && data.unavailable.length > 0 && <p className="mt-4 text-[var(--muted)]">Not available for this workspace: {data.unavailable.join(", ")}.</p>}
      {data?.notes.map((n) => <p key={n} className="mt-2 text-[var(--muted)]">{n}</p>)}
      <h3 className="mb-2 mt-8 text-[16px] font-semibold tracking-[-0.01em]">Warehouses</h3>
      <Table<Warehouse> className="@container @max-[640px]:[&_:is(th,td,col):nth-child(3)]:hidden" columns={columns} rows={data?.warehouses ?? []} rowKey={(w) => w.id} loading={!data}
        empty={<EmptyState compact art="data" title="No warehouse usage recorded" description="No SQL warehouse ran in this workspace during the period." />} />
    </div>
  );
}
