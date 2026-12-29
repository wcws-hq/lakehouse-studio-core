// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { ArrowLeft, History, ListChecks, TrendingUp } from "lucide-react";
import { pathFor } from "@/components/catalog/api";
import { Badge, Button, Dialog, EmptyState, Skeleton, Table, type Column } from "@/components/shell";
import { Card, StatusBadge, pct, useFetch, when } from "../shared";
import { RunNotes, RunResults, RunSummary } from "./RunResults";
import { SuiteActions } from "./SuiteActions";
import { SuiteTrend } from "./SuiteTrend";
import { checksLabel, type Run, type Suite } from "./model";

const RUN_LABEL: Record<Run["status"], string> = { passed: "Passed", warning: "Warnings", failed: "Failed", error: "Could not run" };

function OldRun({ suite, runId, onClose }: { suite: Suite; runId: string; onClose: () => void }) {
  const res = useFetch<Run>(`/api/quality/runs/${runId}`);
  return (
    <Dialog title="Run details" width={900} onClose={onClose} description={res.data ? when(res.data.started_at) : undefined}>
      {res.error ? <div role="alert" className="text-[var(--err)]">{res.error}</div>
        : !res.data ? <Skeleton className="h-[120px] w-full" />
        : <div className="flex flex-col gap-3"><RunSummary run={res.data} /><RunNotes run={res.data} /><RunResults suite={suite} run={res.data} /></div>}
    </Dialog>
  );
}

/** One suite: its latest results, pass rate trend, run history and actions. */
export function SuiteDetail({ id, onBack, onDeleted }: { id: string; onBack: () => void; onDeleted: () => void }) {
  const suite = useFetch<Suite>(`/api/quality/suites/${id}`);
  const runs = useFetch<{ runs: Run[] }>(`/api/quality/suites/${id}/runs?limit=30`);
  const [open, setOpen] = useState<string | null>(null);
  const s = suite.data;
  const reload = () => { suite.reload(); runs.reload(); };

  if (suite.error) return <EmptyState title="This suite could not be loaded" description={suite.error} action={<Button onClick={onBack}>Back to all suites</Button>} />;
  if (!s) return <Skeleton className="h-[240px] w-full" />;

  const columns: Column<Run>[] = [
    { key: "at", header: "Started", width: "190px", cell: (r) => when(r.started_at) },
    { key: "status", header: "Status", width: "130px", cell: (r) => <StatusBadge status={r.status}>{RUN_LABEL[r.status]}</StatusBadge> },
    { key: "rate", header: "Pass rate", width: "100px", cell: (r) => pct(r.pass_rate, 0) },
    { key: "failed", header: "Failed", width: "80px", cell: (r) => `${r.failed} of ${r.evaluated}` },
    { key: "rows", header: "Rows checked", width: "130px", cell: (r) => <>{r.rows_checked.toLocaleString()}{r.sampled && <span className="text-[var(--muted)]"> (sample)</span>}</> },
    { key: "trigger", header: "Started by", cell: (r) => (r.trigger === "schedule" ? "Schedule" : r.trigger === "job" ? "Job task" : r.actor) },
  ];

  return (
    <div className="flex flex-col gap-4">
      <div>
        <Button variant="ghost" size="sm" icon={<ArrowLeft />} onClick={onBack} className="-ml-2">All suites</Button>
        <div className="mt-2 flex flex-wrap items-start gap-x-4 gap-y-3">
          <div className="min-w-0 flex-1 basis-[420px]">
            <h2 className="flex flex-wrap items-center gap-2 text-[18px] font-semibold leading-7 tracking-[-0.01em]"><span className="min-w-0 break-words">{s.name}</span>{s.latest ? <StatusBadge status={s.latest.status}>{RUN_LABEL[s.latest.status]}</StatusBadge> : <Badge>Not run</Badge>}</h2>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[var(--muted)]">
              <Link className="mono text-[var(--link)] hover:underline" href={pathFor(s.table_fqn)}>{s.table_fqn}</Link>
              <span>Owner {s.owner}</span>
              <span>{checksLabel(s.expectations.length)}</span>
              <span>{s.cron ? <>Schedule <span className="mono">{s.cron}</span> {s.timezone}{s.paused ? " (paused)" : s.next_run_at ? `, next ${when(s.next_run_at)}` : ""}</> : "No schedule"}</span>
              {!s.notify && <Badge>Alerts off</Badge>}
            </div>
            {s.description && <div className="mt-1.5 break-words">{s.description}</div>}
          </div>
          <SuiteActions suite={s} onChanged={reload} onDeleted={onDeleted} />
        </div>
      </div>

      {s.latest ? (
        <Card title="Latest run" icon={<ListChecks />} hue="emerald" hint="Result of each check in the most recent run.">
          <div className="flex flex-col gap-3">
            <RunSummary run={s.latest} />
            <RunNotes run={s.latest} />
            <RunResults suite={s} run={s.latest} />
          </div>
        </Card>
      ) : (
        <Card><EmptyState compact art="chart" title="This suite has not run yet" description="Run it now to see which checks pass. Results are kept as history." /></Card>
      )}

      <Card title="Pass rate, last 30 days" icon={<TrendingUp />} hue="cyan">
        <SuiteTrend key={s.latest?.id ?? "none"} suiteId={s.id} height={200} />
      </Card>

      <Card title="Run history" icon={<History />} hue="violet" hint="Select a run to see how each check did at that time." flush>
        <Table columns={columns} rows={runs.data?.runs ?? []} rowKey={(r) => r.id} onRowClick={(r) => setOpen(r.id)} loading={!runs.data && !runs.error} error={runs.error}
          empty={<div className="py-6 text-center text-[var(--muted)]">No runs yet.</div>} />
      </Card>
      {open && <OldRun suite={s} runId={open} onClose={() => setOpen(null)} />}
    </div>
  );
}
