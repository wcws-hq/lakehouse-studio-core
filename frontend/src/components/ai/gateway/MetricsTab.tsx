// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Activity, ChartLine, CircleAlert, Coins, Timer, Wallet, Zap } from "lucide-react";
import { useChartEnv, type CartesianSpec } from "@/components/charts";
import { Select, Skeleton } from "@/components/shell";
import { EmptyState, ErrorBox, useFetch } from "@/components/ml/ui";
import type { Metrics } from "../types";
import { ChartCard } from "./charts";
import RequestLogs from "./RequestLogs";
import { Stat, compact, fmtMs, usd } from "./ui";

const RANGES = [
  { value: "1h", label: "Last hour" }, { value: "6h", label: "Last 6 hours" }, { value: "24h", label: "Last 24 hours" },
  { value: "7d", label: "Last 7 days" }, { value: "30d", label: "Last 30 days" },
];

export default function MetricsTab({ alias, id }: { alias: string; id: string }) {
  const [range, setRange] = useState("24h");
  const { data, error } = useFetch<Metrics>(`/api/gateway/models/${id}/metrics?range=${range}`, 10000);
  const errColor = useChartEnv()?.tokens.err;

  const specs = useMemo(() => {
    const long = range === "7d" || range === "30d";
    const label = (iso: string) => {
      const d = new Date(iso);
      return long ? d.toLocaleDateString("en-US", { month: "short", day: "numeric" }) : d.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
    };
    const series = data?.series ?? [];
    const base = { type: "cartesian" as const, categories: series.map((p) => label(p.t)), stack: "none" as const, legend: "bottom" as const };
    const requests: CartesianSpec = {
      ...base, stack: "stacked",
      series: [
        { name: "Succeeded", kind: "bar", values: series.map((p) => p.requests - p.errors) },
        { name: "Failed", kind: "bar", values: series.map((p) => p.errors), color: errColor },
      ],
    };
    const tokens: CartesianSpec = {
      ...base, stack: "stacked", smooth: true, y: { format: compact },
      series: [
        { name: "Prompt", kind: "area", values: series.map((p) => p.prompt_tokens), format: compact },
        { name: "Completion", kind: "area", values: series.map((p) => p.completion_tokens), format: compact },
      ],
    };
    // A line with a handful of points between empty buckets would otherwise draw nothing: show its points.
    const markers = (values: (number | null)[]) => (values.filter((v) => v != null).length <= 12 ? ("always" as const) : ("auto" as const));
    const latency: CartesianSpec = {
      ...base, smooth: true, connectNulls: true, y: { format: fmtMs },
      series: [
        { name: "Average", kind: "line", values: series.map((p) => p.avg_latency_ms), format: fmtMs, symbols: markers(series.map((p) => p.avg_latency_ms)) },
        { name: "p95", kind: "line", values: series.map((p) => p.p95_latency_ms), format: fmtMs, symbols: markers(series.map((p) => p.p95_latency_ms)) },
      ],
    };
    const pct = (v: number) => `${v}%`;
    const errorValues = series.map((p) => (p.requests ? Math.round((p.errors / p.requests) * 1000) / 10 : null));
    const errorRate: CartesianSpec = {
      ...base, legend: "hidden", smooth: true, connectNulls: true, y: { format: pct, min: 0, max: 100 },
      series: [{ name: "Error rate", kind: "line", values: errorValues, color: errColor, format: pct, symbols: markers(errorValues) }],
    };
    return { requests, tokens, latency, errorRate };
  }, [data, range, errColor]);
  const t = data?.totals;
  const any = !!t && t.requests > 0;
  const rate = t && t.requests ? `${((t.errors / t.requests) * 100).toFixed(1)}%` : "-";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3">
        {data && <span className="font-semibold">Showing: {new Date(data.since).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })} - {new Date().toLocaleString("en-US", { hour: "numeric", minute: "2-digit" })}</span>}
        <Select aria-label="Time range" className="ml-auto" value={range} onChange={setRange} options={RANGES} />
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      {data && t && (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
            <Stat icon={<Activity />} hue="blue" label="Requests" value={t.requests.toLocaleString()} sub={t.throttled ? `${t.throttled} rate limited` : undefined} />
            <Stat icon={<CircleAlert />} hue="rose" label="Error rate" value={rate} sub={`${t.errors} failed`} tone={t.errors ? "err" : undefined} />
            <Stat icon={<Coins />} hue="violet" label="Tokens" value={compact(t.total_tokens)} sub={`${compact(t.prompt_tokens)} in, ${compact(t.completion_tokens)} out`} />
            <Stat icon={<Timer />} hue="cyan" label="Latency (p50)" value={fmtMs(data.latency.p50)} sub={`avg ${fmtMs(data.latency.avg)}`} />
            <Stat icon={<Zap />} hue="amber" label="Latency (p95)" value={fmtMs(data.latency.p95)} />
            <Stat icon={<Wallet />} hue="emerald" label="Cost" value={usd(t.cost)} />
          </div>
          {!any ? (
            <EmptyState art="chart" title="No metrics in this time range" description={`Requests to ${alias} appear here as soon as something calls it.`} />
          ) : (
            <div className="grid gap-4 lg:grid-cols-2">
              <ChartCard title="Requests" spec={specs.requests} icon={<Activity />} hue="blue" />
              <ChartCard title="Tokens" spec={specs.tokens} icon={<Coins />} hue="violet" />
              <ChartCard title="Latency (ms)" spec={specs.latency} icon={<Timer />} hue="cyan" />
              <ChartCard title="Error rate (%)" spec={specs.errorRate} icon={<ChartLine />} hue="rose" />
            </div>
          )}
        </>
      )}
      {!data && !error && (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6" aria-busy>
          {Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-[84px] rounded-xl" />)}
        </div>
      )}
      <RequestLogs model={alias} />
    </div>
  );
}
