// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Cloud, Plus, Server } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";
import { api } from "@/app/lib";
import { ConfirmDialog, fmtTime, useFetch } from "@/components/admin/ui";
import { useHasPermission } from "@/components/auth/session";
import Notice from "@/components/compute/Notice";
import { Pagination, usePaging } from "@/components/compute/ui";
import { Badge, Button, EmptyState, IconTile, SearchInput, Select, Spinner, Table, toast, type BadgeTone, type Column } from "@/components/shell";
import ConnectionDialog from "./ConnectionDialog";
import { hostEndpoint } from "./hostEndpoint";
import { CONNECTION_STATUS, HostStateBadge } from "./host/shared";
import { ProviderTile } from "./providers";
import RowActions from "./RowActions";
import type { Connection, Host, ProviderInfo } from "./types";

type Dialog = { kind: "add" } | { kind: "edit"; connection: Connection } | { kind: "adopt" };
type Doomed = { id: string; name: string; host: boolean };

const COMPONENT_LABEL = { duckdb: "DuckDB + dbt", postgres: "PostgreSQL", spark: "Spark" } as const;
const KINDS = [{ value: "all", label: "All" }, { value: "accounts", label: "Cloud accounts" }, { value: "hosts", label: "SSH hosts" }];
const ENGINE_TONE: Record<string, BadgeTone> = { ready: "ok", stopped: "neutral" };

function installedComponents(h: Host): string[] {
  const c = h.worker?.components;
  if (!c) return [];
  return (Object.keys(COMPONENT_LABEL) as (keyof typeof COMPONENT_LABEL)[]).filter((k) => c[k]?.installed).map((k) => COMPONENT_LABEL[k]);
}

function SectionHeader({ icon, hue, title, count, hint, actions }: { icon: ReactNode; hue: "blue" | "emerald"; title: string; count: number | null; hint: string; actions?: ReactNode }) {
  return (
    <div className="mb-2 mt-6 flex items-center gap-3">
      <IconTile icon={icon} hue={hue} />
      <div className="min-w-0">
        <h2 className="flex items-center gap-2 text-[15px] font-semibold leading-5 tracking-tight">{title}{count !== null && <Badge>{count}</Badge>}</h2>
        <p className="truncate text-[12px] text-[var(--muted)]">{hint}</p>
      </div>
      {actions && <div className="ml-auto flex shrink-0 items-center gap-2">{actions}</div>}
    </div>
  );
}

const tableBox = "overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] [&_thead_th]:bg-[var(--surface-1)] [&_table]:min-w-[840px]";

export default function ConnectionsPage() {
  const canManage = useHasPermission("engines.manage");
  const router = useRouter();
  const providers = useFetch<{ providers: ProviderInfo[] }>("/api/clouds/providers");
  const clouds = useFetch<{ connections: Connection[] }>("/api/clouds");
  const hosts = useFetch<{ hosts: Host[] }>("/api/remote/hosts", 10000);
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("all");
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [doomed, setDoomed] = useState<Doomed | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const needle = q.trim().toLowerCase();
  const accounts = (clouds.data?.connections ?? []).filter((c) => c.provider !== "custom" && `${c.name} ${c.label} ${c.service} ${c.identity ?? ""}`.toLowerCase().includes(needle));
  const sshHosts = (hosts.data?.hosts ?? []).filter((h) => `${h.name} ${h.address ?? ""} ${h.user ?? ""} ${h.engine ?? ""}`.toLowerCase().includes(needle));
  const infos = providers.data?.providers ?? [];

  async function revalidate(c: Connection) {
    setBusy(c.id);
    try {
      const checked = await api<Connection>(`/api/clouds/${c.id}/validate`, { method: "POST" });
      const outcome = `Checked ${c.name}: ${CONNECTION_STATUS[checked.status].label.toLowerCase()}`;
      if (checked.status === "valid") toast.success(outcome); else toast.warning(outcome);
      clouds.reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(null);
    }
  }

  function saved(c: Connection) {
    clouds.reload();
    hosts.reload();
    if (c.provider === "custom") router.push(`/compute/clouds/${c.id}`);
  }

  async function remove(d: Doomed) {
    await api(`/api/clouds/${d.id}`, { method: "DELETE" });
    toast.success(`Deleted ${d.name}`);
    clouds.reload();
    hosts.reload();
  }

  const showAccounts = kind !== "hosts";
  const showHosts = kind !== "accounts";
  const accountPaging = usePaging(accounts.length);
  const hostPaging = usePaging(sshHosts.length);
  const accountRows = accounts.slice(accountPaging.start, accountPaging.start + accountPaging.size);
  const hostRows = sshHosts.slice(hostPaging.start, hostPaging.start + hostPaging.size);

  const accountColumns: Column<Connection>[] = [
    { key: "name", header: "Name", cell: (c) => (
      <span className="flex min-w-0 items-center gap-2.5"><ProviderTile id={c.provider} size="sm" /><Link href={`/compute/clouds/${c.id}`} className="truncate font-medium text-[var(--link)] hover:underline">{c.name}</Link></span>
    ) },
    { key: "provider", header: "Provider", cell: (c) => <><div className="truncate">{c.label}</div><div className="truncate text-xs text-[var(--muted)]">{c.service}</div></> },
    { key: "identity", header: "Identity", cell: (c) => <span className="mono" title={c.identity ?? undefined}>{c.identity ?? "-"}</span> },
    { key: "status", header: "Status", width: "130px", cell: (c) => {
      if (busy === c.id) return <Badge tone="info" icon={<Spinner size={10} className="text-current" />}>Checking</Badge>;
      const s = CONNECTION_STATUS[c.status];
      return <span title={c.status_detail ?? undefined}><Badge tone={s.tone} dot>{s.label}</Badge></span>;
    } },
    { key: "validated", header: "Last validated", width: "170px", cell: (c) => <span className="text-[var(--muted)]">{fmtTime(c.validated_at)}</span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "52px", align: "right", cell: (c) => (
      <RowActions label={`Actions for ${c.name}`} items={[
        { label: "Re-validate", disabled: busy === c.id, onSelect: () => void revalidate(c) },
        { label: "Edit", onSelect: () => setDialog({ kind: "edit", connection: c }) },
        { label: "Delete", danger: true, onSelect: () => setDoomed({ id: c.id, name: c.name, host: false }) },
      ]} />
    ) },
  ];

  const hostColumns: Column<Host>[] = [
    { key: "name", header: "Name", cell: (h) => (
      <span className="flex min-w-0 items-center gap-2.5"><ProviderTile id="custom" size="sm" /><Link href={`/compute/clouds/${h.id}`} className="truncate font-medium text-[var(--link)] hover:underline">{h.name}</Link></span>
    ) },
    { key: "address", header: "Address", width: "150px", cell: (h) => <><div className="mono truncate" title={hostEndpoint(h)}>{hostEndpoint(h)}</div>{h.user !== undefined && <div className="truncate text-xs text-[var(--muted)]" title={h.user}>{h.user}</div>}</> },
    { key: "hostkey", header: "Host key", width: "115px", cell: (h) => (
      h.host_key ? <span title={h.host_key.fingerprint}><Badge tone="ok" dot>Pinned</Badge></span> : <Badge tone="warn" dot>Not pinned</Badge>
    ) },
    { key: "state", header: "State", width: "150px", cell: (h) => <span title={h.state_detail ?? undefined}><HostStateBadge state={h.state} /></span> },
    { key: "worker", header: "Worker", width: "110px", cell: (h) => {
      const components = installedComponents(h);
      return components.length === 0 ? <span className="text-[var(--muted)]">None</span> : <span className="flex gap-1">{components.map((c) => <Badge key={c} tone="violet">{c}</Badge>)}</span>;
    } },
    { key: "engine", header: "Engine", width: "120px", cell: (h) => (
      h.engine ? <Badge tone={ENGINE_TONE[h.engine_status ?? ""] ?? "err"} dot>{h.engine}</Badge> : <span className="text-[var(--muted)]">-</span>
    ) },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "52px", align: "right", cell: (h) => (
      <RowActions label={`Actions for ${h.name}`} items={[
        { label: "Open host", href: `/compute/clouds/${h.id}` },
        { label: "Delete", danger: true, onSelect: () => setDoomed({ id: h.id, name: h.name, host: true }) },
      ]} />
    ) },
  ];

  const noAccountsMsg = needle
    ? <EmptyState compact art="search" title="No cloud accounts match" description="Try a different name, provider or identity." />
    : <EmptyState compact art="data" title="No cloud accounts yet" description="Add AWS, Google Cloud, Azure, DigitalOcean, Hetzner, Linode or Vultr to launch and manage instances."
        action={<Button variant="primary" icon={<Plus />} disabled={infos.length === 0 || !canManage} onClick={() => setDialog({ kind: "add" })}>Add connection</Button>} />;
  const noHostsMsg = needle
    ? <EmptyState compact art="search" title="No SSH hosts match" description="Try a different name, address or user." />
    : <EmptyState compact art="list" title="No SSH hosts yet" description="Adopt a machine by its IP address to run PostgreSQL, DuckDB with dbt or Spark on it."
        action={<Button disabled={infos.length === 0 || !canManage} onClick={() => setDialog({ kind: "adopt" })}>Adopt existing instance by IP</Button>} />;

  return (
    <div>
      <div className="flex flex-wrap items-center gap-2">
        <SearchInput value={q} onValueChange={(v) => { setQ(v); accountPaging.reset(); hostPaging.reset(); }} placeholder="Filter connections and hosts" aria-label="Filter connections and hosts" wrapperClassName="w-[280px]" />
        <Select aria-label="Type" prefix={<span className="text-[var(--muted)]">Type</span>} value={kind} onChange={setKind} options={KINDS} />
        <Button className="ml-auto" variant="primary" icon={<Plus />} disabled={infos.length === 0 || !canManage} onClick={() => setDialog({ kind: "add" })}>Add connection</Button>
      </div>
      {(providers.error || clouds.error) && <Notice className="mt-3">{providers.error ?? clouds.error}</Notice>}
      {hosts.error && <Notice className="mt-3">{hosts.error}</Notice>}

      {showAccounts && (
        <section aria-label="Cloud accounts">
          <SectionHeader icon={<Cloud />} hue="blue" title="Cloud accounts" count={clouds.data ? accounts.length : null} hint="Accounts you launch and manage instances in" />
          <div className={tableBox}>
            <Table columns={accountColumns} rows={accountRows} rowKey={(c) => c.id} loading={!clouds.data && !clouds.error} empty={clouds.data ? noAccountsMsg : undefined} />
          </div>
          <Pagination paging={accountPaging} total={accounts.length} noun="accounts" />
        </section>
      )}

      {showHosts && (
        <section aria-label="SSH hosts">
          <SectionHeader icon={<Server />} hue="emerald" title="SSH hosts" count={hosts.data ? sshHosts.length : null} hint="Machines reached over SSH that run workers and engines"
            actions={<Button disabled={infos.length === 0 || !canManage} onClick={() => setDialog({ kind: "adopt" })}>Adopt existing instance by IP</Button>} />
          <div className={tableBox}>
            <Table columns={hostColumns} rows={hostRows} rowKey={(h) => h.id} loading={!hosts.data && !hosts.error} empty={hosts.data ? noHostsMsg : undefined} />
          </div>
          <Pagination paging={hostPaging} total={sshHosts.length} noun="hosts" />
        </section>
      )}

      {dialog && (
        <ConnectionDialog providers={infos} onClose={() => setDialog(null)} onSaved={saved}
          connection={dialog.kind === "edit" ? dialog.connection : undefined}
          provider={dialog.kind === "adopt" ? "custom" : undefined} />
      )}
      {doomed && (
        <ConfirmDialog title={doomed.host ? "Delete SSH host" : "Delete connection"} confirmLabel="Delete" onClose={() => setDoomed(null)} onConfirm={() => remove(doomed)}
          body={doomed.host
            ? <>Delete host <b>{doomed.name}</b>? Its stored key, pinned host key, worker state and engine are removed. The machine itself is not touched.</>
            : <>Delete connection <b>{doomed.name}</b>? Stored credentials are removed. Instances in the cloud account are not touched.</>} />
      )}
    </div>
  );
}
