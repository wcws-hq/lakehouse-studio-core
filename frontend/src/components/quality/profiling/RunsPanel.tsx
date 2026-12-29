// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Badge, EmptyState, Skeleton, Table, type Column } from "@/components/shell";
import { LoadError, Notice, useFetch, whenShort } from "../shared";
import type { TableRef } from "@/components/catalog/api";
import { RUN_LABEL, RUN_TONE, fmt, profileUrl, windowText, type Run, type Runs } from "./types";

/** The recent runs of the profile. Choosing a successful run shows its columns and its drift above. */
export default function RunsPanel({ table, version, selected, onSelect }: { table: TableRef; version: string; selected: number | null; onSelect: (id: number | null) => void }) {
  const runs = useFetch<Runs>(`${profileUrl(table)}/runs?limit=30&v=${version}`);
  if (runs.error) return <Notice tone="err"><LoadError message={runs.error} onRetry={runs.reload} /></Notice>;
  if (!runs.data) return <Skeleton className="h-32 w-full" />;
  const hidden = runs.data.values_hidden;
  const columns: Column<Run>[] = [
    { key: "id", header: "Run", width: "70px", cell: (r) => <span className="tabular-nums">#{r.id}</span> },
    { key: "when", header: "Started", width: "150px", cell: (r) => whenShort(r.started_at) },
    { key: "status", header: "Result", width: "120px", cell: (r) => <Badge tone={RUN_TONE[r.status]} dot>{RUN_LABEL[r.status]}</Badge> },
    { key: "trigger", header: "Started by", width: "130px", cell: (r) => (r.trigger === "schedule" ? "Schedule" : r.run_by ?? "A person") },
    { key: "rows", header: "Rows", width: "190px", cell: (r) => (hidden || r.row_count === undefined || r.row_count === null ? <span className="text-[var(--muted)]">-</span>
      : <span>{fmt(r.row_count)}{r.sampled ? <span className="text-[var(--muted)]"> ({fmt(r.rows_profiled)} read)</span> : null}</span>) },
    { key: "window", header: "Window", width: "260px", className: "whitespace-normal", cell: (r) => <span className="text-[12px] text-[var(--muted)]">{windowText(r) ?? "Whole table"}</span> },
    { key: "error", header: "Note", className: "whitespace-normal", cell: (r) => <span className="text-[12px] text-[var(--muted)]">{r.error ?? ""}</span> },
  ];
  return (
    <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
      <Table columns={columns} rows={runs.data.runs} rowKey={(r) => String(r.id)} minWidth={960} selectedKey={selected === null ? null : String(selected)}
        onRowClick={(r) => { if (r.status === "success" && !hidden) onSelect(selected === r.id ? null : r.id); }}
        empty={<EmptyState compact art="chart" title="No runs yet" description="Press Run now, or wait for the schedule." />} />
    </div>
  );
}
