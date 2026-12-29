// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Badge, Table, type Column } from "@/components/shell";
import { LoadError, StatusBadge, whenShort } from "../shared";
import { LABEL, catalogHref, duration, runSummary, type Run } from "./api";

/** Run history: when, operation, trigger, status and what the run did (counts and bytes, never file names). */
export default function RunsTable({ runs, loading, error, onRetry, showTable, empty }: { runs: Run[]; loading?: boolean; error?: string | null; onRetry?: () => void; showTable?: boolean; empty?: string }) {
  const columns: Column<Run>[] = [
    { key: "started", header: "Started", width: "136px", cell: (r) => whenShort(r.started_at) },
    ...(showTable ? [{ key: "table", header: "Table", width: "24%", cell: (r: Run) => <Link href={catalogHref(r.fqn)} className="block truncate text-[var(--link)] hover:underline" title={r.fqn}>{r.fqn}</Link> }] : []),
    { key: "operation", header: "Operation", width: "170px", cell: (r) => <span className="inline-flex items-center gap-2">{LABEL[r.operation]}{r.dry_run && <Badge tone="info">Dry run</Badge>}</span> },
    { key: "trigger", header: "Trigger", width: "90px", cell: (r) => (r.trigger === "schedule" ? "Schedule" : "Manual") },
    { key: "status", header: "Status", width: "100px", cell: (r) => <StatusBadge status={r.status} /> },
    { key: "result", header: "Result", cell: (r) => <span className={`block truncate ${r.status === "failed" ? "text-[var(--err)]" : ""}`} title={runSummary(r)}>{runSummary(r)}</span> },
    { key: "duration", header: "Duration", width: "90px", align: "right", cell: duration },
  ];
  return <Table columns={columns} rows={runs} rowKey={(r) => String(r.id)} loading={loading} error={error && onRetry ? <LoadError message={error} onRetry={onRetry} /> : error} density="dense" minWidth={showTable ? 940 : undefined} empty={<div className="px-3 py-6 text-center text-[var(--muted)]">{empty ?? "No runs yet"}</div>} />;
}
