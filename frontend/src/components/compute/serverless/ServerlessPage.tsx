// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { MoreHorizontal, Plus } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, IconButton, Menu, Table, toast, type Column } from "@/components/shell";
import { useHasPermission } from "@/components/auth/session";
import DeletePoolDialog from "./DeletePoolDialog";
import { kindLabel, NEEDS_MANAGE, spendText } from "./format";
import Notice from "../Notice";
import PoolDialog from "./PoolDialog";
import { PoolStateBadge } from "./StateBadge";
import type { Meta, Pool } from "./types";
import { useLoad } from "./useLoad";

export default function ServerlessPage() {
  const router = useRouter();
  const meta = useLoad<Meta>("/api/serverless/meta");
  const pools = useLoad<Pool[]>("/api/serverless/pools", (d) => (d?.some((p) => p.state === "INIT") ? 5000 : 15000));
  const [dialog, setDialog] = useState<{ pool?: Pool } | null>(null);
  const [deleting, setDeleting] = useState<Pool | null>(null);
  const rows = pools.data ?? [];
  const canManage = useHasPermission("engines.manage");

  const start = async (p: Pool) => {
    try {
      await api(`/api/serverless/pools/${p.id}/start`, { method: "POST" });
      toast.success(`Starting ${p.name}`);
    } catch (e) {
      toast.error(e);
    }
    pools.reload();
  };

  const columns: Column<Pool>[] = [
    { key: "name", header: "Name", width: "160px", cell: (p) => <Link href={`/compute/serverless/${p.id}`} className="text-[var(--link)] hover:underline">{p.name}</Link> },
    { key: "kind", header: "Type", width: "120px", cell: (p) => kindLabel(meta.data?.kinds, p.kind) },
    { key: "connection", header: "Connection", width: "130px", cell: (p) => p.connection_missing ? <Badge tone="err">Connection deleted</Badge> : p.connection_name ?? <span className="text-[var(--muted)]">None</span> },
    { key: "state", header: "State", width: "150px", cell: (p) => <PoolStateBadge pool={p} /> },
    { key: "clusters", header: "Clusters up", width: "100px", cell: (p) => `${p.up}/${p.clusters}` },
    { key: "idle", header: "Idle time", width: "90px", cell: (p) => `${p.config.idle_minutes} min` },
    { key: "workers", header: "Max workers", width: "110px", cell: (p) => p.config.max_workers },
    { key: "spend", header: "Spent today", width: "190px", cell: (p) => (
      <span className="inline-flex items-center gap-2">{spendText(p)}{p.guard_blocking && <Badge tone="warn">Limit reached</Badge>}</span>
    ) },
    { key: "by", header: "Created by", width: "170px", cell: (p) => p.created_by },
    { key: "actions", className: "sticky right-0 bg-[var(--bg)] shadow-[-14px_0_12px_-8px_var(--bg)]", header: <span className="sr-only">Actions</span>, width: "56px", align: "right", cell: (p) => (
      <Menu align="end" trigger={<IconButton label={`Actions for ${p.name}`} icon={<MoreHorizontal />} size="sm" tooltip={false} />}
        items={[
          { label: "Open", href: `/compute/serverless/${p.id}` },
          ...(canManage ? [
            { label: "Start", onSelect: () => start(p) },
            { label: "Edit", onSelect: () => { meta.reload(); setDialog({ pool: p }); } },
            { type: "separator" as const },
            { label: "Delete", danger: true, onSelect: () => setDeleting(p) },
          ] : []),
        ]} />
    ) },
  ];

  const create = () => { meta.reload(); setDialog({}); };
  const createButton = <Button variant="primary" icon={<Plus />} onClick={create} disabled={!meta.data || !canManage} title={canManage ? undefined : NEEDS_MANAGE}>Create pool</Button>;

  return (
    <div className="flex flex-col gap-4">
      {meta.data && !meta.data.skypilot.installed && (
        <Notice tone="warn">SkyPilot is not installed on the server, so cloud pools cannot start clusters. Local worker and SSH host pools still work.</Notice>
      )}
      {meta.error && <Notice>Could not load pool types: {meta.error}</Notice>}
      <div className="flex items-center justify-between gap-3">
        <span className="text-[var(--muted)]">{pools.data ? `${rows.length} ${rows.length === 1 ? "pool" : "pools"}` : ""}</span>
        {createButton}
      </div>
      <Table columns={columns} rows={rows} rowKey={(p) => p.id} loading={!pools.data && !pools.error} error={pools.error}
        empty={<EmptyState title="No serverless pools yet"
          description="A serverless pool starts workers when work arrives, reuses a warm worker while it is busy and scales to zero when idle. SQL, shell, Python and dbt runs can target a pool."
          action={createButton} />} />
      {meta.data && meta.data.unsupported.length > 0 && (
        <p className="text-[12px] text-[var(--muted)]">
          Not available as pool types. {meta.data.unsupported.map((u) => `${u.label}: ${u.reason}`).join(" ")}
        </p>
      )}
      {dialog && meta.data && (
        <PoolDialog meta={meta.data} pool={dialog.pool} onClose={() => setDialog(null)}
          onSaved={(p) => { setDialog(null); if (dialog.pool) pools.reload(); else router.push(`/compute/serverless/${p.id}`); }} />
      )}
      {deleting && <DeletePoolDialog pool={deleting} onClose={() => setDeleting(null)} onDeleted={pools.reload} />}
    </div>
  );
}
