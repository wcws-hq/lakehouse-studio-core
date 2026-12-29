// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Download, Plus, RefreshCw, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, EmptyState, IconButton, SearchInput, Spinner, Table, Tabs, toast, type Column, type SortState } from "@/components/shell";
import AddProviderDialog from "./AddProviderDialog";
import { CONNECTED_HREF, INSTALLED_HREF, PageFrame } from "./Header";
import { useMarketplace } from "./MarketplaceData";
import { providerHref } from "./catalog";
import { API_BASE, ErrorNote, Mark, ago, useCanConnectProvider } from "./shared";
import { catalogHref, type Installed, type Provider } from "./types";

function sourceLabel(i: Installed): string {
  return i.kind === "delta_share" ? `${i.provider_name ?? "Removed provider"} / ${i.source}` : `Open dataset: ${i.provider_name ?? i.source}`;
}

function InstalledTab() {
  const { installed, installedError, reloadInstalled } = useMarketplace();
  const [filter, setFilter] = useState("");
  const [sort, setSort] = useState<SortState>({ key: "installed", dir: "desc" });
  const [refreshing, setRefreshing] = useState<string | null>(null);
  const [forgetting, setForgetting] = useState<Installed | null>(null);
  const [busy, setBusy] = useState(false);
  const working = useRef(false); // state is stale within one event tick, so a double click needs its own guard

  const rows = useMemo(() => {
    const q = filter.trim().toLowerCase();
    const out = (installed ?? []).filter((i) => !q || `${i.local_schema}.${i.local_table} ${sourceLabel(i)}`.toLowerCase().includes(q));
    const get: Record<string, (i: Installed) => string | number> = {
      product: (i) => `${i.local_schema}.${i.local_table}`, source: sourceLabel, rows: (i) => i.rows, installed: (i) => i.installed_at, refreshed: (i) => i.refreshed_at,
    };
    const f = get[sort.key] ?? get.installed;
    return out.sort((a, b) => (f(a) < f(b) ? -1 : f(a) > f(b) ? 1 : 0) * (sort.dir === "asc" ? 1 : -1));
  }, [installed, filter, sort]);

  async function refresh(i: Installed) {
    if (working.current) return;
    working.current = true;
    setRefreshing(i.id);
    try {
      await api(`${API_BASE}/installed/${i.id}/refresh`, { method: "POST" });
      toast.success(`Refreshed ${i.local_schema}.${i.local_table}`);
    } catch (e) {
      toast.error(e);
    } finally {
      working.current = false;
      setRefreshing(null);
      reloadInstalled();
    }
  }

  async function forget() {
    if (!forgetting || working.current) return;
    working.current = true;
    setBusy(true);
    try {
      await api(`${API_BASE}/installed/${forgetting.id}`, { method: "DELETE" });
      toast.success(`Stopped tracking ${forgetting.local_schema}.${forgetting.local_table}`);
    } catch (e) {
      toast.error(e);
    } finally {
      working.current = false;
      setBusy(false);
      setForgetting(null);
      reloadInstalled();
    }
  }

  const columns: Column<Installed>[] = [
    {
      key: "product", header: "Product", sortable: true, width: "28%",
      cell: (i) => i.table_exists ? (
        <Link href={catalogHref(i.catalog, i.local_schema, i.local_table)} className="mono text-[12px] text-[var(--link)] hover:underline">{i.local_schema}.{i.local_table}</Link>
      ) : (
        <span className="inline-flex items-center gap-2" title="No longer in the warehouse. Refresh recreates it.">
          <span className="mono text-[12px]">{i.local_schema}.{i.local_table}</span><Badge tone="err">missing</Badge>
        </span>
      ),
    },
    {
      key: "source", header: "Source", sortable: true, width: "32%",
      cell: (i) => (
        <span className="inline-flex min-w-0 max-w-full items-center gap-2" title={sourceLabel(i)}>
          <Badge tone={i.kind === "delta_share" ? "violet" : "cyan"}>{i.kind === "delta_share" ? "Shared" : "Open"}</Badge>
          <span className="truncate text-[var(--muted)]">{i.kind === "delta_share" ? `${i.provider_name ?? "Removed provider"} / ${i.source}` : i.provider_name ?? i.source}</span>
        </span>
      ),
    },
    { key: "rows", header: "Rows", sortable: true, width: "10%", align: "right", cell: (i) => <span title={i.row_limit ? `Limited to ${i.row_limit.toLocaleString()} rows` : undefined}>{i.rows.toLocaleString()}{i.row_limit ? "*" : ""}</span> },
    { key: "installed", header: "Installed on", sortable: true, width: "13%", cell: (i) => <span className="text-[var(--muted)]" title={i.installed_at}>{ago(i.installed_at)}</span> },
    { key: "refreshed", header: "Refreshed", sortable: true, width: "13%", cell: (i) => <span className="text-[var(--muted)]" title={i.refreshed_at}>{ago(i.refreshed_at)}</span> },
    {
      key: "actions", header: <span className="sr-only">Actions</span>, width: "76px", align: "right",
      cell: (i) => (
        <span className="inline-flex gap-1">
          {refreshing === i.id ? <span className="grid size-6 place-items-center"><Spinner /></span> : (
            <IconButton size="sm" icon={<RefreshCw />} label={i.provider_available ? `Refresh ${i.local_table}` : "The provider was removed, so this table cannot be refreshed"}
              disabled={!i.provider_available || refreshing !== null} onClick={() => refresh(i)} />
          )}
          <IconButton size="sm" icon={<Trash2 />} label={`Stop tracking ${i.local_table}`} onClick={() => setForgetting(i)} />
        </span>
      ),
    },
  ];

  return (
    <div>
      <SearchInput value={filter} onValueChange={setFilter} placeholder="Filter products" aria-label="Filter products" wrapperClassName="w-[360px] max-w-full" />
      {installedError && <ErrorNote className="mt-4">{installedError}</ErrorNote>}
      <Table className="mt-4" columns={columns} rows={rows} rowKey={(i) => i.id} sort={sort} onSort={setSort} loading={!installed && !installedError}
        empty={<EmptyState art="data" title={filter ? "No installed products match your filter" : "No products installed yet"}
          description={filter ? undefined : "Use Get data on a product and it will be listed here. Refresh copies the source again with the same settings."}
          action={filter ? undefined : <Button variant="primary" href="/marketplace">Browse the marketplace</Button>} />} />
      {forgetting && (
        <Dialog title="Stop tracking this table" onClose={() => setForgetting(null)} footer={(
          <>
            <Button onClick={() => setForgetting(null)} disabled={busy}>Cancel</Button>
            <Button variant="danger" onClick={forget} loading={busy}>Remove from list</Button>
          </>
        )}>
          <p>Remove <strong>{forgetting.local_schema}.{forgetting.local_table}</strong> from this list? The table itself stays in your warehouse.</p>
        </Dialog>
      )}
    </div>
  );
}

function ProvidersTab() {
  const router = useRouter();
  const { connected, installed, providerAdded, providerRemoved, reloadInstalled } = useMarketplace();
  const [connecting, setConnecting] = useState(false);
  const canConnect = useCanConnectProvider();
  const [removing, setRemoving] = useState<Provider | null>(null);
  const [busy, setBusy] = useState(false);
  const working = useRef(false);

  async function remove() {
    if (!removing || working.current) return;
    working.current = true;
    setBusy(true);
    try {
      await api(`${API_BASE}/providers/${removing.id}`, { method: "DELETE" });
      providerRemoved();
      reloadInstalled();
      toast.success(`Removed ${removing.name}`);
    } catch (e) {
      toast.error(e);
    } finally {
      working.current = false;
      setRemoving(null);
      setBusy(false);
    }
  }

  const columns: Column<Provider>[] = [
    {
      key: "name", header: "Provider", width: "26%",
      cell: (p) => <Link href={providerHref(p.id)} className="inline-flex max-w-full items-center gap-2 text-[var(--link)] hover:underline"><Mark name={p.name} size={20} /><span className="truncate">{p.name}</span></Link>,
    },
    { key: "endpoint", header: "Endpoint", width: "34%", cell: (p) => <span className="mono text-[12px] text-[var(--muted)]" title={p.endpoint}>{p.endpoint}</span> },
    { key: "installs", header: "Installed tables", width: "14%", align: "right", cell: (p) => (installed ?? []).filter((i) => i.provider_id === p.id).length },
    { key: "added", header: "Connected", width: "16%", cell: (p) => <span className="text-[var(--muted)]" title={p.created_at}>{ago(p.created_at)}</span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "48px", align: "right", cell: (p) => <IconButton size="sm" icon={<Trash2 />} label={`Remove ${p.name}`} onClick={() => setRemoving(p)} /> },
  ];

  return (
    <div>
      <div className="mb-4 flex items-center justify-between gap-3">
        <p className="text-[var(--muted)]">Delta Sharing providers whose tables you can browse and copy.</p>
        {canConnect && <Button variant="primary" icon={<Plus />} onClick={() => setConnecting(true)}>Connect a provider</Button>}
      </div>
      <Table columns={columns} rows={connected ?? []} rowKey={(p) => p.id} loading={!connected}
        empty={<EmptyState art="list" title="No connected providers yet" description="Connect a Delta Sharing provider with its profile file to see the tables it shares."
          action={canConnect ? <Button variant="primary" onClick={() => setConnecting(true)}>Connect a provider</Button> : undefined} />} />
      {connecting && (
        <AddProviderDialog onClose={() => setConnecting(false)}
          onAdded={(p) => { setConnecting(false); providerAdded(p); router.push(providerHref(p.id)); }} />
      )}
      {removing && (
        <Dialog title="Remove provider" onClose={() => setRemoving(null)} footer={(
          <>
            <Button onClick={() => setRemoving(null)} disabled={busy}>Cancel</Button>
            <Button variant="danger" onClick={remove} loading={busy}>Remove</Button>
          </>
        )}>
          <p>
            Remove <strong>{removing.name}</strong> and delete its saved profile? Tables you already copied stay in your warehouse,
            but they can no longer be refreshed from this provider.
          </p>
        </Dialog>
      )}
    </div>
  );
}

export default function MyInstalls({ tab }: { tab: "installed" | "providers" }) {
  return (
    <PageFrame trail={[{ label: "My installs" }]} icon={<Download />} iconHue="emerald" title="My installs"
      description="Data products copied into your warehouse, and the providers they come from."
      tabs={<Tabs value={tab} tabs={[
        { value: "installed", label: "Installed products", href: INSTALLED_HREF },
        { value: "providers", label: "Connected providers", href: CONNECTED_HREF },
      ]} />}>
      {tab === "installed" ? <InstalledTab /> : <ProvidersTab />}
    </PageFrame>
  );
}
