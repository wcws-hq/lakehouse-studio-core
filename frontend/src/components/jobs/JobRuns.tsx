// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { EmptyState } from "@/components/shell";
import { StatusBadge, cx, fmtDuration, statusOf } from "./ui";
import { useAdaptiveFetch, useNow } from "./extra";
import { DataGrid, type GridColumn } from "./table";
import { fmtStart } from "./runMeta";
import { RunAsCell } from "./RunAs";
import { isActive, runDuration, startOf, triggerLabel, type Run } from "./types";

/** One status bar per task, in definition order. */
function TaskDots({ run }: { run: Run }) {
  return (
    <div className="flex items-center gap-1">
      {run.tasks.map((t) => {
        const st = statusOf(t.status);
        return (
          <span key={t.task_key} title={`${t.task_key}: ${st.label}`} aria-label={`${t.task_key}: ${st.label}`}
            className={cx("h-4 w-1.5 rounded-full", t.status === "running" && "animate-pulse")}
            style={{ background: st.color, opacity: t.status === "pending" ? 0.4 : 1, boxShadow: st.tone === "neutral" ? undefined : `0 0 8px -2px ${st.color}` }} />
        );
      })}
    </div>
  );
}

/** Runs of a single job; polls every 2s while any run is active. */
export function JobRuns({ jobId }: { jobId: number }) {
  const router = useRouter();
  const runs = useAdaptiveFetch<Run[]>(`/api/jobs/runs?job_id=${jobId}&limit=100`, (d) => (d?.some((r) => isActive(r.status)) ? 2000 : 10000));
  const active = runs.data?.some((r) => isActive(r.status)) ?? false;
  const now = useNow(1000, active);

  const columns: GridColumn<Run>[] = [
    { id: "start", label: "Start time", width: 220, required: true,
      cell: (r) => <Link href={`/jobs/${jobId}/runs/${r.id}`} className="font-medium text-[var(--link)] hover:underline" onClick={(e) => e.stopPropagation()}>{fmtStart(startOf(r))}</Link> },
    { id: "run_id", label: "Run ID", width: 100, cell: (r) => r.id },
    { id: "launched", label: "Launched", width: 140, cell: (r) => triggerLabel(r.trigger) },
    { id: "run_as", label: "Run as", width: 220, cell: (r) => <RunAsCell run={r} /> },
    { id: "duration", label: "Duration", width: 140, cell: (r) => fmtDuration(runDuration(r, now)) },
    { id: "status", label: "Status", width: 160, cell: (r) => <StatusBadge status={r.status} /> },
    { id: "tasks", label: "Tasks", width: 200, cell: (r) => <TaskDots run={r} /> },
  ];

  return (
    <DataGrid<Run> storageKey="job-runs" columns={columns} rows={runs.data} rowKey={(r) => String(r.id)} rowHeight={33}
      error={runs.error} onRetry={runs.reload} onRowClick={(r) => router.push(`/jobs/${jobId}/runs/${r.id}`)}
      empty={<EmptyState art="chart" title="No runs yet" description="Use Run now to start the first run of this job. Scheduled and triggered runs show up here too." />} />
  );
}
