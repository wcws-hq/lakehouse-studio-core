// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Badge, EmptyState, Skeleton, Table, type Column } from "@/components/shell";
import { LoadError, Notice, useFetch, when } from "../shared";
import type { TableRef } from "@/components/catalog/api";
import { LEVEL_LABEL, LEVEL_TONE, fmt, fmtSigned, profileUrl, windowText, type Drift, type DriftResult } from "./types";

const dash = <span className="text-[var(--muted)]">-</span>;

const COLUMNS: Column<Drift>[] = [
  { key: "column", header: "Column", width: "190px", cell: (d) => <span className="mono truncate" title={d.column}>{d.column}</span> },
  { key: "psi", header: "Population stability", width: "190px", cell: (d) => (d.psi === null || d.level === null ? dash : (
    <span className="inline-flex items-center gap-2"><Badge tone={LEVEL_TONE[d.level]} dot>{LEVEL_LABEL[d.level]}</Badge><span className="tabular-nums">{d.psi.toFixed(3)}</span></span>
  )) },
  { key: "js", header: "Distance", width: "100px", align: "right", cell: (d) => (d.js_distance === null ? dash : <span title={d.basis === "values" ? "Jensen-Shannon distance over the values" : "Jensen-Shannon distance over 10 value ranges"}>{d.js_distance.toFixed(3)}</span>) },
  { key: "nulls", header: "Null share", width: "110px", align: "right", cell: (d) => fmtSigned(d.percent_null_delta === null ? null : Number(d.percent_null_delta.toFixed(2)), " pts") },
  { key: "avg", header: "Mean", width: "110px", align: "right", cell: (d) => fmtSigned(d.avg_delta) },
  { key: "distinct", header: "Distinct", width: "100px", align: "right", cell: (d) => fmtSigned(d.distinct_delta) },
];

/** How the chosen run differs from the successful run before it, column by column. */
export default function DriftPanel({ table, runId, version }: { table: TableRef; runId: number | null; version: string }) {
  const drift = useFetch<DriftResult>(`${profileUrl(table)}/drift?v=${version}${runId !== null ? `&run_id=${runId}` : ""}`);
  if (drift.error) return <Notice tone="err"><LoadError message={drift.error} onRetry={drift.reload} /></Notice>;
  if (!drift.data) return <Skeleton className="h-32 w-full" />;
  const d = drift.data;
  if (d.values_hidden) return <Notice tone="info">Drift is made of numbers from the table, so it needs SELECT on the table and no row filter or column mask on you.</Notice>;
  if (!d.run) return <EmptyState compact art="chart" title="Nothing to compare yet" description="Drift is the difference between a run and the one before it. Run the profile twice." />;
  if (!d.compared) return <EmptyState compact art="chart" title="This is the first run of its kind" description="Drift appears once a second successful run has the same profile type, timestamp column and window size." />;
  const span = windowText(d.compared);
  return (
    <div className="flex flex-col gap-3">
      <div className="text-[13px] text-[var(--muted)]">
        Run #{d.run.id} against run #{d.compared.id} ({when(d.compared.finished_at)}{span ? `, window ${span}` : ""}).
        {d.row_count_delta !== null && <> Rows: <span className="font-medium text-[var(--text)]">{fmtSigned(d.row_count_delta)}</span>{d.run.row_count !== undefined && d.run.row_count !== null ? ` (now ${fmt(d.run.row_count)})` : ""}.</>}
      </div>
      <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
        <Table columns={COLUMNS} rows={d.columns} rowKey={(c) => c.column} minWidth={800}
          empty={<EmptyState compact art="chart" title="No column can be compared" description="A column that was masked, skipped or changed type in either run has no drift." />} />
      </div>
      <div className="text-[12px] text-[var(--muted)]">Population stability index: under 0.1 stable, 0.1 to 0.2 moderate change, 0.2 and above significant change. Null share is in percentage points.</div>
    </div>
  );
}
