// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { MoreHorizontal, Play, Plus, Square, User } from "lucide-react";
import { api } from "@/app/lib";
import type { Principal } from "@/components/admin/types";
import { useFetch } from "@/components/admin/ui";
import { Button, Chip, EmptyState, IconButton, Menu, SearchInput, Select, Table, toast, type Column } from "@/components/shell";
import ConfirmDialog from "./ConfirmDialog";
import Notice from "./Notice";
import WarehouseDialog from "./WarehouseDialog";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import type { Wh } from "./warehouses/model";
import type { WarehouseMeta } from "./types";
import { Pagination, Person, usePaging, WarehouseState, WarehouseType } from "./ui";

const ALL = "";
const STATES = ["Running", "Starting", "Stopping", "Stopped"];

/** The New menu opens this page with ?create=1 to start the create dialog. */
function CreateParam({ onOpen }: { onOpen: () => void }) {
  const params = useSearchParams();
  const router = useRouter();
  const path = usePathname();
  const want = params.get("create") === "1";
  useEffect(() => {
    if (!want) return;
    onOpen();
    router.replace(path);
  }, [want, onOpen, router, path]);
  return null;
}

/** The SQL warehouses table with its filter row. The page heading and padding come from the compute shell. */
export default function WarehousesList() {
  const [q, setQ] = useState("");
  const [mine, setMine] = useState(false);
  const [creator, setCreator] = useState(ALL);
  const [size, setSize] = useState(ALL);
  const [status, setStatus] = useState(ALL);
  const [creating, setCreating] = useState(false);
  const openCreate = useCallback(() => setCreating(true), []);
  const [editing, setEditing] = useState<Wh | null>(null);
  const [sharing, setSharing] = useState<Wh | null>(null);
  const [deleting, setDeleting] = useState<Wh | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [fast, setFast] = useState(false);
  const list = useFetch<Wh[]>("/api/warehouses", fast ? 1000 : 5000);
  const meta = useFetch<WarehouseMeta>("/api/warehouses/meta");
  const me = useFetch<Principal>("/api/settings/whoami");
  const all = list.data ?? [];
  const transitioning = all.some((w) => w.state === "Starting" || w.state === "Stopping");
  if (transitioning !== fast) setFast(transitioning);

  const rows = all.filter((w) =>
    w.name.toLowerCase().includes(q.trim().toLowerCase()) &&
    (!mine || w.created_by === me.data?.username) &&
    (creator === ALL || w.created_by === creator) && (size === ALL || w.size === size) && (status === ALL || w.state === status));
  const paging = usePaging(rows.length);
  const shown = rows.slice(paging.start, paging.start + paging.size);
  const canCreate = me.data?.permissions?.includes("warehouses.manage") ?? false;
  const running = all.filter((w) => w.state === "Running").length;
  const filtered = q.trim() !== "" || mine || creator !== ALL || size !== ALL || status !== ALL;

  async function act(w: Wh, action: "start" | "stop") {
    if (pending) return;
    setPending(w.id);
    try {
      await api(`/api/warehouses/${w.id}/${action}`, { method: "POST" });
      toast.success(action === "start" ? "Starting warehouse" : "Stopping warehouse", { description: w.name });
      list.reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setPending(null);
    }
  }

  const filter = <T,>(set: (v: T) => void) => (v: T) => { set(v); paging.reset(); };
  const error = list.error ?? meta.error ?? me.error;
  const createButton = (
    <Button variant="primary" icon={<Plus />} disabled={!meta.data || !canCreate} title={canCreate ? undefined : "Requires the warehouses.manage permission"} onClick={openCreate}>Create SQL warehouse</Button>
  );

  const columns: Column<Wh>[] = [
    { key: "state", header: "Status", width: "112px", cell: (w) => <WarehouseState state={w.state} /> },
    { key: "name", header: "Name", cell: (w) => (
      <div className="min-w-0 leading-5">
        <Link href={`/warehouses/${w.id}`} className="block truncate font-medium text-[var(--link)] hover:underline">{w.name}</Link>
        <div className="mono truncate text-[12px] text-[var(--muted)]">{w.engine}</div>
      </div>
    ) },
    { key: "creator", header: "Created by", width: "176px", cell: (w) => <Person name={w.created_by} /> },
    { key: "size", header: "Size", width: "84px", cell: (w) => w.size },
    { key: "clusters", header: "Clusters", width: "88px", cell: (w) => <span title="Active clusters / maximum clusters">{w.active_clusters} <span className="text-[var(--muted)]">/ {w.max_clusters}</span></span> },
    { key: "type", header: "Type", width: "114px", cell: (w) => <WarehouseType type={w.type} /> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "84px", align: "right", cell: (w) => {
      const transit = w.state === "Starting" || w.state === "Stopping";
      const canManage = w.my_level === "CAN_MANAGE";
      const canStart = canManage || w.my_level === "CAN_MONITOR" || w.my_level === "CAN_USE";
      return (
        <div className="flex items-center justify-end gap-1">
          {canStart && w.state === "Stopped" && <IconButton label="Start this SQL warehouse" icon={<Play />} size="sm" disabled={pending !== null} onClick={() => void act(w, "start")} />}
          {canManage && w.state === "Running" && (
            <IconButton label={w.active_queries > 0 ? "Stop this SQL warehouse (queries are running)" : "Stop this SQL warehouse"} icon={<Square className="size-3! fill-current" />} size="sm"
              disabled={pending !== null || w.active_queries > 0} onClick={() => void act(w, "stop")} />
          )}
          <Menu align="end" trigger={<IconButton label={`More actions for ${w.name}`} icon={<MoreHorizontal />} size="sm" tooltip={false} />} items={[
            { label: "Edit", disabled: !canManage || transit || !meta.data, onSelect: () => setEditing(w) },
            { label: "Permissions", onSelect: () => setSharing(w) },
            { label: "Query history", href: `/warehouses/${w.id}?tab=monitoring#history` },
            { type: "separator" },
            { label: "Delete", danger: true, disabled: !canManage || transit, onSelect: () => setDeleting(w) },
          ]} />
        </div>
      );
    } },
  ];

  return (
    <div className="flex flex-col gap-4">
      <Suspense fallback={null}><CreateParam onOpen={openCreate} /></Suspense>
      {error && <Notice>{error}</Notice>}
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <SearchInput value={q} onValueChange={filter(setQ)} placeholder="Filter SQL warehouses" aria-label="Filter SQL warehouses" />
          <Chip selected={mine} icon={<User />} onClick={() => filter(setMine)(!mine)}>Only my SQL warehouses</Chip>
          <Select aria-label="Created by" value={creator} onChange={filter(setCreator)} prefix={<span className="text-[var(--muted)]">Created by</span>}
            options={[{ value: ALL, label: "All" }, ...[...new Set(all.map((w) => w.created_by))].sort((a, b) => a.localeCompare(b)).map((c) => ({ value: c, label: c }))]} />
          <Select aria-label="Size" value={size} onChange={filter(setSize)} prefix={<span className="text-[var(--muted)]">Size</span>}
            options={[{ value: ALL, label: "All" }, ...(meta.data?.sizes ?? []).map((s) => ({ value: s.name, label: s.name }))]} />
          <Select aria-label="Status" value={status} onChange={filter(setStatus)} prefix={<span className="text-[var(--muted)]">Status</span>}
            options={[{ value: ALL, label: "All" }, ...STATES.map((s) => ({ value: s, label: s }))]} />
          {list.data && all.length > 0 && <span className="text-[12px] text-[var(--muted)] tnum">{all.length} total, {running} running</span>}
        </div>
        {createButton}
      </div>
      <div>
        <Table columns={columns} rows={shown} rowKey={(w) => w.id} loading={!list.data && !list.error}
          empty={filtered
            ? <EmptyState compact art="search" title="No SQL warehouses match your filters" description="Clear the filters to see every warehouse." />
            : <EmptyState art="data" title="No SQL warehouses yet"
              description={canCreate ? "Create a warehouse to run queries on one of your engines. Serverless warehouses start when a query arrives and stop when idle." : "Ask a workspace admin to create one."}
              action={canCreate ? createButton : undefined} />} />
        <Pagination paging={paging} total={rows.length} noun="SQL warehouses" />
      </div>
      {creating && meta.data && <WarehouseDialog meta={meta.data} warehouse={null} onClose={() => setCreating(false)} onSaved={list.reload} />}
      {editing && meta.data && <WarehouseDialog meta={meta.data} warehouse={editing} onClose={() => setEditing(null)} onSaved={list.reload} />}
      {sharing && <ObjectAccessDialog open kind="warehouse" objectId={sharing.id} title={sharing.name} canEdit={sharing.my_level === "CAN_MANAGE"} onClose={() => setSharing(null)} />}
      {deleting && (
        <ConfirmDialog title="Delete SQL warehouse" confirmLabel="Delete" danger onClose={() => setDeleting(null)}
          onConfirm={async () => { await api(`/api/warehouses/${deleting.id}`, { method: "DELETE" }); toast.success("Warehouse deleted", { description: deleting.name }); list.reload(); }}>
          Delete <b>{deleting.name}</b>? It stops first. Query history for this warehouse is removed.
        </ConfirmDialog>
      )}
    </div>
  );
}
