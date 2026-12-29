// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { RotateCcw } from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON } from "@/components/auth/session";
import { Badge, Button, EmptyState, Table, toast, type BadgeTone, type Column } from "@/components/shell";
import { Segmented, fmtDuration, useFetch } from "@/components/jobs/ui";
import type { TablesPage, TableStatus, TableTask } from "./types";

const PAGE = 100;
const TONE: Record<TableStatus, BadgeTone> = { done: "ok", running: "info", failed: "err", pending: "neutral", skipped: "neutral" };
const LABEL: Record<TableStatus, string> = { done: "Done", running: "Running", failed: "Failed", pending: "Pending", skipped: "Nothing new" };
const ORDER: TableStatus[] = ["done", "running", "failed", "pending", "skipped"];

/** What the current pass over a database pipeline has done for each table. Display only: the server decides every mode and status. */
export default function PipelineTables({ pipelineId, running, canRun, canLoad }: { pipelineId: number; running: boolean; canRun: boolean; canLoad: boolean }) {
  const [filter, setFilter] = useState<"all" | TableStatus>("all");
  const [limit, setLimit] = useState(PAGE);
  const [retrying, setRetrying] = useState(false);
  const query = `limit=${limit}${filter === "all" ? "" : `&status=${filter}`}`;
  const page = useFetch<TablesPage>(`/api/ingestion/pipelines/${pipelineId}/tables?${query}`, running ? 2000 : 6000);
  const summary = page.data?.summary ?? null;

  if (page.error && !page.data) return <EmptyState art="search" title="The tables could not be read" description={page.error} />;
  if (page.data && !summary) {
    return <EmptyState art="list" title="No table has been read yet" description="Run the pipeline. Every table of a database pipeline gets its own status, rows and cursor here." />;
  }

  async function retry() {
    setRetrying(true);
    try {
      await api(`/api/ingestion/pipelines/${pipelineId}/retry-failed`, { method: "POST" });
      toast.success("Retrying the failed tables");
      page.reload();
    } catch (e) { toast.error(e); } finally { setRetrying(false); }
  }

  const columns: Column<TableTask>[] = [
    {
      key: "table", header: "Table", width: "26%",
      cell: (t) => (
        <div className="min-w-0">
          <div className="mono truncate" title={t.table}>{t.table}</div>
          {t.note && <div className="truncate text-[12px] text-[var(--muted)]" title={t.note}>{t.note}</div>}
        </div>
      ),
    },
    { key: "mode", header: "Mode", width: "110px", cell: (t) => <Badge tone={t.mode === "incremental" ? "info" : "neutral"}>{t.mode === "incremental" ? "Incremental" : "Full"}</Badge> },
    { key: "status", header: "Status", width: "120px", cell: (t) => <Badge tone={TONE[t.status]}>{LABEL[t.status]}</Badge> },
    { key: "rows", header: "Rows", width: "110px", align: "right", cell: (t) => <span className="tabular-nums">{t.rows_read.toLocaleString()}</span> },
    {
      key: "ranges", header: "Ranges", width: "90px", align: "right",
      cell: (t) => (t.chunks_total > 1 ? <span className="tabular-nums">{t.chunks_done}/{t.chunks_total}</span> : <span className="text-[var(--muted)]">-</span>),
    },
    { key: "cursor", header: "Last cursor", width: "170px", cell: (t) => <span className="mono truncate" title={t.last_cursor ?? undefined}>{t.last_cursor ?? "-"}</span> },
    { key: "attempts", header: "Attempts", width: "90px", align: "right", cell: (t) => <span className="tabular-nums">{t.attempts}</span> },
    { key: "duration", header: "Duration", width: "100px", align: "right", cell: (t) => fmtDuration(t.duration_ms) },
    { key: "error", header: "Error", cell: (t) => <span className="block truncate text-[var(--err)]" title={t.error ?? undefined}>{t.error ?? ""}</span> },
  ];

  const failed = summary?.counts.failed ?? 0;
  const rows = page.data?.items ?? [];
  const total = page.data?.total ?? 0;
  return (
    <div className="space-y-3">
      {summary && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] px-4 py-3">
          <span className="font-medium">Pass {summary.generation}</span>
          {ORDER.map((s) => <Badge key={s} tone={TONE[s]}>{summary.counts[s].toLocaleString()} {LABEL[s].toLowerCase()}</Badge>)}
          <span className="text-[var(--muted)]">{summary.rows.toLocaleString()} rows{summary.rows_per_second > 0 ? `, ${Math.round(summary.rows_per_second).toLocaleString()} rows/s` : ""}</span>
          <span className="text-[var(--muted)]" title="Chunks read at once now, the most this pass reached, and the most this pipeline allows">
            Reading {summary.concurrency.current} at once (peak {summary.concurrency.peak}, up to {summary.concurrency.ceiling})
          </span>
          <span className="flex-1" />
          <Button icon={<RotateCcw />} loading={retrying} disabled={failed === 0 || running || !canLoad || !canRun}
            title={!canLoad ? READ_ONLY_REASON : !canRun ? "Needs CAN_RUN on this pipeline" : failed === 0 ? "No table failed" : running ? "A run is in progress" : undefined} onClick={retry}>
            Retry failed tables
          </Button>
        </div>
      )}
      <Segmented<"all" | TableStatus> label="Filter tables by status" value={filter} onChange={(v) => { setFilter(v); setLimit(PAGE); }}
        options={[{ value: "all", label: "All" }, ...ORDER.map((s) => ({ value: s, label: LABEL[s] }))]} />
      <Table columns={columns} rows={rows} rowKey={(t) => t.table} loading={!page.data} density="dense" minWidth={1100}
        empty={<EmptyState art="search" title="No tables with this status" description="Choose another filter." />} />
      {rows.length < total && (
        <div className="flex items-center justify-center gap-3 text-[var(--muted)]">
          <span>Showing {rows.length.toLocaleString()} of {total.toLocaleString()}</span>
          <Button onClick={() => setLimit(limit + PAGE)}>Show more</Button>
        </div>
      )}
    </div>
  );
}
