// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Clock, GitCompareArrows, ListChecks } from "lucide-react";
import { Badge, EmptyState, Table, type Column } from "@/components/shell";
import { Card, Notice, StatusBadge, when } from "../shared";
import { SEVERITY_TONE, show, type Report, type Violation } from "./types";

const KIND: Record<string, string> = {
  removed_column: "Removed column", type_change: "Type changed", type_widened: "Type widened", nullability_changed: "Nullability changed",
  added_column: "New column", column_order: "Column order", freshness: "Freshness", expectation: "Expectation", table_missing: "Table missing", check_failed: "Check could not run",
};

const COLUMNS: Column<Violation>[] = [
  { key: "severity", header: "Severity", width: "110px", cell: (v) => <Badge tone={SEVERITY_TONE[v.severity]}>{v.severity}</Badge> },
  { key: "kind", header: "Difference", width: "190px", cell: (v) => KIND[v.kind] ?? v.kind },
  { key: "column", header: "Column", width: "180px", cell: (v) => (v.column ? <span className="mono">{v.column}</span> : <span className="text-[var(--muted)]">table</span>) },
  { key: "expected", header: "Contract says", cell: (v) => <span className="mono">{show(v.expected)}</span> },
  { key: "actual", header: "Table has", cell: (v) => <span className="mono">{show(v.actual)}</span> },
];

const ROW_TONE: Record<string, string> = { breaking: "bg-[var(--err-bg)]", drift: "bg-[var(--warn-bg)]" };

/** The result of comparing a table with its contract: violations highlighted by severity, the freshness measurement and the expectation run. */
export default function ComparePanel({ report }: { report: Report }) {
  const f = report.freshness;
  const ex = report.expectations;
  const counts = { breaking: 0, drift: 0, info: 0 };
  for (const v of report.violations) counts[v.severity] += 1;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <StatusBadge status={report.status} />
        <span className="text-[var(--muted)]">against v{report.version}, checked {when(report.checked_at)}</span>
        <Badge tone={counts.breaking ? "err" : "neutral"}>{counts.breaking} breaking</Badge>
        <Badge tone={counts.drift ? "warn" : "neutral"}>{counts.drift} drift</Badge>
        <Badge tone="neutral">{counts.info} informational</Badge>
      </div>
      <Card title="Differences" hint="Where the table no longer matches what the contract promises." icon={<GitCompareArrows />} hue={counts.breaking ? "rose" : counts.drift ? "amber" : "emerald"} flush>
        <Table columns={COLUMNS} rows={report.violations} rowKey={(v, i) => `${v.kind}:${v.column ?? ""}:${i}`} rowClassName={(v) => ROW_TONE[v.severity]}
          empty={<EmptyState compact art="data" title="The table matches the contract" />} />
      </Card>
      {f && (
        <Card title="Freshness" icon={<Clock />} hue="cyan"
          actions={<StatusBadge status={f.stale ? "stale" : "fresh"} />}>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="mono text-[var(--muted)]">{f.column}</span>
            <span className="text-[var(--muted)]">limit {f.max_age_hours} h</span>
            {f.age_hours !== null && <span>newest value is {f.age_hours} h old</span>}
          </div>
          {f.error && <Notice tone="err" className="mt-2">{f.error}</Notice>}
        </Card>
      )}
      {ex && (
        <Card title="Expectations" icon={<ListChecks />} hue="emerald"
          actions={<>
            {ex.sampled && <Badge tone="info">Sampled</Badge>}
            {ex.ran ? <StatusBadge status={ex.failed ? "failed" : "passed"}>{ex.failed ? `${ex.failed} of ${ex.evaluated} failed` : `${ex.evaluated} passed`}</StatusBadge> : <Badge>Not run</Badge>}
          </>}
          hint={ex.rows_checked !== null ? `${ex.rows_checked.toLocaleString()} rows checked${ex.sampled && ex.total_rows !== null ? ` (a sample of ${ex.total_rows.toLocaleString()})` : ""}` : undefined}>
          {ex.error && <Notice tone="err" className="mb-2">{ex.error}</Notice>}
          {ex.skipped.length > 0 && <div className="mb-2 text-[var(--muted)]">Skipped {ex.skipped.length}: {ex.skipped.map((s) => `${s.type} on ${s.column} (${s.reason})`).join(", ")}</div>}
          {ex.results.length > 0 && (
            <ul className="flex flex-col gap-1.5">
              {ex.results.map((r) => (
                <li key={r.id} className="flex flex-wrap items-center gap-2">
                  <StatusBadge status={r.success ? "passed" : r.severity === "warn" ? "warn" : "failed"}>{r.success ? "pass" : r.severity === "warn" ? "warn" : "fail"}</StatusBadge>
                  <span>{r.type}{r.column ? " on " : ""}{r.column && <span className="mono">{r.column}</span>}</span>
                  {r.unexpected_count !== null && !r.success && <span className="text-[var(--muted)]">{r.unexpected_count} unexpected{r.unexpected_percent !== null ? ` (${r.unexpected_percent}%)` : ""}</span>}
                  {r.observed_value !== null && r.observed_value !== undefined && <span className="mono text-[var(--muted)]">observed {show(r.observed_value)}</span>}
                  {r.error && <span className="text-[var(--err)]">{r.error}</span>}
                </li>
              ))}
            </ul>
          )}
        </Card>
      )}
    </div>
  );
}
