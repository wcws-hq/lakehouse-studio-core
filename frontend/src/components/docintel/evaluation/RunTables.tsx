// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { ChevronLeft, ChevronRight, ExternalLink } from "lucide-react";
import { Badge, Button, Chip, Dialog, EmptyState, IconButton, Table, type Column, type SortState } from "@/components/shell";
import { ExportMenu } from "@/components/export";
import { LoadError, Card, ConfidenceBar, Notice, fmtCost, fmtMs, fmtNum, fmtPct, PaneSkeleton } from "../ui";
import { projectHref } from "../ProjectShell";
import type { EvalGate } from "../types";
import { DocLink } from "./DocLink";
import { fmtMetric, metricLabel, type ExampleRow, type FieldMetric, type LabelMetric, type RunMetrics } from "./metrics";
import { valueText } from "./shared";

// ---------------------------------------------------------------- headline numbers

type MetricRow = { label: string; text: string; raw: number | null };
type MetricGroup = { title: string; rows: MetricRow[] };

/** The headline numbers of a run in groups; a number the run does not have is left out. */
export function metricGroups(m: RunMetrics): MetricGroup[] {
  const pct = (label: string, v: number | null): MetricRow[] => (v === null ? [] : [{ label, text: fmtPct(v, 1), raw: v }]);
  const ms = (label: string, v: number | null): MetricRow[] => (v === null ? [] : [{ label, text: fmtMs(v), raw: v }]);
  const count = (label: string, v: number | null): MetricRow[] => (v === null ? [] : [{ label, text: fmtNum(v), raw: v }]);
  const groups: MetricGroup[] = [
    { title: "Examples", rows: [...count("In the set", m.examples), ...count("Scored", m.evaluated), ...count("Failed to run", m.errored)] },
    { title: "Fields (micro)", rows: [...pct("Precision", m.micro?.precision ?? null), ...pct("Recall", m.micro?.recall ?? null), ...pct("F1", m.micro?.f1 ?? null), ...pct("Accuracy", m.micro?.accuracy ?? null), ...pct("Exact accuracy", m.exactAccuracy)] },
    { title: "Fields (macro)", rows: [...pct("Precision", m.macro?.precision ?? null), ...pct("Recall", m.macro?.recall ?? null), ...pct("F1", m.macro?.f1 ?? null), ...pct("Accuracy", m.macro?.accuracy ?? null)] },
    { title: "Labels", rows: [...pct("Accuracy", m.labelAccuracy), ...pct("Macro F1", m.labelMacroF1), ...pct("Micro F1", m.labelMicroF1)] },
    { title: "Trust", rows: [...pct("Citation precision", m.citationPrecision), ...pct("Coverage", m.coverage), ...pct("Calibration error (ECE)", m.ece), ...pct("ECE of fields", m.eceFields), ...pct("ECE of labels", m.eceLabels), ...pct("Brier score", m.brier)] },
    { title: "Speed", rows: [...ms("Mean", m.latency?.mean ?? null), ...ms("Median (p50)", m.latency?.p50 ?? null), ...ms("p95", m.latency?.p95 ?? null), ...ms("p99", m.latency?.p99 ?? null), ...ms("Slowest", m.latency?.max ?? null)] },
    { title: "Usage", rows: [...count("Tokens in", m.tokensIn), ...count("Tokens out", m.tokensOut), ...count("Model calls", m.modelCalls), ...(m.costUsd === null ? [] : [{ label: "Cost", text: fmtCost(m.costUsd), raw: m.costUsd }])] },
  ];
  return groups.filter((g) => g.rows.length > 0);
}

/** The numbers of a run in groups of cards. */
export function MetricCards({ groups }: { groups: MetricGroup[] }) {
  return (
    <div className="grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(210px,1fr))]">
      {groups.map((g) => (
        <section key={g.title} className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] px-4 py-3 shadow-[var(--shadow-card)]" aria-label={g.title}>
          <h3 className="mb-1.5 text-[12px] font-semibold tracking-wide text-[var(--muted)]">{g.title}</h3>
          <dl className="flex flex-col gap-1">
            {g.rows.map((r) => (
              <div key={r.label} className="flex items-baseline justify-between gap-3">
                <dt className="text-[13px] text-[var(--muted)]">{r.label}</dt>
                <dd className="text-[14px] font-medium tabular-nums">{r.text}</dd>
              </div>
            ))}
          </dl>
        </section>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- per field and per label

type ScoreCol<T> = { key: keyof T & string; header: string; width?: string; kind: "text" | "count" | "score" | "share" };

/** A sortable table of scores per field or per label: scores get the confidence coloring, shares are plain percentages. */
function ScoreTable<T extends { name: string }>({ rows, cols, nameHeader, empty }: { rows: T[]; cols: ScoreCol<T>[]; nameHeader: string; empty: string }) {
  const [sort, setSort] = useState<SortState>({ key: "name", dir: "asc" });
  const sorted = useMemo(() => {
    const dir = sort.dir === "asc" ? 1 : -1;
    const value = (r: T) => (r as Record<string, unknown>)[sort.key];
    return rows.slice().sort((a, b) => {
      const x = value(a);
      const y = value(b);
      if (typeof x === "string" && typeof y === "string") return x.localeCompare(y) * dir;
      return ((typeof x === "number" ? x : -Infinity) - (typeof y === "number" ? y : -Infinity)) * dir;
    });
  }, [rows, sort]);
  const columns: Column<T>[] = [
    { key: "name", header: nameHeader, sortable: true, cell: (r) => <span className="block truncate font-mono text-[12px]" title={r.name}>{r.name}</span> },
    ...cols.map((c): Column<T> => ({
      key: c.key, header: c.header, width: c.width ?? "100px", align: "right", sortable: true,
      cell: (r) => {
        const v = (r as Record<string, unknown>)[c.key];
        const n = typeof v === "number" ? v : null;
        if (c.kind === "score") return <ConfidenceBar value={n} compact label={c.header} />;
        if (c.kind === "share") return <span className="tabular-nums">{fmtPct(n, 1)}</span>;
        return <span className="tabular-nums">{fmtNum(n)}</span>;
      },
    })),
  ];
  return <Table columns={columns} rows={sorted} rowKey={(r) => r.name} sort={sort} onSort={setSort} density="dense" minWidth={640} empty={<EmptyState compact art="list" title={empty} />} />;
}

export function PerFieldTable({ fields }: { fields: FieldMetric[] }) {
  return (
    <ScoreTable<FieldMetric> rows={fields} nameHeader="Field" empty="No per-field scores in this run"
      cols={[
        { key: "support", header: "Support", kind: "count", width: "84px" }, { key: "precision", header: "Precision", kind: "score" }, { key: "recall", header: "Recall", kind: "score" },
        { key: "f1", header: "F1", kind: "score", width: "84px" }, { key: "accuracy", header: "Accuracy", kind: "score" }, { key: "coverage", header: "Coverage", kind: "share" },
        { key: "meanConfidence", header: "Mean confidence", kind: "share", width: "130px" }, { key: "citationPrecision", header: "Citations", kind: "share" },
      ]} />
  );
}

export function PerLabelTable({ labels }: { labels: LabelMetric[] }) {
  return (
    <ScoreTable<LabelMetric> rows={labels} nameHeader="Label" empty="No per-label scores in this run"
      cols={[{ key: "support", header: "Support", kind: "count", width: "84px" }, { key: "predicted", header: "Predicted", kind: "count", width: "90px" }, { key: "precision", header: "Precision", kind: "score" }, { key: "recall", header: "Recall", kind: "score" }, { key: "f1", header: "F1", kind: "score", width: "84px" }]} />
  );
}

// ---------------------------------------------------------------- gate

/** Value and threshold of one check, in the unit of its metric. */
function checkValue(metric: string, v: number | null): string {
  return v === null ? "missing" : fmtMetric(metric, v);
}

/** The gate of a run: pass or fail, and every check with its value against its threshold. */
export function GatePanel({ gate, error, loading, onRetry, thresholdsHref }: { gate: EvalGate | null; error: string | null; loading: boolean; onRetry: () => void; thresholdsHref: string }) {
  const columns: Column<EvalGate["checks"][number]>[] = [
    { key: "check", header: "Check", cell: (c) => <span className="block truncate" title={c.name}>{c.label || metricLabel(c.name)}</span> },
    { key: "value", header: "Value", width: "100px", align: "right", cell: (c) => <span className="tabular-nums">{checkValue(c.metric ?? c.name, c.value)}</span> },
    { key: "threshold", header: "Required", width: "120px", align: "right", cell: (c) => <span className="tabular-nums">{c.operator ?? (c.name.startsWith("max_") ? "<=" : ">=")} {checkValue(c.metric ?? c.name, c.threshold)}</span> },
    { key: "result", header: "Result", width: "96px", cell: (c) => <Badge tone={c.passed ? "ok" : "err"} dot>{c.passed ? "Passed" : "Failed"}</Badge> },
  ];
  return (
    <Card title="Gate" hint="The thresholds of the set, checked against this run."
      actions={gate ? <Badge tone={gate.passed ? "ok" : "err"} dot>{gate.passed ? "Gate passed" : "Gate failed"}</Badge> : undefined}>
      {error ? <LoadError compact title="The gate could not be read" message={error} onRetry={onRetry} />
        : loading || !gate ? <PaneSkeleton rows={4} />
        : gate.checks.length === 0 ? (
          <Notice tone="info">The set has no thresholds, so every run passes. Add checks on the <Link className="underline" href={thresholdsHref}>Thresholds tab</Link>.</Notice>
        ) : <Table columns={columns} rows={gate.checks} rowKey={(c) => c.name} density="dense" minWidth={460} />}
    </Card>
  );
}

// ---------------------------------------------------------------- examples

const EXAMPLE_PAGE = 25;
type ExampleFilter = "all" | "fail" | "pass";

function whatWasWrong(r: ExampleRow): string {
  if (r.error) return r.error;
  const parts = [...(r.wrong.length ? [`${r.wrong.length} field${r.wrong.length === 1 ? "" : "s"}: ${r.wrong.join(", ")}`] : []), ...(r.labelCorrect === false ? [`label ${r.labelPredicted.join(", ") || "none"} instead of ${r.labelExpected.join(", ") || "none"}`] : [])];
  return parts.join("; ");
}

function ExampleDialog({ row, projectId, onClose }: { row: ExampleRow; projectId: string; onClose: () => void }) {
  return (
    <Dialog title={row.filename || row.documentId} width={820} onClose={onClose}
      description={<span className="inline-flex items-center gap-2">{row.outcome === "pass" ? <Badge tone="ok" dot>Passed</Badge> : <Badge tone="err" dot>Failed</Badge>}{row.latencyMs !== null && fmtMs(row.latencyMs)}</span>}
      footer={<><Button onClick={onClose}>Close</Button><Button variant="primary" icon={<ExternalLink />} href={projectHref(projectId, "documents", row.documentId)}>Open in the viewer</Button></>}>
      <div className="flex flex-col gap-4">
        {row.error && <Notice tone="err">{row.error}</Notice>}
        {row.fields.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[640px] text-[13px]">
              <thead><tr className="text-left text-[12px] text-[var(--muted)]"><th className="py-1.5 pr-3 font-semibold">Field</th><th className="py-1.5 pr-3 font-semibold">Expected</th><th className="py-1.5 pr-3 font-semibold">Extracted</th><th className="py-1.5 pr-3 font-semibold">Result</th><th className="py-1.5 font-semibold">Confidence</th></tr></thead>
              <tbody>
                {row.fields.map((f) => (
                  <tr key={f.name} className="border-t border-[var(--divider)] align-top">
                    <td className="py-1.5 pr-3 font-mono text-[12px]">{f.name}</td>
                    <td className="py-1.5 pr-3 break-all">{valueText(f.expected) || "-"}</td>
                    <td className="py-1.5 pr-3 break-all">{valueText(f.predicted) || "-"}{f.detail && <div className="text-[12px] text-[var(--muted)]">{f.detail}</div>}</td>
                    <td className="py-1.5 pr-3">{f.correct === null ? <span className="text-[var(--faint)]">-</span> : <Badge tone={f.correct ? "ok" : "err"} dot>{f.correct ? "Correct" : "Wrong"}</Badge>}</td>
                    <td className="py-1.5"><ConfidenceBar value={f.confidence} compact /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {(row.labelExpected.length > 0 || row.labelPredicted.length > 0) && (
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
            <div className="flex items-center gap-1.5"><span className="text-[var(--muted)]">Expected labels</span>{row.labelExpected.map((l) => <Badge key={l}>{l}</Badge>)}{row.labelExpected.length === 0 && "none"}</div>
            <div className="flex items-center gap-1.5"><span className="text-[var(--muted)]">Predicted labels</span>{row.labelPredicted.map((l) => <Badge key={l} tone={row.labelCorrect === false ? "err" : "ok"}>{l}</Badge>)}{row.labelPredicted.length === 0 && "none"}</div>
          </div>
        )}
        {row.fields.length === 0 && row.labelExpected.length === 0 && row.labelPredicted.length === 0 && !row.error && <div className="text-[var(--muted)]">This example recorded no field or label results.</div>}
      </div>
    </Dialog>
  );
}

/** Every example of a run with its outcome. Failures come first by default; a row opens the expected and extracted values, and the document links to the viewer. */
export function ExamplesPanel({ rows, projectId, fileName }: { rows: ExampleRow[]; projectId: string; fileName: string }) {
  const failed = rows.filter((r) => r.outcome === "fail").length;
  const [filter, setFilter] = useState<ExampleFilter | null>(null);
  const active: ExampleFilter = filter ?? (failed > 0 ? "fail" : "all");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<ExampleRow | null>(null);
  const shown = useMemo(() => (active === "all" ? rows : rows.filter((r) => r.outcome === active)), [rows, active]);
  const page = shown.slice(offset, offset + EXAMPLE_PAGE);
  const choose = (f: ExampleFilter) => { setFilter(f); setOffset(0); };

  const columns: Column<ExampleRow>[] = [
    { key: "doc", header: "Document", width: "26%", cell: (r) => <DocLink projectId={projectId} documentId={r.documentId} /> },
    { key: "result", header: "Result", width: "96px", cell: (r) => <Badge tone={r.outcome === "pass" ? "ok" : "err"} dot>{r.outcome === "pass" ? "Passed" : "Failed"}</Badge> },
    { key: "wrong", header: "What was wrong", cell: (r) => { const t = whatWasWrong(r); return <span className="block truncate text-[12px]" title={t}>{t || <span className="text-[var(--faint)]">Nothing</span>}</span>; } },
    { key: "latency", header: "Time", width: "84px", align: "right", cell: (r) => <span className="tabular-nums">{fmtMs(r.latencyMs)}</span> },
    { key: "cost", header: "Cost", width: "84px", align: "right", cell: (r) => <span className="tabular-nums">{fmtCost(r.costUsd)}</span> },
  ];

  return (
    <Card flush title="Examples" hint="Open a row for the expected and extracted values."
      actions={<ExportMenu fileName={`${fileName}-examples`} subject="examples" variant="icon" frame={() => ({
        columns: [{ name: "Document" }, { name: "Result" }, { name: "Wrong" }, { name: "Expected labels" }, { name: "Predicted labels" }, { name: "Latency ms" }, { name: "Cost USD" }],
        rows: shown.map((r) => [r.filename || r.documentId, r.outcome, whatWasWrong(r), r.labelExpected.join("; "), r.labelPredicted.join("; "), r.latencyMs, r.costUsd]),
      })} />}>
      <div className="flex flex-wrap items-center gap-2 px-4 pb-2" role="group" aria-label="Filter examples by result">
        <Chip selected={active === "fail"} onClick={() => choose("fail")}>Failed ({failed})</Chip>
        <Chip selected={active === "pass"} onClick={() => choose("pass")}>Passed ({rows.length - failed})</Chip>
        <Chip selected={active === "all"} onClick={() => choose("all")}>All ({rows.length})</Chip>
      </div>
      <Table columns={columns} rows={page} rowKey={(r) => r.documentId} onRowClick={setOpen} minWidth={760}
        empty={<EmptyState compact art="list" title={rows.length === 0 ? "This run has no example results" : active === "fail" ? "No example failed" : "No example matches"} />} />
      {shown.length > EXAMPLE_PAGE && (
        <div className="flex items-center justify-end gap-2 border-t border-[var(--divider)] px-3 py-2 text-[12px] text-[var(--muted)]">
          <span>{offset + 1} to {Math.min(offset + EXAMPLE_PAGE, shown.length)} of {shown.length}</span>
          <IconButton label="Previous page" icon={<ChevronLeft />} size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - EXAMPLE_PAGE))} />
          <IconButton label="Next page" icon={<ChevronRight />} size="sm" disabled={offset + EXAMPLE_PAGE >= shown.length} onClick={() => setOffset(offset + EXAMPLE_PAGE)} />
        </div>
      )}
      {open && <ExampleDialog row={open} projectId={projectId} onClose={() => setOpen(null)} />}
    </Card>
  );
}
