// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, EmptyState, Table, type Column } from "@/components/shell";
import { ErrorBox, useAdaptiveFetch } from "./extra";
import { LogPane } from "./LogPane";
import { StatusBadge, fmtDuration, statusOf } from "./ui";
import { isActive, runDuration, type Iteration, type IterationCounts, type IterationPage, type TaskRun } from "./types";

const PAGE = 50;
const POLL_MS = 2000;
const STATUSES = ["success", "failed", "running", "pending", "cancelled", "skipped"] as const;

/** An iteration's input as one line of text. */
const inputText = (v: unknown) => (typeof v === "string" ? v : JSON.stringify(v));

const duration = (i: Iteration, now: number) => fmtDuration(runDuration(i, now));

function Counts({ counts }: { counts: IterationCounts }) {
  return (
    <dl className="flex flex-wrap gap-2">
      <div className="rounded-lg border border-[var(--divider)] bg-[var(--panel)] px-3 py-1.5">
        <dd className="tnum text-[16px] font-semibold leading-5">{counts.total}</dd>
        <dt className="text-[12px] text-[var(--muted)]">Total</dt>
      </div>
      {STATUSES.map((s) => (
        <div key={s} className="rounded-lg border border-[var(--divider)] bg-[var(--panel)] px-3 py-1.5" style={counts[s] > 0 ? { borderColor: statusOf(s).color } : undefined}>
          <dd className="tnum text-[16px] font-semibold leading-5" style={counts[s] > 0 ? { color: statusOf(s).color } : undefined}>{counts[s]}</dd>
          <dt className="text-[12px] text-[var(--muted)]">{statusOf(s).label}</dt>
        </div>
      ))}
    </dl>
  );
}

function IterationDialog({ runId, item, canViewLogs, now, onClose }: { runId: number; item: Iteration; canViewLogs: boolean; now: number; onClose: () => void }) {
  const active = isActive(item.status);
  const values = Object.entries(item.values ?? {});
  const columns: Column<[string, string]>[] = [
    { key: "name", header: "Name", width: "30%", cell: ([k]) => <span className="mono text-[12px]">{k}</span> },
    { key: "value", header: "Value", cell: ([, v]) => <span className="mono text-[12px]" title={v}>{v}</span> },
  ];
  return (
    <Dialog title={`Iteration ${item.index}`} description={<span className="mono text-[12px]">{item.task_key}</span>} width={760} onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}>
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[var(--muted)]">
          <StatusBadge status={item.status} />
          <span>Attempt {item.attempt}</span>
          <span>{duration(item, now)}</span>
        </div>
        {item.error && <ErrorBox>{item.error}</ErrorBox>}
        <section>
          <h4 className="mb-1 font-semibold">Input</h4>
          <pre className="mono max-h-40 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--divider)] bg-[var(--bg)] p-3 text-[12px] leading-5">{typeof item.input === "string" ? item.input : JSON.stringify(item.input, null, 2)}</pre>
        </section>
        {values.length > 0 && (
          <section>
            <h4 className="mb-1 font-semibold">Task values</h4>
            <div className="overflow-hidden rounded-xl border border-[var(--divider)] bg-[var(--panel)]">
              <Table<[string, string]> columns={columns} rows={values} rowKey={([k]) => k} maxHeight={220} />
            </div>
          </section>
        )}
        <section>
          <h4 className="mb-1 font-semibold">Log</h4>
          {canViewLogs
            ? <LogPane key={`${runId}:${item.task_key}`} runId={runId} taskKey={item.task_key} polling={active} finished={!active} />
            : <p className="text-[var(--muted)]">Logs are open to people with Can manage run on this job. Ask an owner or admin for that access.</p>}
        </section>
      </div>
    </Dialog>
  );
}

/** One page of iterations. Mounted per filter and page, so changing either shows the loading state instead of the previous rows. */
function IterationPageView({ runId, taskKey, failedOnly, offset, polling, canViewLogs, now, onPage }: {
  runId: number; taskKey: string; failedOnly: boolean; offset: number; polling: boolean; canViewLogs: boolean; now: number; onPage: (offset: number) => void;
}) {
  const path = `/api/jobs/runs/${runId}/tasks/${encodeURIComponent(taskKey)}/iterations?status=${failedOnly ? "failed" : ""}&offset=${offset}&limit=${PAGE}`;
  const page = useAdaptiveFetch<IterationPage>(path, () => (polling ? POLL_MS : 0));
  const [open, setOpen] = useState<number | null>(null);
  const data = page.data;
  const opened = data?.items.find((i) => i.index === open);

  const columns: Column<Iteration>[] = [
    { key: "index", header: "#", width: "64px", cell: (i) => <span className="tnum">{i.index}</span> },
    { key: "input", header: "Input", width: "220px", cell: (i) => <span className="mono block truncate text-[12px]" title={inputText(i.input)}>{inputText(i.input)}</span> },
    { key: "status", header: "Status", width: "130px", cell: (i) => <StatusBadge status={i.status} /> },
    { key: "duration", header: "Duration", width: "100px", cell: (i) => duration(i, now) },
    { key: "attempt", header: "Attempt", width: "80px", cell: (i) => <span className="tnum">{i.attempt}</span> },
    { key: "error", header: "Error", cell: (i) => <span className="block truncate text-[var(--err)]" title={i.error ?? undefined}>{i.error ?? ""}</span> },
  ];

  const to = data ? data.offset + data.items.length : 0;
  return (
    <div>
      {page.error && (
        <div className="mb-2 flex flex-wrap items-start gap-2">
          <div className="min-w-0 flex-1"><ErrorBox>{page.error}</ErrorBox></div>
          <Button size="sm" onClick={page.reload}>Retry</Button>
        </div>
      )}
      {data && data.items.length === 0 ? (
        <EmptyState compact art="list"
          title={data.total > 0 ? "No iterations on this page" : failedOnly ? "No failed iterations" : polling ? "No iterations yet" : "No iterations"}
          description={data.total > 0 ? "The list changed while you were on this page." : failedOnly ? undefined : polling ? "Iterations show here once the For each task has its inputs." : "This For each task ran no iterations."}
          action={data.total > 0 ? <Button onClick={() => onPage(0)}>Back to the first page</Button> : undefined} />
      ) : !data && page.error ? null : (
        <div className="overflow-hidden rounded-xl border border-[var(--divider)] bg-[var(--panel)]">
          <Table<Iteration> columns={columns} rows={data?.items ?? []} rowKey={(i) => String(i.index)} loading={!data} maxHeight={440} onRowClick={(i) => setOpen(i.index)} selectedKey={open === null ? null : String(open)} />
        </div>
      )}
      {data && data.total > 0 && (
        <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[12px] text-[var(--muted)]">
          <span className="tnum">{data.items.length > 0 ? `${data.offset + 1} to ${to} of ${data.total}` : `${data.total} in total`}</span>
          <span className="flex gap-2">
            <Button size="sm" disabled={offset === 0} onClick={() => onPage(Math.max(0, offset - PAGE))}>Previous</Button>
            <Button size="sm" disabled={to >= data.total} onClick={() => onPage(offset + PAGE)}>Next</Button>
          </span>
        </div>
      )}
      {opened && <IterationDialog runId={runId} item={opened} canViewLogs={canViewLogs} now={now} onClose={() => setOpen(null)} />}
    </div>
  );
}

/** Summary counts and a paged table of the iterations of a for each task; a row opens that iteration's input, values and log. Polls while the task or the run is active. */
export function ForEachIterations({ runId, task, runActive, canViewLogs, now }: { runId: number; task: TaskRun; runActive: boolean; canViewLogs: boolean; now: number }) {
  const [failedOnly, setFailedOnly] = useState(false);
  const [offset, setOffset] = useState(0);
  return (
    <div className="space-y-3">
      {task.iterations && <Counts counts={task.iterations} />}
      <label className="inline-flex items-center gap-2">
        <input type="checkbox" checked={failedOnly} onChange={(e) => { setFailedOnly(e.target.checked); setOffset(0); }} />
        Only failed iterations{task.iterations ? <span className="tnum text-[var(--muted)]">({task.iterations.failed})</span> : null}
      </label>
      <IterationPageView key={`${failedOnly}:${offset}`} runId={runId} taskKey={task.task_key} failedOnly={failedOnly} offset={offset} polling={runActive || isActive(task.status)}
        canViewLogs={canViewLogs} now={now} onPage={setOffset} />
    </div>
  );
}
