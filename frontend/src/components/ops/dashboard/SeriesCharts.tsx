// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Activity, Lock, Timer } from "lucide-react";
import { useMemo, type ReactNode } from "react";
import { VizChart, useChartEnv, type CartesianSpec, type CartesianSeries } from "@/components/charts";
import type { Hue } from "@/components/shell";
import type { SeriesPoint } from "./types";
import { Card, fmtClock, fmtMs } from "./ui";

const percent = (v: number) => `${(v * 100).toFixed(v >= 0.1 ? 0 : 1)}%`;

function base(series: CartesianSeries[], extra: Partial<CartesianSpec> = {}): CartesianSpec {
  return { type: "cartesian", xKind: "time", stack: "none", legend: "bottom", smooth: true, connectNulls: false, x: { format: (t: number) => fmtClock(t, false) }, tipTitle: (t: number) => new Date(t).toLocaleTimeString(), series, ...extra };
}

const line = (name: string, points: SeriesPoint[], pick: (p: SeriesPoint) => number | null, color: string | undefined, format: (v: number) => string, extra: Partial<CartesianSeries> = {}): CartesianSeries =>
  ({ name, kind: "line", color, format, symbols: "never", width: 1.75, points: points.map((p) => [p.t * 1000, pick(p)] as [number, number | null]), ...extra });

/** The last hour of the sampler as three charts: request latency, traffic with errors, and DuckDB lock wait. */
export function SeriesCharts({ points, loading }: { points: SeriesPoint[] | null; loading: boolean }) {
  const palette = useChartEnv()?.palette;
  const specs = useMemo(() => {
    if (!points || points.length === 0) return null;
    // Series colours come from the --chart-* palette: 1 blue, 2 amber, 3 violet, 5 rose, 6 cyan.
    const [blue, amber, violet, , rose, cyan] = palette ?? [];
    return {
      latency: base([
        line("p50", points, (p) => p.p50_ms, blue, fmtMs),
        line("p95", points, (p) => p.p95_ms, amber, fmtMs),
      ], { y: { title: "Latency", min: 0, format: fmtMs } }),
      traffic: base([
        line("Requests per second", points, (p) => p.rps, cyan, (v) => v.toFixed(1), { kind: "area" }),
        line("Error rate", points, (p) => p.error_rate, rose, percent, { axis: "right" }),
      ], { y: { title: "Requests per second", min: 0 }, yRight: { min: 0, format: percent } }),
      lock: base([
        line("Lock wait p95", points, (p) => p.lock_wait_p95_ms, violet, fmtMs, { kind: "area" }),
      ], { legend: "hidden", y: { title: "Lock wait", min: 0, format: fmtMs } }),
    };
  }, [points, palette]);

  const empty = "No requests sampled yet. Charts fill in about a minute after the server starts.";
  const card = (title: string, note: string, spec: CartesianSpec | null, label: string, icon: ReactNode, hue: Hue, className?: string) => (
    <Card title={title} note={note} icon={icon} hue={hue} className={className}>
      <div className="h-[220px]"><VizChart spec={spec} loading={loading} ariaLabel={label} empty={empty} /></div>
    </Card>
  );
  return (
    <div className="grid gap-3 lg:grid-cols-2 xl:grid-cols-3">
      {card("Latency", "Request time, p50 and p95, last hour.", specs?.latency ?? null, "Request latency p50 and p95 over the last hour", <Timer />, "blue")}
      {card("Traffic and errors", "Requests per second and server error share.", specs?.traffic ?? null, "Requests per second and error rate over the last hour", <Activity />, "cyan")}
      {card("DuckDB lock wait", "Wait for the shared DuckDB lock, p95.", specs?.lock ?? null, "DuckDB lock wait p95 over the last hour", <Lock />, "violet", "lg:col-span-2 xl:col-span-1")}
    </div>
  );
}
