// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Fragment, useState, type ReactNode } from "react";
import { ChevronDown, ChevronRight, CircleCheckBig, Coins, Download, ExternalLink, FlaskConical, Square, Target, Timer, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { downloadAiContent } from "@/components/export";
import { Badge, Button, EmptyState, Page, PageHeader, cx, toast } from "@/components/shell";
import { ConfirmDialog, ErrorBox } from "@/components/ml/ui";
import { PageSkeleton, Stat, compact, fmtDate, fmtMs } from "@/components/ai/gateway/ui";
import { usePoll } from "../search/usePoll";
import { EVALS_HOME, evaluationHref, tracesHref, type EvalResult, type RunDetailData } from "./types";
import { PassBadge, RunProgress, RunStatusBadge, ScoreBadge, TH, TargetLabel, fmtPct, fmtScore } from "./ui";

const TD = "max-w-0 truncate px-3 py-1 align-middle";

function Block({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <div className="mb-1 text-[12px] font-semibold text-[var(--muted)]">{label}</div>
      <div className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-2 leading-5">{children}</div>
    </div>
  );
}

function ResultDetail({ r }: { r: EvalResult }) {
  return (
    <div className="grid grid-cols-2 gap-4 p-3">
      <Block label="Input">{r.input}</Block>
      <Block label="Output">{r.output ?? <span className="text-[var(--muted)]">No output</span>}</Block>
      {r.expected && <Block label="Expected answer">{r.expected}</Block>}
      {r.rubric && <Block label="Rubric">{r.rubric}</Block>}
      <Block label="Judge rationale">{r.rationale ?? <span className="text-[var(--muted)]">None</span>}</Block>
      {r.error && <Block label="Error"><span className="text-[var(--err)]">{r.error}</span></Block>}
      <div className="col-span-2 text-[12px] text-[var(--muted)]">{r.input_tokens.toLocaleString()} input tokens, {r.output_tokens.toLocaleString()} output tokens</div>
    </div>
  );
}

export default function RunDetail({ id }: { id: string }) {
  const router = useRouter();
  const path = `/api/evals/runs/${encodeURIComponent(id)}`;
  const { data, error, reload } = usePoll<RunDetailData>(path, 2000, (d) => d.run.status === "running");
  const [open, setOpen] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [deleting, setDeleting] = useState(false);

  if (error && !data) return <Page><PageHeader breadcrumb={[{ label: "AI Gateway", href: "/ai-gateway" }, { label: "Evaluations", href: EVALS_HOME }, { label: "Run" }]} icon={<FlaskConical />} iconHue="emerald" title="Eval run" /><ErrorBox>{error}</ErrorBox></Page>;
  if (!data) return <Page><PageHeader breadcrumb={[{ label: "AI Gateway", href: "/ai-gateway" }, { label: "Evaluations", href: EVALS_HOME }, { label: "Run" }]} icon={<FlaskConical />} iconHue="emerald" title="Eval run" /><PageSkeleton /></Page>;

  const { run, results } = data;
  const exp = run.mlflow.experiment_id;

  async function stop() {
    setStopping(true);
    try { await api(`${path}/stop`, { method: "POST" }); toast.success("Run stopped"); reload(); } catch (e) { toast.error(e); } finally { setStopping(false); }
  }

  return (
    <Page>
      <PageHeader
        breadcrumb={[{ label: "AI Gateway", href: "/ai-gateway" }, { label: "Evaluations", href: EVALS_HOME }, { label: run.name }]}
        icon={<FlaskConical />} iconHue="emerald"
        title={run.name}
        description={<span className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <RunStatusBadge status={run.status} />
          <Link href={`/ai-gateway/evals/sets/${encodeURIComponent(run.set_id)}`} className="text-[var(--link)] hover:underline">{run.set_name}</Link>
          <span className="inline-flex"><TargetLabel target={run.target} /></span>
          {run.judge_model && <span>Judge {run.judge_model}</span>}
          <span>Started {fmtDate(run.started_at)}{run.finished_at ? `, finished ${fmtDate(run.finished_at)}` : ""}</span>
        </span>}
        actions={<>
          {exp && <Button href={evaluationHref(exp)} icon={<ExternalLink />}>MLflow evaluation</Button>}
          <Button icon={<Download />} onClick={() => { void downloadAiContent(`/api/evals/runs/${encodeURIComponent(run.id)}/export?format=csv`, `eval-${run.id}.csv`); }}>Export</Button>
          {run.status === "running" && <Button icon={<Square />} loading={stopping} onClick={stop}>Stop</Button>}
          <Button variant="danger" icon={<Trash2 />} onClick={() => setDeleting(true)}>Delete</Button>
        </>}
      />
      {error && <div className="mb-3"><ErrorBox>{error}</ErrorBox></div>}
      {run.error && <div className="mb-3"><ErrorBox>{run.error}</ErrorBox></div>}
      {run.status === "running" && (
        <div className="mb-4 flex items-center gap-3"><span className="text-[var(--muted)]">Scoring rows</span><RunProgress run={run} /></div>
      )}
      <div className="mb-6 grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat icon={<Target />} hue="violet" label="Mean score" value={run.summary.mean_score === null ? "-" : <>{fmtScore(run.summary.mean_score)}<span className="text-[13px] font-normal text-[var(--muted)]"> / 5</span></>} />
        <Stat icon={<CircleCheckBig />} hue="emerald" label="Pass rate" value={fmtPct(run.summary.pass_rate)} sub="Score of 4 or more" />
        <Stat icon={<Timer />} hue="amber" label="Average latency" value={fmtMs(run.summary.avg_latency_ms)} />
        <Stat icon={<Coins />} hue="cyan" label="Tokens" value={compact(run.summary.input_tokens + run.summary.output_tokens)} sub={`${run.summary.input_tokens.toLocaleString()} in, ${run.summary.output_tokens.toLocaleString()} out`} />
      </div>

      <h2 className="mb-2 text-[14px] font-semibold">Results</h2>
      <div className="overflow-x-auto">
        <table className="w-full table-fixed border-separate border-spacing-0 text-[13px]">
          <colgroup><col style={{ width: 32 }} /><col style={{ width: "19%" }} /><col style={{ width: "14%" }} /><col style={{ width: "19%" }} /><col style={{ width: 64 }} /><col style={{ width: 72 }} /><col /><col style={{ width: 84 }} /><col style={{ width: 64 }} /></colgroup>
          <thead>
            <tr>
              <th className={TH}><span className="sr-only">Expand</span></th>
              {["Input", "Expected", "Output", "Score", "Result", "Rationale", "Latency", "Trace"].map((h) => <th key={h} scope="col" className={TH}>{h}</th>)}
            </tr>
          </thead>
          <tbody>
            {results.map((r) => {
              const expanded = open === r.row_id;
              const cell = "border-b border-[var(--divider)]";
              return (
                <Fragment key={r.row_id}>
                  <tr onClick={() => setOpen(expanded ? null : r.row_id)} className={cx("cursor-pointer hover:bg-[var(--hover)]", expanded && "bg-[var(--selected)]")}>
                    <td className={cx(cell, "px-3 py-1")} aria-label={expanded ? "Collapse" : "Expand"}>{expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</td>
                    <td className={cx(cell, TD)} title={r.input}>{r.input}</td>
                    <td className={cx(cell, TD)} title={r.expected ?? undefined}>{r.expected ?? <span className="text-[var(--muted)]">-</span>}</td>
                    <td className={cx(cell, TD)} title={r.output ?? undefined}>{r.error && !r.output ? <Badge tone="err">Error</Badge> : r.output ?? <span className="text-[var(--muted)]">-</span>}</td>
                    <td className={cx(cell, "px-3 py-1")}><ScoreBadge score={r.score} /></td>
                    <td className={cx(cell, "px-3 py-1")}><PassBadge passed={r.passed} /></td>
                    <td className={cx(cell, TD)} title={r.rationale ?? r.error ?? undefined}>{r.rationale ?? (r.error ? <span className="text-[var(--err)]">{r.error}</span> : <span className="text-[var(--muted)]">-</span>)}</td>
                    <td className={cx(cell, "px-3 py-1")}>{fmtMs(r.latency_ms)}</td>
                    <td className={cx(cell, "px-3 py-1")}>
                      {r.trace_id && exp ? <Link href={tracesHref(exp)} onClick={(e) => e.stopPropagation()} title={`Trace ${r.trace_id}`} className="text-[var(--link)] hover:underline">Trace</Link> : <span className="text-[var(--muted)]">-</span>}
                    </td>
                  </tr>
                  {expanded && <tr><td colSpan={9} className={cx(cell, "bg-[var(--surface-1)]")}><ResultDetail r={r} /></td></tr>}
                </Fragment>
              );
            })}
          </tbody>
        </table>
        {results.length === 0 && (
          <EmptyState art="list" compact title={run.status === "running" ? "Waiting for the first results" : "No results"}
            description={run.status === "running" ? "Rows appear here as they are answered and scored." : "This run finished without scoring any rows."} />
        )}
      </div>
      {deleting && (
        <ConfirmDialog title="Delete run" confirmLabel="Delete" onCancel={() => setDeleting(false)}
          message={<>Delete run <strong>{run.name}</strong> and its results?</>}
          onConfirm={async () => { await api(path, { method: "DELETE" }); toast.success("Run deleted"); router.push(EVALS_HOME); }} />
      )}
    </Page>
  );
}
