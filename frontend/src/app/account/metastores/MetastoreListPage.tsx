// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { Database, MoreHorizontal, Play, Plus, Square, Trash2 } from "lucide-react";
import { Page } from "@/components/admin/SettingsShell";
import { ErrorBanner, fmtTime } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconButton, Menu, Table, toast, type Column, type MenuEntry } from "@/components/shell";
import { METASTORE_BUSY, MetastoreStatus } from "@/components/account/MetastoreBits";
import { MetastoreCreateDialog } from "@/components/account/MetastoreCreateDialog";
import { MetastoreDeleteDialog } from "@/components/account/MetastoreDeleteDialog";
import { MetastoreStopDialog } from "@/components/account/MetastoreStopDialog";
import { startMetastore, stopMetastore, useMetastores, type Metastore } from "@/components/account/MetastoreApi";

type Dialog = { kind: "create" } | { kind: "delete" | "stop"; metastore: Metastore };

export default function MetastoreListPage() {
  const { items, error, reload } = useMetastores();
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  async function run(id: string, action: () => Promise<unknown>, done: string) {
    setBusy(id);
    try {
      await action();
      toast.success(done);
      reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(null);
    }
  }

  function menu(m: Metastore): MenuEntry[] {
    return [{ label: "Delete", icon: <Trash2 />, danger: true, disabled: m.workspaces.length > 0,
      description: m.workspaces.length > 0 ? "Detach its workspaces first" : undefined, onSelect: () => setDialog({ kind: "delete", metastore: m }) }];
  }

  const columns: Column<Metastore>[] = [
    { key: "name", header: "Name", cell: (m) => (
      <div className="min-w-0">
        <Link href={`/account/metastores/${m.id}`} className="block truncate font-medium text-[var(--accent-text)] hover:underline" title={m.comment || m.name}>{m.name}</Link>
        <div className="truncate text-[12px] leading-4 text-[var(--muted)]">{m.region} · <span className="mono">port {m.port}</span></div>
      </div>
    ) },
    { key: "state", header: "State", width: "112px", cell: (m) => <MetastoreStatus metastore={m} /> },
    { key: "workspaces", header: "Workspaces", cell: (m) => (m.workspaces.length
      ? <span className="flex min-w-0 gap-1 overflow-hidden" title={m.workspaces.map((w) => w.name).join(", ")}>{m.workspaces.map((w) => <Badge key={w.slug} tone="info">{w.name}</Badge>)}</span>
      : <span className="text-[var(--muted)]">None</span>) },
    { key: "catalogs", header: "Catalogs", width: "104px", cell: (m) => (m.catalog_count === null ? <span className="text-[var(--muted)]">Not running</span> : <span className="tabular-nums">{m.catalog_count}</span>) },
    { key: "owner", header: "Owner", cell: (m) => <span className="block truncate" title={m.owner}>{m.owner || <span className="text-[var(--muted)]">Unknown</span>}</span> },
    { key: "created", header: "Created", width: "100px", cell: (m) => <span title={fmtTime(m.created_at)}>{new Date(m.created_at).toLocaleDateString()}</span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "124px", align: "right", cell: (m) => (
      <div className="flex items-center justify-end gap-1">
        {m.state === "running"
          ? <Button size="sm" icon={<Square />} disabled={busy === m.id} onClick={() => (m.workspaces.length ? setDialog({ kind: "stop", metastore: m }) : void run(m.id, () => stopMetastore(m.id), `Metastore ${m.name} stopped`))}>Stop</Button>
          : <Button size="sm" icon={<Play />} disabled={busy === m.id || METASTORE_BUSY.includes(m.state)} onClick={() => void run(m.id, () => startMetastore(m.id), `Starting ${m.name}`)}>Start</Button>}
        <Menu align="end" items={menu(m)} disabled={busy === m.id} trigger={<IconButton label={`More actions for ${m.name}`} icon={<MoreHorizontal />} />} />
      </div>
    ) },
  ];

  return (
    <Page title="Metastores" icon={<Database />} iconHue="cyan"
      description="A metastore is a Unity Catalog server shared by workspaces. Workspaces attached to the same metastore see the same catalogs, tables and permissions."
      right={<Button variant="primary" icon={<Plus />} disabled={!items} onClick={() => setDialog({ kind: "create" })}>Create metastore</Button>}>
      {error && <ErrorBanner onRetry={reload}>{error}</ErrorBanner>}
      <Table<Metastore> className="@container @max-[820px]:[&_:is(th,td,col):nth-child(n+4):nth-child(-n+6)]:hidden" columns={columns} rows={items ?? []} rowKey={(m) => m.id} loading={!items && !error}
        empty={error ? null : <EmptyState art="data" title="There are no metastores yet" description="Create one to share catalogs, tables and permissions between workspaces."
          action={<Button variant="primary" icon={<Plus />} onClick={() => setDialog({ kind: "create" })}>Create metastore</Button>} />} />
      {dialog?.kind === "create" && items && <MetastoreCreateDialog existing={items} onClose={() => setDialog(null)} onCreated={reload} />}
      {dialog?.kind === "stop" && <MetastoreStopDialog metastore={dialog.metastore} onClose={() => setDialog(null)} onStopped={reload} />}
      {dialog?.kind === "delete" && <MetastoreDeleteDialog metastore={dialog.metastore} onClose={() => setDialog(null)} onDeleted={reload} />}
    </Page>
  );
}
