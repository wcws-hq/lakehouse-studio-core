// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState, type ReactNode } from "react";
import { Activity, Clock, HardDrive, RefreshCw, Timer, TriangleAlert } from "lucide-react";
import { ChartActions, VizChart, useChartEnv, type CartesianSeries, type CartesianSpec, type ChartHandle } from "@/components/charts";
import { IconButton, Select, type Hue } from "@/components/shell";
import { Card, ErrorBox, useFetch } from "../ui";
import type { Metrics } from "./types";

const RANGES = [
  { value: "900", label: "Last 15 minutes" }, { value: "3600", label: "Last hour" }, { value: "14400", label: "Last 4 hours" },
  { value: "86400", label: "Last 24 hours" }, { value: "604800", label: "Last 7 days" },
];

const clock = (ts: number) => new Date(ts).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
const day = (ts: number) => new Date(ts).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

function ChartCard({ title, icon, hue, spec }: { title: string; icon: ReactNode; hue: Hue; spec: CartesianSpec | null }) {
  const handle = useRef<ChartHandle>(null);
  return (
    <Card title={title} icon={icon} hue={hue} right={<ChartActions handle={handle} spec={spec} name={title} />}>
      <div className="h-[240px]">
        <VizChart ref={handle} spec={spec} ariaLabel={title} empty="No requests in this time range." />
      </div>
    </Card>
  );
}

export function MetricsTab({ name }: { name: string }) {
  const [range, setRange] = useState("3600");
  const { data, error, reload } = useFetch<Metrics>(`/api/serving/${encodeURIComponent(name)}/metrics?window_seconds=${range}`, 10000);
  const current = data && String(data.window_seconds) === range ? data : null;
  const tokens = useChartEnv()?.tokens;
  const lastTs = current?.buckets[current.buckets.length - 1]?.ts ?? 0;

  /** Null (the empty state) when the window holds no requests. */
  const specs = useMemo(() => {
    if (!current || current.count === 0) return null;
    const buckets = current.buckets;
    const line = (label: string, key: "p50_ms" | "p90_ms" | "p99_ms" | "avg_request_bytes" | "avg_response_bytes", color: string | undefined, format: (v: number) => string): CartesianSeries =>
      ({ name: label, kind: "line", points: buckets.map((b) => [b.ts, b[key]]), color, format, symbols: "always" });
    const bar = (label: string, key: "qpm" | "errors_4xx" | "errors_5xx", color: string | undefined, format?: (v: number) => string): CartesianSeries =>
      ({ name: label, kind: "bar", points: buckets.map((b) => [b.ts, b[key]]), color, format });
    const base = { type: "cartesian" as const, xKind: "time" as const, x: { format: Number(range) > 86400 ? day : clock }, tipTitle: day, legend: "bottom" as const, connectNulls: true };
    const ms = (v: number) => `${Number(v.toFixed(2))} ms`;
    const bytes = (v: number) => `${Number(v.toFixed(2))} bytes`;
    return {
      qpm: { ...base, stack: "none", legend: "hidden", y: { format: (v) => String(Number(v.toPrecision(2))) }, series: [bar("QPM", "qpm", tokens?.accent, (v) => v.toFixed(2))] } satisfies CartesianSpec,
      errors: { ...base, stack: "stacked", series: [bar("4xx errors", "errors_4xx", tokens?.warn), bar("5xx errors", "errors_5xx", tokens?.err)] } satisfies CartesianSpec,
      latency: { ...base, stack: "none", y: { format: ms }, series: [line("p50 (ms)", "p50_ms", tokens?.accent, ms), line("p90 (ms)", "p90_ms", tokens?.warn, ms), line("p99 (ms)", "p99_ms", tokens?.err, ms)] } satisfies CartesianSpec,
      payload: { ...base, stack: "none", connectNulls: false, y: { format: bytes }, series: [line("Request", "avg_request_bytes", tokens?.accent, bytes), line("Response", "avg_response_bytes", tokens?.ok, bytes)] } satisfies CartesianSpec,
    };
  }, [current, range, tokens]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-4 py-3">
        <Select value={range} onChange={setRange} options={RANGES} prefix={<Clock size={16} className="text-[var(--accent-3)]" />} className="w-[190px]" aria-label="Time range" />
        <IconButton label="Refresh" icon={<RefreshCw />} onClick={reload} />
        <span className="tnum text-[var(--muted)]">{current ? `Showing ${day(lastTs - current.window_seconds * 1000)} to ${day(lastTs)}` : error ? "Metrics unavailable" : "Loading..."}</span>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      {current && (
        <>
          <div className="text-[var(--muted)]">
            {current.count} requests, {current.errors} errors. Charts group requests into {current.bucket_seconds}-second buckets and refresh every 10 seconds.
          </div>
          <div className="grid grid-cols-1 gap-4 2xl:grid-cols-2">
            <ChartCard title="Queries per minute (QPM)" icon={<Activity />} hue="blue" spec={specs?.qpm ?? null} />
            <ChartCard title="Error count" icon={<TriangleAlert />} hue="rose" spec={specs?.errors ?? null} />
            <ChartCard title="Latency (ms)" icon={<Timer />} hue="amber" spec={specs?.latency ?? null} />
            <ChartCard title="Payload size (bytes)" icon={<HardDrive />} hue="cyan" spec={specs?.payload ?? null} />
          </div>
        </>
      )}
    </div>
  );
}
