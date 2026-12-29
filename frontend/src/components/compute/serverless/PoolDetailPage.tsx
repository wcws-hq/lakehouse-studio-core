// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { Pencil, Play, Rocket, Trash2, Zap } from "lucide-react";
import { api } from "@/app/lib";
import { Breadcrumb, Button, PageHeader, Skeleton, Tabs, toast, type TabItem } from "@/components/shell";
import { useHasPermission } from "@/components/auth/session";
import ClustersTab from "./ClustersTab";
import DeletePoolDialog from "./DeletePoolDialog";
import EventsTab from "./EventsTab";
import { isCloud, NEEDS_MANAGE } from "./format";
import Notice from "../Notice";
import PoolDialog from "./PoolDialog";
import PoolSummary from "./PoolSummary";
import RunDialog from "./RunDialog";
import RunNowDialog from "./RunNowDialog";
import RunsTab from "./RunsTab";
import SkyTab from "./SkyTab";
import { PoolStateBadge } from "./StateBadge";
import type { Estimate, Meta, PoolDetail } from "./types";
import { useLoad } from "./useLoad";

type Tab = "clusters" | "runs" | "events" | "sky";
type Dialog = "run" | "edit" | "delete" | null;

export default function PoolDetailPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const base = `/api/serverless/pools/${encodeURIComponent(id)}`;
  const pool = useLoad<PoolDetail>(base, (d) => (d && (d.state === "INIT" || d.active_runs > 0) ? 5000 : 15000));
  const meta = useLoad<Meta>("/api/serverless/meta");
  const estimate = useLoad<Estimate>(`${base}/estimate`);
  const [tab, setTab] = useState<Tab>("clusters");
  const [dialog, setDialog] = useState<Dialog>(null);
  const [runId, setRunId] = useState<number | null>(null);
  const [starting, setStarting] = useState(false);
  const canManage = useHasPermission("engines.manage");

  const p = pool.data;
  const crumbs = [{ label: "Compute", href: "/compute" }, { label: "Serverless", href: "/compute/serverless" }];
  if (!p) {
    return (
      <div>
        <Breadcrumb items={[...crumbs, { label: "Pool" }]} className="mb-3" />
        {pool.error ? <Notice>{pool.error}</Notice> : <div role="status" aria-label="Loading" className="flex flex-col gap-3"><Skeleton className="h-8 w-72" /><Skeleton className="h-24 w-full" /><Skeleton className="h-40 w-full" /></div>}
      </div>
    );
  }

  const interval = p.state === "INIT" || p.active_runs > 0 ? 5000 : 15000;
  const start = async () => {
    setStarting(true);
    try {
      await api(`${base}/start`, { method: "POST" });
      toast.success(`Starting ${p.name}`);
    } catch (e) {
      toast.error(e);
    }
    setStarting(false);
    pool.reload();
  };
  const tabs: TabItem<Tab>[] = [
    { value: "clusters", label: "Clusters", count: p.clusters },
    { value: "runs", label: "Runs" },
    { value: "events", label: "Events" },
    ...(isCloud(p.kind) ? [{ value: "sky" as const, label: "SkyPilot" }] : []),
  ];

  return (
    <div>
      <PageHeader icon={<Zap />} iconHue="rose" breadcrumb={[...crumbs, { label: p.name }]}
        title={<span className="inline-flex items-center gap-3">{p.name}<PoolStateBadge pool={p} /></span>}
        description={`Engine name for SQL warehouses: ${p.engine}`}
        actions={<>
          <Button icon={<Play />} loading={starting} disabled={!canManage} title={canManage ? undefined : NEEDS_MANAGE} onClick={start}>Start</Button>
          <Button variant="primary" icon={<Rocket />} disabled={!canManage} title={canManage ? undefined : NEEDS_MANAGE} onClick={() => setDialog("run")}>Run something</Button>
          <Button icon={<Pencil />} disabled={!canManage} title={canManage ? undefined : NEEDS_MANAGE} onClick={() => { meta.reload(); setDialog("edit"); }}>Edit</Button>
          <Button variant="danger" icon={<Trash2 />} disabled={!canManage} title={canManage ? undefined : NEEDS_MANAGE} onClick={() => setDialog("delete")}>Delete</Button>
        </>} />
      <div className="flex flex-col gap-3">
        {pool.error && <Notice tone="warn">Could not refresh this pool: {pool.error}</Notice>}
        {p.guard_blocking && <Notice tone="warn">Spend today has reached the daily limit, so launches and runs are refused until the UTC day changes or the limit is raised.</Notice>}
        {p.connection_missing && <Notice tone="warn">The connection this pool used no longer exists. Edit the pool and choose another connection before starting it.</Notice>}
        <PoolSummary pool={p} meta={meta.data} estimate={estimate} />
        <Tabs tabs={tabs} value={tab} onChange={setTab} className="mt-2" />
        {tab === "clusters" && <ClustersTab pool={p} interval={interval} onChanged={pool.reload} onOpenRun={setRunId} />}
        {tab === "runs" && <RunsTab pool={p} interval={interval} onOpenRun={setRunId} />}
        {tab === "events" && <EventsTab pool={p} interval={interval} />}
        {tab === "sky" && <SkyTab pool={p} />}
      </div>
      {dialog === "run" && <RunNowDialog pool={p} onClose={() => setDialog(null)} onStarted={(rid) => { setDialog(null); setTab("runs"); setRunId(rid); pool.reload(); }} />}
      {dialog === "edit" && meta.data && <PoolDialog meta={meta.data} pool={p} onClose={() => setDialog(null)} onSaved={() => { setDialog(null); pool.reload(); estimate.reload(); }} />}
      {dialog === "delete" && <DeletePoolDialog pool={p} onClose={() => setDialog(null)} onDeleted={() => router.push("/compute/serverless")} />}
      {runId !== null && <RunDialog runId={runId} onClose={() => setRunId(null)} onChanged={pool.reload} />}
    </div>
  );
}
