// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { useParams } from "next/navigation";
import { Ban, CircleCheck, CircleX, ClipboardCheck, Hourglass, Layers, Loader, Pause, Play, RotateCcw, SkipForward, Sigma } from "lucide-react";
import { Button, Page, PageHeader, Skeleton, toast } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";
import { ConfirmDialog } from "@/components/ml/ui";
import { send, useDocAccess, useFetch } from "../api";
import { projectCrumbs, useProjectCtx } from "../ProjectShell";
import { Card, CopyId, KeyValueList, LoadError, Notice, Stat, StatRow, StatusChip, TrendChart, fmtCost, fmtDuration, fmtNum, parseTime, whenShort } from "../ui";
import type { TrendSeries } from "@/components/quality/shared";
import type { BatchItem, BatchRecord, Page as PageOf } from "../types";
import { BatchItemsTable } from "./BatchItemsTable";
import { FailureDrilldown } from "./FailureDrilldown";
import { BatchProgress, LIVE_BATCH, RESUMABLE_BATCH, etaMs, finishedCount, fmtRate, isMoving, sourceSummary, throughputPerMinute } from "./shared";

const POLL_MS = 3000;
const SAMPLE = 500;
const MAX_BUCKETS = 60;
const BUCKET_CHOICES_MS = [10_000, 30_000, 60_000, 300_000, 900_000, 3_600_000];

/** Finished items per minute over time: counts per time bucket, filling quiet buckets with zero so the line shows pauses. */
function throughputSeries(done: BatchItem[], failed: BatchItem[]): TrendSeries[] {
  const stamps = (list: BatchItem[]) => list.map((i) => parseTime(i.finished_at)?.getTime()).filter((t): t is number => t !== undefined);
  const ok = stamps(done);
  const bad = stamps(failed);
  const all = [...ok, ...bad];
  if (all.length < 2) return [];
  const lo = Math.min(...all);
  const hi = Math.max(...all);
  const bucket = BUCKET_CHOICES_MS.find((b) => (hi - lo) / b <= MAX_BUCKETS) ?? BUCKET_CHOICES_MS[BUCKET_CHOICES_MS.length - 1];
  const first = Math.floor(lo / bucket) * bucket;
  const count = Math.floor((hi - first) / bucket) + 1;
  const points = (times: number[]): [number, number][] => {
    const counts = Array.from({ length: count }, () => 0);
    for (const t of times) counts[Math.floor((t - first) / bucket)]++;
    return counts.map((n, i) => [first + i * bucket, n / (bucket / 60000)]);
  };
  return [
    { name: "Succeeded", points: points(ok), tone: "ok" },
    ...(bad.length ? [{ name: "Failed", points: points(bad), tone: "err" as const }] : []),
  ];
}

type Action = "pause" | "resume" | "cancel" | "retry";

/** One batch: live progress and counts, the controls (pause, resume, cancel, retry failed), throughput, the failures by error and every item. */
export function BatchDetail() {
  const { project, reload: reloadProject } = useProjectCtx();
  const params = useParams<{ batch: string }>();
  const batchId = decodeURIComponent(params.batch);
  const access = useDocAccess();
  const [interval, setIntervalMs] = useState(0);
  const [busy, setBusy] = useState<Action | null>(null);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [itemStatus, setItemStatus] = useState("");
  const batch = useFetch<BatchRecord>(`/api/docintel/batches/${encodeURIComponent(batchId)}`, interval);
  const record = batch.data && batch.data.id === batchId ? batch.data : null;
  const live = !!record && isMoving(record);
  if (live !== interval > 0) setIntervalMs(live ? POLL_MS : 0);
  // The clock behind the speed and the time left ticks once a second while the batch runs.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!live) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [live]);

  const failedCount = record?.counts.failed ?? 0;
  const succeededCount = record?.counts.succeeded ?? 0;
  const failed = useFetch<PageOf<BatchItem>>(failedCount > 0 ? `/api/docintel/batches/${encodeURIComponent(batchId)}/items?status=failed&limit=${SAMPLE}` : null, interval);
  const succeeded = useFetch<PageOf<BatchItem>>(succeededCount > 0 ? `/api/docintel/batches/${encodeURIComponent(batchId)}/items?status=succeeded&limit=${SAMPLE}` : null, interval);
  const series = useMemo(() => throughputSeries(succeeded.data?.items ?? [], failed.data?.items ?? []), [succeeded.data, failed.data]);

  async function act(action: Action) {
    const path = encodeURIComponent(batchId);
    setBusy(action);
    try {
      if (action === "pause") await send<BatchRecord>("POST", `/api/docintel/batches/${path}/pause`);
      else if (action === "resume") await send<BatchRecord>("POST", `/api/docintel/batches/${path}/resume`);
      else if (action === "cancel") await send<BatchRecord>("POST", `/api/docintel/batches/${path}/cancel`);
      else await send<BatchRecord>("POST", `/api/docintel/batches/${path}/retry`);
      toast.success({ pause: "Pausing the batch", resume: "Resuming the batch", cancel: "Canceling the batch", retry: "Retrying the failed items" }[action]);
      batch.reload();
      failed.reload();
      succeeded.reload();
      reloadProject();
    } finally { setBusy(null); }
  }

  if (batch.error && !record) {
    return <Page><LoadError title="This batch could not be opened" message={batch.error} onRetry={batch.reload} /></Page>;
  }
  if (!record) {
    return (
      <Page>
        <Skeleton className="mb-3 h-3 w-56" />
        <div className="mb-5 flex items-center gap-3"><Skeleton className="size-10 rounded-[10px]" /><Skeleton className="h-6 w-64" /></div>
        <Skeleton className="mb-4 h-[70px] rounded-xl" /><Skeleton className="h-[300px] rounded-xl" />
      </Page>
    );
  }

  const { counts } = record;
  const canRun = !!access?.run;
  const title = record.name || `Batch ${record.id.slice(-6)}`;
  const total = counts.total ?? 0;
  const eta = etaMs(record, now);
  const rate = throughputPerMinute(record, now);
  const finished = finishedCount(counts);
  const refs = record.options as { schema_ref?: { id: string; version?: string | null } | null; taxonomy_ref?: { id: string; version?: string | null } | null; policy_ref?: { id: string; version?: string | null } | null; dry_run?: boolean };
  const refLine = (r: { id: string; version?: string | null } | null | undefined) => (r ? `${r.id}${r.version ? `@${r.version}` : ""}` : "Project default");
  const startedAt = parseTime(record.started_at);
  const duration = startedAt ? (parseTime(record.finished_at)?.getTime() ?? now) - startedAt.getTime() : null;
  const canPause = record.status === "queued" || record.status === "running";
  const canResume = RESUMABLE_BATCH.includes(record.status);
  const canCancel = canPause || canResume;
  const canRetry = failedCount > 0 && !LIVE_BATCH.includes(record.status);

  return (
    <Page>
      <PageHeader icon={<Layers />} iconHue="amber"
        breadcrumb={projectCrumbs(project, { label: "Batches", segment: "batches" }, title)}
        title={<span className="inline-flex items-center gap-2">{title}<StatusChip status={record.status} /></span>}
        description={`${sourceSummary(record.source)}. Started by ${record.created_by || "unknown"} ${whenShort(record.created_at)}.`}
        actions={<>
          <LearnMore doc="docintel" anchor="batches" />
          {canPause && <Button icon={<Pause />} loading={busy === "pause"} disabled={!canRun || busy !== null} onClick={() => void act("pause")}>Pause</Button>}
          {canResume && <Button variant="primary" icon={<Play />} loading={busy === "resume"} disabled={!canRun || busy !== null} onClick={() => void act("resume")}>Resume</Button>}
          {canRetry && <Button icon={<RotateCcw />} loading={busy === "retry"} disabled={!canRun || busy !== null} onClick={() => void act("retry")}>Retry failed ({fmtNum(failedCount)})</Button>}
          {canCancel && <Button variant="danger" icon={<Ban />} disabled={!canRun || busy !== null} onClick={() => setConfirmCancel(true)}>Cancel batch</Button>}
        </>} />

      <div className="flex flex-col gap-4">
        {record.error && <Notice tone="err"><div className="font-medium">This batch hit an error</div>{record.error.message ?? "No reason was recorded."}{canResume ? " Fix the cause, then resume it." : ""}</Notice>}
        {record.status === "interrupted" && !record.error && <Notice tone="warn">The server stopped while this batch was running. Resume it to continue with the remaining items.</Notice>}
        {record.status === "paused" && !record.error && <Notice tone="info">The batch is paused: items already running finish, nothing new starts. It also pauses by itself when failures pass the limit set when it was started. Resume it to continue.</Notice>}
        {record.status === "cancelling" && <Notice tone="warn">Canceling: running items finish, nothing new starts.</Notice>}
        {batch.error && <Notice tone="warn">The latest refresh failed ({batch.error}). The numbers below may be out of date.</Notice>}

        <Card title="Progress" hint={live ? "Refreshes every few seconds." : undefined}
          actions={<span className="text-[12px] tabular-nums text-[var(--muted)]">{total > 0 ? `${Math.round((finished / total) * 100)}% finished` : "No items yet"}</span>}>
          <BatchProgress counts={counts} />
          <div className="mt-2 flex flex-wrap gap-x-6 gap-y-1 text-[12px] text-[var(--muted)]">
            <span>Speed {fmtRate(rate)}</span>
            <span>{record.status === "running" ? (eta !== null ? `About ${fmtDuration(eta)} left` : "Estimating time left") : record.finished_at ? `Finished ${whenShort(record.finished_at)}` : record.started_at ? `Started ${whenShort(record.started_at)}` : "Not started"}</span>
            <span>Time {fmtDuration(duration)}</span>
          </div>
        </Card>

        <StatRow>
          <Stat label="Total" value={total} icon={<Sigma />} hue="blue" />
          <Stat label="Pending" value={counts.pending ?? 0} icon={<Hourglass />} hue="cyan" />
          <Stat label="Running" value={counts.running ?? 0} icon={<Loader />} hue="violet" />
          <Stat label="Succeeded" value={counts.succeeded ?? 0} icon={<CircleCheck />} hue="emerald" />
          <Stat label="Failed" value={counts.failed ?? 0} icon={<CircleX />} hue="rose" tone="err" />
          <Stat label="Skipped" value={counts.skipped ?? 0} icon={<SkipForward />} hue="amber" />
          {(counts.cancelled ?? 0) > 0 && <Stat label="Canceled" value={counts.cancelled ?? 0} icon={<Ban />} hue="rose" />}
          <Stat label="Needs review" value={counts.review ?? 0} icon={<ClipboardCheck />} hue="amber" tone="warn" />
        </StatRow>

        <div className="grid gap-4 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
          <Card title="Throughput" hint={`Finished items per minute${(succeeded.data?.total ?? 0) > SAMPLE || (failed.data?.total ?? 0) > SAMPLE ? `, from the first ${SAMPLE} of each outcome` : ""}.`}>
            <TrendChart series={series} height={170} ariaLabel="Throughput over time" format={(v) => `${v.toFixed(1)}/min`} empty="Throughput appears once two items have finished." />
          </Card>
          <Card title="Details">
            <KeyValueList rows={[
              ["Batch", <CopyId key="id" value={record.id} short={10} />],
              ["Source", sourceSummary(record.source)],
              ["Schema", refLine(refs.schema_ref)],
              ["Taxonomy", refLine(refs.taxonomy_ref)],
              ["Policy", refLine(refs.policy_ref)],
              ["Mode", refs.dry_run ? "Dry run" : "Live"],
              ["Limits", `${record.concurrency} at a time, ${record.rate_per_minute ? `${record.rate_per_minute}/min, ` : ""}${record.max_attempts} attempts`],
              ["Usage", `${fmtCost(record.usage.cost_usd)}, ${fmtNum(record.usage.tokens_in)} tokens in, ${fmtNum(record.usage.tokens_out)} out, ${fmtNum(record.usage.pages)} pages`],
            ]} />
          </Card>
        </div>

        {failedCount > 0 && <FailureDrilldown failed={failed.data} failedTotal={failedCount} projectId={project.id} error={failed.error} onRetry={failed.reload} />}

        <BatchItemsTable batchId={batchId} projectId={project.id} intervalMs={interval} status={itemStatus} onStatus={setItemStatus} />
      </div>

      {confirmCancel && (
        <ConfirmDialog title="Cancel batch" confirmLabel="Cancel batch"
          message={<>Cancel <strong>{title}</strong>? Items that are running finish, {fmtNum((counts.pending ?? 0))} waiting items will not be processed. Results already produced are kept.</>}
          onCancel={() => setConfirmCancel(false)}
          onConfirm={async () => { await act("cancel"); setConfirmCancel(false); }} />
      )}
    </Page>
  );
}
