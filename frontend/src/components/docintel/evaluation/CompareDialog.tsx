// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { ArrowDown, ArrowRight, ArrowUp, ChevronDown, ChevronRight } from "lucide-react";
import { Badge, Button, Dialog, EmptyState, Table, type Column } from "@/components/shell";
import { useFetch } from "../api";
import { Card, LoadError, Notice, PaneSkeleton, whenShort } from "../ui";
import type { EvalRunRecord } from "../types";
import { DocLink } from "./DocLink";
import { fmtDelta, fmtMetric, lowerIsBetter, metricLabel, readComparison, type ChangedExample, type MetricDelta } from "./metrics";
import { valueText } from "./shared";

function runTitle(run: EvalRunRecord): string {
  return run.name || `Run of ${whenShort(run.created_at)}`;
}

/** Signed change with an arrow and a color: green when the metric moved the good way, red when it moved the bad way. */
function Delta({ d }: { d: MetricDelta }) {
  if (d.delta === null || d.change === "n/a") return <span className="text-[var(--faint)]">-</span>;
  if (d.delta === 0 || d.change === "unchanged") return <span className="inline-flex items-center gap-1 text-[var(--muted)]"><ArrowRight size={12} aria-hidden />No change</span>;
  const good = d.change ? d.change === "improved" : lowerIsBetter(d.name) ? d.delta < 0 : d.delta > 0;
  const Icon = d.delta > 0 ? ArrowUp : ArrowDown;
  return (
    <span className="inline-flex items-center gap-1 font-medium tabular-nums" style={{ color: good ? "var(--ok)" : "var(--err)" }}>
      <Icon size={12} aria-hidden />
      {fmtDelta(d.name, d.delta)}
      <span className="sr-only">{good ? "better" : "worse"}</span>
    </span>
  );
}

function deltaColumns(first: string): Column<MetricDelta>[] {
  return [
    { key: "name", header: first, cell: (d) => <span title={d.name}>{metricLabel(d.name)}</span> },
    { key: "a", header: "Run A", width: "110px", align: "right", cell: (d) => <span className="tabular-nums">{fmtMetric(d.name, d.a)}</span> },
    { key: "b", header: "Run B", width: "110px", align: "right", cell: (d) => <span className="tabular-nums">{fmtMetric(d.name, d.b)}</span> },
    { key: "delta", header: "Change", width: "150px", align: "right", cell: (d) => <Delta d={d} /> },
  ];
}

const CHANGE_TONE = { improved: "ok", regressed: "err", mixed: "warn" } as const;

/** One example whose outcome differs between the runs; opens to the expected value next to what each run produced. */
function ChangedRow({ ex, projectId }: { ex: ChangedExample; projectId: string }) {
  const [open, setOpen] = useState(false);
  const rows = [
    ...ex.fields.map((f) => ({ key: f.name, name: f.name, expected: f.expected, a: f.a, b: f.b })),
    ...(ex.label ? [{ key: "label", name: "Labels", expected: ex.label.expected, a: ex.label.a, b: ex.label.b }] : []),
  ];
  return (
    <li className="rounded-lg border border-[var(--line)]">
      <div className="flex items-center gap-2 px-3 py-2">
        <button type="button" aria-expanded={open} aria-label={`${open ? "Hide" : "Show"} values of ${ex.filename || ex.documentId}`} onClick={() => setOpen(!open)}
          className="flex size-6 shrink-0 cursor-pointer items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)]">
          {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
        </button>
        <span className="min-w-0 flex-1"><DocLink projectId={projectId} documentId={ex.documentId} /></span>
        <Badge tone={CHANGE_TONE[ex.change]} dot>{ex.change === "mixed" ? "Mixed" : ex.change === "improved" ? "Improved" : "Regressed"}</Badge>
      </div>
      {open && (
        <div className="overflow-x-auto border-t border-[var(--divider)] px-3 py-2">
          <table className="w-full min-w-[520px] text-[12px]">
            <thead><tr className="text-left text-[var(--muted)]"><th className="py-1 pr-3 font-semibold">Field</th><th className="py-1 pr-3 font-semibold">Expected</th><th className="py-1 pr-3 font-semibold">Run A</th><th className="py-1 font-semibold">Run B</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.key} className="border-t border-[var(--divider)] align-top">
                  <td className="py-1 pr-3 font-mono">{r.name}</td>
                  <td className="py-1 pr-3 break-all">{valueText(r.expected) || "-"}</td>
                  <td className="py-1 pr-3 break-all">{valueText(r.a) || "-"}</td>
                  <td className="py-1 break-all">{valueText(r.b) || "-"}</td>
                </tr>
              ))}
              {rows.length === 0 && <tr><td colSpan={4} className="py-2 text-[var(--muted)]">The runs differ in cost or latency only.</td></tr>}
            </tbody>
          </table>
        </div>
      )}
    </li>
  );
}

/** Two runs side by side: metric changes (green is better, red is worse), per-field F1 changes, and the examples whose outcome changed. Run A is the older one. */
export function CompareDialog({ a, b, projectId, onClose }: { a: EvalRunRecord; b: EvalRunRecord; projectId: string; onClose: () => void }) {
  const result = useFetch<unknown>(`/api/docintel/eval/compare?a=${encodeURIComponent(a.id)}&b=${encodeURIComponent(b.id)}`);
  const cmp = useMemo(() => (result.data ? readComparison(result.data) : null), [result.data]);
  const metricCols = useMemo(() => deltaColumns("Metric"), []);
  const fieldCols = useMemo(() => deltaColumns("Field F1"), []);
  const nothing = !!cmp && cmp.metrics.length === 0 && cmp.perField.length === 0 && cmp.changed.length === 0;

  return (
    <Dialog title="Compare runs" width={900} onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}
      description={<><strong>A</strong> {runTitle(a)}, <strong>B</strong> {runTitle(b)}</>}>
      {result.error ? <LoadError compact title="The runs could not be compared" message={result.error} onRetry={result.reload} />
        : !cmp ? <PaneSkeleton rows={8} />
        : nothing ? <EmptyState compact art="chart" title="Nothing to compare" description="Neither run reported metrics. Compare runs that finished successfully." />
        : (
          <div className="flex flex-col gap-4">
            {cmp.metrics.length > 0 && <Card flush title="Metrics"><Table columns={metricCols} rows={cmp.metrics} rowKey={(d) => d.name} density="dense" minWidth={520} /></Card>}
            {cmp.perField.length > 0 && <Card flush title="Per-field F1"><Table columns={fieldCols} rows={cmp.perField} rowKey={(d) => d.name} density="dense" minWidth={520} /></Card>}
            <Card title={`Changed examples (${cmp.changed.length})`}
              hint={cmp.counts.compared !== null ? `${cmp.counts.regressed ?? 0} regressed and ${cmp.counts.improved ?? 0} improved of ${cmp.counts.compared} compared.` : undefined}>
              {cmp.changed.length === 0 ? <div className="text-[var(--muted)]">Every example has the same outcome in both runs.</div> : (
                <ul className="flex max-h-[320px] flex-col gap-2 overflow-auto">{cmp.changed.map((c) => <ChangedRow key={c.documentId} ex={c} projectId={projectId} />)}</ul>
              )}
            </Card>
            {(cmp.onlyA.length > 0 || cmp.onlyB.length > 0) && (
              <Notice tone="info">{cmp.onlyA.length} example{cmp.onlyA.length === 1 ? " is" : "s are"} only in run A and {cmp.onlyB.length} only in run B, for instance because the set changed or a sample was used. They are left out of the changes above.</Notice>
            )}
          </div>
        )}
    </Dialog>
  );
}
