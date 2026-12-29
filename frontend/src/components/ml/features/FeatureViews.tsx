// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Layers, MoreVertical, Plus, RefreshCw } from "lucide-react";
import { api } from "@/app/lib";
import { useCanChange } from "@/components/auth/session";
import { formatDate, timeAgo } from "@/components/workspace/ui";
import { Badge, Button, EmptyState, IconButton, IconTile, Menu, Table, toast, type Column } from "@/components/shell";
import { ConfirmDialog, useFeatureStoreBlock } from "../ui";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { ttlLabel, type FView } from "./shared";
import { CreateViewDialog } from "./CreateViewDialog";
import { useMaterialize } from "./Materialize";

const viewHref = (name: string) => `/features/views/${encodeURIComponent(name)}`;

export function FeatureViewsTab({ views, reload }: { views: FView[]; reload: () => void }) {
  const router = useRouter();
  const blocked = useFeatureStoreBlock(); // creating, materializing and deleting a view run Feast: refused (403) without code.execute and catalog.write, and to a read-only role
  const canChange = blocked === undefined;
  const canEdit = useCanChange(); // sharing a view is an access list change: only a read-only role cannot
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<FView | null>(null);
  const [sharing, setSharing] = useState<FView | null>(null);
  const mat = useMaterialize(reload);

  const columns: Column<FView>[] = [
    {
      key: "name", header: "Name", width: "230px",
      cell: (v) => (
        <Link href={viewHref(v.name)} onClick={(e) => e.stopPropagation()} title={v.name} className="flex min-w-0 items-center gap-2.5 font-medium hover:underline">
          <IconTile icon={<Layers />} hue="emerald" size="sm" /><span className="truncate">{v.name}</span>
        </Link>
      ),
    },
    { key: "entity", header: "Entity", width: "110px", cell: (v) => v.entity },
    { key: "source", header: "Source", width: "200px", cell: (v) => <span title={v.engine}>{v.schema_name}.{v.table_name} <span className="text-[var(--muted)]">({v.engine})</span></span> },
    { key: "features", header: "Features", width: "80px", cell: (v) => v.feature_columns.length },
    { key: "ts", header: "Timestamp column", width: "150px", cell: (v) => v.timestamp_column ?? <span className="text-[var(--muted)]">Set at export</span> },
    { key: "ttl", header: "TTL", width: "70px", cell: (v) => ttlLabel(v.ttl_days) },
    { key: "mat", header: "Last materialized", width: "140px", cell: (v) => (v.last_materialized_at ? <span title={formatDate(v.last_materialized_at)}>{timeAgo(v.last_materialized_at)}</span> : <Badge>Never</Badge>) },
    { key: "exp", header: "Source exported", width: "180px", cell: (v) => (v.exported_at ? <span title={formatDate(v.exported_at)}>{timeAgo(v.exported_at)} ({v.exported_rows ?? 0} rows)</span> : <span className="text-[var(--muted)]">-</span>) },
    { key: "online", header: "Online", width: "96px", cell: (v) => (v.online ? <Badge tone="ok" dot>Online</Badge> : <Badge>Offline</Badge>) },
    {
      key: "actions", header: <span className="sr-only">Actions</span>, width: "48px", align: "right",
      cell: (v) => (
        <span onClick={(e) => e.stopPropagation()}>
          <Menu align="end" trigger={<IconButton label={`Actions for ${v.name}`} icon={<MoreVertical />} size="sm" tooltip={false} />} items={[
            { label: "Open", onSelect: () => router.push(viewHref(v.name)) },
            ...(canChange ? [{ label: "Materialize", onSelect: () => mat.start([v.name]) }] : []),
            ...(canEdit ? [{ label: "Permissions", onSelect: () => setSharing(v) }] : []),
            ...(canChange ? [
              { type: "separator" as const },
              { label: "Delete", danger: true, onSelect: () => setDeleting(v) },
            ] : []),
          ]} />
        </span>
      ),
    },
  ];

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-center justify-end gap-2">
        <Button icon={<RefreshCw />} onClick={() => mat.start([])} loading={mat.busy} disabled={views.length === 0 || !canChange} title={blocked}>Materialize all</Button>
        <Button variant="primary" icon={<Plus />} disabled={!canChange} title={blocked} onClick={() => setCreating(true)}>Create feature view</Button>
      </div>
      <Table columns={columns} rows={views} rowKey={(v) => v.name} onRowClick={(v) => router.push(viewHref(v.name))}
        empty={<EmptyState art="data" title="No feature views yet"
          description="Create an entity, create a feature view from a warehouse table, materialize it into the online store, then look features up online or retrieve them historically."
          action={<Button variant="primary" icon={<Plus />} disabled={!canChange} title={blocked} onClick={() => setCreating(true)}>Create feature view</Button>} />} />
      {creating && <CreateViewDialog onClose={() => setCreating(false)} onCreated={() => { setCreating(false); reload(); }} />}
      {sharing && <ObjectAccessDialog open kind="feature-view" objectId={sharing.name} title={sharing.name} onClose={() => setSharing(null)} />}
      {deleting && (
        <ConfirmDialog title="Delete feature view?" confirmLabel="Delete" onCancel={() => setDeleting(null)}
          message={<>This removes <b className="text-[var(--text)]">{deleting.name}</b>, its exported data and its permissions, then re-applies the repository. This takes a few seconds.</>}
          onConfirm={async () => { await api(`/api/features/views/${encodeURIComponent(deleting.name)}`, { method: "DELETE" }); toast.success("Feature view deleted"); setDeleting(null); reload(); }} />
      )}
      {mat.dialog}
    </div>
  );
}
