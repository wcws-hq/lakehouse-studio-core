// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Info, ListFilter } from "lucide-react";
import { Badge, Button, Table, type Column } from "@/components/shell";
import { StatusBadge, pct, when } from "../shared";
import { useAccess } from "./access";
import { FailuresDialog } from "./FailuresDialog";
import { ROW_LEVEL, checksLabel, describe, resultNote, type Expectation, type Result, type Run, type Suite } from "./model";

/** One-line facts about a run: counts, rows examined, who and how it started. */
export function RunSummary({ run }: { run: Run }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-[var(--muted)]">
      <StatusBadge status={run.status}>{run.status === "passed" ? "Passed" : run.status === "warning" ? "Passed with warnings" : run.status === "failed" ? "Failed" : "Could not run"}</StatusBadge>
      <span>{run.evaluated - run.failed} of {checksLabel(run.evaluated)} passed ({pct(run.pass_rate, 0)})</span>
      <span>{when(run.finished_at)}</span>
      <span>{run.trigger === "schedule" ? "Scheduled" : run.trigger === "job" ? "Job task" : `Run by ${run.actor}`}</span>
      <span>{(run.duration_ms / 1000).toFixed(1)} s</span>
    </div>
  );
}

/** Notes that qualify the numbers of a run: sampling, data policies, hidden observed values. */
export function RunNotes({ run }: { run: Run }) {
  const notes: string[] = [];
  if (run.sampled && run.total_rows !== null) notes.push(`Column checks ran on a sample of ${run.rows_checked.toLocaleString()} of ${run.total_rows.toLocaleString()} rows, so their counts describe the sample. Row count, freshness and custom SQL use the whole table. Uniqueness on a sample can miss duplicates.`);
  if (run.governed) notes.push("A data policy applied when this run read the table, so the results reflect the rows and values its runner was allowed to see.");
  if (run.values_hidden) notes.push("Some observed values are hidden because a data policy restricts this table for you.");
  if (run.error) notes.push(`The run could not complete: ${run.error}`);
  if (notes.length === 0) return null;
  return (
    <ul className="flex flex-col gap-1">
      {notes.map((n) => <li key={n} className="flex items-start gap-2 text-[12px] text-[var(--muted)]"><Info size={14} className="mt-px shrink-0" />{n}</li>)}
    </ul>
  );
}

/** Per-expectation results of a run, with the failing rows of a check one click away. */
export function RunResults({ suite, run }: { suite: Pick<Suite, "id" | "expectations">; run: Run }) {
  const { canSql } = useAccess();
  const [show, setShow] = useState<Expectation | null>(null);
  const byId = new Map(suite.expectations.map((e) => [e.id, e]));
  const label = (r: Result) => describe(byId.get(r.id) ?? { type: r.type, column: r.column, params: {} });
  const rowsAvailable = (r: Result) => !r.success && !r.error && byId.has(r.id) && (ROW_LEVEL.includes(r.type) || (r.type === "custom_sql" && canSql));
  const columns: Column<Result>[] = [
    { key: "status", header: "Result", width: "110px", cell: (r) => <Badge tone={r.success ? "ok" : r.severity === "warn" ? "warn" : "err"}>{r.success ? "Passed" : r.severity === "warn" ? "Warning" : "Failed"}</Badge> },
    { key: "check", header: "Check", width: "38%", className: "whitespace-normal", cell: (r) => <span className="break-words">{label(r)}</span> },
    { key: "severity", header: "Severity", width: "90px", cell: (r) => <span className="text-[var(--muted)]">{r.severity === "warn" ? "Warning" : "Error"}</span> },
    { key: "detail", header: "Details", className: "whitespace-normal", cell: (r) => <span className="text-[var(--muted)]">{resultNote(r, run.sampled)}{r.observed_hidden ? " Observed value hidden." : ""}</span> },
    { key: "rows", header: "", width: "156px", align: "right", cell: (r) => (rowsAvailable(r)
      ? <Button size="sm" icon={<ListFilter />} onClick={() => setShow(byId.get(r.id) ?? null)}>Failing rows</Button> : null) },
  ];
  return (
    <>
      <Table columns={columns} rows={run.results} rowKey={(r) => r.id} density="dense" />
      {show && <FailuresDialog suiteId={suite.id} expectation={show} onClose={() => setShow(null)} />}
    </>
  );
}
