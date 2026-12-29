// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { ArrowUpRight, Building2, Copy, CopyPlus, MoreHorizontal, Pause, Play, Plus, Trash2 } from "lucide-react";
import { Page } from "@/components/admin/SettingsShell";
import { ErrorBanner, fmtTime, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconButton, Menu, Table, toast, copyText, type Column, type MenuEntry } from "@/components/shell";
import { EnvDot } from "@/components/env/EnvDot";
import { useEnvironment } from "@/components/env/envStore";
import { openWorkspace, setSuspended, useWorkspaces, type UsageSummary, type Workspace } from "@/components/account/WorkspaceApi";
import { figure, WorkspaceStatus } from "@/components/account/WorkspaceBits";
import { WorkspaceCreateDialog } from "@/components/account/WorkspaceCreateDialog";
import { WorkspaceDeleteDialog } from "@/components/account/WorkspaceDeleteDialog";
import { WorkspaceSuspendDialog } from "@/components/account/WorkspaceSuspendDialog";
import { LearnMore } from "@/components/help/LearnMore";

type Dialog = { kind: "create" } | { kind: "clone" | "delete" | "suspend"; workspace: Workspace };

export default function WorkspaceListPage() {
  const { items, error, reload } = useWorkspaces();
  const usage = useFetch<UsageSummary>("/api/account/usage/summary?days=30");
  const { refresh } = useEnvironment();
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  async function run(slug: string, action: () => Promise<unknown>) {
    setBusy(slug);
    try {
      await action();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(null);
    }
  }

  const resume = (w: Workspace) => run(w.slug, async () => {
    await setSuspended(w.slug, false);
    toast.success(`Workspace ${w.name} resumed`);
    void refresh();
    reload();
  });

  function menu(w: Workspace): MenuEntry[] {
    return [
      w.suspended ? { label: "Resume", icon: <Play />, onSelect: () => void resume(w) } : { label: "Suspend", icon: <Pause />, disabled: w.is_default,
        description: w.is_default ? "The default workspace cannot be suspended" : undefined, onSelect: () => setDialog({ kind: "suspend", workspace: w }) },
      { label: "Clone", icon: <CopyPlus />, onSelect: () => setDialog({ kind: "clone", workspace: w }) },
      { type: "separator" },
      { label: "Delete", icon: <Trash2 />, danger: true, disabled: w.is_default, description: w.is_default ? "The default workspace cannot be deleted" : undefined,
        onSelect: () => setDialog({ kind: "delete", workspace: w }) },
    ];
  }

  const columns: Column<Workspace>[] = [
    { key: "name", header: "Workspace", cell: (w) => (
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <Link href={`/account/workspaces/${w.slug}`} className="inline-flex min-w-0 items-center gap-2 font-medium text-[var(--accent-text)] hover:underline" title={w.description || w.name}>
            <EnvDot color={w.color} /><span className="truncate">{w.name}</span>
          </Link>
          {w.is_default && <Badge tone="info">Default</Badge>}
          {w.protected && <Badge tone="err">Protected</Badge>}
          {w.restrict_access && <Badge tone="violet">Assigned only</Badge>}
        </div>
        <div className="truncate text-[12px] leading-4 text-[var(--muted)]"><span className="mono">{w.slug}</span> · {w.region}{w.label && ` · ${w.label}`}</div>
      </div>
    ) },
    { key: "status", header: "Status", width: "112px", cell: (w) => <WorkspaceStatus workspace={w} /> },
    { key: "url", header: "URL", cell: (w) => (
      <span className="flex items-center gap-1">
        <span className="mono min-w-0 flex-1 truncate text-[12px]" title={w.url}>{w.url.replace(/^https?:\/\//, "")}</span>
        <IconButton label={`Copy the URL of ${w.name}`} icon={<Copy />} size="sm" onClick={() => void copyText(w.url, "URL")} />
      </span>
    ) },
    { key: "created", header: "Created", width: "124px", cell: (w) => (
      <div className="min-w-0" title={fmtTime(w.created_at)}>
        <div className="truncate">{new Date(w.created_at).toLocaleDateString()}</div>
        <div className="truncate text-[12px] leading-4 text-[var(--muted)]" title="Owner">{w.owner || "Unknown owner"}</div>
      </div>
    ) },
    { key: "members", header: "Members", width: "88px", align: "right", cell: (w) => <span className="tabular-nums">{w.member_count}</span> },
    { key: "queries", header: "Queries (30d)", width: "112px", align: "right", cell: (w) => {
      const u = usage.data?.items.find((x) => x.slug === w.slug);
      if (usage.error) return <span className="text-[var(--muted)]" title={usage.error}>Unavailable</span>;
      if (!usage.data) return "";
      return u ? <span className="tabular-nums">{figure(u.queries_30d)}</span> : <span className="text-[var(--muted)]">Not recorded</span>;
    } },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "124px", align: "right", cell: (w) => (
      <div className="flex items-center justify-end gap-1">
        <Button size="sm" icon={<ArrowUpRight />} disabled={busy === w.slug || w.suspended} title={w.suspended ? "Resume the workspace to open it" : undefined} onClick={() => void run(w.slug, () => openWorkspace(w.slug))}>Open</Button>
        <Menu align="end" items={menu(w)} disabled={busy === w.slug} trigger={<IconButton label={`More actions for ${w.name}`} icon={<MoreHorizontal />} />} />
      </div>
    ) },
  ];

  return (
    <Page title="Workspaces" icon={<Building2 />} iconHue="blue"
      description={<>A workspace is a separate copy of the data, notebooks and settings, such as dev and prod. Create, suspend and delete them here. <LearnMore doc="account-console" anchor="workspaces" /></>}
      right={<Button variant="primary" icon={<Plus />} disabled={!items} onClick={() => setDialog({ kind: "create" })}>Create workspace</Button>}>
      {error && <ErrorBanner onRetry={reload}>{error}</ErrorBanner>}
      <Table<Workspace> className="@container @max-[820px]:[&_:is(th,td,col):nth-child(n+3):nth-child(-n+5)]:hidden" columns={columns} rows={items ?? []} rowKey={(w) => w.slug} loading={!items && !error}
        empty={error ? null : <EmptyState art="folder" title="There are no workspaces yet" description="Create a workspace to give a team its own data, notebooks and settings."
          action={<Button variant="primary" icon={<Plus />} onClick={() => setDialog({ kind: "create" })}>Create workspace</Button>} />} />
      {dialog?.kind === "create" && items && <WorkspaceCreateDialog workspaces={items} onClose={() => setDialog(null)} onCreated={reload} />}
      {dialog?.kind === "clone" && items && <WorkspaceCreateDialog workspaces={items} cloneFrom={dialog.workspace} onClose={() => setDialog(null)} onCreated={reload} />}
      {dialog?.kind === "suspend" && <WorkspaceSuspendDialog workspace={dialog.workspace} onClose={() => setDialog(null)} onDone={reload} />}
      {dialog?.kind === "delete" && <WorkspaceDeleteDialog workspace={dialog.workspace} onClose={() => setDialog(null)} onDeleted={reload} />}
    </Page>
  );
}
