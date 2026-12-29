// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { CalendarClock, CircleAlert, CircleCheck, DatabaseZap, Ellipsis, Pause, Pencil, Play, Plus, ShieldCheck, Trash2, Workflow, type LucideIcon } from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Badge, Button, EmptyState, IconButton, IconTile, Menu, Page, PageHeader, SearchInput, Select, Table, toast, type Column, type Hue, type SortState, type ToastOptions } from "@/components/shell";
import { formatDate, timeAgo } from "@/components/workspace/ui";
import { ConfirmDialog } from "@/components/jobs/extra";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { StatusBadge, fmtDuration, useFetch } from "@/components/jobs/ui";
import { KIND_HUE, KIND_ICON } from "./kinds";
import { KIND_LABEL, describeSchedule, type Kind, type PipelineSummary } from "./types";

type Filter = "all" | Kind;

const NEEDS_RUN = "Needs CAN_RUN on this pipeline";
const NEEDS_MANAGE = "Needs CAN_MANAGE on this pipeline";

function Stat({ icon: Icon, hue, label, value }: { icon: LucideIcon; hue: Hue; label: string; value: number | null }) {
  return (
    <div className="flex items-center gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] px-4 py-3 shadow-[var(--shadow-card)]">
      <IconTile icon={<Icon />} hue={hue} size="md" />
      <div>
        <div className="text-[20px] font-semibold leading-6 tabular-nums">{value ?? "-"}</div>
        <div className="text-[12px] leading-4 text-[var(--muted)]">{label}</div>
      </div>
    </div>
  );
}

export default function PipelinesList() {
  const router = useRouter();
  const canLoad = useHasPermission("catalog.write"); // running, scheduling, editing and deleting a pipeline all change the catalog; the server answers 403 otherwise
  const list = useFetch<{ items: PipelineSummary[] }>("/api/ingestion/pipelines", 3000);
  const [toDelete, setToDelete] = useState<PipelineSummary | null>(null);
  const [sharing, setSharing] = useState<PipelineSummary | null>(null);
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState<Filter>("all");
  const [sort, setSort] = useState<SortState>({ key: "created", dir: "desc" });
  const items = useMemo(() => list.data?.items ?? [], [list.data]);

  const stats = useMemo(() => list.data ? {
    total: items.length,
    running: items.filter((p) => p.running).length,
    scheduled: items.filter((p) => p.schedule?.enabled).length,
    failed: items.filter((p) => !p.running && p.last_run?.status === "failed").length,
  } : null, [list.data, items]);

  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    const out = items.filter((p) => (kind === "all" || p.kind === kind) && (!q || `${p.name} ${p.schema_name} ${p.table ?? ""}`.toLowerCase().includes(q)));
    const dir = sort.dir === "asc" ? 1 : -1;
    const val = (p: PipelineSummary): string | number => sort.key === "name" ? p.name.toLowerCase() : sort.key === "last" ? (p.last_run?.started_at ?? 0) : p.created_at;
    return [...out].sort((a, b) => (val(a) < val(b) ? -dir : val(a) > val(b) ? dir : 0));
  }, [items, query, kind, sort]);

  async function act(p: PipelineSummary, fn: () => Promise<unknown>, done: string, opts?: ToastOptions) {
    try { await fn(); toast.success(done, { description: p.name, ...opts }); list.reload(); } catch (e) { toast.error(e); }
  }

  const columns: Column<PipelineSummary>[] = [
    { key: "name", header: "Name", sortable: true, width: "27%", cell: (p) => {
      const Icon = KIND_ICON[p.kind];
      return (
        <span className="flex min-w-0 items-center gap-2.5">
          <span title={KIND_LABEL[p.kind]} className="flex"><IconTile icon={<Icon />} hue={KIND_HUE[p.kind]} size="sm" /></span>
          <a href={`/ingestion/pipelines/${p.id}`} onClick={(e) => { e.preventDefault(); e.stopPropagation(); router.push(`/ingestion/pipelines/${p.id}`); }} className="truncate font-medium text-[var(--link)] hover:underline" title={p.name}>{p.name}</a>
        </span>
      );
    } },
    { key: "target", header: "Destination", width: "24%", cell: (p) => <span title={`${p.engine}.${p.schema_name}.${p.table ?? "*"}, ${p.mode}`} className="flex min-w-0 items-center gap-2"><span className="mono truncate text-[12px]">{p.schema_name}.{p.table ?? "*"}</span><Badge>{p.mode}</Badge></span> },
    { key: "schedule", header: "Schedule", width: "17%", cell: (p) => <span title={p.schedule?.enabled && p.next_run_at ? `Next run ${formatDate(p.next_run_at)}` : undefined} className={p.schedule ? undefined : "text-[var(--muted)]"}>{describeSchedule(p.schedule)}</span> },
    { key: "last", header: "Last run", sortable: true, width: "22%", cell: (p) => p.running ? <StatusBadge status="running" /> : p.last_run ? (
      <span title={p.last_run.error ?? `${p.last_run.rows_loaded.toLocaleString()} rows in ${fmtDuration(p.last_run.duration_ms)}`} className="inline-flex items-center gap-2"><StatusBadge status={p.last_run.status} /><span className="text-[12px] text-[var(--muted)]">{timeAgo(p.last_run.started_at)}</span></span>
    ) : <span className="text-[var(--muted)]">Never run</span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "48px", align: "right", cell: (p) => (
      <span onClick={(e) => e.stopPropagation()}>
        <Menu align="end" disabled={!canLoad} trigger={<IconButton label={canLoad ? `Actions for ${p.name}` : READ_ONLY_REASON} icon={<Ellipsis />} disabled={!canLoad} />}
          items={[
            { label: "Run now", icon: <Play />, disabled: p.running || !p.can_run, description: p.can_run ? undefined : NEEDS_RUN,
              onSelect: () => act(p, () => api(`/api/ingestion/pipelines/${p.id}/run`, { method: "POST" }), "Run started", { action: { label: "View run", href: `/ingestion/pipelines/${p.id}` } }) },
            { label: p.schedule?.enabled ? "Pause schedule" : "Resume schedule", icon: <Pause />, disabled: !p.schedule || !p.can_manage, description: p.can_manage ? undefined : NEEDS_MANAGE,
              onSelect: () => act(p, () => api(`/api/ingestion/pipelines/${p.id}/schedule`, { method: "PATCH", body: JSON.stringify({ enabled: !p.schedule?.enabled }) }), p.schedule?.enabled ? "Schedule paused" : "Schedule resumed") },
            p.can_manage
              ? { label: "Edit", icon: <Pencil />, href: `/ingestion/pipelines/${p.id}/edit` }
              : { label: "Edit", icon: <Pencil />, disabled: true, description: NEEDS_MANAGE, onSelect: () => undefined },
            { label: "Share", icon: <ShieldCheck />, onSelect: () => setSharing(p) },
            { type: "separator" },
            { label: "Delete", icon: <Trash2 />, danger: true, disabled: p.running || !p.can_manage, description: p.can_manage ? undefined : NEEDS_MANAGE, onSelect: () => setToDelete(p) },
          ]} />
      </span>
    ) },
  ];

  return (
    <Page>
      <PageHeader icon={<DatabaseZap />} iconHue="emerald" title="Ingestion pipelines" breadcrumb={[{ label: "Add data", href: "/ingestion" }, { label: "Ingestion pipelines" }]}
        description="Every ingestion is saved as a pipeline you can schedule and run again."
        actions={<Button variant="primary" icon={<Plus />} href="/ingestion">Add data</Button>} />
      <div className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat icon={Workflow} hue="emerald" label="Pipelines" value={stats?.total ?? null} />
        <Stat icon={Play} hue="blue" label="Running now" value={stats?.running ?? null} />
        <Stat icon={CalendarClock} hue="violet" label="On a schedule" value={stats?.scheduled ?? null} />
        <Stat icon={stats && stats.failed > 0 ? CircleAlert : CircleCheck} hue={stats && stats.failed > 0 ? "rose" : "emerald"} label="Last run failed" value={stats?.failed ?? null} />
      </div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <SearchInput value={query} onValueChange={setQuery} placeholder="Filter pipelines" aria-label="Filter pipelines" />
        <Select aria-label="Source" className="w-[180px]" value={kind} onChange={(v) => setKind(v as Filter)}
          options={[{ value: "all", label: "All sources" }, ...(Object.keys(KIND_LABEL) as Kind[]).map((k) => ({ value: k, label: KIND_LABEL[k] }))]} />
        {list.data && <span className="ml-auto text-[var(--muted)]">{rows.length} of {items.length}</span>}
      </div>
      <Table columns={columns} rows={rows} rowKey={(p) => String(p.id)} sort={sort} onSort={setSort} onRowClick={(p) => router.push(`/ingestion/pipelines/${p.id}`)}
        loading={!list.data && !list.error} error={!list.data ? list.error : undefined}
        empty={items.length === 0
          ? <EmptyState art="data" title="No ingestion pipelines yet" description="Uploads, database copies, API pulls and folder watchers show up here once you create them." action={<Button variant="primary" href="/ingestion">Add data</Button>} />
          : <EmptyState compact art="search" title="No pipeline matches" description="Change or clear the filters." action={<Button onClick={() => { setQuery(""); setKind("all"); }}>Clear filters</Button>} />} />
      {toDelete && (
        <ConfirmDialog title="Delete pipeline" message={`Delete "${toDelete.name}" and its run history? ${toDelete.table && !toDelete.table.includes("*") ? `The table it loaded, ${toDelete.table}, is kept.` : "The tables it loaded are kept."}`} confirmLabel="Delete"
          onConfirm={async () => { await api(`/api/ingestion/pipelines/${toDelete.id}`, { method: "DELETE" }); toast.success("Pipeline deleted", { description: toDelete.name }); setToDelete(null); list.reload(); }} onCancel={() => setToDelete(null)} />
      )}
      {sharing && <ObjectAccessDialog open kind="ingestion-pipeline" objectId={String(sharing.id)} title={sharing.name} canEdit={sharing.can_manage} onClose={() => setSharing(null)} onChanged={() => list.reload()} />}
    </Page>
  );
}
