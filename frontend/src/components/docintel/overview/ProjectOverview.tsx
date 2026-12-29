// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { Activity, CircleCheck, ClipboardCheck, Coins, FileStack, Gauge, ShieldAlert, Timer, TriangleAlert, Upload } from "lucide-react";
import { useChartEnv, type CartesianSpec, type PieSpec } from "@/components/charts";
import { Button, EmptyState, Select, Table, type Column } from "@/components/shell";
import { ChartCard } from "../ChartCard";
import { useFetch } from "../api";
import { projectHref, useProjectCtx } from "../ProjectShell";
import { Card, ConfidenceBar, LoadError, Stat, StatRow, StatRowSkeleton, StatusChip, fmtCost, fmtMs, fmtNum, fmtPct, leafLabel, whenShort } from "../ui";
import type { Page, ProjectStats, RunRecord } from "../types";
import { ResultsCard } from "./ResultsCard";
import { SetupChecklist } from "./SetupChecklist";

const PERIODS = [{ value: "7", label: "Last 7 days" }, { value: "30", label: "Last 30 days" }, { value: "90", label: "Last 90 days" }];

/** Labels for the bars of the confidence histogram: edges become ranges, lower bounds become ranges as wide as the bar step. */
function bucketLabels(buckets: (number | string)[], bars: number): string[] {
  if (buckets.length === bars + 1 && buckets.every((b) => typeof b === "number")) {
    return (buckets as number[]).slice(0, -1).map((lo, i) => `${Math.round(lo * 100)}-${Math.round((buckets[i + 1] as number) * 100)}%`);
  }
  if (buckets.length === bars && buckets.every((b) => typeof b === "number")) {
    const step = 1 / bars;
    return (buckets as number[]).map((lo) => `${Math.round(lo * 100)}-${Math.round((lo + step) * 100)}%`);
  }
  return buckets.map(String);
}

function Quota({ label, used, limit }: { label: string; used: number; limit: number | null | undefined }) {
  const share = limit ? Math.min(1, used / limit) : 0;
  return (
    <div>
      <div className="mb-1 flex items-baseline justify-between text-[13px]"><span>{label}</span><span className="tabular-nums text-[var(--muted)]">{fmtNum(used)}{limit ? ` of ${fmtNum(limit)}` : " (no limit)"}</span></div>
      <div className="h-1.5 overflow-hidden rounded-full bg-[var(--surface-4)]" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={limit ?? undefined} aria-valuenow={used}>
        <div className="h-full rounded-full" style={{ width: `${Math.max(limit ? 2 : 0, share * 100)}%`, background: share > 0.9 ? "var(--err)" : share > 0.7 ? "var(--warn)" : "var(--accent)" }} />
      </div>
    </div>
  );
}

/** The project dashboard: volume, throughput, how much is approved without a person, confidence, labels, field fill rates, failures, cost and latency. */
export function ProjectOverview() {
  const { project } = useProjectCtx();
  const [days, setDays] = useState("30");
  const tokens = useChartEnv()?.tokens;
  const stats = useFetch<ProjectStats>(`/api/docintel/stats?project_id=${encodeURIComponent(project.id)}&days=${days}`, 20000);
  const recent = useFetch<Page<RunRecord>>(`/api/docintel/runs?project_id=${encodeURIComponent(project.id)}&limit=8`, 20000);
  const s = stats.data;

  const specs = useMemo(() => {
    if (!s || !tokens) return null;
    const daily = s.daily ?? [];
    const base = { type: "cartesian" as const, legend: "bottom" as const };
    const volume: CartesianSpec | null = daily.length === 0 ? null : {
      ...base, stack: "stacked", categories: daily.map((d) => d.day),
      series: [
        { name: "Succeeded", kind: "bar", values: daily.map((d) => Math.max(0, d.runs - d.failed)), color: tokens.ok },
        { name: "Failed", kind: "bar", values: daily.map((d) => d.failed), color: tokens.err },
        { name: "Sent to review", kind: "line", values: daily.map((d) => d.review), color: tokens.warn, unstacked: true },
      ],
    };
    const pages: CartesianSpec | null = daily.length === 0 ? null : {
      ...base, stack: "none", categories: daily.map((d) => d.day),
      series: [
        { name: "Pages", kind: "area", values: daily.map((d) => d.pages), color: tokens.accent },
        { name: "Tokens", kind: "line", values: daily.map((d) => d.tokens), axis: "right" },
      ],
      y: { title: "Pages" }, yRight: { title: "Tokens" },
    };
    const o = s.outcomes ?? {};
    const outcomeTotal = Object.values(o).reduce((a, b) => a + (b ?? 0), 0);
    const outcomes: PieSpec | null = outcomeTotal === 0 ? null : {
      type: "pie", donut: true, legend: "bottom", labels: false, valueTitle: "Documents",
      slices: [
        { name: "Auto-approved", value: o.approved ?? 0, color: tokens.ok }, { name: "Sent to review", value: o.review ?? 0, color: tokens.warn },
        { name: "Rejected", value: o.rejected ?? 0, color: tokens.err }, { name: "Routed", value: o.routed ?? 0, color: tokens.accent },
        { name: "No decision", value: o.none ?? 0, color: tokens.muted },
      ].filter((x) => x.value > 0),
    };
    const hist = s.confidence_histogram;
    const confidence: CartesianSpec | null = !hist || hist.counts.reduce((a, b) => a + b, 0) === 0 ? null : {
      ...base, stack: "none", legend: "hidden", categories: bucketLabels(hist.buckets, hist.counts.length),
      series: [{ name: "Documents", kind: "bar", values: hist.counts, color: tokens.accent }], x: { title: "Overall confidence" },
    };
    const labelRows = Object.entries(s.labels ?? {}).sort((a, b) => b[1] - a[1]).slice(0, 12);
    const labels: CartesianSpec | null = labelRows.length === 0 ? null : {
      ...base, stack: "none", legend: "hidden", horizontal: true, categories: labelRows.map(([l]) => leafLabel(l)).reverse(),
      series: [{ name: "Documents", kind: "bar", values: labelRows.map(([, n]) => n).reverse(), color: tokens.accent }],
      extras: labelRows.map(([l]) => [{ label: "Label", value: l }]).reverse(),
    };
    const failureRows = Object.entries(s.failures_by_code ?? {}).sort((a, b) => b[1] - a[1]).slice(0, 10);
    const failures: CartesianSpec | null = failureRows.length === 0 ? null : {
      ...base, stack: "none", legend: "hidden", horizontal: true, categories: failureRows.map(([c]) => c).reverse(),
      series: [{ name: "Failures", kind: "bar", values: failureRows.map(([, n]) => n).reverse(), color: tokens.err }],
    };
    const lat = Object.entries(s.latency_ms ?? {});
    const latency: CartesianSpec | null = lat.length === 0 ? null : {
      ...base, stack: "none", categories: lat.map(([k]) => k),
      series: [
        { name: "Median", kind: "bar", values: lat.map(([, v]) => v.p50 ?? null), color: tokens.accent, format: fmtMs },
        { name: "95th percentile", kind: "bar", values: lat.map(([, v]) => v.p95 ?? null), color: tokens.warn, format: fmtMs },
      ],
      y: { format: fmtMs },
    };
    return { volume, pages, outcomes, confidence, labels, failures, latency };
  }, [s, tokens]);

  const fieldRows = useMemo(() => Object.entries(s?.fields ?? {}).map(([name, f]) => ({ name, ...f })).sort((a, b) => a.fill_rate - b.fill_rate), [s]);
  const fieldColumns: Column<(typeof fieldRows)[number]>[] = [
    { key: "name", header: "Field", cell: (f) => <span className="font-mono text-[12px]">{f.name}</span> },
    { key: "fill", header: "Filled", width: "180px", cell: (f) => <ConfidenceBar value={f.fill_rate} label={`${f.name} fill rate`} /> },
    { key: "conf", header: "Mean confidence", width: "130px", align: "right", cell: (f) => <ConfidenceBar compact value={f.mean_confidence} /> },
    { key: "missing", header: "Missing", width: "80px", align: "right", cell: (f) => fmtNum(f.missing) },
    { key: "amb", header: "Ambiguous", width: "92px", align: "right", cell: (f) => fmtNum(f.ambiguous) },
  ];
  const runColumns: Column<RunRecord>[] = [
    { key: "kind", header: "Run", width: "96px", cell: (r) => <span className="capitalize">{r.kind}</span> },
    { key: "doc", header: "Document", cell: (r) => (r.document_id ? <Link href={projectHref(project.id, "documents", r.document_id)} className="font-mono text-[12px] text-[var(--accent-text)] hover:underline">{r.document_id}</Link> : "-") },
    { key: "status", header: "Status", width: "130px", cell: (r) => <StatusChip status={r.status} /> },
    { key: "conf", header: "Confidence", width: "100px", cell: (r) => <ConfidenceBar compact value={r.extraction?.overall_confidence} /> },
    { key: "time", header: "Time", width: "88px", align: "right", cell: (r) => fmtMs(r.usage.total_ms) },
    { key: "at", header: "Started", width: "150px", cell: (r) => whenShort(r.created_at) },
  ];

  const totals = s?.totals;
  const empty = !!s && (totals?.runs ?? 0) === 0 && (project.counts.documents ?? 0) === 0;
  const cost = totals?.cost_usd;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <Select value={days} onChange={setDays} options={PERIODS} aria-label="Period" className="w-[160px]" />
        <div className="flex-1" />
        <Button href={projectHref(project.id, "documents")} variant="primary" icon={<Upload />}>Add documents</Button>
      </div>
      <SetupChecklist project={project} />
      {stats.error ? <LoadError title="Statistics could not be loaded" message={stats.error} onRetry={stats.reload} />
        : !s || !specs ? <StatRowSkeleton count={6} />
        : empty ? (
          <EmptyState art="chart" title="Nothing processed yet" description="Charts appear once documents have been processed. Add documents, then process them with a schema, a taxonomy and a policy." />
        ) : (
          <>
            <StatRow>
              <Stat label="Documents in project" value={fmtNum(project.counts.documents ?? 0)} icon={<FileStack />} hue="blue" sub={`${fmtNum(totals?.runs ?? 0)} processed in period`} />
              <Stat label="Auto-approved" value={fmtPct(s.auto_approved_rate)} icon={<CircleCheck />} hue="emerald" tone="ok" sub="No person needed" />
              <Stat label="Sent to review" value={fmtPct(s.review_rate)} icon={<ClipboardCheck />} hue="amber" tone="warn" sub={`${fmtNum(s.review?.open ?? 0)} open now`} />
              <Stat label="Failed runs" value={fmtNum(totals?.failed ?? 0)} icon={<ShieldAlert />} hue="rose" tone="err" />
              <Stat label="Pages read" value={fmtNum(totals?.pages ?? 0)} icon={<Gauge />} hue="cyan" />
              <Stat label="Model cost" value={cost == null ? "-" : fmtCost(cost)} icon={<Coins />} hue="violet" sub={`${fmtNum((totals?.tokens_in ?? 0) + (totals?.tokens_out ?? 0))} tokens`} />
            </StatRow>
            <div className="grid grid-cols-2 gap-4 max-xl:grid-cols-1">
              <ChartCard title="Volume" hint="Documents processed per day, with the ones sent to a person." icon={<Activity />} hue="blue" spec={specs.volume} />
              <ChartCard title="Throughput" hint="Pages read and model tokens used per day." icon={<Gauge />} hue="cyan" spec={specs.pages} />
              <ChartCard title="Decisions" hint="What the policy did with each document." icon={<CircleCheck />} hue="emerald" spec={specs.outcomes} empty="No decisions in this period." />
              <ChartCard title="Confidence" hint="How sure the engines were about each document overall. Low bars are what reviewers see." icon={<Gauge />} hue="amber" spec={specs.confidence} empty="No confidence scores in this period." />
              <ChartCard title="Documents per class" hint="The label each document received." icon={<FileStack />} hue="violet" spec={specs.labels} empty="No classified documents in this period." />
              <ChartCard title="Latency" hint="Time per step, median and 95th percentile." icon={<Timer />} hue="rose" spec={specs.latency} empty="No timings in this period." />
            </div>
            <Card title="Field fill rates" hint="How often each field of the schema was found, with the confidence of what was found. Fields that are often missing may need clearer rules or a better prompt." flush icon={<ClipboardCheck />} hue="emerald">
              <Table columns={fieldColumns} rows={fieldRows} rowKey={(f) => f.name} density="dense" minWidth={620}
                empty={<EmptyState compact art="list" title="No extracted fields in this period" description="Fill rates need documents processed with a schema." />} />
            </Card>
            <div className="grid grid-cols-2 gap-4 max-xl:grid-cols-1">
              <ChartCard title="Failures by cause" hint="Run failures grouped by error code." icon={<TriangleAlert />} hue="rose" spec={specs.failures} empty="No failures in this period." />
              <Card title="Capacity and caching" hint="Today against workspace quotas, and how often work was reused." icon={<Gauge />} hue="cyan">
                <div className="flex flex-col gap-4">
                  <Quota label="Pages today" used={s.quota?.pages_today ?? 0} limit={s.quota?.pages_limit} />
                  <Quota label="Tokens today" used={s.quota?.tokens_today ?? 0} limit={s.quota?.tokens_limit} />
                  <div className="grid grid-cols-2 gap-3 text-[13px]">
                    <div><div className="text-[var(--muted)]">Parse cache hits</div><div className="text-[18px] font-semibold tabular-nums">{fmtPct(s.cache?.parse_hit_rate)}</div></div>
                    <div><div className="text-[var(--muted)]">Result cache hits</div><div className="text-[18px] font-semibold tabular-nums">{fmtPct(s.cache?.result_hit_rate)}</div></div>
                  </div>
                  {s.review?.overdue ? <div className="text-[13px] text-[var(--warn)]">{s.review.overdue} review {s.review.overdue === 1 ? "item is" : "items are"} past the SLA. <Link href={projectHref(project.id, "review")} className="underline">Open the queue</Link></div> : null}
                </div>
              </Card>
            </div>
            <Card title="Recent runs" hint="The latest operations in this project." flush icon={<Activity />} hue="blue">
              {recent.error ? <LoadError compact title="Recent runs could not be loaded" message={recent.error} onRetry={recent.reload} />
                : <Table columns={runColumns} rows={recent.data?.items ?? []} rowKey={(r) => r.id} density="dense" loading={!recent.data} minWidth={640}
                  empty={<EmptyState compact art="list" title="No runs yet" />} />}
            </Card>
            <ResultsCard project={project} />
          </>
        )}
    </div>
  );
}
