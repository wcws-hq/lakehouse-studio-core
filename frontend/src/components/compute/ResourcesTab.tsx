// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { CircleAlert, Cpu, MoreHorizontal, Plus, Power, Server } from "lucide-react";
import { api } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import { useHasPermission } from "@/components/auth/session";
import { Badge, Button, EmptyState, IconButton, Menu, SearchInput, Select, Table, toast, type BadgeTone, type Column, type MenuEntry } from "@/components/shell";
import ConfirmDialog from "./ConfirmDialog";
import CreateComputeDialog from "./CreateComputeDialog";
import Notice from "./Notice";
import ResourceDrawer, { ConfigDialog } from "./ResourceDrawer";
import type { ComputeResource, EngineInfo } from "./types";
import { EngineStatus, Pagination, StatCard, usePaging } from "./ui";

type Pending = { resource: ComputeResource; action: "unregister" | "delete" };

const ALL = "";
const STATUS_OPTIONS = [
  { value: ALL, label: "All statuses" }, { value: "ready", label: "Running" }, { value: "stopped", label: "Stopped" },
  { value: "unreachable", label: "Unreachable" }, { value: "unavailable", label: "Unavailable" }, { value: "unknown", label: "Not checked" },
];
const TYPE_TONE: Record<string, BadgeTone | "violet" | "cyan"> = { Embedded: "cyan", "Local server": "violet", "Local JVM": "warn", "Serverless pool": "violet", "Remote host": "info", "Remote PostgreSQL": "info" };

/** Compute resources: engines and, unless `engines` is set, registered SSH hosts. */
const NEEDS_MANAGE = "Creating compute needs the engines.manage permission. Ask an admin.";

export default function ResourcesTab({ engines = false }: { engines?: boolean }) {
  const res = useFetch<ComputeResource[]>("/api/compute/resources", 5000);
  const [q, setQ] = useState("");
  const [type, setType] = useState(ALL);
  const [status, setStatus] = useState(ALL);
  const [busy, setBusy] = useState<string | null>(null);
  const [open, setOpen] = useState<ComputeResource | null>(null);
  const [configuring, setConfiguring] = useState<EngineInfo | null>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const [creating, setCreating] = useState(false);
  const canManage = useHasPermission("engines.manage");

  const all = (res.data ?? []).filter((r) => !engines || r.kind === "engine");
  const needle = q.trim().toLowerCase();
  const rows = all.filter((r) =>
    `${r.name} ${r.engine ?? ""} ${r.type}`.toLowerCase().includes(needle) && (type === ALL || r.type === type) && (status === ALL || r.status === status));
  const paging = usePaging(rows.length);
  const shown = rows.slice(paging.start, paging.start + paging.size);
  const types = [...new Set(all.map((r) => r.type))].sort();
  const filtered = needle !== "" || type !== ALL || status !== ALL;
  const running = all.filter((r) => r.status === "ready").length;
  const attention = all.filter((r) => r.status === "unreachable" || r.status === "unavailable").length;

  async function act(r: ComputeResource, action: "start" | "stop" | "restart") {
    if (busy) return;
    setBusy(r.id);
    try {
      await api(`/api/engines/${encodeURIComponent(r.id)}/${action}`, { method: "POST" });
      toast.success(`${r.name} ${action === "start" ? "started" : action === "stop" ? "stopped" : "restarted"}`);
      res.reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(null);
    }
  }

  async function testConnection(r: ComputeResource) {
    if (busy) return;
    setBusy(r.id);
    try {
      const h = await api<{ status: string; detail: string; version: string | null; latency_ms: number | null }>(
        `/api/engines/${encodeURIComponent(r.id)}/test`, { method: "POST", body: JSON.stringify({ config: {} }) });
      const text = `${r.name}: ${h.status}. ${h.detail}${h.latency_ms == null ? "" : ` (${h.latency_ms} ms)`}`;
      if (h.status === "ready") toast.success(text); else toast.error(text);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(null);
    }
  }

  async function configure(r: ComputeResource) {
    try {
      setConfiguring(await api<EngineInfo>(`/api/engines/${encodeURIComponent(r.id)}`));
    } catch (e) {
      toast.error(e);
    }
  }

  async function confirm(p: Pending) {
    if (p.action === "unregister") await api(`/api/remote/hosts/${p.resource.host_id}/engine`, { method: "DELETE" });
    else await api(`/api/clouds/${p.resource.id}`, { method: "DELETE" });
    toast.success(p.action === "unregister" ? "Engine unregistered" : "Host deleted", { description: p.resource.name });
    res.reload();
  }

  function menuFor(r: ComputeResource): MenuEntry[] {
    const idle = busy !== null;
    const items: MenuEntry[] = [{ label: "View details", onSelect: () => setOpen(r) }];
    if (r.kind === "engine" && r.can_lifecycle && canManage) {
      if (r.status === "ready") {
        items.push({ label: "Stop", disabled: idle, onSelect: () => void act(r, "stop") }, { label: "Restart", disabled: idle, onSelect: () => void act(r, "restart") });
      } else {
        items.push({ label: "Start", disabled: idle || r.status === "unavailable", onSelect: () => void act(r, "start") });
      }
    }
    if (r.kind === "engine" && canManage) items.push({ label: "Test connection", disabled: idle, onSelect: () => void testConnection(r) });
    if (r.kind === "engine" && r.can_configure && canManage) items.push({ label: "Configure", onSelect: () => void configure(r) });
    if (r.host_id) items.push({ label: "Open host", href: `/compute/clouds/${r.host_id}` });
    const danger: MenuEntry[] = [];
    if (r.kind === "engine" && r.host_id) danger.push({ label: "Unregister engine", danger: true, onSelect: () => setPending({ resource: r, action: "unregister" }) });
    if (r.kind === "host") danger.push({ label: "Delete host", danger: true, onSelect: () => setPending({ resource: r, action: "delete" }) });
    return danger.length ? [...items, { type: "separator" }, ...danger] : items;
  }

  const columns: Column<ComputeResource>[] = [
    { key: "status", header: "Status", width: "112px", cell: (r) => <EngineStatus status={r.status} busy={busy === r.id} title={r.detail} /> },
    { key: "name", header: "Name", cell: (r) => (
      <div className="min-w-0 leading-5">
        <button type="button" className="block max-w-full truncate text-left font-medium text-[var(--link)] hover:underline" onClick={() => setOpen(r)}>{r.name}</button>
        {r.address && <div className="mono truncate text-[12px] text-[var(--muted)]">{r.address}</div>}
      </div>
    ) },
    { key: "type", header: "Type", width: "134px", cell: (r) => <Badge tone={TYPE_TONE[r.type] ?? "neutral"}>{r.type}</Badge> },
    { key: "version", header: "Version", width: "100px", cell: (r) => r.version ?? <span className="text-[var(--faint)]">None</span> },
    { key: "warehouses", header: "SQL warehouses", width: "116px", align: "right", cell: (r) => r.kind !== "engine" ? <span className="text-[var(--faint)]">None</span>
      : r.warehouses > 0 ? <Link href="/compute/sql-warehouses" className="text-[var(--link)] hover:underline">{r.warehouses}</Link> : <span className="text-[var(--muted)]">0</span> },
    { key: "creator", header: "Creator", width: "128px", cell: (r) => r.creator },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "48px", align: "right", cell: (r) => (
      <Menu align="end" trigger={<IconButton label={`Actions for ${r.name}`} icon={<MoreHorizontal />} size="sm" tooltip={false} />} items={menuFor(r)} />
    ) },
  ];

  return (
    <div className="flex flex-col gap-4">
      {!engines && (
        <div className="grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-3">
          <StatCard icon={<Cpu />} hue="blue" label="Compute resources" value={res.data ? all.length : "-"} />
          <StatCard icon={<Power />} hue="emerald" label="Running" value={res.data ? running : "-"} />
          <StatCard icon={<Server />} hue="violet" label="Registered hosts" value={res.data ? all.filter((r) => r.kind === "host").length : "-"} />
          <StatCard icon={<CircleAlert />} hue={attention > 0 ? "rose" : "amber"} label="Need attention" value={res.data ? attention : "-"} />
        </div>
      )}
      {res.error && <Notice>{res.error}</Notice>}
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <SearchInput value={q} onValueChange={(v) => { setQ(v); paging.reset(); }} placeholder={engines ? "Filter engines" : "Filter compute resources"} aria-label="Filter compute resources" />
          <Select aria-label="Type" value={type} onChange={(v) => { setType(v); paging.reset(); }} prefix={<span className="text-[var(--muted)]">Type</span>}
            options={[{ value: ALL, label: "All" }, ...types.map((t) => ({ value: t, label: t }))]} />
          <Select aria-label="Status" value={status} onChange={(v) => { setStatus(v); paging.reset(); }} prefix={<span className="text-[var(--muted)]">Status</span>} options={STATUS_OPTIONS} />
        </div>
        {!engines && <Button variant="primary" icon={<Plus />} disabled={!canManage} title={canManage ? undefined : NEEDS_MANAGE} onClick={() => setCreating(true)}>Create compute</Button>}
      </div>
      <div>
        <Table columns={columns} rows={shown} rowKey={(r) => `${r.kind}:${r.id}`} loading={!res.data && !res.error}
          empty={filtered
            ? <EmptyState compact art="search" title="No compute resources match the filters" description="Clear the filters to see every engine and host." />
            : <EmptyState art="data" title={engines ? "No engines are registered" : "No compute resources yet"}
              description={engines ? "Engines that run SQL appear here once they are registered." : "Create compute on a registered host to run engines of your own."}
              action={engines ? undefined : <Button variant="primary" icon={<Plus />} disabled={!canManage} title={canManage ? undefined : NEEDS_MANAGE} onClick={() => setCreating(true)}>Create compute</Button>} />} />
        <Pagination paging={paging} total={rows.length} noun="resources" />
      </div>

      {open && <ResourceDrawer resource={open} onClose={() => setOpen(null)} onConfigure={(e) => { setOpen(null); setConfiguring(e); }} />}
      {configuring && <ConfigDialog key={configuring.name} engine={configuring} onClose={() => setConfiguring(null)} onSaved={res.reload} />}
      {creating && <CreateComputeDialog onClose={() => setCreating(false)} />}
      {pending && (
        <ConfirmDialog title={pending.action === "delete" ? "Delete host" : "Unregister engine"} confirmLabel={pending.action === "delete" ? "Delete" : "Unregister"} danger
          onClose={() => setPending(null)} onConfirm={() => confirm(pending)}>
          {pending.action === "delete"
            ? <>Delete host <b>{pending.resource.name}</b>? Its stored key, pinned host key, worker state and engine are removed. The machine itself is not touched.</>
            : <>Unregister engine <b>{pending.resource.name}</b>? SQL warehouses or jobs that use it stop working. The installation stays on the host and can be registered again.</>}
        </ConfirmDialog>
      )}
    </div>
  );
}
