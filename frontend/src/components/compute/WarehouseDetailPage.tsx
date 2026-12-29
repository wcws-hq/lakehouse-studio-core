// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { Lock, MoreHorizontal, Pencil, Play, Square, Warehouse } from "lucide-react";
import { api } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { Button, IconButton, Menu, Page, PageHeader, Skeleton, Tabs, toast } from "@/components/shell";
import ConfirmDialog from "./ConfirmDialog";
import Notice from "./Notice";
import ConnectionTab from "./warehouses/ConnectionTab";
import type { WhDetail } from "./warehouses/model";
import MonitoringTab from "./warehouses/MonitoringTab";
import OverviewTab from "./warehouses/OverviewTab";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import WarehouseDialog from "./WarehouseDialog";
import type { WarehouseMeta } from "./types";
import { WarehouseState, WarehouseType } from "./ui";

const TABS = [{ value: "overview", label: "Overview" }, { value: "connection", label: "Connection details" }, { value: "monitoring", label: "Monitoring" }] as const;
type Tab = (typeof TABS)[number]["value"];

const CRUMBS = [{ label: "Compute", href: "/compute" }, { label: "SQL warehouses", href: "/compute/sql-warehouses" }];

export default function WarehouseDetailPage({ id }: { id: string }) {
  const router = useRouter();
  const path = usePathname();
  const params = useSearchParams();
  const tab: Tab = TABS.find((t) => t.value === params.get("tab"))?.value ?? "overview";
  const [editing, setEditing] = useState(false);
  const [sharing, setSharing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [acting, setActing] = useState<"start" | "stop" | null>(null);
  const [fast, setFast] = useState(false);
  const wh = useFetch<WhDetail>(`/api/warehouses/${encodeURIComponent(id)}`, fast ? 1000 : 3000);
  const meta = useFetch<WarehouseMeta>("/api/warehouses/meta");
  const w = wh.data;
  const transitioning = w?.state === "Starting" || w?.state === "Stopping";
  if (transitioning !== fast) setFast(transitioning);
  const canManage = w?.my_level === "CAN_MANAGE";
  const canStart = canManage || w?.my_level === "CAN_MONITOR" || w?.my_level === "CAN_USE";

  async function act(action: "start" | "stop") {
    if (acting) return;
    setActing(action);
    try {
      await api(`/api/warehouses/${encodeURIComponent(id)}/${action}`, { method: "POST" });
      toast.success(action === "start" ? "Starting warehouse" : "Stopping warehouse", { description: w?.name });
      wh.reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setActing(null);
    }
  }

  const setTab = (t: Tab) => router.replace(t === "overview" ? path : `${path}?tab=${t}`, { scroll: false });

  if (!w) {
    return (
      <Page>
        <PageHeader breadcrumb={[...CRUMBS, { label: wh.error ? "Not found" : "Loading" }]} title={wh.error ? "SQL warehouse unavailable" : <Skeleton className="h-6 w-56" />} icon={<Warehouse />} iconHue="cyan" />
        {wh.error ? <Notice>{wh.error}</Notice> : <Skeleton className="h-32 w-full" />}
      </Page>
    );
  }

  return (
    <Page>
      <PageHeader breadcrumb={[...CRUMBS, { label: w.name }]} icon={<Warehouse />} iconHue="cyan"
        title={<span className="inline-flex items-center gap-3">{w.name}<WarehouseState state={w.state} /></span>}
        description={<span className="inline-flex flex-wrap items-center gap-2">Runs on <span className="mono text-[12px]">{w.engine}</span><WarehouseType type={w.type} />{w.size}</span>}
        actions={<>
          <FeedbackLink area="SQL warehouses" />
          <Button icon={<Lock />} onClick={() => setSharing(true)}>Permissions</Button>
          {canManage && <Button icon={<Pencil />} disabled={!meta.data || transitioning} onClick={() => setEditing(true)}>Edit</Button>}
          {canStart && w.state === "Stopped" && <Button variant="primary" icon={<Play />} loading={acting === "start"} onClick={() => act("start")}>Start</Button>}
          {canManage && w.state === "Running" && (
            <Button icon={<Square className="size-3! fill-current" />} loading={acting === "stop"} disabled={w.active_queries > 0} title={w.active_queries > 0 ? `${w.active_queries} queries are running` : undefined} onClick={() => act("stop")}>Stop</Button>
          )}
          {canStart && transitioning && <Button disabled loading>{w.state}</Button>}
          <Menu align="end" trigger={<IconButton label="More actions" icon={<MoreHorizontal />} tooltip={false} />} items={[
            { label: "Query history", href: `${path}?tab=monitoring#history` },
            { type: "separator" },
            { label: "Delete", danger: true, disabled: !canManage || transitioning, onSelect: () => setDeleting(true) },
          ]} />
        </>}
        tabs={<Tabs tabs={[...TABS]} value={tab} onChange={setTab} />} />
      {wh.error && <Notice className="mb-4">{wh.error}</Notice>}
      {tab === "overview" && <OverviewTab w={w} />}
      {tab === "connection" && <ConnectionTab w={w} />}
      {tab === "monitoring" && <MonitoringTab w={w} reloadWarehouse={wh.reload} />}
      {editing && meta.data && <WarehouseDialog meta={meta.data} warehouse={w} onClose={() => setEditing(false)} onSaved={wh.reload} />}
      {sharing && <ObjectAccessDialog open kind="warehouse" objectId={id} title={w.name} canEdit={canManage} onClose={() => setSharing(false)} />}
      {deleting && (
        <ConfirmDialog title="Delete SQL warehouse" confirmLabel="Delete" danger onClose={() => setDeleting(false)}
          onConfirm={async () => { await api(`/api/warehouses/${encodeURIComponent(id)}`, { method: "DELETE" }); toast.success("Warehouse deleted", { description: w.name }); router.push("/compute/sql-warehouses"); }}>
          Delete <b>{w.name}</b>? It stops first. Query history for this warehouse is removed.
        </ConfirmDialog>
      )}
    </Page>
  );
}
