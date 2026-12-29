// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { ArrowUpCircle, Database, Download, PackageSearch, Puzzle, RotateCw, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import { Badge, Button, Dialog, EmptyState, Select, SearchInput, Table, toast, type BadgeTone, type Column } from "@/components/shell";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import Notice from "@/components/compute/Notice";
import { CopyField, Pagination, Panel, StatCard, usePaging } from "@/components/compute/ui";
import { NEEDS_MANAGE, useInstance } from "./context";
import FetchNotice from "./FetchNotice";
import TypedConfirm from "./TypedConfirm";
import InstallDialog from "./extensions/InstallDialog";
import PreloadPanel from "./extensions/PreloadPanel";
import SearchPanel from "./extensions/SearchPanel";
import StatementsPanel from "./extensions/StatementsPanel";
import type { DatabaseList, ExtensionDetail, ExtensionItem, ExtensionList, ExtensionState, PreloadStatus, Summary } from "./extensions/types";
import VectorPanel from "./extensions/VectorPanel";

const ALL = "";
const LIST_LIMIT = 500; // the most the server returns in one answer
const STATE_BADGE: Record<ExtensionState, { tone: BadgeTone; label: string }> = {
  installed: { tone: "ok", label: "Installed" },
  available: { tone: "neutral", label: "Available" },
  needs_preload: { tone: "warn", label: "Needs a restart first" },
  not_installed_on_server: { tone: "err", label: "Not on this server" },
};
const STATE_OPTIONS = [{ value: ALL, label: "Any status" }, ...Object.entries(STATE_BADGE).map(([value, b]) => ({ value, label: b.label }))];

/** The packages that provide an extension the server does not have. Nothing is installed from here: it is an operating system step. */
function PackageDialog({ item, version, onClose }: { item: ExtensionItem; version: number; onClose: () => void }) {
  const hint = item.install_hint;
  return (
    <Dialog title={`${item.label} is not on this server`} description={`PostgreSQL ${version}`} onClose={onClose} width={560} footer={<Button onClick={onClose}>Close</Button>}>
      <div className="flex flex-col gap-3">
        <p>{item.description}</p>
        <p>The server needs the operating system package for this extension before it can be installed here. Install it on the machine that runs PostgreSQL, then reload this page.</p>
        {hint && (
          <>
            <CopyField label="Ubuntu" noun="Ubuntu command" value={hint.ubuntu} />
            <CopyField label="macOS" noun="macOS command" value={hint.macos} />
            {hint.note && <Notice tone="info">{hint.note}</Notice>}
          </>
        )}
      </div>
    </Dialog>
  );
}

/** Asks for the typed name; the list of things that use the extension is shown first, because the drop is refused while any exist. */
function DropDialog({ item, database, onDone, onClose }: { item: ExtensionItem; database: string; onDone: () => void; onClose: () => void }) {
  const lb = useInstance();
  const detail = useFetch<ExtensionDetail>(`/api/lakebase/${lb.ref}/extensions/${encodeURIComponent(item.name)}?database=${encodeURIComponent(database)}`);
  const found = detail.data?.dependents ?? [];
  return (
    <TypedConfirm title={`Drop ${item.label}`} expected={item.name} confirmLabel="Drop extension" onClose={onClose}
      onConfirm={async (typed) => {
        const out = await api<{ dropped: boolean }>(`/api/lakebase/${lb.ref}/extensions/${encodeURIComponent(item.name)}?confirm=${encodeURIComponent(typed)}&database=${encodeURIComponent(database)}`, { method: "DELETE" });
        if (out.dropped) toast.success(`Dropped ${item.name} from ${database}`); else toast.info(`${item.name} is not installed in ${database} any more. Nothing was changed.`);
        onDone();
      }}>
      <div className="flex flex-col gap-3">
        <p>Removes the extension and everything it added from {database}. It is refused while anything uses it, and nothing is deleted in that case.</p>
        {detail.error && <Notice>{detail.error}</Notice>}
        {found.length > 0 && (
          <Notice tone="warn">
            <div className="font-medium">These use it, so the drop will be refused until they are removed or changed:</div>
            <ul className="mt-1 list-disc pl-5">{found.map((d) => <li key={d.description}>{d.description}</li>)}</ul>
          </Notice>
        )}
      </div>
    </TypedConfirm>
  );
}

type Dialogs = { kind: "install" | "drop" | "update" | "package"; item: ExtensionItem };

export default function ExtensionsTab() {
  const lb = useInstance();
  const [database, setDatabase] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [category, setCategory] = useState(ALL);
  const [state, setState] = useState(ALL);
  const [dialog, setDialog] = useState<Dialogs | null>(null);
  const dbs = useFetch<DatabaseList>(`/api/lakebase/${lb.ref}/databases`);
  const qs = new URLSearchParams({ limit: String(LIST_LIMIT), ...(database ? { database } : {}) }).toString();
  const list = useFetch<ExtensionList>(`/api/lakebase/${lb.ref}/extensions?${qs}`);
  const summary = useFetch<Summary>(`/api/lakebase/${lb.ref}/extensions/summary${database ? `?database=${encodeURIComponent(database)}` : ""}`);
  const preload = useFetch<PreloadStatus>(`/api/lakebase/${lb.ref}/extensions/preload`);

  const effective = database ?? list.data?.database ?? null;
  const stale = list.data != null && effective !== list.data.database; // the answer on screen belongs to the database chosen before
  const items = (list.data?.items ?? []).filter((i) => (category === ALL || i.category === category) && (state === ALL || i.state === state)
    && (q.trim() === "" || `${i.name} ${i.label} ${i.description}`.toLowerCase().includes(q.trim().toLowerCase())));
  const paging = usePaging(items.length);
  const vector = list.data?.items.find((i) => i.name === "vector");
  const statements = list.data?.items.find((i) => i.name === "pg_stat_statements");
  const refresh = () => { list.reload(); summary.reload(); preload.reload(); lb.reload(); };

  const columns: Column<ExtensionItem>[] = [
    { key: "name", header: "Extension", width: "20%", cell: (i) => (
      <span className="flex min-w-0 flex-col leading-4"><span className="truncate font-medium" title={i.description}>{i.label}</span><span className="mono truncate text-[12px] text-[var(--muted)]">{i.name}</span></span>) },
    { key: "state", header: "Status", width: "180px", cell: (i) => {
      const b = STATE_BADGE[i.state];
      return <span className="flex flex-wrap items-center gap-1.5"><Badge tone={b.tone} dot>{b.label}</Badge>{i.update_available && <Badge tone="info">Update</Badge>}</span>;
    } },
    { key: "version", header: "Version", width: "9%", cell: (i) => i.installed_version
      ? <span className="tnum">{i.installed_version}{i.update_available && <span className="text-[var(--muted)]"> to {i.default_version}</span>}</span> : <span className="tnum text-[var(--muted)]">{i.default_version ?? "None"}</span> },
    { key: "category", header: "Category", width: "13%", cell: (i) => i.curated ? <span title={i.category}>{i.category}</span> : <span className="text-[var(--muted)]">Other</span> },
    { key: "needs", header: "Needs", width: "9%", cell: (i) => i.requires.length ? <span className="mono text-[12px]">{i.requires.join(", ")}</span> : <span className="text-[var(--muted)]">Nothing</span> },
    { key: "risk", header: "Good to know", cell: (i) => <span className="block truncate text-[12px] text-[var(--muted)]" title={i.risk ?? i.description}>{i.risk ?? i.description}</span> },
    { key: "act", header: "", width: "190px", align: "right", cell: (i) => (
      <span className="flex justify-end gap-1.5">
        {i.state === "available" && <Button size="sm" icon={<Download />} disabled={!lb.canManage} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setDialog({ kind: "install", item: i })}>Install</Button>}
        {i.state === "needs_preload" && <Button size="sm" disabled title="Turn on its library in the Server libraries panel, restart, then install">Install</Button>}
        {i.state === "not_installed_on_server" && <Button size="sm" icon={<PackageSearch />} onClick={() => setDialog({ kind: "package", item: i })}>How to add</Button>}
        {i.state === "installed" && i.update_available && <Button size="sm" icon={<ArrowUpCircle />} disabled={!lb.canManage} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setDialog({ kind: "update", item: i })}>Update</Button>}
        {i.state === "installed" && <Button size="sm" variant="danger" icon={<Trash2 />} disabled={!lb.canManage} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setDialog({ kind: "drop", item: i })}>Drop</Button>}
      </span>) },
  ];

  const down = (lb.instance != null && lb.instance.status !== "ready") || (summary.data != null && !summary.data.available);
  if (down) {
    const why = summary.data && !summary.data.available ? summary.data.detail : `${lb.instance?.label} is not running. Start it on the Overview tab to see and change its extensions.`;
    return <Notice tone="warn">{why}{lb.instance?.kind === "remote" ? " Check the worker host." : ""}</Notice>;
  }
  return (
    <div className="flex flex-col gap-4">
      {lb.instance?.kind === "remote" && <Notice tone="info">This server runs on a worker host. Extensions can be installed here if its database role is allowed to, but server libraries are changed on the host itself.</Notice>}
      <FetchNotice error={dbs.error} stale={dbs.data != null} what="the database list" onRetry={dbs.reload} />
      <FetchNotice error={summary.error} stale={summary.data != null} what="the extension counts" onRetry={summary.reload} />
      <div className="grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-3">
        <StatCard icon={<Puzzle />} hue="violet" label="Installed here" value={summary.data?.available ? summary.data.installed : "None"} hint={effective ? `Database ${effective}` : undefined} />
        <StatCard icon={<PackageSearch />} hue="cyan" label="Offered by the server" value={summary.data?.available ? summary.data.available_count : "None"} hint={list.data ? `PostgreSQL ${list.data.server.major}` : undefined} />
        <StatCard icon={<RotateCw />} hue="amber" label="Restart" value={summary.data?.available ? (summary.data.restart_required ? "Waiting" : "Not needed") : "None"} hint="For server libraries" />
      </div>
      <Panel title="Extensions" bodyClassName="p-0"
        actions={<div className="flex flex-wrap items-center gap-2">
          <Select aria-label="Database" value={effective} onChange={setDatabase} placeholder="Database" className="min-w-[170px]" prefix={<Database size={14} className="text-[var(--muted)]" aria-hidden />}
            options={(dbs.data?.databases ?? (effective ? [{ name: effective }] : [])).map((d) => ({ value: d.name, label: d.name }))} />
          <SearchInput value={q} onValueChange={(v) => { setQ(v); paging.reset(); }} placeholder="Search extensions" wrapperClassName="w-[220px]" />
          <Select aria-label="Category" value={category} onChange={(v) => { setCategory(v); paging.reset(); }} className="min-w-[160px]"
            options={[{ value: ALL, label: "All categories" }, ...(list.data?.categories ?? []).map((c) => ({ value: c, label: c }))]} />
          <Select aria-label="Status" value={state} onChange={(v) => { setState(v); paging.reset(); }} options={STATE_OPTIONS} className="min-w-[150px]" />
        </div>}>
        {list.error && <div className="p-4"><FetchNotice error={list.error} stale={false} what="the extensions" onRetry={list.reload} /></div>}
        {!list.error && (
          <Table columns={columns} rows={stale ? [] : items.slice(paging.start, paging.start + paging.size)} rowKey={(i) => i.name} loading={!list.data || stale} minWidth={1000}
            empty={<EmptyState compact art="search" title="No extensions match" description="Change the search or the filters." />} />
        )}
        {!list.error && list.data && <div className="px-4 pb-3"><Pagination paging={paging} total={items.length} noun="extensions" /></div>}
      </Panel>
      <PreloadPanel status={preload.data} error={preload.error} onRetry={preload.reload} database={effective ?? ""} onChanged={refresh} />
      {effective && !stale && <SearchPanel key={effective} database={effective} />}
      {effective && !stale && vector?.state === "installed" && <VectorPanel key={effective} database={effective} />}
      {effective && !stale && statements?.state === "installed" && <StatementsPanel key={effective} database={effective} />}

      {dialog?.kind === "install" && effective && <InstallDialog name={dialog.item.name} database={effective} onDone={refresh} onClose={() => setDialog(null)} />}
      {dialog?.kind === "drop" && effective && <DropDialog item={dialog.item} database={effective} onDone={refresh} onClose={() => setDialog(null)} />}
      {dialog?.kind === "package" && list.data && <PackageDialog item={dialog.item} version={list.data.server.major} onClose={() => setDialog(null)} />}
      {dialog?.kind === "update" && effective && (
        <ConfirmDialog title={`Update ${dialog.item.label}`} confirmLabel="Update" onClose={() => setDialog(null)}
          onConfirm={async () => {
            const out = await api<{ updated: boolean; version: string }>(`/api/lakebase/${lb.ref}/extensions/${encodeURIComponent(dialog.item.name)}/update`, { method: "POST", body: JSON.stringify({ database: effective }) });
            toast.success(out.updated ? `${dialog.item.name} is now version ${out.version}` : `${dialog.item.name} is already up to date`);
            refresh();
          }}>
          Moves {dialog.item.name} in {effective} from version {dialog.item.installed_version} to {dialog.item.default_version}. Take a backup first if the extension holds data you cannot rebuild.
        </ConfirmDialog>
      )}
    </div>
  );
}
