// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Archive, Copy, Download, EllipsisVertical, FileUp, Pencil, Plus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/app/lib";
import { Toolbar } from "@/components/admin/SettingsShell";
import { ConfirmDialog, ErrorBanner, Pager, fmtTime, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconButton, Menu, Table, toast, type Column, type MenuEntry } from "@/components/shell";
import { downloadTemplate } from "./api";
import { useAiAccess } from "./access";
import { CloneDialog, ImportDialog, NewTemplateDialog } from "./TemplateDialogs";
import { CLASSIFICATION_LABEL, CLASSIFICATION_TONE, GOV_API, type Page, type TemplateRow } from "./types";

const PAGE_SIZE = 50;

export default function TemplatesTab() {
  const router = useRouter();
  const { canManage } = useAiAccess();
  const [page, setPage] = useState(0);
  const list = useFetch<Page<TemplateRow>>(`${GOV_API}/templates?limit=${PAGE_SIZE}&offset=${page * PAGE_SIZE}`);
  const [creating, setCreating] = useState(false);
  const [importing, setImporting] = useState(false);
  const [cloning, setCloning] = useState<TemplateRow | null>(null);
  const [archiving, setArchiving] = useState<TemplateRow | null>(null);
  const rows = list.data?.items ?? [];
  const total = list.data?.total ?? 0;

  async function exportYaml(t: TemplateRow) {
    try { await downloadTemplate(t.id); } catch (e) { toast.error(e); }
  }

  const menu = (t: TemplateRow): MenuEntry[] => [
    { label: canManage && !t.builtin ? "Edit" : "View", icon: <Pencil />, href: `/settings/ai-governance/templates/${t.id}` },
    ...(canManage ? [{ label: "Clone", icon: <Copy />, onSelect: () => setCloning(t) }] : []),
    { label: "Export YAML", icon: <Download />, onSelect: () => void exportYaml(t) },
    ...(canManage && !t.builtin ? [{ type: "separator" as const }, { label: "Archive", icon: <Archive />, danger: true, onSelect: () => setArchiving(t) }] : []),
  ];

  const columns: Column<TemplateRow>[] = [
    { key: "name", header: "Name", width: "27%", cell: (t) => (
      <span className="flex min-w-0 items-center gap-2">
        <span className="truncate font-semibold text-[var(--accent-text)]">{t.name}</span>
        {t.builtin && <Badge tone="violet">Built-in</Badge>}
      </span>
    ) },
    { key: "class", header: "Classification", width: "124px", cell: (t) => <Badge tone={CLASSIFICATION_TONE[t.classification]}>{CLASSIFICATION_LABEL[t.classification]}</Badge> },
    { key: "desc", header: "Description", cell: (t) => <span className="block truncate text-[var(--muted)]" title={t.description}>{t.description || "No description"}</span> },
    { key: "version", header: "Version", width: "76px", cell: (t) => <span className="tnum">v{t.current_version}</span> },
    { key: "use", header: "In use", width: "104px", cell: (t) => <span className="tnum" title="Workspace, spaces, agents and endpoints that use this template">{t.in_use === 0 ? "Not in use" : `${t.in_use} ${t.in_use === 1 ? "scope" : "scopes"}`}</span> },
    { key: "updated", header: "Updated", width: "176px", cell: (t) => <span className="text-[var(--muted)]" title={`By ${t.updated_by}`}>{fmtTime(t.updated_at)}</span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "48px", align: "right", cell: (t) => (
      <span onClick={(e) => e.stopPropagation()}>
        <Menu align="end" trigger={<IconButton size="sm" label={`Actions for ${t.name}`} icon={<EllipsisVertical />} />} items={menu(t)} />
      </span>
    ) },
  ];

  return (
    <div>
      {list.error && <ErrorBanner>{list.error}</ErrorBanner>}
      <Toolbar right={canManage ? <>
        <Button icon={<FileUp />} onClick={() => setImporting(true)}>Import YAML</Button>
        <Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>New template</Button>
      </> : undefined}>
        <span className="text-[13px] font-semibold">{list.data ? `${total} ${total === 1 ? "template" : "templates"}` : list.error ? "Templates could not be loaded" : "Loading templates"}</span>
      </Toolbar>
      <Table minWidth={900} columns={columns} rows={rows} rowKey={(t) => t.id} loading={!list.data && !list.error} onRowClick={(t) => router.push(`/settings/ai-governance/templates/${t.id}`)}
        empty={list.error ? <EmptyState compact art="list" title="The list could not be loaded" description="Check the connection and try again." action={<Button onClick={list.reload}>Try again</Button>} />
          : <EmptyState compact art="list" title="No templates yet" description={canManage ? "Create a template to set how AI may use your data, or import one from a file." : "No templates exist yet."} />} />
      {list.data && total > PAGE_SIZE && <Pager page={page} pages={Math.ceil(total / PAGE_SIZE)} onPage={setPage} total={total} label="templates" />}
      {creating && <NewTemplateDialog templates={rows} onClose={() => setCreating(false)} />}
      {importing && <ImportDialog onClose={() => setImporting(false)} onDone={list.reload} />}
      {cloning && <CloneDialog template={cloning} onClose={() => setCloning(null)} />}
      {archiving && (
        <ConfirmDialog danger title={`Archive ${archiving.name}?`} confirmLabel="Archive"
          body={<>The template disappears from this list and can no longer be assigned. Its versions are kept. A template that is still in use cannot be archived: assign another template first.</>}
          onClose={() => setArchiving(null)}
          onConfirm={async () => {
            await api(`${GOV_API}/templates/${encodeURIComponent(archiving.id)}`, { method: "DELETE" });
            toast.success(`Template ${archiving.name} archived`);
            list.reload();
          }} />
      )}
    </div>
  );
}
