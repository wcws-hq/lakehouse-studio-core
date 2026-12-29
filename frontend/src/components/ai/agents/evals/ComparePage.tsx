// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Fragment, useState } from "react";
import { ChevronDown, ChevronRight, GitCompare } from "lucide-react";
import { useFetch } from "@/components/admin/ui";
import { Button, EmptyState, Page, PageHeader, cx } from "@/components/shell";
import { ErrorBox } from "@/components/ml/ui";
import { PageSkeleton, Stat, compact, fmtMs } from "@/components/ai/gateway/ui";
import { EVALS_HOME, type CompareCell, type CompareData } from "./types";
import { PassBadge, ScoreBadge, TH, TargetLabel, fmtPct, fmtScore } from "./ui";

/** Score change against the first run: green for better, red for worse. */
function Delta({ score, base }: { score: number | null; base: number | null }) {
  if (score === null || base === null) return null;
  const d = score - base;
  if (d === 0) return <span className="text-[12px] text-[var(--muted)]">same</span>;
  return <span className={cx("text-[12px] font-medium", d > 0 ? "text-[var(--ok)]" : "text-[var(--err)]")}>{d > 0 ? "+" : ""}{Number.isInteger(d) ? d : d.toFixed(1)}</span>;
}

function OutputBlock({ cell }: { cell: CompareCell | null }) {
  if (!cell) return <span className="text-[var(--muted)]">Not in this run</span>;
  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2"><ScoreBadge score={cell.score} /><PassBadge passed={cell.passed} /></div>
      <div className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-2 leading-5">{cell.output ?? <span className="text-[var(--muted)]">No output</span>}</div>
      {cell.rationale && <div className="text-[12px] text-[var(--muted)]">{cell.rationale}</div>}
      {cell.error && <div className="text-[12px] text-[var(--err)]">{cell.error}</div>}
    </div>
  );
}

export default function ComparePage() {
  const param = useSearchParams().get("runs") ?? "";
  const ids = param.split(",").map((s) => s.trim()).filter(Boolean);
  const valid = ids.length >= 2 && ids.length <= 3;
  const { data, error } = useFetch<CompareData>(valid ? `/api/evals/compare?runs=${ids.map(encodeURIComponent).join(",")}` : null);
  const [open, setOpen] = useState<string | null>(null);

  const header = <PageHeader breadcrumb={[{ label: "AI Gateway", href: "/ai-gateway" }, { label: "Evaluations", href: EVALS_HOME }, { label: "Compare runs" }]} icon={<GitCompare />} iconHue="violet" title="Compare runs" description="Scores, latency and answers side by side." />;
  if (!valid) {
    return (
      <Page>{header}
        <EmptyState art="chart" title="Pick 2 or 3 runs to compare" description="Select runs with the checkboxes in the Runs list, then press Compare."
          action={<Button href={EVALS_HOME} variant="primary">Back to evaluations</Button>} />
      </Page>
    );
  }
  if (error) return <Page>{header}<ErrorBox>{error}</ErrorBox></Page>;
  if (!data) return <Page>{header}<PageSkeleton /></Page>;

  const { runs, rows } = data;
  const base = runs[0]?.summary.mean_score ?? null;
  const cell = "border-b border-[var(--divider)]";
  return (
    <Page>
      {header}
      <div className="mb-6 grid gap-3" style={{ gridTemplateColumns: `repeat(${runs.length}, minmax(0, 1fr))` }}>
        {runs.map((r, i) => {
          const d = i > 0 && r.summary.mean_score !== null && base !== null ? r.summary.mean_score - base : null;
          return (
            <div key={r.id} className="min-w-0 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]">
              <Link href={`/ai-gateway/evals/runs/${encodeURIComponent(r.id)}`} className="block truncate text-[15px] font-semibold text-[var(--link)] hover:underline" title={r.name}>{r.name}</Link>
              <div className="mt-1 text-[var(--muted)]">{r.set_name}</div>
              <div className="mt-1"><TargetLabel target={r.target} /></div>
              <div className="mt-3 grid grid-cols-2 gap-2">
                <Stat label="Mean score" value={fmtScore(r.summary.mean_score)} sub={d === null ? undefined : `${d > 0 ? "+" : ""}${d.toFixed(2)} vs first run`} tone={d === null ? undefined : d > 0 ? "ok" : d < 0 ? "err" : undefined} />
                <Stat label="Pass rate" value={fmtPct(r.summary.pass_rate)} />
                <Stat label="Avg latency" value={fmtMs(r.summary.avg_latency_ms)} />
                <Stat label="Tokens" value={compact(r.summary.input_tokens + r.summary.output_tokens)} />
              </div>
            </div>
          );
        })}
      </div>

      <h2 className="mb-2 text-[14px] font-semibold">Rows</h2>
      <div className="overflow-x-auto">
        <table className="w-full table-fixed border-separate border-spacing-0 text-[13px]">
          <colgroup><col style={{ width: 32 }} /><col style={{ width: "24%" }} />{runs.map((r) => <col key={r.id} />)}</colgroup>
          <thead>
            <tr>
              <th className={TH}><span className="sr-only">Expand</span></th>
              <th scope="col" className={TH}>Input</th>
              {runs.map((r) => <th key={r.id} scope="col" className={cx(TH, "max-w-0 truncate")} title={r.name}>{r.name}</th>)}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const expanded = open === row.row_id;
              const first = runs[0] ? row.results[runs[0].id] ?? null : null;
              return (
                <Fragment key={row.row_id}>
                  <tr onClick={() => setOpen(expanded ? null : row.row_id)} className={cx("cursor-pointer align-top hover:bg-[var(--hover)]", expanded && "bg-[var(--selected)]")}>
                    <td className={cx(cell, "px-3 py-2")} aria-label={expanded ? "Collapse" : "Expand"}>{expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</td>
                    <td className={cx(cell, "px-3 py-2")}><div className="line-clamp-3 break-words" title={row.input}>{row.input}</div></td>
                    {runs.map((r, i) => {
                      const c = row.results[r.id] ?? null;
                      return (
                        <td key={r.id} className={cx(cell, "px-3 py-2")}>
                          {c ? (
                            <>
                              <div className="flex items-center gap-2"><ScoreBadge score={c.score} />{i > 0 && <Delta score={c.score} base={first?.score ?? null} />}</div>
                              <div className="mt-1 line-clamp-3 break-words text-[var(--muted)]" title={c.output ?? undefined}>{c.output ?? (c.error ? <span className="text-[var(--err)]">{c.error}</span> : "No output")}</div>
                            </>
                          ) : <span className="text-[var(--muted)]">-</span>}
                        </td>
                      );
                    })}
                  </tr>
                  {expanded && (
                    <tr className="bg-[var(--surface-1)]">
                      <td className={cell} />
                      <td className={cx(cell, "px-3 py-3 align-top")}>
                        <div className="mb-1 text-[12px] font-semibold text-[var(--muted)]">Input</div>
                        <div className="max-h-56 overflow-auto whitespace-pre-wrap break-words leading-5">{row.input}</div>
                        {row.expected && <>
                          <div className="mb-1 mt-3 text-[12px] font-semibold text-[var(--muted)]">Expected answer</div>
                          <div className="max-h-56 overflow-auto whitespace-pre-wrap break-words leading-5">{row.expected}</div>
                        </>}
                      </td>
                      {runs.map((r) => <td key={r.id} className={cx(cell, "px-3 py-3 align-top")}><OutputBlock cell={row.results[r.id] ?? null} /></td>)}
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
        {rows.length === 0 && <EmptyState art="list" compact title="No rows to compare" description="These runs have no scored rows yet." />}
      </div>
    </Page>
  );
}
