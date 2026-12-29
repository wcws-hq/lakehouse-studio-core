// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { useParams } from "next/navigation";
import { Activity, Archive, Cpu, LayoutDashboard, MoreVertical, Network, Play, Share2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, Menu, Page, PageHeader, Skeleton, Tabs, toast, type Hue } from "@/components/shell";
import { Banner, ConfirmDialog, useFetch } from "@/components/ml/ui";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { useAdaptiveFetch } from "@/components/jobs/extra";
import { RegisterModelDialog } from "./RegisterModelDialog";
import { RunArtifacts } from "./RunArtifacts";
import { RunMetrics } from "./RunMetrics";
import { RunOverview } from "./RunOverview";
import { TracesTab } from "./traces/TracesTab";
import { ErrorState, RunStatus } from "./parts";
import { RunTitle } from "./run/RunTitle";
import type { History, RunExtras } from "./run/types";
import { enc, type RunDetailData } from "./types";

type Tab = "overview" | "metrics" | "system" | "traces" | "artifacts";

const TABS: { value: Tab; label: React.ReactNode }[] = [
  { value: "overview", label: <><LayoutDashboard size={14} />Overview</> },
  { value: "metrics", label: <><Activity size={14} />Model metrics</> },
  { value: "system", label: <><Cpu size={14} />System metrics</> },
  { value: "traces", label: <><Network size={14} />Traces</> },
  { value: "artifacts", label: <><Archive size={14} />Artifacts</> },
];

const STATUS_HUE: Record<string, Hue> = { FINISHED: "emerald", RUNNING: "blue", FAILED: "rose", KILLED: "rose" };

export function RunDetail() {
  const { id, runId } = useParams<{ id: string; runId: string }>();
  const run = useAdaptiveFetch<RunDetailData>(`/api/experiments/runs/${enc(runId)}`, (d) => (d?.status === "RUNNING" ? 5000 : 0));
  const extras = useFetch<RunExtras>(`/api/run-detail/${enc(runId)}`);
  const [tab, setTab] = useState<Tab>("overview");
  const needsHistory = tab === "metrics" || tab === "system";
  const history = useFetch<History>(needsHistory ? `/api/experiments/runs/${enc(runId)}/metrics` : null, run.data?.status === "RUNNING" ? 5000 : 0);
  const [register, setRegister] = useState<{ modelId: string | null } | null>(null);
  const [share, setShare] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [openModel, setOpenModel] = useState<string | null>(null);
  const r = run.data;
  const deleted = r?.lifecycle_stage === "deleted";
  const experimentId = r?.experiment_id ?? id;

  async function restore() {
    try { await api(`/api/experiments/runs/${enc(runId)}/restore`, { method: "POST" }); toast.success("Run restored"); run.reload(); } catch (e) { toast.error(e); }
  }

  const reloadAll = () => { run.reload(); extras.reload(); };

  return (
    <Page>
      <PageHeader
        breadcrumb={[{ label: "Experiments", href: "/experiments" }, { label: r?.experiment_name ?? experimentId, href: `/experiments/${enc(experimentId)}` }, { label: r?.name || runId.slice(0, 8) }]}
        icon={<Play />} iconHue={(r && STATUS_HUE[r.status]) || "violet"}
        title={r
          ? <span className="flex min-w-0 items-center gap-3">
            <RunTitle value={r.name || r.run_id.slice(0, 8)} disabled={deleted} onSave={async (name) => { await api(`/api/experiments/runs/${enc(runId)}`, { method: "PATCH", body: JSON.stringify({ name }) }); toast.success("Run renamed"); run.reload(); }} />
            <span className="flex shrink-0 items-center gap-2 text-[13px] font-normal tracking-normal"><RunStatus status={r.status} />{deleted && <Badge tone="neutral">Deleted</Badge>}</span>
          </span>
          : "Run"}
        actions={r && (
          <>
            <Button icon={<Share2 />} onClick={() => setShare(true)}>Share</Button>
            {r.models.length > 0 && !deleted && <Button variant="primary" onClick={() => setRegister({ modelId: null })}>Register model</Button>}
            <Menu align="end" trigger={<IconButton label="More actions" icon={<MoreVertical />} />}
              items={deleted ? [{ label: "Restore run", onSelect: () => void restore() }] : [{ label: "Delete run", danger: true, onSelect: () => setConfirmDelete(true) }]} />
          </>
        )}
        tabs={r ? <Tabs tabs={TABS} value={tab} onChange={setTab} /> : undefined} />

      {run.error && !r && <ErrorState title="Could not load this run" message={run.error} onRetry={run.reload} />}
      {run.error && r && <Banner tone="warn">The run could not be refreshed: {run.error}</Banner>}
      {deleted && <Banner tone="warn"><div className="flex items-center justify-between gap-3"><span>This run is in the deleted view. Restore it to edit or compare it.</span><Button onClick={() => void restore()}>Restore</Button></div></Banner>}

      {!r && !run.error && (
        <div role="status" aria-label="Loading run" className="space-y-4 py-2">
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-[66px]" />)}</div>
          <Skeleton className="h-72 w-full" />
        </div>
      )}
      {r && (
        <>
          {tab === "overview" && <RunOverview run={r} extras={extras.data} extrasError={extras.error} onChanged={reloadAll} onOpenModel={(m) => { setOpenModel(m); setTab("artifacts"); }} />}
          {(tab === "metrics" || tab === "system") && <RunMetrics key={tab} kind={tab === "system" ? "system" : "model"} history={history.data} error={history.error} running={r.status === "RUNNING"} />}
          {tab === "traces" && <TracesTab experimentId={experimentId} experimentName={r.experiment_name} runId={runId} />}
          {tab === "artifacts" && (
            <RunArtifacts runId={runId} models={extras.data?.models ?? null} modelsError={extras.error} openModel={openModel} canRegister={!deleted}
              onRegister={(modelId) => setRegister({ modelId })} />
          )}
        </>
      )}

      {register && r && <RegisterModelDialog run={r} modelId={register.modelId} onClose={() => setRegister(null)} onRegistered={() => { setRegister(null); extras.reload(); }} />}
      {share && r && <ObjectAccessDialog open kind="experiment" objectId={r.experiment_id} title={r.experiment_name} onClose={() => setShare(false)} />}
      {confirmDelete && (
        <ConfirmDialog title="Delete run?" confirmLabel="Delete" message={<>Moves <b className="text-[var(--text)]">{r?.name}</b> to the deleted view. You can restore it later.</>}
          onCancel={() => setConfirmDelete(false)} onConfirm={async () => { await api(`/api/experiments/runs/${enc(runId)}`, { method: "DELETE" }); toast.success("Run deleted"); setConfirmDelete(false); run.reload(); }} />
      )}
    </Page>
  );
}
