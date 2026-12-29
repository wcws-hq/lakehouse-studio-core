// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Badge, EmptyState, Table, type Column } from "@/components/shell";
import { pct } from "../shared";
import { fmt, type Metric } from "./types";

const dash = <span className="text-[var(--muted)]">-</span>;

const COLUMNS: Column<Metric>[] = [
  { key: "column", header: "Column", width: "190px", className: "whitespace-normal", cell: (m) => (
    <>
      <div className="mono truncate" title={m.column}>{m.column}</div>
      <div className="truncate text-[12px] text-[var(--muted)]" title={m.type}>{m.type.toLowerCase()}</div>
    </>
  ) },
  { key: "nulls", header: "Nulls", width: "120px", align: "right", cell: (m) => (m.percent_null === null ? dash : <span title={`${fmt(m.num_nulls)} null rows`}>{pct(m.percent_null)}</span>) },
  { key: "distinct", header: "Distinct", width: "100px", align: "right", cell: (m) => (m.distinct_count === null ? dash : fmt(m.distinct_count)) },
  { key: "min", header: "Min", width: "120px", align: "right", cell: (m) => (m.min === null ? dash : <span className="mono" title={String(m.min)}>{fmt(m.min)}</span>) },
  { key: "max", header: "Max", width: "120px", align: "right", cell: (m) => (m.max === null ? dash : <span className="mono" title={String(m.max)}>{fmt(m.max)}</span>) },
  { key: "avg", header: "Mean", width: "100px", align: "right", cell: (m) => (m.avg === null ? dash : fmt(m.avg)) },
  { key: "stddev", header: "Std dev", width: "100px", align: "right", cell: (m) => (m.stddev === null ? dash : fmt(m.stddev)) },
  { key: "top", header: "Top values", className: "whitespace-normal", cell: (m) => {
    if (m.status === "masked") return <span title={m.reason ?? undefined}><Badge tone="warn">Masked</Badge></span>;
    if (m.status === "sensitive") return <span title={m.reason ?? undefined}><Badge tone="warn">Counts only (pii)</Badge></span>;
    if (m.status === "skipped") return <span className="text-[12px] text-[var(--muted)]">{m.reason}</span>;
    if (m.top_values.length === 0) return dash;
    return (
      <div className="flex flex-wrap gap-1">
        {m.top_values.map((t, i) => <Badge key={`${i}-${t.value}`} className="max-w-[160px] truncate" tone="neutral">{t.value} {fmt(t.count)}</Badge>)}
      </div>
    );
  } },
];

/** One row per column of the table: what the chosen run measured. A masked column, a pii column and a column that is not profiled say why they show less. */
export default function ColumnsTable({ columns }: { columns: Metric[] }) {
  return (
    <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
      <Table columns={COLUMNS} rows={columns} rowKey={(m) => m.column} minWidth={940}
        empty={<EmptyState compact art="data" title="No columns were measured" description="The run found no column it can profile." />} />
    </div>
  );
}
