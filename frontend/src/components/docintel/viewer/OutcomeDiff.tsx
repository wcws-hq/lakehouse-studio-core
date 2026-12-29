// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { ArrowRight } from "lucide-react";
import { Badge, Table, cx, type Column } from "@/components/shell";
import { Card, ConfidenceBar, StatusChip, fmtCost, fmtMs, fmtNum } from "../ui";
import type { RunRecord } from "../types";
import { diffRuns, formatValue, type FieldChange, type RunDiff } from "./model";

type UsageRow = RunDiff["usage"][number];

function fmtUsage(key: string, v: number | null): string {
  if (v === null) return "-";
  if (key === "cost_usd") return fmtCost(v);
  return key.endsWith("_ms") ? fmtMs(v) : fmtNum(v);
}

function Delta({ row }: { row: UsageRow }) {
  if (row.before === null || row.after === null) return <span className="text-[var(--faint)]">-</span>;
  const d = row.after - row.before;
  if (Math.abs(d) < 1e-9) return <span className="text-[var(--muted)]">no change</span>;
  // Less of anything (time, tokens, cost) is the better direction; cache hits are the one thing that is better with more.
  const good = row.key === "cache_hits" ? d > 0 : d < 0;
  const text = row.key === "cost_usd" ? fmtCost(Math.abs(d)) : row.key.endsWith("_ms") ? fmtMs(Math.abs(d)) : fmtNum(Math.abs(d));
  return <span className={cx("tabular-nums", good ? "text-[var(--ok)]" : "text-[var(--warn)]")}>{d > 0 ? "+" : "-"}{text}</span>;
}

function ConfidenceChange({ before, after }: { before: number | null; after: number | null }) {
  if (before === null && after === null) return <span className="text-[var(--faint)]">-</span>;
  const delta = before !== null && after !== null ? Math.round((after - before) * 100) : null;
  return (
    <span className="inline-flex items-center gap-1.5 tabular-nums">
      <ConfidenceBar value={before} compact label="Confidence before" />
      <ArrowRight size={12} className="text-[var(--faint)]" aria-hidden />
      <ConfidenceBar value={after} compact label="Confidence after" />
      {delta !== null && delta !== 0 && <span className={cx("text-[11px]", delta > 0 ? "text-[var(--ok)]" : "text-[var(--err)]")}>{delta > 0 ? "+" : ""}{delta}</span>}
    </span>
  );
}

const Value = ({ v, status }: { v: unknown; status: string | null }) => {
  const text = formatValue(v);
  if (status === null) return <span className="text-[var(--faint)]">not in this result</span>;
  return text ? <span className="break-words">{text}</span> : <span className="italic text-[var(--faint)]">{status === "missing" ? "missing" : "no value"}</span>;
};

/** What changed between a run and a newer one of the same document: values and their confidence, labels, the decision and its rules, the versions used and the cost. */
export function OutcomeDiff({ before, after, beforeName, afterName }: { before: RunRecord; after: RunRecord; beforeName: string; afterName: string }) {
  const diff = useMemo(() => diffRuns(before, after), [before, after]);
  const [unchanged, setUnchanged] = useState(false);
  const changedFields = diff.fields.filter((f) => f.changed);
  const rows = unchanged ? diff.fields : changedFields;
  const versionsChanged = diff.versions.filter((v) => v.changed).length;

  const columns: Column<FieldChange>[] = [
    { key: "field", header: "Field", width: "20%", cell: (f) => <span className="font-medium" title={f.name}>{f.name}</span> },
    { key: "before", header: beforeName, width: "30%", cell: (f) => <Value v={f.before} status={f.beforeStatus} /> },
    { key: "after", header: afterName, width: "30%", cell: (f) => <Value v={f.after} status={f.afterStatus} /> },
    { key: "confidence", header: "Confidence", width: "20%", cell: (f) => <ConfidenceChange before={f.beforeConfidence} after={f.afterConfidence} /> },
  ];
  const usageColumns: Column<UsageRow>[] = [
    { key: "metric", header: "Usage", cell: (r) => r.label },
    { key: "before", header: beforeName, align: "right", cell: (r) => <span className="tabular-nums">{fmtUsage(r.key, r.before)}</span> },
    { key: "after", header: afterName, align: "right", cell: (r) => <span className="tabular-nums">{fmtUsage(r.key, r.after)}</span> },
    { key: "delta", header: "Change", align: "right", cell: (r) => <Delta row={r} /> },
  ];

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-1.5" aria-label="Summary of the changes">
        <Badge tone={changedFields.length > 0 ? "warn" : "ok"} dot>{changedFields.length === 0 ? "No field changed" : `${changedFields.length} ${changedFields.length === 1 ? "field" : "fields"} changed`}</Badge>
        <Badge tone={diff.labels.changed ? "warn" : "ok"} dot>{diff.labels.changed ? "Label changed" : "Same label"}</Badge>
        <Badge tone={diff.decision.changed ? "warn" : "ok"} dot>{diff.decision.changed ? "Decision changed" : "Same decision"}</Badge>
        {versionsChanged > 0 && <Badge tone="info" dot>{versionsChanged} {versionsChanged === 1 ? "version" : "versions"} differ</Badge>}
      </div>

      <Card title="Field values" hint={unchanged ? `All ${diff.fields.length} fields` : `${changedFields.length} of ${diff.fields.length} fields changed`} flush
        actions={diff.fields.length > changedFields.length ? <button type="button" onClick={() => setUnchanged((v) => !v)} className="cursor-pointer text-[13px] text-[var(--accent-text)] hover:underline">{unchanged ? "Only the changes" : "Show unchanged"}</button> : undefined}>
        <Table columns={columns} rows={rows} rowKey={(f) => f.name} density="dense" minWidth={520}
          empty={<div className="px-4 py-6 text-center text-[var(--muted)]">{diff.fields.length === 0 ? "Neither result has extracted fields." : "Every field has the same value and status."}</div>} />
      </Card>

      <Card title="Label" hint="Classification">
        <div className="flex flex-wrap items-center gap-3 text-[13px]">
          <span className="inline-flex items-center gap-2"><span className="font-medium">{diff.labels.before.join(", ") || "No label"}</span><ConfidenceBar value={diff.labels.beforeConfidence} compact /></span>
          <ArrowRight size={14} className="text-[var(--faint)]" aria-hidden />
          <span className="inline-flex items-center gap-2"><span className="font-medium">{diff.labels.after.join(", ") || "No label"}</span><ConfidenceBar value={diff.labels.afterConfidence} compact /></span>
          {!diff.labels.changed && <span className="text-[var(--muted)]">no change</span>}
        </div>
      </Card>

      <Card title="Decision" hint="Outcome and rules">
        <div className="flex flex-wrap items-center gap-3">
          <StatusChip status={diff.decision.before ?? "none"} />
          <ArrowRight size={14} className="text-[var(--faint)]" aria-hidden />
          <StatusChip status={diff.decision.after ?? "none"} />
        </div>
        <dl className="mt-3 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5 text-[13px]">
          <dt className="text-[var(--muted)]">Fired before</dt><dd className="m-0 break-words">{diff.decision.fired.before.join(", ") || "-"}</dd>
          <dt className="text-[var(--muted)]">Fired now</dt><dd className="m-0 break-words">{diff.decision.fired.after.join(", ") || "-"}</dd>
          {diff.decision.fired.added.length > 0 && <><dt className="text-[var(--muted)]">Newly fired</dt><dd className="m-0 break-words text-[var(--warn)]">{diff.decision.fired.added.join(", ")}</dd></>}
          {diff.decision.fired.removed.length > 0 && <><dt className="text-[var(--muted)]">No longer fired</dt><dd className="m-0 break-words text-[var(--warn)]">{diff.decision.fired.removed.join(", ")}</dd></>}
        </dl>
      </Card>

      <Card title="Versions used" flush>
        <ul className="m-0 list-none divide-y divide-[var(--divider)] p-0">
          {diff.versions.map((v) => (
            <li key={v.kind} className="grid grid-cols-[84px_minmax(0,1fr)] items-center gap-3 px-4 py-2 text-[13px]">
              <span className="text-[var(--muted)]">{v.kind}</span>
              <span className="min-w-0 break-words">{v.changed ? <><span className="text-[var(--muted)]">{v.before}</span> <ArrowRight size={12} className="mx-1 inline text-[var(--faint)]" aria-hidden /> <span className="font-medium text-[var(--warn)]">{v.after}</span></> : v.after}</span>
            </li>
          ))}
        </ul>
      </Card>

      <Card title="Usage" hint="Cost of the new run against the earlier one" flush>
        <Table columns={usageColumns} rows={diff.usage} rowKey={(r) => r.key} density="dense" minWidth={420} />
      </Card>
    </div>
  );
}
