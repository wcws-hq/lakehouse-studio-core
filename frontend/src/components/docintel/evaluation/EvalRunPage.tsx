// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { CheckCircle2, Clock, Coins, ExternalLink, FlaskConical, Gauge, RotateCcw, Square, Tags, Target } from "lucide-react";
import { Button, Page, PageHeader, Skeleton, toast } from "@/components/shell";
import { ExportMenu } from "@/components/export";
import { LearnMore } from "@/components/help/LearnMore";
import { send, useDocAccess, useFetch } from "../api";
import { projectCrumbs, projectHref, useProjectCtx } from "../ProjectShell";
import { Card, CopyId, KeyValueList, JsonBlock, LoadError, Notice, Stat, StatRow, StatusChip, fmtCost, fmtDuration, fmtMs, fmtPct, parseTime, whenShort } from "../ui";
import type { EvalGate, EvalRunRecord, EvalSetRecord } from "../types";
import { readExamples, readMetrics, type RunMetrics } from "./metrics";
import { ACTIVE_EVAL, EvalProgressBar } from "./RunProgress";
import { CalibrationChart, ConfusionChart, FieldF1Chart, LatencyChart } from "./RunCharts";
import { ExamplesPanel, GatePanel, MetricCards, PerFieldTable, PerLabelTable, metricGroups } from "./RunTables";
import { GateChip } from "./shared";

const POLL_MS = 2000;

/** Rows of the metrics download: the headline numbers, then every field and label with its scores. */
function exportRows(m: RunMetrics): (string | number | null)[][] {
  const rows: (string | number | null)[][] = metricGroups(m).flatMap((g) => g.rows.map((r): (string | number | null)[] => [g.title, r.label, r.raw]));
  for (const f of m.perField) rows.push(["Field " + f.name, "Support", f.support], ["Field " + f.name, "Precision", f.precision], ["Field " + f.name, "Recall", f.recall], ["Field " + f.name, "F1", f.f1], ["Field " + f.name, "Accuracy", f.accuracy]);
  for (const l of m.perLabel) rows.push(["Label " + l.name, "Support", l.support], ["Label " + l.name, "Precision", l.precision], ["Label " + l.name, "Recall", l.recall], ["Label " + l.name, "F1", l.f1]);
  return rows;
}

function refText(ref: { name: string; version: string } | null): string {
  return ref ? `${ref.name}@${ref.version}` : "-";
}

/** One evaluation run: progress while it works, then the gate, every metric, the charts and the per-example results. */
export function EvalRunPage() {
  const { project } = useProjectCtx();
  const params = useParams<{ set: string; run: string }>();
  const setId = decodeURIComponent(params.set);
  const runId = decodeURIComponent(params.run);
  const router = useRouter();
  const access = useDocAccess();
  const [interval, setIntervalMs] = useState(0);
  const [stopping, setStopping] = useState(false);
  const [repeating, setRepeating] = useState(false);
  const run = useFetch<EvalRunRecord>(`/api/docintel/eval/runs/${encodeURIComponent(runId)}`, interval);
  const set = useFetch<{ set: EvalSetRecord }>(`/api/docintel/eval/sets/${encodeURIComponent(setId)}`);
  const record = run.data && run.data.id === runId ? run.data : null;
  const active = !!record && ACTIVE_EVAL.includes(record.status);
  if (active !== interval > 0) setIntervalMs(active ? POLL_MS : 0);
  const succeeded = record?.status === "succeeded";
  const gate = useFetch<EvalGate>(succeeded ? `/api/docintel/eval/runs/${encodeURIComponent(runId)}/gate` : null);
  const metrics = useMemo(() => (record ? readMetrics(record) : null), [record]);
  const examples = useMemo(() => (record ? readExamples(record) : []), [record]);

  const setName = set.data?.set.name ?? "Evaluation set";
  const crumbs = projectCrumbs(project, { label: "Evaluation", segment: "evaluation" }, setName);
  crumbs[crumbs.length - 1] = { label: setName, href: projectHref(project.id, "evaluation", setId) };
  crumbs.push({ label: record ? record.name || `Run ${record.id.slice(-6)}` : "Run" });

  async function cancel() {
    setStopping(true);
    try {
      await send("POST", `/api/docintel/eval/runs/${encodeURIComponent(runId)}/cancel`);
      toast.info("Canceling the evaluation run");
      run.reload();
    } finally { setStopping(false); }
  }

  /** Starts a new run with the same settings (schema, taxonomy, engines, sample) as this failed or canceled one. */
  async function runAgain() {
    setRepeating(true);
    try {
      const next = await send<EvalRunRecord>("POST", `/api/docintel/eval/sets/${encodeURIComponent(setId)}/runs`, (record?.config as { request?: unknown } | undefined)?.request ?? {});
      toast.success("Evaluation run started");
      router.push(projectHref(project.id, "evaluation", setId, "runs", next.id));
    } finally { setRepeating(false); }
  }

  if (run.error) {
    return <Page><LoadError title="This evaluation run could not be opened" message={run.error} onRetry={run.reload} /></Page>;
  }
  if (!record || !metrics) {
    return (
      <Page>
        <Skeleton className="mb-3 h-3 w-56" />
        <div className="mb-5 flex items-center gap-3"><Skeleton className="size-10 rounded-[10px]" /><Skeleton className="h-6 w-64" /></div>
        <Skeleton className="mb-4 h-[70px] rounded-xl" /><Skeleton className="h-[300px] rounded-xl" />
      </Page>
    );
  }

  const title = record.name || `Run ${record.id.slice(-6)}`;
  const passed = examples.filter((e) => e.outcome === "pass").length;
  const duration = (() => { const a = parseTime(record.created_at); const b = parseTime(record.finished_at); return a && b ? b.getTime() - a.getTime() : null; })();
  const mlflow = record.mlflow;
  const v = record.versions;
  const baseName = `eval-${setName}-${title}`.replace(/[^A-Za-z0-9_-]+/g, "-");

  return (
    <Page>
      <PageHeader icon={<FlaskConical />} iconHue="cyan" breadcrumb={crumbs}
        title={<span className="inline-flex items-center gap-2">{title}<StatusChip status={record.status} />{succeeded && <GateChip gate={gate.data ?? record.gate} status={record.status} />}</span>}
        description={`Run of ${setName}, started ${whenShort(record.created_at)} by ${record.created_by || "unknown"}`}
        actions={<>
          <LearnMore doc="docintel" anchor="evaluation" />
          {mlflow && <Button icon={<ExternalLink />} href={`/experiments/${encodeURIComponent(mlflow.experiment_id)}/runs/${encodeURIComponent(mlflow.run_id)}`}>MLflow run</Button>}
          <ExportMenu variant="button" subject="metrics" fileName={`${baseName}-metrics`} disabled={!succeeded}
            frame={() => ({ columns: [{ name: "Scope" }, { name: "Metric" }, { name: "Value" }], rows: exportRows(metrics) })} />
          {active && <Button variant="danger" icon={<Square />} loading={stopping} disabled={!access?.run} onClick={cancel}>Cancel run</Button>}
          {(record.status === "failed" || record.status === "cancelled") && <Button icon={<RotateCcw />} loading={repeating} disabled={!access?.run} onClick={runAgain}>Run again</Button>}
        </>} />

      <div className="flex flex-col gap-4">
        {active && (
          <Card title="Running" hint="The page refreshes by itself. You can leave it: the run continues on the server.">
            <div className="flex items-center gap-3" aria-live="polite"><StatusChip status={record.status} /><EvalProgressBar run={record} /></div>
          </Card>
        )}
        {record.status === "failed" && <Notice tone="err"><div className="font-medium">The run failed</div>{record.error?.message ?? "No reason was recorded."}</Notice>}
        {record.status === "cancelled" && <Notice tone="info">The run was canceled{examples.length > 0 ? `. The ${examples.length} documents already scored are shown below.` : "."}</Notice>}
        {metrics.warnings.map((w) => <Notice key={w} tone="warn">{w}</Notice>)}

        {(succeeded || examples.length > 0) && (
          <>
            <StatRow>
              <Stat label="Examples passed" value={`${passed} of ${examples.length || metrics.examples || 0}`} icon={<CheckCircle2 />} hue="emerald" tone={examples.length > 0 && passed < examples.length ? "warn" : "ok"} />
              {metrics.micro?.f1 != null && <Stat label="Field F1" value={fmtPct(metrics.micro.f1, 1)} icon={<Gauge />} hue="blue" />}
              {metrics.labelAccuracy !== null && <Stat label="Label accuracy" value={fmtPct(metrics.labelAccuracy, 1)} icon={<Tags />} hue="violet" />}
              {metrics.ece !== null && <Stat label="Calibration error" value={fmtPct(metrics.ece, 1)} icon={<Target />} hue="cyan" />}
              {metrics.latency?.p95 != null && <Stat label="p95 latency" value={fmtMs(metrics.latency.p95)} icon={<Clock />} hue="amber" />}
              {metrics.costUsd !== null && <Stat label="Cost" value={fmtCost(metrics.costUsd)} icon={<Coins />} hue="rose" />}
            </StatRow>

            <div className={succeeded ? "grid gap-4 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]" : "grid gap-4"}>
              {succeeded && <GatePanel gate={gate.data} error={gate.error} loading={!gate.data && !gate.error} onRetry={gate.reload} thresholdsHref={`${projectHref(project.id, "evaluation", setId)}?tab=thresholds`} />}
              <Card title="Run details">
                <KeyValueList rows={[
                  ["Evaluation set", <Link key="s" href={projectHref(project.id, "evaluation", setId)} className="text-[var(--accent-text)] hover:underline">{setName}</Link>],
                  ["Run", <CopyId key="r" value={record.id} short={10} />],
                  ["Finished", record.finished_at ? whenShort(record.finished_at) : "-"],
                  ["Duration", fmtDuration(duration)],
                  ["Schema", refText(v.schema_ref)],
                  ["Taxonomy", refText(v.taxonomy_ref)],
                  ["Model", v.model ?? "-"],
                  ["Parser", v.parser ? `${v.parser} ${v.parser_version ?? ""}`.trim() : "-"],
                  ["Prompt version", v.prompt_template_version || "-"],
                  ["MLflow", mlflow
                    ? <span key="m" className="inline-flex flex-wrap gap-x-3"><Link href={`/experiments/${encodeURIComponent(mlflow.experiment_id)}`} className="text-[var(--accent-text)] hover:underline">{mlflow.experiment_name || "Experiment"}</Link><Link href={`/experiments/${encodeURIComponent(mlflow.experiment_id)}/runs/${encodeURIComponent(mlflow.run_id)}`} className="text-[var(--accent-text)] hover:underline">Run</Link></span>
                    : "Not logged"],
                ]} />
              </Card>
            </div>

            <MetricCards groups={metricGroups(metrics)} />

            <div className="grid gap-4 xl:grid-cols-2">
              <FieldF1Chart fields={metrics.perField} />
              <ConfusionChart confusion={metrics.confusion} />
              <CalibrationChart bins={metrics.calibration} ece={metrics.ece} />
              <LatencyChart samples={metrics.latencySamples} p50={metrics.latency?.p50 ?? null} p95={metrics.latency?.p95 ?? null} />
            </div>

            {metrics.perField.length > 0 && <Card flush title="Fields" hint="Scores per field. Sort a column to find the weakest."><PerFieldTable fields={metrics.perField} /></Card>}
            {metrics.perLabel.length > 0 && <Card flush title="Labels" hint="Scores per expected label."><PerLabelTable labels={metrics.perLabel} /></Card>}
            <ExamplesPanel rows={examples} projectId={project.id} fileName={baseName} />
          </>
        )}

        <details className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] px-4 py-3">
          <summary className="cursor-pointer font-medium">Run configuration</summary>
          <div className="mt-3"><JsonBlock value={record.config} maxHeight={280} /></div>
        </details>
      </div>
    </Page>
  );
}
