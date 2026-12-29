// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { MoreHorizontal } from "lucide-react";
import { api } from "@/app/lib";
import { EmptyState, IconButton, Menu, Table, toast, type Column } from "@/components/shell";
import { useHasPermission } from "@/components/auth/session";
import ConfirmDialog from "../ConfirmDialog";
import { ago, money } from "./format";
import { ClusterStateBadge } from "./StateBadge";
import type { Cluster, Pool } from "./types";
import { useLoad } from "./useLoad";

type Pending = { cluster: Cluster; action: "stop" | "down" };

export default function ClustersTab({ pool, interval, onChanged, onOpenRun }: { pool: Pool; interval: number; onChanged: () => void; onOpenRun: (id: number) => void }) {
  const [showDown, setShowDown] = useState(false);
  const clusters = useLoad<Cluster[]>(`/api/serverless/pools/${pool.id}/clusters?include_down=${showDown}`, interval);
  const [pending, setPending] = useState<Pending | null>(null);
  const canManage = useHasPermission("engines.manage");

  const busy = (c: Cluster) => {
    if (c.busy === "provisioning") return "Provisioning";
    if (c.busy === "stopping") return "Stopping";
    if (c.busy?.startsWith("run:")) {
      const id = Number(c.busy.slice(4));
      return <button type="button" className="text-[var(--link)] hover:underline" onClick={() => onOpenRun(id)}>Run #{id}</button>;
    }
    return <span className="text-[var(--muted)]">{c.state === "UP" ? "Idle" : "None"}</span>;
  };

  const columns: Column<Cluster>[] = [
    { key: "name", header: "Name", width: "16%", cell: (c) => c.name },
    { key: "state", header: "State", width: "11%", cell: (c) => <ClusterStateBadge state={c.state} /> },
    { key: "instance", header: "Instance", width: "13%", cell: (c) => c.instance ?? <span className="text-[var(--muted)]">None</span> },
    { key: "busy", header: "Busy", width: "11%", cell: busy },
    { key: "used", header: "Last used", width: "13%", cell: (c) => ago(c.last_activity_at) },
    { key: "cost", header: "Uptime cost", width: "10%", cell: (c) => money(c.spent) },
    { key: "detail", header: "Detail", cell: (c) => <span title={c.detail ?? undefined} className={c.state === "FAILED" ? "text-[var(--err)]" : "text-[var(--muted)]"}>{c.detail}</span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "56px", align: "right", cell: (c) => (
      <Menu align="end" trigger={<IconButton label={`Actions for ${c.name}`} icon={<MoreHorizontal />} size="sm" tooltip={false} />}
        items={[
          { label: "Stop", disabled: !canManage || (c.state !== "UP" && c.state !== "INIT"), onSelect: () => setPending({ cluster: c, action: "stop" }) },
          { label: "Delete", danger: true, disabled: !canManage || c.state === "DOWN", onSelect: () => setPending({ cluster: c, action: "down" }) },
        ]} />
    ) },
  ];

  const refresh = () => { clusters.reload(); onChanged(); };
  const force = (pending?.cluster.active_runs ?? 0) > 0;

  return (
    <div className="flex flex-col gap-3 pt-3">
      <label className="flex w-fit items-center gap-2">
        <input type="checkbox" checked={showDown} onChange={(e) => setShowDown(e.target.checked)} className="size-4 accent-[var(--accent)]" />
        Show deleted clusters
      </label>
      <Table columns={columns} rows={clusters.data ?? []} rowKey={(c) => c.id} loading={!clusters.data && !clusters.error} error={clusters.error}
        empty={<EmptyState compact title={showDown ? "No clusters have been created" : "No clusters"}
          description="A worker cluster is created when a run arrives or when you start the pool. Pools scale to zero when idle." />} />
      {pending && (
        <ConfirmDialog danger={pending.action === "down" || force} onClose={() => setPending(null)}
          title={pending.action === "stop" ? "Stop cluster" : "Delete cluster"}
          confirmLabel={force ? (pending.action === "stop" ? "Cancel runs and stop" : "Cancel runs and delete") : pending.action === "stop" ? "Stop" : "Delete"}
          onConfirm={async () => { await api(`/api/serverless/clusters/${pending.cluster.id}/${pending.action}`, { method: "POST", body: JSON.stringify({ force }) }); toast.success(pending.action === "stop" ? "Cluster stopped" : "Cluster deleted", { description: pending.cluster.name }); refresh(); }}>
          {pending.action === "stop"
            ? <>Stop <b>{pending.cluster.name}</b>? Its disk is kept and it restarts warm when work arrives.</>
            : <>Delete <b>{pending.cluster.name}</b>? The cluster and its disk are removed. The next run starts a new cluster.</>}
          {force && <> {pending.cluster.active_runs} {pending.cluster.active_runs === 1 ? "run is" : "runs are"} using it and will be cancelled.</>}
        </ConfirmDialog>
      )}
    </div>
  );
}
