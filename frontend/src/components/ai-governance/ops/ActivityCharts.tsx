// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BarChart3, Cpu, FileText, ScanSearch, ShieldAlert } from "lucide-react";
import { useMemo, type ReactNode } from "react";
import { VizChart, useChartEnv, type CartesianSpec } from "@/components/charts";
import type { Hue } from "@/components/shell";
import { Card } from "@/components/ops/dashboard/ui";
import { DECISIONS, type ActivitySeries, type ActivitySummary, type Counted, type Decision, type Keyed } from "./types";
import { DECISION_LABEL } from "./ui";

const CHART_HEIGHT = "h-[240px]";
/** Which chart palette slot colors each decision: green passes, amber warns, blue redacts, rose stops, violet refuses a model, cyan flags a leak. */
const DECISION_COLOR_SLOT: Record<Decision, number> = { allowed: 3, warned: 1, redacted: 0, blocked: 4, refused_model: 2, leak_flagged: 5 };

function barsOf(rows: { key: string; value: number }[], name: string): CartesianSpec {
  const sorted = [...rows].reverse(); // the largest bar on top of a horizontal chart
  return { type: "cartesian", horizontal: true, stack: "none", legend: "hidden", categories: sorted.map((r) => r.key || "(none)"),
    series: [{ name, kind: "bar", values: sorted.map((r) => r.value) }], x: { integer: true }, y: { integer: true, min: 0 } };
}

const fromKeyed = (rows: Keyed[]) => rows.map((r) => ({ key: r.key, value: r.calls }));
const fromCounted = (rows: Counted[]) => rows.map((r) => ({ key: r.key, value: r.count }));

function ChartCard({ title, note, icon, hue, spec, label, empty, loading, className }:
  { title: string; note: string; icon: ReactNode; hue: Hue; spec: CartesianSpec | null; label: string; empty: string; loading: boolean; className?: string }) {
  return (
    <Card title={title} note={note} icon={icon} hue={hue} className={className}>
      <div className={CHART_HEIGHT}><VizChart spec={spec} loading={loading} ariaLabel={label} empty={empty} /></div>
    </Card>
  );
}

/** The activity charts: calls over time stacked by decision, then calls by model and template, blocked reasons and redaction entities. */
export default function ActivityCharts({ summary, series, loading }: { summary: ActivitySummary | null; series: ActivitySeries | null; loading: boolean }) {
  const palette = useChartEnv()?.palette;
  const specs = useMemo(() => {
    const over: CartesianSpec | null = series && series.points.some((p) => p.calls > 0)
      ? {
        type: "cartesian", stack: "stacked", legend: "bottom", xKind: "category", y: { integer: true, min: 0, title: "Calls" },
        categories: series.points.map((p) => {
          const d = new Date(p.t);
          return series.bucket === "hour" ? d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
        }),
        series: DECISIONS.map((d) => ({ name: DECISION_LABEL[d], kind: "bar" as const, color: palette?.[DECISION_COLOR_SLOT[d]], values: series.points.map((p) => p[d]) })).filter((s) => s.values.some((v) => v > 0)),
      }
      : null;
    const some = (rows: { key: string; value: number }[], name: string) => (rows.length > 0 ? barsOf(rows, name) : null);
    return {
      over,
      model: summary ? some(fromKeyed(summary.by_model), "Calls") : null,
      template: summary ? some(fromKeyed(summary.by_template), "Calls") : null,
      reasons: summary ? some(fromCounted(summary.blocked_reasons), "Decisions") : null,
      entities: summary ? some(fromCounted(summary.entities), "Findings") : null,
    };
  }, [summary, series, palette]); // the palette is a dependency so the charts rebuild when the chart theme changes

  return (
    <div className="grid gap-3 lg:grid-cols-2">
      <ChartCard className="lg:col-span-2" title="Calls over time" note="Every AI call the guard saw, split by what it decided." icon={<BarChart3 />} hue="blue"
        spec={specs.over} loading={loading} label="AI calls over time, stacked by decision" empty="No AI calls in this period." />
      <ChartCard title="Calls by model" note="The models that received (or were refused) calls." icon={<Cpu />} hue="violet"
        spec={specs.model} loading={loading} label="AI calls by model" empty="No calls in this period." />
      <ChartCard title="Calls by template" note="Which governance template applied to each call." icon={<FileText />} hue="cyan"
        spec={specs.template} loading={loading} label="AI calls by governance template" empty="No calls in this period." />
      <ChartCard title="Why calls were stopped or flagged" note="Reasons the guard recorded, most frequent first." icon={<ShieldAlert />} hue="rose"
        spec={specs.reasons} loading={loading} label="Blocked and flagged reasons" empty="Nothing was blocked or flagged in this period." />
      <ChartCard title="What was redacted" note="Sensitive entity types found in prompts, by count." icon={<ScanSearch />} hue="amber"
        spec={specs.entities} loading={loading} label="Redaction entity counts" empty="No sensitive entities were found in this period." />
    </div>
  );
}
