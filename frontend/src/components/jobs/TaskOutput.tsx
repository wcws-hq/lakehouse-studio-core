// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { EmptyState, IconTile, Table, Tabs, type Column } from "@/components/shell";
import ResultTable from "@/components/workspace/ResultTable";
import { retrySummary } from "@/components/retry/RetryPolicyEditor";
import { StatusBadge, fmtDuration, fmtTime } from "./ui";
import { ErrorBox, useAdaptiveFetch } from "./extra";
import { computeName } from "./computeTarget";
import { taskTypeInfo } from "./taskTypes";
import { RUN_IF_LABEL, TASK_TYPE_LABEL, isActive, type DbtRun, type Meta, type ResultTable as ResultTableData, type TaskRun } from "./types";
import { AttemptsTable, RetryWait } from "./TaskAttempts";
import { DocIntelOutput } from "./DocIntelOutput";
import { ForEachIterations } from "./ForEachIterations";
import { LogPane } from "./LogPane";
import { toPolicy } from "./retryAdapter";

/** A result set captured from a SQL or Python task. Shows at most the rows the server kept. */
function ResultGrid({ table }: { table: ResultTableData }) {
  return (
    <div>
      <div className="mb-1 flex items-baseline gap-2">
        <h4 className="font-semibold">{table.title}</h4>
        <span className="text-[12px] text-[var(--muted)]">
          {table.truncated || table.total > table.rows.length ? `Showing ${table.rows.length} of ${table.total}${table.truncated && table.total <= table.rows.length ? "+" : ""} rows` : `${table.total} row${table.total === 1 ? "" : "s"}`}
        </span>
      </div>
      <ResultTable columns={table.columns} rows={table.rows} maxHeight={320} fileName={table.title} />
    </div>
  );
}

const DBT_COLUMNS: Column<DbtRun["nodes"][number]>[] = [
  { key: "node", header: "Node", width: "22%", cell: (n) => <span className="font-medium" title={n.unique_id}>{n.name}</span> },
  { key: "type", header: "Type", width: "11%", cell: (n) => <span className="text-[var(--muted)]">{n.resource_type}</span> },
  { key: "status", header: "Status", width: "15%", cell: (n) => <StatusBadge status={n.status} /> },
  { key: "time", header: "Time (s)", width: "10%", align: "right", cell: (n) => (n.execution_time != null ? n.execution_time.toFixed(2) : "-") },
  { key: "rows", header: "Rows", width: "9%", align: "right", cell: (n) => n.rows_affected ?? "-" },
  { key: "failures", header: "Failures", width: "9%", align: "right", cell: (n) => n.failures ?? "-" },
  { key: "message", header: "Message", cell: (n) => <span className="text-[var(--muted)]" title={n.message ?? undefined}>{n.message ?? ""}</span> },
];

function DbtResults({ dbtRunId, active }: { dbtRunId: number; active: boolean }) {
  const run = useAdaptiveFetch<DbtRun>(`/api/dbt/runs/${dbtRunId}`, () => (active ? 1500 : 0));
  return (
    <div>
      <div className="mb-2 flex items-center gap-3">
        <h4 className="font-semibold">dbt results</h4>
        {run.data && <span className="text-[12px] text-[var(--muted)]">dbt {run.data.command} · {run.data.summary.total} nodes{run.data.summary.elapsed_time != null ? ` · ${run.data.summary.elapsed_time.toFixed(1)}s` : ""}</span>}
        <Link href="/dbt" className="ml-auto text-[var(--link)] hover:underline">Open in dbt</Link>
      </div>
      {run.error && <ErrorBox>{run.error}</ErrorBox>}
      {run.data && run.data.nodes.length === 0 && !run.error && <EmptyState compact art="list" title={active ? "No node results yet" : "No node results"} description={active ? undefined : "This dbt command reported no node results."} />}
      {run.data && run.data.nodes.length > 0 && (
        <div className="overflow-hidden rounded-xl border border-[var(--divider)] bg-[var(--panel)]">
          <Table columns={DBT_COLUMNS} rows={run.data.nodes} rowKey={(n) => n.unique_id} maxHeight={360} />
        </div>
      )}
    </div>
  );
}

const valueColumns = (taskKey: string): Column<[string, string]>[] => [
  { key: "name", header: "Name", width: "25%", cell: ([k]) => <span className="mono text-[12px]">{k}</span> },
  { key: "value", header: "Value", width: "40%", cell: ([, v]) => <span className="mono text-[12px]" title={v}>{v}</span> },
  { key: "ref", header: "Reference", cell: ([k]) => <span className="mono text-[12px] text-[var(--muted)]">{`{{tasks.${taskKey}.values.${k}}}`}</span> },
];

function Output({ jobId, task, taskActive }: { jobId: number; task: TaskRun; taskActive: boolean }) {
  const out = task.output ?? {};
  const values = Object.entries(out.values ?? {});
  const hasAny = !!(out.tables?.length || values.length || out.condition !== undefined || out.child_run_id || out.note || out.docintel || task.dbt_run_id != null);
  return (
    <div className="space-y-5">
      {out.note && <div className="text-[var(--muted)]">{out.note}</div>}
      {out.condition !== undefined && (
        <div>The condition evaluated to <b className={out.condition ? "text-[var(--ok)]" : "text-[var(--warn)]"}>{out.condition ? "true" : "false"}</b>. Tasks on the {out.condition ? "false" : "true"} branch were excluded.</div>
      )}
      {out.child_run_id != null && <div>Started run <Link href={`/jobs/${"job_id" in task.config && task.config.job_id != null ? task.config.job_id : jobId}/runs/${out.child_run_id}`} className="text-[var(--link)] hover:underline">#{out.child_run_id}</Link> of the nested job.</div>}
      {task.dbt_run_id != null && <DbtResults key={task.dbt_run_id} dbtRunId={task.dbt_run_id} active={taskActive} />}
      {out.docintel && <DocIntelOutput result={out.docintel} />}
      {out.tables?.map((t, i) => <ResultGrid key={i} table={t} />)}
      {values.length > 0 && (
        <div>
          <h4 className="mb-2 font-semibold">Task values</h4>
          <div className="overflow-hidden rounded-xl border border-[var(--divider)] bg-[var(--panel)]">
            <Table<[string, string]> columns={valueColumns(task.task_key)} rows={values} rowKey={([k]) => k} />
          </div>
        </div>
      )}
      {!hasAny && <EmptyState compact art="data" title={taskActive ? "No output yet" : "No result data"} description={taskActive ? "Results show here when the task finishes." : "This task produced no result data. See Logs for its output."} />}
    </div>
  );
}

function Details({ task, meta, now }: { task: TaskRun; meta: Meta | null; now: number }) {
  const host = computeName(task.config.run_on, meta);
  const rows: [string, React.ReactNode][] = [
    ["Type", TASK_TYPE_LABEL[task.type] ?? task.type],
    ["Status", <StatusBadge key="s" status={task.status} />],
    ["Compute", host],
    ["Attempts", `${task.attempt} of ${task.retries + 1}`],
    ["Retry policy", task.retries > 0 ? retrySummary(toPolicy(task.retries, task.retry)) : "No retries"],
    ["Started", fmtTime(task.start_time)],
    ["Ended", fmtTime(task.end_time)],
    ["Duration", task.start_time ? fmtDuration((task.end_time ?? now) - task.start_time) : "-"],
    ["Depends on", task.depends_on.length ? task.depends_on.map((d) => `${d}${task.outcomes?.[d] ? ` (${task.outcomes[d]})` : ""}`).join(", ") : "None"],
    ...(task.depends_on.length ? [["Run if dependencies", RUN_IF_LABEL[task.run_if ?? "all_success"]] as [string, string]] : []),
    ["Timeout", task.timeout_seconds ? `${task.timeout_seconds} s` : "None"],
    ...("concurrency" in task.config && "task" in task.config ? [
      ["Concurrency", `${task.config.concurrency} at a time`] as [string, string],
      ["Task in the loop", `${task.config.task.task_key} (${TASK_TYPE_LABEL[task.config.task.type]})`] as [string, string],
    ] : []),
  ];
  const { config } = task;
  const body = "statement" in config ? config.statement : "code" in config ? config.code : "inputs" in config ? config.inputs : "command" in config && task.type === "shell" ? config.command : null;
  return (
    <div className="space-y-4">
      <dl className="grid grid-cols-[160px_minmax(0,1fr)] gap-y-2 rounded-xl border border-[var(--divider)] bg-[var(--panel)] p-4">
        {rows.map(([k, v]) => <div key={k} className="contents"><dt className="text-[var(--muted)]">{k}</dt><dd className="min-w-0 break-words">{v}</dd></div>)}
      </dl>
      <AttemptsTable attempts={task.attempts} />
      {task.error && <ErrorBox>{task.error}</ErrorBox>}
      {body && <pre className="mono max-h-64 overflow-auto rounded-xl border border-[var(--divider)] bg-[var(--bg)] p-3 text-[12px] leading-5">{body}</pre>}
    </div>
  );
}

type View = "iterations" | "output" | "logs" | "details";

/** Output, logs and details of one task run, under the run graph. A for each task opens on its iterations. */
export function TaskOutput({ canViewLogs, jobId, runId, task, runActive, meta, now }: { canViewLogs: boolean; jobId: number; runId: number; task: TaskRun; runActive: boolean; meta: Meta | null; now: number }) {
  const loop = task.type === "for_each";
  const [view, setView] = useState<View>(loop ? "iterations" : canViewLogs && (task.status === "failed" || task.status === "cancelled") ? "logs" : "output"); // a task that did not finish opens on its log, where the reason is
  const taskActive = isActive(task.status);
  return (
    <section>
      <div className="mb-3 flex items-center gap-3">
        <IconTile icon={taskTypeInfo(task.type).icon} hue={taskTypeInfo(task.type).hue} />
        <h2 className="min-w-0 truncate text-[16px] font-semibold leading-6" title={task.task_key}>{task.task_key}</h2>
        <StatusBadge status={task.status} />
      </div>
      <RetryWait task={task} now={now} />
      <Tabs<View> value={view} onChange={setView}
        tabs={[...(loop ? [{ value: "iterations" as const, label: "Iterations", count: task.iterations?.total }] : []), { value: "output", label: "Output" }, { value: "logs", label: "Logs" }, { value: "details", label: "Details" }]} />
      <div className="pt-4">
        {view === "iterations" && <ForEachIterations key={task.task_key} runId={runId} task={task} runActive={runActive} canViewLogs={canViewLogs} now={now} />}
        {view === "output" && <Output jobId={jobId} task={task} taskActive={taskActive} />}
        {view === "logs" && !canViewLogs && <p className="text-[var(--muted)]">Logs are open to people with Can manage run on this job. Ask an owner or admin for that access.</p>}
        {view === "logs" && canViewLogs && <LogPane key={`${runId}:${task.task_key}`} runId={runId} taskKey={task.task_key} polling={taskActive || runActive} finished={!taskActive} />}
        {view === "details" && <Details task={task} meta={meta} now={now} />}
      </div>
    </section>
  );
}
